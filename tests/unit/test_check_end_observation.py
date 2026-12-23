"""One simulated process, the check owner's actual retirement and the scratch's final decision."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import check, check_outcome, disposable_lease, jail_end, pool_fence, provenance
from quarterdeck import scratch_teardown, seat as seats, ship, trusted_files, version_reading


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / 'scratch'
    root.mkdir(mode=0o700)
    folder = root / 'example'
    folder.mkdir()
    (folder / 'ship.toml').write_text('[ship]\nname = "example"\n[pools.fake]\nprovider = "synthetic"\n')
    pool_fence.mark(root)
    pool_fence.stage_copy(root, folder, tmp_path, socket=None)
    w = SimpleNamespace(root=root, ship=ship.load(folder), now=0, end=44, start='original',
                        pane=None, launched=[], closed=[], sessions=set())

    def launch(seat):
        w.launched.append(seat)
        seat.home.mkdir(parents=True)
        w.pane = SimpleNamespace(id='%1', pid=123, dead=False)
        old = seats.Launched('%1', 123, '2000-01-01T10:00:00+00:00', 'fake', None, ['fake'],
                             'synthetic', harness='fake', start=w.start,
                             provider_route=provenance.provider_route(seat.pool))
        old.write(seat.trusted / trusted_files.LAUNCH)

    def close(pane, expected_pid):
        assert (pane, expected_pid) == (w.pane.id, w.pane.pid)
        w.closed.append(w.now)
        w.pane = None

    def start(pid):
        assert pid == 123 and w.start is not None
        return w.start if w.now < w.end else 'different process at same PID'

    def advance(seconds):
        assert w.pane is None and w.closed and seconds == 0.1
        w.now = round(w.now + seconds, 1)
        assert w.now <= 51

    w.launch = launch
    w.tmux = SimpleNamespace(has_session=w.sessions.__contains__, kill_session_id=w.sessions.remove,
                             new_session=lambda name, **kw: w.sessions.add(name) or name,
                             status_line=lambda *_: None, session_label=lambda *_: False,
                             pane=lambda _: w.pane, kill_window=close)
    monkeypatch.setattr(disposable_lease, 'ensure_timer', lambda root: None)
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda *_: None)
    monkeypatch.setattr(version_reading, 'observe', lambda *a, **kw: version_reading.Observation('1.0'))
    monkeypatch.setattr(check, 'program_where', lambda *_: None)
    monkeypatch.setattr(jail_end, 'snapshot', lambda _: {})
    monkeypatch.setattr(jail_end, 'end', lambda *_: {})
    monkeypatch.setattr(seats, 'process_start', start)
    monkeypatch.setattr(seats, 'time', SimpleNamespace(monotonic=lambda: w.now, sleep=advance))
    return w


@pytest.mark.parametrize('end,start,elapsed,kept', [
    (0.4, 'original', 0.4, False),
    (44, 'original', 44, False),
    (50, 'original', 50, False),
    (51, 'original', 50, True),
    (1, None, 0, True),
])
def test_failed_check_observes_one_exact_process_and_keeps_an_unproved_home(
        world, monkeypatch, end, start, elapsed, kept):
    w = world
    w.end, w.start = end, start

    def fail(origin, seat, orders, **options):
        w.launch(seat)
        return [check.ProbeCheck('record', False, 'synthetic unfinished turn', 'record')]

    monkeypatch.setattr(check, 'probe', fail)
    rows = check.check(w.ship, 'fake', w.tmux, minimal=True)
    assert [row.name for row in rows if row.passed is False] == ['record']
    result = check_outcome.read(w.ship.runtime / 'minimal-checks', 'fake')['definitive']
    assert (result['outcome'], result['reason']) == ('failed', 'record')
    seat, = w.launched
    assert w.closed == [0] and not w.sessions and w.now == elapsed
    assert seat.home.exists() == kept
    assert (seat.trusted / trusted_files.LAUNCH).exists() == kept
    _, reason = scratch_teardown.remove(w.root)
    assert w.root.exists() == kept
    if kept:
        assert reason == (f"throwaway retained at {w.root}: {seat.name}: its program's end is not proved; "
                          f"its home {seat.folder} is kept; nothing of it was removed")
    else:
        assert reason is None


def test_wake_probe_also_observes_only_its_own_end(world, monkeypatch):
    w = world
    monkeypatch.setattr(check, 'probe', lambda *_: [check.Check('task', True)])

    def wake(seat, orders):
        w.launch(seat)
        return [check.Check('wake', True)]

    monkeypatch.setattr(check, 'probe_wake', wake)
    assert all(row.passed for row in check.check(w.ship, 'fake', w.tmux))
    seat, = w.launched
    assert seat.session.human and not seat.folder.exists() and w.now == 44
    assert w.closed == [0] and not w.sessions


def test_other_temporary_operation_with_inbox_still_stops_at_ten_seconds(world):
    w = world
    disposable_lease.admit(w.ship, 'synthetic')
    spec = ship.SeatSpec('other', 'temporary', 'worker', 'fake', ('fake',))
    with seats.temporary_seat(w.ship, w.tmux, spec, [], 'release qualification', check_inbox=True) as seat:
        w.launch(seat)
    assert w.now == 10 and w.closed == [0] and not w.sessions
    assert seat.home.exists() and seat.launched().start == 'original'


def test_declared_seat_still_stops_at_ten_seconds(world):
    w = world
    spec = ship.SeatSpec('builder', 'crew', 'worker', 'fake', ('fake',))
    declared = replace(w.ship, sessions={'crew': ship.Session('crew', 'Crew')}, seats={spec.name: spec})
    seat = seats.Seat(declared, spec, w.tmux)
    w.launch(seat)
    assert 'process still ending after 10s' in seat.down()
    assert w.now == 10 and w.closed == [0]
    assert seat.home.exists() and seat.launched().start == 'original'
