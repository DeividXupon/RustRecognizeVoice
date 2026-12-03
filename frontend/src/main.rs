//! Launch the terminal application and restore terminal state when the session exits.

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
use interaction::{app, error_dialog::ErrorDialog, eyes, ui};
use panels::{calendar, ntfy, weather};

use anyhow::{Context, Result, bail};
use clap::CommandFactory;
use ratatui::crossterm::{
    SynchronizedUpdate,
    event::{
        self, DisableBracketedPaste, DisableMouseCapture, EnableBracketedPaste, EnableMouseCapture,
        Event, KeyCode, KeyEventKind, KeyModifiers, MouseButton, MouseEventKind,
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
    let starting = if args.demo {
        Ok(None)
    } else {
        worker::Worker::start(&args).map(Some)
    };
    let mut app = app::App::new(&args);
    let dashboard = dashboard::Dashboard::start(&args, &mut app);
    let mut worker = starting.unwrap_or_else(|error| {
        app.fail(format!("{error:#}"));
        None
    });

    let mut terminal = ratatui::try_init().context(crate::tr!(
        "Open Xupon in an interactive terminal",
        "Abra o programa em um terminal interativo"
    ))?;
    let result = (|| {
        execute!(std::io::stdout(), EnableMouseCapture)?;
        if app.answer_enabled {
            execute!(std::io::stdout(), EnableBracketedPaste)?;
        }
        run(&mut terminal, &mut app, &mut worker, &args, dashboard)
    })();
    if app.answer_enabled {
        let _ = execute!(std::io::stdout(), DisableBracketedPaste);
    }
    let _ = execute!(std::io::stdout(), DisableMouseCapture);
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
        app.tick(now);
        if quitting.is_none()
            && let Some(web) = dashboard.as_mut()
        {
            web.tick(args, app, worker, now);
        }
        if app.stopped {
            break;
        }
        if quitting.is_some_and(|start: Instant| now.duration_since(start) > Duration::from_secs(8))
        {
            bail!(
                "{}",
                crate::tr!(
                    "The audio process did not shut down. Check the dashboard.",
                    "O processo de áudio não concluiu o encerramento. Confira o painel."
                )
            );
        }
        if app.error {
            // Release the microphone after a watchdog timeout or protocol failure as well.
            if let Some(worker) = worker.take() {
                worker.fail();
            }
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
        let eyes_visible = show_eyes
            && !app.error
            && app.registration.is_empty()
            && !app.ntfy.as_ref().is_some_and(|panel| panel.visible);
        if !app.can_compose() {
            app.composer.focused = false;
        }
        let wait = if let Some(eyes) = eyes.as_mut().filter(|_| eyes_visible) {
            std::io::stdout().sync_update(|_| {
                terminal
                    .draw(|frame| {
                        eyes.draw(frame, app, now);
                        if let Some(dialog) = app.error_dialog.as_mut() {
                            dialog.draw(frame);
                        }
                    })
                    .map(|_| ())
            })??;
            eyes.frame_interval().saturating_sub(now.elapsed())
        } else {
            terminal.draw(|frame| {
                ui::draw(frame, app, now);
                if let Some(dialog) = app.error_dialog.as_mut() {
                    dialog.draw(frame);
                }
            })?;
            Duration::from_millis(50)
        };
        if event::poll(wait)? {
            let input = event::read()?;
            if quitting.is_some() || ErrorDialog::consume(&mut app.error_dialog, &input) {
                continue;
            }
            if !eyes_visible && !app.new_session_button.is_empty() {
                let new_session = match &input {
                    Event::Key(key) => {
                        key.kind == KeyEventKind::Press
                            && key.code == KeyCode::Char('n')
                            && key.modifiers == KeyModifiers::CONTROL
                    }
                    Event::Mouse(mouse) => {
                        mouse.kind == MouseEventKind::Down(MouseButton::Left)
                            && app
                                .new_session_button
                                .contains((mouse.column, mouse.row).into())
                    }
                    _ => false,
                };
                if new_session && let Some(worker) = worker.as_mut() {
                    worker.send(&worker::WorkerCommand::NewSession)?;
                    continue;
                }
            }
            let mut quit = false;
            match input {
                Event::Paste(text) if app.composer.focused => app.composer.insert(&text),
                Event::Key(key)
                    if !eyes_visible
                        && !app.transcript_area.is_empty()
                        && key.kind != KeyEventKind::Release
                        && (matches!(
                            key.code,
                            KeyCode::Up | KeyCode::Down | KeyCode::PageUp | KeyCode::PageDown
                        ) || (!app.composer.focused
                            && matches!(key.code, KeyCode::Home | KeyCode::End))) =>
                {
                    app.scroll_transcript(key.code);
                }
                Event::Mouse(mouse)
                    if !eyes_visible
                        && app
                            .transcript_area
                            .contains((mouse.column, mouse.row).into()) =>
                {
                    match mouse.kind {
                        MouseEventKind::ScrollUp => app.scroll_transcript(KeyCode::Up),
                        MouseEventKind::ScrollDown => app.scroll_transcript(KeyCode::Down),
                        _ => {}
                    }
                }
                Event::Key(key)
                    if app.error_dialog.is_none()
                        && app.composer.focused
                        && key.kind != KeyEventKind::Release
                        && !(key.code == KeyCode::Char('c')
                            && key.modifiers.contains(KeyModifiers::CONTROL)) =>
                {
                    match key.code {
                        KeyCode::Esc => app.composer.focused = false,
                        KeyCode::Enter if key.kind == KeyEventKind::Press => {
                            if app.text_ready
                                && let Some(text) = app.composer.message()
                                && let Some(worker) = worker.as_mut()
                            {
                                worker.send(&worker::WorkerCommand::SubmitText {
                                    text: text.to_owned(),
                                })?;
                                app.composer.clear();
                                app.reviewing_transcript = false;
                            }
                        }
                        _ => app.composer.edit(key),
                    }
                }
                Event::Resize(_, _) => {
                    if let Some(eyes) = eyes.as_mut() {
                        eyes.resize();
                    }
                }
                Event::Key(key) if key.kind == KeyEventKind::Press => match key.code {
                    KeyCode::Char('/') if !eyes_visible && app.can_compose() => {
                        app.composer.focused = true;
                    }
                    KeyCode::Tab if eye_mode => show_eyes = !show_eyes,
                    KeyCode::Char('q' | 'Q') => quit = true,
                    KeyCode::Char('c') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                        quit = true
                    }
                    KeyCode::Esc => {
                        quit = eyes_visible
                            || !(app.close_ntfy() || app.close_calendar() || app.close_weather());
                    }
                    KeyCode::Char('w' | 'W') => {
                        if app.weather.is_some() {
                            show_eyes = false;
                            app.close_ntfy();
                            app.close_calendar();
                        }
                        if let Some(panel) = app.weather.as_mut() {
                            panel.visible = true;
                        }
                    }
                    KeyCode::Char('n' | 'N') if !app.demo => {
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
                    KeyCode::Char('c' | 'C') if !app.demo => {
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
                    KeyCode::Char(key @ ('+' | '=' | '-' | '_')) if !app.text_only => {
                        if let Some(command) = app.adjust_threshold(matches!(key, '+' | '='))
                            && let Some(worker) = worker.as_mut()
                        {
                            worker.send(&command)?;
                        }
                    }
                    _ => {}
                },
                _ => {}
            }
            if quit {
                if let Some(worker) = worker.as_mut() {
                    app.detail = crate::tr!("Stopping audio…", "Encerrando áudio…").into();
                    worker.send(&worker::WorkerCommand::Shutdown)?;
                    quitting = Some(now);
                } else {
                    break;
                }
            }
        }
    }
    Ok(())
}
