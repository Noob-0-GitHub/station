"""Board: labelled panels rendered fresh into the tail of every request."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml

from . import clock
from .runner import Runner, clip, safe_read

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
FRONT_RE = re.compile(r"\A---\n(.*?)\n---[ \t]*(?:\n(.*))?\Z", re.S)


@dataclass
class Panel:
    name: str
    body: str = ""
    tags: list[str] = field(default_factory=list)
    command: str | None = None
    cooldown: float = 60.0
    timeout: float = 5.0
    max_chars: int = 1200
    order: int = 100


def parse_panel(name: str, text: str, max_chars: int = 1200) -> Panel:
    meta: dict = {}
    body = text
    match = FRONT_RE.match(text)
    if match:
        meta = yaml.safe_load(match.group(1)) or {}
        if not isinstance(meta, dict):
            raise ValueError("front matter must be a YAML mapping")
        body = match.group(2) or ""
    tags = meta.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    return Panel(
        name=name,
        body=body.strip(),
        tags=[str(t) for t in tags],
        command=meta.get("command") or None,
        cooldown=float(meta.get("cooldown", 60)),
        timeout=float(meta.get("timeout", 5)),
        max_chars=int(meta.get("max_chars", max_chars)),
        order=int(meta.get("order", 100)),
    )


class Snapshot(dict[str, str]):
    """Visible, fitted panels. Panel bodies can themselves contain Markdown headings."""

    def full(self) -> str:
        return "<board>\n" + "\n\n".join(self.values()) + "\n</board>"

    def fingerprints(self) -> dict[str, str]:
        return {name: hashlib.sha256(text.encode()).hexdigest() for name, text in self.items()}

    def changes(self, previous: dict[str, str]) -> str:
        changed = [self[name] for name, digest in self.fingerprints().items() if previous.get(name) != digest]
        changed.extend(f"## {name} · cleared" for name in previous if name not in self)
        if not changed:
            return ""
        return '<board mode="changes">\n' + "\n\n".join(changed) + "\n</board>"


class Board:
    def __init__(self, directory, runner: Runner, builtins: dict[str, Callable[[], str | None]] | None = None,
                 base=None, panel_max_chars: int = 1200, max_chars: int = 6000, *,
                 warnings: dict[str, Callable[[], str | None]] | None = None):
        self.dir = Path(directory)
        self.runner = runner
        # Reserved even when inactive; its body depends only on each call's rules.
        self.builtins = {"hidden": lambda: None, **(builtins or {})}
        self.warnings = warnings or {}
        for name in self.warnings:
            self.builtins.setdefault(name, lambda: None)  # warning-only panels are reserved too
        self.base = base or self.dir
        self.panel_max_chars = panel_max_chars
        self.max_chars = max_chars
        self.off: set[str] = set()  # left out for this provider (config), without a hidden overview
        self._cache: dict[str, dict] = {}

    # ---- storage ---------------------------------------------------------

    def path(self, name: str) -> Path:
        if not NAME_RE.match(name or ""):
            raise ValueError(f"bad panel name: {name!r} (lowercase letters, digits, - and _)")
        if name in self.builtins:
            raise ValueError(f"{name} is a built-in panel and cannot be changed")
        return self.dir / f"{name}.md"

    def panels(self) -> list[Panel]:
        out = []
        for path in self.dir.glob("*.md"):
            name = path.stem
            if not NAME_RE.match(name) or name in self.builtins:
                continue
            try:
                out.append(parse_panel(name, safe_read(path, self.base), self.panel_max_chars))
            except Exception as e:  # show the error instead of hiding the panel
                out.append(Panel(name=name, body=f"(panel could not be parsed: {e})"))
        return sorted(out, key=lambda p: (p.order, p.name))

    def _write(self, path: Path, text: str) -> None:
        self.runner.write(path, text)

    # ---- rendering -------------------------------------------------------

    def _command_output(self, panel: Panel, env: dict, now: float) -> str:
        cached = self._cache.get(panel.name)
        if cached and cached["cmd"] == panel.command and now - cached["ts"] < panel.cooldown:
            return cached["text"]
        code, out = self.runner.run(panel.command, timeout=panel.timeout, env={**env, "CTX_PANEL": panel.name})
        out = out.strip()
        good = cached["good"] if cached and cached["cmd"] == panel.command else None
        if code == 0:
            text = out
            good = (now, out)
        else:
            why = "timed out" if code is None else f"exit code {code}"
            if good:
                stamp = clock.at(good[0]).strftime("%H:%M")
                text = f"{good[1]}\n(stale: output from {stamp}; this run {why})"
            else:
                text = f"(command failed: {why})\n{out}".strip()
        self._cache[panel.name] = {"ts": now, "cmd": panel.command, "text": text, "good": good}
        return text

    @staticmethod
    def _is_hidden(name: str, tags: list[str], names: set[str], tag_rules: set[str]) -> bool:
        return name != "hidden" and (name in names or bool(tag_rules.intersection(tags)))

    def render(self, env: dict, *, hidden_names: list[str] | None = None,
               hidden_tags: list[str] | None = None) -> str:
        return self.snapshot(env, hidden_names=hidden_names, hidden_tags=hidden_tags).full()

    def snapshot(self, env: dict, *, hidden_names: list[str] | None = None,
                 hidden_tags: list[str] | None = None) -> Snapshot:
        names, tag_rules = set(hidden_names or []), set(hidden_tags or [])
        panels = self.panels()
        now = time.time()
        parts: list[tuple[str, str]] = []
        if names or tag_rules:
            # Metadata only: never evaluate callbacks or commands for the overview.
            matched = [f"- {name} · built-in" for name in self.builtins
                       if self._is_hidden(name, [], names, tag_rules)]
            matched.extend(f"- {p.name} · tags={p.tags}" for p in panels
                           if self._is_hidden(p.name, p.tags, names, tag_rules))
            body = (f"Hidden names: {sorted(names)}\nHidden tags: {sorted(tag_rules)}\n"
                    "Matched panels (names/tags only):\n" + ("\n".join(matched) or "(none)"))
            parts.append(("hidden", f"## hidden · built-in\n{clip(body, self.panel_max_chars)}"))
        # Safety warnings are not optional, even on a hidden or overflowing board.
        alerts = Snapshot()
        for name, fn in self.builtins.items():
            hidden = name in self.off or self._is_hidden(name, [], names, tag_rules)
            if name == "hidden" or (hidden and name not in self.warnings):
                continue
            try:
                body = None if hidden else fn()
                warning = self.warnings[name]() if name in self.warnings else None
            except Exception as e:
                body, warning = f"(error: {e})", None
            if warning:
                alerts[name] = f"## {name} · built-in\n" + (body + "\n" if body else "") + warning
            elif body is not None:
                parts.append((name, f"## {name} · built-in\n{clip(body, self.panel_max_chars)}"))
        for panel in panels:
            if panel.name in self.off or self._is_hidden(panel.name, panel.tags, names, tag_rules):
                continue
            body = self._command_output(panel, env, now) if panel.command else panel.body
            tags = f" [{', '.join(panel.tags)}]" if panel.tags else ""
            parts.append((panel.name, f"## {panel.name}{tags}\n{clip(body, panel.max_chars) or '(empty)'}"))
        alerts.update(self.fit(parts, used=sum(len(text) + 2 for text in alerts.values())))
        return alerts

    def fit(self, parts: list[tuple[str, str]], *, used: int = 0) -> dict[str, str]:
        """Keep panels in order within max_chars; cut the first one that overflows, drop the rest."""
        out: dict[str, str] = {}
        cut: str | None = None
        dropped: list[str] = []
        for name, text in parts:
            room = self.max_chars - used
            if cut or dropped:
                dropped.append(name)
            elif len(text) <= room:
                out[name] = text
                used += len(text) + 2
            elif room >= 300:
                out[name] = text[: room - 20].rstrip() + "\n…(cut)"
                used = self.max_chars
                cut = name
            else:
                dropped.append(name)
        if cut or dropped:
            what = "; ".join(x for x in (f"cut {cut}" if cut else "",
                                          f"hid {', '.join(dropped)}" if dropped else "") if x)
            out["board overflow"] = (f"(the board is over {self.max_chars} characters: {what}. "
                                     "Lower a panel's max_chars or delete panels you do not use.)")
        return out

    # ---- tool ------------------------------------------------------------

    def tool(self, action: str, name: str | None = None, text: str | None = None,
             old: str | None = None, new: str | None = None, *,
             hidden_names: list[str] | None = None, hidden_tags: list[str] | None = None) -> str:
        if action == "list":
            names, tag_rules = set(hidden_names or []), set(hidden_tags or [])
            lines = [f"{n} · built-in" + (" · hidden" if self._is_hidden(n, [], names, tag_rules) else "")
                     for n in self.builtins]
            for p in self.panels():
                kind = "command" if p.command else "static"
                flag = " · hidden" if self._is_hidden(p.name, p.tags, names, tag_rules) else ""
                lines.append(f"{p.name} · {kind} · tags={p.tags}{flag}")
            return "\n".join(line + (" · off by configuration" if line.split(" ", 1)[0] in self.off else "") for line in lines)
        path = self.path(name or "")
        if action == "read":
            if not path.exists():
                raise ValueError(f"no panel {name}")
            return safe_read(path, self.base)
        if action == "write":
            if text is None:
                raise ValueError("write needs text")
            parse_panel(name, text, self.panel_max_chars)
            self._write(path, text)
            self._cache.pop(name, None)
            return f"wrote {name}"
        if action == "patch":
            if not path.exists():
                raise ValueError(f"no panel {name}")
            if not old or new is None:
                raise ValueError("patch needs old and new")
            current = safe_read(path, self.base)
            count = current.count(old)
            if count != 1:
                raise ValueError(f"old appears {count} times in {name}; it must appear exactly once")
            updated = current.replace(old, new, 1)
            parse_panel(name, updated, self.panel_max_chars)
            self._write(path, updated)
            self._cache.pop(name, None)
            return f"patched {name}"
        if action == "delete":
            if not path.exists():
                raise ValueError(f"no panel {name}")
            path.unlink()
            self._cache.pop(name, None)
            return f"deleted {name}"
        raise ValueError(f"unknown action: {action}")
