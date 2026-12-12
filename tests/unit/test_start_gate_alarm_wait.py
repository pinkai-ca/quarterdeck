"""A start still inside its gate's bound for a decision is a wait, not G1: no G line and no alarm while the gate's own
bound runs, measured from the attempt's trusted files; the original G1 and alarm at the bound. Stand-ins only: a made-up
ship, a made-up tmux, made-up records, and the test's own clock."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, seat as seatmod, service, ship as shipmod, start_attempt as sa, start_gate
from quarterdeck.seat import Launched, LaunchUnreadable, Seat, SelectionError, UnresolvedSeat, process_start
from quarterdeck.tmux import Pane, SessionView
from tests.unit.test_follow_window import FakeTmux

G1 = 'worker-2: its start is recorded but not yet given its go; nothing is typed into it'
BOUND = start_gate.LIMIT_SECONDS


@pytest.fixture
def ship(drydock, monkeypatch, tmp_path):
    """worker-2 (crew, idle, with a launch on file) beside worker-1; the test's own clock; no decision kept."""
    monkeypatch.setattr(seatmod, '_DECIDED', {})
    ship = shipmod.load(drydock)
    ship.seats['worker-2'] = replace(ship.seat('worker-1'), name='worker-2')
    tmux = FakeTmux(ship)
    seats, turns, records = {}, {}, {}
    for index, name in enumerate(['worker-1', 'worker-2'], start=1):
        seat = Seat(ship, ship.seat(name), tmux)
        seat.folder.mkdir(parents=True, exist_ok=True)
        seat.trusted.mkdir(parents=True, exist_ok=True)
        tmux.panes[f'%{index}'] = Pane(f'%{index}', seat.session.title, name, 100 + index, 120, 40, False, False, None)
        Launched(f'%{index}', 100 + index, f'2026-12-02T19:34:0{index}+00:00', seat.spec.pools[0], None, ['fake'],
                 None, 'fake').write(seat.trusted / 'launch.json')
        records[name] = tmp_path / f'{name}.record'
        records[name].write_text('')
        turns[name] = False
        seats[name] = seat
    clock = SimpleNamespace(now=None)
    monkeypatch.setattr(sa, '_clock', lambda: clock.now, raising=False)  # before the change: absent

    def state(record):
        return SimpleNamespace(turn_open=turns[record.stem])

    def made(name):
        """The seat as the service reads it on a pass: resolved, or unresolved with its selection error."""
        spec = ship.seat(name)
        try:
            seat = Seat(ship, spec, tmux)
        except SelectionError as error:
            return UnresolvedSeat(ship, spec, tmux, error)
        seat.record = lambda: records[name]
        monkeypatch.setattr(seat.harness, 'state', state)
        return seat

    monkeypatch.setattr(service, 'seats', lambda *args: [made(name) for name in seats])
    monkeypatch.setattr(service.machine, 'processes', lambda: {})
    svc = service.Service(ship, tmux)
    tmux.views['Crew'] = SessionView({'@1': (True, 120, 40), '@2': (False, 120, 40)}, {'%1': '@1', '%2': '@2'},
                                     False, ())

    def turn(name, value):
        turns[name] = value
        records[name].write_text(records[name].read_text() + 'x')

    def lines(*events):
        path = svc.log_path
        found = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [entry for entry in found if entry.get('seat') == 'worker-2' and entry['event'] in events]

    def start(*, opened=True):
        """worker-2's start as a real one stands between its launch record and its 'go': an attempt, its window's
        mark naming the launch on file, no decision. The clock is set to the attempt's own time."""
        attempt = sa.begin(seats['worker-2'].trusted, 'worker-2', server=None, copy=None, command=b'["true"]')
        if opened:
            attempt.mark_opened('%2', 102, None)
        clock.now = datetime.fromisoformat(attempt.attempt()['at'])
        return attempt

    def go(attempt):
        launch = json.loads((seats['worker-2'].trusted / 'launch.json').read_text())
        attempt.decide(sa.GO, dict(launch='digest', pane=launch['pane'], pid=launch['pid'], start=launch.get('start'),
                                   at=launch['at'], boot=sa.boot_id()))

    def later(seconds):
        clock.now += timedelta(seconds=seconds)

    def alarmed():
        return alarms.path(ship.runtime, 'worker-2', 'selection').exists()

    def holds():
        return {key: text for key, text in svc.__dict__.get('seat_holds', {}).items() if key[0] == 'worker-2'}

    def choices():
        """worker-2 declares a pool choice: its selection reads its launch, so G1 refuses the selection itself."""
        ship.seats['worker-2'] = replace(ship.seat('worker-2'), pool_choices={ship.seat('worker-2').pools[0]: {}})

    try:
        yield SimpleNamespace(svc=svc, ship=ship, tmux=tmux, seats=seats, turn=turn, lines=lines, start=start, go=go,
                              later=later, alarmed=alarmed, holds=holds, choices=choices, clock=clock)
    finally:
        svc.ledger.close()


@pytest.fixture
def stable_files(monkeypatch):
    """Make unchanged stamps old enough to cache, even for files just written by the test."""
    now = seatmod.trusted_cache.now()
    monkeypatch.setattr(seatmod.trusted_cache, 'now', lambda: now + 3600 * 10**9)


# -- the measured wait itself -------------------------------------------------------------------------------------

def test_the_wait_is_measured_from_the_attempts_own_files_to_the_gates_own_bound(ship):
    attempt = ship.start()
    trusted = ship.seats['worker-2'].trusted
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) == BOUND
    ship.later(BOUND - 0.001)
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) == pytest.approx(0.001)
    ship.later(0.001)
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) is None, 'at the bound itself the wait is over'


def test_nothing_unproved_is_a_wait(ship, monkeypatch):
    attempt = ship.start()
    trusted = ship.seats['worker-2'].trusted
    assert sa.undecided_wait(trusted, 'worker-1', attempt.id) is None, 'another seat'
    assert sa.undecided_wait(trusted, 'worker-2', 'f' * 32) is None, 'another attempt than the refusal named'
    ship.later(-1)
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) is None, 'a time in the future'
    ship.later(1)
    monkeypatch.setattr(sa, 'boot_id', lambda: 'a later boot')
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) is None, 'another boot'
    monkeypatch.undo()
    monkeypatch.setattr(sa, '_clock', lambda: ship.clock.now)
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) == BOUND


def test_a_launch_on_file_that_its_window_did_not_open_is_not_a_wait(ship):
    unopened = ship.start(opened=False)
    trusted = ship.seats['worker-2'].trusted
    assert sa.undecided_wait(trusted, 'worker-2', unopened.id) is None, 'a launch on file, no window mark'
    other = ship.start()
    (other.path / sa.OPENED).unlink()
    other.mark_opened('%9', 999, None)
    assert sa.undecided_wait(trusted, 'worker-2', other.id) is None, 'the launch on file is not the opened one'
    (trusted / 'launch.json').unlink()
    assert sa.undecided_wait(trusted, 'worker-2', other.id) == BOUND, 'no launch on file yet: its own may follow'


def test_a_decided_or_damaged_attempt_is_not_a_wait(ship):
    trusted = ship.seats['worker-2'].trusted
    decided = ship.start()
    ship.go(decided)
    assert sa.undecided_wait(trusted, 'worker-2', decided.id) is None
    damaged = ship.start()
    (damaged.path / sa.ATTEMPT).chmod(0o600)
    (damaged.path / sa.ATTEMPT).write_text('{"not whole')
    assert sa.undecided_wait(trusted, 'worker-2', damaged.id) is None


# -- follow: its per-seat reader (_working under seat_guard) ------------------------------------------------------

def test_follow_waits_inside_the_bound_and_follows_on_the_next_pass_after_the_go(ship):
    ship.svc.follow()  # baseline: idle
    assert ship.svc.working['worker-2'] is False
    attempt = ship.start()
    ship.later(1)
    ship.turn('worker-2', True)
    ship.svc.follow()
    assert ship.lines('error', 'held') == [], 'no G line inside the bound'
    assert ship.holds() == {} and not ship.alarmed()
    assert ship.svc.working['worker-2'] is False, 'the previous follow state is kept'
    ship.go(attempt)
    ship.svc.follow()
    assert ship.tmux.selected == [('%2', 102)], 'the decision is read on the next pass; the idle baseline frames it'
    assert [entry['event'] for entry in ship.lines('followed')] == ['followed']


def test_follow_raises_the_original_g1_when_no_go_comes_by_the_bound(ship):
    ship.svc.follow()
    ship.start()
    ship.later(BOUND - 0.001)
    ship.svc.follow()
    assert ship.lines('error') == [] and ship.holds() == {}
    ship.later(0.001)
    ship.svc.follow()
    [line] = ship.lines('error')
    assert (line['step'], line['error'], line['held']) == ('follow', f'LaunchUnreadable: {G1}', 'this seat alone')
    assert ship.holds() == {('worker-2', 'follow'): f'LaunchUnreadable: {G1}'}
    assert ship.svc.working['worker-2'] is False


def test_follow_holds_an_unproved_undecided_start_at_once(ship):
    """A launch on file that its window never opened: G1 as ever, the same pass."""
    ship.svc.follow()
    ship.start(opened=False)
    ship.svc.follow()
    [line] = ship.lines('error')
    assert line['error'] == f'LaunchUnreadable: {G1}'


@pytest.mark.parametrize('case', ['unreadable launch', 'mismatched go', 'damaged attempt'])
def test_follow_keeps_every_other_launch_refusal_as_it_was(ship, case):
    ship.svc.follow()
    attempt = ship.start()
    trusted = ship.seats['worker-2'].trusted
    if case == 'unreadable launch':
        (trusted / 'launch.json').write_text('{"not whole')
    elif case == 'mismatched go':
        live = os.getpid()  # a go whose program still runs, for a launch that is not the one on file: G5
        attempt.decide(sa.GO, dict(launch='digest', pane='%2', pid=live, start=process_start(live), at='another time',
                                   boot=sa.boot_id()))
    else:
        (attempt.path / sa.DECISION).write_text('{"not whole')
    ship.svc.follow()
    [line] = ship.lines('error')
    assert line['step'] == 'follow' and G1 not in line['error'], 'its own words, held at once, inside the bound'


# -- the shared selection path: resolved_seats -> hold_selection, before follow's per-seat guard ----------------

def test_the_selection_alarm_waits_inside_the_bound_and_keeps_the_next_pass_baseline(ship):
    ship.choices()
    ship.svc.follow()
    assert ship.svc.working['worker-2'] is False
    attempt = ship.start()
    ship.later(30)
    ship.turn('worker-2', True)
    ship.svc.follow()
    assert ship.lines('held', 'error') == [] and not ship.alarmed(), 'no G line and no alarm inside the bound'
    assert ship.svc.working['worker-2'] is False
    ship.go(attempt)
    ship.svc.follow()
    assert ship.tmux.selected == [('%2', 102)] and not ship.alarmed()


def test_the_selection_alarm_is_the_original_g1_at_the_bound(ship):
    ship.choices()
    ship.svc.follow()
    ship.start()
    ship.later(BOUND - 0.001)
    ship.svc.follow()
    assert ship.lines('held') == [] and not ship.alarmed()
    ship.later(0.001)
    ship.svc.follow()
    [line] = ship.lines('held')
    assert line['error'] == 'worker-2: selection unknown: its start is recorded but not yet given its go; nothing is typed into it'
    assert ship.alarmed()


def test_the_selection_error_carries_the_attempt_and_the_same_words(ship):
    ship.choices()
    attempt = ship.start()
    with pytest.raises(SelectionError) as caught:
        Seat(ship.ship, ship.ship.seat('worker-2'), ship.tmux)
    assert caught.value.undecided == attempt.id
    assert str(caught.value) == f'worker-2: selection unknown: {G1.removeprefix("worker-2: ")}'
    assert type(caught.value) is SelectionError


def test_an_unrelated_selection_error_alarms_as_ever(ship):
    ship.start()
    ship.svc.hold_selection(SelectionError('worker-2', 'worker-2: selection unknown: synthetic'))
    assert ship.lines('held')[0]['error'] == 'worker-2: selection unknown: synthetic' and ship.alarmed()


def test_a_kept_g1_still_names_its_attempt(ship, stable_files):
    """launched() keeps its answer by its files' stamps: the second reading, from the keep, is the same refusal."""
    attempt = ship.start()
    seat = ship.seats['worker-2']
    for _ in range(2):
        with pytest.raises(LaunchUnreadable) as caught:
            seat.launched()
        assert (str(caught.value), caught.value.undecided, type(caught.value)) == (G1, attempt.id, LaunchUnreadable)


# -- the other per-seat readers that hold on a refused launch ------------------------------------------------------

def test_every_seat_guard_step_waits_inside_the_bound(ship):
    attempt = ship.start()
    seat = ship.seats['worker-2']
    for step in ('deliveries', 'fresh_handoffs', 'fresh_after_order', 'refresh_usage', 'failover'):
        with service.Service.seat_guard(ship.svc, step, seat):
            seat.launched()
    assert ship.holds() == {} and ship.lines('error') == []
    ship.later(BOUND)
    with service.Service.seat_guard(ship.svc, 'deliveries', seat):
        seat.launched()
    assert ship.holds() == {('worker-2', 'deliveries'): f'LaunchUnreadable: {G1}'}
    del attempt


def test_a_wait_leaves_an_earlier_hold_of_the_step_as_it_stands(ship):
    seat = ship.seats['worker-2']
    service.Service.seat_hold(ship.svc, 'deliveries', seat, 'an earlier hold')
    ship.start()
    with service.Service.seat_guard(ship.svc, 'deliveries', seat):
        seat.launched()
    assert ship.holds() == {('worker-2', 'deliveries'): 'an earlier hold'}


def test_account_records_waits_inside_the_bound_and_holds_g1_at_it(ship, monkeypatch):
    seat = ship.seats['worker-2']
    ship.start()
    held = []
    monkeypatch.setattr(service.Service, 'seat_hold', lambda svc, step, seat, error: held.append((step, seat.name, str(error))))
    def stop():
        raise RuntimeError('synthetic: the pass goes no further than its readings')
    after = SimpleNamespace(name='stop', pane=stop)  # read after worker-2: ends the pass there
    monkeypatch.setattr(ship.svc.ledger, 'prepare_usage', lambda: None)
    monkeypatch.setattr(service.Service, 'resolved_seats', lambda svc, **kw: [seat, after])
    monkeypatch.setattr(seat, 'pane', lambda: None)
    with pytest.raises(RuntimeError):
        ship.svc.account_records()
    assert ('account_records', 'worker-2', G1) not in held
    ship.later(BOUND)
    with pytest.raises(RuntimeError):
        ship.svc.account_records()
    assert ('account_records', 'worker-2', G1) in held


# -- a G1 that a go (or the gate's own cancel) has overtaken by the time it is weighed ----------------------------

def test_a_g1_overtaken_by_its_go_is_read_again_not_held(ship):
    ship.choices()
    ship.svc.follow()
    attempt = ship.start()
    seat = ship.seats['worker-2']
    with pytest.raises(LaunchUnreadable) as launch_g1:
        seat.launched()
    with pytest.raises(SelectionError) as selection_g1:
        Seat(ship.ship, ship.ship.seat('worker-2'), ship.tmux)
    ship.go(attempt)  # the go lands between the observation and the check
    ship.later(BOUND + 5)  # even past the bound: an attempt already decided raises no stale G1
    ship.svc.hold_selection(selection_g1.value)
    with service.Service.seat_guard(ship.svc, 'follow', seat):
        raise launch_g1.value
    assert ship.lines('held', 'error') == [] and ship.holds() == {} and not ship.alarmed()
    ship.turn('worker-2', True)
    ship.svc.follow()
    assert ship.tmux.selected == [('%2', 102)], 'read again: the decided start is followed'


def test_a_g1_overtaken_by_the_gates_own_cancel_shows_the_cancel_next(ship):
    ship.svc.follow()
    attempt = ship.start()
    seat = ship.seats['worker-2']
    with pytest.raises(LaunchUnreadable) as g1:
        seat.launched()
    ship.later(BOUND)
    attempt.decide(sa.CANCEL)  # the gate at its own limit
    with service.Service.seat_guard(ship.svc, 'follow', seat):
        raise g1.value
    assert ship.holds() == {}
    ship.svc.follow()
    [line] = ship.lines('error')
    assert line['error'] == 'LaunchUnreadable: worker-2: its undecided start was cancelled; it never started (its launch record is still on file)'


def test_damage_after_a_g1_is_no_proof_of_a_decision(ship):
    ship.svc.follow()
    attempt = ship.start()
    seat = ship.seats['worker-2']
    with pytest.raises(LaunchUnreadable) as g1:
        seat.launched()
    (attempt.path / sa.DECISION).write_text('{"not whole')
    assert not sa.decided_since(seat.trusted, attempt.id)
    with service.Service.seat_guard(ship.svc, 'follow', seat):
        raise g1.value
    assert ship.holds() == {('worker-2', 'follow'): f'LaunchUnreadable: {G1}'}
    ship.svc.follow()
    assert 'cannot be read' in ship.lines('error')[-1]['error'], 'the next reading names the damage itself'


def test_an_absent_launch_record_may_wait_but_an_unreadable_one_never(ship):
    attempt = ship.start()
    trusted = ship.seats['worker-2'].trusted
    (trusted / 'launch.json').unlink()
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) == BOUND, 'absent: its own launch may yet be written'
    (trusted / 'launch.json').write_text('{"not whole')
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) is None, 'not whole'
    for other in ('[]', 'null', '"text"', '7'):  # whole JSON, but no launch record: never read as absent
        (trusted / 'launch.json').write_text(other)
        assert sa.undecided_wait(trusted, 'worker-2', attempt.id) is None, other
        assert sa.launch_identity(trusted) is None, 'its other readers read it as they did'
    (trusted / 'launch.json').unlink()
    (trusted / 'launch.json').mkdir()
    assert sa.undecided_wait(trusted, 'worker-2', attempt.id) is None, 'not a file'


# -- the status line: watch's own unresolved and launch steps are unchanged ------------------------------------------

@pytest.mark.parametrize('selection', [False, True], ids=['launch step', 'unresolved step'])
def test_the_status_line_still_names_a_start_inside_the_bound(ship, selection):
    """Only the service's alarm and hold wait; the line names the undecided start in the gate's words, as before."""
    from quarterdeck import watch
    if selection:
        ship.choices()
    ship.start()
    for step in (BOUND - 0.001, 0.001):
        ship.later(step)
        facts, _ = watch.collect(ship.ship, ship.tmux)
        shown = json.dumps([facts.needs_human, facts.unknown, facts.seat_holds])
        assert 'worker-2' in shown and 'not yet given its go' in shown, shown
        if selection:
            assert 'worker-2' in facts.needs_human, shown


def test_go_arriving_during_the_read_releases_the_next_pass(ship, monkeypatch, stable_files):
    """The service sees an undecided start just before the launcher publishes go."""
    seat = ship.seats['worker-2']
    attempt = ship.start()
    decision = sa.Attempt.decision

    def publish_after_read(current):
        made = decision(current)
        if current.id == attempt.id and made is None:
            ship.go(attempt)
        return made

    monkeypatch.setattr(sa.Attempt, 'decision', publish_after_read)
    with pytest.raises(LaunchUnreadable) as caught:
        seat.launched()
    assert caught.value.undecided == attempt.id
    assert decision(attempt)['word'] == sa.GO
    with service.Service.seat_guard(ship.svc, 'deliveries', seat):
        raise caught.value
    assert not ship.holds() and not ship.alarmed()
    assert seat.launched().pane == '%2'


def test_successor_arriving_during_the_read_waits_for_its_own_go(ship, monkeypatch, stable_files):
    seat = ship.seats['worker-2']
    attempt = ship.start()
    ship.go(attempt)
    decision = sa.Attempt.decision
    successors = []

    def replace_after_read(current):
        made = decision(current)
        if current.id == attempt.id and not successors:
            successors.append(ship.start())
        return made

    monkeypatch.setattr(sa.Attempt, 'decision', replace_after_read)
    seat.launched()
    with pytest.raises(LaunchUnreadable) as caught:
        seat.launched()
    assert caught.value.undecided == successors[0].id


def test_a_kept_go_checks_the_launch_time_even_for_the_same_process(ship, monkeypatch, stable_files):
    seat = ship.seats['worker-2']
    ship.go(ship.start())
    launch = seat.launched()
    monkeypatch.setattr(sa, 'ended', lambda made: False)
    # A caller can have read an older record just before the launch file was updated.
    older = replace(launch, at='2001-01-01T00:00:00+00:00')
    with pytest.raises(LaunchUnreadable, match='not the one on file'):
        seat._start_decided(older)
