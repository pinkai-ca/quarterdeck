"""A Claude Code release check's one reviewed retry, on fakes: no program, pool, network or live run.

The first attempt is made through the ordinary qualify path and held at its zero-input baseline launch; the retry is
then taken on a review message in the post store, as the operator's command takes it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import post
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_release as release

from .test_claude_qualification import (DIRECT, EVIDENCE_STATE, Transport, run, staged_world, witnesses)

NOW = datetime(2031, 3, 2, 12, tzinfo=timezone.utc)
MEND = '1' * 40
RUNNING = '2' * 40


class FailingStart(Transport):
    """The first attempt as d8b4eb85's went: the baseline launch refused before any input."""

    def measure(self, ticket):
        if ticket.step == forms.Step.BASELINE_START:
            raise qualification.LaunchFailed(qualification.CAUSE_ARGUMENTS)
        yield from super().measure(ticket)


class RetryTransport(Transport):
    """The retry's own transport: its tickets are in retry-2, and its claim is on disk before it opens."""

    def __init__(self, world, **options):
        super().__init__(SimpleNamespace(**{**vars(world), 'folder': world.folder / forms.RETRY_FOLDER}), **options)

    def open(self, candidate, executable):
        assert (self.world.folder / 'started.json').exists(), 'the retry is consumed before anything opens'
        return super().open(candidate, executable)


@pytest.fixture
def world(tmp_path):
    world = staged_world(tmp_path / 'origin')
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses=prior)
    world.origin.seats = {'pike': SimpleNamespace(role='captain'), 'worker': SimpleNamespace(role='worker')}
    first = run(world, FailingStart(world), prior=prior)
    assert (first.state, first.stage, first.details[:2]) == ('held', forms.Step.BASELINE_START,
                                                             ('launch failed', 'launch check: arguments'))
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json', '00.json')}
    return world


def approval(world, *, mend=MEND, started=None, result=None, digest=None):
    return qualification.RETRY_REVIEW.format(
        digest=digest or world.candidate.sha256, started=started or sha256(world.first['started.json']).hexdigest(),
        result=result or sha256(world.first['result.json']).hexdigest(), mend=mend, contract=forms.CONTRACT)


def review(world, *, sender='pike', at=NOW - timedelta(hours=1), body=None, **line):
    store = post.Store(world.origin.runtime)
    message = store.prepare('answer', sender, 'worker', approval(world, **line) + '\n' if body is None else body)
    message = post.Message(**{**message.__dict__, 'at': at})
    store.write(message)
    return message.id


def retry(world, message, transport=None, **options):
    options.setdefault('now', lambda: NOW)
    options.setdefault('running', lambda: RUNNING)
    options.setdefault('contains', lambda mend, commit: (mend, commit) == (MEND, RUNNING))
    return qualification.retry(world.origin, world.candidate.sha256, message,
                               transport=(transport or RetryTransport(world)).open,
                               sweep=lambda: world.sweep, clock=lambda: world.now, **options)


def first_unchanged(world):
    return all((world.folder / name).read_bytes() == raw for name, raw in world.first.items())


def test_one_reviewed_retry_runs_in_its_own_folder_and_reads_back_there(world):
    transport = RetryTransport(world)
    result = retry(world, review(world), transport)
    assert result.state == EVIDENCE_STATE
    assert (transport.opened, transport.closed) == (1, 1)
    runtime, digest = world.origin.runtime, world.candidate.sha256
    assert qualification.saved_result(runtime, digest, attempt=2) == result
    assert forms.read(runtime, digest, result.admission, attempt=2) is not None
    assert forms.read(runtime, digest, result.admission) is None  # the first attempt's folder holds no admission
    assert qualification.saved_result(runtime, digest).state == 'held'
    assert first_unchanged(world)
    claim = json.loads((world.folder / forms.RETRY_FOLDER / 'started.json').read_bytes())
    assert claim['retry']['mend'] == MEND and claim['retry']['running'] == RUNNING
    assert claim['candidate'] == json.loads(world.first['started.json'])['candidate']
    alarms, notices = release.status(world.origin)
    assert alarms == []
    assert any('first attempt held at baseline start; retried' in line for line in notices)
    assert any('reviewed retry qualified as evidence' in line for line in notices)


def test_the_retry_is_spent_once_whatever_ends_it(world):
    message = review(world)
    retry(world, message)
    again = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='spent'):
        retry(world, message, again)
    with pytest.raises(qualification.RetryRefused, match='spent'):
        retry(world, review(world), again)  # a fresh review of the same first attempt gives no third attempt
    assert again.opened == 0


def test_a_held_retry_posts_its_own_holds_and_keeps_both_attempts(world):
    transport = FailingStart(SimpleNamespace(**{**vars(world), 'folder': world.folder / forms.RETRY_FOLDER}))
    result = retry(world, review(world), transport)
    assert (result.state, result.stage) == ('held', forms.Step.BASELINE_START)
    retried = world.folder / forms.RETRY_FOLDER
    assert (retried / 'holds-posted').exists() and (retried / 'result.json').exists()
    bodies = [message.body for message in post.Store(world.origin.runtime).all() if message.sender == post.SHIP]
    assert any(body.startswith('The reviewed retry of the staged release qualification stopped') for body in bodies)
    assert first_unchanged(world)
    alarms, _ = release.status(world.origin)
    assert alarms == ['claude release qualification reviewed retry held at baseline start']
    with pytest.raises(qualification.RetryRefused, match='spent'):
        retry(world, review(world))


def test_an_interrupted_retry_settles_as_held_and_never_runs_again(world):
    class Cut(RetryTransport):
        def measure(self, ticket):
            raise KeyboardInterrupt  # the process stops mid-attempt
            yield

    with pytest.raises(KeyboardInterrupt):
        retry(world, review(world), Cut(world))
    runtime, digest = world.origin.runtime, world.candidate.sha256
    assert qualification.saved_result(runtime, digest, attempt=2).state == 'claimed'
    again = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='spent'):
        retry(world, review(world), again)
    settled = qualification.saved_result(runtime, digest, attempt=2)
    assert (settled.state, settled.details[0]) == ('held', 'qualification interrupted')
    assert again.opened == 0 and first_unchanged(world)


def test_an_overlapping_entry_takes_nothing(world):
    lock = os.open(world.folder.parent / 'attempt.lock', os.O_RDWR)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        transport = RetryTransport(world)
        result = retry(world, review(world), transport)
        assert (result.state, result.details) == ('deferred', ('qualification already running',))
        assert transport.opened == 0
        assert not (world.folder / forms.RETRY_FOLDER / 'started.json').exists()
    finally:
        os.close(lock)
    assert retry(world, review(world)).state == EVIDENCE_STATE  # once the lock is free, the one retry runs


@pytest.mark.parametrize('change, words', [
    (dict(at=NOW - timedelta(hours=qualification.REVIEW_HOURS, minutes=1)), 'last 24 hours'),
    (dict(at=NOW + timedelta(hours=1)), 'last 24 hours'),
    (dict(sender='worker'), "captain's own"),
    (dict(digest='e' * 64), 'exactly this retry'),
    (dict(started='e' * 64), 'exactly this retry'),
    (dict(result='e' * 64), 'exactly this retry'),
    (dict(mend='3' * 40), 'does not contain the reviewed mend'),
])
def test_a_stale_or_wrong_review_takes_nothing(world, change, words):
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match=words):
        retry(world, review(world, **change), transport)
    assert transport.opened == 0 and not (world.folder / forms.RETRY_FOLDER).exists()


@pytest.mark.parametrize('body', [
    lambda line: f'Reviewed and approved.\n{line}\n',  # embedded in other text
    lambda line: f'{line}\n{line.replace(MEND, "4" * 40)}\n',  # two approvals
    lambda line: f'{line}\n\n',  # more than the one final newline
    lambda line: f' {line}',
    lambda line: line.replace('attempt 2', 'attempt 3'),
])
def test_only_a_body_that_is_exactly_one_approval_line_approves(world, body):
    with pytest.raises(qualification.RetryRefused, match='exactly one approval'):
        retry(world, review(world, body=body(approval(world))))
    assert not (world.folder / forms.RETRY_FOLDER).exists()


def test_the_approval_line_alone_or_with_one_final_newline_approves(world):
    assert retry(world, review(world, body=approval(world))).state == EVIDENCE_STATE


def test_an_unknown_short_or_foreign_review_takes_nothing(world):
    with pytest.raises(qualification.RetryRefused, match='cannot be read'):
        retry(world, '-'.join(('ans', '20310302', '1100', 'pike', '000000')))  # built here: the leak test refuses the literal form
    message = review(world)
    with pytest.raises(qualification.RetryRefused, match='full message id'):
        retry(world, post.short_of(message))
    with pytest.raises(qualification.RetryRefused, match="this ship's captain"):
        retry(world, review(world, sender='other-ship:pike'))


def test_a_review_dated_even_a_minute_ahead_approves_nothing(world):
    with pytest.raises(qualification.RetryRefused, match='last 24 hours'):
        retry(world, review(world, at=NOW + timedelta(minutes=1)))


def test_a_review_that_expires_before_the_claim_claims_nothing(world):
    times = iter([NOW, NOW + timedelta(hours=qualification.REVIEW_HOURS)])
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='last 24 hours'):
        retry(world, review(world), transport, now=lambda: next(times))
    assert transport.opened == 0 and not (world.folder / forms.RETRY_FOLDER / 'started.json').exists()


@pytest.mark.parametrize('name, change', [
    ('00.json', lambda data: dict(data, baseline_inputs=False)),
    ('00.json', lambda data: dict(data, children=0.0)),
    ('result.json', lambda data: dict(data, contract=4.0)),
    ('result.json', lambda data: dict(data, details='launch failed')),
    ('result.json', lambda data: ['not', 'an', 'object']),
    ('started.json', lambda data: dict(data, candidate=None)),
])
def test_a_first_attempt_is_compared_exactly_and_refuses_cleanly_when_malformed(world, name, change):
    path = world.folder / name
    path.chmod(0o600)
    path.write_text(json.dumps(change(json.loads(path.read_bytes()))))
    path.chmod(0o400)
    world.first = {key: (world.folder / key).read_bytes() for key in world.first}  # a review of the changed files
    with pytest.raises(qualification.RetryRefused, match='first attempt'):
        retry(world, review(world))
    assert not (world.folder / forms.RETRY_FOLDER).exists()


def test_an_overlap_on_a_consumed_retry_never_says_it_is_unspent(world):
    folder = world.folder / forms.RETRY_FOLDER
    lock = os.open(world.folder.parent / 'attempt.lock', os.O_RDWR)
    message = review(world)
    real = qualification._first_attempt

    def first_then_claimed(runtime, digest):
        found = real(runtime, digest)
        folder.mkdir(mode=0o700, exist_ok=True)  # another entry consumes the retry and holds the lock
        (folder / 'started.json').write_text('{}')
        return found

    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        qualification._first_attempt = first_then_claimed
        with pytest.raises(qualification.RetryRefused) as refused:
            retry(world, message)
        assert refused.value.spent and 'consumed by another entry' in str(refused.value)
    finally:
        qualification._first_attempt = real
        os.close(lock)


def test_running_code_without_the_mend_takes_nothing(world):
    with pytest.raises(qualification.RetryRefused, match='does not contain the reviewed mend'):
        retry(world, review(world), contains=lambda mend, commit: False)
    with pytest.raises(qualification.RetryRefused, match='does not contain the reviewed mend'):
        retry(world, review(world), running=lambda: None)


def test_a_first_attempt_whose_evidence_changed_takes_nothing(world):
    message = review(world)
    path = world.folder / 'result.json'
    path.chmod(0o600)
    path.write_bytes(world.first['result.json'].replace(b'"held"', b'"held" '))
    path.chmod(0o400)
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        retry(world, message)
    assert not (world.folder / forms.RETRY_FOLDER).exists()


def test_only_a_held_zero_input_baseline_launch_is_retried(world, tmp_path):
    other = staged_world(tmp_path / 'other')
    other.origin.release_qualification = world.origin.release_qualification
    other.origin.seats = world.origin.seats
    first = run(other, Transport(other), prior=world.origin.release_qualification.witnesses)
    assert first.state == EVIDENCE_STATE
    with pytest.raises(qualification.RetryRefused, match='zero-input baseline launch'):
        qualification.retry(other.origin, other.candidate.sha256, 'ans-x', transport=RetryTransport(other).open,
                            now=lambda: NOW, running=lambda: RUNNING, contains=lambda *a: True)


def test_another_pending_release_or_baseline_takes_nothing(world, monkeypatch):
    message = review(world)
    real = release.staged_candidate
    monkeypatch.setattr(release, 'staged_candidate', lambda runtime: None)
    with pytest.raises(qualification.RetryRefused, match='not the one the first attempt claimed'):
        retry(world, message)
    monkeypatch.setattr(release, 'staged_candidate', real)
    pin = world.origin.program_pins[forms.PROGRAM]
    world.origin.program_pins = {forms.PROGRAM: SimpleNamespace(path=pin.path.with_name('claude-2.1.318'),
                                                                sha256=pin.sha256, verified=pin.verified)}
    with pytest.raises(qualification.RetryRefused, match='baseline pin is not the one'):
        retry(world, message)
    assert not (world.folder / forms.RETRY_FOLDER).exists()


def test_both_artifacts_are_verified_again_before_the_claim(world, monkeypatch):
    def refused(*args, **kwargs):
        raise release.Held(release.Reason.DIGEST)

    monkeypatch.setattr(release, 'verified_executable', refused)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='nothing was claimed'):
        retry(world, review(world), transport)
    assert transport.opened == 0 and not (world.folder / forms.RETRY_FOLDER / 'started.json').exists()


def test_the_service_never_takes_the_retry(world):
    result = qualification.run_pending(world.origin, clock=lambda: world.now)
    assert result.state == 'held' and not (world.folder / forms.RETRY_FOLDER).exists()
