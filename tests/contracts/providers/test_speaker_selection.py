"""Protect speaker selection and shared conversation diagnostics at the provider boundary."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from tests.support.worker import worker_environment
from xupon.bootstrap import worker
from xupon.bootstrap.providers import ProviderSettings, Providers
from xupon.bootstrap.regional import regional
from xupon.conversation.ports import AnswerError
from xupon.conversation.routing.replies import RoutedAnswers
from xupon.conversation.tool_dispatch import _response_text
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.people.identification import SpeakerRecognizer
from xupon.features.people.workflow import SecretRequired


class SpeakerSelectionTests(unittest.TestCase):
    """Exercise provider choice through both worker entry points without opening devices."""

    def test_each_worker_receives_the_registered_speaker_provider(self) -> None:
        """Given a registered replacement for the household's speaker identifier,
        When either pipeline starts transcription without a reply writer,
        Then its identity consumer receives the replacement and only its factory runs.

        Source: docs/engineering/providers.md#replace-the-speaker-identifier
        """
        for mode in ("legacy", "streaming"):
            with (
                self.subTest(mode=mode),
                patch.dict(
                    os.environ, {"XUPON_SPEAKER_IDENTIFICATION_PROVIDER": "recorded"}
                ),
                worker_environment(mode, no_answer=True) as env,
            ):
                registry = Providers.from_config()
                identifier = Mock(spec=SpeakerRecognizer)
                factory = Mock(return_value=identifier)
                registry = replace(
                    registry, identifiers={**registry.identifiers, "recorded": factory}
                )
                with (
                    patch.object(Providers, "from_config", return_value=registry),
                    patch(
                        "xupon.features.people.identification.SpeakerWorker"
                    ) as legacy,
                    patch(
                        "xupon.voice_interaction.turns.pipeline.Conversation"
                    ) as streaming,
                ):
                    worker.listen(env.args)
                    if mode == "legacy":
                        self.assertIs(legacy.call_args.args[0], identifier)
                    else:
                        self.assertIs(
                            streaming.call_args.kwargs["speaker_api"], identifier
                        )
                factory.assert_called_once_with()
                env.speaker.assert_not_called()

    def test_identity_provider_settings_preserve_existing_households(self) -> None:
        """Given an older profile or a household overriding its identity provider,
        When bootstrap selects a factory,
        Then legacy settings default to ElevenLabs and unknown names fail without a fallback.

        Source: docs/engineering/providers.md#replace-the-speaker-identifier
        """
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            profile = directory / "providers.json"
            profile.write_text('{"stt": "google"}', encoding="utf-8")
            self.assertEqual(
                ProviderSettings.load(directory, {}).speaker_identification,
                "elevenlabs",
            )
            profile.write_text('{"speaker_identification": "none"}', encoding="utf-8")
            self.assertEqual(
                ProviderSettings.load(directory, {}).speaker_identification, "none"
            )
            settings = ProviderSettings.load(
                directory, {"XUPON_SPEAKER_IDENTIFICATION_PROVIDER": "missing"}
            )
            with self.assertRaisesRegex(
                ValueError, "Unknown speaker identification provider 'missing'"
            ):
                replace(Providers.from_config(), settings=settings).speaker_identifier()

    def test_disabling_identity_keeps_transcription_in_both_modes(self) -> None:
        """Given a household that selects no speaker identification provider,
        When either worker starts transcription,
        Then recognition starts without constructing an ElevenLabs identifier.

        Source: docs/engineering/providers.md#replace-the-speaker-identifier
        """
        for mode in ("legacy", "streaming"):
            with (
                self.subTest(mode=mode),
                patch.dict(
                    os.environ, {"XUPON_SPEAKER_IDENTIFICATION_PROVIDER": "none"}
                ),
                worker_environment(mode, no_answer=True) as env,
                patch("xupon.features.people.identification.SpeakerWorker") as legacy,
                patch(
                    "xupon.voice_interaction.turns.pipeline.Conversation"
                ) as streaming,
            ):
                worker.listen(env.args)
                ready = next(
                    event for event in env.events if event["event"] == "speech_ready"
                )
                self.assertIsNone(ready["issue"])
                env.new_speech.assert_called_once()
                env.speaker.assert_not_called()
                legacy.assert_not_called()
                if mode == "streaming":
                    self.assertIsNone(streaming.call_args.kwargs["speaker_api"])

    def test_invalid_tool_replies_do_not_blame_a_specific_vendor(self) -> None:
        """Given an invalid direct reply from a tool session supplied by any model,
        When the conversation rejects the decision or clarification,
        Then the localized diagnostic describes the problem without attributing it to Gemini.

        Source: docs/engineering/providers.md#change-the-recognizer-writer-or-router
        """
        for language in ("en-US", "pt-BR"):
            for args in ({}, {"tipo": "esclarecimento", "texto": "Incomplete"}):
                with (
                    self.subTest(language=language, args=args),
                    patch(
                        "xupon.bootstrap.regional.regional",
                        return_value=replace(regional(), speech_language=language),
                    ),
                ):
                    with self.assertRaises(AnswerError) as caught:
                        _response_text(ToolCall("reply", args))
                    self.assertNotIn("gemini", str(caught.exception).casefold())
                    self.assertIn(
                        "resposta" if language == "pt-BR" else "reply",
                        str(caught.exception).lower(),
                    )


class RoutedIdentityErrorTests(unittest.IsolatedAsyncioTestCase):
    """Keep failures resolving a household identity independent of the configured writer."""

    async def test_challenge_without_a_profile_reports_the_missing_speaker(
        self,
    ) -> None:
        """Given an identity challenge raised before a speaker profile is available,
        When a routed turn attempts to start,
        Then it reports the missing identity and never calls the reply writer.

        Source: docs/engineering/providers.md#change-the-recognizer-writer-or-router
        """
        people = Mock()
        people.turn = AsyncMock(
            side_effect=SecretRequired(
                {"id": "p", "name": "Pat"}, {}, "", "", "session"
            )
        )
        writer = Mock()
        replies = RoutedAnswers(Mock(), writer, ToolServices(), people)
        with patch(
            "xupon.bootstrap.regional.regional",
            return_value=replace(regional(), ui_language="en"),
        ):
            with self.assertRaisesRegex(AnswerError, "Identify the speaker"):
                await anext(replies.stream("check my calendar"))
        writer.write.assert_not_called()
