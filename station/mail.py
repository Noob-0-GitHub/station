"""Local agent mail: messages between Station instances on this machine.

The sending side lives here. `station mail TO TEXT` drops a JSON file in `<root>/mail-out/`.
A separate root service (`deploy/station-maild`) delivers it to the other instance's inbox as an
`agent-mail` event, so a message from another agent is never confused with one from a person
(`message`). Delivery does not wake the recipient. The service never runs code from an
instance home; see deploy/README.md.
"""

from __future__ import annotations

import getpass
import glob
import json
import os
import pwd
import time
import uuid
from pathlib import Path

MAX_CHARS = 8000
OUTBOX = "mail-out"
STAGING = "mail-tmp"  # written here first, so the spool never holds a half-written file
UNITS = "/etc/systemd/system"


def peers(units: str = UNITS, me: str | None = None) -> list[str]:
    """Other Station instances on this machine (one `station-NAME.slice` and user each)."""
    me = me or getpass.getuser()
    names = []
    for f in sorted(glob.glob(f"{units}/station-*.slice")):
        name = os.path.basename(f)[len("station-"):-len(".slice")]
        try:
            pw = pwd.getpwnam(name)
        except KeyError:
            continue
        if name != me and pw.pw_uid >= 1000 and pw.pw_dir == f"/home/{name}":
            names.append(name)
    return names


def send(root: Path, to: str, text: str, known: list[str] | None = None) -> Path:
    """Queue one message. Raises ValueError for a message that would be refused anyway."""
    to = (to or "").strip()
    if not to:
        raise ValueError("give the recipient's name (see `station mail --peers`)")
    if known is not None and to != "lounge" and to not in known:
        listed = ", ".join(known) or "none"
        raise ValueError(f"no local agent named {to!r} (agents on this machine: {listed})")
    if not text.strip():
        raise ValueError("nothing to send")
    if len(text) > MAX_CHARS:
        raise ValueError(f"too long: {len(text)} characters, at most {MAX_CHARS}")
    out, tmp = Path(root) / OUTBOX, Path(root) / STAGING
    for d in (out, tmp):
        d.mkdir(mode=0o700, exist_ok=True)
    name = f"{time.time_ns()}-{uuid.uuid4().hex[:6]}.json"
    staged = tmp / name
    staged.write_text(json.dumps({"ts": time.time(), "to": to, "text": text}, ensure_ascii=False))
    os.replace(staged, out / name)
    return out / name

def history(root: Path, limit: int) -> list[str]:
    """Read the local copy of lounge posts, without consuming inbox events."""
    if not 1 <= limit <= 100:
        raise ValueError("--limit must be between 1 and 100")
    path = Path(root) / "mail-history" / "lounge.jsonl"
    try:
        with path.open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - (limit + 1) * 65536))
            lines = f.read().splitlines()[-limit:]
    except FileNotFoundError:
        return []
    result = []
    for line in lines:
        post = json.loads(line)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(post["ts"]))
        result.append(f"{stamp} · {post['source']}: {post['text']}")
    return result
