use super::*;

/// Given a terminal with a newer active turn,
/// When error notices arrive for stale and current requests,
/// Then only the current notice opens a dialog and the session stays usable.
///
/// Source: docs/engineering/frontend-worker.md#terminal-and-worker
#[test]
fn error_dialog_only_opens_for_the_active_turn() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    app.test_turn(now);
    let notice = |id| WorkerEvent::Notice {
        id: Some(id),
        message: "Model quota reached".into(),
        error: true,
    };
    app.handle(notice(1), now);
    assert!(app.error_dialog.is_none());
    app.handle(notice(2), now);
    assert!(app.error_dialog.is_some());
    assert!(!app.error);
}

/// Given a dashboard scheduling listening cues,
/// When multiple requests overlap,
/// Then they coalesce and physical playback stays at least 3500 ms apart.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/feedback.rs#L4
#[test]
fn waiting_beep_coalesces_requests_and_enforces_3500_ms_at_playback() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    let event = serde_json::from_str(
        r#"{"event":"waiting_beep","id":1,"reason":"Pausa sem fala · 512ms"}"#,
    )
    .unwrap();
    app.handle(event, now);
    app.handle(waiting_beep_event(1), now);
    assert!(app.take_waiting_beep(now).is_some());
    assert!(app.take_waiting_beep(now).is_none());
    for millis in [0, 500, 1000, 1500, 3000, 3499] {
        let later = now + Duration::from_millis(millis);
        app.handle(waiting_beep_event(1), later);
        assert!(app.take_waiting_beep(later).is_none());
    }
    let later = now + Duration::from_millis(3500);
    app.handle(waiting_beep_event(1), later);
    assert!(app.take_waiting_beep(later).is_some());
}

/// Given a dashboard scheduling listening cues,
/// When capture finishes or fails before its warning plays,
/// Then the queued cue is dropped.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/feedback.rs#L27
#[test]
fn waiting_beep_is_discarded_if_capture_finishes_or_fails_before_playback() {
    for phase in [
        TranscriptionPhase::Transcribing,
        TranscriptionPhase::Done,
        TranscriptionPhase::Error,
    ] {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.test_turn(now);
        app.handle(waiting_beep_event(1), now);
        app.handle(speech_event(1, phase, ""), now);
        assert!(app.take_waiting_beep(now).is_none());
        app.handle(waiting_beep_event(1), now);
        assert!(app.take_waiting_beep(now).is_none());
    }
}

/// Given a dashboard scheduling listening cues,
/// When playback reports a cue for an old or active turn,
/// Then only the active cue shows its reason after playback.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/feedback.rs#L45
#[test]
fn chime_reason_is_shown_only_after_playback_and_ignores_old_activations() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    app.handle(waiting_beep_event(1), now);
    let reason = app.take_waiting_beep(now).unwrap();
    assert_eq!(reason, "Pausa sem fala · 512ms");
    assert!(app.last_chime_reason.is_none());
    // The final result can arrive while audio is still playing.
    app.handle(
        speech_event(1, TranscriptionPhase::Done, "Acenda a luz."),
        now,
    );
    app.handle(WorkerEvent::ChimePlayed { id: 1, reason }, now);
    assert_eq!(
        app.last_chime_reason.as_deref(),
        Some("Pausa sem fala · 512ms")
    );
    assert_eq!(app.speech_phase, TranscriptionPhase::Done);
    app.test_turn(now + Duration::from_secs(4));
    assert!(app.last_chime_reason.is_none());
    app.handle(
        WorkerEvent::ChimePlayed {
            id: 1,
            reason: "atrasado".into(),
        },
        now,
    );
    assert!(app.last_chime_reason.is_none());
}
