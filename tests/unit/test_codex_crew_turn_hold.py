"""The door reads the crew's 0.180.0 record before every screen layout.

One frame can miss the working sign while a turn runs, and a delivery pasted on such a frame was left in the box. So
for every screen of that release (capabilities.crew_turn_hold), a reading that would admit is held for time as
'working, program does not queue', with the diagnostic RECORD_TURN, when the seat's retained record, joined to this
very launch, shows a turn open by the program's own reader (task_started with no task_complete or turn_aborted after
it) and that turn is this launch's: on a launch that resumed nothing, the record began at or after the launch; on a
resumed launch, Codex's own reader names the instant of the task_started that opened the open turn
(capabilities.resumed_turn_reader, codex.open_turn), as that row gave it, at or after the launch's start
(Door.record_turn_holds). Nothing is pasted, and the service retries after the turn. A closed or aborted turn, a record
that cannot be read, a record joined to another launch, a fresh launch's record begun before it, a resumed launch's
turn left open from before it or whose start carried no time, and a changing record keep the screen route as before.
Named holds come first. A person's session, hands, other releases and other programs are
unchanged. Generated layouts and records on test_codex_crew_composer's stand-in pane; no live data.
"""

from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import post
from quarterdeck.door import RECORD_TURN, Door
from quarterdeck.harness import capabilities
from quarterdeck.harness.codex import FramedScreen, PLACEHOLDER, UNFRAMED_FOOTER
from quarterdeck.harness.codex_screen_forms import BackgroundCapture, FramedRestCapture, PlainRestCapture, crew_turn_holds
from quarterdeck.harness.types import Screen

from .test_codex_crew_composer import INLINE, FOLDED, plain, setup  # noqa: F401
from .test_door_unseen_activity import open_turn, row
from .test_pending_delivery import input_row

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def turn_of_this_launch(record, at=None):
    """The replayed form: a turn the program opened on this launch, holding its input; no end yet."""
    at = at or post.now()
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_started'}, at))
    input_row(record, 'a generated input of this turn', at)


def turn_started(record, at=None):
    """A task_started alone: no input row yet."""
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_started'}, at or post.now()))


def end_turn(record, kind='task_complete'):
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': kind}, post.now()))


def resumed(seat):
    file = seat.trusted / 'launch.json'
    file.write_text(json.dumps(dict(json.loads(file.read_text()), resume='synthetic')))


def predating(seat, record):
    """A resumed conversation as it stands: the record began before this launch, an earlier turn in it closed then, at
    its own distinct time. Prepended, so the record's first row is older than the launch."""
    early = launch_when(seat) - timedelta(hours=1)
    old = (row('event_msg', {'type': 'task_started'}, early)
           + row('event_msg', {'type': 'task_complete'}, early + timedelta(seconds=30)))
    record.write_text(old + record.read_text())
    assert seat.harness.first_timestamp(record) < launch_when(seat), 'the record itself predates the launch'


def launch_when(seat):
    return seat.launched().when


def held_on_the_record(seat, live, payload=INLINE, speed=None):
    delivery = Door(seat).deliver(payload, speed=speed, confirm=False)
    assert delivery.result == 'withheld' and 'working, program does not queue' in delivery.detail, str(delivery)
    assert RECORD_TURN in delivery.detail, 'decided by the record, not the screen'
    assert live['pasted'] == live['submitted'] == 0, 'nothing pasted, no key sent'


def screen_route(seat, monkeypatch):
    """No hold from the record, and the reading the screen route alone makes of the same frame, unchanged."""
    d = Door(seat)
    shown = d.screen()
    assert not d.record_turn_holds(shown)
    reading = d.reading(shown)  # the same Door: an unread admission needs its own captured pane
    monkeypatch.setattr(d, 'record_turn_holds', lambda screen: False)
    assert reading == d.reading(shown), 'the screen route, unchanged'
    assert reading.diagnostic != RECORD_TURN


def typed_as_before(seat, live):
    delivery = Door(seat).deliver(INLINE, confirm=False)
    assert live['pasted'] == 1 and delivery.result != 'withheld', str(delivery)


@pytest.fixture
def framed(plain):
    """Keep the launch, record and paste stand-in. Draw a 120 by 30 framed composer through the real reader."""
    svc, seat, live, record = plain
    live['pane'] = replace(live['pane'], width=120, height=30)
    rule = '─' * 120

    def capture(*args, **kwargs):
        rows = [''] * 25 + [rule, '› ' + (live['box'] or PLACEHOLDER), rule,
                            '  GPT-6.3 Astra high · /generated/workspace', UNFRAMED_FOOTER]
        return '\n'.join(rows) + '\n'

    svc.tmux.capture = capture
    shown = Door(seat).screen()
    assert isinstance(shown, FramedScreen) and shown.frame_width == 120 and len(shown.text.splitlines()) == 30
    assert shown.box == '' and shown.working is False
    return plain


@pytest.mark.parametrize('resume', [False, True])
@pytest.mark.parametrize('speed', [None, 'fast', 'now'])
def test_framed_open_turn_holds_before_paste_then_delivers_once_closed(framed, resume, speed):
    svc, seat, live, record = framed
    if resume:
        resumed(seat)
        predating(seat, record)
    turn_of_this_launch(record)
    payload = 'synthetic delivery'
    held_on_the_record(seat, live, payload, speed)
    end_turn(record)
    delivery = Door(seat).deliver(payload, speed=speed, confirm=False)
    assert delivery.result == 'typed' and live['pasted'] == live['submitted'] == 1


def test_framed_turn_opening_between_admission_and_final_capture_stops_the_paste(framed):
    svc, seat, live, record = framed

    def after_admission():
        turn_of_this_launch(record)
        return True

    delivery = Door(seat).deliver('synthetic delivery', confirm=False, verify=after_admission)
    assert delivery.result == 'withheld' and RECORD_TURN in delivery.detail
    assert live['pasted'] == live['submitted'] == 0


@pytest.mark.parametrize('case', ['unreadable', 'missing-witness', 'before-resume'])
def test_framed_unproved_open_turn_keeps_the_screen_route(framed, case, monkeypatch):
    svc, seat, live, record = framed
    if case == 'before-resume':
        resumed(seat)
        turn_started(record, at=launch_when(seat) - timedelta(minutes=1))
    else:
        turn_of_this_launch(record)
        if case == 'missing-witness':
            monkeypatch.setattr(Door, 'closed_witness', lambda self: None)
        else:
            def unreadable(*args, **kwargs):
                raise OSError('generated: unreadable')
            monkeypatch.setattr(type(seat.harness), 'state', unreadable)
    screen_route(seat, monkeypatch)


@pytest.mark.parametrize('speed', [None, 'fast', 'now'])
@pytest.mark.parametrize('payload', [INLINE, FOLDED])
def test_an_open_turn_holds_a_frame_without_its_working_sign_before_any_paste(plain, speed, payload):
    """The replayed case: the record says working, the one frame the door reads before the paste does not."""
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    d = Door(seat)
    shown = d.screen()
    assert shown is not None and shown.working is not True, 'no working sign on the frame'
    assert d.record_turn_holds(shown)
    reading = d.reading(shown)
    assert not reading.open and reading.reason == 'working, program does not queue' and reading.clears == 'time'
    assert reading.diagnostic == RECORD_TURN and reading.working is True and not reading.unread, str(reading)
    held_on_the_record(seat, live, payload, speed)


def test_a_turn_opening_just_before_the_paste_holds_at_the_final_reading(plain):
    """Closed at admission; the record opens a turn of this launch before the final reading."""
    svc, seat, live, record = plain
    live['during'] = lambda *args: turn_of_this_launch(record)  # after the admission capture, before the final one
    held_on_the_record(seat, live)


@pytest.mark.parametrize('kind', ['task_complete', 'turn_aborted'])
def test_a_closed_or_aborted_turn_delivers_as_before(plain, kind):
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    end_turn(record, kind)
    d = Door(seat)
    assert not d.record_turn_holds(d.screen())
    typed_as_before(seat, live)


def test_the_service_keeps_it_open_and_delivers_it_once_after_the_turn(plain):
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    message = svc.store.new('order', 'generated', seat.name, 'first line\nsecond line')
    first = svc.deliver(seat, [message])
    assert live['pasted'] == live['submitted'] == 0 and svc.store.is_open(message), f'held on its record: {first}'
    assert 'working, program does not queue' in first, first
    end_turn(record)
    retry = svc.deliver(seat, [message])  # the tick's retry
    assert live['pasted'] == live['submitted'] == 1, f'typed and submitted once after the turn: {retry}'


def test_an_unreadable_record_keeps_the_screen_route(plain, monkeypatch):
    """Nothing of an unreadable record holds or admits: the idle frame is read as the screen route reads it."""
    svc, seat, live, record = plain
    turn_of_this_launch(record)

    def unreadable(*args, **kwargs):
        raise OSError('generated: unreadable')
    monkeypatch.setattr(type(seat.harness), 'state', unreadable)
    screen_route(seat, monkeypatch)


def test_an_unreadable_record_never_reads_as_idle_on_a_working_frame(plain, monkeypatch):
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    monkeypatch.setattr(type(seat.harness), 'state', lambda *args, **kwargs: (_ for _ in ()).throw(OSError('x')))
    live.update(active=True, status=67)
    d = Door(seat)
    shown = d.screen()
    reading = d.reading(shown)
    assert shown.working is True and not reading.open and reading.reason == 'working, program does not queue'
    assert reading.diagnostic != RECORD_TURN, 'the screen sign decided, as before'


def test_a_new_turn_with_no_input_yet_holds_on_a_launch_that_resumed_nothing(plain):
    svc, seat, live, record = plain
    turn_started(record)
    held_on_the_record(seat, live)


def test_a_new_turn_whose_only_input_is_metadata_holds_on_a_launch_that_resumed_nothing(plain):
    svc, seat, live, record = plain
    turn_started(record)
    input_row(record, '<environment_context>generated</environment_context>', post.now())
    held_on_the_record(seat, live)


def test_a_record_that_began_before_the_launch_gives_no_record_hold(plain, monkeypatch):
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    monkeypatch.setattr(type(seat.harness), 'first_timestamp',
                        staticmethod(lambda path: launch_when(seat) - timedelta(seconds=1)))
    screen_route(seat, monkeypatch)


def test_an_open_turn_from_before_a_resumed_launch_keeps_the_screen_route(plain, monkeypatch):
    svc, seat, live, record = plain
    resumed(seat)
    turn_of_this_launch(record, at=launch_when(seat) - timedelta(minutes=1))
    screen_route(seat, monkeypatch)


# A resumed launch: the open turn's own task_started instant, from Codex's own reader, decides whose turn it is.
@pytest.mark.parametrize('speed', [None, 'fast', 'now'])
@pytest.mark.parametrize('payload', [INLINE, FOLDED])
def test_a_turn_opened_after_a_resumed_launch_holds_before_any_paste(plain, speed, payload):
    svc, seat, live, record = plain
    resumed(seat)
    predating(seat, record)
    turn_of_this_launch(record)  # opened after the launch, at a time distinct from the earlier turn's
    d = Door(seat)
    shown = d.screen()
    assert shown is not None and shown.working is not True and d.record_turn_holds(shown)
    reading = d.reading(shown)
    assert not reading.open and reading.diagnostic == RECORD_TURN and reading.clears == 'time', str(reading)
    held_on_the_record(seat, live, payload, speed)


def test_a_turn_opened_exactly_at_a_resumed_launch_holds(plain):
    """At or after: equality holds."""
    svc, seat, live, record = plain
    resumed(seat)
    predating(seat, record)
    turn_started(record, at=launch_when(seat))
    held_on_the_record(seat, live)


def test_a_resumed_launch_s_new_turn_with_no_input_yet_holds(plain):
    svc, seat, live, record = plain
    resumed(seat)
    predating(seat, record)
    turn_started(record)  # after the launch; no user row, or only metadata
    input_row(record, '<environment_context>generated</environment_context>', post.now())
    held_on_the_record(seat, live)


def test_a_stale_turn_from_before_a_resumed_launch_keeps_the_screen_route_whatever_came_after(plain, monkeypatch):
    svc, seat, live, record = plain
    resumed(seat)
    predating(seat, record)
    turn_started(record, at=launch_when(seat) - timedelta(minutes=1))  # before the launch, never ended
    input_row(record, 'a generated input consumed after the launch', post.now())
    screen_route(seat, monkeypatch)


def test_a_resumed_turn_whose_start_carried_no_time_keeps_the_screen_route(plain, monkeypatch):
    """No derived time: the input's later time never stands in for the task_started's own."""
    svc, seat, live, record = plain
    resumed(seat)
    with record.open('a') as stream:
        stream.write(json.dumps({'type': 'event_msg', 'payload': {'type': 'task_started'}}) + '\n')
    input_row(record, 'a generated input after the launch', post.now())
    from quarterdeck.harness import codex
    state, started = codex.open_turn(record)
    assert state.turn_open is True and started is None
    screen_route(seat, monkeypatch)


@pytest.mark.parametrize('kind', ['task_complete', 'turn_aborted'])
def test_a_closed_turn_after_a_resumed_launch_delivers_as_before(plain, kind):
    svc, seat, live, record = plain
    resumed(seat)
    predating(seat, record)
    turn_of_this_launch(record)
    end_turn(record, kind)
    d = Door(seat)
    assert not d.record_turn_holds(d.screen())
    typed_as_before(seat, live)


def test_a_turn_opening_after_a_resumed_launch_just_before_the_paste_holds_at_the_final_reading(plain):
    svc, seat, live, record = plain
    resumed(seat)
    predating(seat, record)
    live['during'] = lambda *args: turn_of_this_launch(record)  # after the admission capture, before the final one
    held_on_the_record(seat, live)


def test_a_resumed_launch_s_record_joined_to_another_launch_gives_no_record_hold(plain, monkeypatch):
    svc, seat, live, record = plain
    resumed(seat)
    turn_of_this_launch(record)
    d = Door(seat)
    shown = d.screen()
    witness = d.closed_witness()
    assert witness is not None and d.record_turn_holds(shown)
    other = ((witness[0][0], witness[0][1], 'generated earlier launch', witness[0][3]),) + witness[1:]
    monkeypatch.setattr(Door, 'closed_witness', lambda self: other)
    assert not Door(seat).record_turn_holds(shown), 'its launch is not this launch'


def test_a_resumed_launch_s_changing_record_gives_no_record_hold(plain, monkeypatch):
    svc, seat, live, record = plain
    resumed(seat)
    turn_of_this_launch(record)
    original = Door.closed_witness
    reads = []

    def changing(self):
        found = original(self)
        reads.append(found)
        return found if len(reads) == 1 else (found[0], found[1], 'generated later fingerprint')
    monkeypatch.setattr(Door, 'closed_witness', changing)
    assert not Door(seat).record_turn_holds(Screen('generated', box='', working=False))


def test_an_unreadable_record_on_a_resumed_launch_keeps_the_screen_route(plain, monkeypatch):
    from quarterdeck.harness import codex
    svc, seat, live, record = plain
    resumed(seat)
    turn_of_this_launch(record)

    def unreadable(path):
        raise OSError('generated: unreadable')
    monkeypatch.setattr(codex, 'open_turn', unreadable)
    screen_route(seat, monkeypatch)


def test_a_resumed_launch_on_a_program_without_the_reader_keeps_the_screen_route(plain, monkeypatch):
    from quarterdeck import door
    svc, seat, live, record = plain
    resumed(seat)
    turn_of_this_launch(record)
    monkeypatch.setattr(door, 'resumed_turn_reader', lambda harness: None)
    screen_route(seat, monkeypatch)


def test_successive_turn_starts_after_a_resumed_launch_name_the_latest(plain):
    """Distinct times: a turn opened and closed after the launch, then another opened later: the open one's own start."""
    from quarterdeck.harness import codex
    svc, seat, live, record = plain
    resumed(seat)
    predating(seat, record)
    first = launch_when(seat) + timedelta(seconds=1)
    second = launch_when(seat) + timedelta(seconds=3)
    turn_started(record, at=first)
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_complete'}, first + timedelta(seconds=1)))
    turn_started(record, at=second)
    assert codex.open_turn(record)[1] == second != first
    held_on_the_record(seat, live)


def test_only_codex_names_an_open_turn_s_start():
    from quarterdeck.harness import codex
    assert capabilities.resumed_turn_reader('codex') is codex.open_turn
    assert all(capabilities.resumed_turn_reader(name) is None for name in ('claude', 'pi', 'opencode', 'grok'))


def test_a_record_that_began_on_a_launch_that_resumed_nothing_is_this_launch_s(plain):
    """No resume: the joined record began after the launch, so its open turn is this launch's whatever the times its
    rows carry."""
    svc, seat, live, record = plain
    assert seat.launched().resume is None and seat.harness.first_timestamp(record) >= launch_when(seat)
    turn_of_this_launch(record, at=launch_when(seat) - timedelta(minutes=1))
    held_on_the_record(seat, live)


def test_a_record_joined_to_another_launch_gives_no_record_hold(plain, monkeypatch):
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    d = Door(seat)
    shown = d.screen()
    witness = d.closed_witness()
    assert witness is not None and d.record_turn_holds(shown)
    other = ((witness[0][0], witness[0][1], 'generated earlier launch', witness[0][3]),) + witness[1:]
    monkeypatch.setattr(Door, 'closed_witness', lambda self: other)
    assert not Door(seat).record_turn_holds(shown), 'its launch is not this launch'
    monkeypatch.setattr(Door, 'closed_witness', lambda self: None)
    assert not Door(seat).record_turn_holds(shown), 'no record joined to this launch'


def test_a_record_that_changes_during_the_read_gives_no_record_hold(plain, monkeypatch):
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    original = Door.closed_witness
    reads = []

    def changing(self):
        found = original(self)
        reads.append(found)
        return found if len(reads) == 1 else (found[0], found[1], 'generated later fingerprint')
    monkeypatch.setattr(Door, 'closed_witness', changing)
    assert not Door(seat).record_turn_holds(Screen('generated', box='', working=False))


def test_a_named_hold_still_comes_first(plain, monkeypatch):
    from quarterdeck import unread_screen
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    monkeypatch.setattr(unread_screen, 'sign', lambda harness, text: 'sign-in')
    d = Door(seat)
    reading = d.reading(d.screen())
    assert not reading.open and reading.named_hold and reading.clears == 'needs a human', str(reading)


def test_a_person_s_session_or_a_hand_keeps_its_reading(plain, monkeypatch):
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    shown = Screen('generated', box='', working=False)
    witnessing = Door.witnessing
    monkeypatch.setattr(Door, 'witnessing', lambda self: False)  # a person's session or a waking line
    assert not Door(seat).record_turn_holds(shown)
    monkeypatch.setattr(Door, 'witnessing', witnessing)
    assert Door(seat).record_turn_holds(shown), 'the crew seat itself holds'
    monkeypatch.setattr(seat, 'spec', replace(seat.spec, role='hand'))
    assert not Door(seat).record_turn_holds(shown)


def test_another_release_keeps_its_readings(plain):
    svc, seat, live, record = plain
    turn_of_this_launch(record)
    file = seat.trusted / 'launch.json'
    file.write_text(json.dumps(dict(json.loads(file.read_text()), version='0.177.1')))
    assert not Door(seat).record_turn_holds(Screen('generated', box='', working=False))


def test_the_record_policy_covers_every_capture_of_that_release_alone():
    idle, unread, working = (Screen('generated', box=''), Screen('generated', box=None),
                             Screen('generated', box='', working=True))
    framed = FramedScreen('generated', box='', working=False, frame_width=318, shown_model='generated')
    for screen in (idle, unread, working, framed, PlainRestCapture(**vars(idle)),
                   FramedRestCapture(**vars(framed)), BackgroundCapture(**vars(framed))):
        assert crew_turn_holds(screen, '0.180.0')
        assert not crew_turn_holds(screen, '0.177.1') and not crew_turn_holds(screen, '0.178.0')
    assert not crew_turn_holds(None, '0.180.0')


@pytest.mark.parametrize('harness, version', [('codex', '0.177.1'), ('codex', '0.178.0'), ('claude', '0.180.0'),
                                              ('pi', '0.180.0'), ('opencode', '0.180.0'), ('grok', '0.180.0')])
def test_no_other_program_or_release_defers_to_its_record_here(harness, version):
    idle = Screen('generated', box='')
    assert not capabilities.crew_turn_hold(harness, version, idle)
    assert capabilities.crew_turn_hold('codex', '0.180.0', idle)
