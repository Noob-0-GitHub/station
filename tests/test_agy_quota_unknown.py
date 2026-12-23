"""A failed quota lookup is retried soon; an empty quota still waits. Offline."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from station import agy_focus
from station.llm import LLMError
from station.loop import Life

ROWS = ("Gemini Models\tWeekly Limit Remaining\t{}%\t2027-01-20T13:00:00Z\n"
        "Gemini Models\tFive Hour Limit Remaining\t50%\t2027-01-20T13:00:00Z")


def failure(text):
    agy = SimpleNamespace(model="gemini-4-neon", effort="high")
    with patch.object(agy_focus, "fetch", return_value=text), pytest.raises(LLMError) as e:
        agy_focus.resolve(agy, {"model": "gemini-4-neon", "effort": "high"})
    return e.value


def waits(error, count):
    life, out = object.__new__(Life), []
    life.cfg = {"provider": "agy", "errors": {"retry_minutes": 5, "max_consecutive": 5,
                                              "wait_minutes": 10, "max_wait_minutes": 360}}
    life.state = {}
    life.store = SimpleNamespace(log=lambda *a, **k: None)
    life.errors = SimpleNamespace(record=lambda *a, **k: None)
    life.echo, life._pause = (lambda *_: None), out.append
    for n in range(1, count + 1):
        life._model_failed([(0, error)] * n)  # must never raise
    return out


def test_failed_lookup_retries_soon_and_never_stops():
    error = failure(None)
    assert error.kind == "quota" and "unknown" in str(error)
    assert waits(error, 7) == [60] * 5 + [300] * 2


def test_empty_quota_still_waits():
    error = failure(ROWS.format(0))
    assert "exhausted" in str(error)
    assert waits(error, 3) == [600, 900, 900]
