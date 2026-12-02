"""An explicit select whose intent lost its recorded destination is refused in the existing words, launches nothing,
and stays refused through later passes: the surviving explicit pool picks nothing and permits nothing."""
import json
from types import SimpleNamespace

import pytest

from quarterdeck import relaunch_intent, seat as seatmod

from tests.integration.test_relaunch_intent_finish import routed, ship  # noqa: F401 (its fixtures)
from tests.integration.test_relaunch_intent_finish import cut_after_down, leave, replacement, wall

REASON = 'its destination pool was not recorded'


def test_a_lost_destination_is_refused_once_and_stays_refused(routed, monkeypatch):
    svc, seat, _ = routed
    journal, data = cut_after_down(svc, seat, lambda: svc.select(seat, 'second'), monkeypatch, automatic=False)
    assert data['explicit_act'] is True and data['explicit_pool'] == 'second'
    seat.move_to('third')
    wall(svc, 'second')
    del data['destination']
    journal.write_text(json.dumps(data))
    logs = []
    with replacement(svc) as successor:
        successor.log = lambda event, **fields: logs.append((event, fields))
        successor.relaunch_intents()
        refused = json.loads(journal.read_bytes())
        assert refused['phase'] == relaunch_intent.FAILED and refused['error'] == REASON
        assert refused['explicit_pool'] == 'second' and 'destination' not in refused
        for _ in range(2):  # the follow-up passes read it again and leave it for a person
            successor.relaunch_intents()
        assert json.loads(journal.read_bytes()) == refused
        recovered = successor.seat(seat.name)
        assert not recovered.is_up and recovered.pool.name == 'third'
        lines = relaunch_intent.status(successor.ship, {seat.name: recovered})  # as watch gives it
        assert any(REASON in line for line in lines), lines
    intents = [fields for event, fields in logs if event == 'relaunch-intent']
    assert [fields['outcome'] for fields in intents] == ['refused'] and intents[0]['reason'] == REASON


@pytest.mark.parametrize('kind', ['relaunch', 'after-order', 'server-recovery'])
def test_a_one_pool_explicit_intent_without_its_destination_never_reaches_a_start(ship, tmux, monkeypatch, kind):
    """On a one-pool seat these kinds need no destination, yet an explicit move recorded one beside its explicit pool:
    with that destination gone, the surviving marker is refused in the same words, and nothing starts."""
    name = 'worker-1'
    assert len(ship.seat(name).pools) == 1
    assert not relaunch_intent._destination_required(ship.seat(name), {'kind': kind})
    starts = []
    monkeypatch.setattr(seatmod.Seat, '_up', lambda seat, *args, **kwargs: starts.append(seat.name))
    monkeypatch.setattr(seatmod.Seat, '_up_on_recorded_pool', lambda seat, *a, **k: starts.append(seat.name))
    pool = ship.seat(name).pools[0]
    leave(ship, name, explicit_act=True, explicit_pool=pool)  # the helper's 'after-order' intent, then its kind
    left = relaunch_intent.path(ship.runtime, name)
    left.write_text(json.dumps({**json.loads(left.read_bytes()), 'kind': kind}) + '\n')
    logs = []
    finisher = SimpleNamespace(runtime=ship.runtime, ship=ship, log=lambda event, **data: logs.append((event, data)),
                               seat=lambda seat: seatmod.Seat(ship, ship.seat(seat), tmux))
    relaunch_intent.finish(finisher)
    relaunch_intent.finish(finisher)  # a later pass reads it again and leaves it
    assert starts == [], 'no start of any kind'
    data = json.loads(relaunch_intent.path(ship.runtime, name).read_bytes())
    assert data['phase'] == relaunch_intent.FAILED and data['error'] == REASON
    assert [fields['outcome'] for _, fields in logs] == ['refused']
