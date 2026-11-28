//! Translate keyboard interaction into correlated calendar, weather and notification panel state.

use super::*;

impl App {
    /// Close notification settings and restore the originating view.
    pub fn close_ntfy(&mut self) -> bool {
        if let Some(panel) = &mut self.ntfy
            && panel.visible
        {
            panel.visible = false;
            return true;
        }
        false
    }

    /// Issue a settings command tagged so late results cannot overwrite a newer request.
    pub fn ntfy_action(&mut self, action: &str) -> Option<WorkerCommand> {
        let person_id = self
            .ntfy
            .as_ref()
            .and_then(|p| p.person())
            .map(|p| p.id.clone())
            .unwrap_or_default();
        if action != "view" {
            let panel = self.ntfy.as_ref()?;
            if panel.phase == ResearchPhase::Searching || person_id.is_empty() {
                return None;
            }
            if action == "confirm"
                && (panel.person()?.status == "confirmed"
                    || panel.person()?.test_status != "scheduled")
            {
                return None;
            }
        }
        self.close_calendar();
        self.close_weather();
        self.ntfy_sequence += 1;
        let request = self.ntfy_sequence;
        let panel = self
            .ntfy
            .get_or_insert_with(|| crate::ntfy::Panel::new(crate::ntfy::Origin::View(request)));
        panel.origin = crate::ntfy::Origin::View(request);
        panel.visible = true;
        panel.phase = ResearchPhase::Searching;
        panel.message = match action {
            "test" => crate::tr!(
                "Scheduling a test ten minutes from now…",
                "Agendando teste para daqui a dez minutos…"
            ),
            "confirm" => crate::tr!("Saving your confirmation…", "Salvando sua confirmação…"),
            _ => crate::tr!("Updating settings…", "Atualizando configurações…"),
        }
        .into();
        Some(WorkerCommand::NtfySettings {
            request,
            action: action.into(),
            person_id,
        })
    }

    /// Close the calendar overlay and restore its prior view.
    pub fn close_calendar(&mut self) -> bool {
        if let Some(panel) = &mut self.calendar
            && panel.visible
        {
            panel.visible = false;
            return true;
        }
        false
    }

    /// Open a keyboard-driven calendar view and request the selected date.
    pub fn open_calendar(&mut self, date: String, now: Instant) -> WorkerCommand {
        self.close_ntfy();
        self.close_weather();
        self.calendar_view_sequence += 1;
        let request = self.calendar_view_sequence;
        self.calendar = Some(crate::calendar::CalendarPanel::loading(
            crate::calendar::Origin::View(request),
            now,
        ));
        WorkerCommand::CalendarView { request, date }
    }

    /// Apply a navigation key to the selected date and request any needed refresh.
    pub fn calendar_key(
        &mut self,
        key: ratatui::crossterm::event::KeyCode,
        now: Instant,
    ) -> Option<WorkerCommand> {
        use crate::calendar::Date;
        use ratatui::crossterm::event::KeyCode;
        if key == KeyCode::Char('t') || key == KeyCode::Char('T') {
            return Some(self.open_calendar(String::new(), now));
        }
        let panel = self.calendar.as_mut()?;
        if key == KeyCode::PageDown {
            panel.scroll = panel.scroll.saturating_add(3);
            return None;
        }
        if key == KeyCode::PageUp {
            panel.scroll = panel.scroll.saturating_sub(3);
            return None;
        }
        let data = panel.data.as_mut()?;
        let current = Date::parse(&data.selected_date)?;
        let target = match key {
            KeyCode::Left => current.shift_day(-1),
            KeyCode::Right => current.shift_day(1),
            KeyCode::Up => current.shift_day(-7),
            KeyCode::Down => current.shift_day(7),
            KeyCode::Char('[') => current.shift_month(-1),
            KeyCode::Char(']') => current.shift_month(1),
            _ => None,
        }?;
        if target.month == current.month && target.year == current.year {
            data.selected_date = target.iso();
            panel.focused_at = now;
            panel.scroll = 0;
            None
        } else {
            Some(self.open_calendar(target.iso(), now))
        }
    }

    /// Dismiss the current forecast overlay.
    pub fn close_weather(&mut self) -> bool {
        if let Some(panel) = self.weather.as_mut()
            && panel.visible
        {
            panel.visible = false;
            return true;
        }
        false
    }
}
