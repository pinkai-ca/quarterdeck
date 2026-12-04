"""A refresh's outcome as its use record, its notice and the ship's asking keep it (the judge's traces on 945205f6).

The desk's own start refused after its use is saved stays refused, never 'starting'; a second stale refusal of the
ship's own asking says the allowance is spent, and a first one that it asks again. On stand-ins: a drydock copy, the
fake harness, a private tmux server; the journal is a real file. Names are synthetic."""
from __future__ import annotations

from datetime import timedelta

import pytest

from quarterdeck import auto_refresh, compaction, handoff_refresh, post, seat as seatmod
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


def journal(case, earlier):
    """The seat's compaction journal with the ship's receipt: EARLIER requests, then this one."""
    requests = [dict(id=f'ord-earlier-{n}') for n in range(earlier)] + [dict(id=case.order.id)]
    compaction.save(case.ship.runtime, case.name, dict(compaction.new(), auto=dict(requests=requests)))


def automatic_act(case):
    case.service.request_metadata = {'created_at': post.now().isoformat()}
    return handoff_refresh.act(case.service, dict(seat=case.name, order=case.order.id, why='compactions', count=2,
                                                  asker=post.SHIP))


SPENT = ('It was asked for its handoff twice in this conversation; not asked again until a restart or a fresh '
         'start.')


@pytest.mark.parametrize('name', ['worker-1', 'desk'])
@pytest.mark.parametrize('earlier, words', [(0, handoff_refresh.STALE_NEXT), (1, SPENT)])
def test_a_stale_refusal_says_whether_the_ship_asks_again(ship, tmux, monkeypatch, name, earlier, words):
    case = Case(ship, tmux, monkeypatch, name=name)
    journal(case, earlier)
    refuse_at('second check', case, monkeypatch, why=STALE)
    said = automatic_act(case)
    assert said.startswith(f'refused: {name}: not started fresh on request {case.order.id}: {STALE}; nothing was ended')
    [use] = case.uses()
    if name == 'desk':
        notice = use['notices'][-1]
        assert handoff_refresh.status(ship, case_seat(ship, tmux)) == [notice]
    else:
        [notice] = [m.body for m in case.store.all() if m.sender == post.SHIP and m.to == 'desk'
                    and 'stayed on its current conversation' in m.body]
    assert notice.startswith(f'{name} stayed on its current conversation: {STALE}. {words} '), notice
    other = SPENT if words == handoff_refresh.STALE_NEXT else handoff_refresh.STALE_NEXT
    assert other not in notice and handoff_refresh.NO_RETRY not in notice
    assert use['phase'] == 'refused' and outcome(case) == 'stale'


def test_a_stale_refusal_whose_receipt_cannot_be_read_claims_no_next_step(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    refuse_at('second check', case, monkeypatch, why=STALE)  # no journal: the receipt is not there to read
    automatic_act(case)
    [notice] = [m.body for m in case.store.all() if m.sender == post.SHIP and m.to == 'desk'
                and 'stayed on its current conversation' in m.body]
    assert handoff_refresh.STALE_NEXT not in notice and SPENT not in notice
    assert f'{STALE}. Whether the ship asks it for a new handoff again cannot be read. ' in notice, notice
