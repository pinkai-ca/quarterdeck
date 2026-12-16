"""The reviewed publication end to end on the combined changes: the reviewed retry taken through its own command
(qd release-qualify-claude-retry, which records its invocation), then the reviewed entry
(qd release-publish-claude-reviewed and qd release-revert-claude-publication) through the real common core
(claude_publication), the real verifier (claude_reviewed_publication), the real admission resolution and the real
default-eligibility decision.

The world is the core's own synthetic qualification and Git ship (tests.unit.test_claude_publication), with a first
officer declared. What is stood in is only what a seat's process or the program supplies: the session this process
runs in (post_sender's own reading, tested there), the running commit and its mend, the sweep timer and the
disposable seat's transport, as the retry command's own tests stand them in."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os

import pytest

from quarterdeck import cli, post, post_sender, retry_caller, ship as ships
from quarterdeck.harness import claude_admission as forms, claude_publication as publication
from quarterdeck.harness import claude_default_eligibility as policy
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_seat as collector
from quarterdeck.harness import claude_reviewed_publication as reviewed
from tests.integration.test_claude_qualification_retry_installed import approve, declare
from tests.unit.test_claude_qualification import DIRECT, run, staged_world, witnesses
from tests.unit.test_claude_qualification_retry import FailingStart, RetryTransport
from tests.unit.test_claude_qualification_third_attempt import RETRY_RUNNING, THIRD_MEND, ResumeHold, ThirdTransport

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
MEND = '1' * 40
RUNNING = '2' * 40
OFFICER = 'una'


def qd(world, capsys, *argv):
    code = cli.main(['--ship', str(world.origin.folder), *argv])
    captured = capsys.readouterr()
    return code, captured.out.strip(), captured.err.strip()


def runs_in(world, monkeypatch, seat):
    """This process in that seat's session of the world's ship, as post_sender reads it; None for an operator shell."""
    session = None if seat is None else post_sender.SeatSession(world.origin.folder, seat, '%9', 4242)
    monkeypatch.setattr(post_sender, 'seat_session', lambda ship, **_: session)
    if seat is None:
        monkeypatch.delenv('QD_SEAT', raising=False)
    else:
        monkeypatch.setenv('QD_SEAT', seat)


def third_review(world, mend=THIRD_MEND):
    second = forms.location(world.origin.runtime, world.digest, 2)
    line = qualification.THIRD_REVIEW.format(
        digest=world.digest, started=sha256((second / 'started.json').read_bytes()).hexdigest(),
        result=sha256((second / 'result.json').read_bytes()).hexdigest(), mend=mend, contract=forms.CONTRACT)
    store = post.Store(world.origin.runtime)
    message = store.prepare('answer', 'pike', 'worker', line + '\n')
    store.write(post.Message(**{**message.__dict__, 'at': datetime.now(timezone.utc) - timedelta(minutes=5)}))
    return message.id


@pytest.fixture(params=[2, 3])
def world(request, tmp_path, monkeypatch, capsys):
    return prepare(tmp_path, monkeypatch, capsys, request.param)


def prepare(tmp_path, monkeypatch, capsys, attempt, *, first_wave=False):
    world = staged_world(tmp_path / 'origin')
    conf = tmp_path / 'conf'
    conf.mkdir(mode=0o700)
    names = forms.BY_NAME.keys() - DIRECT
    receipts = witnesses(world, names - forms.EXCLUSIONS.keys() if first_wave else names)
    origin = world.origin = declare(world, conf, receipts)
    text = origin.file.read_text()
    for key, value in {'harness': 'claude', 'session': 'crew', 'pool': ['subscription'], 'role': 'first-officer'}.items():
        text = ships.edit(text, f'seats.{OFFICER}', key, value)
    origin.file.write_text(text)
    origin = world.origin = ships.load(origin.folder)
    ships._git(origin.folder, 'init', '-q')
    ships._git(origin.folder, 'config', 'user.name', 'Builder')
    ships._git(origin.folder, 'config', 'user.email', 'builder@example.invalid')
    ships.commit(origin.folder, ['ship.toml'], 'Initial declaration')
    world.before = origin.file.read_bytes()
    world.parent = publication._head(origin)
    world.digest = world.candidate.sha256
    assert run(world, FailingStart(world), prior=receipts).state == 'held'
    for name in [name for name in os.environ if name.startswith('QD_')]:
        monkeypatch.delenv(name)
    # With a third attempt to come, the reviewed retry runs its own earlier code (RETRY_RUNNING); otherwise RUNNING.
    monkeypatch.setattr(qualification, '_running_commit', lambda ship: RETRY_RUNNING if attempt == 3 else RUNNING)
    monkeypatch.setattr(qualification, '_contains', lambda ship: lambda mend, commit: mend == MEND)
    monkeypatch.setattr(qualification, 'observe_sweep', lambda timer, clock: qualification.Sweep(False, None))
    transports = {2: RetryTransport if attempt == 2 else ResumeHold, 3: ThirdTransport}
    monkeypatch.setattr(collector, 'open_collector', lambda ship, candidate, executable, attempt=1:
                        transports[attempt](world).open(candidate, executable))
    runs_in(world, monkeypatch, OFFICER)
    world.review = approve(world, origin, MEND)
    code, said, err = qd(world, capsys, 'release-qualify-claude-retry', world.digest, '--review', world.review)
    if attempt == 3:
        assert code == 1 and said.startswith('the reviewed retry held'), (said, err)
        # One stubbed ancestry test serves both checks of the third attempt, over three distinct commits in order:
        # the reviewed retry ran RETRY_RUNNING (recorded in its started.json), the third mend descends from it, and
        # the code that runs now (RUNNING) contains the third mend. Exactly these two directed edges hold.
        monkeypatch.setattr(qualification, '_running_commit', lambda ship: RUNNING)
        ancestry = {(RETRY_RUNNING, THIRD_MEND), (THIRD_MEND, RUNNING)}
        monkeypatch.setattr(qualification, '_contains', lambda ship: lambda ancestor, descendant:
                            (ancestor, descendant) in ancestry)
        world.review = third_review(world)
        code, said, err = qd(world, capsys, 'release-qualify-claude-retry', world.digest, '--review', world.review,
                             '--attempt', '3')
    assert code == 0 and 'ended qualified as evidence' in said, (said, err)
    world.attempt = attempt
    world.identity = qualification.saved_result(origin.runtime, world.digest, attempt=attempt).admission
    world.target = forms.location(origin.runtime, world.digest, attempt)
    world.record = origin.runtime / 'program-releases' / 'claude' / 'publication' / world.digest
    world.old_posts = {message.id for message in post.Store(origin.runtime).for_seat('desk')}
    return world


def publish(world, capsys, **changes):
    fields = dict(digest=world.digest, admission=world.identity, attempt=str(world.attempt), review=world.review,
                  **changes)
    return qd(world, capsys, 'release-publish-claude-reviewed', fields['digest'], '--admission', fields['admission'],
              '--attempt', fields['attempt'], '--review', fields['review'])


def revert(world, capsys, commit):
    return qd(world, capsys, 'release-revert-claude-publication', commit)


def acts(world):
    path = world.origin.runtime / 'program-releases' / 'claude' / retry_caller.PUBLICATIONS
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def desk(world):
    return [message.body for message in post.Store(world.origin.runtime).for_seat('desk')
            if message.sender == post.SHIP and message.id not in world.old_posts]


def unconsumed(world):
    assert not (world.record / 'claim.json').exists() and not (world.record / 'published.json').exists()
    assert world.origin.file.read_bytes() == world.before and publication._head(world.origin) == world.parent


def test_the_hashes_the_verifier_returns_are_the_cores_own(world):
    """The verifier hashes the attempt's bytes; the core hashes their canonical form: the files are written canonical."""
    verified = reviewed.verify_locked(world.origin, world.digest, world.identity, attempt=world.attempt,
                                      review=world.review)
    canonical = tuple(sha256(forms.canonical(qualification._saved_metadata(world.target / name))).hexdigest()
                      for name in ('started.json', 'result.json'))
    assert verified == canonical


def test_the_first_officer_publishes_once_and_reverts_once_through_the_whole_route(world, capsys):
    code, said, err = publish(world, capsys)
    assert code == 0 and said.startswith('published: Claude '), (said, err)
    asked, outcome = acts(world)
    assert (asked['act'], asked['verb'], asked['caller'], outcome['state'], outcome['exit']) == (
        'asked', 'publish', OFFICER, 'published', 0)
    commit = outcome['result_commit']
    assert publication._isolated(world.origin, world.parent, commit)
    pin = ships.load(world.origin.folder).program_pins['claude']
    assert (pin.sha256, pin.admission_sha256) == (world.digest, world.identity)
    assert publication.published_for(world.origin, world.digest, world.identity, world.review)
    assert desk(world) == [said.removeprefix('published: ').removesuffix(f' ({commit})')]
    code, said, _ = publish(world, capsys)
    assert code == 2 and 'already been consumed' in said, 'used once'
    code, said, err = revert(world, capsys, commit)
    assert code == 0 and said.startswith('reverted: '), (said, err)
    assert world.origin.file.read_bytes() == world.before
    code, said, _ = revert(world, capsys, commit)
    assert code == 2 and said.startswith('refused: '), 'reverted once'
    assert [entry['state'] for entry in acts(world) if entry['act'] == 'outcome'] == [
        'published', 'refused', 'reverted', 'refused']


def test_a_trial_only_result_holds_without_consumption_and_publishes_once_eligible(tmp_path, monkeypatch, capsys):
    world = prepare(tmp_path, monkeypatch, capsys, 2, first_wave=True)
    decision = policy.decide(forms.resolve(world.origin.runtime, world.digest, world.identity))
    assert not decision.eligible, 'the real decision: trial only'
    code, said, _ = publish(world, capsys)
    assert code == 3 and said.startswith('held: ') and 'eligibility is pending' in said, said
    unconsumed(world)
    real = policy.decide  # the one stand-in: the policy's own later verdict, as a full receipt would give it
    monkeypatch.setattr(policy, 'decide', lambda admission: replace(real(admission), eligible=True))
    code, said, err = publish(world, capsys)
    assert code == 0 and said.startswith('published: '), (said, err)


def rewrite_record(world, change):
    path = world.origin.runtime / 'program-releases' / 'claude' / retry_caller.JOURNAL
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text(''.join(json.dumps(change(row)) + '\n' for row in rows))


def test_an_age_the_invocation_cannot_bound_holds_through_the_core_without_consumption(world, capsys):
    late = (datetime.now(timezone.utc) + timedelta(hours=qualification.REVIEW_HOURS + 1)).isoformat()
    rewrite_record(world, lambda row: {**row, 'at': late} if row['act'] == 'outcome' else row)
    code, said, _ = publish(world, capsys)
    assert code == 3 and said.startswith('held: '), said
    unconsumed(world)


def test_a_missing_invocation_is_refused_through_the_core_without_consumption(world, capsys):
    rewrite_record(world, lambda row: {**row, 'review': 'synthetic-other-review'})
    code, said, _ = publish(world, capsys)
    assert code == 2 and said.startswith('refused: '), said
    unconsumed(world)


def test_an_invocation_without_its_outcome_holds_through_the_core(world, capsys):
    rewrite_record(world, lambda row: {**row, 'pid': -1} if row['act'] == 'outcome' else row)
    code, said, _ = publish(world, capsys)
    assert code == 3 and said.startswith('held: '), said
    unconsumed(world)


def test_another_seat_is_refused_before_the_core_and_the_record(world, capsys, monkeypatch):
    runs_in(world, monkeypatch, 'desk')
    code, said, err = publish(world, capsys)
    assert code == 2 and said == '' and retry_caller.REFUSED in err
    assert acts(world) == []
    unconsumed(world)


def test_an_operator_shell_publishes_too(world, capsys, monkeypatch):
    runs_in(world, monkeypatch, None)
    code, said, _ = publish(world, capsys)
    assert code == 0 and said.startswith('published: ')
    assert [entry['caller'] for entry in acts(world)] == ['operator', 'operator']


def test_an_outcome_that_cannot_be_recorded_keeps_the_cores_answer_and_shows_on_the_status_line(world, capsys,
                                                                                               monkeypatch):
    real = retry_caller.record

    def record(ship, program, entry, *, journal=retry_caller.JOURNAL):
        if entry.get('act') == 'outcome':
            raise ships.ShipError('the publication caller record cannot be written (OSError); nothing was taken')
        return real(ship, program, entry, journal=journal)
    monkeypatch.setattr(retry_caller, 'record', record)
    code, said, err = publish(world, capsys)
    assert code == 0 and said.startswith('published: '), (said, err)
    assert retry_caller.UNRECORDED_WARNING in err and 'nothing was taken' not in err + said
    assert (world.record / 'published.json').exists(), 'the act itself was taken'
    monkeypatch.setattr(retry_caller, '_ended', lambda entry: True)
    assert retry_caller.unrecorded(world.origin, 'claude') == [retry_caller.UNRECORDED]


def test_the_daily_route_stays_held_without_its_verifier_and_consumes_nothing(world):
    outcome = publication.publish_daily(world.origin, world.digest, world.identity)
    assert outcome.state in ('held', 'refused') and outcome.state != 'published', outcome
    unconsumed(world)
