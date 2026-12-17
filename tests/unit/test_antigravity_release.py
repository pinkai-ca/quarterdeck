"""Generated Antigravity releases, simulated proof and pin changes. No program or network runs: the transfer is
exercised against generated header and body bytes through local pipes, with curl itself never started.

Every manifest, archive and copy here is generated. The manifest URL, its three fields, the SHA-512 encoding and
the archive host and path are Security's reading of 24 November 2026; the archive's single executable at its root is
the measurement of 17 December 2026, which ships as the adapter's default and is tested as that default. Most tests
give a broader generated two-file layout explicitly."""

from contextlib import contextmanager
from dataclasses import asdict, fields, replace
from datetime import UTC, datetime, timedelta
import base64
import hashlib
from io import BytesIO
import json
import math
import os
import re
import stat
import subprocess
import tarfile

import pytest

from quarterdeck import program_bundle, release_chain as chain
from quarterdeck.harness import antigravity_release as release, claude_release
from quarterdeck.harness import release_sources
from quarterdeck.ship import ProgramPin


START = datetime(2030, 1, 1, 12, tzinfo=UTC)
DUE = START + release.DAY
ROUTE = chain.Route('antigravity', 'synthetic', ('launch',), frozenset({'launch'}), 'test-v1', True, True)
CODE = dict(commit='a' * 40, tree='b' * 40)
BASE = 'https://storage.googleapis.com/antigravity-public/antigravity-cli/'
URL = BASE + '1.5.16-5250855658717184/linux-x64/cli_linux_x64.tar.gz'
NEXT = BASE + '1.5.17-5250855658717999/linux-x64/cli_linux_x64.tar.gz'
LAYOUT = release.Layout('bin/agy')
MEASURED = release.Layout('antigravity', alone=True)  # as measured on 17 December 2026
DEFAULT = object()  # the lab builds its adapter without a layout, so the adapter's own default applies
MEMBERS = [('bin', 'dir', 0o755, b''), ('bin/agy', 'file', 0o755, b'generated program'),
           ('share/note', 'file', 0o644, b'generated note')]


def sha(data, name='sha256'):
    return hashlib.new(name, data).hexdigest()


def tarball(members):
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as package:
        for name, kind, mode, data in members:
            info = tarfile.TarInfo(name)
            info.mode = mode
            if kind == 'file':
                info.size = len(data)
                package.addfile(info, BytesIO(data))
                continue
            info.type = dict(dir=tarfile.DIRTYPE, sym=tarfile.SYMTYPE, link=tarfile.LNKTYPE,
                             char=tarfile.CHRTYPE, fifo=tarfile.FIFOTYPE)[kind]
            info.linkname = data.decode() if kind in ('sym', 'link') else ''
            package.addfile(info)
    return buffer.getvalue()


def stored(data):
    md5 = base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()
    return [('Content-Length', str(len(data))), ('ETag', '"generated"'), ('x-goog-hash', 'crc32c=abcd'),
            ('x-goog-hash', 'md5=' + md5), ('x-goog-generation', '1797392992988361')]


def manifest(version, url, data, **extra):
    return json.dumps(dict(version=version, url=url, sha512=sha(data, 'sha512'), **extra)).encode()


def bundle(programs, version, files):
    root = programs / f'antigravity-{version}-{"d" * 64}'
    root.mkdir(mode=0o700)
    for path, (mode, data) in files.items():
        (root / path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        (root / path).write_bytes(data)
        (root / path).chmod(mode)
    for folder in sorted((p for p in root.rglob('*') if p.is_dir()), key=lambda p: -len(p.parts)):
        folder.chmod(0o500)
    root.chmod(0o500)
    return ProgramPin('antigravity', root / 'bin/agy', program_bundle.bundle_digest(root, 'bin/agy'), root)


def rehearsal(candidate, prior):
    return dict(cases=dict(launch=dict(verdict='passed')), teardown=dict.fromkeys(chain.TEARDOWN, 0),
                delivered=True, fence_unchanged=True, contract=ROUTE.contract, code=CODE,
                candidate=dict(**vars(candidate), verified=True), baseline=dict(**vars(prior), verified=True))


def proof(old, pin, staged, look, when):
    programs = old.bundle.parent
    candidate = release.describe(pin, programs).artifact
    prior = release.describe(old, programs).artifact
    identity = chain.identity_of(ROUTE, candidate=candidate, baseline=prior, code=CODE, pool='generated', staged=staged)
    evidence = chain.normalized(ROUTE, rehearsal(candidate, prior))
    record = chain.Record('antigravity', candidate.version, candidate.digest, look.at.isoformat(), chain.COUNTED,
                          identity=identity, outcome='passed', spend=dict(rehearsal=dict(at=when.isoformat())),
                          wait_until=look.wait_until.isoformat(),
                          recovery_at=look.recovery_at and look.recovery_at.isoformat(),
                          rehearsal=dict(evidence=evidence, complete=True, eligible=True, reasons=[]))
    for phase, token in [('counted', '1'), ('ordinary', '2')]:
        record.spend[phase] = dict(day=look.at.date().isoformat(), at=when.isoformat(), claim=token * 32, entry='daily')
        claim = chain.claim_of(record, phase)
        detail = dict(phase=phase, checked=True)
        setattr(record, phase + '_result', dict(outcome='passed', claim=claim, proof=detail,
                                                sha256=sha(chain.canonical(detail))))
    return record


class Lab:
    def __init__(self, runtime):
        self.runtime = runtime
        self.programs = runtime / 'programs'
        self.programs.mkdir(mode=0o700)
        self.old = self.current = bundle(self.programs, '1.5.15', {'bin/agy': (0o500, b'previous program')})
        self.generation = 'first'
        self.clock = START
        self.elapsed = 0
        self.calls = []
        self.syncs = []
        self.actions = []
        self.receipts = {}
        self.sent = []
        self.archives = {URL: tarball(MEMBERS)}
        self.manifest = manifest('1.5.16', URL, self.archives[URL], size=1)
        self.modify = lambda response: None
        self.before_start = self.after_proof = lambda: None
        self.fail = set()
        self.cut_alarm = False
        self.layout = LAYOUT
        self.slept = []
        self.on_sleep = lambda: None
        self.sleep_moves = ('wall', 'monotonic')  # which clocks the generated minute moves

    def sleep(self, seconds):
        self.slept.append(seconds)
        if 'wall' in self.sleep_moves:
            self.clock += timedelta(seconds=seconds)
        if 'monotonic' in self.sleep_moves:
            self.elapsed += seconds
        self.on_sleep()

    def archive(self, members, url=URL, version='1.5.16'):
        self.archives[url] = tarball(members)
        self.manifest = manifest(version, url, self.archives[url])

    def advance(self, seconds):
        self.clock += timedelta(seconds=seconds)
        self.elapsed += seconds

    def sync(self, fd):
        if 'sync' in self.fail:
            raise OSError
        self.syncs.append(stat.S_IMODE(os.fstat(fd).st_mode))
        os.fsync(fd)

    @contextmanager
    def transfer(self, method, url, *, limit, remaining, redirects, proxies, credentials, header_limit, revalidate):
        assert redirects is proxies is credentials is False and revalidate is True
        assert header_limit == release.discovery.METADATA_BYTES and 0 < remaining() <= 300
        assert method == 'GET' and url == release.MANIFEST or method in ('GET', 'HEAD') and url.startswith(BASE)
        self.calls.append((method, url, limit))
        body = self.manifest if url == release.MANIFEST else self.archives.get(url, b'')
        response = BytesIO(body if method == 'GET' else b'')
        response.status = 200
        response.url = url
        response.headers = [] if url == release.MANIFEST else stored(self.archives.get(url, b'x'))
        with response:
            self.modify(response)
            yield response

    def prove(self, old, pin, staged, look, *, start, remaining):
        assert pin.verified().read_bytes() == b'generated program'
        assert staged.release_identity in {sha(data) for data in self.archives.values()}
        assert remaining('verified') > 0
        self.before_start()
        start()
        self.actions.append('prove')
        self.record = proof(old, pin, staged, look, self.clock)
        self.after_proof()
        return self.record

    def publish(self, expected, candidate, *, key, remaining):
        self.actions.append('publish')
        assert self.current == expected and remaining() > 0
        self.current = candidate
        self.generation = 'second'
        self.receipts[key] = release.Receipt(key, expected, candidate, self.generation, self.clock)
        return self.receipts[key]

    def rollback(self, expected, prior, *, key, generation):
        self.actions.append('rollback')
        assert prior == self.old and key.endswith('.alarm')
        if self.generation != generation or self.current != expected:
            return 'superseded'
        self.current = prior
        return 'restored'

    def alarm(self, role, key, version, reason):
        if self.cut_alarm:
            raise Cut  # the process ends here, as a crash would
        self.sent.append((role, key, version, reason))
        return True

    def adapter(self):
        given = {} if self.layout is DEFAULT else dict(layout=self.layout)
        return release.Adapter(self.runtime, self.transfer, self.sync, lambda: self.current, self.prove,
                               self.publish, self.receipts.get, self.rollback, self.alarm,
                               lambda: self.clock, lambda: self.elapsed, sleep=self.sleep, **given)

    def discover(self, at=None):
        return self.adapter().daily(chain.Look(at or self.clock), ROUTE, CODE, 'generated')

    def finish(self, version='1.5.16'):
        return self.adapter().continue_wait(version, ROUTE, CODE, 'generated')

    def daily(self):
        status = self.discover()
        assert 'waiting 24 hours' in status
        self.advance(86400)
        return self.finish()

    def resume(self):
        return self.adapter().resume()

    def roles(self):
        return [sent[0] for sent in self.sent]

    def staged(self):
        return sorted(p.name for p in self.programs.iterdir())


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


# -- the measured source, and nothing unmeasured ---------------------------------------------------------------------

def test_the_source_and_the_layout_are_exactly_the_measured_ones():
    assert release.MANIFEST == ('https://antigravity-cli-auto-updater-974169037036.us-central1.run.app'
                                '/manifests/linux_amd64.json')
    measured = manifest('1.5.16', 'https://storage.googleapis.com/antigravity-public/antigravity-cli/'
                        '1.5.16-5250855658717184/linux-x64/cli_linux_x64.tar.gz', b'')
    found = json.loads(measured)
    found['sha512'] = ('3dee9f26e298156db673f6ce2a0f5dfed5b30006e04ceb9809c68070e7b717587b33a3da0f8bc2e'
                       'da45af81a50bc8b14c82b28ae5832bcfe3e7fd49397117b31')
    assert release.parse_manifest(json.dumps(found).encode()).version == '1.5.16'
    # The adapter's default is exactly the measured layout: the one member at the root, and nothing beside it.
    assert type(release.LAYOUT) is release.Layout and release.LAYOUT == MEASURED
    assert (release.LAYOUT.entry, release.LAYOUT.alone) == ('antigravity', True)
    assert release.Adapter.__dataclass_fields__['layout'].default is release.LAYOUT
    # The measured sizes (1.5.32): the member and the archive fit the bounds.
    assert release.UNPACKED_BYTES >= 355_177_448 and release.discovery.PROGRAM_BYTES >= 126_349_382


def test_an_explicit_absent_layout_still_holds_before_any_request(lab):
    lab.layout = None
    with pytest.raises(release.Hold, match='layout not shipped'):
        lab.discover()
    assert not lab.calls and lab.current == lab.old


def test_the_source_is_declared_unsigned_and_single_and_waits_a_day(tmp_path):
    assert release_sources.SOURCE_PROOFS['antigravity'] == release_sources.SourceProof(signed=False, independent=False)
    assert release_sources.wait_end('antigravity', START) == DUE
    look = chain.Look(START, DUE, DUE + timedelta(days=1))
    assert release_sources.confirmed_recovery(tmp_path, 'antigravity', look, {'candidate': {'version': '1.5.16'}}) \
        is False  # no durable start: a timestamp alone moves no deadline


@pytest.mark.parametrize('bad', [
    b'', b'not json', b'[]', b'{"version": "1.5.16", "version": "1.5.16", "url": "", "sha512": ""}',
    'missing-url', 'empty-sha', 'upper-sha', 'short-sha', 'http', 'other-host', 'other-prefix', 'other-version',
    'query', 'other-platform', 'v-version', 'oversized'])
def test_bounded_strict_manifest(lab, bad):
    data = lab.archives[URL]
    if isinstance(bad, str):
        fields = dict(version='1.5.16', url=URL, sha512=sha(data, 'sha512'))
        if bad == 'missing-url':
            del fields['url']
        elif bad == 'empty-sha':
            fields['sha512'] = ''
        elif bad == 'upper-sha':
            fields['sha512'] = fields['sha512'].upper()
        elif bad == 'short-sha':
            fields['sha512'] = fields['sha512'][:64]
        elif bad == 'http':
            fields['url'] = URL.replace('https', 'http')
        elif bad == 'other-host':
            fields['url'] = URL.replace('storage.googleapis.com', 'storage.example.com')
        elif bad == 'other-prefix':
            fields['url'] = URL.replace('antigravity-public', 'antigravity-private')
        elif bad == 'other-version':
            fields['url'] = URL.replace('1.5.16-', '1.5.17-')
        elif bad == 'query':
            fields['url'] = URL + '?x=1'
        elif bad == 'other-platform':
            fields['url'] = URL.replace('linux-x64/', 'darwin-arm64/')
        elif bad == 'v-version':
            fields['version'] = 'v1.5.16'
        bad = json.dumps(fields).encode() + (b' ' * 70000 if bad == 'oversized' else b'')
    lab.manifest = bad
    with pytest.raises(release.Hold):
        lab.discover()
    assert lab.calls == [('GET', release.MANIFEST, 65536)] and lab.current == lab.old
    assert lab.staged() == [lab.old.bundle.name]


# -- staging ---------------------------------------------------------------------------------------------------------

def test_the_whole_route_waits_rereads_tests_and_publishes_a_verified_read_only_bundle(lab):
    assert 'waiting 24 hours' in lab.discover() and not lab.actions
    lab.advance(86400)
    status = lab.finish()
    assert 'published' in status and release.ASSURANCE in status
    assert [call[:2] for call in lab.calls] == [('GET', release.MANIFEST), ('GET', URL)] * 4
    assert lab.actions == ['prove', 'publish']
    copy = release.describe(lab.current, lab.programs)
    assert copy.version == '1.5.16' and copy.raw == sha(lab.archives[URL]) and copy.entry == 'bin/agy'
    root = lab.current.bundle
    assert stat.S_IMODE(root.stat().st_mode) == 0o500
    assert stat.S_IMODE((root / 'bin/agy').stat().st_mode) == 0o500
    assert stat.S_IMODE((root / 'share/note').stat().st_mode) == 0o400
    assert stat.S_IMODE((root / 'share').stat().st_mode) == 0o500
    assert lab.old.verified() and lab.staged() == sorted([lab.old.bundle.name, root.name])
    assert lab.resume() == [('1.5.16', 'waiting', (DUE + release.HOUR).isoformat())]


@pytest.mark.parametrize('fault', ['none', 'flat', 'other-program', 'tampered'])
def test_promotion_requires_a_verified_previous_copy(lab, fault):
    if fault == 'none':
        lab.current = None
    elif fault == 'flat':
        flat = lab.programs / 'agy'
        flat.write_bytes(b'flat')
        lab.current = ProgramPin('antigravity', flat, sha(b'flat'))
    elif fault == 'other-program':
        lab.current = replace(lab.old, name='grok')
    else:
        lab.old.bundle.chmod(0o700)
        (lab.old.bundle / 'extra').write_bytes(b'x')
        lab.old.bundle.chmod(0o500)
    with pytest.raises((release.Hold, release.ShipError)):
        lab.discover()
    assert not lab.calls and not lab.actions


@pytest.mark.parametrize('fault', ['digest', 'redirect', 'url', 'short', 'long', 'new-proof', 'encoding',
                                   'no-length', 'space', 'sync'])
def test_a_bad_archive_keeps_the_default_and_leaves_nothing_staged(lab, monkeypatch, fault):
    if fault == 'digest':
        lab.manifest = manifest('1.5.16', URL, b'other bytes')
    if fault == 'space':
        monkeypatch.setattr(release.write_bound, 'disk_space', lambda path: (0, 1000))
    if fault == 'sync':
        lab.fail.add('sync')

    def modify(response):
        if response.url != URL:
            return
        if fault == 'redirect':
            response.status = 302
        elif fault == 'url':
            response.url += '?elsewhere'
        elif fault in ('short', 'long'):
            size = len(lab.archives[URL]) + (1 if fault == 'short' else -1)
            response.headers[0] = ('Content-Length', str(size))
        elif fault == 'new-proof':
            response.headers.append(('Content-Digest', 'generated'))
        elif fault == 'encoding':
            response.headers.append(('Content-Encoding', 'gzip'))
        elif fault == 'no-length':
            response.headers.pop(0)

    lab.modify = modify
    with pytest.raises(release.Hold):
        lab.discover()
    assert lab.current == lab.old and not lab.actions and not lab.sent
    assert lab.staged() == [lab.old.bundle.name]


@pytest.mark.parametrize('members', [
    [('bin/agy', 'sym', 0o777, b'/bin/sh')],
    [('bin/real', 'file', 0o755, b'x'), ('bin/agy', 'link', 0o755, b'bin/real')],
    [('/bin/agy', 'file', 0o755, b'x')],
    [('bin/../agy', 'file', 0o755, b'x'), ('bin/agy', 'file', 0o755, b'x')],
    [('bin/agy', 'file', 0o755, b'x'), ('dev', 'char', 0o644, b'')],
    [('bin/agy', 'file', 0o755, b'x'), ('fifo', 'fifo', 0o644, b'')],
    [('bin/agy', 'file', 0o4755, b'x')],
    [('bin/agy', 'file', 0o755, b'x'), ('bin/agy', 'file', 0o755, b'y')],
    [('bin/agy', 'file', 0o755, b'x'), ('bin/agy/inner', 'file', 0o644, b'y')],
    [('bin/agy', 'file', 0o644, b'not executable')],
    [('bin/other', 'file', 0o755, b'no entry')],
    [('bin/a gy', 'file', 0o755, b'x')],
], ids=['symlink', 'hardlink', 'absolute', 'parent', 'device', 'fifo', 'setuid', 'duplicate', 'file-as-folder',
        'entry-not-executable', 'no-entry', 'odd-name'])
def test_unpacking_refuses_every_unsafe_or_unexpected_member(lab, members):
    lab.archive(members)
    with pytest.raises(release.Hold):
        lab.discover()
    assert lab.current == lab.old and not lab.actions and lab.staged() == [lab.old.bundle.name]


@pytest.mark.parametrize('cap', ['entries', 'bytes', 'gzip'])
def test_unpacking_is_bounded_and_refuses_a_broken_archive(lab, monkeypatch, cap):
    if cap == 'entries':
        monkeypatch.setattr(release, 'ENTRIES', 2)
    elif cap == 'bytes':
        monkeypatch.setattr(release, 'UNPACKED_BYTES', 20)
    else:
        lab.archives[URL] = b'\x1f\x8b' + b'broken' * 10
        lab.manifest = manifest('1.5.16', URL, lab.archives[URL])
    with pytest.raises(release.Hold, match='layout refused'):
        lab.discover()
    assert lab.staged() == [lab.old.bundle.name]


def test_equal_only_reports_and_older_alarms(lab):
    lab.manifest = manifest('1.5.15', BASE + '1.5.15-1/linux-x64/cli_linux_x64.tar.gz', b'x')
    assert 'equal to default' in lab.discover()
    lab.advance(86400)
    lab.manifest = manifest('1.5.14', BASE + '1.5.14-1/linux-x64/cli_linux_x64.tar.gz', b'x')
    assert 'publisher rollback' in lab.discover()
    assert lab.roles() == ['security', 'desk'] and not lab.actions  # no watch: an alarm, nothing to restore


# -- the day's wait and the rereads ----------------------------------------------------------------------------------

def test_the_wait_is_exact_and_no_test_runs_before_it_ends(lab):
    status = lab.discover()
    assert START.isoformat() in status and DUE.isoformat() in status
    with pytest.raises(release.Hold, match='already used'):
        lab.discover()
    lab.advance(86399)
    assert lab.resume() == [('1.5.16', lab.finish(), DUE.isoformat())]
    assert 'waiting 24 hours' in lab.finish() and not lab.actions
    lab.advance(1)
    assert 'published' in lab.finish()
    assert lab.record.look_at == START.isoformat() and lab.record.wait_until == DUE.isoformat()
    with pytest.raises(release.Hold, match='already spent'):
        lab.finish()


@pytest.mark.parametrize('change', ['manifest', 'bytes', 'missing'])
@pytest.mark.parametrize('when', ['before-test', 'before-move'])
def test_a_change_at_either_reread_holds_and_alarms(lab, change, when):
    def apply():
        if change == 'manifest':
            lab.manifest = manifest('1.5.16', URL, b'different')
        elif change == 'bytes':  # the same length and stored metadata, other bytes
            flipped = lab.archives[URL][:-1] + bytes([lab.archives[URL][-1] ^ 1])

            def swap(response):
                if response.url == URL and response.getvalue():
                    response.seek(0)
                    response.write(flipped)
                    response.seek(0)
            lab.modify = swap
        else:
            lab.modify = lambda response: response.url == URL and setattr(response, 'status', 404)

    lab.discover()
    lab.advance(86400)
    if when == 'before-test':
        apply()
    else:
        lab.after_proof = apply
    reason = dict(manifest='manifest changed', bytes='SHA-512 changed', missing='missing on reread')[change]
    with pytest.raises(release.Hold, match=reason):
        lab.finish()
    assert lab.roles() == ['security', 'desk']
    assert lab.actions == ([] if when == 'before-test' else ['prove']) and lab.current == lab.old


@pytest.mark.parametrize('when', ['before-test', 'after-testing-starts'])
def test_newest_wins_a_higher_latest_supersedes_the_pending_version_visibly(lab, when):
    def newer():
        lab.archives[NEXT] = tarball(MEMBERS + [('share/new', 'file', 0o644, b'new')])
        lab.manifest = manifest('1.5.17', NEXT, lab.archives[NEXT])
    lab.discover()
    lab.advance(86400)
    if when == 'before-test':
        newer()
    else:
        lab.after_proof = newer
    with pytest.raises(release.Hold, match='superseded .* by 1.5.17, never promoted'):
        lab.finish()
    assert lab.current == lab.old and not lab.sent and NEXT not in [url for _, url, _ in lab.calls]
    assert lab.actions == ([] if when == 'before-test' else ['prove'])
    assert window_of(lab).superseded['version'] == '1.5.17'
    place = chain.folder(lab.runtime, 'antigravity-watch')
    assert [line for _, line, _ in lab.resume()] == [window_of(lab).status(*release.Pending.read(place, '1.5.16'))]
    with pytest.raises(release.Hold, match='never promoted|already spent'):
        lab.finish()
    place = chain.folder(lab.runtime, 'antigravity-watch')
    assert release.Sighting.read(place, '1.5.17').release.url == NEXT  # its first sight, nothing fetched


def test_a_detected_change_during_the_wait_blocks_even_if_restored(lab):
    lab.discover()
    lab.advance(50000)
    original = lab.manifest
    lab.manifest = manifest('1.5.16', URL, b'different')
    with pytest.raises(release.Hold, match='manifest changed'):
        lab.discover()
    lab.manifest = original
    lab.advance(36400)
    with pytest.raises(release.Hold, match='previous source change'):
        lab.finish()
    assert lab.current == lab.old and not lab.actions


def window_of(lab, version='1.5.16'):
    place = chain.folder(lab.runtime, 'antigravity-watch')
    return release.Window.read(place, *release.Pending.read(place, version))


def test_only_the_next_daily_look_recovers_an_unspent_miss(lab):
    lab.discover()
    lab.advance(86400 + 600)
    version, status, due = lab.resume()[0]
    assert version == '1.5.16' and due is None and 'no continuation recorded' in status
    with pytest.raises(release.Hold, match='no continuation recorded'):
        lab.finish()
    origin = lab.clock + timedelta(seconds=50000)
    lab.advance(50000)
    assert 'published' in lab.discover(origin)
    window = window_of(lab)
    assert window.schedule['look'] == lab.record.recovery_at == origin.isoformat()
    assert lab.record.deadline('published') == origin + release.HOUR
    with pytest.raises(release.Hold, match='already spent'):
        lab.finish()


def test_a_stranded_wait_is_superseded_by_a_newer_release(lab):
    lab.discover()
    lab.advance(86400)
    lab.before_start = lambda: lab.advance(600)
    with pytest.raises(release.Hold, match='budget exhausted'):
        lab.finish()
    lab.before_start = lambda: None
    lab.archives[NEXT] = tarball(MEMBERS + [('share/new', 'file', 0o644, b'new')])
    lab.manifest = manifest('1.5.17', NEXT, lab.archives[NEXT])
    assert '1.5.17 waiting' in lab.discover()
    saved = window_of(lab)
    assert saved.superseded['version'] == '1.5.17' and saved.miss  # newest wins before the newer one is staged
    with pytest.raises(release.Hold, match='never promoted'):
        lab.finish()


# -- the day's watch, rollback and alarms -----------------------------------------------------------------------------

def published(lab):
    assert 'published' in lab.daily()
    lab.calls.clear()
    lab.advance(3600)


def through_the_day(lab):
    """Every hourly check from the first to the last, whose next is the day's end; then the end."""
    for hour in range(23):
        if hour:
            lab.advance(3600)
        assert lab.resume()[0][1] == 'unchanged'
    lab.advance(3600)
    return lab.resume()[0][1]


def test_an_unchanged_hour_reads_the_manifest_and_the_whole_archive(lab):
    published(lab)
    assert lab.resume()[0][1] == 'unchanged'
    assert [c[:2] for c in lab.calls] == [('GET', release.MANIFEST), ('GET', URL)]
    assert lab.current != lab.old and not lab.sent


def test_after_supersession_the_watch_is_object_only_with_both_manifests_kept(lab):
    published(lab)
    lab.manifest = manifest('1.5.17', NEXT, b'next')
    assert lab.resume()[0][1] == 'object only, not listed, archive verified by a full read'
    assert [c[:2] for c in lab.calls] == [('GET', release.MANIFEST), ('GET', URL)]
    assert lab.current != lab.old and not lab.sent
    watch = release.Watch.read(chain.folder(lab.runtime, 'antigravity-watch'), '1.5.16')
    assert watch.evidence == 'object only, not listed' and watch.outcome.startswith('object only, not listed')
    assert watch.superseding['manifest'] == lab.manifest.decode()
    assert release.FirstReading.read(chain.folder(lab.runtime, 'antigravity-watch'), '1.5.16').manifest
    lab.advance(3600)
    lab.calls.clear()
    assert lab.resume()[0][1].startswith('object only, not listed')
    assert ('GET', URL) in [c[:2] for c in lab.calls] and ('HEAD', URL) not in [c[:2] for c in lab.calls]


@pytest.mark.parametrize('change', ['manifest', 'bytes'])
def test_a_change_during_the_watch_restores_the_previous_copy_and_alarms(lab, change):
    published(lab)
    if change == 'manifest':
        lab.manifest = manifest('1.5.16', URL, b'different')
    else:  # its metadata changes with its bytes: the HEAD leads to a full read, which proves the change
        flip(lab)
        swap = lab.modify

        def both(response):
            swap(response)
            if response.url == URL:
                response.headers[1] = ('ETag', '"new"')
        lab.modify = both
    assert 'restored' in lab.resume()[0][1]
    assert lab.current == lab.old and lab.roles() == ['security', 'desk']
    assert lab.actions.count('rollback') == 1 and not lab.resume()


@pytest.mark.parametrize('code', [403, 404, 410])
def test_a_withdrawal_is_confirmed_a_minute_later_then_restores(lab, code):
    published(lab)
    lab.modify = lambda response: response.url == URL and setattr(response, 'status', code)
    assert lab.resume()[0][1] == 'confirmation due'
    lab.advance(60)
    assert 'withdrawal confirmed' in lab.resume()[0][1]
    assert lab.current == lab.old and lab.roles() == ['security', 'desk']


@pytest.mark.parametrize('issue', [302, 503, 'tls', 'length', 'interrupted', 'wrong-url'])
def test_unconfirmed_is_never_a_withdrawal_or_a_restore_and_alarms_once(lab, issue):
    published(lab)
    lab.manifest = manifest('1.5.17', NEXT, b'next')  # off the listing: every hour reads the archive in full

    def modify(response):
        if response.url != URL:
            return
        if issue == 'tls':
            raise OSError
        if issue == 'length':
            response.headers[0] = ('Content-Length', str(len(lab.archives[URL]) + 1))
        elif issue == 'interrupted':
            response.read = lambda n: (_ for _ in ()).throw(ConnectionResetError())
        elif issue == 'wrong-url':
            response.url += '?moved'
        else:
            response.status = issue
    lab.modify = modify
    assert lab.resume()[0][1] == 'unconfirmed'
    assert lab.current != lab.old and 'rollback' not in lab.actions
    assert [reason for *_, reason in lab.sent] == [release.UNABLE] * 2 and lab.roles() == ['security', 'desk']
    lab.advance(3600)
    assert lab.resume()[0][1] == 'repeatedly unconfirmed'
    assert len(lab.sent) == 2  # one durable alarm per watch, backed off
    lab.advance(86400)
    assert lab.resume()[0][1].startswith('watch expired, unresolved: ')


def test_metadata_alone_proves_no_change_of_bytes(lab):
    published(lab)
    lab.modify = lambda response: response.url == URL and response.headers.__setitem__(1, ('ETag', '"new"'))
    assert lab.resume()[0][1] == 'unchanged'
    assert ('GET', URL) in [c[:2] for c in lab.calls] and lab.current != lab.old and not lab.sent


@pytest.mark.parametrize('back', ['same', 'lower'])
def test_a_manifest_back_after_a_known_supersession_is_a_publisher_rollback(lab, back):
    published(lab)
    original = lab.manifest
    lab.manifest = manifest('1.5.17', NEXT, b'next')
    lab.resume()
    lab.advance(3600)
    lab.manifest = original if back == 'same' else manifest('1.5.15', BASE + '1.5.15-1/linux-x64/cli_linux_x64.tar.gz',
                                                             b'x')
    assert 'restored' in lab.resume()[0][1]
    assert lab.current == lab.old and lab.sent[0][3] == release.PUBLISHER_ROLLBACK


def test_the_watch_ends_after_the_day_and_survives_a_restart(lab):
    published(lab)
    assert release.Adapter(**vars(lab.adapter())).resume()[0][1] == 'unchanged'  # a fresh adapter: state on disk
    for _ in range(22):
        lab.advance(3600)
        assert lab.resume()[0][1] == 'unchanged'
    lab.advance(3600)
    assert lab.resume()[0][1] == 'watch expired'  # every hour checked, the last one's next at the end: clean
    assert not lab.resume() and not lab.sent


def test_rollback_needs_the_verified_previous_copy(lab):
    published(lab)
    entry = lab.old.bundle / 'bin/agy'
    entry.chmod(0o700)  # the previous copy no longer verifies
    lab.manifest = manifest('1.5.16', URL, b'different')
    status = lab.resume()[0][1]
    assert 'rollback pending' in status and lab.current != lab.old and lab.roles() == ['security', 'desk']
    entry.chmod(0o500)
    lab.resume()
    assert lab.current == lab.old


# -- the corrections: listing apart from the object, known versions, a lower latest, syncs after chmod --------------

def flip(lab):
    """The same length and stored metadata, other bytes: only a full rehash can see it."""
    flipped = lab.archives[URL][:-1] + bytes([lab.archives[URL][-1] ^ 1])

    def swap(response):
        if response.url == URL and response.getvalue():
            response.seek(0)
            response.write(flipped)
            response.seek(0)
    lab.modify = swap


@pytest.mark.parametrize('when', ['before-test', 'before-move'])
@pytest.mark.parametrize('latest', ['lower', 'unavailable'])
def test_a_lower_or_unreadable_latest_holds_the_test_and_the_move_without_an_alarm(lab, when, latest):
    def apply():
        if latest == 'lower':
            lab.manifest = manifest('1.5.15', BASE + '1.5.15-1/linux-x64/cli_linux_x64.tar.gz', b'x')
        else:
            lab.manifest = b'{'
    lab.discover()
    lab.advance(86400)
    if when == 'before-test':
        apply()
    else:
        lab.after_proof = apply
    with pytest.raises(release.Hold, match='lower than this version' if latest == 'lower' else 'manifest unavailable'):
        lab.finish()
    assert not lab.sent and lab.current == lab.old
    assert lab.actions == ([] if when == 'before-test' else ['prove'])


def test_an_unreadable_manifest_in_the_watch_stays_visible_and_is_never_a_listing(lab):
    published(lab)
    lab.manifest = b'not json'
    assert lab.resume()[0][1] == 'manifest unavailable, archive verified by a full read'
    assert [c[:2] for c in lab.calls] == [('GET', release.MANIFEST), ('GET', URL)]
    place = chain.folder(lab.runtime, 'antigravity-watch')
    assert release.Watch.read(place, '1.5.16').failures == 1
    lab.advance(3600)
    lab.resume()
    assert release.Watch.read(place, '1.5.16').failures == 2 and lab.current != lab.old
    assert [reason for *_, reason in lab.sent] == [release.UNABLE] * 2  # alarmed once, durably


@pytest.mark.parametrize('latest', ['equal', 'higher', 'unavailable'])
def test_a_full_read_each_hour_sees_changed_bytes_behind_unchanged_metadata(lab, latest):
    published(lab)
    lab.manifest = {'equal': lab.manifest, 'higher': manifest('1.5.17', NEXT, b'next'), 'unavailable': b''}[latest]
    flip(lab)
    assert 'restored' in lab.resume()[0][1]
    assert lab.current == lab.old and lab.roles() == ['security', 'desk']
    assert lab.sent[0][3] == release.CHANGED_BYTES


def test_a_valid_lower_latest_in_the_watch_is_a_publisher_rollback(lab):
    published(lab)
    lab.manifest = manifest('1.5.15', BASE + '1.5.15-1/linux-x64/cli_linux_x64.tar.gz', b'x')
    assert 'restored' in lab.resume()[0][1]
    assert lab.current == lab.old and lab.sent[0][3] == release.PUBLISHER_ROLLBACK


def test_a_missing_object_off_the_listing_is_confirmed_before_it_is_a_withdrawal(lab):
    published(lab)
    lab.manifest = manifest('1.5.17', NEXT, b'next')
    lab.modify = lambda response: response.url == URL and setattr(response, 'status', 410)
    assert lab.resume()[0][1] == 'confirmation due'
    lab.advance(60)
    assert 'withdrawal confirmed' in lab.resume()[0][1] and lab.current == lab.old


@pytest.mark.parametrize('watching', [True, False])
def test_a_known_versions_changed_manifest_alarms_before_the_equal_shortcut(lab, watching):
    published(lab)  # 1.5.16 is now the default, and this route read it
    if not watching:
        assert through_the_day(lab) == 'watch expired'
    # A new UTC day for the daily look: inside the watch (12 hours on), or after its clean end (a day on).
    lab.advance(86400 if not watching else 3600 * 12)
    published_at = release.instant(release.Watch.read(chain.folder(lab.runtime, 'antigravity-watch'),
                                                      '1.5.16').published)
    assert published_at == DUE and lab.clock.date() > START.date()  # START: the previous daily look
    if watching:
        assert published_at < lab.clock < published_at + release.DAY  # strictly inside the watch
    else:
        assert lab.clock >= published_at + release.DAY
    lab.manifest = manifest('1.5.16', URL, b'different')
    with pytest.raises(release.Hold, match='manifest changed'):
        lab.discover()
    assert lab.roles() == ['security', 'desk']
    assert (lab.current == lab.old) is watching and lab.actions.count('rollback') == int(watching)


def test_a_reverted_change_keeps_its_alarm_and_never_promotes(lab):
    published(lab)
    lab.advance(86400 * 2)
    original = lab.manifest
    lab.manifest = manifest('1.5.16', URL, b'different')
    with pytest.raises(release.Hold, match='manifest changed'):
        lab.discover()
    lab.manifest = original
    lab.advance(86400)
    assert 'equal to default' in lab.discover()
    assert lab.roles() == ['security', 'desk'] and lab.actions == ['prove', 'publish']


def test_an_unchanged_known_default_only_reports_equal(lab):
    published(lab)
    lab.advance(86400 * 2)
    assert 'equal to default' in lab.discover() and not lab.sent


def test_unpacked_files_and_folders_are_synced_in_their_final_read_only_modes(lab):
    lab.discover()
    assert lab.syncs.count(0o400) == 1  # the one 0400 file: synced only after its final chmod
    assert lab.syncs.count(0o500) >= 4  # the executable, both folders and the staged root


# -- newest wins before promotion, first sight, repeated supersession -----------------------------------------------

def next_release(lab):
    lab.archives[NEXT] = tarball(MEMBERS + [('share/new', 'file', 0o644, b'new')])
    lab.manifest = manifest('1.5.17', NEXT, lab.archives[NEXT])


def test_a_newer_release_staged_by_a_daily_look_supersedes_the_older_pending_one(lab):
    lab.discover()
    lab.advance(50000)
    next_release(lab)
    assert '1.5.17 waiting' in lab.discover()
    assert window_of(lab).superseded['version'] == '1.5.17'
    lab.advance(36400)
    with pytest.raises(release.Hold, match='never promoted'):
        lab.finish()
    assert not lab.actions and lab.current == lab.old


def test_the_newer_release_keeps_the_first_sight_a_reread_gave_it_and_its_own_day(lab):
    lab.discover()
    lab.advance(86400)
    next_release(lab)
    sight = lab.clock
    with pytest.raises(release.Hold, match='superseded'):
        lab.finish()
    lab.advance(3600 * 5)  # the next daily look: its own day from the sighting, no inherited time
    status = lab.discover()
    first = release.FirstReading.read(chain.folder(lab.runtime, 'antigravity-watch'), '1.5.17')
    assert first.look == sight.isoformat() and (sight + release.DAY).isoformat() in status
    assert not lab.actions


def test_a_first_sight_over_a_day_old_is_taken_by_the_daily_look_that_stages_it(lab):
    lab.discover()
    lab.advance(86400)
    next_release(lab)
    sight = lab.clock
    with pytest.raises(release.Hold, match='superseded'):
        lab.finish()
    lab.advance(86400 + 700)
    assert 'published' in lab.discover()
    assert lab.record.look_at == sight.isoformat() and lab.record.version == '1.5.17'
    assert lab.record.wait_until == (sight + release.DAY).isoformat()
    assert lab.record.recovery_at == (sight + release.DAY + timedelta(seconds=700)).isoformat()


def test_a_sighting_differing_from_the_manifest_later_is_a_change(lab):
    lab.discover()
    lab.advance(86400)
    next_release(lab)
    with pytest.raises(release.Hold, match='superseded'):
        lab.finish()
    lab.manifest = manifest('1.5.17', NEXT, b'different')
    lab.advance(36000)
    with pytest.raises(release.Hold, match='manifest changed'):
        lab.discover()
    assert lab.roles() == ['security', 'desk']


def test_repeated_supersession_is_surfaced_for_the_desk(lab):
    lab.discover()
    lab.advance(50000)
    next_release(lab)
    second = lab.clock
    lab.discover()
    assert not lab.sent
    lab.advance(86400)  # the next UTC day's look
    assert second.date() > START.date() and lab.clock.date() > second.date()  # three looks, three UTC days
    third = BASE + '1.5.18-5250855658718000/linux-x64/cli_linux_x64.tar.gz'
    lab.archives[third] = tarball(MEMBERS + [('share/third', 'file', 0o644, b'3')])
    lab.manifest = manifest('1.5.18', third, lab.archives[third])
    assert '1.5.18 waiting' in lab.discover()
    assert [(role, reason) for role, _, _, reason in lab.sent] == [('desk', release.REPEATED)]


# -- the measured layout and headers ---------------------------------------------------------------------------------

@pytest.mark.parametrize('given', ['default', 'explicit'])
def test_the_measured_single_executable_at_the_root_publishes(lab, given):
    lab.layout = DEFAULT if given == 'default' else MEASURED
    lab.archive([('antigravity', 'file', 0o755, b'generated program')])
    assert 'published' in lab.daily()
    copy = release.describe(lab.current, lab.programs)
    assert copy.entry == 'antigravity' and lab.current.path == lab.current.bundle / 'antigravity'
    assert sorted(p.name for p in lab.current.bundle.iterdir()) == ['antigravity']
    assert stat.S_IMODE(os.lstat(lab.current.path).st_mode) == 0o500


ENTRY = 'archive has no executable at its layout entry'
MORE = 'archive holds more than its layout'


@pytest.mark.parametrize('members, reason', [
    ([('agy', 'file', 0o755, b'generated program')], ENTRY),
    ([('antigravity', 'file', 0o755, b'generated program'), ('README', 'file', 0o644, b'x')], MORE),
    ([('antigravity', 'file', 0o755, b'generated program'), ('agy', 'file', 0o755, b'generated program')], MORE),
    ([('bin', 'dir', 0o755, b''), ('antigravity', 'file', 0o755, b'generated program')], MORE),
    ([('bin/antigravity', 'file', 0o755, b'generated program')], ENTRY),
    ([('antigravity', 'file', 0o644, b'generated program')], ENTRY),
    (MEMBERS, ENTRY),
], ids=['another-name', 'another-file', 'another-executable', 'a-folder', 'in-a-folder', 'not-executable',
        'the-broader-generated-layout'])
@pytest.mark.parametrize('given', ['default', 'explicit'])
def test_anything_beside_or_instead_of_the_measured_layout_holds(lab, members, reason, given):
    # No fallback: the default never takes another entry or a broader layout, and nothing is staged or promoted.
    lab.layout = DEFAULT if given == 'default' else MEASURED
    lab.archive(members)
    with pytest.raises(release.Hold, match=f'^{reason}$'):
        lab.discover()
    assert lab.current == lab.old and lab.staged() == [lab.old.bundle.name]
    assert lab.adapter().layout == MEASURED


def test_the_storage_hosts_measured_headers_are_read_as_data():
    class Response:
        headers = [('Accept-Ranges', 'bytes'), ('Cache-Control', 'public, max-age=3600'),
                   ('Content-Length', '126349382'), ('Content-Type', 'application/x-tar'),
                   ('ETag', '"9b4608a6da65946f52262e6805534f30"'), ('x-goog-generation', '1797392992988361'),
                   ('x-goog-hash', 'crc32c=DpWwwA=='), ('x-goog-hash', 'md5=m0YIptpllG9SJi5oBVNPMA=='),
                   ('x-goog-stored-content-encoding', 'identity'), ('x-goog-stored-content-length', '126349382')]
    assert release.headers(Response()) == release.Stored(126349382, '"9b4608a6da65946f52262e6805534f30"',
                                                         'm0YIptpllG9SJi5oBVNPMA==', '1797392992988361')


# -- replacement, first-sight identity, expiry and interrupted hours ------------------------------------------------

@pytest.mark.parametrize('field', ['generation', 'md5'])
def test_another_generation_or_md5_at_the_same_url_is_a_replacement(lab, field):
    published(lab)

    def modify(response):
        if response.url == URL:
            index = 4 if field == 'generation' else 3
            response.headers[index] = (('x-goog-generation', '1797392992988362') if field == 'generation'
                                       else ('x-goog-hash', 'md5=' + 'A' * 22 + '=='))
    lab.modify = modify
    assert 'restored' in lab.resume()[0][1]
    assert lab.current == lab.old and lab.sent[0][3] == release.REPLACED


@pytest.mark.parametrize('missing', ['x-goog-generation', 'md5'])
def test_first_sight_needs_the_objects_generation_and_md5(lab, missing):
    def modify(response):
        if response.url == URL:
            response.headers = [h for h in response.headers if not (h[0] == missing or missing in h[1])]
    lab.modify = modify
    with pytest.raises(release.Hold, match='identity missing'):
        lab.discover()
    assert lab.staged() == [lab.old.bundle.name] and not lab.actions


def test_a_confirmation_the_days_end_cuts_short_is_alarmed_and_stays_shown(lab):
    published(lab)
    lab.advance(86400 - 3600 - 30)  # the last half minute of the day
    lab.modify = lambda response: response.url == URL and setattr(response, 'status', 404)
    assert lab.resume()[0][1] == 'unconfirmed'  # too late to confirm within the hour
    lab.advance(60)
    assert lab.resume()[0][1].startswith('watch expired, unresolved')
    assert [reason for *_, reason in lab.sent] == [release.UNABLE] * 2 and lab.current != lab.old
    assert lab.resume()[0][1].startswith('watch expired, unresolved')  # on every later pass, never cleaned


def test_a_confirmation_pending_at_expiry_is_unresolved_and_alarmed(lab):
    published(lab)
    lab.advance(86400 - 3600 - 120)
    lab.modify = lambda response: response.url == URL and setattr(response, 'status', 410)
    assert lab.resume()[0][1] == 'confirmation due'
    lab.advance(120)
    assert lab.resume()[0][1] == 'watch expired, unresolved: missing, unconfirmed'
    assert lab.roles() == ['security', 'desk'] and lab.current != lab.old
    assert lab.resume() == [('1.5.16', 'watch expired, unresolved: missing, unconfirmed', None)]


class Cut(BaseException):
    pass


def test_an_hour_cut_after_its_slot_was_reserved_is_never_clean(lab):
    published(lab)

    def cut(response):
        raise Cut
    lab.modify = cut
    with pytest.raises(Cut):
        lab.resume()
    lab.modify = lambda response: None
    lab.advance(3600)
    assert lab.resume()[0][1] == 'previous check unconfirmed, unchanged'
    lab.modify = cut
    lab.advance(3600)
    with pytest.raises(Cut):
        lab.resume()
    lab.modify = lambda response: None
    lab.advance(86400)
    assert lab.resume()[0][1] == 'watch expired, unresolved: check interrupted'
    assert lab.roles() == ['security', 'desk']


def test_the_evidence_class_is_shown_between_hours_after_supersession(lab):
    published(lab)
    lab.manifest = manifest('1.5.17', NEXT, b'next')
    lab.resume()
    lab.advance(600)
    assert lab.resume()[0][1] == 'object only, not listed, waiting'


# -- the daily look decides as the hour does ---------------------------------------------------------------------------

def test_a_daily_lower_latest_under_a_live_watch_restores(lab):
    published(lab)
    lab.advance(3600 * 12)  # the next day, the watch still live
    lab.manifest = manifest('1.5.15', BASE + '1.5.15-1/linux-x64/cli_linux_x64.tar.gz', b'x')
    assert 'publisher rollback' in lab.discover()
    assert lab.current == lab.old and lab.roles() == ['security', 'desk']


@pytest.mark.parametrize('superseded', [False, True])
def test_a_daily_equal_latest_is_a_rollback_only_after_a_known_supersession(lab, superseded):
    published(lab)
    original = lab.manifest
    if superseded:
        lab.manifest = manifest('1.5.17', NEXT, b'next')
        lab.resume()
        lab.manifest = original
    lab.advance(3600 * 12)
    status = lab.discover()
    if superseded:
        assert 'publisher rollback' in status and lab.current == lab.old
    else:
        assert 'equal to default' in status and lab.current != lab.old and not lab.sent


def test_a_daily_higher_latest_is_kept_on_the_watch_before_a_failed_staging(lab):
    published(lab)
    lab.advance(3600 * 12)
    lab.archives[NEXT] = tarball(MEMBERS)
    lab.manifest = manifest('1.5.17', NEXT, b'not these bytes')  # its staging fails on the digest
    with pytest.raises(release.Hold):
        lab.discover()
    watch = release.Watch.read(chain.folder(lab.runtime, 'antigravity-watch'), '1.5.16')
    assert watch.evidence == release.NOT_LISTED and watch.superseding['manifest'] == lab.manifest.decode()


def test_newest_wins_for_a_pending_version_even_if_the_newer_staging_fails(lab):
    lab.discover()
    lab.advance(50000)
    lab.archives[NEXT] = tarball(MEMBERS)
    lab.manifest = manifest('1.5.17', NEXT, b'not these bytes')
    with pytest.raises(release.Hold):
        lab.discover()
    assert window_of(lab).superseded['version'] == '1.5.17'
    lab.advance(36400)
    with pytest.raises(release.Hold, match='never promoted'):
        lab.finish()


def test_a_changed_sighting_never_qualifies_by_reverting(lab):
    lab.discover()
    lab.advance(86400)
    next_release(lab)
    first = lab.manifest
    with pytest.raises(release.Hold, match='superseded'):
        lab.finish()
    lab.manifest = manifest('1.5.17', NEXT, b'different')
    lab.advance(36000)
    with pytest.raises(release.Hold, match='manifest changed'):
        lab.discover()
    lab.manifest = first  # back to the first sight's entry
    lab.advance(86400)
    with pytest.raises(release.Hold, match='previous source change'):
        lab.discover()
    assert lab.current == lab.old and not lab.actions


def test_a_conflicting_second_sighting_is_a_change(tmp_path):
    place = tmp_path / 'place'
    place.mkdir(mode=0o700)
    one = release.Release('1.5.17', NEXT, 'a' * 128)
    release.Sighting(one, START.isoformat(), json.dumps(vars(one))).save(place)
    release.Sighting(one, DUE.isoformat(), json.dumps(vars(one))).save(place)  # the same entry: the first sight stands
    assert release.Sighting.read(place, '1.5.17').at == START.isoformat()
    other = release.Release('1.5.17', NEXT, 'b' * 128)
    with pytest.raises(release.Changed):
        release.Sighting(other, DUE.isoformat(), json.dumps(vars(other))).save(place)


# -- no hour ends without its evidence, and every decision is durable first ----------------------------------------

def test_a_first_pass_at_or_past_the_end_is_unresolved_and_alarmed(lab):
    published(lab)
    lab.advance(86400)  # no hour of the day was ever checked
    assert lab.resume()[0][1] == 'watch expired, unresolved: check never ran'
    assert lab.roles() == ['security', 'desk'] and lab.sent[0][3] == release.UNABLE
    assert lab.resume() == [('1.5.16', 'watch expired, unresolved: check never ran', None)]


def test_a_final_due_check_never_started_is_unresolved(lab):
    published(lab)
    for hour in range(20):
        if hour:
            lab.advance(3600)
        lab.resume()
    lab.advance(3600 * 5)  # the checks due in the day's last hours never ran
    assert lab.resume()[0][1] == 'watch expired, unresolved: check never ran'


def test_a_decided_change_survives_a_cut_before_its_alarm(lab):
    published(lab)
    lab.manifest = manifest('1.5.16', URL, b'different')
    lab.cut_alarm = True
    with pytest.raises(Cut):
        lab.resume()
    assert lab.current == lab.old  # restored before the alarm was cut
    lab.cut_alarm = False
    lab.resume()
    assert lab.roles() == ['security', 'desk'] and lab.sent[0][3] == release.CHANGED_MANIFEST


def test_an_expirys_alarm_survives_a_cut_and_is_sent_by_a_later_pass(lab):
    published(lab)
    lab.advance(86400)
    lab.cut_alarm = True
    with pytest.raises(Cut):
        lab.resume()
    lab.cut_alarm = False
    assert ('1.5.16', 'watch expired, unresolved: check never ran', None) in lab.resume()
    assert lab.roles() == ['security', 'desk'] and lab.sent[0][3] == release.UNABLE


# -- a direct absence before promotion: confirmed only by a whole comparison a minute later ---------------------------

PLACES = ['during-wait', 'before-test', 'before-move']


def barred(lab, version='1.5.16'):
    return version + '.changed' in os.listdir(chain.folder(lab.runtime, 'antigravity-watch'))


def absent_once(lab, code, then=None):
    """The next archive read answers CODE directly; THEN runs during the one generated minute."""
    state = dict(left=1)

    def modify(response):
        if response.url == URL and state['left']:
            state['left'] -= 1
            state['at'] = len(lab.calls)
            response.status = code
    lab.modify = modify
    if then is not None:
        lab.on_sleep = then
    return state


def absent_always(lab, code):
    lab.modify = lambda response: response.url == URL and setattr(response, 'status', code)


def arrange(lab, where, apply):
    """Bring the route to WHERE and apply there: a daily look's comparison in the wait, or either reread."""
    lab.discover()
    if where == 'during-wait':
        lab.advance(50000)  # the next UTC day, inside the wait
        apply()
        return lab.discover
    lab.advance(86400)
    if where == 'before-test':
        apply()
    else:
        lab.after_proof = apply
    return lab.finish


def newer(lab):
    lab.archives[NEXT] = tarball(MEMBERS + [('share/new', 'file', 0o644, b'new')])
    lab.manifest = manifest('1.5.17', NEXT, lab.archives[NEXT])


@pytest.mark.parametrize('code', [403, 404, 410])
@pytest.mark.parametrize('where', PLACES)
def test_one_direct_absence_decides_nothing_and_a_verified_recovery_passes(lab, where, code):
    armed = []
    run = arrange(lab, where, lambda: armed.append(absent_once(lab, code)))
    lab.calls.clear()
    status = run()
    assert ('waiting 24 hours' if where == 'during-wait' else 'published') in status
    assert lab.slept == [release.RETRY_SECONDS] and not lab.sent and not barred(lab)
    # The absence, then the whole comparison again: the manifest first, then the archive in full.
    at = armed[0]['at']
    assert lab.calls[at - 1][:2] == ('GET', URL)
    assert [call[:2] for call in lab.calls[at:at + 2]] == [('GET', release.MANIFEST), ('GET', URL)]


@pytest.mark.parametrize('code', [403, 404, 410])
@pytest.mark.parametrize('where', PLACES)
def test_an_absence_met_again_a_minute_later_is_missing_alarmed_and_barred(lab, where, code):
    run = arrange(lab, where, lambda: absent_always(lab, code))
    with pytest.raises(release.Hold, match='missing on reread'):
        run()
    assert lab.slept == [release.RETRY_SECONDS]  # one wait, never a loop
    assert [call[:2] for call in lab.calls[-4:]] == [('GET', release.MANIFEST), ('GET', URL)] * 2
    assert lab.roles() == ['security', 'desk'] and barred(lab) and lab.current == lab.old


@pytest.mark.parametrize('where', PLACES)
def test_a_higher_latest_during_the_minute_still_wins(lab, where):
    run = arrange(lab, where, lambda: absent_once(lab, 404, then=lambda: newer(lab)))
    with pytest.raises(release.Hold, match='superseded'):
        run()
    assert window_of(lab).superseded['version'] == '1.5.17'
    assert lab.calls[-1][:2] == ('GET', release.MANIFEST)  # nothing more is read for the superseded version
    assert lab.slept == [release.RETRY_SECONDS] and not lab.sent and not barred(lab) and lab.current == lab.old


@pytest.mark.parametrize('where', PLACES)
def test_a_changed_entry_during_the_minute_is_decisive(lab, where):
    def change():
        lab.manifest = manifest('1.5.16', URL, b'different')
    run = arrange(lab, where, lambda: absent_once(lab, 404, then=change))
    with pytest.raises(release.Hold, match='manifest changed'):
        run()
    assert lab.roles() == ['security', 'desk'] and barred(lab) and lab.current == lab.old


@pytest.mark.parametrize('latest', ['lower', 'unreadable'])
@pytest.mark.parametrize('where', PLACES)
def test_a_lower_or_unreadable_manifest_during_the_minute_holds_without_a_decision(lab, where, latest):
    def change():
        lab.manifest = (manifest('1.5.15', BASE + '1.5.15-1/linux-x64/cli_linux_x64.tar.gz', b'old')
                        if latest == 'lower' else b'not json')
    run = arrange(lab, where, lambda: absent_once(lab, 404, then=change))
    with pytest.raises(release.Hold, match='latest lower' if latest == 'lower' else 'manifest unavailable'):
        run()
    assert not lab.sent and not barred(lab) and lab.current == lab.old


@pytest.mark.parametrize('mutation', ['replaced', 'bytes'])
@pytest.mark.parametrize('where', PLACES)
def test_a_real_mutation_after_the_absence_stays_decisive(lab, where, mutation):
    def change():
        if mutation == 'bytes':
            flip(lab)
        else:
            lab.modify = lambda response: response.url == URL and response.headers.__setitem__(
                4, ('x-goog-generation', '1797392992988362'))
    run = arrange(lab, where, lambda: absent_once(lab, 410, then=change))
    with pytest.raises(release.Hold, match='replaced' if mutation == 'replaced' else 'SHA-512 changed'):
        run()
    assert lab.roles() == ['security', 'desk'] and barred(lab) and lab.current == lab.old


@pytest.mark.parametrize('issue', [503, 302, 'tls'])
@pytest.mark.parametrize('where', PLACES)
def test_an_unconfirmed_read_after_the_absence_holds_without_a_decision(lab, where, issue):
    def change():
        def modify(response):
            if response.url != URL:
                return
            if issue == 'tls':
                raise OSError
            response.status = issue
        lab.modify = modify
    run = arrange(lab, where, lambda: absent_once(lab, 404, then=change))
    with pytest.raises(release.Hold, match='archive un'):
        run()
    assert not lab.sent and not barred(lab) and lab.current == lab.old


def test_no_time_left_for_the_minute_holds_without_waiting_or_a_decision(lab):
    lab.discover()
    lab.advance(86400 + 570)  # thirty seconds of the check's ten minutes remain
    absent_always(lab, 404)
    with pytest.raises(release.Hold, match='no time left to confirm'):
        lab.finish()
    assert not lab.slept and not lab.sent and not barred(lab) and lab.current == lab.old


@pytest.mark.parametrize('moves', [(), ('wall',), ('monotonic',)])
def test_a_minute_not_passed_on_both_clocks_confirms_nothing(lab, moves):
    lab.discover()
    lab.advance(86400)
    lab.sleep_moves = moves
    absent_always(lab, 404)
    lab.calls.clear()
    with pytest.raises(release.Hold, match='confirmation came early'):
        lab.finish()
    assert [call[:2] for call in lab.calls] == [('GET', release.MANIFEST), ('GET', URL)]  # no second comparison
    assert lab.slept == [release.RETRY_SECONDS] and not lab.sent and not barred(lab)


def test_no_absence_is_carried_to_another_pass(lab):
    lab.discover()
    lab.advance(50000)
    absent_always(lab, 404)
    lab.sleep_moves = ()
    with pytest.raises(release.Hold, match='confirmation came early'):
        lab.discover()  # the daily comparison in the wait: one absence, never confirmed
    lab.sleep_moves = ('wall', 'monotonic')
    lab.advance(36400)
    absent_once(lab, 404)  # a single absence in a later pass is its own, and recovers
    assert 'published' in lab.finish()
    assert lab.slept == [release.RETRY_SECONDS] * 2 and not lab.sent and not barred(lab)


def test_a_recovery_is_never_bridged_to_a_later_absence(lab):
    lab.discover()
    lab.advance(86400)
    absent_once(lab, 404)
    lab.after_proof = lambda: absent_once(lab, 410)
    assert 'published' in lab.finish()
    assert lab.slept == [release.RETRY_SECONDS] * 2 and not lab.sent and not barred(lab)


# -- the transfer, on generated bytes through local pipes; curl itself never starts -------------------------------

def head(status=200, pairs=(('Content-Length', '4'),), interim=False):
    return ((b'HTTP/1.1 100 Continue\r\n\r\n' if interim else b'') + f'HTTP/1.1 {status} X\r\n'.encode()
            + b''.join(f'{name}: {value}\r\n'.encode() for name, value in pairs) + b'\r\n')


class Process:
    """A stand-in child: CODE is its exit status, None while it is still writing."""

    def __init__(self, code):
        read, self.body = os.pipe()
        self.stdout = os.fdopen(read, 'rb', buffering=0)
        self.code, self.returncode, self.killed, self.waits = code, None, False, []

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.returncode is None:
            if self.code is None:
                raise subprocess.TimeoutExpired('curl', timeout)
            self.returncode = self.code
        return self.returncode


class Curl:
    """A generated stand-in for claude_release._curl: the given header and body bytes through real pipes, ended
    (both pipes closed) or still open."""

    def __init__(self, headers=b'', body=b'', code=0, ended=True):
        self.headers, self.body, self.code, self.ended = headers, body, code, ended
        self.calls, self.process = [], None

    @contextmanager
    def __call__(self, stage, url, request_headers, limit, seconds):
        assert os.listdir(stage.path) == []  # a fresh, empty home
        self.calls.append((url, request_headers, limit, seconds))
        reader, writer = os.pipe()
        self.process = process = Process(self.code)
        try:
            os.write(writer, self.headers)
            os.write(process.body, self.body)
            if self.ended:
                os.close(writer)
                os.close(process.body)
                writer = process.body = None
            try:
                yield process, reader
            except BaseException:
                process.kill()
                raise
            assert process.returncode is not None  # its own exit reaps at once: never a child still writing
        finally:
            for fd in (reader, writer, process.body):
                if fd is not None:
                    os.close(fd)
            process.stdout.close()


def ask(transfer, url=URL, *, method='GET', limit=4, remaining=lambda: 30.0, **change):
    flags = dict(redirects=False, proxies=False, credentials=False, header_limit=65536, revalidate=True) | change
    return transfer(method, url, limit=limit, remaining=remaining, **flags)


def test_the_transfer_reads_a_generated_response_whole_and_leaves_nothing(tmp_path):
    curl = Curl(head(pairs=[('Content-Length', '4'), ('x-goog-hash', 'crc32c=abcd'), ('x-goog-hash', 'md5=xyz')],
                     interim=True), b'data')
    with ask(release.Transfer(tmp_path, curl=curl)) as response:
        assert (response.status, response.url) == (200, URL)
        hashes = [value for name, value in response.headers if name.lower() == 'x-goog-hash']
        assert hashes == ['crc32c=abcd', 'md5=xyz']
        assert response.read(2) + response.read(10) == b'data' and response.read(10) == b''
    assert curl.calls == [(URL, {'Cache-Control': 'no-cache', 'Pragma': 'no-cache'}, 4, 30.0)]
    assert curl.process.returncode == 0 and not curl.process.killed and os.listdir(tmp_path) == []


@pytest.mark.parametrize('code, reason', [(56, 'transfer failed'), (35, 'transfer failed'), (28, 'transfer expired'),
                                          (63, 'exceeded its bound')])
def test_the_bodys_end_is_a_success_only_after_a_clean_exit(tmp_path, code, reason):
    curl = Curl(head(pairs=[('Content-Length', '8')]), b'data', code=code)
    with pytest.raises(release.Unreachable, match=reason):
        with ask(release.Transfer(tmp_path, curl=curl), limit=8) as response:
            assert response.read(10) == b'data'
            response.read(10)  # a short body never reads as complete
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize('case', ['overflow', 'interim-overflow', 'incomplete', 'malformed', 'too-many', 'early-body',
                                  'oversized'])
def test_both_pipes_are_bounded(tmp_path, monkeypatch, case):
    limit, header_limit, curl = 4, 128, None
    if case == 'overflow':
        curl = Curl(head(pairs=[('X-Long', 'x' * 200)]), b'data')
    elif case == 'interim-overflow':
        curl = Curl(b'HTTP/1.1 100 Continue\r\n\r\n' * 10, ended=False, code=None)
    elif case == 'incomplete':
        curl = Curl(b'HTTP/1.1 200 X\r\nContent-Length: 4\r\n', b'data')
    elif case == 'malformed':
        curl = Curl(b'HTTP/2 200\r\n\r\n', b'data')
    elif case == 'too-many':
        header_limit = 65536
        curl = Curl(head(pairs=[(f'X-{n}', 'v') for n in range(101)]), b'data')
    elif case == 'early-body':
        monkeypatch.setattr(release, 'EARLY_BYTES', 3)
        curl = Curl(b'', b'data', ended=False, code=None)
    else:
        limit = 3
        curl = Curl(head(), b'data')
    reason = {'overflow': 'headers exceeded', 'interim-overflow': 'headers exceeded',
              'incomplete': 'headers incomplete', 'malformed': 'malformed', 'too-many': 'malformed',
              'early-body': 'body before its headers', 'oversized': 'response exceeded its bound'}[case]
    with pytest.raises(release.Unreachable, match=reason):
        with ask(release.Transfer(tmp_path, curl=curl), limit=limit, header_limit=header_limit) as response:
            while response.read(10):
                pass
    assert curl.process.returncode is not None and os.listdir(tmp_path) == []


@pytest.mark.parametrize('stage', ['headers', 'body'])
def test_every_blocking_read_keeps_the_deadline_and_the_child_is_ended(tmp_path, stage):
    curl = (Curl(ended=False, code=None) if stage == 'headers'
            else Curl(head(pairs=[('Content-Length', '8')]), b'da', ended=False, code=None))
    with pytest.raises(release.Unreachable, match='transfer expired'):
        with ask(release.Transfer(tmp_path, curl=curl), limit=8, remaining=lambda: 0.02) as response:
            while response.read(10):  # a slow drip: what came, then nothing before the deadline
                pass
    assert curl.process.killed and os.listdir(tmp_path) == []


def test_leaving_early_never_waits_on_a_child_still_writing(tmp_path):
    curl = Curl(head(pairs=[('Content-Length', '8')]), b'da', ended=False, code=None)
    with ask(release.Transfer(tmp_path, curl=curl), limit=8) as response:
        assert response.status == 200  # left without reading the body
    assert curl.process.killed and curl.process.waits == [] and os.listdir(tmp_path) == []


def test_a_redirect_is_returned_as_its_status_and_never_followed(tmp_path):
    curl = Curl(head(302, [('Location', 'https://elsewhere.example/'), ('Content-Length', '0')]))
    with ask(release.Transfer(tmp_path, curl=curl)) as response:
        assert (response.status, response.url) == (302, URL) and response.read(10) == b''
    assert len(curl.calls) == 1


@pytest.mark.parametrize('change', [
    dict(method='HEAD'), dict(method='POST'), dict(url=URL.replace('https', 'http')),
    dict(url=release.MANIFEST + '?x=1'),
    dict(url=URL.replace('storage.googleapis.com', 'storage.example.com')),
    dict(url=BASE + '1.5.16-1/linux-x64/other.tar.gz'), dict(url=None), dict(redirects=True), dict(proxies=True),
    dict(credentials=True), dict(revalidate=False), dict(limit=0), dict(limit=release.discovery.PROGRAM_BYTES + 1),
    dict(limit=4.0), dict(header_limit=0), dict(header_limit=release.discovery.METADATA_BYTES + 1),
    dict(remaining=None)])
def test_the_transfer_is_refused_outside_its_fixed_forms_before_anything_starts(tmp_path, change):
    curl = Curl(head(), b'data')
    args = dict(method='GET', url=URL, limit=4, remaining=lambda: 30.0, redirects=False, proxies=False,
                credentials=False, header_limit=65536, revalidate=True) | change
    method, url = args.pop('method'), args.pop('url')
    with pytest.raises(release.Hold, match='transfer refused'):
        with release.Transfer(tmp_path, curl=curl)(method, url, **args):
            pass
    assert not curl.calls and os.listdir(tmp_path) == []


@pytest.mark.parametrize('seconds', [0, -1, 0.005, math.nan, math.inf, '30', None])
def test_the_deadline_is_positive_finite_and_never_rounds_to_no_limit(tmp_path, seconds):
    curl = Curl(head(), b'data')
    with pytest.raises(release.Unreachable, match='transfer expired'):
        with ask(release.Transfer(tmp_path, curl=curl), remaining=lambda: seconds):
            pass
    assert not curl.calls and os.listdir(tmp_path) == []


def test_a_transport_hold_becomes_unreachable(tmp_path):
    def unavailable(*args):
        raise claude_release.Held(claude_release.Reason.STORAGE)
    with pytest.raises(release.Unreachable, match='transfer unavailable'):
        with ask(release.Transfer(tmp_path, curl=unavailable)):
            pass
    assert os.listdir(tmp_path) == []


def test_the_reused_curl_transport_is_asked_for_exactly_the_contract(tmp_path, monkeypatch):
    seen = {}

    class Popen:
        def __init__(self, args, env, pass_fds, stdin, stdout, stderr):
            seen.update(args=args, env=env)
            dump = re.fullmatch(r'/proc/self/fd/([0-9]+)', args[args.index('--dump-header') + 1])
            os.write(int(dump[1]), head())
            read, write = os.pipe()
            os.write(write, b'data')
            os.close(write)
            self.stdout = os.fdopen(read, 'rb', buffering=0)
            self.returncode = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.stdout.close()
            self.wait()

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9 if self.returncode is None else self.returncode

        def wait(self, timeout=None):
            self.returncode = 0 if self.returncode is None else self.returncode
            return self.returncode

    monkeypatch.setattr(claude_release, 'subprocess', type('Subprocess', (), dict(
        Popen=Popen, DEVNULL=subprocess.DEVNULL, PIPE=subprocess.PIPE)))
    monkeypatch.setattr(claude_release, '_tool', lambda name: '/usr/bin/' + name)
    with ask(release.Transfer(tmp_path), remaining=lambda: 0.0104) as response:  # the floor, never '0.000'
        assert response.status == 200 and response.read(10) == b'data' and response.read(10) == b''
    args, env = seen['args'], seen['env']
    assert args[:2] == ['/usr/bin/curl', '--disable'] and args[-2:] == ['--', URL] and '--http1.1' in args
    pairs = set(zip(args, args[1:]))
    assert {('--noproxy', '*'), ('--proto', '=https'), ('--max-time', '0.010'), ('--max-filesize', '4'),
            ('--output', '-'), ('--header', 'Cache-Control: no-cache'), ('--header', 'Pragma: no-cache')} <= pairs
    assert not {'-L', '--location', '-k', '--insecure', '--compressed', '--raw', '-b', '--cookie', '-c',
                '--cookie-jar', '-u', '--user', '--netrc', '-x', '--proxy', '--proxy-user'} & set(args)
    assert set(env) == {'HOME', 'LC_ALL', 'PATH'} and env['LC_ALL'] == 'C' and env['PATH'] == os.defpath
    assert env['HOME'].startswith('/proc/self/fd/') and os.listdir(tmp_path) == []


def test_the_route_reads_through_the_transfer_and_keeps_a_direct_absence(tmp_path):
    data = manifest('1.5.16', URL, b'archive')
    curl = Curl(head(pairs=[('Content-Length', str(len(data)))]), data)
    found, text = release.manifest(release.Transfer(tmp_path, curl=curl), lambda: 30.0)
    assert found.url == URL and text == data.decode() and curl.calls[0][0] == release.MANIFEST
    failed = Curl(head(pairs=[('Content-Length', '8')]), b'', code=7)
    assert release.listing(release.Transfer(tmp_path, curl=failed), found, lambda: 30.0)[0] == release.UNAVAILABLE
    gone = Curl(head(404, [('Content-Length', '0')]))
    with pytest.raises(release.Absent):
        release.archive(release.Transfer(tmp_path, curl=gone), found, lambda: 30.0,
                        expected=(release.Stored(8), 'a' * 64), waiting=True)
    assert os.listdir(tmp_path) == []


# -- a local baseline: the installed bytes already in use, retained as the verified previous copy --------------------
# Every member, receipt and proof reference below is generated; none is a measurement of the real program.

LOCAL_MEMBER = b'\x7fELF generated local program\x00LINUX\x001.5.15\x00generated tail'


def local_copy(lab, version='1.5.15', data=LOCAL_MEMBER, *, receipt=True):
    """A generated local baseline, made the lab's default: the sole 0500 member of its own 0500 folder, and its
    receipt beside the route's state."""
    member = sha(data)
    root = lab.programs / f'local-antigravity-{version}-{member}'
    root.mkdir(mode=0o700)
    (root / 'antigravity').write_bytes(data)
    (root / 'antigravity').chmod(0o500)
    root.chmod(0o500)
    digest = program_bundle.bundle_digest(root, 'antigravity')
    evidence = release.LocalReceipt(release.LOCAL, version, member, member, digest, 'antigravity',
                                    data.index(b'\0' + version.encode() + b'\0') + 1, [sha(b'generated proof')])
    if receipt:
        evidence.save(lab.runtime)
    lab.old = lab.current = ProgramPin('antigravity', root / 'antigravity', digest, root)
    return evidence


def route_state(lab):
    return chain.folder(lab.runtime, 'antigravity-watch')


def write_state(lab, name, state, *, digest=None):
    with chain._locked(lab.runtime, 'antigravity-watch') as place:
        chain._durable(place, name, dict(state=state, digest=digest or release.key_of(state)))


def saved(lab, name):
    return json.loads((route_state(lab) / name).read_text())['state']


def test_the_local_form_cannot_be_read_as_the_archive_form_or_back():
    local = 'local-antigravity-1.5.15-' + 'd' * 64
    assert re.fullmatch(r'antigravity-(.+)-([a-f0-9]{64})', local) is None
    assert release.LOCAL_FOLDER.fullmatch('antigravity-1.5.15-' + 'd' * 64) is None
    assert release.LOCAL_FOLDER.fullmatch(local)['version'] == '1.5.15'
    assert [item.name for item in fields(release.Copy)] == ['version', 'raw', 'bundle', 'entry']


def test_a_local_baseline_is_admitted_only_with_its_receipt(lab):
    evidence = local_copy(lab)
    copy = release.describe(lab.current, lab.programs)
    assert isinstance(copy, release.LocalBaseline) and copy.origin == 'local-installed'
    assert (copy.version, copy.member, copy.bundle) == ('1.5.15', evidence.retained, lab.current.sha256)
    assert copy.receipt == release.key_of(asdict(evidence)) and copy.pin(lab.programs) == lab.current
    assert copy.artifact == chain.Artifact('1.5.15', lab.current.sha256)
    assert copy.mark not in (copy.member, copy.bundle) and release.LocalReceipt.read(lab.runtime, evidence.name) == evidence
    evidence.save(lab.runtime)  # the same receipt again is no change
    with pytest.raises(release.Hold, match='different local baseline receipt'):
        replace(evidence, proofs=[sha(b'another proof')]).save(lab.runtime)
    assert not hasattr(copy, 'raw')  # no archive is claimed for it


def unequal(lab, evidence):
    write_state(lab, evidence.name + '.baseline', dict(asdict(evidence), installed='e' * 64))


def mixed(lab, evidence):
    write_state(lab, evidence.name + '.baseline', dict(asdict(evidence), raw='e' * 64, url=URL))


def tampered(lab, evidence):
    state = asdict(evidence)
    write_state(lab, evidence.name + '.baseline', dict(state, version_at=state['version_at'] + 1),
                digest=release.key_of(state))


def unstated(lab, evidence):
    write_state(lab, evidence.name + '.baseline', dict(asdict(evidence), version_at=evidence.version_at + 1))


def other_bundle(lab, evidence):
    write_state(lab, evidence.name + '.baseline', dict(asdict(evidence), bundle='e' * 64))


def no_receipt(lab, evidence):
    (route_state(lab) / (evidence.name + '.baseline')).unlink()


def changed_member(lab, evidence):
    member = lab.current.path
    lab.current.bundle.chmod(0o700)
    member.chmod(0o700)
    member.write_bytes(LOCAL_MEMBER.replace(b'tail', b'TAIL'))
    member.chmod(0o500)
    lab.current.bundle.chmod(0o500)


def pin_digest(lab, evidence):
    lab.current = replace(lab.current, sha256='e' * 64)


def writable(lab, evidence):
    lab.current.bundle.chmod(0o700)


def beside(lab, evidence):
    lab.current.bundle.chmod(0o700)
    (lab.current.bundle / 'extra').write_bytes(b'x')
    lab.current.bundle.chmod(0o500)


def linked(lab, evidence):
    os.link(lab.current.path, lab.runtime / 'shared')  # the installed file, say, sharing the member's bytes


def loose(lab, evidence):
    lab.current.bundle.chmod(0o700)
    lab.current.path.chmod(0o700)
    lab.current.bundle.chmod(0o500)


@pytest.mark.parametrize('fault, reason', [
    (no_receipt, 'receipt missing'),
    (tampered, 'receipt unreadable'),
    (unequal, 'invalid local baseline receipt'),
    (mixed, 'invalid local baseline receipt'),
    (other_bundle, 'differs from its receipt'),
    (pin_digest, 'differs from its receipt'),
    (unstated, 'does not state its version'),
    (changed_member, 'member differs from its receipt'),
    (writable, 'one owned read-only member'),
    (beside, 'one owned read-only member'),
    (linked, 'one owned read-only member'),
    (loose, 'one owned read-only member'),
])
def test_missing_malformed_mixed_or_conflicting_local_evidence_holds_before_any_request(lab, fault, reason):
    fault(lab, local_copy(lab))
    with pytest.raises(release.Hold, match=reason):
        release.describe(lab.current, lab.programs)
    with pytest.raises(release.Hold, match='daily release unavailable|' + reason):
        lab.discover()
    assert not lab.calls and not lab.actions


def test_a_local_folder_is_never_accepted_by_its_name_alone(lab):
    local_copy(lab, receipt=False)
    with pytest.raises(release.Hold, match='receipt missing'):
        release.describe(lab.current, lab.programs)


def test_a_local_baseline_keeps_the_full_day_for_the_new_release(lab):
    local_copy(lab)
    status = lab.discover()
    assert START.isoformat() in status and DUE.isoformat() in status
    lab.advance(86399)
    assert 'waiting 24 hours' in lab.finish() and not lab.actions
    lab.advance(1)
    assert 'published' in lab.finish()
    assert lab.record.look_at == START.isoformat() and lab.record.wait_until == DUE.isoformat()


def test_the_local_version_itself_is_only_equal_to_default(lab):
    local_copy(lab)
    lab.manifest = manifest('1.5.15', BASE + '1.5.15-1/linux-x64/cli_linux_x64.tar.gz', b'x')
    assert 'equal to default' in lab.discover()
    assert lab.calls == [('GET', release.MANIFEST, release.discovery.METADATA_BYTES)] and not lab.sent


def test_a_local_prior_round_trips_tagged_and_survives_a_restart(lab):
    evidence = local_copy(lab)
    published(lab)
    prior = release.describe(lab.old, lab.programs)
    first = release.FirstReading.read(route_state(lab), '1.5.16')
    watch = release.Watch.read(route_state(lab), '1.5.16')
    assert first.prior == watch.prior == prior and isinstance(watch.candidate, release.Copy)
    assert saved(lab, '1.5.16.first')['prior'] == asdict(prior) and asdict(prior)['origin'] == 'local-installed'
    assert lab.receipts[watch.key].prior == lab.old  # the publication compared the local pin
    as_archive = release.Copy(prior.version, prior.member, prior.bundle, prior.entry)
    assert watch.key != replace(watch, prior=as_archive).key  # the local identity is kept in the key
    assert release.Adapter(**vars(lab.adapter())).resume()[0][1] == 'unchanged'  # a fresh adapter: state on disk
    assert release.LocalReceipt.read(lab.runtime, evidence.name) == evidence


def test_a_change_during_the_watch_restores_the_retained_local_bundle(lab):
    local_copy(lab)
    published(lab)
    lab.manifest = manifest('1.5.16', URL, b'different')
    assert 'restored' in lab.resume()[0][1]
    assert lab.current == lab.old and lab.current.bundle.name.startswith('local-antigravity-1.5.15-')
    assert lab.roles() == ['security', 'desk'] and lab.actions.count('rollback') == 1


@pytest.mark.parametrize('loss', ['folder', 'receipt', 'member'])
def test_an_unavailable_local_bundle_alarms_and_keeps_the_restore_pending(lab, loss):
    evidence = local_copy(lab)
    published(lab)
    receipt = route_state(lab) / (evidence.name + '.baseline')
    aside = lab.runtime / 'aside'
    if loss == 'folder':
        lab.old.bundle.chmod(0o700)
    elif loss == 'receipt':
        receipt.rename(aside)
    else:
        lab.old.bundle.chmod(0o700)
        lab.old.path.rename(aside)
    lab.manifest = manifest('1.5.16', URL, b'different')
    status = lab.resume()[0][1]
    assert 'rollback pending' in status and lab.current != lab.old and lab.roles() == ['security', 'desk']
    assert 'rollback pending' in lab.resume()[0][1] and lab.current != lab.old  # still pending, never elsewhere
    if loss == 'folder':
        lab.old.bundle.chmod(0o500)
    elif loss == 'receipt':
        aside.rename(receipt)
    else:
        aside.rename(lab.old.path)
        lab.old.bundle.chmod(0o500)
    lab.resume()
    assert lab.current == lab.old and lab.roles() == ['security', 'desk']


def test_a_publisher_rollback_below_a_local_default_names_its_local_identity(lab):
    local_copy(lab)
    prior = release.describe(lab.current, lab.programs)
    lab.manifest = manifest('1.5.14', BASE + '1.5.14-1/linux-x64/cli_linux_x64.tar.gz', b'x')
    assert 'publisher rollback' in lab.discover()
    alarms = [name for name in os.listdir(route_state(lab)) if name.endswith('.alarm')]
    assert len(alarms) == 1 and lab.roles() == ['security', 'desk'] and not lab.actions
    notice = release.Notice.read(route_state(lab), alarms[0])
    assert notice.digest == prior.mark and notice.version == '1.5.15'


def test_a_local_copy_is_never_a_candidate(lab):
    local_copy(lab)
    published(lab)
    state = saved(lab, '1.5.16.watch')
    local = asdict(release.describe(lab.old, lab.programs))
    write_state(lab, '1.5.16.watch', dict(state, candidate=dict(local, version='1.5.16')))
    with pytest.raises(release.Hold, match='never a candidate'):
        release.Watch.read(route_state(lab), '1.5.16')
    assert lab.resume() == [(None, 'watch unavailable', None)]


@pytest.mark.parametrize('prior', [
    dict(version='1.5.15', raw='d' * 64, bundle='e' * 64, entry='bin/agy', origin='local-installed'),
    dict(version='1.5.15', raw='d' * 64, bundle='e' * 64),
    dict(origin='local-installed', version='1.5.15', member='d' * 64, bundle='e' * 64, entry='antigravity'),
    dict(origin='archive', version='1.5.15', member='d' * 64, bundle='e' * 64, entry='antigravity',
         receipt='f' * 64),
])
def test_a_saved_prior_of_mixed_or_unknown_form_is_refused(prior):
    with pytest.raises(release.Hold):
        release.prior_of(prior)


def test_old_archive_records_read_untagged_with_their_keys(lab):
    published(lab)  # an archive prior, as every record before local baselines
    state = saved(lab, '1.5.16.first')
    assert set(state['prior']) == {'version', 'raw', 'bundle', 'entry'}
    watch = release.Watch.read(route_state(lab), '1.5.16')
    assert type(watch.prior) is release.Copy and watch.prior.mark == watch.prior.raw
    assert watch.key == release.key_of([asdict(watch.prior), asdict(watch.candidate), asdict(watch.release),
                                        asdict(watch.seen), watch.look, watch.prepared, watch.proof])


def test_a_later_archive_to_archive_move_leaves_the_local_baseline_behind(lab):
    evidence = local_copy(lab)
    local = lab.current
    published(lab)
    assert through_the_day(lab) == 'watch expired'
    lab.old = lab.current  # the published 1.5.16 archive copy is now the default and the previous copy
    archive = release.describe(lab.current, lab.programs)
    lab.archives[NEXT] = tarball(MEMBERS + [('share/new', 'file', 0o644, b'new')])
    lab.manifest = manifest('1.5.17', NEXT, lab.archives[NEXT])
    assert '1.5.17 waiting 24 hours' in lab.discover()  # a later day's look: the first sight of 1.5.17
    lab.advance(86400)
    assert 'published' in lab.finish('1.5.17')
    first = release.FirstReading.read(route_state(lab), '1.5.17')
    assert first.prior == archive and 'origin' not in saved(lab, '1.5.17.first')['prior']
    assert 'origin' not in saved(lab, '1.5.17.watch')['prior']
    lab.advance(3600)
    lab.manifest = manifest('1.5.17', NEXT, b'different')
    assert 'restored' in lab.resume()[0][1] and lab.current == archive.pin(lab.programs)
    assert release.describe(local, lab.programs).receipt == release.key_of(asdict(evidence))  # untouched
