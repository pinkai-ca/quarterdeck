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
import time
from types import SimpleNamespace

from . import durable, idle, input_receipt, ledger, person_quiet, post, record_owner, relaunch_intent
from . import release_discovery as discovery
from . import resting_failover, ship as shipmod, ship_locks, tended_sync
from .harness import release_sources, resume_target
from .release_qualification import LABEL, Release, SHA256, route_scope
from .tmux import TmuxError


KIND = relaunch_intent.PROGRAM_RELEASE
LIMIT = 256 * 1024
RETIRED_RELEASE = "retired-release.json"
_LEGS = ('candidate', 'stable', 'candidate')
_DIRECTIONS = {
    'stable-to-candidate': ('stable', 'candidate'),
    'candidate-to-stable': ('candidate', 'stable'),
}
EXEC_SECONDS = 30.0  # the bound for a launched pane to exec its program after its start gate's 'go'
EXEC_POLL = 0.02  # between two readings of a just-started process's executable
_IN_HAND = ContextVar('release_move_in_hand', default=None)
_DESTINATION = ContextVar('release_move_destination', default=None)


class Held(shipmod.ShipError):
    pass


class MissingDeclaration(Held):
    pass


class FreshRouteHeld(Held):
    pass


def adapter(program):
    result = release_sources.rollout(program)
    if result is None:
        raise Held('the program has no release move contract')
    return result


def _manual_only(program):
    return getattr(release_sources.rollout(program), 'MANUAL_ONLY', False)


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
    fresh_routes = data.get('fresh_routes', {})
    if (not isinstance(fresh_routes, dict)
            or any(not isinstance(pools, dict) or not all(isinstance(route, dict) for route in pools.values())
                   for pools in fresh_routes.values())):
        raise Held('release wave fresh route evidence is unreadable')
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


def selected_pin(ship, program, seat, *, fresh_route=None):
    """Resolve independent starts from the seat's last proved choice."""
    active = _DESTINATION.get()
    if active is not None and active[:3] == (ship.folder, program, seat):
        return _declared(ship, program, active[3])
    if getattr(ship, 'compaction_trial', None) is not None:
        from .harness.claude_worker_compaction_trial import pin_for_seat
        if (trial_pin := pin_for_seat(ship, program, seat)) is not None:
            return trial_pin
    if program not in _programs(ship, (program,)):
        return ship.program_pins.get(program)
    state = _state(ship, program)
    route = fresh_route() if state is not None and fresh_route is not None else None
    return _wave_pin(ship, program, seat, state, fresh_route=route)


def _wave_pin(ship, program, seat, state, *, fresh_route=None):
    if state is None or state.get('closed'):
        declared = ship.program_pins.get(program)
        if state is None or fresh_route is None or state['closed'].get('outcome') != 'complete':
            return declared
        spec, pool = fresh_route
        if why := _promoted_route_hold(ship, state, spec, pool):
            raise FreshRouteHeld(why)
        return declared
    if _manual_only(program):
        reference = state['selected'].get(seat)
        if seat not in state['selected']:
            return ship.program_pins.get(program)
        if reference != state['pair']['artifacts']['candidate']:
            raise Held('the saved manual release selection is unreadable')
        return _declared(ship, program, reference)
    _require_pair_declaration(ship, state)
    if fresh_route is not None:
        spec, pool = fresh_route
        side = 'candidate' if _canary_passed(state) and _fresh_route_hold(ship, state, spec, pool) is None else 'stable'
        return _declared(ship, program, state['pair']['artifacts'][side])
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


def launch_held(seat, *, alarm=False, destination=None, pool=None):
    """Why this launch is held, or None.

    ``destination`` is the fresh start this act already selected. With it, only that program is read, and the
    open wave is resolved on that destination and pool. Without it, the seat's own program and every pool it
    declares are read, as before.
    """
    if _IN_HAND.get() is seat:
        return None
    if not hasattr(getattr(seat, 'ship', None), 'artifact'):
        return None
    if destination is not None:
        programs = {destination.harness}
        open_program = destination.harness
    else:
        declaration = seat.ship.seats.get(seat.name)
        programs = {seat.spec.harness}
        if declaration is not None:
            programs.update(declaration.for_pool(name).harness for name in declaration.pools)
        open_program = seat.spec.harness
    for program in _programs(seat.ship, programs):
        state = _state(seat.ship, program)
        if state is None:
            continue
        if program == open_program and not state.get('closed'):
            try:
                if destination is not None:
                    chosen = pool or seat.pool
                    selected_pin(seat.ship, program, seat.name,
                                 fresh_route=lambda chosen=chosen: (destination, chosen))
                else:
                    selected_pin(seat.ship, program, seat.name)
            except MissingDeclaration:
                return _missing_words(program)
            except FreshRouteHeld as error:
                if destination is None:
                    raise
                return str(error)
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


def require_launch(seat, *, destination=None, pool=None):
    """Refuse a knowable release hold before a launch.

    Default callers stay on the seat's own program. A fresh start passes the destination it selected, and
    only that program is held against.
    """
    if reason := launch_held(seat, destination=destination, pool=pool):
        raise Held(f'{seat.name}: {reason}')


def fresh_start_hold(seat, *, state=None):
    if not hasattr(getattr(seat, 'ship', None), 'artifact') or not _fresh_only(seat):
        return None
    try:
        if state is None:
            selected_pin(seat.ship, seat.spec.harness, seat.name, fresh_route=lambda: (seat.spec, seat.pool))
        else:
            _wave_pin(seat.ship, seat.spec.harness, seat.name, state, fresh_route=(seat.spec, seat.pool))
    except FreshRouteHeld as error:
        return str(error)
    except Held:
        pass  # other release holds already have their own status and alarm
    return None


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
    if release_sources.rollout(program) is not None and os.path.lexists(_catch_up_record_hold(seat, record)):
        return f'{program} release resume needs a human: that conversation belongs to an unproved catch-up launch'
    if state is None:
        if program not in _programs(seat.ship, (program,)):
            return None
        state = _state(seat.ship, program)
    if state is None:
        return None
    intent = _held_move(state)
    if intent is not None and intent.get('catch_up') and intent['seat'] == seat.name and _target(intent).record == record:
        command = shlex.join(('qd', 'release-settle', seat.name, state['proof'], intent['command'], 'stable'))
        return f'{program} release resume needs a human: catch-up unproved; review with {command} REASON'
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
    completed = _read(seat.ship.runtime, program, 'receipt.json', 'witnesses', name, digest=digest)
    if completed is None:
        raise Held('retained native evidence is missing (receipt.json)')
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

    if completed.get('witness') != name or completed.get('scope') != scope:
        raise Held('retained native evidence differs from the declared pair, contract or route (receipt.json)')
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


def _pair(seat, proof, *, returning=None, wave=None, check_bytes=True):
    if not isinstance(proof, str) or not LABEL.fullmatch(proof):
        raise Held('release pair proof name is invalid')
    program = seat.spec.harness
    data = _read(seat.ship.runtime, program, f'{proof}.json', 'pairs')
    if data is None or data.get('program') != program:
        raise Held('native move and return proof is missing')
    try:
        if wave is not None and data == wave['pair']:
            stable = _declared(seat.ship, program, data['artifacts']['stable'])
            candidate = _declared(seat.ship, program, data['artifacts']['candidate'])
        else:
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
        if release.bundle_digest != data['artifacts'][side].get('sha256'):
            raise Held(f'{side} ordinary qualification differs from its release artifact')
        campaign = receipts[side].get('campaign')
        if check_bytes:
            receipt = source.admitted(seat, pin, release, campaign)
        else:
            pin.check_entry()
            receipt = source.retained_qualification(seat, release, campaign)
        if not receipt:
            raise Held(f'{side} ordinary qualification is unproved for this route')
    _witness(seat, source, data, releases, returning=returning)
    return data, stable, candidate, releases


def _launch(seat, pin, version):
    from .seat import process_start

    # Only the launch this move's own _restart just started may still be on its way to its program's exec, and only
    # for its one destination proof: the mark is taken first, so no later check on this seat waits again.
    started, seat._release_started = getattr(seat, '_release_started', None), None
    launch = seat.launched()
    if launch is None:
        raise Held('launch identity unavailable')
    _require_launch_fields(seat, launch, pin, version)
    fresh = started is not None and started == _identity(launch)
    exact = executed(launch, pin, seat=seat, wait=fresh)
    if exact is not True:
        raise Held(f'launched executable identity is unproved ({exact})')
    _require_launch_fields(seat, launch, pin, version)  # the pane and the launch again, after any wait
    if process_start(launch.pid) != launch.start or seat.launched() != launch:
        raise Held('launched executable identity is unproved (its process or launch changed while it was read)')
    return launch


def _require_launch_fields(seat, launch, pin, version):
    from .seat import process_start

    pane = seat._lifecycle_pane(launch)
    if (pane is None or pane.dead or pane.in_mode or not launch.start
            or (pane.id, pane.pid) != (launch.pane, launch.pid)
            or process_start(launch.pid) != launch.start
            or launch.harness != pin.name or launch.pool != seat.pool.name or launch.version != version
            or not tended_sync.runs_pin(launch, pin)):
        raise Held('pane, process or launched release differs from its proof')


def _file_identity(path):
    """A file's device and inode, following links (a process's /proc/<pid>/exe among them); None where unreadable."""
    try:
        info = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return info.st_dev, info.st_ino


DISPLAY = 160  # the longest executable path a refusal shows, middle elided


def recorded_stages(seat, launch):
    """The identities of this launch's own recorded route (launch_stages), or None where it has none: never a guess
    from the reader's own PATH or interpreter."""
    from . import launch_stages
    found = launch_stages.load(seat, launch) if seat is not None and launch is not None else None
    return frozenset(found) if found is not None else None


def launch_stage(pid, expected=None, stages=None):
    """One reading of that process's executable, classified: 'pin' (the expected identity), 'stage' (one of the given
    launch stages), 'other', or None where it cannot be read (it ended, or it is not this user's). No stages given is
    no stage at all."""
    seen = _file_identity(f'/proc/{pid}/exe')
    if seen is None:
        return None
    if expected is not None and seen == expected:
        return 'pin'
    return 'stage' if seen in (stages or ()) else 'other'


def _shown(path):
    text = ''.join(c if c.isprintable() and c != '\\' else repr(c)[1:-1] for c in path)
    return text if len(text) <= DISPLAY else f'{text[:DISPLAY // 2 - 1]}…{text[-(DISPLAY // 2 - 1):]}'


def _other_path(pid, seen):
    """The refused executable's path as /proc reads it, bounded for display; None where the process moved between the
    identity and the path (a transition, read again), 'an unreadable path' where it cannot be read."""
    try:
        path = os.readlink(f'/proc/{pid}/exe')
    except OSError:
        return 'an unreadable path'
    if _file_identity(f'/proc/{pid}/exe') != seen:
        return None
    return _shown(path)


def executed(launch, pin, *, seat=None, wait=False):
    """True once the launched process is seen to run the pin's executable; otherwise the reason it is unproved.

    A pane's program starts behind its launch stages on the same pid and start (the shell, the start gate, env, a key
    launcher), each an exec; only the pin is ever proved. A reading of the pin needs nothing more, so a launch from
    before stage records still proves. Any other reading is judged against the launch's own recorded route alone: with
    none, nothing is waited for. With ``wait`` (a launch just started by this move) a recorded stage is waited out,
    within EXEC_SECONDS and a bound in readings, while the process and, with a seat, its launch on file stay the same.
    Anything else is refused at once, with the path it runs. A wait ends with the identity checked again and the pin
    proved by samefile; nothing it did not see is proved."""
    from .seat import process_start

    expected = _file_identity(pin.path)
    if expected is None:
        return 'the pin cannot be read'
    deadline = time.monotonic() + EXEC_SECONDS
    readings = int(EXEC_SECONDS / EXEC_POLL) + 2  # a bound in readings too, however late each one is scheduled
    stages, loaded = None, False
    waited = False
    while True:
        readings -= 1
        seen = _file_identity(f'/proc/{launch.pid}/exe')
        if seen is None:
            return 'its executable cannot be read'
        if seen == expected:
            break
        if not loaded:
            stages, loaded = recorded_stages(seat, launch), True
        if stages is None:
            shown = _other_path(launch.pid, seen)
            return ('its launch stages are unrecorded, so nothing it runs before its program can be waited for'
                    + (f': {shown}' if shown is not None else ''))
        moved = False
        if seen not in stages:
            shown = _other_path(launch.pid, seen)
            if shown is not None:
                return f'it runs another executable than the pin: {shown}'
            moved = True  # it changed between the identity and the path: a transition, read again
        if not wait:
            return ('its executable changed while it was read' if moved
                    else 'it still runs a launch stage, not its program')
        if process_start(launch.pid) != launch.start or seat is not None and seat.launched() != launch:
            return 'its process or launch changed before its program started'
        if time.monotonic() >= deadline or readings <= 0:
            return f'its program did not start within {EXEC_SECONDS:g} s'
        waited = True
        time.sleep(EXEC_POLL)
    if waited and (process_start(launch.pid) != launch.start or seat is not None and seat.launched() != launch):
        return 'its process or launch changed while its program started'
    try:
        if not os.path.samefile(f'/proc/{launch.pid}/exe', pin.path):
            seen = _file_identity(f'/proc/{launch.pid}/exe')
            shown = _other_path(launch.pid, seen) if seen is not None else None
            return 'it runs another executable than the pin' + (f': {shown}' if shown is not None else '')
    except OSError:
        return 'its executable cannot be read'
    return True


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
                and (_manual_only(program)
                     or pair['artifacts'] != {'stable': _binding(candidate), 'candidate': _binding(stable)}))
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
    if _manual_only(origin.name) and native_selection != {'model': seat.spec.model, 'effort': seat.spec.effort}:
        raise Held('the running model or effort differs from the seat declaration')
    history = source.history(target)
    if _manual_only(origin.name) and not source.opened_record(launched, target):
        raise Held('the source process has no proved writer for the owned rollout')
    if seat.launched() != launched or seat.lookup_record() != target.record:
        raise Held('the launch or record changed while it was read')
    return dict(origin=_identity(launched), target={'id': target.id, 'record': str(target.record)},
                history=history, person_at=person_at, settings=_settings(seat), native_selection=native_selection)


def remember_retired(seat, launch):
    """Keep an exact managed launch and its final joined native history before retirement removes it."""
    from . import provenance
    from .seat import process_alive

    artifact = getattr(launch, 'release_artifact', None)
    if (artifact is None or _manual_only(launch.harness) or not launch.start or launch.harness != seat.spec.harness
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
                frozen=None, last=None, participants={} if _manual_only(program) else _snapshot(service, program))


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


def _fresh_only(seat):
    decision = getattr(seat, 'fresh_only_reason', None)
    return decision is not None and decision() is not None


def _wave_members(ship, program, resolve):
    members = {}
    for name in sorted(_eligible(ship, program)):
        try:
            seat = resolve(name)
            live = tended_sync.seat_live(seat)[0] if seat.spec.harness == program else 'left program'
        except (OSError, KeyError, TmuxError, shipmod.ShipError):
            seat, live = None, 'uncertain'
        members[name] = (seat, live)
    return members


def _snapshot(service, program):
    return {name: None for name, (seat, live) in _wave_members(service.ship, program, service.seat).items()
            if live == 'live' and not _fresh_only(seat)}


def _observe_participants(service, state, members=None):
    if members is None:
        members = _wave_members(service.ship, state['program'], service.seat)
    participants = state.setdefault('participants', dict.fromkeys(state['selected']))
    intent = _held_move(state)
    for name in sorted(participants.keys() | members.keys()):
        if intent is not None and name == intent['seat']:
            continue
        seat, current = members.get(name, (None, 'left program'))
        if _fresh_only(seat):
            participants.pop(name, None)
            continue
        if name not in participants and current not in ('live', 'uncertain'):
            continue
        if name in state.get('departures', {}) and current in ('down', 'left program'):
            participants[name] = 'departed'
        else:
            participants[name] = current if current in ('down', 'left program') else None


def _canary_passed(state):
    return len(state['canary']['orders']) == len(_LEGS)


def _launch_on(launch, pin):
    if launch is None or not tended_sync.runs_pin(launch, pin):
        return False
    artifact = getattr(launch, 'release_artifact', None)
    return artifact is None or artifact == _binding(pin)


def _fresh_idle(seat, launch, store, attempts):
    from . import hand_door, launch_opening, pending, pr_screen
    from .door import Door

    if (pr_screen.held(seat.ship.runtime, seat.name) or pending.active(seat)
            or getattr(seat.harness, 'requires_deferred_opening', False) and launch_opening.hold(seat)):
        return False
    order = hand_door.order_in_hand(store, seat.name)
    if order is not None and hand_door.order_given(store, attempts, order, launch.at):
        return False
    record = seat.lookup_record()
    if record is None:
        joined = seat.join(publish=False)
        if joined.record is not None or joined.reason != 'no record yet':
            return False
    elif idle.check(seat.harness.state(record), seat=seat) is not None:
        return False
    return idle.at_rest(Door(seat).screen()) and seat.launched() == launch


def _route_review(state, pool):
    proof = json.dumps(state['pair'], sort_keys=True).encode()
    return dict(proof=state['proof'], pair=hashlib.sha256(proof).hexdigest(), closed=state['closed'],
                route=route_scope(pool))


def _route_review_file(review):
    return hashlib.sha256(json.dumps(review, sort_keys=True).encode()).hexdigest() + '.json'


def _approved_route(scope, state):
    """Read an approval already earned for this wave's exact promoted artifact and route."""
    if state.get('fresh_routes', {}).get(scope.name, {}).get(scope.pool.name) == _fresh_route_key(scope.pool):
        return True
    review = _route_review(state, scope.pool)
    record = _read(scope.ship.runtime, state['program'], _route_review_file(review), 'fresh-qualification')
    if record is None:
        return False
    release = Release(**record['release'])
    if (record['review'] != review or release.program != state['program']
            or release.bundle_digest != state['pair']['artifacts']['candidate']['sha256']):
        raise Held('the saved route approval differs from the promoted artifact or pool route')
    return True


def _promoted_route_hold(ship, state, spec, pool):
    """Observe a closed wave's approval independently of the current qualification contracts."""
    lead = f'promoted release is unproved on pool {pool.name}'
    pin = ship.program_pins.get(state['program'])
    if pin is None or _binding(pin) != state['pair']['artifacts']['candidate']:
        return f'{lead}; restore the exact promoted artifact as the declared stable pin'
    declared = ship.seats.get(spec.name)
    if (declared is None or pool.name not in declared.pools or declared.for_pool(pool.name).harness != state['program']
            or pool.name not in ship.pools or _fresh_route_key(ship.pools[pool.name]) != _fresh_route_key(pool)):
        return f'{lead}; restore its declared pool route or select a currently declared pool'
    scope = SimpleNamespace(ship=ship, name=spec.name, spec=spec, pool=pool)
    try:
        approved = _approved_route(scope, state)
        why = 'the exact route has no saved approval'
    except (OSError, ValueError, KeyError, TypeError, shipmod.ShipError):
        approved = False
        why = 'the saved approval is unreadable or differs'
    if approved:
        try:
            pin.check_entry()
        except (OSError, shipmod.ProgramPinError):
            return f'{lead}; restore the declared promoted executable'
        return None
    command = shlex.join(('qd', 'release-qualify-route', spec.name, pool.name, state['proof']))
    return f'{lead}; {why}; run {command}'


def qualify_route(seat, pool_name, proof):
    """Explicitly qualify a fresh-only seat's named route on the exact completed wave."""
    if not _fresh_only(seat):
        raise Held('only a fresh-only seat can qualify a fresh route; use the wave move or catch-up for a resume')
    ship = seat.ship
    declaration = ship.seat(seat.name)
    spec = declaration.for_pool(pool_name) if pool_name in declaration.pools else None
    if spec is None or spec.harness != seat.spec.harness:
        raise Held('the exact pool is not declared for this seat and program; choose a declared pool for it')
    pool, program = ship.pool(pool_name), spec.harness
    state = _state(ship, program)
    pin = ship.program_pins.get(program)
    if state is None or (state.get('closed') or {}).get('outcome') != 'complete':
        raise Held('the exact completed wave is required; finish the recorded promotion before qualifying its route')
    if state['proof'] != proof:
        raise Held(f"the exact completed wave is {state['proof']}; repeat the command with that proof name")
    if pin is None or _binding(pin) != state['pair']['artifacts']['candidate']:
        raise Held('the exact promoted artifact is required; restore it as the declared stable pin')
    scope = SimpleNamespace(ship=ship, name=spec.name, spec=spec, pool=pool)
    try:
        already = _approved_route(scope, state)
    except (OSError, ValueError, KeyError, TypeError, shipmod.ShipError):
        already = False  # a damaged approval can be recorded again from a successful fixed qualification
    if already:
        try:
            pin.check_entry()
        except (OSError, shipmod.ProgramPinError) as error:
            raise Held(f'{seat.name}: pool {pool.name} is approved on {proof}; restore the declared promoted executable') from error
        return f'{seat.name}: pool {pool.name} already qualified on {proof}; use it at the next fresh start'
    try:
        release, result = adapter(program).qualify_route(scope, pin, 'fresh-route')
    except (OSError, ValueError, shipmod.ShipError) as error:
        raise Held(f'{seat.name}: qualification on pool {pool.name} refused: {error}; '
                   'restore the exact publisher-verified artifact and a route supported by the fixed driver') from error
    if result != 'passed':
        detail = {
            'busy': 'is in progress; repeat this command after the current qualification claim finishes',
            'held': 'is held; its one attempt did not pass; use an approved pool or wait for a changed qualification scope',
            'unresolved': 'has an unresolved attempt; this artifact, contract and pool route cannot be retried; '
                          'use an approved pool or qualify a changed scope after review',
        }[result]
        return f'{seat.name}: qualification on pool {pool.name} {detail}'
    review = _route_review(state, pool)
    try:
        with _claim(ship, program):
            current = shipmod.load(ship.folder)
            wave = _state(current, program)
            current_pool = current.pools.get(pool.name)
            current_seat = current.seats.get(seat.name)
            if (wave is None or (wave.get('closed') or {}).get('outcome') != 'complete'
                    or current_pool is None or _route_review(wave, current_pool) != review
                    or current.program_pins.get(program) != pin or current_seat is None
                    or pool.name not in current_seat.pools or current_seat.for_pool(pool.name).harness != program):
                raise Held('the promoted wave, artifact or declared route changed during qualification; '
                           'use the current declaration and proof shown in status')
            scope.ship, scope.pool = current, current_pool
            if (release.program != program or release.bundle_digest != pin.sha256
                    or not adapter(program).qualified_route(scope, release, 'fresh-route')):
                raise Held('the exact promoted route qualification is unproved; '
                           'check the saved fixed qualification and current contract before requesting approval again')
            with _folder(ship.runtime, program, 'fresh-qualification', create=True) as folder:
                discovery.write_record(folder.path, _route_review_file(review), dict(
                    format=1, review=review, release=asdict(release), seat=seat.name, at=post.now().isoformat()))
    except ship_locks.Busy:
        return (f'{seat.name}: qualification on pool {pool.name} passed; repeat this command after the current '
                'release wave claim finishes to record approval')
    return f'{seat.name}: qualified pool {pool.name} on {proof}; use it at the next fresh start'


def _fresh_route_hold(ship, state, spec, pool):
    """Before closure, use the same fixed receipts and native route witness as a move."""
    scope = SimpleNamespace(ship=ship, name=spec.name, spec=spec, pool=pool)
    try:
        pair, _, _, _ = _pair(scope, state['proof'], wave=state, check_bytes=False)
        if pair != state['pair']:
            raise Held('the retained wave proof changed')
    except (OSError, ValueError, KeyError, TypeError, shipmod.ShipError) as error:
        return str(error)
    return None


def _fresh_route_key(pool):
    from .provenance import provider_route

    return dict(provider_route=provider_route(pool), kind=pool.kind, paid_by_key=pool.paid_by_key)


def _fresh_pools(ship, state, seat):
    declaration = ship.seats.get(seat.name, seat.spec)
    for name in declaration.pools:
        spec = declaration.for_pool(name)
        if spec.harness == state['program']:
            yield spec, ship.pool(name)


def _fresh_routes(ship, state, seat):
    routes = {}
    for spec, pool in _fresh_pools(ship, state, seat):
        if why := _fresh_route_hold(ship, state, spec, pool):
            return {}, f'prove its candidate release on pool {pool.name} ({why})'
        routes[pool.name] = _fresh_route_key(pool)
    return routes, None


def _wave_blockers(ship, state, members, store, attempts, *, routes=None):
    program = state['program']
    candidate = state['pair']['artifacts']['candidate']
    pin = _declared(ship, program, candidate)
    canary = state['canary']['seat']
    passed = _canary_passed(state)
    blockers = {} if passed else {canary: 'complete the release canary and prove its final order'}
    for name, (seat, live) in members.items():
        fresh_only = _fresh_only(seat)
        if fresh_only and passed:
            covered, why = _fresh_routes(ship, state, seat)
            if why:
                blockers[name] = why
                continue
            if routes is not None:
                routes[name] = covered
        if live in ('down', 'left program'):
            continue
        if live != 'live':
            blockers[name] = 'prove whether its program is running'
            continue
        try:
            launch = seat.launched()
            if fresh_only:
                if not _launch_on(launch, pin):
                    if not passed:
                        blockers[name] = 'wait for the canary before its next fresh start'
                    elif launch is None or not _fresh_idle(seat, launch, store, attempts):
                        reason = seat.fresh_only_reason()
                        blockers[name] = (f'finish work on the former release and prove it idle for '
                                          f'its next fresh start ({reason})')
            elif (state['selected'].get(name) != candidate or not _launch_on(launch, pin)) and name not in blockers:
                blockers[name] = 'move its conversation to the candidate' if passed else 'wait for the canary, then move to the candidate'
        except (OSError, ValueError, TmuxError, shipmod.ShipError):
            blockers[name] = 'prove its launch and work state'
    return blockers


def _close_if_complete(service, state, command):
    if _manual_only(state['program']):
        return
    members = _wave_members(service.ship, state['program'], service.seat)
    _observe_participants(service, state, members)
    routes = {}
    try:
        blocked = not _canary_passed(state) or bool(
            _wave_blockers(service.ship, state, members, service.store, service.attempts, routes=routes))
    except MissingDeclaration:
        blocked = True
    if blocked:
        state.pop('ready_to_close', None)
        return
    ready = state.setdefault('ready_to_close', dict(command=command, at=post.now().isoformat()))
    if _is_promoted(service.ship, state):
        state['fresh_routes'] = routes
        state['default'] = state['pair']['artifacts']['candidate']
        state['closed'] = dict(outcome='complete', command=ready['command'], at=post.now().isoformat())


def fresh_candidate_order(seat, store, attempts):
    """An order waiting for a candidate fresh start rather than the old hand's door."""
    from . import hand_door

    if (seat.spec.role != 'hand' or not hasattr(getattr(seat, 'ship', None), 'artifact')
            or attempts is None):
        return None
    program = seat.spec.harness
    if _manual_only(program) or program not in _programs(seat.ship, (program,)):
        return None
    state = _state(seat.ship, program)
    if state is None:
        return None
    try:
        pin = _wave_pin(seat.ship, program, seat.name, state, fresh_route=(seat.spec, seat.pool))
    except FreshRouteHeld:
        return None  # an existing launch still takes its ordinary delivery
    launch = seat.launched()
    if pin is None or launch is None or _launch_on(launch, pin):
        return None
    if getattr(launch, 'release_artifact', None) is None:
        former = seat.ship.artifact(program, state['pair']['artifacts']['stable']['sha256'])
        if former is None or not _launch_on(launch, former):
            return None
    order = hand_door.order_in_hand(store, seat.name)
    if order is not None and not hand_door.order_given(store, attempts, order, launch.at):
        return order


def fresh_candidate_delivery_wait(seat, store, attempts, message):
    from . import hand_door

    order = fresh_candidate_order(seat, store, attempts)
    return order is not None and (message.obligation or hand_door.in_thread(store, message, order))


def fresh_candidate_ready(seat, store, attempts):
    if seat.session.human or getattr(seat, 'withdrawn_pool', None) is not None:
        return False
    if fresh_candidate_order(seat, store, attempts) is None:
        return False
    from . import fresh_handoff

    launch = seat.launched()
    return bool(launch is not None and tended_sync.seat_live(seat)[0] == 'live'
                and not (relaunch_intent.held(seat) or fresh_handoff.active(seat.ship.runtime, seat.name))
                and _fresh_idle(seat, launch, store, attempts))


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
    if observed.version != version:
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
        seat._release_started = None
        started = seat._up(resume=target is not None, observation=observation, target=target)
        launch = seat.launched()
        # the launch this restart started, by identity: the one _launch may wait on for its program's exec
        seat._release_started = None if launch is None else _identity(launch)
        return started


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
    if _manual_only(pin.name) and _launch(seat, pin, version) != launched:
        raise Held('the resumed process changed while continuity was checked')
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
    if _manual_only(pin.name) and intent['side'] == 'stable':
        state['selected'].pop(seat.name, None)
    else:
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


def _manual_state(service, seat, state, side, proof, pair):
    selected = state['selected'] if state is not None else {}
    if selected.keys() - {seat.name}:
        raise Held('return the seat on candidate to stable before moving another seat')
    if state is not None and not state.get('closed') and state['proof'] == proof and state['pair'] == pair:
        return state
    if selected:
        raise Held('use the exact saved manual release pair')
    if side != 'candidate':
        raise Held('start with the named seat on the candidate')
    return _new_state(service, seat.spec.harness, proof, pair, seat)


def move(service, seat, *, side, proof, canary, after, command, catch_up=False):
    """Apply one eligible transition. Every later request observes its durable outcome."""
    if (side not in ('stable', 'candidate') or type(canary) is not bool or not isinstance(command, str)
            or (catch_up and (side != 'candidate' or canary or after is not None))):
        raise Held('release move request is incomplete')
    program = seat.spec.harness
    manual = _manual_only(program)
    if manual and (canary or after is not None or catch_up or seat.session.human or _fresh_only(seat)):
        raise Held(f'{program} supports a manual release move of one crew conversation')
    if _fresh_only(seat):
        raise Held('this seat takes the candidate at a fresh start')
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
                    and retry['stage'] == 'launching' and retry.get('settlement') is None)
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
        if manual:
            state = _manual_state(service, seat, state, side, proof, pair)
        elif not catch_up and (state is None or state.get('closed') or state['proof'] != proof or state['pair'] != pair):
            if not canary or side != 'candidate' or seat.session.human:
                raise Held('start with the crew canary on the candidate')
            state = (_new_state(service, program, proof, pair, seat) if state is None
                     else _next_wave(service, seat, state, proof, pair, command))
        passed, confirming = (True, False) if manual or catch_up else _ready(state, seat, side, canary)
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
            if seat.launched() is None:
                review = shlex.join(('qd', 'release-settle', seat.name, proof, retry['command'], 'stable'))
                raise Held(f'the catch-up launch is unproved; review it with {review} REASON')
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
        intent['source_boundary'] = _catch_up_boundary(seat, target)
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
                with seat._scoped_destination(resume=True):
                    seat._relaunch_down()
            from .seat import process_alive
            if (tended_sync.seat_live(seat)[0] != 'down' or seat.launched() is not None
                    or process_alive(observed['origin']['pid'], observed['origin']['start'])):
                raise Held('the old launch did not prove retirement')
            if catch_up:
                _require_settlement_history(seat, intent)
                intent['source_boundary'] = _catch_up_boundary(seat, target)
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
    if _manual_only(program):
        raise Held(f'{program} uses a manual release pair')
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
    if _manual_only(program):
        raise Held(f'{program} uses a manual release pair')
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
    if _manual_only(program):
        raise Held(f'{program} uses a manual release pair')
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
            or _manual_only(pin.name) and not source.opened_record(launch, target)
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
    _save_settlement_receipt(seat, state, intent, launch, conversation)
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


def _save_settlement_receipt(seat, state, intent, launch, conversation):
    review = intent['settlement']
    _record_settlement(seat, state, intent, launch, conversation)
    _clear_intent(seat, intent)
    relaunch_intent.clear(seat.ship.runtime, seat.name, 'settled release review',
                          operation=review['command'])
    state['pending'] = state['preparing'] = state['frozen'] = None
    state['last_settlement'] = review


def _catch_up_settlement_pin(seat, state, intent):
    if ((state.get('closed') or {}).get('outcome') != 'complete' or not _is_promoted(seat.ship, state)
            or intent['side'] != 'candidate'
            or intent['seat'] in state.get('catchups', {})):
        raise Held('no unresolved launch on the exact promoted release pair')
    pair = state['pair']
    _check_declaration(seat, pair)
    if _settings(seat) != intent['settings']:
        raise Held('the saved seat settings changed')
    pin = _declared(seat.ship, state['program'], pair['artifacts']['candidate'])
    try:
        release = Release(**pair['qualification']['candidate']['release'])
    except (KeyError, TypeError, ValueError) as error:
        raise Held('the promoted release evidence is unreadable') from error
    if (release.program, release.bundle_digest) != (pin.name, pin.sha256):
        raise Held('the promoted release does not match the saved evidence')
    return pin, release.version


def _catch_up_retirement(seat, intent):
    from . import start_attempt
    from .seat import process_alive

    live, why = tended_sync.seat_live(seat)
    origin = intent['origin']
    if (live != 'down' or seat.launched() is not None or not origin['start']
            or process_alive(origin['pid'], origin['start'])):
        raise Held(why or 'the catch-up launch is live or its retirement is unproved')
    # A missing launch file alone says nothing about an earlier start gate.
    if holds := start_attempt.settle(seat.trusted):
        raise Held(f'the catch-up retirement is unproved: {holds[0].strip()}')
    old = _target(intent).record
    retained = _retained_record(old)
    if retained is None or record_owner.pinned_reader(seat, old) != seat.spec.harness:
        raise Held('catch-up settlement requires the retained original record')
    return retained


def _catch_up_record_hold(seat, record):
    key = hashlib.sha256(os.fsencode(record)).hexdigest()
    return seat.trusted / 'release-resume-holds' / f'{key}.json'


def _catch_up_boundary(seat, target):
    """Observe possible native starts and the record's storage before the attempted move."""
    from . import start_attempt

    def stamp(path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise Held('the catch-up record storage is not a regular file')
        return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

    starts = {}
    try:
        for attempt in start_attempt.every(seat.trusted):
            decision = attempt.decision()
            if decision is None:
                raise Held('the start attempt before catch-up has no proved decision')
            if decision['word'] == start_attempt.GO:
                starts[attempt.id] = decision
        record = target.record
        files = [stamp(record), *(stamp(record.with_name(record.name + suffix)) for suffix in ('-wal', '-journal'))]
        if files[0] is None:
            raise Held('the catch-up record storage is missing')
    except (OSError, start_attempt.Damaged, ValueError, KeyError) as error:
        raise Held('the record or start boundary before catch-up is unreadable') from error
    return dict(starts=starts, files=files)


def _unchanged_catch_up(seat, intent, former):
    from . import provenance

    _require_settlement_history(seat, intent)
    target = _target(intent)
    if seat.lookup_record() != target.record:
        raise Held('the owned conversation changed; request release-settle with --fresh and a reason')
    try:
        boundary = intent['source_boundary']
        unchanged = (_catch_up_boundary(seat, target) == boundary
                     and provenance.retained_release_matches(seat.trusted, target.record, seat.spec.harness,
                                                             intent['origin']['at'], former))
    except (OSError, ValueError, KeyError, AttributeError, shipmod.ShipError):
        unchanged = False
    if not unchanged:
        raise Held('cannot prove the candidate neither joined nor wrote to the original record; '
                   'request release-settle with --fresh and a reason')


def _finish_catch_up_settlement(service, seat, state, intent):
    pin, version = _catch_up_settlement_pin(seat, state, intent)
    review = intent['settlement']
    if review.get('fresh'):
        launch, conversation = _fresh_settlement_proof(seat, intent, pin, version)
        marker = _catch_up_record_hold(seat, _target(intent).record)
        marker.parent.mkdir(mode=0o700, exist_ok=True)
        durable.replace_file(marker, json.dumps(dict(move=intent['command'], review=review['command'])) + '\n')
        words = 'started a fresh conversation on the promoted release'
    else:
        _catch_up_retirement(seat, intent)
        _unchanged_catch_up(seat, intent, state['pair']['artifacts']['stable'])
        launch, conversation = None, None
        words = 'cleared the retired catch-up attempt; a new express catch-up can be requested'
    _save_settlement_receipt(seat, state, intent, launch, conversation)
    _save(seat.ship, state['program'], state)
    service.log('release-catch-up', seat=seat.name, outcome='settled', command=review['command'])
    return f'{seat.name}: {words}'


def _settle_catch_up(service, seat, state, intent, *, side, reason, command, fresh):
    from . import program_holds

    pin, version = _catch_up_settlement_pin(seat, state, intent)
    if side != 'stable':
        raise Held('review the failed catch-up from its former stable side')
    previous = intent.get('settlement')
    if previous and (not previous.get('fresh') or seat.launched() is not None):
        return _finish_catch_up_settlement(service, seat, state, intent)
    retained = _catch_up_retirement(seat, intent)
    if fresh:
        resting_failover.require_clear(seat)
        if held := relaunch_intent.held(seat) or program_holds.policy(seat).blocked(seat.name, pin.name):
            raise Held(held)
        if seat._walled_now():
            raise Held('the saved pool is spent')
        _preflight(seat, pin, version, None)
    else:
        _unchanged_catch_up(seat, intent, state['pair']['artifacts']['stable'])
    seat._accept_pool()
    seat._admit_transition()
    if previous:
        if previous['command'] == command:
            raise Held('this review already recorded a start; review again to request another')
        _record_settlement(seat, state, intent, None)
    review = dict(command=command, move=intent['command'], side=side, reason=reason, at=post.now().isoformat())
    if fresh:
        review.update(fresh=True, retained_record=retained)
    intent['settlement'] = review
    _save(seat.ship, state['program'], state)
    if fresh:
        _clear_intent(seat, intent)
        if previous:
            relaunch_intent.clear(seat.ship.runtime, seat.name, 'superseded catch-up review',
                                  operation=previous['command'])
        with relaunch_intent.section(service, seat, KIND, resume=False, automatic=True, operation=command):
            relaunch_intent.record_destination(seat, False)
            if _catch_up_retirement(seat, intent) != retained:
                raise Held('the retained original record changed during review')
            _restart(seat, pin, version, None)
            return _finish_catch_up_settlement(service, seat, state, intent)
    return _finish_catch_up_settlement(service, seat, state, intent)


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
        if intent.get('catch_up'):
            return _settle_catch_up(service, seat, state, intent, side=side, reason=reason, command=command, fresh=fresh)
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
    from . import service_wait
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
                    elif not _manual_only(program):
                        _observe_participants(service, state)
                    if state.get('closed') or state.get('ready_to_close') != ready or participants != state['participants']:
                        _save(service.ship, program, state)
                    continue
                service_wait.defer(service)
                if not state.get('closed') and not _manual_only(program):
                    _observe_participants(service, state)
                if participants != state['participants']:
                    _save(service.ship, program, state)
                seat = service.seat(intent['seat'])
                with seat._lifecycle(automatic=True), seat._transition(), _acting(seat):
                    if intent.get('settlement') is not None:
                        if intent.get('catch_up'):
                            _finish_catch_up_settlement(service, seat, state, intent)
                        else:
                            _, pin, version = _source_for_settlement(seat, state, intent)
                            _finish_settlement(service, seat, state, intent, pin, version)
                        continue  # a reviewed start is observed only, never started again here
                    if intent.get('catch_up') and intent['stage'] != 'launching':
                        continue  # a new attempt needs an express settlement and a new request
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
            service_wait.defer(service)
            continue  # a damaged or busy scope grants no transition


def status(ship, *, seat_holds=None, details=None, seat_programs=None, seats=(), store=None, attempts=None):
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
            if (seat.spec.harness != program or _fresh_only(seat)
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
        if state.get('closed'):
            if state['closed'].get('outcome') == 'complete':
                for seat in seats:
                    if seat.spec.harness == program and _fresh_only(seat):
                        if hold := fresh_start_hold(seat, state=state):
                            if seat_holds is None:
                                rows.append(f'{seat.name}: {hold}')
                            else:
                                seat_holds[seat.name] = hold
                        if details is not None:
                            if hold:
                                details.append(f'{seat.name}: {hold}')
                            selected = seat.pool.name
                            for spec, pool in _fresh_pools(ship, state, seat):
                                if pool.name != selected and (why := _promoted_route_hold(ship, state, spec, pool)):
                                    details.append(f'{seat.name}: {why}')
            if intent is None:
                continue
        try:
            _require_pair_declaration(ship, state)
        except MissingDeclaration:
            words = _missing_words(program)
            rows.append(words)
            if _manual_only(program):
                names = {name for name, artifact in state['selected'].items()
                         if artifact == state['pair']['artifacts']['candidate']}
            else:
                names = (_eligible(ship, program) if seat_programs is None else
                         {name for name, selected in seat_programs.items() if selected == program})
            if intent is not None:
                names.add(intent['seat'])
            for name in sorted(names):
                if seat_holds is None:
                    rows.append(f'{name}: {words}')
                else:
                    seat_holds[name] = words
        blockers = None
        if (not _manual_only(program) and not state.get('closed') and details is not None
                and store is not None and attempts is not None):
            members = _wave_members(ship, program, {seat.name: seat for seat in seats}.__getitem__)
            if seat_programs is not None:
                members = {name: member for name, member in members.items()
                           if seat_programs.get(name, program) == program}
            try:
                blockers = _wave_blockers(ship, state, members, store, attempts)
            except MissingDeclaration:
                pass  # the declaration hold already names the affected seats
            else:
                details.extend(f'{name}: {program} release wave waits to {why}'
                               for name, why in sorted(blockers.items())
                               if intent is None or name != intent['seat'])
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
        elif state.get('frozen'):
            scope = 'move' if _manual_only(program) else 'wave'
            rows.append(f'{program} release {scope} held ({state["frozen"]})')
        elif _manual_only(program):
            if details is not None:
                candidate = state['pair']['artifacts']['candidate']
                details.extend(f'{name}: {program} candidate selected by release move ({state["proof"]})'
                               for name, reference in sorted(state['selected'].items()) if reference == candidate)
        elif state.get('ready_to_close') and not blockers:
            rows.append(_promotion_words(program))
        elif len(state['canary']['legs']) == len(_LEGS) > len(state['canary']['orders']):
            rows.append(f'{program} release canary awaiting its final delivered and answered order')
    return rows
