"""Two generated loopback declarations and inert archives. Nothing starts or contacts a program."""

from dataclasses import asdict, replace
from datetime import timedelta
import json
import os

import pytest

from quarterdeck import daily_live, release_qualification as qualification
from quarterdeck.harness import opencode_cases, opencode_digest as source, opencode_rollout, opencode_staged as staged
from quarterdeck.ship import Pool, ProgramPin, SeatSpec, Ship, ShipError
from tests.unit.test_opencode_digest import (ASSET, EXACT, KEY, LATEST, NPM, START, TAG, TARBALL, V, World,
                                             digest, registry_signatures)


class Local(World):
    def __init__(self, folder):
        runtime = folder / 'runtime'
        runtime.mkdir(mode=0o700)
        super().__init__(runtime)
        self.installed = self.loaded = staged.Code('a' * 40, 'b' * 40, 'c' * 32, 'd' * 64)
        self.scope_value = replace(self.scope_value, code=self.installed.digest())
        self.pool_data = {name: Pool(name, 'synthetic', endpoint=pool.endpoint) for name, pool in self.pool_data.items()}
        specs = {name: SeatSpec(name, 'test', 'worker', 'opencode', (name,), model='model')
                 for name in self.pool_data}
        pin = self.prior.pin
        root = self.programs / pin.directory
        self.ship = Ship(folder, 'generated', 'operator', folder, self.pool_data, {}, specs,
                         program_pins={'opencode': ProgramPin('opencode', root / 'opencode', pin.bundle, root)})
        self.calls, self.results = [], {}
        self.ports = staged.StagedRoutes(lambda: self.ship, lambda origin: (self.installed, self.loaded),
                                         self.exercise, self.read)
        self.change = lambda receipt: receipt

    @property
    def directory(self):
        folder, = (self.folder / 'program-releases/opencode').glob('staged-*')
        return folder

    def exercise(self, claim, remaining):
        assert 0 < remaining <= 3000 and claim not in self.calls
        with self.open().journal.lock() as free:
            assert free
        index = len(self.calls)
        assert (self.directory / f'{index}.claim').read_bytes() == staged._encode(asdict(claim))
        assert not (self.directory / f'{index}.result').exists()
        self.calls.append(claim)

        def row(name):
            return staged.Observation(claim.key(), name, True, f'{claim.key()}/{name}\nobserved'.encode())

        receipt = staged.Receipt(tuple(map(row, opencode_cases.CASES)),
                                 tuple(row('positive-' + name) for name in source.POSITIVE),
                                 row('cleanup'), (row('engineering'), row('captain')) if index < 2 else ())
        self.results[claim] = self.change(receipt)
        return self.results[claim]

    def read(self, claim, remaining):
        assert 0 < remaining <= 3600
        with self.open().journal.lock() as free:
            assert free
        return self.results.get(claim)

    def collect(self, look=START):
        return self.open().daily(look, staged=self.ports)

    def readback(self, look=START):
        return staged.readback(self.open(), self.ports, look)


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(source.write_bound, 'disk_space', lambda _: (32 * source.LIMIT, 64 * source.LIMIT))
    world = Local(tmp_path)
    yield world
    assert not world.measures and world.active == world.prior and 'publish' not in world.events
    assert not world.open().journal.values('publication')


def test_first_batch_retains_every_route_and_never_enters_manual_admission(local):
    assert local.collect() == 'evidence'
    assert local.collect() == 'spent'
    assert local.readback() == 'evidence'
    assert [(c.trial.phase, c.trial.route) for c in local.calls] == [
        (phase, route) for phase in ('rehearsal', 'fixed') for route in local.routes]
    assert len({c.key() for c in local.calls}) == 4
    assert len({c.binding for c in local.calls}) == len({c.trial.candidate for c in local.calls}) == 1
    pin = local.calls[0].trial.candidate
    saved = json.loads((local.directory / 'binding').read_bytes())
    assert saved['candidate']['executable'] == pin.executable and saved['candidate']['bundle'] == pin.bundle
    signature, = local.responses[NPM]['dist']['signatures']
    assert saved['publisher']['native']['signatures'] == [digest(staged._encode(signature))]
    assert saved['publisher']['github']['attested'] is True
    assert saved['declaration']['routes'] == [qualification.route_scope(p) for p in local.pool_data.values()]
    urls = [url for url, _ in local.urls]
    assert urls.count(LATEST) == urls.count(ASSET) == urls.count(TARBALL) == 1
    assert urls.count(NPM) == urls.count(EXACT) == urls.count(TAG) > 8
    release = qualification.Release('opencode', source.upstream.PUBLISHER, V, source.NATIVE, 'f' * 64,
                                    pin.bundle, opencode_cases.contract(), source.upstream.ROUTE)
    for pool in [None, *local.pool_data.values()]:
        assert qualification.retained_receipt(local.ship, release, 'generated', pool=pool) is None
    assert qualification.admitted(local.ship, release, 'generated') is None
    assert opencode_rollout.verify_native_witness(None, None, None, None) is None
    with pytest.raises(qualification.Held, match='claimed batch'):
        qualification.qualify_fixed(local.ship, local.folder, release, 'generated', pool='0',
                                    discovered=pin, claimed_day=START.date().isoformat())
    with pytest.raises(ShipError, match='discovered candidate'):
        daily_live.invoke(local.ship, 'opencode', local.folder, exercise=local.exercise,
                          artifact=pin, pool_name='0', discovered=True)


@pytest.mark.parametrize('endpoint', ['http://localhost:2001/v1', 'https://[::1]:2001/other',
                                      'http://127.0.0.1:2001/', 'http://@127.0.0.1:2002',
                                      'http://example.invalid:2002', 'http://localhost:0'])
def test_pool_alias_or_unproved_listener_never_spends(local, endpoint):
    local.pool_data['1'] = replace(local.pool('1'), endpoint=endpoint)
    second = replace(local.routes[1], address=digest(endpoint.encode()))
    local.scope_value = replace(local.scope_value, routes=(local.routes[0], second))
    assert local.collect() != 'evidence' and not local.calls


@pytest.mark.parametrize('change', ['duplicate', 'key', 'model', 'missing', 'checkout', 'tree', 'instance', 'package_digest'])
def test_only_the_two_exact_declared_scopes_and_installed_code(local, change):
    if change == 'duplicate':
        local.scope_value = replace(local.scope_value, routes=local.routes[:1] * 2)
    elif change == 'key':
        local.pool_data['1'] = replace(local.pool('1'), api_key='synthetic')
    elif change == 'model':
        local.ship.seats['other'] = replace(local.ship.seats['1'], model='other')
    elif change == 'missing':
        del local.ship.seats['1']
    elif change == 'checkout':
        local.ship = replace(local.ship, code='checkout')
    else:
        local.loaded = replace(local.loaded, **{change: 'f' * len(getattr(local.loaded, change))})
    assert local.collect() != 'evidence' and not local.calls


@pytest.mark.parametrize('fault', ['empty', 'extra', 'ordinary', 'negative', 'cleanup', 'case', 'report',
                                   'foreign', 'older', 'retagged', 'proof', 'no-read', 'read-diff'])
def test_exact_positive_observations_cleanup_and_independent_evidence(local, fault):
    def change(receipt):
        first = receipt.cases[0]
        if fault == 'empty':
            return replace(receipt, cases=(replace(first, evidence=b''), *receipt.cases[1:]))
        if fault == 'extra':
            return replace(receipt, cases=(*receipt.cases, first))
        if fault == 'ordinary':
            return replace(receipt, positives=tuple(c for c in receipt.cases if c.name in source.POSITIVE))
        if fault == 'negative':
            return replace(receipt, positives=(replace(receipt.positives[0], passed=False), *receipt.positives[1:]))
        if fault == 'cleanup':
            return replace(receipt, cleanup=replace(receipt.cleanup, passed=False))
        if fault == 'case':
            return replace(receipt, cases=receipt.cases[:-1])
        if fault == 'report':
            return replace(receipt, reports=receipt.reports[:1])
        if fault == 'foreign':
            return replace(receipt, cleanup=replace(receipt.cleanup, claim='f' * 64))
        if fault == 'older' and len(local.calls) == 2:
            return local.results[local.calls[0]]
        if fault == 'retagged' and len(local.calls) == 2:
            other = local.results[local.calls[0]].cleanup
            return replace(receipt, cleanup=replace(other, claim=first.claim))
        if fault == 'proof':
            return source.Proof(local.calls[0].trial, tuple((c.name, 'a' * 64) for c in receipt.cases),
                                source.POSITIVE, True)
        return receipt
    local.change = change
    if fault == 'no-read':
        local.ports = replace(local.ports, retained=lambda *args: None)
    if fault == 'read-diff':
        def different(*args):
            result = local.read(*args)
            return replace(result, cleanup=replace(result.cleanup, evidence=result.cleanup.evidence + b'different'))
        local.ports = replace(local.ports, retained=different)
    assert local.collect() != 'evidence' and local.readback() == 'held'
    assert len(local.calls) == (2 if fault in ('older', 'retagged') else 1)


@pytest.mark.parametrize('name,count', [('binding', 0), ('0.claim', 0), ('0.result', 1), ('1.claim', 1),
                                        ('1.result', 2), ('2.claim', 2), ('2.result', 3), ('3.claim', 3),
                                        ('3.result', 4)])
def test_cut_after_each_record_never_replays_or_infers_a_pass(local, monkeypatch, name, count):
    write = staged._write

    def interrupted(check, folder, record, raw):
        write(check, folder, record, raw)
        if record == name:
            raise SystemExit
    monkeypatch.setattr(staged, '_write', interrupted)
    with pytest.raises(SystemExit):
        local.collect()
    assert local.collect() == 'interrupted' and local.readback() == 'held'
    local.time += source.DAY
    assert local.collect(local.time) == 'spent'
    assert len(local.calls) == count


@pytest.mark.parametrize('change', ['binding', 'claim', 'result', 'order', 'missing', 'extra', 'spent', 'seal',
                                    'prior', 'installed', 'origin', 'contract', 'native', 'retained', 'lock'])
def test_fresh_readback_cannot_use_partial_conflicting_or_stale_receipts(local, change, monkeypatch):
    assert local.collect() == 'evidence'
    path = local.directory
    journal = local.open().journal
    if change == 'lock':
        with source.discovery.poll_lock(path / 'poll.lock') as owned:
            assert owned and local.readback() == 'held'
        return
    if change in ('binding', 'claim', 'result'):
        record = path / ('binding' if change == 'binding' else '2.' + change)
        record.write_bytes(record.read_bytes() + b' ')
    elif change == 'order':
        (path / '3.result').write_bytes((path / '2.result').read_bytes())
    elif change == 'missing':
        (path / '0.claim').unlink()
    elif change == 'extra':
        (path / '4.claim').touch()
    elif change == 'spent':
        journal.save('candidate', (source.NATIVE, V), source.Candidate(START))
    elif change == 'seal':
        journal.path('staged', KEY).unlink()
    elif change == 'prior':
        local.active = local.prior = replace(local.prior, generation='second')
    elif change == 'installed':
        local.installed = local.loaded = replace(local.loaded, commit='1' * 40)
        local.scope_value = replace(local.scope_value, code=local.loaded.digest())
    elif change == 'origin':
        local.ship = replace(local.ship, program_pins={})
    elif change == 'contract':
        monkeypatch.setattr(opencode_cases, 'contract', lambda: '7' * 64)
        local.scope_value = replace(local.scope_value, contract=source.contract())
    elif change == 'native':
        entry = local.programs / local.calls[0].trial.candidate.directory / 'opencode'
        entry.chmod(0o700)
        entry.write_bytes(b'different')
        entry.chmod(0o500)
    elif change == 'retained':
        local.results[local.calls[0]] = local.results[local.calls[-1]]
    assert local.readback() == 'held' and local.collect() == 'spent' and len(local.calls) == 4


@pytest.mark.parametrize('field', ['download_count', 'updated_at', 'order'])
def test_tag_activity_preserves_staged_evidence_and_exact_transport_log(local, field):
    tag = local.responses[TAG]
    asset, = tag['assets']
    tag['assets'].append(dict(name='other', size=7, digest='sha256:' + 'a' * 64))
    tag['updated_at'] = '2030-01-01T00:00:00Z'
    asset['download_count'] = 1
    observed = []
    success = local.success

    def record(origin, status, size, sha):
        if origin == 'api.github.com':
            observed.append(sha)
        success(origin, status, size, sha)

    def change(receipt):
        if field == 'download_count':
            asset[field] += 1
        elif field == 'updated_at':
            tag[field] = asset[field] = '2030-01-01T00:01:00Z'
        else:
            tag['assets'].reverse()
        return receipt

    local.success, local.change = record, change
    original = digest(json.dumps(tag).encode())
    assert local.collect() == 'evidence'
    change(None)
    assert local.readback() == 'evidence'
    assert observed[0] == original and observed[-1] == digest(json.dumps(tag).encode()) != original
    assert len(local.calls) == 4 and not local.messages


@pytest.mark.parametrize('target, field, value', [
    ('tag', 'tag_name', 'v1.1.1'), ('tag', 'html_url', 'https://example.invalid/'), ('tag', 'id', 78),
    ('selected', 'size', 1), ('selected', 'digest', 'sha256:' + 'b' * 64),
    ('other', 'name', 'renamed'), ('other', 'size', 8), ('other', 'digest', 'sha256:' + 'b' * 64),
    ('assets', 'duplicate', None), ('assets', 'removed', None),
])
def test_tag_identity_and_the_entire_asset_inventory_stay_bound(local, target, field, value):
    tag = local.responses[TAG]
    selected, = tag['assets']
    other = dict(name='other', size=7, digest='sha256:' + 'a' * 64)
    tag['assets'].append(other)
    assert local.collect() == 'evidence'
    if field == 'duplicate':
        tag['assets'].append(other)
    elif field == 'removed':
        tag['assets'].remove(other)
    else:
        rows = dict(tag=tag, selected=selected, other=other)
        rows[target][field] = value
    assert local.readback() == 'held'
    assert sorted(local.messages.values()) == [('office', 'changed'), ('reviewer', 'changed')]
    assert len(local.calls) == 4


@pytest.mark.parametrize('bad', ['missing-size', 'missing-digest', 'invalid-size', 'no-signatures'])
def test_unproved_inventory_or_signatures_stop_before_another_measurement(local, bad):
    other = dict(name='other', size=7, digest='sha256:' + 'a' * 64)
    local.responses[TAG]['assets'].append(other)

    def damage(receipt):
        if bad == 'no-signatures':
            local.responses[NPM]['dist']['signatures'].clear()
        elif bad == 'invalid-size':
            other['size'] = True
        else:
            del other[bad.removeprefix('missing-')]
        return receipt

    local.change = damage
    assert local.collect() == 'unreachable' and len(local.calls) == 1
    assert not (local.directory / '1.claim').exists() and local.readback() == 'held'


@pytest.mark.parametrize('current, result', [
    ((b'second', b'first', b'third', b'first'), 'evidence'),
    ((b'first', b'second'), 'changed'),
    ((b'first', b'second', b'third'), 'changed'),
    ((b'first', b'first', b'third'), 'changed'),
    ((b'first', b'first', b'second', b'invalid'), 'unreachable'),
])
def test_staged_signatures_keep_original_multiplicity_after_restart(local, current, result):
    seen, update = registry_signatures(local, b'first', b'second', b'first')
    assert local.collect() == 'evidence'
    binding = (local.directory / 'binding').read_bytes()
    seen.clear()
    update(*current)
    assert local.readback() == ('evidence' if result == 'evidence' else 'held')
    assert seen[:len(current)] == list(current)
    assert (local.directory / 'binding').read_bytes() == binding and len(local.calls) == 4
    if result == 'changed':
        assert sorted(local.messages.values()) == [('office', 'changed'), ('reviewer', 'changed')]
    else:
        assert not local.messages


def test_a_verified_addition_during_collection_cannot_replace_the_original_binding(local):
    seen, update = registry_signatures(local, b'first')

    def add(receipt):
        update(b'second', b'first')
        return receipt

    local.change = add
    assert local.collect() == 'evidence' and b'second' in seen
    update(b'first')
    assert local.readback() == 'evidence'
    update(b'second')
    assert local.readback() == 'held' and len(local.calls) == 4
    assert sorted(local.messages.values()) == [('office', 'changed'), ('reviewer', 'changed')]


@pytest.mark.parametrize('when', ['measurement', 'retained', 'settlement'])
@pytest.mark.parametrize('endpoint', [NPM, TAG, EXACT])
def test_mutation_or_withdrawal_alerts_both_with_no_second_discovery(local, when, endpoint):
    def mutate():
        if endpoint == TAG:
            local.responses[TAG]['draft'] = True
        else:
            local.responses[endpoint]['changed'] = True
    if when == 'measurement':
        local.change = lambda receipt: (mutate(), receipt)[1]
    if when == 'retained':
        def read(*args):
            mutate()
            return local.read(*args)
        local.ports = replace(local.ports, retained=read)
    reason = 'withdrawn' if endpoint == TAG else 'changed'
    if when == 'settlement':
        assert local.collect() == 'evidence'
        mutate()
        assert local.readback() == 'held'
    else:
        assert local.collect() == reason
    assert sorted(local.messages.values()) == [('office', reason), ('reviewer', reason)]
    assert sum(url == LATEST for url, _ in local.urls) == 1


@pytest.mark.parametrize('index,minute', [(0, 30), (1, 30), (2, 50), (3, 50), (3, -1)])
def test_original_deadlines_and_backwards_clock(local, index, minute):
    def advance(receipt):
        if len(local.calls) == index + 1:
            local.time = START + timedelta(minutes=minute)
        return receipt
    local.change = advance
    assert local.collect() == ('expired' if minute > 0 else 'clock-unknown')
    assert local.readback() == 'held' and len(local.calls) == index + 1


def test_verified_checked_and_outer_bounds(local):
    with pytest.raises(source.Hold):
        local.open().daily(START, staged=local.ports, extended_testing=True)
    local.pause(600)
    assert local.collect() == 'expired' and not local.calls


def test_late_independent_settlement_holds(local):
    def slow(claim, remaining):
        if len(local.calls) == 4 and claim == local.calls[0]:
            local.pause(58 * 60)
        return local.read(claim, remaining)
    local.ports = replace(local.ports, retained=slow)
    assert local.collect() == 'expired' and local.readback() == 'held'


def test_failed_claim_barrier_prevents_measurement(local):
    check = local.open()

    def sync(fd):
        return not os.readlink(f'/proc/self/fd/{fd}').endswith('/0.claim')

    check.sync = sync
    assert check.daily(START, staged=local.ports) == 'sync-failed'
    assert (local.directory / '0.claim').exists() and not local.calls
    assert local.collect() == 'sync-failed' and local.readback() == 'held'


@pytest.mark.parametrize('change', ['installed', 'model', 'pin', 'provider', 'clock', 'attested'])
def test_changes_inside_a_measurement_prevent_the_next_claim(local, change):
    def drift(receipt):
        assert local.collect() == 'busy' and local.readback() == 'held'
        if change == 'installed':
            local.loaded = replace(local.loaded, instance='9' * 32)
        elif change == 'model':
            local.ship.seats['1'] = replace(local.ship.seats['1'], model='different')
        elif change == 'pin':
            local.ship = replace(local.ship, program_pins={})
        elif change == 'provider':
            local.pool_data['0'] = replace(local.pool('0'), provider='other')
        elif change == 'clock':
            local.pause(3601)
        else:
            local.attestation = 'absent'
        return receipt
    local.change = drift
    assert local.collect() != 'evidence' and len(local.calls) == 1
    assert not (local.directory / '1.claim').exists()
    if change == 'attested':
        assert len(local.messages) == 2


def test_recovery_over_midnight_keeps_original_minute_sixty(local):
    look = local.time = START.replace(hour=23, minute=45)
    assert local.collect(look) == 'evidence'
    local.pause(59 * 60)
    assert local.readback(look) == 'evidence'
    local.pause(60)
    assert local.readback(look) == 'held' and len(local.calls) == 4


def test_only_eligible_new_look_follows_deferral_and_preserves_first_sight(local):
    original = local.responses[NPM]
    local.responses[NPM] = 503
    assert local.collect() == 'source-outage' and not local.calls
    local.responses[NPM] = original
    local.time += source.DAY
    assert local.collect(local.time) == 'evidence'
    binding = json.loads((local.directory / 'binding').read_bytes())
    assert binding['first'] == START.isoformat() and binding['look'] == local.time.isoformat()
    assert local.open().missed_targets()[0].look == START
    assert local.readback(local.time) == 'evidence' and local.readback() == 'held'
