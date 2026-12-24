"""Dates, excerpts, automatic recall choices, corrections and cards."""

import datetime as dt
import json
import sqlite3
from contextlib import closing

import pytest

from station import clock
from station.cli import main
from station.config import load
from station.excerpt import excerpt
from station.memory import Memory, chat_chunks
from station.store import Store

from test_memory import FakeEmbeddings, diary, memory, root, say, thread  # noqa: F401

DAY = dt.date(2026, 11, 1)


def result(text):
    return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": text}]}


def auto(root, distance=1.0):  # noqa: F811
    cfg = load(root)
    cfg["memory"]["recall_max_distance"] = distance
    return Memory(root, cfg, Store(root / "state").ledger, auto=True)


def test_only_station_dates_a_conversation():
    msgs = [say("user", "<env>2026-11-01 Sun 09:00 PST Woke after 30 minutes.</env>"),
            result("log: 2026-11-05 Thu 08:00 done"), say("assistant", "a" * 1300),
            say("user", "<env>11-01 09:05 · message · Mara: 2026-11-09 Mon 10:00 see you</env>"),
            say("assistant", "b" * 1300)]
    assert [c.ts for c in chat_chunks("main", msgs, True)] == [clock.wall(DAY, 9, 0)] * 2


def test_old_wrong_dates_are_corrected_in_place(root, monkeypatch):  # noqa: F811
    fake = FakeEmbeddings(monkeypatch)
    thread(root, "main", [say("user", "<env>2026-11-01 Sun 09:00 PST Woke.</env>"), say("assistant", "sea " * 400)])
    mem = memory(root)
    mem.sync()
    before = mem.search("sea")[0][0]
    calls = len(fake.calls)
    with closing(mem.connect()) as db:  # as an older version left it
        db.execute("UPDATE chunks SET ts = 1")
        db.execute(f"UPDATE {mem.vt} SET ts = 1.0")
        db.execute("PRAGMA user_version = 0")
    mem = memory(root)
    assert mem.sync()["embedded"] == 0 and len(fake.calls) == calls  # no new vectors, no cost
    after = mem.search("sea", since=clock.wall(DAY, 0, 0))[0][0]
    assert after["ts"] == clock.wall(DAY, 9, 0)
    assert (after["id"], after["text"]) == (before["id"], before["text"])
    assert mem.sync()["changed"] == 0


def test_excerpt_is_cut_around_the_match():
    text = "station: 2026-11-01 Sun 09:00 PST Woke.\nme: [bash] " + "x " * 300 + "\nme: the frozen galaxy lyric was misheard " + "y " * 300
    out = excerpt(text, "frozen galaxy", 120)
    assert "frozen galaxy lyric" in out and out.startswith("…") and out.endswith("…") and len(out) <= 120
    assert "速冻银河" in excerpt("无关" * 200 + "把歌词听成速冻银河了" + "其他" * 200, "速冻银河", 80)


def test_excerpt_without_a_match_starts_at_prose():
    text = "station: 2026-11-01 Sun 09:00 PST Woke.\nme: [bash] ls\nstation: [result] " + "z " * 200 + "\nme: I liked the sea today. " + "w " * 200
    assert excerpt(text, "unrelated", 100).startswith("…me: I liked the sea")
    assert excerpt("short", "x", 100) == "short"


def test_automatic_recall_drops_repeats_and_weak_results(root, monkeypatch):  # noqa: F811
    FakeEmbeddings(monkeypatch)
    mem = memory(root)
    for i in range(3):
        mem.add_note(f"harbour seals swimming near lighthouse {i}")
    other = mem.add_note("harbour bakery sourdough")
    assert len(mem.search("harbour seals", limit=3)[0]) == 3  # a search you ask for hides nothing
    ids = [r["id"] for r in auto(root).search("harbour seals", limit=3)[0]]
    assert len(ids) == 2 and other in ids
    assert auto(root, 0.36).search("quantum chromodynamics", limit=3)[0] == []


def test_routine_conversations_rank_lower(root, monkeypatch):  # noqa: F811
    FakeEmbeddings(monkeypatch)
    routine = [say("assistant", "check messages nothing new sleep " * 45 + str(i)) for i in range(12)]
    thread(root, "main", routine)
    mem = memory(root)
    mem.sync()
    note = mem.add_note("messages from Mara about the violin")
    assert auto(root).search("check messages", limit=2)[0][0]["id"] == note
    assert mem.search("check messages", limit=2)[0][0]["kind"] == "chat"


def test_correction_is_shown_and_survives_a_rebuild_and_an_edit(root, monkeypatch, capsys):  # noqa: F811
    FakeEmbeddings(monkeypatch)
    diary(root, "2026-11-01", "## 09:00\n\nMaren and I have the same number of coins.\n")
    mem = memory(root)
    mem.sync()
    cid = mem.search("coins")[0][0]["id"]
    assert main(["--root", str(root), "memory", "correct", str(cid), "It is one shared wallet."]) == 0
    assert "shared wallet" in mem.search("coins")[0][0]["correction"]["text"]
    main(["--root", str(root), "memory", "show", str(cid)])
    out = capsys.readouterr().out
    assert "[corrected " in out and "same number of coins" in out
    diary(root, "2026-11-01", "## 09:00\n\nMaren and I have the same number of coins!\n")
    mem.sync()
    edited = mem.search("coins")[0][0]
    assert edited["id"] != cid and "shared wallet" in edited["correction"]["text"]
    mem.correct(edited["id"], None)
    assert "correction" not in mem.search("coins")[0][0]
    for bad in ("", "x" * 1001):
        with pytest.raises(ValueError):
            mem.correct(edited["id"], bad)
    with pytest.raises(ValueError):
        mem.correct(999, "x")


def test_cards_are_searched_and_follow_their_files(root, monkeypatch):  # noqa: F811
    FakeEmbeddings(monkeypatch)
    cards = root / "home" / "cards"
    cards.mkdir()
    (cards / "mara.md").write_text("# Mara\n\nSaid: likes violin music.\n")
    secret = root / "secret.md"
    secret.write_text("violin password")
    (cards / "link.md").symlink_to(secret)
    mem = memory(root)
    assert len(mem.sync()["failed"]) == 1  # a link out of the home is not followed
    found = mem.search("violin", kind="card")[0]
    assert [r["title"] for r in found] == ["card mara"]
    with pytest.raises(ValueError):
        mem.forget(found[0]["id"])
    (cards / "mara.md").unlink()
    mem.sync()
    assert mem.search("violin")[0] == []