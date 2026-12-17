"""The one checked cleanup of a disposable scratch: every renewal carried before anything of it is removed.

A disposable ship (pool_fence) shares its source's sign-in, so a renewal still in one of its seats' homes may be the
only live token of that account. Every framework teardown of a scratch, the drill's private drydock and its live copy,
the daily live check's copy, and ``qd down`` of a ship bound to a scratch, takes this one sequence once the seats'
programs have been ended by their own lifecycle (seat down, the check's own teardown, the private server closed).
A seat's own down already carries at its proved end (Seat._finish_retirement): a seat it keeps keeps its launch and
home. This is the check that follows, over everything the scratch still holds:

1. every seat the ship still holds, each declared seat and each temporary seat left in its runtime (as ``qd down``
   takes one left behind), goes to ``credential.carry_before_teardown`` with its launch record still in place. It
   judges a seat only once the program its launch names is proved ended by pid and start, and carries a strictly
   newer renewal into the shared sign-in. A lock that is merely held is polled for ``credential.TEARDOWN_WAIT``;
2. a temporary home held for its renewal is finished by ``credential.settle_held`` within the same bound;
3. only when no seat of any ship the scratch binds is kept, no hold remains and every ship could be read is the
   scratch removed. ``qd down`` of one ship removes nothing: it says the scratch may be removed only when every other
   ship bound there is down and settled too (``siblings``), read without acting on them.

Otherwise nothing is removed: the result names the exact scratch root and why it stays, each kept seat by its own
cause (its program's end not proved, its renewal not carried, its pool refused, its launch unreadable) with any held
home beside it, and the caller fails visibly with those words, in the drill's result, the daily check's report, and
qd's exit and message. A marked root is removed only as the folder its record names, moved aside to a tombstone
proved the same by device and inode and never renamed over anything, one removal at a time (``removal_lock``); a
caller that marked the root keeps one found without its scratch folder. The lease's end (disposable_lease.conclude)
takes the same removal with its own proofs, and ``retain`` records a dated reason that delays it. Nothing here ends a
program, writes a launch record or removes a home or hold by itself; the carry and settle_held do what they do.
A ship with no scratch record is ordinary, and nothing here is asked of it.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, contextmanager
import ctypes
from dataclasses import dataclass, field, replace
import errno
import fcntl
import math
import os
import secrets
import shutil
from pathlib import Path

from . import credential, pool_fence, ship as shipmod
from .ship import SeatSpec, Session, Ship, ShipError


@dataclass(frozen=True)
class Settled:
    """One ship's carry: its proofs, and every reason its scratch must stay (none when it may go). ``ending`` holds
    the reasons that are only a program whose end is not yet proved: a later round may find it ended."""

    lines: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    ending: list[str] = field(default_factory=list)

    @property
    def clear(self) -> bool:
        return not self.reasons

    @property
    def transient(self) -> bool:
        """Kept only for programs still ending: nothing else stands in the way."""
        return bool(self.reasons) and all(reason in self.ending for reason in self.reasons)


def kept_words(name: str, home: Path, cause: str | None) -> str:
    """Why the carry kept one seat's home, in the words of its own cause; a cause not stated is said so."""
    what = {credential.KEPT_PROGRAM: "its program's end is not proved",
            credential.KEPT_RENEWAL: "its renewal was not carried",
            credential.KEPT_FENCE: "its pool is refused by the fence",
            credential.KEPT_UNREADABLE: "its launch is unreadable"}.get(cause, "kept by its carry, cause not stated")
    return f"{name}: {what}; its home {home} is kept"


def bound_root(ship: Ship) -> Path | None:
    """The scratch root a ship sits in; None for an ordinary ship. A ship its scratch refuses is not ordinary: it has
    the root, and the carry keeps each of its seats with the fence's reason."""
    return pool_fence.root_of(ship.folder)


def teardown_seats(ship: Ship) -> tuple[Ship, list, list[str]]:
    """The ship with each temporary seat its runtime still holds added, as ``qd down`` adds one left behind; its seats;
    and a reason for each temporary seat whose record or pool cannot be read, which is then not judged."""
    from . import seat as seatmod

    folder = ship.runtime / "seats"
    try:
        names = sorted(entry.name for entry in folder.iterdir() if entry.is_dir() and entry.name not in ship.seats)
    except FileNotFoundError:
        names = []
    except OSError as error:
        return ship, [seatmod.Seat(ship, spec, None) for spec in ship.seats.values()], [
            f"{folder}: unreadable ({error}); its temporary seats were not judged"]
    sessions, specs, unproved = dict(ship.sessions), dict(ship.seats), []
    for name in names:
        record = seatmod._temporary(ship, name)
        if record is None:
            continue
        launch = seatmod._temporary_launch(ship, name)
        if record == seatmod.UNREADABLE or launch == seatmod.UNREADABLE:
            unproved.append(f"{name}: its record or launch is unreadable; its home is kept unjudged")
            continue
        pool = (launch or {}).get("pool") or record.get("pool")
        if pool not in ship.pools:
            unproved.append(f"{name}: its pool {pool!r} is not declared; its home is kept unjudged")
            continue
        harness = (launch or {}).get("harness") or record["harness"]
        title = "qd-" + name
        specs[name] = SeatSpec(name, title, "worker", harness, (pool,), cwd=ship.workspace, temporary=True)
        sessions[title] = Session(title, title, human=bool(record.get("human")))
    treated = replace(ship, sessions=sessions, seats=specs)
    return treated, [seatmod.Seat(treated, spec, None) for spec in treated.seats.values()], unproved


def _held_reasons(ship: Ship, names: list[str] | None, skip: list[str]) -> list[str]:
    """Every hold of the ship that keeps a home, by its record: review, a review's keep, a renewal, or unreadable."""
    reasons = []
    for record, hold in credential._held(ship):
        name = hold.name if hold is not None else record.stem
        if (names is not None and name not in names) or name in skip:
            continue
        why = ("its record is unreadable" if hold is None else "held for credential review" if hold.review
               else "kept by a credential review" if hold.keep is not None else "held for its renewal")
        reasons.append(f"{name}: {why}; {record} and its home are kept")
    return reasons


def settle(ship: Ship, names: list[str] | None = None, *, wait: float | None = None) -> Settled:
    """Carry every renewal the ship's seats (or the seats ``names``) still hold, then finish their held homes.

    The programs must already be ended by their own lifecycle; a seat whose program is not proved ended is kept."""
    wait = credential.TEARDOWN_WAIT if wait is None else wait
    treated, seats, reasons = teardown_seats(ship)
    if names is not None:
        seats = [seat for seat in seats if seat.name in names]
        reasons = [reason for reason in reasons if reason.split(":", 1)[0] in names]
    lines, kept = credential.carry_before_teardown(treated, seats, wait=wait) if seats else ([], [])
    lines = list(lines)
    if any(True for _ in credential._held(ship)):
        lines += credential.settle_held(ship, wait=wait)
    ending = []
    for name in kept:
        cause = getattr(name, "cause", None)
        reasons.append(words := kept_words(str(name), ship.runtime / "seats" / str(name), cause))
        if cause == credential.KEPT_PROGRAM:
            ending.append(words)
    return Settled(lines, reasons + _held_reasons(ship, names, []), ending)


def standing(ship: Ship) -> list[str]:
    """Why a ship bound beside another one is not yet down and settled, read without acting on it: its service runs,
    a seat's launch still stands, a hold keeps a home, or a home holds a renewal not carried."""
    from . import servicectl

    reasons = []
    if servicectl.alive(ship.runtime):
        reasons.append(f"{ship.folder}: its service still runs")
    treated, seats, unproved = teardown_seats(ship)
    reasons += unproved
    for seat in seats:
        try:
            up = seat.launched() is not None
        except ShipError:
            up = True  # an unreadable launch is not a retired one
        if up:
            reasons.append(f"{ship.folder}: {seat.name} is up or not yet retired")
    reasons += _held_reasons(ship, None, [])
    if credential._due_of(treated, credential.participants(treated, seats, include_usage=False)):
        reasons.append(f"{ship.folder}: a seat's home holds a renewal not yet carried")
    return reasons


def bound_folders(root: Path) -> list[Path]:
    """Every ship folder the scratch record binds in ``root``; none for a folder that was never marked. A marked
    root whose record cannot be read raises ShipError: nothing of it is judged ordinary."""
    root = Path(os.path.abspath(root))
    if not os.path.lexists(root / pool_fence.SCRATCH):
        return []
    scratch = pool_fence._read(root)
    return [root / name for name in sorted(scratch.data["ships"])]


def siblings(ship: Ship) -> list[str]:
    """Why the scratch a ship sits in may not be removed on account of the other ships it binds."""
    root = bound_root(ship)
    if root is None:
        return []
    try:
        folders = bound_folders(root)
    except ShipError as error:
        return [str(error)]
    reasons = []
    for folder in folders:
        if folder == Path(os.path.abspath(ship.folder)):
            continue
        try:
            reasons += standing(shipmod.load(folder))
        except (ShipError, OSError) as error:
            reasons.append(f"{folder}: unreadable ({error})")
    return reasons


def retained_words(root: Path, reasons: list[str]) -> str:
    return f"throwaway retained at {root}: " + "; ".join(reasons) + "; nothing of it was removed"


@dataclass(frozen=True)
class Removal:
    """One removal's outcome: the carry's lines; ``words`` None once the root is gone, else why and where it stays;
    ``transient`` when it stays only for programs still ending; ``left`` the path that holds what is left;
    ``gone_before`` when the root was already gone when this removal's turn came; ``cause`` one of CAUSES."""

    lines: list[str]
    words: str | None
    transient: bool = False
    left: Path | None = None
    gone_before: bool = False
    cause: str | None = None


# Why a root stays, as a status line may name it: fixed words, never an error's text.
CAUSE_ENDING = "a program's end is not proved"
CAUSE_SETTLE = "a renewal, hold or seat is not settled"
CAUSE_RUNNING = "a service or server is not proved ended"
CAUSE_CHANGED = "its folder or bound ships changed"
CAUSE_NESTED = "it holds another scratch or filesystem"
CAUSE_UNREADABLE = "its record or folders are unreadable"
CAUSE_PARTIAL = "it was not removed whole"
CAUSES = (CAUSE_ENDING, CAUSE_SETTLE, CAUSE_RUNNING, CAUSE_CHANGED, CAUSE_NESTED, CAUSE_UNREADABLE, CAUSE_PARTIAL)
TOMBSTONE = ".{name}.removing-{token}"
WALK_LIMIT = 500_000  # entries a nested-scratch check reads before it calls the root unproved
RENAME_NOREPLACE = 1


def gone(path: Path) -> bool:
    """Whether nothing stands at ``path``: only a lookup that finds no entry says so, never one that cannot read."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


@contextmanager
def removal_lock(root: Path):
    """One removal of a root at a time, and the dated reason's writer beside it: its foreground teardown, its lease's
    end and ``retain`` take turns, by a flock on the root folder itself, so nothing is ever written to take it. Yields
    whether the root holds a scratch folder; one that cannot be read counts as held, so its record is read and
    refuses. A root gone raises FileNotFoundError."""
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield not gone(root / pool_fence.SCRATCH)
    finally:
        os.close(descriptor)


def _raise(error: OSError):
    raise error


def nested_refusal(root: Path, identity: list[int]) -> str | None:
    """Why the root holds more than its own scratch: another marked scratch or another filesystem under it, read
    without following a link and within WALK_LIMIT entries; None when it holds neither. An unreadable folder raises."""
    seen = 0
    for path, folders, files in os.walk(root, followlinks=False, onerror=_raise):
        seen += len(folders) + len(files)
        if seen > WALK_LIMIT:
            return f"{root} holds more than {WALK_LIMIT} entries; its contents were not proved"
        for name in folders:
            child = Path(path) / name
            if name == pool_fence.SCRATCH and Path(path) != root:
                return f"{child} is another throwaway's scratch inside this one"
            if child.lstat().st_dev != identity[0]:
                return f"{child} is another filesystem inside this throwaway"
    return None


def _rename_noreplace(parent: int, source: str, target: str) -> None:
    """renameat2 with RENAME_NOREPLACE in one folder: nothing at ``target`` is ever replaced."""
    function = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if function is None:
        raise OSError(errno.ENOSYS, "renameat2 is not available here")
    if function(parent, os.fsencode(source), parent, os.fsencode(target), RENAME_NOREPLACE) != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), target)


def _rename_aside(root: Path, identity: list[int]) -> tuple[Path | None, str | None]:
    """The root moved aside to a new tombstone beside it, proved the recorded root by device and inode before and
    after the move; nothing is ever renamed over anything. Returns the tombstone; or None and why the root stays
    (another folder stands at its path, which is left where it is or put back); or None, None when it is gone."""
    tombstone = root.parent / TOMBSTONE.format(name=root.name, token=secrets.token_hex(6))
    parent = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        try:
            found = list(pool_fence._identity(os.stat(root.name, dir_fd=parent, follow_symlinks=False)))
        except FileNotFoundError:
            return None, None
        if found != identity:
            return None, f"{root} is no longer the folder its record names; it was left as it is"
        try:
            _rename_noreplace(parent, root.name, tombstone.name)
        except FileNotFoundError:
            return None, None
        moved = list(pool_fence._identity(os.stat(tombstone.name, dir_fd=parent, follow_symlinks=False)))
        if moved != identity:
            try:
                _rename_noreplace(parent, tombstone.name, root.name)
            except OSError:
                return None, f"{root} was replaced as it was moved; the replacement stays at {tombstone}"
            return None, f"{root} was replaced as it was moved; it was put back"
    finally:
        os.close(parent)
    return tombstone, None


def removal(root: Path, *, wait: float | None = None, identity: list[int] | None = None, token: str | None = None,
            before: Callable[[pool_fence.Scratch], tuple[list[str], str | None]] | None = None) -> Removal:
    """Carry the renewals of every ship the scratch binds, then remove the scratch root, or keep it whole.

    Its owner has ended every program of it first. A root never marked holds no staged pool and is removed as it is.
    A framework cleanup names ``identity`` and ``token``, the root it made and the token of its creation evidence:
    then only that very folder is removed, with that evidence (pool_fence.created); a root with no scratch folder, one
    that cannot be read, another folder at its path (a correctly marked one included, such as a user's project) or a
    record without the evidence is kept. A marked root is removed only as the folder its record names, by device and
    inode, moved aside first to a new tombstone proved the same: a folder put in its place is never removed. One
    removal of a root runs at a time; a root already gone when its turn comes is reported gone.

    The lease's end also passes ``before``, its own proofs read under the same lock after the record (every reason
    the root stays, and the cause), and requires the root to hold no other scratch or filesystem. A root the framework
    made that is left partly removed is logged and named on its creating ship's status line, whoever removed it."""
    root = Path(os.path.abspath(root))
    expect = identity is not None
    if gone(root):
        return Removal([], None, gone_before=True)
    with ExitStack() as stack:
        try:
            locked = stack.enter_context(removal_lock(root))
        except OSError as error:
            if gone(root):
                return Removal([], None, gone_before=True)
            return Removal([], retained_words(root, [f"its removal lock could not be taken ({error.strerror})"]),
                           left=root, cause=CAUSE_UNREADABLE)
        return _removal(root, locked, wait=wait, identity=identity, token=token, expect=expect, before=before)


def _removal(root: Path, locked: bool, *, wait, identity, token, expect: bool, before) -> Removal:
    if gone(root):
        return Removal([], None, gone_before=True)
    if not locked:
        if expect:
            return Removal([], retained_words(root, ["its scratch folder is gone, so it is not proved the root made"]),
                           left=root, cause=CAUSE_CHANGED)
        return _plain(root)
    try:
        scratch = pool_fence._read(root)
    except ShipError as error:
        return Removal([], retained_words(root, [str(error)]), left=root, cause=CAUSE_UNREADABLE)
    recorded = scratch.data["root"]["identity"]
    if identity is not None and recorded != identity:
        return Removal([], retained_words(root, ["its record names another folder than the one made"]),
                       left=root, cause=CAUSE_CHANGED)
    created = pool_fence.created(scratch)
    if identity is not None and (created is None or (token is not None and created["token"] != token)):
        return Removal([], retained_words(root, ["its record does not prove the framework made this very folder"]),
                       left=root, cause=CAUSE_CHANGED)
    if before is not None:
        reasons, cause = before(scratch)
        if reasons:
            return Removal([], retained_words(root, reasons), left=root, cause=cause)
    lines, reasons, ending = [], [], []
    try:
        folders = bound_folders(root)
    except ShipError as error:
        return Removal(lines, retained_words(root, [str(error)]), left=root, cause=CAUSE_UNREADABLE)
    for folder in folders:
        try:
            ship = shipmod.load(folder)
            settled = settle(ship, wait=wait)
        except (ShipError, OSError) as error:
            reasons.append(f"{folder}: its renewals were not carried ({error})")
            continue
        lines += settled.lines
        reasons += settled.reasons
        ending += settled.ending
    if reasons:
        transient = all(reason in ending for reason in reasons)
        return Removal(lines, retained_words(root, reasons), transient=transient, left=root,
                       cause=CAUSE_ENDING if transient else CAUSE_SETTLE)
    try:
        if before is not None and (nested := nested_refusal(root, recorded)) is not None:
            return Removal(lines, retained_words(root, [nested]), left=root, cause=CAUSE_NESTED)
        target, refused = _rename_aside(root, recorded)
    except OSError as error:
        return Removal(lines, retained_words(root, [f"its identity was not proved ({error.strerror})"]), left=root,
                       cause=CAUSE_UNREADABLE)
    if refused is not None:
        return Removal(lines, retained_words(root, [refused]), left=root, cause=CAUSE_CHANGED)
    if target is None:
        return Removal(lines, None, gone_before=True)
    outcome = _delete(root, target, lines)
    if outcome.cause == CAUSE_PARTIAL and (created := pool_fence.created(scratch)) is not None:
        from . import disposable_lease
        disposable_lease.record_partial(root, created, outcome)
    return outcome


def _delete(root: Path, target: Path, lines: list[str]) -> Removal:
    try:
        shutil.rmtree(target)
    except OSError as error:
        if gone(target):
            return Removal(lines, None)
        return Removal(lines, f"throwaway at {root} not removed whole ({error.strerror}); every renewal was carried; "
                              f"what is left stays at {target}", left=target, cause=CAUSE_PARTIAL)
    return Removal(lines, None)


def _plain(root: Path) -> Removal:
    """A root never marked, removed as it is: it holds no staged pool."""
    return _delete(root, root, [])


def remove(root: Path, *, wait: float | None = None, made: dict | None = None) -> tuple[list[str], str | None]:
    """``removal`` as every foreground teardown takes it: the carry's lines, and None once the root is removed (or
    was already gone), or the words that name the kept root and why. ``made``: the root this cleanup made, its
    identity and creation token (``made_binding``, or kept by the creator); only that folder is then removed."""
    if made is not None and (not isinstance(made.get("token"), str) or not isinstance(made.get("identity"), list)):
        return [], retained_words(Path(os.path.abspath(root)),
                                  ["its cleanup carries no whole binding to the folder made"])
    outcome = removal(root, wait=wait, identity=None if made is None else made["identity"],
                      token=None if made is None else made["token"])
    return outcome.lines, outcome.words


def made_binding(root: Path) -> dict | None:
    """What a framework cleanup carries to its removal, read from the root it has just made and marked: the root's
    identity and its creation token; None for a root whose record does not carry the creation evidence."""
    scratch = pool_fence._read(root)
    created = pool_fence.created(scratch)
    return None if created is None else dict(identity=scratch.data["root"]["identity"], token=created["token"])


HOLD_TEXT = 300  # a retained reason's longest text


def retain(root: Path, reason: str, until: float) -> None:
    """Record why the throwaway's folder is kept, and until when: the lease's end then removes the folder no sooner
    than ``until``, a finite time after now. Its processes still end at the deadline: this delays only the folder.
    A later reason replaces an earlier one."""
    from . import disposable_lease

    if not isinstance(reason, str) or not reason.strip() or len(reason) > HOLD_TEXT or "\n" in reason:
        raise ShipError(f"a retained reason is one line of plain text, at most {HOLD_TEXT} characters")
    now = disposable_lease.clock()
    if not isinstance(until, (int, float)) or isinstance(until, bool) or not math.isfinite(until) or until <= now:
        raise ShipError("a retained reason ends at a finite time after now")
    root = Path(os.path.abspath(root))
    with removal_lock(root) as locked:  # beside the lease's final reading of the reason, never during it
        if not locked:
            raise ShipError(f"{root} holds no disposable scratch; no reason was recorded")
        with pool_fence._locked(root):
            scratch = pool_fence._read(root)
            disposable_lease._lease(scratch)  # a root with no proved lease takes no reason
            scratch.data["retained"] = dict(reason=reason.strip(), until=until, at=now)
            pool_fence._write(scratch)


def held_until(scratch: pool_fence.Scratch) -> tuple[float, str] | None:
    """The recorded retained reason's end and words, when it is whole; None when there is none or it is not whole."""
    hold = scratch.data.get("retained")
    if (not isinstance(hold, dict) or not isinstance(hold.get("reason"), str) or not hold["reason"].strip()
            or not isinstance(hold.get("until"), (int, float)) or isinstance(hold.get("until"), bool)
            or not math.isfinite(hold["until"])):
        return None
    return float(hold["until"]), hold["reason"]
