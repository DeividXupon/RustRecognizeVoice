//! Present short reply captions against the audio playhead in the eyes view.

use crate::{
    app::App,
    worker::{AnswerPhase, ReplyTiming},
};
use ratatui::{
    Frame,
    buffer::Buffer,
    layout::Rect,
    style::{Color, Style},
    text::Span,
};
use std::time::{Duration, Instant};

use super::{lerp, motion::smooth};

const WORDS_PER_CAPTION: usize = 15;
const STREAM_WORD_MS: u64 = 350;
const MIN_TRANSITION_MS: u64 = 45;
const MAX_TRANSITION_MS: u64 = 400;
const SLIDE_COLUMNS: f32 = 6.;
const DUST: [&str; 7] = ["⠈", "⠐", "⠂", "⡀", "·", "⠄", "⢀"];

/// Keep the current word window and the positions needed to animate its previous words.
#[derive(Default)]
pub(super) struct Captions {
    turn: u64,
    end_word: usize,
    word_started_ms: u64,
    measured_anchor: Option<(u64, usize)>,
    current: String,
    transition: Option<Transition>,
}

/// Time one outgoing dissolve and incoming reassembly against the word cadence.
struct Transition {
    started: Instant,
    duration: Duration,
    previous_first: usize,
    previous: String,
}

/// Position one word within the caption area before applying any animation.
#[derive(Clone, Copy)]
struct CaptionWord<'a> {
    text: &'a str,
    x: i32,
    row: u16,
}

impl Captions {
    /// Update from the active voice playback, then draw above the eyes and below the wake bar.
    pub(super) fn draw(&mut self, frame: &mut Frame, app: &App, now: Instant) {
        self.update(
            app.detections,
            &app.answer_text,
            app.answer_phase == AnswerPhase::Done,
            app.reply_timing,
            now,
        );
        let area = frame.area();
        if area.height < 5 || area.width < 6 || self.current.is_empty() {
            return;
        }
        let caption = Rect::new(
            area.x,
            area.y + 2,
            area.width,
            (area.height / 6).clamp(1, 3),
        );
        self.paint(frame.buffer_mut(), caption, now);
    }

    /// Use the measured duration when available and a provisional cadence while audio is streaming.
    fn update(
        &mut self,
        turn: u64,
        text: &str,
        complete: bool,
        timing: Option<ReplyTiming>,
        now: Instant,
    ) {
        if self.turn != turn || timing.is_none() {
            *self = Self {
                turn,
                ..Self::default()
            };
        }
        let Some(timing) = timing else {
            return;
        };
        let words: Vec<_> = text.split_whitespace().collect();
        let duration = timing
            .duration_ms
            .filter(|duration| complete && *duration > 0 && !words.is_empty());
        let (position, word_ms, available) = match duration {
            Some(duration) => {
                let (position, word_ms) =
                    self.measured_beat(timing.played_ms, duration, words.len());
                (position, word_ms, words.len())
            }
            None => (
                (timing.played_ms / STREAM_WORD_MS)
                    .try_into()
                    .unwrap_or(usize::MAX),
                STREAM_WORD_MS,
                // The last word can be incomplete or still ahead of the provisional clock.
                words.len().saturating_sub(1),
            ),
        };
        // End the window at the audible word and keep it from rewinding on a timing revision.
        let end = position.saturating_add(1).max(self.end_word).min(available);
        if end != self.end_word {
            self.transition = None;
            self.word_started_ms = timing.played_ms;
        }
        // Late reports can skip word boundaries. Resume at the playhead and animate single steps.
        if self.end_word > 0 && end == self.end_word + 1 {
            let mut transition_ms =
                (word_ms.saturating_mul(9) / 10).clamp(MIN_TRANSITION_MS, MAX_TRANSITION_MS);
            if let Some(duration) = duration.filter(|_| end == available) {
                // Leave time for the assembled last word to be read before playback clears it.
                transition_ms = transition_ms.min(duration.saturating_sub(timing.played_ms) / 2);
            }
            if transition_ms >= MIN_TRANSITION_MS {
                self.transition = Some(Transition {
                    started: now,
                    duration: Duration::from_millis(transition_ms),
                    previous_first: self.end_word.saturating_sub(WORDS_PER_CAPTION),
                    previous: std::mem::take(&mut self.current),
                });
            }
        }
        self.end_word = end;
        self.current = words[end.saturating_sub(WORDS_PER_CAPTION)..end].join(" ");
    }

    /// Spread remaining word starts evenly from the last provisional beat to the final beat.
    fn measured_beat(&mut self, played_ms: u64, duration_ms: u64, words: usize) -> (usize, u64) {
        let last_word = words - 1;
        let final_start_ms =
            (u128::from(duration_ms) * last_word as u128).div_ceil(words as u128) as u64;
        if played_ms >= final_start_ms {
            return (last_word, duration_ms - final_start_ms);
        }
        let (anchor_ms, anchor_word) = *self.measured_anchor.get_or_insert((
            self.word_started_ms.min(played_ms),
            self.end_word.saturating_sub(1),
        ));
        let anchor_ms = anchor_ms.min(final_start_ms - 1);
        let anchor_word = anchor_word.min(last_word - 1);
        let span_ms = final_start_ms - anchor_ms;
        let intervals = last_word - anchor_word;
        let elapsed_ms = played_ms.saturating_sub(anchor_ms);
        let steps = u128::from(elapsed_ms) * intervals as u128 / u128::from(span_ms);
        (anchor_word + steps as usize, span_ms / intervals as u64)
    }

    /// Move shared words intact and apply the particle effect only to entering and leaving words.
    fn paint(&mut self, buffer: &mut Buffer, area: Rect, now: Instant) {
        let current = layout_words(&self.current, area);
        if let Some(transition) = &self.transition {
            let elapsed = now.saturating_duration_since(transition.started);
            if elapsed < transition.duration {
                let progress = elapsed.as_secs_f32() / transition.duration.as_secs_f32();
                let leaving = smooth(progress / 0.66);
                let motion = smooth(progress);
                let entering = 1. - motion;
                let previous = layout_words(&transition.previous, area);
                let first = self.end_word.saturating_sub(WORDS_PER_CAPTION);
                let shared = first.max(transition.previous_first)
                    ..(first + current.len()).min(transition.previous_first + previous.len());
                for (index, word) in previous.iter().copied().enumerate() {
                    if !shared.contains(&(transition.previous_first + index)) {
                        let x = word.x - (leaving * SLIDE_COLUMNS).round() as i32;
                        paint_word(buffer, area, CaptionWord { x, ..word }, leaving);
                    }
                }
                for (index, word) in current.iter().copied().enumerate() {
                    if !shared.contains(&(first + index)) {
                        let x = word.x + (entering * SLIDE_COLUMNS).round() as i32;
                        paint_word(buffer, area, CaptionWord { x, ..word }, entering);
                    }
                }
                for position in shared {
                    let old = previous[position - transition.previous_first];
                    let word = current[position - first];
                    let x = lerp(old.x as f32, word.x as f32, motion).round() as i32;
                    let row = lerp(f32::from(old.row), f32::from(word.row), motion).round() as u16;
                    paint_word(buffer, area, CaptionWord { x, row, ..word }, 0.);
                }
                return;
            }
            self.transition = None;
        }
        for word in current {
            paint_word(buffer, area, word, 0.);
        }
    }
}

/// Lay out the words with display widths so accented and double-width glyphs can move together.
fn layout_words(text: &str, area: Rect) -> Vec<CaptionWord<'_>> {
    let max_width = i32::from(area.width.saturating_sub(4));
    let mut words = Vec::with_capacity(WORDS_PER_CAPTION);
    let mut row = 0;
    let mut line_start = 0;
    let mut width = 0;
    for word in text.split_whitespace() {
        let word_width = Span::raw(word).width() as i32;
        if width > 0 && width + 1 + word_width > max_width && row + 1 < area.height {
            center_line(&mut words[line_start..], area.width, width);
            row += 1;
            line_start = words.len();
            width = 0;
        }
        let x = width + i32::from(width > 0);
        words.push(CaptionWord { text: word, x, row });
        width = x + word_width;
    }
    center_line(&mut words[line_start..], area.width, width);
    words
}

/// Offset the words of one wrapped line without changing the spaces between them.
fn center_line(words: &mut [CaptionWord<'_>], area_width: u16, line_width: i32) {
    let offset = (i32::from(area_width) - line_width).max(0) / 2;
    for word in words {
        word.x += offset;
    }
}

/// Replace the letters of one word with drifting particles as it leaves or forms.
fn paint_word(buffer: &mut Buffer, area: Rect, word: CaptionWord<'_>, crumble: f32) {
    if crumble >= 1. {
        return;
    }
    let opacity = (1. - crumble).sqrt();
    let mut x = word.x;
    let span = Span::raw(word.text);
    for (index, glyph) in span.styled_graphemes(Style::default()).enumerate() {
        let width = Span::raw(glyph.symbol).width() as i32;
        if x > i32::from(area.width) {
            break;
        }
        let seed = index * 37 + usize::from(word.row) * 53;
        let threshold = lerp(0.14, 0.76, (seed % 101) as f32 / 100.);
        let scatter = ((crumble - threshold) / (1. - threshold)).max(0.);
        let (column, row, symbol, size, light) = if scatter > 0. {
            let drift = (scatter * 2.).round() as i32;
            let down = u16::from(scatter > 0.34 && seed.is_multiple_of(3));
            (
                x - drift,
                (word.row + down).min(area.height - 1),
                DUST[seed % DUST.len()],
                1,
                opacity * lerp(0.82, 0.55, scatter),
            )
        } else {
            (x, word.row, glyph.symbol, width, opacity)
        };
        if width > 0 && column >= 0 && column + size <= i32::from(area.width) {
            let style = Style::default().fg(Color::Rgb(
                (230. * light) as u8,
                (232. * light) as u8,
                (255. * light) as u8,
            ));
            buffer.set_stringn(
                area.x + column as u16,
                area.y + row,
                symbol,
                size as usize,
                style,
            );
        }
        x += width;
    }
}

#[cfg(test)]
mod tests;
