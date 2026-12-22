from types import SimpleNamespace
import json
import pytest
from station import agy_focus as focus

@pytest.mark.parametrize('week,short,allowed', [('0%','disabled',False),('46%','disabled',True),('disabled','0%',False),('disabled','disabled',False),('46%','unknown',False)])
def test_quota_windows(tmp_path,monkeypatch,week,short,allowed):
    agy=SimpleNamespace(command='offline',home=tmp_path)
    text=f'Gemini Models\tWeekly Limit Remaining\t{week}\t2026-12-20T15:10:31Z\nGemini Models\tFive Hour Limit Remaining\t{short}\t\n'
    monkeypatch.setattr(focus.subprocess,'run',lambda *a,**kw:SimpleNamespace(stdout=json.dumps(dict(status='SUCCESS',response=text))))
    assert bool(focus.quota(agy).get('Gemini Models')) is allowed

def test_wait_bounded_before_call(tmp_path):
    from test_loop import make
    import time
    from station.llm import LLMError
    life=make(tmp_path,[]);life.cfg['provider']='agy'
    life.cfg['errors'].update(wait_minutes=10,max_wait_minutes=360)
    waits=[];life._pause=waits.append
    life._model_failed([(time.time(),LLMError('quota','quota'))]*7)
    assert waits==[900]
