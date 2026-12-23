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


@pytest.mark.parametrize('case', {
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


# Two observations 228 seconds apart had the same geometry and the same text.
# Generated rows only. All glyphs occupy one cell, including the curly quote and dashes.
WIDTH = 319
VERSION_PROSE = '7.432.0 background shading wide'
ANSWER = '• Example’s ' + 'r' * 142 + ' background shading ' + 's' * 136


def previous_input(*, control=False, phrase=VERSION_PROSE, answer=ANSWER, box=None):
    """Plain composer, 77 rows. Vary the input separately from the width of the last answer."""
    rows = [''] * 77
    first = 60 if control else 62
    for n in ((3, 16, 34, 46) if control else (32, 41, 54)):
        rows[n:n + 2] = ['› Generated question', '  Additional detail']
        rows[n + 4] = '• Generated response'
    rows[first] = ('› ' + 'q' * (22 if control else 24) + ' · simulation · ').ljust(53 if control else 55, 'q')
    if control:
        rows[61:64] = ['  ' + 'a' * 75 + '–' + 'b' * 237, '  ' + 'c' * 313, '  ' + 'd' * 98]
        rows[66] = '▸ Worked for 35s • 10:43 AM'
        rows[68] = '• ' + 'x' * 62 + '–' + 'y' * 44
        rows[70] = '  ' + 'y' * 70 + '’' + 'z' * 42
    else:
        rows[63] = '  ' + 'a' * 184 + '–' + 'b' * 130
        rows[64] = '  ' + 'c' * 316
        rows[65] = ('  ' + 'd' * 101 + ' ' + phrase + ' – generated prose').ljust(242, 'e')
        rows[68] = '▸ Worked for 2m 08s • 10:43 AM'
        rows[70] = answer
    rows[73] = SUFFIX[0] if box is None else '› ' + box
    rows[75] = '  demo-model-33 high · ~/example/project · ' + 't' * (24 if control else 29)
    rows[76] = FOOTER + ' ' if box is None else ''
    return [s.ljust(WIDTH) for s in rows[:-1]] + [rows[-1]]


def read_rows(rows):
    return NATIVE.screen_at_width('\n'.join(rows) + '\n', WIDTH)


def test_unchanged_history_is_read_immediately_at_both_capture_times(monkeypatch):
    from quarterdeck import door
    from .test_codex_plain_rest import seat_with

    reader = door.Door(seat_with(previous_input()))
    monkeypatch.setattr(door, '_sleep', lambda delay: pytest.fail('unexpected redraw wait'))
    for elapsed in (0, 228):
        monkeypatch.setattr(door, '_clock', lambda now=elapsed: now)
        screen = reader.activity_screen()
        assert screen.box == '' and screen.working is False


def test_single_reply_and_two_paragraph_control_read_empty_and_at_rest():
    from quarterdeck.harness import codex

    for control, lengths in [(False, (30, 310, 72)), (True, (109, 115, 67))]:
        rows = previous_input(control=control)
        assert len(rows) == 77 and all(codex._cells(line) == WIDTH for line in rows[:-1])
        assert tuple(codex._cells(rows[n].rstrip()) for n in (68, 70, 75)) == lengths
        assert [i for i, line in enumerate(rows) if codex.COUNT_FRAGMENT.search(line)] == ([] if control else [65])
        read = read_rows(rows)
        assert read.box == '' and read.working is False and not read.unknown
        assert read.shows == {'model': 'demo-model-33', 'effort': 'high'}


@pytest.mark.parametrize('answer', [ANSWER, '• Short.', ANSWER.replace('’', "'"), '• ' + 'z' * (WIDTH - 2)])
def test_reply_length_and_punctuation_do_not_decide_activity(answer):
    assert read_rows(previous_input(answer=answer)).working is False
    assert read_rows(previous_input(answer=answer, phrase='2 background jobs reported')).working is None


@pytest.mark.parametrize('phrase', [
    '0 background shading changes', '7.0 background shading changes', '7.432.0 background',
    '7.432.0 background terminal running', '7.432.0 background terminals running',
    '7.432.0 background shading and 2 background jobs', '7.432.0 background shading esc to interrupt',
])
def test_a_count_or_ambiguous_fragment_in_the_same_position_still_holds(phrase):
    read = read_rows(previous_input(phrase=phrase))
    assert read.box == '' and read.working is None


@pytest.mark.parametrize('index, replacement', [
    (62, '• Not an input'), (67, '  Extra line'), (68, '▸ Unrecognised timing'),
    (70, '• Running (12s • different hint)'), (71, WORKING), (72, ONE),
    (10, '• Quoted esc to interrupt'), (10, '  3 background tasks'),
])
def test_missing_history_or_competing_evidence_preserves_the_hold(index, replacement):
    rows = previous_input()
    rows[index] = replacement.ljust(WIDTH)
    read = read_rows(rows)
    assert read.box == '' and read.working is None


def test_same_long_reply_during_a_turn_is_never_rest():
    rows = previous_input()
    rows[70:73] = [ANSWER.ljust(WIDTH), WORKING.ljust(WIDTH), ' ' * WIDTH]
    assert read_rows(rows).working is None  # placed activity plus a separate fragment still conflict
    rows[65] = '  Ordinary prose'.ljust(WIDTH)
    assert read_rows(rows).working is True


def test_the_same_reading_preserves_the_draft_text():
    read = read_rows(previous_input(box='Keep this draft'))
    assert read.working is False and read.box.rstrip(' ') == 'Keep this draft'


def test_version_prose_changes_no_independent_background_proof():
    from .test_codex_plain_rest import held, seat_with

    rows = previous_input()
    assert held(seat_with(rows))[0]
    rows[72] = rows[74] = '─' * WIDTH
    assert read_rows(rows).working is None
