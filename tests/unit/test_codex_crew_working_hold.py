"""The door types nothing into the crew's plain 0.180.0 composer while it works.

How that composer takes typed input during a turn is not measured (the hint under its box names a queue key of its
own), and a delivery typed into it once stayed in the box. So one policy of its program decides for that release
(capabilities.crew_working_hold): a plain screen (type Screen, never a FramedScreen) whose working sign is positively
seen is not treated as queueing, whether its box was read by the plain crew reader, read by the adapter's own plain
reading, or not read at all. The door's existing 'working, program does not queue' holds then decide, for time: at the
admission reading and the final reading before the paste, on every route (ordinary, fast, now), and before the submit
key where a turn begins after a paste. The delivery stays open and the service retries it on its tick; once the turn
has ended it is typed and submitted once. Named holds come first; an unknown activity keeps its policy; the idle plain
composer, the framed composer, a person's session, hands, other releases and other programs are unchanged.
Generated layouts on test_codex_crew_composer's stand-in pane.
"""

from dataclasses import replace
import json

import pytest

from quarterdeck import post
from quarterdeck.door import Door
from quarterdeck.harness import capabilities
from quarterdeck.harness.codex import FramedScreen
from quarterdeck.harness.codex_screen_forms import crew_working_holds
from quarterdeck.harness.types import Screen

from .test_codex_crew_composer import FOLDED, INLINE, STATUS, drafted, held, plain, setup  # noqa: F401
from .test_door_unseen_activity import open_turn, row
from .test_pending_delivery import input_row

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

UNREAD_MISS = {69: STATUS.replace('high', 'low').ljust(318)}  # a status row out of the measured form: no plain reading
# The adapter's own plain reading of an empty box beside a task header (test_codex_occupied_composer's form): a plain
# Screen, box '' and working True, which the crew reader never sees, since its box was read.
RAW_WORKING = '\n'.join(['• earlier', '• Planning the change (42m 28s • esc to interrupt)', '', '',
                         '› Ask Codex to do anything', '', '  GPT-6.3-Astra max · ~/work/project',
                         '  ← for agents · ? for shortcuts']) + '\n'


def closed_for_time(d, shown):
    """D's reading of the SHOWN screen it captured itself: an unread admission needs that Door's own captured pane."""
    reading = d.reading(shown)
    assert not reading.open and reading.reason == 'working, program does not queue' and reading.clears == 'time', \
        str(reading)
    assert not reading.unread, str(reading)
    return reading


def working(seat, live, record, changes=None):
    """The composer works in an open turn: one Door and the screen it captured."""
    live.update(active=True, status=67, changes=dict(changes or {}))
    open_turn(record)
    d = Door(seat)
    return d, d.screen()


@pytest.mark.parametrize('speed', [None, 'fast', 'now'])
@pytest.mark.parametrize('payload', [INLINE, FOLDED])
def test_the_read_working_composer_holds_before_any_paste_on_every_route(plain, speed, payload):
    svc, seat, live, record = plain
    d, shown = working(seat, live, record)
    assert type(shown) is Screen and shown.working is True and shown.box == ''
    closed_for_time(d, shown)
    held(seat, live, payload, speed=speed)


@pytest.mark.parametrize('speed', [None, 'fast', 'now'])
def test_the_adapter_s_own_plain_working_reading_holds_too(plain, speed):
    svc, seat, live, record = plain
    open_turn(record)
    svc.tmux.capture = lambda *args, **kwargs: RAW_WORKING
    d = Door(seat)
    shown = d.screen()
    assert type(shown) is Screen and shown.box == '' and shown.working is True, 'read by the adapter, not the crew reader'
    closed_for_time(d, shown)
    held(seat, live, INLINE, speed=speed)


@pytest.mark.parametrize('speed', [None, 'fast', 'now'])
def test_an_unread_working_screen_holds_for_time_at_admission(plain, speed):
    svc, seat, live, record = plain
    d, shown = working(seat, live, record, UNREAD_MISS)
    assert shown.box is None and shown.working is True, 'an unread box with a positive working sign'
    closed_for_time(d, shown)
    held(seat, live, INLINE, speed=speed)


@pytest.mark.parametrize('form', ['read', 'unread', 'raw'])
def test_a_turn_beginning_just_before_the_paste_holds_at_the_final_reading(plain, form):
    """Idle and readable at admission; at the final reading before the paste the composer works."""
    svc, seat, live, record = plain

    def begin():
        live.update(active=True, status=67, changes=dict(UNREAD_MISS) if form == 'unread' else {})
        open_turn(record)
        if form == 'raw':
            svc.tmux.capture = lambda *args, **kwargs: RAW_WORKING
    live['during'] = begin  # after the admission capture, before the final one
    held(seat, live, INLINE)


def test_a_turn_beginning_after_the_paste_gets_no_submit_key(plain):
    svc, seat, live, record = plain
    live['after'] = lambda frame: frame.update(active=True, status=67)
    delivery = Door(seat).deliver(INLINE, confirm=False)
    assert live['pasted'] == 1 and live['submitted'] == 0, str(delivery)
    assert 'working, program does not queue; no submit key sent' in str(delivery)


def test_the_service_keeps_it_open_and_delivers_it_once_after_the_turn(plain):
    """The service's own whole message (head, body and reply line) on the generated layout. The turn holds its own
    input, as every turn the record proves: the resting composer after it reads at rest only where the last input
    lies inside the last timed completion (Door.closed_quiet(latest=True), idle.check); a turn without one leaves the
    rest unproved, and the draft after the paste would be read with its activity unknown, never submitted."""
    svc, seat, live, record = plain
    working(seat, live, record)
    input_row(record, 'a generated input of this turn', post.now())
    message = svc.store.new('order', 'generated', seat.name, 'first line\nsecond line')
    first = svc.deliver(seat, [message])
    assert live['pasted'] == live['submitted'] == 0 and svc.store.is_open(message), f'held while it works: {first}'
    assert 'working, program does not queue' in first, first
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_complete'}, post.now()))
    live.update(active=False, status=63)
    retry = svc.deliver(seat, [message])  # the tick's retry
    assert live['pasted'] == live['submitted'] == 1, f'typed and submitted once after the turn: {retry}; box {live["box"]!r}'


def test_a_named_hold_still_comes_first_on_an_unread_working_screen(plain, monkeypatch):
    from quarterdeck import unread_screen
    svc, seat, live, record = plain
    d, shown = working(seat, live, record, UNREAD_MISS)
    assert shown.box is None and shown.working is True, 'an unread box with a positive working sign'
    monkeypatch.setattr(unread_screen, 'sign', lambda harness, text: 'sign-in')
    reading = d.reading(shown)
    assert not reading.open and reading.named_hold and reading.clears == 'needs a human', str(reading)


def test_the_idle_plain_composer_is_unchanged(plain):
    svc, seat, live, record = plain
    d = Door(seat)
    assert type(d.screen()) is Screen and d.deliver(INLINE, confirm=False).result == 'typed'
    assert live['pasted'] == live['submitted'] == 1


def test_the_working_draft_is_still_read_as_before(plain):
    svc, seat, live, record = plain
    working(seat, live, record)
    assert seat.harness.box(INLINE).matches(drafted(seat, live, INLINE).box, 315)


def test_another_release_keeps_its_readings(plain):
    svc, seat, live, record = plain
    file = seat.trusted / 'launch.json'
    file.write_text(json.dumps(dict(json.loads(file.read_text()), version='0.177.1')))
    open_turn(record)
    svc.tmux.capture = lambda *args, **kwargs: RAW_WORKING
    shown = Door(seat).screen()
    assert shown.working is True and Door(seat).queues_while_working(shown), 'other releases queue as before'


def test_the_policy_is_the_plain_screen_of_that_release_alone(plain, monkeypatch):
    svc, seat, live, record = plain
    plain_working = Screen('generated', box='', working=True)
    unread_working = Screen('generated', box=None, working=True)
    framed_working = FramedScreen('generated', box='', working=True, frame_width=318, shown_model='generated')
    unknown = Screen('generated', box='')  # working None: an unknown activity keeps its policy
    assert crew_working_holds(plain_working, '0.180.0') and crew_working_holds(unread_working, '0.180.0')
    assert not crew_working_holds(framed_working, '0.180.0') and not crew_working_holds(unknown, '0.180.0')
    assert not crew_working_holds(plain_working, '0.177.1') and not crew_working_holds(plain_working, '0.178.0')
    d = Door(seat)
    assert not d.queues_while_working(plain_working) and not d.queues_while_working(unread_working)
    assert d.queues_while_working(framed_working) and d.queues_while_working(unknown)
    monkeypatch.setattr(Door, 'witnessing', lambda self: False)  # a person's session or a waking line
    assert Door(seat).queues_while_working(plain_working)


def test_a_hand_keeps_the_adapter_s_answer(plain, monkeypatch):
    svc, seat, live, record = plain
    monkeypatch.setattr(seat, 'spec', replace(seat.spec, role='hand'))
    assert Door(seat).queues_while_working(Screen('generated', box='', working=True))


@pytest.mark.parametrize('harness, version', [('codex', '0.177.1'), ('codex', '0.178.0'), ('claude', '0.180.0'),
                                              ('pi', '0.180.0'), ('opencode', '0.180.0'), ('grok', '0.180.0')])
def test_no_other_program_or_release_holds(harness, version):
    working_screen = Screen('generated', box='', working=True)
    assert not capabilities.crew_working_hold(harness, version, working_screen)
    assert capabilities.crew_working_hold('codex', '0.180.0', working_screen)


@pytest.mark.parametrize('queues', [True, False])
@pytest.mark.parametrize('activity', [False, None])
def test_an_unread_screen_not_seen_working_keeps_the_previous_admission(plain, monkeypatch, activity, queues):
    """Only a positive working sign reaches the crew policy at the unread admission. An unread screen whose working is
    False (forced here) or unknown is admitted as before where the adapter queues; where the adapter itself answers
    that it does not queue (a program like Muse or the fake), a screen seen not working is admitted as before and an
    unknown one keeps that adapter's own hold. No new time hold either way."""
    from quarterdeck import door as doormod, unread_screen
    from quarterdeck.door import UNREAD, Reading
    svc, seat, live, record = plain
    screen = Screen('generated', box=None)
    object.__setattr__(screen, 'working', activity)
    monkeypatch.setattr(Door, 'past_start_bound', lambda self: True)
    monkeypatch.setattr(Door, 'pane_obstruction', lambda self: None)
    monkeypatch.setattr(Door, 'pane_diagnostic', lambda self, screen: ('', ''))
    monkeypatch.setattr(unread_screen, 'sign', lambda harness, text: None)
    monkeypatch.setattr(type(seat.harness), 'queues_while_working', lambda self, spec: queues)
    d = Door(seat)
    d.captured_pane = replace(live['pane'], dead=False, in_mode=False)
    admitted = d.unread_admission(screen, Reading(False, doormod.UNREAD_REASONS[0], 'time'))
    if queues or activity is False:
        assert admitted.open and admitted.reason == UNREAD and admitted.unread
    else:
        assert not admitted.open and admitted.clears == 'needs a human', 'the adapter\'s own hold, unchanged'
