//! Shared panel fixtures and assertions.

use super::*;
use crate::{app::App, cli::Args, worker::WorkerEvent};
use clap::Parser;
use std::time::Instant;

fn app() -> App {
    App::new(&Args::parse_from(["xupon"]))
}

mod interaction;
mod render;
