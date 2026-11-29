"""Recognize explicit conversation-reset requests in supported speech languages."""

import re
import unicodedata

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


def requests_new_conversation(text: object) -> bool:
    """Match an explicit reset at the beginning of an utterance while preserving questions, quotes and negations."""
    if not isinstance(text, str):
        return False
    normalized = "".join(
        c
        for c in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(c)
    )
    normalized = " ".join(normalized.split())
    if re.search(
        r"\b(?:nao (?:resete|reseta|reinicie|reinicia|apague|apaga|limpe|limpa)|sem (?:resetar|reiniciar|apagar|limpar))\b",
        normalized,
    ):
        return False
    if re.fullmatch(
        r"(?:xupon[, ]+)?(?:please )?(?:start a new conversation|change the subject|"
        r"let.s talk about something else|reset (?:this |the |our )?(?:conversation|context))"
        r"(?: please)?[.!]*",
        normalized,
    ):
        return True
    return _RESET_REQUEST.match(normalized) is not None
