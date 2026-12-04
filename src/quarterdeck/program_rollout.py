"""Durable selection and strict same-conversation transitions for a verified release pair."""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path

from . import idle, input_receipt, ledger, person_quiet, post, record_owner, relaunch_intent
from . import release_discovery as discovery
from . import resting_failover, ship as shipmod, ship_locks, tended_sync
from .harness import release_sources, resume_target
from .release_qualification import LABEL, Release, SHA256
from .tmux import TmuxError


KIND = relaunch_intent.PROGRAM_RELEASE
LIMIT = 256 * 1024
_LEGS = ('candidate', 'stable', 'candidate')
_DIRECTIONS = {
    'stable-to-candidate': ('stable', 'candidate'),
    'candidate-to-stable': ('candidate', 'stable'),
}
_IN_HAND = ContextVar('release_move_in_hand', default=None)
_DESTINATION = ContextVar('release_move_destination', default=None)


class Held(shipmod.ShipError):
    pass


def adapter(program):
    result = release_sources.rollout(program)
    if result is None:
        raise Held('the program has no release move contract')
    return result


@contextmanager
def _folder(runtime, program, *children):
    with ExitStack() as opened:
        folder = opened.enter_context(discovery.directory(runtime))
        for name in ('program-releases', program, *children):
            folder = opened.enter_context(discovery.directory(folder.path / name, 0o700))
        yield folder


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('duplicate release record fields')
    return fields


def _read(runtime, program, name, *children, digest=None):
    try:
        with _folder(runtime, program, *children) as folder:
            fd = discovery.owned_file(folder.path / name, os.O_RDONLY)
            with os.fdopen(fd, 'rb') as stream:
                before = os.fstat(stream.fileno())
                raw = stream.read(LIMIT + 1)
                current = os.stat(name, dir_fd=folder.fd, follow_symlinks=False)
        if len(raw) > LIMIT:
            raise Held('release record exceeded its bound')
        if (not os.path.samestat(before, current) or before.st_ctime_ns != current.st_ctime_ns
                or before.st_size != len(raw) or digest is not None and hashlib.sha256(raw).hexdigest() != digest):
            raise Held('retained release record changed or its digest differs')
        value = json.loads(raw, object_pairs_hook=_unique_fields)
    except FileNotFoundError:
        return None
    except (ValueError, OSError, RecursionError) as error:
        raise Held('release record is unreadable') from error
    if not isinstance(value, dict) or type(value.get('format')) is not int or value['format'] != 1:
        raise Held('release record has an unknown format')
    return value


def _state(ship, program):
    data = _read(ship.runtime, program, 'rollout.json')
    if data is None:
        return None
    canary, intent = data.get('canary'), data.get('pending')
    pair = data.get('pair')
    if (data.get('program') != program or not isinstance(data.get('selected'), dict)
            or not isinstance(pair, dict) or not isinstance(pair.get('artifacts'), dict)
            or set(pair['artifacts']) != {'stable', 'candidate'}
            or not isinstance(canary, dict) or not isinstance(canary.get('seat'), str)
            or canary.get('legs') not in [list(_LEGS[:n]) for n in range(len(_LEGS) + 1)]):
        raise Held('release rollout state is unreadable')
    if intent is not None and (not isinstance(intent, dict) or not isinstance(intent.get('seat'), str)
                               or intent.get('stage') not in ('prepared', 'retiring', 'stopped', 'launching')
                               or intent.get('side') not in ('stable', 'candidate')):
        raise Held('release move intent is unreadable')
    return data


def _save(ship, program, state):
    raw = json.dumps(state, allow_nan=False).encode()
    if len(raw) + 1 > LIMIT:
        raise Held('release rollout state exceeded its bound')
    with _folder(ship.runtime, program) as folder:
        discovery.write_record(folder.path, 'rollout.json', state)


def _binding(pin):
    return {'path': pin.program_path, 'sha256': pin.sha256}


def _declared(ship, program, reference):
    if not isinstance(reference, dict) or not isinstance(reference.get('sha256'), str):
        raise Held('release selection is unreadable')
    pin = ship.artifact(program, reference['sha256'])
    if pin is None or _binding(pin) != reference:
        raise Held('a referenced release is missing from the ship declaration')
    return pin


def selected_pin(ship, program, seat):
    """Resolve independent starts from the seat's last proved choice."""
    active = _DESTINATION.get()
    if active is not None and active[:3] == (ship.folder, program, seat):
        return _declared(ship, program, active[3])
    state = _state(ship, program)
    if state is None:
        return ship.program_pins.get(program)
    reference = state['selected'].get(seat)
    if reference is None:
        reference = state.get('default')
    if reference is None:
        reference = state['pair']['artifacts']['stable']
    return _declared(ship, program, reference)


def restarting(seat):
    return _IN_HAND.get() is seat and _DESTINATION.get() is not None


def launch_held(seat):
    if _IN_HAND.get() is seat:
        return None
    if not hasattr(getattr(seat, 'ship', None), 'artifact'):
        return None
    declaration = seat.ship.seats.get(seat.name)
    programs = {seat.spec.harness}
    if declaration is not None:
        programs.update(declaration.for_pool(pool).harness for pool in declaration.pools)
    for program in programs:
        state = _state(seat.ship, program)
        intent = state.get('pending') if state else None
        if intent is not None and intent.get('seat') == seat.name:
            return 'a release move has an unresolved outcome'
    return None


def require_launch(seat):
    if reason := launch_held(seat):
        raise Held(f'{seat.name}: {reason}')


@contextmanager
def _claim(ship, program):
    path = ship_locks.hashed(ship.runtime, 'release-move', program)
    with ship_locks.held(path, f'{program} release move', wait=0):
        yield


@contextmanager
def _acting(seat):
    token = _IN_HAND.set(seat)
    try:
        yield
    finally:
        _IN_HAND.reset(token)


def _digests(value, keys):
    return (isinstance(value, dict) and value.keys() == keys
            and all(isinstance(item, str) and SHA256.fullmatch(item) for item in value.values()))


def _witness(seat, source, pair, releases):
    from .provenance import provider_route

    reference = pair.get('witness')
    if not isinstance(reference, dict):
        raise Held('completed native witness reference is missing')
    name, digest = reference.get('id'), reference.get('receipt')
    if (not isinstance(name, str) or not LABEL.fullmatch(name)
            or not isinstance(digest, str) or not SHA256.fullmatch(digest)):
        raise Held('completed native witness reference is invalid')

    program = seat.spec.harness
    route = releases['stable'].route
    required = source.required_positive_cases(route)
    verifier_contract = source.witness_contract()
    if required is None or verifier_contract is None:
        raise Held('native witness contract is unavailable for this route')
    scope = dict(program=program, artifacts=pair['artifacts'],
                 releases={side: asdict(release) for side, release in releases.items()},
                 route=route, provider_route=provider_route(seat.pool),
                 verifier_contract=verifier_contract)

    def document(filename, expected):
        data = _read(seat.ship.runtime, program, filename, 'witnesses', name, digest=expected)
        if data is None:
            raise Held(f'retained native evidence is missing ({filename})')
        if data.get('witness') != name or data.get('scope') != scope:
            raise Held(f'retained native evidence differs from the declared pair, contract or route ({filename})')
        return data

    completed = document('receipt.json', digest)
    if completed.get('result') != 'complete' or completed.get('legs') != pair['cases']:
        raise Held('native move-and-return witness did not complete on these legs')
    positive_refs = completed.get('positive')
    if not _digests(positive_refs, releases.keys()):
        raise Held('native witness lacks required positive case references')

    legs = {}
    for direction, (origin, destination) in _DIRECTIONS.items():
        leg = document(f'{direction}.json', pair['cases'][direction])
        if (leg.get('result') != 'proved' or leg.get('direction') != direction
                or leg.get('from') != pair['artifacts'][origin] or leg.get('to') != pair['artifacts'][destination]
                or not isinstance(leg.get('evidence'), dict) or not leg['evidence']):
            raise Held(f'native witness leg is unproved ({direction})')
        legs[direction] = leg

    positives = {}
    for side, expected in positive_refs.items():
        positive = document(f'{side}-positive.json', expected)
        cases = positive.get('cases')
        if (positive.get('artifact') != pair['artifacts'][side] or not isinstance(cases, dict)
                or cases.keys() != set(required)
                or any(not isinstance(row, dict) or row.get('result') != 'proved'
                       or not isinstance(row.get('evidence'), dict) or not row['evidence'] for row in cases.values())):
            raise Held(f'required positive native cases are unproved ({side})')
        positives[side] = positive

    verdict = source.verify_native_witness(seat, completed, legs, positives)
    if verdict is None:
        raise Held('native move-and-return verifier is pending for this adapter')
    if verdict is not True:
        raise Held('adapter could not prove the retained native witness')


def _pair(seat, proof):
    if not isinstance(proof, str) or not LABEL.fullmatch(proof):
        raise Held('release pair proof name is invalid')
    program = seat.spec.harness
    data = _read(seat.ship.runtime, program, f'{proof}.json', 'pairs')
    if data is None or data.get('program') != program:
        raise Held('native move and return proof is missing')
    try:
        stable = seat.ship.program_pins[program]
        candidate = seat.ship.program_candidates[program]
        cases = data['cases']
        receipts = data['qualification']
        releases = {side: Release(**receipts[side]['release']) for side in ('stable', 'candidate')}
    except (KeyError, TypeError, ValueError) as error:
        raise Held('release pair proof is unreadable or its declarations are missing') from error
    if (not _digests(cases, _DIRECTIONS.keys())
            or data.get('artifacts') != {'stable': _binding(stable), 'candidate': _binding(candidate)}):
        raise Held('native move and return proof differs from the declared pair')
    a, b = releases['stable'], releases['candidate']
    if (a.program, a.publisher, a.platform, a.route, a.contract) != (b.program, b.publisher, b.platform, b.route, b.contract):
        raise Held('release qualification contracts differ')
    source = adapter(program)
    for side, pin in (('stable', stable), ('candidate', candidate)):
        release = releases[side]
        if release.bundle_digest != pin.sha256 or not source.admitted(seat, pin, release, receipts[side].get('campaign')):
            raise Held(f'{side} ordinary qualification is unproved for this route')
    _witness(seat, source, data, releases)
    return data, stable, candidate, releases


def _launch(seat, pin, version):
    from .seat import process_start

    launch = seat.launched()
    if launch is None:
        raise Held('launch identity unavailable')
    pane = seat._lifecycle_pane(launch)
    if (pane is None or pane.dead or pane.in_mode or not launch.start
            or (pane.id, pane.pid) != (launch.pane, launch.pid)
            or process_start(launch.pid) != launch.start
            or launch.harness != pin.name or launch.pool != seat.pool.name or launch.version != version
            or not tended_sync.runs_pin(launch, pin)):
        raise Held('pane, process or launched release differs from its proof')
    try:
        exact = os.path.samefile(f'/proc/{launch.pid}/exe', pin.path)
    except OSError:
        exact = False
    if not exact or process_start(launch.pid) != launch.start or seat.launched() != launch:
        raise Held('launched executable identity is unproved')
    return launch


def _identity(launch):
    return {key: getattr(launch, key) for key in ('at', 'pane', 'pid', 'start')}


def _settings(seat):
    from .provenance import provider_route

    return {'pool': seat.pool.name, 'route': provider_route(seat.pool),
            'model': seat.spec.model, 'effort': seat.spec.effort,
            'model_mode': seat.spec.model_mode, 'effort_mode': seat.spec.effort_mode}


def _check_declaration(seat, pair):
    found = shipmod.load(seat.ship.folder)
    program = seat.spec.harness
    stable, candidate = found.program_pins.get(program), found.program_candidates.get(program)
    if (stable is None or candidate is None
            or pair['artifacts'] != {'stable': _binding(stable), 'candidate': _binding(candidate)}
            or found.seats.get(seat.name) != seat.ship.seats.get(seat.name)
            or found.pools.get(seat.pool.name) != seat.pool):
        raise Held('the release or seat declaration changed')


def _quiet(service, seat, canary_passed, command):
    from . import pending, request_queue

    if reason := relaunch_intent.held(seat):
        raise Held(reason)
    resting_failover.require_clear(seat)
    if any(row['id'] != command for row in request_queue.pending(seat.ship.runtime, seat.name)):
        raise Held('another seat request is waiting')
    if tended_sync.open_round(seat.ship.runtime) is not None:
        raise Held('group work is still active or unreadable')
    if pending.active(seat):
        raise Held('a delivery remains unsettled')
    state, hold = idle.reading(seat)
    if hold is not None:
        raise Held(hold.reason)
    if reason := service.handoff_quiet(seat, state, hold, action=KIND):
        raise Held(reason[1])
    if seat.session.human:
        if not canary_passed:
            raise Held('the crew canary has not passed')
        reading = service.relaunch_person_input(seat)
        quiet = person_quiet.quiet_for(reading, post.now()) if reading is not None else None
        if quiet is None or quiet < person_quiet.QUIET:
            raise Held('the person has no proved twenty-minute quiet interval')
        return reading['at']
    return None


def _observe(service, seat, pair, origin, destination, version, canary_passed, command):
    _check_declaration(seat, pair)
    launched = _launch(seat, origin, version)
    _, target = seat.strict_resume(destination.name, destination.sha256, release_move=True)
    if seat.lookup_record() != target.record or record_owner.pinned_reader(seat, target.record) != origin.name:
        raise Held('the launch has no exact owned record')
    person_at = _quiet(service, seat, canary_passed, command)
    source = adapter(origin.name)
    native_selection = source.launch_selection(launched)
    if native_selection is None:
        raise Held('native launch settings are unproved')
    history = source.history(target)
    if seat.launched() != launched or seat.lookup_record() != target.record:
        raise Held('the launch or record changed while it was read')
    return dict(origin=_identity(launched), target={'id': target.id, 'record': str(target.record)},
                history=history, person_at=person_at, settings=_settings(seat), native_selection=native_selection)


def _target(intent):
    return resume_target.Target(intent['target']['id'], Path(intent['target']['record']))


def _canary_turn(service, seat, intent, identifier, previous):
    """An exact fresh order was delivered and answered on the canary's previous launch."""
    if not isinstance(identifier, str):
        raise Held('the canary needs a record-confirmed order after its last move')
    order = service.store.get(identifier)
    target = _target(intent)
    launch = seat.launched()
    forms = set(post.delivered_forms(order))
    accepted = [row for row in seat.harness.inputs(target.record)
                if row.kind in ('accepted', 'consumed') and row.at is not None and row.at >= launch.when
                and row.text in forms]
    attributed = [turn for turn in seat.harness.turns(target.record)
                  if (turn.timed and turn.started is not None and turn.started >= launch.when and turn.input in forms
                      and ledger.attribution(service.store, seat.name, turn) == order.id)]
    if (order.kind != 'order' or order.to != seat.name or not launch.when <= order.at
            or len(accepted) != 1 or len(attributed) != 1
            or service.attempts.latest(seat.name).get(order.id) != 'delivered'
            or service.store.is_open(order)
            or not any(input_receipt.confirmed(seat.harness, target.record, text, launch.when) == 'delivered'
                       for text in forms)
            or previous['history'] == intent['history']
            or adapter(seat.spec.harness).history(target, prefix=previous['history']['span']) != previous['history']):
        raise Held('the canary order and its continuation are unproved')


def _new_state(program, proof, pair, seat):
    return dict(format=1, program=program, proof=proof, pair=pair, selected={}, default=None,
                canary={'seat': seat.name, 'legs': []}, pending=None, frozen=None, last=None)


def _ready(state, seat, side, canary):
    legs = state['canary']['legs']
    passed = legs == list(_LEGS)
    if canary and state['canary']['seat'] != seat.name:
        raise Held('this wave already has its own canary')
    if not passed and (not canary or state['canary']['seat'] != seat.name or seat.session.human):
        raise Held('a crew canary must pass before the wave')
    if not passed and side != _LEGS[len(legs)]:
        raise Held('the canary must move, return and move again')
    return passed


def _restart(seat, pin, version, target):
    original = seat.harness
    token = _DESTINATION.set((seat.ship.folder, pin.name, seat.name, _binding(pin)))
    try:
        seat.harness = seat._adapter_for(seat.spec)
        observed, note = seat._observe_selection()
        if observed != version:
            raise Held('selected executable reports a different version')
        seat._require_resume(expected=target)
        return seat._up(resume=True, observation=(observed, note), target=target)
    finally:
        seat.harness = original
        _DESTINATION.reset(token)


def _finish(service, seat, state, pin, version):
    intent = state['pending']
    target = _target(intent)
    _check_declaration(seat, state['pair'])
    launched = _launch(seat, pin, version)
    source = adapter(pin.name)
    if (not launched.when > datetime.fromisoformat(intent['origin']['at'])
            or launched.resume != target.id or _settings(seat) != intent['settings']
            or seat.record() != target.record or record_owner.pinned_reader(seat, target.record) != pin.name
            or source.launch_selection(launched) != intent['native_selection']
            or seat._require_resume(expected=target) != target or not source.joined(launched, target)
            or source.history(target) != intent['history']
            or seat.launched() != launched):
        raise Held('the new launch did not prove the original conversation and settings')
    state['selected'][seat.name] = _binding(pin)
    if intent['canary'] and len(state['canary']['legs']) < len(_LEGS):
        state['canary']['legs'].append(intent['side'])
    state['last'] = {**intent, 'destination': _identity(launched)}
    state['pending'] = None
    candidates = {name for name, spec in seat.ship.seats.items()
                  if any(spec.for_pool(pool).harness == pin.name for pool in spec.pools)}
    candidate = state['pair']['artifacts']['candidate']
    state['default'] = candidate if candidates and all(state['selected'].get(name) == candidate for name in candidates) else None
    _save(seat.ship, pin.name, state)
    service.log('release-move', seat=seat.name, outcome='confirmed', direction=intent['side'], command=intent['command'])
    return f'{seat.name} continued its conversation on the {intent["side"]} release'


def move(service, seat, *, side, proof, canary, after, command):
    """Apply one eligible transition. Every later request observes its durable outcome."""
    if side not in ('stable', 'candidate') or type(canary) is not bool or not isinstance(command, str):
        raise Held('release move request is incomplete')
    program = seat.spec.harness
    with _claim(seat.ship, program), ExitStack() as transition:
        state = _state(seat.ship, program)
        if state is not None and (state.get('pending') is not None or state.get('frozen') is not None):
            raise Held('the release wave is held for review')
        try:
            pair, stable, candidate, releases = _pair(seat, proof)
        except (OSError, ValueError, TypeError, KeyError, shipmod.ShipError):
            if state is not None:
                state['frozen'] = 'release pair eligibility became unproved'
                _save(seat.ship, program, state)
            raise
        if state is None:
            if not canary or side != 'candidate' or seat.session.human:
                raise Held('start with the crew canary on the candidate')
            state = _new_state(program, proof, pair, seat)
        if state['proof'] != proof or state['pair'] != pair:
            raise Held('the request differs from the release wave')
        if state['last'] is not None and state['last']['command'] == command:
            return f'{seat.name} already completed this release move'
        passed = _ready(state, seat, side, canary)
        origin_side = 'stable' if side == 'candidate' else 'candidate'
        origin, destination = (stable, candidate) if side == 'candidate' else (candidate, stable)
        if selected_pin(seat.ship, program, seat.name) != origin:
            raise Held('the seat does not select the expected source release')
        transition.enter_context(seat._lifecycle(automatic=True))
        transition.enter_context(seat._transition())
        transition.enter_context(_acting(seat))
        if relaunch_intent.pending(seat):
            raise Held('the seat has another relaunch intent')
        try:
            observed = _observe(service, seat, pair, origin, destination, releases[origin_side].version, passed, command)
            if canary and not passed and state['canary']['legs']:
                _canary_turn(service, seat, observed, after, state['last'])
            seat._accept_pool()
            seat._admit_transition()
            intent = dict(**observed, seat=seat.name, side=side, command=command, stage='prepared', canary=canary)
            state['pending'] = intent
            _save(seat.ship, program, state)
            with relaunch_intent.section(service, seat, KIND, resume=True, automatic=True):
                target = _target(intent)
                relaunch_intent.record_destination(seat, True, target=target)
                intent['stage'] = 'retiring'
                _save(seat.ship, program, state)
                try:
                    if _pair(seat, proof)[0] != pair:
                        raise Held('release pair eligibility changed at the last check')
                    final = _observe(service, seat, pair, origin, destination, releases[origin_side].version, passed, command)
                    if final != observed:
                        raise Held('the launch, native history or quiet observation changed at the last check')
                except (OSError, ValueError, TmuxError, shipmod.ShipError):
                    intent['stage'] = 'prepared'  # this caller knows it has not stopped the seat
                    raise
                seat._relaunch_down()
                if tended_sync.seat_live(seat)[0] != 'down' or seat.launched() is not None:
                    raise Held('the old launch did not prove retirement')
                intent['stage'] = 'stopped'
                _save(seat.ship, program, state)
                intent['stage'] = 'launching'
                _save(seat.ship, program, state)
                _restart(seat, destination, releases[side].version, target)
                return _finish(service, seat, state, destination, releases[side].version)
        except (OSError, ValueError, TmuxError, shipmod.ShipError) as error:
            if state['pending'] is not None and state['pending']['stage'] == 'prepared':
                state['pending'] = None  # the last check failed before any stop
                relaunch_intent.clear(seat.ship.runtime, seat.name, 'release preflight')
            state['frozen'] = str(error) if isinstance(error, Held) else type(error).__name__
            _save(seat.ship, program, state)
            raise Held(f'{seat.name}: release wave held ({state["frozen"]})') from None


def _programs(ship):
    if not hasattr(ship, 'artifact'):
        return set()
    return {spec.for_pool(pool).harness for spec in ship.seats.values() for pool in spec.pools}


def recover(service):
    """Resolve interrupted release intents from their exact saved scope, never a fresh start."""
    for program in _programs(service.ship):
        try:
            before = _state(service.ship, program)
            if before is None or before.get('pending') is None:
                continue
            with _claim(service.ship, program):
                state = _state(service.ship, program)
                if state is None or state['pending'] is None or state.get('frozen') is not None:
                    continue
                intent = state['pending']
                seat = service.seat(intent['seat'])
                with seat._lifecycle(automatic=True), seat._transition(), _acting(seat):
                    try:
                        pair, stable, candidate, releases = _pair(seat, state['proof'])
                        if pair != state['pair'] or _settings(seat) != intent['settings']:
                            raise Held('the saved release or pool selection changed')
                        side = intent['side']
                        destination = candidate if side == 'candidate' else stable
                        if intent['stage'] == 'stopped':
                            _check_declaration(seat, pair)
                            from .seat import process_alive
                            if (process_alive(intent['origin']['pid'], intent['origin']['start'])
                                    or seat.launched() is not None or tended_sync.seat_live(seat)[0] != 'down'
                                    or relaunch_intent.held(seat) or seat._walled_now()
                                    or adapter(program).history(_target(intent)) != intent['history']):
                                raise Held('retired launch or owned history is unproved')
                            seat._admit_transition()
                            intent['stage'] = 'launching'
                            _save(seat.ship, program, state)
                            _restart(seat, destination, releases[side].version, _target(intent))
                        elif intent['stage'] != 'launching':
                            raise Held('interrupted before retirement was proved')
                        _finish(service, seat, state, destination, releases[side].version)
                    except (OSError, ValueError, TmuxError, shipmod.ShipError) as error:
                        state['frozen'] = str(error) if isinstance(error, Held) else type(error).__name__
                        _save(service.ship, program, state)
                    else:
                        relaunch_intent.clear(service.ship.runtime, seat.name, 'release move recovery')
        except (OSError, ValueError, KeyError, TypeError, shipmod.ShipError):
            continue  # a damaged or busy scope grants no transition


def status(ship):
    rows = []
    for program in _programs(ship):
        try:
            state = _state(ship, program)
        except (OSError, shipmod.ShipError):
            rows.append(f'{program} release wave held (state unreadable)')
            continue
        if state and state.get('frozen'):
            rows.append(f'{program} release wave held ({state["frozen"]})')
        elif state and state.get('pending'):
            rows.append(f'{program} release move awaiting proof for {state["pending"].get("seat", "unknown seat")}')
    return rows
