"""Todo items with a date: off the board until that day, then there until dismissed. Offline."""

import datetime as dt
import json

import pytest

from station import clock
from station.notes import Todo
from station.runner import Runner
from test_agy import fake_instance, native_script, result, station_turn  # noqa: F401
from test_loop import make

DAY = dt.date(2026, 12, 23)


@pytest.fixture
def day(monkeypatch):
    def move(days):
        monkeypatch.setattr(clock, "today", lambda: DAY + dt.timedelta(days=days))
    move(0)
    return move


@pytest.fixture
def todo(tmp_path, day):
    return Todo(tmp_path / "todo.json", Runner(tmp_path), tmp_path)


def test_note_appears_on_its_day_and_stays_until_dismissed(todo, day):
    todo.tool("add", "groceries")
    assert todo.tool("add", "ask about the trip", date="2026-12-25") == "added #2; on the board from 2026-12-25"
    assert "trip" not in todo.render()
    assert "- later, 2026-12-25: #2 ask about the trip" in todo.tool("list")
    day(1)
    assert "trip" not in todo.render()
    for later in (2, 9):  # the day itself, then a week of not looking
        day(later)
        assert todo.render().splitlines()[0] == "- note for 2026-12-25: #2 ask about the trip"
        assert "overdue" not in todo.render()
    todo.tool("done", id=2)
    assert "note for" not in todo.render()


def test_today_works_and_a_future_note_can_be_dropped(todo):
    todo.tool("add", "now", date="2026-12-23")
    assert "note for 2026-12-23: #1 now" in todo.render()
    todo.tool("add", "later", date="2027-01-01")
    todo.tool("drop", id=2)
    assert "2027" not in todo.tool("list")


@pytest.mark.parametrize("date", ["2026-12-22", "2026-02-30", "tomorrow", "2027-1-1", "2027-01-01\n", 20270101])
def test_bad_dates_are_refused(todo, date):
    with pytest.raises(ValueError):
        todo.tool("add", "x", date=date)
    assert not todo.path.exists()


def test_date_only_goes_with_add_and_empty_means_none(todo):
    todo.tool("add", "plain", date="")
    assert "date" not in todo.load()["items"][0] and "- [ ] #1 plain" in todo.render()
    with pytest.raises(ValueError, match="only goes with add"):
        todo.tool("done", id=1, date="2027-01-01")
    todo.tool("done", id=1, date="")


def test_hand_edited_date_shows_rather_than_hides(todo):
    item = {"id": 1, "text": "odd", "status": "open", "created": "", "date": "next week"}
    todo.path.write_text(json.dumps({"next": 2, "items": [item]}))
    assert "#1 odd" in todo.render() and "#1 odd" in todo.tool("list")


def test_a_due_note_adds_no_alarm(tmp_path, day):
    life = make(tmp_path, [])
    life.state.update(status="registered", name="Lin")
    life.init_layout()
    life.focus_tool({"action": "view"})
    before = json.dumps(life.schedule_state()), life.schedule_tool({"action": "list"}).split("If you sleep")[0]
    assert life.run_tool({"name": "todo", "input": {"action": "add", "text": "hi", "date": "2026-12-23"}})[1] is False
    assert "note for 2026-12-23: #1 hi" in life.board.render(life.board_env())
    assert before == (json.dumps(life.schedule_state()), life.schedule_tool({"action": "list"}).split("If you sleep")[0])
    assert not life.inbox.peek() and not life.notices.list()


def test_native_note(fake_instance):  # noqa: F811
    today = clock.today().isoformat()
    _, calls = native_script(*fake_instance, [
        station_turn("todo", dict(action="add", text="see the moon", date=today)),
        station_turn("todo", dict(action="add", text="far away", date="2999-01-01")), result("continue")])
    due = f"note for {today}: #1 see the moon"
    assert due in calls[-2]["prompt"]  # delivered when the panel changed
    assert due not in calls[-1]["prompt"]  # a future note does not change today's panel
    assert "#2; on the board from 2999-01-01" in calls[-1]["prompt"] and "far away" not in calls[-1]["prompt"]
