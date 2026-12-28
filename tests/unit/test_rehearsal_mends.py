"""The rehearsal's corrections, each on its own: the root is swept only by its owner and never after a refused start;
a cut run's private servers are ended through their own sockets only once proved its own; live turns pass one gate
(the actual launch, then the preflight at use and the one claim, then each paid input) under a hard cap; the pool is
read and alarmed only after a real live start; Codex's live part starts its seat once and keeps no order data; and an
observation without whole evidence on both versions is 'unknown'. Generated stand-ins and private tmux servers only:
no program runs and no account is used.
"""

import fcntl
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from quarterdeck import release_rehearsal as rr
from quarterdeck.harness import codex_rehearsal as cr, rehearsal_jail
from .test_release_rehearsal import CODE, KEY, StandIn, root_of, run, ship, stand_in_invoke  # noqa: F401


@pytest.fixture(autouse=True)
def quiet_sweep(monkeypatch):
    monkeypatch.setattr(rr, 'sweep_hold', lambda now=None, **_: None)


def plant(root: Path, name: str) -> Path:
    place = root / name
    (place / 'home').mkdir(parents=True)
    (place / 'home' / 'generated').write_text('generated')
    return place


# -- 1. the root is swept only by its owner --------------------------------------------------------------------------

def test_a_refused_second_rehearsal_removes_nothing_of_the_running_one(ship, tmp_path):
    root = rr.disposable_root(tmp_path / 'tmp')
    running = plant(root, f'{rr.STARTUP_PREFIX}running-000000')
    fd = os.open(root / '.lock', os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the first rehearsal holds its root
    try:
        result = run(ship, tmp_path)
    finally:
        os.close(fd)
    assert 'another rehearsal owns' in result.held
    assert (running / 'home' / 'generated').is_file(), 'nothing of the running rehearsal is removed'
    assert result.cleanup.get('after') is None, 'no sweep after a refusal'


def test_the_final_sweep_runs_while_the_lock_is_still_held(ship, tmp_path, monkeypatch):
    held = []
    real = rr.sweep

    def sweep(root):
        probe = os.open(root / '.lock', os.O_RDWR)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append(False)
        except BlockingIOError:
            held.append(True)
        finally:
            os.close(probe)
        return real(root)
    monkeypatch.setattr(rr, 'sweep', sweep)
    run(ship, tmp_path)
    assert held == [True, True], 'the start and the final sweep both run under the lock'


# -- 3. a cut run's private servers, ended through their own sockets once proved its own -----------------------------

def tmux(socket, *words):
    env = {key: value for key, value in os.environ.items() if key not in ('TMUX', 'TMUX_PANE')}
    return subprocess.run(['tmux', '-S', str(socket), '-f', '/dev/null', *words], capture_output=True, text=True,
                          env=env, timeout=10)


@pytest.fixture
def abandoned(tmp_path):
    """A disposable a cut left, with a private tmux server still running on a socket inside it."""
    root = rr.disposable_root(Path('/tmp') / f'qd-w-{os.getpid()}')
    place = plant(root, f'{rr.STARTUP_PREFIX}cut-{os.getpid():06x}')
    (place / 't').mkdir(mode=0o700)
    socket = place / 't' / 's'
    assert tmux(socket, 'new-session', '-d', 'sleep 600').returncode == 0
    pid = int(tmux(socket, 'display-message', '-p', '#{pid}').stdout)
    yield root, place, socket, pid
    tmux(socket, 'kill-server')
    subprocess.run(['rm', '-rf', str(root)])


def test_a_recorded_server_is_ended_through_its_own_socket_and_its_disposable_removed(abandoned):
    root, place, socket, pid = abandoned
    rr.Servers(root, place).started(str(socket), pid)
    [found] = rr.sweep(root)
    assert found['removed'] is True and not os.path.lexists(place)
    assert rr._start_time(pid) is None, 'the server ended'
    assert not (root / rr.SERVERS).exists(), 'its record went with it'


def test_an_unrecorded_server_socket_keeps_the_disposable_whole(abandoned):
    root, place, socket, pid = abandoned
    [found] = rr.sweep(root)
    assert found['removed'] is False and 'never recorded' in found['retained']
    assert place.is_dir() and rr._start_time(pid) is not None, 'nothing ended, nothing removed'


def test_a_server_that_answers_as_another_process_keeps_the_disposable_whole(abandoned):
    root, place, socket, pid = abandoned
    rr.Servers(root, place).started(str(socket), os.getpid())  # recorded as some other process
    [found] = rr.sweep(root)
    assert found['removed'] is False and 'not the one the rehearsal recorded' in found['retained']
    assert rr._start_time(pid) is not None


def test_an_unreadable_server_record_keeps_the_disposable_whole(abandoned):
    root, place, socket, pid = abandoned
    (root / rr.SERVERS).mkdir(mode=0o700)
    (root / rr.SERVERS / f'{place.name}.json').write_text('not json')
    [found] = rr.sweep(root)
    assert found['removed'] is False and 'cannot be read' in found['retained']


# -- the live gate: the actual launch, the preflight at use, the one claim, each paid input --------------------------

def gate_for(ship, tmp_path, *, pool=('valid', 'valid')):
    origin, candidate, baseline = ship
    result = rr.Result('generated-run', 'codex', True)
    adapter = StandIn(pool=pool)
    bundle = SimpleNamespace(digest=candidate)
    gate = rr.LiveGate(origin, adapter, result, bundle, None)
    gate.bind('candidate', bundle)
    return gate, result, adapter, origin, bundle


def test_no_paid_input_before_the_launch_is_admitted_and_claimed(ship, tmp_path):
    gate, result, adapter, origin, bundle = gate_for(ship, tmp_path)
    with pytest.raises(rr.Refused, match='before the live part is admitted'):
        gate.take('tool')
    with pytest.raises(rr.Refused, match='not shown to be the bound bundle'):
        gate.admit(['f' * 64])
    assert adapter.pool_reads == 0 and not (origin.runtime / rr.EVIDENCE / 'codex' / 'attempts').exists(), (
        'a launch that is not the bound bundle reads no pool and claims nothing')
    gate.admit([bundle.digest])
    assert (origin.runtime / rr.EVIDENCE / 'codex' / 'attempts' / f'{bundle.digest}.{KEY}.json').is_file()
    gate.take('tool')
    assert result.paid_turns == 1


def test_the_cap_is_four_turns_one_of_each_kind_per_version_failures_included(ship, tmp_path):
    gate, result, adapter, origin, bundle = gate_for(ship, tmp_path, pool=('valid', 'valid'))
    gate.admit([bundle.digest])
    gate.take('tool')
    with pytest.raises(rr.Refused, match='one tool turn per version'):
        gate.take('tool')
    gate.take('plain')
    other = SimpleNamespace(digest=ship[2])
    gate.bind('baseline', other)
    gate.admit([other.digest])
    gate.take('plain')
    gate.take('tool')
    assert result.paid_turns == 4
    gate.bind('third', other)
    gate.admitted = True
    with pytest.raises(rr.Refused, match='4 paid turns are spent'):
        gate.take('plain')
    with pytest.raises(rr.Refused, match='no paid turn of kind'):
        gate.take('another')


def test_the_preflight_is_read_at_each_use_and_a_signed_out_pool_holds_before_the_claim(ship, tmp_path):
    gate, result, adapter, origin, bundle = gate_for(ship, tmp_path, pool=('expired',))
    with pytest.raises(rr.Refused, match='pool reads expired'):
        gate.admit([bundle.digest])
    assert not (origin.runtime / rr.EVIDENCE / 'codex' / 'attempts').exists(), 'a hold spends no attempt'
    assert result.pool == dict(before='expired', at_use=dict(candidate='expired'))


def test_a_run_held_before_any_live_start_reads_no_pool_and_alarms_no_one(ship, tmp_path):
    adapter = StandIn(fail='startup', pool=('expired', 'expired', 'expired'))
    result = run(ship, tmp_path, adapter=adapter, live=True, invoke=stand_in_invoke())
    assert 'account-free grid' in result.held
    assert adapter.pool_reads == 0 and adapter.alarms == [] and 'after' not in result.pool


def test_live_turns_wait_for_both_account_free_grids_to_pass_whole(ship, tmp_path):
    class Partial(StandIn):
        def startup(self, bundle, sample, place, *, tracked, sockets, servers=None):
            found = super().startup(bundle, sample, place, tracked=tracked, sockets=sockets)
            return dict(found, ran=['other']) if bundle.version == '0.166.0' else found
    invoke = stand_in_invoke()
    result = run(ship, tmp_path, adapter=Partial(), live=True, invoke=invoke)
    assert 'baseline account-free grid did not show the bound bundle' in result.held
    assert invoke.calls == [] and result.paid_turns == 0


def test_the_baseline_is_never_run_when_the_candidate_never_started(ship, tmp_path):
    invoke = stand_in_invoke(fail='invoke')
    result = run(ship, tmp_path, live=True, invoke=invoke)
    assert len(invoke.calls) == 1 and 'never started' in result.versions['baseline']['live']['held']


# -- 2 and 4. Codex's live part: one start, the gate before the paste, no order data ---------------------------------

class Seat:
    """A seat whose program the probe alone starts."""
    def __init__(self, events):
        self.events, self.is_up, self.ship = events, False, SimpleNamespace(runtime=Path('/generated'))
        self.harness = SimpleNamespace(read=lambda record: (None, None))

    def up(self, resume=False):
        self.events.append('start')
        self.is_up = True

    def launched(self):
        return SimpleNamespace(version='0.177.1', answered=[], when=None) if self.is_up else None

    def record(self):
        return None

    def pane(self):
        return SimpleNamespace(width=80)


class Gate:
    def __init__(self, events):
        self.events, self.claimed, self.admitted = events, False, False

    def admit(self, ran):
        self.events.append(('admit', tuple(ran)))
        self.claimed = self.admitted = True

    def take(self, kind):
        if not self.admitted:
            raise rr.Refused('no paid input before the live part is admitted and its attempt claimed')
        self.events.append(('take', kind))


@pytest.fixture
def live_stage(monkeypatch):
    """Codex's live part around stand-ins: the probe starts the seat and reports its stage before its paste."""
    from contextlib import contextmanager
    from quarterdeck import check, disposable_lease, first_install, seat as seatmod, ship as shipmod
    events = []
    seat = Seat(events)
    order = SimpleNamespace(id='generated-order', body='generated body', subject='generated')

    def probe(ship, seat, orders, *, observe=None, **kwargs):
        seat.up()
        observe('composer-wait', [])
        observe('delivery', [])
        orders.append(order)
        events.append('paste tool')
        return [SimpleNamespace(reason='paste', passed=True)]

    @contextmanager
    def temporary(*args, **kwargs):
        yield seat
    monkeypatch.setattr(check, 'probe', probe)
    monkeypatch.setattr(check, 'ready_for_probe', lambda seat, door: True)
    monkeypatch.setattr(check, 'check_pool', lambda copied, selected: (SimpleNamespace(name='generated'), None))
    monkeypatch.setattr(seatmod, 'temporary_seat', temporary)
    monkeypatch.setattr(disposable_lease, 'refusal', lambda copied: None)
    monkeypatch.setattr(first_install, 'check_seat_names', lambda program, run: ['check-generated'])
    pin = SimpleNamespace(sha256='d' * 64)
    monkeypatch.setattr(shipmod, 'program_adapter',
                        lambda copied, native: SimpleNamespace(program_pin=pin, version=lambda: '0.177.1'))
    monkeypatch.setattr(cr.rehearsal, 'ran', lambda tracked, pattern: ['d' * 64])
    monkeypatch.setattr(cr, '_turns', lambda seat: 0)
    monkeypatch.setattr(cr, '_ended', lambda seat, before: True)

    def deliver(seat, orders, body, subject):
        events.append('paste plain')
        orders.append(order)
        return order, True, 'delivered'
    monkeypatch.setattr(cr, '_deliver', deliver)
    import quarterdeck.door as doormod
    monkeypatch.setattr(doormod, 'Door', lambda seat: SimpleNamespace(screen=lambda: None))
    spec = SimpleNamespace(pools=('generated',), for_pool=lambda name: SimpleNamespace(
        harness='codex', model='generated', effort='high', sandbox=None, model_mode=None, effort_mode=None))
    copied = SimpleNamespace(seats={'generated': spec}, workspace=Path('/generated'))
    tmux = SimpleNamespace(socket='/generated/socket', server_pid=lambda: None)
    bundle = SimpleNamespace(digest='d' * 64, version='0.177.1')
    return events, copied, tmux, bundle, Gate(events)


def test_the_live_part_starts_its_seat_once_and_passes_the_gate_before_any_paste(live_stage):
    events, copied, tmux, bundle, gate = live_stage
    reading, cases = {'paid_turns': 0}, {}
    cr._exercise(copied, tmux, {'QD_TMUX_SOCKET': tmux.socket}, bundle, reading, cases, {}, 1.0, gate)
    assert events == ['start', ('admit', ('d' * 64,)), ('take', 'tool'), 'paste tool', ('take', 'plain'),
                      'paste plain'], 'one start; the launch read and the attempt claimed before any paid input'
    assert events.count('start') == 1


def test_no_order_data_is_kept_in_the_live_reading(live_stage):
    events, copied, tmux, bundle, gate = live_stage
    reading, cases = {'paid_turns': 0}, {}
    cr._exercise(copied, tmux, {'QD_TMUX_SOCKET': tmux.socket}, bundle, reading, cases, {}, 1.0, gate)
    assert 'order' not in reading['plain'] and 'order' not in reading['tool']
    assert 'generated body' not in json.dumps(reading, default=str)


def test_a_refused_gate_types_nothing(live_stage):
    events, copied, tmux, bundle, gate = live_stage

    def refuse(ran):
        raise rr.Refused('live turns hold: the pool reads expired')
    gate.admit = refuse
    reading, cases = {'paid_turns': 0}, {}
    cr._exercise(copied, tmux, {'QD_TMUX_SOCKET': tmux.socket}, bundle, reading, cases, {}, 1.0, gate)
    assert 'paste tool' not in events and 'paste plain' not in events
    assert reading['held'] == 'live turns hold: the pool reads expired' and reading['plain'] == {}


# -- 5. no 'shared' from missing or partial evidence ----------------------------------------------------------------

def start(setting='default', verdict='passed', ran_matches=True, kind='framed'):
    return dict(setting=setting, verdict=verdict, ran_matches=ran_matches, left={}, sample=dict(label='fixed-80'),
                screen=dict(kind=kind, box='empty', footer=dict(count=1, rows=[dict(cls='status')], status='s')))


def whole():
    return dict(startup=[start(setting.name) for setting in cr.SETTINGS if setting.prerequisite is None],
                live=dict(ran_matches=True, record=dict(), tool_turns_matched=1, plain=dict(typed=True, ended=True),
                          tool=dict(typed=True)))


def test_whole_evidence_on_both_versions_leaves_every_observation_to_its_reading():
    assert cr.incomplete(dict(candidate=whole(), baseline=whole())) == {}


@pytest.mark.parametrize(('change', 'names'), [
    (lambda v: v['startup'][0].update(verdict='not-reached'), ('framing', 'long-path-status-wrap')),
    (lambda v: v['startup'][0].update(ran_matches=None), ('framing', 'long-path-status-wrap')),
    (lambda v: v['live'].update(ran_matches=False), cr.LIVE_OBSERVED),
    (lambda v: v['live'].update(held='generated hold'), cr.LIVE_OBSERVED),
    (lambda v: v['live']['plain'].update(ended=False), cr.LIVE_OBSERVED),
    (lambda v: v.pop('live'), cr.LIVE_OBSERVED),
], ids=['a failed sample', 'a sample not read from the process', 'another bundle ran', 'a held live part',
        'a turn that never ended', 'no live part'])
def test_partial_evidence_makes_its_observations_unknown(change, names):
    partial = whole()
    change(partial)
    found = cr.incomplete(dict(candidate=whole(), baseline=partial))
    assert set(names) <= set(found) and all('baseline' in found[name] for name in names)


def test_placeholders_from_turns_that_never_happened_never_compare_as_shared():
    empty = dict(startup=whole()['startup'], live=dict(ran_matches=None, record=dict()))
    observed = {side: cr.observations(dict(empty)) for side in ('candidate', 'baseline')}
    compared = rr.compare(observed, cr.LIVE_OBSERVED)
    assert compared['counted-finished-messages']['label'] == 'shared', 'the placeholder alone would read shared'
    found = cr.incomplete(dict(candidate=empty, baseline=empty))
    assert all(name in found for name in cr.LIVE_OBSERVED), 'and incomplete() makes it unknown'


# -- the offline frame, shared by the adapters -----------------------------------------------------------------------

def test_the_offline_frame_has_no_network_no_home_and_only_its_own_place_writable(tmp_path):
    place, workspace, executable = tmp_path / 'place', tmp_path / 'place' / 'w', tmp_path / 'bundle' / 'bin' / 'codex'
    command = rehearsal_jail.offline_command(executable, place, workspace, {'HOME': str(place / 'home')},
                                             bind_ro=(tmp_path / 'bundle',), which=lambda name: '/usr/bin/bwrap')
    assert command[:2] == ['/usr/bin/bwrap', '--clearenv']
    for flag in ('--unshare-net', '--unshare-pid', '--die-with-parent', '--new-session'):
        assert flag in command
    writable = [command[i + 1] for i, word in enumerate(command) if word == '--bind']
    assert writable == [str(place)]
    assert str(Path.home()) not in [command[i + 1] for i, word in enumerate(command) if word in ('--bind', '--ro-bind')]
    assert command[-1] == str(executable)


def test_a_missing_bwrap_holds_before_any_launch_with_no_fallback(tmp_path):
    with pytest.raises(rr.HeldBeforeLaunch, match='needs bwrap'):
        rehearsal_jail.offline_command(tmp_path / 'x', tmp_path, tmp_path, {}, which=lambda name: None)


def test_the_codex_start_holds_before_launch_without_bwrap(tmp_path):
    bundle_folder = tmp_path / 'codex-0.177.1-generated'
    (bundle_folder / 'bin').mkdir(parents=True)
    (bundle_folder / 'bin' / 'codex').write_text('generated')
    bundle = SimpleNamespace(pin=SimpleNamespace(path=bundle_folder / 'bin' / 'codex'), digest='d' * 64)
    place = tmp_path / 'place'
    place.mkdir()
    started = []
    with pytest.raises(rr.HeldBeforeLaunch):
        cr.startup(bundle, cr.Sample(80, 40, 'fixed-80'), place, tracked={}, sockets=[], which=lambda name: None,
                   tmux_factory=lambda *a, **k: started.append('server'))
    assert started == [], 'no server and no program before the hold'


def test_what_ran_counts_only_the_proved_files_by_device_and_inode(tmp_path):
    program, companion = tmp_path / 'codex', tmp_path / 'codex-exec-server'
    for path in (program, companion):
        path.write_text('generated')
    ids = {str(program): (1, 10), str(companion): (1, 11), '/usr/bin/bwrap': (1, 12), '/usr/bin/other': (1, 13)}
    exes = {101: str(program), 102: str(companion), 103: '/usr/bin/bwrap'}
    stat = lambda path: SimpleNamespace(st_dev=ids[exes[int(path.split('/')[2])]][0],  # noqa: E731
                                        st_ino=ids[exes[int(path.split('/')[2])]][1])
    realpath = lambda path: exes[int(str(path).split('/')[2])] if str(path).startswith('/proc/') else str(path)  # noqa: E731
    found = rehearsal_jail.ran_executables({101: 's', 102: 's', 103: 's'}, program, 'd' * 64, (1, 10),
                                           companions=[(companion, (1, 11))], stat=stat, realpath=realpath)
    assert found == ['d' * 64]
    renamed = rehearsal_jail.ran_executables({101: 's'}, program, 'd' * 64, (1, 99), stat=stat, realpath=realpath)
    assert renamed == ['other'], 'a file replaced since its check is not the bound program'


# -- cleanup that is not proved holds, and recording never stands in the way of shutdown -----------------------------

class Recorder:
    """A server record whose every write fails."""
    def __init__(self):
        self.calls = 0

    def started(self, socket, pid):
        self.calls += 1
        raise OSError('generated record failure')


def test_a_failing_server_record_never_skips_the_codex_start_s_close(tmp_path):
    from types import SimpleNamespace as NS
    closed = []
    pane = NS(id='%1', dead=False)

    class Fake:
        socket = str(tmp_path / 'socket')
        def new_session(self, *a, **k): pass
        def new_window(self, *a, **k): return pane
        def read_pane(self, *a, **k): return pane, ''
        def server_pid(self): return os.getpid()
        def close(self): closed.append(True); return True
    (tmp_path / 'bundle' / 'bin').mkdir(parents=True)
    (tmp_path / 'bundle' / 'bin' / 'codex').write_text('generated')
    bundle = NS(pin=NS(path=tmp_path / 'bundle' / 'bin' / 'codex'), digest='d' * 64)
    place = tmp_path / 'place'
    place.mkdir()
    record = Recorder()
    with pytest.raises(OSError):
        cr.startup(bundle, cr.Sample(80, 40, 'fixed-80'), place, tracked={}, sockets=[], servers=record,
                   tmux_factory=lambda *a, **k: Fake(), which=lambda name: '/usr/bin/bwrap', patience=1)
    assert closed == [True] and record.calls == 2, 'the close ran though every record failed'


def test_an_unchanged_server_is_recorded_once(tmp_path, monkeypatch):
    root = rr.disposable_root(tmp_path / 'tmp')
    place = plant(root, f'{rr.STARTUP_PREFIX}once-000000')
    writes = []
    real = os.replace
    monkeypatch.setattr(os, 'replace', lambda a, b: writes.append(b) or real(a, b))
    servers = rr.Servers(root, place)
    for _ in range(5):
        servers.started('/generated/socket', os.getpid())
    assert len(writes) == 1


class Unclosed(StandIn):
    """A stand-in whose start reports that its server would not close, its recorded server still running."""
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.starts, self.processes = 0, []

    def startup(self, bundle, sample, place, *, tracked, sockets, servers=None):
        self.starts += 1
        process = subprocess.Popen(['sleep', '600'])
        self.processes.append(process)
        servers.started(str(place / 't' / 's'), process.pid)
        return dict(super().startup(bundle, sample, place, tracked=tracked, sockets=sockets), closed=False)


def test_a_start_whose_close_is_not_proved_keeps_its_folder_and_holds_the_run(ship, tmp_path):
    adapter = Unclosed()
    invoke = stand_in_invoke()
    try:
        result = run(ship, tmp_path, adapter=adapter, live=True, invoke=invoke)
    finally:
        for process in adapter.processes:
            process.kill()
            process.wait()
    assert "cleanup is unresolved" in result.held and 'close did not finish' in result.held
    assert adapter.starts == 1, 'no further start'
    assert invoke.calls == [] and result.paid_turns == 0 and adapter.pool_reads == 0, 'no live part, no pool read'
    kept = [name for name in os.listdir(root_of(tmp_path)) if name.startswith(rr.STARTUP_PREFIX)]
    assert len(kept) == 1, 'its folder is kept whole, through the final sweep too'
    assert os.listdir(root_of(tmp_path) / rr.SERVERS) == [f'{kept[0]}.json'], 'and its server record'
    assert any('still running' in entry.get('retained', '') for entry in result.cleanup['after'])
    [start] = result.versions['candidate']['startup']
    assert start['removed']['removed'] is False and start['left']['folders'] == 1


def test_the_live_gate_also_refuses_an_unresolved_start_cleanup():
    result = rr.Result('generated-run', 'codex', True)
    good = dict(left=dict(processes=0, listeners=0, folders=0, sockets=0), removed=dict(removed=True), verdict='passed',
                ran_matches=True)
    result.versions = dict(candidate=dict(startup=[good]), baseline=dict(startup=[dict(good, removed=dict(
        removed=False, retained='kept whole: generated'))]))
    assert rr.grids_incomplete(result) == 'the baseline account-free grid left a cleanup unresolved'


@pytest.fixture
def recorded_process(tmp_path):
    """A process recorded as a disposable's server, whose socket is missing (a short root: a socket path is bounded)."""
    root = rr.disposable_root(Path('/tmp') / f'qd-g-{os.getpid()}')
    place = plant(root, f'{rr.STARTUP_PREFIX}gone-000000')
    process = subprocess.Popen(['sleep', '600'])
    rr.Servers(root, place).started(str(place / 't' / 's'), process.pid)
    yield root, place, process
    process.kill()
    process.wait()
    subprocess.run(['rm', '-rf', str(root)])


def test_a_missing_socket_alone_does_not_prove_a_recorded_server_ended(recorded_process):
    root, place, process = recorded_process
    assert 'still running though its socket is gone' in rr.close_servers(root, place)
    process.kill()
    process.wait()
    assert rr.close_servers(root, place) is None, 'its process gone: proved by the process'


def test_no_server_answering_proves_nothing_while_the_recorded_process_runs(recorded_process):
    import socket as sockets
    root, place, process = recorded_process
    (place / 't').mkdir(mode=0o700)
    stale = sockets.socket(sockets.AF_UNIX)
    stale.bind(str(place / 't' / 's'))  # a socket file nobody listens on
    stale.close()
    assert rr.close_servers(root, place) == 'its server could not be asked who it is'
    process.kill()
    process.wait()
    assert rr.close_servers(root, place) is None


# -- one immutable record per server, and a process that cannot be read is no proof of its end ---------------------

def test_a_server_without_a_process_or_a_readable_start_is_never_recorded(tmp_path, monkeypatch):
    root = rr.disposable_root(tmp_path / 'tmp')
    place = plant(root, f'{rr.STARTUP_PREFIX}id-000000')
    servers = rr.Servers(root, place)
    for pid in (None, 0, -1, '123', True):
        with pytest.raises(rr.ServerUnproved, match='no process to record'):
            servers.started('/generated/socket', pid)
    monkeypatch.setattr(rr, '_start_time', lambda pid: None)
    with pytest.raises(rr.ServerUnproved, match='could not be read'):
        servers.started('/generated/socket', os.getpid())
    assert not (root / rr.SERVERS).exists(), 'nothing written'


def test_a_recorded_socket_is_never_rebound_to_another_process(tmp_path):
    root = rr.disposable_root(tmp_path / 'tmp')
    place = plant(root, f'{rr.STARTUP_PREFIX}bound-000000')
    rr.Servers(root, place).started('/generated/socket', os.getpid())
    before = (root / rr.SERVERS / f'{place.name}.json').read_bytes()
    other = subprocess.Popen(['sleep', '600'])
    try:
        with pytest.raises(rr.ServerUnproved, match='answers as another process'):
            rr.Servers(root, place).started('/generated/socket', other.pid)  # a fresh record object: read from disk
    finally:
        other.kill()
        other.wait()
    assert (root / rr.SERVERS / f'{place.name}.json').read_bytes() == before, 'the first identity stands'
    rr.Servers(root, place).started('/generated/socket', os.getpid())  # the same identity: accepted, not rewritten
    assert (root / rr.SERVERS / f'{place.name}.json').read_bytes() == before


def test_a_process_reads_alive_gone_or_unreadable(monkeypatch):
    me = rr._start_time(os.getpid())
    assert rr.process_state(os.getpid(), me) == 'alive'
    assert rr.process_state(os.getpid(), str(int(me) + 1)) == 'gone', 'its pid now names another process'
    finished = subprocess.Popen(['true'])
    finished.wait()
    assert rr.process_state(finished.pid, '1') == 'gone'
    real = Path.read_text

    def unreadable(self, *args, **kwargs):
        if str(self).startswith('/proc/'):
            raise PermissionError('generated')
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', unreadable)
    assert rr.process_state(os.getpid(), me) == 'unreadable'


def test_a_recorded_process_that_cannot_be_read_keeps_its_disposable(recorded_process, monkeypatch):
    root, place, process = recorded_process
    monkeypatch.setattr(rr, 'process_state', lambda pid, start: 'unreadable')
    assert 'could not be read' in rr.close_servers(root, place)
    [found] = rr.sweep(root)
    assert found['removed'] is False and place.is_dir()


@pytest.mark.parametrize('case', ['no server pid', 'no record'])
def test_the_codex_start_holds_before_its_window_without_a_recorded_server(tmp_path, case):
    from types import SimpleNamespace as NS
    windows = []

    class Fake:
        socket = str(tmp_path / 'socket')
        def new_session(self, *a, **k): pass
        def new_window(self, *a, **k): windows.append(True)
        def server_pid(self): return None if case == 'no server pid' else os.getpid()
        def close(self): return True
    (tmp_path / 'bundle' / 'bin').mkdir(parents=True)
    (tmp_path / 'bundle' / 'bin' / 'codex').write_text('generated')
    bundle = NS(pin=NS(path=tmp_path / 'bundle' / 'bin' / 'codex'), digest='d' * 64)
    place = tmp_path / 'place'
    place.mkdir()
    with pytest.raises(rr.HeldBeforeLaunch):
        cr.startup(bundle, cr.Sample(80, 40, 'fixed-80'), place, tracked={}, sockets=[],
                   servers=None if case == 'no record' else NS(started=lambda socket, pid: None),
                   tmux_factory=lambda *a, **k: Fake(), which=lambda name: '/usr/bin/bwrap', patience=1)
    assert windows == [], 'the program never started'


def test_a_server_that_changes_identity_during_a_start_holds_the_run(ship, tmp_path):
    class Changing(StandIn):
        def startup(self, bundle, sample, place, *, tracked, sockets, servers=None):
            servers.started(str(place / 's'), os.getpid())
            other = subprocess.Popen(['sleep', '60'])
            try:
                servers.started(str(place / 's'), other.pid)  # the same socket, now another process
            finally:
                other.kill()
                other.wait()
    result = run(ship, tmp_path, adapter=Changing(), live=True, invoke=stand_in_invoke())
    assert 'answers as another process' in result.held and result.paid_turns == 0


def test_the_live_callback_holds_on_a_server_it_cannot_record(live_stage):
    events, copied, tmux, bundle, gate = live_stage
    reading = {}
    run_live = cr.exercise(None, bundle, reading, tracked={}, sockets=[], guard=lambda copied: None, gate=gate,
                           servers=lambda copied: SimpleNamespace(started=lambda socket, pid: (_ for _ in ()).throw(
                               rr.ServerUnproved('a private server has no process to record'))))
    with pytest.raises(rr.ServerUnproved):
        run_live(copied, tmux, 'qd', {'QD_TMUX_SOCKET': tmux.socket})
    assert reading['held'] == reading['server_unproved'] == 'a private server has no process to record'
    assert 'start' not in events and 'paste tool' not in events, 'nothing runs on it'


def test_an_unresolved_candidate_teardown_stops_before_the_baseline(ship, tmp_path):
    invoke = stand_in_invoke(retain=True)
    result = run(ship, tmp_path, live=True, invoke=invoke)
    assert "candidate's live teardown is unresolved" in result.held and len(invoke.calls) == 1
    assert 'live' not in result.versions['baseline'], 'the baseline never started'


@pytest.mark.parametrize('pids', [[None], ['pid', None], ['pid', None, None]],
                         ids=['gone at once', 'gone after the record', 'gone through the readings'])
def test_a_server_identity_that_disappears_never_leaves_an_unrecorded_window(tmp_path, pids):
    from types import SimpleNamespace as NS
    events, pane = [], NS(id='%1', dead=False)
    sequence = [os.getpid() if value == 'pid' else value for value in pids]

    class Fake:
        socket = str(tmp_path / 'socket')
        def new_session(self, *a, **k): events.append('session')
        def new_window(self, *a, **k): events.append('window'); return pane
        def read_pane(self, *a, **k): return pane, ''
        def server_pid(self):
            value = sequence.pop(0) if sequence else None
            events.append(('pid', value is not None))
            return value
        def close(self): events.append('close'); return True

    class Record:
        def started(self, socket, pid):
            events.append('recorded')
    (tmp_path / 'bundle' / 'bin').mkdir(parents=True)
    (tmp_path / 'bundle' / 'bin' / 'codex').write_text('generated')
    bundle = NS(pin=NS(path=tmp_path / 'bundle' / 'bin' / 'codex'), digest='d' * 64)
    place = tmp_path / 'place'
    place.mkdir()
    reading = {}
    expected = rr.HeldBeforeLaunch if pids == [None] else rr.ServerUnproved
    with pytest.raises(expected):
        cr.startup(bundle, cr.Sample(80, 40, 'fixed-80'), place, tracked={}, sockets=[], servers=Record(),
                   tmux_factory=lambda *a, **k: Fake(), which=lambda name: '/usr/bin/bwrap', patience=1)
    if 'window' in events:
        assert events.index('recorded') < events.index('window'), 'the window opens only after its server is recorded'
        assert [e for e in events[:events.index('window')] if isinstance(e, tuple)] == [('pid', True)], (
            'one reading of the server stands between its record and the window')
    else:
        assert 'recorded' not in events and pids == [None]
    assert events[-1] == 'close', 'and the start still closes'



MARKER_TEXT = 'qd-generated-failure-text-6c1e'


@pytest.fixture
def task_turns(tmp_path, monkeypatch):
    """A generated order whose full id differs from its typed short form, and ended turns in a stand-in record: the
    task's own, one whose input only mentions a near id, and one that quotes the id in a body."""
    from datetime import datetime, timezone
    from quarterdeck import post
    from quarterdeck.harness.codex import CodexHarness
    from quarterdeck.harness.types import Tokens, Turn, TurnFailure
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    order = store.new('order', 'ship', 'check-generated', 'Run the generated check and report.', subject='generated')
    near = store.new('order', 'ship', 'check-generated', 'A generated order beside it.', subject='generated')
    assert order.id != post.short_of(order.id) if hasattr(post, 'short_of') else True
    typed = post.typed([order])
    record = tmp_path / 'record.jsonl'
    record.write_text('{"type": "session_meta", "payload": {"cli_version": "0.177.1"}}\n')
    since = datetime(2000, 1, 1, tzinfo=timezone.utc)

    def turn(index, text, kind):
        failure = None if kind is None else TurnFailure(message=MARKER_TEXT, at=since, kind=kind, code=MARKER_TEXT)
        return Turn(index, since, since, text, '', None, Tokens(0, 0, 0, 0), failure=failure)
    state = SimpleNamespace(turns=[], failure=None)
    seat = SimpleNamespace(harness=CodexHarness(), record=lambda: record,
                           launched=lambda: SimpleNamespace(when=since))
    return SimpleNamespace(order=order, near=near, typed=typed, turn=turn, seat=seat, state=state,
                           set=lambda turns: monkeypatch.setattr(seat.harness, 'read',
                                                                 lambda path: (state, turns), raising=False))


@pytest.mark.parametrize(('kind', 'expected'), [('provider error', 'provider error'), ('program error', 'program error'),
                                                ('a class of its own', 'unknown'), (None, None)],
                         ids=['a known class', 'another known class', 'an unrecognised class', 'no failure'])
def test_the_class_is_the_matched_task_turn_s_own(task_turns, kind, expected):
    t = task_turns
    t.set([t.turn(0, post_typed(t.near), 'program error'), t.turn(1, t.typed.rstrip('\n'), kind)])
    assert cr.failure_kind(t.seat, t.order) == expected


def test_a_failure_on_a_turn_that_only_mentions_or_quotes_the_id_is_not_the_task_s(task_turns):
    t = task_turns
    quoting = f'A generated note that quotes {t.order.id} and its short form inside its own body.'
    t.set([t.turn(0, post_typed(t.near), 'provider error'), t.turn(1, quoting, 'provider error')])
    assert cr.failure_kind(t.seat, t.order) is None, 'no task turn matched: no class'


def test_two_turns_matching_the_task_give_no_class(task_turns):
    t = task_turns
    t.set([t.turn(0, t.typed.rstrip('\n'), 'provider error'), t.turn(1, t.typed.rstrip('\n'), 'provider error')])
    assert cr.failure_kind(t.seat, t.order) is None, 'only a single match counts'


def post_typed(message):
    from quarterdeck import post
    return post.typed([message]).rstrip('\n')


@pytest.mark.parametrize(('kind', 'raises', 'expected'), [
    ('provider error', False, dict(stopped='previous-turn-ended-in-failure', failure_kind='provider error')),
    (None, False, dict(stopped='no-composer-within-patience')),
    (None, True, dict(stopped='no-composer-within-patience', failure_kind='not-read')),
], ids=['the task turn failed', 'no failure of the task', 'a record that cannot be read'])
def test_the_plain_turn_names_only_the_task_s_own_failure(monkeypatch, kind, raises, expected):
    from quarterdeck import check
    import quarterdeck.door as doormod
    monkeypatch.setattr(check, 'ready_for_probe', lambda seat, door: False)
    monkeypatch.setattr(doormod, 'Door', lambda seat: SimpleNamespace(screen=lambda: None))

    def failure_kind(seat, order):
        if raises:
            raise OSError('generated')
        return kind
    monkeypatch.setattr(cr, 'failure_kind', failure_kind)
    taken = []
    gate = SimpleNamespace(take=lambda kind: taken.append(kind))
    seat = SimpleNamespace(harness=SimpleNamespace(interruptions=lambda: ()))
    outcome = cr.plain_turn(seat, [], {'paid_turns': 0}, 0.03, gate, after=SimpleNamespace(id='generated-order'))
    assert outcome == expected and taken == [], 'no paid input either way'
    assert MARKER_TEXT not in json.dumps(outcome)


def test_the_failure_class_is_kept_in_the_live_reading_as_saved(live_stage, monkeypatch):
    from quarterdeck import check
    events, copied, tmux, bundle, gate = live_stage
    monkeypatch.setattr(check, 'ready_for_probe', lambda seat, door: False)
    monkeypatch.setattr(cr, 'failure_kind', lambda seat, order: 'provider error')
    monkeypatch.setattr(cr, 'stop_label', lambda native, screen, text: None)  # no stopping screen on the stand-in
    reading, cases = {'paid_turns': 0}, {}
    cr._exercise(copied, tmux, {'QD_TMUX_SOCKET': tmux.socket}, bundle, reading, cases, {}, 1.0, gate)
    assert reading['plain'] == dict(stopped='previous-turn-ended-in-failure', failure_kind='provider error')
    assert reading['held'] == 'previous-turn-ended-in-failure' and 'paste plain' not in events
    assert MARKER_TEXT not in json.dumps(reading, default=str)
