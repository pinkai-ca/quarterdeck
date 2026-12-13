"""A list of choices the door refused with its safe 'no' is refused once on that list in a launch, across every retry,
every message and a restart of the service: a list that ignores the key is held with the fixed reason for 'choices' and
a systems seat is woken in the same delivery pass, and the key is never pressed again for it (law: one-door). A list
that clears delivers as before; another list, or the same list in a new launch, is refused once afresh. What is
remembered is a digest of the list's rows, never the screen's text. Generated screens on a synthetic pane.
"""

import json
from datetime import timedelta

import pytest

from quarterdeck import acts, post, unread_screen
from quarterdeck.door import REFUSED_NOTE, Door
from quarterdeck.ship import SeatSpec
from .test_door_unread_screen import MENU, READABLE, UNREADABLE, crew  # noqa: F401 -- a synthetic crew seat
from .test_pending_delivery import setup  # noqa: F401

HELD = unread_screen.held('choices')
OTHER = '  Another generated question\n\n› 1. Go on with the first\n  2. Go on with the second\n'


@pytest.fixture
def stubborn(crew, tmp_path, monkeypatch):
    """A crew seat on a list whose safe 'no' does nothing, beside a systems seat the door alarm wakes first."""
    svc, seat, live, record = crew
    monkeypatch.setattr(unread_screen, 'REFUSE_CHOICE_LISTS', True)
    monkeypatch.setattr(Door, 'escape_wait', lambda self: 0)
    svc.ship.seats['spock'] = SeatSpec('spock', 'bridge', 'systems', 'codex', ('test',), cwd=tmp_path)
    svc.systems_recipients = lambda _seat: ['spock']
    live.update(form=MENU + UNREADABLE, pressed=[], clears=False)

    def keys(pane, *pressed):
        live['pressed'].append(pressed)
        if pressed == ('Escape',):
            if live['clears']:
                live['form'] = READABLE
        else:
            live['submitted'] += 1
    svc.tmux.keys = keys
    return svc, seat, live, record


def order(svc, seat, body='a generated order\nsecond line'):
    return svc.store.new('order', 'desk', seat.name, body)


def to_systems(svc):
    return [message for message in svc.store.all() if message.to == 'spock']


def escapes(live):
    return live['pressed'].count(('Escape',))


def tick(svc):
    """Every later pass, as a tick or a restarted service gives it: nothing remembered in the process."""
    svc.withheld.clear()
    svc.deliveries()


def relaunch(seat, minutes=5):
    launched = json.loads((seat.trusted / 'launch.json').read_text())
    launched['at'] = (post.now() - timedelta(minutes=minutes)).isoformat()
    (seat.trusted / 'launch.json').write_text(json.dumps(launched))


def test_a_list_that_ignores_escape_gets_one_press_then_a_hold_and_a_systems_wake_in_the_same_pass(stubborn):
    svc, seat, live, record = stubborn  # law: one-door
    message = order(svc, seat)
    svc.deliveries()  # the one pass: the press, the hold and the wake
    assert escapes(live) == 1 and live['pasted'] == live['submitted'] == 0
    reading = Door(seat).reading()
    assert not reading.open and reading.named_hold and reading.reason == HELD
    assert unread_screen.sign_of(reading.reason) == 'choices'
    [alarm] = to_systems(svc)
    assert HELD in alarm.body and seat.name in alarm.body
    assert acts.last(seat)['verb'] == 'refuse-choices' and acts.last(seat)['outcome'] == 'pressed'
    for _ in range(3):
        tick(svc)
    assert escapes(live) == 1, 'never pressed again on later ticks'
    assert live['pasted'] == 0 and len(to_systems(svc)) == 1, 'held, nothing typed, the unchanged alarm not raised twice'
    assert svc.attempts.undelivered(svc.store, seat.name)[0].id == message.id, 'that one delivery waits, unsent'


def test_the_held_delivery_records_the_fixed_reason_for_choices_on_its_first_and_later_tries(stubborn):
    svc, seat, live, record = stubborn
    message = order(svc, seat)
    first = svc.deliver(seat, [message])
    assert escapes(live) == 1 and HELD in first and 'refused a list of choices' not in first
    svc.withheld.clear()
    later = svc.deliver(seat, [message])
    assert escapes(live) == 1 and HELD in later and live['pasted'] == 0


def test_a_restarted_service_reads_the_remembered_refusal_and_presses_nothing(stubborn):
    svc, seat, live, record = stubborn
    order(svc, seat)
    svc.deliveries()
    assert escapes(live) == 1
    svc.withheld.clear()
    svc.told.clear()
    svc.__dict__.pop('batch_tried', None)
    for _ in range(2):
        svc.deliveries()
    assert escapes(live) == 1 and live['pasted'] == 0
    assert Door(seat).reading().reason == HELD


def test_a_list_that_clears_delivers_as_before_and_is_forgotten(stubborn):
    svc, seat, live, record = stubborn
    live['clears'] = True
    message = order(svc, seat)
    svc.deliveries()
    assert escapes(live) == 1 and live['pasted'] == live['submitted'] == 1
    assert svc.attempts.latest()[message.id] == 'pending'
    assert json.loads((seat.trusted / REFUSED_NOTE).read_text()) == []
    assert to_systems(svc) == []
    # The same list later is refused afresh: a refusal that worked is not remembered.
    live.update(form=MENU + UNREADABLE)
    door = Door(seat)
    assert door.refusal_of(door.screen(), seat.launched()) is None and door.refusable(door.screen()) == 'Escape'


def test_a_new_list_later_is_refused_once_afresh(stubborn):
    svc, seat, live, record = stubborn
    order(svc, seat)
    svc.deliveries()
    assert escapes(live) == 1 and len(to_systems(svc)) == 1
    live['form'] = OTHER + UNREADABLE  # Systems or the program moved the seat to another list, which ignores it too
    tick(svc)
    assert escapes(live) == 2, 'the new list gets its one press'
    assert Door(seat).reading().reason == HELD
    tick(svc)
    tick(svc)
    assert escapes(live) == 2 and live['pasted'] == 0
    live['form'] = MENU + UNREADABLE  # the first list again, in the same launch: already refused for this message
    tick(svc)
    assert escapes(live) == 2


def test_a_selection_marker_that_moves_is_the_same_list():
    moved = MENU.replace('› 1.', '  1.').replace('  2. Keep', '› 2. Keep')
    assert unread_screen.list_mark('codex', MENU + UNREADABLE) == unread_screen.list_mark('codex', moved + UNREADABLE)
    assert unread_screen.list_mark('codex', MENU + UNREADABLE) != unread_screen.list_mark('codex', OTHER + UNREADABLE)
    assert unread_screen.list_mark('codex', MENU) != unread_screen.list_mark('claude', MENU), 'per program'
    assert unread_screen.list_mark('codex', READABLE) is None and unread_screen.list_mark('codex', None) is None


def test_the_same_list_in_a_new_launch_is_refused_once_afresh(stubborn):
    svc, seat, live, record = stubborn
    order(svc, seat)
    svc.deliveries()
    assert escapes(live) == 1
    relaunch(seat)  # a new launch of the program: its screens are its own
    tick(svc)
    assert escapes(live) == 2
    tick(svc)
    assert escapes(live) == 2
    kept = json.loads((seat.trusted / REFUSED_NOTE).read_text())
    assert len(kept) == 1, "only the launch's own refusals are kept"


def test_another_message_on_the_list_that_ignored_its_refusal_is_held_and_presses_nothing(stubborn):
    svc, seat, live, record = stubborn
    first = order(svc, seat)
    svc.deliveries()
    assert escapes(live) == 1
    second = order(svc, seat, 'a second generated order')
    for _ in range(2):  # the service tries the first message first; the second's own tries, directly
        svc.withheld.clear()
        assert HELD in svc.deliver(seat, [second])
        tick(svc)
    assert escapes(live) == 1, 'one press on that list in this launch, whatever the message'
    assert len(to_systems(svc)) == 1, 'the one standing alarm'
    waiting = [m.id for m in svc.attempts.undelivered(svc.store, seat.name)]
    assert first.id in waiting and second.id in waiting and live['pasted'] == 0
    [mark] = json.loads((seat.trusted / REFUSED_NOTE).read_text())
    assert mark['message'] == first.id, 'the message whose delivery pressed it'


def test_the_memory_keeps_no_screen_text(stubborn):
    svc, seat, live, record = stubborn
    order(svc, seat)
    svc.deliveries()
    text = (seat.trusted / REFUSED_NOTE).read_text()
    [item] = json.loads(text)
    assert set(item) == {'message', 'list', 'launch', 'act'}
    assert len(item['list']) == 64 and int(item['list'], 16) >= 0
    for row in ('Continue as before', 'Keep waiting', 'Generated question', 'continue as before'):
        assert row not in text
    assert item['act'] == acts.last(seat)['act']


def test_a_refusal_that_cannot_be_remembered_is_not_pressed(stubborn, monkeypatch):
    svc, seat, live, record = stubborn

    def fail(*a, **k):
        raise OSError('generated write failure')
    monkeypatch.setattr(Door, 'remember_refusal', fail)
    order(svc, seat)
    svc.deliveries()
    assert escapes(live) == 0 and live['pasted'] == 0
    assert acts.last(seat)['outcome'] == 'not pressed'


def test_a_crash_after_the_memory_and_before_the_key_holds_for_systems(stubborn):
    svc, seat, live, record = stubborn
    message = order(svc, seat)
    door = Door(seat)
    door.proof = type('Proof', (), {'data': {'message': message.id}})()
    door.screen()
    door.remember_refusal(door.screen(), seat.launched(), 'generated-act')  # remembered, then the service died
    svc.deliveries()
    assert escapes(live) == 0, 'an unknown outcome is never pressed again'
    assert Door(seat).reading().reason == HELD and len(to_systems(svc)) == 1


def test_systems_move_after_the_hold_delivers_the_same_message_once(stubborn):
    svc, seat, live, record = stubborn
    message = order(svc, seat)
    svc.deliveries()
    assert escapes(live) == 1 and len(to_systems(svc)) == 1
    live['form'] = READABLE  # Systems' act has moved the seat back to working
    svc.screen_acted(seat, dict(act='a1', verb='press', choice='Not now', outcome='pressed'))
    svc.delivery_ready = True
    svc.drain_deliveries()
    assert live['pasted'] == live['submitted'] == 1 and escapes(live) == 1
    assert svc.attempts.latest()[message.id] == 'pending'


def test_a_person_s_session_is_never_refused_or_remembered(stubborn, monkeypatch):
    svc, seat, live, record = stubborn
    from quarterdeck.ship import Session
    monkeypatch.setitem(svc.ship.sessions, 'bridge', Session('bridge', 'Test', human=True))
    assert Door(svc.seat(seat.name)).deliver('qd > a generated order').result == 'withheld'
    assert escapes(live) == 0 and live['pasted'] == 0
    assert not (seat.trusted / REFUSED_NOTE).exists()


def test_the_laws_document_names_the_six_kinds_in_their_own_words():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[2] / 'docs' / 'LAWS.md').read_text()
    assert 'one of six, in the fixed words of `unread_screen.KINDS`' in text and 'one of three' not in text
    for words in unread_screen.KINDS.values():
        assert words in text, words
