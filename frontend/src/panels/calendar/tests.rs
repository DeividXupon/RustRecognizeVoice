use super::month::selection_color;
use super::*;
use crate::{
    app::App,
    cli::Args,
    worker::{WorkerCommand, WorkerEvent},
};
use clap::Parser;
use ratatui::{Terminal, backend::TestBackend, crossterm::event::KeyCode};
use std::time::Duration;
fn report() -> CalendarReport {
    serde_json::from_str(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/calendar.json"
    )))
    .unwrap()
}
fn event(id: u64, phase: ResearchPhase) -> WorkerEvent {
    WorkerEvent::Calendar {
        id,
        phase,
        message: "Evento salvo".into(),
        data: (phase == ResearchPhase::Done).then(report),
    }
}
fn text(terminal: &Terminal<TestBackend>) -> String {
    let buf = terminal.backend().buffer();
    buf.content
        .chunks(buf.area.width as usize)
        .map(|r| r.iter().map(|c| c.symbol()).collect::<String>())
        .collect::<Vec<_>>()
        .join("\n")
}
#[test]
fn calendar_dates_handle_leap_year_and_month_boundaries() {
    assert!(Date::parse("2026-02-29").is_none());
    assert!(Date::parse("1900-02-29").is_none());
    let leap = Date::parse("2000-02-29").unwrap();
    assert_eq!(leap.shift_day(1).unwrap().iso(), "2000-03-01");
    assert_eq!(leap.shift_month(12).unwrap().iso(), "2001-02-28");
    let end = Date::parse("2026-12-31").unwrap();
    assert_eq!(end.shift_day(1).unwrap().iso(), "2027-01-01");
    assert_eq!(
        Date::parse("2027-01-01").unwrap().shift_day(-1).unwrap(),
        end
    );
    assert_eq!(Date::parse("2026-12-25").unwrap().weekday(), 5);
    assert!(Date::parse("1900-01-01").unwrap().shift_day(-1).is_none());
    assert!(Date::parse("2199-12-31").unwrap().shift_day(1).is_none());
}
#[test]
fn dismiss_and_navigation_ignore_old_results_and_preserve_events() {
    let mut app = App::new(&Args::parse_from(["xupon"]));
    app.detections = 3;
    let now = Instant::now();
    app.handle(event(3, ResearchPhase::Searching), now);
    assert!(app.close_calendar());
    app.handle(event(3, ResearchPhase::Done), now);
    assert!(!app.calendar.as_ref().unwrap().visible);
    assert_eq!(
        app.calendar
            .as_ref()
            .unwrap()
            .data
            .as_ref()
            .unwrap()
            .events
            .len(),
        5
    );
    let cmd = app.open_calendar("2026-12-25".into(), now);
    let WorkerCommand::CalendarView { request, .. } = cmd else {
        panic!()
    };
    app.handle(
        WorkerEvent::CalendarView {
            request,
            phase: ResearchPhase::Done,
            message: String::new(),
            data: Some(report()),
        },
        now,
    );
    app.calendar_key(KeyCode::Right, now);
    assert_eq!(
        app.calendar
            .as_ref()
            .unwrap()
            .data
            .as_ref()
            .unwrap()
            .selected_date,
        "2026-12-26"
    );
    let cmd = app.calendar_key(KeyCode::Char(']'), now).unwrap();
    let WorkerCommand::CalendarView { request: new, date } = cmd else {
        panic!()
    };
    assert_eq!(date, "2027-01-26");
    app.handle(
        WorkerEvent::CalendarView {
            request,
            phase: ResearchPhase::Done,
            message: String::new(),
            data: Some(report()),
        },
        now,
    );
    app.handle(event(3, ResearchPhase::Done), now);
    assert!(app.calendar.as_ref().unwrap().data.is_none());
    assert!(app.calendar.as_ref().unwrap().origin == Origin::View(new));
    assert!(!app.stopped);
}

#[test]
fn bulk_removal_replaces_visible_events_and_keeps_holidays() {
    let now = Instant::now();
    let mut app = App::new(&Args::parse_from(["xupon"]));
    app.detections = 1;
    app.handle(event(1, ResearchPhase::Searching), now);
    app.handle(event(1, ResearchPhase::Done), now);
    let mut terminal = Terminal::new(TestBackend::new(120, 38)).unwrap();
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
#[test]
fn pulse_finishes_without_hiding_day_or_restarting() {
    let now = Instant::now();
    assert_eq!(
        selection_color(now, now),
        selection_color(now, now + Duration::from_secs(4))
    );
    assert_ne!(
        selection_color(now, now),
        selection_color(now, now + Duration::from_millis(800))
    );
    assert_eq!(
        selection_color(now, now + Duration::from_secs(4)),
        selection_color(now, now + Duration::from_secs(40))
    );
}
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
        let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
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
    let mut terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();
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
