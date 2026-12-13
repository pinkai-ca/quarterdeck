"""Synthetic worker launches, real joins and publication. No provider, program process or tmux server."""

from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from quarterdeck import cli, compaction, program_rollout, record_owner, seat as seats, ship as ships, trusted_files
from quarterdeck.harness import admission_keys as keys, claude, claude_admission as forms
from quarterdeck.harness import claude_default_eligibility as policy, claude_eligibility as eligibility
from quarterdeck.harness import claude_publication as publication, claude_trial_proof as proof
from quarterdeck.harness import claude_worker_compaction_trial as trial, resume_target, scratch
from quarterdeck.tmux import Pane
from tests.compaction_shapes import Native
from tests.unit import test_claude_publication as pub
from tests.unit.test_claude_default_eligibility import _admission_lines
from tests.unit.test_compactions_incremental import candidate_boundary

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def prepare(tmp_path, monkeypatch, *, daily=False, select=True, wave=True):
    world = pub.prepare(tmp_path, monkeypatch, 1 if daily else 2, first_wave=wave, entry='daily' if daily else None)
    ship = world.origin
    ship.file.write_text(ship.file.read_text() + """
[sessions.office]
human = true
[seats.worker]
harness = "claude"
role = "worker"
session = "crew"
pool = ["subscription"]
[seats.other]
harness = "claude"
role = "worker"
session = "crew"
pool = ["subscription"]
[seats.private]
harness = "claude"
role = "worker"
session = "office"
pool = ["subscription"]
""")
    ships.commit(ship.folder, ['ship.toml'], 'Declare synthetic workers')
    world.origin = ships.load(ship.folder)
    world.baseline = world.origin.program_pins['claude']
    if select:
        trial.declare_seat(world.origin, 'worker')
        world.origin = ships.load(ship.folder)
    return world


def launch(ship, monkeypatch, name='worker', *, resume=None, session='synthetic', on_open=None):
    tmux = SimpleNamespace(pane=lambda _ident: None)
    seat = seats.Seat(ship, ship.seat(name), tmux, launching=True)
    pin = seat.harness.program_pin
    version = publication.releases._active_version(pin)
    native = resume
    target = resume_target.Target(native.conversation, native.path) if native else None

    def open_window(argv, env, path, attempt=None):
        nonlocal native
        assert argv[0] == str(pin.verified())
        if on_open:
            on_open()
        if native is None:
            native = Native(seat.home / 'projects' / 'synthetic' / (session + '.jsonl'), 'claude', session)
        else:
            native.begin()
        native.rows[-1]['version'] = version
        native.finish()
        return Pane('%1', 'crew', name, 101, 80, 24, False, False, None)

    monkeypatch.setattr(seat, '_open_window', open_window)
    monkeypatch.setattr(seat, '_survives', lambda *args: None)
    monkeypatch.setattr(seat, '_require_record_route', lambda *args: None)
    monkeypatch.setattr(seats, 'process_start', lambda pid: str(pid))
    monkeypatch.setattr(seats, 'process_alive', lambda *args: False)
    monkeypatch.setattr(claude.ClaudeHarness, 'build_home', lambda *args: None)
    monkeypatch.setattr(scratch, 'VARIABLE', 'QD_SYNTHETIC_SCRATCH')
    observation = SimpleNamespace(version=version, guard=lambda *args: {})
    seat._up(resume=resume is not None, target=target, observation=(observation, None))
    assert seat.launched().argv[0] == str(pin.path)
    assert seat.record() == native.path
    return seat, native


def boundary(world, native, **changes):
    row = candidate_boundary(native, 'auto')
    row.update(version=world.candidate.version)
    row.update(changes)
    native.flush()
    return row


def bindings(seat, record):
    ship = seat.ship
    bound = seat.harness.binding(record)
    ref = keys.reference(ship)
    live = seat.launched(), seat.lookup_record()
    job = dict(runtime=str(ship.runtime), admission=ref, trial=keys.trial_job(ship))
    saved = keys.job_ship(job)
    assert keys.saved_binder(ship.runtime, ref, seat.trusted, *live, ship=saved)(record) == bound
    for reader in (keys.service_attribution_release(ship, [seat]),
                   keys.attribution_release(ship.runtime, ref, {seat.trusted: live}, ship=saved)):
        assert reader.binding('claude', record, {seat.trusted}) == bound
        assert reader.binding('claude', record, {seat.trusted, seat.trusted.parent}) == eligibility.UNBOUND
    owned = record_owner.Owned(record, 'claude', seat.harness)
    framework, mark = keys.accounting_keys(seat, owned, {'claude': ['reader']}, ('claude', 1))
    if bound.key:
        assert framework[-1] == mark[-1] == bound.key
    return bound


def test_only_the_declared_worker_and_only_the_new_boundary(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    original = (world.target / 'admission.json').read_bytes()
    seat, native = launch(world.origin, monkeypatch)
    other, foreign = launch(world.origin, monkeypatch, 'other')
    assert other.harness.program_pin == world.baseline
    assert seat.harness.program_pin.sha256 == world.digest
    assert seat.launched().program_evidence == dict(sha256=world.digest, prefix=None)
    boundary(world, foreign)
    before = bindings(seat, native.path)
    assert before.gates == eligibility.admitted_gates(forms.resolve(world.origin.runtime, world.digest, world.identity))
    assert trial.GATE not in before.gates and not other.harness.binding(foreign.path).key
    assert 'count unknown' in compaction.status(seat)
    assert {line.split(': ')[1] for line in _admission_lines(seat)} == {
        'remote-wake', 'model', 'effort', 'terminal-overload', 'usage-refusal', 'reactive-compact'}
    assert pub.publish(world).state == 'held'
    assert not (world.record / 'claim.json').exists()
    boundary(world, native)
    after = bindings(seat, native.path)
    assert after == replace(before, gates=before.gates | {trial.GATE})
    assert not any(trial.GATE in line for line in _admission_lines(seat))
    assert seat.harness.compactions(native.path).count == 1
    native.begin()
    native.finish()
    boundary(world, native)
    assert seat.harness.compactions(native.path).count == 2
    assert (world.target / 'admission.json').read_bytes() == original
    assert policy.decide(forms.resolve(world.origin.runtime, world.digest, world.identity)).first_wave


@pytest.mark.parametrize('damage', ['shape', 'session', 'version', 'digest', 'duplicate', 'missing', 'early'])
def test_unproved_boundary_does_not_lift(tmp_path, monkeypatch, damage):
    world = prepare(tmp_path, monkeypatch)
    seat, native = launch(world.origin, monkeypatch)
    changes = {'shape': dict(extra=True), 'session': dict(sessionId='other'), 'version': dict(version='2.1.331'),
               'early': dict(timestamp='2001-01-01T00:00:00+00:00')}
    boundary(world, native, **changes.get(damage, {}))
    side = seat.trusted / proof.SIDE
    if damage == 'digest':
        journal = seat.trusted / trusted_files.LAUNCHES
        journal.write_text(journal.read_text().replace(world.digest, '0' * 64))
    if damage == 'duplicate':
        side.write_bytes(side.read_bytes() * 2)
    if damage == 'missing':
        side.unlink()
    assert trial.GATE not in seat.harness.binding(native.path).gates
    assert pub.publish(world).state == 'held'
    assert not (world.record / 'claim.json').exists()


@pytest.mark.parametrize('name', ['pike', 'private', 'desk'])
def test_refuse_non_workers_and_human_sessions(tmp_path, monkeypatch, name):
    world = prepare(tmp_path, monkeypatch, select=False)
    before = world.origin.file.read_bytes()
    with pytest.raises(ships.ShipError):
        trial.declare_seat(world.origin, name)
    assert world.origin.file.read_bytes() == before


def test_return_and_same_pair_reselection_do_not_reuse_the_launch(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    ship = world.origin
    seat, native = launch(ship, monkeypatch)
    boundary(world, native)
    assert trial.GATE in seat.harness.binding(native.path).gates
    (ship.folder / 'other').write_text('unrelated')
    ships._git(ship.folder, 'add', 'other')
    assert cli.main(['--ship', str(ship.folder), 'claude-compaction-trial', 'return']) == 0
    assert ships._git(ship.folder, 'diff', '--cached', '--name-only') == 'other'
    returned = ships.load(ship.folder)
    assert returned.compaction_trial is None
    assert program_rollout.selected_pin(returned, 'claude', 'worker') == world.baseline
    assert trial.GATE not in seat.harness.binding(native.path).gates
    assert cli.main(['--ship', str(ship.folder), 'claude-compaction-trial', 'seat', 'worker']) == 0
    again = ships.load(ship.folder)
    assert again.compaction_trial.generation != ship.compaction_trial.generation
    assert pub.publish(world).state == 'held'


@pytest.mark.parametrize('daily', [False, True])
def test_publish_rotate_and_revert(tmp_path, monkeypatch, daily):
    world = prepare(tmp_path, monkeypatch, daily=daily)
    seat, native = launch(world.origin, monkeypatch)
    boundary(world, native)
    if daily:
        _, _, calls = pub.daily_verifier(world, monkeypatch)
        result = publication.publish_daily(world.origin, world.digest, world.identity)
        assert calls and not world.checked
    else:
        result = pub.publish(world)
        assert world.checked
    assert result.state == 'published', result
    ship = ships.load(world.origin.folder)
    claim = json.loads((world.record / 'claim.json').read_text())
    assert claim['compaction']['instance']['trial']['generation'] == world.origin.compaction_trial.generation
    assert publication.published_for(ship, world.digest, world.identity, world.review)
    for name in ship.seats:
        assert program_rollout.selected_pin(ship, 'claude', name) == ship.program_pins['claude']
    trial.return_trial(ship)
    assert publication._head(ship) == result.commit
    other, second = launch(ship, monkeypatch, 'other', session='another')
    assert trial.GATE in bindings(other, second.path).gates
    (seat.trusted / trusted_files.LAUNCH).unlink()
    assert trial.GATE in other.harness.binding(second.path).gates
    raw = native.path.read_bytes()
    native.path.write_bytes(raw.replace(b'Conversation compacted', b'Conversation corrupt!!'))
    assert trial.GATE not in other.harness.binding(second.path).gates
    native.path.write_bytes(raw)
    assert publication.revert(ship, result.commit).state == 'reverted'
    assert not publication.published_for(ship, world.digest, world.identity, world.review)
    old = ships.load(ship.folder)
    assert program_rollout.selected_pin(old, 'claude', 'worker').trial == old.compaction_trial
    assert program_rollout.selected_pin(old, 'claude', 'other') == world.baseline
    assert trial.GATE not in other.harness.binding(second.path).gates


def test_resume_requires_a_new_boundary_after_the_proved_prefix(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    seat, native = launch(world.origin, monkeypatch)
    boundary(world, native)
    assert trial.GATE in seat.harness.binding(native.path).gates
    size = native.path.stat().st_size
    monkeypatch.setattr(seats.Seat, '_reseed_for_launch', lambda *args: None)
    resumed, _ = launch(world.origin, monkeypatch, resume=native)
    assert resumed.launched().program_evidence['prefix']['length'] == size
    assert trial.GATE not in resumed.harness.binding(native.path).gates
    assert pub.publish(world).state == 'held'
    boundary(world, native)
    assert trial.GATE in resumed.harness.binding(native.path).gates
    assert resumed.harness.compactions(native.path).count == 2
    native.path.write_bytes(native.path.read_bytes().replace(b'Synthetic task', b'Synthetic TASK', 1))
    assert trial.GATE not in resumed.harness.binding(native.path).gates


def test_reselection_while_starting_keeps_the_captured_generation(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    ship = world.origin
    seat, native = launch(ship, monkeypatch, on_open=lambda: trial.declare_seat(ship, 'worker'))
    boundary(world, native)
    assert json.loads((seat.trusted / proof.SIDE).read_text())['trial']['generation'] == ship.compaction_trial.generation
    assert pub.publish(world).state == 'held'
    assert not (world.record / 'claim.json').exists()


def test_changed_proof_during_review_then_success_on_new_generation(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    seat, native = launch(world.origin, monkeypatch)
    boundary(world, native)
    verify = world.verifier.verify_locked

    def change(*args, **kwargs):
        hashes = verify(*args, **kwargs)
        native.path.write_bytes(native.path.read_bytes().replace(b'Conversation compacted', b'Conversation corrupt!!'))
        return hashes

    with monkeypatch.context() as patch:
        patch.setattr(world.verifier, 'verify_locked', change)
        assert pub.publish(world).state == 'held'
    assert world.checked and not (world.record / 'claim.json').exists()
    trial.declare_seat(world.origin, 'other')
    new = ships.load(world.origin.folder)
    assert new.compaction_trial.generation != world.origin.compaction_trial.generation
    second, next_record = launch(new, monkeypatch, 'other')
    boundary(world, next_record)
    assert pub.publish(world).state == 'published'


def test_interrupted_after_claim_does_not_grant_a_published_lift(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    _, native = launch(world.origin, monkeypatch)
    boundary(world, native)

    def stop(*args):
        raise pub.Interrupted()

    with monkeypatch.context() as patch:
        patch.setattr(ships, 'set_values', stop)
        with pytest.raises(pub.Interrupted):
            pub.publish(world)
    assert 'compaction' in json.loads((world.record / 'claim.json').read_text())
    assert pub.publish(world).state == 'held'
    assert (world.record / 'aborted.json').is_file()
    assert not publication.published_for(world.origin, world.digest, world.identity, world.review)


def test_ordinary_eligible_candidate_is_not_a_trial(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch, select=False, wave=False)
    with pytest.raises(ships.ShipError, match='first wave'):
        trial.declare_seat(world.origin, 'worker')


def test_only_write_command_stages_and_return_works_for_a_stale_trial(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    ship = world.origin
    pin = program_rollout.selected_pin(ship, 'claude', 'worker')
    pin.path.unlink()
    assert program_rollout.selected_pin(ship, 'claude', 'worker') == pin
    assert not pin.path.exists()
    with pytest.raises(ships.ProgramPinError):
        publication._readback(ship, world.baseline)
    (world.target / 'admission.json').unlink()
    assert program_rollout.selected_pin(ship, 'claude', 'worker') == world.baseline
    trial.return_trial(ship)
    assert ships.load(ship.folder).compaction_trial is None


def test_published_gate_is_independent_of_the_next_trial(tmp_path, monkeypatch):
    from hashlib import sha256
    from tests.unit import test_claude_release_binding as releases

    world = prepare(tmp_path, monkeypatch)
    _, native = launch(world.origin, monkeypatch)
    boundary(world, native)
    assert pub.publish(world).state == 'published'
    ship = ships.load(world.origin.folder)
    other, own = launch(ship, monkeypatch, 'other')
    assert trial.GATE in other.harness.binding(own.path).gates
    first = forms.resolve(ship.runtime, world.digest, world.identity)
    next_artifact = forms.Artifact('2.1.1000', sha256(b'b').hexdigest())
    observations = []
    for item in first.observations:
        artifact = first.candidate if forms.BY_NAME[item.name].step in forms.BASELINE_STEPS else next_artifact
        observations.append(replace(item, version=artifact.version, sha256=artifact.sha256))
    second = forms.Admission(next_artifact, first.candidate, 'e' * 64, tuple(observations))
    releases.published(ship.runtime, second)
    candidate = publication.releases.Candidate(next_artifact.version, 'linux-x64', next_artifact.sha256, 1,
                                               second.manifest_sha256)
    staged = ship.folder / candidate.path
    staged.parent.mkdir(mode=0o700)
    staged.write_bytes(b'b')
    staged.chmod(0o500)
    staged.parent.chmod(0o500)
    with publication.releases._directory(ship.runtime) as root, publication.releases._state_folder(root) as source:
        publication.releases._write_state(source, publication.releases.State(
            result='staged', version=candidate.version, pending=candidate.receipt()))
    assert program_rollout.selected_pin(ship, 'claude', 'worker') == ship.program_pins['claude']
    trial.declare_seat(ship, 'worker')
    again = ships.load(ship.folder)
    assert program_rollout.selected_pin(again, 'claude', 'worker').sha256 == next_artifact.sha256
    assert program_rollout.selected_pin(again, 'claude', 'other') == ship.program_pins['claude']
    existing = seats.Seat(again, again.seat('other'), None)
    assert trial.GATE in existing.harness.binding(own.path).gates
    trial.declare_seat(again, 'other')
    selected = ships.load(ship.folder)
    monkeypatch.setattr(seats.Seat, '_reseed_for_launch', lambda *args: None)
    resumed, _ = launch(selected, monkeypatch, 'other', resume=own)
    current = resumed.harness.binding(own.path)
    assert current.sha256 == next_artifact.sha256 and trial.GATE not in current.gates
    assert 'count unknown' in compaction.status(resumed)
    row = candidate_boundary(own, 'auto')
    row['version'] = next_artifact.version
    own.flush()
    assert trial.GATE in resumed.harness.binding(own.path).gates
    trial.return_trial(selected)
    restored = ships.load(ship.folder)
    assert trial.GATE in seats.Seat(restored, restored.seat('worker'), None).harness.binding(native.path).gates
    later = replace(world.baseline, sha256='e' * 64)
    changed = replace(ship, program_pins={'claude': later})
    assert program_rollout.selected_pin(changed, 'claude', 'worker') == later


def test_published_range_reuse_lasts_one_reading_and_observes_replacement(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    _, native = launch(world.origin, monkeypatch)
    boundary(world, native)
    assert pub.publish(world).state == 'published'
    ship = ships.load(world.origin.folder)
    other, own = launch(ship, monkeypatch, 'other')
    validate = publication.published_for
    calls = []

    def counted(*args):
        calls.append(args[1])
        return validate(*args)

    monkeypatch.setattr(publication, 'published_for', counted)
    with keys.proof_pass():
        for _ in range(2):
            assert trial.GATE in other.harness.binding(own.path).gates
        assert calls == [world.digest]
    with keys.proof_pass():
        assert trial.GATE in other.harness.binding(own.path).gates
        assert calls == [world.digest] * 2
        copy = native.path.with_suffix('.new')
        copy.write_bytes(native.path.read_bytes())
        copy.replace(native.path)
        assert trial.GATE not in other.harness.binding(own.path).gates


def test_a_notification_retry_cannot_certify_an_altered_claim(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    _, native = launch(world.origin, monkeypatch)
    boundary(world, native)

    def lost(*args, **kwargs):
        raise OSError('synthetic lost notice')

    with monkeypatch.context() as patch:
        patch.setattr(publication, '_announce', lost)
        assert pub.publish(world).state == 'held'
    claim_file = world.record / 'claim.json'
    claim = json.loads(claim_file.read_text())
    claim['compaction']['instance']['trial']['generation'] = '0' * 32
    pub.rewrite(claim_file, forms.canonical(claim))
    assert pub.publish(world).state == 'held'
    assert not (world.record / 'notified.json').exists()
    assert not publication.published_for(world.origin, world.digest, world.identity, world.review)


def test_dirty_declaration_is_preserved_on_return_and_cannot_lift(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    seat, native = launch(world.origin, monkeypatch)
    boundary(world, native)
    ship = world.origin
    dirty = ship.file.read_text() + '\n# unrelated change\n'
    ship.file.write_text(dirty)
    with pytest.raises(ships.ShipError):
        trial.return_trial(ship)
    assert ship.file.read_text() == dirty
    assert trial.GATE not in seat.harness.binding(native.path).gates
    assert pub.publish(world).state == 'held'
