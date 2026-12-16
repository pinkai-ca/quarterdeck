"""Dormant OpenCode 1 route. No transport, live admission, journal or default writer is installed here.

The caller supplies a single-hop anonymous transport, an attestation verifier, a staging barrier, generated
measurements and the host publication ports. Only an exact-version read can be used by a watch.
"""

from __future__ import annotations

import base64
from collections import Counter
from contextlib import ExitStack, contextmanager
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
import ssl
import stat
import tarfile
import zlib
import tempfile
from typing import Callable
from urllib.parse import urlsplit

from .. import post_dir, program_bundle, release_discovery as discovery, write_bound
from ..ship import ShipError, loopback_endpoint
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


def _fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _tag_digest(data):
    """Compare the whole asset inventory, independent of order and download activity."""
    assets = []
    for row in data['assets']:
        name, size, digest = row['name'], row['size'], row['digest']
        require(isinstance(name, str) and name and type(size) is int and size >= 0
                and isinstance(digest, str) and digest)
        assets.append((name, size, digest))
    return _fingerprint([data['tag_name'], data['id'], data['html_url'], sorted(assets)])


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


# Only failures observed at the transport boundary of exact metadata requests.
ORIGINS = {'native': 'registry.npmjs.org', 'wrapper': 'registry.npmjs.org', 'github': 'api.github.com'}


def _transient(cause):
    return (type(cause) is int and (cause in (408, 429) or 500 <= cause <= 599)
            or cause in ('timeout', 'connection', 'tls'))


@dataclass(frozen=True)
class Failure:
    origin: str
    endpoint: str
    version: str
    look: datetime
    cause: str | int


class Temporary(Hold):
    def __init__(self, cause):
        super().__init__('unreachable')
        self.cause = cause


@dataclass(frozen=True)
class NativeProof:
    npm_sha512: str
    npm_shasum: str
    unpacked: int
    signatures: tuple[str, ...]

    def has_signatures(self):
        return (type(self.signatures) is tuple and 1 <= len(self.signatures) <= 4
                and all(type(item) is str and SHA.fullmatch(item) for item in self.signatures))

    def retains(self, prior):
        """An extra verified signature cannot substitute for a missing original."""
        return (isinstance(prior, NativeProof) and prior.has_signatures()
                and replace(self, signatures=prior.signatures) == prior
                and Counter(self.signatures) >= Counter(prior.signatures))


@dataclass(frozen=True)
class HostProof:
    github_sha256: str
    github_size: int
    release_id: int
    attested: bool


@dataclass(frozen=True)
class Publisher:
    """Verified proofs and stable metadata hashes from the same successful three reads."""

    native: NativeProof
    github: HostProof
    package_digest: str
    wrapper_digest: str
    tag_digest: str


@dataclass(frozen=True)
class Deferral:
    """Saved as the final daily outcome. A reservation without this outcome grants nothing."""

    version: str
    first_seen: datetime
    look: datetime
    missed_target: datetime
    failures: tuple[Failure, ...]
    native: NativeProof | None
    github: HostProof | None
    require_attestation: bool

    def confirmed(self, ledger):
        endpoints = set()
        for fact in self.failures:
            if (not isinstance(fact, Failure) or fact.endpoint not in ORIGINS or fact.endpoint in endpoints
                    or ORIGINS[fact.endpoint] != fact.origin or fact.version != self.version
                    or fact.look != self.look or fact.look.tzinfo is not UTC or not _transient(fact.cause)
                    or ledger.outage(self.look, fact.endpoint) != fact):
                return False
            endpoints.add(fact.endpoint)
        return (self.first_seen.tzinfo is UTC and self.first_seen <= self.look and self.look.tzinfo is UTC
                and self.missed_target == self.look + HOUR and type(self.require_attestation) is bool
                and bool(endpoints & {'native', 'github'})
                and (self.native is None and 'native' in endpoints or isinstance(self.native, NativeProof)
                     and self.native.has_signatures() and 0 < self.native.unpacked <= LIMIT + META
                     and re.fullmatch('[a-f0-9]{128}', self.native.npm_sha512)
                     and re.fullmatch('[a-f0-9]{40}', self.native.npm_shasum))
                and (self.github is None and 'github' in endpoints or isinstance(self.github, HostProof)
                     and SHA.fullmatch(self.github.github_sha256) and 0 < self.github.github_size <= LIMIT
                     and self.github.release_id > 0 and type(self.github.attested) is bool
                     and (not self.github.attested or self.require_attestation)))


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
        with self.journal.lock(wait=True) as acquired:
            require(acquired, 'busy')
            saved = self.journal.read('retry', origin)
            count = min(6, saved[0] + 1) if saved else 1
            self.journal.save('retry', origin, (count, _time(self.now) + timedelta(minutes=2 ** (count - 1))))

    def success(self, origin, status, size, digest):
        with self.journal.lock(wait=True) as acquired:
            require(acquired, 'busy')
            self.journal.save('transport', origin, (status, size, digest))
            self.journal.save('retry', origin, None)

    def record_outage(self, fact):
        with self.journal.lock(wait=True) as acquired:
            require(acquired and self.outage(fact.look, fact.endpoint) is None, 'unproved')
            self.journal.save('outage', (fact.look, fact.endpoint), fact)

    def outage(self, look, endpoint):
        return self.journal.read('outage', (look, endpoint))

    def repeated(self):
        return [origin for origin in self.journal.keys('retry')
                if (self.journal.read('retry', origin) or (0,))[0] >= 2]


@dataclass(frozen=True)
class Sources:
    """GET returns one response context with status, length, location and read(n). No implicit redirects.

    The injected source ledger allows or backs off each origin independently and surfaces repeated failures.
    A verifier must affirm absence or verify the exact archive subject, publisher, tag and approved signing identity.
    """

    get: Callable
    attest: Callable
    signature: Callable
    ledger: Backoff
    clock: Callable
    confirmation: Callable | None = None
    discovering: bool = False

    def _read(self, url, output, budget, *, confirm=False, asset=False, size=None, npm=False):
        for hop in range(2):
            origin = urlsplit(url).netloc
            require(self.ledger.allowed(origin), 'unreachable')
            try:
                timeout = min(10, _left(budget))
                with ExitStack() as stack:
                    try:
                        response = stack.enter_context(self.get(url, timeout=timeout, proxies={}, redirects=False))
                    except (TimeoutError, ConnectionError, ssl.SSLError) as failure:
                        if not self.discovering or isinstance(failure, ssl.SSLCertVerificationError):
                            raise
                        cause = 'timeout' if isinstance(failure, TimeoutError) else (
                            'tls' if isinstance(failure, ssl.SSLError) else 'connection')
                        raise Temporary(cause) from None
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
                    if self.discovering and _transient(status):
                        raise Temporary(status)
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
            except (Missing, Temporary):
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
            _left(budget)
            if self.confirmation is None:
                raise Hold('unreachable') from None
            raise Hold(self.confirmation(url)) from None
        try:
            data = _object(body.getvalue())
        except BAD:
            self.ledger.failure(urlsplit(url).netloc)
            raise Hold('unreachable') from None
        return data, complete, (urlsplit(url).netloc, 200, body.tell(), digest)

    def latest(self, budget, *, seen=None):
        data, _, log = self._metadata(ROOT + '/latest', budget)
        try:
            v = data['version']
            version(v)
        except BAD:
            self.ledger.failure('registry.npmjs.org')
            raise Hold() from None
        named = data.get('name') == 'opencode-ai'
        listed = named and 'deprecated' not in data
        known = seen(v, listed=listed) if seen is not None else False
        if named and known and isinstance(data.get('deprecated'), str) and data['deprecated']:
            raise Hold('withdrawn')
        require(listed)
        if not isinstance(data.get('optionalDependencies'), dict) or PACKAGE not in data['optionalDependencies']:
            self.ledger.failure('registry.npmjs.org')
            raise Hold('unreachable')
        if data['optionalDependencies'][PACKAGE] != v:
            self.ledger.failure('registry.npmjs.org')
            raise Hold('mismatch')
        self.ledger.success(*log)
        return v

    def _github(self, v, expected, budget, require_attestation, staged=False):
        data, complete, log = self._metadata(f'{upstream.RELEASE_API}/tags/v{v}', budget,
                                              confirm=expected is not None)
        require(data['tag_name'] == f'v{v}' and data['html_url'] == f'{upstream.REPOSITORY}/releases/tag/v{v}',
                'changed' if (self.discovering or staged) and expected else 'unproved')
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
        tag = _tag_digest(data) if staged else None
        proof = self.attest(asset, data, remaining=_left(budget))
        require(proof in ('absent', 'verified'))
        require(proof == 'verified' or not (require_attestation or expected and expected.attested
                                            or 'attestations' in data),
                'changed' if (self.discovering or staged) and expected and expected.attested else 'unproved')
        self.ledger.success(*log)
        return asset, number, proof == 'verified', tag

    def _native(self, v, expected, budget):
        data, _, log = self._metadata(f'{REGISTRY}/{PACKAGE}/{v}', budget, confirm=expected is not None)
        require(data['name'] == PACKAGE and data['version'] == v,
                'changed' if self.discovering and expected else 'mismatch')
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
        require(type(signatures) is list and 1 <= len(signatures) <= 4)
        payload = f"{PACKAGE}@{v}:{dist['integrity']}".encode()
        for entry in signatures:
            require(entry['keyid'] == KEY and type(entry['sig']) is str and len(entry['sig']) <= 1024)
            sig = base64.b64decode(entry['sig'], validate=True)
            require(sig and self.signature(KEY, payload, sig, remaining=_left(budget)) is True)
        unpacked = dist['unpackedSize']
        require(type(unpacked) is int and 0 < unpacked <= LIMIT + META)
        # Compare verified signatures separately. All other native metadata stays bound.
        native = NativeProof(sri, shasum, unpacked, tuple(sorted(map(_fingerprint, signatures))))
        package = _fingerprint({**data, 'dist': {**dist, 'signatures': []}})
        return native, package, log

    def _wrapper(self, v, expected, budget):
        root, _, root_log = self._metadata(f'{ROOT}/{v}', budget)
        require(root['name'] == 'opencode-ai' and root['version'] == v, 'mismatch')
        if expected and isinstance(root.get('deprecated'), str) and root['deprecated']:
            raise Hold('withdrawn')
        require('deprecated' not in root)
        require(root['optionalDependencies'][PACKAGE] == v, 'mismatch')
        return root_log

    def _npm(self, v, expected, budget):
        native, package, log = self._native(v, expected, budget)
        root_log = self._wrapper(v, expected, budget)
        self.ledger.success(*log)
        self.ledger.success(*root_log)
        return native, package, root_log[3]

    def discover(self, v, budget, *, look, prior, require_attestation, retain=None):
        """Read all three exact endpoints once. Only a complete account of the outcomes can grant another look."""
        version(v)
        reader = replace(self, discovering=True)
        native = github = None
        outages, failures = [], []
        # Delay outage backoff until the second registry endpoint has also had its one reading.
        for endpoint in ('native', 'wrapper', 'github'):
            try:
                if endpoint == 'native':
                    old = prior.native if prior else None
                    native, package, log = reader._native(v, old, budget)
                    if old:
                        require(native.retains(old), 'changed')
                    self.ledger.success(*log)
                elif endpoint == 'wrapper':
                    wrapper = reader._wrapper(v, prior, budget)
                    self.ledger.success(*wrapper)
                else:
                    old = prior.github if prior else None
                    asset, number, verified, tag = reader._github(v, old, budget, require_attestation,
                                                                  staged=retain is not None)
                    github = HostProof(asset.digest, asset.size, number, verified)
            except Temporary as error:
                fact = Failure(ORIGINS[endpoint], endpoint, v, look, error.cause)
                self.ledger.record_outage(fact)
                outages.append(fact)
            except BAD as error:
                origin = ORIGINS[endpoint]
                reason = error.reason if isinstance(error, Hold) else 'unreachable'
                if reason != 'unreachable' or not isinstance(error, Hold):
                    self.ledger.failure(origin)
                failures.append(reason)
        for origin in {fact.origin for fact in outages}:
            self.ledger.failure(origin)
        for reason in ('changed', 'withdrawn', 'mismatch'):
            if reason in failures:
                raise Hold(reason)
        require(not failures, 'unreachable')
        _left(budget)
        if outages:
            # Do not re-open a fully observed platform pair on a wrapper-only failure.
            require(native is None or github is None, 'unreachable')
            if prior is not None:
                native = native or prior.native
                github = github or prior.github
            return Deferral(v, prior.first_seen if prior else look, look, look + HOUR, tuple(outages),
                            native, github, require_attestation or bool(github and github.attested))
        identity = Identity(v, NATIVE, github.github_sha256, github.github_size, github.release_id,
                            native.npm_sha512, native.npm_shasum, native.unpacked, github.attested)
        if retain is not None:
            retain(Publisher(native, github, package, wrapper[3], tag))
        return identity

    def identify(self, v, budget, expected=None, *, require_attestation=False, publisher=None):
        version(v)
        errors = []
        results = []
        for origin, read, extra in (('registry.npmjs.org', self._npm, ()),
                                    ('api.github.com', self._github, (require_attestation, publisher is not None))):
            try:
                results.append(read(v, expected, budget, *extra))
            except BAD as error:
                reason = error.reason if isinstance(error, Hold) else 'unreachable'
                if reason in ('withdrawn', 'changed'):
                    raise
                if reason not in ('confirming', 'unreachable') or not isinstance(error, Hold):
                    self.ledger.failure(origin)
                errors.append(reason)
        if 'confirming' in errors:
            raise Hold('confirming')
        if errors:
            raise Hold('mismatch' if 'mismatch' in errors else 'unreachable')
        _left(budget)
        (native, package, wrapper), (asset, number, attested, tag) = results
        if publisher is not None:
            github = HostProof(asset.digest, asset.size, number, attested)
            require(native.retains(publisher.native) and github == publisher.github
                    and package == publisher.package_digest and wrapper == publisher.wrapper_digest
                    and tag == publisher.tag_digest, 'changed')
        return Identity(v, NATIVE, asset.digest, asset.size, number,
                        native.npm_sha512, native.npm_shasum, native.unpacked, attested)

    def verify_exact(self, identity, *, remaining, publisher=None):
        try:
            current = self.identify(identity.version, _budget(remaining, self.clock), identity, publisher=publisher)
            return 'unchanged' if current == identity else 'unproved'
        except Hold as error:
            outcomes = ('withdrawn', 'changed', 'unreachable', 'mismatch', 'confirming')
            return error.reason if error.reason in outcomes else 'unproved'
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


def _named(path, fd):
    try:
        return os.path.samestat(path.lstat(), os.fstat(fd))
    except FileNotFoundError:
        return False


def _discard_stage(parent, name, tree, created):
    # A lost rename reply may leave the open descriptor pointing at the published bundle.
    # Never walk a reused scratch name or make a moved directory writable.
    scratch = parent.path / name
    if not _named(scratch, tree.fd):
        return
    if created is not None:
        path = tree.path / 'opencode'
        if not _named(path, created):
            return
        os.fchmod(tree.fd, 0o700)
        path.unlink()
    if _named(scratch, tree.fd):
        os.rmdir(name, dir_fd=parent.fd)


def _compare(path, created, github, npm, identity, budget, sync):
    with os.fdopen(discovery.owned_file(path, os.O_RDWR), 'r+b') as entry:
        require(os.path.sameopenfile(entry.fileno(), created))
        _extract(github, identity, entry, budget, npm=False)
        _extract(npm, identity, entry, budget, npm=True)
        os.fchmod(entry.fileno(), 0o500)
        require(sync(entry.fileno()) is not False, 'sync-failed')
        entry.seek(0)
        return hashlib.file_digest(entry, 'sha256').hexdigest()


def stage(programs, identity, sources, budget, *, reserve, sync):
    """Reserve both compressed files and one expanded copy. The second native stream compares in place."""
    needed = identity.github_size + 2 * LIMIT + META
    free, total = write_bound.disk_space(programs)
    require(free - needed >= write_bound.floor(total), 'space')
    with discovery.directory(programs, 0o700) as parent, reserve(programs, needed):
        with tempfile.TemporaryFile(dir=parent.path) as github, tempfile.TemporaryFile(dir=parent.path) as npm:
            sources.download(identity, github, npm, budget)
            # A sealed directory can be renamed without changing its parent link.
            scratch = Path(tempfile.mkdtemp(prefix='.opencode-pair-', dir=parent.path))
            prepared = programs / scratch.name
            with discovery.directory(scratch, 0o700) as tree, ExitStack() as held:
                created = None
                published = False
                try:
                    # Pin the original inode for cleanup. Close the writer before publication.
                    path = tree.path / 'opencode'
                    created = discovery.owned_file(path, os.O_RDONLY | os.O_CREAT | os.O_EXCL)
                    held.callback(os.close, created)
                    executable = _compare(path, created, github, npm, identity, budget, sync)
                    os.fchmod(tree.fd, 0o500)
                    require(sync(tree.fd) is not False, 'sync-failed')
                    pin = Pin(identity, executable, program_bundle.bundle_digest(prepared, Path('opencode')))
                    pin.verify_tree(prepared)
                    _left(budget)
                    require(_named(programs, parent.fd) and _named(prepared, tree.fd) and _named(path, created))
                    try:
                        post_dir._rename_noreplace(prepared.name, pin.directory, parent.fd, parent.fd)
                    except FileExistsError:
                        pass  # Verify the existing destination against both freshly compared archives.
                    else:
                        published = True
                    require(sync(parent.fd) is not False, 'sync-failed')
                    pin.verify(programs)
                    _left(budget)
                    return pin
                finally:
                    if not published:
                        _discard_stage(parent, scratch.name, tree, created)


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
    source = reader_stamp.files_stamp(('harness/opencode_digest.py', 'harness/opencode_staged.py',
                                       'harness/opencode_release.py',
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
class Candidate:
    look: datetime
    identity: Identity | None = None
    spent: bool = False
    attempt_look: datetime | None = None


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
    checking: bool = False
    confirmations: tuple[tuple[str, datetime], ...] = ()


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
    """The journal serializes transitions and durably saves immutable values before returning.

    lock(wait=True) waits only for short transitions. work(key) gives a nonblocking process lifetime
    lock for one daily worker, one publication check or one alarm and rollback duty.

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

    @contextmanager
    def _transition(self):
        # Only short journal transitions share this lock. Work locks are independent by duty.
        with self.journal.lock(wait=True) as acquired:
            require(acquired, 'busy')
            yield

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
                with self._transition():
                    self.journal.save('proof', trial, proof)
                self._check(trial, due)
                trials.append(trial)
        return trials

    def missed_targets(self):
        """Expose the original look, target and cause of every deferral, including after a later pass."""
        with self._transition():
            rows = [saved[2] for saved in self.journal.values('daily')
                    if len(saved) == 3 and saved[1] == 'source-outage']
        return sorted(rows, key=lambda row: row.look)

    def _previous(self, look):
        """Only the immediately preceding scheduled UTC day can authorize this day's single claim."""
        key = 'opencode-' + (look.date() - DAY).isoformat()
        saved = self.journal.read('daily', key)
        if (not isinstance(saved, tuple) or len(saved) != 3 or saved[1] != 'source-outage'
                or not isinstance(saved[2], Deferral)):
            return None
        first, _, prior = saved
        if (prior.look == first and first.date() + DAY == look.date() and look >= prior.missed_target
                and prior.confirmed(self.sources.ledger)):
            return prior
        return None

    def _prepare(self, key, look, end, prior, staged=None):
        scope = self._scope()
        before = scope.prior.pin.source
        due = look + timedelta(minutes=10)
        budget = _budget(self._remaining(due), self.sources.clock)
        fresh = False
        known = None

        def seen(v, *, listed):
            # Even a later rejection of the wrapper cannot turn this version into an unseen candidate.
            nonlocal fresh, known
            with self._transition():
                name = (NATIVE, v)
                saved = self.journal.read('candidate', name)
                if v == before.version or (isinstance(saved, Candidate) and isinstance(saved.identity, Identity)
                                           and saved.identity.version == v and saved.identity.platform == NATIVE):
                    known = v
                if saved is None:
                    self.journal.save('candidate', name, Candidate(look, before if v == before.version else None))
                    fresh = True
                if listed:
                    high = self.journal.read('latest', NATIVE) or before.version
                    if version(v) > version(high):
                        self.journal.save('latest', NATIVE, v)
                return known is not None

        def incident(v, reason):
            with self._transition():
                if v == before.version:
                    self._incident(scope.prior, reason, f'{v}-{before.release_id}')
                else:
                    self._raise(f'opencode-{v}-{reason}', reason)
            return reason

        try:
            v = self.sources.latest(budget, seen=seen)
        except Hold as error:
            if error.reason == 'withdrawn' and known is not None:
                return incident(known, error.reason)
            raise
        name = (NATIVE, v)
        with self._transition():
            high = self.journal.read('latest', NATIVE) or before.version
            if version(v) < max(version(high), version(before.version)):
                if version(v) < version(before.version):
                    self._incident(scope.prior, 'regression', v)
                else:
                    self._raise(f'opencode-regression-{high}-{v}', 'regression')
                return 'older'
            claim = self.journal.read('candidate', name)
            require(isinstance(claim, Candidate))
            if before.attested or claim.identity and claim.identity.attested:
                self.journal.save('attested', NATIVE, True)
            strongest = self.journal.read('attested', NATIVE) is True
            if prior and prior.version == v:
                require(not fresh and prior.first_seen == claim.look)
                strongest |= prior.require_attestation
            else:
                prior = None
            eligible = (v != before.version and claim.identity is None and claim.spent is False
                        and claim.attempt_look is None and (fresh or prior is not None))
        try:
            if eligible:
                proofs = []
                identity = self.sources.discover(v, budget, look=look, prior=prior, require_attestation=strongest,
                                                 retain=proofs.append if staged is not None else None)
            else:
                identity = self.sources.identify(v, budget, claim.identity, require_attestation=strongest)
            if isinstance(identity, Deferral):
                self._remaining(due)
                if identity.native:
                    self._size(scope, identity.native.unpacked)
                require(self._scope() == scope and identity.confirmed(self.sources.ledger))
                return identity
            if claim.identity is not None:
                require(replace(identity, attested=claim.identity.attested) == claim.identity, 'changed')
            if v == before.version:
                require(replace(identity, attested=before.attested) == before, 'changed')
        except Hold as error:
            if error.reason in ('changed', 'withdrawn'):
                return incident(v, error.reason)
            raise
        if eligible:
            require(self._scope() == scope)
            self._size(scope, identity.unpacked)
            self._remaining(due)
        with self._transition():
            require(self.journal.read('candidate', name) == claim, 'changed')
            if identity.attested:
                self.journal.save('attested', NATIVE, True)
            require(identity.attested or not self.journal.read('attested', NATIVE))
            claim = replace(claim, identity=identity)
            self.journal.save('candidate', name, claim)
            if v == before.version:
                return 'equal'
            if claim.spent:
                return 'spent'
            if not eligible:
                return 'expired'
            require(not self._pending(), 'pending')
            spent = replace(claim, spent=True, attempt_look=look)
            self.journal.save('candidate', name, spent)
        pin = stage(self.programs, identity, self.sources, budget, reserve=self.reserve, sync=self.sync)
        self._remaining(due)
        if staged is not None:
            from . import opencode_staged

            require(type(staged) is opencode_staged.StagedRoutes and len(proofs) == 1)
            try:
                opencode_staged._collect(self, staged, key, look, scope, pin, proofs[0], spent)
            except ShipError:
                raise Hold('unproved') from None
            return 'evidence'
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
        with self._transition():
            require(self.journal.read('publication', key) is None, 'pending')
            require(not self._pending(), 'pending')
            self.journal.save('publication', key, publication)
        try:
            self.local.publish(scope.prior, pin, key=key, remaining=self._remaining(end))
        except OSError:
            pass  # only the durable receipt can settle the intent
        return self._recover(publication).result

    def _size(self, scope, unpacked):
        size = (self.programs / scope.prior.pin.directory / 'opencode').stat().st_size
        require(size <= 4 * unpacked and unpacked <= 4 * size)

    def _pending(self):
        return (any(p.receipt is None for p in self.journal.values('publication'))
                or any(a.rollback in ('due', 'pending') for a in self.journal.values('action')))

    def daily(self, look, *, extended_testing=False, staged=None):
        """Reserve this day before discovery. A daily worker excludes only other daily workers."""
        require(staged is None or extended_testing is False)
        with self.journal.work('daily') as owned:
            if not owned:
                return 'busy'
            now = self.last = _time(self.now)
            require(look.tzinfo is UTC and look <= now and look.date() == now.date(), 'clock-unknown')
            key = 'opencode-' + look.date().isoformat()
            with self.journal.lock() as acquired:
                if not acquired:
                    return 'busy'
                saved = self.journal.read('daily', key)
                if saved is not None:
                    # A prior collection is spent. Only a fresh, independent read can show its evidence.
                    return 'spent' if saved[1] == 'evidence' else saved[1]
                if self._pending():
                    return 'pending'
                # This exclusive daily reservation also consumes yesterday's exception before any source read.
                self.journal.save('daily', key, (look, 'interrupted'))
            try:
                prior = self._previous(look)
                result = self._prepare(key, look, look + (2 * HOUR if extended_testing is True else HOUR), prior, staged)
            except BAD as error:
                result = error.reason if isinstance(error, Hold) else 'unproved'
                if result in ('changed', 'withdrawn', 'mismatch'):
                    with self._transition():
                        self._raise(key, result)
            with self._transition():
                if isinstance(result, Deferral):
                    claim = self.journal.read('candidate', (NATIVE, result.version))
                    if (claim == Candidate(result.first_seen) and not self._pending()
                            and self.journal.read('daily', key) == (look, 'interrupted')):
                        if result.require_attestation:
                            self.journal.save('attested', NATIVE, True)
                        # This single durable write both ends the failed look and grants the next one.
                        self.journal.save('daily', key, (look, 'source-outage', result))
                        result = 'source-outage'
                    else:
                        result = 'unproved'
                if result != 'source-outage':
                    recovered = self.journal.read('publication', key)
                    if recovered and recovered.receipt and result == 'pending':
                        result = recovered.result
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
            with self._transition():
                current = self.journal.read('publication', publication.key)
                if current != publication:
                    return current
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
            current = self.local.current()
            require(isinstance(current, Selection) and current.generation)
            if current != expected:
                return replace(action, rollback='superseded')
            prior.verify(self.programs)
            action = replace(action, rollback='pending')
            with self._transition():
                self.journal.save('action', key, action)
            self.local.rollback(expected, prior, key=mutation)
        found = self.local.receipt(mutation)
        if _binding(found, mutation, expected, prior, receipt.published_at, _time(self.now)):
            current = self.local.current()
            require(isinstance(current, Selection) and current.generation)
            if current != found.current:
                return replace(action, rollback='restored-then-superseded')
            prior.verify(self.programs)
            return replace(action, rollback='restored')
        return action

    def _actions(self, keys=None):
        if keys is None:
            with self._transition():
                keys = tuple(self.journal.keys('action'))
        for key in keys:
            with self.journal.work('action-' + key) as acquired:
                if not acquired:
                    continue
                action = self.journal.read('action', key)
                if action.rollback in ('due', 'pending'):
                    try:
                        action = self._rollback(key, action)
                        with self._transition():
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
                        with self._transition():
                            self.journal.save('action', key, action)

    def _watch(self, key):
        # Work ownership ends automatically on exit. A reserved but unfinished hour can be resumed.
        with self.journal.work('watch-' + key) as acquired:
            if not acquired:
                return 'busy'
            publication = self.journal.read('publication', key)
            if publication.receipt is None:
                publication = self._recover(publication)
                if publication.receipt is None:
                    return 'pending'
            with self._transition():
                saved = self.journal.read('daily', key)
                if saved and saved[1] in ('interrupted', 'pending'):
                    self.journal.save('daily', key, (publication.look, publication.result))
                if publication.ended:
                    return publication.result
                start = publication.receipt.published_at
                now = _time(self.now)
                slot = (now - start) // HOUR
                incident = self.journal.read('action', key)
                if incident or now >= start + DAY:
                    missed = publication.missed
                    result = incident.reason if incident else publication.result
                    if now >= start + DAY:
                        missed += 23 - publication.slot + int(publication.checking)
                        if not incident and publication.checking:
                            result = 'unreachable'
                    updated = replace(publication, ended=True, checking=False, confirmations=(), missed=missed,
                                      result=result)
                    self.journal.save('publication', key, updated)
                    return result
                if slot < publication.slot:
                    return 'clock-unknown'
                if slot == publication.slot:
                    if not publication.checking:
                        return publication.result
                    if publication.confirmations and all(now - at < timedelta(seconds=60)
                                                         for _, at in publication.confirmations):
                        return 'confirming'
                else:
                    missed = publication.missed + slot - publication.slot - 1 + int(publication.checking)
                    publication = replace(publication, slot=slot, missed=missed, checking=True, confirmations=())
                    self.journal.save('publication', key, publication)
            return self._verify_hour(publication, now, start + (slot + 1) * HOUR)

    def _verify_hour(self, publication, now, end):
        key = publication.key
        outstanding = {}

        def missing(endpoint):
            nonlocal publication
            at = _time(self.now)
            if not now <= at < end:
                return 'unreachable'
            first = dict(publication.confirmations).get(endpoint)
            if first is not None:
                if at - first < timedelta(seconds=60):
                    outstanding[endpoint] = first
                    return 'confirming'
                with self._transition():
                    self._raise(key, 'withdrawn', publication.receipt)
                return 'withdrawn'
            if at + timedelta(seconds=60) >= end:
                return 'unreachable'
            outstanding[endpoint] = at
            publication = replace(publication, confirmations=(*publication.confirmations, (endpoint, at)))
            with self._transition():
                self.journal.save('publication', key, publication)
            return 'confirming'

        reader = replace(self.sources, confirmation=missing)
        result = reader.verify_exact(publication.candidate.source, remaining=(end - now).total_seconds())
        if not now <= _time(self.now) < end:
            result = 'unreachable'
        with self._transition():
            if result in ('changed', 'withdrawn'):
                self._raise(key, result, publication.receipt)
            elif result == 'mismatch':
                self._raise(key + '-mismatch', result)
            pending = result == 'confirming'
            updated = replace(publication, result=result, ended=result in ('changed', 'withdrawn'),
                              checking=pending, confirmations=tuple(outstanding.items()) if pending else ())
            self.journal.save('publication', key, updated)
        return result

    def recover(self):
        """One external entry, including pending actions beyond expiry. Never asks for a latest version."""
        with self.journal.lock() as acquired:
            if not acquired:
                return ['busy']
            publications = tuple(self.journal.keys('publication'))
            existing = set(self.journal.keys('action'))
        self._actions(existing)
        results = []
        for key in publications:
            results.append(self._watch(key))
            with self._transition():
                added = set(self.journal.keys('action')) - existing
            self._actions(added)
            existing.update(added)
        return results
