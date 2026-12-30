"""The standalone service arms one traceback at its last unwind, and the caller removes only an empty one."""

import fcntl
import os
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from quarterdeck import servicectl, shutdown, stop_trace


ROOT = Path(__file__).resolve().parents[2]
BOUND = 20  # a safety bound for an event, not a claim about how fast the machine is

CHILD = textwrap.dedent("""
    import os
    import sys
    import time
    from pathlib import Path

    runtime = Path(sys.argv[1])
    mode = sys.argv[2]
    from quarterdeck.servicectl import acquire_lock
    from quarterdeck.shutdown import Stop
    from quarterdeck import stop_trace

    lock = acquire_lock(runtime)
    stop = Stop(runtime, lock)
    held = [lock, stop]
    with stop.installed():
        pass
    stop.unwound()
    stop_trace.arm_stopping(runtime, stop.owner, stopping=True)
    if mode == 'twice':
        stop_trace.arm_stopping(runtime, stop.owner, stopping=True)
    (runtime / 'armed').write_text('armed')
    if mode == 'linger':
        deadline = time.monotonic() + 25
        while not (runtime / 'finish').exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        raise SystemExit(0)
    if mode == 'quick-exit' or mode == 'twice':
        os._exit(0)
    raise SystemExit(0)
""")


def _env():
    env = dict(os.environ)
    env.pop('TMUX', None)
    env.pop('TMUX_TMPDIR', None)
    env['PYTHONPATH'] = os.pathsep.join([str(ROOT / 'src'), env.get('PYTHONPATH', '')])
    return env


def _until(predicate, bound=BOUND):
    deadline = time.monotonic() + bound
    while True:
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise AssertionError('not seen before the safety bound')
        time.sleep(0.05)


def _traces(runtime):
    folder = runtime / 'evidence' / 'service-stops'
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.iterdir() if path.suffix == '.traceback')


def _owner(runtime):
    found = shutdown.owner(runtime)
    assert found is not None
    return found


def _spawn(runtime, mode):
    return subprocess.Popen(
        [sys.executable, '-s', '-c', CHILD, str(runtime), mode],
        env=_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _finish(proc):
    stdout, stderr = proc.communicate(timeout=BOUND)
    assert proc.returncode == 0, stderr
    return stdout, stderr


def test_a_linger_after_unwind_leaves_one_stack_while_the_lock_is_held(tmp_path):
    runtime = tmp_path / 'runtime'
    proc = _spawn(runtime, 'linger')
    try:
        _until(lambda: (runtime / 'armed').is_file())

        def stable():
            found = _traces(runtime)
            if len(found) != 1:
                return False
            first = found[0].stat().st_size
            if first <= 0:
                return False
            time.sleep(0.05)
            return found[0].stat().st_size == first

        _until(stable)
        path = _traces(runtime)[0]
        info = path.stat()
        assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
        text = path.read_text()
        assert 'Timeout (' in text and 'File "' in text
        assert len(_traces(runtime)) == 1
        lock = servicectl.lock_path(runtime)
        descriptor = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(descriptor)
        (runtime / 'finish').write_text('finish')
        _finish(proc)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=BOUND)
    assert path.read_text() == text
    stop_trace.discard_empty(runtime, _owner(runtime))
    assert path.is_file() and path.read_text() == text


def test_a_direct_exit_leaves_nothing_after_the_caller(tmp_path):
    _quick(tmp_path, 'quick-exit')


def test_a_normal_exit_leaves_nothing_after_the_caller(tmp_path):
    _quick(tmp_path, 'normal-exit')


def test_arming_twice_still_leaves_one_empty_file_for_the_caller(tmp_path):
    _quick(tmp_path, 'twice')


def _quick(tmp_path, mode):
    runtime = tmp_path / 'runtime'
    other = runtime / 'evidence' / 'service-stops'
    proc = _spawn(runtime, mode)
    try:
        _until(lambda: (runtime / 'armed').is_file())
        _finish(proc)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=BOUND)
    found = _traces(runtime)
    assert len(found) == 1 and found[0].stat().st_size == 0
    assert stat.S_IMODE(found[0].stat().st_mode) == 0o600
    lock = servicectl.lock_path(runtime)
    descriptor = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)
    other.mkdir(parents=True, exist_ok=True)
    kept = other / 'kept.json'
    kept.write_text('kept')
    owner = _owner(runtime)
    stop_trace.discard_empty(runtime, owner)
    assert _traces(runtime) == []
    assert kept.read_text() == 'kept'
    assert not found[0].exists()


def test_a_nonempty_file_and_a_different_name_stay(tmp_path):
    runtime = tmp_path / 'runtime'
    owner = {'pid': 4242, 'start': '100', 'token': 'ab' * 16}
    folder = runtime / 'evidence' / 'service-stops'
    folder.mkdir(parents=True, mode=0o700)
    exact = folder / stop_trace.evidence_name(owner)
    exact.write_text('stack')
    os.chmod(exact, 0o600)
    other = folder / '999-1-aa.traceback'
    other.write_text('other')
    stop_trace.discard_empty(runtime, owner)
    assert exact.read_text() == 'stack' and other.read_text() == 'other'
    exact.write_text('')
    stop_trace.discard_empty(runtime, owner)
    assert not exact.exists() and other.read_text() == 'other'


def test_an_uncertain_owner_removes_nothing(tmp_path):
    runtime = tmp_path / 'runtime'
    folder = runtime / 'evidence' / 'service-stops'
    folder.mkdir(parents=True)
    planted = folder / '4242-100-abcd.traceback'
    planted.write_text('')
    for owner in (None, {}, {'pid': True, 'start': '1', 'token': 'aa'},
                  {'pid': 4242, 'start': '100', 'token': '../x'},
                  {'pid': 4242, 'start': 'nope', 'token': 'ab'},
                  {'pid': 4242, 'start': '100'}):
        stop_trace.discard_empty(runtime, owner)
        assert planted.is_file()
    assert stop_trace.evidence_name({'pid': 4242, 'start': '100', 'token': 'AB'}) is None


def test_a_symlink_and_a_directory_are_not_removed(tmp_path):
    runtime = tmp_path / 'runtime'
    owner = {'pid': 7, 'start': '9', 'token': 'cd' * 16}
    folder = runtime / 'evidence' / 'service-stops'
    folder.mkdir(parents=True)
    name = stop_trace.evidence_name(owner)
    target = tmp_path / 'target'
    target.write_text('kept')
    (folder / name).symlink_to(target)
    stop_trace.discard_empty(runtime, owner)
    assert (folder / name).is_symlink() and target.read_text() == 'kept'
    (folder / name).unlink()
    (folder / name).mkdir()
    stop_trace.discard_empty(runtime, owner)
    assert (folder / name).is_dir()


def test_an_embedded_service_arms_nothing_and_a_failed_arm_is_ignored(tmp_path):
    owner = {'pid': 7, 'start': '9', 'token': 'cd' * 16}
    stop_trace.arm_stopping(tmp_path, owner, stopping=False)
    assert not (tmp_path / 'evidence').exists()
    blocked = tmp_path / 'not-a-directory'
    blocked.write_text('blocked')
    stop_trace.arm(blocked, owner)  # the folder cannot be created; the watchdog is not armed
    assert blocked.read_text() == 'blocked'
    folder = tmp_path / 'evidence' / 'service-stops'
    folder.mkdir(parents=True)
    existing = folder / stop_trace.evidence_name(owner)
    existing.write_text('already')
    os.chmod(existing, 0o600)
    stop_trace.arm(tmp_path, owner)
    assert existing.read_text() == 'already'


def test_a_stop_that_finds_no_service_leaves_an_empty_traceback(tmp_path):
    runtime = tmp_path / 'runtime'
    owner = {'pid': 7, 'start': '9', 'token': 'ef' * 16}
    folder = runtime / 'evidence' / 'service-stops'
    folder.mkdir(parents=True)
    planted = folder / stop_trace.evidence_name(owner)
    planted.write_text('')
    assert servicectl.stop(runtime) == 'service was not running'
    assert planted.is_file() and planted.stat().st_size == 0
