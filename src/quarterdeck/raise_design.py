"""The tender-owned raise: the design forum's, and a shuttle's proposed by its tender's desk.

``qd raise design-forum NAME --tended-by TENDER --commissioner SEAT@TENDER`` is a raise kind whose proposal belongs
to a ship under ``ships/`` rather than to the project's office. ``qd raise shuttle NAME --tended-by TENDER`` takes the
same path when the ship that asks is a crew ship, not the office: from a seat of a crew ship (QD_SHIP), or from the
person's shell with ``--ship`` naming one. The office's own shuttle raise is unchanged (raise_ship.office_for). The
tender is found by the canonical fleet path (fleet.tender_for) and must declare exactly one desk, in a human session:
only that desk proposes from a seat, and the person answers in their own shell under raise_ship's unchanged consent
check. The tender's runtime keeps the request and answer records, and its desk is told of the start, as the office's
is for the other kinds. The design forum is registered for reviews (raise_ship.REVIEW_KINDS), so the tender's desk may
instead raise it on the operator's word (raise_desk); a shuttle is not, and always keeps the person's yes.

The proposal binds, beside every file: the tender, the commissioner (the design forum's lead checks it and a
shuttle's captain takes missions from it besides the operator's; a shuttle's is optional), and the name, file name and
SHA-256 of each executable the tender pins for a program these seats run. Its pools come from the tender's
declaration and must be subscriptions or local endpoints; a pool paid by key is refused. A program the tender runs
unpinned runs unpinned here; no pin is ever taken from PATH. Before the first start, each named pin is staged by
ship.stage_program_pin from the tender's verified copy and verified again; a pin that cannot be staged starts
nothing and says why, and the same command retries once it is restored. The design forum keeps its own packet
workspace; a shuttle takes ``--workspace``, by default the project folder, as the office's shuttle does.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from . import fleet, setup, ship as ships
from .ship import ShipError

KIND = "design-forum"
SHUTTLE = "shuttle"
GITIGNORE = "runtime/\nwork/packets/\n"
PLACEHOLDER = "REPLACE_"


def routes_to_tender(args: argparse.Namespace) -> bool:
    """Whether this raise is tender-owned: the design forum always; a shuttle when the ship that asks is no office.

    The asking ship is the caller's own (QD_SHIP) from a seat, else the one ``--ship`` names. A person's shell without
    ``--ship``, an office, and a declaration that cannot be read keep the office's route, which names its own refusal."""
    if args.kind == KIND:
        return True
    if args.kind != SHUTTLE:
        return False
    origin = os.environ.get("QD_SHIP") if os.environ.get("QD_SEAT") else args.ship
    if not origin:
        return False
    try:
        return ships.load(Path(origin).expanduser().resolve()).kind != "office"
    except (ShipError, OSError, ValueError):
        return False


def owned(kind: str, owner: ships.Ship) -> bool:
    """Whether a proposal for ``kind`` owned by ``owner`` takes the tender-owned path (as routes_to_tender chose)."""
    return kind == KIND or (kind == SHUTTLE and owner.kind != "office")


def owner_for(args: argparse.Namespace, operations: setup.Operations) -> tuple[ships.Ship, bool]:
    """The tender that owns this proposal, and whether the person (not its desk) is asking."""
    kind = args.kind
    if args.untended or not args.tended_by:
        raise ShipError(f"{kind} needs --tended-by NAME: its tender owns the proposal; no ship was raised")
    if args.workspace and kind == KIND:
        raise ShipError(f"{KIND} keeps its own packet workspace; --workspace is refused")
    caller = os.environ.get("QD_SEAT")
    if caller:
        origin = os.environ.get("QD_SHIP")
        if not origin:
            raise ShipError(f"a seat proposes a {kind} only as the desk of its tender, with QD_SHIP set")
        folder = Path(origin).expanduser().resolve()
        if not args.ship:
            raise ShipError(f"the desk proposes a {kind} only with --ship naming its own ship, the tender")
        if Path(args.ship).expanduser().resolve() != folder:
            raise ShipError(f"the desk proposes a {kind} only for its own ship; --ship names another")
    elif args.ship:
        folder = Path(args.ship).expanduser().resolve()
    else:
        folder = fleet.address_folder(operations.project_folder(), args.tended_by)
    if folder.parent.name != "ships" or folder.name != args.tended_by:
        raise ShipError(f"--tended-by {args.tended_by} must name the ship that proposes; "
                        f"{folder} is not ships/{args.tended_by}")
    proposed = folder.parent / args.name
    tender = fleet.tender_for(proposed, args.tended_by)  # the canonical declaration, proved before anything is written
    tender = ships.load(tender.folder)
    desk = only_desk(tender, kind)
    if caller and caller != desk:
        raise ShipError(f"only {desk}, the desk of {tender.folder.name}, proposes a {kind} from a seat; {caller} cannot")
    return tender, not bool(caller)


def only_desk(tender: ships.Ship, kind: str = KIND) -> str:
    """The tender's one desk, which must sit in a human session; else a refusal naming what was found."""
    desks = sorted(name for name, spec in tender.seats.items() if spec.role == "desk")
    if len(desks) != 1:
        raise ShipError(f"{tender.folder.name} declares {len(desks)} desks; a {kind} needs a tender with exactly one desk")
    session = tender.sessions.get(tender.seat(desks[0]).session)
    if session is None or not session.human:
        raise ShipError(f"{tender.folder.name}'s desk {desks[0]} is not in a human session; "
                        f"a {kind} needs a tender whose desk the person types into")
    return desks[0]


def commissioner(value: str | None, tender: ships.Ship, kind: str = KIND) -> str | None:
    """The qualified seat of the tender that commissions this ship, by the tender's fleet address.

    The design forum needs one: it alone commissions the forum. A shuttle's is optional: its captain then takes
    missions from it as well as from the operator, and without one from the operator alone (None)."""
    from .fleet_post import address
    fleet_address = tender.folder.name  # the canonical address, whatever display name the declaration gives
    if not value and kind != KIND:
        return None
    if not value:
        raise ShipError(f"{KIND} needs --commissioner SEAT@{fleet_address}: the one seat whose orders it takes")
    try:
        seat, ship_name = address(value, None)
    except ShipError:
        seat = ship_name = None
    if ship_name != fleet_address or seat not in tender.seats:
        raise ShipError(f"--commissioner must name a declared seat of {fleet_address} as SEAT@{fleet_address}; "
                        f"{value!r} is not one")
    return f"{seat}@{ship_name}"


def eligible_pools(tender: ships.Ship, chosen: dict[str, str], kind: str = KIND) -> None:
    """Every enrolled tender pool is a subscription or a local endpoint, never one paid by key."""
    for alias, name in sorted(chosen.items()):
        pool = tender.pools[name]
        local = pool.kind == "endpoint" and pool.provider == "local" and not pool.paid_by_key
        if not (pool.kind == "subscription" or local):
            raise ShipError(f"{tender.name} pool {name} (for {alias}) is a {pool.kind} pool"
                            f"{' paid by key' if pool.paid_by_key else ''}; a {kind} takes subscriptions "
                            "and local endpoints only")


def pins(tender: ships.Ship, harnesses: set[str]) -> tuple[tuple[str, str, str], ...]:
    """The tender's pins as program, entry path below runtime/programs and SHA-256."""
    return tuple(sorted((name, pin.program_path, pin.sha256) for name, pin in tender.program_pins.items()
                        if name in harnesses))


def declare(text: str, args: argparse.Namespace, tender: ships.Ship, template: dict) -> tuple[str, str | None, tuple]:
    """A tender-owned declaration's own lines: its commissioner, where it has one, and the tender's pins."""
    named = commissioner(args.commissioner, tender, args.kind)
    if named is not None:
        text = ships.edit(text, "ship", "commissioner", named)
    chosen = {alias: args_pool(args).get(alias, alias) for alias in template.get("pools", {})}
    eligible_pools(tender, chosen, args.kind)
    harnesses = {seat.get("harness") for seat in template.get("seats", {}).values()}
    selected = pins(tender, harnesses)
    for program, filename, digest in selected:
        text = ships.edit(text, f"programs.{program}", "path", f"runtime/programs/{filename}")
        text = ships.edit(text, f"programs.{program}", "sha256", digest)
    return text, named, selected


def args_pool(args: argparse.Namespace) -> dict[str, str]:
    from .raise_ship import assignments
    return assignments(args.pool, "pool")


def verify_bound_pins(tender: ships.Ship, selected: tuple) -> None:
    """Each pin the proposal binds is still the tender's, and the tender's copy verifies: checked before a desk's
    decision is recorded, so a decision is never written for a pin that could not start."""
    for program, filename, digest in selected:
        origin = tender.program_pins.get(program)
        if origin is None or (origin.program_path, origin.sha256) != (filename, digest):
            raise ShipError(f"{program}: the pin bound by the proposal is no longer the tender's; no decision recorded, "
                            "no ship started")
        try:
            origin.verified()
        except ships.ProgramPinError as error:
            raise ShipError(f"{error} No decision recorded, no ship started; the same raise retries once it is "
                            "restored") from None


def stage(tender: ships.Ship, current: ships.Ship, selected: tuple) -> list[str]:
    """Stage and verify each bound pin before the first start: the tender's exact copy, never PATH."""
    lines = []
    for program, filename, digest in selected:
        pin = current.program_pins.get(program)
        origin = tender.program_pins.get(program)
        if (pin is None or origin is None or (pin.program_path, pin.sha256) != (filename, digest)
                or (origin.program_path, origin.sha256) != (filename, digest)):
            raise ShipError(f"{program}: the pin bound by the approved proposal is no longer the tender's; "
                            "no crew started; ask the person again about the new proposal")
        try:
            ships.stage_program_pin(tender, current, program)
            pin.verified()
        except ships.ProgramPinError as error:
            raise ShipError(f"{error} No crew started; the same raise resumes once it is restored") from None
        lines.append(f"{program} pin {filename} staged and verified")
    return lines


def installed_qd(tender: ships.Ship) -> str:
    """The tender's own installed qd for the person's answer, by its absolute path, where one is installed.

    The tender's copy parses this kind; an older qd earlier on the person's PATH may not. Before an install
    there is none, and the answer names ``qd`` as every other kind's does."""
    installed = tender.runtime / "bin" / "qd"
    return str(installed) if installed.is_file() and os.access(installed, os.X_OK) else "qd"


def summary_lines(tender: str | None, named: str | None, selected: tuple, harnesses: set[str]) -> str:
    pinned = {program for program, _, _ in selected}
    lines = [f"Tended by and proposed by: {tender}",
             f"Commissioner: {named}" if named else "Commissioner: none; missions come from the operator alone"]
    lines += [f"Program pin: {program} {filename} sha256 {digest}" for program, filename, digest in selected]
    lines += [f"Unpinned program: {name}, run as its tender runs it" for name in sorted(harnesses - pinned)]
    return "\n".join(lines) + "\n"
