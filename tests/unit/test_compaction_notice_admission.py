"""A direct publication cannot slip between the automatic start's checks, even while the desk is notified."""

from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import itertools
import os
import threading
import time

import pytest

from quarterdeck import compaction, delivery_hold, handoff_refresh, post, program_rollout, ship_locks, watch
from quarterdeck.seat import BusyHeld, DeskBusy
from quarterdeck.ship import SeatSpec

from .test_compaction_protocol import ready, world  # noqa: F401
from .test_compaction_start_owns_post import BOUND, can_take, due, kept
from .test_crew_ready_at_break import clearance, crew, desk_lines, threshold  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture(params=['desk', 'zdesk'])  # either side of worker in admission order
def desk(world, request, monkeypatch):
    name = request.param
    monkeypatch.setitem(world.seat.ship.seats, name, SeatSpec(name, 'crew', 'desk', world.program, ('synthetic',)))
    return name


def released(w, desk, prior):
    assert post._ADMISSION_OWNERS.get() == prior
    assert can_take(w)
    with post.admission(w.svc.runtime, desk, wait=0):
        pass


@pytest.mark.parametrize('point', ['first gate', 'after notice', 'second gate'])
def test_writer_waits_on_the_same_owner_until_launch(world, desk, point, monkeypatch):
    """Wait for the writer's real failed flock, never for an interval in which it might have tried."""
    w = world
    _, hand = due(w)
    # The replacement record starts its own clock. Keep the post clock increasing across that boundary.
    base, ticks = post.now(), itertools.count(1)
    monkeypatch.setattr(post, 'now', lambda: base + timedelta(microseconds=next(ticks)))
    seat, runtime = w.seat, w.svc.runtime
    prior = post._ADMISSION_OWNERS.get()
    owners, published, steps = [], [], []
    blocked, saved = threading.Event(), threading.Event()
    flock = fcntl.flock

    def observe(fd, flags):
        try:
            return flock(fd, flags)
        except BlockingIOError:
            if (threading.current_thread() is writer and not blocked.is_set()
                    and os.path.sameopenfile(fd, owners[0].descriptor)):
                blocked.set()
            raise

    def direct():
        published.append(w.svc.store.new('order', 'issuer', seat.name, 'Direct work'))
        saved.set()

    writer = threading.Thread(target=direct)
    monkeypatch.setattr(fcntl, 'flock', observe)

    def step(name):
        steps.append(name)
        owner = post.admission_owner(runtime, seat.name)
        assert owner is not None
        owners.append(owner)
        assert owner is owners[0] and post._ADMISSION_OWNERS.get() == prior + (owner,)
        if name == point:
            writer.start()
            assert blocked.wait(BOUND)
        assert not published

    gate, admit, down, up = compaction.obstruction, seat._admit_transition, seat._down, seat._up

    def check(*args, **kwargs):
        step('second gate' if kwargs.get('own') else 'first gate')
        return gate(*args, **kwargs)

    def after_notice():
        if 'after notice' not in steps:  # _relaunch_down checks again
            step('after notice')
            with post.admission(runtime, desk, wait=0):
                pass
        return admit()

    def stop():
        step('stop')
        return down()

    def start(*args, **kwargs):
        result = up(*args, **kwargs)
        step('recorded')
        seat._launch_recorded()  # the stand-in has now written its launch, just as the real start has
        assert saved.wait(BOUND), 'publication need not wait for the transition to return'
        return result

    monkeypatch.setattr(compaction, 'obstruction', check)
    monkeypatch.setattr(seat, '_admit_transition', after_notice)
    monkeypatch.setattr(seat, '_down', stop)
    monkeypatch.setattr(seat, '_up', start)
    try:
        compaction.tick(seat)
    finally:
        if writer.ident is not None:
            writer.join(BOUND)
    assert steps == ['first gate', 'after notice', 'second gate', 'stop', 'recorded']
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    assert not writer.is_alive() and not owners[0].active
    released(w, desk, prior)
    [message] = published
    assert message not in w.carried[-1]
    compaction.tick(seat)
    unread = w.svc.attempts.undelivered(w.svc.store, seat.name)
    assert [m for m in unread if m.sender == 'issuer'] == [message]
    assert w.calls == ['down', 'fresh']


def test_publication_winning_before_ownership_still_disarms(world, desk, monkeypatch):
    w = world
    due(w)
    original = compaction._automatic_claim
    saved, published = [], threading.Event()

    def direct():
        saved.append(w.svc.store.new('order', 'issuer', w.seat.name, 'Work already admitted'))
        published.set()

    def after_publication(seat):
        writer = threading.Thread(target=direct)
        writer.start()
        writer.join(BOUND)
        assert not writer.is_alive() and published.is_set()
        return original(seat)

    monkeypatch.setattr(compaction, '_automatic_claim', after_publication)
    compaction.tick(w.seat)
    data = compaction.load(w.svc.runtime, w.seat.name)
    assert saved and data['ready'] is data['reserved'] is data['transition'] is None
    assert not w.calls and not handoff_refresh.records(w.svc.runtime)
    assert not w.svc.store.for_seat(desk)
    assert saved[0] in w.svc.attempts.undelivered(w.svc.store, w.seat.name)


@pytest.mark.parametrize('fault, expected', [
    ('busy', None), ('both busy', None), ('gate', 'first refused'), ('use', compaction.USED),
    ('desk busy', None), ('reserve', compaction.NOTICE_FAILED), ('publish', compaction.NOTICE_FAILED),
    ('launch', 'launch held'), ('rollout', 'rollout held'),
    ('later turn', 'readiness stale; prepare a new handoff and renew readiness'),
    ('changed', compaction.RECORD_CHANGED), ('recheck', 'second refused'), ('none', None),
])
def test_sorted_acquisition_and_refusal_order(world, desk, fault, expected, monkeypatch):
    """An earlier lock failure cannot decide a later check out of turn. Inspect the real admission stack
    even on the paths whose exceptions are caught by the notice and the tick. The seat's own post comes first
    with its ordinary wait, whichever side of the desk its name sorts; the desk's is only tried, without waiting,
    once the first gate has decided, and is never held while a gate runs."""
    w = world
    seat, runtime = w.seat, w.svc.runtime
    due(w)
    prior = post._ADMISSION_OWNERS.get()
    events, locks, notices, restored, desk_held = [], [], [], [], []
    busy = fault in ('busy', 'both busy')
    scope, held = program_rollout.launch_scope, post._held
    gate, begin, write = compaction.obstruction, compaction.begin_use, post.Store._write

    @contextmanager
    def rollout(target):
        events.append('rollout')
        post._PASS.get()[seat.name] = post.PASS_WAIT / 4  # an earlier service step spent part of this seat's wait
        if fault in ('rollout', 'launch', 'publish', 'gate', 'both busy'):
            raise program_rollout.Held('rollout held')
        with scope(target):
            yield

    @contextmanager
    def take(path, name, wait):
        observing = bool(events) and 'use' not in events and name in (seat.name, desk)
        if observing:
            locks.append((name, post._bounded(name, wait)[0]))
            if ((name == seat.name and busy)
                    or (name == desk and fault in ('desk busy', 'both busy', 'gate'))):
                raise ship_locks.Busy('held')
            if name == desk and fault in ('reserve', 'use'):
                raise OSError('could not open desk admission')
        with held(path, name, wait) as descriptor:
            if name == desk:
                desk_held.append(True)
            try:
                yield descriptor
            finally:
                if name == desk:
                    desk_held.pop()
                if observing and name == desk and notices:
                    restored.append(post._ADMISSION_OWNERS.get())

    def check(*args, **kwargs):
        second = kwargs.get('own') is not None
        events.append('second' if second else 'first')
        assert not desk_held, "a gate runs with the desk's post held"
        if fault == 'gate':
            return 'first refused'
        if second and fault == 'recheck':
            return 'second refused'
        return gate(*args, **kwargs)

    def use(*args):
        events.append('use')
        if fault == 'use':
            return None, compaction.USED
        return begin(*args)

    def publish(store, message):
        if message.to == desk and 'starts fresh now' in message.body:
            events.append('notice')
            notices.append(post._ADMISSION_OWNERS.get())
            if fault == 'publish':
                raise OSError('notice failed')
            if fault == 'changed':
                data = compaction.load(runtime, seat.name)
                data['ready'] = None
                compaction.save(runtime, seat.name, data)
            if fault == 'later turn':
                w.source[0].begin('Synthetic later work')
                w.source[0].finish()
        return write(store, message)

    def require(target, **kwargs):
        events.append('launch')
        if fault in ('launch', 'publish'):
            raise program_rollout.Held('launch held')

    monkeypatch.setattr(program_rollout, 'launch_scope', rollout)
    monkeypatch.setattr(post, '_held', take)
    monkeypatch.setattr(compaction, 'obstruction', check)
    monkeypatch.setattr(compaction, 'begin_use', use)
    monkeypatch.setattr(post.Store, '_write', publish)
    monkeypatch.setattr(program_rollout, 'require_launch', require)
    with post.service_pass():
        if busy or fault == 'desk busy':
            with pytest.raises(BusyHeld) as caught:
                compaction.tick(seat)
            assert isinstance(caught.value, DeskBusy) == (fault == 'desk busy')
        else:
            compaction.tick(seat)

    monkeypatch.setattr(post, '_held', held)  # probe the real locks after the injected contention
    data = compaction.load(runtime, seat.name)
    if fault == 'none':
        assert events[:6] == ['rollout', 'first', 'use', 'notice', 'launch', 'second']
        assert w.calls == ['down', 'fresh']
    else:
        assert not w.calls and data['transition'] is None
        if busy:
            assert events == ['rollout'] and data['ready'] and not w.svc.store.for_seat(desk)
            assert [name for name, _ in locks] == [seat.name]  # nothing of the desk is tried before its own post
        elif fault == 'desk busy':
            assert events == ['rollout', 'first'] and data['ready'] and not w.svc.store.for_seat(desk)
        else:
            assert data['reason'] == expected
        assert not handoff_refresh.records(runtime)
    if fault in ('gate', 'use', 'desk busy', 'reserve', 'publish'):
        assert 'launch' not in events
    if fault in ('changed', 'launch', 'rollout'):
        assert 'launch' in events and 'second' not in events
    if fault in ('later turn', 'recheck'):
        assert 'second' in events
    if fault in ('publish', 'launch', 'rollout', 'changed', 'later turn', 'recheck', 'none'):
        [active] = notices
        assert [o.seat for o in active] == [seat.name, desk]
        assert not any(o.active for o in active)
        assert [name for name, _ in locks] == [seat.name, desk]  # own first, the desk after the first gate
        assert restored == [prior + (active[0],)]
    if fault in ('gate', 'both busy', 'busy'):
        assert desk not in dict(locks)  # a refused first gate or a busy own post never touches the desk
    assert dict(locks)[seat.name] == 3 * post.PASS_WAIT / 4  # its ordinary wait: no other post is held
    if desk in dict(locks):
        assert dict(locks)[desk] == 0
    released(w, desk, prior)


def rendered(w):
    with post.service_pass():
        w.svc.compactions()
    holds = watch.service_holds(w.svc.runtime)
    return watch.Facts(service='ok', waiting=0, oldest=None, blind=0, seat_holds=holds).line()


def desk_errors(w, monkeypatch):
    errors = []

    def record(event, **data):
        if event == 'error' and data.get('step') == 'compactions':
            errors.append(data['error'])

    monkeypatch.setattr(w.svc, 'log', record)
    return errors


def test_held_desk_retries_without_a_use_or_a_deadline_and_counts_each_arm(world, desk, monkeypatch):
    w = world
    request, first = due(w)
    runtime, seat = w.svc.runtime, w.seat
    monkeypatch.setattr(w.svc, 'resolved_seats', lambda: [seat])
    errors = desk_errors(w, monkeypatch)
    prior = post._ADMISSION_OWNERS.get()
    assert delivery_hold.load(runtime, seat.name) is None
    with post.admission(runtime, desk, wait=0):
        before = kept(w)
        assert "desk's post is busy (1 pass)" in rendered(w)
        line = rendered(w)
        assert "desk's post is busy (2 passes)" in line and 'expired' not in line
        assert len(errors) == 1
        assert kept(w) == before and not handoff_refresh.records(runtime) and can_take(w)
        w.source[0].begin('A different handoff')
        _, second, _ = ready(w, request=request)
        w.source[0].result()
        w.source[0].finish()
        assert first.id != second.id
        # A window for the same request but a different handoff cannot supply this start's deadline.
        with post.admission(runtime, seat.name, wait=0):
            old = delivery_hold.arm(runtime, w.svc.store, first, request, owner='compaction',
                                    operator='operator', now=post.now() - delivery_hold.HOLD)
        assert old is not None
        line = rendered(w)
        assert "desk's post is busy (1 pass)" in line and 'expired' not in line
        assert len(errors) == 2  # a different arm
        assert not handoff_refresh.records(runtime) and not w.svc.store.for_seat(desk)
    released(w, desk, prior)
    base, ticks = post.now(), itertools.count(1)
    monkeypatch.setattr(post, 'now', lambda: base + timedelta(microseconds=next(ticks)))
    assert 'fresh start held' not in rendered(w)
    assert not w.svc._desk_deferrals
    assert w.calls == ['down', 'fresh'] and second in w.carried[-1]
    [use] = handoff_refresh.records(runtime)
    before, after = [m.body for m in post.Store(runtime).for_seat(desk)]
    assert use['notices'] == [before, after] and second.id in before and 'started fresh' in after
    released(w, desk, prior)


@pytest.mark.parametrize('expiry', ['at deadline', 'already settled', 'first pass late'])
def test_desk_deferral_shows_the_original_delivery_expiry_even_after_settlement(crew, expiry, monkeypatch):
    w = crew
    monkeypatch.setattr(delivery_hold, 'boot', lambda: 'synthetic-boot')
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    hold = delivery_hold.load(w.runtime, w.seat.name)
    assert hold['handoff'] == hand.id
    until = datetime.fromisoformat(hold['until'])
    errors = desk_errors(w, monkeypatch)
    with post.admission(w.runtime, 'desk', wait=0):
        if expiry != 'first pass late':
            line = rendered(w)
            assert "desk's post is busy" in line and 'expired' not in line
            written = w.svc.seat_holds_written
            assert rendered(w) == line and w.svc.seat_holds_written is written
            assert len(errors) == 1
        with monkeypatch.context() as clock:
            clock.setattr(post, 'now', lambda: until)
            if expiry != 'at deadline':
                delivery_hold.settle_expiry(w.svc, w.seat.name)
                assert delivery_hold.load(w.runtime, w.seat.name)['state'] == 'expired'
            line = rendered(w)
            passes = '1 pass' if expiry == 'first pass late' else '3 passes'
            assert f"desk's post is busy ({passes}), delivery hold expired at {hold['until']}" in line
            assert ('2 passes' if expiry == 'first pass late' else '4 passes') in rendered(w)
            assert len(errors) == (1 if expiry == 'first pass late' else 2)
        assert delivery_hold.load(w.runtime, w.seat.name)['until'] == hold['until']
        assert not w.calls and not desk_lines(w) and not handoff_refresh.records(w.runtime)
        data = compaction.load(w.runtime, w.seat.name)
        assert data['ready'] and data['reserved'] == hand.id and data['transition'] is None
    w.clock.pin(until + timedelta(seconds=1))
    assert 'fresh start held' not in rendered(w)
    assert not w.svc._desk_deferrals and w.calls == ['down', 'fresh']
    before, after = desk_lines(w)
    assert hand.id in before and 'started fresh' in after


def test_a_failed_notice_is_terminal_for_clearance_and_releases_both_posts(crew, monkeypatch):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    prior = post._ADMISSION_OWNERS.get()
    write = post.Store._write

    def reject(store, message):
        if message.to == 'desk' and 'starts fresh now' in message.body:
            raise OSError('cannot publish')
        return write(store, message)

    monkeypatch.setattr(post.Store, '_write', reject)
    compaction.tick(w.seat)
    data = compaction.load(w.runtime, w.seat.name)
    assert data['reason'] == compaction.NOTICE_FAILED and data['ready'] is data['transition'] is None
    assert data['reserved'] == hand.id and not w.calls
    [use] = handoff_refresh.records(w.runtime)
    assert use['phase'] == 'refused' and use['unspent']
    assert len(desk_lines(w)) == 1 and 'starts fresh now' not in desk_lines(w)[0]
    released(w, 'desk', prior)


def test_a_seat_either_side_of_the_desk_holds_its_post_only_around_the_notice(world, desk, monkeypatch):
    """The desk's post is taken after the first gate, around the use and the before notice alone, and released before
    the launch check, the second gate, the stop and the start; whichever side of the desk the seat's name sorts."""
    w = world
    seat = w.seat
    due(w)
    timeline = []
    held, gate, begin, write, admit = (post._held, compaction.obstruction, compaction.begin_use, post.Store._write,
                                       seat._admit_transition)

    @contextmanager
    def take(path, name, wait):
        with held(path, name, wait) as descriptor:
            if name == desk:
                timeline.append(('take', wait))
            try:
                yield descriptor
            finally:
                if name == desk:
                    timeline.append('free')

    def check(*args, **kwargs):
        timeline.append('second gate' if kwargs.get('own') else 'first gate')
        return gate(*args, **kwargs)

    def use(*args):
        timeline.append('use')
        return begin(*args)

    def publish(store, message):
        if message.to == desk and 'starts fresh now' in message.body:
            timeline.append('notice')
        return write(store, message)

    def launch_check():
        timeline.append('launch check')
        return admit()

    monkeypatch.setattr(post, '_held', take)
    monkeypatch.setattr(compaction, 'obstruction', check)
    monkeypatch.setattr(compaction, 'begin_use', use)
    monkeypatch.setattr(post.Store, '_write', publish)
    monkeypatch.setattr(seat, '_admit_transition', launch_check)
    compaction.tick(seat)
    assert w.calls == ['down', 'fresh']
    start = timeline.index(('take', 0))  # tried without waiting
    end = timeline.index('free', start)
    assert timeline[start + 1:end] == ['use', 'notice']
    assert timeline.index('first gate') < start and end < timeline.index('launch check')
    assert timeline.index('launch check') < timeline.index('second gate')


def test_a_slow_first_gate_keeps_the_desk_post_free_for_its_messages(world, desk, monkeypatch):
    """The afternoon's shape, scaled: a first gate that reads the seat's record for ten times a post's whole wait.
    A message for the desk sent during it is admitted within that wait, whichever side of the desk the seat sorts:
    the desk's post is not held across the gate."""
    w = world
    seat = w.seat
    due(w)
    monkeypatch.setattr(ship_locks, 'WAIT', 0.05)  # a post's whole wait, as 30 s is to a 40 s gate
    gate, delivered, failed = compaction.obstruction, [], []

    def slow(*args, **kwargs):
        if not kwargs.get('own') and not delivered and not failed:
            def direct():
                try:
                    delivered.append(w.svc.store.new('order', 'issuer', desk, 'Synthetic note for the desk'))
                except ship_locks.Busy as error:
                    failed.append(error)

            writer = threading.Thread(target=direct)
            writer.start()
            time.sleep(10 * ship_locks.WAIT)  # the gate still reading
            writer.join(BOUND)
            assert not writer.is_alive()
        return gate(*args, **kwargs)

    monkeypatch.setattr(compaction, 'obstruction', slow)
    compaction.tick(seat)
    assert not failed, "the desk's post was held across the first gate"
    assert delivered and delivered[0] in w.svc.store.for_seat(desk)
    assert w.calls == ['down', 'fresh']
