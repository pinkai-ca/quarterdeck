"""Dormant Grok Build release route. No transport, launcher, scheduler or default writer.

The daily dispatcher owns the original Look. Daily discovery stages only.
At the fixed wait end the caller supplies the saved version to continue_wait.
A transfer supplies a closing response
with status, url, raw header pairs and read(n). It must enforce the supplied limits
(including the deadline on blocking I/O), verify TLS and expose unmodified bytes.
The proof owner enforces the chain's phase limits and calls start immediately
before the first test. Publication and rollback are keyed atomic comparisons of
the complete expected pin. Publication checks remaining again at commit and
retains its Receipt for read-only lookup even if the reply is lost. Rollback
also compares its generation, including when identical bytes were republished.
"""

import base64
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import Callable

from .. import program_bundle, release_chain as chain, release_discovery as discovery, write_bound
from ..post_dir import _rename_noreplace
from ..ship import ProgramPin, ShipError
from .release_sources import wait_end


ORIGIN = 'https://x.ai/cli/'
TARGET = 'linux-x86_64'
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}')
ASSURANCE = 'x.ai only, local SHA-256, no publisher signature or independent checksum'
COMMIT_SECONDS = 10
HOUR = timedelta(hours=1)
DAY = 24 * HOUR
RECIPIENTS = ('security', 'desk')  # roles, resolved by the supplied alarm sender
MISSING = 'version missing on reread'
CHANGED_BYTES = 'published SHA-256 changed'
CHANGED_HEADERS = 'published metadata changed'


class Hold(ValueError):
    """A fixed, reportable reason. Never include source text or callback exceptions."""


class Changed(Hold):
    pass


def require(ok, reason):
    if not ok:
        raise Hold(reason)


def version_of(text):
    require(isinstance(text, str) and VERSION.fullmatch(text), 'invalid Grok version')
    return tuple(map(int, text.split('.')))


def entry(version):
    version_of(version)
    return f'grok-{version}-{TARGET}'


def parse_stable(data):
    require(0 < len(data) <= discovery.METADATA_BYTES and data.isascii(), 'invalid stable metadata')
    version = data.partition(b'\n')[0].decode('ascii').strip()
    version_of(version)
    return version


def stamp(at):
    require(isinstance(at, datetime) and at.utcoffset() is not None, 'missing release time')
    return at.astimezone(UTC).isoformat()


def instant(text):
    value = datetime.fromisoformat(text)
    require(stamp(value) == text, 'invalid release time')
    return value


class Budget:
    """An absolute phase end clipped by elapsed time, including callback and commit time."""

    def __init__(self, adapter, began):
        self.adapter = adapter
        self.began = began
        self.first = self.wall = adapter.now()
        self.start = self.tick = adapter.monotonic()
        require(self.first >= began, 'future look')

    def remaining(self, phase, reserve=0, *, completed=False):
        end = self.began + timedelta(minutes=chain.DEADLINES[phase])
        now, tick = self.adapter.now(), self.adapter.monotonic()
        require(now >= self.wall and tick >= self.tick, 'release clock moved backwards')
        self.wall, self.tick = now, tick
        wall = (end - now).total_seconds()
        elapsed = tick - self.start
        left = min(wall, (end - self.first).total_seconds() - elapsed) - reserve
        require(left > 0 or completed and left == 0, f'{phase} budget exhausted')
        return left

    def attempt(self, phase, reserve=0):
        stop = self.adapter.monotonic() + discovery.ATTEMPT_SECONDS

        def left():
            seconds = min(stop - self.adapter.monotonic(), self.remaining(phase, reserve))
            require(seconds > 0, 'transfer expired')
            return seconds
        return left


@dataclass(frozen=True)
class Headers:
    length: int
    etag: str
    md5: str

    def __post_init__(self):
        require(type(self.length) is int and 0 <= self.length < 10 ** 19
                and re.fullmatch(r'(?:W/)?"[!#-~]{1,256}"', self.etag)
                and re.fullmatch(r'[a-zA-Z0-9+/]{22}==', self.md5)
                and base64.b64encode(base64.b64decode(self.md5)).decode() == self.md5,
                'incomplete binary headers')


def headers(response):
    values = {}
    size = 0
    for name, value in response.headers:
        size += len(name) + len(value) + 4
        require(size <= discovery.METADATA_BYTES and name.isascii() and value.isascii(), 'invalid headers')
        name = name.lower()
        if name in ('digest', 'content-digest', 'signature', 'x-checksum-sha256'):
            raise Hold('new publisher proof requires review')
        if name in ('content-length', 'etag', 'content-encoding', 'x-goog-hash'):
            require(name not in values or name == 'x-goog-hash', 'ambiguous headers')
            values[name] = values.get(name, '') + (',' if name in values else '') + value.strip()
    length = values.get('content-length', '')
    hashes = [part.strip()[4:] for part in values.get('x-goog-hash', '').split(',')
              if part.strip().startswith('md5=')]
    require(re.fullmatch('0|[1-9][0-9]{0,18}', length) and len(hashes) == 1
            and values.get('content-encoding', 'identity') == 'identity', 'incomplete binary headers')
    return Headers(int(length), values.get('etag', ''), hashes[0])


def request(transfer, method, url, limit, left):
    left()
    return transfer(method, url, limit=limit, remaining=left, redirects=False, proxies=False, credentials=False,
                    header_limit=discovery.METADATA_BYTES)


def chunks(response, limit, left):
    count = 0
    while True:
        left()
        block = response.read(min(1024 ** 2, limit + 1 - count))
        left()
        require(type(block) is bytes, 'incomplete response')
        if not block:
            return
        count += len(block)
        require(count <= limit, 'oversized response')
        yield block


def stable(transfer, left):
    url = ORIGIN + 'stable'
    with request(transfer, 'GET', url, discovery.METADATA_BYTES, left) as response:
        require(response.url == url and response.status == 200, 'stable unavailable')
        return parse_stable(b''.join(chunks(response, discovery.METADATA_BYTES, left)))


@dataclass(frozen=True)
class Copy:
    version: str
    raw: str
    bundle: str | None

    def pin(self, programs):
        name = entry(self.version)
        require(chain.DIGEST.fullmatch(self.raw), 'invalid executable SHA')
        if self.bundle is None:
            return ProgramPin('grok', programs / name, self.raw)
        require(chain.DIGEST.fullmatch(self.bundle), 'invalid bundle SHA')
        root = programs / f'grok-{self.version}-{self.raw}'
        return ProgramPin('grok', root / name, self.bundle, root)

    @property
    def artifact(self):
        return chain.Artifact(self.version, self.bundle or self.raw)


def describe(pin, programs):
    require(isinstance(pin, ProgramPin), 'missing Grok default')
    version = pin.path.name.removeprefix('grok-').removesuffix('-' + TARGET)
    version_of(version)
    path = pin.verified()
    if pin.bundle is None:
        copy = Copy(version, pin.sha256, None)
    else:
        with path.open('rb') as stream:
            copy = Copy(version, hashlib.file_digest(stream, 'sha256').hexdigest(), pin.sha256)
    require(copy.pin(programs) == pin, 'unexpected default identity')
    return copy


def binary(transfer, version, size, left, output=None, expected=None, *, waiting=False):
    url = ORIGIN + entry(version)
    limit = min(4 * size, discovery.PROGRAM_BYTES)
    with request(transfer, 'GET', url, limit, left) as response:
        if waiting and response.url == url and response.status in (404, 410):
            raise Changed(MISSING)
        require(response.url == url and response.status == 200, 'binary unavailable')
        seen = headers(response)
        if expected and seen != expected[0]:
            raise Changed(CHANGED_HEADERS)
        require(size <= 4 * seen.length and seen.length <= limit, 'binary size outside bounds')
        if output is not None:
            free, total = write_bound.disk_space(output.name)
            require(free - seen.length >= write_bound.floor(total), 'insufficient staging space')
            os.posix_fallocate(output.fileno(), 0, seen.length)
        sha = hashlib.sha256()
        md5 = hashlib.md5(usedforsecurity=False)  # only compare the host's object metadata
        length = 0
        for block in chunks(response, seen.length, left):
            length += len(block)
            sha.update(block)
            md5.update(block)
            if output is not None:
                output.write(block)
        require(length == seen.length, 'short binary')
        if expected and expected[1] != sha.hexdigest():
            raise Changed(CHANGED_BYTES)
        require(base64.b64encode(md5.digest()).decode() == seen.md5, 'object hash mismatch')
        return seen, sha.hexdigest()


def stage(programs, version, size, transfer, sync, left, remember):
    name = entry(version)
    with discovery.directory(programs, 0o700) as parent, tempfile.TemporaryDirectory(dir=programs) as temp:
        folder = Path(temp)
        with discovery.directory(folder, 0o700) as staging:
            with (folder / name).open('xb') as output:
                seen, raw = binary(transfer, version, size, left, output)
                remember(seen, raw)
                output.flush()
                os.fchmod(output.fileno(), 0o500)
                require(sync(output.fileno()) is not False, 'file sync failed')
            try:
                os.fchmod(staging.fd, 0o500)
                require(sync(staging.fd) is not False, 'staging sync failed')
                with (folder / name).open('rb') as stream:
                    require(hashlib.file_digest(stream, 'sha256').hexdigest() == raw, 'staging digest mismatch')
                require(os.listdir(staging.fd) == [name], 'unexpected bundle members')
                copy = Copy(version, raw, program_bundle.bundle_digest(folder, name))
                pin = copy.pin(programs)
                left()
                require(os.path.samestat(folder.lstat(), os.fstat(staging.fd))
                        and os.path.samestat(programs.lstat(), os.fstat(parent.fd)), 'staging folder changed')
                try:
                    _rename_noreplace(folder.name, pin.bundle.name, parent.fd, parent.fd)
                except FileExistsError:
                    # Never repair or replace a collision. The fresh download defines
                    # the entire expected bundle, including its path, modes and bytes.
                    os.fchmod(staging.fd, 0o700)
                    require(stat.S_IMODE(pin.bundle.lstat().st_mode) == 0o500
                            and describe(pin, programs) == copy, 'existing staged copy differs')
            except BaseException:
                os.fchmod(staging.fd, 0o700)
                raise
            require(sync(parent.fd) is not False, 'programs sync failed')
            pin.verified()
            return copy, seen


def key_of(value):
    return hashlib.sha256(chain.canonical(value)).hexdigest()


def save_state(place, name, record, *, new=False):
    state = asdict(record)
    chain._durable(place, name, dict(state=state, digest=key_of(state)), exclusive=new)


def read_state(place, name):
    saved = chain._read_json(place / name)
    require(isinstance(saved, dict) and set(saved) == {'state', 'digest'}
            and isinstance(saved['state'], dict) and saved['digest'] == key_of(saved['state']),
            'unreadable Grok release state')
    return saved['state']


@dataclass(frozen=True)
class FirstReading:
    """Immutable even if staging, proof or publication never finishes."""

    target: str
    version: str
    raw: str
    seen: Headers
    prior: Copy
    look: str

    def save(self, place):
        save_state(place, entry(self.version) + '.first', self, new=True)

    @classmethod
    def read(cls, place, version):
        data = read_state(place, entry(version) + '.first')
        first = cls(seen=Headers(**data.pop('seen')), prior=Copy(**data.pop('prior')), **data)
        require(first.version == version and first.target == TARGET and chain.DIGEST.fullmatch(first.raw)
                and version_of(version) > version_of(first.prior.version), 'invalid first reading')
        instant(first.look)
        return first


@dataclass(frozen=True)
class Pending:
    """The staged work is immutable and independent of the rolling daily reservation."""

    first_digest: str
    bundle: str
    identity_digest: str
    due: str

    @classmethod
    def read(cls, place, version):
        first = FirstReading.read(place, version)
        pending = cls(**read_state(place, version + '.wait'))
        require(pending.first_digest == key_of(asdict(first))
                and instant(pending.due) == wait_end('grok', instant(first.look))
                and chain.DIGEST.fullmatch(pending.bundle) and chain.DIGEST.fullmatch(pending.identity_digest),
                'source wait changed')
        return first, pending

    def status(self, first):
        return f'{first.version} waiting 24 hours from {first.look} until {self.due}'

    def check(self, place, first):
        require(Pending.read(place, first.version) == (first, self), 'source wait changed')
        # A later daily comparison may already have observed a change, even if the
        # host now serves the original bytes again. Delivered notices stay on disk.
        names = set(os.listdir(place))
        for reason in (MISSING, CHANGED_BYTES, CHANGED_HEADERS):
            notice = Notice(first.version, first.raw, reason, first.look)
            require(notice.name not in names, 'previous source change')


@dataclass(frozen=True)
class Receipt:
    key: str
    prior: ProgramPin
    candidate: ProgramPin
    generation: str
    published_at: datetime


@dataclass
class Watch:
    """Written before the publisher is called. A missing receipt never authorizes a second call."""

    prior: Copy
    candidate: Copy
    seen: Headers
    look: str
    prepared: str
    proof: str
    published: str | None = None
    generation: str | None = None
    due: str | None = None
    confirm: str | None = None
    failures: int = 0
    stopped: bool = False

    @property
    def key(self):
        return key_of([asdict(self.prior), asdict(self.candidate), asdict(self.seen),
                       self.look, self.prepared, self.proof])

    def save(self, place, *, new=False):
        save_state(place, self.candidate.version + '.watch', self, new=new)

    @classmethod
    def read(cls, place, version):
        version_of(version)
        data = read_state(place, version + '.watch')
        watch = cls(Copy(**data.pop('prior')), Copy(**data.pop('candidate')), Headers(**data.pop('seen')), **data)
        require(FirstReading.read(place, version)
                == FirstReading(TARGET, version, watch.candidate.raw, watch.seen, watch.prior, watch.look),
                'watch differs from first reading')
        require(watch.candidate.version == version and watch.candidate.bundle
                and version_of(version) > version_of(watch.prior.version) and chain.DIGEST.fullmatch(watch.proof)
                and instant(watch.prepared) >= instant(watch.look)
                and type(watch.stopped) is bool and type(watch.failures) is int and watch.failures >= 0,
                'invalid watch')
        if watch.published:
            require(isinstance(watch.generation, str) and chain.POOL.fullmatch(watch.generation)
                    and instant(watch.published) >= instant(watch.prepared)
                    and instant(watch.due) > instant(watch.published),
                    'invalid publication time')
        return watch

    def start(self, place, receipt, adapter):
        require(isinstance(receipt, Receipt) and receipt.key == self.key
                and receipt.prior == self.prior.pin(adapter.programs)
                and receipt.candidate == self.candidate.pin(adapter.programs)
                and isinstance(receipt.generation, str) and chain.POOL.fullmatch(receipt.generation)
                and isinstance(receipt.published_at, datetime) and receipt.published_at.utcoffset() == timedelta(0),
                'publication unconfirmed')
        at = receipt.published_at
        require(instant(self.prepared) <= at <= adapter.now(), 'invalid commit receipt')
        self.generation = receipt.generation
        self.published = stamp(at)
        self.due = stamp(at + HOUR)
        self.save(place)

    def active(self, now):
        return (self.published and not self.stopped
                and instant(self.published) <= now < instant(self.published) + DAY)


@dataclass
class Notice:
    """Each recipient acknowledges its own durable key, independently of restoration."""

    version: str
    digest: str
    reason: str
    detected: str
    watch: str | None = None
    generation: str | None = None
    pending: list = field(default_factory=lambda: list(RECIPIENTS))
    restore: bool = False

    @property
    def name(self):
        return key_of([self.version, self.digest, self.reason, self.watch, self.generation]) + '.alarm'

    @classmethod
    def read(cls, place, name):
        notice = cls(**read_state(place, name))
        version_of(notice.version)
        require(name == notice.name and chain.DIGEST.fullmatch(notice.digest)
                and set(notice.pending) <= set(RECIPIENTS) and type(notice.restore) is bool,
                'invalid pending alarm')
        return notice

    def deliver(self, place, adapter):
        def save():
            save_state(place, self.name, self)

        status = self.reason
        if self.restore:
            try:
                watch = Watch.read(place, self.version)
                require(self.watch == watch.key and self.digest == watch.candidate.raw, 'watch identity changed')
                adapter._recover(place, watch)
                require(self.generation is None or self.generation == watch.generation,
                        'publication generation changed')
                expected = watch.candidate.pin(adapter.programs)
                # Expiry stops new checks. It cannot cancel a duty already
                # recorded during this publication's watch.
                began = instant(watch.published)
                if not began <= instant(self.detected) < began + DAY:
                    status += ', outside watch'
                elif adapter.active() == expected:
                    prior = watch.prior.pin(adapter.programs)
                    require(describe(prior, adapter.programs) == watch.prior, 'prior copy unavailable')
                    # The writer compares again under its own lock. A superseding pin wins.
                    result = adapter.rollback(expected, prior, key=self.name, generation=watch.generation)
                    require(result in ('restored', 'superseded'), 'rollback not confirmed')
                    status += ', ' + result
                else:
                    status += ', superseded'
                watch.stopped = True
                watch.save(place)
                self.restore = False
                save()
            except Exception:
                status += ', rollback pending'
        for role in self.pending.copy():
            try:
                sent = adapter.alarm(role, self.name, self.version, self.reason)
            except Exception:
                sent = False
            if sent is True:
                self.pending.remove(role)
                save()
        return status + (', alarm pending' if self.pending else '')


@dataclass
class Adapter:
    runtime: Path
    transfer: Callable
    sync: Callable
    active: Callable
    prove: Callable
    publish: Callable
    receipt: Callable
    rollback: Callable
    alarm: Callable
    now: Callable
    monotonic: Callable = time.monotonic

    @property
    def programs(self):
        return self.runtime / 'programs'

    def _enqueue(self, place, version, raw, reason, watch):
        notice = Notice(version, raw, reason, stamp(self.now()), watch.key if watch else None,
                        watch.generation if watch else None, restore=bool(watch))
        try:
            save_state(place, notice.name, notice, new=True)
        except FileExistsError:
            pass
        return notice.name

    def _notice(self, place, copy, reason, watch=None):
        name = self._enqueue(place, copy.version, copy.raw, reason, watch)
        return Notice.read(place, name).deliver(place, self)

    def _observed(self, claim, version, raw, reason, watch=None):
        # Exclusive, identity-bound creation needs no read/modify/write lock.
        # A concurrent watch can delay delivery but cannot erase this observation.
        name = self._enqueue(claim[0], version, raw, reason, watch)
        try:
            with self._transition(claim) as place:
                return Notice.read(place, name).deliver(place, self)
        except Hold:
            return f'{reason}, alarm queued'

    def _compare(self, claim, first, size, left, watch=None, *, waiting=False):
        try:
            binary(self.transfer, first.version, size, left, expected=(first.seen, first.raw), waiting=waiting)
        except Changed as error:
            raise Hold(self._observed(claim, first.version, first.raw, str(error), watch)) from None

    def _recover(self, place, watch):
        if not watch.published:
            watch.start(place, self.receipt(watch.key), self)

    def _regression(self, claim, prior):
        watched = None
        try:
            watch = Watch.read(claim[0], prior.version)
        except FileNotFoundError:
            pass
        else:
            if watch.candidate == prior and (not watch.published or watch.active(self.now())):
                watched = watch
        return self._observed(claim, prior.version, prior.raw, 'stable older than default', watched)

    @contextmanager
    def _transition(self, claim):
        original, name, reservation = claim
        with chain._locked(self.runtime, 'grok-watch') as place:
            require(place is not None and place.identity == original.identity
                    and chain._read_json(place / name) == reservation, 'release claim changed or busy')
            yield place

    def daily(self, look, route, code, pool):
        """Only for the dispatcher's already claimed daily look. No retry or new look here."""
        require(route.program == 'grok' and route.ordinary and look.wait_until is None, 'ordinary Grok route required')
        budget = Budget(self, look.at.astimezone(UTC))
        with chain._locked(self.runtime, 'grok-watch') as place:
            require(place is not None, 'Grok route busy')
            budget.remaining('verified')
            day = budget.began.date().isoformat()
            try:
                previous = chain._read_json(place / 'daily')
            except FileNotFoundError:
                previous = dict(day='', failures=0)
            require(day > previous['day'], 'daily look already used')
            failures = previous['failures'] + 1
            reservation = dict(day=day, failures=failures, look=stamp(budget.began))
            chain._durable(place, 'daily', reservation)
            claim = place, 'daily', reservation
        try:
            result = self._daily(claim, budget, route, dict(code), pool)
            with self._transition(claim) as place:
                chain._durable(place, 'daily', dict(day=day, failures=0))
        except Hold as error:
            if failures > 1:
                raise Hold(f'repeated daily failure, {error}') from None
            raise
        except (ValueError, OSError, ShipError, TypeError, KeyError, OverflowError):
            raise Hold('repeated daily failure' if failures > 1 else 'daily release unavailable') from None
        return f'{result}. {ASSURANCE}'

    def _daily(self, claim, budget, route, code, pool):
        old = self.active()
        prior = describe(old, self.programs)
        size = old.path.stat().st_size
        require(size > 0, 'empty baseline')
        version = stable(self.transfer, budget.attempt('verified'))
        budget.remaining('verified')
        require(self.active() == old, 'default changed during discovery')
        if version_of(version) < version_of(prior.version):
            return f'{version} ' + self._regression(claim, prior)
        if version == prior.version:
            return f'{version} equal to default'
        with self._transition(claim) as place:
            names = os.listdir(place)
            watch = Watch.read(place, version) if version + '.watch' in names else None
            waiting = version + '.wait' in names and watch is None
            try:
                first = FirstReading.read(place, version)
            except FileNotFoundError:
                require(not waiting and version + '.started' not in names, 'missing first reading')
                first = None
        if first is not None:
            # A new day permits a comparison, never a new testing budget or spend.
            watched = watch if watch and (not watch.published or watch.active(self.now())) else None
            self._compare(claim, first, size, budget.attempt('verified'), watched, waiting=waiting)
            budget.remaining('verified')
            with self._transition(claim) as place:
                names = os.listdir(place)
                if version + '.wait' in names and version + '.started' not in names:
                    _, pending = Pending.read(place, version)
                    pending.check(place, first)
                    return pending.status(first)
            reason = 'publication already attempted' if watch else 'previous attempt incomplete'
            raise Hold(f'{version} existing hold from {first.look}, identical source, {reason}')

        def remember(headers, raw):
            # Keep the first verified source even if the following sync or rename
            # fails. An exclusive create in the claimed folder cannot rewrite it.
            try:
                FirstReading(TARGET, version, raw, headers, prior, stamp(budget.began)).save(claim[0])
            except FileExistsError:
                # Two daily looks can straddle midnight while still downloading.
                previous = FirstReading.read(claim[0], version)
                if (raw, headers) != (previous.raw, previous.seen):
                    reason = CHANGED_BYTES if raw != previous.raw else CHANGED_HEADERS
                    raise Hold(self._observed(claim, version, previous.raw, reason)) from None
                raise Hold(f'{version} existing hold from {previous.look}') from None

        copy, seen = stage(self.programs, version, size, self.transfer, self.sync, budget.attempt('verified'), remember)
        first = FirstReading(TARGET, version, copy.raw, seen, prior, stamp(budget.began))
        pin = copy.pin(self.programs)
        staged = chain.Staged(TARGET, pin.program_path, copy.raw)
        identity = chain.identity_of(route, candidate=copy.artifact, baseline=prior.artifact,
                                     code=code, pool=pool, staged=staged)
        require(chain._valid_identity(identity, copy.bundle), 'invalid release identity')
        require(self.active() == old and describe(old, self.programs) == prior
                and describe(pin, self.programs) == copy, 'release pair changed')
        require(chain.read(self.runtime, 'grok', copy.bundle) is None, 'existing chain attempt, no further spend')
        pending = Pending(key_of(asdict(first)), copy.bundle, key_of(identity), stamp(wait_end('grok', budget.began)))
        with self._transition(claim) as place:
            require(FirstReading.read(place, version) == first, 'first reading changed')
            budget.remaining('verified')
            save_state(place, version + '.wait', pending, new=True)
        return pending.status(first)

    def continue_wait(self, version, route, code, pool):
        """Resume exactly this staged version. Neither discover nor reserve a daily look."""
        require(route.program == 'grok' and route.ordinary, 'ordinary Grok route required')
        version_of(version)
        try:
            with chain._locked(self.runtime, 'grok-watch') as place:
                require(place is not None, 'Grok route busy')
                first, pending = Pending.read(place, version)
                name = version + '.started'
                require(name not in os.listdir(place), 'source wait already spent')
                due = instant(pending.due)
                now = self.now()
                require(now >= instant(first.look), 'future look')
                if now < due:
                    return pending.status(first)
                budget = Budget(self, due)
                require(budget.first >= now, 'release clock moved backwards')
                reservation = dict(pending=key_of(asdict(pending)), at=stamp(budget.first))
                chain._durable(place, name, reservation, exclusive=True)
                claim = place, name, reservation
            result = self._finish(claim, first, pending, route, dict(code), pool, budget)
        except Hold:
            raise
        except (ValueError, OSError, ShipError, KeyError, TypeError, OverflowError):
            raise Hold('release continuation unavailable') from None
        return f'{result}. {ASSURANCE}'

    def _finish(self, claim, first, pending, route, code, pool, budget):
        version, prior = first.version, first.prior
        look = chain.Look(instant(first.look), budget.began)
        old = prior.pin(self.programs)
        copy = Copy(version, first.raw, pending.bundle)
        pin = copy.pin(self.programs)
        staged = chain.Staged(TARGET, pin.program_path, copy.raw)
        identity = chain.identity_of(route, candidate=copy.artifact, baseline=prior.artifact,
                                     code=code, pool=pool, staged=staged)
        require(key_of(identity) == pending.identity_digest, 'release identity changed')
        size = old.path.stat().st_size

        def pair():
            require(self.active() == old and describe(old, self.programs) == prior
                    and describe(pin, self.programs) == copy, 'release pair changed')

        def reread(phase, reserve=0):
            left = budget.attempt(phase, reserve)
            start = self.monotonic()
            self._compare(claim, first, size, left, waiting=True)
            left()
            return self.monotonic() - start

        reread('verified')  # expiry, even when the proof owner takes time to prepare
        pair()
        require(chain.read(self.runtime, 'grok', copy.artifact.digest) is None,
                'existing chain attempt, no further spend')
        began = duration = None
        requested = False

        def start():
            nonlocal began, duration, requested
            require(not requested and self.active() == old, 'test already started or default changed')
            requested = True
            duration = reread('verified')
            pair()
            with self._transition(claim) as place:
                pending.check(place, first)
            budget.remaining('verified')
            began = budget.wall

        with self._transition(claim) as place:
            pending.check(place, first)
        budget.remaining('verified')
        result = self.prove(old, pin, staged, look, start=start, remaining=budget.remaining)
        budget.remaining('checked', completed=True)
        require(began is not None and isinstance(result, chain.Record), 'no ordinary proof')
        record = chain._validate(vars(result), 'grok', copy.artifact.digest)
        require(record.stage == chain.COUNTED and record.identity == identity
                and record.look_at == first.look and record.wait_until == pending.due
                and all(record.spend[phase]['entry'] == 'daily' for phase in ('counted', 'ordinary'))
                and began <= instant(record.spend['rehearsal']['at']) < record.deadline('verified')
                and instant(record.spend['rehearsal']['at']) <= instant(record.spend['counted']['at'])
                and instant(record.spend['counted']['at']) <= record.deadline('rehearsed')
                and instant(record.spend['ordinary']['at']) <= record.deadline('counted')
                and instant(record.spend['ordinary']['at']) <= self.now(), 'ordinary proof mismatch')
        proof = key_of(vars(result))
        remaining = lambda: budget.remaining('published')
        require(remaining() > duration + COMMIT_SECONDS, 'last reread and commit unlikely to fit')
        reread('published', COMMIT_SECONDS)
        pair()
        with self._transition(claim) as place:
            pending.check(place, first)
            require(proof == key_of(vars(result)), 'ordinary proof changed')
            require(self.active() == old and remaining() > COMMIT_SECONDS, 'default changed or no commit margin')
            watch = Watch(prior, copy, first.seen, first.look, stamp(self.now()), proof)
            watch.save(place, new=True)
            require(self.active() == old and remaining() > COMMIT_SECONDS, 'default changed or no commit margin')
            receipt = self.publish(old, pin, key=watch.key, remaining=remaining)
            watch.start(place, receipt, self)
        remaining()
        require(receipt.published_at < record.deadline('published') and self.active() == pin,
                'publication late or superseded')
        return f'{version} published, watching for 24 hours'

    def resume(self):
        """One nonblocking pass. Return status by version and the next due times, including confirmations."""
        with chain._locked(self.runtime, 'grok-watch') as place:
            require(place is not None, 'Grok route busy')
            results = []
            present = set(os.listdir(place))
            names = sorted(present)
            for name in names:
                if name.endswith('.wait') and name.removesuffix('.wait') + '.started' not in present:
                    try:
                        version = name.removesuffix('.wait')
                        first, pending = Pending.read(place, version)
                        results.append((version, pending.status(first), pending.due))
                    except (OSError, ValueError, TypeError, KeyError, OverflowError):
                        results.append((None, 'source wait unavailable', None))
            for name in names:
                if not name.endswith('.alarm'):
                    continue
                try:
                    notice = Notice.read(place, name)
                    if notice.pending or notice.restore:
                        results.append((notice.version, notice.deliver(place, self), None))
                except (OSError, ValueError, TypeError, KeyError):
                    results.append((None, 'pending alarm unavailable', None))
            for name in names:
                if not name.endswith('.watch'):
                    continue
                try:
                    watch = Watch.read(place, name.removesuffix('.watch'))
                    if watch.stopped:
                        continue
                    self._recover(place, watch)
                    status = self._tick(place, watch)
                    results.append((watch.candidate.version, status, None if watch.stopped else watch.due))
                except (OSError, ValueError, TypeError, KeyError, ShipError):
                    results.append((None, 'watch unavailable', None))
            return results

    def _tick(self, place, watch):
        now = self.now()
        began = instant(watch.published)
        require(now >= began, 'clock before publication')
        if not watch.active(now):
            watch.stopped = True
            if watch.confirm:
                watch.failures += 1
                watch.confirm = None
            watch.save(place)
            return 'watch expired' + (', unreachable' if watch.failures else '')
        if now < instant(watch.due):
            return 'repeatedly unreachable' if watch.failures >= 2 else 'waiting'

        # Anchor to the commit, skipping missed ticks. A confirmation belongs to
        # this same hour only. Reserve the next slot before any blocking call.
        slot = began + HOUR * ((now - began) // HOUR)
        confirm = watch.confirm is not None and slot <= instant(watch.confirm) <= now - discovery.RETRY
        missed = watch.confirm is not None and not confirm
        if missed:
            watch.failures += 1
        watch.confirm = None
        watch.due = stamp(slot + HOUR)
        watch.save(place)
        url = ORIGIN + entry(watch.candidate.version)
        stop = self.monotonic() + 30

        def left():
            seconds = min(stop - self.monotonic(), (slot + HOUR - self.now()).total_seconds())
            require(seconds > 0, 'watch tick expired')
            return seconds

        try:
            with request(self.transfer, 'HEAD', url, 0, left) as response:
                require(response.url == url, 'wrong response URL')
                status = response.status
                seen = headers(response) if status == 200 else None
            left()
        except (OSError, ValueError):
            status = None
        if status == 200 and seen != watch.seen:
            return self._notice(place, watch.candidate, 'published metadata changed', watch)
        if status == 200 and not confirm:
            watch.failures = 0
            result = 'unchanged'
        elif status in (404, 410) and confirm:
            return self._notice(place, watch.candidate, 'withdrawal confirmed', watch)
        elif status in (404, 410) and not confirm and self.now() + discovery.RETRY < slot + HOUR:
            watch.confirm = stamp(self.now())
            watch.due = stamp(instant(watch.confirm) + discovery.RETRY)
            result = 'confirmation due'
        else:
            watch.failures += 1
            delay = min(2 ** min(watch.failures - 1, 2), 4)
            watch.due = stamp(min(slot + delay * HOUR, began + DAY))
            result = 'repeatedly unreachable' if watch.failures >= 2 else 'unreachable'
        watch.save(place)
        return ('previous tick unreachable, ' if missed else '') + result
