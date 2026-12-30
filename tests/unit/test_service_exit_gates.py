"""The direct exit's own gates, its lock release and its refusal row, in process: os._exit, the exit callbacks and the
thread table are stand-ins, so this test process never exits and pytest's own callbacks are never run."""
import json
import logging
import os
import sys
import threading
from types import SimpleNamespace

import pytest

from quarterdeck import service, shutdown


class Exited(BaseException):
    pass


@pytest.fixture
def exit_path(monkeypatch):
    """The gates all passing: the main thread alone, no threading exit hook, callbacks that run and fail nothing."""
    import atexit
    seen = SimpleNamespace(order=[], exited=[])
    monkeypatch.setattr(threading, 'enumerate', lambda: [threading.main_thread()])
    monkeypatch.setattr(threading, '_threading_atexits', [], raising=False)
    monkeypatch.setattr(atexit, '_run_exitfuncs', lambda: seen.order.append('callbacks'))

    def exited(status):
        seen.exited.append(status)
        raise Exited

    monkeypatch.setattr(shutdown.os, '_exit', exited)
    return seen


def release(seen, *, fail=False):
    def released():
        seen.order.append('release')
        if fail:
            raise OSError('generated close failure')
    return released


def test_a_passing_exit_releases_the_locks_after_the_callbacks_and_exits_once(exit_path):
    with pytest.raises(Exited):
        shutdown.exit_after_callbacks(3, release=release(exit_path))
    assert exit_path.order == ['callbacks', 'release'] and exit_path.exited == [3]


def test_a_lock_close_that_raises_keeps_the_ordinary_path(exit_path):
    assert shutdown.exit_after_callbacks(0, release=release(exit_path, fail=True)) == 'lock-close'
    assert exit_path.order == ['callbacks', 'release'] and exit_path.exited == []


@pytest.mark.parametrize('case, word', [('status', 'status'), ('threads', 'threads'),
                                        ('thread-exit-hooks', 'thread-exit-hooks'), ('platform', 'platform')])
def test_each_early_gate_declines_by_its_word_before_any_callback(exit_path, monkeypatch, case, word):
    status = 0
    if case == 'status':
        status = 'zero'
    elif case == 'threads':
        monkeypatch.setattr(threading, 'enumerate', lambda: [threading.main_thread(), object()])
    elif case == 'thread-exit-hooks':
        monkeypatch.setattr(threading, '_threading_atexits', [lambda: None], raising=False)
    else:
        monkeypatch.setattr(sys, 'platform', 'other')
    assert shutdown.exit_after_callbacks(status, release=release(exit_path)) == word
    assert exit_path.order == [] and exit_path.exited == []


def test_a_handler_flush_failure_declines_before_the_callbacks(exit_path):
    class FailingFlush(logging.Handler):
        def emit(self, record):
            pass

        def flush(self):
            raise OSError('generated handler flush failure')

    handler = FailingFlush()
    try:
        assert shutdown.exit_after_callbacks(0, release=release(exit_path)) == 'log-flush'
    finally:
        handler.flush = lambda: None  # never failing again, wherever logging still holds it
        handler.close()
    assert exit_path.order == [] and exit_path.exited == []


def test_a_callback_failure_or_a_changed_hook_declines_after_the_one_run(exit_path, monkeypatch):
    import atexit

    def failing():
        exit_path.order.append('callbacks')
        sys.unraisablehook(SimpleNamespace(exc_type=ValueError, exc_value=ValueError('generated'),
                                           exc_traceback=None, err_msg=None, object=None))

    monkeypatch.setattr(sys, 'unraisablehook', lambda error: None)
    monkeypatch.setattr(atexit, '_run_exitfuncs', failing)
    assert shutdown.exit_after_callbacks(0, release=release(exit_path)) == 'callback'

    def changing():
        exit_path.order.append('callbacks')
        sys.unraisablehook = lambda error: None

    monkeypatch.setattr(atexit, '_run_exitfuncs', changing)
    assert shutdown.exit_after_callbacks(0, release=release(exit_path)) == 'hook-changed'
    assert exit_path.order == ['callbacks', 'callbacks'] and exit_path.exited == []


def lock_handle(order, *, fail=False):
    class Handle:
        def close(self):
            order.append('primary')
            if fail:
                raise OSError('generated primary close failure')
    return Handle()


def test_the_locks_close_legacy_first_then_primary_each_once(tmp_path):
    order = []
    legacy = os.open(tmp_path / 'legacy', os.O_RDWR | os.O_CREAT, 0o600)
    running = SimpleNamespace(legacy_lock=legacy, lock=lock_handle(order))
    original = lock_handle(order).__class__.close

    def primary(self):
        with pytest.raises(OSError):
            os.fstat(legacy)  # the legacy descriptor is already closed
        original(self)

    running.lock.__class__.close = primary
    service.Service.release_locks(running)
    assert order == ['primary'] and running.legacy_lock is None and running.lock is None


def test_a_legacy_close_that_raises_leaves_the_primary_lock_held(tmp_path):
    order = []
    held = lock_handle(order)
    running = SimpleNamespace(legacy_lock=-1, lock=held)  # a descriptor the system refuses to close
    with pytest.raises(OSError):
        service.Service.release_locks(running)
    assert order == [] and running.lock is held and running.legacy_lock is None  # never tried again


def test_a_primary_close_that_raises_is_not_tried_again():
    order = []
    running = SimpleNamespace(legacy_lock=None, lock=lock_handle(order, fail=True))
    with pytest.raises(OSError):
        service.Service.release_locks(running)
    assert order == ['primary'] and running.lock is None
    service.Service.release_locks(running)  # nothing left to close
    assert order == ['primary']


def rows(runtime):
    return [json.loads(line) for line in (runtime / 'log' / 'service.jsonl').read_text().splitlines()]


@pytest.fixture
def drained(monkeypatch):
    """The writer's drain waits for its own event, never a real-time bound: the row is written before the call returns."""
    monkeypatch.setattr(shutdown, '_wait', lambda event, seconds: event.wait())


@pytest.mark.parametrize('gate, word', [('threads', 'threads'), ('lock-close', 'lock-close'),
                                        ('journals', 'journals'), ('usage-poll', 'usage-poll'),
                                        ('something else', 'unknown'), (None, 'unknown')])
def test_the_refusal_row_carries_one_fixed_word_and_the_stop_identity(tmp_path, drained, gate, word):
    (tmp_path / 'log').mkdir()
    shutdown.log_refused(tmp_path, 4242, '777', 99, gate)
    row, = rows(tmp_path)
    assert set(row) == {'at', 'event', 'pid', 'start', 'stop_ns', 'gate', 'dropped_before'}
    assert (row['event'], row['gate'], row['pid'], row['start'], row['stop_ns']) == (
        'stop-exit-refused', word, 4242, '777', 99)


def test_a_refusal_row_that_cannot_be_written_changes_nothing(tmp_path, monkeypatch, drained):
    def refuse(*_):
        raise OSError('generated writer failure')
    monkeypatch.setattr(shutdown, '_append', refuse)
    shutdown.log_refused(tmp_path, 4242, '777', 99, 'threads')  # returns, raises nothing
    assert not (tmp_path / 'log' / 'service.jsonl').exists()


def test_only_a_received_stop_writes_its_refusal(tmp_path, monkeypatch):
    written = []
    monkeypatch.setattr(shutdown, 'log_refused', lambda *args: written.append(args))
    running = SimpleNamespace(runtime=tmp_path, stop=SimpleNamespace(stop_ns=None, pid=1, owner=None))
    service.Service.exit_refused(running, 'journals')
    running.stop = SimpleNamespace(stop_ns=5, pid=6, owner=dict(start='7'))
    service.Service.exit_refused(running, 'journals')
    assert written == [(tmp_path, 6, '7', 5, 'journals')]


def test_every_word_is_fixed_and_named_once():
    assert len(set(shutdown.INCOMPLETE_WORDS + shutdown.EXIT_WORDS)) == len(shutdown.INCOMPLETE_WORDS + shutdown.EXIT_WORDS)
    assert shutdown.REFUSAL_WORDS == {*shutdown.INCOMPLETE_WORDS, *shutdown.EXIT_WORDS, 'unknown'}
    # The service's completeness terms, in the order the first failing one is named; the usage poll's close is one.
    assert shutdown.INCOMPLETE_WORDS == ('not-received', 'deferred', 'observations', 'accounting', 'ledger',
                                         'status-reader', 'sample', 'store', 'usage-poll', 'journals')
