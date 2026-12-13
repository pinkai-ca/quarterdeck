"""A sign of a kind the ship names, on a crew seat's screen the door cannot read: that one delivery is held, nothing is
typed, and a systems seat is woken at once by the same delivery pass; once Systems' act moves the seat back to working,
the delivery goes on as usual (law: one-door). Generated screens on a synthetic pane: no program runs.
"""

from dataclasses import replace

import pytest

from quarterdeck import post, unread_screen
from quarterdeck.door import Door
from quarterdeck.harness import capabilities
from quarterdeck.ship import SeatSpec, Session
from .test_door_unread_screen import MENU, READABLE, UNREADABLE, crew  # noqa: F401 -- a synthetic crew seat
from .test_pending_delivery import setup  # noqa: F401

SIGNS = [  # one generated sign of each kind the ship names, on the bottom rows of a screen with no box
    ('  Help improve the model with your chats? (Y/n)', 'data'),
    ('  How was this session?\n  1: Bad   2: Fine   3: Good', 'data'),
    ('  Upgrade to a paid plan to keep going', 'plan'),
    ('  Your subscription has ended', 'plan'),
    ('  Add a payment method', 'plan'),
    ('  Sign in to continue', 'sign-in'),
    ('  We have updated our terms of service. Review the new terms', 'terms'),
    ('  Rewind to an earlier message', 'undo'),
    ('  Delete this session?', 'undo'),
    ('  Restore the checkpoint', 'undo'),
]


@pytest.fixture
def systems(crew, tmp_path):
    """The crew seat, beside a systems seat that the door alarm wakes first."""
    svc, seat, live, record = crew
    svc.ship.seats['spock'] = SeatSpec('spock', 'bridge', 'systems', 'codex', ('test',), cwd=tmp_path)
    svc.systems_recipients = lambda _seat: ['spock']
    return svc, seat, live, record


def order(svc, seat, body='a generated order\nsecond line'):
    return svc.store.new('order', 'desk', seat.name, body)


def to_systems(svc):
    return [message for message in svc.store.all() if message.to == 'spock']


@pytest.mark.parametrize(('below', 'kind'), SIGNS, ids=[f'{kind}-{n}' for n, (_, kind) in enumerate(SIGNS)])
def test_each_named_sign_holds_its_delivery_wakes_systems_at_once_and_types_nothing(systems, below, kind):
    svc, seat, live, record = systems
    live['below'] = below + '\n'
    message = order(svc, seat)
    svc.deliveries()  # the one delivery pass: no tick passes between the hold and the wake
    assert live['pasted'] == live['submitted'] == 0, 'nothing typed into a named sign'
    reading = Door(seat).reading()
    assert not reading.open and reading.named_hold and reading.reason == unread_screen.held(kind)
    assert unread_screen.sign_of(reading.reason) == kind
    [alarm] = to_systems(svc)
    assert reading.reason in alarm.body and seat.name in alarm.body
    assert svc.attempts.undelivered(svc.store, seat.name)[0].id == message.id, 'that one delivery waits, unsent'
    svc.deliveries()
    assert len(to_systems(svc)) == 1 and live['pasted'] == 0, 'an unchanged hold is neither re-raised nor typed'


def test_a_list_with_no_safe_no_is_held_for_systems_like_a_named_sign(systems, monkeypatch):
    svc, seat, live, record = systems
    monkeypatch.setattr(capabilities, 'safe_no', lambda harness: None)  # a program with no measured safe no
    live['form'] = MENU + UNREADABLE
    order(svc, seat)
    svc.deliveries()
    reading = Door(seat).reading()
    assert reading.reason == unread_screen.held('choices') and live['pasted'] == 0
    assert len(to_systems(svc)) == 1


def test_an_upgrade_offer_in_a_list_is_a_named_sign_and_never_refused(systems):
    svc, seat, live, record = systems
    live['form'] = '  Generated question\n\n› 1. Upgrade and continue\n  2. Keep waiting\n' + UNREADABLE
    reading = Door(seat).reading()
    assert reading.reason == unread_screen.held('plan') and reading.clears == 'needs a human'


def test_systems_move_lets_the_held_delivery_through_at_once(systems):
    svc, seat, live, record = systems
    live['below'] = '  Sign in to continue\n'
    message = order(svc, seat)
    svc.deliveries()
    assert live['pasted'] == 0 and len(to_systems(svc)) == 1
    live['below'] = ''  # Systems' act has moved the seat back to working: a screen with no sign
    svc.screen_acted(seat, dict(act='a1', verb='press', choice='Not now', outcome='pressed'))
    assert list(svc.filed_recipients) == [seat.name], 'the seat waits first in the event queue, before any tick'
    svc.delivery_ready = True
    svc.drain_deliveries()
    assert live['pasted'] == live['submitted'] == 1, 'the delivery then goes on as usual, once'
    assert svc.attempts.latest()[message.id] == 'pending'


@pytest.mark.parametrize('outcome', ['refused', 'pressing', 'not pressed', None])
def test_an_act_that_did_not_press_or_type_retries_nothing(systems, outcome):
    svc, seat, live, record = systems
    svc.filed_recipients.clear()
    svc.screen_acted(seat, dict(act='a1', verb='press', outcome=outcome))
    svc.screen_acted('nobody', dict(act='a2', verb='press', outcome='pressed'))
    svc.screen_acted(seat, 'not an act')
    assert not svc.filed_recipients


def test_a_screen_still_showing_its_sign_after_the_act_holds_again_with_nothing_typed(systems):
    svc, seat, live, record = systems
    live['below'] = '  Your subscription has ended\n'
    order(svc, seat)
    svc.deliveries()
    svc.screen_acted(seat, dict(act='a1', verb='type', line='generated', outcome='typed'))
    svc.delivery_ready = True
    svc.drain_deliveries()
    assert live['pasted'] == live['submitted'] == 0 and len(to_systems(svc)) == 1


def test_a_readable_screen_and_ordinary_work_are_unaffected(systems):
    svc, seat, live, record = systems
    live.update(form=READABLE)  # a box the door reads, empty: the ordinary path
    reading = Door(seat).reading()
    assert reading.open and not reading.unread
    order(svc, seat)
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1 and not to_systems(svc)


def test_an_unread_screen_with_no_sign_is_typed_once_and_wakes_nobody(systems):
    svc, seat, live, record = systems
    order(svc, seat)
    svc.deliveries()
    # The record, not a sign, settles it from here: no hold for Systems is raised (the stand-in record never shows the
    # input, so its unconfirmed-delivery alarm may follow, as for any delivery).
    assert live['pasted'] == live['submitted'] == 1
    assert not any('held for Systems' in message.body for message in to_systems(svc))


@pytest.mark.parametrize('below', [below for below, _ in SIGNS[:1]] + ['', '  Sign in to continue'])
def test_a_person_s_session_is_never_typed_into_and_no_sign_is_read_for_it(systems, monkeypatch, below):
    svc, seat, live, record = systems
    monkeypatch.setitem(svc.ship.sessions, 'bridge', Session('bridge', 'Test', human=True))
    live['below'] = below + '\n' if below else ''
    reading = Door(seat).reading()
    assert not reading.open and not reading.unread and unread_screen.sign_of(reading.reason) is None
    assert Door(seat).deliver('qd > a generated order').result == 'withheld'
    assert live['pasted'] == live['submitted'] == 0


def test_a_frame_inside_the_start_bound_keeps_its_startup_reading(crew):
    svc, seat, live, record = crew
    launched = replace(seat.launched(), at=post.now().isoformat())
    launched.write(seat.trusted / 'launch.json')
    reading = Door(seat).reading()
    assert not reading.open and not reading.unread


def test_a_screen_its_reader_knows_and_holds_keeps_that_reading(crew, monkeypatch):
    svc, seat, live, record = crew
    named = 'a generated screen the reader knows'
    original = seat.harness.screen

    def known(text, *args, **kwargs):
        return replace(original(text, *args, **kwargs), unknown=named)
    monkeypatch.setattr(seat.harness, 'screen', known)
    assert Door(seat).reading().open, 'unread and unknown to the program: typed into'
    monkeypatch.setattr('quarterdeck.door.known_holds', lambda harness: frozenset((named,)))
    reading = Door(seat).reading()
    assert not reading.open and not reading.unread and named in reading.reason


def test_every_kind_has_one_fixed_reason_read_back_by_key():
    for kind in unread_screen.KINDS:
        assert unread_screen.sign_of(unread_screen.held(kind)) == kind
        assert unread_screen.sign_of(unread_screen.HELD_AFTER_PASTE.format(kind=unread_screen.KINDS[kind])) == kind
    assert unread_screen.sign_of('box not found on the screen') is None and unread_screen.sign_of(None) is None


def test_known_holds_name_screens_their_readers_draw():
    from quarterdeck.harness import grok_screen, muse_screen, opencode
    import inspect
    for harness, module in (('grok', grok_screen), ('muse', muse_screen), ('opencode', opencode)):
        source = inspect.getsource(module)
        for name in capabilities.known_holds(harness):
            assert repr(name) in source or f'"{name}"' in source or any(
                getattr(module, attr) == name for attr in dir(module) if attr.isupper()), (harness, name)


def test_end_to_end_a_named_sign_holds_systems_presses_through_the_guard_and_the_same_message_is_delivered(
        systems, monkeypatch):
    """One message, end to end, through the real joins; only the pane, the program's record and the clock's waits
    are stand-ins: the door holds it at a named sign with nothing typed, the same delivery pass wakes Systems, Systems'
    qd press goes through acts' authority and guard and is recorded before its key, acts calls Service.screen_acted,
    and the event queue's drain delivers that same message, confirmed by the record (law: one-door)."""
    from quarterdeck import acts, pending
    from .test_pending_delivery import input_row
    svc, seat, live, record = systems
    monkeypatch.setattr('time.sleep', lambda seconds: None)
    monkeypatch.setattr('quarterdeck.door.ANSWER_SECONDS', 0.5)
    svc.ship.seats['captain'] = SeatSpec('captain', 'bridge', 'captain', 'codex', ('test',), cwd=seat.spec.cwd)
    offer = '  Upgrade to a paid plan to keep going\n\n› 1. Not now\n  2. Upgrade\n'
    live['form'] = offer + UNREADABLE
    message = order(svc, seat, body='qd > a generated order for the end-to-end test')
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 0, 'held at the named sign: nothing typed'
    reason = Door(seat).reading().reason
    assert unread_screen.sign_of(reason) == 'plan'
    [alarm] = to_systems(svc)
    assert reason in alarm.body, 'Systems woken by the same delivery pass'

    pressed = []
    typed_keys = svc.tmux.keys

    def keys(pane, *sent):
        if sent == ('Enter',):
            return typed_keys(pane, *sent)
        pressed.append(sent)
        live['form'] = UNREADABLE  # the program closes its offer on the refusal: no sign is left
    svc.tmux.keys = keys
    svc.filed_recipients.clear()
    refused = acts.press(svc, seat, '2. Upgrade', 'spock')  # the real guard: a choice that spends money is refused
    assert refused.startswith('refused') and pressed == [] and not svc.filed_recipients, refused
    assert acts.press(svc, seat, '1. Not now', 'worker').startswith('refused'), 'only a systems seat acts'
    assert pressed == [] and live['pasted'] == 0
    reply = acts.press(svc, seat, '1. Not now', 'spock')  # the real authority and guard
    assert pressed == [('1',)] and 'pressed' in reply, reply
    assert acts.last(seat)['outcome'] == 'pressed', 'recorded before the key, its outcome after'
    assert list(svc.filed_recipients) == [seat.name], 'acts called Service.screen_acted'

    svc.delivery_ready = True
    svc.drain_deliveries()
    assert live['pasted'] == live['submitted'] == 1, 'the same delivery goes on, typed once'
    assert svc.attempts.latest()[message.id] == 'pending' and pending.active(seat)
    input_row(record, post.typed([message]), post.now())  # the program's record shows the very message
    assert pending.one_look(svc, seat) == [f'{message.short} to worker: delivered (the record shows it)']
    assert svc.attempts.latest()[message.id] == 'delivered', 'confirmed by the record'
    assert live['pasted'] == 1, 'never typed again'
