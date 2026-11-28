use super::*;

/// Given a dashboard tracking worker playback,
/// When an error notice starts or a stale notice arrives,
/// Then the failure stays visible and only the current notice can play.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L4
#[test]
fn error_notice_keeps_failure_and_accepts_only_current_notice_audio() {
    let now = Instant::now();
    let mut app = ready_speech_app();
    app.test_turn(now);
    app.handle(
        speech_event(1, TranscriptionPhase::Done, "Remova o evento"),
        now,
    );
    app.handle(answer_event(1, AnswerPhase::Error, ""), now);
    let notice = |id, playing| WorkerEvent::ErrorNotice { id, playing };
    app.handle(notice(0, true), now);
    assert!(!app.error_notice_started);
    app.handle(notice(1, true), now);
    assert_eq!(app.voice_phase, VoicePhase::Waiting);
    assert_eq!(app.answer_phase, AnswerPhase::Error);
    app.handle(voice_level_event(1, -20.0, true), now);
    assert!(app.voice_audio_active());
    app.handle(notice(1, false), now);
    assert!(!app.voice_audio_active());
    app.handle(notice(1, true), now);
    app.handle(voice_level_event(1, -20.0, true), now);
    assert!(!app.voice_audio_active());
    app.begin_turn(2, now);
    assert!(!app.error_notice_started);
    app.handle(notice(1, true), now);
    assert!(!app.error_notice_started);
}

/// Given a dashboard tracking worker playback,
/// When presets or spoken answers drive the output meter,
/// Then microphone history stays separate.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L33
#[test]
fn output_levels_keep_microphone_history_separate_for_presets_and_answers() {
    let now = Instant::now();
    let mut app = ready_speech_app();
    app.test_turn(now);
    app.streaming = true;
    app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
    for phase in [VoicePhase::Waiting, VoicePhase::Playing] {
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase,
                message: String::new(),
            },
            now,
        );
        for sequence in 0..120 {
            app.handle(voice_level_event(1, -12.0, true), now);
            app.handle(
                WorkerEvent::Frame {
                    level_db: -38.0,
                    score: None,
                    sequence,
                },
                now,
            );
        }
        assert!(app.voice_audio_active());
        assert!(app.listening);
        assert_eq!(app.voice_level_db, -12.0);
        assert_eq!(app.level_db, -38.0);
        assert_eq!(app.voice_level_history.len(), AUDIO_HISTORY_SIZE);
        assert!(app.voice_level_history.iter().all(|level| *level == -12.0));
        assert!(app.level_history.iter().all(|level| *level == -38.0));
        app.handle(voice_level_event(1, f32::NAN, true), now);
        assert_eq!(app.voice_level_db, -12.0);
        app.handle(voice_level_event(1, -90.0, false), now);
        assert!(!app.voice_audio_active());
        assert!(app.voice_level_history.is_empty());
        assert_eq!(app.level_db, -38.0);
    }
}

/// Given a dashboard tracking worker playback,
/// When a farewell follows the reply,
/// Then it does not replace the text or reopen the listening window.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L76
#[test]
fn farewell_plays_after_reply_without_reopening_followup_or_replacing_text() {
    let now = Instant::now();
    let mut app = ready_speech_app();
    app.test_turn(now);
    app.streaming = true;
    app.handle(speech_event(1, TranscriptionPhase::Done, "Pergunta"), now);
    app.handle(answer_event(1, AnswerPhase::Done, "Resposta"), now);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Done,
            message: String::new(),
        },
        now,
    );
    let farewell = |id| WorkerEvent::FarewellStarted {
        id,
        message: "Por ora… é tudo.".into(),
    };
    app.conversation_remaining = 5;
    app.handle(farewell(1), now);
    assert_eq!(app.voice_phase, VoicePhase::Done);
    app.conversation_remaining = 0;
    app.handle(farewell(99), now);
    assert_eq!(app.voice_phase, VoicePhase::Done);
    app.handle(farewell(1), now);
    assert_eq!(app.voice_phase, VoicePhase::Playing);
    app.handle(voice_level_event(1, -12.0, true), now);
    assert!(app.voice_audio_active());
    assert_eq!(app.answer_text, "Resposta");
    assert_eq!(app.conversation_remaining, 0);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Cancelled,
            message: String::new(),
        },
        now,
    );
    app.handle(farewell(1), now);
    assert_eq!(app.voice_phase, VoicePhase::Cancelled);
    assert!(!app.voice_audio_active());
}

/// Given a dashboard tracking worker playback,
/// When attention audio plays during capture,
/// Then the meter can move without finishing capture or requiring an answer.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L121
#[test]
fn attention_meter_does_not_finish_capture_or_require_an_answer() {
    let now = Instant::now();
    let mut app = ready_speech_app();
    app.test_turn(now);
    app.streaming = true;
    app.handle(voice_level_event(1, -15.0, true), now);
    assert!(app.voice_audio_active());
    assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
    app.handle(voice_level_event(1, -90.0, false), now);
    assert!(!app.voice_audio_active());
    assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
}

/// Given a dashboard tracking worker playback,
/// When a cancelled or old turn reports levels,
/// Then the meter cannot restart from its late events.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L135
#[test]
fn output_meter_ignores_old_turns_and_cannot_restart_after_cancellation() {
    let now = Instant::now();
    let mut app = ready_speech_app();
    app.test_turn(now);
    app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
    let waiting = |id| WorkerEvent::Voice {
        id,
        phase: VoicePhase::Waiting,
        message: String::new(),
    };
    app.handle(waiting(1), now);
    app.handle(voice_level_event(1, -20.0, true), now);
    app.tick(now + Duration::from_millis(500));
    assert!(!app.voice_audio_active());
    app.handle(voice_level_event(1, -20.0, true), now);
    app.begin_turn(2, now);
    assert!(!app.voice_audio_active());
    app.handle(
        speech_event(2, TranscriptionPhase::Done, "Outra pergunta"),
        now,
    );
    app.handle(waiting(2), now);
    app.handle(voice_level_event(1, -5.0, true), now);
    assert!(!app.voice_audio_active());
    app.handle(voice_level_event(2, -20.0, true), now);
    app.handle(voice_level_event(1, -90.0, false), now);
    assert!(app.voice_audio_active());
    app.handle(
        WorkerEvent::Voice {
            id: 2,
            phase: VoicePhase::Cancelled,
            message: String::new(),
        },
        now,
    );
    assert!(!app.voice_audio_active());
    app.handle(voice_level_event(2, -5.0, true), now);
    assert!(!app.voice_audio_active());
}

/// Given a dashboard tracking worker playback,
/// When an error, recovery or stop interrupts output,
/// Then the output meter clears.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L176
#[test]
fn interrupted_output_clears_meter_on_error_recovery_and_stop() {
    let now = Instant::now();
    for event in [
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Error,
            message: "Saída indisponível".into(),
        },
        answer_event(1, AnswerPhase::Error, ""),
        WorkerEvent::MicrophoneState {
            recovering: true,
            message: "Reconectando".into(),
            device: "test".into(),
        },
        WorkerEvent::Stopped,
        WorkerEvent::Error {
            message: "Falha no áudio".into(),
        },
    ] {
        let mut app = ready_speech_app();
        app.test_turn(now);
        app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Waiting,
                message: String::new(),
            },
            now,
        );
        app.handle(voice_level_event(1, -20.0, true), now);
        assert!(app.voice_audio_active());
        app.handle(event, now);
        assert!(!app.voice_audio_active());
        app.handle(voice_level_event(1, -5.0, true), now);
        assert!(!app.voice_audio_active());
    }
}

/// Given a dashboard tracking worker playback,
/// When voice fails after the writer has replied,
/// Then the answer remains visible and obsolete voice cannot restart.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L216
#[test]
fn voice_failure_preserves_answer_and_old_or_cancelled_voice_cannot_restart() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    let voice = |id, phase| WorkerEvent::Voice {
        id,
        phase,
        message: "Saída indisponível".into(),
    };
    app.test_turn(now);
    app.handle(
        speech_event(1, TranscriptionPhase::Done, "Qual a capital?"),
        now,
    );
    app.handle(answer_event(1, AnswerPhase::Done, "Paris."), now);
    app.handle(voice(1, VoicePhase::Generating), now);
    app.handle(voice(1, VoicePhase::Error), now);
    assert!(!app.error);
    assert_eq!(app.answer_text, "Paris.");
    app.handle(voice(1, VoicePhase::Playing), now);
    assert_eq!(app.voice_phase, VoicePhase::Error);
    app.test_turn(now);
    app.handle(voice(1, VoicePhase::Playing), now);
    assert_eq!(app.voice_phase, VoicePhase::Idle);
    app.handle(speech_event(2, TranscriptionPhase::Done, "Olá"), now);
    app.handle(answer_event(2, AnswerPhase::Done, "Oi!"), now);
    app.handle(voice(2, VoicePhase::Generating), now);
    app.handle(voice(2, VoicePhase::Cancelled), now);
    app.handle(voice(2, VoicePhase::Playing), now);
    assert_eq!(app.voice_phase, VoicePhase::Cancelled);
    assert_eq!(app.answer_text, "Oi!");
}

/// Given a dashboard tracking worker playback,
/// When a streaming turn fails during audio,
/// Then the dashboard releases its voice state.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L249
#[test]
fn streaming_failure_during_audio_releases_voice_state() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.streaming = true;
    app.handle(
        WorkerEvent::TurnStarted {
            id: 1,
            trigger: "wake".into(),
        },
        now,
    );
    app.handle(speech_event(1, TranscriptionPhase::Done, "Explique"), now);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Playing,
            message: String::new(),
        },
        now,
    );
    app.handle(answer_event(1, AnswerPhase::Error, "Texto parcial"), now);
    assert_eq!(app.voice_phase, VoicePhase::Cancelled);
    assert_eq!(app.answer_text, "Texto parcial");
    assert!(!app.error);
}

/// Given a dashboard tracking worker playback,
/// When waiting speech precedes the answer,
/// Then it can play without reactivating microphone capture.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L276
#[test]
fn waiting_voice_can_play_before_answer_without_reactivating_microphone() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
    assert_eq!(app.answer_phase, AnswerPhase::Generating);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Waiting,
            message: "Hmm…".into(),
        },
        now,
    );
    assert_eq!(app.voice_phase, VoicePhase::Waiting);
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
    assert_eq!(app.level_db, -20.0);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Cancelled,
            message: String::new(),
        },
        now,
    );
    app.handle(answer_event(1, AnswerPhase::Done, "Oi!"), now);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Playing,
            message: String::new(),
        },
        now,
    );
    assert_eq!(app.voice_phase, VoicePhase::Cancelled);
    assert_eq!(app.answer_text, "Oi!");
}

/// Given a dashboard tracking worker playback,
/// When speech playback blocks a wake,
/// Then the live audio meter still receives frames.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/app/tests/playback.rs#L325
#[test]
fn voice_playback_blocks_wake_but_keeps_audio_meter_alive() {
    let mut app = ready_speech_app();
    let now = Instant::now();
    app.test_turn(now);
    app.handle(speech_event(1, TranscriptionPhase::Done, "Oi"), now);
    app.handle(answer_event(1, AnswerPhase::Done, "Olá"), now);
    app.handle(
        WorkerEvent::Voice {
            id: 1,
            phase: VoicePhase::Playing,
            message: String::new(),
        },
        now,
    );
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
    assert!(app.listening);
    assert_eq!(app.level_db, -20.0);
    for flag in [
        "--no-voice",
        "--no-answer",
        "--no-transcription",
        "--collect",
        "--demo",
    ] {
        let mut app = App::new(&Args::parse_from(["xupon", flag]));
        assert!(!app.voice_enabled);
        app.answer_phase = AnswerPhase::Done;
        app.handle(
            WorkerEvent::Voice {
                id: 0,
                phase: VoicePhase::Playing,
                message: String::new(),
            },
            now,
        );
        assert_eq!(app.voice_phase, VoicePhase::Idle);
    }
}
