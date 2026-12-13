"""A crew seat's commands on a ship its own ship tends: routed to that ship's own copy and service.

A seat runs with its own ship's environment: ``QD_SEAT``, ``QD_SHIP`` and its ship's tmux selection. Naming another
ship with ``--ship`` from there is refused by that ship's tmux selection ("run qd for this ship outside another ship's
seat"), and stays refused, unless the named ship is a direct tended ship of the seat's own ship and the relationship
is proved (``fleet.tender_for``). Then, for the verbs below and the seat's role alone, the invoking qd clears the
seat's own environment (its seat name, its ship and its tmux selection), names the target ship and the qualified
actor ``seat@ship`` in ``QD_ACTOR``, and hands the command to the target's own installed copy, as any command on that
ship is handed (``install.handoff``).

Reads run on the target's copy at any version: a copy that predates this protocol ignores ``QD_ACTOR`` and reads as
a person's shell would. An act needs the protocol in both the target's copy (its ``cli.TENDED_ACTOR_HANDOFF``) and
its running service (the protocols its identity file names); otherwise it is refused before anything runs there,
with the sync it needs. The target's copy proves the actor again from its own side, and its service again for each
request, by the tender's declaration: the actor's seat must hold the role the verb needs there. An act is filed only
through the target's service, which records the qualified actor in the request and its log, and never acts on a seat
in a human session. A relationship that a declaration names but that cannot be proved leaves both ships' own
commands as they were; the tender's status names the missing proof (``relation_alerts``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .ship import ShipError

PROTOCOL = 'tended-actor-v1'
ACTOR_ENV = 'QD_ACTOR'
# The source seat's own selection, cleared before the target's copy runs: its seat name, its ship, its tmux server
# and pane, and the default-ship hand-off between copies of one ship.
CLEARED = ('QD_SEAT', 'TMUX', 'TMUX_PANE', 'QD_TMUX_SOCKET', 'QD_DEFAULT_SHIP')

READ_ROLES = frozenset({'captain', 'first-officer', 'engineering', 'worker', 'operations', 'systems', 'security'})
ACT_ROLES = frozenset({'systems'})
READS = ('status', 'watch', 'ledger', 'controls', 'brief')
ACTS = ('restart', 'fresh', 'stop', 'submit', 'press', 'type', 'set-aside', 'set')
# qd set on a tended ship is its live program settings alone (LIVE_SET_KEYS), never a general set: Systems by its role,
# and the desk only on the operator's own word, which the act records (--on-operator-word).
SET_ROLES = frozenset({'systems', 'desk'})
LIVE_SET_KEYS = frozenset({'model', 'effort', 'service_tier'})
VERBS = {**{verb: READ_ROLES for verb in READS}, **{verb: ACT_ROLES for verb in ACTS}, 'set': SET_ROLES}
# The CLI function each verb runs: argparse keeps the function, not the word typed.
RUNS = {'cmd_status': 'status', 'cmd_watch': 'watch', 'cmd_ledger': 'ledger', 'cmd_controls': 'controls',
        'cmd_brief': 'brief', 'cmd_restart': 'restart', 'cmd_fresh': 'fresh', 'cmd_stop': 'stop',
        'cmd_submit': 'submit', 'cmd_press': 'press', 'cmd_type': 'type', 'cmd_set_aside': 'set-aside',
        'cmd_set': 'set'}
# Forms of a permitted verb that write, publish or speak for the seat itself: never through the actor route.
EXCLUDED = (('status', 'public_status', 'its public projection'), ('watch', 'save_screen', 'a saved screen'),
            ('ledger', 'recover', 'ledger recovery'), ('ledger', 'clear_recovery', 'ledger recovery'),
            ('controls', 'harness', 'a program without a ship'), ('restart', 'release', "a seat's own word"),
            ('fresh', 'release', "a seat's own word"), ('restart', 'cancel', 'request cancellation'),
            ('fresh', 'cancel', 'request cancellation'), ('set', 'adopt', 'an adoption'),
            ('set', 'declare', 'a declaration edit'))
# What the service files for each act, by request kind.
KINDS = {'stop': 'stop', 'submit': 'submit', 'press': 'press', 'type': 'type', 'set-aside': 'set-aside',
         'control': 'set'}
SYNC_ROUTE = ("the First Officer syncs a tended ship from a plain environment, with no QD_SEAT, QD_SHIP, TMUX, "
              "TMUX_PANE or QD_TMUX_SOCKET: qd --ship {folder} sync")
RECEIPT = 'tended-read.json'  # a check seat's routed read, in its own check folder

_actor: str | None = None  # this process's qualified actor, taken out of the environment once (admit)


def summary() -> list[str]:
    """The verbs each role may call on a tended ship, as qd prints them in a refusal."""
    acts = [verb for verb in ACTS if verb != 'set']
    return [f"reads ({', '.join(READS)}): {', '.join(sorted(READ_ROLES))}",
            f"acts ({', '.join(acts)}): {', '.join(sorted(ACT_ROLES))}, never on a seat in a human session",
            f"set ({', '.join(sorted(LIVE_SET_KEYS))} of a named seat): systems, or the desk with --on-operator-word, "
            f"never on a seat in a human session"]


def verb_of(args) -> str | None:
    run = getattr(args, 'run', None)
    return RUNS.get(getattr(run, '__name__', ''))


def qualified(caller) -> bool:
    return isinstance(caller, str) and caller.count('@') == 1 and all(caller.split('@'))


def forget() -> None:
    """No actor admitted: each command starts without one (admit sets it for that command alone)."""
    global _actor
    _actor = None


def actor() -> str | None:
    """This process's qualified actor: set only where the target's copy admitted it."""
    return _actor


def caller() -> str | None:
    """Who asks: this ship's own seat, else an admitted qualified actor, else nobody (the operator)."""
    return os.environ.get('QD_SEAT') or _actor


def _declared_tender(folder: Path) -> str | None:
    """The tended ship's own tended_by line, read from its declaration alone; None where it names none."""
    from . import fleet
    try:
        return fleet._read_declaration(folder).tended_by
    except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return None


def _names(folder: Path, name: str, tender: Path) -> bool:
    """Whether a tended_by name in ``folder``'s declaration addresses the folder ``tender``."""
    from . import fleet
    return folder.parent.name == 'ships' and fleet.address_folder(folder.parent.parent, name) == tender


def relation(target: Path, tender: Path):
    """The proved tender's declaration for ``target`` when it names ``tender``; None when it names another ship or
    none; ShipError naming the missing proof when it names ``tender`` and the relationship cannot be proved."""
    from . import fleet
    name = _declared_tender(target)
    if name is None or not _names(target, name, tender):
        return None
    proved = fleet.tender_for(target, name)
    if proved.folder != tender:
        raise ShipError(f'{target.name} names {name}, which is not {tender}')
    return proved


def _role(ship, seat: str) -> str | None:
    spec = ship.seats.get(seat)
    if spec is not None:
        return spec.role
    from . import seat as seatmod
    if seatmod.CHECK_SEAT.fullmatch(seat) and seatmod.is_check_scratch(ship, seat):
        return 'worker'  # qd check's throwaway seat runs as a worker, and reads as one
    return None


def _allowed(verb: str | None, role: str | None, args, *, seat: str, ship: str, target: Path) -> None:
    if verb is None and getattr(getattr(args, 'run', None), '__name__', '') == 'cmd_upgrade':
        raise ShipError(f"qd sync of a tended ship is not routed from a seat; {SYNC_ROUTE.format(folder=target)}")
    if verb is None:
        raise ShipError(f"{seat}@{ship} may call only these on a tended ship: " + '; '.join(summary()))
    if role not in VERBS[verb]:
        raise ShipError(f"{seat}@{ship} is {'no declared seat' if role is None else 'a ' + role + ' seat'}; "
                        f"qd {verb} on a tended ship is for " + ', '.join(sorted(VERBS[verb])))
    for name, flag, what in EXCLUDED:
        if name == verb and getattr(args, flag, None):
            raise ShipError(f"qd {verb} on a tended ship takes no {what}; run it from that ship itself")
    if verb == 'set':
        set_refusal(args, role, f'{seat}@{ship}')


def set_refusal(args, role: str | None, actor: str) -> None:
    """qd set on a tended ship: a named seat and its live program settings alone, and the desk only on the operator's
    own word."""
    changes = list(getattr(args, 'changes', None) or [])
    seat = getattr(args, 'seat', None)
    if not seat or '=' in seat:
        raise ShipError(f"qd set on a tended ship names its seat, as in qd set <seat> model=<model>; nothing ran")
    keys = {change.partition('=')[0].removeprefix('settings.') for change in changes}
    if not changes or not all('=' in change for change in changes) or not keys <= LIVE_SET_KEYS:
        raise ShipError(f"qd set on a tended ship sets only {', '.join(sorted(LIVE_SET_KEYS))}; nothing ran")
    if role == 'desk' and not getattr(args, 'on_operator_word', False):
        raise ShipError(f"{actor} sets a tended ship's seat only on the operator's own word: "
                        f"qd set ... --on-operator-word; nothing ran")
    if role != 'desk' and getattr(args, 'on_operator_word', False):
        raise ShipError(f"--on-operator-word is the desk's alone; nothing ran")


def protocols(runtime: Path) -> list[str] | None:
    """The protocols the target's running service names in its identity; None when no live identity is read."""
    from . import servicectl
    identity = servicectl.service_identity(runtime)
    if identity is None:
        return None
    named = identity.get('protocols')
    return [item for item in named if isinstance(item, str)] if isinstance(named, list) else []


def _act_support(target: Path, verb: str) -> None:
    """An act runs only where both the target's copy and its service carry the protocol; otherwise refused."""
    from . import copy_state, servicectl
    route = SYNC_ROUTE.format(folder=target)
    selected = copy_state.select(target)
    if not selected.checkout:
        if selected.qd is None:
            raise ShipError(f"{target.name} has no usable copy ({selected.warning}); qd {verb} needs {target.name} "
                            f"synced to a copy with {PROTOCOL}; {route}")
        if not copy_state.supports_tended_actor(selected.qd):
            raise ShipError(f"{target.name}'s copy predates {PROTOCOL}: reads still work, but qd {verb} needs "
                            f"{target.name} synced to a copy with it; {route}")
    if not servicectl.alive(target / 'runtime'):
        raise ShipError(f"{target.name}'s service is down; qd {verb} is filed only through it, and qd up on "
                        f"{target.name} is its operator's")
    found = protocols(target / 'runtime')
    if found is None:
        raise ShipError(f"{target.name}'s service identity is unconfirmed; qd {verb} needs a service that names "
                        f"{PROTOCOL}; {route}")
    if PROTOCOL not in found:
        raise ShipError(f"{target.name}'s running service predates {PROTOCOL}: qd {verb} needs it restarted on a "
                        f"copy with it, as a sync does; {route}")


def inside_jail() -> bool:
    """Whether this process runs in a jail, or cannot tell: a nested pid namespace, or bwrap as pid 1 under the jail's
    own proc (sandbox mounts a fresh one), as delivery_boundary reads it."""
    from .barrier_settle import PROC
    from .lock_holders import nested_pid_namespace
    if nested_pid_namespace():
        return True
    try:
        return (PROC / '1' / 'comm').read_text() == 'bwrap\n'
    except OSError:
        return True


JAILED = ("{seat} runs in a jail, which shows no other ship's runtime (sandbox: every other ship's runtime is an empty "
          "folder there), so a reading of {target} from here would see none of its evidence; nothing ran. Read it from "
          "a seat outside a jail")


def route(args, target: Path) -> None:
    """In the invoking copy: hand a seat's permitted command on a proved tended ship to that ship, cleared of the
    seat's own selection. Any other ship, an unknown seat or a seat outside any ship is left as it was."""
    seat, home = os.environ.get('QD_SEAT'), os.environ.get('QD_SHIP')
    if not seat or not home or os.environ.get(ACTOR_ENV):
        return
    source = Path(home).expanduser().resolve()
    target = Path(target).resolve()
    if target == source:
        return  # a same-ship call
    try:
        proved = relation(target, source)
    except ShipError as error:
        raise ShipError(f"{target.name} names {source.name} as its tender, but the relationship is unproved "
                        f"({error}); nothing ran on {target.name}, and {source.name}'s own commands are "
                        f"unchanged") from None
    if proved is None:
        return  # not a ship this one tends: its own tmux selection refuses a seat of another ship, as before
    from . import fleet
    try:
        own = fleet._read_declaration(source)
    except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        raise ShipError(f"{source.name}'s own declaration could not be read; nothing ran on {target.name}") from None
    verb = verb_of(args)
    from . import raise_desk
    if verb is None and (start := raise_desk.claims_start(args)):  # a raise's own start, proved here and in admit
        raise_desk.admit_start(target, source, seat, start)
    else:
        _allowed(verb, _role(own, seat), args, seat=seat, ship=source.name, target=target)
    if inside_jail():
        raise ShipError(JAILED.format(seat=seat, target=target.name))
    if verb in ACTS:
        _act_support(target, verb)
    for name in CLEARED:
        os.environ.pop(name, None)
    os.environ['QD_SHIP'] = str(target)
    os.environ[ACTOR_ENV] = f'{seat}@{source.name}'
    if verb == 'status' and _role(own, seat) == 'worker' and seat not in own.seats:
        _receipt(source, seat, target)


def _receipt(source: Path, seat: str, target: Path) -> None:
    """qd check's evidence that its seat's program reached a tended ship through this route: written in that seat's
    own check folder, never through a link. A failure here never stops the read."""
    from . import durable, sandbox
    try:
        folder = sandbox.check_proof_folder(source / 'runtime', seat)
        if folder.is_dir() and not folder.is_symlink():
            durable.replace_file(folder / RECEIPT, json.dumps(dict(seat=seat, target=target.name)) + '\n')
    except (OSError, ShipError):
        pass


def admit(args, target: Path) -> None:
    """In the copy that runs the command: take a qualified actor out of the environment and prove it here, by this
    ship's own declaration and its tender's, for the verb asked. Without QD_ACTOR, or with QD_SEAT set, nothing."""
    global _actor
    from . import raise_desk
    named = os.environ.pop(ACTOR_ENV, None)
    start = raise_desk.claims_start(args)
    os.environ.pop(raise_desk.START_ENV, None)  # nothing this command starts inherits a raise's grant
    if named is None or os.environ.get('QD_SEAT'):
        return
    if not qualified(named):
        raise ShipError(f'{ACTOR_ENV} must name seat@ship; nothing ran')
    seat, ship = named.split('@')
    target = Path(target).resolve()
    from . import fleet
    if target.parent.name != 'ships':
        raise ShipError(f'{named} acts only on a ship under a project\'s ships folder; nothing ran')
    try:
        proved = relation(target, fleet.address_folder(target.parent.parent, ship))
    except ShipError as error:
        raise ShipError(f'{target.name} does not prove {ship} as its tender ({error}); nothing ran') from None
    if proved is None:
        raise ShipError(f'{target.name} is not tended by {ship}; nothing ran')
    verb = verb_of(args)
    if verb is None and start:  # the raise's own start of the ship it declared, under its grant (raise_desk)
        _actor = raise_desk.admit_start(target, proved.folder, seat, start)
        return
    _allowed(verb, _role(proved, seat), args, seat=seat, ship=ship, target=target)
    if verb in ACTS:
        found = protocols(target / 'runtime')
        if found is not None and PROTOCOL not in found:
            raise ShipError(f"{target.name}'s running service predates {PROTOCOL}; qd {verb} needs it restarted on "
                            f"this copy, as a sync does; " + SYNC_ROUTE.format(folder=target))
    _actor = named


def authority(ship, caller: str | None, verb: str | None, seat=None, *, word: bool = False) -> str | None:
    """Why a qualified ``caller`` may not run ``verb`` (None: any act) on ``ship``'s ``seat``, proved from ``ship``'s
    side; None when it may. A caller that is not qualified is not this module's to judge."""
    if not qualified(caller):
        return None
    name, tender = caller.split('@')
    if seat is not None and seat.session.human:
        return f"refused: {seat.name} sits in a human's session; {caller} acts on no seat there"
    folder = ship.folder
    try:
        from . import fleet
        if folder.parent.name != 'ships':
            raise ShipError('not a fleet ship')
        proved = relation(folder, fleet.address_folder(folder.parent.parent, tender))
    except ShipError as error:
        return f"refused: {ship.name} does not prove {tender} as its tender ({error})"
    if proved is None:
        return f"refused: {ship.name} is not tended by {tender}; {caller} may not act here"
    role = _role(proved, name)
    roles = ACT_ROLES if verb is None else VERBS.get(verb, frozenset())
    if role not in roles:
        return (f"refused: {caller} is {'no declared seat' if role is None else 'a ' + role + ' seat'}; "
                f"{verb or 'an act'} on a tended ship is for " + (', '.join(sorted(roles)) or 'no seat'))
    if verb == 'set' and role == 'desk' and word is not True:
        return f"refused: {caller} sets a tended ship's seat only on the operator's own word"
    return None


def service_refusal(service, data: dict, meta: dict) -> str | None:
    """The service's own check of a request a qualified actor filed: the act it names, for the seat it names."""
    if not isinstance(data, dict):
        return None
    named = data.get('caller') if data.get('caller') is not None else (meta or {}).get('caller')
    if not qualified(named):
        return None
    kind = data.get('kind')
    verb = ('restart' if data.get('resume') else 'fresh') if kind == 'relaunch' else KINDS.get(kind)
    if verb is None:
        return f"refused: a {kind} request is not one a tended ship's actor files"
    seat = service.seat(data['seat']) if isinstance(data.get('seat'), str) else None
    if verb == 'set' and data.get('name') not in LIVE_SET_KEYS:
        return f"refused: a tended ship's actor sets only {', '.join(sorted(LIVE_SET_KEYS))}"
    return authority(service.ship, named, verb, seat, word=data.get('on_operator_word') is True)


def logged(data, meta) -> dict:
    """The qualified actor of a request whose body does not carry it (a relaunch keeps its caller in the metadata),
    for the service's log line; nothing for this ship's own callers."""
    if not isinstance(data, dict) or 'caller' in data:
        return {}
    named = (meta or {}).get('caller')
    return {'actor': named} if qualified(named) else {}


def relation_alerts(tender) -> list[str]:
    """Each direct declaration that names ``tender`` but whose relationship cannot be proved, with the missing
    proof; the operational alert that says the ship is unreachable as a tended ship while both run alone."""
    from . import fleet
    if not isinstance(getattr(tender, 'folder', None), Path):
        return []
    project = fleet.project_of(tender)
    if project is None or tender.folder != fleet.address_folder(project, tender.folder.name):
        return []
    # Ordinary status never opens this ship's own tender's declaration (ship.tended_by): it cannot name this ship.
    own_tender = getattr(tender, 'tended_by', None)
    skipped = fleet.address_folder(project, own_tender) if isinstance(own_tender, str) else None
    found = []
    try:
        files = fleet.declaration_files(tender, include_office=False)
    except OSError:
        return ['tended ship relations unreadable']
    for file in files:
        folder = file.parent
        if folder in (tender.folder, skipped):
            continue
        name = _declared_tender(folder)
        if name is None or not _names(folder, name, tender.folder):
            continue
        try:
            relation(folder, tender.folder)
        except ShipError as error:
            found.append(f'tended ship {folder.name} unproved: {error}')
    return found
