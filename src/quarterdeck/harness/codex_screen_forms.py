"""Launch-bound Codex screen forms used by the door."""

from dataclasses import dataclass
import os
import re

from .capabilities import ProviderWaitScreen
from .codex import FramedScreen  # codex reaches this module only through capabilities, lazily: no cycle at load
from .types import Screen


WAIT_MENU = (
    '',
    '',
    '  Giving this request a little extra thought',
    "  If you'd rather not wait, retry with a faster model. It may be less capable of handling complex requests.",
    '',
    '',
    '› 1. Retry with a faster model',
    '  2. Dismiss and keep waiting',
    '  3. Learn more',
    '',
    '  No action is required. Codex will keep waiting, and this menu will close when the response is ready.',
    '',
)


def provider_wait(text, pane, read_launch):
    """Both 0.166.0 captures have this bottom block, with variable right padding."""
    rows = text.split('\n')
    if rows[-1] == '':
        rows.pop()  # capture-pane's final newline is separate from the final blank row
    if tuple(row.rstrip(' ') for row in rows[-len(WAIT_MENU):]) != WAIT_MENU:
        return None
    launch = read_launch()
    if (launch is None or pane.dead or pane.in_mode
            or (launch.version, launch.pane, launch.pid) != ('0.166.0', pane.id, pane.pid)):
        return None
    return ProviderWaitScreen(text, box=None, working=True, launch_key=(pane.id, pane.pid, launch.at, launch.version))


# A Braille cell with exactly one of its eight dots raised: the start-up animation's only mark.
SPARKLE = frozenset(chr(0x2800 | 1 << dot) for dot in range(8))


def _sparkle_only(row):
    return all(cell == ' ' or cell in SPARKLE for cell in row)


def startup_animation(screen):
    """A new launch's empty composer under its start-up animation: never a writable box.

    Measured on new launches of the crew's Codex, some seconds after a fresh start, in four frames: the empty
    composer's placeholder with scattered single-dot Braille cells after it, on the row just above it and on the one
    row just below it, and the standard status line (no fast tier, not ultra) exactly two rows below the composer. The
    door read those cells as text in the box. Only that shape matches, and only on the box the reader itself read
    from that composer: the placeholder first on the composer's row (the program draws it only over an empty
    composer); each of the three rows holding at least one single-dot cell and nothing but those cells and spaces.
    Any other mark, row count, status form or box is read as before. The door applies it only within the launch's
    start-up bound (Door.read_frame).
    """
    from .base import trimmed
    from .codex import FAST_STATUS_LINE, FramedScreen, PLACEHOLDER, STATUS_LINE

    if (type(screen) is FramedScreen or screen.box is None or not screen.box.strip() or screen.unknown
            or screen.interruption or screen.starting or screen.fresh is not None):
        return False
    lines = screen.text.rstrip('\n').split('\n')
    status_at = next((at for at in range(len(lines) - 1, -1, -1)
                      if STATUS_LINE.match(lines[at]) or FAST_STATUS_LINE.match(lines[at])), None)
    status = STATUS_LINE.match(lines[status_at]) if status_at is not None else None
    if status is None or status.group(2) == 'ultra' or status_at < 3:
        return False  # no standard status line last: a fast or ultra reading is never inferred
    above, composer, below = lines[status_at - 3:status_at]
    head = '› ' + PLACEHOLDER
    if not composer.startswith(head):
        return False
    marked = (above, composer[len(head):], below)
    if not all(_sparkle_only(row) and any(cell in SPARKLE for cell in row) for row in marked):
        return False
    # The box the reader read from this composer and its one row below, and no other.
    return screen.box == '\n'.join(trimmed([composer[2:], below[2:] if below.startswith('  ') else below]))


# -- 0.177.1's plain empty rest at the crew's size --------------------------------------------------------------------
# Measured passively on six idle crew seats running 0.177.1 (17 December): the plain composer (no frame), at the
# Door's own pane width 319 and exactly 77 rows, the record otherwise idle. Only this negative form is read: it
# settles a record's unknown tool state to nothing in the background, and nothing else.

PLAIN_REST_VERSION = '0.177.1'
PLAIN_REST_GEOMETRY = (319, 77)  # the Door's pane width and height, both as measured


def crew_working_holds(screen, version) -> bool:
    """Whether a crew seat's screen of this release, read working, waits for its turn's end before anything is typed:
    the plain composer (type Screen, never a FramedScreen or another capture) with its working sign positively seen,
    whether its box is read (the plain crew reader's or the adapter's own plain reading) or unread, on 0.180.0 alone.
    How this composer takes typed input during a turn is not measured: the hint under its box names a queue key of
    its own, and a delivery typed into it once stayed in the box. So it is not treated as queueing as the door types."""
    return version == BACKGROUND_180_VERSION and type(screen) is Screen and screen.working is True


def crew_turn_holds(screen, version) -> bool:
    """Every crew capture on 0.180.0 can miss the working sign, including a framed composer.
    Door.record_turn_holds checks the launch's open turn before a paste (law: record-first)."""
    return version == BACKGROUND_180_VERSION and isinstance(screen, Screen)


@dataclass(frozen=True)
class PlainRestCapture(Screen):
    """A plain, empty, not-working composer the Door captured from a pane of exactly the measured geometry, in a
    launch of exactly the measured version: the width is the Door's own pane, never inferred from the text."""

    frame_width: int = 0
    version: str = ''
    launch_key: tuple = ()


def plain_capture(screen, pane, read_launch, fresh_pane=None):
    """The Door's capture as a PlainRestCapture, or None: only a plain Screen (never framed, never another form),
    empty and not working, nothing unknown, interrupted, starting, fresh or queued, from a live pane of exactly the
    measured geometry, whose launch is exactly the measured version on that same pane and process. A matched framed
    composer is given to background_capture (0.180.0's measured rests: the counted form at 80 by 50, every form at
    the crew's 318 by 71 and 319 by 77) and then to framed_capture, each under its own conditions; any other form is
    None."""
    if type(screen) is FramedScreen:
        return (background_capture(screen, pane, read_launch, fresh_pane=fresh_pane)
                or framed_capture(screen, pane, read_launch))
    if (type(screen) is not Screen or screen.box != '' or screen.working is not False or screen.unknown
            or screen.interruption is not None or screen.starting or screen.fresh is not None or screen.queued):
        return None
    # Every pane fact is required and read without assuming it: an absent one is no witness (fail closed).
    facts = tuple(getattr(pane, name, None) for name in ('id', 'pid', 'width', 'height', 'dead', 'in_mode'))
    pane_id, pane_pid, width, height, dead, in_mode = facts
    if (pane_id is None or pane_pid is None or dead is not False or in_mode is not False
            or (width, height) != PLAIN_REST_GEOMETRY):
        return None
    if len(screen.text.removesuffix('\n').split('\n')) != PLAIN_REST_GEOMETRY[1]:
        return None
    try:
        launch = read_launch()
    except (OSError, ValueError):
        return None
    key = launch_key(launch)
    if key is None or key[3] != PLAIN_REST_VERSION or key[:2] != (pane_id, pane_pid):
        return None
    return PlainRestCapture(**vars(screen), frame_width=width, version=key[3], launch_key=key)


@dataclass(frozen=True)
class FramedRestCapture(FramedScreen):
    """A matched framed, empty, not-working composer the Door captured from a pane of exactly the measured geometry,
    in a launch of exactly the measured version: the frame's own width is the pane's, and the launch is bound to it.
    Still a FramedScreen, so every framed reading (its status, its controls) reads it as before."""

    version: str = ''
    launch_key: tuple = ()


def framed_capture(screen, pane, read_launch):
    """The Door's capture of a matched framed composer as a FramedRestCapture, or None: the same conditions as
    plain_capture (empty, not working, nothing unknown, interrupted, starting, fresh or queued; every pane fact
    present; the measured geometry and row count; the launch exactly the measured version on that pane and process),
    and the frame's width exactly the pane's. The launch is read only for a screen already in the measured shape above
    the frame (framed_shape), so no other framed screen gains a launch read; every property of the framed reading is
    kept as it was."""
    if (type(screen) is not FramedScreen or screen.box != '' or screen.working is not False or screen.unknown
            or screen.interruption is not None or screen.starting or screen.fresh is not None or screen.queued):
        return None
    facts = tuple(getattr(pane, name, None) for name in ('id', 'pid', 'width', 'height', 'dead', 'in_mode'))
    pane_id, pane_pid, width, height, dead, in_mode = facts
    if (pane_id is None or pane_pid is None or dead is not False or in_mode is not False
            or (width, height) != PLAIN_REST_GEOMETRY or screen.frame_width != width):
        return None
    if len(screen.text.removesuffix('\n').split('\n')) != PLAIN_REST_GEOMETRY[1] or not framed_shape(screen.text):
        return None
    try:
        launch = read_launch()
    except (OSError, ValueError):
        return None
    key = launch_key(launch)
    if key is None or key[3] != PLAIN_REST_VERSION or key[:2] != (pane_id, pane_pid):
        return None
    return FramedRestCapture(**vars(screen), version=key[3], launch_key=key)


@dataclass(frozen=True)
class BackgroundCapture(FramedScreen):
    """A measured 0.180.0 rest as the Door captured it: a matched frame of the pane's own width, exactly a measured
    geometry and form, from a live pane whose launch is exactly 0.180.0 on that pane and process. At 80 by 50 it is
    the counted form alone; at the crew's sizes every form, the rests included. Only here does a count read as not
    working (the version-free parse leaves it unknown), and only here does a crew-size rest read at all."""

    version: str = ''
    launch_key: tuple = ()


def background_capture(screen, pane, read_launch, fresh_pane=None):
    """The Door's capture of a measured 0.180.0 rest as a BackgroundCapture with working False, or None.

    Only a matched FramedScreen (empty box, nothing unknown, interrupted, starting, fresh or queued), from a live pane
    with every fact present, of exactly a measured geometry with the frame at the pane's width:
    - at 80 by 50, the counted form alone, which the parse left unknown (background_180_form), as measured there;
    - at the crew's 318 by 71 and 319 by 77, every measured form (crew_180_form): the counted one, which the parse left
      unknown, and the initial and ended rests, which it read not working. A rest there rests only through this
      binding, since no width witness of its own exists at those sizes.
    The launch is read only after all of that, so no other screen gains a launch read; it must be exactly 0.180.0 on
    that same pane and process. At a crew size the pane is then read once more, afresh (fresh_pane, the Door's
    _fresh_pane): it must still be that live pane and process, not in a mode, of exactly the captured size, and the
    launch must still be the same. A frame captured across a resize, or with no such fresh evidence (absent, failed,
    stale or mismatched), is no crew background. Every other reading is kept as it was."""
    if (type(screen) is not FramedScreen or screen.box != '' or screen.unknown
            or screen.interruption is not None or screen.starting or screen.fresh is not None or screen.queued):
        return None
    facts = tuple(getattr(pane, name, None) for name in ('id', 'pid', 'width', 'height', 'dead', 'in_mode'))
    pane_id, pane_pid, width, height, dead, in_mode = facts
    if (pane_id is None or pane_pid is None or dead is not False or in_mode is not False
            or (width, height) not in BACKGROUND_180_GEOMETRIES or screen.frame_width != width):
        return None
    lines = [row.rstrip(' ') for row in screen.text.removesuffix('\n').split('\n')]
    if (width, height) == BACKGROUND_180_GEOMETRY:
        if screen.working is not None or background_180_form(lines)[0] != 'counted':
            return None
    else:
        form = crew_180_form(lines, width, height)[0]
        # As measured: the parse leaves the count unknown and reads both rests not working; any other pairing holds.
        if form is None or screen.working is not (None if form == 'counted' else False):
            return None
    try:
        launch = read_launch()
    except (OSError, ValueError):
        return None
    key = launch_key(launch)
    if key is None or key[3] != BACKGROUND_180_VERSION or key[:2] != (pane_id, pane_pid):
        return None
    if (width, height) != BACKGROUND_180_GEOMETRY and not _crew_pane_unchanged(facts, key, fresh_pane, read_launch):
        return None
    return BackgroundCapture(**{**vars(screen), 'working': False}, version=key[3], launch_key=key)


def _crew_pane_unchanged(facts, key, fresh_pane, read_launch) -> bool:
    """After a crew-size form and its launch matched: the pane read afresh is still the captured live pane and process,
    not in a mode, of exactly the captured size, and the launch is still the same. Absent, failed, stale or mismatched
    evidence is False; the fresh read is never retried."""
    if fresh_pane is None:
        return False
    try:
        after = fresh_pane()  # optional evidence: an unreadable launch or pane is no witness, never an error here
    except (OSError, ValueError):
        return False
    if after is None:
        return False
    now = tuple(getattr(after, name, None) for name in ('id', 'pid', 'width', 'height', 'dead', 'in_mode'))
    if now != facts or now[4] is not False or now[5] is not False:
        return False
    try:
        return launch_key(read_launch()) == key
    except (OSError, ValueError):
        return False


# 0.180.0's resting composer, measured once on the subscription as structure only, in the release rehearsal's live
# geometry: an 80-column pane with 50 rows, the program framed at the pane's width. Counting from zero, rows 37 to 41
# and 43 are blank, identical 80-cell rules stand on rows 44 and 46 around the placeholder on row 45. Below the frame
# stand three two-space indented rows: the composer's status on row 47 (77 cells), its one wrapped continuation on
# row 48 and a last row of 79 cells on row 49. Row 42 is the background row, in one of three measured forms.
BACKGROUND_180_VERSION = '0.180.0'
BACKGROUND_180_GEOMETRY = (80, 50)  # the Door's pane width and height, both as measured
BACKGROUND_180_ROW = 42
BACKGROUND_180_COUNTS = {  # the whole count row, as 0.177.1 draws it, measured for two and then one live terminal
    1: '  1 background terminal running · /ps to view · /stop to close',
    2: '  2 background terminals running · /ps to view · /stop to close',
}
INITIAL_180_CELLS = 19  # before the first input: an indented row of 19 cells that names no terminal
STATUS_180_CELLS = 77
LAST_180_CELLS = 79
# Row 48 is the status text's wrapped tail, so its length moves with what the status shows (11 cells before the first
# turn, 34 and 35 after one, as measured). It is read by its place and class: two spaces, then 1 to 78 cells.
CONTINUATION_180_CONTENT = (1, 78)
# The same composer at the crew's own pane sizes, measured once each on the subscription as structure only, at the
# fresh rest, with two and then one live exec session, and after both ended, in a launch of exactly that size. Read
# relative to the composer: the placeholder stands four rows above the last; full-width rules directly above and below
# it; the background row three rows above it, as at 80 by 50 (the 19-cell fresh row, the whole count rows, blank once
# ended) with blanks at -8 to -4 and -2; one unwrapped status at +2 (86 cells fresh, 108 and 109 after the turn, so its
# length is read by class and bound, never fixed); and the last row at +3, of the pane's width less one.
CREW_180_GEOMETRIES = frozenset({(318, 71), (319, 77)})
BACKGROUND_180_GEOMETRIES = frozenset({BACKGROUND_180_GEOMETRY, *CREW_180_GEOMETRIES})
CREW_180_PROMPT_FROM_END = 4  # the placeholder's row is the height less four
CREW_180_EFFORT = 'high'  # the crew's declared effort, the one measured; any other effort, or any tier word, holds
# Widths the crew reading does not take as established, beyond types._cells's own guards (control and format
# characters, nonzero combining classes): every mark (Mn, Mc, Me, so variation selectors and the enclosing keycap
# too), the emoji skin-tone modifiers, regional indicators (their pairs draw as one flag) and the combining Hangul
# vowel and final jamo (U+1160-U+11FF, U+D7B0-U+D7FF). Ordinary established text, single wide characters included,
# keeps its cells.
CREW_180_UNCERTAIN = ((0x1F3FB, 0x1F3FF), (0x1F1E6, 0x1F1FF), (0x1160, 0x11FF), (0xD7B0, 0xD7FF))


def _crew_cells(text: str) -> int | None:
    """types._cells, but None wherever any character's width is uncertain in a sequence (CREW_180_UNCERTAIN, or any
    mark): such a row is unknown in the crew reading, never a width."""
    import unicodedata
    from .types import _cells
    for char in text:
        point = ord(char)
        if unicodedata.category(char).startswith('M') or any(low <= point <= high for low, high in CREW_180_UNCERTAIN):
            return None
    return _cells(text)


# The crew's plain 0.180.0 composer. These are separate observations from the ruled background
# forms. A clock in history identifies the finished layout, never completion or the terminal state.
# rust-v0.180.0, tui/src/chatwidget.rs:497 and chatwidget/status_surfaces.rs:843-855,955-957.
# The directory and thread label vary. Require the same three fields on the one padded row.
PLAIN_180_STATUS = re.compile(r'  GPT-6\.3 Astra high · [~/]\S+ · \S.*')
PLAIN_180_RIGHT = re.compile(r'⚠ 1 warning · [a-z][0-9] [a-z]{2} [a-z]{4}')
PLAIN_180_CLOCK = re.compile(r'▸ Worked for [0-9]+m [0-5]?[0-9]s • (?:[1-9]|1[0-2]):[0-5][0-9] [AP]M')


def _crew_box(rows, raw):
    """First row, raw box and allowed offsets of activity. Count back from the final LF for
    an inline message. Keep every editor row, padding and visual breaks for EditorBox.matches."""
    from .codex import PLACEHOLDER
    end = len(rows) - CREW_180_PROMPT_FROM_END
    if rows[end] == '› ' + PLACEHOLDER:
        return end, '', (-4,)
    if re.fullmatch(r'› \[Pasted Content [1-9][0-9]* chars\]', rows[end]):
        return end, raw[end][2:], (-3, -4)
    if rows[end]:
        return None
    start = end - 1
    while start >= 3 and raw[start].startswith('  '):
        start -= 1
    if start < 3 or not re.fullmatch(r'› qd > \S.*', rows[start]):
        return None
    return start, '\n'.join(row[2:] for row in raw[start:end]), (-3,)


# The editor's cursor row after an inline message whose last line fills the plain box, measured at 318 by 71 on
# 30 Dec 2026: that line is the prefix and exactly the box's 315 columns (317 cells) with one cell of padding, and the
# row under it is the whole width in spaces, the cursor's own row, which the message does not contain. The first
# draft showed the same form at both crew sizes on 31 Dec 2026 (318 by 71 and 319 by 77, the box's 315 and 316
# columns), so first_composer passes its pane's width; the later plain reading stays at 318 alone.
CREW_180_WIDTH = 318  # the full line is the two-cell prefix and the box's columns, WIDTH less three: 317 cells here


def _crew_final_edge(raw, start, box, width=CREW_180_WIDTH):
    """BOX without the cursor row that follows a full final line, in exactly the measured form; BOX unchanged in every
    other case. The full line must be the prefix and the box's columns (WIDTH less three) with exactly one padding
    space; the row after it, the box's last, must be exactly WIDTH spaces. WIDTH is one of the measured crew widths:
    318 for the later plain reading, the pane's for the first draft; each caller has fixed its geometry. Nothing is
    trimmed or compared loosely: a shorter or longer line, other padding, or another blank row keeps the box as it is,
    so the comparison decides as before."""
    lines = box.split('\n')
    last = start + len(lines) - 1
    if len(lines) < 2 or last >= len(raw) or raw[last] != ' ' * width:
        return box
    full = raw[last - 1]
    if (_crew_cells(full) != width or not full.endswith(' ') or full.endswith('  ')
            or _crew_cells(full[:-1]) != width - 1):
        return box
    return '\n'.join(lines[:-1])


def _crew_activity(rows, start, offsets, *, empty, words=None, live_rows=None):
    """A single live heading in place, or no activity. An inline terminal note belongs only
    to a live heading, never to the resting composer. A count elsewhere remains ambiguous.
    WORDS, where given, is the one range of rows read for a count or terminal word: the framed
    census gives its last completion clock through its upper rule. LIVE_ROWS, where given, is the
    one range read for a live sign (an interrupt marker or an elapsed time): the framed census
    gives its last completion clock down, since a running turn's heading stands only there.
    None reads every row, as every other caller does. Every other check reads every row."""
    from .codex import (ACTIVITY_ELAPSED, COMPOSER_RULE, COUNT_FRAGMENT, LIVE_ROW, NOTE_TAIL,
                        QUEUE_HINT, UNFRAMED_FOOTER, _COMPOSER_STATUS, _live_row)
    from .queue_witness import CODEX_ITEM, CODEX_PREVIEW
    active = False
    end = len(rows) - CREW_180_PROMPT_FROM_END
    for at, row in enumerate(rows):
        if start <= at <= end:
            continue  # these are the editor rows, compared as a whole by the door
        if (COMPOSER_RULE.fullmatch(row.strip()) or any(header in row for header in CODEX_PREVIEW)
                or row.lstrip().startswith(CODEX_ITEM) or (at != end + 2 and _COMPOSER_STATUS.match(row))
                or (at != end + 3 and (QUEUE_HINT.strip() in row or UNFRAMED_FOOTER.strip() in row))):
            return None
        if 'esc to interrupt' in row or ACTIVITY_ELAPSED.search(row):
            if live_rows is not None and at not in live_rows:
                continue  # a finished turn's row, above the framed census's last clock: history, not a live sign
            if active or at - start not in offsets or not _live_row(row):
                return None
            live = LIVE_ROW.fullmatch(row)
            note = live['note']
            if TERMINAL_WORD.search(row[:live.start('note')]):
                return None
            if note and ((not empty and at != start - 3) or note not in (
                    ' · 1 background terminal running' + NOTE_TAIL,
                    ' · 2 background terminals running' + NOTE_TAIL)):
                return None
            if at == start - 4 and observed_class(rows[at + 1]) != 'indented-2':
                return None
            active = True
        elif (words is None or at in words) and (COUNT_FRAGMENT.search(row) or TERMINAL_WORD.search(row)):
            return None
    return active


CREW_180_CHECKS = ('size', 'status-row', 'right-field', 'placeholder', 'widths', 'activity', 'clock', 'gap')


def _crew_rest_gap(rows, raw, start, box):
    """Read history relative to the editor. A paste moves its first row up by the number
    of extra editor rows. The clock identifies the layout, never the record completion."""
    return _crew_rest_steps(rows, raw, start, box) is None


def _crew_rest_steps(rows, raw, start, box):
    """_crew_rest_gap's own decision, step by step: None where it holds, else the measured condition that failed,
    'clock' (no measured clock where one must stand), 'gap' (a row that must be blank, or a row of the wrong class or
    place) or 'widths' (a painted width that is not the pane's)."""
    if not box and not any(rows[59:65]):
        return None if any(PLAIN_180_CLOCK.fullmatch(row) for row in rows[:59]) else 'clock'
    # A nearby reply still needs its full structure after a paste, even at a fold.
    if box and (start < 7 or not PLAIN_180_CLOCK.fullmatch(rows[start - 7])):
        if not rows[start - 3]:
            return None
        if start != 67:
            return 'gap'
        if _crew_cells(raw[64]) != 318:
            return 'widths'
        if PLAIN_180_CLOCK.fullmatch(rows[62]):  # a fold after a single bullet
            return None if not rows[63] and observed_class(rows[64]) == 'bullet' else 'gap'
        return None if observed_class(rows[64]) == 'indented-2' else 'gap'  # only the transcript tail was visible

    # The measured reply occupies seven rows including both blanks above the editor.
    # Check the painted width of the entire row, including padding. Reply length varies.
    if start < 7:
        return 'gap'
    if any(_crew_cells(line) != 318 for line in raw[start - 7:start]):
        return 'widths'
    if not box and rows[start - 8]:
        return 'gap'
    if not box and _crew_cells(raw[start - 8]) != 318:
        return 'widths'
    clock, gap, bullet, space, detail = rows[start - 7:start - 2]
    if not PLAIN_180_CLOCK.fullmatch(clock):
        return 'clock'
    return (None if not gap and not space and observed_class(bullet) == 'bullet'
            and observed_class(detail) == 'indented-2' else 'gap')


def _crew_plain_rows(raw):
    """The empty box has shortcuts, a draft at rest only the right field, and a live draft
    the queue hint instead. Only the blank immediately above the editor is always full width."""
    return _crew_plain_steps(raw)[0]


def _crew_plain_steps(raw):
    """_crew_plain_rows's own decision, step by step, in its own order and with its own short circuits: ((box, active),
    None) where it reads, or (None, the measured condition that failed, one of CREW_180_CHECKS)."""
    from .codex import PLACEHOLDER, QUEUE_HINT, UNFRAMED_FOOTER
    rows = [line.rstrip(' ') for line in raw]
    if len(rows) != 71:
        return None, 'size'
    if rows[68] or not PLAIN_180_STATUS.fullmatch(rows[69]):
        return None, 'status-row'
    if _crew_cells(raw[70]) != 317:
        return None, 'widths'
    found = _crew_box(rows, raw)
    if found is None:
        return None, 'placeholder'
    start, box, offsets = found
    box = _crew_final_edge(raw, start, box) if box and not box.startswith('[Pasted') else box
    if any(_crew_cells(line) != 318 for line in raw[start - 1:70]):
        return None, 'widths'
    if any(rows[start - 2:start]):
        return None, 'gap'
    if rows.count('› ' + PLACEHOLDER) != int(not box):
        return None, 'placeholder'
    active = _crew_activity(rows, start, offsets, empty=not box)
    if active is None:
        return None, 'activity'
    if not active and (failed := _crew_rest_steps(rows, raw, start, box)) is not None:
        return None, failed
    if box and active:
        if rows[70] != QUEUE_HINT:
            return None, 'right-field'
    else:
        left = '' if box else UNFRAMED_FOOTER
        if not rows[70].startswith(left.ljust(293)) or not PLAIN_180_RIGHT.fullmatch(rows[70][293:]):
            return None, 'right-field'
    return (box, active), None


def crew_composer(screen, pane, key, fresh_pane, read_launch, *, steps=False):
    """A plain box and positive activity flag on this exact crew launch. The Door proves closure
    separately for a non-active reading. Neither reading supplies background evidence or controls.
    STEPS returns the same one decision with its failed condition (crew_composer_steps)."""
    found = crew_composer_steps(screen, pane, key, fresh_pane, read_launch)
    return found if steps else found[0]


def crew_composer_steps(screen, pane, key, fresh_pane, read_launch):
    """crew_composer's own decision, made once: (result, None) where it reads; (None, the measured condition of the
    form that failed, one of CREW_180_CHECKS); or (None, None) where what declined it is no measured condition of the
    form (another reading of the screen, another launch or pane, or the pane changed across the capture)."""
    if (type(screen) is not Screen or screen.box is not None or screen.unknown or screen.interruption is not None
            or screen.starting or screen.fresh is not None or screen.queued or screen.shows):
        return None, None
    facts = tuple(getattr(pane, name, None) for name in ('id', 'pid', 'width', 'height', 'dead', 'in_mode'))
    if (key[3] != BACKGROUND_180_VERSION or facts[:2] != key[:2]
            or facts[4] is not False or facts[5] is not False):
        return None, None
    if facts[2:4] != (318, 71):
        return None, 'size'
    result, failed = _crew_plain_steps(screen.text.removesuffix('\n').split('\n'))
    if not result:
        return None, failed
    if screen.working and not result[1]:
        return None, 'activity'
    return (result, None) if _crew_pane_unchanged(facts, key, fresh_pane, read_launch) else (None, None)


def _empty_sessions(home):
    """Prove absence independently of glob and timestamp filtering. Accept at most one
    empty date path. No history walk, links, partial rollouts or metadata-only records."""
    from ..seat_files import DIRECTORY

    def empty(parent, name, widths):
        try:
            folder = os.open(name, DIRECTORY, dir_fd=parent)
        except FileNotFoundError:
            if name == 'sessions':
                return ()
            raise
        try:
            before = os.fstat(folder)
            with os.scandir(folder) as entries:
                child = next(entries, None)
                if child and (not widths or not re.fullmatch(r'[0-9]{%d}' % widths[0], child.name)
                              or next(entries, None) is not None):
                    return None
            tail = empty(folder, child.name, widths[1:]) if child else ()
            after = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if tail is None or not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
                return None
            return ((before.st_dev, before.st_ino, before.st_ctime_ns), *tail)
        finally:
            os.close(folder)

    root = os.open(home, DIRECTORY)
    try:
        result = empty(root, 'sessions', (4, 2, 2))
        return result if os.path.samestat(os.fstat(root), home.lstat()) else None
    finally:
        os.close(root)


def first_launch(launch, argv, home, pane):
    """Only the managed launch without a resume, opening prompt or earlier conversation."""
    if (launch.version != BACKGROUND_180_VERSION or launch.harness != 'codex' or launch.resume is not None
            or launch.records_before != [] or not argv or os.path.basename(argv[0]) != 'codex'
            or pane is None or (pane.id, pane.pid) != (launch.pane, launch.pid)
            or (pane.width, pane.height) not in CREW_180_GEOMETRIES
            or pane.dead is not False or pane.in_mode is not False):
        return None
    at = 1
    if argv[1:2] == ('--no-daemon',):
        at += 1
    while at < len(argv):
        if argv[at] not in ('-c', '-m') or at + 1 == len(argv):
            return None
        at += 2
    return _empty_sessions(home)


def first_composer(screen, pane, payload):
    """The plain initial rest and, only during its own delivery, the draft replacing it.
    The initial captures establish the shortcut and total width. The first drafts measured at
    both crew sizes (31 Dec 2026) establish the draft: the 19-cell row and its gaps move up
    with the prompt while the display above stays, the right field stays without shortcuts,
    a wrapped body shows its rows, and a body that fills the box shows that row with one cell
    of padding and then the cursor's own row of spaces, which the box leaves out
    (_crew_final_edge) before the ordinary comparison."""
    from .codex import PLACEHOLDER, UNFRAMED_FOOTER
    if (type(screen) is not Screen or screen.box is not None or screen.working is not None
            or screen.unknown is not None or screen.interruption is not None or screen.starting
            or screen.fresh is not None or screen.queued or screen.shows or screen.echoes or screen.quota):
        return None
    width, height = pane.width, pane.height
    raw = screen.text.removesuffix('\n').split('\n')
    rows = [line.rstrip(' ') for line in raw]
    end = height - CREW_180_PROMPT_FROM_END
    if ((width, height) not in CREW_180_GEOMETRIES or len(rows) != height
            or raw[-3] != ' ' * width or not re.fullmatch(r'  GPT-6\.3 Astra high · ~?/\S+', rows[-2])
            or _crew_cells(rows[-2]) != 86 or raw[-2] != rows[-2] + ' ' * (width - 86)):
        return None
    found = _crew_box(rows, raw)
    if not found:
        return None
    start, box, offsets = found
    if (start < 12 or raw[start - 12:start - 3] != [' '] * 9 or raw[start - 2] != ' '
            or raw[start - 1] != ' ' * width or observed_class(rows[start - 3]) != 'indented-2'
            or _crew_cells(rows[start - 3]) != INITIAL_180_CELLS or raw[start - 3] != rows[start - 3]
            or any(_crew_cells(line) != width for line in raw[start:end + 1])
            or any(row.startswith('›') or PLAIN_180_CLOCK.fullmatch(row) for row in rows[:start])
            or _crew_activity(rows, start, offsets, empty=not box) is not False):
        return None
    left = '' if box else UNFRAMED_FOOTER
    right = raw[-1][-24:]
    if (raw[-1][:-24] != left.ljust(width - 25) or not PLAIN_180_RIGHT.fullmatch(right)
            or _crew_cells(raw[-1]) != width - 1):
        return None
    if not box:
        if raw[end] != '› ' + PLACEHOLDER + ' ' * (width - 26):
            return None
    elif not payload:
        return None
    elif len(payload) > 1000:
        # The chip proves the count alone. Only a subsequent record can confirm hidden text.
        if start != end or rows[end] != f'› [Pasted Content {len(payload)} chars]':
            return None
    elif start == end:
        return None
    elif end - 2 > start and raw[end - 2].startswith('  '):
        # The measured form only: the cursor row after a full final body row, indented two, below the prompt. A full
        # prompt row alone above a blank is unmeasured here and keeps its box.
        box = _crew_final_edge(raw, start, box, width)
    return box, (rows[start - 3], rows[-2], right)


def observed_class(line: str) -> str:
    """A row's class as the 0.180.0 observation classed it, in its order: the status forms (STATUS_LINE and the fast
    tier), the footer, activity and a terminal count each have a class of their own, so an indented row is one that is
    none of them."""
    from .codex import (ACTIVITY_ELAPSED, BOX_START, COMPOSER_RULE, COUNT_FRAGMENT, FAST_STATUS_LINE, PLACEHOLDER,
                        STATUS_LINE, UNFRAMED_FOOTER)
    if not line:
        return 'blank'
    if COMPOSER_RULE.fullmatch(line.strip()):
        return 'rule'
    if line == '› ' + PLACEHOLDER:
        return 'placeholder'
    if BOX_START.match(line):
        return 'box'
    if STATUS_LINE.match(line) or FAST_STATUS_LINE.match(line):
        return 'status'
    if line == UNFRAMED_FOOTER:
        return 'footer'
    if 'esc to interrupt' in line or ACTIVITY_ELAPSED.search(line):
        return 'activity'
    if COUNT_FRAGMENT.search(line) or 'background terminal' in line:
        return 'terminal'
    if line.startswith('• '):
        return 'bullet'
    if re.fullmatch(r'  \S.*', line):
        return 'indented-2'
    return 'other-indent' if line.startswith(' ') else 'unindented'


def background_180_form(lines: list[str]) -> tuple[str | None, str]:
    """The measured 0.180.0 form of a 50-row capture's text ('initial', 'counted' or 'ended'), or None with the first
    check that failed. Text only: the screen's type, the pane and the launch are judged by the caller.

    Measured with no terminal before the first input, with two and then one live exec session after the turn ended,
    and after both had ended. Row 42 held an indented row of 19 cells that names no terminal ('initial'), the whole
    count row for two, then one ('counted'), and blank once both had ended ('ended'), a form of its own. Row 47 was 77
    cells and row 49 79 in all four. Row 48, the status's wrapped tail, is read by place and class alone, never as
    evidence of rest: that comes from the absence of activity and of any other terminal row. Any other row, width,
    count, class or geometry is no measured form.
    """
    from .codex import _COMPOSER_STATUS, ACTIVITY_ELAPSED, COMPOSER_RULE, COUNT_FRAGMENT, PLACEHOLDER, QUEUE_HINT
    from .queue_witness import CODEX_ITEM, CODEX_PREVIEW
    from .types import _cells
    if len(lines) != BACKGROUND_180_GEOMETRY[1]:
        return None, 'height'
    if lines[45] != '› ' + PLACEHOLDER:
        return None, 'placeholder'
    rules = [i for i, row in enumerate(lines) if COMPOSER_RULE.fullmatch(row.strip())]
    if rules != [44, 46] or not lines[44] == lines[46] == '─' * BACKGROUND_180_GEOMETRY[0]:
        return None, 'rules'
    if any(lines[37:42]) or lines[43]:
        return None, 'rest-gap'
    status, continuation, last = lines[47:50]
    found = _COMPOSER_STATUS.match(status)
    # The status as far as measured: the composer's own status row, no fast tier, classed indented and 77 cells.
    if not found or found.group(3) or observed_class(status) != 'indented-2' or _cells(status) != STATUS_180_CELLS:
        return None, 'status'
    least, most = CONTINUATION_180_CONTENT
    content = _cells(continuation[2:])  # None where a grapheme's width is not established: unknown, never a tail
    if (observed_class(continuation) != 'indented-2' or _COMPOSER_STATUS.match(continuation)
            or continuation[2:].startswith('•') or content is None or not least <= content <= most):
        return None, 'continuation'  # an activity row never stands in the status area, marked or not
    # The program's queue preview, its items and its queue hint are never read as the status's tail. No reading shows
    # one there; each is refused by name rather than passing as an ordinary indented row.
    if (any(header in continuation for header in CODEX_PREVIEW) or continuation[2:].lstrip().startswith(CODEX_ITEM)
            or QUEUE_HINT.strip() in continuation):
        return None, 'continuation'
    if (observed_class(last) != 'indented-2' or _COMPOSER_STATUS.match(last)
            or _cells(last) != LAST_180_CELLS):
        return None, 'last-row'
    # Every row, whatever class it would take first (a status, a box, a placeholder): no class masks the markers.
    if any('esc to interrupt' in row or ACTIVITY_ELAPSED.search(row) for row in lines):
        return None, 'activity'
    # Measured: no count fragment and no 'background terminal' anywhere else. The transcript's own words are free
    # text, the typed order's among them, so nothing more is asked of it.
    if any(COUNT_FRAGMENT.search(row) or 'background terminal' in row
           for at, row in enumerate(lines) if at != BACKGROUND_180_ROW):
        return None, 'count-location'
    row = lines[BACKGROUND_180_ROW]
    if row == '':
        form = 'ended'
    elif row in BACKGROUND_180_COUNTS.values():
        form = 'counted'
    elif observed_class(row) == 'terminal':
        return None, 'count-form'  # never guessed: only the two measured counts are read
    elif observed_class(row) == 'indented-2' and _cells(row) == INITIAL_180_CELLS:
        form = 'initial'
    else:
        return None, 'rest-row'
    return form, 'passed'


def crew_180_form(lines: list[str], width: int, height: int) -> tuple[str | None, str]:
    """The measured 0.180.0 form ('initial', 'counted' or 'ended') of a capture at one of the crew's pane sizes, or None
    with the first check that failed. Text only, read relative to the composer; the screen's type, the pane and the
    launch are judged by the caller.

    The placeholder is the only one, on the height less four; the rules stand directly above and below it, each the
    pane's full width, and nowhere else. Rows -8 to -4 and -2 are blank. The status is the composer's own, exactly
    one and unwrapped, at +2: the crew's high effort, no tier word, classed indented, every grapheme's width
    established and its content within the pane less its indent. The last row, +3, is indented, the pane's width less
    one, and no status. Nothing below the prompt is a second status, a queue preview, item or hint; no row anywhere
    carries an activity marker or an elapsed time; no count or 'background terminal' stands anywhere but at -3, where
    the row is blank ('ended'), a whole measured count ('counted') or the 19-cell fresh row ('initial'). Any other
    size, a wrapped status, another effort or tier, or any other row is no measured form.
    """
    from .codex import _COMPOSER_STATUS, ACTIVITY_ELAPSED, COMPOSER_RULE, COUNT_FRAGMENT, PLACEHOLDER, QUEUE_HINT
    from .queue_witness import CODEX_ITEM, CODEX_PREVIEW
    if (width, height) not in CREW_180_GEOMETRIES or len(lines) != height:
        return None, 'height'
    prompt = height - CREW_180_PROMPT_FROM_END
    if [at for at, row in enumerate(lines) if row == '› ' + PLACEHOLDER] != [prompt]:
        return None, 'placeholder'
    rules = [at for at, row in enumerate(lines) if COMPOSER_RULE.fullmatch(row.strip())]
    if rules != [prompt - 1, prompt + 1] or not lines[prompt - 1] == lines[prompt + 1] == '─' * width:
        return None, 'rules'
    if any(lines[prompt - 8:prompt - 3]) or lines[prompt - 2]:
        return None, 'rest-gap'
    status, last = lines[prompt + 2], lines[prompt + 3]
    found = _COMPOSER_STATUS.match(status)
    content = _crew_cells(status[2:])  # None where any width is uncertain: unknown, never a status
    if (not found or found.group(2) != CREW_180_EFFORT or found.group(3) or observed_class(status) != 'indented-2'
            or content is None or not 1 <= content <= width - 2):
        return None, 'status'
    if (observed_class(last) != 'indented-2' or _COMPOSER_STATUS.match(last) or _crew_cells(last) != width - 1):
        return None, 'last-row'
    below = lines[prompt + 1:]
    if any(any(header in row for header in CODEX_PREVIEW) or row[2:].lstrip().startswith(CODEX_ITEM)
           or QUEUE_HINT.strip() in row for row in below):
        return None, 'queue'
    if any('esc to interrupt' in row or ACTIVITY_ELAPSED.search(row) for row in lines):
        return None, 'activity'
    if any(COUNT_FRAGMENT.search(row) or 'background terminal' in row
           for at, row in enumerate(lines) if at != prompt - 3):
        return None, 'count-location'
    row = lines[prompt - 3]
    if row == '':
        return 'ended', 'passed'
    if row in BACKGROUND_180_COUNTS.values():
        return 'counted', 'passed'
    if observed_class(row) == 'terminal':
        return None, 'count-form'  # never guessed: only the two measured counts are read
    if observed_class(row) == 'indented-2' and _crew_cells(row) == INITIAL_180_CELLS:
        return 'initial', 'passed'
    return None, 'rest-row'


def _crew_180_steps(screen, lines):
    """background_180_steps at a crew size: the measured form, and every form, counted or at rest, only through the
    door's launch-bound capture of exactly 0.180.0 at exactly that size (background_capture)."""
    form, label = crew_180_form(lines, screen.frame_width, len(lines))
    if form is None:
        return None, label, None
    if not (type(screen) is BackgroundCapture and screen.version == BACKGROUND_180_VERSION):
        return None, 'launch', None
    if screen.queued or screen.unknown or screen.interruption or screen.starting or screen.fresh:
        return None, 'obstruction', None
    if form == 'counted':
        row = lines[len(lines) - CREW_180_PROMPT_FROM_END - 3]  # the background row, as crew_180_form places it
        count = next(n for n, text in BACKGROUND_180_COUNTS.items() if text == row)
        return (('terminal', count),), 'passed', form
    return (), 'passed', form


def background_180_steps(screen):
    """The 0.180.0 rest reading, the first of its checks that failed as a fixed label ('passed' when none did), and
    the measured form it read (None when none).

    At 80 by 50 both rest forms ('initial', 'ended') parse at rest without any launch and need only the door's own
    width witness (_FramedCapture). A count rests only through the door's launch-bound capture of this exact version,
    pane and form (background_capture): the version-free parse leaves it unknown. At the crew's 318 by 71 and 319 by
    77 every form rests only through that capture (crew_180_form). Any other size holds. The adapter reaches it
    through capabilities.background_reader, so no screen module joins the record reader's own set.
    """
    from .codex import _FramedCapture
    lines = [row.rstrip(' ') for row in screen.text.removesuffix('\n').split('\n')]
    if isinstance(screen, FramedScreen) and (screen.frame_width, len(lines)) in CREW_180_GEOMETRIES:
        return _crew_180_steps(screen, lines)  # the crew's sizes; 80 by 50 below is unchanged, any other size holds
    if len(lines) != BACKGROUND_180_GEOMETRY[1]:
        return None, 'height', None
    if not isinstance(screen, FramedScreen) or screen.frame_width != BACKGROUND_180_GEOMETRY[0]:
        return None, 'width', None
    form, label = background_180_form(lines)
    if form is None:
        return None, label, None
    if form == 'counted':
        if not (type(screen) is BackgroundCapture and screen.version == BACKGROUND_180_VERSION):
            return None, 'launch', None
    elif type(screen) is not _FramedCapture:
        return None, 'width', None
    if screen.queued or screen.unknown or screen.interruption or screen.starting or screen.fresh:
        return None, 'obstruction', None
    if form == 'counted':
        count = next(n for n, text in BACKGROUND_180_COUNTS.items() if text == lines[BACKGROUND_180_ROW])
        return (('terminal', count),), 'passed', form
    return (), 'passed', form


def framed_shape(text) -> bool:
    """The rows above the frame in the measured framed answer rest, without the record: blank, the completed-work
    header, blank, one '• ' row, blank, as the last ten rows' first five. A cheap pre-check before any launch read;
    framed_reply_rest proves the whole form."""
    rows = [row.rstrip(' ') for row in text.removesuffix('\n').split('\n')]
    if len(rows) < 10:
        return False
    gap, header, gap2, answer, gap3 = rows[-10:-5]
    return not gap and not gap2 and not gap3 and bool(FRAMED_HEADER.fullmatch(header)) and answer.startswith('• ')


def launch_key(launch):
    """A launch as (pane, pid, start, version), or None where any of them is absent."""
    key = tuple(getattr(launch, name, None) for name in ('pane', 'pid', 'at', 'version'))
    return None if launch is None or any(part is None for part in key) else key


TERMINAL_WORD = re.compile(r'\bterminals?\b', re.IGNORECASE)


def plain_rest(screen, state, version, launched):
    """() where the launch, the record and the Door's capture show exactly 0.177.1's measured plain empty rest;
    None otherwise.

    The launch: the capture's own launch key must be exactly the current launch's (pane, pid, start, version), so a
    capture of an earlier launch, or of another process on the same pane, never counts. The record: the turn
    closed, its tool evidence unknown alone (pending None), no active or open tool, nothing queued, no queue error.
    The caller (idle.second) has already required everything else of it at rest, the last input's completion
    included. The capture: a PlainRestCapture of the measured version and geometry. Each row's right padding is
    ASCII spaces only; after it the last six rows are exactly blank, blank, the placeholder, blank, one standard
    status row indented two (STATUS_LINE, never the fast tier, the status line's own form by _status_wrapped) and the
    32-cell agents footer. No rule, count, terminal word, activity or activity time, working sign, interrupt marker,
    queue preview or item on any row, the status row included. Anything else is None: the record's unknown stands."""
    if (state is None or state.turn_open is not False or state.pending_tools is not None or state.active_tools
            or state.open_tool is not None or state.queued != () or state.queue_error):
        return None
    if type(screen) is FramedRestCapture:
        return () if framed_reply_rest(screen, state, version, launched) else None
    if plain_rest_capture(screen, version, launched):
        return ()
    # The one other measured plain form: an earlier incoming list item at the top, whose platform name holds the
    # terminal word. Only the record proves it (history_item), and only that one match is passed over.
    return () if history_item(screen, state) and _plain_rest_rows(screen, version, launched, history=True) else None


def plain_rest_capture(screen, version, launched) -> bool:
    """Whether the Door's capture of the current launch is exactly 0.177.1's measured plain empty rest, as plain_rest
    reads it, without the record: the launch, the capture's type, version and geometry, and every row (above). Strict:
    no terminal word is passed over anywhere."""
    return _plain_rest_rows(screen, version, launched, history=False)


def _plain_rest_rows(screen, version, launched, *, history) -> bool:
    """plain_rest_capture's checks, shared. HISTORY True, which only plain_rest passes and only after history_item has
    proved the top rows from the record, passes over the one terminal word at the end of row 1; every other check, on
    every row, row 1 included, is the same."""
    from .codex import (ACTIVITY, ACTIVITY_ELAPSED, COMPOSER_RULE, COUNT_FRAGMENT, FAST_STATUS_LINE, PLACEHOLDER,
                        STATUS_LINE, UNFRAMED_FOOTER, WORKING, _status_wrapped)
    from .queue_witness import CODEX_ITEM, CODEX_PREVIEW
    from .types import _cells

    width, height = PLAIN_REST_GEOMETRY
    if (version != PLAIN_REST_VERSION or type(screen) is not PlainRestCapture or screen.version != version
            or screen.frame_width != width or screen.box != '' or screen.working is not False or screen.unknown
            or screen.interruption is not None or screen.starting or screen.fresh is not None or screen.queued):
        return False
    current = launch_key(launched)
    if current is None or screen.launch_key != current or current[3] != version:
        return False
    raw = screen.text.removesuffix('\n').split('\n')
    if len(raw) != height or any(row.rstrip(' ') != row.rstrip() for row in raw):
        return False  # right padding other than ASCII spaces: not the measured form
    if any(_cells(row) is None or _cells(row) > width for row in raw):
        return False
    rows = [row.rstrip(' ') for row in raw]
    blank, blank2, composer, gap, status, footer = rows[-6:]
    if blank or blank2 or gap or composer != '› ' + PLACEHOLDER:
        return False
    if footer != UNFRAMED_FOOTER or _cells(footer) != 32:
        return False
    if (not STATUS_LINE.match(status) or FAST_STATUS_LINE.match(status) or not status.startswith('  ')
            or status.startswith('   ') or not _status_wrapped([status], width)):
        return False
    for at, row in enumerate(rows):
        terminal = row.removesuffix(HISTORY_PLATFORM) if history is True and at == 0 else row
        if (COMPOSER_RULE.fullmatch(row.strip(' ')) or COUNT_FRAGMENT.search(row) or TERMINAL_WORD.search(terminal)
                or ACTIVITY.match(row) or ACTIVITY_ELAPSED.search(row) or WORKING.search(row)
                or 'esc to interrupt' in row or any(header in row for header in CODEX_PREVIEW)
                or row.lstrip(' ').startswith(CODEX_ITEM)):
            return False
    return True


# The measured plain form with history at its top: an earlier incoming Markdown list item, drawn by 0.177.1's
# incoming-message cell ('› ' marker and a two-space prefix, so a list item reads '  • ' and its continuation four
# spaces; rust-v0.177.1 history_cell/messages.rs), wrapped once, its first row ending in this platform name.
HISTORY_BULLET, HISTORY_CONTINUATION = '  • ', '    '
HISTORY_PLATFORM = ' Windows Terminal'
HISTORY_CELL_MARGIN = 3  # the incoming cell wraps its body at the pane's width less its prefix and a right margin


def history_item(screen, state) -> bool:
    """Whether the capture's top two rows are one earlier incoming list item the record holds, wrapped once, the
    first ending in HISTORY_PLATFORM: the one plain form whose terminal word is no terminal. Exactly: row 1 the
    bullet row, row 2 its one continuation, row 3 blank, both rows' text ASCII; the one TERMINAL_WORD match of either
    row is row 1's, at its end, inside HISTORY_PLATFORM; the break is FirstFit's by the pinned line-break table (the
    continuation starts at a legal break and the first legal piece after it would not have fitted on row 1 at the
    cell's wrap width; a break the table cannot judge holds); and '- ' plus the two rows' text, joined by one space, is a whole line of the
    input of exactly one completed turn (Turn.input, the turn's first incoming message). A tool's output or
    compaction material holding the same line is never a witness. A match proves the record holds that input; it
    does not prove which historical event drew the rows, which is why only this one shape is read."""
    from .types import _cells
    if type(screen) is not PlainRestCapture or state is None:
        return False
    rows = [row.rstrip(' ') for row in screen.text.removesuffix('\n').split('\n')]
    if len(rows) < 3 or rows[2] != '':
        return False
    first, second = rows[0], rows[1]
    if (not first.startswith(HISTORY_BULLET) or not first.endswith(HISTORY_PLATFORM)
            or not second.startswith(HISTORY_CONTINUATION) or second[len(HISTORY_CONTINUATION):][:1] in ('', ' ')
            or first[len(HISTORY_BULLET):][:1] in ('', ' ')):
        return False
    if len(TERMINAL_WORD.findall(first)) != 1 or TERMINAL_WORD.search(second):
        return False
    head, tail = first[len(HISTORY_BULLET):], second[len(HISTORY_CONTINUATION):]
    if not (head.isascii() and tail.isascii()):
        return False  # only the measured ASCII item is read
    # The break must be FirstFit's on the item's own text, by 0.177.1's pinned line-break table: the continuation
    # starts at a legal break, and the first legal piece after it would not have fitted on row 1. Unknown breaks hold.
    from .codex_linebreak_0177 import word_starts
    text = head + ' ' + tail
    starts = word_starts(text)
    start = len(head) + 1
    if starts is None or start not in starts:
        return False
    piece = text[start:min(at for at in starts if at > start)].rstrip(' ')
    wrap = screen.frame_width - HISTORY_CELL_MARGIN
    body, rest = first[2:], second[2:]  # the cell's two-space prefix, then the rendered item with its marker
    widths = _cells(body), _cells(rest), _cells(piece)
    if None in widths or not piece or widths[0] > wrap or widths[1] > wrap or widths[0] + 1 + widths[2] <= wrap:
        return False
    item = '- ' + text
    holding = [turn for turn in state.completed_turns
               if isinstance(turn.input, str) and item in turn.input.split('\n')]
    return len(holding) == 1 and holding[0].input.split('\n').count(item) == 1


# 0.177.1's framed rest after a short answer, as measured at 319 by 77: the completed-work header, the answer's one row.
FRAMED_HEADER = re.compile(r'▸ Worked for [1-9][0-9]*s • (?:[1-9]|1[0-2]):[0-5][0-9] (?:AM|PM)')  # ASCII digits
INLINE_CODE = re.compile(r'[^`\n]*`[^`\n]+`[^`\n]*')


def framed_reply_rest(screen, state, version, launched) -> bool:
    """Whether the Door's framed capture of the current launch is exactly 0.177.1's measured framed rest after a
    short answer, the answer being the record's own: () for plain_rest, settling the record's unknown tool state.

    The capture: a FramedRestCapture of the measured version and geometry, its launch exactly the current one, ASCII
    right padding, no row wider than the pane. Its last ten rows, exactly: blank; the completed-work header
    (FRAMED_HEADER, its seconds form alone); blank; '• ' and the answer on one row; blank; the frame's full-width rule;
    the placeholder; the same rule; one standard status row indented two (never the fast tier, the status line's own
    form); the agents footer. No other rule, and no count, terminal word, activity or activity time, working sign,
    interrupt marker, queue preview or item on any row. The answer: the reply of the record's last turn, which is
    completed and successful, on one line, holding exactly one inline code span, whose two backticks the screen does
    not draw; nothing else of Markdown is removed. Anything else is False: the record's unknown stands."""
    from .codex import (ACTIVITY, ACTIVITY_ELAPSED, COMPOSER_RULE, COUNT_FRAGMENT, FAST_STATUS_LINE, PLACEHOLDER,
                        STATUS_LINE, UNFRAMED_FOOTER, WORKING, _status_wrapped)
    from .queue_witness import CODEX_ITEM, CODEX_PREVIEW
    from .types import _cells

    width, height = PLAIN_REST_GEOMETRY
    if (version != PLAIN_REST_VERSION or type(screen) is not FramedRestCapture or screen.version != version
            or screen.frame_width != width or screen.box != '' or screen.working is not False or screen.unknown
            or screen.interruption is not None or screen.starting or screen.fresh is not None or screen.queued):
        return False
    current = launch_key(launched)
    if current is None or screen.launch_key != current or current[3] != version:
        return False
    turns = state.completed_turns
    last = turns[-1] if turns else None
    if (last is None or last.successful is not True or state.turns is None or last.index != state.turns - 1
            or not isinstance(last.reply, str) or not INLINE_CODE.fullmatch(last.reply)):
        return False
    rendered = last.reply.replace('`', '')
    raw = screen.text.removesuffix('\n').split('\n')
    if len(raw) != height or any(row.rstrip(' ') != row.rstrip() for row in raw):
        return False
    if any(_cells(row) is None or _cells(row) > width for row in raw):
        return False
    rows = [row.rstrip(' ') for row in raw]
    gap, header, gap2, answer, gap3, rule, composer, rule2, status, footer = rows[-10:]
    if gap or gap2 or gap3 or not FRAMED_HEADER.fullmatch(header) or answer != '• ' + rendered:
        return False
    if (not COMPOSER_RULE.fullmatch(rule) or _cells(rule) != width or rule2 != rule
            or composer != '› ' + PLACEHOLDER or footer != UNFRAMED_FOOTER):
        return False
    if (not STATUS_LINE.match(status) or FAST_STATUS_LINE.match(status) or not status.startswith('  ')
            or status.startswith('   ') or not _status_wrapped([status], width)):
        return False
    for at, row in enumerate(rows):
        if ((COMPOSER_RULE.fullmatch(row.strip(' ')) and at not in (height - 5, height - 3))
                or COUNT_FRAGMENT.search(row) or TERMINAL_WORD.search(row)
                or ACTIVITY.match(row) or ACTIVITY_ELAPSED.search(row) or WORKING.search(row)
                or 'esc to interrupt' in row or any(header_ in row for header_ in CODEX_PREVIEW)
                or row.lstrip(' ').startswith(CODEX_ITEM)):
            return False
    return True


# Where the record proves the last turn ended and the box reads empty, the Door may type once into a screen whose
# activity it did not see (door.unseen_admission). The reader's own None stands: this only names why it was None, from
# the rows above the composer, never the composer's own rows. Two classes yield, each with the fixed words the seat's
# watch shows: interrupt markers in unequivocal history prose alone (MENTION), and no marker, live form, count or
# terminal row at all (UNACCOUNTED). Every live form, ambiguity, count or terminal sign holds.
MENTION = 'mention'
UNACCOUNTED = 'unaccounted'
UNSEEN_LABELS = {MENTION: 'marker read as transcript text', UNACCOUNTED: 'activity unaccounted'}
MARKER = 'esc to interrupt'
# A live row's tail as the program draws it, whole or cut: the elapsed time, its separator, then the marker.
LIVE_TAIL = re.compile(r'\d+s\s*•\s*esc to interrupt')


def activity_class(screen) -> str:
    """Why a readable Codex screen's activity is unknown, as a fixed label: MENTION where the only signs are interrupt
    markers in unequivocal prose, UNACCOUNTED where there is no sign at all, otherwise the first hold found. No text is
    returned.

    Holds, in order:
    - 'reading': no box, a known working or rest, or anything unknown, interrupted, starting, fresh or queued (a box
      with text, after the paste, is classified: its own rows are never read);
    - 'composer': no status row with a composer above it;
    - 'live-form': any row above the composer in a live row's whole, cut or tail form: the measured live row, the
      activity row, the working row, or the elapsed time and the marker;
    - 'terminal': any terminal row, or a count at the count position;
    - 'nearest': a marker or a count in the placed positions (the five rows above the composer) or in the nearest
      non-blank row above it, past the frame's rule and blank rows, and its indented rows;
    - 'below': a marker or a count under the composer's first row;
    - 'wrap': a marker row a live row could have wrapped onto: at column 0, opening on the marker, a bullet or a
      parenthesis before its marker, or under a bullet row whose parenthesis is still open;
    - 'unaccounted': no sign found at all (UNACCOUNTED, which yields like MENTION)."""
    from .codex import (ACTIVITY, BOX_START, COMPOSER_RULE, COUNT_FRAGMENT, PLACED_GAP, PLACED_ROWS, TERMINAL_ROW,
                        ULTRA_BOX_START, WORKING, _COMPOSER_STATUS, _live_row)

    PLACED_SPAN = 1 + max(PLACED_ROWS.values()) + PLACED_GAP  # the task row, its two detail rows and the two blanks

    if (screen is None or screen.box is None or screen.working is not None or screen.unknown is not None
            or screen.interruption is not None or screen.starting or screen.fresh is not None or screen.queued):
        return 'reading'
    lines = screen.text.rstrip('\n').split('\n')
    status = next((i for i in range(len(lines) - 1, -1, -1) if _COMPOSER_STATUS.match(lines[i])), None)
    start = None if status is None else next(
        (i for i in range(status - 1, -1, -1) if BOX_START.match(lines[i]) or ULTRA_BOX_START.match(lines[i])), None)
    if start is None:
        return 'composer'
    above = lines[:start]

    def live_form(row):
        return (_live_row(row) or bool(WORKING.search(row)) or bool(ACTIVITY.match(row.rstrip(' ')))
                or bool(LIVE_TAIL.search(row)))

    def sign(row):
        return MARKER in row or live_form(row) or bool(COUNT_FRAGMENT.search(row)) or bool(TERMINAL_ROW.match(row))

    if any(live_form(row) for row in above):
        return 'live-form'
    if any(TERMINAL_ROW.match(row) for row in above) or (start >= 3 and COUNT_FRAGMENT.search(lines[start - 3])):
        return 'terminal'
    at = start - 1
    if at >= 0 and COMPOSER_RULE.match(lines[at].rstrip(' ')):
        at -= 1
    while at >= 0 and not lines[at].strip():
        at -= 1
    head = at
    while head > 0 and lines[head].startswith('  ') and lines[head].strip() and at - head < 3:
        head -= 1  # the head row and up to three indented rows under it: where a live row and its details stand
    # The placed positions too, whatever stands in them: a live row and its detail rows over the two blank rows above
    # the plain composer (PLACED_ROWS, PLACED_GAP: the composer less five to less one), the count position among them.
    placed = range(max(start - PLACED_SPAN, 0), start)
    if any(sign(lines[i]) for i in placed) or (at >= 0 and any(sign(row) for row in lines[max(head, 0):at + 1])):
        return 'nearest'
    if any(MARKER in row or COUNT_FRAGMENT.search(row) for row in lines[status:]):
        return 'below'
    marked = [i for i, row in enumerate(above) if MARKER in row]
    if not marked:
        return UNACCOUNTED
    for i in marked:
        row = above[i]
        if not row.startswith('  ') or row.lstrip(' ').startswith(MARKER):
            return 'wrap'
        for found in re.finditer(re.escape(MARKER), row):
            before = row[:found.start()].rstrip(' ')
            if not before.strip() or before.endswith(('(', '•')) or '•' in before:
                return 'wrap'
        previous = next((above[j] for j in range(i - 1, -1, -1) if above[j].strip()), '')
        if previous.lstrip(' ').startswith('•') and previous.count('(') > previous.count(')'):
            return 'wrap'
    return MENTION


def activity_unseen(screen) -> str | None:
    """The fixed watch label of the class under which the Door may treat this readable screen's unknown activity as
    not seen (activity_class, UNSEEN_LABELS), or None where it holds."""
    return UNSEEN_LABELS.get(activity_class(screen))
