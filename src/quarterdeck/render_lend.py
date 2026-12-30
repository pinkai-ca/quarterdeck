"""One outstanding render per ship. The hold survives both the command and the service.

A short lock orders the engine watch's final restart against first publication.
The file closes new claims. Earlier lifecycle and inbox claims must
then finish before we can prove idle. Never move, receipt or refile a post here.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import time

from . import local_engines, render_card, ship as ships, ship_locks
from .ship import ShipError
from .tmux import TmuxError

FILE = 'render-lend.json'
SHIP_WARNING = 'Operations: ship unreadable during render hold'
PHASES = ('draining', 'stopping', 'lent', 'starting')


@dataclass(frozen=True)
class Binding:
    name: str
    unit: str
    endpoint: str
    card: str
    index: int
    uuid: str
    gate: str
    reader: str
    mapping: list
    seats: list


@dataclass(frozen=True)
class Hold:
    binding: Binding
    since: float
    until: float
    phase: str
    ambient: dict[str, str] = field(default_factory=dict)


def binding(ship, name):
    engine = next((e for e in ship.local_engines if e.name == name), None)
    pool = ship.pools.get(name)
    if (not engine or not pool or pool.paid_by_key or not pool.start_gate
            or type(pool.start_gate_card) is not int or pool.start_gate_card < 0
            or (pool.endpoint or '').rstrip('/') not in (engine.endpoint, engine.endpoint + '/v1')):
        raise ShipError('need a matching declared engine, local pool, start gate and card')
    view = local_engines._card_view(ship, engine.card)
    if not view:
        raise ShipError('missing declared media reader or card UUID')
    reader, uuid, mapping = view
    if (sum(token == uuid for _, token in mapping) != 1
            or any(e != engine and (e.card == engine.card or e.endpoint == engine.endpoint)
                   for e in ship.local_engines)
            or any(p.name != name and (p.start_gate_card == pool.start_gate_card
                   or (p.endpoint or '').rstrip('/') in (engine.endpoint, engine.endpoint + '/v1'))
                   for p in ship.pools.values())):
        raise ShipError('card or endpoint has multiple declarations')
    names = sorted(s.name for s in ship.seats.values() if name in s.pools)
    return Binding(name, engine.unit, engine.endpoint, engine.card, pool.start_gate_card, uuid,
                   str(pool.start_gate), reader, list(map(list, mapping)), names)


def lock(runtime):
    return ship_locks.held(ship_locks.path(runtime, 'render-lend.lock'), 'render or engine transition', wait=0)


def engine_gate(runtime):
    return ship_locks.held(ship_locks.path(runtime, 'render-engine.lock'), 'engine restart', wait=0)


def _encode(hold):
    body = asdict(hold)
    body['checksum'] = hashlib.sha256(json.dumps(body, sort_keys=True).encode('ascii')).hexdigest()
    return json.dumps(body, sort_keys=True).encode('ascii') + b'\n'


def read(runtime):
    path = Path(runtime) / FILE
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise ShipError('render hold unreadable') from None
    try:
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError
            raw = stream.read(65537)
        data = json.loads(raw)
        data.pop('checksum')
        hold = Hold(binding=Binding(**data.pop('binding')), **data)
        b = hold.binding
        if (len(raw) > 65536 or raw != _encode(hold) or hold.phase not in PHASES
                or not all(type(n) in (float, int) and math.isfinite(n) for n in (hold.since, hold.until))
                or not 0 <= hold.since < hold.until < 253402300800
                or not re.fullmatch('[a-z][a-z0-9-]{0,31}', b.name)
                or type(b.index) is not int or b.index < 0 or not isinstance(b.seats, list)
                or not all(isinstance(s, str) for s in b.seats)
                or not isinstance(hold.ambient, dict)
                or not all(re.fullmatch('[1-9][0-9]*', pid) and render_card.valid_stamp(start)
                           for pid, start in hold.ambient.items())):
            raise ValueError
        return hold
    except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError, RecursionError):
        raise ShipError('render hold unreadable') from None


@lru_cache(maxsize=4)
def _members(folder, stamp, name):
    # A changed ship may add seats while the card is away. Keep the original
    # list as well. Do not reload a whole ship for every unrelated delivery.
    ship = ships.load(folder)
    return {s.name for s in ship.seats.values() if any(
        p == name or (name is None and ship.pools[p].start_gate is not None) for p in s.pools)}


def _membership(runtime, name):
    folder = Path(runtime).parent
    try:
        info = (folder / 'ship.toml').stat()
        return _members(folder, (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size), name)
    except (ShipError, OSError, ValueError, KeyError, TypeError):
        return None


def held(runtime, seat):
    try:
        hold = read(runtime)
        if hold is None:
            return False
        if seat in hold.binding.seats:
            return True
        name = hold.binding.name
    except ShipError:
        name = None  # block every gated pool until the record can be read
    members = _membership(runtime, name)
    # A readable hold already names every seat reserved at publication.
    # Only when both sources are lost is there no way to bound that set.
    if members is None:
        return name is None
    return seat in members


def suspended(ship, engine):
    try:
        hold = read(ship.runtime)
    except ShipError:
        return True
    if hold is None:
        return False
    b = hold.binding
    view = local_engines._card_view(ship, engine.card)
    return (engine.name == b.name or engine.unit == b.unit or engine.card == b.card
            or engine.endpoint == b.endpoint or (view is not None and view[1] == b.uuid))


def status(ship, waiting, now):
    """A detail for the table, and at most one alert for the line."""
    try:
        hold = read(ship.runtime)
        if hold is None:
            return [], []
        b = hold.binding
        members = _membership(ship.runtime, b.name)
        if members is not None and (members != set(b.seats) or binding(ship, b.name) != b):
            raise ShipError('render declaration changed')
        since = datetime.fromtimestamp(hold.since, timezone.utc).isoformat(timespec='seconds')
        until = datetime.fromtimestamp(hold.until, timezone.utc).isoformat(timespec='seconds')
        detail = f'{b.name} card {b.index} {hold.phase} for render since {since}, expected back {until}'
        count = sum(m.to in b.seats for m in waiting)
        alerts = [SHIP_WARNING] if members is None else []
        if now >= hold.until:
            alerts.append(f'Operations: card {b.index} render overdue')
        if count:
            alerts.append(f'{count} held for render')
        return [detail], [', '.join(alerts)] if alerts else []
    except (ShipError, OSError, ValueError, OverflowError):
        return [], ['Operations: render hold unreadable or declaration changed']


def _idle(seat, launched):
    """Use the ordinary record and second witness without publishing a join or move decision."""
    from . import idle

    joined = seat.join(publish=False)
    if joined.record is None:
        if joined.reason != 'no record yet':
            return False
    else:
        state = seat.harness.state(joined.record)
        if state is None:
            return False
        state = idle.execution(seat, state)
        hold = idle.check(state)
        if hold is not None and hold.dimension == 'tools-unknown':
            _, hold, _ = idle.second(seat, state, hold)
        if hold is not None:
            return False
    return seat.is_up and seat.join(publish=False) == joined and seat.launched() == launched


def drained(ship, b, readers=None):
    from . import launch_opening, lifecycle, pending, post
    from .seat import Seat
    from .tmux import Tmux

    runtime = ship.runtime
    # The hold already excludes new work. Cross both barriers without keeping
    # an inbox locked during the record reads or preventing the closing report.
    try:
        for name in b.seats:
            with lifecycle.claim(runtime, name, receipts_only=True), post.admission(runtime, name, wait=0):
                if post.watch_reading(runtime, name).armed is not False:
                    return False
    except (lifecycle.Busy, ship_locks.Busy):
        return False
    if not b.seats:
        return True
    # Avoid even a warm history walk while a hand is visibly working.
    tmux = Tmux.for_ship(ship, command_timeout=5)
    for name in b.seats:
        seat = Seat(ship, ship.seat(name), tmux)
        if pending.active(seat):
            return False
        launched = seat.launched()
        if launched is None:
            if seat.is_up or seat.retiring():
                return False
        elif (not seat.is_up or launched.pool != b.name
              or (seat.harness.requires_deferred_opening and launch_opening.hold(seat))
              or not _idle(seat, launched)):
            return False

    store, attempts = readers or (post.Store(runtime), post.Attempts(runtime))
    with post.reading_pass(store=store, attempts=attempts, fresh=True):
        history = attempts.all()
        store.all()
        if not attempts.inventory_complete() or not store.inventory_complete() or not post.reading_names_complete():
            return False  # the inventory can move while the last report is filed
        given = {name: set() for name in b.seats}
        for attempt in history:
            if attempt.seat in given:
                if attempt.result is None:
                    return False
                if attempt.result != 'withheld':
                    given[attempt.seat].add(attempt.message)
        # Anything already given and still open counts between turns too.
        # A brand new order with no attempt is precisely what must wait.
        for name, received in given.items():
            if any(m.id in received or any(r.sender == name for r in store.replies(m))
                   for m in store.open_for(name)):
                return False
        if not post.reading_names_complete():
            return False
    return all(post.watch_reading(runtime, name).armed is False for name in b.seats)


def _serve(channel, runtime, generation):
    """One request at a time. Retain the readers' validated file caches only."""
    from . import post

    readers = post.Store(runtime), post.Attempts(runtime)

    def current():
        hold = read(runtime)
        ship = ships.load(runtime.parent)
        if (hold is None or hold.phase != 'draining' or ship.runtime != runtime
                or hashlib.sha256(_encode(hold)).hexdigest() != generation
                or binding(ship, hold.binding.name) != hold.binding):
            raise ShipError('order drain changed')
        return ship, hold.binding

    while channel.recv(1) == b'?':
        ship, bound = current()
        ready = drained(ship, bound, readers)
        current()
        channel.sendall(b'Y' if ready else b'N')


def _worker(fd, runtime, generation, deadline):
    # Backstop if the caller disappears in the middle of a read.
    left = float(deadline) - time.monotonic()
    if left > 0:
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, left)
        with socket.socket(fileno=int(fd)) as channel:
            _serve(channel, Path(runtime), generation)


@contextmanager
def _order_reader(runtime, hold, remaining):
    """Bound even a blocked inventory, record, lock or pane read by the caller's one deadline."""
    program = ('import sys; sys.path.insert(0, sys.argv[1]); '
               'from quarterdeck.render_lend import _worker; _worker(*sys.argv[2:])')
    generation = hashlib.sha256(_encode(hold)).hexdigest()
    parent, child = socket.socketpair()
    with parent, child:
        fd = child.fileno()
        args = [sys.executable, '-I', '-B', '-c', program, str(Path(__file__).resolve().parents[1]),
                str(fd), str(runtime), generation, str(time.monotonic() + remaining())]
        process = subprocess.Popen(args, start_new_session=True, close_fds=True, pass_fds=(fd,),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            child.close()

            def ready():
                try:
                    parent.settimeout(remaining())
                    parent.sendall(b'?')
                    parent.settimeout(remaining())
                    reply = parent.recv(1)
                except TimeoutError:
                    raise ShipError('timed out waiting for orders') from None
                remaining()  # a late affirmative is never clearance
                if reply not in (b'Y', b'N'):
                    raise ShipError('order drain reader failed')
                return reply == b'Y'

            yield ready
        finally:
            # The unreaped leader pins the private group, including any tmux
            # client. Finish teardown before the caller can release the hold.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


class Command:
    def __init__(self, source, caller, *, hardware=None, idle=None, wall=time.time,
                 clock=time.monotonic, sleep=time.sleep):
        self.source, self.caller = source, caller
        self.wall, self.clock, self.sleep = wall, clock, sleep
        self.hardware = hardware or render_card.Hardware(self.remaining)
        self.idle = idle

    def remaining(self):
        left = self.deadline - self.clock()
        if self.start:
            left = min(left, self.until - self.wall())
        if left <= 0:
            raise ShipError(f'timed out waiting for {self.stage}')
        return left

    def current(self):
        self.remaining()
        ship = self.source()
        if (ship.runtime != self.runtime or binding(ship, self.b.name) != self.b
                or read(self.runtime) != self.hold):
            raise ShipError('render hold or declaration changed')
        if self.caller.kind != 'terminal':
            spec = ship.seats.get(self.caller.name)
            if self.caller.kind != 'seat' or not spec or spec.role not in ('media', 'operations', 'systems'):
                raise ShipError('render lending requires media, operations, systems or a terminal')
        self.remaining()
        return ship

    def save(self, hold):
        self.current()
        payload = _encode(hold)
        if len(payload) > 65536:
            raise ShipError('render hold too large')
        local_engines._replace(self.runtime / FILE, payload, durable=True)
        self.hold = hold

    def release(self):
        from . import daily_render
        self.current()
        return daily_render.release(self.runtime, self.hold, healthy=True)

    def wait(self, stage, ready):
        self.stage = stage
        while True:
            self.current()
            if ready():
                self.current()
                return
            self.sleep(min(1, self.remaining()))

    def media_free(self):
        word = self.hardware.media(self.current, self.b)
        if word not in ('playing', 'free'):
            raise ShipError('media state unknown')
        return word == 'free'

    def observe(self):
        self.current()
        sample = self.hardware.observe(self.b, None if self.hold is None else self.hold.ambient)
        self.current()
        return sample

    def settled(self, check):
        # The unit can change between the two identity reads during a requested
        # stop or start. Only a new complete sample can settle that transition.
        try:
            return check(self.observe())
        except render_card.Changing:
            return False

    def request(self, action, expected):
        # Publication and the earlier probes can be slow. Repeat the media
        # and card checks on the durable side of the transition record too.
        self.wait('media', self.media_free)
        self.stage = f'unit {action}'
        if action == 'stop' and not self.hardware.quiet(self.b):
            raise ShipError('engine work resumed before stop')
        if self.observe() != expected:
            raise ShipError(f'engine or card changed before {action}')
        self.hardware.change(self.b, action)

    @contextmanager
    def orders(self):
        if self.idle is not None:  # synthetic reader
            yield lambda: self.idle(self.current(), self.b)
        else:
            with _order_reader(self.runtime, self.hold, self.remaining) as ready:
                yield ready

    def stop(self):
        # Capture the display clients once, before even the first drain.
        # Publish them with the reservation so recovery never has to learn
        # a new baseline from a card that may already be rendering.
        owner = self.observe()
        if not owner.running:
            raise ShipError('declared engine ownership unproved')
        with engine_gate(self.runtime):
            self.save(Hold(self.b, self.wall(), self.until, 'draining', owner.ambient))
        try:
            self.stage = 'orders'
            with self.orders() as ready:
                self.wait('orders', ready)
                self.wait('engine work', lambda: self.hardware.quiet(self.b))
                self.wait('media', self.media_free)
                if self.observe() != owner:
                    raise ShipError('engine ownership changed during drain')
                # Media can have kept us waiting. Repeat the proof in a new
                # reading pass with the same reader and the remaining budget.
                self.wait('orders', ready)
            self.wait('media', self.media_free)
            if not self.hardware.quiet(self.b) or self.observe() != owner:
                raise ShipError('engine ownership or workload changed')
            self.save(replace(self.hold, phase='stopping'))
        finally:
            # Only this generation, and only before a stop could have escaped.
            if self.hold.phase == 'draining' and read(self.runtime) == self.hold:
                from . import daily_render
                daily_render.release(self.runtime, self.hold, healthy=False)
        self.request('stop', owner)
        self.wait('unit stop and empty card', lambda: self.settled(lambda unit: unit.empty))
        self.save(replace(self.hold, phase='lent'))
        if not self.observe().empty:
            raise ShipError('card did not stay free')
        return f'free: {self.b.name} card {self.b.index} lent for render'

    def restore(self):
        self.wait('media', self.media_free)
        self.wait('unit transition', lambda: self.settled(lambda unit: not unit.job))
        before = self.observe()
        if before.empty:
            self.save(replace(self.hold, phase='starting'))
            self.request('start', before)
        elif not before.running and before.active not in ('activating', 'active'):
            raise ShipError('unit transition unresolved')

        def ready(unit):
            return unit.running and self.hardware.healthy(self.b) and self.observe() == unit

        self.wait('engine health', lambda: self.settled(ready))
        recorded = self.release()
        return f'restored: {self.b.name} healthy, deliveries released', recorded

    def run(self, action, name, until=None, wait=300):
        if action not in ('start', 'end') or type(wait) is not int or not 1 <= wait <= 86400:
            raise ShipError('use start or end and a wait of 1 to 86400 seconds')
        self.start = action == 'start'
        self.stage = 'declaration'
        self.deadline = self.clock() + wait
        if self.start:
            try:
                expected = datetime.fromisoformat(until)
                if expected.utcoffset() is None or expected.timestamp() <= self.wall():
                    raise ValueError
                self.until = expected.timestamp()
            except (TypeError, ValueError, OverflowError, OSError):
                raise ShipError('start requires --until with a future time and UTC offset') from None
        elif until is not None:
            raise ShipError('--until applies only to start')
        try:
            ship = self.source()
            self.runtime = ship.runtime
            self.b = binding(ship, name)
            with lock(self.runtime):
                self.hold = read(self.runtime)
                self.current()
                if self.start:
                    if self.hold:
                        raise ShipError('render already reserved, do not start another render')
                    return self.stop()
                if not self.hold or self.hold.binding != self.b:
                    raise ShipError('no matching render hold')
                result, recorded = self.restore()
            if not recorded:
                return result + ', deferred daily checks unreadable or not saved'
            from . import daily_render
            try:
                daily_render.wake(ship)
            except (OSError, ShipError, subprocess.SubprocessError):
                # The engine has already been released. The entry remains ready for service startup.
                return result + ', deferred daily check could not start'
            return result
        except ship_locks.Busy:
            raise ShipError('another engine transition is in progress') from None
        except (OSError, ValueError, TypeError, KeyError, TmuxError, subprocess.SubprocessError) as error:
            raise ShipError(f'{self.stage} unconfirmed ({type(error).__name__}), check render status') from None
