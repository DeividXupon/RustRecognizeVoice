//! Launch the terminal application and restore terminal and mouse state when the session exits.

mod backend_client;
mod cli;
mod dashboard;
mod i18n;
mod interaction;
mod panels;
mod settings_env;
#[cfg(test)]
mod test_screen;

use backend_client as worker;
use interaction::{app, eyes, ui};
use panels::{calendar, collection, collection_ui, ntfy, weather};

use anyhow::{Context, Result, bail};
use clap::CommandFactory;
use collection::{Action, HitMap};
use ratatui::crossterm::{
    SynchronizedUpdate,
    event::{
        self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode, KeyEventKind, KeyModifiers,
        MouseButton, MouseEventKind,
    },
    execute,
};
use std::time::{Duration, Instant};

/// Parse the invocation, initialize local settings and run the requested terminal mode.
fn main() -> Result<()> {
    i18n::initialize(backend_client::project_root().ok().as_deref())?;
    let args = cli::Args::at_invocation(
        &cli::Args::command().get_matches(),
        &std::env::current_dir()?,
    )?;
    if args.eyes && args.demo {
        return eyes::run();
    }
    if args.list_devices {
        return worker::list_devices(&args);
    }
    let mut app = app::App::new(&args);
    let dashboard = dashboard::Dashboard::start(&args, &mut app);
    let mut worker = if args.demo {
        None
    } else {
        match worker::Worker::start(&args) {
            Ok(worker) => Some(worker),
            Err(error) => {
                app.fail(format!("{error:#}"));
                None
            }
        }
    };

    let mut terminal = ratatui::try_init().context(crate::tr!(
        "Open Xupon in an interactive terminal",
        "Abra o programa em um terminal interativo"
    ))?;
    let result = run(&mut terminal, &mut app, &mut worker, &args, dashboard);
    ratatui::restore();
    // Drop stops and reaps the process so exiting releases the microphone.
    drop(worker);
    result
}

/// Drive the terminal event loop, redraws and worker communication for the current launch.
fn run(
    terminal: &mut ratatui::DefaultTerminal,
    app: &mut app::App,
    worker: &mut Option<worker::Worker>,
    args: &cli::Args,
    mut dashboard: Option<dashboard::Dashboard>,
) -> Result<()> {
    let _mouse = if app.collection.is_some() {
        Some(MouseCapture::enable()?)
    } else {
        None
    };
    let eye_mode = args.eyes;
    let mut eyes = eye_mode.then(eyes::LiveEyes::new);
    let mut show_eyes = eye_mode;
    let mut quitting = None;
    loop {
        let now = Instant::now();
        if let Some(worker) = worker.as_ref() {
            // Bound each drain to keep keyboard input responsive when the producer speeds up.
            for message in worker.events.try_iter().take(64) {
                app.handle(message, now);
            }
        }
        if quitting.is_none()
            && let Some(command) = app.collection.as_mut().and_then(|c| c.saved_playback())
            && let Some(worker) = worker.as_mut()
            && let Err(error) = worker.send(&command)
        {
            app.fail(crate::trf!(
                "Could not send the playback request: {error}",
                "Falha ao enviar reprodução ao coletor: {error}"
            ));
        }
        app.tick(now);
        if quitting.is_none()
            && let Some(web) = dashboard.as_mut()
        {
            web.tick(args, app, worker, now);
        }
        if app.stopped {
            if app.collection.as_ref().is_some_and(|c| c.notice_error) {
                bail!("{}", app.detail);
            }
            break;
        }
        if quitting.is_some_and(|start: Instant| now.duration_since(start) > Duration::from_secs(8))
        {
            bail!(
                "{}",
                crate::tr!(
                    "The audio process did not shut down. Check logs/worker.log.",
                    "O processo de áudio não concluiu o encerramento. Confira logs/worker.log."
                )
            );
        }
        if app.error {
            // Release the microphone after a watchdog timeout or protocol failure as well.
            worker.take();
        }
        if let Some(reason) = app.take_waiting_beep(now)
            && let Some(worker) = worker.as_mut()
            && let Err(error) = worker.send(&worker::WorkerCommand::WaitingChime {
                id: app.detections,
                reason,
            })
        {
            app.detail = crate::trf!(
                "Could not play the sound notification: {error}",
                "Não foi possível tocar o aviso sonoro: {error}"
            );
        }
        let mut hits = HitMap::default();
        let eyes_visible = show_eyes
            && !app.error
            && app.registration.is_empty()
            && !app.ntfy.as_ref().is_some_and(|panel| panel.visible);
        let wait = if let Some(eyes) = eyes.as_mut().filter(|_| eyes_visible) {
            std::io::stdout().sync_update(|_| {
                terminal
                    .draw(|frame| eyes.draw(frame, app, now))
                    .map(|_| ())
            })??;
            eyes.frame_interval().saturating_sub(now.elapsed())
        } else {
            terminal.draw(|frame| hits = ui::draw(frame, app, now))?;
            Duration::from_millis(50)
        };
        if event::poll(wait)? {
            let input = event::read()?;
            if quitting.is_some() {
                continue;
            }
            let mut quit = false;
            let mut action = None;
            match input {
                Event::Resize(_, _) => {
                    if let Some(eyes) = eyes.as_mut() {
                        eyes.resize();
                    }
                }
                Event::Key(key) if key.kind == KeyEventKind::Press => match key.code {
                    KeyCode::Tab if eye_mode => show_eyes = !show_eyes,
                    KeyCode::Char('q' | 'Q') => quit = true,
                    KeyCode::Char('c') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                        quit = true
                    }
                    KeyCode::Esc => {
                        if !eyes_visible
                            && (app.close_ntfy() || app.close_calendar() || app.close_weather())
                        {
                            // Closing the overlay keeps capture and speech running.
                        } else if let Some(c) = &mut app.collection
                            && c.show_list
                        {
                            c.show_list = false;
                        } else {
                            quit = true;
                        }
                    }
                    KeyCode::Char('w' | 'W') if app.collection.is_none() => {
                        if app.weather.is_some() {
                            show_eyes = false;
                            app.close_ntfy();
                            app.close_calendar();
                        }
                        if let Some(panel) = app.weather.as_mut() {
                            panel.visible = true;
                        }
                    }
                    KeyCode::Char('n' | 'N') if app.collection.is_none() && !app.demo => {
                        show_eyes = false;
                        if let Some(command) = app.ntfy_action("view")
                            && let Some(worker) = worker.as_mut()
                        {
                            worker.send(&command)?;
                        }
                    }
                    key @ (KeyCode::Up
                    | KeyCode::Down
                    | KeyCode::PageUp
                    | KeyCode::PageDown
                    | KeyCode::Enter
                    | KeyCode::Char('t' | 'T' | 'r' | 'R' | 'i' | 'I' | 'a' | 'A'))
                        if app.registration.is_empty()
                            && app.ntfy.as_ref().is_some_and(|p| p.visible) =>
                    {
                        let action = match key {
                            KeyCode::Char('t' | 'T') => Some("test"),
                            KeyCode::Enter => Some("confirm"),
                            KeyCode::Char('r' | 'R') => Some("view"),
                            _ => None,
                        };
                        if let Some(action) = action {
                            if let Some(command) = app.ntfy_action(action)
                                && let Some(worker) = worker.as_mut()
                            {
                                worker.send(&command)?;
                            }
                        } else if let Some(panel) = &mut app.ntfy {
                            match key {
                                KeyCode::Up => panel.scroll = panel.scroll.saturating_sub(1),
                                KeyCode::Down => panel.scroll = panel.scroll.saturating_add(1),
                                KeyCode::PageUp => panel.scroll = panel.scroll.saturating_sub(5),
                                KeyCode::PageDown => panel.scroll = panel.scroll.saturating_add(5),
                                KeyCode::Char('i' | 'I') => panel.phone(false),
                                KeyCode::Char('a' | 'A') => panel.phone(true),
                                _ => {}
                            }
                        }
                    }
                    KeyCode::Char('c' | 'C') if app.collection.is_none() && !app.demo => {
                        show_eyes = false;
                        let date = app
                            .calendar
                            .as_ref()
                            .and_then(|p| p.data.as_ref())
                            .map(|d| d.selected_date.clone())
                            .unwrap_or_default();
                        if let Some(worker) = worker.as_mut() {
                            worker.send(&app.open_calendar(date, now))?;
                        }
                    }
                    key @ (KeyCode::Left
                    | KeyCode::Right
                    | KeyCode::Up
                    | KeyCode::Down
                    | KeyCode::PageUp
                    | KeyCode::PageDown
                    | KeyCode::Char('[' | ']' | 't' | 'T'))
                        if !show_eyes && app.calendar.as_ref().is_some_and(|p| p.visible) =>
                    {
                        if let Some(command) = app.calendar_key(key, now)
                            && let Some(worker) = worker.as_mut()
                        {
                            worker.send(&command)?;
                        }
                    }
                    KeyCode::Char(' ') if app.demo => app.simulate(now),
                    KeyCode::Char(' ') if app.voice_enabled => {
                        if let Some(worker) = worker.as_mut() {
                            worker.send(&worker::WorkerCommand::StopSpeaking)?;
                        }
                    }
                    KeyCode::Char(key @ ('+' | '=' | '-' | '_')) if app.collection.is_none() => {
                        if let Some(command) = app.adjust_threshold(matches!(key, '+' | '='))
                            && let Some(worker) = worker.as_mut()
                        {
                            worker.send(&command)?;
                        }
                    }
                    KeyCode::Down if app.collection.is_none() => {
                        app.transcript_scroll = app.transcript_scroll.saturating_add(1)
                    }
                    KeyCode::Up if app.collection.is_none() => {
                        app.transcript_scroll = app.transcript_scroll.saturating_sub(1)
                    }
                    KeyCode::PageDown if app.collection.is_none() => {
                        app.transcript_scroll = app.transcript_scroll.saturating_add(5)
                    }
                    KeyCode::PageUp if app.collection.is_none() => {
                        app.transcript_scroll = app.transcript_scroll.saturating_sub(5)
                    }
                    code if app.collection.is_some() => match code {
                        KeyCode::Char(' ') => action = Some(Action::ToggleRecording),
                        KeyCode::Char('l' | 'L') => action = Some(Action::ToggleList),
                        KeyCode::Char('p' | 'P') => action = Some(Action::PlayLast),
                        KeyCode::Delete | KeyCode::Backspace
                            if app.collection.as_ref().unwrap().show_list =>
                        {
                            action = Some(Action::DeleteSelected)
                        }
                        KeyCode::Backspace => action = Some(Action::DeleteLast),
                        KeyCode::Enter => action = Some(Action::PlaySelected),
                        KeyCode::Up => app.collection.as_mut().unwrap().move_selection(-1),
                        KeyCode::Down => app.collection.as_mut().unwrap().move_selection(1),
                        KeyCode::PageUp => app.collection.as_mut().unwrap().move_selection(-10),
                        KeyCode::PageDown => app.collection.as_mut().unwrap().move_selection(10),
                        _ => {}
                    },
                    _ => {}
                },
                Event::Mouse(mouse) if app.collection.is_some() => match mouse.kind {
                    MouseEventKind::Down(MouseButton::Right) => action = Some(Action::DeleteLast),
                    MouseEventKind::Down(MouseButton::Middle) => action = Some(Action::PlayLast),
                    MouseEventKind::Down(MouseButton::Left) => {
                        let in_list = app.collection.as_ref().unwrap().show_list;
                        action = hits.left_action(mouse.column, mouse.row, in_list);
                        for (rect, index) in &hits.rows {
                            if rect.contains((mouse.column, mouse.row).into()) {
                                app.collection.as_mut().unwrap().selected = *index;
                            }
                        }
                    }
                    MouseEventKind::ScrollUp => app.collection.as_mut().unwrap().move_selection(-1),
                    MouseEventKind::ScrollDown => {
                        app.collection.as_mut().unwrap().move_selection(1)
                    }
                    _ => {}
                },
                _ => {}
            }
            if quit {
                if worker.is_some() {
                    if let Some(c) = &mut app.collection {
                        c.notice_error = false;
                        c.pending = true;
                    }
                    app.detail = if app.collection.is_some() {
                        crate::tr!(
                            "Finishing and saving the recording…",
                            "Finalizando e salvando a gravação…"
                        )
                    } else {
                        crate::tr!("Stopping audio…", "Encerrando áudio…")
                    }
                    .into();
                    worker
                        .as_mut()
                        .unwrap()
                        .send(&worker::WorkerCommand::Shutdown)?;
                    quitting = Some(now);
                } else {
                    break;
                }
            } else if let Some(action) = action
                && let Some(command) = app.collection_command(action)
                && let Some(worker) = worker.as_mut()
                && let Err(error) = worker.send(&command)
            {
                app.fail(crate::trf!(
                    "Could not send the collector command: {error}",
                    "Falha ao enviar comando ao coletor: {error}"
                ));
            }
        }
    }
    Ok(())
}

/// Own terminal mouse capture for the lifetime of the interactive session.
struct MouseCapture;

impl MouseCapture {
    /// Enable mouse input and return the guard responsible for restoring it.
    fn enable() -> Result<Self> {
        execute!(std::io::stdout(), EnableMouseCapture)?;
        Ok(Self)
    }
}

impl Drop for MouseCapture {
    /// Disable mouse capture when the session ends or unwinds.
    fn drop(&mut self) {
        let _ = execute!(std::io::stdout(), DisableMouseCapture);
    }
}
