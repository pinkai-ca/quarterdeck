"""Generated artifacts and ship declarations, with no native provider calls."""

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import check, endpoint_relay, key_launch, keyfile, program_bundle, sandbox, seat, ship, tended_pins
from quarterdeck.drill import Check
from quarterdeck.endpoint import Choice
from quarterdeck.harness.opencode import OpenCodeHarness
from tests.unit.test_opencode_fresh_record import FreshDatabase


ENTRY = Path('bin/opencode')
DECLARATION = '''[ship]
name = "generated"

[pools.local]
provider = "local"
endpoint = "http://127.0.0.1:9/v1"

[sessions.crew]

[seats.worker]
session = "crew"
harness = "opencode"
pool = "local"
model = "generated-model"
'''


def declare(folder, digest=''):
    folder.mkdir(exist_ok=True)
    suffix = (f'\n[programs.opencode]\npath = "runtime/programs/generated-release/{ENTRY}"\n'
              f'sha256 = "{digest}"\n') if digest else ''
    (folder / 'ship.toml').write_text(DECLARATION + suffix)
    return ship.load(folder)


def write(path, text, mode):
    path.write_text(text)
    path.chmod(mode)


@pytest.fixture
def bundle(tmp_path):
    folder = tmp_path / 'origin'
    root = folder / 'runtime/programs/generated-release'
    for directory in (root, root / 'bin', root / 'share', root / 'empty'):
        directory.mkdir(mode=0o700, parents=True)
    root.parent.chmod(0o700)
    write(root / ENTRY, '#!/bin/sh\n[ "$OPENCODE_DISABLE_AUTOUPDATE" = 1 ] || exit 7\n'
                        'exec generated-release-version\n', 0o500)
    write(root / 'bin/generated-release-version', '#!/bin/sh\ncat "$(dirname "$0")/../share/version"\n', 0o500)
    write(root / 'share/version', '1.19.6\n', 0o400)
    digest = program_bundle.bundle_digest(root, ENTRY)
    origin = declare(folder, digest)
    return origin, origin.program_pins['opencode']


def test_verified_bundle_selects_the_same_entry_and_companions_on_a_disposable(bundle, tmp_path, monkeypatch):
    origin, original = bundle
    copied = declare(tmp_path / 'disposable', original.sha256)
    selected = copied.program_pins['opencode']
    ship.stage_program_pin(origin, copied, 'opencode')
    assert ship.program_adapter(copied, OpenCodeHarness()).version() == '1.19.6'
    assert selected.verified() == selected.bundle / ENTRY
    assert selected.bundle.joinpath('share/version').read_bytes() == b'1.19.6\n'
    assert selected.bundle.joinpath('empty').is_dir()
    assert selected.path.stat().st_ino != original.path.stat().st_ino
    before = selected.path.stat().st_ino
    ship.stage_program_pin(origin, copied, 'opencode')
    assert selected.path.stat().st_ino == before

    home = copied.runtime / 'seats/worker/home'
    home.mkdir(parents=True)
    Choice('local', 'generated-model', 32768, 2048).write(home)
    adapter = ship.program_adapter(copied, OpenCodeHarness())
    spec, pool = copied.seat('worker'), copied.pool('local')
    launched = adapter.launch(spec, pool, home, home / 'brief.md', None, None)
    assert launched.argv[0] == str(selected.path)
    assert launched.env['OPENCODE_DISABLE_AUTOUPDATE'] == '1'
    database = FreshDatabase(home / 'data-001/opencode/opencode.db')
    try:
        database.start()
        database.stop()
    finally:
        database.close()
    resumed = adapter.launch(spec, pool, home, home / 'brief.md', 'session-fresh', None)
    assert resumed.argv[0] == launched.argv[0]
    assert resumed.argv[-2:] == ('--session', 'session-fresh')
    assert resumed.env['XDG_DATA_HOME'] == str(home / 'data-001')

    # The one layout both the version probe and the launch read (seat._program_path_layout): the ship's commands, then
    # the caller's PATH. The stand-in fixes it, so only the bundle's companions are this test's to place.
    layout = Path('/source'), Path('/ship/bin'), '/ship/bin:/host/bin'
    monkeypatch.setattr(seat, '_program_path_layout', lambda *a, **k: layout)
    standin = Mock(harness=adapter, ship=copied)
    assert seat.Seat._path(standin) == f'/ship/bin:{selected.path.parent}:/host/bin'


def test_changed_bundle_companion_refuses_selection_and_an_incomplete_copy_is_not_published(bundle, tmp_path):
    origin, original = bundle
    copied = declare(tmp_path / 'disposable', original.sha256)
    selected = copied.program_pins['opencode']
    data = original.bundle / 'share/version'
    data.chmod(0o600)
    write(data, '1.19.5\n', 0o400)
    with pytest.raises(ship.ProgramPinError, match='bundle SHA-256 does not match'):
        ship.program_adapter(origin, OpenCodeHarness()).selected_program()
    with pytest.raises(ship.ProgramPinError, match='bundle SHA-256 does not match'):
        ship.stage_program_pin(origin, copied, 'opencode')
    assert not selected.bundle.exists() and list(selected.bundle.parent.iterdir()) == []


@pytest.mark.parametrize('kind', ['unrelayed', 'relayed', 'keyed'])
def test_program_argv_round_trips_through_launch_builders(bundle, tmp_path, monkeypatch, kind):
    origin, pin = bundle
    workspace = tmp_path / 'generated workspace'
    operator_home = tmp_path / 'operator-home'
    seat_folder = origin.runtime / 'seats/worker'
    seat_home = seat_folder / 'home'
    for directory in (workspace, operator_home, seat_home):
        directory.mkdir(parents=True)

    pool = origin.pool('local')
    if kind == 'unrelayed':
        pool = replace(pool, endpoint=None)
    elif kind == 'keyed':
        pool = replace(pool, api_key='keys:generated')

    monkeypatch.setattr(sandbox, 'available', lambda: True)
    native = (str(pin.path), '--model', 'generated model', '--', '', 'café', '--clearenv')
    jail = sandbox.plan(origin, 'worker', seat_folder, seat_home, workspace, native[0], str(pin.path.parent),
                        home=operator_home, endpoint=pool.endpoint, pool=pool, synthetic=kind == 'unrelayed',
                        pinned_program=pin.bundle)
    command = sandbox.command(jail, list(native), {'GENERATED': '--'})
    assert command[3] == 'quarterdeck.jail_environment'
    assert ('quarterdeck.endpoint_relay' in command) is (kind != 'unrelayed')
    if kind == 'keyed':
        command = key_launch.command(origin.runtime / 'keys.toml', pool, keyfile.route('opencode', pool),
                                     native[0], command, home=seat_home, private=seat_folder / 'private',
                                     jailed=True)
        assert command[3] == key_launch.MODULE

    assert sandbox.program_argv(command) == native


def launch_words(entry, kind):
    interpreter = '/usr/bin/python3'
    program = [str(entry), '--generated-task']
    environment = [interpreter, '-I', '-m', 'quarterdeck.jail_environment', '--']
    jail = ['bwrap', '--clearenv', '--setenv', 'GENERATED', '--', '--die-with-parent', '--']
    inside = [interpreter, '-I', '-c', endpoint_relay.INSIDE,
              f'{endpoint_relay.INSIDE_FOLDER}/{endpoint_relay.SOCKET}', '1234', '--']
    relay = [interpreter, '-I', '-m', 'quarterdeck.endpoint_relay', '/generated/relay', '127.0.0.1', '5678', '', '--']
    if kind == 'direct':
        return program
    if kind == 'jail':
        return [*environment, *jail, *program]
    if kind == 'relay':
        return [*environment, *relay, *jail, *inside, *program]
    if kind == 'other':
        return [*environment, *relay, *jail, *inside, '/generated/other', str(entry)]
    if kind == 'unknown':
        return ['/generated/wrapper', '--', *program]
    if kind == 'malformed':
        return [*environment, *relay, 'bwrap', '--unknown', '--', *program]
    raise AssertionError(kind)


def check_recorded_command(origin, command, monkeypatch):
    saved = list(command)
    ran = SimpleNamespace(argv=command)
    wake = Mock(return_value=[Check('generated wake', True)])

    @contextmanager
    def temporary(ship, tmux, spec, orders, purpose, **options):
        yield SimpleNamespace(ship=ship, launched=lambda: ran, trusted=ship.runtime / 'generated', name=spec.name)

    monkeypatch.setattr(check, 'temporary_seat', temporary)
    monkeypatch.setattr(check, 'probe', lambda *args, **kwargs: [Check('generated task and turn', True)])
    monkeypatch.setattr(check, 'probe_wake', wake)
    checks = check.check(origin, 'opencode', SimpleNamespace())
    assert command == saved and ran.argv is command
    return checks, wake


@pytest.mark.parametrize(('kind', 'proved'), [
    ('direct', True), ('jail', True), ('relay', True), ('keyed', True),
    ('other', False), ('unknown', False), ('malformed', False),
])
def test_pinned_check_marks_only_the_recorded_executable(bundle, monkeypatch, kind, proved):
    origin, pin = bundle
    if kind == 'keyed':
        command = key_launch.command(origin.runtime / 'keys.toml', SimpleNamespace(api_key='keys:generated'),
                                     keyfile.Route(variable='GENERATED_KEY'), 'opencode',
                                     launch_words(pin.path, 'jail'), home=origin.runtime,
                                     private=origin.runtime, jailed=True)
    else:
        command = launch_words(pin.path, kind)
    checks, wake = check_recorded_command(origin, command, monkeypatch)
    assert next(row for row in checks if getattr(row, 'reason', None) == 'program').passed is proved
    assert wake.call_count == int(proved)
    marker = pin.proof(origin.runtime, '1.19.6')
    if proved:
        assert marker.read_text().splitlines()[1] == str(pin.path)
    else:
        assert not marker.exists()


def test_tended_ship_carries_the_exact_bundle_and_entry_declaration(bundle, tmp_path, monkeypatch):
    origin, pin = bundle
    peer = declare(tmp_path / 'peer')
    marker = pin.proof(origin.runtime, '1.19.6')
    assert not marker.exists()
    checks, _ = check_recorded_command(origin, launch_words(pin.path, 'relay'), monkeypatch)
    assert all(result.passed is not False for result in checks)
    assert marker.read_text().splitlines()[1] == str(pin.path)
    assert tended_pins.carry(origin, peer, quiet=lambda: None) == [
        dict(program='opencode', state='carried', version='1.19.6', reason=None),
    ]
    carried = ship.load(peer.folder).program_pins['opencode']
    assert carried == pin.for_ship(peer.folder)
    assert carried.verified().is_relative_to(peer.runtime)
    assert ship.program_adapter(ship.load(peer.folder), OpenCodeHarness()).version() == '1.19.6'


@pytest.mark.parametrize(('replan', 'verifications'), [(False, 2), (True, 3)])
def test_normal_up_hashes_the_full_bundle_and_status_hashes_none(bundle, monkeypatch, replan, verifications):
    from quarterdeck import carriage, endpoint, watch

    origin, pin = bundle
    origin.file.write_text(origin.file.read_text().replace('model = "generated-model"', 'model = "generated-model"\nsandbox = false'))
    origin = ship.load(origin.folder)
    window = Mock(side_effect=InterruptedError('generated window boundary'))
    terminal = SimpleNamespace(pane=lambda *args: None, launchable=lambda: None)
    hashed = Mock(wraps=program_bundle.bundle_digest)
    monkeypatch.setattr(program_bundle, 'bundle_digest', hashed)
    monkeypatch.setattr(endpoint, 'choose', lambda pool, model: Choice('local', model, 32768, 2048))
    monkeypatch.setattr(seat.Seat, '_open_window', window)
    monkeypatch.setattr(carriage, 'misfit', Mock(side_effect=['generated replan'] if replan else [None]))
    monkeypatch.setattr(seat.Seat, '_path', lambda self: f'{pin.path.parent}:/usr/bin:/bin')
    worker = seat.Seat(origin, origin.seat('worker'), terminal)
    with pytest.raises(InterruptedError, match='generated window boundary'):
        worker.up(resume=False)
    assert hashed.call_count == verifications
    assert window.call_args.args[0][0] == str(pin.path)

    hashed.reset_mock()
    watch.status_reading(origin, terminal)
    hashed.assert_not_called()
