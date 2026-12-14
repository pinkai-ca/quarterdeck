"""Codex activity above the composer: placed, absent, or unknown (generated from fixed-label controls, synthetic text).

True only for one live row in its measured form and place with nothing else above; any other activity text, marker or
count above the composer is unknown, never rest; a sole count rests only through the full measured rest validation."""
import pytest

from quarterdeck.harness.codex import CodexHarness

NATIVE = CodexHarness()
STATUS = '  GPT-6.2-Sol high · /srv/generated/workspace'
FOOTER = '  ← for agents · ? for shortcuts'
SUFFIX = ['› Ask Codex to do anything', '', STATUS, FOOTER]
WORKING = '• Working (1m 05s • esc to interrupt)'
WORKING_COUNT = '• Working (1m 05s • esc to interrupt) · 1 background terminal running · /ps to view · /stop to close'
TASK_COUNT = '• Running generated check (13s • esc to interrupt) · 1 background terminal running · /ps to vie…'
TASK = '• Running generated check (13s • esc to interrupt)'
ROW = '  └ generated task row'
ONE = '  1 background terminal running · /ps to view · /stop to close'


def screen(*above, suffix=SUFFIX):
    return NATIVE.screen('\n'.join(['• Generated reply.', *above, *suffix]) + '\n')


def eighth(live=WORKING, rows=(ROW,), gap=('', '')):  # the standard 'Working' row, eight rows from the bottom
    return screen('', live, *rows, *gap)


def ninth(live=TASK_COUNT, rows=(ROW, ROW), gap=('', '')):  # a task's activity row, nine rows from the bottom
    return screen(live, *rows, *gap)


@pytest.mark.parametrize('read', [eighth(), eighth(WORKING_COUNT), ninth(), ninth(TASK)],
                         ids=['eighth', 'eighth with count', 'ninth with count', 'ninth'])
def test_the_measured_live_rows_are_working(read):
    assert read.box == '' and read.working is True and read.unknown is None


def test_the_nearest_live_row_is_working_as_before():
    assert screen('', WORKING, '', '').working is True


@pytest.mark.parametrize('read', {
    'stale working row in the transcript': screen(WORKING, '', 'more text', '', ''),
    'an earlier marker with the placed row': screen(TASK, '', '• Generated.', '', WORKING, ROW, '', ''),
    'marker on a non-live row': screen('• Generated text (esc to interrupt)', '', ''),
    'two markers on the live row': eighth(WORKING + ' esc to interrupt'),
    'a count fragment in the title': eighth('• Checking 2 background jobs (5s • esc to interrupt)'),
    'a count fragment in the title beside the note': eighth(
        '• Checking 2 background jobs (5s • esc to interrupt) · 1 background terminal running…'),
    'a quoted marker in the title': eighth('• Quoting "(3s • esc to interrupt)" (5s • esc to interrupt)'),
    'a count fragment in the nearest title': screen('', '• Checking 2 background jobs (5s • esc to interrupt)', '', ''),
    'a quoted marker in the nearest title': screen('', '• Quoting "(3s • esc to interrupt)" (5s • esc to interrupt)', '', ''),
    'a count fragment on an indented row': eighth(rows=('  2 background terminals',)),
    'a second count with the live row': screen(ONE, '', WORKING, ROW, '', ''),
    'a count with the wrong noun': eighth('• Working (5s • esc to interrupt) · 1 background terminals running…'),
    'other text after the live row': eighth(WORKING + ' generated'),
    'working row with two indented rows': eighth(rows=(ROW, ROW)),
    'task row with one indented row': ninth(rows=(ROW,)),
    'three indented rows': ninth(rows=(ROW, ROW, ROW)),
    'one blank row under the rows': ninth(gap=('',)),
    'three blank rows under the rows': ninth(gap=('', '', '')),
    'the layout over a draft': NATIVE.screen(
        '\n'.join([TASK_COUNT, ROW, ROW, '', '', '› generated draft', '', STATUS, FOOTER]) + '\n'),
    'the layout over another footer': NATIVE.screen(
        '\n'.join([TASK_COUNT, ROW, ROW, '', '', *SUFFIX[:3], '  ? for shortcuts']) + '\n'),
}.items(), ids=lambda item: item[0])
def test_unplaced_or_conflicting_activity_is_unknown_with_the_box_kept(case):
    read = case[1]
    # The box stays read and no dialog is named: the door holds 'current activity unknown' and never admits the screen
    # as unread (blind), which only a box not found or an unknown dialog can be; no start or send-now reads None.
    assert read.working is None and read.box is not None
    assert read.unknown is None and read.interruption is None


@pytest.mark.parametrize('read', [screen('', ''), screen('• Worked for 3s', '', '')], ids=['rest', 'after a turn'])
def test_rest_on_each_codex_seat_shape_stays_rest(read):
    assert read.box == '' and read.working is False


def test_a_count_away_from_the_measured_rest_form_is_unknown():
    assert screen(ONE, '', '').working is None  # an unframed 0.177.1 count: no measured rest form holds it
