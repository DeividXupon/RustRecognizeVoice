use super::*;

/// Given a terminal with an active voice session,
/// When research continues as the writer and speaker finish,
/// Then current-turn research status remains visible.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/conversation.rs#L4
#[test]
fn research_belongs_to_current_turn_and_remains_visible_after_answer_and_voice() {
    for streaming in [false, true] {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.streaming = streaming;
        app.begin_turn(1, now);
        app.handle(research_event(1, ResearchPhase::Searching), now);
        assert_eq!(app.research_phase, None);
        app.handle(
            speech_event(1, TranscriptionPhase::Done, "Vai chover?"),
            now,
        );
        app.handle(research_event(0, ResearchPhase::Searching), now);
        assert_eq!(app.research_phase, None);
        app.handle(research_event(1, ResearchPhase::Searching), now);
        assert_eq!(app.research_phase, Some(ResearchPhase::Searching));
        app.handle(research_event(1, ResearchPhase::Done), now);
        app.handle(
            answer_event(1, AnswerPhase::Done, "Há previsão de chuva."),
            now,
        );
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Done,
                message: String::new(),
            },
            now,
        );
        assert_eq!(app.research_phase, Some(ResearchPhase::Done));
        assert_eq!(app.research_sources[0].url, "https://example.org/");
        assert_eq!(app.transcript, "Vai chover?");
        assert_eq!(app.answer_text, "Há previsão de chuva.");
        app.handle(research_event(1, ResearchPhase::Searching), now);
        assert_eq!(app.research_phase, Some(ResearchPhase::Done));
        app.begin_turn(2, now);
        app.handle(research_event(1, ResearchPhase::Done), now);
        assert_eq!(app.research_phase, None);
        assert!(app.research_query.is_empty());
        assert!(app.research_sources.is_empty());
        app.handle(speech_event(2, TranscriptionPhase::Done, "E amanhã?"), now);
        app.handle(research_event(2, ResearchPhase::Error), now);
        assert_eq!(app.research_phase, Some(ResearchPhase::Error));
        assert_eq!(app.research_message, "Sem conexão");
        assert_eq!(app.answer_phase, AnswerPhase::Generating);
        assert!(!app.error);
    }
}

/// Given a terminal with an active voice session,
/// When repeated research events arrive during a long search,
/// Then valid work can continue but duplicates cannot extend the watchdog.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/conversation.rs#L54
#[test]
fn research_watchdog_allows_search_but_does_not_renew_for_repeated_events() {
    crate::i18n::use_portuguese_for_test();
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.begin_turn(1, now);
    app.handle(
        speech_event(1, TranscriptionPhase::Done, "Pesquisa o clima"),
        now,
    );
    app.handle(
        research_event(1, ResearchPhase::Searching),
        now + Duration::from_secs(2),
    );
    for elapsed in [61, 130, 180] {
        let time = now + Duration::from_secs(elapsed);
        app.handle(
            WorkerEvent::Frame {
                level_db: -30.0,
                score: None,
                sequence: elapsed,
            },
            time,
        );
        app.handle(research_event(1, ResearchPhase::Searching), time);
        app.tick(time);
        assert_eq!(app.answer_phase, AnswerPhase::Generating);
    }
    let timeout = now + Duration::from_secs(182);
    app.tick(timeout);
    assert_eq!(app.answer_phase, AnswerPhase::Error);
    assert_eq!(app.research_phase, Some(ResearchPhase::Error));
    assert_eq!(app.research_message, "Pesquisa interrompida.");
    assert!(!app.error);
}

/// Given a terminal with an active voice session,
/// When the context resets and older updates arrive,
/// Then one temporary reset notice appears and old or duplicate events are rejected.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/conversation.rs#L90
#[test]
fn explicit_context_reset_has_temporary_notice_and_rejects_old_or_duplicate_events() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    let context = |id: &str| WorkerEvent::Context {
        session_id: id.into(),
        remaining_seconds: 3600,
        turns: 1,
        active: true,
        message: String::new(),
    };
    let reset = |id: &str| WorkerEvent::ContextReset {
        session_id: id.into(),
    };
    app.handle(context("restaurada"), now);
    assert!(app.context_reset_at.is_none());
    app.handle(context("nova"), now);
    app.handle(reset("antiga"), now);
    assert!(app.context_reset_at.is_none());
    app.handle(reset("nova"), now);
    assert_eq!(app.context_reset_at, Some(now));
    app.handle(context("nova"), now + Duration::from_secs(3));
    app.handle(reset("nova"), now + Duration::from_secs(7));
    app.tick(now + Duration::from_secs(7));
    assert_eq!(app.context_reset_at, Some(now));
    app.tick(now + Duration::from_secs(8));
    assert!(app.context_reset_at.is_none());
    assert_eq!(app.context_session_id, "nova");
    assert_eq!(app.context_remaining_seconds, 3600);
    app.handle(reset("nova"), now + Duration::from_secs(9));
    assert!(app.context_reset_at.is_none());
    app.handle(context("outra"), now + Duration::from_secs(10));
    app.handle(reset("outra"), now + Duration::from_secs(10));
    assert!(app.context_reset_at.is_some());
}

/// Given a terminal with an active voice session,
/// When capture restarts or the microphone recovers,
/// Then the displayed context survives until worker expiry.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/conversation.rs#L126
#[test]
fn context_survives_new_capture_and_microphone_recovery_until_backend_expires_it() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.streaming = true;
    app.handle(
        WorkerEvent::Context {
            session_id: "conversa-persistida".into(),
            remaining_seconds: 1800,
            turns: 7,
            active: true,
            message: String::new(),
        },
        now,
    );
    app.handle(
        WorkerEvent::TurnStarted {
            id: 1,
            trigger: "wake".into(),
        },
        now,
    );
    app.handle(
        WorkerEvent::Conversation {
            id: 1,
            remaining_seconds: 0,
        },
        now,
    );
    app.handle(
        WorkerEvent::TurnStarted {
            id: 0,
            trigger: "followup".into(),
        },
        now,
    );
    app.handle(
        WorkerEvent::MicrophoneState {
            recovering: true,
            device: "test".into(),
            message: "Reconectando".into(),
        },
        now,
    );
    assert_eq!(app.context_session_id, "conversa-persistida");
    assert_eq!(app.context_remaining_seconds, 1800);
    assert_eq!(app.context_turns, 7);
    assert!(app.context_active);
    assert_eq!(app.detections, 1);
    app.handle(
        WorkerEvent::Context {
            session_id: String::new(),
            remaining_seconds: 0,
            turns: 0,
            active: false,
            message: "A conversa segue apenas em RAM.".into(),
        },
        now,
    );
    assert!(!app.context_active);
    assert!(app.context_was_active);
    assert!(app.context_session_id.is_empty());
    assert!(app.context_message.contains("RAM"));
    assert!(!app.error);
    assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
}

/// Given a terminal with an active voice session,
/// When a new turn begins before old identity results arrive,
/// Then identity resets and previous-turn results are ignored.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/conversation.rs#L193
#[test]
fn speaker_identity_resets_each_turn_and_ignores_results_from_old_turns() {
    for streaming in [false, true] {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.streaming = streaming;
        let start = |app: &mut App, id| {
            if streaming {
                app.handle(
                    WorkerEvent::TurnStarted {
                        id,
                        trigger: "wake".into(),
                    },
                    now,
                );
            } else {
                app.test_turn(now);
            }
        };
        let identity = |id, phase, speaker_id: &str, message: &str| WorkerEvent::Speaker {
            id,
            phase,
            speaker_id: speaker_id.into(),
            message: message.into(),
        };
        start(&mut app, 1);
        app.handle(identity(1, SpeakerPhase::Known, "alex", ""), now);
        assert_eq!(app.speaker_phase, SpeakerPhase::Known);
        assert_eq!(app.speaker_id, "alex");
        start(&mut app, 2);
        assert_eq!(app.speaker_phase, SpeakerPhase::Idle);
        assert!(app.speaker_id.is_empty());
        app.handle(identity(1, SpeakerPhase::Known, "alex", ""), now);
        assert_eq!(app.speaker_phase, SpeakerPhase::Idle);
        app.handle(identity(2, SpeakerPhase::Identifying, "", ""), now);
        app.handle(identity(2, SpeakerPhase::Unknown, "speaker_0", ""), now);
        assert_eq!(app.speaker_phase, SpeakerPhase::Unknown);
        assert_eq!(app.speaker_id, "speaker_0");
        app.listening = true;
        app.handle(
            identity(2, SpeakerPhase::Error, "", "Serviço sem conexão"),
            now,
        );
        assert_eq!(app.speaker_phase, SpeakerPhase::Error);
        assert!(app.speaker_id.is_empty());
        assert_eq!(app.speaker_message, "Serviço sem conexão");
        assert!(!app.error);
        assert!(app.listening);
        assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
        app.handle(identity(2, SpeakerPhase::Identifying, "", ""), now);
        app.handle(
            WorkerEvent::MicrophoneState {
                recovering: true,
                message: "Reconectando".into(),
                device: "Microfone".into(),
            },
            now,
        );
        assert_eq!(app.speaker_phase, SpeakerPhase::Idle);
        assert!(app.speaker_id.is_empty());
        assert!(app.speaker_message.is_empty());
    }
}
