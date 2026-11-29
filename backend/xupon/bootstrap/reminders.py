"""Connect the reminder outbox and profile settings to their delivery adapter."""

from xupon.adapters.notifications.ntfy.delivery import NtfyDelivery
from xupon.adapters.notifications.ntfy.onboarding import NtfyTestPublisher
from xupon.features.calendar.sqlite_store import CalendarStore
from xupon.features.people.profiles import PeopleStore
from xupon.features.people.sqlite_store import installed_people
from xupon.features.people.workflow import PeopleWorkflow
from xupon.features.reminders.onboarding import NtfyOnboarding
from xupon.features.reminders.scheduler import ReminderScheduler
from xupon.features.reminders.settings import NtfySettings


def reminder_scheduler() -> ReminderScheduler:
    """Compose SQLite jobs, household profiles and the configured delivery adapter."""
    return ReminderScheduler(CalendarStore(), installed_people(), NtfyDelivery())


def people_workflow(store: PeopleStore | None = None) -> PeopleWorkflow:
    """Bind identity and notification onboarding for tool execution."""
    if store is None:
        store = installed_people()
    return PeopleWorkflow(store, NtfyOnboarding(store, NtfyTestPublisher()))


def notification_settings() -> NtfySettings:
    """Build the settings service used by the keyboard worker."""
    store = installed_people()
    return NtfySettings(store, NtfyOnboarding(store, NtfyTestPublisher()))
