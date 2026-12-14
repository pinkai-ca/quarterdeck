"""Dormant OpenCode 1 route. No transport, live admission, journal or default writer is installed here.

The caller supplies a single-hop anonymous transport, an attestation verifier, a staging barrier, generated
measurements and the host publication ports. Only an exact-version read can be used by a watch.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
import gzip
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import stat
import tarfile
import zlib
import tempfile
from urllib.parse import urlsplit

from .. import post_dir, program_bundle, release_discovery as discovery, write_bound
from ..ship import loopback_endpoint
from . import opencode_cases, opencode_release as upstream, reader_stamp

REGISTRY = 'https://registry.npmjs.org'
ROOT = REGISTRY + '/opencode-ai'
NATIVE = upstream.PLATFORMS['x86_64']
PACKAGE = 'opencode-linux-x64'
KEY = 'SHA256:DhQ8wR5APBvFHLF/+Tc+AYvPOdTpcIDqOhxsBHRwC7U'
SHA = re.compile('[a-f0-9]{64}')
LIMIT = discovery.PROGRAM_BYTES
META = discovery.METADATA_BYTES
CHUNK = 1024 * 1024
HOUR = timedelta(hours=1)
DAY = 24 * HOUR
POSITIVE = ('queued-input', 'limit', 'refusal')


class Hold(ValueError):
    """A fixed reason safe to retain, without a response body or redirect URL."""

    def __init__(self, reason='unproved'):
        super().__init__(reason)
        self.reason = reason


def require(condition, reason='unproved'):
    if not condition:
        raise Hold(reason)


def version(value):
    require(type(value) is str and len(value) <= 32 and upstream.VERSION.fullmatch(value))
    return tuple(map(int, value.split('.')))


def _unique(items):
    value = dict(items)
    require(len(items) == len(value))
    return value


def _object(raw):
    require(len(raw) <= META)
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique,
                       parse_constant=lambda _: require(False))
    require(type(value) is dict)
    return value


def _time(now):
    at = now()
    require(isinstance(at, datetime) and at.tzinfo is UTC, 'clock-unknown')
    return at


def _budget(remaining, clock):
    require(type(remaining) in (int, float) and math.isfinite(remaining) and remaining > 0, 'expired')
    return discovery.Budget(clock, seconds=min(remaining, discovery.ATTEMPT_SECONDS))


def _left(budget):
    left = budget.remaining()
    require(left > 0, 'expired')
    return left


@dataclass(frozen=True)
class Identity:
    version: str
    platform: str
    github_sha256: str
    github_size: int
    release_id: int
    npm_sha512: str
    npm_shasum: str
    unpacked: int
    attested: bool

    def __post_init__(self):
        version(self.version)
        require(self.platform == NATIVE and SHA.fullmatch(self.github_sha256)
                and type(self.release_id) is int and self.release_id > 0
                and re.fullmatch('[a-f0-9]{40}', self.npm_shasum)
                and type(self.unpacked) is int and 0 < self.unpacked <= LIMIT + META
                and type(self.github_size) is int and 0 < self.github_size <= LIMIT
                and re.fullmatch('[a-f0-9]{128}', self.npm_sha512) and type(self.attested) is bool)

    @property
    def archive(self):
        return f'{upstream.REPOSITORY}/releases/download/v{self.version}/opencode-{self.platform}.tar.gz'

    @property
    def package(self):
        return f'opencode-{self.platform}'

    @property
    def tarball(self):
        return f'{REGISTRY}/{self.package}/-/{self.package}-{self.version}.tgz'


@dataclass(frozen=True)
class Pin:
    source: Identity
    executable: str
    bundle: str

    @property
    def directory(self):
        require(SHA.fullmatch(self.bundle) and SHA.fullmatch(self.executable))
        return f'opencode-{self.source.version}-{self.source.platform}-{self.bundle}'

    def verify(self, programs):
        self.verify_tree(programs / self.directory)

    def verify_tree(self, root):
        require(stat.S_IMODE(root.lstat().st_mode) == 0o500 and list(root.iterdir()) == [root / 'opencode'])
        require(program_bundle.bundle_digest(root, Path('opencode')) == self.bundle)
        with os.fdopen(discovery.owned_file(root / 'opencode', os.O_RDONLY, 0o500), 'rb') as entry:
            require(hashlib.file_digest(entry, 'sha256').hexdigest() == self.executable)


def _platform(data, package, native, v):
    require(data['name'] == package and data['version'] == v and data['os'] == ['linux']
            and native == NATIVE and data['cpu'] == ['x64'] and 'scripts' not in data and 'bin' not in data
            and ('libc' not in data or data['libc'] == ['glibc']))


def _integrity(text):
    require(isinstance(text, str) and text.startswith('sha512-'))
    digest = base64.b64decode(text[7:], validate=True)
    require(len(digest) == 64 and base64.b64encode(digest).decode() == text[7:])
    return digest.hex()


def _copy(reader, output, size, budget, algorithm='sha256'):
    digest = hashlib.new(algorithm)
    left = size
    while left:
        _left(budget)
        block = reader.read(min(CHUNK, left))
        require(0 < len(block) <= left)
        output.write(block)
        digest.update(block)
        left -= len(block)
    require(not reader.read(1))
    _left(budget)
    return digest.hexdigest()


class Missing(Hold):
    pass


BAD = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError,
       tarfile.TarError, zlib.error, EOFError, upstream.qualification.Held)


class Backoff:
    """Failure history is per origin. Only transport evidence is retained, never URLs or bodies."""

    def __init__(self, journal, now):
        self.journal, self.now = journal, now

    def allowed(self, origin):
        saved = self.journal.read('retry', origin)
        return not saved or _time(self.now) >= saved[1]

    def failure(self, origin):
        saved = self.journal.read('retry', origin)
        count = min(6, saved[0] + 1) if saved else 1
        self.journal.save('retry', origin, (count, _time(self.now) + timedelta(minutes=2 ** (count - 1))))

    def success(self, origin, status, size, digest):
        self.journal.save('transport', origin, (status, size, digest))
        self.journal.save('retry', origin, None)

    def repeated(self):
        return [origin for origin in self.journal.keys('retry')
                if (self.journal.read('retry', origin) or (0,))[0] >= 2]


class Sources:
    """GET returns one response context with status, length, location and read(n). No implicit redirects.

    The injected source ledger allows or backs off each origin independently and surfaces repeated failures.
    A verifier must affirm absence or verify the exact archive subject, publisher, tag and approved signing identity.
    """

    def __init__(self, get, attest, signature, ledger, clock, pause):
        self.get, self.attest, self.ledger = get, attest, ledger
        self.signature, self.clock, self.pause = signature, clock, pause

    def _read(self, url, output, budget, *, confirm=False, asset=False, size=None, npm=False):
        for hop in range(2):
            origin = urlsplit(url).netloc
            require(self.ledger.allowed(origin), 'unreachable')
            try:
                with self.get(url, timeout=min(10, _left(budget)), proxies={}, redirects=False) as response:
                    status = response.status
                    require(type(status) is int)
                    if asset and hop == 0 and status in (302, 307):
                        url = response.location
                        require(isinstance(url, str) and len(url) <= 4096 and re.fullmatch(
                            r'https://release-assets\.githubusercontent\.com/github-production-release-asset/'
                            r'[0-9]+/[a-zA-Z0-9-]+(?:\?[!-~]+)?', url) and '#' not in url)
                        continue
                    if status == 404 and confirm:
                        raise Missing()
                    if status in (408, 429) or 500 <= status <= 599:
                        raise Hold('unreachable')
                    require(status == 200, 'unreachable')
                    length = response.length
                    require(type(length) is int and 0 < length <= (LIMIT if asset or npm else META))
                    require(size is None or length == size, 'mismatch')
                    digest = _copy(response, output, length, budget, 'sha512' if npm else 'sha256')
                    if asset or npm:
                        self.ledger.success(origin, status, length, digest)
                    return digest, getattr(response, 'complete', False)
            except Missing:
                raise
            except (OSError, Hold) as error:
                if not isinstance(error, Hold) or error.reason == 'unreachable':
                    self.ledger.failure(origin)
                if isinstance(error, Hold):
                    raise
                raise Hold('unreachable') from None
        raise Hold()

    def _metadata(self, url, budget, *, confirm=False):
        body = BytesIO()
        try:
            digest, complete = self._read(url, body, budget, confirm=confirm)
        except Missing:
            first = self.clock()
            require(_left(budget) > 60, 'unreachable')
            self.pause(60)
            require(self.clock() - first >= 60, 'unreachable')
            _left(budget)
            try:
                digest, complete = self._read(url, body, budget, confirm=True)
            except Missing:
                _left(budget)
                raise Hold('withdrawn') from None
        try:
            data = _object(body.getvalue())
        except BAD:
            self.ledger.failure(urlsplit(url).netloc)
            raise Hold('unreachable') from None
        return data, complete, (urlsplit(url).netloc, 200, body.tell(), digest)

    def latest(self, budget):
        data, _, log = self._metadata(ROOT + '/latest', budget)
        try:
            require(data['name'] == 'opencode-ai')
            v = data['version']
            version(v)
        except BAD:
            self.ledger.failure('registry.npmjs.org')
            raise Hold() from None
        if not isinstance(data.get('optionalDependencies'), dict) or PACKAGE not in data['optionalDependencies']:
            self.ledger.failure('registry.npmjs.org')
            raise Hold('unreachable')
        if data['optionalDependencies'][PACKAGE] != v:
            self.ledger.failure('registry.npmjs.org')
            raise Hold('mismatch')
        self.ledger.success(*log)
        return v

    def _github(self, v, expected, budget):
        data, complete, log = self._metadata(f'{upstream.RELEASE_API}/tags/v{v}', budget,
                                              confirm=expected is not None)
        require(data['tag_name'] == f'v{v}' and data['html_url'] == f'{upstream.REPOSITORY}/releases/tag/v{v}')
        number = data['id']
        require(type(number) is int and number > 0)
        if expected:
            require(number == expected.release_id, 'changed')
            require(data.get('draft') is not True and data.get('prerelease') is not True, 'withdrawn')
            require(data['draft'] is False and data['prerelease'] is False)
            assets = data['assets']
            require(isinstance(assets, list) and all(isinstance(row['name'], str) for row in assets))
            if complete is True and not any(row['name'] == f'opencode-{NATIVE}.tar.gz' for row in assets):
                raise Hold('withdrawn')
        asset = upstream._publisher_asset(json.dumps(data), NATIVE)
        if expected:
            require((asset.digest, asset.size) == (expected.github_sha256, expected.github_size), 'changed')
        proof = self.attest(asset, data, remaining=_left(budget))
        require(proof in ('absent', 'verified'))
        require(proof == 'verified' or not (expected and expected.attested or 'attestations' in data))
        self.ledger.success(*log)
        return asset, number, proof == 'verified'

    def _npm(self, v, expected, budget):
        data, _, log = self._metadata(f'{REGISTRY}/{PACKAGE}/{v}', budget, confirm=expected is not None)
        require(data['name'] == PACKAGE and data['version'] == v, 'mismatch')
        if expected and isinstance(data.get('deprecated'), str) and data['deprecated']:
            raise Hold('withdrawn')
        require('deprecated' not in data)
        dist = data['dist']
        sri, shasum = _integrity(dist['integrity']), dist['shasum']
        require(re.fullmatch('[a-f0-9]{40}', shasum))
        if expected:
            require((sri, shasum) == (expected.npm_sha512, expected.npm_shasum), 'changed')
        _platform(data, PACKAGE, NATIVE, v)
        require(data['_npmUser']['name'] == 'GitHub Actions'
                and [row['name'] for row in data['maintainers']] == ['thdxr'])
        require(dist['tarball'] == f'{REGISTRY}/{PACKAGE}/-/{PACKAGE}-{v}.tgz'
                and type(dist['fileCount']) is int and dist['fileCount'] == 2)
        signatures = dist['signatures']
        require(type(signatures) is list and len(signatures) == 1 and signatures[0]['keyid'] == KEY)
        sig = base64.b64decode(signatures[0]['sig'], validate=True)
        payload = f"{PACKAGE}@{v}:{dist['integrity']}".encode()
        require(sig and self.signature(KEY, payload, sig, remaining=_left(budget)) is True)
        # The registry signature is an integrity check only.
        root, _, root_log = self._metadata(f'{ROOT}/{v}', budget)
        require(root['name'] == 'opencode-ai' and root['version'] == v, 'mismatch')
        if expected and isinstance(root.get('deprecated'), str) and root['deprecated']:
            raise Hold('withdrawn')
        require('deprecated' not in root)
        require(root['optionalDependencies'][PACKAGE] == v, 'mismatch')
        unpacked = dist['unpackedSize']
        require(type(unpacked) is int and 0 < unpacked <= LIMIT + META)
        self.ledger.success(*log)
        self.ledger.success(*root_log)
        return sri, shasum, unpacked

    def identify(self, v, budget, expected=None):
        version(v)
        errors = []
        results = []
        for origin, read in (('registry.npmjs.org', self._npm), ('api.github.com', self._github)):
            try:
                results.append(read(v, expected, budget))
            except BAD as error:
                reason = error.reason if isinstance(error, Hold) else 'unreachable'
                if reason in ('withdrawn', 'changed'):
                    raise
                if reason != 'unreachable' or not isinstance(error, Hold):
                    self.ledger.failure(origin)
                errors.append(reason)
        if errors:
            raise Hold('mismatch' if 'mismatch' in errors else 'unreachable')
        _left(budget)
        (sri, shasum, unpacked), (asset, number, attested) = results
        return Identity(v, NATIVE, asset.digest, asset.size, number, sri, shasum, unpacked, attested)

    def verify_exact(self, identity, *, remaining):
        try:
            current = self.identify(identity.version, _budget(remaining, self.clock), identity)
            return 'unchanged' if current == identity else 'unproved'
        except Hold as error:
            return error.reason if error.reason in ('withdrawn', 'changed', 'unreachable', 'mismatch') else 'unproved'
        except BAD:
            return 'unreachable'

    def download(self, identity, github, npm, budget):
        require(self._read(identity.archive, github, budget, asset=True, size=identity.github_size)[0]
                == identity.github_sha256, 'mismatch')
        require(self._read(identity.tarball, npm, budget, npm=True)[0] == identity.npm_sha512, 'mismatch')
        npm.seek(0)
        require(hashlib.file_digest(npm, 'sha1').hexdigest() == identity.npm_shasum, 'mismatch')


def _extract(archive, identity, entry, budget, *, npm):
    """Read only the plain, fixed layout. Never let a member supply a local path or allocate a large header."""
    archive.seek(0)
    binary = 'package/bin/opencode' if npm else 'opencode'
    expected = {binary, 'package/package.json'} if npm else {binary}
    expanded = 0
    with gzip.GzipFile(fileobj=archive) as stream:
        while expected:
            _left(budget)
            member = tarfile.TarInfo.frombuf(stream.read(512), 'utf-8', 'strict')
            require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and member.name in expected
                    and not member.linkname and 0 <= member.mode <= 0o777 and member.size > 0)
            expected.remove(member.name)
            expanded += member.size
            if member.name != binary:
                require(member.size <= META)
                data = _object(stream.read(member.size))
                _platform(data, identity.package, identity.platform, identity.version)
            else:
                require(member.mode & 0o100 and member.size <= LIMIT)
                if npm:
                    entry.seek(0)
                left = member.size
                while left:
                    _left(budget)
                    block = stream.read(min(CHUNK, left))
                    require(block)
                    if npm:
                        require(entry.read(len(block)) == block, 'mismatch')
                    else:
                        entry.write(block)
                    left -= len(block)
                if npm:
                    require(not entry.read(1), 'mismatch')
            padding = -member.size % 512
            require(stream.read(padding) == bytes(padding))
        require(not npm or expanded == identity.unpacked)
        tail = stream.read(META + 1)
        require(1024 <= len(tail) <= META and len(tail) % 512 == 0 and not any(tail))
    _left(budget)


def stage(programs, identity, sources, budget, *, reserve, sync):
    """Reserve both compressed files and one expanded copy. The second native stream compares in place."""
    needed = identity.github_size + 2 * LIMIT + META
    free, total = write_bound.disk_space(programs)
    require(free - needed >= write_bound.floor(total), 'space')
    with discovery.directory(programs, 0o700) as parent, reserve(programs, needed):
        with tempfile.TemporaryDirectory(prefix='.opencode-pair-', dir=programs) as temporary:
            root = Path(temporary)
            prepared = root / 'verified'
            prepared.mkdir(mode=0o700)
            path = prepared / 'opencode'
            with tempfile.TemporaryFile(dir=root) as github, tempfile.TemporaryFile(dir=root) as npm:
                sources.download(identity, github, npm, budget)
                with path.open('x+b') as entry:
                    _extract(github, identity, entry, budget, npm=False)
                    _extract(npm, identity, entry, budget, npm=True)
                    os.fchmod(entry.fileno(), 0o500)
                    sync(entry.fileno())
                    entry.seek(0)
                    executable = hashlib.file_digest(entry, 'sha256').hexdigest()
            with discovery.directory(root, 0o700) as folder, discovery.directory(prepared, 0o700) as tree:
                os.fchmod(tree.fd, 0o500)
                try:
                    sync(tree.fd)
                    pin = Pin(identity, executable, program_bundle.bundle_digest(prepared, Path('opencode')))
                    pin.verify_tree(prepared)
                    _left(budget)
                    try:
                        post_dir._rename_noreplace(prepared.name, pin.directory, folder.fd, parent.fd)
                    except FileExistsError:
                        pass
                    sync(parent.fd)
                finally:
                    if prepared.exists():
                        os.fchmod(tree.fd, 0o700)
            pin.verify(programs)
            _left(budget)
            return pin


@dataclass(frozen=True)
class Selection:
    pin: Pin
    generation: str


@dataclass(frozen=True)
class Receipt:
    key: str
    prior: Selection
    current: Selection
    published_at: datetime


@dataclass(frozen=True)
class Route:
    pool: str
    address: str
    model: str


@dataclass(frozen=True)
class Scope:
    prior: Selection
    routes: tuple[Route, Route]
    code: str
    contract: str


def contract():
    source = reader_stamp.files_stamp(('harness/opencode_digest.py', 'harness/opencode_release.py',
                                       'program_bundle.py', 'release_discovery.py'))
    require(source is not None)
    return hashlib.sha256(json.dumps([source, opencode_cases.contract(), POSITIVE]).encode()).hexdigest()


@dataclass(frozen=True)
class Trial:
    look: datetime
    scope: Scope
    candidate: Pin
    route: Route
    phase: str


@dataclass(frozen=True)
class Proof:
    trial: Trial
    cases: tuple[tuple[str, str], ...]
    positives: tuple[str, ...]
    cleaned: bool

    def matches(self, trial):
        return (self.trial == trial and self.cleaned is True and self.positives == POSITIVE
                and tuple(name for name, digest in self.cases) == opencode_cases.CASES
                and all(SHA.fullmatch(digest) for name, digest in self.cases))


@dataclass(frozen=True)
class Publication:
    key: str
    prior: Selection
    candidate: Pin
    look: datetime
    deadline: datetime
    requested_at: datetime
    receipt: Receipt | None = None
    slot: int = 0
    missed: int = 0
    result: str = 'pending'
    ended: bool = False


@dataclass(frozen=True)
class Action:
    reason: str
    recipients: tuple[str, ...]
    rollback: str = 'none'
    receipt: Receipt | None = None


def _binding(value, key, prior, pin, earliest, now):
    return (isinstance(value, Receipt) and value.key == key and value.prior == prior
            and isinstance(value.current, Selection) and value.current.pin == pin
            and isinstance(value.current.generation, str) and value.current.generation
            and value.current.generation != prior.generation and isinstance(value.published_at, datetime)
            and value.published_at.tzinfo is UTC and earliest <= value.published_at <= now)


class RouteCheck:
    """The journal serializes one program and durably saves immutable values before returning.

    No installed ports. Measurements and pin changes here are generated exercises only. A caller must
    supply exact scope and route receipt rereads, a remaining-time-aware publisher and keyed acknowledgements.
    """

    def __init__(self, programs, host, sources, journal, local, *, now, reserve, sync, recipients):
        require(host == ('Linux', 'x86_64', 'glibc') and set(recipients) == {'security', 'desk'}
                and len(set(recipients.values())) == 2 and all(recipients.values()))
        self.programs, self.sources = programs, sources
        self.journal, self.local, self.now = journal, local, now
        self.reserve, self.sync = reserve, sync
        self.recipients = (recipients['security'], recipients['desk'])

    def _remaining(self, end):
        at = _time(self.now)
        require(at >= self.last, 'clock-unknown')
        self.last = at
        seconds = (end - at).total_seconds()
        require(seconds > 0, 'expired')
        return seconds

    def _scope(self):
        scope = self.local.scope()
        require(scope.contract == contract() and SHA.fullmatch(scope.code)
                and scope.prior.generation and scope.prior.pin.source.platform == NATIVE)
        require(len(scope.routes) == 2 and len({r.pool for r in scope.routes}) == 2
                and len({r.address for r in scope.routes}) == 2)
        for route in scope.routes:
            pool = self.local.pool(route.pool)
            require(pool.name == route.pool and pool.kind == 'endpoint' and pool.paid_by_key is False
                    and loopback_endpoint(pool.endpoint) and route.model
                    and urlsplit(pool.endpoint).scheme in ('http', 'https') and not urlsplit(pool.endpoint).username
                    and route.address == hashlib.sha256(pool.endpoint.encode()).hexdigest())
        scope.prior.pin.verify(self.programs)
        return scope

    def _exact(self, pin, end):
        verdict = self.sources.verify_exact(pin.source, remaining=self._remaining(end))
        require(verdict == 'unchanged', verdict)
        pin.verify(self.programs)
        self._remaining(end)

    def _check(self, trial, end):
        proof = self.local.retained(trial)
        require(isinstance(proof, Proof) and proof.matches(trial)
                and self.journal.read('proof', trial) == proof, 'proof-missing')
        self._remaining(end)

    def _qualify(self, scope, pin, look, end):
        trials = []
        for phase, minutes in (('rehearsal', 30), ('fixed', 50)):
            due = end - timedelta(minutes=60 - minutes)
            for route in scope.routes:
                trial = Trial(look, scope, pin, route, phase)
                self._exact(pin, due)
                require(self._scope() == scope)
                proof = self.local.measure(trial, remaining=self._remaining(due))
                require(isinstance(proof, Proof) and proof.matches(trial), 'proof-missing')
                self._remaining(due)
                self.journal.save('proof', trial, proof)
                self._check(trial, due)
                trials.append(trial)
        return trials

    def _prepare(self, key, look, end):
        scope = self._scope()
        before = scope.prior.pin.source
        due = look + timedelta(minutes=10)
        budget = _budget(self._remaining(due), self.sources.clock)
        v = self.sources.latest(budget)
        high = self.journal.read('latest', NATIVE) or before.version
        if version(v) < max(version(high), version(before.version)):
            if version(v) < version(before.version):
                self._incident(scope.prior, 'regression', v)
            else:
                self._raise(f'opencode-regression-{high}-{v}', 'regression')
            return 'older'
        self.journal.save('latest', NATIVE, v)
        previous = self.journal.read('source', (NATIVE, v))
        if v == before.version:
            require(previous is None or previous == before, 'changed')
            previous = before
        try:
            identity = self.sources.identify(v, budget, previous)
        except Hold as error:
            if error.reason in ('changed', 'withdrawn') and v == before.version:
                self._incident(scope.prior, error.reason, f'{v}-{before.release_id}')
                return error.reason
            raise
        self.journal.save('source', (NATIVE, v), identity)
        if v == before.version:
            return 'equal'
        current_size = (self.programs / scope.prior.pin.directory / 'opencode').stat().st_size
        require(current_size <= 4 * identity.unpacked and identity.unpacked <= 4 * current_size)
        pin = stage(self.programs, identity, self.sources, budget, reserve=self.reserve, sync=self.sync)
        self._remaining(due)
        trials = self._qualify(scope, pin, look, end)
        checked = end - timedelta(minutes=2)
        for trial in trials:
            self._check(trial, checked)
        require(self._scope() == scope)
        self._remaining(checked)
        self._exact(pin, end)
        require(self._scope() == scope)
        for trial in trials:
            self._check(trial, end)
        pin.verify(self.programs)
        require(self.local.current() == scope.prior)
        self._remaining(end)
        publication = Publication(key, scope.prior, pin, look, end, _time(self.now))
        self.journal.save('publication', key, publication)
        try:
            self.local.publish(scope.prior, pin, key=key, remaining=self._remaining(end))
        except OSError:
            pass  # only the durable receipt can settle the intent
        return self._recover(publication).result

    def daily(self, look, *, extended_testing=False):
        """One supplied daily look. A cut after reservation never starts a second discovery or trial."""
        with self.journal.lock() as acquired:
            if not acquired:
                return 'busy'
            now = self.last = _time(self.now)
            require(look.tzinfo is UTC and look <= now and look.date() == now.date(), 'clock-unknown')
            key = 'opencode-' + look.date().isoformat()
            saved = self.journal.read('daily', key)
            if saved is not None:
                return saved[1]
            if (any(p.receipt is None for p in self.journal.values('publication'))
                    or any(a.rollback in ('due', 'pending') for a in self.journal.values('action'))):
                return 'pending'
            self.journal.save('daily', key, (look, 'interrupted'))
            try:
                result = self._prepare(key, look, look + (2 * HOUR if extended_testing is True else HOUR))
            except BAD as error:
                result = error.reason if isinstance(error, Hold) else 'unproved'
                if result in ('changed', 'withdrawn', 'mismatch'):
                    self._raise(key, result)
            self.journal.save('daily', key, (look, result))
            self._actions()
            return result

    def _recover(self, publication):
        try:
            found = self.local.receipt(publication.key)
            now = _time(self.now)
            if not _binding(found, publication.key, publication.prior, publication.candidate,
                            publication.requested_at, now):
                return publication
            result = 'published' if self.local.current() == found.current else 'superseded'
            if result == 'published':
                found.current.pin.verify(self.programs)
            if found.published_at >= publication.deadline:
                result = 'late'
            updated = replace(publication, receipt=found, result=result)
            self.journal.save('publication', publication.key, updated)
            return updated
        except BAD:
            return publication

    def _incident(self, prior, reason, reference):
        now = _time(self.now)
        for publication in self.journal.values('publication'):
            receipt = publication.receipt
            if (receipt and receipt.current == prior
                    and receipt.published_at <= now < receipt.published_at + DAY):
                self._raise(publication.key, reason, receipt)
                return
        self._raise(f'opencode-{prior.generation}-{reason}-{reference}', reason)

    def _raise(self, key, reason, receipt=None):
        if self.journal.read('action', key) is None:
            action = Action(reason, self.recipients, 'due' if receipt else 'none', receipt)
            self.journal.save('action', key, action)

    def _rollback(self, key, action):
        """Consume a single mutation intent. Recovery only reads its receipt, even after a lost reply."""
        receipt = action.receipt
        expected, prior = receipt.current, receipt.prior.pin
        mutation = key + '-restore'
        if action.rollback == 'due':
            if self.local.current() != expected:
                return replace(action, rollback='superseded')
            prior.verify(self.programs)
            action = replace(action, rollback='pending')
            self.journal.save('action', key, action)
            self.local.rollback(expected, prior, key=mutation)
        found = self.local.receipt(mutation)
        if _binding(found, mutation, expected, prior, receipt.published_at, _time(self.now)):
            if self.local.current() == found.current:
                prior.verify(self.programs)
                return replace(action, rollback='restored')
        return action

    def _actions(self):
        for key in self.journal.keys('action'):
            action = self.journal.read('action', key)
            if action.rollback in ('due', 'pending'):
                try:
                    action = self._rollback(key, action)
                    self.journal.save('action', key, action)
                except BAD:
                    action = self.journal.read('action', key)
            for recipient in action.recipients:
                try:
                    acknowledged = self.local.alarm(recipient, f'{key}-{recipient}', action.reason)
                except BAD:
                    continue
                if acknowledged is True:
                    action = replace(action, recipients=tuple(r for r in action.recipients if r != recipient))
                    self.journal.save('action', key, action)

    def _watch(self, publication):
        if publication.receipt is None:
            publication = self._recover(publication)
            if publication.receipt is None:
                return 'pending'
        saved = self.journal.read('daily', publication.key)
        if saved and saved[1] in ('interrupted', 'pending'):
            self.journal.save('daily', publication.key, (publication.look, publication.result))
        if publication.ended:
            return publication.result
        start = publication.receipt.published_at
        now = _time(self.now)
        elapsed = now - start
        slot = elapsed // HOUR
        if self.journal.read('action', publication.key) is not None or elapsed >= DAY:
            publication = replace(publication, ended=True,
                                  missed=publication.missed + (23 - publication.slot if elapsed >= DAY else 0))
        elif slot > publication.slot:
            result = self.sources.verify_exact(publication.candidate.source,
                                               remaining=(start + DAY - now).total_seconds())
            if not now <= _time(self.now) < start + DAY:
                result = 'unreachable'
            if result in ('changed', 'withdrawn'):
                self._raise(publication.key, result, publication.receipt)
            elif result == 'mismatch':
                self._raise(publication.key + '-mismatch', result)
            publication = replace(publication, slot=slot, missed=publication.missed + slot - publication.slot - 1,
                                  result=result, ended=result in ('changed', 'withdrawn'))
        elif slot < publication.slot:
            return 'clock-unknown'
        else:
            return publication.result
        self.journal.save('publication', publication.key, publication)
        return publication.result

    def recover(self):
        """One external entry, including pending actions beyond expiry. Never asks for a latest version."""
        with self.journal.lock() as acquired:
            if not acquired:
                return ['busy']
            results = [self._watch(p) for p in self.journal.values('publication')]
            self._actions()
            return results
