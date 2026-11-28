//! State transitions after user actions or worker events.

use super::*;

/// Given the personal notification panel,
/// When the panel closes or a newer profile request starts,
/// Then late results cannot reopen it or replace the current profile.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/ntfy/tests.rs#L12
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

/// Given the personal notification panel,
/// When a new turn starts or an unrelated profile arrives,
/// Then previous identity is cleared and the unrelated profile is dropped.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/ntfy/tests.rs#L50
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
