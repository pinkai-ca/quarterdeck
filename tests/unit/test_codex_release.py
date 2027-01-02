"""Generated Codex packages, signing certificates, bundles and a stand-in verifier: no download, no sign-in.

Every certificate, bundle, archive and verifier here is made by the test. Tampered and forged ones prove the
refusals; none is a real publisher artifact and nothing reaches the network or a provider.
"""

from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

from quarterdeck import daily_live, disposable_lease, program_bundle, release_discovery, release_qualification
from quarterdeck import ship as shipmod
from quarterdeck.harness import codex_cases, codex_release as codex, codex_signature as signing
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.codex_program import PinnedCodex
from quarterdeck.ship import ProgramPinError, ShipError, load, program_adapter
from tests.unit.private_server_stand_in import answer

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

TODAY = datetime(2030, 1, 1, 16, tzinfo=UTC)
TOMORROW = TODAY + timedelta(days=1)
STABLE, NEWER, TARGET = '0.166.0', '0.177.1', 'x86_64-unknown-linux-musl'


# ---- generated certificates and bundles ----------------------------------------------------------------------


def der(tag, body):
    size = len(body)
    length = bytes([size]) if size < 0x80 else bytes([0x80 | (size.bit_length() + 7) // 8]) + size.to_bytes(
        (size.bit_length() + 7) // 8, 'big')
    return bytes([tag]) + length + body


def sequence(*items):
    return der(0x30, b''.join(items))


def oid(dotted):
    first, second, *rest = map(int, dotted.split('.'))
    out = bytearray([40 * first + second])
    for value in rest:
        chunk = [value & 0x7f]
        value >>= 7
        while value:
            chunk.append(0x80 | value & 0x7f)
            value >>= 7
        out += bytes(reversed(chunk))
    return der(0x06, bytes(out))


def utf8(text):
    return der(0x0c, text.encode())


CT_LOG = 'd2' * 32
REKOR_LOG = 'c0' * 32


def sct_list(*logs):
    items = b''.join(len(sct).to_bytes(2, 'big') + sct for sct in (
        b'\0' + bytes.fromhex(log) + b'\0' * 8 + b'\0\0' + b'\x04\x03' + b'\0\x02sg' for log in logs))
    return der(0x04, len(items).to_bytes(2, 'big') + items)


def certificate(version=NEWER, **override):
    """A DER certificate carrying Fulcio's GitHub Actions extensions; the signature bytes are not a signature."""
    identity = signing.identity(version)
    values = {
        signing.SCT_LIST: override.pop('sct', sct_list(CT_LOG)),
        signing.SUBJECT_ALTERNATIVE_NAME: sequence(der(0x86, override.pop('san', identity).encode())),
        signing.ISSUER_V1: override.pop('issuer_v1', signing.ISSUER).encode(),
        signing.ISSUER_V2: utf8(override.pop('issuer', signing.ISSUER)),
        signing.BUILD_SIGNER: utf8(override.pop('signer', identity)),
        signing.SOURCE_REPOSITORY: utf8(override.pop('repository', signing.REPOSITORY)),
        signing.SOURCE_REF: utf8(override.pop('ref', f'refs/tags/rust-v{version}')),
    }
    for name in override.pop('drop', ()):
        values.pop(name)
    assert not override
    extensions = sequence(*(sequence(oid(name), der(0x04, value)) for name, value in values.items()))
    algorithm = sequence(oid('1.2.840.10045.4.3.3'))
    tbs = sequence(der(0xa0, der(0x02, b'\x02')), der(0x02, b'\x01'), algorithm, sequence(), sequence(), sequence(),
                   sequence(), der(0xa3, extensions))
    return sequence(tbs, algorithm, der(0x03, b'\x00generated'))


def b64(raw):
    return base64.b64encode(raw).decode()


def pem(raw):
    lines = [b64(raw)[i:i + 64] for i in range(0, len(b64(raw)), 64)]
    return ('-----BEGIN CERTIFICATE-----\n' + '\n'.join(lines) + '\n-----END CERTIFICATE-----\n').encode()


def bundle(archive_sha256, version=NEWER, *, cert=None, body=None, **top):
    cert_field = b64(pem(cert if cert is not None else certificate(version)))
    signed = b64(b'generated-signature')
    entry = {'apiVersion': '0.0.1', 'kind': 'hashedrekord', 'spec': {
        'data': {'hash': {'algorithm': 'sha256', 'value': archive_sha256}},
        'signature': {'content': signed, 'publicKey': {'content': cert_field}}}}
    if body is not None:
        body(entry)
    value = {'base64Signature': signed, 'cert': cert_field, 'rekorBundle': {
        'SignedEntryTimestamp': b64(b'generated-promise'),
        'Payload': {'body': b64(json.dumps(entry).encode()), 'integratedTime': 1893513600, 'logIndex': 7,
                    'logID': 'c0' * 32}}}
    value.update(top)
    return {key: item for key, item in value.items() if item is not None}


def encoded(value):
    return json.dumps(value).encode()


ARCHIVE_SHA = hashlib.sha256(b'generated archive').hexdigest()


def test_the_exact_release_identity_is_read_from_the_bundle():
    signed = signing.statement(encoded(bundle(ARCHIVE_SHA)), ARCHIVE_SHA, NEWER)
    assert signed.identity == ('https://github.com/openai/codex/.github/workflows/rust-release.yml'
                               '@refs/tags/rust-v0.177.1')
    assert signed.issuer == 'https://token.actions.githubusercontent.com'
    assert (signed.log_index, signed.log_id, signed.sct_logs) == (7, REKOR_LOG, (CT_LOG,))


TAMPERED = {
    'another tag': lambda: bundle(ARCHIVE_SHA, cert=certificate(san=signing.identity('0.177.0'))),
    'another workflow': lambda: bundle(ARCHIVE_SHA, cert=certificate(
        san=f'{signing.REPOSITORY}/.github/workflows/other.yml@refs/tags/rust-v{NEWER}')),
    'another repository': lambda: bundle(ARCHIVE_SHA, cert=certificate(repository='https://github.com/forked/codex')),
    'another ref': lambda: bundle(ARCHIVE_SHA, cert=certificate(ref='refs/heads/main')),
    'another issuer': lambda: bundle(ARCHIVE_SHA, cert=certificate(issuer='https://accounts.example.invalid')),
    'another legacy issuer': lambda: bundle(ARCHIVE_SHA, cert=certificate(issuer_v1='https://accounts.example.invalid')),
    'another build signer': lambda: bundle(ARCHIVE_SHA, cert=certificate(signer=signing.identity('0.1.0'))),
    'no issuer': lambda: bundle(ARCHIVE_SHA, cert=certificate(drop=(signing.ISSUER_V2,))),
    'no source ref': lambda: bundle(ARCHIVE_SHA, cert=certificate(drop=(signing.SOURCE_REF,))),
    'no CT timestamp': lambda: bundle(ARCHIVE_SHA, cert=certificate(drop=(signing.SCT_LIST,))),
    'a malformed CT timestamp': lambda: bundle(ARCHIVE_SHA, cert=certificate(sct=der(0x04, b'\0\x05abc'))),
    'no log entry': lambda: bundle(ARCHIVE_SHA, rekorBundle=None),
    'log entry for another archive': lambda: bundle(ARCHIVE_SHA, body=lambda entry: entry['spec']['data'].update(
        hash={'algorithm': 'sha256', 'value': '0' * 64})),
    'log entry for another signature': lambda: bundle(ARCHIVE_SHA, body=lambda entry: entry['spec']['signature'].update(
        content=b64(b'other'))),
    'log entry for another certificate': lambda: bundle(ARCHIVE_SHA, body=lambda entry: entry['spec']['signature'].update(
        publicKey={'content': b64(pem(certificate(version='0.1.0')))})),
    'log entry of another kind': lambda: bundle(ARCHIVE_SHA, body=lambda entry: entry.update(kind='intoto')),
    'an unknown field': lambda: bundle(ARCHIVE_SHA, extra='generated'),
    'a new bundle format': lambda: {'mediaType': 'application/vnd.dev.sigstore.bundle.v0.3+json'},
}


@pytest.mark.parametrize('defect', TAMPERED)
def test_a_forged_or_tampered_bundle_is_refused_before_the_verifier_runs(defect):
    with pytest.raises(signing.Refused):
        signing.statement(encoded(TAMPERED[defect]()), ARCHIVE_SHA, NEWER)


def test_an_archive_signed_for_another_release_or_bytes_is_refused():
    with pytest.raises(signing.Refused):
        signing.statement(encoded(bundle(ARCHIVE_SHA)), ARCHIVE_SHA, '0.177.0')
    with pytest.raises(signing.Refused):
        signing.statement(encoded(bundle(ARCHIVE_SHA)), hashlib.sha256(b'other').hexdigest(), NEWER)


def test_duplicate_and_oversized_bundles_are_refused():
    duplicated = encoded(bundle(ARCHIVE_SHA))[:-1] + b', "cert": "x"}'
    with pytest.raises(signing.Refused):
        signing.statement(duplicated, ARCHIVE_SHA, NEWER)
    with pytest.raises(signing.Refused):
        signing.statement(b' ' * (signing.BUNDLE_BYTES + 1), ARCHIVE_SHA, NEWER)


# ---- the declared verifier ------------------------------------------------------------------------------------


def stand_in_verifier(programs, log, *, status=0, version='v3.1.4', said=None):
    """A generated cosign, run as a real child process: it records each start, its arguments, environment and folder,
    opens every file it is given (the bundle, the archive and the three key files), as cosign does, and answers with
    the given status. A file it cannot open refuses as cosign does; ``said`` is written to its error stream."""
    script = programs / 'cosign-v3.1.4'
    for name in ('cosign-v3.1.4', 'sigstore-trusted-root.json'):
        (programs / name).unlink(missing_ok=True)  # each stand-in replaces the last
    if said is not None:
        Path(f'{log}.said').write_bytes(said)
    script.write_text(f'''#!/bin/sh
printf '%s\\n' "$1" >> {log}.starts
if [ "$1" = version ]; then printf '{{"gitVersion":"{version}"}}\\n'; exit 0; fi
printf '%s\\n' "$@" > {log}
env > {log}.env
pwd > {log}.cwd
bundle=; previous=
for argument in "$@"; do [ "$previous" = --bundle ] && bundle=$argument; previous=$argument; done
for input in "$bundle" "$previous" "$SIGSTORE_ROOT_FILE" "$SIGSTORE_REKOR_PUBLIC_KEY" "$SIGSTORE_CT_LOG_PUBLIC_KEY_FILE"
do
  cat -- "$input" > /dev/null 2>&1 || {{ printf 'Error: open %s: cannot open\\n' "$input" >&2; exit 1; }}
done
{f'cat {log}.said >&2' if said is not None else ''}
exit {status}
''')
    script.chmod(0o500)
    root = programs / 'sigstore-trusted-root.json'
    root.write_bytes(trust_root())
    root.chmod(0o400)
    return signing.Verifier(script, hashlib.sha256(script.read_bytes()).hexdigest(), root,
                            hashlib.sha256(root.read_bytes()).hexdigest())


def trust_root(**changes):
    """A generated Sigstore trust root: one Fulcio chain, two Rekor keys and two CT keys, made-up key bytes."""
    log = lambda log_id, key, start, end=None: {
        'baseUrl': 'https://log.example.invalid', 'hashAlgorithm': 'SHA2_256',
        'publicKey': {'rawBytes': b64(key), 'keyDetails': 'PKIX_ECDSA_P256_SHA_256',
                      'validFor': {'start': start, **({'end': end} if end else {})}},
        'logId': {'keyId': b64(bytes.fromhex(log_id))}}
    value = {
        'mediaType': 'application/vnd.dev.sigstore.trustedroot+json;version=0.1',
        'tlogs': [log(REKOR_LOG, b'rekor key', '2021-01-12T11:53:27Z'), log('aa' * 32, b'other rekor', '2021-01-01T00:00:00Z')],
        'ctlogs': [log(CT_LOG, b'ct key', '2022-10-20T00:00:00Z'), log('bb' * 32, b'old ct', '2021-03-14T00:00:00Z',
                                                                       '2022-10-31T00:00:00Z')],
        'certificateAuthorities': [
            {'uri': 'https://fulcio.example.invalid', 'certChain': {'certificates': [
                {'rawBytes': b64(b'intermediate')}, {'rawBytes': b64(b'root')}]},
             'validFor': {'start': '2022-04-13T20:06:15Z'}},
            {'uri': 'https://fulcio.example.invalid', 'certChain': {'certificates': [{'rawBytes': b64(b'expired')}]},
             'validFor': {'start': '2021-03-07T03:20:29Z', 'end': '2022-12-31T23:59:59.999Z'}},
        ],
        'timestampAuthorities': [],
    }
    for name, change in changes.items():
        change(value)
    return json.dumps(value).encode()


OFFLINE_FRAME = signing.offline_frame  # the real frame, kept before the autouse fixture widens it for the stand-in


def namespaces_allowed() -> bool:
    """A network-less frame can be made here: not inside a jail whose profile denies a second bubblewrap."""
    try:
        return subprocess.run(['bwrap', '--ro-bind', '/', '/', '--unshare-net', 'true'], capture_output=True,
                              timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


FRAMES = namespaces_allowed()


def with_system(framed, *extra):
    """The frame with the system folders a generated shell stand-in needs (the real cosign is static and needs none),
    and any EXTRA arguments, before the program itself."""
    system = ['--ro-bind', '/usr', '/usr']
    for name in ('/bin', '/sbin', '/lib', '/lib64'):
        if os.path.islink(name):
            system += ['--symlink', os.readlink(name), name]
        elif os.path.exists(name):
            system += ['--ro-bind', name, name]
    at = framed.index('--')
    return framed[:at] + system + list(extra) + framed[at:]


@pytest.fixture(autouse=True)
def stand_in_log_frame(monkeypatch, tmp_path):
    """The real network-less frame, with this test's own folder writable too, where the stand-in cosign keeps its
    log; everything else of the frame is as it runs in the ship. Where no namespace can be made here, the stand-in
    runs unframed, and the frame's own tests are skipped."""
    def frame(argv, home, **options):
        if not FRAMES:
            return list(argv)
        return with_system(OFFLINE_FRAME(argv, home, **options), '--bind', str(tmp_path), str(tmp_path))
    monkeypatch.setattr(signing, 'offline_frame', frame)


@pytest.fixture
def programs(tmp_path):
    folder = tmp_path / 'runtime/programs'
    folder.mkdir(parents=True, mode=0o700)
    folder.chmod(0o700)
    return folder


def verify(tmp_path, verifier, named=None, **options):
    """Verify from a held scratch folder, as the release path does: written through its descriptor, named by path."""
    scratch = tmp_path / 'scratch'
    scratch.mkdir(mode=0o700)
    with release_discovery.directory(scratch, 0o700) as held:
        (held.path / 'a.sigstore').write_bytes(b'{}')
        (held.path / 'a.tar.zst').write_bytes(b'archive')
        signed = signing.statement(encoded(bundle(ARCHIVE_SHA)), ARCHIVE_SHA, NEWER)
        folder = signing.Scratch(held.fd, scratch if named is None else named(held))
        signing.verify(verifier, folder, 'a.sigstore', 'a.tar.zst', NEWER, signed, **options)
    return scratch


def test_the_pinned_verifier_runs_offline_with_the_exact_identity_and_trust_root(tmp_path, programs):
    log = tmp_path / 'verifier.log'
    scratch = verify(tmp_path, stand_in_verifier(programs, log))
    argv = log.read_text().splitlines()
    assert argv[:2] == ['verify-blob', '--bundle']
    flags = {flag: argv[argv.index(flag) + 1] for flag in argv if flag.startswith('--') and '=' not in flag
             and flag != '--'}
    assert flags['--certificate-identity'] == signing.identity(NEWER)
    assert flags['--certificate-oidc-issuer'] == signing.ISSUER
    assert flags['--certificate-github-workflow-repository'] == 'openai/codex'
    assert flags['--certificate-github-workflow-ref'] == 'refs/tags/rust-v0.177.1'
    assert '--offline=true' in argv and '--new-bundle-format=false' in argv
    assert '--insecure-ignore-tlog' not in ' '.join(argv) and '--trusted-root' not in argv  # refused by v3.1.4 here
    assert argv[-2:] == ['--', str(scratch / 'a.tar.zst')]
    environment = dict(line.split('=', 1) for line in Path(f'{log}.env').read_text().splitlines() if '=' in line)
    assert environment['HOME'] == str(scratch / 'verifier') and environment['PATH'] == os.defpath
    assert not {name for name in environment if 'proxy' in name.lower()}

    def pem_values(name):
        text = Path(environment[name]).read_text()
        assert Path(environment[name]).parent == scratch / 'verifier'
        return [base64.b64decode(''.join(block.split('-----')[1].split())) for block in text.split('-----BEGIN ')[1:]]

    assert pem_values('SIGSTORE_REKOR_PUBLIC_KEY') == [b'rekor key']  # the key of the log the entry names
    assert pem_values('SIGSTORE_CT_LOG_PUBLIC_KEY_FILE') == [b'ct key']  # the key of the certificate's SCT
    assert pem_values('SIGSTORE_ROOT_FILE') == [b'intermediate', b'root']  # authorities valid at the entry's time


UNTRUSTED = {
    'no key for the entry log': dict(tlogs=lambda root: root['tlogs'].pop(0)),
    'the entry log key not yet valid': dict(tlogs=lambda root: root['tlogs'][0]['publicKey']['validFor'].update(
        start='2031-01-01T00:00:00Z')),
    'the entry log key retired': dict(tlogs=lambda root: root['tlogs'][0]['publicKey']['validFor'].update(
        end='2029-01-01T00:00:00Z')),
    'no key for the CT log': dict(ctlogs=lambda root: root['ctlogs'].pop(0)),
    'no valid authority': dict(cas=lambda root: root['certificateAuthorities'][0]['validFor'].update(
        end='2029-01-01T00:00:00Z')),
    'another file': dict(kind=lambda root: root.update(mediaType='application/json')),
}


@pytest.mark.parametrize('defect', UNTRUSTED)
def test_a_trust_root_without_this_bundle_s_keys_refuses(tmp_path, programs, defect):
    log = tmp_path / 'verifier.log'
    verifier = stand_in_verifier(programs, log)
    verifier.trusted_root.chmod(0o600)
    verifier.trusted_root.write_bytes(trust_root(**UNTRUSTED[defect]))
    verifier.trusted_root.chmod(0o400)
    verifier = replace(verifier, trusted_root_sha256=hashlib.sha256(verifier.trusted_root.read_bytes()).hexdigest())
    with pytest.raises(signing.Refused, match='trust root'):
        verify(tmp_path, verifier)
    assert not log.exists()


@pytest.mark.parametrize('defect', ['fails', 'another version', 'changed verifier', 'changed trust root',
                                    'writable trust root', 'not declared'])
def test_the_verifier_refuses_and_never_falls_back(tmp_path, programs, defect):
    log = tmp_path / 'verifier.log'
    verifier = stand_in_verifier(programs, log, status=1 if defect == 'fails' else 0,
                                 version='v2.0.0' if defect == 'another version' else 'v3.1.4')
    if defect == 'changed verifier':
        verifier = replace(verifier, cosign_sha256='0' * 64)
    elif defect == 'changed trust root':
        verifier = replace(verifier, trusted_root_sha256='0' * 64)
    elif defect == 'writable trust root':
        verifier.trusted_root.chmod(0o600)
    elif defect == 'not declared':
        verifier = None
    with pytest.raises(signing.Refused):
        verify(tmp_path, verifier)
    assert defect == 'fails' or not log.exists()  # nothing verified on a verifier that is not the pinned one


def test_the_verifier_opens_its_inputs_by_ordinary_paths_from_a_held_folder(tmp_path, programs):
    """The regression: a /proc/self/fd path names the child's own descriptors, never the folder this process holds."""
    log = tmp_path / 'verifier.log'
    scratch = verify(tmp_path, stand_in_verifier(programs, log))  # the stand-in opened all five inputs
    assert Path(f'{log}.starts').read_text().split() == ['version', 'verify-blob']
    assert Path(f'{log}.cwd').read_text().strip() == str(scratch / 'verifier')
    seen = log.read_text() + Path(f'{log}.env').read_text() + Path(f'{log}.cwd').read_text()
    assert '/proc/' not in seen
    with release_discovery.directory(scratch, 0o700) as held:
        assert (held.path / 'a.tar.zst').read_bytes() == b'archive'  # this process can open its own name for it
        child = subprocess.run(['cat', '--', str(held.path / 'a.tar.zst')], capture_output=True, check=False)
        assert child.returncode != 0 and child.stdout == b''  # a child cannot


@pytest.mark.parametrize('named', ['the held descriptor path', 'another folder', 'a missing folder', 'a link to it',
                                   'a relative name'])
def test_a_folder_that_is_not_the_one_held_open_holds_before_any_start(tmp_path, programs, named, monkeypatch):
    monkeypatch.chdir(tmp_path)
    log = tmp_path / 'verifier.log'
    other = tmp_path / 'other'
    other.mkdir(mode=0o700)
    (tmp_path / 'link').symlink_to(tmp_path / 'scratch')
    names = {'the held descriptor path': lambda held: held.path, 'another folder': lambda held: other,
             'a missing folder': lambda held: tmp_path / 'gone', 'a link to it': lambda held: tmp_path / 'link',
             'a relative name': lambda held: Path('scratch')}  # the very folder, from this process's directory
    with pytest.raises(signing.Unowned):
        verify(tmp_path, stand_in_verifier(programs, log), named=names[named])
    assert not Path(f'{log}.starts').exists() and not log.exists()


def test_a_folder_replaced_after_the_version_check_holds_before_verification(tmp_path, programs):
    log = tmp_path / 'verifier.log'

    def run(argv, **options):
        answer = subprocess.run(argv, **options)
        if 'version' in argv:  # the framed start of `cosign version`
            (tmp_path / 'scratch').rename(tmp_path / 'moved')
            (tmp_path / 'scratch').mkdir(mode=0o700)
        return answer

    with pytest.raises(signing.Unowned):
        verify(tmp_path, stand_in_verifier(programs, log), run=run)
    assert Path(f'{log}.starts').read_text().split() == ['version'] and not log.exists()


def test_a_refusal_keeps_a_short_sanitized_tail_of_the_verifier_s_own_words(tmp_path, programs):
    scratch = tmp_path / 'scratch'
    said = (b'x' * 5000 + f'\x1b[31m open {scratch}/verifier/rekor.pem: '.encode() + 'caf\u00e9\tbad\n'.encode()
            + b'Error: none of the expected identities matched what was in the certificate\n')
    with pytest.raises(signing.Refused, match='did not verify') as refused:
        verify(tmp_path, stand_in_verifier(programs, tmp_path / 'verifier.log', status=1, said=said))
    detail = refused.value.detail
    assert 0 < len(detail) <= signing.DETAIL_CHARACTERS and detail.isascii() and detail.isprintable()
    assert detail.endswith('open <scratch>/verifier/rekor.pem: caf bad Error: none of the expected identities '
                           'matched what was in the certificate')
    assert str(tmp_path) not in detail and '\x1b' not in detail and '\n' not in detail
    assert signing.detail(b'', scratch) is None and signing.detail(None, scratch) is None


def test_a_verifier_that_cannot_open_its_inputs_says_so_in_its_refusal(tmp_path, programs):
    """What La'an's hold would have said: the refusal is the same, and now it carries the verifier's reason."""
    log = tmp_path / 'verifier.log'
    verifier = stand_in_verifier(programs, log)
    scratch = tmp_path / 'scratch'
    scratch.mkdir(mode=0o700)
    with release_discovery.directory(scratch, 0o700) as held:
        (held.path / 'verifier').mkdir(mode=0o700)
        argv = signing.verifier_argv(verifier, held.path / 'a.sigstore', held.path / 'a.tar.zst', NEWER)
        answer = subprocess.run(argv, cwd=scratch, stdin=subprocess.DEVNULL, capture_output=True, check=False)
    assert answer.returncode == 1
    assert signing.detail(answer.stderr, scratch).startswith('Error: open /proc/self/fd/')


@pytest.mark.parametrize('table', [
    {'cosign': 'runtime/programs/cosign'},
    {'cosign': 'runtime/programs/a/cosign', 'cosign_sha256': '0' * 64, 'trusted_root': 'runtime/programs/r',
     'trusted_root_sha256': '1' * 64},
    {'cosign': '/usr/bin/cosign', 'cosign_sha256': '0' * 64, 'trusted_root': 'runtime/programs/r',
     'trusted_root_sha256': '1' * 64},
    {'cosign': 'runtime/programs/c', 'cosign_sha256': 'A' * 64, 'trusted_root': 'runtime/programs/r',
     'trusted_root_sha256': '1' * 64},
])
def test_the_verifier_declaration_is_exact(tmp_path, table):
    with pytest.raises(ShipError):
        signing.declaration(table, tmp_path)


# ---- generated packages and a generated ship -------------------------------------------------------------------


def entry(path, data=b'', mode=0o644, kind=tarfile.REGTYPE, **fields):
    member = tarfile.TarInfo(path)
    member.type, member.mode, member.size = kind, mode, len(data) if kind == tarfile.REGTYPE else 0
    for name, value in fields.items():
        setattr(member, name, value)
    return member, data


def package_members(version=NEWER, layout=None):
    layout = layout or {'layoutVersion': 1, 'version': version, 'target': TARGET, 'variant': 'codex',
                        'entrypoint': 'bin/codex'}
    return [
        entry('bin/', mode=0o755, kind=tarfile.DIRTYPE),
        entry('bin/codex', f'#!/bin/sh\nprintf "codex-cli {version}\\n"\n'.encode(), 0o755),
        entry('bin/codex-code-mode-host', b'#!/bin/sh\nexit 0\n', 0o755),
        entry('codex-package.json', json.dumps(layout).encode()),
        entry('codex-path/rg', b'#!/bin/sh\n', 0o755),
        entry('codex-resources/voice/NOTICE.md', b'generated\n'),
    ]


def package(members):
    try:
        from compression import zstd
    except ImportError:
        pytest.skip(codex.Reason.ZSTD.value)

    raw = BytesIO()
    with tarfile.open(fileobj=raw, mode='w', format=tarfile.PAX_FORMAT) as archive:
        for member, data in members:
            archive.addfile(member, BytesIO(data) if member.isreg() else None)
    return zstd.compress(raw.getvalue())


# Tests that stop before unpacking still exercise real length, digest and signature checks.
OPAQUE = b'generated archive bytes'


class Publisher:
    """The release API, asset host and a redirect-free transport stand-in, with every URL checked against the list."""

    def __init__(self, version=NEWER, members=None, signed=None, *, archive=None):
        self.seen, self.version = [], version
        self.set(version, members, signed, archive=archive)

    def set(self, version, members=None, signed=None, *, archive=None):
        self.version = version
        self.archive = archive if archive is not None else package(members or package_members(version))
        digest = hashlib.sha256(self.archive).hexdigest()
        self.bundle = encoded(signed(digest) if signed else bundle(digest, version))
        base = f'{signing.REPOSITORY}/releases/download/rust-v{version}/codex-package-{TARGET}.tar.zst'
        self.urls = {codex.LATEST: encoded(self.release(version, base, digest)), base: self.archive,
                     f'{base}.sigstore': self.bundle}

    def release(self, version, base, digest):
        return {'tag_name': f'rust-v{version}', 'html_url': f'{signing.REPOSITORY}/releases/tag/rust-v{version}',
                'draft': False, 'prerelease': False, 'assets': [
                    {'name': f'codex-package-{TARGET}.tar.zst', 'browser_download_url': base,
                     'size': len(self.archive), 'digest': 'sha256:' + digest},
                    {'name': f'codex-package-{TARGET}.tar.zst.sigstore', 'browser_download_url': f'{base}.sigstore',
                     'size': len(self.bundle), 'digest': 'sha256:' + hashlib.sha256(self.bundle).hexdigest()},
                    {'name': 'codex-x86_64-unknown-linux-musl.zst', 'browser_download_url': f'{base}.other',
                     'size': 1, 'digest': 'sha256:' + '0' * 64},
                ]}

    def fetcher(self, folder, stage):
        publisher = self

        class Fetch:
            def get(self, url, target, limit, *, headers=None, expected=None, missing=None):
                assert codex.allowed(url), url
                publisher.seen.append(url)
                data = publisher.urls[url]
                assert len(data) <= limit and (expected is None or len(data) == expected)
                target.write(data)
                return SimpleNamespace(status=200, sha256=hashlib.sha256(data).hexdigest(), received=len(data))

            def metadata(self, url, *, limit, missing=None, headers=None):
                target = BytesIO()
                return self.get(url, target, limit), target.getvalue()

        return Fetch()


def standalone(folder, version=STABLE):
    """A generated standalone release directory in the installed form: exactly bin/codex and its companion."""
    release = folder / f'{version}-{TARGET}'
    (release / 'bin').mkdir(parents=True)
    (release / 'bin/codex').write_text(f'#!/bin/sh\nprintf "codex-cli {version}\\n"\n')
    (release / 'bin/codex-code-mode-host').write_text('#!/bin/sh\nexit 0\n')
    for path in (release / 'bin').iterdir():
        path.chmod(0o755)
    return release


DECLARATION = '''[ship]
name = "generated"
code = "checkout"
release_sources = ["codex"]

[pools.subscription]
provider = "openai"
config_dir = "{config}"

[sessions.crew]

[seats.worker]
session = "crew"
harness = "codex"
pool = "subscription"
model = "generated-model"

[programs.codex]
path = "{path}"
sha256 = "{sha256}"

[release_verifier]
cosign = "runtime/programs/cosign-v3.1.4"
cosign_sha256 = "{cosign}"
trusted_root = "runtime/programs/sigstore-trusted-root.json"
trusted_root_sha256 = "{root}"
'''


@pytest.fixture
def origin(tmp_path, monkeypatch):
    monkeypatch.setattr(codex.platform, 'machine', lambda: 'x86_64')
    folder = tmp_path / 'origin'
    runtime = folder / 'runtime'
    runtime.mkdir(parents=True)
    (runtime / 'programs').mkdir(mode=0o700)
    stable = codex.stage_installed(runtime, standalone(tmp_path / 'installed'))
    log = tmp_path / 'verifier.log'
    verifier = stand_in_verifier(runtime / 'programs', log)
    config = tmp_path / 'subscription'
    config.mkdir()
    (folder / 'ship.toml').write_text(DECLARATION.format(config=config, path=stable['path'], sha256=stable['sha256'],
                                                         cosign=verifier.cosign_sha256, root=verifier.trusted_root_sha256))
    return SimpleNamespace(ship=load(folder), folder=folder, log=log, stable=stable, tmp=tmp_path)


def state(origin):
    return json.loads((origin.folder / 'runtime/program-releases/codex/state.json').read_text())


def releases(origin):
    return sorted(path.name for path in (origin.folder / 'runtime/programs').glob('codex-*'))


# ---- the pin and its bootstrap ---------------------------------------------------------------------------------


def source_observation(path):
    # Reading the executable may advance atime, even when the copy leaves the source untouched.
    info = path.stat()
    return (info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            hashlib.sha256(path.read_bytes()).digest())


def test_source_observation_distinguishes_a_read_from_a_change():
    data = b'one'
    fields = dict(st_mode=0o100755, st_ino=1, st_size=len(data), st_mtime_ns=10, st_ctime_ns=10, st_atime=0,
                  st_atime_ns=0)

    def read():
        fields['st_atime'] += 1
        fields['st_atime_ns'] += 1_000_000_000
        return data

    path = SimpleNamespace(stat=lambda: SimpleNamespace(**fields), read_bytes=read)
    before = source_observation(path)
    assert fields['st_atime_ns'] == 1_000_000_000
    assert source_observation(path) == before

    data = b'two'  # same size, mtime and ctime
    assert source_observation(path) != before
    data = b'one'
    fields['st_mtime_ns'] += 1
    assert source_observation(path) != before


def test_the_installed_release_becomes_the_pin_without_writing_its_source(origin):
    source = origin.tmp / f'installed/{STABLE}-{TARGET}'
    before = {path.name: source_observation(path) for path in (source / 'bin').iterdir()}
    pin = origin.ship.program_pins['codex']
    assert origin.stable['version'] == STABLE and pin.sha256 == origin.stable['sha256']
    assert pin.path.relative_to(pin.bundle) == Path('bin/codex')
    assert pin.bundle.name == f'codex-{STABLE}-{TARGET}-{pin.sha256}'
    assert {path.name: oct(path.stat().st_mode & 0o777) for path in (pin.bundle / 'bin').iterdir()} == {
        'codex': '0o500', 'codex-code-mode-host': '0o500'}
    assert codex.stage_installed(origin.folder / 'runtime', source) == origin.stable  # the same copy, verified
    assert {path.name: source_observation(path) for path in (source / 'bin').iterdir()} == before
    assert codex.active_version(pin) == STABLE


@pytest.mark.parametrize('defect', ['extra file', 'link', 'missing companion', 'not a release directory'])
def test_bootstrap_refuses_anything_but_the_installed_pair(tmp_path, defect):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    source = standalone(tmp_path / 'installed')
    if defect == 'extra file':
        (source / 'bin/codex-other').write_text('generated')
    elif defect == 'link':
        (source / 'bin/codex-code-mode-host').unlink()
        (source / 'bin/codex-code-mode-host').symlink_to('/bin/true')
    elif defect == 'missing companion':
        (source / 'bin/codex-code-mode-host').unlink()
    else:
        source = source.rename(tmp_path / 'installed/current')
    with pytest.raises((ValueError, OSError)):
        codex.stage_installed(runtime, source)
    assert not list((runtime / 'programs').glob('codex-*'))


def test_every_managed_launch_and_version_uses_the_verified_copy(origin):
    pin = origin.ship.program_pins['codex']
    adapter = program_adapter(origin.ship, CodexHarness())
    assert isinstance(adapter, PinnedCodex) and adapter.program_pin == pin
    assert adapter.selected_program() == pin.path
    assert adapter.version() == STABLE
    spec = origin.ship.seats['worker'].for_pool('subscription')
    home = origin.tmp / 'home'
    home.mkdir()
    brief = origin.tmp / 'brief.md'
    brief.write_text('generated brief')
    launch = adapter.launch(spec, origin.ship.pool('subscription'), home, brief, None, None)
    assert launch.argv[0] == str(pin.path) and launch.argv[1:3] == ('--no-daemon', '-c')
    assert launch.argv[1:] == CodexHarness().launch(spec, origin.ship.pool('subscription'), home, brief, None, None).argv[1:]
    assert adapter.owns_launch(('codex', '--no-daemon')) and adapter.owns_launch(launch.argv)  # earlier launches


def test_an_unreadable_or_changed_pin_holds(origin):
    pin = origin.ship.program_pins['codex']
    (pin.bundle / 'bin').chmod(0o700)
    host = pin.bundle / 'bin/codex-code-mode-host'
    host.chmod(0o700)
    host.write_text('#!/bin/sh\nexit 1\n')
    host.chmod(0o500)
    adapter = program_adapter(origin.ship, CodexHarness())
    with pytest.raises(ProgramPinError):
        adapter.selected_program()
    with pytest.raises(ProgramPinError):
        adapter.version()
    with pytest.raises(ProgramPinError):
        PinnedCodex(replace(pin, path=pin.bundle / 'bin/codex-code-mode-host'))


# ---- one day's batch -------------------------------------------------------------------------------------------


def clock_at(*moments):
    values = list(moments)
    return lambda: values.pop(0) if len(values) > 1 else values[0]


def poll(origin, publisher, now, qualify=None, **options):
    calls = []

    def recorded(ship, row, pin, day):
        calls.append((row, pin, day))
        return 'passed' if qualify is None else qualify(ship, row, pin, day)

    origin.ship = load(origin.folder)
    result = codex.poll(origin.ship, clock=lambda: now, fetcher=publisher.fetcher, qualify=recorded, **options)
    return result, calls


def test_first_day_defers_then_one_claimed_batch_verifies_stages_and_qualifies(origin, monkeypatch):
    publisher = Publisher()
    order = []
    real_statement, real_verify, real_unpack = signing.statement, signing.verify, codex.unpack
    monkeypatch.setattr(signing, 'statement', lambda *a: order.append('statement') or real_statement(*a))
    monkeypatch.setattr(signing, 'verify', lambda *a, **k: order.append('verify') or real_verify(*a, **k))
    monkeypatch.setattr(codex, 'unpack', lambda *a: order.append('unpack') or real_unpack(*a))

    assert poll(origin, publisher, TODAY) == (TOMORROW, [])
    assert publisher.seen == [] and state(origin)['result'] == 'deferred'
    assert poll(origin, publisher, TODAY + timedelta(hours=3))[1] == []  # the deferral is that day's look

    original_fetcher = publisher.fetcher

    def claimed_first(folder, stage):
        saved = state(origin)
        assert (saved['used_date'], saved['result']) == (TOMORROW.date().isoformat(), 'attempting')
        return original_fetcher(folder, stage)

    publisher.fetcher = claimed_first
    wake, calls = poll(origin, publisher, TOMORROW)
    assert wake == TOMORROW + timedelta(days=1)
    assert order == ['statement', 'verify', 'unpack']  # signature, then verifier, then the first decompressed byte
    assert publisher.seen == [codex.LATEST, publisher.urls and f'{signing.REPOSITORY}/releases/download/rust-v{NEWER}'
                              f'/codex-package-{TARGET}.tar.zst.sigstore',
                              f'{signing.REPOSITORY}/releases/download/rust-v{NEWER}/codex-package-{TARGET}.tar.zst']
    saved = state(origin)
    assert (saved['result'], saved['qualification'], saved['error']) == ('staged', 'passed', None)
    row = saved['candidate']
    assert row['archive_sha256'] == hashlib.sha256(publisher.archive).hexdigest()
    assert row['bundle_digest'] != row['archive_sha256'] != row['release_identity']
    assert row['signing_identity'] == signing.identity(NEWER) and row['verifier_version'] == 'v3.1.4'
    pin = codex.staged(origin.folder / 'runtime', row)
    assert program_bundle.bundle_digest(pin.bundle, Path('bin/codex')) == row['bundle_digest']
    assert PinnedCodex(pin).version() == NEWER
    assert [(r['version'], p, day) for r, p, day in calls] == [(NEWER, pin, TOMORROW.date().isoformat())]
    assert load(origin.folder).program_pins['codex'].sha256 == origin.stable['sha256']  # the pin stays in use
    modes = {str(path.relative_to(pin.bundle)): oct(path.stat().st_mode & 0o777) for path in pin.bundle.rglob('*')}
    assert modes['bin/codex'] == modes['codex-path/rg'] == '0o500'
    assert modes['codex-package.json'] == modes['codex-resources/voice/NOTICE.md'] == '0o400'
    assert modes['codex-resources'] == modes['bin'] == '0o500', 'published read-only'
    assert oct(pin.bundle.stat().st_mode & 0o777) == '0o500'

    publisher.seen.clear()
    assert poll(origin, publisher, TOMORROW + timedelta(hours=5)) == (TOMORROW + timedelta(days=1), [])
    assert publisher.seen == []  # one batch a day, by hand or after a restart


def test_the_next_day_reuses_the_verified_candidate_and_qualifies_once(origin):
    publisher = Publisher()
    poll(origin, publisher, TODAY)
    _, first = poll(origin, publisher, TOMORROW, qualify=lambda *a: 'held')
    publisher.seen.clear()
    _, second = poll(origin, publisher, TOMORROW + timedelta(days=1))
    assert publisher.seen == [codex.LATEST]  # the same listed archive and bundle: no new download
    assert state(origin)['result'] == 'unchanged' and second[0][1] == first[0][1]


def test_only_the_reviewed_artifact_stays_manual_across_contracts(origin, monkeypatch):
    publisher = Publisher()
    poll(origin, publisher, TODAY)
    _, first = poll(origin, publisher, TOMORROW, qualify=lambda *a: 'held')
    row, pin, _ = first[0]
    entry = codex.DailySecond(row['tag'], row['target'], row['archive_sha256'], pin.sha256, 'delivery-unconfirmed')
    monkeypatch.setattr(codex, 'AUTHORIZED', (entry,))
    monkeypatch.setattr(codex_cases, 'contract', lambda: 'b' * 64)
    publisher.seen.clear()
    _, calls = poll(origin, publisher, TOMORROW + timedelta(days=1))
    assert publisher.seen == [codex.LATEST] and calls == []
    saved = state(origin)
    assert saved['candidate'] == row and saved['result'] == 'unchanged' and saved['qualification'] == 'held'
    publisher.set('0.179.0')
    _, calls = poll(origin, publisher, TOMORROW + timedelta(days=2))
    assert len(calls) == 1 and calls[0][0]['version'] == '0.179.0'


def test_an_interrupted_batch_holds_and_is_never_claimed_twice_in_a_day(origin, tmp_path):
    publisher = Publisher()
    poll(origin, publisher, TODAY)

    def stop(*_):
        raise KeyboardInterrupt  # the service stopped while qualifying

    with pytest.raises(KeyboardInterrupt):
        poll(origin, publisher, TOMORROW, qualify=stop)
    assert state(origin)['result'] == 'attempting'
    publisher.seen.clear()
    _, calls = poll(origin, publisher, TOMORROW + timedelta(hours=1))
    assert calls == [] and publisher.seen == []
    saved = state(origin)
    assert (saved['result'], saved['error'], saved['used_date']) == ('held', 'release attempt interrupted',
                                                                       TOMORROW.date().isoformat())
    assert saved['candidate']['version'] == NEWER  # the verified candidate is kept for the next day
    assert not (origin.folder / 'runtime/programs' / codex.STAGE).exists()
    _, calls = poll(origin, publisher, TOMORROW + timedelta(days=1))
    assert len(calls) == 1 and state(origin)['result'] == 'unchanged'


def test_a_clock_moved_before_the_window_starts_nothing(origin):
    publisher = Publisher(archive=OPAQUE)
    poll(origin, publisher, TODAY)
    origin.ship = load(origin.folder)
    codex.poll(origin.ship, clock=clock_at(TOMORROW, TOMORROW - timedelta(hours=1)), fetcher=publisher.fetcher,
               qualify=lambda *a: pytest.fail('qualified'))
    assert publisher.seen == [] and state(origin)['error'] == 'release attempt interrupted'


def failing_verifier(origin, said):
    """Replace the declared stand-in with one that refuses, saying ``said``, and declare its digest."""
    failing = stand_in_verifier(origin.folder / 'runtime/programs', origin.log, status=1, said=said)
    text = (origin.folder / 'ship.toml').read_text()
    old = load(origin.folder).release_verifier.cosign_sha256
    (origin.folder / 'ship.toml').write_text(text.replace(old, failing.cosign_sha256))
    return old, failing


def test_the_batch_gives_the_verifier_the_ordinary_paths_of_its_staging_folder(origin):
    publisher = Publisher()
    poll(origin, publisher, TODAY)
    _, calls = poll(origin, publisher, TOMORROW)
    assert state(origin)['result'] == 'staged' and len(calls) == 1  # the stand-in opened all five inputs
    fetch = origin.ship.runtime / 'programs' / codex.STAGE / 'fetch'
    argv = origin.log.read_text().splitlines()
    assert argv[argv.index('--bundle') + 1] == str(fetch / 'archive.sigstore') and argv[-1] == str(fetch / 'archive.tar.zst')
    assert Path(f'{origin.log}.cwd').read_text().strip() == str(fetch / 'verifier')
    assert '/proc/' not in origin.log.read_text() + Path(f'{origin.log}.env').read_text()


def test_a_batch_refusal_keeps_the_verifier_s_tail_on_its_hold_until_the_next_look(origin):
    publisher = Publisher()
    poll(origin, publisher, TODAY)
    _, failing = failing_verifier(origin, b'Error: certificate identity mismatch\n' + b'\xff' * 4)
    _, calls = poll(origin, publisher, TOMORROW)
    saved = state(origin)
    assert (saved['result'], saved['error'], saved['candidate'], calls) == (
        'held', codex.Reason.SIGNATURE.value, None, [])
    assert saved['detail'] == 'Error: certificate identity mismatch'
    assert codex.status(load(origin.folder))[0] == ['codex release look held (archive signature did not verify)']
    text = (origin.folder / 'ship.toml').read_text()
    passing = stand_in_verifier(origin.folder / 'runtime/programs', origin.log)
    (origin.folder / 'ship.toml').write_text(text.replace(failing.cosign_sha256, passing.cosign_sha256))
    _, calls = poll(origin, publisher, TOMORROW + timedelta(days=1))
    assert (state(origin)['result'], state(origin)['detail'], len(calls)) == ('staged', None, 1)


def test_unavailable_zstd_holds_the_verified_archive_before_qualification(origin, monkeypatch):
    publisher = Publisher(archive=OPAQUE)
    poll(origin, publisher, TODAY)
    monkeypatch.setitem(sys.modules, 'compression', None)
    _, calls = poll(origin, publisher, TOMORROW)
    saved = state(origin)
    assert (saved['result'], saved['error'], saved['candidate'], calls) == (
        'held', 'compression.zstd is unavailable', None, [])
    assert codex.status(origin.ship)[0] == ['codex release look held (compression.zstd is unavailable)']
    assert releases(origin) == [f'codex-{STABLE}-{TARGET}-{origin.stable["sha256"]}']


def test_a_staging_folder_the_verifier_cannot_be_given_holds_as_storage(origin, monkeypatch):
    publisher = Publisher(archive=OPAQUE)
    poll(origin, publisher, TODAY)
    monkeypatch.setattr(signing.Scratch, 'named', lambda self: (_ for _ in ()).throw(signing.Unowned('moved')))
    _, calls = poll(origin, publisher, TOMORROW)
    saved = state(origin)
    assert (saved['result'], saved['error'], saved['detail'], calls) == ('held', codex.Reason.STORAGE.value, None, [])
    assert not Path(f'{origin.log}.starts').exists()


def test_a_saved_detail_must_be_short_printable_text(origin):
    with pytest.raises(ValueError):
        codex.State(result='held', detail='x' * (signing.DETAIL_CHARACTERS + 1))
    with pytest.raises(ValueError):
        codex.State(result='held', detail='line\nbreak')
    assert codex.State(result='held', detail='Error: x').detail == 'Error: x'


@pytest.mark.parametrize('defect,reason', [
    ('signature', 'archive signature did not verify'),
    ('identity', 'archive signature did not verify'),
    ('verifier', 'release verifier or trust root unavailable'),
    ('archive digest', 'archive length or SHA-256 did not match'),
])
def test_a_refused_signature_or_digest_holds_with_nothing_unpacked(origin, monkeypatch, defect, reason):
    publisher = Publisher(archive=OPAQUE)
    unpacked = []
    monkeypatch.setattr(codex, 'unpack', lambda *a: unpacked.append(a))
    if defect == 'signature':
        programs = origin.folder / 'runtime/programs'
        for name in ('cosign-v3.1.4', 'sigstore-trusted-root.json'):
            (programs / name).unlink()
        failing = stand_in_verifier(programs, origin.log, status=1)  # a verifier that finds the signature bad
        text = (origin.folder / 'ship.toml').read_text()
        old = load(origin.folder).release_verifier.cosign_sha256
        (origin.folder / 'ship.toml').write_text(text.replace(old, failing.cosign_sha256))
    elif defect == 'identity':
        publisher = Publisher(archive=OPAQUE, signed=lambda digest: bundle(digest, cert=certificate(ref='refs/heads/main')))
    elif defect == 'verifier':
        (origin.folder / 'runtime/programs/sigstore-trusted-root.json').chmod(0o600)
    else:
        base = f'{signing.REPOSITORY}/releases/download/rust-v{NEWER}/codex-package-{TARGET}.tar.zst'
        publisher.urls[base] = publisher.archive[:-1] + bytes([publisher.archive[-1] ^ 1])
    poll(origin, publisher, TODAY)
    _, calls = poll(origin, publisher, TOMORROW)
    saved = state(origin)
    assert (saved['result'], saved['error'], saved['candidate']) == ('held', reason, None)
    assert calls == [] and unpacked == [] and releases(origin) == [f'codex-{STABLE}-{TARGET}-{origin.stable["sha256"]}']
    assert not (origin.folder / 'runtime/programs' / codex.STAGE).exists()
    assert codex.status(load(origin.folder))[0] == [f'codex release look held ({reason})']


LAYOUTS = {
    'a link': lambda m: m + [entry('bin/link', kind=tarfile.SYMTYPE, linkname='/bin/sh')],
    'a hard link': lambda m: m + [entry('bin/hard', kind=tarfile.LNKTYPE, linkname='bin/codex')],
    'a device': lambda m: m + [entry('bin/device', kind=tarfile.CHRTYPE)],
    'a parent path': lambda m: m + [entry('bin/../../escape', b'x')],
    'an absolute path': lambda m: m + [entry('/tmp/escape', b'x')],
    'a setuid file': lambda m: m + [entry('bin/raised', b'x', 0o4755)],
    'a setgid directory': lambda m: m + [entry('shared/', mode=0o2755, kind=tarfile.DIRTYPE)],
    'a repeated file': lambda m: m + [entry('bin/codex', b'again', 0o755)],
    'a file under a file': lambda m: m + [entry('bin/codex/inner', b'x')],
    'no package layout': lambda m: [row for row in m if row[0].name != 'codex-package.json'],
    'another version': lambda m: package_members(layout={'version': '0.177.0', 'target': TARGET,
                                                         'entrypoint': 'bin/codex'}),
    'another entry point': lambda m: package_members(layout={'version': NEWER, 'target': TARGET,
                                                             'entrypoint': 'bin/other'}),
    'an entry point that is not executable': lambda m: [entry('bin/codex', b'x') if row[0].name == 'bin/codex' else row
                                                        for row in m],
    'too many entries': lambda m: m + [entry(f'many/{index}', b'') for index in range(codex.ENTRIES)],
}


@pytest.mark.parametrize('defect', LAYOUTS)
def test_a_refused_layout_publishes_nothing(origin, defect):
    publisher = Publisher(members=LAYOUTS[defect](package_members()))
    poll(origin, publisher, TODAY)
    _, calls = poll(origin, publisher, TOMORROW)
    saved = state(origin)
    assert (saved['result'], saved['error']) == ('held', 'package archive layout refused') and calls == []
    assert releases(origin) == [f'codex-{STABLE}-{TARGET}-{origin.stable["sha256"]}']
    assert not (origin.folder / 'runtime/programs' / codex.STAGE).exists()
    assert not (origin.tmp / 'escape').exists() and not Path('/tmp/escape').exists()


def test_unpacking_stops_at_its_byte_bound(origin, monkeypatch):
    monkeypatch.setattr(codex, 'UNPACKED_BYTES', 64 * 1024)
    publisher = Publisher(members=package_members() + [entry('codex-resources/large', b'\0' * (2 * 1024 ** 2))])
    assert len(publisher.archive) < 64 * 1024  # a small archive that unpacks far beyond its bound
    poll(origin, publisher, TODAY)
    poll(origin, publisher, TOMORROW)
    assert state(origin)['error'] == 'package archive layout refused'


@pytest.mark.parametrize('latest,result', [(STABLE, 'at-active'), ('0.160.0', 'publisher-rollback')])
def test_an_equal_or_older_release_is_reported_never_installed(origin, latest, result):
    publisher = Publisher(archive=OPAQUE, version=latest)
    poll(origin, publisher, TODAY)
    _, calls = poll(origin, publisher, TOMORROW)
    assert publisher.seen == [codex.LATEST] and calls == [] and state(origin)['result'] == result
    if result == 'publisher-rollback':
        assert codex.status(load(origin.folder)) == ([], ['codex publisher rollback: latest 0.160.0'])


@pytest.mark.parametrize('defect', ['prerelease', 'another repository', 'another asset host', 'another tag form',
                                    'no bundle', 'oversized archive'])
def test_release_metadata_outside_the_contract_holds(origin, defect):
    publisher = Publisher(archive=OPAQUE)
    data = json.loads(publisher.urls[codex.LATEST])
    if defect == 'prerelease':
        data['prerelease'] = True
    elif defect == 'another repository':
        data['assets'][0]['browser_download_url'] = data['assets'][0]['browser_download_url'].replace('openai', 'forked')
    elif defect == 'another asset host':
        data['assets'][1]['browser_download_url'] = 'https://releases.example.invalid/codex.sigstore'
    elif defect == 'another tag form':
        data['tag_name'] = f'v{NEWER}'
    elif defect == 'no bundle':
        data['assets'].pop(1)
    else:
        data['assets'][0]['size'] = codex.ARCHIVE_BYTES + 1
    publisher.urls[codex.LATEST] = encoded(data)
    poll(origin, publisher, TODAY)
    _, calls = poll(origin, publisher, TOMORROW)
    assert (state(origin)['error'], calls) == ('publisher release has the wrong version, tag or shape', [])
    assert publisher.seen == [codex.LATEST]


def test_an_undeclared_pin_or_tended_ship_starts_nothing(origin):
    text = (origin.folder / 'ship.toml').read_text()
    start = text.index('[programs.codex]')
    (origin.folder / 'ship.toml').write_text(text[:start] + text[text.index('[release_verifier]'):])
    publisher = Publisher(archive=OPAQUE)
    poll(origin, publisher, TODAY)
    poll(origin, publisher, TOMORROW)
    assert state(origin)['error'] == 'active pin version is unknown' and publisher.seen == []
    tended = replace(load(origin.folder), tended_by='tender')
    schedule = codex.Schedule(poll=lambda ship: pytest.fail('tended ships do not look'))
    schedule.tick(tended)
    schedule.tick(replace(tended, tended_by=None, release_sources=()))
    assert schedule.worker is None
    assert codex.status(tended) == (['codex release look held (this ship is tended)'], [])


@pytest.mark.parametrize('url,allowed', [
    (codex.LATEST, True),
    ('https://api.github.com/repos/openai/codex/releases/tags/rust-v0.177.1', True),
    ('https://github.com/openai/codex/releases/download/rust-v0.177.1/codex-package-x86_64-unknown-linux-musl.tar.zst',
     True),
    ('https://github.com/openai/codex/releases/download/rust-v0.177.1/'
     'codex-package-x86_64-unknown-linux-musl.tar.zst.sigstore', True),
    ('https://release-assets.githubusercontent.com/github-production-release-asset/1/2?sp=r&sig=generated', True),
    ('http://api.github.com/repos/openai/codex/releases/latest', False),
    ('https://api.github.com:8443/repos/openai/codex/releases/latest', False),
    ('https://github.com/openai/codex/releases/download/rust-v0.177.1/install.sh', False),
    ('https://github.com/forked/codex/releases/download/rust-v0.177.1/codex-package-x.tar.zst', False),
    ('https://objects.example.invalid/codex.tar.zst', False),
    ('https://user@release-assets.githubusercontent.com/a', False),
])
def test_only_the_fixed_origins_are_requested_or_followed(url, allowed):
    assert codex.allowed(url) is allowed
    assert codex.Fetch.allowed(url) is allowed and codex.Fetch.location_bytes >= 1024


# ---- the batch's one qualification, in a disposable that declares the candidate ----------------------------------


@pytest.fixture
def disposable(monkeypatch):
    paths = []

    def private(parent, environment=None):
        paths.append(parent)
        return SimpleNamespace(socket=str(parent / 'private'), close=lambda: True, run=answer(environment))

    monkeypatch.setattr(daily_live, 'open_private', private)
    monkeypatch.setattr(daily_live, 'start_private', lambda server: None)
    monkeypatch.setattr(disposable_lease, 'ensure_timer', lambda root: None)
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda *args: None)
    return paths


def test_the_batch_qualifies_the_exact_candidate_in_the_disposable_only(origin, monkeypatch, disposable):
    publisher = Publisher()
    declaration = (origin.folder / 'ship.toml').read_bytes()
    measured = []

    def measure(case, copied, *_):
        candidate = copied.program_pins['codex']
        assert candidate.sha256 == state(origin)['candidate']['bundle_digest'] != origin.stable['sha256']
        assert candidate.path.is_relative_to(copied.folder) and candidate.verified().is_file()
        assert PinnedCodex(candidate).version() == NEWER
        measured.append(case)
        return case.encode()

    monkeypatch.setattr(codex_cases, 'driver', lambda *args: nullcontext((None, measure)))
    origin.ship = load(origin.folder)
    assert codex.poll(origin.ship, clock=lambda: TODAY, fetcher=publisher.fetcher) == TOMORROW
    codex.poll(origin.ship, clock=lambda: TOMORROW, fetcher=publisher.fetcher)
    assert measured == list(codex_cases.CASES) and state(origin)['qualification'] == 'passed'
    assert (origin.folder / 'ship.toml').read_bytes() == declaration
    assert len(disposable) == 1 and not disposable[0].exists()
    row = state(origin)['candidate']
    release = codex.release(row, codex_cases.contract())
    receipt = release_qualification.retained_receipt(origin.ship, release, 'codex-release')
    assert receipt is not None and set(receipt['cases']) == set(codex_cases.CASES)
    # The synthetic entry passed a disposable turn, but its bytes have no measured queue proof.
    assert 'queue executable' in codex_cases.default_hold(origin.ship, row['bundle_digest'])
    assert (origin.folder / 'ship.toml').read_bytes() == declaration


def test_the_batch_qualification_is_one_attempt_a_day_and_has_no_other_entry(origin, monkeypatch, disposable):
    publisher = Publisher()
    attempts = []

    def measure(case, *_):
        attempts.append(case)
        raise release_qualification.Held('generated hold')

    monkeypatch.setattr(codex_cases, 'driver', lambda *args: nullcontext((None, measure)))
    origin.ship = load(origin.folder)
    codex.poll(origin.ship, clock=lambda: TODAY, fetcher=publisher.fetcher)
    codex.poll(origin.ship, clock=lambda: TOMORROW, fetcher=publisher.fetcher)
    assert attempts == ['launch'] and state(origin)['qualification'] == 'held'
    row, pin = codex.saved_candidate(origin.folder / 'runtime')
    release = codex.release(row, codex_cases.contract())
    day = TOMORROW.date().isoformat()
    again = release_qualification.qualify_fixed(origin.ship, origin.tmp / 'by-hand', release, 'codex-release',
                                                claimed_day=day, discovered=pin)
    assert again == 'held' and attempts == ['launch']  # the case it stopped in stays reserved for review
    with pytest.raises(release_qualification.Held):  # no entry but the batch's own, whoever asks
        release_qualification.qualify_fixed(origin.ship, origin.tmp / 'by-hand', release, 'codex-release')
    for options in ({'claimed_day': day}, {'discovered': pin}):
        with pytest.raises(release_qualification.Held):
            release_qualification.qualify_fixed(origin.ship, origin.tmp / 'by-hand', release, 'codex-release',
                                                **options)
    assert attempts == ['launch'] and len(disposable) == 1


def test_a_second_ask_on_the_claimed_day_is_deferred(origin, monkeypatch, disposable):
    publisher = Publisher()
    monkeypatch.setattr(codex_cases, 'driver', lambda *args: nullcontext((None, lambda case, *_: case.encode())))
    origin.ship = load(origin.folder)
    codex.poll(origin.ship, clock=lambda: TODAY, fetcher=publisher.fetcher)
    codex.poll(origin.ship, clock=lambda: TOMORROW, fetcher=publisher.fetcher, qualify=lambda *a: 'deferred')
    row, pin = codex.saved_candidate(origin.folder / 'runtime')
    release = codex.release(row, codex_cases.contract())
    day = TOMORROW.date().isoformat()
    ask = lambda day: release_qualification.qualify_fixed(origin.ship, origin.tmp / 'q', release, 'codex-release',
                                                          claimed_day=day, discovered=pin)
    assert ask(day) == 'passed' and ask(day) == 'passed' and len(disposable) == 1
    path = next((origin.folder / 'runtime/program-releases/codex').glob('fixed-qualification-*/state.json'))
    saved = json.loads(path.read_text())
    assert (saved['used_date'], saved['failures']) == (day, 0)


def test_a_discovered_candidate_must_be_the_saved_verified_one(origin):
    publisher = Publisher()
    poll(origin, publisher, TODAY)
    poll(origin, publisher, TOMORROW)
    row, pin = codex.saved_candidate(origin.folder / 'runtime')
    release = codex.release(row, codex_cases.contract())
    stable = origin.ship.program_pins['codex']
    for wrong_release, wrong_pin in ((replace(release, version='0.177.0'), pin), (release, stable)):
        with pytest.raises(release_qualification.Held):
            codex_cases.require_discovered(origin.ship, wrong_release, wrong_pin)
    codex_cases.require_discovered(origin.ship, release, pin)
    with pytest.raises(ShipError):
        daily_live.invoke(origin.ship, 'codex', origin.tmp / 'x', artifact=stable, discovered=True,
                          exercise=lambda *a: None)


def test_the_fixed_cases_observe_one_bounded_generated_order(origin, monkeypatch, disposable):
    """The registered driver itself, on a generated Codex record: every case reads the ship's own readers."""
    from contextlib import contextmanager
    from unittest.mock import Mock

    from quarterdeck import post, record_owner
    from quarterdeck.harness.types import Screen
    from . import test_codex_completed_items_ordinary as shape

    at = datetime(2030, 1, 2, 16, 5, tzinfo=UTC)
    stamp = lambda seconds: (at + timedelta(seconds=seconds)).isoformat()
    probed = Mock()
    pane = SimpleNamespace(id='%1', pid=5)
    clock = [at + timedelta(seconds=1)]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    monkeypatch.setattr('quarterdeck.door.Door.screen', lambda self: Screen('', box='', working=False))
    monkeypatch.setattr(record_owner, 'pinned_reader', lambda seat, record: 'codex')
    monkeypatch.setattr(codex_cases, '_now', lambda: at + timedelta(seconds=10))

    @contextmanager
    def temporary(ship, tmux, spec, orders, purpose, *, installed_version, check_inbox):
        assert disposable_lease.refusal(ship) is None and check_inbox and purpose == 'release qualification'
        assert spec.harness == 'codex' and spec.pools == ('subscription',)
        home = ship.runtime / 'generated-case'
        home.mkdir(parents=True)
        launch = SimpleNamespace(argv=[str(ship.program_pins['codex'].path)], version=installed_version, when=at,
                                 pane=pane.id, pid=pane.pid, at=at.isoformat(), harness='codex')
        trusted = ship.runtime / 'generated-trusted'
        trusted.mkdir(mode=0o700)
        # What the ship's own idle verdict (idle.reading) reads of a seat: its launch, session and trusted folder.
        seat = SimpleNamespace(name=spec.name, ship=ship, home=home, tmux=tmux, harness=CodexHarness(), is_up=True,
                               launched=lambda: launch, pane=lambda: pane, record=lambda: home / 'rollout.jsonl',
                               trusted=trusted, session=SimpleNamespace(human=False))
        yield seat

    def probe(ship, seat, orders, *, minimal, input_bytes, patience, observe):
        assert minimal and input_bytes == codex_cases.LIMITS.order_bytes
        assert seat._startup_input_bytes == codex_cases.LIMITS.opening_bytes
        assert callable(observe)
        probed()
        store = post.Store(ship.runtime)
        order = store.new('order', 'ship', seat.name, 'Write the generated proof.')
        orders.append(order)
        rows = [
            {'type': 'session_meta', 'timestamp': stamp(1), 'payload': {'id': 'generated-session'}},
            {'type': 'event_msg', 'timestamp': stamp(2), 'payload': {'type': 'task_started'}},
            {'type': 'response_item', 'timestamp': stamp(2), 'payload': {
                'type': 'message', 'role': 'user',
                'content': [{'type': 'input_text', 'text': post.delivered_forms(order)[0]}]}},
            {'type': 'response_item', 'timestamp': stamp(3), 'payload': {
                'type': 'function_call', 'call_id': 'generated-call', 'name': 'shell', 'arguments': '{}'}},
            {'type': 'response_item', 'timestamp': stamp(4), 'payload': {
                'type': 'function_call_output', 'call_id': 'generated-call', 'output': 'generated'}},
            {'type': 'event_msg', 'timestamp': stamp(5), 'payload': {'type': 'token_count', 'rate_limits': {
                'limit_id': 'codex', 'primary': {'window_minutes': 300, 'used_percent': 1,
                                                 'resets_at': int((at + timedelta(hours=5)).timestamp())},
                'secondary': {'window_minutes': 10080, 'used_percent': 2,
                              'resets_at': int((at + timedelta(days=7)).timestamp())}}}},
            {'type': 'event_msg', 'timestamp': stamp(6), 'payload': {'type': 'task_complete'}},
        ]
        (seat.home / 'rollout.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
        clock[0] = at + timedelta(seconds=4)  # the report the seat sends inside its turn
        store.new('report', seat.name, 'ship', 'Written.', re=order.id)
        return [SimpleNamespace(passed=True)]

    monkeypatch.setattr(codex_cases, 'temporary_seat', temporary)
    monkeypatch.setattr(codex_cases.check, 'probe', probe)
    publisher = Publisher()
    origin.ship = load(origin.folder)
    codex.poll(origin.ship, clock=lambda: TODAY, fetcher=publisher.fetcher)
    codex.poll(origin.ship, clock=lambda: TOMORROW, fetcher=publisher.fetcher)
    campaign = next((origin.folder / 'runtime/program-releases/codex').glob('fixed-qualification-*/state.json'))
    assert state(origin)['qualification'] == 'passed', campaign.read_text()
    probed.assert_called_once()
    row = state(origin)['candidate']
    receipt = release_qualification.retained_receipt(origin.ship, codex.release(row, codex_cases.contract()),
                                                     'codex-release')
    assert set(receipt['cases']) == set(codex_cases.CASES)


def test_a_held_quiet_keeps_every_sub_condition_through_teardown(origin, monkeypatch, disposable):
    """The registered driver, on a generated code-mode record whose screen is no measured rest form: quiet holds,
    and first-failure.json, written before teardown, keeps its sub-conditions as labels only."""
    from contextlib import contextmanager
    from unittest.mock import Mock

    from quarterdeck import post, record_owner
    from quarterdeck.harness.types import Screen
    from . import test_codex_completed_items_ordinary as shape

    at = datetime(2030, 1, 2, 16, 5, tzinfo=UTC)
    stamp = lambda seconds: (at + timedelta(seconds=seconds)).isoformat()
    probed = Mock()
    pane = SimpleNamespace(id='%1', pid=5)
    clock = [at + timedelta(seconds=1)]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    monkeypatch.setattr('quarterdeck.door.Door.screen', lambda self: Screen('', box='', working=False))
    monkeypatch.setattr(record_owner, 'pinned_reader', lambda seat, record: 'codex')
    monkeypatch.setattr(codex_cases, '_now', lambda: at + timedelta(seconds=10))

    @contextmanager
    def temporary(ship, tmux, spec, orders, purpose, *, installed_version, check_inbox):
        assert disposable_lease.refusal(ship) is None and check_inbox and purpose == 'release qualification'
        assert spec.harness == 'codex' and spec.pools == ('subscription',)
        home = ship.runtime / 'generated-case'
        home.mkdir(parents=True)
        launch = SimpleNamespace(argv=[str(ship.program_pins['codex'].path)], version=installed_version, when=at,
                                 pane=pane.id, pid=pane.pid, at=at.isoformat(), harness='codex')
        trusted = ship.runtime / 'generated-trusted'
        trusted.mkdir(mode=0o700)
        # What the ship's own idle verdict (idle.reading) reads of a seat: its launch, session and trusted folder.
        seat = SimpleNamespace(name=spec.name, ship=ship, home=home, tmux=tmux, harness=CodexHarness(), is_up=True,
                               launched=lambda: launch, pane=lambda: pane, record=lambda: home / 'rollout.jsonl',
                               trusted=trusted, session=SimpleNamespace(human=False))
        yield seat

    def probe(ship, seat, orders, *, minimal, input_bytes, patience, observe):
        assert minimal and input_bytes == codex_cases.LIMITS.order_bytes
        assert seat._startup_input_bytes == codex_cases.LIMITS.opening_bytes
        assert callable(observe)
        probed()
        store = post.Store(ship.runtime)
        order = store.new('order', 'ship', seat.name, 'Write the generated proof.')
        orders.append(order)
        rows = [
            {'type': 'session_meta', 'timestamp': stamp(1), 'payload': {'id': 'generated-session'}},
            {'type': 'event_msg', 'timestamp': stamp(2), 'payload': {'type': 'task_started'}},
            {'type': 'response_item', 'timestamp': stamp(2), 'payload': {
                'type': 'message', 'role': 'user',
                'content': [{'type': 'input_text', 'text': post.delivered_forms(order)[0]}]}},
            {'type': 'response_item', 'timestamp': stamp(3), 'payload': {
                'type': 'custom_tool_call', 'call_id': 'generated-call', 'name': 'exec', 'status': 'completed',
                'input': 'void 0'}},
            {'type': 'response_item', 'timestamp': stamp(4), 'payload': {
                'type': 'custom_tool_call_output', 'call_id': 'generated-call',
                'output': [{'type': 'text', 'text': 'private generated output'}]}},
            {'type': 'event_msg', 'timestamp': stamp(5), 'payload': {'type': 'token_count', 'rate_limits': {
                'limit_id': 'codex', 'primary': {'window_minutes': 300, 'used_percent': 1,
                                                 'resets_at': int((at + timedelta(hours=5)).timestamp())},
                'secondary': {'window_minutes': 10080, 'used_percent': 2,
                              'resets_at': int((at + timedelta(days=7)).timestamp())}}}},
            {'type': 'event_msg', 'timestamp': stamp(6), 'payload': {'type': 'task_complete'}},
        ]
        (seat.home / 'rollout.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
        clock[0] = at + timedelta(seconds=4)  # the report the seat sends inside its turn
        store.new('report', seat.name, 'ship', 'Written.', re=order.id)
        return [SimpleNamespace(passed=True)]

    monkeypatch.setattr(codex_cases, 'temporary_seat', temporary)
    monkeypatch.setattr(codex_cases.check, 'probe', probe)
    publisher = Publisher()
    origin.ship = load(origin.folder)
    codex.poll(origin.ship, clock=lambda: TODAY, fetcher=publisher.fetcher)
    codex.poll(origin.ship, clock=lambda: TOMORROW, fetcher=publisher.fetcher)
    campaign = next((origin.folder / 'runtime/program-releases/codex').glob('fixed-qualification-*/state.json'))
    assert state(origin)['qualification'] == 'held', campaign.read_text()
    saved = json.loads(campaign.read_text())
    assert saved['reserved'] == 'quiet' and not saved['teardown_pending']
    data = campaign.with_name('first-failure.json').read_text()
    failure = json.loads(data)
    detail = failure['detail']
    assert failure['case'] == 'quiet' and detail['first_failed'] == 'hold:tools-unknown'
    assert detail['version'] == dict(launched='0.177.1', gate='reached', measured=True, rest=True)
    assert (detail['record_hold'], detail['left']) == ('tools-unknown', None)
    assert detail['screen_path'] == 'skipped:unmeasured-form' and detail['own_at_rest'] == 'not-run'
    assert detail['background'] == dict(result='none', first_failed='type')
    assert detail['judged_screen']['result'] is True
    assert detail['footer'] == dict(width=None, status=None, count=None, rows=[])  # the judged screen had no composer
    assert 'private' not in data and 'generated' not in data



@pytest.mark.parametrize('activated,first', [
    (datetime(2026, 12, 12, 23, 59, tzinfo=UTC), datetime(2026, 12, 13, 16, tzinfo=UTC)),  # Sat 16:59 MST: Sun 09:00
    (datetime(2026, 12, 13, 0, 0, tzinfo=UTC), datetime(2026, 12, 14, 16, tzinfo=UTC)),  # Sat 17:00 MST: Mon 09:00
    (datetime(2026, 12, 13, 15, 0, tzinfo=UTC), datetime(2026, 12, 14, 16, tzinfo=UTC)),
])
def test_the_first_eligible_batch_follows_the_first_day_deferral(origin, activated, first):
    publisher = Publisher()
    assert poll(origin, publisher, activated)[0] == first
    for before in (first - timedelta(minutes=1), first.replace(hour=0)):
        if before.date() > activated.date():
            assert poll(origin, publisher, before)[0] == first and publisher.seen == []
    _, calls = poll(origin, publisher, first)
    assert len(calls) == 1 and calls[0][2] == first.date().isoformat() and publisher.seen


def test_the_service_pass_only_starts_the_batch_in_the_background(origin):
    import threading

    started, release, seen = threading.Event(), threading.Event(), []
    due = TOMORROW

    def slow(ship):
        seen.append(ship)
        started.set()
        assert release.wait(10)
        return due

    schedule = codex.Schedule(poll=slow, now=lambda: TODAY)
    ship = load(origin.folder)
    schedule.tick(ship)  # returns while the batch is still running
    assert started.wait(10) and schedule.worker.is_alive()
    schedule.tick(ship)  # one batch at a time
    release.set()
    schedule.worker.join(10)
    assert seen == [ship] and schedule.next_due == due
    schedule.tick(ship)  # not due again before its next window
    assert seen == [ship]


def test_an_undeclared_verifier_holds_before_any_request(origin):
    text = (origin.folder / 'ship.toml').read_text()
    (origin.folder / 'ship.toml').write_text(text[:text.index('[release_verifier]')])
    publisher = Publisher(archive=OPAQUE)
    poll(origin, publisher, TODAY)
    poll(origin, publisher, TOMORROW)
    assert state(origin)['error'] == 'release verifier or trust root unavailable' and publisher.seen == []


# ---- the one reviewed, one-use operator qualification -----------------------------------------------------------

TAG = f'rust-v{NEWER}'
BY_TAG = f'{codex.API}/tags/{TAG}'


@pytest.fixture
def authorized(origin, monkeypatch):
    """A generated publisher for the exact tag, an authorization naming its archive, and a deferred daily state."""
    return authorize(origin, monkeypatch, Publisher())


def authorize(origin, monkeypatch, publisher):
    publisher.urls[BY_TAG] = publisher.urls.pop(codex.LATEST)  # the tag is the only listing the entry may read
    digest = hashlib.sha256(publisher.archive).hexdigest()
    monkeypatch.setattr(codex, 'AUTHORIZED', ((TAG, TARGET, digest),))
    origin.ship = load(origin.folder)
    codex.poll(origin.ship, clock=lambda: TODAY, fetcher=lambda *a: pytest.fail('the deferred day requests nothing'))
    daily = (origin.folder / 'runtime/program-releases/codex/state.json').read_bytes()
    return SimpleNamespace(publisher=publisher, digest=digest, daily=daily)


def record(origin):
    path = origin.folder / f'runtime/program-releases/codex/authorized/{TAG}-{TARGET}.json'
    return json.loads(path.read_text()) if path.exists() else None


def use(origin, authorized, qualify, digest=None, tag=TAG):
    return codex.qualify_authorized(origin.ship, tag, digest or authorized.digest, fetcher=authorized.publisher.fetcher,
                                    qualify=qualify, clock=lambda: TOMORROW)


def test_the_authorized_release_is_read_by_its_tag_and_spent_once_before_its_attempt(origin, authorized, monkeypatch):
    order, calls = [], []
    real_unpack = codex.unpack
    monkeypatch.setattr(codex, 'unpack', lambda *a: order.append('unpack') or real_unpack(*a))

    def attempt(ship, row, pin, day, consume):
        assert record(origin)['state'] == 'verified' and record(origin)['candidate'] == row
        codex_cases.require_discovered(ship, codex.release(row, codex_cases.contract()), pin)  # the canonical check
        consume()
        assert record(origin)['state'] == 'consumed'  # durable before the native attempt
        order.append('attempt')
        calls.append((row, pin, day))
        return 'passed'

    result = use(origin, authorized, attempt)
    base = f'{signing.REPOSITORY}/releases/download/{TAG}/codex-package-{TARGET}.tar.zst'
    assert authorized.publisher.seen == [BY_TAG, f'{base}.sigstore', base]  # never the latest listing
    assert order == ['unpack', 'attempt']
    row, pin, day = calls[0]
    assert day == TOMORROW.date().isoformat() and row['archive_sha256'] == authorized.digest
    assert row['signing_identity'] == signing.identity(NEWER) and codex.staged(origin.folder / 'runtime', row) == pin
    assert (result['state'], result['outcome'], result['qualification']) == ('consumed', 'passed', 'passed')
    assert record(origin) == {k: v for k, v in result.items() if k != 'outcome'}
    assert (origin.folder / 'runtime/program-releases/codex/state.json').read_bytes() == authorized.daily
    assert load(origin.folder).program_pins['codex'].sha256 == origin.stable['sha256']

    authorized.publisher.seen.clear()
    with pytest.raises(codex.Refused, match='spent'):
        use(origin, authorized, lambda *a: pytest.fail('a spent authorization never qualifies again'))
    assert authorized.publisher.seen == [] and len(calls) == 1
    assert (origin.folder / 'runtime/program-releases/codex/state.json').read_bytes() == authorized.daily


def test_the_one_use_entry_reaches_the_same_verifier_and_a_refusal_leaves_it_unspent(origin, monkeypatch):
    authorized = authorize(origin, monkeypatch, Publisher(archive=OPAQUE))
    failing_verifier(origin, b'Error: open archive: refused\n')
    origin.ship = load(origin.folder)
    with pytest.raises(codex.Held) as held:
        use(origin, authorized, lambda *a: pytest.fail('nothing unverified is qualified'))
    assert (held.value.reason, held.value.detail) == (codex.Reason.SIGNATURE, 'Error: open archive: refused')
    fetch = origin.ship.runtime / 'programs' / codex.STAGE / 'fetch'
    assert origin.log.read_text().splitlines()[-1] == str(fetch / 'archive.tar.zst')
    assert record(origin) is None
    assert (origin.folder / 'runtime/program-releases/codex/state.json').read_bytes() == authorized.daily


def test_an_attempt_interrupted_after_it_starts_keeps_its_authorization_spent(origin, authorized):
    def interrupted(ship, row, pin, day, consume):
        consume()
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        use(origin, authorized, interrupted)
    assert (record(origin)['state'], record(origin)['qualification']) == ('consumed', None)
    with pytest.raises(codex.Refused, match='outcome unknown'):
        use(origin, authorized, lambda *a: pytest.fail('no second attempt'))
    assert (origin.folder / 'runtime/program-releases/codex/state.json').read_bytes() == authorized.daily


def test_no_attempt_due_or_a_failure_before_it_leaves_the_authorization_unspent(origin, authorized, monkeypatch):
    result = use(origin, authorized, lambda ship, row, pin, day, consume: 'deferred')
    assert (result['state'], result['outcome']) == ('verified', 'deferred')
    authorized.publisher.seen.clear()
    authorized.publisher.urls[f'{signing.REPOSITORY}/releases/download/{TAG}/codex-package-{TARGET}.tar.zst'
                              '.sigstore'] = encoded(bundle(authorized.digest, '0.177.0'))  # another release's signer
    with pytest.raises(codex.Held) as held:
        use(origin, authorized, lambda *a: pytest.fail('nothing is qualified that did not verify'))
    assert held.value.reason is codex.Reason.SIGNATURE and record(origin)['state'] == 'verified'
    assert (origin.folder / 'runtime/program-releases/codex/state.json').read_bytes() == authorized.daily
    authorized.publisher.set(NEWER)
    authorized.publisher.urls[BY_TAG] = authorized.publisher.urls.pop(codex.LATEST)
    monkeypatch.setattr(codex, 'AUTHORIZED', ((TAG, TARGET, hashlib.sha256(authorized.publisher.archive).hexdigest()),))

    def spent(ship, row, pin, day, consume):
        consume()
        return 'held'

    assert use(origin, authorized, spent, digest=codex.AUTHORIZED[0][2])['state'] == 'consumed'


@pytest.mark.parametrize('tag,digest,reason', [
    ('rust-v0.177.0', None, 'no reviewed authorization'),
    (TAG, '0' * 64, 'no reviewed authorization'),
    (TAG.upper(), None, 'no reviewed authorization'),
])
def test_only_the_reviewed_tag_and_archive_are_taken(origin, monkeypatch, tag, digest, reason):
    authorized = authorize(origin, monkeypatch, Publisher(archive=OPAQUE))
    with pytest.raises(codex.Refused, match=reason):
        use(origin, authorized, lambda *a: pytest.fail('not authorized'), digest=digest, tag=tag)
    assert authorized.publisher.seen == [] and record(origin) is None


def test_the_authorization_holds_before_any_request_without_its_preconditions(origin, monkeypatch):
    authorized = authorize(origin, monkeypatch, Publisher(archive=OPAQUE))
    monkeypatch.setattr(codex.platform, 'machine', lambda: 'aarch64')
    with pytest.raises(codex.Refused, match='no reviewed authorization'):
        use(origin, authorized, lambda *a: pytest.fail('another target'))
    monkeypatch.setattr(codex.platform, 'machine', lambda: 'x86_64')
    with pytest.raises(codex.Refused, match='tended'):
        codex.qualify_authorized(replace(origin.ship, tended_by='tender'), TAG, authorized.digest)
    monkeypatch.setattr(codex, 'AUTHORIZED', (('rust-v0.166.0', TARGET, authorized.digest),))
    with pytest.raises(codex.Refused, match='not newer'):
        use(origin, authorized, lambda *a: pytest.fail('no downgrade'), tag='rust-v0.166.0')
    monkeypatch.setattr(codex, 'AUTHORIZED', ((TAG, TARGET, authorized.digest),))
    with release_discovery.poll_lock(origin.folder / 'runtime/program-releases/codex/poll.lock') as held:
        assert held
        with pytest.raises(codex.Refused, match='lock is held'):
            use(origin, authorized, lambda *a: pytest.fail('the batch holds the lock'))
    text = (origin.folder / 'ship.toml').read_text()
    (origin.folder / 'ship.toml').write_text(text[:text.index('[release_verifier]')])
    origin.ship = load(origin.folder)
    with pytest.raises(codex.Held):
        use(origin, authorized, lambda *a: pytest.fail('no verifier'))
    assert authorized.publisher.seen == [] and record(origin) is None


def test_the_one_use_attempt_runs_the_real_fixed_cases_in_the_disposable_only(origin, authorized, monkeypatch,
                                                                              disposable):
    declaration = (origin.folder / 'ship.toml').read_bytes()
    measured = []

    def measure(case, copied, *_):
        assert record(origin)['state'] == 'consumed'
        candidate = copied.program_pins['codex']
        assert candidate.sha256 == record(origin)['candidate']['bundle_digest'] != origin.stable['sha256']
        measured.append(case)
        return case.encode()

    monkeypatch.setattr(codex_cases, 'driver', lambda *args: nullcontext((None, measure)))
    result = codex.qualify_authorized(origin.ship, TAG, authorized.digest, fetcher=authorized.publisher.fetcher,
                                      clock=lambda: TOMORROW)
    assert measured == list(codex_cases.CASES) and result['qualification'] == 'passed'
    assert (origin.folder / 'ship.toml').read_bytes() == declaration and len(disposable) == 1
    assert (origin.folder / 'runtime/program-releases/codex/state.json').read_bytes() == authorized.daily
    release = codex.release(result['candidate'], codex_cases.contract())
    receipt = release_qualification.retained_receipt(origin.ship, release, 'codex-release')
    assert receipt is not None and set(receipt['cases']) == set(codex_cases.CASES)  # the one canonical receipt
    with pytest.raises(codex.Refused):
        codex.qualify_authorized(origin.ship, TAG, authorized.digest, fetcher=authorized.publisher.fetcher)
    assert len(disposable) == 1


def test_a_spent_claim_comes_before_the_qualification_claim_and_only_when_an_attempt_is_due():
    from quarterdeck.release_qualification import _batch_claim

    events = []
    state = SimpleNamespace(used_date=None, failures=0, result='')
    claim = _batch_claim('2030-01-02', lambda: events.append('spent'))
    with pytest.raises(TypeError):  # SimpleNamespace is no dataclass: only the order matters here
        claim(state, None, lambda value: events.append('claimed'))
    assert events == ['spent']
    events.clear()
    assert _batch_claim('2030-01-02', lambda: events.append('spent'))(
        SimpleNamespace(used_date='2030-01-02', failures=0, result=''), None, events.append) is None
    assert events == []
    with pytest.raises(release_qualification.Held):
        release_qualification.qualify_fixed(None, None, SimpleNamespace(program='codex', contract=codex_cases.contract()),
                                            'codex-release', consume=lambda: None)


@pytest.mark.parametrize('outcome,code,words', [
    ({'state': 'consumed', 'outcome': 'passed'}, 0, 'qualification passed: Codex 0.177.1'),
    ({'state': 'consumed', 'outcome': 'held'}, 1, 'qualification held'),
    ({'state': 'verified', 'outcome': 'deferred'}, 3, 'not spent'),
    (codex.Refused('this authorization was spent at x'), 2, 'refused: this authorization was spent'),
    (codex.Held(codex.Reason.SIGNATURE), 2, 'held: archive signature did not verify; the authorization is not spent'),
    (codex.Held(codex.Reason.SIGNATURE, 'Error: no match'), 2,
     'held: archive signature did not verify (the verifier said: Error: no match); the authorization is not spent'),
])
def test_the_operator_command_names_what_happened(monkeypatch, outcome, code, words):
    from quarterdeck import cli

    row = {'path': 'runtime/programs/x/bin/codex', 'bundle_digest': 'b' * 64, 'version': NEWER, 'target': TARGET,
           'archive_sha256': 'a' * 64}

    def qualify(ship, tag, digest):
        assert (tag, digest) == (TAG, 'a' * 64)
        if isinstance(outcome, Exception):
            raise outcome
        return {**outcome, 'candidate': row, 'consumed_at': 'then'}

    monkeypatch.setattr(cli, 'load_ship', lambda args: SimpleNamespace())
    monkeypatch.setattr('quarterdeck.tended_access.caller', lambda: None)
    monkeypatch.setattr('quarterdeck.post_sender.seat_session', lambda ship, **_: None)
    monkeypatch.setattr(codex, 'qualify_authorized', qualify)
    args = SimpleNamespace(program='codex', tag=TAG, archive_sha256='a' * 64)
    assert words in cli.cmd_release_qualify_authorized(args) and getattr(args, 'exit_code', 0) == code
    with pytest.raises(ShipError, match='no reviewed one-use'):
        cli.cmd_release_qualify_authorized(SimpleNamespace(program='opencode', tag=TAG, archive_sha256='a' * 64))
    monkeypatch.setattr('quarterdeck.tended_access.caller', lambda: 'worker')
    with pytest.raises(ShipError, match='operator shell'):
        cli.cmd_release_qualify_authorized(args)


def test_the_spent_authorization_is_removed_and_only_the_new_archive_has_an_initial_entry(monkeypatch):
    entry, initial = codex.AUTHORIZED
    assert initial == ('rust-v0.180.0', TARGET, 'dcc97abc0a36f577c9705f9906e3fdfb041561389dacf1e1ed18e3f09f0128a1')
    assert isinstance(entry, codex.DailySecond)
    assert (entry.tag, entry.target, entry.reason) == ('rust-v0.178.0', TARGET, 'delivery-unconfirmed')
    monkeypatch.setattr(codex, '_target', lambda: entry.target)
    with pytest.raises(codex.Refused, match='no reviewed authorization'):
        codex.qualify_authorized(SimpleNamespace(tended_by=None), entry.tag, entry.archive_sha256)
