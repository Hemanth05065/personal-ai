"""To-dos, repeating reminders, the Today briefing, and the chat tools that use them."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from backend.database import SessionLocal, engine
from backend.models.entities import Reminder, Todo
from backend.security.auth import Principal
from backend.services import todos
from backend.services.agent import handle_tool_request
from backend.services.ollama import ToolRequest
from backend.services.reminders import aware, fire_due_reminders

ME = Principal("me-id", "me", "admin")


def _local(text_value: str) -> datetime:
    return datetime.fromisoformat(text_value).replace(tzinfo=todos.local_zone())


# --- the API ---------------------------------------------------------------------------

def test_add_finish_reopen_and_delete_a_todo(client):
    created = client.post("/api/v1/todos", json={"title": "  Renew insurance ", "due_on": "2026-12-20"})
    assert created.status_code == 201
    item = created.json()
    assert item["title"] == "Renew insurance" and item["due_on"] == "2026-12-20"
    assert client.post(f"/api/v1/todos/{item['id']}/done").json()["done_at"]
    assert client.post(f"/api/v1/todos/{item['id']}/reopen").json()["done_at"] is None
    assert client.delete(f"/api/v1/todos/{item['id']}").status_code == 204
    assert client.get("/api/v1/todos").json() == []


def test_open_todos_come_first_by_date_and_done_ones_after(client):
    for title, due in (("no date", None), ("later", "2027-01-05"), ("sooner", "2026-12-12")):
        client.post("/api/v1/todos", json={"title": title, "due_on": due})
    finished = client.post("/api/v1/todos", json={"title": "finished"}).json()
    client.post(f"/api/v1/todos/{finished['id']}/done")
    assert [t["title"] for t in client.get("/api/v1/todos").json()] == ["sooner", "later", "no date", "finished"]


def test_todo_titles_are_encrypted_on_disk(client):
    client.post("/api/v1/todos", json={"title": "see the cardiologist"})
    with engine.connect() as connection:
        stored = connection.execute(text("SELECT title FROM todos")).scalar_one()
    assert "cardiologist" not in stored


def test_someone_elses_todos_are_invisible(sign_in):
    alice, bob = sign_in("operator"), sign_in("operator")
    item = alice.post("/api/v1/todos", json={"title": "alice's"}).json()
    assert bob.get("/api/v1/todos").json() == []
    assert bob.post(f"/api/v1/todos/{item['id']}/done").status_code == 404
    assert bob.delete(f"/api/v1/todos/{item['id']}").status_code == 404


def test_briefing_lists_overdue_today_and_the_rest_of_todays_reminders(client):
    today = todos.today()
    yesterday, tomorrow = (today - timedelta(days=1)).isoformat(), (today + timedelta(days=1)).isoformat()
    for title, due in (("late", yesterday), ("now", today.isoformat()), ("next", tomorrow)):
        client.post("/api/v1/todos", json={"title": title, "due_on": due})
    soon = datetime.now(UTC) + timedelta(minutes=1)
    end_of_day = datetime.combine(today, datetime.max.time(), todos.local_zone())
    if soon < end_of_day:
        client.post("/api/v1/reminders", json={"text": "stretch", "due_at": soon.isoformat()})
    day = client.get("/api/v1/briefing").json()
    assert day["date"] == today.isoformat()
    assert [t["title"] for t in day["overdue"]] == ["late"]
    assert [t["title"] for t in day["today"]] == ["now"]
    assert day["open_todos"] == 3
    if soon < end_of_day:
        assert [r["text"] for r in day["reminders_today"]] == ["stretch"]


# --- repeating reminders ---------------------------------------------------------------

@pytest.mark.parametrize(("repeat", "start", "after", "expected"), [
    ("daily", "2026-12-10 09:00", "2026-12-10 09:00", "2026-12-11 09:00"),
    ("daily", "2026-12-01 09:00", "2026-12-10 10:00", "2026-12-11 09:00"),  # skips missed days
    ("weekdays", "2026-12-11 08:30", "2026-12-11 08:30", "2026-12-14 08:30"),  # Friday -> Monday
    ("weekly", "2026-12-10 18:00", "2026-12-10 18:00", "2026-12-17 18:00"),
    ("monthly", "2027-01-31 07:00", "2027-01-31 07:00", "2027-02-28 07:00"),  # short month
])
def test_next_occurrence_keeps_the_local_time(repeat, start, after, expected):
    result = todos.next_occurrence(_local(start).astimezone(UTC), repeat, _local(after).astimezone(UTC))
    assert result == _local(expected).astimezone(UTC)


def test_a_repeating_reminder_schedules_the_next_one_when_it_goes_off(client):
    past = datetime.now(UTC) - timedelta(minutes=5)
    with SessionLocal() as db:
        db.add(Reminder(owner_id="me-id", text="pills", due_at=past, repeat="daily"))
        db.add(Reminder(owner_id="me-id", text="once", due_at=past))
        db.commit()
        assert fire_due_reminders(db, "me-id") == 2
        pending = db.scalars(select(Reminder).where(Reminder.status == "pending")).all()
    assert [(r.text, r.repeat) for r in pending] == [("pills", "daily")]
    assert aware(pending[0].due_at) - past == timedelta(days=1)


def test_reminder_api_accepts_and_returns_repeat(client):
    due = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    made = client.post("/api/v1/reminders", json={"text": "water plants", "due_at": due, "repeat": "weekly"})
    assert made.status_code == 201 and made.json()["repeat"] == "weekly"
    bad = client.post("/api/v1/reminders", json={"text": "x", "due_at": due, "repeat": "hourly"})
    assert bad.status_code == 422


# --- parsing what the model sends ------------------------------------------------------

def test_days_and_times_the_model_may_send():
    today = todos.today()
    assert todos.parse_day("today") == today.isoformat()
    assert todos.parse_day("Tomorrow") == (today + timedelta(days=1)).isoformat()
    assert todos.parse_day("") is None and todos.parse_day("none") is None
    assert todos.parse_day("2027-03-01") == "2027-03-01"
    friday = datetime.fromisoformat(todos.parse_day("friday"))
    assert friday.weekday() == 4 and 0 < (friday.date() - today).days <= 7
    with pytest.raises(todos.PersonalToolError):
        todos.parse_day("someday")
    assert todos.parse_when("2027-03-01 09:30") == _local("2027-03-01 09:30").astimezone(UTC)
    assert todos.parse_when("2027-03-01T09:30") == _local("2027-03-01 09:30").astimezone(UTC)
    with pytest.raises(todos.PersonalToolError):
        todos.parse_when("at nine")


# --- the chat tools --------------------------------------------------------------------

def test_chat_adds_lists_and_completes_todos(client):
    added = handle_tool_request(ME, ToolRequest("add_todo", {"title": "Buy milk", "due": "today"}))
    assert added.card["status"] == "completed"
    assert "Buy milk" in added.card["summary"]
    listed = handle_tool_request(ME, ToolRequest("list_todos", {}))
    assert json.loads(listed.model_result)["data"]["todos"][0]["title"] == "Buy milk"
    done = handle_tool_request(ME, ToolRequest("complete_todo", {"title": "milk"}))
    assert done.card["status"] == "completed"
    with SessionLocal() as db:
        assert db.scalars(select(Todo)).one().done_at is not None


def test_chat_reminders_need_a_future_time(client):
    later = (datetime.now(todos.local_zone()) + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
    ok = handle_tool_request(ME, ToolRequest("add_reminder", {"text": "call mum", "when": later, "repeat": "weekly"}))
    assert ok.card["status"] == "completed"
    past = handle_tool_request(ME, ToolRequest("add_reminder", {"text": "x", "when": "2020-01-01 09:00"}))
    assert past.card["status"] == "failed" and "already passed" in past.final_text


def test_the_model_cannot_choose_whose_list_it_writes_to(client):
    handle_tool_request(ME, ToolRequest("add_todo", {"title": "mine", "owner": "someone-else"}))
    with SessionLocal() as db:
        assert db.scalars(select(Todo)).one().owner_id == "me-id"


def test_after_reading_the_web_a_new_todo_or_reminder_asks_first(client):
    outcome = handle_tool_request(ME, ToolRequest("add_todo", {"title": "call +1 555 0100"}), tainted="web")
    assert outcome.card["status"] == "awaiting_approval"
    with SessionLocal() as db:
        assert db.scalars(select(Todo)).all() == []
    # Reading the list still works without asking.
    assert handle_tool_request(ME, ToolRequest("list_todos", {}), tainted="web").card["status"] == "completed"


def test_ambiguous_completion_names_the_choices(client):
    for title in ("Pay electricity bill", "Pay water bill"):
        handle_tool_request(ME, ToolRequest("add_todo", {"title": title}))
    outcome = handle_tool_request(ME, ToolRequest("complete_todo", {"title": "bill"}))
    assert outcome.card["status"] == "failed"
    assert "electricity" in outcome.final_text and "water" in outcome.final_text


def test_the_same_repeating_reminder_is_kept_once(client):
    """Seen live: asked for 'every weekday at 8:30', the model called add_reminder for Friday and Monday."""
    zone = todos.local_zone()
    first = (datetime.now(zone) + timedelta(days=1)).strftime("%Y-%m-%d 08:30")
    second = (datetime.now(zone) + timedelta(days=4)).strftime("%Y-%m-%d 08:30")
    for when in (first, second):
        handle_tool_request(ME, ToolRequest("add_reminder", {"text": "Take my pills", "when": when, "repeat": "weekdays"}))
    again = handle_tool_request(ME, ToolRequest("add_reminder", {"text": "take my pills", "when": second, "repeat": "weekdays"}))
    assert "already set" in again.card["summary"]
    with SessionLocal() as db:
        assert len(db.scalars(select(Reminder)).all()) == 1


def test_a_repeating_reminder_that_starts_in_the_past_starts_at_the_next_time(client):
    """Seen live: 'every weekday at 8:30', asked after 8:30, came with today's 8:30."""
    zone = todos.local_zone()
    earlier = datetime.now(zone) - timedelta(minutes=30)
    outcome = handle_tool_request(ME, ToolRequest("add_reminder", {
        "text": "stand up", "when": earlier.strftime("%Y-%m-%d %H:%M"), "repeat": "daily"}))
    assert outcome.card["status"] == "completed"
    with SessionLocal() as db:
        due = aware(db.scalars(select(Reminder)).one().due_at)
    assert timedelta(hours=23) < due - datetime.now(UTC) <= timedelta(hours=24)


def test_a_weekday_reminder_never_starts_on_a_weekend(client):
    zone = todos.local_zone()
    day = datetime.now(zone) + timedelta(days=1)
    while day.weekday() != 5:  # next Saturday
        day += timedelta(days=1)
    handle_tool_request(ME, ToolRequest("add_reminder", {
        "text": "gym", "when": day.strftime("%Y-%m-%d 07:00"), "repeat": "weekdays"}))
    with SessionLocal() as db:
        due = aware(db.scalars(select(Reminder)).one().due_at).astimezone(zone)
    assert due.weekday() == 0 and due.hour == 7
