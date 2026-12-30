"""A seat's own output on a Codex screen the door cannot read is no sign; a dialog still is (ord-086934). Every frame
here is generated in the shape Codex draws (history cells above a whole bottom pane); none is a captured screen, and
no runtime data is kept. The four incidents of 30 December 2026 are each modelled by its shape alone:
- 09:46, an undo or restore read in the output (its frame was never saved; the later journal frame of 09:47:49 was);
- 09:56, the paste journal's frame: a sign-in read in the output, under a composer holding the paste;
- 09:57, the later saved screen of the same pane;
- 11:07, a numbered list in the output read as a list of choices, with an empty box.
"""

from __future__ import annotations

import pytest

from quarterdeck import unread_screen
from quarterdeck.door import Door
from quarterdeck.harness import transcript_rows
from .test_door_unread_screen import UNREADABLE, crew, send  # noqa: F401 -- a synthetic crew seat on Codex

STATUS = '  gpt-generated xhigh · ~/work · generated thread'
FOOTERS = ('  tab to queue message', '  ← for agents · ? for shortcuts')
ACTIVITY = '• Working (9s • esc to interrupt)'
PASTED = '› [Pasted Content 5515 chars]'

UNDO = ['• I will restore the earlier fixture, revert the stale change,',
        '  then delete the scratch file and undo nothing else.',
        '',
        '    ▸ git restore --staged tests/generated_fixture.py']
SIGN_IN = ['• The door read a sign-in on an unread screen; it was my own text about',
           '  unread signs. No log in, password or api key prompt was shown, and',
           '  no one had to sign in again.']
LIST = ['• REMAINING LIMITS',
        '',
        '  1. The first generated limit stays open until it is measured.',
        '  2. The second generated limit stays open.',
        '  3. The third generated limit stays open.',
        '  4. The fourth generated limit stays open.',
        '  5. The fifth generated limit stays open.']


def frame(history, *, composer='› ', draft=(), status=STATUS, footer=FOOTERS[0]):
    """One generated Codex frame: history cells, the activity row, then the whole bottom pane."""
    return '\n'.join([*history, '', ACTIVITY, '', composer, *draft, '', status, footer]) + '\n'


CASES = {
    'undo at 09:46': frame(UNDO),
    'sign-in at 09:56 under the paste': frame(SIGN_IN, composer=PASTED),
    'sign-in at 09:57, the later screen': frame(SIGN_IN, composer=PASTED, footer=FOOTERS[0]),
    'numbered list at 11:07, empty box': frame(LIST, footer=FOOTERS[1]),
}


@pytest.mark.parametrize('case', list(CASES))
def test_the_seats_own_output_raises_no_sign(case):
    text = CASES[case]
    assert unread_screen.sign('codex', text) is None
    assert unread_screen.harm('codex', text) is None


def test_the_check_after_the_paste_reads_the_same_rows_the_same_way():
    payload = 'a generated report\nits second line'
    text = frame(SIGN_IN + LIST, composer='› a generated report', draft=['  its second line'])
    assert unread_screen.sign('codex', unread_screen.without(text, payload)) is None
    assert unread_screen.sign('codex', text) is None, 'the draft rows under the composer belong to the bottom pane'


def test_a_sign_in_dialog_still_holds():
    dialog = '\n'.join(['', '  Sign in with ChatGPT to continue', '',
                        '  › 1. Sign in with ChatGPT', '    2. Provide your own API key', '',
                        '  Press Enter to continue']) + '\n'
    assert unread_screen.sign('codex', dialog) == 'sign-in'
    assert unread_screen.sign('codex', '\n'.join(SIGN_IN) + '\n' + dialog) == 'sign-in', 'output above it proves nothing'


def test_a_list_of_choices_in_the_bottom_pane_still_holds():
    approval = '\n'.join([*LIST, '', '  Would you like to run the following command?', '',
                          '› 1. Yes, proceed', '  2. No, and tell Codex what to do differently', '',
                          '  Press enter to confirm or esc to cancel']) + '\n'
    assert unread_screen.sign('codex', approval) == 'choices'


@pytest.mark.parametrize('where', ['at column 0 above the composer', 'above the first cell on the frame',
                                   'below the composer', 'in a draft the status row does not close',
                                   'in a user message', 'with no status row'])
def test_a_row_whose_place_is_not_proved_is_read_as_before(where):
    sign = 'Sign in to continue'
    if where == 'at column 0 above the composer':
        text = frame([*UNDO[:2], sign])
    elif where == 'above the first cell on the frame':
        text = frame(['  ' + sign, *LIST])
    elif where == 'below the composer':
        text = frame(LIST, footer='  ' + sign)
    elif where == 'in a draft the status row does not close':
        text = frame(SIGN_IN, draft=['  more draft'], status='  an unmeasured row', footer=FOOTERS[0])
    elif where == 'in a user message':
        text = frame(['› ' + sign, *LIST])
    else:
        text = '\n'.join([*SIGN_IN, '', ACTIVITY, '', '› ', '', '  an unmeasured row']) + '\n'
    assert unread_screen.sign('codex', text) == 'sign-in'


def test_only_codex_has_measured_transcript_rows():
    text = frame(SIGN_IN)
    lines = text.rstrip('\n').split('\n')
    assert transcript_rows.confirmed('codex', lines, {len(lines) - 2}) >= {0, 1, 2}
    for program in ('claude', 'opencode', None):
        assert transcript_rows.confirmed(program, lines, {len(lines) - 2}) == set()
    assert unread_screen.sign('claude', text) == 'sign-in', 'another program reads its rows as before'


def test_the_choice_rows_of_a_list_in_the_output_leave_no_list_mark():
    assert unread_screen.list_mark('codex', CASES['numbered list at 11:07, empty box']) is None


# -- at the door: the check comes before any paste, on the same reading -----------------------------------------------

def door_frame(history):
    """History cells above the fixture's unreadable bottom pane (its composer, a blank row, its status row)."""
    return '\n'.join([*history, '']) + '\n' + UNREADABLE


def test_output_that_talks_of_signs_is_typed_once_and_submitted(crew):  # noqa: F811
    svc, seat, live, record = crew
    live['form'] = door_frame(SIGN_IN + LIST + UNDO)
    reading = Door(seat).reading()
    assert reading.open and reading.unread, 'an unread screen whose rows are its own output'
    send(svc, seat)
    assert live['pasted'] == live['submitted'] == 1, 'pasted once, and the check after the paste lets it through'


def test_a_real_sign_holds_before_any_paste(crew):  # noqa: F811
    svc, seat, live, record = crew
    live['form'] = '\n'.join([*SIGN_IN, '', '  Sign in to continue', '', '  test low unmeasured-word · /work']) + '\n'
    reading = Door(seat).reading()
    assert not reading.open and reading.named_hold and reading.reason == unread_screen.held('sign-in')
    send(svc, seat)
    assert live['pasted'] == live['submitted'] == 0, 'held on the reading that comes before the paste'


def test_a_numbered_list_in_the_output_is_no_menu_at_the_door(crew):  # noqa: F811
    svc, seat, live, record = crew
    live['form'] = door_frame(LIST)
    assert Door(seat).reading().open
    send(svc, seat)
    assert live['pasted'] == live['submitted'] == 1
