"""The reviewed publication entry: its proof of the original approval (claude_reviewed_publication.verify_locked) and its
two commands, admitted and recorded as the reviewed retry's are (retry_caller).

A real reviewed retry, through its own command on the retry CLI's fakes (tests.unit.test_claude_qualification_retry_
caller), leaves the attempt's files and its recorded invocation; the proof is then tried on them. The common publication
(harness/claude_publication, worker8's) is a stand-in here that records what it was asked: its claim, its once-only
consumption and the eligibility it rechecks are its own, tested with it."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import cli, post, retry_caller
from quarterdeck.ship import ShipError
from quarterdeck import harness as harness_package
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_reviewed_publication as reviewed

from tests.integration.test_claude_qualification_retry_installed import approve
from tests.unit.test_claude_qualification_retry_caller import OFFICER, crew, verb  # noqa: F401  (the fixture)
from tests.unit.test_claude_qualification_retry_cli import MEND, setup  # noqa: F401  (its fixture)

ADMISSION = 'a' * 64
COMMIT = 'c' * 40


@pytest.fixture
def retried(crew, capsys):
    """The world after one reviewed retry taken by the first officer in that seat, on the captain's review."""
    world, origin, runs_in = crew
    runs_in(OFFICER)
    review = approve(world, origin, MEND)
    code, said, _ = verb(origin, world.candidate.sha256, review, capsys)
    assert code == 0, said
    return SimpleNamespace(world=world, origin=origin, runs_in=runs_in, review=review, digest=world.candidate.sha256)


def record_path(origin, journal=retry_caller.JOURNAL):
    return origin.runtime / 'program-releases' / forms.PROGRAM / journal


def entries(origin, journal=retry_caller.JOURNAL):
    path = record_path(origin, journal)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def rewrite(origin, change):
    path = record_path(origin)
    path.write_text(''.join(json.dumps(change(entry)) + '\n' for entry in entries(origin)))


def verify(r, **overrides):
    fields = {**dict(attempt=2, review=r.review), **overrides}
    return reviewed.verify_locked(r.origin, r.digest, ADMISSION, **fields)


def test_a_matched_invocation_proves_the_original_approval_and_returns_the_attempts_digests(retried):
    r = retried
    folder = forms.location(r.origin.runtime, r.digest, 2)
    expected = tuple(sha256((folder / name).read_bytes()).hexdigest() for name in ('started.json', 'result.json'))
    assert verify(r) == expected
    assert isinstance(verify(r), tuple) and all(len(part) == 64 for part in expected)


def test_the_proof_writes_nothing(retried):
    r = retried
    root = r.origin.runtime / 'program-releases'
    before = sorted((path, path.stat().st_mtime_ns) for path in root.rglob('*') if path.is_file())
    verify(r)
    assert sorted((path, path.stat().st_mtime_ns) for path in root.rglob('*') if path.is_file()) == before


def test_an_age_the_invocation_cannot_bound_holds(retried):
    r = retried
    late = (datetime.now(timezone.utc) + timedelta(hours=qualification.REVIEW_HOURS + 1)).isoformat()
    rewrite(r.origin, lambda entry: {**entry, 'at': late} if entry['act'] == 'outcome' else entry)
    with pytest.raises(reviewed.Held, match='cannot be proved fresh'):
        verify(r)


def test_an_invocation_with_no_outcome_of_its_own_holds(retried):
    r = retried
    rewrite(r.origin, lambda entry: {**entry, 'pid': -1} if entry['act'] == 'outcome' else entry)
    with pytest.raises(reviewed.Held, match='recorded no outcome'):
        verify(r)


def test_an_unreadable_record_holds(retried):
    r = retried
    with record_path(r.origin).open('a') as stream:
        stream.write('{"act": "asked"')  # a line cut short
    with pytest.raises(reviewed.Held, match='not whole'):
        verify(r)


@pytest.mark.parametrize('field, value', [('review', 'synthetic-other-review'), ('attempt', 3),
                                          ('digest', 'f' * 64)])
def test_an_invocation_of_another_review_attempt_or_digest_proves_nothing(retried, field, value):
    r = retried
    rewrite(r.origin, lambda entry: {**entry, field: value})
    with pytest.raises(reviewed.Refused, match='no recorded invocation took this reviewed attempt'):
        verify(r)


def test_a_second_matched_use_is_refused(retried):
    r = retried
    rows = entries(r.origin)
    with record_path(r.origin).open('a') as stream:
        for entry in rows:
            stream.write(json.dumps({**entry, 'pid': entry['pid'] + 1}) + '\n')
    with pytest.raises(reviewed.Refused, match='more than one invocation'):
        verify(r)


def test_an_unsuccessful_invocation_proves_nothing(retried):
    r = retried
    rewrite(r.origin, lambda entry: {**entry, 'exit': 1} if entry['act'] == 'outcome' else entry)
    with pytest.raises(reviewed.Refused, match='no recorded invocation'):
        verify(r)


def test_a_review_naming_other_files_is_refused(retried):
    r = retried
    line = qualification.RETRY_REVIEW.format(digest=r.digest, started='0' * 64, result='1' * 64, mend=MEND,
                                             contract=forms.CONTRACT)
    store = post.Store(r.origin.runtime)
    message = store.prepare('answer', 'pike', 'worker', line + '\n')
    store.write(post.Message(**{**message.__dict__, 'at': datetime.now(timezone.utc) - timedelta(minutes=10)}))
    rewrite(r.origin, lambda entry: {**entry, 'review': message.id})
    with pytest.raises(reviewed.Refused, match='not exactly one approval of exactly this attempt'):
        verify(r, review=message.id)


def test_a_review_dated_after_its_invocation_is_refused(retried):
    r = retried
    early = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    rewrite(r.origin, lambda entry: {**entry, 'at': early})
    with pytest.raises(reviewed.Refused, match='dated after the invocation'):
        verify(r)


@pytest.mark.parametrize('attempt', [1, 5, '2'])
def test_only_a_reviewed_attempt_is_published(retried, attempt):
    with pytest.raises(reviewed.Refused, match='attempt 2, attempt 3 or the one measured fourth attempt'):
        verify(retried, attempt=attempt)


def test_a_fourth_attempt_is_published_only_for_its_one_history(retried):
    with pytest.raises(reviewed.Refused, match='no fourth attempt is offered'):
        verify(retried, attempt=4)


def test_attempt_three_is_proved_on_the_reviewed_retrys_own_files_and_refused_without_its_invocation(retried):
    r = retried
    with pytest.raises(reviewed.Refused):
        verify(r, attempt=3)  # the retry did not hold, so no third attempt is approved on it, nor recorded


# ---- the commands ---------------------------------------------------------------------------------------------------

@pytest.fixture
def core(monkeypatch):
    asked, outcomes = [], {'publish': 'published', 'revert': 'reverted'}
    Outcome = lambda state, message, commit: SimpleNamespace(state=state, message=message, commit=commit)

    def publish_reviewed(ship, digest, admission_digest, *, attempt, review):
        asked.append(('publish', digest, admission_digest, attempt, review))
        state = outcomes['publish']
        if state == 'raise':
            raise ShipError('synthetic core failure')
        return Outcome(state, f'synthetic {state}', COMMIT if state == 'published' else None)

    def revert(ship, commit):
        asked.append(('revert', commit))
        state = outcomes['revert']
        if state == 'raise':
            raise ShipError('synthetic core failure')
        return Outcome(state, f'synthetic {state}', 'd' * 40 if state == 'reverted' else None)

    stub = SimpleNamespace(publish_reviewed=publish_reviewed, revert=revert)
    monkeypatch.setitem(sys.modules, 'quarterdeck.harness.claude_publication', stub)
    monkeypatch.setattr(harness_package, 'claude_publication', stub, raising=False)
    return SimpleNamespace(asked=asked, outcomes=outcomes)


def publish(r, capsys, *more):
    code = cli.main(['--ship', str(r.origin.folder), 'release-publish-claude-reviewed', r.digest, '--admission', ADMISSION,
                     '--attempt', '2', '--review', r.review, *more])
    captured = capsys.readouterr()
    return code, captured.out.strip(), captured.err.strip()


def revert(r, capsys, commit=COMMIT):
    code = cli.main(['--ship', str(r.origin.folder), 'release-revert-claude-publication', commit])
    captured = capsys.readouterr()
    return code, captured.out.strip(), captured.err.strip()


@pytest.mark.parametrize('state, code', [('published', 0), ('refused', 2), ('held', 3), ('unknown', 1)])
def test_the_first_officer_publishes_through_the_core_and_each_act_is_recorded(retried, core, capsys, state, code):
    r = retried
    core.outcomes['publish'] = state
    got, said, _ = publish(r, capsys)
    assert got == code and said.startswith(f'{state}: synthetic {state}'), said
    assert core.asked == [('publish', r.digest, ADMISSION, 2, r.review)]
    asked, outcome = entries(r.origin, retry_caller.PUBLICATIONS)
    assert (asked['act'], asked['verb'], asked['caller'], asked['attempt'], asked['review'], asked['admission']) == (
        'asked', 'publish', OFFICER, 2, r.review, ADMISSION)
    assert (outcome['act'], outcome['state'], outcome['exit']) == ('outcome', state, code)
    assert len(entries(r.origin)) == 2, "the retry's own record is unchanged"


@pytest.mark.parametrize('who', ['another-seat', 'qd-seat-unset'])
def test_every_other_caller_is_refused_before_the_core_or_the_record(retried, core, capsys, who):
    r = retried
    r.runs_in('desk', qd_seat=who == 'another-seat')
    for act in (lambda: publish(r, capsys), lambda: revert(r, capsys)):
        code, said, err = act()
        assert code == 2 and said == '' and retry_caller.REFUSED in err, (said, err)
    assert core.asked == [] and entries(r.origin, retry_caller.PUBLICATIONS) == []


def test_an_operator_shell_publishes_as_before(retried, core, capsys):
    r = retried
    r.runs_in(None)
    code, _, _ = publish(r, capsys)
    assert code == 0 and [entry['caller'] for entry in entries(r.origin, retry_caller.PUBLICATIONS)] == ['operator'] * 2


@pytest.mark.parametrize('state, code', [('reverted', 0), ('refused', 2), ('held', 3)])
def test_the_revert_takes_the_exact_commit_through_the_core_and_is_recorded(retried, core, capsys, state, code):
    r = retried
    core.outcomes['revert'] = state
    got, said, _ = revert(r, capsys)
    assert got == code and said.startswith(f'{state}: '), said
    assert core.asked == [('revert', COMMIT)]
    assert [(entry['act'], entry['verb'], entry['commit']) for entry in entries(r.origin, retry_caller.PUBLICATIONS)] == [
        ('asked', 'revert', COMMIT), ('outcome', 'revert', COMMIT)]


@pytest.mark.parametrize('commit', ['c' * 39, 'C' * 40, 'HEAD', 'c' * 41])
def test_a_revert_names_its_exact_commit_or_takes_nothing(retried, core, capsys, commit):
    code, _, err = revert(retried, capsys, commit)
    assert code == 2 and 'exact commit' in err and core.asked == []
    assert entries(retried.origin, retry_caller.PUBLICATIONS) == []


def test_a_bad_digest_takes_nothing(retried, core, capsys):
    r = retried
    code = cli.main(['--ship', str(r.origin.folder), 'release-publish-claude-reviewed', r.digest, '--admission', 'x',
                     '--attempt', '2', '--review', r.review])
    assert code == 2 and core.asked == [] and 'lowercase hexadecimal' in capsys.readouterr().err


def test_without_the_common_core_nothing_is_taken_and_the_act_is_recorded(retried, capsys, monkeypatch):
    r = retried
    monkeypatch.setitem(sys.modules, 'quarterdeck.harness.claude_publication', None)  # an import of it fails
    monkeypatch.delattr(harness_package, 'claude_publication', raising=False)
    code, _, err = publish(r, capsys)
    assert code == 2 and 'not installed here' in err
    assert [(entry['act'], entry.get('raised')) for entry in entries(r.origin, retry_caller.PUBLICATIONS)] == [
        ('asked', None), ('outcome', 'ShipError')]


def test_a_record_that_cannot_be_written_takes_nothing(retried, core, capsys):
    r = retried
    folder = r.origin.runtime / 'program-releases' / forms.PROGRAM
    folder.chmod(0o750)
    try:
        code, _, err = publish(r, capsys)
    finally:
        folder.chmod(0o700)
    assert code == 2 and 'publication caller record cannot be written' in err and core.asked == []


def failing_after(monkeypatch):
    """Every line after an act fails to be written; the line before it is written as ever."""
    real = retry_caller.record

    def record(ship, program, entry, *, journal=retry_caller.JOURNAL):
        if entry.get('act') == 'outcome':
            raise ShipError('the publication caller record cannot be written (OSError); nothing was taken')
        return real(ship, program, entry, journal=journal)
    monkeypatch.setattr(retry_caller, 'record', record)


@pytest.mark.parametrize('command, state, code', [('publish', 'published', 0), ('publish', 'refused', 2),
                                                  ('publish', 'held', 3), ('revert', 'reverted', 0),
                                                  ('revert', 'refused', 2), ('revert', 'held', 3)])
def test_an_outcome_that_cannot_be_recorded_keeps_the_acts_own_answer_and_code(retried, core, capsys, monkeypatch,
                                                                                command, state, code):
    r = retried
    core.outcomes[command] = state
    failing_after(monkeypatch)
    got, said, err = (publish(r, capsys) if command == 'publish' else revert(r, capsys))
    assert got == code and said.startswith(f'{state}: synthetic {state}'), (said, err)
    assert err.count(retry_caller.UNRECORDED_WARNING) == 1 and 'nothing was taken' not in err + said
    assert 'OSError' not in err, 'the warning carries no error text'
    assert [entry['act'] for entry in entries(r.origin, retry_caller.PUBLICATIONS)] == ['asked']


@pytest.mark.parametrize('command', ['publish', 'revert'])
def test_an_outcome_that_cannot_be_recorded_keeps_the_acts_own_error(retried, core, capsys, monkeypatch, command):
    r = retried
    core.outcomes[command] = 'raise'
    failing_after(monkeypatch)
    got, said, err = (publish(r, capsys) if command == 'publish' else revert(r, capsys))
    assert got == 2 and said == '' and 'synthetic core failure' in err, err
    assert err.count(retry_caller.UNRECORDED_WARNING) == 1 and 'nothing was taken' not in err


def test_the_status_line_names_an_act_without_its_outcome_and_nothing_of_it(retried, core, capsys, monkeypatch):
    r = retried
    assert retry_caller.unrecorded(r.origin, 'claude') == []
    failing_after(monkeypatch)
    publish(r, capsys)
    assert retry_caller.unrecorded(r.origin, 'claude') == [], 'its own process still runs: the act may still be settling'
    monkeypatch.setattr(retry_caller, '_ended', lambda entry: True)
    assert retry_caller.unrecorded(r.origin, 'claude') == [retry_caller.UNRECORDED]
    assert r.digest not in retry_caller.UNRECORDED and r.review not in retry_caller.UNRECORDED


def test_an_act_with_its_outcome_raises_no_alert_and_an_unreadable_record_says_so(retried, core, capsys, monkeypatch):
    r = retried
    publish(r, capsys)
    monkeypatch.setattr(retry_caller, '_ended', lambda entry: True)
    assert retry_caller.unrecorded(r.origin, 'claude') == []
    with record_path(r.origin, retry_caller.PUBLICATIONS).open('a') as stream:
        stream.write('{cut\n')
    assert retry_caller.unrecorded(r.origin, 'claude') == [retry_caller.UNREADABLE]
