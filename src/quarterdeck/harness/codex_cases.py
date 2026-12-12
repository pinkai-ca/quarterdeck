"""The fixed Codex release contract: what a new package must preserve, on one bounded ordinary order.

The batch that verified a candidate (codex_release) qualifies it once in a disposable ship that declares the
candidate as its Codex pin, on the ship's ordinary Codex subscription route. One check seat receives at most one
short ordinary order. Each case is an observation of that one turn through the ship's own readers: the launch and
its version, the record and its join, the screen as the door reads it, the queue, the tool, the turn, the delivery
receipt, the limit and refusal readings, the subscription allowance shape and the order attribution. A passed
receipt proves the exact candidate for an explicitly chosen throwaway launch; the declared pin stays in use.
"""

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
import hashlib
import json
import secrets

from .. import check, disposable_lease, first_install, idle, input_receipt, ledger, post, sandbox
from .. import release_qualification as qualification
from ..door import Door
from ..seat import temporary_seat
from ..ship import SeatSpec, program_adapter
from . import codex_qualification_diagnostics, reader_stamp
from .codex import CodexHarness

PROGRAM = 'codex'
CASES = ('launch', 'startup-record', 'screen', 'quiet', 'queued-input', 'tool', 'turn', 'receipt', 'limit',
         'refusal', 'record-read', 'allowance', 'attribution')
FILES = ('harness/codex_cases.py', 'harness/codex_program.py', 'harness/codex_release.py',
         'harness/codex_qualification_diagnostics.py',
         'harness/codex_signature.py', 'release_qualification.py', 'daily_live.py', 'check.py', 'seat.py',
         'door.py', 'idle.py', 'ledger.py', 'order_attribution.py', 'sandbox.py', 'key_launch.py')


@dataclass(frozen=True)
class Limits:
    opening_bytes: int = 1024
    order_bytes: int = 1024
    orders: int = 1
    patience_seconds: int = 90
    startup_read_bytes: int = qualification.STARTUP_READ_BYTES
    saved_evidence_bytes: int = qualification.SAVED_EVIDENCE_BYTES


LIMITS = Limits()


def contract():
    reader = reader_stamp.readers()[PROGRAM]
    attribution = reader_stamp.attributions()[PROGRAM]
    source = reader_stamp.files_stamp(FILES)
    if None in (reader, attribution, source):
        raise qualification.Held('fixed Codex case contract is unavailable')
    serialized = json.dumps([reader, attribution, source, CASES, asdict(LIMITS)], sort_keys=True)
    return hashlib.sha256(serialized.encode()).hexdigest()


def require_origin(ship, release):
    raise qualification.Held('a Codex release is qualified only by the batch that verified it')


def require_discovered(ship, release, pin):
    """The release and bundle must be exactly a verified candidate the ship saved, verified whole again.

    That is the daily batch's saved candidate, or the candidate of a reviewed one-use authorization; both are the
    same receipt from the same install path, and each is verified whole again here.
    """
    from .codex_release import Held, authorized_candidates, release as candidate_release, saved_candidate, staged

    def rows():
        for source in (lambda: [saved_candidate(ship.runtime)[0]], lambda: authorized_candidates(ship.runtime)):
            try:
                yield from source()
            except (Held, OSError, TypeError):
                continue

    for row in rows():
        try:
            if candidate_release(row, contract()) == release and staged(ship.runtime, row) == pin:
                return
        except (Held, KeyError, TypeError):
            continue
    raise qualification.Held('fixed qualification differs from every verified Codex candidate')


def _now():
    return datetime.now(UTC)


def _require(proved, case):
    if not proved:
        raise qualification.Held(f'Codex qualification case unproved ({case})')


@contextmanager
def driver(ship, tmux, release, executable, env):
    """One adapter-owned check seat and at most one bounded ordinary order per disposable."""
    evidence = codex_qualification_diagnostics.Observation()
    orders = []
    selected = seat = record = state = turn = None
    with ExitStack() as lifetime:
        def prepare(name, copied, server, qd, environment):
            nonlocal selected
            if seat is None:
                _require(env.get('QD_TMUX_SOCKET') == tmux.socket and disposable_lease.refusal(ship) is None,
                         'disposable lease')
                selected = program_adapter(ship, CodexHarness())
                _require(getattr(selected, 'program_pin', None) is not None
                         and selected.program_pin.sha256 == release.bundle_digest, 'candidate declared in the disposable')
                _require(selected.version() == release.version, 'exact version')

        def measure(name, copied, server, qd, environment):
            nonlocal seat, record, state, turn
            if seat is None:
                pool, _ = check.check_pool(ship, selected)
                _require(pool is not None, 'declared subscription pool')
                like = next((spec.for_pool(pool.name) for spec in ship.seats.values()
                             if pool.name in spec.pools and spec.for_pool(pool.name).harness == PROGRAM), None)
                _require(like is not None, 'declared Codex seat')
                run = secrets.token_hex(first_install.CHECK_RUN_BYTES)
                seat_name = first_install.check_seat_names(PROGRAM, run)[0]
                spec = SeatSpec(seat_name, f'qd-check-{PROGRAM}-{run}', 'worker', PROGRAM, (pool.name,),
                                model=like.model, effort=like.effort, cwd=ship.workspace, sandbox=like.sandbox,
                                model_mode=like.model_mode, effort_mode=like.effort_mode)
                seat = lifetime.enter_context(temporary_seat(ship, tmux, spec, orders, 'release qualification',
                                                             installed_version=release.version, check_inbox=True))
                seat._startup_input_bytes = LIMITS.opening_bytes
                checks = check.probe(seat.ship, seat, orders, minimal=True, input_bytes=LIMITS.order_bytes,
                                     patience=LIMITS.patience_seconds, observe=evidence.observe)
                evidence.checks = checks
                evidence.rejected_probe()
                _require(len(orders) == LIMITS.orders and checks and all(item.passed is True for item in checks),
                         'bounded task')
                evidence.observe('first-joined-record', checks)
                record, launched = seat.record(), seat.launched()
                if record is None or launched is None:
                    evidence.reason = 'record-repeat-join-absent'
                _require(record is not None and launched is not None, 'owned record')
                state, turns = seat.harness.read(record)
                matches = _task_turns(seat.harness, record, turns, orders[0], launched.when)
                if len(matches) != 1:
                    evidence.reason = 'record-task-turn-unmatched' if not matches else 'record-task-turn-ambiguous'
                _require(len(matches) == 1, 'one record-confirmed task turn')
                turn = matches[0]
            if name == 'launch':
                evidence.observe('seat-startup', evidence.checks)
            elif name == 'startup-record':
                evidence.observe('first-joined-record', evidence.checks)
            else:
                evidence.phase, evidence.reason = 'fixed-case', 'case-unproved'
            _case(name, seat, selected, record, state, turn, orders[0], release)
            return json.dumps({'case': name, 'observation': 'ordinary-subscription-task'}, sort_keys=True).encode()

        yield prepare, measure, lambda case, error: evidence.failure(case, error, seat)


def _task_turns(harness, record, turns, order, since):
    """The whole-read turns whose input is this order, by the receipt's own rule.

    Codex records a submitted input without the final newline that every delivered form ends in (measured on
    0.166.0 and 0.177.1, credential-free). The receipt's boundary rule reads past that; the text between stays exact.
    """
    forms, ignoring = input_receipt.read_forms(harness, record, post.delivered_forms(order), since)
    return [turn for turn in turns if turn.input is not None and input_receipt.same_input(turn.input, forms, ignoring)]


def _case(name, seat, selected, record, state, turn, order, release):
    launch = seat.launched()
    if name == 'launch':
        _require(launch is not None and seat.is_up and launch.version == release.version
                 and sandbox.program_argv(launch.argv)[:1] == (str(selected.program_pin.path),), name)
    elif name == 'startup-record':
        _require(len(qualification.joined_startup(seat)) <= LIMITS.startup_read_bytes, name)
    elif name == 'screen':
        screen = Door(seat).screen()
        _require(screen is not None and screen.box == '' and screen.working is False and not screen.unknown, name)
    elif name == 'quiet':
        # The ship's own verdict: record first, and the measured background reading second only where the record
        # leaves the tools unknown (idle.reading). A known pending tool, a queue or an open turn still holds.
        verdict = idle.reading(seat)
        _require(verdict.state is not None and verdict.hold is None and idle.at_rest(Door(seat).screen()), name)
    elif name == 'queued-input':
        _require(state.queued == () and not state.queue_error, name)
    elif name == 'tool':
        verdict = idle.reading(seat)
        _require(verdict.state is not None and verdict.hold is None and turn.tools
                 and all(tool.seconds is not None and tool.failed is False for tool in turn.tools), name)
    elif name == 'turn':
        _require(state.turn_open is False and turn.timed and turn.ended is not None, name)
    elif name == 'receipt':
        _require(launch is not None and sum(input_receipt.confirmed(seat.harness, record, form, launch.when) == 'delivered'
                                           for form in set(post.delivered_forms(order))) == 1, name)
    elif name == 'limit':
        # The Codex reader records a limit as a wall or a capped generation; it states no ended_at_limit.
        _require(state.capped is None and not state.walls and state.ended_at_limit is not True, name)
    elif name == 'refusal':
        _require(state.failure is None and turn.failure is None, name)
    elif name == 'record-read':
        # Codex names its conversation in session_meta alone; a second whole read must agree with the first.
        again, turns = seat.harness.read(record)
        _require(seat.record() == record and isinstance(seat.harness.session_id(record), str)
                 and again.turns == state.turns and again.pending_tools == state.pending_tools
                 and sum(candidate.input == turn.input for candidate in turns) == 1, name)
    elif name == 'allowance':
        usage = seat.harness.usage_from_records([(record, launch.when)], _now())
        _require(usage.error is None and bool(usage.windows), name)
    elif name == 'attribution':
        _require(ledger.attribution(post.Store(seat.ship.runtime), seat.name, turn) == order.id, name)
    else:
        raise qualification.Held('unknown fixed Codex case')
