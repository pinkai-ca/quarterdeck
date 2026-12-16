"""Finished evidence remains usable after its unchanged files leave the hot folders."""

from collections import Counter
from types import SimpleNamespace
import json
import time

import pytest

from quarterdeck import inbox_watch, pending, post, post_dir, post_retirement as retirement

pytestmark = pytest.mark.usefixtures('retirement_clock')


def service(runtime):
    return SimpleNamespace(runtime=runtime, store=post.Store(runtime), attempts=post.Attempts(runtime),
                           ledger=SimpleNamespace(catching_up=lambda: False))


def delivery(s, *, closed=True, result='delivered', phase='delivered', name='builder'):
    message = s.store.new('order', 'lead', name, 'Synthetic task')
    attempt = s.attempts.open(message, name, '%1', 100, '2000-01-01T00:00:00+00:00')
    if result is not None:
        attempt = s.attempts.close(attempt, result)
    data = dict(seat=name, identity=dict(pane='%1', pid=100, harness='fake', launch=attempt.launched_at),
                at=attempt.at, since=attempt.at, payload=post.typed([message]), phase=phase,
                record=None, shown=None, attempts=[attempt.path.name])
    path = s.runtime / 'post/pending' / name / attempt.path.name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=3) + '\n')
    if closed:
        s.store.new('report', name, 'lead', 'Done', re=message.id)
    return message, attempt, path


def watch_batch(s, count, *, generation='a' * 32, printed=True):
    messages = [s.store.new('order', 'lead', 'builder', 'Synthetic watch task') for _ in range(count)]
    attempts = [s.attempts.open(message, message.to, None, None, None,
                                watch_generation=generation) for message in messages]
    if printed:
        proof = dict(generation=generation, batch=inbox_watch.batch_digest(a.path.name for a in attempts),
                     size=10, sha256='a' * 64)
        attempts = [s.attempts.close(attempt, 'watch', watch_print=proof) for attempt in attempts]
    folder = inbox_watch._evidence_folder(s.runtime, generation)
    return messages, attempts, [folder / a.path.name for a in attempts]


def report_watch(s, message):
    s.store.new('report', message.to, message.sender, 'Done', re=message.id)


def test_watch_companions_leave_with_their_finished_attempts(tmp_path, monkeypatch):
    s = service(tmp_path / 'runtime')
    messages, attempts, companions = watch_batch(s, 4)
    for message in messages:
        report_watch(s, message)
    originals = {a.path.name: a.path.read_bytes() for a in attempts}
    reads, listings = Counter(), Counter()
    read, list_children = post_dir.read_text, post_dir.list_children

    def observed_read(path, *args, **kwargs):
        if path.parent.name == 'attempts':
            reads[path.name] += 1
        return read(path, *args, **kwargs)

    def observed_listing(folder, *args, **kwargs):
        listings[folder] += 1
        return list_children(folder, *args, **kwargs)

    monkeypatch.setattr(post_dir, 'read_text', observed_read)
    monkeypatch.setattr(post_dir, 'list_children', observed_listing)
    assert retirement.run(s) == dict(attempts=4, journals=0, watch_evidence=4)
    assert not companions[0].parent.exists()
    assert listings[companions[0].parent] == listings[companions[0].parent.parent] == 1
    assert reads == dict.fromkeys(originals, 2)
    assert {a.path.name: a.path.read_bytes() for a in s.attempts.all()} == originals


def test_watch_pruning_keeps_a_printed_batch_until_its_other_post_retires(tmp_path, monkeypatch):
    s = service(tmp_path / 'runtime')
    (first, second), attempts, companions = watch_batch(s, 2)
    report_watch(s, first)
    originals = [p.read_bytes() for p in companions]
    read = inbox_watch._read_evidence

    def end_slice(path):
        if path == max(companions):
            raise retirement.SliceEnded()
        return read(path)

    with monkeypatch.context() as patch:
        patch.setattr(inbox_watch, '_read_evidence', end_slice)
        assert retirement.run(s) == dict(attempts=1, journals=0)
        assert s._post_retirement_progress.watch_pending
    assert [p.read_bytes() for p in companions] == originals
    assert not attempts[0].path.exists() and attempts[1].path.is_file()
    assert retirement.run(s) == dict(attempts=0, journals=0)
    indexed = {a.path.name: a for a in s.attempts.all()}
    joined, _ = inbox_watch.accepted_batch(s.runtime, companions[0].parent.name, indexed)
    assert {a.message for a in joined} == {first.id, second.id}

    report_watch(s, second)
    assert retirement.run(s, limit=1) == dict(attempts=1, journals=0, watch_evidence=1)
    assert sum(p.exists() for p in companions) == 1
    assert retirement.run(s, limit=1) == dict(attempts=0, journals=0, watch_evidence=1)
    assert not companions[0].parent.exists()


@pytest.mark.parametrize('field', ['at', 'attempt', 'seat', 'message', 'generation', 'print'])
def test_watch_pruning_keeps_mismatched_and_active_companions_in_a_shared_folder(tmp_path, field):
    s = service(tmp_path / 'runtime')
    (matched, mismatched), attempts, (remove, altered) = watch_batch(s, 2, printed=False)
    _, _, (active,) = watch_batch(s, 1, printed=False)
    for message, attempt in zip((matched, mismatched), attempts, strict=True):
        s.attempts.close(attempt, 'watch')
        report_watch(s, message)
    altered.write_text(json.dumps(json.loads(altered.read_text()) | {field: 'other'}))
    unrelated = remove.with_name('unrelated.json')
    unrelated.write_text(remove.read_text())
    retained = {p: p.read_bytes() for p in (altered, active, unrelated)}

    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=1)
    assert not remove.exists()
    assert {p: p.read_bytes() for p in remove.parent.iterdir()} == retained


def test_service_retirement_catches_up_companions_left_by_an_earlier_release(tmp_path, monkeypatch):
    from quarterdeck.service import Service

    s = service(tmp_path / 'runtime')
    messages, attempts, (matching, missing, changed) = watch_batch(s, 3, printed=False)
    for message, attempt in zip(messages, attempts, strict=True):
        s.attempts.close(attempt, 'watch')
        report_watch(s, message)
    with monkeypatch.context() as patch:
        patch.setattr(retirement, '_prune_watch_evidence', lambda _s, counts, *_a, **_kw: counts)
        assert retirement.run(s) == dict(attempts=3, journals=0)
    retirement.retired(attempts[1].path, s.runtime).unlink()
    archived = retirement.retired(attempts[2].path, s.runtime)
    archived.write_text(json.dumps(json.loads(archived.read_text()) | {'detail': 'different archive row'}))

    fresh = service(s.runtime)
    declaration = tmp_path / 'ship.toml'
    declaration.write_text('# Synthetic declaration\n')
    fresh.ship = SimpleNamespace(file=declaration, seats={'builder': None})
    events = []
    fresh.log = lambda event, **fields: events.append((event, fields))
    fresh.ledger.catching_up = lambda: True
    Service.retire_post(fresh)
    assert all(p.is_file() for p in (matching, missing, changed))
    fresh.ledger.catching_up = lambda: False
    Service.retire_post(fresh)
    assert not matching.exists()
    assert missing.is_file() and changed.is_file()
    assert events[-1][0] == 'post-retired' and events[-1][1]['watch_evidence'] == 1


def test_watch_catchup_rotates_its_bounded_generation_scan(tmp_path, monkeypatch):
    s = service(tmp_path / 'runtime')
    _, _, (active,) = watch_batch(s, 1, generation='a' * 32)
    (message,), (attempt,), (companion,) = watch_batch(s, 1, generation='b' * 32)
    report_watch(s, message)
    retirement._batch(s, message.to, {attempt.path.name: attempt}, [], lambda: None,
                      dict(attempts=0, journals=0), {})
    monkeypatch.setattr(retirement, 'BATCH', 1)
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert s._post_retirement_progress.watch_pending
    assert companion.is_file() and active.is_file()
    assert retirement.run(s) == dict(attempts=0, journals=0, watch_evidence=1)
    assert not companion.parent.exists() and active.is_file()


@pytest.mark.parametrize('interrupt', ['attempt moved', 'companion unlinked'])
def test_watch_pruning_replays_an_interrupted_retirement(tmp_path, monkeypatch, interrupt):
    s = service(tmp_path / 'runtime')
    (message,), (attempt,), (companion,) = watch_batch(s, 1)
    report_watch(s, message)
    original = attempt.path.read_bytes()
    move, remove = retirement.move, post_dir.remove

    def interrupted_move(source, target):
        move(source, target)
        raise KeyboardInterrupt

    def interrupted_unlink(path):
        remove(path)
        if path == companion:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        if interrupt == 'attempt moved':
            patch.setattr(retirement, 'move', interrupted_move)
        else:
            patch.setattr(post_dir, 'remove', interrupted_unlink)
        with pytest.raises(KeyboardInterrupt):
            retirement.run(s)
    assert not attempt.path.exists()
    assert companion.parent.is_dir()
    assert companion.exists() == (interrupt == 'attempt moved')

    fresh = service(s.runtime)
    result = retirement.run(fresh)
    assert result.get('watch_evidence', 0) == (interrupt == 'attempt moved')
    assert not companion.parent.exists()
    assert retirement.retired(attempt.path, s.runtime).read_bytes() == original
    assert retirement.run(fresh) == dict(attempts=0, journals=0)


def test_closing_receipt_survives_retirement_without_transport_credit(tmp_path):
    s = service(tmp_path / 'runtime')
    question = s.store.new('question', 'lead', 'builder', 'Ready?')
    s.store.new('answer', 'other', 'lead', 'Earlier answer', re=question)
    own = s.store.new('answer', 'builder', 'lead', 'Ready', re=question)
    with post.admission(s.runtime, question.to):
        assert s.attempts.settle_replies(s.store, question.to, [question])
    receipt, = s.attempts.all()
    before = receipt.path.read_bytes()
    assert s.attempts.close(receipt, 'delivered') == receipt
    assert not s.attempts.abandon(question.to, 'ending')
    assert retirement.run(s) == dict(attempts=1, journals=0)
    assert not receipt.path.exists()
    restarted = post.Attempts(s.runtime)
    with post.admission(s.runtime, question.to):
        assert restarted.settle_replies(s.store, question.to, [question])
    archived, = restarted.all()
    assert archived.path.read_bytes() == before
    assert (archived.result, archived.detail, archived.accepted) == ('replied', own.id, False)


def test_finished_settled_files_move_unchanged_and_history_still_delivers_once(tmp_path):
    s = service(tmp_path)
    message, attempt, journal = delivery(s)
    originals = {p: p.read_bytes() for p in (attempt.path, journal)}
    expected = [(a.message, a.result, a.at, a.detail) for a in s.attempts.all()]
    assert retirement.run(s) == dict(attempts=1, journals=1)
    for old, raw in originals.items():
        assert not old.exists()
        assert retirement.resolve(old, tmp_path).read_bytes() == raw
    restarted = post.Attempts(tmp_path)
    assert [(a.message, a.result, a.at, a.detail) for a in restarted.all()] == expected
    assert message.id in restarted.accepted_ids()
    assert message not in restarted.undelivered(s.store, 'builder')
    assert post.attempt_path(tmp_path, attempt.path.name).read_bytes() == originals[attempt.path]
    assert pending.journal_path(tmp_path, 'builder', journal.name).read_bytes() == originals[journal]
    assert pending._journals(tmp_path, 'builder') == ([], [])
    assert restarted.close(attempt, 'withheld').result == 'delivered'
    assert post.attempt_path(tmp_path, attempt.path.name).read_bytes() == originals[attempt.path]
    newer = restarted.open(message, 'builder', '%1', 100, attempt.launched_at)
    assert newer.path.name != attempt.path.name
    assert newer.path.name.endswith('-2.json')
    assert retirement.run(s) == dict(attempts=0, journals=0)


@pytest.mark.parametrize('closed,result,phase', [
    (False, 'delivered', 'delivered'), (True, None, 'prepared'),
    (True, 'queued', 'queued'), (True, 'blind', 'submitted'),
    (True, 'launch', 'carried'), (True, 'delivered', 'submitted'),
])
def test_open_or_unsettled_evidence_stays(tmp_path, closed, result, phase):
    s = service(tmp_path)
    _, attempt, journal = delivery(s, closed=closed, result=result, phase=phase)
    before = {p: p.read_bytes() for p in (attempt.path, journal)}
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert all(p.read_bytes() == raw for p, raw in before.items())


def test_catchup_holds_both_files_until_its_commit(tmp_path):
    s = service(tmp_path)
    _, attempt, journal = delivery(s)
    s.ledger.catching_up = lambda: True
    assert retirement.run(s)['held'] == 'ledger catch-up'
    assert attempt.path.exists() and journal.exists()
    s.ledger.catching_up = lambda: False
    assert retirement.run(s) == dict(attempts=1, journals=1)


def test_inflight_pointer_keeps_even_a_finished_journal_in_place(tmp_path):
    s = service(tmp_path)
    _, attempt, journal = delivery(s)
    pointer = tmp_path / 'service.delivery'
    pointer.write_text(json.dumps(dict(journal=str(journal.relative_to(tmp_path)))))
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert attempt.path.exists() and journal.exists()
    pointer.unlink()
    assert retirement.run(s) == dict(attempts=1, journals=1)


@pytest.mark.parametrize('stop', [0, 1, 2])
def test_interrupted_batch_has_whole_files_and_restarts_without_losing_history(tmp_path, monkeypatch, stop):
    s = service(tmp_path)
    message, attempt, journal = delivery(s)
    originals = {p: p.read_bytes() for p in (attempt.path, journal)}
    real_move = retirement.move
    calls = 0
    def interrupted(source, destination):
        nonlocal calls
        if calls == stop:
            raise KeyboardInterrupt('synthetic interrupted retirement')
        calls += 1
        result = real_move(source, destination)
        if calls == stop == 2:
            raise KeyboardInterrupt('synthetic interrupted retirement')
        return result
    with monkeypatch.context() as patch:
        patch.setattr(retirement, 'move', interrupted)
        with pytest.raises(KeyboardInterrupt):
            retirement.run(s)
    for old, raw in originals.items():
        target = retirement.retired(old, tmp_path)
        assert old.exists() != target.exists()
        assert (old if old.exists() else target).read_bytes() == raw
    fresh = service(tmp_path)
    assert fresh.attempts.latest()[message.id] == 'delivered'
    retirement.run(fresh)
    for old, raw in originals.items():
        assert retirement.retired(old, tmp_path).read_bytes() == raw
        assert not old.exists()
    assert len(fresh.attempts.for_message(message.id)) == 1


def test_batch_limit_does_not_leave_finished_journals_stranded(tmp_path):
    s = service(tmp_path)
    cases = [delivery(s) for _ in range(3)]
    for _ in range(4):
        retirement.run(s, limit=1)
    assert len(s.attempts.all()) == 3
    assert not list((tmp_path / 'post/pending').rglob('*.json'))
    assert not list(s.attempts.dir.glob('*.json'))
    assert all(retirement.retired(journal, tmp_path).is_file() for _, _, journal in cases)


def test_current_launch_receipts_stay_until_that_launch_ends(tmp_path):
    s = service(tmp_path)
    _, attempt, journal = delivery(s)
    launch = tmp_path / 'trusted/builder/launch.json'
    launch.parent.mkdir(parents=True)
    launch.write_text(json.dumps(dict(pane=attempt.pane, pid=attempt.pid, at=attempt.launched_at)))
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert attempt.path.exists() and journal.exists()
    launch.unlink()
    assert retirement.run(s) == dict(attempts=1, journals=1)


def test_service_slice_beats_yields_and_resumes_between_whole_moves(tmp_path, monkeypatch, retirement_clock):
    s = service(tmp_path)
    originals = [delivery(s) for _ in range(8)]
    beats = []
    s.heartbeat = lambda: beats.append(retirement_clock.now)
    real_move = retirement.move
    def measured_move(source, target):
        moved = real_move(source, target)
        retirement_clock.now += 0.11
        return moved
    with monkeypatch.context() as patch:
        patch.setattr(retirement, 'move', measured_move)
        result = retirement.run(s, seconds=0.5)
    assert result['paused'] is True
    assert result['attempts'] + result['journals'] == 5
    assert beats == [0.0, 0.11, 0.22, 0.33, 0.44, 0.55]
    for _ in range(8):
        progress = retirement.run(s)
        if not progress['attempts'] and not progress['journals']:
            break
    for _, attempt, journal in originals:
        assert retirement.retired(attempt.path, tmp_path).is_file()
        assert retirement.retired(journal, tmp_path).is_file()
    assert len(s.attempts.all()) == 8


def test_retirement_is_once_after_delivery_and_accounting_in_a_service_pass():
    from quarterdeck.service import Service
    events = []
    class Duties:
        def timings(self):
            from contextlib import nullcontext
            from types import SimpleNamespace
            return SimpleNamespace(measure=lambda name: nullcontext(), publish=lambda log: None)

        def __getattr__(self, name):
            return lambda *args, **kwargs: events.append(name)
    Service._tick_steps(Duties())
    assert events.count('retire_post') == 1
    assert events.index('deliveries') < events.index('account') < events.index('retire_post')


def test_yielding_while_reading_one_seat_still_gives_the_next_seat_a_turn(tmp_path, monkeypatch, retirement_clock):
    s = service(tmp_path)
    delivery(s, name='first')
    delivery(s, name='second')
    journals = pending._journals
    def slow_read(*args, **kwargs):
        result = journals(*args, **kwargs)
        retirement_clock.now += 0.6
        return result
    with monkeypatch.context() as patch:
        patch.setattr(pending, '_journals', slow_read)
        assert retirement.run(s, seconds=0.5)['paused'] is True
    assert s.post_retirement_cursor == 'second'
    moved = []
    move = retirement.move
    def observed(source, target):
        moved.append(source)
        return move(source, target)
    with monkeypatch.context() as patch:
        patch.setattr(retirement, 'move', observed)
        retirement.run(s)
    assert moved[0].parent.name == 'second'
    assert len(s.attempts.all()) == 2


def test_slow_preliminary_pass_yields_work_to_later_seats(tmp_path, monkeypatch, retirement_clock):
    s = service(tmp_path)
    cases = {name: [delivery(s, name=name) for _ in range(40)] for name in ('first', 'middle', 'last')}
    early = cases['first'][0][1]
    launch = s.runtime / 'trusted/first/launch.json'
    launch.parent.mkdir(parents=True)
    launch.write_text(json.dumps(dict(pane=early.pane, pid=early.pid, at=early.launched_at)))
    old_decision = retirement._Eligibility.decision
    visits = []

    def decision(eligibility, attempt):
        if eligibility.preliminary:
            visits.append(attempt.path.name)
            retirement_clock.now += 0.02
        return old_decision(eligibility, attempt)

    monkeypatch.setattr(retirement._Eligibility, 'decision', decision)
    seen = set()
    for _ in range(4):
        visits.clear()
        retirement.run(s, complete_reads=True)
        observation = s.post_retirement_observation
        assert len(visits) <= 32
        if observation['preliminary_deferred']:
            assert observation['seconds'] - observation['read_seconds'] < 1
        seen.update(name for name, group in cases.items() if all(not a.path.exists() for _, a, _ in group))
        if seen == {'last', 'middle'}:
            break
    assert seen == {'last', 'middle'}
    assert all(a.path.exists() and j.exists() for _, a, j in cases['first'])

    launch.unlink()
    assert retirement.run(s, complete_reads=True) == dict(attempts=40, journals=40)
    for group in cases.values():
        assert all(retirement.retired(path, tmp_path).is_file()
                   for _, attempt, journal in group for path in (attempt.path, journal))


def test_preliminary_limit_rotates_over_the_unchanged_inventory(tmp_path, monkeypatch):
    time_ns = time.time_ns
    monkeypatch.setattr(time, 'time_ns', lambda: time_ns() + 10 * post.POST_TIMESTAMP_TICK_NS)
    s = service(tmp_path / 'runtime')

    def open_attempt(name):
        message, attempt, journal = delivery(s, name=name, closed=False)
        journal.unlink()
        journal.parent.rmdir()
        return message, attempt

    names = ('first', 'second', 'third')
    attempts = [open_attempt(name)[1] for name in names for _ in range(2)]
    paths = {attempt.path.name: tmp_path / (attempt.path.name + '.jsonl') for attempt in attempts}
    visited, locked = [], []
    decide, select = retirement._Eligibility.decision, retirement.select_seat

    def decision(eligibility, attempt):
        if eligibility.preliminary:
            visited.append(attempt.path.name)
            if attempt.path.name in paths:
                eligibility.evidence.paths.add(paths[attempt.path.name])
        return decide(eligibility, attempt)

    def select_seat(service, name, *args, **kwargs):
        locked.append(name)
        return select(service, name, *args, **kwargs)

    def sweep(deferred, selected):
        locked.clear()
        assert retirement.run(s, complete_reads=True) == dict(attempts=0, journals=0)
        assert s.post_retirement_observation['preliminary_deferred'] == deferred
        assert sorted(locked) == list(selected)

    monkeypatch.setattr(retirement, 'PRELIMINARY_LIMIT', 2)
    monkeypatch.setattr(retirement._Eligibility, 'decision', decision)
    monkeypatch.setattr(retirement, 'select_seat', select_seat)

    sweep(4, names)
    sweep(2, names)
    sweep(0, ())
    assert visited == [attempt.path.name for attempt in attempts]
    assert s._post_retirement_reads.records == set(paths.values())
    sweep(0, ())

    last, _ = open_attempt('first')
    for deferred in (5, 3, 1, 0):
        sweep(deferred, names if deferred else ())
    sweep(0, ())

    s.store.new('report', last.to, 'ship', 'Late closure', re=last.id)
    for _ in range(4):
        locked.clear()
        result = retirement.run(s, complete_reads=True)
        if result['attempts']:
            break
        assert locked == []
    assert result == dict(attempts=1, journals=0)
    assert locked == ['first']


def test_batch_never_syncs_and_publishes_index_before_moves_and_completion_after(tmp_path, monkeypatch):
    import os
    s = service(tmp_path)
    cases = [delivery(s) for _ in range(4)]
    originals = {old: old.read_bytes() for _, attempt, journal in cases for old in (attempt.path, journal)}
    events = []
    move = retirement.move
    write = retirement._replace_file
    def forbidden_sync(_):
        pytest.fail('retirement forced a storage sync')
    def observed_move(source, target):
        result = move(source, target)
        events.append(('move', source))
        return result
    def observed_write(path, text):
        events.append(('write', path))
        return write(path, text)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'fsync', forbidden_sync)
        patch.setattr(os, 'fdatasync', forbidden_sync)
        patch.setattr(retirement, 'move', observed_move)
        patch.setattr(retirement, '_replace_file', observed_write)
        assert retirement.run(s) == dict(attempts=4, journals=4)
        index = [i for i,(event,p) in enumerate(events) if event=='write' and p.parent.name=='index']
        done = [i for i,(event,p) in enumerate(events) if event=='write' and p.parent.name=='completed']
        renames = [i for i,(event,_) in enumerate(events) if event=='move']
        assert len(index) == len(done) == 1
        assert len(renames) == len(originals)
        assert index[0] < min(renames) <= max(renames) < done[0]
        for old, raw in originals.items():
            assert retirement.retired(old, tmp_path).read_bytes() == raw
        events.clear()
        assert retirement.run(s) == dict(attempts=0, journals=0)
        assert events == []


def test_crash_after_renames_before_completion_replays_the_unfinished_batch(tmp_path, monkeypatch):
    s = service(tmp_path)
    _, attempt, journal = delivery(s)
    originals = {p:p.read_bytes() for p in (attempt.path,journal)}
    write = retirement._replace_file
    def cut(path, text):
        if path.parent.name == 'completed':
            raise OSError('synthetic process cut before completion')
        return write(path, text)
    with monkeypatch.context() as patch:
        patch.setattr(retirement, '_replace_file', cut)
        with pytest.raises(OSError, match='synthetic process cut'):
            retirement.run(s)
    assert not list((tmp_path/'post/retired/completed').glob('*.json'))
    for old,raw in originals.items():
        new = retirement.retired(old,tmp_path)
        assert old.exists() != new.exists()
        assert (old if old.exists() else new).read_bytes()==raw
    restarted = service(tmp_path)
    assert retirement.run(restarted) == dict(attempts=0,journals=0)
    assert len(list((tmp_path/'post/retired/completed').glob('*.json'))) == 1
    for old,raw in originals.items():
        assert retirement.retired(old,tmp_path).read_bytes()==raw
    assert len(restarted.attempts.all()) == 1



def test_index_replacement_is_whole_without_any_sync(tmp_path, monkeypatch):
    import os
    path = tmp_path / 'index.json'
    path.write_text('old complete index')
    replace = os.replace
    seen = []
    def forbidden_sync(_):
        pytest.fail('index publication forced a storage sync')
    def observed_replace(temporary, target):
        seen.append((target.read_text(), temporary.read_text()))
        replace(temporary, target)
    monkeypatch.setattr(os, 'fsync', forbidden_sync)
    monkeypatch.setattr(os, 'fdatasync', forbidden_sync)
    monkeypatch.setattr(os, 'replace', observed_replace)
    retirement._replace_file(path, 'new complete index')
    assert seen == [('old complete index', 'new complete index')]
    assert path.read_text() == 'new complete index'
    assert list(tmp_path.iterdir()) == [path]
