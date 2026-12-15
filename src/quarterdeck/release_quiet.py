"""A copy operation never interrupts a release look: it holds every look's own lock before it stops the service.

Each source's daily release look (harness.release_sources.NAMES, on the service's
program-release-discovery thread) holds its source's ``program-releases/<source>/poll.lock`` for its whole run: the
claim of its day, discovery, verification, publication and the qualification it starts. A look that finds the lock
held does nothing and tries again later. So the sync takes each of those locks, waiting at most WAIT for a running
look to finish, and keeps them until its install lock is released (install._upgrade). While it holds them, no look
runs and none can begin: a look the service starts meanwhile, the old service's or the new one's, finds its lock
held and returns. Only a finished look counts as a safe point; no point inside a look is assumed safe. The
separate release-qualification thread holds its own attempt lock (release_sources.QUALIFICATION_LOCK) from its
preflight to its terminal result; that
lock is held the same way where it applies, and a qualification that meets it defers at its preflight, spending
nothing. A copy recovery that may stop a running service takes the same hold before it writes anything
(install._recover), so a refusal keeps its pending journal as it was.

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
import threading
import time

from . import release_discovery as discovery
from .harness.release_sources import NAMES as SOURCES  # every source whose look runs under its poll.lock
from .harness.release_sources import QUALIFICATION, QUALIFICATION_LOCK
from .ship import ShipError

WAIT = 20 * 60.0  # seconds a sync waits for a running release look to finish, as a sync waits for a catch-up
STEP = 1.0  # seconds between tries while a look holds its lock


_HOLDING = threading.local()  # the runtimes this thread already holds, so a nested hold takes nothing again


class Looking(ShipError):
    """A release look still runs (or its lock cannot be read) at the end of the wait: nothing was stopped."""

    def __init__(self, sources: list[str], waited: float, doubt: dict[str, str] | None = None):
        doubt = doubt or {}
        if doubt:
            words = '; '.join(f'{source}: {why}' for source, why in sorted(doubt.items()))
            text = (f'the release looks\' locks cannot be read ({words}); the service and its looks were left as '
                    'they were; nothing was stopped and any pending copy operation is kept')
        else:
            text = (f'a release look is running for {", ".join(sources)}; the copy operation waited {waited:.0f} s '
                    'for it and left the service and the look running; nothing was stopped and any pending copy '
                    'operation is kept: try again once it ends')
        super().__init__(text)
        self.sources, self.waited, self.doubt = list(sources), waited, dict(doubt)


def _lock(folder, name: str) -> int:
    return discovery.owned_file(folder.path / name, os.O_RDWR | os.O_CREAT)


def _open(runtime: Path, source: str, declared: bool) -> int | None:
    """The source's poll lock, opened as its look opens it; None for a source that has never looked and is not
    declared. A declared source's folder and lock are made as its first look would make them."""
    try:
        with discovery.directory(runtime / 'program-releases', 0o700, create=declared) as parent:
            with discovery.directory(parent.path / source, 0o700, create=declared) as folder:
                return _lock(folder, 'poll.lock')
    except FileNotFoundError:
        if declared:
            raise
        return None


def _open_attempt(runtime: Path, enabled: bool) -> int | None:
    """The release-qualification thread's attempt lock (release_sources.QUALIFICATION_LOCK under program-releases),
    which that thread holds from its preflight to its terminal result, apart from the source's poll lock. Applicable
    where its folder exists, or where the ship runs that thread (release_qualification) and its source's folder
    exists: there its folder and lock are made as its first attempt makes them. The source folder is never made
    here: without it no attempt can begin. None otherwise."""
    source, folder_name, lock_name = QUALIFICATION_LOCK
    try:
        with discovery.directory(runtime / 'program-releases', 0o700) as parent:
            with discovery.directory(parent.path / source, 0o700) as owner:
                with discovery.directory(owner.path / folder_name, 0o700, create=enabled) as folder:
                    return _lock(folder, lock_name)
    except FileNotFoundError:
        return None


@contextmanager
def held(runtime: Path, declared=(), *, qualification: bool = False, wait: float | None = None,
         monotonic=time.monotonic, sleep=time.sleep):
    """Hold every release look's lock for the caller's block, waiting at most WAIT for running looks.

    The locks are every source's poll lock, and the qualification thread's attempt lock where applicable
    (_open_attempt). Raises Looking, holding nothing, when a lock is still held at the end or cannot be read. A hold
    inside one this thread already has for the runtime takes nothing and waits for nothing: a recovery's rollback
    inside a sync keeps the sync's locks, and never waits on itself."""
    runtime, wait = Path(runtime), WAIT if wait is None else wait
    key = str(runtime.resolve())
    mine = getattr(_HOLDING, 'runtimes', None)
    if mine is None:
        mine = _HOLDING.runtimes = set()
    if key in mine:
        yield []
        return
    held_fds: dict[str, int] = {}
    pending: dict[str, int] = {}
    doubt: dict[str, str] = {}
    try:
        openers = [(source, lambda source=source: _open(runtime, source, source in declared)) for source in SOURCES]
        openers.append((QUALIFICATION, lambda: _open_attempt(runtime, qualification)))
        for name, opener in openers:
            try:
                fd = opener()
            except (OSError, ValueError) as error:  # an unowned or unreadable lock or folder is doubt
                doubt[name] = type(error).__name__
                continue
            if fd is not None:
                pending[name] = fd
        if doubt:
            raise Looking([], 0.0, doubt)
        started = monotonic()
        while True:
            taken, busy = [], []
            for name, fd in pending.items():
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    busy.append(name)
                else:
                    taken.append(name)
            if not busy:
                held_fds, pending = pending, {}
                break
            for name in taken:  # all or none: a free look is not kept waiting behind another's
                fcntl.flock(pending[name], fcntl.LOCK_UN)
            waited = monotonic() - started
            if waited >= wait:
                raise Looking(sorted(busy), waited)
            sleep(min(STEP, wait - waited))
        mine.add(key)
        try:
            yield sorted(held_fds)
        finally:
            mine.discard(key)
    finally:
        for fd in (*held_fds.values(), *pending.values()):
            os.close(fd)
