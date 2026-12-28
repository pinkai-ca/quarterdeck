"""One service-owned status reader. Its sole output to the publisher is an unpublished reading."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from . import presentation, service_status, service_timing, status_snapshot, status_work

# A whole reading this old would already be refused, so one that answers later is never published.
# The child is not closed for it: a cold reader runs on, and what it read stays warm for the next
# request. Only past HANG is it taken to be hung and closed, by the service or by its own alarm, in
# case the service is itself stuck in a lifecycle operation. Only one result may occupy the file.
LIMIT = status_snapshot.MAX_AGE_NS // 1_000_000_000
HANG = 5 * LIMIT
MAX_PACKET = 2 * status_snapshot.MAX_BYTES + 4 * presentation.MAX_BYTES
COMMAND = (sys.executable, '-m', __name__)


def _write(channel, value):
    data = json.dumps(value, allow_nan=False).encode()
    if len(data) > MAX_PACKET:
        raise ValueError('status packet too large')
    channel.seek(0)
    channel.write(data)
    channel.truncate()
    channel.flush()


def _read(channel):
    channel.seek(0)
    return json.loads(channel.read(MAX_PACKET + 1))


def _worker(channel, owner):
    from . import watch

    readings = watch.HeldReadings()
    with readings.inventory.job():
        _jobs(channel, owner, readings)


def _jobs(channel, owner, readings):
    from . import fleet_post, pending, post, ship, status_profile, watch
    from .tmux import Tmux
    from types import SimpleNamespace

    framework = presentation.framework_stamp()
    kept = generation = None
    store = attempts = None
    journals = pending.JournalReader()
    exports = fleet_post.ExportWorklist()
    while sys.stdin.buffer.read(1):
        signal.alarm(HANG)
        command = _read(channel)
        started = time.process_time()
        current = ship.load(Path(command['folder']))
        if store is None:
            store, attempts = post.Store(current.runtime), post.Attempts(current.runtime)
        tmux = Tmux.for_ship(current)
        if tmux.socket != command['socket']:
            raise ValueError('status server binding changed')
        mode = command['mode']
        observed = mode
        if mode != 'full' and (kept is None or command['reuse'] != generation):
            mode, observed = 'full', service_timing.StatusMode.NO_KEPT.value

        def collect():
            with (watch.held_readings(readings), pending.journal_reading(journals),
                  fleet_post.status_worklist(exports)):
                return presentation.prepare(current, tmux, framework, store, attempts,
                                            None if mode == 'full' else kept, frozenset(command['doors']),
                                            command['line_only'], mode == 'metadata', owner)

        # This job's own counts (status_work), charged by the service with the request's outcome.
        with status_work.job(exports) as work:
            work.add('door_seats', status_work.door_seats(command))  # as requested, before any fallback
            profile = command['profile']
            if profile:
                errors = []
                state = SimpleNamespace(log=lambda *a, **kw: errors.append(kw))
                result, collection = status_profile.run(state, {'path': Path(profile)}, collect)
                if errors:
                    raise OSError('status profile write failed')
            else:
                try:
                    result, collection = collect()
                except Exception:
                    if mode != 'metadata':
                        raise
                    result = None
                if result is None or mode == 'metadata' and not result:
                    mode, observed = 'full', service_timing.StatusMode.DECLINED.value
                    result, collection = collect()
        generation = command['generation']
        kept = collection
        _write(channel, dict(generation=generation, mode=mode, observed=observed, prepared=result,
                             pending=bool(collection and collection.pending_work), cpu=time.process_time() - started,
                             work=work.packet()))
        signal.alarm(0)
        os.write(1, b'.')


def publications(runtime):
    return tuple(service_status.fingerprint(path) for path in (
        runtime / presentation.NAME, status_snapshot.path(runtime), status_snapshot.path(runtime, status_snapshot.PUBLIC)))


def split(ship, files):
    """Only ordinary traffic can advance underneath a dated reading. Hold files stay fenced."""
    from . import post_reads

    root = ship.runtime / 'post'
    traffic = {str(root), *(str(root / name) for name in (
        'store', 'attempts', 'pending', 'imports', 'forwarded', 'outbound', 'drop'))}
    for seat in ship.seats:
        traffic.update((str(root / 'pending' / seat), str(root / 'drop' / seat)))
        claim = post_reads.path(ship.runtime, seat)
        traffic.update(map(str, (claim, claim.with_suffix('.lock'), claim.with_name(post_reads.PARTS),
                                 post_reads.receipts_path(ship.runtime, seat))))
    return (tuple(item for item in files if item[0] in traffic),
            tuple(item for item in files if item[0] not in traffic))


def replaced(runtime, before, after):
    """An existing post directory must still be the same directory, even as its entries change."""
    root = str(runtime / 'post')
    old = dict(before)
    return any((path == root or path.startswith(root + '/')) and old.get(path) is not None
               and (stamp is None or old[path][:3] != stamp[:3]) for path, stamp in after)


@dataclass
class Job:
    generation: int
    started: float
    files: tuple | None
    inputs: tuple
    outputs: tuple
    sample: service_timing.StatusSample
    line_only: bool
    profile: dict | None
    socket: str | None
    obsolete: bool = False
    traffic: bool = False
    late: bool = False
    superseded: bool = False  # an input change was observed during collection (Reader.poll, or a record source's
    # loss, return or unattended-order transition: Service.source_status_changed); late is its age alone


class Reader:
    """One command at a time. Pipe bytes hand the anonymous file back and forth, never a blocking payload."""

    def __init__(self):
        self.process = self.channel = self.job = None
        self.generation = 0
        self.reuse = None
        self.pending_post = False

    def start(self, service, files, inputs, sample, line_only, profile):
        if self.job is not None:
            raise RuntimeError('status reader already occupied')
        if self.process is not None and self.process.stdin.closed and not self.close():
            raise OSError('previous status reader is still exiting')
        if self.process is None:
            self.channel = tempfile.TemporaryFile(dir=service.runtime)
            # Exec with close_fds. No service lock, open ledger connection or admission survives.
            fd = self.channel.fileno()
            self.process = subprocess.Popen(
                [*COMMAND, str(fd), str(os.getpid())],
                pass_fds=(fd,), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
            os.set_blocking(self.process.stdout.fileno(), False)
        self.generation += 1
        mode, doors = service.status_request
        if mode != 'post' and not line_only:
            status_snapshot.invalidate(service.runtime)
        if (sample.trigger not in (service_timing.StatusTrigger.PERIODIC, service_timing.StatusTrigger.PROFILE)
                and not (mode == 'post' and self.pending_post)):
            (service.runtime / presentation.NAME).unlink(missing_ok=True)
        self.job = Job(self.generation, time.monotonic(), files, inputs, publications(service.runtime),
                       sample, line_only, profile, service.tmux.socket)
        _write(self.channel, dict(folder=str(service.ship.folder), socket=service.tmux.socket,
                                  generation=self.generation, reuse=self.reuse,
                                  mode=mode, doors=sorted(doors), line_only=line_only,
                                  profile=str(profile['path']) if profile else None))
        os.write(self.process.stdin.fileno(), b'.')

    def poll(self, service, now):
        """Changes coalesce into one retry from current inputs. A late or superseded answer never publishes or unlinks.

        Past LIMIT the job is late: obsolete for good, its answer read and dropped, and the child kept with its warm
        memo, Store and journals for the next request. Past HANG, or on a reversed clock, the child is closed."""
        job = self.job
        if now < job.started or now - job.started >= HANG:
            raise TimeoutError('status reader deadline')
        if not job.late and now - job.started >= LIMIT:
            job.late = job.obsolete = True
            try:  # the old line is withdrawn, as it was when a late reader was closed
                if publications(service.runtime) == job.outputs:
                    (service.runtime / presentation.NAME).unlink(missing_ok=True)
            except OSError:
                pass
            service.log('error', step='publish_status', error=repr(TimeoutError('status reader deadline')),
                        reader='kept')
        try:
            answer = os.read(self.process.stdout.fileno(), 1)
        except BlockingIOError:
            answer = None
        if answer == b'':
            raise OSError('status reader exited before replying')
        if answer is None and service.status_checked is not None and now < service.next_status:
            return None
        packet = _read(self.channel) if answer else None
        if packet is not None and packet['generation'] != job.generation:
            raise ValueError('wrong status generation')
        if not job.obsolete:
            from . import accounting_health
            outputs = publications(service.runtime)
            files = service_status.inputs(service.ship)
            changed = (job.files is None or files is None
                       or accounting_health.visible(service).shown() != job.inputs[2]
                       or service.status_checked is None or service.tmux.socket != job.socket
                       or outputs != job.outputs)
            if not changed and files != job.files:
                traffic, other = split(service.ship, files)
                changed = other != job.inputs[1]
                if not changed and traffic != job.inputs[0]:
                    changed = replaced(service.runtime, job.inputs[0], traffic)
                    job.traffic = True
            if not changed and (job.line_only or job.sample.mode == service_timing.StatusMode.METADATA):
                changed = status_snapshot.requested(service.ship)
                if job.line_only and not changed:
                    titles = [session.title for session in service.ship.sessions.values()]
                    changed = service.tmux.clients_attached(titles) is not False
            if changed:
                job.obsolete = job.superseded = True
                if outputs == job.outputs:
                    (service.runtime / presentation.NAME).unlink(missing_ok=True)
            elif job.traffic and not self.pending_post and outputs[0] is not None:
                # Independent readers must not show an unqualified old line during collection.
                (service.runtime / presentation.NAME).unlink(missing_ok=True)
                job.outputs = (None, *outputs[1:])
        if answer is None:
            from .service import STATUS_INTERVAL
            service.next_status = now + STATUS_INTERVAL
            return None
        self.job = None
        return packet

    def close(self):
        """The unreaped session leader pins its process group until all its commands have been signalled."""
        child = self.process
        self.job = self.reuse = None
        if child is not None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.stdin.close()
            child.stdout.close()
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                return False
            self.process = None
        if self.channel is not None:
            self.channel.close()
            self.channel = None
        return True


if __name__ == '__main__':
    with os.fdopen(int(sys.argv[1]), 'r+b') as channel:
        _worker(channel, int(sys.argv[2]))
