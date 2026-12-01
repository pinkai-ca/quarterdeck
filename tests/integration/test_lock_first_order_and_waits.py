"""Lock first, the fourth step: a busy post keeps a sender's drops in order, and the steps that must not skip keep
main's full wait.

A real process holds one seat's post admission. Stand-ins only: no real seat, queue, post, key or provider; every
tmux server is the test's own.
"""

from __future__ import annotations

from types import SimpleNamespace
import time

import pytest

from quarterdeck import alarms, lifecycle, pending, post, quota, request_queue, ship_locks
from quarterdeck import post_retirement as retirement
from quarterdeck.seat import SelectionError, TransitionBusy
from quarterdeck.service import Service
from .test_lock_first_admission import Holder, fresh, ship_for, start_with_open_work
from .test_lock_first_busy_waits import _cli, _pass, _qd, _service, _stored
from tests.unit.test_fleet_post import pair  # noqa: F401  (two ships of one fleet, a fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def _two_drops(ship, monkeypatch, capsys):
    """worker-1 is given an order by captain; then worker-1 posts an order to captain and its closing report (whose
    parties are captain and worker-1). The walk meets the order first: ``ord-`` names sort before ``rep-``."""
    order = post.Store(ship.runtime).new('order', 'captain', 'worker-1', 'Made-up order to close')
    _qd(capsys, 'post', 'order', '--from', 'worker-1', '--to', 'captain', 'Made-up first: an order to captain')
    _qd(capsys, 'post', 'report', '--from', 'worker-1', '--re', order.id, 'Made-up second: the closing report')
    return order


def _filing_log(monkeypatch, on_busy=None):
    filed, real = [], post.Store.publish_text

    def publish_text(self, message, text):
        try:
            path = real(self, message, text)
        except ship_locks.Busy:
            if on_busy is not None:
                on_busy()
            raise
        filed.append(message.body.strip())
        return path
    monkeypatch.setattr(post.Store, 'publish_text', publish_text)
    return filed


FIRST, SECOND = 'Made-up first: an order to captain', 'Made-up second: the closing report'


def test_a_post_freed_between_two_drops_in_one_walk_files_neither_out_of_order(drydock, tmux, monkeypatch, capsys):
    ship = ship_for(drydock, 'crew')
    _cli(monkeypatch, ship, tmux)
    svc = _service(ship, tmux, monkeypatch)
    try:
        holder = Holder(ship.runtime, 'captain')
        filed = _filing_log(monkeypatch, on_busy=holder.release)  # freed right after the first drop met it
        order = _two_drops(ship, monkeypatch, capsys)
        _pass(svc, lambda: post._file_drops(svc.store, ship))  # one whole walk
        assert filed == [], 'the second, though its post is free now, waits behind the first'
        _pass(svc, lambda: post._file_drops(svc.store, ship))  # the next walk tries them in order
        _pass(svc, lambda: post._file_drops(svc.store, ship))
        assert filed == [FIRST, SECOND]
        assert [len(_stored(ship, body)) for body in (FIRST, SECOND)] == [1, 1]
        assert not post.Store(ship.runtime).is_open(order)
    finally:
        svc.ledger.close()


def test_a_walk_carried_across_passes_keeps_the_order_after_the_post_frees(drydock, tmux, monkeypatch, capsys):
    ship = ship_for(drydock, 'crew')
    _cli(monkeypatch, ship, tmux)
    svc = _service(ship, tmux, monkeypatch)
    try:
        holder = Holder(ship.runtime, 'captain')
        met = []
        filed = _filing_log(monkeypatch, on_busy=lambda: met.append(1))
        _two_drops(ship, monkeypatch, capsys)
        filer = post.FilingSlice(seconds=0.0)  # one operation a slice: the walk spans slices and passes
        with post.service_pass():
            for _ in range(100):
                filer.advance(svc.store, ship)
                if met:
                    break  # the slice ends just after the first drop met the busy post
        assert met and filer.steps is not None, 'the walk is paused mid-folder'
        holder.release()  # freed between two slices of one walk; each later pass gives its share afresh
        for _ in range(200):
            with post.service_pass():
                filer.advance(svc.store, ship)
            if len(filed) == 2:
                break
        assert filed == [FIRST, SECOND], filed
        assert [len(_stored(ship, body)) for body in (FIRST, SECOND)] == [1, 1]
    finally:
        svc.ledger.close()


def test_drops_that_share_no_party_are_still_filed(drydock, tmux, monkeypatch, capsys):
    ship = ship_for(drydock, 'crew')
    _cli(monkeypatch, ship, tmux)
    svc = _service(ship, tmux, monkeypatch)
    try:
        holder = Holder(ship.runtime, 'captain')
        try:
            filed = _filing_log(monkeypatch)
            _qd(capsys, 'post', 'order', '--from', 'worker-1', '--to', 'captain', 'Made-up order to the held seat')
            _qd(capsys, 'post', 'order', '--from', 'worker-1', '--to', 'desk', 'Made-up order to a free seat')
            _pass(svc, lambda: post._file_drops(svc.store, ship))
            assert filed == ['Made-up order to a free seat']
        finally:
            holder.release()
    finally:
        svc.ledger.close()


def test_server_recovery_and_resend_take_mains_full_wait(drydock, tmux, monkeypatch):
    from quarterdeck import server_recovery
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)
    start_with_open_work(seat)
    svc = _service(ship, tmux, monkeypatch)
    seen = []
    monkeypatch.setattr(server_recovery, 'pass_once', lambda service: seen.append(post._PASS.get()) or None)
    monkeypatch.setattr(Service, 'deliver', lambda self, seat, messages, **kw: seen.append(post._PASS.get()) or 'x')
    message = post.Store(ship.runtime).new('order', 'captain', 'worker-1', 'Made-up order to resend')
    try:
        with post.service_pass():
            assert post._PASS.get() is not None  # the pass's share is in force here
            svc.server_recovery()
            svc.answer(dict(kind='resend', message=message.id))
        assert seen == [None, None], 'both run under the ordinary wait, as on main'
    finally:
        svc.ledger.close()
        fresh(ship, 'worker-1', tmux).down()


def _busy_alarm(*args, **kwargs):
    raise ship_locks.Busy('synthetic: post admission: lock synthetic.lock still held after 1s; skipped, tried again '
                          'later')


def test_a_request_whose_selection_alarm_meets_a_busy_post_is_held_not_archived(drydock, tmux, monkeypatch):
    ship = ship_for(drydock, 'crew')
    svc = _service(ship, tmux, monkeypatch)
    monkeypatch.setattr(alarms, 'notify', _busy_alarm)

    def answer(data):
        raise SelectionError('worker-1', 'worker-1: selection unknown: made-up')
    monkeypatch.setattr(svc, 'answer', answer)
    path = request_queue.enqueue(ship.runtime, 'relaunch', dict(seat='worker-1', resume=True), name='request-sel-0-zz')
    try:
        _pass(svc, svc.requests)
        assert path.exists() and not path.with_suffix('.done').exists(), 'not archived'
        [row] = request_queue.pending(ship.runtime, 'worker-1')
        assert row['dimension'] == 'selection', row
    finally:
        svc.ledger.close()


def test_reconcile_goes_on_past_a_selection_alarm_and_a_held_seat(drydock, tmux, monkeypatch):
    ship = ship_for(drydock, 'crew')
    svc = _service(ship, tmux, monkeypatch)
    claimed, real_seat = [], svc.seat
    monkeypatch.setattr(alarms, 'notify', _busy_alarm)

    def seat(name):
        if name == 'desk':
            raise SelectionError('desk', 'desk: selection unknown: made-up')
        return real_seat(name)
    monkeypatch.setattr(svc, 'seat', seat)

    def reconcile_claimed(service, subject, known, *, latest):
        with post.admission(service.runtime, subject.name):  # as the real one does, at an operation's start
            claimed.append(subject.name)
        return set()
    monkeypatch.setattr(pending, '_reconcile_claimed', reconcile_claimed)
    holder = Holder(ship.runtime, 'worker-1')
    try:
        _pass(svc, lambda: pending.reconcile(svc))
    finally:
        holder.release()
        svc.ledger.close()
    assert 'captain' in claimed and 'worker-1' not in claimed and 'desk' not in claimed, claimed


def test_a_busy_hold_on_a_seat_already_down_is_not_kept_as_down(drydock, tmux, monkeypatch):
    ship = ship_for(drydock, 'crew')
    seat = fresh(ship, 'worker-1', tmux)  # never started: down before anything
    svc = _service(ship, tmux, monkeypatch)

    def busy():
        raise TransitionBusy('made-up busy')

    def failed():
        from quarterdeck.ship import ShipError
        raise ShipError('made-up failure')
    try:
        Service._automatic_transition(svc, seat, 'pool move', busy, target='fake')
        assert svc.relaunch_retries[('worker-1', 'pool move')].down is False
        Service._clear_relaunch_retry(svc, seat, 'pool move', keep_down=True)  # the move no longer due
        assert ('worker-1', 'pool move') not in svc.relaunch_retries and 'worker-1/pool move' not in {
            f'{k[0]}/{k[1]}' for k in svc.__dict__.get('seat_holds', {})}
        Service._automatic_transition(svc, seat, 'after-order fresh start', failed)  # other failures: today's rule
        assert svc.relaunch_retries[('worker-1', 'after-order fresh start')].down is True
        Service._clear_relaunch_retry(svc, seat, 'after-order fresh start', keep_down=True)
        assert ('worker-1', 'after-order fresh start') in svc.relaunch_retries
    finally:
        svc.ledger.close()


def test_post_retirement_leaves_a_held_seats_records_and_retires_them_once_free(tmp_path, retirement_clock):
    from tests.unit.test_post_retirement import delivery, service
    s = service(tmp_path)
    _, attempt, journal = delivery(s)
    originals = {p: p.read_bytes() for p in (attempt.path, journal)}
    holder = Holder(tmp_path, 'builder')
    try:
        with post.service_pass():
            first = retirement.run(s)
    finally:
        holder.release()
    assert all(p.exists() and p.read_bytes() == raw for p, raw in originals.items()), 'unchanged while held'
    assert not (first or {}).get('attempts') and not (first or {}).get('journals'), first
    with post.service_pass():
        assert retirement.run(s) == dict(attempts=1, journals=1)
    assert not attempt.path.exists() and not journal.exists()


def test_fleet_post_out_and_in_wait_for_a_busy_post_and_certify_nothing(pair):
    from quarterdeck import fleet_post as fleet
    from tests.unit.test_fleet_post import offer_path, wire
    from tests.unit.test_post_forwarding import forward
    left, right, source, destination = pair
    # Out: an order to captain, who now forwards to writer@beta; the offer pins captain's post on alpha.
    original = source.new('order', 'writer', 'captain', 'Made-up order to a forwarded seat')
    left = forward(left)
    duty = SimpleNamespace(ship=left, store=source, runtime=left.runtime, fleet_exports=fleet.ExportWorklist())
    holder = Holder(left.runtime, 'captain')
    try:
        with post.service_pass():
            errors = fleet.export(left, source, worklist=duty.fleet_exports)
        assert errors == [] and duty.fleet_exports.certificate is None, (errors, duty.fleet_exports.certificate)
        assert not offer_path(left, 'beta', original).exists()
    finally:
        holder.release()
    with post.service_pass():
        assert fleet.export(left, source, worklist=duty.fleet_exports) == []
    assert offer_path(left, 'beta', original).exists()
    # In: beta's import is busy; the offer stays as it is and nothing is held or received.
    offered = offer_path(left, 'beta', original).read_bytes()
    holder = Holder(right.runtime, '@fleet-import')
    try:
        with post.service_pass():
            assert fleet.run(right, destination) == []
        assert destination.all() == [] and offer_path(left, 'beta', original).read_bytes() == offered
    finally:
        holder.release()
    with post.service_pass():
        assert fleet.run(right, destination) == []
    [received] = destination.all()
    assert received.id == original.id and wire(right, received) == wire(left, original)


def test_a_busy_group_root_holds_back_the_senders_later_drop_to_a_member(drydock, tmux, monkeypatch, capsys):
    from quarterdeck import ship as shipmod
    file = drydock / 'ship.toml'
    file.write_text(file.read_text() + '\n[groups.reviewers]\nlead = "captain"\nmembers = ["worker-1"]\n')
    ship = shipmod.load(drydock)
    _cli(monkeypatch, ship, tmux)
    svc = _service(ship, tmux, monkeypatch)
    try:
        holder = Holder(ship.runtime, 'captain')
        _filing_log(monkeypatch, on_busy=holder.release)  # the lead's post frees right after the root met it
        _qd(capsys, 'post', 'order', '--from', 'desk', '--to', 'reviewers', 'Made-up group order')
        _qd(capsys, 'post', 'order', '--from', 'desk', '--to', 'worker-1', 'Made-up later order to a member')
        _pass(svc, lambda: post._file_drops(svc.store, ship))
        assert not _stored(ship, 'Made-up group order'), 'the root met the busy post'
        assert not _stored(ship, 'Made-up later order to a member'), 'the later drop to a member waits behind it'
        for _ in range(2):
            _pass(svc, lambda: post._file_drops(svc.store, ship))
        assert sorted(m.to for m in _stored(ship, 'Made-up group order')) == ['captain', 'worker-1']
        assert len(_stored(ship, 'Made-up later order to a member')) == 1
    finally:
        svc.ledger.close()
