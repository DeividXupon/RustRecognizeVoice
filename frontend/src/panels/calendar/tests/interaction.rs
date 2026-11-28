//! State transitions after user actions or worker events.

use super::*;

/// Given the terminal calendar panel,
/// When the panel is dismissed or navigation supersedes a request,
/// Then old results cannot reopen it or replace current events.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/calendar/tests.rs#L52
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

/// Given the terminal calendar panel,
/// When the highlight pulse expires,
/// Then the selected day remains visible and the pulse cannot restart.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/calendar/tests.rs#L165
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
