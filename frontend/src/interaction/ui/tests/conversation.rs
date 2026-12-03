use super::*;

/// Given a terminal rendered at multiple sizes,
/// When a reset notification arrives,
/// Then both compact and wide layouts show the new context.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/conversation.rs#L4
#[test]
fn context_reset_is_visible_in_compact_and_wide_layouts() {
    crate::i18n::use_portuguese_for_test();
    for (width, height) in [(36, 16), (70, 20), (120, 40)] {
        let now = Instant::now();
        let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
        app.detail.clear();
        app.listening = true;
        app.context_active = true;
        app.context_remaining_seconds = 3600;
        app.context_turns = 1;
        app.context_reset_at = Some(now);
        app.last_chime_reason = Some("Aviso antigo".into());
        let mut terminal = crate::test_screen::TestScreen::new(width, height);
        terminal
            .draw(|frame| {
                draw(frame, &mut app, now);
            })
            .unwrap();
        let buffer = terminal.backend().buffer();
        let text = buffer
            .content()
            .iter()
            .map(|cell| cell.symbol())
            .collect::<String>();
        for expected in [
            "CONTEXTO REINICIADO",
            "Nova conversa iniciada.",
            "Novo contexto",
        ] {
            assert!(text.contains(expected), "{width}×{height}: {text}");
        }
        assert!(buffer.content().iter().any(|cell| cell.fg == GREEN));
        assert!(!text.contains("Aviso antigo"));
    }
}

/// Given a terminal rendered at multiple sizes,
/// When a timer or storage warning is displayed,
/// Then speaker identity and transcript remain visible.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/conversation.rs#L41
#[test]
fn context_timer_and_storage_warning_fit_without_hiding_speaker_or_transcript() {
    crate::i18n::use_portuguese_for_test();
    for (width, height) in [(36, 16), (66, 16), (100, 28)] {
        let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
        app.detail.clear();
        app.speech_phase = TranscriptionPhase::Done;
        app.transcript = "Minha pergunta".into();
        app.speaker_phase = SpeakerPhase::Known;
        app.speaker_id = "locutor-teste".into();
        let mut terminal = crate::test_screen::TestScreen::new(width, height);
        let render = |terminal: &mut Terminal<TestBackend>, app: &mut App| {
            terminal
                .draw(|frame| {
                    draw(frame, app, Instant::now());
                })
                .unwrap();
            terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>()
        };
        assert!(render(&mut terminal, &mut app).contains("Sem conversa ativa"));
        app.context_active = true;
        app.context_was_active = true;
        app.context_remaining_seconds = 3541;
        app.context_turns = 3;
        let content = render(&mut terminal, &mut app);
        assert!(
            content.contains("Contexto · 60 min · 3 perguntas"),
            "{width}×{height}: {content}"
        );
        assert!(
            content.contains("locutor-teste"),
            "{width}×{height}: {content}"
        );
        assert!(
            content.contains("Minha pergunta"),
            "{width}×{height}: {content}"
        );
        app.context_message = "Memória apenas em RAM.".into();
        let content = render(&mut terminal, &mut app);
        assert!(
            content.contains("MEMÓRIA DA CONVERSA"),
            "{width}×{height}: {content}"
        );
        assert!(
            content.contains("Memória apenas em RAM."),
            "{width}×{height}: {content}"
        );
        assert!(
            content.contains("locutor-teste"),
            "{width}×{height}: {content}"
        );
        app.context_active = false;
        let content = render(&mut terminal, &mut app);
        assert!(
            content.contains("Contexto encerrado"),
            "{width}×{height}: {content}"
        );
    }
}

/// Given a terminal rendered at multiple sizes,
/// When the answer scrolls beside an identified speaker,
/// Then the speaker stays visible in both layouts.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/conversation.rs#L107
#[test]
fn speaker_identity_stays_visible_while_answer_scrolls_in_both_layouts() {
    crate::i18n::use_portuguese_for_test();
    for (width, height) in [(36, 16), (66, 16), (100, 28)] {
        let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
        app.detail.clear();
        app.speech_phase = TranscriptionPhase::Done;
        app.transcript = "Um pedido longo. ".repeat(20);
        app.answer_phase = AnswerPhase::Done;
        app.answer_text = "Uma resposta longa. ".repeat(20);
        let mut terminal = crate::test_screen::TestScreen::new(width, height);
        for (phase, speaker_id, expected) in [
            (SpeakerPhase::Idle, "", "Voz · aguardando fala"),
            (SpeakerPhase::Identifying, "", "Voz · identificando…"),
            (SpeakerPhase::Known, "alex", "Voz conhecida · ID: alex"),
            (
                SpeakerPhase::Unknown,
                "speaker_0",
                "Voz desconhecida · ID: speaker_0",
            ),
            (SpeakerPhase::Error, "", "Identificação indisponível"),
        ] {
            app.speaker_phase = phase;
            app.speaker_id = speaker_id.into();
            app.speaker_message = if phase == SpeakerPhase::Error {
                "Sem conexão".into()
            } else {
                String::new()
            };
            app.answer_scroll_pending = true;
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, Instant::now());
                })
                .unwrap();
            let content = terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            assert!(content.contains(expected), "{width}×{height}: {content}");
            if phase == SpeakerPhase::Error {
                assert!(
                    content
                        .split_whitespace()
                        .collect::<Vec<_>>()
                        .join(" ")
                        .contains("Sem conexão"),
                    "{width}×{height}: {content}"
                );
                assert!(!content.contains("Voz desconhecida"));
            }
        }
    }
}

/// Given a terminal rendered at multiple sizes,
/// When an answer arrives in a small terminal,
/// Then the new text is visible and the earlier question can be reached by scrolling.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/conversation.rs#L165
#[test]
fn new_answer_is_visible_in_small_terminal_and_question_can_be_scrolled_back() {
    crate::i18n::use_portuguese_for_test();
    for (width, height) in [(36, 16), (66, 16), (100, 28)] {
        let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
        app.detail.clear();
        app.speech_phase = TranscriptionPhase::Done;
        app.transcript = "Estou falando sobre a França. ".repeat(12);
        app.last_chime_reason = Some("Pausa sem fala · 512ms".into());
        let mut terminal = crate::test_screen::TestScreen::new(width, height);
        for (phase, expected) in [
            (AnswerPhase::Generating, "Gerando resposta"),
            (AnswerPhase::Done, "Paris"),
            (AnswerPhase::Error, "Sem conexão"),
        ] {
            app.answer_phase = phase;
            app.answer_text = "Paris é a capital da França. ".repeat(12);
            app.answer_message = if phase == AnswerPhase::Error {
                "Sem conexão".into()
            } else {
                String::new()
            };
            app.answer_scroll_pending = true;
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, Instant::now());
                })
                .unwrap();
            let content = terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            assert!(content.contains(expected), "{width}×{height}: {content}");
            assert!(!app.answer_scroll_pending);
        }
        app.transcript_scroll = 0;
        terminal
            .draw(|frame| {
                draw(frame, &mut app, Instant::now());
            })
            .unwrap();
        let content = terminal
            .backend()
            .buffer()
            .content()
            .iter()
            .map(|cell| cell.symbol())
            .collect::<String>();
        assert!(content.contains("VOCÊ"));
        assert!(content.contains("Estou falando"));
    }
}

/// Given a terminal rendered at multiple sizes,
/// When the user scrolls a long transcript,
/// Then both layouts keep the text readable and bound the scroll offset.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/conversation.rs#L221
#[test]
fn transcript_remains_readable_and_scroll_is_clamped_in_both_layouts() {
    crate::i18n::use_portuguese_for_test();
    for (width, height) in [(36, 16), (65, 16), (66, 16), (96, 28), (160, 48)] {
        let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
        app.detail.clear();
        app.speech_phase = TranscriptionPhase::Done;
        app.transcript = "Acenda a luz da sala. ".repeat(40);
        app.transcript_scroll = usize::MAX;
        let mut terminal = crate::test_screen::TestScreen::new(width, height);
        terminal
            .draw(|frame| {
                draw(frame, &mut app, Instant::now());
            })
            .unwrap();
        assert!(app.transcript_scroll < usize::MAX);
        let content = terminal
            .backend()
            .buffer()
            .content()
            .iter()
            .map(|cell| cell.symbol())
            .collect::<String>();
        assert!(content.contains("sala."));
        app.speech_phase = TranscriptionPhase::Capturing;
        app.transcript.clear();
        app.speech_elapsed_ms = 2000;
        terminal
            .draw(|frame| {
                draw(frame, &mut app, Instant::now());
            })
            .unwrap();
        assert_eq!(app.transcript_scroll, 0);
        app.transcript = "Acenda a luz.".into();
        terminal
            .draw(|frame| {
                draw(frame, &mut app, Instant::now());
            })
            .unwrap();
        let content = terminal
            .backend()
            .buffer()
            .content()
            .iter()
            .map(|cell| cell.symbol())
            .collect::<String>();
        assert!(content.contains("PARCIAL"));
        assert!(content.contains("Acenda a luz."));
        assert!(content.contains("/1,0s"));
        for reason in [
            "Pausa sem fala · 512ms",
            "Sem texto novo · 1000ms",
            "Sem fala/texto: 512/1000ms",
        ] {
            app.last_chime_reason = Some(reason.into());
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, Instant::now());
                })
                .unwrap();
            let content = terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            assert!(content.contains("ÚLTIMO AVISO SONORO"));
            assert!(content.contains(reason));
        }
    }
}
