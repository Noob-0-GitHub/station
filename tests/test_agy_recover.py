"""One automatic recovery after a broken turn: resend only an input that never reached the conversation. Offline."""
import json
import sys
import textwrap

import pytest

from station.loop import Life
from test_agy import CID, NEW, FAKE, fake_instance, read_calls, result, summary  # noqa: F401

FAIL = """
import time
base = Path('.gemini/antigravity-cli/conversations')
kind = step.get('fail') if isinstance(step, dict) else None
if kind:
    if kind.startswith('seen'):
        (base/((resume or 'created') + '.db-wal')).write_text('the input' + str(time.time_ns()))
    if kind.endswith('hang'):
        time.sleep(20)
    if kind.endswith('closed'):
        sys.exit(0)
    print(json.dumps(dict(event='result', result=dict(status='ERROR', error='fake-private-value'))), flush=True)
    sys.exit(1)
"""


def fail(kind):
    return {"fail": kind}


def play(fake_instance, steps, *, keep_alive, calls=2, rotate=20):
    root, home = fake_instance
    marker = "if isinstance(step, dict) and step.pop"
    text = FAKE.replace(marker, FAIL + marker)
    if keep_alive:
        head, body = text.split("frame = json.loads(sys.stdin.readline())")
        text = head + "for line in sys.stdin:\n" + textwrap.indent(
            "frame = json.loads(line)" + body + "\nsys.stdout.flush()\n", "    ")
    (root / "agy-fake").write_text(f"#!{sys.executable}\n" + text)
    base = home / ".gemini/antigravity-cli/conversations"
    base.mkdir(parents=True)
    (base / (CID + ".db")).write_text("old")
    (home / "script.json").write_text(json.dumps([result("register", name="Lin"), *steps]))
    life = Life(root, echo=lambda *_: None)
    life.cfg["agy"].update(keep_alive=keep_alive, rotate_after_turns=rotate, timeout_seconds=1)
    return life, home, life.run(max_calls=calls)


@pytest.mark.parametrize("keep_alive", [False, True])
@pytest.mark.parametrize("kind", ["error", "hang", "closed"])
def test_unseen_input_is_sent_again_once(fake_instance, keep_alive, kind):
    life, home, outcome = play(fake_instance, [fail(kind), result("continue")], keep_alive=keep_alive)
    calls = read_calls(home)
    assert outcome == "max_calls" and [c["resume"] for c in calls] == [None, CID, CID]
    assert calls[1]["prompt"] == calls[2]["prompt"]
    assert not life.store.load_state().get("agy_in_flight")


@pytest.mark.parametrize("keep_alive", [False, True])
@pytest.mark.parametrize("kind", ["seen error", "seen hang", "seen closed"])
def test_seen_input_is_never_sent_again(fake_instance, keep_alive, kind):
    life, home, outcome = play(fake_instance, [fail(kind), result("continue")], keep_alive=keep_alive)
    calls = read_calls(home)
    assert outcome == "max_calls" and [c["resume"] for c in calls] == [None, CID, CID]
    assert "Welcome to Station" in calls[1]["prompt"] and "Welcome to Station" not in calls[2]["prompt"]
    assert "never repeat a send" in calls[2]["prompt"]
    log = (home.parent / "state/log.jsonl").read_text()
    assert "agy_recovered" in log and "fake-private-value" not in log
    assert not life.store.load_state().get("agy_in_flight")


@pytest.mark.parametrize("keep_alive", [False, True])
@pytest.mark.parametrize("first,second", [("error", "error"), ("error", "seen error"), ("seen error", "error"),
                                          ("seen hang", "seen closed")])
def test_second_failure_is_retried_once_more(fake_instance, keep_alive, first, second):
    life, home, outcome = play(fake_instance, [fail(first), fail(second), result("continue")], keep_alive=keep_alive)
    calls = read_calls(home)
    assert outcome == "max_calls" and [c["resume"] for c in calls] == [None, CID, CID, CID]
    unseen = first == second == "error"
    assert ("Welcome to Station" in calls[3]["prompt"]) is unseen
    assert ("never repeat a send" in calls[3]["prompt"]) is not unseen
    assert not life.store.load_state().get("agy_in_flight")


@pytest.mark.parametrize("kind,ok", [("error", True), ("seen error", False)])
def test_new_conversation_after_a_handoff(fake_instance, kind, ok):
    steps = [result("continue"), summary(), fail(kind), result("continue", NEW)]
    life, home, outcome = play(fake_instance, steps, keep_alive=False, calls=3, rotate=2)
    assert outcome == ("max_calls" if ok else "agy_blocked")
    assert len(read_calls(home)) == (5 if ok else 4)


def test_unreadable_history_counts_as_seen(fake_instance, monkeypatch):
    from station import agy
    monkeypatch.setattr(agy, "_snapshot", lambda *_: None)
    _, home, outcome = play(fake_instance, [fail("error"), result("continue")], keep_alive=False)
    assert outcome == "max_calls" and "never repeat a send" in read_calls(home)[2]["prompt"]


def test_registration_is_not_recovered(fake_instance):
    root, home = fake_instance
    (home / "script.json").write_text(json.dumps(["interrupted", result("register", name="Lin")]))
    assert Life(root, echo=lambda *_: None).run(max_calls=1) == "agy_blocked"
    assert len(read_calls(home)) == 1


@pytest.mark.parametrize("keep_alive", [False, True])
@pytest.mark.parametrize("kinds", [["error"] * 3, ["seen error"] * 3, ["error", "seen error", "error"]])
def test_third_failure_stops(fake_instance, keep_alive, kinds):
    life, home, outcome = play(fake_instance, [*map(fail, kinds), result("continue")], keep_alive=keep_alive)
    assert outcome == "agy_blocked" and len(read_calls(home)) == 4
    assert life.store.load_state()["agy_in_flight"] is True
    assert Life(home.parent, echo=lambda *_: None).run(max_calls=1) == "agy_blocked"


@pytest.mark.parametrize("keep_alive", [False, True])
def test_steps_before_a_hang_count_as_seen(fake_instance, monkeypatch, keep_alive):
    step = "    print(json.dumps(dict(event='step_update', step_update=dict(step_type='TOOL'))), flush=True)\n"
    marker = "    if kind.endswith('hang'):"
    monkeypatch.setitem(globals(), "FAIL", FAIL.replace(marker, step + marker))
    _, home, outcome = play(fake_instance, [fail("hang"), result("continue")], keep_alive=keep_alive)
    assert outcome == "max_calls" and "never repeat a send" in read_calls(home)[2]["prompt"]


def test_handoff_has_its_own_time_limit(fake_instance, monkeypatch):
    from station import agy
    monkeypatch.setattr(agy, "SUMMARY_SECONDS", 1)
    root, home = fake_instance
    steps = [result("continue"), fail("hang"), result("continue"), result("continue")]
    life, home, outcome = play(fake_instance, steps, keep_alive=False, calls=4, rotate=2)
    assert outcome == "max_calls" and len(read_calls(home)) == 5  # asked once, not again on the next turn