"""Only private fixture worktrees. Exercise the real command path and Git removal."""
import json
import os

import pytest

from tests.testrunner import clean, cli, gitops, layout


def commit(top, name, content):
    (top / name).write_bytes(content)
    gitops.git(top, 'add', name)
    gitops.git(top, '-c', 'user.name=fixture', '-c', 'user.email=test@example.org', 'commit', '-m', name)
    return gitops.git(top, 'rev-parse', 'HEAD').strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    gitops.git(tmp_path, 'init', '-b', 'main')
    commit(tmp_path, '.gitignore', b'work/\n.testruns/\n__pycache__/\n')
    layout.Root(tmp_path).close()
    monkeypatch.setattr(clean.procs, 'users_of', lambda folder: ([], 0))
    return tmp_path


def linked(project, detached=True):
    work = project / 'work' / 'fixture'
    gitops.git(project, 'worktree', 'add', *(['--detach'] if detached else ['-b', 'fixture']), str(work))
    return work


def command(work, *args):
    return ['clean', '--change', work.name, '--unregistered', gitops.resolve(work).head, *args]


def refuse(work, argv, capsys, reason):
    assert cli.main(argv, []) == 2
    assert reason in capsys.readouterr().err
    assert work.is_dir() and work in gitops.worktrees(work.parents[1])


def test_detached_ancestor_and_journal(project, capsys):
    work = linked(project)
    commit(project, 'later', b'main')
    refuse(work, ['clean', '--change', work.name], capsys, 'not registered')
    refuse(work, command(work, '--drop', '--reason', 'old'), capsys, 'no drop')
    refuse(work, ['clean', '--change', work.name, '--unregistered', '0'*40], capsys, 'identity')
    args = command(work)
    assert cli.main(args, []) == 0
    assert not work.exists() and work not in gitops.worktrees(project)
    journal, = (project / '.testruns/retirements').glob('worktree-*.json')
    record = json.loads(journal.read_text())
    assert record['removed'] and record['plan']['head'] == args[-1]
    assert record['plan']['proof'] == {'ancestor': True}
    assert not list((project / '.testruns/changes').iterdir())


def test_only_equal_landed_range_and_keep_branch(project, capsys):
    work = linked(project, detached=False)
    commit(work, 'first', b'one')
    head = commit(work, 'second', b'\0two')
    base = commit(project, 'unrelated', b'new')
    middle = commit(project, 'first', b'one')
    tip = commit(project, 'second', b'\0two')
    refuse(work, command(work), capsys, '--landed')
    refuse(work, command(work, '--landed', base, head), capsys, 'first-parent')
    refuse(work, command(work, '--landed', base, middle), capsys, 'different')
    assert cli.main(command(work, '--landed', base, tip), []) == 0
    assert not work.exists() and gitops.git(project, 'rev-parse', 'refs/heads/fixture').strip() == head


def test_detached_unique_commit(project, capsys):
    work = linked(project)
    commit(work, 'local', b'unpublished')
    refuse(work, command(work), capsys, 'ancestor')


@pytest.mark.parametrize('name', ['.gitignore', 'extra', '__pycache__/file.pyc'])
def test_all_local_files_hold(project, name, capsys):
    work = linked(project)
    file = work / name
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(b'local')
    refuse(work, command(work), capsys, 'including ignored')
    assert file.read_bytes() == b'local'


def test_registration_under_another_name(project, capsys):
    work = linked(project)
    root = layout.Root(project)
    try:
        fd = root.child(layout.CHANGES)
        try:
            layout.write_json(fd, 'old.json', {'change': 'old', 'worktree': str(work)})
        finally:
            os.close(fd)
    finally:
        root.close()
    refuse(work, command(work), capsys, 'existing registration')


def test_busy_slot_and_outstanding_run(project, capsys, monkeypatch):
    work = linked(project)
    root = layout.Root(project)
    slot = layout.Slot(root)
    try:
        slot.acquire({'verb': 'run'})
        refuse(work, command(work), capsys, 'free test slots')
    finally:
        slot.release()
        root.close()
    with monkeypatch.context() as patch:
        patch.setattr(clean.storage, 'pending', lambda root, errors: ['memory'])
        refuse(work, command(work), capsys, 'outstanding run')
    (project / '.testruns/runs/disk').mkdir(parents=True)
    refuse(work, command(work), capsys, 'outstanding run')


def test_user_appearing_after_intent(project, monkeypatch, capsys):
    work = linked(project)
    probes = iter([([], 0), ([{'pid': 42}], 0)])
    monkeypatch.setattr(clean.procs, 'users_of', lambda path: next(probes))
    refuse(work, command(work), capsys, 'in use')
    journal, = (project / '.testruns/retirements').glob('worktree-*.json')
    assert 'removed' not in json.loads(journal.read_text())


def test_uninspectable_count_is_evidence_only(project, monkeypatch):
    work = linked(project)
    probes = iter([([], 4), ([], 3)])
    monkeypatch.setattr(clean.procs, 'users_of', lambda path: next(probes))
    assert cli.main(command(work), []) == 0
    journal, = (project / '.testruns/retirements').glob('worktree-*.json')
    record = json.loads(journal.read_text())
    assert record['uninspectable_processes_not_participants'] == 4
    assert record['final_uninspectable_processes_not_participants'] == 3
    assert record['removed'] and not work.exists()
