"""An explicit select whose intent lost its recorded destination is refused in the existing words, launches nothing,
and stays refused through later passes: the surviving explicit pool picks nothing and permits nothing."""
import json

from quarterdeck import relaunch_intent

from tests.integration.test_relaunch_intent_finish import routed, ship  # noqa: F401 (its fixtures)
from tests.integration.test_relaunch_intent_finish import cut_after_down, replacement, wall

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
