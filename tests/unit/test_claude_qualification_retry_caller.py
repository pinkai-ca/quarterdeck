"""Who takes a release check's reviewed retry (retry_caller): an operator shell as ever, or the seat declared
first-officer in its own session, on the captain's review; every other caller refused before anything is claimed, and
each act recorded with its caller outside every attempt's files.

The real parser and handler on the retry CLI's fakes (tests.unit.test_claude_qualification_retry_cli). The session
this process runs in is given, as post_sender.seat_session reads it; that reading is post_sender's own, tested there."""
from __future__ import annotations

import json
import os

import pytest

from quarterdeck import cli, post_sender, retry_caller, ship as shipmod, tended_access
from quarterdeck.harness import claude_admission as forms

from tests.integration.test_claude_qualification_retry_installed import approve
from tests.unit.test_claude_qualification_retry_cli import MEND, setup  # noqa: F401  (the fixture)

OFFICER = 'una'


@pytest.fixture
def crew(setup, monkeypatch):
    """The retry CLI's world with a first officer declared, and the session this process runs in given."""
    world, origin, transport = setup
    text = (origin.folder / 'ship.toml').read_text()
    for key, value in {'harness': 'claude', 'session': 'crew', 'pool': ['subscription'], 'role': 'first-officer'}.items():
        text = shipmod.edit(text, f'seats.{OFFICER}', key, value)
    (origin.folder / 'ship.toml').write_text(text)
    session = [None]
    monkeypatch.setattr(post_sender, 'seat_session', lambda ship, **_: session[0])

    def runs_in(seat, *, qd_seat=True, ship=None):
        session[0] = None if seat is None else post_sender.SeatSession(ship or origin.folder, seat, '%9', 4242)
        if qd_seat and seat is not None:
            monkeypatch.setenv('QD_SEAT', seat)
        else:
            monkeypatch.delenv('QD_SEAT', raising=False)
    return world, origin, runs_in


def verb(origin, digest, review, capsys, *more):
    code = cli.main(['--ship', str(origin.folder), 'release-qualify-claude-retry', digest, '--review', review, *more])
    captured = capsys.readouterr()
    return code, captured.out.strip(), captured.err.strip()


def journal(origin):
    path = origin.runtime / 'program-releases' / forms.PROGRAM / retry_caller.JOURNAL
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def claimed(world, attempt=2):
    return (world.folder / (forms.RETRY_FOLDER if attempt == 2 else forms.THIRD_FOLDER) / 'started.json').exists()


@pytest.mark.parametrize('qd_seat', [True, False], ids=['qd-seat-set', 'qd-seat-unset'])
def test_the_first_officer_in_that_seat_takes_the_reviewed_retry(crew, capsys, qd_seat):
    world, origin, runs_in = crew
    runs_in(OFFICER, qd_seat=qd_seat)
    review = approve(world, origin, MEND)
    code, said, _ = verb(origin, world.candidate.sha256, review, capsys)
    assert code == 0 and said.startswith('the reviewed retry ended qualified as evidence'), said
    asked, outcome = journal(origin)
    how = 'QD_SEAT and its session' if qd_seat else 'its session, with QD_SEAT unset'
    assert {k: asked[k] for k in ('act', 'caller', 'how', 'digest', 'attempt', 'review')} == dict(
        act='asked', caller=OFFICER, how=how, digest=world.candidate.sha256, attempt=2, review=review)
    assert outcome['act'] == 'outcome' and outcome['exit'] == 0 and outcome['outcome'] == said[:retry_caller.OUTCOME_CHARS]
    assert retry_caller.JOURNAL not in os.listdir(world.folder) and claimed(world)


def test_the_first_officer_without_a_valid_review_is_refused_and_claims_nothing(crew, capsys):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    code, said, _ = verb(origin, world.candidate.sha256, approve(world, origin, '3' * 40), capsys)
    assert code == 2 and said.endswith('nothing was claimed or launched'), said
    assert not claimed(world)
    assert [entry['act'] for entry in journal(origin)] == ['asked', 'outcome']


@pytest.mark.parametrize('case', ['another-seat', 'another-seat-qd-seat-unset', 'claimed-without-session',
                                  'claimed-in-another-session', 'a-peer-ships-seat', 'a-tended-actor'])
@pytest.mark.parametrize('attempt', [2, 3])
def test_every_other_caller_is_refused_before_anything_is_claimed_or_recorded(crew, capsys, monkeypatch, case, attempt):
    world, origin, runs_in = crew
    if case == 'another-seat':
        runs_in('desk')
    elif case == 'another-seat-qd-seat-unset':
        runs_in('desk', qd_seat=False)  # unsetting QD_SEAT gains nothing
    elif case == 'claimed-without-session':
        runs_in(None)
        monkeypatch.setenv('QD_SEAT', OFFICER)
    elif case == 'claimed-in-another-session':
        runs_in('desk', qd_seat=False)
        monkeypatch.setenv('QD_SEAT', OFFICER)
    elif case == 'a-peer-ships-seat':
        runs_in(OFFICER, qd_seat=False, ship=origin.folder.parent / 'peer')
    else:
        runs_in(None)
        monkeypatch.setattr(tended_access, 'actor', lambda: 'una@peer')  # as admit() reads it, past main's forget()
    review = approve(world, origin, MEND)
    words = ('--attempt', '3') if attempt == 3 else ()
    code, said, err = verb(origin, world.candidate.sha256, review, capsys, *words)
    assert code == 2 and said == '' and retry_caller.REFUSED in err, (said, err)
    assert not claimed(world) and not claimed(world, 3) and journal(origin) == []


def test_two_declared_first_officers_admit_neither(crew, capsys):
    world, origin, runs_in = crew
    text = (origin.folder / 'ship.toml').read_text()
    for key, value in {'harness': 'claude', 'session': 'crew', 'pool': ['subscription'], 'role': 'first-officer'}.items():
        text = shipmod.edit(text, 'seats.second', key, value)
    (origin.folder / 'ship.toml').write_text(text)
    runs_in(OFFICER)
    code, _, err = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    assert code == 2 and 'more than one first-officer seat' in err and not claimed(world)


def test_an_operator_shell_is_unchanged_and_recorded_as_the_operator(crew, capsys):
    world, origin, runs_in = crew
    runs_in(None)
    code, said, _ = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    assert code == 0 and said.startswith('the reviewed retry ended qualified as evidence'), said
    assert [(entry['act'], entry['caller']) for entry in journal(origin)] == [('asked', 'operator'), ('outcome', 'operator')]


def test_the_first_officers_third_attempt_reaches_the_qualifications_own_checks(crew, capsys):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    code, said, _ = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys, '--attempt', '3')
    assert code == 2 and said.startswith('refused: ') and said.endswith('nothing was claimed or launched'), said
    asked, outcome = journal(origin)
    assert (asked['caller'], asked['attempt'], outcome['exit']) == (OFFICER, 3, 2) and not claimed(world, 3)


def test_a_record_that_cannot_be_written_takes_nothing(crew, capsys):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    folder = origin.runtime / 'program-releases' / forms.PROGRAM
    folder.chmod(0o750)  # not the release folder's own mode: the record is refused, and so is the act
    try:
        code, _, err = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    finally:
        folder.chmod(0o700)
    assert code == 2 and 'retry caller record cannot be written' in err and not claimed(world)


def failing_after(monkeypatch):
    """Every outcome line fails to be written; the line before the act is written as ever."""
    real = retry_caller.record

    def record(ship, program, entry, *, journal=retry_caller.JOURNAL):
        if entry.get('act') == 'outcome':
            raise shipmod.ShipError('the retry caller record cannot be written (OSError); nothing was taken')
        return real(ship, program, entry, journal=journal)
    monkeypatch.setattr(retry_caller, 'record', record)


def unrecorded_once(origin, err):
    """The act's outcome line is missing, the fixed warning said it once, with no error text and no false refusal."""
    assert err.count(retry_caller.UNRECORDED_WARNING) == 1, err
    assert 'nothing was taken' not in err and 'OSError' not in err, err
    assert [entry['act'] for entry in journal(origin)] == ['asked']


@pytest.mark.parametrize('case', ['evidence', 'refused', 'deferred', 'held'])
def test_an_outcome_that_cannot_be_recorded_keeps_the_retrys_own_answer_and_code(crew, setup, capsys, monkeypatch,
                                                                                   case):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    review = approve(world, origin, '3' * 40 if case == 'refused' else MEND)
    if case == 'held':
        from types import SimpleNamespace
        from tests.unit.test_claude_qualification_retry import FailingStart
        setup[2].kind = lambda world: FailingStart(SimpleNamespace(**{**vars(world),
                                                                      'folder': world.folder / forms.RETRY_FOLDER}))
    failing_after(monkeypatch)
    lock = None
    if case == 'deferred':
        import fcntl
        lock = os.open(world.folder.parent / 'attempt.lock', os.O_RDWR)
        fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        code, said, err = verb(origin, world.candidate.sha256, review, capsys)
    finally:
        if lock is not None:
            os.close(lock)
    expected = {'evidence': (0, 'the reviewed retry ended qualified as evidence'), 'refused': (2, 'refused: '),
                'deferred': (3, 'not started: qualification already running'),
                'held': (1, 'the reviewed retry held at baseline start')}[case]
    assert (code, said[:len(expected[1])]) == expected, (said, err)
    unrecorded_once(origin, err)
    assert claimed(world) == (case in ('evidence', 'held')), 'the act itself was taken, or refused, as its answer says'


def test_an_outcome_that_cannot_be_recorded_keeps_the_acts_own_error(crew, capsys, monkeypatch):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    review = approve(world, origin, MEND)
    from quarterdeck.harness import claude_qualification as qualification
    failure = RuntimeError('synthetic act failure')

    def raising(*args, **kwargs):
        raise failure
    monkeypatch.setattr(qualification, 'retry', raising)
    failing_after(monkeypatch)
    with pytest.raises(RuntimeError) as raised:
        cli.main(['--ship', str(origin.folder), 'release-qualify-claude-retry', world.candidate.sha256,
                  '--review', review])
    assert raised.value is failure, 'the act\'s own exception, never the record\'s'
    unrecorded_once(origin, capsys.readouterr().err)


def test_an_acts_own_ship_error_stands_when_its_outcome_cannot_be_recorded(crew, capsys, monkeypatch):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    review = approve(world, origin, MEND)
    from quarterdeck.harness import claude_qualification as qualification

    def raising(*args, **kwargs):
        raise shipmod.ShipError('synthetic act refusal')
    monkeypatch.setattr(qualification, 'retry', raising)
    failing_after(monkeypatch)
    code, said, err = verb(origin, world.candidate.sha256, review, capsys)
    assert code == 2 and said == '' and 'synthetic act refusal' in err, err
    unrecorded_once(origin, err)


def test_an_ordinary_retry_records_both_lines_and_raises_no_alert(crew, capsys, monkeypatch):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    code, said, err = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    assert code == 0 and retry_caller.UNRECORDED_WARNING not in err, err
    asked, outcome = journal(origin)
    assert asked['pid'] == outcome['pid'] == os.getpid() and isinstance(asked['start'], str)
    assert outcome['start'] == asked['start'] and outcome['exit'] == 0
    monkeypatch.setattr(retry_caller, '_ended', lambda entry: True)
    assert retry_caller.unrecorded(origin, forms.PROGRAM, journal=retry_caller.JOURNAL) == []


def alerts(origin):
    return retry_caller.unrecorded(origin, forms.PROGRAM, journal=retry_caller.JOURNAL)


@pytest.mark.parametrize('later', ['spent-refusal', 'refused-review', 'deferred', 'raised', 'unknown'])
def test_an_unrecorded_retry_stays_alerted_whatever_another_invocation_of_it_records(crew, capsys, monkeypatch,
                                                                                      later):
    """Each outcome line pairs only with its own asked line: another invocation for the same digest and attempt can be
    refused before any settlement, deferred, raise, or leave the result unknown, and settles nothing of the first."""
    world, origin, runs_in = crew
    runs_in(OFFICER)
    digest = world.candidate.sha256
    with monkeypatch.context() as patch:  # a deferral needs an attempt still unclaimed: the first is refused then
        failing_after(patch)
        verb(origin, digest, approve(world, origin, '3' * 40 if later == 'deferred' else MEND), capsys)
    assert alerts(origin) == [], 'its own process still runs: the act may still be settling'
    with monkeypatch.context() as patch:
        patch.setattr(retry_caller, '_ended', lambda entry: True)
        assert alerts(origin) == [retry_caller.UNRECORDED]
    assert digest not in retry_caller.UNRECORDED and OFFICER not in retry_caller.UNRECORDED

    from quarterdeck.harness import claude_qualification as qualification
    review = approve(world, origin, '3' * 40 if later == 'refused-review' else MEND)
    lock = None
    def raising(*args, **kwargs):
        raise RuntimeError('synthetic act failure')

    def unknown(*args, **kwargs):  # claimed, its result not known: exit 1
        return qualification.Result('interrupted', 'synthetic stage', ('synthetic detail',))
    if later in ('raised', 'unknown'):
        monkeypatch.setattr(qualification, 'retry', raising if later == 'raised' else unknown)
    elif later == 'deferred':
        import fcntl
        lock = os.open(world.folder.parent / 'attempt.lock', os.O_RDWR)
        fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        if later == 'raised':
            with pytest.raises(RuntimeError):
                cli.main(['--ship', str(origin.folder), 'release-qualify-claude-retry', digest, '--review', review])
        else:
            code, said, _ = verb(origin, digest, review, capsys)
            expected = {'spent-refusal': (2, 'already claimed'), 'refused-review': (2, 'refused: '),
                        'deferred': (3, 'not started: '), 'unknown': (1, 'result is not known')}[later]
            assert code == expected[0] and expected[1] in said, said
    finally:
        if lock is not None:
            os.close(lock)
    first, second = journal(origin)[0], journal(origin)[1:]
    assert [entry['act'] for entry in second] == ['asked', 'outcome'], 'the later invocation recorded its own outcome'
    assert (second[0]['digest'], second[0]['attempt']) == (first['digest'], first['attempt'])
    monkeypatch.setattr(retry_caller, '_ended', lambda entry: True)
    assert alerts(origin) == [retry_caller.UNRECORDED], 'only its own outcome line settles the first invocation'


def test_a_rerun_whose_outcome_also_fails_leaves_the_alert(crew, capsys, monkeypatch):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    failing_after(monkeypatch)
    for _ in range(2):
        verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    monkeypatch.setattr(retry_caller, '_ended', lambda entry: True)
    assert alerts(origin) == [retry_caller.UNRECORDED]


def test_an_old_line_without_its_start_alerts_only_once_its_pid_has_ended(crew, monkeypatch):
    _, origin, _ = crew
    path = origin.runtime / 'program-releases' / forms.PROGRAM / retry_caller.JOURNAL
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps({'act': 'asked', 'pid': os.getpid(), 'digest': 'd', 'attempt': 2}) + '\n')
    assert alerts(origin) == [], 'its pid still runs: an old line is read without a start, as before'
    path.write_text(json.dumps({'act': 'asked', 'pid': -1, 'digest': 'd', 'attempt': 2}) + '\n')
    assert alerts(origin) == [retry_caller.UNRECORDED]


class Unreachable:
    """A standard error that is gone by the time the warning is written: qd's own earlier lines still reach it."""
    def __init__(self, before):
        self.before = before

    def write(self, text):
        if retry_caller.UNRECORDED_WARNING in text:
            raise OSError('synthetic: standard error is gone')
        return self.before.write(text)

    def flush(self):
        return self.before.flush()


def test_a_warning_that_cannot_be_written_masks_neither_the_answer_and_code_nor_the_exception(crew, capsys,
                                                                                              monkeypatch):
    import sys
    world, origin, runs_in = crew
    runs_in(OFFICER)
    failing_after(monkeypatch)
    review = approve(world, origin, '3' * 40)
    with monkeypatch.context() as patch:
        patch.setattr(sys, 'stderr', Unreachable(sys.stderr))
        code = cli.main(['--ship', str(origin.folder), 'release-qualify-claude-retry', world.candidate.sha256,
                         '--review', review])
    assert code == 2 and capsys.readouterr().out.strip().startswith('refused: ')
    from quarterdeck.harness import claude_qualification as qualification
    failure = RuntimeError('synthetic act failure')

    def raising(*args, **kwargs):
        raise failure
    monkeypatch.setattr(qualification, 'retry', raising)
    with monkeypatch.context() as patch:
        patch.setattr(sys, 'stderr', Unreachable(sys.stderr))
        with pytest.raises(RuntimeError) as raised:
            cli.main(['--ship', str(origin.folder), 'release-qualify-claude-retry', world.candidate.sha256,
                      '--review', approve(world, origin, MEND)])
    assert raised.value is failure


def short_writes(monkeypatch, act):
    """os.write appends all but the last bytes of the retry record's line for ``act``; every other write is whole."""
    real = os.write

    def write(fd, data):
        if isinstance(data, bytes) and data.endswith(b'\n') and f'"act": "{act}"'.encode() in data:
            return real(fd, data[:-4])
        return real(fd, data)
    monkeypatch.setattr(os, 'write', write)


def test_a_short_line_before_the_act_takes_nothing(crew, capsys, monkeypatch):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    review = approve(world, origin, MEND)
    short_writes(monkeypatch, 'asked')
    code, _, err = verb(origin, world.candidate.sha256, review, capsys)
    assert code == 2 and 'retry caller record cannot be written' in err and 'nothing was taken' in err, err
    assert not claimed(world)


def test_a_short_line_after_the_act_is_never_read_as_its_outcome(crew, capsys, monkeypatch):
    world, origin, runs_in = crew
    runs_in(OFFICER)
    review = approve(world, origin, MEND)
    short_writes(monkeypatch, 'outcome')
    code, said, err = verb(origin, world.candidate.sha256, review, capsys)
    monkeypatch.undo()
    assert code == 0 and said.startswith('the reviewed retry ended qualified as evidence'), (said, err)
    assert err.count(retry_caller.UNRECORDED_WARNING) == 1 and 'nothing was taken' not in err, err
    assert claimed(world)
    assert alerts(origin) == [retry_caller.UNREADABLE], 'the cut line is never an outcome'


def test_the_ship_status_shows_an_unrecorded_retry_once_and_nothing_of_it(crew, capsys, monkeypatch):
    from quarterdeck import watch
    world, origin, runs_in = crew
    runs_in(OFFICER)
    monkeypatch.setattr(watch, 'seats', lambda *_: [])  # status needs no pane reads

    def failures():
        return watch.status_reading(shipmod.load(origin.folder), None)['facts'].release_failures
    assert retry_caller.UNRECORDED not in failures()
    with monkeypatch.context() as patch:
        failing_after(patch)
        verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    monkeypatch.setattr(retry_caller, '_ended', lambda entry: True)
    shown = failures()
    assert shown.count(retry_caller.UNRECORDED) == 1, shown
    assert not any(world.candidate.sha256 in line or OFFICER in line for line in shown), shown
    with (origin.runtime / 'program-releases' / forms.PROGRAM / retry_caller.PUBLICATIONS).open('a') as stream:
        stream.write(json.dumps({'act': 'asked', 'pid': -1}) + '\n')  # a publication unrecorded too: one alert
    assert failures().count(retry_caller.UNRECORDED) == 1
    with (origin.runtime / 'program-releases' / forms.PROGRAM / retry_caller.JOURNAL).open('a') as stream:
        stream.write('{cut\n')
    assert retry_caller.UNREADABLE in failures()
