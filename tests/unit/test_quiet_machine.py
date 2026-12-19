"""Generated capacity readings and real private locks. Never launch a wide suite here."""
from dataclasses import replace
from fractions import Fraction
from io import StringIO
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.testrunner import cli, headroom, layout, quiet, report, run, scratch
from tests.testrunner.quiet import GIB, SECOND
from tests.unit.test_run_slots_ordinary import root_at


def request(*options):
    return cli.parser().parse_args(['run', '--quiet-machine', *options])


@pytest.mark.parametrize('options', [
    [], ['--fast'], ['tests'], ['--whole', '--ci-layout'], ['--whole', '--jail'],
    ['--whole', '--claude-standing'], *[['--whole', '-n', str(n)] for n in (0, 1, 8, 24)],
])
def test_quiet_requires_an_unambiguous_invocation(tmp_path, options):
    with pytest.raises(layout.Refused):
        run.selection(request(*options), tmp_path)


def test_pure_selection_cannot_authorize_width(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('QD_SEAT', 'example')
    monkeypatch.setenv('TESTRUNS_QUIET_MACHINE', '1')
    args = request('--whole', '--case-timing')
    ordinary = cli.parser().parse_args(['run', '--whole'])
    assert run.selection(args, tmp_path) == run.selection(ordinary, tmp_path) == dict(
        name='whole', targets=['tests'], workers=8, slots=1)
    assert args.workers is ordinary.workers is None
    assert cli.main(['run', '--whole', '--quiet-mach'], []) == 2
    assert 'spell out' in capsys.readouterr().err


def sample(seconds=0, *, idle=8, some=0, full=0, swap=0, usage=0, **kwargs):
    counters = {(0, 'some_us'): 100 + some, (0, 'full_us'): 100 + full,
                (1, 'usage_us'): 100 + usage, (0, 'pswpout'): 99}
    ns = seconds * SECOND
    return replace(headroom.Sample(ns, 1000 + ns, (frozenset(range(32)), (1, 2)), 48 * GIB, 36 * GIB,
                                    8.0, Fraction(32), (idle * seconds * 100,) + (0,) * 31, 100, counters, (swap,),
                                    ((1, Fraction(32)),)), **kwargs)


@pytest.fixture
def readings(tmp_path, monkeypatch):
    proc, cg = tmp_path / 'proc', tmp_path / 'cgroup'
    monkeypatch.setattr(headroom, 'PROC', proc)
    monkeypatch.setattr(headroom, 'CG', cg)
    monkeypatch.setattr(headroom, 'os', SimpleNamespace(sched_getaffinity=lambda pid: set(range(1, 33)),
                                                       sysconf=lambda key: 250, getloadavg=lambda: (7, 9, 11)))

    def put(path, text):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text + '\n')

    put(proc / 'self/mountinfo', f'8 1 0:3 / {cg} rw - cgroup2 cgroup rw')
    put(proc / 'self/cgroup', '0::/parent/leaf')
    put(proc / 'meminfo', f'MemAvailable: {40 * 1024**2} kB')
    put(proc / 'stat', '\n'.join(f'cpu{i} 1 2 3 {i} 9000000 5 6' for i in range(33)))
    put(proc / 'vmstat', 'pswpin 7\npswpout 3\noom_kill 5')
    for folder in (proc / 'pressure', cg / 'parent', cg / 'parent/leaf'):
        host = folder.parent == proc
        put(folder / ('cpu' if host else 'cpu.pressure'), 'some avg10=1.0 total=56')
        put(folder / ('memory' if host else 'memory.pressure'), 'some total=12\nfull total=9')
        if not host:
            put(folder / 'memory.current', str(4 * GIB))
            put(folder / 'memory.swap.current', '0')
            put(folder / 'memory.high', str(40 * GIB) if folder.name == 'parent' else 'max')
            put(folder / 'memory.max', 'max')
            put(folder / 'memory.events', 'high 8\nmax 7\noom 3\noom_kill 0')
            put(folder / 'cpu.max', '1600000 50000' if folder.name == 'parent' else 'max 100000')
            put(folder / 'cpu.stat', 'usage_usec 100\nthrottled_usec 400')
    return proc, cg / 'parent', put


def test_units_affinity_tight_parent_and_unknowns(readings):
    proc, parent, put = readings
    value = headroom.sample()
    assert value.cpus == 32 and value.ticks_per_second == 250
    assert value.idle_ticks == tuple(range(1, 33))  # ignores CPU 0 and iowait
    assert value.available == 36 * GIB and value.host_bytes == 40 * GIB
    assert quiet.admission(value, 0) is None
    assert quiet.admission(value, 1)
    put(parent / 'cpu.max', '1599999 50000')
    assert quiet.admission(headroom.sample(), 0)
    put(parent / 'memory.max', str(38 * GIB))
    assert headroom.sample().available == 34 * GIB
    put(proc / 'meminfo', 'MemAvailable: 1 kB')
    assert headroom.sample().available == 1024
    put(proc / 'meminfo', 'MemAvailable: 12 MB')
    with pytest.raises(ValueError):
        headroom.sample()
    put(proc / 'self/cgroup', '0::/../ambiguous')
    with pytest.raises(ValueError):
        headroom.hierarchy()
    put(proc / 'vmstat', 'a' * headroom.MAX_BYTES)
    with pytest.raises(ValueError):
        headroom.read(proc / 'vmstat')


def test_exact_cpu_and_pressure_intervals():
    a = sample()
    ns, free, d = headroom.interval(a, sample(2, usage=56_000_001, some=20_000))
    assert ns == 2 * SECOND and free == 4 - Fraction(1, 2_000_000)
    assert d['some_us'] == 20_000 and d['full_us'] == d['pswpout'] == 0
    assert headroom.interval(a, sample(2, idle=4))[1] == 4
    assert quiet.admission(sample(load=8.00001), 0)
    assert quiet.admission(sample(cpus=Fraction(319, 10)), 0)
    for bad in (a, sample(1, identity=()), sample(1, full=-1), sample(1, quotas=()),
                sample(1, idle_ticks=(900, -1) + (0,) * 30)):
        with pytest.raises(ValueError):
            headroom.interval(a, bad)


def feed(monkeypatch, *items):
    stream = iter(items)

    def reading():
        value = next(stream)
        if isinstance(value, BaseException):
            raise value
        return value

    monkeypatch.setattr(headroom, 'sample', reading)
    monkeypatch.setattr(quiet, 'time', SimpleNamespace(monotonic_ns=lambda: 100 * SECOND,
                                                     time_ns=lambda: 200 * SECOND, monotonic=lambda: 0))


@pytest.mark.parametrize('bad', [
    sample(1, available=16 * GIB), sample(1, cpus=Fraction(31)), sample(1, full=1),
    sample(1, swap=1), sample(1, some=-1), sample(1, identity=()),
    sample(1, ns=3 * SECOND + 1), OSError('missing'),
])
def test_only_active_wide_stops_and_reason_latches(monkeypatch, bad):
    for wide in (True, False):
        trial = quiet.Trial(wide)
        trial.wide = wide
        feed(monkeypatch, sample(), bad, OSError('later'), sample(3))
        trial.observe('setup', boundary='prelaunch')
        assert trial.observe('pytest')
        first = trial.stop
        trial.observe('pytest', boundary='exit')
        trial.observe('cleanup', boundary='final')
        assert bool(first) == wide and trial.stop == first
        assert trial.data['first_issue']['phase'] == 'pytest'
        assert trial.data['phases']['pytest']['first_unknown']['reason'].startswith('unknown capacity')


@pytest.mark.parametrize('changes', [
    [dict(idle=3), dict(idle=3)],
    [dict(some=10_000), dict(some=20_000)],
])
def test_two_successive_observations_exclude_extra_boundaries(monkeypatch, changes):
    for last in (None, 'exit'):
        trial = quiet.Trial(True)
        trial.wide = True
        feed(monkeypatch, sample(), sample(1, **changes[0]), sample(2, **changes[1]))
        trial.observe('setup', boundary='prelaunch')
        trial.observe('pytest')
        assert trial.stop is None
        trial.observe('pytest', boundary=last)
        assert bool(trial.stop) == (last is None)


def test_setup_and_cleanup_gaps_are_separate_and_alarms_escape(monkeypatch):
    trial = quiet.Trial(True)
    trial.wide = True
    feed(monkeypatch, sample(), sample(12), sample(15, available=16 * GIB + 1), sample(24),
         run.Stop('deadline'), run.FinalizationTimeout())
    trial.observe('setup', boundary='admission')
    trial.observe('setup', boundary='prelaunch')
    trial.observe('pytest', boundary='exit')
    trial.observe('cleanup', boundary='final')
    assert trial.stop is None and trial.data['first_issue'] is None
    assert [row['max_gap_ns'] for row in trial.data['phases'].values()] == [12 * SECOND, 3 * SECOND, 9 * SECOND]
    with pytest.raises(run.Stop):
        trial.observe('pytest', boundary='exit')
    with pytest.raises(run.FinalizationTimeout):
        trial.observe('cleanup', boundary='final')


@pytest.fixture
def pool(tmp_path):
    root = root_at(tmp_path / 'pool')
    slot = layout.Slot(root)
    try:
        yield slot
    finally:
        slot.release()
        root.close()


def admit(slot):
    args = request('--whole')
    selection = run.selection(args, slot.root.path)
    trial = quiet.Trial(True)
    note = dict(verb='run')
    trial.acquire(slot, note, args, selection, 0)
    return trial, note, args, selection


def test_continuous_downgrade_and_rewritten_note(pool, monkeypatch):
    feed(monkeypatch, sample(), sample(1, available=36 * GIB - 1))
    trial, note, args, selection = admit(pool)
    assert trial.wide and args.workers == 24 and len(pool.held) == selection['slots'] == 4
    with pytest.raises(layout.Refused), layout.all_slots(pool.root):
        pytest.fail('proof overlapped')
    first = pool.fd
    result = dict(selection=selection, run=layout.new_run_id(), environment={'workers': 24})
    runner = run.Runner(args, [])
    runner.trial, runner.selection, runner.slot, runner.slot_note = trial, selection, pool, note
    argv = runner.trial_argv(result, Path('python'), Path('work'), ['tests'])
    assert argv[argv.index('-n') + 1] == '8' and result['argv'] == list(map(str, argv))
    assert not trial.wide and pool.held == [first]
    assert args.workers == result['environment']['workers'] == selection['workers'] == 8
    assert selection['slots'] == 1 and selection['quiet_machine']['requested'] == 24
    described = json.loads(os.pread(first, 4096, 0))
    assert (described['slots'], described['workers'], described['run']) == (1, 8, result['run'])
    assert 'non-signing' in report.selection_label(selection) and 'fallback' in report.selection_label(selection)
    peer = layout.Slot(pool.root)
    try:
        peer.acquire({}, count=3)
        assert peer.selected == 1
    finally:
        peer.release()


def test_proof_can_intervene_after_failed_check_even_with_zero_wait(pool, monkeypatch):
    feed(monkeypatch, sample(load=9))
    normal = pool.acquire
    def intervene(note, wait, *, deadline):
        assert not pool.held and deadline == wait == 0
        with layout.all_slots(pool.root):
            normal(note, wait, deadline=deadline)
    monkeypatch.setattr(pool, 'acquire', intervene)
    with pytest.raises(layout.Refused, match='all 4'):
        admit(pool)


def test_contended_attempt_drops_every_provisional_claim_and_never_upgrades(pool, monkeypatch):
    peer = layout.Slot(pool.root)
    layout.fcntl.flock(peer.fds[-1], layout.fcntl.LOCK_EX)
    peer.held = [peer.fds[-1]]
    normal = pool.acquire
    def release_peer(note, wait, *, deadline):
        peer.release()
        with layout.all_slots(pool.root):  # all tentative claims have actually gone
            assert deadline == 0
        normal(note, wait, deadline=deadline)
    monkeypatch.setattr(pool, 'acquire', release_peer)
    feed(monkeypatch, sample())
    try:
        trial, _, args, selection = admit(pool)
        assert not trial.wide and args.workers == 8 and len(pool.held) == selection['slots'] == 1
        assert selection['quiet_machine']['reason'] == 'four slots unavailable'
    finally:
        peer.release()


def test_busy_fallback_gets_only_the_remaining_wait_budget(pool, monkeypatch):
    with layout.all_slots(pool.root):
        clock = SimpleNamespace(now=12.75)
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            clock.now += seconds
        monkeypatch.setattr(layout, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
        args = request('--whole', '--wait', '3')
        with pytest.raises(layout.Refused, match='all 4'):
            quiet.Trial(True).acquire(pool, {}, args, {}, 10)
        assert sleeps == [0.25] and not pool.held


def test_lock_errors_are_not_contention(pool, monkeypatch):
    original = layout.fcntl.flock
    def fail_second(fd, operation):
        if fd == pool.fds[1]:
            raise OSError('lock failure')
        original(fd, operation)
    monkeypatch.setattr(layout.fcntl, 'flock', fail_second)
    with pytest.raises(OSError, match='lock failure'):
        admit(pool)
    with layout.all_slots(pool.root):
        assert not pool.held


def test_other_memory_promises_are_counted_once_across_devices(pool):
    root = pool.root
    own, peer = layout.reserve_run_id(root), layout.reserve_run_id(root)
    for index, name in enumerate((own, peer)):
        data = dict(run=name, base='/tmp', root='generated', kind='tmpfs', identity=[index, 2, 3],
                    bound_bytes=scratch.BOUND)
        fd = root.child(layout.RESULTS, name)
        try:
            layout.write_json(fd, scratch.RECORD, data)
        finally:
            os.close(fd)
    assert scratch.other_promises(root, None) == 2 * scratch.BOUND
    assert scratch.other_promises(root, own) == scratch.BOUND
    fd = root.child(layout.RESULTS, peer)
    try:
        layout.write_json(fd, scratch.RELEASE, dict(storage=scratch.record(root, peer), reason='finished'))
    finally:
        os.close(fd)
    assert scratch.other_promises(root, own) == 0
    with scratch.reservation_lock(root):
        with pytest.raises(BlockingIOError):
            scratch.other_promises(root, own)


@pytest.mark.parametrize('wide,stage,immediate', [
    (True, 'pytest', False), (True, 'pytest', True), (True, 'setup', False), (False, 'pytest', False),
])
def test_actual_supervision_only_stops_wide_pytest(monkeypatch, wide, stage, immediate):
    """A controlled process handle exercises the runner loop, never a real child."""
    runner = run.Runner(request('--whole'), [])
    runner.trial = quiet.Trial(wide)
    runner.trial.wide = wide
    runner.console = StringIO()
    runner.state = {}
    runner.survivors = 0
    runner.root = runner.scratch_fd = runner.run = runner.lock = None
    events = []
    process = SimpleNamespace(pid=123, returncode=0, wait=lambda: events.append('wait'))
    def start(*args, **kwargs):
        apply = kwargs['preexec_fn']
        expected = quiet.priority if wide else run.resources.apply_memory
        if stage == 'setup':
            assert apply is None
        else:
            assert apply.func is expected
        return process
    ended = iter([True, True] if immediate else [False, True, True])
    monkeypatch.setattr(run, 'subprocess', SimpleNamespace(Popen=start, DEVNULL=None, STDOUT=None))
    monkeypatch.setattr(run, 'os', SimpleNamespace(pidfd_open=lambda pid: 9, close=lambda fd: None))
    monkeypatch.setattr(run, 'time', SimpleNamespace(sleep=lambda seconds: None))
    monkeypatch.setattr(run.procs, 'start_time', lambda pid: 0)
    monkeypatch.setattr(run, 'write_json', lambda *args: None)
    monkeypatch.setattr(run.clean, 'record', lambda *args: None)
    monkeypatch.setattr(runner, 'ended', lambda *args: next(ended))
    monkeypatch.setattr(runner, 'stop_group', lambda *args: events.append('stop'))
    monkeypatch.setattr(runner, 'sweep', lambda *args: events.append('sweep') or 0)
    feed(monkeypatch, sample(1, available=16 * GIB), sample(2))
    def execute():
        return runner.execute(['generated'], env={}, cwd=None, title=stage)
    if wide and stage == 'pytest' and not immediate:
        with pytest.raises(run.Stop, match='reserve'):
            execute()
        assert events == ['stop', 'sweep', 'wait']
    else:
        assert execute() == 0
        assert events == ['sweep', 'wait']
    assert bool(runner.trial.stop) == (wide and stage == 'pytest')


def test_unsafe_pair_does_not_change_ordinary_run_or_qualify_as_evidence(monkeypatch):
    feed(monkeypatch, sample(1), OSError('missing cleanup reading'))
    trial = quiet.Trial(False)
    trial.observe('pytest', boundary='exit')
    result = dict(outcome=dict(status='passed', wrapper_exit=0, pytest_exit=0, group_survivors_stopped=0),
                  evidence=dict(complete=True, timing=dict(cases=dict(identity_check=dict(complete=True, workers=8)))),
                  selection=dict(workers=8), cleanup=dict(outcome='complete'))
    trial.finish(result)
    assert not trial.data['eligible'] and not trial.stop
    assert result['outcome']['status'] == 'passed' and result['outcome']['wrapper_exit'] == 0


@pytest.mark.parametrize('wide', [True, False])
def test_successful_arms_have_evidence_through_cleanup(pool, monkeypatch, wide):
    feed(monkeypatch, sample(), sample(1), sample(2), sample(4), sample(6))
    args = request('--whole', '--case-timing') if wide else cli.parser().parse_args(
        ['run', '--whole', '-n', '8', '--case-timing'])
    runner = run.Runner(args, [])
    runner.selection = run.selection(args, pool.root.path)
    runner.trial, runner.slot, runner.slot_note = quiet.Trial(wide), pool, dict(verb='run')
    runner.trial.acquire(pool, runner.slot_note, args, runner.selection, 0)
    expected = 24 if wide else 8
    result = dict(run=layout.new_run_id(), selection=runner.selection, environment=dict(workers=args.workers),
                  outcome=dict(status='passed', wrapper_exit=0, pytest_exit=0, group_survivors_stopped=0),
                  evidence=dict(complete=True, timing=dict(cases=dict(identity_check=dict(complete=True, workers=expected)))),
                  cleanup=dict(outcome='complete'))
    argv = runner.trial_argv(result, Path('python'), Path('work'), ['tests'])
    assert result['argv'] == list(map(str, argv))
    assert int(argv[argv.index('-n') + 1]) == expected == result['environment']['workers']
    assert len(pool.held) == (4 if wide else 1)
    runner.trial.observe('pytest', boundary='exit')
    runner.trial.observe('cleanup', boundary='before_retirement')
    runner.trial.finish(result)
    assert runner.trial.data['eligible']
    assert runner.trial.data['phases']['cleanup']['final']['at'][1] == 6 * SECOND


def test_second_contender_cannot_widen_or_displace_owner(pool, monkeypatch):
    feed(monkeypatch, sample())
    admit(pool)
    other = layout.Slot(pool.root)
    try:
        with pytest.raises(layout.Refused, match='all 4'):
            admit(other)
        assert len(pool.held) == 4 and not other.held
    finally:
        other.release()


def test_pressure_boundaries_and_growth():
    for key in ('high', 'max', 'oom', 'oom_kill', 'full_us', 'pswpin', 'pswpout', 'swap_growth_bytes'):
        assert quiet.pressure({key: 0}) is None
        assert key in quiet.pressure({key: 1})
    assert quiet.pressure({'some_us': 1, 'usage_us': 100}) is None


def test_setup_failure_releases_all_four_slots(monkeypatch, tmp_path):
    (tmp_path / 'tests').mkdir()
    target = SimpleNamespace(top=tmp_path, project=tmp_path, branch='example', main_checkout=False, head='generated')
    root = root_at(tmp_path / 'scratch')
    monkeypatch.setattr(run.gitops, 'resolve', lambda path: target)
    monkeypatch.setattr(run.gitops, 'dirty', lambda path: [])
    monkeypatch.setattr(run.socket_paths, 'preflight', lambda *args, **kwargs: None)
    monkeypatch.setattr(run, 'Root', lambda path: root)
    monkeypatch.setattr(run, 'signal', SimpleNamespace(
        SIGINT=2, SIGTERM=15, SIGHUP=1, SIGALRM=14, ITIMER_REAL=0,
        getsignal=lambda number: None, getitimer=lambda timer: (0, 0),
        signal=lambda *args: None, setitimer=lambda *args: None))
    monkeypatch.setattr(run.resources, 'apply_open_files', lambda: {})
    def refuse(*args):
        with pytest.raises(layout.Refused), layout.all_slots(root):
            pytest.fail('setup failed to hold all slots')
        raise layout.Refused('synthetic setup refusal')
    monkeypatch.setattr(run.clean, 'recover', refuse)
    feed(monkeypatch, sample())
    with pytest.raises(layout.Refused, match='synthetic setup refusal'):
        run.Runner(request('--whole'), []).main()
    check = root_at(root.path)
    try:
        with layout.all_slots(check):
            pass
    finally:
        check.close()


@pytest.mark.parametrize('timed_out,signalled,status', [
    (False, None, 'incomplete'), (True, None, 'timeout'), (False, 15, 'interrupted'),
])
def test_exit_race_survives_all_receipts_and_cleanup(tmp_path, monkeypatch, timed_out, signalled, status):
    runner = run.Runner(request('--whole'), [])
    runner.trial = quiet.Trial(True)
    runner.trial.wide = True
    feed(monkeypatch, sample(1, full=0), sample(2, full=1), sample(4, full=1), sample(5, full=1))
    runner.trial.observe('setup', boundary='prelaunch')
    runner.trial.observe('pytest', boundary='exit')
    runner.signal, runner.timed_out = signalled, timed_out
    runner.run, runner.state, runner.survivors = 'generated', {}, 0
    runner.console = StringIO()
    (tmp_path / 'console.txt').write_text('')
    runner.disk_before = runner.io_before = runner.lock = runner.scratch_fd = None
    root = SimpleNamespace(project=tmp_path, path=tmp_path)
    target = SimpleNamespace(head='generated', tree='generated')
    receipts = []
    monkeypatch.setattr(run, 'os', SimpleNamespace(close=lambda fd: None))
    monkeypatch.setattr(runner, 'changed_git_files', lambda: None)
    monkeypatch.setattr(run.evidence, 'analyse', lambda *a, **kw: dict(
        complete=True, expected=1, counts={'failed': 0, 'error': 0}, failures=[], causes=[]))
    monkeypatch.setattr(run.report, 'write_failures', lambda *a: [])
    monkeypatch.setattr(run.report, 'write', lambda fd, result, *a: receipts.append(json.loads(json.dumps(result))))
    monkeypatch.setattr(run.clean, 'retire_run', lambda *a: dict(outcome='complete'))
    monkeypatch.setattr(run.clean, 'discard_records', lambda root, name, state, cleanup: cleanup)
    monkeypatch.setattr(run.socket_roots, 'sweep', lambda: {})
    monkeypatch.setattr(run.storage, 'writes_since', lambda *a: {})
    result = dict(capacity_trial=runner.trial.data)
    assert runner.finalize(root, target, None, tmp_path, tmp_path, result, None, None, 0, None) == run.EXIT[status]
    assert len(receipts) == 3
    for receipt in receipts:
        assert receipt['outcome']['status'] == status
        assert receipt['outcome']['note'] == 'new memory pressure: full_us'
        assert not receipt['evidence']['complete'] and not receipt['capacity_trial']['eligible']
    assert receipts[0]['cleanup']['outcome'] == 'pending'
    assert receipts[-1]['cleanup']['outcome'] == 'complete'
    assert 'final' in receipts[-1]['capacity_trial']['phases']['cleanup']
