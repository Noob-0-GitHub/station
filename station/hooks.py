"""Decisions returned by wake scripts.

A plain `hook` answers with its exit code: 0 skips the wake, anything else wakes.
A `script` prints one JSON object on stdout instead:

    {"decision": "wake", "handoff": "..."}
    {"decision": "skip", "complete": true, "memo": "..."}
    {"decision": "defer", "minutes": 5}

The mode is chosen when the alarm is set, never guessed from the output. A script
that fails or prints something else wakes the AI, like a broken hook.
"""

from __future__ import annotations

import json
import math

from .runner import clip

HANDOFF_CHARS = 2000
FIELDS = {"wake": {"handoff"}, "skip": {"complete", "memo"}, "defer": {"minutes"}, "wait": set(), "judge": {"data"}}


def parse(out: str, event: bool = False, judge: bool = False) -> dict:
    """The validated decision, or ValueError. Only an event trigger can `wait` for more input,
    and only a script on an alarm with a judge can hand its `data` over to it."""
    try:
        d = json.loads(out)
    except ValueError:
        raise ValueError("stdout is not one JSON object") from None
    if not isinstance(d, dict) or not isinstance(d.get("decision"), str) or d["decision"] not in FIELDS:
        raise ValueError("decision must be wake, skip or defer")
    if d["decision"] == "wait" and not event:
        raise ValueError("wait is only for event triggers")
    if d["decision"] == "judge" and not (judge and d.get("data")):
        raise ValueError("judge needs data, and an alarm that has a judge")
    extra = d.keys() - FIELDS[d["decision"]] - {"decision"}
    if extra:
        raise ValueError(f"{d['decision']} does not take {', '.join(sorted(extra))}")
    for key in ("handoff", "memo"):
        if key in d and (not isinstance(d[key], str) or len(d[key]) > HANDOFF_CHARS):
            raise ValueError(f"{key} must be text of at most {HANDOFF_CHARS} characters")
    if type(d.get("complete", False)) is not bool:
        raise ValueError("complete must be true or false")
    if d["decision"] == "defer":
        m = d.get("minutes")
        if type(m) not in (int, float) or not math.isfinite(m) or m <= 0:
            raise ValueError("defer needs minutes above 0")
    return d


def judged(entry: dict) -> bool:
    return bool(entry.get("judge") or entry.get("template"))


def run(runner, entry: dict, timeout: float, env: dict) -> dict:
    """Run an alarm's hook or script. Always returns a decision; `failed` marks a broken script."""
    if entry.get("script"):
        err: list[str] = []
        code, out = runner.run(entry["script"], timeout=timeout, env=env, err=err)
        if code == 0:
            try:
                return {**parse(out, event="event" in entry, judge=judged(entry)), "code": code}
            except ValueError as e:
                why = f"invalid result ({e})"
        else:
            why = "timed out" if code is None else f"exit code {code}"
        tail = "".join(err).strip() or out.strip()
        return {"decision": "wake", "code": code, "failed": True,
                "detail": f"script failed: {why}" + (f": {clip(tail, 500)}" if tail else "")}
    code, out = runner.run(entry["hook"], timeout=timeout, env=env)
    if code == 0:
        return {"decision": "skip", "code": code, "output": out}
    why = "timed out" if code is None else f"exit code {code}"
    return {"decision": "wake", "code": code, "output": out,
            "detail": why + (f": {clip(out.strip(), 500)}" if out.strip() else "")}


def report(state: dict, now: float) -> str:
    """`station hooks`: every checked alarm, its last result and its next check. Shows no script output."""
    from . import clock
    from .schedule import Cron, next_interval

    def when(ts):
        return clock.at(ts).strftime("%m-%d %H:%M:%S") if ts else "none"

    sched, sleep = state.get("schedule") or {}, state.get("sleep") or {}
    rows = []
    for tid, t in state.get("threads", {}).items():
        iv = t.get("interval")
        if iv and t.get("status") == "active":
            nxt = None
            if sleep and (sleep.get("thread") or state.get("current")) == tid:
                nxt = sleep.get("defer") or next_interval(iv, sleep["since"], sleep["cursor"])
            rows.append((f"interval {tid} every {iv['minutes']:g} min", iv, nxt, "counts from when you sleep in this thread"))
    for e in sched.get("cron", []):
        rows.append((f"cron #{e['id']} {e['expr']}", e, e.get("defer") or Cron(e["expr"]).next_after(e["last"]), "none"))
    for e in sched.get("waits", []):
        nxt = min(e.get("defer") or e["last"] + e["minutes"] * 60, e["deadline"])
        rows.append((f"wait #{e['id']} until {when(e['deadline'])}", e, nxt, "none"))
    for e in sched.get("triggers", []):
        waiting = [b["due"] for b in e.get("pending", {}).values()]
        nxt = min((t for t in waiting if t is not None), default=None)
        mode = "task" if e.get("task") else "chat"
        cap = e.get("max_wait", max(120, e["quiet"]))
        label = f"on #{e['id']} {e['event']}, {mode}, max {cap:g} s, {len(waiting)} waiting"
        rows.append((label, e, nxt, "when an event arrives"))
    out = []
    for label, e, nxt, missing in rows:
        kind = "script" if e.get("script") else "hook" if e.get("hook") else "judge" if judged(e) else None
        if not kind and "event" not in e:
            continue
        r = e.get("result")
        last = "never run"
        if r:
            code = "timed out" if r["code"] is None else f"exit {r['code']}"
            last = f"{r['decision']} at {when(r['ts'])} ({code})"
            if r.get("failures"):
                last += f", {r['failures']} failures in a row"
        due = when(max(nxt, now)) if nxt else missing
        out.append(f"{label}" + (f"\n  {kind}: {e.get(kind) or e.get('template')}" if kind else "\n  no check; wakes you") + f"\n  last: {last}\n  next check: {due}"
                   + (" (deferred)" if nxt and nxt in (e.get("defer"), sleep.get("defer")) else ""))
    return "\n".join(out) or "no alarm has a hook or script"