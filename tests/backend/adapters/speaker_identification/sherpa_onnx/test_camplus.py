"""Protect local speaker enrollment, matching and the verified model cache."""

import hashlib
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from xupon.adapters.speaker_identification.sherpa_onnx import identifier, model
from xupon.features.people.identification import SpeakerCancelled, SpeakerError
from xupon.features.people.profiles import PeopleStore
from xupon.features.people.registration import save_registration

SAMPLE = b"\x00\x40\x00\xc0" * 8000
OTHER = b"\x00\xc0\x00\x40" * 8000


def encode(signal: model.Vector) -> model.Vector:
    """Use two orthogonal embeddings for the synthetic PCM fixtures."""
    return np.array([1, 0] if signal[0] > 0 else [0, 1], dtype=np.float32)


class CamPlusTests(unittest.TestCase):
    """Exercise steps that must remain deterministic without the model or a microphone."""

    def test_cache_refreshes_when_enrollment_changes(self) -> None:
        """Given an approved local recording with no external speaker ID,
        When identification repeats and then that WAV is replaced or removed,
        Then only the current WAV matches and cached inference is reused between edits.

        Source: docs/engineering/providers.md#sherpa-onnx-cam-int8
        """
        with tempfile.TemporaryDirectory() as folder:
            store = PeopleStore(Path(folder) / "people")
            save_registration(store, "Taylor", "", [SAMPLE], "synthetic phrase")
            api = identifier.SherpaSpeakerIdentifier(
                Path(folder), store.speaker_recordings
            )
            encoder = Mock(spec=model.CampPlus)
            encoder.embed.side_effect = encode
            with patch.object(identifier, "CampPlus", return_value=encoder) as load:
                known = api.identify(SAMPLE, threading.Event())
                self.assertEqual(known["phase"], "known")
                self.assertEqual(store.by_speaker(known), store.by_name("Taylor"))
                self.assertEqual(api.identify(SAMPLE, threading.Event()), known)
                self.assertEqual(encoder.embed.call_count, 3)
                load.assert_called_once()

                recording = next(iter(store.speaker_recordings().values()))[0]
                with wave.open(str(recording), "wb") as wav:
                    wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    wav.writeframes(OTHER)
                self.assertEqual(
                    api.identify(SAMPLE, threading.Event())["phase"], "unknown"
                )
                self.assertEqual(api.identify(OTHER, threading.Event()), known)

                recording.unlink()
                removed = api.identify(OTHER, threading.Event())
                self.assertEqual(
                    (removed["phase"], removed["speaker_id"]), ("unknown", "")
                )

    def test_ambiguous_audio_is_unknown_and_cancelled_work_stays_cancelled(
        self,
    ) -> None:
        """Given two equally strong enrollment matches and a bounded speaker worker,
        When the voice is silent, ambiguous or superseded during inference,
        Then no local profile is granted for that utterance.

        Source: docs/engineering/providers.md#sherpa-onnx-cam-int8
        """
        with tempfile.TemporaryDirectory() as folder:
            store = PeopleStore(Path(folder) / "people")
            for name in ("Taylor", "Casey"):
                save_registration(store, name, "", [SAMPLE], "synthetic phrase")
            api = identifier.SherpaSpeakerIdentifier(
                Path(folder), store.speaker_recordings
            )
            encoder = Mock(spec=model.CampPlus)
            encoder.embed.side_effect = encode
            with patch.object(identifier, "CampPlus", return_value=encoder) as load:
                self.assertEqual(
                    api.identify(bytes(len(SAMPLE)), threading.Event())["phase"], "idle"
                )
                load.assert_not_called()
                ambiguous = api.identify(SAMPLE, threading.Event())
                self.assertEqual(
                    (ambiguous["phase"], ambiguous["speaker_id"]), ("unknown", "")
                )

                stopped = threading.Event()

                def stop_after_encoding(signal: model.Vector) -> model.Vector:
                    """Simulate a newer turn replacing this one during native work."""
                    stopped.set()
                    return encode(signal)

                encoder.embed.side_effect = stop_after_encoding
                with self.assertRaises(SpeakerCancelled):
                    api.identify(SAMPLE, stopped)

    def test_same_size_corruption_requires_repair_before_native_loading(self) -> None:
        """Given a model cache with the expected file length and a wrong digest,
        When the pinned download fails to repair the file,
        Then preparation fails and an intact cache can open without networking.

        Source: docs/engineering/providers.md#sherpa-onnx-cam-int8
        """
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / model.MODEL_FILE
            path.write_bytes(b"corrupt")
            correct = b"fixture"
            with (
                patch.object(model, "MODEL_SIZE", len(correct)),
                patch.object(
                    model, "MODEL_SHA256", hashlib.sha256(correct).hexdigest()
                ),
                patch.object(model, "hf_hub_download") as fetch,
            ):
                with self.assertRaises(SpeakerError):
                    model.prepare_model(root)
                self.assertTrue(fetch.call_args.kwargs["force_download"])
                self.assertFalse(fetch.call_args.kwargs["token"])
                path.write_bytes(correct)
                self.assertEqual(model.prepare_model(root), path)
                fetch.assert_called_once()
