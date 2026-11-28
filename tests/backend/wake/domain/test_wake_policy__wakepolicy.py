"""Protocol compatibility and backend-owned activation without a terminal or hardware."""

from tests.support import CHECKOUT
import json
from unittest import TestCase
from xupon.voice_interaction.wake_word.policy import WakePolicy


class WakePolicyTests(TestCase):
    def test_shared_frame_sequences_match_the_original_detector(self) -> None:
        """Given the versioned wake policy contract,
        When timed frame scores are replayed,
        Then each activation agrees with the shared detector sequence.

        Source: contracts/wake-policy.json
        """
        path = CHECKOUT / "contracts/wake-policy.json"
        for case in json.loads(path.read_text()):
            now = 0.0
            policy = WakePolicy(
                case["threshold"],
                case["confirm_frames"],
                case["cooldown_ms"],
                lambda *_a, **_k: None,
                lambda: now,
            )
            for ms, score, accepted in case["frames"]:
                now = ms / 1000
                self.assertEqual(policy.update(score), accepted)

    def test_incomplete_and_blocked_edges_do_not_fire_later(self) -> None:
        """Given the versioned wake policy contract,
        When incomplete or cooldown-blocked edges occur,
        Then they cannot turn into a delayed activation.

        Source: contracts/wake-policy.json
        """
        now = 0.0
        policy = WakePolicy(0.75, 2, 2000, lambda *_a, **_k: None, lambda: now)
        for score in [float("nan"), 1.0, None, 1.0, -1.0, 1.0, 1.2, 0.0, 0.75]:
            self.assertFalse(policy.update(score))
        self.assertTrue(policy.update(0.75))
        now = 1.0
        self.assertFalse(policy.update(0.0))
        self.assertFalse(policy.update(1.0))
        now = 2.0
        self.assertFalse(policy.update(1.0))
        self.assertFalse(policy.update(0.0))
        self.assertFalse(policy.update(0.75))
        self.assertTrue(policy.update(0.75))

    def test_adjustments_reset_confirmation_and_keep_the_repeat_lock(self) -> None:
        """Given a detector with an in-progress or already confirmed wake,
        When the threshold is adjusted,
        Then confirmation resets, the repeat lock is preserved and the threshold stays within bounds.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_wake_policy.py#L65-L81
        """
        policy = WakePolicy(0.999622, 2, 0, lambda *_a, **_k: None)
        self.assertFalse(policy.update(1.0))
        policy.adjust(False)
        self.assertEqual(policy.threshold, 0.989622)
        self.assertEqual(policy.progress, 0)
        self.assertFalse(policy.update(1.0))
        self.assertTrue(policy.update(1.0))
        policy.adjust(True)
        self.assertEqual(policy.threshold, 0.999622)
        self.assertFalse(policy.update(1.0))
        for _ in range(120):
            policy.adjust(False)
        self.assertEqual(policy.threshold, 0.01)
        for _ in range(120):
            policy.adjust(True)
        self.assertEqual(policy.threshold, 1.0)
