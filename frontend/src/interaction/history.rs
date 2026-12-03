//! Retain finalized terminal turns and render only the archived turns in view.

use super::ui::{AMBER, CYAN, MUTED, RED, TEXT};
use crate::worker::{AnswerPhase, ResearchSource};
use ratatui::{
    Frame,
    layout::Rect,
    style::{Color, Stylize},
    text::Line,
    widgets::{Paragraph, Wrap},
};

/// The accepted input and visible reply from a superseded turn.
pub(crate) struct TranscriptTurn {
    pub question: String,
    pub answer: String,
    pub answer_phase: AnswerPhase,
    pub answer_message: String,
    pub research_message: String,
    pub sources: Vec<ResearchSource>,
}

impl TranscriptTurn {
    /// Lay out the exchange and preserve any sources or failure explanations it displayed.
    fn paragraph(&self) -> Paragraph<'_> {
        let mut lines = vec![Line::from(crate::tr!("YOU", "VOCÊ")).fg(MUTED).bold()];
        push_text(&mut lines, &self.question, TEXT);
        if self.answer_phase != AnswerPhase::Idle {
            let (label, color) = if self.answer_phase == AnswerPhase::Error {
                (
                    crate::tr!("REPLY UNAVAILABLE", "RESPOSTA INDISPONÍVEL"),
                    RED,
                )
            } else {
                ("XUPON", TEXT)
            };
            lines.push(Line::default());
            lines.push(Line::from(label).fg(color).bold());
            push_text(&mut lines, &self.answer, color);
            push_text(&mut lines, &self.answer_message, color);
            if self.answer_phase == AnswerPhase::Generating {
                lines.push(
                    Line::from(crate::tr!("Reply interrupted", "Resposta interrompida")).fg(AMBER),
                );
            }
            push_text(&mut lines, &self.research_message, MUTED);
            push_sources(&mut lines, &self.sources);
        }
        lines.push(Line::default());
        Paragraph::new(lines).wrap(Wrap { trim: true })
    }
}

/// Store width-dependent row boundaries so drawing a frame need only lay out visible turns.
#[derive(Default)]
pub(crate) struct TranscriptHistory {
    turns: Vec<TranscriptTurn>,
    ends: Vec<usize>,
    width: u16,
}

impl TranscriptHistory {
    /// Save an accepted turn until the terminal exits.
    pub fn push(&mut self, turn: TranscriptTurn) {
        self.turns.push(turn);
    }

    /// Count wrapped rows, reusing the previous layout until the width changes.
    pub fn rows(&mut self, width: u16) -> usize {
        if width != self.width {
            self.ends.clear();
            self.width = width;
        }
        let mut end = self.ends.last().copied().unwrap_or(0);
        for turn in &self.turns[self.ends.len()..] {
            end += turn.paragraph().line_count(width);
            self.ends.push(end);
        }
        end
    }

    /// Paint the archived rows at or below the scroll position and return the live area.
    pub fn draw(&self, frame: &mut Frame, mut area: Rect, mut offset: usize) -> Rect {
        let first = self.ends.partition_point(|&end| end <= offset);
        let mut start = first.checked_sub(1).map_or(0, |index| self.ends[index]);
        for (turn, &end) in self.turns[first..].iter().zip(&self.ends[first..]) {
            if area.height == 0 {
                break;
            }
            let height = (end - offset).min(usize::from(area.height)) as u16;
            frame.render_widget(
                turn.paragraph().scroll((scroll_rows(offset - start), 0)),
                Rect { height, ..area },
            );
            area.y += height;
            area.height -= height;
            start = end;
            offset = end;
        }
        area
    }
}

/// Convert a position within a single paragraph to Ratatui's row offset.
pub(super) fn scroll_rows(row: usize) -> u16 {
    u16::try_from(row).unwrap_or(u16::MAX)
}

/// Append multiline content without creating an empty row for a missing message.
fn push_text<'a>(lines: &mut Vec<Line<'a>>, text: &'a str, color: Color) {
    lines.extend(text.lines().map(|line| Line::from(line).fg(color)));
}

/// Share the same citation labels and links across live and archived answers.
pub(super) fn push_sources<'a>(lines: &mut Vec<Line<'a>>, sources: &'a [ResearchSource]) {
    if sources.is_empty() {
        return;
    }
    lines.push(Line::default());
    lines.push(Line::from(crate::tr!("SOURCES", "FONTES")).fg(MUTED).bold());
    for source in sources {
        push_text(lines, &source.title, MUTED);
        push_text(lines, &source.url, CYAN);
    }
}
