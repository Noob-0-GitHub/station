import pytest
from station.router import thread_config
from test_loop import make


def test_configured_main_only(tmp_path):
    life = make(tmp_path, [])
    life.state = {'current':'main', 'threads':{'main':{'status':'active','model_override':{
        'provider':'codex','model':'stale','effort':'low','fallback':[]}}}}
    assert thread_config(life.cfg,life.state)['model']==life.cfg['model']
    assert thread_config(life.cfg,life.state)['effort']=='low'
    for args in [dict(provider='codex',model='other'),dict(fallback=[])]:
        with pytest.raises(ValueError,match='main'):
            life.focus_tool(dict(action='model',**args))
    life.focus_tool(dict(action='model',effort='high'))
    assert life.state['threads']['main']['model_override']=={'effort':'high'}
    life.focus_tool(dict(action='model',inherit=True))
    assert 'model_override' not in life.state['threads']['main']
