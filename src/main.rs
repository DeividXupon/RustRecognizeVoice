mod app;
mod calendar;
mod cli;
mod collection;
mod collection_ui;
mod detection;
mod ntfy;
mod ui;
mod weather;
mod worker;

use anyhow::{Context, Result, bail};
use clap::Parser;
use collection::{Action, HitMap};
use ratatui::crossterm::{
    event::{
        self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode, KeyEventKind, KeyModifiers,
        MouseButton, MouseEventKind,
    },
    execute,
};
use std::time::{Duration, Instant};

fn main() -> Result<()> {
    let args = cli::Args::parse();
    if args.list_devices {
        return worker::list_devices(&args);
    }
    let mut app = app::App::new(&args);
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

    let mut terminal = ratatui::try_init().context("Abra o programa em um terminal interativo")?;
    let result = run(&mut terminal, &mut app, &mut worker);
    ratatui::restore();
    // Drop encerra e recolhe o processo: o microfone não continua aberto após sair.
    drop(worker);
    result
}

fn run(
    terminal: &mut ratatui::DefaultTerminal,
    app: &mut app::App,
    worker: &mut Option<worker::Worker>,
) -> Result<()> {
    let _mouse = if app.collection.is_some() {
        Some(MouseCapture::enable()?)
    } else {
        None
    };
    let mut quitting = None;
    loop {
        let now = Instant::now();
        if let Some(worker) = worker.as_ref() {
            // Um limite mantém o teclado responsivo mesmo se o produtor se acelerar.
            for message in worker.events.try_iter().take(64) {
                app.handle(message, now);
            }
        }
        if let Some(command) = app.take_speech_command()
            && let Some(worker) = worker.as_mut()
            && let Err(error) = worker.send(&command)
        {
            app.fail(format!("Falha ao iniciar a captura do comando: {error}"));
        }
        if quitting.is_none()
            && let Some(command) = app.collection.as_mut().and_then(|c| c.saved_playback())
            && let Some(worker) = worker.as_mut()
            && let Err(error) = worker.send(&command)
        {
            app.fail(format!("Falha ao enviar reprodução ao coletor: {error}"));
        }
        app.tick(now);
        if app.stopped {
            if app.collection.as_ref().is_some_and(|c| c.notice_error) {
                bail!("{}", app.detail);
            }
            break;
        }
        if quitting.is_some_and(|start: Instant| now.duration_since(start) > Duration::from_secs(8))
        {
            bail!("O processo de áudio não concluiu o encerramento. Confira logs/worker.log.");
        }
        if app.error {
            // Também libera o microfone quando o watchdog ou o protocolo falhar.
            worker.take();
        }
        if let Some(reason) = app.take_waiting_beep(now)
            && let Some(worker) = worker.as_mut()
            && let Err(error) = worker.send(&worker::WorkerCommand::WaitingChime {
                id: app.detections,
                reason,
            })
        {
            app.detail = format!("Não foi possível tocar o aviso sonoro: {error}");
        }
        let mut hits = HitMap::default();
        terminal.draw(|frame| hits = ui::draw(frame, app, now))?;
        if event::poll(Duration::from_millis(50))? {
            let input = event::read()?;
            if quitting.is_some() {
                continue;
            }
            let mut quit = false;
            let mut action = None;
            match input {
                Event::Key(key) if key.kind == KeyEventKind::Press => match key.code {
                    KeyCode::Char('q') => quit = true,
                    KeyCode::Char('c') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                        quit = true
                    }
                    KeyCode::Esc => {
                        if app.close_ntfy() || app.close_calendar() || app.close_weather() {
                            // Fecha somente a sobreposição; microfone e voz continuam.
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
                            app.close_ntfy();
                            app.close_calendar();
                        }
                        if let Some(panel) = app.weather.as_mut() {
                            panel.visible = true;
                        }
                    }
                    KeyCode::Char('n' | 'N') if app.collection.is_none() && !app.demo => {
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
                        if app.ntfy.as_ref().is_some_and(|p| p.visible) =>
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
                        if app.calendar.as_ref().is_some_and(|p| p.visible) =>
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
                    KeyCode::Char('+' | '=') if app.collection.is_none() => {
                        app.adjust_threshold(true)
                    }
                    KeyCode::Char('-' | '_') if app.collection.is_none() => {
                        app.adjust_threshold(false)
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
                        "Finalizando e salvando a gravação…"
                    } else {
                        "Encerrando áudio…"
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
                app.fail(format!("Falha ao enviar comando ao coletor: {error}"));
            }
        }
    }
    Ok(())
}

struct MouseCapture;

impl MouseCapture {
    fn enable() -> Result<Self> {
        execute!(std::io::stdout(), EnableMouseCapture)?;
        Ok(Self)
    }
}

impl Drop for MouseCapture {
    fn drop(&mut self) {
        let _ = execute!(std::io::stdout(), DisableMouseCapture);
    }
}
