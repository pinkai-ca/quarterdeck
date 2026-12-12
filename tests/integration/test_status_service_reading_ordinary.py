"""A live private service's complete reading equals the independent reading at its publication barrier."""

from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import resource
import statistics
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from quarterdeck import accounting_health, cli, file_watch, inotify_pressure, output, post, service
from quarterdeck import service_wait, servicectl, ship as shipmod, status_snapshot, watch
from quarterdeck.seat import Seat


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
WATCH_ISSUES = (('requests', file_watch.reason('removed')),)
LIMIT_FILE = 'generated-watch-limit'


@contextmanager
def synthetic_disk_room():
    """The fixture's synthetic disk room, in a process the test starts. A monkeypatch reaches only the test's own
    process: the service and the timing clients read the machine's real disks, and a disk the ship writes to that is
    nearly full appears in their reading alone (a run with its files on a full disk, 6 December)."""
    with patch.object(watch, 'disks', lambda paths: []):
        yield



def run_service(folder, release_fd):
    from quarterdeck import status_worker
    # The exec'd collector needs the same synthetic filesystem reading as both comparison clients.
    code = ('import sys; sys.path.insert(0, sys.argv.pop(1)); '
            'from tests.integration.test_status_service_reading_ordinary import run_collector; run_collector()')
    with synthetic_disk_room(), patch.object(status_worker, 'COMMAND', (sys.executable, '-I', '-c', code, str(Path.cwd()))):
        serve(folder, release_fd)


def run_collector():
    from quarterdeck import status_worker
    with synthetic_disk_room(), os.fdopen(int(sys.argv[1]), 'r+b') as channel:
        status_worker._worker(channel, int(sys.argv[2]))


def serve(folder, release_fd):
    from quarterdeck.tmux import Tmux
    class TickOnly:
        def __init__(self, runtime):
            pass

        def refresh(self, names, *, extra=()):
            pass

        def wait(self, seconds):
            time.sleep(seconds)

        def close(self):
            pass

    class PausedAfterReading(service.Service):
        def first_beat(self):
            super().first_beat()
            onset = time.monotonic() - file_watch.SUSTAINED_SECONDS - 1
            with patch.object(file_watch, 'time', SimpleNamespace(monotonic=lambda: onset)):
                file_watch.Publication(self.runtime, file_watch.SERVICE).update(WATCH_ISSUES)

        def publish_status(self):
            written = super().publish_status()
            # Keep all three service observations fixed until the clients
            # finish reading the completed publication at this instant.
            if (written and self.status_done == 'full' and not self.ledger.catching_up()
                    and not getattr(getattr(self, 'account_driver', None), 'active', False)
                    and status_snapshot.path(self.runtime).exists()):
                with self.heartbeat_lock:
                    print(f'STATUS_READY {time.time_ns()} {time.monotonic_ns()}', flush=True)
                    os.read(release_fd, 1)
            return written
    ship = shipmod.load(Path(folder))
    actor = PausedAfterReading(ship, Tmux.for_ship(ship))
    try:
        with patch.object(service_wait, 'Arrivals', TickOnly):
            actor.run()
    finally:
        actor.ledger.close()


@contextmanager
def at_publication(wall, monotonic):
    """Age the frozen service evidence at one instant in every client."""
    seconds = wall / 1_000_000_000

    class ObservationTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(seconds, tz)

    clock = SimpleNamespace(time_ns=lambda: wall, monotonic_ns=lambda: monotonic)
    with (patch.object(status_snapshot, 'time', clock),
          patch.object(accounting_health, 'time', SimpleNamespace(time=lambda: seconds)),
          patch.object(servicectl, 'datetime', ObservationTime)):
        yield


def read_status(folder):
    captured = io.StringIO()
    read_limit = inotify_pressure.read_limit
    with (redirect_stdout(captured),
          patch.object(inotify_pressure, 'read_limit', lambda: read_limit(Path(folder) / LIMIT_FILE))):
        code = cli.main(['--ship', str(folder), '--json', 'status'])
    assert code == 0
    return json.loads(captured.getvalue())


def status_command(folder, cold, wall, monotonic):
    with synthetic_disk_room(), at_publication(wall, monotonic):
        if cold:
            status_snapshot.request = lambda ship: False
        cpu, started = time.process_time(), time.perf_counter()
        data = read_status(folder)
        result = dict(cpu_seconds=time.process_time() - cpu, wall_seconds=time.perf_counter() - started,
                      reading=data['reading'])
    print(json.dumps(result), flush=True)


def sample_timings(folder, clock):
    samples = dict(cold=[], served=[])
    command = ('import sys; sys.path.insert(0,sys.argv[1]); '
               'from tests.integration.test_status_service_reading_ordinary import status_command; '
               'status_command(sys.argv[2],sys.argv[3]=="cold",int(sys.argv[4]),int(sys.argv[5]))')
    args = [sys.executable, '-I', '-c', command, str(Path.cwd()), str(folder)]
    for number in range(3):
        for mode in (('cold', 'served') if number % 2 == 0 else ('served', 'cold')):
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            started = time.perf_counter()
            done = subprocess.run([*args, mode, *clock], capture_output=True, text=True, check=True)
            elapsed = time.perf_counter() - started
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            result = json.loads(done.stdout)
            label = result.pop('reading')
            assert label['mode'] == mode, label.get('fallback_reason')
            result.update(process_wall_seconds=elapsed,
                          process_cpu_seconds=after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime)
            samples[mode].append(result)
    return samples


def test_live_service_reading_matches_cold_at_the_same_tick(tmp_path, tmux, monkeypatch, capsys):
    (tmp_path / 'ship.toml').write_text('''[ship]
name="synthetic-status"
code="checkout"
tick=0.05
status_refresh=5
[pools.fake]
provider="synthetic"
[sessions.crew]
title="Synthetic status crew"
[seats.worker]
session="crew"
role="worker"
harness="fake"
pool="fake"
up=false
''')
    (tmp_path / LIMIT_FILE).write_text('512\n')
    ship = shipmod.load(tmp_path)
    tmux.new_session(ship.sessions['crew'].title, env={'QD_SHIP': str(ship.folder)})
    seat = Seat(ship, ship.seat('worker'), tmux)
    seat.up()
    post.Store(ship.runtime).new('report', 'issuer', 'ship', 'Invented status history')
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.delenv('QD_SHIP', raising=False)
    monkeypatch.delenv('QD_SEAT', raising=False)
    assert status_snapshot.request(ship)
    reader, writer = os.pipe()
    code = ('import sys; sys.path.insert(0,sys.argv[1]); '
            'from tests.integration.test_status_service_reading_ordinary import run_service; '
            'run_service(sys.argv[2],int(sys.argv[3]))')
    process = subprocess.Popen([sys.executable, '-I', '-c', code, str(Path.cwd()), str(tmp_path), str(reader)],
                               pass_fds=(reader,), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    os.close(reader)
    try:
        # This is an event barrier, not a machine-speed assertion. The test
        # tool owns the outer timeout and all interrupted-process cleanup.
        ready = process.stdout.readline().split()
        assert len(ready) == 3 and ready[0] == 'STATUS_READY', ready
        clock = ready[1:]
        with at_publication(*map(int, clock)):
            snapshot = read_status(tmp_path)
            label = snapshot.pop('reading')
            assert label['mode'] == 'served', label.get('fallback_reason')
            cold = output.value(watch.status_reading(ship, tmux))
            assert snapshot.pop('file_watches') == [
                dict(scope=scope, cause=cause, sustained=True) for scope, cause in WATCH_ISSUES]
            assert snapshot.pop('inotify_instances') == dict(limit=512)
            assert snapshot == cold
        samples = sample_timings(tmp_path, clock)
        medians = {label: {field: statistics.median(sample[field] for sample in values)
                           for field in ('cpu_seconds', 'wall_seconds', 'process_cpu_seconds', 'process_wall_seconds')}
                   for label, values in samples.items()}
        with capsys.disabled():
            print('LIVE_STATUS_SERVICE ' + json.dumps(dict(equal=True, samples=samples, medians=medians,
                                                          native_programs=0, synthetic_programs=1), sort_keys=True), flush=True)
    finally:
        try:
            os.write(writer, b'x')
        except BrokenPipeError:
            pass
        os.close(writer)
        if process.poll() is None:
            process.terminate()
        process.communicate()
        seat.down()
