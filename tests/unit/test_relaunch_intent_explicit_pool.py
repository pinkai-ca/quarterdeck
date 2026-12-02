"""An explicit move's intent names its pool twice: in its recorded destination and as its explicit pool. Where the
destination is gone, the intent is still read, so the finisher can refuse it in its own words; every other mismatch
or malformed form is refused as before."""
import json

import pytest

from quarterdeck import relaunch_intent
from quarterdeck.ship import ShipError

SEAT = 'synthetic-seat'
DESTINATION = {'pool': 'second', 'harness': 'fake'}


def intent(**changes):
    data = dict(version=1, seat=SEAT, kind='select', resume=True, at='2032-04-05T06:07:00+00:00',
                phase=relaunch_intent.RELAUNCHING, owner={'pid': 4242, 'start': '1234'}, before=None,
                explicit_act=True, source_program='fake', destination=dict(DESTINATION), explicit_pool='second')
    data.update(changes)
    return {key: value for key, value in data.items() if value is not ...}


@pytest.mark.parametrize('changes, accepted', [
    ({}, True),  # the explicit pool is the recorded destination's
    ({'destination': ...}, True),  # its destination is gone: read, so the finisher refuses it
    ({'destination': ..., 'phase': relaunch_intent.FAILED, 'error': 'its destination pool was not recorded'}, True),
    ({'destination': {'pool': 'third', 'harness': 'fake'}}, False),  # another pool
    ({'destination': {'pool': 'second'}}, False),  # a malformed destination
    ({'destination': ..., 'explicit_pool': 7}, False),
    ({'destination': ..., 'explicit_pool': ''}, False),
    ({'destination': ..., 'explicit_act': False}, False),  # an explicit pool without an explicit act
    ({'destination': ..., 'explicit_act': ...}, False),
    ({'explicit_act': 'yes'}, False),
], ids=['matching', 'destination-gone', 'refused-and-reread', 'other-pool', 'malformed-destination',
        'pool-not-text', 'pool-empty', 'not-explicit', 'act-missing', 'act-not-bool'])
def test_an_explicit_pool_is_read_only_beside_its_own_destination_or_none(tmp_path, changes, accepted):
    folder = relaunch_intent.folder(tmp_path)
    folder.mkdir(parents=True)
    (folder / f'{SEAT}.json').write_text(json.dumps(intent(**changes)))
    if accepted:
        assert relaunch_intent.read(tmp_path, f'{SEAT}.json', {SEAT})['seat'] == SEAT
    else:
        with pytest.raises(ShipError, match='not an intent this service wrote'):
            relaunch_intent.read(tmp_path, f'{SEAT}.json', {SEAT})
