"""Ponte limitada para a skill play-tv; nenhum comando vem da fala ou do modelo."""

import base64
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

GAMES = ("ocarina_classico", "breath_of_the_wild", "ocarina_remake", "majora")


class PlayTVError(RuntimeError):
    pass


def load_config(path="config/play-tv.json"):
    try:
        config = json.loads(Path(path).read_text())
        if type(config.get("enabled")) is not bool or set(config["games"]) != set(GAMES):
            raise ValueError()
        for key in ("skill_file", "state_directory", "sunshine"):
            if not isinstance(config[key], str) or not config[key].strip():
                raise ValueError()
        for game in config["games"].values():
            if not all(isinstance(game.get(key), str) and game[key] for key in ("label", "executable", "window_pattern")):
                raise ValueError()
            if "working_directory" in game and (not isinstance(game["working_directory"], str) or not game["working_directory"].strip()):
                raise ValueError()
            for key in ("arguments", "required_files"):
                if not isinstance(game[key], list) or any(not isinstance(item, str) or '"' in item or "\x00" in item for item in game[key]):
                    raise ValueError()
        return config
    except (OSError, ValueError, TypeError, KeyError):
        raise PlayTVError("Confira config/play-tv.json: configuração de jogos inválida.") from None


def read_skill(config):
    try:
        source = Path(config["skill_file"])
        if source.stat().st_size > 100_000:
            raise ValueError()
        text = source.read_text()
        if not re.search(r"(?m)^name:\s*play-tv\s*$", text):
            raise ValueError()
        return text
    except (OSError, ValueError):
        raise PlayTVError("A skill play-tv não foi encontrada ou está inválida.") from None


def fingerprint(config, skill):
    return hashlib.sha256((json.dumps(config, sort_keys=True) + "\n" + skill).encode()).hexdigest()


def save_json(path, value):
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
function Reply($status, $message, $extra = @{}) {
    $r = @{status=$status; message=$message; game=$c.game; label=$c.selected.label}
    foreach($k in $extra.Keys) { $r[$k] = $extra[$k] }
    $r | ConvertTo-Json -Compress -Depth 6
}
try {
    try { $locked = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { Reply 'blocked' 'Outra ação Play TV está em andamento. Aguarde a conclusão.'; exit }
    $g = $c.selected
    $missing = @(@($g.executable) + @($g.required_files) | Where-Object { !(Test-Path -LiteralPath ([Environment]::ExpandEnvironmentVariables($_)) -PathType Leaf) })
    if ($missing.Count) { Reply 'missing' 'Um arquivo necessário ao jogo não foi encontrado. Confira os caminhos em config/play-tv.json.'; exit }
    $names = @($c.games.PSObject.Properties | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_.Value.executable) }) + @('Project64')
    $running = @(Get-Process -Name $names -ErrorAction SilentlyContinue)
    $same = @($running | Where-Object { $_.Path -eq $g.executable })
    $other = @($running | Where-Object { $_.Path -ne $g.executable })
    $sun = @(Get-Process -Name sunshine -ErrorAction SilentlyContinue)
    if ($c.mode -eq 'check') {
        Reply 'checked' 'Arquivos do jogo verificados; nenhum aplicativo foi iniciado.' @{sunshine_running=($sun.Count -gt 0); game_running=($same.Count -gt 0); other_game_running=($other.Count -gt 0)}
        exit
    }
    if ($other.Count) {
        Reply 'blocked' 'Outro jogo ou emulador já está aberto. Salve seu progresso e feche-o antes de abrir este jogo.'
        exit
    }
    if ($same.Count -and !($same | Where-Object { $_.MainWindowTitle -match $g.window_pattern })) {
        Reply 'blocked' 'O emulador já está aberto, mas não confirmei qual jogo está carregado. Confira a janela antes de continuar.'
        exit
    }
    if ($c.destination -eq 'tv' -and !$sun.Count) {
        if (!(Test-Path -LiteralPath $c.sunshine -PathType Leaf)) { Reply 'missing' 'Sunshine não foi encontrado.'; exit }
        $service = Get-Service -Name SunshineService -ErrorAction SilentlyContinue
        if ($service) { Start-Service -Name SunshineService }
        else { Start-Process -FilePath $c.sunshine -WorkingDirectory (Split-Path -LiteralPath $c.sunshine) | Out-Null }
        Start-Sleep -Milliseconds 1500
        if (!(Get-Process -Name sunshine -ErrorAction SilentlyContinue)) { Reply 'error' 'Não foi possível iniciar o Sunshine.'; exit }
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
    if (!$same.Count) { Reply 'error' 'O jogo encerrou durante a inicialização.'; exit }
    $window = @($same | Where-Object { $_.MainWindowHandle -ne 0 })
    # Foca somente o jogo solicitado; não envia teclas nem escolhe saves.
    $focused = $false
    if ($window.Count) {
        try { $focused = (New-Object -ComObject WScript.Shell).AppActivate([int]$window[0].Id) } catch {}
    }
    $status = if ($reused) { 'already_running' } elseif ($window.Count) { 'started' } else { 'starting' }
    $message = if ($reused) { 'O jogo já estava aberto; mantive a sessão atual.' } else { 'Iniciei o aplicativo do jogo no PC.' }
    $next = if ($c.destination -eq 'tv') { 'Abra o Moonlight na TV e escolha este PC e Desktop. Se necessário, selecione a janela do jogo no PC. Escolha seu save no jogo. Imagem, som e controle na TV ainda precisam ser conferidos.' } else { 'Use a janela do jogo no PC e escolha seu save. Não alterei a transmissão para a TV.' }
    Reply $status $message @{sunshine_running=(@(Get-Process -Name sunshine -ErrorAction SilentlyContinue).Count -gt 0); window_visible=($window.Count -gt 0); focused=$focused; destination=$c.destination; next_step=$next}
} catch {
    Reply 'error' 'Não foi possível preparar o jogo no Windows. Confira o Sunshine e a instalação do jogo.'
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
'''


def windows_action(config, game, mode="launch", destination=None):
    if game not in GAMES or mode not in ("check", "launch"):
        raise PlayTVError("Pedido de jogo inválido.")
    if game == "majora" and "project64" in config["games"][game]["executable"].casefold():
        raise PlayTVError("Project64 está bloqueado para Majora's Mask. Configure Zelda 64: Recompiled.")
    if mode == "launch" and destination not in ("pc", "tv"):
        raise PlayTVError("Você quer jogar na TV ou diretamente no PC?")
    executable = shutil.which("powershell.exe")
    if not executable:
        raise PlayTVError("PowerShell do Windows não encontrado no WSL.")
    payload = dict(game=game, selected=config["games"][game], games=config["games"],
                   sunshine=config["sunshine"], mode=mode, destination=destination)
    encoded_config = base64.b64encode(json.dumps(payload).encode()).decode("ascii")
    encoded = base64.b64encode(WINDOWS_ACTION.replace("__CONFIG__", encoded_config).encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run([executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
        data = json.loads(result.stdout.decode("utf-8-sig"))
        if result.returncode or not isinstance(data, dict) or data.get("game") != game or data.get("status") not in (
                "checked", "started", "starting", "already_running", "blocked", "missing", "error"):
            raise ValueError()
        return data
    except subprocess.TimeoutExpired:
        raise PlayTVError("O Windows demorou para responder. Confira se o jogo abriu; a ação não será repetida automaticamente.") from None
    except (OSError, ValueError):
        raise PlayTVError("Não foi possível verificar a ação no Windows.") from None


def run_job(path):
    """Journal + flock impedem repetição mesmo se o modelo chamar o comando duas vezes."""
    import fcntl
    path = Path(path)
    with path.with_suffix(".lock").open("a+") as handle:
        os.fchmod(handle.fileno(), 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        job = json.loads(path.read_text())
        if job.get("result"):
            return job["result"]
        if job.get("state") != "pending":
            return dict(status="error", game=job["game"], message="A ação já começou. Confira o PC; ela não será repetida automaticamente.")
        job["state"] = "running"
        save_json(path, job)
        try:
            if not job.get("fingerprint"):
                raise PlayTVError("Este pedido usa uma configuração antiga. Faça um novo pedido ao Xupon.")
            current = load_config(job["config_file"]) if job.get("config_file") else job["config"]
            if fingerprint(current, read_skill(current)) != job["fingerprint"]:
                raise PlayTVError("A skill ou a configuração mudou durante este pedido. Faça um novo pedido para usar a versão atual.")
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
        raise SystemExit("Use: python/play_tv.py check")
