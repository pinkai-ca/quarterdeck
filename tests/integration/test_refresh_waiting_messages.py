"""What the real carriage does with a message whose latest result is withheld, or queued but unread, at a fresh
start: a drydock copy, the fake harness and a private tmux server. Made-up messages only."""
from __future__ import annotations

import json

import pytest

from quarterdeck import post, seat as seatmod, ship as shipmod
from quarterdeck.tmux import Tmux

from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def ship(drydock, tmux, monkeypatch):
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setenv('QD_SHIP', str(drydock))
    return shipmod.load(drydock)


def _row(line):
    try:
        value = json.loads(line)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def waiting(ship, tmux, kind, result, threaded=True):
    seat = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    seat.up()
    wait_for(lambda: seat.is_working() is False)
    store, attempts = post.Store(ship.runtime), post.Attempts(ship.runtime)
    asked = store.new('order', 'worker-1', 'captain', 'synthetic question from worker-1')
    fields = {'re': asked.id} if threaded and kind in ('report', 'answer') else {}
    message = store.new(kind, 'captain', 'worker-1', f'synthetic {kind} body', **fields)
    attempts.close(attempts.open(message, 'worker-1', None, None, None), result)
    return seat, store, attempts, message


@pytest.mark.parametrize('threaded', [True, False])
@pytest.mark.parametrize('result', ['withheld', 'queued'])
@pytest.mark.parametrize('kind', ['order', 'question', 'report', 'answer'])
def test_a_waiting_message_reaches_the_new_conversation_once(ship, tmux, kind, result, threaded):
    if not threaded and kind in ('order', 'question'):
        pytest.skip('an order or question is its own thread')
    seat, store, attempts, message = waiting(ship, tmux, kind, result, threaded=threaded)
    was_open = store.is_open(message)
    seat.fresh()
    after = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    opening = json.loads((after.trusted / 'launch.json').read_text())['argv'][-1]
    # A message is carried by the one index row that names it: as that row's own id, or, for a reply, in its thread
    # row's amendments, active, awaiting or withheld list, which the new conversation reads whole with qd thread.
    carried = sum(1 for line in opening.split('\n') for row in [_row(line)]
                  if row.get('id') == message.id or any(message.id in (row.get(field) or ())
                                                        for field in ('amendments', 'active', 'awaiting', 'withheld')))
    fresh = post.Attempts(ship.runtime)
    latest = fresh.latest('worker-1').get(message.id)
    again = [m.id for m in fresh.undelivered(post.Store(ship.runtime), 'worker-1')]
    print(f'\n[{kind} {result}] in the launch {carried} time(s); latest receipt {latest}; '
          f'offered again: {message.id in again}; open before {was_open}, after {post.Store(ship.runtime).is_open(message)}')
    assert carried == 1 and latest == 'launch' and message.id not in again
    assert post.Store(ship.runtime).is_open(message) == was_open


@pytest.mark.parametrize('result', ['withheld', 'queued'])
@pytest.mark.parametrize('kind', ['order', 'report'])
def test_a_start_that_fails_after_the_stop_leaves_the_message_for_the_next_start(ship, tmux, monkeypatch, kind, result):
    from quarterdeck.ship import ShipError
    seat, store, attempts, message = waiting(ship, tmux, kind, result)
    real = seatmod.Seat._up
    monkeypatch.setattr(seatmod.Seat, '_up', lambda self, *a, **k: (_ for _ in ()).throw(ShipError('synthetic')))
    with pytest.raises(ShipError):
        seat.fresh()
    assert post.Attempts(ship.runtime).latest('worker-1').get(message.id) == result, 'no receipt for a failed start'
    monkeypatch.setattr(seatmod.Seat, '_up', real)
    down = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    down.up(resume=False)
    opening = json.loads((down.trusted / 'launch.json').read_text())['argv'][-1]
    carried = sum(1 for line in opening.split('\n') for row in [_row(line)]
                  if row.get('id') == message.id or any(message.id in (row.get(field) or ())
                                                        for field in ('amendments', 'active', 'awaiting', 'withheld')))
    assert carried == 1 and post.Attempts(ship.runtime).latest('worker-1').get(message.id) == 'launch'
