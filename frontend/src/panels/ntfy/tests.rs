use super::*;
use crate::{app::App, cli::Args, worker::WorkerEvent};
use clap::Parser;
use ratatui::{Terminal, backend::TestBackend};
use std::time::Instant;

fn app() -> App {
    App::new(&Args::parse_from(["xupon"]))
}

#[test]
fn closed_panel_stays_closed_and_stale_requests_do_not_replace_current_profile() {
    let mut app = app();
    app.ntfy_action("view");
    app.handle(
        WorkerEvent::NtfyView {
            request: 1,
            phase: ResearchPhase::Done,
            message: String::new(),
            data: Some(fixture()),
        },
        Instant::now(),
    );
    assert!(app.close_ntfy());
    app.handle(
        WorkerEvent::NtfyView {
            request: 1,
            phase: ResearchPhase::Done,
            message: "atualizado".into(),
            data: Some(fixture()),
        },
        Instant::now(),
    );
    assert!(!app.ntfy.as_ref().unwrap().visible);
    app.ntfy_action("view");
    app.handle(
        WorkerEvent::NtfyView {
            request: 1,
            phase: ResearchPhase::Done,
            message: "antigo".into(),
            data: Some(fixture()),
        },
        Instant::now(),
    );
    assert_eq!(app.ntfy.as_ref().unwrap().phase, ResearchPhase::Searching);
    assert!(app.ntfy_action("test").is_none());
}

#[test]
fn unrelated_profiles_are_dropped_and_a_new_turn_clears_previous_identity() {
    let mut app = app();
    let mut report = fixture();
    report.people.push(Person {
        id: "jessica".into(),
        name: "Jessica".into(),
        topic: "xupon-jessica-654321".into(),
        status: "not_configured".into(),
        test_status: String::new(),
        scheduled: String::new(),
        can_confirm: false,
    });
    let mut panel = Panel::new(Origin::View(1));
    panel.update(ResearchPhase::Done, String::new(), Some(report));
    assert_eq!(panel.data.as_ref().unwrap().people.len(), 1);
    assert_eq!(panel.person().unwrap().id, "deivid");
    app.ntfy = Some(panel);
    app.streaming = true;
    app.handle(
        WorkerEvent::TurnStarted {
            id: 1,
            trigger: "wake".into(),
        },
        Instant::now(),
    );
    assert!(app.ntfy.is_none());
    let Some(crate::worker::WorkerCommand::NtfySettings { person_id, .. }) =
        app.ntfy_action("view")
    else {
        panic!("comando ausente")
    };
    assert!(person_id.is_empty());
}

#[test]
fn responsive_panel_keeps_topic_audio_and_exit_visible_and_qr_whole() {
    for (width, height) in [(24, 10), (36, 16), (80, 24), (120, 36)] {
        for android in [false, true] {
            let mut app = app();
            let mut panel = Panel::new(Origin::View(1));
            panel.update(ResearchPhase::Done, String::new(), Some(fixture()));
            panel.phone(android);
            app.ntfy = Some(panel);
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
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
