//! Translate recording selection and mouse hit regions into available collection actions.

use crate::worker::WorkerCommand;
use ratatui::layout::{Position, Rect};
use serde::Deserialize;
use std::time::Instant;

pub const TARGET: usize = 200;

/// A saved recording name and its duration in seconds.
#[derive(Debug, Clone, Deserialize)]
pub struct Sample {
    pub name: String,
    pub duration: f32,
}

/// Track recording, playback, undo eligibility and the selected dataset entry.
pub struct Collection {
    pub directory: String,
    pub samples: Vec<Sample>,
    pub undo: Option<String>,
    pub ready: bool,
    pub pending: bool,
    pub saving: bool,
    pub play_after_save: Option<Option<String>>,
    pub recording_since: Option<Instant>,
    pub playing: Option<String>,
    pub show_list: bool,
    pub selected: usize,
    pub notice_error: bool,
}

/// A user interaction interpreted against the current collection state.
#[derive(Clone, Copy)]
pub enum Action {
    ToggleRecording,
    DeleteLast,
    DeleteSelected,
    PlayLast,
    PlaySelected,
    ToggleList,
}

impl Collection {
    /// Initialize collection state for the configured dataset and output mode.
    pub fn new(directory: String) -> Self {
        Self {
            directory,
            samples: vec![],
            undo: None,
            ready: false,
            pending: false,
            saving: false,
            play_after_save: None,
            recording_since: None,
            playing: None,
            show_list: false,
            selected: 0,
            notice_error: false,
        }
    }

    /// Indicate whether a recording is currently in progress.
    pub fn recording(&self) -> bool {
        self.recording_since.is_some()
    }

    /// Check whether capture may start without conflicting with an existing operation.
    pub fn can_record(&self) -> bool {
        self.ready && !self.pending && (self.recording() || self.samples.len() < TARGET)
    }

    /// Check whether the current collection state supports deleting a recording.
    pub fn can_delete(&self) -> bool {
        self.ready
            && !self.pending
            && !self.recording()
            && self
                .samples
                .last()
                .is_some_and(|last| self.undo.as_deref() == Some(&last.name))
    }

    /// Check whether the selected recording is eligible for preview.
    pub fn can_play(&self) -> bool {
        self.ready && !self.pending && !self.recording() && !self.samples.is_empty()
    }

    /// Turn a permitted action into a worker command while accounting for pending operations.
    pub fn command(&mut self, action: Action) -> Option<WorkerCommand> {
        if matches!(action, Action::PlayLast) && self.saving {
            // Resolve the newest sample after its save acknowledgement. Coalesce repeated clicks
            // while waiting to avoid consecutive play and stop actions.
            self.play_after_save = Some(self.samples.last().map(|sample| sample.name.clone()));
            return None;
        }
        if matches!(action, Action::ToggleList) {
            self.show_list = !self.show_list;
            return self.ready.then_some(WorkerCommand::List);
        }
        let command = match action {
            Action::ToggleRecording if self.can_record() => {
                if self.recording() {
                    WorkerCommand::Stop
                } else {
                    WorkerCommand::Start
                }
            }
            Action::DeleteLast if self.can_delete() => WorkerCommand::DeleteLast,
            Action::DeleteSelected if self.show_list && self.can_play() => {
                WorkerCommand::DeleteSample {
                    name: self.samples.get(self.selected)?.name.clone(),
                }
            }
            Action::PlayLast | Action::PlaySelected if self.can_play() => {
                let selected = if matches!(action, Action::PlaySelected) {
                    self.samples.get(self.selected)?
                } else {
                    self.samples.last()?
                };
                if self.playing.as_deref() == Some(&selected.name) {
                    WorkerCommand::StopPlayback
                } else {
                    WorkerCommand::Play {
                        name: selected.name.clone(),
                    }
                }
            }
            _ => return None,
        };
        if matches!(command, WorkerCommand::Stop) {
            self.saving = true;
        }
        self.pending = true;
        self.notice_error = false;
        Some(command)
    }

    /// Identify a stored sample eligible for replay.
    pub fn saved_playback(&mut self) -> Option<WorkerCommand> {
        if self.saving || self.pending || self.recording() {
            return None;
        }
        let previous = self.play_after_save.take()?;
        // An invalid recording must not cause the previous sample to play.
        if self.samples.last().map(|sample| &sample.name) == previous.as_ref() {
            return None;
        }
        self.command(Action::PlayLast)
    }

    /// Move within the current sample list without leaving its bounds.
    pub fn move_selection(&mut self, delta: isize) {
        self.selected = self
            .selected
            .saturating_add_signed(delta)
            .min(self.samples.len().saturating_sub(1));
    }
}

/// Keep click regions from the exact frame the user saw, including after a resize.
#[derive(Default)]
pub struct HitMap {
    pub close_list: Rect,
    pub play_selected: Rect,
    pub delete_selected: Rect,
    pub rows: Vec<(Rect, usize)>,
}

impl HitMap {
    /// Resolve a left click through the current hit regions and list visibility.
    pub fn left_action(&self, x: u16, y: u16, in_list: bool) -> Option<Action> {
        // Use the physical button anywhere in the panel without requiring a precise widget hit.
        if !in_list {
            return Some(Action::ToggleRecording);
        }
        let point = Position::new(x, y);
        if self.close_list.contains(point) {
            Some(Action::ToggleList)
        } else if self.play_selected.contains(point) {
            Some(Action::PlaySelected)
        } else if self.delete_selected.contains(point) {
            Some(Action::DeleteSelected)
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Given a terminal collecting wake samples,
    /// When the user clicks the panel while browsing,
    /// Then the click is handled without recording in the browser.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/collection.rs#L195
    #[test]
    fn left_click_is_global_on_panel_but_does_not_record_while_browsing() {
        let hits = HitMap {
            close_list: Rect::new(10, 5, 20, 3),
            play_selected: Rect::new(35, 5, 20, 3),
            ..HitMap::default()
        };
        for (x, y) in [(0, 0), (1, 20), (90, 30), (12, 6), (38, 6)] {
            assert!(matches!(
                hits.left_action(x, y, false),
                Some(Action::ToggleRecording)
            ));
        }
        assert!(hits.left_action(0, 0, true).is_none());
        assert!(matches!(
            hits.left_action(12, 6, true),
            Some(Action::ToggleList)
        ));
        assert!(matches!(
            hits.left_action(38, 6, true),
            Some(Action::PlaySelected)
        ));
    }

    /// Given a terminal collecting wake samples,
    /// When the user requests deletion twice,
    /// Then only the latest eligible sample can be deleted and duplicate input is ignored.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/collection.rs#L219
    #[test]
    fn only_latest_sample_is_deletable_and_double_click_is_ignored() {
        let mut c = Collection::new("test".into());
        c.ready = true;
        c.samples = vec![
            Sample {
                name: "a.wav".into(),
                duration: 1.0,
            },
            Sample {
                name: "b.wav".into(),
                duration: 1.0,
            },
        ];
        c.undo = Some("a.wav".into());
        assert!(c.command(Action::DeleteLast).is_none());
        c.undo = Some("b.wav".into());
        assert!(matches!(
            c.command(Action::DeleteLast),
            Some(WorkerCommand::DeleteLast)
        ));
        assert!(c.command(Action::DeleteLast).is_none());
        c.pending = false;
        c.samples.pop();
        c.undo = None;
        assert!(c.command(Action::DeleteLast).is_none());
    }

    /// Given a terminal collecting wake samples,
    /// When a selected sample is deleted,
    /// Then the exact filename is sent once and capture cannot overlap deletion.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/collection.rs#L247
    #[test]
    fn selected_deletion_uses_exact_name_and_blocks_capture_or_repeated_commands() {
        let mut c = Collection::new("test".into());
        c.ready = true;
        c.samples = vec![
            Sample {
                name: "older.wav".into(),
                duration: 1.0,
            },
            Sample {
                name: "latest.wav".into(),
                duration: 1.0,
            },
        ];
        assert!(c.command(Action::DeleteSelected).is_none());
        c.show_list = true;
        let command = c.command(Action::DeleteSelected).unwrap();
        assert_eq!(
            serde_json::to_value(command).unwrap(),
            serde_json::json!({"command":"delete_sample", "name":"older.wav"})
        );
        assert!(c.command(Action::DeleteSelected).is_none());
        c.pending = false;
        c.recording_since = Some(Instant::now());
        assert!(c.command(Action::DeleteSelected).is_none());
        c.recording_since = None;
        c.samples.clear();
        assert!(c.command(Action::DeleteSelected).is_none());
        let hits = HitMap {
            delete_selected: Rect::new(1, 1, 20, 3),
            ..HitMap::default()
        };
        assert!(matches!(
            hits.left_action(2, 2, true),
            Some(Action::DeleteSelected)
        ));
    }

    /// Given a terminal collecting wake samples,
    /// When a capture or collection goal is active,
    /// Then capture blocks playback and reaching the goal blocks further recording.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/collection.rs#L285
    #[test]
    fn capture_blocks_playback_and_goal_blocks_new_samples() {
        let mut c = Collection::new("test".into());
        c.ready = true;
        c.samples = vec![
            Sample {
                name: "a.wav".into(),
                duration: 1.0
            };
            TARGET
        ];
        assert!(c.command(Action::ToggleRecording).is_none());
        c.recording_since = Some(Instant::now());
        assert!(!c.can_play());
        assert!(matches!(
            c.command(Action::ToggleRecording),
            Some(WorkerCommand::Stop)
        ));
    }
}
