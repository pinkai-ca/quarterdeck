"""Generated data only. Both archives contain inert strings. No transport, installed pin or program is used."""

import base64
from contextlib import contextmanager
from dataclasses import fields, is_dataclass, replace
from datetime import UTC, datetime, timedelta
import fcntl
import hashlib
from io import BytesIO
import json
import os
import ssl
from pathlib import Path
import tarfile
from types import SimpleNamespace

import pytest

from quarterdeck.harness import opencode_digest as route

V = '1.12.1'
OLD = '1.9.9'
START = datetime(2030, 1, 1, 9, tzinfo=UTC)
KEY = 'opencode-2030-01-01'
LATEST = route.ROOT + '/latest'
EXACT = route.ROOT + '/' + V
NPM = f'{route.REGISTRY}/{route.PACKAGE}/{V}'
TAG = f'{route.upstream.RELEASE_API}/tags/v{V}'
ASSET = f'{route.upstream.REPOSITORY}/releases/download/v{V}/opencode-linux-x64.tar.gz'
TARBALL = f'{route.REGISTRY}/{route.PACKAGE}/-/opencode-linux-x64-{V}.tgz'
REDIRECT = 'https://release-assets.githubusercontent.com/github-production-release-asset/123/abc-456?download=1'
BYTES = b'generated native bytes' * 100
ADDRESSES = ('http://127.0.0.1:2001', 'http://127.0.0.1:2002')


def digest(value):
    return hashlib.sha256(value).hexdigest()


def registry_signatures(world, *originals):
    """Generate distinct signatures on the same payload and record each verification."""
    seen = []

    def verify(key, payload, signature, *, remaining):
        assert key == route.KEY and payload == world.signed and remaining > 0
        seen.append(signature)
        return signature in (b'first', b'second', b'third')

    def set_entries(*entries):
        world.responses[NPM]['dist']['signatures'] = [
            dict(keyid=route.KEY, sig=base64.b64encode(value).decode()) for value in entries]

    world.signature = verify
    set_entries(*originals)
    return seen, set_entries


def archive(items):
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for name, value in items:
            member = tarfile.TarInfo(name)
            member.mode, member.size = 0o755, len(value)
            tar.addfile(member, BytesIO(value))
    return buf.getvalue()


def encode(value):
    if isinstance(value, datetime):
        return {'time': value.isoformat()}
    if is_dataclass(value):
        return {'type': type(value).__name__, 'args': [encode(getattr(value, f.name)) for f in fields(value)]}
    if isinstance(value, tuple):
        return [encode(item) for item in value]
    return value


def decode(value):
    if isinstance(value, list):
        return tuple(map(decode, value))
    if isinstance(value, dict):
        if 'time' in value:
            return datetime.fromisoformat(value['time'])
        return getattr(route, value['type'])(*map(decode, value['args']))
    return value


class Journal:
    """Reopen the generated store for every read. A cut discards all caller state."""

    def __init__(self, folder):
        self.folder = folder

    @contextmanager
    def lock(self, *, wait=False):
        with (self.folder / 'lock').open('a') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
            else:
                yield True

    def work(self, key):
        return route.discovery.poll_lock(self.path('work', key))

    def path(self, table, key):
        return self.folder / (table + '-' + digest(json.dumps(encode(key)).encode()))

    def save(self, table, key, value):
        path = self.path(table, key)
        temp = path.with_suffix('.writing')
        temp.write_text(json.dumps(encode((key, value))))
        temp.replace(path)

    def read(self, table, key):
        path = self.path(table, key)
        return decode(json.loads(path.read_text()))[1] if path.exists() else None

    def keys(self, table):
        return [decode(json.loads(p.read_text()))[0] for p in self.folder.glob(table + '-*') if not p.suffix]

    def values(self, table):
        return [self.read(table, key) for key in self.keys(table)]


class World:
    def __init__(self, tmp):
        self.folder = tmp
        self.programs = tmp / 'programs'
        self.programs.mkdir(mode=0o700)
        self.time = START
        self.urls, self.events, self.syncs, self.measures = [], [], [], []
        self.receipts, self.proofs, self.messages, self.failed = {}, {}, {}, {}
        self.responses = {}
        self.complete, self.signature_ok, self.attestation = True, True, 'verified'
        self.pool_data = {str(n): SimpleNamespace(name=str(n), kind='endpoint', paid_by_key=False, endpoint=url)
                          for n, url in enumerate(ADDRESSES)}
        self.routes = tuple(route.Route(str(n), digest(url.encode()), 'model') for n, url in enumerate(ADDRESSES))
        self.setup()
        root = self.programs / 'previous'
        root.mkdir(mode=0o700)
        (root / 'opencode').write_bytes(b'p' * len(BYTES))
        (root / 'opencode').chmod(0o500)
        root.chmod(0o500)
        source = route.Identity(OLD, route.NATIVE, '1' * 64, 8, 10, '1' * 128, '2' * 40, len(BYTES), True)
        pin = route.Pin(source, digest(b'p' * len(BYTES)), route.program_bundle.bundle_digest(root, Path('opencode')))
        root.rename(self.programs / pin.directory)
        self.prior = self.active = route.Selection(pin, 'first')
        self.scope_value = route.Scope(self.prior, self.routes, 'c' * 64, route.contract())
        self.cuts = set()

    def setup(self, binary=BYTES, member='package/bin/opencode'):
        package = dict(name=route.PACKAGE, version=V, os=['linux'], cpu=['x64'])
        manifest = json.dumps(package).encode()
        tgz = archive([('package/package.json', manifest), (member, binary)])
        github = archive([('opencode', BYTES)])
        integrity = 'sha512-' + base64.b64encode(hashlib.sha512(tgz).digest()).decode()
        self.signed = f'{route.PACKAGE}@{V}:{integrity}'.encode()
        dist = dict(integrity=integrity, tarball=TARBALL, shasum=hashlib.sha1(tgz).hexdigest(), fileCount=2,
                    unpackedSize=len(manifest) + len(binary), signatures=[dict(keyid=route.KEY, sig='c2ln')])
        native = dict(package, _npmUser={'name': 'GitHub Actions'}, maintainers=[{'name': 'thdxr'}], dist=dist)
        root = dict(name='opencode-ai', version=V, optionalDependencies={route.PACKAGE: V})
        asset = dict(name='opencode-linux-x64.tar.gz', browser_download_url=ASSET, size=len(github),
                     digest='sha256:' + digest(github))
        tag = dict(tag_name='v' + V, html_url=f'{route.upstream.REPOSITORY}/releases/tag/v{V}', draft=False,
                   prerelease=False, assets=[asset], id=77)
        self.responses.update({LATEST: dict(root, optionalDependencies={route.PACKAGE: V}), EXACT: root, NPM: native, TAG: tag, TARBALL: tgz, ASSET: github})

    def clock(self):
        return (self.time - START).total_seconds()

    def pause(self, seconds):
        self.time += timedelta(seconds=seconds)

    def get(self, url, *, timeout, proxies, redirects):
        assert 0 < timeout <= 10 and proxies == {} and redirects is False
        self.urls.append((url, self.clock()))
        data = self.responses[url]
        if callable(data):
            data = data()
        status = data if isinstance(data, int) else 302 if isinstance(data, str) else 200
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        response = BytesIO(raw)
        response.length, response.status, response.location, response.complete = len(raw), status, data, self.complete
        return response

    def allowed(self, origin):
        return self.failed.get(origin, 0) <= self.clock()

    def record_outage(self, fact):
        route.Backoff(Journal(self.folder), lambda: self.time).record_outage(fact)

    def outage(self, look, endpoint):
        return route.Backoff(Journal(self.folder), lambda: self.time).outage(look, endpoint)

    def failure(self, origin):
        self.events.append(('failure', origin))
        self.failed[origin] = self.clock() + 10

    def success(self, origin, status, size, sha):
        assert '/' not in origin and status == 200 and size > 0 and len(sha) in (64, 128)
        self.failed.pop(origin, None)

    def signature(self, key, payload, signature, *, remaining):
        assert key == 'SHA256:DhQ8wR5APBvFHLF/+Tc+AYvPOdTpcIDqOhxsBHRwC7U' and remaining > 0
        return payload == self.signed and signature == b'sig' and self.signature_ok

    def attest(self, asset, metadata, *, remaining):
        assert asset.version == V and metadata['tag_name'] == 'v' + V and remaining > 0
        return self.attestation

    @contextmanager
    def reserve(self, programs, size):
        assert programs == self.programs and size > 2 * route.LIMIT
        self.events.append('reserved')
        yield

    def scope(self):
        return replace(self.scope_value, prior=self.active)

    def pool(self, name):
        return self.pool_data[name]

    def current(self):
        return self.active

    def measure(self, trial, *, remaining):
        assert trial not in self.measures and 0 < remaining <= 6600
        trial.candidate.verify(self.programs)
        self.measures.append(trial)
        rows = tuple((name, digest(name.encode())) for name in route.opencode_cases.CASES)
        proof = route.Proof(trial, rows, route.POSITIVE, True)
        self.proofs[trial] = proof
        return proof

    def retained(self, trial):
        return self.proofs.get(trial)

    def cut(self, name):
        if name in self.cuts:
            self.cuts.remove(name)
            raise SystemExit(name)

    def publish(self, expected, candidate, *, key, remaining):
        assert expected == self.active and remaining > 0
        self.events.append('publish')
        self.cut('before')
        self.active = route.Selection(candidate, 'second')
        self.receipts[key] = route.Receipt(key, expected, self.active, self.time)
        self.cut('publish')

    def receipt(self, key):
        return self.receipts.get(key)

    def rollback(self, expected, prior, *, key):
        assert expected == self.active and prior == self.prior.pin
        self.events.append('rollback')
        self.active = route.Selection(prior, 'third')
        self.receipts[key] = route.Receipt(key, expected, self.active, self.time)
        self.cut('rollback')

    def alarm(self, recipient, key, reason):
        assert self.messages.setdefault(key, (recipient, reason)) == (recipient, reason)
        self.events.append(recipient)
        self.cut(recipient)
        return True

    def open(self, machine=('Linux', 'x86_64', 'glibc')):
        sources = route.Sources(self.get, self.attest, self.signature, self, self.clock)
        return route.RouteCheck(self.programs, machine, sources, Journal(self.folder), self, now=lambda: self.time,
                                reserve=self.reserve, sync=lambda fd: self.syncs.append(os.fstat(fd).st_mode),
                                recipients=dict(security='reviewer', desk='office'))

    def watch(self, hour):
        self.time = START + hour * route.HOUR
        return self.open().recover()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(route.write_bound, 'disk_space', lambda _: (32 * route.LIMIT, 64 * route.LIMIT))
    return World(tmp_path)


def test_two_verified_archives_two_local_routes_and_no_live_admission(world):
    world.responses[REDIRECT] = world.responses[ASSET]
    world.responses[ASSET] = REDIRECT
    check = world.open()
    assert check.daily(START) == 'published'
    assert world.open().daily(START) == 'published'
    assert world.active.pin.executable == digest(BYTES)
    assert world.active.pin.source.attested and len(world.syncs) == 3
    assert [(trial.phase, trial.route) for trial in world.measures] == [
        (phase, r) for phase in ('rehearsal', 'fixed') for r in world.routes]
    assert len(check.journal.values('proof')) == 4
    assert all(check.journal.read('proof', t) == world.proofs[t] for t in world.measures)
    urls = [url for url, _ in world.urls]
    assert urls.count(LATEST) == 1 and urls.count(ASSET) == urls.count(TARBALL) == urls.count(REDIRECT) == 1
    assert urls.count(NPM) == urls.count(TAG) == urls.count(EXACT) == 6
    assert route.upstream.MANIFEST not in urls
    assert world.events == ['reserved', 'publish']
    world.prior.pin.verify(world.programs)
    world.active.pin.verify(world.programs)


@pytest.mark.parametrize('machine', [('Linux', 'x86_64', 'musl'), ('Linux', 'aarch64', 'glibc'),
                                     ('Linux', 'x86_64-baseline', 'glibc'), ('other', 'x86_64', 'glibc')])
def test_platform_must_be_the_reviewed_machine(world, machine):
    with pytest.raises(route.Hold):
        world.open(machine)
    assert not world.urls


@pytest.mark.parametrize('v', ['2.0.0', '1.02.0', '1.4', '1.0.0-rc1', '1.0.0+linux', '1.' + '1' * 40 + '.0'])
def test_only_canonical_versions_enter_paths(world, v):
    world.responses[LATEST]['version'] = v
    assert world.open().daily(START) == 'unproved'
    assert world.urls == [(LATEST, 0)]


@pytest.mark.parametrize('change', [
    'cpu', 'os', 'bin', 'scripts', 'maintainers', 'publisher', 'count', 'size', 'tarball', 'key', 'signature',
    'attestation', 'draft', 'prerelease', 'tag', 'redirect', 'manifest', 'signature-value', 'missing-sha',
])
def test_unproved_metadata_never_stages_or_spends(world, change):
    npm, github = world.responses[NPM], world.responses[TAG]
    dist = npm['dist']
    if change in ('cpu', 'os', 'bin', 'scripts', 'maintainers'):
        npm[change] = []
    elif change == 'publisher':
        npm['_npmUser']['name'] = 'other'
    elif change == 'count':
        dist['fileCount'] = 3
    elif change == 'size':
        dist['unpackedSize'] = 4 * len(BYTES) + 1
    elif change == 'tarball':
        dist['tarball'] = TARBALL + '?other'
    elif change == 'key':
        dist['signatures'][0]['keyid'] = 'unknown'
    elif change == 'signature':
        world.signature_ok = False
    elif change == 'signature-value':
        dist['signatures'][0]['sig'] = 'b3RoZXI='
    elif change == 'attestation':
        world.attestation = 'unknown'
    elif change in ('draft', 'prerelease'):
        github[change] = True
    elif change == 'tag':
        github['tag_name'] = 'v' + OLD
    elif change == 'redirect':
        world.responses[ASSET] = REDIRECT.replace('.com/', '.com.invalid/')
    elif change == 'manifest':
        github['assets'][0]['browser_download_url'] = ASSET + '?other'
    else:
        del github['assets'][0]['digest']
    assert world.open().daily(START) in ('unreachable', 'unproved')
    assert not world.syncs and not world.measures and world.active == world.prior
    assert list(world.programs.iterdir()) == [world.programs / world.prior.pin.directory]


@pytest.mark.parametrize('change', ['github', 'npm', 'native', 'version', 'dependency'])
def test_mismatch_alarms_both_once_and_cleans_partial_files(world, change):
    if change in ('github', 'npm'):
        url = ASSET if change == 'github' else TARBALL
        world.responses[url] = b'!' + world.responses[url][1:]
    elif change == 'native':
        world.setup(b'x' * len(BYTES))
    elif change == 'version':
        world.responses[EXACT]['version'] = OLD
    else:
        world.responses[EXACT]['optionalDependencies'][route.PACKAGE] = OLD
    assert world.open().daily(START) == 'mismatch'
    world.open().recover()
    assert sorted(world.messages.values()) == [('office', 'mismatch'), ('reviewer', 'mismatch')]
    assert not world.measures and len(list(world.programs.iterdir())) == 1


def test_only_fixed_package_members_are_admitted(world):
    world.setup(member='package/other')
    assert world.open().daily(START) == 'unproved'
    assert not world.measures and len(list(world.programs.iterdir())) == 1


@pytest.mark.parametrize('phase', ['rehearsal', 'fixed', 'before-publication'])
def test_each_reread_can_stop_the_handoff(world, phase):
    original = world.responses[TAG]
    after = {'rehearsal': 0, 'fixed': 2, 'before-publication': 4}[phase]

    def metadata():
        seen = sum(url == TAG for url, _ in world.urls)
        return dict(original, id=88) if seen == after + 2 else original

    world.responses[TAG] = metadata
    assert world.open().daily(START) == 'changed'
    assert len(world.measures) == after and world.active == world.prior and len(world.messages) == 2


@pytest.mark.parametrize('change', ['remote', 'paid', 'same', 'missing', 'substitute', 'cases', 'positive',
                                    'cleanup', 'contract', 'late'])
def test_generated_routes_must_be_distinct_complete_and_current(world, change):
    measure = world.measure

    def observe(trial, **options):
        proof = measure(trial, **options)
        if len(world.measures) == 4:
            first = world.measures[2]
            if change == 'missing':
                del world.proofs[first]
            if change == 'substitute':
                world.proofs[first] = proof
            if change == 'cases':
                return replace(proof, cases=proof.cases[1:])
            if change == 'positive':
                return replace(proof, positives=())
            if change == 'cleanup':
                return replace(proof, cleaned=False)
            if change == 'contract':
                world.scope_value = replace(world.scope_value, contract='stale')
            if change == 'late':
                world.pause(3000)
        return proof

    world.measure = observe
    if change == 'remote':
        world.pool_data['0'].endpoint = 'https://example.invalid'
    if change == 'paid':
        world.pool_data['1'].paid_by_key = True
    if change == 'same':
        world.scope_value = replace(world.scope_value, routes=(world.routes[0],) * 2)
    assert world.open().daily(START) in ('unproved', 'proof-missing', 'expired')
    assert world.active == world.prior and 'publish' not in world.events


@pytest.mark.parametrize('url', [NPM, TAG])
@pytest.mark.parametrize('status', [404, 410, 429, 500])
def test_only_two_exact_404s_in_one_hour_prove_withdrawal(world, url, status):
    assert world.open().daily(START) == 'published'
    world.responses[url] = status
    world.urls.clear()
    if status == 404:
        assert world.watch(1) == ['confirming']
        saved = world.open().journal.read('publication', KEY)
        assert saved.confirmations == ((url, START + route.HOUR),) and saved.slot == 1
        world.pause(59)
        assert world.open().recover() == ['confirming'] and not world.messages
        world.pause(1)
        assert world.open().recover() == ['withdrawn']
    else:
        assert world.watch(1) == ['unreachable']
    assert [second for name, second in world.urls if name == url] == ([3600, 3660] if status == 404 else [3600])
    assert all(name in (NPM, TAG, EXACT) for name, _ in world.urls)
    assert len(world.messages) == (2 if status == 404 else 0)
    assert world.events.count('rollback') == int(status == 404)


def test_single_404_or_two_separate_ticks_do_not_prove_withdrawal(world):
    assert world.open().daily(START) == 'published'
    values = iter((404, 410, 404, world.responses[NPM]))
    world.responses[NPM] = lambda: next(values)
    assert world.watch(1) == ['confirming']
    world.pause(60)
    assert world.open().recover() == ['unreachable']
    assert world.watch(2) == ['confirming']
    world.pause(60)
    assert world.open().recover() == ['unchanged']
    assert 'rollback' not in world.events


@pytest.mark.parametrize('field', ['integrity', 'shasum', 'digest', 'size', 'id', 'deprecated', 'draft',
                                   'prerelease', 'missing-asset'])
def test_exact_proved_source_changes_restore_the_prior_pin(world, field):
    assert world.open().daily(START) == 'published'
    npm, gh = world.responses[NPM], world.responses[TAG]
    if field == 'integrity':
        npm['dist'][field] = 'sha512-' + base64.b64encode(bytes(64)).decode()
    elif field == 'shasum':
        npm['dist'][field] = 'a' * 40
    elif field == 'deprecated':
        npm[field] = 'removed'
    elif field == 'digest':
        gh['assets'][0][field] = 'sha256:' + 'a' * 64
    elif field == 'size':
        gh['assets'][0][field] += 1
    elif field == 'id':
        gh[field] += 1
    elif field == 'missing-asset':
        gh['assets'] = []
    else:
        gh[field] = True
    reason = 'changed' if field in ('integrity', 'shasum', 'digest', 'size', 'id') else 'withdrawn'
    assert world.watch(1) == [reason]
    world.watch(2)
    assert world.active.pin == world.prior.pin and world.events.count('rollback') == 1
    assert sorted(world.messages.values()) == [('office', reason), ('reviewer', reason)]


def test_uncertain_sources_back_off_and_do_not_roll_back(world):
    assert world.open().daily(START) == 'published'
    world.complete = False
    world.responses[TAG]['assets'] = []
    assert world.watch(1) == ['unreachable']
    world.responses[NPM]['dist'].pop('integrity')
    assert world.watch(2) == ['unreachable']
    assert world.events.count(('failure', 'api.github.com')) >= 2
    assert world.events.count(('failure', 'registry.npmjs.org')) >= 1
    assert not world.messages and 'rollback' not in world.events


def test_attestation_cannot_disappear(world):
    assert world.open().daily(START) == 'published'
    world.attestation = 'absent'
    assert world.watch(1) == ['unreachable']
    assert world.open().daily(START + route.HOUR) == 'published'
    assert not world.messages and 'rollback' not in world.events


@pytest.mark.parametrize('uncertain', ['missing', 'key', 'generation', 'prior', 'candidate', 'time'])
def test_publication_recovery_uses_only_the_original_receipt(world, uncertain):
    world.cuts.add('publish')
    with pytest.raises(SystemExit):
        world.open().daily(START)
    original = world.receipts[KEY]
    world.receipts[KEY] = {
        'missing': None, 'key': replace(original, key='another'),
        'generation': replace(original, current=replace(world.active, generation='first')),
        'prior': replace(original, prior=world.active), 'candidate': replace(original, current=world.prior),
        'time': replace(original, published_at=START.replace(tzinfo=None)),
    }[uncertain]
    assert world.watch(1) == ['pending']
    assert world.open().daily(START) == 'interrupted'
    world.receipts[KEY] = original
    assert world.watch(3) == ['unchanged']
    saved = world.open().journal.read('publication', KEY)
    assert saved.receipt == original and saved.slot == 3 and saved.missed == 2
    count = len(world.urls)
    world.watch(3.5)
    world.watch(24)
    world.watch(25)
    assert len(world.urls) == count and world.open().journal.read('publication', KEY).ended
    assert world.events.count('publish') == 1


def test_before_publication_cut_and_lock_contention_never_spend_again(world):
    with world.open().journal.lock() as owned:
        assert owned and world.open().daily(START) == 'busy' and world.open().recover() == ['busy']
    world.cuts.add('before')
    with pytest.raises(SystemExit):
        world.open().daily(START)
    assert world.watch(25) == ['pending']
    assert world.open().daily(world.time) == 'pending'
    assert len(world.measures) == 4 and world.events.count('publish') == 1


@pytest.mark.parametrize('cut', ['rollback', 'reviewer', 'office'])
def test_unsettled_obligations_survive_watch_end(world, cut):
    assert world.open().daily(START) == 'published'
    world.cuts.add(cut)
    world.responses[TAG]['draft'] = True
    with pytest.raises(SystemExit):
        world.watch(23)
    calls = len(world.urls)
    world.watch(25)
    world.watch(26)
    assert len(world.urls) == calls
    action = world.open().journal.read('action', KEY)
    assert action.rollback == 'restored' and action.recipients == ()
    assert world.events.count('rollback') == 1 and len(world.messages) == 2
    assert world.events.count('reviewer') == (2 if cut == 'reviewer' else 1)


def test_unknown_rollback_receipt_does_not_repeat_the_change(world):
    assert world.open().daily(START) == 'published'
    world.responses[TAG]['draft'] = True
    world.cuts.add('rollback')
    with pytest.raises(SystemExit):
        world.watch(1)
    del world.receipts[KEY + '-restore']
    world.watch(2)
    world.watch(26)
    assert world.events.count('rollback') == 1 and len(world.messages) == 2
    assert world.open().journal.read('action', KEY).rollback == 'pending'


def test_same_pin_in_a_successor_generation_is_not_rolled_back(world):
    assert world.open().daily(START) == 'published'
    successor = replace(world.active, generation='successor')
    world.active = successor
    world.responses[TAG]['id'] += 1
    assert world.watch(2) == ['changed']
    assert world.open().journal.read('action', KEY).rollback == 'superseded'
    assert 'rollback' not in world.events and world.current() == successor and len(world.messages) == 2


@pytest.mark.parametrize('hour', [16, 25])
def test_daily_regression_alarms_once_and_only_reverts_inside_watch(world, hour):
    assert world.open().daily(START) == 'published'
    world.time += hour * route.HOUR
    world.responses[LATEST].update(version=OLD, optionalDependencies={route.PACKAGE: OLD})
    assert world.open().daily(world.time) == 'older'
    assert world.open().daily(world.time) == 'older'
    assert world.events.count('rollback') == int(hour < 24)
    assert len(world.messages) == 2


def test_failed_rollback_does_not_block_the_other_alarm(world):
    assert world.open().daily(START) == 'published'
    world.responses[TAG]['draft'] = True
    entry = world.programs / world.prior.pin.directory / 'opencode'
    entry.chmod(0o400)
    assert world.watch(2) == ['withdrawn']
    assert 'rollback' not in world.events and len(world.messages) == 2
    entry.chmod(0o500)
    world.watch(26)
    assert world.events.count('rollback') == 1 and len(world.messages) == 2


def test_no_new_budget_at_a_late_first_entry_and_no_late_default_credit(world):
    world.pause(600)
    assert world.open().daily(START) == 'expired'
    assert not world.urls and not world.measures
    world.time = START + route.DAY
    publish = world.publish

    def late(*args, **kwargs):
        world.pause(3600)
        publish(*args, **kwargs)

    world.publish = late
    assert world.open().daily(world.time) == 'late'
    assert world.open().journal.values('publication')[0].receipt.published_at == world.time
    assert world.events.count('publish') == 1


def test_exact_watch_never_confirms_too_early_or_outside_its_window(world):
    assert world.open().daily(START) == 'published'
    world.responses[TAG] = 404
    assert world.watch(1.999) == ['unreachable']
    assert world.watch(23.999) == ['unreachable']
    assert len([name for name, _ in world.urls if name == TAG]) == 8
    assert not world.messages


def test_the_other_host_still_proves_a_change_during_an_outage(world):
    assert world.open().daily(START) == 'published'
    world.responses[NPM] = 429
    world.responses[TAG]['id'] += 1
    assert world.watch(1) == ['changed']
    assert world.events.count('rollback') == 1 and len(world.messages) == 2


def test_daily_equal_revalidates_the_published_version_and_observes_mutation(world):
    assert world.open().daily(START) == 'published'
    world.time += 16 * route.HOUR
    world.responses[TAG]['id'] += 1
    assert world.open().daily(world.time) == 'changed'
    assert world.events.count('rollback') == 1 and len(world.messages) == 2
    assert len(world.measures) == 4


def test_independent_persistent_backoff_and_visible_repeat(world):
    def read():
        return route.Backoff(Journal(world.folder), lambda: world.time)

    origin = 'registry.npmjs.org'
    read().failure(origin)
    assert not read().allowed(origin) and read().allowed('api.github.com')
    assert read().repeated() == []
    world.pause(60)
    assert read().allowed(origin)
    read().failure(origin)
    world.pause(119)
    assert not read().allowed(origin) and read().repeated() == [origin]
    world.pause(1)
    assert read().allowed(origin)
    read().success(origin, 200, 8, 'f' * 64)
    assert not read().repeated()


def test_failed_space_reservation_precedes_archive_reads(world, monkeypatch):
    monkeypatch.setattr(route.write_bound, 'disk_space', lambda _: (0, route.LIMIT))
    assert world.open().daily(START) == 'space'
    assert not any(url in (ASSET, TARBALL) for url, _ in world.urls)
    assert not world.syncs and not world.measures


@pytest.mark.parametrize('outcome', ['success', 'lost-reply', 'parent-sync'])
def test_sealed_bundle_and_reused_scratch_name_survive_rename(world, monkeypatch, outcome):
    rename = route.post_dir._rename_noreplace
    moved = []

    def publish(source, destination, source_fd, destination_fd):
        assert source_fd == destination_fd
        assert os.path.samestat(os.fstat(source_fd), world.programs.stat())
        scratch = world.programs / source
        bundle = world.programs / destination
        assert source.startswith('.opencode-pair-')
        assert [mode & 0o777 for mode in world.syncs] == [0o500, 0o500]
        assert scratch.stat().st_mode & 0o777 == 0o500
        assert (scratch / 'opencode').stat().st_mode & 0o777 == 0o500
        inode = scratch.stat().st_ino
        rename(source, destination, source_fd, destination_fd)
        moved.append((bundle, inode, scratch))
        scratch.mkdir(mode=0o700)
        (scratch / 'opencode').write_bytes(b'new occupant')
        if outcome == 'lost-reply':
            raise OSError('reply lost')

    monkeypatch.setattr(route.post_dir, '_rename_noreplace', publish)
    check = world.open()
    sync = check.sync

    def barrier(fd):
        sync(fd)
        return outcome != 'parent-sync' or len(world.syncs) < 3

    check.sync = barrier
    expected = {'success': 'published', 'lost-reply': 'unproved', 'parent-sync': 'sync-failed'}
    assert check.daily(START) == expected[outcome]
    (bundle, inode, scratch), = moved
    assert bundle.stat().st_ino == inode and bundle.stat().st_mode & 0o777 == 0o500
    assert (bundle / 'opencode').stat().st_mode & 0o777 == 0o500
    assert (bundle / 'opencode').read_bytes() == BYTES
    assert (scratch / 'opencode').read_bytes() == b'new occupant'
    assert len(world.measures) == (4 if outcome == 'success' else 0)
    assert check.journal.read('candidate', (route.NATIVE, V)).spent


def test_failed_stage_leaves_a_replacement_entry_alone(world):
    check = world.open()

    def failed(fd):
        scratch, = world.programs.glob('.opencode-pair-*')
        entry = scratch / 'opencode'
        entry.unlink()
        entry.write_bytes(b'new occupant')
        return False

    check.sync = failed
    assert check.daily(START) == 'sync-failed'
    scratch, = world.programs.glob('.opencode-pair-*')
    assert (scratch / 'opencode').read_bytes() == b'new occupant'
    assert not world.measures and world.current() == world.prior


def test_verified_version_is_reused_only_after_rehash_and_never_replaced(world):
    check = world.open()
    budget = route.discovery.Budget(world.clock)
    source = check.sources.identify(V, budget)

    def stage():
        return route.stage(world.programs, source, check.sources, budget, reserve=world.reserve, sync=check.sync)

    first = stage()
    entry = world.programs / first.directory / 'opencode'
    inode = entry.stat().st_ino
    assert stage() == first and entry.stat().st_ino == inode
    entry.chmod(0o700)
    entry.write_bytes(b'other')
    entry.chmod(0o500)
    with pytest.raises(route.Hold):
        stage()
    assert entry.read_bytes() == b'other' and entry.stat().st_ino == inode
    assert not list(world.programs.glob('.opencode-pair-*'))

@pytest.mark.parametrize('second', ['verified', 'unknown-key', 'invalid', 'empty', 'excess'])
def test_registry_verifies_each_signature_on_one_exact_payload(world, second):
    signatures = world.responses[NPM]['dist']['signatures']
    signatures.append(dict(keyid=route.KEY, sig=base64.b64encode(b'second').decode()))
    if second == 'unknown-key':
        signatures[1]['keyid'] = 'unknown'
    if second == 'empty':
        signatures.clear()
    if second == 'excess':
        signatures.extend([signatures[0]] * 3)
    seen = []

    def verify(key, payload, signature, *, remaining):
        assert key == route.KEY and payload == world.signed and remaining > 0
        seen.append(signature)
        return signature == b'sig' or signature == b'second' and second == 'verified'

    world.signature = verify
    result = world.open().daily(START)
    if second == 'verified':
        assert result == 'published' and seen == [b'sig', b'second'] * 6
    else:
        assert result == 'unreachable' and not world.measures and not world.syncs
        if second == 'invalid':
            assert seen == [b'sig', b'second']


def test_installed_attestation_applies_to_a_new_version_even_before_its_first_receipt(world):
    world.attestation = 'absent'
    assert world.open().daily(START) == 'unreachable'
    assert world.open().journal.read('attested', route.NATIVE) is True
    first = world.open().journal.read('candidate', (route.NATIVE, V))
    assert first.look == START and first.identity is None and not first.spent
    world.time += route.DAY
    world.attestation = 'verified'
    assert world.open().daily(world.time) == 'expired'
    assert not world.measures and not world.syncs


@pytest.mark.parametrize('cut', ['transfer', 'trial', 'failed-proof'])
def test_first_candidate_receipt_and_spend_survive_a_second_and_third_day(world, cut):
    original = world.measure

    def interrupted(trial, **options):
        proof = original(trial, **options)
        if cut == 'trial':
            raise SystemExit('during trial')
        return replace(proof, cleaned=False)

    world.measure = interrupted
    if cut == 'transfer':
        world.cuts.add('transfer')
        world.responses[ASSET] = lambda: world.cut('transfer')
    if cut == 'failed-proof':
        assert world.open().daily(START) == 'proof-missing'
    else:
        with pytest.raises(SystemExit):
            world.open().daily(START)
    first = world.open().journal.read('candidate', (route.NATIVE, V))
    assert first.look == START and first.identity.attested and first.spent
    world.time += route.DAY
    assert world.open().daily(world.time, extended_testing=True) == 'spent'
    world.time += route.DAY
    world.responses[TAG]['id'] += 1
    assert world.open().daily(world.time) == 'changed'
    assert world.open().journal.read('candidate', (route.NATIVE, V)) == first
    assert len(world.messages) == 2 and len(world.measures) == int(cut != 'transfer')
    assert sum(url == ASSET for url, _ in world.urls) == 1


@pytest.mark.parametrize('position', [1, 2, 3])
def test_explicit_sync_failure_never_permits_a_trial(world, position):
    check = world.open()

    def sync(fd):
        world.syncs.append(os.fstat(fd).st_mode)
        return len(world.syncs) != position

    check.sync = sync
    assert check.daily(START) == 'sync-failed'
    assert len(world.syncs) == position and not world.measures and world.current() == world.prior
    assert not list(world.programs.glob('.opencode-pair-*'))


def test_daily_transfers_and_trials_leave_room_for_independent_recovery(world):
    get, measure = world.get, world.measure
    observed = []

    def concurrent(point):
        journal = Journal(world.folder)
        with journal.lock() as owned:
            assert owned
            journal.save('action', point, route.Action('older', ('reviewer',)))
        assert world.open().recover() == []
        assert journal.read('action', point).recipients == ()
        assert world.open().daily(START) == 'busy'
        observed.append(point)

    def transfer(url, **options):
        if url in (ASSET, TARBALL):
            concurrent('archive-' + str(len(observed)))
        return get(url, **options)

    def trial(*args, **options):
        concurrent('trial-' + str(len(observed)))
        return measure(*args, **options)

    world.get, world.measure = transfer, trial
    assert world.open().daily(START) == 'published'
    assert len(observed) == len(world.messages) == 6


def test_confirmations_are_endpoint_specific_and_expire_at_the_publication_hour(world):
    publish = world.publish

    def delayed(*args, **options):
        world.pause(120)
        publish(*args, **options)

    world.publish = delayed
    assert world.open().daily(START) == 'published'
    original = world.responses[NPM]
    world.responses[NPM] = 404
    assert world.watch(1) == ['published']
    world.pause(120)
    assert world.open().recover() == ['confirming']
    world.responses[NPM], world.responses[TAG] = original, 404
    world.pause(60)
    assert world.open().recover() == ['confirming']
    assert not world.messages
    world.time = START + 2 * route.HOUR + timedelta(seconds=120)
    assert world.open().recover() == ['confirming']
    assert not world.messages
    world.pause(60)
    assert world.open().recover() == ['withdrawn']
    assert world.events.count('rollback') == 1


def test_first_404_survives_cut_during_other_source_and_watch_never_holds_global_lock(world):
    assert world.open().daily(START) == 'published'
    world.responses[NPM] = 404
    original = world.responses[TAG]

    def other_source():
        with world.open().journal.lock() as owned:
            assert owned
        assert world.open().recover() == ['busy']
        raise SystemExit('interrupted hour')

    world.responses[TAG] = other_source
    with pytest.raises(SystemExit):
        world.watch(1)
    world.responses[TAG] = original
    assert world.open().recover() == ['confirming']
    world.pause(60)
    assert world.open().recover() == ['withdrawn']
    assert len(world.messages) == 2 and world.events.count('rollback') == 1


def test_lost_rollback_reply_then_supersession_uses_the_durable_receipt(world):
    assert world.open().daily(START) == 'published'
    world.responses[TAG]['draft'] = True
    world.cuts.add('rollback')
    with pytest.raises(SystemExit):
        world.watch(1)
    successor = replace(world.active, generation='fourth')
    world.active = successor
    world.watch(26)
    assert world.active == successor and world.events.count('rollback') == 1
    assert world.open().journal.read('action', KEY).rollback == 'restored-then-superseded'
    assert len(world.messages) == 2

def next_day(world, days=1):
    world.time += days * route.DAY
    return world.open().daily(world.time)


def fail_with(error):
    def read():
        raise error
    return read


@pytest.mark.parametrize('url', [TAG, NPM])
@pytest.mark.parametrize('fault, cause', [
    (408, 408), (429, 429), (500, 500), (503, 503), (599, 599),
    (fail_with(TimeoutError()), 'timeout'), (fail_with(ConnectionResetError()), 'connection'),
    (fail_with(ssl.SSLError()), 'tls'),
])
def test_only_next_daily_look_can_use_a_transport_deferral(world, url, fault, cause):
    original = world.responses[url]
    world.responses[url] = fault
    assert world.open().daily(START) == 'source-outage'
    saved = world.open().journal.read('daily', KEY)
    look, result, evidence = saved
    assert look == evidence.first_seen == evidence.look == START and result == 'source-outage'
    assert evidence.missed_target == START + route.HOUR
    endpoint = 'github' if url == TAG else 'native'
    assert evidence.failures == (route.Failure(route.ORIGINS[endpoint], endpoint, V, START, cause),)
    assert evidence.confirmed(world)
    assert not world.measures and not world.syncs
    calls = list(world.urls)
    world.responses[url] = original
    assert world.open().daily(START) == 'source-outage'
    assert world.watch(2) == [] and world.urls == calls
    assert next_day(world) == 'published'
    journal = world.open().journal
    claim = journal.read('candidate', (route.NATIVE, V))
    assert claim.look == START and claim.attempt_look == world.time and claim.spent
    assert journal.read('daily', KEY) == saved
    publication, = journal.values('publication')
    assert publication.look == world.time == publication.receipt.published_at
    assert publication.deadline == world.time + route.HOUR
    assert len(world.measures) == 4 and all(t.look == world.time for t in world.measures)
    assert sum(name == LATEST for name, _ in world.urls) == 2


@pytest.mark.parametrize('fault', [404, 410, 403, 301, b'{', {}, fail_with(OSError()),
                                   fail_with(ssl.SSLCertVerificationError())])
def test_generic_unreachable_and_bad_metadata_never_defer(world, fault):
    original = world.responses[TAG]
    world.responses[TAG] = fault
    assert world.open().daily(START) == 'unreachable'
    world.responses[TAG] = original
    assert next_day(world) == 'expired'
    assert not world.measures and not world.syncs


@pytest.mark.parametrize('bad', ['signature', 'issuer', 'wrapper', 'draft', 'attestation', 'withdrawal', 'size'])
def test_a_real_outage_cannot_mask_a_second_disqualifying_outcome(world, bad):
    world.responses[TAG] = 503
    if bad == 'signature':
        world.signature_ok = False
    elif bad == 'issuer':
        world.responses[NPM]['maintainers'] = []
    elif bad == 'wrapper':
        world.responses[EXACT]['optionalDependencies'][route.PACKAGE] = OLD
    elif bad == 'size':
        world.responses[NPM]['dist']['unpackedSize'] = len(BYTES) * 5
    else:
        world.setup()
        world.responses[NPM] = 503
        if bad == 'draft':
            world.responses[TAG]['draft'] = True
        elif bad == 'attestation':
            world.attestation = 'absent'
        else:
            world.responses[TAG] = 404
    assert world.open().daily(START) in ('unreachable', 'unproved', 'mismatch')
    world.signature_ok, world.attestation = True, 'verified'
    world.setup()
    assert next_day(world) == 'expired'
    assert not world.measures and not world.syncs


def test_an_established_platform_pair_cannot_defer_on_wrapper_only_outage(world):
    original = world.responses[EXACT]
    world.responses[EXACT] = 502
    assert world.open().daily(START) == 'unreachable'
    world.responses[EXACT] = original
    assert next_day(world) == 'expired'
    assert not world.measures


@pytest.mark.parametrize('field', ['missing', 'origin', 'look', 'cause', 'version'])
def test_the_source_ledger_must_affirm_the_exact_outage(world, field):
    original = world.responses[TAG]
    world.responses[TAG] = 503
    assert world.open().daily(START) == 'source-outage'
    fact = world.outage(START, 'github')
    altered = dict(origin='registry.npmjs.org', look=START - route.DAY, cause=410, version=OLD)
    wrong = None if field == 'missing' else replace(fact, **{field: altered[field]})
    world.open().journal.save('outage', (START, 'github'), wrong)
    world.responses[TAG] = original
    assert next_day(world) == 'expired'
    assert not world.measures


@pytest.mark.parametrize('cut', ['before-final', 'after-final', 'second-latest', 'second-source'])
def test_only_the_final_outage_transition_grants_one_new_daily_attempt(world, cut, monkeypatch):
    save = Journal.save

    def interrupt(journal, table, key, value):
        closing = table == 'daily' and key == KEY and value[1] == 'source-outage'
        if closing and cut == 'before-final':
            raise SystemExit()
        save(journal, table, key, value)
        if closing and cut == 'after-final':
            raise SystemExit()

    original = world.responses[TAG]
    world.responses[TAG] = 503
    monkeypatch.setattr(Journal, 'save', interrupt)
    if cut in ('before-final', 'after-final'):
        with pytest.raises(SystemExit):
            world.open().daily(START)
        world.responses[TAG] = original
        assert next_day(world) == ('published' if cut == 'after-final' else 'expired')
    else:
        assert world.open().daily(START) == 'source-outage'
        world.responses[TAG] = original
        url = LATEST if cut == 'second-latest' else NPM
        before = world.responses[url]
        world.responses[url] = fail_with(SystemExit())
        with pytest.raises(SystemExit):
            next_day(world)
        world.responses[url] = before
        assert world.open().daily(world.time) == 'interrupted'
        assert next_day(world) == 'expired'
    assert len(world.measures) == (4 if cut == 'after-final' else 0)


@pytest.mark.parametrize('mutate', ['release', 'integrity', 'unpacked', 'host-size'])
def test_changed_partial_identity_on_a_new_look_is_an_alarm(world, mutate):
    missing = NPM if mutate in ('release', 'host-size') else TAG
    original = world.responses[missing]
    world.responses[missing] = 502
    assert world.open().daily(START) == 'source-outage'
    world.responses[missing] = original
    if mutate == 'release':
        world.responses[TAG]['id'] += 1
    elif mutate == 'host-size':
        world.responses[TAG]['assets'][0]['size'] += 1
    elif mutate == 'integrity':
        world.responses[NPM]['dist']['integrity'] = 'sha512-' + base64.b64encode(bytes(64)).decode()
    else:
        world.responses[NPM]['dist']['unpackedSize'] += 1
    assert next_day(world) == 'changed'
    assert sorted(world.messages.values()) == [('office', 'changed'), ('reviewer', 'changed')]
    assert not world.measures


@pytest.mark.parametrize('current, result', [
    ((b'second', b'third', b'first'), 'published'),
    ((b'first',), 'changed'),
    ((b'first', b'third'), 'changed'),
    ((b'first', b'first', b'third'), 'changed'),
])
def test_resuming_a_partial_proof_requires_every_verified_signature(world, current, result):
    seen, update = registry_signatures(world, b'first', b'second')
    original = world.responses[TAG]
    world.responses[TAG] = 503
    assert world.open().daily(START) == 'source-outage'
    saved = world.open().journal.read('daily', KEY)
    assert saved[2].confirmed(world) and seen == [b'first', b'second']
    world.responses[TAG] = original
    update(*current)
    assert next_day(world) == result
    assert seen[2:2 + len(current)] == list(current)
    assert world.open().journal.read('daily', KEY) == saved
    if result == 'changed':
        assert not world.measures
        assert sorted(world.messages.values()) == [('office', 'changed'), ('reviewer', 'changed')]


@pytest.mark.parametrize('missing', [1, (), ('bad',), (None,)])
def test_unproved_original_signatures_cannot_authorize_a_deferred_attempt(world, missing):
    original = world.responses[TAG]
    world.responses[TAG] = 503
    assert world.open().daily(START) == 'source-outage'
    journal = world.open().journal
    look, result, proof = journal.read('daily', KEY)
    damaged = replace(proof, native=replace(proof.native, signatures=missing))
    assert not damaged.confirmed(world)
    journal.save('daily', KEY, (look, result, damaged))
    world.responses[TAG] = original
    assert next_day(world) == 'expired' and not world.measures


def test_repeated_outages_keep_every_target_and_the_earlier_partial_proof(world):
    tag, native = world.responses[TAG], world.responses[NPM]
    world.responses[TAG] = 503
    assert world.open().daily(START) == 'source-outage'
    world.responses[NPM] = 429
    assert next_day(world) == 'source-outage'
    rows = sorted(world.open().journal.values('daily'), key=lambda row: row[0])
    first, second = [row[2] for row in rows]
    assert first.native == second.native and first.native is not None
    assert first.first_seen == second.first_seen == START
    assert [item.missed_target for item in (first, second)] == [START + route.HOUR, world.time + route.HOUR]
    assert [fact.cause for fact in second.failures] == [429, 503]
    world.responses[TAG], world.responses[NPM] = tag, native
    assert next_day(world) == 'published'
    assert world.open().missed_targets() == [first, second]
    assert len(world.measures) == 4 and all(t.look == START + 2 * route.DAY for t in world.measures)


def test_a_skipped_day_or_superseding_release_closes_the_old_version(world):
    original = world.responses[TAG]
    world.responses[TAG] = 503
    assert world.open().daily(START) == 'source-outage'
    world.responses[TAG] = original
    latest = world.responses[LATEST]
    world.responses[LATEST] = dict(latest, version='1.99.0', optionalDependencies={route.PACKAGE: '1.99.0'})
    assert next_day(world) == 'unreachable'
    world.responses[LATEST] = latest
    assert next_day(world) == 'older'
    assert not world.measures


def test_no_open_ended_recovery_after_a_missed_look(world):
    original = world.responses[TAG]
    world.responses[TAG] = 503
    assert world.open().daily(START) == 'source-outage'
    world.responses[TAG] = original
    assert next_day(world, 2) == 'expired'
    assert not world.measures

@pytest.mark.parametrize('gate', ['size', 'sticky', 'pending', 'rollback'])
def test_next_look_rechecks_current_default_and_outstanding_duties(world, gate):
    native = world.responses[NPM]
    world.responses[NPM] = 503
    assert world.open().daily(START) == 'source-outage'
    world.responses[NPM] = native
    if gate == 'size':
        # Today's verified default is much smaller than the one at first sight.
        root = world.programs / 'changed'
        root.mkdir(mode=0o700)
        entry = root / 'opencode'
        entry.write_bytes(b'p' * 100)
        entry.chmod(0o500)
        root.chmod(0o500)
        pin = replace(world.prior.pin, executable=digest(entry.read_bytes()),
                      bundle=route.program_bundle.bundle_digest(root, Path('opencode')))
        root.rename(world.programs / pin.directory)
        world.active = route.Selection(pin, 'replacement')
    elif gate == 'sticky':
        world.attestation = 'absent'
    elif gate == 'pending':
        intent = route.Publication('other', world.prior, world.prior.pin, START, START + route.HOUR, START)
        world.open().journal.save('publication', 'other', intent)
    else:
        world.open().journal.save('action', 'other', route.Action('changed', (), 'pending'))
    result = next_day(world)
    assert result == {'size': 'unproved', 'sticky': 'changed', 'pending': 'pending', 'rollback': 'pending'}[gate]
    assert not world.measures and not world.syncs


def test_a_later_mixed_outage_closes_a_previously_valid_deferral(world):
    original = world.responses[TAG]
    world.responses[TAG] = 503
    assert world.open().daily(START) == 'source-outage'
    world.signature_ok = False
    assert next_day(world) == 'unreachable'
    world.responses[TAG], world.signature_ok = original, True
    assert next_day(world) == 'expired'
    assert len(world.open().missed_targets()) == 1 and not world.measures


def test_a_late_second_day_cannot_borrow_time_from_another_look(world):
    original = world.responses[NPM]
    world.responses[NPM] = 503
    assert world.open().daily(START) == 'source-outage'
    world.responses[NPM] = original
    look = START + route.DAY
    world.time = look + timedelta(minutes=10)
    assert world.open().daily(look) == 'expired'
    assert world.open().daily(world.time) == 'expired'
    assert next_day(world) == 'expired'
    assert not world.measures and not world.syncs


@pytest.mark.parametrize('hour', [16, 25])
def test_latest_deprecation_alarms_even_after_the_watch_and_restores_only_inside_it(world, hour):
    assert world.open().daily(START) == 'published'
    world.time += hour * route.HOUR
    world.responses[LATEST]['deprecated'] = 'withdrawn'
    before = len(world.urls)
    for _ in range(2):
        assert world.open().daily(world.time) == 'withdrawn'
    assert [url for url, _ in world.urls[before:]] == [LATEST]
    assert world.events.count('rollback') == int(hour < 24)
    assert (world.current().pin == world.prior.pin) == (hour < 24)
    assert sorted(world.messages.values()) == [('office', 'withdrawn'), ('reviewer', 'withdrawn')]
    assert world.events.count('office') == world.events.count('reviewer') == 1


@pytest.mark.parametrize('baseline', [True, False])
def test_deprecation_uses_active_or_previously_verified_identity_before_sighting(world, baseline):
    journal = world.open().journal
    v = OLD if baseline else V
    if not baseline:
        receipt = route.Candidate(START - route.DAY, replace(world.prior.pin.source, version=V))
        journal.save('candidate', (route.NATIVE, V), receipt)
    world.responses[LATEST].update(version=v, deprecated='withdrawn', optionalDependencies={route.PACKAGE: v})
    assert world.open().daily(START) == 'withdrawn'
    assert next_day(world) == 'withdrawn'
    assert journal.read('latest', route.NATIVE) is None
    assert [url for url, _ in world.urls] == [LATEST, LATEST]
    assert sorted(world.messages.values()) == [('office', 'withdrawn'), ('reviewer', 'withdrawn')]
    assert world.events.count('office') == world.events.count('reviewer') == 1
    assert 'rollback' not in world.events and not world.measures


@pytest.mark.parametrize('document', [dict(deprecated='withdrawn'), dict(deprecated=''), dict(deprecated=True),
                                      dict(name='other'), dict(name='other', deprecated='withdrawn')])
def test_rejected_latest_preserves_one_sighting_without_raising_the_high_water(world, document):
    journal = world.open().journal
    journal.save('latest', route.NATIVE, OLD)
    valid = world.responses[LATEST]
    high = '1.99.0'
    world.responses[LATEST] = dict(valid, version=high, optionalDependencies={route.PACKAGE: high}, **document)
    assert world.open().daily(START) == 'unproved'
    assert next_day(world) == 'unproved'
    assert journal.read('latest', route.NATIVE) == OLD
    assert journal.read('candidate', (route.NATIVE, high)) == route.Candidate(START)
    assert not world.messages and not world.measures
    world.responses[LATEST] = valid
    assert next_day(world) == 'published'
    assert journal.read('latest', route.NATIVE) == V and not world.messages


@pytest.mark.parametrize('reason', ['wrong-name', 'empty', 'different-version', 'outage'])
def test_only_a_named_deprecation_and_exact_prior_identity_prove_withdrawal(world, reason):
    journal = world.open().journal
    source = world.prior.pin.source
    if reason == 'outage':
        world.responses[TAG] = 503
        assert world.open().daily(START) == 'source-outage'
        world.time += route.DAY
    else:
        identity = source if reason == 'different-version' else replace(source, version=V)
        journal.save('candidate', (route.NATIVE, V), route.Candidate(START - route.DAY, identity))
    original = journal.read('candidate', (route.NATIVE, V))
    high = journal.read('latest', route.NATIVE)
    world.responses[LATEST].update(name='other' if reason == 'wrong-name' else 'opencode-ai',
                                   deprecated='' if reason == 'empty' else 'withdrawn')
    assert world.open().daily(world.time) == 'unproved'
    assert journal.read('candidate', (route.NATIVE, V)) == original
    assert journal.read('latest', route.NATIVE) == high
    assert not world.messages and not world.measures
