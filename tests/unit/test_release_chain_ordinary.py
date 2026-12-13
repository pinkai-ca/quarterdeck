"""An ordinary route's two proved phases in the release chain: a counted test and an ordinary check, each under a
claim of its own, each proof kept only once its verifier passed it. Fakes only: no program, run or publication."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os

import pytest

from quarterdeck import release_chain as chain

from .test_release_chain import (A, B, BASELINE, CANDIDATE, CASES, CODE, LOOK, ME, Calls, Lock, alive, evidence,
                                 rewrite, saved)

POOL = 'codex-subscription'
PATH = 'runtime/programs/codex-0.177.10-x86_64-unknown-linux-musl-' + 'f' * 64 + '/bin/codex'
STAGED = chain.Staged('x86_64-unknown-linux-musl', PATH, 'd' * 64)
ROUTE = chain.Route('codex', 'fixed', CASES, frozenset({'startup', 'plain-turn', 'tool-turn'}), 'contract-1', True,
                    ordinary=True)


def digest(proof):
    return hashlib.sha256(chain.canonical(proof)).hexdigest()


class Proofs:
    """The program's four callables, as fakes: each records what it was given."""

    def __init__(self, counted='passed', ordinary='passed', counted_proof=None, ordinary_proof=None):
        self.counted, self.ordinary = counted, ordinary
        self.counted_proof = counted_proof or (lambda claim: dict(kind='counted', token=claim['token'], cases=13))
        self.ordinary_proof = ordinary_proof or (lambda claim, counted: dict(kind='ordinary', token=claim['token'],
                                                                             counted_sha256=counted['sha256']))
        self.counts, self.checks, self.verified = [], [], []

    def count(self, claim):
        self.counts.append(claim)
        if isinstance(self.counted_proof, Exception):
            raise self.counted_proof
        return self.counted_proof(claim)

    def check(self, claim, counted):
        self.checks.append((claim, counted))
        return self.ordinary_proof(claim, counted)

    def verify(self, word, claim, proof):
        if callable(word):
            return word(claim, proof)
        if word == 'passed':
            return dict(outcome='passed', claim=claim, sha256=digest(proof))
        return dict(outcome=word, claim=None, sha256=None)

    def verify_counted(self, claim, proof):
        self.verified.append(('counted', claim, proof))
        return self.verify(self.counted, claim, proof)

    def verify_ordinary(self, claim, proof, counted):
        self.verified.append(('ordinary', claim, proof, counted))
        if proof.get('counted_sha256') != counted['sha256'] or counted['outcome'] != 'passed':
            return dict(outcome='uncertain', claim=None, sha256=None)
        return self.verify(self.ordinary, claim, proof)

    def proved(self):
        return chain.Proved(self.count, self.check, self.verify_counted, self.verify_ordinary)


def step(runtime, calls, proofs, *, at=LOOK.at, owner=ME, starts=None, pool=POOL, staged=STAGED, entry='daily',
         route=ROUTE):
    return chain.advance(runtime, route, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                         rehearse=calls.rehearse, report=calls.report, proved=proofs.proved(), pool=pool,
                         staged=staged, entry=entry, now=lambda: at, owner=owner, starts=starts or alive(owner))


def to_counted(runtime, calls=None, proofs=None):
    calls, proofs = calls or Calls(), proofs or Proofs()
    actions = [step(runtime, calls, proofs).action for _ in range(3)]
    return actions, calls, proofs


# ---- the path -----------------------------------------------------------------------------------------------------

def test_both_phases_run_once_each_under_claims_of_their_own_and_then_nothing_more(tmp_path):
    actions, calls, proofs = to_counted(tmp_path)
    assert actions == [chain.REHEARSED, chain.QUALIFIED, chain.COUNTED]
    for _ in range(3):  # later passes and later days: nothing runs again
        assert step(tmp_path, calls, proofs, at=LOOK.at + timedelta(days=1)).action == chain.COUNTED
    assert len(proofs.counts) == len(proofs.checks) == 1 and len(calls.rehearsed) == 1
    record = chain.read(tmp_path, 'codex', A)
    counted, ordinary = record.spend['counted'], record.spend['ordinary']
    assert counted['claim'] != ordinary['claim'] and counted['day'] == ordinary['day'] == '2030-01-01'
    assert counted['entry'] == ordinary['entry'] == 'daily'
    assert record.outcome == 'passed'
    for phase, kept in (('counted', record.counted_result), ('ordinary', record.ordinary_result)):
        assert set(kept) == {'outcome', 'claim', 'sha256', 'proof'} and kept['outcome'] == 'passed'
        assert kept['claim'] == chain.claim_of(record, phase) and kept['sha256'] == digest(kept['proof'])


def test_the_claim_is_the_projection_the_verifier_expects(tmp_path):
    _, _, proofs = to_counted(tmp_path)
    claim = proofs.counts[0]
    record = chain.read(tmp_path, 'codex', A)
    assert claim == dict(phase='counted', token=record.spend['counted']['claim'],
                         started_at=record.spend['counted']['at'], day='2030-01-01', pool=POOL,
                         contract='contract-1', commit=CODE['commit'], tree=CODE['tree'],
                         candidate=dict(version=CANDIDATE.version, digest=A, target=STAGED.target, path=PATH,
                                        release_identity=STAGED.release_identity))
    ordinary, counted = proofs.checks[0]
    assert ordinary == dict(claim, phase='ordinary', token=record.spend['ordinary']['claim'],
                            started_at=record.spend['ordinary']['at'])
    # the ordinary phase gets the counted pass's three result fields, its digest included, never its proof
    assert counted == dict(outcome='passed', claim=claim, sha256=record.counted_result['sha256'])


def test_callbacks_get_snapshots_and_cannot_change_what_is_checked_or_kept(tmp_path):
    def count(claim):
        proof = dict(kind='counted', token=claim['token'])
        claim['token'] = '0' * 32  # a callback that edits what it was given
        return proof

    def verify(claim, proof):
        answer = dict(outcome='passed', claim=dict(claim), sha256=digest(proof))
        proof['kind'] = 'rewritten'
        return answer

    proofs = Proofs(counted=verify, counted_proof=count)
    to_counted(tmp_path, proofs=proofs)
    record = chain.read(tmp_path, 'codex', A)
    assert record.stage == chain.COUNTED
    assert record.counted_result['proof'] == dict(kind='counted', token=record.spend['counted']['claim'])


# ---- what a verifier says -----------------------------------------------------------------------------------------

@pytest.mark.parametrize('word', ['incomplete', 'uncertain'])
def test_a_counted_proof_that_does_not_pass_holds_with_its_word_alone(tmp_path, word):
    actions, calls, proofs = to_counted(tmp_path, proofs=Proofs(counted=word))
    record = chain.read(tmp_path, 'codex', A)
    assert record.stage == chain.HELD and record.hold['stage'] == chain.COUNTING
    assert record.counted_result == dict(outcome=word) and record.ordinary_result is None
    assert proofs.checks == [] and len(calls.reports) == 1 and word in record.hold['reason']


@pytest.mark.parametrize('answer', [
    lambda claim, proof: dict(outcome='passed', claim=dict(claim, pool='other'), sha256=digest(proof)),
    lambda claim, proof: dict(outcome='passed', claim=claim, sha256='e' * 64),
    lambda claim, proof: dict(outcome='incomplete', claim=claim, sha256=None),
    lambda claim, proof: dict(outcome='incomplete', claim=None, sha256=digest(proof)),
    lambda claim, proof: dict(outcome='passed', claim=claim),
    lambda claim, proof: dict(outcome='maybe', claim=None, sha256=None),
    lambda claim, proof: 'passed',
    lambda claim, proof: 1 / 0,
    lambda claim, proof: dict(outcome='passed', claim=dict(claim, candidate=dict(claim['candidate'], digest=True)),
                              sha256=digest(proof)),
])
def test_anything_but_a_clean_pass_of_this_claim_and_proof_is_uncertain(tmp_path, answer):
    to_counted(tmp_path, proofs=Proofs(counted=answer))
    record = chain.read(tmp_path, 'codex', A)
    assert record.stage == chain.HELD and record.counted_result == dict(outcome='uncertain')


@pytest.mark.parametrize('proof', [
    dict(value=1.5), dict(value=(1, 2)), {1: 'key'}, dict(value=float('nan')), dict(value={1, 2}), ['not', 'a dict'],
    dict(pad='x' * chain.PROOF_BYTES),
])
def test_a_proof_that_is_not_exact_json_or_too_large_is_uncertain_and_not_kept(tmp_path, proof):
    proofs = Proofs(counted_proof=lambda claim: proof)
    to_counted(tmp_path, proofs=proofs)
    record = chain.read(tmp_path, 'codex', A)
    assert record.stage == chain.HELD and record.counted_result == dict(outcome='uncertain')
    assert all(entry[0] != 'counted' for entry in proofs.verified)  # never given to the verifier


def test_a_proof_at_exactly_the_cap_is_kept(tmp_path):
    base = len(chain.canonical(dict(pad='')))
    proof = dict(pad='x' * (chain.PROOF_BYTES - base))
    assert len(chain.canonical(proof)) == chain.PROOF_BYTES
    to_counted(tmp_path, proofs=Proofs(counted_proof=lambda claim: proof))
    assert chain.read(tmp_path, 'codex', A).counted_result['proof'] == proof


def test_a_counted_test_that_raises_is_incomplete(tmp_path):
    to_counted(tmp_path, proofs=Proofs(counted_proof=RuntimeError('private failure text')))
    record = chain.read(tmp_path, 'codex', A)
    assert record.counted_result == dict(outcome='incomplete')
    assert 'private failure text' not in json.dumps(saved(tmp_path))


def test_an_ordinary_check_that_does_not_pass_holds_and_keeps_the_counted_pass(tmp_path):
    to_counted(tmp_path, proofs=Proofs(ordinary='incomplete'))
    record = chain.read(tmp_path, 'codex', A)
    assert record.stage == chain.HELD and record.hold['stage'] == chain.CHECKING
    assert record.counted_result['outcome'] == 'passed' and record.ordinary_result == dict(outcome='incomplete')
    assert record.outcome is None


# ---- reverifying before the ordinary claim ------------------------------------------------------------------------

def test_a_counted_proof_that_no_longer_verifies_holds_before_the_ordinary_claim(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    assert step(tmp_path, calls, proofs).action == chain.QUALIFIED
    proofs.counted = 'uncertain'
    result = step(tmp_path, calls, proofs)
    assert result.record.stage == chain.HELD and result.record.hold['stage'] == chain.QUALIFIED
    assert 'no longer verifies' in result.record.hold['reason']
    assert proofs.checks == [] and 'ordinary' not in result.record.spend
    assert result.record.counted_result['outcome'] == 'passed'


def tamper_counted(runtime, *, keep_digest):
    raw = saved(runtime)
    raw['counted_result']['proof']['cases'] = 14
    if not keep_digest:
        raw['counted_result']['sha256'] = digest(raw['counted_result']['proof'])
    (runtime / chain.FOLDER / 'codex' / f'{A}.json').write_text(json.dumps(raw))


def test_a_changed_retained_proof_is_caught_by_its_verifier_at_restart_before_any_ordinary_spend(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    produced = proofs.counts and dict(kind='counted', token=proofs.counts[0]['token'], cases=13)
    tamper_counted(tmp_path, keep_digest=False)  # the proof and its digest changed together: the record reads
    restarted = Proofs(counted=lambda claim, proof: (dict(outcome='passed', claim=claim, sha256=digest(proof))
                                                     if proof == produced else dict(outcome='uncertain', claim=None,
                                                                                    sha256=None)))
    result = step(tmp_path, Calls(), restarted)
    assert result.record.stage == chain.HELD and 'no longer verifies' in result.record.hold['reason']
    assert [entry[0] for entry in restarted.verified] == ['counted']  # verified first, and nothing after
    assert restarted.checks == [] and 'ordinary' not in result.record.spend


def test_a_changed_retained_result_prevents_both_the_reservation_and_the_dispatch(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    tamper_counted(tmp_path, keep_digest=True)  # the proof no longer has the retained digest
    restarted = Proofs()
    assert step(tmp_path, Calls(), restarted).action == 'unreadable'
    assert restarted.verified == restarted.checks == [] and 'ordinary' not in saved(tmp_path)['spend']


def test_an_ordinary_claim_never_starts_before_the_counted_one(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs, at=LOOK.at + timedelta(minutes=10))
    result = step(tmp_path, calls, proofs, at=LOOK.at + timedelta(minutes=5))  # the clock went back
    assert result.record.stage == chain.HELD and 'clock went back' in result.record.hold['reason']
    assert proofs.checks == [] and 'ordinary' not in result.record.spend


def test_a_record_whose_ordinary_claim_predates_the_counted_one_is_unreadable(tmp_path):
    to_counted(tmp_path)
    raw = saved(tmp_path)
    raw['spend']['ordinary']['at'] = (LOOK.at - timedelta(minutes=1)).isoformat()
    raw['ordinary_result']['claim']['started_at'] = raw['spend']['ordinary']['at']
    (tmp_path / chain.FOLDER / 'codex' / f'{A}.json').write_text(json.dumps(raw))
    with pytest.raises(chain.Unreadable):
        chain.read(tmp_path, 'codex', A)


def test_a_record_changed_after_its_reverification_is_left_as_it_is(tmp_path, monkeypatch):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    before = (tmp_path / chain.FOLDER / 'codex' / f'{A}.json').read_bytes()
    monkeypatch.setattr(chain, '_reverify', lambda *args: (b'another reading', False))
    assert step(tmp_path, calls, proofs).action == 'changed'
    assert (tmp_path / chain.FOLDER / 'codex' / f'{A}.json').read_bytes() == before
    assert proofs.checks == []


def test_a_crash_at_qualified_claims_the_ordinary_check_only(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    later = Proofs()  # a new process: nothing in memory
    assert step(tmp_path, Calls(), later).action == chain.COUNTED
    assert later.counts == [] and len(later.checks) == 1 and len(proofs.counts) == 1


# ---- interruptions, overlap and replay ----------------------------------------------------------------------------

def test_an_interrupted_ordinary_check_holds_and_is_never_run_again(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    record = saved(tmp_path)
    spend = dict(record['spend'], ordinary=dict(at=LOOK.at.isoformat(), day='2030-01-01', entry='manual',
                                                claim='7' * 32))
    rewrite(tmp_path, stage=chain.CHECKING, owner=dict(pid=7, start='gone', token='7' * 32), spend=spend)
    later = Proofs()
    result = step(tmp_path, calls, later, starts=lambda pid: None)
    assert result.record.stage == chain.HELD and result.record.hold['stage'] == chain.CHECKING
    assert 'interrupted while checking' in result.record.hold['reason']
    step(tmp_path, calls, later)
    assert later.counts == later.checks == []


def test_an_ordinary_completion_recorded_as_its_owner_ended_is_applied(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    token = '8' * 32
    spend = dict(saved(tmp_path)['spend'], ordinary=dict(at=LOOK.at.isoformat(), day='2030-01-01', entry='daily',
                                                         claim=token))
    rewrite(tmp_path, stage=chain.CHECKING, owner=dict(pid=8, start='gone', token=token), spend=spend)
    record = chain.read(tmp_path, 'codex', A)
    claim, counted = chain.claim_of(record, 'ordinary'), chain.counted_of(record)
    outcome = chain._proof_outcome('ordinary', claim, counted, Proofs().check, Proofs().verify_ordinary)
    place = tmp_path / chain.FOLDER / 'codex'
    chain._durable(place, chain._completion_name(record, chain.CHECKING, token), outcome, exclusive=True)
    later = Proofs()
    assert step(tmp_path, calls, later, starts=lambda pid: None).action == chain.COUNTED
    assert later.checks == [] and chain.read(tmp_path, 'codex', A).ordinary_result['outcome'] == 'passed'


def test_a_manual_entry_overlapping_the_daily_one_spends_nothing(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs, entry='manual')
    assert chain.read(tmp_path, 'codex', A).spend['counted']['entry'] == 'manual'
    lock = Lock(tmp_path)
    lock.take()
    try:
        assert step(tmp_path, calls, Proofs()).action == 'busy'
    finally:
        lock.release()


@pytest.mark.parametrize('change', [dict(pool='other-subscription'),
                                    dict(staged=chain.Staged(STAGED.target, PATH + 'x', STAGED.release_identity)),
                                    dict(staged=chain.Staged(STAGED.target, PATH, 'e' * 64))])
def test_a_changed_pool_or_staged_identity_holds_and_never_spends_again(tmp_path, change):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    result = step(tmp_path, calls, proofs, **change)
    assert result.record.stage == chain.HELD and 'changed since the rehearsal' in result.record.hold['reason']
    assert proofs.checks == []


def test_a_counted_record_answers_only_its_own_identity(tmp_path):
    _, calls, proofs = to_counted(tmp_path)
    assert step(tmp_path, calls, proofs, pool='other-subscription').action == 'mismatch'
    assert len(proofs.checks) == 1


# ---- the journal's own form ---------------------------------------------------------------------------------------

def test_a_route_without_ordinary_work_keeps_its_fields_and_names_the_counted_claim(tmp_path):
    from .test_release_chain import step as old_step
    old_step(tmp_path, Calls())
    old_step(tmp_path, Calls(), at=LOOK.at + timedelta(minutes=20))
    raw = saved(tmp_path)
    assert set(raw) == {'program', 'version', 'digest', 'look_at', 'stage', 'owner', 'identity', 'rehearsal', 'spend',
                        'outcome', 'hold', 'report'}
    assert 'ordinary' not in raw['identity'] and set(raw['spend']) == {'rehearsal', 'counted'}
    counted = raw['spend']['counted']
    assert set(counted) == {'at', 'day', 'entry', 'claim'}
    assert counted['at'] == (LOOK.at + timedelta(minutes=20)).isoformat() and counted['day'] == '2030-01-01'
    assert counted['entry'] == 'daily' and chain.TOKEN.fullmatch(counted['claim'])


@pytest.mark.parametrize('tamper', [
    lambda r: r['counted_result']['proof'].update(cases=14),
    lambda r: r['counted_result'].update(sha256='e' * 64),
    lambda r: r['counted_result']['claim'].update(pool='other'),
    lambda r: r['spend']['ordinary'].update(claim=r['spend']['counted']['claim']),
    lambda r: r['ordinary_result'].update(outcome='incomplete'),
    lambda r: r.update(ordinary_result=None),
    lambda r: r['spend']['ordinary'].update(entry='other'),
    lambda r: r['counted_result']['proof'].update(value=1.5),
    lambda r: r['counted_result']['claim'].update(started_at='2030-01-01T15:59:00+00:00'),
])
def test_a_record_whose_results_do_not_hold_together_is_unreadable(tmp_path, tamper):
    to_counted(tmp_path)
    raw = saved(tmp_path)
    tamper(raw)
    path = tmp_path / chain.FOLDER / 'codex' / f'{A}.json'
    path.write_text(json.dumps(raw))
    with pytest.raises(chain.Unreadable):
        chain.read(tmp_path, 'codex', A)
    assert step(tmp_path, Calls(), Proofs()).action == 'unreadable'


@pytest.mark.parametrize('kwargs', [dict(proved=None), dict(pool=None), dict(staged=None), dict(pool='bad pool'),
                                    dict(qualify=lambda candidate, day: 'passed'), dict(entry='nightly')])
def test_an_ordinary_route_refuses_a_wrong_combination(tmp_path, kwargs):
    proofs = Proofs()
    arguments = dict(rehearse=Calls().rehearse, report=Calls().report, proved=proofs.proved(), pool=POOL,
                     staged=STAGED, entry='daily')
    arguments.update(kwargs)
    with pytest.raises(chain.Refused):
        chain.advance(tmp_path, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK, owner=ME,
                      **arguments)
    assert not (tmp_path / chain.FOLDER).exists()


def test_routes_and_staged_identities_are_bounded():
    with pytest.raises(chain.Refused):
        chain.Route('codex', 'fixed', CASES, frozenset(), 'contract-1', False, ordinary=True)
    for path in ('/' + PATH, PATH + '/../x', 'a//b', 'a/./b', 'x' * 257, 'a b'):
        with pytest.raises(chain.Refused):
            chain.Staged(STAGED.target, path, STAGED.release_identity)
    chain.Staged(STAGED.target, 'a/' + 'x' * 254, STAGED.release_identity)  # 256 characters
    with pytest.raises(chain.Refused):
        chain.advance(None, chain.Route('codex', 'fixed', CASES, frozenset(), 'contract-1', True), candidate=CANDIDATE,
                      baseline=BASELINE, code=CODE, look=LOOK, rehearse=None, report=None,
                      qualify=lambda c, d: 'passed', pool=POOL)


def test_late_ordinary_stages_are_named(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    lines = chain.status(tmp_path, 'codex', now=lambda: LOOK.at + timedelta(minutes=59))
    assert lines == [f'codex {CANDIDATE.version} late at qualified (look {LOOK.at.isoformat()})']


# ---- the largest record -------------------------------------------------------------------------------------------

def test_the_largest_ordinary_record_fits_with_room_for_its_report(tmp_path):
    names = tuple(f'{index:02d}' + 'x' * 62 for index in range(chain.MAX_CASES))
    route = chain.Route('codex', 'r' * 64, names, frozenset(names), 'c' * 64, True, ordinary=True)
    pool = 'p' * 128
    staged = chain.Staged('t' * 64, 'a/' + 'x' * 254, 'd' * 64)
    candidate, baseline = chain.Artifact('v' * 64, A), chain.Artifact('w' * 64, B)
    code = dict(commit='1' * 64, tree='2' * 64)
    report = evidence(cases={name: dict(verdict='passed', label='differs') for name in names},
                      candidate=dict(version=candidate.version, digest=A, verified=True),
                      baseline=dict(version=baseline.version, digest=B, verified=True), code=code, contract='c' * 64)
    calls = Calls(rehearsal=report)

    def full(claim, *rest):
        base = len(chain.canonical(dict(pad='')))
        return dict(pad='x' * (chain.PROOF_BYTES - base))

    proofs = Proofs(counted_proof=full, ordinary_proof=full,
                    ordinary=lambda claim, proof: dict(outcome='passed', claim=claim, sha256=digest(proof)))
    proofs.verify_ordinary = lambda claim, proof, counted: dict(outcome='passed', claim=claim, sha256=digest(proof))

    def go():
        return chain.advance(tmp_path, route, candidate=candidate, baseline=baseline, code=code, look=LOOK,
                             rehearse=calls.rehearse, report=calls.report,
                             proved=chain.Proved(proofs.count, proofs.check, proofs.verify_counted,
                                                 proofs.verify_ordinary),
                             pool=pool, staged=staged, now=lambda: LOOK.at, owner=ME, starts=alive(ME))

    assert [go().action for _ in range(3)] == [chain.REHEARSED, chain.QUALIFIED, chain.COUNTED]
    path = tmp_path / chain.FOLDER / 'codex' / f'{A}.json'
    size = os.path.getsize(path)
    # the same record, held with the longest reason and a dispatching report intent, still fits the cap
    held = dict(json.loads(path.read_text()), stage='held', hold=dict(stage='checking', reason='r' * chain.REASON_CHARS),
                report=dict(key='k' * 32, state='dispatching', owner=dict(pid=2 ** 22, start='9' * 20, token='t' * 32),
                            attempts=2 ** 31))
    assert size <= len(chain.canonical(held)) + 1 <= chain.RECORD_BYTES, (size, len(chain.canonical(held)))


# ---- the record verified is the record claimed on -----------------------------------------------------------------

def journal(runtime):
    return runtime / chain.FOLDER / 'codex' / f'{A}.json'


def qualified(runtime):
    calls, proofs = Calls(), Proofs()
    earlier = None
    step(runtime, calls, proofs)
    earlier = journal(runtime).read_bytes()  # the rehearsed record, before the counted claim
    step(runtime, calls, proofs)
    assert chain.read(runtime, 'codex', A).stage == chain.QUALIFIED
    return earlier


def test_a_record_removed_while_its_proof_is_verified_fails_closed_and_is_never_respent(tmp_path):
    qualified(tmp_path)

    def verify(claim, proof):
        journal(tmp_path).unlink()  # another hand removes the journal between the reading and the lock
        return dict(outcome='passed', claim=claim, sha256=digest(proof))

    calls, proofs = Calls(), Proofs(counted=verify)
    assert step(tmp_path, calls, proofs).action == 'changed'
    assert not journal(tmp_path).exists()  # nothing created in its place
    later_calls, later = Calls(), Proofs()
    assert step(tmp_path, later_calls, later).action == 'unreadable'  # its stages' outcomes are still on disk
    assert not journal(tmp_path).exists()
    assert later_calls.rehearsed == calls.rehearsed == [] and later.counts == later.checks == proofs.checks == []


def test_a_record_switched_back_while_its_proof_is_verified_is_left_untouched(tmp_path):
    earlier = qualified(tmp_path)

    def verify(claim, proof):
        journal(tmp_path).write_bytes(earlier)  # the record is replaced by an earlier stage of itself
        return dict(outcome='passed', claim=claim, sha256=digest(proof))

    calls, proofs = Calls(), Proofs(counted=verify)
    assert step(tmp_path, calls, proofs).action == 'changed'
    assert journal(tmp_path).read_bytes() == earlier
    assert calls.rehearsed == [] and proofs.counts == proofs.checks == []
    # The next entry finds the restored rehearsed record: its counted test has a completion on disk, so it is held,
    # never spent again.
    later_calls, later = Calls(), Proofs()
    result = step(tmp_path, later_calls, later)
    assert result.record.stage == chain.HELD and 'counted attempt was already spent' in result.record.hold['reason']
    assert later.counts == later.checks == later_calls.rehearsed == []


def test_a_qualified_record_restored_after_its_ordinary_check_never_checks_again(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    restored = journal(tmp_path).read_bytes()  # qualified, before the ordinary claim
    assert step(tmp_path, calls, proofs).action == chain.COUNTED and len(proofs.checks) == 1
    journal(tmp_path).write_bytes(restored)
    later = Proofs()
    result = step(tmp_path, Calls(), later)
    assert result.record.stage == chain.HELD and 'ordinary check was already spent' in result.record.hold['reason']
    assert later.checks == [] and later.counts == []


def test_a_found_record_restored_after_its_rehearsal_never_rehearses_again(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    raw = saved(tmp_path)
    found = dict(raw, stage=chain.FOUND, identity=None, rehearsal=None, spend={})
    journal(tmp_path).write_text(json.dumps(found))
    later_calls = Calls()
    result = step(tmp_path, later_calls, Proofs())
    assert result.record.stage == chain.HELD and later_calls.rehearsed == []


def test_another_candidate_is_untouched_by_this_ones_completions(tmp_path):
    to_counted(tmp_path)
    place = tmp_path / chain.FOLDER / 'codex'
    assert chain._completed(place, A, chain.COUNTING) and chain._completed(place, A, chain.CHECKING)
    assert not chain._completed(place, B, chain.COUNTING) and not chain._completed(place, A[:-1] + 'b', chain.REHEARSING)


def test_a_record_switched_to_another_identity_is_not_overwritten_as_held(tmp_path):
    qualified(tmp_path)
    raw = saved(tmp_path)
    counted = dict(raw['counted_result'], claim=dict(raw['counted_result']['claim'], pool='another-pool'))
    switched = json.dumps(dict(raw, identity=dict(raw['identity'], pool='another-pool'), counted_result=counted))
    journal(tmp_path).write_text(switched)
    chain.read(tmp_path, 'codex', A)  # a consistent record of another identity
    journal(tmp_path).write_text(json.dumps(raw))

    def verify(claim, proof):
        journal(tmp_path).write_text(switched)
        return dict(outcome='passed', claim=claim, sha256=digest(proof))

    proofs = Proofs(counted=verify)
    assert step(tmp_path, Calls(), proofs).action == 'changed'
    assert journal(tmp_path).read_text() == switched and proofs.checks == []


@pytest.mark.parametrize('ordinary', [True, False])
def test_a_journal_gone_with_its_completions_left_is_never_recreated(tmp_path, ordinary):
    from .test_release_chain import step as old_step
    if ordinary:
        to_counted(tmp_path)
    else:
        old_step(tmp_path, Calls())
    journal(tmp_path).unlink()
    calls, proofs = Calls(), Proofs()
    action = step(tmp_path, calls, proofs).action if ordinary else old_step(tmp_path, calls).action
    assert action == 'unreadable' and not journal(tmp_path).exists() and calls.rehearsed == []


@pytest.mark.parametrize('field', ['rehearsal', 'counted', 'ordinary'])
@pytest.mark.parametrize('spelling', [lambda at: at.replace('+00:00', 'Z'),
                                      lambda at: datetime.fromisoformat(at).astimezone(
                                          timezone(timedelta(hours=-7))).isoformat()])
def test_spend_times_are_canonical_utc_on_an_ordinary_route(tmp_path, field, spelling):
    to_counted(tmp_path)
    raw = saved(tmp_path)
    raw['spend'][field]['at'] = spelling(raw['spend'][field]['at'])
    if field != 'rehearsal':
        raw[f'{field}_result']['claim']['started_at'] = raw['spend'][field]['at']
    journal(tmp_path).write_text(json.dumps(raw))
    with pytest.raises(chain.Unreadable):
        chain.read(tmp_path, 'codex', A)


@pytest.mark.parametrize('stage, phase', [(chain.COUNTING, 'counted'), (chain.CHECKING, 'ordinary')])
def test_a_running_phase_is_owned_by_its_own_claim(tmp_path, stage, phase):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    step(tmp_path, calls, proofs)
    raw = saved(tmp_path)
    spend = dict(raw['spend'])
    if phase == 'ordinary':
        spend['ordinary'] = dict(at=raw['spend']['counted']['at'], day='2030-01-01', entry='daily', claim='6' * 32)
    else:
        raw['counted_result'] = None
    rewrite(tmp_path, stage=stage, owner=dict(pid=6, start='x', token='5' * 32), spend=spend,
            counted_result=raw['counted_result'])
    with pytest.raises(chain.Unreadable):
        chain.read(tmp_path, 'codex', A)


def test_a_vast_or_deep_proof_is_refused_before_it_is_walked_whole_or_serialized(tmp_path, monkeypatch):
    vast = dict(items=list(range(10 ** 6)))
    deep = {}
    for _ in range(200):
        deep = dict(inner=deep)
    for proof in (vast, deep):
        runtime = tmp_path / str(id(proof))
        runtime.mkdir()
        serialized = []
        real = chain.canonical
        monkeypatch.setattr(chain, 'canonical', lambda value: serialized.append(value is proof) or real(value))
        to_counted(runtime, proofs=Proofs(counted_proof=lambda claim, proof=proof: proof))
        monkeypatch.setattr(chain, 'canonical', real)
        assert chain.read(runtime, 'codex', A).counted_result == dict(outcome='uncertain')
        assert not any(serialized)


def test_a_vast_verifier_answer_is_uncertain(tmp_path):
    answer = lambda claim, proof: dict(outcome='passed', claim=dict(claim, padding='x' * chain.ANSWER_BYTES),
                                       sha256=digest(proof))
    to_counted(tmp_path, proofs=Proofs(counted=answer))
    assert chain.read(tmp_path, 'codex', A).counted_result == dict(outcome='uncertain')


# ---- a stage's claim stands while it runs -------------------------------------------------------------------------

def marker(runtime, stage):
    return runtime / chain.FOLDER / 'codex' / chain._marker_name(A, stage)


def test_every_stage_is_marked_claimed_and_the_marks_stay(tmp_path):
    to_counted(tmp_path)
    for stage in (chain.REHEARSING, chain.COUNTING, chain.CHECKING):
        assert json.loads(marker(tmp_path, stage).read_text())['stage'] == stage
        assert oct(os.stat(marker(tmp_path, stage)).st_mode & 0o777) == '0o600'
    record = chain.read(tmp_path, 'codex', A)
    assert json.loads(marker(tmp_path, chain.COUNTING).read_text())['token'] == record.spend['counted']['claim']
    assert json.loads(marker(tmp_path, chain.CHECKING).read_text())['token'] == record.spend['ordinary']['claim']


def test_a_record_restored_to_rehearsed_while_its_counted_test_runs_never_counts_again(tmp_path):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    rehearsed = journal(tmp_path).read_bytes()
    nested = []

    def count(claim):  # DURING the counted test: the record goes back to before its claim, and another entry comes
        journal(tmp_path).write_bytes(rehearsed)
        later = Proofs()
        nested.append((step(tmp_path, Calls(), later), later))
        return dict(kind='counted', token=claim['token'], cases=13)

    proofs.counted_proof = count
    step(tmp_path, calls, proofs)
    [(result, later)] = nested
    assert result.record.stage == chain.HELD and 'counted attempt was already spent' in result.record.hold['reason']
    assert later.counts == [] and len(proofs.counts) == 1


def test_a_record_restored_to_rehearsed_while_its_only_counted_test_runs_never_counts_again(tmp_path):
    from .test_release_chain import step as old_step
    old_step(tmp_path, Calls())
    rehearsed = journal(tmp_path).read_bytes()
    nested = []

    class During(Calls):
        def qualify(self, candidate, day):
            journal(tmp_path).write_bytes(rehearsed)
            later = Calls()
            nested.append((old_step(tmp_path, later), later))
            return super().qualify(candidate, day)

    during = During()
    old_step(tmp_path, during)
    [(result, later)] = nested
    assert result.record.stage == chain.HELD and 'counted attempt was already spent' in result.record.hold['reason']
    assert later.qualified == [] and len(during.qualified) == 1


def test_a_record_restored_to_qualified_while_its_ordinary_check_runs_never_checks_again(tmp_path):
    qualified(tmp_path)
    restored = journal(tmp_path).read_bytes()
    nested = []
    proofs = Proofs()
    real = proofs.ordinary_proof

    def check(claim, counted):
        journal(tmp_path).write_bytes(restored)
        later = Proofs()
        nested.append((step(tmp_path, Calls(), later), later))
        return real(claim, counted)

    proofs.ordinary_proof = check
    step(tmp_path, Calls(), proofs)
    [(result, later)] = nested
    assert result.record.stage == chain.HELD and 'ordinary check was already spent' in result.record.hold['reason']
    assert later.checks == [] and len(proofs.checks) == 1


@pytest.mark.parametrize('ordinary', [True, False])
def test_a_journal_removed_while_its_rehearsal_runs_is_never_rehearsed_again(tmp_path, ordinary):
    from .test_release_chain import step as old_step
    nested = []

    def entry(calls):
        return step(tmp_path, calls, Proofs()) if ordinary else old_step(tmp_path, calls)

    class During(Calls):
        def rehearse(self, candidate, baseline):
            journal(tmp_path).unlink()  # before any outcome: only the claim's marker stands
            later = Calls()
            nested.append((entry(later).action, later))
            return super().rehearse(candidate, baseline)

    during = During()
    entry(during)
    [(action, later)] = nested
    assert action == 'unreadable' and later.rehearsed == [] and len(during.rehearsed) == 1
    assert not journal(tmp_path).exists()
    assert entry(Calls()).action == 'unreadable' and not journal(tmp_path).exists()


def test_a_claim_whose_record_was_never_written_still_counts_as_spent(tmp_path, monkeypatch):
    calls, proofs = Calls(), Proofs()
    step(tmp_path, calls, proofs)
    real = chain._write

    def write(place, record):
        if record.stage == chain.COUNTING:
            raise OSError('power lost between the mark and the claim')
        return real(place, record)

    monkeypatch.setattr(chain, '_write', write)
    with pytest.raises(OSError):
        step(tmp_path, calls, proofs)
    monkeypatch.setattr(chain, '_write', real)
    assert marker(tmp_path, chain.COUNTING).exists() and chain.read(tmp_path, 'codex', A).stage == chain.REHEARSED
    result = step(tmp_path, calls, proofs)
    assert result.record.stage == chain.HELD and 'counted attempt was already spent' in result.record.hold['reason']
    assert proofs.counts == []


def test_a_first_entry_beside_an_orphan_claim_marker_creates_nothing(tmp_path):
    place = tmp_path / chain.FOLDER / 'codex'
    place.parent.mkdir(mode=0o700)
    place.mkdir(mode=0o700)
    chain._durable(place, chain._marker_name(A, chain.REHEARSING), dict(stage=chain.REHEARSING, token='1' * 32),
                   exclusive=True)
    calls = Calls()
    assert step(tmp_path, calls, Proofs()).action == 'unreadable'
    assert not journal(tmp_path).exists() and calls.rehearsed == []
    assert not chain._completed(place, B, chain.REHEARSING)  # another candidate is untouched by this one's marker


# ---- one lock, on the folder itself --------------------------------------------------------------------------------

def test_two_entries_never_hold_the_lock_at_once_whatever_is_removed_beside_it(tmp_path):
    with chain._locked(tmp_path, 'codex') as first:
        assert first is not None and first.identity is not None
        for name in os.listdir(first.parent):
            if name != 'codex':
                os.unlink(first.parent / name)  # nothing beside the folder carries the lock
        with chain._locked(tmp_path, 'codex') as second:
            assert second is None
    with chain._locked(tmp_path, 'codex') as again:
        assert again is not None


def test_a_held_lock_makes_every_other_entry_busy(tmp_path):
    step(tmp_path, Calls(), Proofs())
    lock = Lock(tmp_path)
    lock.take()
    try:
        calls, proofs = Calls(), Proofs()
        assert step(tmp_path, calls, proofs).action == 'busy' and proofs.counts == []
    finally:
        lock.release()


def test_a_folder_of_the_wrong_mode_is_never_locked(tmp_path):
    step(tmp_path, Calls(), Proofs())
    (tmp_path / chain.FOLDER / 'codex').chmod(0o755)
    with pytest.raises(PermissionError):
        with chain._locked(tmp_path, 'codex'):
            pass


def test_a_folder_replaced_under_its_holder_takes_no_write_of_it(tmp_path):
    with chain._locked(tmp_path, 'codex') as held:
        held.rename(tmp_path / chain.FOLDER / 'moved')
        held.mkdir(mode=0o700)
        with pytest.raises(chain.FolderChanged):
            chain._durable(held, 'probe.json', dict(probe=True))
        assert list(held.iterdir()) == []


# ---- writes outside the lock go into the claimed folder alone ------------------------------------------------------

def test_an_outcome_is_never_written_into_a_folder_that_replaced_the_claimed_one(tmp_path):
    from .test_release_chain import step as old_step
    place = tmp_path / chain.FOLDER / 'codex'

    class During(Calls):
        def rehearse(self, candidate, baseline):
            place.rename(tmp_path / chain.FOLDER / 'moved')
            place.mkdir(mode=0o700)
            return super().rehearse(candidate, baseline)

    during = During()
    assert old_step(tmp_path, during).action == 'pending'
    assert list(place.iterdir()) == []  # nothing written into the folder that took its place
    assert not [name for name in os.listdir(tmp_path / chain.FOLDER / 'moved') if name.endswith('.done.json')]
    assert len(during.rehearsed) == 1


def test_a_delivery_marker_is_never_written_into_a_folder_that_replaced_the_claimed_one(tmp_path):
    from .test_release_chain import step as old_step
    place = tmp_path / chain.FOLDER / 'codex'
    moved = tmp_path / chain.FOLDER / 'moved'

    class During(Calls):
        def report(self, record, key):
            if not moved.exists():
                place.rename(moved)
                place.mkdir(mode=0o700)
            return super().report(record, key)

    calls = During(rehearsal=evidence(fence_unchanged=False))  # an ineligible rehearsal holds and is reported
    assert old_step(tmp_path, calls).action == 'pending' and len(calls.reports) == 1  # held at once, reported
    assert list(place.iterdir()) == []
    assert not [name for name in os.listdir(moved) if '.report.' in name]
