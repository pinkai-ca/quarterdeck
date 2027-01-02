"""Exact selection readback and recovery at each handover. Only synthetic queues and post."""

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import (caller_seat, cli, durable, post, queued_subscription, request_queue, selection_outcome,
                         servicectl, shutdown, trusted_files)
from quarterdeck.service import Service
from quarterdeck.ship import ShipError


class Cut(BaseException):
    pass


MOVED = 'target moved to blue from green\nprivate launch detail'


def launch(runtime, name):
    pane = dict(pane='%1', pid=os.getpid(), start=servicectl.process_start(os.getpid()))
    (trusted_files.make(runtime, name) / trusted_files.LAUNCH).write_text(json.dumps(pane))
    return pane['pid'], pane['start']


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    root = tmp_path / 'runtime'
    identity = launch(root, 'asker')
    monkeypatch.setattr(caller_seat, '_ancestry', lambda: {identity})
    monkeypatch.setenv('QD_SEAT', 'asker')
    monkeypatch.setattr(shutdown, 'process_gone', lambda owner: True)
    return root


def service(runtime, answer=None):
    runner = Service.__new__(Service)
    runner.runtime = runtime
    runner.ship = SimpleNamespace(seats={'asker': None, 'target': None})
    runner.answer = answer or (lambda data: pytest.fail('interrupted selection dispatched again'))
    runner.log = lambda *args, **kwargs: None
    runner.stale_claims_pending = True
    return runner


def file(runtime, *, claim=True):
    path = request_queue.enqueue(runtime, 'select', dict(seat='target', pool='blue', caller='target'))
    if claim:
        request_queue.claim(path, path.read_text(), request_queue.metadata(path))
    return path


def saved(path):
    return path.parent.parent / 'post' / 'selection-outcomes' / path.name


def read(path):
    return selection_outcome.lookup(path.parent.parent, 'target', path.stem)


def reports(runtime):
    return [post.Message.from_json(p.read_text()) for p in post.Store(runtime).dir.glob('*.json')]


def complete(runtime, path, phrase):
    service(runtime).requests()
    service(runtime).requests()
    assert not path.exists() and phrase in read(path)
    message, = reports(runtime)
    assert (message.kind, message.sender, message.to) == ('report', post.SHIP, 'asker')
    assert read(path) in message.body and f'qd set target --outcome {path.stem}' in message.body
    assert json.loads(saved(path).read_text())['notice'] == message.to_json()
    assert 'private launch detail' not in saved(path).read_text()
    return message


@pytest.mark.parametrize('case', ['timeout', 'wait', 'attached'])
def test_the_asker_gets_the_filed_id_or_the_actual_answer(runtime, monkeypatch, case):
    monkeypatch.setattr(servicectl, 'alive', lambda root: True)
    monkeypatch.setattr(servicectl, 'stale', lambda root: None)
    monkeypatch.setattr(servicectl, '_printed', [])
    monkeypatch.setattr(servicectl, 'ANSWER_SECONDS', 0 if case == 'timeout' else 5)
    enqueue = request_queue.enqueue
    paths = []

    def publish(*args, **kwargs):
        path = enqueue(*args, **kwargs)
        paths.append(path)
        if case == 'attached':
            service(runtime, lambda data: MOVED).requests()
        elif case == 'wait':
            request_queue.hold(path, request_queue.metadata(path), 'busy', 'a turn is open')
        return path

    monkeypatch.setattr(request_queue, 'enqueue', publish)
    words = servicectl.request(runtime, 'select', seat='target', pool='blue')
    path, = paths
    if case == 'attached':
        assert words == MOVED and path.with_suffix('.done').exists()
        servicectl.answers_printed(words)
        assert not path.with_suffix('.done').exists() and 'moved to the requested pool' in read(path)
        assert 'private launch detail' not in saved(path).read_text() and not reports(runtime)
    else:
        assert words.startswith('recorded:' if case == 'wait' else 'qd stopped waiting')
        assert f'qd set target --outcome {path.stem}' in words and 'pending' in read(path)
        request_queue.claim(path, path.read_text(), request_queue.metadata(path))
        complete(runtime, path, 'unknown: interrupted by a service stop')


def test_only_a_complete_request_and_matching_target_are_read_without_writes(runtime, monkeypatch):
    path = file(runtime)
    parser = cli.build_parser()
    ship = SimpleNamespace(runtime=runtime, seat=lambda name: SimpleNamespace(name=name))
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli, 'set_seat', lambda *a, **k: pytest.fail('acted on a readback'))

    def words(*args):
        return cli.cmd_set(parser.parse_args(['set', *args]))

    def snapshot():
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in runtime.rglob('*') if p.is_file()}

    before = snapshot()
    assert words('target', '--outcome', path.stem) == [read(path)]
    for bad in ('latest', path.stem[:-1], '../' + path.stem, path.name):
        with pytest.raises(ShipError):
            words('target', '--outcome', bad)
    for options in [[], ['asker'], ['target', 'pool=blue'], ['target', '--declare'], ['target', '--adopt'],
                    ['target', '--departure', 'limit'], ['target', '--on-operator-word']]:
        with pytest.raises(ShipError):
            words(*options, '--outcome', path.stem)
    assert snapshot() == before


@pytest.mark.parametrize('unproved', ['environment only', 'ambiguous', 'mismatch', 'unreadable'])
def test_never_fall_back_to_the_target_or_a_later_caller(runtime, monkeypatch, unproved):
    if unproved == 'environment only':
        monkeypatch.setattr(caller_seat, '_ancestry', set)
    elif unproved == 'ambiguous':
        launch(runtime, 'target')
    elif unproved == 'mismatch':
        monkeypatch.setenv('QD_SEAT', 'target')
    else:
        monkeypatch.setattr(caller_seat, '_ancestry', lambda: None)
    path = file(runtime)
    monkeypatch.setenv('QD_SEAT', 'asker')
    service(runtime).requests()
    assert 'service stop' in read(path) and not reports(runtime)


@pytest.mark.parametrize('where', ['reservation', 'metadata', 'publication', 'owner', 'claim', 'answer', 'result'])
def test_cut_at_filing_claim_and_ordinary_answer(runtime, monkeypatch, where):
    replace = durable.replace_file
    paths = []

    def write(path, text, *args, **kwargs):
        replace(path, text, *args, **kwargs)
        if path.parent.name == 'selection-outcomes':
            stage = 'reservation' if json.loads(text)['result'] is None else 'result'
        elif path.suffix == '.state':
            stage = 'owner' if 'claim_owner' in json.loads(text) else 'metadata'
        else:
            stage = {'.json': 'publication', '.claimed': 'claim', '.done': 'answer'}.get(path.suffix)
        if where == stage:
            paths.append(runtime / 'requests' / (path.stem + '.json'))
            raise Cut

    with monkeypatch.context() as stop, pytest.raises(Cut):
        stop.setattr(durable, 'replace_file', write)
        path = file(runtime)
        request_queue.answer(path, MOVED)
    path, = paths
    if where in ('reservation', 'metadata'):
        assert not path.exists() and 'no recorded outcome' in read(path)
        service(runtime).requests()
        assert not reports(runtime)
    elif where in ('publication', 'owner'):
        seen = []
        service(runtime, lambda data: seen.append(data) or MOVED).requests()
        assert len(seen) == 1 and 'moved to the requested pool' in read(path) and not reports(runtime)
    elif where == 'claim':
        message = complete(runtime, path, 'unknown: interrupted by a service stop')
        assert 'never applied' not in message.body
        assert path.with_suffix('.done').read_text() == 'unknown: interrupted by a service stop\n'
    else:
        answer = path.with_suffix('.done')
        original = answer.stat().st_ino
        complete(runtime, path, 'moved to the requested pool')
        assert answer.read_text() == MOVED + '\n' and answer.stat().st_ino == original


@pytest.mark.parametrize('where', ['intent', 'result and debt', 'answer', 'request', 'claim', 'metadata',
                                   'published', 'marked'])
def test_a_cut_during_recovery_still_posts_once_with_the_saved_identity(runtime, monkeypatch, where):
    path = file(runtime)
    replace, unlink = durable.replace_file, Path.unlink

    def write(target, text, *args, **kwargs):
        replace(target, text, *args, **kwargs)
        if target == saved(path):
            row = json.loads(text)
            assert row['result'] == 'interrupted' and row['notice']
            stage = 'marked' if row['posted'] else 'result and debt'
        elif target == request_queue.state_path(path):
            stage = 'intent'
        elif target == path.with_suffix('.done'):
            stage = 'answer'
        elif target.parent == post.Store(runtime).dir:
            stage = 'published'
        else:
            return
        if where == stage:
            raise Cut

    retired = {path: 'request', path.with_suffix('.claimed'): 'claim', request_queue.state_path(path): 'metadata'}

    def remove(target, *args, **kwargs):
        unlink(target, *args, **kwargs)
        if retired.get(target) == where:
            raise Cut

    with monkeypatch.context() as stop, pytest.raises(Cut):
        stop.setattr(durable, 'replace_file', write)
        stop.setattr(Path, 'unlink', remove)
        service(runtime).requests()
    receipt = json.loads(saved(path).read_text())
    intended = receipt['notice']
    if where == 'intent':
        assert receipt['result'] is intended is None
    else:
        assert intended and receipt['posted'] == (where == 'marked')
        assert bool(reports(runtime)) == (where in ('published', 'marked'))
    launch(runtime, 'target')  # new caller evidence cannot redirect an existing notice
    monkeypatch.setenv('QD_SEAT', 'target')
    message = complete(runtime, path, 'service stop')
    if intended is not None:
        assert intended == message.to_json()


@pytest.mark.parametrize('cause', ['busy', 'collision'])
def test_a_later_pass_recovers_an_owed_report_but_never_overwrites_another(runtime, monkeypatch, cause):
    runner = service(runtime)
    runner.requests()  # startup inventory already read
    path = file(runtime)
    assert runner.settle_stale_claims()
    with monkeypatch.context() as busy:
        def unavailable(*args, **kwargs):
            raise OSError('busy')

        busy.setattr(post.Store, 'new', unavailable)
        runner.requests()
    assert not reports(runtime) and 'service stop' in read(path)
    intended = post.Message.from_json(json.loads(saved(path).read_text())['notice'])
    if cause == 'collision':
        existing = post.Store(runtime).dir / (intended.id + '.json')
        existing.parent.mkdir(exist_ok=True)
        existing.write_text('other bytes')
        runner.requests()
        assert existing.read_text() == 'other bytes' and path.stem in runner.selection_notices
        assert not json.loads(saved(path).read_text())['posted']
    else:
        runner.requests()
        runner.requests()
        assert reports(runtime) == [intended] and not runner.selection_notices


@pytest.mark.parametrize('conflict', ['target', 'requester', 'stamp', 'prior', 'counted', 'intent', 'unreadable'])
def test_conflicts_keep_the_claim_and_the_original_answer(runtime, monkeypatch, conflict):
    path = file(runtime)
    meta = request_queue.metadata(path)
    answer = path.with_suffix('.done')
    if conflict in ('target', 'requester'):
        row = json.loads(saved(path).read_text())
        if conflict == 'target':
            row['target'] = 'asker'
        else:
            row['requester']['name'] = 'target'
        saved(path).write_text(json.dumps(row))
    elif conflict == 'stamp':
        meta.pop('selection')
    elif conflict == 'unreadable':
        answer.write_bytes(b'incomplete')
    else:
        if conflict == 'prior':
            request_queue.answer(path, MOVED)
        elif conflict == 'counted':
            meta['counted_move'] = {}
            monkeypatch.setattr(queued_subscription, 'outcome', lambda *args:
                                'target: selection of blue applied by counted fresh start another')
        else:
            meta['terminal'] = MOVED
        answer.write_text('refused: different\n')
    request_queue.save_metadata(path, meta)
    before = answer.read_bytes() if answer.exists() else None
    runner = service(runtime)
    runner.requests()
    runner.requests()
    assert runner.stale_claims_pending and path.exists() and request_queue.claimed(path)
    assert (answer.read_bytes() if answer.exists() else None) == before
    assert not reports(runtime)
    with pytest.raises(ShipError):
        read(path)


def test_a_changed_unclaimed_request_cannot_dispatch(runtime):
    path = file(runtime, claim=False)
    path.write_text(path.read_text().replace('blue', 'green'))
    service(runtime).requests()
    assert path.exists() and not request_queue.claimed(path) and not path.with_suffix('.done').exists()


def test_same_clock_and_process_never_recycle_a_retained_name(runtime, monkeypatch):
    monkeypatch.setattr(request_queue, 'request_name', lambda kind, now: '123456-select-42')
    choices = iter(['aaaaaaaa', 'aaaaaaaa', 'bbbbbbbb', 'cccccccc', 'dddddddd'])
    monkeypatch.setattr(selection_outcome, 'secrets', SimpleNamespace(token_hex=lambda n: next(choices)))
    first = file(runtime, claim=False)
    request_queue.cancel(runtime, 'target', first.stem)
    assert 'cancelled' in read(first)
    first.with_suffix('.done').unlink()
    retained = saved(first).read_bytes()
    first.with_name('123456-select-42-bbbbbbbb.done').write_text('prior\n')
    state = request_queue.state_path(first.with_name('123456-select-42-cccccccc.json'))
    state.write_text('prior')
    second = file(runtime, claim=False)
    assert second.stem == '123456-select-42-dddddddd'
    assert saved(first).read_bytes() == retained and 'cancelled' in read(first) and 'pending' in read(second)


def test_supersession_and_failure_keep_separate_readbacks(runtime):
    older = file(runtime, claim=False)
    newer = file(runtime, claim=False)
    os.utime(older, (1, 1))
    os.utime(newer, (2, 2))

    def fail(data):
        raise ValueError('private launch detail')

    service(runtime, fail).requests()
    assert 'a later selection replaced this one' in read(older)
    assert 'service reported a failure' in read(newer)
    assert 'private launch detail' not in saved(newer).read_text()
    assert 'private launch detail' in newer.with_suffix('.done').read_text()
    assert not reports(runtime)


def test_a_stop_after_the_effect_gives_the_attached_caller_an_unknown_answer_without_replay(runtime, monkeypatch):
    enqueue = request_queue.enqueue
    effects = []

    def act(data):
        effects.append(data['pool'])
        raise Cut

    def stop(*args, **kwargs):
        path = enqueue(*args, **kwargs)
        with pytest.raises(Cut):
            service(runtime, act).requests()
        service(runtime).requests()
        return path

    monkeypatch.setattr(request_queue, 'enqueue', stop)
    monkeypatch.setattr(servicectl, '_printed', [])
    monkeypatch.setattr(servicectl, 'alive', lambda root: True)
    reply = servicectl.request(runtime, 'select', seat='target', pool='blue')
    assert reply == 'unknown: interrupted by a service stop'
    answer, = (runtime / 'requests').glob('*.done')
    servicectl.answers_printed(reply)
    assert not answer.exists()
    complete(runtime, answer.with_suffix('.json'), 'unknown: interrupted by a service stop')
    assert effects == ['blue']


def test_changed_winner_cannot_supersede_an_earlier_selection(runtime):
    older = file(runtime, claim=False)
    newer = file(runtime, claim=False)
    newer.write_text(newer.read_text().replace('blue', 'green'))
    os.utime(older, (1, 1))
    os.utime(newer, (2, 2))
    service(runtime).requests()
    assert 'pending' in read(older) and newer.exists()
    assert not list(older.parent.glob('*.done'))


@pytest.mark.parametrize('kind', ['cancelled', 'superseded by another'])
def test_an_interrupted_terminal_intent_survives_before_the_answer(runtime, kind):
    path = file(runtime)
    meta = request_queue.metadata(path)
    proof = f'target: select request {path.stem} {kind}; never applied by this request'
    request_queue.save_metadata(path, dict(meta, terminal=proof))
    complete(runtime, path, 'cancelled' if kind == 'cancelled' else 'replaced')
    assert path.with_suffix('.done').read_text() == proof + '\n'


def test_an_answer_survives_a_temporary_result_write_failure_without_another_dispatch(runtime, monkeypatch):
    path = file(runtime, claim=False)
    calls = []
    runner = service(runtime, lambda data: calls.append(data['pool']) or MOVED)

    def unavailable(*args):
        raise OSError('unavailable')

    with monkeypatch.context() as busy:
        busy.setattr(selection_outcome, '_save', unavailable)
        runner.requests()
    answer = path.with_suffix('.done')
    assert request_queue.claimed(path) and answer.read_text() == MOVED + '\n'
    runner.requests()
    assert not path.exists() and 'moved to the requested pool' in read(path)
    assert calls == ['blue'] and not reports(runtime)
    answer.write_text('refused: conflict\n')
    with pytest.raises(ShipError):
        read(path)


def test_a_retirement_list_is_no_answer_for_the_interrupted_winner(runtime):
    path = file(runtime)
    request_queue.save_metadata(path, dict(request_queue.metadata(path), retired=['earlier-selection']))
    message = complete(runtime, path, 'unknown: interrupted by a service stop')
    assert 'earlier-selection' not in message.body and 'never applied' not in message.body


def test_recover_a_prior_result_when_the_next_service_stops_after_saving_the_debt(runtime, monkeypatch):
    path = file(runtime)
    request_queue.answer(path, MOVED)
    first = json.loads(saved(path).read_text())
    assert first['result'] == 'moved' and first['notice'] is None
    save = selection_outcome._save

    def interrupted(root, row):
        save(root, row)
        raise Cut

    with monkeypatch.context() as stop, pytest.raises(Cut):
        stop.setattr(selection_outcome, '_save', interrupted)
        service(runtime).requests()
    owed = json.loads(saved(path).read_text())
    assert owed['answer'] == first['answer'] and owed['notice'] and not reports(runtime)
    message = complete(runtime, path, 'moved to the requested pool')
    assert message.to_json() == owed['notice']


@pytest.mark.parametrize('first_pass', ['startup', 'ordinary'])
@pytest.mark.parametrize('displaced', [False, True])
def test_unpublished_terminal_cannot_outlive_a_counted_contradiction(runtime, monkeypatch, first_pass, displaced):
    path = file(runtime)
    claim = path.with_suffix('.claimed')
    originals = {item: item.read_bytes() for item in (path, claim, saved(path))}
    terminal = 'refused: saved answer'
    binding = dict(request=path.stem, seat='target')
    request_queue.save_metadata(path, dict(request_queue.metadata(path), terminal=terminal, counted_move=binding))
    proved = 'target: selection of blue applied by counted fresh start another'
    monkeypatch.setattr(queued_subscription, 'outcome', lambda *args: proved)

    def held():
        assert all(item.read_bytes() == original for item, original in originals.items())
        meta = request_queue.metadata(path)
        assert meta['terminal'] == terminal and meta['counted_move'] == binding
        assert meta['selection_counted_conflict'] == hashlib.sha256(proved.encode()).hexdigest()
        assert not path.with_suffix('.done').exists() and not reports(runtime)
        with pytest.raises(ShipError):
            read(path)

    runner = service(runtime)
    if first_pass == 'startup':
        assert runner.settle_stale_claims() and runner.stale_claims_pending
    else:
        runner.stale_claims_pending = False
        runner.requests()
    held()
    if displaced:
        monkeypatch.setattr(queued_subscription, 'outcome', lambda *args:
                            'outcome unknown: counted subscription start unproved. This selection will not run again.')
    # Exercise the normal terminal path in isolation, then a new service's startup and full pass.
    runner.stale_claims_pending = False
    for _ in range(2):
        runner.requests()
        held()
    successor = service(runtime)
    assert successor.settle_stale_claims() and successor.stale_claims_pending
    successor.requests()
    held()
