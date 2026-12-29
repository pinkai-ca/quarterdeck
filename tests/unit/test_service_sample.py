"""A generated ship and a busy pass. No external program, seat records or running service needed."""

import json
import signal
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


def busy_fixture(argument, blocks):
    """Calibrate by CPU on the first pass, repeat exactly its work on the second."""
    private_local = 'synthetic-private-local'
    start = time.thread_time_ns()
    result = 0
    completed = 0
    while True:
        for number in range(2048):
            result += number & 7
        completed += 1
        used = time.thread_time_ns() - start
        if (used >= 800_000_000 if blocks is None else completed == blocks):
            assert argument != private_local
            return completed, result, used


def test_busy_pass_folded_stacks_and_two_percent_cpu_budget(svc):
    # Compare work and charge the full sampler thread, including serialization and write.
    # Also count command handling, start, tick bookkeeping and close on the main thread.
    work = []
    def duty():
        work.append(busy_fixture('synthetic-private-argument', work[0][0] if work else None))
    svc._tick = duty
    svc.tick()
    assert not hasattr(svc, 'service_sample')
    start = time.thread_time_ns()
    process = time.process_time_ns()
    assert 'sampling' in request(svc)
    sample = svc.service_sample
    svc.tick()
    sample.close()
    process_cost = time.process_time_ns() - process
    owner_cost = time.thread_time_ns() - start
    report = read(sample)
    assert report['stopped'] and report['passes'] == 1
    assert report['sampler_cpu_ns'] > 0
    assert work[0][:2] == work[1][:2]
    baseline = min(work[0][2], work[1][2])
    extra = owner_cost - work[1][2] + sample.total_cpu_ns
    # Cross-check with the process clock, charging even unrelated CPU outside the work.
    assert 0 < extra * 50 < baseline, (extra, baseline, process_cost)
    assert (process_cost - work[1][2]) * 50 < baseline, (process_cost, work, extra)
    assert 'synthetic-private' not in sample.path.read_text()
    assert str(svc.runtime.parent) not in sample.path.read_text()
    frames = report['locations']
    assert all(isinstance(line, int) and not module.startswith('/') for module, name, line in frames)
    assert all(module != 'quarterdeck/service_sample.py' or name != '_collect' for module, name, line in frames)
    paths = [[frames[index][1] for index in stack] for stack, count in report['stacks']]
    assert any('tick' in path and path[-1] == 'busy_fixture' for path in paths)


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
