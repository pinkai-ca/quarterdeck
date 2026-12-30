"""A generated ship and a busy pass. No external program, seat records or running service needed."""

import json
import signal
import threading
from types import SimpleNamespace
import time

import pytest

from quarterdeck import cli, durable, request_queue, service_sample, ship
from quarterdeck.service import Service


REVISION = 'a' * 40
DECLARATION = """[ship]
name = "example"
code = "checkout"
operator = "operator"
[pools.test]
provider = "openai"
[sessions.bridge]
title = "Test"
[sessions.office]
title = "Office"
human = true
""" + ''.join(f"""[seats.{name}]
session = "{session}"
role = "{role}"
harness = "codex"
pool = "test"
model = "synthetic-1"
""" for name, session, role in (('sentry', 'bridge', 'systems'), ('first', 'bridge', 'first-officer'),
                                ('builder', 'bridge', 'engineering'), ('person', 'office', 'systems')))


@pytest.fixture
def svc(tmp_path, synthetic_disk_room):
    (tmp_path / 'ship.toml').write_text(DECLARATION)
    instance = Service(ship.load(tmp_path), SimpleNamespace(clients_attached=lambda _: False))
    instance.framework_commit = REVISION
    try:
        yield instance
    finally:
        if sample := getattr(instance, 'service_sample', None):
            sample.close()
        if lock := getattr(instance, 'lock', None):
            lock.close()
        instance.ledger.close()


def request(svc, seconds=300, caller='sentry', **extra):
    return svc.answer(dict(kind='service-sample', caller=caller, seconds=seconds, **extra))


def read(sample):
    assert not sample.thread.is_alive()
    report = json.loads(sample.path.read_text())
    assert report['revision'] == REVISION
    assert 0 <= report['sampler_cpu_ns'] <= sample.total_cpu_ns
    assert report['samples'] == sum(count for stack, count in report['stacks'])
    assert report['samples'] <= report['seconds'] * report['hz']
    assert 0 < report['hz'] <= 100
    assert len({tuple(stack) for stack, count in report['stacks']}) == len(report['stacks'])
    assert all(0 < len(stack) <= service_sample.DEPTH and count > 0 for stack, count in report['stacks'])
    return report


def test_command_and_ordinary_queue_recheck_role_and_duration(svc, monkeypatch):
    parser = cli.build_parser()
    assert parser.parse_args(['service']).sample is None
    for args in (['--sample', '1.5'], ['--sample', '2', '--settle-delivery'], ['--settle-barrier', '--sample', '1']):
        with pytest.raises(SystemExit):
            parser.parse_args(['service', *args])
    monkeypatch.setattr(cli, 'load_ship', lambda args: svc.ship)
    filed = []
    def enqueue(runtime, kind, **data):
        assert runtime == svc.runtime
        assert kind == 'service-sample' and data['caller'] == 'first'
        filed.append(request_queue.enqueue(runtime, kind, data, name=f'fixture-{len(filed)}'))
        return 'filed'
    monkeypatch.setattr(cli.service, 'request', enqueue)
    command = parser.parse_args(['service', '--sample', '300'])
    for caller in ('builder', 'person', 'absent', ''):
        monkeypatch.setenv('QD_SEAT', caller)
        with pytest.raises(cli.ShipError, match='refused'):
            command.run(command)
        assert request(svc, caller=caller).startswith('refused')
    monkeypatch.setenv('QD_SEAT', 'first')
    for seconds in (0, -1, 301):
        with pytest.raises(cli.ShipError, match='1 to 300'):
            command.run(parser.parse_args(['service', '--sample', str(seconds)]))
    for seconds in (0, -1, 301, True, None, '1', 2.0):
        assert '1 to 300' in request(svc, seconds)
    svc.framework_commit = None
    assert 'revision' in request(svc)
    svc.framework_commit = REVISION
    assert filed == [] and not hasattr(svc, 'service_sample')
    assert command.run(command) == 'filed'
    svc.requests()
    sample = svc.service_sample
    assert sample.seconds == 300
    assert str(sample.path) in filed[0].with_suffix('.done').read_text()
    assert sample.path.parent == svc.runtime / 'evidence' / 'service-samples'
    assert 'already in progress' in request(svc)
    assert command.run(command) == 'filed'
    sample.close()
    svc._tick = svc.requests
    svc.tick()
    assert 'before the previous' in filed[1].with_suffix('.done').read_text()
    assert svc.service_sample is None
    assert 'sampling' in request(svc)
    assert svc.service_sample.path != sample.path


def test_expiry_needs_no_pass_or_later_request(svc):
    assert 'sampling' in request(svc, 1)
    sample = svc.service_sample
    sample.thread.join(timeout=10)
    data = read(sample)
    assert not data['stopped'] and data['elapsed_ns'] >= 1_000_000_000
    assert data['passes'] == 0 and data['samples'] > 0
    assert data['seconds'] == 1


def test_service_unwind_publishes_once_after_completed_pass(svc, monkeypatch):
    monkeypatch.setattr(svc, 'clean_server_environment', lambda: None)
    monkeypatch.setattr(svc, 'seed_credential_watch', lambda: None)
    monkeypatch.setattr(svc, 'watch_credentials', lambda event: None)
    def tick():
        assert 'sampling' in request(svc)
        assert not svc.service_sample.path.exists()
        svc._tick = lambda: None
        Service.tick(svc)
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)  # call the installed handler in this fixture only
    svc.tick = tick
    with pytest.raises(SystemExit) as stopped:
        svc.run()
    assert stopped.value.code == 0
    sample = svc.service_sample
    data = read(sample)
    assert data['stopped'] and data['passes'] == 1
    assert list(sample.path.parent.iterdir()) == [sample.path]


def test_failed_write_is_private_and_releases_slot(svc, monkeypatch):
    def fail(path, text):
        raise OSError('synthetic-private-fault')
    with monkeypatch.context() as patch:
        patch.setattr(durable, 'replace_file', fail)
        assert 'sampling' in request(svc)
        sample = svc.service_sample
        sample.close()
    assert not sample.path.exists() and not sample.thread.is_alive()
    log = svc.log_path.read_text()
    assert 'sample unavailable' in log and 'synthetic-private-fault' not in log
    assert 'sampling' in request(svc)


NUMBERS_PER_BLOCK = 2 ** 21


def busy_fixture(argument, blocks, gates=None):
    """Measure arithmetic and the test's lock operations separately on the owner."""
    private_local = 'synthetic-private-local'
    used = sync_cpu = result = 0
    for _ in range(blocks):
        start = time.thread_time_ns()
        for number in range(NUMBERS_PER_BLOCK):
            result += number & 7
        used += time.thread_time_ns() - start
        if gates is not None:
            # Primitive locks keep this frame innermost during the real stack walk.
            start = time.thread_time_ns()
            ready, captured = gates
            ready.release()
            if not captured.acquire(timeout=10):
                pytest.fail('sampler did not observe the busy pass')
            sync_cpu += time.thread_time_ns() - start
    assert argument != private_local
    return result, used, sync_cpu


def test_busy_pass_folded_stacks_and_two_percent_cpu_budget(svc, monkeypatch):
    # Model the original 800 ms pass at 20 Hz. A slow or descheduled owner must
    # not cause more samples of the same work. Only the cadence clock is virtual.
    blocks = 16
    assert blocks * service_sample.PERIOD_NS == 800_000_000
    ready, captured = threading.Lock(), threading.Lock()
    ready.acquire()
    captured.acquire()
    observed = sampler_sync = 0
    real_stack = service_sample._stack

    def observe(ident, locations, modules):
        nonlocal observed, sampler_sync
        # Exclude only this test's handshake, leaving the entire real walk charged.
        waiting = time.thread_time_ns()
        if not ready.acquire(timeout=10):
            raise RuntimeError('busy pass did not reach the next block')
        walking = time.thread_time_ns()
        result = real_stack(ident, locations, modules)
        signaling = time.thread_time_ns()
        observed += 1
        captured.release()
        sampler_sync += (walking - waiting) + (time.thread_time_ns() - signaling)
        return result

    # Each capture makes the next one due. Hold time at the last observation
    # until close wakes the collector. Timeouts only guard against a deadlock.
    def now():
        return min(observed, blocks - 1) * service_sample.PERIOD_NS

    monkeypatch.setattr(service_sample, 'time', SimpleNamespace(
        monotonic_ns=now, thread_time_ns=time.thread_time_ns))
    monkeypatch.setattr(service_sample, '_stack', observe)
    work = []

    def duty():
        gates = (ready, captured) if work else None
        work.append(busy_fixture('synthetic-private-argument', blocks, gates))

    svc._tick = duty
    svc.tick()
    assert not hasattr(svc, 'service_sample')
    start = time.thread_time_ns()
    assert 'sampling' in request(svc)
    sample = svc.service_sample
    svc.tick()
    assert sample.close()
    owner_cost = time.thread_time_ns() - start
    report = read(sample)
    assert report['stopped'] and report['passes'] == 1
    assert report['samples'] == observed == blocks
    assert 0 <= sampler_sync < report['sampler_cpu_ns'] <= sample.total_cpu_ns
    (plain_result, plain_cpu, plain_sync), (sampled_result, sampled_cpu, owner_sync) = work
    assert plain_sync == 0 and owner_sync >= 0
    assert plain_result == sampled_result == blocks * (NUMBERS_PER_BLOCK // 8) * sum(range(8))
    # Include dispatch, start, tick bookkeeping and close on the owner, and
    # aggregation, encoding and publication on the sampler. No other threads.
    baseline = min(plain_cpu, sampled_cpu)
    owner_extra = owner_cost - sampled_cpu - owner_sync
    sampler_extra = sample.total_cpu_ns - sampler_sync
    assert owner_extra > 0 and sampler_extra > 0
    extra = owner_extra + sampler_extra
    assert 0 < extra * 50 < baseline, (owner_extra, sampler_extra, baseline, observed, owner_sync, sampler_sync)
    assert 'synthetic-private' not in sample.path.read_text()
    assert str(svc.runtime.parent) not in sample.path.read_text()
    frames = report['locations']
    assert all(isinstance(line, int) and not module.startswith('/') for module, name, line in frames)
    assert all(module != 'quarterdeck/service_sample.py' or name != '_collect' for module, name, line in frames)
    paths = [[frames[index][1] for index in stack] for stack, count in report['stacks']]
    assert all('tick' in path and path[-1] == 'busy_fixture' for path in paths)
    assert any(count > 1 for _, count in report['stacks'])


def test_fixed_rate_folds_identical_stacks_and_skips_lost_time(tmp_path, monkeypatch):
    # Advance the sampler alone. No real wait, timer substitution in the service or wall threshold.
    clock = [0]
    def wait(seconds):
        clock[0] += round(seconds * 1e9)
    attempts = []
    def stack(ident, locations, modules):
        attempts.append(clock[0])
        if len(attempts) == 1:
            clock[0] += 4 * service_sample.PERIOD_NS
        return (locations.setdefault(('other', 'work', 10), 0),), True
    monkeypatch.setattr(service_sample, 'time', SimpleNamespace(
        monotonic_ns=lambda: clock[0], thread_time_ns=time.thread_time_ns))
    monkeypatch.setattr(service_sample, '_stack', stack)
    sample = service_sample.Sample(tmp_path / 'result.json', REVISION, 300)
    monkeypatch.setattr(sample.stop, 'wait', wait)
    sample._run()
    report = read(sample)
    assert attempts[0] == 0 and attempts[-1] < sample.deadline == 300_000_000_000
    assert min(b - a for a, b in zip(attempts, attempts[1:])) >= 10_000_000
    assert report['samples'] == report['truncated'] == 300 * service_sample.HZ - 3
    assert report['stacks'] == [[[0], report['samples']]]
    assert report['locations'] == [['other', 'work', 10]]
