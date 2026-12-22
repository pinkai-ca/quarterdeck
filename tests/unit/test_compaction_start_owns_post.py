"""Compaction's automatic fresh start owns its seat's post from before the gate until the new launch is recorded.

Design A (docs/design/compaction-fresh.md): the post is taken, as its owner, before the gate and the claim, with the
service pass's short wait; a busy post there ends and claims nothing. The start is bound to its reserved handoff, which
must be open, unchanged and the newest open order to itself as the last check before the claim. A refresh request for
the seat, filed, claimed, unreadable or not proved over, goes first. Stand-ins only: the record, the screen, the stop and
the start are the protocol tests' own (tests/unit/test_compaction_protocol.py); no real seat, program or service.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import fcntl
import hashlib
import json
import os
import threading

import pytest

from quarterdeck import compaction, handoff_refresh, post, ship_locks
from quarterdeck.seat import BUSY_HELD
from quarterdeck.ship import SeatSpec, ShipError

from .test_compaction_protocol import handoff, ready, threshold, world  # noqa: F401  (the fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

BOUND = 60  # seconds for an awaited event to happen at all; never a measure of speed
HELD = 'fresh start held: ' + BUSY_HELD.format(due='fresh start')


def due(w):
    """Readiness armed and the attested turn finished: the next tick starts the seat fresh."""
    request, hand, _ = ready(w)
    w.source[0].result()
    w.source[0].finish()
    return request, hand


def kept(w):
    """What a refusal leaves as it was: the old program's launch, the readiness, the messages, the stop and start."""
    data = compaction.load(w.svc.runtime, w.seat.name)
    return dict(launch=(w.seat.trusted/'launch.json').read_bytes(), calls=list(w.calls),
                messages=sorted((m.id, m.to_json()) for m in w.svc.store.all()),
                readiness={key: data.get(key) for key in ('ready', 'attestation', 'reserved', 'handoff_digest',
                                                          'transition', 'request', 'generation', 'used')})


def journal(w):
    return compaction.path(w.svc.runtime, w.seat.name).read_bytes()


def admission_lock(w):
    return ship_locks.path(w.svc.runtime, 'admission', hashlib.sha256(w.seat.name.encode()).hexdigest() + '.lock')


class Holder:
    """The seat's post held from another open file description, as another process holds it."""

    def __init__(self, w):
        self.descriptor = os.open(admission_lock(w), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.descriptor, fcntl.LOCK_EX)

    def release(self):
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None


def can_take(w) -> bool:
    """From another thread, without waiting: is the seat's post free to anyone but its owner?"""
    found = []

    def take():
        try:
            with post.admission(w.svc.runtime, w.seat.name, wait=0):
                found.append(True)
        except ship_locks.Busy:
            found.append(False)
    thread = threading.Thread(target=take)
    thread.start()
    thread.join(BOUND)
    assert not thread.is_alive()
    return found[0]


def passes(w, monkeypatch, count):
    monkeypatch.setattr(w.svc, 'resolved_seats', lambda: [w.seat])
    for _ in range(count):
        with post.service_pass():
            w.svc.compactions()
    return w.svc.__dict__.get('seat_holds', {}).get((w.seat.name, 'compactions'))


# -- the post is the start's own from before the gate to the new launch ---------------------------------------------

STEPS = ('gate', 'handoff check', 'after the claim', 'stop', 'start')
# Every step as the start reaches it: the gate's checks run once before the desk notice and once again after it.
REACHED = ('gate', 'handoff check', 'gate', 'handoff check', 'after the claim', 'stop', 'start')


def at_steps(w, monkeypatch, act):
    """Call ``act(step)`` at each step of the start, in its own order, then go on with the step."""
    from quarterdeck import compaction as module
    obstruction, carried = module.obstruction, module.carried_handoff
    accept, down, up = w.seat._accept_pool, w.seat._down, w.seat._up

    def step(name, call):
        def wrapped(*args, **kwargs):
            act(name)
            return call(*args, **kwargs)
        return wrapped
    monkeypatch.setattr(module, 'obstruction', step('gate', obstruction))
    monkeypatch.setattr(module, 'carried_handoff', step('handoff check', carried))
    monkeypatch.setattr(w.seat, '_accept_pool', step('after the claim', accept))
    monkeypatch.setattr(w.seat, '_down', step('stop', down))
    monkeypatch.setattr(w.seat, '_up', step('start', up))


def test_nothing_takes_the_post_between_the_gate_and_the_new_launch(world, monkeypatch):
    """Before design A the gate and claim released the post, and a writer could take it before the stop; now no one
    but the start itself can take it from before the gate until the new launch is recorded."""
    w = world
    _, hand = due(w)
    free = {}
    at_steps(w, monkeypatch, lambda step: free.setdefault(step, can_take(w)))
    compaction.tick(w.seat)
    assert free == {step: False for step in STEPS}
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    assert can_take(w), 'the post is free once the start has ended'


def test_a_busy_post_holds_three_passes_then_checks_everything_again_and_starts_once(world, monkeypatch):
    w = world
    _, hand = due(w)
    before, bytes_before = kept(w), journal(w)
    holder = Holder(w)
    try:
        for _ in range(3):
            assert passes(w, monkeypatch, 1) == HELD
            assert kept(w) == before and journal(w) == bytes_before, 'nothing ended, claimed or set aside'
        # The post frees, but something new holds the start: the next pass weighs it all again from the start.
        folder = w.svc.runtime/'requests'
        folder.mkdir()
        relaunch = folder/'synthetic-relaunch.json'
        relaunch.write_text(json.dumps(dict(kind='relaunch', seat=w.seat.name, resume=True)))
    finally:
        holder.release()
    assert passes(w, monkeypatch, 1) is None, 'the hold is cleared once the post is free'
    assert w.calls == [] and 'lifecycle request' in compaction.status(w.seat)
    relaunch.unlink()
    passes(w, monkeypatch, 3)
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]


def test_a_busy_post_at_the_take_itself_holds_and_saves_nothing(world, monkeypatch):
    """The post free while the journal is read, then taken by another just before the start's own take."""
    w = world
    _, hand = due(w)
    holders = []
    original = w.seat._lifecycle

    from contextlib import contextmanager

    @contextmanager
    def then_busy(**kwargs):
        with original(**kwargs):
            holders.append(Holder(w))
            yield
    monkeypatch.setattr(w.seat, '_lifecycle', then_busy)
    before = kept(w)
    try:
        assert passes(w, monkeypatch, 1) == HELD
    finally:
        for holder in holders:
            holder.release()
    assert kept(w) == before, 'its observation may save its reading; readiness, launch and messages are as they were'
    assert handoff_refresh.records(w.svc.runtime) == [], 'nothing noticed: no use, no desk line'
    monkeypatch.setattr(w.seat, '_lifecycle', original)
    assert passes(w, monkeypatch, 1) is None
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]


def test_a_busy_lock_inside_the_first_checks_keeps_its_own_path(world, monkeypatch):
    """Only the take of the post itself is the busy hold: a lock found busy once the post is held, inside the checks,
    is not the post's and keeps the path it had (the journal's reason, its reading unknown), with nothing started."""
    w = world
    due(w)
    obstruction = compaction.obstruction

    def inside(*args, **kwargs):
        raise ship_locks.Busy('synthetic: a lock inside the checks')
    monkeypatch.setattr(compaction, 'obstruction', inside)
    assert passes(w, monkeypatch, 1) is None, 'not the busy post: no hold in its words'
    monkeypatch.setattr(compaction, 'obstruction', obstruction)
    data = compaction.load(w.svc.runtime, w.seat.name)
    assert data['reading_unknown'] is True and 'synthetic: a lock inside the checks' in data['reason']
    assert not w.calls and data['transition'] is None and handoff_refresh.records(w.svc.runtime) == []


def test_a_drop_and_a_direct_write_at_each_step_reach_the_successor_once_in_order(world, monkeypatch):
    """The named test's new meaning (it was: a direct write during the down enters at once and is carried). A drop
    (qd post) is saved at once at every step; a direct write waits for the post and is saved once the start has ended,
    after its opening was built: never typed to the old conversation, never in the opening, then withheld until the
    successor is adopted and deliverable to it once. Each sender's messages keep their order."""
    import itertools
    import queue
    w = world
    _, hand = due(w)
    # From here every reading a moment later, as a real clock: the stand-in's own clock follows its record, which
    # the stand-in start replaces, and would go back.
    base, ticks = post.now(), itertools.count(1)
    monkeypatch.setattr(post, 'now', lambda: base + timedelta(microseconds=next(ticks)))
    drops, written, bodies = [], [], queue.Queue()

    def direct():  # one sender: each write returns before the next begins
        while (body := bodies.get()) is not None:
            written.append(w.svc.store.new('order', 'issuer', w.seat.name, body).id)
    writer = threading.Thread(target=direct)
    writer.start()

    def arrive(step):
        message = w.svc.store.prepare('order', 'operator', w.seat.name, f'Synthetic drop at the {step}')
        saved = []
        thread = threading.Thread(target=lambda: saved.append(post.write_drop(w.svc.runtime, message)))
        thread.start()
        thread.join(BOUND)
        assert saved and saved[0].exists(), f'a drop at the {step} is saved at once'
        drops.append(message.id)
        bodies.put(f'Synthetic direct write at the {step}')
        assert not can_take(w) and not written, 'the direct write waits'
    at_steps(w, monkeypatch, arrive)
    try:
        compaction.tick(w.seat)
    finally:
        bodies.put(None)
        writer.join(BOUND)
    assert not writer.is_alive()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    opening = {message.id for message in w.carried[-1]}
    assert not opening & {*drops, *written}, 'nothing that waited is in the opening'
    assert not any(attempt.message in {*drops, *written} for attempt in w.svc.attempts.all()), 'nor typed anywhere'
    assert len(written) == len(REACHED) and [w.svc.store.get(i).body for i in written] == [
        f'Synthetic direct write at the {step}' for step in REACHED]
    w.svc.drop_filer = post.FilingSlice(operations=1)
    for _ in range(2):  # a second complete scan saves nothing again
        for _ in range(1000):
            w.svc.file_drops()
            if w.svc.drop_filer.steps is None:
                break
        else:
            pytest.fail('filing scan did not finish')
    compaction.tick(w.seat)  # adopts the successor
    assert compaction.load(w.svc.runtime, w.seat.name)['transition'] is None
    unread = [m.id for m in w.svc.attempts.undelivered(w.svc.store, w.seat.name) if m.sender in ('operator', 'issuer')]
    assert sorted(unread) == sorted({*drops, *written}) and len(unread) == 2 * len(REACHED), 'each once'
    assert [i for i in unread if i in drops] == drops and [i for i in unread if i in written] == written
    assert w.calls == ['down', 'fresh']


# -- the handoff the start carries, both ways --------------------------------------------------------------------------

def refresh_spec(w, monkeypatch):
    monkeypatch.setattr(w.seat, 'spec', replace(w.seat.spec, refresh=True))


def delivered(w, message):
    attempt = w.svc.attempts.open(message, w.seat.name, '%1', 123, post.now().isoformat())
    w.svc.attempts.close(attempt, 'delivered', 'synthetic delivery')


@pytest.mark.parametrize('kind', ['ordinary', 'refresh'])
@pytest.mark.parametrize('route', ['before readiness', 'after readiness', 'old copy'])
def test_a_newer_self_order_holds_the_start_and_nothing_is_ended(world, monkeypatch, kind, route):
    """A newer open order to itself is never carried by this start, and nothing is ended or claimed. Posted before
    readiness, it is in the attested turn and only the bound check holds it; posted after, its own rule releases the
    readiness; saved by an older copy that skips the protocol, the readiness is stale by its binding."""
    w = world
    store = w.svc.store
    re = None
    if kind == 'refresh':
        refresh_spec(w, monkeypatch)

    def newer():
        nonlocal re
        write = store._write if route == 'old copy' else store.write  # an older copy: no admission, no protocol
        if kind == 'refresh':
            order = store.prepare('order', 'issuer', w.seat.name, 'Synthetic request', subject=handoff_refresh.SUBJECT)
            write(order)
            delivered(w, order)
            re = order.id
        message = store.prepare('order', w.seat.name, w.seat.name, f'Synthetic newer {kind} self-order', re=re)
        write(message)
        delivered(w, message)
        if kind == 'refresh':  # its report closes the request: the handoff is then what a carriage would choose
            write(store.prepare('report', w.seat.name, post.SHIP,
                                f'Handoff: {message.id}\nProtected work: none open\nHanded on: none', re=re))
        return message
    if route == 'before readiness':
        request = threshold(w)
        hand = handoff(w, request)
        clock = post.now  # the newer one a second later: never a tie the carriage breaks by id
        monkeypatch.setattr(post, 'now', lambda: clock() + timedelta(seconds=1))
        later = newer()
        w.source[0].call()
        compaction.arm(w.seat, **compaction.prepare_ready(w.seat, request.id, hand.id))
        w.source[0].result()
        w.source[0].finish()
    else:
        _, hand = due(w)
        later = newer()
    before = kept(w)
    compaction.tick(w.seat)
    after = kept(w)
    assert w.calls == [] and after['launch'] == before['launch'] and after['readiness']['transition'] is None
    assert store.is_open(hand) and store.is_open(later)
    reason = compaction.load(w.svc.runtime, w.seat.name)['reason']
    if route == 'before readiness':
        assert after['readiness'] == before['readiness']
        assert reason == 'its reserved handoff is not its newest open order to itself; automatic fresh held'
    else:
        assert after['readiness']['ready'] is None, reason


def test_a_reserved_handoff_closed_by_an_older_copy_holds_and_nothing_is_ended(world):
    w = world
    _, hand = due(w)
    w.svc.store._write(w.svc.store.prepare('report', w.seat.name, 'operator', 'Synthetic close', re=hand.id))
    before = kept(w)
    compaction.tick(w.seat)
    assert w.calls == [] and kept(w)['readiness'] == before['readiness'] and kept(w)['launch'] == before['launch']
    assert compaction.load(w.svc.runtime, w.seat.name)['reason'] == 'handoff not open; automatic fresh held'


def test_the_refresh_rule_never_takes_the_compaction_handoff(world, monkeypatch):
    """The other way: a refresh request whose report names the compaction handoff is refused by its own check."""
    w = world
    request, hand = due(w)
    refresh_spec(w, monkeypatch)
    store = w.svc.store
    order = store.new('order', 'issuer', w.seat.name, 'Synthetic request', subject=handoff_refresh.SUBJECT)
    store.new('report', w.seat.name, post.SHIP, f'Handoff: {hand.id}\nProtected work: none open\nHanded on: none',
              re=order.id)
    _, why = handoff_refresh.check(w.svc, w.seat, order.id, store)
    assert why == f'{hand.id} is not its open handoff posted in answer to {order.id}'


# -- a refresh request goes first ------------------------------------------------------------------------------------

def use(w, phase, *, launch='current', why='compactions'):
    key = compaction.key_for(w.seat.launched()) if launch == 'current' else dict(synthetic='an earlier launch')
    data = dict(version=1, seat=w.seat.name, order='ord-synthetic-request', handoff='ord-synthetic-handoff',
                phase=phase, at=post.now().isoformat(), launch=key, why=why)
    handoff_refresh._save(w.svc.runtime, data)
    assert handoff_refresh.records(w.svc.runtime)[0]['phase'] == (phase if why is not None else 'unknown')


def request(w, suffix, raw=None):
    folder = w.svc.runtime/'requests'
    folder.mkdir(exist_ok=True)
    (folder/f'synthetic-refresh.{suffix}').write_text(
        raw if raw is not None else json.dumps(dict(kind='refresh', seat=w.seat.name, order='ord-x', why='compactions')))


STATES = {
    'request filed': (lambda w: request(w, 'json'), True),
    'request claimed': (lambda w: request(w, 'claimed'), True),
    'request unreadable': (lambda w: request(w, 'json', '{broken'), True),
    'request for another seat': (lambda w: request(w, 'json', json.dumps(dict(kind='refresh', seat='other'))), False),
    'use starting': (lambda w: use(w, 'starting'), True),
    'use failed': (lambda w: use(w, 'failed'), True),
    'use without its reason': (lambda w: use(w, 'done', why=None), True),
    'use unreadable': (lambda w: (handoff_refresh.folder(w.svc.runtime).mkdir(parents=True),
                                  (handoff_refresh.folder(w.svc.runtime)/'ord-x.json').write_text('{broken')), True),
    'use failed, a later launch up': (lambda w: use(w, 'failed', launch='earlier'), False),
    'use done': (lambda w: use(w, 'done'), False),
    'use refused': (lambda w: use(w, 'refused'), False),
}


@pytest.mark.parametrize('state', STATES)
def test_a_refresh_request_or_use_not_proved_over_holds_the_start(world, state):
    """An unreadable request is held by the lifecycle check before it (its words); the rest by the refresh check."""
    w = world
    _, hand = due(w)
    make, holds = STATES[state]
    make(w)
    before = kept(w)
    compaction.tick(w.seat)
    if holds:
        assert w.calls == [] and kept(w)['readiness'] == before['readiness'] and kept(w)['launch'] == before['launch']
        assert compaction.load(w.svc.runtime, w.seat.name)['reason'] == WORDS[state]
    else:
        assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]


PENDING = 'a refresh of it is pending or unsettled; automatic fresh held'
UNREADABLE = 'a refresh record cannot be read; automatic fresh held'
WORDS = {'request filed': PENDING, 'request claimed': PENDING, 'use starting': PENDING, 'use failed': PENDING,
         'use without its reason': UNREADABLE, 'use unreadable': UNREADABLE,
         'request unreadable': 'explicit lifecycle request pending or uncertain; automatic fresh held'}


@pytest.mark.parametrize('raw', ['{broken', json.dumps(dict(seat='SEAT'))])
def test_a_request_unreadable_when_the_refresh_check_reads_it_holds_in_the_lifecycle_checks_words(world, raw):
    """Unreadable, or of no known kind for this seat, between the lifecycle check and the refresh check: which
    request it is, is not known, so the refresh check holds in the lifecycle check's own words, never in a
    refresh's."""
    w = world
    request(w, 'json', raw.replace('SEAT', w.seat.name))
    assert compaction.refresh_hold(w.seat) == compaction.LIFECYCLE_UNCERTAIN
    assert compaction.refresh_hold(w.seat) == 'explicit lifecycle request pending or uncertain; automatic fresh held'


def test_the_two_refresh_lines_are_the_desks_words():
    assert compaction.REFRESH_PENDING == PENDING and compaction.REFRESH_UNREADABLE == UNREADABLE


@pytest.mark.parametrize('settled', [False, True])
def test_a_refresh_cut_short_by_a_service_death_holds_until_proved_settled(world, monkeypatch, settled):
    """The service died inside a refresh's start: its use stays 'starting' and its relaunch intent stays on file. Both
    hold the compaction start; once the intent is gone and the old launch is proved still running past the refresh's
    settling time, the use is over by the records and the compaction start goes, once."""
    from quarterdeck import relaunch_intent, seat as seatmod
    w = world
    _, hand = due(w)
    use(w, 'starting')
    intent = relaunch_intent.path(w.svc.runtime, w.seat.name)
    intent.parent.mkdir(parents=True, exist_ok=True)
    intent.write_text(json.dumps(dict(version=1, seat=w.seat.name, kind='refresh', resume=False, phase='relaunching')))
    before = kept(w)
    compaction.tick(w.seat)
    assert w.calls == [] and kept(w)['readiness'] == before['readiness'] and kept(w)['launch'] == before['launch']
    assert 'pending or unsettled' in compaction.load(w.svc.runtime, w.seat.name)['reason']
    intent.unlink()  # its own finish found the old launch up and cleared it
    later = post.now() + handoff_refresh.UNSETTLED_AFTER + timedelta(seconds=1)
    monkeypatch.setattr(post, 'now', lambda: later)
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: settled)
    compaction.tick(w.seat)
    if settled:
        assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    else:  # the old program not proved running: the use is still not over
        assert w.calls == [] and 'pending or unsettled' in compaction.load(w.svc.runtime, w.seat.name)['reason']


def test_an_earlier_start_left_unfinished_holds_the_start(world):
    from quarterdeck import relaunch_intent
    w = world
    _, hand = due(w)
    intent = relaunch_intent.path(w.svc.runtime, w.seat.name)
    intent.parent.mkdir(parents=True, exist_ok=True)
    intent.write_text('{broken')
    compaction.tick(w.seat)
    assert w.calls == [] and compaction.load(w.svc.runtime, w.seat.name)['reason'] == (
        'an earlier start of it is not finished; automatic fresh held')


def test_a_start_the_gate_still_holds_holds_the_start_and_is_never_a_failed_pass(world, monkeypatch):
    """An earlier start the gate holds (its launch refused: its record unreadable, or a 'go' that does not match):
    the same hold, its own words, nothing claimed or ended, and no reading marked unknown; once it is settled, one
    start follows."""
    from quarterdeck.seat import LaunchUnreadable
    w = world
    due(w)
    real = type(w.seat).launched

    def held(seat):
        raise LaunchUnreadable(f'{seat.name} held: an earlier start of it was given its go, but its launch record '
                               'does not match; a program of it may be running; nothing more is started')
    monkeypatch.setattr(type(w.seat), 'launched', held)
    compaction.tick(w.seat)
    data = compaction.load(w.svc.runtime, w.seat.name)
    assert w.calls == [] and data['reason'] == 'an earlier start of it is not finished; automatic fresh held'
    assert not data.get('reading_unknown') and not data.get('transition'), 'a hold, not a failed pass or a claim'
    monkeypatch.setattr(type(w.seat), 'launched', real)
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh'], 'settled: one start follows'



def test_a_busy_post_while_saving_that_hold_ends_the_pass_quietly_and_the_next_saves_it(world, monkeypatch):
    """The gate holds an earlier start, and the seat's post is busy just when that hold would be saved: the pass ends
    with nothing saved and nothing raised, and the next pass saves the hold."""
    from contextlib import contextmanager
    from quarterdeck import ship_locks
    from quarterdeck.seat import LaunchUnreadable
    w = world
    due(w)
    seen = []

    def held(seat):
        seen.append(seat.name)
        raise LaunchUnreadable(f'{seat.name} held: the record of an earlier start of it cannot be read; nothing '
                               'more is started')
    real_admission = compaction.post.admission

    @contextmanager
    def busy_after_the_reading(runtime, name, *args, **kwargs):
        if seen:  # only once the held launch was read: the point where the hold would be saved
            raise ship_locks.Busy('synthetic: the post is busy')
        with real_admission(runtime, name, *args, **kwargs) as held_admission:
            yield held_admission
    before = compaction.load(w.svc.runtime, w.seat.name)
    monkeypatch.setattr(type(w.seat), 'launched', held)
    monkeypatch.setattr(compaction.post, 'admission', busy_after_the_reading)
    compaction.tick(w.seat)  # raises nothing: the service logs no error for the pass
    assert seen and w.calls == [] and compaction.load(w.svc.runtime, w.seat.name) == before, 'nothing saved'
    monkeypatch.setattr(compaction.post, 'admission', real_admission)
    compaction.tick(w.seat)
    assert compaction.load(w.svc.runtime, w.seat.name)['reason'] == compaction.UNFINISHED and w.calls == []

def with_desk(w, monkeypatch):
    monkeypatch.setitem(w.svc.ship.seats, 'desk', SeatSpec('desk', 'crew', 'desk', w.program, ('synthetic',)))
    monkeypatch.setattr(w.svc, 'seat', lambda name: w.seat)
    w.svc.request_metadata = dict(created_at=post.now().isoformat())


@pytest.mark.parametrize('refusal', ['not declared', 'no report'])
def test_a_refused_refresh_request_leaves_the_compaction_readiness_and_one_start_follows(world, monkeypatch, refusal):
    w = world
    store = w.svc.store
    order = None
    if refusal == 'no report':
        refresh_spec(w, monkeypatch)
        order = store.new('order', 'issuer', w.seat.name, 'Synthetic request', subject=handoff_refresh.SUBJECT)
        delivered(w, order)
    _, hand = due(w)  # the request came before the compaction readiness, so no rule of its own released it
    with_desk(w, monkeypatch)
    before = kept(w)
    said = handoff_refresh.act(w.svc, dict(seat=w.seat.name, order=order.id if order else 'ord-none', why='compactions'))
    assert said.startswith('refused: ') and 'nothing was ended' in said
    assert kept(w)['readiness'] == before['readiness'] and w.calls == []
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]


def test_after_a_compaction_start_the_refresh_request_is_refused_so_at_most_one_start(world, monkeypatch):
    """Both could act: the request filed after the gate. The compaction start goes, and the request, made to the old
    launch, is refused by its own check; the other order (refresh first, then compaction) is held by the filed
    request and by the refresh act's own disarm before its stop."""
    w = world
    refresh_spec(w, monkeypatch)
    store = w.svc.store
    order = store.new('order', 'issuer', w.seat.name, 'Synthetic request', subject=handoff_refresh.SUBJECT)
    delivered(w, order)
    own = store.new('order', w.seat.name, w.seat.name, 'Synthetic refresh handoff', re=order.id)
    store.new('report', w.seat.name, post.SHIP, f'Handoff: {own.id}\nProtected work: none open\nHanded on: none',
              re=order.id)
    _, hand = due(w)
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh']
    launched = w.seat.launched()
    replace(launched, at=post.now().isoformat()).write(w.seat.trusted/'launch.json')  # the stand-in's launch, timed now
    _, why = handoff_refresh.check(w.svc, w.seat, order.id, store)
    assert why in (f'{own.id} is not its newest open order to itself, so a recovery would carry another',
                   'the request is not addressed to the launch that runs now'), why
    assert w.calls == ['down', 'fresh'] and store.is_open(own)


# -- deaths and a start that fails after the stop ---------------------------------------------------------------------

class Death(BaseException):
    """The service process dying here: no handler of the start runs; the kernel frees its locks."""


@pytest.mark.parametrize('point', STEPS)
def test_a_death_at_each_step_leaves_one_start_at_most_and_every_message(world, monkeypatch, point):
    w = world
    _, hand = due(w)
    before = kept(w)
    died = []

    def die(step):
        if step == point and not died:  # once: the next service runs the same code
            died.append(step)
            raise Death(step)
    at_steps(w, monkeypatch, die)
    with pytest.raises(Death):
        compaction.tick(w.seat)
    assert can_take(w), 'the post is free'
    data = compaction.load(w.svc.runtime, w.seat.name)
    claimed = point not in ('gate', 'handoff check')
    assert bool(data['transition']) is claimed
    assert {m.id for m in w.svc.store.all()} == {i for i, _ in before['messages']} and w.svc.store.is_open(hand)
    for _ in range(3):
        compaction.tick(w.seat)
    if claimed:
        # Today's rule: a claimed transition is never replayed; the seat waits for a person, nothing is started twice
        # and no start resumes the old conversation.
        assert w.calls == {'after the claim': [], 'stop': [], 'start': ['down']}[point]
        assert compaction.load(w.svc.runtime, w.seat.name)['transition'] and w.svc.store.is_open(hand)
    else:
        assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    assert 'resume' not in w.calls


def test_a_start_that_fails_after_the_stop_leaves_the_claim_and_every_message(world, monkeypatch):
    w = world
    _, hand = due(w)
    down = w.seat._down
    monkeypatch.setattr(w.seat, '_up', lambda *a, **k: (_ for _ in ()).throw(ShipError('synthetic start failure')))
    monkeypatch.setattr(w.seat, '_down', down)
    compaction.tick(w.seat)
    data = compaction.load(w.svc.runtime, w.seat.name)
    assert w.calls == ['down'] and data['transition'] and data['reason'] == 'synthetic start failure'
    assert can_take(w) and w.svc.store.is_open(hand)
    for _ in range(3):
        compaction.tick(w.seat)
    assert w.calls == ['down'] and compaction.status(w.seat, alerts_only=True).startswith('fresh transition claimed')


# -- after the take: no step waits for another post ----------------------------------------------------------------

def test_after_the_take_the_real_stop_and_start_take_no_other_post(world, monkeypatch, tmp_path):
    """The measured case, unchanged, run inside a service pass (the pass's short wait): while the start owns the seat's
    post, through the real stop, retirement, carriage and window, no post admission is taken at all, the seat's own
    included (its own nested acts are admitted by the owner). So no step after the take needs main's long wait."""
    from contextlib import contextmanager
    from . import test_compaction_protocol as protocol
    taken, owned = [], []
    real_held, real_owner = post._held, post.admission_owner

    @contextmanager
    def held(runtime, seat, wait):
        if any(owner.active for owner in post._ADMISSION_OWNERS.get()):
            taken.append((seat, wait))
        with real_held(runtime, seat, wait) as descriptor:
            yield descriptor

    def owner(runtime, seat):
        found = real_owner(runtime, seat)
        if found is not None:
            owned.append(seat)
        return found
    monkeypatch.setattr(post, '_held', held)
    monkeypatch.setattr(post, 'admission_owner', owner)
    with post.service_pass():
        protocol.test_measured_fake_program_uses_real_lifecycle_and_carries_open_handoff(
            world, monkeypatch, tmp_path, False, 0)
    assert owned, 'the start owned the post and its nested acts were admitted by it'
    assert taken == [], taken
