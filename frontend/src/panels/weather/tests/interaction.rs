//! State transitions after user actions or worker events.

use super::*;

/// Given the terminal forecast panel,
/// When the user dismisses a pending fetch and later makes another request,
/// Then the old result stays closed and the new request can reopen it.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/weather/tests.rs#L25
#[test]
fn dismiss_during_fetch_stays_closed_on_result_and_new_request_reopens() {
    let mut app = App::new(&Args::parse_from(["xupon"]));
    app.detections = 7;
    let now = Instant::now();
    app.handle(message(7, ResearchPhase::Searching), now);
    assert!(app.weather.as_ref().unwrap().visible);
    assert!(app.close_weather());
    app.handle(message(7, ResearchPhase::Done), now);
    assert!(!app.weather.as_ref().unwrap().visible);
    assert!(app.weather.as_ref().unwrap().data.is_some());
    assert!(!app.close_weather());
    assert!(!app.stopped);
    app.detections = 8;
    app.handle(message(8, ResearchPhase::Searching), now);
    app.handle(message(7, ResearchPhase::Done), now);
    let panel = app.weather.as_ref().unwrap();
    assert!(panel.visible);
    assert_eq!(panel.request_id, 8);
    assert!(panel.data.is_none());
}
