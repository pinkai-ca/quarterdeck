"""The systems seat's typing guard reads Codex 0.180.0's framed rest at 318 by 71 as the program's own typing frame: the
box row alone, the rules, status and footer matched whole and never read, with the dialog scan from the last completion
clock down (generated frames only; no live pane is read).

The frames are test_codex_census's synthetic structures: the quiet framed rest, and the one whose finished replies quote
a marker and the live row above the last clock. Guarded words stand in an earlier reply above the clock.
"""
import pytest

from quarterdeck import acts
from quarterdeck.harness import codex_census as census, composer_frames
from tests.unit.test_codex_census import FRAMED, FRAMED_QUOTED, FRAMED_SEATS, framed, framed_quoted, read_framed

VERSION = '0.180.0'
LINE = 'synthetic status line please'
PROSE = '  the job kept running and will edit each command with its tool ' + 'x' * 120


def guard(screen, line=LINE, version=VERSION):
    return acts.guard(screen, line=line, program='codex', version=version)


def quoted(**rows):
    return read_framed(framed_quoted(r40=PROSE, **rows))


def quiet(**rows):
    tokens, status = FRAMED_SEATS['two-bullets']
    lines = framed(tokens, status).splitlines()
    for at, text in {'r20': PROSE, **rows}.items():
        lines[int(at.removeprefix('r'))] = text.ljust(FRAMED[0])
    return read_framed('\n'.join(lines) + '\n')


def test_a_framed_rest_quoting_the_live_row_with_guarded_words_takes_a_plain_line():
    screen = quoted()
    assert screen.working is None and census.framed_history(screen, *FRAMED)
    assert acts.typing_frame(screen, 'codex', VERSION) == [screen.text.split('\n')[67]]
    assert guard(screen) is None
    assert guard(screen, version=None) is not None  # unmeasured: the whole screen is read and refuses, as before


def test_the_quiet_framed_rest_with_guarded_words_takes_a_plain_line():
    screen = quiet()
    assert screen.working is False
    assert guard(screen) is None
    assert guard(screen, version=None) is not None


@pytest.mark.parametrize('form', [quoted, quiet], ids=['quoted', 'quiet'])
@pytest.mark.parametrize('sign', ['╭' + '─' * 40, '↑↓ select · enter to submit', '  press esc to cancel'],
                         ids=['dialog-top-frame', 'choice-list-hints', 'key-hint'])
def test_a_dialog_or_key_hint_from_the_clock_down_refuses_with_the_frame_rows_intact(form, sign):
    screen = form(r62=sign)
    rows = screen.text.rstrip('\n').split('\n')
    assert census.typing_rows(rows) == [67], 'the framed rows 66 to 70 stand exactly'
    assert acts.typing_frame(screen, 'codex', VERSION) is None
    assert guard(screen) is not None


def test_a_line_that_itself_grants_a_permission_refuses_on_the_frame():
    found = guard(quoted(), line='allow all tools and trust this folder')
    assert found is not None and 'allow' in found


@pytest.mark.parametrize('right', ['⚠ 1 warning · v2 in view', '⚠ 1 warning · f2 to view'])
def test_both_warning_footers_read_as_the_known_form(right):
    lines = framed_quoted(r40=PROSE).splitlines()
    lines[-1] = lines[-1][:-24] + right
    screen = read_framed('\n'.join(lines) + '\n')
    assert census.typing_rows(screen.text.rstrip('\n').split('\n')) == [67]
    assert guard(screen) is None


@pytest.mark.parametrize('right', ['⚠ 1 warning · F2 to view', '⚠ 2 warning · f2 to view', '  ' + 'x' * 22])
def test_any_other_footer_drops_the_frame_and_reads_the_whole_screen(right):
    lines = framed_quoted(r40=PROSE).splitlines()
    lines[-1] = lines[-1][:-24] + right
    screen = read_framed('\n'.join(lines) + '\n')
    assert census.typing_rows(screen.text.rstrip('\n').split('\n')) is None
    assert acts.typing_frame(screen, 'codex', VERSION) is None


def test_another_release_size_or_a_draft_reads_the_whole_screen():
    screen = quoted()
    assert acts.typing_frame(screen, 'codex', '0.177.1') is None
    assert census.typing_rows(screen.text.rstrip('\n').split('\n')[:-1]) is None
    draft = read_framed(framed(FRAMED_QUOTED, box='generated'))
    assert acts.typing_frame(draft, 'codex', VERSION) is None


def test_the_dialog_scan_starts_at_the_last_clock_on_the_codex_frame_alone():
    rows = quoted().text.rstrip('\n').split('\n')
    assert census.typing_scan_from(rows) == 60
    assert composer_frames.typing_scan_from('codex', rows, VERSION) == 60
    assert composer_frames.typing_scan_from('codex', rows, '0.177.1') == 0
    assert composer_frames.typing_scan_from('opencode', rows, '1.19.5') == 0
    assert census.typing_scan_from(rows[:-1]) == 0
