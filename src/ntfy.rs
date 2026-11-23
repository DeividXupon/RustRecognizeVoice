use crate::ui::{AMBER, BACKGROUND, CYAN, GREEN, MUTED, PANEL, TEXT, line_at};
use crate::worker::ResearchPhase;
use qrcode::{QrCode, render::unicode::Dense1x2};
use ratatui::{
    Frame,
    layout::{Constraint, Layout, Margin, Rect},
    style::{Color, Style, Stylize},
    text::{Line, Span},
    widgets::{Block, Clear, Paragraph, Wrap},
};
use serde::Deserialize;

const APP_STORE: &str = "https://apps.apple.com/us/app/ntfy/id1625396347";
const PLAY_STORE: &str = "https://play.google.com/store/apps/details?id=io.heckel.ntfy";

#[derive(Debug, Deserialize)]
pub struct Person {
    pub id: String,
    pub name: String,
    pub topic: String,
    pub status: String,
    #[serde(default)]
    pub test_status: String,
    pub scheduled: String,
    pub can_confirm: bool,
}

#[derive(Debug, Deserialize)]
pub struct Report {
    pub server: String,
    pub selected: String,
    pub people: Vec<Person>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Origin {
    View(u64),
    Voice(u64),
}

pub struct Panel {
    pub visible: bool,
    pub origin: Origin,
    pub phase: ResearchPhase,
    pub message: String,
    pub data: Option<Report>,
    pub selected: usize,
    pub scroll: u16,
    android: bool,
    qr: String,
}

impl Panel {
    pub fn new(origin: Origin) -> Self {
        Self {
            visible: true,
            origin,
            phase: ResearchPhase::Searching,
            message: "Carregando configurações…".into(),
            data: None,
            selected: 0,
            scroll: 0,
            android: false,
            qr: qr(APP_STORE),
        }
    }
    pub fn update(&mut self, phase: ResearchPhase, message: String, data: Option<Report>) {
        self.phase = phase;
        self.message = message;
        if let Some(mut data) = data {
            data.people.retain(|p| p.id == data.selected);
            data.people.truncate(1);
            self.selected = data
                .people
                .iter()
                .position(|p| p.id == data.selected)
                .unwrap_or(self.selected)
                .min(data.people.len().saturating_sub(1));
            self.data = Some(data);
        }
    }
    pub fn person(&self) -> Option<&Person> {
        self.data.as_ref()?.people.get(self.selected)
    }
    pub fn phone(&mut self, android: bool) {
        if self.android != android {
            self.android = android;
            self.qr = qr(if android { PLAY_STORE } else { APP_STORE });
        }
    }
}

fn qr(url: &str) -> String {
    QrCode::new(url)
        .expect("URL fixa válida para QR")
        .render::<Dense1x2>()
        .quiet_zone(true)
        .build()
}

pub fn draw(frame: &mut Frame, panel: &Panel, app: &crate::app::App) {
    let screen = frame.area();
    frame.render_widget(Clear, screen);
    frame.render_widget(Block::new().bg(BACKGROUND).fg(TEXT), screen);
    let area = screen.inner(Margin::new(
        u16::from(screen.width >= 40),
        u16::from(screen.height >= 24),
    ));
    let [header, tabs, body, footer] = Layout::vertical([
        Constraint::Length(2),
        Constraint::Length(2),
        Constraint::Min(0),
        Constraint::Length(2),
    ])
    .areas(area);
    line_at(
        frame,
        Line::from(" NOTIFICAÇÕES  /  ntfy").fg(CYAN).bold(),
        header,
        0,
    );
    crate::ui::draw_audio_strip(frame, app, header);
    let mut names = vec![];
    if let Some(data) = &panel.data {
        for (index, p) in data.people.iter().enumerate() {
            names.push(Span::styled(
                format!(
                    "  {}{}  ",
                    if index == panel.selected { "● " } else { "" },
                    p.name
                ),
                Style::new()
                    .fg(if index == panel.selected { TEXT } else { MUTED })
                    .bg(if index == panel.selected {
                        Color::Rgb(44, 44, 44)
                    } else {
                        BACKGROUND
                    }),
            ));
        }
    }
    line_at(frame, Line::from(names), tabs, 0);
    let qr_width = panel.qr.lines().next().map_or(0, |s| s.chars().count()) as u16;
    let qr_height = panel.qr.lines().count() as u16;
    let show_qr = body.width >= qr_width + 40 && body.height >= qr_height + 3;
    let (details, download) = if show_qr {
        let [left, _, right] = Layout::horizontal([
            Constraint::Min(0),
            Constraint::Length(2),
            Constraint::Length(qr_width + 2),
        ])
        .areas(body);
        (left, Some(right))
    } else {
        (body, None)
    };
    frame.render_widget(Block::new().bg(PANEL), details);
    let inside = details.inner(Margin::new(1, 0));
    let mut lines = vec![];
    if let Some(p) = panel.person() {
        let (label, color) = match p.status.as_str() {
            "confirmed" => ("● Recebimento confirmado", GREEN),
            _ => ("○ Configure seu celular", MUTED),
        };
        lines.push(Line::from(label).fg(color).bold());
        lines.push(Line::from(""));
        lines.push(Line::from("SEU TÓPICO").fg(MUTED));
        lines.push(Line::from(p.topic.as_str()).fg(CYAN).bold());
        if let Some(data) = &panel.data {
            lines.push(Line::from(format!("Servidor: {}", data.server)).fg(MUTED));
        }
        lines.push(Line::from(""));
        lines.push(Line::from("1. Instale o ntfy e permita notificações."));
        lines.push(Line::from("2. Adicione o tópico com hífens e dígitos."));
        lines.push(Line::from("3. Pressione T para testar em 10 minutos."));
        lines.push(Line::from("4. Quando receber, pressione Enter."));
        if !p.scheduled.is_empty() {
            lines.push(Line::from(""));
            lines
                .push(Line::from(format!("Teste previsto: {} · São Paulo", p.scheduled)).fg(AMBER));
        }
        if p.status != "confirmed" && p.test_status == "scheduled" {
            lines.push(
                Line::from(if p.can_confirm {
                    "Já recebeu? Enter confirma o recebimento."
                } else {
                    "Aguarde o horário do teste. R atualiza o estado."
                })
                .fg(MUTED),
            );
        }
        if p.status == "confirmed" {
            lines.push(Line::from("Cadastro salvo. Não precisa configurar novamente.").fg(GREEN));
        }
    }
    if !show_qr {
        lines.push(Line::from(""));
        lines.push(Line::from("LOJA DO CELULAR · I iPhone / A Android").fg(MUTED));
        lines.push(Line::from(if panel.android { PLAY_STORE } else { APP_STORE }).fg(CYAN));
        lines.push(
            Line::from(format!(
                "QR completo: amplie para {} × {}.",
                qr_width + 42,
                qr_height + 11
            ))
            .fg(MUTED),
        );
    }
    if !panel.message.is_empty() {
        lines.push(Line::from(""));
        lines.push(
            Line::from(panel.message.as_str()).fg(if panel.phase == ResearchPhase::Error {
                AMBER
            } else {
                MUTED
            }),
        );
    }
    lines.push(Line::from(""));
    lines.push(Line::from("Não entendeu? Pergunte ao Xupon. Configure o celular para receber minhas atualizações.").fg(MUTED));
    let text = Paragraph::new(lines).wrap(Wrap { trim: false });
    let max_scroll = text
        .line_count(inside.width)
        .saturating_sub(inside.height as usize)
        .min(u16::MAX as usize) as u16;
    frame.render_widget(text.scroll((panel.scroll.min(max_scroll), 0)), inside);
    if let Some(download) = download {
        frame.render_widget(Block::new().bg(Color::Rgb(33, 33, 33)), download);
        line_at(
            frame,
            Line::from(if panel.android {
                "GOOGLE PLAY · Android"
            } else {
                "APP STORE · iPhone"
            })
            .fg(TEXT)
            .bold(),
            download,
            0,
        );
        let qr_area = Rect::new(download.x + 1, download.y + 2, qr_width, qr_height);
        frame.render_widget(
            Paragraph::new(panel.qr.as_str())
                .fg(Color::Black)
                .bg(Color::White),
            qr_area,
        );
        line_at(
            frame,
            Line::from("Aponte a câmera do celular").fg(MUTED),
            download,
            qr_height + 2,
        );
    }
    line_at(
        frame,
        Line::from(if area.width >= 76 {
            " T teste   Enter recebi   R atualizar   I/A celular"
        } else {
            " T teste · Enter recebi · R atualiza"
        })
        .fg(TEXT),
        footer,
        0,
    );
    line_at(
        frame,
        Line::from(" Esc voltar · ↑↓ rolar · I iPhone / A Android").fg(MUTED),
        footer,
        1,
    );
}

#[cfg(test)]
pub(crate) fn fixture() -> Report {
    serde_json::from_value(serde_json::json!({
        "server":"https://ntfy.sh", "selected":"deivid", "people":[
            {"id":"deivid","name":"Deivid","topic":"xupon-deivid-123456","status":"not_configured",
             "test_status":"scheduled","scheduled":"23/11 às 12:10","can_confirm":false}]
    }))
    .unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{app::App, cli::Args, worker::WorkerEvent};
    use clap::Parser;
    use ratatui::{Terminal, backend::TestBackend};
    use std::time::Instant;

    fn app() -> App {
        App::new(&Args::parse_from(["xupon"]))
    }

    #[test]
    fn closed_panel_stays_closed_and_stale_requests_do_not_replace_current_profile() {
        let mut app = app();
        app.ntfy_action("view");
        app.handle(
            WorkerEvent::NtfyView {
                request: 1,
                phase: ResearchPhase::Done,
                message: String::new(),
                data: Some(fixture()),
            },
            Instant::now(),
        );
        assert!(app.close_ntfy());
        app.handle(
            WorkerEvent::NtfyView {
                request: 1,
                phase: ResearchPhase::Done,
                message: "atualizado".into(),
                data: Some(fixture()),
            },
            Instant::now(),
        );
        assert!(!app.ntfy.as_ref().unwrap().visible);
        app.ntfy_action("view");
        app.handle(
            WorkerEvent::NtfyView {
                request: 1,
                phase: ResearchPhase::Done,
                message: "antigo".into(),
                data: Some(fixture()),
            },
            Instant::now(),
        );
        assert_eq!(app.ntfy.as_ref().unwrap().phase, ResearchPhase::Searching);
        assert!(app.ntfy_action("test").is_none());
    }

    #[test]
    fn unrelated_profiles_are_dropped_and_a_new_turn_clears_previous_identity() {
        let mut app = app();
        let mut report = fixture();
        report.people.push(Person {
            id: "jessica".into(),
            name: "Jessica".into(),
            topic: "xupon-jessica-654321".into(),
            status: "not_configured".into(),
            test_status: String::new(),
            scheduled: String::new(),
            can_confirm: false,
        });
        let mut panel = Panel::new(Origin::View(1));
        panel.update(ResearchPhase::Done, String::new(), Some(report));
        assert_eq!(panel.data.as_ref().unwrap().people.len(), 1);
        assert_eq!(panel.person().unwrap().id, "deivid");
        app.ntfy = Some(panel);
        app.streaming = true;
        app.handle(
            WorkerEvent::TurnStarted {
                id: 1,
                trigger: "wake".into(),
            },
            Instant::now(),
        );
        assert!(app.ntfy.is_none());
        let Some(crate::worker::WorkerCommand::NtfySettings { person_id, .. }) =
            app.ntfy_action("view")
        else {
            panic!("comando ausente")
        };
        assert!(person_id.is_empty());
    }

    #[test]
    fn responsive_panel_keeps_topic_audio_and_exit_visible_and_qr_whole() {
        for (width, height) in [(24, 10), (36, 16), (80, 24), (120, 36)] {
            for android in [false, true] {
                let mut app = app();
                let mut panel = Panel::new(Origin::View(1));
                panel.update(ResearchPhase::Done, String::new(), Some(fixture()));
                panel.phone(android);
                app.ntfy = Some(panel);
                let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
                terminal
                    .draw(|frame| {
                        crate::ui::draw(frame, &mut app, Instant::now());
                    })
                    .unwrap();
                let buffer = terminal.backend().buffer();
                let text = buffer
                    .content()
                    .iter()
                    .map(|c| c.symbol())
                    .collect::<String>();
                assert!(text.contains("Esc voltar"));
                if height >= 16 {
                    assert!(text.contains("xupon-deivid-123456"));
                    assert!(!text.contains("Jessica"));
                }
                if width == 120 {
                    assert!(text.contains("Aponte a câmera"));
                    let panel = app.ntfy.as_ref().unwrap();
                    let expected = panel.qr.chars().filter(|c| *c != '\n').count();
                    let actual = buffer
                        .content()
                        .iter()
                        .filter(|c| c.bg == Color::White)
                        .count();
                    assert_eq!(actual, expected, "QR nunca pode ser cortado");
                    // Artefato opcional para validar leitura com um decoder independente.
                    if let Ok(path) = std::env::var("XUPON_QR_PREVIEW") {
                        let rows: Vec<Vec<_>> = (0..height)
                            .map(|y| {
                                (0..width)
                                    .filter_map(|x| {
                                        let c = &buffer[(x, y)];
                                        (c.bg == Color::White).then_some(c.symbol())
                                    })
                                    .collect()
                            })
                            .filter(|r: &Vec<_>| !r.is_empty())
                            .collect();
                        let w = rows[0].len();
                        let h = rows.len() * 2;
                        let mut pixels = format!("P5\n{} {}\n255\n", w * 8, h * 8).into_bytes();
                        for row in rows {
                            for half in 0..2 {
                                for _ in 0..8 {
                                    for cell in &row {
                                        let dark = *cell == "█"
                                            || (half == 0 && *cell == "▀")
                                            || (half == 1 && *cell == "▄");
                                        pixels.extend(std::iter::repeat_n(
                                            if dark { 0 } else { 255 },
                                            8,
                                        ));
                                    }
                                }
                            }
                        }
                        std::fs::write(
                            format!("{path}-{}.pgm", if android { "android" } else { "iphone" }),
                            pixels,
                        )
                        .unwrap();
                    }
                }
            }
        }
    }
}
