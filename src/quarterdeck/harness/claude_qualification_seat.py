"""Collect unattended qualification evidence from one owned disposable Claude seat."""

import codecs
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time

from .. import daily_live, version_reading
from ..door import Door
from ..jail_environment import service_environment
from ..seat import process_alive
from ..seat_command import qd_command
from ..ship import ShipError
from ..tmux import PrivateTmuxPathTooLong, Tmux, TmuxError
from . import claude_admission as forms
from . import claude_qualification_evidence as evidence
from . import claude_qualification_shapes as shapes
from . import claude_qualification_usage as meter
from . import claude_release as releases
from .base import program_version
from .claude_qualification import (Capture, CaseHold, GUARD_STOPS, PRIVATE_PATH_TOO_LONG,
                                   PRIVATE_RENEWAL_HELD, RECORD_SHAPES, REMOTE_CONTRADICTORY, REMOTE_DISCONNECTED,
                                   CANDIDATE_COMPOSER_UNPROVED, RESTART_COMPOSER_UNPROVED, RESTART_UNACKNOWLEDGED,
                                   RESTART_UNCLOSED, STATUSLINE_FAILED,
                                   PRIVATE_HOME_UNPROVED, REMOTE_UNREADABLE, SAFE_STOPS, Stop,
                                   WRAPPED_UNCONFIRMED)
from .claude_qualification import _publish, capture_bound, private_seat
from . import claude_qualification as qualification
from .claude_qualification_hook import FOREGROUND, TASK_SEARCH_COUNTED_MARK, TASK_SEARCH_MARK
from .claude_children import child_paths
from .record_file import MiB, PastBound, open_record, read_bytes, read_from

TAKE_SECONDS = 25
# The restart stage's checkpoint wait, after its close: shorter than the others, so that the probe's job (RESTART, 90 s)
# still runs at the stop however long the acknowledgement and close waits took (25 + 25 + 15 s).
RESTART_CHECKPOINT_SECONDS = 15
# The grouped restart's two checks of the unread state (2.1.358 only), each a named wait in restart_waits that keeps
# its first failed condition and its final one in fixed words (shapes.UNREAD_WORDS).
UNREAD_BEFORE_INPUT, UNREAD_BEFORE_RESTART = 'unread before input', 'unread before restart'
# The queue stage's waits, in order. Each starts unreached; a wait the stage reaches is proved, expired or stopped.
QUEUE_WAITS = ('working tool', 'first enqueue', 'working queue', 'root turn', 'busy watch', 're-arm', 'callback')
UNREACHED = dict(outcome='unreached', polls=0, elapsed_ms=0, read=(), rows={})
# The grouped restart's checkpoint wait, not run: 2.1.358 writes its cost row only when it stops, after the restart the
# check before it admits, so that wait could never be met there, and it stops nothing. The trace says so, no more.
SKIPPED = dict(outcome='skipped', polls=0, elapsed_ms=0, read=(), rows={})
WATCH_COUNTS = ('starts', 'enqueues', 'closes')  # evidence.watch_progress's counts, by name
# A watch reading that is not counts: no joined record to read, or one that would not decode. The driver still
# paces on (0, 0, 0); the trace keeps the word, never those zeros.
WATCH_UNAVAILABLE = 'record unavailable'
WATCH_UNREADABLE = 'record unreadable'
# The attempt's private home: its stages' fixed verdicts, by daily_live's words, in a file of their own beside the
# attempt's other evidence, whose shapes are unchanged.
PRIVATE_HOME = 'private-home.json'
HOME_STAGES = ('server', 'probes', 'launch')
# A record read covers startup and a first turn, measured at 0.2 to 0.9 MB on 2.1.331 and 2.1.333. It is bounded on
# its own: saved evidence keeps its case's capture_bound, and a read past this bound is its own hold, never
# 'unreadable'.
RECORD_BYTES = 4 * MiB
OVERSIZED = 'baseline record oversized'
POLL_LIMIT = 16
PENDING = {
    'missing file': 'baseline record file still missing',
    'undated': 'baseline record still undated',
    'pending tail': 'baseline record tail still pending',
    'session pending': 'baseline record session unproved',
    'join pending': 'baseline record contradictory',
    'turn pending': 'baseline evidence unproved',
}


def operator_program():
    link = shutil.which(forms.PROGRAM)
    if link is None:
        raise Stop('operator executable unavailable')
    link = Path(link).absolute()
    target = link.resolve(strict=True)
    version = program_version(('env', 'DISABLE_AUTOUPDATER=1', str(target), '--version'))
    if version is None:
        raise Stop('operator executable unavailable')
    return [str(link), str(target), version]


def joined_record(seat, record):
    if record is None:
        return None
    raw, info = read_bytes(record, RECORD_BYTES)
    session = seat.harness.session_id(record)
    descriptor, after = open_record(record)
    os.close(descriptor)
    if (not raw.endswith(b'\n') or len(raw) != info.st_size
            or (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
        return None
    return record, (info.st_dev, info.st_ino), session, raw


def baseline_inventory(home):
    """List native root transcript names, surfacing a directory read failure as an unknown join."""
    projects = home / 'projects'
    try:
        mode = projects.lstat().st_mode
    except FileNotFoundError:
        return set()
    if not stat.S_ISDIR(mode):
        raise ValueError('unreadable projects directory')
    paths = set()
    for folder in projects.iterdir():
        mode = folder.lstat().st_mode
        if stat.S_ISDIR(mode):
            paths.update(path for path in folder.iterdir() if path.name.endswith('.jsonl'))
        elif stat.S_ISLNK(mode):
            raise ValueError('unreadable project directory')
    return paths


@dataclass(frozen=True)
class BaselineRead:
    path: Path
    inode: tuple[int, int]
    raw: bytes
    rows: list[dict]
    session: str | None
    dated_at: datetime | None
    pending_tail: bool


def read_baseline(path, previous, launched):
    """Read complete rows from one bounded sample; retain any partial bytes for the next prefix check."""
    try:
        raw, opened = read_bytes(path, RECORD_BYTES)
        descriptor, latest = open_record(path)
        os.close(descriptor)
    except FileNotFoundError:
        raise Stop('baseline record changed') from None
    inode = opened.st_dev, opened.st_ino
    advancing = opened.st_size < latest.st_size
    if (inode != (latest.st_dev, latest.st_ino) or not opened.st_size <= len(raw) <= latest.st_size
            or not advancing and (opened.st_mtime_ns, opened.st_ctime_ns) != (latest.st_mtime_ns, latest.st_ctime_ns)
            or previous is not None and ((path, inode) != (previous.path, previous.inode)
                                         or not raw.startswith(previous.raw))):
        raise Stop('baseline record changed')
    complete = raw.rfind(b'\n') + 1
    tail = raw[complete:]
    first = session = None
    try:
        rows = evidence.decode_record(raw[:complete].decode()) if complete else []
        if tail:
            body = tail.lstrip(b' \t\r')
            if body and not body.startswith(b'{'):
                raise ValueError('unterminated row shape')
            codecs.utf_8_decode(tail, 'strict', False)
        for row in rows:
            if 'sessionId' in row:
                if row['sessionId'] != path.stem:
                    raise Stop('baseline record contradictory')
                session = path.stem
            if row.get('timestamp') is not None:
                dated = evidence.when(row['timestamp'])
                if dated is None:
                    raise ValueError('invalid native timestamp')
                if first is None:
                    first = dated
    except (ValueError, RecursionError):
        raise Stop('baseline record malformed') from None
    if first is not None and first < launched:
        raise Stop('baseline record contradictory')
    return BaselineRead(path, inode, raw, rows, session, first, bool(tail) or advancing)


def private_retained(folder: Path) -> bool:
    """Whether the private ship still holds a renewal or a seat: a hold record, a standing launch or a seat home."""
    from .. import credential, trusted_files

    runtime = folder / 'runtime'
    if any((runtime / credential.HELD).glob('*.json')):
        return True
    try:
        seats = [entry.name for entry in (runtime / 'seats').iterdir()]
    except FileNotFoundError:
        return False
    return any(os.path.lexists(trusted_files.folder(runtime, name) / trusted_files.LAUNCH)
               or os.path.lexists(runtime / 'seats' / name / 'home') for name in seats)


def launched_argv(seat, saved, expected):
    """The argv the seat's own launch gives: the adapter's, and for a new Claude conversation the scratch binding's
    session argument, which the launch adds (harness/scratch.py) and the seat's registry proves is its own."""
    from . import scratch

    argv = list(expected.argv)
    if saved.resume is not None:
        return argv, None  # a resume keeps the adapter's exact arguments
    # A fresh Claude launch always binds its new conversation (scratch.choose): one without the pair is not this
    # seat's launch, whatever else matches.
    if saved.argv[1:2] != ['--session-id'] or len(saved.argv) < 3:
        raise qualification.LaunchFailed(qualification.CAUSE_SCRATCH)
    try:
        bound = scratch.choose(seat, saved.argv[2])  # only this seat's registered binding of that session
    except ShipError:
        bound = None
    if bound is None or str(bound.session) != saved.argv[2]:
        raise qualification.LaunchFailed(qualification.CAUSE_SCRATCH)
    return list(replace(bound, fresh=True).apply(expected).argv), str(bound.session)


def same_session(recorded, bound) -> bool:
    from uuid import UUID

    try:
        return UUID(str(recorded)) == UUID(bound)
    except (ValueError, TypeError, AttributeError):
        return False


SIGN_IN_WORDS = ('valid', 'renewable', 'expired', 'unknown')


def pool_sign_in(host) -> str:
    """The shared pool's sign-in as a fixed word, read after a failed start: never a token, path or account."""
    from .. import credential

    try:
        pool = host.baseline.pool
        source = credential.pool_file(pool)
        word = credential.sign_in_status(pool, source, datetime.now(timezone.utc)) if source is not None else 'unknown'
    except Exception:
        return 'unreadable'
    return word if word in SIGN_IN_WORDS else 'unknown'


@contextmanager
def open_collector(origin, candidate, executable, *, attempt=1):
    parent = forms.location(origin.runtime, candidate.sha256, attempt)  # a retry's scratch stays in its own folder
    scratch = Path(tempfile.mkdtemp(prefix='witness-', dir=parent))
    try:
        # The private roots live in the scratch from before the server until the attempt's last probe, by the daily
        # live check's own helpers, so that nothing of the operator's home is used; they go once, with the scratch.
        roots = daily_live.private_roots(scratch)
    except OSError as error:
        shutil.rmtree(scratch)
        raise qualification.LaunchFailed(qualification.CAUSE_PRIVATE_SERVER, error) from None
    home = {}
    try:
        # Every version probe of this attempt, in this process or in its seat's own qd, runs with the private roots.
        with version_reading.private_roots(roots, str(scratch)), ExitStack() as cleanup, ExitStack() as finish:
            yield from _collect_privately(origin, candidate, executable, parent, scratch, roots, home, cleanup,
                                          finish)
    finally:
        # After the last operation of the attempt, its operator check included: the verdicts, then the scratch once.
        try:
            save_home(parent, scratch, home)
        finally:
            if not os.path.lexists(scratch / 'ship'):  # a held renewal keeps its private ship, and the scratch
                shutil.rmtree(scratch)
        if 'not private' in home.values():  # a stage judged outside its roots names itself first
            raise Stop(PRIVATE_HOME_UNPROVED) from sys.exception()


def save_home(parent: Path, scratch: Path, home: dict) -> None:
    """The stages' fixed verdicts, read from the scratch that holds them before it is removed; a stage that left none
    reads 'not observed', never 'private'. A file of its own: the attempt's other evidence keeps its shape."""
    try:
        home.setdefault('server', daily_live.NOT_OBSERVED)
        home['probes'] = daily_live.recorded_verdicts(scratch, 'probe')
        home['launch'] = daily_live.recorded_verdicts(scratch, 'launch')
    except Exception:
        home.update(dict.fromkeys(HOME_STAGES, daily_live.NOT_OBSERVED))
    with releases._directory(parent, 0o700) as attempt:
        _publish(attempt, PRIVATE_HOME, forms.canonical(
            {'contract': forms.CONTRACT, 'home': {stage: home[stage] for stage in HOME_STAGES}}))


@dataclass
class _RestartProbe:
    pane: str
    reservation: str
    events: list[str] = field(default_factory=list)
    authorized: bool = False
    enter: bool = False
    failed: bool = False
    buffer: str | None = None
    payload: str | None = None
    capture: str | None = None
    ended: dict | None = None


class _ProbeTmux(Tmux):
    """One private server across both Doors and teardown. Observe the actual transport
    calls. Only the reserved paste and its one Enter may write during this interval.
    """
    probe = None
    after_down = None

    def kill_session_id(self, identity):
        # temporary_seat calls end_session after down and before remove_home.
        # Observe that point only during this collector's explicit CLOSE. Even
        # when the last window already went away, the callback still runs.
        super().kill_session_id(identity)
        if self.after_down is not None:
            self.after_down()

    def _run(self, *args, stdin=None, start=False):
        probe = self.probe
        if probe is None or not args:
            return super()._run(*args, stdin=stdin, start=start)
        writes = ('load-buffer', 'paste-buffer', 'send-keys', 'send-prefix', 'send')
        if (args[0] not in writes and not any(a in writes for a in args[1:])
                and not (args[0] == 'if-shell' and any(a.startswith(('send-keys ', 'paste-buffer ')) for a in args))):
            return super()._run(*args, stdin=stdin, start=start)
        # A refused or interrupted write also invalidates the observation, even
        # if its caller catches the failure. Keep no input text in this evidence.
        if probe.failed:
            raise Stop(qualification.GROUPED_UNPROVED)
        probe.failed = True
        if not probe.authorized:
            raise Stop(qualification.GROUPED_UNPROVED)
        if (not probe.events and len(args) == 4 and args[:2] == ('load-buffer', '-b') and args[3] == '-'
                and stdin == evidence.RESTART_INPUT):
            probe.buffer = args[2]
            probe.payload = hashlib.sha256(stdin.encode()).hexdigest()
            event = 'loaded'
        elif (probe.events == ['loaded'] and stdin is None
              and args == ('paste-buffer', '-d', '-b', probe.buffer, '-t', probe.pane, '-p')):
            event = 'pasted'
        elif (probe.events == ['loaded', 'pasted'] and probe.enter and stdin is None
              and args == ('send-keys', '-t', probe.pane, 'Enter')):
            event = 'submitted'
        else:
            raise Stop(qualification.GROUPED_UNPROVED)
        result = super()._run(*args, stdin=stdin, start=start)
        probe.events.append(event)
        probe.failed = False
        return result


def _collect_privately(origin, candidate, executable, parent, scratch, roots, home, cleanup, finish):
    """The collector's own lifetime inside the attempt's private roots: its server and seat end at its close step or
    its exit, before the remote cleanup is proved; the private ship goes with them, the private roots stay."""
    collector = None

    def save_shapes():
        data = collector.diagnostics() if collector is not None else shapes.diagnostics()
        with releases._directory(parent, 0o700) as attempt:
            _publish(attempt, RECORD_SHAPES, forms.canonical(data))

    # Both the explicit close step and an early exit save the reading before
    # temporary_seat retires its home. The coordinator drops it on success.
    finish.callback(cleanup.close)
    finish.callback(save_shapes)
    try:
        server = _ProbeTmux if candidate.version == forms.GROUPED_VERSION else Tmux
        tmux = server.private(origin.runtime, use_environment=False, environment=private_environment(scratch, roots))
    except TmuxError as error:
        if isinstance(error, PrivateTmuxPathTooLong):
            raise Stop(PRIVATE_PATH_TOO_LONG) from None
        raise qualification.LaunchFailed(qualification.CAUSE_PRIVATE_SERVER, error) from None

    def close_server():
        if not tmux.close():
            raise Stop('private cleanup unconfirmed')  # a fenced origin's lease still names it
        if private_retained(scratch / 'ship'):
            # A renewal not yet carried, or a seat not proved ended: the scratch and its binding stay, so the
            # fence can still carry it (qd down, settlement or the lease); the attempt never clears it itself.
            raise Stop(PRIVATE_RENEWAL_HELD)
        if os.path.lexists(scratch / 'ship'):
            shutil.rmtree(scratch / 'ship')  # the private ship; its roots stay until the attempt's last probe
        from .. import pool_fence

        pool_fence.release_nested(scratch / 'ship')

    cleanup.callback(close_server)

    # Run after the temporary seat (including retirement of its transport), while
    # the private post inventory still exists. close_server always runs afterwards.
    def retired():
        if getattr(collector, 'unread_final', None) is not None:
            collector.unread_retired()

    cleanup.callback(retired)
    with releases._directory(parent, 0o700) as attempt:
        _publish(attempt, 'socket.json', forms.canonical({'contract': forms.CONTRACT, 'socket': tmux.socket}))
    host = cleanup.enter_context(private_seat(origin, candidate, executable, tmux=tmux, folder=scratch / 'ship',
                                              geometry=evidence.GEOMETRY))
    home['server'] = daily_live.server_verdict(tmux, roots, scratch)  # its server is up; no program has started
    if home['server'] == 'not private':
        raise Stop(PRIVATE_HOME_UNPROVED)  # judged before anything runs: nothing ran outside its roots
    pin = origin.program_pins[forms.PROGRAM]
    baseline = forms.Artifact(releases._active_version(pin), pin.sha256)
    collector = Collector(host, finish.close, baseline, forms.Artifact(candidate.version, candidate.sha256),
                          operator_program, origin=origin)
    finish.callback(collector.measure_usage)
    try:
        yield collector
    finally:
        stopped = sys.exception()
        collector.note_launch(stopped)  # before finish.close saves the shapes: a failed start is named in them
        if (isinstance(stopped, Stop) and str(stopped) in GUARD_STOPS and collector.baseline_ready
                and collector.baseline_attempt['stage'] == 'not reached'):
            # The coordinator checked its guard before it could issue the baseline input reservation.
            collector.baseline_attempt.update(stage='guard', hold=str(stopped))
        try:
            finish.close()
        except Exception as error:
            if isinstance(stopped, Stop) and collector.baseline_attempt['hold'] == str(stopped):
                raise error from stopped
            raise
        if collector.operator_before is not None and collector.operator_after is None:
            collector.check_operator()  # inside the private roots, which outlive the server and the seat


def private_environment(scratch: Path, roots: dict[str, str]) -> dict[str, str]:
    """What the attempt's private server starts with: the service's own list (service_environment), as before, with
    the private roots and the two markers that carry them through its seat's probes and its start gate, as the daily
    live check gives them (daily_live.private_environment). Nothing else of this process's environment is added."""
    private = daily_live.private_environment(scratch, roots)
    names = (*roots, version_reading.PRIVATE_ROOT, version_reading.PRIVATE_NAMES)
    return {**service_environment(os.environ), **{name: private[name] for name in names}}


FAILURE_SHAPES = 6  # the read rows whose shapes a failure keeps: its first three and its last three
FRAME_KEPT = 3  # per reading context: its first frame and its last three


def _failed(collector, name, predicate, read, *, fields=None, decoded=None):
    """Keep why a case's last attempt failed: its first failing check by name and the rows its checks read, by
    index, with those rows themselves for the trace's shapes (never their values: shapes.failure)."""
    failures = getattr(collector, 'failures', None)
    if failures is None:
        return
    read = list(read)
    chosen = read if len(read) <= FAILURE_SHAPES else read[:FAILURE_SHAPES // 2] + read[-(FAILURE_SHAPES // 2):]
    if decoded is None and chosen and fields is not None and isinstance(fields.get('record'), str):
        try:
            decoded = evidence.decode_record(fields['record'])
        except (ValueError, RecursionError):
            pass
    rows = {index: decoded[index] for index in chosen if index < len(decoded)} if decoded else {}
    previous = failures.get(name) or {}
    failures[name] = dict(predicate=predicate, read=read, rows=rows, attempts=previous.get('attempts', 0) + 1)


def _judged(collector, context, screen, frame, proved):
    """Keep one judged frame's reading, as screen fields alone: never the screen's text."""
    frames = getattr(collector, 'frames', None)
    if frames is None or screen is None:
        return
    reading = dict(ready=bool(proved), box_empty=screen.box == '', box_shown=screen.box is not None,
                   working=screen.working, queued=screen.queued, starting=screen.starting,
                   interruption=screen.interruption.name if screen.interruption is not None else None,
                   unknown=screen.unknown is not None, width=frame.get('width'), height=frame.get('height'))
    kept = frames.setdefault(context, dict(count=0, first=None, last=[]))
    kept['count'] += 1
    if kept['first'] is None:
        kept['first'] = reading
    kept['last'] = [*kept['last'], reading][-FRAME_KEPT:]


class Collector:
    probes = ()  # the ids of the synthetic ship messages this check posted, in order (ship_message)
    settled = ()  # the probes the restart stage reported on before its input (settle_probes)

    def __init__(self, host, close, baseline, candidate, operator=None, *, origin=None):
        self.host = host
        self.usage = None
        self.reservations = set()
        self.close = close
        self.baseline = baseline
        self.candidate = candidate
        self.unread_final = self.restart_end = self.probe = self.restart_exit = None
        self.operator = operator
        self.seat = self.door = self.launch = self.saved = self.prefix = None
        self.remote_prefix = self.remote_history = self.restart_binding = None
        self.baseline_seen = self.baseline_submission = self.baseline_read = None
        self.baseline_attempt = shapes.input_attempt()
        self.baseline_launch = self.baseline_record = self.resume_record = None
        self.baseline_turn = self.baseline_ready = self.resume_checked = False
        self.wrapped_before = self.wrapped_seen = None
        self.operator_before = self.operator_after = None
        self.failures = {}  # case name -> why its last attempt failed and the rows its checks read (shapes.failure)
        self.frames = {}  # reading context -> every frame judged there, as screen fields alone (shapes.frame)
        self.remote = {}  # 'baseline' or 'candidate' -> its last remote observation's branch and triple positions
        self.origin = origin  # the ship whose pool the private seat shares: its ledger is the allowance status reads
        self.model_selection = None  # the current model the screen step re-selected, proved at the wrapped input
        self.composer_frames = {}  # 'empty', 'held', 'folded': the frames the inputs already showed (composer)
        self.launch_failure = None  # the fixed cause of a failed start, and the pool's sign-in read after it
        self.bound_session = None  # a new conversation's session, as its launch named it: its record must be it
        self.waits = {}  # the restart stage's waits by name: outcome, polls, time and the rows read (shapes.wait)
        self.queue_waits = {}  # the queue stage's waits by name, the same way, with the watch counts last read
        self.last_progress = None  # the last watch counts a wait read (watch_progress)
        self.input_outcome = None  # the current input's own reading (submitted_now), once its transport began

    def wait(self, ticket, observe, *, deadline=None):
        next_guard = time.monotonic()
        bounded = deadline is not None
        if deadline is None:
            deadline = next_guard + TAKE_SECONDS
        while True:
            if result := observe():
                return result
            now = time.monotonic()
            if now >= deadline:
                return None
            if now >= next_guard:
                ticket.guard()
                next_guard = now + 1
            time.sleep(min(0.2, deadline - now) if bounded else 0.2)

    def inspect(self):
        self.require_launch()
        if screen := self.door.screen():
            pane = self.door.captured_pane
            if not self.owned_pane(pane):
                raise Stop('qualification launch changed')
            self.require_launch()
            self.check_account(screen)
            return screen, dict(pane=pane.id, pid=pane.pid, width=pane.width, height=pane.height,
                                text=self.door.captured_text)
        self.require_launch()
        return None

    @staticmethod
    def check_account(screen):
        if 'Not logged in' in screen.text or screen.interruption and screen.interruption.name in ('login', 'sign in'):
            raise Stop('sign-in required')
        if screen.unknown or screen.interruption:
            raise Stop('unfamiliar account question')

    def owned_pane(self, pane):
        return (pane is not None and not pane.dead
                and (pane.id, pane.pid) == (self.saved.pane, self.saved.pid))

    def require_launch(self):
        try:
            same = (self.seat.launched() == self.saved and process_alive(self.saved.pid, self.saved.start)
                    and self.owned_pane(self.seat.pane()))
        except (OSError, ValueError, TmuxError):
            same = False
        if not same:
            raise Stop('qualification launch changed')

    def ready(self, context='idle before input'):
        """A frame captured now that the evidence itself reads as ready (evidence._ready), with the door's reading
        open: the one readiness the seat waits for and the evidence later judges."""
        found = self.inspect()
        if found is not None:
            screen, frame = found
            proved = evidence._ready(self.launch, frame) and self.door.reading(screen).open
            _judged(self, context, screen, frame, proved)
            if proved:
                return frame
        return None

    def note_launch(self, stopped):
        """After a start that failed: its one fixed cause, and the shared pool's sign-in as a fixed word."""
        if not isinstance(stopped, qualification.LaunchFailed) or self.launch_failure is not None:
            return
        self.launch_failure = dict(stopped.fields(), pool_sign_in=pool_sign_in(self.host))

    def started(self, seat, artifact, resumed):
        self.seat, self.door = seat, Door(seat)
        failed = qualification.LaunchFailed
        saved = seat.launched()
        pin = seat.ship.program_pins[forms.PROGRAM]
        if saved is None:
            raise failed(qualification.CAUSE_NO_RECORD)
        for cause, wrong in ((qualification.CAUSE_VERSION, saved.version != artifact.version),
                             (qualification.CAUSE_PIN, pin.sha256 != artifact.sha256),
                             (qualification.CAUSE_HARNESS, saved.harness != forms.PROGRAM),
                             (qualification.CAUSE_REMOTE_CONTROL, seat.spec.remote_control is not False),
                             (qualification.CAUSE_RESUME, (saved.resume is not None) != resumed)):
            if wrong:
                raise failed(cause)
        brief = seat.ship.runtime / 'brief' / f'{seat.name}.md'
        # The opening this launch's own plan handed the adapter (Seat.planned_launch), never one read back from the
        # argv: a resume that carried an index is expected with exactly that index, and one that carried none bare.
        planned = getattr(seat, 'planned_launch', None)
        if not (isinstance(planned, tuple) and len(planned) == 2 and planned[0] == saved.resume
                and (planned[1] is None or isinstance(planned[1], str))):
            raise failed(qualification.CAUSE_ARGUMENTS)
        expected = seat.harness.launch(seat.adapter_spec(), seat.pool, seat.home, brief, saved.resume, planned[1])
        if saved.argv[:1] != [str(pin.path)]:
            raise failed(qualification.CAUSE_PROGRAM)
        argv, session = launched_argv(seat, saved, expected)
        if saved.argv != argv:
            raise failed(qualification.CAUSE_ARGUMENTS)
        self.bound_session = session
        self.saved = saved
        self.require_launch()
        self.launch = dict(pane=saved.pane, pid=saved.pid, start=saved.start, at=saved.at, version=saved.version,
                           sha256=artifact.sha256, remote=seat.spec.display, resume=saved.resume,
                           # its brief's own absolute watch, by the renderer the brief and the hook use alike
                           watch=qd_command(seat.ship.folder, 'inbox', '--wait'))

    def record(self):
        if self.launch is None:
            return None
        try:
            if self.saved != self.seat.launched():
                return None
            path = self.seat.record()
            snapshot = joined_record(self.seat, path)
            if snapshot is None or self.seat.record() != path or self.seat.launched() != self.saved:
                return None
            _, _, session, raw = snapshot
            data = dict(launch=self.launch, session=session, record=raw.decode())
        except (OSError, ValueError):
            return None
        if self.launch['resume'] is None:
            self.baseline_record = snapshot
        return snapshot, data

    def tool_decisions(self):
        """The hook's decision file in the private workspace, read before cleanup: its bytes, None when there is none,
        or 'unreadable'. shapes screens every line again; nothing of it is trusted here."""
        from .claude_qualification_hook import DECISIONS
        try:
            raw, _ = read_bytes(self.seat.ship.workspace / DECISIONS, shapes.DECISION_BYTES)
        except FileNotFoundError:
            return None
        except (OSError, PastBound):
            return 'unreadable'
        return raw

    def diagnostics(self):
        try:
            found = self.record()
        except Exception:
            found = None  # An optional last read cannot discard the already collected attempt facts.
        try:
            decisions = self.tool_decisions()
        except Exception:
            decisions = 'unreadable'
        return shapes.diagnostics(decisions=decisions, child=getattr(self, 'child_reading', None),
            prefix=self.prefix, baseline=self.baseline_record, baseline_launch=self.baseline_launch,
            turn=self.baseline_turn, ready=self.baseline_ready, resume=self.resume_record,
            resume_checked=self.resume_checked, cleanup=found[0] if found else None, attempt=self.baseline_attempt,
            failures=self.failures, frames=self.frames, remote=self.remote, launch_failure=self.launch_failure,
            waits=getattr(self, 'waits', None), queue_waits=getattr(self, 'queue_waits', None))

    def capture(self, name, fields):
        case = forms.BY_NAME[name]
        artifact = self.baseline if case.step in forms.BASELINE_STEPS else self.candidate
        raw = forms.canonical(fields)
        if len(raw) > capture_bound(name):
            _failed(self, name, 'evidence bound', (), fields=fields)
            return None
        if not evidence.matches(case, artifact, raw, baseline=self.baseline):
            predicate, read = evidence.explain(case, artifact, raw, baseline=self.baseline)
            _failed(self, name, predicate, read, fields=fields)
            return None
        getattr(self, 'failures', {}).pop(name, None)
        grouped = forms.grouped_case(name, artifact.version)
        return Capture(forms.Observation(name, artifact.version, artifact.sha256,
                                         forms.EXCLUDED if grouped else forms.NATIVE,
                                         forms.GROUPED_HOLD if grouped else case.form,
                                         hashlib.sha256(raw).hexdigest()), raw)

    def record_capture(self, name, **extra):
        self.inspect()  # explicit stop on a new question before any later action
        if found := self.record():
            if name in evidence.WRAPPED_CASES or name in ('model', 'busy-watch'):
                found = self.wrapped_record(found)
            return self.capture(name, found[1] | extra)
        return None

    def wrapped_record(self, found):
        if not self.same_prefix(found[0], self.wrapped_seen or self.wrapped_before):
            raise Stop(WRAPPED_UNCONFIRMED)
        self.wrapped_seen = found[0]
        raw = self.wrapped_before[3]
        return found[0], found[1] | {'submission': dict(length=len(raw), sha256=hashlib.sha256(raw).hexdigest())}

    def press_input(self, ticket, *, deadline=None):
        payload = evidence.ACTION[ticket.step]
        baseline = ticket.step == forms.Step.BASELINE_INPUT
        wrapped = ticket.step == forms.Step.CANDIDATE_INPUT

        def verify():
            ticket.guard()
            inspected = self.inspect()
            if inspected is None:
                return False
            if baseline:
                screen, frame = inspected
                return screen.working is False and (frame['width'], frame['height']) == evidence.GEOMETRY
            if wrapped:
                # The Door runs this check again after the paste, just before submitting.
                found = self.record()
                before = self.wrapped_before or self.prefix
                if found is None or before is None or not self.same_prefix(found[0], before):
                    return False
                self.wrapped_before = found[0]
            return True

        if baseline:
            attempt = self.baseline_attempt
            if not self.baseline_ready or self.ready_frame() is None:
                raise Stop('baseline composer unproved')
            self.baseline_boundary(ticket, deadline)

            def before_enter(screen, pane):
                attempt['stage'] = 'before Enter'
                ticket.guard()
                self.check_account(screen)
                snapshot = self.baseline_boundary(ticket, deadline)
                inspected = self.inspect()
                if inspected is None:
                    return False
                current, frame = inspected
                final_pane = self.door.captured_pane
                if (not self.owned_pane(pane) or not self.owned_pane(final_pane) or pane.in_mode or final_pane.in_mode
                        or (pane.width, pane.height) != evidence.GEOMETRY
                        or (frame['width'], frame['height']) != evidence.GEOMETRY
                        or current.working is not False or current.queued or current.starting
                        or current.box != screen.box
                        or getattr(current, 'draft_evidence', None) != getattr(screen, 'draft_evidence', None)
                        or not self.door.matches(self.seat.harness.box(payload), current)):
                    return False
                ticket.guard()
                self.require_launch()
                raw = snapshot[3] if snapshot else b''
                submitted = datetime.fromtimestamp(ticket.clock(), timezone.utc)
                if submitted < self.saved.when:
                    return False
                self.baseline_submission = dict(reservation=ticket.reservation, length=len(raw),
                                                sha256=hashlib.sha256(raw).hexdigest(), at=submitted.isoformat())
                attempt['submit_offset_ms'] = round((submitted - self.saved.when).total_seconds() * 1000)
                attempt['stage'] = 'submit transport'
                # Door now makes its one key-send command. A raised error leaves its outcome unknown.
                attempt['submit'] = 'unconfirmed'
                return True

            try:
                result = ticket.input(lambda: self.door.deliver(payload, confirm=False, verify=verify,
                                                                 before_enter=before_enter), outcome=self.submitted_now)
            except TmuxError:
                if attempt['submit'] == 'unconfirmed':
                    raise Stop('baseline submit transport unconfirmed') from None
                raise
            finally:
                if attempt['stage'] == 'before paste' and self.door.paste_started:
                    attempt['stage'] = 'before Enter'
            if result.result != 'typed' or self.baseline_submission is None:
                raise Stop('exact submission unconfirmed')
            attempt['submit'] = 'returned'
            return

        if wrapped:
            # The staged build has no admission yet. Confirm this probe with its joined native record below.
            result = ticket.input(lambda: self.door.deliver(payload, confirm=False, verify=verify),
                                  outcome=self.submitted_now)
            if result.result != 'typed' or self.door.before_submit is None or self.wrapped_before is None:
                raise Stop(WRAPPED_UNCONFIRMED)
            self.keep_submit_frame('folded')
            return
        if ticket.step == forms.Step.CANDIDATE_RESTART and getattr(self.candidate, 'version', None) == forms.GROUPED_VERSION:
            def restart_enter(screen, pane):
                if (not self.owned_pane(pane) or pane.in_mode or screen.working is not False or screen.queued
                        or not self.door.matches(self.seat.harness.box(payload), screen)):
                    return False
                ticket.guard()
                self.unread_clear()
                found = self.record()
                if not found or found[0] != self.unread_initial:
                    return False
                if self.probe.events != ['loaded', 'pasted'] or self.probe.enter:
                    return False
                self.probe.enter = True
                self.restart_submission = dict(reservation=ticket.reservation,
                                               prefix=evidence.record_boundary(found[0][3]),
                                               at=datetime.fromtimestamp(ticket.clock(), timezone.utc).isoformat())
                return True

            def submit():
                if self.probe.reservation != ticket.reservation or self.probe.events:
                    raise Stop(qualification.GROUPED_UNPROVED)
                self.probe.authorized = True
                try:
                    return self.door.deliver(payload, verify=verify, before_enter=restart_enter)
                finally:
                    self.probe.authorized = False

            result = ticket.input(submit, outcome=self.submitted_now)
            self.require_submitted()
            if (result.result not in ('delivered', 'pending') or self.input_outcome != qualification.INPUT_SUBMITTED
                    or self.restart_submission is None):
                raise Stop('exact submission unconfirmed')
            return
        result = ticket.input(lambda: self.door.deliver(payload, verify=verify), outcome=self.submitted_now)
        if ticket.step == forms.Step.CANDIDATE_QUEUE:
            self.keep_submit_frame('held')
        if result.result not in ('delivered', 'queued', 'pending'):
            # A local command can have its own record proof after the normal Door confirmation window.
            if ticket.step != forms.Step.CANDIDATE_COMPACT or self.door.before_submit is None:
                raise Stop('exact submission unconfirmed')

    def submission(self):
        """What the door's last delivery did with its one submit key (Door.submit_key): the input receipt's word."""
        return {None: qualification.INPUT_NOT_SUBMITTED, 'sent': qualification.INPUT_SUBMITTED}.get(
            getattr(self.door, 'submit_key', 'unknown'), qualification.INPUT_UNCERTAIN)

    def submitted_now(self):
        """This input's own reading of the door, taken by its ticket only once its transport began (the door's
        delivery resets the key first), and kept as this invocation's outcome: a key a previous delivery sent is
        never read for an input whose ticket stopped before its transport."""
        self.input_outcome = self.submission()
        return self.input_outcome

    def keep_submit_frame(self, name):
        """The frame the door saw just before Enter, kept for the composer case: its pane and the screen's text."""
        screen, pane = self.door.before_submit, self.door.captured_pane
        if screen is not None and pane is not None and self.owned_pane(pane):
            self.composer_frames[name] = dict(pane=pane.id, pid=pane.pid, width=pane.width, height=pane.height,
                                              text=screen.text)

    def start(self, ticket):
        self.operator_before = self.operator()
        ticket.guard()
        self.started(self.host.start(), self.baseline, resumed=False)
        self.baseline_launch = self.launch
        yield self.capture('baseline-pin', {'launch': self.launch})
        proof = self.wait(ticket, self.ready_frame)
        if proof is None:
            raise Stop('baseline composer unproved')
        self.baseline_ready = True
        yield proof

    def ready_frame(self):
        found = self.inspect()
        if found is not None:
            proof = self.capture('baseline-ready', {'launch': self.launch, 'frame': found[1]})
            _judged(self, 'baseline ready', found[0], found[1], proof is not None)
            return proof
        return None

    def baseline_snapshot(self):
        """Distinguish an empty inventory from an unreadable or competing early join."""
        self.require_launch()
        excluded = set(map(Path, self.saved.records_before))

        def inventory():
            return baseline_inventory(self.seat.home) - excluded

        try:
            paths = inventory()
            if len(paths) > 1:
                raise Stop('baseline record ambiguous')
            joined = self.seat.join()
            if joined.reason == 'no record yet' and not paths and self.baseline_seen is None:
                if inventory():
                    raise Stop('baseline record changed')
                self.require_launch()
                return None
            path = joined.record
            if path is None:
                raise Stop('baseline record changed' if self.baseline_seen is not None else 'baseline record unavailable')
            if paths != {path}:
                raise Stop('baseline record changed')
            snapshot = joined_record(self.seat, path)
            if snapshot is None:
                raise Stop('baseline record unavailable')
            if self.bound_session is not None and not same_session(snapshot[2], self.bound_session):
                raise Stop('baseline record contradictory')  # not the conversation its launch named
            if self.baseline_seen is not None and not self.same_prefix(snapshot, self.baseline_seen):
                raise Stop('baseline record changed')
            if self.seat.join().record != path or inventory() != paths:
                raise Stop('baseline record changed')
            data = dict(launch=self.launch, session=snapshot[2], record=snapshot[3].decode())
            if not evidence.baseline_joined(data):
                raise Stop('baseline record unavailable')
        except PastBound:
            raise Stop(OVERSIZED) from None
        except (OSError, ValueError, AttributeError, TypeError, RecursionError):
            raise Stop('baseline record unavailable') from None
        self.require_launch()
        self.baseline_seen = self.baseline_record = snapshot
        return snapshot, data

    def baseline_observation(self, *, after_enter):
        """Check the ordinary join against the sole eligible file and the bytes already witnessed."""
        self.require_launch()
        excluded = set(map(Path, self.saved.records_before))

        def inventory():
            try:
                home = self.seat.home
                if not stat.S_ISDIR(home.lstat().st_mode):
                    raise ValueError('unreadable seat home')
                paths = baseline_inventory(home) - excluded
            except (OSError, ValueError):
                if after_enter:
                    self.baseline_attempt['home_file'] = 'unreadable'
                raise Stop('baseline record unreadable') from None
            if after_enter:
                self.baseline_attempt['home_file'] = 'present' if paths else 'absent'
                self.baseline_attempt['file_seen'] |= bool(paths)
            if len(paths) > 1:
                raise Stop('baseline record ambiguous')
            return next(iter(paths), None)

        path = inventory()
        if self.baseline_read is not None and path != self.baseline_read.path:
            raise Stop('baseline record changed')
        try:
            first = read_baseline(path, self.baseline_read, self.saved.when) if path is not None else None
            # The normal reader can treat a complete-looking tail as a row or refuse a file with
            # only a partial first row. Neither can settle a join at such a boundary.
            joined = self.seat.join() if first is None or not first.pending_tail else None
            final_path = inventory()
            if (path is not None and final_path != path
                    or joined is not None and joined.record is not None and joined.record != final_path):
                raise Stop('baseline record changed')
            latest = read_baseline(final_path, first, self.saved.when) if final_path is not None else None
            if final_path is not None and inventory() != final_path:
                raise Stop('baseline record changed')
            self.require_launch()
        except PastBound:
            raise Stop(OVERSIZED) from None
        except (OSError, TmuxError):
            raise Stop('baseline record unreadable') from None
        self.baseline_read = latest
        if joined is not None and joined.record is None and joined.reason != 'no record yet':
            if (joined.reason or '').startswith('ambiguous'):
                raise Stop('baseline record ambiguous')
            if (joined.reason or '').startswith(('record missing', 'record reader changed')):
                raise Stop('baseline record changed')
            raise Stop('baseline record unreadable')
        if latest is None:
            return 'missing file', None, None

        turn_closed = False
        judge = evidence.Judge() if after_enter else evidence.PLAIN
        judge.rows(latest.rows)

        def note_failure(predicate):
            if after_enter:
                _failed(self, 'baseline-turn', predicate, sorted(judge.read),
                        decoded=latest.rows)

        try:
            if after_enter:
                boundary = self.baseline_submission
                start = latest.raw[:boundary['length']].count(b'\n')
                index = evidence.baseline_input_index(latest.rows, latest.session, self.launch, start,
                                                      evidence.when(boundary['at']), judge)
                turn_closed = evidence.baseline_turn_closed(latest.rows, latest.session, self.launch, index, judge)
            elif any(evidence.baseline_prompt(row) is not None for row in latest.rows):
                raise Stop('baseline record contradictory')
        except ValueError:
            note_failure('baseline record contradictory')
            raise Stop('baseline record contradictory') from None
        except (TypeError, AttributeError, KeyError, RecursionError):
            note_failure('baseline record malformed')
            raise Stop('baseline record malformed') from None
        if after_enter and not turn_closed:
            note_failure('baseline turn')

        if latest.pending_tail:
            return 'pending tail', None, None
        if joined is None:
            return 'join pending', None, None
        if joined.record is not None and (latest.dated_at is None or latest.session is None):
            raise Stop('baseline record contradictory')
        if latest.dated_at is not None and joined.record is None:
            # A first dated row may arrive after the join's own read. Both the complete earlier bytes and the
            # later sample must agree that the dated row could only have appeared by appending.
            if first is not None and first.dated_at is not None:
                raise Stop('baseline record contradictory')
            return 'join pending', None, None
        if latest.session is None:
            return ('undated' if after_enter else 'session pending'), None, None
        snapshot = final_path, latest.inode, latest.session, latest.raw
        if latest.dated_at is None:
            return 'undated', snapshot, None
        data = dict(launch=self.launch, session=latest.session, record=latest.raw.decode())
        if not evidence.baseline_joined(data):
            raise Stop('baseline record contradictory')
        self.baseline_seen = self.baseline_record = snapshot
        return ('turn pending' if after_enter and not turn_closed else 'joined'), snapshot, data

    def baseline_boundary(self, ticket, deadline):
        outcome = 'missing file'

        def observe():
            nonlocal outcome
            outcome, snapshot, _ = self.baseline_observation(after_enter=False)
            if outcome == 'missing file' or snapshot is not None:
                return (snapshot,)
            return None

        boundary = self.wait(ticket, observe, deadline=deadline)
        if boundary is None:
            raise Stop(PENDING[outcome])
        return boundary[0]

    def baseline_input(self, ticket):
        attempt = self.baseline_attempt
        attempt['stage'] = 'before paste'
        try:
            self.press_input(ticket, deadline=time.monotonic() + TAKE_SECONDS)
            attempt['stage'] = 'post-Enter poll'
            began = time.monotonic()
            outcome = 'unseen'

            def observe():
                nonlocal outcome
                elapsed = round((time.monotonic() - began) * 1000)
                outcome = 'unavailable'
                attempt['home_file'] = 'unseen'
                try:
                    self.inspect()
                    outcome, snapshot, data = self.baseline_observation(after_enter=True)
                    if outcome == 'joined':
                        proof = self.capture('baseline-turn', data | {'submission': self.baseline_submission})
                        if proof is not None:
                            outcome = 'accepted'
                            self.prefix = snapshot
                            return proof
                        raise Stop('baseline evidence unproved')
                    return None
                except Stop as error:
                    reason = str(error)
                    outcome = {
                        'qualification launch changed': 'changed',
                        'baseline record changed': 'changed',
                        'baseline record unreadable': 'unreadable',
                        OVERSIZED: 'oversized',
                        'baseline record ambiguous': 'ambiguous',
                        'baseline record malformed': 'malformed',
                        'baseline record contradictory': 'contradictory',
                    }.get(reason, 'held')
                    raise
                finally:
                    poll = {'offset_ms': elapsed, 'outcome': outcome, 'home_file': attempt['home_file']}
                    attempt['poll_count'] += 1
                    if len(attempt['polls']) < POLL_LIMIT:
                        attempt['polls'].append(poll)
                    else:
                        attempt['polls'][-1] = poll

            proof = self.wait(ticket, observe, deadline=began + TAKE_SECONDS)
            if proof is None:
                attempt['stage'] = 'post-Enter timeout'
                raise Stop(PENDING[outcome])
        except Stop as error:
            reason = str(error)
            if reason in GUARD_STOPS:
                attempt['stage'] = 'guard'
            attempt['hold'] = reason if reason in SAFE_STOPS else 'witness held'
            raise
        except Exception:
            attempt['hold'] = 'private transport failed'
            raise
        self.baseline_turn = True
        attempt['stage'] = 'accepted'
        yield proof

    @staticmethod
    def same_prefix(snapshot, before):
        old_path, old_inode, old_session, old_raw = before
        path, inode, session, raw = snapshot
        return (old_path, old_inode, old_session) == (path, inode, session) and raw.startswith(old_raw)

    def resume(self, ticket):
        if self.prefix is None:
            raise Stop('baseline prefix unavailable')
        if not (self.baseline_turn and self.baseline_ready):
            raise Stop('baseline evidence unproved')
        ticket.guard()
        before = self.baseline_snapshot()
        if before is None or not self.same_prefix(before[0], self.prefix):
            raise Stop('baseline prefix changed')
        if before[0] != self.prefix and self.capture('baseline-turn', before[1] | {'submission': self.baseline_submission}) is None:
            raise Stop('baseline evidence unproved')
        self.remote_prefix = before[0]
        self.started(self.host.resume(), self.candidate, resumed=True)
        # Readiness is the evidence's own, on a frame captured at each poll: a frame it would reject never ends the
        # wait, and a wait that never sees one fails by name.
        if not self.wait(ticket, lambda: self.ready('candidate ready')):
            raise Stop(CANDIDATE_COMPOSER_UNPROVED)

        def candidate_ready():
            frame = self.ready('candidate ready')
            if frame:
                self.composer_frames['empty'] = frame
            return self.record_capture('candidate-ready', frame=frame) if frame else None

        if proof := self.wait(ticket, candidate_ready):
            yield proof
        self.resume_checked = True
        current = self.record()
        self.resume_record = current[0] if current is not None else None
        if self.resume_record is None or not self.resume_record[2]:
            raise Stop('resumed record unavailable')
        if self.resume_record[:3] != self.prefix[:3] or self.launch['resume'] != self.prefix[2]:
            raise Stop('resumed record identity changed')
        if not self.same_prefix(self.resume_record, self.prefix):
            raise Stop('baseline prefix changed')
        yield self.capture('candidate-pin', {'launch': self.launch})
        # No phone link is started, so nothing waits for one: remote-resume is recorded as advisory by
        # the attempt (forms.ADVISORY), never observed and never passed here.

    def remote_observation(self, found, *, stage=None):
        label = stage or ('baseline' if self.launch is None or self.launch['resume'] is None else 'candidate resume')
        remote, event, reason, branch, positions = self._remote_observation(found)
        self.remote[label] = dict(branch=branch, **positions)
        return remote, event, reason

    def _remote_observation(self, found):
        """Return the remote verdict and the fixed branch name with its bounded triple positions."""
        positions = dict(triples=[], omitted_triples=0)
        if found is None:
            return None, None, REMOTE_UNREADABLE, 'record unreadable', positions
        snapshot, data = found
        start = 0
        if self.launch['resume'] is not None:
            prefix = getattr(self, 'remote_prefix', None) or self.prefix
            if not self.same_prefix(snapshot, prefix):
                return None, None, REMOTE_CONTRADICTORY, 'prefix changed', positions
            start = prefix[3].count(b'\n')
        path = self.seat.home / 'sessions' / f"{self.launch['pid']}.json"
        try:
            rows = evidence.decode_record(data['record'])
            positions = evidence.triple_positions(rows, data['session'], self.launch, start=start)
            try:
                raw, _ = read_bytes(path, 16 * 1024)
                native = json.loads(raw, object_pairs_hook=evidence._unique)
                if not isinstance(native, dict):
                    return None, None, REMOTE_UNREADABLE, 'native pointer unreadable', dict(
                        positions, trace=self._trace(rows, data, start, None))
            except FileNotFoundError:
                native = None
            except (OSError, ValueError, RecursionError):
                return None, None, REMOTE_UNREADABLE, 'native pointer unreadable', dict(
                    positions, trace=self._trace(rows, data, start, None))
            fields = {key: native.get(key) for key in ('sessionId', 'bridgeSessionId', 'pid')} if native is not None else None
            named = fields if fields is not None and fields['bridgeSessionId'] is not None else None
            positions = dict(positions, trace=self._trace(rows, data, start, named))
            if fields is not None and (fields['sessionId'] != data['session'] or type(fields['pid']) is not int
                                       or fields['pid'] != self.launch['pid']):
                return None, None, REMOTE_CONTRADICTORY, 'native pointer mismatched', positions
            if fields is not None and fields['bridgeSessionId'] is not None:
                positions = dict(evidence.triple_positions(rows, data['session'], self.launch,
                                                           fields['bridgeSessionId'], start=start),
                                 trace=positions['trace'])
                event = (evidence.resumed_connection(rows, data['session'], self.launch, fields, start)
                         if start else evidence.bridge_connection(rows, data['session'], self.launch, fields))
                if event:
                    self.require_launch()
                    return fields, event, None, 'connected', positions
                return None, None, REMOTE_CONTRADICTORY, 'no proved connection', positions
            if any(row.get('type') == 'bridge-session' or row.get('subtype') == 'bridge_status' for row in rows[start:]):
                return None, None, REMOTE_CONTRADICTORY, 'bridge rows without native pointer', positions
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            return None, None, REMOTE_UNREADABLE, 'record unreadable', positions
        return None, None, REMOTE_DISCONNECTED, 'disconnected', positions

    def _trace(self, rows, data, start, remote):
        """The remote observation's structure-only trace (evidence.remote_trace), kept with its branch; a trace that
        cannot be made says so and changes nothing of the verdict."""
        try:
            return evidence.remote_trace(rows, data['session'], self.launch, remote, start)
        except Exception:
            return dict(verdict='unreadable')

    def wrapped_input(self, ticket):
        (self.seat.ship.workspace / '.qualification-foreground').touch(exist_ok=False)
        self.press_input(ticket)
        proof = self.wait(ticket, lambda: self.record_capture('wrapped-paste'))
        if proof is None:
            raise Stop(WRAPPED_UNCONFIRMED)
        yield proof
        if self.model_selection is not None:
            if proof := self.wait(ticket, lambda: self.record_capture('model', selection=self.model_selection)):
                yield proof
        raw = self.prefix[3]
        prefix = dict(length=len(raw), sha256=hashlib.sha256(raw).hexdigest(), version=self.baseline.version)
        if proof := self.record_capture('mixed-resume', prefix=prefix):
            yield proof

    def screen_controls(self, ticket):
        """The unpaid screen step: the current effort and model re-selected by their local commands, through the one
        door and with no paid turn, and the pool's allowance read as status reads it."""
        if not self.wait(ticket, lambda: self.ready('candidate ready')):
            raise Stop(CANDIDATE_COMPOSER_UNPROVED)
        effort, model = self.current_controls()
        if effort is not None and self.local_command(ticket, f'/effort {effort}'):
            if proof := self.wait(ticket, lambda: self.record_capture('effort', selection=effort)):
                yield proof
        if model is not None and self.local_command(ticket, f'/model {model}'):
            self.model_selection = model
        if found := self.wait(ticket, self.status_line):
            yield found
        if proof := self.allowance():
            yield proof

    def status_line(self):
        """The footer callback the throwaway's wrapper kept, with an idle frame drawn after it; a renderer that
        failed holds the case by name."""
        from .claude_qualification_hook import STATUSLINE_RECORD
        try:
            raw, _ = read_bytes(self.seat.ship.workspace / STATUSLINE_RECORD, 128 * 1024)
            callback = json.loads(raw)
        except (OSError, ValueError, PastBound):
            return None
        if not isinstance(callback, dict):
            return None
        if callback.get('renderer_status') not in (0, None):
            return CaseHold('status-line', STATUSLINE_FAILED)
        frame = self.ready('idle footer')
        if not frame:
            return None
        return self.capture('status-line', {'launch': self.launch, 'callback': callback, 'frame': frame})

    def current_controls(self):
        """(effort, model) as the record names them now: the latest native answer's model id and effort, the effort
        else as the idle footer shows it. None for one the seat cannot read."""
        effort = model = None
        if found := self.record():
            for row in evidence.decode_record(found[1]['record']):
                message = row.get('message')
                if row.get('type') == 'assistant' and isinstance(message, dict) and not row.get('isSidechain'):
                    if isinstance(message.get('model'), str) and message['model'] not in ('', '<synthetic>'):
                        model = message['model']
                    if isinstance(row.get('effort'), str) and row['effort']:
                        effort = row['effort']
        if effort is None and (seen := self.inspect()) is not None:
            shown = seen[0].shows.get('effort')
            effort = shown if isinstance(shown, str) and shown else None
        return effort, model

    def local_command(self, ticket, text):
        """Type one local command through the door once the composer is ready; never a paid input."""
        if not self.wait(ticket, lambda: self.ready('idle before input')):
            return False
        delivery = self.door.deliver(text, confirm=False)
        return delivery.result in ('typed', 'delivered')

    def allowance(self):
        """The private seat's pool's allowance from its origin's ledger, the reading status shows for that pool."""
        if self.origin is None:
            return None
        from .. import watch
        pool = self.seat.spec.pools[0]
        try:
            found = watch.headline_readings(self.origin, pools={pool})
        except Exception:
            return None
        readings = []
        for item in found:
            reading = item.get('reading')
            if item.get('pool') != pool or reading is None:
                continue
            readings.append(dict(window=reading.window, used=reading.used, resets_at=reading.resets_at,
                                 complete=item.get('complete'), current=item.get('current')))
        if not readings:
            return None
        return self.capture('allowance', {'launch': self.launch, 'pool': pool, 'readings': readings})

    def working_tool(self):
        inspected = self.inspect()
        record = self.record()
        if inspected is None or inspected[0].working is not True or record is None:
            return None
        _, data = self.wrapped_record(record)
        rows = evidence.decode_record(data['record'])
        for row in reversed(evidence.wrapped_chain(rows, data, self.launch)):
            if row.get('type') == 'assistant':
                blocks = row.get('message', {}).get('content', [])
                if isinstance(blocks, list) and any(
                        isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('name') == 'Bash'
                        and block.get('input', {}).get('command') == FOREGROUND for block in blocks):
                    return inspected[1]
        return None

    def queue_input(self, ticket):
        """The queue stage. Each of its waits is kept by name in self.queue_waits (shapes 'queue_waits'): proved,
        expired, stopped (a raise inside it), or unreached (the stage ended before it, or its condition was not met).
        The waits, their predicates, bounds and order, and what each one decides, are the stage's own."""
        self.queue_waits = {name: dict(UNREACHED) for name in QUEUE_WAITS}
        kept = self.queue_waits
        if self.stage_wait(ticket, 'working tool', self.working_tool, kept=kept) is None:
            raise Stop('working tool unconfirmed')
        # While the foreground Bash holds the turn, the first ship message completes the armed watch. Its enqueue
        # comes before the queue input, since a watch completion is absorbed only with the queue empty.
        self.ship_message('first')
        self.stage_wait(ticket, 'first enqueue', lambda: self.watch_progress()[1] >= 1, kept=kept)
        try:
            self.press_input(ticket)
            if joined := self.stage_wait(ticket, 'working queue', lambda: self.queue_frame(), kept=kept):
                yield joined
        finally:
            # Local release only. The foreground tool has its own bounded timeout.
            (self.seat.ship.workspace / '.qualification-release').touch(exist_ok=False)
        if proof := self.stage_wait(ticket, 'root turn', lambda: self.record_capture('root-turn'), kept=kept):
            yield proof
        if proof := self.record_capture('queue-settlement'):
            yield proof
        if self.composer_frames.keys() == evidence.COMPOSER_FRAMES:
            if proof := self.capture('composer', {'launch': self.launch, 'frames': dict(self.composer_frames)}):
                yield proof
        if proof := self.stage_wait(ticket, 'busy watch', lambda: self.record_capture('busy-watch'), kept=kept):
            yield proof
        # The queue input requests a re-arm; the second message wakes its one callback turn, which re-arms
        # it again (own-watch, proved once the manual compaction restores it).
        if self.stage_wait(ticket, 're-arm', lambda: self.watch_progress()[0] >= 2, kept=kept):
            self.ship_message('second')
            self.stage_wait(ticket, 'callback',
                            lambda: self.watch_progress()[0] >= 3 and self.watch_progress()[2] >= 1, kept=kept)

    def queue_frame(self):
        if found := self.inspect():
            proof = self.record_capture('working-queue', frame=found[1])
            _judged(self, 'working queue', found[0], found[1], proof is not None)
            return proof
        return None

    def task_input(self, ticket):
        if ticket.children != 1:
            raise Stop('input or child budget exhausted')
        if self.wait(ticket, self.ready) is None:
            raise Stop('working tool unconfirmed')
        search = self.seat.ship.workspace / TASK_SEARCH_MARK
        counted = self.seat.ship.workspace / TASK_SEARCH_COUNTED_MARK
        if self.candidate.version in evidence.TASK_SEARCH_VERSIONS:
            search.touch(exist_ok=False)  # the hook admits the measured TaskStop search for this release alone
        elif self.candidate.version in evidence.TASK_SEARCH_COUNTED_VERSIONS:
            counted.touch(exist_ok=False)  # the measured counted search, for these releases alone
        (self.seat.ship.workspace / '.qualification-task').touch(exist_ok=False)
        try:
            self.press_input(ticket)
            if proof := self.record_capture('bash-timed'):
                yield proof
            if proof := self.wait(ticket, lambda: self.record_capture('background-stop')):
                yield proof
            if proof := self.wait(ticket, self.child_capture):
                yield proof
        finally:
            (self.seat.ship.workspace / '.qualification-task').unlink(missing_ok=True)
            search.unlink(missing_ok=True)
            counted.unlink(missing_ok=True)

    def child_seen(self, record):
        """What child_paths sees beside this root record, in fixed words: kept for the record shapes, so that a held
        check tells a child that never wrote from a record it could not read. No path or name is kept."""
        seen = getattr(self, 'child_reading', None) or {'polls': 0, 'state': None, 'count': None, 'most': 0}
        record = Path(record)
        try:
            if record.suffix != '.jsonl':
                state, count = 'not a native root', None
            else:
                paths = child_paths(record)
                folder = record.with_suffix('') / 'subagents'
                state, count = (('observed', len(paths)) if paths
                                else ('empty', 0) if folder.is_dir() and not folder.is_symlink() else ('absent', 0))
        except OSError:
            paths, state, count = [], 'unreadable', None
        self.child_reading = {'polls': seen['polls'] + 1, 'state': state, 'count': count,
                              'most': max(seen['most'], count or 0)}
        return paths if state == 'observed' else []

    def child_capture(self):
        self.inspect()
        found = self.record()
        if not found:
            seen = getattr(self, 'child_reading', None) or {'polls': 0, 'state': None, 'count': None, 'most': 0}
            self.child_reading = {**seen, 'polls': seen['polls'] + 1, 'state': 'record unavailable', 'count': None}
        if found:
            paths = self.child_seen(found[0][0])
            if len(paths) == 1:
                try:
                    raw, _ = read_bytes(paths[0], RECORD_BYTES)
                except (FileNotFoundError, PastBound):
                    return None
                return self.capture('child', found[1] | {'child': {'name': paths[0].name, 'record': raw.decode()}})
        return None

    def compact(self, ticket):
        if self.wait(ticket, self.ready) is None:
            raise Stop('working tool unconfirmed')
        self.press_input(ticket)
        if proof := self.wait(ticket, lambda: self.record_capture('manual-compact')):
            yield proof
        if proof := self.wait(ticket, lambda: self.record_capture('own-watch')):
            yield proof
        for name in ('reactive-compact', 'terminal-overload', 'usage-refusal'):
            if proof := self.record_capture(name):
                yield proof

    def ship_message(self, which):
        """One ship message to the throwaway seat, which its armed inbox watch reads. A post, never a typed input."""
        from .. import post
        message = post.Store(self.seat.ship.runtime).new(
            'order', 'release-qualification', self.seat.name,
            f'Synthetic qualification message, the {which}. No action is needed.', subject='Qualification watch probe')
        self.probes = (*self.probes, message.id)

    def settle_probes(self):
        """Report on exactly the probes this check posted, and on nothing else. They exist for the queue and compact
        stages' watch cases, which have been judged by the restart stage; left open, a real restart would index them as
        its opening, an input no ticket reserves. Reported, the same-version restart is a bare resume, as a pin
        rollout's restart is (program_rollout.restarting carries nothing)."""
        if not self.probes:
            return
        from .. import post
        store = post.Store(self.seat.ship.runtime)
        for probe in self.probes:
            if probe in self.settled:
                continue
            store.new('report', self.seat.name, 'release-qualification',
                      'Synthetic qualification probe, settled before the same-version restart.', re=probe)
            self.settled = (*self.settled, probe)

    def require_no_opening(self):
        """The same-version restart's preview, as PrivateSeat.resume's: its resume would carry no opening."""
        record = self.seat.record()
        target = self.seat.harness.session_id(record) if record is not None else None
        if not target or self.seat.first_message(resume_id=target)[0] is not None:
            raise Stop(qualification.UNRESERVED_OPENING)

    def watch_progress(self):
        """The driver's pacing counts, (0, 0, 0) when the record cannot be read, exactly as before. The reading
        itself is kept for the wait that made it (stage_wait): the counts of a successful read, or the fixed word of
        an unavailable one, never the fallback zeros."""
        self.last_progress = None
        self.last_progress = reading = self.watch_reading()
        return reading if isinstance(reading, tuple) else (0, 0, 0)

    def watch_reading(self):
        """The watch counts of the current record read, or 'record unavailable' or 'record unreadable'."""
        found = self.record()
        if found is None:
            return WATCH_UNAVAILABLE
        try:
            return tuple(evidence.watch_progress(found[1]['record'], self.launch, found[1]['session']))
        except (ValueError, RecursionError):
            return WATCH_UNREADABLE

    def restart(self, ticket):
        """A background Bash acknowledged at its start, its turn closed while it runs, then the candidate stopped and
        resumed on the same version: bash-restart. Each wait is bounded and named on its own (self.waits): the
        composer before the input, the input's submission, the exact job's acknowledgement and its turn's close, which
        alone admit the restart, then a shorter checkpoint wait that stops nothing, since bash-restart judges the
        checkpoint and holds for its absence. On the grouped release (2.1.358) that wait is skipped and kept as
        skipped: the release writes its cost row only when it stops, and the check before the restart admits the
        close as the record's last row instead (unread_turn)."""
        # Before this stage types anything: its probes settled, and its restart's preview carries no opening.
        self.settle_probes()
        self.require_no_opening()
        grouped = getattr(self.candidate, 'version', None) == forms.GROUPED_VERSION
        if grouped:
            tmux = self.seat.tmux
            if (not isinstance(tmux, _ProbeTmux) or tmux is not self.host.baseline.tmux
                    or tmux.probe is not None or self.door.tmux is not tmux):
                raise Stop(qualification.GROUPED_UNPROVED)
            self.probe = tmux.probe = _RestartProbe(self.launch['pane'], ticket.reservation)
            self.unread_inventory = self.delivery_inventory()
        composer = time.monotonic()  # the composer wait's own deadline also bounds the check before input
        initial = self.stage_wait(ticket, 'composer', lambda: self.ready('restart composer'))
        if initial is None:
            raise Stop(RESTART_COMPOSER_UNPROVED)
        if grouped:
            found = self.unread_settled(ticket, UNREAD_BEFORE_INPUT, composer + TAKE_SECONDS)
            self.unread_initial, self.restart_submission = found[0], None
        (self.seat.ship.workspace / '.qualification-restart').touch(exist_ok=False)
        began, self.input_outcome = time.monotonic(), None
        try:
            self.press_input(ticket)  # its own stops: 'exact submission unconfirmed' and the guard's
        finally:
            # This input's outcome alone (submitted_now): None while its transport never began.
            outcome = self.input_outcome if self.input_outcome is not None else qualification.INPUT_NOT_SUBMITTED
            self.waits['submission'] = dict(outcome=outcome, polls=1, read=(), rows={},
                                            elapsed_ms=round((time.monotonic() - began) * 1000))
        for step, reason in (('acknowledgement', RESTART_UNACKNOWLEDGED), ('close', RESTART_UNCLOSED)):
            if not self.stage_wait(ticket, step, lambda step=step: self.restart_reached(step)):
                raise Stop(reason)
        self.restart_checkpoint(ticket, grouped)
        before = dict(self.launch)
        if grouped:
            ready = time.monotonic()  # the readiness wait's own deadline also bounds the check before the restart
            closed = self.wait(ticket, lambda: self.ready('restart composer'))
            found = self.unread_settled(ticket, UNREAD_BEFORE_RESTART, ready + TAKE_SECONDS, closed=closed,
                                        initial=self.unread_initial, before=before)
            checkpoint = found[0]
        else:
            found = self.record()
        if found is not None and self.remote_prefix and self.same_prefix(found[0], self.remote_prefix):
            self.remote_prefix = found[0]
        else:
            self.remote_history = None
        try:
            # Its session, and the size it holds, outlive the restart; an opening planned after the preview stops it.
            with qualification.held_session(self.seat), qualification.no_opening(self.seat):
                if grouped:
                    self.observe_exit(checkpoint, before)
                self.seat.restart(strict=(forms.PROGRAM, self.candidate.sha256))
            if grouped and self.restart_exit is None:
                raise Stop(qualification.GROUPED_UNPROVED)   # the old launch's exit was never observed
        except (OSError, ValueError, TmuxError, Exception) as error:
            if isinstance(error, Stop):
                raise
            raise qualification.LaunchFailed(qualification.CAUSE_RESTART, error) from None
        self.started(self.seat, self.candidate, resumed=True)
        # started has verified the saved launch, executable, pane and process. Keep that identity
        # independently of whether the later stop sequence can prove bash-restart.
        if grouped:
            self.restart_binding = (before, dict(self.launch), evidence.exit_boundary(self.restart_exit[3]))
        elif self.remote_history is not None:
            self.restart_binding = (before, dict(self.launch), evidence.record_boundary(self.remote_prefix[3]))
        if self.wait(ticket, lambda: self.ready('candidate ready')) is None:
            raise Stop(CANDIDATE_COMPOSER_UNPROVED)
        if grouped:
            if self.seat.planned_launch != (before['resume'], None):
                raise Stop(qualification.UNRESERVED_OPENING)
            extra = self.restart_extra(before) | dict(submission=self.restart_submission,
                                                        restart_prefix=evidence.exit_boundary(self.restart_exit[3]))
            proof = self.wait(ticket, lambda: self.unread_capture(self.restart_exit, initial, closed, extra))
            if proof is None:
                raise Stop(qualification.GROUPED_UNPROVED)
            self.probe.capture = proof.observation.evidence
            yield proof
        elif proof := self.wait(ticket, lambda: self.record_capture('bash-restart', **self.restart_extra(before))):
            yield proof

    def delivery_inventory(self):
        """Complete private history, including terminal journals. An intervening
        delivery that was settled or abandoned during shutdown still changes it."""
        from .. import pending, post

        runtime, name = self.seat.ship.runtime, self.seat.name
        store, attempts = post.Store(runtime), post.Attempts(runtime)
        with post.reading_pass(store=store, attempts=attempts, fresh=True):
            messages = tuple(m.id for m in store.all() if m.to == name)
            deliveries = tuple(d for d in attempts.all() if d.seat == name)
            journals = pending.active(self.seat, include_terminal=True)
            # The only earlier posts to this fresh private seat were our own watch
            # probes. No journaled delivery is part of those probes. Even a terminal
            # journal after teardown would be evidence of intervening transport.
            if (not attempts.inventory_complete() or not store.inventory_complete()
                    or self.probes != self.settled or set(messages) != set(self.settled)
                    or any(d.message not in messages or d.result not in ('watch', 'replied') for d in deliveries)
                    or journals or attempts.undelivered(store, name)):
                raise Stop(qualification.GROUPED_UNPROVED)
            return messages, deliveries

    def unread_clear(self):
        if self.unread_cleared() is not None:
            raise Stop(qualification.GROUPED_UNPROVED)

    def unread_cleared(self, *, launch=True):
        """unread_clear's first failed condition in a fixed word, or None. A changed launch stops at once, as ever;
        without LAUNCH the caller has just checked it itself."""
        if launch:
            self.require_launch()
        if (self.seat.tmux is not self.host.baseline.tmux or self.seat.tmux.probe is not self.probe
                or self.door.tmux is not self.seat.tmux or self.probe.failed):
            return 'transport'
        try:
            inventory = self.delivery_inventory()
        except Stop:
            return 'inventory'
        return None if inventory == self.unread_inventory else 'inventory'

    def unread_settled(self, ticket, name, deadline, *, closed=True, initial=None, before=None):
        """One grouped check of the unread state, before the input or (with INITIAL and BEFORE) before the restart, as
        the named wait NAME in restart_waits with its first failed condition and its final one, fixed words
        (shapes.UNREAD_WORDS). Every observation checks the opening (before the restart), the launch, the transport,
        the inventory, the record, its prefix and every predicate, then reads the record again; a re-observation also
        proves the readiness again, which the wait before the first proved, and before the input the opening again,
        which the stage checked before its composer wait. That second read alone may differ, and
        only as a strict append to the same file: then the check observes again, under DEADLINE, the deadline of the
        wait before it, never reset, and each observation must extend the last read. A re-observation neither begins
        nor settles at or after DEADLINE, whatever the shared wait does after its last sleep. Anything else stops at
        once: a hold, a drift, an unreadable record or state, any changed identity or doubt, each naming its own
        word, so that no earlier 'growing' stands for it. Returns the settled reading; nothing is typed."""
        words, last = dict(first=None, final=None), []

        def note(word):  # the first failed condition stays; the latest word is the final one
            if word != 'settled' and words['first'] is None:
                words['first'] = word
            words['final'] = word

        def stop(word):
            note(word)
            raise Stop(qualification.GROUPED_UNPROVED)

        def extends(old, new):
            (path, inode, session, raw), data = old
            (new_path, new_inode, new_session, new_raw), new_data = new
            return ((path, inode, session) == (new_path, new_inode, new_session) and new_raw.startswith(raw)
                    and data['launch'] == new_data['launch'] and data['session'] == new_data['session'])

        def step(word, call):  # any failure of this step, a stop or an error, names its own word and is raised
            try:
                return call()
            except BaseException:
                note(word)
                raise

        def late():  # a re-observation neither begins nor settles at or after the deadline
            return bool(last) and time.monotonic() >= deadline

        def observe():
            if late():
                return None
            # The restart's preview: before the restart on every observation, first, as ever; before the input on each
            # re-observation, since the stage checked it once before its composer wait.
            if before is not None or last:
                step('opening', self.require_no_opening)
            if not closed:
                stop('readiness')
            # The wait before this check proved the readiness; each re-observation proves it again.
            if last and step('readiness', lambda: self.ready('restart composer')) is None:
                stop('readiness')
            step('launch', self.require_launch)
            if (cleared := step('inventory', lambda: self.unread_cleared(launch=False))) is not None:
                stop(cleared)
            if (found := step('record', self.record)) is None:
                stop('record')
            if last and not extends(last[0], found):
                stop('drift')
            if initial is not None and not self.same_prefix(found[0], initial):
                stop('prefix')
            if (word := step('unreadable', lambda: self.unread_state(found))) is not None:
                stop(word)
            if before is not None and not step('unreadable', lambda: self.unread_turn(found, before)):
                stop('turn')
            if (again := step('record', self.record)) == found:
                if late():
                    return None
                note('settled')
                return found
            if again is None:
                stop('record')
            if not extends(found, again):
                stop('drift')
            note('growing')  # a strict append to the same file since this observation: observe again
            last[:] = [again]
            return None

        found = None
        try:
            found = self.stage_wait(ticket, name, observe, deadline=deadline)
        finally:
            if name in self.waits:
                self.waits[name].update(words)
        if found is None:
            raise Stop(qualification.GROUPED_UNPROVED)
        return found

    def require_submitted(self, *, exited=False):
        if (self.probe.failed or self.probe.authorized or not self.probe.enter
                or self.seat.tmux is not self.host.baseline.tmux or self.seat.tmux.probe is not self.probe
                or self.door.tmux is not self.seat.tmux
                or self.probe.events != ['loaded', 'pasted', 'submitted'] + (['exited'] if exited else [])):
            raise Stop(qualification.GROUPED_UNPROVED)

    def unread_exited(self, descriptor, opened):
        # The launch has been retired. Never ask Seat.record to discover a new
        # join here. Reopen the exact joined name while the home still exists.
        from .. import launch_teardown, trusted_files

        self.require_submitted()
        launch = self.launch
        path = self.unread_final[0]
        try:
            raw, _ = read_bytes(self.seat.trusted / trusted_files.ENDED_LAUNCH, launch_teardown.BOUND)
            end_record = json.loads(raw, object_pairs_hook=evidence._unique)
            ended = launch_teardown.ended_identity(raw, datetime.fromisoformat(launch['at']),
                                                   launch_teardown.STRENGTHENED)
            if (ended != (launch['pid'], launch['start']) or process_alive(*ended)
                    or self.seat.launched() is not None or not path.is_relative_to(self.seat.home)
                    or self.delivery_inventory() != self.unread_inventory
                    or joined_record(self.seat, path) != self.unread_final):
                raise Stop(qualification.GROUPED_UNPROVED)
            held = os.fstat(descriptor)
            if (held.st_nlink != 1 or held.st_ctime_ns != opened.st_ctime_ns
                    or held.st_mtime_ns != opened.st_mtime_ns or held.st_size != opened.st_size):
                raise Stop(qualification.GROUPED_UNPROVED)
        except (OSError, ValueError, ShipError):
            raise Stop(qualification.GROUPED_UNPROVED) from None
        self.probe.ended = end_record
        self.probe.events.append('exited')

    def unread_retired(self):
        self.require_submitted(exited=True)
        try:
            self.seat.home.lstat()
        except FileNotFoundError:
            pass
        else:
            raise Stop(qualification.GROUPED_UNPROVED)
        if (process_alive(self.launch['pid'], self.launch['start'])
                or self.delivery_inventory() != self.unread_inventory):
            raise Stop(qualification.GROUPED_UNPROVED)
        self.probe.events.append('retired')

    def probe_binding(self):
        # A private reading of this candidate, never installed or written to the seat.
        from . import claude_eligibility as eligibility

        gates = set(eligibility.GATES) - set(forms.EXCLUSIONS) - set(forms.ADVISORY) - set(eligibility.HELD_GATES)
        return eligibility.Binding(self.candidate.version, self.candidate.sha256, gates - {'bash-restart'})

    def unread_empty(self, found):
        """Only input and turn boundaries. Unknown earlier tools stay unknown."""
        return self.unread_state(found) is None and found == self.record()

    def unread_state(self, found):
        """unread_empty's first failed predicate on FOUND in a fixed word, or None: the same predicates, in order."""
        from . import claude

        state, _ = claude.read_bound(found[0][0], self.probe_binding())
        for word, failed in (
                ('queued', state.queued != ()), ('queue_error', state.queue_error is not None),
                ('turn_open', state.turn_open is not False), ('failure', bool(state.failure)),
                ('limit', bool(state.ended_at_limit)), ('error_hold', bool(getattr(state, 'error_hold', None))),
                ('input_hold', bool(getattr(state, 'input_hold', None))),
                ('unrecorded_hold', bool(getattr(state, 'unrecorded_hold', None)))):
            if failed:
                return word
        return None

    def observe_exit(self, checkpoint, before):
        """Chain one observation of the old launch's exit onto the seat's opening guard, for this grouped restart only.
        The strict restart calls the guard after the old launch is down and before the new window opens (seat._up),
        so the read sees what the stopping program wrote and nothing the resumed one did. The guard still refuses any
        opening first, on every call; the exit is observed once."""
        refuse = self.seat.opening_guard

        def guard(opening):
            refuse(opening)
            if self.restart_exit is None:
                self.restart_exit = self.exit_observation(checkpoint, before)
        self.seat.opening_guard = guard

    def exit_observation(self, checkpoint, before):
        """The record as the old launch left it: the exact old path, identity and session read whole and stable, the
        pre-stop read as its prefix, qd's format 2 end record naming that launch, that process gone and no new launch
        yet, and after the close exactly the exit block as 2.1.358 writes it (evidence.exit_block: the linked last
        prompt, one route row, the cost checkpoint, then the probe's killed notice enqueued and dequeued). Kept in
        restart_waits as 'exit' by the shapes of the rows after the close; anything else stops."""
        from .. import launch_teardown, trusted_files

        began, tail, outcome = time.monotonic(), [], 'stopped'
        try:
            path, inode, session, raw = checkpoint
            try:
                reading = joined_record(self.seat, path)
                ended_raw, _ = read_bytes(self.seat.trusted / trusted_files.ENDED_LAUNCH, launch_teardown.BOUND)
                ended = launch_teardown.ended_identity(ended_raw, datetime.fromisoformat(before['at']),
                                                       launch_teardown.STRENGTHENED)
            except (OSError, ValueError, ShipError):
                raise Stop(qualification.GROUPED_UNPROVED) from None
            if (reading is None or not self.same_prefix(reading, checkpoint) or len(reading[3]) == len(raw)
                    or ended != (before['pid'], before['start']) or process_alive(before['pid'], before['start'])
                    or self.seat.launched() is not None):
                raise Stop(qualification.GROUPED_UNPROVED)
            try:
                tail = evidence.decode_record(reading[3][len(raw):].decode())
                closed = evidence.decode_record(raw.decode())
            except (ValueError, UnicodeError, RecursionError):
                raise Stop(qualification.GROUPED_UNPROVED) from None
            if not evidence.exit_block(closed, tail, session, before):
                raise Stop(qualification.GROUPED_UNPROVED)
            outcome = 'proved'
            return reading
        finally:
            first = len(evidence.decode_record(checkpoint[3].decode())) if tail else 0
            self.waits['exit'] = dict(outcome=outcome, polls=1, elapsed_ms=round((time.monotonic() - began) * 1000),
                                      read=tuple(range(first, first + len(tail))),
                                      rows={first + n: row for n, row in enumerate(tail) if isinstance(row, dict)})

    def restart_checkpoint(self, ticket, grouped):
        """The checkpoint wait after the close, which stops nothing: run and kept on every release but the grouped
        one, where it is kept as skipped without a read, since that release writes its cost row only at the stop."""
        if grouped:
            self.waits['checkpoint'] = dict(SKIPPED)
            return
        self.stage_wait(ticket, 'checkpoint', lambda: self.restart_reached('checkpoint'),
                        deadline=time.monotonic() + RESTART_CHECKPOINT_SECONDS)

    def unread_turn(self, found, before):
        """The probe's turn before the restart: its exact acknowledged job, its close in this launch and its reserved
        input. On the grouped release (2.1.358) the close must be the record's last row, since that release writes its
        cost row only when it stops; on every other release a cost checkpoint must end the record after the close."""
        session = found[0][2]
        rows = evidence.decode_record(found[1]['record'])
        job = evidence._restart_acknowledged(rows, before, session)
        end = evidence._restart_close(rows, job[3], before, session) if job else None
        if end is None:
            return False
        if forms.grouped_case('bash-restart', getattr(self.candidate, 'version', None)):
            settled = end == len(rows) - 1
        else:
            settled = end + 2 < len(rows) and evidence.cost_checkpoint(rows[-1])
        data = found[1] | dict(before=before, submission=self.restart_submission)
        return settled and evidence._restart_input(rows, data, job, end)

    def unread_capture(self, checkpoint, initial, closed, extra):
        from .. import idle
        from . import claude

        self.unread_clear()
        found = self.record()
        frame = self.ready('candidate ready')
        if found is None or frame is None:
            return None
        snapshot, data = found
        if (not self.same_prefix(snapshot, checkpoint) or self.door.submit_key is not None
                or self.seat.planned_launch != (snapshot[2], None)):
            raise Stop(qualification.GROUPED_UNPROVED)
        rows = evidence.decode_record(data['record'])
        stop = claude.unread_stop(list(enumerate(rows, 1)), snapshot[2], len(rows))
        if stop is None:
            return None
        binding = self.probe_binding()
        state, _ = claude.read_bound(snapshot[0], binding)
        inputs = claude.inputs(snapshot[0], binding)
        hold = idle.check(state)
        enqueues = [k[0] for k in stop.kills] + [stop.aggregate]
        if (state.queue_error != forms.GROUPED_HOLD or state.pending_tools is not None
                or state.turn_open is not False or state.failure or state.ended_at_limit
                or hold is None or hold.dimension != 'queue-unknown'
                or inputs.grouped or inputs.grouped_unsettled or inputs.restart
                or forms.GROUPED_HOLD not in inputs.queue_holds
                or not inputs.skip_counts['queue-operation', 'task notification queue unresolved']
                or state.queued != tuple(rows[n - 1]['content'] for n in enqueues)
                or getattr(state, 'input_hold', None) or getattr(state, 'unrecorded_hold', None)
                or self.record() != found):
            raise Stop(qualification.GROUPED_UNPROVED)
        reading = dict(cause=state.queue_error, idle=hold.dimension, tools='unknown',
                       delivery='none', input=self.input_outcome, queue=enqueues)
        fields = data | extra | dict(frames=dict(initial=initial, closed=closed, resumed=frame), reading=reading)
        proof = self.capture('bash-restart', fields)
        if proof is not None:
            self.unread_final = snapshot
        return proof

    def restart_extra(self, before):
        """bash-restart's own evidence beyond the record: the launch before the restart, and, on a release that
        restarts as a group (GROUPED_RESTART_VERSIONS), qd's teardown record of that launch as the seat holds it (its
        bytes, bounded, or None where there is none): the grouped proof needs its format 2 against BEFORE's identity."""
        from .claude_background import GROUPED_RESTART_VERSIONS, literal
        from .. import launch_teardown, trusted_files

        extra = dict(before=before)
        if self.launch is not None and (literal(self.launch.get('version'), GROUPED_RESTART_VERSIONS)
                                        or self.launch.get('version') == forms.GROUPED_VERSION):
            try:
                with open(self.seat.trusted / trusted_files.ENDED_LAUNCH, 'rb') as stream:
                    raw = stream.read(launch_teardown.BOUND + 1)
                extra['ended'] = raw.decode('utf-8') if len(raw) <= launch_teardown.BOUND else None
            except (OSError, UnicodeDecodeError):
                extra['ended'] = None
        return extra

    def stage_wait(self, ticket, name, observe, *, deadline=None, kept=None):
        """One named wait of a stage, as wait() runs it, kept with its outcome, its polls, its time, the record rows
        its last reading looked at and the watch counts it last read: which wait expired, never a shared reason. KEPT
        is the stage's own record of its waits: the restart stage's (self.waits) unless another is given."""
        polls, began, result, outcome = 0, time.monotonic(), None, 'stopped'  # a raise inside the wait: 'stopped'
        self.restart_read = ((), None)
        self.last_progress = None

        def counted():
            nonlocal polls
            polls += 1
            self.last_progress = None  # each poll keeps only its own reading
            return observe()

        try:
            result = self.wait(ticket, counted, deadline=deadline)
            outcome = 'proved' if result else 'expired'
        finally:
            read, rows = self.restart_read
            item = dict(outcome=outcome, polls=polls, elapsed_ms=round((time.monotonic() - began) * 1000),
                        read=tuple(read), rows={index: rows[index] for index in read} if rows else {})
            if isinstance(self.last_progress, tuple):
                item['progress'] = dict(zip(WATCH_COUNTS, self.last_progress))
            elif self.last_progress in (WATCH_UNAVAILABLE, WATCH_UNREADABLE):
                item['progress'] = self.last_progress
            (self.waits if kept is None else kept)[name] = item
        return result

    def restart_reached(self, step):
        """Whether the restart probe's record has reached this step of evidence.RESTART_WAITS, by the reading that
        bash-restart itself makes of the job, its close and the checkpoint."""
        found = self.record()
        if found is None:
            return False
        try:
            rows = evidence.decode_record(found[1]['record'])
            reached, read = evidence.restart_progress(rows, self.launch, found[1]['session'])
        except (ValueError, RecursionError):
            return False
        self.restart_read = (read, rows)
        order = evidence.RESTART_WAITS
        return reached is not None and order.index(reached) >= order.index(step)

    def close_unread(self):
        """Hold the joined descriptor across teardown. Even an append between
        the last screen and retirement is visible after the home is removed."""
        self.require_submitted()
        self.unread_clear()
        path, identity, session, raw = self.unread_final
        fd, info = open_record(path)
        try:
            found = self.record()
            if (not found or found[0] != self.unread_final or self.door.submit_key is not None
                    or self.seat.planned_launch != (session, None) or identity != (info.st_dev, info.st_ino)
                    or self.ready('candidate ready') is None or self.record() != found):
                raise Stop(qualification.GROUPED_UNPROVED)
            tmux = self.seat.tmux
            if tmux.after_down is not None:
                raise Stop(qualification.GROUPED_UNPROVED)
            tmux.after_down = lambda: self.unread_exited(fd, info)
            try:
                self.close()
            finally:
                tmux.after_down = None
            final = os.fstat(fd)
            if (not tmux._closed or self.seat.tmux is not tmux or tmux.probe is not self.probe
                    or self.probe.failed or self.probe.authorized or self.door.submit_key is not None
                    or self.probe.events != ['loaded', 'pasted', 'submitted', 'exited', 'retired']
                    or final.st_mtime_ns != info.st_mtime_ns or final.st_size != len(raw)
                    or read_from(fd, final, path, RECORD_BYTES) != raw):
                raise Stop(qualification.GROUPED_UNPROVED)
            self.probe.events.append('closed')
            return evidence.record_boundary(raw)
        finally:
            os.close(fd)

    def closed(self, ticket):
        grouped = getattr(getattr(self, 'candidate', None), 'version', None) == forms.GROUPED_VERSION
        if grouped:
            if self.unread_final is None or ticket.step != forms.Step.CLOSE:
                raise Stop(qualification.GROUPED_UNPROVED)
            record = self.close_unread()
        else:
            self.close()
        launch = self.launch
        # The real teardown is proved as before: the last launch's process ended and the private seat's home gone.
        # With no phone link, remote-cleanup is advisory (forms.ADVISORY); an unproved teardown stops the attempt.
        if launch is None or process_alive(launch['pid'], launch['start']) or self.seat.home.exists():
            raise Stop('private cleanup unconfirmed')
        self.check_operator()
        proof = self.capture('operator-program', {'operator': [self.operator_before, self.operator_after]})
        if grouped:
            if proof is None or not self.restart_binding or self.restart_binding[1] != launch:
                raise Stop(qualification.GROUPED_UNPROVED)
            self.restart_end = forms.canonical(dict(
                binding=self.restart_binding, capture=self.probe.capture, record=record, ended=self.probe.ended,
                pane=self.probe.pane, reservation=self.probe.reservation,
                payload=self.probe.payload, events=self.probe.events, operator=proof.observation.evidence))
        yield proof

    def check_operator(self):
        self.operator_after = self.operator()
        if self.operator_after != self.operator_before:
            raise Stop('operator executable changed')

    def measure_usage(self):
        try:
            self.usage = meter.measure(self.host.baseline.home, self.reservations)
        except Exception:
            self.usage = meter.unmeasured()

    def measure(self, ticket):
        if ticket.step in qualification.COSTS:
            self.reservations.add(ticket.step)
        action = {
            forms.Step.BASELINE_START: self.start,
            forms.Step.BASELINE_INPUT: self.baseline_input,
            forms.Step.CANDIDATE_RESUME: self.resume,
            forms.Step.CANDIDATE_SCREEN: self.screen_controls,
            forms.Step.CANDIDATE_INPUT: self.wrapped_input,
            forms.Step.CANDIDATE_QUEUE: self.queue_input,
            forms.Step.CANDIDATE_TASK: self.task_input,
            forms.Step.CANDIDATE_COMPACT: self.compact,
            forms.Step.CANDIDATE_RESTART: self.restart,
            forms.Step.CLOSE: self.closed,
        }.get(ticket.step)
        if action is not None:
            yield from (proof for proof in action(ticket) if proof is not None)
