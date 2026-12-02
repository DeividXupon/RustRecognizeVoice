"""Recognize an explicit reset without letting past context request one."""

import re

_RESET = re.compile(
    r"(?:please )?(?:start (?:a new conversation|over)|reset (?:this |the |our )?(?:conversation|context)|"
    r"(?:(?:vamos|quero) )?(?:começar|comecar|comece|começa|comeca) (?:uma nova conversa|outra conversa|do zero)|"
    r"(?:resete|reseta|reinicie|reinicia|limpe|limpa|zere|zera|(?:quero|pode) (?:resetar|limpar|reiniciar|zerar)) "
    r"(?:o (?:contexto|histórico|historico)|a (?:sessão|sessao|conversa)|nossa conversa))(?: please)?",
    re.IGNORECASE,
)
_BOUNDARY = re.compile(
    r"\s*[,.;]?\s+\b(?:and then|e depois|and|then|e|depois)\b\s+", re.IGNORECASE
)


def split_reset(text: str) -> str | None:
    """Return the unexecuted suffix of an explicit reset, or None for any other speech."""
    content = text.strip(" .!?,\t\n")
    if _RESET.fullmatch(content):
        return ""
    match = _BOUNDARY.search(content)
    if match and _RESET.fullmatch(content[: match.start()]):
        return content[match.end() :].strip()
    return None
