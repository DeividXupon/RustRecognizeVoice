//! Render and dismiss problem details above either terminal view.

use super::ui::{MUTED, PANEL, RED, TEXT};
use ratatui::{
    Frame,
    crossterm::event::{Event, KeyCode, KeyEventKind, KeyModifiers},
    layout::Rect,
    style::{Style, Stylize},
    widgets::{Block, Clear, Padding, Paragraph, Wrap},
};

/// One bounded error message and its vertical position in the dialog.
pub struct ErrorDialog {
    message: String,
    scroll: u16,
}

impl ErrorDialog {
    /// Remove terminal control characters and ignore errors without an available explanation.
    pub fn new(message: &str) -> Option<Self> {
        let message: String = message
            .trim()
            .chars()
            .filter(|&character| character == '\n' || !character.is_control())
            .take(2048)
            .collect();
        (!message.trim().is_empty()).then_some(Self { message, scroll: 0 })
    }

    /// Consume input while the dialog is visible, preserving resize and normal exit keys.
    pub fn consume(dialog: &mut Option<Self>, input: &Event) -> bool {
        let Some(open) = dialog.as_mut() else {
            return false;
        };
        match input {
            Event::Resize(..) => return false,
            Event::Key(key) => {
                if matches!(key.code, KeyCode::Char('q' | 'Q'))
                    || (key.code == KeyCode::Char('c')
                        && key.modifiers.contains(KeyModifiers::CONTROL))
                {
                    return false;
                }
                if key.kind != KeyEventKind::Release {
                    match key.code {
                        KeyCode::Enter | KeyCode::Esc if key.kind == KeyEventKind::Press => {
                            *dialog = None;
                        }
                        KeyCode::Up => open.scroll = open.scroll.saturating_sub(1),
                        KeyCode::Down => open.scroll = open.scroll.saturating_add(1),
                        KeyCode::PageUp => open.scroll = open.scroll.saturating_sub(5),
                        KeyCode::PageDown => open.scroll = open.scroll.saturating_add(5),
                        _ => {}
                    }
                }
            }
            _ => {}
        }
        true
    }

    /// Center the modal and keep the dismissal hint accessible while long reasons scroll.
    pub fn draw(&mut self, frame: &mut Frame) {
        let screen = frame.area();
        let width = screen.width.saturating_sub(2).min(70);
        if width < 5 || screen.height < 3 {
            return;
        }
        let body = Paragraph::new(self.message.as_str()).wrap(Wrap { trim: true });
        let lines = body.line_count(width - 4) as u16;
        let height = (lines + 2).min(screen.height);
        let panel = Rect::new(
            screen.x + (screen.width - width) / 2,
            screen.y + (screen.height - height) / 2,
            width,
            height,
        );
        self.scroll = self.scroll.min(lines.saturating_sub(height - 2));
        let border = Block::bordered()
            .title_top(
                crate::tr!(" Error details ", " Detalhes do erro ")
                    .fg(RED)
                    .bold(),
            )
            .title_bottom(
                crate::tr!(" Enter / Esc to close ", " Enter / Esc para fechar ").fg(MUTED),
            )
            .padding(Padding::horizontal(1))
            .bg(PANEL)
            .border_style(Style::new().fg(RED));
        frame.render_widget(Clear, panel);
        frame.render_widget(body.fg(TEXT).scroll((self.scroll, 0)).block(border), panel);
    }
}
