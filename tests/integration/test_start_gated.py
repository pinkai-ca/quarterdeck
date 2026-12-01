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
