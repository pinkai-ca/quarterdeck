"""Durable selection and strict same-conversation transitions for a verified release pair."""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import os
import shlex
from pathlib import Path
import stat

from . import durable, idle, input_receipt, ledger, person_quiet, post, record_owner, relaunch_intent
from . import release_discovery as discovery
from . import resting_failover, ship as shipmod, ship_locks, tended_sync
from .harness import release_sources, resume_target
from .release_qualification import LABEL, Release, SHA256
from .tmux import TmuxError


KIND = relaunch_intent.PROGRAM_RELEASE
LIMIT = 256 * 1024
RETIRED_RELEASE = "retired-release.json"
_LEGS = ('candidate', 'stable', 'candidate')
_DIRECTIONS = {
    'stable-to-candidate': ('stable', 'candidate'),
    'candidate-to-stable': ('candidate', 'stable'),
}
_IN_HAND = ContextVar('release_move_in_hand', default=None)
_DESTINATION = ContextVar('release_move_destination', default=None)


class Held(shipmod.ShipError):
    pass


class MissingDeclaration(Held):
    pass


def adapter(program):
    result = release_sources.rollout(program)
    if result is None:
        raise Held('the program has no release move contract')
    return result


@contextmanager
def _folder(runtime, program, *children, create=False):
    with ExitStack() as opened:
        folder = opened.enter_context(discovery.directory(runtime))
        for name in ('program-releases', program):
            folder = opened.enter_context(discovery.directory(folder.path / name, 0o700))
        for name in children:
            folder = opened.enter_context(discovery.directory(folder.path / name, 0o700, create=create))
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
            or canary.get('legs') not in [list(_LEGS[:n]) for n in range(len(_LEGS) + 1)]
            or not isinstance(canary.get('orders', []), list)
            or not all(isinstance(order, str) and order for order in canary.get('orders', []))):
        raise Held('release rollout state is unreadable')
    if intent is not None and (not isinstance(intent, dict) or not isinstance(intent.get('seat'), str)
                               or intent.get('stage') not in ('prepared', 'retiring', 'stopped', 'launching')
                               or intent.get('side') not in ('stable', 'candidate')):
        raise Held('release move intent is unreadable')
    orders = canary.setdefault('orders', [])
    if len(orders) not in {len(canary['legs']), max(0, len(canary['legs']) - 1)} or len(set(orders)) != len(orders):
        raise Held('release canary turn evidence is unreadable')
    # Earlier state put a pre-stop write in pending. Recover it as a preparation.
    if intent is not None and intent['stage'] in ('prepared', 'retiring'):
        if data.get('preparing') is not None:
            raise Held('release preparations overlap')
        data['preparing'], data['pending'] = intent, None
    preparing = data.get('preparing')
    if preparing is not None and (
            data.get('pending') is not None or not isinstance(preparing, dict)
            or not isinstance(preparing.get('seat'), str)
            or preparing.get('stage') not in ('prepared', 'retiring')
            or preparing.get('side') not in ('stable', 'candidate')):
        raise Held('release preparation is unreadable')
    participants = data.get('participants', {})
    departures = data.get('departures', {})
    if (not isinstance(participants, dict) or not isinstance(departures, dict)
            or any(outcome not in (None, 'down', 'left program', 'departed') for outcome in participants.values())
            or not departures.keys() <= participants.keys()
            or not {name for name, outcome in participants.items() if outcome == 'departed'} <= departures.keys()
            or any(not isinstance(review, dict) or not isinstance(review.get('command'), str)
                   or not _review_words(review.get('reason')) or not isinstance(review.get('at'), str)
                   for review in departures.values())):
        raise Held('release wave participants are unreadable')
    catchups = data.get('catchups', {})
    if (not isinstance(catchups, dict)
            or any(not isinstance(result, dict) or result.get('seat') != seat
                   or result.get('catch_up') is not True or not isinstance(result.get('command'), str)
                   for seat, result in catchups.items())):
        raise Held('release catch-up evidence is unreadable')
    ready = data.get('ready_to_close')
    if ready is not None and (not isinstance(ready, dict) or not isinstance(ready.get('command'), str)
                              or not isinstance(ready.get('at'), str)):
        raise Held('release wave completion evidence is unreadable')
    return data


def _save(ship, program, state):
    raw = json.dumps(state, allow_nan=False).encode()
    if len(raw) + 1 > LIMIT:
        raise Held('release rollout state exceeded its bound')
    with _folder(ship.runtime, program) as folder:
        discovery.write_record(folder.path, 'rollout.json', state)


def _binding(pin):
    return {'path': pin.program_path, 'sha256': pin.sha256}


def launch_artifact(seat):
    pin = getattr(seat.harness, 'program_pin', None)
    return _binding(pin) if pin is not None and release_sources.rollout(pin.name) is not None else None


def _declared(ship, program, reference):
    if not isinstance(reference, dict) or not isinstance(reference.get('sha256'), str):
        raise Held('release selection is unreadable')
    pin = ship.artifact(program, reference['sha256'])
    if pin is None or _binding(pin) != reference:
        raise MissingDeclaration('a referenced release is missing from the ship declaration')
    return pin


def _require_pair_declaration(ship, state):
    for reference in state['pair']['artifacts'].values():
        _declared(ship, state['program'], reference)


def selected_pin(ship, program, seat):
    """Resolve independent starts from the seat's last proved choice."""
    active = _DESTINATION.get()
    if active is not None and active[:3] == (ship.folder, program, seat):
        return _declared(ship, program, active[3])
    if program not in _programs(ship, (program,)):
        return ship.program_pins.get(program)
    return _wave_pin(ship, program, seat, _state(ship, program))


def _wave_pin(ship, program, seat, state):
    if state is None or state.get('closed'):
        return ship.program_pins.get(program)
    _require_pair_declaration(ship, state)
    reference = state['selected'].get(seat)
    if reference is None:
        reference = state.get('default')
    if reference is None:
        reference = state['pair']['artifacts']['stable']
    return _declared(ship, program, reference)


def restarting(seat):
    return _IN_HAND.get() is seat and _DESTINATION.get() is not None


def _missing_words(program):
    return f'{program} release wave needs a human: a referenced release is missing from the ship declaration'


def launch_held(seat, *, alarm=False):
    if _IN_HAND.get() is seat:
        return None
    if not hasattr(getattr(seat, 'ship', None), 'artifact'):
        return None
    declaration = seat.ship.seats.get(seat.name)
    programs = {seat.spec.harness}
    if declaration is not None:
        programs.update(declaration.for_pool(pool).harness for pool in declaration.pools)
    for program in _programs(seat.ship, programs):
        state = _state(seat.ship, program)
        if state is None:
            continue
        if program == seat.spec.harness and not state.get('closed'):
            try:
                selected_pin(seat.ship, program, seat.name)
            except MissingDeclaration:
                return _missing_words(program)
        if intent := _held_move(state):
            if intent['seat'] == seat.name and (
                    not state.get('preparing') or not _origin_running(seat, intent)):
                if not alarm or _move_status(seat.ship, state) == 'held':
                    return _hold_words(intent)
    return None


def _held_move(state):
    return state.get('pending') or state.get('preparing')


def _hold_words(intent):
    boundary = {
        'prepared': 'before retirement', 'retiring': 'retirement',
        'stopped': 'after retirement', 'launching': 'continuation',
    }[intent['stage']]
    if intent.get('settlement') is not None:
        boundary = 'reviewed continuation'
    return f'release move has an unresolved outcome and needs a human at {boundary}'


def require_launch(seat):
    if reason := launch_held(seat):
        raise Held(f'{seat.name}: {reason}')


@contextmanager
def launch_scope(seat):
    """Keep a wave's membership and promotion checks outside an ordinary launch decision."""
    live_ship = getattr(seat, 'ship', None)
    program = seat.spec.harness if hasattr(seat, 'spec') else None
    if (_IN_HAND.get() is seat or not hasattr(live_ship, 'artifact')
            or program not in _programs(live_ship, (program,))):
        yield
        return
    with ExitStack() as owned:
        try:
            owned.enter_context(_claim(live_ship, program, shared=True, wait=ship_locks.WAIT))
        except ship_locks.Busy:
            activity = _active_move(live_ship, program)
            raise Held(f'{seat.name}: waited {ship_locks.WAIT:g}s for {activity}') from None
        yield


def resume_hold(seat, record, *, program=None, state=None):
    """A conversation on a managed artifact can cross the pair only through a proved move."""
    from . import provenance

    if _IN_HAND.get() is seat or record is None or not hasattr(getattr(seat, 'ship', None), 'artifact'):
        return None
    program = program or seat.spec.harness
    if state is None:
        if program not in _programs(seat.ship, (program,)):
            return None
        state = _state(seat.ship, program)
    if state is None:
        return None
    destination = _wave_pin(seat.ship, program, seat.name, state)
    pair = state['pair']['artifacts']
    if destination is None or _binding(destination) not in pair.values():
        return None
    launch = seat.launched()
    if launch is not None and launch.harness == program:
        source = getattr(launch, 'release_artifact', None)
        if source is None:
            source = next((item for item in pair.values() if
                           (pin := seat.ship.artifact(program, item['sha256'])) is not None
                           and tended_sync.runs_pin(launch, pin)), None)
    else:
        try:
            source = provenance.retained_release(seat.trusted, record, program)
        except (OSError, ValueError, KeyError, AttributeError, shipmod.ShipError):
            return f'{program} release resume needs a human: the conversation’s release evidence is unreadable'
    if source is None:
        # A legacy launch has no artifact in its join. Before moves, the wave selected its original stable side.
        source = state['selected'].get(seat.name, pair['stable'])
    if source != _binding(destination):
        if (_is_promoted(seat.ship, state) and source == pair['stable'] and _binding(destination) == pair['candidate']
                and (state.get('closed') or {}).get('outcome') == 'complete'):
            command = shlex.join(('qd', 'release-catch-up', seat.name, state['proof']))
            return f'{program} release resume needs a human: the conversation was on a different release; run {command}'
        return f'{program} release resume needs a human: the conversation was on a different release'
    return None


def require_resume(seat, target, *, program=None):
    if target is None:
        selected = program or seat.spec.harness
        if (_IN_HAND.get() is seat or not hasattr(getattr(seat, 'ship', None), 'artifact')
                or selected not in _programs(seat.ship, (selected,))):
            return
        record = seat.lookup_record()
    else:
        record = target.record
    if words := resume_hold(seat, record, program=program):
        raise Held(f'{seat.name}: {words}')


def _move_marker(ship, program):
    return ship_locks.hashed(ship.runtime, 'release-move', program).with_suffix('.active')


def _active_move(ship, program):
    from . import seat_files, servicectl

    try:
        marker = json.loads(seat_files.read_text(_move_marker(ship, program)) or 'null')
        if (isinstance(marker, dict) and type(marker.get('pid')) is int and isinstance(marker.get('start'), str)
                and isinstance(marker.get('activity'), str)
                and servicectl.process_start(marker['pid']) == marker['start']):
            return marker['activity']
    except (OSError, ValueError, shipmod.ShipError):
        pass
    try:
        state = _state(ship, program)
        if state is not None:
            if intent := _held_move(state):
                return f'{program} release move {intent["command"]} for {intent["seat"]}'
            return f'{program} release wave {state["proof"]} recovery'
    except (OSError, ValueError, shipmod.ShipError):
        pass
    return f'{program} release move or recovery'


@contextmanager
def _claim(ship, program, *, create=True, shared=False, wait=0, activity=None):
    path = ship_locks.hashed(ship.runtime, 'release-move', program)
    with ship_locks.held(path, f'{program} release move', wait=wait, create=create, shared=shared):
        if activity is None:
            yield
        else:
            from . import servicectl

            marker = _move_marker(ship, program)
            pid = os.getpid()
            data = dict(pid=pid, start=servicectl.process_start(pid), activity=activity)
            durable.replace_file(marker, json.dumps(data) + '\n')
            try:
                yield
            finally:
                marker.unlink(missing_ok=True)


def _move_status(ship, state):
    try:
        with _claim(ship, state['program'], create=False, shared=True):
            return 'held'  # a saved intent with no active owner needs recovery or review
    except ship_locks.Busy:
        return 'in flight'
    except (OSError, shipmod.ShipError):
        return 'held'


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


def _witness(seat, source, pair, releases, *, returning=None):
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

    verdict = source.verify_native_witness(seat, completed, legs, positives, returning=returning)
    if verdict is None:
        raise Held('native move-and-return verifier is pending for this adapter')
    if verdict is not True:
        raise Held('adapter could not prove the retained native witness')


def _pair(seat, proof, *, returning=None, wave=None):
    if not isinstance(proof, str) or not LABEL.fullmatch(proof):
        raise Held('release pair proof name is invalid')
    program = seat.spec.harness
    data = _read(seat.ship.runtime, program, f'{proof}.json', 'pairs')
    if data is None or data.get('program') != program:
        raise Held('native move and return proof is missing')
    try:
        stable = seat.ship.program_pins[program]
        candidate = seat.ship.program_candidates[program]
        if wave is not None and data == wave['pair']:
            stable = _declared(seat.ship, program, data['artifacts']['stable'])
            candidate = _declared(seat.ship, program, data['artifacts']['candidate'])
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
    _witness(seat, source, data, releases, returning=returning)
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


def _origin_running(seat, observation):
    """The original process is still in the same live pane; uncertainty grants no release."""
    from .seat import process_start

    try:
        launch = seat.launched()
        if launch is None or not launch.start or _identity(launch) != observation['origin']:
            return False
        pane = seat._lifecycle_pane(launch)
        return (pane is not None and not pane.dead and (pane.id, pane.pid) == (launch.pane, launch.pid)
                and process_start(launch.pid) == launch.start and seat.launched() == launch)
    except (OSError, KeyError, ValueError, TmuxError, shipmod.ShipError):
        return False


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
            or stable != seat.ship.program_pins.get(program)
            or candidate != seat.ship.program_candidates.get(program)
            or (pair['artifacts'] != {'stable': _binding(stable), 'candidate': _binding(candidate)}
                and pair['artifacts'] != {'stable': _binding(candidate), 'candidate': _binding(stable)})
            or found.seats.get(seat.name) != seat.ship.seats.get(seat.name)
            or found.pools.get(seat.pool.name) != seat.pool):
        raise Held('the release or seat declaration changed')


def _quiet(service, seat, canary_passed, command, *, retired=None):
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
    if retired is None:
        state, hold = idle.reading(seat)
        if hold is not None:
            raise Held(hold.reason)
        if reason := service.handoff_quiet(seat, state, hold, action=KIND):
            raise Held(reason[1])
    else:
        hold = idle.check(seat.harness.state(_target(retired).record))
        if hold is not None:
            raise Held(hold.reason)
        if any(result in (None, 'pending', 'blind', 'queued')
               for result in service.attempts.latest(seat.name).values()):
            raise Held('a delivery to the retired launch is not confirmed')
    if seat.session.human:
        if not canary_passed:
            raise Held('the crew canary has not passed')
        reading = (service.relaunch_person_input(seat) if retired is None else {'at': retired['retired_at']})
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


def remember_retired(seat, launch):
    """Keep an exact managed launch and its final joined native history before retirement removes it."""
    from . import provenance
    from .seat import process_alive

    artifact = getattr(launch, 'release_artifact', None)
    if (artifact is None or not launch.start or launch.harness != seat.spec.harness
            or seat.spec.role == 'hand' or seat.spec.temporary
            or getattr(launch, 'route_unproved', True) or launch.pool != seat.pool.name):
        return
    try:
        if process_alive(launch.pid, launch.start):
            return
        source = adapter(launch.harness)
        record = seat.lookup_record()
        if (record is None or record_owner.pinned_reader(seat, record) != launch.harness
                or not provenance.retained_launch(seat.trusted, record, launch)):
            return
        identifier = resume_target.identify(seat.harness, record)
        native_selection = source.launch_selection(launch)
        if identifier is None or native_selection is None or (launch.resume and launch.resume != identifier):
            return
        target = resume_target.Target(identifier, record)
        fact = dict(format=1, program=launch.harness, artifact=artifact, version=launch.version,
                    origin=_identity(launch), target={'id': identifier, 'record': str(record)},
                    history=source.history(target), settings=_settings(seat), native_selection=native_selection,
                    retired_at=post.now().isoformat())
        if seat.launched() == launch and seat.lookup_record() == record:
            durable.replace_file(seat.trusted / RETIRED_RELEASE, json.dumps(fact) + '\n')
    except (OSError, ValueError, TypeError, shipmod.ShipError):
        # Retirement itself does not depend on being able to prove a future release move.
        return


def _observe_retired(service, seat, pair, origin, destination, version, command):
    from . import program_holds, provenance, seat_files
    from .seat import process_alive

    _check_declaration(seat, pair)
    if reason := program_holds.policy(seat).blocked(seat.name, origin.name):
        raise Held(reason)
    if seat._walled_now():
        raise Held('the saved pool is spent')
    if seat.launched() is not None or tended_sync.seat_live(seat)[0] != 'down':
        raise Held('the former launch is not proved down')
    program = origin.name
    try:
        saved = json.loads(seat_files.read_text(seat.trusted / RETIRED_RELEASE) or 'null')
        if (not isinstance(saved, dict) or saved.get('format') != 1
                or (saved.get('program'), saved.get('artifact'), saved.get('version'))
                != (program, _binding(origin), version) or saved.get('settings') != _settings(seat)):
            raise Held('the retired launch does not prove the exact former release and settings')
        identity = saved['origin']
        retired_at = datetime.fromisoformat(saved['retired_at'])
        if (not identity['start'] or retired_at < datetime.fromisoformat(identity['at'])
                or retired_at > post.now() or process_alive(identity['pid'], identity['start'])):
            raise Held('the retained launch retirement is unproved')
        _, target = seat.strict_resume(destination.name, destination.sha256, release_move=True)
        if (target != _target(saved) or seat.lookup_record() != target.record
                or record_owner.pinned_reader(seat, target.record) != program
                or not provenance.retained_release_matches(seat.trusted, target.record, program, identity['at'],
                                                          _binding(origin))
                or adapter(program).history(target) != saved['history']):
            raise Held('the retired conversation or its history changed')
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise Held('retired launch or history evidence is unreadable') from error
    person_at = _quiet(service, seat, True, command, retired=saved)
    if seat.launched() is not None or seat.lookup_record() != target.record:
        raise Held('the retired launch or record changed while it was read')
    return {**{key: saved[key] for key in ('origin', 'target', 'history', 'settings', 'native_selection')},
            'person_at': person_at, 'source_down': True}


def _target(intent):
    return resume_target.Target(intent['target']['id'], Path(intent['target']['record']))


def _canary_turn(service, seat, intent, identifier, previous):
    """An exact fresh order was delivered and answered on the canary's previous launch."""
    if not isinstance(identifier, str):
        raise Held('the canary needs a record-confirmed order after its last move')
    order = service.store.get(identifier)
    target = _target(intent)
    launch = seat.launched()
    if order is None or launch is None or _identity(launch) != previous['destination']:
        raise Held('the canary order or its originating launch is unproved')
    forms = set(post.delivered_forms(order))
    accepted = [row for row in seat.harness.inputs(target.record)
                if row.kind in ('accepted', 'consumed') and row.at is not None and row.at >= launch.when
                and row.text in forms]
    attributed = [turn for turn in seat.harness.turns(target.record)
                  if (turn.timed and turn.started is not None and turn.started >= launch.when and turn.input in forms
                      and ledger.attribution(service.store, seat.name, turn) == order.id)]
    deliveries = [row for row in service.attempts.for_message(order.id)
                  if row.seat == seat.name and row.accepted]
    report = service.store.closing_report(order)
    boundary = datetime.fromisoformat(previous['reviewed_at']) if 'reviewed_at' in previous else launch.when
    if (order.kind != 'order' or order.to != seat.name or order.at < max(boundary, launch.when)
            or len(accepted) != 1 or len(attributed) != 1 or len(deliveries) != 1
            or (deliveries[0].pane, deliveries[0].pid, deliveries[0].launched_at, deliveries[0].result)
                != (launch.pane, launch.pid, launch.at, 'delivered')
            or report is None or report.at < accepted[0].at or previous['target'] != intent['target']
            or not any(input_receipt.confirmed(seat.harness, target.record, text, launch.when) == 'delivered'
                       for text in forms)
            or previous['history'] == intent['history']
            or adapter(seat.spec.harness).history(target, prefix=previous['history']['span']) != previous['history']):
        raise Held('the canary order and its continuation are unproved')
    return order.id


def _canary_anchor(seat, state, observed):
    canary = state['canary']
    previous = canary.get('anchor', state['last'])
    if previous['destination'] == observed['origin']:
        return previous
    source = adapter(seat.spec.harness)
    target = _target(observed)
    launch = seat.launched()
    baseline = previous if 'settings' in previous else state['last']
    try:
        if (launch is not None and _identity(launch) == observed['origin']
                and launch.when > datetime.fromisoformat(previous['destination']['at'])
                and launch.resume == target.id and previous['target'] == observed['target']
                and baseline is not None and observed['settings'] == baseline['settings']
                and observed['native_selection'] == baseline['native_selection']
                and source.joined(launch, target)
                and source.history(target, prefix=previous['history']['span']) == previous['history']
                and seat.launched() == launch and seat.lookup_record() == target.record):
            return {**previous, 'destination': observed['origin']}
    except (OSError, ValueError):
        pass
    raise Held('the canary continuation is unproved; review its current release with qd release-restart-canary')


def _new_state(service, program, proof, pair, seat):
    return dict(format=1, program=program, proof=proof, pair=pair, selected={}, default=None,
                canary={'seat': seat.name, 'legs': [], 'orders': []}, preparing=None, pending=None,
                frozen=None, last=None, participants=_snapshot(service, program))


def _eligible(ship, program):
    return {name for name, spec in ship.seats.items()
            if any(spec.for_pool(pool).harness == program for pool in spec.pools)}


def _participant(service, program, name):
    if name not in service.ship.seats:
        return 'left program'
    try:
        seat = service.seat(name)
        if seat.spec.harness != program:
            return 'left program'
        return tended_sync.seat_live(seat)[0]
    except (OSError, TmuxError, shipmod.ShipError):
        return 'uncertain'


def _snapshot(service, program):
    return {name: None for name in sorted(_eligible(service.ship, program))
            if _participant(service, program, name) == 'live'}


def _observe_participants(service, state):
    # Old open waves cannot reconstruct their original membership. Preserve seats that already took part.
    if 'participants' not in state:
        state['participants'] = dict.fromkeys(_snapshot(service, state['program']) | state['selected'])
    participants = state['participants']
    intent = _held_move(state)
    for name in sorted(participants.keys() | _eligible(service.ship, state['program'])):
        if intent is not None and name == intent['seat']:
            continue
        current = _participant(service, state['program'], name)
        if name not in participants and current not in ('live', 'uncertain'):
            continue
        if name in state.get('departures', {}) and current in ('down', 'left program'):
            participants[name] = 'departed'
        else:
            participants[name] = current if current in ('down', 'left program') else None


def _close_if_complete(service, state, command):
    _observe_participants(service, state)
    candidate = state['pair']['artifacts']['candidate']
    if (len(state['canary']['orders']) != len(_LEGS)
            or any(outcome is None and not _participant_on_candidate(service, state, name, candidate)
                   for name, outcome in state['participants'].items())):
        state.pop('ready_to_close', None)
        return
    ready = state.setdefault('ready_to_close', dict(command=command, at=post.now().isoformat()))
    if _is_promoted(service.ship, state):
        state['default'] = candidate
        state['closed'] = dict(outcome='complete', command=ready['command'], at=post.now().isoformat())


def _participant_on_candidate(service, state, name, candidate):
    if state['selected'].get(name) != candidate:
        return False
    try:
        seat = service.seat(name)
        if tended_sync.seat_live(seat)[0] != 'live':
            return False
        launch = seat.launched()
        pin = _declared(service.ship, state['program'], candidate)
        if launch is None or not tended_sync.runs_pin(launch, pin):
            return False
        artifact = getattr(launch, 'release_artifact', None)
        return artifact is None or artifact == candidate
    except (OSError, TmuxError, shipmod.ShipError):
        return False


def _is_promoted(ship, state):
    program, pair = state['program'], state['pair']['artifacts']
    promoted = ship.program_pins.get(program)
    retained = ship.program_candidates.get(program)
    return (promoted is not None and _binding(promoted) == pair['candidate']
            and retained is not None and _binding(retained) == pair['stable'])


def _promotion_words(program):
    return (f'{program} release wave ready to close: promote its candidate to stable in ship.toml '
            'and retain the former stable as candidate until closure')


def _archive(ship, state):
    program = state['program']
    key = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
    name = f'{key}.json'
    previous = _read(ship.runtime, program, name, 'waves')
    if previous is None:
        with _folder(ship.runtime, program, 'waves', create=True) as folder:
            discovery.write_record(folder.path, name, state)
    elif previous != state:
        raise Held('closed release wave archive differs')
    return key


def _next_wave(service, seat, state, proof, pair, command):
    program = state['program']
    if state.get('closed') is None:
        _close_if_complete(service, state, command)  # a wave completed before closures were recorded
        _save(seat.ship, program, state)
        if state.get('closed') is None:
            if state.get('ready_to_close'):
                raise Held(_promotion_words(program))
            raise Held('the current release wave must be completed or reviewed before another pair')
    if state['closed']['outcome'] == 'complete' and state['pair']['artifacts'] == pair['artifacts']:
        raise Held(f'the completed wave {state["closed"]["command"]} already covers these artifacts')
    return {**_new_state(service, program, proof, pair, seat),
            'previous_wave': _archive(seat.ship, state)}


def _ready(state, seat, side, canary):
    legs = state['canary']['legs']
    passed = len(state['canary']['orders']) == len(_LEGS)
    if canary and state['canary']['seat'] != seat.name:
        raise Held('this wave already has its own canary')
    if not passed and (not canary or state['canary']['seat'] != seat.name or seat.session.human):
        raise Held('a crew canary must pass before the wave')
    confirming = not passed and len(legs) == len(_LEGS)
    expected = _LEGS[-1] if confirming or passed else _LEGS[len(legs)]
    if not passed and side != expected:
        raise Held('the canary must move, return, move again and prove its final turn')
    return passed, confirming


@contextmanager
def _destination_reader(seat, pin):
    original = seat.harness
    token = _DESTINATION.set((seat.ship.folder, pin.name, seat.name, _binding(pin)))
    try:
        seat.harness = seat._adapter_for(seat.spec)
        yield
    finally:
        seat.harness = original
        _DESTINATION.reset(token)


def _check_destination(seat, pin, version, target):
    """Check the exact selected bundle, version and the destination adapter's resume."""
    pin.verified()
    observed, note = seat._observe_selection(seat.spec)
    if observed != version:
        raise Held('selected executable reports a different version')
    if target is not None and seat._require_resume(expected=target) != target:
        raise Held('selected executable could not prove the same resume target')
    return observed, note


def _preflight(seat, pin, version, target):
    with _destination_reader(seat, pin):
        return _check_destination(seat, pin, version, target)


def _restart(seat, pin, version, target):
    with _destination_reader(seat, pin):
        observation = _check_destination(seat, pin, version, target)
        return seat._up(resume=target is not None, observation=observation, target=target)


def _return_scope(side, destination, observation):
    if side == 'stable':
        return dict(destination=_binding(destination), target=observation['target'], history=observation['history'])
    return None


def _continued(seat, intent, pin, version):
    target = _target(intent)
    launched = _launch(seat, pin, version)
    _preflight(seat, pin, version, target)
    source = adapter(pin.name)
    if (not launched.when > datetime.fromisoformat(intent['origin']['at'])
            or launched.resume != target.id or _settings(seat) != intent['settings']
            or seat.record() != target.record or record_owner.pinned_reader(seat, target.record) != pin.name
            or source.launch_selection(launched) != intent['native_selection']
            or not source.joined(launched, target)
            or source.history(target) != intent['history']
            or seat.launched() != launched):
        raise Held('the new launch did not prove the original conversation and settings')
    return launched


def _finish(service, seat, state, pin, version):
    intent = state['pending']
    _check_declaration(seat, state['pair'])
    if intent.get('catch_up') and not _is_promoted(seat.ship, state):
        raise Held('the promoted declaration changed during catch-up')
    launched = _continued(seat, intent, pin, version)
    if intent.get('catch_up'):
        state.setdefault('catchups', {})[seat.name] = {**intent, 'destination': _identity(launched)}
        state['pending'] = state['frozen'] = None
        _save(seat.ship, pin.name, state)
        service.log('release-catch-up', seat=seat.name, command=intent['command'], proof=state['proof'])
        return f'{seat.name} caught up its conversation on the promoted release'
    state['selected'][seat.name] = _binding(pin)
    if intent['canary']:
        if previous_order := intent.get('previous_order'):
            state['canary']['orders'].append(previous_order)
        state['canary']['legs'].append(intent['side'])
    state['last'] = {**intent, 'destination': _identity(launched)}
    if intent['canary']:
        state['canary']['anchor'] = {key: state['last'][key]
                                     for key in ('destination', 'target', 'history', 'settings', 'native_selection')}
    state['pending'] = None
    _close_if_complete(service, state, intent['command'])
    _save(seat.ship, pin.name, state)
    service.log('release-move', seat=seat.name, outcome='confirmed', direction=intent['side'], command=intent['command'])
    return f'{seat.name} continued its conversation on the {intent["side"]} release'


def _clear_intent(seat, intent):
    relaunch_intent.clear(seat.ship.runtime, seat.name, 'release move', operation=intent['command'])


def _settle_preparation(seat, program, state):
    intent = state['preparing']
    _clear_intent(seat, intent)
    state['preparing'] = None
    state['frozen'] = None
    if (state['last'] is None and not state.get('closed') and state.get('review') is None
            and state.get('previous_wave') is None):
        with _folder(seat.ship.runtime, program) as folder:
            os.unlink('rollout.json', dir_fd=folder.fd)
    else:
        _save(seat.ship, program, state)


def move(service, seat, *, side, proof, canary, after, command, catch_up=False):
    """Apply one eligible transition. Every later request observes its durable outcome."""
    if (side not in ('stable', 'candidate') or type(canary) is not bool or not isinstance(command, str)
            or (catch_up and (side != 'candidate' or canary or after is not None))):
        raise Held('release move request is incomplete')
    program = seat.spec.harness
    if program not in seat.ship.program_candidates and not catch_up:
        raise Held('the ship declares no candidate for this program')
    verb = 'release catch-up' if catch_up else 'release move'
    with _claim(seat.ship, program, activity=f'{program} {verb} {command} for {seat.name}'), ExitStack() as transition:
        state = _state(seat.ship, program)
        if catch_up:
            if (state is None or state['proof'] != proof or (state.get('closed') or {}).get('outcome') != 'complete'
                    or len(state['canary']['orders']) != len(_LEGS)):
                raise Held('the exact completed release wave was not found')
            if completed := state.get('catchups', {}).get(seat.name):
                return f'{seat.name} already completed release catch-up {completed["command"]}'
            if not _is_promoted(seat.ship, state):
                raise Held('the exact promoted pair is no longer declared')
        retry = state.get('pending') if catch_up else None
        readback = (retry is not None and retry.get('catch_up') and retry['seat'] == seat.name
                    and retry['stage'] == 'launching')
        if (not readback and state is not None
                and any(state.get(hold) is not None for hold in ('preparing', 'pending', 'frozen'))):
            raise Held('the release wave is held for review')
        wave = state if state is not None and (catch_up or not state.get('closed')) else None
        pair, stable, candidate, releases = _pair(seat, proof, wave=wave)
        if state is not None and state['proof'] == proof and state['pair'] == pair:
            if state['canary'].get('confirmed_by') == command:
                return f'{seat.name} already proved the final release canary turn'
            if state['last'] is not None and state['last']['command'] == command:
                return f'{seat.name} already completed this release move'
        if not catch_up and wave is not None and wave.get('ready_to_close'):
            _close_if_complete(service, wave, command)
            _save(seat.ship, program, wave)
            if wave.get('ready_to_close') and not wave.get('closed'):
                raise Held(_promotion_words(program))
            if wave.get('closed'):
                raise Held('the release wave has closed')
        if catch_up and pair != state['pair']:
            raise Held('the completed release pair evidence changed')
        if not catch_up and (state is None or state.get('closed') or state['proof'] != proof or state['pair'] != pair):
            if not canary or side != 'candidate' or seat.session.human:
                raise Held('start with the crew canary on the candidate')
            state = (_new_state(service, program, proof, pair, seat) if state is None
                     else _next_wave(service, seat, state, proof, pair, command))
        passed, confirming = (True, False) if catch_up else _ready(state, seat, side, canary)
        origin_side = 'candidate' if side == 'stable' or confirming else 'stable'
        origin = candidate if origin_side == 'candidate' else stable
        destination = candidate if side == 'candidate' else stable
        version = releases[side].version
        if not catch_up and selected_pin(seat.ship, program, seat.name) != origin:
            raise Held('the seat does not select the expected source release')
        transition.enter_context(seat._lifecycle(automatic=True))
        transition.enter_context(seat._transition())
        transition.enter_context(_acting(seat))
        if readback:
            _finish(service, seat, state, destination, version)
            _clear_intent(seat, retry)
            return f'{seat.name} already completed release catch-up {retry["command"]}'
        if relaunch_intent.pending(seat):
            raise Held('the seat has another relaunch intent')
        old_version = releases[origin_side].version
        source_down = catch_up and tended_sync.seat_live(seat)[0] == 'down'

        def confirm_source():
            if source_down:
                return _observe_retired(service, seat, pair, origin, destination, old_version, command)
            return _observe(service, seat, pair, origin, destination, old_version, passed, command)

        observed = confirm_source()
        previous_order = None
        if not passed and state['canary']['legs']:
            anchor = _canary_anchor(seat, state, observed)
            previous_order = _canary_turn(service, seat, observed, after, anchor)
            if anchor['destination'] != state['canary'].get('anchor', state['last'])['destination']:
                state['canary'].setdefault('replacements', []).append(dict(anchor=anchor, order=previous_order))
                state['canary']['anchor'] = anchor
                _save(seat.ship, program, state)
        if confirming:
            state['canary']['orders'].append(previous_order)
            state['canary']['confirmed_by'] = command
            _close_if_complete(service, state, command)
            _save(seat.ship, program, state)
            service.log('release-canary', seat=seat.name, outcome='confirmed', command=command, order=previous_order)
            return f'{seat.name} proved the final release canary turn'
        if passed and after is not None:
            raise Held('the release canary has already passed')
        return _apply_move(service, seat, state, observed, destination, version, side, command,
                           confirm_source, canary=canary and not passed, previous_order=previous_order, catch_up=catch_up)


def _apply_move(service, seat, state, observed, destination, version, side, command, confirm_source, *,
                canary=False, previous_order=None, catch_up=False):
    program = state['program']
    target = _target(observed)
    _preflight(seat, destination, version, target)
    seat._accept_pool()
    seat._admit_transition()
    intent = dict(**observed, seat=seat.name, side=side, command=command, stage='prepared',
                  canary=canary, previous_order=previous_order)
    if catch_up:
        intent['catch_up'] = True
    state['preparing'] = intent
    _save(seat.ship, program, state)
    stop_started = False
    try:
        with relaunch_intent.section(service, seat, KIND, resume=True, automatic=True, operation=command):
            relaunch_intent.record_destination(seat, True, target=target)
            intent['stage'] = 'retiring'
            _save(seat.ship, program, state)
            scope = _return_scope(side, destination, observed)
            if _pair(seat, state['proof'], returning=scope, wave=state)[0] != state['pair']:
                raise Held('release pair eligibility changed at the last check')
            _preflight(seat, destination, version, target)
            final = confirm_source()
            if final != observed:
                raise Held('the launch, native history or quiet observation changed at the last check')
            if not observed.get('source_down'):
                stop_started = True
                seat._relaunch_down()
            from .seat import process_alive
            if (tended_sync.seat_live(seat)[0] != 'down' or seat.launched() is not None
                    or process_alive(observed['origin']['pid'], observed['origin']['start'])):
                raise Held('the old launch did not prove retirement')
            intent['stage'] = 'stopped'
            state['preparing'], state['pending'] = None, intent
            _save(seat.ship, program, state)
            intent['stage'] = 'launching'
            _save(seat.ship, program, state)
            _restart(seat, destination, version, target)
            return _finish(service, seat, state, destination, version)
    except (OSError, ValueError, TmuxError, shipmod.ShipError) as error:
        state = _state(seat.ship, program)
        if state and state.get('preparing') is not None and (not stop_started or _origin_running(seat, intent)):
            _settle_preparation(seat, program, state)
            raise
        if state and state.get('pending') is None and state.get('preparing') is None:
            raise  # the transition already settled, for example before an error writing its log
        if state is not None:
            state['frozen'] = str(error) if isinstance(error, Held) else type(error).__name__
            _save(seat.ship, program, state)
            raise Held(f'{seat.name}: release wave held ({state["frozen"]})') from None
        raise

def _programs(ship, programs=None):
    candidates = set(getattr(ship, 'program_candidates', {}))
    known = set(release_sources.NAMES if programs is None else programs)
    if programs is not None:
        candidates.intersection_update(known)
    for program in known.intersection(release_sources.NAMES) - candidates:
        if (os.path.lexists(ship.runtime / 'program-releases' / program / 'rollout.json')
                and release_sources.rollout(program) is not None):
            candidates.add(program)  # editing the declaration does not lift an existing hold
    return candidates


def _review_words(reason):
    return isinstance(reason, str) and 0 < len(reason) <= 200 and reason.strip() and reason.isprintable()


def supersede(service, *, program, proof, reason, command):
    if (not isinstance(program, str) or program not in _programs(service.ship)
            or not isinstance(proof, str) or not LABEL.fullmatch(proof) or not _review_words(reason)):
        raise Held('a release wave, its proof and a one-line review reason are required')
    with _claim(service.ship, program):
        state = _state(service.ship, program)
        if state is None or state['proof'] != proof:
            raise Held('the reviewed release wave was not found')
        if state.get('closed', {}).get('command') == command:
            return f'{program} release wave closure was already recorded'
        if state.get('closed') or _held_move(state) or state.get('frozen') is not None:
            raise Held('the wave is already closed or has an unresolved move')
        common = state.get('default') or state['pair']['artifacts']['stable']
        _close_if_complete(service, state, command)
        if state.get('ready_to_close'):
            _save(service.ship, program, state)
            raise Held(_promotion_words(program))
        for name in sorted(state['selected']):
            if state['selected'].get(name, common) != common:
                raise Held(f'{name} still selects another release; return it to the common release before superseding')
        _declared(service.ship, program, common)
        state['closed'] = dict(outcome='superseded', command=command, reason=reason, at=post.now().isoformat())
        _save(service.ship, program, state)
        service.log('release-wave', program=program, proof=proof, outcome='superseded', command=command)
    return f'{program} release wave closed as superseded'


def _review_seat(service, program, proof, reason):
    if (not isinstance(program, str) or program not in _programs(service.ship) or not isinstance(proof, str)
            or not LABEL.fullmatch(proof) or not _review_words(reason)):
        raise Held('a release wave, its proof and a one-line review reason are required')


def depart(service, *, name, program, proof, reason, command):
    _review_seat(service, program, proof, reason)
    if not isinstance(name, str) or not shipmod.valid_name(name):
        raise Held('the participant name is invalid')
    with _claim(service.ship, program):
        state = _state(service.ship, program)
        if state is None or state['proof'] != proof:
            raise Held('the reviewed release wave was not found')
        recorded = state.get('departures', {}).get(name, {})
        if recorded.get('command') == command:
            return f'{name} release departure was already recorded'
        if state.get('closed') or _held_move(state) or state.get('frozen'):
            raise Held('the wave is already closed or held for review')
        if name == state['canary']['seat'] or name not in state.get('participants', {}):
            raise Held('the seat is not an eligible participant for departure')
        if recorded or _participant(service, program, name) not in ('down', 'left program'):
            raise Held('departure requires an unreviewed participant proved down or off the program')
        state.setdefault('departures', {})[name] = dict(command=command, reason=reason, at=post.now().isoformat())
        state['participants'][name] = 'departed'
        _close_if_complete(service, state, command)
        _save(service.ship, program, state)
    return f'{name} release departure recorded after review'


def restart_canary(service, seat, *, proof, reason, command):
    program = seat.spec.harness
    _review_seat(service, program, proof, reason)
    with _claim(seat.ship, program), seat._lifecycle(automatic=True), _acting(seat):
        state = _state(seat.ship, program)
        if state is None or state['proof'] != proof or state['canary']['seat'] != seat.name:
            raise Held('the reviewed release canary was not found')
        canary = state['canary']
        if canary.get('review', {}).get('command') == command:
            return f'{seat.name} canary restart was already recorded'
        if (state.get('closed') or _held_move(state) or state.get('frozen') or seat.session.human
                or len(canary['orders']) == len(_LEGS)):
            raise Held('the canary has passed or the wave is held for review')
        pair, stable, candidate, releases = _pair(seat, proof, wave=state)
        if pair != state['pair']:
            raise Held('the reviewed release pair changed')
        pin = selected_pin(seat.ship, program, seat.name)
        side = 'candidate' if pin == candidate else 'stable'
        if pin not in (stable, candidate):
            raise Held('the current canary release is unproved')
        observed = _observe(service, seat, pair, pin, pin, releases[side].version, False, command)
        key = hashlib.sha256(command.encode()).hexdigest() + '.json'
        receipt = dict(format=1, proof=proof, command=command, reason=reason, side=side, previous=canary,
                       launch=observed['origin'], target=observed['target'], history=observed['history'])
        existing = _read(seat.ship.runtime, program, key, 'canary-reviews')
        receipt['at'] = post.now().isoformat() if existing is None else existing.get('at')
        if not isinstance(receipt['at'], str):
            raise Held('the saved canary review time is unreadable')
        if existing is None:
            with _folder(seat.ship.runtime, program, 'canary-reviews', create=True) as folder:
                discovery.write_record(folder.path, key, receipt)
        elif existing != receipt:
            raise Held('the saved canary review differs; use a new review')
        state['canary'] = dict(seat=seat.name, legs=['candidate'] if side == 'candidate' else [], orders=[],
                               review=dict(command=command, receipt=key))
        state['canary']['anchor'] = dict(destination=observed['origin'], target=observed['target'],
                                         history=observed['history'], settings=observed['settings'],
                                         native_selection=observed['native_selection'], reviewed_at=receipt['at'])
        state.pop('ready_to_close', None)
        _save(seat.ship, program, state)
    return f'{seat.name} canary restarted on its proved {side} release'


def unfreeze(service, *, program, proof, reason, command):
    """Record the operator's review and release the wave for another ordinary observation."""
    if (not isinstance(program, str) or program not in _programs(service.ship)
            or not isinstance(proof, str) or not LABEL.fullmatch(proof)
            or not _review_words(reason)):
        raise Held('a declared release wave, its proof and a one-line review reason are required')
    with _claim(service.ship, program):
        state = _state(service.ship, program)
        if state is None or state.get('proof') != proof:
            raise Held('the reviewed release wave was not found')
        if state.get('review', {}).get('command') == command:
            return f'{program} release wave review was already recorded'
        if state.get('frozen') is None:
            raise Held('the release wave is not frozen')
        intent = _held_move(state)
        state['review'] = dict(command=command, reason=reason, previous=state['frozen'],
                               move=intent['command'] if intent else None, at=post.now().isoformat())
        state['frozen'] = None
        _save(service.ship, program, state)
        service.log('release-wave', program=program, proof=proof, outcome='unfrozen', command=command, reason=reason)
    return f'{program} release wave unfrozen after review'


def _source_for_settlement(seat, state, intent):
    program = state['program']
    side = 'candidate' if intent['side'] == 'stable' else 'stable'
    try:
        release = Release(**state['pair']['qualification'][side]['release'])
    except (KeyError, TypeError, ValueError) as error:
        raise Held('the saved source release is unreadable') from error
    pin = _declared(seat.ship, program, state['pair']['artifacts'][side])
    found = shipmod.load(seat.ship.folder)
    _declared(found, program, _binding(pin))
    if (release.program != program or release.bundle_digest != pin.sha256
            or selected_pin(seat.ship, program, seat.name) != pin or _settings(seat) != intent['settings']
            or found.seats.get(seat.name) != seat.ship.seats.get(seat.name)
            or found.pools.get(seat.pool.name) != seat.pool):
        raise Held('the proved source release or seat settings changed')
    return side, pin, release.version


def _require_settlement_history(seat, intent):
    try:
        history = adapter(seat.spec.harness).history(_target(intent))
    except ValueError:
        history = None  # the reader says the original conversation is absent or ambiguous
    if history != intent['history']:
        raise Held('the native history changed; on a proved-down seat, request release-settle with --fresh and a reason')


def _settlement_proof(seat, intent, pin, version):
    _require_settlement_history(seat, intent)
    if not _origin_running(seat, intent):
        return _continued(seat, intent, pin, version)
    launch = _launch(seat, pin, version)
    target = _target(intent)
    _preflight(seat, pin, version, target)
    source = adapter(pin.name)
    if (seat.lookup_record() != target.record or record_owner.pinned_reader(seat, target.record) != pin.name
            or source.launch_selection(launch) != intent['native_selection']
            or seat.launched() != launch):
        raise Held('the original launch no longer proves the saved conversation and settings')
    _require_settlement_history(seat, intent)
    return launch


def _retained_record(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(info.st_mode):
        return [info.st_dev, info.st_ino]
    return None


def _fresh_settlement_proof(seat, intent, pin, version):
    launch = _launch(seat, pin, version)
    _preflight(seat, pin, version, None)
    source = adapter(pin.name)
    if (launch.when <= datetime.fromisoformat(intent['settlement']['at']) or launch.resume is not None
            or _settings(seat) != intent['settings'] or source.launch_selection(launch) != intent['native_selection']):
        raise Held('the reviewed fresh launch does not prove the saved release and seat settings')
    old = _target(intent)
    record = seat.record()
    if (record is None or record == old.record or _retained_record(old.record) != intent['settlement']['retained_record']
            or record_owner.pinned_reader(seat, record) != pin.name
            or not (identifier := seat.harness.session_id(record)) or identifier == old.id):
        raise Held('the reviewed fresh launch has not proved a new owned conversation and the retained record')
    target = resume_target.Target(identifier, record)
    history = source.history(target)
    if seat.launched() != launch or seat.lookup_record() != record:
        raise Held('the reviewed fresh launch or record changed during observation')
    return launch, {'target': {'id': target.id, 'record': str(target.record)}, 'history': history}


def _record_settlement(seat, state, intent, launch, conversation=None):
    review = intent['settlement']
    name = hashlib.sha256(review['command'].encode()).hexdigest() + '.json'
    receipt = dict(format=1, proof=state['proof'], pair=state['pair'], intent=intent,
                   launch=_identity(launch) if launch is not None else None)
    if conversation is not None:
        receipt['conversation'] = conversation
    old = _read(seat.ship.runtime, state['program'], name, 'settlements')
    if old is None:
        with _folder(seat.ship.runtime, state['program'], 'settlements', create=True) as folder:
            discovery.write_record(folder.path, name, receipt)
    elif old != receipt:
        raise Held('reviewed release settlement evidence differs')


def _finish_settlement(service, seat, state, intent, pin, version):
    review = intent['settlement']
    if review.get('fresh'):
        launch, conversation = _fresh_settlement_proof(seat, intent, pin, version)
    else:
        launch, conversation = _settlement_proof(seat, intent, pin, version), None
    _record_settlement(seat, state, intent, launch, conversation)
    _clear_intent(seat, intent)
    relaunch_intent.clear(seat.ship.runtime, seat.name, 'settled release review',
                          operation=review['command'])
    state['pending'] = state['preparing'] = state['frozen'] = None
    state['last_settlement'] = review
    if state['canary']['seat'] == seat.name:
        legs = state['canary']['legs']
        state['canary']['settlement'] = dict(command=review['command'], side=review['side'], launch=_identity(launch))
        if legs and legs[-1] == review['side']:
            continued = conversation or {key: intent[key] for key in ('target', 'history')}
            state['canary']['anchor'] = dict(destination=_identity(launch), settings=intent['settings'],
                                             native_selection=intent['native_selection'], **continued)
    _close_if_complete(service, state, review['command'])
    _save(seat.ship, pin.name, state)
    service.log('release-move', seat=seat.name, outcome='settled on source', command=review['command'])
    fresh = ' with a fresh conversation' if review.get('fresh') else ''
    return f'{seat.name} release move settled on its proved {review["side"]} release{fresh}'


def settle(service, seat, *, proof, move, side, reason, command, fresh=False):
    """A reviewed seat can continue on its already selected release through normal start."""
    from . import program_holds
    from .seat import process_alive

    program = seat.spec.harness
    if (program not in _programs(seat.ship, (program,)) or not isinstance(proof, str) or not LABEL.fullmatch(proof)
            or not isinstance(move, str) or not move or side not in ('stable', 'candidate') or not _review_words(reason)
            or type(fresh) is not bool):
        raise Held('a seat, wave proof, move request, source side and one-line review reason are required')
    with _claim(seat.ship, program), seat._lifecycle(automatic=True), seat._transition(), _acting(seat):
        state = _state(seat.ship, program)
        if state is None or state['proof'] != proof:
            raise Held('the reviewed release wave was not found')
        if state.get('last_settlement', {}).get('command') == command:
            return f'{seat.name} release settlement was already recorded'
        intent = _held_move(state)
        if intent is None or (intent['seat'], intent['command']) != (seat.name, move):
            raise Held('the reviewed release move was not found')
        origin, pin, version = _source_for_settlement(seat, state, intent)
        if side != origin:
            raise Held(f'the seat can only settle on its previously proved {origin} release')
        live, why = tended_sync.seat_live(seat)
        previous = intent.get('settlement')
        retained = None
        if live == 'live':
            if previous:
                return _finish_settlement(service, seat, state, intent, pin, version)
            if fresh:
                raise Held('fresh release settlement requires the seat to be proved down')
            _settlement_proof(seat, intent, pin, version)
        elif live != 'down' or process_alive(intent['origin']['pid'], intent['origin']['start']):
            raise Held(why or 'the previous launch has not proved retirement')
        else:
            resting_failover.require_clear(seat)
            if reason_held := relaunch_intent.held(seat) or program_holds.policy(seat).blocked(seat.name, program):
                raise Held(reason_held)
            if seat._walled_now():
                raise Held('the saved pool is spent')
            if fresh:
                old = _target(intent).record
                retained = _retained_record(old)
                if retained is None or record_owner.pinned_reader(seat, old) != program:
                    raise Held('fresh release settlement requires the retained original record')
            else:
                _require_settlement_history(seat, intent)
            _preflight(seat, pin, version, None if fresh else _target(intent))
            seat._accept_pool()
            seat._admit_transition()
        if previous:
            if previous['command'] == command:
                raise Held('this review already recorded a start; review again to request another')
            _record_settlement(seat, state, intent, None)
        intent['settlement'] = dict(command=command, move=move, side=side, reason=reason, at=post.now().isoformat())
        if fresh:
            intent['settlement']['fresh'] = True
            intent['settlement']['retained_record'] = retained
        _save(seat.ship, program, state)
        if live == 'down':
            _clear_intent(seat, intent)
            if previous:
                relaunch_intent.clear(seat.ship.runtime, seat.name, 'superseded release review',
                                      operation=previous['command'])
            target = None if fresh else _target(intent)
            with relaunch_intent.section(service, seat, KIND, resume=not fresh, automatic=True, operation=command):
                relaunch_intent.record_destination(seat, not fresh, target=target)
                _restart(seat, pin, version, target)
                return _finish_settlement(service, seat, state, intent, pin, version)
        return _finish_settlement(service, seat, state, intent, pin, version)


def recover(service):
    """Resolve interrupted release intents from their exact saved scope."""
    for program in _programs(service.ship):
        try:
            # This exclusive claim ends before the next program’s step.
            before = _state(service.ship, program)
            if before is None or (before.get('closed') and not _held_move(before)):
                continue
            with _claim(service.ship, program):
                state = _state(service.ship, program)
                if state is None or (state.get('closed') and not _held_move(state)):
                    continue
                _require_pair_declaration(service.ship, state)
                intent = state.get('preparing') or state.get('pending')
                participants = dict(state.get('participants', {}))
                if intent is None:
                    ready = state.get('ready_to_close')
                    if state.get('frozen') is None:
                        _close_if_complete(service, state, 'observed-participant-departure')
                    else:
                        _observe_participants(service, state)
                    if state.get('closed') or state.get('ready_to_close') != ready or participants != state['participants']:
                        _save(service.ship, program, state)
                    continue
                if not state.get('closed'):
                    _observe_participants(service, state)
                if participants != state['participants']:
                    _save(service.ship, program, state)
                seat = service.seat(intent['seat'])
                with seat._lifecycle(automatic=True), seat._transition(), _acting(seat):
                    if intent.get('settlement') is not None:
                        _, pin, version = _source_for_settlement(seat, state, intent)
                        _finish_settlement(service, seat, state, intent, pin, version)
                        continue  # a reviewed start is observed only, never started again here
                    if (state.get('preparing') and (_origin_running(seat, intent)
                            or intent.get('source_down') and seat.launched() is None
                            and tended_sync.seat_live(seat)[0] == 'down')):
                        _settle_preparation(seat, program, state)
                        service.log('release-move', seat=seat.name, outcome='nothing ended', command=intent['command'])
                        continue
                    review = state.get('review')
                    if (state.get('frozen') is not None
                            or review is not None and review.get('move', intent['command']) == intent['command']):
                        continue
                    try:
                        if state.get('preparing') is not None:
                            raise Held('interrupted before retirement was proved')
                        side = intent['side']
                        destination = _declared(seat.ship, program, state['pair']['artifacts'][side])
                        scope = _return_scope(side, destination, intent)
                        pair, _, _, releases = _pair(seat, state['proof'], returning=scope, wave=state)
                        if intent.get('catch_up') and not _is_promoted(seat.ship, state):
                            raise Held('the promoted declaration changed during catch-up')
                        if pair != state['pair'] or _settings(seat) != intent['settings']:
                            raise Held('the saved release or pool selection changed')
                        if intent['stage'] == 'stopped':
                            _check_declaration(seat, pair)
                            from .seat import process_alive
                            if (process_alive(intent['origin']['pid'], intent['origin']['start'])
                                    or seat.launched() is not None or tended_sync.seat_live(seat)[0] != 'down'
                                    or relaunch_intent.held(seat) or seat._walled_now()
                                    or adapter(program).history(_target(intent)) != intent['history']):
                                raise Held('retired launch or owned history is unproved')
                            if intent.get('source_down'):
                                origin = _declared(seat.ship, program, pair['artifacts']['stable'])
                                checked = _observe_retired(service, seat, pair, origin, destination,
                                                           releases['stable'].version, intent['command'])
                                if any(intent[key] != value for key, value in checked.items()):
                                    raise Held('the retired launch, history or quiet evidence changed')
                            seat._admit_transition()
                            intent['stage'] = 'launching'
                            _save(seat.ship, program, state)
                            _restart(seat, destination, releases[side].version, _target(intent))
                        _finish(service, seat, state, destination, releases[side].version)
                    except (OSError, ValueError, TmuxError, shipmod.ShipError) as error:
                        current = _state(service.ship, program)
                        if current and (current.get('pending') or current.get('preparing')):
                            current['frozen'] = str(error) if isinstance(error, Held) else type(error).__name__
                            _save(service.ship, program, current)
                    else:
                        _clear_intent(seat, intent)
        except (OSError, ValueError, KeyError, TypeError, TmuxError, shipmod.ShipError):
            continue  # a damaged or busy scope grants no transition


def status(ship, *, seat_holds=None, details=None, seat_programs=None, seats=()):
    rows = []
    for program in _programs(ship):
        try:
            state = _state(ship, program)
        except (OSError, shipmod.ShipError):
            rows.append(f'{program} release wave held (state unreadable)')
            continue
        if state is None:
            continue
        intent = _held_move(state)
        for seat in seats:
            if (seat.spec.harness != program or seat.spec.role == 'hand'
                    or intent is not None and intent['seat'] == seat.name):
                continue
            try:
                words = resume_hold(seat, seat.lookup_record(), state=state)
            except (OSError, ValueError, shipmod.ShipError):
                words = None  # the normal seat or declaration reading reports its own refusal
            if words:
                if seat_holds is not None:
                    seat_holds.setdefault(seat.name, words)
                else:
                    rows.append(f'{seat.name}: {words}')
        if state.get('closed') and intent is None:
            continue
        try:
            _require_pair_declaration(ship, state)
        except MissingDeclaration:
            words = _missing_words(program)
            rows.append(words)
            names = (_eligible(ship, program) if seat_programs is None else
                     {name for name, selected in seat_programs.items() if selected == program})
            if intent is not None:
                names.add(intent['seat'])
            for name in sorted(names):
                if seat_holds is None:
                    rows.append(f'{name}: {words}')
                else:
                    seat_holds[name] = words
        if intent is not None:
            name = intent['seat']
            phase = _move_status(ship, state)
            if details is not None:
                details.append(f'{name}: release move {intent["command"]} {phase} on wave {state["proof"]}')
            if phase == 'in flight':
                continue
            words = _hold_words(intent)
            if seat_holds is not None:
                seat_holds.setdefault(name, words)
            else:
                rows.append(f'{name}: {words}')
        elif state and state.get('frozen'):
            rows.append(f'{program} release wave held ({state["frozen"]})')
        elif state.get('ready_to_close'):
            rows.append(_promotion_words(program))
        elif state and not state.get('closed') and len(state['canary']['legs']) == len(_LEGS) > len(state['canary']['orders']):
            rows.append(f'{program} release canary awaiting its final delivered and answered order')
    return rows
