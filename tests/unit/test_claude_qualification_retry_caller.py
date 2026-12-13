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
