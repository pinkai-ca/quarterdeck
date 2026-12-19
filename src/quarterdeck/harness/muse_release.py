"""Dormant, generated Muse release checks. No transport, launcher, pin bootstrap or scheduler.

An already scheduled Look permits one source.discover(prior, remaining=...). The
generated source supplies an explicit comparison with that prior, never a URL
or a native response. source.exact(version, remaining=...) returns a Release,
positive Withdrawn evidence for that version, or no usable evidence. Only
source.open(release, limit=..., remaining=...) supplies a closing byte stream.
The callbacks must enforce the remaining budget even on blocking operations.

Proof callbacks model a single launch. Counting observes startup without input.
The ordinary check observes that same launch again before the one minimal task.
The checked writer must compare the entire prior Default and the remaining
budget atomically, retaining the Receipt under its key. Rollback likewise
compares the entire published Default, even if its bytes were published again.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
import hashlib
import math
import os
from pathlib import Path
import stat
import tempfile
import time
from typing import Callable

from .. import program_bundle, release_chain as chain, release_discovery as discovery, write_bound
from ..post_dir import _rename_noreplace
from ..ship import ProgramPin
from . import muse_program
from .muse import MuseHarness
from .release_sources import wait_end


PROGRAM = 'muse'
STORE = 'muse-watch'
TARGET = 'generated'
ASSURANCE = 'single source, published size and SHA-256 only, no signature or independent source'
HOUR = timedelta(hours=1)
DAY = 24 * HOUR
WINDOW = timedelta(minutes=chain.DEADLINES['verified'])
COMMIT_SECONDS = 10
CHANGED = 'published digest or size changed'
WITHDRAWN = 'withdrawal confirmed'
OUTAGE = 'unable to verify published release'
ROLES = ('security', 'desk')


class Hold(ValueError):
    """Only fixed reasons and validated local identities may reach a status line."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def key_of(value):
    return hashlib.sha256(chain.canonical(value)).hexdigest()


def stamp(at):
    require(isinstance(at, datetime) and at.utcoffset() is not None, 'missing release time')
    return at.astimezone(UTC).isoformat()


def instant(text):
    value = datetime.fromisoformat(text)
    require(stamp(value) == text, 'invalid release time')
    return value


def version_of(version):
    # A bounded local name only. Marker syntax establishes no build precedence.
    require(type(version) is str and chain.VERSION.fullmatch(version) and muse_program.RELEASE.fullmatch(version),
            'unknown Muse version')
    return version


class Budget:
    """Bound a phase by both its original UTC end and elapsed time in this process."""

    def __init__(self, adapter, began):
        self.adapter = adapter
        self.began = began
        self.wall, self.tick = began, None
        self.uncertain = False
        self.first = self.sample()
        self.start = self.tick

    def sample(self):
        # A callback catching a failed remaining() cannot make that clock trustworthy again.
        require(not self.uncertain, 'unconfirmed release clock')
        self.uncertain = True
        now, tick = instant(stamp(self.adapter.now())), self.adapter.monotonic()
        require(type(tick) in (float, int) and math.isfinite(tick), 'invalid elapsed time')
        require(now >= self.wall and (self.tick is None or tick >= self.tick), 'release clock moved backwards')
        self.wall, self.tick = now, tick
        self.uncertain = False
        return now

    def until(self, end):
        now = self.sample()
        return min((end - now).total_seconds(), (end - self.first).total_seconds() - (self.tick - self.start))

    def remaining(self, phase, reserve=0, *, completed=False):
        end = self.began + timedelta(minutes=chain.DEADLINES[phase])
        left = self.until(end) - reserve
        require(left > 0 or completed and left == 0, f'{phase} budget exhausted')
        return left

    def attempt(self, phase, reserve=0):
        seconds = min(self.remaining(phase, reserve), discovery.ATTEMPT_SECONDS)
        stop = self.tick + seconds
        until = self.wall + timedelta(seconds=seconds)

        def left():
            available = self.remaining(phase, reserve)
            seconds = min(stop - self.tick, (until - self.wall).total_seconds(), available)
            require(seconds > 0, 'transfer expired')
            return seconds
        return left


@dataclass(frozen=True)
class Release:
    version: str
    size: int
    sha256: str
    target: str = TARGET
    assurance: str = ASSURANCE

    def __post_init__(self):
        version_of(self.version)
        require(type(self.size) is int and 0 < self.size <= discovery.PROGRAM_BYTES
                and type(self.sha256) is str and chain.DIGEST.fullmatch(self.sha256)
                and self.target == TARGET and self.assurance == ASSURANCE, 'unproved source or release metadata')


@dataclass(frozen=True)
class Listing:
    release: Release
    baseline: Release
    relation: str  # explicitly supplied newer, equal or older


@dataclass(frozen=True)
class Withdrawn:
    version: str


@dataclass(frozen=True)
class Copy:
    release: Release
    bundle: str

    def __post_init__(self):
        require(type(self.release) is Release and type(self.bundle) is str and chain.DIGEST.fullmatch(self.bundle),
                'invalid Muse bundle')

    @classmethod
    def read(cls, data):
        return cls(**dict(data, release=Release(**data['release'])))

    @property
    def artifact(self):
        return chain.Artifact(self.release.version, self.bundle)

    def pin(self, programs):
        root = programs / f'muse-{self.release.version}-{self.release.sha256}'
        return ProgramPin(PROGRAM, root / 'muse', self.bundle, root)

    def verify(self, programs):
        pin = self.pin(programs)
        pin.check_entry()
        require(stat.S_IMODE(pin.bundle.lstat().st_mode) == 0o500 and os.listdir(pin.bundle) == ['muse']
                and pin.path.stat().st_size == self.release.size, 'bundle layout changed')
        with pin.verified().open('rb') as stream:
            require(hashlib.file_digest(stream, 'sha256').hexdigest() == self.release.sha256, 'local digest changed')
        return pin


@dataclass(frozen=True)
class Default:
    copy: Copy
    generation: str

    def __post_init__(self):
        require(type(self.copy) is Copy and type(self.generation) is str and chain.POOL.fullmatch(self.generation),
                'unproved default generation')

    @classmethod
    def read(cls, data):
        return cls(**dict(data, copy=Copy.read(data['copy'])))


def stage(programs, release, source, sync, left, changed):
    """One generated member. Bound and hash the stream before making the file executable."""
    with discovery.directory(programs, 0o700) as parent, tempfile.TemporaryDirectory(dir=programs) as temp:
        folder = Path(temp)
        with discovery.directory(folder, 0o700) as staging:
            path = folder / 'muse'
            with path.open('xb') as output:
                free, total = write_bound.disk_space(output.name)
                require(free - release.size >= write_bound.floor(total), 'insufficient staging space')
                os.posix_fallocate(output.fileno(), 0, release.size)
                left()
                digest = hashlib.sha256()
                size = 0
                with source.open(release, limit=release.size, remaining=left) as stream:
                    while True:
                        left()
                        limit = min(1024 ** 2, release.size - size + 1)
                        block = stream.read(limit)
                        require(type(block) is bytes and len(block) <= limit, 'unbounded stream')
                        if not block:
                            break
                        size += len(block)
                        require(size <= release.size, 'oversized release')
                        output.write(block)
                        digest.update(block)
                require(size == release.size, 'short release')
                if digest.hexdigest() != release.sha256:
                    changed()
                    raise Hold(CHANGED)
                output.flush()
                os.fchmod(output.fileno(), 0o500)
                require(sync(output.fileno()) is not False, 'file sync failed')
            try:
                os.fchmod(staging.fd, 0o500)
                require(sync(staging.fd) is not False, 'staging sync failed')
                with path.open('rb') as stream:
                    require(hashlib.file_digest(stream, 'sha256').hexdigest() == release.sha256,
                            'staging digest mismatch')
                require(os.listdir(staging.fd) == ['muse'], 'unexpected bundle members')
                copy = Copy(release, program_bundle.bundle_digest(folder, 'muse'))
                pin = copy.pin(programs)
                left()
                require(os.path.samestat(folder.lstat(), os.fstat(staging.fd))
                        and os.path.samestat(programs.lstat(), os.fstat(parent.fd)), 'staging folder changed')
                try:
                    _rename_noreplace(folder.name, pin.bundle.name, parent.fd, parent.fd)
                except FileExistsError:
                    os.fchmod(staging.fd, 0o700)
                    copy.verify(programs)
            except BaseException:
                os.fchmod(staging.fd, 0o700)
                raise
            require(sync(parent.fd) is not False, 'programs sync failed')
            copy.verify(programs)
            left()
            return copy


def save(place, name, data, *, new=False):
    chain._durable(place, name, dict(state=data, digest=key_of([name, data])), exclusive=new)


def read(place, name):
    saved = chain._read_json(place / name)
    require(type(saved) is dict and set(saved) == {'state', 'digest'} and type(saved['state']) is dict
            and saved['digest'] == key_of([name, saved['state']]), 'unreadable Muse release state')
    return saved['state']


def ownership(owner):
    def starts(pid):
        start = chain.process_start(pid)
        if start is None:
            try:
                os.stat(f'/proc/{pid}')
            except FileNotFoundError:
                return None
            raise PermissionError
        return start

    if not chain._valid_owner(owner) or not chain.TOKEN.fullmatch(owner['token']):
        return 'unknown'
    return chain._owner_state(owner, chain.current_owner(), starts)


@dataclass(frozen=True)
class First:
    release: Release
    prior: Default
    look: str
    sight: str

    def __post_init__(self):
        look = instant(self.look)
        require(look <= instant(self.sight) < look + WINDOW, 'invalid first sight time')

    @classmethod
    def read(cls, place, version):
        data = read(place, version_of(version) + '.first')
        first = cls(**dict(data, release=Release(**data['release']), prior=Default.read(data['prior'])))
        require(first.release.version == version and version != first.prior.copy.release.version,
                'different first reading')
        known = dict(release=asdict(first.release), look=first.look, sight=first.sight)
        require(read(place, version + '.known') == known, 'first sight changed')
        return first

    @property
    def due(self):
        # Shared chain deadlines and recovery always start from the original reservation.
        return wait_end(PROGRAM, instant(self.look))

    @property
    def eligible(self):
        # Discovery consumes part of the original verification window, never extends it.
        return instant(self.sight) + DAY


@dataclass(frozen=True)
class Window:
    """A transfer or proof cut in 'checking' or 'started' is never an unspent miss."""

    first: First
    bundle: str
    identity: str
    phase: str = 'waiting'
    owner: dict | None = None
    schedule: str | None = None
    started: str | None = None

    @property
    def version(self):
        return self.first.release.version

    @property
    def copy(self):
        return Copy(self.first.release, self.bundle)

    @property
    def look(self):
        return chain.Look(instant(self.first.look), self.first.due, instant(self.schedule) if self.schedule else None)

    @classmethod
    def read(cls, place, version):
        first = First.read(place, version)
        data = read(place, version + '.window')
        require(data['first'] == asdict(first), 'first reading changed')
        window = cls(**dict(data, first=first))
        require(chain.DIGEST.fullmatch(window.bundle) and chain.DIGEST.fullmatch(window.identity)
                and window.phase in ('waiting', 'acquired', 'checking', 'ready', 'started', 'blocked')
                and (window.owner is None if window.phase in ('waiting', 'blocked')
                     else chain._valid_owner(window.owner))
                and (window.started is not None) == (window.phase == 'started'), 'invalid source window')
        if window.schedule is not None:
            require(instant(window.schedule) >= first.due + WINDOW, 'early recovery')
        if window.started is not None:
            origin = window.look.recovery_at or first.due
            require(max(origin, first.eligible) <= instant(window.started) < origin + WINDOW, 'invalid test start')
        return window

    def save(self, place, *, new=False):
        save(place, self.version + '.window', asdict(self), new=new)

    def check(self, place):
        require(Window.read(place, self.version) == self, 'source claim changed')
        require(self.version + '.change' not in os.listdir(place), 'previous source change')
        if self.schedule:
            require(read(place, 'daily')['look'] == self.schedule, 'daily reservation changed')

    def unspent(self, runtime, place):
        names = os.listdir(place)
        require(all(self.version + ext not in names for ext in ('.started', '.intent', '.watch', '.change')),
                'source already spent or changed')
        with chain._locked(runtime, PROGRAM) as journal:
            require(journal is not None and chain._read(journal, PROGRAM, self.bundle) is None
                    and not chain._completions_left(journal, self.bundle), 'existing or unknown chain attempt')

    def can_miss(self, at):
        return (self.schedule is None and at >= self.first.due + WINDOW
                and (self.phase == 'waiting'
                     or self.phase in ('acquired', 'ready') and ownership(self.owner) == 'gone'))


def confirmed_recovery(runtime, look, identity):
    """No fresh clock from a timestamp alone. The exact daily candidate must be in flight."""
    try:
        version = identity['candidate']['version']
        with chain._locked(runtime, STORE, create=False) as place:
            if place is None:
                return False
            window = Window.read(place, version)
            window.check(place)
            return (window.phase == 'started' and window.schedule is not None and look == window.look
                    and key_of(identity) == window.identity and ownership(window.owner) == 'alive'
                    and read(place, version + '.started') == asdict(window))
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return False


def _screen(launch, token):
    # Both tokens are issued by the chain. A cached observation from the
    # counted phase cannot authorize even the same launch's ordinary input.
    return dict(launch=launch, observation=token, model=MuseHarness.check_model, effort=MuseHarness.check_effort,
                contributor_mode='off')


def _counted(claim):
    return dict(claim=claim, startup=_screen(claim['token'], claim['token']))


def _ordinary(claim, counted):
    launch = counted['claim']['token']
    return dict(claim=claim, counted=counted, screen=_screen(launch, claim['token']),
                result=dict(launch=launch, model=MuseHarness.check_model, task=MuseHarness.minimal_check_task,
                            ended_turns=1, proof_file=True))


def _verdict(claim, proof, expected):
    if not chain._same(proof, expected):
        return dict(outcome='incomplete', claim=None, sha256=None)
    return dict(outcome='passed', claim=claim, sha256=key_of(proof))


def verify_counted(claim, proof):
    if claim['phase'] != 'counted':
        return dict(outcome='incomplete', claim=None, sha256=None)
    return _verdict(claim, proof, _counted(claim))


def verify_ordinary(claim, proof, counted):
    prior = counted['claim']
    if (prior['phase'] != 'counted' or claim['phase'] != 'ordinary' or prior['token'] == claim['token']
            or counted['outcome'] != 'passed' or counted['sha256'] != key_of(_counted(prior))
            or any(prior[k] != claim[k] for k in ('candidate', 'pool', 'commit', 'tree', 'day', 'contract'))):
        return dict(outcome='incomplete', claim=None, sha256=None)
    return _verdict(claim, proof, _ordinary(claim, counted))


def proved(check, pin, guard):
    """The generated input callback is reachable only after two positive, fresh observations."""
    def count(claim):
        guard('counted')
        token = claim['token']
        seen = check.launch(pin, token, model=MuseHarness.check_model, effort=MuseHarness.check_effort)
        guard('counted')
        return dict(claim=claim, startup=seen)

    def ordinary(claim, counted):
        guard('checked')
        expected = _ordinary(claim, counted)
        require(verify_ordinary(claim, expected, counted)['outcome'] == 'passed', 'counted launch changed')
        launch = counted['claim']['token']
        seen = check.observe(launch, claim['token'])
        require(chain._same(seen, expected['screen']), 'current launch contributor mode unproved')
        guard('checked')
        result = check.submit(launch, MuseHarness.minimal_check_task)
        guard('checked', completed=True)
        return dict(claim=claim, counted=counted, screen=seen, result=result)

    return chain.Proved(count, ordinary, verify_counted, verify_ordinary)


@dataclass(frozen=True)
class Receipt:
    key: str
    prior: Default
    current: Default
    published_at: datetime


@dataclass(frozen=True)
class Intent:
    window: str
    proof: str
    prepared: str

    @property
    def key(self):
        return key_of(asdict(self))

    @classmethod
    def read(cls, place, window):
        intent = cls(**read(place, window.version + '.intent'))
        require(window.phase == 'started' and read(place, window.version + '.started') == asdict(window)
                and intent.window == key_of(asdict(window)) and chain.DIGEST.fullmatch(intent.proof)
                and instant(intent.prepared) >= instant(window.started), 'invalid publication intent')
        return intent


@dataclass(frozen=True)
class Watch:
    key: str
    generation: str
    published: str
    due: str
    failures: int = 0
    stopped: bool = False

    @property
    def end(self):
        return instant(self.published) + DAY

    @classmethod
    def read(cls, place, window, intent):
        watch = cls(**read(place, window.version + '.watch'))
        require(watch.key == intent.key and chain.POOL.fullmatch(watch.generation)
                and watch.generation != window.first.prior.generation
                and instant(intent.prepared) <= instant(watch.published) < instant(watch.due)
                and type(watch.failures) is int and watch.failures >= 0 and type(watch.stopped) is bool,
                'invalid publication watch')
        return watch


@dataclass(frozen=True)
class Notice:
    """An observed change blocks admission forever. A watch may owe restoration as well as delivery."""

    version: str
    reason: str
    at: str
    pending: tuple = ROLES
    restored: bool = False

    @property
    def name(self):
        return self.version + ('.outage' if self.reason == OUTAGE else '.change')

    @classmethod
    def read(cls, place, name):
        data = read(place, name)
        note = cls(**dict(data, pending=tuple(data['pending'])))
        version_of(note.version)
        instant(note.at)
        require(note.name == name and note.reason in (CHANGED, WITHDRAWN, OUTAGE)
                and set(note.pending) <= set(ROLES) and type(note.restored) is bool, 'invalid release notice')
        return note

    def enqueue(self, place):
        try:
            save(place, self.name, asdict(self), new=True)
        except FileExistsError:
            pass

    def deliver(self, place, adapter):
        note = self
        key = key_of([PROGRAM, self.name, self.reason, self.at])
        for role in self.pending:
            try:
                sent = adapter.alarm(role, key, self.version, self.reason)
            except Exception:
                sent = False
            if sent is True:
                note = replace(note, pending=tuple(r for r in note.pending if r != role))
                save(place, self.name, asdict(note))
        status = self.reason + (', alarm pending' if note.pending else '')
        if self.reason == OUTAGE or self.restored or self.version + '.intent' not in os.listdir(place):
            return status
        try:
            window = Window.read(place, self.version)
            intent = Intent.read(place, window)
            watch = adapter._watch(place, window, intent)
            if not instant(watch.published) <= instant(self.at) < watch.end:
                return status + ', outside watch'
            expected = Default(window.copy, watch.generation)
            current = adapter.active()
            require(type(current) is Default, 'unknown active generation')
            if current == expected:
                prior = window.first.prior
                prior.copy.verify(adapter.programs)
                require(adapter.rollback(expected, prior, key=key) is True, 'restore unconfirmed')
                current = adapter.active()
                require(type(current) is Default and current.copy == prior.copy, 'restore readback failed')
                status += ', restored'
            else:
                status += ', superseded'
        except Exception:
            return status + ', restore pending'
        save(place, self.name, asdict(replace(note, restored=True)))
        return status


@contextmanager
def checked(reason):
    try:
        yield
    except Hold:
        raise
    except Exception:
        raise Hold(reason) from None


@dataclass
class Adapter:
    runtime: Path
    source: object
    sync: Callable
    check: object
    active: Callable
    publish: Callable
    receipt: Callable
    rollback: Callable
    alarm: Callable
    now: Callable
    monotonic: Callable = time.monotonic

    @property
    def programs(self):
        return self.runtime / 'programs'

    @contextmanager
    def _lock(self, original=None):
        with chain._locked(self.runtime, STORE, create=original is None) as place:
            require(place is not None, 'Muse route busy')
            require(original is None or place.identity == original.identity, 'release folder changed')
            yield place

    def _changed(self, original, version, reason):
        # Preserve the observation even if the lock for delivery is busy.
        note = Notice(version, reason, stamp(self.now()))
        note.enqueue(original)
        with self._lock(original) as place:
            status = Notice.read(place, note.name).deliver(place, self)
        raise Hold(status)

    def _exact(self, original, release, left):
        left()
        value = self.source.exact(release.version, remaining=left)
        left()  # late evidence cannot establish a withdrawal or change either
        if type(value) is Withdrawn and value.version == release.version:
            self._changed(original, release.version, WITHDRAWN)
        require(type(value) is Release and value.version == release.version, 'exact release unavailable')
        if value != release:
            self._changed(original, release.version, CHANGED)

    def _reserve(self, budget):
        """Reserve the next daily opportunity before discovery, even if discovery then fails."""
        look = stamp(budget.began)
        with self._lock() as place:
            try:
                previous = read(place, 'daily')
                require(instant(previous['look']).date() < budget.began.date(), 'daily look already used')
                previous_look = instant(previous['look'])
                failures = previous['failures']
                require(type(failures) is int and failures >= 0, 'invalid daily history')
            except FileNotFoundError:
                previous_look = None
                failures = 0
            reservation = dict(look=look, failures=failures + 1)
            for name in sorted(os.listdir(place)):
                if not name.endswith('.window'):
                    continue
                window = Window.read(place, name[:-7])
                if window.can_miss(budget.began) and window.version + '.change' not in os.listdir(place):
                    try:
                        require(previous_look is None or previous_look < window.first.due + WINDOW,
                                'first recovery opportunity already passed')
                        window.unspent(self.runtime, place)
                    except Hold:
                        # Even doubt about the spend closes this opportunity.
                        # A later look must never grant a new clock for it.
                        replace(window, phase='blocked', owner=None, schedule=look).save(place)
                        continue
                    replace(window, phase='waiting', owner=None, schedule=look).save(place)
            save(place, 'daily', reservation)
            return place, reservation

    def daily(self, look, route, code, pool):
        with checked('daily release unavailable'):
            require(look.wait_until is None and look.recovery_at is None and route.program == PROGRAM
                    and route.ordinary, 'ordinary daily Muse look required')
            budget = Budget(self, instant(stamp(look.at)))
            budget.remaining('verified')
            original, reservation = self._reserve(budget)
            try:
                with checked('source or staging unavailable'):
                    status = self._daily(original, reservation, budget, route, dict(code), pool)
            except Hold as error:
                if reservation['failures'] > 1:
                    raise Hold(f'repeated daily failure, {error}') from None
                raise
            with self._lock(original) as place:
                require(read(place, 'daily') == reservation, 'daily reservation changed')
                save(place, 'daily', dict(reservation, failures=0))
            return f'{status}. {ASSURANCE}'

    def _remember(self, original, release, look, sight=None):
        # Retain even an older or equal version's published digest. Another
        # generation may be current when that exact version is next seen.
        name = release.version + '.known'
        try:
            save(original, name, dict(release=asdict(release), look=look, sight=sight), new=True)
        except FileExistsError:
            known = read(original, name)
            if Release(**known['release']) != release:
                self._changed(original, release.version, CHANGED)
            instant(known['look'])
            return known['look']
        return look

    def _daily(self, original, reservation, budget, route, code, pool):
        prior = self.active()
        require(type(prior) is Default, 'missing verified prior')
        prior.copy.verify(self.programs)
        baseline = prior.copy.release
        self._remember(original, baseline, reservation['look'])
        left = budget.attempt('verified')
        left()
        listing = self.source.discover(baseline, remaining=left)
        require(type(listing) is Listing and type(listing.release) is Release, 'no usable listing')
        release = listing.release
        version = release.version
        # Timestamp a usable source response only after validating its budget.
        # Compare a known digest before any ordering or eligibility shortcut.
        left()
        sight = stamp(budget.wall)
        original_look = self._remember(original, release, reservation['look'], sight)
        try:
            first = First.read(original, version)
        except FileNotFoundError:
            first = None
        if (first and first.release != release) or (baseline.version == version and release != baseline):
            self._changed(original, version, CHANGED)
        left()
        require(listing.baseline == baseline and listing.relation in ('older', 'equal', 'newer')
                and (listing.relation == 'equal') == (baseline.version == version), 'unproved version order')
        if listing.relation != 'newer':
            return f'{version} {listing.relation}, default unchanged'
        with self._lock(original) as place:
            require(read(place, 'daily') == reservation, 'daily reservation changed')
            require(version + '.change' not in os.listdir(place), 'previous source change')
            if first is None:
                require(original_look == reservation['look'], 'earlier sighting without a verified candidate')
                first = First(release, prior, original_look, sight)
                save(place, version + '.first', asdict(first), new=True)
                existing = None
            else:
                require(first.prior == prior, 'prior generation changed')
                require(version + '.window' in os.listdir(place), 'earlier staging incomplete')
                existing = Window.read(place, version)
                if existing.schedule != reservation['look'] or existing.phase != 'waiting':
                    return self._status(existing)[1]
        if existing:
            return self._acquire(original, version, route, code, pool, daily=budget)
        copy = stage(self.programs, release, self.source, self.sync, budget.attempt('verified'),
                     lambda: self._changed(original, version, CHANGED))
        identity = self._identity(route, code, pool, prior, copy)
        window = Window(first, copy.bundle, key_of(identity))
        with self._lock(original) as place:
            require(read(place, 'daily') == reservation and First.read(place, version) == first
                    and self.active() == prior, 'daily claim or prior changed')
            window.unspent(self.runtime, place)
            budget.remaining('verified')
            window.save(place, new=True)
        return self._status(window)[1]

    def _staged(self, copy):
        return chain.Staged(TARGET, copy.pin(self.programs).program_path, key_of(asdict(copy.release)))

    def _identity(self, route, code, pool, prior, copy):
        require(MuseHarness.check_model == 'muse-wonder-1.0' and MuseHarness.check_effort == 'minimal'
                and MuseHarness.minimal_check_task == 'Write OK to proof.txt.', 'unreviewed Muse check')
        require(route.program == PROGRAM and route.ordinary and chain._valid_code(code)
                and type(pool) is str and chain.POOL.fullmatch(pool), 'invalid ordinary Muse identity')
        return chain.identity_of(route, candidate=copy.artifact, baseline=prior.copy.artifact,
                                 code=code, pool=pool, staged=self._staged(copy))

    def _status(self, window):
        due = window.first.eligible
        now = self.now()
        require(now >= instant(window.first.sight), 'clock before first sight')
        status = window.phase
        if window.schedule:
            status = f'{status}, missed, reservation {window.schedule}'
        elif window.can_miss(now):
            status = 'missed, awaiting next daily look'
        elif window.phase == 'waiting':
            status = f'waiting 24 hours from {window.first.sight} until {stamp(due)}'
            return window.version, status, stamp(due)
        return window.version, status, None

    def continue_wait(self, version, route, code, pool):
        """Only resume a named waiting copy. A late caller cannot supply a recovery clock."""
        with checked('release continuation unavailable'):
            version_of(version)
            return self._acquire(None, version, route, dict(code), pool)

    def _acquire(self, original, version, route, code, pool, *, daily=None):
        owner = None
        try:
            with self._lock(original) as place:
                original = place
                window = Window.read(place, version)
                window.check(place)
                window.unspent(self.runtime, place)
                identity = self._identity(route, code, pool, window.first.prior, window.copy)
                require(key_of(identity) == window.identity, 'release identity changed')
                due = window.first.due
                if daily is None:
                    require(window.phase == 'waiting' and window.schedule is None, 'continuation unavailable')
                    now = self.now()
                    require(now >= instant(window.first.sight), 'clock before first sight')
                    if now < window.first.eligible:
                        return self._status(window)[1]
                    require(now < due + WINDOW, 'missed, awaiting next scheduled daily look')
                    budget = Budget(self, due)
                    require(budget.first >= now, 'release clock moved backwards')
                else:
                    require(window.schedule == stamp(daily.began) and window.phase == 'waiting',
                            'recovery not reserved')
                    budget = daily
                budget.remaining('verified')
                require(budget.wall >= window.first.eligible, 'first sight wait incomplete')
                owner = chain._owned(chain.current_owner())
                window = replace(window, phase='acquired', owner=owner)
                window.save(place)
            return self._finish(original, window, route, code, pool, identity, budget)
        finally:
            if owner is not None:
                chain._release(owner['token'])

    def _finish(self, original, window, route, code, pool, identity, budget):
        prior, copy = window.first.prior, window.copy
        version = window.version

        def pair():
            require(self.active() == prior, 'prior generation changed')
            prior.copy.verify(self.programs)
            return copy.verify(self.programs)

        def transition(phase):
            with self._lock(original) as place:
                window.check(place)
                window.unspent(self.runtime, place)
                budget.remaining('verified')
                updated = replace(window, phase=phase)
                if phase == 'started':
                    updated = replace(updated, started=stamp(budget.wall))
                    save(place, version + '.started', asdict(updated), new=True)
                updated.save(place)
                return updated

        # A cut during verification has an unknown outcome. Only a proved exit
        # before that check, or after a complete check but before start, can recover.
        window = transition('checking')
        pair()
        self._exact(original, copy.release, budget.attempt('verified'))
        window = transition('ready')
        window = transition('checking')
        budget.sample()
        before = budget.tick
        self._exact(original, copy.release, budget.attempt('verified'))
        pin = pair()
        budget.sample()
        duration = budget.tick - before
        window = transition('started')

        def guard(phase, *, completed=False):
            with self._lock(original) as place:
                window.check(place)
                require(read(place, version + '.started') == asdict(window), 'test start changed')
            pair()
            budget.remaining(phase, completed=completed)

        proof = proved(self.check, pin, guard)
        for phase, expected in (('verified', chain.REHEARSED), ('rehearsed', chain.QUALIFIED),
                                ('counted', chain.COUNTED)):
            guard(phase)
            step = chain.advance(self.runtime, route, candidate=copy.artifact, baseline=prior.copy.artifact,
                                 code=code, look=window.look, rehearse=self.check.rehearse,
                                 report=self.check.report, proved=proof, pool=pool, staged=self._staged(copy),
                                 entry='daily', now=budget.sample)
            require(step.action == expected, 'ordinary Muse proof held')
        budget.remaining('checked', completed=True)
        record = chain._validate(vars(step.record), PROGRAM, copy.bundle)
        self._validate(record, window, identity)
        digest = key_of(vars(record))

        def remaining():
            return budget.remaining('published')

        require(remaining() > duration + COMMIT_SECONDS, 'no time for final check and commit')
        self._exact(original, copy.release, budget.attempt('published', COMMIT_SECONDS))
        guard('published')
        with self._lock(original) as place:
            window.check(place)
            require(read(place, version + '.started') == asdict(window)
                    and key_of(vars(record)) == digest
                    and key_of(vars(chain.read(self.runtime, PROGRAM, copy.bundle))) == digest,
                    'test evidence changed')
            require(remaining() > COMMIT_SECONDS, 'no commit margin')
            intent = Intent(key_of(asdict(window)), digest, stamp(budget.wall))
            save(place, version + '.intent', asdict(intent), new=True)
            require(self.active() == prior and remaining() > COMMIT_SECONDS, 'prior changed or no commit margin')
            result = self.publish(prior, copy, key=intent.key, remaining=remaining)
            watch = self._watch(place, window, intent, result=result)
            require(self.active() == Default(copy, watch.generation), 'default readback mismatch')
            copy.verify(self.programs)
            remaining()
            require(instant(watch.published) < record.deadline('published'), 'late publication')
        return f'{version} published, watching until {stamp(watch.end)}'

    def _validate(self, record, window, identity):
        rehearsal, counted, ordinary = (instant(record.spend[name]['at'])
                                        for name in ('rehearsal', 'counted', 'ordinary'))
        require(record.stage == chain.COUNTED and record.identity == identity
                and record.look_at == window.first.look and record.wait_until == stamp(window.first.due)
                and record.recovery_at == window.schedule
                and all(record.spend[phase]['entry'] == 'daily' for phase in ('counted', 'ordinary'))
                and instant(window.started) <= rehearsal < record.deadline('verified')
                and rehearsal <= counted <= record.deadline('rehearsed')
                and counted <= ordinary <= record.deadline('counted') and ordinary <= self.now(),
                'ordinary proof mismatch')
        retained = chain.counted_of(record)
        require(verify_counted(chain.claim_of(record, 'counted'), record.counted_result['proof']) == retained
                and verify_ordinary(chain.claim_of(record, 'ordinary'), record.ordinary_result['proof'], retained)
                == {k: record.ordinary_result[k] for k in retained}, 'Muse evidence changed')

    def _watch(self, place, window, intent, *, result=None):
        """A missing acknowledgement permits lookup only, never a second publish."""
        name = window.version + '.watch'
        if name in os.listdir(place):
            return Watch.read(place, window, intent)
        receipt = self.receipt(intent.key)
        require(type(receipt) is Receipt and (result is None or result == receipt) and receipt.key == intent.key
                and receipt.prior == window.first.prior and type(receipt.current) is Default
                and receipt.current.copy == window.copy and receipt.current.generation != receipt.prior.generation
                and receipt.published_at.utcoffset() == timedelta(0)
                and instant(intent.prepared) <= receipt.published_at <= self.now(), 'publication unconfirmed')
        watch = Watch(intent.key, receipt.current.generation, stamp(receipt.published_at),
                      stamp(receipt.published_at + HOUR))
        save(place, name, asdict(watch), new=True)
        return watch

    def _tick(self, place, window, watch):
        version = window.version
        now = instant(stamp(self.now()))
        published = instant(watch.published)
        require(now >= published, 'clock before publication')
        due = instant(watch.due)
        if watch.stopped or version + '.change' in os.listdir(place):
            return version, 'watch stopped', None
        if now >= watch.end:
            if watch.failures or due < watch.end:
                Notice(version, OUTAGE, stamp(now)).enqueue(place)
            save(place, version + '.watch', asdict(replace(watch, stopped=True)))
            return version, 'watch ended', None
        if now < due:
            return version, OUTAGE if watch.failures else 'watching', watch.due

        # Claim this hour first. An interrupted read is an outage until proved otherwise.
        hour = (now - published) // HOUR
        next_due = published + (hour + 1) * HOUR
        name = version + '.watch'
        attempted = replace(watch, due=stamp(next_due), failures=watch.failures + 1)
        save(place, name, asdict(attempted))
        until = min(now + timedelta(seconds=30), watch.end)

        def left():
            seconds = budget.until(until)
            require(seconds > 0, 'hourly reading expired')
            return seconds

        try:
            budget = Budget(self, now)
            left()
            seen = self.source.exact(version, remaining=left)
            left()  # both clocks must still be inside the shorter of the attempt and the watch
            require(type(seen) in (Release, Withdrawn) and seen.version == version, OUTAGE)
        except Exception:
            if attempted.failures >= 2:
                Notice(version, OUTAGE, stamp(now)).enqueue(place)
            delay = 2 ** min(attempted.failures - 1, 2)
            deferred = replace(attempted, due=stamp(min(watch.end, published + (hour + delay) * HOUR)))
            save(place, name, asdict(deferred))
            return version, OUTAGE, deferred.due
        if seen != window.first.release:
            reason = WITHDRAWN if type(seen) is Withdrawn else CHANGED
            Notice(version, reason, stamp(budget.wall)).enqueue(place)
            return version, reason, None
        save(place, name, asdict(replace(attempted, failures=0)))
        return version, 'unchanged', attempted.due

    def resume(self):
        """One pass over pending work. Nothing here discovers, tests or publishes."""
        results = []
        with self._lock() as place:
            for name in sorted(os.listdir(place)):
                if not name.endswith('.window'):
                    continue
                try:
                    window = Window.read(place, name[:-7])
                    if window.version + '.intent' in os.listdir(place):
                        intent = Intent.read(place, window)
                        watch = self._watch(place, window, intent)
                        results.append(self._tick(place, window, watch))
                    elif window.version + '.change' not in os.listdir(place):
                        results.append(self._status(window))
                except Exception:
                    results.append((None, 'release or publication unconfirmed', None))
            for name in sorted(os.listdir(place)):
                if name.endswith(('.change', '.outage')):
                    try:
                        note = Notice.read(place, name)
                        results.append((note.version, note.deliver(place, self), None))
                    except Exception:
                        results.append((None, 'notice pending', None))
        return results
