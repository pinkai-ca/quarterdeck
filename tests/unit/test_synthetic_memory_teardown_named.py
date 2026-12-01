"""A nested project named to its test's teardown is removed by its exact name, and reported when it cannot be.

Stand-in bases only: a folder of this test's own stands in for memory, named as memory by its path, and another for
a TMPDIR on disk. No real /dev/shm or /tmp folder is read, made or removed here.
"""
import os
from pathlib import Path

import pytest

from tests import conftest
from tests.testrunner import layout, owned, scratch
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


# -- naming is strict: only a plain folder strictly inside the test's own real tmp_path, fixed when named -----------

def refused_and_untouched(roots, path, *also):
    """A refusal records nothing: no project, no census entry, and no folder anywhere is changed."""
    before = {p: layout.identity(os.lstat(p)) for p in also}
    named, checks = dict(roots.named), set(roots.checks)
    with pytest.raises(layout.Refused, match='strictly inside this test'):
        roots.name(path)
    assert roots.named == named and roots.checks == checks, 'a failed registration adds no project or name'
    assert {p: layout.identity(os.lstat(p)) for p in also} == before


def test_a_path_with_dot_dot_out_of_the_test_is_refused(tmp_path, bases):
    roots, folder = roots_for(tmp_path, 'dotdot')
    outside = tmp_path / 'outside'
    outside.mkdir()
    refused_and_untouched(roots, f'{folder}/../outside', outside)


def test_a_path_through_a_linked_parent_is_refused(tmp_path, bases):
    roots, folder = roots_for(tmp_path, 'linked-parent')
    elsewhere = tmp_path / 'elsewhere'
    (elsewhere / 'inner').mkdir(parents=True)
    (folder / 'link').symlink_to(elsewhere)
    refused_and_untouched(roots, folder / 'link' / 'inner', elsewhere, elsewhere / 'inner')


def test_a_nested_link_even_back_inside_the_test_is_refused(tmp_path, bases):
    roots, folder = roots_for(tmp_path, 'nested-link')
    (folder / 'real' / 'inner').mkdir(parents=True)
    (folder / 'deep').mkdir()
    (folder / 'deep' / 'hop').symlink_to(folder / 'real')
    refused_and_untouched(roots, folder / 'deep' / 'hop' / 'inner', folder / 'real' / 'inner')


@pytest.mark.parametrize('form', ['relative', 'trailing-separator', 'trailing-dot', 'inner-dot', 'double-separator'])
def test_a_path_that_is_not_already_absolute_and_normal_is_refused(tmp_path, bases, monkeypatch, form):
    roots, folder = roots_for(tmp_path, f'form-{form}')
    project = folder / 'checkout'
    project.mkdir()
    monkeypatch.chdir(folder)
    path = {'relative': 'checkout', 'trailing-separator': f'{project}/', 'trailing-dot': f'{project}/.',
            'inner-dot': f'{folder}/./checkout', 'double-separator': f'{folder}//checkout'}[form]
    refused_and_untouched(roots, path, project)


def test_tmp_path_itself_and_a_neighbour_that_only_shares_its_text_are_refused(tmp_path, bases):
    roots, folder = roots_for(tmp_path, 'same')
    neighbour = tmp_path / 'same-other' / 'checkout'
    neighbour.mkdir(parents=True)
    refused_and_untouched(roots, folder)
    refused_and_untouched(roots, neighbour, neighbour)


def test_naming_twice_keeps_one_identity_and_one_name(tmp_path, bases):
    roots, folder = roots_for(tmp_path, 'twice')
    project = folder / 'checkout'
    project.mkdir()
    assert roots.name(project) == roots.name(project) == project
    assert list(roots.named) == [project]
    assert roots.named[project] == (layout.identity(os.lstat(project)), scratch.project_name(project))


@pytest.mark.parametrize('change', ['replaced', 'removed', 'linked'])
def test_a_project_changed_after_it_is_named_holds_its_root_for_the_census(tmp_path, bases, change):
    memory, _ = bases
    roots, folder = roots_for(tmp_path, f'changed-{change}')
    project = folder / 'checkout'
    project.mkdir()
    roots.name(project)
    root = inner_root(project, memory)
    if change == 'replaced':
        project.rename(folder / 'moved')
        project.mkdir()
    elif change == 'removed':
        project.rmdir()
    else:
        project.rename(folder / 'target')
        project.symlink_to(folder / 'target')
    with pytest.raises(pytest.fail.Exception, match='named project missing, replaced or linked'):
        roots.finish()
    assert root.exists() and str(root) in roots.checks, 'kept, and still in the census'
    remove_test_root(root)


def remove_test_root(root):
    """This test's own cleanup of a stand-in root it made, by the protected removal."""
    parent = os.open(root.parent, layout.DIRECTORY)
    try:
        owned.remove(parent, root.name, layout.identity(os.lstat(root)), root)
    finally:
        os.close(parent)


def test_a_root_replaced_between_the_check_and_the_removal_is_kept(tmp_path, bases, monkeypatch):
    memory, _ = bases
    roots, folder = roots_for(tmp_path, 'swap')
    project = folder / 'checkout'
    project.mkdir()
    roots.name(project)
    root = inner_root(project, memory)
    removal = owned.remove

    def swapped_first(parent, name, expected, where, *args, **kwargs):
        (memory / name).rename(memory / (name + '-original'))
        (memory / name).mkdir(mode=0o700)  # another folder at the same name, made after the identity was read
        return removal(parent, name, expected, where, *args, **kwargs)
    monkeypatch.setattr(owned, 'remove', swapped_first)
    with pytest.raises(pytest.fail.Exception, match='synthetic memory cleanup held'):
        roots.finish()
    assert root.is_dir() and (memory / (root.name + '-original')).is_dir(), 'neither the replacement nor the original'
    monkeypatch.undo()


def test_two_tests_keep_their_own_names_and_neither_clears_the_other(tmp_path, bases):
    memory, _ = bases
    census = set()
    first, second = (conftest.SyntheticMemoryRoots(tmp_path / name, census) for name in ('t1', 't2'))
    for roots in (first, second):
        roots.tmp_path.mkdir()
        (roots.tmp_path / 'checkout').mkdir()
        roots.name(roots.tmp_path / 'checkout')
    [(one, one_name)], [(two, two_name)] = first.named.values(), second.named.values()
    assert one != two and one_name != two_name
    their_root = inner_root(second.tmp_path / 'checkout', memory)
    first.finish()  # the first test ends; the second's root and census stand
    assert their_root.exists() and str(their_root) in census
    second.finish()
    assert not their_root.exists()


def test_the_current_test_list_is_restored_after_an_error(tmp_path):
    before = list(conftest.CURRENT_SYNTHETIC_ROOTS)
    (tmp_path / 'inner').mkdir()
    steps = conftest._synthetic_roots_lifecycle(tmp_path / 'inner', set())
    roots = next(steps)
    assert conftest.CURRENT_SYNTHETIC_ROOTS[-1] is roots
    with pytest.raises(RuntimeError):
        steps.throw(RuntimeError('the test failed'))
    assert conftest.CURRENT_SYNTHETIC_ROOTS == before
    with pytest.raises(layout.Refused):
        conftest.CURRENT_SYNTHETIC_ROOTS.clear() or conftest.synthetic_project(tmp_path)
    conftest.CURRENT_SYNTHETIC_ROOTS.extend(before)
