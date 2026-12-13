"""Exercise both disabled Codex sources through the real journal, with synthetic observations only."""

from copy import deepcopy
from datetime import datetime
import hashlib
import json

import pytest

from quarterdeck import release_chain as chain
from quarterdeck.harness import codex_admission, codex_cases, codex_proved, codex_release

from . import test_codex_admission as data
from .test_codex_admission import counted, ordinary, passed  # noqa: F401 (fixtures)
from .test_release_chain import Calls, ME, alive, evidence

ROUTE = chain.Route(codex_release.PROGRAM, codex_release.ROUTE, codex_cases.CASES, frozenset(codex_cases.CASES),
                    data.CONTRACT, counted=True, ordinary=True)
CANDIDATE = chain.Artifact(data.VERSION, data.DIGEST)
BASELINE = chain.Artifact('0.999.1', 'b' * 64)
STAGED = chain.Staged(data.TARGET, data.PATH, data.IDENTITY)
CODE = dict(commit='6' * 40, tree='7' * 40)
LOOK = datetime.fromisoformat('2030-12-31T23:55:00+00:00')
COUNT = datetime.fromisoformat(data.SPEND['counted'])
CHECK = datetime.fromisoformat('2031-01-01T00:00:00.100000+00:00')


class Trial:
    def __init__(self, runtime, counted_events, ordinary_events):
        self.runtime = runtime
        self.journal = chain.folder(runtime, ROUTE.program) / f'{data.DIGEST}.json'
        self.calls = Calls(evidence(
            candidate=dict(version=data.VERSION, digest=data.DIGEST, verified=True),
            baseline=dict(version=BASELINE.version, digest=BASELINE.digest, verified=True),
            code=CODE, contract=data.CONTRACT,
            cases={name: dict(verdict='passed', label='shared') for name in ROUTE.cases}))
        self.events = dict(counted=counted_events, ordinary=ordinary_events)
        self.invocations = []
        self.running = {}
        self.during = None

    def source(self, claim, prior=None):
        phase = claim['phase']
        self.invocations.append((claim, prior))
        self.running[phase] = self.journal.read_bytes()
        events = deepcopy(self.events[phase])
        # The journal generates fresh tokens. All other observations come
        # from the independent synthetic trace, including the original day.
        for event in events:
            event['token'] = claim['token']
        reservation = data.sample(events, 'reserved')
        reservation['claim']['token'] = claim['token']
        if prior is not None:
            reservation['reverified'] = deepcopy(prior)
        if self.during:
            self.during(events)
        return events

    def advance(self, at, entry='daily'):
        # Rebuild the adapter every time, as on restart.
        proved = codex_proved.proved(lambda claim: self.source(claim),
                                     lambda claim, prior: self.source(claim, prior))
        return chain.advance(self.runtime, ROUTE, candidate=CANDIDATE, baseline=BASELINE, code=CODE,
                             look=chain.Look(at), pool=data.POOL, staged=STAGED, proved=proved, entry=entry,
                             rehearse=self.calls.rehearse, report=self.calls.report,
                             now=lambda: at, owner=ME, starts=alive(ME))

    def marker(self, stage):
        return self.journal.with_name(f'{data.DIGEST}.{stage}.claim.json')


@pytest.fixture
def trial(tmp_path, counted, ordinary, passed):
    events = data.observations(ordinary, passed)
    # Reserve ordinary after midnight, just before its observed check_start.
    reservation = data.sample(events, 'reserved')
    reservation['claim']['started_at'] = CHECK.isoformat()
    reservation['started_at'] = '2031-01-01T00:00:00.110000+00:00'
    trial = Trial(tmp_path, data.observations(counted, passed), events)
    assert trial.advance(LOOK).action == chain.REHEARSED
    assert not trial.invocations
    return trial


def test_sources_are_required_and_verifiers_are_bound_directly():
    with pytest.raises(TypeError):
        codex_proved.proved(None, None)
    proved = codex_proved.proved(list, list)
    assert proved.verify_counted is codex_admission.verify_counted_json
    assert proved.verify_ordinary is codex_admission.verify_ordinary_json


@pytest.mark.parametrize('first, second', [('manual', 'daily'), ('daily', 'manual')])
def test_reentry_and_replay_keep_one_claim_each_across_midnight(trial, first, second):
    nested = []
    trial.during = lambda events: nested.append(trial.advance(COUNT, second).action)
    qualified = trial.advance(COUNT, first)
    assert qualified.action == chain.QUALIFIED and not trial.marker(chain.CHECKING).exists()
    trial.during = lambda events: nested.append(trial.advance(CHECK, first).action)
    assert trial.advance(CHECK, second).action == chain.COUNTED
    assert nested == ['busy', 'busy']
    for entry in (first, second):
        assert trial.advance(CHECK, entry).action == chain.COUNTED

    record = chain.read(trial.runtime, ROUTE.program, data.DIGEST)
    assert record.look_at == LOOK.isoformat() and record.outcome == 'passed'
    assert trial.calls.rehearsed == [(CANDIDATE, BASELINE)] and not trial.calls.reports
    (count, absent), (check, prior) = trial.invocations
    assert absent is None and count['token'] != check['token']
    assert prior == dict(outcome='passed', claim=count, sha256=qualified.record.counted_result['sha256'])
    for phase, stage, entry, at, claim, kept in (
            ('counted', chain.COUNTING, first, COUNT, count, record.counted_result),
            ('ordinary', chain.CHECKING, second, CHECK, check, record.ordinary_result)):
        assert claim == chain.claim_of(record, phase) == kept['proof']['run']['claim']
        assert record.spend[phase] == dict(day=data.DAY, at=at.isoformat(), entry=entry, claim=claim['token'])
        assert json.loads(trial.marker(stage).read_text()) == dict(stage=stage, token=claim['token'])
        assert json.loads(trial.running[phase])['owner']['token'] == claim['token']
    assert codex_admission.verify_counted_json(count, record.counted_result['proof']) == prior
    assert codex_admission.verify_ordinary_json(check, record.ordinary_result['proof'], prior) == dict(
        outcome='passed', claim=check, sha256=record.ordinary_result['sha256'])


@pytest.mark.parametrize('phase', ['counted', 'ordinary'])
@pytest.mark.parametrize('fault, word', [('missing', 'incomplete'), ('crossed', 'uncertain'),
                                        ('reordered', 'uncertain'), ('other-reservation', 'uncertain')])
def test_missing_or_conflicting_observations_hold_without_retry(trial, phase, fault, word):
    if phase == 'ordinary':
        assert trial.advance(COUNT).action == chain.QUALIFIED

    def change(events):
        if fault == 'missing':
            events.pop()
        elif fault == 'crossed':
            events[-1]['phase'] = 'ordinary' if phase == 'counted' else 'counted'
        elif fault == 'reordered':
            events[1], events[2] = events[2], events[1]
        elif phase == 'counted':
            data.sample(events, 'reserved')['claim']['pool'] = 'another'
        else:
            data.sample(events, 'reserved')['reverified']['sha256'] = 'f' * 64

    trial.during = change
    held = trial.advance(CHECK if phase == 'ordinary' else COUNT, 'manual').record
    assert held.stage == chain.HELD and getattr(held, phase + '_result') == dict(outcome=word)
    assert trial.advance(CHECK).record.stage == chain.HELD
    assert len(trial.calls.reports) == 1
    assert len(trial.invocations) == (2 if phase == 'ordinary' else 1)


def test_failed_reverification_precedes_ordinary_claim_and_source(trial):
    assert trial.advance(COUNT).action == chain.QUALIFIED
    raw = json.loads(trial.journal.read_text())
    kept = raw['counted_result']
    # A consistent digest lets the journal read succeed. Only rechecking
    # the retained proof detects that teardown is no longer proved.
    kept['proof']['run']['cleanup']['removed'] = False
    kept['sha256'] = hashlib.sha256(chain.canonical(kept['proof'])).hexdigest()
    trial.journal.write_text(json.dumps(raw))
    assert chain.read(trial.runtime, ROUTE.program, data.DIGEST).stage == chain.QUALIFIED
    for entry in ('manual', 'daily'):
        held = trial.advance(CHECK, entry).record
        assert held.stage == chain.HELD and 'no longer verifies' in held.hold['reason']
        assert 'ordinary' not in held.spend and not trial.marker(chain.CHECKING).exists()
    assert len(trial.invocations) == 1 and len(trial.calls.reports) == 1


@pytest.mark.parametrize('phase, at, stage', [('counted', COUNT, chain.COUNTING), ('ordinary', CHECK, chain.CHECKING)])
def test_interrupted_owner_never_spends_again(trial, phase, at, stage):
    class Interrupted(BaseException):
        pass

    def interrupt(events):
        raise Interrupted

    if phase == 'ordinary':
        assert trial.advance(COUNT).action == chain.QUALIFIED
    trial.during = interrupt
    with pytest.raises(Interrupted):
        trial.advance(at, 'manual')
    assert trial.marker(stage).exists()
    assert chain.read(trial.runtime, ROUTE.program, data.DIGEST).stage == stage
    trial.during = None
    for entry in ('daily', 'manual'):
        held = trial.advance(CHECK, entry).record
        assert held.stage == chain.HELD and held.hold['stage'] == stage
        assert 'interrupted' in held.hold['reason']
    assert len(trial.invocations) == (2 if phase == 'ordinary' else 1)


def test_restart_applies_durable_completions_without_recollecting(trial):
    for phase, at, expected in [('counted', COUNT, chain.QUALIFIED), ('ordinary', CHECK, chain.COUNTED)]:
        assert trial.advance(at).action == expected
        # Simulate a stop after the completion was synced, before journal update.
        trial.journal.write_bytes(trial.running[phase])
        assert trial.advance(at, 'manual').action == expected
    assert [claim['phase'] for claim, _ in trial.invocations] == ['counted', 'ordinary']
