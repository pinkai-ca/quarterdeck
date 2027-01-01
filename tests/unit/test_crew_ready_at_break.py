"""A crew seat that reports ready at a break is started at that break, through gates that already exist.

A threshold clearance arms the same gate as fresh-ready, at the exact end of its posting turn. A clean answer to a
systems seat's request is started by the ship itself through the existing counted act, with the service as the actor
and Systems as the issuer. Whatever is unproved or refused wakes the requester once and stops. Everything runs
through the real service pass and compaction tick, on synthetic records (tests.compaction_shapes), and every name
here is synthetic.
"""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import (alarms, break_alert, compaction, delivery_hold, handoff_refresh, post, provenance,
                         record_owner, relaunch_intent, request_queue, requested_start)
from quarterdeck.harness.base import Join, Screen
from quarterdeck.seat import Launched
from quarterdeck.service import Service
from quarterdeck.ship import Pool, SeatSpec, Session, Ship, ShipError
from tests.compaction_shapes import AT, Native

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


class Successor(Native):
    """A fresh start's record: Native's own rows, its times continuing after its predecessor's (from AFTER seconds past
    AT), so neither its rows nor a later post go back in time across the start."""

    def __init__(self, path, program, conversation, after):
        self.base = after
        super().__init__(path, program, conversation)

    def add(self, kind, **values):
        row = super().add(kind, **values)
        row['timestamp'] = (AT + timedelta(seconds=self.base + self.serial)).isoformat()
        self.flush()
        return row


def seconds(native):
    """The record's newest row, in seconds past AT."""
    return getattr(native, 'base', 0) + native.serial


class Clock:
    """post.now for these cases: half a second after the record's newest row, so a post falls inside the turn that row
    belongs to, and strictly later by a microsecond at every reading, so no two postings share a time and none goes
    back, across a fresh start too. pin() holds it at another moment for a case that needs one; release() returns it
    to the record, never earlier than it has already read."""

    def __init__(self, source):
        self.source, self.pinned, self.offset, self.last = source, None, timedelta(0), None

    def __call__(self):
        base = (self.pinned if self.pinned is not None
                else AT + timedelta(seconds=seconds(self.source[0]) + 0.5) + self.offset)
        moment = base if self.last is None or base > self.last else self.last + timedelta(microseconds=1)
        self.last = moment
        return moment

    def pin(self, moment):
        self.pinned, self.last = moment, None  # before anything else is posted: the case's own earlier time

    def release(self):
        self.pinned = None


@pytest.fixture(params=['claude', 'codex'])
def crew(tmp_path, monkeypatch, request):
    """One crew seat set for refresh with a compaction mark, a systems seat and a desk, on a synthetic record; its
    stop and start are stood in, as tests/unit/test_compaction_protocol.py does."""
    program = request.param
    spec = SeatSpec('worker', 'crew', 'engineering', program, ('synthetic',), fresh_after_compactions=2, refresh=True)
    seats = {'worker': spec, 'systems': SeatSpec('systems', 'crew', 'systems', program, ('synthetic',)),
             'desk': SeatSpec('desk', 'office', 'desk', program, ('synthetic',))}
    ship = Ship(tmp_path/'ship', 'synthetic', 'operator', tmp_path, {'synthetic': Pool('synthetic', program)},
                {'crew': Session('crew', 'Synthetic'), 'office': Session('office', 'Office', human=True)}, seats)
    pane = SimpleNamespace(id='%1', pid=123, dead=False)
    tmux = SimpleNamespace(pane=lambda _: pane, capture=lambda *a, **k: 'synthetic screen')
    svc = Service(ship, tmux)
    seat = svc.seat('worker')
    seat.folder.mkdir(parents=True)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    source = [Native(seat.home/'synthetic-record', program)]
    clock = Clock(source)
    monkeypatch.setattr(post, 'now', clock)
    route = provenance.provider_route(seat.pool)
    Launched('%1', 123, AT.isoformat(), 'synthetic', None, [program], 'synthetic', harness=program,
             start='1', provider_route=route).write(seat.trusted/'launch.json')

    def pin():
        (seat.trusted/'record').write_text(str(source[0].path))
        record_owner.register(seat.trusted, source[0].path, program)
        provenance.remember_launch(seat.trusted, source[0].path, seat.launched())
    pin()
    monkeypatch.setattr(seat, 'record', lambda: source[0].path)
    monkeypatch.setattr(seat, 'join', lambda: Join(source[0].path))
    monkeypatch.setattr(seat.harness, 'screen',
                        lambda _: Screen('synthetic', '', working=seat.harness.state(source[0].path).turn_open))
    calls, carried = [], []

    def down():
        calls.append('down')
        return 'synthetic down'

    def up(resume=True, *, observation=None, target=None):
        first, messages = seat.first_message(resume_id=source[0].conversation if resume else None)
        carried.append(messages)
        calls.append('resume' if resume else 'fresh')
        # The new launch after everything posted so far, and before the successor's first row.
        started = seconds(source[0])
        if not resume:
            source[0] = Successor(seat.home/f'synthetic-record-{len(calls)}', program,
                                  f'synthetic-successor-{len(calls)}', started)
        Launched('%1', 123, (AT + timedelta(seconds=started + 0.75, microseconds=len(calls))).isoformat(), 'synthetic',
                 source[0].conversation if resume else None, [program], 'synthetic', harness=program, start='1',
                 provider_route=route).write(seat.trusted/'launch.json')
        pin()
        return 'synthetic launch'
    monkeypatch.setattr(seat, '_down', down)
    monkeypatch.setattr(seat, '_up', up)
    monkeypatch.setattr(svc, 'resolved_seats', lambda: [seat])
    monkeypatch.setattr(svc, 'seat', lambda _name: seat)
    monkeypatch.setattr(svc, 'systems_recipients', lambda _seat: ['systems'])
    # The pane-ancestry proof of a post is stood in, as tests/unit/test_delivery_hold.py does.
    monkeypatch.setattr(delivery_hold, '_seat', lambda ship, name: seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda runtime, name: seat)
    monkeypatch.setattr(request_queue, 'own_proof', lambda seat_name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='9'))
    # A refresh request carries no metadata, so its asked time is its file's modification time (request_queue.created),
    # which a real service writes on the same clock as post.now. Here post.now is the synthetic clock: each newly filed
    # refresh is dated once, at filing, to that clock's own stamp for it (enqueue's one reading), and never again.
    enqueue = request_queue.enqueue

    def dated(runtime, kind, data, *, name=None):
        path = enqueue(runtime, kind, data, name=name)
        if kind == 'refresh':
            at = clock.last.timestamp()
            os.utime(path, (at, at))
        return path
    monkeypatch.setattr(request_queue, 'enqueue', dated)
    yield SimpleNamespace(svc=svc, seat=seat, source=source, calls=calls, carried=carried, program=program,
                          store=svc.store, runtime=svc.runtime, clock=clock)
    svc.ledger.close()


def posted(w, kind, to, body, *, re):
    """A post as qd post files it from the seat's own open turn: prepared, proved at drop time, then filed."""
    message = w.store.prepare(kind, w.seat.name, to, body, re=re)
    delivery_hold.prove(w.svc.ship, message)
    w.store.write(message)
    return message


def to_ship(w):
    return [m for m in w.store.all() if m.sender == post.SHIP and m.to == 'systems' and m.kind == 'report']


def filed(w):
    return [request_queue.load(path) for path in sorted((w.runtime / 'requests').glob('*.json'))]


# --- A: the threshold clearance -----------------------------------------------------------------------------------

def threshold(w):
    w.source[0].compact()
    compaction.tick(w.seat)
    w.source[0].compact()
    compaction.tick(w.seat)
    return post.Message.from_json(compaction.load(w.runtime, w.seat.name)['request'])


def clearance(w, request, *, protected='none open'):
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    report = posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: {protected}', re=request.id)
    w.source[0].result()
    return hand, report


def test_a_clearance_waits_for_its_turn_then_arms_the_same_gate_and_starts_once(crew):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    compaction.tick(w.seat)
    data = compaction.load(w.runtime, w.seat.name)
    assert data['ready'] is None and data['attestation'] is None and not w.calls, 'an open turn waits'
    w.source[0].finish()
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    for _ in range(3):
        compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh'], 'one start on one handoff'
    assert w.store.is_open(hand)


def test_a_clearance_after_an_explicit_attestation_is_not_a_second_arm(crew):
    w = crew
    request = threshold(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    act = compaction.prepare_ready(w.seat, request.id, hand.id)
    compaction.arm(w.seat, **act)
    revision = compaction.load(w.runtime, w.seat.name)['attestation']['revision']
    posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: none open', re=request.id)
    w.source[0].result()
    w.source[0].finish()
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh']
    data = compaction.load(w.runtime, w.seat.name)
    assert (data.get('attestation') or {}).get('form') != 'clearance' and revision


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_a_clearance_then_an_explicit_arm_in_its_turn_starts_once_through_the_tick_in_order(crew, monkeypatch):
    """The two-line clearance first, then the seat's explicit fresh-ready --at-break in the same turn: the explicit arm
    stands, and at the exact end of that turn the automatic compaction path in tick starts it once. The desk's before
    notice is in the store before the stop begins, nothing says it succeeded until the start has returned, and the one
    outcome follows; later ticks add nothing."""
    w = crew
    request = threshold(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    cleared = posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: none open', re=request.id)
    compaction.tick(w.seat)  # a service pass inside the turn: the clearance waits for the turn's exact end
    data = compaction.load(w.runtime, w.seat.name)
    assert data['ready'] is None and data['attestation'] is None and not w.calls
    act = compaction.prepare_ready(w.seat, request.id, hand.id)  # fresh-ready --at-break
    compaction.arm(w.seat, **act)
    data = compaction.load(w.runtime, w.seat.name)
    assert data['ready'], 'armed in its open turn'
    assert data['attestation'].get('form') != 'clearance', 'the explicit arm stands'
    attested = w.store.get(act['report'])
    assert attested.id != cleared.id and data['attestation']['report'] == attested.to_json()
    assert request.at < hand.at < cleared.at < attested.at, 'request, handoff and both reports at distinct times'
    armed = (data['ready'], data['attestation'])
    compaction.tick(w.seat)  # another service pass inside the same turn: the explicit arm survives it
    data = compaction.load(w.runtime, w.seat.name)
    assert (data['ready'], data['attestation']) == armed and not w.calls and not desk_lines(w)
    w.source[0].result()
    w.source[0].finish()

    events = []

    def persisted(label):
        """What the store and the use records hold on disk at this boundary, read afresh."""
        lines = tuple(m.body for m in post.Store(w.runtime).all() if m.sender == post.SHIP and m.to == 'desk')
        events.append((label, lines, tuple(use['phase'] for use in handoff_refresh.records(w.runtime))))

    real_section, real_down, real_up = relaunch_intent.section, w.seat._relaunch_down, w.seat._up

    def section(service, seat, kind, *, resume, **kwargs):
        events.append(('section', kind, resume))
        persisted('section entered')
        return real_section(service, seat, kind, resume=resume, **kwargs)

    pending = []  # the status line's refresh words at each pending boundary, read as a status collection reads them

    def relaunch_down():
        persisted('stop begins')
        pending.append(('stop begins', handoff_refresh.status(w.svc.ship, lambda _name: w.seat)))
        return real_down()

    def up(resume=True, **kwargs):
        persisted('start begins')
        pending.append(('start begins', handoff_refresh.status(w.svc.ship, lambda _name: w.seat)))
        launched = real_up(resume, **kwargs)
        persisted('start returned')  # the end of the start callback, the successor's launch written
        return launched
    monkeypatch.setattr(relaunch_intent, 'section', section)
    monkeypatch.setattr(w.seat, '_relaunch_down', relaunch_down)
    monkeypatch.setattr(w.seat, '_up', up)

    compaction.tick(w.seat)
    persisted('tick returned')

    before, after = desk_lines(w)
    assert pending == [('stop begins', [before]), ('start begins', [before])], 'pending: the before line, alone'
    starting, done = ('starting',), ('done',)
    assert events == [('section', 'compaction', False),
                      ('section entered', (before,), starting),
                      ('stop begins', (before,), starting),
                      ('start begins', (before,), starting),
                      ('start returned', (before,), starting),
                      ('tick returned', (before, after), done)]
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1], 'one fresh start, carrying its own handoff'
    desk = [m for m in w.store.all() if m.sender == post.SHIP and m.to == 'desk']
    assert [(m.kind, m.to) for m in desk] == [('report', 'desk'), ('report', 'desk')]
    assert before.startswith(f'{w.seat.name} starts fresh now') and hand.id in before and 'may be lost' in before
    assert 'started fresh' in after and request.id in after
    [use] = handoff_refresh.records(w.runtime)
    assert (use['seat'], use['order'], use['handoff'], use['phase'], use['why'], use['route'], use['actor']) == (
        w.seat.name, request.id, hand.id, 'done', 'compactions', 'compaction', post.SHIP)
    assert use['notices'] == [before, after]
    assert handoff_refresh.status(w.svc.ship, lambda _name: w.seat) == [], 'a settled crew start leaves no line'
    assert w.store.is_open(hand)

    for _ in range(3):
        compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh'], 'no second start'
    assert desk_lines(w) == [before, after], 'no second notice'
    assert [u['phase'] for u in handoff_refresh.records(w.runtime)] == ['done']


def gate_passes(monkeypatch):
    """Each pass of the start's gate, as obstruction returned it."""
    real, passes = compaction.obstruction, []

    def recorded(*args, **kwargs):
        found = real(*args, **kwargs)
        passes.append(found)
        return found
    monkeypatch.setattr(compaction, 'obstruction', recorded)
    return passes


def by_role(w, role='systems'):
    return {name for name, spec in w.svc.ship.seats.items() if spec.role == role}


def systems_reports(w):
    """The ship's reports to the seats that hold the systems role in the ship file, whatever their names."""
    systems = by_role(w)
    return [m for m in w.store.all() if m.sender == post.SHIP and m.kind == 'report' and m.to in systems]


def test_a_composer_typed_after_the_counted_turn_is_lifted_and_starts_once(crew, monkeypatch):
    """Both programs. Once its posting turn has ended and is proved, text left in the composer is waiting input of no
    known origin, which the seat's own counted handoff lifts (the orders let such input be lost): the clearance arms,
    the gate passes exactly twice, before and after the desk notice, the start is claimed once, and nobody is woken."""
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    monkeypatch.setattr(w.seat.harness, 'screen', lambda _: Screen('synthetic', 'typed', working=False))
    passes = gate_passes(monkeypatch)
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert passes == [None, None], 'the gate, before the desk notice and again after it'
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    assert data['transition'] is not None and data['attestation']['form'] == 'clearance'
    assert not data.get('break') and not systems_reports(w), 'no wake'
    for _ in range(3):
        w.svc.compactions()
    assert w.calls == ['down', 'fresh'] and len(passes) == 2, 'one claimed start'


def test_a_composer_beside_an_unconfirmed_door_delivery_is_withdrawn_with_one_reasoned_wake(crew, monkeypatch):
    """Both programs. The lift covers waiting input only. Where the ship's own door typed into the seat and its
    delivery is unconfirmed, that hold stands apart from the lift: the clearance is refused at the gate and withdrawn,
    nothing is noticed or started, the reservation stays for the manual route, and Systems is told once with the
    reason."""
    w = crew
    request = threshold(w)
    hand, report = clearance(w, request)
    w.source[0].finish()
    launched = w.seat.launched()
    post.Attempts(w.runtime).open(request, w.seat.name, launched.pane, launched.pid, launched.at)  # never confirmed
    monkeypatch.setattr(w.seat.harness, 'screen', lambda _: Screen('synthetic', 'typed', working=False))
    passes = gate_passes(monkeypatch)
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert passes == ['unconfirmed or queued post receipt; automatic fresh held'], 'refused at the first gate'
    assert not w.calls and data['transition'] is None and data['ready'] is None and data['attestation'] is None
    assert data['reserved'] == hand.id and hand.id not in data['used'], 'the reservation stays for the manual route'
    assert data['break']['outcome'] == 'refused' and data['break']['report'] == report.id
    assert handoff_refresh.records(w.runtime) == [] and not desk_lines(w), 'nothing noticed'
    for _ in range(2):
        w.svc.compactions()
    [told] = systems_reports(w)
    assert data['break']['word'] in told.body and request.id in told.body and hand.id in told.body
    assert not w.calls


def role_ship(w, monkeypatch):
    """Systems by its role under another name, and a seat named 'systems' that does not hold the role; the service
    resolves its systems recipients for real, from the ship file's roles."""
    spec = w.svc.ship.seats['systems']
    w.svc.ship.seats['systems'] = replace(spec, role='engineering')
    w.svc.ship.seats['operations'] = replace(spec, name='operations', role='systems')
    monkeypatch.delattr(w.svc, 'systems_recipients')  # Service.systems_recipients: alarms.systems, by role


@pytest.mark.parametrize('issuer', ['operations', 'systems'], ids=['systems by role', 'named systems without the role'])
def test_the_issuer_is_systems_by_role_not_by_name(crew, monkeypatch, issuer):
    """A request from the seat that holds the systems role is filed and started, its notices naming that seat as the
    issuer and the ship as the actor, to that seat and the desk; one from a seat merely named 'systems' is none."""
    w = crew
    role_ship(w, monkeypatch)
    request = asked(w, sender=issuer)
    hand, report = answered(w, request)
    w.source[0].finish()
    for _ in range(2):
        w.svc.requested_starts()
    if issuer == 'systems':
        assert filed(w) == [] and not w.calls and not systems_reports(w)
        assert not [m for m in w.store.all() if m.sender == post.SHIP and m.to == 'systems']
        return
    assert [(item['order'], item['issuer']) for item in filed(w)] == [(request.id, 'operations')]
    w.svc.requests()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    [use] = [use for use in handoff_refresh.records(w.runtime) if use['order'] == request.id]
    assert (use['phase'], use['why'], use['actor'], use['issuer'], use['report']) == (
        'done', 'requested', post.SHIP, 'operations', report.id)
    for name in ('operations', 'desk'):
        lines = [m.body for m in w.store.all() if m.sender == post.SHIP and m.to == name]
        assert any('starts fresh now' in line and 'operations asked for it' in line for line in lines), name
        assert any('started fresh' in line for line in lines), name
    assert not [m for m in w.store.all() if m.sender == post.SHIP and m.to == 'systems'], 'never the name alone'


def test_a_wake_goes_to_the_systems_role_not_the_name(crew, monkeypatch):
    """The refusal's one wake is addressed by role: to the seat that holds the systems role, never to a seat that is
    only named 'systems'."""
    w = crew
    role_ship(w, monkeypatch)
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    launched = w.seat.launched()
    post.Attempts(w.runtime).open(request, w.seat.name, launched.pane, launched.pid, launched.at)  # never confirmed
    for _ in range(3):
        w.svc.compactions()
    assert not w.calls
    [told] = systems_reports(w)
    assert told.to == 'operations' and request.id in told.body and hand.id in told.body
    assert not [m for m in w.store.all() if m.sender == post.SHIP and m.to == 'systems']


def test_two_clearances_arm_nothing_and_say_so_once(crew):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].call()
    posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: finished', re=request.id)
    w.source[0].result()
    w.source[0].finish()
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['break']['outcome'] == 'duplicate'
    w.svc.compactions()
    assert len(to_ship(w)) == 1


def test_a_later_turn_retires_the_stale_clearance_and_the_ship_asks_for_a_new_handoff(crew):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    w.source[0].begin('Synthetic later work')  # a later turn: its input after the clearance
    w.source[0].finish()
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['request'] is None and hand.id in data['used']
    w.svc.compactions()
    asks = [m for m in w.store.all() if m.sender == post.SHIP and m.to == w.seat.name and m.kind == 'order']
    assert asks[0].id == request.id and len(asks) == 2, 'one new request, once'
    for _ in range(2):
        w.svc.compactions()
    assert len([m for m in w.store.all() if m.sender == post.SHIP and m.to == w.seat.name and m.kind == 'order']) == 2
    assert not to_ship(w), 'a stale clearance is asked anew, not refused'


def desk_lines(w):
    return [m.body for m in w.store.all() if m.sender == post.SHIP and m.to == 'desk']


def test_the_start_tells_the_desk_and_the_status_before_and_after(crew):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    w.svc.compactions()
    assert w.calls == ['down', 'fresh']
    before, after = desk_lines(w)
    assert before.startswith(f'{w.seat.name} starts fresh now') and hand.id in before and 'may be lost' in before
    assert 'started fresh' in after and request.id in after
    [use] = handoff_refresh.records(w.runtime)
    assert (use['order'], use['handoff'], use['phase'], use['why'], use['actor']) == (
        request.id, hand.id, 'done', 'compactions', post.SHIP)
    assert use['notices'] == [before, after]


def test_a_gate_refusal_after_its_turn_is_final_with_one_wake_and_no_manual_fresh_duplicate(crew, monkeypatch):
    w = crew
    request = threshold(w)
    hand, report = clearance(w, request)
    w.source[0].finish()
    gate = compaction.obstruction
    monkeypatch.setattr(compaction, 'obstruction', lambda *a, **k: 'synthetic hold')
    w.svc.compactions()
    monkeypatch.setattr(compaction, 'obstruction', gate)  # the hold clears: nothing starts by itself
    w.clock.offset += timedelta(hours=1)  # past the manual-fresh alert's bound, still moving on
    for _ in range(3):
        w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['attestation'] is None and data['reserved'] == hand.id
    assert data['break']['word'] == compaction.GATE_WORD and compaction.manual_reading(w.seat, data) is None
    [told] = to_ship(w)
    assert compaction.GATE_WORD in told.body and 'synthetic hold' not in told.body, 'fixed words only'
    assert handoff_refresh.records(w.runtime) == [] and not desk_lines(w), 'nothing was spent or announced'


def test_a_refusal_at_the_recheck_after_the_notice_spends_no_manual_option(crew, monkeypatch):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    gate, calls = compaction.obstruction, []

    def second_refuses(*args, **kwargs):
        calls.append(1)
        return gate(*args, **kwargs) if len(calls) == 1 else 'synthetic later hold'
    monkeypatch.setattr(compaction, 'obstruction', second_refuses)
    w.svc.compactions()
    assert not w.calls
    [use] = handoff_refresh.records(w.runtime)
    assert (use['phase'], use['unspent']) == ('refused', True), 'the manual counted start can still use it'
    before, not_started = desk_lines(w)
    assert 'starts fresh now' in before and 'was not used' in not_started
    monkeypatch.setattr(compaction, 'obstruction', gate)
    for _ in range(2):
        w.svc.compactions()
    assert not w.calls and len(to_ship(w)) == 1


def test_readable_protected_work_holds_a_clearance_arm(crew):
    from quarterdeck import write_bound
    w = crew
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()
    bound = write_bound.path(w.runtime, w.seat.name)
    bound.parent.mkdir(parents=True, exist_ok=True)
    bound.write_text('{}')
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['break']['outcome'] == 'refused'
    assert len(to_ship(w)) == 1


def test_an_unreadable_record_after_a_proved_clearance_is_final(crew, monkeypatch):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    current = compaction.current

    def unreadable(seat, **kwargs):
        raise ShipError('synthetic unreadable record')
    monkeypatch.setattr(compaction, 'current', unreadable)
    w.svc.compactions()
    monkeypatch.setattr(compaction, 'current', current)  # readable again: never armed now
    for _ in range(3):
        w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['clearance']['handoff'] == hand.id
    [told] = to_ship(w)
    assert compaction.RECORD_UNREADABLE in told.body


def test_a_clearance_not_proved_posted_from_its_turn_is_refused(crew):
    w = crew
    request = threshold(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    w.store.new('report', w.seat.name, post.SHIP, f'Handoff: {hand.id}\nProtected work: none open', re=request.id)
    w.source[0].result()
    w.source[0].finish()
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['break']['word'] == compaction.POSTING_UNPROVED


def test_a_proved_preflight_refusal_is_final_and_spends_nothing(crew, monkeypatch):
    w = crew
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()

    def refuse(*_args, **_kwargs):
        raise ShipError('synthetic pool refusal')
    monkeypatch.setattr(w.seat, '_accept_pool', refuse)
    for _ in range(3):
        w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['transition'] is None and data['ready'] is None
    [use] = handoff_refresh.records(w.runtime)
    assert (use['phase'], use['unspent'], use['state']) == ('refused', True, compaction.PREFLIGHT_REFUSED)
    [told] = to_ship(w)
    assert compaction.PREFLIGHT_REFUSED in told.body


def test_a_start_that_fails_after_the_stop_stays_spent_visible_and_is_never_retried(crew, monkeypatch):
    w = crew
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()

    def fails(resume=True, *, observation=None, target=None):
        w.calls.append('failed start')
        raise ShipError('synthetic start failure')
    monkeypatch.setattr(w.seat, '_up', fails)
    for _ in range(4):
        w.svc.compactions()
    assert w.calls == ['down', 'failed start'], 'never a second start'
    [use] = handoff_refresh.records(w.runtime)
    assert use['phase'] == 'failed' and 'unspent' not in use
    assert any('failed' in line for line in desk_lines(w))
    assert compaction.load(w.runtime, w.seat.name)['transition'] is not None


def channel_reports(w, channel):
    """The reports this seat's alarm journal for CHANNEL recorded, by id."""
    return {post.Message.from_json(intent).id for intent in alarms.load(w.runtime, w.seat.name, channel)['reports']}


def alarm_publications(monkeypatch):
    """Every alarm publication of the whole case, as the service made it: alarms.publish is called exactly as before,
    once, with its own arguments, and only a call that returned is recorded, by channel, exact id, intended recipient
    and words. A spy only: what was expected, and what exists, are read elsewhere."""
    published, real = [], alarms.publish

    def publish(service, runtime, name, channel, data, intent):
        result = real(service, runtime, name, channel, data, intent)
        message = compaction.decode(intent)
        published.append(dict(channel=channel, seat=name, id=message.id, to=message.to, body=message.body))
        return result
    monkeypatch.setattr(alarms, 'publish', publish)
    return published


def manual_reading(w):
    """After one service pass, before the next can replace it: the manual-fresh alarm's standing reading as its own
    journal holds it (its key, its words and the reports planned for it, by id and recipient), with the systems seats
    the service reads as up for this seat at that pass. None while no reading stands. Read from the journal and the
    service, never from the spy."""
    data = alarms.load(w.runtime, w.seat.name, 'manual-fresh')
    if data['key'] is None:
        return None
    return dict(key=json.dumps(data['key'], sort_keys=True, default=str), body=data['body'],
                reports={(m.id, m.to) for m in map(compaction.decode, data['reports'])},
                up=list(w.svc.systems_recipients(w.seat)))


def passes(w, count=2, between=None):
    """COUNT service passes, each followed by its manual reading; BETWEEN, if given, runs after each pass's reading."""
    observed = []
    for _ in range(count):
        w.svc.compactions()
        observed.append(manual_reading(w))
        if between is not None:
            between()
    return observed


def manual_audience(w, up):
    """The production rule for this alert's recipients (alarms.py:153-160), from the ship file, the seat's session and
    the systems seats up at the reading: for a person's seat the systems seats up and then every desk, or the desks
    alone when no systems seat is up; for any other seat, before any escalation, the systems seats up, or the desks
    alone when none is."""
    desks = by_role(w, 'desk') - {w.seat.name}
    if not up:
        return desks
    return set(up) | desks if w.seat.session.human else set(up)


def neither_new_route_and_only_the_manual_alert(w, published, observed, *, alerted):
    """For a person's seat: neither new route acted or told anyone (no break or requested-start wake, no requested
    filing, no use of route 'compaction'), and every report the ship made is the existing manual-fresh alert.

    OBSERVED is each pass's manual reading, read from the alarm's own journal after that pass. ALERTED says whether
    this route raises the alert: if so, at least one reading stands, and every report its journal planned for each
    reading was published (by exact id and recipient), each reading to exactly its audience by the production rule;
    if not, no reading stood and nothing was published, both asserted. Every publication belongs to an observed reading
    and is in the immutable store exactly (its id, the ship's report, its intended recipient and words), and every
    report the ship made in the store is one of those publications, so no unrelated or automatic notice exists. Those
    the service reads as up are systems seats of the ship file."""
    assert not channel_reports(w, 'break') and not channel_reports(w, 'requested'), 'neither new route told anyone'
    assert not any(item.get('why') == 'requested' for item in filed(w)), 'no requested start'
    assert not any(use.get('route') == 'compaction' for use in handoff_refresh.records(w.runtime)), 'no notice of it'
    assert all(item['channel'] == 'manual-fresh' and item['seat'] == w.seat.name for item in published), \
        'no alarm published but the manual alert of this seat'
    stored = {m.id: m for m in w.store.all()}
    for item in published:
        found = stored.get(item['id'])
        assert found is not None, 'a published manual alert is in the store'
        assert (found.kind, found.sender, found.to, found.body) == ('report', post.SHIP, item['to'], item['body']), \
            'exactly as published'
    readings = {reading['key']: reading for reading in observed if reading is not None}
    assert all(set(reading['up']) <= by_role(w) for reading in readings.values()), 'only systems seats are up'
    if alerted:
        assert readings, 'the manual alert was raised'
    else:
        assert not readings and published == [], 'no manual alert on this route'
    sent = {(item['id'], item['to']) for item in published}
    for reading in readings.values():
        told = reading['reports'] & sent
        assert told, 'each expected reading was published'
        assert told == reading['reports'], 'each reading published exactly its planned reports'
        assert {to for _, to in told} == manual_audience(w, reading['up']), 'each alert reached exactly its audience'
    planned = set().union(*(reading['reports'] for reading in readings.values()))
    assert sent <= planned, 'every publication belongs to an observed reading'
    reports = {(m.id, m.to) for m in stored.values() if m.sender == post.SHIP and m.kind == 'report'}
    assert reports == {(item['id'], item['to']) for item in published}, 'no notice but the manual alert'


@pytest.mark.parametrize('who', ['hand', 'person set for refresh', 'person not set for refresh'])
def test_hands_and_persons_have_neither_route(crew, monkeypatch, who):
    w = crew
    published = alarm_publications(monkeypatch)
    if who == 'hand':
        w.seat.spec = replace(w.seat.spec, role='hand')
    else:
        w.svc.ship.sessions['crew'] = Session('crew', 'Synthetic', human=True)
        w.seat.spec = replace(w.seat.spec, refresh=who == 'person set for refresh')
    if who == 'person set for refresh':
        # Its declared route is the person's own: no threshold request of this route exists for a clearance to answer.
        for _ in range(2):
            w.source[0].compact()
            compaction.tick(w.seat)
    else:
        request = threshold(w)
        clearance(w, request)
        w.source[0].finish()
    asked_too = asked(w)
    answered(w, asked_too)
    w.source[0].finish()
    observed = passes(w, between=w.svc.requested_starts)
    assert not w.calls
    if who == 'hand':
        assert not to_ship(w) and filed(w) == []
    else:
        assert all(r['up'] == sorted(by_role(w)) for r in observed if r is not None), 'its systems seat is up'
        neither_new_route_and_only_the_manual_alert(w, published, observed,
                                                    alerted=who == 'person not set for refresh')
        if who == 'person not set for refresh':
            assert filed(w) == []


def test_the_wake_journals_are_service_owned_and_named_status_inputs(crew):
    from quarterdeck import alarms, service_status, trusted_files
    w = crew
    assert alarms.path(w.runtime, w.seat.name, 'break') == compaction.path(w.runtime, w.seat.name).with_name(
        alarms.BREAK_FILE)
    assert alarms.path(w.runtime, w.seat.name, 'requested').name == alarms.REQUESTED_FILE
    assert alarms.BREAK_FILE not in trusted_files.MOVED and alarms.REQUESTED_FILE not in trusted_files.MOVED
    assert set(trusted_files.ALARMS) == set(alarms.FILES.values()), 'never files that moved'
    named = {alarms.BREAK_FILE, alarms.REQUESTED_FILE, requested_start.FILE}
    assert named <= service_status.TRUSTED_ALARM_OR_HOLD_INPUTS


def test_without_a_single_desk_a_clearance_is_refused_once(crew):
    w = crew
    del w.svc.ship.seats['desk']
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    for _ in range(2):
        w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['reserved'] == hand.id
    [told] = to_ship(w)
    assert compaction.NO_DESK in told.body and handoff_refresh.records(w.runtime) == []


def test_an_explicit_arm_still_starts_on_a_ship_without_a_desk(crew):
    w = crew
    del w.svc.ship.seats['desk']
    request = threshold(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    compaction.arm(w.seat, **compaction.prepare_ready(w.seat, request.id, hand.id))
    w.source[0].result()
    w.source[0].finish()
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh'] and not desk_lines(w)


def announce_then(w, monkeypatch, act):
    """Runs ACT once, right after the before notice reaches the desk: between the notice and the claim."""
    new, done = post.Store.new, []

    def hooked(self, kind, sender, to, body, **kwargs):
        message = new(self, kind, sender, to, body, **kwargs)
        if to == 'desk' and 'starts fresh now' in body and not done:
            done.append(1)
            act()
        return message
    monkeypatch.setattr(post.Store, 'new', hooked)


def test_a_record_changed_after_the_notice_is_left_intact_and_nothing_starts(crew, monkeypatch):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    target = handoff_refresh.folder(w.runtime) / f'{request.id}.json'
    foreign = dict(version=1, seat=w.seat.name, order=request.id, handoff=hand.id, phase='starting',
                   at=AT.isoformat(), launch=None, why='asked', notices=['Synthetic other start'])
    announce_then(w, monkeypatch, lambda: target.write_text(json.dumps(foreign)))
    w.svc.compactions()
    assert not w.calls
    assert json.loads(target.read_text()) == foreign, 'never overwritten, settled or removed'
    before, not_started = desk_lines(w)
    assert 'starts fresh now' in before and compaction.RECORD_CHANGED in not_started
    for _ in range(2):
        w.svc.compactions()
    assert not w.calls and len(to_ship(w)) == 1


def test_a_clearance_whose_publication_fails_at_the_recheck_is_refused(crew, monkeypatch):
    w = crew
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()
    proved, calls = compaction._posted_from_turn, []

    def third_fails(*args, **kwargs):
        calls.append(1)
        return proved(*args, **kwargs) if len(calls) < 3 else False  # the arm, the first gate, then the recheck
    monkeypatch.setattr(compaction, '_posted_from_turn', third_fails)
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['break']['word'] == compaction.POSTING_UNPROVED
    [use] = handoff_refresh.records(w.runtime)
    assert (use['phase'], use['unspent']) == ('refused', True)


def test_a_later_turn_between_the_checks_asks_anew_without_a_wake(crew, monkeypatch):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()

    def later():
        w.source[0].begin('Synthetic later work')
        w.source[0].finish()
    announce_then(w, monkeypatch, later)
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['request'] is None and hand.id in data['used']
    w.svc.compactions()
    asks = [m for m in w.store.all() if m.sender == post.SHIP and m.to == w.seat.name and m.kind == 'order']
    assert len(asks) == 2 and not to_ship(w), 'asked anew, no wake'


def test_a_later_turn_after_a_refusal_makes_it_stale_and_asks_anew(crew, monkeypatch):
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    gate = compaction.obstruction
    monkeypatch.setattr(compaction, 'obstruction', lambda *a, **k: 'synthetic hold')
    w.svc.compactions()
    monkeypatch.setattr(compaction, 'obstruction', gate)
    assert len(to_ship(w)) == 1
    w.source[0].begin('Synthetic later work')
    w.source[0].finish()
    for _ in range(2):
        w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    asks = [m for m in w.store.all() if m.sender == post.SHIP and m.to == w.seat.name and m.kind == 'order']
    assert hand.id in data['used'] and len(asks) == 2 and len(to_ship(w)) == 1, 'asked anew, never told twice'


def test_an_os_error_reading_the_requested_record_is_final(crew, monkeypatch):
    w = crew
    request = asked(w)
    answered(w, request)
    w.source[0].finish()
    current = compaction.current

    def unreadable(seat, **kwargs):
        raise OSError('synthetic read failure')
    monkeypatch.setattr(compaction, 'current', unreadable)
    w.svc.requested_starts()
    monkeypatch.setattr(compaction, 'current', current)
    for _ in range(2):
        w.svc.requested_starts()
    assert filed(w) == [] and requested_start.load(w.runtime, w.seat.name)['decided']['outcome'] == 'unproved'
    [told] = to_ship(w)
    assert requested_start.RECORD_UNREADABLE in told.body


@pytest.mark.parametrize('refresh', [True, False], ids=['set for refresh', 'not set for refresh'])
def test_a_persons_seat_stays_manual(crew, monkeypatch, refresh):
    w = crew
    published = alarm_publications(monkeypatch)
    w.svc.ship.sessions['crew'] = Session('crew', 'Synthetic', human=True)  # the seat reads its session from here
    w.seat.spec = replace(w.seat.spec, refresh=refresh)
    if refresh:
        # Its declared route is the person's own: no threshold request of this route exists. The seat still posts
        # a handoff to itself and a clean two-line report, and this change's route does nothing with them.
        for _ in range(2):
            w.source[0].compact()
            compaction.tick(w.seat)
        w.source[0].call()
        hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=None)
        posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: none open', re=None)
        w.source[0].result()
    else:
        request = threshold(w)
        clearance(w, request)
    w.source[0].finish()
    observed = passes(w)
    data = compaction.load(w.runtime, w.seat.name) or {}
    assert not w.calls and not data.get('ready') and not data.get('attestation')
    assert not data.get('clearance') and not data.get('break')
    assert all(r['up'] == sorted(by_role(w)) for r in observed if r is not None), 'its systems seat is up'
    neither_new_route_and_only_the_manual_alert(w, published, observed, alerted=not refresh)


FAULTS = {
    'missing': 'a published manual alert is in the store',
    'misdirected': 'only systems seats are up',
    'unrelated': 'no notice but the manual alert',
    'reading unpublished': 'each expected reading was published',
    'alert on a quiet route': 'no manual alert on this route',
}


@pytest.mark.parametrize('fault', list(FAULTS))
def test_the_manual_alert_check_rejects_a_missing_misdirected_or_unrelated_notice(crew, monkeypatch, fault):
    """Negative controls for the check above, on a person's seat not set for refresh, whose threshold request and
    answered clearance raise the existing manual alert. 'missing': the alert's publication returns but writes nothing,
    so it is not in the store. 'misdirected': its systems recipients name the desk alone, so the alert is sent to the
    desk and never reaches the systems seat. 'unrelated': another report of the ship stands beside it. 'reading
    unpublished': the alert's reading stands in its journal but nothing is published, so the spy and the store are both
    empty. 'alert on a quiet route': the alert is raised where the route must raise none. Each is rejected, by its own
    assertion."""
    from quarterdeck import compaction_alert
    w = crew
    published = alarm_publications(monkeypatch)
    w.svc.ship.sessions['crew'] = Session('crew', 'Synthetic', human=True)
    w.seat.spec = replace(w.seat.spec, refresh=False)
    if fault == 'missing':
        monkeypatch.setattr(compaction_alert, 'publish', lambda runtime, intent: None)
    elif fault == 'misdirected':
        monkeypatch.setattr(w.svc, 'systems_recipients', lambda _seat: ['desk'])
    elif fault == 'reading unpublished':
        monkeypatch.setattr(alarms, '_rebuilt', lambda *args, **kwargs: None)
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()
    observed = passes(w)
    assert any(r is not None for r in observed), 'the manual alert reading stood'
    if fault == 'reading unpublished':
        assert published == [] and not [m for m in w.store.all() if m.sender == post.SHIP and m.kind == 'report']
    else:
        assert any(item['channel'] == 'manual-fresh' for item in published), 'the manual alert was published'
    if fault == 'misdirected':
        assert {item['to'] for item in published} == {'desk'}
    elif fault == 'unrelated':
        w.store.new('report', post.SHIP, 'systems', 'Synthetic unrelated notice')
    with pytest.raises(AssertionError, match=FAULTS[fault]):
        neither_new_route_and_only_the_manual_alert(w, published, observed, alerted=fault != 'alert on a quiet route')


def test_with_no_systems_seat_up_a_person_s_manual_alert_goes_to_the_desks_alone(crew, monkeypatch):
    """The audience rule's other branch (alarms.py:153-160): with no systems seat up, a person's seat's manual alert
    goes to the desks alone, and the check accepts exactly that."""
    w = crew
    published = alarm_publications(monkeypatch)
    w.svc.ship.sessions['crew'] = Session('crew', 'Synthetic', human=True)
    w.seat.spec = replace(w.seat.spec, refresh=False)
    monkeypatch.setattr(w.svc, 'systems_recipients', lambda _seat: [])
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()
    observed = passes(w)
    assert all(r['up'] == [] for r in observed if r is not None)
    neither_new_route_and_only_the_manual_alert(w, published, observed, alerted=True)
    assert {item['to'] for item in published} == by_role(w, 'desk')


def test_an_explicit_arm_refusal_keeps_its_word_and_is_told_once(crew, monkeypatch):
    """A screen whose working state cannot be read refuses the arm: no lift covers it (the counted turn's own reply
    lifts only waiting input). The refusal keeps its fixed word, and Systems, by its role in the ship file, is told
    once."""
    w = crew
    request = threshold(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    act = compaction.prepare_ready(w.seat, request.id, hand.id)
    # Without its delivery hold there is no wait (tests/unit/test_ready_before_delivery.py has the wait itself).
    delivery_hold.cancel(w.runtime, w.seat.name)
    monkeypatch.setattr(w.seat.harness, 'screen',
                        lambda _: Screen('synthetic', '', working=None))  # its working sign cannot be read
    with pytest.raises(ShipError,
                       match='readiness cannot arm with queue/composer/recovery uncertainty: working state unknown'):
        compaction.arm(w.seat, **act)
    data = compaction.load(w.runtime, w.seat.name)
    assert data['break']['outcome'] == 'refused' and data['break']['word'] == 'working state unknown'
    break_alert.step(w.svc, w.seat)
    break_alert.step(w.svc, w.seat)
    systems = {name for name, spec in w.svc.ship.seats.items() if spec.role == 'systems'}
    told = [m for m in w.store.all() if m.sender == post.SHIP and m.kind == 'report' and m.to in systems]
    assert len(told) == 1 and 'working state unknown' in told[0].body
    assert request.id in told[0].body and hand.id in told[0].body
    assert not w.calls and not desk_lines(w), 'nothing more'


# --- B: the ship's own counted start on a systems request --------------------------------------------------------

def asked(w, *, sender='systems', body=None, subject=handoff_refresh.SUBJECT):
    return w.store.new('order', sender, w.seat.name, body or handoff_refresh.request_text(False), subject=subject)


def answered(w, request, *, protected='none open', handed='Handed on: none'):
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    report = posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: {protected}\n{handed}',
                    re=request.id)
    w.source[0].result()
    return hand, report


def test_a_clean_answer_files_the_existing_counted_act_once_with_both_names(crew):
    w = crew
    request = asked(w)
    hand, report = answered(w, request)
    w.svc.requested_starts()
    assert filed(w) == [], 'an open turn waits'
    w.source[0].finish()
    w.svc.requested_starts()
    assert filed(w) == [dict(kind='refresh', seat=w.seat.name, order=request.id, why='requested', asker=post.SHIP,
                             issuer='systems', report=report.id, handoff=hand.id,
                             launch=compaction.launch_key(w.seat))]
    [path] = (w.runtime / 'requests').glob('*.json')
    assert path.stem == requested_start.load(w.runtime, w.seat.name)['filed']['act'], 'filed under its saved name'
    for _ in range(3):
        w.svc.requested_starts()
    assert len(list((w.runtime / 'requests').glob('*.json'))) == 1 and not to_ship(w), 'filed once, no wake'


def test_a_filed_start_taken_after_its_window_is_refused_and_told_once(crew):
    """The act's own freshness window stands: a filed requested start taken more than WAIT_SECONDS after its filing is
    refused before its ordinary start, never applied later, and Systems is told once."""
    w = crew
    request = asked(w)
    answered(w, request)
    w.source[0].finish()
    w.svc.requested_starts()
    [item] = filed(w)
    assert item['order'] == request.id
    w.clock.offset += timedelta(seconds=handoff_refresh.WAIT_SECONDS + 1)  # the take comes after the window
    w.svc.requests()
    assert not w.calls
    for _ in range(3):
        w.svc.requested_starts()
    data = requested_start.load(w.runtime, w.seat.name)
    assert data['filed']['outcome'] == 'refused-before-stop' and data['told']['outcome'] == 'refused'
    assert 'did not take up this refresh within' in data['told']['word']
    assert not w.calls and len(to_ship(w)) == 1


def test_protected_work_appearing_after_the_notice_refuses_at_the_second_gate(crew, monkeypatch):
    """The second pass of the gate earns its place: work the ship can read as protected, appearing between the desk
    notice and the claim, refuses there. Nothing is claimed or started, and Systems is woken once with the reason."""
    from quarterdeck import write_bound
    w = crew
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()
    bound = write_bound.path(w.runtime, w.seat.name)

    def protected():
        bound.parent.mkdir(parents=True, exist_ok=True)
        bound.write_text('{}')
    announce_then(w, monkeypatch, protected)
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['transition'] is None and data['ready'] is None
    [use] = handoff_refresh.records(w.runtime)
    assert use['phase'] == 'refused'
    before, not_started = desk_lines(w)
    assert 'starts fresh now' in before and not_started != before
    for _ in range(2):
        w.svc.compactions()
    assert not w.calls and data['break']['outcome'] == 'refused'
    [told] = to_ship(w)
    assert data['break']['word'] in told.body and request.id in told.body


def test_the_filed_act_starts_it_and_tells_systems_and_the_desk(crew):
    w = crew
    request = asked(w)
    hand, report = answered(w, request)
    w.source[0].finish()
    w.svc.requested_starts()
    w.svc.requests()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    [use] = [use for use in handoff_refresh.records(w.runtime) if use['order'] == request.id]
    assert (use['phase'], use['why'], use['actor'], use['issuer'], use['report']) == (
        'done', 'requested', post.SHIP, 'systems', report.id)
    for name in ('systems', 'desk'):
        lines = [m.body for m in w.store.all() if m.sender == post.SHIP and m.to == name]
        assert any('starts fresh now' in line and 'systems asked for it' in line for line in lines), name
        assert any('started fresh' in line for line in lines), name
    w.svc.requested_starts()
    assert w.calls == ['down', 'fresh'], 'never a second start'


@pytest.mark.parametrize('case', ['wrong issuer', 'other words', 'superseded', 'used', 'prior answer',
                                  'second report', 'not ready', 'protected', 'later turn', 'hand', 'person',
                                  'off', 'before its launch'])
def test_anything_unproved_files_nothing(crew, case, monkeypatch):
    w = crew
    if case == 'hand':
        w.seat.spec = replace(w.seat.spec, role='hand')
    if case == 'person':
        w.svc.ship.sessions['crew'] = Session('crew', 'Synthetic', human=True)
    if case == 'off':
        w.seat.spec = replace(w.seat.spec, refresh=False)
    if case == 'before its launch':
        w.clock.pin(AT - timedelta(minutes=1))
    request = asked(w, sender='desk' if case == 'wrong issuer' else 'systems',
                    body='Synthetic other words' if case == 'other words' else None)
    if case == 'before its launch':
        w.clock.release()
    if case == 'prior answer':
        w.store.new('answer', w.seat.name, 'systems', 'Synthetic early answer', re=request.id)
    hand, report = answered(w, request, protected='open' if case == 'protected' else 'none open')
    if case == 'superseded':
        asked(w)
    if case == 'second report':
        posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: finished\nHanded on: none', re=request.id)
    if case == 'not ready':
        w.store.new('report', w.seat.name, post.SHIP, handoff_refresh.NOT_READY, re=request.id)
    if case == 'used':
        handoff_refresh._save(w.runtime, dict(version=1, seat=w.seat.name, order=request.id, handoff=hand.id,
                                              phase='done', at=AT.isoformat(), launch=None, why='compactions'))
    w.source[0].finish()
    if case == 'later turn':
        w.source[0].begin('Synthetic later work')
        w.source[0].finish()
    for _ in range(2):
        w.svc.requested_starts()
    assert filed(w) == [] and not w.calls, case
    told = to_ship(w)
    quiet = ('wrong issuer', 'other words', 'superseded', 'used', 'hand', 'person', 'off', 'before its launch')
    assert len(told) == (0 if case in quiet else 1), (case, [m.body for m in told])


def test_a_seat_without_a_compaction_mark_or_journal_is_still_started(crew):
    w = crew
    w.seat.spec = replace(w.seat.spec, fresh_after_compactions=None)
    request = asked(w)
    answered(w, request)
    w.source[0].finish()
    assert not compaction.path(w.runtime, w.seat.name).exists()
    w.svc.requested_starts()
    assert [item['why'] for item in filed(w)] == ['requested']


def test_a_gate_hold_at_the_break_is_told_once_and_files_nothing(crew, monkeypatch):
    w = crew
    request = asked(w)
    answered(w, request)
    w.source[0].finish()
    monkeypatch.setattr(w.seat.harness, 'screen', lambda _: Screen('synthetic', 'typed', working=False))
    for _ in range(3):
        w.svc.requested_starts()
    assert filed(w) == []
    [told] = to_ship(w)
    assert 'composer not empty' in told.body and request.id in told.body


def test_a_restart_between_saving_and_filing_is_unknown_once_and_never_filed(crew, monkeypatch):
    w = crew
    request = asked(w)
    answered(w, request)
    w.source[0].finish()
    monkeypatch.setattr(requested_start, 'file', lambda *a, **k: None)  # the service stops before it files
    w.svc.requested_starts()
    data = requested_start.load(w.runtime, w.seat.name)
    assert data['filed']['id'] == request.id and filed(w) == []
    later = AT + timedelta(minutes=10)
    for _ in range(3):
        assert requested_start.step(w.seat, w.store, now=later) is None
        break_alert.requested(w.svc, w.seat)
    data = requested_start.load(w.runtime, w.seat.name)
    assert data['filed']['outcome'] == 'unknown' and data['told']['outcome'] == 'failed'
    assert filed(w) == [] and len(to_ship(w)) == 1


def test_a_new_launch_between_the_decision_and_its_filing_stops_it_with_one_wake(crew, monkeypatch):
    """Crew exit recovery can start the seat again between the saved decision and its filing: the old request stops
    there, is told once in its own words, and is never filed nor started."""
    w = crew
    request = asked(w)
    answered(w, request)
    w.source[0].finish()
    decided = requested_start.step(w.seat, w.store)
    assert decided is not None and filed(w) == []
    launched = w.seat.launched()
    replace(launched, pid=launched.pid + 1).write(w.seat.trusted/'launch.json')  # the recovered launch
    requested_start.file(w.seat, *decided)
    for _ in range(3):
        w.svc.requested_starts()
    data = requested_start.load(w.runtime, w.seat.name)
    assert filed(w) == [] and not w.calls
    assert data['filed']['outcome'] == 'refused' and data['told']['word'] == requested_start.LAUNCH_CHANGED
    [told] = to_ship(w)
    assert requested_start.LAUNCH_CHANGED in told.body


def test_a_refusal_is_final_for_its_request_whatever_replies_follow(crew, monkeypatch):
    """A refused request is decided once: an acknowledgment, another reply or a restart never reopens it."""
    w = crew
    request = asked(w)
    answered(w, request)
    w.source[0].finish()
    screen = w.seat.harness.screen
    monkeypatch.setattr(w.seat.harness, 'screen', lambda _: Screen('synthetic', 'typed', working=False))
    w.svc.requested_starts()
    monkeypatch.setattr(w.seat.harness, 'screen', screen)  # the hold has cleared
    w.store.new('ack', 'systems', w.seat.name, 'Synthetic acknowledgment', re=request.id)
    w.store.new('ack', w.seat.name, 'systems', 'Synthetic acknowledgment', re=request.id)
    again = Service(w.svc.ship, w.svc.tmux)
    again.resolved_seats = lambda: [w.seat]
    again.seat = lambda _name: w.seat
    again.systems_recipients = lambda _seat: ['systems']
    for service in (w.svc, again):
        service.requested_starts()
    again.ledger.close()
    assert filed(w) == [] and not w.calls
    data = requested_start.load(w.runtime, w.seat.name)
    assert data['decided'] == dict(request=request.id, outcome='refused')
    [told] = to_ship(w)
    assert 'composer not empty' in told.body


def test_a_break_that_cannot_be_proved_is_told_once_and_never_started_later(crew, monkeypatch):
    w = crew
    request = asked(w)
    answered(w, request)
    w.source[0].finish()
    current = compaction.current

    def unreadable(seat, **kwargs):
        raise ShipError('synthetic unreadable record')
    monkeypatch.setattr(compaction, 'current', unreadable)
    w.svc.requested_starts()
    monkeypatch.setattr(compaction, 'current', current)  # readable again
    for _ in range(2):
        w.svc.requested_starts()
    assert filed(w) == [] and not w.calls
    data = requested_start.load(w.runtime, w.seat.name)
    assert data['decided'] == dict(request=request.id, outcome='unproved')
    [told] = to_ship(w)
    assert requested_start.RECORD_UNREADABLE in told.body


def held(w):
    return delivery_hold.load(w.runtime, w.seat.name)


def refused_on_its_composer(w, monkeypatch, *, between=None):
    """A request answered cleanly in its turn, then refused at its break on the typed composer (requested_start.hold,
    which lifts nothing), through the service pass. BETWEEN, where given, runs once after the decision and its wake
    and before the release (inside break_alert.requested), as another actor would."""
    request = asked(w)
    hand, report = answered(w, request)
    w.source[0].finish()
    screen = w.seat.harness.screen
    monkeypatch.setattr(w.seat.harness, 'screen', lambda _: Screen('synthetic', 'typed', working=False))
    if between is not None:
        wake, done = break_alert.requested, []

        def then(service, seat):
            wake(service, seat)
            if not done:
                done.append(1)
                between()
        monkeypatch.setattr(break_alert, 'requested', then)
    w.svc.requested_starts()
    monkeypatch.setattr(w.seat.harness, 'screen', screen)
    if between is not None:
        monkeypatch.setattr(break_alert, 'requested', wake)
    return request, hand, report


def delayed_copy(w, monkeypatch, channel='requested'):
    monkeypatch.setattr(alarms, 'now', w.clock)
    if channel == 'requested':
        request, hand, _ = refused_on_its_composer(w, monkeypatch)
    else:
        request = threshold(w)
        hand, _ = clearance(w, request)
        w.source[0].finish()
        monkeypatch.setattr(compaction, 'obstruction', lambda *a, **k: 'synthetic hold')
        w.svc.compactions()
    [notice] = to_ship(w)
    assert request.id in notice.body and 'was refused' in notice.body and not desk_lines(w)
    w.clock.offset += timedelta(seconds=alarms.ESCALATE_SECONDS - 1)
    wake = break_alert.requested if channel == 'requested' else break_alert.step
    wake(w.svc, w.seat)
    assert not desk_lines(w)
    w.clock.offset += timedelta(seconds=2)  # cross the deadline including the clock's microsecond steps
    return request, hand, notice, wake


@pytest.mark.parametrize('channel', ['requested', 'break'])
def test_later_launch_drops_only_the_delayed_copy_under_admission(crew, monkeypatch, channel):
    w = crew
    request, _, notice, wake = delayed_copy(w, monkeypatch, channel)
    original = w.seat.launched()
    admission, held, reads = post.admission, set(), []

    @contextmanager
    def admitted(runtime, name, **kwargs):
        with admission(runtime, name, **kwargs):
            held.add(name)
            try:
                yield
            finally:
                held.remove(name)

    def launched():
        reads.append(set(held))
        if {'desk', w.seat.name} <= held:
            return replace(original, at=(w.clock() - timedelta(seconds=1)).isoformat(), pid=456)
        return original

    monkeypatch.setattr(post, 'admission', admitted)
    monkeypatch.setattr(w.seat, 'launched', launched)
    wake(w.svc, w.seat)
    assert any({'desk', w.seat.name} <= locks for locks in reads)
    journal = alarms.load(w.runtime, w.seat.name, channel)
    assert journal['key']['request'] == request.id and journal['suppressed']['reason'] == 'later launch'
    assert journal['published'] == [notice.id]
    monkeypatch.setattr(w.seat, 'launched', lambda: None)
    wake(w.svc, w.seat)  # the journal remembers even when the successor is no longer visible
    assert to_ship(w) == [notice] and not desk_lines(w)


@pytest.mark.parametrize('case', ['standing', 'unknown', 'earlier', 'different seat', 'different handoff',
                                  'unfinished', 'done'])
def test_only_a_proved_later_counted_start_answers_the_refusal(crew, monkeypatch, case):
    w = crew
    request, hand, notice, wake = delayed_copy(w, monkeypatch)
    if case == 'unknown':
        def unreadable():
            raise ShipError('synthetic unreadable launch')
        monkeypatch.setattr(w.seat, 'launched', unreadable)
    elif case != 'standing':
        handoff_refresh._save(w.runtime, dict(
            version=1, seat='another' if case == 'different seat' else w.seat.name, order=request.id,
            handoff='other' if case == 'different handoff' else hand.id,
            phase='starting' if case == 'unfinished' else 'done',
            at=(AT if case == 'earlier' else w.clock()).isoformat(), launch=None, why='asked'))
    wake(w.svc, w.seat)
    wake(w.svc, w.seat)
    journal = alarms.load(w.runtime, w.seat.name, 'requested')
    assert to_ship(w) == [notice]
    if case == 'done':
        assert journal['suppressed']['reason'] == 'counted start on this request' and not desk_lines(w)
    else:
        assert 'suppressed' not in journal and desk_lines(w) == [notice.body]


@pytest.mark.parametrize('filed_before_cut', [False, True])
def test_saved_desk_copy_rechecks_before_filing_but_keeps_a_filed_report(crew, monkeypatch, filed_before_cut):
    w = crew
    _, _, notice, wake = delayed_copy(w, monkeypatch)
    publish = alarms.publish

    def interrupt(service, runtime, name, channel, data, intent):
        assert post.Message.from_json(intent).to == 'desk'
        if filed_before_cut:
            publish(service, runtime, name, channel, data, intent)
            data['published'].pop()  # simulate the cut after filing but before the journal caught up
            alarms.save(runtime, name, channel, data)
        raise OSError('synthetic stop')

    with monkeypatch.context() as cut:
        cut.setattr(alarms, 'publish', interrupt)
        with pytest.raises(OSError, match='synthetic stop'):
            wake(w.svc, w.seat)
    before = alarms.load(w.runtime, w.seat.name, 'requested')
    [copy] = before['escalations']
    assert copy not in before['published']
    later = replace(w.seat.launched(), at=w.clock().isoformat(), pid=456)
    monkeypatch.setattr(w.seat, 'launched', lambda: later)
    wake(w.svc, w.seat)
    after = alarms.load(w.runtime, w.seat.name, 'requested')
    assert (copy in after['published']) is filed_before_cut
    assert ('suppressed' in after) is not filed_before_cut
    assert desk_lines(w) == ([notice.body] if filed_before_cut else [])


@pytest.mark.parametrize('outcome', ['failed', 'stale', 'duplicate', 'custom'])
def test_only_not_started_words_are_dropped_after_a_later_launch(crew, monkeypatch, outcome):
    w = crew
    monkeypatch.setattr(alarms, 'now', w.clock)
    request = asked(w, body='Synthetic request' if outcome == 'custom' else None)
    hand, report = answered(w, request)
    w.source[0].finish()
    data = requested_start.load(w.runtime, w.seat.name)
    requested_start._tell(data, order=request.id, handoff=hand.id, report=None if outcome == 'custom' else report.id,
                          issuer=request.sender, outcome=outcome, word=compaction.GATE_WORD)
    requested_start.save(w.runtime, w.seat.name, data)
    break_alert.requested(w.svc, w.seat)
    [notice] = to_ship(w)
    assert not desk_lines(w)
    later = replace(w.seat.launched(), at=w.clock().isoformat(), pid=456)
    monkeypatch.setattr(w.seat, 'launched', lambda: later)
    w.clock.offset += timedelta(seconds=alarms.ESCALATE_SECONDS + 1)
    break_alert.requested(w.svc, w.seat)
    assert desk_lines(w) == ([notice.body] if outcome == 'failed' else [])
    assert ('suppressed' in alarms.load(w.runtime, w.seat.name, 'requested')) == (outcome != 'failed')


def test_an_immediate_desk_notice_survives_a_cut_and_a_later_launch(crew, monkeypatch):
    w = crew
    monkeypatch.setattr(alarms, 'now', w.clock)
    monkeypatch.setattr(w.svc, 'systems_recipients', lambda _: [])
    request = threshold(w)
    hand, report = clearance(w, request)
    data = compaction.load(w.runtime, w.seat.name)
    compaction._break(data, request=request.id, handoff=hand.id, report=report.id, issuer=post.SHIP,
                      outcome='refused', word=compaction.GATE_WORD)
    compaction.save(w.runtime, w.seat.name, data)

    def interrupt(*args):
        raise OSError('synthetic stop')

    with monkeypatch.context() as cut:
        cut.setattr(alarms, 'publish', interrupt)
        with pytest.raises(OSError, match='synthetic stop'):
            break_alert.step(w.svc, w.seat)
    later = replace(w.seat.launched(), at=w.clock().isoformat(), pid=456)
    monkeypatch.setattr(w.seat, 'launched', lambda: later)
    w.clock.offset += timedelta(seconds=alarms.ESCALATE_SECONDS + 1)
    break_alert.step(w.svc, w.seat)
    [body] = desk_lines(w)
    assert request.id in body and not to_ship(w)
    assert 'suppressed' not in alarms.load(w.runtime, w.seat.name, 'break')


def test_retired_threshold_request_clears_the_delayed_copy(crew, monkeypatch):
    w = crew
    request, _, notice, wake = delayed_copy(w, monkeypatch, 'break')
    data = compaction.load(w.runtime, w.seat.name)
    compaction.retire_request(w.seat, data)
    compaction.save(w.runtime, w.seat.name, data)
    wake(w.svc, w.seat)
    journal = alarms.load(w.runtime, w.seat.name, 'break')
    assert journal['key']['request'] == request.id and journal['suppressed']['reason'] == 'threshold request retired'
    assert to_ship(w) == [notice] and not desk_lines(w)


def test_a_refused_request_s_own_hold_is_ended_and_its_wake_stays(crew, monkeypatch):
    """After a proved answer refused at its break, its own unclaimed delivery hold is ended (cancelled) after the
    decision; the decision, the one wake and its words are as before."""
    w = crew
    request, hand, report = refused_on_its_composer(w, monkeypatch)
    data = requested_start.load(w.runtime, w.seat.name)
    assert data['decided'] == dict(request=request.id, outcome='refused') and data['told']['outcome'] == 'refused'
    assert (held(w)['handoff'], held(w)['state']) == (hand.id, 'cancelled')
    assert data.get('releases') == [], 'nothing pending once the hold is proved over'
    [told] = to_ship(w)
    assert 'composer not empty' in told.body and request.id in told.body and hand.id in told.body
    for _ in range(2):
        w.svc.requested_starts()
    assert to_ship(w) == [told] and not w.calls and filed(w) == []


def test_the_release_waits_for_a_held_lifecycle_then_ends_its_own_hold(crew, monkeypatch):
    """Zero-wait: another act holding the seat's lifecycle defers the release, nothing changes, and a later pass ends
    the hold once the claim is free."""
    from quarterdeck import lifecycle
    w = crew
    with lifecycle.claim(w.runtime, w.seat.name):
        _, hand, _ = refused_on_its_composer(w, monkeypatch)
        assert held(w)['state'] == 'holding'
        assert [entry['handoff'] for entry in requested_start.load(w.runtime, w.seat.name)['releases']] == [hand.id]
    w.svc.requested_starts()
    assert held(w)['state'] == 'cancelled' and requested_start.load(w.runtime, w.seat.name)['releases'] == []


@pytest.mark.parametrize('case', ['rebound', 'taken', 'unreadable'])
def test_a_hold_that_changed_or_cannot_be_read_is_never_released(crew, monkeypatch, case):
    """Generation and faults: a hold rebound to another handoff or taken by a start between the decision and the
    release is left as it is, and its binding dropped; an unreadable hold is left byte for byte, and its binding
    kept."""
    w = crew
    path = delivery_hold.path(w.runtime, w.seat.name)

    def change():
        if case == 'rebound':
            data = held(w)
            data['handoff'] = 'ord-20300101-0000-worker-0ther0'
            delivery_hold.save(w.runtime, w.seat.name, data)
        elif case == 'taken':
            assert delivery_hold.take_over(w.runtime, post.Store(w.runtime), w.seat.name, now=post.now()) is not None
        else:
            path.write_text('not a hold')
    refused_on_its_composer(w, monkeypatch, between=change)
    releases = requested_start.load(w.runtime, w.seat.name).get('releases')
    if case == 'unreadable':
        assert path.read_text() == 'not a hold' and len(releases) == 1
    else:
        assert held(w)['state'] == ('holding' if case == 'rebound' else 'taken') and releases == []


def test_a_save_failure_after_the_release_leaves_it_ended_and_a_later_pass_settles_it(crew, monkeypatch):
    """The hold is ended under the claim; the journal's save failing after that does not bring it back, and the next
    pass, finding it over, drops its binding without taking the lifecycle claim."""
    w = crew
    save, calls = requested_start.save, []

    def failing(runtime, name, data):
        calls.append(1)
        if len(calls) == 2:  # the release's own save, after the decision's
            raise OSError('synthetic save failure')
        return save(runtime, name, data)
    monkeypatch.setattr(requested_start, 'save', failing)
    refused_on_its_composer(w, monkeypatch)
    assert held(w)['state'] == 'cancelled' and len(requested_start.load(w.runtime, w.seat.name)['releases']) == 1
    monkeypatch.setattr(requested_start, 'save', save)
    monkeypatch.setattr(w.seat, '_lifecycle', lambda **_: pytest.fail('no claim for a hold proved over'))
    w.svc.requested_starts()
    assert held(w)['state'] == 'cancelled' and requested_start.load(w.runtime, w.seat.name)['releases'] == []


def test_a_pending_release_ends_with_its_hold_s_deadline(crew, monkeypatch):
    """Bounded: a release deferred until its hold's deadline has passed takes no lifecycle claim; its binding is
    dropped and the expired hold is not touched."""
    from quarterdeck import lifecycle
    w = crew
    with lifecycle.claim(w.runtime, w.seat.name):
        refused_on_its_composer(w, monkeypatch)
    w.clock.offset += delivery_hold.HOLD + timedelta(minutes=1)
    monkeypatch.setattr(w.seat, '_lifecycle', lambda **_: pytest.fail('no claim past the deadline'))
    w.svc.requested_starts()
    assert held(w)['state'] == 'holding' and requested_start.load(w.runtime, w.seat.name)['releases'] == []


def no_claim(w, monkeypatch, why):
    monkeypatch.setattr(w.seat, '_lifecycle', lambda **_: pytest.fail(why))


def test_a_transient_unreadable_launch_keeps_the_binding_and_a_later_pass_releases(crew, monkeypatch):
    """Uncertainty is not proof: the seat's launch unreadable at the release keeps the binding, takes no lifecycle
    claim and ends nothing; once it reads again, the next pass ends the hold."""
    w = crew
    lifecycle_, launch = w.seat._lifecycle, delivery_hold.launch

    def unreadable():
        monkeypatch.setattr(delivery_hold, 'launch', lambda *a, **k: None)
        no_claim(w, monkeypatch, 'no claim while the hold cannot be read as active')
    _, hand, _ = refused_on_its_composer(w, monkeypatch, between=unreadable)
    assert held(w)['state'] == 'holding'
    assert [entry['handoff'] for entry in requested_start.load(w.runtime, w.seat.name)['releases']] == [hand.id]
    monkeypatch.setattr(delivery_hold, 'launch', launch)
    monkeypatch.setattr(w.seat, '_lifecycle', lifecycle_)
    w.svc.requested_starts()
    assert held(w)['state'] == 'cancelled' and requested_start.load(w.runtime, w.seat.name)['releases'] == []


def test_a_hold_the_proof_cannot_read_binds_nothing(crew, monkeypatch):
    """No wildcard: where the proof's own read of the hold fails, the answer is not proved (its publication), it is
    refused as such, and nothing is bound or released; the hold stays as it is."""
    w = crew
    proof = requested_start.proof

    def unreadable(*args, **kwargs):
        with monkeypatch.context() as scoped:
            scoped.setattr(delivery_hold, 'load', lambda *a, **k: (_ for _ in ()).throw(ShipError('synthetic')))
            return proof(*args, **kwargs)
    monkeypatch.setattr(requested_start, 'proof', unreadable)
    refused_on_its_composer(w, monkeypatch)
    data = requested_start.load(w.runtime, w.seat.name)
    assert data['decided']['outcome'] == 'refused' and data['told']['outcome'] == 'stale'
    assert data.get('releases') in (None, []) and held(w)['state'] == 'holding'


def test_the_binding_is_the_hold_the_proof_read_whole(crew, monkeypatch):
    """The binding is the very hold record the proof read under the decision's admission, whole: its launch, boot,
    arming time and deadline, with no second lookup."""
    from quarterdeck import lifecycle
    w = crew
    with lifecycle.claim(w.runtime, w.seat.name):  # the release deferred, so the binding can be read as recorded
        request, hand, _ = refused_on_its_composer(w, monkeypatch)
    [entry] = requested_start.load(w.runtime, w.seat.name)['releases']
    record = held(w)
    assert entry == dict(request=request.id, handoff=hand.id, digest=record['digest'], launch=record['launch'],
                         boot=record['boot'], at=record['at'], until=record['until'])
    assert record['launch'] and all(record['launch'].values())


def test_a_hold_re_armed_with_the_same_ids_is_never_released_even_after_an_unreadable_pass(crew, monkeypatch):
    """A pass that cannot read the hold keeps the binding; if the hold is then re-armed (same request, handoff and
    digest, a new arming time and deadline), the binding is proved over and dropped, and the new hold is not
    released."""
    w = crew
    load = delivery_hold.load

    def unreadable():
        monkeypatch.setattr(delivery_hold, 'load', lambda *a, **k: (_ for _ in ()).throw(ShipError('synthetic')))
    refused_on_its_composer(w, monkeypatch, between=unreadable)
    monkeypatch.setattr(delivery_hold, 'load', load)
    assert held(w)['state'] == 'holding' and len(requested_start.load(w.runtime, w.seat.name)['releases']) == 1
    again = held(w)
    again['at'] = (post.now() + timedelta(seconds=1)).isoformat()
    again['until'] = (post.now() + delivery_hold.HOLD).isoformat()
    delivery_hold.save(w.runtime, w.seat.name, again)
    w.svc.requested_starts()
    assert held(w) == again and requested_start.load(w.runtime, w.seat.name)['releases'] == []


@pytest.mark.parametrize('case', ['refresh off', 'person'])
def test_a_seat_no_longer_eligible_keeps_its_hold_and_binding(crew, monkeypatch, case):
    """A seat that has become a person's, or whose refresh is off, between the decision and the release is not
    released for: its hold and its binding stay as they are, pass after pass."""
    w = crew

    def ineligible():
        if case == 'person':
            w.svc.ship.sessions['crew'] = Session('crew', 'Synthetic', human=True)
        else:
            w.seat.spec = replace(w.seat.spec, refresh=False)
    _, hand, _ = refused_on_its_composer(w, monkeypatch, between=ineligible)
    for _ in range(2):
        assert held(w)['state'] == 'holding'
        assert [entry['handoff'] for entry in requested_start.load(w.runtime, w.seat.name)['releases']] == [hand.id]
        w.svc.requested_starts()


def test_a_live_use_of_the_request_is_a_no_op_that_keeps_the_binding(crew, monkeypatch):
    """A use of the request other than a refused one (a start under way) is never released here, nor taken as proof
    that the binding is over: no lifecycle claim, the hold and the binding as they were."""
    w = crew

    def live():
        data = requested_start.load(w.runtime, w.seat.name)
        [entry] = data['releases']
        handoff_refresh._save(w.runtime, dict(version=1, seat=w.seat.name, order=entry['request'],
                                              handoff=entry['handoff'], phase='starting', at=post.now().isoformat(),
                                              why='requested', launch=None))
        no_claim(w, monkeypatch, 'no claim for a request with a live use')
    _, hand, _ = refused_on_its_composer(w, monkeypatch, between=live)
    assert held(w)['state'] == 'holding'
    assert [entry['handoff'] for entry in requested_start.load(w.runtime, w.seat.name)['releases']] == [hand.id]


@pytest.mark.parametrize('case', ['filed', 'duplicate', 'not ready'])
def test_no_hold_is_released_outside_a_proved_refusal(crew, case):
    """Negative controls: a filed act owns its hold; a refusal of an answer not proved (a second report) and a 'Not
    ready' bind nothing; the hold stays as it is."""
    w = crew
    request = asked(w)
    if case == 'not ready':
        w.source[0].call()
        posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
        posted(w, 'report', post.SHIP, handoff_refresh.NOT_READY, re=request.id)
        w.source[0].result()
    else:
        hand, _ = answered(w, request)
        if case == 'duplicate':
            posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: none open\nHanded on: none',
                   re=request.id)
    w.source[0].finish()
    w.svc.requested_starts()
    data = requested_start.load(w.runtime, w.seat.name)
    assert data.get('releases') in (None, [])
    assert held(w)['state'] == 'holding'
    assert data['decided']['outcome'] == {'filed': 'filed', 'duplicate': 'refused', 'not ready': 'not-ready'}[case]


def test_a_new_request_after_a_refused_one_is_decided_anew_and_the_old_notice_stays(crew, monkeypatch):
    w = crew
    first = asked(w)
    answered(w, first)
    w.source[0].finish()
    screen = w.seat.harness.screen
    monkeypatch.setattr(w.seat.harness, 'screen', lambda _: Screen('synthetic', 'typed', working=False))
    w.svc.requested_starts()
    [told] = to_ship(w)
    monkeypatch.setattr(w.seat.harness, 'screen', screen)
    launched = w.seat.launched()
    attempts = post.Attempts(w.runtime)  # the first request reached the seat, as it had in its own turn
    attempts.close(attempts.open(first, w.seat.name, launched.pane, launched.pid, launched.at), 'delivered')
    w.source[0].begin('Synthetic next request')
    second = asked(w)
    hand, report = answered(w, second)
    w.source[0].finish()
    w.svc.requested_starts()
    assert [item['order'] for item in filed(w)] == [second.id]
    assert to_ship(w) == [told], 'the earlier notice stands; the new request needed none'


def test_an_explicit_start_by_systems_first_leaves_nothing_to_file(crew):
    w = crew
    request = asked(w)
    hand, _ = answered(w, request)
    w.source[0].finish()
    handoff_refresh._save(w.runtime, dict(version=1, seat=w.seat.name, order=request.id, handoff=hand.id,
                                          phase='starting', at=AT.isoformat(), launch=None, why='asked'))
    w.svc.requested_starts()
    assert filed(w) == [] and not to_ship(w)


def test_the_act_refuses_what_it_was_not_filed_for(crew):
    w = crew
    request = asked(w)
    hand, report = answered(w, request)
    w.source[0].finish()
    w.svc.requested_starts()
    [path] = (w.runtime / 'requests').glob('*.json')
    bound = dict(act=path.stem, issuer='systems', report=report.id, handoff=hand.id,
                 launch=compaction.launch_key(w.seat))
    assert handoff_refresh._requested_problem(w.seat, w.store, request.id, bound) is None
    for key, value in (('act', 'synthetic-other-act'), ('issuer', 'desk'), ('report', 'rep-synthetic'),
                       ('handoff', 'ord-synthetic'), ('launch', dict(bound['launch'], pid=999))):
        assert handoff_refresh._requested_problem(w.seat, w.store, request.id, dict(bound, **{key: value})), key
    w.source[0].begin('Synthetic later work')  # a later turn before the commit
    w.source[0].finish()
    assert handoff_refresh._requested_problem(w.seat, w.store, request.id, bound) is not None
    # The act as the service dispatches it: its own queued request and a fresh filing time, so that it reaches the
    # requested route's own refusal (never the take-up window's) and its own filing is not taken for another's.
    w.svc.request_path, w.svc.request_metadata = path, {'created_at': post.now().isoformat()}
    assert handoff_refresh.act(w.svc, dict(seat=w.seat.name, order=request.id, why='requested', asker='systems',
                                           issuer='systems', report=report.id)).startswith('refused:')


def test_the_cli_offers_no_requested_reason():
    from quarterdeck import cli
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(['refresh', 'worker', 'ord-synthetic', '--why', 'requested'])
    assert parser.parse_args(['refresh', 'worker', 'ord-synthetic', '--why', 'asked']).why == 'asked'
