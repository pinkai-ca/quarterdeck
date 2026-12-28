"""Codex 0.180.0's framed composer at rest and its background row, in generated frames of the measured layout.

Measured once on the subscription, structure only, at the release rehearsal's live geometry (80 columns, 50 rows):
the resting composer with no terminal before the first input, with two and then one live exec session after the turn
ended, and after both ended. Counting from zero, only row 42 differed: an indented row of 19 cells before the first
input, which names no terminal; the whole count row for two, then one; and blank once both had ended. Rows 37 to 41
and 43 were blank, identical rules stood on rows 44 and 46 around the placeholder on row 45, the status was on row 47
with one indented continuation on row 48, and the last row, 49, was indented, of 79 cells. Every text below is
generated to that structure.
"""
from types import SimpleNamespace

import pytest

from quarterdeck import idle
from quarterdeck.harness import codex
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.types import _cells
from .test_codex_background_177 import ONE, TWO, framed as framed_177, unread

NATIVE = CodexHarness()
VERSION = '0.180.0'
WIDTH = 80
RULE = '─' * WIDTH
STATUS = ('  GPT-6.3 Astra high · /tmp/generated-rehearsal/qd-daily-live-0123456789abcdef/',
          '  workspace · generated title')
INITIAL = '  generated notices'  # 19 cells, no terminal named
LAST = ('  generated footer hint ' + 'x' * WIDTH)[:79]


def rows(background='', *, status=STATUS, last=LAST, box='Ask Codex to do anything', transcript='• Generated reply.'):
    lines = [transcript, *([''] * 41), background, '', RULE, '› ' + box, RULE, *status, last]
    return lines


def text(background='', **options):
    return '\n'.join(rows(background, **options)) + '\n'


def door(value, width=WIDTH):
    return NATIVE.screen_at_width(value, width)


def read(value, version=VERSION):
    return NATIVE.background(door(value), version)


def test_the_generated_frame_keeps_the_measured_geometry():
    lines = rows()
    assert len(lines) == 50 and lines[45] == '› Ask Codex to do anything' and lines[44] == lines[46] == RULE
    assert (_cells(INITIAL), _cells(LAST), _cells(ONE), _cells(TWO)) == (19, 79, 62, 63)
    assert all(_cells(row) <= WIDTH for row in STATUS) and _cells('  1 background term') == 19


@pytest.mark.parametrize(('row', 'expected', 'form'), [
    (INITIAL, (), 'initial'),
    (TWO, (('terminal', 2),), 'counted'),
    (ONE, (('terminal', 1),), 'counted'),
    ('', (), 'ended'),
], ids=['zero before', 'two', 'one', 'zero after'])
def test_the_four_measured_readings(row, expected, form):
    screen = door(text(row))
    assert isinstance(screen, codex._FramedCapture) and screen.frame_width == WIDTH
    assert idle.at_rest(screen) and screen.working is False
    assert NATIVE.background(screen, VERSION) == expected
    assert codex._background_180_steps(screen) == (expected, 'passed', form)
    assert NATIVE.background_failure(screen, VERSION) == 'passed'


def test_the_initial_row_is_no_count_and_the_ended_blank_is_its_own_form():
    initial, ended = (codex._background_180_steps(door(text(row)))[2] for row in (INITIAL, ''))
    assert (initial, ended) == ('initial', 'ended')
    assert codex.TERMINAL_ROW.match(INITIAL) is None and not codex.COUNT_FRAGMENT.search(INITIAL)
    assert codex._composer_activity(rows(INITIAL), 45) is False


def test_the_parse_reads_a_count_only_in_its_whole_measured_form():
    """The count rests through the screen's own parse (its provisional frame, before the door's width witness);
    background() still needs that witness."""
    plain = NATIVE.screen(text(TWO))
    assert isinstance(plain, codex.FramedScreen) and plain.working is False and plain.box == ''
    assert NATIVE.background(plain, VERSION) is None and NATIVE.background_failure(plain, VERSION) == 'width'
    assert NATIVE.screen(text('  3 background terminals running · /ps to view · /stop to close')).working is None


@pytest.mark.parametrize('value', {
    'three terminals': text('  3 background terminals running · /ps to view · /stop to close'),
    'zero count': text('  0 background terminals running · /ps to view · /stop to close'),
    'plural mismatch': text('  1 background terminals running · /ps to view · /stop to close'),
    'cut hint': text('  2 background terminals running · /ps to view · /stop to cl…'),
    'other wording': text(ONE.replace('/ps to view', '/ps for details')),
    'initial row one cell short': text(INITIAL[:-1]),
    'initial row one cell long': text(INITIAL + 's'),
    'initial row unindented': text(INITIAL.lstrip()),
    'an initial-width count fragment': text('  1 background term'),
    'count one row higher': '\n'.join(rows()[:41] + [ONE] + rows()[42:]) + '\n',
    'a count in the transcript too': text(ONE, transcript=ONE),
    'background terminal words elsewhere': text('', transcript='• the background terminal ended'),
    'activity in the transcript': text('', transcript='• Generated status (13s • esc to interrupt)'),
    'working row in place': text('• Working (13s • esc to interrupt)'),
    'a draft in the box': text('', box='synthetic draft'),
    'the 0.177.1 footer last': text('', last=codex.UNFRAMED_FOOTER),
    'a last row of 78 cells': text('', last=LAST[:-1]),
    'an unindented last row': text('', last=LAST.lstrip()),
    'a fast status': text('', status=('  GPT-6.3 Astra high fast · /tmp/generated-rehearsal/', STATUS[1])),
    'a blank continuation': text('', status=(STATUS[0], '')),
    'an activity continuation': text('', status=(STATUS[0], '  • generated')),
}.items(), ids=lambda item: item[0])
def test_unmeasured_forms_stay_unknown(value):
    assert read(value[1]) is None


def test_other_geometry_stays_unknown():
    lines = rows()
    taller = '\n'.join(['• Generated reply.'] + lines) + '\n'  # 51 rows
    shorter = '\n'.join(lines[1:]) + '\n'  # 49 rows
    shifted = '\n'.join(lines[1:47] + [STATUS[0], STATUS[1], '  more title', LAST]) + '\n'  # a second continuation
    extra_rule = '\n'.join(lines[:40] + [RULE] + lines[41:]) + '\n'
    for value in (taller, shorter, shifted, extra_rule):
        assert read(value) is None
    assert read(text(TWO).replace(RULE, '─' * (WIDTH - 1), 1)) is None  # rules that differ: no frame
    assert NATIVE.background(door(text(TWO), WIDTH + 20), VERSION) is None  # not the pane's width


@pytest.mark.parametrize('version', [None, '0.166.0', '0.172.0', '0.177.1', '0.178.0', '0.180.1', '0.181.0'])
def test_only_the_measured_version_reads_these_forms(version):
    for row in (INITIAL, TWO, ONE, ''):
        assert read(text(row), version) is None


def test_0_177_1_reads_its_own_forms_as_before_and_not_these():
    assert NATIVE.background(NATIVE.screen(framed_177(ONE)), '0.177.1') == (('terminal', 1),)
    assert NATIVE.background(NATIVE.screen(framed_177('')), '0.177.1') == ()
    assert NATIVE.background(NATIVE.screen(framed_177(ONE)), VERSION) is None
    assert codex._background_180_steps(NATIVE.screen(framed_177(TWO)), witnessed=False)[1] == 'height'


def second(value, version=VERSION):
    seat = SimpleNamespace(harness=NATIVE, launched=lambda: SimpleNamespace(version=version))
    return idle.second(seat, unread(), idle.Hold('tools-unknown', 'tool state unknown'), screen=door(value))


@pytest.mark.parametrize(('row', 'hold', 'saw'), [
    (INITIAL, None, 'nothing in the background'),
    (TWO, 'tools-pending', '2 terminals in the background'),
    (ONE, 'tools-pending', '1 terminal in the background'),
    ('', None, 'nothing in the background'),
    ('  3 background terminals running · /ps to view · /stop to close', 'tools-unknown', None),
], ids=['zero before', 'two', 'one', 'zero after', 'unmeasured count'])
def test_the_production_verdict(row, hold, saw):
    """The record leaves the tools unknown (opaque exec, unchanged); the screen is read second."""
    state, found, words = second(text(row))
    assert (found.dimension if found else None) == hold
    if saw is not None:
        assert words == saw
    assert state.pending_tools == (() if hold is None else None)


def test_the_version_is_a_measured_rest_version():
    assert VERSION in NATIVE.background_rest_versions and VERSION in NATIVE.background_versions
