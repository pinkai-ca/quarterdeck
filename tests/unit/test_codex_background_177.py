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


def framed(count_row='', *, gap='', box='Ask Codex to do anything', status=('  GPT-6.2-Sol high · /generated/workspace',
                                                                          '  generated · title row'), footer=FOOTER,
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
    assert read(framed('', status=('  GPT-6.2-Sol high · /generated/workspace', '  start · background generated'))) == ()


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
    'an extra unknown footer row': framed('', status=('  GPT-6.2-Sol high · /generated/workspace',
                                                     '  generated · title row', '  generated wrapped row',
                                                     '  generated extra row')),
    'an unindented continuation': framed('', status=('  GPT-6.2-Sol high · /generated/workspace', 'generated row')),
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


STATUS = '  GPT-6.2-Sol high · /generated/' + 'w' * 40  # 72 cells, as measured
WRAPPED = '  ' + 'v' * 73  # 75 cells
TAIL = '  ' + 't' * 8  # 10 cells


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
