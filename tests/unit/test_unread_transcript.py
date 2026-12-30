"""A seat's own output on a Codex screen the door cannot read is no sign; a dialog still is. Every frame
here is generated in the shape Codex draws (history cells above a whole bottom pane); none is a captured screen, and
no runtime data is kept. The four incidents of 30 December 2026 are each modelled by its shape alone:
- first, 09:46: an undo or restore read in the output. Its frame was never saved; the evidence is indirect, the
  later journal frame of 09:47:49;
- second, 09:56: a sign-in read in the output, under a composer holding the paste: the paste journal's frame, and the
  same pane's later save of 09:57;
- third, 10:47: a sign-in read in the output, under a message the seat was given, with nested items and an empty box.
  Its frame was not saved; the later save of 10:50:18 shows its shape;
- fourth, 11:07: a numbered list in the output read as a list of choices, with an empty box.
"""

from __future__ import annotations

import pytest

from quarterdeck import unread_screen
from quarterdeck.door import Door
from quarterdeck.harness import transcript_rows
from .test_door_unread_screen import UNREADABLE, crew, send  # noqa: F401 -- a synthetic crew seat on Codex
from .test_codex_crew_composer import plain  # noqa: F401 -- the measured 0.180.0 crew layout's stand-in pane
from .test_pending_delivery import setup  # noqa: F401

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


GIVEN = ['• I ran the generated check.',
         '    ▸ ran 1 commands',
         '',
         '› qd > report from generated-seat · rep-generated · re ord-generated',
         '  status: the generated fresh start failed twice, and each try asked for a sign-in again.',
         '',
         '  Notes:',
         '',
         '  • a log in prompt did not appear; the api key was never read',
         '  • the generated parser guidance says to authenticate only once',
         '',
         '    ▸ ran 2 commands']
PLACEHOLDER = '› Ask Codex to do anything'

CASES = {
    'first, 09:46 undo (indirect: the 09:47:49 journal shape)': frame(UNDO),
    'second, 09:56 sign-in under the paste (journal frame)': frame(SIGN_IN, composer=PASTED),
    'second, 09:57 later save of the same pane': frame(SIGN_IN, composer=PASTED, footer=FOOTERS[0]),
    'third, 10:47 sign-in under a given message (10:50:18 later save)': frame(GIVEN, composer=PLACEHOLDER,
                                                                              footer=FOOTERS[1]),
    'fourth, 11:07 numbered list, empty box': frame(LIST, footer=FOOTERS[1]),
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


def test_a_message_the_seat_was_given_is_its_transcript_too():
    assert unread_screen.sign('codex', frame(['› Sign in to continue', '  and log in again later', *LIST])) is None


@pytest.mark.parametrize('where', ['at column 0 above the composer', 'above the first cell on the frame',
                                   'below the composer', 'in a draft the status row does not close',
                                   'with no status row'])
def test_a_row_whose_place_is_not_proved_is_read_as_before(where):
    sign = 'Sign in to continue'
    if where == 'at column 0 above the composer':
        text = frame([*UNDO[:2], sign])
    elif where == 'above the first cell on the frame':
        text = frame(['  ' + sign, *LIST[:3]])  # inside the bottom rows a sign-in is sought on
    elif where == 'below the composer':
        text = frame(LIST, footer='  ' + sign)
    elif where == 'in a draft the status row does not close':
        text = frame(SIGN_IN, draft=['  more draft'], status='  an unmeasured row', footer=FOOTERS[0])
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
    assert unread_screen.list_mark('codex', CASES['fourth, 11:07 numbered list, empty box']) is None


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


# -- with the measured 0.180.0 crew composer (Door._crew_composer reads a box only where no sign shows) ---------------

def test_the_astra_status_row_proves_the_bottom_pane():
    text = frame(SIGN_IN, status='  GPT-6.3 Astra high · ~/example · generated', footer=FOOTERS[0])
    assert unread_screen.sign('codex', text) is None


def crew_output(live):
    """The seat's own reply, with sign words, as the measured reply rest of the crew layout: its clock, then the bullet
    row and its detail row, inside the bottom rows that the shared signs read."""
    from .test_codex_crew_composer import layout
    live['reply'] = True
    live['changes'].update({
        62: '• The door read a sign-in on an unread screen; no log in or password prompt came.'.ljust(318),
        64: '  Restore the generated fixture, revert nothing else, then delete the scratch file.'.ljust(318)})
    return layout(live)


def test_the_seats_own_output_no_longer_keeps_the_crew_composer_unread(plain):  # noqa: F811
    from quarterdeck.harness.types import Screen
    svc, seat, live, record = plain
    text = crew_output(live)
    assert unread_screen.sign('codex', text) is None, 'its output rows are proved transcript'
    shown = Door(seat).screen()
    assert type(shown) is Screen and shown.box == '', 'the measured composer is read, not declined'
    assert seat.harness.screen(shown.text).box is None, 'the reader alone would not have read it'


def test_without_the_transcript_rows_the_same_frame_was_declined(plain, monkeypatch):  # noqa: F811
    svc, seat, live, record = plain
    text = crew_output(live)
    monkeypatch.setattr(transcript_rows, 'confirmed', lambda *args, **kwargs: set())
    assert unread_screen.sign('codex', text) == 'sign-in'
    assert Door(seat).screen().box is None, 'a sign in its own output kept the composer unread'


def test_a_sign_in_the_crew_composers_place_still_declines_it(plain):  # noqa: F811
    svc, seat, live, record = plain
    from .test_codex_crew_composer import layout
    live['changes'][67] = '  Sign in to continue'.ljust(318)
    assert unread_screen.sign('codex', layout(live)) == 'sign-in'
    assert Door(seat).screen().box is None


@pytest.mark.parametrize('menu', ['  Generated question\n\n› 1. Continue as before\n  2. Keep waiting\n',
                                  '• Generated question\n\n› 1. Continue as before\n  2. Keep waiting\n',
                                  '  Generated question\n\n› [a] Continue as before\n  [b] Keep waiting\n'])
def test_a_list_of_choices_above_the_composer_is_no_given_message(menu):
    text = menu + '› \n\n' + STATUS + '\n'
    lines = text.rstrip('\n').split('\n')
    rows = transcript_rows.confirmed('codex', lines, {len(lines) - 1})
    assert not rows & {2, 3}, 'the selected row and the choices under it are read as before'
    assert unread_screen.sign('codex', text) == 'choices'


def test_a_given_message_that_quotes_a_numbered_step_is_still_transcript():
    text = frame(['› qd > a generated order', '  1. Sign in to continue is only quoted here', *LIST[:3]])
    lines = text.rstrip('\n').split('\n')
    assert {0, 1} <= transcript_rows.confirmed('codex', lines, {len(lines) - 2})
    assert unread_screen.sign('codex', text) is None
