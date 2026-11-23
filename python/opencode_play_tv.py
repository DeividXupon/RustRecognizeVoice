"""Agente de jogos separado da pesquisa, com uma ação Windows por pedido."""

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import uuid

import httpx

from opencode_research import OpenCodeResearch, ResearchError, MODEL, load_settings, server_config
from play_tv import GAMES, PlayTVError, load_config, save_json, read_skill, fingerprint

AGENT = "xupon-play-tv"
INSTRUCTION = (
    "Você executa a skill play-tv para o Xupon. Carregue a skill play-tv com a ferramenta skill. "
    "Confira a skill atual e o plano de execução fornecido antes de qualquer ação. "
    "Se o executável, argumentos ou destino conflitar com a skill, NÃO execute: explique o conflito. "
    "O usuário já solicitou preparar o jogo e informou o destino (TV ou PC). A ponte Windows implementa a abertura "
    "e verifica processos/arquivos sem fechar jogos, alterar saves, pareamentos ou configurações. "
    "Execute somente o comando exato fornecido pelo aplicativo, uma vez. Não componha comandos, "
    "não use outros programas/ferramentas e não tente ajustar o Windows por conta própria. "
    "Se houver outro jogo aberto ou faltar arquivo, relate o resultado e pare. "
    "O modo check só verifica arquivos e processos: não inicia aplicativos e dispensa destino, pois é diagnóstico. "
    "Depois do comando, responda brevemente em português com o resultado observado. "
    "Não afirme que imagem, áudio ou controles da TV foram testados. Não escolha saves."
)


class OpenCodePlayTV(OpenCodeResearch):
    def __init__(self, config=None):
        self.config_file = str(Path("config/play-tv.json").resolve()) if config is None else None
        self.config = config if config is not None else load_config()
        self._current_fingerprint = None
        self._skill_text = None
        self.state_directory = Path(self.config["state_directory"]).resolve()
        settings = {**load_settings(), "enabled": self.config["enabled"], "prefer_free": False,
                    "session_directory": str(self.state_directory / "opencode"),
                    "timeout_seconds": 90, "max_steps": 5}
        super().__init__(settings)

    def _server_config(self, root):
        try:
            skill = self._skill_text if self._skill_text is not None else read_skill(self.config)
            directory = root / "skills" / "play-tv"
            directory.mkdir(parents=True, mode=0o700)
            destination = directory / "SKILL.md"
            destination.write_text(skill)
            destination.chmod(0o600)
        except (OSError, ValueError, PlayTVError):
            raise ResearchError("A skill play-tv não foi encontrada ou está inválida. Confira config/play-tv.json.") from None
        config = server_config(self.settings)
        access = {"*": "deny", "skill": {"*": "deny", "play-tv": "allow"}, "bash": "ask"}
        config.update(default_agent=AGENT, permission=access, skills={"paths": [str(root / "skills")]})
        config["agent"] = {name: value for name, value in config["agent"].items() if name in ("title", "summary", "compaction")}
        config["agent"][AGENT] = dict(description="Abrir jogos no Windows usando play-tv", mode="primary",
                                    model=MODEL, prompt=INSTRUCTION, permission=access, steps=5)
        return config

    async def _refresh(self):
        config = load_config(self.config_file) if self.config_file else self.config
        skill = read_skill(config)
        digest = fingerprint(config, skill)
        if digest != self._current_fingerprint and self._thread is not None:
            # As skills também ficam em memória no OpenCode: reinicia só este
            # serviço quando o conteúdo mudou, mantendo o microfone/pesquisa.
            await asyncio.to_thread(self._stop_process)
            await asyncio.to_thread(self._thread.join, self.settings["startup_timeout_seconds"] + 1)
            if self._thread.is_alive():
                raise PlayTVError("O serviço Play TV ainda está atualizando a skill. Tente novamente.")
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
        self.settings.update(enabled=self.enabled, session_directory=str(self.state_directory / "opencode"))

    async def execute(self, game, conversation_id=None, *, destination=None, check_only=False):
        if game not in GAMES:
            raise PlayTVError("Escolha um dos jogos cadastrados no Play TV.")
        if not check_only and destination not in ("tv", "pc"):
            raise PlayTVError("Você quer jogar na TV ou diretamente no PC?")
        if self._stopped.is_set():
            raise PlayTVError("Play TV está desativado.")
        while not self._query_lock.acquire(blocking=False):
            if self._stopped.is_set():
                raise PlayTVError("Play TV está desativado.")
            await asyncio.sleep(.02)
        try:
            await self._refresh()
            if not self.enabled:
                raise PlayTVError("Play TV está desativado.")
            return await self._execute(game, check_only, destination)
        except ResearchError as error:
            raise PlayTVError(str(error).replace("pesquisa", "ação Play TV")) from None
        except TimeoutError:
            raise PlayTVError("O serviço Play TV demorou para iniciar. Tente novamente.") from None
        finally:
            self._query_lock.release()

    async def _execute(self, game, check_only, destination):
        self.start()
        async with asyncio.timeout(self.settings["startup_timeout_seconds"] + 1):
            while not self._ready.is_set():
                await asyncio.sleep(.05)
        if self.issue:
            raise PlayTVError(self.issue)
        if self._stopped.is_set() or not self._process or self._process.poll() is not None:
            raise PlayTVError("O serviço Play TV parou. Reinicie o painel.")
        jobs = self.state_directory / "jobs"
        jobs.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.state_directory.chmod(0o700)
        jobs.chmod(0o700)
        path = jobs / (uuid.uuid4().hex + ".json")
        job = dict(state="pending", game=game, mode="check" if check_only else "launch", config=self.config,
                   config_file=self.config_file, fingerprint=self._current_fingerprint, destination=destination)
        save_json(path, job)
        command = shlex.join([sys.executable, str(Path(__file__).with_name("play_tv.py")), "run-job", str(path)])
        rules = [dict(permission="*", pattern="*", action="deny"),
                 dict(permission="skill", pattern="play-tv", action="allow"),
                 dict(permission="bash", pattern=command, action="allow")]
        session_id = None
        try:
            async with httpx.AsyncClient(base_url=self._url, auth=("xupon", self._password),
                                         timeout=httpx.Timeout(85, connect=3), trust_env=False) as client:
                try:
                    async with asyncio.timeout(85):
                        session = await self._request(client, "POST", "/session", json={
                            "title": "Xupon · Play TV", "agent": AGENT, "permission": rules})
                        session_id = session.get("id") if isinstance(session, dict) else None
                        if not isinstance(session_id, str) or not re.fullmatch(r"ses[a-zA-Z0-9_-]+", session_id):
                            session_id = None
                            raise PlayTVError("O OpenCode não criou uma sessão válida para o jogo.")
                        reply = await self._prompt(client, session_id, {
                            "agent": AGENT, "model": {"providerID": "opencode", "modelID": MODEL.split("/", 1)[1]},
                            "system": INSTRUCTION,
                            "parts": [{"type": "text", "text": (
                                f"Jogo escolhido: {game}. Modo: {job['mode']}. Destino: {destination}. "
                                "Plano da ponte: " + json.dumps(self.config["games"][game], ensure_ascii=False) + ". "
                                "Carregue play-tv. Se o plano contrariar a skill, não execute e explique. "
                                "Se estiver de acordo, execute exatamente este comando:\n" + command)}],
                        })
                finally:
                    if session_id:
                        async def cleanup():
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
            # Se a ponte ainda não começou, invalida o job antes de nova execução.
            self._cancel_pending(path)
            raise
        except (ResearchError, httpx.HTTPError, TimeoutError, PlayTVError):
            result = self._result(path)
            if result is not None:
                return result
            self._cancel_pending(path)
            raise PlayTVError("Não consegui concluir o Play TV. Confira se o jogo abriu; não vou repetir a ação automaticamente.") from None
        result = self._result(path)
        if result is None:
            self._cancel_pending(path)
            # Recusa do agente (inclusive conflito com instruções novas) é
            # mostrada, mas nunca tratada como prova de execução.
            parts = reply.get("parts", []) if isinstance(reply, dict) else []
            explanation = " ".join(p["text"] for p in parts if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str))
            return dict(status="blocked", game=game, message="Play TV não executou a ação.", detail=explanation[:1500])
        return result

    @staticmethod
    def _result(path):
        # O resultado vem da ponte, nunca de uma alegação do modelo.
        with suppress(OSError, ValueError):
            value = json.loads(path.read_text()).get("result")
            if isinstance(value, dict):
                return value
        return None

    @staticmethod
    def _cancel_pending(path):
        import fcntl
        with path.with_suffix(".lock").open("a+") as handle:
            os.fchmod(handle.fileno(), 0o600)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return  # A ação já começou; não mata o jogo nem repete a abertura.
            job = json.loads(path.read_text())
            if job["state"] == "pending":
                job["state"] = "cancelled"
                save_json(path, job)
