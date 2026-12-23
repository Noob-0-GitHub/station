"""Bounded diagnostics: size limit, no content, failures recorded. Offline."""

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from station import agy_focus
from station.agy_pace import communicate
from station.diag import Diag
from station.loop import Life
from test_agy import fake_instance, result  # noqa: F401


def rows(directory):
    return [json.loads(line) for line in (directory / "diag.jsonl").read_text().splitlines()]


def test_size_is_bounded_and_private(tmp_path):
    d = Diag(tmp_path, max_bytes=2_000)
    for i in range(500):
        d.record("x", i=i)
    files = sorted(tmp_path.iterdir())
    assert [f.name for f in files] == ["diag.1.jsonl", "diag.jsonl"]
    assert all(f.stat().st_size <= 2_000 and f.stat().st_mode & 0o777 == 0o600 for f in files)
    assert rows(tmp_path)[-1]["i"] == 499
    d.record("big", text="y" * 50_000)
    assert "yyy" not in d.path.read_text()


def test_broken_target_never_raises(tmp_path):
    Diag(tmp_path / "missing").record("x")
    Diag(tmp_path).record("x", bad=object())


@pytest.mark.parametrize("error, outcome", [
    (subprocess.TimeoutExpired("agy", 15), "TimeoutExpired"),
    (subprocess.CalledProcessError(3, "agy"), "CalledProcessError")])
def test_failed_quota_check_says_why(tmp_path, monkeypatch, error, outcome):
    def run(*a, **k):
        raise error
    monkeypatch.setattr(agy_focus.subprocess, "run", run)
    agy = SimpleNamespace(command="offline", home=tmp_path, diag=Diag(tmp_path))
    assert agy_focus.fetch(agy) is None
    row = rows(tmp_path)[0]
    assert row["event"] == "quota_check" and row["outcome"] == outcome and row["seconds"] >= 0


def test_turn_is_recorded_without_content(fake_instance):  # noqa: F811
    root, home = fake_instance
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), result("continue")]))
    Life(root, echo=lambda *_: None).run(max_calls=2)
    log = rows(root / "state")
    calls = [r for r in log if r["event"] == "agy_call"]
    assert [c["outcome"] for c in calls] == ["ok", "ok"] and calls[1]["resumed"] and calls[1]["prompt_bytes"] > 0
    assert any(r["event"] == "quota_check" and r["outcome"] == "ok" for r in log)
    assert "Welcome to Station" not in (root / "state/diag.jsonl").read_text()


def test_trace_survives_a_timeout(tmp_path):
    trace = {}
    with pytest.raises(subprocess.TimeoutExpired):
        communicate([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, {}, "", .3, 0, False, trace)
    assert trace["seconds"] >= .3 and trace["hook"] is False
