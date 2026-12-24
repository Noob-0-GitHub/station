"""One request for an unreadable closing response; the turn itself is never replayed. Offline."""

import json

import pytest

from station.loop import Life
from test_agy import CID, NEW, fake_instance, read_calls, result  # noqa: F401


def bad():
    reply = result("continue")
    reply["response"] = "{oops"
    return reply


def play(root, home, *steps, max_calls=2):
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), *steps]))
    life = Life(root, echo=lambda *_: None)
    return life, life.run(max_calls=max_calls)


def test_closing_is_asked_for_once_without_the_input(fake_instance):  # noqa: F811
    root, home = fake_instance
    life, outcome = play(root, home, bad(), result("continue"))
    calls = read_calls(home)
    assert outcome == "max_calls" and [c["resume"] for c in calls] == [None, CID, CID]
    assert "could not read the closing response" in calls[2]["prompt"]
    assert "Welcome to Station" in calls[1]["prompt"] and "Welcome to Station" not in calls[2]["prompt"]
    state = life.store.load_state()
    assert not state.get("agy_in_flight") and state["threads"]["main"]["agy"]["turns"] == 2


@pytest.mark.parametrize("second", [bad(), "interrupted", result("continue", NEW)])
def test_second_failure_still_stops(fake_instance, second):  # noqa: F811
    root, home = fake_instance
    life, outcome = play(root, home, bad(), second)
    assert outcome == "agy_blocked" and len(read_calls(home)) == 3
    assert life.store.load_state()["agy_in_flight"]


def test_unfinished_turn_is_not_asked(fake_instance):  # noqa: F811
    root, home = fake_instance
    _, outcome = play(root, home, "interrupted", "interrupted", result("continue"))
    calls = read_calls(home)
    assert outcome == "max_calls" and len(calls) == 4  # recovery and a later retry, never a closing request
    assert not any("could not read the closing response" in c["prompt"] for c in calls)