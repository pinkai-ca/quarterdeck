"""Codex release signatures: the pinned Sigstore verifier, its trust root and the exact signing identity.

OpenAI signs each Linux package archive in openai/codex's release workflow with keyless cosign, in cosign's
own JSON bundle (`cosign sign-blob --new-bundle-format=false --bundle <archive>.sigstore`). The certificate names
the workflow that ran, at the release tag, and GitHub Actions as its issuer; Rekor's signed entry timestamp is the
transparency-log proof. Two checks run on the downloaded archive before anything of it is decompressed:

1. This module reads the bundle as data and requires the exact identity in the certificate, and a transparency-log
   entry whose recorded artifact hash, signature and certificate are this archive's and this bundle's.
2. The declared cosign, verified by its SHA-256 and exact version, verifies the signature, the certificate chain,
   the certificate's CT timestamp and Rekor's signed entry timestamp offline, with the same identity required again.
   cosign v3.1.4 takes a trust root file only for the newer bundle format, so for this bundle the keys come from
   the declared Sigstore trust root by cosign's own variables (SIGSTORE_ROOT_FILE, SIGSTORE_REKOR_PUBLIC_KEY,
   SIGSTORE_CT_LOG_PUBLIC_KEY_FILE): the Fulcio chains, and the one Rekor and the one CT log key this bundle names,
   each valid when the entry was logged. With those set cosign makes no TUF request.

Both must pass. A publisher digest never stands in for the signature, and a failed signature is never retried
against a digest. No part of the bundle is run or passed to a shell; the verifier runs with a private home, the
system path and no network at all: under bwrap, with an environment of only its own variables, in network, process
and IPC namespaces of its own, and nothing of the machine's files but the verifier itself and the held folder, read
only, and its home there, writable. It so reaches no IP network, no abstract socket, no socket file of the machine
(the session bus, a tmux server) and no other process. cosign is one static executable and needs nothing more;
without bwrap the verifier does not run.

The verifier is another process and inherits none of our descriptors, so a /proc/self/fd path of ours names nothing
of ours there. Its folder is written through the descriptor held open and named to the verifier by its ordinary
path, proved to be that same folder immediately before each start. A refusal keeps a short, sanitized tail of what
the verifier wrote to its error stream, for the hold's record.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

from ..ship import ShipError

REPOSITORY = 'https://github.com/openai/codex'
WORKFLOW = '.github/workflows/rust-release.yml'
ISSUER = 'https://token.actions.githubusercontent.com'
VERIFIER_VERSION = 'v3.1.4'  # the cosign release OpenAI's release workflow signs with
BUNDLE_BYTES = 64 * 1024
TRUST_ROOT_BYTES = 1024 ** 2
VERIFY_SECONDS = 60
DETAIL_CHARACTERS = 300  # the verifier's own words kept on a refusal: its error stream's tail, sanitized
FRAME = 'bwrap'  # the network-less frame every start of the verifier runs in

# Fulcio's certificate extensions (https://github.com/sigstore/fulcio/blob/main/docs/oid-info.md)
SUBJECT_ALTERNATIVE_NAME = '2.5.29.17'
ISSUER_V1 = '1.3.6.1.4.1.57264.1.1'  # raw bytes
ISSUER_V2 = '1.3.6.1.4.1.57264.1.8'  # DER UTF8String
BUILD_SIGNER = '1.3.6.1.4.1.57264.1.9'
SOURCE_REPOSITORY = '1.3.6.1.4.1.57264.1.12'
SOURCE_REF = '1.3.6.1.4.1.57264.1.14'
SCT_LIST = '1.3.6.1.4.1.11129.2.4.2'
DIGEST = re.compile(r'[0-9a-f]{64}')
TRUST_ROOT_TYPE = 'application/vnd.dev.sigstore.trustedroot+json;version=0.'
COMPONENT = r'[A-Za-z0-9][A-Za-z0-9._+-]*'


class Refused(Exception):
    """The signature, its identity or the verifier could not be proved. Never a fall back to a digest.

    ``detail`` is the verifier's own account when it ran and refused: bounded and sanitized, or None.
    """

    def __init__(self, message: str, detail: str | None = None):
        super().__init__(message)
        self.detail = detail


class Unowned(Refused):
    """The verifier's folder could not be named by an ordinary path that is the folder held open."""


@dataclass(frozen=True)
class Scratch:
    """The verifier's private folder: held open by ``fd`` and named to the verifier by its ordinary ``path``."""

    fd: int
    path: Path

    @property
    def owned(self) -> Path:
        """This process's own name for the held folder, for its own writes; never passed to another process."""
        return Path('/proc/self/fd') / str(self.fd)

    def named(self) -> Path:
        """The ordinary path, proved now to be the very folder held open, or a refusal."""
        try:  # absolute: the verifier resolves every name it is given from its own folder
            same = self.path.is_absolute() and os.path.samestat(os.lstat(self.path), os.fstat(self.fd))
        except (OSError, ValueError):
            same = False
        if not same:
            raise Unowned('the verifier folder is not the one held open')
        return self.path


def detail(raw, scratch: Path) -> str | None:
    """The tail of what the verifier wrote, as printable ASCII on one line, with the scratch folder's name hidden."""
    if not isinstance(raw, bytes) or not raw:
        return None
    text = raw[-16 * DETAIL_CHARACTERS:].decode('utf-8', 'replace').replace(str(scratch), '<scratch>')
    text = ' '.join(''.join(c if c.isascii() and c.isprintable() else ' ' for c in text).split())
    return text[-DETAIL_CHARACTERS:] or None


def offline_frame(argv: list[str], home: Path, *, readable=(), environment=None, which=shutil.which) -> list[str]:
    """ARGV under bwrap, reaching nothing beyond its inputs: ENVIRONMENT alone, its own network, process and IPC
    namespaces, its own session, ended with its parent; of the machine's files only READABLE (the verifier and the
    held folder), read-only, and HOME, writable, at their own paths, so every name it was given still holds. No
    system folder is shown: cosign is one static executable. No bwrap: a refusal, never a start."""
    bwrap = which(FRAME, path=os.defpath)
    if bwrap is None:
        raise Refused('the release verifier has no network-less frame', 'bwrap is not installed')
    command = [bwrap, '--clearenv']
    for name, value in (environment or {}).items():
        command += ['--setenv', name, value]
    command += ['--unshare-net', '--unshare-pid', '--unshare-ipc', '--die-with-parent', '--new-session',
                '--proc', '/proc', '--dev', '/dev']
    for path in readable:
        command += ['--ro-bind', str(path), str(path)]
    return command + ['--bind', str(home), str(home), '--chdir', str(home), '--', *argv]


def tag(version: str) -> str:
    return f'rust-v{version}'


def identity(version: str) -> str:
    """The exact certificate identity: openai/codex's release workflow, run for this version's tag."""
    return f'{REPOSITORY}/{WORKFLOW}@refs/tags/{tag(version)}'


# ---- the declared verifier ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Verifier:
    """[release_verifier]: the cosign executable and the Sigstore trust root, each by path and SHA-256."""

    cosign: Path
    cosign_sha256: str
    trusted_root: Path
    trusted_root_sha256: str


def declaration(table, folder: Path) -> Verifier | None:
    if table is None:
        return None
    keys = {'cosign', 'cosign_sha256', 'trusted_root', 'trusted_root_sha256'}
    if not isinstance(table, dict) or set(table) != keys:
        raise ShipError('[release_verifier] requires cosign, cosign_sha256, trusted_root and trusted_root_sha256')
    for name in ('cosign', 'trusted_root'):
        value = table[name]
        if not isinstance(value, str) or not re.fullmatch(rf'runtime/programs/{COMPONENT}', value):
            raise ShipError(f'release_verifier.{name} must name a file directly below runtime/programs')
    for name in ('cosign_sha256', 'trusted_root_sha256'):
        if not isinstance(table[name], str) or not DIGEST.fullmatch(table[name]):
            raise ShipError(f'release_verifier.{name} must be a lowercase SHA-256')
    if table['cosign'] == table['trusted_root']:
        raise ShipError('release_verifier.cosign and release_verifier.trusted_root must be different files')
    return Verifier(folder / table['cosign'], table['cosign_sha256'], folder / table['trusted_root'],
                    table['trusted_root_sha256'])


def _pinned(path: Path, digest: str, mode: int, limit: int | None) -> bytes | None:
    """Verify one owned file directly below an owned mode-0700 runtime/programs, without following a link."""
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        folder = os.open(path.parent, directory)
    except OSError:
        raise Refused('verifier storage unavailable') from None
    try:
        info = os.fstat(folder)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise Refused('verifier storage ownership or mode is wrong')
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        except OSError:
            raise Refused('verifier or trust root is missing') from None
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                    or stat.S_IMODE(before.st_mode) != mode or limit is not None and before.st_size > limit):
                raise Refused('verifier or trust root ownership, mode or size is wrong')
            raw = stream.read(limit + 1) if limit is not None else None
            stream.seek(0)
            if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                raise Refused('verifier or trust root SHA-256 does not match ship.toml')
            after = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
            if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
                raise Refused('verifier or trust root changed while it was read')
            return raw
    finally:
        os.close(folder)


def _environment(home: Path, keys: dict[str, Path]) -> dict:
    return {'HOME': str(home), 'PATH': os.defpath, 'LC_ALL': 'C', 'TUF_ROOT': str(home / 'tuf'),
            'SIGSTORE_ROOT_FILE': str(keys['roots']), 'SIGSTORE_REKOR_PUBLIC_KEY': str(keys['rekor']),
            'SIGSTORE_CT_LOG_PUBLIC_KEY_FILE': str(keys['ctlog'])}


def verifier_argv(verifier: Verifier, bundle: Path, archive: Path, version: str) -> list[str]:
    """The one verification: offline, the exact identity and issuer, the log required (no --insecure-ignore-tlog)."""
    return [str(verifier.cosign), 'verify-blob',
            '--bundle', str(bundle), '--new-bundle-format=false', '--offline=true',
            '--certificate-identity', identity(version),
            '--certificate-oidc-issuer', ISSUER,
            '--certificate-github-workflow-repository', 'openai/codex',
            '--certificate-github-workflow-ref', f'refs/tags/{tag(version)}',
            '--', str(archive)]


def _moment(value) -> datetime:
    if not isinstance(value, str) or not value.endswith('Z'):
        raise ValueError('expected a UTC time')
    return datetime.fromisoformat(value[:-1] + '+00:00')


def _valid_at(entry: dict, at: datetime) -> bool:
    window = entry.get('validFor') if 'validFor' in entry else entry['publicKey'].get('validFor')
    if not isinstance(window, dict) or 'start' not in window:
        return False
    return _moment(window['start']) <= at and ('end' not in window or at < _moment(window['end']))


def _pem(kind: str, raw: bytes) -> str:
    text = base64.b64encode(raw).decode()
    return f'-----BEGIN {kind}-----\n' + '\n'.join(text[i:i + 64] for i in range(0, len(text), 64)) + f'\n-----END {kind}-----\n'


def trust_material(trust: bytes, signed: Signed) -> dict[str, str]:
    """From the pinned trust root: the Fulcio chains, and this bundle's own Rekor key and CT log key, as PEM.

    The Rekor key is the one whose log id the entry names, the CT key the one whose id the certificate's SCT names;
    each, and each certificate authority, must be valid at the entry's integrated time.
    """
    try:
        root = json.loads(trust.decode('utf-8'), object_pairs_hook=_unique)
        if not isinstance(root, dict) or not str(root.get('mediaType', '')).startswith(TRUST_ROOT_TYPE):
            raise ValueError('not a Sigstore trust root')
        at = datetime.fromtimestamp(signed.integrated_time, UTC)

        def key(rows, wanted):
            found = [row for row in rows if base64.b64decode(row['logId']['keyId'], validate=True).hex() in wanted
                     and row['publicKey'].get('rawBytes')]
            if len(found) != 1 or not _valid_at(found[0], at):
                raise ValueError('the trust root has no single valid key for this log')
            return _pem('PUBLIC KEY', base64.b64decode(found[0]['publicKey']['rawBytes'], validate=True))

        chains = [row for row in root['certificateAuthorities'] if _valid_at(row, at)]
        certificates = [base64.b64decode(item['rawBytes'], validate=True)
                        for row in chains for item in row['certChain']['certificates']]
        if not certificates:
            raise ValueError('the trust root has no certificate authority valid for this entry')
        return {'rekor': key(root['tlogs'], {signed.log_id}),
                'ctlog': key(root['ctlogs'], set(signed.sct_logs)),
                'roots': ''.join(_pem('CERTIFICATE', raw) for raw in certificates)}
    except (ValueError, KeyError, TypeError, UnicodeError, binascii.Error, RecursionError, OverflowError) as error:
        raise Refused(f'trust root refused: {error}') from None


def verify(verifier: Verifier | None, scratch: Scratch, bundle: str, archive: str, version: str, signed: Signed, *,
           run=subprocess.run, frame=None) -> None:
    """Run the declared verifier on the downloaded archive. Its zero exit is the only passing status.

    ``bundle`` and ``archive`` are names in ``scratch``. Everything the verifier opens, those two, its home and the
    three derived key files, it is given by the folder's ordinary path; nothing here is written by that path.
    """
    if verifier is None:
        raise Refused('no release verifier is declared')
    _pinned(verifier.cosign, verifier.cosign_sha256, 0o500, None)
    trust = _pinned(verifier.trusted_root, verifier.trusted_root_sha256, 0o400, TRUST_ROOT_BYTES)
    if len(trust) > TRUST_ROOT_BYTES:
        raise Refused('trust root exceeds its bound')
    (scratch.owned / 'verifier').mkdir(mode=0o700)
    home = scratch.path / 'verifier'
    keys = {}
    for name, text in trust_material(trust, signed).items():  # derived from the bytes whose digest was checked
        keys[name] = home / f'{name}.pem'
        written = scratch.owned / 'verifier' / f'{name}.pem'
        with os.fdopen(os.open(written, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400), 'w') as out:
            out.write(text)
    environment = _environment(home, keys)

    def call(argv):
        framed = (frame or offline_frame)(argv, home, readable=(verifier.cosign, scratch.path),
                                          environment=environment)  # nothing beyond its inputs, or no start
        scratch.named()  # immediately before the start: the ordinary path is still the folder held open
        try:
            return run(framed, env=environment, cwd=home, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=VERIFY_SECONDS, check=False)
        except subprocess.TimeoutExpired as error:
            raise Refused('the release verifier could not run',
                          detail(error.stderr, scratch.path) or f'no exit within {VERIFY_SECONDS} s') from None
        except (OSError, subprocess.SubprocessError) as error:
            said = getattr(error, 'strerror', None)  # the OS's words, in any locale: sanitized as the verifier's are
            raise Refused('the release verifier could not run',
                          (detail(said.encode('utf-8', 'replace'), scratch.path) if isinstance(said, str) else None)
                          or type(error).__name__) from None

    reported = call([str(verifier.cosign), 'version', '--json'])
    try:
        found = json.loads(reported.stdout[:BUNDLE_BYTES]).get('gitVersion') if reported.returncode == 0 else None
    except (ValueError, AttributeError):
        found = None
    if found != VERIFIER_VERSION:
        raise Refused('the release verifier is not the pinned version', detail(reported.stderr, scratch.path))
    _pinned(verifier.cosign, verifier.cosign_sha256, 0o500, None)  # the same executable verifies
    answer = call(verifier_argv(verifier, scratch.path / bundle, scratch.path / archive, version))
    if answer.returncode != 0:
        raise Refused('the archive signature did not verify', detail(answer.stderr, scratch.path))


# ---- the bundle as data --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Signed:
    """What the bundle states, kept as provenance once both checks pass."""

    identity: str
    issuer: str
    log_index: int
    integrated_time: int
    log_id: str
    certificate_sha256: str
    sct_logs: tuple[str, ...] = ()


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('duplicate fields')
    return fields


def _b64(value) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError('expected base64 text')
    return base64.b64decode(value, validate=True)


def _pem_certificate(raw: bytes) -> bytes:
    text = raw.decode('ascii')
    match = re.fullmatch(r'-----BEGIN CERTIFICATE-----\r?\n([A-Za-z0-9+/=\r\n]+)-----END CERTIFICATE-----\r?\n?',
                         text)
    if match is None:
        raise ValueError('expected exactly one PEM certificate')
    return base64.b64decode(''.join(match[1].split()), validate=True)


def _tlv(data: bytes, at: int, end: int) -> tuple[int, int, int]:
    """One DER element in data[at:end]: its tag, the start of its content and the end of its content."""
    if at + 2 > end:
        raise ValueError('truncated DER')
    tag, first = data[at], data[at + 1]
    at += 2
    if tag & 0x1f == 0x1f:
        raise ValueError('high tag numbers are not used here')
    if first < 0x80:
        length = first
    else:
        count = first & 0x7f
        if not 1 <= count <= 4 or at + count > end:
            raise ValueError('unsupported DER length')
        length = int.from_bytes(data[at:at + count], 'big')
        if length < 0x80 or data[at] == 0:
            raise ValueError('non-minimal DER length')
        at += count
    if at + length > end:
        raise ValueError('truncated DER')
    return tag, at, at + length


def _children(data: bytes, start: int, end: int) -> list[tuple[int, int, int]]:
    rows, at = [], start
    while at < end:
        row = _tlv(data, at, end)
        rows.append(row)
        at = row[2]
    return rows


def _oid(raw: bytes) -> str:
    if not raw or raw[-1] & 0x80:
        raise ValueError('malformed object identifier')
    values, value = [], 0
    for byte in raw:
        value = value << 7 | byte & 0x7f
        if not byte & 0x80:
            values.append(value)
            value = 0
    first = min(values[0] // 40, 2)
    return '.'.join(map(str, (first, values[0] - 40 * first, *values[1:])))


def extensions(certificate: bytes) -> dict[str, bytes]:
    """The certificate's extension values by object identifier, each once, from its DER encoding."""
    tag, start, end = _tlv(certificate, 0, len(certificate))
    if tag != 0x30 or end != len(certificate):
        raise ValueError('not one certificate')
    body = _children(certificate, start, end)
    if len(body) != 3 or body[0][0] != 0x30:
        raise ValueError('not one certificate')
    fields = _children(certificate, body[0][1], body[0][2])
    tagged = [row for row in fields if row[0] == 0xa3]
    if len(tagged) != 1:
        raise ValueError('certificate has no extensions')
    _, start, end = tagged[0]
    tag, start, end = _tlv(certificate, start, end)
    if tag != 0x30:
        raise ValueError('malformed extensions')
    found = {}
    for tag, start, end in _children(certificate, start, end):
        parts = _children(certificate, start, end)
        if tag != 0x30 or not 2 <= len(parts) <= 3 or parts[0][0] != 0x06 or parts[-1][0] != 0x04:
            raise ValueError('malformed extension')
        oid = _oid(certificate[parts[0][1]:parts[0][2]])
        if oid in found:
            raise ValueError('repeated extension')
        found[oid] = certificate[parts[-1][1]:parts[-1][2]]
    return found


def _utf8(raw: bytes) -> str:
    tag, start, end = _tlv(raw, 0, len(raw))
    if tag != 0x0c or end != len(raw):
        raise ValueError('expected a UTF8String')
    return raw[start:end].decode('utf-8')


def _uris(raw: bytes) -> list[str]:
    tag, start, end = _tlv(raw, 0, len(raw))
    if tag != 0x30 or end != len(raw):
        raise ValueError('malformed subject alternative name')
    return [raw[s:e].decode('ascii') for t, s, e in _children(raw, start, end) if t == 0x86]


def _sct_logs(raw: bytes) -> tuple[str, ...]:
    """The CT log ids of the certificate's embedded SCTs (RFC 6962: a TLS list inside an OCTET STRING)."""
    tag, start, end = _tlv(raw, 0, len(raw))
    if tag != 0x04 or end != len(raw) or end - start < 2:
        raise ValueError('malformed SCT list')
    data = raw[start:end]
    if int.from_bytes(data[:2], 'big') != len(data) - 2:
        raise ValueError('malformed SCT list')
    logs, at = [], 2
    while at < len(data):
        size = int.from_bytes(data[at:at + 2], 'big')
        item = data[at + 2:at + 2 + size]
        if size < 33 or len(item) != size or item[0] != 0:
            raise ValueError('malformed SCT')
        logs.append(item[1:33].hex())
        at += 2 + size
    if not logs:
        raise ValueError('no SCT')
    return tuple(logs)


def statement(raw: bytes, archive_sha256: str, version: str) -> Signed:
    """Read cosign's bundle as data and require this archive and this release's exact signing identity."""
    try:
        if len(raw) > BUNDLE_BYTES:
            raise ValueError('bundle exceeds its bound')
        bundle = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
        if not isinstance(bundle, dict) or set(bundle) != {'base64Signature', 'cert', 'rekorBundle'}:
            raise ValueError('not a cosign bundle')
        signature = bundle['base64Signature']
        _b64(signature)
        certificate = _pem_certificate(_b64(bundle['cert']))
        rekor = bundle['rekorBundle']
        if not isinstance(rekor, dict) or set(rekor) != {'SignedEntryTimestamp', 'Payload'}:
            raise ValueError('no transparency-log entry')
        _b64(rekor['SignedEntryTimestamp'])
        payload = rekor['Payload']
        if not isinstance(payload, dict) or set(payload) != {'body', 'integratedTime', 'logIndex', 'logID'}:
            raise ValueError('malformed transparency-log entry')
        index, at, log = payload['logIndex'], payload['integratedTime'], payload['logID']
        if (type(index) is not int or index < 0 or type(at) is not int or at <= 0
                or not isinstance(log, str) or not DIGEST.fullmatch(log)):
            raise ValueError('malformed transparency-log entry')
        entry = json.loads(_b64(payload['body']).decode('utf-8'), object_pairs_hook=_unique)
        spec = entry['spec']
        if (entry.get('kind') != 'hashedrekord' or entry.get('apiVersion') != '0.0.1'
                or spec['data']['hash'] != {'algorithm': 'sha256', 'value': archive_sha256}
                or spec['signature']['content'] != signature
                or spec['signature']['publicKey'] != {'content': bundle['cert']}):
            raise ValueError('the log entry is not this archive, signature and certificate')
        found = extensions(certificate)
        wanted = identity(version)
        issuer = _utf8(found[ISSUER_V2])
        if (_uris(found[SUBJECT_ALTERNATIVE_NAME]) != [wanted]
                or issuer != ISSUER
                or ISSUER_V1 in found and found[ISSUER_V1] != ISSUER.encode()
                or _utf8(found[BUILD_SIGNER]) != wanted
                or _utf8(found[SOURCE_REPOSITORY]) != REPOSITORY
                or _utf8(found[SOURCE_REF]) != f'refs/tags/{tag(version)}'):
            raise ValueError('the certificate names another signer')
        sct_logs = _sct_logs(found[SCT_LIST])
    except (ValueError, KeyError, TypeError, UnicodeError, binascii.Error, RecursionError) as error:
        raise Refused(f'signature bundle refused: {error}') from None
    return Signed(wanted, issuer, index, at, log, hashlib.sha256(certificate).hexdigest(), sct_logs)
