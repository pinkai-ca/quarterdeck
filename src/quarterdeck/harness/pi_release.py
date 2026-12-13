"""Disabled offline check of one standalone pi archive.

Both publisher digests must match the compressed bytes before a member is read.
Bundle and executable identities are then derived from that same archive, in
memory, hashing each file in chunks. The bundle digest uses the program-bundle
manifest convention. Nothing is written or run. A supplied evidence state is a
label bound to one archive and version. It is not publisher signature
verification. An offline pass does not admit a release. This module does not
discover, fetch, install, launch, or register a pin.
"""

from dataclasses import dataclass, field
import gzip
import hashlib
import io
import json
import os
from pathlib import PurePosixPath
import re
import tarfile


ARCHIVE_NAME = 'pi-linux-x64.tar.gz'
EXECUTABLE_NAME = 'pi/pi'
PACKAGE_NAME = 'pi/package.json'
NPM_NAME = '@earendil-works/pi-coding-agent'
LIMITATION = 'TLS only; cooling and digest recheck not checked here'
# This check never verifies a publisher signature, and passing it never admits a release.
PUBLISHER_SIGNATURE_VERIFIED = False
RELEASE_ADMITTED = False

CONFIRMED_ABSENT = 'confirmed-absent'
UNKNOWN = 'unknown'
UNAVAILABLE = 'unavailable'
VERIFIED = 'verified'
FAILED = 'failed'
MISMATCHED = 'mismatched'
UNCHECKED = 'unchecked'
_HOLDING = frozenset({UNKNOWN, UNAVAILABLE, FAILED, MISMATCHED, UNCHECKED})
_STATES = _HOLDING | {CONFIRMED_ABSENT, VERIFIED}

_VERSION = re.compile(r'(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\Z')
_DIGEST = re.compile(r'[0-9a-f]{64}\Z')
# A component may be `.gitignore`. `.` and `..` stay excluded here and in _inside_pi.
_COMPONENT = r'(?:\.[A-Za-z0-9][A-Za-z0-9._+-]*|[A-Za-z0-9][A-Za-z0-9._+-]*)'
_MEMBER = re.compile(rf'(?:{_COMPONENT}/)*{_COMPONENT}\Z')
# Saved v1.7.0 pi-linux-x64.tar.gz, listed only. The caps are four times those
# measurements. The archive also stays under a 256 MiB ceiling.
MEASURED_ARCHIVE_BYTES = 59_006_255
MEASURED_MEMBER_BYTES = 123_459_760
MEASURED_STREAM_BYTES = 131_235_840
MEASURED_ENTRIES = 234
MEASURED_PACKAGE_BYTES = 3969
_ARCHIVE_CEILING = 256 * 1024 * 1024
_MAX_ARCHIVE = min(4 * MEASURED_ARCHIVE_BYTES, _ARCHIVE_CEILING)
_MAX_MEMBER = 4 * MEASURED_MEMBER_BYTES
_MAX_TOTAL = 4 * MEASURED_STREAM_BYTES
_MAX_ENTRIES = 4 * MEASURED_ENTRIES
_MAX_METADATA = 16 * 1024
_CHUNK = 1024 * 1024
OFFLINE_CHECKED = 'offline-checked'


def publisher_url(version: str) -> str:
    """The publisher's HTTPS release URL for one version of the standalone archive."""
    return f'https://github.com/earendil-works/pi/releases/download/v{version}/{ARCHIVE_NAME}'


def manifest_digest(entry: str, files: dict, directories: set[str]) -> str:
    """The program-bundle digest: entry, then ordered paths, kinds, modes and file hashes.

    ``files`` maps a relative path to ``(mode, sha256_digest)``. Modes are the
    installed modes, 0o400 or 0o500. This reads no directory and writes nothing.
    """
    digest = hashlib.sha256(b'quarterdeck-program-bundle-v1\0' + os.fsencode(entry) + b'\0')

    def walk(prefix: str) -> None:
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


def _unknown() -> 'Evidence':
    return Evidence(UNKNOWN)


@dataclass(frozen=True)
class Evidence:
    """A supplied label. Absence and verified labels must name one archive and version.

    The state is not a publisher signature, and this module does not check one.
    """

    state: str
    version: str | None = None
    archive_sha256: str | None = None


@dataclass(frozen=True)
class Candidate:
    """One archive already in hand, plus labels. Nothing here is fetched or launched."""

    version: str
    archive_name: str
    archive_body: bytes
    digest_url: str
    listed_sha256: str
    npm_name: str
    npm_version: str
    signature: Evidence = field(default_factory=_unknown)
    attestation: Evidence = field(default_factory=_unknown)
    draft: bool = False
    prerelease: bool = False
    bundle_sha256: str | None = None
    executable_sha256: str | None = None
    checksum_sha256: str | None = None
    npm_integrity: str | None = None
    asset_names: tuple[str, ...] = ()
    release_notes: str = ''


@dataclass(frozen=True)
class Receipt:
    """One offline check. ``offline_checked`` is that check's result, never release admission."""

    offline_checked: bool
    reason: str
    version: str | None
    archive_sha256: str | None
    bundle_sha256: str | None
    executable_sha256: str | None
    anchor: str | None
    limitation: str | None
    signature: str | None
    attestation: str | None
    publisher_signature_verified: bool = False
    release_admitted: bool = False


def _hold(reason: str, *, version: str | None = None, archive: str | None = None,
          bundle: str | None = None, executable: str | None = None,
          signature: str | None = None, attestation: str | None = None) -> Receipt:
    return Receipt(False, reason, version, archive, bundle, executable, None, None,
                   signature, attestation, PUBLISHER_SIGNATURE_VERIFIED, RELEASE_ADMITTED)


def _binding(evidence: Evidence, version: str, archive_sha256: str) -> str:
    if evidence.version is None and evidence.archive_sha256 is None:
        return 'missing'
    if evidence.version == version and evidence.archive_sha256 == archive_sha256:
        return 'match'
    return 'mismatch'


def _resolve(evidence: object, version: str, archive_sha256: str) -> str:
    """Classify one label. Missing and unreadable observations do not raise."""
    if type(evidence) is not Evidence or not isinstance(evidence.state, str) or evidence.state not in _STATES:
        return 'unreadable'
    bound = _binding(evidence, version, archive_sha256)
    if evidence.state in (CONFIRMED_ABSENT, VERIFIED):
        if bound == 'missing':
            return 'unreadable'
        if bound != 'match':
            return MISMATCHED
        if evidence.state == VERIFIED:
            return 'supplied-verified'
        return CONFIRMED_ABSENT
    if bound == 'mismatch':
        return MISMATCHED
    return evidence.state


def _trust_reason(signature: str, attestation: str) -> str:
    for kind, state in (('signature', signature), ('attestation', attestation)):
        if state == 'supplied-verified':
            return f'{kind} appeared where it was absent'
        if state == 'unreadable':
            return f'{kind} unreadable'
        if state not in (CONFIRMED_ABSENT,):
            return f'{kind} {state}'
    return 'trust evidence'


class _Oversize(Exception):
    """The decompressed stream passed the cap. Stop before the rest is read."""


class _Bounded:
    """Count decompressed bytes and stop once the cap is passed."""

    def __init__(self, raw, limit: int):
        self.raw = raw
        self.limit = limit
        self.read_bytes = 0

    def read(self, size=-1):
        remaining = self.limit - self.read_bytes
        if remaining < 0:
            raise _Oversize()
        if size is None or size < 0 or size > remaining:
            block = self.raw.read(remaining + 1)
        else:
            block = self.raw.read(size)
        self.read_bytes += len(block)
        if self.read_bytes > self.limit:
            raise _Oversize()
        return block


def _inside_pi(name: str) -> bool:
    if not isinstance(name, str) or not name or name.startswith(('/', '\\')):
        return False
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ('..', '.') for part in path.parts):
        return False
    if name != 'pi' and not name.startswith('pi/'):
        return False
    return _MEMBER.fullmatch(name) is not None


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _hash_blocks(source, size: int, *, keep: bool) -> tuple[bytes, bytes] | None:
    """Hash one member in chunks. Keep the bytes only when the caller asks, for bounded metadata."""
    digest = hashlib.sha256()
    kept = bytearray() if keep else None
    left = size
    while left:
        block = source.read(min(_CHUNK, left))
        if not block:
            return None
        digest.update(block)
        if kept is not None:
            kept.extend(block)
        left -= len(block)
    if source.read(1):
        return None
    return digest.digest(), bytes(kept) if kept is not None else b''


def archive_identities(body: object) -> dict | None:
    """Bundle digest, executable digest, and package name and version from one gzip tar.

    Returns None when the archive or a member cannot be read. Never raises,
    writes, or runs a member.
    """
    try:
        return _identities(body)
    except Exception:
        return None


def _identities(body: object) -> dict | None:
    if not isinstance(body, bytes) or not body or len(body) > _MAX_ARCHIVE:
        return None
    files: dict[str, tuple[int, bytes]] = {}
    directories: set[str] = set()
    seen: set[str] = set()
    executable_sha256 = None
    package_bytes = None
    with gzip.GzipFile(fileobj=io.BytesIO(body)) as compressed, tarfile.open(
            fileobj=_Bounded(compressed, _MAX_TOTAL), mode='r|') as package:
        for count, member in enumerate(package, 1):
            if count > _MAX_ENTRIES:
                return None
            name = member.name[:-1] if member.name.endswith('/') else member.name
            if name in seen or not _inside_pi(name) or type(member.mode) is not int or member.mode & 0o6000:
                return None
            seen.add(name)
            if member.issym() or member.islnk() or member.isfifo() or member.ischr() or member.isblk():
                return None
            if member.isdir():
                directories.add(name)
                continue
            if name in directories or not member.isreg():
                return None
            if type(member.size) is not int or not 0 <= member.size <= _MAX_MEMBER:
                return None
            if name == PACKAGE_NAME and member.size > _MAX_METADATA:
                return None
            source = package.extractfile(member)
            if source is None:
                return None
            hashed = _hash_blocks(source, member.size, keep=name == PACKAGE_NAME)
            if hashed is None:
                return None
            file_digest, raw = hashed
            for parent in PurePosixPath(name).parents:
                folder = parent.as_posix()
                if folder == '.':
                    continue
                if folder in files:
                    return None
                directories.add(folder)
            mode = 0o500 if member.mode & 0o111 else 0o400
            files[name] = (mode, file_digest)
            if name == EXECUTABLE_NAME:
                executable_sha256 = file_digest.hex()
            elif name == PACKAGE_NAME:
                package_bytes = raw
    if (executable_sha256 is None or package_bytes is None or files[EXECUTABLE_NAME][0] != 0o500):
        return None
    described = json.loads(package_bytes.decode('utf-8'))
    if (type(described) is not dict or not isinstance(described.get('name'), str)
            or not isinstance(described.get('version'), str) or not _VERSION.fullmatch(described['version'])):
        return None
    bundle = manifest_digest(EXECUTABLE_NAME, files, directories)
    if bundle == executable_sha256:
        return None
    return {'bundle_sha256': bundle, 'executable_sha256': executable_sha256,
            'npm_name': described['name'], 'version': described['version']}


def verify(candidate: Candidate) -> Receipt:
    """Decide from one offline archive. A passing receipt is not a pin or a launch.

    asset_names, release_notes and npm_integrity never decide absence or integrity.
    """
    if type(candidate) is not Candidate:
        return _hold('candidate')
    version = candidate.version if isinstance(candidate.version, str) else None
    if candidate.draft is not False:
        return _hold('draft release', version=version)
    if candidate.prerelease is not False:
        return _hold('prerelease', version=version)
    if not isinstance(candidate.version, str) or not _VERSION.fullmatch(candidate.version):
        return _hold('version', version=version)
    if candidate.archive_name != ARCHIVE_NAME:
        return _hold('archive name', version=candidate.version)
    if candidate.digest_url != publisher_url(candidate.version):
        return _hold('digest url', version=candidate.version)
    if not isinstance(candidate.archive_body, bytes) or not candidate.archive_body:
        return _hold('archive unreadable', version=candidate.version)
    if len(candidate.archive_body) > _MAX_ARCHIVE:
        return _hold('archive unreadable', version=candidate.version)
    # Both publisher digests agree with the compressed bytes before any decompression.
    archive = hashlib.sha256(candidate.archive_body).hexdigest()
    if not _is_digest(candidate.listed_sha256) or not _is_digest(candidate.checksum_sha256):
        return _hold('digest missing', version=candidate.version, archive=archive)
    if candidate.listed_sha256 != archive or candidate.checksum_sha256 != archive:
        return _hold('archive digest', version=candidate.version, archive=archive)
    found = archive_identities(candidate.archive_body)
    if found is None:
        return _hold('archive unreadable', version=candidate.version, archive=archive)
    bundle, executable = found['bundle_sha256'], found['executable_sha256']
    if found['version'] != candidate.version or candidate.npm_version != found['version']:
        return _hold('version', version=candidate.version, archive=archive, bundle=bundle, executable=executable)
    if candidate.npm_name != NPM_NAME or found['npm_name'] != NPM_NAME:
        return _hold('npm corroboration', version=candidate.version, archive=archive, bundle=bundle,
                     executable=executable)
    if candidate.bundle_sha256 not in (None, bundle) or bundle in (archive, executable):
        return _hold('bundle identity', version=candidate.version, archive=archive, bundle=bundle,
                     executable=executable)
    if candidate.executable_sha256 not in (None, executable) or executable == archive:
        return _hold('executable identity', version=candidate.version, archive=archive, bundle=bundle,
                     executable=executable)
    signature = _resolve(candidate.signature, candidate.version, archive)
    attestation = _resolve(candidate.attestation, candidate.version, archive)
    if signature != CONFIRMED_ABSENT or attestation != CONFIRMED_ABSENT:
        return _hold(_trust_reason(signature, attestation), version=candidate.version, archive=archive,
                     bundle=bundle, executable=executable, signature=signature, attestation=attestation)
    return Receipt(True, OFFLINE_CHECKED, candidate.version, archive, bundle, executable,
                   'publisher-https-digest', LIMITATION, signature, attestation,
                   PUBLISHER_SIGNATURE_VERIFIED, RELEASE_ADMITTED)
