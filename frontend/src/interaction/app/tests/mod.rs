impl super::App {
    fn test_turn(&mut self, now: std::time::Instant) {
        self.handle(
            super::WorkerEvent::TurnStarted {
                id: self.detections + 1,
                trigger: "wake".into(),
            },
            now,
        );
    }
}
use super::*;
use clap::Parser;

fn voice_level_event(id: u64, level_db: f32, playing: bool) -> WorkerEvent {
    WorkerEvent::VoiceLevel {
        expression: None,
        id,
        level_db,
        playing,
    }
}

fn waiting_beep_event(id: u64) -> WorkerEvent {
    WorkerEvent::WaitingBeep {
        id,
        reason: "Pausa sem fala · 512ms".into(),
    }
}

fn speech_event(id: u64, phase: TranscriptionPhase, text: &str) -> WorkerEvent {
    WorkerEvent::Transcription(crate::worker::TranscriptionUpdate {
        id,
        phase,
        text: text.into(),
        message: String::new(),
        elapsed_ms: 2000,
        silence_ms: 1000,
    })
}

fn ready_speech_app() -> App {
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
    app.handle(
        WorkerEvent::SpeechReady {
            project: Some("test-project".into()),
            provider: Some("ElevenLabs".into()),
            model: Some("scribe_v3_live".into()),
            issue: None,
        },
        now,
    );
    app
}

fn answer_event(id: u64, phase: AnswerPhase, text: &str) -> WorkerEvent {
    WorkerEvent::Answer {
        id,
        phase,
        text: text.into(),
        message: String::new(),
    }
}

fn research_event(id: u64, phase: ResearchPhase) -> WorkerEvent {
    WorkerEvent::Research(crate::worker::ResearchUpdate {
        id,
        phase,
        tool: String::new(),
        query: "previsão do tempo".into(),
        message: if phase == ResearchPhase::Error {
            "Sem conexão".into()
        } else {
            String::new()
        },
        sources: if phase == ResearchPhase::Done {
            vec![ResearchSource {
                title: "Fonte".into(),
                url: "https://example.org/".into(),
            }]
        } else {
            Vec::new()
        },
    })
}

mod capture;
mod collection;
mod conversation;
mod device;
mod feedback;
mod playback;
mod replies;
