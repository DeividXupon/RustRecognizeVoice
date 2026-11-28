//! Shared panel fixtures and assertions.

use super::month::selection_color;
use super::*;
use crate::{
    app::App,
    cli::Args,
    worker::{WorkerCommand, WorkerEvent},
};
use clap::Parser;
use ratatui::{Terminal, backend::TestBackend, crossterm::event::KeyCode};
use std::time::Duration;
fn report() -> CalendarReport {
    serde_json::from_str(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/calendar.json"
    )))
    .unwrap()
}
fn event(id: u64, phase: ResearchPhase) -> WorkerEvent {
    WorkerEvent::Calendar {
        id,
        phase,
        message: "Evento salvo".into(),
        data: (phase == ResearchPhase::Done).then(report),
    }
}
fn text(terminal: &Terminal<TestBackend>) -> String {
    let buf = terminal.backend().buffer();
    buf.content
        .chunks(buf.area.width as usize)
        .map(|r| r.iter().map(|c| c.symbol()).collect::<String>())
        .collect::<Vec<_>>()
        .join("\n")
}

mod dates;
mod interaction;
mod render;
