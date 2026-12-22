"""Rates checked 2026-12-21; expected values are worked out from the published prices."""
import pytest

from station.api import openai_cost
from station.config import DEFAULTS
from station.credits import call_cost, paid

P = DEFAULTS["prices"]


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-opus-5-6"])
def test_opus_matches_a_list_price_reported_by_the_cli(model):
    # A production Opus 5.5 call: the CLI itself reported 0.051942. Opus 5.6 has the same rates.
    assert call_cost(P[model], 18, 0, 3175, 119850, 125) == pytest.approx(0.051942)


@pytest.mark.parametrize("model,cost", [
    ("gpt-4.1-mini-2025-04-14", 0.40 + 0.10 + 1.60), ("gpt-5.4-mini-2026-03-17", 0.75 + 0.075 + 4.50),
    ("gpt-5.4-nano-2026-03-17", 0.20 + 0.02 + 1.25)])
def test_dated_snapshots_are_priced(model, cost):
    usage = {"prompt_tokens": 2_000_000, "completion_tokens": 1_000_000,
             "prompt_tokens_details": {"cached_tokens": 1_000_000}}
    assert openai_cost(P, model, usage) == pytest.approx(cost)


@pytest.mark.parametrize("model", ["gpt-5.5-2026-04-23", "gpt-5.6-sol"])
def test_long_context_multiplier_starts_above_272k(model):
    def cost(n):
        return openai_cost(P, model, {"prompt_tokens": n, "completion_tokens": 1000})
    assert cost(272_000) == pytest.approx((272_000 * 5 + 1000 * 30) / 1e6)
    assert cost(272_001) == pytest.approx((272_001 * 10 + 1000 * 45) / 1e6)


@pytest.mark.parametrize("effort", ["", "-low", "-medium", "-high", "-xhigh"])
def test_agy_models_are_priced_at_every_effort(effort):
    assert call_cost(P["gemini-4-neon" + effort], 1_000_000, 0, 0, 1_000_000, 1_000_000) == pytest.approx(18.15)
    assert call_cost(P["gemini-4-hydrogen" + effort], 1_000_000, 0, 0, 1_000_000, 1_000_000) == pytest.approx(9.075)
    assert "gemini-4-carbon" + effort not in P


def test_agy_subscription_is_not_reported_as_paid_per_call():
    assert paid(DEFAULTS["credits"], "agy", 1.0) == 0.0
