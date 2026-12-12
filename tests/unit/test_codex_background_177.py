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
                                                     '  generated · title row', '  generated extra row')),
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
