"""MCP server AGY starts for Station's tools. It forwards; the running Station executes.

Run as `python -IB agy_mcp.py MANIFEST SOCKET`; standard library only, no Station imports.
A call is sent at most once: when the outcome is unknown the model is told so, never retried here.
"""
import json
import socket
import sys
import threading

LOCK = threading.Lock()


def send(request, result=None, error=None):
    row = {"jsonrpc": "2.0", "id": request["id"]}
    row.update({"error": error} if error else {"result": result})
    with LOCK:
        print(json.dumps(row), flush=True)


def forward(path, tool, args):
    """(text, is_error)"""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        try:
            s.connect(path)
        except OSError:
            return "Station is not taking requests right now; nothing was done.", True
        try:
            s.sendall(json.dumps({"tool": tool, "args": args}).encode() + b"\n")
            with s.makefile("rb") as f:
                reply = json.loads(f.readline())
            return reply["text"], reply["error"]
        except (OSError, ValueError, KeyError, TypeError):
            return "No answer from Station: the outcome is unknown. Check the actual state before repeating this.", True


def call(request, path):
    params = request.get("params") or {}
    text, error = forward(path, params.get("name"), params.get("arguments") or {})
    send(request, {"content": [{"type": "text", "text": text}], "isError": error})


def main():
    manifest, path = sys.argv[1:3]
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request.get("method")
        if method == "initialize":
            version = (request.get("params") or {}).get("protocolVersion", "2025-06-18")
            send(request, {"protocolVersion": version, "capabilities": {"tools": {}},
                           "serverInfo": {"name": "station", "version": "1"}})
        elif method == "tools/list":
            with open(manifest, encoding="utf-8") as f:
                send(request, {"tools": json.load(f)})
        elif method == "tools/call":
            threading.Thread(target=call, args=(request, path)).start()
        elif method == "ping":
            send(request, {})
        else:
            send(request, error={"code": -32601, "message": "unsupported"})


if __name__ == "__main__":
    main()
