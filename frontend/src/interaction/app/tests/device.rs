use super::*;

/// Given the microphone is recovering,
/// When worker updates stop,
/// Then recovery cannot hide a hung worker indefinitely.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/device.rs#L4
#[test]
fn microphone_recovery_does_not_hide_a_hung_backend_forever() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    for seconds in [0, 5, 10] {
        app.handle(
            WorkerEvent::MicrophoneState {
                recovering: true,
                message: "Reconectando".into(),
                device: "test".into(),
            },
            now + Duration::from_secs(seconds),
        );
    }
    app.tick(now + Duration::from_secs(16));
    assert!(app.error);
    assert!(app.detail.contains("15 s"));
}

/// Given Piper preparation before the microphone starts,
/// When startup exceeds the normal detector window and preparation finishes,
/// Then the detector gets its usual startup window from that point.
///
/// Source: docs/engineering/frontend-worker.md#terminal-and-worker
#[test]
fn voice_preparation_gives_the_detector_its_own_startup_window() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.handle(
        WorkerEvent::VoicePreparing {
            message: Some("Preparing Piper".into()),
        },
        now,
    );
    let prepared = now + Duration::from_secs(90);
    app.tick(prepared);
    assert!(!app.error);
    assert_eq!(app.detail, "Preparing Piper");
    app.handle(WorkerEvent::VoicePreparing { message: None }, prepared);
    app.tick(prepared + Duration::from_secs(59));
    assert!(!app.error);
    app.tick(prepared + Duration::from_secs(61));
    assert!(app.error);
}
