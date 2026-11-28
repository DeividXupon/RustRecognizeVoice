//! Apply feature reports and correlate keyboard responses with the active overlay.

use super::*;

impl App {
    /// Apply voice-triggered notification progress to the settings panel.
    pub(super) fn on_ntfy(
        &mut self,
        id: u64,
        phase: ResearchPhase,
        message: String,
        data: Option<crate::ntfy::Report>,
    ) {
        if id != self.detections || !self.answer_enabled || self.collection.is_some() {
            return;
        }
        let origin = crate::ntfy::Origin::Voice(id);
        if phase == ResearchPhase::Searching {
            self.close_calendar();
            self.close_weather();
            self.ntfy = Some(crate::ntfy::Panel::new(origin));
        }
        if let Some(panel) = &mut self.ntfy
            && panel.origin == crate::ntfy::Origin::Voice(id)
        {
            panel.update(phase, message, data);
        }
    }

    /// Accept keyboard settings results only for their matching request.
    pub(super) fn on_ntfy_view(
        &mut self,
        request: u64,
        phase: ResearchPhase,
        message: String,
        data: Option<crate::ntfy::Report>,
    ) {
        if let Some(panel) = &mut self.ntfy
            && panel.origin == crate::ntfy::Origin::View(request)
        {
            panel.update(phase, message, data);
        }
    }

    /// Apply calendar tool progress and its committed report to the view.
    pub(super) fn on_calendar(
        &mut self,
        id: u64,
        phase: ResearchPhase,
        message: String,
        data: Option<crate::calendar::CalendarReport>,
        now: Instant,
    ) {
        if id != self.detections || !self.answer_enabled || self.collection.is_some() {
            return;
        }
        let origin = crate::calendar::Origin::Voice(id);
        if phase == ResearchPhase::Searching {
            self.close_ntfy();
            self.close_weather();
            self.calendar = Some(crate::calendar::CalendarPanel::loading(origin, now));
        }
        if let Some(panel) = &mut self.calendar
            && panel.origin == origin
        {
            panel.phase = phase;
            panel.message = message;
            panel.data = data;
            panel.focused_at = now;
            panel.scroll = 0;
        }
    }

    /// Ignore stale calendar navigation responses and display the requested date.
    pub(super) fn on_calendar_view(
        &mut self,
        request: u64,
        phase: ResearchPhase,
        message: String,
        data: Option<crate::calendar::CalendarReport>,
        now: Instant,
    ) {
        if let Some(panel) = &mut self.calendar
            && panel.origin == crate::calendar::Origin::View(request)
        {
            panel.phase = phase;
            panel.message = message;
            panel.data = data;
            panel.focused_at = now;
            panel.scroll = 0;
        }
    }

    /// Store normalized forecast data and progress in the weather overlay.
    pub(super) fn on_weather(
        &mut self,
        id: u64,
        phase: ResearchPhase,
        message: String,
        data: Option<crate::weather::WeatherReport>,
    ) {
        if id != self.detections || !self.answer_enabled || self.collection.is_some() {
            return;
        }
        if phase == ResearchPhase::Searching {
            self.close_ntfy();
            self.close_calendar();
        }
        let visible = self
            .weather
            .as_ref()
            .filter(|panel| panel.request_id == id)
            .is_none_or(|panel| panel.visible);
        self.weather = Some(crate::weather::WeatherPanel {
            request_id: id,
            visible,
            phase,
            message,
            data,
        });
    }

    /// Refresh sample selection and undo availability from the worker's dataset.
    pub(super) fn on_collection_state(
        &mut self,
        samples: Vec<crate::collection::Sample>,
        undo: Option<String>,
        directory: String,
    ) {
        if let Some(c) = &mut self.collection {
            let previous = c.samples.get(c.selected).map(|sample| sample.name.clone());
            c.selected = previous
                .and_then(|name| samples.iter().position(|sample| sample.name == name))
                .unwrap_or_else(|| {
                    let last = samples.len().saturating_sub(1);
                    if c.show_list {
                        c.selected.min(last)
                    } else {
                        last
                    }
                });
            c.samples = samples;
            c.undo = undo;
            c.directory = directory;
            c.ready = true;
            c.pending = false;
            c.saving = false;
        }
    }

    /// Update the displayed conversation lifetime and retained turn count.
    pub(super) fn on_context(
        &mut self,
        session_id: String,
        remaining_seconds: u64,
        turns: u64,
        active: bool,
        message: String,
    ) {
        if self.transcription_enabled && !self.demo && self.collection.is_none() {
            // Context belongs to the persisted conversation. Restarting capture keeps its existing
            // expiry.
            if session_id != self.context_session_id || !active {
                self.context_reset_at = None;
            }
            self.context_session_id = session_id;
            self.context_remaining_seconds = remaining_seconds;
            self.context_turns = turns;
            self.context_active = active;
            self.context_was_active |= active;
            self.context_message = message;
        }
    }
}
