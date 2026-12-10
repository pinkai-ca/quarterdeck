"""The suite's socket budget, shared by admission and the session fixture.

Linux pathname Unix sockets allow 107 bytes plus the terminating zero. Keep the
fixture's existing twelve-byte margin for generated endpoints; named probes must
also fit. Lengths are filesystem bytes, not Unicode character counts.
"""
from __future__ import annotations

import os
from pathlib import Path

from .layout import ROOT_NAME, RUN_SOCKETS, Refused
from . import socket_roots

SOCKET_LIMIT = 107
SOCKET_MARGIN = 12
SESSION_PREFIX = 'u-'


def lengths(anchor: Path, *, uid: int | None = None) -> tuple[int, int]:
    """Longest generated endpoint and legacy named probe under this anchor."""
    uid = os.getuid() if uid is None else uid
    sample = anchor / (SESSION_PREFIX + '12345678')
    generated = sample / 'qs-12345678/qd-pt-12345678/s-replacement'
    named = [sample / f'tmux-{uid}/qd-test-9999999999-abcdef-replacement',
             sample / f'tmux-{uid}/qd-synthetic-attribution-no-server']
    return len(os.fsencode(generated)), max(len(os.fsencode(path)) for path in named)


def anchor_limit(*, uid: int | None = None) -> int:
    """Maximum absolute socket anchor bytes, including its final component."""
    sample = Path('/p')
    generated, named = lengths(sample, uid=uid)
    prefix = len(os.fsencode(sample))
    return min(SOCKET_LIMIT - SOCKET_MARGIN - (generated - prefix),
               SOCKET_LIMIT - (named - prefix))


def check(anchor: Path) -> None:
    generated, named = lengths(anchor)
    if generated + SOCKET_MARGIN > SOCKET_LIMIT or named > SOCKET_LIMIT:
        raise Refused(
            f'test socket anchor {anchor} gives sockets of {generated} bytes (named probes {named}); '
            f'the native Unix socket path limit is {SOCKET_LIMIT} bytes and the suite keeps a margin '
            f'of {SOCKET_MARGIN}; the socket anchor is too long; '
            f'the longest socket anchor path is {anchor_limit()} bytes '
            '(absolute filesystem path, including separators). Checkout length does not limit the derived short root')


# A short test folder (tempfile's eight-character name) and one nested run's anchor in it (a one-byte name): the
# deepest anchor a test makes below the session's socket parent (tests/integration/test_testrun_tmux_environment.py).
NESTED = Path('12345678') / 'c'


def nested_fits(anchor: Path) -> bool:
    """Whether a short test folder under ``anchor`` can anchor one nested run's sockets within the same allowance."""
    try:
        check(anchor / NESTED)
    except Refused:
        return False
    return True


def preflight(top: Path, project: Path, *, jailed: bool = False) -> None:
    """This suite declares its socket layout by carrying this shared helper.

    Other projects tested by the tool need not use our fixture or make sockets at
    all. Check paths without importing or executing anything from the target.
    """
    if not (top / 'tests/testrunner/socket_paths.py').is_file():
        return
    if jailed:
        from .jail import SOCKET_DIR
        anchor = Path(SOCKET_DIR)
    elif socket_roots.enabled(top):
        anchor = socket_roots.path(project) / RUN_SOCKETS
    else:
        anchor = project / ROOT_NAME / RUN_SOCKETS
    check(anchor)
