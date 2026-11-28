"""Dispatch approved game-launch actions from the local media profile."""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NotRequired, TypedDict, TypeGuard, cast

from xupon.bootstrap.regional import message as localized

GAMES = ("ocarina_classico", "breath_of_the_wild", "ocarina_remake", "majora")


class GameConfig(TypedDict):
    """Launch arguments and files checked before invoking the configured Windows executable."""

    label: str
    executable: str
    window_pattern: str
    arguments: list[str]
    required_files: list[str]
    working_directory: NotRequired[str]


class MediaConfig(TypedDict):
    """Local media settings, keyed by the same game IDs exposed by the tool catalogue."""

    enabled: bool
    games: dict[str, GameConfig]
    skill_file: str
    state_directory: str
    sunshine: str


class PlayTVError(RuntimeError):
    """A media configuration or action failure suitable for the terminal."""
    pass


def load_config(path: str | Path = "config/play-tv.json") -> MediaConfig:
    """Read the local media profile and validate every game definition before dispatch."""
    try:
        config = json.loads(Path(path).read_text())
        if (not isinstance(config, dict) or type(config.get("enabled")) is not bool
                or not isinstance(config.get("games"), dict) or set(config["games"]) != set(GAMES)):
            raise ValueError()
        for key in ("skill_file", "state_directory", "sunshine"):
            if not isinstance(config[key], str) or not config[key].strip():
                raise ValueError()
        for game in config["games"].values():
            if not isinstance(game, dict) or not all(
                isinstance(game.get(key), str) and game[key] for key in ("label", "executable", "window_pattern")
            ):
                raise ValueError()
            if "working_directory" in game and (not isinstance(game["working_directory"], str) or not game["working_directory"].strip()):
                raise ValueError()
            for key in ("arguments", "required_files"):
                if not isinstance(game[key], list) or any(not isinstance(item, str) or '"' in item or "\x00" in item for item in game[key]):
                    raise ValueError()
        return cast(MediaConfig, config)
    except (OSError, ValueError, TypeError, KeyError):
        raise PlayTVError(localized("service.invalid_game_configuration_check_config_play", spoken=True)) from None


def read_skill(config: MediaConfig, base_dir: str | Path | None = None) -> str:
    """Read the bounded local instructions used by the dedicated media worker."""
    try:
        source = Path(base_dir or ".", config["skill_file"])
        if source.stat().st_size > 100_000:
            raise ValueError()
        text = source.read_text()
        if not re.search(r"(?m)^name:\s*play-tv\s*$", text):
            raise ValueError()
        return text
    except (OSError, ValueError):
        raise PlayTVError(localized("service.the_play_tv_skill_is_missing", spoken=True)) from None


def fingerprint(config: MediaConfig, skill: str) -> str:
    """Hash the active media settings and skill so changed instructions trigger a reload."""
    return hashlib.sha256((json.dumps(config, sort_keys=True) + "\n" + skill).encode()).hexdigest()


def save_json(path: Path, value: object) -> None:
    """Publish a job or result atomically to avoid exposing partially written state."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".play-tv-")
    try:
        with os.fdopen(descriptor, "w") as target:
            json.dump(value, target, ensure_ascii=False)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


WINDOWS_ACTION = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$c = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__CONFIG__')) | ConvertFrom-Json
$mutex = New-Object System.Threading.Mutex($false, 'Local\XuponPlayTV')
$locked = $false
# The bridge consumes one JSON result per invocation. Extra fields carry the process checks.
function Reply([string]$status, [string]$message, [hashtable]$extra = @{}) {
    $r = @{status=$status; message=$message; game=$c.game; label=$c.selected.label}
    foreach($k in $extra.Keys) { $r[$k] = $extra[$k] }
    $r | ConvertTo-Json -Compress -Depth 6
}
try {
    try { $locked = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { Reply 'blocked' $c.messages.busy; exit }
    $g = $c.selected
    $missing = @(@($g.executable) + @($g.required_files) | Where-Object { !(Test-Path -LiteralPath ([Environment]::ExpandEnvironmentVariables($_)) -PathType Leaf) })
    if ($missing.Count) { Reply 'missing' $c.messages.missing; exit }
    $names = @($c.games.PSObject.Properties | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_.Value.executable) }) + @('Project64')
    $running = @(Get-Process -Name $names -ErrorAction SilentlyContinue)
    $same = @($running | Where-Object { $_.Path -eq $g.executable })
    $other = @($running | Where-Object { $_.Path -ne $g.executable })
    $sun = @(Get-Process -Name sunshine -ErrorAction SilentlyContinue)
    if ($c.mode -eq 'check') {
        Reply 'checked' $c.messages.checked @{sunshine_running=($sun.Count -gt 0); game_running=($same.Count -gt 0); other_game_running=($other.Count -gt 0)}
        exit
    }
    if ($other.Count) {
        Reply 'blocked' $c.messages.other_game
        exit
    }
    if ($same.Count -and !($same | Where-Object { $_.MainWindowTitle -match $g.window_pattern })) {
        Reply 'blocked' $c.messages.unknown_game
        exit
    }
    if ($c.destination -eq 'tv' -and !$sun.Count) {
        if (!(Test-Path -LiteralPath $c.sunshine -PathType Leaf)) { Reply 'missing' $c.messages.sunshine_missing; exit }
        $service = Get-Service -Name SunshineService -ErrorAction SilentlyContinue
        if ($service) { Start-Service -Name SunshineService }
        else { Start-Process -FilePath $c.sunshine -WorkingDirectory (Split-Path -LiteralPath $c.sunshine) | Out-Null }
        Start-Sleep -Milliseconds 1500
        if (!(Get-Process -Name sunshine -ErrorAction SilentlyContinue)) { Reply 'error' $c.messages.sunshine_failed; exit }
    }
    $reused = $same.Count -gt 0
    if (!$reused) {
        $directory = if ($g.working_directory) { $g.working_directory } else { [IO.Path]::GetDirectoryName($g.executable) }
        $start = @{ FilePath=$g.executable; WorkingDirectory=$directory; PassThru=$true }
        if ($g.arguments.Count) { $start.ArgumentList = @($g.arguments | ForEach-Object { '"' + $_ + '"' }) }
        $started = Start-Process @start
        for($i=0; $i -lt 20; $i++) {
            Start-Sleep -Milliseconds 500
            $same = @(Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($g.executable)) -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $g.executable })
            if ($same | Where-Object { $_.MainWindowHandle -ne 0 }) { break }
        }
    }
    if (!$same.Count) { Reply 'error' $c.messages.game_closed; exit }
    $window = @($same | Where-Object { $_.MainWindowHandle -ne 0 })
    # Bring only the requested game to the foreground and leave its keyboard input alone.
    $focused = $false
    if ($window.Count) {
        try { $focused = (New-Object -ComObject WScript.Shell).AppActivate([int]$window[0].Id) } catch {}
    }
    $status = if ($reused) { 'already_running' } elseif ($window.Count) { 'started' } else { 'starting' }
    $message = if ($reused) { $c.messages.already_open } else { $c.messages.launched }
    $next = if ($c.destination -eq 'tv') { $c.messages.tv_next } else { $c.messages.pc_next }
    Reply $status $message @{sunshine_running=(@(Get-Process -Name sunshine -ErrorAction SilentlyContinue).Count -gt 0); window_visible=($window.Count -gt 0); focused=$focused; destination=$c.destination; next_step=$next}
} catch {
    Reply 'error' $c.messages.failed
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
'''


def valid_result(data: object, game: str) -> TypeGuard[dict[str, object]]:
    """Require an allowed result status and a matching requested game."""
    return (isinstance(data, dict) and data.get("game") == game and data.get("status") in (
            "checked", "started", "starting", "already_running", "blocked", "missing", "error"))


def windows_action(config: MediaConfig, game: str, mode: str = "launch",
                   destination: str | None = None) -> dict[str, object]:
    """Start or check the configured Windows action and return its observed result."""
    if game not in GAMES or mode not in ("check", "launch"):
        raise PlayTVError(localized("service.invalid_game_request", spoken=True))
    if game == "majora" and "project64" in config["games"][game]["executable"].casefold():
        raise PlayTVError(localized("service.project64_is_blocked_for_majora_s", spoken=True))
    if mode == "launch" and destination not in ("pc", "tv"):
        raise PlayTVError(localized("client.would_you_like_to_play_on", spoken=True))
    executable = shutil.which("powershell.exe")
    if not executable:
        raise PlayTVError(localized("service.windows_powershell_was_not_found_in", spoken=True))
    payload: dict[str, object] = dict(game=game, selected=config["games"][game], games=config["games"],
                   sunshine=config["sunshine"], mode=mode, destination=destination)
    payload["messages"] = {name: localized(f"media.{name}", spoken=True) for name in (
            'busy', 'missing', 'checked', 'other_game',
            'unknown_game', 'sunshine_missing', 'sunshine_failed', 'game_closed',
            'already_open', 'launched', 'tv_next', 'pc_next',
            'failed',
    )}
    encoded_config = base64.b64encode(json.dumps(payload).encode()).decode("ascii")
    encoded = base64.b64encode(WINDOWS_ACTION.replace("__CONFIG__", encoded_config).encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run([executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
        data: object = json.loads(result.stdout.decode("utf-8-sig"))
        if result.returncode or not valid_result(data, game):
            raise ValueError()
        return data
    except subprocess.TimeoutExpired:
        raise PlayTVError(localized("service.windows_timed_out_check_whether_the", spoken=True)) from None
    except (OSError, ValueError):
        raise PlayTVError(localized("service.unable_to_verify_the_windows_action", spoken=True)) from None


def run_job(path: str | Path) -> dict[str, object]:
    """The journal and file lock make duplicate model commands idempotent."""
    import fcntl
    path = Path(path)
    with path.with_suffix(".lock").open("a+") as handle:
        os.fchmod(handle.fileno(), 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        job = json.loads(path.read_text())
        cached: object = job.get("result")
        if cached is not None:
            if valid_result(cached, job["game"]):
                return cached
            return dict(status="error", game=job["game"],
                        message=localized("service.unable_to_verify_the_windows_action", spoken=True))
        if job.get("state") != "pending":
            return dict(status="error", game=job["game"], message=localized("service.this_action_has_started_check_the", spoken=True))
        job["state"] = "running"
        save_json(path, job)
        try:
            if not job.get("fingerprint"):
                raise PlayTVError(localized("service.this_request_uses_outdated_settings_make", spoken=True))
            current = load_config(job["config_file"]) if job.get("config_file") else job["config"]
            if fingerprint(current, read_skill(current, job.get("config_root"))) != job["fingerprint"]:
                raise PlayTVError(localized("service.the_skill_or_configuration_changed_during", spoken=True))
            result = windows_action(current, job["game"], job["mode"], job.get("destination"))
        except PlayTVError as error:
            result = dict(status="error", game=job["game"], message=str(error))
        job.update(state="done", result=result)
        save_json(path, job)
        return result


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "run-job":
        print(json.dumps(run_job(sys.argv[2]), ensure_ascii=False))
    elif len(sys.argv) == 2 and sys.argv[1] == "check":
        config = load_config()
        for game in GAMES:
            print(json.dumps(windows_action(config, game, "check"), ensure_ascii=False))
    else:
        raise SystemExit("Usage: python -m xupon.features.media_control.service check | run-job JOB_FILE")
