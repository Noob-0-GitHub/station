"""Offline multi-turn contract: one real child process, synthetic NDJSON frames."""
import json
import os
import sys
import textwrap

import pytest

from station.loop import Life
from station.llm import LLMError
from test_agy import CID, NEW, FAKE, fake_instance, read_calls, result, summary  # noqa: F401


def setup_worker(fake_instance, steps, *, enabled=True):
    root, home = fake_instance
    header, rest = FAKE.split('frame = json.loads(sys.stdin.readline())')
    body = """
frame = json.loads(line)
with open('workers', 'a') as log:
    print(os.getpid(), file=log)
""" + rest.replace('if step == "interrupted":', '''
if step == "hang":
    import time
    time.sleep(20)
if step == "partial":
    print('{', end='', flush=True)
    sys.exit(0)
if step == "interrupted":''') + "\nsys.stdout.flush()\n"
    (root/'agy-fake').write_text(f'#!{sys.executable}\n' + header + 'for line in sys.stdin:\n' + textwrap.indent(body, '    '))
    (home/'script.json').write_text(json.dumps(steps))
    life = Life(root, echo=lambda *_: None)
    life.cfg['agy'].update(keep_alive=enabled, rotate_after_turns=20)
    return life, home


def pids(home):
    return [int(s) for s in (home/'workers').read_text().splitlines()]


def test_registered_turns_reuse_one_worker_and_close_on_exit(fake_instance):
    life, home = setup_worker(fake_instance, [result('register', name='Lin'), result('continue'), result('continue')])
    assert life.run(max_calls=3) == 'max_calls'
    a, b, c = pids(home)
    assert a != b == c
    with pytest.raises(ProcessLookupError):
        os.kill(c, 0)
    assert not life.store.load_state().get('agy_in_flight')

@pytest.mark.parametrize('failure', ['partial', 'hang', 'interrupted', result('continue', NEW)])
def test_uncertain_second_request_recovers_once_without_replay(fake_instance, failure):
    life, home = setup_worker(fake_instance, [result('register', name='Lin'), result('continue'), failure, failure, result('continue')])
    life.cfg['agy']['timeout_seconds'] = 1
    broken = not isinstance(failure, dict)
    assert life.run(max_calls=3) == ('max_calls' if broken else 'agy_blocked')
    assert bool(life.store.load_state().get('agy_in_flight')) is not broken
    if not broken:
        assert Life(home.parent, echo=lambda *_: None).run(max_calls=1) == 'agy_blocked'
    a, b, c, *recovery = pids(home)
    assert a != b == c
    assert len(set(recovery)) == len(recovery) == 2 * broken and c not in recovery  # a new process each time
    calls = read_calls(home)
    assert all('never repeat a send' in x['prompt'] for x in calls[3:])
    assert not list(home.glob('.station-pace-*'))
    assert not any('fake-private-value' in f.read_text() for f in (home.parent/'state').glob('*.jsonl'))


def test_rotation_closes_worker_before_summary(fake_instance):
    life, home = setup_worker(fake_instance, [result('register', name='Lin'), result('continue'),
                                             summary(), result('continue', NEW)])
    life.cfg['agy']['rotate_after_turns'] = 2
    assert life.run(max_calls=3) == 'max_calls'
    assert len(set(pids(home))) == 4
    assert life.store.load_state()['threads']['main']['agy']['conversation'] == NEW


def test_default_keeps_one_shot(fake_instance):
    life, home = setup_worker(fake_instance, [result('register', name='Lin'), result('continue'), result('continue')])
    del life.cfg['agy']['keep_alive']
    assert life.run(max_calls=3) == 'max_calls'
    assert len(set(pids(home))) == 3


def test_invalid_setting(fake_instance):
    life, _ = setup_worker(fake_instance, [], enabled='false')
    with pytest.raises(LLMError, match='keep_alive'):
        life.native_agy()


def test_changed_route_and_usage(fake_instance):
    second = result('continue')
    second['usage']['output_tokens'] += 7
    life, home = setup_worker(fake_instance, [result('continue'), second, second])
    native = life.native_agy()
    try:
        _, state = native.turn('first', {}, True)
        response, state = native.turn('second', state, True)
        assert response['usage']['output_tokens'] == 7
        native.effort = 'low' if native.effort != 'low' else 'high'
        native.turn('third', state, True)
        a, b, c = pids(home)
        assert a == b != c
    finally:
        native.close()


def test_worker_survives_sleep(fake_instance, monkeypatch):
    life, home = setup_worker(fake_instance, [result('register', name='Lin'), result('sleep', minutes=0), result('continue')])
    def wait(**kwargs):
        os.kill(pids(home)[-1], 0)
        life.state['sleep'] = None
        return [dict(type='text', text='woke')]
    monkeypatch.setattr(life, 'wait', wait)
    assert life.run(max_calls=3) == 'max_calls'
    a, b, c = pids(home)
    assert a != b == c


def test_idle_worker_is_recycled_daily(fake_instance):
    from station import clock
    from station.schedule import next_morning
    import time
    life, home = setup_worker(fake_instance, [result('continue')])
    native = life.native_agy()
    life._native_session = session = native.session
    try:
        life._recycle_worker()  # nothing running
        native.turn('first', {}, True)
        life._recycle_worker()
        assert session.proc is not None  # launched after the last 04:00
        session.launched = next_morning(time.time(), '04:00') - 86400 * 2
        life.cfg['agy']['recycle_at'] = None
        life._recycle_worker()
        assert session.proc is not None
        life.cfg['agy']['recycle_at'] = '04:00'
        life._recycle_worker()
        assert session.proc is None
    finally:
        native.close()


def test_updated_cli_gets_a_new_worker(fake_instance):
    life, home = setup_worker(fake_instance, [result('continue')] * 3)
    native = life.native_agy()
    try:
        _, state = native.turn('first', {}, True)
        _, state = native.turn('second', state, True)
        path = home.parent/'agy-fake'
        path.write_text(path.read_text() + '# new version\n')
        native.turn('third', state, True)
        a, b, c = pids(home)
        assert a == b != c
    finally:
        native.close()


def test_invalid_recycle_time(fake_instance):
    life, _ = setup_worker(fake_instance, [])
    life.cfg['agy']['recycle_at'] = '4am'
    with pytest.raises(LLMError, match='recycle_at'):
        life.native_agy()


def test_pace_is_per_request_and_split_frames(tmp_path):
    from station.agy_warm import PrintSession
    code = """
from pathlib import Path
import os, sys, json
p = Path(os.environ['STATION_PACE_DIR'])
for n, line in enumerate(sys.stdin):
    assert not (p / 'initial').exists()
    if not n:
        (p / 'initial').touch()
        (p / 'done-1').touch()
        (p / 'trace').write_text('{"n":1}')
    frame = dict(event='result', result=dict(status='SUCCESS', conversation_id='a', response='x'*150000))
    print(json.dumps(frame), flush=True)
"""
    session = PrintSession()
    def send():
        trace = {}
        out, stats = session.exchange([sys.executable, '-IB', '-c', code], tmp_path, {},
                                      'x'*140000+'\n', 3, 60, False, trace, 'a')
        assert len(json.loads(out)['result']['response']) == 150000
        return stats, trace
    try:
        first, cold = send()
        second, warm = send()
        assert not cold['worker_reused'] and warm['worker_reused']
        assert first['waits'] == 1 and cold['invocations'] == [{'n': 1}]
        assert second['waits'] == 0 and not second['initial'] and warm['invocations'] == []
    finally:
        session.close()


def test_quota_backoff_releases_worker(fake_instance, monkeypatch):
    from station import agy_focus
    from station.loop import Stop
    life, home = setup_worker(fake_instance, [result('register', name='Lin'), result('continue')])
    def quota(_):
        return {} if (home/'workers').exists() and len(pids(home)) == 2 else {'Gemini Models': True}
    monkeypatch.setattr(agy_focus, 'quota', quota)
    def pause(seconds):
        assert seconds == 60
        with pytest.raises(ProcessLookupError):
            os.kill(pids(home)[-1], 0)
        raise Stop()
    monkeypatch.setattr(life, '_pause', pause)
    assert life.run(max_calls=3) == 'stopped'
