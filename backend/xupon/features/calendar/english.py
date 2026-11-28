"""Speak only committed calendar results. The stored event fields drive confirmations."""

from datetime import date

from xupon.features.calendar.records import CalendarEvent, CalendarResult


def event_label(event: CalendarEvent) -> str:
    """Format a committed event title, local date and time or all-day status."""
    timing = f"at {event['time']}" if event.get("time") else "all day"
    return f"“{event['title']}” on {event['date']}, {timing}"


def event_confirmation(status: str, event: CalendarEvent) -> str:
    """Describe the stored event using the action reported by the transaction."""
    action = {"created": "Added", "existing": "Already on the calendar:", "deleted": "Removed"}
    return f"{action[status]} {event_label(event)}."


def spoken_result(result: CalendarResult) -> str:
    """Month views carry a complete month even when the user requested one day."""
    status = result["status"]
    if status == "batch_created":
        return f"New events: {result['created_count']}. Already on the calendar: {result['existing_count']}."
    day = date.fromisoformat(result["selected_date"]).isoformat()
    if status in ("empty_scope", "deleted_many"):
        scope = {"agenda": "the entire calendar", "dia": day, "mes": day[:7]}[result["scope"]]
        removed = result["removed_count"]
        owner = result.get("removal_author", "")
        count = "1 personal event" if removed == 1 else f"{removed} personal events"
        summary = f"Removed {count} for {owner} from {scope}. Holidays were preserved."
        if result.get("protected_count"):
            summary += " Events without an owner and other people's events were preserved."
        return summary
    if status == "not_found":
        return f"No matching event on {day}. Nothing was removed."
    if status == "not_owned":
        return "This event belongs to someone else. Nothing was removed."
    if status == "unowned":
        return "This event has no recorded owner. Nothing was removed."
    if status == "ambiguous":
        choices = "; ".join(map(event_label, result.get("candidates", [])[:3]))
        return f"Nothing was removed. Which event on {day} did you mean? {choices}"
    if status != "view":
        raise ValueError("Unknown calendar result")
    events = result.get("events", [])
    period = day[:7]
    if result.get("scope") == "dia":
        events = [event for event in events if event["date"] == day]
        period = day
    items = "; ".join(map(event_label, events[:3]))
    text = f"Events for {period}: {items}." if events else f"No personal events for {period}."
    if len(events) > 3:
        text += f" {len(events) - 3} more are on the calendar."
    holidays = [row["name"] for row in result.get("holidays", []) if row["date"] == day]
    if holidays:
        text += f" On {day}: {', '.join(holidays)}."
    if result.get("warning"):
        text += " Holiday data is unavailable or out of date."
    return text
