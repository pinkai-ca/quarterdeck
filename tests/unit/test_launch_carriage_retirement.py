"""Retirement of launch-carried attempts keeps each original piece of evidence."""

import json
from types import SimpleNamespace

import pytest

from quarterdeck import post, post_retirement as retirement, post_threads

pytestmark = pytest.mark.usefixtures('retirement_clock')


def service(runtime):
    return SimpleNamespace(runtime=runtime, store=post.Store(runtime), attempts=post.Attempts(runtime),
                           ledger=SimpleNamespace(catching_up=lambda: False))


def attempt(s, message, *, second=1, seat='builder', result='launch', detail=None, pid=None, launched=None):
    at = f'2000-01-01T00:00:{second:02d}.100000+00:00'
    path = s.attempts.dir / f'{message.id}-{second}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    candidate = post.Attempt(message.id, seat, at, '%1', second if pid is None else pid,
                             launched or at, result, detail if detail is not None else
                             (post_threads.INDEXED_LAUNCH_DETAIL if result == 'launch' else ''), path)
    path.write_text(json.dumps(retirement.row(candidate), indent=3) + '\n')
    return candidate


@pytest.mark.parametrize(('kind', 'reply'), [('order', 'report'), ('question', 'answer')])
def test_addressee_closes_launch_carriage_and_history_stays(tmp_path, kind, reply):
    s = service(tmp_path)
    message = s.store.new(kind, 'lead', 'builder', 'Two separate lines.\nSynthetic content.')
    earlier = attempt(s, message, result='abandoned')
    latest = attempt(s, message, second=2)
    before = {a.path.name: a.path.read_bytes() for a in (earlier, latest)}
    s.store.new(reply, 'builder', 'lead', 'Synthetic reply.', re=message.id)
    assert retirement.run(s) == dict(attempts=2, journals=0)
    assert s.attempts.latest()[message.id] == 'launch'
    history = s.attempts.for_message(message.id)
    assert [a.result for a in history] == ['abandoned', 'launch']
    for archived in history:
        assert archived.path == post.attempt_path(tmp_path, archived.path.name)
        assert archived.path.read_bytes() == before[archived.path.name]


@pytest.mark.parametrize(('kind', 'reply'), [('order', 'report'), ('question', 'answer')])
def test_closure_requires_both_addressee_and_direct_reply(tmp_path, kind, reply):
    s = service(tmp_path)
    message = s.store.new(kind, 'lead', 'builder', 'Synthetic task.')
    other = s.store.new(kind, 'lead', 'builder', 'Another synthetic task.')
    row = attempt(s, message)
    s.store.new(reply, 'other', 'lead', 'Wrong sender.', re=message.id)
    s.store.new(reply, 'builder', 'lead', 'Wrong thread.', re=other.id)
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert row.path.is_file()
    s.store.new(reply, 'builder', 'lead', 'Right sender and thread.', re=message.id)
    assert retirement.run(s) == dict(attempts=1, journals=0)


def test_ordinary_question_retains_legacy_answer_rule(tmp_path):
    s = service(tmp_path)
    message = s.store.new('question', 'lead', 'builder', 'Synthetic question.')
    old = attempt(s, message)
    ordinary = attempt(s, message, second=2, result='delivered')
    s.store.new('answer', 'other', 'lead', 'Legacy question answer.', re=message.id)
    assert retirement.run(s) == dict(attempts=1, journals=0)
    assert old.path.is_file()
    assert post.attempt_path(s.runtime, ordinary.path.name) == retirement.retired(ordinary.path, s.runtime)


@pytest.mark.parametrize('live', [False, True])
def test_three_launches_keep_open_order_in_inbox_index_and_working_evidence(tmp_path, live):
    s = service(tmp_path)
    message = s.store.new('order', 'lead', 'builder', 'Do this task.', subject='Synthetic task')
    rows = [attempt(s, message, second=i) for i in range(1, 4)]
    if live:
        live_launch(s, rows[-1])
    pending = journal(s, message, rows[-1], phase='delivered')
    before = {row.path.name: row.path.read_bytes() for row in rows}
    journal_bytes = pending.read_bytes()
    assert retirement.run(s) == dict(attempts=2, journals=0)
    assert [row.path.exists() for row in rows] == [False, False, True]
    assert pending.read_bytes() == journal_bytes
    for row in rows:
        assert post.attempt_path(s.runtime, row.path.name).read_bytes() == before[row.path.name]
    assert s.attempts.latest('builder')[message.id] == 'launch'
    assert [a.path.name for a in s.attempts.for_message(message.id)] == [a.path.name for a in rows]
    assert message in s.store.open_for('builder')
    assert message.short in post.inbox_text(s.store, 'builder', open_only=True)
    roots = tuple(s.store.open_for('builder'))
    [index] = post_threads.index_rows(s.store, roots, roots, frozenset(), seat='builder')
    assert index.id == message.id and message.id in index.active


@pytest.mark.parametrize('relation', ['same-launch', 'earlier-launch', 'different-seat', 'bad-identity'])
def test_supersession_requires_a_distinct_later_same_seat_launch(tmp_path, relation):
    s = service(tmp_path)
    message = s.store.new('question', 'lead', 'builder', 'Synthetic question.')
    older = attempt(s, message, second=2)
    kwargs = {'same-launch': dict(launched=older.launched_at, pid=older.pid),
              'earlier-launch': dict(launched='2000-01-01T00:00:00.000000+00:00'),
              'different-seat': dict(seat='another'),
              'bad-identity': dict(pid=0)}[relation]
    newer = attempt(s, message, second=3, **kwargs)
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert all(a.path.is_file() for a in (older, newer))


@pytest.mark.parametrize('bad', ['missing', 'stale', 'partial', 'claim', 'other-seat'])
def test_thread_receipt_must_be_whole_trusted_current_and_from_addressee(tmp_path, bad):
    from quarterdeck import post_reads

    s = service(tmp_path)
    message = s.store.new('report', 'lead', 'builder', 'Synthetic details.')
    old = attempt(s, message, result='not-in-closed-record')
    carry = attempt(s, message, second=2)
    trusted = post_reads.receipts_path(s.runtime, 'builder')
    trusted.parent.mkdir(parents=True)
    if bad == 'stale':
        post_reads._write(trusted, 'builder', {message.id: carry.at})
    elif bad == 'partial':
        post_reads.record_part(s.runtime, 'builder', 'a' * 64, 1, 2, [message.id])
        assert post_reads.take(s.runtime, 'builder', lambda: [message.id]) == 0
    elif bad == 'claim':
        post_reads.record(s.runtime, 'builder', [message.id])
    elif bad == 'other-seat':
        other = post_reads.receipts_path(s.runtime, 'another')
        other.parent.mkdir()
        post_reads._write(other, 'another', {message.id: '2000-01-01T00:00:08+00:00'})
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert old.path.is_file() and carry.path.is_file()
    if bad == 'partial':
        post_reads.record_part(s.runtime, 'builder', 'a' * 64, 2, 2, [message.id])
    else:
        post_reads.record(s.runtime, 'builder', [message.id])
    assert post_reads.take(s.runtime, 'builder', lambda: [message.id]) == 1
    assert retirement.run(s) == dict(attempts=2, journals=0)
    assert [a.result for a in s.attempts.for_message(message.id)] == ['not-in-closed-record', 'launch']


def bind_native(s, row, path, *, seat=None, launched=None):
    from quarterdeck import trusted_files

    folder = trusted_files.folder(s.runtime, seat or row.seat)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / trusted_files.LAUNCHES).open('a') as stream:
        stream.write(json.dumps(dict(at=launched or row.launched_at, harness='codex', record=str(path))) + '\n')


def native_input(path, text, second=9):
    timestamp = f'2000-01-01T00:00:{second:02d}.900000+00:00'
    data = [
        dict(timestamp=timestamp, type='event_msg', payload=dict(type='task_started')),
        dict(timestamp=timestamp, type='response_item',
             payload=dict(type='message', role='user', content=[dict(type='input_text', text=text)])),
    ]
    with path.open('a') as stream:
        for item in data:
            stream.write(json.dumps(item) + '\n')


def test_native_input_requires_the_exact_whole_post_and_its_bound_record(tmp_path, monkeypatch):
    from quarterdeck import retirement_proof, trusted_cache

    s = service(tmp_path)
    message = s.store.new('report', 'lead', 'builder', 'First line.\nSecond line.')
    target = attempt(s, message, result='abandoned')
    unrelated = tmp_path / 'unrelated.jsonl'
    near = tmp_path / 'owned.jsonl'
    native_input(unrelated, post.typed([message]))
    bind_native(s, target, unrelated, seat='other')
    native_input(near, post.typed([message]).replace('Second line.', 'Second line missing a word.'))
    bind_native(s, target, near)
    now = trusted_cache.now()
    monkeypatch.setattr(trusted_cache, 'now', lambda: now + 100_000_000_000)
    read = retirement_proof._positive_inputs
    reads = []

    def observed(reader, path):
        reads.append(path)
        return read(reader, path)

    monkeypatch.setattr(retirement_proof, '_positive_inputs', observed)
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert reads == [near]
    native_input(near, post.typed([message], second=[message.id]))
    assert retirement.run(s) == dict(attempts=1, journals=0)
    assert reads == [near, near]
    assert s.attempts.latest()[message.id] == 'abandoned'


@pytest.mark.parametrize('verdict', ['abandoned', 'not-in-closed-record'])
@pytest.mark.parametrize('delivered', ['exact', 'generic', 'queued', 'foreign'])
def test_absence_needs_independent_positive_receipt(tmp_path, verdict, delivered):
    s = service(tmp_path)
    message = s.store.new('report', 'lead', 'builder', 'Synthetic report.')
    target = attempt(s, message, result=verdict)
    later = attempt(s, message, second=2, result='queued' if delivered == 'queued' else 'delivered',
                    seat='other' if delivered == 'foreign' else 'builder',
                    detail='matching fragment' if delivered == 'generic' else 'exact payload in the record after paste')
    assert retirement.run(s)['attempts'] == {'exact': 2, 'generic': 1, 'queued': 0, 'foreign': 1}[delivered]
    assert target.path.is_file() == (delivered != 'exact')
    assert s.attempts.latest()[message.id] == later.result
    history = s.attempts.for_message(message.id)
    assert [a.result for a in history] == [verdict, later.result]


def test_reported_abandonment_remains_a_journal_proof(tmp_path):
    from quarterdeck.pending_lifecycle import REPORTED

    s = service(tmp_path)
    message = s.store.new('order', 'lead', 'builder', 'Synthetic task.')
    row = attempt(s, message, result='abandoned', detail=REPORTED)
    path = journal(s, message, row, phase='abandoned')
    s.store.new('report', 'builder', 'lead', 'Done.', re=message.id)
    assert retirement.run(s) == dict(attempts=1, journals=1)
    assert post.attempt_path(s.runtime, row.path.name).is_file()
    assert retirement.retired(path, s.runtime).is_file()


def journal(s, message, row, *, phase):
    path = s.runtime / 'post' / 'pending' / row.seat / row.path.name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(seat=row.seat, identity=dict(pane=row.pane, pid=row.pid, harness='fake',
                    launch=row.launched_at), at=row.at, since=row.at, payload=post.typed([message]),
                    phase=phase, record=None, shown=None, attempts=[row.path.name])))
    return path


def live_launch(s, row):
    path = s.runtime / 'trusted' / row.seat / 'launch.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(pane=row.pane, pid=row.pid, at=row.launched_at)))
    return path


@pytest.mark.parametrize('held', ['current-launch', 'unknown-launch', 'unfinished-sibling', 'journal', 'pointer'])
def test_superseded_carriage_obeys_existing_holds(tmp_path, held):
    s = service(tmp_path)
    message = s.store.new('order', 'lead', 'builder', 'Synthetic work.')
    old = attempt(s, message)
    new = attempt(s, message, second=2)
    if held == 'current-launch':
        blocking = live_launch(s, old)
    elif held == 'unknown-launch':
        blocking = live_launch(s, new)
        blocking.write_text(json.dumps({'pane': '%1', 'pid': new.pid, 'at': 'unknown'}))
    elif held == 'unfinished-sibling':
        blocking = attempt(s, message, second=3, result='pending').path
    elif held == 'journal':
        blocking = journal(s, message, old, phase='delivered')
    else:
        blocking = s.runtime / 'service.delivery'
        blocking.write_text(json.dumps(dict(journal='missing-synthetic-journal')))
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert all(path.exists() for path in (old.path, new.path, blocking))
    blocking.unlink()
    assert retirement.run(s) == dict(attempts=1, journals=0)
    assert new.path.is_file()


def test_interrupted_new_batch_revalidates_exact_proof_and_live_launch(tmp_path, monkeypatch):
    s = service(tmp_path)
    message = s.store.new('order', 'lead', 'builder', 'Synthetic work.')
    first, second, current = [attempt(s, message, second=i) for i in range(1, 4)]
    original = {a.path.name: a.path.read_bytes() for a in (first, second, current)}
    move = retirement.move

    def stop(source, destination):
        if source == second.path:
            raise KeyboardInterrupt
        return move(source, destination)

    with monkeypatch.context() as cut:
        cut.setattr(retirement, 'move', stop)
        with pytest.raises(KeyboardInterrupt):
            retirement.run(s)
    [index] = (s.runtime / 'post/retired/index').glob('*.json')
    intent = index.read_text()
    data = json.loads(intent)
    assert set(data['proofs']) == {first.path.name, second.path.name}
    assert data['proofs'][second.path.name] == ['superseded-carriage', current.path.name]
    index.write_text(json.dumps(data | {'proofs': None}))
    assert retirement.run(service(tmp_path))['held'] == 'batch proof unreadable'
    index.write_text(intent)
    launch = live_launch(s, second)
    assert retirement.run(service(tmp_path))['held'] == 'batch delivery unsettled'
    launch.unlink()
    dependency = journal(s, message, second, phase='delivered')
    assert retirement.run(service(tmp_path))['held'] == 'batch delivery unsettled'
    dependency.unlink()
    boundary = s.runtime / 'service.delivery'
    boundary.write_text(json.dumps(dict(journal='missing-synthetic-journal')))
    assert retirement.run(service(tmp_path))['held'] == 'batch delivery unsettled'
    boundary.unlink()
    live_launch(s, current)
    assert retirement.run(service(tmp_path)) == dict(attempts=1, journals=0)
    assert current.path.is_file()
    for row in s.attempts.for_message(message.id):
        assert post.attempt_path(s.runtime, row.path.name).read_bytes() == original[row.path.name]


def test_legacy_batch_replays_ordinary_question_rule(tmp_path, monkeypatch):
    s = service(tmp_path)
    message = s.store.new('question', 'lead', 'builder', 'Synthetic work.')
    row = attempt(s, message, result='delivered')
    s.store.new('answer', 'other', 'lead', 'Legacy closing reply.', re=message.id)
    with monkeypatch.context() as cut:
        def stop(*args, **kwargs):
            raise KeyboardInterrupt
        cut.setattr(retirement, '_resume', stop)
        with pytest.raises(KeyboardInterrupt):
            retirement._batch(s, 'builder', {row.path.name: row}, [], lambda: None, {}, {})
    assert retirement.run(service(tmp_path)) == dict(attempts=1, journals=0)


def gated_service(tmp_path, monkeypatch, retirement_clock):
    from quarterdeck import retirement_gate, trusted_cache

    s = service(tmp_path / 'runtime')
    s.runtime.mkdir()
    declaration = tmp_path / 'ship.toml'
    declaration.write_text('# Synthetic declaration.\n')
    s.ship = SimpleNamespace(file=declaration, seats={'builder': None})
    s.log = lambda *args, **kwargs: None
    now = trusted_cache.now() + 100_000_000_000
    monkeypatch.setattr(trusted_cache, 'now', lambda: now)
    monkeypatch.setattr(retirement_gate, 'time', SimpleNamespace(time_ns=lambda: now,
                                                               monotonic=lambda: retirement_clock.now))
    return s


@pytest.mark.parametrize('evidence', ['thread', 'native'])
def test_new_positive_evidence_wakes_a_certified_pass_without_attempt_or_store_changes(
        tmp_path, monkeypatch, retirement_clock, evidence):
    from quarterdeck import post_reads

    s = gated_service(tmp_path, monkeypatch, retirement_clock)
    message = s.store.new('report', 'lead', 'builder', 'Synthetic report.')
    row = attempt(s, message)
    if evidence == 'native':
        source = tmp_path / 'owned.jsonl'
        native_input(source, post.typed([message]) + 'Extra text.')
        bind_native(s, row, source)
    else:
        source = post_reads.receipts_path(s.runtime, 'builder')
        source.parent.mkdir(parents=True)

    def stamp(path):
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino

    before = stamp(row.path), stamp(s.store.dir)
    retirement.due(s)
    retirement.due(s)  # the first native scan adds the relevant record to the gate's inputs
    assert s.post_retirement_gate.certificate is not None
    assert row.path.is_file()
    if evidence == 'native':
        native_input(source, post.typed([message]))
    else:
        post_reads._write(source, 'builder', {message.id: '2000-01-01T00:00:09.100000+00:00'})
    assert (stamp(row.path), stamp(s.store.dir)) == before
    retirement.due(s)
    assert s.post_retirement_counts['attempts'] == 1
    assert not row.path.exists()


def test_native_selection_defers_further_cold_reads_and_skips_unrelated_records(
        tmp_path, monkeypatch, retirement_clock):
    from quarterdeck import retirement_proof

    s = gated_service(tmp_path, monkeypatch, retirement_clock)
    first = s.store.new('report', 'lead', 'builder', 'First report.')
    second = s.store.new('report', 'lead', 'builder', 'Second report.')
    rows = [attempt(s, first), attempt(s, second, second=2)]
    paths = [tmp_path / 'first.jsonl', tmp_path / 'second.jsonl']
    for row, path, message in zip(rows, paths, (first, second)):
        native_input(path, post.typed([message]) + 'Extra text.')
        bind_native(s, row, path)
    unrelated = tmp_path / 'unrelated.jsonl'
    native_input(unrelated, post.typed([second]))
    bind_native(s, rows[1], unrelated, launched='2000-01-01T00:00:06+00:00')
    expected = [paths[0], paths[1]]
    seen = []
    original = retirement_proof._positive_inputs

    def read(reader, path):
        seen.append(path)
        return original(reader, path)

    monkeypatch.setattr(retirement_proof, '_positive_inputs', read)
    retirement.due(s)
    assert seen == expected[:1]
    assert s.post_retirement_observation['blocked']
    retirement.due(s)
    retirement.due(s)
    assert seen == expected
    assert all(row.path.is_file() for row in rows)


def test_queued_exact_native_input_needs_proved_consumption(tmp_path, monkeypatch):
    from datetime import datetime
    from quarterdeck import retirement_proof
    from quarterdeck.harness.types import Input

    s = service(tmp_path)
    message = s.store.new('report', 'lead', 'builder', 'Synthetic report.')
    row = attempt(s, message)
    source = tmp_path / 'owned.jsonl'
    source.write_text('synthetic queued input')
    bind_native(s, row, source)
    text = post.typed([message])
    at = datetime.fromisoformat('2000-01-01T00:00:09+00:00')
    inputs = [Input(text, at, 'queued')]
    monkeypatch.setattr(retirement_proof, 'get', lambda _: SimpleNamespace(inputs=lambda path: inputs))
    assert retirement.run(s) == dict(attempts=0, journals=0)
    inputs[:] = [Input(text, at, 'consumed', consumed_at=at)]
    source.write_text('synthetic consumed input')
    assert retirement.run(s) == dict(attempts=1, journals=0)


def test_preview_intercepts_first_bounded_batch_without_writing(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from quarterdeck import lifecycle

    s = service(tmp_path)
    message = s.store.new('order', 'lead', 'builder', 'Synthetic order.')
    older, middle, newest = [attempt(s, message, second=i) for i in range(1, 4)]
    before = {path: path.read_bytes() for path in tmp_path.rglob('*.json')}
    batches = []

    def select(_service, name, mine, journals, _progress, _counts, _known, *, attempt_proofs):
        batches.append((name, list(mine), [attempt_proofs[n].kind for n in mine], journals))

    for obj, attr in ((lifecycle, 'claim'), (post, 'admission'), (s.attempts, '_locked')):
        monkeypatch.setattr(obj, attr, lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(retirement, '_batch', select)
    monkeypatch.setattr(retirement, '_prune_watch_evidence', lambda service, counts, *args, **kwargs: counts)
    assert retirement.run(s, limit=1, complete_reads=True) == dict(attempts=0, journals=0)
    assert batches == [('builder', [older.path.name], ['superseded-carriage'], [])]
    assert {path: path.read_bytes() for path in tmp_path.rglob('*.json')} == before
    assert middle.path.is_file() and newest.path.is_file()



def test_live_sibling_still_holds_closure_without_carriage_supersession(tmp_path):
    s = service(tmp_path)
    message = s.store.new('order', 'lead', 'builder', 'Synthetic task.')
    old = attempt(s, message, result='not-in-closed-record')
    current = attempt(s, message, second=2)
    s.store.new('report', 'builder', 'lead', 'Done.', re=message.id)
    launch = live_launch(s, current)
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert old.path.is_file() and current.path.is_file()
    launch.unlink()
    assert retirement.run(s) == dict(attempts=2, journals=0)
