"""A Claude Code release check's one reviewed retry of a first attempt held at its same-version restart, on fakes:
no program, pool, network or live run.

The first attempt reserves every stage from the baseline's start to the candidate's same-version restart, its six
inputs submitted, and then holds at the restart's own launch by its arguments check. The retry is taken on a review
message in the post store, as the operator's command takes it with --attempt 2; it has no reviewed third attempt.
"""
from __future__ import annotations

from datetime import timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from quarterdeck import post
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_release as release

from .test_claude_qualification import DIRECT, EVIDENCE_STATE, Transport, capture, run, staged_world, witnesses
from .test_claude_qualification_retry import (MEND, NOW, RUNNING, FailingStart, RetryTransport, first_unchanged,
                                              retry, review)

Step = forms.Step
INPUTS = ['01', '04', '05', '06', '07', '08']  # the six stages that reserve an input, in order


class Submitting(Transport):
    """A stand-in whose every input's submit key is sent, as the real transport's receipt says when it is."""

    def measure(self, ticket):
        self.tickets.append(ticket)
        if ticket.baseline_inputs or ticket.candidate_inputs:
            ticket.input(lambda: self.submissions.append(ticket.step), lambda: qualification.INPUT_SUBMITTED)
        for case in forms.CASES:
            if case.step == ticket.step and case.name in DIRECT and case.name not in self.prior:
                yield capture(self.world, case)


class RestartFails(Submitting):
    """The first attempt as the held one went: every input submitted, then the restart's launch refused."""

    def measure(self, ticket):
        if ticket.step == Step.CANDIDATE_RESTART:
            self.tickets.append(ticket)
            ticket.input(lambda: self.submissions.append(ticket.step), lambda: qualification.INPUT_SUBMITTED)
            raise qualification.LaunchFailed(qualification.CAUSE_ARGUMENTS)
        yield from super().measure(ticket)


class SubmittingRetry(Submitting):
    """The retry's own transport: its tickets are in retry-2, and its claim is on disk before it opens."""

    def __init__(self, world, **options):
        super().__init__(SimpleNamespace(**{**vars(world), 'folder': world.folder / forms.RETRY_FOLDER}), **options)

    def open(self, candidate, executable):
        assert (self.world.folder / 'started.json').exists(), 'the retry is consumed before anything opens'
        return super().open(candidate, executable)


def numbered(folder):
    return sorted(path.name for path in folder.iterdir() if path.name[:2].isdigit())


@pytest.fixture
def world(tmp_path):
    world = staged_world(tmp_path / 'origin')
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses=prior)
    world.origin.seats = {'pike': SimpleNamespace(role='captain'), 'worker': SimpleNamespace(role='worker')}
    first = run(world, RestartFails(world), prior=prior)
    assert (first.state, first.stage, first.details[:2], first.admission) == (
        'held', Step.CANDIDATE_RESTART, qualification.RESTART_DETAILS, None)
    assert numbered(world.folder) == sorted([f'{index:02d}.json' for index in range(9)]
                                            + [f'{index}.input.json' for index in INPUTS])
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json',
                                                                         *numbered(world.folder))}
    return world


def rewrite(world, name, data):
    path = world.folder / name
    if path.exists():
        path.chmod(0o600)
    path.write_bytes(data if isinstance(data, bytes) else forms.canonical(data))
    path.chmod(0o400)


def reviewed_again(world):
    """The review the captain would write of the files as they now stand."""
    world.first = {name: (world.folder / name).read_bytes()
                   for name in ('started.json', 'result.json', *numbered(world.folder))}


def ticket(step, candidate, baseline, cost=None):
    cost = qualification.COSTS.get(step, qualification.ZERO) if cost is None else cost
    return qualification.reservation_bytes(step, cost, SimpleNamespace(sha256=candidate),
                                           SimpleNamespace(sha256=baseline))


def receipt(step, raw, state=qualification.INPUT_SUBMITTED):
    return dict(contract=forms.CONTRACT, stage=step, reservation=sha256(raw).hexdigest(), input=state)


def test_the_exact_restart_shape_is_retried_once_in_its_own_folder(world):
    transport = SubmittingRetry(world)
    result = retry(world, review(world), transport)
    assert result.state == EVIDENCE_STATE
    assert (transport.opened, transport.closed) == (1, 1)
    runtime, digest = world.origin.runtime, world.candidate.sha256
    assert qualification.saved_result(runtime, digest, attempt=2) == result
    admission = forms.read(runtime, digest, result.admission, attempt=2)
    assert admission is not None and forms.resolve(runtime, digest, result.admission) == admission
    assert qualification.saved_result(runtime, digest).stage == Step.CANDIDATE_RESTART
    assert first_unchanged(world)
    claim = json.loads((world.folder / forms.RETRY_FOLDER / 'started.json').read_bytes())
    assert claim['retry'] == dict(attempt=2, review=claim['retry']['review'], mend=MEND, running=RUNNING, first=dict(
        started=sha256(world.first['started.json']).hexdigest(), result=sha256(world.first['result.json']).hexdigest()))
    alarms, notices = release.status(world.origin)
    assert alarms == []
    assert any(f'first attempt held at {Step.CANDIDATE_RESTART}; retried' in line for line in notices)
    with pytest.raises(qualification.RetryRefused, match='spent') as refused:
        retry(world, review(world), SubmittingRetry(world))
    assert refused.value.spent


def test_the_retry_counts_a_fresh_ceiling_of_eight_against_its_own_tickets(world):
    first = qualification.spend(world.folder)
    assert [first[field]['reserved'] for field in qualification.SPENT_FIELDS] == list(qualification.LIMITS)
    assert [first[field]['submitted'] for field in qualification.SPENT_FIELDS] == list(qualification.LIMITS)
    transport = SubmittingRetry(world)
    assert retry(world, review(world), transport).state == EVIDENCE_STATE
    # Borrowing from the first attempt's spent 1/5/1 would have refused the retry's very first input.
    assert transport.submissions == list(qualification.COSTS)
    retried = world.folder / forms.RETRY_FOLDER
    own = qualification.spend(retried)
    assert [own[field]['reserved'] for field in qualification.SPENT_FIELDS] == list(qualification.LIMITS)
    assert [own[field]['submitted'] for field in qualification.SPENT_FIELDS] == list(qualification.LIMITS)
    assert sum(qualification.LIMITS) + qualification.CANDIDATE_LAUNCHES - 1 == qualification.PAID_TURNS
    assert qualification.spend(world.folder) == first and first_unchanged(world)
    # The retry's ceiling is its own and no wider: one more candidate input past its five is refused before a ticket.
    baseline = forms.Artifact('2.1.317', world.pin.sha256)
    attempt = qualification.Attempt(SimpleNamespace(path=retried), world.candidate, baseline,
                                    lambda: world.sweep, lambda: world.now)
    attempt.spent = tuple(own[field]['reserved'] for field in qualification.SPENT_FIELDS)
    before = numbered(retried)
    with pytest.raises(qualification.Stop, match='budget exhausted'):
        with attempt.reserve(Step.CANDIDATE_QUEUE, (0, 1, 0)):
            pass
    assert numbered(retried) == before


def test_the_legacy_baseline_shape_never_reads_the_restart_shape(tmp_path, monkeypatch):
    world = staged_world(tmp_path / 'legacy')
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses=prior)
    world.origin.seats = {'pike': SimpleNamespace(role='captain')}
    assert run(world, FailingStart(world), prior=prior).stage == Step.BASELINE_START
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json', '00.json')}

    def unread(*args):
        raise AssertionError('the legacy path reads only its own shape')

    monkeypatch.setattr(qualification, '_restart_attempt', unread)
    assert retry(world, review(world), RetryTransport(world)).state == EVIDENCE_STATE
    assert first_unchanged(world)


def _drop(name):
    def change(world):
        (world.folder / name).unlink()
    return change


def _extra_receipt(index, step):
    def change(world):
        raw = (world.folder / f'{index:02d}.json').read_bytes()
        rewrite(world, qualification.input_receipt_name(index), receipt(step, raw))
    return change


def _receipt_state(index, step, state):
    def change(world):
        raw = (world.folder / f'{index:02d}.json').read_bytes()
        rewrite(world, qualification.input_receipt_name(index), receipt(step, raw, state))
    return change


def _substituted(world):
    """Ticket 01 rebound to another candidate digest, its receipt rebound to the substituted ticket."""
    baseline = json.loads(world.first['started.json'])['baseline']['sha256']
    raw = ticket(Step.BASELINE_INPUT, 'e' * 64, baseline)
    rewrite(world, '01.json', raw)
    rewrite(world, '01.input.json', receipt(Step.BASELINE_INPUT, raw))


def _unbound(world):
    rewrite(world, '06.input.json', dict(receipt(Step.CANDIDATE_TASK, b'another ticket')))


def _result(**fields):
    def change(world):
        data = json.loads(world.first['result.json'])
        rewrite(world, 'result.json', {**data, **fields})
    return change


def _details(second):
    def change(world):
        data = json.loads(world.first['result.json'])
        rewrite(world, 'result.json', {**data, 'details': [data['details'][0], second, *data['details'][2:]]})
    return change


def _started(**fields):
    def change(world):
        data = json.loads(world.first['started.json'])
        rewrite(world, 'started.json', {**data, **fields})
    return change


@pytest.mark.parametrize('change', [
    _drop('07.json'),  # a missing stage, receipt left behind
    lambda world: (_drop('07.json')(world), _drop('07.input.json')(world)),  # a missing stage, wholly
    _drop('08.input.json'),  # a reserved input with no receipt, uncertain
    _extra_receipt(3, Step.CANDIDATE_SCREEN),  # an extra input receipt on a stage that reserves none
    lambda world: rewrite(world, '09.json', ticket(Step.CLOSE, world.candidate.sha256, 'x')),  # an extra stage
    lambda world: rewrite(world, '04.input.json.bak', b'{}'),  # an unknown name in the numbered namespace
    _receipt_state(5, Step.CANDIDATE_QUEUE, qualification.INPUT_UNCERTAIN),
    _receipt_state(4, Step.CANDIDATE_INPUT, qualification.INPUT_NOT_SUBMITTED),
    _substituted,
    _unbound,
    _result(stage=Step.CANDIDATE_COMPACT.value),
    _result(admission='a' * 64),
    _details(qualification.LAUNCH_CHECK + qualification.CAUSE_RESTART),
    _details(qualification.LAUNCH_CHECK + qualification.CAUSE_ARGUMENTS + ' (ShipError)'),
    _started(retry={'attempt': 2}),
    _started(contract=4.0),
], ids=['missing-ticket', 'missing-stage', 'missing-receipt', 'extra-input', 'extra-stage', 'unknown-name',
        'uncertain-receipt', 'unsubmitted-receipt', 'digest-substitution', 'unbound-receipt', 'other-stage',
        'admission', 'other-cause', 'cause-with-class', 'not-a-first-claim', 'float-contract'])
def test_a_near_shape_is_refused_before_any_claim(world, change):
    change(world)
    reviewed_again(world)  # a review of the changed files, so only the shape refuses
    transport = SubmittingRetry(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, review(world), transport)
    assert str(refused.value) == qualification.FIRST_NOT_RETRIABLE and not refused.value.spent
    assert transport.opened == 0 and not (world.folder / forms.RETRY_FOLDER).exists()


def test_a_review_of_another_digest_takes_nothing(world):
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        retry(world, review(world, digest='e' * 64))
    assert not (world.folder / forms.RETRY_FOLDER).exists()


def _under_lock(monkeypatch, act):
    """ACT runs after every check outside the lock has passed and before the lock is taken."""
    real = qualification.private_declaration

    def declared(*args, **kwargs):
        found = real(*args, **kwargs)
        act()
        return found

    monkeypatch.setattr(qualification, 'private_declaration', declared)


@pytest.mark.parametrize('what', ['receipt', 'staged', 'pin', 'mend', 'running', 'expired'])
def test_a_change_under_the_lock_claims_nothing(world, monkeypatch, what):
    message = review(world)
    calls = []
    options = {}
    if what == 'receipt':
        _under_lock(monkeypatch, lambda: _receipt_state(7, Step.CANDIDATE_COMPACT, qualification.INPUT_UNCERTAIN)(
            world))
        words = qualification.FIRST_NOT_RETRIABLE
    elif what == 'staged':
        _under_lock(monkeypatch, lambda: monkeypatch.setattr(release, 'staged_candidate', lambda runtime: None))
        words = 'the verified pending release changed since its review'
    elif what == 'pin':
        pin = world.origin.program_pins[forms.PROGRAM]
        other = SimpleNamespace(path=pin.path.with_name('claude-2.1.318'), sha256=pin.sha256, verified=pin.verified)
        _under_lock(monkeypatch, lambda: setattr(world.origin, 'program_pins', {forms.PROGRAM: other}))
        words = 'the baseline pin changed since its review'
    elif what == 'mend':
        options['contains'] = lambda mend, commit: calls.append(mend) or len(calls) == 1
        words = 'the running code does not contain the reviewed mend'
    elif what == 'running':
        commits = iter([RUNNING, '4' * 40])
        options['running'] = lambda: next(commits)
        options['contains'] = lambda mend, commit: mend == MEND
        words = 'the review or the running mend changed since its review'
    else:
        times = iter([NOW, NOW, NOW + timedelta(hours=qualification.REVIEW_HOURS)])
        options['now'] = lambda: next(times)
        words = f'the review is not from the last {qualification.REVIEW_HOURS} hours'
    transport = SubmittingRetry(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, message, transport, **options)
    assert str(refused.value) == words and not refused.value.spent
    assert transport.opened == 0 and not (world.folder / forms.RETRY_FOLDER / 'started.json').exists()
    if what != 'receipt':
        assert first_unchanged(world)


def test_a_third_attempt_of_the_restart_shape_is_refused(world):
    held = SimpleNamespace(**{**vars(world), 'folder': world.folder / forms.RETRY_FOLDER})
    result = retry(world, review(world), FailingStart(held))
    assert (result.state, result.stage) == ('held', Step.BASELINE_START)
    second = world.folder / forms.RETRY_FOLDER
    line = qualification.THIRD_REVIEW.format(
        digest=world.candidate.sha256, started=sha256((second / 'started.json').read_bytes()).hexdigest(),
        result=sha256((second / 'result.json').read_bytes()).hexdigest(), mend='3' * 40, contract=forms.CONTRACT)
    store = post.Store(world.origin.runtime)
    message = store.prepare('answer', 'pike', 'worker', line + '\n')
    store.write(post.Message(**{**message.__dict__, 'at': NOW - timedelta(hours=1)}))
    third = Transport(SimpleNamespace(**{**vars(world), 'folder': world.folder / forms.THIRD_FOLDER}))
    with pytest.raises(qualification.RetryRefused) as refused:
        retry(world, message.id, third, attempt=3, contains=lambda mend, commit: True)
    assert str(refused.value) == qualification.RESTART_NO_THIRD and not refused.value.spent
    assert third.opened == 0 and not (world.folder / forms.THIRD_FOLDER).exists()
    with pytest.raises(qualification.RetryRefused, match='spent'):
        retry(world, review(world), SubmittingRetry(world))  # and the one retry is not given again


def test_the_service_never_takes_the_restart_retry(world):
    result = qualification.run_pending(world.origin, clock=lambda: world.now)
    assert result.state == 'held' and not (world.folder / forms.RETRY_FOLDER).exists()
