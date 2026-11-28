//! Mirror wake confirmation in the terminal simulation for offline feedback.

use std::time::{Duration, Instant};

/// Reference detector for threshold crossings, consecutive frames and the cooldown interval.
pub struct Detector {
    threshold: f64,
    confirm_frames: u8,
    cooldown: Duration,
    last_trigger: Option<Instant>,
    consecutive: u8,
    armed: bool,
}

impl Detector {
    /// Start armed with the requested sensitivity, confirmation length and cooldown.
    pub fn new(threshold: f64, confirm_frames: u8, cooldown: Duration) -> Self {
        assert!(threshold.is_finite() && threshold > 0.0 && threshold <= 1.0);
        assert!(confirm_frames > 0);
        Self {
            threshold,
            confirm_frames,
            cooldown,
            last_trigger: None,
            consecutive: 0,
            armed: true,
        }
    }

    /// Return the current probability threshold.
    pub fn threshold(&self) -> f64 {
        self.threshold
    }

    /// Return the consecutive qualifying frame count.
    pub fn progress(&self) -> u8 {
        self.consecutive
    }

    /// Clear partial evidence collected before a discontinuity or settings change.
    pub fn reset_confirmation(&mut self) {
        self.consecutive = 0;
    }

    /// Change sensitivity within the supported range and reset partial confirmation.
    pub fn adjust_threshold(&mut self, increase: bool) {
        let threshold = if increase {
            (self.threshold + 0.01).min(1.0)
        } else {
            // Preserve explicitly supplied CLI thresholds below 0.01.
            (self.threshold - 0.01).max(0.01).min(self.threshold)
        };
        if threshold != self.threshold {
            // Round once to avoid rejecting a score that equals the displayed threshold.
            self.threshold = (threshold * 1_000_000.0).round() / 1_000_000.0;
        }
        self.reset_confirmation();
    }

    /// Report a single activation for a sustained crossing, respecting rearming and cooldown.
    pub fn update(&mut self, score: f32, now: Instant) -> bool {
        if !score.is_finite() || !(0.0..=1.0).contains(&score) {
            self.consecutive = 0;
            return false;
        }
        // ONNX returns float32. Compare in float64 to match the reference expression float(score)
        // >= 0.999622.
        if f64::from(score) < self.threshold {
            self.armed = true;
            self.consecutive = 0;
            return false;
        }
        let cooled = self
            .last_trigger
            .is_none_or(|last| now.duration_since(last) >= self.cooldown);
        if !self.armed || !cooled {
            // A crossing during cooldown consumes the edge. A sustained high score must not
            // trigger when the timer expires.
            self.armed = false;
            self.consecutive = 0;
            return false;
        }
        self.consecutive = self.consecutive.saturating_add(1);
        if self.consecutive >= self.confirm_frames {
            self.last_trigger = Some(now);
            self.armed = false;
            self.consecutive = 0;
            return true;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Given the calibrated wake reference,
    /// When shared frame sequences are replayed,
    /// Then activation agrees with the original detector.
    ///
    /// Source: contracts/wake-policy.json
    #[test]
    fn backend_fixtures_match_the_original_detector() {
        #[derive(serde::Deserialize)]
        struct Case {
            threshold: f64,
            confirm_frames: u8,
            cooldown_ms: u64,
            frames: Vec<(u64, Option<f32>, bool)>,
        }
        let cases: Vec<Case> =
            serde_json::from_str(include_str!("../../../contracts/wake-policy.json")).unwrap();
        for case in cases {
            let start = Instant::now();
            let mut detector = Detector::new(
                case.threshold,
                case.confirm_frames,
                Duration::from_millis(case.cooldown_ms),
            );
            for (ms, score, expected) in case.frames {
                assert_eq!(
                    detector.update(score.unwrap_or(f32::NAN), start + Duration::from_millis(ms)),
                    expected
                );
            }
        }
    }

    /// Given the calibrated wake reference,
    /// When two-frame confirmation and cooldown are configured,
    /// Then another wake requires a new utterance after cooldown.
    ///
    /// Source: contracts/wake-policy.json
    #[test]
    fn requires_two_frames_and_a_new_utterance_after_cooldown() {
        let mut d = Detector::new(0.5, 2, Duration::from_secs(2));
        let t = Instant::now();
        assert!(!d.update(0.8, t));
        assert!(d.update(0.9, t + Duration::from_millis(80)));
        assert!(!d.update(0.9, t + Duration::from_secs(3)));
        assert!(!d.update(0.1, t + Duration::from_secs(4)));
        assert!(!d.update(0.8, t + Duration::from_secs(4)));
        assert!(d.update(0.8, t + Duration::from_secs(4)));
    }

    /// Given the calibrated wake reference,
    /// When an isolated spike, invalid score or early repeat arrives,
    /// Then no wake is accepted.
    ///
    /// Source: contracts/wake-policy.json
    #[test]
    fn ignores_isolated_spikes_invalid_scores_and_early_repeats() {
        let mut d = Detector::new(0.5, 2, Duration::from_secs(2));
        let t = Instant::now();
        for score in [0.8, 0.2, f32::NAN, f32::INFINITY, 2.0, -1.0, 0.8] {
            assert!(!d.update(score, t));
        }
        assert!(d.update(0.9, t));
        for score in [0.0, 0.8, 0.9] {
            assert!(!d.update(score, t + Duration::from_secs(1)));
        }
    }

    /// Given the calibrated wake reference,
    /// When a stricter filter receives moderate scores or brief peaks,
    /// Then these inputs are rejected.
    ///
    /// Source: contracts/wake-policy.json
    #[test]
    fn stricter_filter_rejects_moderate_scores_and_short_peaks() {
        let mut d = Detector::new(0.8, 3, Duration::from_secs(2));
        let t = Instant::now();
        for score in [0.7, 0.7, 0.7, 0.95, 0.95, 0.2, 0.95, f32::NAN, 0.8, 0.8] {
            assert!(!d.update(score, t));
        }
        assert_eq!(d.progress(), 2);
        assert!(d.update(0.8, t));
        assert_eq!(d.progress(), 0);
        for _ in 0..10 {
            assert!(!d.update(0.99, t + Duration::from_secs(3)));
        }
        assert_eq!(d.progress(), 0);
    }

    /// Given the calibrated wake reference,
    /// When high frames arrive during cooldown,
    /// Then they cannot count toward the next confirmation.
    ///
    /// Source: contracts/wake-policy.json
    #[test]
    fn cooldown_frames_do_not_count_towards_the_next_confirmation() {
        let mut d = Detector::new(0.8, 3, Duration::from_secs(2));
        let t = Instant::now();
        assert!(!d.update(0.9, t));
        assert!(!d.update(0.9, t));
        assert!(d.update(0.9, t));
        let early = t + Duration::from_secs(1);
        for score in [0.0, 0.9, 0.9, 0.9] {
            assert!(!d.update(score, early));
        }
        assert_eq!(d.progress(), 0);
        let ready = t + Duration::from_secs(2);
        // The previous crossing was blocked. A fresh crossing can trigger after release.
        assert!(!d.update(0.9, ready));
        assert!(!d.update(0.79, ready));
        assert!(!d.update(0.9, ready));
        assert!(!d.update(0.9, ready));
        assert!(d.update(0.9, ready));
    }

    /// Given the calibrated wake reference,
    /// When the threshold is adjusted mid-confirmation,
    /// Then pending frames clear and repeat protection survives.
    ///
    /// Source: contracts/wake-policy.json
    #[test]
    fn adjustment_discards_pending_frames_and_preserves_repeat_lock() {
        let mut d = Detector::new(0.8, 3, Duration::from_secs(2));
        let t = Instant::now();
        assert!(!d.update(0.9, t));
        assert!(!d.update(0.9, t));
        d.adjust_threshold(true);
        assert_eq!(d.progress(), 0);
        assert_eq!(d.threshold(), 0.81);
        assert!(!d.update(0.805, t));
        assert!(!d.update(0.9, t));
        assert!(!d.update(0.9, t));
        assert!(d.update(0.9, t));
        d.adjust_threshold(false);
        for _ in 0..5 {
            assert!(!d.update(0.9, t + Duration::from_secs(3)));
        }
        for _ in 0..120 {
            d.adjust_threshold(false);
        }
        assert_eq!(d.threshold(), 0.01);
        for _ in 0..98 {
            d.adjust_threshold(true);
        }
        assert_eq!(d.threshold(), 0.99);
        let ready = t + Duration::from_secs(3);
        assert!(!d.update(0.0, ready));
        assert!(!d.update(0.989, ready));
        assert!(!d.update(0.99, ready));
        assert!(!d.update(0.99, ready));
        assert!(d.update(0.99, ready));
        for _ in 0..3 {
            d.adjust_threshold(true);
        }
        assert_eq!(d.threshold(), 1.0);
        d.adjust_threshold(false);
        assert_eq!(d.threshold(), 0.99);
    }

    /// Given the calibrated wake reference,
    /// When the score returns to threshold or crosses during cooldown,
    /// Then rearming and consumed edges match the calibration.
    ///
    /// Source: contracts/wake-policy.json
    #[test]
    fn colab_rule_rearms_at_threshold_and_consumes_edges_during_cooldown() {
        let mut d = Detector::new(0.999622, 1, Duration::from_secs(2));
        let t = Instant::now();
        assert!(!d.update(0.9996, t));
        assert!(d.update(0.9997, t));
        assert!(!d.update(1.0, t + Duration::from_secs(3)));
        // A small dip below threshold rearms detection.
        assert!(!d.update(0.9996, t + Duration::from_secs(3)));
        assert!(d.update(0.9997, t + Duration::from_secs(3)));
        assert!(!d.update(0.9996, t + Duration::from_secs(4)));
        assert!(!d.update(0.9997, t + Duration::from_secs(4)));
        assert!(!d.update(1.0, t + Duration::from_secs(6)));
        assert!(!d.update(0.9996, t + Duration::from_secs(6)));
        assert!(d.update(1.0, t + Duration::from_secs(6)));
    }

    /// Given the calibrated wake reference,
    /// When the threshold is displayed and adjusted,
    /// Then the recommended decimal precision is retained.
    ///
    /// Source: contracts/wake-policy.json
    #[test]
    fn threshold_precision_and_adjustments_preserve_recommended_decimal() {
        let mut d = Detector::new(0.999622, 1, Duration::from_secs(2));
        assert_eq!(format!("{:.6}", d.threshold()), "0.999622");
        d.adjust_threshold(false);
        assert_eq!(d.threshold(), 0.989622);
        d.adjust_threshold(true);
        assert_eq!(d.threshold(), 0.999622);
        let rounded = 0.999622_f32;
        let below = f32::from_bits(rounded.to_bits() - 1);
        let above = f32::from_bits(rounded.to_bits() + 1);
        let t = Instant::now();
        assert!(!d.update(below, t));
        assert_eq!(d.update(rounded, t), f64::from(rounded) >= 0.999622);
        let mut fresh = Detector::new(0.999622, 1, Duration::from_secs(2));
        assert!(fresh.update(above, t));
    }
}
