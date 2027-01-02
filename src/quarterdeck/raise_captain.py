"""``qd raise KIND NAME ... --on-captain-order ORDER``: a ship raised by a crew seat on its captain's filed order.

The route admits three kinds and no other: a disposable test (raise_test), a registered review forum
(raise_ship.REVIEW_KINDS) and a shuttle, both tended by the issuing ship. Authority is the order alone, as
raise_order proves it: filed here by the captain, whole in its typed form, addressed to the seat that raises, open and
within its day at the first claim. The seat that runs the command must be that seat, proved by its own live launch
(raise_desk.prove by name); QD_SEAT and QD_SHIP only name the route claimed. No person's answer, desk decision,
relayed text or ambient name stands in for either. Every pool the proposal declares must be a subscription or a local
endpoint: a pool paid by use is refused, as on every tender-owned route (raise_design).

A forum or a shuttle then follows the tender-owned path: the proposal and its bound pins, the claim under the name's
lock, the folder declared or resumed file for file, the pins staged, the raiser's launch proved again, the desk told,
and the one start made under a grant naming the raising seat, which the started copy admits only for that claim
(raise_desk.admit_start). A claim is the order's one use: a crash resumes only the same proposal.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import raise_desk, raise_order, raise_ship, setup, ship as ships
from .ship import ShipError


def _refused(why: str) -> ShipError:
    return ShipError(f"the raise on the captain's order was refused: {why}; no ship was raised")


def issuing(args) -> tuple[ships.Ship, str]:
    """The issuing crew ship and the seat that runs the command, as the caller's environment names them."""
    if args.approve is not None or args.accept is not None:
        raise _refused("the captain's order never goes with --approve or --accept, which are the person's answer")
    if getattr(args, "on_operator_word", False):
        raise _refused(f"the captain's order never goes with {raise_desk.SWITCH}")
    seat, origin = os.environ.get("QD_SEAT"), os.environ.get("QD_SHIP")
    if not seat or not origin:
        raise _refused("it is taken only from the seat the order names (QD_SEAT and QD_SHIP are absent)")
    folder = Path(origin).expanduser().resolve()
    if args.ship and Path(args.ship).expanduser().resolve() != folder:
        raise _refused("--ship names another ship than the caller's own")
    ship = ships.load(folder)
    if ship.kind == "office" or folder.parent.name != "ships" or folder.name in ships.TEMPLATES:
        raise _refused("only a crew ship under the project's ships folder issues such an order")
    return ship, seat


def run(args, *, operations: setup.Operations) -> list[str]:
    ship, seat = issuing(args)
    message, form, record = raise_order.filed(ship, args.on_captain_order)
    if (form.kind, form.name, form.seat) != (args.kind, args.name, seat):
        raise _refused(f"the order names {form.kind} {form.name} raised by {form.seat}, not {args.kind} {args.name} "
                       f"raised by {seat}")
    if form.life != getattr(args, "life", None):
        raise _refused("--life must be exactly the life the order names")
    raise_order.eligible(ship, seat)
    project = ship.folder.parent.parent
    proof = raise_desk.prove(ship, seat, project)  # the raiser's own live launch, before anything is written
    if form.kind == raise_ship.raise_captain_kind():
        from . import raise_test
        return raise_test.run(args, ship, message, form, record, proof, operations=operations)
    if form.kind != raise_ship.DESIGN and form.kind != "shuttle":
        raise _refused(f"{form.kind} is not raised on the captain's order")
    if form.kind == raise_ship.DESIGN and form.kind not in raise_ship.REVIEW_KINDS:
        raise _refused(f"{form.kind} is not a registered review kind")
    if args.untended or args.tended_by != ship.folder.name:
        raise _refused(f"a {form.kind} raised on {ship.folder.name}'s captain's order is tended by {ship.folder.name}: "
                       f"--tended-by {ship.folder.name}")
    draft = raise_ship.proposal(args, ship)
    ships.fence(ship)
    records = ship.runtime / "raise" / draft.name
    records.mkdir(parents=True, exist_ok=True)
    with raise_ship.locked(ship.runtime, draft.name):
        raise_ship.write_once(records / f"{draft.digest}.request.json",
                              {"format": 1, "digest": draft.digest, "summary": draft.summary})
        claim, resumed = raise_order.claim(ship, message, form, record, draft.digest, proof)
        raise_desk.recheck(ship, seat, project, proof)
        current, lines = raise_ship.declare(draft)
        lines.insert(0, f"raised on {raise_order.BY} {message.id}: {'resuming' if resumed else 'recorded'} its claim "
                        f"{claim}")
        from . import raise_design
        lines += raise_design.stage(ship, current, draft.pins)
        if not raise_ship.matches(draft):
            raise ShipError(f"{draft.folder} differs from the proposal after staging; no seat started")
        raise_desk.recheck(ship, seat, project, proof)
        told = raise_ship.tell_desk(ship, draft, claim, raiser=proof.desk, order=message.id)
        lines.append(f"the desk is told on {told}; its report on that order clears it from the status line")
        with raise_desk.starting(ship, draft, records, proof) as environment:
            result = operations.up(current, environment=environment)
        return lines + ([result] if isinstance(result, str) else result) + [f"Fleet address: {draft.name}"]
