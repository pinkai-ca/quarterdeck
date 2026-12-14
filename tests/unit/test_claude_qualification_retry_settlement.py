"""The explicit settlement of a reviewed retry invocation whose outcome line was not written (retry_caller.settle,
claude_qualification.settlement_finding): an operator shell or a systems seat of this ship, in its own session, records
what the attempt's own files prove for that exact invocation, and only its alert clears. Everything less stays open.

Synthetic throughout: the retry CLI's fakes (tests.unit.test_claude_qualification_retry_cli), its first officer's world
(tests.unit.test_claude_qualification_retry_caller), and outcome lines made to fail as that file makes them fail."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import cli, retry_caller, ship as shipmod, tended_access
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_reviewed_publication as reviewed

from tests.integration.test_claude_qualification_retry_installed import approve
from tests.unit.test_claude_qualification_retry import FailingStart
from tests.unit.test_claude_qualification_retry_caller import (  # noqa: F401  (the fixtures)
    MEND, OFFICER, claimed, crew, failing_after, journal, setup, verb)

SYSTEMS = 'spock'


@pytest.fixture
def world(crew, setup, monkeypatch):
    """The first officer's world with a systems seat declared beside it."""
    world, origin, runs_in = crew
    text = (origin.folder / 'ship.toml').read_text()
    for key, value in {'harness': 'claude', 'session': 'crew', 'pool': ['subscription'], 'role': 'systems'}.items():
        text = shipmod.edit(text, f'seats.{SYSTEMS}', key, value)
    (origin.folder / 'ship.toml').write_text(text)
    return SimpleNamespace(world=world, origin=origin, runs_in=runs_in, transport=setup[2], digest=world.candidate.sha256)


def record_path(w):
    return w.origin.runtime / 'program-releases' / forms.PROGRAM / retry_caller.JOURNAL


def alerts(w):
    return retry_caller.unrecorded(w.origin, forms.PROGRAM, journal=retry_caller.JOURNAL)


def holding(w):
    w.transport.kind = lambda world: FailingStart(SimpleNamespace(**{**vars(world),
                                                                    'folder': world.folder / forms.RETRY_FOLDER}))


def unrecorded_invocation(w, capsys, monkeypatch, *, review=None, attempt=2):
    """One invocation by the first officer whose outcome line fails; its asked line, as recorded."""
    w.runs_in(OFFICER)
    review = review or approve(w.world, w.origin, MEND)
    before = len(journal(w.origin))
    with monkeypatch.context() as patch:
        failing_after(patch)
        verb(w.origin, w.digest, review, capsys, *(('--attempt', '3') if attempt == 3 else ()))
    asked = journal(w.origin)[before:]
    assert [entry['act'] for entry in asked] == ['asked']
    return asked[0]


def settle(w, capsys, asked, found, *, start=..., pid=None, review=None, attempt=None, digest=None):
    start = asked.get('start') if start is ... else start
    words = ['--ship', str(w.origin.folder), 'release-settle-claude-retry', digest or asked['digest'],
             '--attempt', str(attempt or asked['attempt']), '--review', review or asked['review'],
             '--pid', str(pid if pid is not None else asked['pid']),
             *(('--no-start',) if start is None else ('--start', start)), '--found', found]
    code = cli.main(words)
    captured = capsys.readouterr()
    return code, captured.out.strip(), captured.err.strip()


def ended(monkeypatch):
    monkeypatch.setattr(retry_caller, '_ended', lambda entry: True)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


@pytest.mark.parametrize('found', ['held', 'evidence', 'unclaimed'])
def test_an_operator_settles_an_ended_invocation_with_what_its_files_prove(world, capsys, monkeypatch, found):
    w = world
    if found == 'held':
        holding(w)
    review = approve(w.world, w.origin, '3' * 40) if found == 'unclaimed' else None  # refused before any claim
    asked = unrecorded_invocation(w, capsys, monkeypatch, review=review)
    assert claimed(w.world) == (found != 'unclaimed')
    ended(monkeypatch)
    assert alerts(w) == [retry_caller.UNRECORDED]
    history = record_path(w).read_bytes()
    w.runs_in(None)
    code, said, err = settle(w, capsys, asked, found)
    assert code == 0 and said.startswith(f'settled: that invocation is recorded as {found}'), (said, err)
    assert alerts(w) == []
    assert record_path(w).read_bytes().startswith(history), 'every earlier line is kept, byte for byte'
    settled = journal(w.origin)[-1]
    folder = w.world.folder / forms.RETRY_FOLDER
    assert {key: settled[key] for key in ('act', 'pid', 'start', 'digest', 'attempt', 'review', 'caller', 'found')} == {
        'act': 'settled', 'pid': asked['pid'], 'start': asked['start'], 'digest': w.digest, 'attempt': 2,
        'review': asked['review'], 'caller': 'operator', 'found': found}
    assert (settled['started_sha256'], settled['result_sha256']) == (sha(folder / 'started.json'),
                                                                    sha(folder / 'result.json'))


@pytest.mark.parametrize('qd_seat', [True, False], ids=['qd-seat-set', 'qd-seat-unset'])
def test_a_systems_seat_in_its_own_session_settles(world, capsys, monkeypatch, qd_seat):
    w = world
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    ended(monkeypatch)
    w.runs_in(SYSTEMS, qd_seat=qd_seat)
    code, said, err = settle(w, capsys, asked, 'evidence')
    assert code == 0 and journal(w.origin)[-1]['caller'] == SYSTEMS, (said, err)


def test_any_declared_systems_seat_settles_with_no_uniqueness_condition(world, capsys, monkeypatch):
    w = world
    text = (w.origin.folder / 'ship.toml').read_text()
    for key, value in {'harness': 'claude', 'session': 'crew', 'pool': ['subscription'], 'role': 'systems'}.items():
        text = shipmod.edit(text, 'seats.second-systems', key, value)
    (w.origin.folder / 'ship.toml').write_text(text)
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    ended(monkeypatch)
    w.runs_in('second-systems')
    assert settle(w, capsys, asked, 'evidence')[0] == 0


@pytest.mark.parametrize('case', ['first-officer', 'another-seat', 'another-seat-qd-seat-unset',
                                  'claimed-without-session', 'a-peer-ships-systems-seat', 'a-tended-actor'])
def test_every_other_caller_is_refused_before_anything_is_read_or_written(world, capsys, monkeypatch, case):
    w = world
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    ended(monkeypatch)
    history = record_path(w).read_bytes()
    if case == 'first-officer':
        w.runs_in(OFFICER)
    elif case == 'another-seat':
        w.runs_in('desk')
    elif case == 'another-seat-qd-seat-unset':
        w.runs_in('desk', qd_seat=False)
    elif case == 'claimed-without-session':
        w.runs_in(None)
        monkeypatch.setenv('QD_SEAT', SYSTEMS)
    elif case == 'a-peer-ships-systems-seat':
        w.runs_in(SYSTEMS, qd_seat=False, ship=w.origin.folder.parent / 'peer')
    else:
        w.runs_in(None)
        monkeypatch.setattr(tended_access, 'actor', lambda: 'spock@peer')
    code, said, err = settle(w, capsys, asked, 'evidence')
    assert code == 2 and said == '' and retry_caller.SETTLE_REFUSED in err, (said, err)
    assert record_path(w).read_bytes() == history and alerts(w) == [retry_caller.UNRECORDED]


@pytest.mark.parametrize('wrong', ['found', 'pid', 'start', 'no-start', 'review', 'attempt'])
def test_a_settlement_that_does_not_match_the_invocation_and_its_files_is_refused(world, capsys, monkeypatch, wrong):
    w = world
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    ended(monkeypatch)
    history = record_path(w).read_bytes()
    w.runs_in(None)
    other = approve(w.world, w.origin, MEND)
    change = {'found': dict(found='held'), 'pid': dict(pid=asked['pid'] + 1), 'start': dict(start='1'),
              'no-start': dict(start=None), 'review': dict(review=other), 'attempt': dict(attempt=3)}[wrong]
    code, said, err = settle(w, capsys, asked, change.pop('found', 'evidence'), **change)
    assert code == 2 and said == '' and 'nothing was settled' in err, (said, err)
    assert record_path(w).read_bytes() == history and alerts(w) == [retry_caller.UNRECORDED]


def test_a_process_that_still_runs_is_never_settled(world, capsys, monkeypatch):
    w = world
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    w.runs_in(None)
    code, _, err = settle(w, capsys, asked, 'evidence')
    assert code == 2 and 'still runs' in err and journal(w.origin)[-1]['act'] == 'asked'


def test_a_second_settlement_finds_the_invocation_settled(world, capsys, monkeypatch):
    w = world
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    ended(monkeypatch)
    w.runs_in(None)
    assert settle(w, capsys, asked, 'evidence')[0] == 0
    code, _, err = settle(w, capsys, asked, 'evidence')
    assert code == 2 and 'no invocation without an outcome matches' in err
    assert [entry['act'] for entry in journal(w.origin)] == ['asked', 'settled']


def test_a_settlement_waits_for_no_one_while_the_attempt_lock_is_held(world, capsys, monkeypatch):
    """Serialized by the attempt lock: one that finds it held writes nothing."""
    w = world
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    ended(monkeypatch)
    w.runs_in(None)
    lock = os.open(w.world.folder.parent / 'attempt.lock', os.O_RDWR)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, _, err = settle(w, capsys, asked, 'evidence')
    finally:
        os.close(lock)
    assert code == 2 and 'holds its lock' in err and journal(w.origin)[-1]['act'] == 'asked'


def test_a_different_invocation_of_the_same_digest_and_attempt_settles_nothing_of_the_first(world, capsys,
                                                                                            monkeypatch):
    w = world
    first = unrecorded_invocation(w, capsys, monkeypatch)
    w.runs_in(OFFICER)
    code, said, _ = verb(w.origin, w.digest, approve(w.world, w.origin, MEND), capsys)  # its own outcome recorded
    assert code == 2 and 'already claimed' in said
    later = journal(w.origin)[-2]
    assert (later['digest'], later['attempt']) == (first['digest'], first['attempt'])
    ended(monkeypatch)
    assert alerts(w) == [retry_caller.UNRECORDED]
    w.runs_in(None)
    history = record_path(w).read_bytes()
    code, _, err = settle(w, capsys, later, 'evidence')  # its outcome is recorded, and the claim is the first's
    assert code == 2 and 'nothing was settled' in err and record_path(w).read_bytes() == history, err
    code, _, err = settle(w, capsys, first, 'evidence', review=later['review'])
    assert code == 2 and 'nothing was settled' in err
    assert alerts(w) == [retry_caller.UNRECORDED]
    assert settle(w, capsys, first, 'evidence')[0] == 0 and alerts(w) == []


def test_a_settlement_clears_only_its_own_invocations_alert(world, capsys, monkeypatch):
    w = world
    first = unrecorded_invocation(w, capsys, monkeypatch)
    second = unrecorded_invocation(w, capsys, monkeypatch)  # refused as spent: its outcome unrecorded too
    ended(monkeypatch)
    w.runs_in(None)
    assert settle(w, capsys, first, 'evidence')[0] == 0
    assert alerts(w) == [retry_caller.UNRECORDED], 'the second invocation is still unsettled'
    code, _, err = settle(w, capsys, second, 'evidence')
    assert code == 2 and "names another candidate, attempt or review" in err, 'the claim is the first invocation\'s'
    assert alerts(w) == [retry_caller.UNRECORDED]


def test_a_claim_of_another_review_leaves_an_unclaimed_finding_open(world, capsys, monkeypatch):
    w = world
    refused = unrecorded_invocation(w, capsys, monkeypatch, review=approve(w.world, w.origin, '3' * 40))
    w.runs_in(OFFICER)
    assert verb(w.origin, w.digest, approve(w.world, w.origin, MEND), capsys)[0] == 0  # another invocation claims
    ended(monkeypatch)
    w.runs_in(None)
    for found in ('unclaimed', 'evidence'):
        code, _, err = settle(w, capsys, refused, found)
        assert code == 2 and 'nothing was settled' in err, err
    assert alerts(w) == [retry_caller.UNRECORDED]


def overwrite(path, data):
    """Replace a saved file's bytes and keep its own mode, so that only its content is wrong."""
    mode = path.stat().st_mode & 0o777
    path.chmod(0o600)
    path.write_bytes(data)
    path.chmod(mode)


@pytest.mark.parametrize('case', ['claimed-without-result', 'result-unreadable', 'ticket-unreadable',
                                  'files-without-claim', 'first-attempt-unreadable', 'evidence-unproved'])
def test_files_that_do_not_prove_an_outcome_leave_the_alert_standing(world, capsys, monkeypatch, case):
    w = world
    if case in ('result-unreadable', 'ticket-unreadable'):
        holding(w)
    review = approve(w.world, w.origin, '3' * 40) if case == 'files-without-claim' else None
    asked = unrecorded_invocation(w, capsys, monkeypatch, review=review)
    folder = w.world.folder / forms.RETRY_FOLDER
    found = 'evidence'
    if case == 'claimed-without-result':
        (folder / 'result.json').unlink()
    elif case == 'result-unreadable':
        overwrite(folder / 'result.json', b'{cut')
        found = 'held'
    elif case == 'ticket-unreadable':
        overwrite(sorted(path for path in folder.iterdir() if len(path.name) == 7 and path.name[:2].isdigit())[0],
                  b'{cut')
        found = 'held'
    elif case == 'files-without-claim':
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / 'stray.json').write_text('{}')
        found = 'unclaimed'
    elif case == 'first-attempt-unreadable':
        overwrite(w.world.folder / 'result.json', b'{cut')
    else:
        result = json.loads((folder / 'result.json').read_text())
        overwrite(folder / 'result.json', forms.canonical({**result, 'admission': '0' * 64}))
    ended(monkeypatch)
    history = record_path(w).read_bytes()
    w.runs_in(None)
    code, said, err = settle(w, capsys, asked, found)
    assert code == 2 and said == '' and 'nothing was settled' in err, (said, err)
    assert record_path(w).read_bytes() == history and alerts(w) == [retry_caller.UNRECORDED]


def write_record(w, *lines):
    record_path(w).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with record_path(w).open('a') as stream:
        for line in lines:
            stream.write(json.dumps(line, sort_keys=True) + '\n')


def legacy(w, review, pid=-1):
    return {'act': 'asked', 'caller': 'operator', 'how': 'synthetic', 'digest': w.digest, 'attempt': 2,
            'review': review, 'pid': pid}


def test_a_unique_ended_legacy_invocation_settles_with_no_start_and_never_with_one(world, capsys, monkeypatch):
    w = world
    review = approve(w.world, w.origin, '3' * 40)
    write_record(w, legacy(w, review))
    w.runs_in(None)
    assert alerts(w) == [retry_caller.UNRECORDED]
    code, _, err = settle(w, capsys, legacy(w, review), 'unclaimed', start='1')
    assert code == 2 and 'nothing was settled' in err
    code, said, err = settle(w, capsys, legacy(w, review), 'unclaimed', start=None)
    assert code == 0 and alerts(w) == [], (said, err)
    assert journal(w.origin)[-1]['start'] is None


def test_two_legacy_invocations_of_one_identity_are_both_kept_and_neither_is_settled_alone(world, capsys):
    w = world
    review = approve(w.world, w.origin, '3' * 40)
    write_record(w, legacy(w, review), legacy(w, review))
    w.runs_in(None)
    code, _, err = settle(w, capsys, legacy(w, review), 'unclaimed', start=None)
    assert code == 2 and 'more than one invocation matches' in err
    write_record(w, {**legacy(w, review), 'act': 'outcome', 'exit': 2})  # closes the latest of the two only
    assert alerts(w) == [retry_caller.UNRECORDED]
    assert settle(w, capsys, legacy(w, review), 'unclaimed', start=None)[0] == 0 and alerts(w) == []


def test_an_outcome_pairs_only_with_its_own_whole_identity(world):
    w = world
    review, other = approve(w.world, w.origin, MEND), approve(w.world, w.origin, '3' * 40)
    asked = {**legacy(w, review), 'start': 'synthetic-start'}
    write_record(w, asked, {**asked, 'review': other, 'act': 'outcome', 'exit': 2},
                 {**asked, 'attempt': 3, 'act': 'outcome', 'exit': 2},
                 {**asked, 'digest': 'f' * 64, 'act': 'settled'})
    assert alerts(w) == [retry_caller.UNRECORDED]
    write_record(w, {**asked, 'act': 'outcome', 'exit': 0})
    assert alerts(w) == []


def test_a_settled_invocation_is_still_no_recorded_success_for_the_publication(world, capsys, monkeypatch):
    w = world
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    ended(monkeypatch)
    w.runs_in(None)
    assert settle(w, capsys, asked, 'evidence')[0] == 0
    with pytest.raises(reviewed.Held):
        reviewed._invocation(shipmod.load(w.origin.folder), w.digest, 2, asked['review'])


def test_the_publication_records_alert_rule_is_unchanged(world):
    w = world
    path = w.origin.runtime / 'program-releases' / forms.PROGRAM / retry_caller.PUBLICATIONS
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    asked = {'act': 'asked', 'verb': 'publish', 'pid': -1, 'start': 'synthetic'}
    path.write_text(json.dumps(asked) + '\n' + json.dumps({**asked, 'act': 'settled'}) + '\n')
    assert retry_caller.unrecorded(w.origin, forms.PROGRAM) == [retry_caller.UNRECORDED], 'no settlement there'
    with path.open('a') as stream:
        stream.write(json.dumps({'act': 'outcome', 'pid': -1, 'start': 'synthetic'}) + '\n')
    assert retry_caller.unrecorded(w.origin, forms.PROGRAM) == [], 'paired by its process alone, as before'


def test_the_ship_status_clears_once_the_invocation_is_settled(world, capsys, monkeypatch):
    from quarterdeck import watch
    w = world
    asked = unrecorded_invocation(w, capsys, monkeypatch)
    ended(monkeypatch)
    monkeypatch.setattr(watch, 'seats', lambda *_: [])

    def failures():
        return watch.status_reading(shipmod.load(w.origin.folder), None)['facts'].release_failures
    assert failures().count(retry_caller.UNRECORDED) == 1
    w.runs_in(None)
    assert settle(w, capsys, asked, 'evidence')[0] == 0
    assert retry_caller.UNRECORDED not in failures()
