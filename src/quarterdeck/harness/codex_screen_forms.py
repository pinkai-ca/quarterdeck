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

    Measured on new launches of the crew's Codex, some seconds after a fresh start: the empty composer's placeholder,
    with scattered single-dot Braille cells on its own row and on the rows next to it, above the status line. The
    door read those cells as text in the box. Only this shape matches: the placeholder first on the composer's row
    (the program draws it only over an empty composer), then nothing but spaces and single-dot cells there, on the
    row above and on every row down to the status line. Any other mark, a typed word, a fuller Braille cell or a
    frame's rule, is read as before. The door applies it only within the launch's start-up bound (Door.read_frame).
    """
    from .codex import BOX_START, FAST_STATUS_LINE, PLACEHOLDER, STATUS_LINE

    if (screen.box is None or not screen.box.strip() or screen.unknown or screen.interruption
            or screen.starting or screen.fresh is not None):
        return False
    lines = screen.text.rstrip('\n').split('\n')
    status_at = next((at for at in range(len(lines) - 1, -1, -1)
                      if STATUS_LINE.match(lines[at]) or FAST_STATUS_LINE.match(lines[at])), None)
    if status_at is None:
        return False
    start_at = next((at for at in range(status_at - 1, -1, -1) if BOX_START.match(lines[at])), None)
    if not start_at:  # no composer, or one on the first row with no row above it to read
        return False
    composer, head = lines[start_at], '› ' + PLACEHOLDER
    near = (composer[len(head):], lines[start_at - 1], *lines[start_at + 1:status_at])
    return (composer.startswith(head) and all(_sparkle_only(row) for row in near)
            and any(cell in SPARKLE for row in near for cell in row))
