"""A crew seat whose box reads empty after a closed turn, and whose activity the screen did not show, is typed into once
and confirmed by the record (law: one-door; Door.unseen_admission). Generated frames on a synthetic Codex pane at the
crew's short geometry, 318 by 71 with the composer's first row at 67: no program runs and nothing is typed anywhere but
the stand-in.

What still holds: a live form or an ambiguous sign anywhere above the composer, a marker in the nearest rows, an open
turn, a pending tool the record knows, text in the box, a sign the ship names, a person's session, a program that takes
no input while it works, and any change after the paste. The screen reader's own output is unchanged."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from quarterdeck import door as doormod, pending, post, unread_screen, watch
from quarterdeck.door import ACTIVITY_UNKNOWN, UNREAD_NOTE, UNSEEN, Door
from quarterdeck.harness.codex import PLACEHOLDER, UNFRAMED_FOOTER
from quarterdeck.harness import transcript_rows
from quarterdeck.harness.capabilities import own_rows
from quarterdeck.harness.types import State
from quarterdeck.ship import Session
from quarterdeck.tmux import Pane
from .test_pending_delivery import input_row, setup  # noqa: F401 -- a synthetic Codex seat on a stand-in pane

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')  # as the stand-in's own file: disk room is not the subject

WIDTH, HEIGHT, PROMPT = 318, 71, 67
STATUS = '  test high · /work'
PROSE = '  The generated notes quote esc to interrupt as a phrase of the program.'
WORKING = '• Working (1m 05s • esc to interrupt)'


def rows_of(live):
    lines = [''] * PROMPT
    lines[0], lines[27] = '• Generated earlier reply.', '• Generated reply.'
    lines[61], lines[63], lines[65], lines[66] = ' ' * WIDTH, ' ' * WIDTH, ' ', ' ' * WIDTH
    lines[62], lines[64] = '  generated closing line', '  generated last line'
    for at, text in live['rows'].items():
        lines[at] = text
    box = live['box'].split('\n') if live['box'] else [PLACEHOLDER]
    return lines + ['› ' + box[0]] + ['  ' + line for line in box[1:]] + [' ' * WIDTH, STATUS, UNFRAMED_FOOTER]


def row(kind, payload, at):
    return json.dumps({'type': kind, 'timestamp': at.isoformat(), 'payload': payload}) + '\n'


@pytest.fixture
def crew(setup, monkeypatch):
    svc, seat, live, record = setup
    launched = json.loads((seat.trusted / 'launch.json').read_text())
    launched['at'] = (post.now() - timedelta(minutes=10)).isoformat()  # past the program's start bound
    (seat.trusted / 'launch.json').write_text(json.dumps(launched))
    live.update(pane=Pane('%1', 'Test', 'worker', 123, WIDTH, HEIGHT, False, False, None), rows={28: PROSE})
    earlier = post.now() - timedelta(minutes=5)
    with record.open('a') as stream:  # the last turn, closed
        stream.write(row('event_msg', {'type': 'task_started'}, earlier))
        stream.write(row('response_item', {'type': 'message', 'role': 'user',
                                           'content': [{'type': 'input_text', 'text': 'an earlier order'}]}, earlier))
        stream.write(row('event_msg', {'type': 'task_complete'}, earlier + timedelta(seconds=30)))

    def capture(*a, **k):
        frame = dict(live)
        if live.get('frames'):
            frame.update(live['frames'].pop(0))  # one capture's own rows or box, then the frame as it stands
        text = '\n'.join(rows_of(frame)) + '\n'
        if during := live.pop('during', None):
            during()  # something that happens while this one frame is captured
        return text
    svc.tmux.capture = capture
    svc.tmux.live = live  # the stand-in's state, where send keeps the delivery's result
    assert seat.record() is not None  # the record joined and retained, as the service joins it
    monkeypatch.setattr(doormod, 'BOX_SECONDS', 0.0)  # an unknown activity never settles: no wait for it to
    return svc, seat, live, record


def send(svc, seat, body='a generated order\nsecond line'):
    message = svc.store.new('order', 'generated', seat.name, body)
    seat_live(svc)['result'] = svc.deliver(seat, [message])
    return message


def seat_live(svc):
    return svc.tmux.live


HELD = {'after the paste': doormod.UNSEEN_CHANGED.format(when='after the paste') + '; not submitted or cleared',
        'before the Enter': (doormod.UNSEEN_CHANGED.format(when='before the Enter')
                             + '; no key sent; draft not submitted or cleared; needs a human')}


def held(live, svc, message, when):
    """Pasted once, never submitted or cleared, held blind for a change of its evidence at the named check: the result
    line exactly as svc.deliver returns it."""
    assert live['pasted'] == 1 and live['submitted'] == 0
    assert svc.attempts.latest()[message.id] == 'blind'
    assert f'{message.short} to {message.to} · blind: {HELD[when]}' in live['result'].splitlines(), live['result']
    assert live['box'], 'the pasted message is left in the box, never cleared'


def open_turn(record):
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_started'}, post.now()))


def test_the_closed_turn_with_history_prose_is_typed_once_and_left_to_the_record(crew):  # law: one-door
    svc, seat, live, record = crew
    screen = Door(seat).screen()
    assert screen.box == '' and screen.working is None  # the reader's own output, unchanged
    reading = Door(seat).reading()
    assert reading.open and reading.unseen and not reading.unread
    assert reading.unseen_label == 'marker read as transcript text'
    assert str(reading) == f'{UNSEEN}: marker read as transcript text'
    message = send(svc, seat)
    assert live['pasted'] == live['submitted'] == 1
    assert svc.attempts.latest()[message.id] == 'pending'
    [proof] = pending.active(seat)
    assert proof.data.get('unseen') is True and proof.data['phase'] == 'submitted'
    assert proof.data.get('unseen_label') == 'marker read as transcript text'
    assert Door(seat).reading().waiting, 'the pending delivery holds the seat: never typed again by itself'
    assert live['pasted'] == live['submitted'] == 1


def test_the_record_confirms_it_and_nothing_is_typed_again(crew, monkeypatch):  # law: one-door
    svc, seat, live, record = crew
    message = send(svc, seat)
    [proof] = pending.active(seat)
    later = post.now() + timedelta(seconds=pending.WAIT_SECONDS + 5)
    monkeypatch.setattr(post, 'now', lambda: later)
    input_row(record, post.typed([message]), post.now())
    assert pending.one_look(svc, seat) == [f'{message.short} to worker: delivered (the record shows it)']
    assert svc.attempts.latest()[message.id] == 'delivered'
    assert live['pasted'] == live['submitted'] == 1


def watched(seat, message, label):
    note = json.loads((seat.trusted / UNREAD_NOTE).read_text())
    assert note['message'] == message.id and note['kind'] == 'unseen' and note['launch'] == seat.launched().at
    assert note['label'] == label
    data = watch.seat_reading(seat)
    assert data['unread_delivery'] == dict(at=note['at'], message=message.id, kind='unseen', label=label)
    lines = watch.render_full(data)
    [line] = [line for line in lines if 'last delivery' in line]
    assert line == (f"  last delivery submitted after its closed turn with activity not seen ({label}): {message.id} "
                    f"at {note['at']}")
    assert 'confirm' not in line and 'without reading the screen' not in line


def test_the_delivery_is_noted_on_the_watch_as_a_marker_read_as_transcript_text(crew):
    svc, seat, live, record = crew
    message = send(svc, seat)
    watched(seat, message, 'marker read as transcript text')


def test_an_unconfirmed_delivery_is_shown_as_submitted_never_as_confirmed(crew):
    """The note is written when the Enter is sent; the record has not shown the message: the watch says only that it
    was submitted, with its class and time."""
    svc, seat, live, record = crew
    message = send(svc, seat)
    assert svc.attempts.latest()[message.id] == 'pending' and pending.active(seat)
    lines = watch.render_full(watch.seat_reading(seat))
    [line] = [line for line in lines if 'last delivery' in line]
    assert line.startswith('  last delivery submitted after its closed turn with activity not seen (marker read as '
                           'transcript text): ' + message.id)
    assert 'the record confirms it' not in line and 'confirm' not in line


@pytest.mark.parametrize('rows', [
    {28: WORKING},
    {28: '• Running generated check (13s • esc to interrupt)'},
    {28: '  (13s • esc to interrupt)'},
    {28: '• Generated text (esc to interrupt)'},
    {28: '  esc to interrupt) opens the row'},
    {28: '  1 background terminal running · /ps to view · /stop to close'},
    {28: PROSE, 64: '  generated last line naming esc to interrupt'},
    {28: PROSE, 62: '  generated line naming esc to interrupt'},
    {28: PROSE, PROMPT - 3: '  2 background colours'},
], ids=['live form at 28', 'activity row at 28', 'cut tail at 28', 'bullet row at 28', 'opens on marker',
        'terminal row', 'nearest non-blank', 'placed position', 'count position'])
def test_a_live_form_or_an_ambiguous_sign_holds_and_types_nothing(crew, rows):
    svc, seat, live, record = crew
    live['rows'] = rows
    assert Door(seat).screen().working is None
    reading = Door(seat).reading()
    assert not reading.open and reading.reason == ACTIVITY_UNKNOWN and reading.clears == 'time'
    send(svc, seat)
    assert live['pasted'] == live['submitted'] == 0


def test_the_same_prose_with_the_turn_open_holds(crew):
    svc, seat, live, record = crew
    open_turn(record)
    reading = Door(seat).reading()
    assert not reading.open and reading.reason == ACTIVITY_UNKNOWN
    send(svc, seat)
    assert live['pasted'] == 0


def test_a_pending_tool_the_record_knows_holds(crew):
    svc, seat, live, record = crew
    with record.open('a') as stream:
        stream.write(row('response_item', {'type': 'function_call', 'name': 'exec_command', 'call_id': 'generated',
                                           'arguments': '{}'}, post.now()))
    assert not Door(seat).reading().open
    send(svc, seat)
    assert live['pasted'] == 0


def witnessed(seat):
    door = Door(seat)
    door.screen()
    return door


def test_a_tool_state_the_record_leaves_unknown_does_not_hold_by_itself(crew, monkeypatch):
    svc, seat, live, record = crew
    closed = replace(seat.harness.state(seat.record()), pending_tools=None)  # the proved completion, tools unknown
    monkeypatch.setattr(seat.harness, 'state', lambda record: closed)
    assert witnessed(seat).closed_quiet()
    assert not Door(seat).closed_quiet(), 'no capture, no witness'
    for held in (dict(queued=('generated',)), dict(queue_error='generated'), dict(open_tool='exec_command'),
                 dict(turn_open=None), dict(turn_open=True), dict(pending_tools=('exec_command',))):
        monkeypatch.setattr(seat.harness, 'state', lambda record, held=held: replace(closed, **held))
        assert not witnessed(seat).closed_quiet(), held
    monkeypatch.setattr(seat, 'lookup_record', lambda: None)
    assert not witnessed(seat).closed_quiet()


@pytest.mark.parametrize('state', [
    State(),  # no turn at all: turn_open False by default, nothing proved
    State(turn_open=False, pending_tools=()),
], ids=['no turn', 'no turn, tools known'])
def test_no_turn_in_the_record_is_not_a_closed_turn(crew, monkeypatch, state):
    svc, seat, live, record = crew
    monkeypatch.setattr(seat.harness, 'state', lambda record: state)
    assert not witnessed(seat).closed_quiet()
    assert not Door(seat).reading().unseen
    send(svc, seat)
    assert live['pasted'] == 0


def test_a_last_input_with_no_proved_completion_is_not_a_closed_turn(crew, monkeypatch):
    svc, seat, live, record = crew
    real = seat.harness.state(seat.record())
    for unproved in (dict(completed_turns=()),
                     dict(completed_turns=tuple(replace(turn, timed=False) for turn in real.completed_turns)),
                     dict(last_input_at=real.completed_turns[-1].ended + timedelta(seconds=1))):
        monkeypatch.setattr(seat.harness, 'state', lambda record, unproved=unproved: replace(real, **unproved))
        assert not witnessed(seat).closed_quiet(), unproved
        assert not Door(seat).reading().unseen


def test_a_fresh_record_with_no_turn_holds(crew):
    svc, seat, live, record = crew
    lines = record.read_text().splitlines()
    record.write_text(lines[0] + '\n')  # the session's opening row alone: no turn has run
    assert not Door(seat).reading().unseen
    send(svc, seat)
    assert live['pasted'] == 0


def test_text_in_the_box_holds(crew):
    svc, seat, live, record = crew
    live['box'] = "a person's draft"
    assert Door(seat).reading().reason == 'text in the box'
    send(svc, seat)
    assert live['pasted'] == 0


def test_a_sign_the_ship_names_holds(crew):
    """At column 0 outside any cell the frame proves no transcript (harness.transcript_rows), so the row is read for a
    sign as before: a sign-in there holds the unseen admission, and nothing is typed."""
    svc, seat, live, record = crew
    live['rows'] = {28: PROSE, 60: 'Sign in to continue'}
    assert unread_screen.sign('codex', '\n'.join(rows_of(live)) + '\n') == 'sign-in'
    reading = Door(seat).reading()
    assert not reading.open and not reading.unseen
    send(svc, seat)
    assert live['pasted'] == 0


def test_the_same_words_in_a_proved_transcript_cell_are_no_sign(crew):
    """The same words indented under the history cell above a proven composer are the seat's own transcript, which the
    frame itself proves: no sign is sought there, so they do not hold the unseen admission, which opens."""
    svc, seat, live, record = crew
    live['rows'] = {28: PROSE, 60: '  Sign in to continue'}
    lines = rows_of(live)
    assert 60 in transcript_rows.confirmed('codex', lines, own_rows('codex', lines))
    assert unread_screen.sign('codex', '\n'.join(lines) + '\n') is None
    reading = Door(seat).reading()
    assert reading.open and reading.unseen and reading.unseen_label == 'marker read as transcript text'


def test_a_person_s_session_is_never_admitted(crew, monkeypatch):
    svc, seat, live, record = crew
    monkeypatch.setitem(svc.ship.sessions, 'bridge', Session('bridge', 'Test', human=True))
    reading = Door(svc.seat('worker')).reading()
    assert not reading.open and not reading.unseen


def test_a_program_that_takes_no_input_while_it_works_holds(crew, monkeypatch):
    svc, seat, live, record = crew
    monkeypatch.setattr(type(seat.harness), 'queues_while_working', lambda self, spec: False)
    reading = Door(seat).reading()
    assert not reading.open and not reading.unseen


def test_a_frame_in_copy_mode_or_inside_the_start_bound_holds(crew):
    svc, seat, live, record = crew
    live['pane'] = Pane('%1', 'Test', 'worker', 123, WIDTH, HEIGHT, True, False, None)  # in copy mode
    assert not Door(seat).reading().unseen
    live['pane'] = Pane('%1', 'Test', 'worker', 123, WIDTH, HEIGHT, False, False, None)
    launched = json.loads((seat.trusted / 'launch.json').read_text())
    launched['at'] = post.now().isoformat()
    (seat.trusted / 'launch.json').write_text(json.dumps(launched))
    assert not Door(seat).reading().unseen


def unknown_without_sign(seat, monkeypatch, live):
    """A reading of unknown activity with no marker, live form, count or terminal row: the reader gives none on a
    measured frame today, so the frame without markers is read as unknown here, while live['unknown'] says so."""
    real = seat.harness.screen_at_width

    def screen_at_width(text, width):
        read = real(text, width)
        return replace(read, working=None) if live.get('unknown') and read.working is False else read
    monkeypatch.setattr(seat.harness, 'screen_at_width', screen_at_width)
    live.update(rows={28: ''}, unknown=True)


def test_unknown_activity_with_no_sign_is_delivered_once_as_activity_unaccounted(crew, monkeypatch):
    svc, seat, live, record = crew
    unknown_without_sign(seat, monkeypatch, live)
    reading = Door(seat).reading()
    assert reading.open and reading.unseen and reading.unseen_label == 'activity unaccounted'
    assert str(reading) == f'{UNSEEN}: activity unaccounted'
    message = send(svc, seat)
    assert live['pasted'] == live['submitted'] == 1
    [proof] = pending.active(seat)
    assert proof.data.get('unseen') is True and proof.data.get('unseen_label') == 'activity unaccounted'
    watched(seat, message, 'activity unaccounted')


@pytest.mark.parametrize('rows', [{64: WORKING}, {28: WORKING}, {28: '  1 background terminal running · /ps to view'},
                                  {PROMPT - 3: '  2 background colours'}],
                         ids=['live row', 'live form in history', 'terminal row', 'count position'])
def test_unknown_activity_with_a_sign_is_never_unaccounted(crew, monkeypatch, rows):
    svc, seat, live, record = crew
    unknown_without_sign(seat, monkeypatch, live)
    live['rows'] = rows
    reading = Door(seat).reading()
    assert not reading.unseen and not reading.unseen_label
    if reading.open:  # a live row placed above the box reads as a known working: the ordinary door, as ever
        assert rows == {64: WORKING} and reading.working is True
        return
    send(svc, seat)
    assert live['pasted'] == 0


def test_unaccounted_with_no_proved_completion_or_a_draft_holds(crew, monkeypatch):
    svc, seat, live, record = crew
    unknown_without_sign(seat, monkeypatch, live)
    real = seat.harness.state(seat.record())
    monkeypatch.setattr(seat.harness, 'state', lambda record: replace(real, completed_turns=()))
    assert not Door(seat).reading().unseen
    monkeypatch.setattr(seat.harness, 'state', lambda record: real)
    live['box'] = "a person's draft"
    assert Door(seat).reading().reason == 'text in the box'


@pytest.mark.parametrize('after', ['paste', 'enter'])
@pytest.mark.parametrize('first', ['mention', 'unaccounted'])
def test_the_class_admitted_is_kept_through_both_later_checks(crew, monkeypatch, first, after):
    """Admitted under one class, a later frame read under the other is a change: held without the Enter."""
    svc, seat, live, record = crew
    unknown_without_sign(seat, monkeypatch, live)
    live['rows'] = {28: PROSE} if first == 'mention' else {28: ''}
    other = {28: ''} if first == 'mention' else {28: PROSE}

    def switch():
        live['rows'] = other
    if after == 'paste':
        real_paste = svc.tmux.paste

        def paste(*args):
            real_paste(*args)
            switch()
        svc.tmux.paste = paste
    else:
        real = Door.activity_screen

        def activity_screen(self, *args, **kwargs):
            switch()
            return real(self, *args, **kwargs)
        monkeypatch.setattr(Door, 'activity_screen', activity_screen)
    message = send(svc, seat)
    held(live, svc, message, 'after the paste' if after == 'paste' else 'before the Enter')


def test_a_live_row_drawn_after_the_paste_is_never_submitted(crew):
    svc, seat, live, record = crew
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        live['rows'] = {28: PROSE, 63: WORKING}  # the program shows it works as the message lands
    svc.tmux.paste = paste
    message = send(svc, seat)
    held(live, svc, message, 'after the paste')


def test_a_turn_the_record_opens_after_the_paste_is_never_submitted(crew):
    svc, seat, live, record = crew
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        open_turn(record)
    svc.tmux.paste = paste
    message = send(svc, seat)
    held(live, svc, message, 'after the paste')


def test_a_box_that_shows_something_else_after_the_paste_is_not_submitted(crew):
    svc, seat, live, record = crew
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        live['box'] = 'other text'
    svc.tmux.paste = paste
    message = send(svc, seat)
    assert live['pasted'] == 1 and live['submitted'] == 0
    assert svc.attempts.latest()[message.id] == 'blind'
    # the evidence still stands, so the content decides: not the message, never submitted or cleared
    assert "box showed 'other text', not the message; not submitted or cleared" in live['result'], live['result']
    assert live['box'] == 'other text'


def test_every_other_program_holds_as_before(crew, monkeypatch):
    from quarterdeck.harness import capabilities
    svc, seat, live, record = crew
    monkeypatch.setattr(doormod, 'activity_unseen_reader', lambda name: None)
    assert Door(seat).reading().reason == ACTIVITY_UNKNOWN
    assert capabilities.activity_unseen_reader('claude') is None


# Each change on its own, with the box showing the message as pasted: after the paste, and again just before the Enter.
def live_working(live, record):
    live['rows'] = {28: '', 64: WORKING}  # the program's own live row, nearest the composer: a known working


def known_rest(live, record):
    live['rows'] = {28: ''}  # no marker anywhere: a known rest, read only since the admission


def live_sign(live, record):
    live['rows'] = {28: WORKING}  # a live form in history: still unknown, now seen


def turn_opened(live, record):
    open_turn(record)


def pane_fact_gone(live, record):
    live['pane'] = Pane('%1', 'Test', 'worker', 123, WIDTH, HEIGHT, None, False, None)  # copy mode unknown


def other_process(live, record):
    live['pane'] = Pane('%1', 'Test', 'worker', 124, WIDTH, HEIGHT, False, False, None)


TRANSITIONS = [live_working, known_rest, live_sign, turn_opened, pane_fact_gone, other_process]


@pytest.mark.parametrize('change', TRANSITIONS, ids=lambda change: change.__name__)
def test_a_change_after_the_paste_holds_without_the_enter(crew, change):
    svc, seat, live, record = crew
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        change(live, record)
    svc.tmux.paste = paste
    message = send(svc, seat)
    held(live, svc, message, 'after the paste')


@pytest.mark.parametrize('change', TRANSITIONS, ids=lambda change: change.__name__)
def test_a_change_before_the_enter_holds_without_the_enter(crew, change, monkeypatch):
    svc, seat, live, record = crew
    real = Door.activity_screen

    def activity_screen(self, *args, **kwargs):  # the read submit takes just before its key
        change(live, record)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Door, 'activity_screen', activity_screen)
    message = send(svc, seat)
    held(live, svc, message, 'before the Enter')
    assert not (seat.trusted / UNREAD_NOTE).exists()


def test_an_ordinary_known_rest_is_admitted_as_before(crew):
    svc, seat, live, record = crew
    live['rows'] = {28: ''}
    reading = Door(seat).reading()
    assert reading.open and not reading.unseen and not reading.unread and reading.working is False
    message = send(svc, seat)
    assert live['pasted'] == live['submitted'] == 1
    assert svc.attempts.latest()[message.id] == 'pending'
    assert not pending.active(seat)[0].data.get('unseen')
    assert not (seat.trusted / UNREAD_NOTE).exists()


def test_a_pane_not_the_launch_s_own_is_never_admitted(crew):
    svc, seat, live, record = crew
    live['pane'] = Pane('%2', 'Test', 'worker', 123, WIDTH, HEIGHT, False, False, None)
    assert not Door(seat).reading().unseen


# Across the capture itself: the launch and the retained record are witnessed just before the frame is read and again
# just after it. Anything replaced or written meanwhile, a turn starting or ending among it, holds.
def turn_ends(record):
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_complete'}, post.now()))


def record_written(record):
    with record.open('a') as stream:  # a row of no turn's own: the record still changed under the frame
        stream.write(row('event_msg', {'type': 'token_count', 'info': None}, post.now()))


def launch_replaced(seat):
    launched = json.loads((seat.trusted / 'launch.json').read_text())
    launched['at'] = (post.now() - timedelta(minutes=9)).isoformat()
    (seat.trusted / 'launch.json').write_text(json.dumps(launched))


def record_replaced(seat, record):
    other = record.with_name('other.jsonl')
    other.write_text(record.read_text())
    (seat.trusted / 'record').write_text(str(other) + '\n')


def across(name, seat, record):
    return {'turn opens': lambda: open_turn(record),
            'turn ends': lambda: turn_ends(record),
            'record written': lambda: record_written(record),
            'launch replaced': lambda: launch_replaced(seat),
            'record replaced': lambda: record_replaced(seat, record)}[name]


ACROSS = ['turn opens', 'turn ends', 'record written', 'launch replaced', 'record replaced']


@pytest.mark.parametrize('name', ACROSS)
def test_a_change_across_the_admitting_capture_holds(crew, name):
    svc, seat, live, record = crew
    if name == 'turn ends':
        open_turn(record)  # open before the frame, closed after it: the frame was taken while it ran
    live['during'] = across(name, seat, record)
    door = Door(seat)
    reading = door.reading()
    assert door.capture_witness is None
    assert not reading.open and not reading.unseen


@pytest.mark.parametrize('name', ACROSS)
def test_a_change_across_the_capture_after_the_paste_holds_without_the_enter(crew, name):
    svc, seat, live, record = crew
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        live['during'] = across(name, seat, record)
    svc.tmux.paste = paste
    message = send(svc, seat)
    held(live, svc, message, 'after the paste')


@pytest.mark.parametrize('name', ACROSS)
def test_a_change_across_the_capture_before_the_enter_holds_without_the_enter(crew, name, monkeypatch):
    svc, seat, live, record = crew
    real = Door.activity_screen

    def activity_screen(self, *args, **kwargs):
        live['during'] = across(name, seat, record)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Door, 'activity_screen', activity_screen)
    message = send(svc, seat)
    held(live, svc, message, 'before the Enter')


def test_the_witness_is_taken_only_where_an_unseen_reading_could_admit(crew, monkeypatch):
    svc, seat, live, record = crew
    assert witnessed(seat).capture_witness is not None
    monkeypatch.setattr(doormod, 'activity_unseen_reader', lambda name: None)  # every other program
    assert witnessed(seat).capture_witness is None


# Between two captures that are each stable: the read after the paste and the read before the Enter must witness the
# very launch, retained record and closed turn the admitting capture witnessed, unchanged.
@pytest.mark.parametrize('name', ACROSS)
def test_a_change_between_the_admitting_capture_and_the_paste_s_holds_without_the_enter(crew, name):
    svc, seat, live, record = crew
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        if name == 'turn ends':
            open_turn(record)
        across(name, seat, record)()  # now, between captures, never during one
    svc.tmux.paste = paste
    message = send(svc, seat)
    held(live, svc, message, 'after the paste')


@pytest.mark.parametrize('name', ACROSS)
def test_a_change_between_the_paste_s_capture_and_the_enter_s_holds_without_the_enter(crew, name, monkeypatch):
    svc, seat, live, record = crew
    real = Door.activity_screen

    def activity_screen(self, *args, **kwargs):
        if name == 'turn ends':
            open_turn(record)
        across(name, seat, record)()  # between the paste's capture and this one
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Door, 'activity_screen', activity_screen)
    message = send(svc, seat)
    held(live, svc, message, 'before the Enter')


def test_the_admitting_witness_is_pinned_and_unchanged_through_the_enter(crew, monkeypatch):
    svc, seat, live, record = crew
    seen = []
    real = Door.still_unseen

    def still_unseen(self, screen):
        seen.append((self.unseen_witness, self.capture_witness))
        return real(self, screen)
    monkeypatch.setattr(Door, 'still_unseen', still_unseen)
    send(svc, seat)
    # the paste's wait (one frame: the box shows it at once), the read after the paste, the read before the Enter
    assert live['submitted'] == 1 and len(seen) == 3
    pinned = seen[0][0]
    assert pinned is not None and all(both == (pinned, pinned) for both in seen)


NEAREST = {28: PROSE, 64: '  generated last line naming esc to interrupt'}  # a marker nearest the composer: a hold


def test_only_the_unseen_delivery_compares_the_box_on_a_frame_of_unknown_activity(crew):
    """The same frame after a paste, its activity unknown and its box the message: the ordinary comparison rejects it
    for its activity, as before, and so does the delivery's own comparison for any delivery not admitted unseen. Only a
    delivery admitted unseen, whose activity still_unseen checks apart, compares the content, by the ordinary rules."""
    svc, seat, live, record = crew
    text = 'qd > a generated message\nsecond line\n'
    door = Door(seat)
    assert door.reading().unseen and not door.unseen  # read so; not yet a delivery admitted so
    live['box'] = text.rstrip('\n')
    screen = door.screen()
    box = door.harness.box(text)
    assert screen.working is None and screen.box
    held_before = door.held_matches(box, screen)
    assert not door.matches(box, screen) and not door.shown_matches(box, screen)
    door.unseen = True
    assert door.shown_matches(box, screen)
    assert not door.matches(box, screen), 'the ordinary comparison keeps rejecting unknown activity'
    assert door.held_matches(box, screen) == held_before, 'held_matches is not touched'
    assert not door.shown_matches(door.harness.box('other text\n'), screen), 'a wrong box never matches'
    live['box'] = 'qd > a generated message'
    assert not door.shown_matches(box, door.screen()), 'a box still drawing is not yet the message'
    live['box'], live['rows'] = text.rstrip('\n'), {28: '', 64: WORKING}  # a known working (live_working)
    working = door.screen()
    assert working.working is True and door.shown_matches(box, working) == door.matches(box, working)


def test_the_frame_before_the_enter_is_taken_once_and_a_passing_change_holds(crew, monkeypatch):
    """At the normal bound, a frame just before the Enter that has lost its class holds, though the next frame would
    read as admitted: the frame is taken once, and no later frame stands in for it."""
    svc, seat, live, record = crew
    monkeypatch.setattr(doormod, 'BOX_SECONDS', 2.0)
    monkeypatch.setattr(doormod, '_sleep', lambda seconds: None)
    real = Door.activity_screen
    asked = []

    def activity_screen(self, *args, **kwargs):
        asked.append(kwargs.get('seconds', args[0] if args else None))
        live['frames'] = [{'rows': NEAREST}]  # one changed frame, then the frame as admitted
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Door, 'activity_screen', activity_screen)
    message = send(svc, seat)
    held(live, svc, message, 'before the Enter')
    assert asked == [0] and live['frames'] == []


def test_the_paste_s_wait_never_waits_through_a_change_of_class(crew, monkeypatch):
    """While the paste draws, a frame that has lost its class holds at once, though the next frame shows the whole
    message as admitted."""
    svc, seat, live, record = crew
    monkeypatch.setattr(doormod, '_sleep', lambda seconds: None)
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        live['frames'] = [{'box': live['box'].split('\n')[0], 'rows': NEAREST}]  # drawing, and a marker nearest
    svc.tmux.paste = paste
    message = send(svc, seat)
    held(live, svc, message, 'after the paste')
    assert live['frames'] == []


def test_a_box_still_drawing_is_waited_for_and_delivered_once(crew, monkeypatch):
    """A box that has not yet drawn the whole message, on frames that keep the evidence, is waited for as before."""
    svc, seat, live, record = crew
    monkeypatch.setattr(doormod, '_sleep', lambda seconds: None)
    real_paste = svc.tmux.paste

    def paste(*args):
        real_paste(*args)
        rows = live['box'].split('\n')
        live['frames'] = [{'box': rows[0]}, {'box': '\n'.join(rows[:2])}]
    svc.tmux.paste = paste
    message = send(svc, seat)
    assert live['pasted'] == live['submitted'] == 1 and live['frames'] == []
    assert svc.attempts.latest()[message.id] == 'pending'


def test_evidence_lost_in_the_paste_s_wait_holds_though_the_same_frame_would_pass_again(crew, monkeypatch):
    """The whole message shown at once, on a frame whose first evidence check fails (a read that refuses once): the
    paste is held after the paste, never submitted or cleared, though that same frame passes when evaluated."""
    svc, seat, live, record = crew
    real = Door.still_unseen
    checked = []

    def still_unseen(self, screen):
        passes = real(self, screen)
        checked.append((screen.box if screen is not None else None, passes))
        return False if len(checked) == 1 else passes  # refused once, then as the frame reads
    monkeypatch.setattr(Door, 'still_unseen', still_unseen)
    message = send(svc, seat)
    held(live, svc, message, 'after the paste')
    assert checked == [(live['box'], True)], 'the frame would pass, and is never evaluated again'
