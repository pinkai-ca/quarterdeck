"""The act's own notices date its start, on a controlled clock: a start whose after line is sent within ten minutes
carries no label, one sent later says it is late, and the before line, the after line and the fresh desk's opening
all give the same start, the use record's own time. On stand-ins: a drydock copy, the fake harness, a private tmux
server. Names are synthetic."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from quarterdeck import handoff_refresh, post, seat as seatmod

from .test_handoff_refresh import Case, ship  # noqa: F401 (fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def clocked(monkeypatch, case, took):
    """post.now as a controlled clock: it stands still at the act's start, and the start itself takes TOOK."""
    clock = dict(now=post.now())
    monkeypatch.setattr(post, 'now', lambda: clock['now'])
    real = seatmod.Seat._fresh

    def fresh(self, *a, **k):
        clock['now'] += took
        return real(self, *a, **k)
    monkeypatch.setattr(seatmod.Seat, '_fresh', fresh)
    return clock


@pytest.mark.parametrize('took, late', [(timedelta(minutes=2), False), (timedelta(minutes=10), False),
                                        (timedelta(minutes=10, seconds=1), True), (timedelta(hours=3), True)])
def test_the_after_line_dates_its_start_and_says_when_it_is_late(ship, tmux, monkeypatch, took, late):
    case = Case(ship, tmux, monkeypatch)
    clock = clocked(monkeypatch, case, took)
    start = clock['now']
    assert case.act().startswith(handoff_refresh.started_line('worker-1', case.order.id))
    [use] = case.uses()
    assert datetime.fromisoformat(use['at']) == start, 'the start is the use record\'s own time'
    shown = handoff_refresh.shown(start)
    desk = [m.body for m in case.store.all() if m.sender == post.SHIP and m.to == 'desk']
    [before] = [body for body in desk if 'starts fresh now' in body]
    [after] = [body for body in desk if 'started fresh (its fresh start began at' in body]
    assert before.startswith(f'worker-1 starts fresh now, at {shown}, on request {case.order.id}, ')
    assert after.startswith(f'worker-1 started fresh (its fresh start began at {shown}); its handoff is not yet confirmed')
    label = f'This notice is late: sent at {handoff_refresh.shown(start + took)}.'
    assert (label in after) is late, after
    assert 'late' not in before, 'the before line is sent at its start'
    assert use['notices'][-1] == after.split(' (request ')[0], 'the record keeps the same line'


def test_the_fresh_desks_opening_gives_the_same_start(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch, name='desk')
    clock = clocked(monkeypatch, case, timedelta(minutes=1))
    start = clock['now']
    staged = []
    real = seatmod.Seat._fresh

    def seen(self, *a, **k):
        staged.extend(self.staged_notices)
        return real(self, *a, **k)
    monkeypatch.setattr(seatmod.Seat, '_fresh', seen)
    case.act()
    shown = handoff_refresh.shown(start)
    assert staged[0].startswith(f'desk starts fresh now, at {shown}, ')
    assert staged[1] == f'desk started fresh (its fresh start began at {shown}); its handoff is not yet confirmed in its new conversation.'
    assert not any(m.sender == post.SHIP and m.to == 'desk' for m in case.store.all()), 'no post to its old watch'
