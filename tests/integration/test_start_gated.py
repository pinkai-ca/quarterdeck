"""A seat starts only through its gate (start_attempt, start_gate): real starts of the fake program on the drydock, on
the test's private tmux server. A test ends or checks only what it started itself."""
from __future__ import annotations

import pytest

from quarterdeck import seat as seatmod, ship as shipmod, start_attempt as sa
from quarterdeck.ship import ShipError

from .waiting import wait_for


@pytest.fixture
def seat(drydock, tmux):
    ship = shipmod.load(drydock)
    return seatmod.Seat(ship, ship.seat('worker-1'), tmux)


def live_panes(tmux):
    if not tmux.sessions():
        return set()
    rows = tmux.run('list-panes', '-a', '-F', '#{pane_id} #{pane_dead}').splitlines()
    return {row.split()[0] for row in rows if row.split()[1] == '0'}


def test_a_start_goes_through_its_gate_and_its_record_names_the_program(seat, tmux):
    seat.up(resume=False)
    launched = seat.launched()
    newest = sa.latest(seat.trusted)
    made = newest.decision()
    assert made['word'] == sa.GO and made['pane'] == launched.pane and made['pid'] == launched.pid
    assert made['start'] == launched.start and made['launch'] == sa.launch_digest(seat.trusted)
    assert not (newest.path / sa.COMMAND).exists(), 'the gate took its command'
    wait_for(lambda: seat.is_working() is False)


class Killed(BaseException):
    pass


def test_a_start_killed_before_its_decision_never_starts_and_the_next_start_cancels_it(seat, tmux, monkeypatch):
    real = sa.Attempt.decide

    def killed(self, word, facts=None):
        raise Killed('qd killed before its decision')  # no decision at all: not even its own cancel
    monkeypatch.setattr(sa.Attempt, 'decide', killed)
    with pytest.raises(Killed):
        seat.up(resume=False)
    monkeypatch.setattr(sa.Attempt, 'decide', real)
    first = sa.latest(seat.trusted)
    assert first.decision() is None, 'undecided: its gate waits'
    gate_panes = live_panes(tmux)
    assert gate_panes, 'the gate runs in its window'
    again = seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux)
    again.up(resume=False)  # settles the first: cancel wins; once its own 'go' is on file, the first is pruned
    assert not first.path.exists(), 'pruned: only a cancelled, retired or earlier-boot attempt goes'
    wait_for(lambda: not (live_panes(tmux) & gate_panes), 10)  # the first gate read 'cancel' and exited
    assert len(live_panes(tmux)) == 1, 'exactly one program: the second start\'s'


def test_an_open_that_fails_is_cancelled_at_once(seat, tmux, monkeypatch):
    def broken(*args, **kwargs):
        raise ShipError('synthetic: the window could not be opened')
    monkeypatch.setattr(seatmod.Seat, '_open_window', broken)
    with pytest.raises(ShipError):
        seat.up(resume=False)
    assert sa.latest(seat.trusted).decision()['word'] == sa.CANCEL


def test_a_hold_refuses_before_the_stop_and_the_program_runs_on(seat, tmux):
    seat.up(resume=False)
    wait_for(lambda: seat.is_working() is False)
    launched = seat.launched()
    held = sa.begin(seat.trusted, 'worker-1', server=None, copy=None, command=b'[]')
    import os  # its 'go' names this test's own process, which runs: its record missing, it holds (fix 3)
    held.decide(sa.GO, dict(launch='a launch record that is gone', pane='%0', pid=os.getpid(),
                            start=seatmod.process_start(os.getpid()), at='2001-01-01T00:00:00+00:00',
                            boot=sa.boot_id()))
    again = seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux)
    with pytest.raises(ShipError, match='nothing was ended'):
        again._relaunch_down()
    assert tmux.pane(launched.pane) is not None and not tmux.pane(launched.pane).dead, 'the old program runs on'


def test_the_services_finish_of_a_start_killed_before_its_decision_starts_one_program(seat, tmux, monkeypatch):
    """Before the gate, a service's own fresh start killed between its window and its launch, then the next
    service's finish, opened a second program. Through the gate the cut start never goes, the finish cancels it, and
    exactly one program runs."""
    import json
    from types import SimpleNamespace
    from quarterdeck import relaunch_intent, shutdown
    seat.up(resume=False)
    wait_for(lambda: seat.is_working() is False)
    real = sa.Attempt.decide

    def killed(self, word, facts=None):
        raise Killed('the service killed between its window and its decision')
    with monkeypatch.context() as cut:
        cut.setattr(sa.Attempt, 'decide', killed)
        cut.setattr(relaunch_intent, '_remove', lambda *_: None)  # a kill skips the section's cleanup
        with shutdown.Stop(seat.ship.runtime).installed(), pytest.raises(Killed):
            with relaunch_intent.section(None, seat, 'relaunch', resume=False):
                seat.fresh()
    assert sa.latest(seat.trusted).decision() is None, 'cut before its decision'
    dead = json.loads(relaunch_intent.path(seat.ship.runtime, 'worker-1').read_bytes())['owner']
    monkeypatch.setattr(relaunch_intent, '_gone', lambda owner: owner == dead)
    logs = []
    service = SimpleNamespace(runtime=seat.ship.runtime, ship=seat.ship,
                              seat=lambda name: seatmod.Seat(seat.ship, seat.ship.seat(name), tmux),
                              log=lambda event, **data: logs.append((event, data.get('phase') or data.get('outcome'))))
    relaunch_intent.finish(service)
    assert ('relaunch', 'finished') in logs
    wait_for(lambda: len(live_panes(tmux)) == 1, 10)  # the cut start's gate read 'cancel' and exited
    assert len(live_panes(tmux)) == 1, 'exactly one program: the finish\'s'


def killed_start(seat, monkeypatch):
    """A start of ``seat`` killed between its launch record and its decision: its gate waits."""
    real = sa.Attempt.decide

    def killed(self, word, facts=None):
        raise Killed('qd killed before its decision')
    monkeypatch.setattr(sa.Attempt, 'decide', killed)
    with pytest.raises(Killed):
        seat.up(resume=False)
    monkeypatch.setattr(sa.Attempt, 'decide', real)
    assert sa.latest(seat.trusted).decision() is None
    return sa.latest(seat.trusted)


def test_qd_down_cancels_an_undecided_start_and_says_so(seat, tmux, monkeypatch):
    first = killed_start(seat, monkeypatch)
    gate_panes = live_panes(tmux)
    proof = seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux).down()
    assert proof.startswith('worker-1: its undecided start was cancelled; it never started')
    assert first.decision()['word'] == sa.CANCEL
    wait_for(lambda: not (live_panes(tmux) & gate_panes), 10)
    assert seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux).launched() is None


def test_status_says_a_start_is_not_decided_and_reads_on(seat, tmux, monkeypatch):
    from quarterdeck import watch
    killed_start(seat, monkeypatch)
    text = '\n'.join(watch.render_table(watch.status_reading(seat.ship, tmux)))
    assert 'its start is recorded but not yet given its go; nothing is typed into it' in text, text
    line = watch.line(seat.ship, tmux)
    assert 'worker-1' in line, f'the ship\'s status line names the held seat: {line}'  # law: nothing-waits-silently


def test_a_record_written_in_place_after_go_still_starts_the_program(seat, tmux, monkeypatch):
    """Fix 1: an update in place between 'go' and the gate's check (an opening's notice, an answered question) changes
    the record's digest but not its identity; the gate checks the identity, so the program starts. The 'go' here is
    given the digest from before the write, which is the state of exactly that race."""
    from dataclasses import replace
    from quarterdeck import trusted_files
    real_go = seatmod.Seat._go

    def written_first(self, attempt, pane, launched):
        before = sa.launch_digest(self.trusted)
        replace(launched, notice='synthetic: written in place after go').write(self.trusted / trusted_files.LAUNCH)
        with monkeypatch.context() as stale:
            stale.setattr(sa, 'launch_digest', lambda trusted: before)
            return real_go(self, attempt, pane, launched)
    monkeypatch.setattr(seatmod.Seat, '_go', written_first)
    seat.up(resume=False)
    monkeypatch.setattr(seatmod.Seat, '_go', real_go)
    made = sa.latest(seat.trusted).decision()
    assert made['word'] == sa.GO and made['launch'] != sa.launch_digest(seat.trusted), 'the digest changed after go'
    wait_for(lambda: seat.is_working() is False)
    launched = seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux).launched()
    assert launched.notice == 'synthetic: written in place after go' and launched.pid == made['pid']
    assert not (sa.latest(seat.trusted).path / sa.COMMAND).exists(), 'the gate took its command and went'


@pytest.mark.parametrize('how', ['down', 'restart'])
def test_a_retirement_marks_its_own_attempt_when_a_later_start_was_cut_short(seat, tmux, monkeypatch, how):
    """Fix 2: up on attempt A, then a later start B cut short before its window opened, so B is newest and undecided
    (G1). A down or a restart cancels B and retires A's launch: A, whose 'go' names that launch, gets the mark, so
    nothing holds afterwards."""
    seat.up(resume=False)
    wait_for(lambda: seat.is_working() is False)
    if how == 'restart':  # one turn, so its conversation can be resumed
        tmux.paste(seat.pane().id, 'work')
        tmux.keys(seat.pane().id, 'Enter')
        wait_for(lambda: seat.is_working() is True)
        wait_for(lambda: seat.is_working() is False, 20)
    first = sa.latest(seat.trusted)
    # B: a start cut short after its attempt and before its window: its folder and 'latest', undecided, no window.
    sa.begin(seat.trusted, 'worker-1', server=None, copy=None, command=b'[]')
    later = sa.latest(seat.trusted)
    assert later.id != first.id and later.decision() is None
    with pytest.raises(seatmod.LaunchUnreadable, match='worker-1: its start is recorded but not yet given its go; nothing is typed into it'):
        seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux).launched()
    again = seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux)
    if how == 'down':
        again.down()
        assert first.retired() is not None, 'the attempt whose go names the retired launch has the mark'
        assert seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux).launched() is None
    else:
        again.restart()
        wait_for(lambda: len(live_panes(tmux)) == 1, 10)
        assert seatmod.Seat(seat.ship, seat.ship.seat('worker-1'), tmux).launched() is not None
    assert (not later.path.exists()) if how == 'restart' else later.decision()['word'] == sa.CANCEL, \
        'cancelled; after the restart\'s own go, pruned'
    assert sa.settle(seat.trusted) == [], 'no hold afterwards'


def test_a_start_whose_process_start_cannot_be_read_never_goes(seat, tmux, monkeypatch):
    """_go refuses a start it cannot check: a window whose first process has no start to read (a made-up pid, as a
    stand-in's) never gets 'go', and its attempt ends cancelled. tests/gate_stand_in.made_up_go makes that 'go' only
    for a test that models the window, and changes nothing here."""
    from quarterdeck.tmux import Pane
    made_up = Pane('%999', 'Crew', 'worker-1', 2 ** 22 + 7, 80, 24, False, False, None)
    monkeypatch.setattr(seatmod.Seat, '_open_window', lambda self, argv, env, path, attempt=None: made_up)
    with pytest.raises(ShipError, match='its start cannot be checked; nothing was started'):
        seat.up(resume=False)
    assert sa.latest(seat.trusted).decision()['word'] == sa.CANCEL
