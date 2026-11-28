use super::*;

/// Given the laughter eye animation,
/// When the animation enters on a beat,
/// Then the expected SVG contours survive the transition.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/eyes/animation/tests.rs#L4
#[test]
fn laughter_keeps_the_svg_contours_while_entering_on_a_beat() {
    let mut animation = Animation::new(fastrand::Rng::with_seed(17));
    assert_eq!(animation.catalog.len(), 79);
    let index = animation
        .catalog
        .iter()
        .position(|e| e.tag == "laughs")
        .unwrap();
    animation.select(index);
    // Quadro de xupon-idle.html aos 208 ms, durante a primeira batida.
    for _ in 0..13 {
        animation.advance(16.);
    }
    let scene = animation.advance(0.);
    for (actual, expected) in [
        (scene.front[1], 127.911),
        (scene.front[8], 206.779),
        (scene.front[21], 121.504),
        (scene.rear[0], 122.661),
        (scene.rear[19], 122.961),
        (scene.rear[27], 130.514),
    ] {
        assert!((actual - expected).abs() < 0.001);
    }
}
