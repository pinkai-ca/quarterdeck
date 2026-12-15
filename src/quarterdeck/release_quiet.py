"""A sync never interrupts a release look: it holds every release source's own poll lock before it stops the service.

Each daily release look (claude_release, codex_release and opencode_release, on the service's
program-release-discovery thread) holds its source's ``program-releases/<source>/poll.lock`` for its whole run: the
claim of its day, discovery, verification, publication and the qualification it starts. A look that finds the lock
held does nothing and tries again later. So the sync takes each of those locks, waiting at most WAIT for a running
look to finish, and keeps them until its install lock is released (install._upgrade). While it holds them, no look
runs and none can begin: a look the service starts meanwhile, the old service's or the new one's, finds its lock
held and returns. Only a finished look counts as a safe point; no point inside a look is assumed safe.

When a lock is still held at the end of the wait, the sync is refused before anything is journalled or stopped,
naming the sources still looking: the service and the look go on as they were. A lock that cannot be opened or
proved the ship's own is doubt, and refuses the same way. A source with no folder yet is created as its own first
look would create it, so that a look begun meanwhile meets the same lock.

The locks are taken all at once or not at all: while one source still looks, no other source's lock is kept, so a
due look of another source is never put off by a sync that is still waiting."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import time

from . import release_discovery as discovery
from .harness.release_sources import NAMES as SOURCES  # every source whose look runs under its poll.lock
from .ship import ShipError

WAIT = 20 * 60.0  # seconds a sync waits for a running release look to finish, as a sync waits for a catch-up
STEP = 1.0  # seconds between tries while a look holds its lock


class Looking(ShipError):
    """A release look still runs (or its lock cannot be read) at the end of the wait: nothing was stopped."""

    def __init__(self, sources: list[str], waited: float, doubt: dict[str, str] | None = None):
        doubt = doubt or {}
        if doubt:
            words = '; '.join(f'{source}: {why}' for source, why in sorted(doubt.items()))
            text = (f'the release looks\' locks cannot be read ({words}); the service and its looks were left as '
                    'they were; nothing was stopped')
        else:
            text = (f'a release look is running for {", ".join(sources)}; the sync waited {waited:.0f} s for it '
                    'and left the service and the look running; nothing was stopped: sync again once it ends')
        super().__init__(text)
        self.sources, self.waited, self.doubt = list(sources), waited, dict(doubt)


def _open(runtime: Path, source: str, declared: bool) -> int | None:
    """The source's poll lock, opened as its look opens it; None for a source that has never looked and is not
    declared. A declared source's folder and lock are made as its first look would make them."""
    try:
        with discovery.directory(runtime / 'program-releases', 0o700, create=declared) as parent:
            with discovery.directory(parent.path / source, 0o700, create=declared) as folder:
                return discovery.owned_file(folder.path / 'poll.lock', os.O_RDWR | os.O_CREAT)
    except FileNotFoundError:
        if declared:
            raise
        return None


@contextmanager
def held(runtime: Path, declared=(), *, wait: float | None = None, monotonic=time.monotonic, sleep=time.sleep):
    """Hold every release source's poll lock for the caller's block, waiting at most WAIT for running looks.

    Raises Looking, holding nothing, when a lock is still held at the end or cannot be read."""
    runtime, wait = Path(runtime), WAIT if wait is None else wait
    held_fds: dict[str, int] = {}
    pending: dict[str, int] = {}
    doubt: dict[str, str] = {}
    try:
        for source in SOURCES:
            try:
                fd = _open(runtime, source, source in declared)
            except (OSError, ValueError) as error:  # an unowned or unreadable lock or folder is doubt
                doubt[source] = type(error).__name__
                continue
            if fd is not None:
                pending[source] = fd
        if doubt:
            raise Looking([], 0.0, doubt)
        started = monotonic()
        while True:
            taken, busy = [], []
            for source, fd in pending.items():
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    busy.append(source)
                else:
                    taken.append(source)
            if not busy:
                held_fds, pending = pending, {}
                break
            for source in taken:  # all or none: a free source's look is not kept waiting behind another's
                fcntl.flock(pending[source], fcntl.LOCK_UN)
            waited = monotonic() - started
            if waited >= wait:
                raise Looking(sorted(busy), waited)
            sleep(min(STEP, wait - waited))
        yield sorted(held_fds)
    finally:
        for fd in (*held_fds.values(), *pending.values()):
            os.close(fd)
