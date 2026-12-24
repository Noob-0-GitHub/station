import json
from pathlib import Path
import time

import pytest

from station import cli
from test_agy import fake_instance, native_script, result  # noqa: F401


def pace(root, *args):
    return cli.main(["--root", str(root), "pace", *args])


def test_live_override(tmp_path, capsys, monkeypatch):
    path = tmp_path / "station.yaml"
    path.write_text("pace: {gap_seconds: 12}\n")
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)

    def status(*args):
        assert pace(tmp_path, *args) == 0
        return capsys.readouterr().out

    assert "effective=12s" in status()
    assert "effective=0s" in status("0", "--for", "10m")
    now += 599
    assert "effective=0s" in status()
    now += 1
    assert "effective=12s" in status()
    assert "effective=1.5s" in status("1.5", "--for", "24h")
    assert "effective=90s" in status("90", "--for", "1s")
    assert "effective=12s" in status("reset")
    assert path.read_text() == "pace: {gap_seconds: 12}\n"

@pytest.mark.parametrize("args", [
    ("-1", "--for", "10m"), ("nan", "--for", "10m"), ("inf", "--for", "1s"),
    ("0",), ("0", "--for", "0m"), ("0", "--for", "86401s"), ("0", "--for", "2d"),
    ("reset", "--for", "1h"), ("--for", "1m"),
])
def test_invalid(tmp_path, args, capsys):
    assert pace(tmp_path, "4", "--for", "1h") == 0
    capsys.readouterr()
    assert pace(tmp_path, *args) != 0
    assert pace(tmp_path) == 0
    assert "effective=4s" in capsys.readouterr().out

@pytest.mark.parametrize("reset", [False, True])
def test_sleep_policy(tmp_path, capsys, reset):
    from test_loop import make, use

    life = make(tmp_path, [[use("register", "r", name="Lin")],
                           [use("schedule", "s", action="sleep")]])
    flags = ["--reset-on-sleep"] if reset else []
    assert pace(tmp_path, "7", "--for", "2h", *flags) == 0
    capsys.readouterr()
    life.run(max_calls=2)
    assert pace(tmp_path) == 0
    assert ("effective=0s" if reset else "effective=7s") in capsys.readouterr().out

def test_interturn_change(tmp_path, monkeypatch):
    from test_loop import make

    life = make(tmp_path, [])
    life.state["status"] = "registered"
    life.cfg["pace"]["gap_seconds"] = 5
    waits = []

    def tick(seconds):
        waits.append(seconds)
        assert len(waits) <= 2
        pace(tmp_path, "1.5" if len(waits) == 1 else "0", "--for", "5m")

    monkeypatch.setattr(time, "sleep", tick)
    life.pace()
    assert sum(waits) == pytest.approx(1.5, abs=.1)
    life.pace()
    assert len(waits) == 2

@pytest.mark.parametrize("warm", [False, True])
def test_mid_turn_from_zero(fake_instance, warm):
    root, home = fake_instance
    (home / "account-test").touch()
    fake = root / "agy-fake"
    # Isolated Python ignores PYTHONPATH; explicitly run the checkout under test.
    loader = f"import sys,runpy;sys.path.insert(0, {str(Path(cli.__file__).parents[1])!r});"
    trigger = f"loader = {loader!r}\n" + r"""
import subprocess, time
if resume:
    def invoke(n):
        subprocess.run([sys.executable, '-IB', '-c', loader +
                        "runpy.run_module('station.agy_pace', run_name='__main__')"],
                       input=json.dumps({'invocationNum': n}), text=True, stdout=subprocess.PIPE, check=True)
    def change(gap):
        subprocess.run([sys.executable, '-IB', '-c', loader +
                        "from station.cli import main;sys.exit(main())", '--root', str(Path.cwd().parent),
                        'pace', gap, '--for', '10m'], stdout=subprocess.PIPE, check=True)
    invoke(0)
    change('0.35')
    start = time.monotonic()
    invoke(1)
    Path('elapsed').write_text(str(time.monotonic() - start))
    change('0')
    invoke(2)
else:
    assert 'STATION_PACE_DIR' not in os.environ
"""
    fake.write_text(fake.read_text().replace('frame = json.loads', trigger + '\nframe = json.loads'))
    native_script(root, home, [result('continue')], f', execution: account, keep_alive: {warm}')
    assert float((home / 'elapsed').read_text()) >= .35
    events = [json.loads(line) for line in (root / 'state/log.jsonl').read_text().splitlines()]
    rows = [e for e in events if e['kind'] == 'agy_pace']
    assert len(rows) == 1 and rows[0]['initial'] and rows[0]['waits'] == 1

@pytest.mark.parametrize("warm", [False, True])
def test_live_hook_earns_timeout_credit(tmp_path, warm):
    import sys
    from station.agy_pace import communicate
    from station.agy_warm import PrintSession

    assert pace(tmp_path, "1.2", "--for", "1h") == 0
    code = f"import sys;sys.path.insert(0, {str(Path(cli.__file__).parents[1])!r})\n" + r"""
import io, json
from station.agy_pace import hook
sys.stdin.readline()
sys.stdin = io.StringIO('{"invocationNum":1}')
hook()
print(json.dumps(dict(event='result', result=dict(status='SUCCESS', conversation_id='a'))), flush=True)
"""
    env = {"HOME": str(tmp_path), "STATION_ROOT": str(tmp_path)}
    args = ([sys.executable, '-IB', '-c', code], tmp_path, env, 'start\n', .8, 0, False, {})
    session = PrintSession()
    try:
        _, stats = session.exchange(*args, 'a') if warm else communicate(*args)
        assert stats['waits'] == 1
    finally:
        session.close()

@pytest.mark.parametrize("gap", [".nan", ".inf"])
def test_reject_nonfinite_defaults(tmp_path, gap):
    (tmp_path / "station.yaml").write_text(
        f"pace: {{gap_seconds: {gap}}}\nbrowser: {{binary: /bin/true}}\n"
        "credits: {allowances: {daily: 5, weekly: 17.5}}\n")
    assert cli.check(tmp_path) == 2
