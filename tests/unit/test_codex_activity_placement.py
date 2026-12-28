"""Codex activity above the composer: placed, absent, or unknown (generated from fixed-label controls, synthetic text).

One live row must be placed and unambiguous. Transcript prose does not count as a terminal row.
A standalone count rests only through the full measured rest validation."""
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
    # The box stays read and no dialog is named, so the screen is never admitted as unread (blind), which only a box not
    # found or an unknown dialog can be; no start or send-now reads None. The door's single delivery after a proved
    # closed turn (Door.unseen_admission) yields only to interrupt markers in unequivocal history prose or to no sign at
    # all: every case here is a live form, a terminal or count, or a marker in the nearest rows, so each still holds
    # 'current activity unknown' there, whatever the record says.
    from quarterdeck.harness.codex_screen_forms import activity_unseen
    assert read.working is None and read.box is not None
    assert read.unknown is None and read.interruption is None
    assert activity_unseen(read) is None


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


def later_history():
    """The same input and reply, now nineteen rows higher, with a further turn below."""
    earlier = previous_input()
    rows = earlier[19:73] + [' ' * WIDTH] * 19 + earlier[73:]
    rows[54] = ('› ' + 'f' * 34 + ' · ' + 'g' * 31).ljust(WIDTH)
    for index, cells in enumerate((150, 58, 203, 140, 91), 55):
        rows[index] = ('  ' + 'h' * (cells - 2)).ljust(WIDTH)
    rows[62] = '▸ Worked for 1m 13s • 9:42 AM'.ljust(WIDTH)
    rows[64] = ('• ' + 'i' * 17 + ' · ' + 'j' * 6).ljust(WIDTH)
    rows[66] = ('• ' + 'k' * 90).ljust(WIDTH)
    rows[68] = ('  ' + 'l' * 170).ljust(WIDTH)
    rows[70] = '  ' + 'm' * 171
    rows[71] = ' '
    rows[76] = FOOTER.ljust(43)
    return rows


def read_rows(rows):
    return NATIVE.screen_at_width('\n'.join(rows) + '\n', WIDTH)


def test_history_is_read_immediately_at_each_capture_time(monkeypatch):
    from quarterdeck import door
    from .test_codex_plain_rest import seat_with

    monkeypatch.setattr(door, '_sleep', lambda delay: pytest.fail('unexpected redraw wait'))
    # First observation, unchanged observation, and a later capture after another turn.
    for elapsed, history in [(0, previous_input), (228, previous_input), (12365, later_history)]:
        reader = door.Door(seat_with(history()))
        monkeypatch.setattr(door, '_clock', lambda now=elapsed: now)
        screen = reader.activity_screen()
        assert screen.box == '' and screen.working is False


def test_single_reply_and_two_paragraph_control_read_empty_and_at_rest():
    from quarterdeck.harness import codex

    for control, lengths in [(False, (30, 310, 72)), (True, (109, 115, 67))]:
        rows = previous_input(control=control)
        assert len(rows) == 77 and all(codex._cells(line) == WIDTH for line in rows[:-1])
        assert tuple(codex._cells(rows[n].rstrip()) for n in (68, 70, 75)) == lengths
        hits = [(i, m.start()) for i, line in enumerate(rows) for m in codex.COUNT_FRAGMENT.finditer(line)]
        assert hits == ([] if control else [(65, 110)])
        read = read_rows(rows)
        assert read.box == '' and read.working is False and not read.unknown
        assert read.shows == {'model': 'demo-model-33', 'effort': 'high'}


def test_the_same_input_with_another_turn_below_it():
    from quarterdeck.harness import codex

    rows = later_history()
    assert len(rows) == 77
    assert [(i, m.start()) for i, row in enumerate(rows) for m in codex.COUNT_FRAGMENT.finditer(row)] == [(46, 110)]
    assert [codex._cells(row.rstrip()) for row in rows[62:71]] == [29, 0, 28, 0, 92, 0, 172, 0, 173]
    read = read_rows(rows)
    assert read.box == '' and read.working is False and read.unknown is None


@pytest.mark.parametrize('answer', [ANSWER, '• Short.', ANSWER.replace('’', "'"), '• ' + 'z' * (WIDTH - 2)])
def test_reply_length_and_punctuation_do_not_decide_activity(answer):
    assert read_rows(previous_input(answer=answer, phrase='2 background layers')).working is False


@pytest.mark.parametrize('prose', [
    '› Compare 2 background colours', '  2 background colours are available', '• 0 background jobs',
    '  2 background terminals were discussed', '• Print 1 background terminal running · /ps to view · /stop to close',
    '• Examples include 1 background process and 2 background jobs.', '• ' + VERSION_PROSE,
])
def test_prose_in_history_and_the_last_reply_on_either_composer(prose):
    from .test_codex_background_177 import framed

    for text in (framed(transcript=prose), framed(transcript=prose + '\n• Later reply.')):
        read = NATIVE.screen(text)
        assert read.box == '' and read.working is False
    assert screen(prose, '', '').working is False
    assert screen(prose, '', '• Later reply.', '', '').working is False


@pytest.mark.parametrize('live', [WORKING, WORKING_COUNT, TASK, TASK_COUNT])
def test_transcript_prose_does_not_mask_a_running_turn(live):
    from .test_codex_background_177 import framed

    rows = previous_input()
    rows[71] = live.ljust(WIDTH)
    assert read_rows(rows).working is True
    assert NATIVE.screen(framed(live, transcript='• ' + VERSION_PROSE)).working is True
    assert screen('• 2 background layers', '', live, '', '').working is True


@pytest.mark.parametrize('row', ['  └ Found 2 background layers', '  2 background colours'])
def test_live_detail_is_still_checked_for_fragments(row):
    assert eighth(rows=(row,)).working is None


@pytest.mark.parametrize('other', [ONE, ONE.replace('1', '0'), '  2 background terminals',
                                   '• Quoted esc to interrupt', WORKING])
def test_native_conflicts_and_unplaced_interrupts_still_hold(other):
    from .test_codex_background_177 import framed

    rows = previous_input()
    rows[10] = other.ljust(WIDTH)
    assert read_rows(rows).working is None
    assert NATIVE.screen(other + '\n' + framed(transcript='• ' + VERSION_PROSE)).working is None


@pytest.mark.parametrize('count', [ONE, ONE.replace('1 background terminal', '2 background terminals')])
def test_prose_and_a_real_count_still_hold_readiness(count):
    from .test_codex_background_177 import framed, second

    prose = '• ' + VERSION_PROSE
    plain = '\n'.join([prose, '', count, '', '', *SUFFIX[:-1], '  ? for shortcuts']) + '\n'
    for version, text in [('0.166.0', plain), ('0.177.1', framed(count, transcript=prose))]:
        read = NATIVE.screen(text)
        assert read.box == '' and read.working is False
        assert NATIVE.background(read, version) == (('terminal', int(count.split()[0])),)
        state, hold, _ = second(version, text)
        assert hold.dimension == 'tools-pending' and state.pending_tools is None
        assert NATIVE.screen(ONE + '\n' + text).working is None


@pytest.mark.parametrize('count', [ONE.replace('1', '0'), ONE.replace('terminal', 'terminals'),
                                   ONE.replace('terminal', 'job'), ONE.replace('/ps', '/other')])
def test_prose_does_not_clear_a_malformed_status_row(count):
    from .test_codex_background_177 import framed

    assert NATIVE.screen(framed(count, transcript='• ' + VERSION_PROSE)).working is None
    assert screen('• ' + VERSION_PROSE, count, '', '').working is None


def test_the_same_reading_preserves_the_draft_text():
    read = read_rows(previous_input(box='Keep this draft'))
    assert read.working is False and read.box.rstrip(' ') == 'Keep this draft'


def test_transcript_prose_changes_no_independent_idle_proof():
    from .test_codex_plain_rest import held, seat_with, rows

    lines = rows()
    lines[10] = '• 2 background colours'
    assert read_rows(lines).working is False
    assert held(seat_with(lines))[0]
