"""Behavior tests for speakers."""

import json
import unittest
from unittest.mock import patch
from xupon.adapters.speaker_identification.elevenlabs.identifier import (
    SpeakerError,
    classify_speaker,
    load_speaker_config,
    result,
)
from tests.support.speakers import CONFIG, transcript


class IdentityTests(unittest.TestCase):
    def test_only_exact_registered_id_is_known(self) -> None:
        """Given a transcript carrying speaker identifiers,
        When a registered or unrelated ID is returned,
        Then only an exact registered ID identifies the person.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L42-L48
        """
        self.assertEqual(
            classify_speaker(transcript("locutor-teste"), {"locutor-teste"}),
            result("known", "locutor-teste"),
        )
        self.assertEqual(
            classify_speaker(transcript("LOCUTOR-TESTE"), {"locutor-teste"}),
            result("unknown", "LOCUTOR-TESTE"),
        )
        self.assertEqual(
            classify_speaker(transcript("speaker_0"), {"locutor-teste", "speaker_0"}),
            result("unknown", "speaker_0"),
        )

    def test_two_speakers_do_not_impersonate_the_registered_person(self) -> None:
        """Given a transcript carrying speaker identifiers,
        When two speakers occur in the same transcript,
        Then the result cannot impersonate one registered person.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L50-L54
        """
        value = classify_speaker(
            transcript("locutor-teste", "speaker_1"), {"locutor-teste"}
        )
        self.assertEqual(value["phase"], "error")
        self.assertEqual(value["speaker_id"], "")
        self.assertIn("Mais de um locutor", value["message"])

    def test_spacing_and_audio_events_do_not_create_a_second_identity(self) -> None:
        """Given a transcript carrying speaker identifiers,
        When spacing or audio events interrupt a speaker's words,
        Then they do not create another identity.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L56-L60
        """
        payload = transcript("locutor-teste")
        payload["words"].extend(
            [
                {"type": "spacing", "text": " ", "speaker_id": "speaker_1"},
                {
                    "type": "audio_event",
                    "text": "(laughing)",
                    "speaker_id": "speaker_1",
                },
            ]
        )
        self.assertEqual(classify_speaker(payload, {"locutor-teste"})["phase"], "known")

    def test_no_speech_is_not_an_unknown_person(self) -> None:
        """Given a transcript carrying speaker identifiers,
        When the transcript has no speech,
        Then silence is distinguished from an unknown speaker.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L62-L63
        """
        self.assertEqual(
            classify_speaker({"words": []}, {"locutor-teste"})["phase"], "idle"
        )

    def test_missing_or_malformed_ids_are_errors(self) -> None:
        """Given a transcript carrying speaker identifiers,
        When an identifier is missing or malformed,
        Then the identity result reports an error.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L65-L71
        """
        for payload in (
            {},
            {"words": "secret"},
            {"words": [None]},
            transcript(None),
            transcript(""),
            transcript("bad\x1bid"),
            transcript("x" * 129),
            transcript("locutor-teste", None),
            {"words": [{"type": "word", "text": None, "speaker_id": "locutor-teste"}]},
        ):
            with self.subTest(payload=payload), self.assertRaises(SpeakerError):
                classify_speaker(payload, {"locutor-teste"})

    def test_config_rejects_anonymous_ids_and_terminal_control_characters(self) -> None:
        """Given a transcript carrying speaker identifiers,
        When configuration includes anonymous IDs or control characters,
        Then the profile is rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L73-L82
        """
        for config in (
            None,
            [],
            {},
            {"enabled": 1, "speaker_ids": []},
            {**CONFIG, "speaker_ids": "locutor-teste"},
            {**CONFIG, "speaker_ids": ["speaker_0"]},
            {**CONFIG, "speaker_ids": ["id\n"]},
            {**CONFIG, "model": "other"},
        ):
            with (
                patch(
                    "xupon.adapters.speaker_identification.elevenlabs.identifier.Path.read_text",
                    return_value=json.dumps(config),
                ),
                self.assertRaises(SpeakerError),
            ):
                load_speaker_config()
        with patch(
            "xupon.adapters.speaker_identification.elevenlabs.identifier.Path.read_text",
            return_value=json.dumps(CONFIG),
        ):
            self.assertEqual(load_speaker_config(), CONFIG)
