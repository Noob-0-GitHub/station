"""Hourly Codex account quota snapshots: a plain usage GET, no inference, separate from credits.

The percentages belong to the signed-in ChatGPT account, including its use outside Station.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

from .codex_auth import CodexAuthError, make_credential

URL = "https://chatgpt.com/backend-api/wham/usage"
DB = "codex-quota.db"
KEEP_DAYS = 90
STALE = 2 * 3600
WINDOWS = {18000: "five_hour", 604800: "weekly"}
COLUMNS = ("ts", "account", "plan", "five_hour_used", "five_hour_reset", "weekly_used", "weekly_reset", "error")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never carry the bearer token to another address


def _number(value):
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return value if ok else None


def parse(payload) -> dict:
    """Windows are identified by their length; a missing one stays missing."""
    if not isinstance(payload, dict) or not isinstance(payload.get("rate_limit"), dict):
        raise ValueError("no rate_limit in the usage response")
    row = {"plan": payload["plan_type"] if isinstance(payload.get("plan_type"), str) else None}
    for key in ("primary_window", "secondary_window"):
        window = payload["rate_limit"].get(key)
        if not isinstance(window, dict):
            continue
        name = WINDOWS.get(_number(window.get("limit_window_seconds")))
        used = _number(window.get("used_percent"))
        if name and used is not None and 0 <= used <= 100:
            row[f"{name}_used"], row[f"{name}_reset"] = used, _number(window.get("reset_at"))
    if len(row) == 1:
        raise ValueError("no usable quota window")
    return row


def fetch(cfg: dict, opener=None) -> dict:
    """One reading. Failures become an `error` code, never upstream text or credentials."""
    row: dict = {}
    try:
        auth = make_credential(cfg, cfg["model"]).get()
        account = next((v for k, v in auth["headers"].items() if k.lower() == "chatgpt-account-id"), None)
        row["account"] = hashlib.sha256(account.encode()).hexdigest()[:12] if account else None
        request = urllib.request.Request(URL, headers={
            **auth["headers"], "Authorization": f"Bearer {auth['token']}", "Accept": "application/json"})
        with (opener or urllib.request.build_opener(NoRedirect())).open(request, timeout=20) as response:
            row.update(parse(json.loads(response.read(1 << 20))))
    except urllib.error.HTTPError as e:
        row["error"] = f"http_{e.code}"
    except CodexAuthError:
        row["error"] = "auth"
    except ValueError:
        row["error"] = "invalid_response"
    except OSError:
        row["error"] = "network"
    return row


def record(directory: Path, now: float, row: dict) -> None:
    with closing(sqlite3.connect(directory / DB, timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sample (ts INTEGER PRIMARY KEY, account TEXT, plan TEXT, "
                   "five_hour_used REAL, five_hour_reset INTEGER, weekly_used REAL, weekly_reset INTEGER, error TEXT)")
        db.execute("DELETE FROM sample WHERE ts < ?", (int(now) - KEEP_DAYS * 86400,))
        db.execute(f"INSERT OR REPLACE INTO sample ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                   [int(now), *(row.get(c) for c in COLUMNS[1:])])


def report(directory: Path, now: float, days: int = 0) -> dict:
    """The newest good reading, and with `days` every sample since then, oldest first."""
    view: dict = {"stale": True, "latest": None, "last_error": None}
    path = directory / DB
    if not path.is_file():
        return view
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            good = db.execute("SELECT * FROM sample WHERE error IS NULL ORDER BY ts DESC LIMIT 1").fetchone()
            last = db.execute("SELECT error FROM sample ORDER BY ts DESC LIMIT 1").fetchone()
            if good:
                view.update(latest=dict(good), stale=now - good["ts"] > STALE)
            view["last_error"] = last["error"] if last else None
            if days:
                view["samples"] = [dict(r) for r in db.execute(
                    "SELECT * FROM sample WHERE ts >= ? ORDER BY ts", (int(now) - days * 86400,))]
    except sqlite3.Error:
        view["last_error"] = "history unavailable"
    return view


def _when(ts) -> str:
    return time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(ts)) if ts else "unknown"


def _windows(row: dict, now: float, *, warnings_only: bool = False) -> list[str]:
    out = []
    for name, label in (("five_hour", "five-hour"), ("weekly", "weekly")):
        used, reset = row[f"{name}_used"], row[f"{name}_reset"]
        if used is None or (warnings_only and (used < 80 or (reset and reset <= now))):
            continue
        if reset and reset <= now:
            out.append(f"{label} has reset since this reading")
        else:
            out.append(f"{label} {100 - used:g}% left, resets {_when(reset)}")
    return out


def warning(directory: Path, now: float) -> str:
    """Read only the local meter. Like AGY, warn from 80% used, never gate."""
    view = report(directory, now)
    if view["stale"] or view["latest"]["ts"] > now:
        return ""
    return "\n".join(f"Codex {line}" for line in _windows(view["latest"], now, warnings_only=True))


def lines(view: dict, now: float) -> list[str]:
    row = view["latest"]
    if not row:
        return ["Codex account quota: no reading yet" + (f" ({view['last_error']})" if view["last_error"] else "")]
    note = " (old reading)" if view["stale"] else ""
    out = [f"Codex account quota at {_when(row['ts'])}{note}: " + "; ".join(_windows(row, now))]
    for r in view.get("samples", []):
        out.append(f"  {_when(r['ts'])}  " + (f"no reading ({r['error']})" if r["error"] else
                                            "; ".join(_windows(r, r["ts"]))))
    return out
