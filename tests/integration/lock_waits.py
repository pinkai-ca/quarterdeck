"""Real lock contention in the two lock-first tests, including their independent child processes."""

from contextlib import contextmanager
import fcntl
import inspect
import os
from pathlib import Path
import runpy
import select
import subprocess
import sys
import time

from quarterdeck import ship_locks

BOUND = 120  # safety limit on a child or an awaited event, never a measure of speed
SHORT = 0.06  # several real polls of a busy admission


@contextmanager
def on_contention(runtime, name, action, *, after=0):
    """Act once, only after a real failed flock on this seat's admission. Leave every result intact."""
    from quarterdeck import post
    lock = post._admission_lock(runtime, name).stat()
    flock = fcntl.flock
    first = None
    observed = False

    def attempt(fd, operation):
        nonlocal first, observed
        try:
            return flock(fd, operation)
        except BlockingIOError:
            if not observed and os.path.samestat(os.fstat(fd if isinstance(fd, int) else fd.fileno()), lock):
                now = time.monotonic()
                if first is None:
                    first = now
                if now - first >= after:
                    observed = True
                    action()
            raise

    fcntl.flock = attempt
    try:
        yield
        assert observed, f'{name}: never saw contention'
    finally:
        fcntl.flock = flock


def busy_cli(argv, env):
    """Run the installed console script in a separate interpreter. Recovery uses the unchanged executable."""
    return subprocess.run([sys.executable, '-I', __file__, 'cli', *argv], env=env, capture_output=True,
                          text=True, timeout=BOUND)


def _check_source(name):
    # The runner installs the checkout containing this helper editable. Do not import a missing
    # module here: the console script itself must have loaded the CLI by the time we check it.
    expected = Path(__file__).resolve().parents[2] / 'src' / 'quarterdeck' / (name + '.py')
    assert Path(sys.modules['quarterdeck.' + name].__file__).resolve() == expected


def _scaled_post():
    _check_source('ship_locks')
    assert 'quarterdeck.cli' not in sys.modules and 'quarterdeck.post' not in sys.modules
    assert ship_locks.WAIT == 30
    ship_locks.WAIT = SHORT
    from quarterdeck import post
    _check_source('post')
    # held captured the original default. Only explicit forwarding can supply the short wait.
    assert inspect.signature(ship_locks.held).parameters['wait'].default == 30
    assert post.HANDOFF_LOCK_WAIT == ship_locks.WAIT == SHORT
    assert post.POST_WAIT == 90
    return post


def _cli(argv):
    post = _scaled_post()
    runtime = Path(os.environ['QD_SHIP']) / 'runtime'
    target = post._admission_lock(runtime, argv[-1])
    actual = ship_locks.held
    refusals, collisions = [], []

    @contextmanager
    def timed(lock, what, **kwargs):
        began = time.monotonic()
        try:
            with actual(lock, what, **kwargs) as fd:
                yield fd
        except ship_locks.Busy as error:
            if lock == target:
                assert f'still held after {SHORT:g}s;' in str(error)
                refusals.append((kwargs['wait'], began, time.monotonic()))
            raise

    ship_locks.held = timed
    sys.argv[:] = argv
    try:
        with on_contention(runtime, argv[-1], lambda: collisions.append(time.monotonic())):
            runpy.run_path(argv[0], run_name='__main__')
        raise AssertionError('the console script did not exit')
    except SystemExit:
        _check_source('cli')
        # Neither startup nor reporting time can pay for the wait. A local zero or 30 s override fails too.
        assert len(refusals) == 1, refusals
        wait, began, ended = refusals[0]
        assert wait == SHORT and ended - began >= wait, refusals
        assert len(collisions) == 1 and began <= collisions[0] <= ended
        raise


def _send(runtime, sender, recipient, body, after):
    post = _scaled_post()
    # A save has its own longer deadline. Report a collision even if the parent is slow to run.
    with on_contention(runtime, recipient, lambda: print('blocked', flush=True), after=float(after)):
        message = post.Store(Path(runtime)).new('order', sender, recipient, body)
    print(message.id, time.monotonic(), flush=True)


class Sender:
    """Do not let the parent go on until the child really tried the held lock."""

    def __init__(self, request, runtime, sender, recipient, body, *, after=0):
        self.process = subprocess.Popen([sys.executable, '-I', __file__, 'send', str(runtime), sender, recipient,
                                         body, str(after)], stdout=subprocess.PIPE, text=True)
        request.addfinalizer(self.close)
        ready, _, _ = select.select([self.process.stdout], [], [], BOUND)
        assert ready
        signal = self.process.stdout.readline().strip()
        assert signal == 'blocked' and self.process.poll() is None

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=BOUND)
        self.process.stdout.close()

    def saved(self):
        out, _ = self.process.communicate(timeout=BOUND)
        assert self.process.returncode == 0
        message, when = out.split()
        return message, float(when)


if __name__ == '__main__':
    if sys.argv[1] == 'cli':
        _cli(sys.argv[2:])
    else:
        _send(*sys.argv[2:])
