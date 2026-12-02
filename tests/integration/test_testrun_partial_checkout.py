"""A stop that cuts the run's own 'git worktree add' short can leave git's new admin entry half made or half removed:
its gitdir missing or only begun. Cleanup removes that entry, its own by the run's checked-absent name, and holds on
anything else, as before. Each form is made here deterministically: the real add runs whole inside the checkout step,
its entry is then cut to the form git leaves, and its checkout goes, as git's own removal takes it; the step then
waits for the run's stop."""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.testrun_synthetic import (LEAP, LEAP_SECONDS, TOOL, admin_entries, make, result, scratch,
                                               tool, tool_at_phase, wait_for, working_paths)

CUT = r'''
import json, os, pathlib, shutil, subprocess, sys, time
scratch = pathlib.Path.cwd()
state = json.loads((scratch / 'state.json').read_text())
subprocess.run(sys.argv[1:], check=True)  # the real add, whole
admin, checkout = pathlib.Path(state['admin']), pathlib.Path(state['checkout'])
expected = str(checkout / '.git')
form = os.environ['CUT_FORM']
for entry in list(admin.iterdir()):
    if form == 'head-and-logs' and entry.name in ('HEAD', 'logs'):
        continue
    shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
if form == 'head-and-logs':
    for entry in (admin / 'logs').iterdir():
        if entry.name != 'HEAD':
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
elif form == 'empty-gitdir':
    (admin / 'gitdir').write_text('')
elif form == 'prefix-gitdir':
    (admin / 'gitdir').write_text(expected[:len(expected) // 2])
elif form == 'other-gitdir':
    (admin / 'gitdir').write_text(str(scratch.parent / 'elsewhere' / '.git') + '\n')
elif form == 'gitdir-link':
    target = scratch / 'gitdir-target'
    target.write_text(expected + '\n')
    (admin / 'gitdir').symlink_to(target)
elif form == 'entry-link':
    real = admin.with_name(admin.name + '-real')
    admin.rename(real)
    (real / 'HEAD').write_text('0' * 40 + '\n')
    admin.symlink_to(real)
shutil.rmtree(checkout)  # git's own removal of its new checkout went first
(scratch / 'checkout-cut').touch()
time.sleep(120)
'''

PATCH = f'''
original = run.Runner.execute
def cut_checkout(self, argv, **kwargs):
    if kwargs['title'] == 'checkout':
        argv = [sys.executable, '-I', '-c', {CUT!r}, *map(str, argv)]
    return original(self, argv, **kwargs)
run.Runner.execute = cut_checkout
'''
DRIVER = LEAP.replace('sys.exit(cli.main', PATCH + '\nsys.exit(cli.main')
RUN = ('run', '--target', None, '-n', '0', '--timeout', '600')


def stopped(tmp_path, monkeypatch, form):
    """A run stopped by its setup limit while its checkout step holds the cut entry; its result and entry."""
    project, worktree = make(tmp_path, {})
    before = admin_entries(project)
    monkeypatch.setenv('CUT_FORM', form)
    args = [str(worktree) if arg is None else arg for arg in RUN]
    done, _ = tool_at_phase('checkout-cut', *args, cwd=project, driver=DRIVER)
    assert done.returncode == 3, done.stdout + done.stderr
    found = result(project)
    assert found['outcome']['status'] == 'timeout' and found['outcome']['pytest_exit'] is None
    return project, before, found


@pytest.mark.parametrize('form', ['head-and-logs', 'empty', 'empty-gitdir', 'prefix-gitdir'])
def test_a_stop_inside_the_add_retires_the_entry_git_left(tmp_path, monkeypatch, form):
    project, before, found = stopped(tmp_path, monkeypatch, form)
    cleanup = found['cleanup']
    assert cleanup['outcome'] == 'complete', cleanup
    assert cleanup['git_admin']['removed'] and cleanup['git_admin']['command_ok']
    assert cleanup['git_admin']['interrupted_add'] is True
    assert admin_entries(project) == before and scratch(project) == []


@pytest.mark.parametrize('form', ['other-gitdir', 'gitdir-link', 'entry-link'])
def test_an_entry_that_is_not_the_runs_own_cut_add_is_held_with_nothing_removed(tmp_path, monkeypatch, form):
    project, before, found = stopped(tmp_path, monkeypatch, form)
    cleanup = found['cleanup']
    run = found['run']
    assert cleanup['outcome'] == 'held'
    assert 'does not point to this run\'s checkout' in cleanup['reason'], cleanup
    assert 'git_admin' not in cleanup, 'held before anything was removed'
    assert run in scratch(project), 'its scratch is retained'
    entry = project / '.git' / 'worktrees' / f'checkout-{run}'
    assert os.path.lexists(entry) and entry.name in admin_entries(project)
    if form == 'gitdir-link':
        assert (entry / 'gitdir').is_symlink()
    if form == 'entry-link':
        assert entry.is_symlink() and (entry.with_name(entry.name + '-real') / 'HEAD').is_file()


def abandoned(tmp_path, monkeypatch, form):
    """A run whose runner died while its checkout step held the cut entry: nothing wrote its ending."""
    project, worktree = make(tmp_path, {})
    monkeypatch.setenv('CUT_FORM', form)
    args = [str(worktree) if arg is None else arg for arg in RUN]
    process = subprocess.Popen([sys.executable, '-I', '-c', DRIVER, str(TOOL), 'never-opens', str(LEAP_SECONDS),
                                *args], cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    marker = wait_for(lambda: next((path / 'checkout-cut' for path in working_paths(project)
                                    if (path / 'checkout-cut').exists()), None))
    process.kill()
    process.communicate()
    state_file = marker.parent / 'state.json'
    state = json.loads(state_file.read_text())
    for pgid, _ in state['groups']:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    return project, worktree, marker.parent.name, state_file, state


def test_recovery_retires_an_abandoned_runs_cut_entry(tmp_path, monkeypatch):
    project, worktree, run, _, state = abandoned(tmp_path, monkeypatch, 'head-and-logs')
    assert os.path.isdir(state['admin']) and not os.path.exists(Path(state['admin']) / 'gitdir')
    again = tool('run', '--target', str(worktree), '-n', '0', cwd=project)
    assert again.returncode == 0, again.stdout + again.stderr
    assert f'run {run}: abandoned · cleanup complete' in again.stdout, again.stdout
    assert not os.path.lexists(state['admin']) and run not in scratch(project)
    assert admin_entries(project) == ['feature']


def test_recovery_holds_a_cut_entry_under_another_name_with_nothing_removed(tmp_path, monkeypatch):
    project, worktree, run, state_file, state = abandoned(tmp_path, monkeypatch, 'head-and-logs')
    other = Path(state['admin']).with_name(f'checkout-{run}-other')
    Path(state['admin']).rename(other)
    state_file.write_text(json.dumps({**state, 'admin': str(other)}))
    again = tool('run', '--target', str(worktree), '-n', '0', cwd=project)
    assert again.returncode == 0, again.stdout + again.stderr
    assert f'run {run}: abandoned · cleanup held' in again.stdout and 'nothing removed' in again.stdout, again.stdout
    assert (other / 'HEAD').is_file() and (other / 'logs' / 'HEAD').is_file() and run in scratch(project)
