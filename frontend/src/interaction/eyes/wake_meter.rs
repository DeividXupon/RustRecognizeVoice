//! Map the wake score to a displayed fill and ease between successive targets.

use super::motion;
use std::time::{Duration, Instant};

const TRANSITION_TIME: Duration = Duration::from_millis(240);
const FILL_POINTS: [(f64, f64); 6] = [
    (0., 0.),
    (0.025, 0.10),
    (0.10, 0.25),
    (0.25, 0.50),
    (0.50, 0.75),
    (1., 1.),
];

/// Interpolate adjacent fill levels using the score divided by the activation threshold.
fn target_fill(ratio: f64) -> f64 {
    let ratio = ratio.clamp(0., 1.);
    let upper = FILL_POINTS
        .partition_point(|&(score, _)| score < ratio)
        .max(1);
    let (low_score, low_fill) = FILL_POINTS[upper - 1];
    let (high_score, high_fill) = FILL_POINTS[upper];
    let weight = (ratio - low_score) / (high_score - low_score);
    low_fill + (high_fill - low_fill) * weight
}

/// Keep the current fill continuous when the score changes during a transition.
#[derive(Default)]
pub(super) struct WakeMeter {
    target: f64,
    transition: Option<(Instant, f64)>,
}

impl WakeMeter {
    /// Indicate when the meter needs the animation redraw interval.
    pub(super) fn is_animating(&self) -> bool {
        self.transition.is_some()
    }

    /// Sample the displayed fill and start any new transition from that position.
    pub(super) fn update(&mut self, ratio: f64, now: Instant) -> f64 {
        let shown = self.fill_at(now);
        let target = target_fill(ratio);
        if self.target != target {
            self.target = target;
            self.transition = (shown != target).then_some((now, shown));
        }
        shown
    }

    /// Sample the ease-in-out curve and release the transition when it finishes.
    fn fill_at(&mut self, now: Instant) -> f64 {
        let Some((started, from)) = self.transition else {
            return self.target;
        };
        let elapsed = now.saturating_duration_since(started);
        if elapsed >= TRANSITION_TIME {
            self.transition = None;
            return self.target;
        }
        let progress = elapsed.as_secs_f32() / TRANSITION_TIME.as_secs_f32();
        from + (self.target - from) * f64::from(motion::smooth(progress))
    }
}
