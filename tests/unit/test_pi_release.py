"""Synthetic offline archives for one standalone pi bundle. No fetch and no launch."""

import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile

import pytest

from quarterdeck.harness import pi_release, release_sources
from quarterdeck.harness.capabilities import supports_program_pin
from quarterdeck.harness.pi import PiHarness
from quarterdeck.harness.pi_release import CONFIRMED_ABSENT, FAILED, LIMITATION, OFFLINE_CHECKED, UNKNOWN, Evidence


VERSIONS = ('0.79.0', '1.7.0')


def reference_manifest(entry, files, directories):
    """The program-bundle byte convention, written out here so the check is compared, not trusted."""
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


def _pack(version, *, executable=None, package=None, executable_mode=0o755, extra=True, link=False):
    executable = f'synthetic executable {version}\n'.encode() if executable is None else executable
    if package is None:
        package = json.dumps({'name': pi_release.NPM_NAME, 'version': version}).encode()
    notice = f'synthetic notice {version}\n'.encode()
    buffer = io.BytesIO()
    # The gzip layer is written with a fixed time, so the same members always give the same bytes and digest: two
    # calls a second apart must not differ. Both layers close before the bytes are taken.
    with gzip.GzipFile(fileobj=buffer, mode='wb', mtime=0) as compressed, \
            tarfile.open(fileobj=compressed, mode='w:') as archive:
        directory = tarfile.TarInfo('pi')
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        archive.addfile(directory)

        def add(name, data, mode):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            info.type = tarfile.REGTYPE
            archive.addfile(info, io.BytesIO(data))

        add('pi/package.json', package, 0o644)
        add(pi_release.EXECUTABLE_NAME, executable, executable_mode)
        if extra:
            add('pi/notice.txt', notice, 0o644)
        if link:
            info = tarfile.TarInfo('pi/alias')
            info.type = tarfile.SYMTYPE
            info.linkname = pi_release.EXECUTABLE_NAME
            archive.addfile(info)
    files = {
        'pi/package.json': (0o400, hashlib.sha256(package).digest()),
        pi_release.EXECUTABLE_NAME: (0o500 if executable_mode & 0o111 else 0o400, hashlib.sha256(executable).digest()),
    }
    if extra:
        files['pi/notice.txt'] = (0o400, hashlib.sha256(notice).digest())
    bundle = reference_manifest(pi_release.EXECUTABLE_NAME, files, {'pi'})
    return buffer.getvalue(), hashlib.sha256(executable).hexdigest(), bundle


def candidate(version, **overrides):
    body, executable, bundle = _pack(version)
    listed = hashlib.sha256(body).hexdigest()
    fields = dict(
        version=version,
        archive_name=pi_release.ARCHIVE_NAME,
        archive_body=body,
        digest_url=pi_release.publisher_url(version),
        listed_sha256=listed,
        checksum_sha256=listed,
        npm_name=pi_release.NPM_NAME,
        npm_version=version,
        signature=Evidence(CONFIRMED_ABSENT, version, listed),
        attestation=Evidence(CONFIRMED_ABSENT, version, listed),
    )
    fields.update(overrides)
    built = pi_release.Candidate(**fields)
    return built, executable, bundle


@pytest.mark.parametrize('version', VERSIONS)
def test_identities_come_from_the_archive_and_absence_is_bound_to_it(version):
    built, executable, bundle = candidate(version)
    receipt = pi_release.verify(built)
    assert receipt.offline_checked and receipt.reason == OFFLINE_CHECKED
    assert receipt.anchor == 'publisher-https-digest'
    assert receipt.limitation == LIMITATION == 'TLS only; cooling and digest recheck not checked here'
    assert receipt.publisher_signature_verified is False and receipt.release_admitted is False
    assert receipt.executable_sha256 == executable
    assert receipt.bundle_sha256 == bundle
    assert receipt.bundle_sha256 == pi_release.manifest_digest(
        pi_release.EXECUTABLE_NAME,
        {pi_release.EXECUTABLE_NAME: (0o500, hashlib.sha256(f'synthetic executable {version}\n'.encode()).digest()),
         'pi/package.json': (0o400, hashlib.sha256(json.dumps({'name': pi_release.NPM_NAME, 'version': version}).encode()).digest()),
         'pi/notice.txt': (0o400, hashlib.sha256(f'synthetic notice {version}\n'.encode()).digest())},
        {'pi'})
    assert len({receipt.archive_sha256, receipt.bundle_sha256, receipt.executable_sha256}) == 3
    other, other_executable, other_bundle = candidate('9.9.9' if version == '1.7.0' else '1.7.0')
    other_receipt = pi_release.verify(other)
    assert other_receipt.offline_checked
    assert other_receipt.archive_sha256 != receipt.archive_sha256
    assert other_receipt.bundle_sha256 != receipt.bundle_sha256
    assert other_receipt.executable_sha256 != receipt.executable_sha256
    assert other_executable != executable and other_bundle != bundle


@pytest.mark.parametrize('version', VERSIONS)
def test_a_supplied_hash_must_match_the_derived_identity(version):
    built, executable, bundle = candidate(version)
    matched = pi_release.verify(candidate(version, bundle_sha256=bundle, executable_sha256=executable)[0])
    assert matched.offline_checked and matched.bundle_sha256 == bundle and matched.executable_sha256 == executable
    distinct = 'ab' * 32
    assert distinct not in (built.listed_sha256, bundle, executable)
    for field in ('bundle_sha256', 'executable_sha256'):
        receipt = pi_release.verify(candidate(version, **{field: distinct})[0])
        assert receipt.offline_checked is False and receipt.limitation is None
        assert receipt.bundle_sha256 == bundle and receipt.executable_sha256 == executable
        assert receipt.publisher_signature_verified is False


def test_supplied_verified_evidence_is_not_publisher_signature_verification():
    built, _, _ = candidate('1.7.0')
    signature = Evidence(pi_release.VERIFIED, '1.7.0', built.listed_sha256)
    attestation = Evidence(pi_release.VERIFIED, '1.7.0', built.listed_sha256)
    both = pi_release.verify(candidate('1.7.0', signature=signature, attestation=attestation)[0])
    one = pi_release.verify(candidate('1.7.0', signature=signature)[0])
    attested = pi_release.verify(candidate('1.7.0', attestation=attestation)[0])
    assert both.offline_checked is False and one.offline_checked is False and attested.offline_checked is False
    assert both.anchor is None and both.limitation is None
    assert both.publisher_signature_verified is False and both.release_admitted is False
    assert both.reason == 'signature appeared where it was absent'
    assert attested.reason == 'attestation appeared where it was absent'
    assert one.signature == 'supplied-verified' and one.attestation == CONFIRMED_ABSENT


def test_absence_and_verified_labels_must_name_this_archive_and_version():
    built, _, _ = candidate('1.7.0')
    other, _, _ = candidate('0.79.0')
    cases = [
        Evidence(CONFIRMED_ABSENT),
        Evidence(CONFIRMED_ABSENT, '1.7.0', None),
        Evidence(CONFIRMED_ABSENT, '0.79.0', built.listed_sha256),
        Evidence(CONFIRMED_ABSENT, '1.7.0', other.listed_sha256),
        Evidence(pi_release.VERIFIED),
        Evidence(pi_release.VERIFIED, '0.79.0', built.listed_sha256),
        Evidence(pi_release.VERIFIED, '1.7.0', 'cd' * 32),
    ]
    for evidence in cases:
        receipt = pi_release.verify(candidate('1.7.0', signature=evidence)[0])
        assert receipt.offline_checked is False and receipt.limitation is None
        assert receipt.publisher_signature_verified is False
        assert receipt.signature in (pi_release.MISMATCHED, 'unreadable')


@pytest.mark.parametrize('state', (UNKNOWN, pi_release.UNAVAILABLE, FAILED))
@pytest.mark.parametrize('field', ('signature', 'attestation'))
def test_unknown_unavailable_or_failed_evidence_holds(state, field):
    built, _, _ = candidate('1.7.0')
    other = 'attestation' if field == 'signature' else 'signature'
    receipt = pi_release.verify(candidate('1.7.0', **{
        field: Evidence(state, '1.7.0', built.listed_sha256),
        other: Evidence(CONFIRMED_ABSENT, '1.7.0', built.listed_sha256),
    })[0])
    assert receipt.offline_checked is False and receipt.anchor is None and receipt.limitation is None
    assert getattr(receipt, field) == state
    assert receipt.archive_sha256 == built.listed_sha256


def _rebound(version, body):
    digest = hashlib.sha256(body).hexdigest()
    label = Evidence(CONFIRMED_ABSENT, version, digest)
    return candidate(version, archive_body=body, listed_sha256=digest, checksum_sha256=digest,
                     signature=label, attestation=label)[0]


def test_missing_or_unreadable_observations_do_not_raise_or_admit():
    without_entry = io.BytesIO()
    with gzip.GzipFile(fileobj=without_entry, mode='wb', mtime=0) as compressed, \
            tarfile.open(fileobj=compressed, mode='w:') as archive:
        info = tarfile.TarInfo('pi/package.json')
        raw = b'{"name":"@earendil-works/pi-coding-agent","version":"1.7.0"}'
        info.size = len(raw)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(raw))
    observations = [
        candidate('1.7.0', archive_body=None)[0],
        _rebound('1.7.0', b'not-a-gzip'),
        _rebound('1.7.0', _pack('1.7.0', link=True)[0]),
        _rebound('1.7.0', _pack('1.7.0', executable_mode=0o644)[0]),
        _rebound('1.7.0', without_entry.getvalue()),
        _rebound('1.7.0', _pack('1.7.0', package=b'not-json')[0]),
        candidate('1.7.0', signature=Evidence(CONFIRMED_ABSENT), attestation=1)[0],
    ]
    for item in observations:
        receipt = pi_release.verify(item)
        assert receipt.offline_checked is False and receipt.limitation is None
        assert receipt.publisher_signature_verified is False


def test_an_asset_list_notes_and_npm_integrity_do_not_prove_absence():
    built, _, _ = candidate('1.7.0')
    listed = pi_release.verify(candidate(
        '1.7.0', signature=Evidence(UNKNOWN), attestation=Evidence(UNKNOWN),
        asset_names=(pi_release.ARCHIVE_NAME, 'SHA256SUMS'),
        release_notes='synthetic notes', checksum_sha256=built.listed_sha256,
        npm_integrity='sha512-synthetic')[0])
    assert listed.offline_checked is False and listed.signature == UNKNOWN and listed.limitation is None
    bare = pi_release.Candidate(
        '1.7.0', pi_release.ARCHIVE_NAME, built.archive_body, built.digest_url, built.listed_sha256,
        pi_release.NPM_NAME, '1.7.0', checksum_sha256=built.listed_sha256)
    omitted = pi_release.verify(bare)
    assert omitted.offline_checked is False and omitted.signature == UNKNOWN and omitted.attestation == UNKNOWN


def test_npm_fields_only_corroborate_the_package_inside_the_archive():
    first = pi_release.verify(candidate('0.79.0', npm_integrity='sha512-one')[0])
    second = pi_release.verify(candidate('0.79.0', npm_integrity='sha512-two')[0])
    assert first == second and first.offline_checked and first.limitation == LIMITATION
    disagree = pi_release.verify(candidate('0.79.0', npm_name='pi-coding-agent')[0])
    wrong_version = pi_release.verify(candidate('0.79.0', npm_version='1.7.0')[0])
    assert disagree.offline_checked is False and wrong_version.offline_checked is False
    assert disagree.limitation is None and wrong_version.limitation is None


@pytest.mark.parametrize('url', (
    'https://example.com/earendil-works/pi/releases/download/v1.7.0/pi-linux-x64.tar.gz',
    'http://github.com/earendil-works/pi/releases/download/v1.7.0/pi-linux-x64.tar.gz',
    'https://github.com/other/pi/releases/download/v1.7.0/pi-linux-x64.tar.gz',
    'https://github.com/earendil-works/pi/releases/download/v0.79.0/pi-linux-x64.tar.gz',
))
def test_a_foreign_digest_url_holds(url):
    receipt = pi_release.verify(candidate('1.7.0', digest_url=url)[0])
    assert receipt.offline_checked is False and receipt.reason == 'digest url' and receipt.limitation is None


def test_draft_prerelease_and_a_disagreeing_digest_or_checksum_hold():
    built, _, _ = candidate('1.7.0')
    digest = pi_release.verify(candidate('1.7.0', listed_sha256='ab' * 32)[0])
    checksum = pi_release.verify(candidate('1.7.0', checksum_sha256='cd' * 32)[0])
    draft = pi_release.verify(candidate('1.7.0', draft=True)[0])
    prerelease = pi_release.verify(candidate('1.7.0', prerelease=True)[0])
    empty = pi_release.verify(candidate('1.7.0', archive_body=b'')[0])
    assert built.listed_sha256 != 'ab' * 32
    assert all(receipt.offline_checked is False and receipt.limitation is None
               for receipt in (digest, checksum, draft, prerelease, empty))
    assert checksum.reason == 'archive digest'


def _bad_archive(kind):
    """One small gzip whose members exercise a single hold. Nothing is written or run."""
    version = '1.7.0'
    executable = b'synthetic executable 1.7.0\n'
    package = json.dumps({'name': pi_release.NPM_NAME, 'version': '0.79.0' if kind == 'version' else version}).encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        def add(name, data=b'', mode=0o644, member_type=tarfile.REGTYPE, linkname=''):
            info = tarfile.TarInfo(name)
            info.type = member_type
            info.mode = mode
            info.linkname = linkname
            if member_type in (tarfile.CHRTYPE, tarfile.BLKTYPE):
                info.devmajor, info.devminor = 1, 3
            if member_type in (tarfile.REGTYPE, tarfile.AREGTYPE):
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            else:
                archive.addfile(info)

        add('pi', member_type=tarfile.DIRTYPE, mode=0o755)
        if kind != 'missing':
            mode = 0o4755 if kind == 'setuid' else 0o2755 if kind == 'setgid' else 0o755
            add(pi_release.EXECUTABLE_NAME, executable, mode)
            if kind == 'duplicate':
                add(pi_release.EXECUTABLE_NAME, b'other copy\n', 0o755)
        add('pi/package.json', package)
        if kind == 'link':
            add('pi/alias', member_type=tarfile.SYMTYPE, linkname=pi_release.EXECUTABLE_NAME)
        elif kind == 'device':
            add('pi/device', member_type=tarfile.CHRTYPE)
        elif kind == 'fifo':
            add('pi/fifo', member_type=tarfile.FIFOTYPE)
        elif kind == 'dotdot':
            add('pi/../outside', b'x')
        elif kind == 'absolute':
            add('/tmp/outside', b'x')
        elif kind == 'outside':
            add('other/file', b'x')
        elif kind == 'oversized':
            for number in range(5):
                add(f'pi/pad{number}', b'x' * 3000)
    return buffer.getvalue()


@pytest.mark.parametrize('kind', (
    'link', 'device', 'fifo', 'setuid', 'setgid', 'dotdot', 'absolute', 'outside',
    'duplicate', 'missing', 'oversized', 'version',
))
def test_each_forbidden_member_or_version_holds_without_raising(kind, monkeypatch):
    if kind == 'oversized':
        monkeypatch.setattr(pi_release, '_MAX_TOTAL', 1024)
    receipt = pi_release.verify(_rebound('1.7.0', _bad_archive(kind)))
    assert receipt.offline_checked is False and receipt.limitation is None
    assert receipt.release_admitted is False and receipt.publisher_signature_verified is False


def test_digests_are_required_and_compared_before_decompression():
    body = b'not-a-gzip-archive'
    digest = hashlib.sha256(body).hexdigest()
    wrong = 'ab' * 32
    other = 'cd' * 32
    mismatched = pi_release.verify(_rebound('1.7.0', body))
    # The body is not gzip. A digest mismatch must hold before that is opened.
    wrong_both = pi_release.verify(candidate(
        '1.7.0', archive_body=body, listed_sha256=wrong, checksum_sha256=wrong)[0])
    disagree = pi_release.verify(candidate(
        '1.7.0', archive_body=body, listed_sha256=digest, checksum_sha256=other)[0])
    missing_sums = pi_release.verify(candidate(
        '1.7.0', archive_body=body, listed_sha256=digest, checksum_sha256=None)[0])
    missing_api = pi_release.verify(candidate(
        '1.7.0', archive_body=body, listed_sha256=None, checksum_sha256=digest)[0])
    assert wrong_both.reason == disagree.reason == 'archive digest'
    assert missing_sums.reason == missing_api.reason == 'digest missing'
    assert mismatched.reason == 'archive unreadable'
    for receipt in (wrong_both, disagree, missing_sums, missing_api, mismatched):
        assert receipt.offline_checked is False and receipt.limitation is None and receipt.release_admitted is False


MEASURED_NAMES = (
    'pi',
    'pi/pi',
    'pi/package.json',
    'pi/native/linux/prebuilds/linux-x64/linux-platform-x11.node',
    'pi/examples/extensions/doom-overlay/doom/build/doom.wasm',
    'pi/examples/extensions/doom-overlay/doom/build.sh',
    'pi/examples/extensions/with-deps/.gitignore',
    'pi/examples/extensions/custom-provider-gitlab-duo/.gitignore',
    'pi/examples/extensions/doom-overlay/.gitignore',
    'pi/examples/extensions/gondolin/.gitignore',
    'pi/examples/extensions/custom-provider-anthropic/.gitignore',
)

LAYOUT = (
    ('pi/pi', b'synthetic pi\n', 0o755),
    ('pi/native/linux/prebuilds/linux-x64/linux-platform-x11.node', b'node\n', 0o755),
    ('pi/examples/extensions/doom-overlay/doom/build/doom.wasm', b'wasm\n', 0o755),
    ('pi/examples/extensions/doom-overlay/doom/build.sh', b'script\n', 0o755),
    ('pi/examples/extensions/with-deps/.gitignore', b'deps\n', 0o644),
    ('pi/examples/extensions/custom-provider-gitlab-duo/.gitignore', b'gitlab\n', 0o644),
    ('pi/examples/extensions/doom-overlay/.gitignore', b'doom\n', 0o644),
    ('pi/examples/extensions/gondolin/.gitignore', b'gondolin\n', 0o644),
    ('pi/examples/extensions/custom-provider-anthropic/.gitignore', b'anthropic\n', 0o644),
)


def _parents(path):
    found = set()
    parent = path.rpartition('/')[0]
    while parent:
        found.add(parent)
        parent = parent.rpartition('/')[0]
    return found


def _layout(version, *, executable=None):
    package = json.dumps({'name': pi_release.NPM_NAME, 'version': version}).encode()
    rows = [('pi/package.json', package, 0o644)]
    for name, data, mode in LAYOUT:
        rows.append((name, executable if name == 'pi/pi' and executable is not None else data, mode))
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        directory = tarfile.TarInfo('pi')
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        archive.addfile(directory)
        for name, data, mode in rows:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            info.type = tarfile.REGTYPE
            archive.addfile(info, io.BytesIO(data))
    files = {name: (0o500 if mode & 0o111 else 0o400, hashlib.sha256(data).digest()) for name, data, mode in rows}
    directories = {'pi'}
    for name, _, _ in rows:
        directories.update(_parents(name))
    return buffer.getvalue(), files, directories, package


def test_measured_bounds_fit_the_saved_listing_and_stay_finite():
    assert pi_release.MEASURED_ARCHIVE_BYTES == 59_006_255
    assert pi_release.MEASURED_MEMBER_BYTES == 123_459_760
    assert pi_release.MEASURED_STREAM_BYTES == 131_235_840
    assert pi_release.MEASURED_ENTRIES == 234
    assert pi_release.MEASURED_PACKAGE_BYTES == 3969
    assert pi_release._MAX_ARCHIVE == min(4 * 59_006_255, 256 * 1024 * 1024) < 256 * 1024 * 1024
    assert pi_release._MAX_MEMBER == 4 * 123_459_760 > pi_release.MEASURED_MEMBER_BYTES
    assert pi_release._MAX_TOTAL == 4 * 131_235_840 > pi_release.MEASURED_STREAM_BYTES
    assert pi_release._MAX_ENTRIES == 4 * 234 > pi_release.MEASURED_ENTRIES
    assert pi_release.MEASURED_ARCHIVE_BYTES < pi_release._MAX_ARCHIVE
    assert pi_release.MEASURED_PACKAGE_BYTES < pi_release._MAX_METADATA < pi_release._MAX_MEMBER


def test_saved_member_names_fit_and_traversal_does_not():
    for name in MEASURED_NAMES:
        assert pi_release._inside_pi(name)
    for name in ('../outside', '/tmp/outside', 'other/file', 'pi/../pi', 'pi/./pi', '.', '..'):
        assert pi_release._inside_pi(name) is False


def test_the_measured_layout_matches_the_bundle_convention():
    body, files, directories, _ = _layout('1.7.0')
    receipt = pi_release.verify(_rebound('1.7.0', body))
    assert receipt.offline_checked and receipt.reason == OFFLINE_CHECKED
    assert receipt.release_admitted is False and receipt.limitation == LIMITATION
    assert receipt.executable_sha256 == hashlib.sha256(b'synthetic pi\n').hexdigest()
    assert receipt.bundle_sha256 == reference_manifest(pi_release.EXECUTABLE_NAME, files, directories)
    assert receipt.bundle_sha256 == pi_release.manifest_digest(
        pi_release.EXECUTABLE_NAME, files, directories)


def test_a_member_larger_than_one_chunk_is_hashed_in_blocks():
    payload = b'y' * (pi_release._CHUNK + 7)
    body, files, directories, _ = _layout('1.7.0', executable=payload)
    receipt = pi_release.verify(_rebound('1.7.0', body))
    assert receipt.offline_checked and receipt.reason == OFFLINE_CHECKED
    assert receipt.executable_sha256 == hashlib.sha256(payload).hexdigest()
    assert receipt.bundle_sha256 == reference_manifest(pi_release.EXECUTABLE_NAME, files, directories)


def test_one_byte_over_each_cap_holds(monkeypatch):
    body, _, _, package = _layout('1.7.0')
    stream = len(gzip.decompress(body))
    members = 1 + 1 + len(LAYOUT)  # the pi directory, package.json, and the layout rows
    largest = max(len(package), *(len(data) for _, data, _ in LAYOUT))

    def check(cap, value, passes):
        monkeypatch.setattr(pi_release, cap, value)
        receipt = pi_release.verify(_rebound('1.7.0', body))
        assert receipt.release_admitted is False
        assert receipt.offline_checked is passes
        if passes:
            assert receipt.reason == OFFLINE_CHECKED
        else:
            assert receipt.limitation is None

    check('_MAX_ARCHIVE', len(body), True)
    check('_MAX_ARCHIVE', len(body) - 1, False)
    monkeypatch.setattr(pi_release, '_MAX_ARCHIVE', len(body))
    check('_MAX_TOTAL', stream, True)
    check('_MAX_TOTAL', stream - 1, False)
    monkeypatch.setattr(pi_release, '_MAX_TOTAL', stream)
    check('_MAX_ENTRIES', members, True)
    check('_MAX_ENTRIES', members - 1, False)
    monkeypatch.setattr(pi_release, '_MAX_ENTRIES', members)
    check('_MAX_MEMBER', largest, True)
    check('_MAX_MEMBER', largest - 1, False)
    monkeypatch.setattr(pi_release, '_MAX_MEMBER', largest)
    check('_MAX_METADATA', len(package), True)
    check('_MAX_METADATA', len(package) - 1, False)


def test_a_declared_member_over_the_real_cap_holds_without_its_body():
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode='wb') as compressed:
        info = tarfile.TarInfo(pi_release.EXECUTABLE_NAME)
        info.size = pi_release._MAX_MEMBER + 1
        info.mode = 0o755
        info.type = tarfile.REGTYPE
        compressed.write(info.tobuf())
    receipt = pi_release.verify(_rebound('1.7.0', buffer.getvalue()))
    assert receipt.offline_checked is False and receipt.release_admitted is False
    assert receipt.limitation is None


@pytest.mark.parametrize('evidence', (
    [],
    {},
    {'state': pi_release.VERIFIED},
    Evidence([]),
    Evidence({}),
    Evidence(['confirmed-absent']),
    Evidence({'verified': True}),
    Evidence(CONFIRMED_ABSENT, ['1.7.0'], {'digest': True}),
    Evidence(pi_release.VERIFIED, {'version': '1.7.0'}, ['cd' * 32]),
))
@pytest.mark.parametrize('field', ('signature', 'attestation'))
def test_malformed_evidence_lists_and_maps_hold_without_raising(evidence, field):
    receipt = pi_release.verify(candidate('1.7.0', **{field: evidence})[0])
    assert receipt.offline_checked is False and receipt.release_admitted is False
    assert receipt.publisher_signature_verified is False and receipt.limitation is None


def test_the_check_is_not_a_pin_a_route_or_a_rehearsal():
    assert 'pi' not in release_sources.NAMES
    assert 'pi' not in release_sources.REHEARSALS
    assert release_sources.rehearsal('pi') is None
    assert release_sources.rollout('pi') is None
    assert supports_program_pin(PiHarness()) is False
    assert 'pi_release' not in Path(release_sources.__file__).read_text(encoding='utf-8')
    assert pi_release.PUBLISHER_SIGNATURE_VERIFIED is False
