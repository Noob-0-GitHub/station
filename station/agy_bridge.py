"""Station's side of the AGY MCP tools: a private socket, open only while a registered turn runs.

Requests run one at a time in this process while the main loop waits for AGY, so Station's state
keeps a single writer. Closing waits for a request in progress and refuses later ones.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import json
import os
import socketserver
import threading
import traceback

from .native_controls import SHARED, validate
from .tools import LIFE_TOOLS

# `alarm` is Station's schedule. AGY has a tool of its own called schedule, which a hook denies by name.
NAMES = {**{name: name for name in SHARED}, "alarm": "schedule"}
MAX_REQUEST = 256 * 1024
LEAVING = ("new", "switch", "close")


def manifest() -> list[dict]:
    out = []
    for tool in LIFE_TOOLS:
        name = next((k for k, v in NAMES.items() if v == tool["name"]), None)
        if name is None:
            continue
        schema, text = copy.deepcopy(tool["input_schema"]), tool["description"]
        if name == "alarm":
            text = ("Plan when to wake, or explicitly sleep. sleep: takes only action; you fall asleep when this turn ends. "
                    "The other actions take effect at once. " + text[text.index("interval: "):])
        elif name == "focus":
            schema["properties"].pop("fallback")
            schema["properties"]["changes"]["items"]["enum"].remove("fallback")
            text = ("new, switch and close are checked now and happen when this turn ends, once per turn. " + text)
        elif name == "board":
            schema["properties"]["action"]["enum"].append("render")
            text += (" render: read this thread's full visible board now. After the first board, "
                     "turns include only changed panels; cleared means no longer displayed.")
        elif name == "compress":
            text = "Ask for an early handoff to a new conversation before your next turn."
        out.append({"name": name, "description": text, "inputSchema": schema})
    return out


SCHEMAS = {t["name"]: t["inputSchema"] for t in manifest()}


class Bridge:
    def __init__(self, life):
        self.life = life
        self.path = life.root.resolve() / "agy.sock"
        self.lock = threading.Lock()
        self.rotate: str | None = None

    @contextmanager
    def open(self):
        bridge = self

        class Handler(socketserver.StreamRequestHandler):
            timeout = 10  # for reading the request, not for running it

            def handle(self):
                try:
                    line = self.rfile.readline(MAX_REQUEST + 1)
                    request = json.loads(line)
                    if not line.endswith(b"\n") or not isinstance(request, dict):
                        raise ValueError
                except (OSError, ValueError, RecursionError):
                    text, error = "Malformed request; nothing was done.", True
                else:
                    text, error = bridge.call(request.get("tool"), request.get("args"))
                try:
                    self.wfile.write(json.dumps({"text": text, "error": error}).encode() + b"\n")
                except OSError:
                    pass  # AGY is gone; the operation stands and is in the log

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = False  # server_close waits for requests in progress

        self.life.pending_sleep = False  # a sleep asked for in a turn that broke off does not carry over
        self.path.unlink(missing_ok=True)
        server = Server(str(self.path), Handler)
        try:
            os.chmod(self.path, 0o600)
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
        finally:
            server.server_close()
            self.path.unlink(missing_ok=True)

    def call(self, tool, args) -> tuple[str, bool]:
        with self.lock:
            try:
                text, error = self._run(tool, args)
            except (ValueError, OSError) as e:
                text, error = f"error: {e}", True
            except Exception as e:  # a bug in Station must not take the turn down
                self.life.errors.record("tool", "bug", f"{tool}: {type(e).__name__}: {e}",
                                        detail=traceback.format_exc())
                text, error = f"error: {type(e).__name__}: {e} (a bug in Station; recorded in state/errors.jsonl)", True
            self.life.store.log("agy_tool", tool=tool if tool in NAMES else "unknown", ok=not error)
            return text, error

    def _run(self, tool, args) -> tuple[str, bool]:
        life = self.life
        if tool not in NAMES or not isinstance(args, dict):
            raise ValueError("unknown Station tool or arguments")
        args = {k: v for k, v in args.items() if v is not None}
        validate(tool, args, SCHEMAS[tool])
        if tool == "board" and args["action"] == "render":
            return life.board.render(life.board_env(), **life.board_visibility()), False
        if tool == "compress":
            self.rotate = args.get("focus", "").strip()[:500]
            return "OK: you will be asked for a handoff before your next turn.", False
        leaving = tool == "focus" and args["action"] in LEAVING
        if leaving and life.pending_switch:
            raise ValueError(f"already going to {life.pending_switch[0]} when this turn ends")
        try:
            text, error = life.run_tool({"name": NAMES[tool], "input": args})
        finally:
            if life.pending_switch:  # survives a turn that breaks off
                life.state["agy_switch"] = list(life.pending_switch)
            life.store.save_state(life.state)
        if leaving:
            text += " This happens when the turn ends: end it to go on there."
        elif tool == "alarm" and args["action"] == "sleep":
            text = "OK: you fall asleep when this turn ends. End it with a short plain reply."
        return text, error
