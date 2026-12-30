"""Generated 318 by 71 crew layouts on a stand-in pane. Only the ordinary Door reads the box."""
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import compaction, door, idle, pending, post
from quarterdeck.door import Door
from quarterdeck.harness.codex import NOTE_TAIL, PLACEHOLDER, QUEUE_HINT, UNFRAMED_FOOTER
from quarterdeck.harness.types import Screen
from .test_door_unseen_activity import open_turn, row
from .test_pending_delivery import input_row, setup  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

WORKING = '• Working (1m 05s • esc to interrupt)'
ONE = ' · 1 background terminal running' + NOTE_TAIL
TWO = ' · 2 background terminals running' + NOTE_TAIL
RIGHT = '⚠ 1 warning · v2 in view'
CLOCK = '▸ Worked for 2m 07s • 4:31 PM'
REPLY_CLOCK = '▸ Worked for 12m 3s • 10:31 PM'
STATUS = '  GPT-6.3 Astra high · ~/example · '
HEADER = 'qd > ' + 'h' * 44
FOLDED = HEADER + '\n' + 'x' * 1400 + '\n'
INLINE = HEADER + '\n' + 'b' * 278 + '\n'
# First cut after IS, with a known prefix of 12 cells before an unknown dash. Second
# after AL, with five cells before the next space. 305+1+12 and 310+1+5 both exceed 315.
WRAP = ['a' * 304 + ':', 'abcd.ef:1234–5678 ' + 'z' * 292, 'abcde ' + 'q' * 28]


def wrapped(parts):
    return HEADER + 'hh\n' + ' '.join(parts) + '\n'


def check_rows(screen, start, widths):
    rows = screen.text.splitlines()
    assert len(rows) == 71 and len(rows[70]) == 317
    assert [len(line.rstrip(' ')) for line in rows[start:70]] == widths
    assert all(len(line) == 318 for line in rows[start:70])


def layout(live):
    lines = [' '] * 71
    lines[6], lines[24] = '› previous input', '› another input'
    lines[15] = lines[32] = CLOCK
    lines[63], lines[64] = ' ' * 101, ' ' * 97
    active, draft = live['active'], live['box']
    lines[66:69] = ['', '› ' + PLACEHOLDER, '']
    start = 67
    if draft:
        if live['fold']:
            lines[67] = f'› [Pasted Content {len(draft) + 1} chars]'
        else:
            header, *body = draft.split('\n')
            body = live.get('visual', body)
            start = 66 - len(body)
            lines[start:68] = ['› ' + header, *['  ' + part for part in body], '']
    pad_from = start - 1
    if active:
        pad_from = start - 4
        if not draft:
            pad_from = 59
            lines[32] = ''  # one earlier clock on the measured working layout
            lines[59:63] = ['  ' + 'd' * 292, '', 'r' * 81, '']
            lines[63], lines[64] = WORKING + ONE, '  ' + 'd' * 120
        elif live.get('detail'):
            lines[63], lines[64] = WORKING.replace('Working', 'g' * 15), '  ' + 'd' * 26
        else:
            lines[start - 3] = live.get('head', WORKING) + live.get('note', '')
        lines[start - 2] = ''
    elif live.get('reply'):
        lines[15] = lines[32] = ''
        pad_from = start - 8
        bullet, continuation = live.get('widths', (137, 187))
        lines[pad_from:start] = ['', live.get('clock', REPLY_CLOCK), '', '• '.ljust(bullet, 'r'),
                                 '', '  '.ljust(continuation, 'd'), '', '']
    elif draft and live.get('fold_reply'):
        pad_from = 62
        lines[62:67] = [CLOCK, '', '• generated final line', '', '']
    elif draft and live.get('history'):
        pad_from = 63
        lines[64] = '  '.ljust(live['history'], 'g')
    lines[69] = STATUS.ljust(live['status'], 's')
    lines[70] = (QUEUE_HINT.ljust(317) if draft and active
                 else ('' if draft else UNFRAMED_FOOTER).ljust(293) + RIGHT)
    for at in range(pad_from, 70):
        lines[at] = lines[at].ljust(318)
    if active and draft:
        if live.get('short'):
            lines[start - 3] = lines[start - 3].rstrip(' ')
        lines[start - 2] = ' ' * live.get('gap', 318)
    for at, value in live['changes'].items():
        lines[at] = value
    return '\n'.join(lines) + '\n'


@pytest.fixture
def plain(setup, monkeypatch):  # noqa: F811 -- imported stand-in fixture
    svc, seat, live, record = setup
    file = seat.trusted / 'launch.json'
    launch = json.loads(file.read_text())
    launch.update(at=(post.now() - timedelta(minutes=10)).isoformat(), version='0.180.0')
    file.write_text(json.dumps(launch))
    live.update(pane=replace(live['pane'], width=318, height=71), active=False, status=63,
                fold=False, changes={}, reads=0)
    earlier = post.now() - timedelta(minutes=5)
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_started', 'turn_id': 'first'}, earlier))
    input_row(record, 'a generated earlier input', earlier)
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_complete', 'turn_id': 'first'}, earlier + timedelta(seconds=30)))
    assert seat.record() == record

    def capture(*args, **kwargs):
        if live['pasted']:
            live['reads'] += 1
            if change := live.get('after'):
                change(live)
        text = layout(live)
        if during := live.pop('during', None):
            during()
        return text

    svc.tmux.capture = capture
    monkeypatch.setattr(door, 'BOX_SECONDS', 0.0)
    monkeypatch.setattr(door, 'PASTE_SHOWN_SECONDS', 0.0)
    return setup


@pytest.mark.parametrize('active, payload, options', [
    (False, INLINE, dict(status=67, reply=True, widths=(138, 183))),
    (True, FOLDED, dict(status=67, fold=True)),
    (True, FOLDED, dict(status=67, fold=True, note=ONE)),
    (True, FOLDED + 'more\n', dict(status=67, fold=True, note=ONE)),
    (True, FOLDED, dict(status=67, fold=True, detail=True)),
    (True, wrapped(WRAP), dict(visual=WRAP, short=True, gap=1)),
    (False, FOLDED, dict(fold=True)),
    (False, FOLDED + 'another\n', dict(fold=True)),
])
def test_eight_pastes_read_before_and_after_and_again_at_submit(plain, active, payload, options):
    svc, seat, live, record = plain
    live.update(active=active, **options)
    if active:
        open_turn(record)
    d = Door(seat)
    before = d.screen()
    assert type(before) is Screen and before.box == '' and before.working is active and not before.shows
    assert seat.harness.screen(before.text).box is None
    assert d.deliver(payload, confirm=False).result == 'typed'
    assert not d.unread and not d.unseen
    assert live['pasted'] == live['submitted'] == 1 and live['reads'] >= 2
    for shown in (d.after_paste, d.submit_frame):
        assert type(shown) is Screen and shown.working is active and shown.box
        assert seat.harness.box(payload).matches(shown.box, 315)
        assert shown.box == d.after_paste.box
    if payload == INLINE:
        check_rows(d.after_paste, 58, [30, 0, 138, 0, 183, 0, 0, 51, 280, 0, 0, 67])
    if 'visual' in options:
        assert [len(part.rstrip(' ')) for part in d.after_paste.box.splitlines()] == [51, 305, 310, 34]


@pytest.mark.parametrize('case', ['fits', 'count', 'header', 'body', 'missing', 'changed', 'note', 'resized', 'launch'])
def test_read_admission_never_submits_a_mismatch_or_falls_back_to_unread(plain, case):
    svc, seat, live, record = plain
    parts = [*WRAP[:2], 'abcd ' + 'q' * 29] if case == 'fits' else WRAP
    live.update(active=True, visual=parts, fold=case in ('count', 'note'), short=True, gap=1)
    open_turn(record)

    def change(frame):
        if case == 'header':
            frame['changes'][63] = ('› qd > ' + 'j' * 46).ljust(318)
        if case == 'body' or (case == 'changed' and frame['reads'] == 2):
            frame['changes'][66] = '  different'.ljust(318)
        if case == 'count':
            frame['box'] += 'x'
        if case == 'missing':
            frame['changes'][70] = ' ' * 317
        if case == 'resized':
            frame['pane'] = replace(frame['pane'], width=319)
        if case == 'launch':
            file = seat.trusted / 'launch.json'
            file.write_text(json.dumps(dict(json.loads(file.read_text()), at=post.now().isoformat())))
        if case == 'note':
            frame['changes'][64] = (WORKING + ONE[:-1]).ljust(318)

    live['after'] = change
    d = Door(seat)
    assert d.deliver(FOLDED if live['fold'] else wrapped(parts), confirm=False).result == 'blind'
    assert live['pasted'] == 1 and not live['submitted'] and not d.unread and not d.unseen
    if case == 'changed':
        assert d.submit_frame.box != d.after_paste.box
    if case == 'fits':
        assert d.after_paste.box and not seat.harness.box(wrapped(parts)).matches(d.after_paste.box, 315)


@pytest.mark.parametrize('active', (True, False))
@pytest.mark.parametrize('body', [
    ['  heading', '', '1 background terminal running', 'another line'],
    ['a' * 310, 'still too long'],
])
def test_inline_rows_are_message_content_at_any_measured_offset(plain, active, body):
    svc, seat, live, record = plain
    live.update(active=active, visual=body)
    if active:
        open_turn(record)
    # Two visual rows here are one logical line. The four-row body has hard newlines.
    payload = HEADER + '\n' + (' ' if len(body) == 2 else '\n').join(body) + '\n'
    d = Door(seat)
    assert d.deliver(payload, confirm=False).result == 'typed'
    assert d.after_paste.working is active and d.submit_frame.box == d.after_paste.box
    assert not d.unread and live['pasted'] == live['submitted'] == 1


def test_service_keeps_record_confirmation_after_a_read_delivery(plain, monkeypatch):
    svc, seat, live, record = plain
    message = svc.store.new('order', 'generated', seat.name, 'first line\nsecond line')
    svc.deliver(seat, [message])
    [proof] = pending.active(seat)
    assert proof.data['phase'] == 'submitted' and not proof.data.get('unread')
    assert svc.attempts.latest()[message.id] == 'pending'
    later = post.now() + timedelta(seconds=pending.WAIT_SECONDS + 5)
    monkeypatch.setattr(post, 'now', lambda: later)
    input_row(record, post.typed([message]), later)
    pending.one_look(svc, seat)
    assert svc.attempts.latest()[message.id] == 'delivered'
    assert live['pasted'] == live['submitted'] == 1


@pytest.mark.parametrize('changes', [
    {15: '', 32: ''}, {60: 'extra'}, {66: ' '}, {68: '─' * 318}, {20: WORKING},
    {64: '  1 background terminal running'}, {64: QUEUE_HINT}, {64: '  ↳ generated item'},
    {69: STATUS.replace('high', 'high fast').ljust(318)}, {69: STATUS.replace('high', 'low').ljust(318)},
    {70: UNFRAMED_FOOTER.ljust(317)}, {70: UNFRAMED_FOOTER.ljust(294) + RIGHT},
])
def test_other_rows_supply_no_rest(plain, changes):
    svc, seat, live, record = plain
    live['changes'] = changes
    assert not idle.at_rest(Door(seat).screen())


@pytest.mark.parametrize('change', ['resized', 'mode', 'process', 'launch', 'record', 'missing', 'older', 'larger'])
def test_only_the_same_live_launch_retained_record_and_size(plain, change, monkeypatch):
    svc, seat, live, record = plain
    if change == 'record':
        live['during'] = lambda: open_turn(record)
    elif change == 'missing':
        monkeypatch.setattr(seat, 'lookup_record', lambda: None)
    elif change in ('launch', 'older'):
        file = seat.trusted / 'launch.json'
        launch = json.loads(file.read_text())
        if change == 'older':
            file.write_text(json.dumps(dict(launch, version='0.177.1')))
        else:
            live['during'] = lambda: file.write_text(json.dumps(dict(launch, at=post.now().isoformat())))
    elif change == 'larger':
        live['pane'] = replace(live['pane'], width=319, height=77)
        svc.tmux.capture = lambda *a, **k: '\n' * 6 + layout(live)
    else:
        fields = dict(resized=dict(width=319), mode=dict(in_mode=True), process=dict(pid=456))[change]
        live['during'] = lambda: live.update(pane=replace(live['pane'], **fields))
    assert Door(seat).screen().box is None


def gate(svc, seat, reading):
    request = svc.store.new('order', 'generated', seat.name, 'prepare a handoff')
    data = dict(request=request.to_json(), generation=1, source='generated')
    data['ready'] = compaction.binding(seat, data, reading)
    return data


def test_working_can_arm_while_posting_but_the_gate_waits_for_the_closed_turn(plain):
    svc, seat, live, record = plain
    live.update(active=True, status=67)
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_started', 'turn_id': 'posting'}, post.now()))
    input_row(record, 'generated input', post.now())
    reading = seat.harness.compactions(record)
    assert reading.state.turn_open and not reading.complete
    data = gate(svc, seat, reading)
    active = Door(seat).screen()
    assert active.working is True and active.box == ''
    check_rows(active, 59, [294, 0, 81, 0, 100, 122, 0, 0, 26, 0, 67])
    assert seat.harness.background(active, '0.180.0') is None
    assert compaction._arm_word(seat, data, record, reading, active) is None
    assert compaction.obstruction(seat, data, record, reading) == 'waiting for exact recorded turn completion'
    live.update(active=False, reply=True, status=63)
    assert Door(seat).screen().box is None  # the nearby clock cannot close an open turn
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_complete', 'turn_id': 'posting'}, post.now()))
    reading = seat.harness.compactions(record)
    assert reading.complete and not reading.state.turn_open
    finished = Door(seat).screen()
    check_rows(finished, 59, [0, 30, 0, 137, 0, 187, 0, 0, 26, 0, 63])
    assert idle.at_rest(finished)
    assert compaction.obstruction(seat, data, record, reading) is None
    assert data['witness'] == idle.RECORD
    assert svc.handoff_quiet(seat, reading.state, None) is None
    live.update(active=True)
    assert compaction.obstruction(seat, data, record, reading)
    assert svc.handoff_quiet(seat, reading.state, None)[0] == 'box'


@pytest.mark.parametrize('reply', [False, True])
def test_closed_quiet_never_settles_unknown_tools_at_the_gate(plain, monkeypatch, reply):
    svc, seat, live, record = plain
    live.update(reply=reply)
    state = replace(seat.harness.state(record), pending_tools=None)
    monkeypatch.setattr(seat.harness, 'state', lambda record: state)
    reading = replace(seat.harness.compactions(record), state=state)
    assert reading.complete
    data = gate(svc, seat, reading)
    d = Door(seat)
    finished = d.screen()
    assert idle.at_rest(finished) and d.closed_quiet()
    assert seat.harness.background(finished, '0.180.0') is None
    assert compaction._arm_word(seat, data, record, reading, finished) is None
    assert idle.reading(seat).hold.dimension == 'tools-unknown'
    assert compaction.obstruction(seat, data, record, reading).startswith(compaction.GATE_UNKNOWN)
    assert data['manual']


def test_a_draft_stays_occupied_and_no_clock_overrides_independent_holds(plain, monkeypatch):
    svc, seat, live, record = plain
    closed = seat.harness.state(record)
    for fields in (dict(queue_error='generated'), dict(queued=('generated',)), dict(pending_tools=('tool',)),
                   dict(turn_open=None), dict(open_tool='tool'), dict(completed_turns=())):
        monkeypatch.setattr(seat.harness, 'state', lambda record, fields=fields: replace(closed, **fields))
        assert Door(seat).screen().box is None
    live['box'] = INLINE.rstrip('\n')
    shown = Door(seat).screen()
    assert shown.box and shown.working is None
    assert not Door(seat).reading(shown).open


@pytest.mark.parametrize('status, parts, options', [
    (67, ['a' * 315, 'b' * 11 + ' ' + 'c' * 297, 'd' * 13 + ': ' + 'e' * 125], dict(short=True, gap=1)),
    (67, ['a' * 313, 'bbbb ' + 'c' * 306 + ':', 'd' * 9 + ' ' + 'e' * 299, 'ffffff gggg'], {}),
    (67, ['a' * 315, 'bbbbbbb ' + 'c' * 138], {}),
    (67, ['a' * 310 + '-', 'a1b2cd ' + 'e' * 254], dict(note=TWO)),
    (63, ['a' * 315, 'bbb ' + 'c' * 304, 'dddddd: ' + 'e' * 29], dict(note=ONE, gap=55)),
    (63, ['a' * 314, 'bbbbbb: ' + 'c' * 17], dict(head=WORKING.replace('Working', 't' * 25))),
])
def test_other_measured_inline_cuts_and_activity(plain, status, parts, options):
    svc, seat, live, record = plain
    open_turn(record)
    live.update(active=True, status=status, visual=parts, **options)
    hyphen = parts[0].endswith('-')
    header = HEADER + ('hh' if hyphen or status == 63 else 'h')
    payload = header + '\n' + ('' if hyphen else ' ').join(parts) + '\n'
    d = Door(seat)
    assert d.deliver(payload, confirm=False).result == 'typed'
    assert not d.unread and live['pasted'] == live['submitted'] == 1
    assert d.after_paste.working and d.submit_frame.box == d.after_paste.box
    if hyphen:
        assert not seat.harness.box(header + '\n' + ''.join(parts).replace('-', '') + '\n').matches(
            d.after_paste.box, 315)


@pytest.mark.parametrize('status, lines, history, note', [
    (67, 4, 0, ''), (67, 7, 0, ''), (67, 9, 114, ''), (67, 2, 50, ''),
    (67, 26, 0, ONE), (67, 47, 0, ONE), (63, 2, 67, ''), (63, 2, 0, ONE),
    (67, 2, 186, ''),
])
def test_other_measured_folds_and_transcript_extent(plain, status, lines, history, note):
    svc, seat, live, record = plain
    if not history:
        open_turn(record)
    live.update(active=not history, fold=True, status=status, note=note)
    live['after'] = lambda frame: frame.update(history=history)
    d = Door(seat)
    payload = FOLDED + 'another line\n' * (lines - 2)
    assert d.deliver(payload, confirm=False).result == 'typed'
    assert not d.unread and live['pasted'] == live['submitted'] == 1
    assert d.after_paste.working is (not history)
    assert d.submit_frame.box.strip() == f'[Pasted Content {len(payload)} chars]'


@pytest.mark.parametrize('width, height', [(318, 71), (319, 77)])
def test_framed_crew_background_still_has_its_own_witness(plain, width, height):
    from .test_codex_background_180_crew import text
    from quarterdeck.harness.codex_screen_forms import BackgroundCapture
    svc, seat, live, record = plain
    live['pane'] = replace(live['pane'], width=width, height=height)
    svc.tmux.capture = lambda *a, **k: text(width, height)
    shown = Door(seat).screen()
    assert isinstance(shown, BackgroundCapture)
    assert seat.harness.background(shown, '0.180.0') == ()


def test_earlier_plain_rest_keeps_its_existing_reading(plain):
    from .test_codex_plain_rest import rows
    from quarterdeck.harness.codex_screen_forms import PlainRestCapture
    svc, seat, live, record = plain
    file = seat.trusted / 'launch.json'
    file.write_text(json.dumps(dict(json.loads(file.read_text()), version='0.177.1')))
    live['pane'] = replace(live['pane'], width=319, height=77)
    svc.tmux.capture = lambda *a, **k: '\n'.join(rows()) + '\n'
    shown = Door(seat).screen()
    assert isinstance(shown, PlainRestCapture) and idle.at_rest(shown)


def test_turn_finishing_between_empty_and_fold_needs_its_own_record_proof(plain):
    svc, seat, live, record = plain
    live.update(active=True, status=67, fold=True)
    open_turn(record)
    input_row(record, 'a new input', post.now())
    paste = svc.tmux.paste

    def finish(*args):
        paste(*args)
        with record.open('a') as stream:
            stream.write(row('event_msg', {'type': 'task_complete'}, post.now()))
        live.update(active=False, history=114)

    svc.tmux.paste = finish
    d = Door(seat)
    assert d.screen().working
    assert d.deliver(FOLDED, confirm=False).result == 'typed'
    assert d.after_paste.working is False and d.submit_frame.box == d.after_paste.box
    assert not d.unread and live['submitted'] == live['pasted'] == 1


def test_only_the_latest_completion_can_prove_the_finished_form(plain, monkeypatch):
    svc, seat, live, record = plain
    state = seat.harness.state(record)
    previous = state.completed_turns[-1]
    later = replace(previous, started=previous.ended + timedelta(seconds=1),
                    ended=previous.ended + timedelta(seconds=3))
    monkeypatch.setattr(seat.harness, 'state', lambda path: replace(state, completed_turns=(previous, later)))
    d = Door(seat)
    assert d.screen().box is None
    assert d.closed_quiet() and not d.closed_quiet(latest=True)


@pytest.mark.parametrize('second, head', [(True, ''), (False, 'qd > generated notice\n')])
def test_preserve_extra_headers_reply_line_and_interior_whitespace(plain, second, head):
    svc, seat, live, record = plain
    message = svc.store.prepare('order', 'generated', seat.name, '  first\n\nnext   word')
    payload = head + post.typed([message], second=(message.id,) if second else ())
    d = Door(seat)
    assert d.deliver(payload, confirm=False).result == 'typed'
    assert not d.unread and d.submit_frame.box == d.after_paste.box
    assert [part.rstrip(' ') for part in d.submit_frame.box.split('\n')] == payload.splitlines()
    changed = payload.replace('next   word', 'next word')
    assert not seat.harness.box(changed).matches(d.submit_frame.box, 315)


@pytest.mark.parametrize('head', [WORKING + TWO, WORKING.replace('Working', 'g' * 71)])
def test_both_synthetic_101_cell_headings_are_work_only(plain, head):
    # The earlier 101/76 measurement cannot distinguish a task title from a terminal note.
    svc, seat, live, record = plain
    live.update(active=True, status=67, changes={63: head.ljust(318), 64: ('  ' + 'd' * 74).ljust(318)})
    shown = Door(seat).screen()
    check_rows(shown, 63, [101, 76, 0, 0, 26, 0, 67])
    assert shown.box == '' and shown.working is True
    assert not idle.at_rest(shown) and seat.harness.background(shown, '0.180.0') is None


@pytest.mark.parametrize('note', [ONE[:-1], ONE[:-3] + '…', TWO + ' more', TWO.replace('2', '3')])
def test_only_a_complete_measured_note_reads_on_the_empty_working_layout(plain, note):
    svc, seat, live, record = plain
    live.update(active=True, changes={63: (WORKING + note).ljust(318)})
    assert Door(seat).screen().box is None


@pytest.mark.parametrize('at, value', [
    (26, '  earlier terminal mention'), (59, 'extra'), (60, CLOCK.replace('07s', '60s')),
    (60, CLOCK.replace('4:31', '14:31')), (61, 'extra'), (62, '  not a bullet'), (62, '• ' + 'a' * 317),
    (62, '• uncertain\u0301'), (63, 'extra'), (64, '   extra indent'), (64, '• another bullet'),
    (64, '  uncertain\u0301'), (65, 'extra'), (69, STATUS + 'title\u0301'), (69, STATUS.ljust(319, 's')),
])
def test_completed_reply_needs_the_whole_suffix_and_clear_history(plain, at, value):
    svc, seat, live, record = plain
    live.update(reply=True, changes={at: value.ljust(318)})
    assert Door(seat).screen().box is None


def test_resting_fold_with_the_last_bullet_above_the_gap(plain):
    svc, seat, live, record = plain
    live.update(fold=True, fold_reply=True, box=FOLDED.rstrip('\n'))
    d = Door(seat)
    # The short reply was measured above an occupied fold only.
    box = seat.harness.box(FOLDED)
    shown = d.box_shows(box, seconds=0)
    check_rows(shown, 62, [29, 0, 22, 0, 0, 29, 0, 63])
    assert shown.working is False and d.shown_matches(box, shown)
    assert not d.reading(shown).open


@pytest.mark.parametrize('at, value', [(58, ''), (59, 'extra'), (60, '  no bullet'), (61, 'extra'),
                                       (62, '• wrong class'), (62, '  uncertain\u0301'), (63, 'extra'),
                                       (20, '  earlier terminal mention')])
def test_unproved_inline_gap_is_held_after_read_admission(plain, at, value):
    svc, seat, live, record = plain
    live.update(status=67, reply=True, widths=(138, 183),
                after=lambda frame: frame['changes'].update({at: value.ljust(318)}))
    d = Door(seat)
    assert d.deliver(INLINE, confirm=False).result == 'blind'
    assert not d.unread and live['pasted'] == 1 and live['submitted'] == 0


@pytest.mark.parametrize('payload, visual, start', [
    (INLINE, None, 65),
    (wrapped(WRAP), WRAP, 63),
    (HEADER + '\nfirst\nsecond\nthird\nfourth\n', None, 62),
    (FOLDED, None, 67),
])
@pytest.mark.parametrize('clock, widths, status', [
    (REPLY_CLOCK, (137, 187), 63),
    (REPLY_CLOCK, (138, 183), 67),
    (CLOCK, (136, 186), 64),
    ('▸ Worked for 4m 8s • 9:06 AM', (9, 315), 93),
    ('▸ Worked for 18m 12s • 12:05 PM', (246, 36), 318),
])
def test_same_reply_moves_with_the_editor_through_submit(plain, payload, visual, start, clock, widths, status):
    svc, seat, live, record = plain
    live.update(reply=True, widths=widths, clock=clock, status=status, fold=payload == FOLDED)
    if visual:
        live['visual'] = visual
    d = Door(seat)
    empty = d.screen()
    assert idle.at_rest(empty)
    check_rows(empty, 59, [0, len(clock), 0, widths[0], 0, widths[1], 0, 0, 26, 0, status])
    history = empty.text.splitlines()[59:67]
    assert d.deliver(payload, confirm=False).result == 'typed'
    assert live['pasted'] == live['submitted'] == 1 and not d.unread and not d.unseen
    for shown in (d.after_paste, d.submit_frame):
        rows = shown.text.splitlines()
        assert rows[start - 8:start] == history
        assert rows[start].startswith('› ') and rows[69] == empty.text.splitlines()[69]
        assert shown.working is False and seat.harness.box(payload).matches(shown.box, 315)


@pytest.mark.parametrize('at', [60, 62, 64, 69])
def test_missing_padding_is_not_an_alternate_width(plain, at):
    svc, seat, live, record = plain
    live.update(reply=True)
    live['changes'][at] = layout(live).splitlines()[at][:-1]
    assert Door(seat).screen().box is None
