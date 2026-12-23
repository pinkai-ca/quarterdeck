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

from quarterdeck import delivery_wait, pending, pending_delivery, post, service, watch
from quarterdeck.door import PROVIDER_WAIT, TURN_FAILURE_HOLD, Door, Reading
from quarterdeck.service import Service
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

# -- why a delivery first waits, and how its wait ends, in the log (delivery_wait): through the walk ----------
# Fixed words and seconds only; every case checks the delivery itself goes on as before.

WAIT_EVENTS = ('delivery-wait', 'delivery-wait-end', 'delivery-wait-journal', 'delivery-wait-bound',
               'delivery-wait-error')


def lines(svc):
    if not svc.log_path.exists():
        return []
    return [row for line in svc.log_path.read_text().splitlines()
            if (row := json.loads(line))['event'] in WAIT_EVENTS]


def closed(monkeypatch, reason, clears='time', **fields):
    """The door reads closed with REASON while state['closed'] holds; then the real reading again."""
    original, state = Door.reading, {'closed': True}

    def reading(self, *args, **kwargs):
        if state['closed']:
            return Reading(False, reason, clears, **fields)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Door, 'reading', reading)
    return state


def journal(svc, seat):
    path = delivery_wait.path(svc.runtime, seat.name)
    return json.loads(path.read_text())['waits'] if path.exists() else {}


def private(rows, message):
    """No id, short id, text, subject or sender of the message in any new line."""
    text = json.dumps(rows)
    return all(part not in text for part in (message.id, message.short, message.body, message.sender))


def test_activity_unknown_logs_one_first_wait_and_a_later_actual_delivery_ends_it(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    state = closed(monkeypatch, 'current activity unknown')
    message = svc.store.new('order', 'desk', seat.name, 'a task that first waits')
    svc.deliveries()
    [first] = lines(svc)
    assert (first['event'], first['seat'], first['reason']) == ('delivery-wait', seat.name, 'activity unknown')
    assert isinstance(first['since_post'], int) and first['since_post'] >= 0
    assert set(first) == {'at', 'event', 'seat', 'reason', 'since_post'}
    assert live['pasted'] == 0 and not svc.attempts.for_message(message.id), 'no attempt while the door is closed'
    before = delivery_wait.path(svc.runtime, seat.name).read_bytes()
    svc.deliveries()
    assert len(lines(svc)) == 1, 'once per message'
    assert delivery_wait.path(svc.runtime, seat.name).read_bytes() == before, 'an unchanged wait writes nothing'
    state['closed'] = False
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1, 'the delivery goes on as before'
    assert len(lines(svc)) == 1, 'typed but not yet confirmed: no end'
    receipt(svc, seat, record, live)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'delivered'
    rows = lines(svc)
    assert [(row['event'], row.get('outcome')) for row in rows] == [('delivery-wait', None), ('delivery-wait-end', 'delivered')]
    assert set(rows[1]) == {'at', 'event', 'seat', 'outcome', 'since_post'}
    assert journal(svc, seat) == {} and private(rows, message)
    svc.deliveries()
    assert len(lines(svc)) == 2, 'an end is logged once'


def test_a_message_delivered_at_its_first_try_writes_nothing(setup):  # noqa: F811
    svc, seat, live, record = setup
    svc.store.new('order', 'desk', seat.name, 'a task typed at once')
    svc.deliveries()
    receipt(svc, seat, record, live)
    svc.deliveries()
    assert live['pasted'] == 1 and lines(svc) == [] and not delivery_wait.path(svc.runtime, seat.name).exists()


def test_a_withheld_attempt_is_no_end_and_the_wait_stays_active(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    state = closed(monkeypatch, 'text in the box', 'needs a human')
    message = svc.store.new('order', 'desk', seat.name, 'a task withheld after its wait')
    svc.deliveries()
    state['closed'] = False
    frame_hold(monkeypatch).append(True)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'withheld'
    assert [(row['event'], row.get('reason')) for row in lines(svc)] == [('delivery-wait', 'box not empty')]
    assert list(journal(svc, seat).values())[0][0] == 'box not empty', 'still active, under its first reason'


def test_a_withheld_first_attempt_is_itself_the_first_wait(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    frame_hold(monkeypatch).append(True)
    message = svc.store.new('order', 'desk', seat.name, 'a task withheld at its first try')
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'withheld'
    assert [(row['event'], row['reason']) for row in lines(svc)] == [('delivery-wait', 'withheld')]


def test_a_restarted_service_repeats_no_first_line_and_logs_the_end(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    state = closed(monkeypatch, 'current activity unknown')
    message = svc.store.new('order', 'desk', seat.name, 'a task across a restart')
    svc.deliveries()
    restarted = Service(svc.ship, svc.tmux)
    try:
        restarted.deliveries()
        assert len(lines(svc)) == 1, 'the journal survives the restart'
        state['closed'] = False
        restarted.deliveries()
        receipt(restarted, restarted.seat(seat.name), record, live)
        restarted.deliveries()
        assert [row['event'] for row in lines(svc)] == ['delivery-wait', 'delivery-wait-end']
        assert lines(svc)[1]['outcome'] == 'delivered' and restarted.attempts.latest()[message.id] == 'delivered'
    finally:
        restarted.ledger.close()


def test_an_unproved_launch_is_its_own_word(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    monkeypatch.setattr(pending_delivery, 'current_identity', lambda _seat: None)
    message = svc.store.new('order', 'desk', seat.name, 'a task with no proved launch')
    svc.deliveries()
    assert [(row['event'], row['reason']) for row in lines(svc)] == [('delivery-wait', 'identity unproved')]
    assert not svc.attempts.for_message(message.id)


def test_the_rest_of_a_batch_behind_a_closed_door_waits_on_that_reading(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    first = svc.store.new('order', 'desk', seat.name, 'the first task')
    second = svc.store.new('order', 'desk', seat.name, 'the second task')
    original, calls = Door.reading, []

    def reading(self, *args, **kwargs):  # open for the first message, then working: the second is never examined
        calls.append(True)
        return original(self, *args, **kwargs) if len(calls) == 1 else Reading(False, PROVIDER_WAIT, working=True)
    monkeypatch.setattr(Door, 'reading', reading)
    svc.deliveries()
    assert live['pasted'] == 1 and not svc.attempts.for_message(second.id)
    assert [(row['event'], row['reason']) for row in lines(svc)] == [('delivery-wait', 'working')]
    assert list(journal(svc, seat)) == [second.id] and first.id not in journal(svc, seat)


@pytest.mark.parametrize('name', ['bad-json', 'reason-list', 'deep-brackets'])
def test_a_journal_out_of_form_logs_nothing_keeps_the_file_and_the_delivery_completes(setup, monkeypatch, name):  # noqa: F811
    svc, seat, live, record = setup
    text = {'bad-json': '{not json',
            'reason-list': '{"version": 1, "waits": {"ord-synthetic-x": [["a"], "2031-01-01T00:00:00+00:00"]}}',
            'deep-brackets': '[' * 60000 + ']' * 60000}[name]  # below the byte limit: the decoder itself refuses it
    path = delivery_wait.path(svc.runtime, seat.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    state = closed(monkeypatch, 'current activity unknown')
    message = svc.store.new('order', 'desk', seat.name, 'a task beside a journal out of form')
    svc.deliveries()
    svc.deliveries()
    assert [row['event'] for row in lines(svc)] == ['delivery-wait-journal'], 'said once, never guessed'
    assert path.read_text() == text
    state['closed'] = False
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1, 'the seat was not skipped: its delivery goes on'
    receipt(svc, seat, record, live)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'delivered' and path.read_text() == text


def test_a_log_that_cannot_be_written_never_changes_the_delivery(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    state = closed(monkeypatch, 'current activity unknown')
    message = svc.store.new('order', 'desk', seat.name, 'a task whose wait cannot be logged')
    original = svc.log

    def log(event, **data):
        if event.startswith('delivery-wait'):
            raise OSError('synthetic log failure')
        return original(event, **data)
    monkeypatch.setattr(svc, 'log', log)
    svc.deliveries()
    state['closed'] = False
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1 and svc.attempts.for_message(message.id)
