"""Synthetic observations only. No ship, program, pool access or disposable launch."""

from dataclasses import asdict, replace
import hashlib
import json
from types import SimpleNamespace
import warnings

import pytest

from quarterdeck import release_discovery, release_qualification as qualification
from quarterdeck.harness import codex_admission as admission, codex_cases, codex_collection as collection


VERSION = '0.999.2'
DAY = '2030-12-31'
TARGET = 'x86_64-unknown-linux-musl'
DIGEST = '1' * 64
PATH = f'runtime/programs/codex-{VERSION}-{TARGET}-{DIGEST}/bin/codex'
CONTRACT = '2' * 64
IDENTITY = '3' * 64
POOL = 'synthetic'
SPEND = dict(counted='2030-12-31T23:59:51.134000+00:00', ordinary='2030-12-31T23:59:57.420000+00:00')
START = dict(counted='2030-12-31T23:59:52+00:00', ordinary='2030-12-31T23:59:58+00:00')
CHECK_START = '2031-01-01T00:00:00.158000+00:00'
OBSERVED = '2031-01-01T00:01:16+00:00'
FINISH = dict(counted='2030-12-31T23:59:55+00:00', ordinary='2031-01-01T00:01:17+00:00')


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


def run_evidence(claim):
    pin = dict(path=claim.candidate.path, digest=claim.candidate.digest, version=claim.candidate.version)
    code = dict(commit=claim.commit, tree=claim.tree, contract=claim.contract, clean=True, verified=True)
    origin = dict(**code, receipt_sha256='a'*64)
    launch = dict(**pin, entry=pin['path'], pool=claim.pool,
                  provider_route=dict(provider='openai', address='default'), notice=False)
    counted = claim.phase == 'counted'
    return dict(started_at=START[claim.phase], finished_at=FINISH[claim.phase],
                origin_before=origin, origin_after=origin.copy(),
                copy=dict(**code, pin=pin), task=launch, wake=None if counted else launch.copy(),
                consumption=dict(day=DAY, consumed=True, history='unused') if counted else None)


def fake_run(phase):
    staged = admission.Staged(VERSION, DIGEST, TARGET, PATH, IDENTITY)
    token = ('4' if phase == 'counted' else '5') * 32
    claim = admission.Claim(phase, token, DAY, POOL, CONTRACT, '6' * 40, '7' * 40, staged, SPEND[phase])
    cleanup = admission.Cleanup(token, 0, False, False, True, False)
    route = dict(name=POOL, route=dict(provider='openai', address='default'),
                 kind='subscription', paid_by_key=False)
    return admission.Run(claim, staged, staged, PATH, DIGEST, VERSION, route, cleanup, **run_evidence(claim))


def counted_proof(run, state, admitted):
    text = json.dumps(asdict(state), allow_nan=False) + '\n'
    measured = [[key, state.cases[key]] for key in state.required]
    return admission.Counted(run, state, admitted, hashlib.sha256(text.encode('ascii')).hexdigest(), text,
                             hashlib.sha256(encoded(measured)).hexdigest(), True)


@pytest.fixture
def counted():
    return counted_proof(fake_run('counted'), *campaign())


@pytest.fixture
def passed(counted):
    result = admission.verify_counted(counted.run.claim, counted)
    assert result.outcome == 'passed'
    return result


@pytest.fixture
def ordinary(passed):
    return admission.Ordinary(fake_run('ordinary'), passed.sha256, False, 0, check_history(),
                              True, PATH, DIGEST, VERSION, '2031-01-01T00:01:14+00:00',
                              CHECK_START, OBSERVED, True, True, passed.claim.token)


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
                      path=path, pool_route=dict(proof.run.pool_route, name=claim.pool), **run_evidence(claim))
        for release in (proof.state.release, proof.admitted['release']):
            release.update(version=version, platform=target)
        for cases in (proof.state.cases, proof.admitted['cases']):
            for case in cases.values():
                case['bytes'] = qualification.SAVED_EVIDENCE_BYTES
        proof = counted_proof(run, proof.state, proof.admitted)

    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')

    data = asdict(proof)
    raw = canonical(data)
    result = admission.verify_counted(proof.run.claim, proof)
    assert result.outcome == 'passed' and result.sha256 == hashlib.sha256(raw).hexdigest()
    assert len(data['state']['cases']) == len(data['admitted']['cases']) == 13
    sizes = {key: len(canonical(value)) for key, value in data.items()}
    sizes.update(path=len(proof.run.path.encode('ascii')), total=len(raw))
    assert sizes['path'] <= 256 and sizes['total'] <= admission.PROOF_BYTES, sizes
    if any('test_codex_admission.py' in str(arg) for arg in request.config.args):
        warnings.warn(f'Codex counted canonical bytes {sizes}')


def wire(value):
    return json.loads(json.dumps(asdict(value), sort_keys=True, allow_nan=False))


def encoded(data):
    return json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')


def test_json_round_trip_and_reconstituted_counted_result(counted, ordinary, passed):
    for item in (counted.run.before, counted.run.claim, counted.run, counted.run.cleanup,
                 counted.state, counted, ordinary, passed, admission.UNCERTAIN, admission.INCOMPLETE):
        assert admission._from_json(type(item), wire(item)) == item

    counted_claim = wire(counted.run.claim)
    first = wire(counted)
    result = admission.verify_counted_json(counted_claim, first)
    assert result == wire(passed) == dict(outcome='passed', claim=counted_claim,
                                          sha256=hashlib.sha256(encoded(first)).hexdigest())
    # The generic chain keeps the proof separately and reconstructs the
    # counted claim from its own fields before invoking the ordinary verifier.
    prior = json.loads(encoded(dict(outcome=result['outcome'], claim=wire(counted.run.claim),
                                    sha256=result['sha256'])))
    assert prior == result and prior['claim'] is not result['claim']
    second = wire(ordinary)
    claim = wire(ordinary.run.claim)
    checked = admission.verify_ordinary_json(claim, second, prior)
    assert checked == dict(outcome='passed', claim=claim, sha256=hashlib.sha256(encoded(second)).hexdigest())
    assert admission._from_json(admission.Result, checked) == admission.verify_ordinary(
        ordinary.run.claim, ordinary, passed)
    assert (first, second, prior) == (wire(counted), wire(ordinary), wire(passed))


def test_json_held_results_have_no_claim_or_digest(counted, ordinary, passed):
    incomplete = dict(outcome='incomplete', claim=None, sha256=None)
    uncertain = dict(outcome='uncertain', claim=None, sha256=None)
    assert admission.verify_counted_json(wire(counted.run.claim), None) == incomplete
    assert admission.verify_ordinary_json(wire(ordinary.run.claim), None, wire(passed)) == incomplete
    assert admission.verify_ordinary_json(wire(ordinary.run.claim), wire(ordinary), incomplete) == incomplete
    assert admission.verify_ordinary_json(wire(ordinary.run.claim), wire(ordinary), uncertain) == uncertain
    assert admission.verify_counted_json(wire(ordinary.run.claim), wire(counted)) == uncertain
    assert admission.verify_ordinary_json(wire(ordinary.run.claim), wire(ordinary), None) == uncertain


def test_json_every_record_requires_all_and_only_its_fields(counted, ordinary, passed):
    for record in (counted, ordinary, passed, admission.INCOMPLETE, counted.state,
                   counted.run, counted.run.claim, counted.run.before, counted.run.cleanup):
        data = wire(record)
        for key in data:
            partial = data.copy()
            del partial[key]
            with pytest.raises(ValueError):
                admission._from_json(type(record), partial)
        with pytest.raises(ValueError):
            admission._from_json(type(record), dict(data, extra=None))
    for field in wire(counted.state):
        proof = wire(counted)
        del proof['state'][field]
        assert admission.verify_counted_json(wire(counted.run.claim), proof) == wire(admission.UNCERTAIN)


@pytest.mark.parametrize(('path', 'bad'), [
    ('run.cleanup.exit_code', False), ('run.cleanup.skipped', 0), ('run.cleanup.removed', 1),
    ('run.pool_route.paid_by_key', 0), ('run.before.version', None), ('run.after.digest', 1),
    ('run.claim.day', True), ('state.failures', False), ('state.teardown_pending', 0),
    ('state.cases.turn.bytes', True), ('admitted.cases.turn.bytes', 16.0),
    ('state.required', tuple(codex_cases.CASES)), ('state.required', [1]),
    ('state.release', {1: 'codex'}), ('state.reason', float('nan')),
    ('state.measurement_contract', float('inf')), ('state.reserved', b''),
    ('admitted.release.version', None), ('run.pool_route.route.address', 0),
    ('run.claim.candidate.path', '/bin/codex'), ('run.path', 'bin/../codex'),
])
def test_counted_json_rejects_wrong_nested_types(counted, path, bad):
    proof = wire(counted)
    *parents, key = path.split('.')
    current = proof
    for step in parents:
        current = current[step]
    current[key] = bad
    assert admission.verify_counted_json(wire(counted.run.claim), proof) == wire(admission.UNCERTAIN)


@pytest.mark.parametrize(('path', 'bad'), [
    ('minimal', 0), ('previous_sequence', False), ('mark_absent_before', 1),
    ('history.format', True), ('history.latest_attempt.sequence', 2.0),
    ('history.definitive.sequence', True), ('run.cleanup.retained', 0),
    ('run.pool_route.route', {'provider': 'openai', 'address': 'default', 'extra': None}),
    ('counted_sha256', 'a'*64), ('tested_path', 'bin//codex'),
])
def test_ordinary_json_rejects_mismatches(ordinary, passed, path, bad):
    proof = wire(ordinary)
    *parents, key = path.split('.')
    current = proof
    for step in parents:
        current = current[step]
    current[key] = bad
    result = admission.verify_ordinary_json(wire(ordinary.run.claim), proof, wire(passed))
    assert result == wire(admission.UNCERTAIN)


@pytest.mark.parametrize('change', [
    dict(outcome='incomplete'), dict(outcome='held', claim=None, sha256=None),
    dict(outcome='incomplete', claim=None), dict(outcome='incomplete', sha256=None),
    dict(claim=None), dict(sha256=None), dict(proof={}), dict(sha256='0'*64),
])
def test_ordinary_json_requires_the_exact_result_shape(ordinary, passed, change):
    earlier = dict(wire(passed), **change)
    result = admission.verify_ordinary_json(wire(ordinary.run.claim), wire(ordinary), earlier)
    assert result == wire(admission.UNCERTAIN)


def test_json_rejects_non_json_before_canonicalization(counted, monkeypatch):
    def unexpected(*args):
        pytest.fail('encoded a value outside the JSON grammar')
    monkeypatch.setattr(admission, '_canonical', unexpected)
    for bad in (0.0, (1,), {1: 'value'}, object(), b'', float('nan')):
        proof = wire(counted)
        proof['state']['required'].append(bad)
        assert admission.verify_counted_json(wire(counted.run.claim), proof) == wire(admission.UNCERTAIN)


@pytest.mark.parametrize('kind', [admission.Counted, admission.Ordinary])
def test_proof_cap_counts_exact_canonical_ascii_bytes(counted, ordinary, passed, kind, monkeypatch):
    item = counted if kind is admission.Counted else ordinary
    proof = wire(item)
    # Count escaped characters as emitted. Use a synthetic observation for the
    # transport boundary, independent of the stricter semantic checks.
    field = proof['run']
    field['version'] = 'é'
    field['version'] += 'x' * (12288 - len(encoded(proof)))
    assert len(encoded(proof)) == admission.PROOF_BYTES == 12288
    assert asdict(admission._from_json(kind, proof)) == proof
    field['version'] += 'x'
    with pytest.raises(ValueError, match='oversized'):
        admission._from_json(kind, proof)
    def unexpected(*args):
        pytest.fail('oversized proof reached the typed verifier')
    monkeypatch.setattr(admission, 'verify_counted', unexpected)
    monkeypatch.setattr(admission, 'verify_ordinary', unexpected)
    if kind is admission.Counted:
        result = admission.verify_counted_json(wire(item.run.claim), proof)
    else:
        result = admission.verify_ordinary_json(wire(item.run.claim), proof, wire(passed))
    assert result == wire(admission.UNCERTAIN)


def test_json_pool_and_path_boundaries(counted):
    proof = wire(counted)
    claim = proof['run']['claim']
    route = proof['run']['pool_route']
    claim['pool'] = route['name'] = proof['run']['task']['pool'] = 'P' * 128
    assert admission.verify_counted_json(claim, proof)['outcome'] == 'passed'
    claim['pool'] = route['name'] = proof['run']['task']['pool'] = 'P' * 129
    assert admission.verify_counted_json(claim, proof) == wire(admission.UNCERTAIN)
    staged = wire(counted.run.before)
    staged['path'] = 'a/' + 'b'*254
    assert admission._from_json(admission.Staged, staged).path == staged['path']
    # A structurally admissible length must still match the exact staged bundle.
    claim['pool'] = route['name'] = proof['run']['task']['pool'] = POOL
    claim['candidate'] = proof['run']['before'] = proof['run']['after'] = staged
    proof['run']['path'] = staged['path']
    assert admission.verify_counted_json(claim, proof) == wire(admission.UNCERTAIN)
    for path in ('a/' + 'b'*255, '', '/bin/codex', 'a//b', 'a/./b', 'a/../b', 'a b'):
        with pytest.raises(ValueError):
            admission._from_json(admission.Staged, dict(staged, path=path))


def observations(proof, passed):
    """Separate JSON snapshots, including facts that do not survive teardown."""
    run = proof.run
    claim = wire(run.claim)
    events = []

    def observe(step, **data):
        events.append(dict(step=step, phase=claim['phase'], token=claim['token'], data=data))

    code = dict(commit=claim['commit'], tree=claim['tree'], contract=CONTRACT, clean=True)
    origin = dict(**code, receipt_sha256='a' * 64, verified=True)
    pin = dict(path=PATH, digest=DIGEST, version=VERSION)
    launch = dict(**pin, entry=PATH, pool=POOL, provider_route=run.pool_route['route'])
    qualifying = claim['phase'] == 'counted'
    if qualifying:
        observe('reserved', claim=claim, started_at=run.started_at, history='unused')
    else:
        observe('reserved', claim=claim, started_at=run.started_at, reverified=wire(passed))
    observe('origin_before', staged=wire(run.before), **origin)
    if qualifying:
        observe('consumed', day=DAY, consumed=True)
    observe('copy', **code, pin=pin, verified=True, pool_route=run.pool_route)
    if not qualifying:
        observe('check_start', minimal=False, mark_absent_before=True, previous_sequence=0,
                started_at=CHECK_START)
    observe('task_launch', **launch)
    if qualifying:
        observe('measured', cases=[[case, proof.state.cases[case]] for case in proof.state.required])
    observe('task_exit', notice=False)
    if not qualifying:
        observe('wake_launch', **launch)
        observe('wake_exit', notice=False)
        observe('check_result', passed=True, notice=False, unique=True, history=proof.history, observed_at=OBSERVED,
                tested_path=PATH, tested_digest=DIGEST, tested_version=VERSION, checked=proof.checked)
    observe('teardown', removed=True)
    observe('returned', exit_code=0, skipped=False, retained=False)
    if qualifying:
        observe('written', state=asdict(proof.state))
        observe('campaign', unique=True, readback=proof.readback, admitted=proof.admitted)
    observe('origin_after', staged=wire(run.after), finished_at=run.finished_at, **origin)
    return json.loads(json.dumps(events))


@pytest.fixture(params=['counted', 'ordinary'])
def trace(request, counted, ordinary, passed):
    if request.param == 'counted':
        def collect(events):
            return collection.collect_counted(wire(counted.run.claim), events)
        return collect, observations(counted, passed), counted

    def collect(events):
        return collection.collect_ordinary(wire(ordinary.run.claim), events, wire(passed))
    return collect, observations(ordinary, passed), ordinary


def sample(events, step):
    return next(event['data'] for event in events if event['step'] == step)


def test_collection_across_midnight_leaves_replay_to_the_chain(trace, passed):
    collect, events, proof = trace
    actual = collect(events)
    claim = wire(proof.run.claim)
    assert claim['day'] == DAY
    assert actual == dict(outcome='passed', claim=claim, proof=wire(proof),
                          sha256=hashlib.sha256(encoded(wire(proof))).hexdigest())
    # A chain can reverify its retained bytes without rerunning the collection.
    retained = actual.pop('proof')
    if claim['phase'] == 'counted':
        assert admission.verify_counted_json(claim, retained) == actual
    else:
        assert admission.verify_ordinary_json(claim, retained, wire(passed)) == actual
    events.clear()
    assert collect(events) == {'outcome': 'incomplete'}


def test_collection_interruptions_gaps_duplicates_and_crossed_invocations(trace):
    collect, events, proof = trace
    for i, event in enumerate(events):
        assert collect(events[:i]) == {'outcome': 'incomplete'}, event['step']
        if i + 1 < len(events):
            assert collect(events[:i] + events[i+1:]) == {'outcome': 'uncertain'}
            assert collect(events[:i] + [events[i+1], event] + events[i+2:]) == {'outcome': 'uncertain'}
        assert collect(events[:i] + [event] + events[i:]) == {'outcome': 'uncertain'}
        for change in (dict(token='f'*32), dict(phase='ordinary' if event['phase'] == 'counted' else 'counted')):
            assert collect(events[:i] + [dict(event, **change)] + events[i+1:]) == {'outcome': 'uncertain'}
        for key in event['data']:
            partial = event['data'].copy()
            del partial[key]
            assert collect(events[:i] + [dict(event, data=partial)] + events[i+1:]) == {'outcome': 'uncertain'}


@pytest.mark.parametrize('step, change', [
    ('origin_before', dict(verified=False)), ('origin_before', dict(contract='0'*64)),
    ('origin_after', dict(receipt_sha256='b'*64)), ('origin_after', dict(clean=False)),
    ('origin_after', dict(staged=dict(path=PATH))), ('origin_after', dict(tree='0'*40)),
    ('copy', dict(verified=False)), ('copy', dict(commit='0'*40)), ('copy', dict(tree='0'*40)),
    ('copy', dict(pool_route=dict(name='other'))), ('task_launch', dict(pool='other')),
    ('task_launch', dict(provider_route=dict(provider='openai', address='other'))),
    ('task_launch', dict(entry=PATH+'2')), ('task_launch', dict(digest='9'*64)),
    ('task_launch', dict(version='0.999.1')), ('task_exit', dict(notice=True)),
    ('teardown', dict(removed=1)), ('teardown', dict(removed=False)),
    ('returned', dict(retained=True)), ('returned', dict(skipped=True)), ('returned', dict(exit_code=False)),
    ('returned', dict(exit_code=1)), ('returned', dict(detail='private')), ('returned', dict(exit_code=0.0)),
    ('origin_after', dict(receipt_sha256='x'*admission.PROOF_BYTES)),
])
def test_collection_requires_independent_identity_and_cleanup(trace, step, change):
    collect, events, _ = trace
    sample(events, step).update(change)
    assert collect(events) == {'outcome': 'uncertain'}


@pytest.mark.parametrize('step, change', [
    ('reserved', dict(history=history)) for history in ('passed', 'prior-day', 'reviewed', 'legacy', 'ambiguous')
] + [
    ('consumed', dict(consumed=False)), ('consumed', dict(consumed=1)), ('consumed', dict(day='2031-01-01')),
    ('campaign', dict(unique=False)), ('campaign', dict(readback='{}\n')),
    ('campaign', dict(admitted={})), ('measured', dict(cases=[])),
])
def test_cached_or_ambiguous_counted_pass_cannot_supply_fresh_work(counted, passed, step, change):
    events = observations(counted, passed)
    sample(events, step).update(change)
    assert collection.collect_counted(wire(passed.claim), events) == {'outcome': 'uncertain'}


def test_measurements_must_be_fresh_ordered_and_match_the_terminal_state(counted, passed):
    events = observations(counted, passed)
    cases = sample(events, 'measured')['cases']
    for changed in (cases[::-1], cases + cases[:1], cases[:-1], [cases[0]] + cases[:-1]):
        sample(events, 'measured')['cases'] = changed
        assert collection.collect_counted(wire(passed.claim), events) == {'outcome': 'uncertain'}


@pytest.mark.parametrize('step, change', [
    ('check_start', dict(minimal=True)), ('check_start', dict(previous_sequence=1)),
    ('check_start', dict(mark_absent_before=False)), ('check_start', dict(started_at='2031-01-01T00:00:00')),
    ('wake_launch', dict(pool='other')), ('wake_launch', dict(path=PATH+'2')), ('wake_exit', dict(notice=True)),
    ('check_result', dict(unique=False)), ('check_result', dict(checked='2030-12-31T23:59:59+00:00')),
    ('check_result', dict(passed=False)), ('check_result', dict(notice=True)),
    ('check_result', dict(tested_digest='9'*64)), ('check_result', dict(checked='2031-01-01T00:01:16+00:00')),
])
def test_only_a_full_fresh_ordinary_check_before_teardown(ordinary, passed, step, change):
    events = observations(ordinary, passed)
    sample(events, step).update(change)
    assert collection.collect_ordinary(wire(ordinary.run.claim), events, wire(passed)) == {'outcome': 'uncertain'}


def test_separate_ordinary_reservation_must_bind_reverified_pass(ordinary, passed):
    events = observations(ordinary, passed)
    claim = wire(ordinary.run.claim)
    prior = wire(passed)
    wrong = dict(prior, sha256='f'*64)
    assert collection.collect_ordinary(claim, events, wrong) == {'outcome': 'uncertain'}
    sample(events, 'reserved')['reverified'] = wrong
    assert collection.collect_ordinary(claim, events, prior) == {'outcome': 'uncertain'}
    for changed in (dict(token=claim['token']), dict(day='2031-01-01'), dict(pool='other')):
        other = dict(prior, claim=dict(prior['claim'], **changed))
        sample(events, 'reserved')['reverified'] = other
        assert collection.collect_ordinary(claim, events, other) == {'outcome': 'uncertain'}


def test_written_state_and_independent_raw_readback_survive_canonical_replay(tmp_path, counted, passed):
    # Deliberately vary nested insertion order. The actual writer does not
    # sort mappings, even though the journal sorts all object keys later.
    state = counted.state
    state.cases['launch'] = dict(reversed(list(state.cases['launch'].items())))
    release_discovery.write_record(tmp_path, 'state.json', asdict(state))
    raw = (tmp_path / 'state.json').read_bytes()
    assert raw.endswith(b'\n') and raw != encoded(asdict(state)) + b'\n'
    events = observations(counted, passed)
    readback = sample(events, 'campaign')
    readback['readback'] = raw.decode('ascii')
    claim = wire(passed.claim)
    collected = collection.collect_counted(claim, events)
    assert collected['outcome'] == 'passed'
    retained = json.loads(encoded(collected.pop('proof')))
    assert retained['written_sha256'] == hashlib.sha256(raw).hexdigest()
    assert retained['readback'].encode('ascii') == raw
    assert admission.verify_counted_json(claim, retained) == collected
    for other in (raw.rstrip(), raw + b'\n', encoded(asdict(state)), counted.readback.encode(),
                  raw.replace(b'"passed"', b'"held"')):
        readback['readback'] = other.decode('ascii')
        assert collection.collect_counted(claim, events) == {'outcome': 'uncertain'}
        changed = dict(retained, readback=readback['readback'])
        assert admission.verify_counted_json(claim, changed) == wire(admission.UNCERTAIN)
    # Even matching hashes cannot turn a different state into the one admitted.
    other = raw.replace(b'"passed"', b'"held"')
    wrong = dict(retained, readback=other.decode(), written_sha256=hashlib.sha256(other).hexdigest())
    assert admission.verify_counted_json(claim, wrong) == wire(admission.UNCERTAIN)
    readback['readback'] = raw.decode('ascii')
    sample(events, 'written')['state'] = wire(state)
    assert collection.collect_counted(claim, events) == {'outcome': 'uncertain'}


@pytest.mark.parametrize('path, bad', [
    ('run.origin_before.commit', 'a'*40), ('run.origin_after.tree', 'a'*40),
    ('run.origin_after.receipt_sha256', 'f'*64), ('run.origin_before.verified', 1),
    ('run.copy.pin.digest', 'a'*64), ('run.copy.clean', 1), ('run.copy.contract', '0'*64),
    ('run.task.entry', 'other'), ('run.task.pool', 'other'), ('run.task.notice', 0),
    ('run.started_at', '2030-12-30T23:59:59+00:00'), ('run.finished_at', '2030-12-30T00:00:00+00:00'),
])
def test_retained_observations_checked_again(trace, passed, path, bad):
    collect, events, proof = trace
    retained = json.loads(encoded(collect(events)['proof']))
    *parents, field = path.split('.')
    data = retained
    for key in parents:
        data = data[key]
    data[field] = bad
    claim = wire(proof.run.claim)
    if claim['phase'] == 'counted':
        result = admission.verify_counted_json(claim, retained)
    else:
        result = admission.verify_ordinary_json(claim, retained, wire(passed))
    assert result == wire(admission.UNCERTAIN)


@pytest.mark.parametrize('change', [dict(consumed=1), dict(day='2031-01-01'), dict(history='reviewed')])
def test_retained_counted_consumption_and_measurement(counted, change):
    claim = wire(counted.run.claim)
    prior = wire(counted)
    prior['run']['consumption'].update(change)
    assert admission.verify_counted_json(claim, prior) == wire(admission.UNCERTAIN)
    for bad in (dict(unique=1), dict(measured_sha256='0'*64), dict(written_sha256='1'*64)):
        assert admission.verify_counted_json(claim, dict(wire(counted), **bad)) == wire(admission.UNCERTAIN)


def test_ordinary_requires_matching_reverified_result_and_both_seats(ordinary, counted):
    earlier = admission.verify_counted_json(wire(counted.run.claim), wire(counted))
    claim, proof = wire(ordinary.run.claim), wire(ordinary)
    assert admission.verify_ordinary_json(claim, proof, earlier)['outcome'] == 'passed'
    for change in (dict(counted_token='a'*32), dict(passed=False), dict(unique=False)):
        assert admission.verify_ordinary_json(claim, dict(proof, **change), earlier) == wire(admission.UNCERTAIN)
    for change in (dict(pool='other'), dict(entry=PATH+'2'), dict(notice=True), dict(provider_route={})):
        other = wire(ordinary)
        other['run']['wake'].update(change)
        assert admission.verify_ordinary_json(claim, other, earlier) == wire(admission.UNCERTAIN)
    assert 'verify_counted_json' in admission.verify_ordinary.__doc__
    assert 'verify_counted_json' in admission.verify_ordinary_json.__doc__


@pytest.mark.parametrize('mark, end, ok', [
    ('2031-01-01T00:00:00+00:00', CHECK_START, True),
    (CHECK_START, CHECK_START, True),
    ('2031-01-01T00:00:00.157999+00:00', CHECK_START, False),
    ('2030-12-31T23:59:59+00:00', CHECK_START, False),
    ('2031-01-01T00:00:00+00:00', '2031-01-01T00:00:00.157999+00:00', False),
    ('2030-12-30T23:59:59+00:00', '2030-12-31T00:00:01+00:00', False),
    (OBSERVED, OBSERVED, True),
    ('2031-01-01T00:01:16.000001+00:00', OBSERVED, False),
    (OBSERVED, '2031-01-01T00:01:16.000001+00:00', False),
])
def test_ordinary_utc_bounds_even_when_sequence_restarts(ordinary, passed, mark, end, ok):
    raw = wire(ordinary)
    raw['checked'] = mark
    for event in ('latest_attempt', 'definitive'):
        raw['history'][event]['at'] = end
    result = admission.verify_ordinary_json(wire(ordinary.run.claim), raw, wire(passed))
    assert result['outcome'] == ('passed' if ok else 'uncertain')


@pytest.mark.parametrize('bad', [
    '2031-01-01T00:01:14Z', '2031-01-01T00:01:14', '2031-01-01T01:01:14+01:00',
    '2031-01-01 00:01:14+00:00', '2031-01-01T00:01:14.000000+00:00',
    '2031-01-01T00:01:14.100+00:00', '20310101T000114+0000', '2031-01-01T00:01:14-00:00',
])
def test_noncanonical_times_never_reach_proof_hash(ordinary, passed, bad, monkeypatch):
    def unexpected(*args):
        pytest.fail('hashed a noncanonical time')
    monkeypatch.setattr(admission, '_hash', unexpected)
    for field in ('checked', 'history', 'started_at', 'check_started_at', 'finished_at', 'observed_at'):
        raw = wire(ordinary)
        if field == 'history':
            for event in ('latest_attempt', 'definitive'):
                raw['history'][event]['at'] = bad
        elif field in ('started_at', 'finished_at'):
            raw['run'][field] = bad
        else:
            raw[field] = bad
        assert admission.verify_ordinary_json(wire(ordinary.run.claim), raw, wire(passed)) == wire(admission.UNCERTAIN)


def test_oversized_inputs_refused_before_rebuilding_or_copying(counted, passed, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('copied or recursively processed unbounded input')
    claim, prior, proof = wire(counted.run.claim), wire(passed), wire(counted)
    monkeypatch.setattr(admission, '_rebuild', unexpected)
    # Only the collector's copy operation. The runner also needs json.dumps
    # to report this very test before fixture teardown.
    monkeypatch.setattr(collection, 'json', SimpleNamespace(dumps=unexpected, loads=unexpected))
    cycle = []
    cycle.append(cycle)
    for data in (dict(claim, pool='x'*12288), dict(prior, sha256='é'*2048),
                 dict(proof, state=[None]*12288), cycle, [1 << 65536]):
        for kind in (admission.Claim, admission.Result, admission.Counted):
            with pytest.raises(ValueError):
                admission._from_json(kind, data)
        with pytest.raises(ValueError):
            collection._snapshot(data)


def test_retained_digest_binds_the_observed_receipt_and_interval(trace, passed, request):
    collect, events, proof = trace
    original = collect(events)
    assert original['outcome'] == 'passed'
    for step in ('origin_before', 'origin_after'):
        sample(events, step)['receipt_sha256'] = '7'*64
    changed = collect(events)
    assert changed['outcome'] == 'passed' and changed['sha256'] != original['sha256']
    sample(events, 'reserved')['started_at'] = ('2030-12-31T23:59:53+00:00' if proof.run.claim.phase == 'counted'
                                               else '2030-12-31T23:59:59+00:00')
    later = collect(events)
    assert later['outcome'] == 'passed' and later['sha256'] != changed['sha256']
    size = len(encoded(original['proof']))
    assert size <= admission.PROOF_BYTES
    if any('test_codex_admission.py' in str(arg) for arg in request.config.args):
        warnings.warn(f'Codex {proof.run.claim.phase} retained proof {size} bytes')


def test_jointly_backdated_ordinary_proof_cannot_move_the_independent_spend(ordinary, passed):
    claim, prior = wire(ordinary.run.claim), wire(passed)
    events = observations(ordinary, passed)
    reserved = sample(events, 'reserved')
    start = sample(events, 'check_start')
    result = sample(events, 'check_result')
    # A self-consistent run on the right day, after counted but before this spend.
    early = '2030-12-31T23:59:57.419999+00:00'
    reserved['started_at'] = start['started_at'] = early
    result['checked'] = '2030-12-31T23:59:57+00:00'
    for event in ('latest_attempt', 'definitive'):
        result['history'][event]['at'] = early
    result['observed_at'] = sample(events, 'origin_after')['finished_at'] = early
    assert reserved['claim'] == claim
    assert collection.collect_ordinary(claim, events, prior) == {'outcome': 'uncertain'}

    # Only the mark can round down. Equality at the exact spend tick succeeds.
    tick = claim['started_at']
    reserved['started_at'] = start['started_at'] = tick
    result['observed_at'] = sample(events, 'origin_after')['finished_at'] = tick
    for event in ('latest_attempt', 'definitive'):
        result['history'][event]['at'] = tick
    retained = collection.collect_ordinary(claim, events, prior)['proof']
    retained['run']['started_at'] = early
    assert admission.verify_ordinary_json(claim, retained, prior) == wire(admission.UNCERTAIN)


def test_claim_time_is_independent_canonical_and_phase_specific(counted, ordinary, passed):
    first, second = wire(counted.run.claim), wire(ordinary.run.claim)
    proof, prior = wire(counted), wire(passed)
    proof['run']['started_at'] = '2030-12-31T23:59:51+00:00'
    assert admission.verify_counted_json(first, proof) == wire(admission.UNCERTAIN)
    proof['run']['started_at'] = first['started_at']
    assert admission.verify_counted_json(first, proof)['outcome'] == 'passed'
    for bad in ('2030-12-30T23:59:51+00:00', '2030-12-31T23:59:51Z', '2030-12-31T23:59:51.134+00:00'):
        changed = dict(first, started_at=bad)
        proof['run']['claim'] = changed
        assert admission.verify_counted_json(changed, proof) == wire(admission.UNCERTAIN)
    assert first['started_at'] != second['started_at']
    for when, expected in [(first['started_at'], 'passed'), ('2030-12-31T23:59:51.133999+00:00', 'uncertain')]:
        changed = dict(second, started_at=when)
        other = wire(ordinary)
        other['run']['claim'] = changed
        assert admission.verify_ordinary_json(changed, other, prior)['outcome'] == expected
        assert admission.verify_ordinary_json(second, other, prior) == wire(admission.UNCERTAIN)
