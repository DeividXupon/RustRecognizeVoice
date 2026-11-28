"""Behavior tests for collector."""

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import wave
import numpy as np
from xupon.training.collector import Dataset, TARGET


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Dataset(self.temp.name)
        self.audio = (np.sin(np.arange(16000) * 2 * np.pi * 440 / 16000) * 4000).astype(
            np.int16
        )

    def tearDown(self):
        self.data.close()
        self.temp.cleanup()

    def test_only_one_delete_survives_restart_and_new_save_rearms(self) -> None:
        """Given a temporary wake-word collection,
        When the last sample is deleted and the collection reopens,
        Then another deletion requires a new saved sample.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L25-L44
        """
        first = self.data.save(self.audio)
        second = self.data.save(self.audio)
        self.assertEqual(len(self.data.samples()), 2)
        self.assertEqual(self.data.undo_name(), second)
        np.testing.assert_array_equal(self.data.read(second), self.audio)
        self.assertEqual(self.data.delete_last(), second)
        self.assertIsNone(self.data.undo_name())
        with self.assertRaises(ValueError):
            self.data.delete_last()
        self.data.close()
        self.data = Dataset(self.temp.name)
        self.assertEqual([item["name"] for item in self.data.samples()], [first])
        with self.assertRaises(ValueError):
            self.data.delete_last()
        third = self.data.save(self.audio)
        self.assertEqual(self.data.delete_last(), third)
        with self.assertRaises(ValueError):
            self.data.delete_last()
        self.assertTrue((Path(self.temp.name) / first).is_file())

    def test_selected_deletions_are_repeatable_and_preserve_last_delete_rule(
        self,
    ) -> None:
        """Given a temporary wake-word collection,
        When explicit samples are deleted in succession,
        Then selection can repeat while the last-sample safeguard is preserved.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L46-L57
        """
        first, second, third = [self.data.save(self.audio) for _ in range(3)]
        self.assertEqual(self.data.delete_sample(first), first)
        self.assertEqual(self.data.undo_name(), third)
        self.data.delete_sample(third)
        self.assertIsNone(self.data.undo_name())
        self.data.close()
        self.data = Dataset(self.temp.name)
        with self.assertRaises(ValueError):
            self.data.delete_last()
        self.assertEqual(self.data.delete_sample(second), second)
        self.assertEqual(self.data.samples(), [])

    def test_selected_delete_rejects_paths_symlinks_and_missing_names(self) -> None:
        """Given a temporary wake-word collection,
        When a selection names a path, symlink or missing file,
        Then the collector rejects deletion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L59-L67
        """
        name = self.data.save(self.audio)
        link = Path(self.temp.name) / "link.wav"
        link.symlink_to(Path(self.temp.name) / name)
        for invalid in (
            "../outside.wav",
            str(Path(self.temp.name) / name),
            "link.wav",
            "missing.wav",
            None,
            {},
        ):
            with self.subTest(name=invalid), self.assertRaises(ValueError):
                self.data.delete_sample(invalid)
        self.assertTrue((Path(self.temp.name) / name).is_file())
        self.assertEqual(self.data.undo_name(), name)

    def test_selected_delete_failure_preserves_sample_and_undo(self) -> None:
        """Given a temporary wake-word collection,
        When deleting a selected sample fails,
        Then the recording and last-delete state survive.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L69-L79
        """
        name = self.data.save(self.audio)
        original = Path.unlink

        def fail_sample(path, *args, **kwargs):
            if path.name == name:
                raise PermissionError("read only")
            return original(path, *args, **kwargs)

        with (
            patch.object(Path, "unlink", fail_sample),
            self.assertRaises(PermissionError),
        ):
            self.data.delete_sample(name)
        self.assertEqual(self.data.undo_name(), name)
        self.assertEqual([item["name"] for item in self.data.samples()], [name])

    def test_invalid_sample_does_not_replace_previous_or_rearm_delete(self) -> None:
        """Given a temporary wake-word collection,
        When a new recording is invalid,
        Then the previous sample and deletion guard stay intact.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L81-L90
        """
        self.data.save(self.audio)
        self.data.delete_last()
        with self.assertRaises(ValueError):
            self.data.save(self.audio[:100])
        with self.assertRaises(ValueError):
            self.data.save(self.audio.astype(np.float32))
        self.assertIsNone(self.data.undo_name())
        self.assertEqual(self.data.samples(), [])
        self.assertEqual(list(Path(self.temp.name).glob("*.part")), [])

    def test_wave_format_goal_and_unsafe_playback_paths(self) -> None:
        """Given a temporary wake-word collection,
        When a sample is inspected or an unsafe playback path requested,
        Then WAV parameters and progress are correct and unsafe paths are refused.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L92-L109
        """
        name = self.data.save(self.audio)
        with wave.open(str(Path(self.temp.name) / name)) as wav:
            self.assertEqual(
                (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()),
                (1, 16000, 2),
            )
            self.assertEqual(wav.getnframes(), 16000)
        for index in range(TARGET - 1):
            with wave.open(
                str(Path(self.temp.name) / f"existing_{index:03}.wav"), "wb"
            ) as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(self.audio.tobytes())
        self.assertEqual(len(self.data.samples()), TARGET)
        with self.assertRaisesRegex(ValueError, "Meta"):
            self.data.save(self.audio)
        with self.assertRaises(ValueError):
            self.data.read("../outside.wav")
        with self.assertRaises(ValueError):
            self.data.read("/tmp/outside.wav")

    def test_second_session_cannot_modify_the_same_collection(self) -> None:
        """Given a temporary wake-word collection,
        When another session opens the same collection,
        Then concurrent mutation is refused.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L111-L113
        """
        with self.assertRaisesRegex(RuntimeError, "outro coletor"):
            Dataset(self.temp.name)

    def test_failed_metadata_commit_does_not_publish_an_untracked_sample(self) -> None:
        """Given a temporary wake-word collection,
        When saving metadata fails,
        Then no untracked recording becomes visible.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L115-L123
        """
        self.data.save(self.audio)
        original = self.data.undo_name()
        from unittest.mock import patch

        with patch.object(self.data, "_state", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.data.save(self.audio)
        self.assertEqual(len(self.data.samples()), 1)
        self.assertEqual(self.data.undo_name(), original)
