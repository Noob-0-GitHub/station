import runpy, sys, subprocess, os, pwd
from pathlib import Path
from types import SimpleNamespace
from station.errors import ErrorLog
from station.notices import Notices


def test_local_incident_lifecycle(tmp_path, monkeypatch):
    state = tmp_path / '.station/state'
    state.mkdir(parents=True)
    notices = Notices(state)
    account = SimpleNamespace(pw_uid=1001, pw_name='example', pw_dir=str(tmp_path))
    monkeypatch.setattr(pwd, 'getpwuid', lambda uid: account)
    monkeypatch.setattr(sys, 'argv', ['incident-digest', '--apply'])
    monkeypatch.setattr(os, 'umask', lambda _: None)
    discord = ['active', 'a', '0', '1000000']
    def output(cmd, **kw):
        active, run, end, start = discord if 'discord' in cmd[-1] else ('active','s','0','1000000')
        return (f'LoadState=loaded\nActiveState={active}\nResult=success\nInvocationID={run}\n'
                f'ActiveExitTimestampMonotonic={end}\nActiveEnterTimestampMonotonic={start}')
    monkeypatch.setattr(subprocess, 'check_output', output)
    def tick():
        runpy.run_path(str(Path(__file__).parents[1]/'deploy/incident-digest.py'), run_name='__main__')
        return notices.list(unread=True)
    assert tick() == []
    ErrorLog(state).record('memory','tool','secret-content')
    discord[0] = 'failed'
    first = tick()
    assert len(first)==2 and 'secret-content' not in str(first)
    assert 'memory/tool' in notices.render() and 'failed' in notices.render()
    assert tick()==first
    notices.mark_read([i['id'] for i in first])
    assert not tick()
    discord[:] = ['active','b','2000000','9500000']
    recovered, = tick()
    assert recovered['id']==first[1]['id'] and '7.5s' in recovered['text']
    assert 'active again' in notices.render() and 'unknown' in notices.render()
    assert tick()==[recovered]
    assert not (tmp_path/'.station/inbox').exists()
