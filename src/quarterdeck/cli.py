"""qd: one verb per act, every act followed by a proof line, every reading available as JSON.

Written for an agent at the keyboard as much as for a person: a proof line says what was
done and how it was confirmed, and every refusal names the reason and what would lift it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import sqlite3
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import resting_failover
from . import (__version__, check, copy_state, daily_live, doctor, drill, harness as harnesses, install, ledger, post, relaunch_intent, sandbox, seat as seatmod, service,
               ship as shipmod, standing, watch)
from .output import Reading
from . import closed_pipe, desk_request, ledger_reading, lifecycle, output, ship_selection, shutdown
from .ship import ShipError
from .harness.capabilities import selection_label
from .tmux import CUTOVER, Tmux, TmuxError, ship_socket as shipsocket

RESTART_CONTROLS = {"pool": "restart", "harness": "fresh", "cwd": "restart", "persona": "restart"}


def main(argv: list[str] | None = None, *, standalone: bool = False) -> int:
    try:
        return _main(argv, standalone=standalone)
    except shutdown.CleanServiceExit as stopped:
        gate = shutdown.exit_after_callbacks(stopped.code, release=stopped.release)
        if stopped.refused is not None:
            stopped.refused(gate)  # the declined exit's one row, before the ordinary exit frees the lock
        raise SystemExit(stopped.code) from None
    except check.CheckInterrupted:
        # qd check uses this exception for SIGTERM and SIGHUP.
        raise
    except KeyboardInterrupt:
        completed_error('qd: interrupted')
        return 130


def _main(argv: list[str] | None, *, standalone: bool = False) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    try:
        install.route_cutover.check_install_proof(argv)
    except ShipError as error:
        completed_error(f'qd: {error}')
        return 2
    parser = build_parser()
    argv = desk_request.help_flag(argv)
    if (request := desk_request.candidate(argv)) is not None:
        return cmd_desk_request(parser, argv, request)
    args = parser.parse_args(argv)
    if not hasattr(args, "run"):
        parser.print_help()
        return 0
    argv = choose_default(args, argv)
    if (refused := tended_route(args)) is not None:
        completed_error(f"qd: {refused}")
        return 2
    runs_itself = (args.run in (cmd_upgrade, cmd_service, cmd_setup, cmd_init, cmd_raise, cmd_default, cmd_ls)
                   and not (args.run is cmd_service and (getattr(args, 'settle_barrier', False)
                            or getattr(args, 'settle_delivery', False)
                            or getattr(args, 'sample', None) is not None)))  # an act, not the service
    if not runs_itself and not (args.run is cmd_controls and getattr(args, "harness", None)):
        handoff(args, argv)
    if (refused := tended_admit(args)) is not None:
        completed_error(f"qd: {refused}")
        return 2
    if (refused := lease_refusal(args)) is not None:
        completed_error(f"qd: {refused}")
        return 2
    args.standalone = standalone
    try:
        result = args.run(args)
        status = getattr(args, "exit_code", 0)
        from .servicectl import answers_printed
        # Only an answer whose text this output printed in full is removed.
        written = emit(args, result, completed_act=True, emitted=answers_printed)
        if written and (after_emit := getattr(args, 'after_emit', None)):
            after_emit()
    except sqlite3.DatabaseError as error:
        from .ledger_recovery import malformed
        if not malformed(error):
            raise
        completed_error('qd: ledger malformed; stop the service, then qd ledger --recover')
        return 2
    except (ShipError, TmuxError) as error:
        note = f" (default ship: {args.default_ship})" if args.default_ship else ""
        from .seat import BusyHeld, TransitionBusy, direct_busy
        text = direct_busy(error) if isinstance(error, TransitionBusy) and not isinstance(error, BusyHeld) else error
        completed_error(f"qd: {text}{note}")
        if args.run is cmd_check:
            for detail in getattr(error, '__notes__', ()):
                completed_error(detail)
        return 2
    return status


def completed_error(text, *, flush=False):
    """The command already refused; an unavailable diagnostic pipe cannot alter that."""
    try:
        print(text, file=sys.stderr, flush=flush)
    except BrokenPipeError:
        closed_pipe.silence('stderr')


# The invoking copy reads these declarations before exec.
DEFAULT_HANDOFF = "default-label-v1"
DESK_REQUEST_HANDOFF = "desk-request-v1"
TERMINAL_REPLIES_HANDOFF = "terminal-replies-v2"
TENDED_ACTOR_HANDOFF = "tended-actor-v1"  # this copy proves and records a tended ship's qualified actor (tended_access)
HANDED = copy_state.DEFAULT_SHIP_ENV


def ship_folder(args: argparse.Namespace) -> Path:
    """The named ship's folder, resolved once for the command: the handoff, the lease check and the verb share it.
    A refusal is kept too, so the verb raises the same error the first resolution met.
    Direct callers without a command keep folder selection."""
    resolved = getattr(args, 'ship_folder', None)
    if resolved is None:
        try:
            selector = args.ship or os.environ.get('QD_SHIP')
            run = getattr(args, 'run', None)
            if run is not None and takes_named_ship(args) and ship_selection.is_name(selector):
                seat = getattr(args, 'seat', None)
                plain_fresh = (run is cmd_fresh and seat and re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', seat)
                               and args.cancel is None and not args.release
                               and getattr(args, 'outcome', None) is None)
                words = ('fresh', seat) if plain_fresh else ('status',)
                resolved = ship_selection.by_name(selector, verb=words)
                args.pin_ship_name = True
            else:
                resolved = shipmod.find(args.ship)
        except ShipError as error:
            resolved = error
        args.ship_folder = resolved
    if isinstance(resolved, ShipError):
        raise resolved
    return resolved


def needs_ship(args: argparse.Namespace) -> bool:
    """Verbs that act on no ship, or on the practice ship when none is named, never take the default."""
    if args.run is cmd_upgrade and getattr(args, 'all_ships', False):
        return False
    return (args.run not in (cmd_laws, cmd_drill, cmd_default, cmd_setup, cmd_init, cmd_raise, cmd_ls)
            and not (args.run is cmd_controls and getattr(args, 'harness', None)))


def choose_default(args: argparse.Namespace, argv: list[str]) -> list[str]:
    """With no selector, a person acts on the installed copy's ship or the checkout default.

    The choice is made once, here, and passed on as --ship, so the ship's own copy acts on the same folder; the
    copy learns it was the default from HANDED, which nothing launched afterwards inherits."""
    handed = os.environ.pop(HANDED, None)
    args.default_ship = None
    if handed and args.ship and not ship_selection.is_name(args.ship):
        if Path(args.ship).expanduser().resolve() == Path(handed).resolve():
            args.default_ship = Path(handed).name
        return argv
    if args.ship or os.environ.get("QD_SHIP") or os.environ.get("QD_SEAT") or not needs_ship(args):
        return argv
    if (own := ship_selection.installed_ship()) is not None:
        args.ship = str(own.resolve())
        return ['--ship', args.ship, *argv]
    try:
        folder, name = shipmod.choose(None)
    except ShipError:
        return argv  # the verb refuses, saying why
    args.ship, args.default_ship, args.ship_folder = str(folder), name, folder
    return ["--ship", str(folder), *argv]


def takes_named_ship(args: argparse.Namespace) -> bool:
    """Whether the verb acts on a ship named by --ship or QD_SHIP. Unlike needs_ship, which says whether bare qd may
    choose the default, a drill takes a named ship (and its own practice ship only when none is named)."""
    if not (args.ship or os.environ.get("QD_SHIP")):
        return False
    return args.run is cmd_drill or needs_ship(args)


def lease_refusal(args: argparse.Namespace) -> str | None:
    """Why a throwaway refuses this verb: past its life, or with no lease proved, it takes no new work, start or
    restart (disposable_lease). Reading it and exact cleanup remain: the verbs of AFTER_LIFE, the service's settle acts
    and a follow view without --fit, which reads panes and types nothing. Interactive attach and qd doctor are
    refused, since one gives a held pane a keyboard and the other runs programs. In a marked project, setup, init and
    raise are refused before any ship is chosen. An ordinary ship, and a verb that names no ship, pass untouched."""
    from . import disposable_lease
    if args.run in (cmd_setup, cmd_init, cmd_raise):
        return project_lease_refusal()
    if args.run in AFTER_LIFE or not takes_named_ship(args):
        return None
    if args.run is cmd_service and (getattr(args, 'settle_barrier', False) or getattr(args, 'settle_delivery', False)):
        return None
    if args.run is cmd_attach and getattr(args, 'follow', False) and not getattr(args, 'fit', False):
        return None
    try:
        folder = ship_folder(args)
    except ShipError:
        return None  # the verb says what is wrong with the ship folder
    return disposable_lease.refusal(folder)


def project_lease_refusal() -> str | None:
    """A marked project past its life, or whose lease is not proved, takes no setup, init or raise at all."""
    from . import disposable_lease, pool_fence, setup
    try:
        project = setup.Operations().project_folder().resolve()
    except (ShipError, OSError):
        return None  # the verb says why it has no project
    return disposable_lease.root_refusal(project) if pool_fence.marked(project) else None


def tended_route(args: argparse.Namespace) -> str | None:
    """A seat's command on a ship its own ship tends, named by --ship: routed there (tended_access), or why not."""
    from . import tended_access
    if not args.ship or not os.environ.get("QD_SEAT") or not takes_named_ship(args):
        return None
    try:
        folder = ship_folder(args)
    except ShipError:
        return None  # the verb says what is wrong with the ship folder
    try:
        tended_access.route(args, folder)
    except ShipError as error:
        return str(error)
    return None


def tended_admit(args: argparse.Namespace) -> str | None:
    """In the copy that runs the command: prove a tended ship's qualified actor here, or refuse before the verb.
    A raise's start grant (raise_desk.START_ENV) is read here alone, and nothing this command starts inherits it."""
    from . import raise_desk
    try:
        return _tended_admit(args)
    finally:
        os.environ.pop(raise_desk.START_ENV, None)


def _tended_admit(args: argparse.Namespace) -> str | None:
    from . import tended_access
    tended_access.forget()
    if not os.environ.get(tended_access.ACTOR_ENV):
        return None
    if not takes_named_ship(args):
        os.environ.pop(tended_access.ACTOR_ENV, None)  # a verb on no ship has no actor to prove
        return None
    try:
        folder = ship_folder(args)
    except ShipError as error:
        os.environ.pop(tended_access.ACTOR_ENV, None)
        return str(error)
    try:
        tended_access.admit(args, folder)
    except ShipError as error:
        return str(error)
    return None


def handoff(args: argparse.Namespace, argv: list[str]) -> None:
    """A ship with an installed copy of the framework is run by that copy, whichever qd was typed."""
    if not (args.ship or os.environ.get("QD_SHIP")):
        return
    try:
        folder = ship_folder(args)
    except ShipError:
        return  # the verb says what is wrong with the ship folder
    if getattr(args, 'pin_ship_name', False):
        argv = ship_selection.pin(argv, folder)
    if args.default_ship:
        os.environ[HANDED] = str(folder)
    try:
        install.handoff(folder, argv)
    finally:
        os.environ.pop(HANDED, None)  # reached only when this qd runs the verb itself


def emit(args: argparse.Namespace, result: Any, *, completed_act: bool = False, emitted=None) -> bool:
    if getattr(args, "default_ship", None) and not getattr(args, 'public_status', None) and result is not None:
        result = output.with_default_ship(result, args.default_ship)
    return output.emit(result, json_output=args.json, completed_act=completed_act, emitted=emitted)


class MainParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        if message.startswith('argument <verb>: invalid choice:'):
            message += '\n' + desk_request.QUOTE_HINT
        super().error(message)

    def format_help(self) -> str:
        return 'Send a request with qd "a sentence", echo text | qd, qd -t SEAT, or qd -n\n' + super().format_help()


def build_parser() -> argparse.ArgumentParser:
    parser = MainParser(prog="qd", description=__doc__.split("\n\n")[0], epilog=desk_request.help_text(),
                        formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--ship", help="the ship, by its exact name or by its folder; a bare word is a name, so write ./NAME for a folder where you stand; overrides QD_SHIP")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    parser.add_argument("--version", action="version", version=f"qd {__version__}")
    verbs = parser.add_subparsers(title="verbs", metavar="<verb>", parser_class=argparse.ArgumentParser)

    def verb(name: str, run, help: str) -> argparse.ArgumentParser:
        p = verbs.add_parser(name, help=help, description=help)
        # Keep any --json already parsed before the verb.
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print the result as JSON")
        p.set_defaults(run=run)
        return p

    from . import setup
    p = verb("render-lend", cmd_render_lend, "lend a declared local model card to a render, or return it")
    p.add_argument("action", choices=("start", "end"))
    p.add_argument("engine")
    p.add_argument("--until", help="expected end of the render, ISO date and time with UTC offset (start only)")
    p.add_argument("--wait", type=int, default=300, help="total wait in seconds, 1 to 86400 (default 300)")

    p = verb("init", cmd_init, "create the project's office and bring up its desk alone")
    p.add_argument("--disposable", action="store_true",
                   help="mark this new project a throwaway: its subscription pools are staged inside it, each linked "
                        "to your shared sign-in, which receives only a renewal proved newer; later setup there honors "
                        "the mark")
    p.add_argument("--life", metavar="MINUTES",
                   help="the throwaway's life, 1 to 480 minutes (default 30), chosen before its first start; at its "
                        "end its services, server and programs are ended and it takes no new work")
    from . import raise_ship
    p = verb("raise", cmd_raise, "ask the person, declare a template ship and bring up its crew")
    raise_ship.arguments(p)
    p = verb("setup", cmd_setup, "guide setup with installed programs; ask before live checks spend turns")
    setup.arguments(p)

    p = verb("up", cmd_up, "bring up the ship (its service and every seat marked up, resuming) or one seat")
    p.add_argument("seat", nargs="?")
    p.add_argument("--fresh", action="store_true", help="without resume: a new conversation")
    pools = p.add_mutually_exclusive_group()
    pools.add_argument("--pool", metavar="CHOICE", help="launch a down seat and save its declared pool for later starts "
                       "(a key applies only to this launch and keeps the saved subscription)")
    pools.add_argument("--pool-once", metavar="CHOICE", help="use a declared pool for this launch only, keeping the saved choice")
    p = verb("down", cmd_down, "end one seat, retire an abandoned temporary seat or check scratch, or bring down the ship")
    p.add_argument("seat", nargs="?")
    p.add_argument("--override", metavar="REASON",
                   help="a systems seat's stop of one live seat whatever its current handoff, which then never counts; "
                        "recorded before the stop, named in the status and to the captain")
    p.add_argument("--handoff", metavar="ID",
                   help="with --override, for a stop made for a fresh start: the reply it must keep. Refused before "
                        "anything changes, naming the newer request, when that reply is not the current one")
    p = verb("restart", cmd_restart, "relaunch a seat with resume: the conversation continues")
    p.add_argument("seat", nargs="?", help="default: this seat (QD_SEAT)")
    p.add_argument('--cancel', nargs='?', const='*', metavar='REQUEST', help='cancel this request id, or all pending relaunches of the seat')
    p.add_argument('--release', action='store_true',
                   help="the seat's own word, for its own request alone: apply at the end of this turn without "
                        "waiting for what the seat has running, which is lost")
    p.add_argument('--stalled', action='store_true',
                   help="restart a seat whose turn has made no step for the ship's stalled_turn (15 minutes by "
                        "default), keeping its conversation; decided once, now, and never waits. A crew seat as its "
                        "restart; an office seat by the desk or the operator; the desk by qd recover desk")
    p = verb('recover', cmd_recover, "a systems seat's recovery of its ship's desk that cannot hear: restart, then fresh")
    p.add_argument('seat', help="the ship's own desk")
    p = verb('release-move', cmd_release_move, 'move or return a seat on a verified release pair')
    p.add_argument('seat')
    p.add_argument('side', choices=('candidate', 'stable'))
    p.add_argument('proof', help='the native release-pair proof name')
    p.add_argument('--canary', action='store_true', help='this is a leg of the crew canary')
    p.add_argument('--after', metavar='ORDER', help='prove the delivered and answered turn on the last canary leg')
    p = verb('release-catch-up', cmd_release_move, 'continue a seat on the exact promoted release after closure')
    p.add_argument('seat')
    p.add_argument('proof', help='the completed wave’s native release-pair proof name')
    p.set_defaults(catch_up=True, side='candidate', canary=False, after=None)
    p = verb('release-qualify-route', cmd_release_qualify_route, 'qualify a fresh-only route on a completed wave')
    p.add_argument('seat')
    p.add_argument('pool')
    p.add_argument('proof', help='the completed wave’s native release-pair proof name')
    p = verb('release-default-check', cmd_release_default_check,
             'check a verified bundle for a reviewed default change without changing the declaration')
    p.add_argument('program')
    p.add_argument('digest', help="the installed bundle's SHA-256")
    p = verb('release-qualify-authorized', cmd_release_qualify_authorized,
             'take and qualify one reviewed release, once, by its program, exact tag and archive digest')
    p.add_argument('program')
    p.add_argument('tag', help="the publisher's exact tag")
    p.add_argument('archive_sha256', help="the published archive's SHA-256")
    p.add_argument('--retry-proof', metavar='REVIEW', help='review name, or full captain message id for a scheduled retry')
    from .harness import release_sources
    release_sources.register_reviewed_retry(verb, cmd_release_qualify_retry)
    release_sources.register_reviewed_publication(verb, cmd_release_publish_reviewed, cmd_release_revert_publication)
    p = verb('release-unfreeze', cmd_release_review, 'release a frozen wave after operator review')
    p.set_defaults(review_verb='release-unfreeze')
    p.add_argument('program')
    p.add_argument('proof')
    p.add_argument('reason')
    p = verb('release-supersede', cmd_release_review, 'close a wave after review so another pair can begin')
    p.set_defaults(review_verb='release-supersede')
    p.add_argument('program')
    p.add_argument('proof')
    p.add_argument('reason')
    for name, help_text in (
            ('release-depart', 'record a participant’s departure after review'),
            ('release-restart-canary', 'restart an unproved canary on its current release after review')):
        p = verb(name, cmd_release_review, help_text)
        p.set_defaults(review_verb=name)
        if name == 'release-depart':
            p.add_argument('program')
        p.add_argument('seat')
        p.add_argument('proof')
        p.add_argument('reason')
    p = verb('release-settle', cmd_release_review, 'continue a held seat on its proved source release')
    p.set_defaults(review_verb='release-settle')
    p.add_argument('seat')
    p.add_argument('proof')
    p.add_argument('move', help='the exact held release move request')
    p.add_argument('side', choices=('candidate', 'stable'))
    p.add_argument('reason')
    p.add_argument('--fresh', action='store_true', help='start a new conversation on the proved release')
    p = verb("fresh", cmd_fresh, "relaunch a seat without resume: a new conversation, briefed, with its open messages")
    p.add_argument("seat", nargs="?", help="default: this seat (QD_SEAT)")
    p.add_argument('--cancel', nargs='?', const='*', metavar='REQUEST', help='cancel this request id, or all pending relaunches of the seat')
    p.add_argument('--release', action='store_true',
                   help="the seat's own word, for its own request alone: apply at the end of this turn without "
                        "waiting for what the seat has running, which is lost")
    p.add_argument('--readiness', action='append', metavar='LINE',
                   help='with --release, repeat for the Handoff line and each ordinary readiness line')
    p.add_argument('--approval-form', action='store_true',
                   help='print the counted fresh-start approval form for the sole systems seat; post nothing')
    p.add_argument('--approval',
                   help='the full id of a prior order to ship that approves one counted fresh start')
    p.add_argument('--outcome', nargs='?', const='', metavar='ATTEMPT',
                   help="read only: the seat's counted fresh-start attempts, or this one attempt's outcome; files, "
                        'selects and starts nothing')
    p = verb('cancel', cmd_cancel, 'cancel one request that the service has not yet taken, by its complete id')
    p.add_argument('request', metavar='REQUEST', help='the complete request id')
    p = verb("refresh", cmd_refresh, "start a seat fresh, through the service, on the handoff it posted for an exact "
                                     "request: qd refresh SEAT ORDER --why compactions|plan-spent|asked "
                                     "(its declaration must set refresh = true)")
    p.add_argument("seat")
    p.add_argument("order", nargs="?", help="the request posted to the seat with the subject the refresh rule fixes")
    p.add_argument("--why", choices=("compactions", "plan-spent", "asked"),
                   help="the reason given, required for a refresh: compactions (two or more), plan-spent, or asked "
                        "(its operator asked for it); it is the caller's word, not checked")
    p.add_argument("--request-text", action="store_true", help="print the request's fixed words for this seat")
    p.add_argument("--request", metavar="REQUEST",
                   help="with --outcome: the asking request's queue name, as qd named it, to read its own answer too")
    p.add_argument("--outcome", action="store_true",
                   help="read what happened on ORDER, whichever request acted on it, from its records alone: "
                        "started (exit 0), failed (4), refused (2) or not known yet (3); files and ends nothing")
    p = verb('fresh-ready', cmd_fresh_ready, 'attest a natural break with an open handoff, or cancel prepared readiness')
    p.add_argument('seat', nargs='?', help='default: this seat; outside-seat cancellation is supported')
    p.add_argument('--request', help='compaction request for automatic readiness. Omit for manual fresh')
    p.add_argument('--handoff', help="the seat's open self-addressed handoff order")
    p.add_argument('--at-break', action='store_true', help='attest no review/signature/landing is half done; finish this turn without new work')
    p.add_argument('--cancel', action='store_true')
    p = verb('hold-program', cmd_hold_program, 'set or lift a timed program hold on one seat')
    actions = p.add_subparsers(dest='action', required=True)
    setting = actions.add_parser('set')
    setting.add_argument('seat')
    setting.add_argument('--until', required=True)
    setting.add_argument('--reason', required=True)
    actions.add_parser('lift').add_argument('seat')
    p = verb("stop", cmd_stop, "interrupt a seat's turn, nothing more")
    p.add_argument("seat", nargs="?", help="default: this seat (QD_SEAT)")
    p = verb("submit", cmd_submit, "press Enter on a seat's box when it holds exactly one of its pending messages")
    p.add_argument("seat", help="the seat whose box holds the message")
    p = verb("press", cmd_press, "systems only: press a named choice of the dialog on a seat's screen, recorded first")
    p.add_argument("seat", help="the seat whose screen shows the dialog")
    p.add_argument("choice", help="the choice as the screen shows it, such as '1. Yes' or '[0] Skip'")
    p = verb("type", cmd_type, "systems only: type one line into a stalled seat's empty box and submit it, recorded first")
    p.add_argument("seat", help="the stalled seat")
    p.add_argument("line", help="the one line to type")
    verb("profile-status", cmd_profile_status,
         "systems or engineering only: the service profiles its next full status collection; names the file")
    p = verb("set-aside", cmd_set_aside,
             "systems only: move one named, provably stuck delivery journal of a seat into the runtime's evidence")
    p.add_argument("seat", help="the seat whose pending folder holds the journal")
    p.add_argument("journal", help="the journal's file name, as its pending folder lists it")
    p = verb("credential", cmd_credential, "review a seat home held for its sign-in")
    p.add_argument("action", choices=("release",))
    p.add_argument("seat", help="the down seat whose home is held for credential review")
    p = verb("set", cmd_set, "select a declared pool, or write and apply seat settings")
    p.add_argument("seat", nargs="?", help="default: this seat (QD_SEAT)")
    p.add_argument("changes", nargs="*", metavar="KEY=VALUE", help="model=…, effort=…, pool=a,b, up=true")
    p.add_argument("--outcome", metavar="REQUEST", help="read only: show the outcome of this seat's exact selection request")
    p.add_argument("--departure", choices=("limit", "safeguard"), help="why a subscription changes program")
    p.add_argument("--adopt", action="store_true", help="write what the seat is running into the ship file")
    p.add_argument("--declare", action="store_true", help="edit the seat declaration, including a one-pool list")
    p.add_argument("--on-operator-word", action="store_true",
                   help="the desk only, on a tended ship: a live program setting on the operator's own word, recorded "
                        "with the act")
    p = verb("controls", cmd_controls, "list a seat's controls with the form each has")
    p.add_argument("seat", nargs="?", help="default: this seat (QD_SEAT)")
    p.add_argument("--harness", choices=harnesses.NAMES, help="read a program's capabilities without a ship")
    verb("laws", cmd_laws, "the laws, each with the lines of code and test that carry it")
    p = verb("default", cmd_default, "the default ship a plain qd acts on: print it and how it was chosen, or mark another")
    p.add_argument("name", nargs="?", help="the ship's folder name under ships/")
    p = verb("brief", cmd_brief, "print exactly what a seat reads at boot")
    p.add_argument("seat", nargs="?", help="default: this seat (QD_SEAT)")
    p.add_argument("--sources", action="store_true", help="say which file each part came from")
    p = verb("attach", cmd_attach, "open the ship in this terminal: a session on the ship's own tmux server")
    p.add_argument("session", nargs="?", help="name or title (default: the person's session, or all with --follow)")
    p.add_argument("sessions", nargs="*", help="additional sessions with --follow")
    p.add_argument("--follow", action="store_true", help="watch active seats in columns without attaching to the ship's server")
    p.add_argument("--record", type=Path, metavar="FILE.cast", help="save an asciicast v2 of the follow view")
    p.add_argument("--fit", action="store_true", help="fit every followed seat's window to its strip on a framework-created throwaway ship")
    p.epilog = ("Follow crops live windows in the display. On throwaway ships it temporarily narrows crew windows. "
                "Press q or Ctrl-C to quit.")
    p = verb("ls", cmd_ls, "list running and declared ships on this machine")
    p.epilog = ("Use --ship to select a row and its project. A process with no qd scope, no qd service or "
                "lifetime argument, no qd socket and no pair of QD_SHIP and QD_SEAT markers is outside the inventory.")
    p = verb("status", cmd_status, "every seat on one screen, then the open orders")
    status_view = p.add_mutually_exclusive_group()
    status_view.add_argument("--line", action="store_true", help="published operational alerts; stale or unavailable readings are marked")
    status_view.add_argument("--public", dest="public_status", type=Path, metavar="POLICY",
                             help="with --json: dashboard status from the service, using an absolute privacy policy path")
    p = verb("watch", cmd_watch, "read a seat: activity from its record, the door from its screen")
    p.add_argument("seat", nargs="?")
    view = p.add_mutually_exclusive_group()
    view.add_argument("--save-screen", action="store_true", help="save the screen for the adapter's next fixture")
    view.add_argument("--press", metavar="ID|latest", help="read only a press outcome by request id or latest for a seat")
    p = verb("post", cmd_post, "send a message: order, report, question, answer or ack; or resend one")
    p.epilog = ("On success it says 'Posted <id> to <seat>. Nothing more to do'. A report, answer or ack that "
                "carries a re is not posted again when this seat already posted one of the same kind with the "
                "same re, addressee and body (a group address is compared as written): it says 'Already posted "
                "as <id>; not posted again' and exits 0. A post with no re "
                "is never refused, so a standing report may recur. An ack is refused only while the identical "
                "ack is still this seat's latest, so a claim can move back. Orders and questions are never refused "
                "as repeats. Message text must contain more than whitespace; an ack with no text argument uses 'claimed'.")
    p.add_argument("kind", choices=(*post.KINDS, "resend"))
    p.add_argument("body", nargs="*", help="the text; '-' reads it from stdin; with resend, the message id")
    p.add_argument("--to", help="the addressee seat, or declared group for an order (default: referenced sender)")
    p.add_argument("--re", help="the message this answers, by id or short id")
    p.add_argument("--from", dest="sender", help="the sender, from a shell that is no seat (default: the operator); a seat always posts as itself")
    p.add_argument("--subject")
    p.add_argument("--timer", metavar="UNIT", help="name the timer posting a local order --from ship outside a seat")
    p.add_argument("--due")
    p.add_argument("--body-file", help="read the body from a file")
    speed = p.add_mutually_exclusive_group()
    speed.add_argument("--now", action="store_const", const="now", dest="speed", help="deliver mid-turn, read at the next step")
    speed.add_argument("--interrupt", action="store_const", const="interrupt", dest="speed", help="interrupt the turn, then deliver")
    speed.add_argument("--handoff", action="store_const", const=post.HANDOFF_SPEED, dest="speed",
                       help="file an order to yourself for an ordinary fresh start")
    verb("post-index", cmd_post_index, "keep the optional post index running, in the foreground")
    p = verb("thread", cmd_thread, "print a thread in order, as far as this seat sent or received it")
    p.add_argument("message", help="a full or short message id")
    thread_output = p.add_mutually_exclusive_group()
    thread_output.add_argument("--part", type=int, help="print one numbered text part, starting at 1")
    thread_output.add_argument("--whole", action="store_true", help="print the complete text in one result")
    p.add_argument("--snapshot", help="require the same thread content as the preceding part")
    p = verb("inbox", cmd_inbox, "print a seat's inbox, or wait for what arrives next")
    p.add_argument("seat", nargs="?", help="default: this seat")
    inbox_mode = p.add_mutually_exclusive_group()
    inbox_mode.add_argument("--wait", action="store_true", help="block until something new arrives, print it in full, exit")
    inbox_mode.add_argument("--all", action="store_true", help="print the whole inbox history from the store to stdout")
    p = verb("ledger", cmd_ledger, "what the crew spends: the pools, or turns rolled up --by seat, order or pool")
    p.add_argument("--by", choices=("seat", "order", "pool"), help="roll the turns up by this")
    p.add_argument("--tools", action="store_true", help="tool calls by name: count, seconds, failures")
    p.add_argument("--crews", action="store_true",
                   help="from a project's office: each crew's turns rolled up --by order (default) or seat, and its gaps")
    p.add_argument("--crew", metavar="NAME", help="with --crews: this crew of the project alone")
    recovery = p.add_mutually_exclusive_group()
    recovery.add_argument('--recover', action='store_true', help='check the ledger and preserve/rebuild it if malformed; service must be stopped')
    recovery.add_argument('--clear-recovery', action='store_true', help='acknowledge ledger recovery alarms; keep all evidence')
    p = verb("ledger-notice", cmd_ledger_notice, "file approved missing turn counts for this ship")
    p.add_argument("--through", required=True, action="append", metavar="YYYY-MM-DD")
    p.add_argument("--turns", required=True, action="append", metavar="TOTAL")
    p.add_argument("--record", required=True, action="append", metavar="COUNT[:PUBLIC_SEAT]",
                   help="once per record in approved order, count alone for an anonymous record")
    p = verb("service", cmd_service, "run the ship's service in the foreground (qd up starts it detached)")
    settle = p.add_mutually_exclusive_group()
    settle.add_argument('--sample', type=int, metavar='SECONDS',
                        help="ask the running service to sample its main thread for 1 to 300 seconds "
                             "(a systems seat or the first officer)")
    settle.add_argument('--settle-barrier', action='store_true',
                        help="move an unreadable service stop barrier aside unchanged, once no service runs, nothing is "
                             "in this ship's service scope and nothing outside its tmux server carries its QD_SHIP; "
                             "a systems seat or the operator")
    settle.add_argument('--settle-delivery', action='store_true',
                        help="move a delivery pointer the next service cannot resolve aside unchanged, once no service "
                             "holds the lock and the old owner is proved stopped; a systems seat or the operator, "
                             "never from a jail")
    p = verb("drill", cmd_drill, "the all-hands drill: on the drydock's simulator, or on --ship with real programs")
    p.add_argument("--keep", action="store_true", help="keep the temporary ship and its tmux server for a look")
    p.add_argument("--life", metavar="MINUTES",
                   help="the throwaway ship's life, 1 to 480 minutes (default 30); at its end it is ended")
    p = verb("check", cmd_check, "prove the installed version of a program live, on a throwaway seat (spends tokens)")
    p.add_argument("harness", choices=[n for n in harnesses.NAMES if not harnesses.get(n).synthetic])
    p.add_argument("--model", metavar="ID", help="launch the throwaway seat on this model; require observed confirmation")
    p.add_argument("--minimal", action="store_true",
                   help="minimal live check: one short task and report (spends tokens)")
    p = verb("rehearse", cmd_rehearse,
             "rehearse a verified program release beside another, uncounted, in private throwaways")
    from .harness.release_sources import REHEARSALS
    p.add_argument("program", choices=REHEARSALS)
    p.add_argument("--candidate", required=True, metavar="DIGEST", help="the candidate bundle's manifest digest")
    p.add_argument("--baseline", required=True, metavar="DIGEST", help="the bundle to compare it with")
    p.add_argument("--live", action="store_true",
                   help="also one plain and one tool turn per version on the subscription (spends tokens; once per candidate and installed reader)")
    p.add_argument("--to", metavar="SEAT", action="append", default=[], help="post the short report to this seat")
    p.add_argument("--re", metavar="ID", help="the message the posted report answers")
    p = verb("daily-live", cmd_daily_live,
             "check programs the ship did not use today, on throwaway ships, and report once to the desk")
    p.add_argument("--units", action="store_true",
                   help="print the user timer and service; install nothing")
    p = verb("doctor", cmd_doctor, "is this machine ready to run the ship: tmux, git, programs, sign-ins, folders, the service, disk")
    p.add_argument("--fix", action="store_true",
                   help="hand the failures to a throwaway seat on the first pool whose program runs, then check again (spends tokens)")
    for name in ("sync", "upgrade"):
        help = "install the framework at a local commit as the ship's own copy and run the service on it; fetches nothing"
        if name == "upgrade":
            help = "alias for qd sync: " + help
        p = verb(name, cmd_upgrade, help)
        p.set_defaults(upgrade_alias=name == "upgrade")
        p.add_argument("ref", nargs="?", help="the local commit to install, forward or back (default: the checkout's HEAD)")
        p.add_argument('--back', action='store_true', help='return to the recorded previous copy, without rebuilding')
        p.add_argument('--force', action='store_true', help='install and prove even when the commit is unchanged')
        p.add_argument('--all', dest='all_ships', action='store_true',
                       help='sync project ships one at a time, default last, stopping on failure')
        if name == 'sync':
            p.add_argument('--tended', action='store_true',
                           help="bring each proved tended ship to the commit this ship's service runs, with its tested "
                                'program pins, each at a proved quiet moment; from a plain shell')
            p.add_argument('--wait', type=float, default=0.0, metavar='SECONDS',
                           help='with --tended: wait up to this long (at most 1200) for each ship to be quiet')
            cutover = p.add_mutually_exclusive_group()
            cutover.add_argument(install.route_cutover.ENROLL, action='store_true',
                                 help='record the first provider-route guard activation on this installed ship')
            cutover.add_argument(install.route_cutover.SKIP, action='store_true',
                                 help='install the provider-route guard on a ship proved to have no launch history')
    return parser


# -- helpers -----------------------------------------------------------------------------


def load_ship(args: argparse.Namespace) -> shipmod.Ship:
    return shipmod.load(ship_folder(args))


def seat_of(ship: shipmod.Ship, name: str, *, launching: bool = False) -> seatmod.Seat:
    return seatmod.Seat(ship, ship.seat(name), Tmux.for_ship(ship), launching=launching)


def this_seat(ship: shipmod.Ship, name: str | None, operator_too: bool = False) -> str:
    """A seat by name, or this seat from the environment (QD_SEAT, set at every launch).

    Where the operator has an inbox too, the operator's name is accepted, and is the
    default for whoever runs ``qd`` outside a seat.
    """
    chosen = name or os.environ.get("QD_SEAT")
    if operator_too and (not chosen or chosen.lower() == ship.operator.lower()):
        return ship.operator.lower()
    if not chosen:
        raise ShipError("no seat named and QD_SEAT is not set; pass the seat")
    return ship.seat(chosen).name


def parse_value(raw: str) -> object:
    """``true``, ``42``, ``a,b`` (a list) or a string: the forms the ship file takes."""
    if raw in ("true", "false"):
        return raw == "true"
    if raw.lstrip("-").isdigit():
        return int(raw)
    if "," in raw:
        return [part.strip() for part in raw.split(",") if part.strip()]
    return raw


# -- seats -------------------------------------------------------------------------------


def cmd_setup(args: argparse.Namespace) -> list[str]:
    from . import setup
    try:
        if (folder := ship_selection.by_name(args.ship)) is not None:
            args.ship = str(folder)
        return setup.first_step(args)
    except OSError as error:
        raise ShipError(f"setup could not access its requested files: {error}; correct the path or permissions and rerun qd setup") from None


def cmd_init(args: argparse.Namespace) -> list[str]:
    from . import setup
    try:
        return setup.init_office(args)
    except OSError as error:
        raise ShipError(f"office initialization could not access its files: {error}; correct the path or permissions and rerun qd init") from None


def cmd_raise(args: argparse.Namespace) -> list[str]:
    from . import raise_ship
    try:
        if (folder := ship_selection.by_name(args.ship)) is not None:
            args.ship = str(folder)
        return raise_ship.run(args)
    except (OSError, ValueError) as error:
        raise ShipError(f"raise could not read or save its proposal: {error}; retain the office records and resolve the files before retrying") from None


@lifecycle.explicit()
def cmd_up(args: argparse.Namespace) -> list[str] | str:
    ship = load_ship(args)
    if args.seat:
        ship.seat(args.seat)
    once = getattr(args, 'pool_once', None) is not None
    pool = args.pool_once if once else getattr(args, 'pool', None)
    if not args.seat and pool is not None:
        option = '--pool-once' if once else '--pool'
        raise ShipError(f'{option} names one seat: give the seat, as in qd up <seat> {option} <choice>')
    proofs, reload_required = install.prepare_up(ship)
    start = {'environment': args.environment} if getattr(args, 'environment', None) else {}  # a raise's own start
    if once:
        start['pool_once'] = True
    delegated = install.delegate_up(ship, seat=args.seat, fresh=args.fresh, reload_required=reload_required,
                                    pool=pool, **start)
    if delegated is not None:
        return proofs + delegated
    if args.seat:
        seat = seat_of(ship, args.seat, launching=True)
        return proofs + _up_by_name(seat, resume=not args.fresh, pool=pool, pool_once=once)
    tmux = Tmux.for_ship(ship)
    ups = seatmod.bring_up(ship, tmux)
    from . import server_recovery
    if cleared := server_recovery.clear_by_person(ship.runtime):  # a person brought the whole ship up
        ups.append(cleared)
    return proofs + ups + [service.start(ship)] + ([where(tmux)] if tmux.ship else [])


@resting_failover.reading_pass()
def _up_by_name(seat: seatmod.Seat, *, resume: bool, pool: str | None, pool_once: bool = False) -> list[str]:
    from . import compaction, disposable_lease, endpoint, fresh_handoff, write_bound
    from .harness import resume_target

    runtime = seat.ship.runtime
    unproved = None
    with lifecycle.claim(runtime, seat.name, wait=lifecycle.explicit_wait()):
        snapshot = resting_failover.snapshot(runtime)
        if snapshot.problem == 'busy' and resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
            raise resting_failover.Held(f'{seat.name}: {resting_failover.reason(seat, resting_failover.Hold.UNKNOWN)}')
        previous = seat.launched()
        attempt = snapshot.rows.get(seat.name)
        intent = relaunch_intent.pending_resting(runtime, seat.name)
        pane = seat.pane()
        live = pane is not None and not pane.dead
        if live:
            already_up = f'{seat.name} already up in {pane.id}'
            if attempt is not None:
                if not attempt.matches(previous):
                    attempt = None
                elif attempt.phase == 'launched':
                    return [already_up]
        resting_failover.refuse_release(seat, previous, attempt)
        if pool is not None:  # a choice that cannot launch is refused before the hold, the arm or the row is touched
            if live and (attempt is None or attempt.phase != 'releasing'):
                raise ShipError(f'{seat.name} is up in {pane.id}; qd restart {seat.name} relaunches it')
            seat.require_declared_pool(pool, once=pool_once)
        try:
            with resting_failover.releasing(seat, previous, attempt, live=live, caller=caller_of(seat.ship)):
                write_bound.lift(runtime, seat.name, f'qd up by {caller_of(seat.ship)}')
                compaction.disarm(seat, adopt_successor=True)
                if live and ((attempt is not None and attempt.phase == 'releasing')
                             or (pool is None and resting_failover.hold_state(seat) is resting_failover.Hold.HELD)):
                    proof = already_up
                else:
                    disposable_lease.admit(seat.ship, f"qd up {seat.name}")
                    proof = seat._up_with_pool_choice(resume, pool=pool, fresh_after_order=True, pool_once=pool_once)
        except endpoint.LocalUnavailable as error:
            raise ShipError(f'{seat.name}: {error}') from None
        except resume_target.Unproved as error:
            if error.pool is None:
                raise
            unproved = error
        if seat.is_up and intent:
            relaunch_intent.clear(runtime, seat.name, 'qd up')
    if unproved is not None:
        if resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
            choice = ['--pool-once' if pool_once else '--pool', pool] if pool is not None else []
            retry = shlex.join(['qd', 'up', seat.name, '--fresh', *choice])
            return [f'{seat.name}: {unproved.reason}; resting release remains held. '
                    f'An authorized operator can start a new conversation with {retry}']
        proof = fresh_handoff.resume_unproved(seat, unproved, caller=caller_of(seat.ship).lower(),
                                              selected_pool=pool, pool_once=pool_once).proof
    return [proof, service.start(seat.ship)]


def where(tmux: Tmux) -> str:
    """The server the ship runs on, as the last line of a whole ship's up."""
    if tmux.legacy:
        return f"tmux: this ship still runs on tmux's default server {tmux.socket}; {CUTOVER}"
    return f"tmux: the ship's own server {tmux.socket} · qd attach opens it"


def caller_of(ship: shipmod.Ship) -> str:
    """Who runs this qd: the seat it runs in, else a tended ship's admitted actor, else the ship's human."""
    from . import tended_access
    return tended_access.caller() or getattr(ship, 'operator', None) or 'the operator'


def cmd_down(args: argparse.Namespace) -> list[str] | str:
    ship = load_ship(args)
    from . import scratch_teardown
    root = scratch_teardown.bound_root(ship)  # a throwaway's down proves its renewals carried; an ordinary one is as was
    override = getattr(args, 'override', None)
    handoff = getattr(args, 'handoff', None)
    if handoff is not None and override is None:
        raise ShipError('--handoff names the reply an --override stop keeps, and is given with --override alone; '
                        'nothing was ended')
    if override is not None and (not args.seat or '@' in args.seat or args.seat not in getattr(ship, 'seats', {})
                                 or seatmod.is_leftover(ship, args.seat) or seatmod.is_check_scratch(ship, args.seat)):
        raise ShipError('--override stops one live declared seat of this ship, named; nothing was ended')
    if args.seat:
        if seatmod.is_leftover(ship, args.seat):
            proof = seatmod.down_leftover(ship, Tmux.for_ship(ship), args.seat)  # a temporary seat its run left behind
        elif seatmod.is_check_scratch(ship, args.seat):
            # It retires only a check with no home, hold or session left; the same check below proves that holds.
            proof = seatmod.down_check_scratch(ship, Tmux.for_ship(ship), args.seat)
        else:
            from . import caller_seat
            caller = caller_seat.read(ship, [seat_of(ship, name) for name in getattr(ship, 'seats', ())])
            # The person's word stands: the intent is cleared under the seat's claim, once its guard has passed.
            target = seat_of(ship, args.seat)
            proof = target.down(caller=caller, override=override, cleared_by=f'qd down by {caller_of(ship)}',
                                handoff=handoff)
            if override is not None:
                proof = _override_where(args.seat, proof, getattr(target, 'override_act', None))
        if root is None:
            return proof
        return [proof, *_carried(args, ship, root, [args.seat])]
    tmux = Tmux.for_ship(ship)
    relaunch_intent.clear_all(ship, f'qd down by {caller_of(ship)}')
    proofs = seatmod.bring_down(ship, tmux) + [service.stop(ship.runtime)]
    if not getattr(args, 'json', False):
        proofs[-1] = getattr(proofs[-1], 'down_text', proofs[-1])
    if tmux.legacy:
        proofs.append(f"tmux: brought down on tmux's default server {tmux.socket}, which is left running; "
                      f"qd up now starts this ship on its own server {shipsocket(ship)}")
    if root is not None:
        proofs += _carried(args, ship, root, None)
    if getattr(args, 'exit_code', 0) in (None, 0):  # a command that failed, its carried settlement too, keeps it
        from . import server_recovery
        server_recovery.retire_after_down(ship, tmux)  # only once every seat and the service are proved down
    return proofs


def _override_where(name: str, proof, act_id):
    """The override down's result, with the id of the act this very down recorded under its claim (Seat.down's
    override_act) and where its saved outcome is read. The record is not read again: a later act never shows here."""
    from . import override_stop
    if not isinstance(act_id, str) or not act_id or not isinstance(proof, str):
        return proof
    return f"{proof}\noverride {override_stop.where(name, dict(id=act_id))}"


def _carried(args: argparse.Namespace, ship, root: Path, names: list[str] | None) -> list[str]:
    """A throwaway's down: once its programs are ended, every renewal its seats hold is carried. The words say
    whether its scratch may now be removed by hand; a renewal not carried fails the command and names what stays."""
    from . import scratch_teardown
    settled = scratch_teardown.settle(ship, names)
    if settled.clear:
        if names is not None:
            return [*settled.lines, f"{', '.join(names)}'s renewal carried; the throwaway {root} stays for its other seats"]
        if others := scratch_teardown.siblings(ship):
            return [*settled.lines, f"every seat's renewal of {ship.folder.name} carried; the throwaway {root} must stay "
                    "until its other ships are down: " + "; ".join(others)]
        return [*settled.lines, f"every seat's renewal carried and every ship of the throwaway {root} is down · "
                "it may be removed"]
    args.exit_code = 1
    return [*settled.lines, scratch_teardown.retained_words(root, settled.reasons)
            + "; qd down again once the reason is settled"]


def cmd_attach(args: argparse.Namespace) -> None:
    """Replace this process with a tmux client on the ship's server, in the session asked for."""
    names = ([args.session] if args.session else []) + args.sessions
    if not args.follow and (args.record is not None or args.fit or len(names) > 1):
        raise ShipError('--record, --fit and multiple sessions require --follow')
    ship = load_ship(args)
    if args.follow:
        from . import follow
        return follow.run(ship, names, record=args.record, fit=args.fit)
    tmux = Tmux.for_ship(ship)
    if names:
        name = names[0]
        chosen = ship.sessions.get(name) or next(
            (s for s in ship.sessions.values() if s.title == name), None)
        if chosen is None:
            raise ShipError(f"no session {name!r}; this ship has " +
                            ", ".join(f"{key} ({s.title})" for key, s in ship.sessions.items()))
    else:
        chosen = next((s for s in ship.sessions.values() if s.human), None) or next(iter(ship.sessions.values()))
    if not tmux.has_session(chosen.title):
        raise ShipError(f"session {chosen.title!r} is not running on {tmux.socket}; qd up brings the ship up")
    argv = tmux.attach_argv(chosen.title)
    env = dict(os.environ)
    inside = env.get("TMUX", "").split(",")[0]
    if inside and tmux.socket and os.path.realpath(inside) == os.path.realpath(tmux.socket):
        argv = [*argv[:argv.index("attach-session")], "switch-client", "-t", argv[-1]]
    else:
        env.pop("TMUX", None)  # a terminal inside another tmux opens this one as a client of its own
        env.pop("TMUX_PANE", None)
    sys.stdout.flush()
    os.execvpe(argv[0], argv, env)


def cmd_ls(args: argparse.Namespace) -> Reading:
    from . import ship_inventory

    from_ship = os.environ.get('QD_SHIP')
    if (folder := ship_selection.by_name(args.ship or from_ship)) is not None:
        return ship_inventory.reading(str(folder), None)
    return ship_inventory.reading(args.ship, from_ship)


def cmd_render_lend(args: argparse.Namespace) -> str:
    from . import caller_seat, render_lend

    ship = load_ship(args)
    caller = caller_seat.read(ship, [seat_of(ship, name) for name in ship.seats])
    command = render_lend.Command(lambda: shipmod.load(ship.folder), caller)
    return command.run(args.action, args.engine, args.until, args.wait)


def cmd_restart(args: argparse.Namespace) -> str:
    if getattr(args, 'stalled', False):
        if getattr(args, 'cancel', None) is not None or getattr(args, 'release', False):
            raise ShipError('--stalled is asked alone, without --cancel or --release. Nothing was filed.')
        return stall_restart(load_ship(args), args.seat)
    return relaunch(load_ship(args), args.seat, resume=True, cancel=getattr(args, 'cancel', None),
                    release=getattr(args, 'release', False))


def stall_restart(ship: shipmod.Ship, name: str | None) -> str:
    """File the explicit restart of a seat whose turn has stalled (stalled_restart), bound to its launch and its
    measured step as read now; the service decides it once, at its first handling, against the same binding."""
    from . import caller_seat, desk_hearing, request_queue, stalled_restart, tended_access
    if not name or '@' in name:
        raise ShipError('qd restart --stalled names one seat of this ship. Nothing was filed.')
    seat = seat_of(ship, this_seat(ship, name))
    undone = f'{seat.name} was not restarted as stalled'
    if (actor := tended_access.actor()) is not None:
        if (refused := tended_access.authority(ship, actor, 'restart', seat)) is not None:
            raise ShipError(refused)
    if desk_hearing.is_desk(seat):
        raise ShipError(f"{undone}: the desk's stall restart is qd recover desk, by a systems seat. Nothing was filed.")
    caller = caller_seat.read(ship, [seat_of(ship, other) for other in getattr(ship, 'seats', ())])
    if caller.kind not in ('seat', 'terminal'):
        raise ShipError(f'{undone}: qd could not tell which seat this command came from ({caller.why}). '
                        'Nothing was filed.')
    filed = {}
    if caller.kind == 'seat':
        filed = dict(caller=caller.name, caller_origin=request_queue.launch_binding(seat_of(ship, caller.name)))
    if desk_hearing.is_person(seat) and caller.kind == 'seat' and getattr(
            getattr(ship, 'seats', {}).get(caller.name), 'role', None) != 'desk':
        raise ShipError(f"{undone}: an office seat's stall restart is the desk's or the operator's to ask. "
                        'Nothing was filed.')
    try:
        binding = stalled_restart.qualify(seat, stalled_restart.record_now(seat))
    except stalled_restart.Refused as error:
        raise ShipError(f'{undone}: {error}. Nothing was filed.') from None
    if not service.alive(ship.runtime):
        raise ShipError(f'{undone}: the service decides, and it is not running. Nothing was filed.')
    return service.request(ship.runtime, 'stall-restart', seat=seat.name, target=seat.name,
                           target_launch=binding['launch'], binding=binding, **filed)


def cmd_recover(args: argparse.Namespace) -> str:
    """File the one recovery step a desk that cannot hear allows now; the service decides and proves it."""
    from . import caller_seat, desk_hearing, request_queue
    ship = load_ship(args)
    seat = seat_of(ship, args.seat)
    if not desk_hearing.is_desk(seat) or '@' in args.seat:
        raise ShipError(f"{args.seat} is not this ship's desk; qd recover serves the desk alone. Nothing was filed.")
    caller = caller_seat.read(ship, [seat_of(ship, name) for name in getattr(ship, 'seats', ())])
    spec = getattr(ship, 'seats', {}).get(caller.name) if caller.kind == 'seat' else None
    if spec is None or spec.role != 'systems':
        raise ShipError('only a systems seat of this ship may ask to recover the desk. Nothing was filed.')
    try:
        bound = desk_hearing.select(seat)
    except desk_hearing.Unproved as error:
        raise ShipError(f'{seat.name}: {desk_hearing.REASON}: {error}. Nothing was filed.') from None
    if not service.alive(ship.runtime):
        raise ShipError(f'{seat.name} was not recovered: the service decides, and it is not running. Nothing was filed.')
    origin = request_queue.launch_binding(seat_of(ship, caller.name))
    stall = {}
    if bound.get('step') == desk_hearing.RESTART:
        from . import stalled_restart
        try:  # a stall measured now is bound to the request: the service admits that one alone, never a later one
            stall = dict(stall=stalled_restart.qualify(seat, stalled_restart.record_now(seat)))
        except stalled_restart.Refused:
            stall = {}
    return service.request(ship.runtime, 'recover', seat=seat.name, target=seat.name, caller=caller.name,
                           caller_origin=origin, target_launch=desk_hearing.launch_key(seat), **bound, **stall)


def cmd_release_move(args: argparse.Namespace) -> str:
    from . import request_queue, retry_caller

    ship = load_ship(args)
    retry_caller.operator_only(ship, 'release moves are requested from an operator shell')
    ship.seat(args.seat)
    verb = 'release-catch-up' if getattr(args, 'catch_up', False) else 'release-move'
    result = service.request(ship.runtime, verb, seat=args.seat, side=args.side, proof=args.proof,
                             canary=args.canary, after=args.after)
    if result == request_queue.RESTART_SETTLEMENT or result.startswith(('pending:', 'qd stopped waiting')):
        args.exit_code = 3
    elif result.startswith(('refused:', 'unknown request')):
        args.exit_code = 2
    return result


def cmd_release_qualify_route(args: argparse.Namespace) -> str:
    from . import program_rollout, retry_caller

    ship = load_ship(args)
    retry_caller.operator_only(ship, 'release route qualification is requested from an operator shell')
    return program_rollout.qualify_route(seat_of(ship, args.seat), args.pool, args.proof)


def cmd_release_qualify_retry(args: argparse.Namespace) -> str:
    from . import retry_caller
    from .servicectl import process_start

    qualification = args.retry_source()
    ship = load_ship(args)
    caller = retry_caller.admit(ship)  # an operator shell, or the first officer in that seat; never another seat
    attempt = getattr(args, 'attempt', 2)
    program = qualification.forms.PROGRAM
    asked = dict(act='asked', caller=caller.seat or 'operator', how=caller.how, digest=args.digest,
                 attempt=attempt, review=args.review, pid=os.getpid(), start=process_start(os.getpid()))
    retry_caller.record(ship, program, asked)  # before the act: its failure takes nothing, and says so

    def after(entry):  # never raises past the act: its own answer, code or exception stands
        if not retry_caller.record_after(ship, program, {**asked, 'act': 'outcome', **entry},
                                         journal=retry_caller.JOURNAL):
            try:
                sys.stderr.write(retry_caller.UNRECORDED_WARNING + '\n')
            except Exception:  # nor does the warning: a stream it cannot reach masks nothing of the act
                pass

    try:
        said = _release_qualify_retry(args, ship, qualification, attempt)
    except BaseException as error:
        after({'raised': error.__class__.__name__})
        raise
    after({'exit': getattr(args, 'exit_code', 0), 'outcome': said[:retry_caller.OUTCOME_CHARS]})
    return said


def _release_qualify_retry(args, ship, qualification, attempt) -> str:
    name, short, kept = {2: ('reviewed retry', 'retry', 'both attempts are kept'),
                         3: ('reviewed third attempt', 'third attempt', 'every earlier attempt is kept'),
                         4: ('reviewed fourth attempt', 'fourth attempt', 'every earlier attempt is kept')}.get(
        attempt, ('reviewed attempt', 'attempt', 'every earlier attempt is kept'))
    try:
        # Attempt 2 is taken exactly as it always was; every later attempt names itself.
        result = (qualification.retry(ship, args.digest, args.review) if attempt == 2 else
                  qualification.retry(ship, args.digest, args.review, attempt=attempt))
    except qualification.RetryRefused as refusal:
        args.exit_code = 2
        if refusal.spent:
            return f'refused: {refusal}; the {short} is already claimed, and {kept}'
        return f'refused: {refusal}; nothing was claimed or launched'
    if result.state == 'deferred':
        args.exit_code = 3
        return f'not started: {result.details[0]}; nothing was claimed'
    if result.state == qualification.EVIDENCE_ONLY:
        return f'the {name} ended {result.state}: {result.details[0]}; {kept}'
    args.exit_code = 1  # only a terminal result of the attempt's own evidence succeeds
    if result.state == 'held':
        return f'the {name} held at {result.stage} ({result.details[0]}); it is spent, and {kept}'
    return (f'the {name} is claimed and its result is not known ({result.details[0]}); it is spent, and '
            'running this command again settles it')


PUBLICATION_EXITS = {'published': 0, 'reverted': 0, 'refused': 2, 'held': 3}  # any other state: 1


def _publication_act(args, ship, verb: str, fields: dict, act) -> str:
    """One reviewed publication act, by an admitted caller (retry_caller.admit), recorded before it is taken and
    after it, in its own record beside the retry's: nothing is taken unrecorded. The act is the common core's, which
    its registration names (release_sources); its Outcome's state decides the exit code."""
    from . import retry_caller
    from .servicectl import process_start

    program = args.publication_program

    caller = retry_caller.admit(ship)
    asked = dict(act='asked', verb=verb, caller=caller.seat or 'operator', how=caller.how, pid=os.getpid(),
                 start=process_start(os.getpid()), **fields)
    retry_caller.record(ship, program, asked, journal=retry_caller.PUBLICATIONS)  # its failure takes nothing

    def after(entry):  # never raises past the act: its own answer, code or exception stands
        if not retry_caller.record_after(ship, program, {**asked, 'act': 'outcome', **entry}):
            sys.stderr.write(retry_caller.UNRECORDED_WARNING + '\n')

    try:
        try:
            core = args.publication_source()
        except ImportError:
            raise ShipError('the common publication is not installed here; nothing was published or reverted') from None
        outcome = act(core)
    except BaseException as error:
        after({'raised': error.__class__.__name__})
        raise
    args.exit_code = PUBLICATION_EXITS.get(outcome.state, 1)
    after({'state': outcome.state, 'result_commit': outcome.commit, 'exit': args.exit_code,
           'outcome': outcome.message[:retry_caller.OUTCOME_CHARS]})
    return f'{outcome.state}: {outcome.message}' + (f' ({outcome.commit})' if outcome.commit else '')


def cmd_release_publish_reviewed(args: argparse.Namespace) -> str:
    ship = load_ship(args)
    if not all(re.fullmatch(r'[0-9a-f]{64}', value or '') for value in (args.digest, args.admission)):
        raise ShipError('the candidate and admission digests are each 64 lowercase hexadecimal characters')
    return _publication_act(args, ship, 'publish', dict(digest=args.digest, admission=args.admission,
                                                        attempt=args.attempt, review=args.review),
                            lambda core: core.publish_reviewed(ship, args.digest, args.admission,
                                                               attempt=args.attempt, review=args.review))


def cmd_release_revert_publication(args: argparse.Namespace) -> str:
    ship = load_ship(args)
    if re.fullmatch(r'[0-9a-f]{40}', args.commit or '') is None:
        raise ShipError('a publication is taken back by its exact commit: all 40 lowercase hexadecimal characters')
    return _publication_act(args, ship, 'revert', dict(commit=args.commit),
                            lambda core: core.revert(ship, args.commit))


def cmd_release_default_check(args: argparse.Namespace) -> str:
    from .harness import release_sources

    check = getattr(release_sources.qualification_suite(args.program), 'default_hold', None)
    if check is None:
        raise ShipError(f'no default eligibility check for {args.program}')
    if not re.fullmatch(r'[0-9a-f]{64}', args.digest):
        raise ShipError('the bundle digest must be 64 lowercase hexadecimal characters')
    reason = check(load_ship(args), args.digest)
    if reason is not None:
        args.exit_code = 1
        return f'{args.program} bundle {args.digest} held ({reason})'
    return f'{args.program} bundle {args.digest} eligible for a reviewed default change'


def cmd_release_qualify_authorized(args: argparse.Namespace) -> str:
    from . import retry_caller
    from .harness import release_sources

    ship = load_ship(args)
    source = release_sources.authorized(args.program)
    review = getattr(args, 'retry_proof', None)
    if source is None or review is None or not source.daily_second(args.tag, args.archive_sha256, review):
        retry_caller.operator_only(ship, 'an authorized release is qualified from an operator shell')
    if source is None:
        raise ShipError(f'no reviewed one-use release authorization exists for {args.program}')
    try:
        if review is not None:
            result = source.qualify_reviewed_retry(ship, args.tag, args.archive_sha256, review)
        else:
            result = source.qualify_authorized(ship, args.tag, args.archive_sha256)
    except source.Refused as refusal:
        args.exit_code = 2
        return f'refused: {refusal}'
    except source.Held as hold:
        args.exit_code = 2
        said = f' (the verifier said: {hold.detail})' if getattr(hold, 'detail', None) else ''
        return f'held: {hold.reason.value}{said}; the authorization is not spent'
    except OSError:
        args.exit_code = 2
        return 'held: release storage was unavailable; read the authorization record before trying again'
    row = result['candidate']
    if result['state'] != 'consumed':
        args.exit_code = 3
        return (f"verified {row['path']} (bundle {row['bundle_digest']}); no attempt began "
                f"(qualification {result['outcome']}); the authorization is not spent")
    if result['outcome'] != 'passed':
        args.exit_code = 1
    return (f"qualification {result['outcome']}: {source.DISPLAY_NAME} {row['version']} {row['target']}, archive "
            f"{row['archive_sha256']}, bundle {row['path']} ({row['bundle_digest']}); "
            f"authorization spent at {result['consumed_at']}")


def cmd_release_review(args: argparse.Namespace) -> str:
    from . import request_queue, retry_caller

    ship = load_ship(args)
    retry_caller.operator_only(ship, 'release waves are reviewed from an operator shell')
    if args.review_verb == 'release-settle':
        ship.seat(args.seat)
        subject = dict(seat=args.seat, move=args.move, side=args.side, fresh=args.fresh)
    elif args.review_verb == 'release-depart':
        subject = dict(seat=args.seat, program=args.program)
    elif args.review_verb == 'release-restart-canary':
        ship.seat(args.seat)
        subject = dict(seat=args.seat)
    else:
        subject = dict(program=args.program)
    result = service.request(ship.runtime, args.review_verb, **subject, proof=args.proof, reason=args.reason)
    if result == request_queue.RESTART_SETTLEMENT or result.startswith(('pending:', 'qd stopped waiting')):
        args.exit_code = 3
    elif result.startswith(('refused:', 'unknown request')):
        args.exit_code = 2
    return result


def cmd_refresh(args: argparse.Namespace) -> str:
    """The refresh rule's one act. It is never direct: with the service down nothing is ended."""
    from . import handoff_refresh, request_answers
    ship = load_ship(args)
    seat = seat_of(ship, args.seat)
    if getattr(args, 'outcome', False):
        # Read-only: the request's one use record and the refresh requests still queued for it. Nothing is filed,
        # claimed or ended, and no service is needed (handoff_refresh.order_outcome).
        if args.why is not None or args.request_text or not args.order:
            raise ShipError(f"{seat.name}: qd refresh SEAT ORDER --outcome reads one request's outcome and takes no "
                            'other option but --request; nothing was filed or ended')
        found = handoff_refresh.order_outcome(ship.runtime, seat.name, args.order)
        request = getattr(args, 'request', None)
        reply = (handoff_refresh.request_reply(ship.runtime, seat.name, found, request,
                                               read_answer=request_answers.read)
                 if request is not None else None)
        lines, args.exit_code = handoff_refresh.lookup_reading(seat.name, found, reply)
        return '\n'.join(lines) + '\nThis reading filed and ended nothing.'
    if getattr(args, 'request', None) is not None:
        raise ShipError(f'{seat.name}: --request names a request to read with --outcome; nothing was filed or ended')
    if args.request_text:
        if not seat.spec.refresh:
            raise ShipError(f'{seat.name}: its declaration does not set refresh = true, so it takes no refresh request; '
                            'nothing was filed or ended')
        return f'subject: {handoff_refresh.SUBJECT}\n' + handoff_refresh.request_text(seat.session.human)
    if not args.order or args.why is None:
        raise ShipError(f"{seat.name}: qd refresh needs the request's id and the reason: qd refresh {seat.name} ORDER "
                        '--why compactions|plan-spent|asked; nothing was filed or ended')
    if not service.alive(ship.runtime):
        raise ShipError(f'{seat.name} was not started fresh. The service must decide, and it is not running. '
                        'Nothing was ended.')
    from . import counted_reply
    caller = os.environ.get('QD_SEAT') or None
    binding = counted_reply.prepare(seat, caller, order_id=args.order)
    options = dict(posted_reply=binding) if binding is not None else {}
    order = binding['target']['order'] if binding is not None else args.order
    try:
        answer = service.request(ship.runtime, 'refresh', seat=seat.name, order=order, why=args.why,
                                 caller=caller, **options)
    except ShipError as error:
        if str(error).startswith('service down'):
            raise ShipError(f'{seat.name} was not started fresh. The service must decide, and it is not running. '
                            'Nothing was ended.') from error  # servicectl refuses before it files anything
        raise
    if answer.startswith(('pending: the service has not answered', 'qd stopped waiting for request')):
        found = re.search(r'request ([0-9A-Za-z._-]+)', answer)
        request = found.group(1) if found else None
        head = (f'qd stopped waiting for the service to decide about {seat.name}'
                + (f' (request {request})' if request else ''))
        # The last read: what the records of this order show now, whichever request acted on it. A start or a failure
        # on record is its outcome; anything else stays unknown, this request's own answer included, and the lookup
        # is named with this request's queue name, so that a late answer of its own can still be read.
        try:
            now = handoff_refresh.order_outcome(ship.runtime, seat.name, args.order)
        except Exception:
            now = None
        lookup = handoff_refresh.lookup_command(seat.name, now, request)
        again = (f' {lookup} reads it again, with this request\'s own answer once it has one, and files nothing.'
                 if lookup else '')
        if now is not None and now.state in ('started', 'failed'):
            args.exit_code = now.exit
            return (f'{head}, but the records of request {now.order} now show its outcome: {now.words}. This request\'s '
                    f'own answer was not read.{again}')
        args.exit_code = 3
        return (f'{head}, so the result is unknown. The service may have started it fresh, may have refused it, or '
                'may still be at it.' + (f' Its records now: {now.words}.' if now is not None else '')
                + (f' Read its outcome with {lookup} before any other step; that reading files and ends nothing.'
                   if lookup else ' Read qd status before any other step.'))
    # Only a proved start is 0, by this request or, said as such, by another for the same order (taken_line): refused
    # (nothing ended, or an older service that knows no refresh) 2, failed after it began 4, and anything else, an
    # unknown result included, 3.
    first = answer.splitlines()[0] if answer else ''
    args.exit_code = (0 if first in (handoff_refresh.started_line(seat.name, order),
                                     handoff_refresh.taken_line(seat.name, order)) else
                      2 if answer.startswith(('refused: ', 'unknown request')) else
                      4 if answer.startswith('failed: ') else 3)
    if args.exit_code == 3 and '--outcome' not in answer:
        # A result unknown, an outcome unknown, an unreadable answer or a restart's settlement: the read-only lookup.
        try:
            lookup = handoff_refresh.lookup_command(
                seat.name, handoff_refresh.order_outcome(ship.runtime, seat.name, args.order))
        except Exception:
            lookup = None
        if lookup:
            return f'{answer}\n{lookup} reads its outcome from the records alone and files nothing.'
    return answer


def cmd_fresh(args: argparse.Namespace) -> str:
    readiness = getattr(args, 'readiness', None)
    if readiness is not None and (not args.release or args.cancel is not None):
        raise ShipError('--readiness requires an own fresh --release request')
    if getattr(args, 'outcome', None) is not None:
        if (getattr(args, 'cancel', None) is not None or getattr(args, 'release', False)
                or getattr(args, 'approval_form', False) or getattr(args, 'approval', None) is not None):
            raise ShipError('--outcome reads one seat\'s counted fresh-start attempts and takes no other option')
        from . import refresh_attempts
        ship = load_ship(args)
        return refresh_attempts.render(ship.runtime, this_seat(ship, args.seat), args.outcome or None)
    return relaunch(load_ship(args), args.seat, resume=False, cancel=getattr(args, 'cancel', None),
                    release=getattr(args, 'release', False), approval_form=bool(getattr(args, 'approval_form', False)),
                    approval=getattr(args, 'approval', None), readiness=readiness)


def cmd_cancel(args: argparse.Namespace) -> str:
    from . import request_queue, tended_access
    if tended_access.actor() is not None:
        raise ShipError('A tended ship\'s actor cannot cancel requests.')
    ship = load_ship(args)
    return request_queue.cancel(ship.runtime, identifier=args.request, seat_allowed=lambda name: name in ship.seats)


@lifecycle.explicit()
def cmd_fresh_ready(args: argparse.Namespace) -> str:
    from . import compaction
    ship = load_ship(args)
    seat = seat_of(ship, this_seat(ship, args.seat))
    if args.cancel:
        with seat._lifecycle():
            return compaction.disarm(seat, 'readiness cancelled; handoffs remain open')
    if os.environ.get('QD_SEAT') != seat.name or not args.at_break or not args.handoff:
        raise ShipError('fresh-ready requires the seat itself, --handoff and explicit --at-break')
    if args.request is None:
        return compaction.attest_manual(seat, args.handoff)
    if not args.request:
        raise ShipError('--request requires a compaction request id')
    if not service.alive(ship.runtime):
        raise ShipError('service down; readiness not confirmed')
    act = compaction.prepare_ready(seat, args.request, args.handoff)
    return service.request(ship.runtime, 'fresh-ready', seat=seat.name, **act)


def direct_contract(seat) -> bool:
    """Whether qd fresh answers a counted start as the act itself does (servicectl.request_counted's ``direct``):
    for an idle seat asked from an ordinary shell, where the act once ran in this process. A working seat, or a tended
    ship's actor, reads the queued request's answer as it always did."""
    from . import tended_access
    return tended_access.actor() is None and seat.is_working() is False


@lifecycle.explicit()
def relaunch(ship: shipmod.Ship, name: str | None, resume: bool, cancel=None, release=False, *,
             approval_form=False, approval=None, readiness=None) -> str:
    """Retain known-idle manual recovery; working seats use the service's queued proof. ``release`` is the
    seat's own word that what it has running may be lost: only the seat itself can give it, for itself."""
    from . import counted_approval, request_queue, tended_access
    approved = approval_form or approval is not None
    try:
        target = this_seat(ship, name)
    except ShipError:
        if approved:
            raise counted_approval.Refused('seat') from None
        raise
    if approved and (cancel is not None or release):
        raise counted_approval.Refused('options')
    if approval_form and approval is not None:
        raise counted_approval.Refused('both')
    if approval is not None and (not isinstance(approval, str) or not approval):
        raise counted_approval.Refused('id')
    if (actor := tended_access.actor()) is not None:
        # A tended ship's actor is judged for this seat before anything below changes its state: a seat in a
        # human's session keeps its hold and its intent. The service judges the request again when it comes.
        verb = 'restart' if resume else 'fresh'
        if (refused := tended_access.authority(ship, actor, verb, seat_of(ship, target))) is not None:
            raise ShipError(refused)
    if cancel is not None:
        answer = request_queue.cancel(ship.runtime, target, None if cancel == '*' else cancel)
        from . import delivery_hold  # the one explicit way to abandon a delivery hold before its deadline
        if delivery_hold.cancel(ship.runtime, target) is not None:
            answer += f'\n{target}: deliveries held for its fresh start resume now'
        return answer
    seat = seat_of(ship, target)
    if approval_form:
        return counted_approval.render(seat)
    if approval is not None:
        # Always the service, including a seat that is idle. Nothing is lifted and the cached handoff is not used.
        return counted_approval.file_request(ship, seat, approval)
    if release and os.environ.get('QD_SEAT') != seat.name:
        raise ShipError(f"--release is {seat.name}'s own word: only {seat.name} itself can release what it has "
                        'running; nothing asked')
    word = dict(release=True) if release else {}
    from . import handoff_refresh, write_bound
    # Working seats must be able to queue while the claim is held. The transition checks again under its claim.
    resting_failover.require_clear(seat)
    if release and not resume and tended_access.actor() is None:
        from . import counted_reply
        context = counted_reply.prepare_self(seat, readiness)
        if context is not None:
            if seat.session.human:
                from . import caller_seat
                caller = caller_seat.read(ship, [seat_of(ship, key) for key in ship.seats])
                if caller.kind != 'seat' or caller.name != seat.name:
                    raise ShipError(counted_reply.STALE)
            # Waiting here would keep the very turn the service must see end open.
            return service.request_counted(ship.runtime, dict(seat=seat.name, resume=False, release=True),
                                           context, wait=0)
    if readiness is not None:
        raise ShipError('only the posting seat may give its own readiness lines')
    if tended_access.actor() is None and getattr(getattr(seat, 'session', None), 'human', False):
        # Chosen before anything below changes a file: a seat's process asking about a person's seat goes to the
        # service's person rules, whatever the target's activity reads; only an ordinary terminal keeps the rest.
        from . import caller_seat
        caller = caller_seat.read(ship, [seat_of(ship, name) for name in getattr(ship, 'seats', ())])
        if caller.kind != 'terminal':
            return person_seat_by_service(ship, seat, resume, word, caller)
    counted = None
    if not resume:
        from . import refresh_attempts
        # A plain repeat while still on the bound act finds that attempt first, before the selection below, which may
        # now hold on the act's own unsettled start: it joins the same attempt, or is refused as a conflict.
        spec = getattr(seat, 'spec', None)
        countable = bool(getattr(spec, 'fresh_after_compactions', None) or getattr(spec, 'refresh', None))
        open_ = [entry for entry in (refresh_attempts.lookup(ship.runtime, seat.name) if countable else ())
                 if entry['phase'] not in refresh_attempts.SETTLED]
        # The launch is read only where an open attempt could be bound to it: an ordinary path reads nothing new.
        origin = request_queue.launch_binding(seat) if open_ else None
        bound = [entry for entry in open_ if entry.get('origin') == origin]
        if len(bound) > 1:
            raise ShipError(f'{seat.name}: more than one pending counted fresh-start attempt names its launch; held, '
                            'nothing filed')
        if bound:
            entry = bound[0]
            # The joined record as it reads now, never the one the matched attempt carries: a changed or missing one is
            # a conflict or a hold. This call joins that attempt or files nothing.
            record = handoff_refresh.joined_record(seat)
            if record is None:
                raise ShipError(f'{seat.name}: its record is not joined to its launch, so attempt {entry["attempt"]} '
                                'cannot be joined; held, nothing filed')
            return service.request_counted(ship.runtime, dict(seat=seat.name, resume=False, **word), dict(
                caller=tended_access.caller(), origin=origin, expected_handoff=entry.get('handoff'),
                counted_request=entry.get('counted_request'), counted_record=record), join_only=entry['attempt'],
                direct=direct_contract(seat))
        from . import requested_start
        # A lapsed reservation's successor, by the one rule.
        state, refusal = requested_start.displace(seat, ship.runtime)
        if state == 'refused':
            from . import end_proof  # a refusal or a failed save: never a different route
            raise end_proof.Held(end_proof.words(seat, 'fresh', refusal, look=False))
        candidate, why = handoff_refresh.explicit_handoff(seat, post.Store(ship.runtime))
        if candidate is not None:
            counted = candidate[1].id
            record = handoff_refresh.joined_record(seat)
            if record is None:
                raise ShipError(f'{seat.name}: its record is not joined to the counted handoff launch; nothing filed')
            # Always the service, an idle seat included: the published request is the one filing point, and from it
            # the service alone owns the act. No direct start, and no fallback to one on any uncertainty. An idle
            # seat keeps qd fresh's own contract for the answer: a refusal raises, as the act itself raised.
            from . import counted_reply
            binding = counted_reply.prepare(seat, tended_access.caller(), candidate=candidate)
            options = dict(posted_reply=binding) if binding is not None else {}
            return service.request_counted(ship.runtime, dict(seat=seat.name, resume=False, **word), dict(
                caller=tended_access.caller(), origin=request_queue.launch_binding(seat) if origin is None else origin,
                expected_handoff=counted, counted_request=candidate[0].id, counted_record=record, **options),
                direct=direct_contract(seat))
        elif why == handoff_refresh.COUNTED_UNSETTLED:
            from . import end_proof
            unsettled = handoff_refresh.unsettled_words(seat)
            raise end_proof.Held(end_proof.words(seat, 'fresh', f'{why}. {unsettled}' if unsettled else why,
                                                 look=False))
    if counted is None:  # ordinary explicit recovery retains the actor's existing authority
        write_bound.lift(ship.runtime, seat.name, f"qd {'restart' if resume else 'fresh'} by {caller_of(ship)}")
        if not resume:
            relaunch_intent.clear(ship.runtime, seat.name, f'qd fresh by {caller_of(ship)}', keep_resting=True)

    def ask_service():
        origin = request_queue.launch_binding(seat)
        try:
            return service.request(ship.runtime, 'relaunch', seat=seat.name, resume=resume, **word,
                                   caller=tended_access.caller(), origin=origin)
        except ShipError:
            if not resume or service.alive(ship.runtime):
                raise
            from .harness import resume_target
            if request_queue.launch_binding(seat) != origin:
                raise
            try:
                seat.require_restart_target()
            except resume_target.Unproved as error:
                return restart_needs_handoff(ship, seat, error)
            raise

    if tended_access.actor() is not None or seat.is_working() is not False:
        return ask_service()  # a tended ship's actor acts only through this ship's service, which records it
    kind = 'restart' if resume else 'fresh'
    with request_queue.direct(ship.runtime, seat.name, kind) as retired:
        suffix = f'; retired pending relaunch request(s): {", ".join(retired)}' if retired else ''
        working = seat.is_working()
    if working is False:
        try:
            if resume:
                proof = seat.restart()
            else:
                with post.holder('fresh start'):
                    if getattr(seat, 'withdrawn_pool', None) is not None:
                        proof = seat.fresh(explicit=True)
                    else:
                        proof = seat.fresh()
        except ShipError as error:
            from .harness import resume_target
            from .seat import TransitionBusy
            if not resume:
                from . import end_proof, refused_fresh  # a person's seat keeps the refusal while it cannot hear
                if isinstance(error, TransitionBusy):
                    refused_fresh.record(seat, 'direct', refused_fresh.classify('post-busy'))
                elif isinstance(error, end_proof.Held):
                    refused_fresh.record(seat, 'direct', refused_fresh.classify(None, 'input waits'))
            if isinstance(error, resume_target.Unproved) and not seat.session.human:
                proof = restart_needs_handoff(ship, seat, error)
            elif retired and isinstance(error, TransitionBusy):
                error.retired = list(retired)  # named after its whole line, which the command's printer gives
                raise
            elif retired:
                raise ShipError(str(error) + suffix) from error
            else:
                raise
        return proof + suffix
    # The existing working guard is rechecked after writer coordination, so
    # waiting for that lock never turns a direct act into an unexamined restart.
    return ask_service() + suffix


def person_seat_by_service(ship, seat, resume, word, caller) -> str:
    """A person's seat, asked about from a seat's process: the service decides by its person rules, or nothing ends.

    Nothing here lifts a write bound, retires a request, clears an intent or starts anything in this process."""
    from . import request_queue
    done = 'restarted' if resume else 'started fresh'
    if caller.kind != 'seat':
        raise ShipError(f'{seat.name} was not {done}. qd could not tell which seat this command came from '
                        f'({caller.why}). Nothing was ended.')
    down = ShipError(f'{seat.name} was not {done}. This command came from a seat, so the service must decide, and '
                     'it is not running. Nothing was ended.')
    if not service.alive(ship.runtime):
        raise down
    if not resume and not word:
        from . import counted_reply
        binding = counted_reply.prepare(seat, caller.name)
        if binding is not None:
            target = binding['target']
            return service.request_counted(ship.runtime, dict(seat=seat.name, resume=False), dict(
                caller=caller.name, origin=target['origin'], expected_handoff=target['handoff'],
                counted_request=target['order'], counted_record=target['record'], posted_reply=binding))
    try:
        answer = service.request(ship.runtime, 'relaunch', seat=seat.name, resume=resume, **word,
                                 caller=caller.name, origin=request_queue.launch_binding(seat))
    except ShipError as error:
        if str(error).startswith('service down'):
            raise down from error  # servicectl refuses before it files anything: no service has the request
        raise
    if answer.startswith(('pending: the service has not answered', 'qd stopped waiting for request')):
        # Filed: a service that stopped since may already have taken it, so nothing here says it did not act.
        found = re.search(r'request ([0-9A-Za-z._-]+)', answer)
        return (f'qd stopped waiting for the service to decide about {seat.name}'
                + (f' (request {found.group(1)})' if found else '') + ', so the result is unknown. The service may '
                'still apply or refuse it. Check whether it took effect before asking again.')
    return answer


def restart_needs_handoff(ship, seat, error) -> str:
    if seat.session.human:
        raise error
    from . import fresh_handoff
    return fresh_handoff.resume_unproved(seat, error, caller=caller_of(ship).lower()).proof


def cmd_stop(args: argparse.Namespace) -> str:
    ship = load_ship(args)
    seat = seat_of(ship, this_seat(ship, args.seat))
    if seat.session.human:
        raise ShipError(f"{seat.name} sits in a human's session; the ship sends no controls into a human's session")
    relaunch_intent.clear(ship.runtime, seat.name, f'qd stop by {caller_of(ship)}')  # stays as the person left it
    return service.request(ship.runtime, "stop", seat=seat.name, **actor_field())


def cmd_submit(args: argparse.Namespace) -> str:
    ship = load_ship(args)
    seat = seat_of(ship, args.seat)
    if seat.session.human:
        raise ShipError(f"{seat.name} sits in a human's session; nothing is pressed in a human's session")
    return service.request(ship.runtime, "submit", seat=seat.name, **actor_field())


def actor_field() -> dict:
    """A tended ship's admitted actor, named in the request so that this ship's service checks and records it."""
    from . import tended_access
    return {'caller': tended_access.actor()} if tended_access.actor() is not None else {}


def _act(args: argparse.Namespace, kind: str, **data) -> str:
    """qd press and qd type: refused here first when the caller may not act, then decided by the service."""
    from . import acts
    ship = load_ship(args)
    seat = seat_of(ship, args.seat)
    from . import tended_access
    caller = tended_access.caller() or None
    if reason := acts.authority(ship, caller, seat, desk=kind == "press"):  # the service decides the desk's screen
        raise ShipError(reason)
    if kind == "press":
        from . import press_outcome
        data["target_launch"] = press_outcome.binding(seat)
    return service.request(ship.runtime, kind, seat=seat.name, caller=caller, **data)


def cmd_hold_program(args: argparse.Namespace) -> str:
    from types import SimpleNamespace
    from . import caller_seat, program_holds, tended_access

    ship = load_ship(args)
    target = ship.seat(args.seat).name
    # Let the caller's reader handle an individual seat whose launch cannot be read.
    launches = (SimpleNamespace(name=name, launched=lambda name=name: seat_of(ship, name).launched())
                for name in ship.seats)
    caller = caller_seat.read(ship, launches)
    if tended_access.actor() is not None:
        raise ShipError(program_holds.AUTHORITY)
    program_holds.authority(ship, caller.kind, caller.name)
    data = {}
    if args.action == 'set':
        program_holds.set_values(args.until, args.reason)
        data.update(until=args.until, reason=args.reason)
    return service.request(ship.runtime, 'hold-program', seat=target, action=args.action,
                           caller_kind=caller.kind, caller=caller.name, **data)


def cmd_press(args: argparse.Namespace) -> str:
    return _act(args, "press", choice=args.choice)


def cmd_type(args: argparse.Namespace) -> str:
    return _act(args, "type", line=args.line)


def cmd_profile_status(args: argparse.Namespace) -> str:
    """Refused here first when the caller may not ask; then the service decides and names the file."""
    from . import status_profile
    ship = load_ship(args)
    caller = os.environ.get("QD_SEAT") or None
    if reason := status_profile.authority(ship, caller):
        raise ShipError(reason)
    return service.request(ship.runtime, "profile-status", caller=caller)


def cmd_set_aside(args: argparse.Namespace) -> str:
    return _act(args, "set-aside", journal=args.journal)


def cmd_credential(args: argparse.Namespace) -> str:
    from . import credential

    ship = load_ship(args)
    caller = os.environ.get("QD_SEAT")

    def choose(words):
        print("\n".join(words), file=sys.stderr if args.json else sys.stdout, flush=True)
        prompt = ("Keep the home or move it to private evidence? [keep/remove] " if caller is None
                  else "Keep the home in place? [keep] ")
        print(prompt, end="", file=sys.stderr, flush=True)
        return sys.stdin.readline().strip().lower()

    return credential.release(ship, Tmux.for_ship(ship), args.seat, caller, choose)


def cmd_set(args: argparse.Namespace) -> list[str]:
    from . import tended_access
    word = getattr(args, 'on_operator_word', False)
    if getattr(args, 'outcome', None) is not None:
        from . import selection_outcome
        if (not args.seat or args.changes or args.adopt or args.declare or args.departure or word
                or tended_access.actor() is not None):
            raise ShipError('qd set SEAT --outcome REQUEST reads one selection and takes no changes or other options')
        ship = load_ship(args)
        return [selection_outcome.lookup(ship.runtime, ship.seat(args.seat).name, args.outcome)]
    if word and tended_access.actor() is None:
        raise ShipError("--on-operator-word is the desk's, on a tended ship alone; nothing was set")
    return set_seat(load_ship(args), args.seat, list(args.changes), adopt_running=args.adopt,
                    declaration_edit=getattr(args, 'declare', False), operator_word=word,
                    departure=getattr(args, 'departure', None))


def set_seat(ship: shipmod.Ship, name: str | None, changes: list[str], *, adopt_running: bool = False,
             declaration_edit: bool = False, operator_word: bool = False, departure=None) -> list[str]:
    """The qd set selection/write/application path, also used by setup's existing-seat edits."""
    if name and "=" in name:  # qd set model=x from inside a seat: the seat is this one
        changes.insert(0, name)
        name = None
    seat = seat_of(ship, this_seat(ship, name))
    from . import tended_access
    if (actor := tended_access.actor()) is not None:
        # The target's own copy proves it again, for this seat: its live settings alone, never in a human's session.
        if (refused := tended_access.authority(ship, actor, 'set', seat, word=operator_word)) is not None:
            raise ShipError(refused)
        if adopt_running or declaration_edit or not changes or any(
                change.partition('=')[0].removeprefix('settings.') not in tended_access.LIVE_SET_KEYS
                for change in changes):
            raise ShipError(f"qd set on a tended ship sets only {', '.join(sorted(tended_access.LIVE_SET_KEYS))}")
    if departure is not None and (adopt_running or declaration_edit or len(changes) != 1
                                  or not changes[0].startswith('pool=') or ',' in changes[0]):
        raise ShipError('--departure requires a single pool selection')
    if adopt_running:
        return adopt(ship, seat)
    if not changes:
        raise ShipError("nothing to set: give KEY=VALUE pairs, as in model=MODEL, or --adopt")
    if seat.spec.pool_choices:
        for change in changes:
            key = change.partition("=")[0].removeprefix("settings.")
            if change.startswith("settings.") or key in {"harness", "model", "effort", "model_mode", "effort_mode"} or key not in shipmod.SEAT_KEYS:
                raise ShipError("inline pool choices: edit harness, model, effort and program settings in ship.toml; qd set cannot select their scope")
    pool_changes = [raw for key, _, raw in (change.partition("=") for change in changes) if key == "pool"]
    if pool_changes:
        inline = seat.declaration.pool_choices or seat.withdrawn_pool is not None
        standalone_pool = len(changes) == 1 and changes[0].startswith("pool=") and "," not in pool_changes[0]
        if not declaration_edit and (inline or standalone_pool):
            return [select(ship, seat, changes, departure=departure)]
        if inline:
            raise ShipError("inline pool choices: edit the pool declaration in ship.toml")
    parsed = []
    for change in changes:
        key, equals, raw = change.partition("=")
        if not equals:
            raise ShipError(f"{change!r} is not KEY=VALUE")
        key = key.removeprefix("settings.")
        table = f"seats.{seat.name}" if key in shipmod.SEAT_KEYS else f"seats.{seat.name}.settings"  # the program's own keys
        parsed.append((table, key, raw))
    # One edit: a seat's program and its pool are only valid together, so all are validated and written at once.
    from . import compaction

    # Each value is checked against its adapter's declared choices before anything is written, so a malformed control
    # is never saved, even for a seat that is down: the adapter it will run under, where this edit switches it.
    switched = next((raw for _, key, raw in parsed if key == 'harness'), None)
    adapter = seat.harness
    if switched is not None:
        adapter = harnesses.get(switched) if switched in harnesses.NAMES else None
    for table, key, raw in parsed:
        if adapter is not None and (control := adapter.control(key)) is not None and (
                refused := adapter.written_value_error(control, raw)) is not None:
            raise ShipError(f"{key}={raw!r} is not one of {adapter.name}'s declared choices: {refused}; nothing was written")

    def declared(table, key, raw):
        # A program setting whose ship-file form its adapter declares (a tier whose standard is the key's absence).
        if table.endswith('.settings') and (form := (adapter or seat.harness).declared_setting(key, raw)) is not None:
            return form
        return parse_value(raw)

    edits = [(table, key, declared(table, key, raw)) for table, key, raw in parsed]
    if any(key in {'model_mode', 'effort_mode'} for _, key, _ in edits):
        candidate = ship.file.read_text()
        for table, key, value in edits:
            candidate = shipmod.edit(candidate, table, key, value)
        shipmod._validate(shipmod._from_text(candidate, ship.folder))  # before even a runtime fence/write
    threshold = next((value for _, key, value in edits if key == 'fresh_after_compactions'), None)
    if threshold is not None or seat.spec.fresh_after_compactions or compaction.path(ship.runtime, seat.name).exists():
        shipmod.fence(ship)
        with post.admission(ship.runtime, seat.name):
            written = shipmod.set_values(ship, edits)
            compaction.disarm_locked(seat, 'declaration changed; renew readiness',
                                     disabled=(threshold == 0) if threshold is not None else None,
                                     clear_transition=False)
    else:
        written = shipmod.set_values(ship, edits)
    switching = any(key == "harness" for _, key, _ in parsed)
    proofs = []
    for proof, (_, key, raw) in zip(written, parsed):
        proofs.append(proof)
        if key == "pool":
            proofs.append(pool_order_guidance(ship, seat, raw, switching=switching))
        else:
            proofs.append(apply_control(ship, seat, key, raw, operator_word=operator_word))
    return proofs


def select(ship: shipmod.Ship, seat: seatmod.Seat, changes: list[str], *, departure=None) -> str:
    """Select a declared destination by the path failover uses.

    The service applies a live choice at the next proved idle break. The declaration is untouched.
    """
    if len(changes) != 1:
        raise ShipError(f"{seat.name}: select a pool alone, as in qd set {seat.name} pool=<choice>")
    pool = changes[0].partition("=")[2]
    pools = seat.declaration.pools
    if pool not in pools:
        raise ShipError(f"{seat.name}: {pool!r} is not one of its declared choices ({', '.join(pools)})")
    from .subscription_choice import manual_reason
    manual_reason(seat, pool, departure)
    if not seat.is_up:
        return choose_for_launch(seat, pool, departure=departure)
    from .request_queue import launch_binding
    return service.request(ship.runtime, "select", seat=seat.name, pool=pool, origin=launch_binding(seat),
                           **({'departure': departure} if departure else {}))


@lifecycle.explicit()
def choose_for_launch(seat: seatmod.Seat, pool: str, *, departure=None) -> str:
    """A down seat has no turn to wait for: the choice is written, and its next qd up launches there."""
    with seat._lifecycle():
        if seat.is_up:
            raise ShipError(f"{seat.name} came up meanwhile; ask again, and the service moves it when idle")
        if seat.launched() is not None:
            raise ShipError(f"{seat.name}: its last launch is still on file, its pane gone; qd down {seat.name} "
                            "retires it, then qd set chooses the pool for the next launch")
        selected = seat.declaration.for_pool(pool)
        seat._accept_pool(selected, seat.ship.pool(pool))
        from .subscription_choice import manual_reason
        manual_reason(seat, pool, departure)
        seat.move_to(pool, explicit=True, departure=departure)
    duration = 'for its next launch' if seat.ship.pool(pool).paid_by_key else 'for its next launch and saved for later starts'
    return f"{seat.name}: pool {pool} chosen {duration} (it is down); qd up {seat.name} launches it there"


def adopt(ship: shipmod.Ship, seat: seatmod.Seat) -> list[str]:
    """Write launch-ready settings for the model and effort the seat is running."""
    if seat.spec.pool_choices:
        raise ShipError("inline pool choices: --adopt is unavailable; edit each choice's model and effort in ship.toml")
    from .harness.model_adoption import launch_model

    record = seat.record()
    state, screen = watch.setting_sources(seat, record)
    model = launch_model(seat, record, state, screen)
    effort = (state.effort if state else None) or (screen.shows.get("effort") if screen else None)
    settings = [(key, value) for key, value in (("model", model), ("effort", effort)) if value]
    if not settings:
        raise ShipError(f"{seat.name}: nothing to adopt; its record and screen show no model or effort yet")
    edits = []
    for key, value in settings:
        edits.append((f"seats.{seat.name}", key, value))
        if getattr(seat.spec, f'{key}_mode') is not None:
            edits.append((f"seats.{seat.name}", f'{key}_mode', 'named'))
    return shipmod.set_values(ship, edits)


def pool_order_guidance(ship: shipmod.Ship, seat: seatmod.Seat, raw: str, *, switching: bool = False) -> str:
    """What a written pool order does to the running choice: a restart keeps a declared current pool until it is
    spent, and a launch of a down seat takes the pool Seat.launch_choice gives."""
    if switching:  # a fresh start decides its own pool; a down seat's is its fresh up, which moves home and selection
        if not seat.is_up:
            return f"  pool written; {seat.name} is down: qd up {seat.name} --fresh applies it with the harness"
        return f"  pool written; qd fresh {seat.name} applies it with the harness"
    value = parse_value(raw)
    pools = [value] if isinstance(value, str) else [str(name) for name in value]
    current = seat.pool.name if seat.is_up else None
    if current is not None and current in pools:
        if current == pools[0]:
            return f"  pool order written; {seat.name} already runs on {current}, its first choice; nothing moves"
        return (f"  pool order written; {seat.name} stays on {current} until it is spent, a restart included; "
                f"qd set {seat.name} pool={pools[0]} moves it to {pools[0]} at its next idle moment")
    try:
        choice, why = seat_of(shipmod.load(ship.folder), seat.name).launch_choice()
        where = f'{choice} ({why})'
    except ShipError as error:
        where = f'a pool not known now ({error})'
    if current is None:
        return f"  pool order written; {seat.name} is down: qd up {seat.name} launches it on {where}"
    return (f"  pool order written; {current} is no longer declared: {seat.name} keeps running there, "
            f"and its next launch takes {where}")


def apply_control(ship: shipmod.Ship, seat: seatmod.Seat, key: str, value: str, *, operator_word: bool = False) -> str:
    """Hand a written change to the service, or say when the declaration is used."""
    if key in {'model_mode', 'effort_mode'}:
        return f"  {key} written; qd restart {seat.name} applies it"
    if key == 'fresh_after_compactions':
        return '  compaction threshold applies on the service tick; 0 disables it and leaves all posts open'
    if key == 'refresh':
        return '  refresh written; qd refresh reads it each time, so it holds at once'
    if key == 'fresh':
        return '  fresh written; the service reads it on its next tick, and qd up uses it when bringing the seat up'
    if key == 'up':
        return ('  up written; it starts and stops nothing by itself: the service reads it on its next tick, '
                'and qd up uses it when bringing up the ship')
    if key in {'role', 'session'}:
        return f'  {key} written; the service reads it on its next tick, and the next launch uses the new {key}'
    control = seat.harness.control(key)
    if key == 'harness' and not seat.is_up:
        return f"  {key} written; {seat.name} is down: qd up {seat.name} --fresh applies it"
    if key in RESTART_CONTROLS:
        return f"  {key} written; qd {RESTART_CONTROLS[key]} {seat.name} applies it"
    if key not in shipmod.SEAT_KEYS and (control is None or control.session is None):
        return f"  {key} written under [seats.{seat.name}.settings]; qd restart {seat.name} passes it to the program"
    if control is None or control.session is None:
        return f"  {key} written; qd restart {seat.name} applies it"
    # Deferred is written for the next start, never typed later by itself. A program whose resumed conversation
    # keeps its own settings takes it at a fresh start; a resume may keep what the conversation had.
    fresh_only = getattr(seat.harness, 'decisive_controls', False)
    later = f"a fresh start of {seat.name} takes it, and a resumed conversation may keep its own"
    # Only the command the running version may carry is ever named or typed: none for a value the launch takes but
    # no live command does (an effort outside that version's live choices), nor for another or an unknown version.
    # One reading of the pane decides the whole outcome: the version, the command, the hold and the branch all come
    # from it, so a pane that changes meanwhile can never drop a hold and file the change on a later reading.
    up = seat.is_up
    version = seat.harness.running_version(seat) if up else None  # read once, for the command and the hold
    command = seat.harness.session_command(control, value, version) if up else None
    hold = getattr(seat.harness, 'live_control_hold', None)  # declared by an adapter whose controls need it
    missing = hold(control, value, version) if hold is not None and up else None
    if seat.session.human:  # the person decides first: nothing is filed, typed or held on their seat
        guidance = f", or type {command} there" if command else ""
        then = (service.LIVE_DEFERRED if missing is not None
                else later if fresh_only else f'qd restart {seat.name} applies it')
        return f"  {key} written; the ship sends no controls into a human's session: {then}{guidance}"
    if not up:
        return (f"  {key} written; {seat.name} is down: {later}" if fresh_only else
                f"  {key} written; {seat.name} is down, so qd up {seat.name} applies it")
    if fresh_only and command is None:
        return f"  {key} written; {seat.name}'s program has no measured live form of {key}={value}: {later}"
    if missing is not None:
        # Held by name before the service is asked: nothing queued, typed later or restarted; it promises only what is
        # known of the next launch and of a resumed conversation.
        return (f"  {key} written; its live change is held: {missing}; nothing is typed later and nothing restarts "
                f"{seat.name}: {service.LIVE_DEFERRED}")
    word = {'on_operator_word': True} if operator_word else {}  # recorded with the act, for the service to prove
    return "  " + service.request(ship.runtime, "control", seat=seat.name, name=key, value=value, **actor_field(),
                                  **word)


def cmd_controls(args: argparse.Namespace) -> Reading:
    if getattr(args, 'harness', None):
        if args.seat:
            raise ShipError('controls: choose a seat or --harness, not both')
        from .setup_proposal import new_effort

        reader = harnesses.get(args.harness)
        defaults = reader.default_metadata()
        model = defaults.model.value if defaults.model is not None else None
        defaults = replace(defaults, effort=new_effort(reader.name, model, defaults.effort))
        return Reading({'harness': reader.name, 'controls': reader.controls(),
                        'effort': reader.effort_capability(), 'defaults': defaults},
                       render_harness_controls)
    ship = load_ship(args)
    seat = seat_of(ship, this_seat(ship, args.seat))
    return Reading({"seat": seat.name, "controls": seat.harness.controls(), "relaunch": RESTART_CONTROLS}, render_controls)


def render_harness_controls(data: dict) -> list[str]:
    facts, defaults = data['effort'], data['defaults']
    levels = ', '.join(facts.levels) if facts.kind == 'levels' else facts.kind
    rows = [f"{data['harness']}: effort {levels}",
            'installed version/support unknown; no program was called',
            f"measured versions: {', '.join(facts.measured_versions) or 'none'}"]
    for key in ('model', 'effort'):
        choice = getattr(defaults, key)
        if choice is not None:
            rows.append(f"suggested {key}: {selection_label(choice.value, choice.mode)} (account not checked)")
    rows.append(f"program model default: {'supported' if defaults.model_default else 'not supported'}")
    rows.extend(render_controls({'controls': data['controls'], 'relaunch': {}}))
    return rows


def render_controls(data: dict) -> list[str]:
    rows = [f"{'control':<10} {'at launch':<22} {'in session':<18} confirmed by"]
    for c in data["controls"]:
        rows.append(f"{c.name:<10} {c.launch or '-':<22} {c.session or '-':<18} {c.confirmed_by}")
    for key, how in data["relaunch"].items():
        rows.append(f"{key:<10} {'the ship file':<22} {'-':<18} qd {how}")
    return rows


def cmd_laws(args: argparse.Namespace) -> Reading:
    return Reading(standing.law_reading(), standing.render_laws)


def cmd_default(args: argparse.Namespace) -> Reading:
    from . import ship_inventory

    if args.ship is not None:
        raise ShipError("name the ship as the argument")
    project = ship_inventory.project_anchor()
    if project is None:
        raise ShipError("cannot find the default ship's project; run this command from a Quarterdeck checkout "
                        "or use the installed qd of a ship under the project's ships/ folder")
    if args.name:
        name = args.name
        given = Path(name).expanduser()
        if len(given.parts) > 1 and given.resolve().parent == shipmod.ships_folder(project).resolve():
            name = given.name  # ships/<name> or its full path names the same folder
        folder = shipmod.mark_default(name, project=project)
        data = dict(ship=folder.name, folder=folder, how="mark", marked=True, reason=None)
    else:
        try:
            folder, how = shipmod.default_ship(project=project)
            data = dict(ship=folder.name, folder=folder, how=how, marked=False, reason=None)
        except ShipError as error:
            args.exit_code = 1
            data = dict(ship=None, folder=None, how=None, marked=False, reason=str(error))
    data["overridden_by"] = ("QD_SEAT" if os.environ.get("QD_SEAT") else
                             "QD_SHIP" if os.environ.get("QD_SHIP") else None)
    return Reading(data, render_default)


def render_default(data: dict) -> list[str]:
    if data["ship"] is None:
        lines = [f"no default ship · {data['reason']}"]
    else:
        how = {"mark": "marked in ships/.default", "only ship": "the only ship under ships/, with no mark"}[data["how"]]
        lines = [f"default ship: {data['ship']} · {'now ' if data['marked'] else ''}{how} · {data['folder']}"]
    if data["overridden_by"] == "QD_SEAT":
        lines.append("this shell is a seat: it acts on its own QD_SHIP and never on the default ship")
    elif data["overridden_by"] == "QD_SHIP":
        lines.append("QD_SHIP is set in this shell and wins over the default ship; unset it to use the default")
    return lines


def cmd_brief(args: argparse.Namespace) -> Reading:
    ship = load_ship(args)
    brief = standing.brief(ship, ship.seat(this_seat(ship, args.seat)))
    data = {"text": brief.text, "sources": [{"name": name, "path": path} for name, path in brief.sources],
            "words": brief.words, "target_words": standing.BRIEF_WORDS}
    if args.sources:
        return Reading(data, render_sources)
    return Reading(data, lambda d: d["text"].rstrip("\n"))


def render_sources(data: dict) -> list[str]:
    return [f"{s['name']:<14} {s['path'] or '(built in)'}" for s in data["sources"]] + [
        f"{'words':<14} {data['words']} (target under {data['target_words']})"]


def cmd_status(args: argparse.Namespace) -> Reading:
    if (policy := getattr(args, 'public_status', None)) is not None:
        from . import status_snapshot

        if not args.json:
            raise ShipError('status --public requires --json')
        try:
            folder = ship_folder(args)
        except (ShipError, OSError, ValueError):
            raise ShipError('public status unavailable') from None
        if (reading := status_snapshot.public_served(folder, policy)) is None:
            raise ShipError('public status unavailable')
        return Reading(reading, lambda data: '')
    ship = load_ship(args)
    from . import file_watch
    from .presentation import fleet_reading
    fleet = fleet_reading(ship)
    issues = file_watch.readings(ship)
    if args.line:
        warning = copy_state.select(ship.folder, mode=ship.code, mode_known=True).warning
        from .headlines import note
        from .presentation import collected_line, file_watch_notes
        notes = (note(warning, 'copy warning'),) if warning else ()
        notes += file_watch_notes(issues)
        publication_age = None
        gates = ()
        if not getattr(args, 'json', False):
            from .presentation import media_gates, published_reading
            gates = media_gates(ship)
            line, publication_age = published_reading(ship.folder, status_refresh=ship.status_refresh,
                                                      notes=notes, fleet=fleet, gates=gates)
            if line is not None:
                return Reading(dict(line=line, copy_warning=warning), lambda d: d['line'])
        try:
            facts = watch.facts(ship, Tmux.for_ship(ship))
            if warning or fleet or issues:
                return Reading({**output.value(facts), **fleet, **({'copy_warning': warning} if warning else {}),
                                **({'file_watches': issues} if issues else {})},
                               lambda _: collected_line(facts, publication_age, notes=notes, fleet=fleet, gates=gates))
            return Reading(facts, lambda f: collected_line(f, publication_age, gates=gates))
        except sqlite3.DatabaseError as error:
            from .ledger_recovery import malformed
            if not malformed(error):
                raise
            state = watch.reported_service(ship)
            lead = 'SERVICE DOWN' if state == 'down' else f'service {state}'
            reason = 'ledger malformed; stop the service, then qd ledger --recover'
            return Reading(dict(service=state, facts=None, error=reason, **fleet,
                                **({'file_watches': issues} if issues else {})),
                           lambda _: collected_line(lead + ' · ' + reason, publication_age, notes=notes,
                                                    fleet=fleet, gates=gates))
        except (OSError, ValueError, TypeError, KeyError):
            state = watch.reported_service(ship)
            lead = 'SERVICE DOWN' if state == 'down' else f'service {state}'
            return Reading(dict(service=state, facts=None, error='status evidence unavailable',
                                copy_warning=warning, **fleet, **({'file_watches': issues} if issues else {})),
                           lambda _: collected_line(lead + ' · status unknown: evidence unavailable',
                                                    publication_age, notes=notes, fleet=fleet, gates=gates))
    diagnostics = {}
    if issues:
        from . import inotify_pressure

        diagnostics['file_watches'] = issues
        if (limit := inotify_pressure.read_limit()) is not None:
            diagnostics['inotify_instances'] = dict(limit=limit)
    if getattr(args, 'json', False):
        from . import status_snapshot
        import time
        # A jail cannot reach the real status folder; its served reading is absent.
        # An unwritable demand destination also keeps the independent reader.
        if status_snapshot.request(ship):
            served, reason = status_snapshot.served_result(ship)
            if served is not None:
                return Reading({**served, **fleet, **diagnostics}, watch.render_table)
        else:
            reason = 'demand-write-failed'
        wall = time.time_ns()
        reading = status_snapshot.labelled(watch.status_reading(ship, Tmux.for_ship(ship)), 'cold', wall)
        reading['reading']['fallback_reason'] = reason
        return Reading({**reading, **fleet, **diagnostics}, watch.render_table)
    from . import program_holds

    with program_holds.status_pass():
        data = {**watch.status_reading(ship, Tmux.for_ship(ship)), **fleet, **_remaining_answers(ship), **diagnostics}
        hold_words = tuple(program_holds.details(ship, lambda name: seat_of(ship, name)))
    return Reading(data, lambda rows: [*watch.render_table(rows), *hold_words])


def _remaining_answers(ship) -> dict:
    """The status table only, read in this client: never --json, the status line, a service pass or a decision."""
    from . import request_answers
    return {'remaining_answers': request_answers.remaining(ship.runtime)}


def cmd_watch(args: argparse.Namespace) -> Reading | str:
    ship = load_ship(args)
    if getattr(args, "press", None) is not None:
        from . import press_outcome
        seat = ship.seat(args.seat).name if args.seat else None
        return Reading(press_outcome.lookup(ship.runtime, seat, args.press), press_outcome.describe)
    if not args.seat:
        from .presentation import fleet_reading
        return Reading({**watch.status_reading(ship, Tmux.for_ship(ship)), **fleet_reading(ship)}, watch.render_table)
    seat = seatmod.read_seat(ship, ship.seat(args.seat), Tmux.for_ship(ship))
    if args.save_screen:
        if isinstance(seat, seatmod.UnresolvedSeat):
            raise seat.error
        return f"screen saved to {watch.save_screen(seat)}"
    return Reading(watch.seat_reading(seat), watch.render_full)


# -- post --------------------------------------------------------------------------------


def cmd_desk_request(parser: argparse.ArgumentParser, argv: list[str], request: desk_request.Request) -> int:
    from . import fleet_post, forward_post, post_index, post_sender

    exits = desk_request.EXIT
    if request.error:
        parser.error(request.error)

    def help_only():
        parser.print_help()
        return exits['filed']

    filed = False
    try:
        if seat := os.environ.get('QD_SEAT'):
            if not argv:
                return help_only()
            raise ShipError(f'this shell is seat {seat}; use qd post order --to <seat> "your request" to post as yourself')
        origin, refusal, scoped = desk_request.origin(request.ship)
        if origin is not None:
            from . import disposable_lease
            if (expired := disposable_lease.refusal(origin.folder)) is not None:
                raise ShipError(expired)  # a throwaway past its life takes no new request
        if origin is not None and (session := post_sender.seat_session(origin)) is not None:  # law: identity
            if not argv:
                return help_only()
            raise ShipError(session.refusal(origin.folder, None))

        qd = desk_request.command_entry(sys.argv[0])
        if refusal is None:
            handoff_env = {copy_state.DESK_REQUEST_ENTRY_ENV: qd}
            if scoped:
                handoff_env[copy_state.DESK_REQUEST_SCOPE_ENV] = str(origin.folder)
            if ship_selection.is_name(request.ship):
                argv = ship_selection.pin(argv, origin.folder)
            install.handoff(origin.folder, argv, desk_request=handoff_env, terminal_replies=True)

        sentence = request.sentence if request.sentence.strip() else ''
        try:
            stdin, initial_timeout = desk_request.read_stdin(sys.stdin)
        except KeyboardInterrupt:
            completed_error('qd: interrupted while reading stdin', flush=True)
            return exits['interrupt']
        if initial_timeout and sentence:
            raise ShipError(f'stdin gave no byte or EOF within {desk_request.FIRST_INPUT_SECONDS} seconds; '
                            'close the pipe or redirect a complete file')
        attachment = stdin if stdin.strip() else ''
        if not sentence and not attachment:
            if request.explicit or initial_timeout or desk_request.stdin_is_input(sys.stdin):
                raise ShipError('nothing to send')
            return help_only()
        if refusal is not None:
            raise refusal
        if not post_sender.controlling_terminal():  # law: identity; the operator, only from a terminal
            raise ShipError(post_sender.NO_TERMINAL)

        if request.to is None:
            selected, recipient = desk_request.destination(origin)
            to = recipient if selected.folder == origin.folder else f'{recipient}@{selected.folder.name}'
        else:
            recipient, target = fleet_post.address(request.to, origin.folder.name)
            selected = desk_request.addressed_ship(origin, target)
            if recipient in selected.groups:
                raise ShipError(f'group {request.to}: use qd post order --to {request.to}')
            to = post_target(origin, request.to)
            recipient, _ = fleet_post.address(to, origin.folder.name)

        destination = selected
        if recipient in selected.forward:
            target = forward_post.resolve(origin, f'{recipient}@{selected.folder.name}')[-1]
            recipient, ship_name = fleet_post.address(target, origin.folder.name)
            destination = desk_request.addressed_ship(origin, ship_name)
        address = f'{recipient}@{destination.folder.name}'

        if not request.no_wait:
            required = {ship.folder: ship for ship in (origin, selected, destination)}
            down = [ship for ship in required.values() if not service.alive(ship.runtime)]
            if down:
                services = [f'the {ship.folder.name} service; start it with '
                            f'{desk_request.shell_command(qd, ship.folder, "up")}' for ship in down]
                raise ShipError(f'delivery waits for {"; ".join(services)}')

        body = desk_request.body(sentence, attachment)
        shipmod.fence(origin)
        store = post.Store(origin.runtime)
        sender = this_seat(origin, None, operator_too=True)
        with post_index.MessageIndex(store) as index:
            try:
                message = store.prepare('order', sender, to, body, short_taken=index.has_short)
            except post_index.IndexUnavailable:
                message = store.prepare('order', sender, to, body)
        scope = origin.folder if scoped else None
        inbox = desk_request.shell_command(qd, scope, 'inbox')
        where = 'the reply will be in qd inbox' + (f'; use {inbox}' if scope is not None else '')

        # A pending Ctrl-C after the atomic drop belongs to the filed order.
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        try:
            post.write_drop(origin.runtime, message, seat=sender, bounded=True)  # law: can-post
            filed = True
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)

        if request.no_wait:
            result = json.dumps({'id': message.id}) if request.json else message.id
            desk_request.write_stdout(sys.stdout, result)
            return exits['filed']

        completed_error(f'sent to {address} ({message.id}); waiting for the reply', flush=True)
        reply_sender = recipient if destination.folder == origin.folder else address
        reply = desk_request.wait_for_reply(store, message, sender, reply_sender, sys.stdout)
        desk_request.write_stdout(sys.stdout, desk_request.reply_text(reply, json_output=request.json))
        desk_request.mark_printed(origin.runtime, sender, reply)
        if reply.kind == 'question':
            completed_error(f'question {reply.id} from {address}; qd post answer --re {reply.id} "your answer"',
                            flush=True)
        return exits[reply.kind]
    except KeyboardInterrupt:
        note = f'stopped waiting for {message.id}; {where}' if filed else 'interrupted while preparing the request'
        completed_error(f'qd: {note}', flush=True)
        return exits['interrupt']
    except BrokenPipeError:
        closed_pipe.silence('stdout')
        return exits['broken pipe']
    except (ShipError, OSError, ValueError, TypeError, KeyError) as error:
        detail = str(error).replace('\n', ' ')
        note = f'request {message.id} was filed; {detail}; {where}' if filed else detail
        completed_error(f'qd: {note}', flush=True)
        return exits['failed' if filed else 'not sent']


def post_target(ship: shipmod.Ship, to: str, *, explain: bool = False) -> str:
    """Validate a post address, returning its ordinary local or fleet spelling."""
    from . import fleet_post

    if not to:
        raise ShipError('address is empty; use seat or seat@ship')
    if '@' in to:
        recipient, destination = fleet_post.validate_target(ship, to, explain=explain)
        if destination != ship.folder.name:
            return to
        to = recipient
    operator = ship.operator.lower()
    if to.lower() == operator:
        return operator
    if to in ship.seats or to in ship.groups or to in getattr(ship, 'forward', {}) or to == post.SHIP:
        return to
    reason = f"no seat {to!r} to address; declared: {', '.join(ship.seats)}, the operator {operator}, or {post.SHIP} for the ship's own notices"
    if explain:
        reason += '\nProject ship addresses\n' + '\n'.join(fleet_post.project_address_lines(ship, role=to))
    raise ShipError(reason)


def cmd_post_index(args: argparse.Namespace) -> None:
    from . import post_lookup

    ship = load_ship(args)
    store = post.Store(ship.runtime)
    if not ship.post_index:
        raise ShipError('the post index is off: set post_index = true under [ship] to use it')
    if not post_lookup.ordinary(store):
        raise ShipError('the post index works only with the standard post store')
    post_lookup.hold(store)


def cmd_post(args: argparse.Namespace) -> str:
    ship = load_ship(args)
    handoff = args.speed == post.HANDOFF_SPEED
    seat_here = os.environ.get("QD_SEAT")
    timer = getattr(args, 'timer', None)
    if timer is not None:
        from .post_message import timer_unit
        if seat_here or args.kind != 'order' or args.sender != post.SHIP:
            raise ShipError('--timer requires post order --from ship from a shell that is no seat')
        if not timer_unit(timer):
            raise ShipError('--timer must name a unit')
    if handoff:
        if args.kind != 'order':
            raise ShipError('--handoff requires post order')
        spec = ship.seats.get(seat_here)
        if spec is None or spec.role == 'hand':
            raise ShipError('--handoff requires a declared non-hand seat posting as itself')
        home_ship = os.environ.get('QD_SHIP')
        if home_ship and Path(home_ship).expanduser().resolve() != ship.folder:
            raise ShipError("--handoff must be posted on the seat's own ship")
    shipmod.fence(ship)  # the first file written into a runtime finds the fence already there
    store = post.Store(ship.runtime)
    if args.to in ship.groups and args.kind != 'order':
        raise ShipError(f'group {args.to}: {args.kind} is unsupported; groups accept orders only for now')
    if args.kind == "resend":
        if len(args.body) != 1:
            raise ShipError("resend takes one message id")
        return service.request(ship.runtime, "resend", message=store.get(args.body[0]).id)
    body = read_body(args, preserve=args.to in ship.groups)
    if seat_here and args.sender and args.sender != seat_here:
        raise ShipError(f"this shell is seat {seat_here}, which posts as itself; --from names a sender only from a shell that is no seat")
    if not seat_here:
        from . import post_sender
        if (session := post_sender.seat_session(ship)) is not None:  # law: identity
            raise ShipError(session.refusal(ship.folder, args.sender))
        args.sender = post_sender.outside(ship, args.sender)  # law: identity; no seat's name, the operator by a tty
    sender = seat_here or args.sender or ship.operator.lower()  # a seat's identity is the one its launch set, never a flag
    office_seat = ship.kind == 'office' and seat_here in ship.seats
    lookup = None
    if ship.post_index and args.re and args.to not in ship.groups:
        from .post_lookup import try_read
        lookup = try_read
    # Resolve the reply and reserve its id from one read-only post view. The
    # repeat guard must read drops, then a fresh store view, after this ends.
    with post.reading_pass(store=store):
        reference = None
        if args.re and not args.to:
            reference = (lookup(store, args.re) if lookup else None) or store.get(args.re)
        to = args.to or (reference.sender if reference is not None else None)
        if not to:
            raise ShipError(f"a {args.kind} needs --to <seat>" + (" or --re <message>" if args.kind != "order" else ""))
        to = post_target(ship, to, explain=office_seat)
        remote = '@' in to
        group = not remote and to in ship.groups
        if timer is not None and (remote or to in getattr(ship, 'forward', {})):
            raise ShipError('--timer requires a local order')
        if handoff and (remote or group or to != seat_here):
            raise ShipError('--handoff requires a local order addressed to the posting seat')
        if group and args.kind != 'order':
            raise ShipError(f'group {to}: {args.kind} is unsupported; groups accept orders only for now')
        if lookup and reference is None and not group:
            reference = lookup(store, args.re)
        message = (None if group else
                   store.prepare(args.kind, sender, to, body, re=reference or args.re, subject=args.subject,
                                 due=args.due, speed=None if handoff else args.speed, timer=timer))
        if handoff:
            # Reserve a normal order and id. The service files the marked drop under its existing checks.
            message = replace(message, speed=post.HANDOFF_SPEED)
    if remote:
        if found := post.already_posted(store, message, seat=sender):
            return not_posted_again(found)
        post.write_drop(ship.runtime, message, seat=sender)  # law: can-post
        note = ('claims; an ack wakes nobody' if args.kind == 'ack'
                else 'waiting for the addressee ship to fetch it')
        return posted(message, to, note)
    if message is None:
        from . import group_post
        root, count = group_post.stage(ship, store, to, sender, body, re=args.re,
                                        subject=args.subject, due=args.due, speed=args.speed, timer=timer)
        return posted(root, f'group {to}', f'{count} body-identical copies · common id {root.id} · '
                      f'{delivery_note(ship, root.to)}')
    if message.sender == seat_here and message.re:
        from . import delivery_hold
        if delivery_hold.compaction_reply(ship.runtime, message):
            # Same body, marked or not. Only a pending or currently proved copy blocks a new attempt.
            # The claim flock is not post admission and is gone before the wait below.
            proof = None

            def publish():
                nonlocal proof
                target = delivery_hold.prove(ship, message)  # before the drop exists
                proof = delivery_hold.posting_proof(target, message) if target else None
                post.write_drop(ship.runtime, message)  # law: can-post

            try:
                found = post.claim_same_handoff(store, message, publish)
            except post.HandoffUnchecked:
                return publication_unproved(message, written=False)
            note = ''
            if found is not None:
                note = f'Handoff {found.earlier.short} ({found.earlier.id}) {found.reason}. '
                if found.blocks:
                    return note + f'Handoff not posted again. Check qd thread {message.re}.'
                note += 'New attempt follows.\n'
            # Only True is confirmation. FILING_PENDING is falsy and is not success.
            outcome = delivery_hold.confirmed(ship.runtime, message, proof)
            if outcome is True:
                from . import handoff_refresh
                # The clearance in the request's own form: the one form's three lines, or the two a request in the
                # form before it asked for (compaction.clearance_handoff).
                try:
                    one_form = store.get(message.re).subject == handoff_refresh.SUBJECT
                except ShipError:
                    one_form = False
                lines = (f'Handoff: {message.id}\nProtected work: none open'
                         + ('\nHanded on: none' if one_form else ''))
                return (note + f'Handoff {message.id} published. For an explicit fresh start, only if no protected work is open, '
                        f'post a report to ship on {message.re} in this same turn with exactly these '
                        f'{"three" if one_form else "two"} lines\n{lines}')
            if outcome is delivery_hold.FILING_PENDING:
                return note + filing_pending(message)
            return note + publication_unproved(message)
    if found := post.already_posted(store, message):
        return not_posted_again(found)
    if message.sender == seat_here and message.re:
        from . import delivery_hold
        delivery_hold.prove(ship, message)  # before the drop exists: bind a handoff or threshold clearance
    if message.sender == seat_here and message.kind == 'order':
        from . import raise_order
        raise_order.prove(ship, message)  # before the drop exists: the captain's filing proof for a raise order
    if handoff and message.re is None:
        from . import counted_reply
        counted_reply.post_self(ship, message)
    else:
        post.write_drop(ship.runtime, message)  # law: can-post
    if message.kind == "ack":
        return posted(message, to, f"claims {post.short_of(message.re) if message.re else 'nothing'} for the ledger; an ack wakes nobody")
    if handoff:
        return posted(message, to, "conversation handoff · held for a fresh start")
    return posted(message, to, delivery_note(ship, to))


def posted(message: post.Message, to: str, note: str) -> str:
    """What qd post says on success: plain words first that nothing more is to be done, then the details.

    The same words in and out of a jail, for every kind: a small model reading the answer must not
    take it for a failure and post again.
    """
    how = "files it" if message.kind == "ack" or message.speed == post.HANDOFF_SPEED else "delivers it"
    return (f"Posted {message.short} to {to}. Nothing more to do: the ship {how}. "
            f"Details: {message.id} · filed by the service · {note}")


def not_posted_again(found: post.Message) -> str:
    """The answer to a report, answer or ack this seat already posted: nothing is written, and the command succeeds."""
    return f"Already posted as {found.short}; not posted again. Nothing more to do."


def filing_pending(message: post.Message) -> str:
    """This drop was not proved in time. Name it and the request. Pending is not unproved, and neither asks for another post."""
    return (f'filing pending for {message.id} on {message.re}: do not post again; '
            f'check with qd thread {message.re}')


def publication_unproved(message: post.Message, *, written: bool = True) -> str:
    """Only a written drop has a post id to check and a reason to wait."""
    if not written:
        return (f'The handoff check could not finish and nothing was written. '
                f'Check qd thread {message.re}, then post the handoff once more.')
    return (f'publication unproved for {message.id} on {message.re}: do not post again; '
            f'check with qd thread {message.re}')


def read_body(args: argparse.Namespace, *, preserve: bool = False) -> str:
    if not args.body and not args.body_file and args.kind == "ack":
        return "claimed"  # an ack needs no words: it names the order it claims
    if preserve:
        try:
            if args.body_file:
                with open(args.body_file, encoding='utf-8', newline='') as stream:
                    body = stream.read()
            elif args.body == ['-']:
                raw = getattr(sys.stdin, 'buffer', None)
                body = raw.read().decode('utf-8') if raw is not None else sys.stdin.read()
            else:
                body = " ".join(args.body)
        except UnicodeError:
            raise ShipError('group brief must be valid UTF-8 text') from None
    elif args.body_file:
        with open(args.body_file) as stream:
            body = stream.read()
    elif args.body == ["-"]:
        body = sys.stdin.read()
    else:
        body = " ".join(args.body)
    if not body.strip():
        raise ShipError("a message needs a body")
    return body if preserve else body.strip()


def _post_view_restricted(ship: shipmod.Ship) -> bool:
    """The caller's own saved launch establishes its managed view, not the new declaration."""
    caller = os.environ.get("QD_SEAT")
    if not caller:
        return False
    try:
        launched = seat_of(ship, caller).launched()
    except (ShipError, OSError, ValueError, TypeError, AttributeError):
        return True
    return launched is None or sandbox.seats_hidden(launched.argv) is not False


def delivery_note(ship: shipmod.Ship, to: str, *, now=None) -> str:
    if to in getattr(ship, 'forward', {}):
        return f'forwarded to {ship.forward[to]}; waiting for the addressee ship to fetch it'
    if to not in ship.seats:
        return "addressed to the operator; read it with qd inbox"
    if _post_view_restricted(ship):  # law: record-first
        if ship.session_of(ship.seat(to)).human:
            return "human session; read it with qd inbox; watch state is not visible here"
        return "the service handles delivery; recipient state is not visible here"
    try:
        seat = seat_of(ship, to)
        if seat.session.human:
            reading = post.watch_reading(ship.runtime, to)
            from . import inbox_watch
            if conflict := inbox_watch.conflict(seat):
                return f"{conflict} on {to}; waits in the inbox"
            if reading.armed is True:
                return "watch armed, prints it"
            if reading.armed is None:
                return f"watch state unknown on {to}; waits in the inbox"
            # Between a watch's delivery and its next registration: a fact about the delivery, no promise of a rearm.
            if inbox_watch.recent_delivery(seat, reading.generation, post.now() if now is None else now):
                return f"recent watch delivery on {to}; waits in the inbox"
            return f"no watch armed on {to}; waits in the inbox"
        up = seat.is_up
    except TmuxError:
        return "the service handles delivery; tmux is out of reach from here"
    except (ShipError, OSError, ValueError, TypeError, AttributeError):
        return "the service handles delivery; recipient state is unknown here"
    if not up:
        return f"{to} is down; carried as its first message at qd up"
    if not service.alive(ship.runtime):
        return "service down; the drop waits, and qd up files it, then it is typed"
    return f"the service types it into {to}'s pane"


def _inbox_target(ship: shipmod.Ship, name: str | None):
    """Only inbox may admit a live check's otherwise undeclared temporary seat."""
    chosen = name or os.environ.get('QD_SEAT')
    if not chosen or chosen.lower() == ship.operator.lower():
        return ship.operator.lower(), True, None
    if chosen in ship.seats:
        return chosen, ship.session_of(ship.seat(chosen)).human, None
    from .pending import check_inbox_owner
    try:
        owner = check_inbox_owner(ship.runtime, chosen)
    except ShipError:
        if not (seatmod.CHECK_SEAT.fullmatch(chosen) or re.fullmatch(r"check-wake-[A-Za-z0-9][A-Za-z0-9_-]*", chosen)):
            ship.seat(chosen)  # the ordinary unknown-seat diagnostic
        raise

    def validate():
        if check_inbox_owner(ship.runtime, chosen) != owner:
            raise ShipError(f'{chosen}: temporary check inbox ownership changed')
        return owner.get('watch', False)

    return chosen, owner['human'] or owner.get('watch', False), validate


def cmd_thread(args: argparse.Namespace) -> Reading:
    from . import post_reads, post_threads

    ship = load_ship(args)
    reader = this_seat(ship, None, operator_too=True)
    local_reader = os.environ.get('QD_SEAT') == reader and reader in ship.seats
    if (args.json and args.part is not None) or (args.snapshot is not None and args.part is None):
        raise ShipError('--part is for text output and --snapshot requires --part')
    store = post.Store(ship.runtime)
    thread = None
    if getattr(ship, 'post_index', False):
        from .post_lookup import try_read
        thread = try_read(store, args.message, reader=reader)
        if thread is None:
            with post.reading_pass(store=store):
                thread = post_threads.whole(store, args.message, reader)
    else:
        thread = post_threads.whole(store, args.message, reader)
    part = None
    if not args.json and not args.whole and (local_reader or args.part is not None):
        installed = ship.runtime / 'bin/qd'
        command = [str(installed) if installed.is_file() else 'qd', '--ship', str(ship.folder), 'thread', thread.requested]
        part = post_threads.read_part(thread, command, number=args.part, snapshot=args.snapshot,
                                      ship_name=ship.folder.name)
    args.after_emit = None
    if local_reader and thread.readable:
        def received():
            shipmod.fence(ship)
            if part is None:
                post_reads.record(ship.runtime, reader, thread.readable)
            else:
                post_reads.record_part(ship.runtime, reader, part.snapshot, part.number, part.total, thread.readable)
        args.after_emit = received  # only main's complete output and flush authorize this receipt
    if part is not None:
        return Reading(part, lambda result: result.text)
    return Reading(thread, post_threads.render)


def cmd_inbox(args: argparse.Namespace) -> Reading | None:
    ship = load_ship(args)
    seat, may_wait, validate = _inbox_target(ship, args.seat)
    operator_name = getattr(ship, 'operator', None)
    operator_seat = operator_name.lower() if isinstance(operator_name, str) and operator_name else None
    operator = operator_seat is not None and seat == operator_seat
    role = ship.seat(seat).role if seat in ship.seats else None
    if not args.wait:
        # A hand reads only what is open for it, as its inbox file does; --all still prints the whole history.
        open_only = not args.all and role == 'hand'
        excluded = desk_request.printed_ids(ship.runtime, seat) if not args.all and may_wait and operator else ()
        store = post.Store(ship.runtime)

        def read(view):
            return post.inbox_reading(view, seat, recent=not args.all, open_only=open_only, exclude=excluded)

        data = post.read_operator_inbox(store, read) if operator else read(store)
        if validate is not None:
            validate()
        return Reading(data,
                       lambda data: post.render_inbox_reading(data).rstrip("\n"))
    if not may_wait:
        raise ShipError(f"{seat} is reached through its door; --wait is for seats in a human's session")
    shipmod.fence(ship)
    ready = post.operator_ready(ship.runtime, seat) if operator else None
    if ready is None:
        given = {}
        if seat in ship.seats:  # a declared seat's own waiter binds its live generation at offer (retain_offered)
            from . import inbox_watch
            given['bind'] = lambda registration: inbox_watch.retain_offered(seat_of(ship, seat), registration)
        arrived = (post.wait_batch(ship.runtime, seat, validate=validate, **given) if validate is not None
                   else post.wait_batch(ship.runtime, seat, **given))
        if arrived is None:
            return None
        messages, opened = arrived
        second = None
    else:
        messages, opened, second = ready
    check_watch = validate() is True if validate is not None else False
    # A message this watch's seat was given before (a print judged blind, a resend) says it is a second delivery.
    if second is None:
        now = {attempt.path for attempt in opened}
        every = post.Attempts(ship.runtime)
        second = {m.id for m in messages if any(a.seat == seat and a.path not in now for a in every.for_message(m.id))}
    # A change to the seat's standing orders since it last read them rides at the head of the batch, as at a door.
    from . import brief_change
    from .seat_command import qd_command, watch_instruction
    changed = None if role == 'hand' else brief_change.head(ship.runtime, seat)
    data = {"seat": seat, "messages": messages}
    if changed:
        data["standing_orders_changed"] = changed[0]

    def render_batch(data):
        text = data.get("standing_orders_changed", "") + post.typed(data["messages"], second=second)
        if operator:
            return text.removesuffix("\n")  # the emitter adds the final newline
        caller = os.environ.get('QD_SEAT') or operator_seat
        target = () if caller == seat else (seat,)
        # The private qualification observes the native callback for this exact bare watch command.
        command = 'qd inbox --wait' if check_watch and not target else qd_command(ship.folder, 'inbox', '--wait', *target)
        return text + watch_instruction(command)

    batch = Reading(data, render_batch)
    from . import inbox_watch
    proof = None

    def emitted(document):
        nonlocal proof
        proof = inbox_watch.print_proof(ship.runtime, opened, document, sys.stdout)

    emit(args, batch, emitted=None if args.json else emitted)  # output and flush precede the receipt
    if validate is not None:
        validate()
    post.printed(ship.runtime, opened, proof=proof)
    if changed:
        try:
            brief_change.mark(ship.runtime, seat, changed[1])
        except OSError:
            pass  # a watch that cannot write it leaves the change for the next message: nothing is lost
    return None


def cmd_service(args: argparse.Namespace) -> str | None:
    ship = load_ship(args)
    if getattr(args, 'sample', None) is not None:
        from . import service_sample
        caller = os.environ.get('QD_SEAT')
        if reason := service_sample.refusal(ship, caller, args.sample):
            raise ShipError(reason)
        return service.request(ship.runtime, 'service-sample', caller=caller, seconds=args.sample,
                               issued_ns=time.monotonic_ns())
    if getattr(args, 'settle_barrier', False):
        from . import barrier_settle
        return barrier_settle.settle(ship, Tmux.for_ship(ship), os.environ.get('QD_SEAT') or None)
    if getattr(args, 'settle_delivery', False):
        from . import delivery_boundary
        return delivery_boundary.settle(ship, Tmux.for_ship(ship), os.environ.get('QD_SEAT') or None)
    if getattr(args, 'standalone', False):
        from .servicectl import enter_service_scope
        enter_service_scope(ship)
    # Recovery/exec precedes construction (and therefore the ledger and service lock).
    install.bootstrap_service(ship, ['--ship', str(ship.folder), 'service'])
    running = service.Service(ship, Tmux.for_ship(ship))
    if getattr(args, 'standalone', False):
        running.arm_stop_trace = True  # not a service embedded in another interpreter
    try:
        running.run()
    except SystemExit as stopped:
        if getattr(args, 'standalone', False):
            if getattr(running, 'shutdown_complete', False):
                raise shutdown.CleanServiceExit(stopped.code, release=running.release_locks,
                                                refused=running.exit_refused) from None
            recorded = running.exit_refused(getattr(running, 'shutdown_refusal', None) or 'unknown')
            if recorded is True and getattr(running, 'exit_after_refusal', False):
                # Already recorded. A later veto falls back without another row or another release.
                raise shutdown.CleanServiceExit(stopped.code, release=running.release_locks) from None
        raise


def cmd_ledger_notice(args: argparse.Namespace) -> str:
    from . import ledger_notice, retry_caller
    ship = load_ship(args)
    try:
        officer = retry_caller.admit(ship).seat
    except ShipError:
        officer = None
    if not officer:
        raise ShipError("only this ship's first officer can file a ledger notice")
    if len(args.through) != 1 or len(args.turns) != 1:
        raise ShipError("supply --through and --turns exactly once each")
    return ledger_notice.file(ship, args.through[0], args.turns[0], args.record)


def cmd_ledger(args: argparse.Namespace) -> Reading:
    ship = load_ship(args)
    if getattr(args, 'crews', False) or getattr(args, 'crew', None) is not None:  # presence: an empty --crew too
        from . import crew_ledger
        if not args.crews or args.tools or getattr(args, 'recover', False) or getattr(args, 'clear_recovery', False):
            raise ShipError(crew_ledger.ALONE)
        return Reading(crew_ledger.collect(ship, by=args.by, crew=args.crew), crew_ledger.render)
    from . import ledger_recovery
    if getattr(args, 'clear_recovery', False):
        cleared = ledger_recovery.acknowledge(ship.runtime)
        return Reading(dict(acknowledged=cleared), lambda d: 'ledger recovery acknowledged; evidence kept: ' + (', '.join(d['acknowledged']) or 'none pending'))
    if getattr(args, 'recover', False):
        if service.alive(ship.runtime):
            raise ShipError('stop the service before qd ledger --recover')
        with ledger.Ledger(ship.runtime / 'ledger.sqlite'):
            pass
        saved = [str(folder.relative_to(ship.runtime)) for folder in ledger_recovery.pending(ship.runtime)]
        return Reading(dict(evidence=saved), lambda d: 'ledger checked; recovery evidence: ' + (', '.join(d['evidence']) or 'none'))
    book = ledger.Ledger.reading(ship.runtime / "ledger.sqlite")  # healthy readers never write or scan the book
    if book is None:
        data = ledger_reading.missing(by=args.by, tools=args.tools, ship=ship)
    else:
        with book:
            data = ledger_reading.collect(book, ship, by=args.by, tools=args.tools)
    return Reading(data, ledger_reading.render, default_ship_heading=ship.name if data["available"] else None)


def cmd_daily_live(args: argparse.Namespace) -> list[str]:
    ship = load_ship(args)
    if args.units:
        return daily_live.units(daily_live.installed_qd(ship), ship.folder).splitlines()
    message, _failed = daily_live.run(ship)
    if message is None:
        day, report = daily_live.last_reported(ship)
        return [f"daily live test: {day.isoformat()} is already reported ({report}); nothing run"]
    # A filed failure is the daily job's result, not a failed reporting job.
    # Failure to finish or file the report still follows main's error path.
    args.exit_code = 0
    return [f"{message.short} to {message.to} · stored", message.body.rstrip("\n")]


def cmd_check(args: argparse.Namespace) -> list[str]:
    ship = load_ship(args)
    options = {"model": args.model} if getattr(args, "model", None) is not None else {}
    if getattr(args, 'minimal', False):
        options['minimal'] = True
    checks = check.check(ship, args.harness, Tmux.for_ship(ship), **options)
    args.exit_code = 0 if all(c.passed is not False for c in checks) else 1
    return [str(c) for c in checks]


def cmd_rehearse(args: argparse.Namespace) -> list[str]:
    from . import release_rehearsal
    ship = load_ship(args)
    if args.to and not args.re:
        raise ShipError("a posted rehearsal report answers a message: name it with --re")
    deliver = None
    if args.to:
        sender = os.environ.get("QD_SEAT") or "ship"

        def deliver(text):
            store = post.Store(ship.runtime)
            original = store.get(args.re)
            for name in args.to:
                store.new("answer", sender, name, text, re=original.id)
    result = release_rehearsal.rehearse(ship, args.program, args.candidate, args.baseline, live=args.live,
                                        deliver=deliver, manual=True)
    args.exit_code = 0 if result.held is None else 1
    return release_rehearsal.report_text(result).rstrip("\n").split("\n")


def cmd_doctor(args: argparse.Namespace) -> Reading | list[str]:
    try:
        ship = load_ship(args)
    except ShipError as error:
        args.exit_code = 1
        return Reading({"checks": [drill.Check("ship file", False, str(error))]},
                       lambda d: [str(c) for c in d["checks"]])
    found = doctor.checks(ship)
    lines = [str(c) for c in found]
    # A missing-turn notice stays for a proved correction, even if its file cannot be read.
    failed = [c for c in found if not c.passed and c.name != doctor.NOTICE]
    if failed and args.fix:
        lines += ["", "the failures handed to a seat:"] + [str(c) for c in doctor.fix(ship, failed, Tmux.for_ship(ship))]
        found = doctor.checks(ship)
        lines += ["", "checked again:"] + [str(c) for c in found]
    args.exit_code = 0 if all(c.passed for c in found) else 1
    from .providers import identities
    return lines if args.fix else Reading({"checks": found, **identities(ship)}, lambda d: [str(c) for c in d["checks"]])


def cmd_upgrade(args: argparse.Namespace) -> list[str] | Reading:
    back, force = getattr(args, 'back', False), getattr(args, 'force', False)
    enroll = getattr(args, 'enroll_provider_route_cutover', False)
    skip = getattr(args, 'skip_provider_route_cutover', False)
    if (enroll or skip) and (back or force or getattr(args, 'all_ships', False)):
        raise ShipError('provider route enrollment is a single forward sync without --force')
    if getattr(args, 'tended', False):
        if back or force or args.ref is not None or getattr(args, 'all_ships', False) or enroll or skip:
            raise ShipError("--tended takes the commit this ship's service runs; it takes no target, --back, --force, "
                            '--all or route enrollment')
        from . import tended_sync

        data = tended_sync.run(load_ship(args), wait=args.wait)
        args.exit_code = data['exit']
        return Reading(data, tended_sync.render)
    if getattr(args, 'wait', 0.0):
        raise ShipError('--wait goes with --tended')
    if getattr(args, 'all_ships', False):
        if back:
            raise ShipError('--all cannot be combined with --back; go back one ship at a time')
        if args.ship is not None:
            raise ShipError('--all selects project ships; omit --ship')
        from . import sync_all

        data = sync_all.run(standing.PROJECT_DIR, args.ref or 'HEAD', force=force)
        args.exit_code = 0 if data['ok'] else 2

        def render(value):
            lines = sync_all.render(value)
            if getattr(args, 'upgrade_alias', False):
                lines[-1] += ' · `upgrade` is now `qd sync`'
            return lines

        return Reading(data, render)
    if back and (args.ref is not None or force):
        raise ShipError('--back cannot be combined with a target or --force')
    ship = load_ship(args)
    enrollment = {'enroll_route_guard': True} if enroll else {}
    if skip:
        enrollment['skip_route_guard'] = True
    proofs = install.upgrade(ship, args.ref or 'HEAD', Tmux.for_ship(ship), back=back, force=force, **enrollment)
    if getattr(args, "upgrade_alias", False):
        proofs[-1] += " · `upgrade` is now `qd sync`"
    return proofs


def cmd_drill(args: argparse.Namespace) -> list[str]:
    ship = shipmod.load(ship_folder(args)) if args.ship or os.environ.get("QD_SHIP") else None
    from . import disposable_lease
    life = None if args.life is None else disposable_lease.life_seconds(args.life)
    passed, lines = drill.run(ship, keep=args.keep, life=life)
    args.exit_code = 0 if passed else 1
    return lines


# What a throwaway past its life still answers (lease_refusal): readings, and exact cleanup.
AFTER_LIFE = (cmd_status, cmd_watch, cmd_ls, cmd_thread, cmd_inbox, cmd_brief, cmd_ledger, cmd_laws, cmd_controls,
              cmd_default, cmd_down, cmd_stop, cmd_credential, cmd_set_aside)
