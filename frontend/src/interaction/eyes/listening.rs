//! Animate incoming plasma and light the eyes with the microphone envelope.

use std::{
    f32::consts::TAU,
    time::{Duration, Instant},
};
use tiny_skia::{
    Color, FillRule, GradientStop, LineCap, LinearGradient, Paint, Path, PathBuilder, Pixmap,
    Point, Rect, SpreadMode, Stroke, Transform,
};

use super::lerp;

const LEVEL_MAX_AGE: Duration = Duration::from_millis(240);
// This range affects the picture alone. Capture and voice activity use their own settings.
const QUIET_DBFS: f32 = -52.;
const STRONG_DBFS: f32 = -18.;
const CYAN: [u8; 3] = [68, 210, 255];

/// Lift the brightness of softer speech while retaining a gradual fade to black.
fn brightness(level: f32) -> f32 {
    let root = level.sqrt();
    root * lerp(1.60, 1., root)
}

/// Smooth the microphone level and track increases for brief plasma branches.
#[derive(Default)]
pub(super) struct ListeningPlasma {
    turn: u64,
    last: Option<Instant>,
    level: f32,
    accent: f32,
    phase: f32,
}

impl ListeningPlasma {
    /// Approach fresh input quickly and release its light smoothly during quiet gaps.
    pub(super) fn update(&mut self, turn: u64, level: Option<(Instant, f32)>, now: Instant) {
        if self.turn != turn || level.is_none() {
            *self = Self {
                turn,
                ..Self::default()
            };
        }
        let Some((sampled, dbfs)) = level else {
            return;
        };
        let elapsed = self.last.replace(now).map_or(0.016, |last| {
            now.saturating_duration_since(last).as_secs_f32()
        });
        let fresh = dbfs.is_finite() && now.saturating_duration_since(sampled) < LEVEL_MAX_AGE;
        let target = if fresh {
            ((dbfs - QUIET_DBFS) / (STRONG_DBFS - QUIET_DBFS)).clamp(0., 1.)
        } else {
            0.
        };
        let change = target - self.level;
        let response = if change > 0. { 0.043 } else { 0.126 };
        self.level += change * (1. - (-elapsed / response).exp());
        self.accent = (self.accent * (-elapsed / 0.14).exp()).max(change.max(0.));
        self.phase = (self.phase + elapsed.min(0.08) * lerp(4., 12., self.level)) % TAU;
    }

    /// Skip all drawing once the listening light has dissipated.
    pub(super) fn is_active(&self) -> bool {
        self.level > 0.012
    }

    /// Blend light into each eye and draw the blue filaments that feed it.
    pub(super) fn paint(&self, pixels: &mut Pixmap, eyes: [Transform; 2], contour: &Path) {
        let bounds = contour.bounds();
        for eye in eyes {
            self.tint_eye(pixels, eye, contour, bounds);
            self.paint_filaments(pixels, eye, bounds);
        }
    }

    /// Swing a translucent gradient across the eye while keeping the inner edge violet.
    fn tint_eye(&self, pixels: &mut Pixmap, eye: Transform, contour: &Path, bounds: Rect) {
        let brightness = brightness(self.level);
        let sway = (self.phase - 0.5).sin();
        let reach = bounds.width() * (0.53 + 0.35 * self.level + 0.05 * sway);
        let center = bounds.top() + bounds.height() * 0.5;
        let tilt = sway * lerp(11., 25., self.level);
        let start = Point::from_xy(bounds.left() - 4., center - tilt);
        let end = Point::from_xy(bounds.left() + reach, center + tilt);
        let color = |at, [r, g, b]: [u8; 3], strength| {
            GradientStop::new(
                at,
                Color::from_rgba8(r, g, b, (strength * brightness) as u8),
            )
        };
        let crest = 0.27 + 0.12 * (self.phase + 0.3).cos();
        let Some(shader) = LinearGradient::new(
            start,
            end,
            vec![
                color(0., [19, 148, 255], 234.),
                color(crest, CYAN, 252.),
                color(0.60, [38, 150, 255], 184.),
                color(0.84, [77, 115, 255], 91.),
                color(1., [103, 100, 255], 0.),
            ],
            SpreadMode::Pad,
            Transform::identity(),
        ) else {
            return;
        };
        let paint = Paint {
            shader,
            ..Paint::default()
        };
        pixels.fill_path(contour, &paint, FillRule::Winding, eye, None);
    }

    /// Bring three filaments from the viewport edge into the outer corner of each eye.
    fn paint_filaments(&self, pixels: &mut Pixmap, eye: Transform, bounds: Rect) {
        if eye.sx.abs() < 0.0001 {
            return;
        }
        let center = bounds.top() + bounds.height() * 0.5;
        let edge = if eye.sx > 0. {
            0.
        } else {
            pixels.width() as f32
        };
        let start = (edge - eye.tx - eye.kx * center) / eye.sx - 5.;
        let end = bounds.left() + lerp(12., 25., self.level);
        for lane in [-1., 0., 1.] {
            let points = |at: f32| {
                let phase = TAU * (1.05 + 0.23 * lane) * at - self.phase + 1.9 * lane;
                let ripple = phase.sin() + 0.24 * (phase * 2. - lane).sin();
                let taper = lerp(0.80, 0.12, at) + 0.30 * (std::f32::consts::PI * at).sin();
                let x = lerp(start, end, at);
                let y =
                    center + lane * lerp(61., 23., at) + ripple * taper * lerp(9., 34., self.level);
                (x, y)
            };
            let mut body = PathBuilder::new();
            let (x, y) = points(0.);
            body.move_to(x, y);
            for step in 1..=48 {
                let (x, y) = points(step as f32 / 48.);
                body.line_to(x, y);
            }
            let strength = brightness(self.level) * (1. - 0.13 * lane.abs());
            if let Some(body) = body.finish() {
                glow(pixels, &body, eye, strength, lerp(4.3, 6.6, self.level));
            }
            if lane != 0. && self.accent > 0.16 {
                let mut branch = PathBuilder::new();
                let (x, y) = points(0.76);
                let power = self.accent.min(1.);
                branch.move_to(x, y);
                branch.cubic_to(
                    x + 12.,
                    y,
                    x + 16.,
                    y + lane * (11. + 15. * power),
                    x + 31.,
                    y + lane * (17. + 24. * power),
                );
                if let Some(branch) = branch.finish() {
                    glow(pixels, &branch, eye, strength * power, 3.);
                }
            }
        }
    }
}

/// Layer a saturated blue body and outer halo around a bright cyan core.
fn glow(pixels: &mut Pixmap, path: &Path, eye: Transform, strength: f32, width: f32) {
    let mut paint = Paint::default();
    let layers = [
        (2.8, [19, 99, 255], 108.),
        (1.43, [24, 153, 255], 206.),
        (0.72, CYAN, 252.),
    ];
    for (scale, [r, g, b], alpha) in layers {
        paint.set_color_rgba8(r, g, b, (alpha * strength) as u8);
        let stroke = Stroke {
            width: width * scale,
            line_cap: LineCap::Round,
            ..Stroke::default()
        };
        pixels.stroke_path(path, &paint, &stroke, eye, None);
    }
}
