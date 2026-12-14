"""Evidence only for a single staged OpenCode batch. No installed ports or admission reader.

The daily worker owns the attempt. A separate immutable directory spends each route before
measurement. The journal seals the exact files only after independent readback of every result.
An incomplete directory, even one with four apparent outcomes, can never supply that seal.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
import re
from typing import Callable
from urllib.parse import urlsplit

from .. import release_discovery as discovery, release_qualification as qualification
from ..ship import ProgramPin, Ship, ShipError, loopback_endpoint
from . import opencode_cases, opencode_digest as source
from .opencode import OpenCodeHarness
from .opencode_digest import require


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _encode(value):
    raw = json.dumps(value, default=datetime.isoformat, sort_keys=True, allow_nan=False,
                     separators=(',', ':')).encode('ascii')
    require(len(raw) <= discovery.METADATA_BYTES)
    return raw


@dataclass(frozen=True)
class Code:
    commit: str
    tree: str
    instance: str
    package_digest: str

    def digest(self):
        require(all(re.fullmatch('[a-f0-9]{40}', item) for item in (self.commit, self.tree))
                and re.fullmatch('[a-f0-9]{32}', self.instance) and source.SHA.fullmatch(self.package_digest))
        return _digest(_encode(asdict(self)))


@dataclass(frozen=True)
class Claim:
    binding: str
    trial: source.Trial
    started: datetime

    def key(self):
        return _digest(_encode(asdict(self)))


@dataclass(frozen=True)
class Observation:
    """The verified evidence bytes include the claim and observation name as their first line."""

    claim: str
    name: str
    passed: bool
    evidence: bytes


@dataclass(frozen=True)
class Receipt:
    cases: tuple[Observation, ...]
    positives: tuple[Observation, ...]
    cleanup: Observation
    reports: tuple[Observation, ...]


@dataclass(frozen=True)
class StagedRoutes:
    """Ports for fresh declaration, verified installation, fixed measurement and independent reading.

    installed must verify the commit's tree, active copy and loaded instance against fresh package
    bytes. Both returned identities must be independently established. Measurement and retained
    reading must verify native observations against the claim and honor the remaining seconds.
    """

    origin: Callable[[], Ship]
    installed: Callable[[Ship], tuple[Code, Code]]
    measure: Callable[[Claim, float], Receipt]
    retained: Callable[[Claim, float], Receipt]


def _declaration(check, ports, scope, pin):
    origin = ports.origin()
    prior = scope.prior.pin
    root = check.programs / prior.directory
    require(origin.runtime / 'programs' == check.programs and origin.code is None
            and origin.program_pins.get('opencode') == ProgramPin('opencode', root / 'opencode', prior.bundle, root)
            and origin.artifact('opencode', pin.bundle) is None)
    installed, loaded = ports.installed(origin)
    require(type(installed) is Code and type(loaded) is Code and installed == loaded
            and installed.digest() == scope.code, 'installation-changed')
    routes = []
    ports_seen = set()
    for route in scope.routes:
        pool = origin.pools.get(route.pool)
        require(pool is not None)
        url = urlsplit(pool.endpoint)
        require(pool == check.local.pool(route.pool) and pool.name == route.pool and pool.kind == 'endpoint'
                and pool.api_key is None and pool.config_dir is None and pool.paid_by_key is False
                and OpenCodeHarness().accepts(pool) is None and loopback_endpoint(pool.endpoint)
                and url.scheme in ('http', 'https') and url.username is None and url.password is None
                and not url.query and not url.fragment and not any(c.isspace() for c in pool.endpoint)
                and route.address == _digest(pool.endpoint.encode()))
        # Different spellings of localhost, paths and schemes do not prove two local listeners.
        port = url.port if url.port is not None else (443 if url.scheme == 'https' else 80)
        require(port > 0 and port not in ports_seen)
        ports_seen.add(port)
        choices = {spec.for_pool(pool.name).model for spec in origin.seats.values()
                   if pool.name in spec.pools and spec.for_pool(pool.name).harness == 'opencode'}
        require(choices == {route.model} and type(route.model) is str and route.model.strip())
        routes.append(qualification.route_scope(pool))
    return dict(origin=origin.name, installation=asdict(installed), routes=routes)


def _evidence(claim, receipt):
    require(type(receipt) is Receipt, 'proof-missing')
    key = claim.key()

    def observations(items, names):
        require(type(items) is tuple and len(items) == len(names))
        rows = []
        for item, name in zip(items, names, strict=True):
            head = f'{key}/{name}\n'.encode()
            require(type(item) is Observation and item.claim == key and item.name == name and item.passed is True
                    and type(item.evidence) is bytes and item.evidence.startswith(head)
                    and len(head) < len(item.evidence) <= qualification.SAVED_EVIDENCE_BYTES)
            rows.append((name, len(item.evidence), _digest(item.evidence)))
        return rows

    reports = ('engineering', 'captain') if claim.trial.phase == 'rehearsal' else ()
    return dict(claim=key, cases=observations(receipt.cases, opencode_cases.CASES),
                positives=observations(receipt.positives, tuple('positive-' + name for name in source.POSITIVE)),
                cleanup=observations((receipt.cleanup,), ('cleanup',)),
                reports=observations(receipt.reports, reports))


@contextmanager
def _campaign(check, pin, *, create):
    # The directory is independent of the contract, route selection, day and code.
    with ExitStack() as stack:
        folder = stack.enter_context(discovery.directory(check.programs.parent))
        path = check.programs.parent
        for name in ('program-releases', 'opencode', 'staged-' + pin.bundle):
            path = path / name
            child = stack.enter_context(discovery.directory(folder.path / name, 0o700, create=create))
            if create:
                require(check.sync(folder.fd) is not False, 'sync-failed')
            folder = child
        if not create:
            require((folder.path / 'poll.lock').exists())
        with discovery.poll_lock(folder.path / 'poll.lock') as owned:
            require(owned and source._named(path, folder.fd), 'busy')
            if create:
                require(os.listdir(folder.fd) == ['poll.lock'], 'spent')
            yield folder
            require(source._named(path, folder.fd))


def _read(folder, name):
    with os.fdopen(discovery.owned_file(folder.path / name, os.O_RDONLY), 'rb') as stream:
        raw = stream.read(discovery.METADATA_BYTES + 1)
    require(raw and len(raw) <= discovery.METADATA_BYTES)
    return raw


def _write(check, folder, name, raw):
    # Exclusive, never repaired in place. An interrupted write permanently holds this attempt.
    fd = discovery.owned_file(folder.path / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        require(check.sync(fd) is not False, 'sync-failed')
    require(check.sync(folder.fd) is not False, 'sync-failed')
    require(_read(folder, name) == raw)


class _Batch:
    def __init__(self, check, ports, key, look, scope, pin, publisher, verified):
        self.check, self.ports, self.key = check, ports, key
        self.look, self.scope, self.pin, self.publisher = look, scope, pin, publisher
        self.verified = verified
        require(type(ports) is StagedRoutes and type(pin) is source.Pin and type(publisher) is source.Publisher
                and key == 'opencode-' + look.date().isoformat() and look.tzinfo is UTC
                and verified.tzinfo is UTC and look <= verified < self.due(10)
                and source.version(pin.source.version) > source.version(scope.prior.pin.source.version))
        self.candidate = (source.NATIVE, pin.source.version)
        with check._transition():
            self.spent = check.journal.read('candidate', self.candidate)
        require(type(self.spent) is source.Candidate and self.spent.spent is True
                and self.spent.attempt_look.tzinfo is UTC
                and self.spent.attempt_look == look and self.spent.identity == pin.source
                and self.spent.look.tzinfo is UTC and self.spent.look <= look)
        self.declaration = _declaration(check, ports, scope, pin)
        self.binding = _encode(dict(key=key, first=self.spent.look, look=look, verified=verified,
                                    publisher=asdict(publisher), candidate=asdict(pin), scope=asdict(scope),
                                    declaration=self.declaration, cases=opencode_cases.contract()))
        self.identity = _digest(self.binding)

    def due(self, minutes):
        return self.look + timedelta(minutes=minutes)

    def current(self, due, status):
        check = self.check
        check._remaining(due)
        require(check._scope() == self.scope and check.local.current() == self.scope.prior
                and _declaration(check, self.ports, self.scope, self.pin) == self.declaration, 'scope-changed')
        self.pin.verify(check.programs)
        with check._transition():
            require(check.journal.read('daily', self.key) == (self.look, status)
                    and check.journal.read('candidate', self.candidate) == self.spent
                    and check.journal.read('latest', source.NATIVE) == self.pin.source.version
                    and not check._pending(), 'batch-changed')
        check._remaining(due)

    def exact(self, due, status='interrupted'):
        self.current(due, status)
        verdict = self.check.sources.verify_exact(self.pin.source, publisher=self.publisher,
                                                   remaining=self.check._remaining(due))
        require(verdict == 'unchanged', verdict)
        self.current(due, status)

    def steps(self):
        for phase, minutes in (('rehearsal', 30), ('fixed', 50)):
            for route in self.scope.routes:
                yield source.Trial(self.look, self.scope, self.pin, route, phase), self.due(minutes)

    def exercise(self, folder, index, trial, due, hashes):
        self.exact(due)
        claim = Claim(self.identity, trial, self.check.last)
        raw = _encode(asdict(claim))
        name = f'{index}.claim'
        _write(self.check, folder, name, raw)
        self.exact(due)
        require(_read(folder, 'binding') == self.binding and _read(folder, name) == raw)
        for previous, pair in enumerate(hashes):
            require(tuple(_digest(_read(folder, f'{previous}.{kind}')) for kind in ('claim', 'result')) == pair)
        try:
            measured = self.ports.measure(claim, self.check._remaining(due))
        finally:
            self.exact(due)
        outcome = _evidence(claim, measured)
        self.compare(claim, outcome, due, 'interrupted')
        raw_result = _encode(dict(outcome=outcome, finished=self.check.last))
        _write(self.check, folder, f'{index}.result', raw_result)
        self.check._remaining(due)
        return _digest(raw), _digest(raw_result)

    def compare(self, claim, outcome, due, status):
        try:
            found = self.ports.retained(claim, self.check._remaining(due))
        finally:
            self.exact(due, status)
        require(_encode(_evidence(claim, found)) == _encode(outcome), 'proof-missing')

    def settle(self, folder, hashes, status, *, checked=None):
        due = self.due(58) if status == 'interrupted' else self.due(60)
        self.exact(due, status)
        require(_read(folder, 'binding') == self.binding and len(hashes) == 4)
        previous = self.verified
        saved = {'binding': self.binding}
        for index, (trial, end) in enumerate(self.steps()):
            claim_name, result_name = f'{index}.claim', f'{index}.result'
            raw = saved[claim_name] = _read(folder, claim_name)
            result = saved[result_name] = _read(folder, result_name)
            require((_digest(raw), _digest(result)) == hashes[index])
            started = datetime.fromisoformat(source._object(raw)['started'])
            claim = Claim(self.identity, trial, started)
            record = source._object(result)
            finished = datetime.fromisoformat(record['finished'])
            require(raw == _encode(asdict(claim)) and started.tzinfo is UTC and finished.tzinfo is UTC
                    and previous <= started <= finished < end and finished <= self.check.last)
            self.compare(claim, record['outcome'], due, status)
            previous = finished
        if checked is None:
            checked = self.check.last
        require(checked.tzinfo is UTC and previous <= checked < self.due(58))
        self.exact(self.due(60), status)
        require(set(os.listdir(folder.fd)) == {'poll.lock', *saved}
                and all(_read(folder, name) == raw for name, raw in saved.items()))
        self.check._remaining(self.due(60))
        return checked


def _collect(check, ports, key, look, scope, pin, publisher, spent):
    """Called only inside the owning daily worker, after both archives were compared and sealed."""
    batch = _Batch(check, ports, key, look, scope, pin, publisher, check.last)
    require(batch.spent == spent)
    with _campaign(check, pin, create=True) as folder:
        batch.current(batch.due(10), 'interrupted')
        _write(check, folder, 'binding', batch.binding)
        check._remaining(batch.due(10))
        hashes = ()
        for i, (trial, due) in enumerate(batch.steps()):
            hashes += (batch.exercise(folder, i, trial, due, hashes),)
        checked = batch.settle(folder, hashes, 'interrupted')
        seal = (pin, publisher, batch.verified, batch.identity, hashes, checked, check.last)
        with check._transition():
            require(check.journal.read('staged', key) is None and not check._pending()
                    and check.journal.read('daily', key) == (look, 'interrupted')
                    and check.journal.read('candidate', batch.candidate) == batch.spent)
            check.journal.save('staged', key, seal)
            require(check.journal.read('staged', key) == seal)
        check._remaining(batch.due(60))


def readback(check, ports: StagedRoutes, look: datetime) -> str:
    """Check a sealed batch without exercising either route. No receipt leaves this reader."""
    if type(look) is not datetime or look.tzinfo is not UTC:
        return 'held'
    key = 'opencode-' + look.date().isoformat()
    try:
        with check.journal.work('daily') as owned:
            require(owned, 'busy')
            check.last = source._time(check.now)
            with check._transition():
                require(check.journal.read('daily', key) == (look, 'evidence'))
                seal = check.journal.read('staged', key)
            require(type(seal) is tuple and len(seal) == 7)
            pin, publisher, verified, identity, hashes, checked, sealed = seal
            require(sealed.tzinfo is UTC and verified <= checked <= sealed <= check.last < look + source.HOUR)
            batch = _Batch(check, ports, key, look, check._scope(), pin, publisher, verified)
            require(batch.identity == identity)
            with _campaign(check, pin, create=False) as folder:
                batch.settle(folder, hashes, 'evidence', checked=checked)
            with check._transition():
                require(check.journal.read('staged', key) == seal)
            check._remaining(batch.due(60))
            return 'evidence'
    except source.BAD + (ShipError,) as error:
        if isinstance(error, source.Hold) and error.reason in ('changed', 'withdrawn', 'mismatch'):
            with check._transition():
                check._raise(key, error.reason)
            check._actions((key,))
        return 'held'
