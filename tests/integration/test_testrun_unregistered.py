"""Only private fixture worktrees. Exercise the real command path and Git removal."""
import json
import os
from pathlib import Path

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


def write_change(project, filename, **fields):
    root = layout.Root(project)
    try:
        fd = root.child(layout.CHANGES)
        try:
            layout.write_json(fd, filename, fields)
        finally:
            os.close(fd)
    finally:
        root.close()


def removal(path):
    """The retired object clean writes after a worktree and its merged branch are gone."""
    return {'at': '1999-07-01T00:00:00+0000', 'merged': True, 'dropped': False, 'removed': [
        {'what': 'worktree ' + str(path), 'counts': {'files': 2, 'dirs': 1, 'links': 0, 'bytes': 40}},
        {'what': 'branch old at ' + 'ab' * 20, 'counts': 'merged'}]}


def registration(project, work, filename='old.json', change='old', branch='old', worktree=None, retired=None):
    other = str(project / 'work' / 'old-tree') if worktree is None else worktree
    fields = {'change': change, 'branch': branch, 'worktree': other,
              'worktree_identity': list(layout.identity(work.lstat()))}
    if retired is not None:
        fields['retired'] = retired
    write_change(project, filename, **fields)
    return other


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


@pytest.mark.parametrize('name', ['.gitignore', 'extra'])
def test_all_local_files_hold(project, name, capsys):
    work = linked(project)
    file = work / name
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(b'local')
    refuse(work, command(work), capsys, 'holds material')
    assert file.read_bytes() == b'local'


def cache_file(parent):
    cache = parent / '__pycache__'
    cache.mkdir(parents=True)
    bytecode = cache / 'a.cpython-314.pyc'
    bytecode.write_bytes(b'synthetic bytecode')
    return bytecode


def test_verified_bytecode_caches_are_retired(project, capsys, monkeypatch):
    work = linked(project)
    root_bytecode = cache_file(work)
    nested_bytecode = cache_file(work / 'src' / 'pkg')
    seen = []
    real = clean.gitops.status

    def status(top, *args, **kwargs):
        seen.append(kwargs.get('config', ()))
        return real(top, *args, **kwargs)

    monkeypatch.setattr(clean.gitops, 'status', status)
    assert cli.main(command(work), []) == 0
    assert 'removed worktree' in capsys.readouterr().out
    assert not work.exists() and work not in gitops.worktrees(project)
    assert seen and all(item == gitops.PINNED_CONFIG for item in seen)
    journal, = (project / '.testruns/retirements').glob('worktree-*.json')
    record = json.loads(journal.read_text())
    recorded = {
        str(root_bytecode.parent.relative_to(work)),
        str(root_bytecode.relative_to(work)),
        str(nested_bytecode.parent.relative_to(work)),
        str(nested_bytecode.relative_to(work)),
    }
    assert record['removed'] and set(record['plan']['bytecode']) == recorded


def test_a_cache_link_still_refuses(project, capsys):
    work = linked(project)
    outside = project / 'keep.txt'
    outside.write_text('outside')
    cache = work / '__pycache__'
    cache.mkdir()
    (cache / 'a.pyc').symlink_to(outside)
    refuse(work, command(work), capsys, 'without links')
    assert outside.read_text() == 'outside' and (cache / 'a.pyc').is_symlink()


def test_a_non_pyc_in_a_cache_still_refuses(project, capsys):
    work = linked(project)
    bytecode = cache_file(work / 'src' / 'pkg')
    other = bytecode.with_name('notes.txt')
    other.write_bytes(b'not bytecode')
    refuse(work, command(work), capsys, 'notes.txt')
    assert other.read_bytes() == b'not bytecode' and bytecode.read_bytes() == b'synthetic bytecode'


def test_empty_ignored_work_still_refuses(project, capsys):
    work = linked(project)
    folder = work / 'work'
    folder.mkdir()
    refuse(work, command(work), capsys, '!! work/')
    assert folder.is_dir() and not any(folder.iterdir())


def test_bytecode_changed_between_checks_refuses(project, monkeypatch, capsys):
    work = linked(project)
    bytecode = cache_file(work / 'src' / 'pkg')
    calls = {'n': 0}

    def users(path):
        calls['n'] += 1
        if calls['n'] == 2:
            bytecode.write_bytes(b'changed between checks')
        return ([], 0)

    monkeypatch.setattr(clean.procs, 'users_of', users)
    refuse(work, command(work), capsys, 'ignored bytecode cache changed during clean')
    assert calls['n'] == 2 and bytecode.read_bytes() == b'changed between checks'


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


def test_reused_identity_of_a_removed_worktree_does_not_refuse(project, capsys):
    work = linked(project)
    commit(project, 'later', b'main')
    ident = list(layout.identity(work.lstat()))
    other = registration(project, work, retired=removal(project / 'work' / 'old-tree'))
    saved = (project / '.testruns/changes/old.json').read_bytes()
    assert cli.main(command(work), []) == 0
    assert 'removed worktree' in capsys.readouterr().out
    assert not work.exists() and work not in gitops.worktrees(project)
    assert (project / '.testruns/changes/old.json').read_bytes() == saved
    kept = json.loads(saved)
    assert kept['worktree_identity'] == ident
    assert kept['change'] == 'old' and kept['worktree'] == other
    assert kept['retired']['removed'][0]['what'] == 'worktree ' + other


def test_arbitrary_retired_file_still_refuses(project, capsys):
    work = linked(project)
    registration(project, work, filename='notes.json', retired=removal(project / 'work' / 'old-tree'))
    refuse(work, command(work), capsys, 'existing registration')


def test_live_identity_still_refuses(project, capsys):
    work = linked(project)
    ident = list(layout.identity(work.lstat()))
    other = str(project / 'work' / 'old-tree')
    write_change(project, 'old.json', change='old', branch='old', worktree=other, worktree_identity=ident)
    refuse(work, command(work), capsys, 'existing registration')
    (project / '.testruns/changes/old.json').unlink()
    write_change(project, 'old.json', change='old', branch='old', worktree=other,
                 worktree_identity=ident, retired=None)
    refuse(work, command(work), capsys, 'existing registration')


@pytest.mark.parametrize('kind', ['change', 'branch', 'file'])
def test_retired_same_name_still_refuses(project, capsys, kind):
    work = linked(project)
    filename, change, branch = 'other.json', 'old', 'old'
    if kind == 'change':
        change = work.name
    elif kind == 'branch':
        branch = work.name
    else:
        filename = work.name + '.json'
    other = str(project / 'work' / 'old-tree')
    registration(project, work, filename=filename, change=change, branch=branch, retired=removal(other))
    refuse(work, command(work), capsys, 'existing registration')


def test_retired_same_path_still_refuses(project, capsys):
    work = linked(project)
    registration(project, work, worktree=str(work), retired=removal(work))
    refuse(work, command(work), capsys, 'existing registration')


def test_journal_still_refuses(project, capsys):
    work = linked(project)
    other = str(project / 'work' / 'old-tree')
    retired = removal(other)
    registration(project, work, filename=work.name + '.clean.json', retired=retired)
    refuse(work, command(work), capsys, 'existing registration')
    (project / '.testruns/changes' / (work.name + '.clean.json')).unlink()
    registration(project, work, filename='old.clean.json', retired=retired)
    refuse(work, command(work), capsys, 'existing registration')


def test_unknown_record_still_refuses(project, capsys):
    work = linked(project)
    other = str(project / 'work' / 'old-tree')
    write_change(project, 'note.json', worktree_identity=list(layout.identity(work.lstat())), retired=removal(other))
    refuse(work, command(work), capsys, 'unknown change record')


def test_unreadable_record_still_refuses(project, capsys):
    work = linked(project)
    root = layout.Root(project)
    try:
        fd = root.child(layout.CHANGES)
        try:
            handle = os.open('broken.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600, dir_fd=fd)
            try:
                os.write(handle, b'{')
            finally:
                os.close(handle)
        finally:
            os.close(fd)
    finally:
        root.close()
    refuse(work, command(work), capsys, 'not readable')


def test_cannot_exclude_a_bare_record(project, capsys):
    work = linked(project)
    write_change(project, 'old.json', change='old')
    refuse(work, command(work), capsys, 'cannot exclude a registration')


def test_incomplete_retirement_still_refuses(project, capsys):
    work = linked(project)
    other = str(project / 'work' / 'old-tree')
    counts = {'files': 2, 'dirs': 1, 'links': 0, 'bytes': 40}
    line = 'worktree ' + other
    shapes = [
        {},
        {'at': 't', 'merged': True, 'dropped': False, 'removed': []},
        {'at': 't', 'merged': True, 'dropped': False, 'removed': [
            {'what': 'branch old at ' + 'ab' * 20, 'counts': 'merged'}]},
        {'at': 't', 'merged': True, 'dropped': False, 'removed': [
            {'what': line, 'counts': 'merged'}]},
        {'at': 't', 'merged': True, 'dropped': False, 'removed': [
            {'what': 'worktree ', 'counts': counts}]},
        {'at': 't', 'merged': True, 'dropped': False, 'removed': [
            {'what': 'worktree /not/the/recorded/path', 'counts': counts}]},
        {'at': 't', 'merged': True, 'dropped': False, 'removed': [
            {'what': line, 'counts': {'files': 1, 'dirs': 1, 'links': 0}}]},
        {'at': 't', 'merged': True, 'dropped': False, 'removed': [
            {'what': line, 'counts': {'files': True, 'dirs': 1, 'links': 0, 'bytes': 1}}]},
        {'at': 't', 'merged': True, 'dropped': False, 'removed': [
            {'what': line, 'counts': {'files': -1, 'dirs': 1, 'links': 0, 'bytes': 1}}]},
        'retired',
        True,
    ]
    changes = project / '.testruns/changes/old.json'
    for retired in shapes:
        registration(project, work, retired=retired)
        refuse(work, command(work), capsys, 'existing registration')
        changes.unlink()
    registration(project, work, retired=None)
    write_change(project, 'old.clean.json', change='old', started='t', plan=[], drop=None, merged=True,
           done=[{'what': line, 'counts': counts}])
    refuse(work, command(work), capsys, 'existing registration')


def stand_memory(monkeypatch, memory):
    """Name this stand-in folder as tmpfs, the same way the memory tests do, on whatever filesystem it lies."""
    real = clean.storage.physical_filesystem

    def reading(fd):
        where = Path(os.readlink(f'/proc/self/fd/{fd}'))
        return 'tmpfs' if where == memory or memory in where.parents else real(fd)

    monkeypatch.setattr(clean.storage, 'physical_filesystem', reading)


def open_stand(project, monkeypatch):
    memory = (project / 'memory-stand-in').resolve()
    memory.mkdir(mode=0o700, exist_ok=True)
    stand_memory(monkeypatch, memory)
    root_path, root_fd = clean.storage.memory_root(project, memory, create=True, name='qd-root', physical=True)
    try:
        runs = layout.open_child(root_fd, layout.RUNS, root_path / layout.RUNS, create=True,
                                 device=os.fstat(root_fd).st_dev)
        os.close(runs)
        return memory, list(layout.identity(os.fstat(root_fd)))
    finally:
        os.close(root_fd)


def plant(project, base, ident, *, present=False, release=True, malformed=False, boot=None):
    """One fixture storage record. A release note copies the record; nothing here deletes or ends a live one."""
    base = Path(base)
    if not base.is_absolute() or base.resolve() != base:
        raise AssertionError(f'{base} is not a plain absolute base')
    run = layout.new_run_id()
    root = layout.Root(project)
    try:
        fd = root.child(layout.RESULTS, run, create=True)
        try:
            fields = {'run': run, 'base': str(base), 'kind': 'tmpfs', 'root': 'qd-root', 'identity': list(ident)}
            if boot is not None:
                fields['boot'] = boot
            layout.write_json(fd, clean.storage.RECORD, fields)
        finally:
            os.close(fd)
        if release:
            stored = clean.storage.record(root, run)
            note = {**stored, 'kind': 'disk'} if malformed else stored
            fd = root.child(layout.RESULTS, run, create=False)
            try:
                layout.write_json(fd, clean.storage.RELEASE, {'storage': note, 'reason': 'fixture ended'})
            finally:
                os.close(fd)
    finally:
        root.close()
    if present:
        parent = os.open(base / 'qd-root' / layout.RUNS, layout.DIRECTORY)
        try:
            os.mkdir(run, 0o700, dir_fd=parent)
        finally:
            os.close(parent)
    return run


def reservation_bytes(project, run):
    folder = project / '.testruns' / layout.RESULTS / run
    return {name: (folder / name).read_bytes()
            for name in (clean.storage.RECORD, clean.storage.RELEASE) if (folder / name).is_file()}


def test_released_reservations_with_absent_scratch_do_not_refuse(project, capsys, monkeypatch):
    work = linked(project)
    commit(project, 'later', b'main')
    base, ident = open_stand(project, monkeypatch)
    first = plant(project, base, ident)
    second = plant(project, base, ident)
    missing = (project / 'missing-memory-base').resolve()
    previous = plant(project, missing, [1, 2, 3], boot='previous-boot')
    shifted = plant(project, base, [ident[0], ident[1], ident[2] + 1], boot='previous-boot')
    saved = {run: reservation_bytes(project, run) for run in (first, second, previous, shifted)}
    assert cli.main(command(work), []) == 0
    assert 'removed worktree' in capsys.readouterr().out
    assert not work.exists() and work not in gitops.worktrees(project)
    for run, files in saved.items():
        assert reservation_bytes(project, run) == files
    assert not missing.exists()
    for run in (first, second, shifted):
        assert not (base / 'qd-root' / layout.RUNS / run).exists()


def test_unreleased_reservation_still_refuses(project, capsys, monkeypatch):
    work = linked(project)
    base, ident = open_stand(project, monkeypatch)
    run = plant(project, base, ident, release=False)
    saved = reservation_bytes(project, run)
    refuse(work, command(work), capsys, 'outstanding run')
    assert reservation_bytes(project, run) == saved


def test_unreadable_reservation_still_refuses(project, capsys):
    work = linked(project)
    run = layout.new_run_id()
    root = layout.Root(project)
    try:
        fd = root.child(layout.RESULTS, run, create=True)
        os.close(fd)
    finally:
        root.close()
    path = project / '.testruns' / layout.RESULTS / run / clean.storage.RECORD
    path.write_bytes(b'{')
    refuse(work, command(work), capsys, 'outstanding run')
    assert path.read_bytes() == b'{'


def test_released_reservation_with_scratch_present_still_refuses(project, capsys, monkeypatch):
    work = linked(project)
    base, ident = open_stand(project, monkeypatch)
    run = plant(project, base, ident, present=True)
    saved = reservation_bytes(project, run)
    refuse(work, command(work), capsys, 'outstanding run')
    assert reservation_bytes(project, run) == saved
    assert (base / 'qd-root' / layout.RUNS / run).is_dir()


def test_active_released_reservation_still_refuses(project, capsys, monkeypatch):
    work = linked(project)
    base, ident = open_stand(project, monkeypatch)
    run = plant(project, base, ident)
    saved = reservation_bytes(project, run)
    root = layout.Root(project)
    guard = layout.RunGuard(root, run)
    try:
        guard.acquire()
        refuse(work, command(work), capsys, 'outstanding run')
    finally:
        guard.release()
        root.close()
    assert reservation_bytes(project, run) == saved
    assert not (base / 'qd-root' / layout.RUNS / run).exists()


def test_malformed_release_still_refuses(project, capsys, monkeypatch):
    work = linked(project)
    base, ident = open_stand(project, monkeypatch)
    run = plant(project, base, ident, malformed=True)
    saved = reservation_bytes(project, run)
    refuse(work, command(work), capsys, 'outstanding run')
    assert reservation_bytes(project, run) == saved


def test_unproved_same_boot_absence_still_refuses(project, capsys):
    work = linked(project)
    missing = (project / 'missing-memory-base').resolve()
    run = plant(project, missing, [1, 2, 3], boot=clean.procs.boot_id())
    saved = reservation_bytes(project, run)
    refuse(work, command(work), capsys, 'outstanding run')
    assert reservation_bytes(project, run) == saved
    assert not missing.exists()


def test_rebooted_root_with_scratch_present_still_refuses(project, capsys, monkeypatch):
    work = linked(project)
    base, ident = open_stand(project, monkeypatch)
    run = plant(project, base, [ident[0], ident[1], ident[2] + 1], present=True, boot='previous-boot')
    saved = reservation_bytes(project, run)
    refuse(work, command(work), capsys, 'outstanding run')
    assert reservation_bytes(project, run) == saved
    assert (base / 'qd-root' / layout.RUNS / run).is_dir()


def test_disk_scratch_still_refuses_beside_a_released_reservation(project, capsys, monkeypatch):
    work = linked(project)
    base, ident = open_stand(project, monkeypatch)
    run = plant(project, base, ident)
    saved = reservation_bytes(project, run)
    root = layout.Root(project)
    try:
        fd = root.child(layout.RUNS)
        try:
            os.mkdir('disk', 0o700, dir_fd=fd)
        finally:
            os.close(fd)
    finally:
        root.close()
    refuse(work, command(work), capsys, 'outstanding run')
    assert reservation_bytes(project, run) == saved
