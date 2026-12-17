"""Ordinary storage selection, measurement and recovery, with synthetic projects and small files."""
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.testrunner import clean, gitops, owned, scratch
from tests.testrunner.layout import RESULTS, RUNS, Refused, Root, identity, new_run_id


def stand_in_memory(monkeypatch, memory: Path, kind: str = 'tmpfs') -> None:
    """The real filesystem reading names ``memory`` (and what is under it) as memory, by path: the stand-in lies on
    whatever the test's own folder is, memory or disk, so a test of reopening runs where no memory is available."""
    real = scratch.physical_filesystem

    def reading(fd):
        where = Path(os.readlink(f'/proc/self/fd/{fd}'))
        return kind if where == memory or memory in where.parents else real(fd)
    monkeypatch.setattr(scratch, 'physical_filesystem', reading)


@pytest.fixture
def project(tmp_path, monkeypatch):
    project = tmp_path / 'synthetic-project'
    project.mkdir()
    gitops.git(project, 'init', '-q')
    (project / '.gitignore').write_text('.testruns/\n')
    memory = tmp_path / 'memory'
    memory.mkdir()
    # Selection and admission both see only this stand-in memory folder, never the machine's real memory.
    monkeypatch.setattr(scratch, 'choose', lambda: (memory, 'tmpfs'))
    monkeypatch.setattr(scratch, 'choices', lambda bound=scratch.BOUND: iter([(memory, 'tmpfs')]))
    monkeypatch.setattr(scratch, 'filesystem', lambda fd: 'tmpfs')
    stand_in_memory(monkeypatch, memory)
    device, measure = memory.stat().st_dev, os.fstatvfs

    def room(fd):  # ample room on the stand-in's device, measured truthfully elsewhere
        if os.fstat(fd).st_dev == device:
            return SimpleNamespace(f_bavail=64 * 1024 ** 3, f_frsize=1, f_flag=0)
        return measure(fd)
    monkeypatch.setattr(os, 'fstatvfs', room)
    root = Root(project)
    try:
        yield root
    finally:
        root.close()


def test_candidates_follow_requested_order(monkeypatch, tmp_path):
    assert scratch.candidates({'TMPDIR': str(tmp_path)}) == [tmp_path, Path('/dev/shm'), Path('/tmp')]
    assert scratch.candidates({'TMPDIR': '/tmp'}) == [Path('/tmp'), Path('/dev/shm')]


def test_filesystem_type_comes_from_statfs(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert scratch.filesystem(fd) in (None, 'tmpfs', 'ramfs')
    finally:
        os.close(fd)


def test_selection_uses_first_memory_candidate_with_space(monkeypatch, tmp_path):
    first, second = tmp_path / 'first', tmp_path / 'second'
    first.mkdir()
    second.mkdir()
    monkeypatch.setattr(scratch, 'candidates', lambda: [first, second])
    calls = iter((None, 'tmpfs'))
    monkeypatch.setattr(scratch, 'filesystem', lambda fd: next(calls))
    assert scratch.choose(bound=1) == (second, 'tmpfs')


def test_no_usable_memory_is_a_disk_fallback(project, monkeypatch, capsys):
    monkeypatch.setattr(scratch, 'choose', lambda: None)
    monkeypatch.setattr(scratch, 'choices', lambda bound=scratch.BOUND: iter(()))
    run = new_run_id()
    result = scratch.prepare(project, run)
    assert result['kind'] == 'disk'
    assert 'room for a 4 GiB reservation plus the 8 GiB margin' in result['reason']
    assert scratch.path(project, run) == project.path / RUNS / run
    assert scratch.record(project, run) is None
    assert 'working files on disk' in capsys.readouterr().out


def test_space_lost_at_recheck_falls_back_without_a_reservation(project, monkeypatch):
    monkeypatch.setattr(os, 'fstatvfs', lambda fd: SimpleNamespace(f_bavail=0, f_frsize=4096))
    run = new_run_id()
    assert scratch.prepare(project, run)['kind'] == 'disk'
    assert scratch.pending(project) == []


def make_run(root):
    run = new_run_id()
    selected = scratch.prepare(root, run)
    fd = scratch.child(root, run)
    state = {'run': run, 'change': 'synthetic-change', 'boot': selected['boot'], 'scratch': identity(os.fstat(fd)),
             'owner': owned.mark(fd)}
    clean.record(root, run, state)
    os.close(fd)
    return run, selected, state


def test_memory_scratch_is_separate_from_durable_results_and_retires(project):
    run, selected, state = make_run(project)
    folder = scratch.path(project, run)
    assert folder == Path(selected['path'])
    assert not folder.is_relative_to(project.path)
    assert (project.path / RESULTS / run / scratch.RECORD).is_file()
    assert scratch.record(project, run)['root'] == folder.parent.parent.name
    (folder / 'working-file').write_text('synthetic working files')
    parent = scratch.parent(project, run)
    try:
        outcome = clean.retire_run(project, parent, run, state)
    finally:
        os.close(parent)
    assert outcome['outcome'] == 'complete'
    assert not folder.exists()
    assert clean.discard_records(project, run, state, outcome)['outcome'] == 'complete'
    assert scratch.pending(project) == []
    assert (project.path / RESULTS / run).is_dir()


def test_legacy_disk_scratch_still_retires(project):
    run = new_run_id()
    fd = project.child(RUNS, run)
    info = os.fstat(fd)
    state = {'scratch': [info.st_dev, info.st_ino, info.st_uid], 'owner': owned.mark(fd)}
    os.close(fd)
    parent = project.child(RUNS)
    try:
        assert clean.retire_run(project, parent, run, state)['outcome'] == 'complete'
    finally:
        os.close(parent)
    assert not (project.path / RUNS / run).exists()


def test_measurement_counts_hard_linked_contents_once(tmp_path):
    first = tmp_path / 'first'
    first.write_bytes(b'small synthetic contents')
    os.link(first, tmp_path / 'second')
    measured = scratch.usage(tmp_path)
    assert measured['files'] == 1
    assert measured['bytes'] >= first.stat().st_size


def test_monitor_records_peak_and_refuses_after_small_synthetic_bound(tmp_path):
    monitor = scratch.Monitor(tmp_path, bound=1)
    monitor.check(force=True)
    (tmp_path / 'working-file').write_bytes(b'example')
    with pytest.raises(Refused, match='bound'):
        monitor.check(force=True)
    assert monitor.exceeded
    assert monitor.peak['files'] == 1


@pytest.fixture
def temporarily_unreadable_scratch(tmp_path, monkeypatch):
    child = tmp_path / 'temporarily-unreadable'
    child.mkdir()
    observation = SimpleNamespace(child=child, blocked=True, now=10.0)
    opened = os.open

    def open_child(path, flags, mode=0o777, *, dir_fd=None):
        if observation.blocked and dir_fd is not None and path == child.name:
            raise PermissionError('synthetic child permission change')
        return opened(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(scratch.os, 'open', open_child)
    monkeypatch.setattr(scratch, 'time', SimpleNamespace(monotonic=lambda: observation.now))
    return observation


def test_monitor_measures_again_after_a_brief_permission_change(tmp_path, temporarily_unreadable_scratch):
    sample = temporarily_unreadable_scratch
    (sample.child / 'inside').write_bytes(b'synthetic')
    monitor = scratch.Monitor(tmp_path)
    with pytest.raises(Refused, match='cannot measure'):
        scratch.usage(tmp_path)
    monitor.check()
    assert monitor.peak['files'] == 0
    sample.blocked = False
    sample.now += scratch.INTERVAL
    monitor.check()
    assert monitor.peak['files'] == 1
    monitor.check(final=True)


@pytest.mark.parametrize('inside', [False, True], ids=['visible', 'revealed'])
def test_monitor_enforces_the_bound_during_or_after_a_partial_sample(
        tmp_path, temporarily_unreadable_scratch, inside):
    sample = temporarily_unreadable_scratch
    bound = 2 * scratch.METADATA_ALLOWANCE
    parent = sample.child if inside else tmp_path
    with (parent / 'oversized').open('wb') as stream:
        stream.truncate(bound + 1)
    monitor = scratch.Monitor(tmp_path, bound=bound)
    if inside:
        monitor.check()
        sample.blocked = False
        sample.now += scratch.INTERVAL
    with pytest.raises(Refused, match='exceeded'):
        monitor.check()
    assert monitor.exceeded


@pytest.mark.parametrize('final', [False, True], ids=['persistent', 'final'])
def test_monitor_requires_a_complete_sample_at_finalization_or_after_grace(
        tmp_path, temporarily_unreadable_scratch, final):
    sample = temporarily_unreadable_scratch
    monitor = scratch.Monitor(tmp_path)
    monitor.check()
    if not final:
        sample.now += scratch.UNREADABLE_GRACE
    with pytest.raises(Refused, match='child directory is unreadable'):
        monitor.check(final=final)
    assert not monitor.exceeded


def test_plain_temp_is_project_owned_and_reused_by_direct_workers(project, monkeypatch):
    folder = scratch.plain(project.project)
    assert folder.name == 't'
    assert folder.parent.name == scratch.project_name(project.project)
    monkeypatch.setenv('TMPDIR', str(folder))
    assert scratch.plain(project.project) == folder


def drive(monkeypatch, *memory):
    """filesystem() names the folders of `memory`, and what is under them, as memory, and every other as a drive."""
    def reading(fd):
        where = Path(os.readlink(f'/proc/self/fd/{fd}'))
        return 'tmpfs' if any(where == folder or folder in where.parents for folder in memory) else None
    monkeypatch.setattr(scratch, 'filesystem', reading)


@pytest.fixture
def bases(tmp_path, monkeypatch):
    """A checkout with a TMPDIR inside it, a memory base and two drive bases, all synthetic and under tmp_path."""
    root = Path(os.path.realpath(tmp_path))
    folders = SimpleNamespace(checkout=root / 'checkout', memory=root / 'memory', first=root / 'first',
                              second=root / 'second')
    for folder in vars(folders).values():
        folder.mkdir(mode=0o700)
    folders.inside = folders.checkout / 'tmp'
    folders.inside.mkdir(mode=0o700)
    folders.project = folders.checkout  # a checkout of its own: the git project is the checkout itself
    drive(monkeypatch, folders.memory)
    monkeypatch.setenv('TMPDIR', str(folders.inside))
    monkeypatch.setattr(scratch, 'DISK_BASES', (folders.memory, folders.first, folders.second))
    return folders


def test_plain_disk_passes_over_a_base_inside_the_checkout_and_one_in_memory(bases):
    folder, fd = scratch.plain_disk(bases.project, (bases.checkout, bases.project))
    os.close(fd)
    assert folder == bases.first / scratch.project_name(bases.project) / 't' and folder.is_dir()
    assert not list(bases.inside.iterdir()) and not list(bases.memory.iterdir())  # nothing made there
    assert os.lstat(folder).st_mode & 0o777 == os.lstat(folder.parent).st_mode & 0o777 == 0o700


def test_plain_disk_passes_over_a_root_that_is_not_its_own(bases):
    squatted = bases.first / scratch.project_name(bases.project)
    squatted.mkdir(mode=0o700)
    squatted.chmod(0o777)  # writable by others: never ours to use
    folder, fd = scratch.plain_disk(bases.project, (bases.checkout,))
    os.close(fd)
    assert folder == bases.second / scratch.project_name(bases.project) / 't'
    assert not list(squatted.iterdir())


def test_plain_disk_refuses_naming_each_base_and_makes_nothing_in_the_checkout(bases, monkeypatch):
    monkeypatch.setattr(scratch, 'DISK_BASES', (bases.memory, bases.checkout / 'absent'))
    with pytest.raises(Refused) as refused:
        scratch.plain_disk(bases.project, (bases.checkout,))
    text = str(refused.value)
    assert f'{bases.inside}: inside the checkout' in text and f'{bases.memory}: in memory' in text
    assert f'{bases.checkout / "absent"}: inside the checkout' in text
    assert f'set TMPDIR to a writable folder on a drive outside {bases.checkout}' in text
    assert not list(bases.inside.iterdir()) and sorted(p.name for p in bases.checkout.iterdir()) == ['tmp']


def test_plain_disk_refuses_a_drive_base_it_cannot_write(bases, monkeypatch):
    monkeypatch.delenv('TMPDIR')
    monkeypatch.setattr(scratch, 'DISK_BASES', (bases.first,))
    bases.first.chmod(0o500)
    try:
        with pytest.raises(Refused, match=f'{bases.first}: not writable'):
            scratch.plain_disk(bases.project, (bases.checkout,))
    finally:
        bases.first.chmod(0o700)
    assert not list(bases.first.iterdir())


def test_a_worker_reopens_the_controllers_folder_and_never_makes_one(bases):
    folder, fd = scratch.plain_disk(bases.project, (bases.checkout,))
    os.close(fd)
    assert scratch.plain_given(bases.project, folder, (bases.checkout,)) == folder
    absent = bases.second / scratch.project_name(bases.project) / 't'
    with pytest.raises(FileNotFoundError):
        scratch.plain_given(bases.project, absent, (bases.checkout,))
    assert not absent.parent.exists()


def test_a_worker_refuses_a_folder_inside_the_checkout_or_of_another_project(bases):
    inside = bases.inside / scratch.project_name(bases.project) / 't'
    with pytest.raises(Refused, match='inside the checkout'):
        scratch.plain_given(bases.project, inside, (bases.checkout,))
    with pytest.raises(Refused, match="not this project's plain pytest folder"):
        scratch.plain_given(bases.project, bases.first / 'qd-0-other' / 't', (bases.checkout,))
    with pytest.raises(Refused, match="not this project's plain pytest folder"):
        scratch.plain_given(bases.project, bases.project / '.testruns' / 't', (bases.checkout,))


def test_a_worker_reopens_a_memory_folder_as_memory(bases):
    where, fd = scratch.memory_root(bases.project, bases.memory)
    try:
        os.close(scratch.open_child(fd, 't', where / 't', create=True, device=os.fstat(fd).st_dev))
    finally:
        os.close(fd)
    assert scratch.plain_given(bases.project, where / 't', (bases.checkout,)) == where / 't'


def test_the_controller_hands_its_folder_to_each_worker():
    import tests.conftest as conftest
    node = SimpleNamespace(config=SimpleNamespace(_qd_scratch_path=Path('/synthetic/qd-0-x/t')), workerinput={})
    conftest.pytest_configure_node(node)
    assert node.workerinput == {conftest.PLAIN_TEMP_INPUT: '/synthetic/qd-0-x/t'}
    tool = SimpleNamespace(config=SimpleNamespace(), workerinput={})  # a tool run gives its workers none
    conftest.pytest_configure_node(tool)
    assert tool.workerinput == {}


def test_explicit_basetemp_outside_automatic_tmpdir_is_included(tmp_path):
    automatic, explicit = tmp_path / 'automatic', tmp_path / 'explicit'
    automatic.mkdir()
    explicit.mkdir()
    (explicit / 'working-file').write_text('synthetic contents')
    monitor = scratch.Monitor(automatic, extra=[explicit])
    monitor.check(force=True)
    assert monitor.peak['files'] == 1
    assert monitor.peak['bytes'] > 0


@pytest.fixture
def sampled(monkeypatch):
    """Each actual sample of a root (scratch._usage, opened or not) signals the test, which acts on that event:
    no sleep, no interval."""
    actions, real = {}, scratch._usage

    def usage(path, **kwargs):
        try:
            return real(path, **kwargs)
        finally:
            for action in actions.pop(Path(path), []):
                action()

    monkeypatch.setattr(scratch, '_usage', usage)
    return lambda path, action: actions.setdefault(Path(path), []).append(action)


def test_a_deferred_basetemp_is_nothing_until_made_and_refuses_once_gone(tmp_path, sampled):
    """pytest makes a given --basetemp only when a test first asks for tmp_path. The make and the removal each
    follow an actual sample of it, by its signal."""
    automatic, basetemp = tmp_path / 'automatic', tmp_path / 'child-tmp'
    automatic.mkdir()
    monitor = scratch.Monitor(automatic, deferred=[basetemp])

    def make():
        basetemp.mkdir()
        (basetemp / 'working-file').write_text('synthetic contents')

    sampled(basetemp, make)
    monitor.check(force=True)  # the sample that found nothing: no refusal, nothing counted; then it is made
    assert monitor.peak['files'] == 0 and basetemp not in monitor.seen and basetemp.is_dir()

    def remove():
        (basetemp / 'working-file').unlink()
        basetemp.rmdir()

    sampled(basetemp, remove)
    monitor.check(force=True)  # the sample that measured it; then it is removed
    assert monitor.peak['files'] == 1 and basetemp in monitor.seen and not basetemp.exists()
    with pytest.raises(scratch.Refused, match=r'cannot measure working files at .*child-tmp: FileNotFoundError'):
        monitor.check(force=True)  # it was there and is gone: a refusal, as before


def test_a_deferred_basetemp_never_made_ends_with_nothing_and_no_refusal(tmp_path):
    automatic = tmp_path / 'automatic'
    automatic.mkdir()
    monitor = scratch.Monitor(automatic, deferred=[tmp_path / 'never-made'])
    monitor.check(final=True)
    assert monitor.peak['files'] == 0


def test_every_other_root_and_every_other_error_stays_strict(tmp_path):
    present = tmp_path / 'present'
    present.mkdir()
    with pytest.raises(scratch.Refused, match='FileNotFoundError'):
        scratch.Monitor(tmp_path / 'absent-primary').check(force=True)  # before any sample: the primary refuses
    with pytest.raises(scratch.Refused, match='FileNotFoundError'):
        scratch.Monitor(present, extra=[tmp_path / 'absent-extra']).check(force=True)  # an extra is not deferred
    with pytest.raises(scratch.Refused, match='FileNotFoundError'):
        scratch.usage(tmp_path / 'absent')  # a one-shot measure has no 'not yet'
    closed = tmp_path / 'closed'
    closed.mkdir(mode=0o000)
    try:
        with pytest.raises(scratch.Refused, match='PermissionError'):
            scratch.Monitor(present, deferred=[closed]).check(force=True)  # deferred, but not ENOENT
    finally:
        closed.chmod(0o700)


@pytest.mark.parametrize('overlap', ['equals the primary', 'contains the primary', 'equals an extra',
                                     'contains an extra'])
def test_a_deferred_root_that_is_or_holds_a_strict_root_is_strict(tmp_path, overlap):
    primary, extra = tmp_path / 'root' / 'primary', tmp_path / 'root' / 'extra'
    deferred = {'equals the primary': primary, 'contains the primary': tmp_path / 'root',
                'equals an extra': extra, 'contains an extra': tmp_path / 'root'}[overlap]
    monitor = scratch.Monitor(primary, extra=[extra] if 'extra' in overlap else [], deferred=[deferred])
    assert monitor.deferred == set(), 'it never stands in for a strict root'
    with pytest.raises(scratch.Refused, match='FileNotFoundError'):
        monitor.check(force=True)  # nothing was made: the strict root's absence refuses, before any sample


def test_a_deferred_root_inside_the_primary_is_counted_once_and_refuses_once_seen_and_gone(tmp_path):
    primary = tmp_path / 'primary'
    primary.mkdir()
    basetemp = primary / 'child-tmp'
    monitor = scratch.Monitor(primary, deferred=(root for root in [basetemp]))  # an iterable read once
    assert monitor.paths == [primary] and monitor.deferred == {basetemp}
    monitor.check(force=True)  # not made yet: nothing, no refusal
    basetemp.mkdir()
    (basetemp / 'working-file').write_text('synthetic contents')
    monitor.check(force=True)
    assert monitor.peak['files'] == 1 and basetemp in monitor.seen  # by the primary's walk alone: counted once
    (basetemp / 'working-file').unlink()
    basetemp.rmdir()
    with pytest.raises(scratch.Refused, match=r'child-tmp: FileNotFoundError'):
        monitor.check(force=True)  # seen, then gone: not silent for being inside the primary


@pytest.mark.parametrize('holder', ['a strict extra', 'a deferred root made strict'])
def test_a_strict_root_inside_another_keeps_its_own_check_and_is_counted_once(tmp_path, holder):
    root, primary = tmp_path / 'root', tmp_path / 'root' / 'primary'
    primary.mkdir(parents=True)
    (primary / 'working-file').write_text('synthetic contents')
    options = dict(extra=[root]) if holder == 'a strict extra' else dict(deferred=[root])
    monitor = scratch.Monitor(primary, **options)
    assert monitor.paths == [root] and monitor.required == [primary]
    monitor.check(force=True)
    assert monitor.peak['files'] == 1  # the enclosing walk counts it; its own check adds nothing
    (primary / 'working-file').unlink()
    primary.rmdir()
    with pytest.raises(scratch.Refused, match=r'primary: FileNotFoundError'):
        monitor.check(force=True)  # the enclosing root is there, the strict one is gone


def test_the_observer_process_is_handed_the_roots_as_given_and_keeps_each_check(tmp_path):
    root, primary = tmp_path / 'root', tmp_path / 'root' / 'primary'
    primary.mkdir(parents=True)
    monitor = scratch.Monitor(primary, extra=[root])
    observer = scratch.PlainMonitor(monitor.path, monitor.extra, monitor.requested)  # as conftest hands it
    primary.rmdir()
    report = observer.finish()
    assert 'primary: FileNotFoundError' in report['refusal']


def test_the_observer_process_reads_a_deferred_basetemp_made_late_and_one_never_made(tmp_path):
    """The real observer subprocess, ended by its stdin's end, which is its final measure: an event, never a time."""
    automatic, late, never = tmp_path / 'automatic', tmp_path / 'late', tmp_path / 'never'
    automatic.mkdir()
    observer = scratch.PlainMonitor(automatic, [], [late, never])
    late.mkdir()
    (late / 'working-file').write_text('synthetic contents')
    report = observer.finish()
    assert report['refusal'] is None and report['peak']['files'] == 1
    assert observer.process.poll() == 0


def test_the_observer_process_keeps_an_absent_ordinary_root_a_refusal(tmp_path):
    automatic = tmp_path / 'automatic'
    automatic.mkdir()
    observer = scratch.PlainMonitor(automatic, [tmp_path / 'absent-extra'])
    report = observer.finish()
    assert 'FileNotFoundError' in report['refusal']


def test_plain_observer_finishes_without_leaving_a_process(tmp_path):
    observer = scratch.PlainMonitor(tmp_path)
    report = observer.finish()
    assert report['refusal'] is None
    assert observer.process.poll() == 0


def test_recovery_retires_records_after_reboot_removes_memory_scratch(project, monkeypatch):
    monkeypatch.setattr(clean.procs, 'boot_id', lambda: 'synthetic-before-reboot')
    run, selected, state = make_run(project)
    parent = scratch.parent(project, run)
    try:
        assert owned.retire(parent, run, state['scratch'], Path(selected['path']), state['owner'])['outcome'] == 'complete'
    finally:
        os.close(parent)
    Path(selected['path']).parent.rmdir()
    Path(selected['path']).parent.parent.rmdir()
    monkeypatch.setattr(clean.procs, 'boot_id', lambda: 'synthetic-after-reboot')
    lines = clean.recover(project, 'synthetic-change')
    assert any('absent memory scratch retired' in line for line in lines)
    assert scratch.pending(project) == []
    assert (project.path / RESULTS / run / 'result.json').is_file()


PLAIN_EXAMPLE = """import os
from pathlib import Path

from tests.conftest import ROOT, socket_project
from tests.testrunner import layout, scratch


def test_ordinary_temp(tmp_path):
    temporary = Path(os.environ['TMPDIR'])
    assert temporary == tmp_path
    assert temporary.is_dir()
    assert any(parent.name == layout.PLAIN_TEMP for parent in tmp_path.parents)
    if os.environ['EXPECT_STORAGE'] == 'memory':
        assert scratch.in_memory(tmp_path)
    else:
        assert not scratch.in_memory(tmp_path)
        fallback = next(parent for parent in tmp_path.parents if parent.name == layout.PLAIN_TEMP)
        assert fallback.parent.name == scratch.project_name(socket_project())
        assert fallback.parent.parent in (Path(os.environ['EXPECT_BASE']), *scratch.DISK_BASES)
        assert not tmp_path.is_relative_to(socket_project()) and not tmp_path.is_relative_to(ROOT)
"""

FORCE_DISK = """import tests.testrunner.scratch as scratch

scratch.choose = lambda *args, **kwargs: None
"""


def plain_pytest(tmp_path, expect, plugins=()):
    """Direct pytest of one example under the project's conftest, as a contributor runs it. The inner run
    keeps the socket anchor this session validated; the separate project temp root is
    independent of that fixed-length socket anchor."""
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[2]
    (tmp_path / 'test_direct.py').write_text(PLAIN_EXAMPLE)
    (tmp_path / 'force_disk.py').write_text(FORCE_DISK)
    env = {key: value for key, value in os.environ.items()
           if key not in ('TESTRUNS_RUN', 'TESTRUN_EVIDENCE', 'TESTRUN_SESSION_RECORDS',
                          'TMUX', 'TMUX_PANE', 'QD_TMUX_SOCKET')}
    path = [str(root), str(tmp_path), *filter(None, os.environ.get('PYTHONPATH', '').split(os.pathsep))]
    env.update(PYTHONPATH=os.pathsep.join(path), PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',
               PYTEST_ADDOPTS='', TMPDIR=str(tmp_path), OPENBLAS_NUM_THREADS='1', EXPECT_STORAGE=expect,
               EXPECT_BASE=str(tmp_path),
               TMUX_TMPDIR=str(Path(os.environ['TMUX_TMPDIR']).parent))  # the session's container's anchor
    options = [item for plugin in plugins for item in ('-p', plugin)]
    done = subprocess.run([sys.executable, '-m', 'pytest', '-q', *options, '-p', 'tests.conftest',
                           '-c', str(root / 'pyproject.toml'), str(tmp_path / 'test_direct.py')],
                          env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def test_plain_pytest_default_tmpdir_and_basetemp_use_owned_memory(tmp_path):
    if scratch.choose() is None:
        pytest.skip('no writable executable tmpfs/ramfs has 4 GiB free: the fallback test covers this machine')
    assert 'working files on disk' not in plain_pytest(tmp_path, 'memory')


def test_plain_pytest_falls_back_to_the_drive_outside_the_checkout_without_memory(tmp_path, monkeypatch):
    # The modelled drive (TESTRUNS_CI_DISK=1) takes this test's own folder as the first base, so the inner run's
    # fallback lies in it and goes with it; a real drive base is the same code (test_plain_disk_*).
    monkeypatch.setenv(scratch.CI_DISK_ENV, '1')
    output = plain_pytest(tmp_path, 'disk', plugins=('force_disk',))
    assert 'pytest: working files on disk: no writable executable tmpfs/ramfs has 4 GiB free' in output


def test_an_outstanding_memory_run_leaves_the_next_its_own_reservation_and_each_retires_only_its_own(project, capsys):
    run, selected, state = make_run(project)
    later, later_selected, later_state = make_run(project)
    assert (selected['kind'], later_selected['kind']) == ('tmpfs', 'tmpfs')
    assert scratch.path(project, run) != scratch.path(project, later)
    assert scratch.pending(project) == sorted([run, later])
    assert 'working files on disk' not in capsys.readouterr().out
    (scratch.path(project, later) / 'still-working').write_text('kept')
    parent = scratch.parent(project, run)
    try:
        outcome = clean.retire_run(project, parent, run, state)
    finally:
        os.close(parent)
    assert clean.discard_records(project, run, state, outcome)['outcome'] == 'complete'
    assert not scratch.path(project, run).exists() and scratch.pending(project) == [later]
    assert (scratch.path(project, later) / 'still-working').read_text() == 'kept', 'the peer is untouched'
    parent = scratch.parent(project, later)
    try:
        outcome = clean.retire_run(project, parent, later, later_state)
    finally:
        os.close(parent)
    assert clean.discard_records(project, later, later_state, outcome)['outcome'] == 'complete'


def test_the_ci_layout_skip_fires_exactly_when_the_refusal_would(project, monkeypatch, tmp_path):
    """The nested CI gates skip by name iff a fresh project would be refused, on the same measurement."""
    from tests.integration import test_testrun_ci_layout_corrections as corrections
    from tests.integration import test_testrun_ci_layout_gates as gates
    from tests.integration import test_testrun_tests_origin as origin
    from tests.integration.testrun_synthetic import skip_without_ci_memory

    named = (
        gates.test_a_ci_layout_run_tests_the_target_in_an_independent_repository_and_touches_no_project_git,
        gates.test_counts_are_withheld_when_the_measured_session_layout_is_not_cis,
        gates.test_an_abandoned_ci_layout_run_is_held_on_an_untrustworthy_state_and_recovered_on_its_own,
        corrections.test_a_package_that_resolves_from_the_ci_venv_inside_the_checkout_is_refused,
        origin.test_tests_from_outside_the_checkouts_tests_folder_refuses_before_pytest,
    )
    assert [fn.__ci_memory_skip__ for fn in named] == [skip_without_ci_memory] * len(named)
    marks = [mark for mark in named[-1].pytestmark if mark.name == 'parametrize']
    assert marks[0].kwargs['ids'] == ['regular-elsewhere', 'namespace-portion-elsewhere']

    def no_room(bound=scratch.BOUND, physical=False):
        assert physical is True and bound == scratch.BOUND + scratch.MARGIN
        return iter(())

    monkeypatch.setattr(scratch, 'choices', no_room)
    assert scratch.eligible_memory(None, physical=True) is None
    with pytest.raises(Refused) as refused:
        scratch.prepare(project, new_run_id(), memory_required=True)
    assert str(refused.value) == scratch.NO_CI_MEMORY
    with pytest.raises(pytest.skip.Exception) as skipped:
        skip_without_ci_memory()
    assert skipped.value.msg == scratch.NO_CI_MEMORY

    base = tmp_path / 'ci-base'
    base.mkdir()

    def room(bound=scratch.BOUND, physical=False):
        assert physical is True and bound == scratch.BOUND + scratch.MARGIN
        return iter([(base, 'tmpfs')])

    monkeypatch.setattr(scratch, 'choices', room)
    monkeypatch.setattr(scratch, 'physical_filesystem', lambda fd: 'tmpfs')
    assert scratch.eligible_memory(project, physical=True) == (base, 'tmpfs')
    skip_without_ci_memory()
    selected = scratch.prepare(project, new_run_id(), memory_required=True)
    assert selected['kind'] == 'tmpfs'


def test_empty_files_and_directories_are_charged_for_metadata(tmp_path):
    (tmp_path / 'empty-file').touch()
    (tmp_path / 'empty-directory').mkdir()
    measured = scratch.usage(tmp_path)
    assert measured['metadata_allowance_bytes'] == 2 * scratch.METADATA_ALLOWANCE
    assert measured['bytes'] >= 2 * scratch.METADATA_ALLOWANCE


# -- a recorded reservation is reopened by its real filesystem; what is not that reservation is refused --------------

@pytest.mark.parametrize('flag', [False, True], ids=['no-flag', 'disk-flag'])
def test_a_recorded_memory_reservation_is_reopened_with_the_disk_flag_or_without(project, monkeypatch, flag):
    run, _, _ = make_run(project)
    if flag:
        monkeypatch.setenv(scratch.CI_DISK_ENV, '1')
        monkeypatch.setattr(scratch, 'filesystem', lambda fd: None)  # the disk model: nothing is memory
    parent = scratch.parent(project, run)
    os.close(parent)
    fd = scratch.child(project, run, create=False)
    os.close(fd)


@pytest.mark.parametrize('flag', [False, True], ids=['no-flag', 'disk-flag'])
@pytest.mark.parametrize('case', ['replaced', 'on-disk', 'identity', 'owner'])
def test_what_is_not_the_recorded_reservation_is_refused(project, monkeypatch, case, flag):
    run, _, _ = make_run(project)
    record = scratch.record(project, run)
    root = Path(record['base']) / record['root']
    if flag:
        monkeypatch.setenv(scratch.CI_DISK_ENV, '1')
        monkeypatch.setattr(scratch, 'filesystem', lambda fd: None)
    if case == 'replaced':
        root.rename(root.with_name(root.name + '-moved'))
        root.mkdir(mode=0o700)
        words = 'recorded memory root identity changed'
    elif case == 'on-disk':
        monkeypatch.setattr(scratch, 'physical_filesystem', lambda fd: None)  # the base is no longer memory
        words = 'recorded working storage is no longer tmpfs or ramfs'
    elif case == 'identity':
        data = json.loads((project.path / RESULTS / run / scratch.RECORD).read_text())
        data['identity'] = [data['identity'][0], data['identity'][1] + 1, data['identity'][2]]
        (project.path / RESULTS / run / scratch.RECORD).write_text(json.dumps(data))
        words = 'recorded memory root identity changed'
    else:
        owner, opening = os.stat(root).st_uid, scratch.memory_root

        def as_another_user(*args, **kwargs):  # only the recorded root's own opening reads another owner
            with monkeypatch.context() as patch:
                patch.setattr(os, 'getuid', lambda: owner + 1)
                return opening(*args, **kwargs)
        monkeypatch.setattr(scratch, 'memory_root', as_another_user)
        words = re.escape(f'{root} belongs to uid')
    with pytest.raises(Refused, match=words):
        os.close(scratch.parent(project, run, create=False))


def test_keep_names_a_refused_reopen_and_says_no_scratch_only_when_none_is_shown(project, monkeypatch):
    from types import SimpleNamespace as Args
    gitops.git(project.path, '-c', 'user.name=synthetic', '-c', 'user.email=synthetic@example.invalid',
               'commit', '-q', '--allow-empty', '-m', 'synthetic')  # keep resolves the project by its commit
    run, _, _ = make_run(project)
    monkeypatch.chdir(project.path)
    monkeypatch.setattr(scratch, 'physical_filesystem', lambda fd: None)  # its recorded memory is not memory now
    with pytest.raises(Refused, match=(f'^run {run}: its scratch could not be reopened, so nothing was kept: .*'
                                       'recorded working storage is no longer tmpfs or ramfs$')):
        clean.keep(Args(run=run, reason='synthetic keep'))
    monkeypatch.undo()
    stand_in = Path(scratch.record(project, run)['base'])
    stand_in_memory(monkeypatch, stand_in)
    monkeypatch.setattr(scratch, 'filesystem', lambda fd: 'tmpfs')
    monkeypatch.chdir(project.path)
    import shutil
    shutil.rmtree(scratch.path(project, run))  # the run's scratch is shown gone
    with pytest.raises(Refused, match=f'^run {run} has no scratch left to keep; '):
        clean.keep(Args(run=run, reason='synthetic keep'))
