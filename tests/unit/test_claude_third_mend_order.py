"""Generated commits: a third attempt's mend must descend strictly from the code the reviewed retry ran.

A private git repository stands for the ship's framework checkout. Nothing is launched or claimed."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from quarterdeck import install
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_admission as forms

DIGEST = 'a' * 64


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def history(tmp_path, monkeypatch):
    repo = tmp_path / 'framework'
    repo.mkdir()
    git(repo, 'init', '--quiet')
    git(repo, 'config', 'user.name', 'test')
    git(repo, 'config', 'user.email', 't@example.org')

    def commit(name):
        (repo / name).write_text(name)
        git(repo, 'add', name)
        git(repo, 'commit', '--quiet', '-m', name)
        return git(repo, 'rev-parse', 'HEAD')

    older = commit('older')
    running = commit('running')  # the code the reviewed retry ran
    newer = commit('newer')
    git(repo, 'checkout', '--quiet', '--orphan', 'other')
    git(repo, 'rm', '--quiet', '-rf', '.')
    unrelated = commit('unrelated')
    runtime = tmp_path / 'runtime'
    ship = SimpleNamespace(runtime=runtime, folder=tmp_path)
    monkeypatch.setattr(install, 'source_repo', lambda ship_: repo)
    folder = forms.location(runtime, DIGEST, 2)
    folder.mkdir(parents=True)
    (folder / 'started.json').write_text(json.dumps(dict(retry=dict(attempt=2, running=running))))
    return SimpleNamespace(ship=ship, folder=folder, older=older, running=running, newer=newer, unrelated=unrelated,
                           descends=qualification._contains(ship))


def test_a_strict_descendant_passes(history):
    qualification._newer(history.ship, DIGEST, history.newer, history.descends)


@pytest.mark.parametrize('which', ['running', 'older', 'unrelated'])
def test_equal_older_or_unrelated_refuses(history, which):
    with pytest.raises(qualification.RetryRefused, match=qualification.MEND_NOT_NEWER):
        qualification._newer(history.ship, DIGEST, getattr(history, which), history.descends)


def test_an_unknown_commit_or_unreadable_history_refuses(history, monkeypatch):
    with pytest.raises(qualification.RetryRefused, match=qualification.MEND_NOT_NEWER):
        qualification._newer(history.ship, DIGEST, 'f' * 40, history.descends)
    monkeypatch.setattr(install, 'source_repo', lambda ship_: history.folder / 'no-repository-here')
    with pytest.raises(qualification.RetryRefused, match=qualification.MEND_NOT_NEWER):
        qualification._newer(history.ship, DIGEST, history.newer, qualification._contains(history.ship))

    def broken(previous, mend):
        raise OSError('git cannot run')
    with pytest.raises(qualification.RetryRefused, match=qualification.MEND_NOT_NEWER):
        qualification._newer(history.ship, DIGEST, history.newer, broken)


@pytest.mark.parametrize('started', [None, '{', json.dumps(dict(retry=dict(attempt=2))),
                                     json.dumps(dict(retry=dict(attempt=2, running='2' * 39))),
                                     json.dumps(dict(retry=dict(attempt=2, running='G' * 40)))])
def test_a_missing_or_malformed_recorded_running_commit_refuses(history, started):
    path = history.folder / 'started.json'
    if started is None:
        path.unlink()
    else:
        path.write_text(started)
    with pytest.raises(qualification.RetryRefused, match=qualification.PREVIOUS_RUNNING_UNKNOWN):
        qualification._newer(history.ship, DIGEST, history.newer, history.descends)


def test_the_check_runs_at_the_start_and_under_the_lock_in_both_shapes():
    import inspect
    source = inspect.getsource(qualification.retry)
    assert source.count('_newer(ship, digest, mend, descends)') == 1  # the baseline shape's locked recheck
    assert 'descends=descends)  # strictly newer, again under the lock' in source  # the restart shape's
    assert 'attempt=attempt, approval=approval, descends=descends)' in source  # the start, both shapes
    assert 'if attempt == 3:\n        _newer(ship, digest, mend, descends or _contains(ship))' in inspect.getsource(
        qualification._reviewed)
