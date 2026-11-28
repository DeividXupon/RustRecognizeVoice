use super::*;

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
