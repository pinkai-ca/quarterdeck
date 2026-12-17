"""Generated: every child observed while a seat's sandbox ends joins the survivor check, by pid and start, in the end
of a teardown (jail_end.end) and in its hold's retry (jail_end.retry). A child first seen during the shutdown that ends
leaves the teardown clean; one that survives holds; a pid the system gave to another process (another start) is never
the same; a repeated retry keeps every survivor it saw, and the held identities are never changed by the kill itself.
A stand-in process table only: nothing real is ever signalled.
"""
from __future__ import annotations

import json
import signal
from types import SimpleNamespace

import pytest

from quarterdeck import jail_end, trusted_files, write_bound


class Table:
    """A process table: pid -> [parent, start, alive, survives]. A hook may fork a child on a given read."""

    def __init__(self):
        self.rows, self.reads, self.forks, self.signalled, self.reuse = {}, 0, {}, [], None
        self.signals = []  # (pid, signal, the read it followed): every os.kill call, in order

    def add(self, pid, parent, start, *, survives=False):
        self.rows[pid] = [parent, start, True, survives]

    def processes(self):
        self.reads += 1
        for pid, parent, start, survives in self.forks.pop(self.reads, ()):
            self.add(pid, parent, start, survives=survives)
        if self.reuse is not None and self.reads >= self.reuse[0]:
            _, pid, start = self.reuse  # the pid now names another process, with another start, that runs on
            self.rows[pid] = [1, start, True, True]
        return {pid: (row[0], row[1], ['synthetic']) for pid, row in self.rows.items() if row[2]}

    def state(self, pid):
        row = self.rows.get(pid)
        return 'S' if row is not None and row[2] else 'X'

    def kill(self, pid, sig):
        self.signalled.append(pid)
        self.signals.append((pid, sig, self.reads))
        row = self.rows.get(pid)
        if row is not None and not row[3]:
            row[2] = False


@pytest.fixture
def table(monkeypatch):
    found = Table()
    monkeypatch.setattr(write_bound, '_processes', found.processes)
    monkeypatch.setattr(write_bound, '_state', found.state)
    monkeypatch.setattr(write_bound.os, 'kill', found.kill)
    monkeypatch.setattr(write_bound.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(jail_end, 'live_roots', lambda *args: None)  # no orphans: the tree alone
    return found


def seat(tmp_path):
    return SimpleNamespace(name='seat-fern', ship=SimpleNamespace(runtime=tmp_path), tmux=None, trusted=tmp_path)


def test_an_early_child_that_ends_leaves_the_teardown_clean(tmp_path, table):
    table.add(100, 1, 's100')
    table.add(101, 100, 's101')
    assert jail_end.end(seat(tmp_path), {100: 's100', 101: 's101'}) == {}


def test_a_child_first_seen_during_the_shutdown_that_ends_leaves_it_clean(tmp_path, table):
    table.add(100, 1, 's100')
    table.forks[1] = [(102, 100, 's102', False)]  # forked after the snapshot, seen on the kill's first read
    assert jail_end.end(seat(tmp_path), {100: 's100'}) == {}
    assert 102 in table.signalled, 'the late child was ended by pid and its own start'


def test_a_child_first_seen_during_the_shutdown_that_survives_holds(tmp_path, table):
    table.add(100, 1, 's100')
    table.forks[1] = [(102, 100, 's102', True)]
    left = jail_end.end(seat(tmp_path), {100: 's100'})
    assert left == {102: 's102'}, 'a survivor the snapshot never named still holds the seat'


def test_a_late_child_seen_only_on_a_later_round_survives_and_holds(tmp_path, table):
    table.add(100, 1, 's100', survives=True)  # the parent outlives one round, so the kill reads again
    table.forks[2] = [(103, 100, 's103', True)]
    left = jail_end.end(seat(tmp_path), {100: 's100'})
    assert left == {100: 's100', 103: 's103'}


def test_a_pid_reused_with_another_start_is_not_the_same_process(tmp_path, table):
    table.add(100, 1, 's100')
    table.forks[1] = [(102, 100, 's102', False)]
    table.reuse = (3, 102, 'another-start')  # after the late child ended, its pid names another process
    left = jail_end.end(seat(tmp_path), {100: 's100'})
    assert left == {}, 'the other process with that pid is never counted as the late child'
    # One round's SIGSTOP and SIGKILL reached the late child, both before its pid was reused: nothing is signalled by
    # its pid alone, and the process that took the pid later is never signalled.
    to_child = [(sig, read) for pid, sig, read in table.signals if pid == 102]
    assert [sig for sig, _ in to_child] == [signal.SIGSTOP, signal.SIGKILL], 'the one round, in order'
    assert all(read < table.reuse[0] for _, read in to_child), 'both before the reuse, and none after it'
    assert not [pid for pid, _, read in table.signals if read >= table.reuse[0]], 'nothing at all after the reuse'


def test_the_held_identities_are_never_changed_by_the_kill(tmp_path, table):
    table.add(100, 1, 's100', survives=True)
    pids = {100: 's100'}
    jail_end.end(seat(tmp_path), pids)
    assert pids == {100: 's100'}


def test_a_repeated_retry_keeps_every_survivor_it_saw_until_all_have_ended(tmp_path, table):
    table.add(100, 1, 's100', survives=True)
    jail_end.hold(tmp_path, 'seat-fern', {100: 's100'})
    table.forks[1] = [(104, 100, 's104', True)]  # a child appears during the retry's kill, and survives it
    assert jail_end.retry(tmp_path) is False
    held = jail_end.held(tmp_path)['pids']
    assert held == {100: 's100', 104: 's104'}, 'the new survivor persists in the hold for the next retry'
    table.rows[100][3] = False  # the parent can be ended now; the child still survives
    assert jail_end.retry(tmp_path) is False and jail_end.held(tmp_path)['pids'] == {104: 's104'}
    table.rows[104][3] = False
    assert jail_end.retry(tmp_path) is True and jail_end.held(tmp_path) is None


def test_a_retry_whose_survivors_are_unchanged_leaves_the_hold_as_written(tmp_path, table):
    table.add(100, 1, 's100', survives=True)
    jail_end.hold(tmp_path, 'seat-fern', {100: 's100'})
    before = (tmp_path / trusted_files.JAIL_HELD).read_bytes()
    assert jail_end.retry(tmp_path) is False
    assert (tmp_path / trusted_files.JAIL_HELD).read_bytes() == before
    assert json.loads(before)['pids'] == {'100': 's100'}


# -- qd's record of an ended launch, written by this teardown as format 2 ------------------------------------------

def _journal(trusted, at):
    (trusted / trusted_files.LAUNCHES).write_text(json.dumps(dict(
        record='/synthetic/record.jsonl', at=at.isoformat(), pool='synthetic', harness='claude')) + '\n')


def test_the_teardown_that_checks_every_observed_child_writes_format_two(tmp_path):
    from datetime import datetime, timezone
    from quarterdeck import launch_teardown
    at = datetime(2031, 1, 1, tzinfo=timezone.utc)
    launched = SimpleNamespace(at=at.isoformat(), pid=52344, start=4242)
    assert launch_teardown.record(tmp_path, launched)
    assert json.loads((tmp_path / trusted_files.ENDED_LAUNCH).read_text()) == {
        'format': 2, 'launch': at.isoformat(), 'pid': 52344, 'start': '4242'}
    _journal(tmp_path, at)
    assert launch_teardown.proved(tmp_path, at) and launch_teardown.ended_pid(tmp_path, at) == 52344
    assert launch_teardown.ended_pid(tmp_path, at, launch_teardown.STRENGTHENED) == 52344


@pytest.mark.parametrize(('written', 'ordinary', 'strengthened'), [(1, True, False), (2, True, True),
                                                                   (3, False, False), (True, False, False)])
def test_every_reader_takes_one_or_two_and_only_the_strengthened_reader_asks_for_two(tmp_path, written, ordinary,
                                                                                    strengthened):
    from datetime import datetime, timezone
    from quarterdeck import launch_teardown
    at = datetime(2031, 1, 1, tzinfo=timezone.utc)
    (tmp_path / trusted_files.ENDED_LAUNCH).write_text(json.dumps(dict(
        format=written, launch=at.isoformat(), pid=52344, start='4242')) + '\n')
    _journal(tmp_path, at)
    assert launch_teardown.proved(tmp_path, at) is ordinary
    assert (launch_teardown.ended_pid(tmp_path, at) == 52344) is ordinary
    assert launch_teardown.proved(tmp_path, at, launch_teardown.STRENGTHENED) is strengthened
