"""Discovery and staging of the native Claude Code executable, without running it."""

from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
import hashlib
from email.message import Message
from http.client import HTTPException, parse_headers
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import secrets
from selectors import DefaultSelector, EVENT_READ
import shutil
import stat
import subprocess
import time
from urllib.parse import urljoin, urlsplit

from .. import post_dir, release_discovery, write_bound
from ..release_discovery import (ATTEMPT_SECONDS, DAY, METADATA_BYTES, PROGRAM_BYTES, RETRY, Directory,
                                 next_window as _next_window, used_day as _used_day, window as _window)

SOURCE = 'claude'
DISPLAY_NAME = 'Claude Code'
ORIGIN = 'https://downloads.claude.ai'
RELEASES = f'{ORIGIN}/claude-code-releases'
KEY_URL = f'{ORIGIN}/keys/claude-code.asc'
FINGERPRINT = '31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE'

BLOCK = 1024 ** 2
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}')
DIGEST = re.compile(r'[0-9a-f]{64}')
PLATFORMS = ('linux-x64', 'linux-arm64')
RELEASE_DIRECTORY = re.compile(r'claude-(' + VERSION.pattern + r')-linux-(?:x64|arm64)-[0-9a-f]{64}')
FILE_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
STAGE = '.claude-stage'
BAD_WAIT = (None, None)
VERIFIED_RESULTS = ('staged', 'duplicate', 'unchanged')
DAILY_ROUTE = 'claude-daily'
LEGACY_ROUTE = 'legacy'


class Reason(StrEnum):
    ACTIVE = 'active pin version is unknown'
    PLATFORM = 'native host platform is unsupported'
    ORIGIN = 'publisher redirect left the allowed origin'
    HTTP = 'publisher request failed'
    BOUNDS = 'publisher response exceeded a bound'
    MANIFEST = 'signed manifest has the wrong version, platform or shape'
    SIGNER = 'publisher key or manifest signature did not verify'
    DIGEST = 'executable length or SHA-256 did not match'
    DISK = 'insufficient disk headroom'
    STORAGE = 'release storage or a required system tool was unavailable'
    EXISTING = 'existing release directory did not verify'
    INTERRUPTED = 'release attempt interrupted'


class Held(Exception):
    def __init__(self, reason: Reason):
        self.reason = reason
        super().__init__(reason.value)


def _version(value: object) -> bool:
    return isinstance(value, str) and VERSION.fullmatch(value) is not None


def _version_parts(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split('.')))


def _digest(value: object) -> bool:
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def _size(value: object) -> bool:
    return type(value) is int and 0 < value <= PROGRAM_BYTES


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('duplicate fields')
    return fields


@dataclass(frozen=True)
class Candidate:
    version: str
    platform: str
    sha256: str
    size: int
    manifest_sha256: str

    def __post_init__(self):
        if (not _version(self.version) or self.platform not in PLATFORMS or not _digest(self.sha256)
                or not _size(self.size) or not _digest(self.manifest_sha256)):
            raise ValueError('invalid release candidate')

    @property
    def directory(self) -> str:
        return f'claude-{self.version}-{self.platform}-{self.sha256}'

    @property
    def path(self) -> str:
        return f'runtime/programs/{self.directory}/claude'

    @property
    def url(self) -> str:
        return f'{RELEASES}/{self.version}/{self.platform}/claude'

    def receipt(self) -> dict:
        return {**asdict(self), 'path': self.path, 'origin': self.url, 'signing_fingerprint': FINGERPRINT}


@dataclass
class State:
    used_date: str | None = None
    failures: int = 0
    result: str = ''
    error: str | None = None
    version: str | None = None
    etag: str | None = None
    modified: str | None = None
    pending: dict | None = None
    look: dict | None = None
    binding: str | None = None

    def __post_init__(self):
        if (type(self.failures) is not int or not 0 <= self.failures <= 6
                or self.result not in ('', 'deferred', 'attempting', 'held', 'at-or-below-active', 'at-active',
                                       'publisher-rollback', 'unchanged', 'duplicate', 'staged')
                or self.error not in (None, *Reason) or self.version is not None and not _version(self.version)
                or any(value is not None and not _header(value) for value in (self.etag, self.modified))):
            raise ValueError('invalid release state')

    def candidate(self) -> Candidate | None:
        if self.pending is None:
            return None
        row = self.pending
        candidate = Candidate(row['version'], row['platform'], row['sha256'], row['size'], row['manifest_sha256'])
        if row != candidate.receipt():
            raise ValueError('invalid candidate provenance')
        return candidate


@dataclass(frozen=True)
class Waiting:
    version: str
    found_at: str | None


@dataclass(frozen=True)
class DailyLook:
    """The first verified discovery, with the batch that verified the same receipt most recently."""
    candidate: Candidate
    at: datetime
    day: str
    batch: str
    route: str
    current_at: datetime
    current_batch: str


@dataclass(frozen=True)
class _First:
    digest: str
    look: dict | None
    result: str
    binding: str | None


def _clock() -> datetime:
    return datetime.now(UTC)


@contextmanager
def _directory(path: Path, mode: int | None = None, *, create_in: Directory | None = None):
    if create_in is not None:
        try:
            path.mkdir(mode=mode)
        except FileExistsError:
            pass
        else:
            os.fsync(create_in.fd)
    try:
        with release_discovery.directory(path, mode) as folder:
            yield folder
    except release_discovery.UnownedFile:
        raise Held(Reason.STORAGE) from None


def _owned_file(path: Path, flags: int, mode: int) -> int:
    try:
        return release_discovery.owned_file(path, flags, mode)
    except release_discovery.UnownedFile:
        raise Held(Reason.STORAGE) from None


@contextmanager
def _state_folder(root: Directory, *, create: bool = False):
    with _directory(root.path / 'program-releases', 0o700, create_in=root if create else None) as parent:
        with _directory(parent.path / SOURCE, 0o700, create_in=parent if create else None) as folder:
            yield folder


def _read_state(folder: Path, *, saved_at=None) -> State:
    try:
        fd = _owned_file(folder / 'state.json', FILE_READ, 0o600)
    except FileNotFoundError:
        return State()
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(METADATA_BYTES + 1)
        if saved_at is not None:
            saved_at.append(datetime.fromtimestamp(os.fstat(fd).st_mtime, UTC))
    if len(raw) > METADATA_BYTES:
        return State()
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
        if isinstance(data, dict) and 'used_date' not in data:
            for field in ('due_wall', 'due_monotonic', 'boot'):
                data.pop(field, None)  # keep the old receipt and validators, never its hourly deadline
        return State(**data)
    except (TypeError, ValueError, RecursionError):
        return State()


def _write_state(folder: Directory, state: State | Waiting | _First) -> None:
    name = 'waiting' if isinstance(state, Waiting) else 'state'
    if isinstance(state, _First):
        name = f'first-{state.digest}'
    temporary = folder.path / f'.{name}.tmp'
    temporary.unlink(missing_ok=True)
    fd = _owned_file(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as stream:
        json.dump(asdict(state), stream, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    if isinstance(state, _First):
        _publish_once(temporary, folder.path / f'{name}.json')
    else:
        temporary.replace(folder.path / f'{name}.json')
    os.fsync(folder.fd)


def _read_waiting(folder: Path):
    try:
        fd = _owned_file(folder / 'waiting.json', FILE_READ, 0o600)
        with os.fdopen(fd, 'rb') as stream:
            if os.fstat(fd).st_nlink != 1:
                return BAD_WAIT
            raw = stream.read(1025)
        row = json.loads(raw, object_pairs_hook=_unique) if len(raw) <= 1024 else {}
        version, at = row['version'], row['found_at']
        at = datetime.fromisoformat(at) if at is not None else None
        if set(row) == {'version', 'found_at'} and _version(version) and (at is None or at.utcoffset() == timedelta()):
            if at is not None:
                at.astimezone()  # The saved date must be representable in the status line's local time.
            return version, at
    except FileNotFoundError:
        return None
    except (OSError, Held, ValueError, OverflowError, KeyError, TypeError, RecursionError):
        pass
    return BAD_WAIT


def _pending_version(state):
    try:
        candidate = state.candidate()
        return candidate.version if candidate else None
    except (ValueError, TypeError, KeyError):
        return None


def _record_waiting(folder, previous, saved, pin, clock):
    version = _pending_version(saved)
    if not version or saved.result not in VERIFIED_RESULTS or saved.version != version:
        return
    old = _read_waiting(folder.path)
    active = _version_parts(_active_version(pin))
    if _version_parts(version) <= active:
        return
    prior = _pending_version(previous)
    if prior and _version_parts(prior) > active:
        version = max(version, prior, key=_version_parts)
    if old == BAD_WAIT:
        at = None  # A new observation cannot date a wait whose earlier history is damaged.
    elif old is not None and _version_parts(old[0]) > active:
        if _version_parts(version) <= _version_parts(old[0]):
            return
        _, at = old
    else:
        at = clock()
        at = at if at >= _window(_used_day(saved.used_date)) else None
    _write_state(folder, Waiting(version, at.isoformat() if at else None))


def waiting(ship):
    """A saved verified candidate, independent of discovery scheduling and its alerts."""
    if getattr(ship, 'tended_by', None) is not None:
        return None
    state, file_time = State(), []
    try:
        with _directory(ship.runtime) as root, _state_folder(root) as folder:
            record = _read_waiting(folder.path)
            with suppress(OSError, Held, ValueError, OverflowError):
                state = _read_state(folder.path, saved_at=file_time)
    except (OSError, Held):
        return None
    pending = _pending_version(state)
    version = max(filter(None, (pending, record[0] if record else None)), key=_version_parts, default=None)
    uncertain = f'{DISPLAY_NAME}: whether a newer release waits for its test is unknown' if record == BAD_WAIT else None
    if version is None:
        return uncertain
    try:
        pin = _active_version(ship.program_pins.get(SOURCE))
    except Held:
        pin = None
    if pin and _version_parts(version) <= _version_parts(pin):
        return uncertain
    at = None
    if record and record != BAD_WAIT and (not pin or _version_parts(record[0]) > _version_parts(pin)):
        _, at = record
    elif record != BAD_WAIT and pending == state.version and state.result in VERIFIED_RESULTS and file_time:
        used = _used_day(state.used_date)
        if used == file_time[0].date() and file_time[0] >= _window(used):
            at = file_time[0]  # proof by the saved completion, not by the date of reservation
    day = at.astimezone().strftime('%m-%d') if at else None
    if pin:
        timing = f'known since {day}' if day else 'date unknown'
        return f'{DISPLAY_NAME} {version} waits for its test ({timing}); {pin} in use'
    known = f'known since {day}' if day else 'known (date unknown)'
    return f'{DISPLAY_NAME} {version} {known}; version in use unknown'


def _audit(folder: Path, **receipt) -> None:
    fd = _owned_file(folder / 'requests.jsonl', os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, 'a', encoding='ascii') as stream:
        stream.write(json.dumps(receipt) + '\n')


def _header(value: object, limit: int = 256) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and all(' ' <= char <= '~' for char in value)


def _allowed(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (f'{parts.scheme}://{parts.netloc}' == ORIGIN and not parts.query and not parts.fragment
            and re.fullmatch(r'/[A-Za-z0-9._/-]{1,255}', parts.path) is not None)


def _tool(name: str) -> str:
    command = shutil.which(name, path=os.defpath)
    if command is None:
        raise Held(Reason.STORAGE)
    return command


def _env(home: Path) -> dict:
    return {'HOME': str(home), 'LC_ALL': 'C', 'PATH': os.defpath}


def _response(raw: bytes) -> tuple[int | None, Message]:
    # An interim HTTP response may precede the final header block.
    for block in reversed(raw.split(b'\r\n\r\n')):
        start, _, headers = block.partition(b'\r\n')
        if match := re.fullmatch(rb'HTTP/1\.[01] ([1-5][0-9]{2})(?: .*)?', start):
            try:
                return int(match[1]), parse_headers(BytesIO(headers + b'\r\n\r\n'))
            except HTTPException:
                raise Held(Reason.BOUNDS) from None
    return None, parse_headers(BytesIO())


@contextmanager
def _curl(stage: Directory, url: str, request_headers: dict, limit: int, seconds: float):
    command = [_tool('curl'), '--disable', '--noproxy', '*', '--proto', '=https',
               '--http1.1', '--silent', '--connect-timeout', '15', '--max-time', f'{seconds:.3f}',
               '--max-filesize', str(limit), '--output', '-']
    for name, value in request_headers.items():
        command += ['--header', f'{name}: {value}']
    reader, writer = os.pipe()
    try:
        try:
            process = subprocess.Popen([*command, '--dump-header', f'/proc/self/fd/{writer}', '--', url],
                                       env=_env(stage.path), pass_fds=(stage.fd, writer),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        finally:
            os.close(writer)
        with process:
            try:
                yield process, reader
            except BaseException:
                process.kill()
                raise
    finally:
        os.close(reader)


@dataclass(frozen=True)
class Response:
    status: int
    headers: Message
    received: int
    sha256: str


class Fetch:
    # Another publisher's fetch keeps this transport and names its own fixed origins (codex_release.Fetch).
    allowed = staticmethod(_allowed)
    location_bytes = 256

    def __init__(self, folder: Path, stage: Directory):
        self.folder, self.stage = folder, stage
        self.budget = release_discovery.Budget(time.monotonic, seconds=ATTEMPT_SECONDS)

    def get(self, url: str, target, limit: int, *, headers=None, expected: int | None = None,
            missing: Reason = Reason.HTTP) -> Response:
        for _ in range(4):
            if not self.allowed(url):
                raise Held(Reason.ORIGIN)
            response = self._get(url, target, limit, headers or {}, expected)
            if response.status == 404:
                raise Held(missing)
            if response.status not in (301, 302, 303, 307, 308):
                if response.status not in (200, 304) or response.status == 304 and not headers:
                    raise Held(Reason.HTTP)
                return response
            location = response.headers.get('Location', '')
            if not _header(location, self.location_bytes):
                raise Held(Reason.ORIGIN)
            try:
                url = urljoin(url, location)
            except ValueError:
                raise Held(Reason.ORIGIN) from None
            target.seek(0)
            target.truncate()
        raise Held(Reason.HTTP)

    def _get(self, url: str, target, limit: int, headers: dict, expected: int | None) -> Response:
        seconds = self.budget.remaining()
        if seconds < 0.01:
            raise Held(Reason.BOUNDS)
        raw = bytearray()
        count, digest = 0, hashlib.sha256()
        status = code = None
        try:
            try:
                with _curl(self.stage, url, headers, limit, seconds) as (process, header_fd):
                    # Drain both pipes so curl can keep writing either stream. One extra
                    # header byte distinguishes a full budget from an oversized response.
                    with DefaultSelector() as streams:
                        streams.register(header_fd, EVENT_READ)
                        streams.register(process.stdout, EVENT_READ)
                        while streams.get_map():
                            remaining = self.budget.remaining()
                            if remaining <= 0 or not (ready := streams.select(remaining)):
                                raise Held(Reason.BOUNDS)
                            for stream, _ in ready:
                                if stream.fd == header_fd:
                                    room = METADATA_BYTES - len(raw)
                                    chunk = os.read(header_fd, room + 1)
                                    if len(chunk) > room:
                                        raw.clear()  # An incomplete response has no final status to audit.
                                        raise Held(Reason.BOUNDS)
                                    raw.extend(chunk)
                                else:
                                    chunk = os.read(stream.fd, BLOCK)
                                    count += len(chunk)
                                    digest.update(chunk)
                                    if not self.budget.permits(count, limit):
                                        raise Held(Reason.BOUNDS)
                                    if chunk:
                                        target.write(chunk)
                                if not chunk:
                                    streams.unregister(stream.fd)
                    code = process.wait(timeout=max(0, self.budget.remaining()))
            finally:
                status, reply = _response(bytes(raw))
            if code in (28, 63):
                raise Held(Reason.BOUNDS)
            if code or status is None:
                raise Held(Reason.HTTP)
            if status == 200 and expected is not None:
                lengths = reply.get_all('Content-Length', ())
                if count != expected or lengths and lengths != [str(expected)]:
                    raise Held(Reason.DIGEST)
            return Response(status, reply, count, digest.hexdigest())
        except subprocess.TimeoutExpired:
            raise Held(Reason.BOUNDS) from None
        finally:
            _audit(self.folder, at=time.time(), origin=url, status=status, transport_exit=code,
                   bytes=count, sha256=digest.hexdigest())

    def metadata(self, url: str, *, limit: int = METADATA_BYTES, headers=None,
                 missing: Reason = Reason.HTTP) -> tuple[Response, bytes]:
        target = BytesIO()
        response = self.get(url, target, limit, headers=headers, missing=missing)
        return response, target.getvalue()


def _gpg(home: Path, stage_fd: int, *args: str) -> list[str]:
    command = [_tool('gpg'), '--no-options', '--homedir', str(home), '--batch', '--no-tty',
               '--disable-dirmngr', '--no-autostart', '--no-auto-key-retrieve', '--no-auto-key-locate',
               '--no-auto-key-import', '--no-random-seed-file', *args]
    try:
        result = subprocess.run(command, env=_env(home), pass_fds=(stage_fd,), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=15, check=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise Held(Reason.SIGNER) from None
    return result.stdout.decode('ascii', 'replace').split('\n')


def _verify(stage: Directory, key: bytes, manifest: bytes, signature: bytes) -> None:
    home = stage.path / 'openpgp'
    home.mkdir(mode=0o700)
    key_path, manifest_path, signature_path = (home / name for name in ('key.asc', 'manifest.json', 'manifest.sig'))
    for path, data in ((key_path, key), (manifest_path, manifest), (signature_path, signature)):
        path.write_bytes(data)
    # Fingerprints are emitted immediately after the corresponding public key record. The
    # isolated keyring accepts exactly one public primary key, independently of its user ID.
    rows = [line.split(':') for line in _gpg(home, stage.fd, '--with-colons', '--show-keys', str(key_path)) if line]
    primary = [index for index, row in enumerate(rows) if row[0] == 'pub']
    if len(primary) != 1 or any(row[0] in ('sec', 'ssb') for row in rows):
        raise Held(Reason.SIGNER)
    fingerprint = rows[primary[0] + 1] if primary[0] + 1 < len(rows) else []
    if fingerprint[:1] != ['fpr'] or fingerprint[9:10] != [FINGERPRINT]:
        raise Held(Reason.SIGNER)
    _gpg(home, stage.fd, '--import', str(key_path))
    lines = _gpg(home, stage.fd, '--status-fd', '1', '--verify', str(signature_path), str(manifest_path))
    statuses = [row[1:] for line in lines if (row := line.split())[:1] == ['[GNUPG:]']]
    valid = [row for row in statuses if row[:1] == ['VALIDSIG']]
    if (len(valid) != 1 or len(valid[0]) != 11 or valid[0][1] != FINGERPRINT or valid[0][-1] != FINGERPRINT
            or not any(row[:1] == ['GOODSIG'] for row in statuses)
            or any(row and row[0] in ('EXPSIG', 'EXPKEYSIG', 'REVKEYSIG', 'BADSIG', 'ERRSIG') for row in statuses)):
        raise Held(Reason.SIGNER)


def _manifest(raw: bytes, version: str, native: str, manifest_sha256: str) -> Candidate:
    try:
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
        entry = data['platforms'][native]
        if data['version'] != version or entry['binary'] != 'claude':
            raise ValueError('manifest does not name the requested artifact')
        return Candidate(version, native, entry['checksum'], entry['size'], manifest_sha256)
    except (KeyError, TypeError, ValueError, RecursionError):
        raise Held(Reason.MANIFEST) from None


def _active_version(pin) -> str:
    if pin is not None:
        # Baseline managed pins use claude-VERSION. A later promotion may name the
        # verified executable under its release directory.
        name = pin.path.name
        if name == 'claude' and (release := RELEASE_DIRECTORY.fullmatch(pin.path.parent.name)):
            return release[1]
        version = name.removeprefix('claude-')
        if name.startswith('claude-') and _version(version):
            return version
    raise Held(Reason.ACTIVE)


def _platform() -> str:
    arch = {'x86_64': 'x64', 'aarch64': 'arm64'}.get(platform.machine())
    try:
        libc = os.confstr('CS_GNU_LIBC_VERSION')
    except (OSError, ValueError):
        libc = None
    if platform.system() == 'Linux' and arch is not None and libc:
        return f'linux-{arch}'
    raise Held(Reason.PLATFORM)


def _installed(programs: Directory, candidate: Candidate) -> bool:
    path = programs.path / candidate.directory
    try:
        with _directory(path, 0o500) as release:
            try:
                fd = _owned_file(release.path / 'claude', FILE_READ, 0o500)
                with os.fdopen(fd, 'rb') as stream:
                    info = os.fstat(fd)
                    if (info.st_size == candidate.size
                            and hashlib.file_digest(stream, 'sha256').hexdigest() == candidate.sha256):
                        return True
            except (OSError, Held):
                pass
            raise Held(Reason.EXISTING)
    except FileNotFoundError:
        return False
    except (OSError, Held):
        raise Held(Reason.EXISTING) from None


def _clean_stage(stage: Path) -> None:
    try:
        with _directory(stage) as pocket:
            if stat.S_IMODE(os.fstat(pocket.fd).st_mode) not in (0o500, 0o700):
                raise Held(Reason.STORAGE)
            # A stop between chmod and rename can leave the staging directory read-only.
            os.fchmod(pocket.fd, 0o700)
    except FileNotFoundError:
        return
    shutil.rmtree(stage)


@contextmanager
def _staging(programs: Directory):
    path = programs.path / STAGE
    _clean_stage(path)  # only this source's staging name, while holding its lock
    path.mkdir(mode=0o700)
    try:
        with _directory(path, 0o700) as stage:
            yield stage
    finally:
        _clean_stage(path)


def _publish_once(prepared: Path, destination: Path) -> None:
    try:
        at_cwd = -100  # Linux AT_FDCWD. Both paths are absolute.
        post_dir._rename_noreplace(prepared, destination, at_cwd, at_cwd)
    except FileExistsError:
        raise Held(Reason.EXISTING) from None


def _publish(programs: Directory, stage: Directory, fetch: Fetch, candidate: Candidate) -> None:
    free, total = write_bound.disk_space(str(programs.path))
    if free - candidate.size < write_bound.floor(total):
        raise Held(Reason.DISK)
    fd = _owned_file(stage.path / 'claude', os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w+b') as binary:
        response = fetch.get(candidate.url, binary, candidate.size, expected=candidate.size)
        if response.sha256 != candidate.sha256:
            raise Held(Reason.DIGEST)
        binary.flush()
        os.fchmod(fd, 0o500)
        os.fsync(fd)
        binary.seek(0)
        if hashlib.file_digest(binary, 'sha256').hexdigest() != candidate.sha256:
            raise Held(Reason.DIGEST)
    free, total = write_bound.disk_space(str(programs.path))
    if free < write_bound.floor(total):
        raise Held(Reason.DISK)
    shutil.rmtree(stage.path / 'fetch')  # publish only the executable
    os.fchmod(stage.fd, 0o500)
    os.fsync(stage.fd)
    _publish_once(programs.path / STAGE, programs.path / candidate.directory)
    os.fsync(programs.fd)


def _discover(folder: Path, programs: Directory, pin, state: State) -> State:
    active, native = _active_version(pin), _platform()
    previous = state.candidate()
    validators = {name: value for name, value in (('If-None-Match', state.etag),
                                                  ('If-Modified-Since', state.modified)) if value}
    with _staging(programs) as stage, _directory(stage.path / 'fetch', 0o700, create_in=stage) as scratch:
        fetch = Fetch(folder, scratch)
        response, raw = fetch.metadata(f'{RELEASES}/latest', headers=validators, limit=256)
        unchanged = response.status == 304
        version = state.version if unchanged else raw.decode('ascii', 'replace').strip()
        if not _version(version):
            raise Held(Reason.MANIFEST)
        candidate = None
        if version == active:
            result = 'at-active'
        elif _version_parts(version) < _version_parts(active):
            result = 'publisher-rollback'
        elif (unchanged and previous is not None and previous.version == version and previous.platform == native
              and _installed(programs, previous)):
            candidate, result = previous, 'unchanged'
        else:
            url = f'{RELEASES}/{version}/manifest.json'
            manifest_response, manifest = fetch.metadata(url, missing=Reason.MANIFEST)
            _, signature = fetch.metadata(f'{url}.sig', missing=Reason.SIGNER)
            _, key = fetch.metadata(KEY_URL, missing=Reason.SIGNER)
            _verify(scratch, key, manifest, signature)
            candidate = _manifest(manifest, version, native, manifest_response.sha256)
            result = 'duplicate' if _installed(programs, candidate) else 'staged'
            if result == 'staged':
                _publish(programs, stage, fetch, candidate)
        etag, modified = response.headers.get('ETag'), response.headers.get('Last-Modified')
        return replace(state, version=version, failures=0, result=result, error=None,
                       etag=etag if _header(etag) else state.etag if unchanged else None,
                       modified=modified if _header(modified) else state.modified if unchanged else None,
                       pending=candidate.receipt() if candidate is not None else None)


def _preserve_first(folder: Directory, state: State) -> None:
    """Before rotating the only copy of a discovery, keep its first sight, even an undated legacy one."""
    digest = state.pending.get('sha256') if isinstance(state.pending, dict) else None
    if not _digest(digest):
        return
    try:
        (folder.path / f'first-{digest}.json').lstat()
    except FileNotFoundError:
        pass
    else:
        return
    if (state.result in VERIFIED_RESULTS and state.error is None and state.failures == 0
            and state.version is not None and state.version == _pending_version(state) and isinstance(state.look, dict)
            and state.look.get('day') == state.used_date):
        first = _First(digest, state.look, state.result, state.binding)
    else:
        first = _First(digest, None, '', None)
    _write_state(folder, first)


def _first(folder: Path, digest: str) -> _First | None:
    try:
        fd = _owned_file(folder / f'first-{digest}.json', FILE_READ, 0o600)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(METADATA_BYTES + 1)
    if len(raw) > METADATA_BYTES:
        raise ValueError('oversized first observation')
    first = _First(**json.loads(raw, object_pairs_hook=_unique))
    if first.digest != digest:
        raise ValueError('different first observation')
    return first


def _binding(look: dict, result: str, candidate: Candidate, pin, first_look: dict | None) -> str:
    """Bind both batches and the exact pair, including the admission and the whole publisher receipt."""
    baseline = dict(name=pin.name, version=_active_version(pin), path=pin.program_path,
                    sha256=pin.sha256, admission=pin.admission_sha256)
    fields = dict(look=look, result=result, candidate=candidate.receipt(), baseline=baseline, first=first_look)
    return hashlib.sha256(json.dumps(fields, sort_keys=True, allow_nan=False).encode('ascii')).hexdigest()


def _claim_day(folder: Directory, state: State, now: datetime, route: str) -> State | None:
    """Use the existing day claim. Archive before replacement so either side of a cut retains the first sight."""
    def save(claimed):
        if claimed.result == 'attempting':
            _preserve_first(folder, state)
            claimed.look = dict(program=SOURCE, route=route, day=claimed.used_date, at=now.isoformat(),
                                batch=secrets.token_hex(16))
        _write_state(folder, claimed)

    return release_discovery.claim_day(replace(state, look=None, binding=None), now, save)


def _completed(folder: Directory, reserved: State, success: State, pin) -> State:
    saved = replace(success, used_date=reserved.used_date, look=reserved.look, binding=None)
    if saved.result not in VERIFIED_RESULTS:
        return saved
    candidate = saved.candidate()
    if saved.look['route'] == LEGACY_ROUTE:
        # Keep the existing discovery outcome even without a receipt. No legacy consumer depends on the archive.
        if candidate is not None:
            saved.binding = _binding(saved.look, saved.result, candidate, pin, saved.look)
        return saved
    if (candidate is None or candidate.version != saved.version or candidate.platform != _platform()
            or saved.result == 'unchanged' and saved.pending != reserved.pending
            or saved.error is not None or saved.failures
            or _version_parts(candidate.version) <= _version_parts(_active_version(pin))):
        raise Held(Reason.MANIFEST)
    first = _first(folder.path, candidate.sha256)
    saved.binding = _binding(saved.look, saved.result, candidate, pin, first.look if first else saved.look)
    return saved


def poll(runtime: Path, pin, *, clock=None) -> datetime:
    """Run one due attempt under the source lock. Return the next UTC wake time."""
    clock = clock or _clock
    with _directory(runtime) as root, _state_folder(root, create=True) as folder:
        with release_discovery.poll_lock(folder.path / 'poll.lock', _owned_file) as held:
            return _poll(root, folder, pin, clock) if held else clock() + RETRY


def _poll(root: Directory, folder: Directory, pin, clock, *, route=LEGACY_ROUTE) -> datetime:
    state = _read_state(folder.path)
    if state.result == 'attempting':
        try:
            with _directory(root.path / 'programs', 0o700) as programs:
                _clean_stage(programs.path / STAGE)
        except FileNotFoundError:
            pass
        state = replace(state, result='held', error=Reason.INTERRUPTED)
        _write_state(folder, state)
    now = clock()
    if now.utcoffset() is None or route not in (LEGACY_ROUTE, DAILY_ROUTE):
        raise Held(Reason.STORAGE)
    now = now.astimezone(UTC)
    reserved = _claim_day(folder, state, now, route)
    if reserved is None:
        return _next_window(now, _used_day(state.used_date))
    try:
        with _directory(root.path / 'programs', 0o700, create_in=root) as programs:
            current = clock()
            if (current.utcoffset() is None or current.astimezone(UTC).date() != now.date()
                    or current < _window(now.date())):
                raise Held(Reason.INTERRUPTED)
            success = _discover(folder.path, programs, pin, state)
            saved = _completed(folder, reserved, success, pin)
    except Held as error:
        _write_state(folder, replace(reserved, result='held', error=error.reason))
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        _write_state(folder, replace(reserved, result='held', error=Reason.STORAGE))
    else:
        _write_state(folder, saved)
        # The optional status history cannot change the saved look or its next time.
        with suppress(Exception):
            _record_waiting(folder, state, saved, pin, clock)
    return _window(now.date() + DAY)


def status(ship) -> tuple[list[str], list[str]]:
    """Keep publication holds visible even when the next discovery has replaced its pending receipt."""
    alarms, notices = _discovery_status(ship)
    if getattr(ship, 'release_qualification', None) and not getattr(ship, 'tended_by', None):
        from . import claude_publication

        outcome = claude_publication.status(ship)
        if outcome is not None:
            (alarms if outcome.state == 'held' else notices).append(outcome.message)
    return alarms, notices


def _discovery_status(ship):
    """Return discovery holds and informational notices from one read of the last observation."""
    if SOURCE not in getattr(ship, 'release_sources', ()) and not getattr(ship, 'release_qualification', None):
        return [], []
    if getattr(ship, 'tended_by', None) is not None:
        return [f'{SOURCE} release look held (this ship is tended)'], []
    reasons = []
    try:
        with _directory(ship.runtime) as root, _state_folder(root) as folder:
            state = _read_state(folder.path)
            try:
                os.close(_owned_file(folder.path / 'poll.lock', FILE_READ, 0o600))
            except (Held, OSError) as error:
                if not isinstance(error, FileNotFoundError) or state != State():
                    reasons.append('its lock file could not be read')
    except FileNotFoundError:
        return [], []
    except (Held, OSError):
        return [f'{SOURCE} release look held (its saved state could not be read)'], []
    now = _clock()
    used = _used_day(state.used_date)
    if used is not None and now.date() < used:
        reasons.append('the clock is before the saved date')
    elif used is not None and now.date() - used > 2 * DAY:
        reasons.append('no look recorded for two days')
    if state.error:
        reasons.append(state.error)
    if reasons:
        line = f'{SOURCE} release look held ({", ".join(reasons)})'
        if used is not None:
            from ..credential import _shown
            line += f' · next look from {_shown(_next_window(now, used))}'
        return [line], []
    if state.result in ('publisher-rollback', 'at-or-below-active') and state.version is not None:
        try:
            active = _active_version(ship.program_pins.get(SOURCE))
        except Held:
            pass
        else:
            if _version_parts(state.version) < _version_parts(active):
                return [], [f'{SOURCE} publisher rollback: latest {state.version}, active {active}']
    if state.result in ('staged', 'duplicate', 'unchanged'):
        from .claude_qualification import EVIDENCE_ONLY, saved_result

        try:
            candidate = state.candidate()
        except (KeyError, TypeError, ValueError):
            return [f'{SOURCE} release qualification held (candidate receipt is unreadable)'], []
        if candidate is not None and (result := saved_result(ship.runtime, candidate.sha256)) is not None:
            alarms, notices = [], []
            retried = saved_result(ship.runtime, candidate.sha256, attempt=2)
            third = saved_result(ship.runtime, candidate.sha256, attempt=3) if retried is not None else None
            fourth = saved_result(ship.runtime, candidate.sha256, attempt=4) if third is not None else None
            if retried is not None and result.state == 'held':
                # Its reviewed retry stands for it now: the first attempt is named, no longer alarmed.
                notices.append(f'{SOURCE} release qualification first attempt held at {result.stage}; retried')
                result = None
            if third is not None and retried.state == 'held':
                # Its reviewed third attempt stands for the retry in turn.
                notices.append(f'{SOURCE} release qualification reviewed retry held at {retried.stage}; tried a third time')
                retried = None
            if fourth is not None and third.state == 'held':
                # And the one reviewed fourth attempt stands for the third.
                notices.append(f'{SOURCE} release qualification reviewed third attempt held at {third.stage}; '
                               'tried a fourth time')
                third = None
            # Every attempt is named: the first as it ended, its one reviewed retry, its one reviewed third attempt and
            # its one reviewed fourth attempt, where there are.
            for attempt, name, found in ((1, 'release qualification', result),
                                         (2, 'release qualification reviewed retry', retried),
                                         (3, 'release qualification reviewed third attempt', third),
                                         (4, 'release qualification reviewed fourth attempt', fourth)):
                if found is None:
                    continue
                if found.state == 'held':
                    from .claude_qualification import PRIVATE_RENEWAL_HELD

                    named = f' ({PRIVATE_RENEWAL_HELD})' if PRIVATE_RENEWAL_HELD in found.details else ''
                    alarms.append(f'{SOURCE} {name} held at {found.stage}{named}')
                elif found.state == EVIDENCE_ONLY:
                    pin = ship.program_pins.get(SOURCE)
                    if not (pin and pin.sha256 == candidate.sha256 and pin.admission_sha256 == found.admission):
                        notices.append(f'{SOURCE} {name} {found.state}; {found.details[0]}')
                else:
                    notices.append(f'{SOURCE} {name} {found.state}')
            return alarms, notices
    return [], []


class Schedule(release_discovery.Schedule):
    def __init__(self):
        super().__init__(SOURCE, lambda runtime, pin: poll(runtime, pin), lambda: _clock(), (Held, OSError))


def _daily_time(look: dict) -> datetime:
    day = _used_day(look['day'])
    at = datetime.fromisoformat(look['at'])
    if (set(look) != {'program', 'route', 'day', 'at', 'batch'} or look['program'] != SOURCE
            or look['route'] != DAILY_ROUTE or not re.fullmatch('[0-9a-f]{32}', look['batch'])
            or at.utcoffset() != timedelta() or at.isoformat() != look['at']
            or day != at.date() or at < _window(day)):
        raise ValueError('invalid daily look')
    return at


def daily_look(runtime: Path, pin) -> DailyLook | None:
    """Read only a current verified daily pair. Never date a legacy receipt from a subsequent look.

    Discovery keeps the original in state.json until the next reservation archives it. Neither a repeat
    nor an archive alone authorizes work. A dispatcher must recheck this snapshot before use.
    """
    from ..ship import ProgramPinError

    try:
        with _directory(runtime) as root, _state_folder(root) as folder:
            state = _read_state(folder.path)
            if (state.result not in VERIFIED_RESULTS or state.error is not None or state.failures
                    or state.look is None or state.used_date != state.look['day'] or pin is None
                    or pin.name != SOURCE or pin.trial is not None or not _digest(pin.sha256)):
                return None
            current = _daily_time(state.look)
            candidate = state.candidate()
            if (candidate is None or candidate.version != state.version or candidate.platform != _platform()
                    or candidate.sha256 == pin.sha256
                    or _version_parts(candidate.version) <= _version_parts(_active_version(pin))
                    or pin.path != runtime / 'programs' / pin.program_path):
                return None
            first = _first(folder.path, candidate.sha256)
            if first is None:
                first = _First(candidate.sha256, state.look, state.result, state.binding)
            if first.look is None or first.result not in VERIFIED_RESULTS:
                return None
            at = _daily_time(first.look)
            if (at > current or (at.date() == current.date() and first.look != state.look)
                    or (at < current and first.look['batch'] == state.look['batch'])
                    or first.binding != _binding(first.look, first.result, candidate, pin, first.look)
                    or state.binding != _binding(state.look, state.result, candidate, pin, first.look)):
                return None
            pin.verified()
            with verified_executable(runtime, candidate):
                if state != _read_state(folder.path):
                    return None
            return DailyLook(candidate, at, first.look['day'], first.look['batch'], DAILY_ROUTE,
                             current, state.look['batch'])
    except (OSError, Held, ProgramPinError, KeyError, TypeError, ValueError, RecursionError):
        return None


def staged_candidate(runtime: Path) -> Candidate | None:
    """Qualification starts from the publisher's current good pending receipt.

    The first day a look is switched on, the look only defers (release_discovery.claim_day): it keeps the state's
    receipt, version and error as they were and fetches nothing. Such a deferral still offers the receipt it carries,
    for qualification as evidence only, when that receipt is whole, names the state's own version and no error
    stands beside it. The deferral is no publisher look: the budget, the claim and the wait are unchanged, and the
    executable is verified byte for byte before any use, as for every receipt."""
    try:
        with _directory(runtime) as root, _state_folder(root) as folder:
            state = _read_state(folder.path)
            if state.result == 'deferred':
                if (state.error is not None or not isinstance(state.pending, dict)
                        or state.pending.get('version') != state.version):
                    return None
            elif state.result not in ('staged', 'duplicate', 'unchanged'):
                return None
            return state.candidate()
    except FileNotFoundError:
        return None
    except (KeyError, TypeError, ValueError) as error:
        raise Held(Reason.STORAGE) from error


@contextmanager
def verified_executable(runtime: Path, candidate: Candidate):
    """Read the staged artifact without discovery, fetching or execution."""
    try:
        with _directory(runtime) as root, _directory(root.path / 'programs', 0o700) as programs:
            with _directory(programs.path / candidate.directory, 0o500) as release:
                fd = _owned_file(release.path / 'claude', FILE_READ, 0o500)
                with os.fdopen(fd, 'rb') as stream:
                    if (os.fstat(fd).st_size != candidate.size
                            or hashlib.file_digest(stream, 'sha256').hexdigest() != candidate.sha256):
                        raise Held(Reason.DIGEST)
                    stream.seek(0)
                    yield stream
    except FileNotFoundError:
        raise Held(Reason.EXISTING) from None
