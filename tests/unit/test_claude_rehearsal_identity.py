"""Generated installations, discoveries and leases for the dormant Claude rehearsal."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace as NS
import json

import pytest

from quarterdeck import copy_state, release_chain as chain, release_daily_rehearsal as daily
from quarterdeck import release_rehearsal as rr
from quarterdeck.harness import claude_bounded_rehearsal as bounded, claude_rehearsal_identity as identity
from tests.unit.test_claude_bounded_rehearsal import Cut, Lab, Seat

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def lab(tmp_path, monkeypatch):
    return Lab(tmp_path, monkeypatch)


def prepare(lab):
    return identity.prepare(lab.origin, lab.candidate, lab.look, bounded.chain_route())


@pytest.mark.parametrize('fault', ['unloaded', 'different', 'running', 'package', 'marker', 'commit', 'tree'])
def test_no_installation_by_rehash_or_selected_name_alone(lab, monkeypatch, fault):
    root = lab.origin.runtime / 'venv'
    if fault == 'unloaded':
        monkeypatch.setattr(bounded.install, 'LOADED_COPY', None)
    elif fault == 'different':
        monkeypatch.setattr(bounded.install, 'LOADED_COPY', dict(lab.fact, instance='d' * 32))
    elif fault == 'running':
        monkeypatch.setattr(bounded.install, 'running_from', lambda _: False)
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


@pytest.mark.parametrize('fault', ['missing', 'changed', 'batch', 'repeat', 'fence', 'tree', 'contract'])
def test_found_cannot_rebuild_or_replace_original_evidence(lab, monkeypatch, fault):
    lab.prepare()
    path = identity._path(lab.origin, lab.candidate)
    found = chain.Record('claude', lab.candidate.version, lab.candidate.sha256, lab.look.at.isoformat())
    with chain._locked(lab.origin.runtime, 'claude') as place:
        chain._write(place, found)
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


def test_finish_only_missing_recipient_without_adapter_or_new_binding(lab, monkeypatch):
    pairs = identity.recipients(lab.origin, 'engineer')
    timing = dict(recipients=dict(pairs))
    monkeypatch.setattr(chain, 'read', lambda *args: NS(timing=timing))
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
    timing['recipients']['captain'] = 'desk'
    with pytest.raises(rr.Refused):
        identity.check_delivery(lab.origin, lab.candidate.sha256, pairs, timed=True)
    assert lab.messages() == [('engineer', body)]
    timing['recipients'] = dict(pairs)
    lab.fact['instance'] = '9' * 32
    reverse = tuple(reversed(pairs))
    identity.check_delivery(lab.origin, lab.candidate.sha256, reverse, timed=True)
    assert daily.deliver(*args, daily.saved_body(*args, reverse), reverse)
    assert sorted(lab.messages()) == [('engineer', body), ('pike', body)]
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
    record = NS(stage=chain.HELD, identity=None, spend={}, timing=dict(recipients=dict(pairs)))
    monkeypatch.setattr(chain, 'read', lambda *args: record)
    monkeypatch.setattr(bounded.install, 'LOADED_COPY', None)
    args = lab.origin.runtime, 'claude', lab.candidate.sha256, daily.REPORT
    assert daily.saved_body(*args, pairs) is None
    identity.check_delivery(lab.origin, lab.candidate.sha256, pairs, timed=True)
    with pytest.raises(rr.Refused):
        identity.check_delivery(lab.origin, lab.candidate.sha256, (('engineering', 'desk'), pairs[1]), timed=True)
    monkeypatch.setattr(chain, 'read', lambda *args: None)
    with pytest.raises(rr.Refused, match='missing'):
        identity.check_delivery(lab.origin, lab.candidate.sha256, pairs)
    assert not lab.events and not lab.messages() and not identity._path(lab.origin, lab.candidate).exists()
