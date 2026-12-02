"""One certain start's attempt and decision (start_attempt): made-up files in the test's own folder, nothing else."""
from __future__ import annotations

import json
import os
import stat
import threading

import pytest

from quarterdeck import start_attempt as sa, trusted_files


@pytest.fixture
def trusted(tmp_path):
    folder = tmp_path / 'trusted' / 'worker-1'
    folder.mkdir(parents=True, mode=0o700)
    return folder


from quarterdeck.seat import process_start

LIVE = (os.getpid(), process_start(os.getpid()))  # this test's own process: a 'go' whose program still runs


def launch(trusted, pid=None, notice=None, at='2026-12-01T00:00:00+00:00'):
    """A made-up launch record with its identity (pane, pid, start, at); its identity back. By default its process is
    this test's own, which runs; another pid is a made-up process that has ended."""
    pid, start = LIVE if pid is None else (pid, '99')
    data = dict(pane='%1', pid=pid, start=start, at=at, notice=notice)
    (trusted / trusted_files.LAUNCH).write_text(json.dumps(data) + '\n')
    return sa.identity_of(data)


def go_facts(identity):
    pane, pid, start, at = identity if identity else ('%1', *LIVE, '2026-12-01T00:00:00+00:00')
    return dict(launch='digest', pane=pane, pid=pid, start=start, at=at, boot=sa.boot_id())


def test_an_attempt_is_made_whole_private_and_named_latest(trusted):
    one = sa.begin(trusted, 'worker-1', server=None, copy='c', command=b'["true"]')
    assert len(one.id) == 32 and sa.latest(trusted).id == one.id
    assert stat.S_IMODE(os.stat(one.path / sa.COMMAND).st_mode) == 0o600
    assert one.attempt()['seat'] == 'worker-1' and one.decision() is None
    two = sa.begin(trusted, 'worker-1', server=None, copy='c', command=b'[]')
    assert two.id != one.id and sa.latest(trusted).id == two.id


def test_the_first_decision_is_never_replaced(trusted):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    assert one.decide(sa.GO, go_facts(None))['word'] == sa.GO
    assert one.decide(sa.CANCEL)['word'] == sa.GO, 'cancel after go meets go'
    two = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    assert two.decide(sa.CANCEL)['word'] == sa.CANCEL
    assert two.decide(sa.GO, go_facts(None))['word'] == sa.CANCEL, 'go after cancel meets cancel'


def test_go_and_cancel_made_at_the_same_moment_give_one_decision(trusted):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    seen, start = [], threading.Barrier(16)

    def make(word):
        start.wait()
        seen.append(one.decide(word, go_facts(None) if word == sa.GO else None)['word'])
    threads = [threading.Thread(target=make, args=(sa.GO if i % 2 else sa.CANCEL,)) for i in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(seen)) == 1 and one.decision()['word'] == seen[0]
    assert sorted(name for name in os.listdir(one.path) if name.startswith('.')) == [], 'no leftover word files'


def test_a_late_wake_up_after_its_folder_went_makes_no_decision(trusted):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    import shutil
    shutil.rmtree(one.path)
    with pytest.raises(FileNotFoundError):
        one.decide(sa.GO, go_facts(None))
    assert not one.path.exists()


@pytest.mark.parametrize('how', ['garbage', 'link', 'other attempt', 'no facts'])
def test_a_damaged_decision_is_damaged(trusted, how):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    target = one.path / sa.DECISION
    if how == 'garbage':
        target.write_text('{not json')
    elif how == 'link':
        (one.path / 'elsewhere').write_text(json.dumps(dict(version=1, word='cancel', attempt=one.id)))
        target.symlink_to(one.path / 'elsewhere')
    elif how == 'other attempt':
        target.write_text(json.dumps(dict(version=1, word='cancel', attempt='0' * 32)))
    else:
        target.write_text(json.dumps(dict(version=1, word='go', attempt=one.id)))
    with pytest.raises(sa.Damaged):
        one.decision()


def test_settle_cancels_an_undecided_attempt_so_it_can_never_go(trusted):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'["true"]')
    assert sa.settle(trusted) == []
    assert one.decision()['word'] == sa.CANCEL and not (one.path / sa.COMMAND).exists()
    assert one.decide(sa.GO, go_facts(None))['word'] == sa.CANCEL


def test_settle_reads_a_go_by_its_launch(trusted):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    identity = launch(trusted)
    one.decide(sa.GO, go_facts(identity))
    assert sa.settle(trusted) == [], 'the launch on file is its own'
    launch(trusted, notice='updated in place by qd')
    assert sa.settle(trusted) == [], 'an update in place keeps its identity'
    launch(trusted, at='2026-12-01T01:00:00+00:00')
    [hold] = sa.settle(trusted)
    assert 'no longer the one on file' in hold
    (trusted / trusted_files.LAUNCH).unlink()
    [hold] = sa.settle(trusted)
    assert 'missing without its retirement' in hold
    one.mark_retired('digest', identity)
    assert sa.settle(trusted) == [], 'retired by proof: settled'


@pytest.mark.parametrize('decided', [False, True])
def test_a_later_boot_settles_an_attempt_whatever_it_decided(trusted, monkeypatch, decided):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    if decided:
        one.decide(sa.GO, go_facts(None))  # its launch lost in a power cut
    monkeypatch.setattr(sa, 'boot_id', lambda: 'a later boot')
    assert sa.settle(trusted) == []
    assert (one.decision() is None) == (not decided), 'a later boot links nothing: it only settles'


def test_an_unreadable_boot_settles_nothing_by_boot(trusted, monkeypatch):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    one.decide(sa.GO, go_facts(None))
    monkeypatch.setattr(sa, 'boot_id', lambda: None)
    assert len(sa.settle(trusted)) == 1


def test_an_attempt_folder_with_no_record_was_never_opened_and_is_cancelled(trusted):
    base = sa.folder(trusted)
    base.mkdir(mode=0o700)
    bare = base / ('f' * 32)
    bare.mkdir(mode=0o700)
    assert sa.settle(trusted) == []
    assert sa.Attempt(bare).decision()['word'] == sa.CANCEL


def test_a_damaged_record_holds(trusted):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    (one.path / sa.ATTEMPT).unlink()
    (one.path / sa.ATTEMPT).write_text('{broken')
    [hold] = sa.settle(trusted)
    assert one.id[:8] in hold


def test_prune_removes_only_what_is_settled_for_good_after_a_newer_go(trusted):
    cancelled = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    cancelled.decide(sa.CANCEL)
    retired = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    old = launch(trusted, pid=1)
    retired.decide(sa.GO, go_facts(old))
    retired.mark_retired('digest', old)
    damaged = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    (damaged.path / sa.DECISION).write_text('{broken')
    newest = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    assert sa.prune(trusted, newest) == [], 'nothing goes before the newest has its go'
    newest.decide(sa.GO, go_facts(launch(trusted, pid=2)))
    assert sorted(sa.prune(trusted, newest)) == sorted([cancelled.id, retired.id])
    assert damaged.path.exists() and newest.path.exists()


def test_the_command_is_taken_once(trusted):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'["synthetic"]')
    assert one.take_command() == b'["synthetic"]' and one.take_command() is None


@pytest.mark.parametrize('on_file', ['missing', 'another'])
def test_a_go_whose_program_ended_and_whose_record_is_not_on_file_is_retired(trusted, on_file):
    """Fix 3: after a rollback, older code retires without the mark. A 'go' whose process (its pid and start) has
    ended reads as retired, by the same proof a retirement rests on; its program still running, it holds."""
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    ended = launch(trusted, pid=2 ** 22 + 7)  # a made-up process, not running
    one.decide(sa.GO, go_facts(ended))
    (trusted / trusted_files.LAUNCH).unlink()
    if on_file == 'another':
        launch(trusted, at='2026-12-01T02:00:00+00:00')  # a record no attempt names: an old one
    assert sa.settle(trusted) == []
    assert one.retired()['identity'] == list(ended)
    alive = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')
    alive.decide(sa.GO, go_facts(launch(trusted, at='2026-12-01T03:00:00+00:00')))
    (trusted / trusted_files.LAUNCH).unlink()
    [hold] = sa.settle(trusted)
    assert 'missing without its retirement' in hold, 'its program runs: it still holds'


def test_the_lines_are_the_desks_words_exactly():
    """G1 to G5 as the desk gave them: the seat's name, then ': ' or ' held: ', then the line."""
    assert 'SEAT' + sa.NOT_DECIDED == 'SEAT: its start is recorded but not yet given its go; nothing is typed into it'
    assert 'SEAT' + sa.NOT_CANCELLED == ('SEAT held: an earlier start of it was cut short before it was given its go, '
                                         'and could not be cancelled; nothing was started')
    assert 'SEAT' + sa.UNREADABLE == ('SEAT held: the record of an earlier start of it cannot be read; nothing more '
                                      'is started')
    assert 'SEAT' + sa.CANCELLED == 'SEAT: its undecided start was cancelled; it never started'
    assert 'SEAT' + sa.MISMATCHED == ('SEAT held: an earlier start of it was given its go, but its launch record does '
                                      'not match; a program of it may be running; nothing more is started')


def test_a_cut_start_that_cannot_be_cancelled_holds_with_g2(trusted, monkeypatch):
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=b'[]')

    def unwritable(self, word, facts=None):
        raise PermissionError('synthetic: its folder cannot be written')
    monkeypatch.setattr(sa.Attempt, 'decide', unwritable)
    [hold] = sa.settle(trusted)
    assert hold == f'{sa.NOT_CANCELLED} ({one.id[:8]}: PermissionError)'
