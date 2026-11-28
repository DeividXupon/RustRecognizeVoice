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
