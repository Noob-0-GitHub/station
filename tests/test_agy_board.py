"""Native prompts through the offline AGY executable; no real account or provider."""
import json
import time

from station import agy_meter
from station.loop import Life
from test_agy import CID, NEW, fake_instance, read_calls, result  # noqa: F401


def registered(root, home):
    cfg = root / "station.yaml"
    cfg.write_text(cfg.read_text().replace("rotate_after_turns: 2", "rotate_after_turns: 40"))
    (home / "script.json").write_text(json.dumps([result("register", name="Nia Xu")]))
    life = Life(root, echo=lambda *_: None)
    assert life.run(max_calls=1) == "max_calls"
    return life


def turn(life, cid=CID):
    (life.home / "script.json").write_text(json.dumps([result("continue", cid)]))
    assert life.run(max_calls=1) == "max_calls"
    return read_calls(life.home)[-1]["prompt"]


def test_restart_resumes_changes_but_replaced_conversation_needs_full_board(fake_instance):
    root, home = fake_instance
    life = registered(root, home)
    life.board.tool("write", "notes", text="first\n## not-a-panel")
    assert "## notes\nfirst" in turn(life)
    life = Life(root, echo=lambda *_: None)
    assert "<board" not in turn(life)
    life.board.tool("write", "notes", text="second")
    (home / "self.md").write_text("orchard")
    changed = turn(life)
    assert "## notes\nsecond" in changed and "orchard" in changed and "## skills" not in changed
    assert "not-a-panel" not in changed
    life.board.tool("delete", "notes")
    assert "## notes · cleared" in turn(life)
    life.state["threads"]["main"]["agy"]["conversation"] = NEW
    assert "## self" in turn(life, NEW)


def test_hidden_usage_and_disk_still_warn_and_clear_once(fake_instance, monkeypatch):
    root, home = fake_instance
    life = registered(root, home)
    life.board.off.add("disk")
    life.board_tool({"action": "hide", "name": "usage"})
    life.board.max_chars = 480
    life.disk.cfg = {**life.disk.cfg, "enabled": True, "allowance_gb": 1}
    life.disk.used, life.disk.checked = 950_000_000, 1e18
    life.store.ledger.add("openai", credits=4.75)
    # Move beyond the fake registration preflight sample (one reading per second).
    now = int(time.time()) + 3
    monkeypatch.setattr(time, "time", lambda: now)
    # Stay above the live preflight floor; no additional sample supersedes the test reading.
    sample = ("Gemini Models\tWeekly Limit Remaining\t{}%\t\n"
              "Gemini Models\tFive Hour Limit Remaining\tdisabled\t")
    agy_meter.record(root / "state", now - 1, sample.format(15))
    warned = turn(life)
    assert "AGY shared Gemini weekly: warning" in warned and "daily: 95% used" in warned
    assert "## disk" in warned and "95%" in warned and "## credits" not in warned
    assert "this thread's context" not in warned and "## usage" in warned
    assert "## self" not in warned  # safety messages consume the available budget first
    agy_meter.record(root / "state", now, sample.format(60))
    life.cfg["credits"]["allowances"]["daily"] = 10
    life.disk.used = 200_000_000
    resolved = turn(life)
    assert "## usage · cleared" in resolved and "## disk · cleared" in resolved
    assert "cleared" not in turn(life)


def test_review_after_failed_turn_uses_full_current_board_without_replaying_input(fake_instance):
    root, home = fake_instance
    life = registered(root, home)
    turn(life)
    life.board.tool("write", "draft", text="abandoned content")
    (home / "script.json").write_text(json.dumps([result("continue", NEW)]))
    assert life.run(max_calls=1) == "agy_blocked"
    state = life.store.load_state()
    assert state.pop("agy_in_flight")
    state["agy_reviewed"] = True
    life.store.save_state(state)
    life.board.tool("delete", "draft")
    resumed = turn(Life(root, echo=lambda *_: None))
    assert "do not replay" in resumed and "abandoned content" not in resumed
    assert "<board>" in resumed and "## self" in resumed


def test_skills_command_output_and_visibility_are_diffed_as_whole_panels(fake_instance):
    root, home = fake_instance
    life = registered(root, home)
    life.board.tool("write", "custom", text="---\ncommand: cat signal\ncooldown: 0\n---")
    (home / "signal").write_text("SUNRISE")
    assert "SUNRISE" in turn(life)
    assert "## custom" not in turn(life)
    (home / "signal").write_text("SUNSET")
    skill = home / "skills/orchard"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\ndescription: tending fruit trees\n---")
    changed = turn(life)
    assert "SUNSET" in changed and "tending fruit trees" in changed and "## self" not in changed
    life.board_tool({"action": "hide", "name": "custom"})
    hidden = turn(life)
    assert "## custom · cleared" in hidden and "SUNSET" not in hidden and "## skills" not in hidden


def test_seen_failure_recovery_refreshes_full_board_on_next_normal_turn(fake_instance):
    from test_agy_recover import fail, play

    steps = [result("continue"), fail("seen error"), result("continue"), result("continue")]
    _, home, outcome = play(fake_instance, steps, keep_alive=False, calls=4)
    assert outcome == "max_calls"
    calls = read_calls(home)
    assert "<board" not in calls[2]["prompt"] and "never repeat a send" in calls[3]["prompt"]
    assert "## skills" in calls[4]["prompt"] and "<board>" in calls[4]["prompt"]
