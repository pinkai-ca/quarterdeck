"""Antigravity's updater setting as seen by the child on each invocation path."""

from dataclasses import replace
import json
from pathlib import Path
import sys

import pytest

from quarterdeck import check, doctor, program_bundle, quota
from quarterdeck.drill import Check
from quarterdeck.harness import antigravity
from quarterdeck.harness.antigravity_program import AntigravityProgram, PinnedAntigravity
from quarterdeck.seat import Seat
from quarterdeck.service import Service
from quarterdeck.ship import Pool, ProgramPin, SeatSpec, Session, Ship, program_adapter

from .waiting import wait_for


def fake_text(log):
    return f'''#!{sys.executable}
import json
import os
import signal
import sys

args = sys.argv[1:]
with open({str(log)!r}, 'a') as out:
    print(json.dumps([args, os.environ.get('AGY_CLI_DISABLE_AUTO_UPDATE')]), file=out)
if args == ['--version']:
    print('Antigravity 1.5.18', file=sys.stderr)
elif args == ['-p', '/usage', '--output-format', 'json']:
    print('{{}}')
else:
    signal.pause()
'''


def read_calls(log, *, settled=True):
    """The calls a fake recorded. Settled, the log is read whole, as after a call that has returned. While a
    launched fake may still be writing (not settled), a missing log or an unended last line is not yet written,
    and only the ended lines are read; every ended line must parse."""
    if not log.exists():
        return []
    text = log.read_text()
    if not settled and not text.endswith('\n'):
        text = text[:text.rfind('\n') + 1]
    return [json.loads(line) for line in text.splitlines()]


@pytest.fixture
def fake_agy(tmp_path, monkeypatch, no_real_antigravity_usage):
    log = tmp_path / 'agy.jsonl'
    program = tmp_path / 'agy'
    program.write_text(fake_text(log))
    program.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path), prepend=':')
    monkeypatch.setenv('AGY_CLI_DISABLE_AUTO_UPDATE', 'false')
    monkeypatch.setattr(antigravity, 'STATE_DIR', tmp_path / 'empty-state')
    # Enable real adapter code in place of the suite's no-real-usage stub.
    monkeypatch.setattr(AntigravityProgram, '_default_usage', no_real_antigravity_usage)

    def calls(*, settled=True):
        if settled:
            return [json.loads(line) for line in log.read_text().splitlines()]
        return read_calls(log, settled=False)

    return calls


@pytest.fixture
def google_ship(tmp_path):
    spec = SeatSpec('worker', 'crew', 'worker', 'antigravity', ('google',), cwd=tmp_path)
    return Ship(tmp_path, 'synthetic', 'operator', tmp_path, {'google': Pool('google', 'google')},
                {'crew': Session('crew', 'Synthetic')}, {spec.name: spec}, code='checkout')


def test_version_forces_updater_off(fake_agy):
    assert antigravity.AntigravityHarness().version() == '1.5.18'
    assert fake_agy() == [[['--version'], 'true']]


def test_doctor_forces_updater_off(fake_agy, google_ship, synthetic_disk_room):
    row = next(row for row in doctor.checks(google_ship) if row.name == 'program antigravity')
    assert row.passed and row.detail.startswith('agy 1.5.18')
    assert fake_agy() == [[['--version'], 'true']]


def test_check_forces_updater_off(fake_agy, google_ship, tmux, monkeypatch):
    def launch_only(ship, seat, orders):
        assert check._probe_launch(seat, []) is not None
        await_launch(fake_agy)  # while the seat is up: the check's teardown ends its session when this returns
        return [Check('synthetic launch', True)]

    monkeypatch.setattr(check, 'probe', launch_only)
    installed, *_ = check.check(google_ship, 'antigravity', tmux)
    assert installed.passed and installed.detail.startswith('antigravity 1.5.18')
    assert_launch_calls(fake_agy())


def test_background_usage_forces_updater_off(fake_agy, google_ship, tmux):
    service = Service(replace(google_ship, seats={}), tmux)
    try:
        service.usage_pending = True
        service.refresh_usage()
    finally:
        service.ledger.close()
    assert fake_agy() == [[['-p', '/usage', '--output-format', 'json'], 'true']]


def test_seat_launch_forces_updater_off(fake_agy, google_ship, tmux):
    seat = Seat(google_ship, google_ship.seats['worker'], tmux)
    seat.up(resume=False)
    await_launch(fake_agy)
    assert_launch_calls(fake_agy())


def await_launch(fake_agy, seconds=30.0):
    """seat.up() returns once the pane is started, before the fake has run: wait until it has recorded a call other
    than the version probe, and fail with the calls it had recorded when the bound passes."""
    seen = []

    def launched():
        seen[:] = [fake_agy(settled=False)]
        return any(args != ['--version'] for args, _ in seen[0])

    try:
        wait_for(launched, seconds)
    except AssertionError as error:
        raise AssertionError(f'the fake recorded no launch within {seconds:g} s; it had recorded: '
                             f'{seen[0] if seen else "nothing read"}') from error


def assert_launch_calls(calls):
    version, launch = calls
    assert version == [['--version'], 'true']
    argv, updater = launch
    assert updater == 'true'
    permissions, settings, path, opening, brief = argv
    assert (permissions, settings, opening) == ('--dangerously-skip-permissions', '--settings', '--prompt-interactive')
    assert Path(path).name == 'settings.json' and brief


# -- the same paths with a declared bundle: each runs the verified copy, and the PATH's agy never runs --------------

BUNDLE = 'antigravity-1.5.18-' + 'a' * 64
USAGE = ['-p', '/usage', '--output-format', 'json']


def bundle(folder, name=BUNDLE, *, entry='antigravity'):
    """A generated read-only bundle holding one fake at its root; the pin as ship.toml would declare it, and its log."""
    programs = folder / 'runtime' / 'programs'
    root = programs / name
    root.mkdir(mode=0o700, parents=True)
    programs.chmod(0o700)
    log = folder / f'{name}.jsonl'
    (root / entry).write_text(fake_text(log))
    (root / entry).chmod(0o500)
    digest = program_bundle.bundle_digest(root, Path(entry))
    root.chmod(0o500)
    return ProgramPin('antigravity', root / entry, digest, root), log


@pytest.fixture
def pinned_ship(fake_agy, google_ship, tmp_path):
    pin, log = bundle(tmp_path)
    return replace(google_ship, program_pins={'antigravity': pin}), log


def assert_pinned_launch(calls):
    assert calls and all(updater == 'true' for _, updater in calls)
    assert all(args == ['--version'] for args, _ in calls[:-1])
    argv, _ = calls[-1]
    permissions, settings, path, opening, brief = argv
    assert (permissions, settings, opening) == ('--dangerously-skip-permissions', '--settings', '--prompt-interactive')
    assert Path(path).name == 'settings.json' and brief


def await_pinned_launch(log, seconds=30.0):
    seen = []

    def launched():
        seen[:] = [read_calls(log, settled=False)]
        return any(args != ['--version'] for args, _ in seen[0])

    try:
        wait_for(launched, seconds)
    except AssertionError as error:
        raise AssertionError(f'the pinned fake recorded no launch within {seconds:g} s; it had recorded: '
                             f'{seen[0] if seen else "nothing read"}') from error


def test_pinned_version_runs_the_bundle_with_updater_off(fake_agy, pinned_ship, tmp_path):
    ship, log = pinned_ship
    adapter = program_adapter(ship, antigravity.AntigravityHarness())
    assert type(adapter) is PinnedAntigravity and adapter.version() == '1.5.18'
    assert read_calls(log) == [[['--version'], 'true']]
    assert read_calls(tmp_path / 'agy.jsonl') == []


def test_pinned_doctor_runs_the_bundle_with_updater_off(fake_agy, pinned_ship, synthetic_disk_room, tmp_path):
    ship, log = pinned_ship
    row = next(row for row in doctor.checks(ship) if row.name == 'program antigravity')
    assert row.passed and '1.5.18' in row.detail
    assert read_calls(log) == [[['--version'], 'true']]
    assert read_calls(tmp_path / 'agy.jsonl') == []


def test_pinned_check_runs_the_bundle_with_updater_off(fake_agy, pinned_ship, tmux, monkeypatch, tmp_path):
    ship, log = pinned_ship

    def launch_only(ship, seat, orders):
        assert check._probe_launch(seat, []) is not None
        await_pinned_launch(log)
        return [Check('synthetic launch', True)]

    monkeypatch.setattr(check, 'probe', launch_only)
    installed, *_ = check.check(ship, 'antigravity', tmux)
    pin = ship.program_pins['antigravity']
    assert installed.passed and installed.detail.startswith('antigravity 1.5.18') and f'runs {pin.path}' in installed.detail
    assert_pinned_launch(read_calls(log))
    assert read_calls(tmp_path / 'agy.jsonl') == []


def test_pinned_seat_launch_runs_the_bundle_with_updater_off(fake_agy, pinned_ship, tmux, tmp_path):
    ship, log = pinned_ship
    seat = Seat(ship, ship.seats['worker'], tmux)
    seat.up(resume=False)
    await_pinned_launch(log)
    assert_pinned_launch(read_calls(log))
    assert read_calls(tmp_path / 'agy.jsonl') == []


def background_read(ship, tmux):
    service = Service(replace(ship, seats={}), tmux)
    try:
        service.usage_pending = True
        service.refresh_usage()
    finally:
        service.ledger.close()


def test_pinned_background_usage_runs_the_bundle_with_updater_off(fake_agy, pinned_ship, tmux, tmp_path):
    ship, log = pinned_ship
    background_read(ship, tmux)
    assert read_calls(log) == [[USAGE, 'true']]
    assert read_calls(tmp_path / 'agy.jsonl') == []


@pytest.mark.parametrize('fault', ['digest', 'entry'])
def test_an_unusable_declared_pin_reads_no_usage_and_never_the_path(fake_agy, google_ship, tmux, tmp_path, fault):
    if fault == 'digest':
        pin, log = bundle(tmp_path)
        pin = replace(pin, sha256='c' * 64)  # the bundle no longer matches its declaration
    else:
        pin, log = bundle(tmp_path, entry='agy')  # not the measured member: the adapter refuses the pin itself
    background_read(replace(google_ship, program_pins={'antigravity': pin}), tmux)
    assert read_calls(log) == [] and read_calls(tmp_path / 'agy.jsonl') == []


def test_a_reading_keeps_the_pin_its_reader_carries(fake_agy, google_ship, tmux, tmp_path):
    """A live seat's reader on a rollout candidate keeps the candidate; the ship's default is not put over it."""
    default, default_log = bundle(tmp_path)
    candidate, candidate_log = bundle(tmp_path, 'antigravity-1.5.19-' + 'b' * 64)
    ship = replace(google_ship, seats={}, program_pins={'antigravity': default})
    service = Service(ship, tmux)
    try:
        usage = quota.read_usage(service, ship.pools['google'], PinnedAntigravity(candidate))
    finally:
        service.ledger.close()
    assert usage is not None
    assert read_calls(candidate_log) == [[USAGE, 'true']]
    assert read_calls(default_log) == [] and read_calls(tmp_path / 'agy.jsonl') == []
