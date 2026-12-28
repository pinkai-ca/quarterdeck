"""The ledger rows a duty proven to touch no accounting table writes (the usage refresh) are no other writer's:
the gate's readings take them out of the other-writers barrier. Synthetic seats, records and ledger only."""

from datetime import datetime, timedelta, timezone
import sqlite3
import time
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_gate, harness, quota, service_timing
from quarterdeck.accounting_slices import Driver
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.service import Service
from quarterdeck.ship import Pool
from .test_accounting_slices import finish, world as native_world
from .test_accounting_scoped_jobs import change, world  # noqa: F401
from .test_accounting_stitched import full_then_retry


def usage_write(e, counted):
    """A row written by a duty: counted apart, as the usage refresh's are, or not."""
    before = e.db.total_changes
    e.db.execute("INSERT INTO output VALUES ('ordinary usage sample')")
    e.db.commit()
    if counted:
        e.service.non_accounting_writes = getattr(e.service, 'non_accounting_writes', 0) + e.db.total_changes - before


def test_a_counted_non_accounting_write_leaves_the_gate_quiet(world):
    e = world
    usage_write(e, counted=True)
    assert not e.gate.allowed(e.service), 'the usage refresh is no other writer'


def test_an_uncounted_write_still_forces_a_full_job(world):
    e = world
    usage_write(e, counted=False)
    assert e.gate.allowed(e.service) and e.gate.scope is None


def test_a_counted_write_during_a_full_job_lets_its_certificate_stand(world):
    e = world
    change(e.paths['ordinary-alpha'])
    e.clock.mono += 10_000  # past the backstop: a full job
    assert e.gate.allowed(e.service) and e.gate.scope is None
    assert e.begin()
    usage_write(e, counted=True)
    e.finish()
    assert e.gate.partitions.baseline is not None and not e.gate.allowed(e.service)


def test_a_counted_write_between_the_full_job_and_its_retry_lets_the_stitch_stand(world):
    e = world
    full_then_retry(e, between=[lambda: usage_write(e, counted=True)])
    assert e.gate.previous['stitched'] == 1


def usage_tables(db):
    db.execute('CREATE TABLE IF NOT EXISTS usage_reads (pool TEXT PRIMARY KEY, at TEXT NOT NULL, error TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS pools (pool TEXT, window TEXT)')
    db.commit()


def test_the_service_counts_only_its_non_accounting_duties_writes_to_usage_tables_apart():
    db = sqlite3.connect(':memory:')
    usage_tables(db)
    db.execute('CREATE TABLE turns (record TEXT, seat TEXT)')
    service = SimpleNamespace(ledger=SimpleNamespace(db=db))
    with Service.non_accounting(service, 'refresh_usage'):
        db.execute("INSERT INTO usage_reads VALUES ('ordinary-pool', '2032-01-02T12:00:00+00:00', NULL)")
        db.execute("INSERT INTO pools VALUES ('ordinary-pool', 'week')")
    assert service.non_accounting_writes == 2, 'the usage refresh, to usage tables'
    with Service.non_accounting(service, 'views'):
        db.execute("INSERT INTO usage_reads VALUES ('other-pool', '2032-01-02T12:00:00+00:00', NULL)")
    assert service.non_accounting_writes == 2, 'another duty: never counted apart'
    with Service.non_accounting(service, 'refresh_usage'):
        db.execute("INSERT INTO pools VALUES ('ordinary-pool', 'day')")
        db.execute("INSERT INTO turns VALUES ('ordinary-record', 'ordinary-seat')")
    assert service.non_accounting_writes == 2, 'a write to an accounting table leaves the whole duty another writer'
    db.execute("INSERT INTO turns VALUES ('ordinary-record', 'ordinary-seat-2')")  # the authorizer is gone after
    assert db.total_changes == 6


def test_a_write_to_an_accounting_table_in_the_usage_duty_still_breaks_the_certificate(world):
    """The captain's test: only the duty's writes to tables no accounting step reads are counted apart; one write to an
    accounting table (here, turns) inside the same duty leaves its rows another writer's, and the next job is full."""
    e = world
    usage_tables(e.db)
    assert e.begin()
    e.finish()
    assert not e.gate.allowed(e.service)
    e.service.ledger.db = e.db
    with Service.non_accounting(e.service, 'refresh_usage'):
        e.db.execute("INSERT INTO usage_reads VALUES ('ordinary-pool', '2032-01-02T12:00:00+00:00', NULL)")
        e.db.commit()
    assert not e.gate.allowed(e.service), 'a usage write alone: quiet'
    with Service.non_accounting(e.service, 'refresh_usage'):
        e.db.execute("INSERT INTO usage_reads VALUES ('other-pool', '2032-01-02T12:00:00+00:00', NULL)")
        e.db.execute("INSERT INTO turns VALUES ('ordinary-unowned-record', 'ordinary-alpha')")
        e.db.commit()
    assert e.gate.allowed(e.service) and e.gate.scope is None, 'an accounting table written: the barrier holds'


def test_admitting_a_new_record_keeps_the_non_accounting_count_and_the_job_certifies(world):
    """confirm() admits a record first found while collecting into 'before' (accounting_gate.admit). The reading it
    gives keeps every field of 'before', the non-accounting count included: with usage rows counted before the job and
    one more during it, the job still certifies, and no other writer is read where there was none."""
    from .test_accounting_scoped_jobs import scopes_of
    e = world
    e.service.non_accounting_writes = 7  # usage rows the service counted apart before this job
    alpha = e.inventory[0]
    new = e.paths['ordinary-alpha'].with_name('ordinary-new-record')
    new.write_text('Ordinary synthetic native input.\n')
    alpha['sources'].append((str(new), 'fake', None, False))
    e.clock.mono += 10_000  # past the backstop: a full job
    assert e.gate.allowed(e.service) and e.gate.scope is None
    sources = [path for item in e.inventory for path, *_ in item['sources']]
    e.gate.configure(e.service, e.inventory, None)
    e.gate.begin(e.service)  # 'before' is read before collection: the new record is not yet watched
    assert e.gate.confirm(e.service, sources)
    assert str(new) in dict(e.gate.started.inputs[0]), 'admitted into before'
    assert e.gate.started.foreign == 7, 'every field of before kept, the non-accounting count included'
    usage_write(e, counted=True)
    e.gate.finish(e.service, e.db.total_changes, full=True, scopes=scopes_of(e.gate))
    assert e.gate.completed is not None and e.gate.partitions.baseline is not None, 'the job certifies'
    assert not e.gate.allowed(e.service)


def usage_dispatch(service):
    """Run the real duty dispatcher with only the usage refresh enabled."""
    other_duties = (
        'server_recovery relaunch_intents reconcile file_drops groups fleet_post inboxes views recoveries refusals '
        'set_asides answers looks jailed_watches write_bound_floor launch_openings deliveries crew_exits follow requests '
        'fresh_handoffs compactions output_limits person_quiet fresh_after_order rebrief push_reminders credentials '
        'authentications model_differences failover retire_hand_transcripts account pool_forecasts record_growth '
        'retire_post retire_watch_markers retire_scratch _drain_between_duties status_due'
    )
    def idle():
        pass

    for name in other_duties.split():
        setattr(service, name, idle)
    service.usage_pending = True
    service._tick_steps()


@pytest.mark.parametrize('windows, holds, writes, dependency', [
    ((17, 2), False, (37, 6), False),
    ((2, 2), True, (7, 7), False),
    ((2, 2), True, (8, 8), True),
])
def test_real_usage_attempts_between_driver_slices(tmp_path, monkeypatch, windows, holds, writes, dependency):
    # Declared on the endpoint it runs on below: an endpoint pool has no usage to read, so the duty's attempts are its own.
    service, seat, _, _ = native_world(tmp_path, monkeypatch, pool='ordinary-endpoint', provider='fake',
                                       endpoint='http://ordinary.invalid')
    # Age the generated declarations and records without waiting for the filesystem tick.
    monkeypatch.setattr(accounting_gate, 'time', SimpleNamespace(
        time_ns=lambda: time.time_ns() + 10_000_000_000, monotonic=time.monotonic))
    seat.spec = SimpleNamespace()
    seat.pool = Pool('ordinary-endpoint', 'fake', endpoint='http://ordinary.invalid')
    reader = SimpleNamespace(background_usage=True, usage_interval=60, shared_usage_key=lambda _: None,
                             usage_from_records=None)
    monkeypatch.setattr(harness, 'native_for', lambda _: reader)
    book, driver = service.ledger, Driver()
    now = datetime.now(timezone.utc)
    readings = {}
    for index, weekly_count in enumerate(windows):
        name = f'ordinary-pool-{index}'
        service.ship.pools[name] = Pool(name, 'fake')
        weekly = tuple(Window(f'ordinary-{n} / 7d', .3, now + timedelta(days=7)) for n in range(weekly_count))
        daily = (Window('ordinary-day', .3, now + timedelta(days=1)),) if weekly_count == 17 else ()
        readings[name] = Usage(weekly + daily, now)
        if holds:
            old = now - timedelta(hours=2)
            book.record_usage(name, Usage((), old, 'ordinary pacing'), retry_at=old + timedelta(hours=1),
                              retry_reason='native refusal')

    monkeypatch.setattr(quota, 'read_usage', lambda _, pool, reader: readings[pool.name])
    if dependency:
        # The trigger changes an accounting dependency in the same statement that updates the attempt cache.
        book.db.execute("""CREATE TRIGGER ordinary_accounting_dependency AFTER INSERT ON usage_reads
            BEGIN INSERT OR REPLACE INTO records (record,seat,pool,error)
                  VALUES ('ordinary-dependency', 'ordinary-seat', NEW.pool, 'ordinary-reading'); END""")
    try:
        with monkeypatch.context() as first:
            first.setattr(driver, 'pump', lambda: False)
            driver.step(service, wait=False)
        assert driver.active and driver.gate.started is not None
        before = book.db.total_changes
        attempts, summaries = [], []
        timing = service.timings()
        service.log = lambda event, **fields: summaries.append(fields) if event == 'service-timing' else None
        record_read = quota.record_read

        def record_attempt(*args):
            prior = book.db.total_changes
            record_read(*args)
            attempts.append(book.db.total_changes - prior)
            timing.since = time.monotonic() - service_timing.INTERVAL

        monkeypatch.setattr(quota, 'record_read', record_attempt)
        with timing.measure('pass'):
            usage_dispatch(service)
        assert attempts == list(writes)
        (summary,) = summaries
        assert summary['duties']['refresh_usage']['ledger_writes'] == sum(writes)
        assert 'pass' not in summary['duties']
        assert timing.rows['pass']['ledger_writes'] == sum(writes)
        assert book.db.total_changes - before == sum(writes)
        assert book.db.execute('SELECT COUNT(*) FROM usage_holds').fetchone() == (0,)
        finish(driver, service)
        diagnostic = driver.gate.previous
        sql = diagnostic['end']['sql']
        assert sql['driver_changes'] > 0
        assert sql['data_version'] == sql['connection_changed'] == sql['database_changed'] == 0
        assert sql['other_changes'] == (sum(writes) if dependency else 0)
        assert sql['non_accounting_changes'] == (0 if dependency else sum(writes))
        assert sql['total_changes'] == sql['driver_changes'] + sql['other_changes']
        assert diagnostic['partition-certified'] == int(not dependency)
        assert driver.gate.allowed(service) == dependency
    finally:
        driver.close()
        book.close()
