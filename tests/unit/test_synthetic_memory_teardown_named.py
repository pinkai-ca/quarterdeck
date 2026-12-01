"""A nested project named to its test's teardown is removed by its exact name, and reported when it cannot be.

Stand-in bases only: a folder of this test's own stands in for memory, named as memory by its path, and another for
a TMPDIR on disk. No real /dev/shm or /tmp folder is read, made or removed here.
"""
import os
from pathlib import Path

import pytest

from tests import conftest
from tests.testrunner import layout, scratch
from tests.unit.test_testrun_scratch_memory import stand_in_memory


@pytest.fixture(params=['tmpdir-in-memory', 'tmpdir-on-disk'])
def bases(tmp_path, monkeypatch, request):
    """The memory base an inner pytest takes: the run's TMPDIR when it is memory, else the shared memory folder.
    Both stand-ins are named memory by their path; the TMPDIR on disk is never memory."""
    shared, tmpdir = tmp_path / 'shared-memory', tmp_path / 'run-tmpdir'
    shared.mkdir(mode=0o700)
    tmpdir.mkdir(mode=0o700)
    in_memory = request.param == 'tmpdir-in-memory'
    stand_in_memory(monkeypatch, shared)
    if in_memory:
        stand_in_memory(monkeypatch, tmpdir)
    monkeypatch.setattr(scratch, 'filesystem', lambda fd: scratch.physical_filesystem(fd))
    monkeypatch.setattr(scratch, 'candidates', lambda environ=None: [tmpdir, shared])
    return (tmpdir if in_memory else shared), shared


def roots_for(tmp_path, name):
    """One test's teardown, as the autouse fixture makes it, over its own folder ``name`` of this test."""
    folder = tmp_path / name
    folder.mkdir()
    return conftest.SyntheticMemoryRoots(folder, set()), folder


def inner_root(project, base):
    """What an inner pytest makes for ``project`` in memory: its root with t/.owner, and no .testruns anywhere."""
    where, fd = scratch.memory_root(project, base)
    try:
        os.close(layout.open_child(fd, 't', where / 't', create=True, device=os.fstat(fd).st_dev))
    finally:
        os.close(fd)
    (where / 't' / '.owner').write_bytes(b'0' * 32)
    return where


@pytest.mark.parametrize('outcome', ['passed', 'failed'])
def test_a_named_inner_project_is_removed_by_its_exact_name_whatever_the_test_did(tmp_path, bases, outcome):
    memory, _ = bases
    roots, folder = roots_for(tmp_path, f'one-{outcome}')
    project = folder / 'synthetic-hosted-length-checkout'
    project.mkdir()
    roots.name(project)
    made = inner_root(project, memory)
    assert not (project / '.testruns').exists(), 'the inner run never made .testruns'
    roots.finish()  # the fixture's teardown runs after a failed test as after a passed one
    assert not made.exists()
    assert str(made) in roots.checks, 'the census knows it'


def test_two_runs_at_once_each_remove_only_their_own(tmp_path, bases):
    memory, _ = bases
    first, first_folder = roots_for(tmp_path, 'first')
    second, second_folder = roots_for(tmp_path, 'second')
    mine, theirs = first_folder / 'checkout', second_folder / 'checkout'
    mine.mkdir()
    theirs.mkdir()
    first.name(mine)
    second.name(theirs)
    my_root, their_root = inner_root(mine, memory), inner_root(theirs, memory)
    before = layout.identity(their_root.stat())
    first.finish()
    assert not my_root.exists()
    assert their_root.exists() and layout.identity(their_root.stat()) == before, 'the other run\'s root is untouched'
    assert str(their_root) not in first.checks, 'never counted as the first run\'s'
    second.finish()
    assert not their_root.exists()


def test_an_interrupted_test_still_leaves_its_root_in_the_census(tmp_path, bases):
    memory, _ = bases
    roots, folder = roots_for(tmp_path, 'interrupted')
    project = folder / 'checkout'
    project.mkdir()
    roots.name(project)
    made = inner_root(project, memory)
    # The test is cut short here: its teardown never runs. The session's census reads the same set.
    assert str(made) in roots.checks and made.exists()
    roots.finish()  # this test's own cleanup


def test_a_refused_removal_is_named_and_a_partly_finished_one_names_only_what_it_left(tmp_path, bases):
    memory, _ = bases
    roots, folder = roots_for(tmp_path, 'partly')
    kept, removed = folder / 'kept', folder / 'removed'
    kept.mkdir()
    removed.mkdir()
    roots.name(kept)
    roots.name(removed)
    left, gone = inner_root(kept, memory), inner_root(removed, memory)
    left.chmod(0o755)  # no longer our private plain directory: refused, never removed
    with pytest.raises(pytest.fail.Exception, match=f'synthetic memory cleanup held: {left}: '):
        roots.finish()
    assert left.exists() and not gone.exists()
    left.chmod(0o700)
    roots.finish()  # this test's own cleanup


def test_only_a_plain_folder_inside_the_tests_own_tmp_path_can_be_named(tmp_path, bases):
    roots, folder = roots_for(tmp_path, 'refusals')
    outside = tmp_path / 'elsewhere'
    outside.mkdir()
    with pytest.raises(layout.Refused, match='inside this test'):
        roots.name(outside)
    link = folder / 'link'
    link.symlink_to(outside)
    with pytest.raises(layout.Refused, match='inside this test'):
        roots.name(link)
