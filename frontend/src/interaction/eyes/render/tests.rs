//! Verify the eye and audio layers in the terminal rasterizer.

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
            .raster(&scene, 600, 280, 0.5, Some(AudioOverlay::Playback(voice)))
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

/// Given a pair of eyes and two microphone levels,
/// When capture plasma is rendered,
/// Then blue filaments enter from both sides and the moving tint keeps violet inside each eye.
///
/// Source: docs/reference/controls.md#choose-a-run-mode
#[test]
fn incoming_plasma_reacts_to_speech_and_tints_the_eyes() {
    use std::time::{Duration, Instant};

    let scene = Animation::new(fastrand::Rng::with_seed(1)).advance(0.);
    let mut renderer = Renderer::new();
    let start = Instant::now();
    let mut frame = |level, steps| {
        let mut plasma = ListeningPlasma::default();
        for step in 0..steps {
            let now = start + Duration::from_millis(step * 40);
            plasma.update(1, Some((now, level)), now);
        }
        let audio = plasma.is_active().then_some(AudioOverlay::Capture(&plasma));
        renderer
            .raster(&scene, 600, 280, 0.5, audio)
            .unwrap()
            .data()
            .to_vec()
    };
    let idle = frame(-80., 6);
    let quiet = frame(-43., 6);
    let loud = frame(-19., 6);
    let moving = frame(-19., 9);
    let green = |bitmap: &[u8], x: usize, y: usize| bitmap[(y * 600 + x) * 4 + 1];
    let side_light = |bitmap: &[u8], from, to| {
        (0..280)
            .flat_map(|y| (from..to).map(move |x| u32::from(green(bitmap, x, y))))
            .sum::<u32>()
    };
    for (from, to) in [(0, 105), (495, 600)] {
        assert_eq!(side_light(&idle, from, to), 0);
        assert!(side_light(&loud, from, to) > side_light(&quiet, from, to));
        assert!(side_light(&quiet, from, to) > 0);
    }
    for (outer, inner) in [(151, 230), (449, 370)] {
        let tint = |bitmap: &[u8], x| green(bitmap, x, 124).saturating_sub(green(&idle, x, 124));
        assert!(tint(&loud, outer) > tint(&quiet, outer));
        assert!(tint(&loud, outer) > tint(&loud, inner) + 25);
        assert_ne!(tint(&loud, outer), tint(&moving, outer));
    }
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
