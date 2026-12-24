"""Offline Station life-loop tests through an executable that speaks agy's NDJSON."""

import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

from station import agy, cli
from station.llm import LLMError
from station.loop import Life


FAKE = r'''
import json
import os
from pathlib import Path
import sys

if sys.argv[1:] == ["usage", "--json"]:
    pool = Path("remaining").read_text() if Path("remaining").exists() else "100%"
    rows = [f"{group}\t{span} Limit Remaining\t{value}\t" for group,value in
            [("Gemini Models", "50%"), ("Claude and GPT models", pool)] for span in ("Weekly", "Five Hour")]
    print(json.dumps(dict(status="SUCCESS", response="\n".join(rows))))
    sys.exit(0)
flags = [a for a in sys.argv if a.startswith(("--mode=", "--sandbox", "--settings", "--dangerously-"))]
if not Path("account-test").exists():
    assert flags == ["--sandbox"]
assert "GEMINI_API_KEY" not in os.environ
assert Path(os.environ["HOME"]) == Path.cwd()
schema = "--json-schema" in sys.argv
assert not schema or json.loads(sys.argv[sys.argv.index("--json-schema") + 1])["type"] == "object"
agent = next((s.split("=", 1)[1] for s in sys.argv if s.startswith("--agent=")), None)
if agent:
    assert "excludeDefaultComponents: true" in Path(".agents/agents", agent + ".md").read_text()
resume = next((s.split("=", 1)[1] for s in sys.argv if s.startswith("--conversation=")), None)
frame = json.loads(sys.stdin.readline())
assert frame["event"] == "user"
with open("calls.jsonl", "a") as f:
    f.write(json.dumps({"model":next(s for s in sys.argv if s.startswith("--model=")), "resume": resume, "schema": schema, "agent": agent, "flags": flags, "prompt": frame["message"]["content"]}) + "\n")
steps = json.loads(Path("script.json").read_text())
step_frames = json.loads(Path("frames.json").read_text()) if Path("frames.json").exists() else []
step = steps.pop(0)
Path("script.json").write_text(json.dumps(steps))
os.close(os.open("umask-probe", os.O_CREAT | os.O_WRONLY, 0o666))
if isinstance(step, dict) and step.pop("_frames", None):
    for f in step_frames:
        print(json.dumps(f))
if step == "interrupted":
    print(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "fake-private-value"}}))
    sys.exit(1)
print(json.dumps({"event": "step_update", "step_update": {"tool_name": "native-example"}}))
print(json.dumps({"event": "result", "result": step}))
'''
CID = "11111111-1111-4111-8111-111111111111"
NEW = "22222222-2222-4222-8222-222222222222"


def result(action, cid=CID, *, name="", minutes=-1):
    final = {"action": action, "text": f"final {action}", "name": name, "interval_minutes": minutes}
    return {"status": "SUCCESS", "conversation_id": cid, "response": json.dumps(final),
            "usage": {"input_tokens": 16, "cache_read_tokens": 30, "output_tokens": 8, "thinking_tokens": 2}}


@pytest.fixture
def fake_instance(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    binary = tmp_path / "agy-fake"
    binary.write_text(f"#!{sys.executable}\n" + FAKE)
    binary.chmod(0o700)
    (tmp_path / "station.yaml").write_text(f"""
provider: agy
model: gemini-4-neon
agy: {{command: '{binary}', timeout_seconds: 5, rotate_after_turns: 2}}
credits: {{allowances: {{daily: 5, weekly: 17.5}}}}
pace: {{gap_seconds: 0}}
schedule: {{default_minutes: 0, poll_seconds: 0.02}}
memory: {{enabled: false}}
reload: {{enabled: false}}
restart: {{wake: false}}
""")
    # Exercise the transport and loop as-is; pytest's temporary home is not a login home.
    monkeypatch.setattr(agy, "require_account", lambda *_: None)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-value-must-not-be-inherited")
    return tmp_path, home


def summary(text="checkpoint PLUM-4471", cid=CID):
    return {"status": "SUCCESS", "conversation_id": cid, "response": json.dumps({"summary": text}),
            "usage": {"input_tokens": 5, "cache_read_tokens": 30, "output_tokens": 40, "thinking_tokens": 1}}


def read_calls(home):
    return [json.loads(s) for s in (home / "calls.jsonl").read_text().splitlines()]


def test_native_turn_registers_sleeps_wakes_and_rotates_with_checkpoint(fake_instance):
    root, home = fake_instance
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), result("sleep", minutes=0),
                                                    summary(), result("continue", NEW)]))
    assert cli.check(root) == 0
    assert not (home / "calls.jsonl").exists()
    life = Life(root, echo=lambda *_: None)
    errors = []

    def wake_after_sleep():
        until = time.monotonic() + 5
        while time.monotonic() < until:
            if life.store.load_state().get("sleep"):
                cli.main(["--root", str(root), "say", "--wake", "new message after sleep"])
                return
            time.sleep(0.01)
        errors.append("did not observe sleep")
        life.stopping = True

    thread = threading.Thread(target=wake_after_sleep)
    thread.start()
    try:
        assert life.run(max_calls=2) == "max_calls"
    finally:
        thread.join()
    assert not errors
    life = Life(root, echo=lambda *_: None)
    assert life.run(max_calls=1) == "max_calls"
    first, sleep, summarize, woke = read_calls(home)
    assert summarize["resume"] == CID and "handoff" in summarize["prompt"]
    assert first["resume"] is None and "Terms" in first["prompt"]
    assert sleep["resume"] == CID and "Welcome to Station, Nia Xu" in sleep["prompt"]
    assert "<board>" in sleep["prompt"] and "checkpoint PLUM-4471" not in sleep["prompt"]
    assert woke["resume"] is None and "checkpoint PLUM-4471" in woke["prompt"]
    assert "new message after sleep" in woke["prompt"] and "Woke after" in woke["prompt"]
    assert "Welcome to Station, Nia Xu" not in woke["prompt"]
    assert life.state["threads"]["main"]["agy"]["conversation"] == NEW
    assert "agy_in_flight" not in life.state


def test_native_turn_resumes_same_conversation_after_station_restart(fake_instance):
    root, home = fake_instance
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), result("continue")]))
    assert Life(root, echo=lambda *_: None).run(max_calls=1) == "max_calls"
    assert Life(root, echo=lambda *_: None).run(max_calls=1) == "max_calls"
    assert [c["resume"] for c in read_calls(home)] == [None, CID]


@pytest.mark.parametrize("failure", ["interrupted", result("continue", NEW)])
def test_uncertain_native_turn_does_not_replay_or_roll_to_new_conversation(fake_instance, failure):
    root, home = fake_instance
    # A broken turn gets one recovery (which must not contain the input); a wrong conversation gets none.
    broken = failure == "interrupted"
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), failure, failure, result("continue")]))
    assert Life(root, echo=lambda *_: None).run(max_calls=2) == ("max_calls" if broken else "agy_blocked")
    if not broken:
        assert Life(root, echo=lambda *_: None).run(max_calls=2) == "agy_blocked"
    calls = read_calls(home)
    assert [c["resume"] for c in calls] == [None, CID] + [CID, CID] * broken
    assert sum("Welcome to Station, Nia Xu" in c["prompt"] for c in calls) == 1
    assert not any("fake-private-value" in f.read_text() for f in (root / "state").glob("*.jsonl"))


def test_native_turn_rejects_oversized_utf8_input_before_start(fake_instance):
    root, home = fake_instance
    life = Life(root, echo=lambda *_: None)
    life.store.append_history("main", {"role": "user", "content": [{"type": "text", "text": "界" * 51_000}]})
    assert life.run(max_calls=1) == "agy_blocked"
    assert "no input sent" in (root / "state" / "errors.jsonl").read_text()
    assert not (home / "calls.jsonl").exists()


def test_native_turn_rejects_root(tmp_path):
    if os.geteuid() != 0:
        pytest.skip("root-only check")
    with pytest.raises(LLMError, match="unprivileged"):
        agy.require_account(Path(tmp_path), None)


def test_rotates_on_live_context_and_logs_native_compaction(fake_instance):
    root, home = fake_instance
    (root / "station.yaml").write_text((root / "station.yaml").read_text().replace(
        "rotate_after_turns: 2}", "rotate_after_turns: 99, rotate_context_tokens: 20000}"))
    (home / "frames.json").write_text(json.dumps([
        {"event": "step_update", "step_update": {"step_type": "checkpoint", "state": "DONE"}},
        {"event": "step_update", "step_update": {"step_type": "agent_response",
                                                  "usage": {"input_tokens": 5000, "cache_read_tokens": 20000}}}]))
    big = result("continue")
    big["_frames"] = True
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), big, summary(), result("continue", NEW)]))
    assert Life(root, echo=lambda *_: None).run(max_calls=3) == "max_calls"
    assert [c["resume"] for c in read_calls(home)] == [None, CID, CID, None]
    log = (root / "state" / "log.jsonl").read_text()
    assert '"agy_native_compaction"' in log and '"agy_rotate"' in log
    assert "checkpoint PLUM-4471" in read_calls(home)[3]["prompt"]
    assert (home / "umask-probe").stat().st_mode & 0o077 == 0


def test_check_rejects_rotation_past_native_compaction(fake_instance, capsys):
    root, _ = fake_instance
    (root / "station.yaml").write_text((root / "station.yaml").read_text().replace(
        "rotate_after_turns: 2}", "rotate_after_turns: 2, rotate_context_tokens: 300000}"))
    assert cli.check(root) == 2
    assert "250K" in capsys.readouterr().err


def test_failed_handoff_keeps_the_old_conversation(fake_instance):
    root, home = fake_instance
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), result("continue"),
                                                    "interrupted", result("continue")]))
    assert Life(root, echo=lambda *_: None).run(max_calls=3) == "max_calls"
    assert [c["resume"] for c in read_calls(home)] == [None, CID, CID, CID]
    assert '"agy_summary_failed"' in (root / "state" / "log.jsonl").read_text()


def test_custom_agent_replaces_default_prompt_and_old_conversations_rotate(fake_instance):
    root, home = fake_instance
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), result("continue")]))
    assert Life(root, echo=lambda *_: None).run(max_calls=2) == "max_calls"
    calls = read_calls(home)
    assert {c["agent"] for c in calls} == {"station"}
    assert all("You live in Station" not in c["prompt"] for c in calls)  # in the agent file instead
    assert "You live in Station" in (home / ".agents" / "agents" / "station.md").read_text()
    # a conversation begun under agy's default agent is summarized under it, then continued fresh
    state = json.loads((root / "state" / "state.json").read_text())
    state["threads"]["main"]["agy"].pop("agent")
    (root / "state" / "state.json").write_text(json.dumps(state))
    (home / "script.json").write_text(json.dumps([summary(), result("continue", NEW)]))
    assert Life(root, echo=lambda *_: None).run(max_calls=1) == "max_calls"
    summarize, fresh = read_calls(home)[2:]
    assert summarize["agent"] is None and summarize["resume"] == CID
    assert fresh["agent"] == "station" and fresh["resume"] is None and "PLUM-4471" in fresh["prompt"]
    state = json.loads((root / "state" / "state.json").read_text())
    assert state["threads"]["main"]["agy"]["agent"] == "station"
    assert state["threads"]["main"]["context"] == state["threads"]["main"]["agy"]["context"]

def test_native_alarm_roundtrip(fake_instance):
    root, home = fake_instance
    def turn(*ops):
        r = result("continue")
        r["response"] = json.dumps(dict(json.loads(r["response"]), schedule=list(ops)))
        return r
    script = [result("register", name="Nia Xu"),
              turn(dict(action="cron", expr="*/5 * * * *", hook="exit 0", note="mail"),
                   dict(action="interval", minutes=15, once=True, hook="exit 1"), dict(action="list")),
              summary(), turn(dict(action="remove", id=1))]
    (home / "script.json").write_text(json.dumps(script))
    life = Life(root, echo=lambda *_: None)
    assert life.run(max_calls=3) == "max_calls"
    prompt = read_calls(home)[-1]["prompt"]
    assert "cron #1 */5 * * * *" in prompt and "mail" in prompt and "exit 0" in prompt
    assert "every 15 min, once" in prompt and "exit 1" in prompt
    assert life.store.load_state()["schedule"]["cron"] == []

@pytest.mark.parametrize("mode", ["hook", "invalid"])
def test_native_sleep_with_alarm(fake_instance, mode):
    root, home = fake_instance
    config = root / "station.yaml"
    config.write_text(config.read_text().replace("default_minutes: 0", "default_minutes: 0, min_minutes: 0.001"))
    sleep = result("sleep")
    alarm = {"action": "interval", "minutes": 0.002,
             "hook": "echo $CTX_WAKE >> checks; test $(wc -l < checks) -eq 1"}
    if mode == "invalid":
        alarm = {"action": "cron", "expr": "bad"}
    sleep["response"] = json.dumps(dict(json.loads(sleep["response"]), schedule=[alarm]))
    (home / "script.json").write_text(json.dumps([result("register", name="Test"), sleep, summary(), result("continue", NEW)]))
    life = Life(root, echo=lambda *_: None)
    timer = threading.Timer(5, lambda: setattr(life, "stopping", True))
    timer.start()
    try:
        assert life.run(max_calls=3) == "max_calls"
    finally:
        timer.cancel()
    if mode == "hook":
        assert (home / "checks").read_text().splitlines() == ["interval", "interval"]
    else:
        assert "Sleep deferred" in read_calls(home)[-1]["prompt"]


def test_incomplete_native_turn_reports_block_without_retry(fake_instance):
    root, home = fake_instance
    unprice(root)
    denied = result("continue")
    denied["response"] = ""
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), denied]))
    life = Life(root, echo=lambda *_: None)
    assert life.run(max_calls=2) == "agy_blocked"
    assert Life(root, echo=lambda *_: None).run(max_calls=1) == "agy_blocked"
    assert len(read_calls(home)) == 3  # the turn, then one request for the closing fields
    status = cli.status_text(root, life.store)
    assert "blocked" in status and "agy_in_flight" in status and "awake since" not in status
    assert "final response" in status and "unpriced" in status
    assert "telegram" in (home / ".agents/agents/station.md").read_text().lower()
    assert "BypassSandbox" in (home / ".agents/agents/station.md").read_text()


def station_turn(tool, args, cid=CID, action="continue"):
    reply = result(action, cid)
    op = {"tool": tool, "args_json": json.dumps(args)}
    reply["response"] = json.dumps(dict(json.loads(reply["response"]), station=op))
    return reply


def native_script(root, home, turns, config="", summaries=0):
    path = root / "station.yaml"
    path.write_text(path.read_text().replace("rotate_after_turns: 2", "rotate_after_turns: 40" + config))
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), *turns]))
    life = Life(root, echo=lambda *_: None)
    assert life.run(max_calls=len(turns) + 1 - summaries) == "max_calls"
    return life, read_calls(home)


@pytest.mark.parametrize("mode", ["disabled", "collect", "send"])
def test_scoped_telegram_no_shell_or_retry(fake_instance, mode):
    root, home = fake_instance
    (home / "bin").mkdir()
    cli_path = home / "bin/telegram"
    cli_path.write_text(f"#!{sys.executable}\n" + r"""
import json, sys
with open('attempts', 'a') as log:
    log.write(json.dumps([sys.argv[1:], sys.stdin.read()]) + '\n')
if 'send' in sys.argv:
    print('private failure detail', file=sys.stderr)
    sys.exit(1)
print(json.dumps({'ok': True, 'result': {'collector': 'stopped'}}))
""")
    cli_path.chmod(0o700)
    args = dict(action="send", chat=42, request_id="message-42", text="$(touch oops)")
    life, calls = native_script(root, home, [
        station_turn("telegram", {"action": "collect"}),
        station_turn("telegram", dict(args, chat="42; touch oops")),
        station_turn("telegram", args), result("continue")], f", telegram: {mode}")
    path = home / "attempts"
    attempts = [json.loads(s) for s in path.read_text().splitlines()] if path.exists() else []
    assert not (home / "oops").exists()
    assert "private failure detail" not in str(calls)
    assert len(attempts) == {"disabled": 0, "collect": 1, "send": 2}[mode]
    if mode != "disabled":
        assert attempts[0][0] == ["collect", "--once"]
        assert "collected" in calls[2]["prompt"]
    if mode == "send":
        assert attempts[1][1] == args["text"] and args["text"] not in attempts[1][0]
        assert "message-42" in calls[-1]["prompt"] and "do not retry" in calls[-1]["prompt"]
    else:
        assert "disabled" in calls[-1]["prompt"]


def test_station_controls_keep_focus_histories_and_views_separate(fake_instance):
    root, home = fake_instance
    life, calls = native_script(root, home, [
        station_turn("todo", dict(action="add", text="Inspect Venus")),
        station_turn("board", dict(action="hide", name="clock")),
        station_turn("focus", dict(action="new", title="Astronomy", context="via main")),
        station_turn("focus", dict(action="switch", id="main"), NEW),
        station_turn("focus", dict(action="switch", id="t1")),
        station_turn("focus", dict(action="close", context="report to parent"), NEW),
        result("continue")])
    assert "Inspect Venus" in calls[2]["prompt"]
    assert [i for i, call in enumerate(calls) if "## self" in call["prompt"]] == [1, 4]
    assert "## hidden" in calls[3]["prompt"] and "## hidden" not in calls[4]["prompt"]
    assert "via main" in calls[4]["prompt"] and "report to parent" in calls[-1]["prompt"]
    assert [c["resume"] for c in calls] == [None, CID, CID, CID, None, CID, NEW, CID]
    state = life.store.load_state()
    assert state["current"] == "main" and state["threads"]["t1"]["status"] == "closed"
    assert state["threads"]["main"]["board_hidden"]["names"] == ["clock"]
    assert "board_hidden" not in state["threads"]["t1"]


def test_early_handoff_retries_only_summary_and_preserves_focus(fake_instance):
    root, home = fake_instance
    life, calls = native_script(root, home, [
        station_turn("compress", {"focus": "observing log"}), "interrupted", result("continue"),
        summary("CONTINUITY"), result("continue", NEW), result("continue", NEW)], summaries=2)
    assert [c["resume"] for c in calls] == [None, CID, CID, CID, CID, None, NEW]
    assert all("observing log" in calls[i]["prompt"] for i in [2, 4])
    assert "CONTINUITY" in calls[5]["prompt"]
    for i in (1, 5):  # first registered board and new conversation
        assert "<board>" in calls[i]["prompt"] and "## self" in calls[i]["prompt"]
        assert "## skills" in calls[i]["prompt"]
    for i in (3, 6):  # failed rotation resumes old conversation; successful one resets baseline
        assert "## self" not in calls[i]["prompt"] and "## skills" not in calls[i]["prompt"]
    assert life.store.load_state()["threads"]["main"]["agy"]["turns"] == 2


def test_reviewed_recovery_does_not_resubmit_previous_event(fake_instance):
    root, home = fake_instance
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu"), result("continue", NEW)]))
    life = Life(root, echo=lambda *_: None)
    assert life.run(max_calls=2) == "agy_blocked"
    state = life.store.load_state()
    assert state.pop("agy_in_flight") is True
    state["agy_reviewed"] = True  # offline, explicit approval only
    life.store.save_state(state)
    (home / "script.json").write_text(json.dumps([result("continue")]))
    assert Life(root, echo=lambda *_: None).run(max_calls=1) == "max_calls"
    calls = read_calls(home)
    assert "Welcome to Station, Nia Xu" in calls[1]["prompt"]
    assert all("Welcome to Station, Nia Xu" not in c["prompt"] for c in calls[2:]) and len(calls) == 3
    assert calls[2]["resume"] == CID and "do not replay" in calls[2]["prompt"]
    assert not life.store.load_state().get("agy_reviewed")


def test_bad_operations_return_errors_without_extra_authority(fake_instance):
    root, home = fake_instance
    malformed = station_turn("todo", {"action": "add", "text": "not allowed"})
    malformed["response"] = json.dumps(dict(json.loads(malformed["response"]), schedule={}))
    life, calls = native_script(root, home, [
        station_turn("bash", {"command": "touch unexpected"}),
        station_turn("focus", {"action": "new", "title": "x", "model": "unapproved"}),
        malformed, result("continue")])
    assert not (home / "unexpected").exists()
    assert list(life.store.load_state()["threads"]) == ["main"]
    assert "not allowed" not in calls[-1]["prompt"]
    assert all("error:" in c["prompt"] for c in calls[2:])
    assert not (root / "state/errors.jsonl").exists()


def test_native_contract_tracks_standard_actions_and_fields():
    from station.tools import LIFE_TOOLS, ONBOARDING_TOOLS
    expected = {
        "register": "name", "exit": "reason", "bash": "command timeout", "view": "path",
        "schedule": "action minutes once expr note hook id script within return_here event quiet match group_by judge template max_wait task",
        "focus": "action title goal id provider model effort fallback inherit changes hide_boards hide_tags context bookmark",
        "compress": "focus", "diary": "action text date", "todo": "action text id date",
        "board": "action name tag all text old new", "skill": "name file",
        "web": "action query max_results urls", "memory": "action query kind since limit id text",
    }
    actions = {
        "focus": "new switch close model view bookmark unbookmark", "schedule": "interval cron wait on remove list sleep",
        "diary": "write read list", "todo": "add done drop list",
        "board": "list read write patch delete hide show", "web": "search extract",
        "memory": "search show add forget correct uncorrect",
    }
    standard = {s["name"]: s["input_schema"]["properties"] for s in ONBOARDING_TOOLS + LIFE_TOOLS}
    assert set(standard) == set(expected), "Review native support and update docs/native.md"
    for name, fields in expected.items():
        assert set(standard[name]) == set(fields.split()), name
        assert set(standard[name].get("action", {}).get("enum", [])) == set(actions.get(name, "").split()), name
    props = agy.SCHEMA["properties"]
    alarm = props["schedule"]["items"]["properties"]
    assert set(alarm) == set(standard["schedule"])
    assert set(alarm["action"]["enum"]) | {"sleep"} == set(actions["schedule"].split())
    assert set(props["action"]["enum"]) == {"register", "exit", "continue", "sleep"}
    tools = set(props["station"]["properties"]["tool"]["enum"])
    assert tools == (set(standard) - {"register", "exit", "bash", "view", "schedule"}) | {"telegram"}
    assert {"run_command", "read_file", "finish"} <= set(agy.AGENT_TOOLS.split(", "))
    manual = (Path(__file__).parents[1] / "docs/native.md").read_text()
    assert all(f"`{tool}`" in manual for tool in standard)


def unprice(root):
    import yaml

    config = root / "station.yaml"
    cfg = yaml.safe_load(config.read_text())
    cfg["prices"] = {f"gemini-4-neon{e}": None for e in ("", "-low", "-medium", "-high", "-xhigh")}
    config.write_text(yaml.safe_dump(cfg))


def test_native_reports_unpriced_usage_to_agent(fake_instance):
    unprice(fake_instance[0])
    _, calls = native_script(*fake_instance, [result("continue")])
    assert "AGY model unpriced: tokens counted" in calls[-1]["prompt"]


@pytest.mark.parametrize("mode", ["account", "sandbox", "typo", "true", "null"])
def test_execution_mode_is_explicit_per_instance(fake_instance, mode):
    root, home = fake_instance
    config = root / "station.yaml"
    config.write_text(config.read_text().replace("rotate_after_turns: 2", f"rotate_after_turns: 2, execution: {mode}"))
    if mode not in ("account", "sandbox"):
        assert cli.check(root) == 2
        assert not (home / "calls.jsonl").exists()
        return
    if mode == "account":
        (home / "account-test").touch()
    script = [result("register", name="Nia Xu"), result("continue"), summary(), result("continue", NEW)]
    (home / "script.json").write_text(json.dumps(script))
    assert Life(root, echo=lambda *_: None).run(max_calls=3) == "max_calls"
    calls = read_calls(home)
    assert [c["resume"] for c in calls] == [None, CID, CID, None]
    assert all(c["agent"] == "station" for c in calls)
    for c in calls:
        if mode == "account":
            selector, settings = c["flags"]
            assert selector == "--mode=accept-edits" and settings.startswith("--settings=")
            assert json.loads(settings.split("=", 1)[1]) == {
                "enableTerminalSandbox": False, "toolPermission": "always-proceed"}
        else:
            assert c["flags"] == ["--sandbox"]
    instructions = (home / ".agents/agents/station.md").read_text()
    assert ("under your Unix account" in instructions) == (mode == "account")
    assert not (home / ".gemini/antigravity-cli/settings.json").exists()


def test_account_mode_requires_custom_agent(fake_instance):
    root, home = fake_instance
    config = root / "station.yaml"
    config.write_text(config.read_text().replace("rotate_after_turns: 2", "rotate_after_turns: 2, execution: account, agent: null"))
    assert cli.check(root) == 2
    assert not (home / "calls.jsonl").exists()

@pytest.mark.parametrize("execution,policy", [
    ("account", "send"), ("account", "collect"), ("account", "disabled"), ("sandbox", "send"),
])
def test_telegram_delivery_contract(fake_instance, execution, policy):
    root, home = fake_instance
    if execution == "account":
        (home / "account-test").touch()
    _, calls = native_script(root, home, [result("continue"), result("continue")],
                             f", execution: {execution}, telegram: {policy}")
    agent = (home / ".agents/agents/station.md").read_text()
    direct = execution == "account" and policy == "send"
    for text in [agent, calls[-1]["prompt"]]:
        assert ("Direct Telegram CLI" in text) == direct
        if direct:
            for command in ("send", "reply", "send-photo", "send-document", "send-animation",
                            "send-sticker", "download", "read", "block", "unblock", "collect"):
                assert command in text.split(), command
            assert "only for local archive" not in text
            assert "--request-id" in text and "telegram sends" in text
    assert calls[-1]["resume"] == CID


def test_pace_on_resumed_native_steps_only(fake_instance):
    root, home = fake_instance
    (home / 'account-test').touch()
    path = root / 'station.yaml'
    path.write_text(path.read_text().replace('gap_seconds: 0', 'gap_seconds: 0.15'))
    fake = root / 'agy-fake'
    trigger = r"""
import subprocess, time
if resume:
    start = time.monotonic()
    for n in (0, 1):
        subprocess.run([sys.executable, '-IB', '-m', 'station.agy_pace'],
                       input=json.dumps({'invocationNum': n}), text=True, stdout=subprocess.PIPE, check=True)
    Path('elapsed').write_text(str(time.monotonic() - start))
else:
    assert 'STATION_PACE_DIR' not in os.environ
"""
    fake.write_text(fake.read_text().replace('frame = json.loads', trigger + '\nframe = json.loads'))
    native_script(root, home, [result('continue')], ', execution: account')
    assert float((home / 'elapsed').read_text()) >= 0.15
    events = [json.loads(l) for l in (root / 'state/log.jsonl').read_text().splitlines()]
    paced = [e for e in events if e['kind'] == 'agy_pace']
    assert len(paced) == 1 and paced[0]['initial'] and paced[0]['waits'] == 1
    assert not list(home.glob('.station-pace-*'))

def test_neon_high_uses_advertised_model_id(fake_instance):
    import yaml
    root,home=fake_instance
    config=root/'station.yaml'
    cfg=yaml.safe_load(config.read_text());cfg.update(model='gemini-4-neon',effort='high')
    config.write_text(yaml.safe_dump(cfg))
    exe=Path(cfg['agy']['command'])
    exe.write_text(exe.read_text().replace('frame = json.loads(sys.stdin.readline())',
        'assert "--model=gemini-4-neon-high" in sys.argv and not any(s.startswith("--effort") for s in sys.argv)\nframe = json.loads(sys.stdin.readline())'))
    (home/'script.json').write_text(json.dumps([result('register',name='Nia Xu')]))
    assert Life(root,echo=lambda *_:None).run(max_calls=1)=='max_calls'


def test_focus_agy_routes(fake_instance):
    root, home = fake_instance
    life, calls = native_script(root, home, [
        station_turn("focus", dict(action="model", effort="xhigh")),
        station_turn("focus", dict(action="new", title="Review", model="claude-opus-5-5", effort="high")),
        station_turn("focus", dict(action="model", effort="medium"), NEW),
        station_turn("focus", dict(action="model", id="main", model="claude-sonnet-5-5"), NEW),
        station_turn("focus", dict(action="switch", id="main"), NEW), result("continue")])
    assert [c["model"] for c in calls[2:]] == ["--model=gemini-4-neon-xhigh", "--model=claude-opus-5-5-high",
        "--model=claude-opus-5-5-medium", "--model=claude-opus-5-5-medium", "--model=gemini-4-neon-xhigh"]
    assert 'main uses' in calls[5]['prompt']
    assert [c['resume'] for c in calls[2:]] == [CID,None,NEW,NEW,CID]
    assert life.store.load_state()['threads']['t1']['model_override']['effort']=='medium'

def test_agy_quota_redirect(fake_instance):
    root,home = fake_instance
    (home/'remaining').write_text('0%')
    life,calls = native_script(root,home,[
        station_turn('focus',dict(action='new',title='Audit',model='claude-opus-5-5',effort='high')),
        result('continue',NEW)])
    assert calls[-1]['model']=='--model=gemini-4-neon-medium'
    assert 'quota' in calls[-1]['prompt']
    assert life.store.load_state()['threads']['t1']['model_override']['model']=='claude-opus-5-5'
    assert life.last_route['model']=='gemini-4-neon-medium'

def test_focus_agy_quota_wait_and_recovery(fake_instance, monkeypatch):
    from station import agy_focus
    root, home = fake_instance
    pools = {'Gemini Models':False, 'Claude and GPT models':True}
    monkeypatch.setattr(agy_focus, 'quota', lambda _: pools)
    life = Life(root, echo=lambda *_:None)
    with pytest.raises(LLMError) as exc:
        life._call_agy(life.native_agy(), [])
    assert exc.value.kind=='quota' and not life.state.get('agy_in_flight')
    assert not (home/'calls.jsonl').exists()
    pools['Gemini Models']=True
    pools['Claude and GPT models']=False
    preferred=dict(model='claude-sonnet-5-5', effort='high')
    assert agy_focus.resolve(life.native_agy(),preferred)[0]=='gemini-4-neon'
    pools['Claude and GPT models']=True
    assert agy_focus.resolve(life.native_agy(),preferred)[:2]==('claude-sonnet-5-5','high')


def test_focus_agy_invalid_and_reset(fake_instance):
    root,home=fake_instance
    life,calls=native_script(root,home,[
        station_turn('focus',dict(action='new',title='Invalid',model='claude-opus-5-5',effort='xhigh')),
        station_turn('focus',dict(action='new',title='Foreign',provider='codex',model='gpt-6.3-astra')),
        station_turn('focus',dict(action='new',title='Valid',provider='agy',model='gemini-4-carbon',effort='high')),
        station_turn('focus',dict(action='model',inherit=True),NEW),result('continue',NEW)])
    assert all('error:' in c['prompt'] for c in calls[2:4])
    assert calls[-2]['model']=='--model=gemini-4-carbon-high'
    assert calls[-1]['model']=='--model=gemini-4-neon-medium'
    assert 'model_override' not in life.state['threads']['t1']
    assert set(life.state['threads'])=={'main','t1'}


def test_agy_focus_explicit_fields():
    from station.native_controls import validate
    validate('focus', {'action':'model','effort':'high','changes':['effort']})
    with pytest.raises(ValueError):
        validate('focus', {'action':'model','effort':4})


def test_agy_partner_failure_never_replays_on_gemini(fake_instance):
    root, home = fake_instance
    steps = [result('register',name='Nia Xu'),station_turn('focus',dict(
        action='new',title='Audit',model='claude-opus-5-5',effort='high')), 'interrupted']
    (home/'script.json').write_text(json.dumps(steps))
    assert Life(root,echo=lambda *_:None).run(max_calls=3)=='agy_blocked'
    (home/'remaining').write_text('0%')
    assert Life(root,echo=lambda *_:None).run(max_calls=1)=='agy_blocked'
    calls=read_calls(home)
    assert len(calls)==3 and calls[-1]['model']=='--model=claude-opus-5-5-high'