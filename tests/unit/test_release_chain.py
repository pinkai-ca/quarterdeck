"""The release chain's journal and gate, with a fake rehearsal, a fake counted test and a fake report only."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import fcntl
import json
import os
import stat

import pytest

from quarterdeck import release_chain as chain

A, B, C = 'a' * 64, 'b' * 64, 'c' * 64
CANDIDATE = chain.Artifact('2.0.1', A)
BASELINE = chain.Artifact('2.0.0', B)
CODE = dict(commit='1' * 40, tree='2' * 40)
CASES = ('startup', 'plain-turn', 'tool-turn', 'resume')
ROUTE = chain.Route('codex', 'fixed', CASES, frozenset({'startup', 'plain-turn', 'tool-turn'}), 'contract-1', True)
EVIDENCE_ROUTE = chain.Route('codex', 'fixed', CASES, frozenset({'startup', 'plain-turn', 'tool-turn'}), 'contract-1',
                             False)
LOOK = chain.Look(datetime(2030, 1, 1, 16, tzinfo=UTC))
ME = chain.Owner(100, 'me')


def alive(*owners):
    table = {owner.pid: owner.start for owner in owners}
    return lambda pid: table.get(pid)


def evidence(**changes):
    found = dict(
        candidate=dict(version=CANDIDATE.version, digest=A, verified=True),
        baseline=dict(version=BASELINE.version, digest=B, verified=True),
        code=dict(CODE), contract='contract-1', held=None,
        cases={name: dict(verdict='passed', label='shared') for name in CASES},
        teardown=dict(processes=0, listeners=0, folders=0, sockets=0),
        fence_unchanged=True, delivered=True)
    found.update(changes)
    return found


class Calls:
    def __init__(self, rehearsal=None, outcome='passed', delivered=True):
        self.rehearsal = evidence() if rehearsal is None else rehearsal
        self.outcome, self.delivered = outcome, delivered
        self.rehearsed, self.qualified, self.reports = [], [], []

    def rehearse(self, candidate, baseline):
        self.rehearsed.append((candidate, baseline))
        if isinstance(self.rehearsal, Exception):
            raise self.rehearsal
        return self.rehearsal

    def qualify(self, candidate, day):
        self.qualified.append((candidate, day))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    def report(self, record, key):
        self.reports.append((dict(record.hold), key))
        return self.delivered


def step(runtime, calls, *, route=ROUTE, at=LOOK.at, look=LOOK, owner=ME, starts=None, baseline=BASELINE, code=CODE,
         candidate=CANDIDATE, entry='daily'):
    return chain.advance(runtime, route, candidate=candidate, baseline=baseline, code=code, look=look,
                         rehearse=calls.rehearse, qualify=calls.qualify, report=calls.report,
                         entry=entry, now=lambda: at, owner=owner, starts=starts or alive(owner))


def saved(runtime):
    return json.loads((runtime / chain.FOLDER / 'codex' / f'{A}.json').read_text())


def rewrite(runtime, **fields):
    """A journal record changed as another writer, or a fault, might leave it (mode kept)."""
    path = runtime / chain.FOLDER / 'codex' / f'{A}.json'
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


class Lock:
    """The program's journal lock, its folder, held from another open descriptor, as another process would hold it."""

    def __init__(self, runtime):
        self.runtime, self.held = runtime, []

    def take(self):
        fd = os.open(self.runtime / chain.FOLDER / 'codex', os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.held.append(fd)

    def release(self):
        while self.held:
            os.close(self.held.pop())


@pytest.fixture
def locked(tmp_path):
    lock = Lock(tmp_path)
    yield lock
    lock.release()


# ---- the path -----------------------------------------------------------------------------------------------------

def test_a_complete_eligible_rehearsal_opens_one_counted_attempt_and_then_nothing_more(tmp_path):
    calls = Calls()
    assert step(tmp_path, calls).action == chain.REHEARSED
    assert step(tmp_path, calls, at=LOOK.at + timedelta(minutes=20)).action == chain.COUNTED
    assert calls.rehearsed == [(CANDIDATE, BASELINE)]
    assert calls.qualified == [(CANDIDATE, '2030-01-01')]
    for _ in range(3):  # unchanged bytes on later passes and later days: nothing runs again
        assert step(tmp_path, calls, at=LOOK.at + timedelta(days=1)).action == chain.COUNTED
    assert len(calls.rehearsed) == 1 and len(calls.qualified) == 1
    record = chain.read(tmp_path, 'codex', A)
    assert record.rehearsal['complete'] and record.rehearsal['eligible'] and record.outcome == 'passed'
    assert set(record.spend) == {'rehearsal', 'counted'}
    assert record.identity == chain.identity_of(ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE)


def test_journal_files_are_private_and_every_entry_is_synced_before_a_spend(tmp_path, monkeypatch):
    synced = []
    real = os.fsync

    def fsync(fd):
        info = os.fstat(fd)
        synced.append('folder' if stat.S_ISDIR(info.st_mode) else 'file')
        real(fd)

    monkeypatch.setattr(os, 'fsync', fsync)
    calls = Calls()
    real_rehearse = calls.rehearse

    def rehearse(candidate, baseline):
        # Before the spend: the folders' entries, the record's content and its rename are all durable.
        assert synced.count('folder') >= 3 and 'file' in synced
        return real_rehearse(candidate, baseline)

    calls.rehearse = rehearse
    step(tmp_path, calls)
    base = tmp_path / chain.FOLDER
    assert stat.S_IMODE(os.stat(base).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(base / 'codex').st_mode) == 0o700
    for path in (base / 'codex').iterdir():
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert not [path for path in (base / 'codex').iterdir() if path.name.endswith('.tmp')]


# ---- owners and interruptions -------------------------------------------------------------------------------------

@pytest.mark.parametrize('stage', [chain.REHEARSING, chain.COUNTING])
@pytest.mark.parametrize('starts, why', [(lambda pid: None, 'its owner ended'),
                                         (lambda pid: 'another start', 'its owner ended'),
                                         (lambda pid: 1 / 0, 'its owner cannot be read')])
def test_an_interrupted_stage_holds_for_review_and_is_never_run_again(tmp_path, stage, starts, why):
    step(tmp_path, Calls())
    spend = saved(tmp_path)['spend']
    if stage == chain.COUNTING:
        spend['counted'] = dict(at=LOOK.at.isoformat(), day='2030-01-01')
    rewrite(tmp_path, stage=stage, owner=dict(pid=7, start='gone', token='0' * 32), spend=spend)
    calls = Calls()
    result = step(tmp_path, calls, starts=starts)
    assert result.action == 'reported'
    assert result.record.stage == chain.HELD and result.record.hold['stage'] == stage
    assert why in result.record.hold['reason']
    assert result.record.rehearsal['eligible']  # the evidence already kept stays
    for _ in range(2):
        step(tmp_path, calls, starts=starts)
    assert calls.rehearsed == [] and calls.qualified == [] and len(calls.reports) == 1


def test_a_stage_owned_by_another_live_process_is_left_to_it(tmp_path):
    """The daily batch and a manual entry overlap: the second finds the stage owned and spends nothing."""
    step(tmp_path, Calls())
    daily = chain.Owner(200, 'daily')
    spend = {**saved(tmp_path)['spend'], 'counted': dict(at=LOOK.at.isoformat(), day='2030-01-01')}
    rewrite(tmp_path, stage=chain.COUNTING, owner=dict(pid=daily.pid, start=daily.start, token='1' * 32), spend=spend)
    manual = Calls()
    assert step(tmp_path, manual, starts=alive(ME, daily)).action == 'busy'
    assert manual.rehearsed == manual.qualified == manual.reports == []


def test_an_entry_overlapping_a_running_stage_in_the_same_process_spends_nothing(tmp_path):
    calls, inner = Calls(), []
    real = calls.rehearse

    def rehearse(candidate, baseline):
        inner.append(step(tmp_path, Calls()).action)  # a manual entry while the batch rehearses
        return real(candidate, baseline)

    calls.rehearse = rehearse
    assert step(tmp_path, calls).action == chain.REHEARSED
    assert inner == ['busy'] and len(calls.rehearsed) == 1


def test_a_held_lock_makes_the_entry_return_at_once(tmp_path, locked):
    step(tmp_path, Calls())
    locked.take()
    calls = Calls()
    assert step(tmp_path, calls).action == 'busy'
    assert calls.qualified == []


def test_an_outcome_recorded_while_the_lock_is_held_is_applied_by_the_next_entry(tmp_path, locked, monkeypatch):
    monkeypatch.setattr(chain, 'FINISH_SECONDS', 0.05)
    calls = Calls()
    real = calls.rehearse

    def rehearse(candidate, baseline):
        locked.take()  # another entry takes the lock while this rehearsal runs, and keeps it past its end
        return real(candidate, baseline)

    calls.rehearse = rehearse
    assert step(tmp_path, calls).action == 'pending'  # bounded: the owner did not wait for the lock
    assert saved(tmp_path)['stage'] == chain.REHEARSING
    locked.release()
    later = Calls()
    assert step(tmp_path, later).action == chain.COUNTED  # applied under the lock, then the counted step
    assert later.rehearsed == [] and len(later.qualified) == 1
    assert chain.read(tmp_path, 'codex', A).rehearsal['eligible']


def test_an_outcome_that_could_not_be_recorded_holds_and_is_not_rerun(tmp_path, monkeypatch):
    real = chain._durable

    def durable(place, name, value, **options):
        if name.endswith('.done.json'):
            raise OSError('disk full')
        return real(place, name, value, **options)

    monkeypatch.setattr(chain, '_durable', durable)
    calls = Calls()
    assert step(tmp_path, calls).action == 'pending'
    monkeypatch.setattr(chain, '_durable', real)
    result = step(tmp_path, calls)
    assert result.record.stage == chain.HELD
    assert 'ended without recording an outcome' in result.record.hold['reason']
    assert len(calls.rehearsed) == 1 and calls.qualified == []


# ---- exact identity -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize('change', [
    dict(baseline=chain.Artifact('2.0.0-b', C)),
    dict(code=dict(commit='3' * 40, tree='4' * 40)),
    dict(route=replace(ROUTE, contract='contract-2')),
    dict(route=replace(ROUTE, cases=CASES[:-1], required=frozenset({'startup'}))),
    dict(route=replace(ROUTE, required=frozenset({'startup'}))),
    dict(route=replace(ROUTE, name='other')),
])
def test_a_changed_identity_after_the_rehearsal_holds_and_never_spends_again(tmp_path, change):
    step(tmp_path, Calls())
    later = Calls()
    result = step(tmp_path, later, **change)
    assert result.record.stage == chain.HELD and 'changed since the rehearsal' in result.record.hold['reason']
    assert result.record.rehearsal['eligible']  # the rehearsal's evidence is kept with the hold
    assert later.rehearsed == [] and later.qualified == []


@pytest.mark.parametrize('change', [
    dict(baseline=chain.Artifact('2.0.0-b', C)),
    dict(code=dict(commit='3' * 40, tree='4' * 40)),
    dict(route=replace(ROUTE, contract='contract-2')),
    dict(route=replace(ROUTE, required=frozenset(CASES))),
    dict(route=EVIDENCE_ROUTE),
    dict(candidate=chain.Artifact('2.0.2', A)),
])
def test_a_counted_result_answers_only_its_own_identity_and_is_kept(tmp_path, change):
    calls = Calls()
    step(tmp_path, calls)
    assert step(tmp_path, calls).action == chain.COUNTED
    before = saved(tmp_path)
    other = Calls()
    for _ in range(2):
        assert step(tmp_path, other, **change).action == 'mismatch'
    assert other.rehearsed == other.qualified == other.reports == []
    assert saved(tmp_path) == before
    assert step(tmp_path, calls).action == chain.COUNTED  # the exact identity still reads its own result


def test_an_evidence_only_result_never_answers_a_counted_route(tmp_path):
    calls = Calls()
    step(tmp_path, calls, route=EVIDENCE_ROUTE)
    assert step(tmp_path, calls, route=EVIDENCE_ROUTE).action == chain.EVIDENCE_ONLY
    assert step(tmp_path, Calls(), route=ROUTE).action == 'mismatch'
    assert len(calls.qualified) == 1


# ---- the gate -----------------------------------------------------------------------------------------------------

def test_a_differing_observation_is_evidence_and_does_not_hold(tmp_path):
    cases = {name: dict(verdict='passed', label='shared') for name in CASES}
    cases['resume'] = dict(verdict='passed', label='differs')
    calls = Calls(rehearsal=evidence(cases=cases))
    assert step(tmp_path, calls).action == chain.REHEARSED
    assert step(tmp_path, calls).action == chain.COUNTED


def test_an_optional_case_that_fails_is_reported_but_does_not_hold():
    cases = {name: dict(verdict='passed') for name in CASES}
    cases['resume'] = dict(verdict='failed', reason='fixed reason')
    verdict = chain.gate(ROUTE, evidence(cases=cases), candidate=CANDIDATE, baseline=BASELINE, code=CODE)
    assert verdict == chain.Gate(True, True, ())


@pytest.mark.parametrize('changes, reason', [
    (dict(cases={**{n: dict(verdict='passed') for n in CASES}, 'tool-turn': dict(verdict='failed')}), 'tool-turn: failed'),
    (dict(cases={**{n: dict(verdict='passed') for n in CASES}, 'startup': dict(verdict='not-reached')}), 'startup: not-reached'),
    (dict(held='rehearsal did not finish'), 'the rehearsal held'),
    (dict(teardown=dict(processes=1, listeners=0, folders=0, sockets=0)), 'teardown left something behind'),
    (dict(fence_unchanged=False), 'the ship changed during the rehearsal'),
    (dict(delivered=False), 'the rehearsal report was not delivered'),
    (dict(candidate=dict(version='2.0.1', digest=A, verified=False)), 'candidate artifact not verified'),
    (dict(baseline=dict(version='2.0.0', digest=C, verified=True)), 'baseline artifact not verified'),
    (dict(code=dict(commit='9' * 40, tree='2' * 40)), 'rehearsed on other code'),
    (dict(contract='contract-0'), 'rehearsed under another contract'),
])
def test_a_complete_report_that_is_not_eligible_holds_the_counted_spend(tmp_path, changes, reason):
    verdict = chain.gate(ROUTE, evidence(**changes), candidate=CANDIDATE, baseline=BASELINE, code=CODE)
    assert verdict.complete and not verdict.eligible
    assert any(reason in item for item in verdict.reasons)
    calls = Calls(rehearsal=evidence(**changes))
    result = step(tmp_path, calls)
    assert result.record.stage == chain.HELD and reason in result.record.hold['reason']
    assert result.record.rehearsal['complete'] and not result.record.rehearsal['eligible']
    step(tmp_path, calls)
    assert calls.qualified == [] and len(calls.rehearsed) == 1


@pytest.mark.parametrize('changes, missing', [
    (dict(cases={name: dict(verdict='passed') for name in CASES[:-1]}), 'the fixed case list'),
    (dict(cases={**{name: dict(verdict='passed') for name in CASES}, 'extra': dict(verdict='passed')}), 'the fixed case list'),
    (dict(cases={**{name: dict(verdict='passed') for name in CASES}, 'resume': dict(verdict='skipped')}), 'resume: no verdict'),
    (dict(teardown=dict(processes=0)), 'teardown evidence'),
    (dict(fence_unchanged=None), 'fence evidence'),
    (dict(delivered='yes'), 'delivery evidence'),
])
def test_an_incomplete_report_is_never_eligible(changes, missing):
    verdict = chain.gate(ROUTE, evidence(**changes), candidate=CANDIDATE, baseline=BASELINE, code=CODE)
    assert not verdict.complete and not verdict.eligible
    assert f'incomplete: {missing}' in verdict.reasons


def test_no_rehearsal_is_neither_complete_nor_eligible():
    assert chain.gate(ROUTE, None, candidate=CANDIDATE, baseline=BASELINE, code=CODE) == chain.Gate(
        False, False, ('no rehearsal on record',))


def test_only_a_compact_fixed_form_of_the_report_is_kept(tmp_path):
    raw = evidence(held=None, screen='x' * 10 ** 6, cases={
        **{name: dict(verdict='passed', label='shared', text='native text ' * 1000) for name in CASES}})
    step(tmp_path, Calls(rehearsal=raw))
    path = tmp_path / chain.FOLDER / 'codex' / f'{A}.json'
    assert path.stat().st_size < 4096
    assert 'native text' not in path.read_text() and 'screen' not in path.read_text()


@pytest.mark.parametrize('raw', [object(), dict(evidence(), cases={name: object() for name in CASES}), 'text'])
def test_an_unserializable_or_foreign_report_leaves_a_small_readable_hold(tmp_path, raw):
    calls = Calls(rehearsal=raw)
    result = step(tmp_path, calls)
    assert result.record.stage == chain.HELD and 'incomplete' in result.record.hold['reason'] \
        or 'no rehearsal on record' in result.record.hold['reason']
    assert chain.read(tmp_path, 'codex', A).stage == chain.HELD
    assert chain.status(tmp_path, 'codex', now=lambda: LOOK.at)[0].startswith('codex 2.0.1 held at rehearsed')


# ---- the counted step ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('outcome', ['passed', 'evidence-only'])
def test_an_evidence_only_route_never_admits(tmp_path, outcome):
    calls = Calls(outcome=outcome)
    step(tmp_path, calls, route=EVIDENCE_ROUTE)
    result = step(tmp_path, calls, route=EVIDENCE_ROUTE)
    assert result.action == chain.EVIDENCE_ONLY and result.record.stage == chain.EVIDENCE_ONLY
    assert step(tmp_path, calls, route=EVIDENCE_ROUTE).action == chain.EVIDENCE_ONLY
    assert len(calls.qualified) == 1


def test_an_evidence_only_result_on_a_counted_route_does_not_count(tmp_path):
    calls = Calls(outcome='evidence-only')
    step(tmp_path, calls)
    assert step(tmp_path, calls).record.stage == chain.EVIDENCE_ONLY


@pytest.mark.parametrize('outcome', ['held', 'busy', None, 'x' * 10 ** 6, RuntimeError('native')])
def test_a_counted_attempt_that_does_not_pass_holds_and_is_not_retried(tmp_path, outcome):
    calls = Calls(outcome=outcome)
    step(tmp_path, calls)
    result = step(tmp_path, calls)
    assert result.record.stage == chain.HELD and result.record.hold['stage'] == chain.COUNTING
    assert len(result.record.hold['reason']) < 600
    step(tmp_path, calls)
    assert len(calls.qualified) == 1


def test_a_rehearsal_that_raises_holds(tmp_path):
    calls = Calls(rehearsal=OSError('cut'))
    result = step(tmp_path, calls)
    assert result.record.stage == chain.HELD and result.record.hold == dict(
        stage=chain.REHEARSING, reason='the rehearsal did not finish; held for review')
    step(tmp_path, calls)
    assert len(calls.rehearsed) == 1 and calls.qualified == []


# ---- time ---------------------------------------------------------------------------------------------------------

def test_the_look_is_kept_across_midnight_and_counts_its_own_day(tmp_path):
    late = chain.Look(datetime(2030, 1, 1, 23, 50, tzinfo=UTC))
    calls = Calls()
    step(tmp_path, calls, look=late, at=late.at)
    next_look = chain.Look(datetime(2030, 1, 2, 16, tzinfo=UTC))
    result = step(tmp_path, calls, look=next_look, at=late.at + timedelta(minutes=40))
    assert result.action == chain.COUNTED
    assert calls.qualified == [(CANDIDATE, '2030-01-01')]
    assert result.record.look_at == late.at.isoformat()


def test_deadlines_count_from_the_first_look_and_two_hours_hold(tmp_path):
    calls = Calls()
    step(tmp_path, calls)
    later_look = chain.Look(LOOK.at + timedelta(hours=3))
    result = step(tmp_path, calls, look=later_look, at=LOOK.at + timedelta(minutes=121))
    assert result.record.stage == chain.HELD and 'two hours' in result.record.hold['reason']
    assert calls.qualified == []


def test_a_candidate_first_seen_after_its_two_hours_is_never_rehearsed(tmp_path):
    calls = Calls()
    result = step(tmp_path, calls, at=LOOK.at + timedelta(hours=2, seconds=1))
    assert result.record.stage == chain.HELD and calls.rehearsed == []


# ---- reporting ----------------------------------------------------------------------------------------------------

def test_a_failed_report_is_sent_again_with_the_same_key_without_running_anything(tmp_path):
    calls = Calls(rehearsal=evidence(delivered=False), delivered=False)
    assert step(tmp_path, calls).action == chain.HELD
    assert step(tmp_path, calls).action == chain.HELD
    calls.delivered = True
    assert step(tmp_path, calls).action == 'reported'
    assert step(tmp_path, calls).action == chain.HELD
    assert len(calls.reports) == 3 and len({key for _, key in calls.reports}) == 1
    assert len(calls.rehearsed) == 1 and calls.qualified == []
    report = chain.read(tmp_path, 'codex', A).report
    assert report['state'] == 'delivered' and report['attempts'] == 3


def test_overlapping_entries_never_dispatch_one_hold_twice(tmp_path):
    calls = Calls(rehearsal=evidence(delivered=False))
    inner = []
    real = calls.report

    def report(record, key):
        inner.append(step(tmp_path, Calls()).action)  # the manual entry while the daily one is reporting
        return real(record, key)

    calls.report = report
    assert step(tmp_path, calls).action == 'reported'
    assert inner == ['busy'] and len(calls.reports) == 1
    assert step(tmp_path, Calls()).action == chain.HELD


def test_a_delivery_recorded_under_contention_is_not_sent_again(tmp_path, locked, monkeypatch):
    monkeypatch.setattr(chain, 'FINISH_SECONDS', 0.05)
    calls = Calls(rehearsal=evidence(delivered=False))
    real = calls.report

    def report(record, key):
        locked.take()  # another entry holds the lock just after this delivery succeeds
        return real(record, key)

    calls.report = report
    assert step(tmp_path, calls).action == 'reported'
    assert saved(tmp_path)['report']['state'] == 'dispatching'
    locked.release()
    later = Calls()
    assert step(tmp_path, later).action == chain.HELD
    assert later.reports == [] and saved(tmp_path)['report']['state'] == 'delivered'


def test_a_failure_recorded_under_contention_is_sent_again(tmp_path, locked, monkeypatch):
    monkeypatch.setattr(chain, 'FINISH_SECONDS', 0.05)
    calls = Calls(rehearsal=evidence(delivered=False), delivered=False)
    real = calls.report

    def report(record, key):
        locked.take()
        return real(record, key)

    calls.report = report
    assert step(tmp_path, calls).action == chain.HELD
    locked.release()
    retry = Calls()
    assert step(tmp_path, retry).action == 'reported'
    assert [key for _, key in retry.reports] == [key for _, key in calls.reports]


def test_the_delivery_key_is_the_hold_alone(tmp_path):
    step(tmp_path, Calls(rehearsal=evidence(delivered=False)))
    record = chain.read(tmp_path, 'codex', A)
    assert chain.delivery_key(record) == chain.delivery_key(replace(record, report=None, owner=None))
    assert chain.delivery_key(record) != chain.delivery_key(replace(record, hold=dict(stage='held', reason='other')))


# ---- reading ------------------------------------------------------------------------------------------------------

def test_entries_that_cannot_be_taken_write_nothing(tmp_path):
    with pytest.raises(chain.Refused):
        step(tmp_path, Calls(), baseline=CANDIDATE)
    for code in (dict(commit='1' * 40), dict(commit='1' * 40, tree='nothex'), dict(commit='1' * 39, tree='2' * 40)):
        with pytest.raises(chain.Refused):
            step(tmp_path, Calls(), code=code)
    with pytest.raises(chain.Refused):
        chain.Route('codex', 'fixed', CASES, frozenset({'absent'}), 'contract-1', True)
    with pytest.raises(chain.Refused):
        chain.Look(datetime(2030, 1, 1))
    assert not (tmp_path / chain.FOLDER).exists()


@pytest.mark.parametrize('fields', [
    dict(program='claude'),
    dict(look_at='not a time'),
    dict(look_at='2030-01-01T16:00:00'),
    dict(stage=chain.COUNTED),
    dict(stage=chain.COUNTING, owner=None),
    dict(owner=dict(pid=1, start='x', token='0' * 32)),
    dict(stage=chain.HELD, hold=dict(stage=chain.REHEARSED)),
    dict(stage=chain.HELD, hold='text'),
    dict(identity=dict(chain.identity_of(ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE),
                       code=dict(commit='z' * 40, tree='2' * 40))),
    dict(rehearsal=dict(evidence=dict(cases='x'), complete=True, eligible=True, reasons=[])),
    dict(spend=dict(other={})),
    dict(unknown=1),
    dict(rehearsal=None),
    dict(rehearsal=dict(evidence=None, complete=False, eligible=False, reasons=['no rehearsal on record'])),
    dict(spend=dict(rehearsal=dict(at='2030-01-01T16:00:00'))),
    dict(spend=dict(rehearsal=dict(at=LOOK.at.isoformat()), counted=dict(at=LOOK.at.isoformat(), day='2030-01-01'))),
    dict(version='2.0.9'),
])
def test_a_journal_record_the_chain_did_not_write_is_unreadable_and_never_spent_on(tmp_path, fields):
    step(tmp_path, Calls())
    rewrite(tmp_path, **fields)
    before = saved(tmp_path)
    calls = Calls()
    assert step(tmp_path, calls).action == 'unreadable'
    assert calls.rehearsed == calls.qualified == calls.reports == []
    assert saved(tmp_path) == before
    assert chain.status(tmp_path, 'codex') == ['codex release chain unreadable']


def test_status_names_holds_late_and_stalled_stages(tmp_path):
    assert chain.status(tmp_path, 'codex', now=lambda: LOOK.at) == []
    calls = Calls()
    step(tmp_path, calls)
    assert chain.status(tmp_path, 'codex', now=lambda: LOOK.at + timedelta(minutes=10)) == []
    assert chain.status(tmp_path, 'codex', now=lambda: LOOK.at + timedelta(minutes=51)) == [
        f'codex 2.0.1 late at rehearsed (look {LOOK.at.isoformat()})']
    assert chain.status(tmp_path, 'codex', now=lambda: LOOK.at + timedelta(minutes=121)) == [
        f'codex 2.0.1 stalled at rehearsed (look {LOOK.at.isoformat()})']
    step(tmp_path, calls, at=LOOK.at + timedelta(minutes=121))
    assert chain.status(tmp_path, 'codex', now=lambda: LOOK.at) == [
        'codex 2.0.1 held at rehearsed (two hours from the look have passed; held for review)']


def test_an_unreadable_journal_is_said_so(tmp_path):
    step(tmp_path, Calls())
    (tmp_path / chain.FOLDER / 'codex' / f'{A}.json').write_text('{')
    assert chain.status(tmp_path, 'codex') == ['codex release chain unreadable']


# ---- saved evidence is revalidated against its saved identity -------------------------------------------------------

def _counted(tmp_path):
    calls = Calls()
    step(tmp_path, calls)
    assert step(tmp_path, calls).action == chain.COUNTED
    return saved(tmp_path)


@pytest.mark.parametrize('edit', [
    'missing case', 'extra case', 'non-strict boolean', 'stored verdict disagrees', 'failed required case',
    'candidate version', 'evidence none', 'outcome text', 'evidence-only on a counted identity',
])
def test_a_counted_record_whose_saved_evidence_does_not_hold_is_unreadable(tmp_path, edit):
    record = _counted(tmp_path)
    rehearsal = json.loads(json.dumps(record['rehearsal']))
    kept = rehearsal['evidence']
    fields = {}
    if edit == 'missing case':
        kept['cases'].pop('resume')
    elif edit == 'extra case':
        kept['cases']['extra'] = dict(verdict='passed', label='shared')
    elif edit == 'non-strict boolean':
        kept['fence_unchanged'] = 1
    elif edit == 'stored verdict disagrees':
        rehearsal['reasons'] = ['a reason the evidence does not give']
    elif edit == 'failed required case':
        kept['cases']['startup']['verdict'] = 'failed'
        rehearsal.update(eligible=False, reasons=['startup: failed'])
    elif edit == 'candidate version':
        kept['candidate']['version'] = '2.0.9'
    elif edit == 'evidence none':
        rehearsal.update(evidence=None, complete=False, eligible=False, reasons=['no rehearsal on record'])
    elif edit == 'outcome text':
        fields['outcome'] = 'raw text from a callback'
    else:
        fields['stage'] = chain.EVIDENCE_ONLY
        fields['outcome'] = 'passed'
    rewrite(tmp_path, rehearsal=rehearsal, **fields)
    before = saved(tmp_path)
    calls = Calls()
    assert step(tmp_path, calls).action == 'unreadable'
    assert calls.rehearsed == calls.qualified == calls.reports == [] and saved(tmp_path) == before
    assert chain.status(tmp_path, 'codex') == ['codex release chain unreadable']


@pytest.mark.parametrize('report', [
    dict(key='0' * 32, state='failed', attempts=1),
    dict(state='failed', attempts='1'),
    dict(state='failed', attempts=0),
    dict(state='dispatching', attempts=1),
    dict(state='delivered', attempts=1, owner=dict(pid=1, start='x', token='0' * 32)),
    dict(state='sent', attempts=1),
])
def test_a_malformed_report_intent_is_unreadable_and_never_dispatched(tmp_path, report):
    calls = Calls(rehearsal=evidence(delivered=False), delivered=False)
    step(tmp_path, calls)
    key = chain.delivery_key(chain.read(tmp_path, 'codex', A))
    rewrite(tmp_path, report={'key': key, **report})
    other = Calls()
    assert step(tmp_path, other).action == 'unreadable'
    assert other.reports == []


@pytest.mark.parametrize('completion', [
    dict(stage=chain.COUNTED, outcome='passed'),
    dict(stage=chain.REHEARSED),
    dict(stage=chain.HELD),
    dict(stage=chain.HELD, hold=dict(stage=chain.COUNTING, reason='x')),
    dict(stage=chain.REHEARSED, rehearsal=dict(evidence=None, complete=False, eligible=False,
                                                reasons=['no rehearsal on record'])),
    dict(stage=chain.REHEARSED, outcome='passed', rehearsal=None),
])
def test_only_a_legal_completion_is_applied(tmp_path, completion):
    owner = chain.Owner(7, 'ended')
    record = chain.Record('codex', CANDIDATE.version, A, LOOK.at.isoformat(), stage=chain.REHEARSING,
                          owner=dict(pid=7, start='ended', token='5' * 32),
                          identity=chain.identity_of(ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE),
                          spend=dict(rehearsal=dict(at=LOOK.at.isoformat())))
    step(tmp_path, Calls(), at=LOOK.at + timedelta(hours=3))  # makes the folder; holds an unrelated first record
    place = tmp_path / chain.FOLDER / 'codex'
    (place / f'{A}.json').unlink()
    chain._write(place, record)
    chain._durable(place, chain._completion_name(record, chain.REHEARSING, '5' * 32), completion, exclusive=True)
    before = saved(tmp_path)
    calls = Calls()
    assert step(tmp_path, calls, starts=alive(owner)).action == 'unreadable'
    assert calls.rehearsed == calls.qualified == calls.reports == [] and saved(tmp_path) == before


# ---- an owner seen ended may have recorded its outcome a moment before -------------------------------------------

def test_an_outcome_recorded_as_its_owner_ends_is_applied_not_held(tmp_path):
    """Interleaving: the first look finds no completion; the owner then records it and ends; only then is it read."""
    calls = Calls()
    step(tmp_path, calls)  # REHEARSED: now stand a foreign counted owner in place
    spend = {**saved(tmp_path)['spend'], 'counted': dict(at=LOOK.at.isoformat(), day='2030-01-01')}
    rewrite(tmp_path, stage=chain.COUNTING, owner=dict(pid=9, start='owner', token='9' * 32), spend=spend)
    record = chain.read(tmp_path, 'codex', A)
    place = tmp_path / chain.FOLDER / 'codex'

    def starts(pid):
        assert pid == 9
        chain._durable(place, chain._completion_name(record, chain.COUNTING, '9' * 32),
                       dict(stage=chain.COUNTED, outcome='passed'), exclusive=True)
        return None  # it ended right after recording

    later = Calls()
    result = step(tmp_path, later, starts=starts)
    assert result.action == chain.COUNTED and result.record.outcome == 'passed'
    assert result.record.spend == spend  # reconciling the old claim cannot assign it the later caller
    assert later.qualified == [] and later.reports == []


def test_a_delivery_marked_as_its_dispatcher_ends_is_not_sent_again(tmp_path):
    calls = Calls(rehearsal=evidence(delivered=False), delivered=False)
    step(tmp_path, calls)
    record = chain.read(tmp_path, 'codex', A)
    key = chain.delivery_key(record)
    rewrite(tmp_path, report=dict(key=key, state='dispatching', attempts=2,
                                  owner=dict(pid=9, start='dispatcher', token='9' * 32)))
    place = tmp_path / chain.FOLDER / 'codex'

    def starts(pid):
        chain._durable(place, chain._delivered_name(record, key), dict(key=key), exclusive=True)
        return None

    later = Calls()
    assert step(tmp_path, later, starts=starts).action == chain.HELD
    assert later.reports == [] and saved(tmp_path)['report'] == dict(key=key, state='delivered', attempts=2)


@pytest.mark.parametrize('marker', [dict(key='0' * 32), dict(), 'not a marker'])
def test_only_a_valid_marker_for_the_exact_key_proves_delivery(tmp_path, marker):
    calls = Calls(rehearsal=evidence(delivered=False), delivered=False)
    step(tmp_path, calls)
    record = chain.read(tmp_path, 'codex', A)
    key = chain.delivery_key(record)
    place = tmp_path / chain.FOLDER / 'codex'
    path = place / chain._delivered_name(record, key)
    path.write_text(json.dumps(marker))
    path.chmod(0o600)
    retry = Calls()
    assert step(tmp_path, retry).action == 'reported'
    assert [k for _, k in retry.reports] == [key]


# ---- the counted outcome is a fixed word ----------------------------------------------------------------------------

def test_a_counted_callbacks_own_text_never_reaches_the_journal_or_status(tmp_path):
    calls = Calls(outcome='native error text: /home/someone/secret path')
    step(tmp_path, calls)
    result = step(tmp_path, calls)
    assert result.record.outcome == 'unknown'
    assert result.record.hold == dict(stage=chain.COUNTING, reason='counted attempt: unknown')
    text = (tmp_path / chain.FOLDER / 'codex' / f'{A}.json').read_text()
    assert 'native error' not in text and 'secret' not in text
    assert chain.status(tmp_path, 'codex', now=lambda: LOOK.at) == [
        'codex 2.0.1 held at counting (counted attempt: unknown)']


@pytest.mark.parametrize('said, word', [('held', 'held'), ('busy', 'busy'), ('deferred', 'deferred'),
                                         ('unresolved', 'unresolved'), (None, 'unknown'), (3, 'unknown')])
def test_known_outcomes_keep_their_word(tmp_path, said, word):
    calls = Calls(outcome=said)
    step(tmp_path, calls)
    assert step(tmp_path, calls).record.hold['reason'] == f'counted attempt: {word}'


# ---- large case lists stay readable -------------------------------------------------------------------------------

def _many(count, width=7):
    names = tuple(f'case-{n:0{width - 5}d}'[:64] for n in range(1, count + 1))
    return chain.Route('codex', 'fixed', names, frozenset(names), 'contract-1', True)


def test_an_incomplete_report_on_many_cases_holds_once_readably_and_stays_so_on_restart(tmp_path):
    route = _many(20)
    calls = Calls(rehearsal={})
    result = step(tmp_path, calls, route=route)
    assert result.action == 'reported' and result.record.stage == chain.HELD
    reason = result.record.hold['reason']
    assert len(reason) <= chain.REASON_CHARS and reason.endswith('more')
    assert len(result.record.rehearsal['reasons']) == 1 + 20 + 3  # case list, each case, teardown, fence, delivery
    for owner in (chain.Owner(101, 'after a restart'), chain.Owner(102, 'and another')):
        again = Calls()
        assert step(tmp_path, again, route=route, owner=owner).action == chain.HELD
        assert again.rehearsed == again.reports == []
    assert len(calls.reports) == 1
    assert chain.status(tmp_path, 'codex', now=lambda: LOOK.at) == [f'codex 2.0.1 held at rehearsed ({reason})']


def test_the_largest_route_leaves_room_in_the_journal(tmp_path):
    names = tuple(f'{n:02d}-' + 'x' * 61 for n in range(chain.MAX_CASES))
    route = chain.Route('codex', 'fixed', names, frozenset(names), 'contract-1', True)
    calls = Calls(rehearsal={})
    assert step(tmp_path, calls, route=route).action == 'reported'
    size = (tmp_path / chain.FOLDER / 'codex' / f'{A}.json').stat().st_size
    assert size < chain.RECORD_BYTES // 2
    assert chain.read(tmp_path, 'codex', A).stage == chain.HELD


def test_a_route_beyond_the_case_bound_is_refused_before_anything_is_written(tmp_path):
    with pytest.raises(chain.Refused):
        _many(chain.MAX_CASES + 1)
    assert not (tmp_path / chain.FOLDER).exists()


def test_held_reason_keeps_whole_reasons_and_counts_the_rest():
    reasons = [f'reason {n} ' + 'y' * 40 for n in range(30)]
    line = chain.held_reason(reasons)
    assert len(line) <= chain.REASON_CHARS and line.startswith('reason 0 ') and line.endswith(' more')
    assert chain.held_reason(['short']) == 'short'
    assert chain.held_reason(['z' * 600]) == '1 reasons'


def test_an_outcome_that_fits_alone_but_not_merged_holds_small_and_reports(tmp_path, monkeypatch):
    real = chain._durable

    def durable(place, name, value, **options):
        if name == f'{A}.json' and value.get('stage') == chain.REHEARSED:
            raise chain.Oversized('release chain value oversized')
        return real(place, name, value, **options)

    monkeypatch.setattr(chain, '_durable', durable)
    calls = Calls()
    result = step(tmp_path, calls)
    assert result.record.stage == chain.HELD and 'could not be kept' in result.record.hold['reason']
    assert chain.read(tmp_path, 'codex', A).stage == chain.HELD
    monkeypatch.setattr(chain, '_durable', real)
    step(tmp_path, calls)
    assert len(calls.rehearsed) == 1 and calls.qualified == [] and len(calls.reports) == 1


# A counted claim on a route without an ordinary phase belongs to the entry that actually claimed it.

@pytest.mark.parametrize('first, later', [('manual', 'daily'), ('daily', 'manual')])
@pytest.mark.parametrize('result, stage', [('passed', chain.COUNTED), ('evidence-only', chain.EVIDENCE_ONLY),
                                           ('failed', chain.HELD)])
def test_counted_origin_is_visible_before_the_callback_and_survives_reconciliation(
        tmp_path, locked, monkeypatch, first, later, result, stage):
    calls = Calls(outcome=result)
    assert step(tmp_path, calls, entry=later).action == chain.REHEARSED
    inside = []
    real = calls.qualify

    def count(candidate, day):
        running = chain.read(tmp_path, 'codex', A)
        inside.append((running, step(tmp_path, Calls(), entry=later).action))
        locked.take()
        return real(candidate, day)

    monkeypatch.setattr(chain, 'FINISH_SECONDS', 0.05)
    calls.qualify = count
    assert step(tmp_path, calls, entry=first).action == 'pending'
    locked.release()
    [(running, overlap)] = inside
    assert running.stage == chain.COUNTING and overlap == 'busy'
    spent = dict(at=LOOK.at.isoformat(), day='2030-01-01', entry=first, claim=running.owner['token'])
    assert running.spend['counted'] == saved(tmp_path)['spend']['counted'] == spent
    assert calls.qualified == [(CANDIDATE, '2030-01-01')]
    again = Calls()
    for entry in (later, first, later):
        settled = step(tmp_path, again, entry=entry).record
        assert settled.stage == stage and settled.spend['counted'] == spent
        assert chain.read(tmp_path, 'codex', A).spend['counted'] == spent
    assert not again.rehearsed and not again.qualified


@pytest.mark.parametrize('first, later', [('manual', 'daily'), ('daily', 'manual')])
def test_counted_interruption_preserves_the_claimants_entry(tmp_path, monkeypatch, first, later):
    calls = Calls()
    step(tmp_path, calls, entry=later)
    real = chain._durable

    def interrupt(place, name, value, **options):
        if name.endswith('.done.json'):
            raise OSError('interrupted')
        real(place, name, value, **options)

    with monkeypatch.context() as patch:
        patch.setattr(chain, '_durable', interrupt)
        assert step(tmp_path, calls, entry=first).action == 'pending'
    running = saved(tmp_path)
    spent = running['spend']['counted']
    assert spent['entry'] == first and spent['claim'] == running['owner']['token']
    held = step(tmp_path, calls, entry=later).record
    assert held.stage == chain.HELD and held.spend['counted'] == spent
    assert len(calls.qualified) == 1


def test_legacy_counted_origin_is_unknown_even_after_a_daily_call(tmp_path):
    raw = _counted(tmp_path)
    legacy = dict(at=LOOK.at.isoformat(), day='2030-01-01')
    rewrite(tmp_path, spend=dict(raw['spend'], counted=legacy))
    calls = Calls()
    for entry in ('daily', 'manual'):
        assert step(tmp_path, calls, entry=entry).record.spend['counted'] == legacy
        assert chain.read(tmp_path, 'codex', A).spend['counted'] == legacy
    assert not calls.qualified


@pytest.mark.parametrize('change', [
    lambda item: item.pop('entry'), lambda item: item.pop('claim'), lambda item: item.update(entry=None),
    lambda item: item.update(entry='nightly'), lambda item: item.update(claim='bad'),
    lambda item: item.update(extra=True),
])
def test_incomplete_or_malformed_counted_origin_is_unreadable(tmp_path, change):
    raw = _counted(tmp_path)
    change(raw['spend']['counted'])
    rewrite(tmp_path, spend=raw['spend'])
    calls = Calls()
    assert step(tmp_path, calls).action == 'unreadable'
    assert saved(tmp_path) == raw and not calls.qualified


def test_a_running_counted_origin_must_name_its_own_token(tmp_path):
    step(tmp_path, Calls())
    spend = dict(saved(tmp_path)['spend'], counted=dict(at=LOOK.at.isoformat(), day='2030-01-01',
                                                       entry='daily', claim='1' * 32))
    rewrite(tmp_path, stage=chain.COUNTING, owner=dict(pid=7, start='gone', token='2' * 32), spend=spend)
    assert step(tmp_path, Calls(), entry='manual').action == 'unreadable'


def test_an_omitted_entry_cannot_claim_a_daily_count(tmp_path):
    calls = Calls()
    assert step(tmp_path, calls).action == chain.REHEARSED
    with pytest.raises(chain.Refused, match='explicit'):
        chain.advance(tmp_path, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                      rehearse=calls.rehearse, qualify=calls.qualify, report=calls.report,
                      now=lambda: LOOK.at, owner=ME, starts=alive(ME))
    assert not calls.qualified and 'counted' not in saved(tmp_path)['spend']
    assert step(tmp_path, calls, entry='manual').record.spend['counted']['entry'] == 'manual'


def test_rehearsal_ceiling_and_terminal_reads_leave_the_original_counted_claim_alone(tmp_path):
    calls = Calls()
    step(tmp_path, calls)
    observed = []

    def capped():
        return chain.advance(tmp_path, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                             rehearse=calls.rehearse, report=calls.report, ceiling=chain.REHEARSED,
                             now=lambda: LOOK.at, owner=ME, starts=alive(ME), entry='daily')

    def qualify(candidate, day):
        observed.append(capped().record)
        return 'passed'

    calls.qualify = qualify
    result = step(tmp_path, calls, entry='manual')
    assert result.action == chain.COUNTED and observed[0].stage == chain.COUNTING
    assert result.record.spend['counted']['entry'] == 'manual'
    assert observed[0].spend == result.record.spend == capped().record.spend
    again = chain.advance(tmp_path, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE, look=LOOK,
                          rehearse=calls.rehearse, qualify=qualify, report=calls.report, now=lambda: LOOK.at,
                          owner=ME, starts=alive(ME))
    assert again.action == chain.COUNTED and again.record.spend == result.record.spend
    assert len(observed) == 1
