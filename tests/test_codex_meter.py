import io
import json
import time
import urllib.error

import pytest

from station import api, codex_meter as m, credits
from station.cli import main
from station.config import DEFAULTS
from station.ledger import Ledger
from station.store import Store

from test_loop import make

T = 1_800_000_000


def payload(five=3, week=59, reset=T + 9999):
    return {"plan_type": "plus", "rate_limit": {
        "primary_window": {"used_percent": five, "limit_window_seconds": 18000, "reset_at": reset},
        "secondary_window": {"used_percent": week, "limit_window_seconds": 604800, "reset_at": reset}}}


class Opener:
    def __init__(self, result):
        self.result = result

    def open(self, request, timeout):
        self.request = request
        if isinstance(self.result, Exception):
            raise self.result
        return io.BytesIO(json.dumps(self.result).encode())


@pytest.fixture
def cfg(tmp_path):
    path = tmp_path / "codex.json"
    path.write_text(json.dumps({"version": 1, "access_token": "fixture-token", "expires_at": time.time() + 9999,
                                "base_url": "https://chatgpt.com/backend-api/codex",
                                "headers": {"ChatGPT-Account-Id": "acct-private"}}))
    path.chmod(0o600)
    return {"model": "gpt-6.3-astra", "codex": {"token_file": str(path)}}


def test_fetch_record_report(tmp_path, cfg):
    opener = Opener(payload())
    row = m.fetch(cfg, opener)
    assert opener.request.full_url == m.URL and opener.request.get_method() == "GET"
    assert row["five_hour_used"] == 3 and row["weekly_used"] == 59
    assert "private" not in str(row) and "fixture-token" not in str(row)
    m.record(tmp_path, T, row)
    m.record(tmp_path, T + 3600, {"error": "http_401"})
    view = m.report(tmp_path, T + 3600, 1)
    assert view["latest"]["ts"] == T and not view["stale"] and view["last_error"] == "http_401"
    text = "\n".join(m.lines(view, T + 3600))
    assert "weekly 41% left" in text and "no reading (http_401)" in text
    assert "has reset" in m.lines(m.report(tmp_path, T + 10000), T + 10000)[0]
    m.record(tmp_path, T + 91 * 86400, row)
    assert len(m.report(tmp_path, T + 91 * 86400, 365)["samples"]) == 1


@pytest.mark.parametrize("result, code", [
    (urllib.error.HTTPError("u", 429, "x", {}, None), "http_429"), (OSError("x"), "network"), ({}, "invalid_response")])
def test_fetch_errors(cfg, result, code):
    assert m.fetch(cfg, Opener(result))["error"] == code


def test_expired_token_is_not_sent(cfg, tmp_path):
    path = tmp_path / "codex.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "expires_at": 1}))
    opener = Opener(payload())
    assert m.fetch(cfg, opener)["error"] == "auth" and not hasattr(opener, "request")


def test_cli(tmp_path, cfg, monkeypatch, capsys):
    (tmp_path / "station.yaml").write_text(json.dumps({
        "provider": "codex", **cfg, "credits": {"allowances": {"daily": 1, "weekly": 17.5}}}))
    monkeypatch.setattr(m, "fetch", lambda config: m.parse(payload(reset=int(time.time()) + 999)))
    base = ["--root", str(tmp_path), "credits"]
    assert main(base + ["--sample"]) == 0
    assert main(base) == 0
    assert "weekly 41% left" in capsys.readouterr().out
    assert main(base + ["--days", "7", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["codex"]["samples"][0]["weekly_used"] == 59


def test_exempt_provider_is_recorded_but_never_limits(tmp_path):
    ledger = Ledger(tmp_path / "l.db")
    ledger.add("model", provider="agy", credits=9.0)
    ledger.add("openai", credits=0.5)
    base = {**DEFAULTS["credits"], "allowances": {"daily": 1, "weekly": 17.5}}
    with pytest.raises(api.ApiError):
        api.check_limit({"credits": base}, ledger)
    st = credits.status(ledger, {**base, "exempt": ["agy"]}, time.time())["daily"]
    assert st["ratio"] == 9.5 and st["limited"] == 0.5
    api.check_limit({"credits": {**base, "exempt": ["agy"]}}, ledger)
    ledger.add("openai", credits=2.0)  # everything else still counts
    with pytest.raises(api.ApiError):
        api.check_limit({"credits": {**base, "exempt": ["agy"]}}, ledger)
    with pytest.raises(ValueError):
        credits.validate({**base, "exempt": "agy"})


def test_loop_does_not_warn_or_pause_for_exempt(tmp_path, monkeypatch):
    life = make(tmp_path, [])
    life.cfg["credits"]["exempt"] = ["agy"]
    life.state["status"] = "registered"
    life.store.ledger.add("model", provider="agy", credits=99.0)
    monkeypatch.setattr(life, "_pause", lambda s: pytest.fail("paused"))
    life.credit_gate([])
    life.check_credits()
    assert life._panel_credits() is None and not life.state.get("credit_noticed")


def test_usage_warns_only_for_current_low_codex_windows(tmp_path):
    life = make(tmp_path, [])
    life.cfg["provider"] = "codex"
    life.cfg["credits"]["enabled"] = False
    now = int(time.time())
    for age, reset, expected in ((m.STALE + 1, now + 500, False), (5, now - 1, False), (0, now + 500, True)):
        m.record(tmp_path / "state", now - age, {"five_hour_used": 80, "five_hour_reset": reset,
                                               "weekly_used": 20, "weekly_reset": now + 500})
        board = life.board.render({})
        assert ("Codex five-hour" in board) is expected
        assert "Codex weekly" not in board
    assert "20% left" in board and "## credits" not in board
