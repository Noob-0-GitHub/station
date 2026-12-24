"""Short excerpts of memories: around the words that matched, or the first real prose.

Pure text functions, shared by the board, new threads, the memory tool and the CLI.
"""

from __future__ import annotations

import re

from . import clock

_WORD = re.compile(r"[a-z0-9][a-z0-9_.-]{2,}|[\u3400-\u9fff]{2,}")
_STOP = set("the and for that this with from have was are but not you your what when will would there they".split())
_TOOL = re.compile(r"\[([a-z_]+)\] ")
_WAKE = re.compile(r"\d{4}-\d{2}-\d{2} [A-Z][a-z]{2} ")
_WRITING = ("diary", "memory", "todo", "focus", "board", "compress")  # tools that carry the AI's own words
_TERMS, _HITS = 200, 20


def terms(query: str) -> list[str]:
    """Words of a query; Chinese runs become overlapping three-character pieces. The newest win."""
    out: dict[str, None] = {}
    for word in _WORD.findall(query.lower()):
        if word.isascii():
            if word not in _STOP:
                out[word] = None
        else:
            for i in range(max(1, len(word) - 2)):
                out[word[i:i + 3]] = None
    return list(out)[-_TERMS:]


def _prose(lines: list[str]) -> int:
    """Offset of the first line worth reading: own words, then writing tools, then events."""
    best, offset, skip = (9, 0), 0, False
    for line in lines:
        body = re.sub(r"^(me|station): ", "", line)
        tool = _TOOL.match(body)
        rank = 2
        if tool:
            skip = tool.group(1) not in _WRITING
            rank = 1
        elif body != line:  # a new message
            skip = bool(_WAKE.match(body))
            rank = 0 if line.startswith("me: ") else 2
        if not skip and rank < best[0]:
            best = (rank, offset)
        offset += len(line) + 1
    return best[1]


def excerpt(text: str, query: str, limit: int) -> str:
    """At most `limit` characters on one line; `…` marks a cut."""
    lines = [line for line in (" ".join(raw.split()) for raw in text.splitlines()) if line]
    flat = " ".join(lines)
    if len(flat) <= limit:
        return flat
    low = flat.lower()
    if len(low) != len(flat):  # a few letters change length; positions must stay true
        low = flat
    hits = []
    for term in terms(query):
        at, found = low.find(term), []
        while at >= 0 and len(found) < _HITS:
            found.append(at)
            at = low.find(term, at + 1)
        hits += [(p, term, 1 / len(found)) for p in found]  # a word that is everywhere says little
    if hits:
        hits.sort()
        span, best, at = limit * 3 // 4, 0.0, 0
        for i, (first, _, _) in enumerate(hits):
            seen = {}
            for p, term, weight in hits[i:]:
                if p >= first + span:
                    break
                seen[term] = weight
            if sum(seen.values()) > best + 1e-9:
                best, at = sum(seen.values()), first
        start = min(max(0, at - limit // 4), len(flat) - limit)
        space = flat.find(" ", start, at)
        if start and 0 <= space < start + 15:
            start = space + 1
    else:
        start = _prose(lines)
    head = "…" if start else ""
    room = limit - len(head)
    if len(flat) - start <= room:
        return head + flat[start:]
    return head + flat[start:start + room - 1].rstrip() + "…"


def correction(row: dict, limit: int = 300) -> str:
    """The correction attached to a memory, for display right beside it. Empty without one."""
    c = row.get("correction")
    if not c:
        return ""
    text = " ".join(c["text"].split())
    text = text if len(text) <= limit else text[:limit - 1] + "…"
    return f"[corrected {clock.at(c['ts']).date().isoformat()}: {text}]"
