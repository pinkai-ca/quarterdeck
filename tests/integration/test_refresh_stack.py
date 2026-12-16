"""The refresh act with C1, C2 and C3 together: a real holder of the seat's post, a busy lifecycle, the automatic
claim and the late disarm. A drydock copy, the fake harness and a private tmux server; no real seat."""
from __future__ import annotations

import fcntl
import hashlib
import os
import threading
import time
from dataclasses import replace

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
    assert said.startswith('refused: ') and 'its post was busy for the whole wait' in said
    assert said.endswith('Earlier steps of this act may already have taken effect.') and said.count('nothing was ended') == 1
    assert case.now().launched().pid == case.pid and case.uses()[0]['phase'] == 'refused'
    assert any(m.to == 'desk' and 'stayed on its current conversation' in m.body for m in post.Store(ship.runtime).all())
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
    real = handoff_refresh._disarm_unless_held  # the act's own disarm, held for a compaction that holds
    monkeypatch.setattr(handoff_refresh, '_disarm_unless_held', lambda seat: (disarmed.append(seat.name), real(seat))[1])
    if outcome == 'refused':
        case.state = replace(case.state, turn_open=True)
    said = case.act()
    assert said.startswith('refused: ') == (outcome == 'refused')
    assert disarmed == ([] if outcome == 'refused' else ['worker-1']), 'a refusal disarms nothing; a start, once'


def test_a_short_post_wait_goes_through_under_the_shared_limit(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(handoff_refresh, 'POST_LIMIT', 3.0)
    descriptor = hold(ship, 'desk')  # the desk's post: the notice waits for it
    threading.Timer(0.5, os.close, (descriptor,)).start()
    assert case.act().splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)


def test_two_waits_share_one_limit_and_a_spent_limit_refuses_before_the_stop(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(handoff_refresh, 'POST_LIMIT', 1.5)
    desk = hold(ship, 'desk')
    threading.Timer(1.0, os.close, (desk,)).start()  # the notice waits 1 s of the 1.5 s
    real, held = case.store.new, []

    def then_the_seat(kind, sender, to, body, **fields):
        message = real(kind, sender, to, body, **fields)
        if to == 'desk' and 'starts fresh now' in body:
            held.append(hold(ship, 'worker-1'))  # the disarm and C2's admission now have 0.5 s between them
            threading.Timer(1.5, os.close, (held[-1],)).start()
        return message
    monkeypatch.setattr(case.store, 'new', then_the_seat)
    started = time.monotonic()
    said = case.act()
    took = time.monotonic() - started
    assert said.startswith('refused: ') and 'its post was busy for the whole wait' in said
    assert said.endswith('Earlier steps of this act may already have taken effect.') and said.count('nothing was ended') == 1
    assert case.now().launched().pid == case.pid and case.uses()[0]['phase'] == 'refused'
    print(f'\n[limit] two waits under one 1.5 s limit: refused after {took:.2f} s')
    assert took < 4, f'one shared limit, not one per wait ({took:.1f} s)'


def test_a_desk_whose_post_is_held_refuses_before_the_stop_within_the_limit(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(handoff_refresh, 'POST_LIMIT', 1.0)
    descriptor = hold(ship, 'desk')
    try:
        started = time.monotonic()
        said = case.act()
        took = time.monotonic() - started
    finally:
        os.close(descriptor)
    assert said.startswith('refused: ') and 'the notice before its fresh start could not be posted' in said
    print(f'\n[limit] a desk post held throughout, 1.0 s limit: refused after {took:.2f} s')
    assert case.now().launched().pid == case.pid and took < 3, f'{took:.1f} s'


def test_no_view_of_a_queued_refresh_request_offers_a_cancel_command(ship, tmux):
    from quarterdeck import request_queue, ship_locks, watch
    lock = ship_locks.path(ship.runtime, 'request.lock')  # as a running ship has it: other kinds are offered a cancel
    ship_locks.prepare(lock)
    lock.touch(mode=0o600)
    path = request_queue.enqueue(ship.runtime, 'refresh', {'seat': 'worker-1', 'order': 'ord-x'}, name='120000-refresh-1')
    other = request_queue.enqueue(ship.runtime, 'stop', {'seat': 'worker-1'}, name='120000-stop-1')
    rows = request_queue.pending(ship.runtime)
    by_kind = {row['kind']: request_queue.describe(row) for row in rows}
    assert 'cancel' not in by_kind['refresh'] and 'qd cancel 120000-stop-1' in by_kind['stop'], by_kind
    assert 'cancel' not in request_queue.headline([r for r in rows if r['kind'] == 'refresh'][0])
    table = '\n'.join(watch.render_table(watch.status_reading(ship, tmux)))
    seat_view = '\n'.join(watch.table(ship, tmux))
    for text in (table, seat_view):
        refresh_lines = [line for line in text.splitlines() if '120000-refresh-1' in line]
        assert refresh_lines and not any('cancel' in line for line in refresh_lines)
    import json
    assert 'qd restart' not in json.dumps(rows, default=str)



def test_no_command_cancels_a_refresh_request_and_its_use_is_unchanged(ship):
    """qd cancel R and qd restart SEAT --cancel R both refuse a refresh request before any change: the request stays
    as it was, with no answer, and the refresh's own use record is unchanged."""
    from quarterdeck import handoff_refresh, request_queue, ship_locks
    from quarterdeck.ship import ShipError
    lock = ship_locks.path(ship.runtime, 'request.lock')  # as a running ship has it
    ship_locks.prepare(lock)
    lock.touch(mode=0o600)
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-x',
                                             handoff='ord-y', phase='starting', at=post.now().isoformat(), launch=None))
    path = request_queue.enqueue(ship.runtime, 'refresh', {'seat': 'worker-1', 'order': 'ord-x'}, name='120000-refresh-1')
    request, use = path.read_bytes(), handoff_refresh.records(ship.runtime)
    words = 'Request 120000-refresh-1 is of a kind that cannot be cancelled; nothing was cancelled.'
    with pytest.raises(ShipError) as by_id:  # qd cancel R
        request_queue.cancel(ship.runtime, identifier='120000-refresh-1', seat_allowed=lambda name: name in ship.seats)
    with pytest.raises(ShipError) as by_restart:  # qd restart SEAT --cancel R
        request_queue.cancel(ship.runtime, 'worker-1', '120000-refresh-1')
    assert str(by_id.value) == words and str(by_restart.value) == words
    assert path.read_bytes() == request and request_queue.claimed(path) is False
    assert not list((ship.runtime / 'requests').glob('*.done')), 'no answer: it was not settled'
    assert handoff_refresh.records(ship.runtime) == use

def waits_a_moment(ship, name, *, holding=0.4):
    """Take the seat's post admission as an ordinary caller while another holder keeps it for ``holding`` seconds;
    the seconds it waited, or the Busy it met."""
    from quarterdeck import ship_locks
    ship_locks.prepare(admission_lock(ship, name))
    descriptor = hold(ship, name)
    threading.Timer(holding, os.close, (descriptor,)).start()
    started = time.monotonic()
    try:
        with post.admission(ship.runtime, name):
            return time.monotonic() - started
    except ship_locks.Busy as error:
        return error


def test_the_limit_is_lifted_for_the_rest_of_the_act_once_its_post_was_owned(ship):
    with post.ordinary_waits(), post.shared_limit(0.05):
        with post.own_admission(ship.runtime, 'worker-1'):
            time.sleep(0.1)  # the stop and the start spend the whole limit
        waited = waits_a_moment(ship, 'worker-1')  # after the early release, inside the same act
    assert isinstance(waited, float) and waited >= 0.3, waited


def test_a_limit_never_owned_stays_and_refuses(ship):
    from quarterdeck import ship_locks
    with post.shared_limit(0.05):
        time.sleep(0.1)
        assert isinstance(waits_a_moment(ship, 'worker-1'), ship_locks.Busy)
        assert isinstance(waits_a_moment(ship, 'desk'), ship_locks.Busy), 'every seat shares it'


def test_the_lift_ends_with_its_act_even_on_an_error_and_never_reaches_another(ship):
    from quarterdeck import ship_locks
    with pytest.raises(RuntimeError):
        with post.shared_limit(0.05):
            with post.own_admission(ship.runtime, 'worker-1'):
                raise RuntimeError('synthetic')
    with post.shared_limit(0.05):  # a second act in a row starts afresh, its own limit in force
        time.sleep(0.1)
        assert isinstance(waits_a_moment(ship, 'worker-1'), ship_locks.Busy)
    assert isinstance(waits_a_moment(ship, 'worker-1'), float), 'no act: the ordinary wait'


def test_a_nested_act_lifts_only_itself(ship):
    from quarterdeck import ship_locks
    with post.shared_limit(0.05):
        with post.shared_limit(0.05):
            with post.own_admission(ship.runtime, 'worker-1'):
                pass
            time.sleep(0.1)
            assert isinstance(waits_a_moment(ship, 'worker-1'), float), 'the inner act owned its post'
        assert isinstance(waits_a_moment(ship, 'worker-1'), ship_locks.Busy), 'the outer act never did'


def test_another_thread_keeps_its_own_waits(ship):
    from quarterdeck import ship_locks
    seen = []
    with post.shared_limit(0.05):
        time.sleep(0.1)
        worker = threading.Thread(target=lambda: seen.append(waits_a_moment(ship, 'worker-1')))
        worker.start()
        worker.join()
        assert isinstance(waits_a_moment(ship, 'desk'), ship_locks.Busy)
    assert isinstance(seen[0], float)


@pytest.mark.parametrize('start', ['started', 'failed'])
def test_through_the_act_a_wait_after_the_early_release_gets_its_normal_wait(ship, tmux, monkeypatch, start):
    from quarterdeck.ship import ShipError
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(handoff_refresh, 'POST_LIMIT', 0.01)  # spent long before the launch is recorded
    real, seen = seatmod.Seat._launch_recorded, []

    def then_a_wait(self):
        real(self)
        seen.append(waits_a_moment(ship, 'worker-1'))
        if start == 'failed':
            raise ShipError('synthetic')
    monkeypatch.setattr(seatmod.Seat, '_launch_recorded', then_a_wait)
    said = case.act()
    assert isinstance(seen[0], float) and seen[0] >= 0.3, seen
    if start == 'started':
        assert said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)
    else:
        assert said.startswith('failed: '), said


def test_the_notices_after_the_act_get_their_own_fresh_limit(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    real, seen = handoff_refresh._tell, []

    def timed(store, desk, text):
        seen.append(post._LIMIT.get())
        return real(store, desk, text)
    monkeypatch.setattr(handoff_refresh, '_tell', timed)
    case.act()
    assert seen and seen[-1] is not None and seen[-1]['lifted'] is False
    assert seen[-1]['deadline'] - time.monotonic() > handoff_refresh.POST_LIMIT - 5, 'a fresh 30 s, not what was left'
