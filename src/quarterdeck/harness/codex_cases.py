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
PRIVATE_SCREEN = True  # the failure observer supplies a separate, masked final frame
CASES = ('launch', 'startup-record', 'screen', 'quiet', 'queued-input', 'tool', 'turn', 'receipt', 'limit',
         'refusal', 'record-read', 'allowance', 'attribution')
FILES = ('harness/codex_cases.py', 'harness/codex_program.py', 'harness/codex_release.py',
         'harness/codex_qualification_diagnostics.py', 'harness/queue_witness.py',
         'harness/codex_signature.py', 'release_qualification.py', 'daily_live.py', 'check.py', 'seat.py',
         'door.py', 'idle.py', 'ledger.py', 'order_attribution.py', 'sandbox.py', 'key_launch.py',
         # The screen helpers the door and idle reach for Codex through capabilities: its launch-bound forms (the
         # provider wait, the start-up animation, the plain rest's capture and reading) and its box-wrap match, with
         # 0.177.1's pinned line-break table.
         'harness/capabilities.py', 'harness/codex_screen_forms.py', 'harness/codex_census.py', 'harness/codex_editor.py',
         'harness/codex_linebreak_0177.py', 'harness/codex_linebreak_0177_source.py',
         # The record reader capabilities.resumed_turn_reader dispatches to for the door's record-first hold on a
         # resumed launch (codex.open_turn). It is also in the Codex reader stamp, which this contract already carries;
         # listed here too because the door's reading reaches it through capabilities.
         'harness/codex.py')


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


def _verified_candidates(runtime, digest):
    """Daily and reviewed candidates for this bundle, verified whole again on either path."""
    from . import codex_release as source

    try:
        saved = source.saved_candidate(runtime)
        if saved and saved[1].sha256 == digest:
            yield saved
    except (source.Held, OSError, TypeError):
        pass
    try:
        rows = source.authorized_candidates(runtime)
    except (source.Held, OSError, TypeError):
        return
    for row in rows:
        if row.get('bundle_digest') == digest:
            try:
                yield row, source.staged(runtime, row)
            except source.Held:
                continue


def require_discovered(ship, release, pin):
    """The release and bundle must be exactly a verified candidate the ship saved."""
    from .codex_release import release as candidate_release

    for row, verified in _verified_candidates(ship.runtime, release.bundle_digest):
        try:
            if verified == pin and candidate_release(row, contract()) == release:
                return
        except (KeyError, TypeError, ValueError):
            continue
    raise qualification.Held('fixed qualification differs from every verified Codex candidate')


def default_hold(ship, digest):
    """Review a proposed default without declaring it or requiring its readers for a disposable measurement."""
    from . import codex_release as source

    try:
        current = contract()
        candidates = {(source.release(row, current), pin)
                      for row, pin in _verified_candidates(ship.runtime, digest)}
        if len(candidates) != 1:
            return 'no unique verified candidate for this bundle'
        release, pin = candidates.pop()
        if release.platform != source._target():
            return 'candidate platform differs from this machine'
        if qualification.retained_receipt(ship, release, 'codex-release') is None:
            return 'no passing qualification for this candidate and current contract'
        return _reader_hold(ship, release.version, pin)
    except (source.Held, qualification.Held, OSError, KeyError, TypeError, ValueError):
        return 'candidate or reader evidence unavailable'


def _reader_hold(ship, version, pin):
    from . import codex, queue_witness

    # The publisher receipt names the whole bundle. The queue proof names the bytes of bin/codex alone.
    expected = queue_witness.CODEX_DIGESTS.get(version)
    if not expected:
        return 'no measured queue executable for this version'
    with pin.path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
            return 'candidate executable differs from the measured queue executable'
    if version not in codex.COUNTED_VERSIONS:
        return 'unmeasured completion format'
    if version not in CodexHarness.background_versions or version not in CodexHarness.background_rest_versions:
        return 'unmeasured background or resting screen'
    routes = [choice for spec in ship.seats.values() for name in spec.pools
              if (choice := spec.for_pool(name)).harness == PROGRAM]
    if not routes:
        return 'no declared seat for this program'
    for choice in routes:
        size = ship.sessions[choice.session].window_size
        if not queue_witness.codex_queue_supported(version, size, choice.model, choice.effort):
            return 'no measured queue reader for this version, pane size and settings'
        window = codex._COMPACTION_WINDOWS.get((version, choice.model))
        if type(window) is not int or window <= 0:
            return 'unmeasured context window for a declared model'
    return None


def _now():
    return datetime.now(UTC)


def _require(proved, case):
    if not proved:
        raise qualification.Held(f'Codex qualification case unproved ({case})')


@contextmanager
def driver(ship, tmux, release, executable, env):
    """One adapter-owned check seat and at most one bounded ordinary order per disposable."""
    orders = []
    selected = seat = record = state = turn = None
    evidence = codex_qualification_diagnostics.Observation(lambda: seat)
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
                # The disposable path and title can wrap the status twice at 80 columns. Use the measured
                # unwrapped crew setup for this version only. Leave the model, workspace and task alone.
                size = (318, 71) if release.version == '0.180.0' else None
                spec = SeatSpec(seat_name, f'qd-check-{PROGRAM}-{run}', 'worker', PROGRAM, (pool.name,),
                                model=like.model, effort='high' if size else like.effort, cwd=ship.workspace,
                                sandbox=like.sandbox, model_mode=like.model_mode,
                                effort_mode='named' if size else like.effort_mode)
                seat = lifetime.enter_context(temporary_seat(ship, tmux, spec, orders, 'release qualification',
                                                             installed_version=release.version, check_inbox=True))
                if size:
                    # temporary_seat has opened the private session. The probe creates its seat window next.
                    tmux.run('set-option', '-t', f'={spec.session}:', 'default-size', f'{size[0]}x{size[1]}')

                def observe(phase, checks):
                    evidence.observe(phase, checks)
                    if size and phase == 'delivery':
                        pane = seat.pane()
                        _require(pane is not None and not pane.dead and not pane.in_mode
                                 and (pane.width, pane.height) == size, 'check pane geometry')

                seat._startup_input_bytes = LIMITS.opening_bytes
                checks = check.probe(seat.ship, seat, orders, minimal=True, input_bytes=LIMITS.order_bytes,
                                     patience=LIMITS.patience_seconds, observe=observe)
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
            _case(name, seat, selected, record, state, turn, orders[0], release, observe=evidence.detail)
            return json.dumps({'case': name, 'observation': 'ordinary-subscription-task'}, sort_keys=True).encode()

        yield prepare, measure, evidence


def _task_turns(harness, record, turns, order, since):
    """The whole-read turns whose input is this order, by the receipt's own rule.

    Codex records a submitted input without the final newline that every delivered form ends in (measured on
    0.166.0 and 0.177.1, credential-free). The receipt's boundary rule reads past that; the text between stays exact.
    """
    forms, ignoring = input_receipt.read_forms(harness, record, post.delivered_forms(order), since)
    return [turn for turn in turns if turn.input is not None and input_receipt.same_input(turn.input, forms, ignoring)]


def _label(hold):
    if hold is None:
        return None, None
    dimension = hold.dimension if hold.dimension in idle.REASONS else 'other'
    standard = idle.REASONS.get(hold.dimension)
    reason = ('standard' if hold.reason == standard else 'detail' if standard and hold.reason.startswith(standard)
              else 'other')
    return dimension, reason


_SAW = (("its screen could not be read", 'unreadable'), ("its screen is not the composer at rest", 'not-at-rest'),
        ("its screen's bottom line is not a measured form", 'unmeasured-form'), ('nothing in the background', 'nothing'),
        ('only its inbox watch', 'own-watch'), ('in the background', 'terminals'))


def _pending(state):
    if state is None:
        return None
    return 'unknown' if state.pending_tools is None else 'empty' if state.pending_tools == () else min(len(state.pending_tools), 99)


def _collect(events):
    def observe(event, **fields):
        events[event] = fields
    return observe


def _screen_fields(screen):
    return dict(result=idle.at_rest(screen), box=('none' if screen.box is None else 'empty' if screen.box == '' else 'text'),
                working=screen.working, queued=bool(screen.queued), unknown=bool(screen.unknown),
                interruption=screen.interruption is not None, starting=bool(screen.starting), fresh=bool(screen.fresh))


def _detail(observe, name, seat, verdict, events, screen, rest, turn=None, *, launch=None):
    """Every sub-condition of the quiet or tool verdict as the production path decided it (idle.reading's own
    observations): fixed labels, booleans and bounded counts, with no further record or screen read. The background
    reading and its first failing step are taken from the very screen idle.second judged. It never changes the
    verdict."""
    if observe is None:
        return
    detail = {}
    try:
        dimension, reason = _label(verdict.hold)
        detail['verdict'] = dict(state=verdict.state is not None, hold=dimension, reason=reason,
                                 witness='record-and-screen' if verdict.witness == idle.RECORD_AND_SCREEN else 'record')
        recorded = events.get('record')
        state = recorded['state'] if recorded else None
        detail['record'] = None if state is None else dict(
            turn_open=state.turn_open, queued='unknown' if state.queued is None else min(len(state.queued), 99),
            queue_error=bool(state.queue_error), pending=_pending(state))
        detail['record_hold'] = _label(recorded['hold'])[0] if recorded else 'not-read'
        detail['left'] = _label(events['left']['hold'])[0] if 'left' in events else 'not-run'
        # The launch _case already read; the gate itself is idle.second's, labelled skipped where it was not reached.
        version = events['version']['version'] if 'version' in events else getattr(launch, 'version', None)
        detail['version'] = dict(launched=version, gate=('reached' if 'version' in events else 'skipped'),
                                 measured=version in seat.harness.background_versions,
                                 rest=version in getattr(seat.harness, 'background_rest_versions', ()))
        if 'skip' in events:
            path = f"skipped:{events['skip']['reason']}"
        elif 'background' in events:
            path = 'read'
        else:
            path = 'not-called'  # the record's own hold was not tools-unknown, or there was no record
        detail['screen_path'] = path
        judged = events.get('screen', {}).get('screen')
        detail['judged_screen'] = None if judged is None else _screen_fields(judged)
        shape = getattr(seat.harness, 'footer_shape', None)
        detail['footer'] = 'not-read' if judged is None or shape is None else shape(judged)  # the same screen
        names = events['background']['names'] if 'background' in events else None
        detail['background'] = dict(
            result=('not-read' if 'background' not in events else 'none' if names is None else 'rest' if names == ()
                    else f'terminals:{min(sum(n for _, n in names), 99)}'),
            first_failed='not-read' if judged is None else seat.harness.background_failure(judged, version))
        if name == 'quiet':
            detail['own_at_rest'] = ('not-run' if rest is None else 'no-screen' if screen is None
                                     else _screen_fields(screen))
        if name == 'tool':
            tools = list(getattr(turn, 'tools', None) or ())
            detail['tools'] = dict(count=min(len(tools), 99), untimed=sum(t.seconds is None for t in tools),
                                   failed=sum(t.failed is True for t in tools), unmeasured=sum(t.failed is None for t in tools))
        failed = ('state-absent' if verdict.state is None else f'hold:{dimension}' if verdict.hold is not None
                  else None)
        if failed is None and name == 'quiet' and not rest:
            failed = 'composer-not-at-rest'
        if failed is None and name == 'tool':
            t = detail['tools']
            failed = ('no-tools' if not t['count'] else 'tool-untimed' if t['untimed'] else 'tool-failed' if t['failed']
                      else 'tool-unmeasured' if t['unmeasured'] else None)
        detail['first_failed'] = failed
    except Exception as error:  # the diagnostic never decides the case
        detail['unreadable'] = type(error).__name__ if type(error).__name__.isidentifier() else 'Unknown'
    observe(name, detail)


def _case(name, seat, selected, record, state, turn, order, release, observe=None):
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
        events = {}
        verdict = idle.reading(seat, **({'observe': _collect(events)} if observe is not None else {}))
        screen = rest = None
        if verdict.state is not None and verdict.hold is None:  # the original short-circuit: read only if needed
            screen = Door(seat).screen()
            rest = idle.at_rest(screen)
        _detail(observe, name, seat, verdict, events, screen, rest, launch=launch)
        _require(verdict.state is not None and verdict.hold is None and rest, name)
    elif name == 'queued-input':
        _require(state.queued == () and not state.queue_error, name)
    elif name == 'tool':
        events = {}
        verdict = idle.reading(seat, **({'observe': _collect(events)} if observe is not None else {}))
        _detail(observe, name, seat, verdict, events, None, None, turn, launch=launch)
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
