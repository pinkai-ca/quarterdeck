"""The shared seat-transition claim, also held by ordinary delivery."""

from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import os
from pathlib import Path
import stat
import time

from . import post_dir
from .ship import ShipError


WAIT_SECONDS = 30.0  # explicit lifecycle callers wait at most this long for one seat

_EXPLICIT = ContextVar('explicit_lifecycle', default=False)
_CLAIMED = ContextVar('lifecycle_claimed', default=())  # the claims this context entered, innermost last


class _Claim:
    """One held claim's own witness: valid only while that claim is held. A context copied while it was held keeps
    the object, but the object stops vouching the moment the claim ends."""
    __slots__ = ('runtime', 'name', 'held')

    def __init__(self, runtime, name):
        self.runtime, self.name, self.held = runtime, name, True


@contextmanager
def explicit():
    """Scope a person's or script's act without changing background callers' policy."""
    token = _EXPLICIT.set(True)
    try:
        yield
    finally:
        _EXPLICIT.reset(token)


def explicit_wait() -> float:
    return WAIT_SECONDS if _EXPLICIT.get() else 0


class Busy(ShipError):
    """Another caller owns this seat's transition or delivery."""


def held_here(runtime: Path, name: str) -> bool:
    """Whether this very context holds the seat's lifecycle claim now: a claim it entered, for the same runtime and
    seat, still held (claim's own witness, never the lock file's). The lock protocol itself is unchanged."""
    runtime = str(Path(runtime))
    return any(claim.held and claim.runtime == runtime and claim.name == name for claim in _CLAIMED.get())


def lock_path(runtime: Path, name: str) -> Path:
    """A seat's lifecycle lock, under runtime/locks, which every jail hides."""
    from . import ship_locks
    return ship_locks.path(runtime, 'lifecycle', f'{name}.lock')


@contextmanager
def claim(runtime: Path, name: str, *, wait: float = 0, retire: bool = False, receipts_only: bool = False):
    """Claim the named inode; a completed temporary check may retire its empty lock."""
    path = lock_path(runtime, name)
    descriptor = None
    try:
        try:
            from . import ship_locks
            ship_locks.prepare(path)
            descriptor = post_dir.open_lock(path, mode=0o600, extra=os.O_NONBLOCK)
            os.set_inheritable(descriptor, False)
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise ShipError(f'{name}: lifecycle lock is not a regular file; retained')
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        held = Busy(f'{name}: another lifecycle transition is in progress; retry when it ends')
                        held.claim_held = name  # this claim itself was held for the whole wait: nothing claimed
                        raise held from None
                    time.sleep(min(0.05, remaining))
            current = path.lstat()
            if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                raise ShipError(f'{name}: lifecycle lock identity changed; transition refused')
            if retire and (opened.st_nlink != 1 or opened.st_size):
                raise ShipError(f'{name}: lifecycle check lock is not an empty owned file; retained')
        except OSError as error:
            raise ShipError(f'{name}: lifecycle coordination unavailable: {error}') from error
        # A fresh launch carries work just as a delivery does. Check after flock,
        # before either can act. A claim past here is in flight and the lender
        # must cross this very lock before it can stop the engine.
        from . import render_lend
        # Reading and settling existing receipts opens no input. A render
        # drain needs that settlement even for the last message already sent.
        if not receipts_only and render_lend.held(runtime, name):
            raise Busy(f'{name}: waiting for the render to return its model card')
        witness = _Claim(str(Path(runtime)), name)
        token = _CLAIMED.set(_CLAIMED.get() + (witness,))
        try:
            yield
        finally:
            witness.held = False
            _CLAIMED.reset(token)
        if retire:
            path.unlink()
    finally:
        if descriptor is not None:
            os.close(descriptor)
