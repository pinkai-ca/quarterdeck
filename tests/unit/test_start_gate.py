"""The start gate (start_gate.main), in this test's own process, on made-up attempt folders: nothing is executed."""
from __future__ import annotations

import json
import os

import pytest

from quarterdeck import start_attempt as sa, start_gate, trusted_files


AT = '2026-12-01T00:00:00+00:00'


class Execed(Exception):
    pass


@pytest.fixture
def attempt(tmp_path, monkeypatch):
    trusted = tmp_path / 'trusted' / 'worker-1'
    trusted.mkdir(parents=True, mode=0o700)
    (trusted / trusted_files.LAUNCH).write_text(json.dumps(dict(
        pane='%7', pid=os.getpid(), start=start_gate._start_ticks(os.getpid()), at=AT, notice=None)) + '\n')
    one = sa.begin(trusted, 'worker-1', server=None, copy=None, command=json.dumps(['synthetic-program', 'x']).encode())
    monkeypatch.setenv('TMUX_PANE', '%7')
    seen = []
    monkeypatch.setattr(start_gate.os, 'execvp', lambda file, words: (seen.append(words), (_ for _ in ()).throw(Execed()))[1])
    one.execs = seen
    one.trusted = trusted
    return one


def go(one, **changes):
    facts = dict(launch='a digest: evidence only', pane='%7', pid=os.getpid(), start=start_gate._start_ticks(os.getpid()),
                 at=AT, boot=start_gate._boot())
    facts.update(changes)
    return one.decide(sa.GO, facts)


def test_an_exact_go_execs_the_command_and_takes_it(attempt):
    go(attempt)
    with pytest.raises(Execed):
        start_gate.main([str(attempt.path)])
    assert attempt.execs == [['synthetic-program', 'x']] and not (attempt.path / sa.COMMAND).exists()


@pytest.mark.parametrize('change', [dict(pid=1), dict(start='0'), dict(pane='%8'), dict(boot='another boot'),
                                    dict(at='2001-01-01T00:00:00+00:00')])
def test_a_go_that_does_not_match_this_process_starts_nothing(attempt, change):
    go(attempt, **change)
    assert start_gate.main([str(attempt.path)]) == 3
    assert attempt.execs == [] and (attempt.path / sa.COMMAND).exists()


def test_cancel_starts_nothing(attempt):
    attempt.decide(sa.CANCEL)
    assert start_gate.main([str(attempt.path)]) == 3 and attempt.execs == []


def test_a_missing_attempt_folder_starts_nothing(attempt, tmp_path):
    assert start_gate.main([str(tmp_path / 'gone')]) == 4 and attempt.execs == []


def test_at_its_limit_it_cancels_first_and_starts_nothing(attempt, monkeypatch):
    monkeypatch.setattr(start_gate, 'LIMIT_SECONDS', 0.1)
    assert start_gate.main([str(attempt.path)]) == 3
    assert attempt.decision()['word'] == sa.CANCEL and attempt.execs == []


def test_at_its_limit_a_go_that_won_is_checked_and_goes(attempt, monkeypatch):
    monkeypatch.setattr(start_gate, 'LIMIT_SECONDS', 0.0)
    go(attempt)  # 'go' won before the gate could cancel
    with pytest.raises(Execed):
        start_gate.main([str(attempt.path)])


def test_a_damaged_decision_starts_nothing(attempt):
    (attempt.path / sa.DECISION).write_text('{broken')
    assert start_gate.main([str(attempt.path)]) == 3 and attempt.execs == []


def test_a_record_written_in_place_after_go_still_goes(attempt):
    """qd updates a live record in place after 'go' (an opening's notice, an answered question): same identity."""
    go(attempt)
    path = attempt.trusted / trusted_files.LAUNCH
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, 'notice': 'synthetic: an opening notice', 'answered': [{'question': 'q'}]}))
    with pytest.raises(Execed):
        start_gate.main([str(attempt.path)])


@pytest.mark.parametrize('how', ['another launch', 'missing', 'garbage'])
def test_a_record_that_is_not_its_launch_starts_nothing(attempt, how):
    go(attempt)
    path = attempt.trusted / trusted_files.LAUNCH
    if how == 'another launch':
        path.write_text(json.dumps({**json.loads(path.read_text()), 'pid': 1}))
    elif how == 'missing':
        path.unlink()
    else:
        path.write_text('{broken')
    assert start_gate.main([str(attempt.path)]) == 3 and attempt.execs == []
