import json
import pytest
from station.agy import NativeTurns
from station.config import load
from test_agy import CID, fake_instance, result


def test_delta(fake_instance):
    root, home = fake_instance
    turns = NativeTurns(load(root),home)
    a,b = result('sleep'),result('sleep')
    b['usage'].update(input_tokens=23,cache_read_tokens=80,output_tokens=18,thinking_tokens=5)
    (home/'script.json').write_text(json.dumps([a,b]))
    initial, state = turns.turn('first',{},True)
    response, _ = turns.turn('second',state,True)
    assert initial['usage']['input_tokens'] == 16
    assert response['usage']['input_tokens'] == 7
    assert response['usage']['output_tokens'] == 10
    assert response['usage']['cache_read_input_tokens'] == 50
    assert response['usage']['thinking_tokens'] == 3

def test_history(tmp_path):
    from station import agy_meter as m
    t=1800018000
    def rows(n, reset='2030-01-01T00:00:00Z'):
        return f'Gemini Models\tWeekly Limit Remaining\t{n}%\t{reset}\nGemini Models\tFive Hour Limit Remaining\tdisabled\t\n'
    for i,n in enumerate([30,20,21,10]):m.record(tmp_path,t+i*900,rows(n))
    view=m.report(tmp_path,t+2700,1)
    assert view['pools']['gemini']['weekly']['level']=='critical'
    assert view['pools']['gemini']['five_hour']['level']=='disabled'
    assert sum(x['change_pp'] or 0 for x in view['days'] if x['window']=='weekly')==20
    m.record(tmp_path,t+3600,rows(100,'2030-01-08T00:00:00Z'))
    view=m.report(tmp_path,t+3600,1)
    assert view['pools']['gemini']['weekly']['level']=='ok'
    assert sum(x['resets'] for x in view['days'])==1
    m.record(tmp_path,t+4500,None)
    view=m.report(tmp_path,t+4500,1)
    assert view['stale'] and view['failures']==1
    assert not m.warning(tmp_path,t+6000)


def test_retention(tmp_path):
    from station import agy_meter as m
    import sqlite3
    for i in [0,310,399,400]:m.record(tmp_path,1800018000+i*86400,'Gemini Models\tWeekly Limit Remaining\t0%\t2030-01-01T00:00:00Z\nGemini Models\tFive Hour Limit Remaining\tdisabled\t')
    v=m.report(tmp_path,1800018000+400*86400,365)
    assert len(v['days'])==6 and v['samples_retained']<=3
    assert 'exhausted' in m.warning(tmp_path,1800018000+400*86400).lower()
    assert sum(p.stat().st_size for p in tmp_path.iterdir())<32*1024**2

def test_cli(fake_instance,capsys):
    from station import cli
    from station.ledger import Ledger
    root,home=fake_instance
    (root/'state').mkdir(exist_ok=True)
    log=Ledger(root/'state/ledger.db')
    log.add('model',provider='agy',thread='main',model='gemini-4-neon-high',tokens=88888,units={'input_tokens':88888})
    log.add('model',provider='agy',thread='t1',model='gemini-4-neon-high',tokens=21,units={'input_tokens':12,'output_tokens':9,'thinking_tokens':5,'agy_meter':'delta'})
    base=['--root',str(root),'credits']
    assert cli.main(base+['--sample','--days','7','--hourly','--json'])==0
    data=json.loads(capsys.readouterr().out)['agy']
    assert data['pools']['gemini']['weekly']['remaining']==50
    assert data['local'][0]['thread']=='t1' and data['local'][0]['tokens']==21
    assert data['local'][0]['thinking']==5 and data['excluded']==1
    assert len(data['hourly'])==1 and not (home/'calls.jsonl').exists()
    assert cli.main(base)==0
    assert 'AGY shared Gemini' in capsys.readouterr().out


def test_panel(fake_instance):
    from station.loop import Life
    from station.agy_meter import record
    root,home=fake_instance
    life=Life(root)
    assert not life._panel_credits()
    import time
    record(root/'state',time.time(),'Gemini Models\tWeekly Limit Remaining\t20%\t\nGemini Models\tFive Hour Limit Remaining\tdisabled\t')
    assert 'warning' in (life._panel_credits() or '')

def test_rotation(fake_instance):
    from test_agy import summary
    root,home=fake_instance
    native=NativeTurns(load(root),home)
    prev={'input_tokens':3,'cache_read_input_tokens':20,'output_tokens':24,'thinking_tokens':1}
    next_id='aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
    (home/'script.json').write_text(json.dumps([summary(),result('sleep',cid=next_id)]))
    res,state=native.turn('test',dict(conversation=CID,agent=native.agent,turns=2,meter_total=prev),True)
    assert state['conversation']==next_id
    assert state['_summary_usage']['output_tokens']==16
    assert res['usage']['output_tokens']==8


def test_baseline(fake_instance):
    root,home=fake_instance
    native=NativeTurns(load(root),home)
    (home/'script.json').write_text(json.dumps([result('sleep'),result('sleep')]))
    res,state=native.turn('test',dict(conversation=CID,agent=native.agent,agent_version=native.agent_version()),True)
    assert res['usage']['agy_meter']=='baseline' and not res['usage']['input_tokens']
    state['meter_total']['output_tokens']=500
    res,_=native.turn('test',state,True)
    assert res['usage']['agy_meter']=='baseline' and not res['usage']['output_tokens']


def test_forecast_and_cycle(tmp_path):
    from station import agy_meter as m
    t=1800018000
    for i in range(9):
        m.record(tmp_path,t+i*900,f'Gemini Models\tWeekly Limit Remaining\t{100-i}%\t2027-01-20T13:00:00Z\nGemini Models\tFive Hour Limit Remaining\tdisabled\t')
    view=m.report(tmp_path,t+7200,7)
    assert view['pools']['gemini']['weekly']['net_pp_per_hour']==4
    assert view['pools']['gemini']['weekly']['estimated_exhaustion']==t+90000
    assert view['cycles'][0]['change_pp']==8
    assert view['cycles'][0]['samples']==9
    assert view['cycles'][0]['peak_pp']==1

def test_shared_pool_independence(fake_instance):
    from station.agy_focus import resolve
    from station.llm import LLMError
    from unittest.mock import patch
    root,home=fake_instance
    native=NativeTurns(load(root),home)
    text='Gemini Models\tWeekly Limit Remaining\t0%\t\nGemini Models\tFive Hour Limit Remaining\tdisabled\t\nClaude and GPT models\tWeekly Limit Remaining\t80%\t\nClaude and GPT models\tFive Hour Limit Remaining\t100%\t'
    with patch('station.agy_focus.fetch',return_value=text):
        with pytest.raises(LLMError,match='quota'):resolve(native,dict(model='gemini-4-neon'))
        assert resolve(native,dict(model='claude-opus-5-5',effort='high'))[0]=='claude-opus-5-5'
    with patch('station.agy_focus.fetch',return_value=None):
        with pytest.raises(LLMError,match='quota'):resolve(native,dict(model='gemini-4-neon'))
