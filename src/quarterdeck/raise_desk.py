"""A ship raised by its tender's desk on the operator's word: ``qd raise KIND NAME ... --on-operator-word``.

Only a kind registered in the installed code for reviews (raise_ship.REVIEW_KINDS), or a shuttle on the route its
tender's desk proposes (raise_ship.TENDED_WORD_KINDS, raise_design.routes_to_tender), takes the switch, and only from
the tender's one desk (raise_design.owner_for), never with ``--approve`` or ``--accept``. The office's shuttle route
and every other kind keep the person's yes. The switch is the desk's attestation that the operator told it to raise
this ship; code cannot check his words, so the desk's card and the ship's orders say
what counts as his word. What code checks is that the desk acted: QD_SEAT and QD_SHIP only name the route a caller
claims, and the proof is live. This process must descend from the desk's recorded launch, by its pid and its recorded
start time; exactly one recorded launch in the project may match this ancestry, and it must be that desk's; the launch
must still own its live pane on the tender's own tmux server, read through qd's socket for that ship, never TMUX. A
process spawned under the desk's launch, such as a subagent, a hook or a background task, therefore acts as the desk:
the proof is of the launch, not of which part of it typed the command.

The decision is a file of its own, ``<digest>.desk-<n>.json`` beside the request, never an ``answer-*`` record: the
person's route never reads it, and the desk's route never reads a person's answer. It binds the proposal's digest (and
through it the target, declaration, tender, commissioner and pins), the qualified desk, the proved launch and pane, this
process and its ancestry, and the UTC time; never the operator's words. It is written only after the proposal, the
pools, the commissioner and the tender's bound pins are checked, between two proofs that must agree; a change between
them publishes nothing. It is reused only to resume the same digest whose ship folder already exists and matches; a
fresh raise under an old digest takes a new decision on a new proof. The proof is read once more before any seat starts.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from . import ship as ships, trusted_files
from .ship import ShipError

SWITCH = "--on-operator-word"
BY = "the desk on the operator's word"


@dataclass(frozen=True)
class Proof:
    """What the live check found: the desk's launch, its pane, and this process with its ancestry."""
    desk: str  # qualified, seat@tender
    pane: str
    pid: int
    start: str
    process: tuple[int, str]
    ancestry: tuple[tuple[int, str, int], ...]

    @property
    def launch(self) -> tuple[str, int, str]:
        return self.pane, self.pid, self.start


def refuse_switch(args, registered: frozenset[str], tended: frozenset[str] = frozenset(), *,
                  routed: bool = False) -> None:
    """The narrow switch: a registered review kind, or a ``tended`` kind on its tender-owned route (``routed``), from a
    seat, never beside a person's answer."""
    if args.kind in tended and not routed:
        raise ShipError(f"{SWITCH} takes a {args.kind} only when its tender's desk proposes it, with --ship naming its "
                        f"own ship; the office's {args.kind} keeps the yes from the person's own terminal; "
                        "no ship was raised")
    if args.kind not in registered | tended:
        also = "".join(f" and a {kind} its tender's desk proposes" for kind in sorted(tended))
        raise ShipError(f"{SWITCH} is for the kinds registered for reviews ({', '.join(sorted(registered))}){also}; "
                        f"{args.kind} keeps the yes from the person's own terminal; no ship was raised")
    if args.approve is not None or args.accept is not None:
        raise ShipError(f"{SWITCH} is the desk's own decision; it never goes with --approve or --accept, which are "
                        "the person's answer; no ship was raised")
    if not os.environ.get("QD_SEAT"):
        raise ShipError(f"{SWITCH} is taken only from the tender's desk (QD_SEAT is absent); the person answers in "
                        "their own shell with --approve and --accept; no ship was raised")


def _refused(why: str) -> ShipError:
    return ShipError(f"the desk's raise on the operator's word was refused: {why}; no decision recorded, no ship started")


def _launch(tender: ships.Ship, desk: str) -> tuple[dict, bytes]:
    from .seat import LaunchUnreadable, parse_launch
    path = trusted_files.path(tender.runtime, desk, trusted_files.LAUNCH)
    try:
        raw = path.read_bytes()
        data = parse_launch(raw.decode(), desk)
    except FileNotFoundError:
        raise _refused(f"{desk} has no recorded launch in {tender.folder.name}") from None
    except (OSError, UnicodeError, LaunchUnreadable) as error:
        raise _refused(f"{desk}'s launch record cannot be read ({type(error).__name__})") from None
    start = data.get("start")
    if not (isinstance(start, str) and start.isascii() and start.isdecimal()) or data["pid"] <= 0:
        raise _refused(f"{desk}'s launch record has no readable start time, so its process cannot be proved")
    return data, raw


def server(tender: ships.Ship):
    """The tender's own tmux server, by qd's socket for that ship under its runtime: never TMUX, never a default."""
    from .tmux import Tmux, ship_socket
    return Tmux(str(ship_socket(tender)), ship=True, name=tender.name)


def _pane(tender: ships.Ship, pane: str):
    """The launch's pane on the tender's own server, or None where that server or pane cannot be read."""
    from .tmux import TmuxError
    try:
        own = server(tender)
        if not Path(own.socket).exists():
            return None
        return own.pane(pane)
    except (TmuxError, ShipError, OSError):
        return None


def prove(tender: ships.Ship, desk: str, project: Path) -> Proof:
    """This process acts under the tender's one desk's current launch, which still owns its live pane; else refused."""
    from .raise_ship import launch_inventory, process_ancestry
    launch, raw = _launch(tender, desk)
    pid, start, pane_id = launch["pid"], launch["start"], launch["pane"]
    try:
        before = process_ancestry(os.getpid())
        inventory = launch_inventory(project)
        after = process_ancestry(os.getpid())
    except ShipError as error:
        raise _refused(str(error)) from None
    if before != after:
        raise _refused("this process's ancestry changed while it was read")
    identities = {(ancestor, begun) for ancestor, begun, _ in after}
    pids = {ancestor for ancestor, _, _ in after}
    own = trusted_files.path(tender.runtime, desk, trusted_files.LAUNCH).resolve()
    matches = [(recorded, begun, path) for recorded, begun, path in inventory
               if (begun is not None and (recorded, begun) in identities) or (begun is None and recorded in pids)]
    if any(begun is None for _, begun, _ in matches):
        raise _refused("a recorded launch without a readable start time has a pid in this process's ancestry")
    if len(matches) > 1:
        raise _refused(f"{len(matches)} recorded launches match this process's ancestry; ambiguity is never resolved")
    if not matches or matches[0][2].resolve() != own or matches[0][:2] != (pid, start):
        raise _refused(f"this process does not descend from {desk}'s recorded launch in {tender.folder.name}")
    pane = _pane(tender, pane_id)
    if pane is None or pane.pid != pid or pane.dead:
        raise _refused(f"{desk}'s launch no longer owns a live pane on {tender.folder.name}'s own tmux server")
    try:
        unchanged = trusted_files.path(tender.runtime, desk, trusted_files.LAUNCH).read_bytes() == raw
    except OSError:
        unchanged = False
    if not unchanged:
        raise _refused(f"{desk}'s launch record changed while it was proved")
    return Proof(f"{desk}@{tender.folder.name}", pane_id, pid, start, after[0][:2], after)


def recheck(tender: ships.Ship, desk: str, project: Path, proof: Proof) -> Proof:
    """The same launch, still live and still this process's, or refused: read again at each point authority is used."""
    again = prove(tender, desk, project)
    if (again.desk, again.launch, again.process) != (proof.desk, proof.launch, proof.process):
        raise _refused(f"{desk}'s launch changed since it was proved")
    return again


def _record(draft, proof: Proof) -> dict:
    return {"format": 1, "digest": draft.digest, "decision": "raise", "by": "desk", "basis": "the operator's word",
            "desk": proof.desk, "launch": {"pane": proof.pane, "pid": proof.pid, "start": proof.start},
            "process": {"pid": proof.process[0], "start": proof.process[1]},
            "ancestry": [list(entry) for entry in proof.ancestry],
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def readable(path: Path, draft) -> dict:
    try:
        saved = json.loads(path.read_text())
    except (OSError, UnicodeError, ValueError):
        saved = None
    if not (isinstance(saved, dict) and saved.get("format") == 1 and saved.get("digest") == draft.digest
            and saved.get("decision") == "raise" and saved.get("by") == "desk"):
        raise ShipError(f"unreadable desk decision {path}; retain it for inspection; no ship started")
    return saved


def decide(tender: ships.Ship, desk: str, draft, records: Path, *, resumes: bool) -> tuple[Path, Proof, bool]:
    """The desk's decision for this exact proposal, under the name's lock: (record, proof, reused).

    ``resumes``: the proposal's ship folder exists and matches it file for file. Only then is an earlier decision for
    this digest reused; otherwise a new one is written on this proof."""
    from . import raise_design
    project = tender.folder.parent.parent
    proof = prove(tender, desk, project)
    raise_design.verify_bound_pins(tender, draft.pins)
    earlier = sorted(records.glob(f"{draft.digest}.desk-*.json"))
    if resumes and earlier:
        readable(earlier[-1], draft)
        return earlier[-1], proof, True
    path = records / f"{draft.digest}.desk-{len(earlier) + 1:08d}.json"
    staged = path.with_name(path.name + f".{os.getpid()}.tmp")
    text = json.dumps(_record(draft, proof), sort_keys=True, indent=2) + "\n"
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w") as stream:  # written as every raise record is (raise_ship.write_once)
            stream.write(text)
        recheck(tender, desk, project, proof)  # the second read around the write: a change publishes nothing
        os.link(staged, path)  # never replaces a decision already there
    finally:
        staged.unlink(missing_ok=True)
    return path, proof, False
