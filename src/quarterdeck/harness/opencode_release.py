"""OpenCode 1 publisher identity and the local-route qualification contract."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import tarfile
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .. import check, post_dir, program_bundle, release_discovery as discovery, release_qualification as qualification, write_bound
from ..ship import ProgramPin, ProgramPinError, program_adapter
from .opencode import OpenCodeHarness
from .opencode_cases import CASES, contract as _contract

PROGRAM = 'opencode'
PUBLISHER = 'anomalyco.opencode'
REPOSITORY = 'https://github.com/anomalyco/opencode'
RELEASE_API = 'https://api.github.com/repos/anomalyco/opencode/releases'
MANIFEST = f'{RELEASE_API}/latest'
VERSION = re.compile(r'1\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)')
PLATFORMS = {'x86_64': 'linux-x64', 'aarch64': 'linux-arm64'}
ROUTE = 'keyless-loopback'

STAGING_NAME = re.compile(r'\.opencode-source-[a-z0-9_]{8}')



@dataclass(frozen=True)
class PublisherAsset:
    version: str
    platform: str
    manifest_digest: str
    url: str
    digest: str
    size: int


def _publisher_asset(raw, native):
    data = json.loads(raw)
    tag = data['tag_name']
    if (not isinstance(tag, str) or not tag.startswith('v') or not VERSION.fullmatch(tag[1:])
            or data['html_url'] != f'{REPOSITORY}/releases/tag/{tag}'
            or data['draft'] is not False or data['prerelease'] is not False):
        raise qualification.Held('publisher release is outside the OpenCode 1 line')
    filename = f'opencode-{native}.tar.gz'
    url = f'{REPOSITORY}/releases/download/{tag}/{filename}'
    rows = [row for row in data['assets'] if row['name'] == filename]
    if len(rows) != 1:
        raise qualification.Held('publisher asset is missing or ambiguous')
    row = rows[0]
    digest, size = row['digest'], row['size']
    if (row['browser_download_url'] != url or not isinstance(digest, str)
            or re.fullmatch(r'sha256:[a-f0-9]{64}', digest) is None
            or type(size) is not int or not 0 < size <= discovery.PROGRAM_BYTES):
        raise qualification.Held('publisher asset identity is unproved')
    identity = json.dumps([tag, filename, url, digest, size], separators=(',', ':')).encode()
    return PublisherAsset(tag[1:], native, hashlib.sha256(identity).hexdigest(), url, digest[7:], size)



def _release(asset, pin):
    return qualification.Release(PROGRAM, PUBLISHER, asset.version, asset.platform, asset.manifest_digest,
                                 pin.sha256, _contract(), ROUTE)


def discover(runtime, fetch, *, machine=None, previous=None, reserve_stage=None, version=None):
    """Verify publisher identity and stage a complete immutable bundle."""
    machine = machine or platform.machine()
    if platform.system() != 'Linux' or machine not in PLATFORMS:
        raise qualification.Held('publisher platform is unsupported')
    target = MANIFEST
    if version is not None:
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise qualification.Held('requested publisher version is outside the OpenCode 1 line')
        target = f'{RELEASE_API}/tags/v{version}'
    budget = discovery.Budget()
    manifest = BytesIO()
    with fetch(target, budget.remaining()) as response:
        discovery.bounded_copy(response, manifest, discovery.METADATA_BYTES, budget)
    asset = _publisher_asset(manifest.getvalue(), PLATFORMS[machine])
    if version is not None and version != asset.version:
        raise qualification.Held('publisher returned a different exact release')
    if previous is not None:
        try:
            pin, release = _candidate(runtime, previous)
        except (OSError, ValueError, TypeError, KeyError, ProgramPinError, qualification.Held):
            pass  # a changed tree needs a new full verification before it can be used
        else:
            if (release.version, release.platform, release.manifest_digest) == (
                    asset.version, asset.platform, asset.manifest_digest):
                return pin, _release(asset, pin)
    with discovery.directory(runtime) as root:
        with discovery.directory(root.path / 'programs', 0o700, create=True) as programs:
            pin = _download(runtime / 'programs', programs, asset, fetch, budget, reserve_stage)
    return pin, _release(asset, pin)


def _download(folder, programs, asset, fetch, budget, reserve_stage):
    free, total = write_bound.disk_space(str(folder))
    if free - asset.size < write_bound.floor(total):
        raise qualification.Held('insufficient disk headroom for publisher archive')
    with tempfile.TemporaryDirectory(prefix='.opencode-source-', dir=folder) as staging:
        attempt = Path(staging)
        with discovery.directory(programs.path / attempt.name, 0o700) as stage:
            info = os.fstat(stage.fd)
            if reserve_stage is not None:
                reserve_stage({'name': attempt.name, 'device': info.st_dev, 'inode': info.st_ino})
            prepared = attempt / 'verified'
            prepared.mkdir(mode=0o700)
            entry = prepared / PROGRAM
            with tempfile.TemporaryFile(dir=stage.path) as archive:
                with fetch(asset.url, budget.remaining()) as response:
                    found = discovery.bounded_copy(response, archive, asset.size, budget)
                if found != (asset.size, asset.digest):
                    raise qualification.Held('publisher archive digest or size did not match')
                archive.seek(0)
                _extract(archive, entry, budget, free - asset.size, total)
            digest = program_bundle.bundle_digest(prepared, Path(PROGRAM))
            bundle = folder / f'opencode-{asset.version}-{asset.platform}-{digest}'
            try:
                post_dir._rename_noreplace(prepared.name, bundle.name, stage.fd, programs.fd)
            except FileExistsError:
                pass  # an existing artifact is usable only after its complete digest verifies
            pin = ProgramPin(PROGRAM, bundle / PROGRAM, digest, bundle)
            pin.verified()
            return pin


def _extract(archive, entry, budget, free, total):
    with tarfile.open(fileobj=archive, mode='r|gz') as package:
        member = package.next()
        if (member is None or member.name != PROGRAM or not member.isfile()
                or not 0 < member.size <= discovery.PROGRAM_BYTES):
            raise qualification.Held('publisher archive layout is unproved')
        if free - member.size < write_bound.floor(total):
            raise qualification.Held('insufficient disk headroom for publisher bundle')
        with package.extractfile(member) as source, entry.open('xb') as output:
            if discovery.bounded_copy(source, output, member.size, budget)[0] != member.size:
                raise qualification.Held('publisher archive entry was truncated')
            os.fchmod(output.fileno(), 0o500)
        if package.next() is not None:
            raise qualification.Held('publisher archive layout is unproved')


class PublisherRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, target):
        parsed = urlsplit(target)
        if (not request.full_url.startswith(f'{REPOSITORY}/releases/download/')
                or parsed.scheme != 'https' or parsed.netloc != 'release-assets.githubusercontent.com'):
            raise qualification.Held('publisher redirect left the measured asset host')
        return super().redirect_request(request, fp, code, message, headers, target)


def _fetch(url, timeout):
    if timeout <= 0:
        raise qualification.Held('publisher response exceeded a bound')
    request = Request(url, headers={'User-Agent': 'quarterdeck', 'Accept': 'application/vnd.github+json'}
                      if url.startswith(f'{RELEASE_API}/') else {'User-Agent': 'quarterdeck'})
    return build_opener(PublisherRedirect()).open(request, timeout=min(timeout, 10))


@dataclass(frozen=True)
class DiscoveryState:
    used_date: str | None = None
    failures: int = 0
    result: str = ''
    candidate: dict | None = None
    staging: dict | None = None


@contextmanager
def _discovery_folder(runtime, *, create=False):
    with discovery.directory(runtime) as root:
        with discovery.directory(root.path / 'program-releases', 0o700, create=create) as parent:
            with discovery.directory(parent.path / PROGRAM, 0o700, create=create) as folder:
                yield folder


def _discovery_state(folder):
    try:
        fd = discovery.owned_file(folder.path / 'state.json', os.O_RDONLY)
    except FileNotFoundError:
        return DiscoveryState()
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(discovery.METADATA_BYTES + 1)
    if len(raw) > discovery.METADATA_BYTES:
        raise qualification.Held('publisher discovery state exceeded its bound')
    state = DiscoveryState(**json.loads(raw))
    if (state.used_date is not None and discovery.used_day(state.used_date) is None
            or state.result not in ('', 'deferred', 'attempting', 'held', 'staged')
            or type(state.failures) is not int or not 0 <= state.failures <= 6):
        raise qualification.Held('publisher discovery state is unreadable')
    return state


def _remember(folder, candidate):
    """Retain publisher provenance by artifact even after discovery advances."""
    digest = candidate['bundle_digest']
    name = f'publisher-{digest}.json'
    old = _publisher_receipt(folder, digest)
    if old is None:
        discovery.write_record(folder.path, name, candidate)
    elif {key: value for key, value in old.items() if key != 'contract'} != {
            key: value for key, value in candidate.items() if key != 'contract'}:
        raise qualification.Held('retained publisher evidence differs for the same artifact')


def _publisher_receipt(folder, digest):
    try:
        fd = discovery.owned_file(folder.path / f'publisher-{digest}.json', os.O_RDONLY)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(discovery.METADATA_BYTES + 1)
    if len(raw) > discovery.METADATA_BYTES:
        raise qualification.Held('publisher receipt exceeded its bound')
    candidate = json.loads(raw)
    if not isinstance(candidate, dict) or candidate.get('bundle_digest') != digest:
        raise qualification.Held('publisher receipt is unreadable')
    return candidate



def _clean_staging(runtime, stage):
    name = stage.get('name') if isinstance(stage, dict) else None
    if (not isinstance(name, str) or not STAGING_NAME.fullmatch(name)
            or any(type(stage.get(key)) is not int for key in ('device', 'inode'))):
        raise qualification.Held('interrupted publisher staging identity is unreadable')
    try:
        with discovery.directory(runtime) as root:
            with discovery.directory(root.path / 'programs', 0o700) as programs:
                with discovery.directory(programs.path / name, 0o700) as owned:
                    info = os.fstat(owned.fd)
                    if (info.st_dev, info.st_ino) != (stage['device'], stage['inode']):
                        raise qualification.Held('interrupted publisher staging identity changed')
                    present = os.stat(name, dir_fd=programs.fd, follow_symlinks=False)
                    if not stat.S_ISDIR(present.st_mode) or not os.path.samestat(info, present):
                        raise qualification.Held('interrupted publisher staging was replaced')
                    shutil.rmtree(name, dir_fd=programs.fd)
    except FileNotFoundError:
        pass  # the attempt or its cleanup already removed this staging tree


def poll(runtime, _active=None, *, fetch=_fetch, now=None, version=None):
    """Discover at most once in each due UTC day and retain exact staged provenance."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    with _discovery_folder(runtime, create=True) as folder:
        with discovery.poll_lock(folder.path / 'poll.lock') as owned:
            if not owned:
                return now + discovery.RETRY
            state = _discovery_state(folder)

            def save(value):
                nonlocal state
                discovery.write_state(folder.path, value)
                state = value

            if state.staging is not None:
                try:
                    _clean_staging(runtime, state.staging)
                except (OSError, qualification.Held):
                    save(replace(state, result='held'))
                    return now + discovery.RETRY
                save(replace(state, staging=None, result='held'))
            elif state.result == 'attempting':
                save(replace(state, result='held'))
            claimed = discovery.claim_day(state, now, save)
            if claimed is None:
                return discovery.next_window(now, discovery.used_day(state.used_date))
            try:
                saved = state.candidate
                if isinstance(saved, dict) and isinstance(saved.get('bundle_digest'), str):
                    digest = saved['bundle_digest']
                    if qualification.SHA256.fullmatch(digest):
                        _remember(folder, saved)  # carry forward a candidate staged by the former collector
                pin, release = discover(runtime, fetch, previous=state.candidate, version=version,
                                        reserve_stage=lambda stage: save(replace(state, staging=stage)))
                found = {'path': pin.program_path, **asdict(release)}
                _remember(folder, found)
            except (OSError, ValueError, TypeError, KeyError, tarfile.TarError, ProgramPinError, qualification.Held):
                save(replace(state, result='held'))
            else:
                save(replace(state, result='staged', failures=0, staging=None,
                             candidate=found if version is None else state.candidate))
            return discovery.window(now.date() + discovery.DAY)


def status(ship):
    if PROGRAM not in ship.release_sources:
        return [], []
    if getattr(ship, 'tended_by', None) is not None:
        return [f'{PROGRAM} release look held (this ship is tended)'], []
    try:
        with _discovery_folder(ship.runtime) as folder:
            state = _discovery_state(folder)
    except FileNotFoundError:
        return [], []
    except (OSError, ValueError, TypeError, qualification.Held):
        return [f'{PROGRAM} release look held (saved state unavailable)'], []
    if state.result == 'held':
        return [f'{PROGRAM} release look held (publisher verification incomplete)'], []
    return [], []


class Schedule(discovery.Schedule):
    def __init__(self):
        super().__init__(PROGRAM, poll, lambda: datetime.now(UTC), (OSError, ValueError, TypeError, qualification.Held))


def _local_contract(ship, release):
    # A temporary lend does not invalidate a receipt or change the declared route.
    pool = next(check.eligible_pools(ship, OpenCodeHarness()), None)
    if (pool is None or pool.kind != 'endpoint' or pool.paid_by_key
            or release.program != PROGRAM or release.publisher != PUBLISHER or release.route != ROUTE
            or not VERSION.fullmatch(release.version) or release.contract != _contract()
            or release.platform not in PLATFORMS.values()):
        raise qualification.Held('OpenCode release or declared route differs from the local contract')


def staged(runtime):
    """Return the adapter-verified candidate pinned by discovery state."""
    with _discovery_folder(runtime) as folder:
        state = _discovery_state(folder)
    return _candidate(runtime, state.candidate)


def _candidate_record(candidate):
    if not isinstance(candidate, dict):
        raise qualification.Held('publisher evidence for the exact artifact is unavailable')
    row = candidate.copy()
    path = row.pop('path', None)
    release = qualification.Release(**row)
    root = f'opencode-{release.version}-{release.platform}-{release.bundle_digest}'
    if path != f'{root}/{PROGRAM}' or release.program != PROGRAM or release.publisher != PUBLISHER:
        raise qualification.Held('publisher candidate identity is unproved')
    return root, release


def _candidate(runtime, candidate):
    root, release = _candidate_record(candidate)
    bundle = runtime / 'programs' / root
    pin = ProgramPin(PROGRAM, bundle / PROGRAM, release.bundle_digest, bundle)
    pin.verified()
    return pin, release


def _require_staged(origin, release):
    _local_contract(origin, release)
    verified, discovered = staged(origin.runtime)
    if discovered != release or origin.artifact(PROGRAM, release.bundle_digest) != verified:
        raise qualification.Held('candidate declaration differs from the publisher receipt')


def declared_release(origin, digest):
    """Resolve retained publisher evidence for either exact declared artifact."""
    if not isinstance(digest, str) or not qualification.SHA256.fullmatch(digest):
        raise qualification.Held('expected an exact declared artifact digest')
    declared = origin.artifact(PROGRAM, digest)
    if declared is None:
        raise qualification.Held('artifact digest is not declared for OpenCode')
    try:
        with _discovery_folder(origin.runtime) as folder:
            candidate = _publisher_receipt(folder, digest)
            if candidate is None:
                current = _discovery_state(folder).candidate
                if isinstance(current, dict) and current.get('bundle_digest') == digest:
                    candidate = current
        _, release = _candidate_record(candidate)
        release = replace(release, contract=_contract())
        if declared.bundle is None or declared.path.relative_to(declared.bundle) != Path(PROGRAM):
            raise qualification.Held('the declared bundle layout differs from the publisher artifact')
        declared.verified()
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise qualification.Held('publisher evidence for the declared artifact is unavailable') from error
    _local_contract(origin, release)
    return release


def qualify_fixed(origin, scratch, release, campaign, *, now=None, qd=None):
    digest = release.bundle_digest if isinstance(release, qualification.Release) else release
    declared = declared_release(origin, digest)
    if isinstance(release, qualification.Release) and release != declared:
        raise qualification.Held('supplied release differs from the exact declared artifact')
    return qualification.qualify_fixed(origin, scratch, declared, campaign, now=now, qd=qd)


def qualify(origin, scratch, release, campaign, measure, *, prepare=None, **options):
    _require_staged(origin, release)

    def preflight(case, copied, tmux, qd, env):
        _local_contract(copied, release)
        if case == 'launch' and program_adapter(copied, OpenCodeHarness()).version() != release.version:
            raise qualification.Held('bundle version differs from its publisher receipt')
        if prepare is not None:
            prepare(case, copied, tmux, qd, env)

    return qualification.qualify(origin, scratch, release, campaign, CASES, measure, prepare=preflight, **options)


def admitted(ship, release, campaign):
    return _qualification(ship, release, campaign, qualification.admitted)


def retained_qualification(ship, release, campaign):
    return _qualification(ship, release, campaign, qualification.retained_receipt)


def _qualification(ship, release, campaign, read):
    try:
        _local_contract(ship, release)
    except qualification.Held:
        return None
    return read(ship, release, campaign)
