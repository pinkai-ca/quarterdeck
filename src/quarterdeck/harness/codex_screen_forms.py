"""Launch-bound Codex screen forms used by the door."""

from .capabilities import ProviderWaitScreen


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
