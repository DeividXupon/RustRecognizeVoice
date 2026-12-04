//! Serve bundled browser assets, same-origin settings and live activity snapshots.
use super::{admin::Admin, net::Network, upload::Upload};
use crate::cli::Args;
use anyhow::Result;
use include_dir::{Dir, include_dir};
use serde_json::{Value, json};
use std::{
    io::{Read, Write},
    sync::{
        Arc, Condvar, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    thread,
    time::Duration,
};
use tiny_http::{Header, Method, Request, Response, Server};

static ASSETS: Dir = include_dir!("$CARGO_MANIFEST_DIR/../web/dist");

/// Latest serialized snapshot and change notification shared by all browsers.
#[derive(Default)]
pub(super) struct Feed {
    latest: Mutex<String>,
    changed: Condvar,
    pub(super) pending: AtomicBool,
    closed: AtomicBool,
}

impl Feed {
    /// Wake subscribers only when the public projection changes.
    pub(super) fn publish(&self, message: String) {
        let mut latest = self.latest.lock().unwrap();
        if *latest != message {
            *latest = message;
            self.changed.notify_all();
        }
    }

    /// Stop accepting requests and wake active event streams.
    pub(super) fn close(&self) {
        self.closed.store(true, Ordering::Release);
        self.changed.notify_all();
    }

    /// Flush each update promptly and keep idle TCP sessions alive.
    fn stream(&self, request: Request) -> std::io::Result<()> {
        let mut output = request.into_writer();
        output.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n")?;
        let mut previous = String::new();
        while !self.closed.load(Ordering::Acquire) {
            let latest = self.latest.lock().unwrap();
            let (latest, _) = self
                .changed
                .wait_timeout_while(latest, Duration::from_secs(10), |v| {
                    *v == previous && !self.closed.load(Ordering::Acquire)
                })
                .unwrap();
            let fresh = *latest != previous;
            previous.clone_from(&latest);
            drop(latest);
            if fresh {
                write!(output, "data: {previous}\n\n")?;
            } else {
                output.write_all(b": heartbeat\n\n")?;
            }
            output.flush()?;
        }
        Ok(())
    }
}

/// Send uncached local data with an explicit content type.
fn reply(request: Request, status: u16, kind: &str, data: Vec<u8>) {
    let response=Response::from_data(data).with_status_code(status)
        .with_header(Header::from_bytes("Content-Type",kind).unwrap())
        .with_header(Header::from_bytes("Cache-Control","no-store").unwrap())
        .with_header(Header::from_bytes("X-Content-Type-Options","nosniff").unwrap())
        .with_header(Header::from_bytes("Referrer-Policy","no-referrer").unwrap())
        .with_header(Header::from_bytes("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'").unwrap());
    let _ = request.respond(response);
}

/// Route only declared local operations and compiled assets.
fn handle(
    mut request: Request,
    feed: &Feed,
    admin: &Mutex<Option<Admin>>,
    audio_admin: &Mutex<Option<Admin>>,
    args: &Args,
    local_peer: bool,
) {
    let (path, query) = request.url().split_once('?').unwrap_or((request.url(), ""));
    let path = path.to_owned();
    let query = query.to_owned();
    let route = match (request.method(), path.as_str()) {
        (&Method::Get, "/api/events") => {
            let _ = feed.stream(request);
            return;
        }
        (&Method::Get, "/api/personalities") => "personalities",
        (&Method::Post, "/api/personalities") => "change_personality",
        (&Method::Get, "/api/audio-cues") => "audio_cues",
        (&Method::Post, "/api/audio-cues") => "change_audio_cues",
        (&Method::Post, "/api/audio-cues/play") => "play_audio_cue",
        (&Method::Get, "/api/wake-models") => "wake_models",
        (&Method::Post, "/api/wake-models") => "select_wake_model",
        (&Method::Post, "/api/wake-models/upload") => "upload_wake_model",
        (&Method::Get, "/api/settings") => "read",
        (&Method::Get, "/api/models" | "/api/intent-models") => "models",
        (&Method::Get, "/api/overview") => "overview",
        (&Method::Get, "/api/activity") => "activity",
        (&Method::Get, "/api/conversation") => "conversation",
        (&Method::Get, "/api/sessions") => "sessions",
        (&Method::Get, "/api/agenda") => "agenda",
        (&Method::Get, "/api/people") => "people",
        (&Method::Get, asset) if asset.starts_with("/api/turns/") => "turn",
        (&Method::Get, asset) if asset.starts_with("/api/request-events/") => "request_payload",
        (&Method::Post, "/api/settings") => "save",
        (&Method::Post, "/api/google/cancel") => "cancel",
        (&Method::Post, "/api/google/start") => "start",
        (&Method::Post, "/api/google/install") => "google_install",
        (&Method::Get, "/api/google/projects") => "google_projects",
        (&Method::Get, "/api/google/install") => "google_install_status",
        (&Method::Post, "/api/google/finish") => "finish",
        (&Method::Get, asset) => {
            let name = if asset == "/" {
                "index.html"
            } else {
                asset.trim_start_matches('/')
            };
            if let Some(file) = ASSETS.get_file(name) {
                let kind = match name.rsplit('.').next() {
                    Some("js") => "application/javascript",
                    Some("woff2") => "font/woff2",
                    Some("css") => "text/css",
                    Some("svg") => "image/svg+xml",
                    Some("html") => "text/html; charset=utf-8",
                    _ => "text/plain",
                };
                reply(request, 200, kind, file.contents().to_vec());
            } else {
                reply(request, 404, "text/plain", vec![]);
            }
            return;
        }
        _ => {
            reply(request, 404, "text/plain", vec![]);
            return;
        }
    };
    let mut body = json!({ "query": query });
    if route == "turn" {
        body["id"] = json!(path.strip_prefix("/api/turns/").unwrap_or(""));
    }
    if route == "request_payload" {
        if !local_peer {
            reply(
                request,
                403,
                "application/json",
                br#"{"error":"denied"}"#.to_vec(),
            );
            return;
        }
        let id = path
            .strip_prefix("/api/request-events/")
            .and_then(|id| id.parse::<i64>().ok());
        let Some(id) = id else {
            reply(
                request,
                400,
                "application/json",
                br#"{"error":"invalid_filter"}"#.to_vec(),
            );
            return;
        };
        body["event_id"] = json!(id);
    }
    let upload = if route == "upload_wake_model" {
        match Upload::receive(&mut request) {
            Ok(file) => Some(file),
            Err((status, error)) => {
                reply(
                    request,
                    status,
                    "application/json",
                    json!({"error": error}).to_string().into_bytes(),
                );
                return;
            }
        }
    } else {
        None
    };
    if let Some(file) = &upload {
        let Some(path) = file.path().to_str() else {
            reply(
                request,
                503,
                "application/json",
                br#"{"error":"storage_unavailable"}"#.to_vec(),
            );
            return;
        };
        body["staged_file"] = json!(path);
    } else if request.method() == &Method::Post {
        let mut bytes = Vec::new();
        let json_type = request.headers().iter().any(|h| {
            h.field.equiv("Content-Type")
                && h.value.as_str().split(';').next() == Some("application/json")
        });
        // Two multiline profile fields can each contain 8,000 Unicode characters.
        let limit = if route == "change_personality" {
            128 * 1024
        } else {
            16 * 1024
        };
        if !json_type
            || request
                .as_reader()
                .take(limit as u64 + 1)
                .read_to_end(&mut bytes)
                .is_err()
            || bytes.len() > limit
        {
            reply(
                request,
                400,
                "application/json",
                br#"{"error":"invalid_settings"}"#.to_vec(),
            );
            return;
        }
        match serde_json::from_slice::<Value>(&bytes) {
            Ok(v) if v.is_object() => body = v,
            _ => {
                reply(
                    request,
                    400,
                    "application/json",
                    br#"{"error":"invalid_settings"}"#.to_vec(),
                );
                return;
            }
        }
    }
    let admin = if route == "play_audio_cue" {
        audio_admin
    } else {
        admin
    };
    let mut response = (|| -> Result<Value> {
        let mut slot = admin.lock().unwrap();
        anyhow::ensure!(!feed.closed.load(Ordering::Acquire), "Dashboard is closing");
        if slot.is_none() {
            *slot = Some(Admin::start(args)?);
        }
        let result = slot
            .as_mut()
            .expect("initialized admin process")
            .call(route, body);
        if result.is_err() {
            slot.take();
        }
        result
    })()
    .unwrap_or_else(|_| json!({"error":"storage_unavailable"}));
    let status = match response.get("error").and_then(Value::as_str) {
        Some(
            "storage_unavailable" | "model_catalog_unavailable" | "google_projects_unavailable",
        ) => 503,
        Some("turn_not_found") => 404,
        Some(_) => 400,
        None => 200,
    };
    if status == 200 && response["revision"].is_number() {
        feed.pending.store(true, Ordering::Release);
    }
    if status == 200 && route == "turn" {
        response["request_payloads_local"] = json!(local_peer);
    }
    reply(
        request,
        status,
        "application/json",
        response.to_string().into_bytes(),
    );
}

/// Own a bounded number of clients independently of the audio and rendering threads.
pub(super) fn serve(feed: Arc<Feed>, args: Args) -> Result<(String, thread::JoinHandle<()>)> {
    let server = Server::http(("0.0.0.0", 8765)).map_err(|e| anyhow::anyhow!("{e}"))?;
    let network = Network::discover(8765)?;
    let url = network.url();
    let server_thread = thread::spawn(move || {
        let admin = Arc::new(Mutex::new(None));
        let audio_admin = Arc::new(Mutex::new(None));
        let args = Arc::new(args);
        let clients = Arc::new(AtomicUsize::new(0));
        while !feed.closed.load(Ordering::Acquire) {
            let Ok(Some(req)) = server.recv_timeout(Duration::from_millis(200)) else {
                continue;
            };
            if !network.permits(&req) {
                reply(req, 403, "text/plain", vec![]);
                continue;
            }
            if clients.load(Ordering::Acquire) >= 32 {
                reply(req, 503, "text/plain", vec![]);
                continue;
            }
            clients.fetch_add(1, Ordering::AcqRel);
            let local_peer = req
                .remote_addr()
                .is_some_and(|peer| network.is_local_peer(peer.ip()));
            let (feed, admin, clients) = (feed.clone(), admin.clone(), clients.clone());
            let audio_admin = audio_admin.clone();
            let args = args.clone();
            thread::spawn(move || {
                handle(req, &feed, &admin, &audio_admin, &args, local_peer);
                clients.fetch_sub(1, Ordering::AcqRel);
            });
        }
        drop(admin.lock().unwrap().take());
    });
    Ok((url, server_thread))
}
