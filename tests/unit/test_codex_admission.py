"""Synthetic observations only. No ship, program, pool access or disposable launch."""

from dataclasses import asdict, replace
import hashlib
import json
import warnings

import pytest

from quarterdeck import release_qualification as qualification
from quarterdeck.harness import codex_admission as admission, codex_cases


VERSION = '0.999.2'
DAY = '2030-12-31'
TARGET = 'x86_64-unknown-linux-musl'
DIGEST = '1' * 64
PATH = f'runtime/programs/codex-{VERSION}-{TARGET}-{DIGEST}/bin/codex'
CONTRACT = '2' * 64
IDENTITY = '3' * 64
POOL = 'synthetic'


def campaign():
    release = qualification.Release('codex', 'openai.codex', VERSION, TARGET, IDENTITY,
                                    DIGEST, CONTRACT, 'subscription')
    cases = {case: {'sha256': f'{index:064x}', 'bytes': 16}
             for index, case in enumerate(codex_cases.CASES, 1)}
    state = qualification.State(asdict(release), list(cases), used_date=DAY, result='passed',
                                measurement_contract=CONTRACT, cases=cases)
    return state, dict(release=asdict(release), cases={k: v.copy() for k, v in cases.items()})


def check_history():
    # The check completed after midnight. Only the original look fixes the claim day.
    event = dict(sequence=2, outcome='passed', reason='passed', version=VERSION,
                 at='2031-01-01T00:01:15+00:00', step='complete')
    return dict(format=1, harness='codex', latest_attempt=event, definitive=event.copy())


def fake_run(phase):
    staged = admission.Staged(VERSION, DIGEST, TARGET, PATH, IDENTITY)
    token = ('4' if phase == 'counted' else '5') * 32
    claim = admission.Claim(phase, token, DAY, POOL, CONTRACT, '6' * 40, '7' * 40, staged)
    cleanup = admission.Cleanup(token, 0, False, False, True, False)
    route = dict(name=POOL, route=dict(provider='openai', address='default'),
                 kind='subscription', paid_by_key=False)
    return admission.Run(claim, staged, staged, PATH, DIGEST, VERSION, route, cleanup)


@pytest.fixture
def counted():
    return admission.Counted(fake_run('counted'), *campaign())


@pytest.fixture
def passed(counted):
    result = admission.verify_counted(counted.run.claim, counted)
    assert result.outcome == 'passed'
    return result


@pytest.fixture
def ordinary(passed):
    return admission.Ordinary(fake_run('ordinary'), passed.sha256, False, 0, check_history(),
                              True, PATH, DIGEST, VERSION, '2031-01-01T00:01:14+00:00')


def test_replay_on_original_day_with_reviewed_state(counted, passed, ordinary):
    assert admission.verify_counted(counted.run.claim, counted) == passed
    assert passed.claim.day == DAY and len(passed.sha256) == 64
    result = admission.verify_ordinary(ordinary.run.claim, ordinary, passed)
    assert result.outcome == 'passed' and result.claim.day == DAY
    assert result.sha256 != passed.sha256 and result.claim.token != passed.claim.token
    assert admission.verify_ordinary(ordinary.run.claim, ordinary, passed) == result
    # Only the matching reviewed state's cases can justify an admitted historical receipt.
    other, _ = campaign()
    other.cases['receipt']['sha256'] = 'f' * 64
    assert admission.verify_counted(counted.run.claim, replace(counted, state=other)) == admission.UNCERTAIN


def test_absence_grants_nothing(counted, passed, ordinary):
    assert admission.verify_counted(None, counted) == admission.INCOMPLETE
    assert admission.verify_counted(counted.run.claim, None) == admission.INCOMPLETE
    assert admission.verify_ordinary(None, ordinary, passed) == admission.INCOMPLETE
    assert admission.verify_ordinary(ordinary.run.claim, None, passed) == admission.INCOMPLETE
    assert admission.verify_ordinary(ordinary.run.claim, ordinary, None) == admission.INCOMPLETE
    assert admission.verify_ordinary(passed.claim, ordinary, passed) == admission.UNCERTAIN
    assert admission.verify_counted(ordinary.run.claim, ordinary) == admission.UNCERTAIN
    for field in ('run', 'state', 'admitted'):
        proof = replace(counted, **{field: None})
        assert admission.verify_counted(passed.claim, proof) == admission.INCOMPLETE
    for field in ('run', 'history'):
        proof = replace(ordinary, **{field: None})
        assert admission.verify_ordinary(ordinary.run.claim, proof, passed) == admission.INCOMPLETE
    assert admission.verify_ordinary(ordinary.run.claim, ordinary, admission.INCOMPLETE) == admission.INCOMPLETE


@pytest.mark.parametrize('change', [
    dict(phase='unknown'), dict(day='2031-01-01'), dict(pool='other'), dict(contract='a'*64),
    dict(token='a'*32), dict(commit='a'*40), dict(tree='a'*40), dict(candidate=None),
])
def test_claim_must_be_the_one_used(counted, ordinary, passed, change):
    assert admission.verify_counted(replace(counted.run.claim, **change), counted) == admission.UNCERTAIN
    assert admission.verify_ordinary(replace(ordinary.run.claim, **change), ordinary, passed) == admission.UNCERTAIN


@pytest.mark.parametrize('change', [
    dict(day='2030-02-29'), dict(day=None), dict(pool=''), dict(contract='0'),
    dict(token=''), dict(commit=None), dict(tree=''), dict(phase='ordinary'),
])
def test_even_matching_bad_claims_fail(counted, change):
    claim = replace(counted.run.claim, **change)
    run = replace(counted.run, claim=claim, cleanup=replace(counted.run.cleanup, token=claim.token))
    assert admission.verify_counted(claim, replace(counted, run=run)) == admission.UNCERTAIN


@pytest.mark.parametrize('change', [
    dict(version='0.999.1'), dict(digest='f'*64), dict(path=PATH + '.other'),
    dict(target='aarch64-unknown-linux-musl'), dict(release_identity='f'*64),
])
@pytest.mark.parametrize('where', ['before', 'after'])
def test_staged_identity_brackets_both_phases(counted, passed, ordinary, where, change):
    def altered(proof):
        other = replace(proof.run.before, **change)
        return replace(proof, run=replace(proof.run, **{where: other}))
    assert admission.verify_counted(counted.run.claim, altered(counted)) == admission.UNCERTAIN
    assert admission.verify_ordinary(ordinary.run.claim, altered(ordinary), passed) == admission.UNCERTAIN


@pytest.mark.parametrize('change', [
    dict(path='bin/codex'), dict(digest='f'*64), dict(version='0.999.1'),
    dict(pool_route=None), dict(cleanup=None), dict(claim=None),
])
def test_missing_or_different_observation(counted, passed, ordinary, change):
    bad = replace(counted, run=replace(counted.run, **change))
    assert admission.verify_counted(counted.run.claim, bad) == admission.UNCERTAIN
    bad = replace(ordinary, run=replace(ordinary.run, **change))
    assert admission.verify_ordinary(ordinary.run.claim, bad, passed) == admission.UNCERTAIN


@pytest.mark.parametrize('change', [
    dict(name='another'), dict(kind='endpoint'), dict(paid_by_key=True), dict(paid_by_key=0),
    dict(route=dict(provider='other', address='default')),
])
def test_subscription_evidence_is_independent(counted, ordinary, passed, change):
    for proof in (counted, ordinary):
        proof.run.pool_route.update(change)
    assert admission.verify_counted(counted.run.claim, counted) == admission.UNCERTAIN
    assert admission.verify_ordinary(ordinary.run.claim, ordinary, passed) == admission.UNCERTAIN


@pytest.mark.parametrize('change', [
    dict(exit_code=1), dict(exit_code=False), dict(exit_code=None), dict(token='a'*32),
    dict(skipped=True), dict(retained=True), dict(removed=False), dict(removed=None), dict(notice=True),
])
def test_both_runs_require_own_teardown(counted, passed, ordinary, change):
    def altered(proof):
        return replace(proof, run=replace(proof.run, cleanup=replace(proof.run.cleanup, **change)))
    assert admission.verify_counted(counted.run.claim, altered(counted)) == admission.UNCERTAIN
    assert admission.verify_ordinary(ordinary.run.claim, altered(ordinary), passed) == admission.UNCERTAIN


@pytest.mark.parametrize('change', [
    dict(result='attempting'), dict(teardown_pending=True), dict(reserved='launch'),
    dict(used_date='2031-01-01'), dict(used_date=None), dict(cases={}), dict(required=[]),
    dict(measurement_contract='f'*64), dict(pool_route={}), dict(release={}),
])
def test_counted_requires_complete_matching_campaign(counted, change):
    proof = replace(counted, state=replace(counted.state, **change))
    assert admission.verify_counted(proof.run.claim, proof) == admission.UNCERTAIN


@pytest.mark.parametrize('case', ['truncated', 'excess', 'mismatch'])
def test_counted_requires_exact_admitted_receipt(counted, case):
    if case == 'truncated':
        del counted.admitted['cases']['startup-record']
    elif case == 'excess':
        for cases in (counted.admitted['cases'], counted.state.cases):
            cases['turn']['bytes'] = qualification.SAVED_EVIDENCE_BYTES + 1
    else:
        counted.admitted['release']['manifest_digest'] = 'e' * 64
    assert admission.verify_counted(counted.run.claim, counted) == admission.UNCERTAIN


@pytest.mark.parametrize('change', [
    dict(minimal=True), dict(minimal=None), dict(mark_absent_before=False),
    dict(previous_sequence=1), dict(previous_sequence=False), dict(tested_path='bin/codex'),
    dict(tested_version='0.999.1'), dict(tested_digest='f'*64), dict(checked=''),
    dict(checked='2031-01-01T00:03:00+00:00'), dict(counted_sha256='0'*64),
])
def test_ordinary_requires_fresh_nonminimal_tested_mark(ordinary, passed, change):
    assert admission.verify_ordinary(ordinary.run.claim, replace(ordinary, **change), passed) == admission.UNCERTAIN


@pytest.mark.parametrize('event', ['latest_attempt', 'definitive'])
def test_ordinary_requires_matching_latest_and_definitive(ordinary, passed, event):
    ordinary.history[event]['version'] = '0.999.1'
    assert admission.verify_ordinary(ordinary.run.claim, ordinary, passed) == admission.UNCERTAIN


def test_ordinary_cannot_reuse_counted_claim_or_other_pass(ordinary, passed):
    claim = ordinary.run.claim
    for change in (dict(token=claim.token), dict(day='2031-01-01'), dict(contract='f'*64), dict(pool='other'),
                   dict(commit='e'*40), dict(candidate=replace(claim.candidate, release_identity='e'*64))):
        wrong = replace(passed, claim=replace(passed.claim, **change))
        assert admission.verify_ordinary(claim, ordinary, wrong) == admission.UNCERTAIN
    assert admission.verify_ordinary(claim, ordinary, admission.UNCERTAIN) == admission.UNCERTAIN


def test_agreement_on_wrong_entry_point_cannot_grant_a_pass(counted):
    run = counted.run
    other = replace(run.before, path=PATH + '.old')
    claim = replace(run.claim, candidate=other)
    run = replace(run, claim=claim, before=other, after=other, path=other.path)
    assert admission.verify_counted(claim, replace(counted, run=run)) == admission.UNCERTAIN


def test_campaign_day_cannot_be_replaced_by_execution_day(counted):
    claim = replace(counted.run.claim, day='2031-01-01')
    proof = replace(counted, run=replace(counted.run, claim=claim))
    assert admission.verify_counted(claim, proof) == admission.UNCERTAIN


def test_unknown_latest_attempt_cannot_reuse_the_previous_pass(ordinary, passed):
    ordinary.history['latest_attempt'] = dict(sequence=3, outcome='unknown', reason='incomplete',
                                              at=None, version=None, step=None)
    assert admission.verify_ordinary(ordinary.run.claim, ordinary, passed) == admission.UNCERTAIN


def test_unknown_teardown_is_uncertain_even_without_receipt(counted):
    run = replace(counted.run, cleanup=None)
    assert admission.verify_counted(run.claim, replace(counted, admitted=None, run=run)) == admission.UNCERTAIN


@pytest.mark.parametrize('wide', [False, True], ids=['ordinary-width', 'widest-fields'])
def test_counted_evidence_fits_the_chain_and_hashes_the_same_bytes(counted, wide, request):
    # Model only case hashes and byte counts. Both copies must survive the conversion.
    proof = counted
    if wide:
        version, target = '0.999999.999999', 'aarch64-unknown-linux-musl'
        path = f'runtime/programs/codex-{version}-{target}-{DIGEST}/bin/codex'
        staged = replace(proof.run.before, version=version, target=target, path=path)
        claim = replace(proof.run.claim, candidate=staged, commit='6'*64, tree='7'*64, pool='p'*128)
        run = replace(proof.run, claim=claim, before=staged, after=staged, version=version,
                      path=path, pool_route=dict(proof.run.pool_route, name=claim.pool))
        proof = replace(proof, run=run)
        for release in (proof.state.release, proof.admitted['release']):
            release.update(version=version, platform=target)
        for cases in (proof.state.cases, proof.admitted['cases']):
            for case in cases.values():
                case['bytes'] = qualification.SAVED_EVIDENCE_BYTES

    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')

    data = asdict(proof)
    raw = canonical(data)
    result = admission.verify_counted(proof.run.claim, proof)
    assert result.outcome == 'passed' and result.sha256 == hashlib.sha256(raw).hexdigest()
    assert len(data['state']['cases']) == len(data['admitted']['cases']) == 13
    sizes = {key: len(canonical(value)) for key, value in data.items()}
    sizes.update(path=len(proof.run.path.encode('ascii')), total=len(raw))
    assert sizes['path'] <= 256 and sizes['total'] <= 8192, sizes
    if any('test_codex_admission.py' in str(arg) for arg in request.config.args):
        warnings.warn(f'Codex counted canonical bytes {sizes}')
