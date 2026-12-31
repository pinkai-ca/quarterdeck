"""Generated plain crew layouts on a stand-in pane. Only the ordinary Door reads the box."""
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import compaction, door, idle, pending, post, post_timer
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


def held(seat, live, payload, speed=None):
    """A working plain crew composer is not treated as queueing: the delivery is withheld for time before any paste,
    with nothing typed, and the service retries it on its tick."""
    d = Door(seat)
    delivery = d.deliver(payload, speed=speed, confirm=False)
    assert delivery.result == 'withheld' and 'working, program does not queue' in delivery.detail, str(delivery)
    assert live['pasted'] == live['submitted'] == 0, 'nothing pasted, no key sent'
    return d


def drafted(seat, live, payload):
    """The same working layout with PAYLOAD drawn in its box (no paste): the reader's own reading of that draft."""
    live['box'] = payload.rstrip('\n')
    shown = Door(seat).screen()
    assert type(shown) is Screen and shown.working is True and shown.box
    assert not Door(seat).reading(shown).open
    return shown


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
    if active:  # held before any paste; the reader still reads the working draft forms
        held(seat, live, payload)
        shown = drafted(seat, live, payload)
        assert seat.harness.box(payload).matches(shown.box, 315)
        if 'visual' in options:
            assert [len(part.rstrip(' ')) for part in shown.box.splitlines()] == [51, 305, 310, 34]
        return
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
    """Read at rest at admission; the turn begins with the paste, so every frame after it is the measured working
    layout with the case's change. A mismatch there is held at the reading after the paste, before the submit check;
    a draft that changes only at the submit frame meets the working hold there. Neither falls back to unread."""
    svc, seat, live, record = plain
    parts = [*WRAP[:2], 'abcd ' + 'q' * 29] if case == 'fits' else WRAP
    live.update(visual=parts, fold=case in ('count', 'note'), short=True, gap=1)

    def change(frame):
        frame['active'] = True  # the turn begins with the paste; the record's own witness is unchanged across a capture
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
    payload = FOLDED if live['fold'] else wrapped(parts)
    d = Door(seat)
    delivery = d.deliver(payload, confirm=False)
    assert delivery.result == 'blind', str(delivery)
    assert live['pasted'] == 1 and not live['submitted'] and not d.unread and not d.unseen
    if case == 'changed':
        assert d.submit_frame.box != d.after_paste.box
        assert 'working, program does not queue; no submit key sent' in delivery.detail, str(delivery)
    else:
        assert d.submit_frame is None, 'held at the reading after the paste: the submit check is never reached'
    if case == 'fits':
        assert d.after_paste.box and not seat.harness.box(payload).matches(d.after_paste.box, 315)


def test_a_draft_that_changes_before_the_submit_key_is_not_submitted(plain):
    """At rest throughout, the check before the submit key still compares the draft with the reading after the paste:
    a draft that changed between them is held, nothing submitted."""
    svc, seat, live, record = plain

    def change(frame):
        if frame['reads'] == 2:
            frame['changes'][66] = '  different'.ljust(318)  # INLINE's one body row on the resting layout
    live['after'] = change
    d = Door(seat)
    delivery = d.deliver(INLINE, confirm=False)
    assert delivery.result == 'blind' and 'composer changed before submit' in delivery.detail, str(delivery)
    assert live['pasted'] == 1 and not live['submitted'] and not d.unread and not d.unseen
    assert d.submit_frame.box != d.after_paste.box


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
    if active:
        held(seat, live, payload)
        assert seat.harness.box(payload).matches(drafted(seat, live, payload).box, 315)
        return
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
    held(seat, live, payload)
    shown = drafted(seat, live, payload)
    assert seat.harness.box(payload).matches(shown.box, 315)
    if hyphen:
        assert not seat.harness.box(header + '\n' + ''.join(parts).replace('-', '') + '\n').matches(shown.box, 315)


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
    payload = FOLDED + 'another line\n' * (lines - 2)
    if not history:  # working: held, and the drafted fold still reads its whole count
        held(seat, live, payload)
        assert drafted(seat, live, payload).box.strip() == f'[Pasted Content {len(payload)} chars]'
        return
    d = Door(seat)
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
    assert Door(seat).screen().working
    held(seat, live, FOLDED)  # while it works nothing is pasted
    with record.open('a') as stream:
        stream.write(row('event_msg', {'type': 'task_complete'}, post.now()))
    live.update(active=False, history=114)
    svc.tmux.paste = paste
    d = Door(seat)
    assert d.deliver(FOLDED, confirm=False).result == 'typed'  # the turn ended: delivered once, by its own record proof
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


# The initial and settled captures have identical bottom rows. A first paste is a
# prediction from the editor and the later plain drafts, exercised here on generated text.
FIRST_STATUS = '  GPT-6.3 Astra high · /' + 'd' * 62
INITIAL = '  ' + 'i' * 17


def first_layout(live):
    width, height = live['size']
    rows = [' '] * height
    start = height - 4
    draft = live['box']
    if not draft:
        rows[-4] = '› ' + PLACEHOLDER
    elif live.get('fold'):
        rows[-4] = f"› [Pasted Content {len(draft) + 1 + live.get('extra', 0)} chars]"
    else:
        header, *body, reply = draft.split('\n')
        parts = [header, *live.get('visual', body), reply]
        start -= len(parts)
        rows[start:-4] = ['› ' + header, *['  ' + part for part in parts[1:]]]
    rows[start - 3] = INITIAL
    rows[-2] = FIRST_STATUS
    rows[-1] = ('' if draft else UNFRAMED_FOOTER).ljust(width - 25) + RIGHT
    for at in range(start - 1, height - 1):
        rows[at] = rows[at].ljust(width)
    for at, text in live['changes'].items():
        rows[at] = text
    return '\n'.join(rows) + '\n'


@pytest.fixture(params=[(318, 71), (319, 77)], ids=['318x71', '319x77'])
def initial(setup, monkeypatch, request):  # noqa: F811 -- imported stand-in fixture
    from quarterdeck import seat as seats, trusted_files
    svc, seat, live, record = setup
    record.unlink()
    (seat.trusted / trusted_files.RECORD).unlink()
    (seat.trusted / trusted_files.READERS).unlink()
    file = seat.trusted / 'launch.json'
    launch = json.loads(file.read_text())
    launch.update(version='0.180.0', at=(post.now() - timedelta(minutes=3)).isoformat(),
                  start='100', records_before=[], argv=['codex', '--no-daemon', '-c', 'a=b', '-m', 'example'])
    file.write_text(json.dumps(launch))
    width, height = request.param
    live.update(pane=replace(live['pane'], width=width, height=height), changes={}, frames=0, reads=0,
                size=request.param, start='100')
    monkeypatch.setattr(seats, 'process_start', lambda pid: live['start'] if pid == 123 else None)
    monkeypatch.setattr(door, 'PASTE_SHOWN_SECONDS', 0.0)
    monkeypatch.setattr(door, 'BOX_SECONDS', 0.0)

    def capture(*args, **kwargs):
        live['frames'] += 1
        if live['pasted']:
            live['reads'] += 1
        if change := live.get('during'):
            change(live)
        return first_layout(live)

    svc.tmux.capture = capture
    return svc, seat, live, record.parent / '2025/01/02/rollout-generated.jsonl'


def ship_order(svc, seat, timer):
    order = svc.store.prepare('order', post.SHIP, seat.name, 'generated input', timer=timer)
    post.write_drop(svc.runtime, order)
    post.file_drops(svc.store, svc.ship)
    message = svc.store.get(order.id)
    assert message.timer == timer
    assert post.Message.from_json((svc.store.dir / f'{order.id}.json').read_text()).timer is None
    return message


def reserve(initial, body):
    svc, seat, live, record = initial
    return reserve_message(svc, seat, svc.store.new('order', 'generated', seat.name, body))


def reserve_message(svc, seat, message):
    text = post.typed([message])
    launch = seat.launched()
    attempt = svc.attempts.open(message, seat.name, launch.pane, launch.pid, launch.at)
    proof = pending.Proof.begin(seat, attempt, text)
    assert proof.same_launch(seat) and proof.data['phase'] == 'prepared' and proof.data['record'] is None
    reader = Door(seat)
    reader.proof = proof
    look = reader.reading()
    assert look.open and not look.unread and not look.unseen and reader.first_capture
    return proof, text


def begin_record(record):
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(row('session_meta', {'id': 'generated', 'cli_version': '0.180.0'}, post.now()))


@pytest.mark.parametrize('case', ['question', 'answer', 'report', 'ack', 'resend', 'changed', 'carried',
                                  'changed-resend', 'ordinary', 'ship', 'timer'])
def test_service_first_transport_uses_its_own_envelope_through_receipt(initial, monkeypatch, case):
    from quarterdeck import brief_change, lifecycle
    svc, seat, live, record = initial
    kind = case if case in ('question', 'answer', 'report', 'ack') else 'order'
    parent = None
    if kind in ('answer', 'report', 'ack'):
        parent = svc.store.new('question' if kind == 'answer' else 'order', seat.name, 'generated', 'generated')
    unread = case not in ('ordinary', 'ship', 'timer')
    if case in ('ship', 'timer'):
        message = ship_order(svc, seat, 'example-daily' if case == 'timer' else None)
    else:
        message = svc.store.new(kind, 'generated', seat.name, 'generated input', re=parent)
    resend = case in ('resend', 'carried', 'changed-resend')
    head = ''
    if case in ('changed', 'carried', 'changed-resend'):
        old, new = 'First line.\n', 'Edited line.\n'
        head = brief_change.compose(seat.name, old, new)
        if case != 'carried':
            brief_change.seed(svc.runtime, seat.name, old)
            path = svc.runtime / 'brief' / f'{seat.name}.md'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(new)
    text = post.line_ends(head) + post.typed([message], second=(message.id,) if resend else ())
    assert (' · timer example-daily' in text) == (case == 'timer')
    if unread:
        # Even after paste the same quiet frame remains. A first-composer read at
        # any point (including the pre-attempt and batch checks) would be wrong.
        frame = first_layout(live)
        svc.tmux.capture = lambda *args, **kwargs: frame
        monkeypatch.setattr(Door, '_first_witness', lambda self: pytest.fail('unexpected first witness'))
    send = svc.tmux.keys

    def enter(*args):
        send(*args)
        assert live['box'] == text.rstrip('\n')
        journal, = pending.active(seat)
        assert journal.data['phase'] == 'submitting' and journal.data['payload'] == text
        assert (journal.data['shown'] is None) == unread
        begin_record(record)
        input_row(record, text, post.now())

    svc.tmux.keys = enter
    if case == 'carried':
        with lifecycle.claim(svc.runtime, seat.name):
            svc._deliver_claimed(seat, [message], resend=True, carried_head=head)
    else:
        svc.deliver(seat, [message], resend=resend)
    assert live['pasted'] == live['submitted'] == 1 and seat.record() == record
    assert svc.attempts.latest()[message.id] == 'delivered' and (message.id, seat.name) not in svc.withheld
    journal, = pending.active(seat, include_terminal=True)
    assert journal.data['phase'] == 'delivered' and journal.data.get('unread', False) == unread
    assert (seat.trusted / door.UNREAD_NOTE).exists() == unread
    if case in ('changed', 'changed-resend'):
        assert brief_change.told(svc.runtime, seat.name) == new


def test_first_question_keeps_the_unread_post_paste_check(initial, monkeypatch):
    from quarterdeck import unread_screen
    svc, seat, live, record = initial
    frame = first_layout(live)
    svc.tmux.capture = lambda *args, **kwargs: frame
    message = svc.store.new('question', 'generated', seat.name, 'generated question')
    monkeypatch.setattr(unread_screen, 'harm', lambda *args: 'generated hold' if live['pasted'] else None)
    svc.deliver(seat, [message])
    assert svc.attempts.latest()[message.id] == 'blind'
    assert live['pasted'] == 1 and not live['submitted'] and not record.exists()


def test_first_composer_choice_ends_with_each_delivery_on_a_reused_door(initial):
    svc, seat, live, record = initial
    d = Door(seat)
    assert d.reading().open and d.first_capture
    message = svc.store.new('question', 'generated', seat.name, 'generated')
    text = post.typed([message])
    launch = seat.launched()
    attempt = svc.attempts.open(message, seat.name, launch.pane, launch.pid, launch.at)
    proof = pending.Proof.begin(seat, attempt, text)

    def stop():
        assert d.first_capture is None
        return False

    result = d.deliver(text, proof=proof, verify=stop)
    assert result.result == 'withheld' and not live['pasted']
    proof.finish(result.result)
    svc.attempts.close(attempt, result.result)
    assert d.reading().open and d.first_capture
    proof, text = reserve(initial, 'generated')
    assert d.deliver(text, proof=proof).result == 'pending'
    assert not d.unread and live['pasted'] == live['submitted'] == 1
    assert d.first_paste is d.first_payload is d.first_reservation is None


@pytest.mark.parametrize('when', ['before', 'after', 'submit', 'disk'])
def test_first_order_cannot_outlive_its_reservation(initial, when):
    svc, seat, live, record = initial
    proof, text = reserve(initial, 'generated')

    def verify():
        if when == 'before' and not live['pasted']:
            proof.save(payload=text + 'changed')
        if when == 'after' and live['pasted']:
            proof.save(since=(post.now() - timedelta(seconds=1)).isoformat())
        return True

    def before_enter(screen, pane):
        if when == 'submit':
            proof.save(payload=text + 'changed')
        if when == 'disk':
            journal, = pending.active(seat)
            journal.save(payload=text + 'changed')
        return True

    d = Door(seat)
    result = d.deliver(text, proof=proof, verify=verify, before_enter=before_enter)
    assert result.result == ('withheld' if when == 'before' else 'blind')
    assert live['pasted'] == int(when != 'before') and not live['submitted'] and not d.unread


@pytest.mark.parametrize('when', ['before', 'after', 'submit'])
@pytest.mark.parametrize('unit', [None, 'example-night'], ids=['missing', 'changed'])
def test_first_timer_rechecks_the_label_at_each_reservation(initial, when, unit):
    svc, seat, live, record = initial
    message = ship_order(svc, seat, 'example-daily')
    proof, text = reserve_message(svc, seat, message)
    label = post_timer.filed(svc.runtime, message)

    def change():
        if unit is None:
            label.unlink()
        else:
            # A different valid label of the same length on the same immutable order.
            data = json.loads(label.read_text())
            data['unit'] = unit
            label.write_text(json.dumps(data))
        assert post_timer.view(svc.runtime, replace(message, timer=None)).timer == unit
        return True

    def verify():
        if when == ('after' if live['pasted'] else 'before'):
            return change()
        return True

    def before_enter(screen, pane):
        assert screen.box and pane == live['pane']
        return change() if when == 'submit' else True

    d = Door(seat)
    result = d.deliver(text, proof=proof, verify=verify, before_enter=before_enter)
    assert result.result == ('withheld' if when == 'before' else 'blind')
    point = dict(before='before paste', after='after paste', submit='before submit')[when]
    assert f'first draft reservation changed {point}' in result.detail
    assert live['pasted'] == int(when != 'before') and not live['submitted'] and not d.unread
    assert live['box'] == ('' if when == 'before' else text.rstrip('\n'))
    assert not record.exists()


@pytest.mark.parametrize('sessions', ['absent', 'empty', 'date'])
def test_first_rest_is_read_only_and_supplies_no_terminal_evidence(initial, sessions):
    svc, seat, live, record = initial
    if sessions == 'absent':
        (seat.home / 'sessions').rmdir()
    if sessions == 'date':
        record.parent.mkdir(parents=True)
    for _ in range(2):
        d = Door(seat)
        screen = d.screen()
        assert type(screen) is Screen and screen.box == '' and screen.working is False and not screen.shows
        native = seat.harness.screen(screen.text)
        assert native.box is None and native.working is None
        width, height = live['size']
        rows = screen.text.splitlines()
        assert len(rows) == height and rows[-16:-5] == [' '] * 9 + [INITIAL, ' ']
        assert [len(line.rstrip(' ')) for line in rows[-5:-1]] == [0, 26, 0, 86]
        assert all(len(line) == width for line in rows[-5:-1]) and len(rows[-1]) == width - 1
        assert d.first_capture and d.capture_witness is None and not d.closed_quiet()
        assert seat.harness.background(screen, '0.180.0') is None
        assert d.reading(screen).open and not d.reading(screen).unread
        assert not (seat.trusted / 'record').exists()


HYPHEN = ['a' * 310 + '-', 'a1b2cd ' + 'e' * 254]


def first_wrap(width):
    # 310 + space + five cells fits exactly at 316. The wrap there takes a six-cell word.
    return WRAP if width == 318 else [*WRAP[:2], 'abcdef ' + 'q' * 27]


@pytest.mark.parametrize('body, visual', [
    ('a' * 278, None), ('a\n\n  b  c', None), ('wrap', None), (''.join(HYPHEN), HYPHEN), ('edge', None),
])
def test_first_order_compares_each_row_and_joins_on_enter(initial, body, visual):
    svc, seat, live, record = initial
    width, height = live['size']
    if body == 'wrap':
        visual = first_wrap(width)
        body = ' '.join(visual)
    if body == 'edge':
        body = 'x' * (width - 3)
        visual = [body, '']
    proof, text = reserve(initial, body)
    if visual:
        live['visual'] = visual
    send = svc.tmux.keys

    def enter(*args):
        send(*args)
        begin_record(record)
        input_row(record, text, post.now())

    svc.tmux.keys = enter
    d = Door(seat)
    assert d.deliver(text, proof=proof).result == 'delivered'
    assert live['pasted'] == live['submitted'] == 1 and not d.unread and not d.unseen
    assert d.after_paste.box == d.submit_frame.box and d.submit_key == 'sent'
    for screen in (d.after_paste, d.submit_frame):
        assert screen.working is False and seat.harness.box(text).matches(screen.box, width - 3)
        assert screen.text.splitlines()[-1] == ' ' * (width - 25) + RIGHT
    assert proof.data['record'] == str(record) and seat.record() == record


@pytest.mark.parametrize('size, extra, expected', [(1000, 0, 'blind'), (1001, 1, 'blind'), (1001, 0, 'pending')])
def test_first_fold_proves_only_the_whole_count(initial, size, extra, expected):
    svc, seat, live, record = initial
    sample = svc.store.new('order', 'generated', seat.name, 'x')
    proof, text = reserve(initial, 'x' * (size - len(post.typed([sample])) + 1))
    assert len(text) == size
    live.update(fold=True, extra=extra)
    d = Door(seat)
    assert d.deliver(text, proof=proof).result == expected
    assert live['pasted'] == 1 and live['submitted'] == int(expected == 'pending')
    assert not d.unread and not d.unseen and not record.exists()


def other_first_forms(width):
    return [
        {-16: ''}, {-8: '  '}, {-7: INITIAL + ' '}, {-7: INITIAL[:-1]}, {-7: '  ' + 'x' * 16 + '\u0301'},
        {-6: ' ' * width}, {-5: ' '}, {-4: ('› ' + PLACEHOLDER).ljust(width - 1)}, {-3: ' ' * (width - 1)},
        {-2: FIRST_STATUS.ljust(width - 1)}, {-2: FIRST_STATUS[:-1].ljust(width)},
        {-2: (FIRST_STATUS + 'd').ljust(width)}, {-2: FIRST_STATUS.replace('high', 'fast').ljust(width)},
        {-2: FIRST_STATUS.replace('Astra', 'Other').ljust(width)}, {-2: (FIRST_STATUS[:-6] + ' · abc').ljust(width)},
        {-2: ' ' * width, -3: FIRST_STATUS.ljust(width)}, {-1: UNFRAMED_FOOTER.ljust(width - 1)},
        {-1: UNFRAMED_FOOTER.ljust(width - 26) + RIGHT + ' '},
        {-1: UNFRAMED_FOOTER.ljust(width - 25) + RIGHT.replace('1', '2')}, {-1: QUEUE_HINT.ljust(width - 1)},
        {15: CLOCK}, {15: '› extra'}, {15: WORKING}, {15: '─' * width}, {15: '  1 background terminal running'},
        {15: FIRST_STATUS}, {15: QUEUE_HINT},
    ]


@pytest.mark.parametrize('case', range(len(other_first_forms(318))))
def test_other_forms_supply_no_first_rest(initial, case):
    svc, seat, live, record = initial
    live['changes'] = other_first_forms(live['pane'].width)[case]
    d = Door(seat)
    assert d.screen().box is None and d.first_capture is None


@pytest.mark.parametrize('case', [
    'pin', 'undated', 'metadata', 'turn', 'partial', 'compressed', 'ambiguous', 'owner', 'registry',
    'journal', 'unreadable', 'stamp', 'missing-start', 'moved-start', 'resumed', 'resume-argv', 'opening',
    'earlier', 'startup', 'unknown-time', 'wrong-version', 'larger', 'mode', 'process', 'pool', 'human',
])
def test_first_rest_requires_positive_launch_and_absence(initial, case, monkeypatch):
    from quarterdeck import trusted_files
    svc, seat, live, record = initial
    file = seat.trusted / 'launch.json'
    launch = json.loads(file.read_text())
    if case in ('undated', 'metadata', 'turn', 'partial', 'compressed', 'ambiguous'):
        begin_record(record)
        if case == 'undated':
            record.write_text('{}\n')
        if case == 'turn':
            input_row(record, 'generated', post.now())
        if case == 'partial':
            record.write_text('{')
        if case == 'compressed':
            record.rename(record.with_suffix('.jsonl.zst'))
        if case == 'ambiguous':
            begin_record(record.with_name('rollout-second.jsonl'))
    elif case in ('pin', 'owner', 'registry', 'journal'):
        path = {'pin': seat.trusted / trusted_files.RECORD, 'owner': seat.home / 'conversations.owned',
                'registry': seat.trusted / trusted_files.READERS, 'journal': seat.trusted / trusted_files.LAUNCHES}
        path[case].write_text(str(record) + '\n')
    elif case == 'unreadable':
        def failed(*args, **kwargs):
            raise OSError('unreadable')
        monkeypatch.setattr('quarterdeck.harness.codex_screen_forms._empty_sessions', failed)
    elif case == 'stamp':
        monkeypatch.setattr(seat, 'launch_stamp', lambda: None)
    elif case == 'human':
        monkeypatch.setitem(svc.ship.sessions, 'bridge', replace(seat.session, human=True))
    else:
        def change(frame):
            updates = {'missing-start': dict(start=None), 'resumed': dict(resume='previous'),
                       'resume-argv': dict(argv=['codex', 'resume', 'previous']),
                       'opening': dict(argv=['codex', '-c', 'a=b', 'prompt']), 'earlier': dict(records_before=['old']),
                       'startup': dict(at=post.now().isoformat()), 'unknown-time': dict(at='2025-01-02T03:04:05'),
                       'wrong-version': dict(version='0.177.1'), 'pool': dict(pool='other')}
            if case in updates:
                file.write_text(json.dumps(dict(launch, **updates[case])))
            elif case == 'moved-start':
                frame['start'] = '101'
            else:
                fields = {'larger': dict(width=320, height=77), 'mode': dict(in_mode=True), 'process': dict(pid=456)}
                frame['pane'] = replace(frame['pane'], **fields[case])
        live['during'] = change
    d = Door(seat)
    assert d.screen().box is None and d.first_capture is None
    if case == 'metadata':
        assert d.first_blocked is None and not (seat.trusted / 'record').exists()


@pytest.mark.parametrize('case', ['no-proof', 'different', 'wrong-order', 'question-proof', 'batch',
                                  'no-lf', 'changed', 'new-record'])
def test_first_paste_needs_the_same_rest_and_prepared_order(initial, case):
    svc, seat, live, record = initial
    proof, text = reserve(initial, 'a generated order')
    if case == 'no-proof':
        proof.finish('withheld')
        proof = None
    if case in ('different', 'wrong-order'):
        text = text.replace('generated order', 'another order')
        if case == 'wrong-order':
            proof.save(payload=text)
    if case in ('question-proof', 'batch'):
        other = svc.store.new('question', 'generated', seat.name, 'generated question')
        if case == 'question-proof':
            proof.save(payload=post.typed([other]))
        else:
            text = post.typed([svc.store.get(proof.data['message']), other])
            proof.save(payload=text)
    if case == 'no-lf':
        text = text.rstrip('\n')
    if case == 'changed':
        live['during'] = lambda frame: frame['changes'].update({-7: '  ' + 'j' * 17}) if frame['frames'] == 3 else None
    if case == 'new-record':
        live['during'] = lambda frame: begin_record(record) if frame['frames'] == 3 else None
    assert Door(seat).deliver(text, proof=proof).result == 'withheld'
    assert not live['pasted'] and not live['submitted']


@pytest.mark.parametrize('when', [1, 2])
@pytest.mark.parametrize('case', ['new-record', 'start', 'width', 'mode', 'queue', 'right', 'initial', 'status',
                                  'different', 'lost'])
def test_first_paste_never_switches_to_unread_or_another_witness(initial, when, case):
    svc, seat, live, record = initial
    width = live['pane'].width
    live['visual'] = first_wrap(width)
    proof, text = reserve(initial, ' '.join(live['visual']))

    def change(frame):
        if frame['reads'] != when:
            return
        if case == 'new-record':
            begin_record(record)
        elif case == 'start':
            frame['start'] = '101'
        elif case in ('width', 'mode'):
            frame['pane'] = replace(frame['pane'], **({'width': width + 1} if case == 'width' else {'in_mode': True}))
        else:
            at, value = {'queue': (-1, QUEUE_HINT.ljust(width - 1)),
                         'right': (-1, ' ' * (width - 25) + RIGHT.replace('v2', 'v3')),
                         'initial': (-12, '  ' + 'j' * 17), 'status': (-2, FIRST_STATUS.replace('d', 'b').ljust(width)),
                         'different': (-8, '  changed'.ljust(width)), 'lost': (-1, ' ' * (width - 1))}[case]
            frame['changes'][at] = value

    live['during'] = change
    d = Door(seat)
    assert d.deliver(text, proof=proof).result == 'blind'
    assert live['pasted'] == 1 and live['submitted'] == 0 and d.submit_key is None
    assert not d.unread and not d.unseen


def test_a_fitting_piece_cannot_move_to_the_next_row_of_the_first_order(initial):
    svc, seat, live, record = initial
    width = live['pane'].width
    parts = [*WRAP[:2], 'abcd ' + 'q' * 29] if width == 318 else WRAP
    proof, text = reserve(initial, ' '.join(parts))
    live['visual'] = parts
    d = Door(seat)
    assert d.deliver(text, proof=proof).result == 'blind'
    assert d.after_paste.box and not seat.harness.box(text).matches(d.after_paste.box, width - 3)
    assert live['pasted'] == 1 and not live['submitted']


def test_first_launch_is_checked_after_the_final_callback(initial):
    svc, seat, live, record = initial
    proof, text = reserve(initial, 'generated')

    def change(screen, pane):
        assert screen.box and pane == live['pane']
        begin_record(record)
        return True

    d = Door(seat)
    assert d.deliver(text, proof=proof, before_enter=change).result == 'blind'
    assert d.submit_frame.box == d.after_paste.box and live['pasted'] == 1 and not live['submitted']


def test_retained_turn_never_inventories_first_launch_records(plain, monkeypatch):
    svc, seat, live, record = plain
    monkeypatch.setattr(Door, '_first_witness', lambda self: pytest.fail('unexpected first-launch probe'))
    assert Door(seat).screen().box == ''


def test_first_reading_cannot_admit_mode_keys(initial):
    svc, seat, live, record = initial
    proof, text = reserve(initial, 'generated')
    assert Door(seat).control_keys(('Enter',), proof, lambda: True).result == 'withheld'
    assert not live['pasted'] and not live['submitted']


def test_empty_paint_can_settle_but_lost_evidence_cannot(initial, monkeypatch):
    svc, seat, live, record = initial
    proof, text = reserve(initial, 'generated')
    monkeypatch.setattr(door, 'PASTE_SHOWN_SECONDS', 2.0)
    monkeypatch.setattr(door, '_sleep', lambda delay: None)

    def redraw(frame):
        if frame['reads'] == 1:
            frame['box'] = ''
        if frame['reads'] == 2:
            frame['box'] = text.rstrip('\n')
            frame['changes'][-1] = ' ' * (frame['pane'].width - 1)
        if frame['reads'] > 2:
            frame['changes'].clear()

    live['during'] = redraw
    d = Door(seat)
    assert d.deliver(text, proof=proof).result == 'blind'
    assert live['reads'] == 2 and live['pasted'] == 1 and not live['submitted']


@pytest.mark.parametrize('case', ['resumed', 'opening', 'prior', 'no-start', 'metadata', 'unknown-argv'])
def test_initial_shape_alone_preserves_ordinary_admission(initial, case):
    svc, seat, live, record = initial
    file = seat.trusted / 'launch.json'
    launch = json.loads(file.read_text())
    if case == 'metadata':
        begin_record(record)
    else:
        changes = {'resumed': dict(resume='earlier'), 'opening': dict(argv=['codex', 'opening']),
                   'prior': dict(records_before=['old']), 'no-start': dict(start=None),
                   'unknown-argv': dict(argv=['codex', '-m'])}
        file.write_text(json.dumps(dict(launch, **changes[case])))
    d = Door(seat)
    reading = d.reading()
    assert d.first_capture is None and d.first_blocked is None
    assert reading.open and reading.unread


@pytest.mark.parametrize('size', [(318, 71), (319, 77)])
def test_retained_launch_cannot_gain_a_first_composer_hold(plain, size):
    svc, seat, live, record = plain
    width, height = size
    live.update(size=size, pane=replace(live['pane'], width=width, height=height))
    svc.tmux.capture = lambda *args, **kwargs: first_layout(live)
    d = Door(seat)
    reading = d.reading()
    assert d.capture_witness and d.first_blocked is None and not d.first_capture
    assert reading.open and reading.unread


@pytest.mark.parametrize('active', [False, True])
def test_later_plain_layouts_remain_limited_to_the_smaller_pane(plain, active):
    svc, seat, live, record = plain
    live.update(active=active, pane=replace(live['pane'], width=319, height=77))
    if active:
        open_turn(record)
    rows = [' '] * 6 + [line.ljust(319) for line in layout(live).splitlines()]
    rows[-1] = UNFRAMED_FOOTER.ljust(294) + RIGHT
    svc.tmux.capture = lambda *args, **kwargs: '\n'.join(rows) + '\n'
    d = Door(seat)
    assert d.screen().box is None and d.capture_witness and not d.first_capture and not d.first_blocked


def test_loss_across_first_capture_holds_only_that_reading(initial):
    svc, seat, live, record = initial
    live['during'] = lambda frame: frame.update(start='changed')
    d = Door(seat)
    screen = d.screen()
    assert d.first_blocked is screen and not d.reading(screen).open
    assert d.reading().unread and d.first_blocked is None


def test_first_witness_does_not_discover_or_publish_a_join(initial, monkeypatch):
    svc, seat, live, record = initial
    monkeypatch.setattr(seat, 'join', lambda **kwargs: pytest.fail('unexpected discovery join'))
    d = Door(seat)
    assert d.screen().box == '' and d.first_capture


@pytest.mark.parametrize('jailed', [False, True])
def test_private_start_bound_and_prepared_probe_order(initial, monkeypatch, jailed):
    from quarterdeck import check, sandbox
    from quarterdeck.seat import TEMPORARY
    svc, seat, live, record = initial
    file = seat.trusted / 'launch.json'
    launch = json.loads(file.read_text())
    native = ['/example/bin/codex', '--no-daemon', '-c', 'developer_instructions="generated"',
              '-c', 'features.local_thread_store_compression=false',
              '-c', 'tools.experimental_request_user_input.enabled=false',
              '-m', 'example', '-c', 'model_reasoning_effort="high"']
    wrapper = ['/example/python', '-I', '-m', 'quarterdeck.jail_environment', '--', 'bwrap',
               '--ro-bind', '/', '/', '--clearenv', '--setenv', 'HOME', '/example/home', '--']
    launch['argv'] = wrapper + native if jailed else native
    assert sandbox.program_argv(launch['argv']) == tuple(native)
    file.write_text(json.dumps(launch))
    (seat.trusted / TEMPORARY).write_text(json.dumps(dict(purpose='generated', harness='codex', pool='test', human=False)))
    started = seat.launched().when

    class Clock(door.datetime):
        elapsed = 59

        @classmethod
        def now(cls, tz=None):
            return (started + timedelta(seconds=cls.elapsed)).astimezone(tz)

    monkeypatch.setattr(door, 'datetime', Clock)
    assert seat.harness.start_seconds == 60 and not check.ready_for_probe(seat, Door(seat))
    Clock.elapsed = 60
    assert check.ready_for_probe(seat, Door(seat))
    body = check._task_body(record.parent / 'proof', 'generated', minimal=True)
    order = svc.store.new('order', 'ship', seat.name, body, subject='qd check minimal')
    text = post.typed([order])
    bound = pending.current_identity(seat)
    attempt = svc.attempts.open(order, seat.name, bound['pane'], bound['pid'], bound['launch'])
    proof = pending.Proof.begin(seat, attempt, text)
    d = Door(seat)
    d.proof = proof
    reading = d.reading()
    assert reading.open and not reading.unread and d.first_capture
    assert d.deliver(text, proof=proof).result == 'pending'
    assert live['pasted'] == live['submitted'] == 1 and not d.unread and not d.unseen


# The first draft as measured on 31 Dec 2026 at both crew sizes, one paste of each form, its rows generated here from
# the saved captures' structure alone (classes, cells and padding; no text of theirs): a banner of three indented rows
# and a seventeen-row block far above, the 19-cell row three rows above the prompt, and the editor at the bottom.
# A body that wraps shows its two rows (314 and 53 cells); a body that fills the box (its columns, the width less
# three) shows that row with one cell of padding and then the cursor's own row of spaces, before the ordinary blank.
FIRST_HEAD = 'qd > ' + 'h' * 46  # the measured 53-cell prompt row
FIRST_WRAP = [' '.join(['a' * 12] * 24) + ' bb', ' '.join(['c' * 8] * 6)]  # 314 and 53 cells; 'c' * 8 cannot fit
FIRST_BANNER = [(2, 28), (5, 68), (2, 24)]  # each row's indent and its cells, indent included
FIRST_BLOCK = [(154, 159), (151, 168), (149, 171), (149, 172), (145, 173), (144, 173), (143, 174), (143, 175),
               (143, 175), (143, 176), (145, 175), (145, 175), (145, 174), (146, 171), (147, 169), (150, 168),
               (158, 166)]
FIRST_BLOCK_TOP = {71: 27, 77: 30}  # its first row, counted from zero
assert [len(row) for row in FIRST_WRAP] == [314, 53]


def first_full(width):
    body = ' '.join(['abcdefg'] * 39) + ' ' + 'wxyz'[:width - 315]  # the box's columns exactly
    assert len(body) == width - 3
    return body


def measured_first(size, box_rows=None, changes=None):
    """The measured first screen at SIZE: the rest, or the draft whose editor rows are BOX_ROWS (unpadded)."""
    width, height = size
    rows = [' '] * height
    rows[1:4] = [' ' * indent + 'b' * (cells - indent) for indent, cells in FIRST_BANNER]
    top = FIRST_BLOCK_TOP[height]
    rows[top:top + len(FIRST_BLOCK)] = [' ' * indent + 'm' * (cells - indent) for indent, cells in FIRST_BLOCK]
    end = start = height - 4
    if box_rows is None:
        rows[end] = '› ' + PLACEHOLDER
    else:
        start = end - len(box_rows)
        rows[start:end + 1] = [*box_rows, '']
    rows[start - 3] = INITIAL
    rows[-2] = FIRST_STATUS
    rows[-1] = ('' if box_rows else UNFRAMED_FOOTER).ljust(width - 25) + RIGHT
    for at in range(start - 1, height - 1):
        rows[at] = rows[at].ljust(width)
    for at, text in (changes or {}).items():
        rows[at] = text
    return '\n'.join(rows) + '\n'


def first_read(size, box_rows, payload):
    from types import SimpleNamespace
    from quarterdeck.harness import codex_screen_forms as forms
    width, height = size
    return forms.first_composer(Screen(measured_first(size, box_rows), None),
                                SimpleNamespace(width=width, height=height), payload)


def first_matches(payload, box, width):
    from quarterdeck.harness.codex import CodexHarness
    return CodexHarness().box(payload).matches(box, width - 3)


@pytest.mark.parametrize('size', [(318, 71), (319, 77)], ids=['318x71', '319x77'])
@pytest.mark.parametrize('form', ['wrap', 'full'])
def test_first_draft_measured_forms_read_and_match(size, form):
    width, height = size
    assert first_read(size, None, None)[0] == ''  # the measured rest
    body_rows = FIRST_WRAP if form == 'wrap' else [first_full(width)]
    payload = FIRST_HEAD + '\n' + ' '.join(body_rows) + '\n'
    shown = ['› ' + FIRST_HEAD, *['  ' + row for row in body_rows], *([''] if form == 'full' else [])]
    screen = measured_first(size, shown).removesuffix('\n').split('\n')
    assert screen[-8].strip() == '' and screen[-9] == ' ' and screen[-10] == INITIAL  # the group moved to -10..-8
    assert screen[-7].startswith('› ') and len(screen[-7].rstrip(' ')) == 53
    if form == 'full':
        assert len(screen[-6]) == width and screen[-6] == '  ' + first_full(width) + ' '
        assert screen[-5] == screen[-4] == ' ' * width
    box, chrome = first_read(size, shown, payload)
    assert len(box.split('\n')) == 1 + len(body_rows), 'only the one cursor row after a full final line goes'
    assert first_matches(payload, box, width)
    assert chrome == (INITIAL, FIRST_STATUS, RIGHT)


@pytest.mark.parametrize('size', [(318, 71), (319, 77)], ids=['318x71', '319x77'])
@pytest.mark.parametrize('case', ['short', 'no-pad', 'short-cursor', 'two-blank', 'changed', 'wrap-cursor',
                                  'interior-missing'])
def test_first_draft_cursor_row_is_taken_only_in_the_measured_form(size, case):
    width, height = size
    full = first_full(width)
    body, rows = full, ['› ' + FIRST_HEAD, '  ' + full, '']
    if case == 'short':
        body = full[:-1]
        rows[1] = '  ' + body
    elif case == 'no-pad':
        body = full + 'q'
        rows[1] = '  ' + body
    elif case == 'two-blank':
        rows.append('')
    elif case == 'changed':
        rows[1] = '  ' + full[:100] + 'Z' + full[101:]
    elif case == 'wrap-cursor':
        body, rows = ' '.join(FIRST_WRAP), ['› ' + FIRST_HEAD, *['  ' + row for row in FIRST_WRAP], '']
    elif case == 'interior-missing':
        body, rows = full + '\nqd > generated footer', ['› ' + FIRST_HEAD, '  ' + full, '  qd > generated footer']
    payload = FIRST_HEAD + '\n' + body + '\n'
    if case == 'short-cursor':
        found = first_read(size, rows, payload)
        assert found is not None
        text = measured_first(size, rows, {height - 5: ' ' * (width - 1)})
        from types import SimpleNamespace
        from quarterdeck.harness import codex_screen_forms as forms
        assert forms.first_composer(Screen(text, None), SimpleNamespace(width=width, height=height), payload) is None
        return
    found = first_read(size, rows, payload)
    assert found is not None, 'the reader still reads the draft; only the comparison decides'
    assert not first_matches(payload, found[0], width)


@pytest.mark.parametrize('size', [(318, 71), (319, 77)], ids=['318x71', '319x77'])
def test_first_draft_interior_full_line_keeps_its_ordinary_blank_row(size):
    width, height = size
    full = first_full(width)
    payload = FIRST_HEAD + '\n' + full + '\nqd > generated footer\n'
    rows = ['› ' + FIRST_HEAD, '  ' + full, '', '  qd > generated footer']
    box, _ = first_read(size, rows, payload)
    assert len(box.split('\n')) == 4 and first_matches(payload, box, width)


@pytest.mark.parametrize('size', [(318, 71), (319, 77)], ids=['318x71', '319x77'])
def test_first_draft_fold_and_other_widths_are_not_the_cursor_rule(size):
    from quarterdeck.harness import codex_screen_forms as forms
    width, height = size
    payload = FIRST_HEAD + '\n' + 'x' * 1000 + '\n'
    chip = f'› [Pasted Content {len(payload)} chars]'
    assert first_read(size, [chip], payload) is None  # a chip stands at the prompt's own row, never above it
    text = measured_first(size, None, {height - 4: chip.ljust(width), height - 1: ' ' * (width - 25) + RIGHT})
    from types import SimpleNamespace
    found = forms.first_composer(Screen(text, None), SimpleNamespace(width=width, height=height), payload)
    assert found[0] == chip[2:].ljust(width - 2), 'the fold proves its count alone, unchanged'
    rows = measured_first(size, ['› ' + FIRST_HEAD, '  ' + first_full(width), '']).removesuffix('\n').split('\n')
    start = height - 7
    box = '\n'.join(row[2:] for row in rows[start:height - 4])
    assert forms._crew_final_edge(rows, start, box, width) == box.rsplit('\n', 1)[0]
    assert forms._crew_final_edge(rows, start, box, width + 2) == box  # an unmeasured width
    if width == 319:  # the later plain reading's own width stays 318 alone
        assert forms._crew_final_edge(rows, start, box) == box


@pytest.mark.parametrize('size', [(318, 71), (319, 77)], ids=['318x71', '319x77'])
def test_first_draft_full_prompt_alone_is_unmeasured(size):
    """A message of one line that fills the prompt row, then a blank: never measured in the first draft, so the box
    keeps that row and the comparison refuses it. The later plain reading's own helper is unchanged at 318."""
    from quarterdeck.harness import codex_screen_forms as forms
    width, height = size
    header = 'qd > ' + 'p' * (width - 8)  # the prompt row is the mark, a space and the box's columns
    payload = header + '\n'
    rows = ['› ' + header, '']
    box, _ = first_read(size, rows, payload)
    assert len(box.split('\n')) == 2 and not first_matches(payload, box, width)
    screen = measured_first(size, rows).removesuffix('\n').split('\n')
    start = height - 6
    kept = '\n'.join(row[2:] for row in screen[start:height - 4])
    assert box == kept
    if width == 318:  # the later helper, called as the later reading calls it, still takes this row as before
        assert forms._crew_final_edge(screen, start, kept) == kept.rsplit('\n', 1)[0]
