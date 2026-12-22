"""Generated facts only. The native start below is a list append, never a program."""

from dataclasses import replace
import hashlib
import json
from threading import Event, Thread

import pytest

from quarterdeck import release_chain as chain, release_qualification as native, release_retest as retry


def sha(label):
    return hashlib.sha256(label.encode()).hexdigest()


BATCH = retry.Batch('example', sha('bundle'), sha('verified pin'), sha('baseline'), sha('batch'), 1, 100)


def attempt(n, contract, predecessor=None, *, spend=None):
    return retry.Attempt(n, retry.digest(BATCH), sha(f'claim {n}'), predecessor, sha(contract),
                         sha(f'result {n}'), sha(f'evidence {n}'), n * 10, 'reader-only',
                         'confirmed', 'settled', sha(f'teardown {n}'), spend)


SCHEDULED = attempt(1, 'original')
LEGACY = attempt(2, 'legacy', SCHEDULED.claim)


def snapshot(*rows, contract='fixed'):
    correction = retry.Correction(sha('commit ' + contract)[:40], sha('tree ' + contract)[:40], sha(contract))
    review = retry.Review(sha(f'review {contract} {len(rows)}'), retry.history_digest(rows), sha('comparison'),
                          rows[-1].evidence, rows[-1].contract, correction, rows[-1].finished + 1)
    return retry.Snapshot(BATCH, BATCH, 'current', review.at + 1, tuple(row.claim for row in rows),
                          rows, review, correction, correction)


READY = snapshot(SCHEDULED, LEGACY)


def consume(runtime, facts=READY, *, clock=None):
    return retry.consume(runtime, BATCH.program, BATCH.artifact, lambda: facts, clock or (lambda: facts.verified_at))


def claims(runtime):
    return sorted(runtime.rglob('reviewed-v1/*/*.json'))


def test_first_reader_hold_can_use_the_same_batch_immediately(tmp_path):
    facts = snapshot(SCHEDULED)
    retry.assess(facts, facts.verified_at)
    consume(tmp_path, facts)
    path, = claims(tmp_path)
    saved = json.loads(path.read_bytes())
    assert saved['ordinal'] == 2
    assert saved['binding'] == retry.digest(BATCH)
    assert saved['at'] == facts.verified_at


def test_claim_precedes_native_marker_and_is_never_a_restart_ticket(tmp_path):
    events = []

    def spend():
        reference = consume(tmp_path)
        path, = claims(tmp_path)
        assert path.name == sha('fixed') + '.json'
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        claim = json.loads(path.read_bytes())
        assert reference == hashlib.sha256(chain.canonical(claim)).hexdigest()
        assert claim['ordinal'] == 3 and claim['predecessor'] == LEGACY.claim
        events.append('spent')

    def save(row):
        assert row.result == 'attempting'
        events.append('native')

    claim = native._batch_claim('2030-01-01', spend)
    state = native.State({}, [])
    assert claim(replace(state, used_date='2030-01-01'), None, save) is None
    assert not events
    current = claim(state, None, save)
    events.append('start')
    assert claim(current, None, save) is None
    with pytest.raises(retry.Held, match='unmatched'):
        claim(state, None, save)
    assert events == ['spent', 'native', 'start']
    assert chain.records(tmp_path, BATCH.program) == []


@pytest.mark.parametrize('contract', ['original', 'legacy', 'fixed'])
def test_no_rollback_to_any_spent_pair_even_after_new_review(tmp_path, contract):
    previous = consume(tmp_path)
    third = attempt(3, 'fixed', LEGACY.claim, spend=previous)
    with pytest.raises(retry.Held, match='already spent'):
        consume(tmp_path, snapshot(SCHEDULED, LEGACY, third, contract=contract))
    assert len(claims(tmp_path)) == 1


def test_later_review_requires_a_new_terminal_hold_and_fresh_contract(tmp_path):
    repeated = replace(LEGACY, contract=SCHEDULED.contract)
    previous = consume(tmp_path, snapshot(SCHEDULED, repeated))
    first, = claims(tmp_path)
    saved = first.read_bytes()
    third = attempt(3, 'fixed', repeated.claim, spend=previous)
    later = snapshot(SCHEDULED, repeated, third, contract='newer')
    with pytest.raises(retry.Held, match='review does not bind'):
        consume(tmp_path, replace(later, review=replace(later.review, prior=READY.review.prior)))
    with pytest.raises(retry.Held, match='reused review'):
        consume(tmp_path, replace(later, review=replace(later.review, receipt=READY.review.receipt)))
    with pytest.raises(retry.Held, match='conflicting spend'):
        consume(tmp_path, snapshot(replace(SCHEDULED, result=sha('changed')), repeated, third, contract='newer'))
    second = consume(tmp_path, later)
    assert previous != second and first.read_bytes() == saved
    fourth = attempt(4, 'newer', third.claim, spend=second)
    with pytest.raises(retry.Held, match='already spent'):
        consume(tmp_path, snapshot(SCHEDULED, repeated, third, fourth, contract='fixed'))
    assert len(claims(tmp_path)) == 2


@pytest.mark.parametrize('change', [
    {'launch': 'unknown'}, {'tools': 'unknown'}, {'tools': 'running'}, {'teardown': ''},
    {'outcome': 'mixed'}, {'outcome': 'regression'}, {'outcome': 'passed'}, {'outcome': 'held'},
    {'outcome': 'quiet'}, {'outcome': 'unknown'}, {'outcome': 'pending'}, {'result': ''},
    {'evidence': ''}, {'contract': ''}, {'binding': sha('another pin')}, {'ordinal': 3},
    {'ordinal': True}, {'claim': SCHEDULED.claim}, {'predecessor': None}, {'finished': 9},
    {'spend': sha('missing')},
])
def test_only_a_proved_terminal_reader_hold_can_be_reviewed(tmp_path, change):
    with pytest.raises(retry.Held):
        consume(tmp_path, snapshot(SCHEDULED, replace(LEGACY, **change)))
    assert claims(tmp_path) == []


@pytest.mark.parametrize('facts', [
    replace(READY, inventory=()), replace(READY, history=()), replace(READY, review=None),
    replace(READY, inventory=READY.inventory + (sha('unmatched campaign'),)),
    replace(READY, history=(LEGACY, SCHEDULED)),
    snapshot(replace(SCHEDULED, launch='unknown'), LEGACY),
    replace(READY, review=replace(READY.review, comparison='')),
    replace(READY, review=replace(READY.review, receipt='')),
    replace(READY, review=replace(READY.review, old_contract=SCHEDULED.contract)),
    replace(READY, review=replace(READY.review, evidence=sha('separate unpinned observation'))),
    replace(READY, review=replace(READY.review, at=LEGACY.finished - 1)),
    replace(READY, installed=replace(READY.installed, tree=sha('reverted'))),
    replace(READY, landed=replace(READY.landed, commit=sha('other build'))),
    replace(READY, installed=replace(READY.installed, contract=sha('different'))),
    replace(READY, current=None), replace(READY, current=replace(BATCH, pin=sha('new archive'))),
    replace(READY, current=replace(BATCH, baseline=sha('new baseline'))),
    replace(READY, current=replace(BATCH, batch=sha('another day'))),
    replace(READY, current=replace(BATCH, deadline=101)), replace(READY, verified_at=LEGACY.finished),
    replace(READY, current=replace(BATCH, artifact=sha('new bytes'))),
    replace(READY, source='withdrawn'), replace(READY, source='superseded'),
])
def test_missing_or_conflicting_proofs_never_spend(tmp_path, facts):
    with pytest.raises(retry.Held):
        consume(tmp_path, facts)
    assert claims(tmp_path) == []


def test_recheck_after_preview_under_lock_and_never_refresh_expiry(tmp_path):
    retry.assess(READY, 23)
    with pytest.raises(retry.Held, match='next look'):
        consume(tmp_path, replace(READY, source='inconclusive'))
    with pytest.raises(retry.Held, match='window'):
        consume(tmp_path, clock=lambda: BATCH.deadline)
    extended = replace(BATCH, deadline=200)
    with pytest.raises(retry.Held, match='conflicting native history'):
        consume(tmp_path, replace(READY, original=extended, current=extended), clock=lambda: 101)
    assert claims(tmp_path) == []


def test_one_caller_under_the_same_program_lock(tmp_path):
    entered, release = Event(), Event()
    results = []

    def read():
        entered.set()
        assert release.wait(10)
        return READY

    def winner():
        results.append(retry.consume(tmp_path, BATCH.program, BATCH.artifact, read, lambda: 23))

    thread = Thread(target=winner)
    thread.start()
    try:
        assert entered.wait(10)
        with pytest.raises(retry.Held, match='busy'):
            consume(tmp_path)
    finally:
        release.set()
        thread.join()
    with pytest.raises(retry.Held, match='unmatched'):
        consume(tmp_path, snapshot(SCHEDULED, LEGACY, contract='competing'))
    assert len(results) == len(claims(tmp_path)) == 1


@pytest.mark.parametrize('cut', ['before', 'after', 'readback', 'expired', 'native'])
def test_interruptions_never_repeat_a_durable_spend(tmp_path, monkeypatch, cut):
    durable = chain._durable

    def write(*args, **kwargs):
        assert kwargs['exclusive'] is True
        if cut == 'before':
            raise OSError('interrupted')
        durable(*args, **kwargs)
        if cut == 'after':
            raise OSError('interrupted')

    def native_write(state):
        assert cut == 'native'
        raise OSError('interrupted')

    ticks = iter([23, BATCH.deadline if cut == 'expired' else 24])
    claim = native._batch_claim('2030-01-01', lambda: consume(tmp_path, clock=ticks.__next__))
    with monkeypatch.context() as patch:
        patch.setattr(chain, '_durable', write)
        if cut == 'readback':
            patch.setattr(chain, '_read_json', lambda path: {})
        with pytest.raises((retry.Held, OSError)):
            claim(native.State({}, []), None, native_write)
    if cut == 'before':
        assert claims(tmp_path) == []
        consume(tmp_path)
    else:
        with pytest.raises(retry.Held, match='unmatched'):
            consume(tmp_path)
    assert len(claims(tmp_path)) == 1
