"""Small, bounded diagnostics log (`state/diag.jsonl`) for AGY turns, pacing and quota checks.

Metadata only: durations, counts, exit codes and outcomes. Never prompts, replies, message text,
tool output or stderr. One old file is kept, so the total stays around 2 * MAX_BYTES.
"""

import json
import os
import time
from pathlib import Path

MAX_BYTES = 1_000_000
ROW_CHARS = 6_000


class Diag:
    def __init__(self, directory, max_bytes: int = MAX_BYTES):
        self.path = Path(directory) / "diag.jsonl"
        self.max_bytes = max_bytes

    def record(self, event: str, **data) -> None:
        """Append one row. Diagnostics must never break a turn."""
        try:
            line = json.dumps({"ts": round(time.time(), 3), "event": event, **data}, ensure_ascii=False)
            if len(line) > ROW_CHARS:
                line = json.dumps({"ts": round(time.time(), 3), "event": event, "dropped_chars": len(line)})
            try:
                if self.path.stat().st_size + len(line.encode()) > self.max_bytes:
                    os.replace(self.path, self.path.with_name("diag.1.jsonl"))
            except FileNotFoundError:
                pass
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except (OSError, ValueError, TypeError):
            pass


def record(owner, event: str, **data) -> None:
    """Record through `owner.diag` when the caller has one (the plain CLI does not)."""
    diag = getattr(owner, "diag", None)
    if diag is not None:
        diag.record(event, **data)
