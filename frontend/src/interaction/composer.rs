//! Edit and render the terminal's single-line message draft.

use super::ui::{BACKGROUND, CYAN, MUTED, PANEL, TEXT, line_at};
use ratatui::{
    Frame,
    crossterm::event::{KeyCode, KeyEvent, KeyModifiers},
    layout::Rect,
    style::Stylize,
    text::Line,
    widgets::{Block, Paragraph},
};

// The worker validates the same wire limit in UTF-8 bytes.
const MAX_BYTES: usize = 4096;

/// A message draft with a cursor at a UTF-8 character boundary.
#[derive(Default)]
pub(crate) struct Composer {
    pub focused: bool,
    text: String,
    cursor: usize,
}

impl Composer {
    /// Start with an empty draft and select whether typing has focus.
    pub fn new(focused: bool) -> Self {
        Self {
            focused,
            ..Self::default()
        }
    }

    /// Apply editing keys without forwarding them to dashboard shortcuts.
    pub fn edit(&mut self, key: KeyEvent) {
        let previous = self.text[..self.cursor]
            .char_indices()
            .next_back()
            .map_or(self.cursor, |(index, _)| index);
        let next = self.cursor
            + self.text[self.cursor..]
                .chars()
                .next()
                .map_or(0, char::len_utf8);
        match key.code {
            KeyCode::Left => self.cursor = previous,
            KeyCode::Right => self.cursor = next,
            KeyCode::Home => self.cursor = 0,
            KeyCode::End => self.cursor = self.text.len(),
            KeyCode::Backspace => {
                self.text.drain(previous..self.cursor);
                self.cursor = previous;
            }
            KeyCode::Delete => {
                self.text.drain(self.cursor..next);
            }
            KeyCode::Char(character)
                if !key
                    .modifiers
                    .intersects(KeyModifiers::CONTROL | KeyModifiers::ALT) =>
            {
                self.insert(character.encode_utf8(&mut [0; 4]));
            }
            _ => {}
        }
    }

    /// Insert pasted text as a single line, bounded by the protocol limit.
    pub fn insert(&mut self, text: &str) {
        for character in text.chars() {
            let character = match character {
                '\r' | '\n' | '\t' => ' ',
                control if control.is_control() => continue,
                character => character,
            };
            if self.text.len() + character.len_utf8() > MAX_BYTES {
                break;
            }
            self.text.insert(self.cursor, character);
            self.cursor += character.len_utf8();
        }
    }

    /// Return the trimmed draft only when it contains a message.
    pub fn message(&self) -> Option<&str> {
        let text = self.text.trim();
        (!text.is_empty()).then_some(text)
    }

    /// Clear the draft after the worker accepts the command on its input pipe.
    pub fn clear(&mut self) {
        self.text.clear();
        self.cursor = 0;
    }

    /// Paint the composer and return the active new-session button's hit area.
    pub fn draw(&self, frame: &mut Frame, area: Rect, ready: bool) -> Rect {
        if area.height < 2 || area.width < 4 {
            return Rect::ZERO;
        }
        frame.render_widget(Block::new().bg(PANEL), area);
        let area = Rect::new(area.x + 1, area.y, area.width - 2, area.height);
        let (label, compact_label) = if self.focused && ready {
            (
                crate::tr!(
                    "MESSAGE · Enter send · Esc back",
                    "MENSAGEM · Enter envia · Esc volta"
                ),
                crate::tr!("Enter send", "Enter envia"),
            )
        } else if self.focused {
            (
                crate::tr!("MESSAGE · Esc back", "MENSAGEM · Esc volta"),
                crate::tr!("Esc back", "Esc volta"),
            )
        } else {
            (
                crate::tr!("MESSAGE · / to type", "MENSAGEM · / para digitar"),
                crate::tr!("/ to type", "/ para digitar"),
            )
        };
        let action = Line::from(if area.width >= 64 {
            crate::tr!(" New session · Ctrl+N ", " Nova sessão · Ctrl+N ")
        } else {
            crate::tr!(" New session ", " Nova sessão ")
        });
        let (header, button) = if ready && usize::from(area.width) > action.width() {
            let width = action.width() as u16;
            let button = Rect::new(area.right() - width, area.y, width, 1);
            line_at(frame, action.bg(CYAN).fg(BACKGROUND).bold(), button, 0);
            (Rect::new(area.x, area.y, area.width - width - 1, 1), button)
        } else {
            (area, Rect::ZERO)
        };
        let label = if Line::from(label).width() > usize::from(header.width) {
            compact_label
        } else {
            label
        };
        line_at(
            frame,
            Line::from(label).fg(if self.focused { CYAN } else { MUTED }),
            header,
            0,
        );
        let input = Rect::new(area.x, area.y + 1, area.width, 1);
        let cursor = Line::from(&self.text[..self.cursor]).width();
        let offset = cursor.saturating_sub(usize::from(input.width - 1)) as u16;
        if self.text.is_empty() && !self.focused {
            frame.render_widget(
                Paragraph::new(crate::tr!("Write to Xupon…", "Escreva para o Xupon…")).fg(MUTED),
                input,
            );
        } else {
            frame.render_widget(
                Paragraph::new(self.text.as_str())
                    .fg(TEXT)
                    .scroll((0, offset)),
                input,
            );
        }
        if self.focused {
            frame.set_cursor_position((input.x + (cursor as u16 - offset), input.y));
        }
        button
    }
}
