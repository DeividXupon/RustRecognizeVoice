use super::*;

/// Given a dashboard receiving live capture events,
/// When a streamed reply and follow-up arrive,
/// Then partial answers can play and the worker owns activation and follow-up IDs.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/capture.rs#L4
#[test]
fn streaming_plays_partial_answer_and_backend_owns_wake_and_followup_ids() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.handle(
        WorkerEvent::PipelineReady {
            streaming: true,
            barge_in: true,
            output_device: "Padrão do Windows".into(),
        },
        now,
    );
    assert_eq!(app.detections, 0);
    app.handle(
        WorkerEvent::TurnStarted {
            id: 1,
            trigger: "wake".into(),
        },
        now,
    );
    app.handle(speech_event(1, TranscriptionPhase::Done, "Explique"), now);
    app.handle(
        answer_event(1, AnswerPhase::Generating, "A primeira parte."),
        now,
    );
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Playing,
            message: String::new(),
        },
        now,
    );
    assert_eq!(app.answer_phase, AnswerPhase::Generating);
    assert_eq!(app.voice_phase, VoicePhase::Playing);
    assert!(app.answer_scroll_pending);
    for sequence in 1..=10 {
        app.handle(
            WorkerEvent::Frame {
                level_db: -20.0,
                score: Some(0.9999),
                sequence,
            },
            now,
        );
    }
    assert_eq!(app.detections, 1);
    app.handle(
        WorkerEvent::TurnStarted {
            id: 2,
            trigger: "wake".into(),
        },
        now,
    );
    app.handle(answer_event(1, AnswerPhase::Done, "resposta antiga"), now);
    assert!(app.answer_text.is_empty());
    app.handle(
        WorkerEvent::Conversation {
            id: 2,
            remaining_seconds: 10,
        },
        now,
    );
    assert_eq!(app.conversation_remaining, 10);
    app.handle(
        WorkerEvent::TurnStarted {
            id: 3,
            trigger: "followup".into(),
        },
        now,
    );
    assert_eq!(app.detections, 3);
    assert_eq!(app.conversation_remaining, 0);
    app.handle(
        WorkerEvent::Conversation {
            id: 2,
            remaining_seconds: 9,
        },
        now,
    );
    assert_eq!(app.conversation_remaining, 0);
}

/// Given a dashboard receiving live capture events,
/// When warnings arrive for old and new activations,
/// Then obsolete cues are ignored and cooldown spans activations.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/capture.rs#L87
#[test]
fn waiting_beep_ignores_stale_ids_and_keeps_cooldown_across_activations() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    app.handle(waiting_beep_event(99), now);
    assert!(app.take_waiting_beep(now).is_none());
    app.handle(waiting_beep_event(1), now);
    assert!(app.take_waiting_beep(now).is_some());
    app.handle(waiting_beep_event(1), now);
    app.test_turn(now + Duration::from_millis(800));
    assert!(
        app.take_waiting_beep(now + Duration::from_millis(800))
            .is_none()
    );

    let early = now + Duration::from_millis(3499);
    app.handle(waiting_beep_event(2), early);
    assert!(app.take_waiting_beep(early).is_none());
    let ready = now + Duration::from_millis(3500);
    app.handle(waiting_beep_event(1), ready);
    assert!(app.take_waiting_beep(ready).is_none());
    app.handle(waiting_beep_event(2), ready);
    assert!(app.take_waiting_beep(ready).is_some());
}

/// Given a dashboard receiving live capture events,
/// When the worker confirms a wake frame,
/// Then one capture starts at that frame and its result is displayed.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/capture.rs#L113
#[test]
fn wake_starts_one_capture_at_the_confirmed_frame_and_displays_its_result() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    for sequence in 1..=3 {
        app.handle(
            WorkerEvent::Frame {
                level_db: -20.0,
                score: Some(0.9999),
                sequence,
            },
            now,
        );
    }
    app.test_turn(now);
    assert!(app.speech_busy());
    for sequence in 4..=12 {
        app.handle(
            WorkerEvent::Frame {
                level_db: -20.0,
                score: Some(0.9999),
                sequence,
            },
            now + Duration::from_secs(3),
        );
    }
    assert_eq!(app.detections, 1);
    app.handle(
        speech_event(1, TranscriptionPhase::Capturing, "Acenda a"),
        now,
    );
    assert_eq!(app.transcript, "Acenda a");
    app.handle(
        speech_event(1, TranscriptionPhase::Transcribing, "Acenda a luz"),
        now,
    );
    assert!(app.speech_busy());
    app.handle(
        speech_event(999, TranscriptionPhase::Done, "resposta antiga"),
        now,
    );
    assert_eq!(app.transcript, "Acenda a luz");
    app.handle(
        speech_event(1, TranscriptionPhase::Done, "Acenda a luz."),
        now,
    );
    assert!(!app.speech_busy());
    assert_eq!(app.transcript, "Acenda a luz.");
    app.handle(speech_event(1, TranscriptionPhase::Capturing, ""), now);
    assert_eq!(app.speech_phase, TranscriptionPhase::Done);
}

/// Given a dashboard receiving live capture events,
/// When a cloud error occurs or detection runs offline,
/// Then another activation remains possible and offline audio is never uploaded.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/capture.rs#L165
#[test]
fn cloud_error_allows_a_new_activation_and_offline_mode_never_uploads() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    for sequence in 1..=3 {
        app.handle(
            WorkerEvent::Frame {
                level_db: -20.0,
                score: Some(0.9999),
                sequence,
            },
            now,
        );
    }
    app.test_turn(now);
    app.handle(speech_event(1, TranscriptionPhase::Error, ""), now);
    assert!(!app.error);
    assert!(!app.speech_busy());
    app.handle(
        WorkerEvent::Frame {
            level_db: -60.0,
            score: Some(0.0),
            sequence: 4,
        },
        now,
    );
    for sequence in 5..=7 {
        app.handle(
            WorkerEvent::Frame {
                level_db: -20.0,
                score: Some(0.9999),
                sequence,
            },
            now + Duration::from_secs(3),
        );
    }
    app.test_turn(now);
    let mut offline = App::new(&Args::parse_from(["xupon", "--no-transcription"]));
    offline.speech_ready = true;
    offline.test_turn(now);
    assert_eq!(offline.detections, 1);
}

/// Given a dashboard receiving live capture events,
/// When the classifier is missing or frame updates stop,
/// Then no model-free wake occurs and stale input leaves the listening state.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/capture.rs#L208
#[test]
fn no_model_cannot_activate_and_stale_audio_stops_listening() {
    let mut app = App::new(&Args::parse_from(["xupon"]));
    let now = Instant::now();
    app.handle(
        WorkerEvent::Ready {
            device: "test".into(),
            model_loaded: false,
            model_issue: Some("Modelo ausente".into()),
        },
        now,
    );
    for _ in 0..3 {
        app.handle(
            WorkerEvent::Frame {
                sequence: 0,
                level_db: -20.0,
                score: Some(0.9999),
            },
            now,
        );
    }
    assert!(app.listening);
    assert_eq!(app.detections, 0);
    app.tick(now + Duration::from_secs(6));
    assert!(app.error);
    assert!(!app.listening);
    app.handle(
        WorkerEvent::Frame {
            sequence: 0,
            level_db: -20.0,
            score: Some(0.9999),
        },
        now,
    );
    assert!(!app.listening);
}

/// Given a dashboard receiving live capture events,
/// When frame telemetry precedes the worker's turn decision,
/// Then only an authoritative turn can activate and pending confirmation expires.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/capture.rs#L246
#[test]
fn frame_telemetry_waits_for_authoritative_turn_and_confirmation_expires() {
    let mut app = App::new(&Args::parse_from(["xupon"]));
    let now = Instant::now();
    app.handle(
        WorkerEvent::Ready {
            device: "test".into(),
            model_loaded: true,
            model_issue: None,
        },
        now,
    );
    assert!(!app.listening);
    for _ in 0..3 {
        app.handle(
            WorkerEvent::Frame {
                sequence: 0,
                level_db: -20.0,
                score: Some(0.9999),
            },
            now,
        );
    }
    assert_eq!(app.detections, 0);
    app.test_turn(now);
    assert_eq!(app.detections, 1);
    assert!(app.confirming(now));
    assert!(!app.confirming(now + Duration::from_secs(2)));
}

/// Given a dashboard receiving live capture events,
/// When the threshold changes or scores go missing,
/// Then pending confirmation restarts.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/capture.rs#L276
#[test]
fn live_threshold_adjustment_and_missing_scores_restart_confirmation() {
    let mut app = App::new(&Args::parse_from([
        "xupon",
        "--threshold",
        "0.8",
        "--confirm-frames",
        "3",
    ]));
    let now = Instant::now();
    app.handle(
        WorkerEvent::Ready {
            device: "test".into(),
            model_loaded: true,
            model_issue: None,
        },
        now,
    );
    for score in [0.79, 0.79, 0.79] {
        app.handle(
            WorkerEvent::Frame {
                sequence: 0,
                level_db: -20.0,
                score: Some(score),
            },
            now,
        );
    }
    assert_eq!(app.detections, 0);
    assert!(matches!(
        app.adjust_threshold(false),
        Some(WorkerCommand::AdjustThreshold { increase: false })
    ));
    assert_eq!(app.threshold(), 0.8);
    app.handle(
        WorkerEvent::WakeSettings {
            threshold: 0.79,
            confirm_frames: 3,
            progress: 0,
        },
        now,
    );
    assert_eq!(app.threshold(), 0.79);
    for score in [Some(0.79), Some(0.79), None, Some(0.79), Some(0.79)] {
        app.handle(
            WorkerEvent::Frame {
                sequence: 0,
                level_db: -20.0,
                score,
            },
            now,
        );
    }
    assert_eq!(app.detections, 0);
    app.handle(
        WorkerEvent::Frame {
            sequence: 0,
            level_db: -20.0,
            score: Some(0.79),
        },
        now,
    );
    assert_eq!(app.detections, 0);
    app.test_turn(now);
    assert_eq!(app.detections, 1);
    app.fail("Microfone desconectado".into());
    app.adjust_threshold(true);
    assert_eq!(app.detail, "Microfone desconectado");
    assert_eq!(app.threshold(), 0.79);
}
