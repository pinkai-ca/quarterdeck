"""Dormant Antigravity release route, with the measured archive layout and its bounded fresh transfer. No launcher,
scheduler or default writer, and nothing builds the adapter.

Shaped as the Grok route is (grok_release), for the other unsigned, single-source program: the daily dispatcher owns
the original Look; daily discovery stages a new version and, at the fixed wait end, the caller supplies the saved
version to continue_wait. The proof owner calls start immediately before the first test. Publication and rollback
are keyed atomic comparisons of the complete expected pin.

The source, as Security read it on 24 November 2026: the updater's own manifest, one fixed URL on its Cloud Run host,
naming the latest version, its archive's URL on Google's storage host and that archive's SHA-512, 128 lowercase hex
characters. No signature, no manifest by version and no independent source is known; the absence of the first two is
not proven. So:

- the wait: the day from first sight that release_sources declares for an unsigned single source, with Grok's first
  reading, window, recovery at the next daily look only, and closure by a newer verified release;
- newest wins before promotion, at every check and even after testing starts: a higher latest supersedes the pending
  version visibly and it is never promoted, not on its object either. The newer one gets its own day from its first
  sight (kept if a reread saw it first), staged only by a daily look. Repeated supersession is surfaced for the desk;
- the rereads, just before the test and just before the move: the manifest must still list this version unchanged
  (a lower latest or an unreadable manifest holds), and the archive is read again in full. Another storage
  generation or MD5 at the same URL is a change (a replacement), and so is a complete read of the recorded length
  whose SHA-512 differs; the same metadata proves nothing. A known version's changed entry is checked before any other
  shortcut. Every change alarms Security and the desk and holds. A direct 403, 404 or 410 for the archive suspends
  progress and decides nothing by itself: once, at least a minute later and within the same budget, the whole
  comparison runs again, the manifest first. Meeting the absence again is a change (the archive missing); a fully
  verified recovery passes; anything else holds without an alarm. No absence outlives its comparison;
- the watch, for a day after the move, hourly: the listing, then a full fresh read of the archive with its SHA-512,
  revalidated past every cache. Once a newer one is latest, 'object only, not listed', with both manifests kept as
  data. A changed entry, a valid lower latest or, after a supersession, an equal one (a publisher rollback), another
  storage generation or MD5 (a replacement), a mutation, or a direct 403, 404 or 410 confirmed a minute later (a
  withdrawal) alarms and restores the previous copy. Anything unconfirmed is alarmed once, backed off and kept, never
  a restore; an hour left unchecked or unconfirmed at the day's end is alarmed and stays shown;
- the archive: its SHA-512 checked before it is unpacked; unpacked as regular files and folders alone, bounded, into a
  fresh folder whose tree must equal what was unpacked, then renamed once into a read-only folder by version and
  digest, never over another;
- a local baseline: a previous copy may also be the installed bytes already in use, retained unchanged as the sole
  member of `local-antigravity-<version>-<member SHA-256>`, which the archive form cannot be read as. It is verified
  only together with its immutable receipt beside the route's state (LocalReceipt): the member's SHA-256, the version
  its own bytes state, the pin and the receipt, at the daily look and again before a restore. It is a prior alone:
  saved priors are tagged by their origin (prior_of), a local candidate is refused (candidate_of), and it lowers no
  wait. Placing one, and its receipt, is a separate activation's.

The archive, as measured on 17 December 2026 (linux_amd64): one regular executable, `antigravity`, at its root and
nothing else, which LAYOUT ships as the adapter's default; no redirect on either host, and a missing object answered
404; the listings tried were refused. A transfer supplies a closing response with status, url, raw header pairs and
read(n); it must enforce the supplied limits (including the deadline on blocking I/O), verify TLS, follow no
redirect, expose unmodified bytes and, asked to revalidate, have every cache on the way revalidate with the origin.
Transfer is that transfer: the Claude and Codex routes' own curl transport (claude_release), confined to the two
fixed URL forms, with no-cache request directives, its pipes bounded and drained, and its process ended and reaped
on every exit.
"""

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
from selectors import DefaultSelector, EVENT_READ
import stat
import subprocess
import tarfile
import tempfile
import time
from typing import Callable
import zlib

from .. import program_bundle, release_chain as chain, release_discovery as discovery, write_bound
from ..post_dir import _rename_noreplace
from ..ship import ProgramPin, ShipError
from . import claude_release as transport
from .release_sources import wait_end


PROGRAM = 'antigravity'
MANIFEST = 'https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json'
ARCHIVE = re.compile(r'https://storage\.googleapis\.com/antigravity-public/antigravity-cli/'
                     r'(?P<version>(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2})-(?P<build>[1-9][0-9]{0,24})'
                     r'/linux-x64/cli_linux_x64\.tar\.gz')
TARGET = 'linux-x64'
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}')
SHA512 = re.compile(r'[a-f0-9]{128}')
MEMBER = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._+-]{0,127}(?:/[A-Za-z0-9_][A-Za-z0-9._+-]{0,127}){0,15}')
ENTRIES = 4096
UNPACKED_BYTES = discovery.PROGRAM_BYTES
ASSURANCE = 'the updater manifest only, SHA-512 over TLS, no publisher signature or independent source'
COMMIT_SECONDS = 10
HOUR = timedelta(hours=1)
DAY = 24 * HOUR
WINDOW = timedelta(minutes=chain.DEADLINES['verified'])
RECIPIENTS = ('security', 'desk')  # roles, resolved by the supplied alarm sender
MISSING = 'archive missing on reread'  # a direct absence met again by a whole comparison a minute later
ABSENT = 'archive absent on reread, unconfirmed'  # one direct absence: progress suspended, nothing decided
REPLACED = 'archive object replaced'  # another storage generation or MD5 at the same URL
CHANGED_BYTES = 'published SHA-512 changed'
CHANGED_MANIFEST = 'published manifest changed'
PUBLISHER_ROLLBACK = 'publisher rollback'  # a valid lower latest, or an equal one after a known supersession
WITHDRAWN = 'withdrawal confirmed'
UNABLE = 'unable to fetch'
REPEATED = 'repeated supersession prevents qualification'
CHANGES = (MISSING, REPLACED, CHANGED_BYTES, CHANGED_MANIFEST)
GONE = (403, 404, 410)  # a direct answer at the allowed origin that the object is not there
LOWER = 'latest lower than this version'
LISTED, UNAVAILABLE, HIGHER = 'listed', 'manifest unavailable', 'latest higher'  # the publisher's listing, as read
NOT_LISTED = 'object only, not listed'  # the evidence class of a published version after a newer one is latest
LOCAL = 'local-installed'  # the evidence class of a local baseline: bytes already in use here, no publisher archive
LOCAL_FOLDER = re.compile(r'local-antigravity-(?P<version>[0-9.]{5,29})-(?P<member>[a-f0-9]{64})')
VERSION_BYTES = b'0123456789.'  # a stated version is delimited by neither
ROUTE_STATE = 'antigravity-watch'  # the route's state folder in the release chain, where a local receipt stands
RECEIPT = '.baseline'
RETRY_SECONDS = discovery.RETRY.total_seconds()
TRANSFER_FLOOR = 0.01  # curl's --max-time is written to the millisecond, and a zero there would mean no limit
EARLY_BYTES = transport.BLOCK  # body bytes held while the final header block is still incomplete
REVALIDATE = {'Cache-Control': 'no-cache', 'Pragma': 'no-cache'}  # every cache on the way revalidates with the origin


class Hold(ValueError):
    """A fixed, reportable reason. Never include source text or callback exceptions."""


class Changed(Hold):
    """A proved change: a complete read that disagrees, or a manifest entry for this version that differs."""


class Unconfirmed(Hold):
    """No proof either way: wrong length, an interrupted read, a redirect, TLS or server failure."""


class Absent(Hold):
    """One direct 403, 404 or 410 at the recorded URL: no decision until a whole comparison a minute later meets it
    again (Adapter._compare), or the hour's confirmation does (Adapter._tick)."""


class Unreachable(OSError):
    """A transport failure, by a fixed reason. It proves nothing about the source."""


def require(ok, reason):
    if not ok:
        raise Hold(reason)


def version_of(text):
    require(isinstance(text, str) and VERSION.fullmatch(text), 'invalid Antigravity version')
    return tuple(map(int, text.split('.')))


def stamp(at):
    require(isinstance(at, datetime) and at.utcoffset() is not None, 'missing release time')
    return at.astimezone(UTC).isoformat()


def instant(text):
    value = datetime.fromisoformat(text)
    require(stamp(value) == text, 'invalid release time')
    return value


@dataclass(frozen=True)
class Layout:
    """What the archive holds: the executable's path in it, and with ALONE, nothing else."""

    entry: str
    alone: bool = False

    def __post_init__(self):
        require(isinstance(self.entry, str) and MEMBER.fullmatch(self.entry)
                and '..' not in self.entry.split('/') and type(self.alone) is bool, 'invalid archive layout')


# Measured on 17 December 2026 (linux_amd64, 1.5.32): one regular file at the archive's root, 0755, 355,177,448
# bytes, from a 126,349,382-byte archive; both well inside UNPACKED_BYTES and PROGRAM_BYTES. The adapter's default:
# any other entry, anything beside it (a folder included) or a non-executable member holds, with no fallback. An
# adapter given layout=None still holds before any request.
LAYOUT = Layout('antigravity', alone=True)


@dataclass(frozen=True)
class Release:
    """The manifest's three read fields, as the installer reads them. Any other field is data, never trusted."""

    version: str
    url: str
    sha512: str

    def __post_init__(self):
        version_of(self.version)
        found = isinstance(self.url, str) and ARCHIVE.fullmatch(self.url)
        require(found and found['version'] == self.version, 'archive URL outside the allowed host and path')
        require(isinstance(self.sha512, str) and SHA512.fullmatch(self.sha512), 'invalid manifest SHA-512')


def _unique(pairs):
    keys = [key for key, _ in pairs]
    require(len(keys) == len(set(keys)), 'ambiguous manifest')
    return dict(pairs)


def parse_manifest(data):
    require(isinstance(data, bytes) and 0 < len(data) <= discovery.METADATA_BYTES, 'invalid manifest')
    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=_unique)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Hold('invalid manifest') from None
    require(isinstance(value, dict) and all(isinstance(value.get(key), str) and value[key]
                                            for key in ('version', 'url', 'sha512')), 'incomplete manifest')
    return Release(value['version'], value['url'], value['sha512'])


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
class Stored:
    """The storage host's own metadata for the archive, read as data: its length, and its tag, MD5 and generation
    where given. At first sight the MD5 and the generation are required (stage). Another generation or MD5 at the
    same URL later is a replacement; the same ones prove nothing."""

    length: int
    etag: str = ''
    md5: str = ''
    generation: str = ''

    def __post_init__(self):
        require(type(self.length) is int and 0 < self.length <= discovery.PROGRAM_BYTES
                and (self.etag == '' or re.fullmatch(r'(?:W/)?"[!#-~]{1,256}"', self.etag))
                and (self.md5 == '' or re.fullmatch(r'[a-zA-Z0-9+/]{22}==', self.md5))
                and (self.generation == '' or re.fullmatch(r'[1-9][0-9]{0,24}', self.generation)),
                'incomplete archive headers')

    def replaced(self, first):
        """Another generation or MD5 than FIRST's, where this reading carries one."""
        return (self.generation and self.generation != first.generation) or (self.md5 and self.md5 != first.md5)


def headers(response):
    values = {}
    size = 0
    for name, value in response.headers:
        size += len(name) + len(value) + 4
        require(size <= discovery.METADATA_BYTES and name.isascii() and value.isascii(), 'invalid headers')
        name = name.lower()
        if name in ('digest', 'content-digest', 'signature', 'x-checksum-sha256'):
            raise Hold('new publisher proof requires review')
        if name in ('content-length', 'etag', 'content-encoding', 'x-goog-hash', 'x-goog-generation'):
            require(name not in values or name == 'x-goog-hash', 'ambiguous headers')
            values[name] = values.get(name, '') + (',' if name in values else '') + value.strip()
    length = values.get('content-length', '')
    hashes = [part.strip()[4:] for part in values.get('x-goog-hash', '').split(',') if part.strip().startswith('md5=')]
    require(re.fullmatch('[1-9][0-9]{0,18}', length) and len(hashes) <= 1
            and values.get('content-encoding', 'identity') == 'identity', 'incomplete archive headers')
    return Stored(int(length), values.get('etag', ''), hashes[0] if hashes else '', values.get('x-goog-generation', ''))


def request(transfer, method, url, limit, left):
    """REVALIDATE: the transfer asks every cache on the way to revalidate with the origin (the archive is served with
    max-age 3600), so a reread never takes a copy older than the origin's."""
    left()
    return transfer(method, url, limit=limit, remaining=left, redirects=False, proxies=False, credentials=False,
                    header_limit=discovery.METADATA_BYTES, revalidate=True)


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


def allowed(url):
    """Only the two fixed forms: the manifest's one URL, and an archive URL on the measured host and path."""
    return isinstance(url, str) and (url == MANIFEST or ARCHIVE.fullmatch(url) is not None)


def _seconds(remaining):
    seconds = remaining()
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
        raise Unreachable('transfer expired')
    return seconds


def _final(raw):
    """The end of the first complete header block that is not interim (1xx), or None while there is none."""
    end = 0
    while (cut := raw.find(b'\r\n\r\n', end)) >= 0:
        found = re.match(rb'HTTP/1\.[01] ([1-5][0-9]{2})(?:[ \r]|\Z)', raw[end:cut])
        if found is None:
            raise Unreachable('malformed response headers')
        end = cut + 4
        if not found[1].startswith(b'1'):
            return end
    return None


class _Response:
    """One curl transfer's response: both pipes drained under the supplied deadline, the headers (interim blocks
    and trailers included) within their bound, the body within its limit, and the body's end a success only once
    curl has exited cleanly."""

    def __init__(self, process, header_fd, url, limit, header_limit, remaining):
        self.process, self.header_fd, self.body_fd = process, header_fd, process.stdout.fileno()
        self.url, self.limit, self.header_limit, self.remaining = url, limit, header_limit, remaining
        self.raw, self.early, self.count, self.ended = bytearray(), bytearray(), 0, False
        self.status = self.headers = None
        self.streams = DefaultSelector()
        self.streams.register(header_fd, EVENT_READ)
        self.streams.register(self.body_fd, EVENT_READ)

    def _open(self, fd):
        return fd in self.streams.get_map()

    def _pump(self):
        ready = self.streams.select(_seconds(self.remaining))
        if not ready:
            raise Unreachable('transfer expired')
        for key, _ in ready:
            if key.fd == self.header_fd:
                room = self.header_limit - len(self.raw)
                chunk = os.read(key.fd, room + 1)
                if len(chunk) > room:
                    raise Unreachable('response headers exceeded their bound')
                self.raw += chunk
            else:
                chunk = os.read(key.fd, transport.BLOCK)
                self.count += len(chunk)
                if self.count > self.limit:
                    raise Unreachable('response exceeded its bound')
                self.early += chunk
            if not chunk:
                self.streams.unregister(key.fd)

    def start(self):
        while (end := _final(self.raw)) is None:
            if not self._open(self.header_fd):
                raise Unreachable('response headers incomplete')
            self._pump()
            if len(self.early) > EARLY_BYTES:
                raise Unreachable('body before its headers exceeded its bound')
        try:
            status, message = transport._response(bytes(self.raw[:end]))
        except transport.Held:
            raise Unreachable('malformed response headers') from None
        if status is None:
            raise Unreachable('malformed response headers')
        self.status, self.headers = status, list(message.items())

    def read(self, n=-1):
        if n == 0:
            return b''
        size = transport.BLOCK if n is None or n < 0 else min(n, transport.BLOCK)
        while not self.early and self._open(self.body_fd):
            self._pump()
        if self.early:
            block = bytes(self.early[:size])
            del self.early[:size]
            return block
        self._end()
        return b''

    def _end(self):
        if self.ended:
            return
        while self._open(self.header_fd):
            self._pump()
        try:
            code = self.process.wait(timeout=_seconds(self.remaining))
        except subprocess.TimeoutExpired:
            raise Unreachable('transfer expired') from None
        if code == 28:
            raise Unreachable('transfer expired')
        if code == 63:
            raise Unreachable('response exceeded its bound')
        if code:
            raise Unreachable('transfer failed')
        self.ended = True

    def close(self):
        """Never wait on a child that may still be writing: end it first, so curl's own exit reaps at once."""
        try:
            if self.process.poll() is None:
                self.process.kill()
        finally:
            self.streams.close()


class Transfer:
    """The bounded fresh transfer for this route, the Claude and Codex routes' own curl transport (claude_release._curl
    and its header parser, unchanged): curl's configuration file off, no proxy for any host, HTTPS only, HTTP/1.1,
    TLS verified by curl's default, no redirect followed (a 3xx is returned as its status), no credential or cookie,
    no content decoding asked for, and the request directives no-cache. HOME is a fresh empty folder in the runtime,
    removed afterwards. Only GET, the two fixed URL forms and positive finite bounds are accepted, before anything
    starts. Every failure of the transport is Unreachable."""

    def __init__(self, runtime, *, curl=None):
        self.runtime = Path(runtime)
        self.curl = curl or transport._curl

    @contextmanager
    def __call__(self, method, url, *, limit, remaining, redirects, proxies, credentials, header_limit, revalidate):
        require(method == 'GET' and allowed(url) and redirects is False and proxies is False
                and credentials is False and revalidate is True and callable(remaining)
                and type(limit) is int and 0 < limit <= discovery.PROGRAM_BYTES
                and type(header_limit) is int and 0 < header_limit <= discovery.METADATA_BYTES, 'transfer refused')
        seconds = _seconds(remaining)
        if seconds < TRANSFER_FLOOR:
            raise Unreachable('transfer expired')
        seconds = min(seconds, discovery.ATTEMPT_SECONDS)
        with ExitStack() as stack:
            home = stack.enter_context(tempfile.TemporaryDirectory(dir=self.runtime, prefix='.antigravity-transfer-'))
            stage = stack.enter_context(discovery.directory(Path(home), 0o700))
            try:
                process, header_fd = stack.enter_context(self.curl(stage, url, dict(REVALIDATE), limit, seconds))
            except transport.Held:
                raise Unreachable('transfer unavailable') from None
            response = _Response(process, header_fd, url, limit, header_limit, remaining)
            stack.callback(response.close)  # runs before curl's own exit, which then reaps at once
            response.start()
            yield response


def manifest(transfer, left):
    """The latest entry and the manifest's own bounded bytes, kept as data (text), never trusted beyond the entry."""
    with request(transfer, 'GET', MANIFEST, discovery.METADATA_BYTES, left) as response:
        require(response.url == MANIFEST and response.status == 200, 'manifest unavailable')
        data = b''.join(chunks(response, discovery.METADATA_BYTES, left))
        return parse_manifest(data), data.decode('utf-8')


def listing(transfer, release, left):
    """What the publisher's manifest says of RELEASE now, with the entry and bytes read: LISTED (it is the latest,
    unchanged), LOWER or HIGHER (the latest is another version: no word on this one, and no withdrawal by itself) or
    UNAVAILABLE (nothing readable, never taken as listed). A latest entry for this same version that differs is a
    change."""
    try:
        current, text = manifest(transfer, left)
    except (OSError, ValueError):
        return UNAVAILABLE, None, None
    if current.version == release.version:
        if current != release:
            raise Changed(CHANGED_MANIFEST)
        return LISTED, current, text
    return (LOWER if version_of(current.version) < version_of(release.version) else HIGHER), current, text


@dataclass(frozen=True)
class Copy:
    version: str
    raw: str  # the archive's SHA-256, its release identity in the chain
    bundle: str  # the unpacked tree's program_bundle digest
    entry: str

    def pin(self, programs):
        version_of(self.version)
        Layout(self.entry)
        require(chain.DIGEST.fullmatch(self.raw) and chain.DIGEST.fullmatch(self.bundle), 'invalid copy SHA')
        root = programs / f'antigravity-{self.version}-{self.raw}'
        return ProgramPin(PROGRAM, root / self.entry, self.bundle, root)

    @property
    def artifact(self):
        return chain.Artifact(self.version, self.bundle)

    @property
    def mark(self):
        """The digest a notice about this copy names: its archive's SHA-256."""
        return self.raw


@dataclass(frozen=True)
class LocalReceipt:
    """What placing a local baseline measured, kept immutable beside the route's state and never in the repository:
    the local-installed origin, the version, the SHA-256 of the installed executable and of the member retained from
    it (the same bytes: a local baseline is only ever bytes already in use), the retained bundle's digest, its sole
    entry, where the member's own bytes state the version, and the references of the proofs run on it. It names no
    archive, build, URL, publisher digest or manifest, and no path outside the route; there is none behind it."""

    origin: str
    version: str
    installed: str
    retained: str
    bundle: str
    entry: str
    version_at: int  # the byte offset at which the member's own bytes state the version, delimited
    proofs: list  # the SHA-256 references of the proofs run on the retained member, sorted

    def __post_init__(self):
        version_of(self.version)
        require(self.origin == LOCAL and self.entry == LAYOUT.entry
                and all(isinstance(value, str) and chain.DIGEST.fullmatch(value)
                        for value in (self.installed, self.retained, self.bundle))
                and self.installed == self.retained
                and type(self.version_at) is int and 0 < self.version_at <= discovery.PROGRAM_BYTES
                and isinstance(self.proofs, list) and 0 < len(self.proofs) <= 16
                and all(isinstance(value, str) and chain.DIGEST.fullmatch(value) for value in self.proofs)
                and self.proofs == sorted(set(self.proofs)), 'invalid local baseline receipt')

    @property
    def name(self):
        return f'local-antigravity-{self.version}-{self.retained}'

    def save(self, runtime):
        """Exclusive: a receipt is never rewritten. The same receipt again is no change; any other is refused."""
        with chain._locked(runtime, ROUTE_STATE) as place:
            require(place is not None, 'Antigravity route busy')
            try:
                save_state(place, self.name + RECEIPT, self, new=True)
            except FileExistsError:
                require(LocalReceipt.read(runtime, self.name) == self, 'a different local baseline receipt stands')

    @classmethod
    def read(cls, runtime, name):
        """Read without the route's lock, which a restore already holds: the receipt is written once, whole."""
        place = Path(runtime) / chain.FOLDER / ROUTE_STATE
        try:
            chain._check_directory(place.parent)
            chain._check_directory(place)
            data = read_state(place, name + RECEIPT)
        except FileNotFoundError:
            raise Hold('local baseline receipt missing') from None
        except (OSError, ValueError):
            raise Hold('local baseline receipt unreadable') from None
        require(set(data) == {item.name for item in fields(cls)}, 'invalid local baseline receipt')
        receipt = cls(**data)
        require(receipt.name == name, 'local baseline receipt names another copy')
        return receipt


@dataclass(frozen=True)
class LocalBaseline:
    """A verified previous copy of local origin: the installed bytes retained unchanged in a bundle of their own,
    bound to its receipt. Only ever a prior, the copy a restore returns to; never a candidate, never staged."""

    origin: str
    version: str
    member: str  # the retained member's SHA-256, the same as the installed executable's
    bundle: str
    entry: str
    receipt: str  # the digest of its receipt, as saved

    def __post_init__(self):
        version_of(self.version)
        require(self.origin == LOCAL and self.entry == LAYOUT.entry
                and all(isinstance(value, str) and chain.DIGEST.fullmatch(value)
                        for value in (self.member, self.bundle, self.receipt)), 'invalid local baseline')

    def pin(self, programs):
        root = programs / f'local-antigravity-{self.version}-{self.member}'
        return ProgramPin(PROGRAM, root / self.entry, self.bundle, root)

    @property
    def artifact(self):
        return chain.Artifact(self.version, self.bundle)

    @property
    def mark(self):
        """The digest a notice about this copy names: its own identity, origin included, never an archive's."""
        return key_of(asdict(self))


def prior_of(data):
    """A saved previous copy: tagged by its origin when local, the archive form when untagged, as every record
    written before local baselines existed is."""
    require(isinstance(data, dict), 'invalid previous copy')
    kind = LocalBaseline if 'origin' in data else Copy
    require(set(data) == {item.name for item in fields(kind)}, 'invalid previous copy')
    return kind(**data)


def candidate_of(data):
    """A saved candidate: the archive form alone. A local copy is never a candidate."""
    require(isinstance(data, dict) and 'origin' not in data, 'a local copy is never a candidate')
    require(set(data) == {item.name for item in fields(Copy)}, 'invalid candidate copy')
    return Copy(**data)


def _local(pin, programs, found):
    """The local baseline a pin names, verified together with its receipt: the folder's name, the pin, the receipt,
    the sole owned read-only member's SHA-256 and the version its own bytes state. Nothing is taken from the name
    alone, and anything missing, malformed or mixed holds."""
    require(pin.bundle.parent == programs, 'unexpected default identity')
    version_of(found['version'])
    receipt = LocalReceipt.read(programs.parent, pin.bundle.name)
    copy = LocalBaseline(LOCAL, receipt.version, receipt.retained, receipt.bundle, receipt.entry,
                         key_of(asdict(receipt)))
    require(copy.pin(programs) == pin, 'local baseline differs from its receipt')
    try:
        fd = os.open(pin.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Hold('local baseline member unreadable') from None
    with os.fdopen(fd, 'rb') as member:
        def held():
            folder, entry, now = pin.bundle.lstat(), pin.path.lstat(), os.fstat(fd)
            return (folder.st_ino, folder.st_ctime_ns, entry.st_ino, now.st_ino, now.st_ctime_ns, now.st_size)

        try:
            before = held()
            folder, info = pin.bundle.lstat(), os.fstat(fd)
            require(stat.S_ISDIR(folder.st_mode) and folder.st_uid == os.getuid()
                    and stat.S_IMODE(folder.st_mode) == 0o500 and os.listdir(pin.bundle) == [receipt.entry]
                    and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o500 and info.st_nlink == 1
                    and before[2] == before[3], 'local baseline is not one owned read-only member of its own')
            require(hashlib.file_digest(member, 'sha256').hexdigest() == receipt.retained,
                    'local baseline member differs from its receipt')
            text = receipt.version.encode()
            seen = os.pread(fd, len(text) + 2, receipt.version_at - 1)
            require(len(seen) == len(text) + 2 and seen[1:-1] == text
                    and seen[0] not in VERSION_BYTES and seen[-1] not in VERSION_BYTES,
                    'local baseline member does not state its version')
            pin.verified()
            require(held() == before, 'local baseline changed while it was verified')
        except OSError:
            raise Hold('local baseline member unreadable') from None
    return copy


def describe(pin, programs):
    """The verified copy a pin names. Only this route's own bundle forms: the archive's, or a local baseline with its
    receipt (_local). A previous copy that is neither is no previous copy, and the route holds (the initial baseline
    is a separate activation's)."""
    require(isinstance(pin, ProgramPin) and pin.name == PROGRAM and pin.bundle is not None,
            'no verified previous Antigravity copy')
    local = LOCAL_FOLDER.fullmatch(pin.bundle.name)
    if local is not None:
        return _local(pin, programs, local)
    found = re.fullmatch(r'antigravity-(.+)-([a-f0-9]{64})', pin.bundle.name)
    require(found is not None and pin.bundle.parent == programs, 'unexpected default identity')
    version_of(found[1])
    copy = Copy(found[1], found[2], pin.sha256, pin.path.relative_to(pin.bundle).as_posix())
    require(copy.pin(programs) == pin, 'unexpected default identity')
    pin.verified()
    return copy


def archive(transfer, release, left, output=None, expected=None, *, waiting=False):
    """Fetch the archive in full. Its SHA-512 must be the manifest's. With EXPECTED (the first reading's stored
    metadata and SHA-256): another storage generation or MD5 is a replacement, decided before the bytes are read; a
    complete read of the recorded length whose SHA-512 differs is a change of bytes; the same metadata proves nothing;
    every other failure is Unconfirmed: a wrong length, an interrupted or expired read, a redirect, TLS or server
    failure. WAITING: a direct 403, 404 or 410 at the recorded URL is Absent, which decides nothing by itself."""
    try:
        with request(transfer, 'GET', release.url, discovery.PROGRAM_BYTES, left) as response:
            return _archive(response, release, left, output, expected, waiting)
    except (Changed, Unconfirmed, Absent):
        raise
    except Hold as error:
        if expected:
            raise Unconfirmed(str(error)) from None
        raise
    except OSError:
        if expected:
            raise Unconfirmed('archive unreachable or interrupted') from None
        raise Hold('archive unreachable or interrupted') from None


def _archive(response, release, left, output, expected, waiting):
    if waiting and response.url == release.url and response.status in GONE:
        raise Absent(ABSENT)
    require(response.url == release.url and response.status == 200, 'archive unavailable')
    seen = headers(response)
    if expected and seen.replaced(expected[0]):
        raise Changed(REPLACED)  # proved without waiting for the full read
    require(not expected or seen.length == expected[0].length, 'archive length differs')
    require(expected or output is None or seen.md5 and seen.generation, 'archive object identity missing')
    if output is not None:
        free, total = write_bound.disk_space(output.name)
        require(free - seen.length >= write_bound.floor(total), 'insufficient staging space')
        os.posix_fallocate(output.fileno(), 0, seen.length)
    sha512, sha256 = hashlib.sha512(), hashlib.sha256()
    length = 0
    for block in chunks(response, seen.length, left):
        length += len(block)
        sha512.update(block)
        sha256.update(block)
        if output is not None:
            output.write(block)
    require(length == seen.length, 'short archive')
    if expected and (expected[1] != sha256.hexdigest() or sha512.hexdigest() != release.sha512):
        raise Changed(CHANGED_BYTES)
    require(sha512.hexdigest() == release.sha512, 'archive SHA-512 differs from the manifest')
    return seen, sha256.hexdigest()


class _Bounded:
    """A decompressed stream that refuses to give more than its bound."""

    def __init__(self, raw, left, deadline):
        self.raw, self.left, self.deadline = raw, left, deadline

    def read(self, n=-1):
        self.deadline()
        block = self.raw.read(1024 ** 2 if n is None or n < 0 else min(n, 1024 ** 2))
        self.left -= len(block)
        require(self.left >= 0, 'archive layout refused')
        return block


def _manifest_digest(files, directories, entry):
    """program_bundle's digest computed from what was unpacked, so the tree on disk must equal it."""
    digest = hashlib.sha256(b'quarterdeck-program-bundle-v1\0' + os.fsencode(entry) + b'\0')

    def walk(prefix):
        names = sorted({path[len(prefix):].split('/')[0] for path in (*files, *directories)
                        if path.startswith(prefix) and path != prefix.rstrip('/')}, key=os.fsencode)
        for name in names:
            path = prefix + name
            if path in directories:
                digest.update(b'd\0' + os.fsencode(path) + b'\0')
                walk(path + '/')
            else:
                mode, value = files[path]
                digest.update(b'f\0' + os.fsencode(path) + b'\0' + bytes([mode >> 6]))
                digest.update(value)

    walk('')
    return digest.hexdigest()


def unpack(stream, destination, layout, left, sync):
    """Unpack the verified tar.gz into the empty DESTINATION: regular files and folders with plain relative names
    alone; no links, devices, setuid, setgid or sticky bits; a bounded number of entries and unpacked bytes;
    executables 0500, other files 0400, folders 0500. Return the digest of what was unpacked."""
    files, directories, listed, unpacked = {}, set(), set(), 0
    try:
        with gzip.GzipFile(fileobj=stream, mode='rb') as raw, tarfile.open(
                fileobj=_Bounded(raw, UNPACKED_BYTES + 1024 ** 2, left), mode='r|') as package:
            for count, member in enumerate(package, 1):
                left()
                name = member.name.removesuffix('/') if member.isdir() else member.name
                require(count <= ENTRIES and MEMBER.fullmatch(name) and '..' not in name.split('/')
                        and name not in files and name not in listed and not member.mode & 0o7000
                        and not any(name.startswith(f'{path}/') for path in files), 'archive layout refused')
                parent = name.rpartition('/')[0]
                for index, part in enumerate(parts := parent.split('/') if parent else []):
                    folder = '/'.join(parts[:index + 1])
                    require(folder not in files, 'archive layout refused')
                    if folder not in directories:
                        (destination / folder).mkdir(mode=0o700)
                        directories.add(folder)
                if member.isdir():
                    listed.add(name)
                    if name not in directories:
                        (destination / name).mkdir(mode=0o700)
                        directories.add(name)
                    continue
                require(member.isreg() and name not in directories and 0 <= member.size <= UNPACKED_BYTES,
                        'archive layout refused')
                unpacked += member.size
                require(unpacked <= UNPACKED_BYTES, 'archive layout refused')
                free, total = write_bound.disk_space(str(destination))
                require(free - member.size >= write_bound.floor(total), 'insufficient staging space')
                mode = 0o500 if member.mode & 0o111 else 0o400
                fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                digest = hashlib.sha256()
                with os.fdopen(fd, 'wb') as output, package.extractfile(member) as source:
                    remaining = member.size
                    while remaining:
                        block = source.read(min(1024 ** 2, remaining))
                        require(block, 'archive layout refused')
                        output.write(block)
                        digest.update(block)
                        remaining -= len(block)
                    output.flush()
                    os.fchmod(output.fileno(), mode)
                    require(sync(output.fileno()) is not False, 'file sync failed')
                files[name] = (mode, digest.digest())
    except (tarfile.TarError, EOFError, gzip.BadGzipFile, zlib.error):
        raise Hold('archive layout refused') from None
    require(files.get(layout.entry, (0,))[0] == 0o500, 'archive has no executable at its layout entry')
    require(not layout.alone or set(files) == {layout.entry} and not directories, 'archive holds more than its layout')
    for folder in sorted(directories, key=lambda path: -path.count('/')):
        fd = os.open(destination / folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchmod(fd, 0o500)
            require(sync(fd) is not False, 'folder sync failed')
        finally:
            os.close(fd)
    return _manifest_digest(files, directories, layout.entry)


def stage(programs, release, layout, transfer, sync, left, remember):
    with discovery.directory(programs, 0o700) as parent, \
            tempfile.TemporaryDirectory(dir=programs, prefix='.antigravity-archive-') as download, \
            tempfile.TemporaryDirectory(dir=programs) as temp:
        path = Path(download) / 'archive.tar.gz'
        with path.open('xb') as output:
            seen, raw = archive(transfer, release, left, output)
            remember(seen, raw)
            output.flush()
            require(sync(output.fileno()) is not False, 'file sync failed')
        with path.open('rb') as stream:  # verified again on disk before anything is unpacked
            sha512, sha256 = hashlib.sha512(), hashlib.sha256()
            while block := stream.read(1024 ** 2):
                sha512.update(block)
                sha256.update(block)
            require(sha512.hexdigest() == release.sha512 and sha256.hexdigest() == raw, 'staging digest mismatch')
            stream.seek(0)
            folder = Path(temp)
            with discovery.directory(folder, 0o700) as staging:
                try:
                    unpacked = unpack(stream, folder, layout, left, sync)
                    os.fchmod(staging.fd, 0o500)
                    require(sync(staging.fd) is not False, 'staging sync failed')
                    copy = Copy(release.version, raw, program_bundle.bundle_digest(folder, layout.entry), layout.entry)
                    require(copy.bundle == unpacked, 'unpacked tree differs from the archive')
                    pin = copy.pin(programs)
                    left()
                    require(os.path.samestat(folder.lstat(), os.fstat(staging.fd))
                            and os.path.samestat(programs.lstat(), os.fstat(parent.fd)), 'staging folder changed')
                    try:
                        _rename_noreplace(folder.name, pin.bundle.name, parent.fd, parent.fd)
                    except FileExistsError:
                        # Never repair or replace a collision. The fresh download defines
                        # the entire expected bundle, including its path, modes and bytes.
                        _writable(folder)
                        require(stat.S_IMODE(pin.bundle.lstat().st_mode) == 0o500
                                and describe(pin, programs) == copy, 'existing staged copy differs')
                except BaseException:
                    _writable(folder)
                    raise
        require(sync(parent.fd) is not False, 'programs sync failed')
        pin.verified()
        return copy, seen


def _writable(folder):
    """Let a refused staging tree be removed with its temporary folder."""
    for root, folders, _ in os.walk(folder):
        os.chmod(root, 0o700)
        for name in folders:
            os.chmod(Path(root) / name, 0o700)


def key_of(value):
    return hashlib.sha256(chain.canonical(value)).hexdigest()


def save_state(place, name, record, *, new=False):
    state = record.saved() if isinstance(record, Window) else asdict(record)
    chain._durable(place, name, dict(state=state, digest=key_of(state)), exclusive=new)


def read_state(place, name):
    saved = chain._read_json(place / name)
    require(isinstance(saved, dict) and set(saved) == {'state', 'digest'}
            and isinstance(saved['state'], dict) and saved['digest'] == key_of(saved['state']),
            'unreadable Antigravity release state')
    return saved['state']


@dataclass(frozen=True)
class FirstReading:
    """Immutable even if staging, proof or publication never finishes."""

    target: str
    version: str
    release: Release
    raw: str
    seen: Stored
    prior: Copy | LocalBaseline  # tagged by its origin when local (prior_of)
    look: str  # first sight: the daily look, or an earlier reread that saw it (Sighting)
    manifest: str  # the manifest's own bounded bytes as read, data only

    def save(self, place):
        save_state(place, self.version + '.first', self, new=True)

    @classmethod
    def read(cls, place, version):
        data = read_state(place, version + '.first')
        first = cls(release=Release(**data.pop('release')), seen=Stored(**data.pop('seen')),
                    prior=prior_of(data.pop('prior')), **data)
        require(first.version == version == first.release.version and first.target == TARGET
                and chain.DIGEST.fullmatch(first.raw) and isinstance(first.manifest, str)
                and len(first.manifest.encode()) <= discovery.METADATA_BYTES
                and parse_manifest(first.manifest.encode()) == first.release
                and version_of(version) > version_of(first.prior.version), 'invalid first reading')
        instant(first.look)
        return first


@dataclass(frozen=True)
class Sighting:
    """A newer version first seen by a reread, before any daily look staged it: its first sight and the manifest as
    read. Nothing is fetched or staged for it; the next daily look stages it, and its day counts from here."""

    release: Release
    at: str
    manifest: str

    @property
    def name(self):
        return self.release.version + '.sighted'

    def save(self, place):
        try:
            save_state(place, self.name, self, new=True)
        except FileExistsError:
            # The first sight stands; another entry for the same version is a change, never a second first sight.
            if Sighting.read(place, self.release.version).release != self.release:
                raise Changed(CHANGED_MANIFEST) from None

    @classmethod
    def read(cls, place, version):
        data = read_state(place, version + '.sighted')
        seen = cls(Release(**data.pop('release')), **data)
        require(seen.release.version == version and isinstance(seen.manifest, str)
                and len(seen.manifest.encode()) <= discovery.METADATA_BYTES
                and parse_manifest(seen.manifest.encode()) == seen.release, 'invalid sighting')
        instant(seen.at)
        return seen


@dataclass(frozen=True)
class Pending:
    """The staged work is immutable and independent of the rolling daily reservation."""

    first_digest: str
    bundle: str
    identity_digest: str
    due: str
    entry: str  # the staged executable's path in its bundle, as the layout named it at staging

    @classmethod
    def read(cls, place, version):
        first = FirstReading.read(place, version)
        pending = cls(**read_state(place, version + '.wait'))
        require(pending.first_digest == key_of(asdict(first))
                and instant(pending.due) == wait_end(PROGRAM, instant(first.look))
                and chain.DIGEST.fullmatch(pending.bundle) and chain.DIGEST.fullmatch(pending.identity_digest),
                'source wait changed')
        Layout(pending.entry)
        return first, pending

    def status(self, first):
        return f'{first.version} waiting 24 hours from {first.look} until {self.due}'

    def check(self, place, first):
        require(Pending.read(place, first.version) == (first, self), 'source wait changed')
        # A later daily comparison may already have observed a change, even if the
        # host now serves the original bytes again. Delivered notices stay on disk.
        names = set(os.listdir(place))
        require(first.version + '.changed' not in names, 'previous source change')
        for reason in CHANGES:
            notice = Notice(first.version, first.raw, reason, first.look)
            require(notice.name not in names, 'previous source change')


@dataclass
class Window:
    """One version's history, written under the watch lock. Only start grants test permission (grok_release.Window).
    """

    binding: str
    phase: str = 'waiting'
    original: dict | None = None
    miss: dict | None = None
    schedule: dict | None = None
    recovery: dict | None = None
    started: str | None = None
    closed: dict | None = None
    observer: dict | None = None
    superseded: dict | None = None  # a newer latest seen before promotion: never promoted (Adapter._superseded)

    @property
    def acquisition(self):
        return self.recovery or self.original

    def saved(self):
        state = asdict(self)
        for name in ('observer', 'superseded'):
            if state[name] is None:
                del state[name]
        return state

    def owner(self):
        """'alive', 'gone' or 'unknown'. An observing window saved without an owner is unknown."""
        if self.observer is None:
            return 'unknown'
        try:
            return ownership(self.observer)
        except OSError:
            return 'unknown'  # this process cannot prove its own start

    def save(self, place, version, *, new=False):
        save_state(place, version + '.window', self, new=new)

    @classmethod
    def read(cls, place, first, pending):
        saved = read_state(place, first.version + '.window')
        value = cls(**saved)
        due = instant(pending.due)
        require(saved == value.saved() and value.binding == key_of(asdict(pending)) and value.phase in
                ('waiting', 'observing', 'acquired', 'checking', 'ready', 'started'),
                'invalid source window')
        if value.observer is not None:
            require(value.phase == 'observing' and set(value.observer) in ({'at', 'owner'}, {'at', 'owner', 'changed'})
                    and value.observer.get('changed', MISSING) in CHANGES
                    and chain._valid_owner(value.observer['owner'])
                    and instant(value.observer['at']) >= instant(first.look), 'invalid source observer')
        if value.miss is not None:
            require(set(value.miss) == {'at', 'reason'} and instant(value.miss['at']) >= due + WINDOW
                    and value.miss['reason'] in ('no continuation recorded', 'late continuation',
                                                'owner ended before testing'), 'invalid missed window')
        if value.schedule is not None:
            at = instant(value.schedule['look'])
            require(value.miss is not None and at >= instant(value.miss['at'])
                    and set(value.schedule) == {'day', 'look', 'failures'}
                    and value.schedule['day'] == at.date().isoformat()
                    and type(value.schedule['failures']) is int and value.schedule['failures'] > 0,
                    'invalid recovery look')
        scheduled = value.schedule and instant(value.schedule['look'])
        for attempt, start in ((value.original, due), (value.recovery, scheduled)):
            if attempt is not None:
                require(start is not None and set(attempt) == {'at', 'owner'} and chain._valid_owner(attempt['owner'])
                        and start <= instant(attempt['at']) < start + WINDOW, 'invalid source acquisition')
        require((value.acquisition is None) == (value.phase in ('waiting', 'observing'))
                and (value.started is not None) == (value.phase == 'started')
                and (value.started is None or instant(value.acquisition['at']) <= instant(value.started)
                     < (scheduled if value.recovery else due) + WINDOW)
                and (value.miss is None or (value.original is not None)
                     == (value.miss['reason'] == 'owner ended before testing')), 'inconsistent source window')
        if value.superseded is not None:
            newer = value.superseded
            require(set(newer) == {'at', 'version', 'sha512'} and instant(newer['at']) >= instant(first.look)
                    and version_of(newer['version']) > version_of(first.version)
                    and isinstance(newer['sha512'], str) and SHA512.fullmatch(newer['sha512']),
                    'invalid supersession')
        if value.closed is not None:
            end = value.closed
            require(set(end) == {'at', 'version', 'raw', 'binding'} and value.miss is not None
                    and instant(end['at']) >= instant(value.miss['at'])
                    and version_of(end['version']) > version_of(first.version)
                    and chain.DIGEST.fullmatch(end['raw']) and end['raw'] != first.raw
                    and chain.DIGEST.fullmatch(end['binding']), 'invalid source closure')
        return value

    def status(self, first, pending):
        line = pending.status(first)
        if self.superseded:
            return (f'{first.version} first seen {first.look}, superseded at {self.superseded["at"]} '
                    f'by {self.superseded["version"]}, never promoted')
        if self.miss:
            line = (f'{first.version} first seen {first.look}, wait ended {pending.due}, '
                    f'missed at {self.miss["at"]} ({self.miss["reason"]})')
            if self.schedule:
                line += f', scheduled look {self.schedule["look"]}'
            if self.closed:
                return line + f', closed at {self.closed["at"]} by {self.closed["version"]}'
        if self.phase == 'observing':
            changed = self.observer and self.observer.get('changed')
            return f'{line}, observing, owner {self.owner()}' + (f', {changed}' if changed else '')
        return line if self.phase == 'waiting' else f'{line}, {self.phase}'


def ownership(acquisition):
    def starts(pid):
        start = chain.process_start(pid)
        if start is None:
            # An unreadable start alone cannot establish that the owner ended.
            try:
                os.stat(f'/proc/{pid}')
            except FileNotFoundError:
                return None
            raise PermissionError
        return start

    return chain._owner_state(acquisition['owner'], chain.current_owner(), starts)


def confirmed_recovery(runtime, look, identity):
    """A timestamp alone cannot move a shared deadline. Match the one durable start."""
    version = identity['candidate']['version']
    try:
        with chain._locked(runtime, 'antigravity-watch', create=False) as place:
            if place is None:
                return False
            first, pending = Pending.read(place, version)
            window = Window.read(place, first, pending)
            return (window.phase == 'started' and window.recovery is not None and not window.closed
                    and ownership(window.recovery) == 'alive'
                    and chain._read_json(place / 'daily') == window.schedule
                    and stamp(look.at) == first.look and stamp(look.wait_until) == pending.due
                    and stamp(look.recovery_at) == window.schedule['look']
                    and pending.identity_digest == key_of(identity)
                    and chain._read_json(place / (version + '.started')) == window.saved())
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return False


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

    prior: Copy | LocalBaseline
    candidate: Copy
    release: Release
    seen: Stored
    look: str
    prepared: str
    proof: str
    published: str | None = None
    generation: str | None = None
    due: str | None = None
    confirm: str | None = None
    failures: int = 0
    stopped: bool = False
    superseding: dict | None = None  # the first newer manifest seen: {'at', 'manifest'}, its bytes kept as data
    evidence: str = LISTED  # LISTED, or NOT_LISTED once a newer version is latest
    outcome: str | None = None  # the last hour's outcome, kept through expiry
    checking: str | None = None  # the slot whose check is in flight: set before any request, cleared by its outcome
    unresolved: bool = False  # expired without evidence for every hour: shown on every later pass, never cleaned

    @property
    def key(self):
        return key_of([asdict(self.prior), asdict(self.candidate), asdict(self.release), asdict(self.seen),
                       self.look, self.prepared, self.proof])

    def save(self, place, *, new=False):
        save_state(place, self.candidate.version + '.watch', self, new=new)

    @classmethod
    def read(cls, place, version):
        version_of(version)
        data = read_state(place, version + '.watch')
        watch = cls(prior_of(data.pop('prior')), candidate_of(data.pop('candidate')), Release(**data.pop('release')),
                    Stored(**data.pop('seen')), **data)
        first = FirstReading.read(place, version)
        require((first.release, first.raw, first.seen, first.prior, first.look)
                == (watch.release, watch.candidate.raw, watch.seen, watch.prior, watch.look),
                'watch differs from first reading')
        require(watch.candidate.version == version
                and version_of(version) > version_of(watch.prior.version) and chain.DIGEST.fullmatch(watch.proof)
                and instant(watch.prepared) >= instant(watch.look)
                and type(watch.stopped) is bool and type(watch.failures) is int and watch.failures >= 0,
                'invalid watch')
        require(watch.evidence in (LISTED, NOT_LISTED) and (watch.evidence == NOT_LISTED) == bool(watch.superseding)
                and (watch.outcome is None or isinstance(watch.outcome, str)) and type(watch.unresolved) is bool
                and (watch.checking is None or instant(watch.checking)), 'invalid watch evidence')
        if watch.superseding:
            newer = parse_manifest(watch.superseding['manifest'].encode())
            require(set(watch.superseding) == {'at', 'manifest'} and instant(watch.superseding['at'])
                    and version_of(newer.version) > version_of(version), 'invalid superseding manifest')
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
    layout: Layout | None = LAYOUT
    sleep: Callable = time.sleep  # the one wait before a whole comparison confirms or clears a direct absence

    @property
    def programs(self):
        return self.runtime / 'programs'

    def _enqueue(self, place, version, raw, reason, watch, *, restore=None, roles=RECIPIENTS):
        notice = Notice(version, raw, reason, stamp(self.now()), watch.key if watch else None,
                        watch.generation if watch else None, list(roles),
                        restore=bool(watch) if restore is None else restore)
        try:
            save_state(place, notice.name, notice, new=True)
        except FileExistsError:
            pass
        if reason in CHANGES:  # whatever digest the notice names, the version never qualifies again, even reverted
            try:
                chain._durable(place, version + '.changed', dict(reason=reason, at=notice.detected), exclusive=True)
            except FileExistsError:
                pass
        return notice.name

    def _notice(self, place, copy, reason, watch=None, *, restore=None):
        name = self._enqueue(place, copy.version, copy.raw, reason, watch, restore=restore)
        return Notice.read(place, name).deliver(place, self)

    def _decided(self, place, watch, reason):
        """This hour's evidence decided a change or a withdrawal: its notice is made durable first, then the check
        leaves flight, then the notice is delivered (alarm and restore, retried by later passes if either fails)."""
        name = self._enqueue(place, watch.candidate.version, watch.candidate.raw, reason, watch)
        watch.checking = None
        watch.save(place)
        return Notice.read(place, name).deliver(place, self)

    def _unable(self, place, watch, *, deliver=True):
        """Inability to fetch during a watch: one durable alarm per watch to both roles, never a restore. Made durable
        before the caller records what follows; delivered now, or by a later pass."""
        name = self._enqueue(place, watch.candidate.version, watch.candidate.raw, UNABLE, watch, restore=False)
        return Notice.read(place, name).deliver(place, self) if deliver else name

    def _counted(self, place, older, newer):
        """Count a supersession before qualification; from the second in a row, surface it for the desk once each."""
        try:
            count = chain._read_json(place / 'superseded')
        except FileNotFoundError:
            count = dict(count=0, versions=[])
        require(set(count) == {'count', 'versions'} and type(count['count']) is int, 'unreadable supersession count')
        count = dict(count=count['count'] + 1, versions=(count['versions'] + [older, newer])[-8:])
        chain._durable(place, 'superseded', count)
        if count['count'] >= 2:
            name = self._enqueue(place, newer, key_of(count['versions']), REPEATED, None, restore=False, roles=('desk',))
            Notice.read(place, name).deliver(place, self)

    def _observed(self, claim, version, raw, reason, watch=None):
        # Exclusive, identity-bound creation needs no read/modify/write lock.
        # A concurrent watch can delay delivery but cannot erase this observation.
        name = self._enqueue(claim[0], version, raw, reason, watch)
        try:
            with self._transition(claim) as place:
                return Notice.read(place, name).deliver(place, self)
        except Hold:
            return f'{reason}, alarm queued'

    def _compare(self, claim, first, left, watch=None, *, waiting=False, changed=None):
        """The manifest and the archive again, before any test or move. The manifest must list this version
        unchanged: a higher latest supersedes it (newest wins), a lower latest or an unreadable manifest holds. Then
        the archive is read in full: another generation or MD5 is a replacement, and a complete read of the recorded
        length with another SHA-512 a change of bytes; anything unconfirmed holds without an alarm. A proved change
        alarms and holds.

        WAITING, a direct 403, 404 or 410 for the archive suspends progress and decides nothing by itself. Once, after
        a single wait of at least a minute and inside the same attempt (its phase end and reserve), the whole
        comparison runs again, the manifest first, so that a higher latest still wins and a changed entry is still a
        change. Meeting the absence again confirms it (MISSING, a change); a fully verified recovery passes; anything
        else holds without an alarm. No absence outlives this comparison: none is carried to another pass, version or
        object, nor past a recovery, and no early or repeated wait confirms one."""
        try:
            try:
                return self._listed_object(claim, first, left, waiting)
            except Absent:
                absent, tick = self.now(), self.monotonic()
                require(left() > RETRY_SECONDS, f'{ABSENT}, no time left to confirm')
                self.sleep(RETRY_SECONDS)
                require(self.now() - absent >= discovery.RETRY and self.monotonic() - tick >= RETRY_SECONDS,
                        f'{ABSENT}, confirmation came early')
            try:
                return self._listed_object(claim, first, left, waiting)
            except Absent:
                raise Changed(MISSING) from None
        except Changed as error:
            # Marked before the notice is written: a failed notice is still a change.
            if changed is not None:
                changed.append(str(error))
            raise Hold(self._observed(claim, first.version, first.raw, str(error), watch)) from None

    def _listed_object(self, claim, first, left, waiting):
        listed, current, text = listing(self.transfer, first.release, left)
        if listed == HIGHER:  # newest wins, at every check before promotion, even after testing starts
            raise Hold(self._superseded(claim, first, current, text))
        require(listed != UNAVAILABLE, 'manifest unavailable')
        require(listed != LOWER, f'{LOWER}, held; no withdrawal inferred')
        archive(self.transfer, first.release, left, expected=(first.seen, first.raw), waiting=waiting)
        return listed

    def _superseded(self, claim, first, newer, text):
        """Mark this pending version superseded, visibly and for good: it is never promoted, not on its object
        either. Keep the newer version's first sight, with its manifest as read, for its own day from here; nothing
        is fetched or staged for it, and only a daily look will."""
        with self._transition(claim) as place:
            _, pending = Pending.read(place, first.version)
            window = claim[2] if isinstance(claim[2], Window) else Window.read(place, first, pending)
            if not window.superseded:
                window.superseded = dict(at=stamp(self.now()), version=newer.version, sha512=newer.sha512)
                window.save(place, first.version)
                self._counted(place, first.version, newer.version)
            try:
                Sighting(newer, stamp(self.now()), text).save(place)
            except Changed:
                self._enqueue(place, newer.version, key_of(asdict(Sighting.read(place, newer.version).release)),
                              CHANGED_MANIFEST, None)
            return window.status(first, pending)

    def _newest(self, place, successor):
        """A newer release seen by a daily look supersedes every older pending version, visibly, before it is
        staged, so that a failed staging cannot undo it."""
        for first, pending, window in self._windows(place):
            if version_of(first.version) < version_of(successor.version):
                window.superseded = dict(at=stamp(self.now()), version=successor.version, sha512=successor.sha512)
                window.save(place, first.version)
                self._counted(place, first.version, successor.version)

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
        return self._observed(claim, prior.version, prior.mark, PUBLISHER_ROLLBACK, watched)

    @contextmanager
    def _transition(self, claim):
        original, name, reservation = claim
        with chain._locked(self.runtime, 'antigravity-watch') as place:
            require(place is not None and place.identity == original.identity, 'release claim changed or busy')
            if isinstance(reservation, Window):
                require(read_state(place, name) == reservation.saved()
                        and ownership(reservation.acquisition) == 'alive', 'source window changed')
                if reservation.recovery:
                    require(chain._read_json(place / 'daily') == reservation.schedule, 'daily claim changed')
            else:
                require(chain._read_json(place / name) == reservation, 'daily claim changed')
            yield place

    def _unspent(self, pending):
        # No operation takes the program lock while waiting for the watch lock.
        with chain._locked(self.runtime, PROGRAM) as place:
            require(place is not None and chain._read(place, PROGRAM, pending.bundle) is None
                    and not chain._completions_left(place, pending.bundle), 'existing chain attempt, no further spend')

    def _miss(self, place, first, pending, window, now, *, late=False):
        """Do not infer downtime or absence of work from a late clock alone."""
        if window.miss or now < instant(pending.due) + WINDOW:
            return
        if window.phase not in ('waiting', 'acquired', 'ready'):
            return
        reason = 'late continuation' if late else 'no continuation recorded'
        if window.original:
            if ownership(window.original) != 'gone':
                return
            reason = 'owner ended before testing'
        self._unspent(pending)
        window.miss = dict(at=stamp(now), reason=reason)
        window.save(place, first.version)

    def _settle(self, place, first, pending, window):
        """Return an interrupted comparison to waiting, under the watch lock, only for the exact saved
        owner proved ended and no observed change. A live, unknown or unrecorded owner stays observing."""
        if window.phase != 'observing' or window.observer is None:
            return
        require(read_state(place, first.version + '.window') == window.saved(), 'source window changed')
        changed = window.observer.get('changed')
        if changed:
            # A change whose notice was lost stays a change: record its notice, never wait again.
            self._enqueue(place, first.version, first.raw, changed, None)
            return
        if window.owner() != 'gone':
            return
        try:
            pending.check(place, first)
        except Hold:
            return  # an observed change keeps its hold and its notice
        window.phase, window.observer = 'waiting', None
        window.save(place, first.version)

    def _observing(self, place, first, pending, window):
        pending.check(place, first)
        raise Hold(f'source comparison observing, owner {window.owner()}')

    def _conclude(self, claim, first, observed, changed):
        """End this owner's own comparison under the watch lock and the unchanged daily claim (grok_release)."""
        try:
            with self._transition(claim) as place:
                _, pending = Pending.read(place, first.version)
                require(Window.read(place, first, pending) == observed, 'source window changed')
                if changed:
                    observer = dict(observed.observer, changed=changed[0])
                    replace(observed, observer=observer).save(place, first.version)
                    return
                pending.check(place, first)
                replace(observed, phase='waiting', observer=None).save(place, first.version)
        except Exception:
            pass

    def _windows(self, place):
        names = set(os.listdir(place))
        for name in sorted(names):
            if not name.endswith('.wait'):
                continue
            version = name.removesuffix('.wait')
            if version + '.started' in names or version + '.watch' in names:
                continue
            first, pending = Pending.read(place, version)
            window = Window.read(place, first, pending)
            if not window.closed and not window.superseded:
                yield first, pending, window

    def _schedule(self, place, reservation):
        # Bind the very next look before even fetching the manifest. A failed or
        # interrupted discovery is not permission to substitute a later look.
        at = instant(reservation['look'])
        for first, pending, window in self._windows(place):
            self._settle(place, first, pending, window)
            self._miss(place, first, pending, window, at)
            if window.miss and not window.schedule and at >= instant(window.miss['at']):
                window.schedule = reservation
                window.save(place, first.version)

    def _supersede(self, place, successor, verified):
        verified.check(place, successor)
        for first, pending, window in self._windows(place):
            if (not window.miss or first.raw == successor.raw
                    or version_of(first.version) >= version_of(successor.version)
                    or instant(first.look) >= instant(successor.look)):
                continue
            if window.acquisition and ownership(window.acquisition) != 'gone':
                continue
            self._unspent(pending)
            window.closed = dict(at=stamp(self.now()), version=successor.version, raw=successor.raw,
                                 binding=key_of(asdict(verified)))
            window.save(place, first.version)

    def daily(self, look, route, code, pool):
        """Only for the dispatcher's already claimed daily look. No retry or new look here."""
        require(route.program == PROGRAM and route.ordinary and look.wait_until is None
                and look.recovery_at is None, 'ordinary Antigravity route required')
        require(isinstance(self.layout, Layout), 'archive layout not shipped')
        budget = Budget(self, look.at.astimezone(UTC))
        with chain._locked(self.runtime, 'antigravity-watch') as place:
            require(place is not None, 'Antigravity route busy')
            budget.remaining('verified')
            day = budget.began.date().isoformat()
            try:
                previous = chain._read_json(place / 'daily')
            except FileNotFoundError:
                previous = dict(day='', failures=0)
            require(day > previous['day'], 'daily look already used')
            failures = previous['failures'] + 1
            reservation = dict(day=day, failures=failures, look=stamp(budget.began))
            try:
                self._schedule(place, reservation)
            except (OSError, ValueError, KeyError, TypeError, OverflowError):
                raise Hold('source window unavailable') from None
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
        release, text = manifest(self.transfer, budget.attempt('verified'))
        version = release.version
        budget.remaining('verified')
        require(self.active() == old, 'default changed during discovery')
        # A version this route has read before is checked against what it stored, before any shortcut or second
        # read could hide a change: an alarm even if it later reverts or its watch has ended; a restore only
        # under its own live watch. Older and equal versions still never promote.
        with self._transition(claim) as place:
            try:
                known = FirstReading.read(place, version)
            except FileNotFoundError:
                known = None
            watch = None
            if known is not None and release != known.release and version + '.watch' in os.listdir(place):
                watch = Watch.read(place, version)
        if known is not None and release != known.release:
            watched = watch if watch and (not watch.published or watch.active(self.now())) else None
            raise Hold(f'{version} ' + self._observed(claim, version, known.raw, CHANGED_MANIFEST, watched))
        try:
            sighted = Sighting.read(claim[0], version)
        except FileNotFoundError:
            sighted = None
        if sighted is not None and release != sighted.release:
            raise Hold(f'{version} ' + self._observed(claim, version, key_of(asdict(sighted.release)),
                                                      CHANGED_MANIFEST))
        if version_of(version) < version_of(prior.version):  # a valid lower latest: a publisher rollback
            return f'{version} ' + self._regression(claim, prior)
        with self._transition(claim) as place:
            names = os.listdir(place)
            default = Watch.read(place, prior.version) if prior.version + '.watch' in names else None
            if default is not None and default.candidate != prior:
                default = None
            if version == prior.version:
                if default is None or not default.superseding:
                    return f'{version} equal to default'
            else:
                # Higher than the default: keep it on the default's watch, keep its first sight, and let it win over
                # every older pending version, all before any staging could fail and lose it.
                require(version + '.changed' not in names, f'{version} previous source change, never qualifies')
                if default is not None and not default.superseding:
                    default.superseding = dict(at=stamp(self.now()), manifest=text)
                    default.evidence = NOT_LISTED
                    default.save(place)
                if known is None:
                    Sighting(release, stamp(budget.began), text).save(place)
                self._newest(place, release)
        if version == prior.version:  # equal after a known supersession: a publisher rollback
            live = default if not default.published or default.active(self.now()) else None
            return f'{version} ' + self._observed(claim, prior.version, prior.mark, PUBLISHER_ROLLBACK, live)
        with self._transition(claim) as place:
            names = os.listdir(place)
            watch = Watch.read(place, version) if version + '.watch' in names else None
            waiting = version + '.wait' in names and watch is None
            try:
                first = FirstReading.read(place, version)
            except FileNotFoundError:
                require(not waiting and version + '.started' not in names, 'missing first reading')
                first = None
            window = observed = owner = None
            if waiting and version + '.started' not in names:
                pending = Pending.read(place, version)[1]
                window = Window.read(place, first, pending)
                require(not window.closed, 'source window closed')
                require(not window.superseded, window.status(first, pending))
                if window.miss:
                    require(window.schedule == claim[2] and window.recovery is None,
                            'missed window already reserved')
                elif window.phase == 'checking' and ownership(window.acquisition) == 'gone':
                    window = None  # compare again for an alarm only, never another test
                else:
                    self._settle(place, first, pending, window)
                    if window.phase == 'observing':
                        self._observing(place, first, pending, window)
                    require(window.phase == 'waiting', 'source check active or unresolved')
                    observer = dict(at=stamp(budget.wall), owner=chain._owned(chain.current_owner()))
                    owner = observer['owner']
                    window.phase, window.observer = 'observing', observer
                    try:
                        window.save(place, version)
                    except BaseException:
                        chain._release(owner['token'])  # whatever was written, its owner has ended
                        raise
                    observed = replace(window)
        if window and window.miss:
            return self._acquire(version, route, code, pool, daily=claim, budget=budget)
        if first is not None:
            watched = watch if watch and (not watch.published or watch.active(self.now())) else None
            changed = []
            try:
                self._compare(claim, first, budget.attempt('verified'), watched, waiting=waiting, changed=changed)
                budget.remaining('verified')
                with self._transition(claim) as place:
                    if window:
                        _, pending = Pending.read(place, version)
                        pending.check(place, first)
                        require(window == Window.read(place, first, pending), 'source window changed')
                        window.phase, window.observer = 'waiting', None
                        window.save(place, version)
                        return pending.status(first)
            finally:
                if owner is not None:
                    try:
                        self._conclude(claim, first, observed, changed)
                    finally:
                        chain._release(owner['token'])
            reason = 'publication already attempted' if watch else 'previous attempt incomplete'
            raise Hold(f'{version} existing hold from {first.look}, identical source, {reason}')

        # First sight: an earlier reread that saw it, or this look; never a time inherited from another version.
        look = stamp(min(budget.began, instant(sighted.at)) if sighted else budget.began)

        def remember(seen, raw):
            # Keep the first verified source even if the following sync or rename
            # fails. An exclusive create in the claimed folder cannot rewrite it.
            try:
                FirstReading(TARGET, version, release, raw, seen, prior, look, text).save(claim[0])
            except FileExistsError:
                # Two daily looks can straddle midnight while still downloading.
                previous = FirstReading.read(claim[0], version)
                if (release, raw) != (previous.release, previous.raw):
                    reason = CHANGED_MANIFEST if release != previous.release else CHANGED_BYTES
                    raise Hold(self._observed(claim, version, previous.raw, reason)) from None
                raise Hold(f'{version} existing hold from {previous.look}') from None

        copy, seen = stage(self.programs, release, self.layout, self.transfer, self.sync,
                           budget.attempt('verified'), remember)
        first = FirstReading(TARGET, version, release, copy.raw, seen, prior, look, text)
        pin = copy.pin(self.programs)
        staged = chain.Staged(TARGET, pin.program_path, copy.raw)
        identity = chain.identity_of(route, candidate=copy.artifact, baseline=prior.artifact,
                                     code=code, pool=pool, staged=staged)
        require(chain._valid_identity(identity, copy.bundle), 'invalid release identity')
        require(self.active() == old and describe(old, self.programs) == prior
                and describe(pin, self.programs) == copy, 'release pair changed')
        pending = Pending(key_of(asdict(first)), copy.bundle, key_of(identity),
                          stamp(wait_end(PROGRAM, instant(look))), copy.entry)
        self._unspent(pending)
        due = instant(pending.due)
        with self._transition(claim) as place:
            require(FirstReading.read(place, version) == first, 'first reading changed')
            budget.remaining('verified')
            window = Window(key_of(asdict(pending)))
            if budget.began >= due + WINDOW:
                # First seen by a reread more than a day ago: its window is over, and this daily look, which owns it,
                # is the next one; its deadlines count from this look.
                window.miss, window.schedule = dict(at=stamp(budget.began), reason='no continuation recorded'), claim[2]
            window.save(place, version, new=True)
            save_state(place, version + '.wait', pending, new=True)
            self._supersede(place, first, pending)
            self._newest(place, release)
        if window.miss:
            return self._acquire(version, route, code, pool, daily=claim, budget=budget)
        if self.now() >= due:
            return self._acquire(version, route, code, pool)
        return pending.status(first)

    def continue_wait(self, version, route, code, pool):
        """Resume exactly this staged version. Neither discover nor reserve a daily look."""
        require(route.program == PROGRAM and route.ordinary, 'ordinary Antigravity route required')
        version_of(version)
        try:
            result = self._acquire(version, route, dict(code), pool)
        except Hold:
            raise
        except (ValueError, OSError, ShipError, KeyError, TypeError, OverflowError):
            raise Hold('release continuation unavailable') from None
        return result

    def _acquire(self, version, route, code, pool, *, daily=None, budget=None):
        owner = None
        try:
            with chain._locked(self.runtime, 'antigravity-watch') as place:
                require(place is not None, 'Antigravity route busy')
                first, pending = Pending.read(place, version)
                names = os.listdir(place)
                require(version + '.started' not in names and version + '.watch' not in names,
                        'source wait already spent')
                window = Window.read(place, first, pending)
                require(not window.closed, 'source window closed')
                require(not window.superseded, window.status(first, pending))
                due, now = instant(pending.due), self.now()
                require(now >= instant(first.look), 'future look')
                pending.check(place, first)
                self._settle(place, first, pending, window)
                if daily is None:
                    self._miss(place, first, pending, window, now, late=True)
                    require(not window.miss, window.status(first, pending))
                    if window.phase == 'observing':
                        self._observing(place, first, pending, window)
                    require(window.phase == 'waiting', 'source acquisition active or unresolved')
                    if now < due:
                        return pending.status(first)
                    budget = Budget(self, due)
                    require(budget.first >= now, 'release clock moved backwards')
                else:
                    require(place.identity == daily[0].identity and window.miss and window.schedule == daily[2]
                            and chain._read_json(place / 'daily') == window.schedule
                            and window.recovery is None and window.phase in ('waiting', 'acquired', 'ready')
                            and stamp(budget.began) == window.schedule['look'], 'recovery not reserved')
                self._unspent(pending)
                budget.remaining('verified')
                owner = chain._owned(chain.current_owner())
                acquisition = dict(at=stamp(budget.wall), owner=owner)
                if daily is None:
                    window.original = acquisition
                else:
                    window.recovery = acquisition
                window.phase = 'acquired'
                window.save(place, version)
                claim = place, version + '.window', window
            result = self._finish(claim, first, pending, route, code, pool, budget)
            return f'{window.status(first, pending)}. {result}' if daily else f'{result}. {ASSURANCE}'
        finally:
            if owner is not None:
                chain._release(owner['token'])

    def _finish(self, claim, first, pending, route, code, pool, budget):
        version, prior = first.version, first.prior
        window = claim[2]
        recovery = budget.began if window.recovery else None
        look = chain.Look(instant(first.look), instant(pending.due), recovery)
        with self._transition(claim) as place:
            budget.remaining('verified')
            window.phase = 'checking'
            window.save(place, version)
        old = prior.pin(self.programs)
        copy = Copy(version, first.raw, pending.bundle, pending.entry)
        pin = copy.pin(self.programs)
        staged = chain.Staged(TARGET, pin.program_path, copy.raw)
        identity = chain.identity_of(route, candidate=copy.artifact, baseline=prior.artifact,
                                     code=code, pool=pool, staged=staged)
        require(key_of(identity) == pending.identity_digest, 'release identity changed')

        def pair():
            require(self.active() == old and describe(old, self.programs) == prior
                    and describe(pin, self.programs) == copy, 'release pair changed')

        def reread(phase, reserve=0):
            left = budget.attempt(phase, reserve)
            start = self.monotonic()
            self._compare(claim, first, left, waiting=True)
            left()
            return self.monotonic() - start

        def verify(*, testing=False):
            # Only acquired and ready are recoverable after a proven owner
            # exit. A cut during verification leaves its result unknown.
            if testing:
                with self._transition(claim) as place:
                    budget.remaining('verified')
                    window.phase = 'checking'
                    window.save(place, version)
                require(self.active() == old, 'default changed before test')
            elapsed = reread('verified')
            pair()
            with self._transition(claim) as place:
                pending.check(place, first)
                self._unspent(pending)
                if not testing:
                    self._supersede(place, first, pending)
                window.phase = 'ready'
                window.save(place, version)
                budget.remaining('verified')
                if testing:
                    window.phase = 'started'
                    window.started = stamp(budget.wall)
                    chain._durable(place, version + '.started', window.saved(), exclusive=True)
                    window.save(place, version)
                    budget.remaining('verified')
            return elapsed

        verify()
        began = duration = None
        requested = False

        def start():
            nonlocal began, duration, requested
            require(not requested, 'test already started')
            requested = True
            duration = verify(testing=True)
            began = budget.wall

        budget.remaining('verified')
        result = self.prove(old, pin, staged, look, start=start, remaining=budget.remaining)
        budget.remaining('checked', completed=True)
        require(began is not None and isinstance(result, chain.Record), 'no ordinary proof')
        record = chain._validate(vars(result), PROGRAM, copy.artifact.digest)
        require(record.stage == chain.COUNTED and record.identity == identity
                and record.look_at == first.look and record.wait_until == pending.due
                and record.recovery_at == (stamp(recovery) if recovery else None)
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
            require(chain._read_json(place / (version + '.started')) == window.saved(), 'test start changed')
            require(proof == key_of(vars(result)), 'ordinary proof changed')
            require(self.active() == old and remaining() > COMMIT_SECONDS, 'default changed or no commit margin')
            watch = Watch(prior, copy, first.release, first.seen, first.look, stamp(self.now()), proof)
            watch.save(place, new=True)
            require(self.active() == old and remaining() > COMMIT_SECONDS, 'default changed or no commit margin')
            receipt = self.publish(old, pin, key=watch.key, remaining=remaining)
            watch.start(place, receipt, self)
            chain._durable(place, 'superseded', dict(count=0, versions=[]))
        remaining()
        require(receipt.published_at < record.deadline('published') and self.active() == pin,
                'publication late or superseded')
        return f'{version} published, watching for 24 hours'

    def resume(self):
        """One nonblocking pass. Return status by version and the next due times, including confirmations."""
        with chain._locked(self.runtime, 'antigravity-watch') as place:
            require(place is not None, 'Antigravity route busy')
            results = []
            present = set(os.listdir(place))
            names = sorted(present)
            for name in names:
                if name.endswith('.wait'):
                    try:
                        version = name.removesuffix('.wait')
                        first, pending = Pending.read(place, version)
                        window = Window.read(place, first, pending)
                        if (version + '.started' not in present and version + '.watch' not in present
                                and not window.superseded):
                            self._settle(place, first, pending, window)
                            self._miss(place, first, pending, window, self.now())
                        if window.superseded:
                            results.append((version, window.status(first, pending), None))
                        elif window.miss or window.phase in ('waiting', 'observing'):
                            due = None if window.miss else pending.due
                            results.append((version, window.status(first, pending), due))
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
                        if watch.unresolved:
                            self._unable(place, watch)
                            results.append((watch.candidate.version, f'watch expired, unresolved: {watch.outcome}',
                                            None))
                        continue
                    self._recover(place, watch)
                    status = self._tick(place, watch)
                    results.append((watch.candidate.version, status, None if watch.stopped else watch.due))
                except (OSError, ValueError, TypeError, KeyError, ShipError):
                    results.append((None, 'watch unavailable', None))
            return results

    def _tick(self, place, watch):
        """One hour of the day's watch. The listing first: a changed entry for this version always alarms and
        restores, and so does a valid lower latest (a publisher rollback), or, after a known supersession, an equal
        one. Then the object itself, always by a full fresh read with its SHA-512, revalidated past every cache:
        another generation or MD5 is a replacement, a complete read of the right length with another SHA-512 a
        mutation, and a direct 403, 404 or 410 confirmed a minute later a withdrawal; each alarms both roles and
        restores the verified previous copy. Anything else is unconfirmed: alarmed once, backed off, never a restore.
        An hour whose check never finished, or a confirmation the day's end cut short, leaves the watch unresolved:
        alarmed at its end and shown on every later pass."""
        now = self.now()
        began = instant(watch.published)
        require(now >= began, 'clock before publication')
        if not watch.active(now):
            # A check due before the day's end that never ran (a pass first made at or past expiry, or a final check
            # never started) leaves no evidence for its hour; a successful last check whose next is the end does not.
            end = began + DAY
            if watch.confirm or watch.checking is not None or instant(watch.due) < end:
                watch.failures += 1
                watch.outcome = ('missing, unconfirmed' if watch.confirm else 'check interrupted'
                                 if watch.checking is not None else 'check never ran')
                watch.confirm = watch.checking = None
            if watch.failures > 0:
                self._unable(place, watch, deliver=False)  # durable before the stop is recorded
            watch.unresolved = watch.failures > 0
            watch.stopped = True
            watch.save(place)
            if watch.unresolved:
                self._unable(place, watch)  # nothing missing or unchecked ends silently
                return f'watch expired, unresolved: {watch.outcome}'
            return 'watch expired'
        if now < instant(watch.due):
            waiting = 'repeatedly unconfirmed' if watch.failures >= 2 else 'waiting'
            return f'{NOT_LISTED}, {waiting}' if watch.evidence == NOT_LISTED else waiting

        # Anchor to the commit, skipping missed ticks. A confirmation belongs to
        # this same hour only. Reserve the next slot before any blocking call.
        slot = began + HOUR * ((now - began) // HOUR)
        confirm = watch.confirm is not None and slot <= instant(watch.confirm) <= now - discovery.RETRY
        missed = watch.confirm is not None and not confirm or watch.checking is not None
        if missed:
            watch.failures += 1  # an earlier hour without its evidence: a cut check or an unconfirmed absence
        watch.confirm = None
        watch.due = stamp(slot + HOUR)
        watch.checking = stamp(slot)
        watch.save(place)
        stop = self.monotonic() + 30
        whole = self.monotonic() + discovery.ATTEMPT_SECONDS

        def left():
            seconds = min(stop - self.monotonic(), (slot + HOUR - self.now()).total_seconds())
            require(seconds > 0, 'watch tick expired')
            return seconds

        def rehash():  # a full archive read: bounded by its own attempt and the slot, as a transfer
            seconds = min(whole - self.monotonic(), (slot + HOUR - self.now()).total_seconds())
            require(seconds > 0, 'watch tick expired')
            return seconds

        try:
            listed, _, text = listing(self.transfer, watch.release, left)
        except Changed as error:
            return self._decided(place, watch, str(error))
        if listed == LOWER or watch.superseding and listed == LISTED:
            return self._decided(place, watch, PUBLISHER_ROLLBACK)
        if listed == HIGHER and not watch.superseding:
            watch.superseding = dict(at=stamp(self.now()), manifest=text)
            watch.evidence = NOT_LISTED
            watch.save(place)
        try:
            archive(self.transfer, watch.release, rehash, expected=(watch.seen, watch.candidate.raw), waiting=True)
            found = 'present'
        except Absent:
            found = 'missing'
        except Changed as error:
            return self._decided(place, watch, str(error))
        except (OSError, ValueError):
            found = 'unconfirmed'
        if found == 'present' and not confirm:
            if listed == UNAVAILABLE:
                watch.failures += 1  # not a listing: the object alone is verified, and the failure stays counted
                result = f'{UNAVAILABLE}, archive verified by a full read'
                self._unable(place, watch)
            else:
                watch.failures = 0
                result = (f'{NOT_LISTED}, archive verified by a full read' if watch.evidence == NOT_LISTED
                          else 'unchanged')
        elif found == 'missing' and confirm:
            return self._decided(place, watch, WITHDRAWN)
        elif found == 'missing' and not confirm and self.now() + discovery.RETRY < slot + HOUR:
            watch.confirm = stamp(self.now())
            watch.due = stamp(instant(watch.confirm) + discovery.RETRY)
            result = 'confirmation due'
        else:
            watch.failures += 1
            delay = min(2 ** min(watch.failures - 1, 2), 4)
            watch.due = stamp(min(slot + delay * HOUR, began + DAY))
            result = 'repeatedly unconfirmed' if watch.failures >= 2 else 'unconfirmed'
            self._unable(place, watch)
        watch.outcome = result
        watch.checking = None
        watch.save(place)
        return ('previous check unconfirmed, ' if missed else '') + result
