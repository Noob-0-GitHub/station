"""Thread bookmarks: kept on the thread being left, shown on return and in the panel. Offline."""

import copy
import json

import pytest

from station.loop import Life
from test_agy import NEW, fake_instance, native_script, result, station_turn  # noqa: F401
from test_loop import make, use


@pytest.fixture
def life(tmp_path):
    obj = make(tmp_path, [])
    obj.cfg["memory"]["enabled"] = False
    obj.state.update(status="registered", name="Lin")
    obj.init_layout()
    obj.store.append_history("main", {"role": "user", "content": [{"type": "text", "text": "hello"}]})
    return obj


def focus(life, **args):
    text = life.focus_tool(args)
    return text, (life.apply_switch() if life.pending_switch else None)


def tail(history):
    return " ".join(b["text"] for b in history[-1]["content"])


def test_bookmark_stays_on_the_thread_left_and_returns_with_it(life):
    _, opened = focus(life, action="new", title="Story", bookmark="Reading mail;\n next: reply to B")
    assert life.state["threads"]["main"]["bookmark"]["text"] == "Reading mail; next: reply to B"
    assert "bookmark" not in life.state["threads"]["t1"] and "Reading mail" not in tail(opened)
    assert "  bookmark (set " in life._panel_threads() and "next: reply to B" in life._panel_threads()
    _, back = focus(life, action="switch", id="main", bookmark="Scene 2 drafted; next: the ending", context="Tea first.")
    assert "Context from t1: Tea first." in tail(back) and "Your bookmark in this thread (set " in tail(back)
    assert "next: reply to B" in tail(back) and "the ending" not in tail(back)
    _, again = focus(life, action="switch", id="t1")
    assert "next: the ending" in tail(again)
    _, closed = focus(life, action="close", context="Done.")
    assert "next: reply to B" in tail(closed) and "the ending" not in life._panel_threads()


def test_bookmark_actions_set_show_and_clear_without_switching(life):
    focus(life, action="new", title="A")
    assert focus(life, action="bookmark")[0] == "Thread t1 bookmark is empty."
    assert "check the tests" in focus(life, action="bookmark", bookmark="check the tests")[0]
    focus(life, action="bookmark", id="main", bookmark="main note")
    assert "check the tests" in focus(life, action="bookmark", bookmark="")[0]  # an empty placeholder never clears
    saved = Life(life.root, echo=lambda *_: None).state["threads"]
    assert saved["t1"]["bookmark"]["text"] == "check the tests" and saved["main"]["bookmark"]["text"] == "main note"
    assert focus(life, action="unbookmark", id="main")[0] == "Thread main bookmark is empty."
    assert "bookmark" not in life.store.load_state()["threads"]["main"] and life.state["current"] == "t1"


@pytest.mark.parametrize("args", [
    dict(action="new", title="A", bookmark="x" * 301), dict(action="new", title="A", bookmark=5),
    dict(action="switch", id="t9", bookmark="x"), dict(action="new", title="", bookmark="x"),
    dict(action="new", title="A", provider="nope", model="x", bookmark="x"),
    dict(action="bookmark", id="t9", bookmark="x"), dict(action="bookmark", bookmark="x", context="y"),
    dict(action="close", bookmark="x"), dict(action="model", bookmark="x"), dict(action="unbookmark", bookmark="x")])
def test_refused_bookmarks_change_nothing(life, args):
    before = copy.deepcopy(life.state)
    with pytest.raises(ValueError):
        life.focus_tool(args)
    assert life.state == before and life.pending_switch is None


def test_calls_without_a_bookmark_are_unchanged(life):
    focus(life, action="new", title="A", bookmark="")
    _, back = focus(life, action="switch", id="main", bookmark=None)
    assert "ookmark" not in tail(back) + life._panel_threads() + json.dumps(life.state["threads"])


def test_long_bookmark_is_cut_in_the_panel_only(life):
    focus(life, action="bookmark", bookmark="y" * 300)
    assert "y" * 121 not in life._panel_threads() and "…" in life._panel_threads()
    focus(life, action="new", title="A")
    assert "y" * 300 in tail(focus(life, action="switch", id="main")[1])


def test_through_the_model_loop(tmp_path):
    life = make(tmp_path, [
        [use("register", "r", name="Lin")],
        [use("focus", "f1", action="new", title="A", bookmark="halfway through the list")],
        [use("focus", "f2", action="switch", id="main")],
        [use("bash", "b", command="true")]])
    life.cfg["memory"]["enabled"] = False
    life.run(max_calls=4)
    last = life.llm.requests[3]["messages"][-1]["content"]
    assert any("Your bookmark in this thread" in str(b.get("text")) for b in last[:-1])
    assert "halfway through the list" in last[-1]["text"]  # the board


def test_native_bookmark(fake_instance):  # noqa: F811
    life, calls = native_script(*fake_instance, [
        station_turn("focus", dict(action="new", title="Sky", bookmark="log Venus next")),
        station_turn("focus", dict(action="bookmark", bookmark="waiting for dusk"), NEW),
        station_turn("focus", dict(action="switch", id="main"), NEW),
        result("continue")])
    assert "waiting for dusk" in calls[3]["prompt"]
    assert "Your bookmark in this thread" in calls[-1]["prompt"] and "log Venus next" in calls[-1]["prompt"]
