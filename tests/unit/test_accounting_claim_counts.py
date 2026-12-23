"""Fixed accounting reasons and key counts, with synthetic turns and inventories only."""

from pathlib import Path

import pytest

from quarterdeck import accounting_history

from .test_accounting_full_continuation import ready
from .test_accounting_retained_owners import require_full
from .test_accounting_slices import finish
from .test_accounting_scoped_jobs import change, world  # noqa: F401
from .test_accounting_stitched import ALPHA, BETA, fresh_start, full_then_retry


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
    # One declared owner has no initial proof. Neither former owner has a scope in this child,
    # so those comparisons stop before the changed record and the mixed inventory, respectively.
    counts = {'dirty-outside': 6, 'history-initial-missing': 1, 'history-owner-scope-missing': 2}
    assert logs == [('accounting-stitch-refused', dict(classes=['record-owner'], counts=counts, claims=split))]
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
    e.gate.finish(e.service, e.db.total_changes, full=False, committed=False, reset=True)
    assert e.gate.previous['lost-certificate-after-scoped-reset'] == 1
    assert e.gate.allowed(e.service) and e.gate.scope is None
    assert e.gate.decision['lost-certificate-after-scoped-reset'] == 1


@pytest.mark.parametrize('phase', ['stitch', 'choose', 'finish'])
@pytest.mark.parametrize('evidence', ['conflict', 'unknown', 'both', 'placeholder'])
def test_corroboration_distinguishes_disagreement_from_missing_evidence(world, phase, evidence, monkeypatch):
    e = world
    e.service.ship.seats = dict.fromkeys(e.service.ship.seats)
    path = e.runtime / 'old'
    path.write_text('history')
    with e.db:
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(path), 'former'))
        e.db.execute('CREATE TABLE records(record TEXT, seat TEXT)')
        if evidence != 'unknown':
            owner = '-' if evidence == 'placeholder' else ALPHA
            e.db.execute('INSERT INTO records VALUES (?,?)', (str(path), owner))
        if evidence in ('both', 'unknown'):
            e.db.execute('CREATE TABLE record_accounting(record TEXT, evidence TEXT)')
            e.db.execute('INSERT INTO record_accounting VALUES (?,?)', (str(path), 'unreadable'))
    logs = []
    e.service.log = lambda event, **data: logs.append((event, data))
    if phase == 'stitch':
        full_then_retry(e)
        require_full(e)
    else:
        assert e.begin()
        e.finish()
        with monkeypatch.context() as m:
            m.setattr(accounting_history, 'corroborate', lambda *args: pytest.fail('idle ledger lookup'))
            assert not e.gate.allowed(e.service)
        if phase == 'finish':
            change(e.paths[ALPHA])
            assert e.gate.allowed(e.service) and e.gate.scope == {ALPHA}
            assert e.begin({ALPHA})
        change(path)
        if phase == 'finish':
            e.finish({ALPHA})
        assert e.gate.allowed(e.service) and e.gate.scope is None
    expected = {f'{kind}-{role}': 0 for kind in ('retired', 'mixed', 'outside') for role in ('record', 'wal')}
    kind = 'outside' if evidence in ('unknown', 'placeholder') else 'mixed'
    expected[kind + '-record'] = 1
    if phase == 'stitch':
        expected[kind + '-wal'] = 1
        counts = {'dirty-outside': 2, 'history-initial-missing': 1}
        assert logs == [('accounting-stitch-refused', dict(classes=['record-owner'], counts=counts, claims=expected))]
    if phase != 'choose':
        assert e.gate.previous['claim-counts'] == expected
        assert e.gate.previous['changed-claims-without-route'] == 1
    assert e.gate.decision['claim-counts'] == expected
    assert e.gate.decision['changed-claims-without-route'] == 1


@pytest.mark.parametrize('case', ['skip', 'reset', 'settings'])
def test_only_an_identity_reset_counts_as_a_scoped_reset(tmp_path, monkeypatch, case):
    svc, seat, record, driver = ready(tmp_path, monkeypatch)
    start = driver.start
    def race(service):
        result = start(service)
        if case == 'reset':
            fresh_start(seat)
        elif case == 'settings':
            with svc.ship.file.open('a') as stream:
                stream.write('# changed settings\n')
        return result
    monkeypatch.setattr(driver, 'start', race)
    if case == 'skip':
        monkeypatch.setattr(driver, 'collect', lambda service: iter(()))
    try:
        finish(driver, svc)
        gate = driver.gate
        assert driver.scope == {seat.name}
        assert driver.invalid == ({seat.name} if case == 'reset' else set())
        assert gate.allowed(svc)
        if case == 'skip':
            assert gate.scope == {seat.name} and str(record) in gate.partitions.dirty
            assert gate.partitions.baseline is not None
        else:
            assert gate.scope is None and gate.partitions.baseline is None
        for decision in (gate.previous, gate.decision):
            assert decision.get('lost-certificate-after-scoped-reset', 0) == int(case == 'reset')
            assert decision.get('no-completed-certificate', 0) == int(case == 'settings')
            assert 'changed-claims-without-route' not in decision and 'backstop' not in decision
    finally:
        driver.close()
        svc.ledger.close()


@pytest.mark.parametrize('case', ['expiry', 'settings', 'outside'])
def test_collection_race_keeps_the_full_reason_without_an_identity_reset(world, case):
    e = world
    claims(e)
    assert e.begin()
    e.finish()
    change(e.paths[ALPHA])
    assert e.gate.allowed(e.service) and e.gate.scope == {ALPHA}
    if case == 'expiry':
        e.clock.mono = e.gate.due
        reason = 'backstop'
    elif case == 'settings':
        change(e.service.ship.folder / 'ship.toml')
        reason = 'no-completed-certificate'
    else:
        change(e.runtime / 'former')
        reason = 'changed-claims-without-route'
    assert not e.begin({ALPHA})
    assert e.gate.allowed(e.service) and e.gate.scope is None
    causes = {'backstop', 'no-completed-certificate', 'changed-claims-without-route',
              'lost-certificate-after-scoped-reset'}
    for decision in (e.gate.previous, e.gate.decision):
        assert causes.intersection(decision) == {reason} and decision[reason] == 1
