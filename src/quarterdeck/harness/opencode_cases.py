"""Fixed OpenCode qualification observations for a bounded ordinary local task."""

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import secrets

from .. import check, disposable_lease, first_install, idle, input_receipt, ledger, post, sandbox
from .. import release_qualification as qualification
from ..door import Door
from ..seat import temporary_seat
from ..ship import SeatSpec, program_adapter
from . import reader_stamp, sqlite_snapshot
from .opencode import OpenCodeHarness

PROGRAM = 'opencode'
CASES = ('launch', 'startup-record', 'quiet', 'queued-input', 'tool', 'turn',
         'receipt', 'limit', 'refusal', 'record-read', 'attribution')
FILES = ('harness/opencode_cases.py', 'harness/opencode_program.py', 'harness/opencode_release.py',
         'release_qualification.py', 'daily_live.py', 'check.py', 'seat.py', 'door.py', 'idle.py',
         'ledger.py', 'order_attribution.py', 'sandbox.py', 'key_launch.py', 'endpoint_relay.py',
         # The door reads OpenCode's known holds through capabilities; its screen reading is otherwise its reader's.
         'harness/capabilities.py')


@dataclass(frozen=True)
class Limits:
    opening_bytes: int = 1024
    order_bytes: int = 1024
    orders: int = 1
    patience_seconds: int = 45
    startup_read_bytes: int = qualification.STARTUP_READ_BYTES
    saved_evidence_bytes: int = qualification.SAVED_EVIDENCE_BYTES


LIMITS = Limits()


def contract():
    reader = reader_stamp.readers()[PROGRAM]
    attribution = reader_stamp.attributions()[PROGRAM]
    source = reader_stamp.files_stamp(FILES)
    if None in (reader, attribution, source):
        raise qualification.Held('fixed OpenCode case contract is unavailable')
    serialized = json.dumps([reader, attribution, source, CASES, asdict(LIMITS)], sort_keys=True)
    return hashlib.sha256(serialized.encode()).hexdigest()


def require_origin(ship, release):
    from .opencode_release import declared_release

    if declared_release(ship, release.bundle_digest) != release:
        raise qualification.Held('fixed qualification differs from the declared publisher artifact')


def _require(proved, case):
    if not proved:
        raise qualification.Held(f'OpenCode qualification case unproved ({case})')


@contextmanager
def driver(ship, tmux, release, executable, env):
    """One adapter-owned check seat and at most one bounded ordinary order per disposable."""
    from .opencode_release import _local_contract

    _local_contract(ship, release)
    _require(env.get('QD_TMUX_SOCKET') == tmux.socket and disposable_lease.refusal(ship) is None, 'disposable lease')
    selected = program_adapter(ship, OpenCodeHarness())
    orders = []
    seat = None
    record = None
    state = None
    turn = None
    with ExitStack() as lifetime:
        def prepare(name, copied, server, qd, environment):
            if seat is None:
                _require(selected.version() == release.version, 'exact version')

        def measure(name, copied, server, qd, environment):
            nonlocal seat, record, state, turn
            if seat is None:
                pool, _ = check.check_pool(ship, selected)
                _require(pool is not None, 'declared local pool')
                like = next((spec.for_pool(pool.name) for spec in ship.seats.values()
                             if pool.name in spec.pools and spec.for_pool(pool.name).harness == PROGRAM), None)
                _require(like is not None, 'declared local seat')
                run = secrets.token_hex(first_install.CHECK_RUN_BYTES)
                seat_name = first_install.check_seat_names(PROGRAM, run)[0]
                spec = SeatSpec(seat_name, f'qd-check-{PROGRAM}-{run}', 'worker', PROGRAM, (pool.name,),
                                model=like.model, effort=like.effort, cwd=ship.workspace, sandbox=like.sandbox,
                                model_mode=like.model_mode, effort_mode=like.effort_mode)
                seat = lifetime.enter_context(temporary_seat(ship, tmux, spec, orders, 'release qualification',
                                                             installed_version=release.version, check_inbox=True))
                seat._startup_input_bytes = LIMITS.opening_bytes
                checks = check.probe(seat.ship, seat, orders, minimal=True, input_bytes=LIMITS.order_bytes,
                                     patience=LIMITS.patience_seconds)
                _require(len(orders) == LIMITS.orders and checks and all(item.passed is True for item in checks), 'bounded task')
                record = seat.record()
                _require(record is not None, 'owned record')
                state, turns = seat.harness.read(record)
                forms = post.delivered_forms(orders[0])
                matches = [candidate for candidate in turns if candidate.input in forms]
                _require(len(matches) == 1, 'one record-confirmed task turn')
                turn = matches[0]
            _case(name, seat, selected, record, state, turn, orders[0], release)
            return json.dumps({'case': name, 'observation': 'ordinary-local-task'}, sort_keys=True).encode()

        yield prepare, measure


def _case(name, seat, selected, record, state, turn, order, release):
    launch = seat.launched()
    if name == 'launch':
        _require(launch is not None and seat.is_up and launch.version == release.version
                 and sandbox.program_argv(launch.argv)[:1] == (str(selected.program_pin.path),), name)
    elif name == 'startup-record':
        _require(len(qualification.joined_startup(seat)) <= LIMITS.startup_read_bytes, name)
    elif name == 'quiet':
        _require(idle.check(state, seat) is None and idle.at_rest(Door(seat).screen()), name)
    elif name == 'queued-input':
        _require(state.queued == () and not state.queue_error, name)
    elif name == 'tool':
        _require(state.pending_tools == () and turn.tools and all(tool.seconds is not None and tool.failed is False for tool in turn.tools), name)
    elif name == 'turn':
        _require(state.turn_open is False and turn.timed and turn.ended is not None, name)
    elif name == 'receipt':
        _require(launch is not None and sum(input_receipt.confirmed(seat.harness, record, form, launch.when) == 'delivered'
                                           for form in set(post.delivered_forms(order))) == 1, name)
    elif name == 'limit':
        _require(state.capped is None and state.ended_at_limit is False and turn.end_reason == 'stop', name)
    elif name == 'refusal':
        _require(state.failure is None and turn.failure is None, name)
    elif name == 'record-read':
        _, merged = sqlite_snapshot.snapshot(record, bound=LIMITS.startup_read_bytes)
        _require(bool(merged) and seat.record() == record and seat.harness.session_id(record) == state.conversation, name)
    elif name == 'attribution':
        _require(ledger.attribution(post.Store(seat.ship.runtime), seat.name, turn) == order.id, name)
    else:
        raise qualification.Held('unknown fixed OpenCode case')
