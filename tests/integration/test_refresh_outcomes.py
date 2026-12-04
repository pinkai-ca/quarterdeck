"""A refresh's outcome as its use record, its notice and the ship's asking keep it (the judge's traces on 945205f6).

The desk's own start refused after its use is saved stays refused, never 'starting'. On stand-ins: a drydock copy,
the fake harness, a private tmux server. Names are synthetic."""
from __future__ import annotations

from datetime import timedelta

import pytest

from quarterdeck import auto_refresh, handoff_refresh, post, seat as seatmod
from quarterdeck.ship import ShipError

from .test_handoff_refresh import Case, case_seat, ship  # noqa: F401 (fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
STALE = 'its handoff is stale: synthetic'


def refuse_at(stage, case, monkeypatch, why='synthetic hold'):
    """A refusal after the use is saved, at one of the act's later steps."""
    if stage == 'second check':
        monkeypatch.setattr(handoff_refresh, 'check', lambda *a, own=None, **k: (None, why) if own else
                            (case.handoff, None))
    elif stage == 'held':
        monkeypatch.setattr(handoff_refresh, '_disarm_unless_held', lambda seat: why)
    else:  # the start refused before the stop: the old launch still runs
        monkeypatch.setattr(seatmod.Seat, '_fresh',
                            lambda self, *a, **k: (_ for _ in ()).throw(ShipError(why)))


def outcome(case):
    return auto_refresh._outcome(case.ship.runtime, case.store, case.seat, dict(id=case.order.id),
                                 post.now() + timedelta(minutes=1))


@pytest.mark.parametrize('stage', ['second check', 'held', 'refused before the stop'])
def test_a_refusal_of_the_desks_own_start_after_its_use_is_saved_stays_refused(ship, tmux, monkeypatch, stage):
    case = Case(ship, tmux, monkeypatch, name='desk')
    refuse_at(stage, case, monkeypatch)
    said = case.act()
    assert said.startswith(f'refused: desk: not started fresh on request {case.order.id}: ') and 'synthetic hold' in said
    assert 'nothing was ended' in said and f'request {case.order.id} cannot be used again' in said
    assert case.now().launched().pid == case.pid, 'nothing ended'
    [use] = case.uses()
    assert use['phase'] == 'refused' and 'synthetic hold' in use['state'], use
    notice = use['notices'][-1]
    assert notice.startswith('desk stayed on its current conversation: ') and 'synthetic hold' in notice
    assert len(use['notices']) == 2, 'the before line, then the one stayed line'
    lines = handoff_refresh.status(ship, case_seat(ship, tmux))
    assert lines == [notice], 'its settled line, never a start under way or cut short'
    assert not any(m.sender == post.SHIP and m.to == 'desk' for m in case.store.all()), 'no post to its old watch'
    assert outcome(case) == 'refused', 'settled: the ship stops asking, it never waits for a start under way'


def test_a_stale_refusal_of_the_desks_own_start_is_stale_and_gets_its_one_retry(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch, name='desk')
    refuse_at('second check', case, monkeypatch, why=STALE)
    assert case.act().startswith('refused: desk: ')
    [use] = case.uses()
    assert use['phase'] == 'refused' and outcome(case) == 'stale'
