"""The probe race behind "the throwaway's lifetime timer exited at once", forced deterministically.

The same bytes run against the gate before and after the fix: the hooks force the overlap wherever a gate observes,
inside the old probe's flock or the new owner proof, so each test fails on the old probe and passes on the proof.
Every wait ends on its event; SAFETY only guards a hung test.
"""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from quarterdeck import disposable_lease as lease, pool_fence, servicectl
from tests.unit.test_disposable_lease import SAFETY, world  # noqa: F401 (world is a fixture)

OBSERVER = r'''
import fcntl, sys, types
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from quarterdeck import disposable_lease as lease

def pause():
    print("observing", flush=True)
    sys.stdin.readline()

real = fcntl.flock
def flock(descriptor, operation):
    real(descriptor, operation)
    pause()  # mid-probe, holding whatever an observation holds

lease.fcntl = types.SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB, LOCK_UN=fcntl.LOCK_UN)
if hasattr(lease, "_recorded_timer"):
    recorded = lease._recorded_timer
    def observing(root):
        pause()
        return recorded(root)
    lease._recorded_timer = observing
print("result", lease.timer_held(Path(sys.argv[2])), flush=True)
'''


def record(root: Path) -> Path:
    return root / pool_fence.SCRATCH / lease.TIMER_RECORD


@pytest.mark.parametrize("placement", ["standalone", "scope"])
def test_a_timer_starting_during_a_gate_observation_still_starts(world, monkeypatch, placement):
    """The four reproductions' overlap: the real timer tries its one lock while its gate is mid-observation. The gate
    is held there until the child has either left or named itself, so the overlap is certain."""
    t = world.throwaway("a")
    monkeypatch.setattr(lease, "clock", time.time)  # the real timer reads wall time: its deadline is half an hour away
    if placement == "standalone":
        monkeypatch.setattr(servicectl, "scoped", lambda *args, **kwargs: ([], "standalone, as this test chooses"))
    else:
        # The runner keeps the user's own manager out of reach, so this systemd-run stands in for it: it answers the
        # probe and execs the command after "--", as --scope does, so the timer keeps the spawned pid.
        fake = world.tmp / "scope-bin"
        fake.mkdir()
        program = fake / "systemd-run"
        program.write_text('#!/bin/sh\nfor word in "$@"; do case "$word" in --unit=*) echo "$word" >> "$0.used";; esac; '
                           'done\nwhile [ "$#" -gt 0 ]; do if [ "$1" = "--" ]; then shift; exec "$@"; fi; shift; done\n'
                           'exit 1\n')
        program.chmod(0o700)
        monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    started, overlapped = [], []

    def spawn(root):
        process = lease._spawn(root)
        started.append(process)
        return process

    def hold_until_the_child_tried():
        if not started or overlapped:
            return
        overlapped.append(True)
        deadline = time.monotonic() + SAFETY
        while started[0].poll() is None and not record(t.root).exists():
            assert time.monotonic() < deadline, "the child neither left nor named itself"
            time.sleep(0.01)

    real = fcntl.flock

    def flock(descriptor, operation):
        real(descriptor, operation)
        hold_until_the_child_tried()

    monkeypatch.setattr(lease, "spawn", spawn)
    monkeypatch.setattr(lease, "fcntl", SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB,
                                                       LOCK_UN=fcntl.LOCK_UN))
    if hasattr(lease, "_recorded_timer"):
        recorded = lease._recorded_timer

        def observing(root):
            hold_until_the_child_tried()
            return recorded(root)

        monkeypatch.setattr(lease, "_recorded_timer", observing)
    try:
        lease.admit(t.ship, "service start")
        assert overlapped, "the overlap was forced"
        assert started[0].poll() is None, "the timer runs"
        assert lease.timer_held(t.root)
        if placement == "scope":
            used = (world.tmp / "scope-bin" / "systemd-run.used").read_text().split()
            assert any(word.startswith("--unit=qd-probe-") for word in used[:-1]), "the probe answered"
            assert used[-1].startswith("--unit=qd-lifetime-"), "then the timer started in its own scope"
    finally:
        for process in started:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=SAFETY)


def test_a_gate_never_takes_another_gates_observation_for_a_live_timer(world):
    """Another gate, in another process, is mid-observation and no timer runs: this gate must not see a timer."""
    t = world.throwaway("a")
    package = str(Path(lease.__file__).resolve().parent.parent)
    other = subprocess.Popen([sys.executable, "-I", "-c", OBSERVER, package, str(t.root)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, start_new_session=True)
    try:
        assert other.stdout.readline() == "observing\n"
        assert not lease.timer_held(t.root), "another gate's observation is not a running timer"
        other.stdin.write("\n")
        other.stdin.flush()
        assert other.stdout.readline() == "result False\n"
        assert other.wait(timeout=SAFETY) == 0
    finally:
        if other.poll() is None:
            other.kill()
            other.wait(timeout=SAFETY)
