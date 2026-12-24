"""Subscription pricing at the public credit and ledger boundaries."""

import sqlite3

import pytest

from station import credits
from station.cli import main
from station.config import DEFAULTS
from station.ledger import Ledger
from test_loop import make


def test_model_factor_is_scoped_to_provider_and_exact_effort_wins():
    cfg = {"factor": {
        "codex": {"default": 20 / 354, "models": {"gpt-6.3-astra": 20 / 435}},
        "agy": {"default": 0.1, "models": {"gemini-helium": 0.2, "gemini-helium-low": 0.3}},
        "other": 0.5,
    }}
    assert credits.factor(cfg, "codex", "gpt-6.3-astra") == 20 / 435
    assert credits.factor(cfg, "openai", "gpt-6.3-astra") == 1
    assert credits.factor(cfg, "codex", "gpt-6.3-astra-high") == 20 / 354
    assert credits.factor(cfg, "codex") == 20 / 354
    assert credits.factor(cfg, "agy", "gemini-helium-low") == 0.3
    assert credits.factor(cfg, "agy", "gemini-helium-xhigh") == 0.2
    assert credits.factor(cfg, "agy", "gemini-helium-unknown") == 0.1
    assert credits.factor(cfg, "other", "anything") == 0.5


@pytest.mark.parametrize("bad", [
    None, [], {1: 1}, {"": 1}, {"codex": True}, {"agy": -1}, {"openai": float("nan")},
    {"agy": {"models": {}}}, {"agy": {"default": 1, "model": {}}},
    {"agy": {"default": 1, "models": []}}, {"agy": {"default": 1, "models": {" ": 1}}},
    {"agy": {"default": 1, "models": {"unused": float("inf")}}},
])
def test_invalid_factors_rejected_before_calls(bad):
    with pytest.raises(ValueError, match="credits.factor"):
        credits.validate({"enabled": False, "factor": bad})


def test_v1_history_is_not_repriced_when_new_calls_store_their_factor(tmp_path):
    path = tmp_path / "ledger.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE spend (id INTEGER PRIMARY KEY, ts REAL, service TEXT, provider TEXT,
                model TEXT, kind TEXT, thread TEXT, what TEXT, units TEXT, tokens INTEGER,
                list_usd REAL, paid_usd REAL, credits REAL, source TEXT);
            PRAGMA user_version = 1;
            INSERT INTO spend (ts, service, units, list_usd, credits) VALUES (1, 'model', '{}', 2, 0.75);
        """)
    Ledger(path).add("model", list_usd=2, factor=0.25, credits=0.5, source="judge")
    old, new = Ledger(path).rows()
    assert old["factor"] is None and old["credits"] == 0.75
    assert new["factor"] == 0.25 and new["credits"] == 0.5
    assert Ledger(path).total(0) == 1.25


def test_actual_route_and_provider_list_price_determine_resident_charge(tmp_path):
    life = make(tmp_path, [])
    life.state["status"] = "registered"
    provider = "claude-subscription-directsdk-experimental"
    life.cfg["credits"]["factor"] = {
        provider: {"default": 20 / 925, "models": {"claude-sonnet-5-6": 20 / 630.39}},
    }
    life.last_route = {"provider": provider, "model": "claude-sonnet-5-6"}
    life.record_usage({"input_tokens": 10, "list_usd": 2.0}, kind="compress")
    life.cfg["credits"]["factor"][provider] = 0.5
    life.record_usage({"list_usd": 1.0})
    first, second = life.store.ledger.rows()
    assert first["factor"] == 20 / 630.39 and first["credits"] == 40 / 630.39
    assert first["list_usd"] == 2 and first["paid_usd"] == 0
    assert second["factor"] == second["credits"] == 0.5


@pytest.mark.parametrize("model,expected", [
    ("claude-sonnet-5-6", {"input": 2, "output": 10, "cache_write_5m": 2.5,
                           "cache_write_1h": 4, "cache_read": 0.1}),
    *(("gemini-helium" + suffix, {"input": 1.5, "cache_read": 0.075, "output": 7.5})
      for suffix in ("", "-low", "-medium", "-high", "-xhigh")),
])
def test_missing_provider_list_price_uses_standard_rates(model, expected):
    assert DEFAULTS["prices"][model] == expected


def test_manual_record_rejects_malformed_rate_without_writing(tmp_path, capsys):
    (tmp_path / "station.yaml").write_text("credits: {factor: {example: {default: -1}}}\n")
    assert main(["--root", str(tmp_path), "api", "example", "--record", "2"]) == 2
    assert "credits.factor.example" in capsys.readouterr().err
    assert not (tmp_path / "state" / "ledger.db").exists()

def test_codex_catalog_list_price_per_million_input():
    for model, expected in [("gpt-6.3-astra", 8), ("gpt-6.2-sol", 2)]:
        rate = DEFAULTS["prices"][model]
        assert credits.call_cost(rate, 100_000, 0, 0, 0, 0) == expected / 10
        assert credits.call_cost(rate, 1_000_000, 0, 0, 0, 0) == expected * 2
