"""A memory run's recorded working storage is reopened by its real filesystem, whatever the disk flag says.

The disk flag (TESTRUNS_CI_DISK=1) models a disk-only runner for NEW storage. A run already recorded in real memory
is reopened by keep, release and clean, and by a --ci-layout run's own reservation, with the flag set or not.
These need real memory, as a --ci-layout run does; the unit tests cover the same rule where none is available.
"""
import pytest

from tests.integration import testrun_synthetic as synth
from tests.testrunner import scratch as storage


def acting(flag: bool) -> dict:
    env = synth.controller_environment()
    if flag:
        env['TESTRUNS_CI_DISK'] = '1'
    return env


@pytest.mark.parametrize('flag', [False, True], ids=['no-flag', 'disk-flag'])
@pytest.mark.parametrize('verb', ['keep', 'release', 'clean'])
def test_a_recorded_memory_run_is_reopened_by_keep_release_and_clean(tmp_path, verb, flag):
    synth.skip_without_ci_memory()
    project, worktree = synth.make(tmp_path, {'test_wait.py': synth.WAIT_TEST})
    process = synth.start('run', '--target', str(worktree), '-n', '0', '--timeout', '120',
                          cwd=project, env=synth.controller_environment())
    marker = None
    try:
        marker = synth.wait_for(lambda: synth.started_marker(project))
        run = synth.results(project)[-1].name
        scratch = synth.working_paths(project)[0]
        keeper = acting(flag) if verb == 'keep' else synth.controller_environment()
        kept = synth.tool('keep', run, '--reason', 'synthetic reopen', cwd=project, env=keeper)
        assert kept.returncode == 0, kept.stdout + kept.stderr
        assert f'kept run {run} scratch at {scratch}' in kept.stdout
        marker.with_name('release').touch()
        stdout, stderr = process.communicate(timeout=180)
        assert process.returncode == 0, stdout + stderr
        assert scratch.is_dir(), 'a kept run keeps its scratch past its end'
        if verb == 'release':
            done = synth.tool('release', run, cwd=project, env=acting(flag))
            assert done.returncode == 0, done.stdout + done.stderr
            assert not scratch.exists()
        elif verb == 'clean':
            done = synth.tool('clean', '--change', 'feature', '--drop', '--reason', 'synthetic reopen',
                              cwd=project, env=acting(flag))
            assert done.returncode == 0, done.stdout + done.stderr
            assert f'run {run}: kept by note; left alone' in done.stdout
            assert scratch.is_dir(), 'clean reopened the kept run and left it alone'
            assert (project / '.testruns' / 'results' / run / storage.RELEASE).is_file()
    finally:
        if process.poll() is None:
            if marker is not None:
                marker.with_name('release').touch()
            process.communicate(timeout=180)


@pytest.mark.parametrize('flag', [False, True], ids=['no-flag', 'disk-flag'])
def test_a_ci_layout_run_reopens_its_own_memory_reservation(tmp_path, flag):
    from tests.integration.test_testrun_ci_layout_gates import CI_CONFTEST, CI_SESSION
    synth.skip_without_ci_memory()
    project, worktree = synth.make(tmp_path, {'conftest.py': CI_CONFTEST, 'test_ci_session.py': CI_SESSION},
                                   socket_stub=True)
    done = synth.tool('run', '--ci-layout', '--target', str(worktree), '-n', '2', cwd=project, env=acting(flag))
    assert done.returncode == 0, done.stdout + done.stderr
    assert 'recorded working storage is no longer tmpfs or ramfs' not in done.stdout + done.stderr
