"""Codex 0.177.1's framed composer at rest and its background count, in generated frames of the measured layout.

Measured on the subscription, structure only: with the turn ended and one terminal still running, the row
'  1 background terminal running · /ps to view · /stop to close' stands two rows above the composer's upper rule,
one blank row between; it is blank again once the terminal ends. The footer is last. The same semantics as 0.166.0.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import idle
from quarterdeck.harness import codex, codex_cases
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.types import State, Tokens, ToolCall, Turn

FIXTURES = Path(__file__).parents[1] / 'fixtures' / 'codex' / '0.166.0'
NATIVE = CodexHarness()
WIDTH = 80
RULE = '─' * WIDTH
FOOTER = '  ← for agents · ? for shortcuts'
ONE = '  1 background terminal running · /ps to view · /stop to close'
TWO = '  2 background terminals running · /ps to view · /stop to close'


# The status area at rest in two measured geometries (pane width 80), rebuilt from Codex 0.177.1's own composition
# and wrap (model-with-reasoning, current-dir, thread-name; first fit two columns in; a path broken after '/' or '-'
# before a non-digit). A short disposable path: the status row, then one row whose masked form was 'xxx · xxx xxx xxx'.
SHORT = ('  GPT-6.2-Sol high · /tmp/qd-measure-0123/qd-daily-live-0123456789abcdef/',
         '  workspace · generated title row')
# The qualification's own disposable path: 72, 75 and 10 cells, as measured.
LONG = ('  GPT-6.2-Sol high · ~/dev/quarterdeck/ships/enterprise/runtime/release-',
        '  qualifications/qd-daily-live-0123456789abcdef/workspace · Generated title',
        '  fixtures')


def framed(count_row='', *, gap='', box='Ask Codex to do anything', status=SHORT, footer=FOOTER,
           transcript='• Generated reply.'):
    rows = [transcript, '', count_row, gap, RULE, '› ' + box, RULE, *status, footer]
    return '\n'.join(rows) + '\n'


def read(text, version='0.177.1'):
    return NATIVE.background(NATIVE.screen(text), version)


@pytest.mark.parametrize(('row', 'expected'), [('', ()), (ONE, (('terminal', 1),)), (TWO, (('terminal', 2),))])
def test_the_measured_rest_forms(row, expected):
    assert read(framed(row)) == expected


def test_the_status_title_may_say_background_without_being_a_count():
    """Measured: the thread title on the second status row carried the word."""
    assert read(framed('', status=(SHORT[0], '  workspace · start background generated'))) == ()


@pytest.mark.parametrize('text', {
    'the 0.166.0 wording changed': framed(ONE.replace('/ps to view', '/ps for details')),
    'plural mismatch': framed('  1 background terminals running · /ps to view · /stop to close'),
    'zero count': framed('  0 background terminals running · /ps to view · /stop to close'),
    'no blank row before the rule': framed('', gap=ONE),
    'count one row higher': framed('', transcript=ONE),
    'a second count elsewhere': ONE + '\n' + framed(ONE),
    'other background words in place': framed('• Waiting for background terminal (13s • esc to interrupt)'),
    'working line with a count': framed('• Working (13s • esc to interrupt) · 1 background terminal running…'),
    'another footer': framed(ONE, footer='  ? for shortcuts'),
    'a draft in the box': framed('', box='synthetic draft'),
    'an extra unknown footer row': framed('', status=(*LONG, '  generated extra row')),
    'an unindented continuation': framed('', status=(SHORT[0], 'workspace · generated row')),
    'other text in place': framed('• Generated text without the word'),
    'activity marker in the transcript': framed('', transcript='• Generated status (13s • esc to interrupt)'),
}.values(), ids=['wording', 'plural', 'zero', 'gap', 'higher', 'second count', 'background words', 'working line',
                 'footer', 'draft', 'extra footer row', 'unindented continuation', 'other text', 'activity marker'])
def test_unmeasured_alternate_misplaced_or_busy_forms_stay_unknown(text):
    assert read(text) is None


def test_only_a_matched_frame_and_the_measured_version_supply_a_witness():
    unframed = framed('').replace(RULE + '\n', '', 2)
    assert read(unframed) is None
    assert read(framed('').replace(RULE, '─' * (WIDTH - 1), 1)) is None  # rules that differ: unknown layout
    for version in (None, '0.166.0', '0.172.0', '0.177.0', '0.177.3'):
        assert read(framed(ONE), version) is None
    assert NATIVE.background(NATIVE.screen_at_width(framed(''), WIDTH + 20), '0.177.1') is None  # not the pane's width


def unread():
    at = datetime(2032, 4, 5, tzinfo=timezone.utc)
    turn = Turn(0, at, at + timedelta(seconds=3), 'synthetic input', 'synthetic reply', None, Tokens())
    return State(turn_open=False, pending_tools=None, last_input_at=at, completed_turns=(turn,))


def second(version, text):
    seat = SimpleNamespace(harness=NATIVE, launched=lambda: SimpleNamespace(version=version))
    return idle.second(seat, unread(), idle.Hold('tools-unknown', 'tool state unknown'), screen=NATIVE.screen(text))


def frame166(name):
    return (FIXTURES / f'{name}.txt').read_text()


@pytest.mark.parametrize(('old', 'new', 'hold', 'saw'), [
    ('background-ended', '', None, 'nothing in the background'),
    ('background-one', ONE, 'tools-pending', '1 terminal in the background'),
    ('background-two', TWO, 'tools-pending', '2 terminals in the background'),
    ('background-out-of-place', '  1 background terminal running · /ps for details', 'tools-unknown', None),
])
def test_0_166_0_and_0_177_1_give_the_same_production_verdict(old, new, hold, saw):
    """The record leaves the tools unknown (code-mode exec on both releases); the screen is read second."""
    before = second('0.166.0', frame166(old))
    after = second('0.177.1', framed(new))
    for state, found, words in (before, after):
        assert (found.dimension if found else None) == hold
        if saw is not None:
            assert words == saw
        if hold is None:
            assert state.pending_tools == ()
        else:
            assert state.pending_tools is None


# ---- the quiet and tool cases read the ship's own verdict -------------------------------------------------------


def case(name, verdict, monkeypatch, *, tools=(ToolCall('exec', 1.0, False),), at_rest=True):
    monkeypatch.setattr(codex_cases.idle, 'reading', lambda seat: verdict)
    monkeypatch.setattr(codex_cases.idle, 'at_rest', lambda screen: at_rest)
    monkeypatch.setattr(codex_cases, 'Door', lambda seat: SimpleNamespace(screen=lambda: None))
    seat = SimpleNamespace(launched=lambda: None)
    turn = SimpleNamespace(tools=list(tools))
    try:
        codex_cases._case(name, seat, None, None, unread(), turn, None, None)
        return True
    except codex_cases.qualification.Held:
        return False


@pytest.mark.parametrize('name', ['quiet', 'tool'])
def test_a_verdict_the_screen_settled_passes_and_every_hold_still_holds(monkeypatch, name):
    settled = idle.Reading(replace(unread(), pending_tools=()), None, idle.RECORD_AND_SCREEN)
    assert case(name, settled, monkeypatch)
    for dimension in ('tools-unknown', 'tools-pending', 'turn-open', 'queued'):
        assert not case(name, idle.Reading(unread(), idle.Hold(dimension, 'generated')), monkeypatch)
    assert not case(name, idle.Reading(None, None), monkeypatch)  # no joined state


def test_quiet_still_needs_the_composer_at_rest(monkeypatch):
    settled = idle.Reading(replace(unread(), pending_tools=()), None, idle.RECORD_AND_SCREEN)
    assert not case('quiet', settled, monkeypatch, at_rest=False)


@pytest.mark.parametrize('tools', [(), (ToolCall('exec', None, False),), (ToolCall('exec', 1.0, True),),
                                   (ToolCall('exec', 1.0, None),)], ids=['none', 'untimed', 'failed', 'unmeasured'])
def test_tool_still_needs_positive_timed_successful_evidence(monkeypatch, tools):
    settled = idle.Reading(replace(unread(), pending_tools=()), None, idle.RECORD_AND_SCREEN)
    assert not case('tool', settled, monkeypatch, tools=tools)


def test_the_status_row_alone_or_with_one_continuation_is_measured():
    one = framed('', status=('  GPT-6.2-Sol high · /generated/workspace',))
    assert read(one) == () and read(framed('')) == ()
    assert [len(row) for row in SHORT] == [73, 33]


STATUS, WRAPPED, TAIL = LONG


@pytest.mark.parametrize('row', ['', ONE])
def test_the_measured_two_row_continuation_at_the_qualification_path(row):
    """Measured on the subscription at the fixed qualification's own disposable path: two indented rows."""
    assert len(STATUS) == 72 and len(WRAPPED) == 75 and len(TAIL) == 10
    text = framed(row, status=(STATUS, WRAPPED, TAIL))
    assert read(text) == ((('terminal', 1),) if row else ())
    assert codex._background_177_steps(NATIVE.screen(text), [l.rstrip() for l in text.rstrip().split('\n')])[1] == 'passed'


@pytest.mark.parametrize('rows', [
    (WRAPPED, TAIL, TAIL),  # three rows
    (WRAPPED, ''),  # a blank row
    (WRAPPED, RULE),  # a rule
    (WRAPPED, '  ' + '─' * 30),  # an indented rule is still a rule
    (WRAPPED, '  generated\x07row'),  # a row whose width cannot be measured
    (WRAPPED, '   three-space indented'),
    (WRAPPED, 'unindented'),
    ('  ' + 'x' * (WIDTH + 5), TAIL),  # wider than the pane
], ids=['three rows', 'blank', 'rule', 'indented rule', 'unmeasured width', 'other indent', 'unindented', 'wider than pane'])
def test_neighbouring_continuations_still_hold(rows):
    text = framed('', status=(STATUS, *rows))
    assert read(text) is None
    assert codex._background_177_steps(NATIVE.screen(text), [l.rstrip() for l in text.rstrip().split('\n')])[1] in (
        'continuation', 'rules', 'status')


FULL = '  GPT-6.2-Sol high · /srv/generated/workspace · generated thread title is filled'  # 78 of 78 columns
FULL_PATH = '  GPT-6.2-Sol high · /srv/generated/' + 'w' * 44  # a path alone, to the edge


def steps(status):
    text = framed('', status=status)
    return read(text), codex._background_177_steps(NATIVE.screen(text), [l.rstrip() for l in text.rstrip().split('\n')])[1]


@pytest.mark.parametrize('status', [
    ('  GPT-6.2-Sol high · /generated/workspace', '  • Working (5s)'),  # the reported form, after a short status
    (FULL, '  • Working (5s)'),  # after a status row filled to the edge: the activity marker opens its own row
    (STATUS, WRAPPED, '  • Working (5s)'),  # in place of the measured tail
    ('  GPT-6.2-Sol high · /generated/workspace', '  Working (5s)'),  # unmarked, after a status that fit
    (FULL_PATH, '  Working (5s)'),  # unmarked, after a full path: no ' · ' field joins it
], ids=['marked after short', 'marked after full', 'marked as tail', 'unmarked after short', 'unmarked after path'])
def test_an_activity_line_under_the_status_is_never_its_continuation(status):
    assert steps(status) == (None, 'continuation')


BEGUN = '  GPT-6.2-Sol high · /srv/generated/workspace · generated thread title wraps'  # 74 of 78: a title begun


@pytest.mark.parametrize('row', [
    '  Working (5s)',  # unmarked, as drawn with animations off
    '  • Working (5s)',
    '  Working (1m 05s • esc to interrupt)',
    '  Working (1m 05s • f12 to interrupt)',  # an interrupt key mapped away from Esc
    '  Thinking (1h 02m 03s)',  # another header
    '  Working (5s) · generated detail',
], ids=['unmarked', 'marked', 'minutes with esc', 'remapped key', 'other header', 'with detail'])
def test_after_a_title_has_begun_an_activity_row_still_holds(row):
    """The reader cannot know the title, so the width test alone would let a further row read as more of it once it
    has begun on a nearly full row. An activity row carries its own elapsed form, and holds there too."""
    assert len(BEGUN) - 2 + 1 + len('Working') > WIDTH - 2  # the width test alone would let it through
    assert steps((BEGUN, row)) == (None, 'continuation')


def test_after_a_title_has_begun_other_text_reads_as_more_of_it():
    """What is proved is the wrap's shape: further text of the right width reads as more of a free-text title."""
    assert steps((BEGUN, '  onward')) == ((), 'passed')


@pytest.mark.parametrize(('status', 'label'), [
    (('  GPT-6.2-Sol high · /generated/workspace', '  generated · title row'), 'continuation'),  # it fit on one row
    ((SHORT[1], SHORT[0]), 'type'),  # the measured rows in the wrong order: no status row, so no frame is read
    (('  GPT-6.2-Sol high · ~/dev/quarterdeck/ships/enterprise/runtime/release-qualifications/', '  2026/workspace'),
     'continuation'),  # the program never breaks a path before a digit
    ((STATUS[:-len('release-')], '  release-' + WRAPPED[2:], TAIL), 'continuation'),  # 'release-' would have fit
    ((STATUS, WRAPPED, '  fix'), 'continuation'),  # 'fix' would have fit on the row above it
    (('  GPT-6.2-Sol high · not-a-path ' + 'x' * 47, '  generated row'), 'continuation'),  # no path field
], ids=['fit on one row', 'rows swapped', 'break before a digit', 'break too early', 'tail would fit', 'no path field'])
def test_rows_that_are_not_the_status_lines_own_wrap_hold(status, label):
    assert steps(status) == (None, label)


def test_the_derived_rows_fill_first_fit_exactly():
    """Each wrapped row ended because its next piece would not fit in the 78 columns left beside the two-space inset."""
    width = WIDTH - 2
    assert len(STATUS) - 2 + len('qualifications/') > width
    assert len(WRAPPED) - 2 + 1 + len('fixtures') > width
    assert len(SHORT[0]) - 2 + len('workspace') > width
    assert len(FULL) - 2 == width == len(FULL_PATH) - 2 and steps((FULL,)) == ((), 'passed')


def test_the_footer_shape_is_classes_and_counts_only():
    shape = NATIVE.footer_shape(NATIVE.screen(framed('', status=(STATUS, WRAPPED, TAIL))))
    assert shape == dict(width=WIDTH, status=72, count=2,
                         rows=[dict(cls='indented-2', cells=75), dict(cls='indented-2', cells=10)])
    many = NATIVE.footer_shape(NATIVE.screen(framed('', status=(STATUS, WRAPPED, '', RULE, TAIL, TAIL))))
    assert many['count'] == 5 and [row['cls'] for row in many['rows']] == ['indented-2', 'blank', 'rule', 'indented-2']



def test_unknown_widths_stay_unknown_and_zero_is_only_the_empty_row():
    shape = NATIVE.footer_shape(NATIVE.screen(framed('', status=(STATUS, '  generated\x07row', '  ' + '─' * 30))))
    assert shape['rows'] == [dict(cls='unmeasured', cells='unknown'), dict(cls='rule', cells=32)]
    blank = NATIVE.footer_shape(NATIVE.screen(framed('', status=(STATUS, '', TAIL))))
    assert blank['rows'][0] == dict(cls='blank', cells=0)
