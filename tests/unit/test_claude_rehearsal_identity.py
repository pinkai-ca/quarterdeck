"""Generated installations, discoveries and leases for the dormant Claude rehearsal."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
import json

import pytest

from quarterdeck import copy_state, release_chain as chain, release_daily_rehearsal as daily
from quarterdeck import release_rehearsal as rr
from quarterdeck.harness import claude_bounded_rehearsal as bounded, claude_rehearsal_identity as identity
from quarterdeck.harness import claude_release as releases
from tests.unit.test_claude_bounded_rehearsal import Cut, Lab, Seat

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def lab(tmp_path, monkeypatch):
    return Lab(tmp_path, monkeypatch)


def prepare(lab):
    return identity.prepare(lab.origin, lab.candidate, lab.look, bounded.chain_route())


@pytest.mark.parametrize('later', [False, True])
def test_only_the_original_saved_discovery_can_rehearse(tmp_path, monkeypatch, later):
    at = datetime(2030, 1, 1, 17, tzinfo=UTC)
    enter = daily.enter
    monkeypatch.setattr(bounded, 'now', lambda: at)
    monkeypatch.setattr(daily, 'enter', lambda *a, **kw: enter(*a, now=bounded.now, **kw))
    lab = Lab(tmp_path, monkeypatch, saved_discovery=True)
    runtime, pin = lab.origin.runtime, lab.origin.program_pins['claude']
    first = dict(program='claude', route=releases.DAILY_ROUTE, at=at.isoformat(),
                 day=at.date().isoformat(), batch='a' * 32)
    with releases._directory(runtime) as root, releases._state_folder(root) as folder:
        binding = releases._binding(first, 'staged', lab.candidate, pin, first)
        state = replace(releases._read_state(folder.path), look=first, binding=binding)
        releases._write_state(folder, state)
        lab.prepare()
        if later:
            releases._preserve_first(folder, state)
            tomorrow = at + timedelta(days=1)
            repeat = dict(first, day=tomorrow.date().isoformat(), at=tomorrow.isoformat(), batch='b' * 32)
            binding = releases._binding(repeat, 'duplicate', lab.candidate, pin, first)
            releases._write_state(folder, replace(state, used_date=repeat['day'], result='duplicate',
                                                  look=repeat, binding=binding))
    look = releases.daily_look(runtime, pin)
    assert look.at == at and (look.current_at > at) is later
    if later:
        with pytest.raises(rr.Refused, match='original verified discovery'):
            prepare(lab)
        assert chain.read(runtime, 'claude', lab.candidate.sha256) is None and not lab.events
    else:
        assert lab.enter().record.stage == chain.REHEARSED and len(lab.starts) == 2


@pytest.mark.parametrize('fault', ['unloaded', 'different', 'running', 'package', 'marker', 'commit', 'tree'])
def test_no_installation_by_rehash_or_selected_name_alone(lab, monkeypatch, fault):
    root = lab.origin.runtime / 'venv'
    if fault == 'unloaded':
        monkeypatch.setattr(identity.install, 'LOADED_COPY', None)
    elif fault == 'different':
        monkeypatch.setattr(identity.install, 'LOADED_COPY', dict(lab.fact, instance='d' * 32))
    elif fault == 'running':
        monkeypatch.setattr(identity.install, 'running_from', lambda _: False)
    elif fault == 'package':
        (root / 'lib/quarterdeck/install.py').write_text('# other package')
    elif fault == 'marker':
        (root / copy_state.MARKER).unlink()
    elif fault == 'commit':
        monkeypatch.setattr(rr, '_git', lambda *args: 'd' * 40)
    else:
        lab.tree = ''
    with pytest.raises(rr.Refused):
        lab.prepare()
    assert not lab.copies and not lab.starts and not identity._path(lab.origin, lab.candidate).exists()


@pytest.mark.parametrize('roles,captain,requested,accepted', [
    (['engineering'], 'lead', 'one', True), (['engineer'], 'lead', 'one', True),
    (['engineer', 'engineering'], 'lead', 'one', False), ([], 'lead', 'one', False),
    (['engineer'], 'one', 'one', False), (['engineer'], 'missing', 'one', False),
    (['engineer'], 'lead', 'lead', False),
])
def test_exact_declared_mapping(roles, captain, requested, accepted):
    seats = {name: NS(name=name, role=role) for name, role in zip(('one', 'two'), roles)}
    seats['lead'] = NS(name='lead', role='captain')
    origin = NS(seats=seats, release_qualification=NS(captain=captain))
    if accepted:
        assert identity.recipients(origin, requested) == (('engineering', 'one'), ('captain', 'lead'))
    else:
        with pytest.raises(rr.Refused):
            identity.recipients(origin, requested)


@pytest.mark.parametrize('after', [False, True])
def test_cut_around_first_binding_never_creates_a_claim(lab, monkeypatch, after):
    write = chain._durable

    def cut(place, name, value, *, exclusive):
        assert exclusive and name == 'identity.json'
        if after:
            write(place, name, value, exclusive=exclusive)
        raise Cut()

    with monkeypatch.context() as patch:
        patch.setattr(chain, '_durable', cut)
        with pytest.raises(Cut):
            lab.prepare()
    path = identity._path(lab.origin, lab.candidate)
    assert path.exists() is after and chain.read(lab.origin.runtime, 'claude', lab.candidate.sha256) is None
    if after:
        before = path.stat().st_ino, path.read_bytes()
    lab.prepare()
    if after:
        assert (path.stat().st_ino, path.read_bytes()) == before
    assert not lab.starts and not lab.events


@pytest.mark.parametrize('fault', ['missing', 'changed', 'batch', 'repeat', 'fence', 'tree', 'contract', 'orphan'])
def test_found_cannot_rebuild_or_replace_original_evidence(lab, monkeypatch, fault):
    lab.prepare()
    path = identity._path(lab.origin, lab.candidate)
    found = chain.Record('claude', lab.candidate.version, lab.candidate.sha256, lab.look.at.isoformat())
    with chain._locked(lab.origin.runtime, 'claude') as place:
        chain._write(place, found)
    assert prepare(lab).fields == json.loads(path.read_bytes())
    if fault == 'missing':
        path.unlink()
    elif fault == 'changed':
        path.write_text('{}')
    elif fault == 'batch':
        lab.discovery.batch = lab.discovery.current_batch = '2' * 32
    elif fault == 'repeat':
        lab.discovery.current_at += timedelta(days=1)
        lab.discovery.current_batch = '2' * 32
    elif fault == 'fence':
        lab.origin.file.write_bytes(lab.origin.file.read_bytes() + b'\n')
    elif fault == 'tree':
        lab.tree = 'd' * 40
    elif fault == 'orphan':
        with chain._locked(lab.origin.runtime, 'claude') as place:
            chain._durable(place, found.digest + '.rehearsing.done.json', {}, exclusive=True)
    else:
        monkeypatch.setattr(bounded, 'CONTRACT', 'changed-contract')
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(rr.Refused):
        prepare(lab)
    assert (path.read_bytes() if path.exists() else None) == before
    assert not lab.starts and not lab.events


@pytest.mark.parametrize('leg', [1, 2])
@pytest.mark.parametrize('fault', ['package', 'instance', 'entry', 'retirement'])
def test_disposable_identity_survives_through_retirement(lab, monkeypatch, fault, leg):
    up, down = Seat.up, Seat.down

    def drift(seat, *, resume):
        up(seat, resume=resume)
        if len(lab.starts) != leg:
            return
        folder = seat.ship.folder
        if fault == 'package':
            (folder / 'runtime/venv/lib/quarterdeck/install.py').write_text('# other package')
        elif fault == 'instance':
            lab.instances[folder] = 'f' * 32
            (folder / 'runtime/venv' / copy_state.MARKER).write_text(json.dumps(
                dict(commit=lab.fact['commit'], instance=lab.instances[folder])))
        elif fault == 'entry':
            path = seat.ship.program_pins['claude'].path
            other = path.with_suffix('.other')
            other.write_bytes(path.read_bytes())
            other.chmod(0o500)
            other.replace(path)

    def retire(seat):
        down(seat)
        if fault == 'retirement' and len(lab.starts) == leg:
            (seat.ship.runtime / 'venv' / copy_state.MARKER).unlink()

    monkeypatch.setattr(Seat, 'up', drift)
    monkeypatch.setattr(Seat, 'down', retire)
    assert lab.enter().record.stage == chain.HELD
    assert lab.closed == lab.copies and len(lab.starts) == leg
    assert not list(lab.root.glob(rr.LIVE_PREFIX + '*'))
    assert lab.enter().record.stage == chain.HELD and len(lab.starts) == leg


@pytest.mark.parametrize('fault', ['busy', 'orphan', 'unreadable'])
def test_prepare_requires_a_clear_journal(lab, fault):
    with chain._locked(lab.origin.runtime, 'claude') as place:
        if fault == 'busy':
            with pytest.raises(rr.Refused, match='busy'):
                lab.prepare()
        else:
            suffix = '.rehearsing.done.json' if fault == 'orphan' else '.json'
            chain._durable(place, lab.candidate.sha256 + suffix, {}, exclusive=True)
    if fault != 'busy':
        with pytest.raises(rr.Refused):
            lab.prepare()
    assert not identity._path(lab.origin, lab.candidate).exists()
    assert not lab.events


def save_hold(lab, pairs):
    at = lab.look.at.isoformat()
    record = chain.Record('claude', lab.candidate.version, lab.candidate.sha256, at, stage=chain.HELD,
                          hold=dict(stage=chain.FOUND, reason='incomplete discovery'),
                          timing=dict(recipients=dict(pairs), delivery_at=at, completed_at=None, alarms={}))
    with chain._locked(lab.origin.runtime, 'claude') as place:
        chain._write(place, record)
    return record


def test_finish_only_missing_recipient_without_adapter_or_new_binding(lab, monkeypatch):
    pairs = identity.recipients(lab.origin, 'engineer')
    record = save_hold(lab, pairs)
    deadline = chain.rehearsal_deadline(record)
    monkeypatch.setattr(bounded, 'now', lambda: lab.look.at)
    write = chain._durable
    args = lab.origin.runtime, 'claude', lab.candidate.sha256, daily.REPORT
    body = 'Generated rehearsal report'

    def interrupt(place, name, value, **kwargs):
        if name == 'captain.json':
            raise Cut()
        return write(place, name, value, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(chain, '_durable', interrupt)
        with pytest.raises(Cut):
            daily.deliver(*args, body, pairs)
    assert lab.messages() == [('engineer', body)]
    lab.fact['instance'] = '9' * 32
    reverse = tuple(reversed(pairs))
    with bounded._checked_settlement(lab.origin, record.digest, reverse, None, None, deadline=deadline):
        assert daily.deliver(*args, daily.saved_body(*args, reverse), reverse)
    assert sorted(lab.messages()) == [('engineer', body), ('pike', body)]
    assert chain.read(*args[:3]) == record
    assert not identity._path(lab.origin, lab.candidate).exists() and not lab.events


def test_both_active_readings_prove_the_bound_installation(lab):
    lab.prepare()
    assert lab.enter().record.stage == chain.REHEARSED
    versions = lab.result()['versions']
    proof = identity.installed(lab.origin)
    for side, folder in zip(bounded.SIDES, lab.copies, strict=True):
        assert versions[side]['live']['copy'] == identity.copy_proof(proof, lab.instances[folder])
        assert not folder.exists()
    assert versions['baseline']['live']['copy'] != versions['candidate']['live']['copy']


def test_lost_binding_after_save_stops_credit_and_still_delivers_the_hold(lab, monkeypatch):
    read = daily.saved_run

    def lost(result, program):
        saved = read(result, program)
        assert result.held is None and saved is not None
        identity._path(lab.origin, lab.candidate).unlink()
        return saved

    monkeypatch.setattr(daily, 'saved_run', lost)
    step = lab.enter()
    assert step.record.stage == chain.HELD and 'binding' in step.record.hold['reason']
    assert sorted(to for to, _ in lab.messages()) == ['engineer', 'pike']
    assert all('held at' in body for _, body in lab.messages())
    assert len(lab.starts) == 2 and lab.closed == lab.copies


@pytest.mark.parametrize('fault', ['binding', 'batch', 'pool', 'copy'])
def test_changed_evidence_at_settlement_holds_without_relaunch(lab, monkeypatch, fault):
    original = daily.deliver

    def drift(*args, **kwargs):
        sent = original(*args, **kwargs)
        if args[3] == daily.REPORT:
            if fault == 'binding':
                identity._path(lab.origin, lab.candidate).unlink(missing_ok=True)
            elif fault == 'batch':
                lab.discovery.batch = lab.discovery.current_batch = 'd' * 32
            elif fault == 'pool':
                pool = replace(identity.subscription(lab.origin), name='other')
                monkeypatch.setattr(identity, 'subscription', lambda _: pool)
            else:
                (lab.origin.runtime / 'venv/lib/quarterdeck/install.py').write_text('# other package')
        return sent

    with monkeypatch.context() as patch:
        patch.setattr(daily, 'deliver', drift)
        assert lab.enter().record.stage == chain.HELD
    assert len(lab.starts) == 2 and lab.closed == lab.copies
    assert not list(lab.root.glob(rr.LIVE_PREFIX + '*'))


@pytest.mark.parametrize('reuse', ['origin', 'earlier-copy'])
def test_each_leg_requires_its_own_proved_instance(lab, monkeypatch, reuse):
    package = lab.package

    def reused(folder, instance):
        old = lab.fact['instance'] if reuse == 'origin' else '1' * 32
        return package(folder, old)

    monkeypatch.setattr(lab, 'package', reused)
    assert lab.enter().record.stage == chain.HELD
    assert len(lab.starts) == (0 if reuse == 'origin' else 1)
    assert lab.copies == lab.closed


@pytest.mark.parametrize('missing', ['copy', 'executable_sha256'])
def test_short_candidate_identity_stops_before_baseline(lab, monkeypatch, missing):
    live = rr._live

    def shorten(*args):
        reading = live(*args)
        reading.pop(missing)
        return reading

    monkeypatch.setattr(rr, '_live', shorten)
    assert lab.enter().record.stage == chain.HELD
    assert len(lab.copies) == 1 and lab.copies == lab.closed


@pytest.mark.parametrize('missing', [True, False])
def test_missing_or_replaced_binding_after_prepare_cannot_start(lab, missing):
    lab.prepare()
    path = identity._path(lab.origin, lab.candidate)
    if missing:
        path.unlink()
    else:
        fields = json.loads(path.read_bytes())
        fields['package'] = 'e' * 64
        path.write_text(json.dumps(fields))
    assert lab.enter().record.stage == chain.HELD
    assert not lab.starts and not lab.copies and not lab.grids
    assert path.exists() is not missing


def test_hold_before_claim_needs_only_the_original_addressees(lab, monkeypatch):
    pairs = identity.recipients(lab.origin, 'engineer')
    record = save_hold(lab, pairs)
    monkeypatch.setattr(identity.install, 'LOADED_COPY', None)
    monkeypatch.setattr(bounded, 'now', lambda: lab.look.at)
    args = lab.origin.runtime, 'claude', lab.candidate.sha256, daily.REPORT
    assert daily.saved_body(*args, pairs) is None
    with bounded._checked_settlement(lab.origin, record.digest, pairs, None, None,
                                     deadline=chain.rehearsal_deadline(record)):
        assert record.identity is None and record.spend == {}
    with pytest.raises(rr.Refused):
        identity.check_delivery(lab.origin, lab.candidate.sha256, (('engineering', 'desk'), pairs[1]), timed=True)
    assert not lab.events and not lab.messages() and not identity._path(lab.origin, lab.candidate).exists()


@pytest.mark.parametrize('problem', ['missing', 'different', 'changed-during-delivery'])
def test_recovered_delivery_checks_the_record_on_both_sides(lab, monkeypatch, problem):
    pairs = identity.recipients(lab.origin, 'engineer')
    other = (pairs[0], ('captain', 'desk'))
    if problem != 'missing':
        save_hold(lab, other if problem == 'different' else pairs)
    monkeypatch.setattr(bounded, 'now', lambda: lab.look.at)
    with pytest.raises(chain.Declined, match='record is missing|bound delivery recipients'):
        with bounded._checked_settlement(lab.origin, lab.candidate.sha256, pairs, None, None,
                                         deadline=lab.look.at + timedelta(seconds=20)):
            assert problem == 'changed-during-delivery'
            save_hold(lab, other)
    assert not lab.events and not lab.messages() and not identity._path(lab.origin, lab.candidate).exists()
