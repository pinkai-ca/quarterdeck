"""Why a readable Codex screen's activity is unknown (codex_screen_forms.activity_class), for the door's single
delivery after a closed turn. Generated frames at the measured geometry of the crew's short panes, 318 by 71 with the
composer's first row at 67, padded as the program pads them; synthetic text only. The screen reader's own output is
unchanged: every frame here still reads working None."""
import pytest

from quarterdeck.harness import codex_screen_forms as forms
from quarterdeck.harness.codex import PLACEHOLDER, UNFRAMED_FOOTER, CodexHarness

NATIVE = CodexHarness()
WIDTH, HEIGHT, PROMPT = 318, 71, 67
STATUS = '  test-model high · /srv/generated/workspace'
PROSE = '  The generated notes quote esc to interrupt as a phrase of the program.'
WORKING = '• Working (1m 05s • esc to interrupt)'
TASK = '• Running generated check (13s • esc to interrupt)'
TASK_COUNT = '• Running generated check (13s • esc to interrupt) · 1 background terminal running · /ps to vie…'
DETAIL = '  └ generated task row'
ONE = '  1 background terminal running · /ps to view · /stop to close'


def frame(rows=None, *, box=None):
    """The 71-row frame: history, the last reply's rows at 62 and 64, padded blanks, the composer at 67, a padded
    blank, the standard status and the agents footer. ROWS maps a row index to its text."""
    lines = [''] * HEIGHT
    lines[0] = '• Generated earlier reply.'
    lines[27] = '• Generated reply.'
    lines[61], lines[63], lines[65], lines[66] = ' ' * WIDTH, ' ' * WIDTH, ' ', ' ' * WIDTH
    lines[62], lines[64] = '  generated closing line', '  generated last line'
    lines[PROMPT] = '› ' + (PLACEHOLDER if box is None else box)
    lines[68], lines[69], lines[70] = ' ' * WIDTH, STATUS, UNFRAMED_FOOTER
    for at, text in (rows or {}).items():
        lines[at] = text
    return NATIVE.screen('\n'.join(lines) + '\n')


def test_history_prose_at_row_28_is_a_mention_and_the_reader_is_unchanged():
    read = frame({28: PROSE})
    assert read.box == '' and read.working is None and read.unknown is None  # the reader's own output, as before
    assert forms.activity_class(read) == forms.MENTION
    assert forms.activity_unseen(read) == 'marker read as transcript text'


@pytest.mark.parametrize('prose', [
    PROSE,
    '  a sentence where esc to interrupt is quoted, then more words',
    '    deeper indented prose naming esc to interrupt twice: esc to interrupt',
    '  prose with 2 background colours and esc to interrupt mentioned',
], ids=['quoted', 'mid-sentence', 'deeper, twice', 'beside a count word'])
def test_demonstrable_prose_in_history_is_a_mention(prose):
    assert forms.activity_class(frame({28: prose})) == forms.MENTION


@pytest.mark.parametrize(('rows', 'label'), [
    ({28: WORKING}, 'live-form'),
    ({28: TASK}, 'live-form'),
    ({28: TASK_COUNT}, 'live-form'),
    ({28: '  ' + WORKING}, 'live-form'),  # a whole working row, even quoted inside prose
    ({28: '  (13s • esc to interrupt)'}, 'live-form'),  # a live row's tail, wrapped onto its own row
    ({28: '  a row ending 9s •esc to interrupt'}, 'live-form'),  # the elapsed form, however spaced
    ({28: '• Generated text (esc to interrupt)'}, 'wrap'),  # a bullet row at column 0
    ({28: 'esc to interrupt at column zero'}, 'wrap'),
    ({28: '  esc to interrupt) opens the row'}, 'wrap'),  # a row opening on the marker
    ({28: '  generated words (esc to interrupt)'}, 'wrap'),  # a parenthesis before the marker
    ({28: '  generated • esc to interrupt'}, 'wrap'),  # a bullet before the marker
    ({27: '• Running a long generated title (13s •', 28: '  then the words esc to interrupt follow'}, 'wrap'),
    ({28: ONE}, 'terminal'),
    ({30: '  2 background terminals', 28: PROSE}, 'terminal'),
    ({64: '  generated last line naming esc to interrupt'}, 'nearest'),  # the nearest non-blank row
    ({62: '  generated line naming esc to interrupt', 64: '  generated last line'}, 'nearest'),  # its detail rows
    ({64: '  the last line counts 2 background colours', 28: PROSE}, 'terminal'),  # the nearest row is the count row
    ({61: '  the reply counts 2 background colours', 62: '  generated', 63: '  generated', 28: PROSE}, 'nearest'),
    ({PROMPT - 3: '  2 background colours', 28: PROSE}, 'terminal'),  # a count at the count position
    ({}, 'reading'),  # no marker at all: the reader reads it at rest, never unknown
], ids=['working', 'task', 'task with count', 'quoted working row', 'tail', 'elapsed', 'bullet row', 'column 0',
        'opens on marker', 'parenthesis', 'bullet before', 'under an open bullet', 'terminal row', 'terminal elsewhere',
        'nearest', 'nearest detail', 'nearest count', 'nearest run', 'count position', 'unmarked'])
def test_live_forms_and_ambiguous_signs_anywhere_still_hold(rows, label):
    read = frame(rows)
    assert forms.activity_class(read) == label
    assert forms.activity_unseen(read) is None


def test_the_measured_working_placement_holds_whatever_is_in_history():
    """A measured working placement: the live row at the prompt less 4, one detail row, two padded blanks, and an
    older marker in history. The reader reads it unknown (the padded gap); it is never read as not seen."""
    read = frame({7: PROSE, 61: '    generated indented row', 62: ' ' * WIDTH, 63: TASK_COUNT, 64: DETAIL})
    assert read.working is None
    assert forms.activity_class(read) == 'live-form' and forms.activity_unseen(read) is None


def test_a_marker_under_the_composer_holds():
    read = frame({28: PROSE, 69: STATUS + ' esc to interrupt'})
    assert forms.activity_class(read) == 'below' and forms.activity_unseen(read) is None


@pytest.mark.parametrize('change', ['box', 'working', 'unknown', 'queued', 'starting', 'interruption', 'fresh'])
def test_only_a_readable_empty_or_typed_box_with_unknown_activity_is_classified(change):
    from dataclasses import replace
    read = frame({28: PROSE})
    altered = {'box': dict(box=None), 'working': dict(working=False), 'unknown': dict(unknown='generated'),
               'queued': dict(queued=1), 'starting': dict(starting=True), 'interruption': dict(interruption=object()),
               'fresh': dict(fresh='generated')}[change]
    assert forms.activity_class(replace(read, **altered)) == 'reading'


def test_the_message_s_own_rows_are_never_read_for_activity():
    """After the paste the box holds the message: a marker in it says nothing, the rows above still decide."""
    read = frame({28: PROSE}, box='a generated message that says esc to interrupt and 1 background terminal running')
    assert read.box and read.working is None
    assert forms.activity_class(read) == forms.MENTION


def test_no_sign_at_all_is_unaccounted_and_yields_with_its_own_label():
    """Unknown activity with no marker, live form, count or terminal row: the reader gives it on no measured frame
    today, so it is built here; it yields under its own fixed words, never as a mention."""
    from dataclasses import replace
    read = replace(frame({}), working=None)
    assert forms.activity_class(read) == forms.UNACCOUNTED
    assert forms.activity_unseen(read) == 'activity unaccounted'
    assert forms.UNSEEN_LABELS == {forms.MENTION: 'marker read as transcript text',
                                   forms.UNACCOUNTED: 'activity unaccounted'}


@pytest.mark.parametrize('rows', [{64: WORKING}, {30: ONE}, {PROMPT - 3: '  2 background colours'},
                                  {64: '  generated last line naming esc to interrupt'}],
                         ids=['live form', 'terminal row', 'count position', 'nearest marker'])
def test_a_built_unknown_with_any_sign_is_never_unaccounted(rows):
    from dataclasses import replace
    read = replace(frame(rows), working=None)
    assert forms.activity_class(read) not in forms.UNSEEN_LABELS and forms.activity_unseen(read) is None


def test_the_framed_composer_reads_the_same_way():
    from .test_codex_background_177 import framed
    read = NATIVE.screen(PROSE + '\n' + framed(transcript='• Generated reply.'))
    assert read.box == '' and read.working is None
    assert forms.activity_class(read) == forms.MENTION
    live = NATIVE.screen(WORKING + '\n' + framed(transcript='• Generated reply.'))
    assert forms.activity_class(live) == 'live-form'


def test_only_codex_has_the_reader():
    from quarterdeck.harness import NAMES, capabilities
    assert capabilities.activity_unseen_reader('codex') is forms.activity_unseen
    assert all(capabilities.activity_unseen_reader(name) is None for name in NAMES if name != 'codex')
