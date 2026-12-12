"""Publisher transport fixtures exercise the real signature, checksum and staging path."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
from tempfile import mkdtemp
from time import tzset
import threading
from types import SimpleNamespace

import pytest

from quarterdeck import cli, release_discovery
from quarterdeck.harness import claude_release as releases
from quarterdeck.ship import ProgramPin, ShipError, _from_text
from quarterdeck.watch import Facts


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

VERSION = '9.8.7'
PLATFORM = 'linux-x64'
ARTIFACT = b'synthetic Claude release executable\n'
BASE = releases.RELEASES
LATEST = f'{BASE}/latest'
MANIFEST = f'{BASE}/{VERSION}/manifest.json'
BINARY = f'{BASE}/{VERSION}/{PLATFORM}/claude'


def test_publisher_trust_constants():
    # C11: Changes to any of these constants go to Security before landing.
    assert releases.ORIGIN == 'https://downloads.claude.ai'
    assert releases.KEY_URL == 'https://downloads.claude.ai/keys/claude-code.asc'
    assert releases.FINGERPRINT == '31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE'
    assert releases.PLATFORMS == ('linux-x64', 'linux-arm64')


@pytest.fixture(scope='module')
def signer(tmp_path_factory):
    # Short, run-owned GnuPG paths also work where agent sockets have a short path limit.
    home = Path(mkdtemp(prefix='g-', dir=tmp_path_factory.getbasetemp()))
    env = releases._env(home)

    def gpg(*args, data=None):
        return subprocess.run([releases._tool('gpg'), '--no-options', '--homedir', str(home), '--batch',
                               '--no-tty', '--pinentry-mode', 'loopback', *args], input=data, env=env,
                              check=True, capture_output=True).stdout

    try:
        identities = {}
        for name in ('release-author', 'separate-author', 'unrelated-author'):
            user_id = name.replace('-', ' ').title()
            gpg('--passphrase', '', '--quick-generate-key', user_id, 'ed25519', 'sign', '0')
            identity = gpg('--with-colons', '--fingerprint', user_id).decode()
            fingerprint = next(line.split(':')[9] for line in identity.splitlines() if line.startswith('fpr:'))
            key = gpg('--armor', '--export', fingerprint)
            identities[name] = (fingerprint, key)

        def sign(who, raw):
            return gpg('--local-user', identities[who][0], '--armor', '--detach-sign', data=raw)

        def export(*names):
            return gpg('--armor', '--export', *(identities[name][0] for name in names))

        yield identities, sign, export
    finally:
        subprocess.run([releases._tool('gpgconf'), '--homedir', str(home), '--kill', 'gpg-agent'],
                       env=env, check=True, capture_output=True)


@contextmanager
def reply_pipe(data):
    reader, writer = os.pipe2(os.O_NONBLOCK)
    with os.fdopen(reader, 'rb') as stream:
        try:
            assert os.write(writer, data) == len(data)
        finally:
            os.close(writer)
        yield stream


class Network:
    def __init__(self, sign):
        self.sign = sign
        self.calls = []
        self.replies = {}
        self.set(LATEST, VERSION.encode(), ETag='"latest"', **{'Last-Modified': 'Tue, 24 Nov 2026 12:00:00 GMT'})
        self.set(BINARY, ARTIFACT, **{'Content-Length': str(len(ARTIFACT))})
        self.manifest()

    def set(self, url, body=b'', *, status=200, exit_code=0, **headers):
        self.replies[url] = (status, body, exit_code, headers)

    def manifest(self, *, version=VERSION, platform=PLATFORM, artifact=ARTIFACT, who='release-author'):
        raw = json.dumps({'version': version, 'platforms': {platform: {
            'binary': 'claude', 'size': len(artifact), 'checksum': sha256(artifact).hexdigest(),
        }}}).encode()
        self.set(MANIFEST, raw)
        self.set(f'{MANIFEST}.sig', self.sign(who, raw))
        return raw

    @contextmanager
    def curl(self, stage, url, request_headers, limit, seconds):
        self.calls.append((url, request_headers, limit))
        status, body, exit_code, headers = self.replies[url]
        wire = [f'HTTP/1.1 {status} Fixture', *(f'{name}: {value}' for name, value in headers.items()), '', '']
        with reply_pipe('\r\n'.join(wire).encode()) as reply, reply_pipe(body) as stdout:
            yield SimpleNamespace(stdout=stdout, wait=lambda *, timeout: exit_code), reply.fileno()


@pytest.fixture
def local_zone(monkeypatch):
    try:
        with monkeypatch.context() as zone:
            def use(name):
                zone.setenv('TZ', name)
                tzset()
            use('XST7')  # synthetic UTC-07, independent of the host's zone data
            yield use
    finally:
        tzset()


@pytest.fixture
def world(tmp_path, monkeypatch, signer, local_zone):
    keys, sign, _ = signer
    fingerprint, key = keys['release-author']
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    program_pin = ProgramPin('claude', runtime / 'programs' / 'claude-9.8.6', '1' * 64)
    clock = SimpleNamespace(now=datetime(2026, 12, 1, 16, tzinfo=UTC))

    def advance(days=1):
        clock.now += timedelta(days=days)

    net = Network(sign)
    net.set(releases.KEY_URL, key)
    monkeypatch.setattr(releases, 'FINGERPRINT', fingerprint)
    monkeypatch.setattr(releases, '_curl', net.curl)
    monkeypatch.setattr(releases, '_platform', lambda: PLATFORM)
    monkeypatch.setattr(releases, '_clock', lambda: clock.now)
    folder = runtime / 'program-releases' / 'claude'
    ship = SimpleNamespace(runtime=runtime, release_sources=('claude',), program_pins={'claude': program_pin})
    poll = lambda: releases.poll(runtime, program_pin)
    assert poll() == clock.now + releases.DAY
    assert not net.calls
    advance()
    return SimpleNamespace(runtime=runtime, pin=program_pin, programs=runtime / 'programs', keys=keys,
                           folder=folder, ship=ship, clock=clock, advance=advance, net=net,
                           poll=poll, tomorrow=lambda: clock.now.replace(hour=16, minute=0, second=0) + releases.DAY,
                           state=lambda: releases._read_state(folder))


@pytest.fixture
def status_views(world, monkeypatch, capsys):
    folder = world.runtime.parent
    declaration = folder / 'ship.toml'
    base = f"""[ship]
name = "synthetic"
release_sources = ["claude"]
[programs.claude]
path = "runtime/programs/{world.pin.path.name}"
sha256 = "{world.pin.sha256}"
"""
    monkeypatch.delenv('QD_TMUX_SOCKET', raising=False)

    def check(*, hold=None, notice=None, tended=False, waiting=None, off=False, pin=None,
              compact_wait='1 update waits for its test'):
        words = base.replace(world.pin.path.name, f'claude-{pin}') if pin else base
        if off:
            words = words.replace('release_sources = ["claude"]', 'release_sources = []')
        declaration.write_text(words.replace('[ship]\n', '[ship]\ntended_by = "synthetic-tender"\n') if tended else words)
        argv = ['--ship', str(folder), 'status']
        for options in ([], ['--line']):
            assert cli.main([*argv, *options]) == 0
            output = capsys.readouterr().out
            if hold:
                if options and hold not in output:
                    assert output.count('1 update check held') == 1
                else:
                    assert output.count(hold) == 1
            elif notice:
                assert output.count(notice) == 1
            elif not waiting:
                assert all(word not in output for word in ('release look', 'update check', 'release notice',
                                                           'publisher rollback'))
            if waiting and (not options or waiting in output):
                assert output.count(waiting) == 1
            elif waiting:
                assert output.count(compact_wait) == 1
            assert cli.main(['--json', *argv, *options]) == 0
            data = json.loads(capsys.readouterr().out)
            facts = data if options else data['facts']
            assert facts['release_failures'] == ([hold] if hold else [])
            assert facts['release_notices'] == ([notice] if notice else [])
            if waiting is not None:
                assert facts['release_waits'] == [waiting]
    return check


def test_stages_verified_content_and_records_each_request(world):
    assert world.poll() == world.tomorrow()
    state = world.state()
    candidate = state.candidate()
    assert state.result == 'staged' and state.failures == 0, state
    assert candidate.sha256 == sha256(ARTIFACT).hexdigest()
    assert candidate.manifest_sha256 == sha256(world.net.replies[MANIFEST][1]).hexdigest()
    assert state.pending == candidate.receipt()
    assert state.pending['origin'] == BINARY
    assert state.pending['signing_fingerprint'] == world.keys['release-author'][0]
    executable = world.runtime.parent / state.pending['path']
    assert executable.read_bytes() == ARTIFACT
    assert stat.S_IMODE(executable.stat().st_mode) == 0o500
    assert stat.S_IMODE(executable.parent.stat().st_mode) == 0o500
    assert stat.S_IMODE(world.programs.stat().st_mode) == 0o700
    assert set(world.programs.iterdir()) == {executable.parent}
    assert not world.pin.path.exists()
    receipts = [json.loads(line) for line in (world.folder / 'requests.jsonl').read_text().splitlines()]
    assert [row['origin'] for row in receipts] == [LATEST, MANIFEST, f'{MANIFEST}.sig', releases.KEY_URL, BINARY]
    for row in receipts:
        status, body, _, _ = world.net.replies[row['origin']]
        assert (row['status'], row['bytes'], row['sha256']) == (status, len(body), sha256(body).hexdigest())


@pytest.mark.parametrize('overflow', [False, True])
def test_cumulative_header_limit_stops_curl_during_receipt(tmp_path, monkeypatch, overflow):
    curl = tmp_path / 'curl'
    curl.write_text(f'''#!{sys.executable}
import signal
import sys

args = sys.argv[1:]
interim = b'HTTP/1.1 103 Early Hints\\r\\nX-Interim: ' + b'i' * 32768 + b'\\r\\n\\r\\n'
final = b'HTTP/1.1 200 OK\\r\\nETag: "final"\\r\\nX-Final: '
end = b'\\r\\n\\r\\n'
pad = {releases.METADATA_BYTES} + {int(overflow)} - len(interim) - len(final) - len(end)
with open(args[args.index('--dump-header') + 1], 'wb') as headers:
    headers.write(interim)
    headers.flush()
    headers.write(final + b'f' * pad + end)
    headers.flush()
    if {overflow!r}:
        signal.pause()
sys.stdout.buffer.write(b'body')
''')
    curl.chmod(0o700)
    monkeypatch.setattr(releases, '_tool', lambda name: str(curl))
    stage = tmp_path / 'stage'
    stage.mkdir()
    popen = subprocess.Popen
    children = []

    def capture(*args, **kwargs):
        process = popen(*args, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(releases.subprocess, 'Popen', capture)
    target = BytesIO()
    with releases._directory(stage) as scratch:
        fetch = releases.Fetch(tmp_path, scratch)
        if overflow:
            with pytest.raises(releases.Held, match=releases.Reason.BOUNDS):
                fetch.get(LATEST, target, 64)
        else:
            response = fetch.get(LATEST, target, 64)
            assert response.status == 200 and response.headers['ETag'] == '"final"'
    child, = children
    assert child.returncode == (-signal.SIGKILL if overflow else 0)
    assert not list(stage.iterdir())
    receipt, = (tmp_path / 'requests.jsonl').read_text().splitlines()
    body = b'' if overflow else b'body'
    assert target.getvalue() == body
    row = json.loads(receipt)
    assert (row['origin'], row['bytes'], row['sha256']) == (LATEST, len(body), sha256(body).hexdigest())
    assert (row['status'], row['transport_exit']) == ((None, None) if overflow else (200, 0))


def test_restarted_poll_respects_interval_and_304_uses_validators(world):
    world.poll()
    world.net.calls.clear()
    world.clock.now += timedelta(hours=2)
    assert world.poll() == world.tomorrow()
    assert not world.net.calls
    world.clock.now = world.tomorrow()
    world.net.set(LATEST, status=304)
    assert world.poll() == world.tomorrow()
    assert world.net.calls == [(LATEST, {'If-None-Match': '"latest"',
                                         'If-Modified-Since': 'Tue, 24 Nov 2026 12:00:00 GMT'}, 256)]
    assert world.state().result == 'unchanged'
    assert world.state().pending['sha256'] == sha256(ARTIFACT).hexdigest()


def test_utc_cutoff_midnight_and_daylight_change(world):
    state_path = world.folder / 'state.json'
    state = json.loads(state_path.read_text())
    state_path.write_text(json.dumps(state | {'used_date': '2026-10-30'}))
    times = [(31, 15, 59, 59, 0), (31, 16, 0, 0, 1), (1, 0, 0, 0, 1),
             (1, 15, 59, 59, 1), (1, 16, 0, 0, 2)]
    for day, hour, minute, second, attempts in times:
        utc = datetime(2026, 10 if day == 31 else 11, day, hour, minute, second, tzinfo=UTC)
        local = utc.astimezone(timezone(timedelta(hours=-6 if day == 31 or hour == 0 else -7)))
        if hour == 16:
            assert local.hour == (10 if day == 31 else 9)
        world.clock.now = local.astimezone(UTC)
        world.net.set(LATEST, b'9.8.6')
        world.poll()
        assert len(world.net.calls) == attempts


def test_late_start_skips_old_dates_and_clock_rollback_keeps_the_latest_used_date(world, status_views):
    world.net.set(LATEST, b'9.8.6')
    world.clock.now = datetime(2026, 12, 7, 20, tzinfo=UTC)
    assert world.poll() == datetime(2026, 12, 8, 16, tzinfo=UTC)
    assert world.state().used_date == '2026-12-07'
    world.clock.now = datetime(2026, 12, 5, 18, tzinfo=UTC)
    assert world.poll() == datetime(2026, 12, 8, 16, tzinfo=UTC)
    assert world.state().used_date == '2026-12-07'
    status_views(hold='claude release look held (the clock is before the saved date) · next look from 12-08 09:00')
    world.clock.now = datetime(2026, 12, 7, 21, tzinfo=UTC)
    world.poll()
    assert len(world.net.calls) == 1
    status_views()
    world.clock.now = datetime(2026, 12, 8, 16, tzinfo=UTC)
    world.poll()
    assert len(world.net.calls) == 2


@pytest.mark.parametrize('old', [None, b'{"used_date":', b'{"used_date":"unknown"}', 'hourly'])
def test_missing_corrupt_or_legacy_date_consumes_today_without_a_lookup(world, old):
    state_path = world.folder / 'state.json'
    if old is None:
        state_path.unlink()
    elif old == 'hourly':
        candidate = releases.Candidate(VERSION, PLATFORM, '2' * 64, len(ARTIFACT), '3' * 64)
        state_path.write_text(json.dumps({'boot': 'old', 'due_wall': 123, 'due_monotonic': 456,
                                          'result': 'unchanged', 'version': VERSION, 'etag': '"old"',
                                          'pending': candidate.receipt()}))
    else:
        state_path.write_bytes(old)
    world.clock.now -= timedelta(hours=2)
    expected = datetime(2026, 12, 3, 16, tzinfo=UTC)
    assert world.poll() == expected
    assert world.state().used_date == '2026-12-02'
    assert world.state().result == 'deferred'
    if old == 'hourly':
        assert world.state().version == VERSION and world.state().etag == '"old"'
        assert world.state().candidate() == candidate
    world.clock.now += timedelta(hours=4)
    assert world.poll() == expected
    assert not world.net.calls
    world.clock.now = expected
    world.net.set(LATEST, b'9.8.6')
    world.poll()
    assert world.state().used_date == '2026-12-03'
    assert len(world.net.calls) == 1


@pytest.mark.parametrize('after_claim', [False, True])
def test_process_death_on_either_side_of_the_durable_claim(world, monkeypatch, after_claim):
    original = releases._write_state

    def interrupt(folder, state):
        assert state.result == 'attempting'
        if after_claim:
            original(folder, state)
        os._exit(77)

    def stop_if_discovering(*args):
        os._exit(79)

    with monkeypatch.context() as child:
        child.setattr(releases, '_write_state', interrupt)
        child.setattr(releases, '_discover', stop_if_discovering)
        pid = os.fork()
        if pid == 0:
            try:
                world.poll()
            finally:
                os._exit(78)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 77
    assert world.state().used_date == ('2026-12-02' if after_claim else '2026-12-01')
    world.net.set(LATEST, b'9.8.6')
    world.poll()
    if after_claim:
        assert world.state().error == releases.Reason.INTERRUPTED
        assert not world.net.calls
    else:
        assert world.state().result == 'at-active'
        assert len(world.net.calls) == 1


def test_poll_lock_and_saved_day_hold_other_processes(world, monkeypatch):
    entered, report_entry = os.pipe()
    finish, allow_finish = os.pipe()

    def discover(folder, programs, pin, state):
        os.write(report_entry, b'x')
        assert os.read(finish, 1) == b''
        return replace(state, result='unchanged')

    with monkeypatch.context() as child:
        child.setattr(releases, '_discover', discover)
        pid = os.fork()
        if pid == 0:
            os.close(allow_finish)
            try:
                world.poll()
            except BaseException:
                os._exit(78)
            os._exit(0)
        os.close(finish)
        os.close(report_entry)
    try:
        assert select.select([entered], [], [], 10)[0] == [entered]
        assert os.read(entered, 1) == b'x'
        assert world.state().result == 'attempting'
        assert world.poll() == world.clock.now + releases.RETRY
        assert not world.net.calls
    finally:
        os.close(entered)
        os.close(allow_finish)
        exitcode = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    assert exitcode == 0
    assert world.poll() == world.tomorrow()
    assert world.state().result == 'unchanged'
    assert not world.net.calls


def test_claim_failure_or_date_change_before_discovery_does_not_reach_source(world, monkeypatch):
    def no_space(*args):
        raise OSError('synthetic write failure')

    with monkeypatch.context() as failure:
        failure.setattr(releases, '_write_state', no_space)
        with pytest.raises(OSError, match='synthetic write failure'):
            world.poll()
    assert world.state().used_date == '2026-12-01'
    assert not world.net.calls
    now = world.clock.now
    snapshots = iter([now, now + releases.DAY])
    releases.poll(world.runtime, world.pin, clock=lambda: next(snapshots))
    assert (world.state().used_date, world.state().error) == ('2026-12-02', releases.Reason.INTERRUPTED)
    assert not world.net.calls
    world.poll()
    assert not world.net.calls


def test_missed_dates_show_one_alert_and_clear_after_the_next_look(world, status_views):
    world.net.set(LATEST, b'9.8.6')
    world.poll()
    world.clock.now = datetime(2026, 12, 4, 23, 59, 59, tzinfo=UTC)
    assert not releases.status(world.ship)[0]
    world.clock.now += timedelta(seconds=1)
    (alert,), notices = releases.status(world.ship)
    assert not notices and alert == (
        'claude release look held (no look recorded for two days) · next look from 12-05 09:00'
    )
    status_views(hold=alert)
    assert releases.status(world.ship) == ([alert], [])
    assert len(world.net.calls) == 1
    world.ship.release_sources = ()
    assert releases.status(world.ship) == ([], [])
    world.ship.release_sources = ('claude',)
    world.clock.now += timedelta(hours=20)
    world.poll()
    assert not releases.status(world.ship)[0]
    status_views()
    assert len(world.net.calls) == 2


def test_no_state_activation_unchanged_and_a_tended_hold_in_status(world, status_views):
    (world.folder / 'state.json').unlink()
    (world.folder / 'poll.lock').unlink()
    status_views()
    assert not (world.folder / 'poll.lock').exists()
    world.poll()
    assert world.state().result == 'deferred'
    status_views()
    world.advance()
    world.poll()
    status_views()
    world.advance()
    world.net.set(LATEST, status=304)
    world.poll()
    assert world.state().result == 'unchanged'
    status_views()
    status_views(hold='claude release look held (this ship is tended)', tended=True)
    status_views()


@pytest.mark.parametrize('bad_path', ['folder', 'lock'])
def test_unreadable_release_state_or_lock_shows_one_hold_until_fixed(world, status_views, bad_path):
    target = world.folder if bad_path == 'folder' else world.folder / 'poll.lock'
    before = target.stat().st_mode & 0o777
    target.chmod(before | 0o020)
    try:
        expected = ('claude release look held (its saved state could not be read)' if bad_path == 'folder'
                    else 'claude release look held (its lock file could not be read) · next look from 12-02 09:00')
        status_views(hold=expected)
    finally:
        target.chmod(before)
    status_views()
    assert not world.net.calls


def test_duplicate_manifest_reuses_inode_and_changed_digest_has_its_own_path(world):
    world.poll()
    first = world.runtime.parent / world.state().pending['path']
    inode = first.stat().st_ino
    world.advance()
    world.net.calls.clear()
    world.poll()
    assert world.state().result == 'duplicate'
    assert not any(url == BINARY for url, _, _ in world.net.calls)
    assert first.stat().st_ino == inode

    changed = b'different publisher-signed bytes at the same version\n'
    world.net.manifest(artifact=changed)
    world.net.set(BINARY, changed)
    world.advance()
    world.poll()
    second = world.runtime.parent / world.state().pending['path']
    assert world.state().result == 'staged'
    assert first != second and first.stat().st_ino == inode
    assert second.read_bytes() == changed


@pytest.mark.parametrize(('latest', 'result', 'note'), [
    ('9.8.5', 'publisher-rollback', 'claude publisher rollback: latest 9.8.5, active 9.8.6'),
    ('9.8.6', 'at-active', None),
])
def test_older_or_equal_release_in_status(world, latest, result, note, status_views):
    state_path = world.folder / 'state.json'

    def check_status(expected):
        before = state_path.read_bytes(), state_path.stat().st_ino, state_path.stat().st_mtime_ns
        status_views(notice=expected)
        assert (state_path.read_bytes(), state_path.stat().st_ino, state_path.stat().st_mtime_ns) == before

    world.net.set(LATEST, latest.encode() + b'\n', ETag='"current"')
    assert world.poll() == world.tomorrow()
    state = world.state()
    assert (state.result, state.error, state.failures, state.pending) == (result, None, 0, None)
    check_status(note)
    assert world.poll() == world.tomorrow()
    check_status(note)

    # Previous releases stored this outcome under one result name for both cases.
    old_state = json.loads(state_path.read_bytes()) | {'result': 'at-or-below-active'}
    state_path.write_text(json.dumps(old_state))
    check_status(note)
    world.advance()
    world.net.set(LATEST, status=304)
    assert world.poll() == world.tomorrow()
    assert world.net.calls == [(LATEST, {}, 256), (LATEST, {'If-None-Match': '"current"'}, 256)]
    state = world.state()
    assert (state.result, state.error, state.failures, state.pending) == (result, None, 0, None)
    check_status(note)
    assert not list(world.programs.iterdir())

    if note:
        world.advance()
        world.net.set(LATEST, status=503)
        world.poll()
        assert world.state().version == latest
        (hold,), notices = releases.status(world.ship)
        assert not notices and 'held' in hold and 'publisher rollback' not in hold
        world.advance()
        world.net.set(LATEST, b'9.8.6\n')
        world.poll()
        check_status(None)


def test_gpg_preserves_spaces_in_colon_rows(world):
    home = world.runtime / 'key-reading'
    home.mkdir(mode=0o700)
    key = home / 'key.asc'
    key.write_bytes(world.keys['release-author'][1])
    with releases._directory(home) as directory:
        rows = releases._gpg(directory.path, directory.fd, '--with-colons', '--show-keys',
                             str(directory.path / key.name))
    uid, = (row.split(':') for row in rows if row.startswith('uid:'))
    assert uid[9] == 'Release Author'


@pytest.mark.parametrize('first', ['separate-author', 'release-author'])
def test_publisher_keyring_requires_one_primary(world, signer, first):
    _, _, export = signer
    world.net.set(releases.KEY_URL, export(first, 'unrelated-author'))
    world.poll()
    state = world.state()
    assert (state.result, state.error, state.pending) == ('held', releases.Reason.SIGNER, None)
    assert [url for url, _, _ in world.net.calls] == [LATEST, MANIFEST, f'{MANIFEST}.sig', releases.KEY_URL]
    assert not list(world.programs.iterdir())


@pytest.mark.parametrize(('defect', 'reason'), [
    ('different-key', releases.Reason.SIGNER),
    ('different-signer', releases.Reason.SIGNER),
    ('bad-signature', releases.Reason.SIGNER),
    ('absent-signature', releases.Reason.SIGNER),
    ('absent-manifest', releases.Reason.MANIFEST),
    ('bad-manifest', releases.Reason.MANIFEST),
    ('wrong-version', releases.Reason.MANIFEST),
    ('wrong-platform', releases.Reason.MANIFEST),
    ('bad-version-pointer', releases.Reason.MANIFEST),
    ('bad-hash', releases.Reason.DIGEST),
    ('short-binary', releases.Reason.DIGEST),
    ('long-binary', releases.Reason.BOUNDS),
])
def test_invalid_release_never_publishes(world, signer, defect, reason):
    net = world.net
    if defect == 'different-key':
        net.set(releases.KEY_URL, world.keys['separate-author'][1])
        net.manifest(who='separate-author')
    elif defect == 'different-signer':
        net.manifest(who='separate-author')
    elif defect == 'bad-signature':
        net.set(f'{MANIFEST}.sig', b'bad signature')
    elif defect == 'absent-signature':
        net.set(f'{MANIFEST}.sig', status=404)
    elif defect == 'absent-manifest':
        net.set(MANIFEST, status=404)
    elif defect == 'bad-manifest':
        net.set(MANIFEST, b'{"version":')
        net.set(f'{MANIFEST}.sig', signer[1]('release-author', b'{"version":'))
    elif defect == 'wrong-version':
        net.manifest(version='9.8.8')
    elif defect == 'wrong-platform':
        net.manifest(platform='linux-arm64')
    elif defect == 'bad-version-pointer':
        net.set(LATEST, b'9.8.7/9.8.6')
    elif defect == 'bad-hash':
        net.set(BINARY, b'X' * len(ARTIFACT))
    elif defect == 'short-binary':
        net.set(BINARY, ARTIFACT[:-1])
    elif defect == 'long-binary':
        net.set(BINARY, ARTIFACT + b'x')
    world.poll()
    assert world.state().result == 'held'
    assert world.state().error == reason
    assert not list(world.programs.iterdir())
    if defect not in ('bad-hash', 'short-binary', 'long-binary'):
        assert BINARY not in [url for url, _, _ in net.calls]


def test_interrupted_transfer_leaves_no_public_file_and_recovers(world, monkeypatch, status_views):
    original = releases.Fetch._get

    def interrupted(fetch, url, target, *args):
        if url == BINARY:
            class Cut:
                def write(self, chunk):
                    target.write(chunk[:len(chunk) // 2])
                    target.flush()
                    os._exit(77)

            return original(fetch, url, Cut(), *args)
        return original(fetch, url, target, *args)

    monkeypatch.setattr(releases.Fetch, '_get', interrupted)
    pid = os.fork()
    if pid == 0:
        try:
            world.poll()
        finally:
            os._exit(78)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 77
    assert world.state().result == 'attempting' and world.state().error is None
    scratch = world.programs / releases.STAGE
    assert list(world.programs.iterdir()) == [scratch]
    assert stat.S_IMODE((scratch / 'claude').stat().st_mode) == 0o600
    assert (scratch / 'claude').read_bytes() == ARTIFACT[:len(ARTIFACT) // 2]
    assert world.state().pending is None

    monkeypatch.setattr(releases.Fetch, '_get', original)
    assert world.poll() == world.tomorrow()
    assert not scratch.exists()
    assert world.state().result == 'held' and world.state().error == releases.Reason.INTERRUPTED
    status_views(hold='claude release look held (release attempt interrupted) · next look from 12-03 09:00')
    assert not world.net.calls
    world.advance()
    world.poll()
    assert world.state().result == 'staged'
    status_views()


def test_interruption_after_rename_reuses_verified_candidate(world, monkeypatch):
    publish = releases._publish

    def after_rename(*args):
        publish(*args)
        os._exit(77)

    monkeypatch.setattr(releases, '_publish', after_rename)
    pid = os.fork()
    if pid == 0:
        try:
            world.poll()
        finally:
            os._exit(78)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 77
    assert world.state().pending is None
    executable, = world.programs.glob('claude-*/claude')
    inode = executable.stat().st_ino
    assert executable.read_bytes() == ARTIFACT

    monkeypatch.setattr(releases, '_publish', publish)
    world.advance()
    world.poll()
    assert world.state().result == 'duplicate'
    assert executable.stat().st_ino == inode
    assert all(url != BINARY for url, _, _ in world.net.calls)


def test_missing_candidate_recovers_on_304(world):
    world.poll()
    file = world.runtime.parent / world.state().pending['path']
    file.parent.chmod(0o700)
    file.unlink()
    file.parent.rmdir()

    world.advance()
    world.net.set(LATEST, status=304)
    world.poll()
    assert world.state().result == 'staged'
    assert file.read_bytes() == ARTIFACT


def test_failure_is_recorded_and_waits_for_the_next_day_across_restarts(world, monkeypatch, status_views):
    original = world.net.replies[LATEST]
    world.net.set(LATEST, status=503)
    assert world.poll() == world.tomorrow()
    alerts, notices = releases.status(world.ship)
    alert, = alerts
    assert not notices
    assert releases.Reason.HTTP in alert
    assert alert in Facts('ok', 0, 0, 0, release_failures=[alert]).line()
    status_views(hold='claude release look held (publisher request failed) · next look from 12-03 09:00')
    world.clock.now += timedelta(hours=1)
    assert world.poll() == world.tomorrow()
    assert len(world.net.calls) == 1
    world.clock.now = world.tomorrow()
    world.net.replies[LATEST] = original
    discover = releases._discover

    def check_pending(*args):
        assert world.state().result == 'attempting'
        status_views(hold='claude release look held (publisher request failed) · next look from 12-04 09:00')
        return discover(*args)

    monkeypatch.setattr(releases, '_discover', check_pending)
    assert world.poll() == world.tomorrow()
    status_views()


def test_redirects_stay_on_allowed_https_origin(world):
    mirrored = f'{BASE}/same-origin-latest'
    world.net.set(LATEST, status=302, Location=mirrored)
    world.net.set(mirrored, status=302, Location='https://unrelated.invalid/version')
    world.poll()
    assert [url for url, _, _ in world.net.calls] == [LATEST, mirrored]
    assert world.state().error == releases.Reason.ORIGIN


@pytest.mark.parametrize(('zone', 'shown'), [
    ('XST7', '12-03 09:00'),
    ('XST-4', '12-03 20:00'),
    ('XST-10', '12-04 02:00'),
])
def test_hold_uses_local_display_without_changing_the_utc_schedule(world, local_zone, status_views, zone, shown):
    local_zone(zone)
    world.net.set(LATEST, status=503)
    assert world.poll() == datetime(2026, 12, 3, 16, tzinfo=UTC)
    path = world.folder / 'state.json'
    before = path.read_bytes()
    status_views(hold=f'claude release look held (publisher request failed) · next look from {shown}')
    assert world.state().used_date == '2026-12-02'
    assert path.read_bytes() == before
    assert len(world.net.calls) == 1


def _offer(world, version):
    prefix = f'{BASE}/{version}'
    world.net.manifest(version=version)
    manifest_url = f'{prefix}/manifest.json'
    world.net.replies[manifest_url] = world.net.replies[MANIFEST]
    world.net.replies[f'{manifest_url}.sig'] = world.net.replies[f'{MANIFEST}.sig']
    world.net.set(f'{prefix}/{PLATFORM}/claude', ARTIFACT)
    world.net.set(LATEST, version.encode())


def _pin(world, version):
    pin = replace(world.pin, path=world.programs / f'claude-{version}')
    world.ship.program_pins['claude'] = pin
    return pin


def _waiting(version, timing, pin='9.8.6'):
    return f'Claude Code {version} waits for its test ({timing}); {pin} in use'


def test_wait_tracks_highest_and_first_date_across_rollback_intermediate_pin_and_failure(world, status_views):
    path = world.folder / 'waiting.json'
    assert not path.exists()
    _offer(world, '9.8.9')
    world.poll()
    assert releases.waiting(world.ship) == _waiting('9.8.9', 'known since 12-02')
    world.advance()
    _offer(world, '9.8.10')
    world.poll()
    assert releases.waiting(world.ship) == _waiting('9.8.10', 'known since 12-02')
    stamp = path.read_bytes()
    pin = _pin(world, '9.8.9')
    world.advance()
    world.net.set(LATEST, b'9.8.5')
    releases.poll(world.runtime, pin)
    assert world.state().pending is None
    line = _waiting('9.8.10', 'known since 12-02', '9.8.9')
    rollback = 'claude publisher rollback: latest 9.8.5, active 9.8.9'
    assert releases.status(world.ship) == ([], [rollback])
    assert releases.waiting(world.ship) == line and path.read_bytes() == stamp
    status_views(notice=rollback, waiting=line, pin='9.8.9')
    world.advance()
    world.net.set(LATEST, status=503)
    releases.poll(world.runtime, pin)
    hold = 'claude release look held (publisher request failed) · next look from 12-06 09:00'
    status_views(hold=hold, waiting=line, pin='9.8.9', compact_wait='1 update untested')
    status_views(waiting=line, pin='9.8.9', off=True)
    assert path.read_bytes() == stamp
    assert releases.waiting(world.ship) == line

    caught_up = _pin(world, '9.8.10')
    assert releases.waiting(world.ship) is None
    world.advance()
    world.net.set(LATEST, b'9.8.10')
    releases.poll(world.runtime, caught_up)
    assert path.read_bytes() == stamp
    assert releases.waiting(world.ship) is None
    world.advance()
    _offer(world, '9.8.11')
    releases.poll(world.runtime, caught_up)
    assert releases.waiting(world.ship) == _waiting('9.8.11', 'known since 12-07', '9.8.10')


def test_wait_date_uses_the_local_day_and_keeps_the_higher_verified_release(world, local_zone):
    _offer(world, '9.8.10')
    world.poll()
    local_zone('XST-10')
    line = _waiting('9.8.10', 'known since 12-03')
    assert releases.waiting(world.ship) == line
    assert world.state().used_date == '2026-12-02'
    world.advance()
    _offer(world, '9.8.9')
    world.poll()
    assert world.state().candidate().version == '9.8.9'
    assert releases.waiting(world.ship) == line


def test_wait_reports_unknown_pin_and_suppresses_the_tended_ship(world, monkeypatch, status_views):
    world.poll()
    for pins in ({}, {'claude': replace(world.pin, path=world.programs / 'unnumbered')}):
        world.ship.program_pins = pins
        assert releases.waiting(world.ship) == 'Claude Code 9.8.7 known since 12-02; version in use unknown'
        with monkeypatch.context() as undated:
            undated.setattr(releases, '_read_waiting', lambda folder: (VERSION, None))
            assert releases.waiting(world.ship) == 'Claude Code 9.8.7 known (date unknown); version in use unknown'
    monkeypatch.setattr(releases, '_read_waiting', lambda folder: pytest.fail('tended ship read a waiting record'))
    world.ship.tended_by = 'synthetic-tender'
    assert releases.waiting(world.ship) is None
    status_views(tended=True, hold='claude release look held (this ship is tended)')


@pytest.mark.parametrize(('result', 'day', 'timing'), [
    ('unchanged', None, 'date unknown'),  # hourly state
    ('unchanged', '2026-12-01', 'known since 12-01'),  # completed daily state
    ('staged', '2026-11-30', 'date unknown'),  # this save cannot prove the date the day was claimed
    ('deferred', '2026-12-01', 'date unknown'),
    ('attempting', '2026-12-01', 'date unknown'),
    ('held', '2026-12-01', 'date unknown'),
])
def test_missing_wait_record_uses_only_saved_completion_evidence(world, result, day, timing, status_views, monkeypatch):
    candidate = releases.Candidate(VERSION, PLATFORM, '2' * 64, len(ARTIFACT), '3' * 64)
    path = world.folder / 'state.json'
    row = dict(result=result, version=VERSION, pending=candidate.receipt())
    if day is None:
        row.update(due_wall=1796144400, due_monotonic=300, boot='synthetic-hourly')
    else:
        row['used_date'] = day
    path.write_text(json.dumps(row))
    when = datetime(2026, 12, 1, 18, tzinfo=UTC).timestamp()
    os.utime(path, (when, when))
    world.ship.release_sources = ()
    monkeypatch.setattr(releases, '_discover', lambda *args: pytest.fail('status tried to look'))
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in world.folder.iterdir()}
    line = _waiting(VERSION, timing)
    with monkeypatch.context() as no_lock:
        no_lock.setattr(release_discovery.fcntl, 'flock', lambda *args: pytest.fail('waiting read took a lock'))
        assert releases.waiting(world.ship) == line
    status_views(waiting=line, off=True)
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in world.folder.iterdir()} == before


@pytest.mark.parametrize('fault', ['broken', 'shape', 'mode', 'symlink', 'hardlink'])
def test_verified_look_repairs_wait_with_unknown_date(world, fault, status_views):
    world.poll()
    path = world.folder / 'waiting.json'
    if fault == 'broken':
        path.write_text('{')
    elif fault == 'shape':
        path.write_text('{"version":"9.8.7","found_at":"2026-12-02"}')
    elif fault == 'mode':
        path.chmod(0o644)
    else:
        witness = world.folder / 'synthetic-copy'
        path.rename(witness)
        if fault == 'symlink':
            path.symlink_to(witness)
        else:
            os.link(witness, path)
    fingerprint = (path.lstat().st_ino, path.lstat().st_mode, path.read_bytes())
    status_views(waiting=_waiting('9.8.7', 'date unknown'))
    world.advance()
    world.net.set(LATEST, status=503)
    world.poll()
    assert (path.lstat().st_ino, path.lstat().st_mode, path.read_bytes()) == fingerprint
    world.advance()
    world.net.set(LATEST, b'9.8.5')
    world.poll()
    rollback = 'claude publisher rollback: latest 9.8.5, active 9.8.6'
    status_views(notice=rollback, waiting='Claude Code: whether a newer release waits for its test is unknown')
    assert (path.lstat().st_ino, path.lstat().st_mode, path.read_bytes()) == fingerprint
    world.advance()
    _offer(world, '9.8.10')
    world.poll()
    assert releases.waiting(world.ship) == _waiting('9.8.10', 'date unknown')
    assert not path.is_symlink()
    repaired = path.read_bytes()
    assert json.loads(repaired) == {'version': '9.8.10', 'found_at': None}
    if fault in ('symlink', 'hardlink'):
        assert witness.read_bytes() == fingerprint[2]
    world.advance()
    world.net.set(LATEST, b'9.8.5')
    world.poll()
    status_views(notice=rollback, waiting=_waiting('9.8.10', 'date unknown'))
    assert path.read_bytes() == repaired


@pytest.mark.parametrize(('zone', 'found_at'), [
    ('MST7', '0001-01-01T00:00:00+00:00'),
    ('XST-10', '9999-12-31T23:59:59+00:00'),
])
def test_unrepresentable_local_wait_date_is_damaged(world, local_zone, zone, found_at):
    world.poll()
    local_zone(zone)
    waiting = world.folder / 'waiting.json'
    waiting.write_text(json.dumps({'version': VERSION, 'found_at': found_at}))
    assert releases._read_waiting(world.folder) == releases.BAD_WAIT
    assert releases.waiting(world.ship) == _waiting(VERSION, 'date unknown')


@pytest.mark.parametrize('failure', ['crash', 'write failed'])
def test_interruption_after_primary_save_does_not_change_discovery(world, monkeypatch, failure):
    import fcntl
    original = releases._write_state
    seen = []

    def interrupt(folder, record):
        if not isinstance(record, releases.Waiting):
            return original(folder, record)
        state = world.state()
        assert state.result == 'staged' and state.used_date == '2026-12-02'
        assert state.candidate().version == VERSION
        with (world.folder / 'poll.lock').open('r') as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(state)
        if failure == 'crash':
            raise KeyboardInterrupt
        raise OSError('synthetic optional writer failure')

    with monkeypatch.context() as fault:
        fault.setattr(releases, '_write_state', interrupt)
        if failure == 'crash':
            with pytest.raises(KeyboardInterrupt):
                world.poll()
        else:
            assert world.poll() == world.tomorrow()
    assert world.state() == seen[0] and not (world.folder / 'waiting.json').exists()
    saved = (world.folder / 'state.json').read_bytes()
    before = len(world.net.calls)
    assert world.poll() == world.tomorrow()
    assert len(world.net.calls) == before
    assert (world.folder / 'state.json').read_bytes() == saved
    world.advance()
    _offer(world, '9.8.10')
    world.poll()
    assert releases.waiting(world.ship) == _waiting('9.8.10', 'known since 12-03')


def test_failed_look_and_unsaved_primary_never_write_waiting(world, monkeypatch):
    original = releases._write_state

    def interrupt(folder, record):
        assert isinstance(record, releases.State)
        if record.result == 'staged':
            raise OSError('synthetic primary writer failure')
        return original(folder, record)

    monkeypatch.setattr(releases, '_write_state', interrupt)
    world.net.set(LATEST, status=503)
    world.poll()
    assert world.state().result == 'held'
    world.advance()
    _offer(world, VERSION)
    with pytest.raises(OSError, match='primary writer failure'):
        world.poll()
    assert world.state().result == 'attempting'
    assert releases.waiting(world.ship) is None
    assert not (world.folder / 'waiting.json').exists()


def test_disk_floor_stops_before_requesting_binary(world, monkeypatch):
    monkeypatch.setattr(releases.write_bound, 'disk_space', lambda path: (100, 100_000))
    world.poll()
    assert world.state().error == releases.Reason.DISK
    assert all(url != BINARY for url, _, _ in world.net.calls)
    assert not list(world.programs.iterdir())


def test_publication_cannot_replace_an_existing_directory(tmp_path):
    prepared, destination = tmp_path / 'prepared', tmp_path / 'existing'
    prepared.mkdir()
    destination.mkdir()
    before = destination.stat().st_ino
    with pytest.raises(releases.Held, match=releases.Reason.EXISTING):
        releases._publish_once(prepared, destination)
    assert destination.stat().st_ino == before
    assert prepared.is_dir()


def test_service_staging_is_opt_in_and_a_pending_fetch_does_not_wait_on_tick(tmp_path, monkeypatch):
    from quarterdeck.service import Service

    assert _from_text('', tmp_path).release_sources == ()
    assert _from_text('[ship]\nrelease_sources = ["claude"]', tmp_path).release_sources == ('claude',)
    with pytest.raises(ShipError, match='release_sources'):
        _from_text('[ship]\nrelease_sources = ["other"]', tmp_path)
    started, release = threading.Event(), threading.Event()

    def poll(runtime, pin):
        started.set()
        release.wait()
        return releases._clock() + releases.DAY

    monkeypatch.setattr(releases, 'poll', poll)
    service = SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path, release_sources=(), program_pins={}))
    Service.stage_program_releases(service)
    assert service.release_schedule.worker is None
    service.ship.release_sources = ('claude',)
    service.ship.tended_by = 'synthetic-tender'
    Service.stage_program_releases(service)
    assert service.release_schedule.worker is None
    assert not started.is_set()
    assert releases.status(service.ship) == (['claude release look held (this ship is tended)'], [])
    service.ship.tended_by = None
    try:
        Service.stage_program_releases(service)
        assert started.wait(10)
        worker = service.release_schedule.worker
        Service.stage_program_releases(service)
        assert service.release_schedule.worker is worker
    finally:
        release.set()
        service.release_schedule.worker.join()


def _switch_the_look_off_and_on(world):
    """As a look switched off before the dated claims left it: the receipt kept, no used date (the legacy form)."""
    saved = json.loads((world.folder / 'state.json').read_text())
    saved.pop('used_date')
    (world.folder / 'state.json').write_text(json.dumps({**saved, 'boot': 'old', 'due_wall': 1, 'due_monotonic': 2}))


def test_a_first_day_deferral_still_offers_its_intact_receipt_until_a_look_rewrites_it(world):
    world.poll()
    staged = releases.staged_candidate(world.runtime)
    assert staged is not None and world.state().result == 'staged'
    _switch_the_look_off_and_on(world)
    world.net.calls.clear()
    world.advance()
    assert world.poll() == world.tomorrow()
    state = world.state()
    assert (state.result, state.error, state.version) == ('deferred', None, VERSION)
    assert not world.net.calls  # the deferral is no look: nothing is fetched and the day is spent as before
    assert releases.staged_candidate(world.runtime) == staged
    with releases.verified_executable(world.runtime, staged) as stream:  # the bytes are still checked before use
        assert stream.read() == ARTIFACT

    world.clock.now = world.tomorrow()  # the next look fails: it rewrites the state, and nothing is offered
    world.net.set(LATEST, status=503)
    world.poll()
    assert world.state().result == 'held' and world.state().pending == staged.receipt()
    assert releases.staged_candidate(world.runtime) is None

    world.clock.now = world.tomorrow()  # a verified look on the same release offers it again
    world.net.set(LATEST, status=304)
    world.poll()
    assert world.state().result == 'unchanged'
    assert releases.staged_candidate(world.runtime) == staged


def test_a_deferral_after_a_held_look_offers_nothing(world):
    world.poll()
    world.clock.now = world.tomorrow()
    world.net.set(LATEST, status=503)
    world.poll()
    assert world.state().result == 'held' and world.state().error is not None
    _switch_the_look_off_and_on(world)
    world.advance()
    world.poll()
    assert world.state().result == 'deferred' and world.state().error is not None
    assert releases.staged_candidate(world.runtime) is None


def _saved(world, **fields):
    with releases._directory(world.runtime) as root, releases._state_folder(root, create=True) as folder:
        releases._write_state(folder, releases.State(**fields))


@pytest.mark.parametrize('case', ['no receipt', 'another version', 'held'])
def test_a_deferral_without_an_intact_agreeing_receipt_offers_nothing(world, case):
    world.poll()
    receipt = world.state().pending
    fields = dict(used_date='2026-12-02', result='deferred', version=VERSION, pending=receipt)
    if case == 'no receipt':
        fields['pending'] = None
    elif case == 'another version':
        fields['version'] = '9.8.8'
    else:
        fields['error'] = releases.Reason.INTERRUPTED
    _saved(world, **fields)
    assert releases.staged_candidate(world.runtime) is None


def test_a_deferral_with_a_malformed_receipt_holds(world):
    world.poll()
    receipt = {**world.state().pending, 'sha256': 'f' * 64}  # the provenance no longer agrees with its own path
    _saved(world, used_date='2026-12-02', result='deferred', version=VERSION, pending=receipt)
    with pytest.raises(releases.Held):
        releases.staged_candidate(world.runtime)
