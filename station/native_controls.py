"""Small, allowlisted Station requests at the end of an unattended native turn."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .tools import LIFE_TOOLS

# Explicit allowlist: newly added Station tools must be reviewed before exposure.
SHARED = ("todo", "board", "focus", "diary", "memory", "skill", "web", "compress")
TOOLS = (*SHARED, "telegram")
SCHEMAS = {t["name"]: t["input_schema"] for t in LIFE_TOOLS if t["name"] in SHARED}


def validate(name: str, args: dict, schema: dict | None = None) -> None:
    schema = schema or SCHEMAS[name]
    props = schema["properties"]
    if name == "focus" and ("fallback" in args or args.get("provider", "agy") != "agy"):
        raise ValueError("Focus only accepts native AGY routes")
    if args.keys() - props.keys() or set(schema.get("required", [])) - args.keys():
        raise ValueError(f"unknown or missing fields for {name}")
    types = {"string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,), "array": (list,)}
    for key, value in args.items():
        spec = props[key]
        allowed = spec["type"] if isinstance(spec["type"], list) else [spec["type"]]
        if (not any(type(value) in types.get(kind, ()) for kind in allowed) or ("enum" in spec and value not in spec["enum"])
                or (isinstance(value, list) and not all(isinstance(i, str) for i in value))):
            raise ValueError(f"invalid {name} field: {key}")


def dispatch(life, op):
    if life.cfg["provider"] != "agy" or not isinstance(op, dict):
        raise ValueError("expected an AGY Station request")
    if set(op) != {"tool", "args_json"} or op["tool"] not in TOOLS or not isinstance(op["args_json"], str):
        raise ValueError("unsupported Station request; see docs/native.md")
    args = json.loads(op["args_json"])
    if not isinstance(args, dict):
        raise ValueError("args_json must encode one object")
    name = op["tool"]
    if name == "telegram":
        return telegram(life.home, life.cfg["agy"]["telegram"], args), False
    validate(name, args)
    if name == "compress":
        thread = life.state["threads"][life.state["current"]]
        thread["agy"]["rotate_request"] = args.get("focus", "").strip()[:500]
        return "Requested a native handoff before the next turn.", False
    return life.run_tool({"name": name, "input": args})


def telegram(home: Path, mode: str, args: dict) -> str:
    """One CLI operation. Never run shell text, log the message, mark read or retry a send."""
    action = args.get("action")
    exe = str(home / "bin/telegram")
    text = ""
    if action == "collect" and mode in ("collect", "send"):
        if set(args) != {"action"}:
            raise ValueError("collect takes no arguments")
        argv = [exe, "collect", "--once"]
        failure = "Collection failed; inspect telegram status."
    elif action == "send" and mode == "send":
        chat, rid, text = (args.get(k) for k in ("chat", "request_id", "text"))
        if (set(args) != {"action", "chat", "request_id", "text"} or type(chat) is not int or chat <= 0
                or not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", rid)
                or not isinstance(text, str) or not text.strip() or len(text) > 4096):
            raise ValueError("send needs a positive private chat id, stable request_id and plain text")
        argv = [exe, "send", "--chat", str(chat), "--request-id", rid, "--text-file", "/dev/stdin"]
        failure = f"Delivery unconfirmed for {rid}; inspect telegram sends; do not retry."
    else:
        raise ValueError("Telegram operation disabled by policy or unsupported")
    try:
        proc = subprocess.run(argv, cwd=home, input=text, encoding="utf-8", stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=60, umask=0o077,
                              env={"HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"})
        if proc.returncode:
            raise ValueError
        data = json.loads(proc.stdout)
        result = data["result"]
        if data["ok"] is not True:
            raise ValueError
        if action == "collect" and result.get("collector") == "stopped":
            return "Telegram collected; check telegram unread locally."
        if action == "send" and result.get("request_id") == rid and result.get("state") == "sent":
            return f"Telegram confirmed {rid}. No messages marked read."
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired):
        pass
    raise ValueError(failure)
