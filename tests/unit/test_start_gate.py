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
    assert attempt.execs == [] and not (attempt.path / sa.COMMAND).exists(), 'nothing starts, and its command goes'


def test_cancel_starts_nothing(attempt):
    attempt.decide(sa.CANCEL)
    assert start_gate.main([str(attempt.path)]) == 3 and attempt.execs == []
    assert not (attempt.path / sa.COMMAND).exists(), 'the command goes with the cancel'


def test_a_missing_attempt_folder_starts_nothing(attempt, tmp_path):
    assert start_gate.main([str(tmp_path / 'gone')]) == 4 and attempt.execs == []


def test_at_its_limit_it_cancels_first_and_starts_nothing(attempt, monkeypatch):
    monkeypatch.setattr(start_gate, 'LIMIT_SECONDS', 0.1)
    assert start_gate.main([str(attempt.path)]) == 3
    assert attempt.decision()['word'] == sa.CANCEL and attempt.execs == []
    assert not (attempt.path / sa.COMMAND).exists()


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


# An unjailed seat's command carries its launcher's proxy settings: a synthetic address with a user and password.
SECRET = 'synthetic-user:synthetic-pass-7f3a'
ADDRESS = f'http://{SECRET}@127.0.0.1:9/'


@pytest.fixture
def environ(attempt, monkeypatch):
    """A copy of this process's environment for the gate to change, so nothing it sets outlives the test."""
    copy = dict(os.environ)
    monkeypatch.setattr(start_gate.os, 'environ', copy)
    return copy


def with_environment(one, environment, words=('synthetic-program', 'x')):
    (one.path / sa.COMMAND).unlink()
    one.write_command(json.dumps({'words': list(words), 'environment': environment}).encode())


def test_a_go_sets_present_proxies_and_removes_absent_ones_before_the_exec(attempt, environ, monkeypatch):
    environ.update(https_proxy='http://stale.invalid:1/', NO_PROXY='stale.invalid')  # what a warm server still holds
    environ.pop('HTTPS_PROXY', None)
    seen = {}
    monkeypatch.setattr(start_gate.os, 'execvp', lambda file, words: (
        seen.update(words=words, environ={k: os.environ.get(k) for k in ('HTTPS_PROXY', 'https_proxy', 'NO_PROXY')}),
        (_ for _ in ()).throw(Execed()))[1])
    with_environment(attempt, {'HTTPS_PROXY': ADDRESS, 'https_proxy': None, 'NO_PROXY': None})
    go(attempt)
    with pytest.raises(Execed):
        start_gate.main([str(attempt.path)])
    assert seen['words'] == ['synthetic-program', 'x'] and SECRET not in ' '.join(seen['words'])
    assert seen['environ'] == {'HTTPS_PROXY': ADDRESS, 'https_proxy': None, 'NO_PROXY': None}
    assert not (attempt.path / sa.COMMAND).exists()


@pytest.mark.parametrize('decide', ['cancel', 'mismatch', 'damaged'])
def test_a_gate_that_does_not_go_removes_the_command_and_its_address(attempt, environ, decide):
    with_environment(attempt, {'HTTP_PROXY': ADDRESS})
    if decide == 'cancel':
        attempt.decide(sa.CANCEL)
    elif decide == 'mismatch':
        go(attempt, pid=1)
    else:
        (attempt.path / sa.DECISION).write_text('{broken')
    assert start_gate.main([str(attempt.path)]) == 3 and attempt.execs == []
    assert not (attempt.path / sa.COMMAND).exists()
    assert environ.get('HTTP_PROXY') != ADDRESS, 'a gate that does not go sets nothing'
    assert not any(SECRET.encode() in path.read_bytes() for path in attempt.path.rglob('*') if path.is_file())


@pytest.mark.parametrize('environment', [[], {'': 'x'}, {'A=B': 'x'}, {'HTTP_PROXY': 7}, {'HTTP_PROXY': 'a\0b'}])
def test_a_command_whose_environment_is_not_its_form_starts_nothing(attempt, environ, environment):
    (attempt.path / sa.COMMAND).unlink()
    attempt.write_command(json.dumps({'words': ['synthetic-program'], 'environment': environment}).encode())
    go(attempt)
    assert start_gate.main([str(attempt.path)]) == 3 and attempt.execs == []


def test_an_exec_that_fails_prints_nothing_of_the_address(attempt, environ, monkeypatch, capfd):
    def fails(file, words):
        raise FileNotFoundError(2, 'No such file or directory', file)
    monkeypatch.setattr(start_gate.os, 'execvp', fails)
    with_environment(attempt, {'HTTP_PROXY': ADDRESS})
    go(attempt)
    assert start_gate.main([str(attempt.path)]) == 127
    out, err = capfd.readouterr()
    assert SECRET not in out + err and not (attempt.path / sa.COMMAND).exists()


def test_a_retired_go_whose_process_still_runs_keeps_its_command(attempt):
    """drop_ended_command removes a command only where the 'go''s own process is proved ended: here it names this test's
    own running process, so a gate could still take it, and the command stays."""
    with_environment(attempt, {'HTTP_PROXY': ADDRESS})
    made = go(attempt)
    attempt.mark_retired('a digest', sa.identity_of(made))
    sa.drop_ended_command(attempt, made)
    assert SECRET.encode() in (attempt.path / sa.COMMAND).read_bytes()
    sa.drop_ended_command(attempt, dict(made, pid=2 ** 22 + 1))  # a pid no process holds: proved ended
    assert not (attempt.path / sa.COMMAND).exists()
