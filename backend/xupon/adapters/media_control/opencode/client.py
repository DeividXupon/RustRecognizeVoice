"""Run a single configured media action through a dedicated OpenCode session."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import sys
import uuid
from contextlib import suppress
from pathlib import Path

import httpx

from xupon.adapters.research.opencode.client import MODEL, OpenCodeResearch, load_settings, server_config
from xupon.adapters.research.opencode.settings import ResearchSettings, ServerConfig
from xupon.bootstrap.regional import message as localized, regional
from xupon.features.media_control.service import (
    GAMES, MediaConfig, PlayTVError, fingerprint, load_config, read_skill, save_json)
from xupon.features.research.errors import ResearchError

AGENT = "xupon-play-tv"
INSTRUCTION = localized("media.prompt", spoken=True, language=regional().speech_language)


class OpenCodePlayTV(OpenCodeResearch):
    """Run one allowlisted media action in a separate worker-owned OpenCode session."""
    def __init__(self, config: MediaConfig | None = None) -> None:
        """Load media settings and allocate a separate persistent state directory."""
        self.config_file = str(Path("config/play-tv.json").resolve()) if config is None else None
        self.config = config if config is not None else load_config()
        self._current_fingerprint: str | None = None
        self._skill_text: str | None = None
        self.state_directory = Path(self.config["state_directory"]).resolve()
        settings: ResearchSettings = {**load_settings(), "enabled": self.config["enabled"], "prefer_free": False,
                    "session_directory": str(self.state_directory / "opencode"),
                    "timeout_seconds": 90, "max_steps": 5}
        super().__init__(settings)

    def _server_config(self, root: Path) -> ServerConfig:
        """Install the selected media skill and configure the worker's permitted action."""
        try:
            skill = self._skill_text if self._skill_text is not None else read_skill(self.config)
            directory = root / "skills" / "play-tv"
            directory.mkdir(parents=True, mode=0o700)
            destination = directory / "SKILL.md"
            destination.write_text(skill)
            destination.chmod(0o600)
        except (OSError, ValueError, PlayTVError):
            raise ResearchError(localized("client.the_play_tv_skill_is_missing")) from None
        config = server_config(self.settings)
        access = {"*": "deny", "skill": {"*": "deny", "play-tv": "allow"}, "bash": "ask"}
        config["default_agent"] = AGENT
        config["permission"] = access
        config["skills"] = {"paths": [str(root / "skills")]}
        config["agent"] = {name: value for name, value in config["agent"].items() if name in ("title", "summary", "compaction")}
        config["agent"][AGENT] = dict(description=localized("client.launch_windows_games_using_play_tv"), mode="primary",
                                    model=MODEL, prompt=INSTRUCTION, permission=access, steps=5)
        return config

    async def _refresh(self) -> None:
        """Reload settings and skill text and restart the service when their fingerprint changes."""
        config = load_config(self.config_file) if self.config_file else self.config
        skill = read_skill(config)
        digest = fingerprint(config, skill)
        if digest != self._current_fingerprint and self._thread is not None:
            # OpenCode caches skills in memory. Restart only the media service when its skills
            # change.
            await asyncio.to_thread(self._stop_process)
            await asyncio.to_thread(self._thread.join, self.settings["startup_timeout_seconds"] + 1)
            if self._thread.is_alive():
                raise PlayTVError(localized("client.play_tv_is_updating_the_skill"))
            self._release_store()
            if self._root is not None:
                shutil.rmtree(self._root, ignore_errors=True)
            self._thread = self._root = self._store = self._url = None
            self._session_state = None
            self._ready.clear()
            self.issue = ""
        self.config, self._skill_text, self._current_fingerprint = config, skill, digest
        self.enabled = config["enabled"]
        self.state_directory = Path(config["state_directory"]).resolve()
        self.settings.update({"enabled": self.enabled, "session_directory": str(self.state_directory / "opencode")})

    async def execute(
        self, game: str, conversation_id: str | None = None, *, destination: str | None = None,
        check_only: bool = False,
    ) -> dict[str, object]:
        """Validate game and destination and serialize a single media request."""
        if game not in GAMES:
            raise PlayTVError(localized("client.choose_a_game_configured_in_play"))
        if not check_only and destination not in ("tv", "pc"):
            raise PlayTVError(localized("client.would_you_like_to_play_on"))
        if self._stopped.is_set():
            raise PlayTVError(localized("client.play_tv_is_disabled"))
        while not self._query_lock.acquire(blocking=False):
            if self._stopped.is_set():
                raise PlayTVError(localized("client.play_tv_is_disabled"))
            await asyncio.sleep(.02)
        try:
            await self._refresh()
            if not self.enabled:
                raise PlayTVError(localized("client.play_tv_is_disabled"))
            return await self._execute(game, check_only, destination)
        except ResearchError as error:
            raise PlayTVError(str(error).replace("pesquisa", localized("client.play_tv_operation"))) from None
        except TimeoutError:
            raise PlayTVError(localized("client.play_tv_timed_out_during_startup")) from None
        finally:
            self._query_lock.release()

    async def _execute(self, game: str, check_only: bool, destination: str | None) -> dict[str, object]:
        """Track a local job result and clean up the owned remote session after dispatch."""
        self.start()
        async with asyncio.timeout(self.settings["startup_timeout_seconds"] + 1):
            while not self._ready.is_set():
                await asyncio.sleep(.05)
        if self.issue:
            raise PlayTVError(self.issue)
        if self._stopped.is_set() or not self._process or self._process.poll() is not None:
            raise PlayTVError(localized("client.play_tv_stopped_restart_xupon"))
        jobs = self.state_directory / "jobs"
        jobs.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.state_directory.chmod(0o700)
        jobs.chmod(0o700)
        path = jobs / (uuid.uuid4().hex + ".json")
        job = dict(state="pending", game=game, mode="check" if check_only else "launch", config=self.config,
                   config_file=self.config_file, config_root=str(Path.cwd()),
                   fingerprint=self._current_fingerprint, destination=destination)
        save_json(path, job)
        prefs = regional()
        command = shlex.join([sys.executable, "-I", str(Path(__file__).resolve().with_name("job_runner.py")),
                              str(Path.cwd()), prefs.ui_language, prefs.speech_language, str(path)])
        rules = [dict(permission="*", pattern="*", action="deny"),
                 dict(permission="skill", pattern="play-tv", action="allow"),
                 dict(permission="bash", pattern=command, action="allow")]
        session_id = None
        try:
            if self._url is None:
                raise ResearchError(localized("client.opencode_stopped_restart_xupon_to_search"))
            async with httpx.AsyncClient(base_url=self._url, auth=("xupon", self._password),
                                         timeout=httpx.Timeout(85, connect=3), trust_env=False) as client:
                try:
                    async with asyncio.timeout(85):
                        session = await self._request(client, "POST", "/session", json={
                            "title": "Xupon · Play TV", "agent": AGENT, "permission": rules})
                        session_id = session.get("id") if isinstance(session, dict) else None
                        if not isinstance(session_id, str) or not re.fullmatch(r"ses[a-zA-Z0-9_-]+", session_id):
                            session_id = None
                            raise PlayTVError(localized("client.opencode_failed_to_create_a_valid"))
                        reply = await self._prompt(client, session_id, {
                            "agent": AGENT, "model": {"providerID": "opencode", "modelID": MODEL.split("/", 1)[1]},
                            "system": INSTRUCTION,
                            "parts": [{"type": "text", "text": (
                                localized("client.selected_game_mode_destination_bridge_plan", game=game, value2=job['mode'], destination=destination) + json.dumps(self.config["games"][game], ensure_ascii=False) + localized("client.load_play_tv_if_the_plan") + command)}],
                        })
                finally:
                    if session_id:
                        async def cleanup() -> None:
                            """Abort and remove the temporary session while retaining any action already started."""
                            for method, suffix in (("POST", "/abort"), ("DELETE", "")):
                                with suppress(Exception):
                                    async with asyncio.timeout(1):
                                        await self._request(client, method, f"/session/{session_id}{suffix}")
                        task = asyncio.create_task(cleanup())
                        try:
                            await asyncio.shield(task)
                        except asyncio.CancelledError:
                            await task
                            raise
        except asyncio.CancelledError:
            # Invalidate an unstarted bridge job before accepting a replacement.
            self._cancel_pending(path)
            raise
        except (ResearchError, httpx.HTTPError, TimeoutError, PlayTVError):
            result = self._result(path)
            if result is not None:
                return result
            self._cancel_pending(path)
            raise PlayTVError(localized("client.play_tv_could_not_finish_check")) from None
        result = self._result(path)
        if result is None:
            self._cancel_pending(path)
            # Show an agent refusal even when it conflicts with newer instructions. Only the bridge
            # proves execution.
            parts = reply.get("parts", []) if isinstance(reply, dict) else []
            explanation = " ".join(p["text"] for p in parts if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str))
            return dict(status="blocked", game=game, message=localized("client.play_tv_did_not_perform_the"), detail=explanation[:1500])
        return result

    @staticmethod
    def _result(path: Path) -> dict[str, object] | None:
        """Read a completed job result when the local file contains an object."""
        # Use the bridge receipt as the result of the action.
        with suppress(OSError, ValueError):
            value = json.loads(path.read_text()).get("result")
            if isinstance(value, dict):
                return value
        return None

    @staticmethod
    def _cancel_pending(path: Path) -> None:
        """Cancel only a job that has yet to start its external action."""
        import fcntl
        with path.with_suffix(".lock").open("a+") as handle:
            os.fchmod(handle.fileno(), 0o600)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return  # The action already started. Leave its process running and avoid launching a second copy.
            job = json.loads(path.read_text())
            if job["state"] == "pending":
                job["state"] = "cancelled"
                save_json(path, job)
