"""Collect unattended qualification evidence from one owned disposable Claude seat."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time

from ..door import Door
from ..jail_environment import service_environment
from ..seat import process_alive
from ..tmux import PrivateTmuxPathTooLong, Tmux, TmuxError
from . import claude_admission as forms
from . import claude_qualification_evidence as evidence
from . import claude_qualification_shapes as shapes
from . import claude_release as releases
from .base import program_version
from .claude_qualification import (Capture, CaseHold, MAX_CAPTURE, PRIVATE_PATH_TOO_LONG, PRIVATE_RENEWAL_HELD,
                                   RECORD_SHAPES, REMOTE_CONTRADICTORY, REMOTE_DISCONNECTED, REMOTE_TEARDOWN,
                                   REMOTE_UNREADABLE, Stop, WRAPPED_UNCONFIRMED)
from .claude_qualification import _publish, private_seat
from .claude_qualification_hook import FOREGROUND
from .claude_children import child_paths
from .record_file import PastBound, open_record, read_bytes

TAKE_SECONDS = 25
RECORD_BYTES = MAX_CAPTURE // 2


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


@contextmanager
def open_collector(origin, candidate, executable):
    parent = forms.location(origin.runtime, candidate.sha256)
    scratch = Path(tempfile.mkdtemp(prefix='witness-', dir=parent))
    with ExitStack() as cleanup, ExitStack() as finish:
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
            tmux = Tmux.private(origin.runtime, use_environment=False, environment=service_environment(os.environ))
        except TmuxError as error:
            scratch.rmdir()
            reason = PRIVATE_PATH_TOO_LONG if isinstance(error, PrivateTmuxPathTooLong) else 'launch failed'
            raise Stop(reason) from None

        def close_server():
            if not tmux.close():
                raise Stop('private cleanup unconfirmed')  # a fenced origin's lease still names it
            if private_retained(scratch / 'ship'):
                # A renewal not yet carried, or a seat not proved ended: the scratch and its binding stay, so the
                # fence can still carry it (qd down, settlement or the lease); the attempt never clears it itself.
                raise Stop(PRIVATE_RENEWAL_HELD)
            shutil.rmtree(scratch)
            from .. import pool_fence

            pool_fence.release_nested(scratch / 'ship')

        cleanup.callback(close_server)
        with releases._directory(parent, 0o700) as attempt:
            _publish(attempt, 'socket.json', forms.canonical({'contract': forms.CONTRACT, 'socket': tmux.socket}))
        host = cleanup.enter_context(private_seat(origin, candidate, executable, tmux=tmux, folder=scratch / 'ship',
                                                  geometry=evidence.GEOMETRY))
        pin = origin.program_pins[forms.PROGRAM]
        baseline = forms.Artifact(releases._active_version(pin), pin.sha256)
        collector = Collector(host, finish.close, baseline, forms.Artifact(candidate.version, candidate.sha256),
                              operator_program)
        try:
            yield collector
        finally:
            finish.close()
            if collector.operator_before is not None and collector.operator_after is None:
                collector.check_operator()


class Collector:
    def __init__(self, host, close, baseline, candidate, operator):
        self.host = host
        self.close = close
        self.baseline = baseline
        self.candidate = candidate
        self.operator = operator
        self.seat = self.door = self.launch = self.saved = self.prefix = None
        self.baseline_seen = self.baseline_submission = None
        self.baseline_launch = self.baseline_record = self.resume_record = None
        self.baseline_turn = self.baseline_ready = self.resume_checked = False
        self.wrapped_before = self.wrapped_seen = None
        self.operator_before = self.operator_after = None

    def wait(self, ticket, observe):
        next_guard = time.monotonic()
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
            time.sleep(0.2)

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

    def ready(self):
        found = self.inspect()
        if found is not None:
            screen, frame = found
            if screen.box == '' and screen.working is False and self.door.reading(screen).open:
                return frame
        return None

    def started(self, seat, artifact, resumed):
        self.seat, self.door = seat, Door(seat)
        saved = seat.launched()
        pin = seat.ship.program_pins[forms.PROGRAM]
        if (saved is None or saved.version != artifact.version or pin.sha256 != artifact.sha256
                or saved.harness != forms.PROGRAM or not seat.spec.remote_control
                or (saved.resume is not None) != resumed):
            raise Stop('launch failed')
        brief = seat.ship.runtime / 'brief' / f'{seat.name}.md'
        expected = seat.harness.launch(seat.adapter_spec(), seat.pool, seat.home, brief, saved.resume, None)
        if saved.argv != list(expected.argv) or saved.argv[0] != str(pin.path):
            raise Stop('launch failed')
        self.saved = saved
        self.require_launch()
        self.launch = dict(pane=saved.pane, pid=saved.pid, start=saved.start, at=saved.at, version=saved.version,
                           sha256=artifact.sha256, remote=seat.spec.display, resume=saved.resume)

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

    def diagnostics(self):
        found = self.record()
        return shapes.diagnostics(
            prefix=self.prefix, baseline=self.baseline_record, baseline_launch=self.baseline_launch,
            turn=self.baseline_turn, ready=self.baseline_ready, resume=self.resume_record,
            resume_checked=self.resume_checked, cleanup=found[0] if found else None)


    def capture(self, name, fields):
        case = forms.BY_NAME[name]
        artifact = self.baseline if case.step in forms.BASELINE_STEPS else self.candidate
        raw = forms.canonical(fields)
        if len(raw) > MAX_CAPTURE or not evidence.matches(case, artifact, raw, baseline=self.baseline):
            return None
        return Capture(forms.Observation(name, artifact.version, artifact.sha256, forms.NATIVE, case.form,
                                         hashlib.sha256(raw).hexdigest()), raw)

    def record_capture(self, name, **extra):
        self.inspect()  # explicit stop on a new question before any later action
        if found := self.record():
            if name in evidence.WRAPPED_CASES:
                found = self.wrapped_record(found)
            return self.capture(name, found[1] | extra)
        return None

    def wrapped_record(self, found):
        if not self.same_prefix(found[0], self.wrapped_seen or self.wrapped_before):
            raise Stop(WRAPPED_UNCONFIRMED)
        self.wrapped_seen = found[0]
        raw = self.wrapped_before[3]
        return found[0], found[1] | {'submission': dict(length=len(raw), sha256=hashlib.sha256(raw).hexdigest())}

    def press_input(self, ticket):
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
            if not self.baseline_ready or self.ready_frame() is None:
                raise Stop('baseline composer unproved')
            self.baseline_snapshot(before_submit=True)

            def before_enter(screen, pane):
                ticket.guard()
                self.check_account(screen)
                captured = self.door.captured_pane
                if (not self.owned_pane(pane) or not self.owned_pane(captured) or pane.in_mode
                        or (pane.width, pane.height) != evidence.GEOMETRY
                        or (captured.width, captured.height) != evidence.GEOMETRY
                        or screen.working is not False or screen.queued or screen.starting
                        or not self.door.matches(self.seat.harness.box(payload), screen)):
                    return False
                snapshot = self.baseline_snapshot(before_submit=True)
                raw = snapshot[0][3] if snapshot else b''
                self.baseline_submission = dict(reservation=ticket.reservation, length=len(raw),
                                                sha256=hashlib.sha256(raw).hexdigest(),
                                                at=datetime.fromtimestamp(ticket.clock(), timezone.utc).isoformat())
                return True

            result = ticket.input(lambda: self.door.deliver(payload, confirm=False, verify=verify,
                                                             before_enter=before_enter))
            if result.result != 'typed' or self.baseline_submission is None:
                raise Stop('exact submission unconfirmed')
            return

        if wrapped:
            # The staged build has no admission yet. Confirm this probe with its joined native record below.
            result = ticket.input(lambda: self.door.deliver(payload, confirm=False, verify=verify))
            if result.result != 'typed' or self.door.before_submit is None or self.wrapped_before is None:
                raise Stop(WRAPPED_UNCONFIRMED)
            return
        result = ticket.input(lambda: self.door.deliver(payload, verify=verify))
        if result.result not in ('delivered', 'queued', 'pending'):
            # A local command can have its own record proof after the normal Door confirmation window.
            if ticket.step != forms.Step.CANDIDATE_COMPACT or self.door.before_submit is None:
                raise Stop('exact submission unconfirmed')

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
            return self.capture('baseline-ready', {'launch': self.launch, 'frame': found[1]})
        return None

    def baseline_snapshot(self, *, before_submit=False):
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
            if self.baseline_seen is not None and not self.same_prefix(snapshot, self.baseline_seen):
                raise Stop('baseline record changed')
            if self.seat.join().record != path or inventory() != paths:
                raise Stop('baseline record changed')
            data = dict(launch=self.launch, session=snapshot[2], record=snapshot[3].decode())
            rows = evidence.decode_record(data['record'])
            if not evidence.baseline_joined(data):
                raise Stop('baseline record unavailable')
            if before_submit and any(evidence.baseline_prompt(row) is not None for row in rows):
                raise Stop('baseline evidence unproved')
        except (OSError, ValueError, AttributeError, TypeError, RecursionError):
            raise Stop('baseline record unavailable') from None
        self.require_launch()
        self.baseline_seen = self.baseline_record = snapshot
        return snapshot, data

    def baseline_input(self, ticket):
        self.press_input(ticket)

        def observe():
            self.inspect()
            if found := self.baseline_snapshot():
                proof = self.capture('baseline-turn', found[1] | {'submission': self.baseline_submission})
                if proof is not None:
                    self.prefix = found[0]
                    return proof
            return None

        proof = self.wait(ticket, observe)
        if proof is None:
            raise Stop('baseline prefix unavailable' if self.baseline_record is None else 'baseline evidence unproved')
        self.baseline_turn = True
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
        old_remote, _, old_reason = self.remote_observation(before)
        self.started(self.host.resume(), self.candidate, resumed=True)
        if frame := self.wait(ticket, self.ready):
            if proof := self.wait(ticket, lambda: self.record_capture('candidate-ready', frame=frame)):
                yield proof
        else:
            raise Stop('launch failed')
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

        reason = REMOTE_DISCONNECTED

        def observe_remote():
            nonlocal reason
            self.inspect()
            current = self.record()
            remote, _, reason = self.remote_observation(current)
            return current[1] | {'remote': remote} if remote is not None else None

        resumed = self.wait(ticket, observe_remote)
        if resumed is None or old_remote is None:
            # Contradictory or unreadable evidence must survive an absent connection on the other launch.
            reasons = (old_reason, reason)
            yield CaseHold('remote-resume', next(item for item in (
                REMOTE_CONTRADICTORY, REMOTE_UNREADABLE, REMOTE_DISCONNECTED) if item in reasons))
        elif proof := self.capture('remote-resume', resumed | {
                'baseline_remote': {'launch': self.baseline_launch, 'remote': old_remote}}):
            yield proof
        else:
            yield CaseHold('remote-resume', REMOTE_CONTRADICTORY)

    def remote_observation(self, found):
        if found is None:
            return None, None, REMOTE_UNREADABLE
        snapshot, data = found
        start = 0
        if self.launch['resume'] is not None:
            if not self.same_prefix(snapshot, self.prefix):
                return None, None, REMOTE_CONTRADICTORY
            start = self.prefix[3].count(b'\n')
        path = self.seat.home / 'sessions' / f"{self.launch['pid']}.json"
        try:
            rows = evidence.decode_record(data['record'])
            try:
                raw, _ = read_bytes(path, 16 * 1024)
                native = json.loads(raw, object_pairs_hook=evidence._unique)
                if not isinstance(native, dict):
                    return None, None, REMOTE_UNREADABLE
            except FileNotFoundError:
                native = None
            fields = {key: native.get(key) for key in ('sessionId', 'bridgeSessionId', 'pid')} if native is not None else None
            if fields is not None and (fields['sessionId'] != data['session'] or type(fields['pid']) is not int
                                       or fields['pid'] != self.launch['pid']):
                return None, None, REMOTE_CONTRADICTORY
            if fields is not None and fields['bridgeSessionId'] is not None:
                if event := evidence.bridge_connection(rows, data['session'], self.launch, fields):
                    self.require_launch()
                    return fields, event, None
                return None, None, REMOTE_CONTRADICTORY
            if any(row.get('type') == 'bridge-session' or row.get('subtype') == 'bridge_status' for row in rows[start:]):
                return None, None, REMOTE_CONTRADICTORY
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            return None, None, REMOTE_UNREADABLE
        return None, None, REMOTE_DISCONNECTED

    def wrapped_input(self, ticket):
        (self.seat.ship.workspace / '.qualification-foreground').touch(exist_ok=False)
        self.press_input(ticket)
        proof = self.wait(ticket, lambda: self.record_capture('wrapped-paste'))
        if proof is None:
            raise Stop(WRAPPED_UNCONFIRMED)
        yield proof
        raw = self.prefix[3]
        prefix = dict(length=len(raw), sha256=hashlib.sha256(raw).hexdigest(), version=self.baseline.version)
        if proof := self.record_capture('mixed-resume', prefix=prefix):
            yield proof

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
        if self.wait(ticket, self.working_tool) is None:
            raise Stop('working tool unconfirmed')
        try:
            self.press_input(ticket)
            if joined := self.wait(ticket, lambda: self.queue_frame()):
                yield joined
        finally:
            # Local release only. The foreground tool has its own bounded timeout.
            (self.seat.ship.workspace / '.qualification-release').touch(exist_ok=False)
        if proof := self.wait(ticket, lambda: self.record_capture('root-turn')):
            yield proof
        if proof := self.record_capture('queue-settlement'):
            yield proof

    def queue_frame(self):
        if found := self.inspect():
            return self.record_capture('working-queue', frame=found[1])
        return None

    def task_input(self, ticket):
        if ticket.children != 1:
            raise Stop('input or child budget exhausted')
        if self.wait(ticket, self.ready) is None:
            raise Stop('working tool unconfirmed')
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

    def child_capture(self):
        self.inspect()
        if found := self.record():
            paths = child_paths(found[0][0])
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
        for name in ('reactive-compact', 'terminal-overload', 'usage-refusal'):
            if proof := self.record_capture(name):
                yield proof

    def closed(self, ticket):
        found = self.record()
        remote, event, reason = self.remote_observation(found)
        self.close()
        launch = self.launch
        if remote is None:
            yield CaseHold('remote-cleanup', reason)
        elif process_alive(launch['pid'], launch['start']) or self.seat.home.exists():
            yield CaseHold('remote-cleanup', REMOTE_TEARDOWN)
        else:
            teardown = dict(pane=launch['pane'], pid=launch['pid'], start=launch['start'],
                            sessionId=remote['sessionId'], bridgeSessionId=remote['bridgeSessionId'], event=event,
                            seat_retired=True, server_removed=True)
            proof = self.capture('remote-cleanup', found[1] | {'remote': remote, 'closed': teardown})
            yield proof if proof is not None else CaseHold('remote-cleanup', REMOTE_CONTRADICTORY)
        self.check_operator()
        yield self.capture('operator-program', {'operator': [self.operator_before, self.operator_after]})

    def check_operator(self):
        self.operator_after = self.operator()
        if self.operator_after != self.operator_before:
            raise Stop('operator executable changed')

    def measure(self, ticket):
        action = {
            forms.Step.BASELINE_START: self.start,
            forms.Step.BASELINE_INPUT: self.baseline_input,
            forms.Step.CANDIDATE_RESUME: self.resume,
            forms.Step.CANDIDATE_INPUT: self.wrapped_input,
            forms.Step.CANDIDATE_QUEUE: self.queue_input,
            forms.Step.CANDIDATE_TASK: self.task_input,
            forms.Step.CANDIDATE_COMPACT: self.compact,
            forms.Step.CLOSE: self.closed,
        }.get(ticket.step)
        if action is not None:
            yield from (proof for proof in action(ticket) if proof is not None)
