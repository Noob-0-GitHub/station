"""Live per-instance pacing. The loop and each native hook share this file."""
import fcntl
import json
import math
import os
import re
from pathlib import Path
import tempfile
import time


def active(root: Path):
    try:
        data = json.loads((root / "state/pace.json").read_text())
        if (all(type(data[key]) in (int, float) and math.isfinite(data[key])
                for key in ("gap", "since", "expires"))
                and data["gap"] >= 0 and type(data["reset_on_sleep"]) is bool
                and time.time() < data["expires"] <= data["since"] + 86400):
            return data
    except (OSError, KeyError, ValueError, TypeError, OverflowError):
        pass
    return None


def replace(root, data, *, sleeping_since=None):
    path = root / "state/pace.json"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (path.parent / "pace.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if sleeping_since is not None:
            current = active(root)
            if not (current and current["reset_on_sleep"] and current["since"] <= sleeping_since):
                return
        _write(path, data)


def _write(path, data):
    if data is None:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(data, out, allow_nan=False)
            out.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def command(root, value, duration, reset_on_sleep):
    from .config import load

    default = float(load(root)["pace"]["gap_seconds"])
    if value in (None, "reset") and (duration is not None or reset_on_sleep):
        raise ValueError("--for and --reset-on-sleep require a gap in seconds")
    if value == "reset":
        replace(root, None)
    elif value is not None:
        gap = float(value)
        if not 0 <= gap < math.inf:
            raise ValueError("seconds must be finite and nonnegative")
        if not re.fullmatch(r"[0-9]+[smh]", duration or ""):
            raise ValueError("supply --for with a duration like 10m")
        seconds = int(duration[:-1]) * {"s": 1, "m": 60, "h": 3600}[duration[-1]]
        if not 0 < seconds <= 86400:
            raise ValueError("duration must be positive and at most 24h")
        now = time.time()
        replace(root, dict(gap=gap, since=now, expires=now + seconds, reset_on_sleep=reset_on_sleep))
    data = active(root)
    gap = data["gap"] if data else default
    detail = time.strftime("expires=%Y-%m-%dT%H:%M:%SZ", time.gmtime(data["expires"])) if data else "no override"
    if data:
        detail += " reset-on-sleep=" + ("yes" if data.get("reset_on_sleep") else "no")
    print(f"effective={gap:g}s default={default:g}s {detail}")


def wait(root, default, *, stopping=lambda: False, on_tick=lambda seconds: None):
    """Re-evaluate against one start time; never restart a wait on a change."""
    start = time.monotonic()
    elapsed = 0.0
    while not stopping():
        data = active(root)
        remaining = (data["gap"] if data else default) - elapsed
        if not 0 < remaining < math.inf:
            break
        tick = min(1, remaining)
        on_tick(elapsed + tick)
        time.sleep(tick)
        elapsed = max(elapsed + tick, time.monotonic() - start)
    return elapsed
