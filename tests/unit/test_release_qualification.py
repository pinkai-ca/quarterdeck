"""Generated publisher artifacts, recorded cases and a private disposable stand-in."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

from quarterdeck import daily_live, disposable_lease, program_bundle, record_owner, release_discovery, release_qualification as qualification
from quarterdeck.harness import opencode_cases, opencode_release as opencode
from quarterdeck.harness.opencode import OpenCodeHarness
from quarterdeck.ship import load
from tests.unit.test_program_bundles import DECLARATION
from tests.unit.test_opencode_fresh_record import FreshDatabase
from tests.unit.private_server_stand_in import answer

TODAY = datetime(2030, 1, 1, 16, tzinfo=UTC)
TOMORROW = TODAY + timedelta(days=1)


def generated_publisher(version):
    executable = f'#!/bin/sh\n[ "$OPENCODE_DISABLE_AUTOUPDATE" = 1 ] || exit 7\nprintf "{version}\\n"\n'.encode()
    archive = BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as package:
        member = tarfile.TarInfo('opencode')
        member.size = len(executable)
        package.addfile(member, BytesIO(executable))
    archive = archive.getvalue()
    asset = f'{opencode.REPOSITORY}/releases/download/v{version}/opencode-linux-x64.tar.gz'
    manifest = {
        'tag_name': f'v{version}', 'html_url': f'{opencode.REPOSITORY}/releases/tag/v{version}',
        'draft': False, 'prerelease': False, 'assets': [
            {'name': 'opencode-linux-x64.tar.gz', 'browser_download_url': asset,
             'size': len(archive), 'digest': 'sha256:' + hashlib.sha256(archive).hexdigest()},
        ],
    }
    seen = []

    def fetch(url, timeout):
        assert 0 < timeout <= 300
        seen.append(url)
        encoded = json.dumps(manifest).encode()
        return BytesIO({opencode.MANIFEST: encoded, f'{opencode.RELEASE_API}/tags/v{version}': encoded,
                        asset: archive}[url])

    return SimpleNamespace(fetch=fetch, manifest=manifest, seen=seen, asset=asset)



@pytest.fixture
def publisher():
    return generated_publisher('1.19.6')


pytestmark = pytest.mark.usefixtures('synthetic_disk_room', 'ordinary_storage')


@pytest.fixture
def ordinary_storage(monkeypatch):
    def forbidden(_):
        pytest.fail('ordinary release storage forced a sync')

    monkeypatch.setattr(os, 'fsync', forbidden)
    monkeypatch.setattr(os, 'fdatasync', forbidden)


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

    def private(parent, environment=None):
        paths.append(parent)
        return SimpleNamespace(socket=str(parent / 'private'), close=lambda: True, run=answer(environment))

    def start(server):
        lease = disposable_lease.reading(paths[-1])
        assert lease['deadline'] == lease['armed_at'] + lease['life']
        assert server.socket == str(paths[-1] / 'private')

    monkeypatch.setattr(daily_live, 'open_private', private)
    monkeypatch.setattr(daily_live, 'start_private', start)
    monkeypatch.setattr(disposable_lease, 'ensure_timer', lambda root: None)
    monkeypatch.setattr(disposable_lease, 'pin_server', lambda *args: None)
    state = runtime / 'program-releases/opencode/qualification-generated/state.json'
    return SimpleNamespace(origin=origin, release=release, paths=paths, scratch=tmp_path / 'disposables', pin=pin,
                           state=state)


def qualify(candidate, day, measure, **options):
    return opencode.qualify(candidate.origin, candidate.scratch, candidate.release, 'generated',
                            measure, qd='/synthetic/qd', now=day, **options)


@pytest.mark.parametrize('former_declared', [False, True], ids=['former-removed', 'former-declared'])
def test_fixed_named_pool_measures_only_that_route_in_the_copy(candidate, monkeypatch, former_declared):
    declaration = candidate.origin.file.read_text()
    if former_declared:
        declaration += f'''
[programs.opencode.candidate]
path = "runtime/programs/former/opencode"
sha256 = "{'9' * 64}"
'''
    candidate.origin.file.write_text(declaration + '''
[pools.alternate]
provider = "local"
endpoint = "http://127.0.0.1:8020/v1"

[seats.alternate]
session = "crew"
harness = "opencode"
pool = "alternate"
model = "generated-alternate"
''')
    origin = load(candidate.origin.folder)
    alternate = origin.pool('alternate')

    def measure(case, copied, *_):
        assert set(copied.pools) == {'alternate'}
        assert copied.pool('alternate') == alternate
        assert copied.seat('alternate').model == 'generated-alternate'
        assert copied.program_pins['opencode'].sha256 == candidate.pin.sha256
        assert copied.program_pins['opencode'].verified().is_file()
        assert not (copied.runtime / 'programs' / 'former').exists()
        return case.encode()

    monkeypatch.setattr(opencode_cases, 'driver', lambda *args: nullcontext((None, measure)))
    release = opencode.declared_release(origin, candidate.pin.sha256)
    options = dict(qd='/synthetic/qd', pool='alternate')
    assert qualification.qualify_fixed(origin, candidate.scratch, release, 'route', now=TODAY, **options) == 'passed'
    assert qualification.qualify_fixed(origin, candidate.scratch, release, 'route', now=TOMORROW, **options) == 'passed'
    assert len(candidate.paths) == 1 and not candidate.paths[0].exists()
    assert not qualification.retained_receipt(origin, release, 'route')
    assert not qualification.retained_receipt(origin, release, 'route', pool=origin.pool('local'))
    assert qualification.retained_receipt(origin, release, 'route', pool=alternate)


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
    receipt = json.loads(candidate.state.read_text())
    assert set(receipt['cases']) == set(opencode.CASES)
    assert receipt['measurement_contract'] is None
    assert opencode.admitted(candidate.origin, candidate.release, 'generated') is None
    for field in ('manifest_digest', 'bundle_digest', 'contract', 'route'):
        wrong = replace(candidate.release, **{field: 'a' * 64})
        assert opencode.admitted(candidate.origin, wrong, 'generated') is None
    assert qualification.admitted(candidate.origin, candidate.release, 'generated') is None
    assert qualify(candidate, TOMORROW + timedelta(days=1), measure) == 'passed'
    assert observed == list(opencode.CASES)


@pytest.mark.parametrize('failure', [
    InterruptedError('generated interruption'),
    ValueError('generated invalid value'),
    subprocess.TimeoutExpired('generated case', 1),
    KeyboardInterrupt(),
])
def test_interrupted_case_holds_and_does_not_replay(candidate, failure):
    calls = []

    def measure(name, *args):
        calls.append(name)
        if name == 'launch':
            raise failure
        return name.encode()

    assert qualify(candidate, TODAY, measure) == 'deferred'
    if isinstance(failure, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            qualify(candidate, TOMORROW, measure)
    else:
        assert qualify(candidate, TOMORROW, measure) == 'held'
    saved = json.loads(candidate.state.read_text())
    assert saved['result'] == 'held' and saved['reserved'] == 'launch'
    assert saved['reason'] == 'case outcome unknown' and saved['teardown_pending'] is False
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
    preflight_calls, case_calls = [], []

    def prepare(name, *args):
        assert json.loads(candidate.state.read_text())['reserved'] is None
        preflight_calls.append(name)
        if name == 'startup-record' and preflight_calls.count(name) == 1:
            raise qualification.Held('stand-in was unavailable before input')

    def measure(name, *args):
        case_calls.append(name)
        return name.encode()

    assert qualify(candidate, TODAY, measure, prepare=prepare) == 'deferred'
    assert qualify(candidate, TOMORROW, measure, prepare=prepare) == 'held'
    assert preflight_calls == ['launch', 'startup-record']
    assert case_calls == ['launch']
    saved = json.loads(candidate.state.read_text())
    assert saved['result'] == 'held' and saved['reserved'] is None and saved['teardown_pending'] is False
    assert opencode.admitted(candidate.origin, candidate.release, 'generated') is None
    assert qualify(candidate, TOMORROW + timedelta(days=1), measure, prepare=prepare) == 'passed'
    assert case_calls == list(opencode.CASES)
    assert len(candidate.paths) == 2 and not any(path.exists() for path in candidate.paths)


def test_wrong_adapter_version_is_refused_before_reservation(candidate, monkeypatch):
    monkeypatch.setattr(opencode, 'program_adapter', lambda *args: SimpleNamespace(version=lambda: '1.19.5'))

    def measure(*args):
        pytest.fail('a refused artifact cannot run a case')

    assert qualify(candidate, TODAY, measure) == 'deferred'
    assert qualify(candidate, TOMORROW, measure) == 'held'
    saved = json.loads(candidate.state.read_text())
    assert saved['reserved'] is None and saved['teardown_pending'] is False
    assert not candidate.paths[0].exists()


def test_failed_teardown_is_retained_with_the_uncertain_case(candidate, monkeypatch):
    monkeypatch.setattr(daily_live, '_release', lambda server, parent, **kwargs: 'generated teardown did not complete')

    def measure(*args):
        raise ValueError('generated failure')

    assert qualify(candidate, TODAY, measure) == 'deferred'
    assert qualify(candidate, TOMORROW, measure) == 'held'
    saved = json.loads(candidate.state.read_text())
    assert saved['reserved'] == 'launch' and saved['teardown_pending'] is True
    assert candidate.paths[0].exists()
    assert qualify(candidate, TOMORROW + timedelta(days=1), measure) == 'held'
    assert len(candidate.paths) == 1


@pytest.mark.parametrize('later_discovery', ['asset count changed', 'publisher unavailable'])
def test_deferred_campaign_uses_the_same_verified_candidate_on_its_next_day(candidate, publisher, later_discovery):
    day = TOMORROW + timedelta(days=1)
    measure = lambda case, *args: case.encode()
    assert qualify(candidate, TOMORROW, measure) == 'deferred'
    assert not candidate.paths
    before = candidate.pin.path.stat()
    publisher.manifest['assets'][0]['download_count'] = 17

    def later_fetch(url, timeout):
        assert url == opencode.MANIFEST
        if later_discovery == 'publisher unavailable':
            raise OSError('generated publisher unavailable')
        return publisher.fetch(url, timeout)

    opencode.poll(candidate.origin.runtime, fetch=later_fetch, now=day)
    pin, release = opencode.staged(candidate.origin.runtime)
    assert pin == candidate.pin and release == candidate.release
    assert pin.path.stat().st_ino == before.st_ino
    assert publisher.seen.count(publisher.asset) == 1
    assert qualify(candidate, day, measure) == 'passed'
    assert json.loads(candidate.state.read_text())['release'] == release.__dict__


@pytest.mark.parametrize('same_identity', [True, False])
def test_discovery_recovers_only_its_recorded_staging_tree(candidate, same_identity):
    runtime = candidate.origin.runtime
    programs = candidate.pin.path.parent.parent
    expired = programs / '.opencode-source-aaaaaaaa'
    other = programs / '.opencode-source-bbbbbbbb'
    unrelated = programs / '.bundle-other'
    for folder in (expired, other, unrelated):
        folder.mkdir(mode=0o700)
        (folder / 'generated-stage').write_text('temporary output')
    (expired / '.bundle-owned').mkdir()
    info = expired.stat()
    with opencode._discovery_folder(runtime) as directory:
        state = replace(opencode._discovery_state(directory), result='attempting',
                        staging={'name': expired.name, 'device': info.st_dev,
                                 'inode': info.st_ino if same_identity else info.st_ino + 1})
        release_discovery.write_state(directory.path, state)

    def no_fetch(*args):
        pytest.fail('the interrupted day was already claimed')

    opencode.poll(runtime, fetch=no_fetch, now=TOMORROW)
    assert expired.exists() is not same_identity
    assert (other / 'generated-stage').exists() and (unrelated / 'generated-stage').exists()
    assert opencode.staged(runtime) == (candidate.pin, candidate.release)
    with opencode._discovery_folder(runtime) as directory:
        final = opencode._discovery_state(directory)
    assert final.result == 'held'
    assert (final.staging is None) is same_identity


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


def test_fixed_admission_rejects_a_generated_stub_and_an_old_case_contract(candidate, monkeypatch):
    name = 'generated'
    measure = lambda case, *args: case.encode()
    assert qualify(candidate, TODAY, measure) == 'deferred'
    assert qualify(candidate, TOMORROW, measure) == 'passed'
    assert opencode.admitted(candidate.origin, candidate.release, name) is None

    with qualification._campaign(candidate.origin.runtime, candidate.release, name, fixed=True, create=True) as folder:
        state = qualification.State(**json.loads(candidate.state.read_text()))
        # A generated receipt copied into the fixed location still has no measurement contract.
        release_discovery.write_state(folder.path, state)
        assert opencode.admitted(candidate.origin, candidate.release, name) is None
        # This receipt stands in for the output of the adapter-owned driver.
        state = replace(state, measurement_contract=candidate.release.contract)
        release_discovery.write_state(folder.path, state)
        assert opencode.admitted(candidate.origin, candidate.release, name) is not None
        monkeypatch.setattr(opencode_cases, 'LIMITS', replace(opencode_cases.LIMITS, order_bytes=1536))
        assert opencode_cases.contract() != candidate.release.contract
        assert opencode.admitted(candidate.origin, candidate.release, name) is None

    with pytest.raises(TypeError, match='measure'):
        opencode.qualify_fixed(candidate.origin, candidate.scratch, candidate.release, name, measure=measure)


def test_registered_fixed_cases_observe_a_bounded_generated_task(candidate, monkeypatch):
    from contextlib import contextmanager
    from unittest.mock import Mock

    from quarterdeck import post
    from quarterdeck.harness.types import Screen
    from tests.unit.test_opencode_record import AT, MS, assistant, database, part, session, user

    mocked_probe = Mock()
    pane = SimpleNamespace(id='%1', pid=5)
    clock = [AT + timedelta(milliseconds=10)]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    monkeypatch.setattr('quarterdeck.door.Door.screen', lambda self: Screen('', box='', working=False))

    @contextmanager
    def temporary(ship, tmux, spec, orders, purpose, *, installed_version, check_inbox):
        assert disposable_lease.refusal(ship) is None
        assert check_inbox and purpose == 'release qualification'
        home = ship.runtime / 'generated-case'
        record = home / 'data-001/opencode/opencode.db'
        launch = SimpleNamespace(argv=[str(ship.program_pins['opencode'].path)], version=installed_version,
                                 when=AT)
        reader = OpenCodeHarness()
        seat = SimpleNamespace(name=spec.name, ship=ship, home=home, tmux=tmux, harness=reader, is_up=True,
                               launched=lambda: launch, pane=lambda: pane, record=lambda: record)
        yield seat

    def probe(ship, seat, orders, *, minimal, input_bytes, patience):
        assert minimal and input_bytes == opencode_cases.LIMITS.order_bytes
        assert patience == opencode_cases.LIMITS.patience_seconds
        assert seat._startup_input_bytes == opencode_cases.LIMITS.opening_bytes
        mocked_probe()
        store = post.Store(ship.runtime)
        order = store.new('order', 'ship', seat.name, 'Write the generated proof.')
        orders.append(order)
        with database(seat.record()) as conn:
            session(conn)
            user(conn, 'input', 'root', 20, post.delivered_forms(order)[0])
            assistant(conn, 'tool', 'input', 'root', 30, finish='tool-calls')
            part(conn, 'tool-part', 'tool', 'root', 31, {
                'type': 'tool', 'tool': 'bash',
                'state': {'status': 'completed', 'time': {'start': MS + 30, 'end': MS + 35}},
            })
            assistant(conn, 'answer', 'input', 'root', 50)
        clock[0] = AT + timedelta(milliseconds=40)
        store.new('report', seat.name, 'ship', 'Written.', re=order.id)
        return [SimpleNamespace(passed=True)]

    monkeypatch.setattr(opencode_cases, 'temporary_seat', temporary)
    monkeypatch.setattr(opencode_cases.check, 'probe', probe)
    monkeypatch.setattr(record_owner, 'pinned_reader', lambda seat, record: 'opencode')

    def run(day):
        return opencode.qualify_fixed(candidate.origin, candidate.scratch, candidate.release, 'fixed-task',
                                     qd='/synthetic/qd', now=day)

    assert run(TODAY) == 'deferred'
    assert run(TOMORROW) == 'passed'
    admitted = opencode.admitted(candidate.origin, candidate.release, 'fixed-task')
    assert set(admitted['cases']) == set(opencode_cases.CASES)
    mocked_probe.assert_called_once()
    assert not candidate.paths[0].exists()


def test_candidate_qualification_selects_its_artifact_in_the_disposable_only(candidate):
    from quarterdeck import ship

    origin = candidate.origin
    stable = origin.runtime / 'programs/stable'
    stable.mkdir(mode=0o700)
    executable = stable / 'opencode'
    executable.write_bytes(b'#!/bin/sh\nprintf "1.19.5\\n"\n')
    executable.chmod(0o500)
    digest = program_bundle.bundle_digest(stable, executable.relative_to(stable))
    declaration = origin.file.read_text().replace(f'runtime/programs/{candidate.pin.program_path}',
                                                  'runtime/programs/stable/opencode').replace(candidate.pin.sha256, digest)
    subscription = origin.folder / 'generated-subscription'
    subscription.mkdir()
    origin.file.write_text(declaration + f'''
[pools.generated-subscription]
provider = "openai"
config_dir = "{subscription}"
[programs.opencode.candidate]
path = "runtime/programs/{candidate.pin.program_path}"
sha256 = "{candidate.pin.sha256}"
''')
    candidate.origin = ship.load(origin.folder)
    paired_declaration = candidate.origin.file.read_bytes()

    def measure(case, copied, *args):
        assert copied.program_pins['opencode'].sha256 == candidate.pin.sha256
        assert copied.program_candidates['opencode'].sha256 == digest
        assert candidate.origin.program_pins['opencode'].sha256 == digest
        staged = copied.pool('generated-subscription').config_dir
        assert staged != subscription and staged.is_relative_to(copied.folder.parent) and staged.is_dir()
        return case.encode()

    assert qualify(candidate, TODAY, measure) == 'deferred'
    assert qualify(candidate, TOMORROW, measure) == 'passed'
    assert candidate.origin.file.read_bytes() == paired_declaration
    assert ship.load(origin.folder).program_pins['opencode'].sha256 == digest



def test_fixed_driver_qualifies_exact_stable_and_candidate_once_by_digest(candidate, monkeypatch):
    newer = generated_publisher('1.19.7')
    origin = candidate.origin
    next_day = TOMORROW + timedelta(days=1)
    opencode.poll(origin.runtime, fetch=newer.fetch, now=next_day)
    alternative, later = opencode.staged(origin.runtime)
    origin.file.write_text(origin.file.read_text() + f"""
[programs.opencode.candidate]
path = "runtime/programs/{alternative.program_path}"
sha256 = "{alternative.sha256}"
""")
    origin = load(origin.folder)
    declared = origin.file.read_bytes()
    pool, _ = opencode.check.check_pool(origin, OpenCodeHarness())
    measured = []
    from contextlib import contextmanager

    @contextmanager
    def generated_driver(copied, tmux, release, qd, env):
        assert copied.program_pins['opencode'].sha256 == release.bundle_digest
        assert copied.program_pins['opencode'].verified().is_file()
        assert opencode.check.check_pool(copied, OpenCodeHarness())[0] == pool
        assert disposable_lease.refusal(copied) is None
        measured.append(release)
        yield None, lambda name, *args: name.encode()

    monkeypatch.setattr(opencode_cases, 'driver', generated_driver)

    def run(release, name, day):
        return opencode.qualify_fixed(origin, candidate.scratch, release.bundle_digest, name,
                                     qd='/synthetic/qd', now=day)

    assert opencode.declared_release(origin, candidate.pin.sha256) == candidate.release
    assert opencode.declared_release(origin, alternative.sha256) == later
    assert run(candidate.release, 'stable', TODAY) == 'deferred'
    assert run(candidate.release, 'renamed', TODAY) == 'deferred'
    assert run(later, 'candidate', TODAY) == 'deferred'
    assert run(candidate.release, 'renamed', TOMORROW) == 'passed'
    assert run(candidate.release, 'stable', next_day) == 'passed'
    assert run(later, 'candidate', TOMORROW) == 'passed'
    assert measured == [candidate.release, later]
    assert opencode.admitted(origin, candidate.release, 'stable') is not None
    assert opencode.admitted(origin, later, 'candidate') is not None
    assert len(candidate.paths) == 2 and all(not path.exists() for path in candidate.paths)
    assert origin.file.read_bytes() == declared
    with pytest.raises(qualification.Held, match='not declared'):
        opencode.qualify_fixed(origin, candidate.scratch, '0' * 64, 'unknown', qd='/synthetic/qd', now=TODAY)


@pytest.mark.parametrize('legacy', [False, True])
def test_fixed_attempts_and_receipts_are_independent_between_contracts(candidate, monkeypatch, legacy):
    from contextlib import contextmanager

    measured = []

    @contextmanager
    def generated_driver(copied, tmux, release, qd, env):
        measured.append(release.contract)
        yield None, lambda name, *args: (release.contract + name).encode()

    monkeypatch.setattr(opencode_cases, 'driver', generated_driver)

    def run(name, when):
        return opencode.qualify_fixed(candidate.origin, candidate.scratch, candidate.pin.sha256, name,
                                     qd='/synthetic/qd', now=when)

    original = candidate.release
    assert run('first', TODAY) == 'deferred'
    assert run('first', TOMORROW) == 'passed'
    assert run('alias', TOMORROW) == 'passed'
    folder = candidate.origin.runtime / 'program-releases' / original.program
    old = folder / f'fixed-qualification-{qualification._fixed_key(original)}'
    if legacy:
        legacy_folder = folder / f'fixed-qualification-artifact-{original.bundle_digest}'
        old.rename(legacy_folder)
        old = legacy_folder
    old_bytes = (old / 'state.json').read_bytes()
    first_receipt = opencode.admitted(candidate.origin, original, 'readback')
    assert first_receipt is not None

    with monkeypatch.context() as updated:
        updated.setattr(opencode_cases, 'LIMITS', replace(opencode_cases.LIMITS, order_bytes=1536))
        changed = opencode.declared_release(candidate.origin, original.bundle_digest)
        assert changed.contract != original.contract and changed.bundle_digest == original.bundle_digest
        assert run('first', TODAY) == 'deferred'
        assert run('second-contract', TODAY) == 'deferred'
        assert run('second-contract', TOMORROW) == 'passed'
        assert run('another-alias', TOMORROW + timedelta(days=1)) == 'passed'
        receipt = opencode.admitted(candidate.origin, changed, 'first')
        assert receipt is not None and receipt['cases'] != first_receipt['cases']
        assert (folder / f'fixed-qualification-{qualification._fixed_key(changed)}' / 'state.json').is_file()

    assert (old / 'state.json').read_bytes() == old_bytes
    assert opencode.admitted(candidate.origin, original, 'readback') == first_receipt
    assert run('after-contract-rollback', TOMORROW) == 'passed'
    assert measured == [original.contract, changed.contract]


def test_exact_publisher_evidence_for_an_existing_declared_stable(candidate):
    old = generated_publisher('1.19.5')
    folder = candidate.origin.runtime / 'programs/preexisting-stable'
    folder.mkdir(mode=0o700)
    entry = folder / 'opencode'
    entry.write_text('#!/bin/sh\n[ "$OPENCODE_DISABLE_AUTOUPDATE" = 1 ] || exit 7\nprintf "1.19.5\\n"\n')
    entry.chmod(0o500)
    digest = program_bundle.bundle_digest(folder, Path('opencode'))
    text = candidate.origin.file.read_text().replace(candidate.pin.program_path, 'preexisting-stable/opencode')
    candidate.origin.file.write_text(text.replace(candidate.pin.sha256, digest))
    origin = load(candidate.origin.folder)
    with pytest.raises(qualification.Held, match='publisher evidence'):
        opencode.declared_release(origin, digest)
    opencode.poll(origin.runtime, fetch=old.fetch, now=TOMORROW, version='1.19.5')
    assert not old.seen  # the latest look already consumed this day
    opencode.poll(origin.runtime, fetch=old.fetch, now=TOMORROW + timedelta(days=1), version='1.19.5')
    assert old.seen == [f'{opencode.RELEASE_API}/tags/v1.19.5', old.asset]
    release = opencode.declared_release(origin, digest)
    assert release.bundle_digest == digest and release.version == '1.19.5'
    assert opencode.staged(origin.runtime)[1] == candidate.release
