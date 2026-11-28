//! Shared panel fixtures and assertions.

use super::*;
use crate::{app::App, cli::Args, worker::WorkerEvent};
use clap::Parser;
use ratatui::{Terminal, backend::TestBackend};
use std::time::Instant;

fn report() -> WeatherReport {
    serde_json::from_str(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/weather.json"
    )))
    .unwrap()
}

fn message(id: u64, phase: ResearchPhase) -> WorkerEvent {
    WorkerEvent::Weather {
        id,
        phase,
        message: "Consultando…".into(),
        data: (phase == ResearchPhase::Done).then(report),
    }
}

fn screen_text(terminal: &Terminal<TestBackend>) -> String {
    let buffer = terminal.backend().buffer();
    buffer
        .content
        .chunks(buffer.area.width as usize)
        .map(|row| row.iter().map(|c| c.symbol()).collect::<String>())
        .collect::<Vec<_>>()
        .join("\n")
}

mod contract;
mod interaction;
mod render;
