//! Visible terminal cells across panel sizes and states.

use super::*;

/// Given the terminal calendar panel,
/// When bulk removal refreshes the panel,
/// Then deleted personal entries disappear and holidays remain visible.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/calendar/tests.rs#L116
#[test]
fn bulk_removal_replaces_visible_events_and_keeps_holidays() {
    let now = Instant::now();
    let mut app = App::new(&Args::parse_from(["xupon"]));
    app.detections = 1;
    app.handle(event(1, ResearchPhase::Searching), now);
    app.handle(event(1, ResearchPhase::Done), now);
    let mut terminal = crate::test_screen::TestScreen::new(120, 38);
    terminal
        .draw(|f| {
            crate::ui::draw(f, &mut app, now);
        })
        .unwrap();
    assert!(text(&terminal).contains("Almoço em família"));
    app.detections = 2;
    app.handle(event(2, ResearchPhase::Searching), now);
    let mut data = report();
    data.status = "deleted_many".into();
    data.events.clear();
    app.handle(
        WorkerEvent::Calendar {
            id: 2,
            phase: ResearchPhase::Done,
            message: "5 eventos removidos".into(),
            data: Some(data),
        },
        now,
    );
    app.handle(event(1, ResearchPhase::Done), now);
    terminal
        .draw(|f| {
            crate::ui::draw(f, &mut app, now);
        })
        .unwrap();
    let screen = text(&terminal);
    assert!(!screen.contains("Almoço em família"));
    assert!(screen.contains("5 eventos removidos"));
    assert!(screen.contains("Natal"));
    assert!(
        app.calendar
            .as_ref()
            .unwrap()
            .data
            .as_ref()
            .unwrap()
            .events
            .is_empty()
    );
}

/// Given the terminal calendar panel,
/// When a holiday and an event share a date,
/// Then both are visible across supported layouts.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/calendar/tests.rs#L181
#[test]
fn holiday_and_event_are_both_visible_in_responsive_calendar() {
    let now = Instant::now();
    for (width, height) in [
        (120, 38),
        (96, 28),
        (80, 24),
        (48, 22),
        (36, 16),
        (20, 8),
        (1, 1),
    ] {
        let panel = CalendarPanel {
            origin: Origin::Voice(1),
            visible: true,
            phase: ResearchPhase::Done,
            message: "Evento salvo".into(),
            data: Some(report()),
            focused_at: now,
            scroll: 0,
        };
        let mut terminal = crate::test_screen::TestScreen::new(width, height);
        terminal
            .draw(|f| draw(f, &panel, now, &App::new(&Args::parse_from(["xupon"]))))
            .unwrap();
        let screen = text(&terminal);
        if width >= 36 {
            assert!(
                screen.contains(crate::tr!("December", "Dezembro")),
                "{width}x{height}: {screen}"
            );
            assert!(screen.contains("2026"));
            assert!(screen.contains("Natal"), "{width}x{height}: {screen}");
            assert!(
                screen.contains("Almoço em família"),
                "{width}x{height}: {screen}"
            );
            assert!(screen.contains(crate::tr!("Esc close", "Esc fechar")));
        }
        if let Ok(path) = std::env::var("XUPON_CALENDAR_PREVIEW") {
            let cells:Vec<_>=terminal.backend().buffer().content.iter().map(|c|
                serde_json::json!({"text":c.symbol(),"fg":format!("{:?}",c.fg),"bg":format!("{:?}",c.bg)})).collect();
            std::fs::write(
                format!("{path}-{width}x{height}.json"),
                serde_json::to_string(
                    &serde_json::json!({"width":width,"height":height,"cells":cells}),
                )
                .unwrap(),
            )
            .unwrap();
        }
    }
}

/// Given the terminal calendar panel,
/// When notes exceed the panel or holiday data is unavailable,
/// Then scrolling reaches the notes and the unavailable status is explicit.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/calendar/tests.rs#L234
#[test]
fn details_scroll_reaches_long_notes_and_unknown_holidays_remain_explicit() {
    let now = Instant::now();
    let mut data = report();
    data.events[2].description = "Uma anotação longa. ".repeat(100) + "Fim da anotação.";
    data.warning = "Feriados indisponíveis agora.".into();
    let mut panel = CalendarPanel {
        origin: Origin::Voice(1),
        visible: true,
        phase: ResearchPhase::Done,
        message: String::new(),
        data: Some(data),
        focused_at: now,
        scroll: 0,
    };
    let mut terminal = crate::test_screen::TestScreen::new(80, 24);
    terminal
        .draw(|f| draw(f, &panel, now, &App::new(&Args::parse_from(["xupon"]))))
        .unwrap();
    assert!(text(&terminal).contains("Feriados indisponíveis"));
    panel.scroll = u16::MAX;
    terminal
        .draw(|f| draw(f, &panel, now, &App::new(&Args::parse_from(["xupon"]))))
        .unwrap();
    assert!(text(&terminal).contains("Fim da anotação."));
}
