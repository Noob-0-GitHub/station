"""Handoff length tolerance and failure notices. Offline, fake agy."""

import json

from station.loop import Life
from test_agy import CID, NEW, fake_instance, read_calls, result, summary  # noqa: F401


def play(root, home, *steps, calls):
    script = [result("register", name="Nia Xu"), result("continue"), *steps]
    (home / "script.json").write_text(json.dumps(script))
    assert Life(root, echo=lambda *_: None).run(max_calls=calls) == "max_calls"
    return read_calls(home)


def test_slightly_long_handoff_is_used(fake_instance):  # noqa: F811
    root, home = fake_instance
    calls = play(root, home, summary("KEEP " + "x" * 31_000), result("continue", NEW), calls=3)
    assert [c["resume"] for c in calls] == [None, CID, CID, None]
    assert "KEEP x" in calls[-1]["prompt"]


def test_failed_handoffs_are_explained_once(fake_instance):  # noqa: F811
    root, home = fake_instance
    long = summary("x" * 32_001)
    calls = play(root, home, long, result("continue"), long, result("continue"), long, result("continue"), calls=5)
    told = [c["prompt"] for c in calls if "Your handoff to a new conversation failed" in c["prompt"]]
    assert len(told) == 1 and "32001 characters, over the limit of 32000" in told[0]
    assert not list((root / "inbox").glob("*.json"))


def test_handoff_that_does_not_fit_keeps_the_conversation(fake_instance, monkeypatch):  # noqa: F811
    from station import agy
    root, home = fake_instance
    monkeypatch.setattr(agy, "PROMPT_BYTES", 40_000)
    calls = play(root, home, summary("x" * 31_000), result("continue"), calls=3)
    assert [c["resume"] for c in calls] == [None, CID, CID, CID]
