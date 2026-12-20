"""Codex 0.177.1's two further measured rests at the crew's size, 319 by 77, each read only with the record's proof.

A. The framed rest after a short answer: the completed-work header, then the answer on one row above the framed empty
composer. Its answer must be the record's last turn's own reply, completed and successful, with exactly one inline
code span whose backticks the screen does not draw.

B. The plain empty rest with an earlier incoming Markdown list item at its top, wrapped once, its first row ending in
the platform name whose terminal word the plain reading otherwise refuses. The item must be a whole line of exactly
one completed turn's input. A recorded input match proves the record holds that input, never which historical event
drew the rows: only this one shape is read, and the record-free reading stays strict.

Every frame is generated from the measured structure (row positions, prefixes, lengths); no captured text, reply,
path or identity is used.
"""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck.door import Door
from quarterdeck.harness import codex, codex_screen_forms as forms
from quarterdeck.harness.types import State, Tokens, Turn

from tests.unit.test_codex_plain_rest import (FOOTER, HEIGHT, PLACEHOLDER_ROW, VERSION, WIDTH, at, current_launch,
                                              held, rows, second, seat_with, status)

RULE = '─' * WIDTH
HEADER = '▸ Worked for 12s • 3:04 PM'
REPLY = 'Generated answer naming `synthetic_value` once.'
RENDERED = 'Generated answer naming synthetic_value once.'


def turn(reply=REPLY, *, index=0, successful=True, text='synthetic input'):
    return Turn(index, at(), at() + timedelta(seconds=3), text, reply, None, Tokens(), successful=successful)


def state_of(*turns_, **changes):
    turns_ = turns_ or (turn(),)
    base = State(turn_open=False, pending_tools=None, last_input_at=turns_[-1].started, completed_turns=turns_,
                 turns=len(turns_))
    return replace(base, **changes)


def framed(*, header=HEADER, answer='• ' + RENDERED, gaps=('', '', ''), rule=RULE, composer=PLACEHOLDER_ROW,
           status_row=None, footer=FOOTER):
    """77 rows: generated transcript, then the measured last ten (blank, header, blank, answer, blank, rule,
    placeholder, rule, status, footer)."""
    lines = ['• Generated reply line.'] * HEIGHT
    lines[-71] = '› Generated earlier prompt'
    lines[-10:] = [gaps[0], header, gaps[1], answer, gaps[2], rule, composer, rule, status_row or status(76), footer]
    return lines


# -- A: the framed rest after a short answer -----------------------------------------------------------------------

def test_the_framed_answer_rest_settles_the_unknown_tool_state_to_nothing():
    (state, hold, saw), events = second(seat_with(framed()), state_of())
    screen = events['screen']['screen']
    assert type(screen) is forms.FramedRestCapture and isinstance(screen, codex.FramedScreen)
    assert screen.frame_width == WIDTH and screen.version == VERSION
    assert events['background']['names'] is None and events['plain-rest']['names'] == ()
    assert hold is None and saw == 'nothing in the background' and state.pending_tools == ()


@pytest.mark.parametrize('name, lines', [
    ('reply-character', framed(answer='• ' + RENDERED.replace('once', 'twice'))),
    ('backticks-drawn', framed(answer='• ' + REPLY)),
    ('minute-header', framed(header='▸ Worked for 1m 05s • 3:04 PM')),
    ('other-glyph-header', framed(header='• Worked for 12s • 3:04 PM')),
    ('no-gap-above-answer', framed(gaps=('', 'x', ''))),
    ('no-gap-below-answer', framed(gaps=('', '', 'x'))),
    ('no-gap-above-header', framed(gaps=('x', '', ''))),
    ('short-rule', framed(rule='─' * (WIDTH - 1))),
    ('placeholder', framed(composer='› Generated draft')),
    ('fast-status', framed(status_row='  GPT-6.3-Astra high fast · ~/workspace · Generated title')),
    ('footer', framed(footer='  ? for shortcuts')),
    ('terminal-count', framed(header='  1 background terminal running · /ps to view · /stop to close')),
])
def test_any_other_framed_row_keeps_the_hold(name, lines):
    assert held(seat_with(lines), state_of())[0]


@pytest.mark.parametrize('name, reply', [
    ('no-code-span', RENDERED),
    ('two-code-spans', 'Generated `one` and `two`.'),
    ('other-markup', 'Generated **answer** naming `synthetic_value` once.'),
    ('two-lines', 'Generated answer naming `synthetic_value`\nonce.'),
])
def test_only_one_inline_code_span_is_projected(name, reply):
    rendered = reply.replace('`', '').replace('**', '')  # the row as the screen draws it: no code or bold markers
    lines = framed(answer='• ' + rendered.split('\n')[0])
    assert held(seat_with(lines), state_of(turn(reply)))[0]


@pytest.mark.parametrize('name, state', [
    ('unsuccessful', state_of(turn(successful=None))),
    ('older-turn', state_of(turn(), turn('Generated later reply.', index=1))),
    ('turn-still-open', state_of(turns=2)),
    ('queued-input', state_of(queued=('a typed line',))),
])
def test_the_answer_must_be_the_current_successful_completion(name, state):
    assert held(seat_with(framed()), state)[0]


@pytest.mark.parametrize('options', [dict(width=318), dict(height=78), dict(version='0.178.0'),
                                     dict(launch_pid=1)])
def test_another_geometry_release_or_launch_keeps_the_framed_hold(options):
    assert held(seat_with(framed(), **options), state_of())[0]


def test_the_framed_witness_keeps_every_property_of_the_framed_reading():
    text = '\n'.join(framed()) + '\n'
    base = codex.CodexHarness().screen_at_width(text, WIDTH)
    pane = SimpleNamespace(id='%7', pid=4242, width=WIDTH, height=HEIGHT, dead=False, in_mode=False)
    capture = forms.plain_capture(base, pane, current_launch)
    assert type(base) is codex.FramedScreen and type(capture) is forms.FramedRestCapture
    assert {name: value for name, value in vars(capture).items() if name not in ('version', 'launch_key')} == vars(base)


@pytest.mark.parametrize('name, lines', [
    ('blank-rest-row', framed(header='', answer='')),
    ('count-row', framed(header='', answer='  1 background terminal running · /ps to view · /stop to close')),
    ('minute-header', framed(header='▸ Worked for 1m 05s • 3:04 PM')),
])
def test_a_framed_screen_not_in_the_measured_shape_reads_no_launch(name, lines):
    base = codex.CodexHarness().screen_at_width('\n'.join(lines) + '\n', WIDTH)
    pane = SimpleNamespace(id='%7', pid=4242, width=WIDTH, height=HEIGHT, dead=False, in_mode=False)

    def no_read():
        pytest.fail('a non-matching framed screen must not read the launch')
    assert type(base) is codex.FramedScreen and forms.plain_capture(base, pane, no_read) is None


def test_the_framed_reading_needs_the_record_and_is_never_read_without_it():
    screen = Door(seat_with(framed())).screen()
    assert type(screen) is forms.FramedRestCapture
    assert forms.plain_rest(screen, None, VERSION, current_launch()) is None
    assert forms.plain_rest_capture(screen, VERSION, current_launch()) is False  # the record-free path stays strict


# -- B: the plain rest with an earlier incoming list item at its top -----------------------------------------------

WORD = 'x' * 25  # the second row's first piece: 25 characters, then its separator, as measured
FIRST_TEXT = 'Generated item text ' + 'y' * 254 + ' on Windows Terminal'  # row 1: 298 with its prefix
SECOND_TEXT = WORD + ' generated continuation ' + 'z' * 43  # row 2: 96 with its indent


def displayed(first=FIRST_TEXT, second_=SECOND_TEXT, *, top=None, third=''):
    """The 77 rows with the item drawn at the top: '  • ' and FIRST, '    ' and SECOND, then THIRD."""
    lines = rows()
    lines[0] = ('  • ' + first) if top is None else top
    lines[1] = '    ' + second_
    lines[2] = third
    return lines


def recorded(*texts):
    """A record whose completed turns' inputs are exactly TEXTS, in order."""
    return state_of(*(turn(index=i, text=text) for i, text in enumerate(texts)))


def item(first=FIRST_TEXT, second_=SECOND_TEXT):
    return '- ' + first + ' ' + second_


def test_the_measured_shape_and_its_break_by_the_pinned_table():
    from quarterdeck.harness.codex_linebreak_0177 import word_starts
    lines = displayed()
    body = lines[0][2:]
    text = FIRST_TEXT + ' ' + SECOND_TEXT
    starts = word_starts(text)
    start = len(FIRST_TEXT) + 1
    following = min(at for at in starts if at > start)
    assert len(lines[0]) == 298 and len(lines[1]) == 96 and start in starts and following - start == 26
    assert codex._cells(body) <= WIDTH - 3 < codex._cells(body) + 1 + len(WORD)


def test_the_earlier_incoming_item_at_the_top_settles_the_rest():
    (state, hold, saw), events = second(seat_with(displayed()), recorded('Earlier message:\n' + item() + '\nMore.'))
    assert type(events['screen']['screen']) is forms.PlainRestCapture
    assert hold is None and saw == 'nothing in the background' and state.pending_tools == ()


def test_without_the_record_the_terminal_word_still_refuses():
    screen = Door(seat_with(displayed())).screen()
    assert forms.plain_rest_capture(screen, VERSION, current_launch()) is False


@pytest.mark.parametrize('name, state', [
    ('absent', recorded('Another message.')),
    ('in-two-inputs', recorded(item(), 'Again:\n' + item())),
    ('twice-in-one-input', recorded(item() + '\n' + item())),
    ('part-of-a-line', recorded('Quoted: ' + item())),
    ('changed-character', recorded(item().replace('Generated', 'generated'))),
])
def test_the_item_must_be_a_unique_whole_line_of_one_completed_input(name, state):
    assert held(seat_with(displayed()), state)[0]


# Each shape below is recorded exactly as displayed, so only the shape's own check can hold it.
HYPHEN = 'short-' + 'x' * 19 + ' generated continuation ' + 'z' * 43  # a legal break after 'short-': it fits
SHORT = 'short ' + 'x' * 19 + ' generated continuation ' + 'z' * 43  # a short first word: it fits


@pytest.mark.parametrize('name, first, second_', [
    ('hyphen-break-fits', FIRST_TEXT, HYPHEN),
    ('short-first-word-fits', FIRST_TEXT, SHORT),
    ('platform-not-at-end', FIRST_TEXT + ' then', SECOND_TEXT),
    ('other-terminal-word-in-row-1', 'Generated terminal item ' + 'y' * 250 + ' on Windows Terminal', SECOND_TEXT),
    ('terminal-word-in-row-2', FIRST_TEXT, WORD + ' terminal ' + 'z' * 57),
    ('count-in-the-item', FIRST_TEXT, WORD + ' 2 background ' + 'z' * 53),
    ('not-ascii', FIRST_TEXT, WORD + ' generated continuation ' + 'é' * 43),
])
def test_each_other_history_shape_holds_even_with_its_exact_input_recorded(name, first, second_):
    assert held(seat_with(displayed(first, second_)), recorded(item(first, second_)))[0]


def test_a_third_row_of_the_item_holds_even_with_its_exact_input_recorded():
    lines = displayed(third='    more continuation')
    assert held(seat_with(lines), recorded(item() + ' more continuation'))[0]


def test_no_bullet_row_at_the_top_holds_even_with_its_text_recorded():
    lines = displayed(top='    ' + FIRST_TEXT)  # the item's first row scrolled away
    assert held(seat_with(lines), recorded(item()))[0]


def test_a_terminal_word_elsewhere_holds_even_beside_a_matched_item():
    lines = displayed()
    lines[30] = '• Generated note about a terminal.'
    assert held(seat_with(lines), recorded(item()))[0]
