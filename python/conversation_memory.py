"""Contexto temporário compartilhado pelos modos de voz, persistido localmente.

Só uma pergunta aceita renova o prazo. O término da escuta e a geração da
resposta não mudam a validade da conversa. O disco é atualizado em uma thread;
o loop do microfone mantém apenas o snapshot mais recente aguardando escrita.
"""

import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import uuid
import unicodedata


SCHEMA_VERSION = 1
CLOSE_TIMEOUT_S = 1.0
_SESSION_ID = re.compile(r"[0-9a-f]{32}")
_RESET_REQUEST = re.compile(
    r"^(?:xupon\s*[,!:]?\s*)?(?:por favor[, ]+)?(?:"
    r"(?:eu\s+)?quero (?:falar|conversar) (?:de|sobre) outra coisa|"
    r"vamos (?:falar|conversar) (?:de|sobre) outra coisa|"
    r"(?:vamos mudar|quero mudar|muda|mude) de assunto|"
    r"(?:(?:vamos|quero) )?(?:comecar|comeca|comece) (?:uma nova conversa|outra conversa|do zero)|"
    r"(?:(?:quero|pode|poderia) (?:resetar|reiniciar|limpar|zerar)|reseta|resete|reinicia|reinicie|limpa|limpe|zera|zere) "
    r"(?:o (?:contexto|historico)|a (?:sessao|conversa)|nossa conversa)"
    r")(?!\s+(?:significa|quer dizer)\b)(?=$|[.!?,;:]|\s)",
)


def requests_new_conversation(text):
    """Comandos explícitos no início da fala; perguntas, citações e negações não disparam."""
    if not isinstance(text, str):
        return False
    normalized = "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                         if not unicodedata.combining(c))
    normalized = " ".join(normalized.split())
    if re.search(r"\b(?:nao (?:resete|reseta|reinicie|reinicia|apague|apaga|limpe|limpa)|sem (?:resetar|reiniciar|apagar|limpar))\b", normalized):
        return False
    return _RESET_REQUEST.match(normalized) is not None


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def from_config(config, clock=time.time):
    """Constrói a memória sem vincular a duração à janela de escuta."""
    if not isinstance(config, dict):
        raise ValueError("Confira a configuração do contexto da conversa.")
    path = config.get("conversation_file", "data/conversation.json")
    initial = config.get("conversation_initial_minutes", 60)
    extension = config.get("conversation_extension_minutes", 20)
    if (path is not None and (not isinstance(path, str) or not path.strip())
            or not _number(initial) or initial <= 0
            or not _number(extension) or extension <= 0):
        raise ValueError("Confira a configuração do contexto da conversa.")
    return ConversationMemory(
        path=path,
        clock=clock,
        initial_seconds=initial * 60,
        extension_seconds=extension * 60,
    )


class ConversationMemory:
    def __init__(self, path=None, clock=time.time, initial_seconds=3600, extension_seconds=1200):
        if (not _number(initial_seconds) or initial_seconds <= 0
                or not _number(extension_seconds) or extension_seconds <= 0):
            raise ValueError("Os prazos do contexto precisam ser positivos e finitos.")
        self.path = Path(path).expanduser() if path is not None else None
        self.clock = clock
        self.initial_seconds = initial_seconds
        self.extension_seconds = extension_seconds
        self.records = []
        self.session_id = ""
        self.started_at = None
        self.expires_at = None
        self._load_issue = self._write_issue = self._close_issue = ""
        self._condition = threading.Condition()
        self._pending = None
        self._closing = self._closed = False
        self._thread = None
        if self.path is not None:
            self._load()

    @property
    def issue(self):
        return self._close_issue or self._write_issue or self._load_issue

    def _now(self):
        now = self.clock()
        if not _number(now) or now < 0:
            raise ValueError("Relógio inválido para a validade do contexto.")
        return now

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict) or type(data.get("version")) is not int
                    or data["version"] != SCHEMA_VERSION):
                raise ValueError()
            session_id, started_at, expires_at = data.get("session_id"), data.get("started_at"), data.get("expires_at")
            records = data.get("records")
            if not isinstance(records, list) or not isinstance(session_id, str):
                raise ValueError()
            if session_id == "":
                if records or started_at is not None or expires_at is not None:
                    raise ValueError()
                return
            if (not _SESSION_ID.fullmatch(session_id) or not records
                    or not _number(started_at) or not _number(expires_at)
                    or not 0 <= started_at < expires_at):
                raise ValueError()
            seen = set()
            clean_records = []
            for record in records:
                if not isinstance(record, dict):
                    raise ValueError()
                token, question, answer = record.get("id"), record.get("question"), record.get("answer")
                if (not isinstance(token, str)
                        or not re.fullmatch(re.escape(session_id) + r":[0-9a-f]{32}", token)
                        or token in seen or not isinstance(question, str) or not question.strip()
                        or not isinstance(answer, str)):
                    raise ValueError()
                seen.add(token)
                clean_records.append(dict(id=token, question=question, answer=answer))
            self.session_id, self.started_at, self.expires_at = session_id, started_at, expires_at
            self.records = clean_records
            self.expire()
        except FileNotFoundError:
            return
        except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
            self.records = []
            self.session_id = ""
            self.started_at = self.expires_at = None
            self._load_issue = "Não foi possível restaurar o contexto salvo; uma nova conversa será iniciada."

    def _messages(self):
        messages = []
        for record in self.records:
            messages.append(dict(role="user", text=record["question"]))
            if record["answer"].strip():
                messages.append(dict(role="model", text=record["answer"]))
        return messages

    def begin(self, question):
        """Registra a pergunta e devolve o histórico anterior junto de um token."""
        if self._closed:
            raise RuntimeError("A memória da conversa já foi encerrada.")
        if not isinstance(question, str) or not question.strip():
            raise ValueError("A pergunta precisa conter texto.")
        now = self._now()
        self._expire(now)
        if requests_new_conversation(question):
            self.reset()
        history = self._messages()
        deadline = (now + self.initial_seconds if not self.session_id else
                    max(self.expires_at, now + self.extension_seconds))
        if not _number(deadline):
            raise ValueError("O prazo do contexto ultrapassou o limite válido.")
        if not self.session_id:
            self.session_id = uuid.uuid4().hex
            self.started_at = now
        self.expires_at = deadline
        token = self.session_id + ":" + uuid.uuid4().hex
        self.records.append(dict(id=token, question=question.strip(), answer=""))
        self._queue_snapshot()
        return token, history

    def update(self, token, answer):
        """Atualiza apenas uma resposta da sessão vigente, sem renovar o prazo."""
        if self._closed:
            return False
        if not isinstance(answer, str):
            raise ValueError("A resposta precisa ser texto.")
        self.expire()
        if not isinstance(token, str) or not token.startswith(self.session_id + ":") or not self.session_id:
            return False
        for record in reversed(self.records):
            if record["id"] == token:
                if record["answer"] != answer:
                    record["answer"] = answer
                    self._queue_snapshot()
                return True
        return False

    def reset(self):
        """Descarta a sessão e invalida tokens antigos, inclusive respostas atrasadas."""
        if self._closed:
            raise RuntimeError("A memória da conversa já foi encerrada.")
        self.records = []
        self.session_id = ""
        self.started_at = self.expires_at = None
        self._queue_snapshot()

    def _expire(self, now):
        if self.expires_at is None or now < self.expires_at:
            return False
        self.reset()
        return True

    def expire(self):
        return self._expire(self._now())

    @property
    def remaining_seconds(self):
        now = self._now()
        self._expire(now)
        return max(0, math.ceil(self.expires_at - now)) if self.expires_at is not None else 0

    def _queue_snapshot(self):
        if self.path is None or self._closed:
            return
        # Strings são imutáveis; cópias dos registros isolam a thread de escrita.
        snapshot = dict(version=SCHEMA_VERSION, session_id=self.session_id,
                        started_at=self.started_at, expires_at=self.expires_at,
                        records=[dict(record) for record in self.records])
        with self._condition:
            self._pending = snapshot
            if self._thread is None:
                self._thread = threading.Thread(target=self._writer, name="xupon-context", daemon=True)
                self._thread.start()
            self._condition.notify()

    def _writer(self):
        while True:
            with self._condition:
                while self._pending is None and not self._closing:
                    self._condition.wait()
                if self._pending is None:
                    return
                snapshot, self._pending = self._pending, None
            try:
                self._write_snapshot(snapshot)
            except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
                self._write_issue = "Não foi possível salvar o contexto; ele continua disponível nesta execução."
            else:
                self._write_issue = ""

    def _write_snapshot(self, snapshot):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temporary = tempfile.mkstemp(prefix="." + self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                descriptor = None
                json.dump(snapshot, output, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def close(self):
        if not self._closed:
            self.expire()
            self._closed = True
            with self._condition:
                self._closing = True
                self._condition.notify()
        if self._thread is not None:
            self._thread.join(timeout=CLOSE_TIMEOUT_S)
            if self._thread.is_alive():
                self._close_issue = "A gravação do contexto não terminou antes de encerrar."
            else:
                self._close_issue = ""
