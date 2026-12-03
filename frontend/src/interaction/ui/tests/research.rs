use super::*;

/// Given a dashboard showing tool progress,
/// When research and a long answer share the screen,
/// Then research status and all seven source links remain reachable alongside the answer.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/interaction/ui/tests/research.rs#L22
#[test]
fn research_status_stays_visible_with_answer_context_speaker_and_scroll() {
    crate::i18n::use_portuguese_for_test();
    for (width, height) in [(36, 16), (66, 16), (100, 28)] {
        let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
        app.detail.clear();
        app.streaming = true;
        app.speech_phase = TranscriptionPhase::Done;
        app.transcript = "Qual a previsão? ".repeat(20);
        app.speaker_phase = SpeakerPhase::Known;
        app.speaker_id = "locutor-teste".into();
        app.context_active = true;
        app.context_remaining_seconds = 3600;
        app.context_turns = 1;
        app.last_chime_reason = Some("Pausa sem fala · 512ms".into());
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
        app.research_phase = Some(ResearchPhase::Searching);
        app.answer_phase = AnswerPhase::Generating;
        app.voice_phase = VoicePhase::Waiting;
        app.voice_message = "Um momento.".into();
        app.answer_scroll_pending = true;
        let content = render(&mut terminal, &mut app);
        for expected in [
            "Web · pesquisando",
            "Contexto · 60 min",
            "locutor-teste",
            "Um momento.",
        ] {
            assert!(content.contains(expected), "{width}×{height}: {content}");
        }
        app.research_phase = Some(ResearchPhase::Done);
        app.research_sources = (1..=7)
            .map(|index| crate::worker::ResearchSource {
                title: format!("Fonte {index}"),
                url: format!("https://example.org/source-{index}"),
            })
            .collect();
        app.answer_phase = AnswerPhase::Done;
        app.answer_text = "Chuva na parte da tarde. ".repeat(10);
        app.voice_phase = VoicePhase::Done;
        app.answer_scroll_pending = true;
        let content = render(&mut terminal, &mut app);
        for expected in ["Web · pesquisa concluída", "Chuva", "locutor-teste"] {
            assert!(content.contains(expected), "{width}×{height}: {content}");
        }
        app.transcript_scroll = usize::MAX;
        let content = render(&mut terminal, &mut app);
        assert!(
            content.contains("Web · pesquisa concluída"),
            "{width}×{height}: {content}"
        );
        assert!(
            content.contains("https://example.org/source-7"),
            "{width}×{height}: {content}"
        );
        app.research_phase = Some(ResearchPhase::Error);
        app.research_message = "A pesquisa falhou.".into();
        app.research_sources.clear();
        app.transcript_scroll = 0;
        let content = render(&mut terminal, &mut app);
        assert!(
            content.contains("Web · falha na pesquisa"),
            "{width}×{height}: {content}"
        );
        app.research_phase = None;
        app.research_message.clear();
        assert!(!render(&mut terminal, &mut app).contains("Web ·"));
    }
}

/// Given a dashboard showing tool progress,
/// When a completed lookup reports the search engine,
/// Then the result displays that engine and its source links.
///
/// Source: docs/guides/providers.md#direct-search
#[test]
fn completed_research_shows_the_search_engine_and_source_links() {
    crate::i18n::use_portuguese_for_test();
    for width in [36, 80] {
        for engine in ["DDGS", "SearXNG", "Exa", "OpenAI", "Claude"] {
            let mut app = App::new(&crate::cli::Args::parse_from(["xupon", "--no-voice"]));
            app.speech_phase = TranscriptionPhase::Done;
            app.transcript = "Pesquise isso.".into();
            app.answer_phase = AnswerPhase::Done;
            app.answer_text = "Resultado da pesquisa.".into();
            app.research_phase = Some(ResearchPhase::Done);
            app.research_message = format!("Buscador: {engine}");
            app.research_sources = vec![crate::worker::ResearchSource {
                title: "Fonte".into(),
                url: "https://example.org/".into(),
            }];
            let mut terminal = crate::test_screen::TestScreen::new(width, 16);
            terminal
                .draw(|frame| draw_transcript(frame, &mut app, frame.area()))
                .unwrap();
            let content: String = terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect();
            assert!(content.contains("Web · pesquisa concluída"));
            assert!(
                content.contains(&format!("Buscador: {engine}")),
                "{width}: {content}"
            );
            assert!(content.contains("FONTES"), "{width}: {content}");
            assert!(
                content.contains("https://example.org/"),
                "{width}: {content}"
            );
        }
    }
}
