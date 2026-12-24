"""Small, read-only judge tools. No path to Station's general tool dispatcher."""
from __future__ import annotations

import json

from . import web
from .runner import Runner

COMMANDS = ("date -u", "date", "uptime", "pwd", "df -h .")
DESCRIPTIONS = {
    "memory": "Search the resident's indexed memories (read only).",
    "web": "Search the public web. Never send private data in a query.",
    "bash": "Run one exact read-only status command: " + ", ".join(COMMANDS),
}
MAX_CALLS = 2


def spec(name):
    key = "command" if name == "bash" else "query"
    field = {"type": "string", "enum": list(COMMANDS)} if name == "bash" else {"type": "string"}
    return {"name": name, "description": DESCRIPTIONS[name], "input_schema": {
        "type": "object", "properties": {key: field}, "required": [key], "additionalProperties": False}}


def execute(cfg, ledger, home, root, allowed, block):
    name, args = block["name"], block["input"]
    key = "command" if name == "bash" else "query"
    if name not in allowed or not isinstance(args, dict) or set(args) != {key}:
        raise ValueError
    value = args[key]
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise ValueError
    if name == "bash" and value in COMMANDS:
        # Only literal commands, no user PATH, shell operators, arguments or recursion.
        runner = Runner(home, cfg["runner"]["user"], max_output=2000, env={"PATH": "/usr/bin:/bin"})
        code, output = runner.run(value, timeout=5)
        if code != 0:
            raise ValueError
    elif name == "memory" and cfg["memory"]["enabled"] is True:
        from .memory import Memory
        hits, _ = Memory(root, cfg, ledger, home=home, db_timeout=2).search(value, limit=3, timeout=10)
        output = "\n".join(hit["text"][:650] for hit in hits)
    elif name == "web":
        output = web.search(cfg, ledger, value, max_results=3)
    else:
        raise ValueError
    return json.dumps({"untrusted_tool_data": output[:2000]}, ensure_ascii=False)
