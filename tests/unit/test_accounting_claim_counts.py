"""Fixed accounting reasons and key counts, with synthetic turns and inventories only."""

from pathlib import Path

import pytest

from .test_accounting_retained_owners import require_full
from .test_accounting_scoped_jobs import change, world  # noqa: F401
from .test_accounting_stitched import ALPHA, BETA, full_then_retry


def claims(e):
    e.service.ship.seats = dict.fromkeys([*e.service.ship.seats, 'declared'])
    for name in ('former', 'declared', 'mixed'):
        record = str(e.runtime / name)
        Path(record).write_text('synthetic')
        e.db.execute('INSERT INTO turns VALUES (?,?)', (record, name))
        if name == 'mixed':
            e.inventory[1]['sources'].append((record, 'fake', None, False))
    e.db.commit()


def test_all_three_owner_classes_reach_refusal_and_next_decision(world):
    e = world
    claims(e)
    logs = []
    e.service.log = lambda event, **data: logs.append((event, data))
    full_then_retry(e, during_retry=[lambda: change(e.runtime / 'former')])
    require_full(e)
    split = {'retired-record': 1, 'retired-wal': 1, 'mixed-record': 1, 'mixed-wal': 1,
             'outside-record': 1, 'outside-wal': 1}
    assert logs == [('accounting-stitch-refused', dict(classes=['record-owner'],
                                                      counts={'dirty-outside': 6}, claims=split))]
    assert e.gate.decision['claim-counts'] == e.gate.decision['previous-job']['claim-counts'] == split
    assert all(type(value) is int for value in e.gate.decision['claim-counts'].values())
    assert e.gate.decision['changed-claims-without-route'] == 1


@pytest.mark.parametrize('phase', ['choose', 'finish'])
def test_count_changed_keys_individually_at_selection_and_completion(world, phase):
    e = world
    claims(e)
    assert e.begin()
    e.finish()
    assert not e.gate.allowed(e.service)
    if phase == 'finish':
        change(e.paths[ALPHA])
        assert e.gate.allowed(e.service) and e.gate.scope == {ALPHA}
        assert e.begin({ALPHA})
    change(e.runtime / 'former')
    (e.runtime / 'mixed-wal').touch()
    change(e.runtime / 'declared')
    if phase == 'finish':
        e.finish({ALPHA})
        assert e.gate.previous['partition-certified'] == 0
    assert e.gate.allowed(e.service) and e.gate.scope is None
    assert e.gate.decision['changed-claims-without-route'] == 1
    assert e.gate.decision['claim-counts'] == {
        'retired-record': 1, 'retired-wal': 0, 'mixed-record': 0, 'mixed-wal': 1,
        'outside-record': 1, 'outside-wal': 0}
    assert e.begin()
    e.finish()
    assert not e.gate.allowed(e.service)
    e.clock.mono = e.gate.due
    assert e.gate.allowed(e.service) and e.gate.scope is None
    assert e.gate.decision['backstop'] == 1 and 'claim-counts' not in e.gate.decision


def test_lost_scoped_certificate_is_distinct_from_no_certificate(world):
    e = world
    e.gate.reject()
    assert e.gate.allowed(e.service) and e.gate.decision['no-completed-certificate'] == 1
    assert e.begin()
    e.finish()
    change(e.paths[BETA])
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
    assert e.begin({BETA})
    e.finish({BETA}, committed=False)
    assert e.gate.previous['lost-certificate-after-scoped-reset'] == 1
    assert e.gate.allowed(e.service) and e.gate.scope is None
    assert e.gate.decision['lost-certificate-after-scoped-reset'] == 1
