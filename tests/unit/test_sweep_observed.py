"""Generated: the sweep of a stray sandbox (jail_end.sweep) counts as done only when every process its kill observed
has ended, by pid and start: the tree read before the kill, and every child first seen on any of its rounds. A late
child that ends leaves the sweep confirmed; one that survives leaves it unconfirmed, named in what is left, on the
status line, in the alarm and to a screen; a pid the system gave to another process (another start) is never the same
and is never signalled. The same three forms as the survivor check of a seat's own stop (test_teardown_observed).
A stand-in process table only: nothing real is ever signalled.
"""
from __future__ import annotations

import signal
from types import SimpleNamespace

import pytest

from quarterdeck import jail_end, write_bound

SEAT = 'seat-fern'
ROOT = 100  # the stray sandbox's topmost bwrap
BASE_TICKS = 10_000_000  # now, in clock ticks since boot: every generated start is well before it


class Table:
    """A process table: pid -> [parent, start, alive, survives]. ``survives`` is True (never ends), False (ends at its
    first signal) or a count of SIGKILLs it outlives. Forks and a reuse are keyed by the kill's own reads, counted from
    the read that starts it (1), so the sweep's own reads before the kill never shift them."""

    def __init__(self):
        self.rows, self.reads, self.base, self.forks, self.reuse = {}, 0, None, {}, None
        self.signals = []  # (pid, signal, the kill's read it followed): every os.kill call, in order

    def add(self, pid, parent, start, *, survives=False):
        self.rows[pid] = [parent, start, True, survives]

    def at(self):
        return None if self.base is None else self.reads - self.base

    def processes(self):
        self.reads += 1
        for pid, parent, start, survives in self.forks.pop(self.at(), ()):
            self.add(pid, parent, start, survives=survives)
        if self.reuse is not None and self.at() is not None and self.at() >= self.reuse[0]:
            _, pid, start = self.reuse  # the pid now names another process, with another start, that runs on
            self.rows[pid] = [1, start, True, True]
        return {pid: (row[0], row[1], ['synthetic']) for pid, row in self.rows.items() if row[2]}

    def state(self, pid):
        row = self.rows.get(pid)
        return 'S' if row is not None and row[2] else 'X'

    def kill(self, pid, sig):
        self.signals.append((pid, sig, self.at()))
        row = self.rows.get(pid)
        if row is None or row[3] is True:
            return
        if row[3]:
            row[3] -= sig == signal.SIGKILL  # one SIGKILL fewer to outlive
        else:
            row[2] = False


@pytest.fixture
def table(monkeypatch):
    found = Table()
    real_kill = write_bound.kill

    def kill(pids, *args, **kwargs):
        found.base = found.reads  # the kill's first read is 1; later reads, the survivor check's, count on from it
        return real_kill(pids, *args, **kwargs)

    monkeypatch.setattr(write_bound, 'kill', kill)
    monkeypatch.setattr(write_bound, '_processes', found.processes)
    monkeypatch.setattr(write_bound, '_state', found.state)
    monkeypatch.setattr(write_bound.os, 'kill', found.kill)
    monkeypatch.setattr(write_bound.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(jail_end, 'ticks_now', lambda: BASE_TICKS)
    monkeypatch.setattr(jail_end, 'live_roots', lambda *args: set())
    monkeypatch.setattr(jail_end, 'rooted', lambda pid, roots: False)
    return found


def service(tmp_path, table, monkeypatch):
    """A service whose one orphan is ROOT of SEAT, while ROOT runs."""
    monkeypatch.setattr(jail_end, 'orphans', lambda runtime, roots, **_: (
        [(SEAT, ROOT, table.rows[ROOT][1])] if ROOT in table.rows and table.rows[ROOT][2] else [], True))
    logs = []
    return SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path), tmux=None,
                           log=lambda step, **data: logs.append((step, data)), logs=logs)


def sandbox(table, *, survives=False):
    """The stray sandbox before the sweep: its bwrap and the program under it."""
    table.add(ROOT, 1, '1100', survives=survives)  # 1: outlives one round, so the kill reads again
    table.add(101, ROOT, '1101')
    return {ROOT: '1100', 101: '1101'}


# -- form 1: a child first seen during the sweep's kill that ends -----------------------------------------------------

def test_an_early_child_that_ends_leaves_the_sweep_confirmed(tmp_path, table, monkeypatch):
    sandbox(table)
    [record] = jail_end.sweep(service(tmp_path, table, monkeypatch))
    assert record['confirmed'] is True and record['left'] == [] and record['killed'] == [ROOT, 101]


@pytest.mark.parametrize('round_seen', [1, 2])
def test_a_child_first_seen_during_the_sweeps_kill_that_ends_leaves_it_confirmed(tmp_path, table, monkeypatch,
                                                                                    round_seen):
    sandbox(table, survives=round_seen - 1)
    table.forks[round_seen] = [(102, ROOT, '1102', False)]
    [record] = jail_end.sweep(service(tmp_path, table, monkeypatch))
    assert 102 in [pid for pid, _, _ in table.signals], 'the late child was ended by pid and its own start'
    assert record['confirmed'] is True and record['left'] == []
    assert 102 in record['killed'], 'what the kill observed is recorded, the late child included'


# -- form 2: a child first seen during the sweep's kill that survives -------------------------------------------------

@pytest.mark.parametrize('round_seen', [1, 2])
def test_a_child_first_seen_during_the_sweeps_kill_that_survives_leaves_it_unconfirmed(tmp_path, table, monkeypatch,
                                                                                       round_seen):
    sandbox(table, survives=round_seen - 1)
    table.forks[round_seen] = [(103, ROOT, '1103', True)]
    svc = service(tmp_path, table, monkeypatch)
    [record] = jail_end.sweep(svc)
    assert record['confirmed'] is False, 'a survivor the snapshot never named leaves the sweep not done'
    assert record['left'] == [103] and 103 in record['killed']
    logged = [data for step, data in svc.logs if step == 'jail-swept']
    assert logged and logged[-1]['left'] == record['left'] and logged[-1]['confirmed'] is False


def test_a_late_survivor_alone_is_reported_on_the_status_line_in_the_alarm_and_to_a_screen(tmp_path, table,
                                                                                          monkeypatch):
    sandbox(table)  # the snapshot ends whole; only the late child survives
    table.forks[1] = [(103, ROOT, '1103', True)]
    [record] = jail_end.sweep(service(tmp_path, table, monkeypatch))
    assert record['confirmed'] is False and record['left'] == [103]
    [line] = jail_end.status(SimpleNamespace(runtime=tmp_path))
    assert line.startswith(f'{SEAT}: a stray sandbox was ended') and 'not confirmed gone' in line
    _, words, _ = jail_end.alarm(tmp_path, SEAT)
    assert 'not confirmed gone' in words
    assert 'not confirmed gone' in jail_end.unproved(tmp_path, SEAT)


def test_the_snapshot_identities_are_never_changed_by_the_sweeps_kill(tmp_path, table, monkeypatch):
    sandbox(table)
    table.forks[1] = [(103, ROOT, '1103', True)]
    seen = []
    real_tree = write_bound.tree

    def tree(pid, start, *args, **kwargs):
        found = real_tree(pid, start, *args, **kwargs)
        seen.append((found, dict(found)))
        return found

    monkeypatch.setattr(write_bound, 'tree', tree)
    jail_end.sweep(service(tmp_path, table, monkeypatch))
    [(given, copy)] = seen
    assert given == copy == {ROOT: '1100', 101: '1101'}


def test_a_surviving_sandbox_is_ended_again_by_the_next_sweep_and_then_confirmed(tmp_path, table, monkeypatch):
    sandbox(table, survives=True)
    svc = service(tmp_path, table, monkeypatch)
    [first] = jail_end.sweep(svc)
    assert first['confirmed'] is False and first['left'] == [ROOT]
    table.rows[ROOT][3] = False  # it can be ended now
    [second] = jail_end.sweep(svc)
    assert second['confirmed'] is True and second['left'] == []
    assert jail_end.sweep(svc) == [], 'nothing of it is left to sweep'


# -- form 3: a pid reused with another start -------------------------------------------------------------------------

def test_a_pid_reused_with_another_start_is_never_counted_nor_signalled(tmp_path, table, monkeypatch):
    sandbox(table)
    table.forks[1] = [(102, ROOT, '1102', False)]
    table.reuse = (3, 102, '9999')  # after the late child ended, its pid names another process
    [record] = jail_end.sweep(service(tmp_path, table, monkeypatch))
    assert record['confirmed'] is True and record['left'] == [], 'the other process is never counted as the child'
    to_child = [(sig, read) for pid, sig, read in table.signals if pid == 102]
    assert [sig for sig, _ in to_child] == [signal.SIGSTOP, signal.SIGKILL], 'the one round, in order'
    assert all(read < table.reuse[0] for _, read in to_child), 'both before the reuse, and none after it'
    assert not [pid for pid, _, read in table.signals if read >= table.reuse[0]], 'nothing at all after the reuse'


def test_a_reused_pid_that_runs_on_is_never_a_survivor_of_the_sweep(tmp_path, table, monkeypatch):
    sandbox(table)
    table.forks[1] = [(102, ROOT, '1102', False)]
    table.reuse = (2, 102, '9999')  # reused before the kill's next read and still running at the survivor check
    [record] = jail_end.sweep(service(tmp_path, table, monkeypatch))
    assert record['confirmed'] is True and 102 not in record['left']
    assert not [pid for pid, _, read in table.signals if pid == 102 and read >= table.reuse[0]]
