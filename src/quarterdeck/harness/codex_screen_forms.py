"""Launch-bound Codex screen forms used by the door."""

from dataclasses import dataclass
import re

from .capabilities import ProviderWaitScreen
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


@dataclass(frozen=True)
class PlainRestCapture(Screen):
    """A plain, empty, not-working composer the Door captured from a pane of exactly the measured geometry, in a
    launch of exactly the measured version: the width is the Door's own pane, never inferred from the text."""

    frame_width: int = 0
    version: str = ''
    launch_key: tuple = ()


def plain_capture(screen, pane, read_launch):
    """The Door's capture as a PlainRestCapture, or None: only a plain Screen (never framed, never another form),
    empty and not working, nothing unknown, interrupted, starting, fresh or queued, from a live pane of exactly the
    measured geometry, whose launch is exactly the measured version on that same pane and process."""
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
    return () if plain_rest_capture(screen, version, launched) else None


def plain_rest_capture(screen, version, launched) -> bool:
    """Whether the Door's capture of the current launch is exactly 0.177.1's measured plain empty rest, as plain_rest
    reads it, without the record: the launch, the capture's type, version and geometry, and every row (above)."""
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
    for row in rows:
        if (COMPOSER_RULE.fullmatch(row.strip(' ')) or COUNT_FRAGMENT.search(row) or TERMINAL_WORD.search(row)
                or ACTIVITY.match(row) or ACTIVITY_ELAPSED.search(row) or WORKING.search(row)
                or 'esc to interrupt' in row or any(header in row for header in CODEX_PREVIEW)
                or row.lstrip(' ').startswith(CODEX_ITEM)):
            return False
    return True
