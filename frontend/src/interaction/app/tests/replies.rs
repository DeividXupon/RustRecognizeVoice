use super::*;

/// Given a terminal displaying a voice response,
/// When the microphone reconnects,
/// Then the answer and voice error survive without triggering an obsolete watchdog.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/replies.rs#L4
#[test]
fn microphone_reconnect_preserves_answer_and_voice_error_without_triggering_old_watchdog() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    app.handle(
        speech_event(1, TranscriptionPhase::Done, "Quanto é 23 + 48 x 13?"),
        now,
    );
    app.handle(answer_event(1, AnswerPhase::Done, "647."), now);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Error,
            message: "Saída do Windows está muda".into(),
        },
        now,
    );
    app.handle(
        WorkerEvent::Frame {
            level_db: -20.0,
            score: None,
            sequence: 10,
        },
        now,
    );
    let state = |recovering| WorkerEvent::MicrophoneState {
        recovering,
        message: "Reconectando microfone…".into(),
        device: "PulseAudio".into(),
    };
    app.handle(state(true), now + Duration::from_secs(2));
    app.tick(now + Duration::from_secs(6));
    assert!(!app.error);
    assert!(!app.listening);
    assert!(app.microphone_recovering);
    assert_eq!(app.answer_text, "647.");
    assert_eq!(app.voice_phase, VoicePhase::Error);
    app.handle(state(false), now + Duration::from_secs(7));
    app.tick(now + Duration::from_secs(7));
    assert!(!app.error);
    assert!(!app.listening);
    app.handle(
        WorkerEvent::Frame {
            level_db: -22.0,
            score: None,
            sequence: 11,
        },
        now + Duration::from_secs(7),
    );
    assert!(app.listening);
    assert!(!app.microphone_recovering);
    assert_eq!(app.answer_text, "647.");
    app.test_turn(now + Duration::from_secs(8));
    assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
    assert_eq!(app.voice_phase, VoicePhase::Idle);
}

/// Given a terminal displaying a voice response,
/// When final, duplicated and old transcripts arrive,
/// Then only the current final text starts an answer.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/replies.rs#L62
#[test]
fn answers_only_final_text_and_ignores_duplicates_and_old_activations() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    app.handle(
        speech_event(1, TranscriptionPhase::Capturing, "Qual a capital"),
        now,
    );
    assert_eq!(app.answer_phase, AnswerPhase::Idle);
    app.handle(
        speech_event(1, TranscriptionPhase::Done, "Qual a capital da França?"),
        now,
    );
    assert_eq!(app.answer_phase, AnswerPhase::Generating);
    assert!(!app.speech_busy());
    app.handle(answer_event(1, AnswerPhase::Done, "Paris."), now);
    assert_eq!(app.answer_text, "Paris.");
    assert_eq!(app.transcript, "Qual a capital da França?");
    assert!(app.answer_scroll_pending);
    app.handle(speech_event(1, TranscriptionPhase::Done, "duplicado"), now);
    app.handle(answer_event(1, AnswerPhase::Generating, ""), now);
    assert_eq!(app.answer_phase, AnswerPhase::Done);
    assert_eq!(app.answer_text, "Paris.");
    app.test_turn(now + Duration::from_secs(3));
    app.handle(answer_event(1, AnswerPhase::Done, "atrasado"), now);
    assert_eq!(app.answer_phase, AnswerPhase::Idle);
    assert!(app.answer_text.is_empty());
    app.handle(speech_event(2, TranscriptionPhase::Done, "  "), now);
    assert_eq!(app.answer_phase, AnswerPhase::Idle);
}

/// Given a terminal displaying a voice response,
/// When the writer times out or returns an API failure,
/// Then the microphone remains usable.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/replies.rs#L94
#[test]
fn answer_timeout_and_api_failure_keep_microphone_available() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Waiting,
            message: "Hmm…".into(),
        },
        now,
    );
    let later = now + Duration::from_secs(60);
    app.handle(
        WorkerEvent::Frame {
            level_db: -20.0,
            score: None,
            sequence: 100,
        },
        later,
    );
    app.tick(later);
    assert_eq!(app.answer_phase, AnswerPhase::Error);
    assert_eq!(app.voice_phase, VoicePhase::Cancelled);
    assert!(app.listening && !app.error);
    assert_eq!(app.transcript, "Olá");
    app.handle(answer_event(1, AnswerPhase::Done, "muito atrasado"), later);
    assert_eq!(app.answer_phase, AnswerPhase::Error);
    app.test_turn(later);
    app.handle(
        speech_event(2, TranscriptionPhase::Done, "Olá novamente"),
        later,
    );
    app.handle(
        WorkerEvent::Voice {
            id: 2,
            phase: VoicePhase::Waiting,
            message: "Hmm…".into(),
        },
        later,
    );
    app.handle(
        WorkerEvent::Answer {
            id: 2,
            phase: AnswerPhase::Error,
            text: String::new(),
            message: "Sem conexão".into(),
        },
        later,
    );
    assert!(!app.error);
    assert_eq!(app.voice_phase, VoicePhase::Cancelled);
    assert_eq!(app.answer_message, "Sem conexão");
    app.test_turn(later);
    assert_eq!(app.answer_phase, AnswerPhase::Idle);
}

/// Given a terminal displaying a voice response,
/// When the terminal runs transcription-only, local, collection or demo mode,
/// Then answer generation remains disabled.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/replies.rs#L153
#[test]
fn answer_is_disabled_in_transcription_only_local_collection_and_demo_modes() {
    for flag in ["--no-answer", "--no-transcription", "--collect", "--demo"] {
        let mut app = App::new(&Args::parse_from(["xupon", flag]));
        assert!(!app.answer_enabled);
        app.speech_phase = TranscriptionPhase::Capturing;
        app.handle(
            speech_event(0, TranscriptionPhase::Done, "Olá"),
            Instant::now(),
        );
        app.handle(
            answer_event(0, AnswerPhase::Done, "Não deve aparecer"),
            Instant::now(),
        );
        assert_eq!(app.answer_phase, AnswerPhase::Idle);
        assert!(app.answer_text.is_empty());
    }
}
