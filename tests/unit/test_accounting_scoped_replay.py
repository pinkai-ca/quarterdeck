"""Real native readers and planner child: scoped rows equal a frozen full job."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import time

import pytest

from quarterdeck import accounting_gate, ledger as ledgermod, post, record_location, record_owner, ship as shipmod, trusted_files
from quarterdeck.accounting_slices import Driver
from quarterdeck.harness import synthetic_record
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.harness.synthetic_record import ClaudeShape
from quarterdeck.ledger import Ledger
from quarterdeck.service import Service
from .test_accounting_slices import declare, finish
from .test_accounting_stitched import two_seats


def all_rows(book):
    result = {}
    tables = book.db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    for table, in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        values = sorted(book.db.execute('SELECT * FROM ' + quoted).fetchall(), key=repr)
        result[table] = json.dumps(values, ensure_ascii=False, separators=(',', ':'),
                                   default=lambda value: value.hex()).encode()
    return result


def accounting_rows(book):
    """Every accounting row, exactly as before: all_rows without the completion record, which each path asserts on
    its own (a full pass records its time; a scoped job never does)."""
    rows = all_rows(book)
    rows.pop('accounting_completion', None)
    return rows


def completion_rows(book):
    return book.db.execute('SELECT completed_at, epoch FROM accounting_completion').fetchall()


def completion_clock(monkeypatch):
    """The parent's completion clock, one time for the path and another for its full reference."""
    times = ['2026-12-14T01:00:00+00:00']
    monkeypatch.setattr(ledgermod, 'completion_time', lambda: times[-1])
    return times


def assert_completions(svc, path, reference, times):
    """Exact for each path: the path's full job recorded the path's time, and the reference full job, which starts
    from the earlier book and commits its changes, recorded its own; with no epoch, neither records anything."""
    if svc.accounting_epoch is None:
        assert path == [] and reference == []
        return
    epoch = json.dumps(svc.accounting_epoch)
    assert path == [(times[0], epoch)], path
    assert reference == [(times[-1], epoch)], reference


@pytest.mark.parametrize(('overlap', 'race'), [(True, None), (False, None), (False, 'record'), (False, 'post')])
def test_scoped_whole_inventory_equals_full_job_in_every_ledger_row(tmp_path, monkeypatch, overlap, race):
    times = completion_clock(monkeypatch)
    ship = shipmod.Ship(tmp_path, 'ordinary', 'operator', tmp_path, {}, {}, {})
    pool = shipmod.Pool('ordinary-pool', 'synthetic', endpoint='http://ordinary.invalid')
    ship.pools[pool.name] = pool
    # Both seats it resolves below, declared in the ship and its file alike, on that pool.
    specs = declare(ship, 'ordinary-alpha', 'ordinary-beta', write=True, pools=False, name='ordinary', pool=pool.name,
                    provider=pool.provider, endpoint=pool.endpoint, session='ordinary-session')
    origin = datetime(2040, 1, 1, tzinfo=timezone.utc)
    at = [origin]
    monkeypatch.setattr(synthetic_record, 'now', lambda: at[0])
    # The gate's readings are dated 10 s after the real clock, at each reading, never at one time taken at setup: a
    # record this test writes is then never within a filesystem tick of a reading (accounting_gate.capture's
    # 'tick-young'), however slowly the test runs, exactly as in a fast run. A setup-time constant was overtaken on a
    # loaded runner: alpha's later turn, written 8 s or more after setup, read young and stayed dirty beside beta's.
    ahead = 10_000_000_000
    clock = SimpleNamespace(time_ns=lambda: time.time_ns() + ahead, monotonic=lambda: clock.now, now=0.0)
    monkeypatch.setattr(accounting_gate, 'time', clock)
    reader = FakeHarness()
    owners, selected = {}, []
    def create(name, label, start, end):
        home = ship.runtime / 'seats' / name / 'home'
        writer = ClaudeShape(home, tmp_path / 'workspace', label, 'ordinary-model')
        at[0] = origin + timedelta(minutes=start)
        writer.begin('Ordinary synthetic work.', 'ordinary-model', 'high')
        if end is not None:
            at[0] = origin + timedelta(minutes=end)
            writer.end('Ordinary synthetic result.')
        record_owner.register(trusted_files.of_home(home), writer.path, 'fake')
        owners.setdefault(name, []).append(record_owner.Owned(writer.path, 'fake', reader))
        return writer
    older = create('ordinary-alpha', 'ordinary-older', 0, 10)
    for i in range(64):
        create('ordinary-alpha', f'ordinary-history-{i:03}', 100 + 20 * i, 110 + 20 * i)
    active = create('ordinary-alpha', 'ordinary-active', 4 if overlap else 3000, None if overlap else 3010)
    beta = create('ordinary-beta', 'ordinary-other-seat', 5000, 5010)
    for name, current in [('ordinary-alpha', active), ('ordinary-beta', beta)]:
        home = current.path.parents[2]
        spec = specs[name]
        selected.append(SimpleNamespace(name=name, home=home, trusted=trusted_files.of_home(home), harness=reader,
                        spec=spec, pool=pool,
                        session=SimpleNamespace(human=False), pane=lambda: None, launched=lambda: None,
                        record=lambda path=current.path: path))
    svc = Service(ship, SimpleNamespace())
    svc.resolved_seats = lambda: selected
    svc.heartbeat = lambda: None
    logs = []
    svc.log = lambda event, **data: logs.append((event, data))
    svc.publish_accounting_health = lambda **kwargs: None
    monkeypatch.setattr(record_owner, 'records', lambda seat: owners[seat.name])
    if overlap:
        monkeypatch.setattr(post, 'now', lambda: origin - timedelta(minutes=20))
        order = svc.store.new('order', 'ordinary-supervisor', 'ordinary-alpha', 'Ordinary synthetic order.')
        monkeypatch.setattr(post, 'now', lambda: origin + timedelta(minutes=5))
        svc.store.new('answer', 'ordinary-alpha', 'ordinary-supervisor', 'Ordinary synthetic progress.', re=order.id)
    driver = Driver()
    try:
        finish(driver, svc)
        partitions = driver.gate.partitions
        assert partitions.baseline is not None and not svc.ledger.catching_up()
        baseline = svc.ledger.db.serialize()
        due = driver.gate.due
        late_order = None
        if race == 'post':
            assert svc.ledger.db.execute('SELECT status FROM turn_attribution WHERE record=?',
                                        (str(beta.path),)).fetchone() == ('unassociated',)
        if overlap:
            assert svc.ledger.db.execute('SELECT status FROM turn_attribution WHERE record=?',
                                        (str(older.path),)).fetchone() == ('attributed',)
            at[0] = origin + timedelta(minutes=6)
            active.end('Ordinary closure overlapping the old post.')
        else:
            at[0] = origin + timedelta(minutes=3020)
            active.begin('Ordinary new disjoint turn.', 'ordinary-model', 'high')
            at[0] = origin + timedelta(minutes=3030)
            active.end('Ordinary new result.')
        if race:
            finish_gate = driver.gate.finish

            def finish_with_race(*args, **kwargs):
                nonlocal late_order
                assert kwargs['committed'] and svc.ledger.ingested(active.path) == 2
                assert svc.ledger.ingested(beta.path) == 1
                at[0] = origin + timedelta(minutes=5020)
                beta.begin('Ordinary work in another partition.', 'ordinary-model', 'high')
                at[0] = origin + timedelta(minutes=5030)
                beta.end('Ordinary concurrent result.')
                if race == 'post':
                    at[0] = origin + timedelta(minutes=4990)
                    late_order = svc.store.new('order', 'ordinary-supervisor', 'ordinary-beta',
                                               'Ordinary order filed after accounting.')
                    at[0] = origin + timedelta(minutes=5005)
                    svc.store.new('answer', 'ordinary-beta', 'ordinary-supervisor',
                                  'Ordinary progress during the first beta turn.', re=late_order.id)
                    at[0] = origin + timedelta(minutes=5015)
                    svc.store.new('report', 'ordinary-beta', 'ordinary-supervisor',
                                  'Ordinary work complete before the second beta turn.', re=late_order.id)
                return finish_gate(*args, **kwargs)

        previous = driver.job
        with monkeypatch.context() as during:
            if race:
                during.setattr(post, 'now', lambda: at[0])
                during.setattr(driver.gate, 'finish', finish_with_race)
            finish(driver, svc)
        assert driver.job == previous + 1 and driver.scope == {'ordinary-alpha'}
        start = [data for event, data in logs if event == 'accounting-job-start'][-1]
        assert start['scope'] == ['ordinary-alpha']
        assert start['sources'] == len(owners['ordinary-alpha'])
        assert start['sources'] > 1, 'the entire affected seat, not just its changed native file'
        if race:
            assert partitions.baseline is not None
            assert partitions.dirty == {str(beta.path)}
            assert not driver.retry_seats and driver.full_continuation is None
            alpha_proof = partitions.marks[str(active.path)], partitions.certified['ordinary-alpha']
            assert alpha_proof[0] == dict(partitions.baseline.inputs[0])[str(active.path)]
            beta_proof = partitions.certified['ordinary-beta']
            finish(driver, svc)
            assert driver.job == previous + 2 and driver.scope == {'ordinary-beta'}
            assert [data['sources'] for event, data in logs if event == 'accounting-job-start'][-1] == 1
            assert alpha_proof == (partitions.marks[str(active.path)], partitions.certified['ordinary-alpha'])
            assert (partitions.certified['ordinary-beta'] != beta_proof) == (race == 'post')
            assert not partitions.dirty and not partitions.dirty_seats
            assert not svc.ledger.catching_up() and svc.ledger.ingested(beta.path) == 2
            finish(driver, svc)
            assert driver.job == previous + 2, 'no full reconstruction after a proved retry'
            if late_order is not None:
                verdicts = [(d['status'], d['orders']) for d in svc.ledger.attributions.details()
                            if d['record'] == str(beta.path)]
                assert verdicts == [('attributed', [late_order.id]), ('unassociated', [])]
            clock.now = due - 1
            assert driver.gate.due == due == accounting_gate.BACKSTOP
            assert not driver.gate.allowed(svc)
            clock.now = due
            assert driver.gate.allowed(svc) and driver.gate.decision['backstop'] == 1 and driver.gate.scope is None
        scoped = accounting_rows(svc.ledger)
        path_completion = completion_rows(svc.ledger)
        rollups = {by: svc.ledger.rollup(by) for by in ('order', 'pool', 'seat')}
        if overlap:
            assert svc.ledger.db.execute('SELECT status FROM turn_attribution WHERE record=?',
                                        (str(older.path),)).fetchone() == ('unresolved',)
        driver.close()
        svc.ledger.close()
        (ship.runtime / 'ledger.sqlite').write_bytes(baseline)
        svc.ledger = Ledger(ship.runtime / 'ledger.sqlite')
        reference = Driver()
        times.append('2026-12-14T02:00:00+00:00')
        try:
            finish(reference, svc)
            assert reference.scope is None
            assert accounting_rows(svc.ledger) == scoped
            assert_completions(svc, path_completion, completion_rows(svc.ledger), times)
            assert {by: svc.ledger.rollup(by) for by in rollups} == rollups
        finally:
            reference.close()
    finally:
        driver.close()
        svc.ledger.close()


def append_turn(writer, text):
    writer.begin(text, writer.model, 'high')
    writer.tool('synthetic-tool', 'synthetic input', 'synthetic output', False)
    writer.end('Ordinary synthetic result.')


# The races whose path changes no accounting row after the first full job (the initial book): their reference full job,
# starting from that book, is unchanged and keeps its time; every other race's reference commits changes.
UNCHANGED_REFERENCE = ('unknown', 'unknown-disappeared', 'settings', 'other-writer')


@pytest.mark.parametrize('race', ['young-record', 'young-wal', 'changed', 'disappeared',
                                 'unknown-disappeared', 'unknown', 'shared', 'retired', 'settings', 'other-writer'])
def test_full_record_races_replay_affected_owners_or_start_full(tmp_path, monkeypatch, race):
    times = completion_clock(monkeypatch)
    real_ns = time.time_ns
    svc, alpha, beta = two_seats(tmp_path, monkeypatch)
    record = beta.record()
    writer = ClaudeShape(beta.home, tmp_path / 'workspace', record.stem, 'synthetic-model')
    clock = SimpleNamespace(wall=real_ns() + 20_000_000_000, now=0.0)
    monkeypatch.setattr(accounting_gate, 'time', SimpleNamespace(
        time_ns=lambda: clock.wall, monotonic=lambda: clock.now))
    # Include a post scope and attributed output in the full-replay comparison.
    after_turns = datetime.now(timezone.utc)
    monkeypatch.setattr(post, 'now', lambda: after_turns)
    order = svc.store.new('order', 'ordinary-supervisor', beta.name, 'Ordinary synthetic order.')
    monkeypatch.setattr(post, 'now', lambda: after_turns + timedelta(minutes=2))
    svc.store.new('answer', beta.name, 'ordinary-supervisor', 'Ordinary synthetic progress.', re=order.id)
    monkeypatch.setattr(synthetic_record, 'now', lambda: after_turns + timedelta(minutes=1))
    append_turn(writer, 'Ordinary work on the order.')
    driver = Driver()
    try:
        finish(driver, svc)
        partitions = driver.gate.partitions
        assert partitions.baseline is not None
        assert svc.ledger.ingested(record) == 4
        assert svc.ledger.db.execute('SELECT status FROM turn_attribution WHERE record=? AND turn=3',
                                     (str(record),)).fetchone() == ('attributed',)
        initial = svc.ledger.db.serialize()

        target = record
        if race == 'young-record':
            append_turn(writer, 'Ordinary work in a young record.')
        if race == 'young-wal':
            target = Path(str(record) + '-wal')
            target.write_bytes(b'Ordinary synthetic WAL metadata.')
        if race in ('young-record', 'young-wal'):
            os.utime(target, ns=(clock.wall, clock.wall))
        if race in ('unknown', 'unknown-disappeared'):
            target = beta.home / 'ordinary-unowned-record'
            target.write_text('Ordinary synthetic input.')
            driver.gate.records.add(str(target))
        if race in ('disappeared', 'unknown-disappeared'):
            retained = record_location.destination(target)
            retained.parent.mkdir(parents=True)
            retained.write_bytes(target.read_bytes())
            if race == 'disappeared':
                writer.path = retained
                append_turn(writer, 'Ordinary work found only in the retained copy.')
            # The other copy is already watched, so its appearance cannot stand in for the lost path.
            driver.gate.records.add(str(retained))
        if race == 'shared':
            sources = record_owner.records
            monkeypatch.setattr(record_owner, 'records', lambda seat: sources(seat) + sources(beta)
                                if seat is alpha else sources(seat))
        if race == 'retired':
            svc.resolved_seats = lambda: [alpha]
        if race in ('unknown', 'shared', 'retired'):
            os.utime(target, ns=(clock.wall, clock.wall))

        original_finish = driver.gate.finish

        def finish_with_race(*args, **kwargs):
            assert kwargs['committed'] and kwargs['full'] and not driver.invalid
            assert driver.process is not None and driver.process.poll() is None
            assert svc.ledger.ingested(record) == (5 if race == 'young-record' else 4)
            if race == 'changed':
                append_turn(writer, 'Ordinary independent work after the child planned.')
            elif race in ('disappeared', 'unknown-disappeared'):
                target.unlink()
            elif race == 'settings':
                svc.ship.file.write_text(svc.ship.file.read_text() + '# Ordinary declaration change.\n')
            elif race == 'other-writer':
                other = sqlite3.connect(svc.runtime / 'ledger.sqlite')
                try:
                    other.execute('PRAGMA user_version=42')
                finally:
                    other.close()
            clock.wall += 10_000_000_000
            return original_finish(*args, **kwargs)

        clock.now = accounting_gate.BACKSTOP
        with monkeypatch.context() as during:
            during.setattr(driver.gate, 'finish', finish_with_race)
            finish(driver, svc)
        assert driver.job == 2 and driver.scope is None
        diagnostic = driver.gate.previous
        assert diagnostic['completed'] == 0
        assert not driver.retry_seats and driver.full_continuation is None
        assert driver.gate.allowed(svc), 'the finished full job still owes another observation'

        scoped = race in ('young-record', 'young-wal', 'changed', 'disappeared')
        assert diagnostic['partition-certified'] == int(scoped)
        assert diagnostic['begin_valid'] == int(race not in ('young-record', 'young-wal', 'unknown', 'shared', 'retired'))
        if race == 'other-writer':
            assert diagnostic['end']['sql']['data_version'] == 1
        if scoped:
            assert driver.gate.scope == {beta.name}
            assert partitions.baseline is not None and str(target) in partitions.dirty
            if race == 'disappeared':
                assert str(target) not in dict(partitions.baseline.inputs[0])
            due = driver.gate.due
            alpha_proof = partitions.marks[str(alpha.record())], partitions.certified[alpha.name]
        else:
            assert driver.gate.scope is None and partitions.baseline is None

        finish(driver, svc)
        assert driver.job == 3 and driver.scope == ({beta.name} if scoped else None)
        assert svc.ledger.ingested(record) == (5 if race in ('young-record', 'changed', 'disappeared') else 4)
        assert not driver.gate.allowed(svc)
        if scoped:
            assert alpha_proof == (partitions.marks[str(alpha.record())], partitions.certified[alpha.name])
            clock.now = due - 1
            assert driver.gate.due == due == 2 * accounting_gate.BACKSTOP
            assert not driver.gate.allowed(svc)
            clock.now = due
            assert driver.gate.allowed(svc) and driver.gate.decision['backstop'] == 1

        actual = accounting_rows(svc.ledger)
        path_completion = completion_rows(svc.ledger)
        rollups = {by: svc.ledger.rollup(by) for by in ('order', 'pool', 'seat')}
        driver.close()
        svc.ledger.close()
        (svc.runtime / 'ledger.sqlite').write_bytes(initial)
        svc.ledger = Ledger(svc.runtime / 'ledger.sqlite')
        epoch = json.dumps(svc.accounting_epoch)
        # The initial book: the first full job's rows, its catch-up settled, its completion at the path's time.
        starting = accounting_rows(svc.ledger)
        assert completion_rows(svc.ledger) == [(times[0], epoch)] and svc.ledger.catching_up() is False
        # A scoped job alone never advances the time, even where it changed rows.
        assert path_completion == [(times[0], epoch)]
        reference = Driver()
        times.append('2026-12-14T02:00:00+00:00')
        try:
            finish(reference, svc)
            assert reference.scope is None
            assert accounting_rows(svc.ledger) == actual
            if race in UNCHANGED_REFERENCE:
                assert actual == starting and accounting_rows(svc.ledger) == starting, 'nothing changed after it'
                assert completion_rows(svc.ledger) == [(times[0], epoch)], 'an unchanged pass keeps its time'
            else:
                assert completion_rows(svc.ledger) == [(times[-1], epoch)], 'a pass with changes records its own'
            assert svc.ledger.catching_up() is False
            assert {by: svc.ledger.rollup(by) for by in rollups} == rollups
        finally:
            reference.close()
    finally:
        driver.close()
        svc.ledger.close()
