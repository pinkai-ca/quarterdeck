"""The plain 0.180.0 crew box at 318 by 71 after a message whose last line fills it: the editor's cursor row.

Measured by structure on one saved screen (30 Dec 2026, 318 by 71): an inline message's header row, then its last
line, the prefix and exactly the box's 315 columns with one cell of padding, then one more editor row of 318 spaces,
the cursor's own, before the composer's usual blank row. The door's look and qd submit read the box without that
cursor row, in exactly that form, and still match by the box's own wrap. A line one cell short or long, other
padding, a second blank row, text that is not ours, or one character changed across a wrap still never matches. The
framed composer is not this reader's. Held messages are submitted through the pending journal (pending.submit) with
exactly one Enter on a match, none on a mismatch, and never a second paste. Generated layouts on the stand-in pane
of test_codex_crew_composer; the size 319 by 77 is not inferred.
"""

import pytest

from quarterdeck import pending, post
from quarterdeck.door import Door
from quarterdeck.harness import codex_screen_forms as forms

from .test_codex_crew_composer import HEADER, layout, plain, setup  # noqa: F401
from .test_door_unseen_activity import open_turn

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

FULL = 'abcdefghij' * 31 + 'abcde'  # 315 cells: the box's columns at 318
assert len(FULL) == 315
PAYLOAD = HEADER + '\n' + FULL + '\n'
MEASURED_HEADER = 'qd > ' + 'h' * 48  # its row, the prompt mark, a space and this, is the measured 55 cells
WRAPPED_HEAD = 'w' * 200  # a soft wrap: the first row of one logical line, then a full row of 315
WRAPPED_FULL = 'v' * 315


def shown(seat, live, visual, changes=None, payload=PAYLOAD):
    live.update(box=payload.rstrip('\n'), visual=visual, pasted=0)
    live['changes'] = changes or {}
    return Door(seat).screen()


def test_the_measured_rows(plain):
    svc, seat, live, record = plain
    live.update(box=MEASURED_HEADER + '\n' + FULL, visual=[FULL, ''])
    rows = layout(live).splitlines()
    assert rows[64].startswith('› qd > ') and len(rows[64].rstrip(' ')) == 55, 'the measured header row'
    assert rows[65] == '  ' + FULL + ' ' and len(rows[65]) == 318 and len(rows[65].rstrip(' ')) == 317
    assert rows[66] == ' ' * 318 and rows[67] == ' ' * 318


@pytest.mark.parametrize('active', (False, True))
def test_a_full_final_line_is_delivered_and_matched_at_the_look_and_the_submit(plain, active):
    svc, seat, live, record = plain
    live.update(active=active, visual=[FULL, ''])
    if active:  # a working composer takes nothing by the submit key: held, and its draft still reads the same
        open_turn(record)
        from .test_codex_crew_composer import drafted, held
        held(seat, live, PAYLOAD)
        frame = drafted(seat, live, PAYLOAD)
        assert frame.box.split('\n')[1:] == [FULL + ' '] and seat.harness.box(PAYLOAD).matches(frame.box, 315)
        return
    d = Door(seat)
    assert d.deliver(PAYLOAD, confirm=False).result == 'typed'
    assert not d.unread and live['pasted'] == live['submitted'] == 1
    for frame in (d.after_paste, d.submit_frame):
        assert frame.box.split('\n')[1:] == [FULL + ' ']  # the cursor row is not the message's
        assert seat.harness.box(PAYLOAD).matches(frame.box, 315)


def test_a_held_draft_with_a_full_final_line_matches_for_submit(plain):
    svc, seat, live, record = plain
    screen = shown(seat, live, [FULL, ''])
    assert screen.box.split('\n')[1:] == [FULL + ' ']
    assert Door(seat).held_matches(seat.harness.box(PAYLOAD), screen)


def test_ordinary_wrapping_is_unchanged(plain):
    svc, seat, live, record = plain
    body = ['a' * 310, 'still too long']
    payload = HEADER + '\n' + ' '.join(body) + '\n'
    live.update(visual=body)
    d = Door(seat)
    assert d.deliver(payload, confirm=False).result == 'typed'
    assert d.after_paste.box.count('\n') == 2  # header and two wrapped rows, nothing dropped


@pytest.mark.parametrize('name, visual, changes, readable', [
    ('one cell short', [FULL[:-1], ''], {}, True),
    ('a second blank row', [FULL, '', ''], {}, True),
    ('a cursor row with a mark', [FULL, ''], {66: ('  x').ljust(318)}, True),
    ('a cursor row one cell short', [FULL, ''], {66: ' ' * 317}, False),
    ('a full row without its padding cell', [FULL, ''], {65: '  ' + FULL}, False),
    ('a full row with two padding cells', [FULL[:-1], ''], {65: '  ' + FULL[:-1] + '  '}, True),
])
def test_near_misses_keep_the_cursor_row_and_never_match(plain, name, visual, changes, readable):
    """Each against the very message its rows show: only the measured form drops the cursor row. A row out of the
    measured widths is no reading of the plain box at all; every other near miss reads, keeps the row, and never
    matches."""
    svc, seat, live, record = plain
    payload = HEADER + '\n' + visual[0] + '\n'
    screen = shown(seat, live, visual, changes, payload)
    assert (screen.box is not None) is readable, name
    assert not Door(seat).held_matches(seat.harness.box(payload), screen), name
    if readable:
        assert screen.box.split('\n')[-1] == changes.get(66, ' ' * 318)[2:], "the last editor row is kept"


def test_one_character_changed_across_the_wrap_never_matches(plain):
    svc, seat, live, record = plain
    changed = FULL[:-1] + 'z'
    screen = shown(seat, live, [changed, ''])
    assert screen.box.split('\n')[1:] == [changed + ' ']
    assert not Door(seat).held_matches(seat.harness.box(PAYLOAD), screen)


def test_one_character_changed_across_a_soft_wrap_never_matches(plain):
    """One logical line wrapped by the box at a space: its first row, then a full row and the cursor row. The
    character just after the wrap differs on screen; every row keeps its width."""
    svc, seat, live, record = plain
    payload = HEADER + '\n' + WRAPPED_HEAD + ' ' + WRAPPED_FULL + '\n'
    same = shown(seat, live, [WRAPPED_HEAD, WRAPPED_FULL, ''], payload=payload)
    assert same.box.split('\n')[1:] == [WRAPPED_HEAD.ljust(316), WRAPPED_FULL + ' ']
    assert Door(seat).held_matches(seat.harness.box(payload), same)
    changed = 'u' + WRAPPED_FULL[1:]
    screen = shown(seat, live, [WRAPPED_HEAD, changed, ''], payload=payload)
    assert [len(row) for row in screen.box.split('\n')] == [len(row) for row in same.box.split('\n')]
    assert not Door(seat).held_matches(seat.harness.box(payload), screen)


def test_text_that_is_not_ours_never_matches(plain):
    svc, seat, live, record = plain
    live.update(box='qd > something else\n' + FULL, visual=[FULL, ''], pasted=0)
    screen = Door(seat).screen()
    assert screen.box is not None and screen.box.endswith(FULL + ' ')
    assert not Door(seat).held_matches(seat.harness.box(PAYLOAD), screen)


def test_the_rule_alone():
    rows = [' ' * 318] * 64 + [('› ' + HEADER).ljust(318), '  ' + FULL + ' ', ' ' * 318]
    box = HEADER.ljust(316) + '\n' + FULL + ' \n' + ' ' * 316
    assert forms._crew_final_edge(rows, 64, box) == HEADER.ljust(316) + '\n' + FULL + ' '
    assert forms._crew_final_edge(rows, 64, box.rsplit('\n', 1)[0]) == box.rsplit('\n', 1)[0]  # no cursor row
    assert forms._crew_final_edge(rows[:-1] + [' ' * 317], 64, box) == box
    assert forms._crew_final_edge(rows, 64, '[Pasted Content 900 chars]') == '[Pasted Content 900 chars]'


def answer(svc, seat, body):
    """An answer to the seat, as the door types it: its envelope with a terminal LF and no reply footer."""
    message = svc.store.new('answer', 'generated', seat.name, body)
    typed = post.typed([message])
    assert typed.endswith(body + '\n') and typed.count('\n') == 2 and 'reply:' not in typed
    return message, typed


def held(svc, seat, live, message, visual):
    """The door pastes it once and its look holds (a row changed under the paste); then the box shows the message
    as the program draws it, in VISUAL rows, and the journal still holds its proof."""
    live.update(visual=visual)
    live['after'] = lambda frame: frame['changes'].update({66: '  x'.ljust(318)})
    svc.deliver(seat, [message])
    assert live['pasted'] == 1 and live['submitted'] == 0, 'pasted once, never entered by the look'
    live.pop('after')
    live['changes'] = {}
    [proof] = pending.active(seat)
    return proof


@pytest.mark.parametrize('form', ['full final line', 'wrapped full final line', 'ordinary wrap'])
def test_qd_submit_enters_a_held_message_once(plain, form):
    svc, seat, live, record = plain
    body, visual = {
        'full final line': (FULL, [FULL, '']),
        'wrapped full final line': (WRAPPED_HEAD + ' ' + WRAPPED_FULL, [WRAPPED_HEAD, WRAPPED_FULL, '']),
        'ordinary wrap': ('a' * 310 + ' still too long', ['a' * 310, 'still too long']),
    }[form]
    message, typed = answer(svc, seat, body)
    proof = held(svc, seat, live, message, visual)
    assert proof.data['payload'] == typed and live['box'] == typed.rstrip('\n')
    line = pending.submit(svc, seat)
    assert message.short in line and 'refused' not in line, line
    assert live['submitted'] == 1 and live['pasted'] == 1, 'exactly one Enter, no second paste'


@pytest.mark.parametrize('visual', [
    [FULL[:-1] + 'z', ''],  # the last letter of the full line
    [WRAPPED_HEAD, 'u' + WRAPPED_FULL[1:], ''],  # the first letter after a soft wrap
])
def test_qd_submit_never_enters_changed_text(plain, visual):
    svc, seat, live, record = plain
    body = FULL if len(visual) == 2 else WRAPPED_HEAD + ' ' + WRAPPED_FULL
    message, typed = answer(svc, seat, body)
    held(svc, seat, live, message, visual)
    line = pending.submit(svc, seat)
    assert line.startswith('refused: ') and 'not exactly a pending message' in line, line
    assert live['submitted'] == 0 and live['pasted'] == 1, 'no Enter and no second paste'
