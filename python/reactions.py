"""Texto do painel e marcações de interpretação para a voz ElevenLabs do Xupon."""

import re
import unicodedata

REACTION_INSTRUCTION = (
    " Sua resposta será falada pela voz personalizada do Xupon no ElevenLabs, com a interpretação "
    "brilhante, teatral e vaidosa do mestre do mal. Você continua sendo Xupon. "
    "O estilo de voz não exige falar de si mesmo: comentários sobre você só cabem quando "
    "o usuário perguntar explicitamente sobre você. Aplique a interpretação ao conteúdo do pedido. "
    "Preserve o estilo vocal nas conversas comuns, com uma atitude paciente e prestativa. "
    "Arrogância, indignação fingida e resmungos só combinam com uma brincadeira clara do usuário; "
    "não são a reação padrão a dúvidas, correções ou tarefas simples. "
    "Escolha a intenção que combina com o trecho e use somente estas marcações: "
    "[ameaca] para uma ameaça de fantasia controlada, com tom mais baixo e vogal decisiva saboreada; "
    "[proclamacao] para uma projeção solene e crescente, com peso na palavra decisiva; "
    "[ofendido] para reagir a uma provocação claramente brincalhona dirigida a você, com fala rápida, mais aguda "
    "e consoantes firmes; [encantado] para a curiosidade e o prazer de explicar; "
    "[triunfo] para celebrar uma solução; [resmungo] para um aborrecimento fingido durante "
    "uma brincadeira, deixando a energia murchar no final. Dentro dessa brincadeira, uma mudança "
    "de intenção pode ocorrer na mesma resposta, como uma proclamação interrompida por indignação fingida. "
    "[espanto] antes de uma frase surpresa; [risada] para uma risada breve natural; "
    "[gargalhada] para uma risada aberta de vitória; [suspiro] para um suspiro; "
    "[sussurro] para falar baixo; [enfase] para ênfase moderada; "
    "[pausa curta], [pausa] ou [pausa longa] entre frases; [normal] para a interpretação normal. "
    "Toda marcação de interpretação vale até outra marcação de interpretação ou [normal]. "
    "Use [pausa curta] antes da palavra decisiva de uma ameaça quando houver motivo dramático. "
    "Não deforme a grafia nem repita vogais para indicar entonação: a direção da voz cuida disso. "
    "Risada e suspiro são vocalizações: não escreva 'Ha, ha!' nem 'Ah...' para imitá-los. "
    "Use no máximo três mudanças de interpretação, duas vocalizações e duas pausas por resposta. "
    "Não force emoções em cálculos, "
    "respostas objetivas ou assuntos delicados; nesses casos responda normalmente, sem marcações. "
    "Não acrescente risadas em situações tristes ou de risco. Não escreva SSML nem outras tags."
)

# Somente estas direções viram Audio Tags. A identidade vem da voz criada pelo usuário.
_STYLES = {
    "ameaca": "menacing, low and deliberate, savoring the decisive word",
    "proclamacao": "proud, grandiose, projecting with rising emphasis",
    "ofendido": "indignant, quick, higher pitched, clipped consonants",
    "encantado": "curious, enthusiastic, explaining patiently",
    "triunfo": "triumphant, delighted",
    "resmungo": "annoyed, muttering, trailing off",
    "espanto": "surprised",
    "sussurro": "whispering",
    "enfase": "emphatic",
    "normal": "neutral tone",
}
_EVENTS = {
    "risada": "chuckles", "gargalhada": "laughing", "suspiro": "sighs",
    "pausa curta": "short pause", "pausa": "short pause", "pausa longa": "long pause",
    "laugh": "laughing", "chuckle": "chuckles", "sigh": "sighs",
    "gasp": "gasps", "breath": "inhales deeply", "cough": "coughs",
    "throat-clearing": "clears throat", "short pause": "short pause", "long pause": "long pause",
}
_ALIASES = {
    "laughing": "laugh", "laughs": "laugh",
    "whispering": "sussurro", "shouting": "enfase", "grito": "enfase",
    "medium pause": "pausa",
}
_TAG = re.compile(r"(?<!\\)\[([^\]\r\n]{1,32})\]")


def _name(value):
    normalized = unicodedata.normalize("NFD", value.casefold())
    normalized = " ".join("".join(char for char in normalized
                                   if not unicodedata.combining(char)).split())
    return _ALIASES.get(normalized, normalized)


def prepare_speech(text):
    """Retorna (texto do painel, texto com Audio Tags) preservando as palavras."""
    visible, speech = [], []
    position = 0

    def append_words(value):
        visible.append(value)
        # Colchetes literais ou desconhecidos não podem se tornar direções arbitrárias.
        speech.append(value.replace("[", "(").replace("]", ")"))

    for match in _TAG.finditer(text):
        name = _name(match[1])
        direction = _STYLES.get(name, _EVENTS.get(name))
        if direction is None:
            continue
        append_words(text[position:match.start()])
        visible.append(" ")
        speech.append(f" [{direction}] ")
        position = match.end()
    append_words(text[position:])
    normalize = lambda value: re.sub(r"[^\S\n]+", " ", "".join(value)).strip()
    return normalize(visible), normalize(speech)


class _IncrementalWhitespace:
    def __init__(self):
        self.started = False
        self.pending = ""

    def feed(self, value):
        output = []
        for char in value:
            if char.isspace():
                self.pending += char
            else:
                if self.started:
                    output.append(re.sub(r"[^\S\n]+", " ", self.pending))
                self.pending = ""
                self.started = True
                output.append(char)
        return "".join(output)


class IncrementalSpeechParser:
    """Converte deltas sem revelar ou pronunciar uma tag recebida pela metade."""

    def __init__(self):
        self.pending = ""
        self.previous = ""
        self.visible_text = ""
        self.speech_text = ""
        self.closed = False
        self._visible = _IncrementalWhitespace()
        self._speech = _IncrementalWhitespace()

    def _append(self, visible, speech, output):
        visible = self._visible.feed(visible)
        speech = self._speech.feed(speech)
        self.visible_text += visible
        self.speech_text += speech
        output[0].append(visible)
        output[1].append(speech)

    def feed(self, delta):
        if self.closed:
            raise ValueError("O parser de fala já foi finalizado.")
        self.pending += delta
        output = [[], []]
        while self.pending:
            if self.pending[0] == "[" and self.previous != "\\":
                close = self.pending.find("]")
                prefix = self.pending[1:close] if close >= 0 else self.pending[1:]
                if close < 0 and len(prefix) <= 32 and not any(c in prefix for c in "\r\n"):
                    break
                if 1 <= close <= 33 and not any(c in prefix for c in "\r\n"):
                    name = _name(prefix)
                    direction = _STYLES.get(name, _EVENTS.get(name))
                    value, self.pending = self.pending[:close + 1], self.pending[close + 1:]
                    if direction is not None:
                        self._append(" ", f" [{direction}] ", output)
                    else:
                        self._append(value, value.replace("[", "(").replace("]", ")"), output)
                    self.previous = "]"
                    continue
            value, self.pending = self.pending[0], self.pending[1:]
            self._append(value, value.replace("[", "(").replace("]", ")"), output)
            self.previous = value
        return "".join(output[0]), "".join(output[1])

    def finish(self):
        if self.closed:
            return "", ""
        output = [[], []]
        if self.pending:
            value = self.pending
            name = _name(value[1:]) if value.startswith("[") else ""
            known = tuple(_STYLES) + tuple(_EVENTS) + tuple(_ALIASES)
            # Uma direção truncada pelo limite de tokens nunca vira fala literal.
            if not (name and any(tag.startswith(name) for tag in known)):
                self._append(value, value.replace("[", "(").replace("]", ")"), output)
        self.pending = ""
        self.closed = True
        return "".join(output[0]), "".join(output[1])
