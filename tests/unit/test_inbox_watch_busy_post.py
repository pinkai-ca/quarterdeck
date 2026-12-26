"""An inbox watch waits out a long hold of its own seat's post: it stays armed, says so, and retires cleanly."""

from pathlib import Path
import threading
import time

import pytest

from quarterdeck import post, ship_locks

SEAT = 'seat-synthetic'
WAIT = 0.05      # a post's whole wait, as 30 s is to the afternoon's 40 s hold
HOLD = 10 * WAIT  # the hold, longer than any one wait
BOUND = 60       # seconds for an awaited event to happen at all; never a measure of speed


@pytest.fixture
def runtime(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(ship_locks, 'WAIT', WAIT)
    return tmp_path / 'runtime-synthetic'


def hold(runtime, until):
    """Hold the seat's post from another thread until UNTIL is set; return once it is held."""
    taken = threading.Event()

    def keep():
        with post.admission(runtime, SEAT, wait=BOUND):
            taken.set()
            until.wait(BOUND)

    thread = threading.Thread(target=keep)
    thread.start()
    assert taken.wait(BOUND)
    return thread


def send(runtime):
    """A message for the seat, admitted however briefly the watch's own look holds its post."""
    deadline = time.monotonic() + BOUND
    while True:
        try:
            return post.Store(runtime).new('order', 'issuer', SEAT, 'Synthetic work for the watch')
        except ship_locks.Busy:
            assert time.monotonic() < deadline
            time.sleep(WAIT / 5)


def retirement(runtime) -> Path:
    return post.watch_file(runtime, SEAT).with_name('watch-retirement.json')


@pytest.mark.parametrize('when', ['while armed', 'at registration', 'at retirement'])
def test_the_watch_survives_a_hold_longer_than_its_wait(runtime, when, monkeypatch, capsys):
    release, results, errors = threading.Event(), [], []
    retire = post._retire_watch

    def waiter():
        try:
            results.append(post.wait_batch(runtime, SEAT, interval=WAIT / 2, stop_after=BOUND))
        except BaseException as error:  # noqa: BLE001 - the test reports whatever ended the watch
            errors.append(error)

    if when == 'at retirement':
        def held_retire(*args):
            holder = hold(runtime, release)
            threading.Timer(HOLD, release.set).start()
            try:
                retire(*args)
            finally:
                holder.join(BOUND)
        monkeypatch.setattr(post, '_retire_watch', held_retire)
    watching = threading.Thread(target=waiter)
    holder = None
    if when == 'at registration':
        holder = hold(runtime, release)  # held before the watch registers
    watching.start()
    if when == 'while armed':
        deadline = time.monotonic() + BOUND
        while not post.watch_file(runtime, SEAT).exists():  # registered: armed
            assert time.monotonic() < deadline and not errors
            time.sleep(WAIT / 5)
        holder = hold(runtime, release)  # taken between two of its looks
    if holder is not None:
        time.sleep(HOLD)  # the post stays held past several of the watch's waits
        assert watching.is_alive() and not errors, 'the watch ended on a busy post'
        if when == 'while armed':
            assert post.watch_reading(runtime, SEAT).armed is True
        during = capsys.readouterr().err
        release.set()
        holder.join(BOUND)
    message = send(runtime)
    watching.join(BOUND)
    assert not watching.is_alive() and not errors, errors
    [(messages, opened)] = results
    assert [m.id for m in messages] == [message.id] and len(opened) == 1
    assert not post.watch_file(runtime, SEAT).exists(), 'the watch did not retire'
    assert not retirement(runtime).exists(), 'an unconfirmed retirement was left behind'
    said = during if holder is not None else capsys.readouterr().err
    expected = {'while armed': post.WATCH_STILL_ARMED, 'at registration': post.WATCH_NOT_ARMED,
                'at retirement': post.WATCH_RETIRING}[when]
    assert said.count(f'qd inbox --wait: {SEAT}: {expected}') == 1, said  # said once for the one busy spell


def test_a_retirement_that_cannot_wait_longer_keeps_its_warning(runtime, monkeypatch):
    monkeypatch.setattr(post, 'WATCH_RETIRE_PATIENCE', HOLD)
    release = threading.Event()
    registration = {}
    retire = post._retire_watch

    def held_retire(*args):
        holder = hold(runtime, release)
        try:
            retire(*args)
        finally:
            release.set()
            holder.join(BOUND)
        registration.update(args[2])

    monkeypatch.setattr(post, '_retire_watch', held_retire)
    assert post.wait_batch(runtime, SEAT, interval=WAIT / 2, stop_after=0) is None
    assert retirement(runtime).exists(), 'a registration it could not confirm retired must keep its warning'
    assert registration['generation'] in retirement(runtime).read_text()
