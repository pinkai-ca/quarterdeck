"""Whether qd runs in a seat's process: QD_SEAT and the process ancestry together. Stand-in seats and processes."""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import caller_seat
from quarterdeck.seat import process_start

ROOT = Path(__file__).resolve().parents[2]


def seat(name, pid=None, start=None, unreadable=False):
    def launched():
        if unreadable:
            raise OSError('synthetic unreadable launch')
        return None if pid is None else SimpleNamespace(pid=pid, start=start)
    return SimpleNamespace(name=name, launched=launched)


SHIP = SimpleNamespace(seats={'desk': None, 'worker': None, 'other': None})
HERE = (os.getpid(), process_start(os.getpid()))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv('QD_SEAT', raising=False)
    return monkeypatch


@pytest.mark.parametrize('claimed, ancestry, seats, expected', [
    (None, set(), [seat('desk', 11, 's')], ('terminal', None)),
    ('worker', set(), [seat('desk', 11, 's')], ('seat', 'worker')),
    (None, {(11, 's')}, [seat('desk', 11, 's'), seat('worker', 12, 's')], ('seat', 'desk')),
    ('desk', {(11, 's')}, [seat('desk', 11, 's')], ('seat', 'desk')),
    ('worker', {(11, 's')}, [seat('desk', 11, 's')], ('uncertain', None)),
    ('ghost', set(), [seat('desk', 11, 's')], ('uncertain', None)),
    ('false', set(), [seat('desk', 11, 's')], ('uncertain', None)),
    (None, None, [seat('desk', 11, 's')], ('uncertain', None)),
    ('worker', None, [seat('desk', 11, 's')], ('seat', 'worker')),
    (None, {(11, 's'), (12, 's')}, [seat('desk', 11, 's'), seat('worker', 12, 's')], ('uncertain', None)),
    (None, {(11, 'other start')}, [seat('desk', 11, 's')], ('terminal', None)),  # a reused pid is not the seat
    (None, {(11, 's')}, [seat('desk', unreadable=True)], ('terminal', None)),
])
def test_every_caller_state(env, claimed, ancestry, seats, expected):
    if claimed is not None:
        env.setenv('QD_SEAT', claimed)
    env.setattr(caller_seat, '_ancestry', lambda: ancestry)
    found = caller_seat.read(SHIP, seats)
    assert (found.kind, found.name) == expected, found
    assert found.why


def test_an_empty_qd_seat_is_no_claim(env):
    env.setenv('QD_SEAT', '')
    env.setattr(caller_seat, '_ancestry', lambda: set())
    assert caller_seat.read(SHIP, [seat('desk', 11, 's')]).kind == 'terminal'


def test_the_real_ancestry_of_this_process_includes_itself_and_its_parent():
    found = caller_seat._ancestry()
    assert found is not None and HERE in found
    assert (os.getppid(), process_start(os.getppid())) in found


def run_child(code, *, detach=False):
    """A child (or a detached grandchild) of this test process reads its caller: this process stands in for a pane."""
    script = (f'import json, os, sys; sys.path.insert(0, {str(ROOT / "src")!r}); '
              'from types import SimpleNamespace as N; from quarterdeck import caller_seat; '
              f'pane = N(name="desk", launched=lambda: N(pid={HERE[0]}, start={HERE[1]!r})); '
              f'{code}')
    env = {k: v for k, v in os.environ.items() if k != 'QD_SEAT'}
    if not detach:
        return subprocess.run([sys.executable, '-I', '-c', script], capture_output=True, text=True, env=env,
                              timeout=30).stdout.strip()
    # Double fork: the grandchild is re-parented away from this process, as a detached seat process would be.
    wrapper = ('import os, sys, subprocess\n'
               'r, w = os.pipe()\n'
               'if os.fork() == 0:\n'
               '    os.setsid()\n'
               '    if os.fork() == 0:\n'
               '        import time; time.sleep(0.3)\n'
               '        out = subprocess.run([sys.executable, "-I", "-c", sys.argv[1]], capture_output=True, '
               'text=True).stdout\n'
               '        os.write(w, out.encode()); os._exit(0)\n'
               '    os._exit(0)\n'
               'os.close(w)\n'
               'data = b""\n'
               'while chunk := os.read(r, 4096): data += chunk\n'
               'print(data.decode().strip())\n')
    return subprocess.run([sys.executable, '-I', '-c', wrapper, script], capture_output=True, text=True, env=env,
                          timeout=30).stdout.strip()


def test_a_child_command_of_a_seat_pane_is_that_seat_without_qd_seat():
    said = run_child('r = caller_seat.read(N(seats={"desk": None}), [pane]); print(r.kind, r.name)')
    assert said == 'seat desk'


def test_a_detached_process_has_left_the_ancestry_and_looks_like_a_terminal():
    """The named limit: without QD_SEAT, a process re-parented away from the pane cannot be told from a terminal."""
    said = run_child('r = caller_seat.read(N(seats={"desk": None}), [pane]); print(r.kind, r.name)', detach=True)
    assert said == 'terminal None'
