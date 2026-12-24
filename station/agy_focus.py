"""Reviewed AGY selectors. Never turn a native thread into a different provider."""
import json
import sqlite3
import subprocess
import time

from .diag import record
from .llm import LLMError

STANDARD = ("low", "medium", "high")
EXTENDED = (*STANDARD, "xhigh")
MODELS = {
    "gemini-4-neon": EXTENDED,
    "gemini-4-carbon": STANDARD,
    "gemini-4-hydrogen": EXTENDED,
    "gemini-helium": EXTENDED,
    "claude-opus-5-5": STANDARD,
    "claude-sonnet-5-5": STANDARD,
}


def selector(model, effort):
    if not isinstance(model, str) or effort not in MODELS.get(model, ()):
        raise LLMError("Unsupported AGY model/effort pair; see docs/native.md", "config")
    return f"{model}-{effort}"


def fetch(agy):
    """Read subscription availability without starting or resuming a conversation."""
    from .agy_meter import parse
    started, outcome, extra = time.monotonic(), "ok", {}
    try:
        result = subprocess.run([agy.command, "usage", "--json"], cwd=agy.home,
                                env={"HOME": str(agy.home), "LANG": "C.UTF-8",
                                     "PATH": f"{agy.home}/bin:/usr/local/bin:/usr/bin:/bin"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, timeout=15, umask=0o077)
        data = json.loads(result.stdout)
        if data["status"] != "SUCCESS":
            raise ValueError
        text = data['response'] if isinstance(data['response'],str) else None
        pools = parse(text)
        extra = {"left": {k: {w: v["remaining"] for w, v in p.items()} for k, p in pools.items()}}
        if "gemini" not in pools:
            outcome = "unparsed"
        return text
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError, AttributeError) as e:
        outcome = type(e).__name__  # TimeoutExpired, CalledProcessError, JSONDecodeError, ...
        if isinstance(e, subprocess.CalledProcessError):
            extra = {"code": e.returncode}
        return None
    finally:
        record(agy, "quota_check", outcome=outcome, seconds=round(time.monotonic() - started, 2), **extra)


def quota(agy):
    """Live reading. Kept as a sample too, so the next estimate starts from it."""
    from .agy_meter import DB, GROUPS, parse, record as sample
    text = fetch(agy)
    pools = parse(text)
    diag = getattr(agy, "diag", None)
    if pools and diag is not None:
        try:
            sample(diag.path.parent, time.time(), text)
        except (OSError, ValueError, sqlite3.Error) as e:
            record(agy, "quota_sample_failed", db=DB, outcome=type(e).__name__)
    return {label: any(w['remaining'] is not None for w in pools[key].values()) and
            all(w['remaining'] != 0 for w in pools[key].values())
            for label,key in GROUPS.items() if key in pools}


FRESH_SECONDS = 20 * 60   # skip the live lookup; the meter timer samples every 15 minutes
RECENT_SECONDS = 45 * 60  # after a failed lookup
ESTIMATE_FLOOR = 10       # percentage points that must be left in every window
BURN_PER_HOUR = 40        # assumed drain since the sample: the fastest seen in a week was 10 points in 15 minutes


def estimate(agy, pool, limit):
    """Is there clear room by the last good sample, after assuming the fastest known drain since then?"""
    from .agy_meter import report
    diag = getattr(agy, "diag", None)
    if diag is None:
        return False
    now = time.time()
    view = report(diag.path.parent, now)
    if not view.get("sampled_at"):
        return False
    age = now - view["sampled_at"]
    windows = [w for w in view["pools"].get(pool, {}).values() if w["remaining"] is not None]
    if not windows or not 0 <= age <= limit or any(w["reset"] and w["reset"] <= now for w in windows):
        return False
    left = min(w["remaining"] for w in windows) - age / 3600 * BURN_PER_HOUR
    ok = left > ESTIMATE_FLOOR
    record(agy, "quota_estimate", pool=pool, used=ok, age=round(age), left=round(left, 1))
    return ok


def resolve(agy, route):
    model, effort = route["model"], route.get("effort") or "medium"
    selector(model, effort)
    if estimate(agy, "partners" if model.startswith("claude-") else "gemini", FRESH_SECONDS):
        return model, effort, ""
    pools = quota(agy)
    if model.startswith("claude-"):
        if pools.get("Claude and GPT models"):
            return model, effort, ""
        reason = "exhausted" if "Claude and GPT models" in pools else "unavailable"
        note = f"Partner quota {reason}; using configured Gemini for this turn."
        model, effort = agy.model, agy.effort
    else:
        note = ""
    if "Gemini Models" not in pools and estimate(agy, "gemini", RECENT_SECONDS):
        pools["Gemini Models"] = True
    if "Gemini Models" not in pools:
        # No reading is not an empty quota: the lookup can time out while plenty is left.
        error = LLMError("AGY quota check failed, so the remaining quota is unknown; checking again shortly", "quota")
        error.quota_unknown = True
        raise error
    if not pools["Gemini Models"]:
        raise LLMError("Gemini quota exhausted; waiting before native execution", "quota")
    return model, effort, note