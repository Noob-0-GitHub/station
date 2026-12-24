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
    assert waits(error, 7) == [60] + [120] * 6


def test_empty_quota_still_waits():
    error = failure(ROWS.format(0))
    assert "exhausted" in str(error)
    assert waits(error, 3) == [600, 900, 900]


@pytest.mark.parametrize("age,left,live,lookups,allowed", [
    (600, 50, 0, 0, True),        # fresh sample with room: no live lookup at all
    (600, 14, None, 1, False),    # fresh, but too close to empty to assume
    (600, 14, 60, 1, True),       # ... so the live reading decides
    (1500, 50, None, 1, True),    # older sample only covers a failed lookup
    (1500, 50, 0, 1, False),      # a live reading always wins over it
    (2600, 35, None, 1, False),   # the assumed drain eats the margin
    (3600, 90, None, 1, False),   # too old
])
def test_estimate_from_last_sample(tmp_path, age, left, live, lookups, allowed):
    import time
    from station.agy_meter import record
    from station.diag import Diag
    record(tmp_path, time.time() - age, ROWS.format(left).replace("2027-", "2099-"))
    record(tmp_path, time.time() - 5, None)  # a later failed sample must not hide the good one
    agy = SimpleNamespace(model="gemini-4-neon", effort="high", diag=Diag(tmp_path))
    route = {"model": "gemini-4-neon", "effort": "high"}
    with patch.object(agy_focus, "fetch", return_value=None if live is None else ROWS.format(live)) as fetch:
        if allowed:
            assert agy_focus.resolve(agy, route) == ("gemini-4-neon", "high", "")
        else:
            with pytest.raises(LLMError):
                agy_focus.resolve(agy, route)
        assert fetch.call_count == lookups


def test_expired_window_and_empty_live_reading_are_not_estimated_away(tmp_path):
    import time
    from station.agy_meter import record
    from station.diag import Diag
    agy = SimpleNamespace(model="gemini-4-neon", effort="high", diag=Diag(tmp_path))
    route = {"model": "gemini-4-neon", "effort": "high"}
    record(tmp_path, time.time() - 600, ROWS.format(90).replace("2027-", "2020-"))  # reset already passed
    with patch.object(agy_focus, "fetch", return_value=ROWS.format(0).replace("2027-", "2099-")) as fetch:
        for _ in range(2):  # the live 0% becomes the newest sample, so the next call asks again
            with pytest.raises(LLMError, match="exhausted"):
                agy_focus.resolve(agy, route)
        assert fetch.call_count == 2
