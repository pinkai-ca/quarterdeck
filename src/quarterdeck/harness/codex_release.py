"""Codex: the pinned package bundle, its bootstrap, and the once-a-day signed release batch.

The ship names Codex's exact package in [programs.codex] (`bin/codex` inside a bundle below runtime/programs).
`stage_installed` copies the package already in use, read-only, into that form. With "codex" in
`ship.release_sources` the service runs one batch per due UTC day in the background (`Schedule`). The batch
records the day before any request; it reads openai/codex's latest release, downloads the exact package
archive and its Sigstore bundle, verifies the signature (codex_signature) before decompressing a byte, unpacks
the archive under fixed rules, publishes the verified tree once by version and digest, and then qualifies that
exact candidate in a disposable ship (codex_cases) while the declared pin stays in use. The pin itself changes
only by a reviewed declaration.
"""

from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import tarfile
import time
from urllib.parse import urlsplit

from .. import post_dir, program_bundle, release_discovery as discovery, write_bound
from ..release_discovery import DAY, RETRY
from ..ship import ProgramPin, ProgramPinError, ShipError
from . import claude_release as transport, codex_signature as signature

PROGRAM = SOURCE = 'codex'
DISPLAY_NAME = 'Codex'
PUBLISHER = 'openai.codex'
REPOSITORY = signature.REPOSITORY
API = 'https://api.github.com/repos/openai/codex/releases'
LATEST = f'{API}/latest'
ASSET_HOST = 'release-assets.githubusercontent.com'
VERSION = re.compile(r'0\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})')
TARGETS = {'x86_64': 'x86_64-unknown-linux-musl', 'aarch64': 'aarch64-unknown-linux-musl'}
ENTRY = Path('bin/codex')
COMPANIONS = ('codex', 'codex-code-mode-host')  # the installed standalone release's bin/ (0.166.0)
RELEASE_DIRECTORY = re.compile(r'codex-(' + VERSION.pattern + r')-(' + '|'.join(TARGETS.values()) + r')-([0-9a-f]{64})')
RELEASE_BYTES = 2 * 1024 ** 2  # the release's JSON lists every asset of every platform (about 400 KB)
ARCHIVE_BYTES = discovery.PROGRAM_BYTES
UNPACKED_BYTES = 2 * 1024 ** 3
ENTRIES = 4096
MEMBER = re.compile(r'(?:[A-Za-z0-9][A-Za-z0-9._+-]*/)*[A-Za-z0-9][A-Za-z0-9._+-]*')
STAGE = '.codex-stage'
ROUTE = 'subscription'

# Exact package versions with a measured subscription GET and response of the form
# accepted by allowance. Only the path varies. The subscription host stays fixed.
STATUS_PATHS = {
    '0.177.1': '/backend-api/wham/usage',
}


class Reason(StrEnum):
    ACTIVE = 'active pin version is unknown'
    PLATFORM = 'native host platform is unsupported'
    ORIGIN = 'publisher redirect left the allowed origin'
    HTTP = 'publisher request failed'
    BOUNDS = 'publisher response exceeded a bound'
    RELEASE = 'publisher release has the wrong version, tag or shape'
    DIGEST = 'archive length or SHA-256 did not match'
    SIGNATURE = 'archive signature did not verify'
    VERIFIER = 'release verifier or trust root unavailable'
    LAYOUT = 'package archive layout refused'
    DISK = 'insufficient disk headroom'
    ZSTD = 'compression.zstd is unavailable'
    STORAGE = 'release storage or a required system tool was unavailable'
    EXISTING = 'existing release directory did not verify'
    INTERRUPTED = 'release attempt interrupted'


class Held(Exception):
    """A held attempt: its reason, and the verifier's own bounded, sanitized words when it ran and refused."""

    def __init__(self, reason: Reason, detail: str | None = None):
        self.reason = reason
        self.detail = detail
        super().__init__(reason.value)


def _version_parts(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split('.')))


# ---- the publisher's release, as data -------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    version: str
    target: str
    archive: str
    archive_url: str
    archive_sha256: str
    archive_size: int
    bundle_url: str
    bundle_size: int

    def __post_init__(self):
        name = f'codex-package-{self.target}.tar.zst'
        url = f'{REPOSITORY}/releases/download/{signature.tag(self.version)}/{name}'
        if (not isinstance(self.version, str) or not VERSION.fullmatch(self.version)
                or self.target not in TARGETS.values() or self.archive != name or self.archive_url != url
                or self.bundle_url != f'{url}.sigstore' or not signature.DIGEST.fullmatch(self.archive_sha256)
                or type(self.archive_size) is not int or not 0 < self.archive_size <= ARCHIVE_BYTES
                or type(self.bundle_size) is not int or not 0 < self.bundle_size <= signature.BUNDLE_BYTES):
            raise ValueError('invalid release candidate')

    def identity(self) -> str:
        """The digest that binds the tag and the exact archive and bundle the publisher listed."""
        fields = [signature.tag(self.version), self.archive, self.archive_url, self.archive_sha256,
                  self.archive_size, self.bundle_url, self.bundle_size]
        return hashlib.sha256(json.dumps(fields, separators=(',', ':')).encode()).hexdigest()


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('duplicate fields')
    return fields


def release_candidate(raw: bytes, target: str, version: str | None = None) -> Candidate:
    """The latest (or the named) stable release's exact package archive and bundle, or a hold."""
    try:
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
        name = data['tag_name']
        found = name.removeprefix('rust-v') if isinstance(name, str) and name.startswith('rust-v') else None
        if (found is None or not VERSION.fullmatch(found) or version is not None and found != version
                or data['html_url'] != f'{REPOSITORY}/releases/tag/{name}'
                or data['draft'] is not False or data['prerelease'] is not False):
            raise ValueError('outside the stable Codex release line')
        archive = f'codex-package-{target}.tar.zst'
        rows = {}
        for asset in data['assets']:
            if asset['name'] in (archive, f'{archive}.sigstore'):
                if asset['name'] in rows:
                    raise ValueError('ambiguous asset')
                rows[asset['name']] = asset
        package, bundle = rows[archive], rows[f'{archive}.sigstore']
        digest = package['digest']
        if not isinstance(digest, str) or not digest.startswith('sha256:'):
            raise ValueError('archive digest missing')
        candidate = Candidate(found, target, archive, package['browser_download_url'], digest[7:],
                              package['size'], bundle['browser_download_url'], bundle['size'])
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        raise Held(Reason.RELEASE) from None
    return candidate


def allowed(url: str) -> bool:
    """openai/codex's release API, its download path and GitHub's asset host; nothing else, https only."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != 'https' or parts.fragment or parts.username or parts.password or port is not None:
        return False
    if parts.netloc == 'api.github.com':
        return not parts.query and re.fullmatch(r'/repos/openai/codex/releases/(?:latest|tags/rust-v[0-9.]{5,20})',
                                                parts.path) is not None
    if parts.netloc == 'github.com':
        return not parts.query and re.fullmatch(r'/openai/codex/releases/download/rust-v[0-9.]{5,20}/'
                                                r'codex-package-[a-z0-9_-]{1,64}\.tar\.zst(?:\.sigstore)?',
                                                parts.path) is not None
    return parts.netloc == ASSET_HOST and re.fullmatch(r'/[A-Za-z0-9._/-]{1,512}', parts.path) is not None


class Fetch(transport.Fetch):
    allowed = staticmethod(allowed)
    location_bytes = 4096  # GitHub's asset redirects carry a signed query


def _translate(error: transport.Held) -> Held:
    return Held(Reason[error.reason.name] if error.reason.name in Reason.__members__ else Reason.HTTP)


# ---- the archive, unpacked under fixed rules -------------------------------------------------------------------


class _Bounded:
    """A decompressed stream that stops at a fixed number of bytes, so a small archive cannot unpack without end."""

    def __init__(self, stream, limit):
        self.stream, self.left = stream, limit

    def read(self, size=-1):
        size = self.left + 1 if size is None or size < 0 else min(size, self.left + 1)
        block = self.stream.read(size)
        self.left -= len(block)
        if self.left < 0:
            raise Held(Reason.LAYOUT)
        return block


def _manifest_digest(files: dict[str, tuple[int, bytes]], directories: set[str]) -> str:
    """program_bundle's digest computed from what was unpacked, so the tree on disk must equal it."""
    digest = hashlib.sha256(b'quarterdeck-program-bundle-v1\0' + os.fsencode(ENTRY) + b'\0')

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


def _sync(fd: int) -> None:
    """The Codex publisher's one storage barrier: an unpacked or copied tree, its publication and the day's claim."""
    os.fsync(fd)


def _space(folder: Path, need: int) -> None:
    free, total = write_bound.disk_space(str(folder))
    if free - need < write_bound.floor(total):
        raise Held(Reason.DISK)


def unpack(archive, destination: Path, candidate: Candidate) -> str:
    """Unpack the verified tar.zst into the empty destination. Return the manifest digest of what was written.

    Only regular files and directories with plain relative names; no links, devices, setuid, setgid or sticky
    bits; a bounded number of entries and unpacked bytes; executables 0500, other files 0400, directories 0700.
    """
    try:
        from compression import zstd
    except ImportError:
        raise Held(Reason.ZSTD) from None
    files, directories, listed, unpacked = {}, set(), set(), 0
    try:
        with zstd.ZstdFile(archive, 'rb') as raw, tarfile.open(fileobj=_Bounded(raw, UNPACKED_BYTES + 1024 ** 2),
                                                               mode='r|') as package:
            for count, member in enumerate(package, 1):
                name = member.name.removesuffix('/') if member.isdir() else member.name
                if (count > ENTRIES or not MEMBER.fullmatch(name) or name in files or name in listed
                        or member.mode & 0o7000 or any(name.startswith(f'{path}/') for path in files)):
                    raise Held(Reason.LAYOUT)
                parent = name.rpartition('/')[0]
                for index, part in enumerate(parts := parent.split('/') if parent else []):
                    folder = '/'.join(parts[:index + 1])
                    if folder in files:
                        raise Held(Reason.LAYOUT)
                    if folder not in directories:
                        (destination / folder).mkdir(mode=0o700)
                        directories.add(folder)
                if member.isdir():
                    listed.add(name)  # a directory is listed once; one made for an earlier child is the same one
                    if name not in directories:
                        (destination / name).mkdir(mode=0o700)
                        directories.add(name)
                    continue
                if not member.isreg() or name in directories or not 0 <= member.size <= ARCHIVE_BYTES:
                    raise Held(Reason.LAYOUT)
                unpacked += member.size
                if unpacked > UNPACKED_BYTES:
                    raise Held(Reason.LAYOUT)
                _space(destination, member.size)
                mode = 0o500 if member.mode & 0o111 else 0o400
                fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                digest = hashlib.sha256()
                with os.fdopen(fd, 'wb') as output, package.extractfile(member) as source:
                    left = member.size
                    while left:
                        block = source.read(min(1024 ** 2, left))
                        if not block:
                            raise Held(Reason.LAYOUT)
                        output.write(block)
                        digest.update(block)
                        left -= len(block)
                    output.flush()
                    _sync(output.fileno())
                    os.fchmod(output.fileno(), mode)
                files[name] = (mode, digest.digest())
    except (tarfile.TarError, zstd.ZstdError, EOFError, ValueError):
        raise Held(Reason.LAYOUT) from None
    _package_layout(destination, files, candidate)
    for folder in sorted(directories, key=lambda path: -path.count('/')):
        fd = os.open(destination / folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _sync(fd)
        finally:
            os.close(fd)
    return _manifest_digest(files, directories)


def _package_layout(destination: Path, files: dict, candidate: Candidate) -> None:
    """The package names its own entry point, version and target: they must be this release's."""
    if files.get(str(ENTRY), (0,))[0] != 0o500 or 'codex-package.json' not in files:
        raise Held(Reason.LAYOUT)
    fd = os.open(destination / 'codex-package.json', os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(discovery.METADATA_BYTES + 1)
    try:
        layout = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
        if (len(raw) > discovery.METADATA_BYTES or layout.get('entrypoint') != str(ENTRY)
                or layout.get('version') != candidate.version or layout.get('target') != candidate.target):
            raise ValueError('package layout differs')
    except (ValueError, AttributeError, UnicodeError, RecursionError):
        raise Held(Reason.LAYOUT) from None


# ---- the bundle in runtime/programs ----------------------------------------------------------------------------


def bundle_name(version: str, target: str, digest: str) -> str:
    return f'codex-{version}-{target}-{digest}'


def active_version(pin) -> str:
    """The declared pin's version, from its bundle's name (codex-<version>-<target>-<digest>)."""
    if pin is not None and pin.bundle is not None and pin.path.relative_to(pin.bundle) == ENTRY:
        found = RELEASE_DIRECTORY.fullmatch(pin.bundle.name)
        if found and found[3] == pin.sha256:
            return found[1]
    raise Held(Reason.ACTIVE)


def _target() -> str:
    target = TARGETS.get(platform.machine())
    if platform.system() != 'Linux' or target is None:
        raise Held(Reason.PLATFORM)
    return target


@contextmanager
def _directory(path: Path, mode: int | None = None, *, create: bool = False):
    try:
        with discovery.directory(path, mode, create=create) as folder:
            yield folder
    except discovery.UnownedFile:
        raise Held(Reason.STORAGE) from None


def remove_tree(parent: int, name: str) -> None:
    """Remove one tree below the folder held open as PARENT, never following a link, each folder made writable first,
    one at a time, before anything in it is removed: a published release tree is read-only (0500). Anything that
    removes or replaces a release tree uses this, under the release lock. A folder not this user's holds as storage."""
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        if os.fstat(fd).st_uid != os.getuid():
            raise Held(Reason.STORAGE)
        os.fchmod(fd, 0o700)
        for child in os.listdir(fd):
            if stat.S_ISDIR(os.stat(child, dir_fd=fd, follow_symlinks=False).st_mode):
                remove_tree(fd, child)
            else:
                os.unlink(child, dir_fd=fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent)


def _read_only(parent: int, name: str) -> None:
    """Make every folder of a just-published tree read-only (0500), innermost first, never following a link."""
    for _, _, _, fd in os.fwalk(name, dir_fd=parent, topdown=False, follow_symlinks=False):
        os.fchmod(fd, 0o500)
        _sync(fd)


def _clean_stage(programs: discovery.Directory) -> None:
    """Remove this source's staging tree, made writable again first (a stop can leave read-only files)."""
    stage = programs.path / STAGE
    if not os.path.lexists(stage):
        return
    info = os.stat(STAGE, dir_fd=programs.fd, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise Held(Reason.STORAGE)
    remove_tree(programs.fd, STAGE)


@contextmanager
def _staging(programs: discovery.Directory):
    _clean_stage(programs)  # only this source's staging name, while holding its lock
    (programs.path / STAGE).mkdir(mode=0o700)
    try:
        with _directory(programs.path / STAGE, 0o700) as stage:
            yield stage
    finally:
        _clean_stage(programs)


def _publish(programs: discovery.Directory, real: Path, version: str, target: str, digest: str) -> ProgramPin:
    """One no-replace rename by version and digest; an existing release directory must verify instead.

    ``real`` is runtime/programs by its ordinary path: the bundle digest walks owned directories by name.
    """
    prepared = real / STAGE / 'bundle'
    if program_bundle.bundle_digest(prepared, ENTRY) != digest:
        raise Held(Reason.LAYOUT)  # the tree on disk is not exactly what was unpacked
    name = bundle_name(version, target, digest)
    try:
        post_dir._rename_noreplace(f'{STAGE}/bundle', name, programs.fd, programs.fd)
    except FileExistsError:
        pass  # an existing directory is used only after the complete verification below
    else:
        _read_only(programs.fd, name)  # published read-only, as the Claude bundles beside it are
    _sync(programs.fd)
    pin = ProgramPin(PROGRAM, real / name / ENTRY, digest, real / name)
    try:
        pin.verified()
    except ProgramPinError:
        raise Held(Reason.EXISTING) from None
    return pin


def stage_installed(runtime: Path, source: Path) -> dict:
    """Copy the standalone release already in use into a verified bundle. It reads the source, never writes it.

    The source is a release directory such as ~/.codex/packages/standalone/releases/<version>-<target>, holding
    exactly bin/codex and bin/codex-code-mode-host. Nothing is run. The result names the path and SHA-256 that a
    reviewed [programs.codex] declaration takes.
    """
    found = re.fullmatch(f'({VERSION.pattern})-({"|".join(TARGETS.values())})', source.name)
    if found is None:
        raise ValueError('the source is not a standalone Codex release directory')
    version, target = found[1], found[2]
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    real = runtime / 'programs'
    with discovery.directory(runtime) as root, discovery.directory(root.path / 'programs', 0o700, create=True) as programs:
        with _staging(programs):
            prepared = real / STAGE / 'bundle'
            (prepared / 'bin').mkdir(mode=0o700, parents=True)
            prepared.chmod(0o700)
            release = os.open(source, flags)
            try:
                if os.listdir(release) != ['bin']:
                    raise ValueError('the source holds more than its bin directory')
                folder = os.open('bin', flags, dir_fd=release)
                try:
                    if sorted(os.listdir(folder)) != sorted(COMPANIONS):
                        raise ValueError('the source bin directory is not exactly codex and its companion')
                    for name in COMPANIONS:
                        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                        with os.fdopen(fd, 'rb') as stream:
                            before = os.fstat(fd)
                            if not stat.S_ISREG(before.st_mode) or not before.st_mode & 0o100:
                                raise ValueError('a source executable is not a regular executable file')
                            _space(programs.path, before.st_size)
                            with (prepared / 'bin' / name).open('xb') as output:
                                shutil.copyfileobj(stream, output, 1024 ** 2)
                                output.flush()
                                _sync(output.fileno())
                                os.fchmod(output.fileno(), 0o500)
                            after = os.stat(name, dir_fd=folder, follow_symlinks=False)
                            if not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns:
                                raise ValueError('a source executable changed while it was copied')
                finally:
                    os.close(folder)
            finally:
                os.close(release)
            digest = program_bundle.bundle_digest(prepared, ENTRY)
            pin = _publish(programs, real, version, target, digest)
    return {'path': f'runtime/programs/{pin.program_path}', 'sha256': digest, 'version': version,
            'target': target}


# ---- one day's batch -------------------------------------------------------------------------------------------


@dataclass
class State:
    used_date: str | None = None
    failures: int = 0
    result: str = ''
    error: str | None = None
    version: str | None = None
    candidate: dict | None = None
    qualification: str | None = None
    detail: str | None = None  # a held look's verifier tail: bounded, sanitized, and kept only while it is held

    def __post_init__(self):
        if (type(self.failures) is not int or not 0 <= self.failures <= 6
                or self.used_date is not None and discovery.used_day(self.used_date) is None
                or self.result not in ('', 'deferred', 'attempting', 'held', 'at-active', 'publisher-rollback',
                                       'staged', 'duplicate', 'unchanged')
                or self.error not in (None, *Reason)
                or self.version is not None and (not isinstance(self.version, str) or not VERSION.fullmatch(self.version))
                or self.qualification not in (None, 'deferred', 'passed', 'held', 'busy', 'unresolved')
                or self.candidate is not None and not isinstance(self.candidate, dict)
                or self.detail is not None and not _sanitized(self.detail)):
            raise ValueError('invalid release state')


def _sanitized(text) -> bool:
    return (isinstance(text, str) and 0 < len(text) <= signature.DETAIL_CHARACTERS
            and all(c.isascii() and c.isprintable() for c in text))


@contextmanager
def _state_folder(root: discovery.Directory, *, create: bool = False):
    with _directory(root.path / 'program-releases', 0o700, create=create) as parent:
        with _directory(parent.path / SOURCE, 0o700, create=create) as folder:
            yield folder


def _read_state(folder: discovery.Directory) -> State:
    try:
        fd = discovery.owned_file(folder.path / 'state.json', os.O_RDONLY)
    except FileNotFoundError:
        return State()
    except discovery.UnownedFile:
        raise Held(Reason.STORAGE) from None
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(discovery.METADATA_BYTES + 1)
    try:
        if len(raw) > discovery.METADATA_BYTES:
            raise ValueError('oversized')
        return State(**json.loads(raw, object_pairs_hook=_unique))
    except (ValueError, TypeError, RecursionError):
        raise Held(Reason.STORAGE) from None


def _write(folder: discovery.Directory, state: State) -> None:
    if state.result != 'held':
        state = replace(state, detail=None)  # a verifier's words belong to the hold that kept them
    discovery.write_record(folder.path, 'state.json', asdict(state))
    _sync(folder.fd)


def receipt(candidate: Candidate, signed: signature.Signed, pin: ProgramPin, verifier) -> dict:
    """Archive, signature and installed tree, each by its own digest."""
    return {
        'version': candidate.version, 'target': candidate.target, 'tag': signature.tag(candidate.version),
        'path': f'runtime/programs/{pin.program_path}', 'bundle_digest': pin.sha256,
        'archive': candidate.archive, 'archive_url': candidate.archive_url,
        'archive_sha256': candidate.archive_sha256, 'archive_size': candidate.archive_size,
        'bundle_url': candidate.bundle_url, 'release_identity': candidate.identity(),
        'signing_identity': signed.identity, 'signing_issuer': signed.issuer,
        'certificate_sha256': signed.certificate_sha256, 'log_index': signed.log_index,
        'log_integrated_time': signed.integrated_time, 'log_id': signed.log_id,
        'verifier_version': signature.VERIFIER_VERSION, 'verifier_sha256': verifier.cosign_sha256,
        'trusted_root_sha256': verifier.trusted_root_sha256,
    }


def staged(runtime: Path, row: dict | None) -> ProgramPin:
    """The verified bundle a saved receipt names, verified whole again."""
    path = row.get('path') if isinstance(row, dict) else None
    parts = path.split('/') if isinstance(path, str) else []
    found = RELEASE_DIRECTORY.fullmatch(parts[2]) if len(parts) == 5 else None
    if (found is None or path != f'runtime/programs/{found[0]}/{ENTRY}' or found[1] != row.get('version')
            or found[2] != row.get('target') or found[3] != row.get('bundle_digest')):
        raise Held(Reason.EXISTING)
    bundle = runtime / 'programs' / found[0]
    pin = ProgramPin(PROGRAM, bundle / ENTRY, found[3], bundle)
    try:
        pin.verified()
    except ProgramPinError:
        raise Held(Reason.EXISTING) from None
    return pin


def _download(fetch: Fetch, folder: signature.Scratch, candidate: Candidate, verifier, run) -> tuple[Path, signature.Signed]:
    scratch = folder.owned  # every write here goes through the folder held open
    bundle_path, archive_path = scratch / 'archive.sigstore', scratch / 'archive.tar.zst'
    with os.fdopen(os.open(bundle_path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'w+b') as out:
        fetch.get(candidate.bundle_url, out, signature.BUNDLE_BYTES, expected=candidate.bundle_size)
        out.seek(0)
        bundle = out.read()
    _space(scratch, candidate.archive_size)
    with os.fdopen(os.open(archive_path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'w+b') as out:
        response = fetch.get(candidate.archive_url, out, candidate.archive_size, expected=candidate.archive_size)
        out.flush()
        out.seek(0)
        if (response.sha256 != candidate.archive_sha256
                or hashlib.file_digest(out, 'sha256').hexdigest() != candidate.archive_sha256):
            raise Held(Reason.DIGEST)  # integrity: the bytes are the ones listed; the signature says whose they are
        os.fchmod(out.fileno(), 0o400)
    try:
        signed = signature.statement(bundle, candidate.archive_sha256, candidate.version)
        signature.verify(verifier, folder, bundle_path.name, archive_path.name, candidate.version, signed, run=run)
    except signature.Unowned:
        raise Held(Reason.STORAGE) from None
    except signature.Refused as refusal:
        reason = Reason.VERIFIER if 'verifier' in str(refusal) or 'trust root' in str(refusal) else Reason.SIGNATURE
        raise Held(reason, refusal.detail) from None
    return archive_path, signed


def _discover(ship, folder: discovery.Directory, programs: discovery.Directory, state: State, *, fetcher, run):
    active, target = active_version(ship.program_pins.get(PROGRAM)), _target()
    if verifier_of(ship) is None:
        raise Held(Reason.VERIFIER)  # before any request: nothing is fetched that could not be verified
    with _staging(programs) as stage, _directory(stage.path / 'fetch', 0o700, create=True) as scratch:
        fetch = fetcher(folder.path, scratch)
        try:
            _, raw = fetch.metadata(LATEST, limit=RELEASE_BYTES, missing=transport.Reason.HTTP)
            candidate = release_candidate(raw, target)
            if candidate.version == active:
                return replace(state, version=candidate.version, result='at-active', error=None, failures=0), None
            if _version_parts(candidate.version) < _version_parts(active):
                return replace(state, version=candidate.version, result='publisher-rollback', error=None,
                               failures=0), None
            previous = state.candidate
            if isinstance(previous, dict) and previous.get('release_identity') == candidate.identity():
                with suppress(Held):
                    return replace(state, version=candidate.version, result='unchanged', error=None,
                                   failures=0), staged(ship.runtime, previous)
            row, pin, result = _install(ship, fetch, scratch, programs, candidate, run)
        except transport.Held as error:
            raise _translate(error) from None
        return replace(state, version=candidate.version, result=result, error=None, failures=0, candidate=row), pin


def _install(ship, fetch, scratch, programs, candidate: Candidate, run) -> tuple[dict, ProgramPin, str]:
    """Download, verify, unpack and publish one exact candidate; the one path for every entry that installs.

    ``scratch`` is the staging folder's held ``fetch`` directory; the verifier, another process, is given its
    ordinary path under runtime/programs, which it proves is that same folder before each start.
    """
    real = ship.runtime / 'programs'
    folder = signature.Scratch(scratch.fd, real / STAGE / 'fetch')
    archive, signed = _download(fetch, folder, candidate, verifier_of(ship), run)
    prepared = real / STAGE / 'bundle'
    prepared.mkdir(mode=0o700)
    with open(archive, 'rb') as stream:
        digest = unpack(stream, prepared, candidate)
    existing = real / bundle_name(candidate.version, candidate.target, digest)
    result = 'duplicate' if os.path.lexists(existing) else 'staged'
    pin = _publish(programs, real, candidate.version, candidate.target, digest)
    return receipt(candidate, signed, pin, verifier_of(ship)), pin, result


def verifier_of(ship):
    return getattr(ship, 'release_verifier', None)


def release(row: dict, contract: str):
    from .. import release_qualification

    return release_qualification.Release(PROGRAM, PUBLISHER, row['version'], row['target'],
                                         row['release_identity'], row['bundle_digest'], contract, ROUTE)


def _qualify(ship, row: dict, pin: ProgramPin, day: str) -> str:
    """The one qualification attempt of this day's batch, for the exact candidate the batch verified."""
    from .. import release_qualification
    from . import codex_cases

    return release_qualification.qualify_fixed(
        ship, ship.runtime / 'release-qualifications', release(row, codex_cases.contract()), 'codex-release',
        claimed_day=day, discovered=pin)


def poll(ship, *, clock=None, fetcher=Fetch, run=None, qualify=_qualify) -> datetime:
    """Run at most one due batch under the source lock. Return the next UTC wake time."""
    import subprocess

    clock = clock or (lambda: datetime.now(UTC))
    run = run or subprocess.run
    with _directory(ship.runtime) as root, _state_folder(root, create=True) as folder:
        with discovery.poll_lock(folder.path / 'poll.lock') as held:
            return _poll(ship, root, folder, clock, fetcher, run, qualify) if held else clock() + RETRY


def _poll(ship, root, folder, clock, fetcher, run, qualify) -> datetime:
    state = _read_state(folder)
    if state.result == 'attempting':
        # The batch that claimed this day stopped. Its day stays used: a restart never claims it twice.
        with suppress(FileNotFoundError), _directory(root.path / 'programs', 0o700) as programs:
            _clean_stage(programs)
        state = replace(state, result='held', error=Reason.INTERRUPTED.value, detail=None)
        _write(folder, state)
    now = clock()
    claimed = discovery.claim_day(state, now, lambda value: _write(folder, value))
    if claimed is None:
        return discovery.next_window(now, discovery.used_day(state.used_date))
    try:
        with _directory(root.path / 'programs', 0o700, create=True) as programs:
            current = clock()
            if current.date() != now.date() or current < discovery.window(now.date()):
                raise Held(Reason.INTERRUPTED)
            found, pin = _discover(ship, folder, programs, claimed, fetcher=fetcher, run=run)
    except Held as error:
        _write(folder, replace(claimed, result='held', error=error.reason.value, detail=error.detail))
    except (OSError, ValueError, KeyError, TypeError, ProgramPinError):
        _write(folder, replace(claimed, result='held', error=Reason.STORAGE.value, detail=None))
    else:
        found = replace(found, used_date=claimed.used_date, qualification=None)
        _write(folder, replace(found, result='attempting'))  # the qualification still belongs to this batch
        outcome = None
        if pin is not None and _manual_second(found.candidate, pin):
            # A new code contract must not turn this reviewed hold into another automatic check.
            outcome = 'held'
        elif pin is not None:
            try:
                outcome = qualify(ship, found.candidate, pin, claimed.used_date)
            except Exception:
                outcome = 'held'
            outcome = outcome if outcome in ('deferred', 'passed', 'held', 'busy', 'unresolved') else 'held'
        _write(folder, replace(found, qualification=outcome))
    return discovery.window(now.date() + DAY)


# ---- one reviewed, one-use operator qualification ---------------------------------------------------------------

@dataclass(frozen=True)
class DailySecond:
    """A second check of one scheduled hold. Only triples authorize an initial download."""
    tag: str
    target: str
    archive_sha256: str
    bundle_digest: str
    reason: str


# The initial authorization for rust-v0.177.1 was spent and removed.
QUIET_RELEASE = DailySecond('rust-v0.178.0', 'x86_64-unknown-linux-musl',
                            '3da0545a06abce845d6d4fa13d1ef39e305abf243d0906f046b37771980c70e8',
                            '327657f575331de9a92ec1e01741b1a7f8a5a1ff63cb962abea917a932c1cd58',
                            'delivery-unconfirmed')
AUTHORIZED: tuple[tuple[str, str, str] | DailySecond, ...] = (
    QUIET_RELEASE,
    ('rust-v0.180.0', 'x86_64-unknown-linux-musl', 'dcc97abc0a36f577c9705f9906e3fdfb041561389dacf1e1ed18e3f09f0128a1'),
)
AUTHORIZATIONS = 'authorized'
REVIEWED_RETRY = ('rust-v0.177.1', 'x86_64-unknown-linux-musl')
RETRY_CUTOFF = datetime(2026, 12, 12, 15, tzinfo=UTC)
RETRY_REVIEWS = 'retry-reviews'
RETRY_AUTHORIZATIONS = 'authorized-retries'


def daily_second(tag, archive_sha256, review):
    """Dispatch only this host's scheduled exception, named by a full captain message id."""
    from .. import post

    if not isinstance(review, str) or not review.startswith(('ord-', 'ans-')) or not post.id_sender(review):
        return None
    for row in AUTHORIZED:
        if isinstance(row, DailySecond) and (tag, archive_sha256) == (row.tag, row.archive_sha256):
            try:
                return row if _target() == row.target else None
            except Held:
                return None
    return None


def _manual_second(candidate, pin):
    return any(isinstance(row, DailySecond)
               and (candidate.get('tag'), candidate.get('target'), candidate.get('archive_sha256'), pin.sha256)
               == (row.tag, row.target, row.archive_sha256, row.bundle_digest) for row in AUTHORIZED)


class Refused(Exception):
    """The operator entry did nothing that needs undoing: not authorized, already spent, or busy."""


def _authorization_name(tag: str, target: str) -> str:
    return f'{tag}-{target}.json'


def _record(folder: discovery.Directory, name: str, fields: dict) -> None:
    """Publish one owned JSON record whole: the file and its folder synchronized before the rename is relied on."""
    temporary = folder.path / f'.{name.removesuffix(".json")}.tmp'
    temporary.unlink(missing_ok=True)
    fd = discovery.owned_file(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with os.fdopen(fd, 'w', encoding='ascii') as stream:
        json.dump(fields, stream, allow_nan=False, sort_keys=True)
        stream.write('\n')
        stream.flush()
        _sync(stream.fileno())
    temporary.replace(folder.path / name)
    _sync(folder.fd)


def _private_record(folder: discovery.Directory, name: str) -> tuple[dict, str] | None:
    try:
        fd = discovery.owned_file(folder.path / name, os.O_RDONLY)
    except FileNotFoundError:
        return None
    except discovery.UnownedFile:
        raise Held(Reason.STORAGE) from None
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(discovery.METADATA_BYTES + 1)
    try:
        if len(raw) > discovery.METADATA_BYTES:
            raise ValueError('oversized')
        row = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(row, dict):
            raise ValueError('not a release record')
        return row, hashlib.sha256(raw).hexdigest()
    except (ValueError, RecursionError):
        raise Held(Reason.STORAGE) from None


def _read_record(folder: discovery.Directory, name: str) -> dict | None:
    found = _private_record(folder, name)
    if found is None:
        return None
    row, _ = found
    if row.get('state') not in ('verified', 'consumed'):
        raise Held(Reason.STORAGE)
    return row


def authorized_candidates(runtime: Path) -> list[dict]:
    """The verified candidate rows of authorizations, for the fixed qualification's identity check."""
    try:
        with _directory(runtime) as root, _state_folder(root) as folder, \
                _directory(folder.path / AUTHORIZATIONS, 0o700) as records:
            names = sorted(name for name in os.listdir(records.path) if name.endswith('.json'))
            rows = [_read_record(records, name) for name in names]
    except FileNotFoundError:
        return []
    return [row['candidate'] for row in rows if row is not None and isinstance(row.get('candidate'), dict)]


def qualify_authorized(ship, tag: str, archive_sha256: str, *, fetcher=Fetch, run=None, qualify=None,
                       clock=None) -> dict:
    """Fetch, verify, publish and qualify the one exact authorized release, once.

    The release is read by its tag, never by the latest listing. The authorization is spent inside the
    qualification's own claim, before the native attempt: a stop after that leaves it spent, and a second use is
    refused. A failure before it (fetch, signature, layout, a busy lock or no attempt due) leaves it unspent.
    """
    import subprocess

    run = run or subprocess.run
    clock = clock or (lambda: datetime.now(UTC))
    qualify = qualify or _qualify_once
    if getattr(ship, 'tended_by', None) is not None:
        raise Refused('a tended ship takes no release')
    target = _target()
    if (tag, target, archive_sha256) not in AUTHORIZED:
        raise Refused('no reviewed authorization names this tag, target and archive')
    version = tag.removeprefix('rust-v')
    active = active_version(ship.program_pins.get(PROGRAM))
    if _version_parts(version) <= _version_parts(active):
        raise Refused(f'{version} is not newer than the declared pin {active}')
    if verifier_of(ship) is None:
        raise Held(Reason.VERIFIER)
    name = _authorization_name(tag, target)
    with _directory(ship.runtime) as root, _state_folder(root, create=True) as folder:
        with discovery.poll_lock(folder.path / 'poll.lock') as held:
            if not held:
                raise Refused('the Codex release lock is held')
            with _directory(folder.path / AUTHORIZATIONS, 0o700, create=True) as records:
                previous = _read_record(records, name)
                if previous is not None and previous['state'] == 'consumed':
                    raise Refused(f'this authorization was spent at {previous.get("consumed_at")}'
                                  f' (qualification {previous.get("qualification") or "outcome unknown"})')
                with _directory(root.path / 'programs', 0o700, create=True) as programs:
                    with _staging(programs) as stage, _directory(stage.path / 'fetch', 0o700, create=True) as scratch:
                        fetch = fetcher(folder.path, scratch)
                        try:
                            _, raw = fetch.metadata(f'{API}/tags/{tag}', limit=RELEASE_BYTES,
                                                    missing=transport.Reason.HTTP)
                            candidate = release_candidate(raw, target, version)
                            if candidate.archive_sha256 != archive_sha256:
                                raise Held(Reason.DIGEST)
                            row, pin, _ = _install(ship, fetch, scratch, programs, candidate, run)
                        except transport.Held as error:
                            raise _translate(error) from None
                record = {'tag': tag, 'target': target, 'archive_sha256': archive_sha256, 'state': 'verified',
                          'candidate': row, 'consumed_at': None, 'qualification': None}
                _record(records, name, record)
                day = clock().date().isoformat()

                def consume():
                    nonlocal record
                    record = {**record, 'state': 'consumed', 'consumed_at': clock().isoformat()}
                    _record(records, name, record)

                try:
                    outcome = qualify(ship, row, pin, day, consume)
                except Exception:
                    outcome = 'held'
                outcome = outcome if outcome in ('deferred', 'passed', 'held', 'busy', 'unresolved') else 'held'
                if record['state'] == 'consumed':
                    record = {**record, 'qualification': outcome}
                    _record(records, name, record)
                return {**record, 'outcome': outcome}


def _qualify_once(ship, row: dict, pin: ProgramPin, day: str, consume, *, initial_only=False, reviewed_attempt=None, publish=None) -> str:
    from .. import release_qualification
    from . import codex_cases

    return release_qualification.qualify_fixed(
        ship, ship.runtime / 'release-qualifications', release(row, codex_cases.contract()), 'codex-release',
        claimed_day=day, discovered=pin, consume=consume, initial_only=initial_only,
        reviewed_attempt=reviewed_attempt, publish=publish)


def _retry_name(first_name, ordinal):
    if ordinal == 2:
        return first_name
    return f'{first_name.removesuffix(".json")}-attempt-{ordinal}.json'


def _retry_ordinals(records, first_name):
    """Read the exact, contiguous set of spent ordinals in the already locked release folder."""
    prefix = f'{first_name.removesuffix(".json")}-attempt-'
    found = []
    for name in os.listdir(records.path):
        if name == first_name:
            found.append(2)
        elif name.startswith(prefix) and name.endswith('.json'):
            digits = name[len(prefix):-5]
            if not re.fullmatch(r'[1-9][0-9]*', digits) or int(digits) < 3:
                raise Refused('the reviewed retry chain has a forked ordinal')
            found.append(int(digits))
    found.sort()
    if found != list(range(2, len(found) + 2)):
        raise Refused('the reviewed retry chain skips an ordinal')
    return found


def _held_predecessor(ship, candidate, previous, digest, successor, ordinal, identity):
    from .. import release_qualification as qualification
    from . import codex_cases

    prior_contract = successor['prior_contract']
    prior_state_sha256 = successor['prior_state_sha256']
    if (tuple(previous[key] for key in identity) != tuple(identity.values())
            or previous['candidate'] != candidate or previous['state'] != 'consumed'
            or ordinal >= 2 and (type(previous['attempt']) is not int or previous['attempt'] != ordinal
                                 or previous['contract'] != prior_contract)):
        raise Refused('the predecessor does not prove the exact spent candidate')
    if previous['qualification'] == 'passed':
        raise Refused('a prior attempt already passed qualification')
    if previous['qualification'] != 'held':
        raise Refused('the predecessor has no proved held outcome')
    if successor['prior_authorization_sha256'] != digest or not signature.DIGEST.fullmatch(prior_state_sha256):
        raise Refused('the retry review differs from the predecessor authorization')
    consumed = datetime.fromisoformat(previous['consumed_at'])
    if consumed.tzinfo is None:
        raise ValueError('missing time zone')
    release_before = release(candidate, prior_contract)
    name = 'state.json' if ordinal <= 2 else qualification.reviewed_state_name(ordinal)
    with qualification._campaign(ship.runtime, release_before, qualification._fixed_key(release_before),
                                 fixed=True) as folder:
        state = qualification._read(folder, release_before, codex_cases.CASES, prior_contract, optional=True,
                                    reviewed_sha256=prior_state_sha256, name=name)
    if (state is None or state.result != 'held' or state.failures != 1 or state.teardown_pending
            or state.used_date is None):
        raise Refused('the predecessor fixed state does not prove a hold and completed teardown')
    if ordinal == 1 and (state.reserved != 'launch' or state.reason != 'case outcome unknown' or state.cases
                         or state.used_date != consumed.astimezone(UTC).date().isoformat()):
        raise Refused('the first campaign does not prove its held launch and completed teardown')


def _retry_evidence(ship, folder, records, name, review, tag, target, archive_sha256, contract):
    """Read the approved head and every previous link while the release lock is held."""
    from .. import release_qualification as qualification

    identity = dict(tag=tag, target=target, archive_sha256=archive_sha256)
    try:
        with _directory(folder.path / RETRY_REVIEWS, 0o700) as reviews, \
                _directory(folder.path / AUTHORIZATIONS, 0o700) as originals:
            accepted, review_sha256 = _private_record(reviews, f'{review}.json')
            previous, digest = _private_record(originals, name)
        ordinal = accepted['attempt']
        if type(accepted['format']) is not int or type(ordinal) is not int or ordinal < 2:
            raise Refused('the retry review does not name a valid ordinal')
        ordinals = _retry_ordinals(records, name)
        following = len(ordinals) + 2
        if ordinal < following:
            raise Refused('the reviewed retry authorization is already spent')
        if ordinal > following:
            raise Refused('the retry review skips the next ordinal')
        candidate = previous['candidate']
        binding = dict(format=1, **identity, attempt=ordinal, bundle_digest=candidate['bundle_digest'],
                       prior_authorization_sha256=accepted['prior_authorization_sha256'],
                       prior_state_sha256=accepted['prior_state_sha256'], prior_contract=accepted['prior_contract'],
                       contract=contract)
        if (accepted != binding or ordinal == 2 and binding['prior_contract'] == contract
                or tuple(candidate[key] for key in identity) != tuple(identity.values())
                or candidate['version'] != tag.removeprefix('rust-v')
                or (candidate['signing_identity'], candidate['signing_issuer'])
                != (signature.identity(candidate['version']), signature.ISSUER)):
            raise Refused('the retry review differs from the exact verified candidate or current contract')
        stored, passed = qualification.reviewed_history(ship.runtime, release(candidate, contract), 'codex-release')
        if passed:
            raise Refused('a prior attempt already passed qualification')
        if stored.difference(ordinals):
            raise Refused('the reviewed fixed state is missing its spent authorization')
        for number in ordinals:
            following_record, following_digest = _private_record(records, _retry_name(name, number))
            _held_predecessor(ship, candidate, previous, digest, following_record, number - 1, identity)
            previous, digest = following_record, following_digest
        _held_predecessor(ship, candidate, previous, digest, binding, ordinal - 1, identity)
        return candidate, {**binding, 'review': review, 'review_sha256': review_sha256}
    except qualification.Held as error:
        raise Refused(str(error)) from None
    except (Held, OSError, KeyError, ValueError, TypeError):
        raise Refused('the reviewed predecessor authorization and fixed state are unavailable or invalid') from None


def _scheduled_pair(ship, folder, entry, prior_contract):
    """Join the original daily claim to its one failed fixed campaign, without manufacturing an operator spend."""
    from .. import release_qualification as qualification
    from . import codex_cases

    raw, daily_sha256 = _private_record(folder, 'state.json')
    batch = State(**raw)
    candidate = batch.candidate
    version = entry.tag.removeprefix('rust-v')
    if (batch.result not in ('staged', 'duplicate', 'unchanged') or batch.qualification != 'held'
            or batch.version != version or batch.error is not None or batch.failures != 0 or not batch.used_date
            or candidate['version'] != version or candidate['tag'] != entry.tag or candidate['target'] != entry.target
            or candidate['archive_sha256'] != entry.archive_sha256 or candidate['bundle_digest'] != entry.bundle_digest
            or candidate['signing_identity'] != signature.identity(version) or candidate['signing_issuer'] != signature.ISSUER):
        raise Refused('the scheduled batch does not prove the reviewed candidate and hold')

    prior = release(candidate, prior_contract)
    key = qualification._fixed_key(prior)
    with qualification._campaign(ship.runtime, prior, key, fixed=True) as first:
        fields, state_sha256 = _private_record(first, 'state.json')
        state = qualification._checked_state(qualification.State(**fields), prior, codex_cases.CASES,
                                             prior_contract, None)
        if (state.result != 'held' or state.failures != 1 or state.used_date != batch.used_date
                or state.reserved != 'launch' or state.reason != 'case outcome unknown'
                or fields['cases'] != {} or fields['teardown_pending'] is not False):
            raise Refused('the scheduled campaign does not prove one held launch and completed teardown')
        failure, digest = _private_record(first, 'first-failure.json')
        if (type(failure['format']) is not int or failure['format'] != 1
                or failure['case'] != 'launch' or failure['phase'] != 'delivery' or failure['reason'] != entry.reason):
            raise Refused('the first failure differs from the reviewed delivery failure')

    return batch, daily_sha256, state_sha256, digest


def _exclusive_campaigns(folder, entry, batch, contracts):
    """Account for every other state for this artifact, even if a spend was lost."""
    from .. import release_qualification as qualification

    expected = {qualification.FIXED_PREFIX + qualification._fixed_key(release(batch.candidate, contract))
                for contract in contracts}
    for path in os.listdir(folder.path):
        if not path.startswith(qualification.FIXED_PREFIX):
            continue
        with _directory(folder.path / path, 0o700) as campaign:
            names = qualification._reviewed_states(campaign)
            if path not in expected:
                names.append('state.json')
            for filename in names:
                other = qualification._load_state(campaign, filename)
                if other is not None and other.release['bundle_digest'] == entry.bundle_digest:
                    raise Refused('another fixed attempt already exists for this bundle')


def _scheduled_hold(ship, folder, entry, prior_contract):
    pair = _scheduled_pair(ship, folder, entry, prior_contract)
    _exclusive_campaigns(folder, entry, pair[0], (prior_contract,))
    return pair


SECOND_APPROVAL = (
    'Approve Codex attempt 2 {tag} {target} archive={archive_sha256} bundle={bundle_digest} '
    'daily={daily_sha256} prior={prior_contract} fixed={prior_state_sha256} failure={failure_sha256} '
    'reason={reason} installed={installed} contract={contract}'
)


def _officer(ship):
    from .. import retry_caller

    try:
        caller = retry_caller.admit(ship)
    except ShipError:
        caller = None
    if not caller or not caller.seat:
        raise Refused("the scheduled retry requires the first officer's own session")
    return caller


def _installed(ship):
    from .. import copy_state, install

    selected = copy_state.select(ship.folder)
    if (selected.checkout or selected.qd is None or selected.warning is not None or selected.fact is None
            or not install.running_from(selected.qd.parent) or not re.fullmatch('[0-9a-f]{40}', selected.fact['commit'])):
        raise Refused("the scheduled retry requires the ship's installed copy")
    return selected.fact['commit']


def _second_review(ship, review, officer):
    from .. import fleet_post, forward_post, post

    # A presentation can retain an earlier reading or project a forwarded destination.
    with post.suspend_reading():
        message = post.Store(ship.runtime).get(review)
        if (message.id != review or message.kind not in ('answer', 'order')
                or not review.startswith(message.kind[:3] + '-') or post.id_sender(review) != message.sender
                or message.to != officer or getattr(ship.seats.get(message.sender), 'role', None) != 'captain'
                or fleet_post.provenance(ship.runtime, review) is not None
                or forward_post.recorded(ship.runtime, review) is not None):
            raise Refused('the captain must approve the second check for this first officer')
    return message


THIRD_APPROVAL = (
    'Approve Codex attempt 3 {tag} {target} archive={archive_sha256} bundle={bundle_digest} '
    'daily={daily_sha256} first={prior_contract} fixed={prior_state_sha256} failure={failure_sha256} '
    'reason={reason} spent={second_spend_sha256} review={second_review} proof={second_review_sha256} '
    'second={second_contract} held={second_state_sha256} diagnostic={second_failure_sha256} '
    'quiet=tools-unknown/skipped-version mend={mend} installed={installed} contract={contract}'
)


def _quiet_failure(row, version):
    """The reserved quiet case stopped at the version gate after all six successful probes."""
    detail = row['detail']
    record = detail['record']
    gate = detail['version']
    probes = ('launch', 'door', 'paste', 'report', 'file', 'record')
    return (type(row['format']) is int and row['format'] == 1 and row['case'] == 'quiet'
            and row['phase'] == 'fixed-case' and row['reason'] == 'case-unproved'
            and [probe['name'] for probe in row['probes']] == list(probes)
            and all(probe['passed'] is True for probe in row['probes'])
            and detail['verdict']['state'] is True and detail['verdict']['hold'] == 'tools-unknown'
            and record['turn_open'] is False and type(record['queued']) is int and record['queued'] == 0
            and record['queue_error'] is False and record['pending'] == 'unknown'
            and detail['record_hold'] == 'tools-unknown' and detail['left'] is None
            and detail['first_failed'] == 'hold:tools-unknown' and detail['screen_path'] == 'skipped:version'
            and gate['launched'] == version and gate['gate'] == 'reached'
            and gate['measured'] is False and gate['rest'] is False)


def _quiet_hold(ship, batch, contract, consumed):
    from .. import release_qualification as qualification
    from . import codex_cases

    expected = release(batch.candidate, contract)
    key = qualification._fixed_key(expected)
    with qualification._campaign(ship.runtime, expected, key, fixed=True) as campaign:
        fields, digest = _private_record(campaign, 'state.json')
        state = qualification._checked_state(qualification.State(**fields), expected, codex_cases.CASES, contract, None)
        cases = {case: qualification._evidence(json.dumps(
            {'case': case, 'observation': 'ordinary-subscription-task'}, sort_keys=True).encode())
                 for case in ('launch', 'startup-record', 'screen')}
        if (state.result != 'held' or state.failures != 1 or fields['teardown_pending'] is not False
                or state.used_date != consumed.astimezone(UTC).date().isoformat() or state.used_date < batch.used_date
                or state.reserved != 'quiet' or state.reason != 'case outcome unknown'
                or state.cases != cases or any(type(item['bytes']) is not int for item in state.cases.values())):
            raise Refused('the second campaign did not hold at quiet after the three proved cases')
        failure, failed = _private_record(campaign, 'first-failure.json')
        if not _quiet_failure(failure, batch.version):
            raise Refused('the second campaign lacks the measured quiet hold')
    return digest, failed


def _still_latest(ship, batch):
    """Re-read the declaration and staged versions under the batch lock. No new publisher look."""
    from .. import ship as shipmod

    current = shipmod.load(ship.folder)
    version = _version_parts(batch.version)
    if (current.program_pins.get(PROGRAM) != ship.program_pins.get(PROGRAM)
            or _version_parts(active_version(current.program_pins.get(PROGRAM))) >= version
            or PROGRAM not in current.release_sources or current.tended_by is not None):
        raise Refused('the declaration changed or no longer names an older pin')
    candidate = current.program_candidates.get(PROGRAM)
    if candidate and _version_parts(active_version(candidate)) > version:
        raise Refused('a newer candidate is declared')
    with _directory(ship.runtime / 'programs', 0o700) as programs:
        for name in os.listdir(programs.path):
            match = RELEASE_DIRECTORY.fullmatch(name)
            if match and _version_parts(match[1]) > version:
                raise Refused('a newer Codex artifact is already staged')


def _contains_mend(ship, previous, mend, installed):
    """Require a new mend after the consumed attempt, present in the running copy."""
    import subprocess
    from .. import install

    if previous == mend or not all(re.fullmatch('[0-9a-f]{40}', s) for s in (previous, mend, installed)):
        return False
    repo = install.source_repo(ship)
    for before, after in ((previous, mend), (mend, installed)):
        try:
            done = subprocess.run(['git', '--no-replace-objects', '-C', str(repo), 'merge-base',
                                   '--is-ancestor', before, after], timeout=15, capture_output=True,
                                  env={'PATH': os.defpath, 'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': ''})
        except subprocess.TimeoutExpired:
            return False
        if done.returncode:
            return False
    return True


def _third_binding(ship, folder, records, name, entry, contract, caller, message):
    from . import codex

    body = message.body.removesuffix('\n')
    match = re.search(r' mend=([0-9a-f]{40}) ', body)
    version = entry.tag.removeprefix('rust-v')
    if (entry != QUIET_RELEASE or not match or version not in codex.COUNTED_VERSIONS
            or version not in codex.CodexHarness.background_rest_versions):
        raise Refused('the reviewed second attempt is already spent')
    spent, spend_sha = _private_record(records, name)
    first, second = spent['prior_contract'], spent['contract']
    if len({first, second, contract}) != 3:
        raise Refused('the three scheduled checks require distinct contracts')
    batch, daily, fixed, failure = _scheduled_pair(ship, folder, entry, first)
    _still_latest(ship, batch)
    original = _second_review(ship, spent['review'], caller.seat)
    consumed = datetime.fromisoformat(spent['consumed_at'])
    old = dict(format=2, attempt=2, **asdict(entry), daily_sha256=daily, prior_contract=first,
               prior_state_sha256=fixed, failure_sha256=failure, installed=spent['installed'], contract=second)
    original_sha = hashlib.sha256(original.to_json().encode()).hexdigest()
    expected = dict(**old, review=original.id, reviewer=original.sender, reviewed_at=original.at.isoformat(),
                    review_sha256=original_sha, caller=spent['caller'], used_date=batch.used_date,
                    candidate=batch.candidate, state='consumed', consumed_at=spent['consumed_at'], qualification='held')
    if (type(spent['format']) is not int or type(spent['attempt']) is not int or spent != expected
            or spent['caller']['seat'] != caller.seat or set(spent['caller']) != {'seat', 'how'}
            or spent['caller']['how'] not in ('QD_SEAT and its session', 'its session, with QD_SEAT unset')
            or original.body.removesuffix('\n') != SECOND_APPROVAL.format(**old)
            or original.id == message.id or consumed.utcoffset() is None
            or not consumed - timedelta(hours=24) <= original.at <= consumed < message.at):
        raise Refused('the second spend differs from the original reviewed hold')
    held, diagnostic = _quiet_hold(ship, batch, second, consumed)
    _exclusive_campaigns(folder, entry, batch, (first, second))
    installed = _installed(ship)
    binding = dict(format=3, attempt=3, **asdict(entry), daily_sha256=daily, prior_contract=first,
                   prior_state_sha256=fixed, failure_sha256=failure, second_spend_sha256=spend_sha,
                   second_review=original.id, second_review_sha256=original_sha, second_contract=second,
                   second_state_sha256=held, second_failure_sha256=diagnostic,
                   mend=match[1], installed=installed, contract=contract)
    if body != THIRD_APPROVAL.format(**binding) or not _contains_mend(ship, spent['installed'], match[1], installed):
        raise Refused('the third review or installed mend differs from the measured hold')
    return batch, binding


def _scheduled_evidence(ship, folder, records, name, review, entry, contract, caller):
    from .. import release_qualification as qualification

    try:
        ordinals = _retry_ordinals(records, name)
        if ordinals and (ordinals != [2] or entry != QUIET_RELEASE):
            raise Refused('the reviewed second attempt is already spent')
        with suppress(FileNotFoundError), _directory(folder.path / AUTHORIZATIONS, 0o700) as originals:
            if _private_record(originals, name) is not None:
                raise Refused('an operator authorization conflicts with the scheduled attempt')
        message = _second_review(ship, review, caller.seat)
        body = message.body.removesuffix('\n')
        if ordinals:
            batch, binding = _third_binding(ship, folder, records, name, entry, contract, caller, message)
        else:
            match = re.search(r' prior=([0-9a-f]{64}) ', body)
            if not match or match[1] == contract:
                raise Refused('the scheduled retry needs a separate reviewed contract')
            prior = match[1]
            batch, daily_digest, state_digest, failure_digest = _scheduled_hold(ship, folder, entry, prior)
            binding = dict(format=2, attempt=2, **asdict(entry), daily_sha256=daily_digest,
                           prior_contract=prior, prior_state_sha256=state_digest, failure_sha256=failure_digest,
                           installed=_installed(ship), contract=contract)
            if body != SECOND_APPROVAL.format(**binding):
                raise Refused('the review differs from the scheduled attempt or current contract')
        if message.at.utcoffset() is None:
            raise Refused('the review needs an unambiguous time')
        return batch.candidate, {**binding, 'review': review, 'reviewer': message.sender,
                                 'reviewed_at': message.at.isoformat(),
                                 'review_sha256': hashlib.sha256(message.to_json().encode()).hexdigest(),
                                 'caller': asdict(caller), 'used_date': batch.used_date}
    except (qualification.Held, Held, ShipError, OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
        raise Refused('the scheduled check or its review is unavailable or invalid') from None


def _retry_time(clock):
    now = clock().astimezone(UTC)
    if now >= RETRY_CUTOFF:
        raise Refused('the reviewed retry authorization window has ended')
    return now


def qualify_reviewed_retry(ship, tag: str, archive_sha256: str, review: str, *, clock=None) -> dict:
    """Spend the next reviewed authorization before its independent native claim."""
    from .. import release_qualification as qualification
    from . import codex_cases

    clock = clock or (lambda: datetime.now(UTC))
    second = daily_second(tag, archive_sha256, review)
    if second is None:
        _retry_time(clock)
    officer = _officer(ship) if second else None
    if getattr(ship, 'tended_by', None) is not None:
        raise Refused('a tended ship takes no release')
    target = _target()
    if second is not None:
        if target != second.target:
            raise Refused('the scheduled retry names a different target')
    elif (tag, target) != REVIEWED_RETRY or (tag, target, archive_sha256) not in AUTHORIZED:
        raise Refused('no reviewed retry names this tag, target and archive')
    if not isinstance(review, str) or not qualification.LABEL.fullmatch(review):
        raise Refused('the retry review name is invalid')
    active = active_version(ship.program_pins.get(PROGRAM))
    if _version_parts(tag.removeprefix('rust-v')) <= _version_parts(active):
        raise Refused('the reviewed release is not newer than the declared pin')
    name = _authorization_name(tag, target)
    with _directory(ship.runtime) as root, _state_folder(root) as folder:
        with discovery.poll_lock(folder.path / 'poll.lock') as held:
            if not held:
                raise Refused('the Codex release lock is held')
            with _directory(folder.path / RETRY_AUTHORIZATIONS, 0o700, create=True) as records:
                contract = codex_cases.contract()

                def evidence(caller):
                    if second is None:
                        return _retry_evidence(ship, folder, records, name, review, tag, target, archive_sha256, contract)
                    if second != daily_second(tag, archive_sha256, review) or codex_cases.contract() != contract:
                        raise Refused('the scheduled retry authorization or contract changed')
                    return _scheduled_evidence(ship, folder, records, name, review, second, contract, caller)

                candidate, binding = evidence(officer)
                pin = staged(ship.runtime, candidate)
                ordinal = binding['attempt']
                spend_name = _retry_name(name, ordinal)
                record = {**binding, 'candidate': candidate, 'state': 'verified', 'consumed_at': None,
                          'qualification': None}

                def attempt_time():
                    if second is None:
                        return _retry_time(clock)
                    now = clock().astimezone(UTC)
                    if not now - timedelta(hours=24) <= datetime.fromisoformat(binding['reviewed_at']) <= now:
                        raise Refused('the review must be from the last 24 hours')
                    return now

                day = attempt_time().date().isoformat()

                def consume():
                    nonlocal record
                    if second is None and evidence(None) != (candidate, binding):
                        raise Refused('the reviewed retry evidence changed before the claim')
                    if staged(ship.runtime, candidate) != pin:
                        raise Refused('the verified retry artifact changed before the claim')
                    if second and evidence(_officer(ship)) != (candidate, binding):
                        raise Refused('the scheduled retry evidence changed before the claim')
                    when = attempt_time()
                    if second and ordinal == 3 and day != when.date().isoformat():
                        raise Refused('the third claim crossed a date boundary')
                    spent = {**record, 'state': 'consumed', 'consumed_at': when.isoformat()}
                    _record(records, spend_name, spent)
                    _sync(folder.fd)  # the new authorization directory must survive with the spent record
                    record = spent

                def publish(campaign, state_name, state):
                    _record(campaign, state_name, state)
                    _sync(folder.fd)  # a proved terminal state survives its campaign directory's creation

                options = dict(reviewed_attempt=ordinal, publish=publish) if ordinal >= 3 else {}
                try:
                    outcome = _qualify_once(ship, candidate, pin, day, consume, initial_only=True, **options)
                except qualification.Held as error:
                    if record['state'] != 'consumed':
                        raise Refused(str(error)) from None
                    outcome = 'held'
                if record['state'] == 'consumed':
                    record = {**record, 'qualification': outcome}
                    _record(records, spend_name, record)
                return {**record, 'outcome': outcome}


def saved_candidate(runtime: Path) -> tuple[dict, ProgramPin] | None:
    """The last verified candidate and its bundle, verified whole, for an explicitly chosen throwaway launch."""
    try:
        with _directory(runtime) as root, _state_folder(root) as folder:
            state = _read_state(folder)
    except FileNotFoundError:
        return None
    if state.candidate is None:
        return None
    return state.candidate, staged(runtime, state.candidate)


def status(ship) -> tuple[list[str], list[str]]:
    """Holds and notices from one read of the saved batch."""
    if SOURCE not in getattr(ship, 'release_sources', ()):
        return [], []
    if getattr(ship, 'tended_by', None) is not None:
        return [f'{SOURCE} release look held (this ship is tended)'], []
    try:
        with _directory(ship.runtime) as root, _state_folder(root) as folder:
            state = _read_state(folder)
    except FileNotFoundError:
        return [], []
    except (Held, OSError):
        return [f'{SOURCE} release look held (its saved state could not be read)'], []
    now = datetime.now(UTC)
    used = discovery.used_day(state.used_date)
    reasons = [state.error] if state.result == 'held' and state.error else []
    if used is not None and now.date() - used > 2 * DAY:
        reasons.append('no look recorded for two days')
    if state.qualification in ('held', 'unresolved'):
        reasons.append(f'qualification {state.qualification}')
    if reasons:
        return [f'{SOURCE} release look held ({", ".join(reasons)})'], []
    if state.candidate and state.qualification == 'passed':
        return [], [f'{DISPLAY_NAME} {state.candidate.get("version")} qualified for an explicitly chosen throwaway launch']
    if state.result == 'publisher-rollback' and state.version:
        return [], [f'{SOURCE} publisher rollback: latest {state.version}']
    return [], []


class Schedule(discovery.Schedule):
    """One background batch at a time for an opted-in, untended ship; the service pass itself does no I/O here."""

    def __init__(self, poll=poll, now=lambda: datetime.now(UTC)):
        super().__init__(SOURCE, poll, now, (Held, OSError, ValueError, TypeError))

    def arguments(self, ship):
        return (ship,)
