"""Scripts that return decisions, wait entries, deferral, and alarms that return to their thread."""

import json
import time

import pytest

from station import hooks
from station.runner import Runner
from station.schedule import due, next_wake

from test_loop import make, use


def say(**d):
    return "echo '" + json.dumps(d) + "'"


def play(tmp_path, *steps, calls=None, cfg=None):
    life = make(tmp_path, [[use("register", "r", name="Lin")], *steps, [use("bash", "end", command="true")]])
    life.cfg["schedule"].update(cfg or {})
    assert life.run(max_calls=calls or len(steps) + 2) == "max_calls"
    return life


SLEEP = [use("schedule", "z", action="sleep")]


def woke(life):
    return life.llm.requests[-1]["messages"][-1]["content"][0]["text"]


@pytest.mark.parametrize("bad", ["", "wake", "[]", '{"decision":"judge"}', '{"decision":["wake"]}', '{"decision":"defer"}',
                                 '{"decision":"defer","minutes":true}', '{"decision":"defer","minutes":NaN}',
                                 '{"decision":"skip","handoff":"x"}', '{"decision":"skip","complete":1}',
                                 '{"decision":"wake","handoff":5}'])
def test_bad_decisions(bad):
    with pytest.raises(ValueError):
        hooks.parse(bad)


def test_script_failures_wake_and_stderr_is_only_diagnostic(tmp_path):
    r = Runner(tmp_path)
    ok = hooks.run(r, {"script": "echo noise >&2; " + say(decision="skip")}, 5, {})
    assert ok["decision"] == "skip"
    for command in ("exit 0", "echo oops >&2; exit 3", say(decision="skip") + "; exit 1"):
        d = hooks.run(r, {"script": command}, 5, {})
        assert d["decision"] == "wake" and d["failed"]
    assert "timed out" in hooks.run(r, {"script": "sleep 5"}, 0.1, {})["detail"]
    # A plain hook is never parsed: exit 0 skips whatever it prints.
    assert hooks.run(r, {"hook": say(decision="wake")}, 5, {})["decision"] == "skip"


def test_script_skips_with_a_memo_then_wakes_with_a_handoff(tmp_path):
    script = f"[ -f f ] || {{ touch f; {say(decision='skip', memo='all quiet')}; exit; }}; {say(decision='wake', handoff='look at x')}"
    life = play(tmp_path, [use("schedule", "s", action="interval", minutes=0.002, script=script)], SLEEP)
    assert "look at x" in woke(life)
    assert "all quiet" in json.dumps(life.llm.requests[-1]["messages"][-1])


def test_defer_asks_again_and_keeps_a_one_off(tmp_path):
    script = f"echo x >> n; [ $(wc -l < n) -ge 3 ] && {say(decision='wake', handoff='third')} || {say(decision='defer', minutes=0.001)}"
    life = play(tmp_path, [use("schedule", "s", action="interval", minutes=0.002, once=True, script=script)], SLEEP)
    assert "third" in woke(life)
    assert life.state["threads"]["main"]["interval"] is None
    assert (life.home / "n").read_text().count("x") == 3


def test_endless_defer_is_capped(tmp_path):
    life = play(tmp_path, [use("schedule", "s", action="interval", minutes=0.002, script=say(decision="defer", minutes=0.001))],
                SLEEP, cfg={"max_defer_minutes": 0.003})
    assert "kept deferring" in woke(life)


def test_one_long_defer_cannot_pass_the_cap(tmp_path):
    life = play(tmp_path, [use("schedule", "s", action="interval", minutes=0.002, script=say(decision="defer", minutes=9999))],
                SLEEP, cfg={"max_defer_minutes": 0.003})
    assert "kept deferring" in woke(life)


def test_wait_wakes_once_when_the_check_holds(tmp_path):
    life = play(tmp_path, [use("schedule", "i", action="interval", minutes=0),
                           use("schedule", "s", action="wait", minutes=0.002, within=5, note="build",
                               hook="echo x >> n; [ $(wc -l < n) -lt 3 ]")], SLEEP)
    assert "wait #1" in woke(life) and "build" in woke(life)
    assert life.state["schedule"]["waits"] == []


def test_wait_deadline_wakes_without_running_the_check(tmp_path):
    life = play(tmp_path, [use("schedule", "i", action="interval", minutes=0),
                           use("schedule", "s", action="wait", minutes=5, within=0.002, hook="touch ran; exit 0")], SLEEP)
    assert "deadline passed" in woke(life) and not (life.home / "ran").exists()
    assert life.state["schedule"]["waits"] == []


def test_wait_can_finish_without_waking(tmp_path):
    life = play(tmp_path, [use("schedule", "i", action="interval", minutes=0.02),
                           use("schedule", "s", action="wait", minutes=0.002, within=5,
                               script=say(decision="skip", complete=True, memo="passed"))], SLEEP)
    assert life.state["schedule"]["waits"] == [] and "interval" in woke(life)
    assert "passed" in json.dumps(life.llm.requests[-1]["messages"][-1])


def test_wait_arguments(tmp_path):
    life = make(tmp_path, [])
    for bad in ({"minutes": 1, "within": 5}, {"minutes": 1, "hook": "x"}, {"within": 5, "hook": "x"},
                {"minutes": 1, "within": 5, "hook": "x", "script": "y"}):
        with pytest.raises(ValueError):
            life.schedule_tool({"action": "wait", **bad})
    with pytest.raises(ValueError):
        life.schedule_tool({"action": "interval", "minutes": 5, "return_here": True})
    life.schedule_tool({"action": "wait", "minutes": 1, "within": 5, "hook": "x"})
    assert "wait #1" in life.schedule_tool({"action": "list"})
    life.schedule_tool({"action": "remove", "id": 1})
    assert life.state["schedule"]["waits"] == []


def test_alarm_returns_to_its_thread(tmp_path):
    life = play(tmp_path,
                [use("focus", "n", action="new", title="Build")],
                [use("schedule", "s", action="wait", minutes=0.002, within=5, hook="exit 1", return_here=True)],
                [use("focus", "b", action="switch", id="main", bookmark="check the linker")],
                [use("schedule", "i", action="interval", minutes=0)], SLEEP)
    assert life.state["current"] == "t1" and "brought you back to t1" in woke(life)
    assert "check the linker" in woke(life)
    assert "Build" in json.dumps(life.llm.requests[-1]["messages"][0])


def test_closed_thread_leaves_you_where_you_are(tmp_path):
    life = play(tmp_path,
                [use("focus", "n", action="new", title="Build")],
                [use("schedule", "s", action="wait", minutes=0.002, within=5, hook="exit 1", return_here=True)],
                [use("focus", "b", action="close")],
                [use("schedule", "i", action="interval", minutes=0)], SLEEP)
    assert life.state["current"] == "main" and "is closed" in woke(life)


def test_deferral_replaces_the_next_time():
    entry = {"id": 1, "expr": "0 0 1 1 *", "last": 0, "defer": 50}
    s = {"cron": [entry], "waits": [{"last": 0, "minutes": 1, "deadline": 40}], "morning_last": 0}
    assert next_wake(s, None, 0, 0) == 40
    assert [k for _, k, _ in due(s, {"minutes": 1}, 0, 0, 55, defer=52)] == ["interval", "wait", "cron"]


def test_report(tmp_path):
    life = play(tmp_path, [use("schedule", "s", action="interval", minutes=0.002, script="echo secret-output")], SLEEP)
    out = hooks.report(life.state, time.time())
    assert "script: echo secret-output" in out and "1 failures in a row" in out
    assert hooks.report({"threads": {}}, 0) == "no alarm has a hook or script"
