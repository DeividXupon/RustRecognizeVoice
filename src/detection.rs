use std::time::{Duration, Instant};

/// Filtra picos isolados e evita executar a ação repetidamente na mesma fala.
pub struct Detector {
    threshold: f32,
    confirm_frames: u8,
    cooldown: Duration,
    last_trigger: Option<Instant>,
    consecutive: u8,
    armed: bool,
}

impl Detector {
    pub fn new(threshold: f32, confirm_frames: u8, cooldown: Duration) -> Self {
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

    pub fn threshold(&self) -> f32 {
        self.threshold
    }

    pub fn confirm_frames(&self) -> u8 {
        self.confirm_frames
    }

    pub fn progress(&self) -> u8 {
        self.consecutive
    }

    pub fn reset_confirmation(&mut self) {
        self.consecutive = 0;
    }

    /// O ajuste vale para os próximos blocos e preserva a trava de repetição.
    pub fn adjust_threshold(&mut self, increase: bool) {
        let threshold = if increase {
            (self.threshold + 0.01).min(1.0)
        } else {
            // Preserva valores menores que 0.01 fornecidos explicitamente pela CLI.
            (self.threshold - 0.01).max(0.01).min(self.threshold)
        };
        if threshold != self.threshold {
            // Evita acumular arredondamentos que rejeitem um score igual ao exibido.
            self.threshold = (threshold * 100.0).round() / 100.0;
        }
        self.reset_confirmation();
    }

    pub fn update(&mut self, score: f32, now: Instant) -> bool {
        if !score.is_finite() || !(0.0..=1.0).contains(&score) {
            self.consecutive = 0;
            return false;
        }
        if score < self.threshold * 0.6 {
            self.armed = true;
        }
        let cooled = self
            .last_trigger
            .is_none_or(|last| now.duration_since(last) >= self.cooldown);
        if score < self.threshold || !self.armed || !cooled {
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
        assert!(!d.update(0.9, ready));
        assert!(!d.update(0.9, ready));
        assert!(d.update(0.9, ready));
    }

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
}
