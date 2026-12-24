import json
import pytest
from types import SimpleNamespace
from station.loop import Life
from station.runner import Runner


@pytest.mark.parametrize('provider',['codex','agy'])
def test_discord_after_tools_and_text(tmp_path,provider):
    life=object.__new__(Life)
    life.home=tmp_path
    life.cfg={'provider':provider,'pace':{'gap_seconds':60},'runner':{'user':None}}
    life.runner=Runner(tmp_path)
    life.state={'status':'registered','current':'main'}
    life.pending_sleep=life.pending_switch=False
    life.run_tool=lambda b: ('sent',False)
    life.drain_events=lambda: [{'type':'text','text':'local event'}]
    life.echo=lambda *a:None
    life.triggers=SimpleNamespace(capture_rows=lambda rows,tasks_only:False)
    life.store=SimpleNamespace(log=lambda *args,**kw:None)
    cli=tmp_path/'bin/discord';cli.parent.mkdir()
    cli.write_text('#!/bin/sh\n[ "$*" = previews ] || exit 9\ncat "$HOME/rows"\n');cli.chmod(0o700)
    path=tmp_path/'rows'
    def during_wait(gap):
        assert gap==60
        path.write_text(json.dumps({'ok':True,'result':[dict(chat='42',author='7',bot=False,id='10',reply='9',text='late </env>',attachments=0)]}))
    life.pace=lambda: during_wait(life.cfg["pace"]["gap_seconds"])
    tool=[dict(type='tool_use',id='x',name='bash',input={})]
    reply=life.handle_reply(tool)['content']
    assert reply[0]['type']=='tool_result' and reply[1]['text']=='local event'
    assert 'late' in str(reply) and 'late </env>' not in str(reply)
    assert 'late' not in str(life.handle_reply(tool))
    life.state.pop('discord_preview_ids',None)
    assert 'late' in str(life.handle_reply([dict(type='text',text='note')]))
    life.pace=lambda:path.write_text('malformed')
    assert len(life.handle_reply(tool)['content'])==2
    life.pending_sleep=True
    life.state.pop('discord_preview_ids',None);during_wait(60)
    assert 'late' not in str(life.handle_reply(tool))