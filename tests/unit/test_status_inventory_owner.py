"""The thread that opened a status inventory witness closes it before its job returns."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from contextvars import copy_context
import sqlite3
import threading
from types import SimpleNamespace
import weakref

import pytest

from quarterdeck import presentation, service, service_wait, ship, shutdown, status_worker, watch
from quarterdeck.ledger import Ledger, SourceCounts
from tests.unit.test_service_idle_pace import DormantThread

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


class Witness(sqlite3.Connection):
    def execute(self, *args, **kwargs):
        self.users.append(threading.current_thread())
        return super().execute(*args, **kwargs)

    def close(self):
        self.closers.append(threading.current_thread())
        return super().close()


@pytest.fixture
def witnesses(monkeypatch):
    """Observe the real witness only. Retain it so implicit destruction cannot pass for cleanup."""
    opened = []

    def connect(*args, **kwargs):
        assert kwargs.get('check_same_thread', True) is True
        db = sqlite3.connect(*args, factory=Witness, **kwargs)
        db.owner = threading.current_thread()
        db.users, db.closers = [], []
        opened.append(db)
        return db

    monkeypatch.setattr(watch, 'sqlite3', SimpleNamespace(
        connect=connect, Error=sqlite3.Error, OperationalError=sqlite3.OperationalError))
    return opened


def closed(db):
    assert db.users and set(db.users) == {db.owner}
    assert db.closers == [db.owner]
    if threading.current_thread() is db.owner:
        with pytest.raises(sqlite3.ProgrammingError, match='closed'):
            _ = db.in_transaction


@pytest.fixture
def current(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    current = ship.load(tmp_path)
    with Ledger(current.runtime / 'ledger.sqlite'):
        pass
    monkeypatch.setattr(watch, 'service_state', lambda *args: 'ok')
    return current


def read(current):
    assert watch.status_reading(current, SimpleNamespace())['native_records'] == SourceCounts()


def test_foreign_last_reference_drops_the_memo_but_cannot_close_the_live_witness(current, witnesses):
    memo = watch.HeldReadings()
    dropped = []
    reference = weakref.ref(memo, lambda _: dropped.append(threading.current_thread()))
    with memo.inventory.job():
        with watch.held_readings(memo):
            read(current)
        db, = witnesses
        handoff = [memo]
        del memo
        with ThreadPoolExecutor(1) as other:
            other.submit(handoff.clear).result()
        assert reference() is None
        assert len(dropped) == 1 and dropped[0] is not db.owner
        assert not db.closers and not db.in_transaction
    closed(db)


def test_same_memo_on_another_thread_has_its_own_job(current, witnesses):
    memo = watch.HeldReadings()

    def collect():
        with watch.held_readings(memo):
            read(current)

    with ThreadPoolExecutor(1) as other, memo.inventory.job():
        with watch.held_readings(memo):
            read(current)
            # A copied context can read but cannot borrow a connection or leave one behind.
            other.submit(copy_context().run, read, current).result()
        first, = witnesses
        other.submit(collect).result()
        _, second = witnesses
        assert first.owner is not second.owner
        closed(second)
        collect()
        assert memo.inventory.witness is first and not first.closers
    closed(first)


@pytest.mark.parametrize('fail', [False, True])
def test_worker_closes_even_if_the_last_command_fails(current, witnesses, monkeypatch, fail):
    def jobs(channel, owner, readings):
        for _ in range(2):
            with watch.held_readings(readings):
                read(current)
        db, = witnesses
        assert not db.closers
        if fail:
            raise ValueError('worker command')

    monkeypatch.setattr(status_worker, '_jobs', jobs)
    if fail:
        with pytest.raises(ValueError, match='worker command'):
            status_worker._worker(None, None)
    else:
        status_worker._worker(None, None)
    db, = witnesses
    closed(db)


@pytest.fixture
def svc(current, monkeypatch):
    instance = service.Service(current, SimpleNamespace())

    def publish(*args, **kwargs):
        read(current)
        return True

    monkeypatch.setattr(presentation, 'publish', publish)
    try:
        yield instance
    finally:
        instance.ledger.close()


def test_direct_full_publication_moves_between_threads_without_kept_connections(svc, witnesses):
    with ThreadPoolExecutor(1) as other:
        assert other.submit(svc.publish_status).result()
        first, = witnesses
        closed(first)
        assert svc.publish_status()
        _, second = witnesses
        assert first.owner is not second.owner
        closed(second)


@pytest.mark.parametrize('entry', ['tick', 'publish_status'])
@pytest.mark.parametrize('fail', [False, True])
def test_standalone_calls_end_their_own_job(svc, witnesses, monkeypatch, entry, fail):
    def refresh(*args, **kwargs):
        read(svc.ship)
        if fail:
            raise ValueError('status refresh')
        return True, object()

    def tick():
        assert svc.publish_status()
        assert not witnesses[-1].closers
        assert svc.publish_status()

    monkeypatch.setattr(presentation, 'publish_collected', refresh)
    monkeypatch.setattr(svc, '_tick', tick)
    for index in range(2):
        svc.status_request = ('post', frozenset())
        svc.status_kept = object()
        if fail:
            with pytest.raises(ValueError, match='status refresh'):
                getattr(svc, entry)()
        else:
            getattr(svc, entry)()
        assert len(witnesses) == index + 1
        closed(witnesses[index])
        assert svc.status_readings.inventory.witness is None


@pytest.mark.parametrize('end', ['return', 'tick-error', 'reader-error'])
def test_run_reuses_across_ticks_and_closes_before_reader_shutdown(svc, witnesses, monkeypatch, end):
    class Done(Exception):
        pass

    def close():
        db, = witnesses
        closed(db)
        if end == 'reader-error':
            raise ValueError('reader shutdown')
        return True

    # Keep the real run, tick and publication. No background duties or real waiting.
    monkeypatch.setattr(service.threading, 'Thread', DormantThread)
    monkeypatch.setattr(shutdown, 'Stop', lambda *args: SimpleNamespace(installed=lambda: suppress(Done)))
    monkeypatch.setattr(service_wait, 'Arrivals', lambda *_: SimpleNamespace(
        refresh=lambda *args, **kwargs: None, close=lambda: None))
    monkeypatch.setattr(status_worker, 'Reader', lambda: SimpleNamespace(close=close))
    svc.tmux.socket = 'synthetic'
    svc.clean_server_environment = svc.drain_accounting = lambda: None
    svc._rest = lambda *args: None
    ticks = []

    def tick():
        assert svc.publish_status()
        ticks.append(svc.status_readings.inventory.witness)
        if len(ticks) == 2:
            if end == 'tick-error':
                raise ValueError('tick interrupted')
            raise Done

    svc._tick = tick
    try:
        if end == 'return':
            svc.run()
        else:
            with pytest.raises(ValueError, match='tick interrupted' if end == 'tick-error' else 'reader shutdown'):
                svc.run()
    finally:
        svc.lock.close()
    db, = witnesses
    assert ticks == [db, db]
    closed(db)
