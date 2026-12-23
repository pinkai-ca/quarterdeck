"""The first lost comparison for each historical claim, separate from the decision to refuse."""

from dataclasses import replace

import pytest

from quarterdeck import accounting_history, record_location
from .test_accounting_retired_claims import FORMER, history
from .test_accounting_retry_history import continuation
from .test_accounting_scoped_jobs import world  # noqa: F401
from .test_accounting_stitched import ALPHA, BETA, full_then_retry


@pytest.fixture
def span(world):
    """Start each comparison from two actual accepted proofs with four matching boundaries."""
    e = world
    path = history(e, folder=True)
    other = path.with_name('another')
    other.write_text('synthetic record')
    with e.db:
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(other), FORMER))
    pending = continuation(e)
    assert e.gate.previous['stitched'] == 1
    p = e.gate.partitions
    assert accounting_history.stable(p, pending) == (
        {str(file) + suffix: {FORMER} for file in (path, other) for suffix in ('', '-wal')}, {})
    return p, pending, str(path), str(other)


def boundary(pending, leg, side, **fields):
    reading = list(pending['readings'][leg])
    reading[side] = replace(reading[side], **fields)
    pending['readings'][leg] = tuple(reading)


@pytest.mark.parametrize('source', ['observation', 'inventory'])
def test_raw_change_counts_each_logical_key_in_the_union_once(span, source):
    p, pending, key, other = span
    pending['reset'] = True
    raw = frozenset({(key, FORMER, 2), (key, 'another-owner', 3), ('new', FORMER, 1)})
    if source == 'observation':
        boundary(pending, 0, 1, raw=raw)
    else:
        pending['raw'][1] = raw
    assert accounting_history.stable(p, pending) == (None, {'history-raw-changed': 3})


@pytest.mark.parametrize('reason', [
    'initial-missing', 'duplicate', 'retry-discarded', 'partial', 'short-span', 'roster', 'coverage',
    'retry-set', 'scope-count', 'current-scope', 'inputs', 'sql-revision', 'sql-identity',
])
def test_first_shared_failure_counts_each_claim_once(span, reason):
    p, pending, key, other = span
    first = pending['readings'][0][0]
    # Every case also has a later, per-claim failure.
    pending['inventory'].update((key, other))
    if reason == 'initial-missing':
        boundary(pending, 0, 0, history={})
        pending['duplicate'] = True
    elif reason == 'duplicate':
        pending.update(duplicate=True, reset=True)
    elif reason == 'retry-discarded':
        pending.update(reset=True, partial=True)
    elif reason == 'partial':
        pending['partial'] = True
        pending['readings'].pop()
    elif reason == 'short-span':
        pending['readings'].pop()
    elif reason == 'roster':
        boundary(pending, 0, 0, inputs=(first.inputs[0], (), *first.inputs[2:]))
    elif reason == 'coverage':
        pending['readings'][1][2].add(BETA)
    elif reason == 'retry-set':
        pending['retry'] = {BETA}
    elif reason == 'scope-count':
        pending['scopes'].pop()
    elif reason == 'current-scope':
        pending['scopes'][1][ALPHA] = ''
    elif reason == 'inputs':
        boundary(pending, 0, 1, inputs=(*first.inputs[:-1], 'different'), sql=(0,) * 5)
    elif reason == 'sql-revision':
        boundary(pending, 0, 1, sql=(first.sql[0], first.sql[1] + 1, *first.sql[2:]))
        boundary(pending, 1, 0, inputs=(*first.inputs[:-1], 'later'))
    elif reason == 'sql-identity':
        boundary(pending, 0, 1, sql=(*first.sql[:-1], first.sql[-1] + 1))
    assert accounting_history.stable(p, pending) == ({}, {'history-' + reason: 2})


def test_missing_initial_claim_is_not_charged_again_when_the_remaining_claims_fail(span):
    p, pending, key, other = span
    first = pending['readings'][0][0]
    boundary(pending, 0, 0, history={key: first.history[key]})
    pending['reset'] = True
    assert accounting_history.stable(p, pending) == (
        {}, {'history-initial-missing': 1, 'history-retry-discarded': 1})


@pytest.mark.parametrize('reason', [
    'owner-scope-missing', 'owner-scope-changed', 'fact-missing', 'fact-changed', 'owner-conflict', 'inventory',
])
def test_one_reason_per_claim_in_comparison_order(span, reason):
    p, pending, key, other = span
    pending['inventory'].update((key, key + '-wal'))
    if reason != 'inventory':
        pending['owners'][1][key + '-wal'] = {ALPHA}
    if reason.startswith('owner-scope'):
        pending['scopes'][1][FORMER] = '' if reason.endswith('missing') else 'changed'
        boundary(pending, 0, 1, history={})
        assert accounting_history.stable(p, pending) == ({}, {'history-' + reason: 2})
        return
    if reason.startswith('fact'):
        facts = dict(pending['readings'][0][0].history)
        if reason == 'fact-missing':
            del facts[key]
        else:
            facts[key] = (*facts[key][:-1], 'different journal')
        boundary(pending, 0, 1, history=facts)
        boundary(pending, 1, 0, history={other: facts[other]})
    assert accounting_history.stable(p, pending) == (
        {other: {FORMER}, other + '-wal': {FORMER}}, {'history-' + reason: 1})


def test_retained_binding_refusal_includes_the_lost_proof_and_then_clears(world):
    e = world
    path = history(e, folder=True)
    physical = record_location.destination(path)
    physical.parent.mkdir(parents=True)
    path.rename(physical)
    events = []
    e.service.log = lambda event, **fields: events.append((event, fields))
    continuation(e, discarded=1)
    counts = {'binding-conflict': 1, 'history-retry-discarded': 1}
    assert events == [('accounting-stitch-refused', dict(classes=['record-owner'], counts=counts))]
    assert e.gate.previous['stitched'] == 0
    assert e.gate.allowed(e.service) and e.gate.scope is None
    assert e.gate.decision['previous-job']['record-owner-counts'] == counts
    continuation(e)
    assert e.gate.previous['stitched'] == 1 and not e.gate.partitions.refusal_counts
    assert 'record-owner-counts' not in e.gate.previous and len(events) == 1


def test_diagnostic_counts_alone_never_trigger_refusal(world, monkeypatch):
    e = world
    path = history(e, folder=True)
    stable = accounting_history.stable
    events = []
    e.service.log = lambda event, **fields: events.append((event, fields))

    def with_count(*args):
        marks, losses = stable(*args)
        assert marks and not losses
        return marks, {'history-inventory': 1}

    monkeypatch.setattr(accounting_history, 'stable', with_count)
    continuation(e)
    assert e.gate.previous['stitched'] == 1 and e.gate.partitions.marks[str(path)]
    assert not events and 'record-owner-counts' not in e.gate.previous
    assert not e.gate.allowed(e.service)


def test_earlier_barrier_never_publishes_a_history_count(world):
    e = world
    history(e, folder=True)
    events = []
    e.service.log = lambda event, **fields: events.append((event, fields))
    settings = e.service.ship.folder / 'ship.toml'
    full_then_retry(e, between=[lambda: settings.write_text('changed')])
    assert events == [('accounting-stitch-refused', dict(classes=['settings']))]
    assert 'record-owner-counts' not in e.gate.previous
