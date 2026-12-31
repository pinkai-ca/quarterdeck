"""The plain 0.180.0 crew box at 318 by 71 after a message whose last line fills it: the editor's cursor row.

Measured by structure on one saved screen (30 Dec 2026, 318 by 71): an inline message's header row, then its last
line, the prefix and exactly the box's 315 columns with one cell of padding, then one more editor row of 318 spaces,
the cursor's own, before the composer's usual blank row. The door's look and qd submit read the box without that
cursor row, in exactly that form, and still match by the box's own wrap. A line one cell short or long, other
padding, a second blank row, text that is not ours, or one character changed across a wrap still never matches. The
framed composer is not this reader's. Generated layouts on the stand-in pane of test_codex_crew_composer; the size
319 by 77 is not inferred.
"""

import pytest

from quarterdeck.door import Door
from quarterdeck.harness import codex_screen_forms as forms

from .test_codex_crew_composer import HEADER, layout, plain, setup  # noqa: F401
from .test_door_unseen_activity import open_turn

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

FULL = 'abcdefghij' * 31 + 'abcde'  # 315 cells: the box's columns at 318
assert len(FULL) == 315
PAYLOAD = HEADER + '\n' + FULL + '\n'


def shown(seat, live, visual, changes=None, payload=PAYLOAD):
    live.update(box=payload.rstrip('\n'), visual=visual, pasted=0)
    live['changes'] = changes or {}
    return Door(seat).screen()


def test_the_measured_rows(plain):
    svc, seat, live, record = plain
    live.update(box=PAYLOAD.rstrip('\n'), visual=[FULL, ''])
    rows = layout(live).splitlines()
    assert rows[64].startswith('› qd > ') and rows[65] == '  ' + FULL + ' ' and rows[66] == ' ' * 318
    assert rows[67] == ' ' * 318 and len(rows[65]) == 318


@pytest.mark.parametrize('active', (False, True))
def test_a_full_final_line_is_delivered_and_matched_at_the_look_and_the_submit(plain, active):
    svc, seat, live, record = plain
    live.update(active=active, visual=[FULL, ''])
    if active:
        open_turn(record)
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


@pytest.mark.parametrize('name, visual, changes', [
    ('one cell short', [FULL[:-1], ''], {}),
    ('a second blank row', [FULL, '', ''], {}),
    ('a cursor row with a mark', [FULL, ''], {66: ('  x').ljust(318)}),
    ('a cursor row one cell short', [FULL, ''], {66: ' ' * 317}),
    ('a full row without its padding cell', [FULL, ''], {65: '  ' + FULL}),
    ('a full row with two padding cells', [FULL[:-1], ''], {65: '  ' + FULL[:-1] + '  '}),
])
def test_near_misses_keep_the_cursor_row_and_never_match(plain, name, visual, changes):
    """Each against the very message its rows show: only the measured form drops the cursor row."""
    svc, seat, live, record = plain
    payload = HEADER + '\n' + visual[0] + '\n'
    screen = shown(seat, live, visual, changes, payload)
    if screen.box is not None:  # a row out of the measured widths is no reading at all
        assert not Door(seat).held_matches(seat.harness.box(payload), screen), name


def test_one_character_changed_across_the_wrap_never_matches(plain):
    svc, seat, live, record = plain
    changed = FULL[:-1] + 'z'
    screen = shown(seat, live, [changed, ''])
    assert screen.box.split('\n')[1:] == [changed + ' ']
    assert not Door(seat).held_matches(seat.harness.box(PAYLOAD), screen)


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
