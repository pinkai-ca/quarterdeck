"""Generated release pairs, native SQLite rows and stand-in seat lifecycle boundaries."""

from contextlib import nullcontext
from dataclasses import asdict
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import idle, pending, post, program_bundle, program_rollout as rollout, record_owner
from quarterdeck import provenance, relaunch_intent, request_queue, resting_failover, seat as seats, ship, tended_sync, version_reading
from quarterdeck.harness import opencode_release, opencode_rollout, resume_target
from quarterdeck.harness.types import Screen
from quarterdeck.release_qualification import Release, State, _campaign
from quarterdeck.release_discovery import write_state
from quarterdeck.service import Service
from tests.unit.test_opencode_record import AT, assistant, database, part, session, user

PROGRAM = opencode_release.PROGRAM


DIRECTIONS = {
    'stable-to-candidate': ('stable', 'candidate'),
    'candidate-to-stable': ('candidate', 'stable'),
}


def write_proof(path, data):
    raw = (json.dumps(data, sort_keys=True) + '\n').encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


def write_witness(origin, pins, releases, *, name='fixture', witness_id='generated'):
    folder = origin.runtime / 'program-releases' / PROGRAM
    pairs = folder / 'pairs'
    pairs.mkdir(mode=0o700, exist_ok=True)
    witnesses = folder / 'witnesses'
    witnesses.mkdir(mode=0o700, exist_ok=True)
    witness = witnesses / witness_id
    witness.mkdir(mode=0o700)
    artifacts = {side: rollout._binding(pin) for side, pin in pins.items()}
    route = opencode_release.ROUTE
    scope = dict(program=PROGRAM, artifacts=artifacts, releases={side: row['release'] for side, row in releases.items()},
                 route=route, provider_route=provenance.provider_route(origin.pool('local')),
                 verifier_contract=opencode_rollout.witness_contract())
    envelope = dict(format=1, witness=witness_id, scope=scope)
    legs = {}
    for direction, (previous, following) in DIRECTIONS.items():
        leg = {**envelope, 'result': 'proved', 'direction': direction, 'from': artifacts[previous],
               'to': artifacts[following], 'evidence': {'observed': direction}}
        legs[direction] = write_proof(witness / f'{direction}.json', leg)
    positives = {}
    required = opencode_rollout.required_positive_cases(route)
    for side, artifact in artifacts.items():
        evidence = {case: dict(result='proved', evidence={'observed': f'{side}/{case}'}) for case in required}
        positives[side] = write_proof(witness / f'{side}-positive.json',
                                    dict(**envelope, artifact=artifact, cases=evidence))
    receipt = write_proof(witness / 'receipt.json', dict(**envelope, result='complete', legs=legs, positive=positives))
    proof = pairs / f'{name}.json'
    write_proof(proof, dict(format=1, program=PROGRAM, artifacts=artifacts, qualification=releases, cases=legs,
                            witness={'id': witness_id, 'receipt': receipt}))
    return proof, witness


def verify_generated_witness(seat, receipt, legs, positives, *, returning=None):
    """Stand in only for the adapter's native evidence interpretation."""
    target = resume_target.Target(returning['target']['id'], Path(returning['target']['record'])) if returning else None
    return ((returning is None or returning == dict(destination=rollout._binding(seat.ship.program_pins[PROGRAM]),
                                                     target=dict(id=target.id, record=str(target.record)),
                                                     history=opencode_rollout.history(target)))
            and all(leg['evidence']['observed'] == direction for direction, leg in legs.items())
            and all(row['evidence']['observed'] == f'{side}/{case}'
                    for side, positive in positives.items() for case, row in positive['cases'].items()))


@pytest.fixture
def world(tmp_path, monkeypatch):
    folder = tmp_path / 'origin'
    root = folder / 'runtime/programs'
    root.mkdir(mode=0o700, parents=True)
    declarations = []
    for name, version in (('stable', '1.19.5'), ('candidate', '1.19.6')):
        bundle = root / name
        bundle.mkdir(mode=0o700)
        entry = bundle / 'opencode'
        entry.write_text(f'#!/bin/sh\n[ "$OPENCODE_DISABLE_AUTOUPDATE" = 1 ] || exit 2\nprintf "{version}\\n"\n')
        entry.chmod(0o500)
        digest = program_bundle.bundle_digest(bundle, Path('opencode'))
        suffix = '.candidate' if name == 'candidate' else ''
        declarations.append(f'[programs.opencode{suffix}]\npath = "runtime/programs/{name}/opencode"\nsha256 = "{digest}"\n')
    (folder / 'ship.toml').write_text('''[ship]
name = "generated"
[pools.local]
provider = "local"
endpoint = "http://127.0.0.1:9/v1"
[sessions.crew]
[sessions.human]
human = true
[seats.worker]
session = "crew"
harness = "opencode"
pool = "local"
model = "generated-model"
sandbox = false
[seats.other]
session = "crew"
harness = "opencode"
pool = "local"
model = "generated-model"
sandbox = false
[seats.person]
session = "human"
harness = "opencode"
pool = "local"
model = "generated-model"
sandbox = false
''' + '\n'.join(declarations))
    origin = ship.load(folder)
    stable, candidate = origin.program_pins[PROGRAM], origin.program_candidates[PROGRAM]
    pins = {'stable': stable, 'candidate': candidate}
    releases = {}
    for side, version in (('stable', '1.19.5'), ('candidate', '1.19.6')):
        pin = pins[side]
        release = Release(PROGRAM, opencode_release.PUBLISHER, version, 'linux-x64', '1' * 64,
                          pin.sha256, opencode_release._contract(), opencode_release.ROUTE)
        names = list(opencode_release.CASES)
        evidence = {name: {'sha256': hashlib.sha256(name.encode()).hexdigest(), 'bytes': len(name)} for name in names}
        state = State(asdict(release), names, used_date='2030-01-01', result='passed', cases=evidence,
                      measurement_contract=release.contract)
        with _campaign(origin.runtime, release, side, create=True, fixed=True) as directory:
            write_state(directory.path, state)
        releases[side] = {'release': asdict(release), 'campaign': side}

    proof, witness = write_witness(origin, pins, releases)
    native_verifier = opencode_rollout.verify_native_witness
    monkeypatch.setattr(opencode_rollout, 'verify_native_witness', verify_generated_witness)
    clock = [AT + timedelta(hours=2)]
    events = []
    lifecycle_checks = []
    current = {}
    by_pid = {}
    counters = {'pid': 100}
    store = post.Store(origin.runtime)
    attempts = post.Attempts(origin.runtime)
    monkeypatch.setattr(post, 'now', lambda: clock[0])

    class Worker:
        _staged_handoff = False

        def __init__(self, name):
            self.name, self.ship = name, origin
            self.spec = self.declaration = origin.seat(name)
            self.session = origin.session_of(self.spec)
            self.tmux = None
            self.pool = origin.pool('local')
            self.home = origin.runtime / 'seats' / name / 'home'
            self.trusted = origin.runtime / 'trusted' / name
            self.trusted.mkdir(parents=True)
            self.path = self.home / 'data-001' / 'opencode' / 'opencode.db'
            with database(self.path) as conn:
                session(conn)
                user(conn, 'initial', 'root', 10, 'Generated initial input')
                assistant(conn, 'initial-answer', 'initial', 'root', 20)
            self.harness = self._adapter_for(self.spec)
            self.interruption = None
            self.carried = []
            self._begin(stable, '1.19.5', None)

        def _begin(self, pin, version, resume):
            counters['pid'] += 1
            pid = counters['pid']
            clock[0] += timedelta(seconds=1)
            launch = seats.Launched(f'%{pid}', pid, clock[0].isoformat(), self.pool.name, resume,
                                    [str(pin.path), '--model', f'{self.pool.name}/{self.spec.model}',
                                     *(['--session', resume] if resume else [])],
                                    version, PROGRAM, start=str(pid), release_artifact=rollout._binding(pin),
                                    provider_route=provenance.provider_route(self.pool))
            current[self.name] = launch
            by_pid[pid] = pin.path

        def launched(self):
            return current.get(self.name)

        def pane(self):
            launch = self.launched()
            return SimpleNamespace(id=launch.pane, pid=launch.pid, dead=False, in_mode=False) if launch else None

        def _lifecycle_pane(self, launch):
            return self.pane()

        def record(self):
            return self.path

        lookup_record = record
        _adapter_for = seats.Seat._adapter_for
        strict_resume = seats.Seat.strict_resume
        def _lifecycle(self, **kwargs):
            lifecycle_checks.append(self.name)
            return nullcontext()

        _transition = lambda self: nullcontext()
        _walled_now = _screened = lambda self: False
        _never_resumed = seats.Seat._never_resumed
        _scoped_destination = seats.Seat._scoped_destination
        fresh_only_reason = seats.Seat.fresh_only_reason
        _accept_pool = _admit_transition = lambda self: None
        _launch_carriage = seats.Seat._launch_carriage
        carriage = seats.Seat.carriage
        _carry_selection = seats.Seat._carry_selection
        _consumed_messages = seats.Seat._consumed_messages
        _newest_self_order = seats.Seat._newest_self_order
        _queued_unread = lambda self, *args: []

        def _require_resume(self, expected=None):
            target = resume_target.Target(self.harness.session_id(self.path), self.path)
            if expected is not None and target != expected:
                raise resume_target.Unproved(self.name)
            return target

        def _observe_selection(self, spec=None):
            return version_reading.Observation(self._adapter_for(self.spec).version()), None

        def _relaunch_down(self):
            assert self._act_destination.resume is True
            assert self._act_destination.pool == self.pool.name
            assert self._act_destination.harness == self.spec.harness
            state = rollout._state(origin, PROGRAM)
            assert state['preparing']['stage'] == 'retiring' and state['pending'] is None
            if self.interruption == 'nothing ended':
                raise rollout.Held('the stand-in refused to stop; nothing was ended')
            if self.interruption == 'before stop':
                raise KeyboardInterrupt
            launch = current.pop(self.name)
            by_pid.pop(launch.pid)
            events.append(('down', self.name, launch.pid))
            if self.interruption == 'during stop':
                raise KeyboardInterrupt

        def _up(self, *, resume, observation, target):
            assert (resume and self._require_resume() == target) or (not resume and target is None)
            assert rollout.restarting(self)
            state = rollout._state(origin, PROGRAM)
            intent = state.get('pending') or state.get('preparing')
            assert intent['stage'] == 'launching' or intent.get('settlement')
            pin = self.harness.program_pin
            assert self._adapter_for(self.spec).program_pin == pin
            if not resume and self.interruption == 'before fresh launch':
                raise KeyboardInterrupt
            self.carried = [message.id for message in self._launch_carriage(target.id if target else None).carried]
            if not resume:
                self.path = self.home / 'data-002' / 'opencode' / 'opencode.db'
                with database(self.path) as conn:
                    session(conn, 'fresh-root')
            self._begin(pin, observation[0].version, target.id if target else None)
            events.append(('up', self.name, pin.sha256))
            if self.interruption == 'after launch':
                raise KeyboardInterrupt
            if self.interruption == 'different join':
                current[self.name] = seats.replace(self.launched(), resume='other-conversation')

    workers = {name: Worker(name) for name in origin.seats}
    samefile = rollout.os.path.samefile

    def match_exe(left, right):
        if str(left).startswith('/proc/'):
            return by_pid.get(int(str(left).split('/')[2])) == right
        return samefile(left, right)

    monkeypatch.setattr(rollout.os.path, 'samefile', match_exe)

    def exe_identity(path):  # one reading of a stand-in process's executable, or of a file, by its name
        if str(path).startswith('/proc/'):
            pid = int(str(path).split('/')[2])
            return ('file', str(by_pid[pid])) if pid in by_pid else None
        return None if path is None else ('file', str(path))

    monkeypatch.setattr(rollout, '_file_identity', exe_identity)
    monkeypatch.setattr(seats, 'process_start', lambda pid: str(pid) if pid in by_pid else None)
    monkeypatch.setattr(record_owner, 'pinned_reader', lambda seat, record: PROGRAM if seat.path == record else None)
    monkeypatch.setattr(opencode_rollout, 'joined', lambda launch, target: launch.argv[-2:] == ['--session', target.id])
    monkeypatch.setattr(pending, 'active', lambda seat: [])
    monkeypatch.setattr(relaunch_intent, 'held', lambda seat: None)
    monkeypatch.setattr(resting_failover, 'require_clear', lambda seat: None)
    monkeypatch.setattr(idle, 'reading', lambda seat: (seat.harness.state(seat.path), None))
    monkeypatch.setattr(request_queue, 'pending', lambda *args: [])
    monkeypatch.setattr('quarterdeck.door.Door.screen', lambda self: Screen('', box='', working=False))

    class ServiceStandIn:
        ship, runtime = origin, origin.runtime
        def seat(self, name):
            return workers[name]
        def log(self, *args, **kwargs):
            pass
        def refresh_ship(self):
            pass
        handoff_quiet = Service.handoff_quiet
        relaunch_person_input = Mock(return_value={'at': (clock[0] - timedelta(minutes=21)).isoformat()})

    service = ServiceStandIn()
    service.store, service.attempts = store, attempts

    def request(name, side='candidate', *, canary=True, after=None, proof='fixture'):
        service.request_path = Path(f'{len(events)}-{name}-{side}.json')
        return Service.answer(service, dict(kind='release-move', seat=name, side=side, proof=proof,
                                            canary=canary, after=after))

    def continuation(name, label):
        worker = workers[name]
        clock[0] += timedelta(seconds=1)
        order = store.new('order', 'ship', name, f'Generated {label} order')
        launch = worker.launched()
        attempt = attempts.open(order, name, launch.pane, launch.pid, launch.at)
        attempts.close(attempt, 'delivered', 'generated record-confirmed delivery')
        elapsed = int((clock[0] - AT).total_seconds() * 1000)
        with database_connection(worker.path) as conn:
            user(conn, label, 'root', elapsed + 5, post.delivered_forms(order)[0])
            assistant(conn, label + '-answer', label, 'root', elapsed + 10)
            part(conn, label + '-reply', label + '-answer', 'root', elapsed + 10,
                 {'type': 'text', 'text': 'Generated reply'})
        clock[0] += timedelta(seconds=1)
        store.new('report', name, 'ship', 'Generated result', re=order.id)
        return order.id

    return SimpleNamespace(ship=origin, service=service, pins=pins, workers=workers, request=request,
                           events=events, proof=proof, witness=witness, native_verifier=native_verifier,
                           continuation=continuation, clock=clock, lifecycle_checks=lifecycle_checks,
                           current=current, by_pid=by_pid)


def database_connection(path):
    import sqlite3
    return sqlite3.connect(path)


def complete_canary(world):
    assert 'candidate' in world.request('worker')
    one = world.continuation('worker', 'candidate')
    assert 'stable' in world.request('worker', 'stable', after=one)
    two = world.continuation('worker', 'returned')
    assert 'candidate' in world.request('worker', after=two)
    three = world.continuation('worker', 'candidate-again')
    assert 'proved the final' in world.request('worker', after=three)


def test_move_and_return_preserve_owned_history_and_independent_selection(world):
    initial = opencode_rollout.history(world.workers['worker']._require_resume())
    complete_canary(world)
    worker, other = world.workers['worker'], world.workers['other']
    assert worker.launched().resume == 'root'
    assert worker._adapter_for(worker.spec).program_pin == world.pins['candidate']
    assert other._adapter_for(other.spec).program_pin == world.pins['stable']
    assert opencode_rollout.history(worker._require_resume(), prefix=initial['span']) == initial
    assert all(pin.path.exists() for pin in world.pins.values())
    copied = world.ship.folder.parent / 'disposable'
    copied.mkdir()
    (copied / 'ship.toml').write_text(world.ship.file.read_text())
    peer = ship.load(copied)
    ship.stage_program_pin(world.ship, peer, PROGRAM)
    assert peer.program_candidates[PROGRAM].verified().is_relative_to(peer.runtime)
    assert peer.program_pins[PROGRAM].verified().is_relative_to(peer.runtime)


def test_human_gate_checks_canary_and_fresh_quiet_twice(world, monkeypatch):
    with pytest.raises(rollout.Held, match='canary'):
        world.request('person', canary=False)
    complete_canary(world)
    known = world.service.relaunch_person_input.return_value
    recent = {'at': world.clock[0].isoformat()}
    world.service.relaunch_person_input.side_effect = [known, recent]
    before = list(world.events)
    with pytest.raises(rollout.Held, match='twenty-minute quiet'):
        world.request('person', canary=False)
    assert world.events == before
    assert not rollout.status(world.ship)
    assert 'candidate' in world.request('other', canary=False)


def test_human_continues_on_proved_quiet_after_canary(world):
    complete_canary(world)
    assert 'candidate' in world.request('person', canary=False)
    assert world.service.relaunch_person_input.call_count == 2
    assert world.workers['person'].launched().resume == 'root'


@pytest.mark.parametrize('boundary', ['after launch', 'during stop', 'after retired receipt'])
def test_recovery_applies_only_a_known_untried_or_observed_transition(world, monkeypatch, boundary):
    def forbidden(_):
        pytest.fail('ordinary rollout storage forced a sync')

    monkeypatch.setattr(os, 'fsync', forbidden)
    monkeypatch.setattr(os, 'fdatasync', forbidden)
    worker = world.workers['worker']
    if boundary == 'after retired receipt':
        original = rollout._save
        def interrupt_before_start(ship, program, state):
            if state.get('pending') and state['pending']['stage'] == 'launching':
                raise KeyboardInterrupt
            original(ship, program, state)
        monkeypatch.setattr(rollout, '_save', interrupt_before_start)
    else:
        worker.interruption = boundary
    with pytest.raises(KeyboardInterrupt):
        world.request('worker')
    state = rollout._state(world.ship, PROGRAM)
    intent = state.get('preparing') or state.get('pending')
    assert intent['command'].endswith('worker-candidate')
    with pytest.raises(rollout.Held, match='unresolved outcome'):
        rollout.require_launch(worker)
    if boundary == 'after retired receipt':
        monkeypatch.setattr(rollout, '_save', original)
    worker.interruption = None
    rollout.recover(world.service)
    rollout.recover(world.service)
    state = rollout._state(world.ship, PROGRAM)
    if boundary == 'during stop':
        assert state['frozen'] and state['preparing'] is not None and state['pending'] is None
        assert [event[0] for event in world.events] == ['down']
    else:
        assert state['pending'] is None and state['frozen'] is None
        assert state['canary']['legs'] == ['candidate']
        assert [event[0] for event in world.events] == ['down', 'up']


def test_wrong_join_freezes_and_does_not_change_independent_selection(world):
    world.workers['worker'].interruption = 'different join'
    with pytest.raises(rollout.Held, match='original conversation'):
        world.request('worker')
    assert rollout.selected_pin(world.ship, PROGRAM, 'other') == world.pins['stable']
    assert rollout._state(world.ship, PROGRAM)['frozen']
    assert [event[0] for event in world.events] == ['down', 'up']


def test_pair_requires_the_exact_applicable_qualification(world):
    proof = json.loads(world.proof.read_text())
    proof['qualification']['candidate']['release']['manifest_digest'] = '9' * 64
    world.proof.write_text(json.dumps(proof))
    with pytest.raises(rollout.Held, match='ordinary qualification'):
        world.request('worker')
    assert not world.events


def rewrite_witness_document(world, filename, data, category, name):
    pair = json.loads(world.proof.read_text())
    receipt = world.witness / 'receipt.json'
    completed = json.loads(receipt.read_text())
    digest = write_proof(world.witness / filename, data)
    completed[category][name] = digest
    if category == 'legs':
        pair['cases'][name] = digest
    pair['witness']['receipt'] = write_proof(receipt, completed)
    write_proof(world.proof, pair)


def assert_unmoved(world, reason):
    worker = world.workers['worker']
    previous = worker.launched()
    with pytest.raises(rollout.Held, match=reason):
        world.request('worker')
    assert worker.launched() == previous
    assert rollout.selected_pin(world.ship, PROGRAM, worker.name) == world.pins['stable']
    assert rollout._state(world.ship, PROGRAM) is None
    assert not world.lifecycle_checks
    assert not world.events


@pytest.mark.parametrize('direction', DIRECTIONS)
@pytest.mark.parametrize(('defect', 'reason'), [
    ('missing', 'evidence is missing'),
    ('changed', 'record changed or its digest differs'),
    ('oversized', 'exceeded its bound'),
    ('wrong route', 'differs from the declared pair, contract or route'),
    ('wrong artifact', 'differs from the declared pair, contract or route'),
    ('wrong contract', 'differs from the declared pair, contract or route'),
    ('unproved', 'witness leg is unproved'),
    ('adapter rejects', 'adapter could not prove'),
])
def test_each_retained_leg_must_prove_the_exact_move(world, direction, defect, reason):
    filename = f'{direction}.json'
    path = world.witness / filename
    if defect == 'missing':
        path.unlink()
    elif defect == 'changed':
        path.write_bytes(path.read_bytes() + b' ')
    elif defect == 'oversized':
        path.write_bytes(b' ' * (rollout.LIMIT + 1))
    else:
        data = json.loads(path.read_text())
        if defect == 'wrong route':
            data['scope']['provider_route']['address'] = 'f' * 64
        elif defect == 'wrong artifact':
            data['scope']['artifacts']['stable']['sha256'] = 'f' * 64
        elif defect == 'wrong contract':
            data['scope']['releases']['candidate']['contract'] = 'f' * 64
        elif defect == 'unproved':
            data['result'] = 'unproved'
        else:
            data['evidence'] = {'observed': 'unrelated'}
        rewrite_witness_document(world, filename, data, 'legs', direction)
    assert_unmoved(world, reason)


def test_digest_only_pair_cannot_grant_admission(world):
    pair = json.loads(world.proof.read_text())
    del pair['witness']
    write_proof(world.proof, pair)
    assert_unmoved(world, 'completed native witness reference is missing')


def test_incomplete_native_witness_cannot_grant_admission(world):
    receipt = world.witness / 'receipt.json'
    completed = json.loads(receipt.read_text())
    completed['result'] = 'interrupted'
    pair = json.loads(world.proof.read_text())
    pair['witness']['receipt'] = write_proof(receipt, completed)
    write_proof(world.proof, pair)
    assert_unmoved(world, 'witness did not complete')


def test_production_adapter_holds_even_complete_envelopes_until_native_verifier_exists(world, monkeypatch):
    monkeypatch.setattr(opencode_rollout, 'verify_native_witness', world.native_verifier)
    assert_unmoved(world, 'native move-and-return verifier is pending')


@pytest.mark.parametrize('side', ['stable', 'candidate'])
@pytest.mark.parametrize('case', ['queued-input', 'limit', 'refusal'])
def test_an_ordinary_receipt_cannot_replace_a_required_positive_case(world, side, case):
    filename = f'{side}-positive.json'
    positive = json.loads((world.witness / filename).read_text())
    del positive['cases'][case]
    rewrite_witness_document(world, filename, positive, 'positive', side)
    assert_unmoved(world, 'required positive native cases are unproved')


def test_changed_retained_evidence_is_rechecked_immediately_before_retirement(world, monkeypatch):
    observe = rollout._observe

    def change_after_observing(*args):
        result = observe(*args)
        record = world.witness / 'candidate-to-stable.json'
        record.write_bytes(record.read_bytes() + b' ')
        return result

    monkeypatch.setattr(rollout, '_observe', change_after_observing)
    worker = world.workers['worker']
    previous = worker.launched()
    with pytest.raises(rollout.Held, match='record changed or its digest differs'):
        world.request('worker')
    assert worker.launched() == previous
    assert rollout.selected_pin(world.ship, PROGRAM, worker.name) == world.pins['stable']
    assert rollout._state(world.ship, PROGRAM) is None
    assert rollout.launch_held(worker) is None
    assert not world.events


@pytest.mark.parametrize('when', ['last check', 'after launch'])
@pytest.mark.parametrize('dimension', ['digest', 'version', 'resume'])
def test_exact_destination_is_checked_at_the_last_boundary_and_after_launch(world, monkeypatch, when, dimension):
    worker = world.workers['worker']
    candidate = world.pins['candidate']
    observe, resume = worker._observe_selection, worker._require_resume
    check = rollout._preflight

    def broken():
        state = rollout._state(world.ship, PROGRAM)
        return (when == 'last check' and state is not None and state.get('preparing') is not None
                or when == 'after launch' and worker.launched() is not None
                and worker.launched().version == '1.19.6')

    def version(spec=None):
        if dimension == 'version' and broken():
            return version_reading.Observation('9.9.9'), None
        return observe(spec)

    def target(expected=None):
        if dimension == 'resume' and expected is not None and broken():
            raise resume_target.Unproved(worker.name, 'generated incompatible destination')
        return resume(expected)

    def preflight(seat, pin, version, target):
        if dimension == 'digest' and broken():
            candidate.path.unlink(missing_ok=True)
        return check(seat, pin, version, target)

    monkeypatch.setattr(worker, '_observe_selection', version)
    monkeypatch.setattr(worker, '_require_resume', target)
    monkeypatch.setattr(rollout, '_preflight', preflight)
    before = worker.launched()
    with pytest.raises(ship.ShipError):
        world.request('worker')
    state = rollout._state(world.ship, PROGRAM)
    if when == 'last check':
        assert worker.launched() == before and world.events == []
        assert state is None and rollout.launch_held(worker) is None
    else:
        assert [event[0] for event in world.events] == ['down', 'up']
        assert state['frozen'] and state['pending']['stage'] == 'launching'
        assert rollout.selected_pin(world.ship, PROGRAM, worker.name) == world.pins['stable']


def test_third_canary_turn_is_required_on_its_own_launch(world):
    world.request('worker')
    one = world.continuation('worker', 'first')
    world.request('worker', 'stable', after=one)
    two = world.continuation('worker', 'second')
    world.request('worker', after=two)
    before = list(world.events)
    state = rollout._state(world.ship, PROGRAM)
    assert state['canary']['orders'] == [one, two]
    assert 'awaiting its final' in rollout.status(world.ship)[0]
    with pytest.raises(rollout.Held, match='canary'):
        world.request('person', canary=False)
    with pytest.raises(rollout.Held, match='unproved'):
        world.request('worker', after=two)
    three = world.continuation('worker', 'third')
    assert 'proved the final' in world.request('worker', after=three)
    assert world.events == before
    assert rollout._state(world.ship, PROGRAM)['canary']['orders'] == [one, two, three]
    assert world.request('person', canary=False)


@pytest.mark.parametrize('failure', ['nothing ended', 'before stop'])
def test_proved_original_launch_keeps_deliveries_and_wave(world, failure):
    world.request('worker')
    previous_order = world.continuation('worker', 'first')
    worker = world.workers['worker']
    original_launch = worker.launched()
    state = rollout._state(world.ship, PROGRAM)
    worker.interruption = failure
    with pytest.raises(KeyboardInterrupt if failure == 'before stop' else rollout.Held):
        world.request('worker', 'stable', after=previous_order)
    assert worker.launched() == original_launch
    assert rollout.launch_held(worker) is None
    if failure == 'before stop':
        prepared = rollout._state(world.ship, PROGRAM)
        assert prepared['pending'] is None and prepared['preparing'] is not None
        rollout.recover(world.service)
    assert rollout._state(world.ship, PROGRAM) == state
    worker.interruption = None
    assert 'stable' in world.request('worker', 'stable', after=previous_order)


def test_a_foreign_relaunch_intent_is_preserved_on_section_refusal(world, monkeypatch):
    initial = dict(seat='worker', kind=rollout.KIND, operation='another-command')

    def collision(*args, **kwargs):
        relaunch_intent._write(world.ship.runtime, initial)
        raise relaunch_intent.Pending('another relaunch intent appeared')

    monkeypatch.setattr(relaunch_intent, 'section', collision)
    with pytest.raises(relaunch_intent.Pending):
        world.request('worker')
    path = relaunch_intent.path(world.ship.runtime, 'worker')
    assert json.loads(path.read_text()) == initial
    assert rollout._state(world.ship, PROGRAM) is None
    assert rollout.launch_held(world.workers['worker']) is None
    assert not world.events


@pytest.mark.parametrize('owned', [True, False])
def test_recovery_clears_only_the_preparations_own_relaunch_intent(world, owned):
    worker = world.workers['worker']
    worker.interruption = 'before stop'
    with pytest.raises(KeyboardInterrupt):
        world.request('worker')
    preparing = rollout._state(world.ship, PROGRAM)['preparing']
    operation = preparing['command'] if owned else 'another-command'
    relaunch_intent._write(world.ship.runtime, dict(seat=worker.name, kind=rollout.KIND, operation=operation))
    rollout.recover(world.service)
    assert relaunch_intent.path(world.ship.runtime, worker.name).exists() is not owned
    assert rollout._state(world.ship, PROGRAM) is None
    assert not world.events


def test_review_command_unfreezes_and_preserves_the_transition_until_recovery(world):
    worker = world.workers['worker']
    worker.interruption = 'different join'
    with pytest.raises(rollout.Held, match='original conversation'):
        world.request('worker')
    original = rollout._state(world.ship, PROGRAM)
    world.service.request_path = Path('review-generated-request.json')
    data = dict(kind='release-unfreeze', program=PROGRAM, proof='fixture', reason='Reviewed the observed join')
    assert 'unfrozen after review' in Service.answer(world.service, data)
    state = rollout._state(world.ship, PROGRAM)
    assert state['pending'] == original['pending']
    assert state['review']['reason'] == data['reason'] and state['frozen'] is None
    assert rollout.launch_held(worker)
    assert 'already recorded' in Service.answer(world.service, data)
    rollout.recover(world.service)
    assert rollout._state(world.ship, PROGRAM) == state
    assert rollout.launch_held(worker)
    assert [event[0] for event in world.events] == ['down', 'up']


def test_no_candidate_uses_no_release_storage(world, tmp_path, monkeypatch):
    folder = tmp_path / 'without-candidate'
    folder.mkdir()
    declaration = world.ship.file.read_text().split('[programs.opencode.candidate]')[0]
    (folder / 'ship.toml').write_text(declaration)
    (folder / 'runtime').symlink_to(world.ship.runtime)
    ordinary = ship.load(folder)
    worker = world.workers['worker']
    worker.ship = ordinary
    monkeypatch.setattr(rollout, '_read', Mock(side_effect=AssertionError('release storage was opened')))
    assert worker._adapter_for(worker.spec).program_pin == ordinary.program_pins[PROGRAM]
    assert rollout.launch_held(worker) is None
    assert rollout.status(ordinary) == []
    world.service.ship = ordinary
    rollout.recover(world.service)
    rollout._read.assert_not_called()


def test_return_requires_affirmative_evidence_for_its_current_history(world, monkeypatch):
    world.request('worker')
    worker = world.workers['worker']
    initial = opencode_rollout.history(worker._require_resume())
    one = world.continuation('worker', 'first')
    calls = []

    def proof(seat, receipt, legs, positives, *, returning=None):
        if returning:
            calls.append(returning)
            return returning['history'] == initial
        return True

    monkeypatch.setattr(opencode_rollout, 'verify_native_witness', proof)
    events = list(world.events)
    with pytest.raises(rollout.Held, match='adapter could not prove'):
        world.request('worker', 'stable', after=one)
    assert calls == [dict(destination=rollout._binding(world.pins['stable']),
                          target=dict(id=worker._require_resume().id, record=str(worker.path)),
                          history=opencode_rollout.history(worker._require_resume()))]
    assert world.events == events and rollout.launch_held(worker) is None
    assert not rollout.status(world.ship)


def test_release_review_cli_uses_the_service_and_reports_refusal(world, monkeypatch, capsys):
    from quarterdeck import cli, tended_access

    request = Mock(return_value='refused: the reviewed release wave was not found')
    monkeypatch.setattr(cli.service, 'request', request)
    monkeypatch.setattr(tended_access, 'caller', lambda: None)
    assert cli.main(['--ship', str(world.ship.folder), 'release-unfreeze', PROGRAM, 'fixture', 'Reviewed']) == 2
    request.assert_called_once_with(world.ship.runtime, 'release-unfreeze', program=PROGRAM, proof='fixture',
                                    reason='Reviewed')
    assert 'reviewed release wave was not found' in capsys.readouterr().out
    request.reset_mock()
    assert cli.main(['--ship', str(world.ship.folder), 'release-settle', 'worker', 'fixture',
                     'generated-move', 'stable', 'Reviewed changed history', '--fresh']) == 2
    request.assert_called_once_with(world.ship.runtime, 'release-settle', seat='worker', move='generated-move',
                                    side='stable', proof='fixture', reason='Reviewed changed history', fresh=True)
    for kind, args, fields in (
            ('release-depart', [PROGRAM, 'other'], {'program': PROGRAM, 'seat': 'other'}),
            ('release-restart-canary', ['worker'], {'seat': 'worker'})):
        request.reset_mock()
        assert cli.main(['--ship', str(world.ship.folder), kind, *args, 'fixture', 'Reviewed']) == 2
        request.assert_called_once_with(world.ship.runtime, kind, proof='fixture', reason='Reviewed', **fields)


def test_catch_up_cli_requests_the_exact_completed_pair(world, monkeypatch):
    from quarterdeck import cli, tended_access

    request = Mock(return_value='refused: an exact completed release wave was not found')
    monkeypatch.setattr(cli.service, 'request', request)
    monkeypatch.setattr(tended_access, 'caller', lambda: None)
    assert cli.main(['--ship', str(world.ship.folder), 'release-catch-up', 'other', 'fixture']) == 2
    request.assert_called_once_with(world.ship.runtime, 'release-catch-up', seat='other', side='candidate',
                                    proof='fixture', canary=False, after=None)



def second_pair(world, *, stable):
    folder = world.ship.runtime / 'programs/second'
    folder.mkdir(mode=0o700)
    entry = folder / 'opencode'
    entry.write_text('#!/bin/sh\nprintf "1.19.7\\n"\n')
    entry.chmod(0o500)
    digest = program_bundle.bundle_digest(folder, Path('opencode'))
    original = world.ship.file.read_text().split('[programs.opencode]')[0]
    world.ship.file.write_text(original + f"""
[programs.opencode]
path = "runtime/programs/{stable.program_path}"
sha256 = "{stable.sha256}"
[programs.opencode.candidate]
path = "runtime/programs/second/opencode"
sha256 = "{digest}"
""")
    world.ship = world.service.ship = ship.load(world.ship.folder)
    for worker in world.workers.values():
        worker.ship = world.ship
    candidate = world.ship.program_candidates[PROGRAM]
    releases = {}
    for side, pin in (('stable', stable), ('candidate', candidate)):
        version = ('1.19.5' if stable == world.pins['stable'] else '1.19.6') if side == 'stable' else '1.19.7'
        release = Release(PROGRAM, opencode_release.PUBLISHER, version, 'linux-x64', '2' * 64,
                          pin.sha256, opencode_release._contract(), opencode_release.ROUTE)
        names = list(opencode_release.CASES)
        cases = {name: {'sha256': hashlib.sha256(name.encode()).hexdigest(), 'bytes': len(name)} for name in names}
        state = State(asdict(release), names, result='passed', cases=cases, measurement_contract=release.contract)
        campaign = f'second-{side}'
        with _campaign(world.ship.runtime, release, campaign, create=True, fixed=True) as directory:
            write_state(directory.path, state)
        releases[side] = {'release': asdict(release), 'campaign': campaign}
    write_witness(world.ship, {'stable': stable, 'candidate': candidate}, releases, name='second', witness_id='second')
    return candidate


def test_completed_wave_records_closure_and_keeps_first_evidence_on_second_wave(world):
    complete_canary(world)
    world.request('person', canary=False)
    world.request('other', canary=False)
    closed = promote_candidate(world)
    assert closed['closed']['outcome'] == 'complete'
    assert closed['default'] == rollout._binding(world.pins['candidate'])
    old_proof = world.proof.read_bytes()
    candidate = second_pair(world, stable=world.pins['candidate'])
    assert 'candidate' in world.request('worker', proof='second')
    state = rollout._state(world.ship, PROGRAM)
    assert state['canary']['legs'] == ['candidate'] and state['proof'] == 'second'
    archived = rollout._read(world.ship.runtime, PROGRAM, state['previous_wave'] + '.json', 'waves')
    assert archived == closed
    assert world.proof.read_bytes() == old_proof and world.witness.is_dir()
    assert world.pins['candidate'].path.is_file()
    assert rollout.selected_pin(world.ship, PROGRAM, 'worker') == candidate
    assert rollout.selected_pin(world.ship, PROGRAM, 'other') == world.pins['candidate']


def wave_review(world, kind, **subject):
    world.service.request_path = Path(f'review-{kind}.json')
    return Service.answer(world.service, dict(kind=kind, proof='fixture', reason='Reviewed generated evidence', **subject))


def test_mixed_selections_keep_the_wave_open_until_its_seats_return(world):
    world.request('worker')
    assert rollout.selected_pin(world.ship, PROGRAM, 'worker') == world.pins['candidate']
    assert rollout.selected_pin(world.ship, PROGRAM, 'other') == world.pins['stable']
    open_wave = rollout._state(world.ship, PROGRAM)
    events = list(world.events)
    with pytest.raises(rollout.Held, match='worker still selects another release'):
        wave_review(world, 'release-supersede', program=PROGRAM)
    assert rollout._state(world.ship, PROGRAM) == open_wave
    assert world.events == events
    order = world.continuation('worker', 'before-return')
    world.request('worker', 'stable', after=order)
    second_pair(world, stable=world.pins['stable'])
    with pytest.raises(rollout.Held, match='completed or reviewed'):
        world.request('worker', proof='second')
    assert 'closed as superseded' in wave_review(world, 'release-supersede', program=PROGRAM)
    assert 'already recorded' in wave_review(world, 'release-supersede', program=PROGRAM)
    closed = rollout._state(world.ship, PROGRAM)
    assert closed['closed']['reason'] == 'Reviewed generated evidence'
    assert 'candidate' in world.request('worker', proof='second')
    state = rollout._state(world.ship, PROGRAM)
    assert rollout._read(world.ship.runtime, PROGRAM, state['previous_wave'] + '.json', 'waves') == closed


def test_a_different_declared_pair_cannot_discard_a_held_move(world):
    worker = world.workers['worker']
    worker.interruption = 'during stop'
    with pytest.raises(KeyboardInterrupt):
        world.request('worker')
    before = rollout._state(world.ship, PROGRAM)
    second_pair(world, stable=world.pins['stable'])
    with pytest.raises(rollout.Held, match='held for review'):
        world.request('other', proof='second')
    with pytest.raises(rollout.Held, match='unresolved move'):
        wave_review(world, 'release-supersede', program=PROGRAM)
    assert rollout._state(world.ship, PROGRAM) == before
    assert rollout.launch_held(worker)
    assert world.pins['candidate'].path.is_file()


@pytest.mark.parametrize('interrupted', [False, True])
def test_operator_settles_exact_held_seat_on_its_source(world, monkeypatch, interrupted):
    from quarterdeck import program_holds, watch

    monkeypatch.setattr(program_holds, 'policy', lambda seat: SimpleNamespace(blocked=lambda *args: None))
    worker = world.workers['worker']
    worker.interruption = 'during stop'
    with pytest.raises(KeyboardInterrupt):
        world.request('worker')
    rollout.recover(world.service)
    original = rollout._state(world.ship, PROGRAM)
    intent = original['preparing']
    holds, details = {}, []
    assert rollout.status(world.ship, seat_holds=holds, details=details) == []
    tmux = SimpleNamespace(pane=lambda name: None, socket='generated', sessions=lambda: [])
    facts = watch.facts(world.ship, tmux, login=[], walls=[])
    assert 'worker' in facts.needs_human
    line = facts.line()
    assert 'worker' in line and 'needs a human' in line and 'retirement' in line
    assert intent['command'] in details[0]
    assert 'unfrozen after review' in wave_review(world, 'release-unfreeze', program=PROGRAM)
    rollout.recover(world.service)
    assert rollout._state(world.ship, PROGRAM)['frozen'] is None
    assert worker.launched() is None and rollout.launch_held(worker)
    with pytest.raises(rollout.Held, match='was not found'):
        wave_review(world, 'release-settle', seat='worker', side='stable', move='older-move')
    with pytest.raises(rollout.Held, match='previously proved stable'):
        wave_review(world, 'release-settle', seat='worker', side='candidate', move=intent['command'])
    delivery = Service._deliver_claimed(world.service, worker, [])
    assert 'delivery held' in delivery
    with monkeypatch.context() as blocked:
        blocked.setattr(relaunch_intent, 'held', lambda seat: 'ordinary lifecycle hold')
        with pytest.raises(rollout.Held, match='ordinary lifecycle hold'):
            wave_review(world, 'release-settle', seat='worker', side='stable', move=intent['command'])
    assert rollout._state(world.ship, PROGRAM)['preparing'] == intent
    worker.interruption = 'after launch' if interrupted else None
    request = dict(seat='worker', side='stable', move=intent['command'])
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            wave_review(world, 'release-settle', **request)
        assert rollout.launch_held(worker)
        rollout.recover(world.service)
    else:
        assert 'settled on its proved stable' in wave_review(world, 'release-settle', **request)
    rollout.recover(world.service)
    assert 'already recorded' in wave_review(world, 'release-settle', **request)
    assert [event[0] for event in world.events] == ['down', 'up']
    state = rollout._state(world.ship, PROGRAM)
    assert state['preparing'] is None and state['pending'] is None and state['frozen'] is None
    assert state['review']['move'] == intent['command']
    assert rollout.launch_held(worker) is None
    assert worker.launched().resume == intent['target']['id']
    assert rollout.selected_pin(world.ship, PROGRAM, worker.name) == world.pins['stable']
    folder = world.ship.runtime / 'program-releases/opencode/settlements'
    receipt, = folder.glob('*.json')
    saved = json.loads(receipt.read_text())
    assert saved['intent']['target'] == intent['target']
    assert saved['intent']['history'] == intent['history']
    assert saved['pair'] == original['pair']


def hold_canary(world, origin):
    worker = world.workers['worker']
    order = None
    if origin == 'candidate':
        world.request('worker')
        order = world.continuation('worker', 'interrupted-leg')
    worker.interruption = 'during stop'
    with pytest.raises(KeyboardInterrupt):
        world.request('worker', 'candidate' if origin == 'stable' else 'stable', after=order)
    rollout.recover(world.service)
    worker.interruption = None
    intent = rollout._state(world.ship, PROGRAM)['preparing']
    return worker, dict(seat='worker', side=origin, move=intent['command']), order


@pytest.mark.parametrize('origin', ['stable', 'candidate'])
def test_settled_canary_preserves_leg_order_and_uses_the_new_launch(world, origin):
    worker, review, old_order = hold_canary(world, origin)
    assert 'settled' in wave_review(world, 'release-settle', **review)
    wave = rollout._state(world.ship, PROGRAM)
    assert wave['canary']['settlement']['launch'] == rollout._identity(worker.launched())
    assert wave['canary']['orders'] == []
    if origin == 'stable':
        assert wave['canary']['legs'] == []
        assert 'superseded' in wave_review(world, 'release-supersede', program=PROGRAM)
        assert 'candidate' in world.request('worker')  # the same pair and proof can start again
        wave = rollout._state(world.ship, PROGRAM)
        archived = rollout._read(world.ship.runtime, PROGRAM, wave['previous_wave'] + '.json', 'waves')
        assert archived['closed']['outcome'] == 'superseded'
        assert archived['canary']['settlement']['side'] == 'stable'
    else:
        assert wave['canary']['legs'] == ['candidate']
        assert wave['canary']['anchor']['destination'] == rollout._identity(worker.launched())
        with pytest.raises(rollout.Held, match='unproved'):
            world.request('worker', 'stable', after=old_order)
        order = world.continuation('worker', 'settlement-turn')
        world.request('worker', 'stable', after=order)
        returned = world.continuation('worker', 'reviewed-return')
        world.request('worker', after=returned)
        final = world.continuation('worker', 'reviewed-final')
        world.request('worker', after=final)
        world.request('other', canary=False)
        world.request('person', canary=False)
        original = world.ship.file.read_text()
        closed = promote_candidate(world)
        assert closed['closed']['outcome'] == 'complete'
        assert closed['canary']['orders'] == [order, returned, final]
        update_declaration(world, original)
        with pytest.raises(rollout.Held, match=closed['closed']['command']):
            world.request('worker')


def test_settlement_reanchors_a_canary_that_already_returned_to_stable(world):
    worker = world.workers['worker']
    world.request('worker')
    forward = world.continuation('worker', 'first-candidate')
    world.request('worker', 'stable', after=forward)
    original = world.continuation('worker', 'old-stable')
    worker.interruption = 'during stop'
    with pytest.raises(KeyboardInterrupt):
        world.request('worker', after=original)
    rollout.recover(world.service)
    worker.interruption = None
    move = rollout._state(world.ship, PROGRAM)['preparing']['command']
    assert 'settled' in wave_review(world, 'release-settle', seat='worker', side='stable', move=move)
    settled = rollout._state(world.ship, PROGRAM)['canary']
    assert settled['legs'] == ['candidate', 'stable'] and settled['orders'] == [forward]
    assert settled['anchor']['destination'] == rollout._identity(worker.launched())
    with pytest.raises(rollout.Held, match='unproved'):
        world.request('worker', after=original)
    reviewed = world.continuation('worker', 'new-stable')
    assert 'candidate' in world.request('worker', after=reviewed)
    assert rollout._state(world.ship, PROGRAM)['canary']['orders'] == [forward, reviewed]


def update_declaration(world, text):
    world.ship.file.write_text(text)
    reload_declaration(world)


def reload_declaration(world):
    world.ship = world.service.ship = ship.load(world.ship.folder)
    for worker in world.workers.values():
        worker.ship = world.ship


def mark_down(world, name):
    from quarterdeck import provenance

    launch = world.current[name]
    worker = world.workers[name]
    provenance.remember_launch(worker.trusted, worker.path, launch)
    world.by_pid.pop(launch.pid)
    rollout.remember_retired(worker, launch)
    world.current.pop(name)


def promote_candidate(world):
    candidate, stable = world.pins['candidate'], world.pins['stable']
    ship.set_values(world.ship, [
        (table, key, value)
        for table, pin in (('programs.opencode', candidate), ('programs.opencode.candidate', stable))
        for key, value in (('path', f'runtime/programs/{pin.program_path}'), ('sha256', pin.sha256))
    ])
    reload_declaration(world)
    rollout.recover(world.service)
    return rollout._state(world.ship, PROGRAM)


def test_wave_records_departures_and_closed_selection_follows_declaration(world):
    declaration = world.ship.file.read_text()
    before_promotion = world.ship
    complete_canary(world)
    world.request('other', canary=False)
    state = rollout._state(world.ship, PROGRAM)
    assert state['participants'] == dict(other=None, person=None, worker=None)
    mark_down(world, 'other')
    rollout.recover(world.service)
    state = rollout._state(world.ship, PROGRAM)
    assert state['participants']['other'] == 'down' and not state.get('closed')
    other = world.workers['other']
    assert other._adapter_for(other.spec).program_pin == world.pins['candidate']
    person = world.workers['person']
    person.spec = seats.replace(person.spec, harness='fake')
    rollout.recover(world.service)
    ready = rollout._state(world.ship, PROGRAM)
    assert ready['participants'] == {'other': 'down', 'person': 'left program', 'worker': None}
    assert ready['ready_to_close']['command'] == 'observed-participant-departure'
    assert not ready.get('closed') and other.launched() is None
    assert world.ship.file.read_text() == declaration
    assert any('promote its candidate to stable' in reason for reason in rollout.status(world.ship))
    with pytest.raises(rollout.Held, match='ready to close'):
        wave_review(world, 'release-supersede', program=PROGRAM)
    rollout.recover(world.service)
    assert rollout._state(world.ship, PROGRAM) == ready

    closed = promote_candidate(world)
    assert closed['closed']['outcome'] == 'complete' and not rollout.status(world.ship)
    for key in ('participants', 'selected', 'canary', 'ready_to_close'):
        assert closed[key] == ready[key]
    assert rollout.selected_pin(before_promotion, PROGRAM, 'other') == world.pins['stable']

    # Start the down seat only after closure, using the normal seat adapter selector.
    rollout.require_launch(other)
    rollout.require_resume(other, other._require_resume())
    selected = other._adapter_for(other.spec)
    other._begin(selected.program_pin, selected.version(), 'root')
    assert other.launched().argv[0] == str(world.pins['candidate'].path)
    assert other.launched().version == '1.19.6'

    mark_down(world, 'other')
    update_declaration(world, declaration.split('[programs.opencode.candidate]')[0])
    rollout.require_launch(other)
    with pytest.raises(rollout.Held, match='other:.*different release'):
        rollout.require_resume(other, other._require_resume())
    selected = other._adapter_for(other.spec)
    other._begin(selected.program_pin, selected.version(), None)
    assert other.launched().argv[0] == str(world.pins['stable'].path)
    assert other.launched().version == '1.19.5'
    rollout.recover(world.service)
    assert rollout._state(world.ship, PROGRAM) == closed and not rollout.status(world.ship)


@pytest.mark.parametrize('side', ['candidate', 'stable'])
def test_canary_accepts_only_the_new_ordinary_launchs_own_order(world, side):
    worker = world.workers['worker']
    world.request('worker')
    if side == 'stable':
        world.request('worker', 'stable', after=world.continuation('worker', 'before-return'))
    old = world.continuation('worker', 'before-ordinary-restart')
    mark_down(world, 'worker')
    pin = world.pins[side]
    worker._begin(pin, worker._adapter_for(worker.spec).version(), 'root')
    replacement = rollout._identity(worker.launched())
    next_side = 'stable' if side == 'candidate' else 'candidate'
    initial = rollout._state(world.ship, PROGRAM)
    with pytest.raises(rollout.Held, match='unproved'):
        world.request('worker', next_side, after=old)
    assert rollout._state(world.ship, PROGRAM) == initial
    new = world.continuation('worker', 'after-ordinary-restart')
    assert next_side in world.request('worker', next_side, after=new)
    recorded = rollout._state(world.ship, PROGRAM)['canary']
    assert recorded['orders'] == [*initial['canary']['orders'], new]
    assert recorded['replacements'][-1]['anchor']['destination'] == replacement
    assert recorded['replacements'][-1]['order'] == new


@pytest.mark.parametrize('side', ['candidate', 'stable'])
def test_changed_canary_conversation_requires_a_recorded_restart(world, side):
    worker = world.workers['worker']
    world.request('worker')
    if side == 'stable':
        world.request('worker', 'stable', after=world.continuation('worker', 'before-return'))
    old = worker.path
    original = old.read_bytes()
    start = rollout._state(world.ship, PROGRAM)
    mark_down(world, 'worker')
    worker.path = worker.home / 'fresh' / 'opencode.db'
    with database(worker.path) as conn:
        session(conn)
    worker._begin(world.pins[side], worker._adapter_for(worker.spec).version(), None)
    next_side = 'stable' if side == 'candidate' else 'candidate'
    unrelated = world.continuation('worker', 'unrelated')
    with pytest.raises(rollout.Held, match='release-restart-canary'):
        world.request('worker', next_side, after=unrelated)
    assert rollout._state(world.ship, PROGRAM) == start
    assert f'proved {side}' in wave_review(world, 'release-restart-canary', seat='worker')
    assert 'already recorded' in wave_review(world, 'release-restart-canary', seat='worker')
    restarted = rollout._state(world.ship, PROGRAM)['canary']
    receipt = rollout._read(world.ship.runtime, PROGRAM, restarted['review']['receipt'], 'canary-reviews')
    assert receipt['previous'] == start['canary'] and receipt['side'] == side
    assert restarted['orders'] == [] and old.read_bytes() == original
    if side == 'candidate':
        after = world.continuation('worker', 'new-canary')
        assert 'stable' in world.request('worker', 'stable', after=after)
        assert rollout._state(world.ship, PROGRAM)['canary']['orders'] == [after]
    else:
        assert 'candidate' in world.request('worker')
        assert rollout._state(world.ship, PROGRAM)['canary']['orders'] == []


@pytest.mark.parametrize('promote_before_review', [False, True])
def test_returning_participant_reopens_readiness_and_can_finish_the_move(world, promote_before_review):
    complete_canary(world)
    world.request('person', canary=False)
    other = world.workers['other']
    mark_down(world, 'other')
    rollout.recover(world.service)
    assert rollout._state(world.ship, PROGRAM)['ready_to_close']
    rollout.require_resume(other, other._require_resume())
    other._begin(world.pins['stable'], '1.19.5', 'root')
    if promote_before_review:
        state = promote_candidate(world)
    else:
        rollout.recover(world.service)
        state = rollout._state(world.ship, PROGRAM)
    assert state['participants']['other'] is None
    assert not state.get('ready_to_close') and not state.get('closed')
    assert 'candidate' in world.request('other', canary=False)
    if not promote_before_review:
        promote_candidate(world)
    closed = rollout._state(world.ship, PROGRAM)
    assert closed['closed']['outcome'] == 'complete'
    assert closed['selected']['other'] == rollout._binding(world.pins['candidate'])


def test_reviewed_departure_survives_a_return(world):
    complete_canary(world)
    world.request('person', canary=False)
    other = world.workers['other']
    with pytest.raises(rollout.Held, match='proved down'):
        wave_review(world, 'release-depart', program=PROGRAM, seat='other')
    mark_down(world, 'other')
    assert 'departure recorded' in wave_review(world, 'release-depart', program=PROGRAM, seat='other')
    rollout.require_resume(other, other._require_resume())
    other._begin(world.pins['stable'], '1.19.5', 'root')
    rollout.recover(world.service)
    state = rollout._state(world.ship, PROGRAM)
    assert state['participants']['other'] is None and not state.get('ready_to_close')
    assert state['departures']['other']['reason'] == 'Reviewed generated evidence'
    assert not promote_candidate(world).get('closed')
    world.request('other', canary=False)
    assert rollout._state(world.ship, PROGRAM)['closed']['outcome'] == 'complete'


def test_down_participant_cannot_resume_on_the_promoted_artifact(world, monkeypatch):
    complete_canary(world)
    world.request('person', canary=False)
    other = world.workers['other']
    mark_down(world, 'other')
    rollout.recover(world.service)
    closed = promote_candidate(world)
    assert closed['closed']['outcome'] == 'complete'
    assert closed['participants']['other'] == 'down'
    with pytest.raises(rollout.Held, match='other:.*different release'):
        rollout.require_resume(other, other._require_resume())
    holds = {}
    rollout.status(world.ship, seat_holds=holds, seats=[other])
    assert 'different release' in holds['other']
    assert other.launched() is None
    ordinary = seats.Seat(world.ship, other.spec, None)
    monkeypatch.setattr(ordinary, 'migrate', lambda: None)
    monkeypatch.setattr(ordinary, '_resume_target', other._require_resume)
    monkeypatch.setattr(ordinary, '_lifecycle_pane', lambda launch: None)
    with pytest.raises(rollout.Held, match='other:.*different release'):
        ordinary._up()
    assert ordinary.launched() is None


def catch_up(world, name='other', proof='fixture', *, command='generated-catch-up'):
    world.service.request_path = Path(command + '.json')
    return Service.answer(world.service, dict(kind='release-catch-up', seat=name, side='candidate',
                                             canary=False, after=None, proof=proof))


def before_wave_start(world):
    mark_down(world, 'other')
    complete_canary(world)
    assert 'other' not in rollout._state(world.ship, PROGRAM)['participants']
    return world.workers['other']


def test_mid_wave_starter_blocks_promotion_until_its_move(world):
    other = before_wave_start(world)
    pin = other._adapter_for(other.spec).program_pin
    assert pin == world.pins['stable']
    rollout.require_resume(other, other._require_resume())
    other._begin(pin, '1.19.5', 'root')
    world.request('person', canary=False)
    still_open = promote_candidate(world)
    assert still_open['participants']['other'] is None
    assert not still_open.get('ready_to_close') and not still_open.get('closed')
    assert 'candidate' in world.request('other', canary=False)
    assert rollout._state(world.ship, PROGRAM)['closed']['outcome'] == 'complete'


@pytest.mark.parametrize('departed', [False, True])
@pytest.mark.parametrize('starts', ['down', 'live'])
def test_closed_catch_up_uses_the_exact_former_launch_once(world, departed, starts):
    if departed:
        complete_canary(world)
        mark_down(world, 'other')
        assert 'departure recorded' in wave_review(world, 'release-depart', program=PROGRAM, seat='other')
        other = world.workers['other']
    else:
        other = before_wave_start(world)
    world.request('person', canary=False)
    state = promote_candidate(world)
    assert state['closed']['outcome'] == 'complete'
    if starts == 'live':
        # A retained old live launch from a wave that closed before the readiness fix.
        other._begin(world.pins['stable'], '1.19.5', 'root')
    before = list(world.events)
    original = opencode_rollout.history(other._require_resume())
    with pytest.raises(rollout.Held, match='qd release-catch-up other fixture'):
        rollout.require_resume(other, other._require_resume())
    assert 'promoted release' in catch_up(world)
    finished = rollout._state(world.ship, PROGRAM)
    assert finished['closed'] == state['closed'] and finished['canary'] == state['canary']
    assert finished['selected'] == state['selected']
    saved = finished['catchups']['other']
    assert saved['destination'] == rollout._identity(other.launched())
    assert bool(saved.get('source_down')) is (starts == 'down')
    assert other.launched().resume == 'root'
    assert opencode_rollout.history(other._require_resume()) == original
    assert [event[0] for event in world.events[len(before):]] == (['up'] if starts == 'down' else ['down', 'up'])
    assert world.events[-1] == ('up', 'other', world.pins['candidate'].sha256)
    exact = list(world.events)
    assert 'already completed release catch-up generated-catch-up' in catch_up(world)
    assert 'already completed release catch-up generated-catch-up' in catch_up(world, command='another-request')
    assert world.events == exact and rollout._state(world.ship, PROGRAM) == finished


@pytest.mark.parametrize('defect', ['unproved native pair', 'missing retired proof', 'changed history',
                                    'changed declaration', 'lifecycle hold'])
def test_closed_catch_up_refuses_unproved_source_or_pair_without_starting(world, monkeypatch, defect):
    other = before_wave_start(world)
    world.request('person', canary=False)
    closed = promote_candidate(world)
    assert closed['closed']['outcome'] == 'complete'
    if defect == 'unproved native pair':
        monkeypatch.setattr(opencode_rollout, 'verify_native_witness', world.native_verifier)
        reason = 'native move-and-return verifier is pending'
    elif defect == 'missing retired proof':
        (other.trusted / rollout.RETIRED_RELEASE).unlink()
        reason = 'retired launch does not prove'
    elif defect == 'changed history':
        with database_connection(other.path) as conn:
            user(conn, 'unexpected', 'root', 35, 'Generated changed retired history')
        reason = 'history changed'
    elif defect == 'changed declaration':
        update_declaration(world, world.ship.file.read_text().split('[programs.opencode.candidate]')[0])
        reason = 'exact promoted pair'
    else:
        monkeypatch.setattr(relaunch_intent, 'held', lambda seat: 'generated lifecycle hold')
        reason = 'generated lifecycle hold'
    before = list(world.events)
    with pytest.raises(rollout.Held, match=reason):
        catch_up(world)
    assert other.launched() is None and world.events == before
    assert rollout._state(world.ship, PROGRAM) == closed


def test_retired_catch_up_rechecks_history_before_attempting_start(world, monkeypatch):
    other = before_wave_start(world)
    world.request('person', canary=False)
    closed = promote_candidate(world)
    original = rollout._preflight
    called = 0

    def change_history(seat, pin, version, target):
        nonlocal called
        result = original(seat, pin, version, target)
        called += 1
        if called == 2:
            with database_connection(other.path) as conn:
                user(conn, 'changed-after-preflight', 'root', 35, 'Generated late history change')
        return result

    monkeypatch.setattr(rollout, '_preflight', change_history)
    before = list(world.events)
    with pytest.raises(rollout.Held, match='history changed'):
        catch_up(world)
    assert world.events == before and rollout._state(world.ship, PROGRAM) == closed


def test_recovery_observes_an_interrupted_catch_up_without_another_launch(world):
    other = before_wave_start(world)
    world.request('person', canary=False)
    promote_candidate(world)
    other.interruption = 'after launch'
    with pytest.raises(KeyboardInterrupt):
        catch_up(world)
    before = list(world.events)
    state = rollout._state(world.ship, PROGRAM)
    assert state['pending']['catch_up'] and state['pending']['source_down']
    other.interruption = None
    rollout.recover(world.service)
    rollout.recover(world.service)
    assert world.events == before
    assert 'already completed' in catch_up(world)


@pytest.mark.parametrize('stage', ['prepared', 'retiring', 'stopped', 'launching'])
def test_catch_up_reviews_every_interrupted_stage_without_a_recovery_start(world, monkeypatch, stage):
    other = before_wave_start(world)
    world.request('person', canary=False)
    closed = promote_candidate(world)
    original = rollout._save

    def interrupt_at_stage(ship, program, state):
        original(ship, program, state)
        intent = rollout._held_move(state)
        if intent and intent['stage'] == stage and intent.get('catch_up'):
            raise KeyboardInterrupt

    before = list(world.events)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(rollout, '_save', interrupt_at_stage)
        with pytest.raises(KeyboardInterrupt):
            catch_up(world)
    assert other.launched() is None and world.events == before
    rollout.recover(world.service)
    assert world.events == before
    hold = rollout._held_move(rollout._state(world.ship, PROGRAM))
    assert hold['stage'] == stage
    fields = dict(seat='other', move='generated-catch-up', side='stable')
    assert 'cleared the retired catch-up attempt' in wave_review(world, 'release-settle', **fields)
    rollout.recover(world.service)
    assert world.events == before
    settled = rollout._state(world.ship, PROGRAM)
    assert settled['closed'] == closed['closed'] and not rollout._held_move(settled)
    assert 'promoted release' in catch_up(world, command='express-new-catch-up')
    assert world.events[len(before):] == [('up', 'other', world.pins['candidate'].sha256)]



def test_normal_retirement_retains_the_exact_artifact_and_native_history(world, monkeypatch):
    from quarterdeck import credential, trusted_files

    other = world.workers['other']
    ordinary = seats.Seat(world.ship, other.spec, None)
    launch = other.launched()
    previous = ordinary.trusted / trusted_files.LAUNCH
    launch.write(previous)
    monkeypatch.setattr(ordinary, 'path', other.path, raising=False)
    monkeypatch.setattr(ordinary, 'lookup_record', other.record)
    monkeypatch.setattr(ordinary, 'record', other.record)
    monkeypatch.setattr(credential, 'reseed', lambda *args, **kwargs: [])
    loaded = ordinary.launched()
    provenance.remember_launch(ordinary.trusted, other.path, loaded)
    world.by_pid.pop(launch.pid)
    assert ordinary._finish_retirement(loaded)
    assert ordinary.launched() is None
    saved = json.loads((ordinary.trusted / rollout.RETIRED_RELEASE).read_text())
    assert saved['artifact'] == rollout._binding(world.pins['stable'])
    assert saved['origin'] == rollout._identity(launch)
    assert saved['target'] == dict(id='root', record=str(other.path))
    assert saved['history'] == opencode_rollout.history(other._require_resume())



def test_explicit_catch_up_retry_only_reads_back_a_proved_launch(world, monkeypatch):
    other = before_wave_start(world)
    world.request('person', canary=False)
    promote_candidate(world)
    other.interruption = 'after launch'
    with pytest.raises(KeyboardInterrupt):
        catch_up(world)
    before = list(world.events)
    with monkeypatch.context() as refused:
        refused.setattr(opencode_rollout, 'joined', lambda launch, target: False)
        rollout.recover(world.service)
        with pytest.raises(rollout.Held, match='did not prove'):
            catch_up(world, command='read-unproved')
    state = rollout._state(world.ship, PROGRAM)
    assert state['pending'] and state['frozen'] and world.events == before
    assert 'already completed release catch-up generated-catch-up' in catch_up(world, command='read-proved')
    state = rollout._state(world.ship, PROGRAM)
    assert state['pending'] is None and state['frozen'] is None and world.events == before



def failed_catch_up(world, monkeypatch):
    other = before_wave_start(world)
    world.request('person', canary=False)
    closed = promote_candidate(world)
    assert closed['closed']['outcome'] == 'complete'
    before = list(world.events)
    with monkeypatch.context() as failed:
        failed.setattr(rollout, '_restart', Mock(side_effect=rollout.Held('generated start failed before publication')))
        with pytest.raises(rollout.Held, match='failed before publication'):
            catch_up(world)
    held = rollout._state(world.ship, PROGRAM)
    assert other.launched() is None and held['pending']['stage'] == 'launching'
    assert held['pending']['command'] == 'generated-catch-up' and world.events == before
    return other, closed, held


def test_review_clears_failed_catch_up_then_an_explicit_request_can_start(world, monkeypatch):
    other, closed, held = failed_catch_up(world, monkeypatch)
    previous_events = list(world.events)
    before = other.path.read_bytes()
    rollout.recover(world.service)
    with pytest.raises(rollout.Held, match='qd release-settle other fixture generated-catch-up stable'):
        catch_up(world, command='read-failed')
    fields = dict(seat='other', move='generated-catch-up', side='stable')
    assert 'cleared the retired catch-up attempt' in wave_review(world, 'release-settle', **fields)
    assert 'already recorded' in wave_review(world, 'release-settle', **fields)
    state = rollout._state(world.ship, PROGRAM)
    assert state['pending'] is None and state['frozen'] is None and other.path.read_bytes() == before
    for key in ('closed', 'canary', 'selected', 'participants'):
        assert state[key] == closed[key]
    review = state['last_settlement']
    key = hashlib.sha256(review['command'].encode()).hexdigest() + '.json'
    receipt = rollout._read(world.ship.runtime, PROGRAM, key, 'settlements')
    assert receipt['launch'] is None and receipt['intent']['history'] == held['pending']['history']
    rollout.recover(world.service)
    assert world.events == previous_events and not rollout.launch_held(other)
    assert 'promoted release' in catch_up(world, command='explicit-next-catch-up')
    state = rollout._state(world.ship, PROGRAM)
    assert list(state['catchups']) == ['other']
    assert state['catchups']['other']['command'] == 'explicit-next-catch-up'
    assert other.path.read_bytes() == before


@pytest.mark.parametrize('evidence', ['joined without writes', 'wrote without joining', 'unknown start'])
def test_failed_candidate_never_establishes_the_original_records_release(world, monkeypatch, evidence):
    from quarterdeck import start_attempt

    other, _, _ = failed_catch_up(world, monkeypatch)
    original = other.path
    before = original.read_bytes()
    if evidence == 'joined without writes':
        other._begin(world.pins['candidate'], '1.19.6', 'root')
        assert original.read_bytes() == before
        mark_down(world, 'other')  # normal down saves the candidate join and its retirement
        assert provenance.retained_release(other.trusted, original, PROGRAM) == rollout._binding(world.pins['candidate'])
        assert json.loads((other.trusted / rollout.RETIRED_RELEASE).read_text())['artifact'] == (
            rollout._binding(world.pins['candidate']))
    elif evidence == 'wrote without joining':
        # The physical write changes even though the native history and file bytes are unchanged.
        original.write_bytes(before)
        info = original.stat()
        os.utime(original, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000))
    else:
        # The start journal shows a program was allowed to run. Absence of a join is insufficient.
        decision = {'word': start_attempt.GO, 'launch': 'generated-destination'}
        monkeypatch.setattr(start_attempt, 'every', lambda trusted: [SimpleNamespace(
            id='generated-start', decision=lambda: decision)])
        monkeypatch.setattr(start_attempt, 'settle', lambda trusted: [])
    fields = dict(seat='other', move='generated-catch-up', side='stable')
    with pytest.raises(rollout.Held, match='neither joined nor wrote.*--fresh'):
        wave_review(world, 'release-settle', **fields)
    with pytest.raises(rollout.Held, match='catch-up unproved'):
        rollout.require_resume(other, other._require_resume())
    assert rollout.launch_held(other)
    assert 'fresh conversation' in wave_review(world, 'release-settle', **fields, fresh=True)
    assert original.read_bytes() == before and other.path != original
    assert 'unproved catch-up launch' in rollout.resume_hold(other, original)
    assert rollout.resume_hold(other, other.path) is None



def test_recovery_finishes_the_recorded_retirement_review_without_starting(world, monkeypatch):
    other, closed, _ = failed_catch_up(world, monkeypatch)
    fields = dict(seat='other', move='generated-catch-up', side='stable')
    before = list(world.events)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(rollout, '_record_settlement', Mock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            wave_review(world, 'release-settle', **fields)
    pending = rollout._state(world.ship, PROGRAM)['pending']
    assert pending['settlement']['reason'] == 'Reviewed generated evidence'
    rollout.recover(world.service)
    rollout.recover(world.service)
    state = rollout._state(world.ship, PROGRAM)
    assert state['pending'] is None and state['closed'] == closed['closed']
    assert world.events == before and other.launched() is None



def test_changed_catch_up_history_can_only_start_fresh_on_the_promoted_release(world, monkeypatch):
    other, closed, _ = failed_catch_up(world, monkeypatch)
    old = other.path
    with database_connection(old) as conn:
        user(conn, 'changed-after-attempt', 'root', 40, 'Generated changed history')
    retained = old.read_bytes()
    order = world.service.store.new('order', 'ship', 'other', 'Generated open work for the fresh candidate')
    fields = dict(seat='other', move='generated-catch-up', side='stable')
    with pytest.raises(rollout.Held, match='history changed.*--fresh'):
        wave_review(world, 'release-settle', **fields)
    other.interruption = 'after launch'
    with pytest.raises(KeyboardInterrupt):
        wave_review(world, 'release-settle', **fields, fresh=True)
    events = list(world.events)
    other.interruption = None
    rollout.recover(world.service)
    rollout.recover(world.service)
    assert world.events == events and events[-1] == ('up', 'other', world.pins['candidate'].sha256)
    assert other.launched().resume is None and other.path != old and old.read_bytes() == retained
    assert other.carried == [order.id]
    state = rollout._state(world.ship, PROGRAM)
    assert state['pending'] is None and state['closed'] == closed['closed']
    assert state['canary'] == closed['canary'] and state['selected'] == closed['selected']
    assert not state.get('catchups')


@pytest.mark.parametrize('boundary', ['live', 'unknown'])
def test_review_keeps_a_live_or_unproved_catch_up_held(world, monkeypatch, boundary):
    from quarterdeck import start_attempt

    other, _, held = failed_catch_up(world, monkeypatch)
    if boundary == 'live':
        other._begin(world.pins['candidate'], '1.19.6', 'unproved-conversation')
    else:
        monkeypatch.setattr(start_attempt, 'settle', lambda trusted: ['generated unproved start'])
    events = list(world.events)
    for fresh in (False, True):
        with pytest.raises(rollout.Held, match='live or its retirement is unproved|retirement is unproved'):
            wave_review(world, 'release-settle', seat='other', move='generated-catch-up', side='stable', fresh=fresh)
    assert world.events == events and rollout._state(world.ship, PROGRAM) == held
    assert rollout.launch_held(other)


def detailed_release_reasons(world):
    details = []
    rollout.status(world.ship, seats=list(world.workers.values()), store=world.service.store,
                   attempts=world.service.attempts, details=details)
    return details


def make_hand(world):
    other = world.workers['other']
    other.spec = seats.replace(other.spec, role='hand', fresh='after-order')
    world.continuation('other', 'previous-hand-order')
    assert idle.check(other.harness.state(other.path)) is None
    return other


def test_fresh_only_idle_seat_uses_candidate_and_ordinary_blocker_is_named(world):
    other = make_hand(world)
    complete_canary(world)
    state = rollout._state(world.ship, PROGRAM)
    assert 'other' not in state['participants']
    assert other._adapter_for(other.spec).program_pin == world.pins['candidate']
    details = detailed_release_reasons(world)
    assert any('person: ' in line and 'move its conversation' in line for line in details)
    assert not any(line.startswith('other: ') for line in details)
    world.request('person', canary=False)
    assert promote_candidate(world)['closed']['outcome'] == 'complete'
    assert other.launched().release_artifact == rollout._binding(world.pins['stable'])


def test_old_hand_finishes_its_order_and_the_next_order_is_carried_on_candidate(world, monkeypatch):
    other = make_hand(world)
    store, attempts = world.service.store, world.service.attempts
    current = store.new('order', 'ship', 'other', 'Generated in-hand order')
    launch = other.launched()
    attempt = attempts.open(current, 'other', launch.pane, launch.pid, launch.at)
    attempts.close(attempt, 'delivered', 'generated delivery')
    complete_canary(world)
    world.request('person', canary=False)
    assert not promote_candidate(world).get('closed')
    assert any(line.startswith('other: ') and 'finish work on the former release' in line
               for line in detailed_release_reasons(world))
    assert rollout.fresh_candidate_order(other, store, attempts) is None
    assert not rollout.fresh_candidate_ready(other, store, attempts)
    elapsed = int((world.clock[0] - AT).total_seconds() * 1000)
    with database_connection(other.path) as conn:
        user(conn, 'in-hand', 'root', elapsed + 5, post.delivered_forms(current)[0])
        assistant(conn, 'in-hand-answer', 'in-hand', 'root', elapsed + 10)
        part(conn, 'in-hand-reply', 'in-hand-answer', 'root', elapsed + 10,
             {'type': 'text', 'text': 'Generated task finished'})
    world.clock[0] += timedelta(seconds=1)
    store.new('report', 'other', 'ship', 'Generated task finished', re=current.id)
    rollout.recover(world.service)
    assert rollout._state(world.ship, PROGRAM)['closed']['outcome'] == 'complete'

    next_order = store.new('order', 'ship', 'other', 'Generated next order')
    assert rollout.fresh_candidate_delivery_wait(other, store, attempts, next_order)
    assert 'waits: it comes at the fresh start' in Service._deliver_current(world.service, other, next_order)
    normal = seats.Seat(world.ship, other.spec, None)
    assert normal.harness.program_pin == world.pins['candidate']
    started = []

    def start_fresh(*, recheck=None):
        assert recheck()
        pin = other._adapter_for(other.spec).program_pin
        assert pin == world.pins['candidate']
        other._begin(pin, '1.19.6', None)
        started.append(next_order.id)
        return 'Generated fresh start'

    monkeypatch.setattr(other, 'fresh', start_fresh, raising=False)
    monkeypatch.setattr(world.service, 'resolved_seats', lambda: [other], raising=False)
    monkeypatch.setattr(world.service, '_automatic_transition', lambda seat, step, action: action(), raising=False)
    Service.fresh_after_order(world.service)
    assert started == [next_order.id] and other.launched().resume is None
    assert rollout.fresh_candidate_order(other, store, attempts) is None


def test_idle_old_hand_waits_before_its_first_order_on_the_candidate(world):
    hand = world.workers['other']
    hand.spec = seats.replace(hand.spec, role='hand', fresh='after-order')
    complete_canary(world)
    world.request('person', canary=False)
    order = world.service.store.new('order', 'ship', 'other', 'Generated first order')
    held = Service._deliver_current(world.service, hand, order)
    assert 'waits: its order starts on the next program release' in held
    assert not world.service.attempts.for_message(order.id)



def test_candidate_hand_can_finish_after_wave_closes(world):
    other = make_hand(world)
    complete_canary(world)
    pin = other._adapter_for(other.spec).program_pin
    other._begin(pin, '1.19.6', None)
    order = world.service.store.new('order', 'ship', 'other', 'Generated candidate task in progress')
    launch = other.launched()
    attempt = world.service.attempts.open(order, 'other', launch.pane, launch.pid, launch.at)
    world.service.attempts.close(attempt, 'delivered', 'generated delivery')
    world.request('person', canary=False)
    assert not any(line.startswith('other: ') for line in detailed_release_reasons(world))
    assert promote_candidate(world)['closed']['outcome'] == 'complete'
    assert world.service.store.is_open(order)
    assert other.launched() == launch



def test_retained_screened_record_uses_the_same_fresh_only_route(world, monkeypatch):
    other = world.workers['other']
    world.continuation('other', 'ordinary-before-screened-record')
    monkeypatch.setattr(other, '_screened', lambda: True)
    assert 'screened pull request' in other.fresh_only_reason()
    with pytest.raises(seats.StrictResumeHeld, match='screened pull request') as refused:
        other.strict_resume(PROGRAM, world.pins['candidate'].sha256, release_move=True)
    assert refused.value.dimension == 'fresh-only'
    complete_canary(world)
    assert 'other' not in rollout._state(world.ship, PROGRAM)['participants']
    assert other._adapter_for(other.spec).program_pin == world.pins['candidate']
    from quarterdeck import pr_screen
    with monkeypatch.context() as busy:
        busy.setattr(pr_screen, 'held', lambda runtime, name: name == 'other')
        world.request('person', canary=False)
        assert any(line.startswith('other: ') and 'screened pull request' in line
                   for line in detailed_release_reasons(world))
        assert not promote_candidate(world).get('closed')
        assert other.launched().release_artifact == rollout._binding(world.pins['stable'])
    rollout.recover(world.service)
    assert rollout._state(world.ship, PROGRAM)['closed']['outcome'] == 'complete'


@pytest.mark.parametrize('defect', ['uncovered qualification', 'unmatched exact route', 'verifier refusal'])
def test_uncovered_fresh_route_keeps_its_former_pin_and_blocks_promotion(world, monkeypatch, defect):
    hand = make_hand(world)
    complete_canary(world)
    world.request('person', canary=False)
    with monkeypatch.context() as scoped:
        if defect == 'uncovered qualification':
            checked = opencode_rollout.retained_qualification
            scoped.setattr(opencode_rollout, 'retained_qualification',
                           lambda seat, *args: seat.name != 'other' and checked(seat, *args))
            message = 'ordinary qualification is unproved for this route'
        elif defect == 'unmatched exact route':
            hand.pool = seats.replace(hand.pool, endpoint='http://127.0.0.1:10/v1')
            # That pool is now the hand's actual named route, while the retained proof still names the old address.
            original_pool = world.ship.pools[hand.pool.name]
            world.ship.pools[hand.pool.name] = hand.pool
            message = 'route'
        else:
            verify = opencode_rollout.verify_native_witness
            scoped.setattr(opencode_rollout, 'verify_native_witness',
                           lambda seat, *args, **kwargs: seat.name != 'other' and verify(seat, *args, **kwargs))
            message = 'adapter could not prove'
        assert hand._adapter_for(hand.spec).program_pin == world.pins['stable']
        assert any(line.startswith('other: ') and 'pool local' in line and message in line
                   for line in detailed_release_reasons(world))
        if defect == 'unmatched exact route':
            rollout.recover(world.service)
            assert not rollout._state(world.ship, PROGRAM).get('ready_to_close')
            world.ship.pools[hand.pool.name] = original_pool
            hand.pool = original_pool
        else:
            assert not promote_candidate(world).get('closed')
    assert hand._adapter_for(hand.spec).program_pin == world.pins['candidate']
    closed = promote_candidate(world)
    assert closed['closed']['outcome'] == 'complete'
    assert closed['fresh_routes']['other'] == {'local': rollout._fresh_route_key(hand.pool)}
    assert hand._adapter_for(hand.spec).program_pin == world.pins['candidate']



@pytest.mark.parametrize('former_declared', [True, False], ids=['former-declared', 'former-removed'])
@pytest.mark.parametrize('stale', ['fixed contract', 'native contract', 'old comparison'])
def test_closed_fresh_route_uses_its_saved_approval(world, monkeypatch, former_declared, stale):
    hand = make_hand(world)
    closed = close_release(world, former_declared=former_declared)
    assert closed['fresh_routes'][hand.name][hand.pool.name] == rollout._fresh_route_key(hand.pool)
    if stale == 'fixed contract':
        from quarterdeck.harness import opencode_cases

        monkeypatch.setattr(opencode_cases, 'contract', lambda: '0' * 64)
    elif stale == 'native contract':
        monkeypatch.setattr(opencode_rollout, 'witness_contract', lambda: '0' * 64)
        monkeypatch.setattr(opencode_rollout, 'verify_native_witness', lambda *a, **kw: False)
    else:
        world.proof.unlink()
        (world.witness / 'receipt.json').unlink()
        release = Release(**closed['pair']['qualification']['stable']['release'])
        with _campaign(world.ship.runtime, release, 'stable', fixed=True) as folder:
            (folder.path / 'state.json').unlink()

    assert hand._adapter_for(hand.spec).program_pin == world.pins['candidate']
    assert rollout.fresh_start_hold(hand) is None
    assert not any(line.startswith('other: ') for line in detailed_release_reasons(world))
    assert 'already qualified' in rollout.qualify_route(hand, 'local', 'fixture')
    assert rollout._state(world.ship, PROGRAM) == closed


def close_release(world, *, former_declared):
    complete_canary(world)
    if world.workers['other'].spec.role != 'hand':
        world.request('other', canary=False)
    world.request('person', canary=False)
    closed = promote_candidate(world)
    assert closed['closed']['outcome'] == 'complete'
    if not former_declared:
        update_declaration(world, world.ship.file.read_text().split('[programs.opencode.candidate]')[0])
        world.pins['stable'].path.unlink()
    return closed


@pytest.mark.parametrize('change', ['crew to hand', 'new hand', 'screened', 'new endpoint', 'key added'])
@pytest.mark.parametrize('former_declared', [True, False], ids=['former-declared', 'former-removed'])
def test_closed_route_hold_keeps_new_or_changed_fresh_only_seats_readable(world, monkeypatch, change, former_declared):
    if change in ('new endpoint', 'key added'):
        make_hand(world)
    close_release(world, former_declared=former_declared)
    origin = world.ship
    declaration = origin.file.read_text()
    name = 'other'
    if change == 'new hand':
        name = 'new'
        declaration += '\n[seats.new]\nsession = "crew"\nharness = "opencode"\npool = "local"\nrole = "hand"\n'
    elif change == 'screened':
        from quarterdeck import pr_screen

        monkeypatch.setattr(pr_screen, 'screening_left', lambda runtime, name: name == 'other')
    else:
        declaration = ship.edit(declaration, 'seats.other', 'role', 'hand')
        if change == 'new endpoint':
            declaration = ship.edit(declaration, 'pools.local', 'endpoint', 'http://127.0.0.1:10/v1')
        elif change == 'key added':
            declaration = ship.edit(declaration, 'pools.local', 'api_key', 'keys:generated-key-name')
    update_declaration(world, declaration)
    monkeypatch.setattr(seats.Seat, 'launched', lambda self: world.current.get(self.name))
    terminal = SimpleNamespace(pane=lambda *a: None)
    seat = seats.Seat(world.ship, world.ship.seat(name), terminal)
    assert seat.harness.name == PROGRAM and getattr(seat.harness, 'program_pin', None) is None
    assert rollout.launch_held(seat) is None
    reason = rollout.fresh_start_hold(seat)
    assert f'pool local' in reason and f'qd release-qualify-route {name} local fixture' in reason
    with pytest.raises(rollout.FreshRouteHeld, match='pool local'):
        seat._adapter_for(seat.spec)
    assert rollout.fresh_candidate_order(seat, world.service.store, world.service.attempts) is None
    holds, detail = {}, []
    rollout.status(world.ship, seats=[seat], seat_holds=holds, details=detail,
                   store=world.service.store, attempts=world.service.attempts)
    assert holds == {name: reason}
    assert any(line.startswith(f'{name}: ') and 'pool local' in line for line in detail)

    from quarterdeck import alarms, headlines, watch

    notified = Mock()
    monkeypatch.setattr(alarms, 'notify', notified)
    service = SimpleNamespace(told={}, alarm_recipients=lambda *a: [])
    Service.needs_human(service, seat)
    assert notified.call_args.args[3:5] == (reason, f'{name} obstructed, {reason}')
    facts = watch.Facts('ok', 0, 0, 0, needs_human=[name], seat_holds=[f'{name}: {reason}'])
    line = headlines.status_line(facts)
    assert name in line and 'pool local' in line and 'release-qualify-route' in line
    if seat.launched() is not None:
        deliver = Mock(return_value='generated delivery')
        delivery = SimpleNamespace(attempts=SimpleNamespace(last_results=lambda name: {}), _deliver_current=deliver)
        assert Service._deliver_claimed(delivery, seat, [SimpleNamespace(id='generated')]) == 'generated delivery'
        deliver.assert_called_once()
        down = Mock(return_value='generated down')
        monkeypatch.setattr(seat, '_down', down)
        assert seat.down() == 'generated down'
        down.assert_called_once()


@pytest.mark.parametrize('replacement', [None, 'former', 'changed path'])
def test_closed_fresh_start_needs_the_exact_promoted_pin(world, replacement):
    hand = make_hand(world)
    close_release(world, former_declared=True)
    declaration = world.ship.file.read_text().split('[programs.opencode]')[0]
    if replacement:
        pin = world.pins['stable' if replacement == 'former' else 'candidate']
        path = pin.program_path if replacement == 'former' else 'different/opencode'
        declaration += f'[programs.opencode]\npath = "runtime/programs/{path}"\nsha256 = "{pin.sha256}"\n'
    update_declaration(world, declaration)
    seat = seats.Seat(world.ship, seats.replace(world.ship.seat(hand.name), role='hand'), None)
    assert getattr(seat.harness, 'program_pin', None) is None
    with pytest.raises(rollout.FreshRouteHeld, match='pool local; restore the exact promoted artifact'):
        seat._adapter_for(seat.spec)
    reason = rollout.fresh_start_hold(seat)
    holds = {}
    rollout.status(world.ship, seats=[seat], seat_holds=holds)
    assert holds == {'other': reason}


def test_closed_status_names_the_remedy_for_an_unapproved_alternate_pool(world):
    hand = make_hand(world)
    close_release(world, former_declared=True)
    text = ship.edit(world.ship.file.read_text(), 'seats.other', 'pool', ['local', 'alternate'])
    text += '\n[pools.alternate]\nprovider = "local"\nendpoint = "http://127.0.0.1:10/v1"\n'
    update_declaration(world, text)
    assert world.ship.seat(hand.name).pools == ('local', 'alternate')
    assert rollout.fresh_start_hold(hand) is None
    assert any(line.startswith('other: ') and 'pool alternate' in line
               and 'qd release-qualify-route other alternate fixture' in line
               for line in detailed_release_reasons(world))


@pytest.mark.parametrize('interrupted', [False, True], ids=['failed', 'unresolved'])
@pytest.mark.parametrize('former_declared', [True, False], ids=['former-declared', 'former-removed'])
def test_explicit_route_qualification_records_one_immediate_attempt(world, monkeypatch, interrupted, former_declared):
    from contextlib import contextmanager
    from datetime import UTC, datetime

    from quarterdeck import cli, daily_live, release_qualification
    from quarterdeck.harness import opencode_cases

    close_release(world, former_declared=former_declared)
    declaration = ship.edit(world.ship.file.read_text(), 'seats.other', 'role', 'hand')
    declaration = ship.edit(declaration, 'pools.local', 'endpoint', 'http://127.0.0.1:10/v1')
    update_declaration(world, declaration)
    seat = seats.Seat(world.ship, world.ship.seat('other'), None)
    state = rollout._state(world.ship, PROGRAM)
    candidate = seats.replace(Release(**state['pair']['qualification']['candidate']['release']), contract='1' * 64)
    monkeypatch.setattr(opencode_cases, 'contract', lambda: candidate.contract)
    monkeypatch.setattr(opencode_release, '_contract', lambda: candidate.contract)
    monkeypatch.setattr(opencode_release, 'declared_release', lambda ship, digest: candidate)
    monkeypatch.setattr(opencode_rollout, 'witness_contract', lambda: '0' * 64)
    world.proof.unlink()
    (world.witness / 'receipt.json').unlink()
    assert 'qd release-qualify-route other local fixture' in rollout.fresh_start_hold(seat)
    runs, measured = [], []
    successful = False
    day = 4

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 12, day, 17, tzinfo=UTC).astimezone(tz)

    @contextmanager
    def driver(copied, tmux, release, executable, env):
        assert release == candidate and copied.pool('local').endpoint == 'http://127.0.0.1:10/v1'

        def measure(case, *args):
            measured.append(case)
            return b'generated fixed case'

        yield None, measure

    def invoke(origin, program, scratch, qd, *, exercise, after_teardown, artifact, pool_name, stopped_at=None):
        assert pool_name == 'local' and artifact == world.pins['candidate']
        runs.append(pool_name)
        if successful:
            exercise(origin, None, None, {})
        else:
            route = release_qualification.route_scope(origin.pool(pool_name))
            key = release_qualification._fixed_key(candidate, route)
            with _campaign(origin.runtime, candidate, key, fixed=True) as folder:
                recorded = json.loads((folder.path / 'state.json').read_text())
            assert recorded['result'] == 'attempting' and recorded['failures'] == 1
            assert recorded['used_date'] == '2026-12-04' and recorded['pool_route'] == route
            assert 'after the current qualification claim finishes' in command()
            assert runs == ['local']
            if interrupted:
                raise KeyboardInterrupt
        after_teardown(True)
        return daily_live.CheckRun(program, 0 if successful else 1, '')

    monkeypatch.setattr(cli, 'load_ship', lambda args: world.ship)
    monkeypatch.setattr(cli, 'seat_of', lambda ship, name: seat)
    monkeypatch.setattr('quarterdeck.tended_access.caller', lambda: None)
    monkeypatch.setattr(release_qualification, 'datetime', Clock)
    monkeypatch.setattr(opencode_cases, 'driver', driver)
    monkeypatch.setattr(daily_live, 'invoke', invoke)
    args = SimpleNamespace(seat=seat.name, pool='local', proof='fixture')
    command = lambda: cli.cmd_release_qualify_route(args)
    with pytest.raises(rollout.Held, match='exact completed wave'):
        rollout.qualify_route(seat, 'local', 'other-wave')
    assert not runs
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            command()
        assert 'has an unresolved attempt' in (outcome := command())
    else:
        assert 'its one attempt did not pass' in (outcome := command())
    assert runs == ['local']
    day += 1
    assert command() == outcome and runs == ['local']
    assert rollout.fresh_start_hold(seat)

    candidate = seats.replace(candidate, contract='0' * 64)
    successful = True
    with rollout._claim(world.ship, PROGRAM):
        assert 'after the current release wave claim finishes to record approval' in command()
    assert rollout.fresh_start_hold(seat)
    assert 'qualified pool local' in command() and runs == ['local', 'local']
    assert measured == list(opencode_cases.CASES)
    assert 'already qualified' in command() and len(runs) == 2
    assert seat._adapter_for(seat.spec).program_pin == world.pins['candidate']
    review = rollout._route_review(state, seat.pool)
    with rollout._folder(world.ship.runtime, PROGRAM, 'fresh-qualification') as directory:
        approval = directory.path / rollout._route_review_file(review)
        saved = json.loads(approval.read_text())
        write_proof(approval, {**saved, 'release': {**saved['release'], 'bundle_digest': world.pins['stable'].sha256}})
    assert 'the saved approval is unreadable or differs' in rollout.fresh_start_hold(seat)
    assert 'qualified pool local' in command() and len(runs) == 2  # reread the exact successful fixed receipt
    candidate = seats.replace(candidate, contract='2' * 64)
    assert rollout.fresh_start_hold(seat) is None
    assert 'already qualified' in command() and len(runs) == 2
    normal = seats.Seat(world.ship, world.ship.seat('other'), None)
    assert normal.harness.program_pin == world.pins['candidate']
    changed = ship.edit(world.ship.file.read_text(), 'pools.local', 'endpoint', 'http://127.0.0.1:11/v1')
    update_declaration(world, changed)
    assert rollout.fresh_start_hold(seats.Seat(world.ship, world.ship.seat('other'), None))


@pytest.mark.parametrize('former_declared', [True, False], ids=['former-declared', 'former-removed'])
def test_fresh_only_service_passes_do_not_hash_and_normal_up_verifies_bundle(world, monkeypatch, former_declared):
    from quarterdeck import carriage, endpoint, watch
    from quarterdeck.harness import opencode_cases

    make_hand(world)
    close_release(world, former_declared=former_declared)
    monkeypatch.setattr(opencode_cases, 'contract', lambda: '0' * 64)
    update_declaration(world, ship.edit(world.ship.file.read_text(), 'seats.other', 'role', 'hand'))
    terminal = SimpleNamespace(pane=lambda *a: None, launchable=lambda: None)
    hashed = Mock(wraps=program_bundle.bundle_digest)
    monkeypatch.setattr(program_bundle, 'bundle_digest', hashed)
    window = Mock(side_effect=InterruptedError('generated window boundary'))
    monkeypatch.setattr(seats.Seat, '_open_window', window)
    monkeypatch.setattr(endpoint, 'choose', lambda pool, model: endpoint.Choice('local', model, 32768, 2048))
    monkeypatch.setattr(carriage, 'misfit', lambda *a, **kw: None)
    service = SimpleNamespace(ship=world.ship, tmux=terminal, runtime=world.ship.runtime)
    for _ in range(3):
        resolved = Service.resolved_seats(service)
        assert any(seat.name == 'other' and seat.harness.program_pin == world.pins['candidate'] for seat in resolved)
        watch.status_reading(world.ship, terminal)
    hashed.assert_not_called()
    hand = seats.Seat(world.ship, world.ship.seat('other'), terminal)
    with pytest.raises(InterruptedError, match='generated window boundary'):
        hand.up(resume=False)
    assert hashed.call_count == 2
    assert window.call_args.args[0][0] == str(world.pins['candidate'].path)



def test_start_waits_for_the_release_recovery_step(world, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    world.request('worker')
    other = world.workers['other']
    entered, contended, release = Event(), Event(), Event()
    original = rollout._close_if_complete
    original_sleep = rollout.ship_locks.time.sleep

    def recovery_step(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)

    def waiting(delay):
        contended.set()
        original_sleep(delay)

    monkeypatch.setattr(rollout, '_close_if_complete', recovery_step)
    monkeypatch.setattr(rollout.ship_locks.time, 'sleep', waiting)

    ordinary = seats.Seat(world.ship, other.spec, None)
    monkeypatch.setattr(ordinary, '_start', lambda *args, **kwargs: ordinary.harness.program_pin)
    with ThreadPoolExecutor(max_workers=2) as pool:
        recovering = pool.submit(rollout.recover, world.service)
        try:
            assert entered.wait(10)
            starting = pool.submit(ordinary._up)
            assert contended.wait(10)
            assert not starting.done()
        finally:
            release.set()
        recovering.result(timeout=10)
        assert starting.result(timeout=10) == world.pins['stable']


def test_expired_start_wait_names_the_exact_move(world, monkeypatch):
    other = world.workers['other']
    monkeypatch.setattr(rollout.ship_locks, 'WAIT', 0)
    with rollout._claim(world.ship, PROGRAM, activity='opencode release move generated-promotion for worker'):
        with pytest.raises(rollout.Held, match='other: waited 0s for opencode release move generated-promotion for worker'):
            with rollout.launch_scope(other):
                pytest.fail('held release lock was acquired')



def test_managed_launch_retains_release_without_changing_legacy_launch_shape(world):
    from quarterdeck import provenance, trusted_files

    other = world.workers['other']
    launched = seats.replace(other.launched(), provider_route=provenance.provider_route(other.pool))
    record = other.trusted / trusted_files.LAUNCH
    launched.write(record)
    assert 'release_artifact' not in seats.parse_launch(record.read_text(), 'other')
    ordinary = seats.Seat(world.ship, other.spec, None)
    restored = ordinary.launched()
    assert restored.release_artifact == rollout._binding(world.pins['stable'])
    provenance.remember_launch(other.trusted, other.path, restored)
    assert provenance.retained_release(other.trusted, other.path, PROGRAM) == restored.release_artifact


def test_closed_wave_uses_loaded_declaration_when_edit_is_malformed(world):
    from quarterdeck.service import ship_file_stamp

    complete_canary(world)
    world.request('person', canary=False)
    world.request('other', canary=False)
    assert promote_candidate(world)['closed']['outcome'] == 'complete'
    world.service.ship_stamp = ship_file_stamp(world.ship)
    world.ship.file.write_text('[malformed')
    worker = seats.Seat(world.ship, world.ship.seat('worker'), None)
    assert worker.harness.program_pin == world.pins['candidate']
    with pytest.raises(ship.ShipError):
        Service.refresh_ship(world.service)
    assert world.service.ship is world.ship



def test_snapshot_excludes_seats_already_down_or_on_another_program(world):
    mark_down(world, 'other')
    world.workers['person'].spec = seats.replace(world.workers['person'].spec, harness='fake')
    complete_canary(world)
    state = rollout._state(world.ship, PROGRAM)
    assert state['participants'] == {'worker': None}
    assert state['ready_to_close']['command'] == state['canary']['confirmed_by']
    assert not state.get('closed')
    assert promote_candidate(world)['closed']['outcome'] == 'complete'


@pytest.mark.parametrize('missing', ['stable', 'candidate'])
def test_open_wave_missing_declaration_holds_starts_and_keeps_status_readable(world, missing):
    from quarterdeck import watch

    world.request('worker')
    saved = rollout._state(world.ship, PROGRAM)
    declaration = world.ship.file.read_text()
    base, artifacts = declaration.split('[programs.opencode]')
    stable, candidate = artifacts.split('[programs.opencode.candidate]')
    if missing == 'candidate':
        update_declaration(world, base + '[programs.opencode]' + stable)
    else:
        update_declaration(world, base + '[programs.opencode]' + candidate)
    tmux = SimpleNamespace(pane=lambda name: None, socket='generated', sessions=lambda: [])
    real = seats.Seat(world.ship, world.ship.seat('worker'), tmux)
    assert real.harness.name == PROGRAM
    facts = watch.facts(world.ship, tmux, login=[], walls=[])
    assert 'worker' in facts.needs_human
    assert any(PROGRAM in reason and 'missing from the ship declaration' in reason for reason in facts.release_failures)
    events = list(world.events)
    with pytest.raises(rollout.Held, match='missing from the ship declaration'):
        real._up()
    assert 'delivery held' in Service._deliver_claimed(world.service, world.workers['worker'], [])
    rollout.recover(world.service)
    assert world.events == events and rollout._state(world.ship, PROGRAM) == saved
    update_declaration(world, declaration)
    assert rollout.launch_held(world.workers['worker']) is None
    assert rollout.selected_pin(world.ship, PROGRAM, 'worker') == world.pins['candidate']
    order = world.continuation('worker', 'restored-declaration')
    assert 'stable' in world.request('worker', 'stable', after=order)


@pytest.mark.parametrize('origin', ['stable', 'candidate'])
@pytest.mark.parametrize('interruption', ['after launch', 'before fresh launch'])
def test_changed_history_fresh_review_carries_open_work_without_automatic_retry(world, monkeypatch, origin, interruption):
    worker, review, _ = hold_canary(world, origin)
    original_record = worker.path
    with database_connection(original_record) as conn:
        user(conn, 'changed-history', 'root', 30, 'Generated additional history')
    original_bytes = original_record.read_bytes()
    work = world.service.store.new('order', 'ship', 'worker', 'Generated open work for fresh start')
    before = list(world.events)
    with pytest.raises(rollout.Held, match='native history changed.*--fresh'):
        wave_review(world, 'release-settle', **review)
    with monkeypatch.context() as blocked:
        blocked.setattr(relaunch_intent, 'held', lambda seat: 'ordinary lifecycle hold')
        with pytest.raises(rollout.Held, match='ordinary lifecycle hold'):
            wave_review(world, 'release-settle', **review, fresh=True)
    hidden = original_record.with_suffix('.retained-for-test')
    original_record.rename(hidden)
    with pytest.raises(rollout.Held, match='requires the retained original record'):
        wave_review(world, 'release-settle', **review, fresh=True)
    hidden.rename(original_record)
    assert worker.launched() is None and world.events == before
    worker.interruption = interruption
    with pytest.raises(KeyboardInterrupt):
        wave_review(world, 'release-settle', **review, fresh=True)
    attempted = list(world.events)
    rollout.recover(world.service)
    rollout.recover(world.service)
    assert world.events == attempted
    if interruption == 'before fresh launch':
        assert worker.launched() is None and rollout.launch_held(worker)
        with pytest.raises(rollout.Held, match='this review already recorded a start'):
            wave_review(world, 'release-settle', **review, fresh=True)
        worker.interruption = None
        world.service.request_path = Path('second-fresh-review.json')
        assert 'fresh conversation' in Service.answer(world.service, dict(kind='release-settle', proof='fixture',
            reason='Reviewed the interrupted generated start', fresh=True, **review))
    assert worker.launched().resume is None and worker.path != original_record
    assert worker.carried == [work.id]
    assert original_record.read_bytes() == original_bytes
    assert rollout.selected_pin(world.ship, PROGRAM, 'worker') == world.pins[origin]
    state = rollout._state(world.ship, PROGRAM)
    assert state['last_settlement']['fresh'] is True and state['canary']['orders'] == []
    assert not rollout.launch_held(worker)


def test_held_move_routes_a_single_existing_alarm_and_in_flight_move_does_not(world):
    from quarterdeck import alarms

    worker, _, _ = hold_canary(world, 'stable')
    service = world.service
    service.told = {}
    service.resolved_seats = lambda: [worker]
    service.needs_human = Service.needs_human.__get__(service)
    service.alarm_recipients = lambda *args: ['other']
    holds, details = {}, []
    with rollout._claim(world.ship, PROGRAM):
        rollout.status(world.ship, seat_holds=holds, details=details)
        assert not holds and 'in flight' in details[0]
        Service.deliveries(service)
        assert not alarms.path(world.ship.runtime, worker.name, 'human').exists()

    rollout.status(world.ship, seat_holds=holds, details=details)
    assert 'needs a human' in holds[worker.name] and 'held' in details[-1]
    Service.deliveries(service)
    Service.deliveries(service)
    alarm = alarms.load(world.ship.runtime, worker.name, 'human')
    assert alarm['key'] == holds[worker.name]
    assert len(alarm['reports']) == len(alarm['published']) == 1
