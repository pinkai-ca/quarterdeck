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

Otherwise nothing is removed: the result names the exact scratch root and why it stays, and the caller fails visibly
with those words, in the drill's result, the daily check's report, and qd's exit and message. Nothing here ends a
program, writes a launch record or removes a home or hold by itself; the carry and settle_held do what they do.
A ship with no scratch record is ordinary, and nothing here is asked of it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import os
import shutil
from pathlib import Path

from . import credential, pool_fence, ship as shipmod
from .ship import SeatSpec, Session, Ship, ShipError


@dataclass(frozen=True)
class Settled:
    """One ship's carry: its proofs, and every reason its scratch must stay (none when it may go)."""

    lines: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def clear(self) -> bool:
        return not self.reasons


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
    for name in kept:
        reasons.append(f"{name}: its renewal was not carried; its home {ship.runtime / 'seats' / name} is kept")
    return Settled(lines, reasons + _held_reasons(ship, names, kept))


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


def remove(root: Path, *, wait: float | None = None) -> tuple[list[str], str | None]:
    """Carry the renewals of every ship the scratch binds, then remove the scratch root, or keep it whole.

    Its owner has ended every program of it first. A root never marked holds no staged pool and is removed as it is.
    Returns the carry's lines, and None once the root is removed, or the words that name the kept root and why."""
    lines, reasons = [], []
    try:
        folders = bound_folders(root)
    except ShipError as error:
        return lines, retained_words(root, [str(error)])
    for folder in folders:
        try:
            ship = shipmod.load(folder)
            settled = settle(ship, wait=wait)
        except (ShipError, OSError) as error:
            reasons.append(f"{folder}: its renewals were not carried ({error})")
            continue
        lines += settled.lines
        reasons += settled.reasons
    if reasons:
        return lines, retained_words(root, reasons)
    try:
        shutil.rmtree(root)
    except OSError as error:
        return lines, f"throwaway at {root} not removed whole ({error}); every renewal was carried; what is left stays"
    return lines, None
