"""Offline checks at the existing board and memory interfaces."""
from station.board_recall import BoardRecall
from test_memory import root, memory, thread, FakeEmbeddings
from station.store import Store
from test_loop import make, use
import pytest


def test_awake_checking_credits_before_followup_and_cooling_down(root, monkeypatch):
    fake = FakeEmbeddings(monkeypatch)
    life = make(root, [[use('board', f'b{i}', action='write', name='topic', text=str(i) + 'orchard ' * 180)]
                       for i in range(3)])
    life.state.update(status='registered', name='Lin')
    life.cfg['secrets']['dir'] = str(root / 'keys')
    life.cfg['memory']['board_recall']['enabled'] = False
    life.init_layout()
    life.seed_home()
    gates = []
    gate = life.credit_gate
    def observe(history):
        gates.append((len(life.llm.requests), len(fake.calls)))
        gate(history)
    life.credit_gate = observe
    assert life.run(max_calls=3) == 'max_calls'
    assert (1, 1) in gates and len(fake.calls) == 1
    assert len(life.store.ledger.rows(service='openai')) == 1


def test_activity_off_resumes_visible_queries_only(root, monkeypatch):
    fake = FakeEmbeddings(monkeypatch)
    mem = memory(root)
    mem.add_note('Juniper')
    mem.cfg['memory']['activity_recall'] = False
    t = [0]
    b = BoardRecall(now=lambda: t[0])
    for t[0] in (0, 601):
        event = b.prepare('main', {'goal': 'Juniper'}, [activity('PRIVATE')], mem.cfg,
                          lambda: mem, available=True)
        assert event and event['searched']
    assert [call['input'] for call in fake.calls[-2:]] == [['Juniper'], ['Juniper']]


def test_no_visible_text_or_safe_terms_still_uses_existing_vectors(root, monkeypatch):
    fake = FakeEmbeddings(monkeypatch)
    mem = memory(root)
    thread(root, 'main', [{'role': 'assistant', 'content': w * 220} for w in
                          ('seabird ', 'iceberg ', 'sailboat ', 'woodwork ', 'lighthouse ', 'cottage ', 'orchard ', 'tundra ', 'violin ')])
    mem.sync()
    b = BoardRecall()
    h = [{'role': 'assistant', 'content': [use('bash', 'b1', command='echo private')]}]
    event = b.prepare('main', {}, h, mem.cfg, lambda: mem, available=True)
    assert event and len(event['ids']) == 3 and len(fake.calls) == 1


def test_awake_limits_contention_and_replacement(root, monkeypatch):
    fake = FakeEmbeddings(monkeypatch)
    mem = memory(root)
    store = Store(root / 'state')
    thread(root, 'main', [{'role': 'assistant', 'content': 'dolphin ' * 160 + str(i)} for i in range(6)])
    with mem.locked():
        assert mem.sync_awake('main')['busy']
    assert mem.sync_awake('main')['embedded'] == 4
    assert mem.sync_awake('main')['embedded'] == 2
    store.rewrite_history('main', [{'role': 'assistant', 'content': 'tundra ' * 190}])
    assert mem.sync_awake('main')['deferred'] and len(fake.calls) == 2
    assert mem.sync()['removed'] == 6
    assert len(fake.calls) == 3


@pytest.mark.parametrize('key, value', [('sync_awake', False), ('enabled', False),
                                        ('sources', ['note']), ('sync_on_sleep', False)])
def test_awake_respects_opt_out(root, monkeypatch, key, value):
    fake = FakeEmbeddings(monkeypatch)
    mem = memory(root)
    mem.mcfg[key] = value
    thread(root, 'main', [{'role': 'assistant', 'content': 'rainfall ' * 170}])
    assert mem.sync_awake('main')['disabled'] and not fake.calls


def test_awake_failure_retries_only_missing_vectors(root, monkeypatch):
    fake = FakeEmbeddings(monkeypatch, fail=True)
    mem = memory(root)
    thread(root, 'main', [{'role': 'assistant', 'content': 'stars ' * 220}])
    assert mem.sync_awake('main')['failed']
    fake.fail = False
    assert mem.sync_awake('main')['embedded'] == 1
    assert mem.sync()['embedded'] == 0 and len(fake.calls) == 1


def test_loop_indexes_committed_active_chat_before_next_model(root, monkeypatch):
    fake = FakeEmbeddings(monkeypatch)
    life = make(root, [[use('board', 'b1', action='write', name='topic', text='juniper ' * 180)],
                       [use('schedule', 's1', action='list')]])
    life.state.update(status='registered', name='Lin')
    life.cfg['secrets']['dir'] = str(root / 'keys')
    life.cfg['memory']['board_recall']['enabled'] = False
    life.init_layout()
    life.seed_home()
    assert life.run(max_calls=2) == 'max_calls'
    assert len(fake.calls) == 1 and 'juniper' in fake.calls[0]['input'][0]
    assert len(life.llm.requests) == 2


def test_incremental_awake_and_sleep_share_chunk_identity(root, monkeypatch):
    fake = FakeEmbeddings(monkeypatch)
    mem = memory(root)
    store = Store(root / 'state')
    pending = {'role': 'assistant', 'content': 'small start'}
    store.append_history('main', pending)
    store.append_history('t1', {'role': 'assistant', 'content': 'other ' * 230})
    assert mem.sync_awake('main')['embedded'] == 0
    store.compact_history('main', [{'role': 'assistant', 'content': 'carried ' * 250}])
    store.append_history('main', {'role': 'assistant', 'content': 'saffron ' * 180})
    assert mem.sync_awake('main')['embedded'] == 1
    assert len(fake.calls) == 1
    text, = fake.calls[0]['input']
    assert 'small start' in text and 'saffron' in text and 'carried' not in text
    assert mem.sync_awake('main')['embedded'] == 0
    assert mem.sync()['embedded'] == 1
    assert 'other' in fake.calls[1]['input'][0]
    store.append_history('main', {'role': 'assistant', 'content': 'juniper ' * 200})
    assert memory(root).sync_awake('main')['embedded'] == 1
    assert mem.sync()['embedded'] == 0 and len(fake.calls) == 3


def activity(topic):
    return {'role': 'assistant', 'content': [
        {'type': 'openai_reasoning', 'encrypted_content': 'opaque'},
        {'type': 'tool_use', 'name': 'web', 'input': {'query': topic}},
    ]}


def test_stuck_visible_topic_tracks_new_activity_locally(root, monkeypatch):
    fake = FakeEmbeddings(monkeypatch)
    mem = memory(root)
    thread(root, 'main', [{'role': 'assistant', 'content': word * 220} for word in
                          ['seabird ', 'iceberg ', 'sailboat ', 'woodwork ', 'lighthouse ',
                           'cottage ', 'maritime ', 'maritime chart ', 'maritime compass ']])
    mem.sync()
    weather = mem.add_note('thunderstorm radar')
    stars = mem.add_note('constellation map')
    t = [0]
    board = BoardRecall(now=lambda: t[0])
    h = [{'role': 'user', 'content': 'maritime expedition'}]
    def refresh():
        return board.prepare('main', {}, h, mem.cfg, lambda: mem, available=True)
    assert refresh()['searched']
    count = len(fake.calls)
    for word, cid in [('thunderstorm', weather), ('constellation', stars)]:
        h.append(activity(word))
        t[0] += 601
        result = refresh()
        assert len(fake.calls) == count
        assert len(set(result['ids'])) == 3 and result['ids'][-1] == cid
        assert word in (board.panel('main', mem.cfg) or '')
    mem.forget(stars)
    assert refresh() is None and 'constellation' not in (board.panel('main', mem.cfg) or '')