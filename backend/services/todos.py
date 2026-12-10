"""Your to-do list and reminders, as the chat assistant uses them.

Times the model gives are local to this computer ("2026-12-10 09:00"). Everything is
stored in UTC; to-do due dates are plain local calendar days.
"""

import calendar
import re
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from backend.database import SessionLocal
from backend.models.entities import AuditLog, Reminder, Todo, now_utc
from backend.services.reminders import aware

REPEATS = ("daily", "weekdays", "weekly", "monthly")
MAX_TEXT = 500


class PersonalToolError(ValueError):
    """A problem the model (or user) can fix, such as a time in the past."""


def local_zone():
    return datetime.now().astimezone().tzinfo


def today() -> date:
    return datetime.now(local_zone()).date()


def parse_day(value: str | None) -> str | None:
    """'today', 'tomorrow', a weekday name or YYYY-MM-DD, as YYYY-MM-DD. Empty means none."""
    text = (value or "").strip().lower()
    if not text or text in {"none", "no", "null"}:
        return None
    base = today()
    if text == "today":
        return base.isoformat()
    if text == "tomorrow":
        return (base + timedelta(days=1)).isoformat()
    names = [name.lower() for name in calendar.day_name]
    if text in names:
        ahead = (names.index(text) - base.weekday()) % 7 or 7
        return (base + timedelta(days=ahead)).isoformat()
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError as exc:
        raise PersonalToolError(f"“{value}” isn't a date. Use YYYY-MM-DD, today or tomorrow.") from exc


def parse_when(value: str) -> datetime:
    """A local 'YYYY-MM-DD HH:MM' (or ISO with T, or with a zone) as UTC."""
    text = re.sub(r"\s+", " ", (value or "").strip()).replace("T", " ")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise PersonalToolError(f"“{value}” isn't a time. Use YYYY-MM-DD HH:MM in local time.") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=local_zone())
    return moment.astimezone(UTC)


def _add_months(moment: datetime, months: int) -> datetime:
    month = moment.month - 1 + months
    year, month = moment.year + month // 12, month % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def next_occurrence(due: datetime, repeat: str, after: datetime) -> datetime:
    """The first repeat of ``due`` later than ``after``, keeping the same local clock time."""
    zone = local_zone()
    local = aware(due).astimezone(zone)
    limit = aware(after)
    for _ in range(4000):  # far more than any real gap; guards against a bad value
        if repeat == "daily":
            local += timedelta(days=1)
        elif repeat == "weekdays":
            local += timedelta(days=1)
            while local.weekday() >= 5:
                local += timedelta(days=1)
        elif repeat == "weekly":
            local += timedelta(days=7)
        elif repeat == "monthly":
            local = _add_months(local, 1)
        else:
            raise PersonalToolError(f"Unknown repeat “{repeat}”.")
        if local.astimezone(UTC) > limit:
            return local.astimezone(UTC)
    raise PersonalToolError("That repeat never comes round again.")


def describe_todo(todo: Todo) -> dict:
    return {"title": todo.title, "due": todo.due_on, "done": todo.done_at is not None,
            **({"notes": todo.notes} if todo.notes else {})}


def _clean(text: str | None, field: str) -> str:
    value = re.sub(r"\s+", " ", text or "").strip()
    if not value:
        raise PersonalToolError(f"The {field} is empty.")
    return value[:MAX_TEXT]


# --- what the chat tools do ------------------------------------------------------------

def add_todo(owner: str, arguments: dict) -> tuple[str, dict]:
    title = _clean(arguments.get("title"), "to-do")
    due = parse_day(arguments.get("due"))
    with SessionLocal() as db:
        todo = Todo(owner_id=owner, title=title, due_on=due)
        db.add(todo)
        db.add(AuditLog(action="todo.create", outcome="success", detail="chat"))
        db.commit()
        return (f"Added “{title}” to your to-dos" + (f", due {due}." if due else "."), describe_todo(todo))


def list_todos(owner: str, _arguments: dict) -> tuple[str, dict]:
    with SessionLocal() as db:
        items = db.scalars(select(Todo).where(Todo.owner_id == owner, Todo.done_at.is_(None))).all()
        items = sorted(items, key=lambda item: (item.due_on or "9999", item.created_at))
        return (f"{len(items)} open to-do{'' if len(items) == 1 else 's'}.",
                {"today": today().isoformat(), "todos": [describe_todo(item) for item in items]})


def _match(items: list[Todo], wanted: str) -> Todo:
    wanted = wanted.lower()
    exact = [item for item in items if item.title.lower() == wanted]
    if len(exact) == 1:
        return exact[0]
    found = [item for item in items if wanted in item.title.lower()]
    if len(found) == 1:
        return found[0]
    if not found:
        raise PersonalToolError(f"No open to-do matches “{wanted}”.")
    names = "; ".join(f"“{item.title}”" for item in found[:5])
    raise PersonalToolError(f"More than one to-do matches: {names}. Say which one.")


def complete_todo(owner: str, arguments: dict) -> tuple[str, dict]:
    wanted = _clean(arguments.get("title"), "to-do")
    with SessionLocal() as db:
        items = db.scalars(select(Todo).where(Todo.owner_id == owner, Todo.done_at.is_(None))).all()
        todo = _match(list(items), wanted)
        todo.done_at = now_utc()
        db.add(AuditLog(action="todo.done", outcome="success", detail=todo.id))
        db.commit()
        return f"Marked “{todo.title}” as done.", describe_todo(todo)


def add_reminder(owner: str, arguments: dict) -> tuple[str, dict]:
    text = _clean(arguments.get("text"), "reminder")
    due = parse_when(arguments.get("when", ""))
    repeat = (arguments.get("repeat") or "").strip().lower() or None
    if repeat in {"none", "no", "once"}:
        repeat = None
    if repeat and repeat not in REPEATS:
        raise PersonalToolError(f"repeat must be one of: {', '.join(REPEATS)}.")
    if repeat:
        # "Every weekday at 8:30" said at 10:00 means from the next one: move the start on
        # (and off a weekend, for weekdays) instead of refusing it.
        if repeat == "weekdays" and due.astimezone(local_zone()).weekday() >= 5:
            due = next_occurrence(due, repeat, due)
        if due <= now_utc():
            due = next_occurrence(due, repeat, now_utc())
    elif due <= now_utc():
        raise PersonalToolError("That time has already passed. Give a time in the future.")
    when = due.astimezone(local_zone()).strftime("%a %d %b %Y, %H:%M")
    every = f", repeating {repeat}" if repeat else ""
    with SessionLocal() as db:
        # Small models often call this twice for one request (once per weekday they think
        # of). The same repeating reminder, or the same one-off at the same time, is kept once.
        pending = db.scalars(select(Reminder).where(Reminder.owner_id == owner, Reminder.status == "pending")).all()
        for existing in pending:
            same_text = existing.text.lower() == text.lower()
            if same_text and ((repeat and existing.repeat == repeat) or (not repeat and aware(existing.due_at) == due)):
                first = aware(existing.due_at).astimezone(local_zone()).strftime("%a %d %b %Y, %H:%M")
                return (f"That reminder is already set (next: {first}{every}): “{existing.text}”.",
                        {"text": existing.text, "when": first, "repeat": existing.repeat, "already_set": True})
        reminder = Reminder(owner_id=owner, text=text, due_at=due, repeat=repeat)
        db.add(reminder)
        db.add(AuditLog(action="reminder.create", outcome="success", detail="chat"))
        db.commit()
    return (f"Reminder set for {when}{every}: “{text}”.",
            {"text": text, "when": when, "repeat": repeat})


PERSONAL_TOOLS = {
    "add_todo": add_todo,
    "list_todos": list_todos,
    "complete_todo": complete_todo,
    "add_reminder": add_reminder,
}


# --- the Today briefing ----------------------------------------------------------------

def briefing(owner: str) -> dict:
    """What's on today: overdue and due to-dos, and today's reminders."""
    from backend.services.reminders import fire_due_reminders

    day = today()
    zone = local_zone()
    end_of_day = datetime.combine(day + timedelta(days=1), datetime.min.time(), zone).astimezone(UTC)
    with SessionLocal() as db:
        fire_due_reminders(db, owner)
        todos = db.scalars(select(Todo).where(Todo.owner_id == owner, Todo.done_at.is_(None))).all()
        reminders = db.scalars(select(Reminder).where(Reminder.owner_id == owner,
                                                      Reminder.status.in_(("pending", "fired")))).all()
        overdue = [t for t in todos if t.due_on and t.due_on < day.isoformat()]
        due_today = [t for t in todos if t.due_on == day.isoformat()]
        later = [r for r in reminders if r.status == "pending" and aware(r.due_at) < end_of_day]
        gone_off = [r for r in reminders if r.status == "fired"]

        def row(t: Todo) -> dict:
            return {"id": t.id, "title": t.title, "due_on": t.due_on}

        def reminder(r: Reminder) -> dict:
            return {"id": r.id, "text": r.text, "due_at": aware(r.due_at).isoformat(), "repeat": r.repeat}

        return {
            "date": day.isoformat(),
            "overdue": [row(t) for t in sorted(overdue, key=lambda t: t.due_on)],
            "today": [row(t) for t in due_today],
            "reminders_today": [reminder(r) for r in sorted(later, key=lambda r: aware(r.due_at))],
            "gone_off": [reminder(r) for r in gone_off],
            "open_todos": len(todos),
        }
