"""agy resumes a conversation with the agent definition it started with, so a changed one needs a new conversation."""
import json

from station import agy
from station.loop import Life
from test_agy import CID, NEW, fake_instance, read_calls, result, summary  # noqa: F401


def run(root, home, steps, calls):
    (home / "script.json").write_text(json.dumps(steps))
    assert Life(root, echo=lambda *_: None).run(max_calls=calls) == "max_calls"
    return json.loads((root / "state/state.json").read_text())["threads"]["main"]["agy"]


def start(root, home):
    text = (root / "station.yaml").read_text()
    (root / "station.yaml").write_text(text.replace("rotate_after_turns: 2", "rotate_after_turns: 20"))
    return run(root, home, [result("register", name="Lin"), result("continue")], 2)


def test_changed_agent_file_starts_a_new_conversation_once(fake_instance, monkeypatch):
    root, home = fake_instance
    before = start(root, home)
    monkeypatch.setattr(agy, "INSTRUCTIONS", agy.INSTRUCTIONS + "\nNew paragraph.")
    after = run(root, home, [summary(), result("continue", NEW), result("continue", NEW)], 2)
    assert [c["resume"] for c in read_calls(home)] == [None, CID, CID, None, NEW]
    assert after["agent_version"] != before["agent_version"] and after["conversation"] == NEW


def test_unchanged_agent_file_keeps_the_conversation_across_restarts(fake_instance):
    root, home = fake_instance
    start(root, home)
    run(root, home, [result("continue")], 1)
    assert [c["resume"] for c in read_calls(home)] == [None, CID, CID]


def test_state_from_before_versions_rotates(fake_instance):
    root, home = fake_instance
    start(root, home)
    path = root / "state/state.json"
    state = json.loads(path.read_text())
    del state["threads"]["main"]["agy"]["agent_version"]
    path.write_text(json.dumps(state))
    assert run(root, home, [summary(), result("continue", NEW)], 1)["agent_version"]


def test_failed_handoff_does_not_claim_the_new_version(fake_instance, monkeypatch):
    root, home = fake_instance
    before = start(root, home)
    monkeypatch.setattr(agy, "INSTRUCTIONS", agy.INSTRUCTIONS + "\nNew paragraph.")
    kept = run(root, home, ["interrupted", result("continue")], 1)
    assert kept["conversation"] == CID and kept["agent_version"] == before["agent_version"]
    after = run(root, home, [result("continue"), result("continue"), summary(), result("continue", NEW)], 3)  # asked again after a few turns
    assert after["conversation"] == NEW and after["agent_version"] != before["agent_version"]