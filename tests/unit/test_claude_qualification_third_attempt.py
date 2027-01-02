"""A Claude Code release check's one reviewed third attempt, on fakes: no program, pool, network or live run.

The first attempt holds at its zero-input baseline launch, and its reviewed retry holds at the candidate's resume after
its one baseline input, as 2.1.333's did. The third attempt is then taken on a fresh review naming the retry's own
files and a new mend, as the operator's command takes it with --attempt 3.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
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

from .test_claude_qualification import EVIDENCE_STATE, Transport
from .test_claude_qualification_retry import (MEND, NOW, RUNNING, RetryTransport, first_unchanged, review,  # noqa: F401
                                              world)

THIRD_MEND = '3' * 40
RETRY_RUNNING = '6' * 40  # the code the reviewed retry ran: older than THIRD_MEND, which RUNNING contains


class ResumeHold(RetryTransport):
    """The retry as 2.1.333's went: past its baseline input, then held at the candidate's resume."""

    def measure(self, ticket):
        if ticket.step == forms.Step.CANDIDATE_RESUME:
            raise qualification.Stop(qualification.CANDIDATE_COMPOSER_UNPROVED)
        yield from super().measure(ticket)


class ThirdTransport(Transport):
    """The third attempt's own transport: its tickets are in retry-3, and its claim is on disk before it opens."""

    def __init__(self, world, **options):
        super().__init__(SimpleNamespace(**{**vars(world), 'folder': world.folder / forms.THIRD_FOLDER}), **options)

    def open(self, candidate, executable):
        assert (self.world.folder / 'started.json').exists(), 'the third attempt is consumed before anything opens'
        return super().open(candidate, executable)


def take(world, message, transport, *, attempt=2, mend=MEND, **options):
    # Three distinct commits, in order: the reviewed retry ran RETRY_RUNNING, the third mend descends from it, and the
    # code that runs the third attempt (RUNNING) contains that mend. Each attempt runs its own code, and only those
    # directed edges hold.
    current = RUNNING if attempt == 3 else RETRY_RUNNING
    options.setdefault('now', lambda: NOW)
    options.setdefault('running', lambda: current)
    options.setdefault('contains', lambda found, commit: (found, commit) == (mend, current))
    if attempt == 3:  # the third mend descends strictly from the code the reviewed retry ran
        options.setdefault('descends', lambda previous, found: (previous, found) == (RETRY_RUNNING, mend))
    return qualification.retry(world.origin, world.candidate.sha256, message, attempt=attempt, transport=transport.open,
                               sweep=lambda: world.sweep, clock=lambda: world.now, **options)


@pytest.fixture
def held(world):
    result = take(world, review(world), ResumeHold(world))
    assert (result.state, result.stage, result.details[0]) == ('held', forms.Step.CANDIDATE_RESUME,
                                                                qualification.CANDIDATE_COMPOSER_UNPROVED)
    second = world.folder / forms.RETRY_FOLDER
    names = sorted(path.name for path in second.iterdir() if path.name[:2].isdigit())
    # Three reservation tickets, and the one reserved input's receipt beside its ticket (never read as a ticket).
    assert [name for name in names if len(name) == 7] == ['00.json', '01.json', '02.json']
    assert [name for name in names if len(name) != 7] == [qualification.input_receipt_name(1)]
    world.second = {path.name: path.read_bytes() for path in second.iterdir() if path.is_file()}
    return world


def third_line(world, *, mend=THIRD_MEND, started=None, result=None, form=None):
    return (form or qualification.THIRD_REVIEW).format(
        digest=world.candidate.sha256, started=started or sha256(world.second['started.json']).hexdigest(),
        result=result or sha256(world.second['result.json']).hexdigest(), mend=mend, contract=forms.CONTRACT)


def third_review(world, *, at=NOW - timedelta(hours=1), **line):
    store = post.Store(world.origin.runtime)
    message = store.prepare('answer', 'pike', 'worker', third_line(world, **line) + '\n')
    store.write(post.Message(**{**message.__dict__, 'at': at}))
    return message.id


def second_unchanged(world):
    second = world.folder / forms.RETRY_FOLDER
    return all((second / name).read_bytes() == raw for name, raw in world.second.items())


def third(world, message=None, transport=None, **options):
    return take(world, message or third_review(world), transport or ThirdTransport(world), attempt=3, mend=THIRD_MEND,
                **options)


def rewrite(path, raw):
    path.chmod(0o600)
    path.write_bytes(raw)
    path.chmod(0o400)


# ---- the path -----------------------------------------------------------------------------------------------------

def test_one_reviewed_third_attempt_runs_in_its_own_folder_and_keeps_both_earlier_attempts(held):
    world = held
    transport = ThirdTransport(world)
    result = third(world, transport=transport)
    assert result.state == EVIDENCE_STATE and (transport.opened, transport.closed) == (1, 1)
    runtime, digest = world.origin.runtime, world.candidate.sha256
    assert qualification.saved_result(runtime, digest, attempt=3) == result
    admission = forms.read(runtime, digest, result.admission, attempt=3)
    assert admission is not None and forms.resolve(runtime, digest, result.admission) == admission
    assert forms.read(runtime, digest, result.admission, attempt=2) is None
    assert qualification.saved_result(runtime, digest, attempt=2).state == 'held'
    assert first_unchanged(world) and second_unchanged(world)
    claim = json.loads((world.folder / forms.THIRD_FOLDER / 'started.json').read_bytes())
    assert claim['retry']['attempt'] == 3 and claim['retry']['mend'] == THIRD_MEND and claim['retry']['running'] == RUNNING
    assert claim['retry']['second'] == dict(started=sha256(world.second['started.json']).hexdigest(),
                                            result=sha256(world.second['result.json']).hexdigest())
    assert claim['candidate'] == json.loads(world.first['started.json'])['candidate']
    alarms, notices = release.status(world.origin)
    assert alarms == []
    assert any('reviewed retry held at candidate resume; tried a third time' in line for line in notices)
    assert any('reviewed third attempt qualified as evidence' in line for line in notices)


def test_the_third_attempt_is_spent_once_and_offers_no_fourth(held):
    world = held
    message = third_review(world)
    third(world, message)
    again = ThirdTransport(world)
    for taken in (message, third_review(world)):
        with pytest.raises(qualification.RetryRefused, match='third attempt was spent') as refused:
            third(world, taken, again)
        assert refused.value.spent
    assert again.opened == 0


def test_a_held_third_attempt_posts_its_own_holds_and_keeps_every_attempt(held):
    world = held

    class Held(ThirdTransport):
        def measure(self, ticket):
            if ticket.step == forms.Step.CANDIDATE_RESUME:
                raise qualification.Stop(qualification.CANDIDATE_COMPOSER_UNPROVED)
            yield from super().measure(ticket)

    result = third(world, transport=Held(world))
    assert (result.state, result.stage) == ('held', forms.Step.CANDIDATE_RESUME)
    folder = world.folder / forms.THIRD_FOLDER
    assert (folder / 'holds-posted').exists()
    bodies = [message.body for message in post.Store(world.origin.runtime).all() if message.sender == post.SHIP]
    assert any(body.startswith('The reviewed third attempt of the staged release qualification stopped')
               for body in bodies)
    assert first_unchanged(world) and second_unchanged(world)
    alarms, _ = release.status(world.origin)
    assert alarms == ['claude release qualification reviewed third attempt held at candidate resume']


def test_the_attempt_2_invocation_is_unchanged_and_stays_spent(held):
    world = held
    with pytest.raises(qualification.RetryRefused, match=qualification.RETRY_SPENT) as refused:
        qualification.retry(world.origin, world.candidate.sha256, review(world), transport=RetryTransport(world).open,
                            sweep=lambda: world.sweep, clock=lambda: world.now, now=lambda: NOW,
                            running=lambda: RUNNING, contains=lambda mend, commit: True)
    assert refused.value.spent and not (world.folder / forms.THIRD_FOLDER).exists()


def test_only_attempts_2_and_3_are_offered(held):
    # A fourth attempt is offered for one measured history alone (test_claude_qualification_fourth_attempt): not this
    # one; and nothing beyond it.
    with pytest.raises(qualification.RetryRefused, match=qualification.FOURTH_NONE):
        take(held, third_review(held), ThirdTransport(held), attempt=4)
    with pytest.raises(qualification.RetryRefused, match='attempt 2, attempt 3 or the one measured fourth attempt'):
        take(held, third_review(held), ThirdTransport(held), attempt=5)


# ---- what approves it ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('change, words', [
    (dict(form=qualification.RETRY_REVIEW), 'not exactly one approval'),  # attempt 2's line, for attempt 3
    ('first', 'not exactly one approval'),  # attempt 3's line naming the first attempt's files
    (dict(started='0' * 64), 'not exactly one approval'),
    (dict(result='0' * 64), 'not exactly one approval'),
    (dict(mend=MEND), 'does not contain the reviewed mend'),  # the retry's old mend
    (dict(at=NOW - timedelta(hours=24, minutes=1)), 'last 24 hours'),
    (dict(at=NOW + timedelta(minutes=1)), 'last 24 hours'),
])
def test_only_a_fresh_review_of_exactly_this_third_attempt_approves_it(held, change, words):
    world = held
    if change == 'first':
        change = dict(started=sha256(world.first['started.json']).hexdigest(),
                      result=sha256(world.first['result.json']).hexdigest())
    with pytest.raises(qualification.RetryRefused, match=words) as refused:
        third(world, third_review(world, **change))
    assert not refused.value.spent and not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()


def test_a_review_from_another_seat_approves_nothing(held):
    world = held
    store = post.Store(world.origin.runtime)
    message = store.prepare('answer', 'worker', 'pike', third_line(world) + '\n')
    store.write(post.Message(**{**message.__dict__, 'at': NOW - timedelta(hours=1)}))
    with pytest.raises(qualification.RetryRefused, match="captain's own message"):
        third(world, message.id)


# ---- what it stands on --------------------------------------------------------------------------------------------

def test_no_third_attempt_without_a_reviewed_retry(world):
    with pytest.raises(qualification.RetryRefused, match='reviewed retry cannot be read whole'):
        take(world, review(world), ThirdTransport(world), attempt=3)


@pytest.mark.parametrize('tamper', ['passed', 'four-tickets', 'two-tickets', 'candidate-input', 'second-baseline-input',
                                    'other-baseline', 'not-attempt-2', 'admission'])
def test_only_a_held_retry_of_one_baseline_input_and_no_candidate_input_is_tried_again(held, tamper):
    world = held
    second = world.folder / forms.RETRY_FOLDER
    started, result = (json.loads(world.second[name]) for name in ('started.json', 'result.json'))
    tickets = {name: json.loads(world.second[name]) for name in ('00.json', '01.json', '02.json')}
    if tamper == 'passed':
        result['state'] = 'qualified as evidence'
    elif tamper == 'admission':
        result['admission'] = 'a' * 64
    elif tamper == 'four-tickets':
        (second / '03.json').write_bytes(world.second['02.json'])
        (second / '03.json').chmod(0o400)
    elif tamper == 'two-tickets':
        (second / '02.json').unlink()
    elif tamper == 'candidate-input':
        tickets['02.json']['candidate_inputs'] = 1
    elif tamper == 'second-baseline-input':
        tickets['02.json']['baseline_inputs'] = 1
    elif tamper == 'other-baseline':
        tickets['01.json']['baseline'] = 'b' * 64
    elif tamper == 'not-attempt-2':
        started['retry']['attempt'] = 3
    for name, value in (('started.json', started), ('result.json', result), *tickets.items()):
        if (second / name).exists() and forms.canonical(value) != world.second[name]:
            rewrite(second / name, forms.canonical(value))
    # A review naming the files as they now stand: the files themselves refuse.
    current = {name: (second / name).read_bytes() for name in ('started.json', 'result.json')}
    message = third_review(world, started=sha256(current['started.json']).hexdigest(),
                           result=sha256(current['result.json']).hexdigest())
    with pytest.raises(qualification.RetryRefused, match='reviewed retry') as refused:
        third(world, message)
    assert not refused.value.spent and not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()


def test_a_retry_changed_after_its_review_takes_nothing(held):
    world = held
    message = third_review(world)
    second = world.folder / forms.RETRY_FOLDER
    result = json.loads(world.second['result.json'])
    rewrite(second / 'result.json', forms.canonical(dict(result, details=[*result['details'], 'edited'])))
    with pytest.raises(qualification.RetryRefused, match='not exactly one approval'):
        third(world, message)
    assert not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()


# ---- decided again under the lock -----------------------------------------------------------------------------------

def under_lock(world, monkeypatch, change):
    """CHANGE happens between the review's checks and the lock, as another hand might make it."""
    real = qualification._retry_locked

    def locked(*args, **kwargs):
        change()
        return real(*args, **kwargs)

    monkeypatch.setattr(qualification, '_retry_locked', locked)


def test_a_retry_changed_before_the_lock_takes_nothing(held, monkeypatch):
    world = held
    second = world.folder / forms.RETRY_FOLDER
    result = json.loads(world.second['result.json'])
    under_lock(world, monkeypatch, lambda: rewrite(second / 'result.json', forms.canonical(
        dict(result, details=[*result['details'], 'edited']))))
    with pytest.raises(qualification.RetryRefused, match='reviewed retry changed since its review'):
        third(world)
    assert not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()


def test_running_code_that_changes_before_the_lock_takes_nothing(held):
    world = held
    commits = iter([RUNNING, '4' * 40])
    with pytest.raises(qualification.RetryRefused, match='no longer the reviewed mend'):
        third(world, running=lambda: next(commits))
    assert not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()


def test_a_pending_release_or_pin_that_changes_before_the_lock_takes_nothing(held, monkeypatch):
    world = held
    real = release.staged_candidate
    calls = []

    def staged(runtime):  # the same digest, staged again under another signed manifest
        calls.append(runtime)
        found = real(runtime)
        return found if len(calls) == 1 else replace(found, manifest_sha256='f' * 64)

    monkeypatch.setattr(release, 'staged_candidate', staged)
    with pytest.raises(qualification.RetryRefused, match='changed since its review'):
        third(world)
    assert len(calls) >= 2 and not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()


def test_an_overlapping_entry_takes_nothing_and_never_says_a_consumed_attempt_is_unspent(held):
    world = held
    parent = world.folder.parent
    fd = os.open(parent / 'attempt.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        result = third(world)
        assert (result.state, result.details) == ('deferred', ('qualification already running',))
        assert not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()
    finally:
        os.close(fd)


def test_the_service_never_takes_a_third_attempt(held):
    import inspect
    from quarterdeck import service
    assert 'attempt=3' not in inspect.getsource(service) and 'retry(' not in inspect.getsource(qualification.Schedule)


def test_a_baseline_pin_that_changes_before_the_lock_takes_nothing(held, monkeypatch):
    world = held
    pins = world.origin.program_pins
    under_lock(world, monkeypatch, lambda: pins.__setitem__(forms.PROGRAM, replace(pins[forms.PROGRAM], sha256='e' * 64)))
    with pytest.raises(qualification.RetryRefused, match='baseline pin changed since its review'):
        third(world)
    assert not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()


# ---- the operator's command ---------------------------------------------------------------------------------------

def test_the_command_takes_the_third_attempt_only_when_it_is_named(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timezone
    from quarterdeck import cli
    from quarterdeck.harness import claude_qualification_seat as collector
    from tests.unit.test_claude_qualification_retry_cli import setup as cli_setup
    from tests.integration.test_claude_qualification_retry_installed import approve

    world, origin, transport = cli_setup.__wrapped__(tmp_path, monkeypatch)
    digest = world.candidate.sha256

    def verb(*words):
        code = cli.main(['--ship', str(origin.folder), 'release-qualify-claude-retry', digest, *words])
        return code, capsys.readouterr().out.strip()

    transport.kind = ResumeHold
    monkeypatch.setattr(qualification, '_running_commit', lambda ship: RETRY_RUNNING)  # the code the retry runs
    code, said = verb('--review', approve(world, origin, MEND))
    assert code == 1 and said.startswith('the reviewed retry held at candidate resume'), said
    # One stubbed ancestry test serves both checks of the third attempt, over three distinct commits in order: the
    # reviewed retry ran RETRY_RUNNING (recorded in its started.json), the third mend descends from it, and the code
    # that runs now (RUNNING) contains the third mend. Exactly these two directed edges hold.
    monkeypatch.setattr(qualification, '_running_commit', lambda ship: RUNNING)
    ancestry = {(RETRY_RUNNING, THIRD_MEND), (THIRD_MEND, RUNNING)}
    monkeypatch.setattr(qualification, '_contains', lambda ship: lambda ancestor, descendant:
                        (ancestor, descendant) in ancestry)
    monkeypatch.setattr(collector, 'open_collector',
                        lambda ship, candidate, executable, attempt=1: ThirdTransport(world).open(candidate, executable)
                        if attempt == 3 else pytest.fail('only attempt 3 opens now'))
    second = world.folder / forms.RETRY_FOLDER
    line = qualification.THIRD_REVIEW.format(digest=digest,
                                             started=sha256((second / 'started.json').read_bytes()).hexdigest(),
                                             result=sha256((second / 'result.json').read_bytes()).hexdigest(),
                                             mend=THIRD_MEND, contract=forms.CONTRACT)
    store = post.Store(origin.runtime)
    message = store.prepare('answer', 'pike', 'worker', line + '\n')
    store.write(post.Message(**{**message.__dict__, 'at': datetime.now(timezone.utc) - timedelta(minutes=5)}))
    code, said = verb('--review', message.id)  # without --attempt 3, the retry it names is spent
    assert code == 2 and said.endswith('the retry is already claimed, and both attempts are kept'), said
    code, said = verb('--review', message.id, '--attempt', '3')
    assert code == 0 and said.startswith('the reviewed third attempt ended qualified as evidence'), said
    code, said = verb('--review', message.id, '--attempt', '3')
    assert code == 2 and said.endswith('the third attempt is already claimed, and every earlier attempt is kept'), said
    # A fourth attempt is offered for one measured history alone: named here, it is refused and nothing is claimed.
    code, said = verb('--review', message.id, '--attempt', '4')
    assert code == 2 and said.endswith('nothing was claimed or launched'), said
    assert not (world.folder / forms.FOURTH_FOLDER).exists()
    with pytest.raises(SystemExit):  # and nothing beyond it, even by name
        verb('--review', message.id, '--attempt', '5')



@pytest.mark.parametrize('when', ['start', 'lock'])
@pytest.mark.parametrize('relation', ['equal', 'older', 'unrelated', 'uncertain'])
def test_a_third_mend_must_descend_strictly_from_the_retrys_running_code(request, held, when, relation):
    """Generated relations of the third mend to the commit the reviewed retry recorded as running: only a strict
    descendant passes, at the start and again under the claim lock. Nothing is claimed otherwise."""
    world = held
    calls = []

    def descends(previous, found):
        calls.append((previous, found))
        if when == 'lock' and len(calls) == 1:
            return (previous, found) == (RETRY_RUNNING, THIRD_MEND)  # the start passes; the lock sees it change
        if relation == 'uncertain':
            raise OSError('history cannot be read')
        return False  # older or unrelated: not a descendant
    if relation == 'equal':
        mend_equal = RETRY_RUNNING  # a mend equal to the retry's running code never descends strictly from it
        with pytest.raises(qualification.RetryRefused, match=qualification.MEND_NOT_NEWER):
            take(world, third_review(world, mend=mend_equal), ThirdTransport(world), attempt=3, mend=mend_equal,
                 contains=lambda found, commit: True, descends=lambda previous, found: True)
    else:
        with pytest.raises(qualification.RetryRefused, match=qualification.MEND_NOT_NEWER):
            third(world, descends=descends)
        assert calls and calls[0] == (RETRY_RUNNING, THIRD_MEND)
    assert not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()
