"""Behavior tests for registration."""

from contextlib import chdir
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import wave
from xupon.features.people.profiles import PeopleStore
from xupon.adapters.llm.gemini.structured import structured_reply
from xupon.features.people.registration import (
    Interview,
    READINGS,
    REVIEW,
    REVIEW_HELP,
    REPEAT_NAME,
    interpret_name,
    interpret_review,
)


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PeopleStore(tmp.name)
        self.parser = Mock(
            side_effect=lambda text, previous, confirming, project: {
                "acao": "nome",
                "nome": "Ana Souza" if confirming else "Ana Sousa",
            }
        )
        self.review_parser = Mock(return_value={"acao": "esclarecer"})
        self.flow = Interview(
            self.store, name_parser=self.parser, review_parser=self.review_parser
        )
        self.speaker = {}

    def say(self, text):
        reply = self.flow.answer(text, self.speaker, "session")
        if reply != "":
            return reply
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            reply = self.flow.poll_interpretation()
            if reply is not None:
                return reply
            time.sleep(0.001)
        self.fail("A interpretação da resposta não terminou.")

    def interview(self):
        self.assertIn("sobrenome", self.say("Quero cadastrar uma pessoa."))
        self.assertIn("Ana Sousa", self.say("O meu nome é Ana Sousa."))
        self.assertIn("Ana Souza", self.say("Não, o sobrenome é Souza"))
        self.assertIn(READINGS[0], self.say("Sim"))
        for index, text in enumerate(READINGS):
            with self.subTest(reading=index):
                self.flow.capture(index, b"xx", None)
                self.assertEqual(REVIEW, self.say(text))
                self.assertIn(text, self.say("tentar de novo"))
                self.flow.capture(index, bytes([index, 0]) * 32, None)
                self.assertEqual(REVIEW, self.say(text))
                self.assertEqual(REVIEW_HELP, self.say("talvez"))
                self.say("pode usar")
        self.say("Prefiro respostas curtas.")

    def test_person_registration_opens_directly_from_spoken_requests(self) -> None:
        """Given a disposable private registration interview,
        When a spoken request asks to register,
        Then the interview opens directly.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L54-L64
        """
        for speech in (
            "Xupon, quero me cadastrar.",
            "Eu gostaria de me cadastrar.",
            "Me cadastra, por favor.",
            "Quero fazer meu cadastro.",
        ):
            self.flow.reset()
            fields = dict(
                id=(self.flow.private_turn or 0) + 1, phase="done", text=speech
            )
            emit = Mock()
            self.assertEqual(
                self.flow.transcription(fields, {}, "session", emit),
                "Qual é o seu nome e sobrenome?",
            )
            emit.assert_called_once_with(
                "registration", id=fields["id"], prompt="Qual é o seu nome e sobrenome?"
            )
        self.flow.reset()
        self.assertIsNone(self.say("Quero me cadastrar no ntfy"))
        self.assertIsNone(self.say("Não quero me cadastrar"))

    def test_finish_registration_in_default_relative_directory(self) -> None:
        """Given a disposable private registration interview,
        When registration completes using relative storage defaults,
        Then the new profile is written in the household directory.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L66-L78
        """
        with tempfile.TemporaryDirectory() as root, chdir(root):
            self.flow.store = (
                None  # The application opens the default PeopleStore on completion.
            )
            self.interview()
            self.assertIn("concluído", self.say("segredo de teste"))
            store = PeopleStore()
            (profile,) = store.profiles()
            self.assertEqual(len(profile["readings"]), len(READINGS))
            for reading in profile["readings"]:
                path = Path(reading["path"])
                self.assertFalse(path.is_absolute())
                with wave.open(str(store.directory / path)) as audio:
                    self.assertGreater(audio.getnframes(), 0)

    def test_only_accepted_audio_is_saved_and_secret_is_checked_for_one_request(
        self,
    ) -> None:
        """Given a disposable private registration interview,
        When the user approves recordings and later authorizes one operation,
        Then only accepted audio survives and the secret authorizes just that request.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L80-L113
        """
        self.interview()
        secret = "café com leite"
        for phase in ("capturing", "transcribing", "done"):
            fields = dict(id=25, phase=phase, text=secret)
            events = []
            self.flow.transcription(
                fields,
                self.speaker,
                "session",
                lambda name, **data: events.append(data),
            )
            self.assertNotIn(secret, str([fields, events]))
        repeated = dict(id=25, phase="done", text=secret)
        self.assertIsNone(
            self.flow.transcription(repeated, self.speaker, "session", self.fail)
        )
        self.assertEqual(repeated["text"], "")
        (profile,) = self.store.profiles()
        (markdown,) = self.store.directory.glob("*.md")
        self.assertNotIn(secret, markdown.read_text())
        self.assertIn("Prefiro respostas curtas.", self.store.context(profile))
        self.assertEqual(profile["name"], "Ana Souza")
        for i, reading in enumerate(profile["readings"]):
            path = self.store.directory / reading["path"]
            self.assertEqual(reading["text"], READINGS[i])
            with wave.open(str(path)) as audio:
                self.assertEqual(audio.getframerate(), 16000)
                self.assertEqual(audio.readframes(1000), bytes([i, 0]) * 32)
        self.assertEqual(len(list(self.store.directory.rglob("*.wav"))), 3)
        call = dict(name="calendario", args={"acao": "remover"})
        for phrase, session in [("errado", "session"), (secret, "outra")]:
            self.flow.challenge_for(profile["id"], call, "session")
            self.assertIn("bloqueado", self.flow.answer(phrase, self.speaker, session))
            self.assertNotIn("authorized_call", self.speaker)
            self.assertFalse(self.flow.step)
        self.flow.challenge_for(profile["id"], call, "session")
        self.assertIsNone(self.say(secret))
        self.assertEqual(self.speaker["authorized_call"], (profile["id"], call))
        self.assertFalse(self.flow.step)

    def test_model_interprets_introduction_and_correction_only(self) -> None:
        """Given a disposable private registration interview,
        When the user introduces or corrects a name,
        Then model interpretation is scoped to those interview steps.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L115-L121
        """
        self.interview()
        self.say("jardim")
        self.assertEqual(
            [c.args[:3] for c in self.parser.call_args_list],
            [
                ("O meu nome é Ana Sousa.", "", False),
                ("Não, o sobrenome é Souza", "Ana Sousa", True),
            ],
        )

    def test_echoed_intro_is_never_spelled_or_saved(self) -> None:
        """Given a disposable private registration interview,
        When the microphone captures an echoed introduction,
        Then the echo is neither spelled nor saved as a name.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L123-L127
        """
        self.parser.side_effect = lambda *args: {
            "acao": "nome",
            "nome": "O Meu Nome É Ana Souza",
        }
        self.say("Quero cadastrar uma pessoa")
        self.assertEqual(self.say("O meu nome é Ana Souza"), REPEAT_NAME)
        self.assertEqual(self.flow.name, "")

    @patch("xupon.adapters.auth.google.credentials.get_google_auth")
    @patch("xupon.adapters.llm.gemini.structured.requests.post")
    def test_vertex_request_extracts_structured_name_without_chat_history(
        self, post: Mock, auth: Mock
    ) -> None:
        """Given a disposable private registration interview,
        When Vertex receives a name-extraction request,
        Then it gets a structured task without conversation history.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L131-L141
        """
        auth.return_value.access_token.return_value = "test-token"
        result = {"acao": "nome", "nome": "Deivid Souza"}
        post.return_value.__enter__.return_value.json.return_value = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": json.dumps(result)}]},
                }
            ]
        }
        self.assertEqual(
            interpret_name(
                "O meu nome é Deivid Souza.",
                "",
                False,
                "test-project",
                generate=structured_reply,
            ),
            result,
        )
        payload = post.call_args.kwargs["json"]
        self.assertEqual(
            payload["generationConfig"]["responseMimeType"], "application/json"
        )
        self.assertEqual(
            json.loads(payload["contents"][0]["parts"][0]["text"]),
            {
                "fala": "O meu nome é Deivid Souza.",
                "nome_anterior": "",
                "aguardando_confirmacao": False,
            },
        )
        self.assertNotIn("tools", payload)

    def test_free_form_review_preserves_retries_and_advances_only_after_approval(
        self,
    ) -> None:
        """Given a disposable private registration interview,
        When the user gives a free-form review of a sample,
        Then retries remain possible and only approval advances the interview.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L143-L157
        """
        self.flow.step = "review"
        self.flow.take = b"primeira"
        self.review_parser.side_effect = [
            RuntimeError(),
            {"acao": "inesperada"},
            {"acao": "regravar"},
            {"acao": "usar"},
        ]
        for text in ("deixa eu pensar", "qual era a pergunta?"):
            self.assertEqual(self.say(text), REVIEW_HELP)
            self.assertEqual(self.flow.take, b"primeira")
            self.assertEqual(self.flow.samples, [])
        self.assertIn(READINGS[0], self.say("Sim, mas ficou baixo, vou ler outra vez."))
        self.flow.capture(2, b"segunda", None)
        self.assertEqual(self.say(READINGS[0]), REVIEW)
        self.assertIn(READINGS[1], self.say("Não quero repetir, essa já serve."))
        self.assertEqual(self.flow.samples, [b"segunda"])
        self.assertEqual(self.review_parser.call_count, 4)

    def test_common_spoken_decisions_work_without_model(self) -> None:
        """Given a disposable private registration interview,
        When a common spoken decision is given,
        Then the interview interprets it locally.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L159-L167
        """
        self.flow.step = "review"
        self.flow.take = b"a"
        self.assertIn(READINGS[0], self.say("Prefiro gravar outra vez."))
        self.flow.capture(2, b"b", None)
        self.say(READINGS[0])
        self.assertIn(READINGS[1], self.say("Ficou bom, pode usar!"))
        self.assertEqual(self.flow.samples, [b"b"])
        self.review_parser.assert_not_called()

    def test_review_model_receives_only_the_spoken_decision(self) -> None:
        """Given a disposable private registration interview,
        When model assistance is needed to review a sample,
        Then only the spoken decision is sent.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L169-L172
        """
        api = Mock(return_value={"acao": "regravar"})
        self.assertEqual(
            interpret_review("Quero tentar mais uma vez.", "project", generate=api),
            {"acao": "regravar"},
        )
        self.assertEqual(api.call_args.args[2], {"fala": "Quero tentar mais uma vez."})

    def test_cancel_or_failed_profile_write_leaves_no_files(self) -> None:
        """Given a disposable private registration interview,
        When the interview is cancelled or profile persistence fails,
        Then no partial profile files remain.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_registration.py#L174-L182
        """
        self.interview()
        self.say("cancelar cadastro")
        self.assertFalse(self.store.profiles())
        self.interview()
        with patch.object(self.store, "write_profile", side_effect=OSError):
            self.assertIn("Não consegui salvar", self.say("floresta"))
        self.assertFalse(list(self.store.directory.rglob("*.wav")))
        self.assertFalse(self.store.profiles())
