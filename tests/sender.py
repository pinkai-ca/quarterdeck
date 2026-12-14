"""How a test posts from a process in no seat's session (post_sender.outside): as the person at a terminal, or as a
seat by its QD_SEAT, the route a seat's launch sets. A test process has no controlling terminal under the test tool,
which starts each run in a session of its own, so the person's terminal is stood in where a test means it."""

from __future__ import annotations

import fcntl
import os
import pty
import termios
from contextlib import contextmanager, nullcontext


def at_terminal(monkeypatch) -> None:
    """This process stands in for the person at a terminal: post_sender's probe answers yes."""
    from quarterdeck import post_sender
    monkeypatch.setattr(post_sender, 'controlling_terminal', lambda: True)


@contextmanager
def terminal_session():
    """subprocess arguments for a child that starts a session of its own whose controlling terminal is a
    pseudo-terminal this test opens, as a person's terminal window is; its stdin and stdout stay what the caller
    gives. The terminal is closed when the block ends."""
    master, slave = pty.openpty()
    try:
        yield {'start_new_session': True, 'preexec_fn': lambda: fcntl.ioctl(slave, termios.TIOCSCTTY, 0)}
    finally:
        os.close(master)
        os.close(slave)


@contextmanager
def as_seat(seat: str):
    """Posts made inside are that seat's own, by QD_SEAT, as from its launch; the variable is put back after."""
    before = os.environ.get('QD_SEAT')
    os.environ['QD_SEAT'] = seat
    try:
        yield
    finally:
        if before is None:
            os.environ.pop('QD_SEAT', None)
        else:
            os.environ['QD_SEAT'] = before


def seat_named(argv) -> object:
    """For a test's own qd helper: a ``--from <seat>`` in its argv stands in for that seat's own post, by QD_SEAT, as
    in the seat's session; with no ``--from``, nothing changes."""
    argv = [str(each) for each in argv]
    if '--from' not in argv:
        return nullcontext()
    return as_seat(argv[argv.index('--from') + 1])
