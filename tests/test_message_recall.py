"""Offline message and memory-tool recall through Station's public boundaries."""
import json

import pytest

from test_loop import make
from test_memory import FakeEmbeddings, thread, say


@pytest.fixture
def life(tmp_path, monkeypatch):
    session = make(tmp_path, [])
    session.state.update(status='registered', name='Lin')
    session.init_layout()
    session.seed_home()
    session.store.save_state(session.state)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-fake')
    return session


@pytest.mark.parametrize('query', ['你还记得银杏计划吗', '你见过银杏吗'])
def test_sentence_finds_chinese_phrase_without_embeddings(life, monkeypatch, query):
    FakeEmbeddings(monkeypatch, fail=True)
    life.memory_tool(dict(action='add', text='档案：银杏计划的进展'))
    out, error = life.memory_tool(dict(action='search', query=query))
    assert not error and '档案' in out

def panel(life):
    life.prepare_board_recall([], validate_only=True)
    return life.board_recall.panel(life.state['current'], life.cfg) or ''


def test_memory_actions_refresh_only_this_thread_without_requery(life, monkeypatch):
    api = FakeEmbeddings(monkeypatch)
    def run(action, **kwargs):
        out, failed = life.memory_tool(dict(action=action, **kwargs))
        assert not failed, out
        return out
    body = 'moonstone ' + 'long body ' * 60
    cid = int(run('add', text=body).split()[-1])
    assert 'moonstone' in panel(life)
    life.state['threads']['t2'] = dict(life.state['threads']['main'])
    life.state['current'] = 't2'
    assert not panel(life)
    assert 'moonstone' in run('search', query='moonstone')
    assert f'[{cid}]' in panel(life) and 'long body' not in panel(life)
    assert 'long body' in run('show', id=cid)
    assert 'moonstone' in panel(life) and body.strip() not in panel(life)
    run('correct', id=cid, text='actually opal')
    assert 'actually opal' in panel(life)
    run('uncorrect', id=cid)
    assert 'actually opal' not in panel(life)
    assert life.memory_tool(dict(action='show', id=999))[1] and 'moonstone' in panel(life)
    run('forget', id=cid)
    assert not panel(life)
    assert len(api.calls) == 2

@pytest.mark.parametrize('kind', ['message', 'agent-mail'])
def test_inbox_supplies_topic_once_even_during_cooldown(life, monkeypatch, kind):
    api = FakeEmbeddings(monkeypatch)
    life.state['threads']['main'].update(title='mineral', goal='catalogue')
    life.memory_tool(dict(action='add', text='mineral catalogue amber'))
    life.memory_tool(dict(action='add', text='ocean sunset'))
    life.inbox.put(kind, 'visitor', 'amber')
    life.inbox.put('error', 'station', 'private diagnostic')
    history = [say('assistant', 'stale ' * 500), dict(role='user', content=life.drain_events())]
    assert life.prepare_board_recall(history)
    assert api.calls[-1]['input'] == ['mineral catalogue amber']
    assert 'amber' in panel(life) and 'sunset' not in panel(life)
    assert not life.prepare_board_recall(history)

def active(life, monkeypatch, capsys, rows):
    import io
    from station.cli import main
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(rows)))
    assert main(['--root', str(life.root), 'memory', 'discord']) == 0
    return json.loads(capsys.readouterr().out)


def test_discord_active_excludes_current_conversation_and_deduplicates(life, monkeypatch, capsys):
    from station.memory import Memory
    api = FakeEmbeddings(monkeypatch)
    life.state['threads']['main'].update(title='mineral', goal='catalogue')
    life.store.save_state(life.state)
    thread(life.root, 'main', [say('assistant', 'mineral catalogue amber ' * 400)])
    Memory(life.root, life.cfg, life.store.ledger).sync()
    life.memory_tool(dict(action='add', text='mineral catalogue amber necklace'))
    rows = [dict(id='42', text='amber')]
    result = active(life, monkeypatch, capsys, rows)
    assert 'necklace' in result and 'conversation' not in result
    assert api.calls[-1]['input'] == ['mineral catalogue amber']
    count = len(api.calls)
    assert not active(life, monkeypatch, capsys, rows)
    assert len(api.calls) == count

@pytest.mark.parametrize('delivery', ['followup', 'trigger'])
@pytest.mark.parametrize('active_first', [False, True])
def test_discord_dm_single_recall_across_active_and_passive(life, monkeypatch, capsys, delivery, active_first):
    from test_triggers import row, rows, on
    api = FakeEmbeddings(monkeypatch)
    life.memory_tool(dict(action='add', text='sapphire'))
    life.memory_tool(dict(action='add', text='unrelated'))
    message = row(chat='dm', text='sapphire')
    def read():
        return active(life, monkeypatch, capsys, [message])
    if active_first:
        assert 'sapphire' in read()
    if delivery == 'followup':
        cli = life.home / 'bin/discord'
        cli.write_text('#!/bin/sh\ncat "$HOME/rows"\n')
        cli.chmod(0o700)
        rows(life, message)
        assert 'sapphire' in str(life.followup_events())
    else:
        (life.home / 'bin/discord').touch()
        on(life, quiet=30)
        life.triggers.capture_rows([message])
        assert 'sapphire' in str(life.triggers.flush())
    assert life.prepare_board_recall([]) is not active_first
    if not active_first:
        assert 'sapphire' in panel(life)
        assert not read()
    assert len(api.calls) == 3

def test_new_batches_share_recent_ids_and_limit_word_only_results(life, monkeypatch, capsys):
    FakeEmbeddings(monkeypatch, fail=True)
    for item in ('walnut', 'apple', 'pine'):
        life.memory_tool(dict(action='add', text='garden ' + item))
    def read(mid):
        return active(life, monkeypatch, capsys, [dict(id=mid, text='garden')]) or ''
    first = read('100')
    assert first.count('- [') == 2 and 'word matches only' in first
    second = read('101')
    assert second.count('- [') == 1
    assert not any(word in first and word in second for word in ('walnut', 'apple', 'pine'))
    assert not read('102')

def test_duplicate_preview_still_validates_the_existing_panel(life, monkeypatch, capsys):
    from station.memory import Memory
    from test_triggers import row, rows
    FakeEmbeddings(monkeypatch)
    life.memory_tool(dict(action='add', text='coral'))
    saved, _ = life.memory_tool(dict(action='add', text='forgetme'))
    message = row(text='coral')
    assert 'coral' in active(life, monkeypatch, capsys, [message])
    Memory(life.root, life.cfg, life.store.ledger).forget(int(saved.split()[-1]))
    cli = life.home / 'bin/discord'
    cli.write_text('#!/bin/sh\ncat "$HOME/rows"\n')
    cli.chmod(0o700)
    rows(life, message)
    life.followup_events()
    assert not life.prepare_board_recall([])
    assert not life.board_recall.panel('main', life.cfg)
