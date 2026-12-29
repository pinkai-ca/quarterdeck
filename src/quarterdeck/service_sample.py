"""One requested, time-limited census of the service main thread's Python stacks."""

from collections import Counter
import contextlib
import json
from pathlib import Path
import re
import secrets
import sys
import threading
import time

from . import durable, servicectl, status_profile


HZ = 20
PERIOD_NS = 1_000_000_000 // HZ
DEPTH = 64
LIMIT = 300


def refusal(ship, caller, seconds):
    """Use the same local seat declaration at command and dispatch, as for profile-status."""
    seat = ship.seats.get(caller) if isinstance(caller, str) and caller else None
    session = ship.sessions.get(seat.session) if seat else None
    if not session or session.human or seat.role not in ('systems', 'first-officer'):
        return 'refused: only a systems seat or the first officer in a crew session can sample the service'
    if type(seconds) is not int or not 1 <= seconds <= LIMIT:
        return f'refused: sample duration must be a whole number of seconds from 1 to {LIMIT}'
    return None


def ask(service, caller, seconds, issued_ns=None):
    """The ordinary request dispatcher serializes admission on the service's main thread."""
    if reason := refusal(service.ship, caller, seconds):
        return reason
    active = getattr(service, 'service_sample', None)
    if active is not None and active.thread.is_alive():
        return 'refused: a service sample is already in progress'
    # Even a short sample can end before the full request duty sees the next queued command.
    last = active.finished if active else getattr(service, 'last_sample_end', 0)
    if type(issued_ns) is int and issued_ns < last:
        return 'refused: the request was made before the previous service sample finished'
    revision = service.framework_commit
    if not isinstance(revision, str) or not re.fullmatch('[0-9a-f]{40}', revision):
        return 'refused: the running service revision is unknown'
    if threading.current_thread() is not threading.main_thread():
        return 'refused: the service is not on the main thread'
    try:
        folder = service.runtime / 'evidence' / 'service-samples'
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = folder / f'{secrets.token_hex(16)}.json'
        sample = Sample(path, revision, seconds)
        service.service_sample = sample  # shutdown can signal it even if interrupted in start()
        sample.thread.start()
    except (OSError, RuntimeError):
        return 'refused: could not start a service sample'
    return f'sampling the service for {seconds} seconds, writing {path} when finished'


def _stack(ident, locations, modules):
    """Copy only code locations. Never cache frame or code objects between samples."""
    frame = sys._current_frames().get(ident)
    stack = []
    while frame is not None and len(stack) < DEPTH:
        code = frame.f_code
        filename = code.co_filename
        if filename not in modules:
            modules[filename] = status_profile.module_of(filename)
        name = code.co_name
        if not status_profile.NAME.fullmatch(name):
            name = '?'
        key = (modules[filename], name, frame.f_lineno or code.co_firstlineno)
        stack.append(locations.setdefault(key, len(locations)))
        frame = frame.f_back
    return tuple(reversed(stack)), frame is not None


class Sample:
    def __init__(self, path: Path, revision: str, seconds: int):
        self.path = path
        self.revision = revision
        self.seconds = seconds
        self.ident = threading.main_thread().ident
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name='service-sample', daemon=True)
        self.finished = 0
        self.passes = 0
        self._lock = threading.Lock()
        self.started = time.monotonic_ns()
        self.deadline = self.started + seconds * 1_000_000_000

    def pass_finished(self):
        with self._lock:
            if time.monotonic_ns() < self.deadline:
                self.passes += 1

    def close(self):
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=1)  # a stalled evidence disk must not hold shutdown
        return not self.thread.is_alive()

    def _run(self):
        cpu = time.thread_time_ns()
        try:
            self._collect(cpu)
        except Exception:
            # No exception text, frame or partial result in the log.
            with contextlib.suppress(Exception):
                servicectl.append_log(self.path.parents[2], 'error', step='service_sample', error='sample unavailable')
        finally:
            self.total_cpu_ns = time.thread_time_ns() - cpu
            self.finished = time.monotonic_ns()

    def _collect(self, cpu):
        counts = Counter()
        locations, modules = {}, {}
        truncated = 0
        due = self.started
        while not self.stop.is_set():
            now = time.monotonic_ns()
            if now >= self.deadline:
                break
            if now < due:
                self.stop.wait((min(due, self.deadline) - now) / 1e9)
                continue
            # Never burst to make up missed samples after a delayed wake or a long native call.
            due = now + PERIOD_NS
            stack, clipped = _stack(self.ident, locations, modules)
            if stack:
                counts[stack] += 1
                truncated += clipped

        with self._lock:
            end = time.monotonic_ns()
            passes = self.passes
        result = dict(revision=self.revision, seconds=self.seconds, hz=HZ, passes=passes,
                      elapsed_ns=end - self.started, stopped=end < self.deadline,
                      samples=sum(counts.values()), truncated=truncated,
                      locations=list(locations), stacks=list(counts.items()))
        result['sampler_cpu_ns'] = time.thread_time_ns() - cpu
        durable.replace_file(self.path, json.dumps(result, separators=(',', ':')) + '\n')
