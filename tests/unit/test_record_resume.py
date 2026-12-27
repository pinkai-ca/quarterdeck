"""Whole-record recovery with the global catch-up still pending. Only synthetic seats and records."""

from collections import Counter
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
from .test_accounting_scoped_replay import accounting_rows, append_turn, completion_rows
from .test_accounting_slices import finish, two_seats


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


def result(svc, driver, order):
    finish(driver, svc, timeout=60)
    book = svc.ledger
    assert driver.job == 1 and driver.scope is None and not driver.invalid
    assert not book.catching_up() and book.last_completion().current is True
    details = book.attributions.details()
    assert all(row['status'] != 'pending' for row in details)
    assert any(row['status'] == 'attributed' and row['orders'] == [order.id] for row in details)
    return accounting_rows(book), [book.rollup(by) for by in ('seat', 'pool', 'order')]


@pytest.mark.parametrize('change', ['rollback', 'unchanged', 'source', 'launch', 'reader', 'turn', 'verdict'])
def test_restart_with_committed_records_and_unfinished_catchup(tmp_path, monkeypatch, change):
    origin = datetime(2040, 1, 1, tzinfo=timezone.utc)
    seconds = count()
    monkeypatch.setattr(synthetic_record, 'now', lambda: origin + timedelta(seconds=next(seconds)))
    with monkeypatch.context() as initial:
        if change == 'reader':
            keys = record_resume_worker.prior_keys()
            initial.setattr(reader_stamp, 'readers', lambda root=None: keys)
        svc, first, path, other, writer = two_seats(tmp_path, monkeypatch)
        svc.ship.file.write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
        seats = [first, other]
        epoch = svc.accounting_epoch
        book = svc.ledger
        with closing(book), closing(Observed(tmp_path / 'initial', prior=change == 'reader')) as driver:
            initial.setattr(post, 'now', lambda: origin - timedelta(minutes=1))
            order = svc.store.new('order', 'supervisor', first.name, 'Synthetic assignment.')
            initial.setattr(post, 'now', lambda: origin + timedelta(seconds=1))
            svc.store.new('answer', first.name, 'supervisor', 'Synthetic update.', re=order.id)
            pending(book)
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

    resumed = reopen(svc.ship, seats)
    with closing(resumed.ledger) as book, closing(Observed(tmp_path / 'resume')) as driver:
        assert (resumed.accounting_epoch != epoch) == (change == 'reader')
        pending(book)
        if change in ('turn', 'verdict'):
            with book.db:
                update = 'turns SET written=0' if change == 'turn' else 'turn_attribution SET valid=0'
                book.db.execute(f'UPDATE {update} WHERE record=?', (str(writer.path),))
            assert not saved(book, 'attribution_records')
            assert (str(writer.path) in saved(book, 'record_accounting')) == (change == 'verdict')
        actual = result(resumed, driver, order)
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

    # Same source paths, metadata, post graph and launch evidence, with an empty book and a fresh child.
    book.path.rename(tmp_path / 'resumed.sqlite')
    full = reopen(svc.ship, seats)
    with closing(full.ledger) as book, closing(Driver()) as driver:
        assert result(full, driver, order) == actual
