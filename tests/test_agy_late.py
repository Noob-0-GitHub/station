import json, time
from datetime import datetime, timezone
import pytest
from station.agy import NativeTurns
from station.llm import LLMError
from station.config import load
from test_agy import CID, result, fake_instance

@pytest.mark.parametrize('case',['late','stale','mismatch','conflict','denied','hook','other_input','malformed','other_task',
    'keep','keep_empty','keep_wrong_task','keep_extra','keep_interval','keep_wrong_action','keep_bad_text','keep_bad_ack','keep_no_report','keep_truncated'])
def test_late_sleep(fake_instance,case):
    root,home=fake_instance
    native=NativeTurns(load(root),home)
    d=home/'.gemini/antigravity-cli/brain'/CID/'.system_generated/logs'
    d.mkdir(parents=True)
    reply=result('sleep');reply['response']='Finished.' if case!='malformed' else '{bad'
    (home/'script.json').write_text(json.dumps([reply]))
    now=datetime.fromtimestamp(time.time()-(120 if case=='stale' else 0),timezone.utc).isoformat()
    def row(source,typ,**kw):return dict(source=source,type=typ,status='DONE',created_at=now,**kw)
    alarm=dict(action='interval',minutes=2,once=True)
    if case=='hook':alarm['hook']='no'
    task=('wrong' if case=='other_task' else CID)+'/task-1'
    rows=[row('USER_EXPLICIT','USER_INPUT',content='<USER_REQUEST>\nhello\n</USER_REQUEST>'),
          row('MODEL','PLANNER_RESPONSE',tool_calls=[dict(name='finish',args=dict(action='sleep',interval_minutes=-1,name='',text='sleep',schedule=[alarm]))]),
          row('MODEL','GENERIC',content='Task is complete. Summarize what you did and do not call any more tools.' if case!='denied' else 'denied'),
          row('SYSTEM','SYSTEM_MESSAGE',content=f'sender={task} priority=MESSAGE_PRIORITY_HIGH content=Task id "{task}" finished with result:'),
          row('MODEL','PLANNER_RESPONSE',content='Finished.' if case!='mismatch' else 'Other.')]
    if case=='conflict':rows[-1]['tool_calls']=[dict(name='run_command')]
    if case=='other_input':rows.insert(3,rows[0])
    if case.startswith('keep'):
        body=rows[1]['tool_calls'][0]['args']
        del body['schedule']
        if case=='keep_empty':body['schedule']=[]
        if case=='keep_extra':body['station']={'action':'send'}
        if case=='keep_interval':body['interval_minutes']=0
        if case=='keep_wrong_action':body['action']='continue'
        if case=='keep_bad_text':body['text']=None
        if case=='keep_bad_ack':rows[2]['status']='ERROR'
        if case=='keep_wrong_task':rows[3]['content']=rows[3]['content'].replace(CID,'other')
        if case=='keep_no_report':del rows[3]
    data=''.join(json.dumps(dict(x,step_index=i))+'\n' for i,x in enumerate(rows))
    (d/'transcript_full.jsonl').write_text(data.rstrip() if case=='keep_truncated' else data)
    if case in ('keep','keep_empty'):
        res,state=native.turn('hello',dict(conversation=CID,agent=native.agent,agent_version=native.agent_version()),True)
        assert [x['input'] for x in res['content'][1:]]==[{'action':'sleep'}]
        assert res['content'][0]['text']=='sleep' and state['conversation']==CID
        assert ('agy_late_sleep',{'minutes':None}) in state['_notes']
    elif case=='late':
        res,state=native.turn('hello',dict(conversation=CID,agent=native.agent,agent_version=native.agent_version()),True)
        assert [x['input'] for x in res['content'][1:]]==[alarm,{'action':'sleep'}]
        assert state['turns']==1
    else:
        with pytest.raises(LLMError,match='invalid final response'):native.turn('hello',dict(conversation=CID,agent=native.agent,agent_version=native.agent_version()),True)
    assert len((home/'calls.jsonl').read_text().splitlines())==(1 if case in ('late','keep','keep_empty') else 2)

@pytest.mark.parametrize('case',['plain','missing','null','wrong_user','hook','stale','unknown','conflict','denied','bad_json','another_action'])
def test_reminded_sleep(fake_instance,case):
    root,home=fake_instance
    native=NativeTurns(load(root),home)
    d=home/'.gemini/antigravity-cli/brain'/CID/'.system_generated/logs'
    d.mkdir(parents=True)
    reply=result('sleep');reply['response']='Done.'
    if case=='missing':del reply['response']
    if case=='null':reply['response']=None
    if case=='bad_json':reply['response']='{oops'
    if case=='another_action':reply['response']={'action':'exit'}
    (home/'script.json').write_text(json.dumps([reply]))
    now=datetime.fromtimestamp(time.time()-(120 if case=='stale' else 0),timezone.utc).isoformat()
    def row(source,typ,**kw):return dict(source=source,type=typ,status='DONE',created_at=now,**kw)
    reminder="You did not call any tools. You should continue calling tools until you've completed your task. If you have completed your task call the finish tool."
    if case=='wrong_user':reminder='Please sleep'
    args: dict = dict(action='sleep',interval_minutes=-1,name='',text='sleep')
    if case=='hook':args['schedule']=[dict(action='interval',minutes=2,hook='no')]
    if case=='unknown':args['station']={}
    rows=[row('USER_EXPLICIT','USER_INPUT',content='<USER_REQUEST>\nhello\n</USER_REQUEST>'),
          row('MODEL','PLANNER_RESPONSE',content='Done.'),
          row('USER_EXPLICIT','USER_INPUT',content='<USER_REQUEST>\n'+reminder+'\n</USER_REQUEST>'),
          row('MODEL','PLANNER_RESPONSE',tool_calls=[dict(name='finish',args=args)]),
          row('MODEL','GENERIC',content='Task is complete. Summarize what you did and do not call any more tools.')]
    if case=='conflict':rows[1]['tool_calls']=[dict(name='run_command')]
    if case=='denied':rows[4]['status']='ERROR'
    (d/'transcript_full.jsonl').write_text(''.join(json.dumps(dict(x,step_index=i))+'\n' for i,x in enumerate(rows)))
    if case in ('plain','missing','null'):
        res,state=native.turn('hello',{},True)
        assert [x['input'] for x in res['content'][1:]]==[{'action':'sleep'}]
        assert state['conversation']==CID and state['turns']==1
    else:
        with pytest.raises(LLMError,match='invalid final response'):native.turn('hello',{},True)
    assert len((home/'calls.jsonl').read_text().splitlines())==(1 if case in ('plain','missing','null') else 2)
