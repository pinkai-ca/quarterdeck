"""Fixed accounting reasons and key counts, with synthetic turns and inventories only."""

from contextlib import contextmanager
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


def append_turns(seat, folder, count):
    """Complete turns, each with a tool call, added to the seat's own session record."""
    from quarterdeck.harness.synthetic_record import ClaudeShape
    writer = ClaudeShape(seat.home, folder / 'workspace', 'synthetic-session', 'synthetic-model')
    for _ in range(count):
        writer.begin('synthetic input', 'synthetic-model', 'high')
        writer.tool('synthetic-tool', 'synthetic argument', 'synthetic result', False)
        writer.end('synthetic output')


def step_through(driver, svc, monkeypatch, logged, *, until, on_commit=None):
    """Step the real driver with one turn per slice (an injected slice clock) until ``until(logged)``. ``on_commit``
    runs once, at the commit of the first slice that wrote a turn. Returns a list that is empty when no slice that wrote
    a turn committed, and otherwise holds one number: the turns seen written when that first slice committed."""
    from types import SimpleNamespace
    from quarterdeck import accounting_slices
    clock, inserted, committed = SimpleNamespace(now=0.0), [], []

    def traced(sql):
        if sql.startswith('INSERT OR REPLACE INTO turns '):
            inserted.append(sql)
            clock.now += 2 * accounting_slices.BUDGET  # this slice ends after the turn it is writing
        elif sql.strip().upper().startswith('COMMIT') and inserted and not committed:
            committed.append(len(inserted))
            if on_commit is not None:
                on_commit()

    with monkeypatch.context() as slices:
        slices.setattr(accounting_slices, 'time', SimpleNamespace(monotonic=lambda: clock.now))
        svc.ledger.db.set_trace_callback(traced)
        try:
            deadline = time.monotonic() + 60  # a safety bound only: each step waits for the event it needs
            while time.monotonic() < deadline and not until(logged):
                driver.step(svc, wait=False)
                time.sleep(0.005)
        finally:
            svc.ledger.db.set_trace_callback(None)
    assert until(logged), 'the awaited accounting event did not come'
    return committed


def events(logged, name, *, since=0):
    return [kwargs for args, kwargs in logged[since:] if args and args[0] == name]


@contextmanager
def kept_after_a_hand_restart(tmp_path, monkeypatch):
    """The real driver, with the declared, written ship file, the seat's model and pool and the injected wall clock the
    gate's capture needs (test_accounting_full_continuation.ready). A scoped job commits one slice of the seat's 30 new
    turns, and right after that commit the seat starts fresh (a hand's case): the reset keeps the baseline.

    The driver's child and the ledger are closed on every outcome, from the moment ready() returns: a failed step,
    timeout or assertion in this setup or in the test's own body included."""
    from types import SimpleNamespace
    svc, seat, record, driver = ready(tmp_path, monkeypatch)  # a certified full job, then the record changed
    try:
        logged = []
        svc.log = lambda *args, **kwargs: logged.append((args, kwargs))
        prefix = svc.ledger.ingested(record)
        assert prefix >= 1 and driver.gate.partitions.baseline is not None
        append_turns(seat, tmp_path, 30)
        committed = step_through(driver, svc, monkeypatch, logged, on_commit=lambda: fresh_start(seat),
                                 until=lambda rows: bool(events(rows, 'accounting-job-reset')))
        gate = driver.gate
        assert committed, 'the SQL callback saw a turn written and its slice committed before the fresh start'
        assert driver.scope == {seat.name} and driver.invalid == {seat.name}
        kept = svc.ledger.ingested(record)
        assert prefix < kept < prefix + 30, 'a strictly larger committed prefix: the slice stays, the rest is discarded'
        assert gate.previous['kept-after-scoped-reset'] == 1 and gate.partitions.baseline is not None
        assert 'lost-certificate-after-scoped-reset' not in gate.previous
        yield SimpleNamespace(svc=svc, seat=seat, record=record, driver=driver, logged=logged, prefix=prefix, kept=kept)
    finally:
        try:
            driver.close()
        finally:
            svc.ledger.close()


def test_a_hand_restarting_inside_a_scoped_job_keeps_its_committed_slice_once(tmp_path, monkeypatch):
    """After that kept reset the next job reads the seat alone, and every turn is in the ledger once."""
    with kept_after_a_hand_restart(tmp_path, monkeypatch) as w:
        gate = w.driver.gate
        assert gate.allowed(w.svc) and gate.scope == {w.seat.name}
        finish(w.driver, w.svc)
        assert events(w.logged, 'accounting-job-start')[-1]['scope'] == [w.seat.name], 'scoped to the dirty seat'
        assert w.svc.ledger.ingested(w.record) == w.prefix + 30
        assert w.svc.ledger.db.execute('SELECT COUNT(*) FROM tool_calls').fetchone() == (w.prefix + 30,)
        assert 'kept-after-scoped-reset' not in gate.previous, 'a later committed finish carries no kept flag'


@pytest.mark.parametrize('cause', ['due', 'catch-up'])
def test_a_scoped_job_abandoned_for_a_due_full_pass_after_a_kept_reset_keeps_nothing(tmp_path, monkeypatch, cause):
    """After a kept reset, the next scoped job commits a slice and is then abandoned at the start of a step, because the
    full pass is due or the ledger is catching up (Driver.step: close(backstop=due), the full-scan-due reset). Its end
    is never logged and the gate's finish never runs for it; the certificate and the kept flag are both gone; the next
    job is full; and every turn is counted exactly once."""
    with kept_after_a_hand_restart(tmp_path, monkeypatch) as w:
        driver, svc, gate = w.driver, w.svc, w.driver.gate
        finished = []
        real_finish = gate.finish
        monkeypatch.setattr(gate, 'finish', lambda *args, **kwargs: (finished.append(gate.partitions.kept_reset),
                                                                      real_finish(*args, **kwargs))[1])
        mark = len(w.logged)
        # The next scoped job: one more slice committed, and the job still has turns to read.
        step_through(driver, svc, monkeypatch, w.logged,
                     until=lambda rows: svc.ledger.ingested(w.record) > w.kept)
        abandoned = events(w.logged, 'accounting-job-start', since=mark)
        assert len(abandoned) == 1 and abandoned[0]['scope'] == [w.seat.name] and driver.active
        job, partial, child = abandoned[0]['job'], svc.ledger.ingested(w.record), driver.process
        assert w.kept < partial < w.prefix + 30 and child is not None
        with monkeypatch.context() as moment:
            if cause == 'due':
                gate.partitions.due = 0.0  # the backstop has come: deterministic, on the gate's own monotonic clock
                assert gate.full_due()
            else:
                moment.setattr(svc.ledger, 'catching_up', lambda: True)
            since = len(w.logged)
            # The abandonment comes first in the step; the same step then takes the gate's next decision, a full job.
            driver.step(svc, wait=False)
            resets = events(w.logged, 'accounting-job-reset', since=since)
            assert resets == [dict(job=job, seats=[], reason='full-scan-due')]
            assert driver.process is not child, 'the abandoned job\'s child was closed'
            assert 'kept-after-scoped-reset' not in gate.previous and not gate.partitions.kept_reset
            assert gate.partitions.baseline is None, 'no certificate survives the abandonment'
            assert gate.previous['backstop' if cause == 'due' else 'no-completed-certificate'] == 1
            assert gate.scope is None and gate.decision['backstop' if cause == 'due' else 'catch-up'] == 1
            assert 'kept-after-scoped-reset' not in gate.decision.get('previous-job', {})
        assert not [row for row in events(w.logged, 'accounting-job-end', since=mark) if row['job'] == job], \
            'the abandoned job never ends'
        assert finished == [], "the gate's finish never ran for the abandoned job"
        assert svc.ledger.ingested(w.record) >= partial, 'what it committed stays'
        finish(driver, svc)
        starts = events(w.logged, 'accounting-job-start', since=mark)
        assert starts[-1]['scope'] is None and starts[-1]['job'] != job, 'the next job is full'
        assert svc.ledger.ingested(w.record) == w.prefix + 30
        assert svc.ledger.db.execute('SELECT COUNT(*) FROM tool_calls').fetchone() == (w.prefix + 30,)
        assert finished and not finished[-1] and gate.partitions.baseline is not None


def test_a_backstop_reject_after_a_kept_reset_keeps_no_certificate_and_no_flag(world):
    """Gate level: the reject a due full pass makes (Driver.close(backstop=True)) after a kept reset."""
    e = world
    change(e.paths[BETA])
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
    reset(e, {BETA})
    assert e.gate.previous['kept-after-scoped-reset'] == 1 and e.gate.partitions.kept_reset
    e.gate.reject(backstop=True)
    assert 'kept-after-scoped-reset' not in e.gate.previous and e.gate.previous['backstop'] == 1
    assert not e.gate.partitions.kept_reset and e.gate.partitions.baseline is None
    assert e.gate.allowed(e.service) and e.gate.scope is None and e.gate.decision['backstop'] == 1
    assert 'kept-after-scoped-reset' not in e.gate.decision['previous-job']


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
