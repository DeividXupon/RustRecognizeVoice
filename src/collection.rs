use crate::worker::WorkerCommand;
use ratatui::layout::{Position, Rect};
use serde::Deserialize;
use std::time::Instant;

pub const TARGET: usize = 200;

#[derive(Debug, Clone, Deserialize)]
pub struct Sample {
    pub name: String,
    pub duration: f32,
}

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

#[derive(Clone, Copy)]
pub enum Action {
    ToggleRecording,
    DeleteLast,
    PlayLast,
    PlaySelected,
    ToggleList,
}

impl Collection {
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

    pub fn recording(&self) -> bool {
        self.recording_since.is_some()
    }

    pub fn can_record(&self) -> bool {
        self.ready && !self.pending && (self.recording() || self.samples.len() < TARGET)
    }

    pub fn can_delete(&self) -> bool {
        self.ready
            && !self.pending
            && !self.recording()
            && self
                .samples
                .last()
                .is_some_and(|last| self.undo.as_deref() == Some(&last.name))
    }

    pub fn can_play(&self) -> bool {
        self.ready && !self.pending && !self.recording() && !self.samples.is_empty()
    }

    pub fn command(&mut self, action: Action) -> Option<WorkerCommand> {
        if matches!(action, Action::PlayLast) && self.saving {
            // Resolve a última amostra depois da confirmação do salvamento.
            // Cliques repetidos durante a espera não viram play/stop em sequência.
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

    pub fn saved_playback(&mut self) -> Option<WorkerCommand> {
        if self.saving || self.pending || self.recording() {
            return None;
        }
        let previous = self.play_after_save.take()?;
        // Uma gravação inválida não deve reproduzir a anterior por engano.
        if self.samples.last().map(|sample| &sample.name) == previous.as_ref() {
            return None;
        }
        self.command(Action::PlayLast)
    }

    pub fn move_selection(&mut self, delta: isize) {
        self.selected = self
            .selected
            .saturating_add_signed(delta)
            .min(self.samples.len().saturating_sub(1));
    }
}

/// As áreas vêm da mesma renderização que o usuário vê, inclusive após redimensionar.
#[derive(Default)]
pub struct HitMap {
    pub close_list: Rect,
    pub play_selected: Rect,
    pub rows: Vec<(Rect, usize)>,
}

impl HitMap {
    pub fn left_action(&self, x: u16, y: u16, in_list: bool) -> Option<Action> {
        // No painel inteiro, o botão físico define a ação; não exige acertar um widget.
        if !in_list {
            return Some(Action::ToggleRecording);
        }
        let point = Position::new(x, y);
        if self.close_list.contains(point) {
            Some(Action::ToggleList)
        } else if self.play_selected.contains(point) {
            Some(Action::PlaySelected)
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
