"""Manage the local OpenCode process, research sessions, timeouts and public-source results."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Self, TextIO, TypeGuard, Unpack

import httpx

from xupon.adapters.research.opencode.evidence import (
    free_models as free_models,
    public_url as public_url,
    research_result as research_result,
)
from xupon.adapters.research.opencode.settings import (
    MODEL as MODEL, RequestOptions, ResearchSettings, ServerConfig, SessionRecord, load_settings as load_settings)
from xupon.bootstrap.regional import message as localized, regional

from xupon.features.research.errors import ResearchError

AGENT = "xupon-research"
MAX_RESPONSE_BYTES = 2_000_000
MAX_AUTH_BYTES = 262_144
PRIVATE_FETCH_PATTERNS = (
    "*://*@*", "*://localhost*", "*://*.localhost*", "*://*.local*", "*://*.internal*",
    "*://127.*", "*://0.*", "*://10.*", "*://192.168.*", "*://169.254.*",
    "*://[::1]*", "*://[::]*", "*://[fc*", "*://[fd*", "*://[fe80:*",
    *(f"*://172.{number}.*" for number in range(16, 32)),
)
INSTRUCTION = localized("research.prompt", spoken=True, language=regional().speech_language)



def _credential_string(value: object) -> TypeGuard[str]:
    """Accept only a bounded nonempty credential without whitespace or control characters."""
    return (isinstance(value, str) and 1 <= len(value) <= 16_384
            and not any(character.isspace() or ord(character) < 32 or ord(character) == 127
                        for character in value))


def load_console_auth(path: str | Path | None = None) -> dict[str, str | int]:
    """Read only the configured console provider's credential and keep secrets out of user-facing failures."""
    if "OPENCODE_API_KEY" in os.environ:
        key = os.environ["OPENCODE_API_KEY"].strip()
        if not _credential_string(key):
            raise ResearchError(localized("client.the_opencode_console_environment_key_is"))
        return {"type": "api", "key": key}
    if path is None:
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        path = data_home / "opencode/auth.json"
    else:
        path = Path(path).expanduser()
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_AUTH_BYTES + 1)
        if len(raw) > MAX_AUTH_BYTES:
            raise ValueError()
        records = json.loads(raw)
        if not isinstance(records, dict):
            raise ValueError()
        record = records.get("opencode")
        if record is None:
            raise FileNotFoundError()
        if not isinstance(record, dict):
            raise ValueError()
        if record.get("type") == "api" and _credential_string(record.get("key")):
            return {"type": "api", "key": record["key"]}
        if (record.get("type") == "oauth" and _credential_string(record.get("access"))
                and _credential_string(record.get("refresh"))
                and type(record.get("expires")) in (int, float)
                and 0 <= record["expires"] < float("inf")):
            auth = {key: record[key] for key in ("type", "access", "refresh", "expires")}
            if isinstance(record.get("accountId"), str):
                auth["accountId"] = record["accountId"]
            return auth
        raise ValueError()
    except FileNotFoundError:
        raise ResearchError(localized("client.opencode_console_credentials_are_missing_run")) from None
    except (OSError, ValueError, TypeError, UnicodeError):
        raise ResearchError(localized("client.unable_to_read_valid_opencode_console")) from None


def write_console_auth(root: Path, auth: dict[str, str | int]) -> Path:
    """Write the selected credential into the worker's private disposable provider store."""
    data = root / "data"
    directory = data / "opencode"
    data.mkdir(mode=0o700, exist_ok=True)
    directory.mkdir(mode=0o700, exist_ok=True)
    data.chmod(0o700)
    directory.chmod(0o700)
    destination = directory / "auth.json"
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as target:
        json.dump({"opencode": auth}, target)
    return destination


def permissions() -> list[dict[str, str]]:
    """Build the ordered permission rules for this research session."""
    return ([{"permission": "*", "pattern": "*", "action": "deny"},
             {"permission": "websearch", "pattern": "*", "action": "allow"},
             {"permission": "webfetch", "pattern": "http://*", "action": "allow"},
             {"permission": "webfetch", "pattern": "https://*", "action": "allow"}]
            + [{"permission": "webfetch", "pattern": pattern, "action": "deny"}
               for pattern in PRIVATE_FETCH_PATTERNS])


def server_config(settings: ResearchSettings) -> ServerConfig:
    """Construct the provider's nested launch configuration, including its agent and restricted tools."""
    # OpenCode 1.17's config schema accepts only an action for webfetch.
    # URL patterns belong to the session PermissionRuleset, applied last.
    access = {"*": "deny", "websearch": "allow", "webfetch": "allow"}
    return {
        "model": MODEL, "small_model": MODEL, "default_agent": AGENT,
        "share": "disabled", "snapshot": False, "plugin": [], "instructions": [],
        "compaction": {"auto": False, "prune": False},
        "mcp": {}, "lsp": False, "formatter": False, "permission": access,
        "agent": {AGENT: {"description": localized("client.public_web_research_for_xupon"),
                           "mode": "primary", "model": MODEL, "prompt": INSTRUCTION,
                           "permission": access, "steps": settings["max_steps"]},
                  "title": {"disable": True}, "summary": {"disable": True},
                  "compaction": {"disable": True}},
    }


def child_environment(root: Path, password: str, config: Mapping[str, object]) -> dict[str, str]:
    """Create an isolated child environment with worker-owned config, cache and credentials."""
    # Copy only the Console credential into the private auth file. Keep unrelated keys, agents, MCP
    # servers and settings out of this service.
    env = {key: value for key, value in os.environ.items()
           if key in {"PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR",
                      "SSL_CERT_FILE", "SSL_CERT_DIR", "SYSTEMROOT"}}
    for kind in ("config", "data", "cache", "state"):
        env[f"XDG_{kind.upper()}_HOME"] = str(root / kind)
    env.update({"OPENCODE_CONFIG_CONTENT": json.dumps(config),
                "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
                "OPENCODE_DISABLE_AUTOUPDATE": "true",
                "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true",
                "OPENCODE_DISABLE_CLAUDE_CODE": "true",
                "OPENCODE_DISABLE_EXTERNAL_SKILLS": "true",
                # OpenCode 1.17 exposes this override for its own global paths;
                # unlike HOME, it does not change the parent/user environment.
                "OPENCODE_TEST_HOME": str(root),
                "OPENCODE_DISABLE_SHARE": "true",
                "OPENCODE_EXPERIMENTAL_EXA": "true",
                "OPENCODE_WEBSEARCH_PROVIDER": "exa",
                "OPENCODE_SERVER_USERNAME": "xupon",
                "OPENCODE_SERVER_PASSWORD": password})
    return env


class OpenCodeResearch:
    """Manage an owned research subprocess, bounded requests and optional persistent conversations."""
    def __init__(self, settings: ResearchSettings | None = None) -> None:
        """Initialize lifecycle locks and session state without starting network work."""
        self.settings = settings if settings is not None else load_settings()
        self.enabled = self.settings["enabled"]
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._root: Path | None = None
        self._url: str | None = None
        self._password = secrets.token_urlsafe(32)
        self._query_lock = threading.Lock()
        self._store: Path | None = None
        self._store_lock: TextIO | None = None
        self._session_state: SessionRecord | None = None
        self._session_checked = False
        self._message_sequence = 0
        self.issue = ""

    def _prepare_store(self) -> Path:
        """Acquire the private session lock and validate the saved session before reuse."""
        if self._store is not None:
            return self._store
        import fcntl
        handle = None
        try:
            directory = Path(self.settings.get("session_directory", "data/opencode-research")).resolve()
            directory.mkdir(parents=True, mode=0o700, exist_ok=True)
            directory.chmod(0o700)
            handle = (directory / ".lock").open("a+")
            os.fchmod(handle.fileno(), 0o600)
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = directory / "session.json"
            state = None
            if path.exists():
                if path.stat().st_size > 65536:
                    raise ValueError()
                state = json.loads(path.read_text())
                if state is not None and (
                    not isinstance(state, dict) or state.get("version") != 1
                    or not re.fullmatch(r"[0-9a-f]{32}", str(state.get("conversation_id", "")))
                    or not re.fullmatch(r"ses[a-zA-Z0-9_-]+", str(state.get("session_id", "")))
                    or (state.get("pending_message") is not None
                        and not re.fullmatch(r"msg[a-zA-Z0-9_-]+", str(state["pending_message"])))
                ):
                    raise ValueError()
            self._store, self._store_lock, self._session_state = directory, handle, state
            return directory
        except (OSError, ValueError, TypeError):
            if handle is not None:
                handle.close()
            raise ResearchError(localized("client.unable_to_open_research_context_check")) from None

    def _save_session(self) -> None:
        """Serialize persistence with shutdown so a late rollback cannot overwrite detached state."""
        # Legacy close can race an in-flight abort. Old callbacks must finish writing before the
        # directory lock is released.
        with self._lock:
            if self._store_lock is None:
                raise ResearchError(localized("client.research_context_is_closed"))
            self._write_session()

    def _write_session(self) -> None:
        """Atomically persist the worker's current session record."""
        temporary = None
        try:
            assert self._store is not None
            descriptor, temporary = tempfile.mkstemp(prefix=".session-", dir=self._store)
            with os.fdopen(descriptor, "w") as target:
                json.dump(self._session_state, target)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self._store / "session.json")
        except OSError:
            raise ResearchError(localized("client.unable_to_save_research_context")) from None
        finally:
            if temporary is not None:
                with suppress(OSError):
                    os.unlink(temporary)

    def _release_store(self) -> None:
        """Release the file lock guarding the owned conversation directory."""
        with self._lock:
            if self._store_lock is not None:
                self._store_lock.close()
                self._store_lock = None

    def start(self) -> Self:
        """Launch the worker in the background once and return this service."""
        with self._lock:
            if self._thread is None and not self._stopped.is_set() and self.enabled:
                self._thread = threading.Thread(target=self._launch, name="opencode-start", daemon=True)
                self._thread.start()
        return self

    def _launch(self) -> None:
        """Prepare temporary state, start the subprocess and signal readiness or a sanitized startup failure."""
        try:
            executable = shutil.which("opencode")
            if not executable:
                candidate = Path.home() / ".opencode/bin/opencode"
                executable = str(candidate) if candidate.is_file() else None
            if not executable:
                raise ResearchError(localized("client.opencode_is_missing_install_its_cli"))
            root = Path(tempfile.mkdtemp(prefix="xupon-opencode-"))
            self._root = root
            write_console_auth(root, load_console_auth(self.settings.get("credentials_file")))
            env = child_environment(root, self._password, self._server_config(root))
            store = self._prepare_store()
            env["OPENCODE_DB"] = str(store / "opencode.db")
            # Native sessions remember their working directory across restarts. Keep it available
            # for resumed inference.
            workspace = store / "workspace"
            workspace.mkdir(mode=0o700, exist_ok=True)
            with (root / "startup.log").open("w+") as log:
                process = subprocess.Popen(
                    [executable, "serve", "--pure", "--hostname", "127.0.0.1", "--port", "0"],
                    cwd=workspace, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    start_new_session=True,
                    umask=0o077,
                )
                with self._lock:
                    self._process = process
                deadline = time.monotonic() + self.settings["startup_timeout_seconds"]
                while not self._stopped.is_set() and time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise ResearchError(localized("client.opencode_failed_to_start_check_the"))
                    log.seek(0)
                    match = re.search(r"http://127\.0\.0\.1:(\d+)", log.read(32768))
                    if match:
                        self._url = match.group()
                        with httpx.Client(base_url=self._url, auth=("xupon", self._password),
                                          timeout=3, trust_env=False) as client:
                            response = client.get("/global/health")
                            if response.status_code == 200 and response.json().get("healthy"):
                                # Health is global and can succeed even when the
                                # location/agent configuration is invalid.
                                agents = client.get("/agent")
                                if agents.status_code != 200:
                                    raise ResearchError(localized("client.research_settings_are_incompatible_with_the"))
                                return
                    self._stopped.wait(.1)
                if not self._stopped.is_set():
                    raise ResearchError(localized("client.opencode_timed_out_during_startup"))
        except ResearchError as error:
            self.issue = str(error)
        except Exception:
            self.issue = localized("client.unable_to_start_opencode_research")
        finally:
            self._ready.set()
            if self.issue or self._stopped.is_set():
                self._stop_process()
                if self._root is not None:
                    shutil.rmtree(self._root, ignore_errors=True)
                self._release_store()

    def _server_config(self, root: Path) -> ServerConfig:
        """Build the research-specific service configuration for this launch."""
        return server_config(self.settings)

    async def _request(
        self, client: httpx.AsyncClient, method: str, path: str, *, missing_ok: bool = False,
        **kwargs: Unpack[RequestOptions],
    ) -> object:
        """Read a bounded JSON response. Treat an allowed missing resource or empty success as None."""
        async with client.stream(method, path, **kwargs) as response:
            if missing_ok and response.status_code == 404:
                return None
            if response.status_code not in (200, 201, 204):
                raise ResearchError(localized("client.opencode_rejected_the_research_request_try"))
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ResearchError(localized("client.the_research_response_exceeded_its_size"))
            if response.status_code == 204:
                return None
            try:
                return json.loads(body)
            except (ValueError, UnicodeError):
                raise ResearchError(localized("client.opencode_returned_an_invalid_response")) from None

    async def reset_conversation(self, conversation_id: str) -> None:
        """Detach the matching local session before attempting cleanup on its owned server."""
        if not isinstance(conversation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", conversation_id):
            raise ResearchError(localized("client.the_conversation_context_is_invalid"))
        if not self.enabled or self._stopped.is_set():
            return
        # The service starts with the panel. Reset only clears state and issues no model queries.
        self.start()
        try:
            async with asyncio.timeout(self.settings["startup_timeout_seconds"] + 1):
                while not self._ready.is_set():
                    await asyncio.sleep(.05)
            if self.issue:
                raise ResearchError(self.issue)
            while not self._query_lock.acquire(blocking=False):
                if self._stopped.is_set():
                    return
                await asyncio.sleep(.02)
            try:
                self._prepare_store()
                state = self._session_state
                if state is None or state["conversation_id"] == conversation_id:
                    return
                self._session_state = None
                try:
                    self._save_session()
                except ResearchError:
                    self._session_state = state
                    raise
                self._session_checked = False
                if self._url is None:
                    return
                async with httpx.AsyncClient(base_url=self._url, auth=("xupon", self._password),
                                             timeout=3, trust_env=False) as client:
                    async with asyncio.timeout(6):
                        await self._request(client, "POST", f"/session/{state['session_id']}/abort", missing_ok=True)
                        await self._request(client, "DELETE", f"/session/{state['session_id']}", missing_ok=True)
            finally:
                self._query_lock.release()
        except (ResearchError, OSError, httpx.HTTPError, TimeoutError):
            raise ResearchError(localized("client.new_context_is_ready_cleanup_of")) from None

    async def search(self, query: str, conversation_id: str | None = None) -> dict[str, object]:
        """Serialize searches and preserve a session only for a valid conversation identifier."""
        if conversation_id is not None and (
                not isinstance(conversation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", conversation_id)):
            raise ResearchError(localized("client.the_conversation_context_is_invalid"))
        # Legacy calls can cross event loops. Hold the lock through abort and rollback before
        # reusing the session.
        while not self._query_lock.acquire(blocking=False):
            if self._stopped.is_set():
                raise ResearchError(localized("client.web_research_is_disabled"))
            await asyncio.sleep(.02)
        try:
            return await self._search(query, conversation_id)
        finally:
            self._query_lock.release()

    async def _search(self, query: str, conversation_id: str | None) -> dict[str, object]:
        """Divide the request budget among eligible models while preserving fallback time."""
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1200:
            raise ResearchError(localized("client.invalid_research_query"))
        if not self.enabled or self._stopped.is_set():
            raise ResearchError(localized("client.web_research_is_disabled"))
        self.start()
        deadline = time.monotonic() + self.settings["timeout_seconds"]
        attempts = []
        catalog_issue = ""
        try:
            async with asyncio.timeout(min(self.settings["timeout_seconds"],
                                           self.settings["startup_timeout_seconds"] + 1)):
                while not self._ready.is_set():
                    await asyncio.sleep(.05)
            if self.issue:
                raise ResearchError(self.issue)
            if not self._url or self._stopped.is_set() or not self._process or self._process.poll() is not None:
                raise ResearchError(localized("client.opencode_stopped_restart_xupon_to_search"))
            if conversation_id is not None:
                self._prepare_store()
            async with httpx.AsyncClient(base_url=self._url, auth=("xupon", self._password),
                                         timeout=httpx.Timeout(self.settings["timeout_seconds"], connect=3),
                                         trust_env=False, follow_redirects=False) as client:
                reserve = min(self.settings.get("fallback_reserve_seconds", 30),
                              self.settings["timeout_seconds"] / 2)
                candidates = []
                if self.settings.get("prefer_free", True):
                    try:
                        async with asyncio.timeout(min(5, max(.01, deadline - time.monotonic() - reserve))):
                            # Catalogues can contain credentials. Extract only free model IDs and
                            # keep the raw catalogue out of logs.
                            candidates = free_models(await self._request(client, "GET", "/config/providers"))
                    except (ResearchError, TimeoutError, httpx.HTTPError):
                        catalog_issue = localized("client.the_free_catalog_is_unavailable_using")
                models = candidates + ([] if MODEL in candidates else [MODEL])
                last_error = None
                for index, model in enumerate(models):
                    remaining = deadline - time.monotonic()
                    is_free = model in candidates
                    if is_free:
                        # Share the fallback budget across all free models. Fast failures leave
                        # time for later attempts while preserving the GLM reserve.
                        remaining_free = len(candidates) - index
                        budget = min(self.settings.get("free_attempt_seconds", 18),
                                     max(0, remaining - (reserve if MODEL not in candidates else 0))
                                     / remaining_free)
                    else:
                        budget = remaining
                    if budget <= .05:
                        attempts.append(dict(model=model, status="skipped_deadline",
                                             message=localized("client.there_is_too_little_time_left")))
                        continue
                    attempt = dict(model=model, status="failed", message="")
                    attempts.append(attempt)
                    try:
                        if conversation_id is None:
                            result = await self._attempt(client, query.strip(), model, budget)
                        else:
                            result = await self._persistent_attempt(client, query.strip(), model, budget, conversation_id)
                    except (TimeoutError, httpx.TimeoutException):
                        last_error = ResearchError(localized("client.the_model_exceeded_the_timeout_for"))
                        attempt.update(status="timeout", message=str(last_error))
                    except httpx.HTTPError:
                        last_error = ResearchError(localized("client.unable_to_connect_to_the_opencode"))
                        attempt.update(status="unavailable", message=str(last_error))
                    except ResearchError as error:
                        last_error = error
                        attempt.update(status="unavailable", message=str(error))
                    else:
                        attempt.update(status="success", message=localized("client.research_completed_with_verified_sources"))
                        result.update(model=model, free_model=is_free, attempts=attempts,
                                      catalog_issue=catalog_issue)
                        return result
                message = str(last_error) if last_error else localized("client.web_research_timed_out_try_again")
                raise ResearchError(message, attempts=attempts, catalog_issue=catalog_issue)
        except (TimeoutError, httpx.TimeoutException):
            raise ResearchError(localized("client.web_research_timed_out_try_again"),
                                attempts=attempts, catalog_issue=catalog_issue) from None
        except httpx.HTTPError:
            raise ResearchError(localized("client.unable_to_connect_to_opencode_research"),
                                attempts=attempts, catalog_issue=catalog_issue) from None

    async def _conversation_session(self, client: httpx.AsyncClient, conversation_id: str, model: str) -> str:
        """Restore or create the provider session for this conversation and roll back unfinished messages."""
        state = self._session_state
        if state is not None and state["conversation_id"] != conversation_id:
            # Conversation memory owns the UUID and its expiry. Remove only sessions created by
            # Xupon.
            session_id = state["session_id"]
            await self._request(client, "POST", f"/session/{session_id}/abort", missing_ok=True)
            await self._request(client, "DELETE", f"/session/{session_id}", missing_ok=True)
            self._session_state = state = None
            self._save_session()
            self._session_checked = False
        if state is not None and not self._session_checked:
            restored = await self._request(client, "GET", f"/session/{state['session_id']}", missing_ok=True)
            if restored is None:
                self._session_state = state = None
                self._save_session()
            elif not isinstance(restored, dict) or restored.get("id") != state["session_id"]:
                raise ResearchError(localized("client.opencode_failed_to_restore_the_research"))
            self._session_checked = True
        if state is None:
            session = await self._request(client, "POST", "/session", json={
                "title": localized("client.xupon_web_research"), "agent": AGENT, "permission": permissions(),
                "model": {"providerID": "opencode", "id": model.split("/", 1)[1]},
            })
            candidate = session.get("id") if isinstance(session, dict) else None
            if not isinstance(candidate, str) or not re.fullmatch(r"ses[a-zA-Z0-9_-]+", candidate):
                raise ResearchError(localized("client.opencode_failed_to_create_a_valid_79d2"))
            state = self._session_state = dict(version=1, conversation_id=conversation_id,
                                       session_id=candidate, pending_message=None)
            self._save_session()
            self._session_checked = True
        if state.get("pending_message"):
            # Recover work left pending by an abrupt exit during the previous call.
            await self._rollback_attempt(client)
        return state["session_id"]

    async def _rollback_attempt(self, client: httpx.AsyncClient) -> None:
        """Remove the pending message and its generated children before reusing a conversation."""
        state = self._session_state
        assert state is not None
        session_id, message_id = state["session_id"], state["pending_message"]
        await self._request(client, "POST", f"/session/{session_id}/abort", missing_ok=True)
        messages = await self._request(client, "GET", f"/session/{session_id}/message", params={"limit": 128})
        if not isinstance(messages, list):
            raise ResearchError(localized("client.unable_to_clear_the_previous_research"))
        children = []
        for message in messages:
            info = message.get("info", {}) if isinstance(message, dict) else {}
            if not isinstance(info, dict):
                raise ResearchError(localized("client.invalid_research_history"))
            if info.get("parentID") == message_id:
                ident = info.get("id")
                if not isinstance(ident, str) or not re.fullmatch(r"msg[a-zA-Z0-9_-]+", ident):
                    raise ResearchError(localized("client.invalid_research_history"))
                children.append(ident)
        for ident in reversed(children):
            await self._request(client, "DELETE", f"/session/{session_id}/message/{ident}", missing_ok=True)
        await self._request(client, "DELETE", f"/session/{session_id}/message/{message_id}", missing_ok=True)
        state["pending_message"] = None
        self._save_session()

    async def _persistent_attempt(
        self, client: httpx.AsyncClient, query: str, model: str, budget: float, conversation_id: str,
    ) -> dict[str, object]:
        """Persist the pending message ID before dispatch and commit only after validated research completes."""
        cleanup_timeout = min(1.0, budget / 8)
        try:
            async with asyncio.timeout(max(.01, budget - cleanup_timeout * 2)):
                session_id = await self._conversation_session(client, conversation_id, model)
                # Match the format and ordering of OpenCode 1.17 Identifier.ascending.
                self._message_sequence = max(self._message_sequence + 1, int(time.time() * 1000) << 12)
                message_id = f"msg_{self._message_sequence & ((1 << 48) - 1):012x}" + secrets.token_hex(7)
                assert self._session_state is not None
                self._session_state["pending_message"] = message_id
                self._save_session()
                reply = await self._prompt(client, session_id, {
                    "messageID": message_id, "agent": AGENT,
                    "model": {"providerID": "opencode", "modelID": model.split("/", 1)[1]},
                    "system": INSTRUCTION,
                    "parts": [{"type": "text", "text": localized("client.search_the_web") + query}],
                })
                info = reply.get("info", {}) if isinstance(reply, dict) else {}
                if not isinstance(info, dict) or info.get("parentID") != message_id:
                    raise ResearchError(localized("client.opencode_returned_another_research_request_s"))
                messages = await self._request(client, "GET", f"/session/{session_id}/message", params={"limit": 128})
                if not isinstance(messages, list):
                    raise ResearchError(localized("client.invalid_research_history"))
                # The model can reuse history, but only sources fetched during this attempt
                # establish fresh research.
                current = [message for message in messages if isinstance(message, dict)
                           and isinstance(message.get("info"), dict)
                           and message["info"].get("parentID") == message_id]
                result = research_result(reply, current, expected_model=model)
                self._session_state["pending_message"] = None
                try:
                    self._save_session()
                except ResearchError:
                    self._session_state["pending_message"] = message_id
                    raise
                return result
        finally:
            if self._session_state is not None and self._session_state.get("pending_message"):
                async def cleanup() -> None:
                    """Roll back the interrupted attempt within the cleanup timeout."""
                    # A failed cleanup leaves its marker in place. Clear it before sending a
                    # request to another model.
                    with suppress(Exception):
                        async with asyncio.timeout(cleanup_timeout * 2):
                            await self._rollback_attempt(client)
                task = asyncio.create_task(cleanup())
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    await task
                    raise

    async def _attempt(self, client: httpx.AsyncClient, query: str, model: str, budget: float) -> dict[str, object]:
        """Run a bounded query in a disposable session and always request cleanup."""
        session_id = None
        # Charge cleanup to the attempt budget so an unresponsive server cannot exhaust the GLM
        # reserve.
        cleanup_timeout = min(1.0, budget / 8)
        try:
            async with asyncio.timeout(max(.01, budget - cleanup_timeout * 2)):
                session = await self._request(client, "POST", "/session", json={
                    "title": localized("client.xupon_web_research"), "agent": AGENT, "permission": permissions(),
                    "model": {"providerID": "opencode", "id": model.split("/", 1)[1]},
                })
                candidate = session.get("id") if isinstance(session, dict) else None
                if not isinstance(candidate, str) or not re.fullmatch(r"ses[a-zA-Z0-9_-]+", candidate):
                    raise ResearchError(localized("client.opencode_failed_to_create_a_valid_79d2"))
                session_id = candidate
                reply = await self._prompt(client, session_id, {
                    "agent": AGENT,
                    "model": {"providerID": "opencode", "modelID": model.split("/", 1)[1]},
                    "system": INSTRUCTION,
                    "parts": [{"type": "text", "text": localized("client.search_the_web") + query}],
                })
                messages = await self._request(client, "GET", f"/session/{session_id}/message")
                return research_result(reply, messages, expected_model=model)
        finally:
            if session_id:
                # Start each attempt in a fresh session to isolate it from incomplete answers and
                # prior tool calls.
                async def cleanup() -> None:
                    """Abort and delete the disposable session, including after cancellation."""
                    for method, suffix in (("POST", "/abort"), ("DELETE", "")):
                        with suppress(Exception):
                            async with asyncio.timeout(cleanup_timeout):
                                await self._request(client, method, f"/session/{session_id}{suffix}")
                task = asyncio.create_task(cleanup())
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    await task
                    raise

    async def _prompt(self, client: httpx.AsyncClient, session_id: str, body: dict[str, object]) -> object:
        """Poll status while a prompt runs and convert quota failures into actionable retry signals."""
        request = asyncio.create_task(self._request(
            client, "POST", f"/session/{session_id}/message", json=body))
        try:
            while not request.done():
                done, _ = await asyncio.wait((request,), timeout=.5)
                if done:
                    break
                states = await self._request(client, "GET", "/session/status")
                state = states.get(session_id, {}) if isinstance(states, dict) else {}
                if state.get("type") == "retry":
                    # OpenCode retries upstream failures by default. A voice
                    # request must fail promptly instead of waiting in silence.
                    message = str(state.get("message", "")).casefold()
                    if any(word in message for word in ("free usage", "quota", "rate limit", "credits", "insufficient balance", "too many requests", "429")):
                        raise ResearchError(localized("client.opencode_console_usage_limit_reached_check"))
                    raise ResearchError(localized("client.the_requested_opencode_model_is_currently"))
            return await request
        finally:
            if not request.done():
                request.cancel()
            await asyncio.gather(request, return_exceptions=True)

    def _stop_process(self) -> None:
        """Stop the owned child process and escalate if graceful termination stalls."""
        with self._lock:
            process, self._process = self._process, None
        if process is not None and process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=2)

    def close(self) -> None:
        """Stop the service, release persistent locks and remove temporary launch state."""
        self._stopped.set()
        self._stop_process()
        if self._thread is not None:
            self._thread.join(timeout=3)
        if self._root is not None and (self._thread is None or not self._thread.is_alive()):
            shutil.rmtree(self._root, ignore_errors=True)
        if self._thread is None or not self._thread.is_alive():
            self._release_store()

    async def aclose(self) -> None:
        """Run blocking subprocess cleanup outside the caller's event loop."""
        await asyncio.to_thread(self.close)
