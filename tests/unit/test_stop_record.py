"""Exercise the stop caller with a synthetic clock, process, lock and log."""

import io
import json
import signal
from types import SimpleNamespace

import pytest

from quarterdeck import relaunch_intent, service_processes, servicectl, shutdown, stop_barrier, stop_record, write_bound


PID = 12345
START = '321'


@pytest.fixture
def stop(tmp_path, monkeypatch):
    state = SimpleNamespace(ms=0, unlock=50, exit=150, killed=False, actions=[], sleeps=[], owner_samples=[])
    identity = dict(pid=PID, start=START)
    lock = servicectl.lock_path(tmp_path)
    lock.parent.mkdir()
    lock.touch()
    log = tmp_path / 'log' / 'service.jsonl'
    log.parent.mkdir()
    log.write_bytes(b'{"event":"start"}\n{"duty":"synthetic duty"}\n')
    state.log = log
    state.folder = tmp_path / 'evidence' / 'service-stops'
    state.run = lambda: servicectl.stop(tmp_path)

    def sleep(seconds):
        state.sleeps.append(seconds)
        state.ms += round(seconds * 1000)

    def term(pid, sig):
        state.actions.append((pid, sig, state.ms))
        with log.open('ab') as stream:
            stream.write(b'{"event":"stop-signal"}\n')

    def end(known, **kwargs):
        state.actions.append((dict(known), state.ms))
        state.killed = True

    def gone(process):
        assert process == identity
        return state.killed or bool(state.actions) and state.ms >= state.exit

    def ticks(pid, start):
        assert (pid, start) == (PID, START)
        if state.killed or (state.ms >= state.exit and state.actions):
            return None
        return dict(user=7, system=3 + state.ms // 50, state='S', threads=1, rss_pages=123)

    scope = SimpleNamespace(read=lambda: {}, proof='fixture', servers={})
    monkeypatch.setattr(service_processes, 'capture', lambda *a, **kw: scope)
    monkeypatch.setattr(servicectl, 'time', SimpleNamespace(monotonic=lambda: state.ms / 1000, sleep=sleep))
    monkeypatch.setattr(servicectl, 'os', SimpleNamespace(kill=term))
    monkeypatch.setattr(servicectl, 'alive', lambda _: True)
    monkeypatch.setattr(servicectl, 'holder', lambda _: PID)
    monkeypatch.setattr(servicectl, 'locked', lambda _: not state.killed and state.ms < state.unlock)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda _: None)
    monkeypatch.setattr(servicectl, 'remove_heartbeat', lambda _: None)
    monkeypatch.setattr(shutdown, 'process_start', lambda _: START)
    monkeypatch.setattr(shutdown, 'owner', lambda *a: identity)
    monkeypatch.setattr(shutdown, 'process_gone', gone)
    monkeypatch.setattr(shutdown, 'inflight', lambda *a: None)
    monkeypatch.setattr(shutdown, 'annotate', lambda *a, **kw: '')
    monkeypatch.setattr(shutdown, 'released_owner_row', lambda *a: {'pid': PID})
    monkeypatch.setattr(shutdown, 'log_released_owner', lambda runtime, row: state.owner_samples.append(row))
    monkeypatch.setattr(stop_barrier, 'read', lambda _: None)
    monkeypatch.setattr(stop_barrier, 'retain', lambda *a: None)
    monkeypatch.setattr(stop_barrier, 'require_clear', lambda _: None)
    monkeypatch.setattr(relaunch_intent, 'held_by', lambda *a: False)
    monkeypatch.setattr(relaunch_intent, 'release', lambda *a: [])
    monkeypatch.setattr(write_bound, 'tree', lambda *a, **kw: {})
    monkeypatch.setattr(write_bound, 'kill', end)
    monkeypatch.setattr(stop_record, 'monotonic_ns', lambda: state.ms * 1_000_000)
    monkeypatch.setattr(stop_record, '_leader', ticks)
    return state


def only_row(stop):
    path, = stop.folder.iterdir()
    assert path.suffix == '.json'
    data = path.read_bytes()
    assert data.endswith(b'\n') and data.count(b'\n') == 1
    assert b'synthetic duty' not in data
    return json.loads(data)


def test_one_record_points_to_the_duty_before_term(stop):
    before = stop.log.read_bytes()
    assert stop.run() == f'service stopped · pid {PID} · fixture'
    row = only_row(stop)
    info = stop.log.stat()
    assert row['log_line'] == dict(device=info.st_dev, inode=info.st_ino,
                                    begin=before.index(b'{"duty"'), end=len(before))
    assert row['pid'] == PID and row['start'] == START
    assert (row['free_ms'], row['gone_ms'], row['kill_ms']) == (50, 150, None)
    assert (row['term_ticks'], row['free_ticks'], row['last_ticks'], row['last_ms']) == (10, 11, 12, 100)
    assert row['last_leader'] == dict(user=7, system=5, state='S', threads=1, rss_pages=123)
    assert row['term_to_free_ticks'] == row['free_to_last_ticks'] == dict(user=0, system=1)
    assert row['term_to_last_ticks'] == dict(user=0, system=2)
    assert stop.actions == [(PID, signal.SIGTERM, 0)]
    assert stop.sleeps == [0.05] * 3


def test_fast_exit_leaves_missing_ticks_unknown(stop):
    stop.unlock = 0
    # Exit as TERM is sent, before even the first lock reading.
    stop.exit = 0
    stop.run()
    row = only_row(stop)
    assert row['term_ticks'] == 10
    assert row['free_ms'] == row['gone_ms'] == 0
    assert row['free_ticks'] is row['last_ticks'] is row['last_ms'] is None
    assert row['term_to_free_ticks'] is row['free_to_last_ticks'] is row['term_to_last_ticks'] is None
    assert not stop.sleeps


def test_a_direct_exit_frees_the_lock_as_it_ends_and_the_record_follows_its_death(stop):
    # The service closes its lock as its last act and ends at once (shutdown.exit_after_callbacks): the caller sees
    # the free and the end in one reading, kills nothing, and writes its one record only once the owner is gone.
    stop.unlock = stop.exit = 50
    stop.run()
    row = only_row(stop)
    assert (row['free_ms'], row['gone_ms'], row['kill_ms']) == (50, 50, None)
    assert stop.actions == [(PID, signal.SIGTERM, 0)] and not stop.killed


@pytest.mark.parametrize('free, kill', [(50, 2050), (60000, 30000)])
def test_forced_stop_records_the_existing_tree_action_once(stop, free, kill):
    stop.unlock, stop.exit = free, 60000
    proof = stop.run()
    row = only_row(stop)
    assert stop.actions == [(PID, signal.SIGTERM, 0), ({PID: START}, kill)]
    assert stop.sleeps == [0.05] * (kill // 50)
    assert row['kill_ms'] == row['gone_ms'] == row['last_ms'] == kill
    assert row['last_ticks'] == 10 + kill // 50
    if free < kill:
        assert (row['free_ms'], row['free_ticks']) == (50, 11)
        assert stop.owner_samples == [{'pid': PID}]
        assert 'it released its lock but did not exit' in proof
    else:
        assert row['free_ms'] == kill and row['free_ticks'] is None
        assert not stop.owner_samples and 'did not answer SIGTERM within 30s' in proof


def test_ending_a_remaining_child_is_not_an_owner_kill(stop, monkeypatch):
    owner_gone = shutdown.process_gone
    child = {PID + 1: '322'}
    monkeypatch.setattr(write_bound, 'tree', lambda *a, **kw: child.copy())
    monkeypatch.setattr(shutdown, 'process_gone',
                        lambda p: owner_gone(p) if p['pid'] == PID else stop.killed)
    assert 'remaining children were killed' in stop.run()
    row = only_row(stop)
    assert row['kill_ms'] is None and row['gone_ms'] == 150
    assert stop.actions[-1] == ({PID: START} | child, 150)


def test_telemetry_faults_do_not_change_proof_or_hide_stop_errors(stop, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError('observation failure')

    for name in ('_leader', '_line', 'monotonic_ns', '_publish'):
        monkeypatch.setattr(stop_record, name, fail)
    assert stop.run() == f'service stopped · pid {PID} · fixture'
    assert stop.sleeps == [0.05] * 3
    assert not stop.folder.exists()
    stop.ms = 0
    stop.exit = 60000
    monkeypatch.setattr(write_bound, 'kill', fail)
    with pytest.raises(servicectl.ShipError, match='tree could not be ended'):
        stop.run()


def test_no_signal_means_no_stop_record(stop, monkeypatch):
    monkeypatch.setattr(servicectl, 'alive', lambda _: False)
    assert stop.run() == 'service was not running'
    assert not stop.folder.exists()


def test_unavailable_or_incomplete_readings_are_unknown(stop, monkeypatch):
    stop.log.write_bytes(b'complete\npartial')
    monkeypatch.setattr(stop_record, '_leader', lambda *a: None)
    stop.run()
    row = only_row(stop)
    assert row['log_line'] is row['term_ticks'] is row['free_ticks'] is row['last_ticks'] is None


def test_only_a_heartbeat_is_no_lock_observation(stop, tmp_path):
    servicectl.lock_path(tmp_path).unlink()
    stop.run()
    row = only_row(stop)
    assert row['free_ms'] is row['free_ticks'] is None
    assert row['gone_ms'] == 150


def test_first_free_is_the_loop_read_even_when_confirmation_is_later(stop, monkeypatch):
    reads = []

    def locked(runtime):
        reads.append(stop.ms)
        if len(reads) == 2:
            stop.ms += 20
        return False

    monkeypatch.setattr(servicectl, 'locked', locked)
    stop.run()
    assert reads == [0, 0]
    assert only_row(stop)['free_ms'] == 0


def test_duplicate_publication_preserves_first_whole_file(stop):
    stop.run()
    first = only_row(stop)
    stop.ms = 0  # same pid and TERM stamp
    stop.exit = 100
    stop.run()
    assert only_row(stop) == first


def test_short_write_never_publishes_a_fragment(stop, monkeypatch):
    write = stop_record.os.write
    local_os = SimpleNamespace(**vars(stop_record.os))
    local_os.write = lambda fd, data: write(fd, data[:4])
    monkeypatch.setattr(stop_record, 'os', local_os)
    assert stop.run() == f'service stopped · pid {PID} · fixture'
    assert list(stop.folder.iterdir()) == []


@pytest.mark.parametrize('state, start, expected', [('R', START, 19), ('Z', START, None), ('S', '322', None)])
def test_only_the_original_live_leader_counts(monkeypatch, state, start, expected):
    def task(path):
        assert path == f'/proc/{PID}/task/{PID}/stat'
        fields = [state] + ['0'] * 10 + ['17', '2'] + ['0'] * 4 + ['8', '0', start, '50000', '456']
        raw = f'{PID} (worker ) task) {" ".join(fields)}\n'.encode()
        return SimpleNamespace(open=lambda *a, **kw: io.BytesIO(raw))

    monkeypatch.setattr(stop_record, 'Path', task)
    reading = stop_record.leader(PID, START)
    if expected is None:
        assert reading is None
    else:
        assert reading == dict(state=state, user=17, system=2, threads=8, rss_pages=456)
        assert reading['user'] + reading['system'] == expected


def test_a_regressing_counter_cannot_hide_in_an_increasing_total():
    assert stop_record._delta(dict(user=4, system=3), dict(user=3, system=6)) is None
    assert stop_record._delta(dict(user=4, system=3), dict(user=8, system=2)) is None
    assert stop_record._delta(dict(user=4, system=3), dict(user=8, system=4)) == dict(user=4, system=1)
