"""Station tools as an MCP server for AGY: forwarded to the running Station, one writer, never replayed."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

import pytest

from station import agy, agy_mcp
from station.agy_bridge import NAMES, Bridge, manifest
from station.loop import Life
from test_agy import CID, fake_instance, read_calls, result  # noqa: F401


def configure(root, extra=""):
    path = root / "station.yaml"
    (root / "home/account-test").touch()
    path.write_text(path.read_text().replace(
        "rotate_after_turns: 2", "rotate_after_turns: 40, execution: account, telegram: send, mcp: true" + extra))


@pytest.fixture
def life(fake_instance):
    root, home = fake_instance
    configure(root)
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu")]))
    it = Life(root, echo=lambda *_: None)
    assert it.run(max_calls=1) == "max_calls"
    return it


def test_real_server_process_round_trip(life):
    bridge = Bridge(life)
    life.home.joinpath("tools.json").write_text(json.dumps(manifest()))
    proc = subprocess.Popen([sys.executable, "-IB", agy_mcp.__file__, str(life.home / "tools.json"), str(bridge.path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(method, **params):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())["result"]

    try:
        assert ask("initialize", protocolVersion="2025-06-18")["serverInfo"]["name"] == "station"
        assert {t["name"] for t in ask("tools/list")["tools"]} == set(NAMES)
        closed = ask("tools/call", name="todo", arguments={"action": "add", "text": "too early"})
        assert closed["isError"] and "nothing was done" in closed["content"][0]["text"]
        with bridge.open():
            assert stat.S_IMODE(os.stat(bridge.path).st_mode) == 0o600
            assert not ask("tools/call", name="todo", arguments={"action": "add", "text": "water the plants"})["isError"]
            listed = ask("tools/call", name="todo", arguments={"action": "list"})["content"][0]["text"]
            bad = ask("tools/call", name="alarm", arguments={"action": "sleep", "minutes": 5})
        assert "water the plants" in listed and "too early" not in listed
        assert bad["isError"] and not life.pending_sleep
        assert ask("tools/call", name="todo", arguments={"action": "list"})["isError"]
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
        proc.stdout.close()
    assert not bridge.path.exists()


def test_lost_answer_is_reported_as_unknown_and_not_resent(life):
    bridge, calls = Bridge(life), []

    def die(tool, args):
        calls.append(tool)
        return object(), False  # cannot be encoded: the handler ends without an answer

    bridge.call = die
    with bridge.open():
        text, error = agy_mcp.forward(str(bridge.path), "diary", {"action": "write", "text": "x"})
    assert error and "outcome is unknown" in text and calls == ["diary"]


def test_alarm_is_saved_at_once_and_errors_are_immediate(life):
    call = Bridge(life).call
    assert call("alarm", {"action": "interval", "minutes": 45, "note": None})[1] is False
    assert life.store.load_state()["threads"]["main"]["interval"]["minutes"] == 45
    for tool, args in (("alarm", {"action": "cron", "expr": "nonsense"}), ("bash", {"command": "id"}),
                       ("focus", {"action": "switch", "id": "t99"}), ("todo", {"action": "add", "bogus": 1}), ("todo", [])):
        assert call(tool, args)[1] is True, tool
    assert life.pending_switch is None


def test_focus_waits_for_the_end_of_the_turn_and_survives_a_break(life):
    call = Bridge(life).call
    text, error = call("focus", {"action": "new", "title": "Audit"})
    assert not error and "when the turn ends" in text and life.state["current"] == "main"
    again, error = call("focus", {"action": "new", "title": "Second"})
    assert error and "already going to t1" in again and "t2" not in life.state["threads"]
    (life.home / "script.json").write_text(json.dumps([result("continue")]))
    later = Life(life.root, echo=lambda *_: None)  # Station stopped mid-turn, then was restarted
    assert later.run(max_calls=1) == "max_calls"
    assert later.state["current"] == "t1" and "agy_switch" not in later.state


def test_compress_request_outlives_the_turn_that_made_it(life, monkeypatch):
    real = agy.communicate

    def during_turn(args, *rest, **kw):
        path = life.root / "agy.sock"
        assert agy_mcp.forward(str(path), "compress", {"focus": "the garden"})[1] is False
        return real(args, *rest, **kw)

    monkeypatch.setattr(agy, "communicate", during_turn)
    (life.home / "script.json").write_text(json.dumps([result("continue")]))
    assert life.run(max_calls=1) == "max_calls"
    assert life.state["threads"]["main"]["agy"]["rotate_request"] == "the garden"


def test_agent_file_schema_and_board_follow_the_switch(fake_instance):
    root, home = fake_instance
    turns = [result("register", name="Nia Xu"), result("continue")]
    configure(root)
    (home / "script.json").write_text(json.dumps(turns))
    assert Life(root, echo=lambda *_: None).run(max_calls=2) == "max_calls"
    text = (home / ".agents/agents/station.md").read_text()
    assert "mcpServers:\n  - name: station\n" in text and "      alarm:\n        eager: true\n" in text
    assert "mcp_station_todo" in text and "args_json" not in text
    assert not {"station", "schedule"} & set(agy.MCP_SCHEMA["properties"])
    board = read_calls(home)[-1]["prompt"].split("<board>")[1].split("</board>")[0]
    assert "## clock" not in board and "## usage" not in board and "## threads" in board


def test_board_render_reads_current_full_view_without_resetting_turn_deltas(life):
    bridge = Bridge(life)
    script = life.home / "script.json"
    script.write_text(json.dumps([result("continue"), result("continue")]))
    assert life.run(max_calls=1) == "max_calls"
    assert not bridge.call("board", {"action": "write", "name": "garden", "text": "plant tulips"})[1]
    full, error = bridge.call("board", {"action": "render"})
    assert not error and "<board>" in full and "## self" in full and "plant tulips" in full
    assert "## clock" not in full and "## system" not in full
    assert life.run(max_calls=1) == "max_calls"
    prompt = read_calls(life.home)[-1]["prompt"]
    assert "plant tulips" in prompt and "## self" not in prompt


def test_off_by_default(fake_instance):
    root, home = fake_instance
    life = Life(root, echo=lambda *_: None)
    native = life.native_agy()
    assert native.bridge is None and native.schema is agy.SCHEMA and "mcpServers" not in native._agent_text()


def test_manifest_matches_the_tools():
    tools = {t["name"]: t for t in manifest()}
    assert "sleep" in tools["alarm"]["inputSchema"]["properties"]["action"]["enum"]
    assert "fallback" not in tools["focus"]["inputSchema"]["properties"]
    assert all(f"mcp_station_{n}" in agy.MCP_INSTRUCTIONS or f"_{n}" in agy.MCP_INSTRUCTIONS for n in tools)


def plain(text):
    return {**result("continue"), "response": text}


def test_plain_text_ends_a_turn_and_keeps_her_awake(life):
    (life.home / "script.json").write_text(json.dumps([plain("Just looking around."), plain("")]))
    assert life.run(max_calls=2) == "max_calls"
    calls = read_calls(life.home)
    assert [c["schema"] for c in calls] == [True, False, False]  # only onboarding has closing fields
    assert "mcp_station_alarm with action='sleep'" in calls[-1]["prompt"]
    assert not life.state.get("sleep") and not life.state.get("sleep_requested")


def test_sleep_tool_takes_effect_when_the_turn_ends(life, monkeypatch):
    real, slept = agy.communicate, []

    def during_turn(args, *rest, **kw):
        text, error = agy_mcp.forward(str(life.root / "agy.sock"), "alarm", {"action": "sleep"})
        assert not error and "when this turn ends" in text and not life.state.get("sleep")
        return real(args, *rest, **kw)

    def wait(**_):
        slept.append(life.state["sleep"]["thread"])
        life.state.pop("sleep")
        return [{"type": "text", "text": "woken"}]

    monkeypatch.setattr(agy, "communicate", during_turn)
    monkeypatch.setattr(life, "wait", wait)
    (life.home / "script.json").write_text(json.dumps([plain("Good night.")]))
    assert life.run(max_calls=1) == "max_calls"
    assert slept == ["main"] and not life.pending_sleep


def test_sleep_from_a_broken_attempt_does_not_carry_over(life):
    bridge = Bridge(life)
    with bridge.open():
        assert bridge.call("alarm", {"action": "sleep"})[1] is False and life.pending_sleep
    with bridge.open():
        assert not life.pending_sleep


@pytest.mark.parametrize("finished", [True, False])
def test_handoff_reads_structured_output_only_from_its_own_finish(life, finished):
    native = life.native_agy()
    reply = {**plain("Here is my handoff."), "structured_output": {"summary": "PLUM-4471"}, "_frames": finished}
    (life.home / "frames.json").write_text(json.dumps(
        [{"event": "step_update", "step_update": {"step_type": "finish"}}]))
    (life.home / "script.json").write_text(json.dumps([reply]))
    if finished:
        assert native.summarize(CID, agy.AGENT)[0] == "PLUM-4471"
    else:
        with pytest.raises(agy.LLMError, match="no usable handoff"):
            native.summarize(CID, agy.AGENT)
