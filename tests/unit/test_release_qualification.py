"""Generated publisher artifacts, recorded cases and a private disposable stand-in."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
from io import BytesIO
import json
import tarfile
from types import SimpleNamespace

import pytest

from quarterdeck import daily_live, disposable_lease, program_bundle, record_owner, release_discovery, release_qualification as qualification
from quarterdeck.harness import opencode_release as opencode
from quarterdeck.harness.opencode import OpenCodeHarness
from quarterdeck.ship import load
from tests.unit.test_program_bundles import DECLARATION
from tests.unit.test_opencode_fresh_record import FreshDatabase

TODAY = datetime(2030, 1, 1, 16, tzinfo=UTC)
TOMORROW = TODAY + timedelta(days=1)


@pytest.fixture
def publisher():
    executable = b'#!/bin/sh\n[ "$OPENCODE_DISABLE_AUTOUPDATE" = 1 ] || exit 7\nprintf "1.19.6\\n"\n'
    archive = BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as package:
        member = tarfile.TarInfo('opencode')
        member.size = len(executable)
        package.addfile(member, BytesIO(executable))
    archive = archive.getvalue()
    asset = f'{opencode.REPOSITORY}/releases/download/v1.19.6/opencode-linux-x64.tar.gz'
    manifest = {
        'tag_name': 'v1.19.6', 'html_url': f'{opencode.REPOSITORY}/releases/tag/v1.19.6',
        'draft': False, 'prerelease': False, 'assets': [
            {'name': 'opencode-linux-x64.tar.gz', 'browser_download_url': asset,
             'size': len(archive), 'digest': 'sha256:' + hashlib.sha256(archive).hexdigest()},
        ],
    }
    seen = []

    def fetch(url, timeout):
        assert 0 < timeout <= 300
        seen.append(url)
        return BytesIO({opencode.MANIFEST: json.dumps(manifest).encode(), asset: archive}[url])

    return SimpleNamespace(fetch=fetch, manifest=manifest, seen=seen, asset=asset)


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def test_discovery_reserves_the_day_before_staging_and_reuses_immutable_artifact(tmp_path, monkeypatch, publisher):
    monkeypatch.setattr(opencode.platform, 'machine', lambda: 'x86_64')
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    state = runtime / 'program-releases/opencode/state.json'

    def fetch(url, timeout):
        reading = json.loads(state.read_text())
        assert reading['used_date'] == TOMORROW.date().isoformat()
        assert reading['result'] == 'attempting'
        return publisher.fetch(url, timeout)

    assert opencode.poll(runtime, fetch=fetch, now=TODAY) == TOMORROW
    assert publisher.seen == []
    opencode.poll(runtime, fetch=fetch, now=TOMORROW)
    opencode.poll(runtime, fetch=fetch, now=TOMORROW + timedelta(hours=1))
    assert publisher.seen == [opencode.MANIFEST, publisher.asset]
    candidate = json.loads(state.read_text())['candidate']
    path = runtime / 'programs' / candidate['path']
    assert program_bundle.bundle_digest(path.parent, path.relative_to(path.parent)) == candidate['bundle_digest']
    inode = path.stat().st_ino
    pin, release = opencode.discover(runtime, publisher.fetch, machine='x86_64')
    assert pin.path == path and pin.path.stat().st_ino == inode
    assert release.version == '1.19.6'


@pytest.mark.parametrize('defect', ['release line', 'archive digest', 'publisher'])
def test_adapter_refuses_conflicting_publisher_evidence(tmp_path, publisher, defect):
    if defect == 'release line':
        publisher.manifest['tag_name'] = 'v2.0.0'
    elif defect == 'archive digest':
        publisher.manifest['assets'][0]['digest'] = 'sha256:' + '0' * 64
    else:
        publisher.manifest['assets'][0]['browser_download_url'] = 'https://example.invalid/asset'
    with pytest.raises(qualification.Held):
        opencode.discover(tmp_path, publisher.fetch, machine='x86_64')
    assert not list(tmp_path.glob('programs/opencode-*'))


@pytest.fixture
def candidate(tmp_path, publisher, monkeypatch):
    folder = tmp_path / 'origin'
    runtime = folder / 'runtime'
    runtime.mkdir(parents=True)
    monkeypatch.setattr(opencode.platform, 'machine', lambda: 'x86_64')
    opencode.poll(runtime, fetch=publisher.fetch, now=TODAY)
    opencode.poll(runtime, fetch=publisher.fetch, now=TOMORROW)
    pin, release = opencode.staged(runtime)
    declaration = DECLARATION.replace('[ship]', '[ship]\ncode = "checkout"')
    (folder / 'ship.toml').write_text(declaration + f'''
[programs.opencode]
path = "runtime/programs/{pin.program_path}"
sha256 = "{pin.sha256}"
''')
    origin = load(folder)
    paths = []

    def private(parent):
        paths.append(parent)
        return SimpleNamespace(socket=str(parent / 'private'), close=lambda: True)

    def start(server):
        lease = disposable_lease.reading(paths[-1])
        assert lease['deadline'] == lease['armed_at'] + lease['life']
        assert server.socket == str(paths[-1] / 'private')

    monkeypatch.setattr(daily_live, 'open_private', private)
    monkeypatch.setattr(daily_live, 'start_private', start)
    monkeypatch.setattr(disposable_lease, 'ensure_timer', lambda root: None)
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda *args: None)
    return SimpleNamespace(origin=origin, release=release, paths=paths, scratch=tmp_path / 'disposables', pin=pin)


def qualify(candidate, day, measure):
    return opencode.qualify(candidate.origin, candidate.scratch, candidate.release, 'generated',
                            measure, qd='/synthetic/qd', now=day)


def test_local_disposable_reserves_each_case_and_publishes_only_complete_receipt(candidate):
    observed = []
    state_path = candidate.origin.runtime / 'program-releases/opencode/qualification-generated/state.json'

    def measure(name, copied, server, qd, env):
        assert qd == '/synthetic/qd' and env['QD_TMUX_SOCKET'] == server.socket
        assert env['QD_SHIP'] == str(copied.folder)
        assert disposable_lease.refusal(copied) is None
        assert json.loads(state_path.read_text())['reserved'] == name
        assert copied.program_pins['opencode'].sha256 == candidate.pin.sha256
        assert not copied.program_pins['opencode'].path.samefile(candidate.pin.path)
        observed.append(name)
        if name == 'startup-record':
            path = copied.runtime / 'generated/opencode.db'
            db = FreshDatabase(path)
            try:
                db.start()
                db.stop()
            finally:
                db.close()
            raw = qualification.startup_record(path)
            state = OpenCodeHarness().state(path)
            assert state.turns == 1 and state.turn_open is False
            return json.dumps({'turns': state.turns, 'bytes': len(raw)}).encode()
        return name.encode()

    assert qualify(candidate, TODAY, measure) == 'deferred'
    assert not candidate.paths
    assert qualify(candidate, TOMORROW, measure) == 'passed'
    assert observed == list(opencode.CASES)
    assert len(candidate.paths) == 1 and not candidate.paths[0].exists()
    receipt = opencode.admitted(candidate.origin, candidate.release, 'generated')
    assert set(receipt['cases']) == set(opencode.CASES)
    for field in ('manifest_digest', 'bundle_digest', 'contract', 'route'):
        wrong = replace(candidate.release, **{field: 'a' * 64})
        assert opencode.admitted(candidate.origin, wrong, 'generated') is None
    assert qualification.admitted(candidate.origin, candidate.release, 'generated', ['launch']) is None
    assert qualify(candidate, TOMORROW + timedelta(days=1), measure) == 'passed'
    assert observed == list(opencode.CASES)


def test_interrupted_case_holds_and_does_not_replay(candidate):
    calls = []

    def measure(name, *args):
        calls.append(name)
        if name == 'launch':
            raise InterruptedError('fixture: uncertain input')
        return name.encode()

    assert qualify(candidate, TODAY, measure) == 'deferred'
    assert qualify(candidate, TOMORROW, measure) == 'held'
    assert qualify(candidate, TOMORROW + timedelta(days=1), measure) == 'held'
    assert calls == ['launch']
    assert opencode.admitted(candidate.origin, candidate.release, 'generated') is None
    assert len(candidate.paths) == 1 and not candidate.paths[0].exists()


def test_startup_read_and_saved_projection_have_independent_limits(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    path = home / 'data-001/opencode/opencode.db'
    db = FreshDatabase(path)
    try:
        db.start()
        db.stop()
        db.writer.execute('CREATE TABLE startup_data (content BLOB)')
        db.writer.execute('INSERT INTO startup_data VALUES (zeroblob(300000))')
        db.writer.commit()
    finally:
        db.close()
    launch = object()
    pane = SimpleNamespace(id='%1', pid=1)
    reader = OpenCodeHarness()
    seat = SimpleNamespace(home=home, harness=reader, launched=lambda: launch, pane=lambda: pane, record=lambda: path)
    monkeypatch.setattr(record_owner, 'pinned_reader', lambda actual, record: reader.name)
    assert len(qualification.joined_startup(seat)) > qualification.SAVED_EVIDENCE_BYTES
    assert reader.state(path).turns == 1
    with path.open('r+b') as stream:
        stream.truncate(qualification.STARTUP_READ_BYTES + 1)
    with pytest.raises(qualification.Held, match='baseline record oversized'):
        qualification.joined_startup(seat)


def test_qualification_resumes_at_the_first_case_it_could_not_start(candidate):
    seen = []

    def measure(name, *args):
        seen.append(name)
        if name == 'startup-record' and seen.count(name) == 1:
            raise qualification.CaseNotStarted('stand-in was unavailable before input')
        return name.encode()

    assert qualify(candidate, TODAY, measure) == 'deferred'
    assert qualify(candidate, TOMORROW, measure) == 'held'
    assert opencode.admitted(candidate.origin, candidate.release, 'generated') is None
    assert qualify(candidate, TOMORROW + timedelta(days=1), measure) == 'passed'
    assert seen == ['launch', *opencode.CASES[1:2], *opencode.CASES[1:]]
    assert len(candidate.paths) == 2 and not any(path.exists() for path in candidate.paths)


def test_discovery_copy_observes_elapsed_and_byte_bounds():
    elapsed = [0]
    budget = release_discovery.Budget(lambda: elapsed[0], seconds=5)

    class SlowBody(BytesIO):
        def read1(self, size):
            elapsed[0] += 3
            return super().read1(min(size, 1))

    received = BytesIO()
    with pytest.raises(ValueError, match='exceeded a bound'):
        release_discovery.bounded_copy(SlowBody(b'abc'), received, 3, budget)
    assert received.getvalue() == b'a'
    elapsed[0] = 0
    with pytest.raises(ValueError, match='exceeded a bound'):
        release_discovery.bounded_copy(BytesIO(b'abcd'), BytesIO(), 3, budget)
