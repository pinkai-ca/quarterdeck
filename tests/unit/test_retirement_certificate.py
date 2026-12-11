"""Only a complete, stable retirement sweep earns a bounded scheduling wait."""

from contextlib import contextmanager
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import pending, post, post_retirement as retirement, request_queue, retirement_gate as gate, service_status
from quarterdeck.service import Service


@pytest.fixture
def clock(monkeypatch):
    import time
    wall = time.time_ns() + 100_000_000_000
    value = SimpleNamespace(wall=wall, mono=0.0)
    monkeypatch.setattr(gate.time, 'time_ns', lambda: value.wall)
    monkeypatch.setattr(gate.time, 'monotonic', lambda: value.mono)
    return value


def service(tmp_path, names=('builder',)):
    runtime = tmp_path / 'runtime'
    runtime.mkdir(parents=True)
    declaration = tmp_path / 'ship.toml'
    declaration.write_text('# Synthetic declaration\n')
    logs = []
    s = SimpleNamespace(runtime=runtime, ship=SimpleNamespace(file=declaration, seats=dict.fromkeys(names)),
        store=post.Store(runtime), attempts=post.Attempts(runtime),
        ledger=SimpleNamespace(catching_up=lambda: False),
        log=lambda event, **fields: logs.append((event, fields)), logs=logs)
    for name in names:
        (runtime / 'post' / 'pending' / name).mkdir(parents=True)
    (runtime / 'post' / 'attempts').mkdir()
    s.store.all()
    s.attempts.all()
    return s


def certify(s):
    retirement.due(s, idle=True)
    assert s.post_retirement_gate.certificate is not None


def test_quiet_complete_sweep_waits_until_fixed_backstop_and_new_service_cannot_reuse_it(tmp_path, clock):
    s = service(tmp_path)
    certify(s)
    deadline = s.post_retirement_gate.until
    for tick in (1, 50, 299):
        clock.mono = tick
        retirement.due(s, idle=True)
        assert len(s.logs) == 1
        assert s.post_retirement_gate.until == deadline
    clock.mono = 300
    retirement.due(s, idle=True)
    assert len(s.logs) == 2
    fresh = SimpleNamespace(**{key: value for key, value in vars(s).items()
                               if not key.startswith(('post_retirement', '_post_retirement'))})
    retirement.due(fresh, idle=True)
    assert len(s.logs) == 3


@pytest.mark.parametrize('relative', [
    'post/store', 'post/imports', 'post/forwarded', 'post/addressed',
    'post/attempts/synthetic.json', 'post/pending/builder/synthetic.json',
    'requests/synthetic.json', 'post/retired/index', 'post/retired/completed',
    'post/retired/attempts', 'post/retired/pending/builder',
    'trusted/builder/launch.json', 'service.delivery',
])
def test_each_input_change_wakes_the_next_scan(tmp_path, clock, monkeypatch, relative):
    s = service(tmp_path)
    path = s.runtime / relative
    directory = relative in ('post/store', 'post/imports', 'post/forwarded', 'post/addressed',
                            'post/retired/index', 'post/retired/completed',
                            'post/retired/attempts', 'post/retired/pending/builder')
    path.parent.mkdir(parents=True, exist_ok=True)
    if directory:
        path.mkdir(exist_ok=True)
    else:
        path.write_text('{}')
    g = gate.Gate()
    assert g.begin(s, 0)
    progress = SimpleNamespace(names=frozenset(), visited=set(), blocked=False)
    g.finish(s, dict(attempts=0, journals=0), progress, 300)
    assert not g.begin(s, 1)
    if directory:
        (path / 'new.json').write_text('{}')
    else:
        path.write_text('{"changed":true}')
    assert g.begin(s, 2)
    assert g.certificate is None


def test_declaration_and_ledger_gate_changes_wake_scan(tmp_path, clock):
    s = service(tmp_path)
    certify(s)
    s.ship.file.write_text('# Changed declaration\n')
    clock.mono = 1
    assert s.post_retirement_gate.begin(s, clock.mono)
    certify(s)
    s.ledger.catching_up = lambda: True
    retirement.due(s, idle=True)
    assert s.post_retirement_gate.certificate is None


def request(s, name='held'):
    return request_queue.enqueue(s.runtime, 'relaunch', dict(seat='builder', resume=True), name=name)


def held_retry(s, path, reason='waiting for the turn'):
    meta = request_queue.metadata(path)
    request_queue.claim(path, path.read_text(), meta)
    request_queue.hold(path, meta, 'turn-open', reason)
    Service.clear_request_claim(s, path.with_suffix('.claimed'))


@pytest.mark.parametrize('recent_directory', [False, True])
def test_a_completed_held_retry_keeps_the_completed_sweep(tmp_path, clock, recent_directory):
    s = service(tmp_path)
    path = request(s)
    held_retry(s, path)
    certify(s)
    certificate = s.post_retirement_gate.certificate
    deadline = s.post_retirement_gate.until
    state = service_status.fingerprint(request_queue.state_path(path))

    held_retry(s, path)
    assert service_status.fingerprint(request_queue.state_path(path)) == state
    if recent_directory:
        # Place the directory rename inside the controlled wall clock's margin. The file stamps are real and aged.
        os.utime(path.parent, ns=(clock.wall, clock.wall))
    clock.mono = 1
    retirement.due(s, idle=True)
    assert len(s.logs) == 1
    assert s.post_retirement_gate.certificate is certificate and s.post_retirement_gate.until == deadline


@pytest.mark.parametrize('change', ['new', 'claim', 'reason', 'settlement'])
def test_visible_request_changes_reopen_the_completed_sweep(tmp_path, clock, change):
    s = service(tmp_path)
    path = request(s)
    held_retry(s, path)
    certify(s)
    certificate = s.post_retirement_gate.certificate
    requests_before = service_status.request_snapshot(path.parent)
    if change == 'new':
        request(s, 'another')
    elif change == 'claim':
        request_queue.claim(path, path.read_text(), request_queue.metadata(path))
    elif change == 'reason':
        held_retry(s, path, 'waiting for its delivery')
        assert service_status.request_snapshot(path.parent) == requests_before
    else:
        request_queue.answer(path, 'synthetic settlement')
        request_queue.retire(path)

    clock.mono = 1
    retirement.due(s, idle=True)
    assert len(s.logs) == 2
    assert s.post_retirement_gate.certificate is not None and s.post_retirement_gate.certificate != certificate


@pytest.mark.parametrize('change', ['unreadable', 'over-bound', 'young request', 'young claim'])
def test_uncertain_request_evidence_reopens_without_certifying(tmp_path, clock, monkeypatch, change):
    s = service(tmp_path)
    path = request(s)
    held_retry(s, path)
    certify(s)
    if change == 'unreadable':
        (path.parent / 'unreadable.claimed').mkdir()
    elif change == 'over-bound':
        monkeypatch.setattr(service_status, 'REQUEST_SCAN_LIMIT', 1)
        request(s, 'another')
    else:
        if change == 'young request':
            young = request(s, 'another')
        else:
            request_queue.claim(path, path.read_text(), request_queue.metadata(path))
            young = path.with_suffix('.claimed')
        os.utime(young, ns=(clock.wall, clock.wall))
        assert max(young.stat().st_mtime_ns, young.stat().st_ctime_ns) + post.POST_TIMESTAMP_TICK_NS >= clock.wall

    clock.mono = 1
    assert gate.capture(s) is None
    retirement.due(s, idle=True)
    assert len(s.logs) == 2 and s.post_retirement_gate.certificate is None


def test_zero_move_slices_carry_cursor_but_certify_only_after_complete_sweep(tmp_path, clock, monkeypatch):
    s = service(tmp_path, ('alpha', 'beta', 'gamma', 'omega'))
    original = retirement._Progress.examining
    examined = []
    @contextmanager
    def examining(progress, name):
        with original(progress, name):
            yield
        examined.append(name)
        clock.mono += .6
    monkeypatch.setattr(retirement._Progress, 'examining', examining)
    retirement.due(s, idle=True)
    assert s.logs[-1][1]['paused']
    assert s.post_retirement_gate.certificate is None
    cursor = s.post_retirement_cursor
    assert len(examined) == 2
    retirement.due(s, idle=True)
    assert examined[2] == cursor
    assert len(examined) == len(set(examined)) == 4
    assert s.post_retirement_gate.certificate is not None


@pytest.mark.parametrize('late_closure', [False, True])
def test_bounded_preliminary_coverage_only_certifies_one_stable_reading(tmp_path, clock, monkeypatch, late_closure):
    s = service(tmp_path, ('alpha', 'beta', 'omega'))
    orders = []
    for name in s.ship.seats:
        (s.runtime / 'post' / 'pending' / name).rmdir()
        for _ in range(2):
            message = s.store.new('order', 'lead', name, 'Synthetic open task')
            attempt = s.attempts.open(message, name, '%1', 100, '2000-01-01T00:00:00+00:00')
            s.attempts.close(attempt, 'delivered')
            orders.append((message, attempt))
    first, attempt = orders[0]
    monkeypatch.setattr(retirement, 'PRELIMINARY_LIMIT', 2)

    for _ in range(2):
        retirement.due(s, idle=True)
        assert s.post_retirement_gate.certificate is None

    if late_closure:
        s.store.new('report', first.to, 'ship', 'Late closure', re=first.id)

    retirement.due(s, idle=True)
    if late_closure:
        assert s.post_retirement_gate.certificate is None
        assert attempt.path.is_file()  # the later positions still got their turn
        retirement.due(s, idle=True)
        assert s.logs[-1][1]['attempts'] == 1
        assert retirement.retired(attempt.path, s.runtime).is_file()
    else:
        assert s.post_retirement_gate.certificate is not None
        assert attempt.path.is_file()


@pytest.mark.parametrize('problem', ['failed', 'blocked', 'partial', 'young', 'unreadable', 'clock-backward'])
def test_uncertain_sweeps_never_certify(tmp_path, clock, monkeypatch, problem):
    s = service(tmp_path)
    g = gate.Gate()
    assert g.begin(s, 10)
    result = dict(attempts=0, journals=0)
    progress = SimpleNamespace(names=frozenset(('builder',)), visited={'builder'}, blocked=False)
    if problem == 'failed':
        result['failed'] = True
    elif problem == 'blocked':
        progress.blocked = True
    elif problem == 'partial':
        result['paused'] = True
    elif problem == 'young':
        clock.wall = s.ship.file.stat().st_ctime_ns
    elif problem == 'unreadable':
        monkeypatch.setattr(gate, 'capture', lambda _: None)
    else:
        clock.wall -= 1
        assert g.begin(s, 9)
    g.finish(s, result, progress, 300)
    assert g.certificate is None


def test_concurrent_change_discards_completed_examinations(tmp_path, clock):
    s = service(tmp_path)
    g = gate.Gate()
    assert g.begin(s, 0)
    s.ship.file.write_text('changed during sweep\n')
    g.finish(s, dict(attempts=0, journals=0),
             SimpleNamespace(names=frozenset(), visited=set(), blocked=False), 300)
    assert g.certificate is None and g.sweep is None


@pytest.mark.parametrize('kind', ['wall', 'monotonic'])
def test_clock_step_after_completion_is_compared_to_the_completed_reading(tmp_path, clock, kind):
    s = service(tmp_path)
    g = gate.Gate()
    assert g.begin(s, 0)
    clock.wall += 10_000_000_000
    clock.mono = 10
    g.finish(s, dict(attempts=0, journals=0),
             SimpleNamespace(names=frozenset(), visited=set(), blocked=False), 300)
    assert g.certificate is not None
    assert g.until == 310
    if kind == 'wall':
        clock.wall -= 1
        clock.mono = 11
    else:
        clock.wall += 1
        clock.mono = 9
    assert g.begin(s, clock.mono)
    assert g.certificate is None


def test_moving_batches_keep_draining_and_preserve_original_bytes(tmp_path, clock):
    s = service(tmp_path, ('alpha', 'beta', 'gamma'))
    originals = []
    for name in s.ship.seats:
        message = s.store.new('answer', 'lead', name, 'Synthetic completed task')
        attempt = s.attempts.open(message, name, '%1', 100, '2000-01-01T00:00:00+00:00')
        s.attempts.close(attempt, 'delivered')
        originals.append((attempt.path, attempt.path.read_bytes()))
    for count in range(3):
        retirement.due(s, idle=True)
        assert s.logs[-1][1]['attempts'] == 1
        assert s.post_retirement_gate.certificate is None
        assert sum(path.exists() for path, _ in originals) == 2 - count
    certify(s)
    for path, original in originals:
        assert retirement.retired(path, s.runtime).read_bytes() == original


def stand_in(s, number, name, result, *, message=None, sequence=1):
    at = post.now()
    if message is None:
        identifier = f'ans-{at:%Y%m%d-%H%M}-lead-{number:06x}'
        message = post.Message(identifier, 'answer', 'lead', name, at, 'Synthetic task')
        s.store.dir.mkdir(parents=True, exist_ok=True)
        (s.store.dir / f'{identifier}.json').write_text(message.to_json())
    path = s.attempts.dir / f'{message.id}-{sequence}.json'
    attempt = post.Attempt(message.id, name, '2000-01-01T00:00:00+00:00', '%1', 100,
                           '2000-01-01T00:00:00+00:00', result=result, path=path)
    path.write_text(json.dumps(retirement.row(attempt)))
    return message, attempt


def terminal_journal(s, message, attempt):
    journal = s.runtime / 'post/pending' / attempt.seat / 'finished.json'
    journal.write_text(json.dumps(dict(seat=attempt.seat, identity=dict(pane=attempt.pane,
        pid=attempt.pid, harness='fake', launch=attempt.launched_at),
        at=attempt.at, since=attempt.at, payload=post.typed([message]), phase='delivered',
        record=None, shown=None, attempts=[attempt.path.name])))
    return journal


def test_warm_pass_skips_latest_and_current_launch_work(tmp_path, clock, monkeypatch):
    s = service(tmp_path, ('alpha', 'beta', 'omega'))
    latest_count, launch_count = 10_150, 1_088
    for number in range(latest_count):
        stand_in(s, number, 'alpha', 'launch')
    for number in range(latest_count, latest_count + launch_count):
        name = 'alpha' if number % 2 == 0 else 'beta'
        message, current = stand_in(s, number, name, 'delivered')
        if number == latest_count:
            pinned_journal = terminal_journal(s, message, current)
    for name in ('alpha', 'beta'):
        launch = s.runtime / 'trusted' / name / 'launch.json'
        launch.parent.mkdir(parents=True)
        launch.write_text(json.dumps(dict(pane=current.pane, pid=current.pid, at=current.launched_at)))
    reads, journal_reads = [], []
    inventory = s.store.canonical_inventory
    journals = pending._journals

    def observed():
        reads.append('store')
        return inventory()

    def observed_journals(runtime, name, **kwargs):
        journal_reads.append(name)
        return journals(runtime, name, **kwargs)

    monkeypatch.setattr(s.store, 'canonical_inventory', observed)
    monkeypatch.setattr(pending, '_journals', observed_journals)
    retirement.due(s)
    _, cold = s.logs[-1]
    cold_reads = len(reads)
    assert cold_reads == 4 and journal_reads == ['alpha', 'beta', 'omega']
    reads.clear()
    journal_reads.clear()
    later, later_attempt = stand_in(s, latest_count + launch_count, 'omega', 'delivered')
    journal = terminal_journal(s, later, later_attempt)
    clock.mono += 1
    retirement.due(s)
    event, warm = s.logs[-1]
    assert len(reads) == 3 and journal_reads == ['alpha', 'omega']
    assert event == 'post-retired'
    assert (cold['attempts_examined'], cold['negatives_skipped'], cold['attempts']) == (11_238, 0, 0)
    assert (warm['attempts_examined'], warm['negatives_skipped'], warm['attempts'], warm['journals']) == (
        1, 11_238, 1, 1)
    assert warm['negative_reasons'] == dict(unfinished=0, missing_message=0, open_message=0,
        unsettled_latest=10_150, unfinished_sibling=0, current_launch=1_088,
        journal_blocked=0, service_boundary=0)
    assert (cold['locked_attempts_examined'], warm['locked_attempts_examined']) == (1_088, 1)
    assert pinned_journal.exists()
    assert retirement.retired(later_attempt.path, s.runtime).exists() and not later_attempt.path.exists()
    assert retirement.retired(journal, s.runtime).exists() and not journal.exists()
    assert len(s.attempts.all()) == 11_239
    print(f'Synthetic retirement: cold {cold["attempts_examined"]} examined, '
          f'{cold["locked_attempts_examined"]} locked candidate checks, {cold_reads} store reads. '
          f'Warm {warm["attempts_examined"]} examined, {warm["locked_attempts_examined"]} locked candidate check, '
          f'{warm["negatives_skipped"]} skipped, '
          f'{len(reads)} store reads, {warm["attempts"]} attempt and {warm["journals"]} journal retired.')


@pytest.mark.parametrize('dependency', ['intrinsic', 'same-name', 'new-latest', 'sibling', 'missing', 'closure', 'launch'])
def test_cached_negative_rechecks_changed_input(tmp_path, clock, dependency):
    s = service(tmp_path)
    # Keep the earlier attempt unchanged when a sibling supplies the missing evidence.
    if dependency == 'closure':
        message = s.store.new('order', 'lead', 'builder', 'Synthetic task')
        _, attempt = stand_in(s, 1, 'builder', 'delivered', message=message)
    else:
        result = {'intrinsic': 'blind', 'same-name': 'launch', 'new-latest': 'launch'}.get(dependency, 'delivered')
        message, attempt = stand_in(s, 1, 'builder', result, sequence=2)
    launch = s.runtime / 'trusted/builder/launch.json'
    store_path = s.store.dir / f'{message.id}.json'
    if dependency == 'sibling':
        _, sibling = stand_in(s, 1, 'builder', 'blind', message=message)
    elif dependency == 'missing':
        store_path.unlink()
    elif dependency == 'launch':
        launch.parent.mkdir(parents=True)
        launch.write_text(json.dumps(dict(pane=attempt.pane, pid=attempt.pid, at=attempt.launched_at)))
    certify(s)
    request(s)
    clock.mono += 1
    retirement.due(s)
    assert s.logs[-1][1]['negatives_skipped'] >= 1
    assert attempt.path.exists()
    before = attempt.path.stat()
    if dependency in ('intrinsic', 'same-name'):
        attempt.path.write_text(json.dumps(retirement.row(attempt) | {'result': 'watch'}))
        assert attempt.path.stat().st_ino == before.st_ino
    elif dependency == 'new-latest':
        stand_in(s, 1, 'builder', 'delivered', message=message, sequence=3)
    elif dependency == 'sibling':
        sibling.path.write_text(json.dumps(retirement.row(sibling) | {'result': 'cancelled'}))
    elif dependency == 'missing':
        store_path.write_text(message.to_json())
    elif dependency == 'closure':
        s.store.new('report', 'builder', 'lead', 'Done', re=message.id)
    else:
        launch.unlink()
    if dependency not in ('intrinsic', 'same-name'):
        assert attempt.path.stat() == before
    clock.mono += 1
    retirement.due(s)
    assert s.logs[-1][1]['attempts'] >= 1
    assert not attempt.path.exists() and retirement.retired(attempt.path, s.runtime).exists()


def test_negative_deadline_limits_certificate_and_expires_incomplete_sweep(tmp_path, clock, monkeypatch):
    s = service(tmp_path)
    _, attempt = stand_in(s, 1, 'builder', 'launch')
    certify(s)
    deadline = s.post_retirement_gate.until
    assert deadline == retirement.NEGATIVE_RECHECK

    clock.mono = deadline - 2
    request(s)
    certify(s)
    assert s.logs[-1][1]['negatives_skipped'] == 1
    assert s.post_retirement_gate.until == deadline

    # Start a new stable sweep and yield after visiting its first seat.
    names = ('alpha', 'builder', 'omega')
    for name in ('alpha', 'omega'):
        (s.runtime / 'post/pending' / name).mkdir()
    original = retirement._Progress.examining
    examined = []

    @contextmanager
    def examining(progress, name):
        with original(progress, name):
            yield
        examined.append(name)
        clock.mono += 1

    clock.mono = deadline - 1
    s.post_retirement_cursor = 'alpha'
    with monkeypatch.context() as patch:
        patch.setattr(retirement._Progress, 'examining', examining)
        retirement.due(s)
    assert s.logs[-1][1]['paused'] and s.post_retirement_gate.prior() == {'alpha'}
    assert examined == ['alpha'] and clock.mono == deadline
    assert s.post_retirement_gate.sweep.names == frozenset(names)

    priors = []
    run = retirement.run

    def observed(service, **kwargs):
        priors.append(kwargs['prior_names'])
        return run(service, **kwargs)

    monkeypatch.setattr(retirement, 'run', observed)
    certify(s)
    assert priors == [frozenset()]
    assert s.logs[-1][1]['attempts_examined'] == 1 and s.logs[-1][1]['negatives_skipped'] == 0
    assert attempt.path.exists()


def test_definite_journal_and_service_boundary_blocks_are_logged_and_read_fresh(tmp_path, clock):
    s = service(tmp_path)
    message, attempt = stand_in(s, 1, 'builder', 'delivered')
    journal = terminal_journal(s, message, attempt)
    terminal = json.loads(journal.read_text())
    journal.write_text(json.dumps(terminal | {'phase': 'queued'}))
    retirement.due(s)
    assert s.logs[-1][1]['negative_reasons']['journal_blocked'] == 1
    assert s.logs[-1][1]['negative_reasons']['service_boundary'] == 0
    assert attempt.path.exists()

    journal.write_text(json.dumps(terminal))
    pointer = s.runtime / 'service.delivery'
    pointer.write_text(json.dumps({'journal': str(journal.relative_to(s.runtime))}))
    clock.mono += 1
    retirement.due(s)
    assert s.logs[-1][1]['negative_reasons']['journal_blocked'] == 0
    assert s.logs[-1][1]['negative_reasons']['service_boundary'] == 1
    assert s.logs[-1][1]['negatives_skipped'] == 0 and attempt.path.exists()

    pointer.write_text('{')
    clock.mono += 1
    retirement.due(s)
    assert not any(s.logs[-1][1]['negative_reasons'].values())
    assert s.logs[-1][1]['blocked'] and attempt.path.exists()

    pointer.unlink()
    clock.mono += 1
    retirement.due(s)
    assert s.logs[-1][1]['attempts'] == s.logs[-1][1]['journals'] == 1
    assert not attempt.path.exists() and not journal.exists()


@pytest.mark.parametrize('change', ['closure', 'receipt', 'journal', 'launch'])
def test_changed_eligibility_rechecks_and_moves_original_evidence(tmp_path, clock, change):
    s = service(tmp_path)
    message = s.store.new('order' if change == 'closure' else 'answer',
                          'lead', 'builder', 'Synthetic task')
    attempt = s.attempts.open(message, 'builder', '%1', 100, '2000-01-01T00:00:00+00:00')
    if change != 'receipt':
        s.attempts.close(attempt, 'delivered')
    journal = s.runtime / 'post' / 'pending' / 'builder' / attempt.path.name
    launch = s.runtime / 'trusted' / 'builder' / 'launch.json'
    if change == 'journal':
        data = dict(seat='builder', identity=dict(pane='%1', pid=100, harness='fake', launch=attempt.launched_at),
                    at=attempt.at, since=attempt.at, payload=post.typed([message]), phase='queued',
                    record=None, shown=None, attempts=[attempt.path.name])
        journal.write_text(json.dumps(data))
    elif change == 'launch':
        launch.parent.mkdir(parents=True)
        launch.write_text(json.dumps(dict(pane='%1', pid=100, at=attempt.launched_at)))
    certify(s)
    assert attempt.path.exists()
    if change == 'closure':
        s.store.new('report', 'builder', 'lead', 'Synthetic completion', re=message.id)
    elif change == 'receipt':
        s.attempts.close(attempt, 'delivered')
    elif change == 'journal':
        data['phase'] = 'delivered'
        journal.write_text(json.dumps(data))
    else:
        launch.unlink()
    original = attempt.path.read_bytes()
    journal_bytes = journal.read_bytes() if journal.exists() else None
    retirement.due(s, idle=True)
    assert s.logs[-1][1]['attempts'] == 1
    assert retirement.retired(attempt.path, s.runtime).read_bytes() == original
    if journal_bytes is not None:
        assert retirement.retired(journal, s.runtime).read_bytes() == journal_bytes


def test_failed_pass_retains_stall_deadline_and_does_not_wait(tmp_path, clock, monkeypatch):
    s = service(tmp_path)
    wall = [1000.0]
    monkeypatch.setattr(retirement.time, 'time', lambda: wall[0])
    def failed(s, **kwargs):
        s.post_retirement_counts = dict(attempts=0, journals=0)
        s.post_retirement_observation = dict(seconds=0, read_seconds=0, phase='store read',
            candidates=None, retirable=0, blocked=False)
        raise OSError('synthetic read failure')
    monkeypatch.setattr(retirement, 'run', failed)
    for now in (0, 75, 150, 225, 300):
        clock.mono = now
        wall[0] = 1000 + now
        with pytest.raises(OSError):
            retirement.due(s, idle=True)
    assert retirement.reading(s.runtime) == 'retirement stalled: store read'
    assert len(s.logs) == 5
    assert json.loads((s.runtime / retirement.STATUS).read_text())['since'] == 1000
