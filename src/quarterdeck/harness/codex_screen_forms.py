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
