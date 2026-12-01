"""The refresh act with C1, C2 and C3 together: a real holder of the seat's post, a busy lifecycle, the automatic
claim and the late disarm. A drydock copy, the fake harness and a private tmux server; no real seat."""
from __future__ import annotations

import fcntl
import hashlib
import os
import threading
import time

import pytest

from quarterdeck import handoff_refresh, lifecycle, post, seat as seatmod, ship_locks
from quarterdeck.seat import TransitionBusy

from .test_handoff_refresh import Case, ship  # noqa: F401  (the fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def admission_lock(ship, name):
    return ship_locks.path(ship.runtime, 'admission', hashlib.sha256(name.encode()).hexdigest() + '.lock')


def hold(ship, name):
    """Hold the seat's post admission from another open file description, as another process would."""
    descriptor = os.open(admission_lock(ship, name), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    return descriptor


def no_retry(said):
    assert 'tries again' not in said and 'Earlier steps of this command' not in said and 'applied later' not in said.replace(
        'never applied later', '')


def test_a_busy_lifecycle_refuses_and_saves_nothing(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    with lifecycle.claim(ship.runtime, 'worker-1', wait=0):
        said = case.act()
    assert said.startswith('refused: ') and 'another change of it is under way' in said
    assert case.uses() == [] and case.now().launched().pid == case.pid
    no_retry(said)


@pytest.mark.parametrize('stage', ['first check', 'second check'])
def test_a_busy_post_in_a_check_refuses(ship, tmux, monkeypatch, stage):
    case = Case(ship, tmux, monkeypatch)
    calls, real = [], handoff_refresh.stale

    def busy(*args):
        calls.append(1)
        if stage == 'first check' or len(calls) > 1:
            raise TransitionBusy('worker-1: its post is busy for the moment, so nothing was ended')
        return real(*args)
    monkeypatch.setattr(handoff_refresh, 'stale', busy)
    said = case.act()
    assert said.startswith('refused: ') and case.now().launched().pid == case.pid
    assert [use['phase'] for use in case.uses()] == ([] if stage == 'first check' else ['refused'])
    no_retry(said)


def test_a_post_busy_from_the_notice_to_the_start_ends_nothing_and_spends_the_use(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(ship_locks, 'WAIT', 0.3)
    real, held = case.store.new, []

    def notice_then_busy(kind, sender, to, body, **fields):
        message = real(kind, sender, to, body, **fields)
        if to == 'desk' and 'starts fresh now' in body:
            held.append(hold(ship, 'worker-1'))  # another holder from here on: the start meets a busy post
        return message
    monkeypatch.setattr(case.store, 'new', notice_then_busy)
    try:
        said = case.act()
    finally:
        for descriptor in held:
            os.close(descriptor)
    assert said.startswith('refused: ') and 'its post was busy, so nothing was ended' in said
    assert case.now().launched().pid == case.pid and case.uses()[0]['phase'] == 'refused'
    assert any(m.to == 'desk' and 'was NOT started fresh' in m.body for m in post.Store(ship.runtime).all())
    no_retry(said)


def test_after_the_stop_no_other_holder_can_take_the_post(ship, tmux, monkeypatch):
    """C2's lock-first admission: from before the old program ends until the new launch, the act holds the post."""
    case = Case(ship, tmux, monkeypatch)
    real, tried = seatmod.Seat._retire_window, []

    def kill_then_try(self, launched):
        real(self, launched)
        descriptor = os.open(admission_lock(ship, self.name), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            tried.append('taken')
        except BlockingIOError:
            tried.append('busy')
        finally:
            os.close(descriptor)
    monkeypatch.setattr(seatmod.Seat, '_retire_window', kill_then_try)
    said = case.act()
    assert tried == ['busy'] and said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)


def test_a_post_busy_for_one_second_waits_it_out(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    descriptor = hold(ship, 'worker-1')
    threading.Timer(1.0, os.close, (descriptor,)).start()
    started = time.monotonic()
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)
    assert time.monotonic() - started >= 0.9, 'it waited for the post, under the ordinary wait'


@pytest.mark.parametrize('outcome', ['refused', 'started'])
def test_compaction_is_disarmed_only_by_a_start_after_every_check(ship, tmux, monkeypatch, outcome):
    case = Case(ship, tmux, monkeypatch)
    disarmed = []
    real = seatmod.Seat._disarm_compaction
    monkeypatch.setattr(seatmod.Seat, '_disarm_compaction', lambda self: (disarmed.append(self.name), real(self)))
    if outcome == 'refused':
        case.state = case.state.__class__(**{**case.state.__dict__, 'turn_open': True})
    said = case.act()
    assert said.startswith('refused: ') == (outcome == 'refused')
    assert disarmed == ([] if outcome == 'refused' else ['worker-1']), 'a refusal disarms nothing; a start, once'
