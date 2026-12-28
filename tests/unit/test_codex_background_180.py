"""Codex 0.180.0's framed composer at rest and its background row, in generated frames of the measured layout.

Measured once on the subscription, structure only, at the release rehearsal's live geometry (80 columns, 50 rows):
the resting composer with no terminal before the first input, with two and then one live exec session after the turn
ended, and after both ended. Counting from zero: rows 37 to 41 and 43 blank; identical rules on rows 44 and 46
around the placeholder on row 45; the status on row 47, indented and 77 cells, not in the standard status form; its
wrapped tail on row 48, indented (11 cells before the first turn, 34 after it, and 35 at the ordinary rehearsal's
live rest of the same candidate); and the last row, 49, indented, of 79 cells. Row 42 differed in form: an indented
row of 19 cells before the first input, which names no terminal; the whole count row for two, then one; and blank once
both had ended. Row 48, the status's wrapped tail, differed in length alone. Every text below is generated to that
structure.
"""
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import idle
from quarterdeck.door import Door
from quarterdeck.harness import capabilities, codex, codex_screen_forms as forms
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.types import _cells
from .test_codex_background_177 import ONE, TWO, framed as framed_177, unread

NATIVE = CodexHarness()
VERSION = '0.180.0'
WIDTH, HEIGHT = 80, 50
RULE = '─' * WIDTH
STATUS = '  GPT-6.3 Astra high · /tmp/generated-rehearsal-path/qd-daily-live-012345678/'  # 77 cells
TAILS = {'initial': '  workspace', 'counted': '  workspace · generated title text',
         'ended': '  workspace · generated title text', 'ended35': '  workspace · generated title textx'}
INITIAL = '  generated notices'  # 19 cells, no terminal named
LAST = ('  generated footer hint ' + 'x' * WIDTH)[:79]
THREE = '  3 background terminals running · /ps to view · /stop to close'


def rows(background='', *, tail=TAILS['counted'], status=STATUS, last=LAST, box='Ask Codex to do anything',
         transcript='• Generated reply.'):
    return [transcript, *([''] * 41), background, '', RULE, '› ' + box, RULE, status, tail, last]


def text(background='', **options):
    return '\n'.join(rows(background, **options)) + '\n'


def at():
    return datetime(2032, 4, 5, tzinfo=timezone.utc)


def seat_with(value, *, width=WIDTH, height=HEIGHT, version=VERSION, pane_id='%7', pid=4242, dead=False,
              in_mode=False, launch_pane=None, launch_pid=None, no_launch=False, reads=None):
    pane = SimpleNamespace(id=pane_id, pid=pid, width=width, height=height, dead=dead, in_mode=in_mode)
    launch = None if no_launch else SimpleNamespace(version=version, pane=launch_pane or pane_id,
                                                    pid=launch_pid or pid, at=at())

    def launched():
        if reads is not None:
            reads.append(1)
        return launch
    return SimpleNamespace(harness=NATIVE, tmux=None, launched=launched, read_pane=lambda: (pane, value))


def door(value, **options):
    return Door(seat_with(value, **options)).screen()


# -- the measured structure -------------------------------------------------------------------------------------------

def test_the_generated_frame_keeps_the_measured_geometry_and_widths():
    lines = rows()
    assert len(lines) == HEIGHT and lines[45] == '› ' + codex.PLACEHOLDER and lines[44] == lines[46] == RULE
    assert (_cells(STATUS), _cells(LAST), _cells(INITIAL), _cells(ONE), _cells(TWO)) == (77, 79, 19, 62, 63)
    assert [_cells(TAILS[k]) for k in ('initial', 'counted', 'ended', 'ended35')] == [11, 34, 34, 35]
    assert codex._COMPOSER_STATUS.match(STATUS) and not codex.STATUS_LINE.match(STATUS)
    assert {forms.observed_class(row) for row in (STATUS, LAST, INITIAL, *TAILS.values())} == {'indented-2'}


@pytest.mark.parametrize(('row', 'tail', 'expected', 'form', 'kind'), [
    (INITIAL, 'initial', (), 'initial', codex._FramedCapture),
    (TWO, 'counted', (('terminal', 2),), 'counted', forms.BackgroundCapture),
    (ONE, 'counted', (('terminal', 1),), 'counted', forms.BackgroundCapture),
    ('', 'ended', (), 'ended', codex._FramedCapture),
    ('', 'ended35', (), 'ended', codex._FramedCapture),
], ids=['zero before', 'two', 'one', 'zero after', 'zero after at 35'])
def test_the_measured_readings_through_the_door(row, tail, expected, form, kind):
    screen = door(text(row, tail=TAILS[tail]))
    assert type(screen) is kind and screen.frame_width == WIDTH
    assert idle.at_rest(screen) and screen.working is False
    assert NATIVE.background(screen, VERSION) == expected
    assert forms.background_180_steps(screen) == (expected, 'passed', form)
    assert NATIVE.background_failure(screen, VERSION) == 'passed'
    if kind is forms.BackgroundCapture:
        assert screen.version == VERSION and screen.launch_key == ('%7', 4242, at(), VERSION)


def test_the_initial_row_is_no_count_and_the_ended_blank_is_its_own_form():
    assert codex.TERMINAL_ROW.match(INITIAL) is None and not codex.COUNT_FRAGMENT.search(INITIAL)
    assert codex._composer_activity(rows(INITIAL), 45) is False
    assert forms.background_180_form(rows(INITIAL, tail=TAILS['initial'])) == ('initial', 'passed')
    assert forms.background_180_form(rows('', tail=TAILS['ended'])) == ('ended', 'passed')


# -- the version-free parse is unchanged ------------------------------------------------------------------------------

@pytest.mark.parametrize('row', [TWO, ONE, THREE])
def test_an_unbound_count_stays_unknown(row):
    """No version and no launch: the parse and the width-bound parse read a count exactly as before."""
    for screen in (NATIVE.screen(text(row)), NATIVE.screen_at_width(text(row), WIDTH)):
        assert type(screen) is codex.FramedScreen and screen.working is None and not idle.at_rest(screen)
        assert NATIVE.background(screen, VERSION) is None


# -- the door's launch-bound capture ----------------------------------------------------------------------------------

@pytest.mark.parametrize('options', [
    dict(version='0.177.1'), dict(version='0.178.0'), dict(version='0.180.1'), dict(no_launch=True),
    dict(launch_pane='%8'), dict(launch_pid=4243), dict(height=HEIGHT + 1), dict(width=WIDTH + 1),
    dict(dead=True), dict(in_mode=True),
], ids=['0.177.1', '0.178.0', '0.180.1', 'no launch', 'another pane', 'another process', 'taller pane',
        'wider pane', 'dead pane', 'pane in a mode'])
def test_a_count_rests_only_on_its_own_live_launch_and_pane(options):
    screen = door(text(TWO), **options)
    assert type(screen) is not forms.BackgroundCapture and screen.working is not False
    assert NATIVE.background(screen, VERSION) is None


def test_no_other_form_gains_a_launch_read():
    for value in (text(INITIAL, tail=TAILS['initial']), text(''), text(THREE), text(TWO, last=LAST[:-1]),
                  framed_177(ONE), framed_177('')):
        reads = []
        door(value, reads=reads)
        assert reads == []
    reads = []
    assert type(door(text(TWO), reads=reads)) is forms.BackgroundCapture and reads == [1]


def test_the_capture_reads_only_a_matched_frame_left_unknown():
    pane = SimpleNamespace(id='%7', pid=4242, width=WIDTH, height=HEIGHT, dead=False, in_mode=False)

    def launch():
        return SimpleNamespace(version=VERSION, pane='%7', pid=4242, at=at())
    plain = NATIVE.screen_at_width(text(TWO), WIDTH)
    assert type(forms.background_capture(plain, pane, launch)) is forms.BackgroundCapture
    for changed in (replace(plain, working=True), replace(plain, box='x'), replace(plain, unknown='x'),
                    replace(plain, queued=1), replace(plain, frame_width=WIDTH - 1)):
        assert forms.background_capture(changed, pane, launch) is None
    assert forms.background_capture(NATIVE.screen_at_width(text(''), WIDTH), pane, launch) is None


# -- exact widths, the continuation's bounds and the class exclusions -------------------------------------------------

def form(**options):
    return forms.background_180_form(rows(options.pop('background', TWO), **options))


@pytest.mark.parametrize(('options', 'label'), [
    (dict(status=STATUS[:-1]), 'status'),
    (dict(status=STATUS + 'x'), 'status'),
    (dict(status='  GPT-6.3-Astra high · /tmp/generated-rehearsal-path/qd-daily-live-0123456789abc/'), 'status'),
    (dict(status=STATUS.replace(' high · ', ' high fast · ')[:77]), 'status'),
    (dict(last=LAST[:-1]), 'last-row'),
    (dict(last=LAST + 'x'), 'last-row'),
    (dict(last=codex.UNFRAMED_FOOTER), 'last-row'),
    (dict(last='  GPT-6.3 Astra high · /generated'), 'last-row'),
    (dict(background=INITIAL[:-1], tail=TAILS['initial']), 'rest-row'),
    (dict(background=INITIAL + 's', tail=TAILS['initial']), 'rest-row'),
    (dict(background=INITIAL.lstrip(), tail=TAILS['initial']), 'rest-row'),
    (dict(background='  1 background term', tail=TAILS['initial']), 'count-form'),
    (dict(background=THREE), 'count-form'),
    (dict(background=THREE.replace('3', '0')), 'count-form'),
    (dict(background=ONE.replace('terminal ', 'terminals ')), 'count-form'),
    (dict(background=TWO[:-3] + '…'), 'count-form'),
    (dict(background=ONE.replace('/ps to view', '/ps for details')), 'count-form'),
    (dict(background=TAILS['initial']), 'rest-row'),
], ids=['status 76', 'status 78', 'standard status form', 'fast status', 'last 78', 'last 80', 'agents footer last',
        'status as last row', 'initial 18', 'initial 20', 'initial unindented', 'initial-width count fragment',
        'three', 'zero', 'plural mismatch', 'cut count', 'reworded count', 'continuation in the background row'])
def test_exact_rows_and_counts(options, label):
    assert form(**options) == (None, label)


@pytest.mark.parametrize(('tail', 'expected'), [
    ('  w', 'counted'),  # one cell of content
    ('  ' + 'w' * 78, 'counted'),  # the frame's width less the indent
    ('  ' + 'w' * 79, None),
    ('', None),
    ('   workspace', None),  # three spaces: no longer the two-space indent
    ('workspace', None),
    ('  GPT-6.2-Sol high · ~/generated', None),  # the standard status form
    ('  GPT-6.3 Astra high · ~/generated', None),  # a second composer status
    ('  • generated', None),  # an activity row, marked
    ('  generated (5s • esc to interrupt)', None),
    ('  1 background terminal running · /ps to view · /stop to close', None),
    (RULE, None),
], ids=['1', '78', '79', 'blank', 'three spaces', 'unindented', 'standard status', 'composer status', 'bullet',
        'activity', 'count', 'rule'])
def test_the_continuation_is_read_by_place_and_class(tail, expected):
    assert form(tail=tail)[0] == expected
    if expected is None:
        assert form(tail=tail)[1] in ('continuation', 'activity', 'count-location', 'rules')


def test_swapped_and_misplaced_rows_stay_unknown():
    lines = rows(TWO)
    swapped = lines[:47] + [lines[48], lines[47], lines[49]]
    assert forms.background_180_form(swapped)[0] is None
    assert forms.background_180_form(lines[:47] + [LAST, lines[48], STATUS])[0] is None
    higher = rows()
    higher[41] = TWO
    assert forms.background_180_form(higher) == (None, 'rest-gap')
    assert forms.background_180_form(rows(INITIAL, transcript=TWO))[1] == 'count-location'
    assert forms.background_180_form(rows('', transcript='• the background terminal ended'))[1] == 'count-location'
    assert forms.background_180_form(rows('', transcript='• Generated (13s • esc to interrupt)'))[1] == 'activity'
    extra_rule = rows()
    extra_rule[40] = RULE
    assert forms.background_180_form(extra_rule) == (None, 'rules')
    assert forms.background_180_form(rows()[1:] + [LAST]) == (None, 'placeholder')
    assert forms.background_180_form(rows()[1:]) == (None, 'height')
    assert forms.background_180_form(['• Generated reply.'] + rows()) == (None, 'height')


# -- version isolation and the production verdict ---------------------------------------------------------------------

@pytest.mark.parametrize('version', [None, '0.166.0', '0.172.0', '0.177.1', '0.178.0', '0.180.1', '0.181.0'])
def test_only_the_measured_version_reads_these_forms(version):
    for row, tail in ((INITIAL, 'initial'), (TWO, 'counted'), (ONE, 'counted'), ('', 'ended')):
        screen = door(text(row, tail=TAILS[tail]), version=version or VERSION)
        assert NATIVE.background(screen, version) is None


def test_0_177_1_reads_its_own_forms_as_before_and_not_these():
    assert NATIVE.background(NATIVE.screen(framed_177(ONE)), '0.177.1') == (('terminal', 1),)
    assert NATIVE.background(NATIVE.screen(framed_177('')), '0.177.1') == ()
    assert NATIVE.background(NATIVE.screen(framed_177(ONE)), VERSION) is None
    assert forms.background_180_steps(NATIVE.screen(framed_177(TWO)))[1] == 'height'


def second(value, version=VERSION, **options):
    seat = seat_with(value, version=version, **options)
    return idle.second(seat, unread(), idle.Hold('tools-unknown', 'tool state unknown'))


@pytest.mark.parametrize(('row', 'tail', 'hold', 'saw'), [
    (INITIAL, 'initial', None, 'nothing in the background'),
    (TWO, 'counted', 'tools-pending', '2 terminals in the background'),
    (ONE, 'counted', 'tools-pending', '1 terminal in the background'),
    ('', 'ended', None, 'nothing in the background'),
    (THREE, 'counted', 'tools-unknown', None),
], ids=['zero before', 'two', 'one', 'zero after', 'unmeasured count'])
def test_the_production_verdict_through_the_door(row, tail, hold, saw):
    """The record leaves the tools unknown (opaque exec, unchanged); the door's screen is read second."""
    state, found, words = second(text(row, tail=TAILS[tail]))
    assert (found.dimension if found else None) == hold
    if saw is not None:
        assert words == saw
    assert state.pending_tools == (() if hold is None else None)


def test_a_real_count_is_never_lifted_on_another_launch():
    state, found, _ = second(text(TWO), version='0.180.1')
    assert found.dimension == 'tools-unknown' and state.pending_tools is None
    state, found, _ = second(text(TWO), launch_pid=4243)
    assert found.dimension == 'tools-unknown' and state.pending_tools is None


# -- unmeasurable widths, masked activity and queue rows: unknown, never an exception or a tail -------------------

ACCENT = 'e\u0301'  # a decomposed accent: its width is not established (types._cells reads None)
REST_AND_COUNT = [(INITIAL, 'initial'), ('', 'ended'), (TWO, 'counted'), (ONE, 'counted')]


@pytest.mark.parametrize(('row', 'tail'), REST_AND_COUNT, ids=['initial', 'ended', 'two', 'one'])
@pytest.mark.parametrize('where', ['continuation', 'status', 'last'])
def test_an_unmeasurable_width_is_unknown(row, tail, where):
    options = dict(tail=TAILS[tail])
    if where == 'continuation':
        options['tail'] = TAILS[tail] + ACCENT
    elif where == 'status':
        options['status'] = STATUS[:-2] + ACCENT
    else:
        options['last'] = LAST[:-2] + ACCENT
    assert _cells(options.get('tail') if where == 'continuation' else options.get(where)) is None
    assert forms.background_180_form(rows(row, **options)) == (None, where if where == 'status' else
                                                                 'last-row' if where == 'last' else 'continuation')
    screen = door(text(row, **options))
    assert type(screen) is not forms.BackgroundCapture and NATIVE.background(screen, VERSION) is None


MASKED = {
    'box row with the interrupt marker': '› generated (13s • esc to interrupt)',
    'box row with an elapsed time alone': '› generated (5s)',
    'status row with an elapsed time': '  GPT-6.2-Sol high · ~/generated (1m 05s)',
    'status row with the interrupt marker': '  GPT-6.2-Sol high · ~/generated · esc to interrupt',
}


@pytest.mark.parametrize(('row', 'tail'), REST_AND_COUNT, ids=['initial', 'ended', 'two', 'one'])
@pytest.mark.parametrize('marker', MASKED.values(), ids=MASKED.keys())
def test_activity_is_found_whatever_class_the_row_takes_first(row, tail, marker):
    assert forms.observed_class(marker) in ('box', 'status')  # an earlier class than activity
    assert forms.background_180_form(rows(row, tail=TAILS[tail], transcript=marker)) == (None, 'activity')
    screen = door(text(row, tail=TAILS[tail], transcript=marker))
    assert type(screen) is not forms.BackgroundCapture and NATIVE.background(screen, VERSION) is None


QUEUE_ROWS = {
    'a preview header': '  Queued follow-up inputs',
    'another preview header': '  Messages to be submitted at end of turn',
    'a preview item': '  ↳ generated follow-up',
    'the queue hint': codex.QUEUE_HINT,
}


@pytest.mark.parametrize(('row', 'tail'), REST_AND_COUNT, ids=['initial', 'ended', 'two', 'one'])
@pytest.mark.parametrize('queued', QUEUE_ROWS.values(), ids=QUEUE_ROWS.keys())
def test_a_queue_row_is_never_the_status_tail(row, tail, queued):
    assert forms.observed_class(queued) == 'indented-2' and 1 <= _cells(queued[2:]) <= 78
    assert forms.background_180_form(rows(row, tail=queued)) == (None, 'continuation')
    screen = door(text(row, tail=queued))
    assert type(screen) is not forms.BackgroundCapture and NATIVE.background(screen, VERSION) is None


def test_the_adapter_reaches_these_forms_only_through_the_control_side_accessor():
    """The 0.180.0 forms live with the door's screen forms; the adapter's background() reaches them through
    capabilities, so no screen module joins the Codex record reader's own set."""
    assert capabilities.background_reader('codex', VERSION) is forms.background_180_steps
    for harness, version in (('codex', '0.177.1'), ('codex', '0.178.0'), ('codex', None), ('claude', VERSION),
                             ('opencode', VERSION), (None, VERSION)):
        assert capabilities.background_reader(harness, version) is None
    assert not hasattr(codex, 'background_180_steps') and not hasattr(codex, '_background_180_steps')


def test_the_version_is_a_measured_rest_version():
    assert VERSION in NATIVE.background_rest_versions and VERSION in NATIVE.background_versions
