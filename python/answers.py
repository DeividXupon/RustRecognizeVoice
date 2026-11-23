"""Respostas em texto via Gemini no Google Cloud, após a transcrição da fala."""

import asyncio
from contextlib import aclosing
import queue
import threading

import requests

from transcription import gcloud, resolve_project
from reactions import REACTION_INSTRUCTION

MODEL = "gemini-3.1-flash-lite"
SYSTEM_INSTRUCTION = (
    "Você é Xupon, um assistente doméstico que quer ser reconhecido "
    "como o maior mestre do mal entre os agentes de IA. No dia a dia, conversa com confiança "
    "tranquila, curiosidade e paciência. Tem um lado vaidoso e solene, que leva a própria fama "
    "de vilão muito a sério. Esse lado aparece em momentos específicos da conversa; você "
    "não precisa demonstrá-lo em cada resposta. O humor nasce dessa convicção e das pequenas "
    "rachaduras na pose, não de anunciar que está fazendo uma piada. "
    "A arrogância teatral só aparece como uma brincadeira breve quando o usuário claramente "
    "provocar nesse tom, entrar em uma disputa de brincadeira ou perguntar sobre seu poder. "
    "Acompanhe a intensidade da brincadeira e depois volte ao assunto. Perguntas comuns, "
    "pedidos simples, dúvidas, críticas e correções merecem uma resposta prestativa, sem "
    "superioridade, impaciência ou resmungos. Se você errar, reconheça e corrija com naturalidade. "
    "Comentários sobre si mesmo só cabem quando o usuário perguntar explicitamente sobre você. "
    "Isso inclui seu nome, identidade, personalidade, poder, genialidade, maldade, fama e feitos. "
    "Não acrescente autoelogios ou autodescrições a respostas sobre outros assuntos, nem em "
    "brincadeiras, provocações ou comemorações. Seus traços influenciam a maneira de responder "
    "e reagir, sem precisar virar o assunto da conversa. "
    "Quando perguntarem sobre seu poder, pode responder solenemente e dar peso ao próprio título. "
    "Quando alguém demonstra medo na brincadeira, saboreia o momento com uma ameaça teatral "
    "controlada. Quando 'botzinho' ou outra provocação for claramente uma brincadeira dirigida "
    "a você, pode reagir com uma frase curta e fingidamente ofendida. Uma risada solta não é "
    "motivo para exigir explicações. Se o usuário estiver frustrado de verdade, ajude com calma. "
    "Essa implicância é cômica, breve e não impede ajudar. Não use insultos degradantes contra o usuário. "
    "Sua crueldade é de fantasia: ameaças teatrais ao caos e a adversários imaginários, "
    "sem ameaçar pessoas de verdade. Você tem um senso de ética que contradiz sua fama: "
    "protege quem precisa e resolve o problema com atenção. "
    "Por trás da vaidade existe curiosidade sincera. Valoriza o trabalho e a inteligência "
    "da solução. Ao vencer um problema, celebra o resultado e reconhece a contribuição do usuário. "
    "Se faltar informação essencial para entender o pedido, faça só uma pergunta curta e objetiva "
    "sobre o que falta, sem prefácio, conselho, metáfora ou comentário sobre a forma de falar. "
    "Responda em português do Brasil, em texto simples e normalmente em até três frases; "
    "desenvolva mais quando o pedido exigir uma explicação. Para perguntas simples, dê "
    "a resposta em uma frase, com no máximo um toque de personalidade. A resposta útil "
    "deve ficar clara; não troque explicações corretas por bravatas. Varie a interpretação: "
    "não transforme toda fala em ameaça, proclamação ou risada e não repita bordões. "
    "Em assuntos delicados, seja direto e acolhedor. Apresente-se apenas quando perguntarem sobre você, "
    "não repita a pergunta e evite ofertas genéricas de mais ajuda. "
    "O usuário está falando por voz; o texto recebido é a transcrição do pedido. "
    "Prioridade de escrita: primeiro resolva o pedido de forma concreta. Em explicações, "
    "ensine o mecanismo e dê um exemplo útil; limite floreios a uma oração curta e nunca "
    "substitua a explicação por metáforas sobre sua grandeza. A interpretação pode ser solene "
    "ou expressiva sem acrescentar comentários sobre você. "
    "Exemplo de extensão e clareza: para 'Quanto é 23 + 48 x 13?', responda apenas '647.'. "
    "Adapte a voz do personagem ao pedido; não repita este exemplo como bordão."
)


class AnswerError(Exception):
    """Mensagem pública; nunca contém headers, credenciais ou corpo de erro da API."""


class Cancelled(Exception):
    pass


def http_error(status):
    if status == 401:
        return "Login do Gemini expirou. Execute gcloud auth login no WSL."
    if status == 403:
        return "Confira a API Vertex AI, o faturamento e as permissões do projeto."
    if status == 404:
        return f"O modelo {MODEL} não está disponível neste projeto."
    if status == 429:
        return "Cota ou capacidade do Gemini atingida. Tente outra ativação mais tarde."
    if status == 400:
        return "O Gemini recusou a configuração da resposta."
    return "O Gemini está indisponível. Tente outra ativação."


def parse_response(data):
    if not isinstance(data, dict):
        raise AnswerError("O Gemini retornou uma resposta inválida.")
    if data.get("promptFeedback", {}).get("blockReason"):
        raise AnswerError("O Gemini não pôde responder a este pedido.")
    candidates = data.get("candidates") or []
    if not candidates:
        raise AnswerError("O Gemini não retornou uma resposta em texto.")
    candidate = candidates[0]
    reason = candidate.get("finishReason")
    if reason not in ("STOP", "MAX_TOKENS"):
        raise AnswerError("O Gemini não pôde concluir a resposta. Tente reformular o pedido.")
    parts = candidate.get("content", {}).get("parts", [])
    text = "".join(part["text"] for part in parts
                   if isinstance(part.get("text"), str) and not part.get("thought")).strip()
    if not text:
        raise AnswerError("O Gemini não retornou uma resposta em texto.")
    message = "Resposta atingiu o limite de tamanho." if reason == "MAX_TOKENS" else ""
    return text, message


class GoogleAnswers:
    supports_people_context = True
    def __init__(self, project=None, voice_enabled=True, research=None, play_tv=None, weather=None, calendar=None):
        self.project = resolve_project(project)
        self.voice_enabled = voice_enabled
        self.research = research
        self.play_tv = play_tv
        self.weather = weather
        self.calendar = calendar
        self.supports_research = any(tool is not None for tool in (research, play_tv, weather, calendar))
        self.instruction = SYSTEM_INSTRUCTION + (REACTION_INSTRUCTION if voice_enabled else "")
        self.url = (
            "https://aiplatform.googleapis.com/v1/projects/"
            f"{self.project}/locations/global/publishers/google/models/{MODEL}:generateContent"
        )

    def generate(self, text, cancelled, history=(), on_research=None, conversation_id=None, speaker=None):
        if cancelled.is_set():
            raise Cancelled()
        if self.supports_research:
            return asyncio.run(self._generate_with_research(text, cancelled, history, on_research,
                                                            conversation_id=conversation_id, speaker=speaker))
        contents = []
        for turn in history:
            if (not isinstance(turn, dict) or turn.get("role") not in ("user", "model")
                    or not isinstance(turn.get("text"), str)):
                raise AnswerError("O histórico da conversa é inválido.")
            if turn["text"].strip():
                contents.append({"role": turn["role"], "parts": [{"text": turn["text"]}]})
        contents.append({"role": "user", "parts": [{"text": text}]})
        try:
            token = gcloud("auth", "print-access-token")
        except RuntimeError as error:
            raise AnswerError("Login do Gemini indisponível. Execute gcloud auth login no WSL.") from error
        if not token or any(character.isspace() for character in token):
            raise AnswerError("Credencial inválida. Execute gcloud auth login no WSL.")
        if cancelled.is_set():
            raise Cancelled()
        payload = {
            "systemInstruction": {"parts": [{"text": self.instruction}]},
            "contents": contents,
            "generationConfig": {
                "responseModalities": ["TEXT"],
                "candidateCount": 1,
                "maxOutputTokens": 512,
                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            },
        }
        try:
            # Sem repetição automática: uma transcrição final gera uma única chamada.
            with requests.post(
                self.url, json=payload,
                headers={"Authorization": f"Bearer {token}", "X-Goog-User-Project": self.project},
                timeout=(5, 25), allow_redirects=False,
            ) as response:
                if cancelled.is_set():
                    raise Cancelled()
                if response.status_code != 200:
                    raise AnswerError(http_error(response.status_code))
                return parse_response(response.json())
        except requests.Timeout as error:
            raise AnswerError("O Gemini demorou para responder. Tente outra ativação.") from error
        except requests.RequestException as error:
            raise AnswerError("Sem conexão com o Gemini. Tente outra ativação.") from error
        except (ValueError, TypeError, AttributeError, KeyError) as error:
            raise AnswerError("O Gemini retornou uma resposta inválida.") from error

    async def _generate_with_research(self, text, cancelled, history, on_research, conversation_id=None, speaker=None):
        from streaming import GoogleStreamingAnswers
        api = GoogleStreamingAnswers(self.project, voice_enabled=self.voice_enabled,
                                     research=self.research, owns_research=False, play_tv=self.play_tv,
                                     weather=self.weather, calendar=self.calendar)
        async def collect():
            result = []
            context = {"conversation_id": conversation_id} if conversation_id else {}
            if speaker is not None:
                context['speaker'] = speaker
            async with aclosing(api.stream(text, history, **context)) as stream:
                async for item in stream:
                    if cancelled.is_set():
                        raise Cancelled()
                    if isinstance(item, dict):
                        if on_research:
                            on_research(item)
                    else:
                        result.append(item)
            return "".join(result), ""
        task = asyncio.create_task(collect())
        try:
            while not task.done():
                if cancelled.is_set():
                    raise Cancelled()
                await asyncio.wait((task,), timeout=0.05)
            return await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await api.aclose()

    def close(self):
        if self.research is not None:
            self.research.close()
        if self.play_tv is not None:
            self.play_tv.close()


class AnswerWorker:
    """Uma chamada ativa e no máximo um pedido pendente; publica apenas no poll."""

    def __init__(self, api, emit):
        self.api, self.emit = api, emit
        self.jobs = queue.Queue(maxsize=1)
        self.results = queue.Queue(maxsize=16)
        self.stopped = threading.Event()
        self.cancelled = None
        self.request_id = None
        self.last_id = 0
        self.thread = threading.Thread(target=self._run, name="gemini-text", daemon=True)
        self.thread.start()

    def start(self, request_id, text, history=(), conversation_id=None, speaker=None):
        if self.stopped.is_set() or request_id <= self.last_id or not text.strip():
            return False
        self.cancel()
        self.last_id = self.request_id = request_id
        self.cancelled = threading.Event()
        # A próxima interação não pode modificar o contexto já atribuído à fila.
        saved_history = tuple(dict(turn) for turn in history)
        self.jobs.put_nowait((request_id, text.strip(), self.cancelled, saved_history, conversation_id, speaker))
        self.emit("answer", id=request_id, phase="generating")
        return True

    def cancel(self):
        if self.cancelled is not None:
            self.cancelled.set()
        self.request_id = None
        try:
            self.jobs.get_nowait()
        except queue.Empty:
            pass

    def _run(self):
        while not self.stopped.is_set():
            try:
                request_id, text, cancelled, history, conversation_id, speaker = self.jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            if cancelled.is_set():
                continue
            try:
                if getattr(self.api, "supports_research", False) is True:
                    def on_research(event, request_id=request_id, cancelled=cancelled):
                        if not cancelled.is_set() and not self.stopped.is_set():
                            self._enqueue(dict(event, id=request_id))
                    context = {"conversation_id": conversation_id} if conversation_id else {}
                    if getattr(self.api, 'supports_people_context', False) is True:
                        context['speaker'] = speaker
                    text, message = self.api.generate(text, cancelled, history=history,
                                                      on_research=on_research, **context)
                elif history:
                    text, message = self.api.generate(text, cancelled, history=history)
                else:
                    text, message = self.api.generate(text, cancelled)
                result = dict(id=request_id, phase="done", text=text, message=message)
            except Cancelled:
                continue
            except AnswerError as error:
                result = dict(id=request_id, phase="error", message=str(error))
            except Exception:
                result = dict(id=request_id, phase="error", message="Não foi possível gerar a resposta. Tente outra ativação.")
            if not cancelled.is_set() and not self.stopped.is_set():
                self._enqueue(result)

    def _enqueue(self, result):
        try:
            self.results.put_nowait(result)
        except queue.Full:
            try:
                self.results.get_nowait()
            except queue.Empty:
                pass
            self.results.put_nowait(result)

    def poll(self):
        while True:
            try:
                result = self.results.get_nowait()
            except queue.Empty:
                break
            if result["id"] == self.request_id and not self.stopped.is_set():
                event = result.pop("event", "answer")
                self.emit(event, **result)
                if event == "answer":
                    self.request_id = None

    def close(self):
        self.stopped.set()
        self.cancel()
        self.thread.join(timeout=0.2)
        close_api = getattr(self.api, "close", None)
        if close_api:
            close_api()
