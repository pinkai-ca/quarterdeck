"""A message withheld on a turn failure recorded after the door's first reading is tried again when that hold clears.

The service reads the door (Service._deliver_current, Door.reading) before it opens an attempt; a turn failure
recorded between that reading and the door's own check (Door._deliver, turn_failure.obstruction) withholds the
message there. That hold can clear with the screen unchanged, and a redraw does not clear it, so the withholding is
remembered by the hold the door named (Delivery.hold), never by a frame or by its words, and its retry reads the
hold itself (Service._due): still in force, nothing is tried or typed, whatever the screen; cleared, it is delivered
once through the ordinary door. Synthetic: a stand-in pane and a Codex record written by the test; no program runs.
"""

from datetime import timedelta
import json

import pytest

from quarterdeck import pending, post, service, watch
from quarterdeck.door import TURN_FAILURE_HOLD, Door, Reading
from .test_pending_delivery import input_row, setup  # noqa: F401  (the delivering pane and record)


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

FAILURE = {'message': 'Synthetic transient trouble.', 'codex_error_info': 'internal_server_error'}


def turn(record, error=None):
    """One whole recorded turn that takes no input: with an error, the seat's latest turn failed (while an order is
    open to it, its door holds); without one, a later normal turn, which ends that hold."""
    turn_id = f'synthetic-hold-turn-{record.stat().st_size}'
    started = post.now()
    end = {'type': 'task_complete', 'turn_id': turn_id, 'last_agent_message': None if error else 'Synthetic done.'}
    if error is not None:
        end['error'] = error
    with record.open('a') as stream:
        for at, payload in ((started, {'type': 'task_started', 'turn_id': turn_id}),
                            (started + timedelta(milliseconds=1), end)):
            stream.write(json.dumps({'type': 'event_msg', 'timestamp': at.isoformat(), 'payload': payload}) + '\n')


def late_failure(monkeypatch, record):
    """Arm to record a failed turn as Door.deliver is entered: after the service's first reading of the door, before
    the door's own check. Each arming fires once."""
    original, armed = Door.deliver, []

    def deliver(self, *args, **kwargs):
        if armed:
            armed.pop()
            turn(record, FAILURE)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Door, 'deliver', deliver)
    return armed


def frame_hold(monkeypatch):
    """Arm to have the door's frame reading inside a delivery (Door.initial_obstruction, which Door.reading does not
    call) withhold once: an ordinary withholding decided on the frame it read."""
    original, armed = Door.initial_obstruction, []

    def initial_obstruction(self, screen):
        if armed:
            armed.pop()
            return Reading(False, 'a synthetic frame-decided hold', 'time')
        return original(self, screen)
    monkeypatch.setattr(Door, 'initial_obstruction', initial_obstruction)
    return armed


def redraw(svc):
    """The stand-in pane draws one new frame, which it then keeps showing: its working timer moves on a second, and
    nothing else changes."""
    tmux = svc.tmux
    capture = tmux.__dict__.setdefault('synthetic_capture', tmux.capture)
    seconds = tmux.synthetic_seconds = getattr(tmux, 'synthetic_seconds', 1) + 1
    tmux.capture = lambda *a, **k: capture(*a, **k).replace('(1s', f'({seconds}s')


def receipt(svc, seat, record, live):
    proof = pending.active(seat)[0]
    input_row(record, proof.data['payload'], post.now())
    svc.reconcile()
    live['box'] = ''


def tries(svc, message):
    return len(svc.attempts.for_message(message.id))


def test_a_late_turn_failure_holds_and_its_clearance_delivers_once_with_the_screen_unchanged(setup, monkeypatch):
    svc, seat, live, record = setup
    armed = late_failure(monkeypatch, record)
    message = svc.store.new('order', 'desk', seat.name, 'a task a later turn failure holds')
    armed.append(True)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'withheld' and live['pasted'] == 0
    assert 'provider error' in svc.attempts.for_message(message.id)[-1].detail, 'withheld by the door on the failure'
    for _ in range(3):
        svc.deliveries()
    assert tries(svc, message) == 1 and live['pasted'] == 0, 'the hold in force: no attempt, nothing typed'
    facts = watch.facts(svc.ship, svc.tmux, walls=[], login=[])
    assert facts.waiting == 1 and '1 waiting' in facts.line(), 'the waiting message is in the headline'
    turn(record)  # a later normal turn: the hold clears, and the screen stays as it was
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1, 'a cleared hold was not tried again with the screen unchanged'
    assert tries(svc, message) == 2
    receipt(svc, seat, record, live)
    for _ in range(2):
        svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'delivered'
    assert live['pasted'] == live['submitted'] == 1 and tries(svc, message) == 2, 'no duplicate after its receipt'
    assert watch.facts(svc.ship, svc.tmux, walls=[], login=[]).waiting == 0, 'gone from the headline'


def test_a_hold_still_in_force_is_not_tried_after_a_redraw_or_on_an_unread_frame(setup, monkeypatch):
    svc, seat, live, record = setup
    armed = late_failure(monkeypatch, record)
    message = svc.store.new('order', 'desk', seat.name, 'a task held across redraws')
    armed.append(True)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'withheld'
    redraw(svc)
    assert not svc._due(message, seat), 'a redraw does not make a message held on a turn failure due'
    for _ in range(2):
        svc.deliveries()
    assert tries(svc, message) == 1 and live['pasted'] == 0
    with monkeypatch.context() as scoped:
        def unread(self, *args, **kwargs):
            raise AssertionError('the screen is not read while the named hold is in force')
        scoped.setattr(Door, 'screen', unread)
        assert not svc._due(message, seat), 'the hold is read first, whatever the screen'
    assert svc.withheld[(message.id, seat.name)] == service.TURN_FAILURE_WITHHELD
    turn(record)
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1 and tries(svc, message) == 2


def test_a_second_withholding_replaces_the_first_either_way(setup, monkeypatch):
    svc, seat, live, record = setup
    failure, frame = late_failure(monkeypatch, record), frame_hold(monkeypatch)
    message = svc.store.new('order', 'desk', seat.name, 'a task withheld twice over')
    key = message.id, seat.name
    frame.append(True)
    svc.deliveries()  # an ordinary frame-decided withholding first: it waits for a change on the screen
    assert svc.attempts.latest()[message.id] == 'withheld' and isinstance(svc.withheld[key], str)
    svc.deliveries()
    assert tries(svc, message) == 1, 'the same frame: not tried again'
    redraw(svc)
    failure.append(True)
    svc.deliveries()  # the redraw makes it due, and a turn failure recorded after the first reading withholds it
    assert tries(svc, message) == 2 and svc.withheld[key] == service.TURN_FAILURE_WITHHELD and live['pasted'] == 0
    redraw(svc)
    svc.deliveries()
    assert tries(svc, message) == 2, 'the hold now governs: a redraw does not retry it'
    turn(record)
    frame.append(True)
    svc.deliveries()  # cleared: due through the ordinary door, which withholds it on its frame this time
    assert tries(svc, message) == 3 and isinstance(svc.withheld[key], str) and live['pasted'] == 0
    svc.deliveries()
    assert tries(svc, message) == 3, 'an ordinary withholding again waits for its screen to change'
    redraw(svc)
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1 and tries(svc, message) == 4
    receipt(svc, seat, record, live)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'delivered' and live['pasted'] == 1 and tries(svc, message) == 4


def test_only_the_doors_turn_failure_decision_names_a_hold(setup):
    svc, seat, live, record = setup
    bad = svc.store.new('order', 'desk', seat.name, 'bad \x1b terminal control')
    svc.deliver(seat, [bad])  # an unsupported payload: decided before any frame, remembered by a frame as before
    assert svc.attempts.latest()[bad.id] == 'withheld' and isinstance(svc.withheld[(bad.id, seat.name)], str)
    turn(record, FAILURE)  # recorded while an order is open to the seat: the door holds
    held = Door(seat).deliver(post.typed([svc.store.new('order', 'desk', seat.name, 'a later invented message')]))
    assert held.result == 'withheld' and held.hold == TURN_FAILURE_HOLD and 'provider error' in held.detail
    assert Door(seat).reading().reason == held.detail, 'the same obstruction the first reading shows'
