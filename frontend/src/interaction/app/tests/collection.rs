use super::*;

/// Given the sample collection dashboard,
/// When playback is requested while a save is pending,
/// Then the saved sample plays once after confirmation.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/collection.rs#L4
#[test]
fn playback_waits_for_saved_sample_and_does_not_toggle_twice() {
    let mut app = App::new(&Args::parse_from(["xupon", "--collect"]));
    let now = Instant::now();
    let c = app.collection.as_mut().unwrap();
    c.ready = true;
    c.recording_since = Some(now);
    assert!(matches!(
        app.collection_command(Action::ToggleRecording),
        Some(WorkerCommand::Stop)
    ));
    for _ in 0..2 {
        assert!(app.collection_command(Action::PlayLast).is_none());
    }
    app.handle(
        WorkerEvent::Notice {
            message: "Amostra salva".into(),
            error: false,
        },
        now,
    );
    app.handle(
        WorkerEvent::CaptureState {
            recording: false,
            device: "test".into(),
        },
        now,
    );
    assert!(app.collection.as_mut().unwrap().saved_playback().is_none());
    app.handle(
        WorkerEvent::CollectionState {
            samples: vec![crate::collection::Sample {
                name: "nova.wav".into(),
                duration: 1.0,
            }],
            undo: Some("nova.wav".into()),
            directory: "test".into(),
        },
        now,
    );
    assert!(
        matches!(app.collection.as_mut().unwrap().saved_playback(), Some(WorkerCommand::Play { name }) if name == "nova.wav")
    );
    assert!(app.collection.as_mut().unwrap().saved_playback().is_none());
}

/// Given the sample collection dashboard,
/// When saving fails or playback is blocked,
/// Then the prior sample stays silent and the reason is visible.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/collection.rs#L50
#[test]
fn failed_save_does_not_play_previous_sample_and_blocked_playback_explains_why() {
    crate::i18n::use_portuguese_for_test();
    let mut app = App::new(&Args::parse_from(["xupon", "--collect"]));
    let now = Instant::now();
    app.handle(
        WorkerEvent::CollectionState {
            samples: vec![],
            undo: None,
            directory: "test".into(),
        },
        now,
    );
    assert!(app.collection_command(Action::PlayLast).is_none());
    assert!(app.detail.contains("Nenhuma gravação"));
    let c = app.collection.as_mut().unwrap();
    c.samples.push(crate::collection::Sample {
        name: "antiga.wav".into(),
        duration: 1.0,
    });
    c.recording_since = Some(now);
    assert!(app.collection_command(Action::PlayLast).is_none());
    assert!(app.detail.contains("parar e salvar"));
    app.collection_command(Action::ToggleRecording);
    app.collection_command(Action::PlayLast);
    app.handle(
        WorkerEvent::CaptureState {
            recording: false,
            device: "test".into(),
        },
        now,
    );
    app.handle(
        WorkerEvent::CollectionState {
            samples: vec![crate::collection::Sample {
                name: "antiga.wav".into(),
                duration: 1.0,
            }],
            undo: None,
            directory: "test".into(),
        },
        now,
    );
    assert!(app.collection.as_mut().unwrap().saved_playback().is_none());
    app.handle(
        WorkerEvent::Notice {
            message: "Gravação muito curta".into(),
            error: true,
        },
        now,
    );
    assert!(app.collection.as_mut().unwrap().saved_playback().is_none());
}
