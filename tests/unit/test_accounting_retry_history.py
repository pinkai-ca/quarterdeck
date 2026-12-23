"""Historical claims when the same reader moves again during its retry. Synthetic gate calls only."""

from pathlib import Path

import pytest

from quarterdeck import accounting_history
from .test_accounting_retired_claims import FORMER, history
from .test_accounting_scoped_jobs import scopes_of, world  # noqa: F401
from .test_accounting_stitched import ALPHA, BETA, moved


def begin(e, scope):
    """Follow the Driver's order, including the reading before inventory collection."""
    gate = e.gate
    assert gate.allowed(e.service, retry=scope is not None)
    if scope is None:
        assert gate.scope is None
    else:
        assert gate.decision['retry'] == 1
    gate.taken(scope)
    gate.begin(e.service)
    inventory = [item for item in e.inventory if scope is None or item['name'] in scope]
    gate.configure(e.service, inventory, scope)
    assert gate.confirm(e.service, [path for item in inventory for path, *_ in item['sources']])
    return {**scopes_of(gate), **dict.fromkeys(gate.started.retired, 'historical-scope')}


def continuation(e, *, discarded=0, transient=None, final_scope='historical-scope'):
    """Move ALPHA in the full job and in each discarded retry. Only the last retry reads it whole."""
    gate, p = e.gate, e.gate.partitions
    e.clock.mono = 1000.0  # the fixture's initial full certificate is due
    scopes = begin(e, None)
    moved(e, ALPHA)
    gate.finish(e.service, e.db.total_changes, full=False, committed=False, reset=True,
                moved={ALPHA}, scopes=scopes)
    pending = p.pending
    assert pending['retry'] == {ALPHA} and not pending['reset']
    assert pending['readings'][0][2] == {BETA}

    for attempt in range(discarded):
        scopes = begin(e, {ALPHA})
        before = e.db.total_changes
        with e.db:
            e.db.execute("INSERT INTO output VALUES ('committed slice')")
        moved(e, ALPHA)
        if transient == 'scope':
            scopes[FORMER] = 'different'
        if transient == 'wal':
            transient_wal = Path(next(iter(gate.started.history)) + '-wal')
            transient_wal.write_text('visible at the discarded end only')
        gate.finish(e.service, before, full=False, committed=False, reset=True, scopes=scopes)
        if transient == 'wal':
            transient_wal.unlink()
        assert p.pending is pending and pending['reset'] and pending['discarded'] == attempt + 1
        assert len(pending['readings']) == len(pending['scopes']) == len(pending['owners']) == 1
        assert p.baseline is None and not p.marks

    scopes = begin(e, {ALPHA})
    if FORMER in scopes:
        scopes[FORMER] = final_scope
    gate.finish(e.service, e.db.total_changes, full=False, committed=True, emptied=True, scopes=scopes)
    assert p.pending is None and len(pending['readings']) == 2
    assert pending['readings'][1][2] == {ALPHA}
    return pending


def check_refusal(e, logs, count, reason):
    split = {'retired-record': count, 'retired-wal': count, 'mixed-record': 0, 'mixed-wal': 0,
             'outside-record': 0, 'outside-wal': 0}
    counts = {'dirty-outside': count * 2, reason: count}
    assert logs == [('accounting-stitch-refused', dict(classes=['record-owner'], counts=counts, claims=split))]
    gate = e.gate
    assert gate.previous['stitched'] == gate.previous['partition-certified'] == 0
    assert gate.partitions.baseline is None and not gate.partitions.marks
    assert gate.allowed(e.service) and gate.scope is None
    assert gate.decision['changed-claims-without-route'] == 1
    assert gate.decision['claim-counts'] == gate.decision['previous-job']['claim-counts'] == split
    assert gate.decision['previous-job']['record-owner-counts'] == counts


@pytest.mark.parametrize(('discarded', 'changed_scope'), [(0, False), (1, False), (2, False), (0, True)])
def test_discarded_retry_and_changed_historical_scope_share_the_split_but_differ_in_reason(world, discarded, changed_scope):
    e = world
    first = history(e, folder=True)
    paths = [first, *(first.with_name(f'prior-{n}') for n in range(1, 182))]
    with e.db:
        for path in paths[1:]:
            path.write_text('synthetic history')
            e.db.execute('INSERT INTO turns VALUES (?,?)', (str(path), FORMER))
    logs = []
    e.service.log = lambda event, **fields: logs.append((event, fields))
    final_scope = 'changed' if changed_scope else 'historical-scope'
    pending = continuation(e, discarded=discarded, final_scope=final_scope)
    facts = pending['readings'][0][0].history
    assert set(facts) == set(map(str, paths))
    assert all(r.history == facts for leg in pending['readings'] for r in leg[:2])
    assert (pending['scopes'][0] != pending['scopes'][1]) == changed_scope
    assert pending['owners'][0] == pending['owners'][1]
    assert pending['reset'] is bool(discarded)
    if discarded or changed_scope:
        reason = 'history-retry-discarded' if discarded else 'history-owner-scope-changed'
        check_refusal(e, logs, len(paths), reason)
    else:
        assert e.gate.previous['stitched'] == 1 and not logs
        for key in facts:
            assert e.gate.partitions.marks[key] and e.gate.partitions.marks[key + '-wal'] is None
        assert not e.gate.allowed(e.service)


def test_repeated_reset_without_history_can_still_stitch_and_count_own_writes(world):
    e = world
    pending = continuation(e, discarded=2)
    assert pending['discarded'] == 2
    assert e.gate.previous['stitched'] == 1 and e.gate.partitions.baseline is not None
    assert not e.gate.allowed(e.service)


@pytest.mark.parametrize('transient', ['scope', 'wal'])
def test_discarded_boundary_can_disagree_even_when_surviving_evidence_matches(world, monkeypatch, transient):
    e = world
    path = str(history(e, folder=True))
    logs, observed = [], []
    e.service.log = lambda event, **fields: logs.append((event, fields))
    observe = accounting_history.observe

    def record(*args):
        reading = observe(*args)
        observed.append(reading.history[path])
        return reading

    monkeypatch.setattr(accounting_history, 'observe', record)
    pending = continuation(e, discarded=1, transient=transient)
    assert len(observed) == 6
    assert observed[0] == observed[1] == observed[2] == observed[4] == observed[5]
    assert (observed[3] != observed[0]) == (transient == 'wal')
    assert [s[FORMER] for s in pending['scopes']] == ['historical-scope'] * 2
    check_refusal(e, logs, 1, 'history-retry-discarded')
