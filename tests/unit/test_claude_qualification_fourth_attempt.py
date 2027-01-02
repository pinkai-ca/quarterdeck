"""The one reviewed fourth attempt of a Claude Code release check, for one measured history alone (generated records
only; nothing is launched, and every identity, text and time here is invented).

Claude Code 2.1.358 beside its 2.1.331 baseline: a first attempt held at evidence, its reviewed retry held at the
candidate's same-version restart by the grouped unread stop before its last input, and its reviewed third attempt, of
exactly that chain, held at the same stop in the same shape. The stop was the reader's, and the landed reader
correction settles it; so exactly one reviewed fourth attempt is offered for exactly this history, by the first officer
alone, on a fresh captain line of its own naming all three attempts, the stage, the correction and a mend strictly
newer than the third attempt's code. Everything is decided again under the lock and at the claim, its claim is spent
once made, the three earlier attempts' files and inventories never change, and every other history keeps its refusal.
"""
from __future__ import annotations

from datetime import timedelta
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import post, retry_caller
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_publication_evidence as evidence
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_shapes as shapes
from quarterdeck.harness import claude_qualification_usage as meter
from quarterdeck.harness import claude_release as release
from quarterdeck.harness import claude_reviewed_publication as reviewed
from quarterdeck.harness.claude_qualification_seat import HOME_STAGES, PRIVATE_HOME

from .test_claude_qualification import EVIDENCE_STATE, Transport
from .test_claude_qualification_evidence_retry import first_unchanged
from .test_claude_qualification_evidence_third import (first_hashes, held_lines, pair,  # noqa: F401 (a fixture)
                                                       second_folder, second_hashes, second_unchanged, third_review)
from .test_claude_qualification_evidence_retry_358 import world  # noqa: F401  (a fixture)
from .test_claude_qualification_restart_third import THIRD_MEND
from .test_claude_qualification_restart_third import officer  # noqa: F401  (a fixture)
from .test_claude_qualification_retry import NOW, RUNNING, review

Step = forms.Step
THIRD_SOCKET = '/synthetic/runtime/qd-pt-synthetic-third/s'
THIRD_RAN = '7' * 40  # the code the reviewed third attempt ran: older than FOURTH_MEND, which RUNNING contains
FOURTH_MEND = '4' * 40
HELD_WORDS = {2: 'the reviewed retry held at candidate same-version restart (bash-restart: grouped restart unread '
                 'proof incomplete); it is spent, and both attempts are kept',
              3: 'the reviewed third attempt held at candidate same-version restart (bash-restart: grouped restart '
                 'unread proof incomplete); it is spent, and every earlier attempt is kept'}


class FourthTransport(Transport):
    """The fourth attempt's own transport: its tickets are in retry-4, and its claim is on disk before it opens."""

    def __init__(self, world, **options):
        super().__init__(SimpleNamespace(**{**vars(world), 'folder': world.folder / forms.FOURTH_FOLDER}), **options)

    def open(self, candidate, executable):
        assert (self.world.folder / 'started.json').exists(), 'the fourth attempt is consumed before anything opens'
        return super().open(candidate, executable)


def third_folder(world):
    return world.folder / forms.THIRD_FOLDER


def write_third(world, *, lines=None, last_input=qualification.INPUT_NOT_SUBMITTED, stage=None, links=None):
    """The reviewed third attempt's folder, held exactly as the retry held: every file synthetic. Each keyword changes
    one thing of that shape."""
    runtime, digest = world.origin.runtime, world.candidate.sha256
    claim = json.loads(world.first['started.json'])
    tickets, receipts, _ = qualification._planned(qualification.RESTART_STEPS, digest, claim['baseline']['sha256'],
                                                  last_input=last_input)
    retry = dict(attempt=3, review=world.third_review, mend=THIRD_MEND, running=THIRD_RAN, first=first_hashes(world),
                 second=second_hashes(world))
    files = {
        'started.json': forms.canonical(dict(claim, retry={**retry, **(links or {})})),
        **tickets, **receipts,
        'socket.json': forms.canonical({'contract': forms.CONTRACT, 'socket': THIRD_SOCKET}),
        qualification.RECORD_SHAPES: forms.canonical(shapes.diagnostics()),
        PRIVATE_HOME: forms.canonical({'contract': forms.CONTRACT, 'home': dict.fromkeys(HOME_STAGES, 'private')}),
        qualification.SUBSCRIPTION: qualification.Choice('secondary', (('secondary', 'room'),)).encoded(),
        'result.json': forms.canonical(dict(
            contract=forms.CONTRACT, state='held', stage=stage or Step.CANDIDATE_RESTART.value,
            details=held_lines() if lines is None else list(lines), admission=None, usage=meter.unmeasured())),
    }
    with release._directory(runtime) as top, release._state_folder(top) as source:
        with release._directory(source.path / 'qualifications', 0o700, create_in=source) as parent:
            with release._directory(parent.path / digest, 0o700, create_in=parent) as first:
                with release._directory(first.path / forms.THIRD_FOLDER, 0o700, create_in=first) as folder:
                    for name, raw in files.items():
                        qualification._publish(folder, name, raw)
    held = qualification.saved_result(runtime, digest, attempt=3)
    assert held.state == 'held'
    qualification.report_hold(world.origin, digest, held, attempt=3)


def invoked(world, number, review_id, *, pid, **outcome):
    """One reviewed attempt's invocation as the command records it: its asked line, then its own outcome line."""
    asked = dict(act='asked', caller='officer', how='the first officer in its own seat', digest=world.candidate.sha256,
                 attempt=number, review=review_id, pid=pid, start=f'{pid}0')
    retry_caller.record(world.origin, forms.PROGRAM, asked)
    retry_caller.record(world.origin, forms.PROGRAM,
                        {**asked, 'act': 'outcome', 'exit': 1, 'outcome': HELD_WORDS[number], **outcome})


def journal_path(world):
    return world.origin.runtime / 'program-releases' / forms.PROGRAM / retry_caller.JOURNAL


@pytest.fixture
def history(pair, monkeypatch):  # noqa: F811
    world = pair
    claim = json.loads(world.first['started.json'])
    monkeypatch.setattr(qualification, 'FOURTH_BASELINE', claim['baseline']['sha256'])
    world.third_review = third_review(world)  # the third attempt's own review, a real captain message
    write_third(world)
    world.third = {path.name: path.read_bytes() for path in third_folder(world).iterdir()}
    world.inventories = dict(world.inventories, third=qualification.inventory(third_folder(world)))
    invoked(world, 2, world.retry_review, pid=4101)
    invoked(world, 3, world.third_review, pid=4102)
    return world


def third_hashes(world):
    return dict(started=sha256(world.third['started.json']).hexdigest(),
                result=sha256(world.third['result.json']).hexdigest())


def fourth_line(world, *, mend=FOURTH_MEND, digest=None, stage=None, correction=None, **changes):
    values = dict(digest=digest or world.candidate.sha256, first_started=first_hashes(world)['started'],
                  first_result=first_hashes(world)['result'], first_files=world.inventories['first'],
                  second_started=second_hashes(world)['started'], second_result=second_hashes(world)['result'],
                  second_files=world.inventories['second'], third_started=third_hashes(world)['started'],
                  third_result=third_hashes(world)['result'], third_files=world.inventories['third'],
                  stage=stage or Step.CANDIDATE_RESTART.value,
                  correction=correction or ' '.join(qualification.READER_CORRECTION), mend=mend,
                  contract=forms.CONTRACT)
    return qualification.FOURTH_REVIEW.format(**{**values, **changes})


def fourth_review(world, *, at=NOW - timedelta(hours=1), body=None, **line):
    return review(world, at=at, body=(fourth_line(world, **line) if body is None else body) + '\n')


def fourth(world, message=None, transport=None, *, mend=FOURTH_MEND, attempt=4, **options):
    # Distinct commits, in order: the reviewed third attempt ran THIRD_RAN, the fourth mend descends strictly from it,
    # and the code that runs the fourth attempt (RUNNING) contains that mend and every commit of the reader correction.
    # Only those directed edges hold.
    wanted = {mend, *qualification.READER_CORRECTION}
    options.setdefault('now', lambda: NOW)
    options.setdefault('running', lambda: RUNNING)
    options.setdefault('contains', lambda found, commit: commit == RUNNING and found in wanted)
    options.setdefault('descends', lambda previous, found: (previous, found) == (THIRD_RAN, mend))
    return qualification.retry(world.origin, world.candidate.sha256, message or fourth_review(world, mend=mend),
                               attempt=attempt, transport=(transport or FourthTransport(world)).open,
                               sweep=lambda: world.sweep, clock=lambda: world.now, **options)


def claimed(world):
    return (world.folder / forms.FOURTH_FOLDER / 'started.json').exists()


def third_unchanged(world):
    return {path.name: path.read_bytes() for path in third_folder(world).iterdir()} == world.third


def earlier_unchanged(world):
    """All three earlier attempts' files and whole inventories, exactly as they were."""
    return (first_unchanged(world) and second_unchanged(world) and third_unchanged(world)
            and qualification.inventory(world.folder, skip=(forms.RETRY_FOLDER, forms.THIRD_FOLDER,
                                                            forms.FOURTH_FOLDER)) == world.inventories['first']
            and qualification.inventory(second_folder(world)) == world.inventories['second']
            and qualification.inventory(third_folder(world)) == world.inventories['third'])


def refused(world, words, **options):
    transport = options.pop('transport', None) or FourthTransport(world)
    with pytest.raises(qualification.RetryRefused) as caught:
        fourth(world, transport=transport, **options)
    assert str(caught.value).startswith(words) and not caught.value.spent, str(caught.value)
    assert transport.opened == 0 and not claimed(world)
    assert earlier_unchanged(world)
    return caught.value


# ---- the measured history and its one fourth attempt --------------------------------------------------------------

def test_the_line_the_folder_and_the_offer_are_the_fourth_attempt_s_own():
    assert qualification.RETRY_ATTEMPTS == (2, 3, 4) and forms.ATTEMPTS == (1, 2, 3, 4)
    assert forms.location(Path('/synthetic'), 'a' * 64, 4).name == forms.FOURTH_FOLDER == 'retry-4'
    with pytest.raises(ValueError):
        forms.location(Path('/synthetic'), 'a' * 64, 5)
    assert qualification.FOURTH_REVIEW != qualification.EVIDENCE_THIRD_REVIEW
    assert qualification.FOURTH_REVIEW.startswith('claude release fourth attempt approved')
    assert qualification.FOURTH_STAGE == Step.CANDIDATE_RESTART
    assert len(set(qualification.READER_CORRECTION)) == 3
    assert all(len(commit) == 40 for commit in qualification.READER_CORRECTION)
    assert qualification.FOURTH_BASELINE == '4c00839cf46beb2b38ec310105f2d538f7f9321fe46c636299b74bcab94626b1'


def test_the_history_is_read_exactly_and_nothing_is_written(history):
    runtime, digest = history.origin.runtime, history.candidate.sha256
    first, claim, links, files, _ = qualification.fourth_history(runtime, digest)
    assert first == first_hashes(history) and claim == json.loads(history.first['started.json'])
    assert links == dict(second=second_hashes(history), third=third_hashes(history))
    assert files == history.inventories
    shown = qualification.evidence_fourth_preflight(runtime, digest)
    assert shown.startswith('no remains of any attempt found; digest ') and files['third'] in shown
    line = qualification.fourth_approval(digest, first, links, files)(FOURTH_MEND)
    assert line == fourth_line(history)
    assert not (history.folder / forms.FOURTH_FOLDER).exists() and earlier_unchanged(history)


def test_one_fourth_attempt_runs_once_by_the_first_officer(history, officer):  # noqa: F811
    transport = FourthTransport(history)
    message = fourth_review(history)
    result = fourth(history, message, transport)
    assert result.state == EVIDENCE_STATE and transport.opened == 1 and officer == [history.origin.name]
    claim = json.loads((history.folder / forms.FOURTH_FOLDER / 'started.json').read_bytes())
    assert claim['retry'] == dict(attempt=4, review=message, mend=FOURTH_MEND, running=RUNNING,
                                  first=first_hashes(history), second=second_hashes(history),
                                  third=third_hashes(history))
    assert forms._retry(claim['retry'], 4) and not forms._retry(claim['retry'], 3)
    assert earlier_unchanged(history)
    with pytest.raises(qualification.RetryRefused, match='spent') as again:
        fourth(history, fourth_review(history))
    assert again.value.spent and str(again.value) == qualification.FOURTH_SPENT
    with pytest.raises(qualification.RetryRefused, match='attempt 2, attempt 3 or the one measured fourth'):
        fourth(history, message, attempt=5)


def test_an_interrupted_fourth_attempt_is_spent_once_and_never_runs_again(history):
    class Interrupted(FourthTransport):
        def measure(self, ticket):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        fourth(history, transport=Interrupted(history))
    assert claimed(history) and earlier_unchanged(history)
    with pytest.raises(qualification.RetryRefused, match='spent') as again:
        fourth(history, fourth_review(history))
    assert again.value.spent
    assert earlier_unchanged(history)


def test_a_concurrent_entry_holding_the_lock_takes_nothing(history):
    lock = history.folder.parent / 'attempt.lock'
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        transport = FourthTransport(history)
        result = fourth(history, transport=transport)
        assert (result.state, result.stage, result.details) == ('deferred', 'preflight',
                                                                ('qualification already running',))
        assert transport.opened == 0 and not claimed(history)
    finally:
        os.close(fd)
    assert earlier_unchanged(history)


def test_the_service_never_takes_it(history):
    qualification.run_pending(history.origin, clock=lambda: history.now)
    assert not (history.folder / forms.FOURTH_FOLDER).exists()


# ---- who takes it, and on what review -----------------------------------------------------------------------------

def test_an_operator_shell_does_not_take_it(history, monkeypatch):
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: retry_caller.Caller(None, 'an operator shell'))
    refused(history, qualification.FOURTH_CALLER)


@pytest.mark.parametrize('which', ['retry', 'third'])
def test_an_earlier_attempt_s_own_review_never_stands_for_the_fourth(history, which):
    message = history.retry_review if which == 'retry' else history.third_review
    refused(history, qualification.FOURTH_REUSED, message=message)


REVIEWS = {
    'digest': dict(digest='e' * 64), 'stage': dict(stage='evidence'), 'correction': dict(correction='5' * 40),
    'first-files': dict(first_files='e' * 64), 'second-files': dict(second_files='e' * 64),
    'third-files': dict(third_files='e' * 64), 'third-started': dict(third_started='e' * 64),
    'second-result': dict(second_result='e' * 64), 'contract': dict(contract=forms.CONTRACT + 1),
}


@pytest.mark.parametrize('change', sorted(REVIEWS))
def test_a_review_of_anything_else_takes_nothing(history, change):
    refused(history, 'the review is not exactly one approval', message=fourth_review(history, **REVIEWS[change]))


def test_the_third_attempt_s_approval_line_never_approves_the_fourth(history):
    line = qualification.EVIDENCE_THIRD_REVIEW.format(
        digest=history.candidate.sha256, first_started=first_hashes(history)['started'],
        first_result=first_hashes(history)['result'], first_files=history.inventories['first'],
        started=third_hashes(history)['started'], result=third_hashes(history)['result'],
        files=history.inventories['third'], stage=Step.CANDIDATE_RESTART.value, mend=FOURTH_MEND,
        contract=forms.CONTRACT)
    refused(history, 'the review is not exactly one approval', message=review(history, body=line + '\n'))


@pytest.mark.parametrize('when', ['stale', 'ahead'])
def test_a_review_that_is_not_fresh_takes_nothing(history, when):
    at = NOW - timedelta(hours=qualification.REVIEW_HOURS + 1) if when == 'stale' else NOW + timedelta(minutes=5)
    refused(history, 'the review is not from the last', message=fourth_review(history, at=at))


@pytest.mark.parametrize('relation', ['equal', 'older-or-unrelated', 'uncertain', 'the-retry-s-code'])
def test_a_mend_not_strictly_newer_than_the_third_attempt_s_code_takes_nothing(history, relation):
    def descends(previous, found):
        if relation == 'uncertain':
            raise OSError('history unreadable')
        if relation == 'the-retry-s-code':  # newer than the retry's code alone, not the third attempt's
            return previous != THIRD_RAN
        return False

    if relation == 'equal':
        mend = THIRD_RAN
        wanted = {mend, *qualification.READER_CORRECTION}
        refused(history, qualification.MEND_NOT_NEWER, message=fourth_review(history, mend=mend), mend=mend,
                contains=lambda found, commit: commit == RUNNING and found in wanted)
    else:
        refused(history, qualification.MEND_NOT_NEWER, descends=descends)


@pytest.mark.parametrize('missing', range(3))
def test_running_code_without_every_commit_of_the_reader_correction_takes_nothing(history, missing):
    absent = qualification.READER_CORRECTION[missing]
    wanted = {FOURTH_MEND, *qualification.READER_CORRECTION} - {absent}
    refused(history, qualification.CORRECTION_MISSING,
            contains=lambda found, commit: commit == RUNNING and found in wanted)


def test_running_code_without_the_mend_takes_nothing(history):
    refused(history, 'the running code does not contain the reviewed mend',
            contains=lambda found, commit: found in qualification.READER_CORRECTION)


# ---- the invocation record ----------------------------------------------------------------------------------------

def rewrite_journal(world, change):
    path = journal_path(world)
    entries = [json.loads(line) for line in path.read_text().splitlines()]
    if change == 'missing':
        path.unlink()
        return
    if change == 'twice':
        entries += [dict(entries[0], pid=4199, start='41990'), dict(entries[1], pid=4199, start='41990')]
    elif change == 'no-outcome':
        entries = [entry for entry in entries if not (entry['attempt'] == 3 and entry['act'] == 'outcome')]
    elif change == 'settled':
        entries = [dict(entry, act='settled', found='held') if entry['attempt'] == 3 and entry['act'] == 'outcome'
                   else entry for entry in entries]
    elif change == 'raised':
        entries = [dict(entry, raised='KeyboardInterrupt') if entry['act'] == 'outcome' and entry['attempt'] == 2
                   else entry for entry in entries]
    elif change == 'exit':
        entries = [dict(entry, exit=0) if entry['act'] == 'outcome' and entry['attempt'] == 3 else entry
                   for entry in entries]
    elif change == 'words':
        entries = [dict(entry, outcome='the reviewed third attempt held at evidence (x); it is spent')
                   if entry['act'] == 'outcome' and entry['attempt'] == 3 else entry for entry in entries]
    elif change == 'other-review':
        entries = [dict(entry, review='ord-20300101-0000-captain-abcd') if entry['attempt'] == 2 else entry
                   for entry in entries]
    elif change == 'other-process':
        entries = [dict(entry, pid=4999) if entry['act'] == 'outcome' and entry['attempt'] == 2 else entry
                   for entry in entries]
    elif change == 'unreadable':
        path.write_text(path.read_text() + '{not json\n')
        return
    path.write_text(''.join(json.dumps(entry, sort_keys=True) + '\n' for entry in entries))


@pytest.mark.parametrize('change', ['missing', 'twice', 'no-outcome', 'settled', 'raised', 'exit', 'words',
                                    'other-review', 'other-process', 'unreadable'])
def test_an_invocation_record_other_than_each_taken_once_and_held_takes_nothing(history, change):
    rewrite_journal(history, change)
    refused(history, qualification.FOURTH_INVOKED)
    assert qualification.evidence_fourth_preflight(history.origin.runtime, history.candidate.sha256) == (
        f'held: {qualification.FOURTH_INVOKED}')


def test_the_fourth_attempt_s_own_asked_line_is_not_read_as_an_earlier_one(history):
    retry_caller.record(history.origin, forms.PROGRAM, dict(
        act='asked', caller='officer', how='the first officer in its own seat', digest=history.candidate.sha256,
        attempt=4, review='ord-20300101-0000-captain-abcd', pid=4300, start='43000'))
    assert fourth(history).state == EVIDENCE_STATE


# ---- every other history ------------------------------------------------------------------------------------------

def test_another_release_has_no_fourth_attempt(history, monkeypatch):
    monkeypatch.setattr(qualification, 'EVIDENCE_358_DIGEST', 'f' * 64)
    refused(history, qualification.FOURTH_NONE)


def test_another_baseline_has_no_fourth_attempt(history, monkeypatch):
    monkeypatch.setattr(qualification, 'FOURTH_BASELINE', 'f' * 64)
    refused(history, qualification.FOURTH_NONE)


def test_without_a_third_attempt_there_is_no_fourth(pair, monkeypatch):  # noqa: F811
    claim = json.loads(pair.first['started.json'])
    monkeypatch.setattr(qualification, 'FOURTH_BASELINE', claim['baseline']['sha256'])
    with pytest.raises(qualification.RetryRefused) as caught:
        qualification.fourth_history(pair.origin.runtime, pair.candidate.sha256)
    assert str(caught.value) == qualification.FOURTH_NONE


THIRDS = {
    'stage': dict(stage=Step.CANDIDATE_COMPACT.value),
    'last-input': dict(last_input=qualification.INPUT_SUBMITTED),
    'lines': dict(lines=held_lines()[1:]),
    'links': dict(links=dict(second=dict(started='e' * 64, result='e' * 64))),
    'attempt': dict(links=dict(attempt=2)),
}


@pytest.mark.parametrize('change', sorted(THIRDS))
def test_any_other_third_attempt_has_no_fourth(pair, monkeypatch, change):  # noqa: F811
    claim = json.loads(pair.first['started.json'])
    monkeypatch.setattr(qualification, 'FOURTH_BASELINE', claim['baseline']['sha256'])
    pair.third_review = third_review(pair)
    write_third(pair, **THIRDS[change])
    with pytest.raises(qualification.RetryRefused) as caught:
        qualification.fourth_history(pair.origin.runtime, pair.candidate.sha256)
    assert str(caught.value) == qualification.FOURTH_NONE


@pytest.mark.parametrize('attempt', [1, 2, 3])
def test_any_remains_of_any_earlier_attempt_hold_it(history, monkeypatch, attempt):
    folder = forms.location(history.origin.runtime, history.candidate.sha256, attempt)
    bound = json.loads(qualification._evidence_bytes(folder, 'socket.json'))['socket']
    monkeypatch.setattr(qualification, '_absent', lambda path: path != bound)
    refused(history, qualification.EVIDENCE_REMAINS)


@pytest.mark.parametrize('attempt', [1, 2, 3])
def test_remains_found_at_the_claim_itself_hold_it(history, monkeypatch, attempt):
    folder = forms.location(history.origin.runtime, history.candidate.sha256, attempt)
    bound = json.loads(qualification._evidence_bytes(folder, 'socket.json'))['socket']
    calls, blocked = [], qualification._blocked

    def late(*args, **kwargs):  # the slow steps are over: the socket appears just before the claim
        calls.append(1)
        monkeypatch.setattr(qualification, '_absent', lambda path: path != bound)
        return blocked(*args, **kwargs)

    monkeypatch.setattr(qualification, '_blocked', late)
    refused(history, qualification.EVIDENCE_REMAINS)
    assert calls


def test_a_changed_entry_takes_nothing(history, monkeypatch):
    monkeypatch.setattr(qualification, '_entry', lambda *args: {'changed': True})
    refused(history, qualification.ENTRY_DIFFERS)


def test_an_earlier_attempt_changed_under_the_lock_takes_nothing(history, monkeypatch):
    reads, original = [], qualification.fourth_history

    def moved(runtime, digest):
        reads.append(1)
        found = original(runtime, digest)
        if len(reads) > 2:  # the entry's own two readings agree; the one under the lock does not
            return (*found[:3], dict(found[3], third='e' * 64), found[4])
        return found

    monkeypatch.setattr(qualification, 'fourth_history', moved)
    refused(history, qualification.FOURTH_CHANGED)


def test_a_byte_of_the_third_attempt_moved_after_its_review_takes_nothing(history):
    message = fourth_review(history)
    path = third_folder(history) / 'socket.json'
    os.chmod(path, 0o600)
    path.write_bytes(path.read_bytes().replace(b'third', b'other'))
    os.chmod(path, 0o400)
    with pytest.raises(qualification.RetryRefused) as caught:
        fourth(history, message)
    assert not caught.value.spent and not claimed(history)


# ---- publication, settlement, reporting and the older routes ------------------------------------------------------

def test_a_reviewed_publication_of_the_fourth_reads_all_three_histories_unchanged(history, monkeypatch):
    message = fourth_review(history)
    result = fourth(history, message)
    assert result.state == EVIDENCE_STATE
    runtime, digest = history.origin.runtime, history.candidate.sha256
    approval, own_mend = reviewed._approved_on(history.origin, digest, 4)
    assert own_mend and approval(FOURTH_MEND) == fourth_line(history)
    at = NOW - timedelta(minutes=30)
    monkeypatch.setattr(reviewed, '_invocation', lambda *args: (at, at))
    started, saved = reviewed.verify_locked(history.origin, digest, result.admission, attempt=4, review=message)
    raws = {name: (history.folder / forms.FOURTH_FOLDER / name).read_bytes() for name in ('started.json',
                                                                                         'result.json')}
    assert (started, saved) == (sha256(raws['started.json']).hexdigest(), sha256(raws['result.json']).hexdigest())
    pin = history.origin.program_pins[forms.PROGRAM]
    baseline = forms.Artifact(release._active_version(pin), pin.sha256)
    request = SimpleNamespace(digest=digest, admission_digest=result.admission, attempt=4, review=message)
    linked = evidence._claims(history.origin, request, history.candidate, baseline)
    canonical = tuple(sha256(forms.canonical(qualification._saved_metadata(
        history.folder / forms.FOURTH_FOLDER / name))).hexdigest() for name in ('started.json', 'result.json'))
    assert linked == canonical and earlier_unchanged(history)
    other = fourth_review(history, mend='5' * 40)  # the same records, another mend than the attempt claimed
    with pytest.raises(reviewed.Refused, match='another mend'):
        reviewed.verify_locked(history.origin, digest, result.admission, attempt=4, review=other)
    # The third attempt's own route no longer reads the first attempt: the fourth attempt's folder is not its shape.
    with pytest.raises(qualification.RetryRefused):
        qualification._evidence_attempt(runtime, digest, third=True)


def test_the_status_line_names_the_fourth_attempt_after_the_held_third(history):
    """The release status (claude_release.status), read by the ship's status line: each earlier attempt is named as
    tried again, and the fourth attempt's own result stands for them."""
    assert fourth(history).state == EVIDENCE_STATE
    alarms, notices = release.status(history.origin)
    assert alarms == []
    assert any('reviewed retry held at candidate same-version restart; tried a third time' in line
               for line in notices)
    assert any('reviewed third attempt held at candidate same-version restart; tried a fourth time' in line
               for line in notices)
    assert any('reviewed fourth attempt qualified as evidence' in line for line in notices)


def test_a_held_fourth_attempt_posts_its_own_holds_and_is_alarmed_by_name(history):
    class Held(FourthTransport):
        def measure(self, ticket):
            if ticket.step == forms.Step.CANDIDATE_RESUME:
                raise qualification.Stop(qualification.CANDIDATE_COMPOSER_UNPROVED)
            yield from super().measure(ticket)

    result = fourth(history, transport=Held(history))
    assert (result.state, result.stage) == ('held', forms.Step.CANDIDATE_RESUME)
    assert (history.folder / forms.FOURTH_FOLDER / 'holds-posted').exists()
    bodies = [message.body for message in post.Store(history.origin.runtime).all() if message.sender == post.SHIP]
    assert any(body.startswith('The reviewed fourth attempt of the staged release qualification stopped')
               for body in bodies)
    alarms, notices = release.status(history.origin)
    assert alarms == ['claude release qualification reviewed fourth attempt held at candidate resume']
    assert any('tried a fourth time' in line for line in notices)
    assert earlier_unchanged(history)


def test_a_settlement_reads_a_fourth_attempt_s_own_files(history):
    fourth(history)
    found = qualification.settlement_finding(history.origin, history.candidate.sha256, 4,
                                             json.loads((history.folder / forms.FOURTH_FOLDER / 'started.json')
                                                        .read_bytes())['retry']['review'],
                                             lambda shown, folder: (shown, folder.name))
    assert found == ('evidence', forms.FOURTH_FOLDER)
    with pytest.raises(qualification.ShipError, match='2, 3 or 4'):
        qualification.settlement_finding(history.origin, history.candidate.sha256, 5, 'x', lambda *args: None)


def test_the_command_names_the_fourth_attempt_and_takes_it_as_attempt_4(history):
    from quarterdeck import cli

    seen = []

    class Refusing:
        RetryRefused = qualification.RetryRefused
        EVIDENCE_ONLY = qualification.EVIDENCE_ONLY

        @staticmethod
        def retry(ship, digest, review_id, attempt=2):
            seen.append(attempt)
            raise qualification.RetryRefused(qualification.FOURTH_SPENT, spent=True)

    args = SimpleNamespace(digest=history.candidate.sha256, review='ans-x')
    said = cli._release_qualify_retry(args, history.origin, Refusing, 4)
    assert seen == [4] and args.exit_code == 2
    assert said == f'refused: {qualification.FOURTH_SPENT}; the fourth attempt is already claimed, and every ' \
                   'earlier attempt is kept'


def test_the_release_commands_accept_attempt_4_and_nothing_beyond():
    import argparse
    from quarterdeck.harness import release_sources

    verbs = argparse.ArgumentParser().add_subparsers()

    def verb(name, run, text):
        return verbs.add_parser(name)

    release_sources.register_reviewed_retry(verb, None)
    release_sources.register_reviewed_publication(verb, None, None)
    names = ('release-qualify-claude-retry', 'release-settle-claude-retry', 'release-publish-claude-reviewed')
    choices = {name: [action.choices for action in verbs.choices[name]._actions if action.dest == 'attempt']
               for name in names}
    assert choices == {name: [(2, 3, 4)] for name in names}
