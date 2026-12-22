"""Local agent mail: the sender (station mail) and the root delivery service (deploy/station-maild).

The service is exercised unprivileged: fake instances all have the test's own uid, so as_user
forks without changing uid, but every home access still goes through the child process.
"""

import importlib.machinery
import importlib.util
import json
import os
import pwd
from pathlib import Path

import pytest

from station import cli, mail
from station.inbox import Inbox

ROOT = Path(__file__).resolve().parents[1]


def load_maild():
    """The service module; MIN_UID lowered because the tests run as root inside `unshare -r`."""
    loader = importlib.machinery.SourceFileLoader("station_maild", str(ROOT / "deploy" / "station-maild"))
    spec = importlib.util.spec_from_loader("station_maild", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.MIN_UID = 0
    return mod


@pytest.fixture
def world(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    me = pwd.getpwuid(os.getuid())
    users = {}
    for name, display in (("mara", "Mara Ellis"), ("gemini", "")):
        (units / f"station-{name}.slice").write_text("")
        home = tmp_path / "home" / name
        (home / ".station" / "state").mkdir(parents=True)
        (home / ".station" / "state" / "state.json").write_text(json.dumps({"name": display or None}))
        users[name] = pwd.struct_passwd((name, "x", 1000 + len(users), me.pw_gid, "", str(home), "/bin/sh"))
    # same uid as the test, so no privilege change is needed
    users = {n: pwd.struct_passwd((p.pw_name, "x", os.getuid(), os.getgid(), "", p.pw_dir, "/bin/sh"))
             for n, p in users.items()}

    def lookup(name):
        return users[name]

    return units, users, lookup


def inbox(users, name):
    return Inbox(Path(users[name].pw_dir) / ".station" / "inbox").peek()


def test_send_validates_and_queues(tmp_path):
    with pytest.raises(ValueError, match="no local agent"):
        mail.send(tmp_path, "nobody", "hi", ["gemini"])
    with pytest.raises(ValueError, match="too long"):
        mail.send(tmp_path, "gemini", "x" * (mail.MAX_CHARS + 1), ["gemini"])
    with pytest.raises(ValueError, match="nothing"):
        mail.send(tmp_path, "gemini", "  ", ["gemini"])
    path = mail.send(tmp_path, "gemini", "hello", ["gemini"])
    assert path.parent.name == "mail-out" and json.loads(path.read_text())["to"] == "gemini"
    assert not list((tmp_path / "mail-tmp").iterdir())


def test_cli_mail_lists_peers_and_reports_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mail, "peers", lambda: ["gemini"])
    assert cli.main(["--root", str(tmp_path), "mail", "--peers"]) == 0
    assert capsys.readouterr().out.strip() == "gemini"
    assert cli.main(["--root", str(tmp_path), "mail", "mara", "hi"]) == 2
    assert "no local agent" in capsys.readouterr().err
    assert cli.main(["--root", str(tmp_path), "mail", "gemini", "hi"]) == 0
    assert len(list((tmp_path / "mail-out").glob("*.json"))) == 1


def test_delivery_is_an_agent_event_and_never_a_person_message(world, tmp_path):
    units, users, lookup = world
    maild = load_maild()
    mail.send(Path(users["mara"].pw_dir) / ".station", "gemini", "hello from Mara", ["gemini"])
    assert maild.run(str(units), str(tmp_path / "state"), lookup) == 0
    [event] = inbox(users, "gemini")
    assert event.type == "agent-mail" and event.text == "hello from Mara"
    assert event.source == "Mara Ellis (local agent mara)"
    assert "agent-mail" in event.render()
    assert not list((Path(users["mara"].pw_dir) / ".station" / "mail-out").iterdir())
    assert inbox(users, "mara") == []
    log = (tmp_path / "state" / "log.jsonl").read_text()
    assert '"delivered"' in log and "hello" not in log  # metadata only


def test_refusals_bounce_to_the_sender(world, tmp_path):
    units, users, lookup = world
    maild = load_maild()
    out = Path(users["gemini"].pw_dir) / ".station" / "mail-out"
    out.mkdir()
    (out / "1.json").write_text(json.dumps({"to": "ghost", "text": "boo"}))
    (out / "2.json").write_text(json.dumps({"to": "gemini", "text": "me"}))
    (out / "3.json").write_text("not json")
    (out / "4.json").symlink_to("/etc/passwd")
    maild.run(str(units), str(tmp_path / "state"), lookup)
    texts = sorted(e.text for e in inbox(users, "gemini"))
    assert all(e.type == "agent-mail-bounce" for e in inbox(users, "gemini"))
    assert any("no local agent named 'ghost'" in t for t in texts)
    assert any("cannot mail yourself" in t for t in texts)
    assert sum("not a message" in t for t in texts) == 2  # bad json and the symlink
    assert not list(out.iterdir())
    assert inbox(users, "mara") == []


def test_rate_limit(world, tmp_path, monkeypatch):
    units, users, lookup = world
    maild = load_maild()
    monkeypatch.setattr(maild, "PER_HOUR", 2)
    root = Path(users["mara"].pw_dir) / ".station"
    for i in range(3):
        mail.send(root, "gemini", f"m{i}", ["gemini"])
    maild.run(str(units), str(tmp_path / "state"), lookup)
    assert len(inbox(users, "gemini")) == 2
    [bounce] = inbox(users, "mara")
    assert "rate limit" in bounce.text


def test_unit_files_are_consistent():
    service = (ROOT / "deploy" / "station-mail.service").read_text()
    path = (ROOT / "deploy" / "station-mail@.path").read_text()
    assert "ExecStart=/usr/local/libexec/station-maild" in service
    assert "PathExistsGlob=/home/%i/.station/mail-out/*.json" in path and "Unit=station-mail.service" in path
    assert mail.OUTBOX == "mail-out" and load_maild().OUTBOX == ".station/mail-out"
    assert mail.MAX_CHARS == load_maild().MAX_CHARS

def lounge_world(world,tmp_path):
    units,users,lookup=world
    for name in ('astra','visitor'):
        (units/f'station-{name}.slice').touch()
        home=tmp_path/'home'/name
        (home/'.station/state').mkdir(parents=True)
        users[name]=pwd.struct_passwd((name,'x',os.getuid(),os.getgid(),'',str(home),'/bin/sh'))
    (tmp_path/'state').mkdir()
    (tmp_path/'state/lounge-members.json').write_text(json.dumps(['mara','astra','gemini']))
    return units,users,lookup


def test_lounge_delivery(world,tmp_path,capsys,monkeypatch):
    units,users,lookup=lounge_world(world,tmp_path)
    daemon=load_maild()
    roots={n:Path(p.pw_dir)/'.station' for n,p in users.items()}
    monkeypatch.setattr(mail,'peers',lambda:['gemini','astra','visitor'])
    for to,msg in [('lounge','first'),('gemini','private-only'),('lounge','second')]:
        assert cli.main(['--root',str(roots['mara']),'mail',to,msg])==0
    capsys.readouterr()
    assert daemon.run(str(units),str(tmp_path/'state'),lookup)==0
    assert not inbox(users,'mara') and not inbox(users,'visitor')
    for name in ('astra','gemini'):
        events=inbox(users,name)
        assert [e.text for e in events if '#lounge' in e.source]==['first','second']
        assert all(e.type=='agent-mail' and 'local agent mara' in e.source for e in events)
    assert [e.text for e in inbox(users,'gemini')]==['first','private-only','second']
    assert len(inbox(users,'astra'))==2
    for name in ('astra','gemini','mara'):
        assert cli.main(['--root',str(roots[name]),'mail','history','lounge','--limit','1'])==0
        out=capsys.readouterr().out
        assert 'second' in out and 'first' not in out and 'private-only' not in out
    assert 'second' not in (tmp_path/'state/log.jsonl').read_text()
    assert len(json.loads((tmp_path/'state/rate.json').read_text())['mara'])==3

def test_lounge_boundaries(world,tmp_path):
    units,users,lookup=lounge_world(world,tmp_path)
    d=load_maild()
    roots={n:Path(p.pw_dir)/'.station' for n,p in users.items()}
    def flush():
        d.run(str(units),str(tmp_path/'state'),lookup)
    mail.send(roots['visitor'],'lounge','outside')
    flush()
    assert inbox(users,'visitor')[0].type=='agent-mail-bounce'
    assert not inbox(users,'astra')
    trap=tmp_path/'trap'
    trap.write_text('untouched')
    folder=roots['gemini']/'mail-history'
    folder.mkdir()
    (folder/'lounge.jsonl').symlink_to(trap)
    mail.send(roots['astra'],'lounge','inside')
    flush()
    assert trap.read_text()=='untouched'
    assert inbox(users,'mara')[0].text=='inside'
    assert inbox(users,'astra')[0].type=='agent-mail-bounce'
    assert not mail.history(roots['visitor'],30)
    assert not inbox(users,'gemini')
    with pytest.raises(ValueError):
        mail.history(roots['astra'],0)
    d.PER_HOUR=1
    mail.send(roots['astra'],'lounge','over limit')
    flush()
    assert len(inbox(users,'mara'))==1
    assert len(mail.history(roots['astra'],30))==1
    (tmp_path/'state/lounge-members.json').unlink()
    mail.send(roots['mara'],'lounge','closed')
    flush()
    assert len(mail.history(roots['astra'],30))==1
