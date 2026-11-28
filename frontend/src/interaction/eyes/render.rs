//! Rasterize eyes and the voice overlay into colored terminal Braille cells.

use super::animation::{Contour, Scene, mix};
use ratatui::{Frame, buffer::Cell, style::Color};
use tiny_skia::{
    Color as Ink, FillRule, GradientStop, LinearGradient, Mask, Paint, Path, PathBuilder, Pixmap,
    Point, SpreadMode, Stroke, Transform,
};

/// Convert a closed contour into the rasterizer's path.
fn path(points: &Contour) -> Path {
    let mut p = PathBuilder::new();
    p.move_to(points[0], points[1]);
    for c in points[2..].as_chunks::<6>().0 {
        p.cubic_to(c[0], c[1], c[2], c[3], c[4], c[5]);
    }
    p.close();
    p.finish().unwrap()
}

/// Build a linear paint gradient between the supplied endpoints.
fn gradient(start: (f32, f32), end: (f32, f32), stops: Vec<GradientStop>) -> Paint<'static> {
    Paint {
        shader: LinearGradient::new(
            Point::from_xy(start.0, start.1),
            Point::from_xy(end.0, end.1),
            stops,
            SpreadMode::Pad,
            Transform::identity(),
        )
        .unwrap(),
        ..Paint::default()
    }
}

/// Construct an opaque gradient stop at a normalized offset.
fn stop(at: f32, r: u8, g: u8, b: u8) -> GradientStop {
    GradientStop::new(at, Ink::from_rgba8(r, g, b, 255))
}

/// Build reusable eye-layer paints for the renderer.
fn paints() -> Vec<Paint<'static>> {
    let mut paints = vec![gradient(
        (185., 23.),
        (145., 221.),
        vec![
            stop(0., 53, 20, 87),
            stop(0.46, 85, 33, 139),
            stop(1., 120, 64, 172),
        ],
    )];
    for i in 1..40 {
        let d = i as f32 / 40.;
        let light = 12. * (-((d - 0.08) / 0.07).powi(2)).exp() + 47. * d.powf(2.4);
        let lit = |at, r: f32, g: f32, b: f32| {
            stop(
                at,
                (r + light).round() as u8,
                (g + 0.82 * light).round() as u8,
                (b + 1.15 * light).round() as u8,
            )
        };
        paints.push(gradient(
            (149. + 16. * d, 73. + 8. * d),
            (166. + 13. * d, 177. - 9. * d),
            vec![lit(0., 60., 24., 104.), lit(1., 111., 56., 162.)],
        ));
    }
    let mut violet = Paint::default();
    violet.set_color_rgba8(139, 53, 255, 255);
    paints.push(violet);
    paints
}

/// Map one side of the eye scene into viewport coordinates.
fn eye_transform(s: &Scene, side: f32, viewport: Transform) -> Transform {
    let (sin, cos) = (s.motion.gaze / 7.5 * 8.).to_radians().sin_cos();
    let lateral = side * 115.;
    let scale = 520. / (520. - (80. * (cos - 1.) - lateral * sin));
    let cx = 300. + (lateral * cos + 80. * sin) * scale;
    let pitch = s.motion.pitch.to_radians();
    let dy = s.y + s.breath + s.motion.bob + 80. * pitch.sin() + 125. * (1. - pitch.cos());
    let lid = if side < 0. { 1. - s.motion.squint } else { 1. };
    viewport
        .pre_translate(0., dy)
        .pre_scale(1., pitch.cos())
        .pre_rotate_at(s.motion.roll, 300., 125.)
        .pre_translate(cx, 125.)
        .pre_scale(-side * scale * cos, scale * lid)
        .pre_translate(-185., -125.)
}

// Each Braille dot samples premultiplied RGBA over black. Two colors per cell keep the interior
// solid and the edges smooth.
const BITS: [u8; 8] = [1, 8, 2, 16, 4, 32, 64, 128];

/// Map the eight subcell samples to terminal dots and foreground/background color.
fn braille(cell: &mut Cell, dots: [[u8; 3]; 8]) {
    let rgb = |p: [u8; 3]| Color::Rgb(p[0], p[1], p[2]);
    if dots.iter().all(|&d| d == dots[0]) {
        cell.set_char(' ').set_bg(rgb(dots[0]));
        return;
    }
    let colors = dots.map(|p| u16::from(p[0]) + u16::from(p[1]) + u16::from(p[2]));
    let min = *colors.iter().min().unwrap();
    let max = *colors.iter().max().unwrap();
    let mut mask = 0u8;
    let mut sum = [[0u16; 3]; 2];
    let mut counts = [0u16; 2];
    for (i, p) in dots.iter().enumerate() {
        let bright = colors[i] > (min + max) / 2;
        if bright {
            mask |= BITS[i];
        }
        let group = usize::from(bright);
        counts[group] += 1;
        for (total, c) in sum[group].iter_mut().zip(p) {
            *total += u16::from(*c);
        }
    }
    let mean = |i: usize| rgb(sum[i].map(|n| (n / counts[i].max(1)) as u8));
    // Draw the minority color with dots over a continuous background to preserve violet fill where
    // only a sliver of the outline is missing.
    let background = usize::from(counts[1] > counts[0]);
    if background == 1 {
        mask = !mask;
    }
    cell.set_char(char::from_u32(0x2800 + u32::from(mask)).unwrap())
        .set_bg(mean(background))
        .set_fg(mean(1 - background));
}

/// Parameters for the audible speech overlay under the eyes.
pub(super) struct VoiceWave<'a> {
    pub levels: &'a std::collections::VecDeque<f32>,
    pub time: f64,
}

impl VoiceWave<'_> {
    /// Draw the current voice filaments into the same pixel viewport as the eyes.
    fn paint(self, pixels: &mut Pixmap, viewport: Transform) {
        use std::f32::consts::{PI, TAU};
        let history = self.levels;
        let Some(&last) = history.back() else { return };
        let gain = |db: f32| ((db + 60.) / 52.).clamp(0., 1.);
        let strength = gain(last);
        if strength == 0. {
            return;
        }
        // All three filaments share the playback RMS envelope. Phase offsets the curves between
        // consecutive meter samples.
        let count = history.len().min(24);
        let phase = ((self.time * 4.2) % f64::from(TAU)) as f32;
        let palette = [[126, 58, 255], [194, 103, 255], [215, 168, 255]];
        for (line, [r, g, b]) in palette.into_iter().enumerate() {
            let offset = line as f32 * TAU / 3.;
            let mut path = PathBuilder::new();
            for i in 0..=96 {
                let u = i as f32 / 96.;
                let pos = u * (count - 1) as f32;
                let index = history.len() - count + pos as usize;
                let local = super::lerp(
                    gain(history[index]),
                    gain(history[(index + 1).min(history.len() - 1)]),
                    pos.fract(),
                );
                let taper = (PI * u).sin();
                let amplitude = taper * strength * (7. + 8. * local);
                let oscillation = (u * TAU * 1.8 - phase + offset).sin()
                    + 0.27 * (u * TAU * 3. + phase + offset).sin();
                let x = 177. + 246. * u;
                let y = 229. + taper * (line as f32 - 1.) * 4. + amplitude * oscillation;
                if i == 0 {
                    path.move_to(x, y);
                } else {
                    path.line_to(x, y);
                }
            }
            let path = path.finish().unwrap();
            let mut paint = Paint::default();
            for (width, opacity) in [(5.5, 43.), (2.1, 245.)] {
                paint.set_color_rgba8(r, g, b, (opacity * strength.sqrt()) as u8);
                pixels.stroke_path(
                    &path,
                    &paint,
                    &Stroke {
                        width,
                        ..Stroke::default()
                    },
                    viewport,
                    None,
                );
            }
        }
    }
}

/// Reuse paths and paints across terminal redraws.
pub(super) struct Renderer {
    paints: Vec<Paint<'static>>,
    surface: Option<(Pixmap, Mask)>,
}

impl Renderer {
    /// Prepare layer paints and rendering state for the first frame.
    pub fn new() -> Self {
        Self {
            paints: paints(),
            surface: None,
        }
    }

    /// Render scene geometry and optional speech feedback into the pixel buffer.
    fn raster(
        &mut self,
        s: &Scene,
        w: u32,
        h: u32,
        cell_aspect: f32,
        voice: Option<VoiceWave>,
    ) -> Option<&Pixmap> {
        if self
            .surface
            .as_ref()
            .is_none_or(|(p, _)| p.width() != w || p.height() != h)
        {
            self.surface = Some((Pixmap::new(w, h)?, Mask::new(w, h)?));
        }
        let (pixels, clip) = self.surface.as_mut()?;
        pixels.fill(Ink::TRANSPARENT);
        clip.clear();
        // Match SVG xMidYMid meet while accounting for the physical aspect ratio of a Braille dot.
        let dot_aspect = cell_aspect * 2.;
        let sy = (w as f32 * dot_aspect / 600.).min(h as f32 / 280.);
        let sx = sy / dot_aspect;
        let viewport =
            Transform::from_translate((w as f32 - 600. * sx) / 2., (h as f32 - 280. * sy) / 2.)
                .pre_scale(sx, sy);
        let eyes = [
            (-1., eye_transform(s, -1., viewport)),
            (1., eye_transform(s, 1., viewport)),
        ];
        let dx = -0.6 * s.motion.gaze * s.depth;
        let dy = -0.6 * s.y * s.depth;
        for (i, paint) in self.paints.iter().enumerate() {
            let depth = i as f32 / 40.;
            let contour = path(&mix(&s.front, &s.rear, depth));
            for (side, eye) in eyes {
                if i == 0 {
                    clip.fill_path(&contour, FillRule::Winding, true, eye);
                }
                let transform = eye.pre_translate(-side * dx * depth, dy * depth);
                pixels.fill_path(&contour, paint, FillRule::Winding, transform, None);
            }
        }
        pixels.apply_mask(clip);
        if let Some(voice) = voice {
            voice.paint(pixels, viewport);
        }
        Some(pixels)
    }

    /// Convert the rasterized scene into cells on the supplied terminal frame.
    pub fn draw(&mut self, frame: &mut Frame, s: &Scene, aspect: f32, voice: Option<VoiceWave>) {
        let area = frame.area();
        let Some(bitmap) = self.raster(
            s,
            u32::from(area.width) * 2,
            u32::from(area.height) * 4,
            aspect,
            voice,
        ) else {
            return;
        };
        let stride = bitmap.width() as usize;
        let pixels = bitmap.pixels();
        for row in 0..area.height {
            for col in 0..area.width {
                let base = usize::from(row) * 4 * stride + usize::from(col) * 2;
                let cell = &mut frame.buffer_mut()[(area.x + col, area.y + row)];
                let dots = std::array::from_fn(|i| {
                    let p = pixels[base + (i / 2) * stride + i % 2];
                    [p.red(), p.green(), p.blue()]
                });
                braille(cell, dots);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::eyes::animation::Animation;

    /// Given an eye renderer with a synthetic frame,
    /// When a neutral frame is drawn,
    /// Then two violet eyes have a recessed edge.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/eyes/render.rs#L297
    #[test]
    fn neutral_frame_has_two_violet_eyes_with_a_recessed_edge() {
        let scene = Animation::new(fastrand::Rng::with_seed(1)).advance(0.);
        let mut renderer = Renderer::new();
        let pixels = renderer.raster(&scene, 600, 280, 0.5, None).unwrap();
        let pixel = |x: usize, y: usize| {
            let p = pixels.pixels()[y * 600 + x];
            [p.red(), p.green(), p.blue()]
        };
        for x in [185, 414] {
            assert_eq!(pixel(x, 124), [139, 53, 255]);
        }
        for x in [100, 300, 499] {
            assert_eq!(pixel(x, 110), [0, 0, 0]);
        }
        for x in [120, 479] {
            let [r, g, b] = pixel(x, 110);
            assert!(b > r && r > g && b < 255);
        }
    }

    /// Given an eye renderer with a synthetic frame,
    /// When speech changes to silence,
    /// Then the filaments move below the eyes and disappear on silence.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/eyes/render.rs#L318
    #[test]
    fn voice_filaments_move_below_the_eyes_and_disappear_on_silence() {
        let scene = Animation::new(fastrand::Rng::with_seed(1)).advance(0.);
        let mut renderer = Renderer::new();
        let mut frame = |levels: &[f32], time| {
            let history = levels.iter().copied().collect();
            let voice = VoiceWave {
                levels: &history,
                time,
            };
            renderer
                .raster(&scene, 600, 280, 0.5, Some(voice))
                .unwrap()
                .data()
                .to_vec()
        };
        let silent = frame(&[-90.], 0.);
        let speaking = frame(&[-24., -12.], 0.);
        let next = frame(&[-24., -12.], 0.2);
        let bottom = 600 * 200 * 4;
        assert_eq!(silent[..bottom], speaking[..bottom]);
        assert!(silent[bottom..].iter().all(|b| *b == 0));
        assert_ne!(speaking[bottom..], silent[bottom..]);
        assert_ne!(speaking[bottom..], next[bottom..]);
    }

    /// Given an eye renderer with a synthetic frame,
    /// When dots occupy the lower left and upper right cells,
    /// Then the braille renderer selects the matching bits.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/eyes/render.rs#L344
    #[test]
    fn braille_places_the_lower_left_and_upper_right_dots() {
        let mut c = Cell::default();
        let mut dots = [[0; 3]; 8];
        dots[1] = [139, 53, 255];
        dots[6] = dots[1];
        braille(&mut c, dots);
        assert_eq!(c.symbol(), "⡈");
        assert_eq!(c.fg, Color::Rgb(139, 53, 255));
        assert_eq!(c.bg, Color::Rgb(0, 0, 0));
    }
}
