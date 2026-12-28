"""Whole-record recovery with the global catch-up still pending. Only synthetic seats and records."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from itertools import count
import json
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from quarterdeck import accounting_slices, post, trusted_files
from quarterdeck.accounting_slices import Driver
from quarterdeck.harness import reader_stamp, synthetic_record
from quarterdeck.service import Service
from . import record_resume_worker
from .test_accounting_scoped_replay import all_rows, append_turn, completion_clock, completion_rows
from .test_accounting_slices import declare, finish, two_seats


class Observed(Driver):
    """Keep the planner's normal environment, pipes, parent identity and lifecycle."""

    def __init__(self, log, *, prior=False):
        super().__init__()
        self.log = log
        self.version = 'prior' if prior else 'current'

    def start(self, service):
        def launch(argv, **kwargs):
            assert argv[1:4] == ['-m', 'quarterdeck.accounting_slices', '--worker']
            args = [argv[0], record_resume_worker.__file__, self.log, self.version, *argv[3:]]
            return subprocess.Popen(args, **kwargs)

        child = SimpleNamespace(Popen=launch, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL)
        with patch.object(accounting_slices, 'subprocess', child):
            return super().start(service)

    def callbacks(self, service, deadline):
        # Even a fully transferred plan must leave completion for the parent's acceptance.
        if any(packet[0] == 'done' for packet, _ in self.events):
            pending(service.ledger)
        return super().callbacks(service, deadline)

    def calls(self):
        return Counter(self.log.read_text().splitlines())


def reopen(ship, seats):
    svc = Service(ship, SimpleNamespace())
    svc.resolved_seats = lambda: seats
    svc.log = lambda *args, **kwargs: None
    svc.heartbeat = lambda: None
    svc.publish_accounting_health = lambda **kwargs: None
    return svc


def pending(book):
    assert not book.db.in_transaction
    assert book.db.execute('SELECT pending FROM accounting_progress').fetchall() == [(1,)]
    assert completion_rows(book) == []


def saved(book, table):
    return {record for record, in book.db.execute(f'SELECT record FROM {table}')}


def cut_slice(svc, driver, monkeypatch, stop):
    """Expire the parent slice at a statement. It commits the entire packet, irrespective of child speed."""
    clock = SimpleNamespace(now=0.0)

    def trace(sql):
        if stop(sql):
            clock.now += 2 * accounting_slices.BUDGET

    with monkeypatch.context() as m:
        m.setattr(accounting_slices, 'time', SimpleNamespace(monotonic=lambda: clock.now))
        svc.ledger.db.set_trace_callback(trace)
        try:
            limit = time.monotonic() + 60
            while not clock.now and time.monotonic() < limit:
                driver.step(svc, wait=False)
                assert driver.active and not svc.accounting_health.failures
                pending(svc.ledger)
                time.sleep(0.005)
            assert clock.now
        finally:
            svc.ledger.db.set_trace_callback(None)


def progress(book, epoch, pending_flag):
    rows = book.db.execute('SELECT singleton, epoch, pending FROM accounting_progress').fetchall()
    if epoch is None or rows != [(1, json.dumps(epoch), pending_flag)]:
        pytest.fail('accounting_progress (singleton, epoch, pending)', pytrace=False)


def instance(book):
    row = book.db.execute('SELECT identity FROM claude_extra_usage_instance WHERE singleton=1').fetchone()
    if row is None or len(row[0]) != 32:
        pytest.fail('claude_extra_usage_instance.identity', pytrace=False)
    return row[0]


def empty_identity(book):
    pending(book)
    assert book.db.execute('PRAGMA journal_mode').fetchone() == ('delete',)
    populated = {name for name, rows in all_rows(book).items() if rows != b'[]'}
    assert populated == {'accounting_progress', 'claude_extra_usage_instance'}
    return instance(book)


def differences(book, reference, resumed):
    """Explain a failed exact comparison with schema names alone. Never print rows or their keys."""
    left, right = reference[0], resumed[0]
    names = []
    for table in sorted(left.keys() | right.keys()):
        if left.get(table) == right.get(table):
            continue
        if table not in left or table not in right:
            names.append(table)
            continue
        columns = book.db.execute('SELECT name, pk FROM pragma_table_info(?) ORDER BY cid', (table,)).fetchall()
        keys = [i for i, (_, pk) in enumerate(columns) if pk]
        if table == 'tool_calls':  # keyless, with possible repeated tool names in a turn
            keys = [i for i, (name, _) in enumerate(columns) if name in ('record', 'turn', 'name')]

        def grouped(data):
            groups = defaultdict(list)
            for row in json.loads(data):
                groups[tuple(row[i] for i in keys)].append(row)
            return groups

        a, b = grouped(left[table]), grouped(right[table])
        changed = set(keys) if a.keys() != b.keys() else set()
        for key in a.keys() & b.keys():
            for i in range(len(columns)):
                if Counter(row[i] for row in a[key]) != Counter(row[i] for row in b[key]):
                    changed.add(i)
        fields = ','.join(columns[i][0] for i in sorted(changed))
        names.append(f'{table}({fields})' if fields else table)
    for by, a, b in zip(('seat', 'pool', 'order'), reference[1], resumed[1], strict=True):
        if a != b:
            names.append(f'rollup({by})')
    return ', '.join(names)[:4096]


def result(svc, driver, order, current, identity, completed_at):
    book = svc.ledger
    if svc.accounting_epoch != current:
        pytest.fail('accounting_progress.epoch', pytrace=False)
    progress(book, current, 1)
    finish(driver, svc, timeout=60)
    assert driver.job == 1 and driver.scope is None and not driver.invalid
    assert not book.catching_up() and book.last_completion().current is True
    if instance(book) != identity:
        pytest.fail('claude_extra_usage_instance.identity', pytrace=False)
    progress(book, current, 0)
    if completion_rows(book) != [(completed_at, json.dumps(current))]:
        pytest.fail('accounting_completion (completed_at, epoch)', pytrace=False)
    details = book.attributions.details()
    assert all(row['status'] != 'pending' for row in details)
    assert any(row['status'] == 'attributed' and row['orders'] == [order.id] for row in details)
    return all_rows(book), [book.rollup(by) for by in ('seat', 'pool', 'order')]


@pytest.mark.parametrize('change', ['rollback', 'unchanged', 'source', 'launch', 'reader', 'turn', 'verdict'])
def test_restart_with_committed_records_and_unfinished_catchup(tmp_path, monkeypatch, change):
    origin = datetime(2040, 1, 1, tzinfo=timezone.utc)
    completed_at = completion_clock(monkeypatch)[0]  # compare the entire completion row too
    seconds = count()
    monkeypatch.setattr(synthetic_record, 'now', lambda: origin + timedelta(seconds=next(seconds)))
    with monkeypatch.context() as initial:
        if change == 'reader':
            keys = record_resume_worker.prior_keys()
            initial.setattr(reader_stamp, 'readers', lambda root=None: keys)
        svc, first, path, other, writer = two_seats(tmp_path, monkeypatch)
        declare(svc.ship, first.name, other.name, write=True)  # the file declares both seats the service holds
        seats = [first, other]
        epoch = svc.accounting_epoch
        book = svc.ledger
        with closing(book), closing(Observed(tmp_path / 'initial', prior=change == 'reader')) as driver:
            initial.setattr(post, 'now', lambda: origin - timedelta(minutes=1))
            order = svc.store.new('order', 'supervisor', first.name, 'Synthetic assignment.')
            initial.setattr(post, 'now', lambda: origin + timedelta(seconds=1))
            svc.store.new('answer', first.name, 'supervisor', 'Synthetic update.', re=order.id)
            # Preserve the per-ledger identity, before any driver step or interruption.
            identity = empty_identity(book)
            progress(book, epoch, 1)
            pristine = book.db.serialize()
            if change == 'rollback':
                # Commit the first record and just one turn of the second. Abort its checkpoint in a later slice.
                cut_slice(svc, driver, monkeypatch, lambda sql: driver.context[0] == str(writer.path)
                          and sql.startswith('INSERT OR REPLACE INTO turns '))
                assert book.ingested(path) == 10 and book.ingested(writer.path) == 1
                assert saved(book, 'record_accounting') == {str(path)}
                attempted = []
                book.db.create_function('attempt', 1, attempted.append)
                book.db.execute("""CREATE TEMP TRIGGER fail_checkpoint AFTER INSERT ON record_accounting
                                   BEGIN
                                       SELECT attempt(NEW.record);
                                       SELECT RAISE(ABORT, 'synthetic interruption');
                                   END""")
                until = time.monotonic() + 60
                while driver.active and time.monotonic() < until:
                    driver.step(svc)
                assert attempted == [str(writer.path)]
                assert not driver.active and svc.accounting_health.failures == 1
                assert saved(book, 'record_accounting') == {str(path)}
                assert not saved(book, 'attribution_records')
            else:
                # Ingestion follows seat order, replay follows record path order (synthetic-other before worker).
                cut_slice(svc, driver, monkeypatch, lambda sql: 'INTO attribution_records ' in sql)
                assert saved(book, 'record_accounting') == {str(path), str(writer.path)}
                assert saved(book, 'attribution_records') == {str(writer.path)}
            pending(book)
        # Positive controls for both probes before relying on their silence on restart.
        initial_calls = driver.calls()
        for record in (path, writer.path):
            assert initial_calls[f'read {record}'] == initial_calls[f'ingest 10 {record}'] == 1

    if change == 'source':
        append_turn(writer, 'An additional synthetic turn.')
    if change == 'launch':
        event = dict(record=str(writer.path), at=origin.isoformat(), pool='synthetic-pool', harness='fake')
        (other.trusted / trusted_files.LAUNCHES).write_text(json.dumps(event) + '\n')

    current = reader_stamp.attributions()
    resumed = reopen(svc.ship, seats)
    with closing(resumed.ledger) as book, closing(Observed(tmp_path / 'resume')) as driver:
        if (resumed.accounting_epoch != epoch) != (change == 'reader'):
            pytest.fail('accounting_progress.epoch transition', pytrace=False)
        pending(book)
        if change in ('turn', 'verdict'):
            with book.db:
                update = 'turns SET written=0' if change == 'turn' else 'turn_attribution SET valid=0'
                book.db.execute(f'UPDATE {update} WHERE record=?', (str(writer.path),))
            assert not saved(book, 'attribution_records')
            assert (str(writer.path) in saved(book, 'record_accounting')) == (change == 'verdict')
        actual = result(resumed, driver, order, current, identity, completed_at)
        expected_turns = 11 if change == 'source' else 10
        assert book.ingested(path) == 10 and book.ingested(writer.path) == expected_turns
        assert saved(book, 'record_accounting') == saved(book, 'attribution_records') == {str(path), str(writer.path)}
        if change == 'launch':
            assert book.db.execute('SELECT DISTINCT pool FROM turns WHERE record=?', (str(writer.path),)).fetchall() == [
                ('synthetic-pool',)]
        calls = Counter([f'inputs {path}'])  # the unfinished attribution always remains due
        if change != 'unchanged':
            calls.update([f'inputs {writer.path}'])
        if change not in ('unchanged', 'verdict'):
            calls.update([f'read {writer.path}', f'ingest {expected_turns} {writer.path}'])
        if change == 'reader':
            calls.update([f'read {path}', f'ingest 10 {path}'])
        assert driver.calls() == calls

    # Both writers and children are closed. Never attach an old journal to the pristine image.
    assert not any(book.path.with_name(book.path.name + suffix).exists() for suffix in ('-wal', '-shm', '-journal'))
    book.path.rename(tmp_path / 'resumed.sqlite')
    with book.path.open('xb') as target:
        target.write(pristine)
    full = reopen(svc.ship, seats)
    with closing(full.ledger) as book, closing(Driver()) as driver:
        if empty_identity(book) != identity:
            pytest.fail('claude_extra_usage_instance.identity', pytrace=False)
        reference = result(full, driver, order, current, identity, completed_at)
        if reference != actual:
            pytest.fail(differences(book, reference, actual), pytrace=False)
