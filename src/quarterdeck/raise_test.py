"""A disposable test ship raised on the captain's order (raise_captain): one seat, untended, ended by its lease.

The proposal is the minimal template (ships/test) with its one pool mapped, by ``--pool seat=SHIP_POOL``, to one of the
issuing ship's subscriptions or local endpoints without a key (raise_design.eligible_pools). The seat's program follows
that pool: the provider's native harness for a subscription, and for a local endpoint the harness layer's own choice
(harness.local_test). The issuing ship's pin for that
program, where it pins one, is bound and staged. The proposal's digest binds the effective declaration, every file,
the mapping, the pins and the life, and the order's claim binds that digest before anything is made.

The seat's program follows the mapped pool; a program other than the one the template's own declaration names needs
its model and effort named (--model tester=... --effort tester=...). The declaration is loaded and validated as any raise's is, and carries its
own runtime ignore from its first commit.

The root is made outside every project, under the memory or temp root, as the daily live copy's is, so the fleet never
finds it (fleet.peers: its parent is never named ``ships``). Its path and its creation token are reserved with the claim
first, written once and read back exactly (``reserve``). A rerun uses that reservation and never another path:

- before the root is marked: an absent reserved folder is made, exclusively, at the reserved path; a folder already
  there is marked with the reserved token only when it is this user's own, private and holds at most the empty scratch
  folder an interrupted mark left; anything else holds. Once marked, the
  root's identity is kept with the claim, written once and read back.
- once marked: the root is only proved, never made again: the same identity, the reserved token, the reserved life,
  an unexpired lease. A root its lease has removed stays removed, and an expired lease is never renewed.
- once staged (its one pool staged and the staged declaration's digest kept with the claim): never staged again; a rerun
  requires every file as proposed and the declaration as staged.
- its copy of qd is installed once into an empty runtime and afterwards only verified against the origin's proved
  commit and package digest, never installed over; an incomplete or mismatched copy holds.

The lease is armed, its timer running, before anything is bound; then a private server, its socket bound in the
scratch, the server started and pinned, before any pane starts (the daily live copy's order, daily_live.invoke). A
startup or pin error this raise handles closes the server it opened and owns, through the creator's own cleanup; a
server whose ownership cannot be proved is left untouched, and its socket is reported for its creator to inspect. A
rerun proves the lease armed again, never extending it, and requires that same server pinned and running. A socket
bound but never pinned holds and is reported the same way: a socket alone proves no owner, so nothing here acts on it,
and the lease's end holds an unpinned server too (disposable_lease.end_servers). At its deadline the lease ends what it
can prove, records a blocker for anything it cannot, and writes its expiry receipt; a root it cannot clear is kept. The
raising seat's launch is proved again just before the copy's own qd up, which runs with no seat in its environment.
Remote control stays off (the template declares none; a disposable seat's link is withheld anyway, remote_test). The
raising seat owns the ship; nothing tends it.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess

from . import raise_design, raise_order, raise_ship, ship as ships, standing
from .ship import ShipError

KIND = "test"
SEAT = "tester"
POOL = "seat"
CREATOR = "captain-raise"
IGNORE = "runtime/\n"
START_TIMEOUT = 300


@dataclass(frozen=True)
class Proposal:
    kind: str
    name: str
    folder: Path  # the ship folder inside the reserved root; set once the reservation is read
    files: dict
    pins: tuple
    pool: str
    life: int
    digest: str


def _pool_table(ship: ships.Ship, name: str) -> dict:
    import tomllib
    from . import keyfile, setup
    pool = dict(tomllib.loads(ship.file.read_text())["pools"][name])
    if "api_key" in pool or getattr(ship.pools[name], "paid_by_key", False):
        raise ShipError(f"{ship.folder.name} pool {name} is paid by key; a test takes subscriptions and local "
                        "endpoints only; no ship was raised")
    if "endpoint" in pool:
        pool["endpoint"] = setup.safe_endpoint(pool["endpoint"])
    for key in ("config_dir", "home"):
        if key in pool:
            pool[key] = str((ship.folder / Path(pool[key]).expanduser()).resolve())
    del keyfile
    return pool


def harness_for(ship: ships.Ship, name: str) -> str:
    """The program the mapped pool runs: its provider's native one for a subscription, the harness layer's choice for a
    local endpoint."""
    from . import harness as harnesses
    from .harness import local_test
    pool = ship.pools[name]
    if pool.kind == "endpoint":
        return local_test.endpoint_program()
    return harnesses.native_for(pool.provider).name


def template_program(declaration: str) -> str:
    """The program the template's own declaration names for its one seat, read before the declaration is edited;
    missing or malformed data, or a program the registry does not know, is refused."""
    import tomllib
    from . import harness as harnesses
    try:
        data = tomllib.loads(declaration)
    except tomllib.TOMLDecodeError:
        raise ShipError("the test template's declaration is not valid TOML; no ship was raised") from None
    seat = (data.get("seats") or {}).get(SEAT) if isinstance(data.get("seats"), dict) else None
    program = seat.get("harness") if isinstance(seat, dict) else None
    if not isinstance(program, str) or program not in harnesses.NAMES:
        raise ShipError(f"the test template names no known program for its seat {SEAT}; no ship was raised")
    return program


def proposal(args, ship: ships.Ship, form) -> Proposal:
    """The exact proposal, without writes: the template, its one pool mapped, the program's pin, the life."""
    if args.workspace or getattr(args, "commissioner", None) or args.tended_by:
        raise ShipError("a test ship takes no --workspace, --commissioner or --tended-by: it keeps its own "
                        "workspace in its root and nothing tends it; no ship was raised")
    selected = raise_ship.assignments(args.pool, "pool")
    if set(selected) != {POOL}:
        raise ShipError(f"a test ship needs exactly one mapping, --pool {POOL}=SHIP_POOL; no ship was raised")
    chosen = selected[POOL]
    if chosen not in ship.pools:
        raise ShipError(f"{chosen} is not a pool of {ship.folder.name}; no ship was raised")
    raise_design.eligible_pools(ship, {POOL: chosen}, KIND)
    models = raise_ship.assignments(args.model, "model")
    efforts = raise_ship.assignments(getattr(args, "effort", []), "effort")
    if set(models) - {SEAT} or set(efforts) - {SEAT}:
        raise ShipError(f"--model and --effort name the test's one seat, {SEAT}; no ship was raised")
    source = standing.project_dir() / "ships" / KIND
    names = ["ship.toml", "orders.md", *(str(p.relative_to(source)) for p in sorted((source / "roles").glob("*.md")))]
    try:
        files = {name: (source / name).read_text() for name in names}
    except (OSError, UnicodeError) as error:
        raise ShipError(f"test template unavailable ({type(error).__name__}); no ship was raised") from None
    template = template_program(files["ship.toml"])  # from the original declaration, before any edit
    text, table = [], ""
    for line in files["ship.toml"].splitlines():
        if match := ships._HEADER.match(line):
            table = match.group(1).strip()
        if not table.startswith("pools."):
            text.append(line)
    text = "\n".join(text) + "\n"
    for key, value in _pool_table(ship, chosen).items():
        text = ships.edit(text, f"pools.{POOL}", key, value)
    harness = harness_for(ship, chosen)
    if harness != template and (SEAT not in models or SEAT not in efforts):
        raise ShipError(f"{chosen} runs {harness}, not the template's {template}: name its model and effort, "
                        f"--model {SEAT}=MODEL --effort {SEAT}=EFFORT; no ship was raised")
    text = ships.edit(text, "ship", "name", form.name)
    text = ships.edit(text, "ship", "operator", ship.operator)
    text = ships.edit(text, "ship", "workspace", "../workspace")
    text = ships.edit(text, f"seats.{SEAT}", "harness", harness)
    for model in models.values():
        text = ships.edit(text, f"seats.{SEAT}", "model", model)
    for effort in efforts.values():
        text = ships.edit(text, f"seats.{SEAT}", "effort", effort)
    selected_pins = raise_design.pins(ship, {harness})
    for program, filename, digest in selected_pins:
        text = ships.edit(text, f"programs.{program}", "path", f"runtime/programs/{filename}")
        text = ships.edit(text, f"programs.{program}", "sha256", digest)
    files["ship.toml"] = text
    files[".gitignore"] = IGNORE  # self-contained from its first commit: its runtime is never tracked
    try:
        effective = ships._from_text(text, ship.folder.parent / form.name)
        ships._validate(effective)  # loads and validates, as raise_ship.proposal does, or nothing is claimed
    except ShipError as error:
        raise ShipError(f"the test ship's declaration is not valid ({error}); no ship was raised") from None
    bound = dict(kind=KIND, name=form.name, files=files, pins=[list(p) for p in selected_pins], pool=chosen,
                 harness=harness, life=form.life)
    digest = hashlib.sha256(json.dumps(bound, sort_keys=True).encode()).hexdigest()
    return Proposal(KIND, form.name, Path(), files, selected_pins, chosen, form.life, digest)


# -- the reserved root -----------------------------------------------------------------------------------------------

def reserve(claim: Path, ship: ships.Ship, draft: Proposal) -> dict:
    """The claim's one root: its path and creation evidence, written once and read back exactly. A rerun reads the
    same reservation and never chooses another path."""
    from . import daily_live, pool_fence
    existing = raise_order.claimed_root(claim)
    if existing is None:
        parent = daily_live.ship_root(None) / f"qd-captain-test-{secrets.token_hex(8)}"
        created = pool_fence.creation(CREATOR, ship.runtime)
        wanted = dict(root=str(parent), folder=str(parent / draft.name), created=created, life=draft.life * 60,
                      proposal=draft.digest)
        raise_order.record_root(claim, wanted)
        existing = raise_order.claimed_root(claim)
        if existing is None or {key: existing.get(key) for key in wanted} != wanted:
            raise ShipError("the test root's reservation did not read back exactly; nothing made")
    if (existing.get("proposal") != draft.digest or not isinstance(existing.get("created"), dict)
            or existing.get("life") != draft.life * 60
            or Path(existing.get("folder", "")).parent != Path(existing.get("root", "/nonexistent"))):
        raise ShipError("the test root's reservation does not bind this proposal; nothing made or started")
    return existing


def _own_private_empty(parent: Path) -> bool:
    """This user's own private folder, holding nothing but a scratch folder a crashed mark may have begun."""
    import stat
    from . import pool_fence
    info = parent.lstat()
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
            and all(child.name == pool_fence.SCRATCH for child in parent.iterdir()))


def _marked_path(claim: Path) -> Path:
    return claim.with_name(claim.stem + ".marked.json")


def _record_once(path: Path, value: dict) -> dict:
    """A record written once and read back exactly, or refused."""
    raise_order._write_once(path, dict(format=raise_order.VERSION, **value))
    found = raise_order._read(path)
    if found != dict(format=raise_order.VERSION, **value):
        raise ShipError(f"{path.name} did not read back exactly; nothing started")
    return found


def allocate(claim: Path, reservation: dict) -> Path:
    """The reserved root: made once, at the reserved path, with the reserved token; afterwards only proved. Returns
    the root. Refused whenever the root cannot be proved to be the one this claim made and marked, and never made again
    once it was marked: a root the lease has since removed stays removed."""
    from . import disposable_lease, pool_fence
    parent, created = Path(reservation["root"]), reservation["created"]
    marked = raise_order._read(_marked_path(claim))
    if marked is None and raise_order._read(_staged_path(claim)) is not None:
        raise ShipError(f"the test root {parent} was staged without its mark recorded; nothing started")
    if marked is None:
        record = parent / pool_fence.SCRATCH / pool_fence.RECORD
        if not os.path.lexists(parent):
            parent.mkdir(mode=0o700)  # exclusive: a folder made meanwhile at this path fails here
        elif not parent.is_dir() or parent.is_symlink():
            raise ShipError(f"the reserved test root {parent} is not a folder; nothing started")
        if not os.path.lexists(record):
            if not _own_private_empty(parent):
                raise ShipError(f"the reserved test root {parent} holds what this raise did not write; nothing started")
            scratch = parent / pool_fence.SCRATCH
            if os.path.lexists(scratch):
                scratch.rmdir()  # an empty scratch folder an interrupted mark left; rmdir refuses one with contents
            pool_fence.mark(parent, life=reservation["life"], created=created)
        info = parent.lstat()
        marked = _record_once(_marked_path(claim), dict(identity=[info.st_dev, info.st_ino]))
    if not os.path.lexists(parent):
        raise ShipError(f"the test root {parent} is gone (its lease ended); it is never made again; nothing started")
    info = parent.lstat()
    if [info.st_dev, info.st_ino] != marked.get("identity") or parent.is_symlink():
        raise ShipError(f"the test root {parent} is not the folder this claim marked; nothing started")
    scratch = pool_fence._read(parent)
    found = pool_fence.created(scratch)
    if found is None or found.get("token") != created.get("token"):
        raise ShipError(f"the test root {parent} was not made by this claim; nothing started")
    if (scratch.data.get("lease") or {}).get("life") != reservation["life"]:
        raise ShipError(f"the test root {parent} records another life; nothing started")
    if disposable_lease.root_refusal(parent) is not None:
        raise ShipError(f"the test root {parent}'s lease has ended; it is never renewed; nothing started")
    return parent


def run(args, ship: ships.Ship, message, form, record, proof, *, operations) -> list[str]:
    from dataclasses import replace
    from . import raise_desk
    project = ship.folder.parent.parent
    draft = proposal(args, ship, form)
    raise_design.verify_bound_pins(ship, draft.pins)
    ships.fence(ship)
    with raise_ship.locked(ship.runtime, f"{KIND}-{form.name}"):
        claim, resumed = raise_order.claim(ship, message, form, record, draft.digest, proof)
        reservation = reserve(claim, ship, draft)
        raise_design.eligible_pools(ship, {POOL: draft.pool}, KIND)  # rechecked on every run, resumes included
        raise_design.verify_bound_pins(ship, draft.pins)
        raise_desk.recheck(ship, form.seat, project, proof)
        parent = allocate(claim, reservation)
        draft = replace(draft, folder=Path(reservation["folder"]))
        (parent / "workspace").mkdir(mode=0o700, exist_ok=True)
        current, lines = declared(claim, parent, draft)
        lines.insert(0, f"test {form.name} on {raise_order.BY} {message.id}: {'resuming' if resumed else 'recorded'} "
                        f"its claim {claim}; root {parent}")
        lines += start(ship, current, draft, parent, claim, lambda: raise_desk.recheck(ship, form.seat, project, proof))
        return lines + [f"owner {proof.desk}; untended; ended by its lease of {form.life} minutes"]


def _staged_path(claim: Path) -> Path:
    return claim.with_name(claim.stem + ".staged.json")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def declared(claim: Path, parent: Path, draft: Proposal) -> tuple[ships.Ship, list[str]]:
    """The ship folder: made or resumed file for file before its pools are staged (raise_ship.declare); once staged,
    every file but the declaration matches the proposal and the declaration matches the staged digest kept once at
    staging. Anything else is refused: nothing is overwritten."""
    from . import pool_fence
    staged = raise_order._read(_staged_path(claim))
    relative = pool_fence._relative(parent, draft.folder)
    bound = (pool_fence._read(parent).data.get("ships") or {}).get(relative)
    if staged is None and bound is None:
        return raise_ship.declare(draft)
    if staged is None or bound is None:
        raise ShipError(f"{draft.folder} is bound to its root without its staged record, or the reverse; nothing "
                        "started")
    folder = draft.folder
    try:
        same = (all((folder / name).read_text() == text for name, text in draft.files.items() if name != "ship.toml")
                and _sha(folder / "ship.toml") == staged.get("sha256"))
    except (OSError, UnicodeError):
        same = False
    if not same:
        raise ShipError(f"{folder} differs from the proposal as staged; nothing is overwritten or started")
    return ships.load(folder), [f"{draft.name} already declared and staged; resuming without edits"]


def installed_copy(ship: ships.Ship, current: ships.Ship) -> str:
    """The copy's own qd: the checkout's for a checkout origin; else the copy installed in its runtime, installed once
    into an empty runtime and afterwards only verified against the origin's proved commit and package digest, never
    installed over. An incomplete or mismatched copy holds."""
    from . import copy_state, daily_live, install
    if ship.code == "checkout":
        return daily_live.installed_qd(ship)
    live = current.runtime / "venv"
    if not os.path.lexists(live):
        return str(install.stage_disposable_copy(ship, current))
    selected = copy_state.select(ship.folder, mode=ship.code, mode_known=True)
    own = copy_state.select(current.folder, mode=ship.code, mode_known=True)  # the disposable's own copy, as selected
    fact = install.installed(current.runtime)
    if (fact is None or fact.get("pending") is not None or own.qd is None
            or Path(own.qd) != live / "bin" / "qd" or selected.qd is None
            or fact.get("commit") != selected.fact.get("commit")
            or fact.get("package_digest") != selected.fact.get("package_digest")
            or copy_state.usable(live, fact) is not None):
        raise ShipError(f"the test ship's installed copy is incomplete or not the origin's proved copy; it is never "
                        f"installed over; nothing started")
    return str(live / "bin" / "qd")


def _pinned_server(entry: dict) -> bool:
    """The bound server, proved running: its one pin names a live process by pid and start, at the bound socket,
    whose socket file is still the one pinned."""
    from . import pool_fence
    from .seat import process_start
    pins = entry.get("servers") or []
    if len(pins) != 1 or pins[0].get("socket") != entry.get("socket"):
        return False
    pin = pins[0]
    try:
        info = Path(pin["socket"]).lstat()
    except OSError:
        return False
    return (process_start(pin.get("pid") or 0) == pin.get("start")
            and list(pool_fence._identity(info)) == pin.get("socket_identity"))


def start(ship: ships.Ship, current: ships.Ship, draft: Proposal, parent: Path, claim: Path, recheck) -> list[str]:
    """Stage its one pool and its pins once, then the daily live copy's order on a first start: private server, socket
    bound, lease armed, server started and pinned, before any pane. A resumed start requires that same server, pinned
    and running; a socket bound but never pinned (an interruption between the bind and the pin) holds. Then the
    raising seat's launch is proved once more and the copy's own qd up runs with no seat in its environment."""
    from . import daily_live, disposable_lease, pool_fence
    lines = []
    relative = pool_fence._relative(parent, current.folder)
    bound = (pool_fence._read(parent).data.get("ships") or {}).get(relative)
    if bound is None:
        pool_fence.stage_copy(parent, current.folder, ship.folder, socket=None)  # only its one selected pool
        _record_once(_staged_path(claim), dict(sha256=_sha(current.folder / "ship.toml")))
        bound = (pool_fence._read(parent).data.get("ships") or {}).get(relative) or {}
    current = ships.load(current.folder)
    ships.fence(current)
    lines += raise_design.stage(ship, current, draft.pins)
    qd = installed_copy(ship, current)
    socket = bound.get("socket")
    if socket is None:
        disposable_lease.admit(current, f"test {draft.name}")  # armed, its timer running, before anything is bound
        tmux = daily_live.open_private(parent)
        socket = tmux.socket
        try:
            pool_fence.bind_socket(parent, current.folder, socket)
            daily_live.start_private(tmux)
            disposable_lease.pin_server(current, tmux)
        except Exception as error:
            try:
                closed = tmux.close()  # the creator's own cleanup, of the server this raise opened and owns
            except Exception:
                closed = False
            left = ("its private server was closed by this raise" if closed else
                    f"its private server is left untouched ({getattr(tmux, 'held', None) or 'ownership unproved'}); "
                    f"its socket {socket} is reported for its creator to inspect")
            raise ShipError(f"the test ship {draft.name}'s start failed ({type(error).__name__}); {left}; nothing "
                            f"more starts on it. At its deadline the lease writes its expiry receipt in {parent}; read "
                            "it for any server it could not end and whether the root was kept") from None
        lines.append(f"{draft.name}: lease armed; private server started and pinned")
    else:
        disposable_lease.require_armed(current, f"test {draft.name}")  # proved armed again, never extended
        if not _pinned_server(bound):
            raise ShipError(f"the test ship {draft.name}'s server was bound but never proved started and pinned (an "
                            "interrupted start). Nothing more starts on it, and nothing here acts on a server a socket "
                            f"alone names: its socket {socket} is reported for its creator to inspect. The lease's end "
                            "holds an unpinned server too (disposable_lease.end_servers); read its expiry receipt in "
                            f"{parent} for what it could not end and whether the root was kept")
        lines.append(f"{draft.name}: its pinned private server is running; resumed on it")
    recheck()
    env = daily_live._child_env(current.folder, str(socket))
    done = subprocess.run([qd, "--ship", str(current.folder), "up"], env=env, capture_output=True, text=True,
                          timeout=START_TIMEOUT)
    if done.returncode != 0:
        raise ShipError(f"the test ship {draft.name} did not start (qd up exited {done.returncode}); its root and "
                        f"lease stand until the lease ends")
    return lines + [f"{draft.name} started; remote control off"]
