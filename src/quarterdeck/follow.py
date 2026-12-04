"""Follow selected sessions with record/post activity and read-only screen frames."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
import errno
import os
from pathlib import Path
import select
import signal
import sys
from threading import Event, Thread
import time
import tty

from . import file_watch, fleet_post, follow_geometry, follow_view, post, post_dir, post_index, record_follow, servicectl
from .seat import Seat, read_seat
from .ship import SeatSpec, ShipError
from .tmux import PrivateTmuxError, Tmux, TmuxError, TmuxNoServer

FRAME = 1 / 30
SCREEN_INTERVAL = 0.12
RECORD_INTERVAL = 0.4
GEOMETRY_INTERVAL = 0.5
RESTORE_SECONDS = 5.0
MIN_FIT_HEIGHT = 14
# The viewer's own bounds, sized for a loaded machine; the service's geometry deadlines are its own.
# Liveness and ownership are read off the frame loop, one tmux command at a time within CHECK_COMMAND_SECONDS.
# A read that proves nothing (unanswered, a busy private namespace, any other failed read) is uncertainty, never
# loss: the check retries every CHECK_INTERVAL for UNCONFIRMED_SECONDS since its last confirmation, then keeps
# holding and rechecks on a backoff that doubles up to RECHECK_SECONDS. Only before the view starts does that
# budget refuse. Screen frames are cosmetic and stay on the short FRAME_COMMAND_SECONDS, so painting never waits.
CHECK_INTERVAL = 1.0
CHECK_COMMAND_SECONDS = 5.0
UNCONFIRMED_SECONDS = 60.0
RECHECK_SECONDS = 15.0
FRAME_COMMAND_SECONDS = 1.0


def sessions(ship, names):
    """Default to every declared session. Accept the same names and titles as ordinary attach."""
    if not names:
        return tuple(ship.sessions.values())
    selected = {}
    for name in names:
        session = ship.sessions.get(name) or next((s for s in ship.sessions.values() if s.title == name), None)
        if session is None:
            choices = ', '.join(f'{key} ({value.title})' for key, value in ship.sessions.items())
            raise ShipError(f'no session {name!r}; this ship has {choices}')
        selected[session.name] = session
    return tuple(selected.values())


class Arrivals:
    """Watch the canonical store. Only newly published names cause message reads."""

    def __init__(self, ship, selected):
        self.runtime = ship.runtime
        self.folder = post.Store(ship.runtime).dir
        self.selected = selected
        self.forward = ship.forward
        self.changes = None
        self.watch_retry_at = float('-inf')
        self.seen = set()
        self.started = time.time_ns()
        self.initial = self._inventory(initial=True) - self.seen

    def _inventory(self, *, initial=False):
        try:
            descriptor = post_dir.open_directory(self.folder, create=False)
        except FileNotFoundError:
            if self.changes is not None:
                self.changes.close()
                self.changes.cause = file_watch.reason('directory', errno.ENOENT)
            return set()
        try:
            info = os.fstat(descriptor)
            identity = info.st_dev, info.st_ino
            if self.changes is None or self.changes.identity != identity or self.changes.fd is None:
                if self.changes is not None and self.changes.identity != identity:
                    self.changes.close()
                    self.changes.cause = file_watch.reason('replaced')
                now = time.monotonic()
                if now >= self.watch_retry_at:
                    self.changes = post_index.DirectoryChanges(descriptor, identity)
                    self.watch_retry_at = now + post_index.WATCH_RETRY_SECONDS
            with os.scandir(f'/proc/self/fd/{descriptor}') as entries:
                names = set()
                for entry in entries:
                    if entry.name.startswith('.') or not entry.name.endswith('.json'):
                        continue
                    if initial:
                        try:
                            before = entry.stat(follow_symlinks=False).st_ctime_ns < self.started
                        except FileNotFoundError:
                            continue
                        if before:
                            self.seen.add(entry.name)
                    names.add(entry.name)
                return names
        finally:
            os.close(descriptor)

    def close(self):
        if self.changes is not None:
            self.changes.close()

    @property
    def fd(self):
        return self.changes.fd if self.changes is not None else None

    @property
    def notice(self):
        if self.changes is not None and self.changes.cause:
            return file_watch.local_words('follow viewer', self.changes.cause, 'scanning post names')
        return None

    def _store_moved(self):
        try:
            info = self.folder.lstat()
        except FileNotFoundError:
            return True
        return self.changes.identity != (info.st_dev, info.st_ino)

    def recipients(self):
        changed = self.changes.names() if self.changes is not None else None
        # A watch names an inode. The current path may have moved before its event reaches this frame.
        if changed is None or self._store_moved():
            changed = self._inventory()
        changed.update(self.initial)
        self.initial.clear()
        recipients = set()
        for name in changed - self.seen:
            if not post_dir._plain_name(name) or name.startswith('.') or not name.endswith('.json'):
                continue
            identifier = name.removesuffix('.json')
            try:
                if fleet_post.context_only(self.runtime, identifier):
                    self.seen.add(name)
                    continue
                raw = post_dir.read_bytes(self.folder / name, limit=post.DROP_MAX_BYTES)
                message = post.Message.from_json(raw.decode('utf-8'))
                if message.id != identifier:
                    continue
                message = fleet_post.local_view(self.runtime, message, data=raw)
            except (OSError, ShipError, ValueError, TypeError, KeyError):
                continue
            self.seen.add(name)
            if message.kind in post.KINDS and message.kind != 'ack' and message.to not in self.forward:
                if message.to in self.selected:
                    recipients.add(message.to)
        return recipients


@dataclass(frozen=True)
class Observation:
    spec: SeatSpec
    turn_open: bool | None = None
    launch: tuple[str, int, str] | None = None
    model: str | None = None
    uncertain: bool = False  # the reading failed: nothing is known of this seat, not even that it is absent


def observe(ship, specs, tmux, *, stopped=None):
    """Read only records already joined by the framework. Missing evidence supplies no turn state."""
    seen = {}
    for spec in specs:
        if stopped is not None and stopped.is_set():
            break
        seen[spec.name] = Observation(spec)
        try:
            seat = read_seat(ship, spec, tmux)
            seen[spec.name] = Observation(seat.spec)
            if not isinstance(seat, Seat):
                continue
            launch = seat.launched()
            if launch is None:
                seen[spec.name] = Observation(seat.spec, False)
                continue
            pane = seat.pane()
            if pane is None or pane.dead:
                if seat.launched() == launch:
                    seen[spec.name] = Observation(seat.spec, False)
                continue
            binding = launch.pane, launch.pid, launch.at
            seen[spec.name] = Observation(seat.spec, launch=binding)
            record = seat.lookup_record()
            if record is None:
                continue
            state = record_follow.state(seat, record)
            if seat.launched() == launch:
                seen[spec.name] = Observation(seat.spec, state.turn_open, binding, state.model)
        except (OSError, ShipError, TmuxError, ValueError):
            seen[spec.name] = replace(seen[spec.name], uncertain=True)
            continue
    return seen


class Records:
    def __init__(self, ship, specs, tmux):
        self.stopped = Event()
        self.current = {}, time.monotonic()
        self.thread = Thread(target=self._run, args=(ship, specs, tmux), name='qd-follow-records', daemon=True)
        self.thread.start()

    def _run(self, ship, specs, tmux):
        while not self.stopped.is_set():
            self.current = observe(ship, specs, tmux, stopped=self.stopped), time.monotonic()
            self.stopped.wait(RECORD_INTERVAL)

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=0.2)


RUNNING, HELD, ENDED, REFUSED = 'running', 'held', 'ended', 'refused'


@dataclass(frozen=True)
class Presence:
    """One reading of the selected sessions. Held is neither success nor loss."""
    state: str
    reason: str = ''


def presence(tmux, titles, owner):
    """Classify one bounded reading: a running owned session, proven loss, a changed owner, or uncertainty.

    Every tmux command here only reads. Loss is proved only by a listing that finds no server (None) or none of
    the selected sessions; a changed owner only by each found session answering another QD_SHIP. Any failed read
    proves neither, and is held.
    """
    try:
        found = tmux.session_details(titles)
        if found is None:
            return Presence(ENDED, "the ship's tmux server is gone")
        if not found:
            return Presence(ENDED, 'no selected session is running')
        foreign = [title for title in sorted(found)
                   if tmux.session_environment(title, 'QD_SHIP', strict=True) != owner]
    except TmuxNoServer:
        return Presence(ENDED, "the ship's tmux server is gone")
    except (TmuxError, OSError) as error:
        return Presence(HELD, str(error) or type(error).__name__)
    if len(foreign) == len(found):
        return Presence(REFUSED, f"session {', '.join(foreign)} runs for another ship, not this one")
    return Presence(RUNNING)


class Liveness:
    """Read presence off the frame loop. Uncertainty never ends a running view: past the budget it stays held and
    is rechecked on a bounded backoff, back to every interval once a reading confirms the ship."""

    def __init__(self, read, *, interval=CHECK_INTERVAL, budget=UNCONFIRMED_SECONDS, cap=RECHECK_SECONDS,
                 clock=time.monotonic):
        self.read, self.interval, self.budget, self.cap, self.clock = read, interval, budget, cap, clock
        self.stopped = Event()
        self.confirmed = clock()
        self.wait = interval
        self.current = Presence(RUNNING)
        self.thread = Thread(target=self._run, name='qd-follow-liveness', daemon=True)
        self.thread.start()

    def step(self):
        reading = self.read()
        now = self.clock()
        if reading.state != HELD:
            self.wait = self.interval
            if reading.state == RUNNING:
                self.confirmed = now
        elif now - self.confirmed >= self.budget:
            self.wait = min(self.cap, self.wait * 2)
            reading = Presence(HELD, f'ship unconfirmed for {now - self.confirmed:.0f} s, next check in '
                                     f'{self.wait:g} s ({reading.reason})')
        self.current = reading
        return reading

    def _run(self):
        while not self.stopped.wait(self.wait):
            if self.step().state in (ENDED, REFUSED):
                return

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=0.2)


def confirm(read, *, budget=UNCONFIRMED_SECONDS, interval=CHECK_INTERVAL, clock=time.monotonic, sleep=time.sleep):
    """Before any geometry: retry an uncertain reading within the budget; return the first certain one."""
    deadline = clock() + budget
    while True:
        reading = read()
        if reading.state != HELD:
            return reading
        if clock() >= deadline:
            return Presence(REFUSED, f'ship unconfirmed for {budget:g} s ({reading.reason})')
        sleep(interval)


@contextmanager
def terminal(stdin, stdout):
    """Own only this terminal. Ctrl-C uses its ordinary signal, and TERM/HUP use the same unwind."""
    descriptor = stdin.fileno()
    previous = tty.tcgetattr(descriptor)

    def interrupted(number, _):
        raise KeyboardInterrupt(signal.Signals(number).name)

    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGHUP, signal.SIGTERM)}
    tty.setcbreak(descriptor)
    try:
        for sig in handlers:
            signal.signal(sig, interrupted)
        stdout.write('\033[?1049h')
        stdout.flush()
        yield descriptor
    finally:
        tty.tcsetattr(descriptor, tty.TCSANOW, previous)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        try:
            stdout.write('\033[0m\033[?25h\033[?7h\033[?1049l')
            stdout.flush()
        except BrokenPipeError:
            pass


def open_cast(path):
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        return os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n')
    except OSError as error:
        raise ShipError(f'cannot create cast {path}: {error.strerror}') from None


class Viewer:
    def __init__(self, ship, tmux, selected, intent, *, fit=False, checker=None):
        self.ship, self.tmux, self.intent, self.fit = ship, tmux, intent, fit
        self.checker = checker or tmux  # liveness, ownership and records, on the viewer's longer bound
        self.held = None  # the reason the ship is unconfirmed; geometry is left as it is meanwhile
        self.ended = None  # why the view ended other than at its viewer's own word
        self.targets = {}
        self.holds, self.unconfirmed, self.held_since = 0, 0.0, None  # reported on exit
        self.sessions = {session.title for session in selected}
        keys = {session.name for session in selected}
        self.specs = {name: spec for name, spec in ship.seats.items() if spec.session in keys}
        columns = tuple(tuple(name for name, spec in self.specs.items() if spec.session == session.name)
                        for session in selected)
        self.room = follow_view.Room(columns, {name: follow_view.Activity() for name in self.specs})
        self.geometry_due = float('-inf')
        self.screen_due = float('-inf')
        self.screens = {}
        self.widths = None

    def hold(self, reason, now):
        """Hold while unconfirmed (reason), release on a confirmation (None). Neither is success or loss."""
        if reason is not None and self.held is None:
            self.holds, self.held_since = self.holds + 1, now
        elif reason is None and self.held is not None:
            self.unconfirmed += now - self.held_since
        self.held = reason

    def presence(self):
        return presence(self.checker, self.sessions, str(self.ship.folder))

    def display(self, name):
        """Display is a separate read. A screen never updates the activity or layout."""
        try:
            seat = read_seat(self.ship, self.specs[name], self.tmux)
            if isinstance(seat, Seat):
                frame = seat.read_control_frame()
                if frame is not None and frame.pane.session == seat.session.title:
                    return frame.text
        except (OSError, ShipError, TmuxError, ValueError):
            pass
        return ''

    def _size(self, now, sizes, rows, observed):
        if self.intent is None or self.held is not None or now < self.geometry_due:
            return
        self.geometry_due = now + GEOMETRY_INTERVAL
        if self.widths is None:
            self.widths = sizes
        sizes_to_apply = {}
        for column, width, target in zip(self.room.columns, sizes if self.fit else self.widths, self.room.target):
            for name in column:
                reading = observed.get(name)
                if reading is not None and reading.uncertain:
                    if name in self.targets:
                        sizes_to_apply[name] = self.targets[name]  # unknown is not absent: keep what was asked
                    continue
                if reading is None or reading.launch is None:
                    continue
                height = None
                if self.fit:
                    full = max(1, rows - len(column))
                    height = min(full, max(MIN_FIT_HEIGHT, target.get(name, full)))
                elif self.ship.session_of(self.specs[name]).human:
                    continue
                sizes_to_apply[name] = reading.launch, width, height
        self.intent.update(sizes_to_apply)
        self.targets = sizes_to_apply

    def paint(self, now, size, observed, *, notice=None):
        cols, rows = size
        header = ()
        if notice:
            header = (follow_view._clip(notice, cols)[0],)
            rows -= 1
            if rows <= 0:
                return header
        sizes = follow_view.widths(cols, len(self.room.columns))
        if min(sizes) < 16 or rows < max(map(len, self.room.columns)):
            line, _, _ = follow_view._clip('Enlarge the terminal to see every seat.', cols)
            return (*header, line)
        plans = self.room.update(now, rows)
        self._size(now, sizes, rows, observed)
        activity = self.room.activity
        titles = {}
        for name, declaration in self.specs.items():
            reading = observed.get(name, Observation(declaration))
            spec = reading.spec
            titles[name] = f'{spec.display} · {self.ship.name} · {spec.harness} · {reading.model or spec.model or "default"}'
        showing = [name for plan in plans for name, height in plan.items() if name is not None and height]
        if now >= self.screen_due:
            self.screen_due = now + SCREEN_INTERVAL
            self.screens = {name: self.display(name) for name in showing}
        else:
            for name in showing:
                if name not in self.screens:
                    self.screens[name] = self.display(name)
        content = follow_view.compose(self.room.columns, plans, sizes, titles, self.screens, activity, now,
                                      self.room.extents)
        return header + content

    def run(self, descriptor, stdout, cast, *, clock=time.monotonic):
        with ExitStack() as stack:
            arrivals = Arrivals(self.ship, self.specs)
            stack.callback(arrivals.close)
            records = Records(self.ship, tuple(self.specs.values()), self.checker)
            stack.callback(records.close)
            liveness = Liveness(self.presence)
            stack.callback(liveness.close)
            frames = follow_view.TerminalFrames(stdout, cast, clock=clock)
            stack.callback(frames.close)
            terminal_fd = stdout.fileno()
            frame_due = float('-inf')
            observed, stamp = {}, float('-inf')
            stack.callback(lambda: self.hold(None, clock()))
            while True:
                now = clock()
                reading = liveness.current
                if reading.state == ENDED:
                    self.ended = reading.reason
                    return
                if reading.state == REFUSED:
                    raise ShipError(f'follow view: {reading.reason}')
                self.hold(reading.reason if reading.state == HELD else None, now)
                for name in arrivals.recipients():
                    self.room.activity[name].arrived = now
                latest, sampled_at = records.current
                if sampled_at != stamp:
                    observed, stamp = latest, sampled_at
                    for name, reading in observed.items():
                        self.room.activity[name].observe(reading.turn_open, stamp)
                if now >= frame_due:
                    frame_due = now + FRAME
                    size = os.get_terminal_size(terminal_fd)
                    size = (size.columns or 80, size.lines or 24)
                    frames.paint(size, self.paint(now, size, observed, notice=arrivals.notice))
                events = [descriptor] if arrivals.fd is None else [descriptor, arrivals.fd]
                # Input can wake us early. Time already spent painting counts toward the next frame.
                ready, _, _ = select.select(events, (), (), max(0.0, frame_due - clock()))
                if descriptor in ready:
                    data = os.read(descriptor, 1024)
                    if not data:
                        self.ended = 'the terminal closed'
                        return
                    if b'q' in data or b'\x03' in data:
                        return


def _say(text):
    try:
        print(f'qd: {text}', file=sys.stderr, flush=True)
    except OSError:
        pass  # a terminal that hung up hears nothing


def _server(ship):
    """The ship's server, chosen as ordinary attach chooses it, on the viewer's bound. An unanswered or busy probe is
    retried within the budget; a refusal of the choice itself (another ship's socket) is not, and stands."""
    deadline = time.monotonic() + UNCONFIRMED_SECONDS
    while True:
        try:
            return Tmux.for_ship(ship, strict=True, command_timeout=CHECK_COMMAND_SECONDS)
        except PrivateTmuxError as error:
            if time.monotonic() >= deadline:
                raise ShipError(f'follow view: ship unconfirmed for {UNCONFIRMED_SECONDS:g} s ({error})') from None
            time.sleep(CHECK_INTERVAL)


def run(ship, names, *, record: Path | None = None, fit=False):
    selected = sessions(ship, names)
    checker = _server(ship)
    tmux = Tmux(checker.socket, ship=checker.ship, legacy=checker.legacy, name=checker.name,
                command_timeout=FRAME_COMMAND_SECONDS)
    disposable = follow_geometry.disposable(ship, checker)  # its binding names the server; it sends no command
    if fit and not disposable:
        raise ShipError('--fit requires a framework-created throwaway ship')
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ShipError('qd attach --follow requires an interactive terminal')
    with ExitStack() as cleanup:
        intent = None
        if disposable:
            if not servicectl.alive(ship.runtime):
                raise ShipError('follow on a throwaway uses its service for window sizing; qd up starts it')
            cleanup.enter_context(follow_geometry.lease(ship.runtime))
            intent = follow_geometry.ViewerIntent(ship.runtime)
        viewer = Viewer(ship, tmux, selected, intent, fit=fit, checker=checker)
        reading = confirm(viewer.presence)
        if reading.state == ENDED:
            raise ShipError(f'{reading.reason}; qd up brings the ship up')
        if reading.state == REFUSED:
            raise ShipError(f'follow view: {reading.reason}')
        try:
            with ExitStack() as stack:
                cast = stack.enter_context(open_cast(record)) if record is not None else None
                descriptor = stack.enter_context(terminal(sys.stdin, sys.stdout))
                viewer.run(descriptor, sys.stdout, cast)
        except KeyboardInterrupt as stop:
            if stop.args and stop.args[0] == 'SIGHUP':
                viewer.ended = 'the terminal hung up'
            elif stop.args:
                viewer.ended = f'ended by {stop.args[0]}'
        except BrokenPipeError:
            viewer.ended = 'the terminal output closed'
        except OSError as error:
            raise ShipError(f'follow view: {error}') from None
        finally:
            if intent is not None and not intent.finish(RESTORE_SECONDS):
                _say('follow window restoration awaits the throwaway service')
            if viewer.holds:
                _say(f'follow view held {viewer.holds} time(s), {viewer.unconfirmed:.1f} s in all, while the ship '
                     'was unconfirmed; window geometry was left as it was meanwhile')
            if viewer.ended is not None:
                _say(f'follow view ended: {viewer.ended}')
