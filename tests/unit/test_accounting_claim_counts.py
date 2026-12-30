"""Fixed accounting reasons and key counts, with synthetic turns and inventories only."""

from pathlib import Path
import time

import pytest

from quarterdeck import accounting_history

from .test_accounting_full_continuation import ready
from .test_accounting_retained_owners import require_full
from .test_accounting_slices import finish
from .test_accounting_scoped_jobs import change, scopes_of, world  # noqa: F401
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


def foreign_write(e):
    """A ledger row no accounting slice wrote: the gate never counts it as its own."""
    e.db.execute("INSERT INTO output VALUES ('foreign')")
    e.db.commit()


def test_lost_scoped_certificate_is_distinct_from_no_certificate(world):
    e = world
    e.gate.reject()
    assert e.gate.allowed(e.service) and e.gate.decision['no-completed-certificate'] == 1
    assert e.begin()
    e.finish()
    change(e.paths[BETA])
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
    assert e.begin({BETA})
    foreign_write(e)  # the reset's proof fails: the certificate is lost, under its own reason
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
        elif case == 'reset':
            # Its whole proof holds: the baseline outlives the reset, and the next job reads the seat alone.
            assert gate.scope == {seat.name} and gate.partitions.baseline is not None
        else:
            assert gate.scope is None and gate.partitions.baseline is None
        assert gate.previous.get('kept-after-scoped-reset', 0) == int(case == 'reset')
        for decision in (gate.previous, gate.decision):
            assert decision.get('lost-certificate-after-scoped-reset', 0) == 0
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


def reset(e, scope, *, during=()):
    """An ordinary scoped job on ``scope``, reset at its 'done' by a scoped seat's identity."""
    assert e.begin(scope)
    for act in during:
        act()
    e.gate.finish(e.service, e.db.total_changes, full=False, committed=False, reset=True)


def test_an_ordinary_scoped_reset_with_its_whole_proof_keeps_the_baseline_and_scopes_the_next_job(world):
    e = world
    change(e.paths[BETA])
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
    p = e.gate.partitions
    due, alpha = p.due, {path: stamp for path, stamp in p.marks.items() if path == str(e.paths[ALPHA])}
    assert alpha

    def committed_slice():  # one slice the interrupted job did commit: the gate counts it as its own, once
        before = e.db.total_changes
        e.db.execute("INSERT INTO output VALUES ('slice')")
        e.db.commit()
        e.gate.own(before, e.db.total_changes)

    reset(e, {BETA}, during=[committed_slice])
    assert e.gate.previous['kept-after-scoped-reset'] == 1
    assert 'lost-certificate-after-scoped-reset' not in e.gate.previous
    assert e.gate.previous['partition-certified'] == 1
    assert p.baseline is not None and BETA in p.dirty_seats and BETA not in p.certified
    assert {path: p.marks[path] for path in alpha} == alpha, 'every other seat keeps what the full job proved'
    assert p.due == due, 'the backstop is not renewed'
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}, 'the next job reads the dirty seat alone'
    assert 'lost-certificate-after-scoped-reset' not in e.gate.decision
    assert e.begin({BETA})
    e.finish({BETA})
    assert BETA not in p.dirty_seats and 'kept-after-scoped-reset' not in e.gate.previous
    assert not e.gate.allowed(e.service)


def test_repeated_valid_resets_stay_scoped_and_keep_the_original_backstop(world):
    e = world
    due = e.gate.partitions.due
    for _ in range(3):
        change(e.paths[BETA])
        assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
        reset(e, {BETA})
        assert e.gate.previous['kept-after-scoped-reset'] == 1 and e.gate.partitions.due == due
        assert BETA in e.gate.partitions.dirty_seats, 'never marked read by a reset'
    e.clock.mono = due
    assert e.gate.allowed(e.service) and e.gate.scope is None and e.gate.decision['backstop'] == 1


def recertify(e):
    e.gate.reject()
    assert e.gate.allowed(e.service) and e.gate.scope is None
    assert e.begin()
    e.finish()
    assert not e.gate.allowed(e.service)


@pytest.mark.parametrize('voids', ['foreign-write', 'global-input', 'claim-lost', 'post-lost', 'catching-up',
                                   'unrouted'])
def test_a_reset_without_its_whole_proof_starts_one_full_job(world, voids):
    e = world
    during = []
    if voids == 'foreign-write':
        during.append(lambda: foreign_write(e))
    elif voids == 'global-input':
        during.append(lambda: change(e.service.ship.folder / 'ship.toml'))
    elif voids == 'claim-lost':
        extra = e.runtime / 'seats' / BETA / 'home' / 'second-record'
        extra.write_text('Second synthetic record.\n')
        sources = next(item for item in e.inventory if item['name'] == BETA)['sources']
        sources.append((str(extra), 'fake', None, False))
        recertify(e)
        sources.pop()  # the scoped job's own inventory no longer claims it
    elif voids == 'post-lost':
        message = e.runtime / 'post' / 'store' / 'synthetic-message.json'
        message.write_text('{}')
        recertify(e)
        during.append(message.unlink)
    elif voids == 'catching-up':
        during.append(lambda: e.pending.__setitem__(0, True))
    else:
        claims(e)
        recertify(e)
        during.append(lambda: change(e.runtime / 'former'))
    change(e.paths[BETA])
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
    reset(e, {BETA}, during=during)
    e.pending[0] = False
    assert e.gate.partitions.baseline is None and 'kept-after-scoped-reset' not in e.gate.previous
    word = 'changed-claims-without-route' if voids == 'unrouted' else 'lost-certificate-after-scoped-reset'
    assert e.gate.previous[word] == 1  # an unrouted claim keeps its own reason first
    assert e.gate.allowed(e.service) and e.gate.scope is None and e.gate.decision[word] == 1
    assert e.begin()
    e.finish()  # one full job certifies afresh; a later reset with its proof is scoped again
    change(e.paths[ALPHA])
    assert e.gate.allowed(e.service) and e.gate.scope == {ALPHA}
    reset(e, {ALPHA})
    assert e.gate.previous['kept-after-scoped-reset'] == 1 and e.gate.allowed(e.service)
    assert e.gate.scope == {ALPHA}


def test_a_hand_restarting_inside_a_scoped_job_keeps_its_committed_slice_once(tmp_path, monkeypatch):
    """The real driver, with the declared, written ship file, the seat's model and pool and the injected wall clock that
    the gate's capture needs (test_accounting_full_continuation.ready). A scoped job commits one slice of the seat's new
    turns, and right after that commit the seat starts fresh (a hand's case). The committed slice stays, the rest is
    discarded, the baseline is kept, the next job reads that seat alone, and every turn is in the ledger once."""
    from types import SimpleNamespace
    from quarterdeck import accounting_slices
    from quarterdeck.harness.synthetic_record import ClaudeShape
    svc, seat, record, driver = ready(tmp_path, monkeypatch)  # a certified full job, then the record changed
    logged = []
    svc.log = lambda *args, **kwargs: logged.append((args, kwargs))
    try:
        prefix = svc.ledger.ingested(record)
        assert prefix >= 1 and driver.gate.partitions.baseline is not None
        writer = ClaudeShape(seat.home, tmp_path / 'workspace', 'synthetic-session', 'synthetic-model')
        for _ in range(30):
            writer.begin('synthetic input', 'synthetic-model', 'high')
            writer.tool('synthetic-tool', 'synthetic argument', 'synthetic result', False)
            writer.end('synthetic output')
        clock, inserted, restarted = SimpleNamespace(now=0.0), [], []

        def commit_then_fresh(sql):
            if sql.startswith('INSERT OR REPLACE INTO turns '):
                inserted.append(sql)
                clock.now += 2 * accounting_slices.BUDGET  # this slice ends after the turn it is writing
            elif sql.strip().upper().startswith('COMMIT') and inserted and not restarted:
                restarted.append(len(inserted))  # the slice's own commit: only then does the seat start fresh
                fresh_start(seat)

        with monkeypatch.context() as slices:
            slices.setattr(accounting_slices, 'time', SimpleNamespace(monotonic=lambda: clock.now))
            svc.ledger.db.set_trace_callback(commit_then_fresh)
            try:
                until, started = time.monotonic() + 60, len(logged)
                while time.monotonic() < until:
                    driver.step(svc, wait=False)
                    if any(args and args[0] == 'accounting-job-reset' for args, _ in logged[started:]):
                        break
                    time.sleep(0.005)
            finally:
                svc.ledger.db.set_trace_callback(None)
        gate = driver.gate
        assert restarted, 'the SQL callback saw a turn written and its slice committed before the fresh start'
        assert driver.scope == {seat.name} and driver.invalid == {seat.name}
        kept = svc.ledger.ingested(record)
        assert prefix < kept < prefix + 30, 'a strictly larger committed prefix: the slice stays, the rest is discarded'
        assert gate.previous['kept-after-scoped-reset'] == 1 and gate.partitions.baseline is not None
        assert 'lost-certificate-after-scoped-reset' not in gate.previous
        assert gate.allowed(svc) and gate.scope == {seat.name}
        finish(driver, svc)
        starts = [kwargs for args, kwargs in logged if args and args[0] == 'accounting-job-start']
        assert starts[-1]['scope'] == [seat.name], 'the next job is scoped to the dirty seat'
        assert svc.ledger.ingested(record) == prefix + 30
        assert svc.ledger.db.execute('SELECT COUNT(*) FROM tool_calls').fetchone() == (prefix + 30,)
        assert 'kept-after-scoped-reset' not in gate.previous, 'a later committed finish carries no kept flag'
    finally:
        driver.close()
        svc.ledger.close()


def test_a_kept_flag_never_outlives_its_own_finish(world):
    """kept-after-scoped-reset belongs to the finish that kept the baseline: a later finish by any path, a held full
    job or a reject included, does not carry it."""
    e = world
    change(e.paths[BETA])
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
    reset(e, {BETA})
    assert e.gate.previous['kept-after-scoped-reset'] == 1 and e.gate.partitions.kept_reset
    e.clock.mono = e.gate.partitions.due  # the backstop: a full job, which some seat moved under (hold_full)
    assert e.gate.allowed(e.service) and e.gate.scope is None
    assert e.begin()
    e.gate.finish(e.service, e.db.total_changes, full=False, committed=False, moved={ALPHA}, scopes=scopes_of(e.gate))
    assert 'kept-after-scoped-reset' not in e.gate.previous and not e.gate.partitions.kept_reset
