//! Coordinate the local web dashboard with the existing terminal and voice worker.
mod activity;
mod admin;
mod http;
mod net;

use crate::{app::App, cli::Args, worker::Worker};
use activity::Activity;
use std::{
    sync::{Arc, atomic::Ordering},
    time::{Duration, Instant},
};

/// Server lifetime is independent of device initialization and voice worker restarts.
pub(crate) struct Dashboard {
    feed: Arc<http::Feed>,
    server: Option<std::thread::JoinHandle<()>>,
    activity: Activity,
    updated: Instant,
    idle_since: Option<Instant>,
}

impl Dashboard {
    /// Start the local administration surface for ordinary listening modes.
    pub(crate) fn start(args: &Args, app: &mut App) -> Option<Self> {
        if args.demo || args.collect {
            return None;
        }
        let feed = Arc::<http::Feed>::default();
        let activity = Activity::default();
        feed.publish(serde_json::to_string(&activity).unwrap());
        let server = match http::serve(feed.clone(), args.clone()) {
            Ok((url, handle)) => {
                app.dashboard_url = url;
                handle
            }
            Err(_) => {
                app.dashboard_url =
                    crate::tr!("Web panel unavailable", "Painel web indisponível").into();
                return None;
            }
        };
        Some(Self {
            server: Some(server),
            feed,
            activity,
            updated: Instant::now(),
            idle_since: None,
        })
    }

    /// Refresh browser state and apply saved settings after the active voice turn finishes.
    pub(crate) fn tick(
        &mut self,
        args: &Args,
        app: &mut App,
        worker: &mut Option<Worker>,
        now: Instant,
    ) {
        if self.feed.pending.swap(false, Ordering::AcqRel) {
            self.activity.apply = "pending";
            self.idle_since = None;
        }
        if self.activity.apply == "pending" {
            if Activity::busy(app) {
                self.idle_since = None;
            } else if now.duration_since(*self.idle_since.get_or_insert(now))
                >= Duration::from_millis(500)
            {
                self.activity.apply = "restarting";
                self.feed
                    .publish(serde_json::to_string(&self.activity).unwrap());
                drop(worker.take());
                let url = std::mem::take(&mut app.dashboard_url);
                *app = App::new(args);
                app.dashboard_url = url;
                self.activity = Activity::default();
                self.activity.apply = "restarting";
                match crate::i18n::initialize(crate::worker::project_root().ok().as_deref())
                    .and_then(|()| Worker::start(args))
                {
                    Ok(new) => *worker = Some(new),
                    Err(error) => app.fail(error.to_string()),
                }
            }
        }
        if self.activity.apply == "restarting" {
            if app.error || app.speech_phase == crate::worker::TranscriptionPhase::Error {
                self.activity.apply = "failed";
            } else if app.listening && (app.speech_ready || !app.transcription_enabled) {
                self.activity.apply = "applied";
            }
        }
        if now.duration_since(self.updated) >= Duration::from_millis(100) {
            self.activity.observe(app, now);
            self.feed
                .publish(serde_json::to_string(&self.activity).unwrap());
            self.updated = now;
        }
    }
}

impl Drop for Dashboard {
    fn drop(&mut self) {
        self.feed.close();
        if let Some(thread) = self.server.take() {
            let _ = thread.join();
        }
    }
}
