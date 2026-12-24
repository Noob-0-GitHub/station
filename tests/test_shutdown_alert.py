import runpy
from pathlib import Path


def test_shutdown(tmp_path):
    alert = runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    out = []
    down = dict(active='inactive', result='success', end=1000, age=12)
    state = dict(last_exit=dict(ts=1000, reason='stopped after a failed model call (request)'), agy_in_flight=True)
    error = dict(ts=999, fatal=True, where='model', message='agy turn timed out; private @everyone')
    def tick(unit, state=state, send=out.append):
        alert(tmp_path, unit, state, [error], send)
    tick(down)
    tick(dict(down, age=300))
    tick(dict(down, active='active'))
    assert len(out)==1
    p=out[0]; e=p['embeds'][0]
    assert e['title']=='Station · Unexpected Shutdown' and e['color']==0xED4245
    assert e['description']=='```log\nERROR  station.agy   Native turn timed out.\nHOLD   station.loop  Review side effects before resuming.\n```'
    assert p['allowed_mentions']=={'parse':[]} and p['enforce_nonce']

def test_threshold_and_maintenance(tmp_path):
    check = runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    out=[]
    for active,age,reason in [('inactive',900,'stopped'),('inactive',900,'reload'),('failed',179,''),('activating',600,'')]:
        check(tmp_path,dict(active=active,result='success' if reason else 'exit-code',age=age,end=900),
              dict(last_exit=dict(ts=900,reason=reason)),[],out.append)
    assert not out
    check(tmp_path,dict(active='failed',result='oom-kill',age=180,end=900),{},[],out.append)
    assert 'Out of memory' in out[0]['embeds'][0]['description']

def test_delivery(tmp_path):
    check=runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    down=dict(active='inactive',result='success',age=300,end=900)
    state=dict(last_exit=dict(ts=900,reason='stopped after a failed model call (rate_limit)'))
    events=[]
    def post(p):
        events.append(p['nonce'])
        if len(events)==1:
            return False
        raise TimeoutError
    for _ in range(4):
        try:
            check(tmp_path,down,state,[],post)
        except TimeoutError:
            pass
    assert len(events)==3 and len(set(events))==1

def test_distinct_outages(tmp_path):
    check=runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    out=[]
    for boot,stamp,end in [('a',11,900),('a',11,901),('a',12,901),('b',12,901)]:
        check(tmp_path, dict(active='failed',result='signal',age=190,end=end,boot=boot,stamp=stamp),{},[],out.append)
    assert len(out)==len({m['nonce'] for m in out})==3

def test_dns_and_expiry(tmp_path,monkeypatch):
    import socket,time
    check=runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    out=[]
    def send(p):
        out.append(p)
        if len(out)<4:
            raise socket.gaierror()
        raise TimeoutError()
    for now in (100,130,160,190,400):
        monkeypatch.setattr(time,'monotonic',lambda:now)
        try:
            check(tmp_path,dict(active='failed',result='signal',age=300,end=900),{},[],send)
        except OSError:
            pass
    assert len(out)==4

def test_restart_loops(tmp_path):
    check=runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    out=[]
    errors=[]
    for now in (100,140,200,290,340):
        errors.append(dict(ts=now,where='launcher',kind='crash'))
        check(tmp_path,dict(active='active',result='success',now=now,start=90,boot='a'),{},errors,out.append)
        if now<280:
            assert not out
    assert len(out)==1 and 'launcher' in out[0]['embeds'][0]['description']
    check(tmp_path,dict(active='active',result='success',now=400,start=90,boot='a',confirmed=390),{},errors,out.append)
    for now in (410,480,600,650):
        check(tmp_path,dict(active='activating',sub='auto-restart',now=now,result='exit-code',boot='a',stamp=now),{},[],out.append)
    assert len(out)==2 and 'systemd' in out[-1]['embeds'][0]['description']

def test_main_post_failure(tmp_path,monkeypatch):
    import sys,types,json
    directory=tmp_path/'.station/state'
    directory.mkdir(parents=True)
    (directory/'state.json').write_text('{}')
    monkeypatch.setenv('HOME',str(tmp_path))
    monkeypatch.setenv('ALERT_HOME','123')
    main=runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['main']
    unit=dict(active='failed',sub='failed',result='signal',age=400,end=100,stamp=800,boot='boot')
    monkeypatch.setitem(main.__globals__,'sample',lambda _:unit.copy())
    class Refused(Exception): pass
    out=[]
    def request(home,path,body,mime):
        assert path=='/channels/123/messages'
        out.append(json.loads(body)['nonce'])
        if len(out)==1:
            raise Refused('Discord HTTP 502')
        return dict(channel_id='123',author={'id':'bot'},id='456')
    api=types.SimpleNamespace(Refused=Refused,request=request,policy=lambda h:dict(channels={'123':'write'},bot='bot'),
                              private=lambda *args:False,scope=lambda *args:None,snow=str)
    monkeypatch.setitem(sys.modules,'discord_cli',api)
    for _ in range(3):
        try:
            main()
        except RuntimeError as exc:
            assert str(exc)=='Discord delivery uncertain'
    assert len(out)==2 and len(set(out))==1


def test_every_uncommitted_stop_names_a_cause(tmp_path):
    check=runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    cases=[('agy did not report a completed turn; SECRET','request','Native turn ended without completing.'),
           ('agy returned invalid final response (SECRET); not replaying','request','Invalid closing response.'),
           ('something new: SECRET','auth','Authentication failed.'),
           (None,None,'Cause not recorded.')]
    for i,(message,kind,label) in enumerate(cases):
        out=[]
        errors=[dict(ts=999,fatal=True,where='model',kind=kind,message=message)] if message else []
        check(tmp_path,dict(active='inactive',result='success',end=1000,age=12,stamp=i),
              dict(agy_in_flight=True),errors,out.append)
        text=out[0]['embeds'][0]['description']
        assert 'ERROR  station.agy   '+label in text and 'Review side effects' in text and 'SECRET' not in text


def test_early_failure_vs_interrupted_turn(tmp_path):
    import os
    check = runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    directory = tmp_path/'.station/state'
    directory.mkdir(parents=True)
    logs = tmp_path/'.gemini/antigravity-cli/log'
    logs.mkdir(parents=True)
    path = logs/'cli-20261222_232750.log'
    for i, (signal, label) in enumerate([
        ('E1222 23:28:50.001 1 server.go:886] failed to get model config: UNAVAILABLE (code 503)\n'
         'E1222 23:28:51.001 1 printmode.go:331] Print mode: invalid model selection', '503'),
        ('E1222 23:28:51.001 1 session.go:310] Print mode: run ended with error and no response: NOT_FOUND (code 404)', '404'),
        ('private text 503 404', 'Native turn ended without completing.'),
    ]):
        path.write_text(signal+' SECRET')
        os.utime(path, (1000,1000))
        out = []
        check(directory,dict(active='inactive',result='success',end=1000,age=12,stamp=i),
              dict(agy_in_flight=True),[dict(ts=1000,fatal=True,where='model',kind='request',
              message='agy did not report a completed turn')],out.append)
        msg = out[0]['embeds'][0]['description']
        assert label in msg and 'SECRET' not in msg and 'agy_in_flight' not in msg


def test_clean_stop_during_a_native_turn_is_reported(tmp_path):
    check = runpy.run_path(str(Path(__file__).parents[1]/'deploy/station_shutdown.py'))['check']
    down = dict(active='inactive', result='success', age=5, end=900)
    out = []
    check(tmp_path, down, dict(last_exit=dict(ts=900, reason='stopped')), [], out.append)
    assert not out
    check(tmp_path, down, dict(last_exit=dict(ts=900, reason='stopped'), agy_in_flight=True), [], out.append)
    assert len(out) == 1 and 'HOLD' in out[0]['embeds'][0]['description']
