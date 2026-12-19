"""Generated Muse source, disposable bytes and callbacks. No program or service runs."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
import hashlib
from io import BytesIO
import os
import stat

import pytest

from quarterdeck import program_bundle, release_chain as chain
from quarterdeck.harness import muse_release as muse, release_sources


START = datetime(2030, 1, 1, 16, tzinfo=UTC)
DUE = START + muse.DAY
CODE = dict(commit='a' * 40, tree='b' * 40)
POOL = 'generated'
ROUTE = chain.Route('muse', 'generated', ('startup',), frozenset({'startup'}), 'test-v1', True, True)
VERSION = '1.4.25-R9361.1'
DATA = b'one synthetic candidate'
MODEL = 'muse-wonder-1.0'
TASK = 'Write OK to proof.txt.'


def release(version=VERSION, data=DATA):
    return muse.Release(version, len(data), hashlib.sha256(data).hexdigest())


def prior(programs):
    data = b'generated baseline'
    item = release('1.4.20-R1', data)
    root = programs / f'muse-{item.version}-{item.sha256}'
    root.mkdir(mode=0o700)
    (root / 'muse').write_bytes(data)
    (root / 'muse').chmod(0o500)
    root.chmod(0o500)
    copy = muse.Copy(item, program_bundle.bundle_digest(root, 'muse'))
    return muse.Default(copy, 'prior')


class Lab:
    def __init__(self, runtime):
        self.runtime = runtime
        self.programs = runtime / 'programs'
        self.programs.mkdir(mode=0o700)
        self.old = self.current = prior(self.programs)
        self.clock = START
        self.elapsed = 0
        self.listing = muse.Listing(release(), self.old.copy.release, 'newer')
        self.body = DATA
        self.reading = release()
        self.discoveries = []
        self.exact_reads = []
        self.streams = []
        self.syncs = []
        self.actions = []
        self.launches = []
        self.inputs = []
        self.screens = {}
        self.results = {}
        self.receipts = {}
        self.lookups = []
        self.publishes = []
        self.restores = []
        self.alarms = []
        self.unsent = set()
        self.lose_reply = False
        self.restore_ok = True
        self.event = lambda phase: None

    def adapter(self):
        return muse.Adapter(self.runtime, self, self.sync, self, lambda: self.current, self.publish, self.receipt,
                            self.rollback, self.alarm, lambda: self.clock, lambda: self.elapsed)

    @property
    def place(self):
        return chain.folder(self.runtime, muse.STORE)

    @property
    def window(self):
        return muse.Window.read(self.place, VERSION)

    def daily(self):
        return self.adapter().daily(chain.Look(self.clock), ROUTE, CODE, POOL)

    def finish(self, at=DUE):
        self.clock = at
        return self.adapter().continue_wait(VERSION, ROUTE, CODE, POOL)

    def resume(self, at):
        self.clock = at
        return self.adapter().resume()

    def discover(self, baseline, *, remaining):
        assert remaining() > 0
        self.discoveries.append((baseline, self.clock))
        self.event('discover')
        return self.listing

    def exact(self, version, *, remaining):
        self.exact_reads.append((version, remaining()))
        self.event(f'exact-{len(self.exact_reads)}')
        return self.reading

    def open(self, item, *, limit, remaining):
        assert item == self.listing.release and limit == item.size
        assert 0 < remaining() <= 300
        self.streams.append(BytesIO(self.body))
        return self.streams[-1]

    def sync(self, fd):
        self.syncs.append(stat.S_IMODE(os.fstat(fd).st_mode))
        self.event(f'sync-{len(self.syncs)}')

    def rehearse(self, candidate, baseline):
        self.actions.append('rehearse')
        self.event('rehearse')
        return dict(cases=dict(startup=dict(verdict='passed')), teardown=dict.fromkeys(chain.TEARDOWN, 0),
                    delivered=True, fence_unchanged=True, contract=ROUTE.contract, code=CODE,
                    candidate=dict(**vars(candidate), verified=True), baseline=dict(**vars(baseline), verified=True))

    def report(self, record, key):
        self.actions.append('held')
        return True

    def launch(self, pin, token, *, model, effort):
        self.actions.append('launch')
        self.launches.append((pin, token, model, effort))
        self.event('launch')
        screen = dict(launch=token, observation=token, model=model, effort=effort, contributor_mode='off')
        return dict(screen, **self.screens.get('launch', {}))

    def observe(self, launch, token):
        self.actions.append('observe')
        self.event('observe')
        screen = dict(launch=launch, observation=token, model=MODEL, effort='minimal', contributor_mode='off')
        return dict(screen, **self.screens.get('observe', {}))

    def submit(self, launch, task):
        self.actions.append('input')
        self.inputs.append((launch, task))
        self.event('submit')
        result = dict(launch=launch, task=task, model=MODEL, ended_turns=1, proof_file=True)
        return dict(result, **self.results)

    def publish(self, expected, candidate, *, key, remaining):
        self.publishes.append((expected, candidate, key))
        self.event('commit')
        assert expected == self.current and remaining() > 0
        self.current = muse.Default(candidate, 'published')
        self.receipts[key] = muse.Receipt(key, expected, self.current, self.clock)
        if self.lose_reply:
            raise OSError
        return self.receipts[key]

    def receipt(self, key):
        self.lookups.append(key)
        self.event('receipt')
        return self.receipts.get(key)

    def rollback(self, expected, old, *, key):
        self.restores.append((expected, old, key))
        if not self.restore_ok or self.current != expected:
            return False
        self.current = old
        return True

    def alarm(self, role, key, version, reason):
        self.alarms.append((role, key, version, reason))
        return role not in self.unsent


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


@pytest.mark.parametrize('recover', [False, True])
def test_generated_chain_and_watch_are_dormant_and_use_original_day(lab, recover):
    assert 'muse' not in release_sources.NAMES + release_sources.REHEARSALS
    assert release_sources.SOURCE_PROOFS['muse'] == release_sources.SourceProof(signed=False, independent=False)
    assert release_sources.wait_end('muse', START) == DUE
    assert 'waiting 24 hours' in lab.daily()
    assert lab.syncs == [0o500, 0o500, 0o700]
    assert len(lab.streams) == 1 and lab.streams[0].closed
    pin = lab.window.copy.verify(lab.programs)
    assert pin.path.read_bytes() == DATA and pin.sha256 != release().sha256
    assert 'waiting' in lab.finish(DUE - timedelta(microseconds=1))
    assert lab.resume(DUE)[0][2] == DUE.isoformat()
    assert not lab.exact_reads and not lab.launches and not lab.inputs
    at = DUE + (muse.HOUR if recover else timedelta())
    lab.clock = at
    assert 'published' in (lab.daily() if recover else lab.finish())
    assert len(lab.discoveries) == 1 + recover and len(lab.streams) == 1
    assert [version for version, _ in lab.exact_reads] == [VERSION] * 3
    assert lab.actions == ['rehearse', 'launch', 'observe', 'input']
    assert len(lab.launches) == 1
    assert lab.launches[0] == (pin, lab.inputs[0][0], MODEL, 'minimal')
    assert lab.inputs == [(lab.launches[0][1], TASK)]
    assert lab.current == muse.Default(lab.window.copy, 'published')
    assert lab.publishes == [(lab.old, lab.window.copy, lab.lookups[0])]
    assert len(lab.lookups) == 1
    record = chain.read(lab.runtime, 'muse', pin.sha256)
    assert record.stage == chain.COUNTED and record.identity['pool'] == POOL
    assert record.look_at == START.isoformat() and record.wait_until == DUE.isoformat()
    assert record.recovery_at == (at.isoformat() if recover else None)
    assert [record.deadline(k) for k in chain.DEADLINES] == [
        at + timedelta(minutes=n) for n in (10, 30, 50, 58, 60, 120)]
    for phase in ('ordinary', 'counted'):
        claim = chain.claim_of(record, phase)
        assert claim['day'] == START.date().isoformat() and claim['started_at'] == at.isoformat()
        assert record.spend[phase]['entry'] == 'daily'
    assert not release_sources.confirmed_recovery(lab.runtime, 'muse', lab.window.look, record.identity)
    with pytest.raises(muse.Hold):
        lab.finish(at)
    assert len(lab.publishes) == len(lab.inputs) == 1


@pytest.mark.parametrize('bad', [
    dict(version='1.4.25'), dict(version='1.0.1-R' + '1' * 65), dict(target='different'),
    dict(size=False), dict(size=0), dict(size=muse.discovery.PROGRAM_BYTES + 1), dict(assurance='unknown'),
    dict(sha256='a' * 63), dict(sha256='F' * 64),
])
def test_generated_metadata_has_finite_bounds_and_one_explicit_source(bad):
    with pytest.raises(muse.Hold):
        replace(release(), **bad)


@pytest.mark.parametrize('relation', ['older', 'equal', 'unknown', None])
def test_no_inferred_build_order_or_repeat_look(lab, relation):
    item = lab.old.copy.release if relation == 'equal' else release()
    lab.listing = replace(lab.listing, release=item, relation=relation)
    if relation in ('older', 'equal'):
        assert relation in lab.daily()
    else:
        with pytest.raises(muse.Hold):
            lab.daily()
    with pytest.raises(muse.Hold, match='already used'):
        lab.daily()
    assert len(lab.discoveries) == 1 and not lab.streams and lab.current == lab.old


@pytest.mark.parametrize('fault', ['short', 'long', 'digest', 'space', 'file', 'folder', 'parent', 'expired'])
def test_failed_staging_leaves_no_partial_or_retry(lab, monkeypatch, fault):
    if fault == 'space':
        monkeypatch.setattr(muse.write_bound, 'disk_space', lambda _: (0, 1))
    if fault in ('short', 'long', 'digest'):
        lab.body = {'short': DATA[:-1], 'long': DATA + b'!', 'digest': b'x' * len(DATA)}[fault]

    def event(phase):
        if phase == {'file': 'sync-1', 'folder': 'sync-2', 'parent': 'sync-3'}.get(fault):
            raise OSError
        if fault == 'expired' and phase == 'sync-1':
            lab.elapsed += 301

    lab.event = event
    with pytest.raises(muse.Hold):
        lab.daily()
    assert all(stream.closed for stream in lab.streams)
    assert len(os.listdir(lab.programs)) == (2 if fault == 'parent' else 1)
    assert len(lab.alarms) == (2 if fault == 'digest' else 0)
    assert not lab.inputs and lab.current == lab.old
    lab.clock = DUE + muse.HOUR
    with pytest.raises(muse.Hold):
        lab.daily()
    assert len(lab.streams) <= 1 and not lab.actions


def test_existing_different_bundle_never_replaced(lab):
    root = lab.programs / f'muse-{VERSION}-{release().sha256}'
    root.mkdir(mode=0o700)
    path = root / 'muse'
    path.write_bytes(b'occupied')
    path.chmod(0o500)
    root.chmod(0o500)
    with pytest.raises(muse.Hold):
        lab.daily()
    assert path.read_bytes() == b'occupied' and lab.current == lab.old


@pytest.mark.parametrize('where', ['launch', 'observe'])
@pytest.mark.parametrize('change', [
    dict(launch='stale'), dict(observation='old'), dict(contributor_mode=None), dict(contributor_mode='on'),
    dict(contributor_mode='pending'), dict(model='muse-spark'), dict(effort='high'), dict(model=None),
])
def test_no_input_without_positive_current_wonder_evidence(lab, where, change):
    lab.screens[where] = change
    lab.daily()
    with pytest.raises(muse.Hold, match='proof held'):
        lab.finish()
    assert not lab.inputs and not lab.publishes and lab.current == lab.old
    assert len(lab.launches) == 1
    assert chain.read(lab.runtime, 'muse', lab.window.bundle).stage == chain.HELD
    assert lab.window.phase == 'started'
    lab.screens.clear()
    lab.clock = DUE + muse.HOUR
    assert 'started' in lab.daily()
    assert len(lab.launches) == 1 and not lab.inputs


@pytest.mark.parametrize('change', [
    dict(launch='different'), dict(model='unknown'), dict(task='different'),
    dict(proof_file=False), dict(ended_turns=True), dict(ended_turns=2),
])
def test_unproved_ordinary_result_never_admits_or_repeats(lab, change):
    lab.results = change
    lab.daily()
    with pytest.raises(muse.Hold):
        lab.finish()
    with pytest.raises(muse.Hold):
        lab.finish()
    assert len(lab.inputs) == 1 and not lab.publishes


def test_both_verifiers_bind_the_claim_and_canonical_proof(lab):
    lab.daily()
    lab.finish()
    record = chain.read(lab.runtime, 'muse', lab.window.bundle)
    counted = chain.counted_of(record)
    for phase, verify, args in [('counted', muse.verify_counted, ()), ('ordinary', muse.verify_ordinary, (counted,))]:
        result = getattr(record, phase + '_result')
        proof, claim = result['proof'], result['claim']
        assert verify(claim, proof, *args) == dict(outcome='passed', claim=claim,
                                                  sha256=hashlib.sha256(chain.canonical(proof)).hexdigest())
        assert verify(claim, dict(proof, extra=True), *args)['outcome'] == 'incomplete'
        assert verify(dict(claim, token='c' * 32), proof, *args)['outcome'] == 'incomplete'
    assert muse.verify_ordinary(claim, proof, dict(counted, sha256='d' * 64))['outcome'] == 'incomplete'


@pytest.mark.parametrize('which', ['exact-1', 'exact-2', 'exact-3'])
def test_published_digest_is_reread_before_each_boundary(lab, which):
    def drift(phase):
        if phase == which:
            lab.reading = release(data=b'new bytes')

    lab.event = drift
    lab.daily()
    with pytest.raises(muse.Hold, match='changed'):
        lab.finish()
    assert len(lab.inputs) == int(which == 'exact-3')
    assert {row[0] for row in lab.alarms} == set(muse.ROLES)
    assert not lab.publishes and not lab.restores
    lab.reading = release()
    lab.clock = DUE + muse.HOUR
    with pytest.raises(muse.Hold):
        lab.daily()
    assert lab.current == lab.old and len(lab.alarms) == 2


@pytest.mark.parametrize('where,seconds', [
    ('exact-1', 301), ('exact-2', 600), ('rehearse', 1801), ('launch', 3001),
    ('observe', 3481), ('submit', 3599), ('exact-3', 3600),
])
@pytest.mark.parametrize('elapsed', [False, True])
def test_absolute_and_elapsed_limits_cover_callbacks(lab, where, seconds, elapsed):
    def delay(phase):
        if phase == where:
            if elapsed:
                lab.elapsed += seconds
            else:
                lab.clock += timedelta(seconds=seconds)

    lab.event = delay
    lab.daily()
    with pytest.raises(muse.Hold):
        lab.finish()
    if where not in ('submit', 'exact-3'):
        assert not lab.inputs
    assert not lab.publishes


@pytest.mark.parametrize('fault', ['code', 'pool', 'contract', 'generation', 'bytes'])
def test_staged_binding_survives_wait(lab, fault):
    lab.daily()
    lab.clock = DUE
    code = dict(CODE, tree='e' * 40) if fault == 'code' else CODE
    pool = 'other' if fault == 'pool' else POOL
    route = replace(ROUTE, contract='other') if fault == 'contract' else ROUTE
    if fault == 'generation':
        lab.current = replace(lab.old, generation='again')
    if fault == 'bytes':
        pin = lab.window.copy.pin(lab.programs)
        pin.path.chmod(0o700)
        pin.path.write_bytes(b'x' * len(DATA))
        pin.path.chmod(0o500)
    with pytest.raises(muse.Hold):
        lab.adapter().continue_wait(VERSION, route, code, pool)
    assert not lab.actions and not lab.publishes


def test_a_competing_continuation_does_not_spend(lab):
    observed = []

    def inside(phase):
        if phase in ('exact-1', 'rehearse'):
            with pytest.raises(muse.Hold):
                lab.adapter().continue_wait(VERSION, ROUTE, CODE, POOL)
            observed.append(lab.resume(DUE)[0][1])

    lab.event = inside
    lab.daily()
    lab.finish()
    assert observed == ['checking', 'started']
    assert len(lab.launches) == len(lab.inputs) == 1


@pytest.mark.parametrize('phase', ['acquired', 'ready', 'checking', 'live', 'unknown', 'claim'])
def test_only_proved_gone_and_unspent_owners_recover(lab, monkeypatch, phase):
    lab.daily()
    owner = chain._owned(chain.current_owner())
    try:
        state = phase if phase in ('acquired', 'ready', 'checking') else 'acquired'
        with chain._locked(lab.runtime, muse.STORE) as place:
            replace(lab.window, phase=state, owner=owner).save(place)
        if phase != 'live':
            chain._release(owner['token'])
        if phase == 'unknown':
            monkeypatch.setattr(muse, 'ownership', lambda _: 'unknown')
        if phase == 'claim':
            with chain._locked(lab.runtime, 'muse') as place:
                chain._durable(place, chain._marker_name(lab.window.bundle, chain.REHEARSING), {}, exclusive=True)
        lab.clock = DUE + muse.WINDOW
        if phase in ('acquired', 'ready'):
            assert 'published' in lab.daily()
        else:
            lab.daily()
            assert not lab.launches and lab.current == lab.old
    finally:
        chain._release(owner['token'])


def test_a_missed_opportunity_is_reserved_before_even_a_failed_discovery(lab):
    lab.daily()
    with pytest.raises(muse.Hold, match='missed'):
        lab.finish(DUE + muse.WINDOW)
    lab.listing = None
    with pytest.raises(muse.Hold):
        lab.daily()
    reserved = lab.window.schedule
    assert reserved == lab.clock.isoformat()
    lab.clock += muse.DAY
    lab.listing = muse.Listing(release(), lab.old.copy.release, 'newer')
    assert 'missed' in lab.daily()
    assert lab.window.schedule == reserved and not lab.exact_reads and not lab.launches


def test_failed_verification_is_not_a_miss(lab):
    lab.daily()
    lab.reading = None
    with pytest.raises(muse.Hold):
        lab.finish()
    assert lab.window.phase == 'checking' and not lab.alarms
    lab.clock += muse.HOUR
    lab.reading = release()
    assert 'checking' in lab.daily()
    assert not lab.publishes and not lab.launches


def test_only_durable_matching_schedule_and_start_can_authorize_recovery(lab):
    checks = []

    def inspect(phase):
        if phase == 'rehearse':
            record = chain.read(lab.runtime, 'muse', lab.window.bundle)
            look = lab.window.look
            checks.append(muse.confirmed_recovery(lab.runtime, look, record.identity))
            checks.append(muse.confirmed_recovery(lab.runtime, replace(look, recovery_at=DUE), record.identity))
            checks.append(muse.confirmed_recovery(lab.runtime, look, dict(record.identity, pool='other')))
            with chain._locked(lab.runtime, muse.STORE) as place:
                muse.save(place, VERSION + '.started', dict(asdict(lab.window), started=START.isoformat()))
            checks.append(muse.confirmed_recovery(lab.runtime, look, record.identity))

    lab.event = inspect
    lab.daily()
    lab.clock = DUE + muse.HOUR
    with pytest.raises(muse.Hold):
        lab.daily()
    assert checks == [True, False, False, False] and not lab.launches


@pytest.mark.parametrize('fault', ['prior', 'generation', 'key', 'missing', 'time', 'changed', 'candidate'])
def test_publish_checks_exact_receipt_and_readback_without_repeating(lab, fault):
    def change(phase):
        if phase != 'receipt':
            return
        key = lab.lookups[-1]
        row = lab.receipts[key]
        if fault == 'prior':
            lab.receipts[key] = replace(row, prior=replace(lab.old, generation='other'))
        elif fault == 'generation':
            lab.receipts[key] = replace(row, current=replace(lab.current, generation='prior'))
        elif fault == 'key':
            lab.receipts[key] = replace(row, key='other')
        elif fault == 'missing':
            lab.receipts.clear()
        elif fault == 'time':
            lab.receipts[key] = replace(row, published_at=START)
        elif fault == 'changed':
            lab.current = replace(lab.current, generation='later')
        else:
            lab.receipts[key] = replace(row, current=replace(lab.old, generation='published'))

    lab.event = change
    lab.daily()
    with pytest.raises(muse.Hold):
        lab.finish()
    lab.event = lambda _: None
    lab.resume(DUE + muse.HOUR)
    with pytest.raises(muse.Hold):
        lab.finish(DUE + muse.HOUR)
    assert len(lab.publishes) == 1 and len(lab.inputs) == 1


def test_lost_publication_reply_uses_original_hour_and_day_only(lab):
    lab.daily()
    lab.lose_reply = True
    with pytest.raises(muse.Hold):
        lab.finish()
    assert not lab.lookups
    for hour in range(24):
        row = lab.resume(DUE + hour * muse.HOUR)[0]
        assert row[2] == (DUE + (hour + 1) * muse.HOUR).isoformat()
        lab.resume(DUE + hour * muse.HOUR)
    assert lab.resume(DUE + muse.DAY)[0][1] == 'watch ended'
    assert len(lab.lookups) == len(lab.discoveries) == len(lab.publishes) == 1
    assert [v for v, _ in lab.exact_reads] == [VERSION] * (3 + 23)
    assert not lab.alarms and not lab.restores


@pytest.mark.parametrize('evidence', [None, muse.Withdrawn('1.4.20-R1'), release('1.3.2-R1'), 'timeout'])
def test_absence_or_outage_backs_off_and_never_means_withdrawal(lab, evidence):
    lab.daily()
    lab.finish()
    lab.reading = evidence

    def timeout(phase):
        if evidence == 'timeout':
            raise TimeoutError

    lab.event = timeout
    for hour in (1, 2, 3):
        assert lab.resume(DUE + hour * muse.HOUR)[0][1] == muse.OUTAGE
    assert len(lab.exact_reads) == 5
    assert {row[3] for row in lab.alarms} == {muse.OUTAGE}
    lab.event = lambda _: None
    lab.reading = release()
    assert lab.resume(DUE + 4 * muse.HOUR)[0][1] == 'unchanged'
    assert lab.current.generation == 'published' and not lab.restores
    assert len(lab.discoveries) == 1 and len(lab.alarms) == 2


@pytest.mark.parametrize('evidence', [muse.Withdrawn(VERSION), release(data=b'different')])
@pytest.mark.parametrize('superseded', [False, True])
def test_changes_alarm_even_when_a_new_generation_has_the_same_pin(lab, evidence, superseded):
    lab.daily()
    lab.finish()
    if superseded:
        lab.current = replace(lab.current, generation='later')
    watched = lab.current
    lab.reading = evidence
    lab.resume(DUE + muse.HOUR)
    lab.resume(DUE + 2 * muse.HOUR)
    assert [row[0] for row in lab.alarms] == list(muse.ROLES)
    assert len(lab.exact_reads) == 4
    if superseded:
        assert lab.current == watched and not lab.restores
    else:
        assert lab.current == lab.old and lab.restores == [(watched, lab.old, lab.alarms[0][1])]


def test_failed_restore_and_one_alarm_remain_due_past_expiry(lab):
    lab.daily()
    lab.finish()
    lab.restore_ok = False
    lab.unsent.add('desk')
    lab.reading = muse.Withdrawn(VERSION)
    lab.resume(DUE + muse.HOUR)
    assert len(lab.restores) == 1 and len(lab.alarms) == 2
    lab.restore_ok = True
    lab.unsent.clear()
    lab.resume(DUE + muse.DAY)
    lab.resume(DUE + 2 * muse.DAY)
    assert lab.current == lab.old and lab.restores == [lab.restores[0]] * 2
    assert [row[0] for row in lab.alarms] == ['security', 'desk', 'desk']
    assert lab.alarms[1] == lab.alarms[2]
    assert len(lab.publishes) == 1 and len(lab.discoveries) == 1


def test_changed_prior_cannot_be_restored_but_both_alarms_still_go(lab):
    lab.daily()
    lab.finish()
    pin = lab.old.copy.pin(lab.programs)
    pin.path.chmod(0o700)
    lab.reading = muse.Withdrawn(VERSION)
    result = lab.resume(DUE + muse.HOUR)
    assert 'restore pending' in result[-1][1]
    assert len(lab.alarms) == 2 and not lab.restores
    pin.path.chmod(0o500)
    lab.resume(DUE + muse.DAY)
    assert len(lab.restores) == 1 and len(lab.alarms) == 2


@pytest.mark.parametrize('late', [False, True])
def test_daily_change_alarms_even_after_expiry(lab, late):
    lab.daily()
    lab.finish()
    lab.clock = DUE + (muse.DAY if late else muse.HOUR)
    lab.listing = muse.Listing(release(data=b'changed'), lab.current.copy.release, 'equal')
    with pytest.raises(muse.Hold, match='changed'):
        lab.daily()
    assert len(lab.alarms) == 2 and len(lab.restores) == int(not late)


def test_old_version_digest_retained_across_daily_looks(lab):
    lab.listing = replace(lab.listing, relation='older')
    assert 'older' in lab.daily()
    lab.clock += muse.DAY
    lab.listing = replace(lab.listing, release=release(data=b'changed'))
    with pytest.raises(muse.Hold, match='changed'):
        lab.daily()
    assert len(lab.alarms) == 2 and not lab.restores and not lab.streams


def test_same_release_at_next_daily_look_does_not_move_the_wait(lab):
    lab.clock = START + muse.HOUR
    lab.daily()
    first = lab.window
    lab.clock = DUE
    assert 'waiting' in lab.daily()
    assert lab.window == first and not lab.actions
    lab.finish(DUE + muse.HOUR)
    assert len(lab.discoveries) == 2 and len(lab.streams) == 1
    assert chain.read(lab.runtime, 'muse', lab.window.bundle).look_at == first.first.look


def test_disappeared_before_start_requires_positive_evidence(lab):
    lab.daily()
    lab.reading = muse.Withdrawn(VERSION)
    with pytest.raises(muse.Hold, match='withdrawal'):
        lab.finish()
    assert not lab.actions and not lab.restores
    assert [row[3] for row in lab.alarms] == [muse.WITHDRAWN] * 2


def test_an_unknown_owner_at_the_next_look_cannot_become_a_later_recovery(lab, monkeypatch):
    lab.daily()
    owner = chain._owned(chain.current_owner())
    try:
        with chain._locked(lab.runtime, muse.STORE) as place:
            replace(lab.window, phase='ready', owner=owner).save(place)
        lab.clock = DUE + muse.HOUR
        with monkeypatch.context() as patch:
            patch.setattr(muse, 'ownership', lambda _: 'unknown')
            assert 'ready' in lab.daily()
    finally:
        chain._release(owner['token'])
    lab.clock += muse.DAY
    assert 'blocked' in lab.daily()
    assert not lab.actions and not lab.publishes


@pytest.mark.parametrize('phase', ['exact-2', 'observe', 'exact-3'])
def test_generation_drift_during_callbacks_blocks_the_next_effect(lab, phase):
    def reissue(where):
        if phase == where:
            lab.current = replace(lab.old, generation='replacement')

    lab.event = reissue
    lab.daily()
    with pytest.raises(muse.Hold):
        lab.finish()
    assert not lab.publishes and len(lab.inputs) == int(phase == 'exact-3')


def test_tight_last_two_minutes_keep_commit_reserve(lab):
    def delay(phase):
        if phase == 'submit':
            lab.clock += timedelta(minutes=58)

    lab.event = delay
    lab.daily()
    lab.finish()
    assert lab.exact_reads[-1] == (VERSION, 110)
    assert lab.resume(lab.clock)[0][2] == (DUE + timedelta(minutes=118)).isoformat()


def test_missing_reply_and_receipt_leave_publication_unresolved(lab):
    lab.daily()
    lab.lose_reply = True
    with pytest.raises(muse.Hold):
        lab.finish()
    saved = lab.receipts.copy()
    lab.receipts.clear()
    assert 'unconfirmed' in lab.resume(DUE + muse.HOUR)[0][1]
    assert len(lab.exact_reads) == 3
    lab.receipts.update(saved)
    assert lab.resume(DUE + 2 * muse.HOUR)[0][1] == 'unchanged'
    assert len(lab.publishes) == len(lab.inputs) == 1


def test_restart_after_watch_end_never_extends_or_silently_credits_the_missing_hours(lab):
    lab.daily()
    lab.finish()
    assert lab.resume(DUE + muse.DAY)[0][1] == 'watch ended'
    lab.resume(DUE + 2 * muse.DAY)
    assert len(lab.alarms) == 2 and all(row[-1] == muse.OUTAGE for row in lab.alarms)
    assert len(lab.exact_reads) == 3 and not lab.restores


def delayed_discovery(lab, look=START):
    # Include time before the callback and a listing that crosses a UTC boundary.
    lab.clock = look + timedelta(minutes=1)

    def delay(phase):
        if phase == 'discover':
            lab.clock += timedelta(minutes=3)
            lab.elapsed += 180

    lab.event = delay
    assert 'waiting 24 hours' in lab.adapter().daily(chain.Look(look), ROUTE, CODE, POOL)
    lab.event = lambda _: None
    lab.elapsed = 0  # a new process clock, never persisted across the wait
    return look + timedelta(minutes=4)


@pytest.mark.parametrize('look', [START, START.replace(hour=23, minute=58)])
@pytest.mark.parametrize('recover', [False, True])
def test_full_day_from_validated_discovery_keeps_shared_clock_and_claim_day(lab, look, recover):
    sight = delayed_discovery(lab, look)
    due, eligible = look + muse.DAY, sight + muse.DAY
    first = lab.window.first
    assert (first.look, first.sight) == (look.isoformat(), sight.isoformat())
    assert lab.window.look == chain.Look(look, due)
    with pytest.raises(muse.Hold, match='clock before first sight'):
        lab.finish(sight - timedelta(microseconds=1))
    for at in (due, eligible - timedelta(microseconds=1)):
        row, = lab.resume(at)
        assert row[2] == eligible.isoformat() and sight.isoformat() in row[1]
        assert 'waiting' in lab.finish(at)
        assert lab.window.phase == 'waiting' and lab.window.owner is None
        assert not lab.exact_reads and not lab.actions and not lab.publishes
        assert not (lab.place / (VERSION + '.started')).exists()
    if recover:
        at = due + muse.WINDOW
        with pytest.raises(muse.Hold, match='missed'):
            lab.finish(at)
        assert not lab.exact_reads
        assert 'published' in lab.daily()
    else:
        at = eligible
        assert 'published' in lab.finish(at)
    record = chain.read(lab.runtime, 'muse', lab.window.bundle)
    assert record.look_at == first.look and record.wait_until == due.isoformat()
    assert record.recovery_at == (at.isoformat() if recover else None)
    assert record.deadline('verified') == (at if recover else due) + muse.WINDOW
    assert lab.window.first == first and lab.window.started == at.isoformat()
    assert all(chain.claim_of(record, phase)['day'] == look.date().isoformat() for phase in ('ordinary', 'counted'))
    assert len(lab.discoveries) == 1 + recover and len(lab.streams) == len(lab.inputs) == len(lab.publishes) == 1


def test_repeat_listing_cannot_shorten_or_restart_the_actual_wait(lab):
    sight = delayed_discovery(lab)
    lab.clock = DUE
    assert 'waiting' in lab.daily()
    assert lab.window.first.sight == sight.isoformat()
    assert not lab.exact_reads and 'published' in lab.finish(sight + muse.DAY)
    assert len(lab.discoveries) == 2 and len(lab.streams) == len(lab.inputs) == 1


@pytest.mark.parametrize('fault', ['missing', 'before', 'outside', 'naive', 'known', 'window'])
def test_missing_impossible_or_inconsistent_sight_cannot_be_spent(lab, fault):
    sight = delayed_discovery(lab)
    with chain._locked(lab.runtime, muse.STORE) as place:
        for suffix in ('first', 'known', 'window'):
            name = VERSION + '.' + suffix
            data = muse.read(place, name)
            row = data['first'] if suffix == 'window' else data
            if fault == 'missing':
                del row['sight']
            elif fault == 'before':
                row['sight'] = (START - timedelta(microseconds=1)).isoformat()
            elif fault == 'outside':
                row['sight'] = (START + muse.WINDOW).isoformat()
            elif fault == 'naive':
                row['sight'] = sight.replace(tzinfo=None).isoformat()
            elif fault == suffix:
                row['sight'] = START.isoformat()
            muse.save(place, name, data)
    assert 'unconfirmed' in lab.resume(DUE)[0][1]
    with pytest.raises(muse.Hold):
        lab.finish(sight + muse.DAY)
    lab.clock = DUE + muse.WINDOW
    with pytest.raises(muse.Hold):
        lab.daily()
    assert not lab.exact_reads and not lab.actions and len(lab.discoveries) == 1


def move_clock(lab, clock, seconds):
    if clock == 'wall':
        lab.clock += timedelta(seconds=seconds)
    else:
        lab.elapsed += seconds


@pytest.mark.parametrize('clock,seconds', [('wall', -1), ('elapsed', -1), ('elapsed', float('nan')),
                                          ('elapsed', float('inf')), ('wall', 300), ('elapsed', 300)])
def test_unproved_or_expired_discovery_never_opens_a_wait(lab, clock, seconds):
    lab.event = lambda phase: move_clock(lab, clock, seconds) if phase == 'discover' else None
    with pytest.raises(muse.Hold):
        lab.daily()
    assert not lab.streams and not lab.actions and not lab.resume(DUE)
    assert not (lab.place / (VERSION + '.first')).exists()


@pytest.mark.parametrize('clock', ['wall', 'elapsed'])
@pytest.mark.parametrize('phase', ['exact-1', 'exact-2', 'exact-3'])
@pytest.mark.parametrize('result', [release(data=b'drift'), muse.Withdrawn(VERSION)])
def test_expired_exact_response_cannot_establish_a_change(lab, clock, phase, result):
    def late(where):
        if where == phase:
            lab.reading = result
            move_clock(lab, clock, muse.discovery.ATTEMPT_SECONDS)

    lab.daily()
    lab.event = late
    with pytest.raises(muse.Hold, match='expired'):
        lab.finish()
    assert not lab.alarms and not lab.restores and not lab.publishes
    assert not (lab.place / (VERSION + '.change')).exists()
    assert len(lab.inputs) == int(phase == 'exact-3')


@pytest.mark.parametrize('clock', ['wall', 'elapsed'])
@pytest.mark.parametrize('remaining,seconds', [(30, 30), (30, 31), (2, 2), (2, 3), (30, -1)])
@pytest.mark.parametrize('result', [release(), release(data=b'drift'), muse.Withdrawn(VERSION)])
def test_late_or_uncertain_hourly_response_is_only_an_outage(lab, clock, remaining, seconds, result):
    lab.daily()
    lab.finish()
    published = lab.current
    end = DUE + muse.DAY
    when = DUE + muse.HOUR if remaining == 30 else end - timedelta(seconds=remaining)
    lab.reading = result
    lab.event = lambda phase: move_clock(lab, clock, seconds) if phase == 'exact-4' else None
    row = lab.resume(when)[0]
    assert row[1] == muse.OUTAGE and lab.exact_reads[-1] == (VERSION, remaining)
    assert not (lab.place / (VERSION + '.change')).exists()
    assert lab.current == published and not lab.restores and not lab.alarms
    lab.elapsed = 0
    if remaining == 30:
        assert lab.resume(when + timedelta(minutes=1))[0][1] == muse.OUTAGE
        assert len(lab.exact_reads) == 4
        lab.reading = release()
        assert lab.resume(DUE + 2 * muse.HOUR)[0][1] == 'unchanged'
    else:
        assert lab.resume(end)[0][1] == 'watch ended'
        assert [alarm[-1] for alarm in lab.alarms] == [muse.OUTAGE] * 2
    assert not lab.restores and len(lab.discoveries) == len(lab.publishes) == 1


def test_timely_last_observation_keeps_original_restore_and_alarm_duties(lab):
    lab.daily()
    lab.finish()
    end = DUE + muse.DAY
    lab.reading = release(data=b'drift')
    lab.restore_ok = False
    lab.unsent.add('security')

    def just_in_time(phase):
        if phase == 'exact-4':
            lab.clock += timedelta(seconds=2) - timedelta(microseconds=1)
            lab.elapsed += 1.999999

    lab.event = just_in_time
    assert lab.resume(end - timedelta(seconds=2))[0][1] == muse.CHANGED
    note = muse.Notice.read(lab.place, VERSION + '.change')
    assert note.at == (end - timedelta(microseconds=1)).isoformat()
    assert note.pending == ('security',) and not note.restored
    lab.restore_ok = True
    lab.unsent.clear()
    lab.resume(end + muse.HOUR)
    lab.resume(end + muse.DAY)
    assert lab.current == lab.old and lab.restores == [lab.restores[0]] * 2
    assert [alarm[0] for alarm in lab.alarms] == ['security', 'desk', 'security']
    assert lab.alarms[0] == lab.alarms[2] and len(lab.exact_reads) == 4


def test_clock_reversal_at_the_chain_claim_cannot_spend_in_the_gap(lab, monkeypatch):
    eligible = delayed_discovery(lab) + muse.DAY
    advance = chain.advance

    def rewind(*args, **kwargs):
        lab.clock = eligible - timedelta(microseconds=1)
        return advance(*args, **kwargs)

    monkeypatch.setattr(chain, 'advance', rewind)
    with pytest.raises(muse.Hold):
        lab.finish(eligible)
    assert len(lab.exact_reads) == 2 and not lab.actions and not lab.publishes


def test_swallowed_bad_clock_read_does_not_revive_an_hourly_result(lab, monkeypatch):
    lab.daily()
    lab.finish()

    def uncertain(version, *, remaining):
        lab.elapsed = float('nan')
        try:
            remaining()
        except muse.Hold:
            pass
        lab.elapsed = 0
        return muse.Withdrawn(version)

    monkeypatch.setattr(lab, 'exact', uncertain)
    for hour in (1, 2):
        assert lab.resume(DUE + hour * muse.HOUR)[0][1] == muse.OUTAGE
    assert [alarm[-1] for alarm in lab.alarms] == [muse.OUTAGE] * 2
    assert not lab.restores and not (lab.place / (VERSION + '.change')).exists()
