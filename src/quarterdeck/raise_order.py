"""A ship raised on the captain's order: ``qd raise KIND NAME ... --on-captain-order ORDER``.

The authority is one order, posted by the ship's one captain, directly to the seat that raises, whose whole body is
the typed form ``raise kind=KIND name=NAME seat=SEAT[ life=MINUTES]``. Its subject stays free, for the public page.

Filing (the fact kept): when the captain posts such an order, ``qd post`` writes a sidecar before the drop exists
(``prove``): the drop's id and digest, the captain's launch binding and the proof that the posting process descends
from that launch's pane process (request_queue.own_proof). When the service files the drop it consumes the sidecar
under the captain's admission (``admitting``): it reads the captain's current launch, requires the sidecar's launch to
be that one and its own proof to hold for it (request_queue.proved_own), and only then writes the filing record, once,
never replaced. A drop without a sidecar, a sidecar that does not match, or a launch that has changed files the order
as ordinary mail and keeps no record: the order is then no authority to raise anything.

Use (the historical fact checked): ``filed`` reads the order from this ship's own store by its full id, refuses an
imported message, and requires the filing record to name that id, the message's digest as it stands now, and its
sender, the ship's one captain. It does not ask whether the captain is still on that launch or that turn: a valid order
stays valid for its day whatever the captain does next. The raising seat proves its own live launch separately
(raise_desk.prove, by name).

Claim: the first use of an order, within a day of its posting and while it is open, claims it exclusively
(``claim``), binding the order, its digest, the proposal's digest, the kind, name, seat and life. Later runs resume only
that exact proposal; another proposal, name, kind, seat or life under the same order is refused, whatever a crash left.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re

from .ship import ShipError

SWITCH = "--on-captain-order"
BY = "the captain's order"
KINDS = ("test", "design-forum", "shuttle")
FORM = re.compile(r"raise kind=(test|design-forum|shuttle) name=([a-z0-9][a-z0-9-]{0,62}) "
                  r"seat=([A-Za-z0-9._-]{1,64})(?: life=([1-9][0-9]{0,2}))?")
LIFE = (1, 480)  # minutes: the disposable lease's bounds (disposable_lease.MIN_LIFE .. MAX_LIFE)
WITHIN = timedelta(hours=24)
FOLDER = "raise-orders"
VERSION = 1
EXCLUDED_ROLES = ("hand", "desk")


@dataclass(frozen=True)
class Form:
    kind: str
    name: str
    seat: str
    life: int | None


def parse(body) -> Form | None:
    """The typed form, when it is the whole body; else None. A test needs a life within the lease's bounds; a forum
    or a shuttle takes none."""
    if not isinstance(body, str):
        return None
    found = FORM.fullmatch(body.strip())
    if found is None:
        return None
    kind, name, seat, life = found.group(1), found.group(2), found.group(3), found.group(4)
    minutes = int(life) if life is not None else None
    if kind == "test" and (minutes is None or not LIFE[0] <= minutes <= LIFE[1]):
        return None
    if kind != "test" and minutes is not None:
        return None
    return Form(kind, name, seat, minutes)


def _folder(runtime: Path, part: str) -> Path:
    return Path(runtime) / FOLDER / part


def captain(ship) -> str:
    """The ship's one captain, a crew seat; else refused."""
    names = sorted(name for name, spec in ship.seats.items() if spec.role == "captain")
    if len(names) != 1:
        raise ShipError(f"{ship.folder.name} declares {len(names)} captains; a raise on the captain's order needs one")
    return names[0]


def eligible(ship, seat: str) -> None:
    """A crew seat the order may name: declared, not a hand, not the desk, in no human or office session, and jailed
    on none of its pools. The jail is read from the seat's own sandbox setting (Ship.jailed: ``sandbox = true``, or a
    local endpoint pool where the ship says nothing), on every pool it declares, whatever its role: a seat that runs
    in a sandbox runs a model the ship trusts less, and is never named to raise."""
    spec = ship.seats.get(seat)
    if spec is None:
        raise ShipError(f"{seat} is not a declared seat of {ship.folder.name}")
    session = ship.sessions.get(spec.session)
    if spec.role in EXCLUDED_ROLES or session is None or session.human or spec.session == "office":
        raise ShipError(f"{seat} may not raise a ship on the captain's order (a hand, the desk and the office do not)")
    if jailed := [pool for pool in spec.pools if ship.jailed(spec.for_pool(pool), ship.pool(pool))]:
        raise ShipError(f"{seat} may not raise a ship on the captain's order: it runs in a sandbox on pool {jailed[0]} "
                        "(sandbox = true, or a local endpoint pool), and a sandboxed seat never raises, whatever its "
                        "role")


def _digest(message) -> str:
    from . import delivery_hold
    return delivery_hold.digest(message)


def _write_once(path: Path, value: dict) -> bool:
    """Publish a complete record at ``path`` once: False when one is already there, which is never replaced."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(json.dumps(value, sort_keys=True, indent=2) + "\n")
        try:
            os.link(staged, path)
        except FileExistsError:
            return False
        return True
    finally:
        staged.unlink(missing_ok=True)


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, ValueError):
        raise ShipError(f"unreadable raise-order record {path}; retain it for inspection; nothing raised") from None
    if not isinstance(data, dict) or data.get("format") != VERSION:
        raise ShipError(f"unreadable raise-order record {path}; retain it for inspection; nothing raised")
    return data


# -- filing ---------------------------------------------------------------------------------------------------------

def prove(ship, message) -> Path | None:
    """In qd post, before the drop exists: the captain's own proof for a raise order, as a sidecar. Nothing for any
    other post; a failure writes nothing, and the ordinary post still goes out (it then carries no authority)."""
    from . import request_queue
    from .seat import Seat
    target = None
    try:
        if message.kind != "order" or parse(message.body) is None or message.sender != captain(ship):
            return None
        if parse(message.body).seat != message.to:
            return None
        seat = Seat(ship, ship.seat(message.sender), None)
        origin = request_queue.launch_binding(seat)
        own = request_queue.own_proof(seat.name, origin)
        from . import delivery_hold
        data = dict(format=VERSION, order=message.id, digest=_digest(message), seat=seat.name, launch=origin,
                    own=own, boot=delivery_hold.boot())
        target = _folder(ship.runtime, "pending") / f"{message.id}.json"
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        from . import durable
        durable.replace_file(target, json.dumps(data, sort_keys=True) + "\n")
        target.chmod(0o600)
        return target
    except Exception:
        if target is not None:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
        return None


def admitting(runtime: Path, message) -> None:
    """At filing, under the sender's admission, after publication: consume this drop's sidecar and, only when it is
    the captain's and holds for the captain's current launch, keep the filing record once."""
    target = _folder(runtime, "pending") / f"{message.id}.json"
    try:
        proof = json.loads(target.read_text())
    except (OSError, UnicodeError, ValueError):
        return
    finally:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        from . import request_queue
        from . import ship as ships
        from .seat import Seat
        ship = ships.load(Path(runtime).parent)
        form = parse(message.body)
        if (not isinstance(proof, dict) or proof.get("format") != VERSION or message.kind != "order" or form is None
                or form.seat != message.to or proof.get("order") != message.id
                or proof.get("digest") != _digest(message) or proof.get("seat") != message.sender
                or message.sender != captain(ship)):
            return
        seat = Seat(ship, ship.seat(message.sender), None)
        origin = request_queue.launch_binding(seat)
        if origin is None or proof.get("launch") != origin:
            return
        if not request_queue.proved_own(seat.name, dict(caller=seat.name, own=proof.get("own"), origin=origin),
                                        origin):
            return
        _write_once(_folder(runtime, "filed") / f"{message.id}.json",
                    dict(format=VERSION, order=message.id, digest=proof["digest"], seat=seat.name, launch=origin,
                         own=proof["own"], filed_at=datetime.now(timezone.utc).isoformat(timespec="seconds")))
    except Exception:
        return  # the order stays ordinary mail, with no filing record and so no authority


# -- use ------------------------------------------------------------------------------------------------------------

def filed(ship, order_id: str):
    """(message, form, filing record) for the order this full id names in this ship's own store, as filed by the
    captain; else refused. The historical fact only: the captain's later launches and turns do not matter."""
    from . import fleet_post, post
    if not isinstance(order_id, str) or order_id.count("-") < 4:
        raise ShipError(f"{SWITCH} names an order by its full id; nothing raised")
    try:
        message = post.Store(ship.runtime).get(order_id)
    except ShipError:
        raise ShipError(f"no order {order_id} on {ship.folder.name}; nothing raised") from None
    if message.id != order_id or message.kind != "order":
        raise ShipError(f"{order_id} is not the full id of an order; nothing raised")
    if fleet_post.provenance(ship.runtime, order_id) is not None:
        raise ShipError(f"{order_id} came from another ship; only an order filed here is authority; nothing raised")
    form = parse(message.body)
    if form is None:
        raise ShipError(f"{order_id} is not, whole: raise kind=<kind> name=<name> seat=<seat>[ life=<minutes>]; "
                        "nothing raised")
    if message.sender != captain(ship) or message.to != form.seat:
        raise ShipError(f"{order_id} is not the captain's order addressed to the seat it names; nothing raised")
    record = _read(_folder(ship.runtime, "filed") / f"{order_id}.json")
    if (record is None or record.get("order") != order_id or record.get("digest") != _digest(message)
            or record.get("seat") != message.sender):
        raise ShipError(f"{order_id} has no filing record proving the captain posted it; nothing raised")
    launch = record.get("launch")
    if not (isinstance(launch, dict) and type(launch.get("pid")) is int and launch.get("start")):
        raise ShipError(f"{order_id}'s filing record names no launch; nothing raised")
    return message, form, record


def _at(message) -> datetime:
    at = message.at
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def claim(ship, message, form: Form, record: dict, proposal: str, proof) -> tuple[Path, bool]:
    """The order's one claim for this exact raise: (path, resumed). The first claim needs the order open and posted
    within a day; a claim already there is resumed only when it binds the same order, digest, proposal, kind, name,
    seat and life, and refused otherwise."""
    from . import post
    path = _folder(ship.runtime, "claims") / f"{message.id}.json"
    binding = dict(order=message.id, digest=record["digest"], proposal=proposal, kind=form.kind, name=form.name,
                   seat=form.seat, life=form.life)
    existing = _read(path)
    if existing is None:
        if not post.Store(ship.runtime).is_open(message):
            raise ShipError(f"{message.id} is closed; a closed order raises nothing")
        if not timedelta(0) <= datetime.now(timezone.utc) - _at(message) <= WITHIN:
            raise ShipError(f"{message.id} was not posted within the last day; it is spent unclaimed")
        value = dict(format=VERSION, **binding, raiser=proof.desk, launch=dict(pane=proof.pane, pid=proof.pid,
                                                                                 start=proof.start),
                     at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if _write_once(path, value):
            return path, False
        existing = _read(path)
    if existing is None or {key: existing.get(key) for key in binding} != binding:
        raise ShipError(f"{message.id} is already claimed for another raise; one order raises one ship; "
                        "nothing raised")
    return path, True


def record_root(path: Path, root: dict) -> None:
    """A test's root, bound to its claim once it is made: its path, identity and creation token. Written once."""
    _write_once(path.with_name(path.stem + ".root.json"), dict(format=VERSION, **root))


def claimed_root(path: Path) -> dict | None:
    return _read(path.with_name(path.stem + ".root.json"))


def claimed_for(ship, proposal: str, seat: str, name: str) -> bool:
    """Whether a claim of a captain's order on ``ship`` binds this proposal, raised by ``seat`` under ``name``."""
    folder = _folder(ship.runtime, "claims")
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        if path.name.endswith(".root.json"):
            continue
        try:
            data = _read(path)
        except ShipError:
            continue
        if data and data.get("proposal") == proposal and data.get("seat") == seat and data.get("name") == name:
            return True
    return False
