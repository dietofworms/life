"""Thin synchronous wrapper around EventKit for Calendar events and Reminders.

EventKit callbacks fire on background dispatch queues, so we block on a
threading.Event instead of spinning a run loop.
"""

from __future__ import annotations

import sys
import threading
from datetime import datetime, timedelta
from typing import Any

import EventKit as EK
from Foundation import NSCalendar, NSDate, NSDateComponents

_TIMEOUT = 60.0  # seconds to wait for permission prompts / fetches

_STATUS_NAMES = {
    0: "notDetermined",
    1: "restricted",
    2: "denied",
    3: "fullAccess",  # "authorized" before macOS 14
    4: "writeOnly",  # macOS 14+
}


# ---------- date helpers ----------

def _to_nsdate(dt: datetime) -> NSDate:
    if dt.tzinfo is None:
        dt = dt.astimezone()  # interpret naive datetimes as local time
    return NSDate.dateWithTimeIntervalSince1970_(dt.timestamp())


def _from_nsdate(d: NSDate | None) -> str | None:
    if d is None:
        return None
    return datetime.fromtimestamp(d.timeIntervalSince1970()).astimezone().isoformat()


def _to_components(dt: datetime, all_day: bool) -> NSDateComponents:
    dt = dt.astimezone() if dt.tzinfo else dt
    c = NSDateComponents.alloc().init()
    c.setYear_(dt.year)
    c.setMonth_(dt.month)
    c.setDay_(dt.day)
    if not all_day:
        c.setHour_(dt.hour)
        c.setMinute_(dt.minute)
    return c


def _from_components(c: NSDateComponents | None) -> str | None:
    if c is None:
        return None
    d = NSCalendar.currentCalendar().dateFromComponents_(c)
    return _from_nsdate(d)


def parse_dt(value: str) -> datetime:
    """Parse ISO 8601 (date or datetime). Naive values are local time."""
    return datetime.fromisoformat(value)


# ---------- store ----------

class Store:
    def __init__(self) -> None:
        self.ek = EK.EKEventStore.alloc().init()

    # --- permissions ---

    @staticmethod
    def status(entity: int) -> str:
        s = EK.EKEventStore.authorizationStatusForEntityType_(entity)
        return _STATUS_NAMES.get(int(s), str(s))

    def request_access(self, entity: int) -> bool:
        done = threading.Event()
        result: dict[str, Any] = {}

        def handler(granted, error):
            result["granted"] = bool(granted)
            result["error"] = error
            done.set()

        # macOS 14+ split the API into full/write-only access.
        if entity == EK.EKEntityTypeEvent and self.ek.respondsToSelector_(
            b"requestFullAccessToEventsWithCompletion:"
        ):
            self.ek.requestFullAccessToEventsWithCompletion_(handler)
        elif entity == EK.EKEntityTypeReminder and self.ek.respondsToSelector_(
            b"requestFullAccessToRemindersWithCompletion:"
        ):
            self.ek.requestFullAccessToRemindersWithCompletion_(handler)
        else:
            self.ek.requestAccessToEntityType_completion_(entity, handler)

        if not done.wait(_TIMEOUT):
            raise TimeoutError("Timed out waiting for macOS permission response")
        if result.get("error") is not None:
            raise PermissionError(str(result["error"]))
        return result["granted"]

    def ensure_access(self, entity: int) -> None:
        if self.status(entity) == "fullAccess":
            return
        if not self.request_access(entity):
            kind = "Calendars" if entity == EK.EKEntityTypeEvent else "Reminders"
            raise PermissionError(
                f"Access to {kind} denied. Enable it in System Settings → "
                f"Privacy & Security → {kind} for the app running this server."
            )
        # A store created before access was granted can return empty results.
        self.ek = EK.EKEventStore.alloc().init()

    # --- calendars ---

    def _find_calendar(self, entity: int, name: str | None):
        if not name:
            return (
                self.ek.defaultCalendarForNewEvents()
                if entity == EK.EKEntityTypeEvent
                else self.ek.defaultCalendarForNewReminders()
            )
        for cal in self.ek.calendarsForEntityType_(entity):
            if cal.title() == name:
                return cal
        names = [c.title() for c in self.ek.calendarsForEntityType_(entity)]
        raise ValueError(f"No list/calendar named {name!r}. Available: {names}")

    def calendar_names(self, entity: int) -> list[str]:
        self.ensure_access(entity)
        return [c.title() for c in self.ek.calendarsForEntityType_(entity)]

    # --- events ---

    def list_events(
        self, start: datetime, end: datetime, calendar: str | None = None
    ) -> list[dict]:
        self.ensure_access(EK.EKEntityTypeEvent)
        cals = [self._find_calendar(EK.EKEntityTypeEvent, calendar)] if calendar else None
        pred = self.ek.predicateForEventsWithStartDate_endDate_calendars_(
            _to_nsdate(start), _to_nsdate(end), cals
        )
        events = self.ek.eventsMatchingPredicate_(pred) or []
        events = sorted(events, key=lambda e: e.startDate().timeIntervalSince1970())
        return [
            {
                "id": e.eventIdentifier(),
                "title": e.title(),
                "start": _from_nsdate(e.startDate()),
                "end": _from_nsdate(e.endDate()),
                "all_day": bool(e.isAllDay()),
                "location": e.location(),
                "notes": e.notes(),
                "calendar": e.calendar().title(),
                "repeats": bool(e.hasRecurrenceRules()),
            }
            for e in events
        ]

    def add_event(
        self,
        title: str,
        start: datetime,
        end: datetime | None = None,
        all_day: bool = False,
        location: str | None = None,
        notes: str | None = None,
        calendar: str | None = None,
    ) -> dict:
        self.ensure_access(EK.EKEntityTypeEvent)
        if end is None:
            end = start + (timedelta(days=1) if all_day else timedelta(hours=1))
        ev = EK.EKEvent.eventWithEventStore_(self.ek)
        ev.setTitle_(title)
        ev.setStartDate_(_to_nsdate(start))
        ev.setEndDate_(_to_nsdate(end))
        ev.setAllDay_(all_day)
        if location:
            ev.setLocation_(location)
        if notes:
            ev.setNotes_(notes)
        ev.setCalendar_(self._find_calendar(EK.EKEntityTypeEvent, calendar))
        ok, err = self.ek.saveEvent_span_error_(ev, EK.EKSpanThisEvent, None)
        if not ok:
            raise RuntimeError(f"Failed to save event: {err}")
        return {
            "id": ev.eventIdentifier(),
            "title": ev.title(),
            "start": _from_nsdate(ev.startDate()),
            "end": _from_nsdate(ev.endDate()),
            "calendar": ev.calendar().title(),
        }

    def delete_event(self, event_id: str, start: datetime | None = None, future: bool = False) -> dict:
        """Delete one event. For a repeating event, `start` picks the occurrence (as list_events
        gives it); only that occurrence goes unless `future` is set, which also removes later ones."""
        self.ensure_access(EK.EKEntityTypeEvent)
        ev = self.ek.eventWithIdentifier_(event_id)
        if ev is None:
            raise ValueError(f"No event with id {event_id!r}")
        repeats = bool(ev.hasRecurrenceRules())
        if repeats:
            if start is None:
                raise ValueError("This event repeats: give the start of the occurrence to delete, as list_events returns it")
            target = _to_nsdate(start).timeIntervalSince1970()
            pred = self.ek.predicateForEventsWithStartDate_endDate_calendars_(
                _to_nsdate(start - timedelta(days=1)), _to_nsdate(start + timedelta(days=1)), [ev.calendar()])
            matches = [e for e in (self.ek.eventsMatchingPredicate_(pred) or [])
                       if e.eventIdentifier() == event_id
                       and abs(e.startDate().timeIntervalSince1970() - target) < 60]
            if not matches:
                raise ValueError(f"Event {event_id!r} has no occurrence starting at {start.isoformat()}")
            ev = matches[0]
        elif start is not None and abs(ev.startDate().timeIntervalSince1970() - _to_nsdate(start).timeIntervalSince1970()) >= 60:
            raise ValueError(f"Event {event_id!r} starts at {_from_nsdate(ev.startDate())}, not {start.isoformat()}")
        if not ev.calendar().allowsContentModifications():
            raise PermissionError(f"Calendar {ev.calendar().title()!r} is read only")
        info = {
            "id": event_id,
            "title": ev.title(),
            "start": _from_nsdate(ev.startDate()),
            "end": _from_nsdate(ev.endDate()),
            "calendar": ev.calendar().title(),
            "repeats": repeats,
            "deleted": "this and future occurrences" if repeats and future else "this occurrence" if repeats else "event",
        }
        span = EK.EKSpanFutureEvents if repeats and future else EK.EKSpanThisEvent
        ok, err = self.ek.removeEvent_span_commit_error_(ev, span, True, None)
        if not ok:
            raise RuntimeError(f"Failed to delete event: {err}")
        return info

    # --- reminders ---

    def list_reminders(
        self, list_name: str | None = None, include_completed: bool = False
    ) -> list[dict]:
        self.ensure_access(EK.EKEntityTypeReminder)
        cals = [self._find_calendar(EK.EKEntityTypeReminder, list_name)] if list_name else None
        if include_completed:
            pred = self.ek.predicateForRemindersInCalendars_(cals)
        else:
            pred = self.ek.predicateForIncompleteRemindersWithDueDateStarting_ending_calendars_(
                None, None, cals
            )

        done = threading.Event()
        box: dict[str, Any] = {}

        def handler(reminders):
            box["items"] = list(reminders or [])
            done.set()

        self.ek.fetchRemindersMatchingPredicate_completion_(pred, handler)
        if not done.wait(_TIMEOUT):
            raise TimeoutError("Timed out fetching reminders")

        return [_reminder_info(r) for r in box["items"]]

    def add_reminder(
        self,
        title: str,
        due: datetime | None = None,
        due_all_day: bool = False,
        notes: str | None = None,
        priority: int = 0,
        list_name: str | None = None,
    ) -> dict:
        self.ensure_access(EK.EKEntityTypeReminder)
        r = EK.EKReminder.reminderWithEventStore_(self.ek)
        r.setTitle_(title)
        r.setCalendar_(self._find_calendar(EK.EKEntityTypeReminder, list_name))
        if due is not None:
            r.setDueDateComponents_(_to_components(due, due_all_day))
            if not due_all_day:
                r.addAlarm_(EK.EKAlarm.alarmWithAbsoluteDate_(_to_nsdate(due)))
        if notes:
            r.setNotes_(notes)
        r.setPriority_(priority)
        ok, err = self.ek.saveReminder_commit_error_(r, True, None)
        if not ok:
            raise RuntimeError(f"Failed to save reminder: {err}")
        return {
            "id": r.calendarItemIdentifier(),
            "title": r.title(),
            "due": _from_components(r.dueDateComponents()),
            "list": r.calendar().title(),
        }

    def _reminder(self, reminder_id: str):
        """The reminder with this list_reminders id, in a list that can be changed."""
        r = self.ek.calendarItemWithIdentifier_(reminder_id)
        if r is None or not r.isKindOfClass_(EK.EKReminder):
            raise ValueError(f"No reminder with id {reminder_id!r}")
        if not r.calendar().allowsContentModifications():
            raise PermissionError(f"Reminders list {r.calendar().title()!r} is read only")
        return r

    def _save_reminder(self, r, moving: bool = False) -> None:
        ok, err = self.ek.saveReminder_commit_error_(r, True, None)
        if not ok:
            # Throw away the unsaved change, or the next save would commit it along with its own.
            self.ek.reset()
            if moving and err is not None and err.code() == -3002:
                raise ValueError("Reminders won't let another app move this reminder into that list "
                                 "(it refuses some lists, such as shared ones). Nothing was changed; "
                                 "move it in the Reminders app instead.")
            raise RuntimeError(f"Failed to save reminder: {err}")

    def complete_reminder(self, reminder_id: str, completed: bool = True) -> dict:
        """Mark a reminder done (or not done again). For a repeating reminder EventKit keeps a
        completed copy and moves this one on to its next due date."""
        self.ensure_access(EK.EKEntityTypeReminder)
        r = self._reminder(reminder_id)
        r.setCompleted_(completed)
        self._save_reminder(r)
        return _reminder_info(r)

    def update_reminder(
        self,
        reminder_id: str,
        title: str | None = None,
        due: datetime | None = None,
        due_all_day: bool = False,
        clear_due: bool = False,
        notes: str | None = None,
        priority: int | None = None,
        list_name: str | None = None,
    ) -> dict:
        """Change only the fields given. `clear_due` removes the due date (and its alarm)."""
        self.ensure_access(EK.EKEntityTypeReminder)
        if due is not None and clear_due:
            raise ValueError("Give a new due date or clear_due, not both")
        if title is not None and not title.strip():
            raise ValueError("A reminder needs a title")
        if priority is not None and not 0 <= priority <= 9:
            raise ValueError("priority must be 0 (none) to 9: 1 = high, 5 = medium, 9 = low")
        r = self._reminder(reminder_id)
        if clear_due and r.hasRecurrenceRules():
            raise ValueError("This reminder repeats, and a repeating reminder needs a due date. "
                             "Turn off the repeat in Reminders first")
        target = None
        if list_name is not None:
            target = self._find_calendar(EK.EKEntityTypeReminder, list_name)
            if not target.allowsContentModifications():
                raise PermissionError(f"Reminders list {target.title()!r} is read only")
        if title is not None:
            r.setTitle_(title)
        if due is not None or clear_due:
            # Drop the alarm add_reminder set at the old due time; alarms relative to it stay.
            for alarm in list(r.alarms() or []):
                if alarm.absoluteDate() is not None:
                    r.removeAlarm_(alarm)
            if clear_due:
                r.setDueDateComponents_(None)
            else:
                r.setDueDateComponents_(_to_components(due, due_all_day))
                if not due_all_day:
                    r.addAlarm_(EK.EKAlarm.alarmWithAbsoluteDate_(_to_nsdate(due)))
        if notes is not None:
            r.setNotes_(notes or None)
        if priority is not None:
            r.setPriority_(priority)
        if target is not None:
            r.setCalendar_(target)
        self._save_reminder(r, moving=target is not None)
        return _reminder_info(r)


def _reminder_info(r) -> dict:
    return {
        "id": r.calendarItemIdentifier(),
        "title": r.title(),
        "due": _from_components(r.dueDateComponents()),
        "completed": bool(r.isCompleted()),
        "priority": int(r.priority()),
        "notes": r.notes(),
        "list": r.calendar().title(),
        "repeats": bool(r.hasRecurrenceRules()),
    }


def authorize_cli() -> None:
    """Trigger the macOS Calendar and Reminders permission prompts."""
    store = Store()
    for name, entity in (("Calendar", EK.EKEntityTypeEvent), ("Reminders", EK.EKEntityTypeReminder)):
        before = store.status(entity)
        print(f"{name}: status = {before}", flush=True)
        if before != "fullAccess":
            print(f"{name}: requesting access (watch for a macOS dialog)…", flush=True)
            try:
                granted = store.request_access(entity)
            except Exception as exc:  # noqa: BLE001
                print(f"{name}: error: {exc}", file=sys.stderr)
                continue
            print(f"{name}: granted = {granted}, status = {store.status(entity)}")
    store = Store()
    try:
        # Counts only: this output can land in a log file.
        print("Calendars visible:", len(store.calendar_names(EK.EKEntityTypeEvent)))
        print("Reminder lists visible:", len(store.calendar_names(EK.EKEntityTypeReminder)))
    except PermissionError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    authorize_cli()
