"""A Claude Code release check's one reviewed third attempt after a first attempt held at its same-version restart and
its reviewed retry held at evidence, on fakes: no program, pool, network or live run.

The first attempt reserves every stage to the restart and holds at the restart's launch; the reviewed retry reaches
every stage, its six inputs submitted, and holds at evidence. The third attempt is taken on a captain's message of the
restart shape's own approval line, naming both attempts' files and the retry's inventory, by the declared first
officer alone, once, in its own folder.
"""
from __future__ import annotations

from datetime import timedelta
from hashlib import sha256
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import post, post_sender, retry_caller
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_reviewed_publication as reviewed

from .test_claude_qualification import EVIDENCE_STATE, Transport
from .test_claude_qualification_restart_retry import INPUTS, SubmittingRetry, numbered, world  # noqa: F401
from .test_claude_qualification_retry import MEND, NOW, RUNNING, first_unchanged, review

Step = forms.Step
THIRD_MEND = '3' * 40
RETRY_RUNNING = '6' * 40  # the code the reviewed retry ran: older than THIRD_MEND, which RUNNING contains
OFFICER = SimpleNamespace(seat='una', how='the first officer in its own seat')
REAL_ADMIT = retry_caller.admit


class EvidenceHold(SubmittingRetry):
    """The retry as it went: every stage reached and every input submitted, one case's evidence never observed."""

    def measure(self, ticket):
        for proof in super().measure(ticket):
            if proof.observation.name != 'operator-program':
                yield proof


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
def officer(monkeypatch):
    """This test's caller is the declared first officer in its own seat, as retry_caller.admit proves one; each
    caller test sets its own."""
    asked = []

    def admitted(ship):
        asked.append(ship.name)
        return OFFICER

    monkeypatch.setattr(retry_caller, 'admit', admitted)
    return asked


@pytest.fixture
def pair(world, officer):
    result = take(world, review(world), EvidenceHold(world))
    assert (result.state, result.stage, result.admission) == ('held', 'evidence', None)
    second = world.folder / forms.RETRY_FOLDER
    names = numbered(second)
    assert [name for name in names if len(name) == 7] == [f'{index:02d}.json' for index in range(10)]
    assert [name for name in names if len(name) != 7] == [f'{index}.input.json' for index in INPUTS]
    world.second = {path.name: path.read_bytes() for path in second.iterdir() if path.is_file()}
    world.origin.seats['una'] = SimpleNamespace(role='first-officer')
    return world


def hashes(raws):
    return sha256(raws['started.json']).hexdigest(), sha256(raws['result.json']).hexdigest()


def third_line(world, *, mend=THIRD_MEND, files=None, first=None, second=None):
    first_started, first_result = first or hashes(world.first)
    started, result = second or hashes(world.second)
    return qualification.RESTART_THIRD_REVIEW.format(
        digest=world.candidate.sha256, first_started=first_started, first_result=first_result, started=started,
        result=result, files=files or qualification.inventory(world.folder / forms.RETRY_FOLDER), mend=mend,
        contract=forms.CONTRACT)


def third_review(world, *, at=NOW - timedelta(hours=1), body=None, **line):
    store = post.Store(world.origin.runtime)
    message = store.prepare('answer', 'pike', 'worker', (third_line(world, **line) if body is None else body) + '\n')
    store.write(post.Message(**{**message.__dict__, 'at': at}))
    return message.id


def third(world, message=None, transport=None, **options):
    return take(world, message or third_review(world), transport or ThirdTransport(world), attempt=3, mend=THIRD_MEND,
                **options)


def second_unchanged(world):
    second = world.folder / forms.RETRY_FOLDER
    return all((second / name).read_bytes() == raw for name, raw in world.second.items())


def refused(world, words, **options):
    transport = options.pop('transport', None) or ThirdTransport(world)
    with pytest.raises(qualification.RetryRefused) as caught:
        third(world, transport=transport, **options)
    assert str(caught.value).startswith(words) and not caught.value.spent, str(caught.value)
    assert transport.opened == 0 and not (world.folder / forms.THIRD_FOLDER / 'started.json').exists()
    assert first_unchanged(world) and second_unchanged(world)


def rewrite(path, raw):
    path.chmod(0o600)
    path.write_bytes(raw)
    path.chmod(0o400)


# ---- the path -----------------------------------------------------------------------------------------------------

def test_one_third_attempt_after_the_held_restart_runs_once_in_its_own_folder(pair):
    transport = ThirdTransport(pair)
    message = third_review(pair)
    result = third(pair, message, transport)
    assert result.state == EVIDENCE_STATE and (transport.opened, transport.closed) == (1, 1)
    runtime, digest = pair.origin.runtime, pair.candidate.sha256
    assert qualification.saved_result(runtime, digest, attempt=3) == result
    assert forms.read(runtime, digest, result.admission, attempt=3) is not None
    claim = json.loads((pair.folder / forms.THIRD_FOLDER / 'started.json').read_bytes())
    # Contract 4's claim schema, unchanged: the two earlier attempts' files, by their started and result alone.
    assert forms._retry(claim['retry'], 3)
    assert claim['retry']['first'] == dict(zip(('started', 'result'), hashes(pair.first), strict=True))
    assert claim['retry']['second'] == dict(zip(('started', 'result'), hashes(pair.second), strict=True))
    assert (claim['retry']['review'], claim['retry']['mend'], claim['retry']['running']) == (message, THIRD_MEND,
                                                                                             RUNNING)
    assert first_unchanged(pair) and second_unchanged(pair)
    # Its own ceiling, as every attempt's: eight paid turns, the child's included, and two candidate launches.
    assert (qualification.PAID_TURNS, qualification.LIMITS, qualification.CANDIDATE_LAUNCHES) == (8, (1, 5, 1), 2)
    with pytest.raises(qualification.RetryRefused, match='spent') as again:
        third(pair, third_review(pair))
    assert again.value.spent
    with pytest.raises(qualification.RetryRefused, match=qualification.FOURTH_NONE):
        take(pair, third_review(pair), ThirdTransport(pair), attempt=4)  # not the fourth attempt's one history
    with pytest.raises(qualification.RetryRefused, match='attempt 2, attempt 3 or the one measured fourth attempt'):
        take(pair, third_review(pair), ThirdTransport(pair), attempt=5)


def test_the_service_never_takes_it(pair):
    qualification.run_pending(pair.origin, clock=lambda: pair.now)
    assert not (pair.folder / forms.THIRD_FOLDER).exists()


def test_an_interrupted_third_attempt_is_spent_once_and_never_runs_again(pair):
    class Interrupted(ThirdTransport):
        def measure(self, ticket):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        third(pair, transport=Interrupted(pair))
    assert (pair.folder / forms.THIRD_FOLDER / 'started.json').exists()
    with pytest.raises(qualification.RetryRefused, match='spent') as again:
        third(pair, third_review(pair))
    assert again.value.spent


# ---- who takes it -------------------------------------------------------------------------------------------------

def test_the_first_officer_is_asked_once_by_the_retry_itself(pair, officer):
    third(pair)
    assert officer == [pair.origin.name]


def test_an_operator_shell_does_not_take_it(pair, monkeypatch):
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: retry_caller.Caller(None, 'an operator shell'))
    refused(pair, qualification.RESTART_THIRD_CALLER)


def test_another_seat_does_not_take_it(pair, monkeypatch):
    def other(ship):
        raise qualification.ShipError('worker is a worker seat')
    monkeypatch.setattr(retry_caller, 'admit', other)
    refused(pair, qualification.RESTART_THIRD_CALLER + ' (worker is a worker seat)')


def test_direct_entry_is_checked_too(pair, monkeypatch):
    """Called directly, as no command would, through the real retry_caller.admit: an operator shell is refused."""
    monkeypatch.setattr(retry_caller, 'admit', REAL_ADMIT)  # the real admit, in place of this test's fixture
    monkeypatch.delenv('QD_SEAT', raising=False)
    monkeypatch.setattr(post_sender, 'seat_session', lambda ship: None)  # an operator shell
    transport = ThirdTransport(pair)
    with pytest.raises(qualification.RetryRefused) as caught:
        take(pair, third_review(pair), transport, attempt=3, mend=THIRD_MEND)
    assert str(caught.value) == qualification.RESTART_THIRD_CALLER and transport.opened == 0


# ---- what it is approved on ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('change', ['old third form', 'retry form', 'inventory', 'first', 'second', 'stale', 'ahead',
                                    'sender'])
def test_only_a_fresh_exact_approval_of_this_pair_approves_it(pair, change):
    second = hashes(pair.second)
    bodies = {
        'old third form': qualification.THIRD_REVIEW.format(
            digest=pair.candidate.sha256, started=second[0], result=second[1], mend=THIRD_MEND,
            contract=forms.CONTRACT),
        'retry form': qualification.RETRY_REVIEW.format(
            digest=pair.candidate.sha256, started=second[0], result=second[1], mend=THIRD_MEND,
            contract=forms.CONTRACT),
        'inventory': third_line(pair, files='0' * 64),
        'first': third_line(pair, first=('0' * 64, '0' * 64)),
        'second': third_line(pair, second=(second[1], second[0])),
    }
    if change in bodies:
        message = third_review(pair, body=bodies[change])
        words = 'the review is not exactly one approval'
    elif change == 'sender':
        store = post.Store(pair.origin.runtime)
        draft = store.prepare('answer', 'worker', 'pike', third_line(pair) + '\n')
        store.write(post.Message(**{**draft.__dict__, 'at': NOW - timedelta(hours=1)}))
        message, words = draft.id, "the review is not this ship's captain's own message"
    else:
        at = NOW - timedelta(hours=qualification.REVIEW_HOURS, minutes=1) if change == 'stale' else NOW + timedelta(minutes=1)
        message, words = third_review(pair, at=at), 'the review is not from the last'
    refused(pair, words, message=message)


def test_running_code_without_the_reviewed_mend_takes_nothing(pair):
    refused(pair, 'the running code does not contain the reviewed mend', contains=lambda mend, commit: False)


@pytest.mark.parametrize('tamper', ['capture', 'added', 'link', 'usage', 'ticket', 'receipt', 'stage', 'ship',
                                    'linkage'])
def test_the_retrys_exact_files_bind_it(pair, tamper):
    """Any byte of the retry's folder moves its inventory; a record that is no longer the reviewed shape is not a
    retry of it at all; a folder that is not one of bounded regular files cannot be read whole."""
    folder = pair.folder / forms.RETRY_FOLDER
    message = third_review(pair)  # approved on the files as they were
    started = json.loads(pair.second['started.json'])
    result = json.loads(pair.second['result.json'])
    folder.chmod(0o700)
    words = 'the review is not exactly one approval'
    if tamper == 'capture':
        name = next(name for name in pair.second if not name[:2].isdigit() and name not in ('started.json',
                                                                                            'result.json'))
        rewrite(folder / name, pair.second[name] + b' ')
    elif tamper == 'added':
        (folder / 'extra.json').write_bytes(b'{}\n')
    elif tamper == 'link':
        os.symlink(folder / 'started.json', folder / 'linked.json')
        words = 'the reviewed retry cannot be read whole'
    else:
        words = qualification.RESTART_NO_THIRD
        if tamper == 'usage':
            rewrite(folder / 'result.json', forms.canonical({k: v for k, v in result.items() if k != 'usage'}))
        elif tamper == 'ticket':
            rewrite(folder / '03.json', forms.canonical(dict(json.loads(pair.second['03.json']), children=1)))
        elif tamper == 'receipt':
            rewrite(folder / '04.input.json', forms.canonical(dict(json.loads(pair.second['04.input.json']),
                                                                   input=qualification.INPUT_UNCERTAIN)))
        elif tamper == 'stage':
            rewrite(folder / 'result.json', forms.canonical(dict(result, stage=Step.CLOSE.value)))
        elif tamper == 'ship':
            rewrite(folder / 'started.json', forms.canonical(dict(started, ship='another')))
        elif tamper == 'linkage':
            rewrite(folder / 'started.json', forms.canonical(dict(started, retry=dict(
                started['retry'], first=dict(started=hashes(pair.first)[1], result=hashes(pair.first)[0])))))
    with pytest.raises(qualification.RetryRefused) as caught:
        third(pair, message)
    assert str(caught.value).startswith(words) and not caught.value.spent
    assert not (pair.folder / forms.THIRD_FOLDER / 'started.json').exists()


def test_a_restart_first_with_any_other_retry_still_has_no_third_attempt(world, monkeypatch):
    """The shape before this change: a retry held at its baseline start is no reviewed shape for a third."""
    from .test_claude_qualification_retry import FailingStart
    held = SimpleNamespace(**{**vars(world), 'folder': world.folder / forms.RETRY_FOLDER})
    take(world, review(world), FailingStart(held))
    world.second = {path.name: path.read_bytes() for path in (world.folder / forms.RETRY_FOLDER).iterdir()}
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: pytest.fail('asked who before the shape'))
    with pytest.raises(qualification.RetryRefused) as caught:
        third(world, third_review(world, files='0' * 64))
    assert str(caught.value) == qualification.RESTART_NO_THIRD


# ---- everything again under the lock ------------------------------------------------------------------------------

@pytest.mark.parametrize('what', ['retry', 'first', 'release', 'pin', 'review', 'running'])
def test_a_change_before_the_lock_takes_nothing(pair, monkeypatch, what):
    locked = qualification._retry_locked
    folder = pair.folder / forms.RETRY_FOLDER
    running = iter([RUNNING, RUNNING])

    def changed(*args, **kwargs):
        if what == 'retry':
            folder.chmod(0o700)
            (folder / 'late.json').write_bytes(b'{}\n')
        elif what == 'first':  # the same held shape, another result
            saved = json.loads(pair.first['result.json'])
            rewrite(pair.folder / 'result.json', forms.canonical(dict(saved, details=[*saved['details'], 'late'])))
        elif what == 'release':
            monkeypatch.setattr(qualification.releases, 'staged_candidate', lambda runtime: None)
        elif what == 'pin':
            monkeypatch.setattr(pair.origin, 'program_pins', {})
        elif what == 'review':  # the review stays; its freshness lapses before the claim
            kwargs['fresh'] = lambda: False
        elif what == 'running':
            nonlocal running
            running = iter(['4' * 40])
        return locked(*args, **kwargs)

    monkeypatch.setattr(qualification, '_retry_locked', changed)
    words = {'retry': 'the reviewed retry changed since its review', 'first': 'the first attempt changed',
             'release': 'the verified pending release changed',
             'pin': 'the verified pending release or the baseline pin cannot be read',
             'review': 'the review is not from the last', 'running': 'the running code does not contain'}[what]
    transport = ThirdTransport(pair)
    with pytest.raises(qualification.RetryRefused) as caught:
        third(pair, transport=transport, running=lambda: next(running, RUNNING))
    assert str(caught.value).startswith(words) and not caught.value.spent, str(caught.value)
    assert transport.opened == 0 and not (pair.folder / forms.THIRD_FOLDER / 'started.json').exists()


@pytest.mark.parametrize('when', ['preflight', 'lock', 'claim'])
def test_the_first_attempts_entry_must_be_this_ships_at_each_check(pair, monkeypatch, when):
    """The ship's name changes: before the review is read, just before the lock's checks, or at the claim itself
    once the artifacts are verified again and the sweep is read. Each takes nothing."""
    if when == 'preflight':
        monkeypatch.setattr(pair.origin, 'name', 'another')
    elif when == 'lock':
        locked = qualification._retry_locked

        def renamed(*args, **kwargs):
            monkeypatch.setattr(pair.origin, 'name', 'another')
            return locked(*args, **kwargs)
        monkeypatch.setattr(qualification, '_retry_locked', renamed)
    else:
        blocked = qualification._blocked

        def slow(*args):
            monkeypatch.setattr(pair.origin, 'name', 'another')  # the sweep read is the last step before the claim
            return blocked(*args)
        monkeypatch.setattr(qualification, '_blocked', slow)
    refused(pair, qualification.ENTRY_DIFFERS)


def test_a_review_that_expires_during_the_slow_steps_claims_nothing(pair, monkeypatch):
    """Fresh at every earlier check; the artifacts' verification and the sweep's read take long enough that it
    expires before the claim, which is checked once they are done."""
    blocked, late = qualification._blocked, []

    def slow(*args):
        late.append(True)
        return blocked(*args)

    monkeypatch.setattr(qualification, '_blocked', slow)
    expired = NOW + timedelta(hours=qualification.REVIEW_HOURS)
    refused(pair, 'the review is not from the last', now=lambda: expired if late else NOW)
    assert late == [True]  # it was the check at the claim, after the sweep was read


@pytest.mark.parametrize('change', ['duplicate', 'spacing'])
def test_the_retrys_claims_are_exact_canonical_bytes(pair, change):
    folder = pair.folder / forms.RETRY_FOLDER
    message = third_review(pair)
    raw = pair.second['started.json'].decode('ascii')
    if change == 'duplicate':  # the same fields, one of them twice: never read as the reviewed claim
        altered = raw.replace('{', '{"ship":"another",', 1)
    else:
        altered = raw.replace(':', ': ', 1)
    folder.chmod(0o700)
    rewrite(folder / 'started.json', altered.encode('ascii'))
    with pytest.raises(qualification.RetryRefused) as caught:
        third(pair, message)
    assert str(caught.value) in (qualification.RESTART_NO_THIRD, 'the reviewed retry cannot be read whole')
    assert not (pair.folder / forms.THIRD_FOLDER / 'started.json').exists()


# ---- the inventory ------------------------------------------------------------------------------------------------

def test_the_inventory_is_the_documented_recipe(pair):
    folder = pair.folder / forms.RETRY_FOLDER
    pairs = sorted([name, sha256((folder / name).read_bytes()).hexdigest()] for name in os.listdir(folder))
    by_hand = sha256((json.dumps(pairs, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')).hexdigest()
    assert qualification.inventory(folder) == by_hand
    assert any(name == 'holds.lock' or not name[:2].isdigit() for name, _ in pairs)  # every regular file is bound


def test_an_inventory_past_its_bounds_refuses(tmp_path, monkeypatch):
    (tmp_path / 'a').write_bytes(b'x' * 5)
    monkeypatch.setattr(qualification, 'INVENTORY_CHUNK', 2)  # read in parts, never whole
    monkeypatch.setattr(qualification, 'INVENTORY_FILE_BYTES', 4)
    with pytest.raises(ValueError):
        qualification.inventory(tmp_path)
    monkeypatch.setattr(qualification, 'INVENTORY_FILE_BYTES', 64)
    (tmp_path / 'z').write_bytes(b'z' * 5)
    monkeypatch.setattr(qualification, 'INVENTORY_BYTES', 9)  # each within its bound, both past the folder's
    with pytest.raises(ValueError):
        qualification.inventory(tmp_path)
    (tmp_path / 'z').unlink()
    monkeypatch.setattr(qualification, 'INVENTORY_BYTES', 64)
    chunked = qualification.inventory(tmp_path)
    monkeypatch.setattr(qualification, 'INVENTORY_CHUNK', 1024)
    assert qualification.inventory(tmp_path) == chunked  # the digest is the same however it is read
    (tmp_path / 'b').write_bytes(b'y')
    monkeypatch.setattr(qualification, 'INVENTORY_FILES', 1)
    with pytest.raises(ValueError):
        qualification.inventory(tmp_path)
    (tmp_path / 'c').mkdir()
    monkeypatch.setattr(qualification, 'INVENTORY_FILES', 64)
    with pytest.raises(ValueError):
        qualification.inventory(tmp_path)


# ---- publication reads the same chain ---------------------------------------------------------------------------

def test_publication_reads_the_same_approval_with_its_inventory_and_its_claimed_mend(pair, monkeypatch):
    message = third_review(pair)
    result = third(pair, message)
    assert result.state == EVIDENCE_STATE
    runtime, digest = pair.origin.runtime, pair.candidate.sha256
    approval, own_mend = reviewed._approved_on(pair.origin, digest, 3)
    assert own_mend and approval(THIRD_MEND) == third_line(pair)
    first, _, second, shape, files = qualification.third_chain(runtime, digest)
    claim = json.loads((pair.folder / forms.THIRD_FOLDER / 'started.json').read_bytes())
    assert (shape, claim['retry']['first'], claim['retry']['second']) == ('restart', first, second)
    assert files == qualification.inventory(pair.folder / forms.RETRY_FOLDER)
    at = NOW - timedelta(minutes=30)
    monkeypatch.setattr(reviewed, '_invocation', lambda *args: (at, at))
    started, saved = reviewed.verify_locked(pair.origin, digest, result.admission, attempt=3, review=message)
    raws = {name: (pair.folder / forms.THIRD_FOLDER / name).read_bytes() for name in ('started.json', 'result.json')}
    assert (started, saved) == hashes(raws)
    other = third_review(pair, mend='5' * 40)  # the same records, another mend than the attempt claimed
    with pytest.raises(reviewed.Refused, match='another mend'):
        reviewed.verify_locked(pair.origin, digest, result.admission, attempt=3, review=other)
    # A byte of the retry moved after the attempt: its inventory no longer the approved one.
    folder = pair.folder / forms.RETRY_FOLDER
    folder.chmod(0o700)
    (folder / 'late.json').write_bytes(b'{}\n')
    with pytest.raises(reviewed.Refused, match='not exactly one approval'):
        reviewed.verify_locked(pair.origin, digest, result.admission, attempt=3, review=message)



@pytest.mark.parametrize('when', ['start', 'lock'])
@pytest.mark.parametrize('relation', ['equal', 'older', 'unrelated', 'uncertain'])
def test_a_third_mend_must_descend_strictly_from_the_retrys_running_code(request, pair, when, relation):
    """Generated relations of the third mend to the commit the reviewed retry recorded as running: only a strict
    descendant passes, at the start and again under the claim lock. Nothing is claimed otherwise."""
    world = pair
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
