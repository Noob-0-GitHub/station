"""`station log`: a resident's own recent Station events, read-only.

`state/log.jsonl` also holds replies, messages and hook output, so nothing is passed through.
EVENTS names every event shown and every field of it; each field has a cleaner that accepts only
the expected kind of value (a number, a thread id, a model name, one word of a fixed set).
Error texts are never shown: they can quote a provider. New events stay invisible until listed here.
"""

from __future__ import annotations

import gzip
import json
import math
import re
import zlib
from pathlib import Path

from . import clock
from .errors import KINDS as ERROR_KINDS
from .store import THREAD_ID

# ---- cleaners: the safe value, or None to leave the field out ----------------


def number(v):
    return round(v, 2) if type(v) in (int, float) and math.isfinite(v) else None


def flag(v):
    return v if type(v) is bool else None


def matching(pattern: str):
    rx = re.compile(pattern)
    return lambda v: v if isinstance(v, str) and rx.fullmatch(v) else None


def one_of(*words):
    return lambda v: None if v is None else v if isinstance(v, str) and v in words else "other"


thread = matching(THREAD_ID.pattern.strip("^$"))
model = matching(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}(/[A-Za-z0-9][A-Za-z0-9._-]{0,63})?")
outcome = matching(r"[A-Za-z]{1,40}")  # ok, timeout, incomplete, unparsed or an exception's class name
error_kind = one_of(*sorted(ERROR_KINDS))

CRON = re.compile(r"cron #(\d+) ((?:[0-9A-Za-z*/,#-]+ ){4}[0-9A-Za-z*/,#-]+)(?=[:.])")
ALARM = re.compile(r"(wait|on) #(\d+)\b")  # their event names and notes are the resident's own text
INTERVAL = re.compile(r"the ([0-9.e+]+)-minute interval\b")


def wake_reasons(v):
    """Which alarm it was. Its note is the resident's own text and stays out."""
    out = []
    for r in v if isinstance(v, list) else []:
        r = str(r)
        if m := CRON.match(r):
            out.append(f"cron #{m[1]} {m[2]}")
        elif m := ALARM.match(r):
            out.append(f"{m[1]} #{m[2]}")
        elif m := INTERVAL.match(r):
            out.append(f"{m[1]}-minute interval")
        else:
            out.append(next((name for start, name in (("The daily wake", "daily wake"), ("A wake request", "wake request"),
                                                      ("Station restarted", "restart")) if r.startswith(start)), "other"))
    return out or None


def exit_reason(v):
    for start in ("stopped after a failed model call", "stopped", "crashed", "killed"):
        if str(v).startswith(start):
            return start
    return "other"


def quota_left(v):
    out = {}
    for pool in ("gemini", "partners"):
        windows = v.get(pool) if isinstance(v, dict) else None
        for window in ("weekly", "five_hour"):
            n = number(windows.get(window)) if isinstance(windows, dict) else None
            if n is not None:
                out[f"{pool} {window}"] = n
    return out or None


def count(v):
    return len(v) if isinstance(v, list) and v else None


def periods(v):
    return [p for p in v if p in ("daily", "weekly")] if isinstance(v, list) else None


# ---- what is shown: event -> (kind, description, {field: cleaner}) -----------

EVENTS = {
    "log": {
        "wake": ("wake", "woke", {"reasons": wake_reasons}),
        "hook": ("wake", "alarm check ran",
                 {"wake": one_of("interval", "cron", "wait", "event"), "id": number, "code": number,
                  "decision": one_of("wake", "skip", "wait", "defer"), "failed": flag}),
        "restart": ("wake", "Station started again", {"reason": exit_reason, "down": number}),
        "restart_wake_skipped": ("wake", "restart did not wake you (rate limit)", {}),
        "rest": ("sleep", "went to sleep", {"thread": thread}),
        "llm_error": ("failure", "model call failed", {"error_kind": error_kind, "attempt": number}),
        "model_failed": ("failure", "one model failed", {"model": model, "error_kind": error_kind, "fallback": flag}),
        "compress_failed": ("failure", "compression failed", {"thread": thread, "reason": one_of("auto", "tool")}),
        "agy_summary_failed": ("failure", "handoff failed", {"context": number}),
        "model_switch": ("retry", "moved to another fallback", {"to": model, "frm": model}),
        "reasoning_dropped": ("retry", "retried without old reasoning", {"model": model}),
        "model_call_slow": ("retry", "model call needed retries", {"model": model, "seconds": number, "retries": count}),
        "agy_recovered": ("retry", "broken turn recovered", {}),
        "agy_closing_retry": ("retry", "asked again for the closing fields", {}),
        "agy_quota_fallback": ("quota", "partner quota out; used Gemini", {"thread": thread, "model": model}),
        "credit_limit": ("quota", "credit limit reached; calls paused", {"periods": periods, "until": number}),
    },
    "diag": {
        "agy_call": ("failure", "native turn failed", {"outcome": outcome, "seconds": number, "code": number, "model": model}),
        "closing_invalid": ("failure", "closing response unreadable",
                            {"field": one_of("conversation id", "final response", "token usage"), "retry": flag}),
        "agy_recover": ("retry", "recovering a broken turn", {"entered": flag, "seconds": number}),
        "quota_check": ("quota", "quota check", {"outcome": outcome, "seconds": number, "left": quota_left}),
        "quota_estimate": ("quota", "quota estimated from the last sample",
                           {"pool": one_of("gemini", "partners"), "used": flag, "age": number, "left": number}),
        "quota_sample_failed": ("quota", "quota sample not saved", {"outcome": outcome}),
    },
}


def clean(source: str, row) -> dict | None:
    """The whitelisted view of one row, or None if it is not shown."""
    if not isinstance(row, dict):
        return None
    name, ts = row.get("kind" if source == "log" else "event"), number(row.get("ts"))
    spec = EVENTS[source].get(name) if isinstance(name, str) else None
    if spec is None or ts is None or not 0 < ts < 4e9:
        return None
    if name == "agy_call" and row.get("outcome") == "ok" or name == "model_call_slow" and not row.get("retries"):
        return None  # an ordinary call
    kind, _, fields = spec
    values = {k: f(row[k]) for k, f in fields.items() if k in row}
    return {"ts": ts, "kind": kind, "event": name, **{k: v for k, v in values.items() if v is not None}}


# ---- reading -----------------------------------------------------------------


def _files(state: Path) -> dict[str, list[Path]]:
    """Each log with its rotated parts, newest first."""
    archives = sorted((state / "logs").glob("*.jsonl.gz"), key=lambda p: p.name.split("-", 1)[-1], reverse=True)
    return {"log": [state / "log.jsonl", state / "log.jsonl.rotating", *archives],
            "diag": [state / "diag.jsonl", state / "diag.1.jsonl"]}


def _rows(path: Path):
    try:
        if not path.is_file():
            return
        with (gzip.open if path.suffix == ".gz" else open)(path, "rb") as f:
            for raw in f:
                try:
                    yield json.loads(raw)
                except (ValueError, RecursionError):
                    continue  # a line cut off by a crash
    except (FileNotFoundError, EOFError, gzip.BadGzipFile, zlib.error):
        return  # rotated away meanwhile, or a damaged archive


def recent(state, limit: int, kinds=None, since: float | None = None) -> list[dict]:
    """The newest `limit` events, oldest first. Older archives are opened only when needed."""
    out = []
    for source, paths in _files(Path(state)).items():
        found: dict[str, dict] = {}  # an interrupted rotation can leave the same row in two files
        for path in paths:
            old = False
            for row in _rows(path):
                e = clean(source, row)
                if e is None:
                    continue
                if since is not None and e["ts"] < since:
                    old = True
                elif not kinds or e["kind"] in kinds:
                    found[json.dumps(e, sort_keys=True)] = e
            if old or len(found) >= limit:
                break
        out += found.values()
    return sorted(out, key=lambda e: e["ts"])[-limit:]


def line(e: dict) -> str:
    """One event as text."""
    what = next(events[e["event"]][1] for events in EVENTS.values() if e["event"] in events)
    parts = []
    for k, v in e.items():
        if k in ("ts", "kind", "event"):
            continue
        if k == "until":
            v = clock.at(v).strftime("%Y-%m-%d %H:%M") if 0 < v < 4e9 else "?"
        elif k in ("seconds", "down", "age"):
            v = f"{v:g} s"
        elif isinstance(v, dict):
            v = ", ".join(f"{name} {n:g}%" for name, n in v.items())
        elif isinstance(v, list):
            v = ", ".join(v)
        elif isinstance(v, bool):
            v = "yes" if v else "no"
        parts.append(f"{k.replace('_', ' ')}: {v}")
    return f"{clock.at(e['ts']).strftime('%Y-%m-%d %H:%M:%S')} {e['kind']:<7} {what}" + (f" ({'; '.join(parts)})" if parts else "")
