"""`station log`: whitelisted events and fields only, bounded, and nothing written. Offline."""

import gzip
import json
import time

import pytest

from station import event_log
from station.cli import main
from station.diag import Diag
from station.store import Store
from test_agy import fake_instance, native_script, result  # noqa: F401

LEAK = "PRIVATE sk-abcdefgh12345678"


def write(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r) + "\n" for r in rows)
    path.write_bytes(gzip.compress(data.encode()) if path.suffix == ".gz" else data.encode())


def run(root, capsys, *args):
    assert main(["--root", str(root), "log", *args]) == 0
    return capsys.readouterr().out


def test_events_from_both_logs_in_time_order(tmp_path, capsys):
    now = time.time()
    write(tmp_path / "state/log.jsonl",
          {"ts": now - 50, "kind": "wake", "reasons": ["cron #3 0 9 * * 1-5: " + LEAK + ".", "the 90-minute interval: x.",
                                                      "The daily wake at 08:00.", LEAK]},
          {"ts": now - 20, "kind": "llm_error", "error": LEAK, "error_kind": "quota", "attempt": 2},
          {"ts": now - 10, "kind": "rest", "thread": "main"})
    write(tmp_path / "state/diag.jsonl",
          {"ts": now - 30, "event": "quota_check", "outcome": "ok", "seconds": 1.5,
           "left": {"gemini": {"weekly": 40, "five_hour": None}, LEAK: {"weekly": 1}}},
          {"ts": now - 5, "event": "agy_call", "outcome": "timeout", "seconds": 9, "status": LEAK, "invocations": [LEAK]},
          {"ts": now - 4, "event": "agy_call", "outcome": "ok"})
    out = run(tmp_path, capsys)
    lines = out.splitlines()
    assert [x.split()[2] for x in lines] == ["wake", "quota", "failure", "sleep", "failure"]
    assert "reasons: cron #3 0 9 * * 1-5, 90-minute interval, daily wake, other" in lines[0]
    assert "left: gemini weekly 40%" in lines[1] and "error kind: quota; attempt: 2" in lines[2]
    rows = [json.loads(x) for x in run(tmp_path, capsys, "--json").splitlines()]
    assert set(rows[-1]) == {"ts", "kind", "event", "outcome", "seconds"}
    assert "PRIVATE" not in out + json.dumps(rows)
    assert len(run(tmp_path, capsys, "-n", "2").splitlines()) == 2
    assert "sleep" in run(tmp_path, capsys, "--kind", "sleep") and "woke" not in run(tmp_path, capsys, "--kind", "sleep")


def test_every_field_refuses_text(tmp_path, capsys):
    """Private text in any field of any event, listed or not, never comes out."""
    for source, name in (("log", "kind"), ("diag", "event")):
        for bad in (LEAK, [LEAK], {LEAK: LEAK}, {"gemini": {"weekly": LEAK}}):
            rows = []
            for event, (_, _, fields) in event_log.EVENTS[source].items():
                keys = [*fields, "error", "output", "text", "note", "why", "status", "detail"]
                rows.append({"ts": time.time(), name: event, **dict.fromkeys(keys, bad)})
            rows += [{"ts": time.time(), name: k, "text": LEAK} for k in ("text", "event", "exit", "register", LEAK)]
            write(tmp_path / f"state/{source}.jsonl", *rows)
            shown = run(tmp_path, capsys, "-n", "1000") + run(tmp_path, capsys, "-n", "1000", "--json")
            assert shown and "PRIVATE" not in shown and "sk-" not in shown


def test_real_writers_are_covered(tmp_path, capsys):
    store = Store(tmp_path / "state")
    store.log("hook", wake="cron", code=1, output=LEAK)
    store.log("hook", wake="event", id=4, decision="defer", code=0, failed=False, output=LEAK)
    store.log("wake", reasons=["wait #5: " + LEAK + ".", "on #6 private.name: " + LEAK + "."])
    store.log("restart", since=1, reason="crashed (ValueError), exit code 1", down=12.345)
    store.log("model_call_slow", model="codex/gpt-6.1-sol", seconds=70, retries=[{"error": LEAK, "wait": 2}])
    store.log("model_call_slow", model="codex/gpt-6.1-sol", seconds=70, retries=[])
    Diag(tmp_path / "state").record("quota_estimate", pool="gemini", used=True, age=60, left=39.3)
    out = run(tmp_path, capsys)
    assert "wake: event; id: 4; code: 0; decision: defer; failed: no" in out
    assert "reasons: wait #5, on #6)" in out and "private.name" not in out
    assert "wake: cron; code: 1" in out and "reason: crashed; down: 12.35 s" in out
    assert out.count("model call needed retries") == 1 and "retries: 1" in out
    assert "used: yes; age: 60 s" in out and "PRIVATE" not in out


def test_archives_are_used_only_when_needed_and_damage_is_skipped(tmp_path, capsys):
    now, state = time.time(), tmp_path / "state"
    rows = [{"ts": now - 100 + i, "kind": "rest", "thread": f"t{i}"} for i in range(6)]
    write(state / "logs/log-20261201-000000.jsonl.gz", rows[0], rows[1])
    write(state / "logs/recovered-20261202-000000.jsonl.gz", rows[2], rows[3])
    write(state / "log.jsonl.rotating", rows[2], rows[3])  # the same rows, after an interrupted rotation
    write(state / "log.jsonl", rows[4], rows[5])
    with open(state / "log.jsonl", "a") as f:
        f.write('[1]\n{"ts": "x", "kind": "rest"}\n{"ts": NaN, "kind": "rest"}\n{"ts": 1, "ki')
    threads = [json.loads(x)["thread"] for x in run(tmp_path, capsys, "--json").splitlines()]
    assert threads == ["t0", "t1", "t2", "t3", "t4", "t5"]
    (state / "logs/log-20261201-000000.jsonl.gz").write_bytes(b"not gzip")
    assert len(run(tmp_path, capsys, "-n", "4").splitlines()) == 4
    assert len(run(tmp_path, capsys).splitlines()) == 4


def test_since_and_limits(tmp_path, capsys):
    now = time.time()
    write(tmp_path / "state/log.jsonl", {"ts": now - 7200, "kind": "rest"}, {"ts": now, "kind": "rest"})
    assert len(run(tmp_path, capsys, "--since", "1h").splitlines()) == 1
    assert main(["--root", str(tmp_path), "log", "-n", "0"]) == 2
    with pytest.raises(SystemExit):
        main(["--root", str(tmp_path), "log", "--since", "soon"])


def test_nothing_is_created(tmp_path, capsys):
    assert "no matching events" in run(tmp_path / "root", capsys)
    assert not (tmp_path / "root").exists()
    write(tmp_path / "state/log.jsonl", {"ts": time.time(), "kind": "rest"})
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    run(tmp_path, capsys)
    assert before == {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}


def test_after_a_native_run(fake_instance, capsys):  # noqa: F811
    root, _ = fake_instance
    native_script(*fake_instance, [result("continue")])
    out = run(root, capsys)
    assert "quota check (outcome: ok" in out and "final continue" not in out
