"""Offline AGY print-process and PreInvocation contract; no live model or Telegram."""
import json
import os
import subprocess
import sys



def test_invocation_pace(tmp_path):
    from station.agy_pace import communicate
    home = tmp_path
    (home / 'bin').mkdir()
    inbox = home / '.station/inbox'
    inbox.mkdir(parents=True)
    cli = home / 'bin/telegram'
    cli.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> commands
if test "$1" = new; then
    printf '%s' '{"ok":true,"result":{"messages":[{"chat_id":1,"message_id":7,"text":"late fish"}]}}'
fi
""")
    cli.chmod(0o700)
    script = r"""
import json, sys, subprocess, time, pathlib, os
assert sys.stdin.readline().strip() == 'start'
def hook(n):
    return json.loads(subprocess.check_output([sys.executable, '-IB', '-m', 'station.agy_pace'],
                       input=json.dumps(dict(invocationNum=n)), text=True))
assert not hook(0).get('injectSteps')
assert not pathlib.Path('commands').exists()
t = time.monotonic()
r = hook(1)
assert time.monotonic() - t >= 0.8
assert 'late fish' in r['injectSteps'][0]['userMessage']
assert 'late mail' in str(r)
assert not hook(2).get('injectSteps')
assert time.monotonic() - t >= 1.6
print('done')
"""
    (inbox / 'event.json').write_text(json.dumps(dict(text='late mail', type='mail', source='test', ts=1)))
    env = dict(os.environ, HOME=str(home))
    out, stats = communicate([sys.executable, '-IB', '-c', script], home, env, 'start\n', 1.5, .8, True, trace := {})
    assert trace['hook'] and [i['n'] for i in trace['invocations']] == [0, 1, 2]
    assert trace['invocations'][1]['waited'] >= .8 and trace['invocations'][1]['previews'] == 2
    assert 'late' not in json.dumps(trace)
    assert out.strip() == 'done' and stats['waits'] == 2 and stats['previews'] == 2
    assert (inbox / 'event.json').exists()
    assert (home / 'commands').read_text().splitlines() == ['collect --once', 'new --json'] * 2


def test_no_station_marker(tmp_path):
    e = {'HOME': str(tmp_path)}
    out = subprocess.check_output([sys.executable, '-IB', '-m', 'station.agy_pace'], env=e,
                                  input='{"invocationNum":2}', text=True, timeout=3)
    assert json.loads(out) == {}

def test_discord_followup(tmp_path):
    home=tmp_path
    d=home/'.station-pace-test';d.mkdir()
    (d/'config').write_text('[0.1, false]')
    cli=home/'bin/discord';cli.parent.mkdir()
    cli.write_text('#!/bin/sh\n[ "$*" = previews ] || exit 1\ncat "$HOME/incoming"\n');cli.chmod(0o700)
    env=dict(HOME=str(home),STATION_PACE_DIR=str(d))
    def invoke(n):
        return json.loads(subprocess.check_output([sys.executable,'-IB','-m','station.agy_pace'],
                         env=env,input=json.dumps(dict(invocationNum=n)),text=True,timeout=5))
    assert invoke(0)=={}
    msgs=[dict(chat='42',id=str(i),author='2',bot=False,text='message '+str(i),attachments=0) for i in range(12)]
    msgs[-1].update(text='',attachments=1,reply='7')
    (home/'incoming').write_text(json.dumps(dict(ok=True,result=msgs)))
    result=invoke(1)['injectSteps'][0]['userMessage']
    lines=[json.loads(line) for line in result.splitlines()[1:]]
    assert lines[-1]['id']=='11' and lines[-1]['channel']=='discord' and lines[-1]['reply']=='7'
    assert lines[-1]['attachments']==1 and 'message 10' in result
    assert invoke(1)=={}
    assert 'message 10' not in str(invoke(2))
    (home/'incoming').write_text('broken')
    inbox=home/'.station/inbox';inbox.mkdir(parents=True)
    (inbox/'x.json').write_text(json.dumps(dict(source='test',type='message',text='still works')))
    assert 'still works' in str(invoke(3)) and (d/'error-discord').exists()


def test_agent_lists_its_hook_file():
    """An agent with inheritCustomizations: false must name the hook file itself (relative to the agent file)."""
    from station.agy import agent_file
    header = agent_file("x").split("---")[1]
    assert "inheritCustomizations: false\n" in header and "hooks:\n  - ../hooks.json\n" in header

def test_in_turn_discord_recall(tmp_path):
    from station.agy_pace import preview
    d = tmp_path / 'seen'
    d.mkdir()
    cli = tmp_path / 'bin/discord'
    cli.parent.mkdir()
    row = dict(chat='42', id='123', author='2', bot=False, text='lighthouse')
    cli.write_text("#!/bin/sh\necho '" + json.dumps(dict(ok=True, result=[row])) + "'\n")
    cli.chmod(0o700)
    wrapper = cli.with_name('station')
    wrapper.write_text("#!/bin/sh\n[ \"$*\" = 'memory discord' ] || exit 1\ngrep -q lighthouse || exit 1\necho '\"blue lantern\"'\n")
    wrapper.chmod(0o700)
    result = preview(tmp_path, d, False)
    assert 'blue lantern' in str(result) and 'lighthouse' in str(result)
    assert not preview(tmp_path, d, False)
