use super::*;

/// Given a dashboard rendered in memory,
/// When enrollment or an identity challenge is active,
/// Then the current spoken prompt is visible.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/activation.rs#L4
#[test]
fn enrollment_and_identity_challenge_show_the_current_spoken_prompt() {
    crate::i18n::use_portuguese_for_test();
    let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
    let mut terminal = crate::test_screen::TestScreen::new(50, 16);
    for (verifying, title) in [(false, "Cadastro por voz"), (true, "Confirmar identidade")] {
        app.handle(
            crate::worker::WorkerEvent::Registration {
                id: app.detections,
                prompt: "Pergunta atual".into(),
                verifying,
            },
            Instant::now(),
        );
        terminal
            .draw(|frame| {
                draw(frame, &mut app, Instant::now());
            })
            .unwrap();
        let text: String = terminal
            .backend()
            .buffer()
            .content()
            .iter()
            .map(|cell| cell.symbol())
            .collect();
        assert!(text.contains(title) && text.contains("Pergunta atual"));
    }
}

/// Given a dashboard rendered in memory,
/// When the calibrated threshold and score are displayed,
/// Then both retain six decimal places.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/activation.rs#L34
#[test]
fn calibrated_threshold_and_score_keep_six_decimals() {
    crate::i18n::use_portuguese_for_test();
    for (width, height) in [(36, 16), (66, 16), (100, 28)] {
        let mut app = App::new(&crate::cli::Args::parse_from([
            "xupon",
            "--threshold",
            "0.999622",
        ]));
        app.score = Some(0.9997);
        let mut terminal = crate::test_screen::TestScreen::new(width, height);
        terminal
            .draw(|frame| {
                draw(frame, &mut app, Instant::now());
            })
            .unwrap();
        let text = terminal
            .backend()
            .buffer()
            .content()
            .iter()
            .map(|cell| cell.symbol())
            .collect::<String>();
        assert!(text.contains("0.999622"), "{width}×{height}: {text}");
        assert!(text.contains("0.999700"), "{width}×{height}: {text}");
    }
}

/// Given a dashboard rendered in memory,
/// When spoken output starts then finishes,
/// Then purple output levels yield to the cyan microphone meter.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/activation.rs#L58
#[test]
fn spoken_output_uses_purple_real_levels_then_returns_to_cyan_microphone() {
    crate::i18n::use_portuguese_for_test();
    use crate::worker::WorkerEvent;
    let now = Instant::now();
    for overlay in ["main", "weather", "calendar", "ntfy"] {
        for (width, height) in [(36, 16), (66, 16), (100, 28)] {
            let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
            app.detail.clear();
            app.device = "Microfone de teste".into();
            app.answer_phase = AnswerPhase::Generating;
            app.voice_phase = VoicePhase::Waiting;
            app.handle(
                WorkerEvent::Frame {
                    level_db: -40.0,
                    score: None,
                    sequence: 1,
                },
                now,
            );
            app.handle(
                WorkerEvent::VoiceLevel {
                    expression: None,
                    reply_timing: None,
                    id: 0,
                    level_db: -12.0,
                    playing: true,
                },
                now,
            );
            if overlay == "calendar" {
                app.handle(
                    WorkerEvent::Calendar {
                        id: 0,
                        phase: ResearchPhase::Searching,
                        message: String::new(),
                        data: None,
                    },
                    now,
                );
            }
            match overlay {
                "ntfy" => {
                    let mut panel = crate::ntfy::Panel::new(crate::ntfy::Origin::View(1));
                    panel.update(
                        ResearchPhase::Done,
                        String::new(),
                        Some(crate::ntfy::fixture()),
                    );
                    app.ntfy = Some(panel);
                }
                "weather" => app.handle(
                    WorkerEvent::Weather {
                        id: 0,
                        phase: ResearchPhase::Done,
                        message: String::new(),
                        data: Some(
                            serde_json::from_str(include_str!(concat!(
                                env!("CARGO_MANIFEST_DIR"),
                                "/../tests/fixtures/weather.json"
                            )))
                            .unwrap(),
                        ),
                    },
                    now,
                ),
                "calendar" => app.handle(
                    WorkerEvent::Calendar {
                        id: 0,
                        phase: ResearchPhase::Done,
                        message: String::new(),
                        data: Some(
                            serde_json::from_str(include_str!(concat!(
                                env!("CARGO_MANIFEST_DIR"),
                                "/../tests/fixtures/calendar.json"
                            )))
                            .unwrap(),
                        ),
                    },
                    now,
                ),
                _ => {}
            }
            let mut terminal = crate::test_screen::TestScreen::new(width, height);
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, now);
                })
                .unwrap();
            let buffer = terminal.backend().buffer();
            let content = buffer
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            let expected = if overlay == "main" {
                vec!["XUPON · FALANDO", "Mic ativo", "-12 dBFS"]
            } else if width >= 40 {
                vec!["Xupon falando", "-12 dBFS"]
            } else {
                vec!["-12 dBFS"]
            };
            for expected in expected {
                assert!(content.contains(expected), "{width}×{height}: {content}");
            }
            assert!(
                buffer
                    .content()
                    .iter()
                    .any(|cell| (cell.symbol() == "━" || cell.symbol() == "▇") && cell.fg == VOICE)
            );
            app.handle(
                WorkerEvent::VoiceLevel {
                    expression: None,
                    reply_timing: None,
                    id: 0,
                    level_db: -90.0,
                    playing: false,
                },
                now,
            );
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, now);
                })
                .unwrap();
            let buffer = terminal.backend().buffer();
            let content = buffer
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            if overlay == "main" {
                assert!(content.contains("MICROFONE · ATIVO"));
            } else if width >= 40 {
                assert!(content.contains("Mic ativo"));
            }
            assert!(content.contains("-40 dBFS"));
            assert!(
                !buffer
                    .content()
                    .iter()
                    .any(|cell| cell.fg == VOICE || cell.fg == VOICE_HISTORY)
            );
            assert!(
                buffer
                    .content()
                    .iter()
                    .any(|cell| (cell.symbol() == "━" || cell.symbol() == "▄") && cell.fg == CYAN)
            );
        }
    }
}
