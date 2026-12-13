"""Synthetic qualification and Git ship with the actual decision, admission lookup and counted journal.

Only the separate reviewed command and the future daily callback and verifier are simulated.
"""

from dataclasses import asdict, replace
from hashlib import sha256
import json
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import harness, post, release_chain, release_discovery, ship as ships
from quarterdeck.harness import claude_admission as forms, claude_publication as publication
from quarterdeck.harness import claude_default_eligibility as policy
from quarterdeck.harness import claude_qualification as qualification, claude_release as releases
from tests.integration.test_claude_qualification_retry_installed import declare
from tests.unit import test_claude_qualification as fixtures, test_release_chain as daily
from tests.unit.test_claude_qualification import DIRECT, run, staged_world, witnesses
from tests.unit.test_claude_qualification_restart_retry import RestartFails, SubmittingRetry
from tests.unit.test_claude_qualification_retry import FailingStart, retry, review
from tests.unit.test_claude_qualification_third_attempt import ResumeHold, rewrite, take, third, third_review


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


class Refused(Exception):
    pass


def prepare(tmp_path, monkeypatch, attempt=2, *, restart=False, first_wave=False, entry=None):
    world = staged_world(tmp_path / 'origin')
    conf = tmp_path / 'conf'
    conf.mkdir(mode=0o700)
    names = forms.BY_NAME.keys() - DIRECT
    receipts = witnesses(world, names - forms.EXCLUSIONS.keys() if first_wave else names)
    origin = world.origin = declare(world, conf, receipts)
    ships._git(origin.folder, 'init', '-q')
    ships._git(origin.folder, 'config', 'user.name', 'Builder')
    ships._git(origin.folder, 'config', 'user.email', 'builder@example.invalid')
    ships.commit(origin.folder, ['ship.toml'], 'Initial declaration')
    world.before = origin.file.read_bytes()
    world.parent = publication._head(origin)
    world.digest = world.candidate.sha256
    world.review = None
    if entry is not None:
        assert attempt == 1
        result = counted_result(world, entry, receipts, first_wave=first_wave)
    elif attempt == 1:
        result = run(world, prior=receipts)
    else:
        first = run(world, RestartFails(world) if restart else FailingStart(world), prior=receipts)
        assert first.state == 'held'
        world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json')}
        world.review = review(world)
        if attempt == 2:
            result = retry(world, world.review, SubmittingRetry(world) if restart else None)
        else:
            assert take(world, world.review, ResumeHold(world)).state == 'held'
            second = forms.location(origin.runtime, world.digest, 2)
            world.second = {name: (second / name).read_bytes() for name in world.first}
            world.review = third_review(world)
            result = third(world, world.review)
    assert result.state == forms.EVIDENCE_ONLY, result
    world.attempt = attempt
    world.identity = result.admission
    world.target = forms.location(origin.runtime, world.digest, attempt)
    world.source = origin.runtime / 'program-releases' / 'claude'
    world.record = world.source / 'publication' / world.digest
    world.old_posts = {msg.id for msg in post.Store(origin.runtime).for_seat("desk")}
    world.checked = []

    def verify_locked(ship, digest, admission_digest, *, attempt, review):
        with release_discovery.poll_lock(world.source / 'poll.lock') as discovery, \
                release_discovery.poll_lock(world.source / 'qualifications' / 'attempt.lock') as qualification_lock:
            world.checked.append((ship.folder, digest, admission_digest, attempt, review, discovery, qualification_lock))
        return tuple(sha256((world.target / name).read_bytes()).hexdigest() for name in ('started.json', 'result.json'))

    world.verifier = SimpleNamespace(verify_locked=verify_locked, Refused=Refused)
    monkeypatch.setattr(harness, 'claude_reviewed_publication', world.verifier, raising=False)
    return world


def publish(world, **changes):
    args = dict(digest=world.digest, admission_digest=world.identity, attempt=world.attempt, review=world.review)
    return publication.publish_reviewed(world.origin, **{**args, **changes})


def messages(world):
    return [msg.body for msg in post.Store(world.origin.runtime).for_seat('desk')
            if msg.sender == post.SHIP and msg.id not in world.old_posts]


@pytest.mark.parametrize('attempt', [2, 3])
def test_reviewed_publication_and_revert(tmp_path, monkeypatch, attempt):
    world = prepare(tmp_path, monkeypatch, attempt)
    origin = world.origin
    outcome = publish(world)
    assert outcome.state == 'published', outcome
    assert world.checked == [(origin.folder, world.digest, world.identity, attempt, world.review, False, False)]
    assert policy.decide(forms.resolve(origin.runtime, world.digest, world.identity)).eligible
    assert publication._isolated(origin, world.parent, outcome.commit)
    loaded = ships.load(origin.folder)
    pin = loaded.program_pins['claude']
    assert (pin.verified().read_bytes(), pin.sha256, pin.admission_sha256) == (world.body, world.digest, world.identity)
    assert messages(world) == [outcome.message] and '\n' not in outcome.message
    assert publication.status(loaded) == outcome
    assert publication.published_for(loaded, world.digest, world.identity, world.review)
    assert not publication.published_for(loaded, world.digest, world.identity, 'other')
    assert publish(world).state == 'refused'
    assert publication.status(loaded) == outcome
    reverted = publication.revert(loaded, outcome.commit)
    assert reverted.state == 'reverted', reverted
    assert publication._isolated(origin, outcome.commit, reverted.commit)
    assert origin.file.read_bytes() == world.before and ships.load(origin.folder).program_pins['claude'] == world.pin
    assert not publication.published_for(origin, world.digest, world.identity, world.review)
    assert set(messages(world)) == {outcome.message, reverted.message}
    assert publication.revert(loaded, outcome.commit).state == publish(world).state == 'refused'
    assert publication._head(origin) == reverted.commit


def held(world, outcome):
    assert outcome.state in ('held', 'refused'), outcome
    assert outcome.message in releases.status(world.origin)[0]
    assert messages(world) == [outcome.message]
    assert not (world.record / 'claim.json').exists()
    assert publication._head(world.origin) == world.parent


@pytest.mark.parametrize('attempt', [1, 2, 3])
def test_first_wave_alone_never_consumes_the_result(tmp_path, monkeypatch, attempt):
    world = prepare(tmp_path, monkeypatch, attempt, first_wave=True)
    args = world.origin, world.digest, world.identity
    decision = policy.decide(forms.resolve(world.origin.runtime, world.digest, world.identity))
    assert decision.first_wave and not decision.eligible and decision.blocking == ('reactive-compact',)
    files = [world.target / name for name in ('started.json', 'result.json', 'admission.json')]
    before = [path.read_bytes() for path in files]
    outcome = publication.publish_daily(*args) if attempt == 1 else publish(world)
    held(world, outcome)
    assert outcome.state == 'held' and 'default eligibility is pending' in outcome.message
    assert not world.checked and world.origin.file.read_bytes() == world.before
    assert [path.read_bytes() for path in files] == before


def test_identical_holds_notify_once_per_candidate(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch, 1, first_wave=True)
    origin = world.origin
    first = publication.publish_daily(origin, world.digest, world.identity)
    assert first.state == 'held' and 'default eligibility is pending' in first.message
    assert publication.publish_daily(origin, world.digest, world.identity) == first
    held(world, first)

    # Stage and qualify another release on the same ship, retaining the first evidence and desk store.
    monkeypatch.setattr(fixtures, 'CANDIDATE_VERSION', '2.1.1000')
    world.body += b' next'
    digest = sha256(world.body).hexdigest()
    candidate = replace(world.candidate, version=fixtures.CANDIDATE_VERSION, sha256=digest, size=len(world.body))
    world.candidate = candidate
    world.staged = origin.folder / candidate.path
    world.staged.parent.mkdir(mode=0o700)
    world.staged.write_bytes(world.body)
    world.staged.chmod(0o500)
    world.staged.parent.chmod(0o500)
    with releases._directory(origin.runtime) as root, releases._state_folder(root) as source:
        releases._write_state(source, releases.State(result='staged', version=candidate.version,
                                                       pending=candidate.receipt()))
    world.folder = forms.location(origin.runtime, digest)
    receipts = witnesses(world, forms.BY_NAME.keys() - DIRECT - forms.EXCLUSIONS.keys())
    world.origin = declare(world, tmp_path / 'conf', receipts)
    ships.commit(origin.folder, ['ship.toml'], 'Next release witnesses')
    parent = publication._head(origin)
    second = run(world, prior=receipts)
    assert second.state == forms.EVIDENCE_ONLY and second.admission != world.identity and digest != world.digest
    for _ in range(2):
        assert publication.publish_daily(world.origin, digest, second.admission) == first
    for binary, identity in ((world.digest, world.identity), (digest, second.admission)):
        assert forms.resolve(origin.runtime, binary, identity) is not None
        assert not (world.record.parent / binary / 'claim.json').exists()
        assert binary not in first.message and identity not in first.message
    assert publication._head(origin) == parent
    assert messages(world) == [first.message, first.message]


def test_failed_reverts_notify_once_per_commit(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    origin = world.origin
    origin.file.write_bytes(world.before + b'\n')
    ships.commit(origin.folder, ['ship.toml'], 'Another declaration with the same pin')
    other = publication._head(origin)
    assert world.parent != other
    first = publication.revert(origin, world.parent)
    assert first.state == 'held' and 'no matching publication commit' in first.message
    assert publication.revert(origin, world.parent) == first
    assert messages(world) == [first.message]
    for _ in range(2):
        assert publication.revert(origin, other) == first
    assert other not in first.message and world.parent not in first.message
    assert publication._head(origin) == other
    assert messages(world) == [first.message, first.message]


def test_hold_notice_recovers_after_lost_acknowledgement(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch, first_wave=True)
    write = post.Store.write

    def lost(store, message):
        write(store, message)
        raise OSError()

    with monkeypatch.context() as patch:
        patch.setattr(post.Store, 'write', lost)
        pending = publish(world)
    assert pending.state == 'held' and publication.status(world.origin) == pending
    assert pending.message.endswith(' Desk notice unconfirmed.')
    notices = messages(world)
    confirmed = publish(world)
    assert pending.message == confirmed.message + ' Desk notice unconfirmed.'
    assert messages(world) == notices
    held(world, confirmed)


def test_busy_publication_store_still_reports(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    with publication._locked(world.origin):
        result = publish(world)
    assert result.state == 'held' and 'busy or unavailable' in result.message
    assert messages(world) == [result.message]
    assert not (world.record / 'claim.json').exists()


def test_pending_then_eligible(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    witness = next((world.source / 'witnesses').glob('*.json'))
    missing = witness.with_suffix('.missing')
    witness.rename(missing)
    outcome = publish(world)
    held(world, outcome)
    assert outcome.state == 'held' and not world.checked
    assert publish(world) == outcome and messages(world) == [outcome.message]
    missing.rename(witness)
    success = publish(world)
    assert success.state == 'published'
    alarms, notices = releases.status(ships.load(world.origin.folder))
    assert outcome.message not in alarms and success.message in notices
    assert not any(forms.EVIDENCE_ONLY in notice for notice in notices)


@pytest.mark.parametrize('field', ['digest', 'admission_digest', 'review', 'attempt'])
def test_request_must_match_the_completed_attempt(tmp_path, monkeypatch, field):
    world = prepare(tmp_path, monkeypatch)
    result = publish(world, **{field: 3 if field == 'attempt' else 'a' * 64})
    held(world, result)
    if field != 'attempt':
        assert result.state == 'refused'
    assert not world.checked
    assert publish(world).state == 'published'


@pytest.mark.parametrize('number, name', [(1, 'started.json'), (1, 'result.json'), (2, 'started.json'), (2, 'result.json')])
def test_third_checks_every_prior_hash(tmp_path, monkeypatch, number, name):
    world = prepare(tmp_path, monkeypatch, 3)
    path = forms.location(world.origin.runtime, world.digest, number) / name
    data = json.loads(path.read_bytes())
    if name == 'result.json':
        data['details'].append('another detail')
    elif number == 1:
        data['ship'] = 'another'
    else:
        data['retry']['mend'] = 'c' * 40
    rewrite(path, forms.canonical(data))
    assert forms.resolve(world.origin.runtime, world.digest, world.identity) is not None
    held(world, publish(world))
    assert not world.checked


@pytest.mark.parametrize('problem', ['staged', 'pin', 'result', 'admission', 'witness', 'dirty', 'candidate'])
def test_no_claim_on_changed_or_short_evidence(tmp_path, monkeypatch, problem):
    world = prepare(tmp_path, monkeypatch)
    ship = world.origin
    if problem == 'staged':
        rewrite(world.staged, b'x' * len(world.body))
        world.staged.chmod(0o500)
    elif problem == 'pin':
        pin = ship.runtime / 'programs' / ('claude-' + world.candidate.version)
        pin.write_bytes(b'unrelated')
        pin.chmod(0o500)
    elif problem == 'result':
        (world.target / 'result.json').unlink()
        assert qualification.saved_result(ship.runtime, world.digest, attempt=2).admission == world.identity
    elif problem == 'admission':
        (world.target / 'admission.json').unlink()
    elif problem == 'witness':
        for path in (world.source / 'witnesses').glob('*.json'):
            path.unlink()
    elif problem == 'dirty':
        ship.file.write_bytes(world.before + b'\n')
    else:
        ships.set_values(ship, [('programs.claude.candidate', 'path', 'runtime/programs/other'),
                                ('programs.claude.candidate', 'sha256', 'd' * 64)])
        world.parent = publication._head(ship)
    before = ship.file.read_bytes()
    held(world, publish(world))
    assert ship.file.read_bytes() == before


@pytest.mark.parametrize('problem', ['refused', 'uncertain', 'hash', 'changed'])
def test_review_verifier_failure(tmp_path, monkeypatch, problem):
    world = prepare(tmp_path, monkeypatch)
    real = world.verifier.verify_locked

    def verify(*args, **kwargs):
        if problem == 'refused':
            raise Refused()
        if problem == 'uncertain':
            raise ValueError()
        if problem == 'hash':
            return 'd' * 64, 'e' * 64
        hashes = real(*args, **kwargs)
        (world.target / 'result.json').unlink()
        return hashes

    world.verifier.verify_locked = verify
    outcome = publish(world)
    held(world, outcome)
    assert outcome.state == ('refused' if problem == 'refused' else 'held')


def receipt_bytes(world, record, identity):
    hashes = [sha256((world.folder / name).read_bytes()).hexdigest() for name in ('started.json', 'result.json')]
    return forms.canonical(dict(ship=world.origin.name, program=record.program, look=record.look_at,
                                counted=record.spend['counted'], chain=record.identity, attempt=1,
                                digest=world.digest, admission=identity, hashes=hashes))


def counted_result(world, entry, receipts, *, first_wave=False):
    """Only the test callback supplies a passed outcome, after its own new first attempt."""
    ship = world.origin
    route = replace(daily.ROUTE, program='claude')
    candidate = release_chain.Artifact(world.candidate.version, world.digest)
    baseline = release_chain.Artifact(releases._active_version(world.pin), world.pin.sha256)
    calls = daily.Calls(rehearsal=daily.evidence(candidate=dict(asdict(candidate), verified=True),
                                                baseline=dict(asdict(baseline), verified=True)))
    results = []

    def qualify(bound, day):
        record = release_chain.read(ship.runtime, 'claude', world.digest)
        spend = record.spend['counted']
        assert bound == candidate and record.stage == release_chain.COUNTING
        assert (spend['entry'], spend['day'], spend['claim']) == (entry, day, record.owner['token'])
        assert not (world.folder / 'started.json').exists()
        result = run(world, prior=receipts)
        results.append(result)
        assert result.state == forms.EVIDENCE_ONLY
        admission = forms.resolve(ship.runtime, world.digest, result.admission)
        decision = policy.decide(admission)
        assert decision.first_wave is first_wave and decision.eligible is (not first_wave)
        world.receipt = world.folder / 'daily-receipt.json'
        if entry == 'daily':
            with world.receipt.open('xb') as stream:
                stream.write(receipt_bytes(world, record, result.admission))
        return 'passed'

    calls.qualify = qualify
    for expected in (release_chain.REHEARSED, release_chain.COUNTED):
        step = daily.step(ship.runtime, calls, route=route, candidate=candidate, baseline=baseline, entry=entry)
        assert step.action == expected
    assert len(results) == 1
    return results[0]


def test_daily_requires_a_counted_result(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch, 1)
    held(world, publication.publish_daily(world.origin, world.digest, world.identity))


def daily_verifier(world, monkeypatch):
    """Test double for the receipt verifier alone. Read the real journal, including the generated token."""
    record = release_chain.read(world.origin.runtime, 'claude', world.digest)
    calls = []

    def verify_locked(ship, digest, admission_digest, *, claim):
        with release_discovery.poll_lock(world.source / 'poll.lock') as discovery, \
                release_discovery.poll_lock(world.source / 'qualifications' / 'attempt.lock') as qualification_lock:
            calls.append((ship.folder, digest, admission_digest, claim, discovery, qualification_lock))
        current = release_chain.read(ship.runtime, 'claude', digest)
        raw = world.receipt.read_bytes()
        if current.spend['counted']['claim'] != claim or raw != receipt_bytes(world, current, admission_digest):
            raise ValueError('receipt mismatch')
        return tuple(json.loads(raw)['hashes'])

    verifier = SimpleNamespace(verify_locked=verify_locked)
    monkeypatch.setattr(harness, 'claude_daily_publication', verifier, raising=False)
    return record, verifier, calls


def test_new_first_attempt_with_exact_daily_receipt_can_retire_only_its_trial(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch, 1, entry='daily')
    args = world.origin, world.digest, world.identity
    record, _, calls = daily_verifier(world, monkeypatch)
    result = publication.publish_daily(*args)
    assert result.state == 'published', result
    assert not world.checked
    token = record.spend['counted']['claim']
    assert calls == [(world.origin.folder, world.digest, world.identity, token, False, False)]
    assert json.loads((world.record / 'claim.json').read_bytes())['daily_claim'] == token
    assert publication.published_for(*args, None)
    assert not publication.published_for(*args, 'different')
    assert publication.publish_daily(*args).state == 'refused'
    assert publication.revert(world.origin, result.commit).state == 'reverted'
    assert not publication.published_for(*args, None)


@pytest.mark.parametrize('problem', ['legacy', 'manual', 'missing entry', 'missing claim', 'bad claim',
                                     'no verifier', 'no receipt', 'wrong receipt', 'other claim', 'other result',
                                     'changed token'])
def test_short_or_wrong_daily_evidence_does_not_consume(tmp_path, monkeypatch, problem):
    world = prepare(tmp_path, monkeypatch, 1, entry='manual' if problem == 'manual' else 'daily')
    record, verifier, calls = daily_verifier(world, monkeypatch)
    counted = record.spend['counted']
    journal = release_chain.folder(world.origin.runtime, 'claude') / f'{world.digest}.json'

    def change_journal():
        data = json.loads(journal.read_bytes())
        data['spend']['counted'] = counted
        journal.write_bytes(release_chain.canonical(data))

    if problem == 'legacy':
        del counted['claim'], counted['entry']
        change_journal()
    elif problem == 'manual':
        assert counted['entry'] == 'manual'
    elif problem == 'missing entry':
        del counted['entry']
        change_journal()
    elif problem == 'missing claim':
        del counted['claim']
        change_journal()
    elif problem == 'bad claim':
        counted['claim'] = 'bad'
        change_journal()
    elif problem == 'no verifier':
        monkeypatch.delattr(harness, 'claude_daily_publication')
        monkeypatch.setitem(sys.modules, 'quarterdeck.harness.claude_daily_publication', None)
    elif problem == 'no receipt':
        world.receipt.unlink()
    elif problem == 'wrong receipt':
        receipt = json.loads(world.receipt.read_bytes())
        receipt['admission'] = 'e' * 64
        world.receipt.write_bytes(forms.canonical(receipt))
    else:
        real = verifier.verify_locked

        def verify(*args, **kwargs):
            started, result = real(*args, **kwargs)
            if problem == 'changed token':
                counted['claim'] = 'c' * 32
                change_journal()
            if problem == 'other claim':
                started = 'e' * 64
            if problem == 'other result':
                result = 'f' * 64
            return started, result

        verifier.verify_locked = verify
    outcome = publication.publish_daily(world.origin, world.digest, world.identity)
    held(world, outcome)
    assert outcome.state == 'held'
    assert len(calls) == int(problem in ('no receipt', 'wrong receipt', 'changed token', 'other claim', 'other result'))


def test_a_missing_review_cannot_turn_a_reviewed_claim_into_daily_retirement(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    assert publish(world).state == 'published'
    args = world.origin, world.digest, world.identity
    assert not publication.published_for(*args, None)
    path = world.record / 'claim.json'
    claim = json.loads(path.read_bytes())
    claim['request']['review'] = None
    rewrite(path, forms.canonical(claim))
    assert not publication.published_for(*args, None)


class Interrupted(BaseException):
    """Stop without giving the operation a chance to handle a normal exception."""


@pytest.mark.parametrize('point', ['claim', 'edit', 'commit'])
def test_interruption_settles_backwards_once(tmp_path, monkeypatch, point):
    world = prepare(tmp_path, monkeypatch)
    real = ships.set_values

    def interrupted(ship, edits):
        if point == 'commit':
            real(ship, edits)
        elif point == 'edit':
            ships._write_atomically(ship.file, ships._edited(ship, edits)[0])
        raise Interrupted()

    with monkeypatch.context() as patch:
        patch.setattr(ships, 'set_values', interrupted)
        with pytest.raises(Interrupted):
            publish(world)
    assert publication.status(world.origin).state == 'held'
    settled = publish(world)
    assert settled.state == 'held' and 'previous declaration was verified' in settled.message
    assert world.origin.file.read_bytes() == world.before and publication._clean(world.origin)
    assert messages(world) == [settled.message]
    head = publication._head(world.origin)
    assert publish(world).state == 'refused' and publication._head(world.origin) == head


def test_wrong_effective_pin_restores_and_alerts(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(publication.program_rollout, 'selected_pin', lambda *args: world.pin)
    result = publish(world)
    assert result.state == 'held' and 'previous declaration was verified' in result.message
    assert messages(world) == [result.message] and result.message in releases.status(world.origin)[0]
    assert world.origin.file.read_bytes() == world.before
    assert publish(world).state == 'refused'


def test_conflicting_edit_is_preserved_on_revert(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    outcome = publish(world)
    assert outcome.state == 'published'
    origin = world.origin
    origin.file.write_bytes(origin.file.read_bytes() + b'\n')
    before = origin.file.read_bytes()
    result = publication.revert(origin, outcome.commit)
    assert result.state == 'held' and result.message in messages(world)
    assert before == origin.file.read_bytes() and publication._head(origin) == outcome.commit
    assert publication.revert(origin, outcome.commit[:8]).state == 'refused'


def test_interrupted_revert_reads_back_the_existing_restoration(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    published = publish(world)
    real = publication._save

    def interrupt(folder, name, value):
        if name == 'reverted.json':
            raise Interrupted()
        real(folder, name, value)

    with monkeypatch.context() as patch:
        patch.setattr(publication, '_save', interrupt)
        with pytest.raises(Interrupted):
            publication.revert(world.origin, published.commit)
    restored = publication._head(world.origin)
    assert world.origin.file.read_bytes() == world.before
    outcome = publication.revert(world.origin, published.commit)
    assert (outcome.state, outcome.commit) == ('reverted', restored)
    assert set(messages(world)) == {published.message, outcome.message}


@pytest.mark.parametrize('rollback', [False, True])
def test_notice_retry_after_lost_acknowledgement(tmp_path, monkeypatch, rollback):
    world = prepare(tmp_path, monkeypatch)
    original = publish(world) if rollback else None

    def issue():
        return publication.revert(world.origin, original.commit) if rollback else publish(world)

    real = publication._announce

    def lost(*args):
        real(*args)
        raise OSError()

    with monkeypatch.context() as patch:
        patch.setattr(publication, '_announce', lost)
        pending = issue()
    assert pending.state == 'held' and pending.message in releases.status(world.origin)[0]
    head = publication._head(world.origin)
    notices = messages(world)
    settled = issue()
    assert settled.state == ('reverted' if rollback else 'published')
    assert settled.commit == head and messages(world) == notices and notices.count(settled.message) == 1
    assert issue().state == 'refused'


def test_lock_contention_is_visible_and_leaves_evidence_unused(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    with release_discovery.poll_lock(world.source / 'poll.lock') as acquired:
        assert acquired
        held(world, publish(world))
    assert publish(world).state == 'published'


def test_reviewed_restart_retry_also_qualifies(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch, restart=True)
    assert publish(world).state == 'published'


def test_another_complete_attempt_is_ambiguous(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    rewrite(world.folder / 'result.json', (world.target / 'result.json').read_bytes())
    (world.folder / 'admission.json').write_bytes((world.target / 'admission.json').read_bytes())
    (world.folder / 'admission.json').chmod(0o400)
    assert forms.resolve(world.origin.runtime, world.digest, world.identity) is None
    held(world, publish(world))


def test_evidence_can_change_during_the_final_check(tmp_path, monkeypatch):
    world = prepare(tmp_path, monkeypatch)
    real = world.verifier.verify_locked

    def replaced(*args, **kwargs):
        verified = real(*args, **kwargs)
        rewrite(world.staged, b'x' * len(world.body))
        world.staged.chmod(0o500)
        return verified

    world.verifier.verify_locked = replaced
    held(world, publish(world))
    assert world.origin.file.read_bytes() == world.before
