"""The daily rehearsal of a verified release, on its chain record and no further. Synthetic only: the live run is a
stand-in that writes a saved result, the post store is a real one in a temporary runtime, and nothing is launched,
fetched or posted to a real seat."""

from dataclasses import asdict, replace
from datetime import timedelta
import json
import os

import pytest

from quarterdeck import post, release_chain as chain, release_daily_rehearsal as daily
from quarterdeck.release_rehearsal import EVIDENCE, Evidence, Result, _report, report_text

from .test_release_chain import A, B, BASELINE, CANDIDATE, CODE, LOOK, ME, alive
from .test_release_chain_ordinary import POOL, Proofs, STAGED

CASES = ('launch', 'screen', 'turn')
ROUTE = chain.Route('codex', 'ordinary', CASES, frozenset(CASES), 'contract-1', True, ordinary=True)
RECIPIENTS = (('engineering', 'eng-seat'), ('captain', 'cap-seat'))
OTHER = chain.Owner(200, 'other')
SIGNED_IN = dict(before='valid', at_use=dict(candidate='valid', baseline='valid'), after='valid')


def result(run, pair=(CANDIDATE, BASELINE), evidence='e', **changes):
    """A rehearsal result as release_rehearsal builds it: both bound, every case passed on both, clean. Its items
    are in the run's own order, which is not sorted: the cases last first, several observations, the left counts."""
    def side(artifact, verdicts):
        return dict(identity=dict(version=artifact.version, manifest_digest=artifact.digest, digest_kind='manifest'),
                    live=dict(ran_matches=True, cases={name: dict(verdict=verdicts.get(name, 'passed'))
                                                       for name in reversed(CASES)}))
    found = dict(run=run, program='codex', live=True, code=dict(kind='worktree', **CODE, where='w'),
                 versions=dict(candidate=side(pair[0], changes.pop('candidate_verdicts', {})),
                               baseline=side(pair[1], changes.pop('baseline_verdicts', {}))),
                 observations=dict(tool=dict(label='shared', candidate=1, baseline=1),
                                   allowance=dict(label='unknown', candidate=None, baseline=2, prerequisite='plain')),
                 paid_turns=4,
                 cleanup=dict(after=[], left=dict(processes=0, listeners=0, folders=0, sockets=0, swept_after=0)),
                 swept=[], fence=dict(unchanged=True), pool=SIGNED_IN, held=None,
                 evidence=evidence, delivered=None, bound=None)
    found.update(changes)
    return found


def private(folder):
    """Each level made as release_rehearsal makes its evidence folders: private to this user."""
    for level in reversed([folder, *folder.parents]):
        if not level.exists():
            level.mkdir(mode=0o700)


class Runs:
    """The live run, as a stand-in: each call builds one Result, writes its files through the rehearsal's own
    Evidence and _report, and returns that Result, as release_rehearsal.rehearse does."""

    def __init__(self, runtime, **changes):
        self.runtime, self.changes, self.calls = runtime, changes, []
        self.raise_ = None
        self.saved_as = None  # a run id other than the one returned: another run's saved files
        self.report = None  # other words than the renderer's, for report.txt

    def __call__(self, candidate, baseline):
        self.calls.append((candidate, baseline))
        if self.raise_ is not None:
            raise self.raise_
        run = f'20300101-160{len(self.calls)}00-abcd'
        evidence = Evidence(self.runtime, 'codex', run)
        found = Result(**result(run, (candidate, baseline), str(evidence.folder), **self.changes))
        _report(evidence, found, None)
        if self.saved_as:
            (evidence.folder / 'result.json').write_bytes(Evidence.encoded(asdict(replace(found, run=self.saved_as))))
        if self.report:
            (evidence.folder / 'report.txt').write_text(self.report)
        return found


class FlakyStore(post.Store):
    """A real store whose writes fail for one recipient, as many times as asked; with ONLY, only for messages whose
    body starts so."""

    def __init__(self, runtime, fail_to=None, times=1, only=''):
        super().__init__(runtime)
        self.fail_to, self.times, self.only = fail_to, times, only

    def write(self, message):
        if message.to == self.fail_to and self.times and message.body.startswith(self.only):
            self.times -= 1
            raise OSError('synthetic write failure')
        return super().write(message)


def enter(runtime, runs, *, at=LOOK.at, owner=ME, starts=None, attempting=False, store=None, contract=None,
          recipients=RECIPIENTS, candidate=CANDIDATE, baseline=BASELINE):
    return daily.enter(runtime, ROUTE, candidate=candidate, baseline=baseline, code=CODE, look=LOOK, run=runs,
                       contract=contract or (lambda: 'contract-1'), recipients=recipients, attempting=attempting,
                       pool=POOL, staged=STAGED, now=lambda: at, owner=owner, starts=starts or alive(owner),
                       store=store)


def posts(runtime):
    return sorted((message.to, message.body.split('\n')[0][:40]) for message in post.Store(runtime).all())


def record(runtime):
    return chain.read(runtime, 'codex', A)


def test_the_historical_pair_rehearses_once_reports_to_each_recipient_and_stops_at_rehearsed(tmp_path):
    runs = Runs(tmp_path)
    step = enter(tmp_path, runs)
    assert step.action == chain.REHEARSED and len(runs.calls) == 1
    assert [to for to, _ in posts(tmp_path)] == ['cap-seat', 'eng-seat'], 'one report to each named recipient'
    kept = record(tmp_path)
    assert kept.stage == chain.REHEARSED and 'counted' not in kept.spend, 'no counted claim under the ceiling'
    assert kept.identity == chain.identity_of(ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, pool=POOL,
                                              staged=STAGED), 'the real ordinary identity'
    assert kept.look_at == LOOK.at.isoformat(), "the look's own clock"
    body = post.Store(tmp_path).all()[0].body
    assert body.startswith('Daily release rehearsal of codex 2.0.1 beside 2.0.0, run 20300101-160100-abcd, report '
                           'sha256 ')


def test_the_historical_codex_pair_0_177_1_beside_0_166_0_reports_its_differing_cases(tmp_path):
    new, old = chain.Artifact('0.177.1', A), chain.Artifact('0.166.0', B)
    runs = Runs(tmp_path, candidate_verdicts={'screen': 'failed', 'turn': 'failed'})
    enter(tmp_path, runs, candidate=new, baseline=old)
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and kept.version == '0.177.1'
    assert kept.rehearsal['evidence']['cases']['screen'] == dict(verdict='failed', label='differs')
    assert kept.rehearsal['evidence']['cases']['launch'] == dict(verdict='passed', label='shared')
    assert 'screen: failed' in kept.hold['reason'] and 'turn: failed' in kept.hold['reason']
    bodies = [m.body for m in post.Store(tmp_path).all()]
    assert len(bodies) == 2 and all('codex 0.177.1 beside 0.166.0' in body for body in bodies), \
        'its own report states the hold: no second notice'


def test_a_replay_rehearses_nothing_and_posts_nothing(tmp_path):
    runs = Runs(tmp_path)
    enter(tmp_path, runs)
    before = posts(tmp_path)
    for _ in range(3):
        assert enter(tmp_path, runs, owner=OTHER).action == chain.REHEARSED
    assert len(runs.calls) == 1 and posts(tmp_path) == before


def test_the_real_ordinary_route_continues_the_same_record_into_the_counted_test(tmp_path):
    enter(tmp_path, Runs(tmp_path))
    proofs = Proofs()
    step = chain.advance(tmp_path, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                         rehearse=lambda *a: pytest.fail('never rehearsed twice'), report=lambda *a: True,
                         proved=proofs.proved(), pool=POOL, staged=STAGED, now=lambda: LOOK.at, owner=ME,
                         starts=alive(ME))
    assert step.action == chain.QUALIFIED and len(proofs.counts) == 1
    assert record(tmp_path).spend['counted']['entry'] == 'daily'


def counted_step(runtime, proofs, owner=OTHER):
    return chain.advance(runtime, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                         rehearse=lambda *a: pytest.fail('never rehearsed twice'), report=lambda *a: True,
                         proved=proofs.proved(), pool=POOL, staged=STAGED, now=lambda: LOOK.at, owner=owner,
                         starts=alive(owner, ME))


@pytest.mark.parametrize('stage', [chain.QUALIFIED, chain.COUNTED, chain.COUNTING, chain.CHECKING])
def test_later_stages_pass_through_the_ceiling_untouched(tmp_path, stage):
    enter(tmp_path, Runs(tmp_path))
    proofs = Proofs()
    if stage == chain.COUNTING:
        proofs.counted_proof = lambda claim: (_ for _ in ()).throw(SystemExit('cut while counting'))
    if stage == chain.CHECKING:
        proofs.ordinary_proof = lambda claim, counted: (_ for _ in ()).throw(SystemExit('cut while checking'))
    for _ in range({chain.QUALIFIED: 1, chain.COUNTING: 1, chain.CHECKING: 2, chain.COUNTED: 2}[stage]):
        try:
            counted_step(tmp_path, proofs)
        except SystemExit:
            pass
    path = tmp_path / chain.FOLDER / 'codex' / f'{A}.json'
    assert record(tmp_path).stage == stage
    before, listing, runs = path.read_bytes(), sorted(os.listdir(path.parent)), Runs(tmp_path)
    step = enter(tmp_path, runs, owner=ME, starts=alive(ME, OTHER))  # a running owner is alive: still untouched
    assert step.action == stage and runs.calls == []
    assert path.read_bytes() == before and sorted(os.listdir(path.parent)) == listing, \
        'no reconcile, hold, verifier, claim or report under the ceiling'


def test_a_hold_of_counted_work_is_left_and_never_reported(tmp_path):
    enter(tmp_path, Runs(tmp_path))
    path = tmp_path / chain.FOLDER / 'codex' / f'{A}.json'
    raw = json.loads(path.read_text())
    raw.update(stage=chain.HELD, hold=dict(stage=chain.COUNTING, reason='counted attempt: held'))
    path.write_text(json.dumps(raw))
    before, sent = path.read_bytes(), posts(tmp_path)
    step = enter(tmp_path, Runs(tmp_path))
    assert step.action == chain.HELD and path.read_bytes() == before and posts(tmp_path) == sent


def test_an_interrupted_rehearsal_holds_once_reports_once_and_never_reruns(tmp_path):
    runs = Runs(tmp_path)
    runs.raise_ = SystemExit('cut')
    with pytest.raises(SystemExit):
        enter(tmp_path, runs, owner=OTHER, starts=alive(OTHER))
    assert record(tmp_path).stage == chain.REHEARSING and posts(tmp_path) == []
    runs.raise_ = None
    gone = alive(ME)  # the first owner is gone
    step = enter(tmp_path, runs, owner=ME, starts=gone)
    assert step.action in (chain.HELD, 'reported') and record(tmp_path).stage == chain.HELD
    assert 'interrupted while rehearsing' in record(tmp_path).hold['reason']
    sent = posts(tmp_path)
    assert [to for to, _ in sent] == ['cap-seat', 'eng-seat']
    assert all(m.body.startswith('The daily rehearsal of codex 2.0.1') and 'held at rehearsing' in m.body
               for m in post.Store(tmp_path).all())
    for _ in range(2):
        enter(tmp_path, runs, owner=ME, starts=gone)
    assert len(runs.calls) == 1 and posts(tmp_path) == sent, 'never rerun, never reported twice'


def test_a_manual_attempt_already_standing_is_held_without_a_run(tmp_path):
    attempts = tmp_path / EVIDENCE / 'codex' / 'attempts'
    private(attempts)
    (attempts / f'{A}.json').write_text('{}')
    runs = Runs(tmp_path)
    enter(tmp_path, runs)
    assert runs.calls == [] and record(tmp_path).stage == chain.HELD
    assert 'already spent by another rehearsal' in record(tmp_path).hold['reason']
    assert len(posts(tmp_path)) == 2, 'one notice to each recipient'
    enter(tmp_path, runs)
    assert len(posts(tmp_path)) == 2


def test_a_cut_after_the_first_recipient_finishes_the_second_from_its_saved_intent(tmp_path):
    runs = Runs(tmp_path)
    store = FlakyStore(tmp_path, fail_to='cap-seat')
    enter(tmp_path, runs, store=store)  # the captain's write fails: the rehearsal does not finish
    assert record(tmp_path).stage == chain.HELD
    enter(tmp_path, runs, store=post.Store(tmp_path))
    reports = [m for m in post.Store(tmp_path).all() if m.body.startswith('Daily release rehearsal')]
    assert sorted(m.to for m in reports) == ['cap-seat', 'eng-seat'], 'each recipient once, from the saved intents'
    assert len(runs.calls) == 1


def test_both_posted_before_completion_are_never_posted_again(tmp_path, monkeypatch):
    runs = Runs(tmp_path)
    original = daily.translate

    def cut(*args, **kwargs):
        raise SystemExit('cut after both posts')
    monkeypatch.setattr(daily, 'translate', cut)
    with pytest.raises(SystemExit):
        enter(tmp_path, runs, owner=OTHER, starts=alive(OTHER))
    monkeypatch.setattr(daily, 'translate', original)
    enter(tmp_path, runs, owner=ME, starts=alive(ME))
    reports = [m for m in post.Store(tmp_path).all() if m.body.startswith('Daily release rehearsal')]
    assert sorted(m.to for m in reports) == ['cap-seat', 'eng-seat'] and len(runs.calls) == 1


def test_a_failed_delivery_holds_and_a_later_entry_delivers_once(tmp_path):
    runs = Runs(tmp_path)
    enter(tmp_path, runs, store=FlakyStore(tmp_path, fail_to='eng-seat', times=3))
    assert record(tmp_path).stage == chain.HELD and record(tmp_path).report['state'] == 'failed'
    enter(tmp_path, runs, store=post.Store(tmp_path))
    by = {}
    for message in post.Store(tmp_path).all():
        by.setdefault((message.to, message.body.split(',')[0]), []).append(message.id)
    assert all(len(ids) == 1 for ids in by.values()) and len(runs.calls) == 1


def test_a_held_rehearsal_is_stated_by_its_own_report_alone(tmp_path):
    runs = Runs(tmp_path, held='live turns hold: a synthetic reason')
    enter(tmp_path, runs)
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and kept.hold['stage'] == chain.REHEARSED and 'the rehearsal held' in kept.hold['reason']
    assert len(posts(tmp_path)) == 2, 'the rehearsal report states the hold: no second notice'


@pytest.mark.parametrize('changes, reason', [
    (dict(candidate_verdicts={'turn': 'failed'}), 'turn: failed'),
    (dict(fence=dict(unchanged=False)), 'the ship changed during the rehearsal'),
    (dict(pool=dict(SIGNED_IN, after='signed-out')), 'the rehearsal held'),
    (dict(cleanup=dict(after=[], left=dict(processes=1, listeners=0, folders=0, sockets=0, swept_after=0))),
     'teardown left something behind'),
    (dict(cleanup=dict(after=[dict(name='x')], left=dict(processes=0, listeners=0, folders=0, sockets=0,
                                                         swept_after=1))), 'teardown left something behind'),
    (dict(code=dict(kind='worktree', commit='3' * 40, tree='4' * 40, where='w')), 'rehearsed on other code'),
], ids=['case', 'fence', 'pool', 'process', 'swept', 'code'])
def test_each_mismatch_holds_at_rehearsed(tmp_path, changes, reason):
    enter(tmp_path, Runs(tmp_path, **changes))
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and reason in kept.hold['reason']


@pytest.mark.parametrize('changes', [
    dict(cleanup=dict(after=[dict(error='OSError')], left=dict(processes=0, listeners=0, folders=0, sockets=0,
                                                               swept_after=0))),
    dict(cleanup={}),
    dict(bound='the result exceeded its evidence bound; only its held record was kept', held='oversized',
         observations={}, cleanup={}, swept=[]),
], ids=['sweep-error', 'no-cleanup', 'oversized'])
def test_unknown_evidence_stays_unknown_and_holds_incomplete(tmp_path, changes):
    runs = Runs(tmp_path, **changes)
    if 'bound' in changes:
        runs.changes['versions'] = dict(candidate=dict(identity=dict(version=CANDIDATE.version,
                                                                     manifest_digest=CANDIDATE.digest)),
                                        baseline=dict(identity=dict(version=BASELINE.version,
                                                                    manifest_digest=BASELINE.digest)))
    enter(tmp_path, runs)
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and 'incomplete' in kept.hold['reason']
    enter(tmp_path, runs)
    assert len(runs.calls) == 1, 'never rehearsed again'


def test_another_runs_saved_files_are_no_evidence(tmp_path):
    runs = Runs(tmp_path)
    runs.saved_as = 'another-run'
    enter(tmp_path, runs)
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and 'incomplete' in kept.hold['reason']
    assert len(posts(tmp_path)) == 2, 'no rehearsal report was proved, so one hold notice goes'


def test_a_saved_intent_for_other_words_is_never_rewritten_and_is_no_delivery(tmp_path):
    assert daily.deliver(tmp_path, 'codex', A, 'rehearsal', 'first words', RECIPIENTS)
    assert not daily.deliver(tmp_path, 'codex', A, 'rehearsal', 'other words', RECIPIENTS)
    assert len(post.Store(tmp_path).all()) == 2


def test_the_batch_attempting_starts_nothing(tmp_path):
    runs = Runs(tmp_path)
    assert enter(tmp_path, runs, attempting=True).action == 'deferred'
    assert runs.calls == [] and record(tmp_path) is None


def test_two_hours_past_the_look_hold_before_any_run(tmp_path):
    runs = Runs(tmp_path)
    enter(tmp_path, runs, at=LOOK.at + timedelta(minutes=121))
    assert runs.calls == [] and 'two hours' in record(tmp_path).hold['reason']


def test_a_contract_that_changes_during_the_run_is_no_contract(tmp_path):
    words = iter(['contract-1', 'contract-2'])
    enter(tmp_path, Runs(tmp_path), contract=lambda: next(words))
    assert 'rehearsed under another contract' in record(tmp_path).hold['reason']


@pytest.mark.parametrize('recipients', [(), (('captain', 'a'), ('captain', 'b')), (('Captain', 'a'),)])
def test_the_recipients_are_named_by_the_caller(tmp_path, recipients):
    with pytest.raises(daily.Refused):
        enter(tmp_path, Runs(tmp_path), recipients=recipients)


def test_without_the_ceiling_the_chain_is_unchanged(tmp_path):
    with pytest.raises(chain.Refused):
        chain.advance(tmp_path, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                      rehearse=lambda *a: None, report=lambda *a: True, pool=POOL, staged=STAGED)
    with pytest.raises(chain.Refused):
        chain.advance(tmp_path, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                      rehearse=lambda *a: None, report=lambda *a: True, pool=POOL, staged=STAGED,
                      ceiling=chain.COUNTED)


def test_codex_s_chain_route_is_its_fixed_cases_all_required_counted_and_ordinary():
    from quarterdeck.harness import codex_cases, codex_rehearsal
    route = codex_rehearsal.chain_route()
    assert route.cases == codex_cases.CASES and route.required == frozenset(codex_cases.CASES)
    assert route.counted and route.ordinary and route.contract == codex_cases.contract()


def test_codex_s_daily_inputs_are_none_without_a_saved_look(tmp_path):
    from types import SimpleNamespace
    from quarterdeck.harness import codex_rehearsal
    assert codex_rehearsal.daily_inputs(SimpleNamespace(runtime=tmp_path, program_pins={}), LOOK.at) == \
        codex_rehearsal.Waiting('no-look')


# ---- what the delivered report states, and what it does not ----------------------------------------------------------

def bodies(runtime):
    return [message.body for message in post.Store(runtime).all()]


def notices(runtime):
    return sorted(m.to for m in post.Store(runtime).all() if m.body.startswith('The daily rehearsal of'))


def reports(runtime):
    return sorted(m.to for m in post.Store(runtime).all() if m.body.startswith('Daily release rehearsal'))


@pytest.mark.parametrize('changes', [
    dict(held='live turns hold: a synthetic reason'),
    dict(candidate_verdicts={'turn': 'failed'}, baseline_verdicts={'turn': 'failed'}),
    dict(candidate_verdicts={'screen': 'not-reached'}),
    dict(fence=dict(unchanged=False)),
    dict(cleanup=dict(after=[], left=dict(processes=0, listeners=2, folders=0, sockets=0, swept_after=0))),
    dict(cleanup=dict(after=[dict(name='x')], left=dict(processes=0, listeners=0, folders=0, sockets=0,
                                                         swept_after=1))),
    dict(held='a run hold', candidate_verdicts={'turn': 'failed'}, fence=dict(unchanged=False)),
], ids=['run-held', 'case-failed', 'case-not-reached', 'fence', 'listener', 'swept', 'several'])
def test_a_hold_the_report_states_gets_no_second_message(tmp_path, changes):
    runs = Runs(tmp_path, **changes)
    enter(tmp_path, runs)
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and kept.hold['stage'] == chain.REHEARSED and kept.report['state'] == 'delivered'
    assert reports(tmp_path) == ['cap-seat', 'eng-seat'] and notices(tmp_path) == []
    enter(tmp_path, runs, owner=OTHER, starts=alive(OTHER))
    assert len(bodies(tmp_path)) == 2 and len(runs.calls) == 1


@pytest.mark.parametrize('changes, contract, reason', [
    ({}, iter(['contract-1', 'contract-2']), 'rehearsed under another contract'),
    (dict(code=dict(kind='worktree', commit='3' * 40, tree='4' * 40, where='w')), None, 'rehearsed on other code'),
    (dict(candidate_verdicts={'turn': 'failed'}, code=dict(kind='worktree', commit='3' * 40, tree='4' * 40,
                                                           where='w')), None, 'rehearsed on other code'),
    (dict(held='a run hold'), iter(['contract-1', 'contract-2']), 'rehearsed under another contract'),
], ids=['contract', 'code', 'case-and-code', 'held-and-contract'])
def test_a_hold_a_finished_report_does_not_state_gets_one_notice_exactly_once(tmp_path, changes, contract, reason):
    runs = Runs(tmp_path, **changes)
    enter(tmp_path, runs, contract=(lambda: next(contract)) if contract else None)
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and reason in kept.hold['reason'] and kept.report['state'] == 'delivered'
    assert reports(tmp_path) == ['cap-seat', 'eng-seat'] and notices(tmp_path) == ['cap-seat', 'eng-seat']
    assert all(reason in body for body in bodies(tmp_path) if body.startswith('The daily rehearsal of'))
    for _ in range(2):
        enter(tmp_path, runs, owner=OTHER, starts=alive(OTHER))
    assert len(bodies(tmp_path)) == 4 and len(runs.calls) == 1, 'each once, never again'


@pytest.mark.parametrize('pool', [
    {},
    dict(before='valid', after='valid'),
    dict(SIGNED_IN, at_use=dict(candidate='valid')),
    dict(SIGNED_IN, at_use=dict(candidate='valid', baseline='unknown')),
    dict(SIGNED_IN, before='unknown'),
    dict(SIGNED_IN, after=None),
    dict(SIGNED_IN, extra='valid'),
], ids=['none', 'no-use', 'one-side', 'unknown-at-use', 'unknown-before', 'no-after', 'extra'])
def test_a_pool_not_proved_signed_in_throughout_is_no_eligible_rehearsal(tmp_path, pool):
    enter(tmp_path, Runs(tmp_path, pool=pool))
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and not kept.rehearsal['eligible']
    assert 'the rehearsal held' in kept.hold['reason']
    assert notices(tmp_path) == ['cap-seat', 'eng-seat'], 'its report reads finished: the hold gets its notice'


def test_the_renewable_pool_is_signed_in(tmp_path):
    renewable = dict(before='renewable', at_use=dict(candidate='renewable', baseline='valid'), after='renewable')
    assert enter(tmp_path, Runs(tmp_path, pool=renewable)).action == chain.REHEARSED


@pytest.mark.parametrize('changes', [dict(live=False), dict(program='claude')], ids=['account-free', 'other-program'])
def test_only_a_live_rehearsal_of_the_route_s_program_can_be_eligible(tmp_path, changes):
    enter(tmp_path, Runs(tmp_path, **changes))
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and not kept.rehearsal['eligible']


def test_a_wrong_report_is_no_evidence_and_is_never_delivered(tmp_path):
    runs = Runs(tmp_path)
    runs.report = 'Release rehearsal 20300101-160100-abcd of codex: finished\n'
    enter(tmp_path, runs)
    kept = record(tmp_path)
    assert kept.stage == chain.HELD and 'incomplete' in kept.hold['reason']
    assert reports(tmp_path) == [] and notices(tmp_path) == ['cap-seat', 'eng-seat']


def test_a_report_rendered_for_another_result_is_no_evidence(tmp_path):
    runs = Runs(tmp_path, held='live turns hold: the pool reads unknown')
    other = result('20300101-160100-abcd', evidence=str(tmp_path / EVIDENCE / 'codex' / '20300101-160100-abcd'))
    runs.report = report_text(Result(**other))  # 'finished', for a result that held
    enter(tmp_path, runs)
    assert 'incomplete' in record(tmp_path).hold['reason'] and reports(tmp_path) == []


def test_the_rendered_report_states_a_hold_as_a_hold(tmp_path):
    enter(tmp_path, Runs(tmp_path, held='live turns hold: the pool reads unknown'))
    report = next(body for body in bodies(tmp_path) if body.startswith('Daily release rehearsal'))
    assert 'of codex: held: live turns hold: the pool reads unknown' in report


def test_a_failed_report_recovery_is_not_completed_by_its_hold_notice(tmp_path):
    runs = Runs(tmp_path)
    flaky = FlakyStore(tmp_path, fail_to='eng-seat', times=2, only='Daily release rehearsal')
    enter(tmp_path, runs, store=flaky)  # the rehearsal's post and its first recovery fail for engineering
    kept = record(tmp_path)
    assert 'the rehearsal report was not delivered' in kept.hold['reason']
    assert notices(tmp_path) == ['cap-seat', 'eng-seat'] and reports(tmp_path) == ['cap-seat']
    assert kept.report['state'] == 'failed', 'a delivered notice alone is no delivery of the hold'
    enter(tmp_path, runs, store=post.Store(tmp_path), owner=OTHER, starts=alive(OTHER))
    assert record(tmp_path).report['state'] == 'delivered'
    assert reports(tmp_path) == ['cap-seat', 'eng-seat'] and notices(tmp_path) == ['cap-seat', 'eng-seat']
    enter(tmp_path, runs, store=post.Store(tmp_path), owner=OTHER, starts=alive(OTHER))
    assert len(bodies(tmp_path)) == 4 and len(runs.calls) == 1


def test_a_report_whose_saved_text_is_not_its_hash_states_nothing():
    rehearsal = dict(evidence=None, complete=True, eligible=False, reasons=['turn: failed'])
    held = chain.Record('codex', '2.0.1', A, LOOK.at.isoformat(), stage=chain.HELD, rehearsal=rehearsal,
                        hold=dict(stage=chain.REHEARSED, reason='turn: failed'))
    text = 'Release rehearsal r of codex: finished\ncandidate: 2.0.1\n  failed: turn\n'
    good = daily.report_body('codex', CANDIDATE, BASELINE, 'r', text.encode())
    assert daily.conveyed(held, good)
    assert not daily.conveyed(held, good.replace('failed: turn', 'failed: screen'))
    baseline_only = text.replace('candidate: 2.0.1\n  failed: turn\n', 'candidate: 2.0.1\nbaseline: 2.0.0\n  failed: turn\n')
    assert not daily.conveyed(held, daily.report_body('codex', CANDIDATE, BASELINE, 'r', baseline_only.encode()))


# ---- Codex's daily inputs: only this day's verified look, at the look's own time ---------------------------------------

TARGET = 'x86_64-unknown-linux-musl'
VERSION, OLD = '0.177.1', '0.166.0'
IDENTITY = 'd' * 64
STORAGE = 'release storage or a required system tool was unavailable'  # codex_release.Reason.STORAGE


def staged_bundle(runtime, version=VERSION):
    """One bundle under runtime/programs as the batch publishes it, by its real digest; returns its receipt row."""
    from quarterdeck.harness import codex_release
    from quarterdeck.program_bundle import bundle_digest
    programs = runtime / 'programs'
    programs.mkdir(mode=0o700, parents=True, exist_ok=True)
    work = programs / f'.work-{version}'
    work.mkdir(mode=0o700)
    (work / 'bin').mkdir(mode=0o700)
    entry = work / codex_release.ENTRY
    entry.write_bytes(b'#!/bin/sh\n')
    entry.chmod(0o500)
    digest = bundle_digest(work, codex_release.ENTRY)
    name = codex_release.bundle_name(version, TARGET, digest)
    work.rename(programs / name)
    return dict(version=version, target=TARGET, path=f'runtime/programs/{name}/{codex_release.ENTRY}',
                bundle_digest=digest, release_identity=IDENTITY)


def daily_ship(runtime, **state):
    """A ship whose Codex batch left STATE (state.json, written as the batch writes it), beside a declared pin."""
    from types import SimpleNamespace
    from quarterdeck.harness import codex_release
    from quarterdeck.ship import ProgramPin
    folder = runtime / 'program-releases' / 'codex'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    (runtime / 'program-releases').chmod(0o700)
    raw = json.dumps(dict(codex_release.State(**state).__dict__)).encode()
    fd = os.open(folder / 'state.json', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as out:
        out.write(raw)
    bundle = runtime / 'programs' / codex_release.bundle_name(OLD, TARGET, B)
    return SimpleNamespace(runtime=runtime, program_pins={'codex': ProgramPin('codex', bundle / 'bin/codex', B, bundle)})


def verified(runtime, result='staged', **changes):
    row = staged_bundle(runtime)
    state = dict(used_date=LOOK.at.date().isoformat(), result=result, version=VERSION, candidate=row,
                 qualification=None)
    state.update(changes)
    return daily_ship(runtime, **state), row


@pytest.mark.parametrize('result', ['staged', 'duplicate', 'unchanged'])
def test_the_day_s_verified_candidate_is_the_daily_input_at_the_caller_s_look(tmp_path, result):
    from quarterdeck.harness import codex_rehearsal
    ship, row = verified(tmp_path, result)
    look = LOOK.at + timedelta(minutes=7)  # the batch verified it seven minutes into the window
    found = codex_rehearsal.daily_inputs(ship, look)
    assert found == codex_rehearsal.Daily(candidate=chain.Artifact(VERSION, row['bundle_digest']),
                                          baseline=chain.Artifact(OLD, B),
                                          staged=chain.Staged(TARGET, row['path'], IDENTITY), look=chain.Look(look))


@pytest.mark.parametrize('result', ['held', 'deferred', 'at-active', 'publisher-rollback', ''])
def test_a_retained_row_beside_any_other_state_is_no_daily_input(tmp_path, result):
    from quarterdeck.harness import codex_rehearsal
    changes = dict(error=STORAGE) if result == 'held' else {}
    ship, _ = verified(tmp_path, result, **changes)
    assert codex_rehearsal.daily_inputs(ship, LOOK.at) == codex_rehearsal.Waiting('not-verified')


def test_the_batch_attempting_is_told_apart_and_nothing_is_read(tmp_path, monkeypatch):
    from quarterdeck.harness import codex_rehearsal, codex_release
    ship, _ = verified(tmp_path, 'attempting')
    monkeypatch.setattr(codex_release, 'staged', lambda *a: pytest.fail('nothing is verified while attempting'))
    assert codex_rehearsal.daily_inputs(ship, LOOK.at) == codex_rehearsal.Waiting('attempting')


@pytest.mark.parametrize('changes, reason', [
    (dict(version='0.178.0'), 'not-verified'),  # the look found a newer version; the row is an older one's
    (dict(used_date='2029-12-31'), 'look-not-of-day'),  # yesterday's verification, today's look
    (dict(error=STORAGE), 'not-verified'),
    (dict(candidate=None), 'not-verified'),
], ids=['other-version', 'other-day', 'error', 'no-row'])
def test_a_stale_or_mismatched_verification_is_no_daily_input(tmp_path, changes, reason):
    from quarterdeck.harness import codex_rehearsal
    ship, _ = verified(tmp_path, **changes)
    assert codex_rehearsal.daily_inputs(ship, LOOK.at) == codex_rehearsal.Waiting(reason)


@pytest.mark.parametrize('look, reason', [
    (None, 'no-look-time'),
    (LOOK.at.replace(tzinfo=None), 'no-look-time'),
    (LOOK.at - timedelta(minutes=1), 'look-not-of-day'),  # before the window: the window is only a lower bound
    (LOOK.at + timedelta(days=1), 'look-not-of-day'),
], ids=['absent', 'naive', 'before-window', 'next-day'])
def test_the_look_is_the_caller_s_own_and_never_invented(tmp_path, look, reason):
    from quarterdeck.harness import codex_rehearsal
    ship, _ = verified(tmp_path)
    assert codex_rehearsal.daily_inputs(ship, look) == codex_rehearsal.Waiting(reason)


def test_a_look_late_in_the_verified_day_is_kept_as_given(tmp_path):
    from quarterdeck.harness import codex_rehearsal
    ship, _ = verified(tmp_path)
    late = LOOK.at.replace(hour=23, minute=40)
    assert codex_rehearsal.daily_inputs(ship, late).look == chain.Look(late)


def test_a_bundle_changed_since_the_look_is_no_daily_input(tmp_path):
    from quarterdeck.harness import codex_rehearsal
    ship, row = verified(tmp_path)
    entry = tmp_path / row['path'].removeprefix('runtime/')
    entry.chmod(0o700)
    entry.write_bytes(b'#!/bin/sh\nexit 1\n')
    entry.chmod(0o500)
    assert codex_rehearsal.daily_inputs(ship, LOOK.at) == codex_rehearsal.Waiting('not-staged')


def test_no_declared_baseline_is_no_daily_input(tmp_path):
    from quarterdeck.harness import codex_rehearsal
    ship, _ = verified(tmp_path)
    ship.program_pins = {}
    assert codex_rehearsal.daily_inputs(ship, LOOK.at) == codex_rehearsal.Waiting('no-baseline')


# ---- the saved files, checked against the returned Result -------------------------------------------------------------

def written(runtime, **changes):
    """One synthetic Result written through the rehearsal's own Evidence and _report, as a manual run writes it."""
    run = '20300101-170000-beef'
    evidence = Evidence(runtime, 'codex', run)
    found = Result(**result(run, evidence=str(evidence.folder), candidate_verdicts={'screen': 'failed'}, **changes))
    _report(evidence, found, None)
    return found, evidence.folder


def test_the_real_saved_pair_is_accepted_though_its_json_is_sorted(tmp_path):
    found, folder = written(tmp_path)
    saved = json.loads((folder / 'result.json').read_text())
    assert list(saved['versions']) == ['baseline', 'candidate'], 'the saved JSON is sorted'
    assert list(found.versions) == ['candidate', 'baseline'] and list(found.versions['candidate']['live']['cases']) \
        == list(reversed(CASES)), 'the run keeps its own order'
    assert report_text(Result(**saved)) != report_text(found), 'rendering the sorted JSON again is another report'
    whole, text = daily.saved_run(found, 'codex')
    assert whole == asdict(found) and text == (folder / 'report.txt').read_bytes()
    assert text.decode().index('candidate: ') < text.decode().index('baseline: ')


@pytest.mark.parametrize('change', ['report', 'report-sorted', 'result', 'result-missing', 'report-missing'])
def test_saved_files_that_are_not_exactly_the_result_s_are_refused(tmp_path, change):
    found, folder = written(tmp_path)
    if change == 'report':
        (folder / 'report.txt').write_text(report_text(replace(found, held='another hold')))
    elif change == 'report-sorted':
        (folder / 'report.txt').write_text(report_text(Result(**json.loads((folder / 'result.json').read_text()))))
    elif change == 'result':
        (folder / 'result.json').write_bytes(Evidence.encoded(asdict(replace(found, paid_turns=3))))
    else:
        (folder / ('result.json' if change == 'result-missing' else 'report.txt')).unlink()
    assert daily.saved_run(found, 'codex') is None


def test_a_result_of_another_program_or_no_result_is_refused(tmp_path):
    found, _ = written(tmp_path)
    assert daily.saved_run(replace(found, program='claude'), 'codex') is None
    assert daily.saved_run(asdict(found), 'codex') is None
    assert daily.saved_run(('20300101-170000-beef', found.evidence), 'codex') is None


def test_a_result_changed_after_its_files_were_written_is_refused(tmp_path):
    found, _ = written(tmp_path)
    found.versions['candidate']['live']['cases']['screen']['verdict'] = 'passed'
    assert daily.saved_run(found, 'codex') is None


def test_the_daily_entry_rehearses_the_real_written_pair_to_rehearsed(tmp_path):
    runs = Runs(tmp_path)
    assert enter(tmp_path, runs).action == chain.REHEARSED
    report = next(body for body in bodies(tmp_path) if body.startswith('Daily release rehearsal'))
    assert report.endswith((tmp_path / EVIDENCE / 'codex' / '20300101-160100-abcd' / 'report.txt').read_text())
