"""Codex's start-up art beside its composer, as the reader reads it today: generated frames in the unframed 0.177.1 rest
layout (art, the composer's row, one blank row, the status row, the hint row). No program runs.

Art above a whole placeholder is the empty box, whole or half drawn. Everything else stays text in the box: a placeholder
cut short, art under the composer's row (a pasted draft can put it there, and no measured start-up does), a person's
text under the art, pasted art and a draft of several lines. The false readings seen just after fresh starts are not
reproduced by any measured layout; the service keeps the frame that raises one (box_text_frames).
"""

import pytest

from quarterdeck.harness.codex import PLACEHOLDER, UNFRAMED_FOOTER, CodexHarness

NATIVE = CodexHarness()
STATUS = '  synthetic-model high · ~/generated'
ART = ['⠀⣀⣤⣶⣿⣿⣶⣤⣀', '⣴⣿⠟⠋⠁ ⠈⠙⠻⣿⣦', '⠹⣿⣦⣄⡀⢀⣠⣴⣿⠏', '⠀⠈⠛⠿⣿⣿⠿⠛⠁']  # generated art, not the program's
# A taller generated figure standing in for a start-up logo: made up row by row, no capture of any program's art.
FIGURE = [''.join(chr(0x2800 + (row * 37 + col * 11) % 256) for col in range(8 + 2 * min(row, 8 - row)))
        for row in range(9)]


def frame(art: list[str], composer: list[str]) -> str:
    """Art centred in blank rows, then the composer's rows, one blank row, the status row and the hint row."""
    rows = [''] * 3 + [' ' * 30 + row for row in art] + [''] + composer + ['', STATUS, UNFRAMED_FOOTER]
    return '\n'.join(rows) + '\n'


EMPTY = '› ' + PLACEHOLDER


@pytest.mark.parametrize('art', [FIGURE, FIGURE[:4], FIGURE[-1:], ART, []],
                         ids=['whole-figure', 'top-half-drawn', 'last-row-only', 'small-figure', 'no-art'])
def test_art_above_a_whole_placeholder_reads_the_empty_idle_box(art):
    screen = NATIVE.screen(frame(art, [EMPTY]))
    assert (screen.box, screen.working, screen.unknown, screen.starting) == ('', False, None, False)


@pytest.mark.parametrize('cut', [PLACEHOLDER[:3], PLACEHOLDER[:12], PLACEHOLDER[:-1], PLACEHOLDER[1:]])
@pytest.mark.parametrize('art', [FIGURE, ART, []], ids=['figure', 'small-figure', 'no-art'])
def test_a_placeholder_cut_short_stays_text_in_the_box(art, cut):
    screen = NATIVE.screen(frame(art, ['› ' + cut]))
    assert screen.box == cut and screen.box.strip()


@pytest.mark.parametrize('first', [EMPTY, '› '], ids=['under-the-placeholder', 'under-a-bare-row'])
@pytest.mark.parametrize('below', [FIGURE[:5], ART[:1], ['', ART[2]]], ids=['figure-rows', 'one-row', 'after-blank'])
def test_art_under_the_composer_s_row_stays_text_in_the_box(first, below):
    """A pasted draft can show art there, and no measured start-up does: it is never read as the empty box."""
    screen = NATIVE.screen(frame([], [first] + ['  ' + row if row else '' for row in below]))
    assert screen.box is not None and screen.box.strip() and screen.box != ''


@pytest.mark.parametrize(('composer', 'box'), [
    (['› a generated draft'], 'a generated draft'),
    (['› first line', '  second line'], 'first line\nsecond line'),
    (['› ' + ART[0], '  ' + ART[1]], ART[0] + '\n' + ART[1]),  # pasted art
    (['› a caption', '  ' + ART[0]], 'a caption\n' + ART[0]),  # text with art under it
    (['› ' + ART[0], '  then words'], ART[0] + '\nthen words'),  # art with text under it
    (['› ' + PLACEHOLDER, '  and more'], PLACEHOLDER + '\nand more'),  # the placeholder's words typed, then more
])
@pytest.mark.parametrize('art', [FIGURE, FIGURE[:4], ART], ids=['figure', 'half-drawn', 'small-figure'])
def test_a_person_s_text_under_the_art_stays_whole(art, composer, box):
    screen = NATIVE.screen(frame(art, composer))
    assert screen.box == box
