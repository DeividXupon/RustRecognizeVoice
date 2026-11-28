//! Present a selected household subscription, test status and device setup instructions.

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

/// Notification topic and confirmation state as reported for the selected person.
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

/// The server, selection and person data returned by the worker.
#[derive(Debug, Deserialize)]
pub struct Report {
    pub server: String,
    pub selected: String,
    pub people: Vec<Person>,
}

/// Track whether voice or keyboard initiated the settings view.
#[derive(Debug, PartialEq, Eq)]
pub enum Origin {
    View(u64),
    Voice(u64),
}

/// Keep current notification data, request state and the selected phone platform.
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
    /// Initialize the notification panel for its originating view.
    pub fn new(origin: Origin) -> Self {
        Self {
            visible: true,
            origin,
            phase: ResearchPhase::Searching,
            message: crate::tr!("Loading settings…", "Carregando configurações…").into(),
            data: None,
            selected: 0,
            scroll: 0,
            android: false,
            qr: qr(APP_STORE),
        }
    }
    /// Apply a worker report and its phase to the displayed subscription.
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
    /// Resolve the selected person from the most recent report.
    pub fn person(&self) -> Option<&Person> {
        self.data.as_ref()?.people.get(self.selected)
    }
    /// Select the mobile platform used for the installation instructions.
    pub fn phone(&mut self, android: bool) {
        if self.android != android {
            self.android = android;
            self.qr = qr(if android { PLAY_STORE } else { APP_STORE });
        }
    }
}

/// Render the destination URL as a terminal-friendly QR code.
fn qr(url: &str) -> String {
    QrCode::new(url)
        .expect(crate::tr!(
            "valid QR destination",
            "URL fixa válida para QR"
        ))
        .render::<Dense1x2>()
        .quiet_zone(true)
        .build()
}

/// Display subscription steps and controls appropriate for the current test state.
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
        Line::from(crate::tr!(
            " NOTIFICATIONS  /  ntfy",
            " NOTIFICAÇÕES  /  ntfy"
        ))
        .fg(CYAN)
        .bold(),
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
            "confirmed" => (
                crate::tr!("● Delivery confirmed", "● Recebimento confirmado"),
                GREEN,
            ),
            _ => (
                crate::tr!("○ Set up your phone", "○ Configure seu celular"),
                MUTED,
            ),
        };
        lines.push(Line::from(label).fg(color).bold());
        lines.push(Line::from(""));
        lines.push(Line::from(crate::tr!("YOUR TOPIC", "SEU TÓPICO")).fg(MUTED));
        lines.push(Line::from(p.topic.as_str()).fg(CYAN).bold());
        if let Some(data) = &panel.data {
            lines
                .push(Line::from(crate::trf!("Server: {}", "Servidor: {}", data.server)).fg(MUTED));
        }
        lines.push(Line::from(""));
        lines.push(Line::from(crate::tr!(
            "1. Install ntfy and allow notifications.",
            "1. Instale o ntfy e permita notificações."
        )));
        lines.push(Line::from(crate::tr!(
            "2. Add the topic, including hyphens and digits.",
            "2. Adicione o tópico com hífens e dígitos."
        )));
        lines.push(Line::from(crate::tr!(
            "3. Press T for a test in 10 minutes.",
            "3. Pressione T para testar em 10 minutos."
        )));
        lines.push(Line::from(crate::tr!(
            "4. Press Enter once it arrives.",
            "4. Quando receber, pressione Enter."
        )));
        if !p.scheduled.is_empty() {
            lines.push(Line::from(""));
            lines.push(
                Line::from(crate::trf!(
                    "Scheduled test: {}",
                    "Teste previsto: {}",
                    p.scheduled
                ))
                .fg(AMBER),
            );
        }
        if p.status != "confirmed" && p.test_status == "scheduled" {
            lines.push(
                Line::from(if p.can_confirm {
                    crate::tr!(
                        "Received it? Press Enter to confirm.",
                        "Já recebeu? Enter confirma o recebimento."
                    )
                } else {
                    crate::tr!(
                        "Wait for the test. Press R to refresh.",
                        "Aguarde o horário do teste. R atualiza o estado."
                    )
                })
                .fg(MUTED),
            );
        }
        if p.status == "confirmed" {
            lines.push(
                Line::from(crate::tr!(
                    "Setup complete. Your settings are saved.",
                    "Cadastro salvo. Não precisa configurar novamente."
                ))
                .fg(GREEN),
            );
        }
    }
    if !show_qr {
        lines.push(Line::from(""));
        lines.push(
            Line::from(crate::tr!(
                "APP STORE · I iPhone / A Android",
                "LOJA DO CELULAR · I iPhone / A Android"
            ))
            .fg(MUTED),
        );
        lines.push(Line::from(if panel.android { PLAY_STORE } else { APP_STORE }).fg(CYAN));
        lines.push(
            Line::from(crate::trf!(
                "Resize to {} × {} to see the full QR code.",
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
    lines.push(
        Line::from(crate::tr!(
            "Ask Xupon for help setting up phone notifications.",
            "Não entendeu? Pergunte ao Xupon. Configure o celular para receber minhas atualizações."
        ))
        .fg(MUTED),
    );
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
            Line::from(crate::tr!(
                "Scan with your phone camera",
                "Aponte a câmera do celular"
            ))
            .fg(MUTED),
            download,
            qr_height + 2,
        );
    }
    line_at(
        frame,
        Line::from(if area.width >= 76 {
            crate::tr!(
                " T test   Enter confirm   R refresh   I/A phone",
                " T teste   Enter recebi   R atualizar   I/A celular"
            )
        } else {
            crate::tr!(
                " T test · Enter confirm · R refresh",
                " T teste · Enter recebi · R atualiza"
            )
        })
        .fg(TEXT),
        footer,
        0,
    );
    line_at(
        frame,
        Line::from(crate::tr!(
            " Esc back · ↑↓ scroll · I iPhone / A Android",
            " Esc voltar · ↑↓ rolar · I iPhone / A Android"
        ))
        .fg(MUTED),
        footer,
        1,
    );
}

/// Provide an isolated notification report for terminal rendering tests.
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
mod tests;
