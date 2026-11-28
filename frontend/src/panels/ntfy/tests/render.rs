//! Visible terminal cells across panel sizes and states.

use super::*;

/// Given the personal notification panel,
/// When the panel changes size,
/// Then topic, audio, exit controls and a complete QR code remain visible where supported.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/ntfy/tests.rs#L85
#[test]
fn responsive_panel_keeps_topic_audio_and_exit_visible_and_qr_whole() {
    for (width, height) in [(24, 10), (36, 16), (80, 24), (120, 36)] {
        for android in [false, true] {
            let mut app = app();
            let mut panel = Panel::new(Origin::View(1));
            panel.update(ResearchPhase::Done, String::new(), Some(fixture()));
            panel.phone(android);
            app.ntfy = Some(panel);
            let mut terminal = crate::test_screen::TestScreen::new(width, height);
            terminal
                .draw(|frame| {
                    crate::ui::draw(frame, &mut app, Instant::now());
                })
                .unwrap();
            let buffer = terminal.backend().buffer();
            let text = buffer
                .content()
                .iter()
                .map(|c| c.symbol())
                .collect::<String>();
            assert!(text.contains(crate::tr!("Esc back", "Esc voltar")));
            if height >= 16 {
                assert!(text.contains("xupon-deivid-123456"));
                assert!(!text.contains("Jessica"));
            }
            if width == 120 {
                assert!(text.contains(crate::tr!("Scan with your", "Aponte a câmera")));
                let panel = app.ntfy.as_ref().unwrap();
                let expected = panel.qr.chars().filter(|c| *c != '\n').count();
                let actual = buffer
                    .content()
                    .iter()
                    .filter(|c| c.bg == Color::White)
                    .count();
                assert_eq!(actual, expected, "QR nunca pode ser cortado");
                // Optionally save an artifact for verification with an independent decoder.
                if let Ok(path) = std::env::var("XUPON_QR_PREVIEW") {
                    let rows: Vec<Vec<_>> = (0..height)
                        .map(|y| {
                            (0..width)
                                .filter_map(|x| {
                                    let c = &buffer[(x, y)];
                                    (c.bg == Color::White).then_some(c.symbol())
                                })
                                .collect()
                        })
                        .filter(|r: &Vec<_>| !r.is_empty())
                        .collect();
                    let w = rows[0].len();
                    let h = rows.len() * 2;
                    let mut pixels = format!("P5\n{} {}\n255\n", w * 8, h * 8).into_bytes();
                    for row in rows {
                        for half in 0..2 {
                            for _ in 0..8 {
                                for cell in &row {
                                    let dark = *cell == "█"
                                        || (half == 0 && *cell == "▀")
                                        || (half == 1 && *cell == "▄");
                                    pixels
                                        .extend(std::iter::repeat_n(if dark { 0 } else { 255 }, 8));
                                }
                            }
                        }
                    }
                    std::fs::write(
                        format!("{path}-{}.pgm", if android { "android" } else { "iphone" }),
                        pixels,
                    )
                    .unwrap();
                }
            }
        }
    }
}
