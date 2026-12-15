"""Launch observations from generated executables, with no native program or tmux server."""

from dataclasses import replace
import os
from types import SimpleNamespace

import pytest

from quarterdeck import check, harness, start_gate, version_reading
from quarterdeck.seat import Seat, temporary_seat
from quarterdeck.tmux import Pane

from .test_claude_program_pin import executable, machines  # noqa: F401 -- shared stand-in install fixture
from .test_grok_program_pin import pinned  # noqa: F401 -- shared stand-in Grok install fixture


@pytest.fixture
def simulated_launch(monkeypatch):
    sessions = set()
    tmux = SimpleNamespace(
        pane=lambda ident: None,
        has_session=lambda name: name in sessions,
        new_session=lambda name, **kwargs: sessions.add(name) or name,
        kill_session_id=sessions.discard,
        status_line=lambda *args: None,
        session_label=lambda session, owner: False,
    )

    def open_window(self, argv, env, path, attempt=None):
        return Pane('%1', 'Synthetic', self.name, os.getpid(), 100, 25, False, False, None)

    def down(self):
        (self.trusted / 'launch.json').unlink(missing_ok=True)

    monkeypatch.setattr(Seat, '_open_window', open_window)
    monkeypatch.setattr(Seat, '_path', lambda self: os.environ['PATH'])
    monkeypatch.setattr(Seat, '_survives', lambda *args: None)
    monkeypatch.setattr(Seat, 'down', down)
    return tmux


def test_throwaway_does_not_label_the_pin_with_a_bare_path_version(machines, simulated_launch):
    _, ship, program, _ = machines
    path_version = harness.get('claude').version()
    assert path_version == '9.9.9'
    spec = replace(ship.seat('example'), name='throwaway', session='throwaway')

    with temporary_seat(ship, simulated_launch, spec, [], 'generated check',
                        installed_version=path_version) as seat:
        proof = seat.up(resume=False)
        launched = seat.launched()
        assert launched.argv[0] == str(program)
        assert launched.version == '1.2.3'
        assert 'claude 1.2.3' in proof


def test_unreadable_version_of_a_changed_path_selection_is_unknown(machines, simulated_launch, monkeypatch, tmp_path):
    ship, _, _, _ = machines
    other = tmp_path / 'other'
    other.mkdir()
    program = other / 'claude'
    program.write_text('#!/bin/sh\nexit 1\n')
    program.chmod(0o700)
    seat = Seat(ship, ship.seat('example'), simulated_launch)

    observe = seat._observe_selection

    def after_probe():
        observation = observe()
        assert observation[0].version == '9.9.9'
        monkeypatch.setattr(seat, '_path', lambda: f"{other}{os.pathsep}{os.environ['PATH']}")
        return observation

    monkeypatch.setattr(seat, '_observe_selection', after_probe)
    proof = seat.up(resume=False)
    assert seat.launched().version is None
    assert 'claude unknown' in proof


def test_unpinned_grok_symlink_uses_the_resolved_files_version(pinned, simulated_launch, monkeypatch):
    ship, _, _ = pinned
    ship = replace(ship, program_pins={})
    entry = ship.folder / 'bin/grok'
    program = entry.with_name('grok-8.6.5-linux-x86_64')
    program.write_text('#!/bin/sh\n[ "$GROK_DISABLE_AUTOUPDATER" = 1 ] || exit 1\nprintf "8.6.5\\n"\n')
    program.chmod(0o700)
    entry.unlink()
    entry.symlink_to(program.name)
    seat = Seat(ship, ship.seat('example'), simulated_launch)

    proof = seat.up(resume=False)

    assert seat.launched().argv[0] == str(entry)
    assert seat.launched().version == '8.6.5'
    assert 'grok 8.6.5' in proof

    # A check on a freshly established ship needs a private version home too.
    (ship.runtime / '.git').rmdir()
    monkeypatch.setattr(Seat, '_path', lambda self: check.seat_program_path(self.ship, self.harness))

    def probe(_ship, seat, orders, **kwargs):
        seat.up(resume=False)
        assert seat.launched().version == '8.6.5'
        return [check.ProbeCheck('generated task', True)]

    monkeypatch.setattr(check, 'probe', probe)
    rows = check.check(ship, 'grok', simulated_launch, minimal=True)
    assert all(row.passed for row in rows)
    assert (ship.runtime / '.git').is_dir()


def test_check_cannot_qualify_a_replacement_even_if_it_prints_the_same_version(
        machines, simulated_launch, monkeypatch):
    ship, _, _, _ = machines
    program = ship.folder.parent / 'bin/claude'

    def replace_before_start(_ship, seat, orders, **kwargs):
        replacement = program.with_suffix('.new')
        executable(replacement, '9.9.9', 0o700)
        replacement.replace(program)
        seat.up(resume=False)
        pytest.fail('the replacement must not start on the earlier observation')

    monkeypatch.setattr(Seat, '_path', lambda self: check.seat_program_path(self.ship, self.harness))
    monkeypatch.setattr(check, 'probe', replace_before_start)
    rows = check.check(ship, 'claude', simulated_launch, minimal=True)
    assert any(row.name == 'launch version' and not row.passed for row in rows)
    assert not (ship.runtime / 'proven').exists()


@pytest.mark.parametrize('changed', (False, True))
def test_start_gate_rechecks_the_observed_file(tmp_path, monkeypatch, changed):
    program = tmp_path / 'claude'
    executable(program, '1.2.3', 0o700)
    path = str(tmp_path)
    observation = version_reading.observe(
        lambda: harness.get('claude').version(), path, tmp_path)
    assert observation.version == '1.2.3'
    evidence = observation.guard('claude', path, tmp_path)
    assert evidence is not None
    if changed:
        replacement = tmp_path / 'replacement'
        executable(replacement, '1.2.3', 0o700)
        replacement.replace(program)

    from quarterdeck.seat import gate_command

    (tmp_path / 'command').write_bytes(gate_command(['ordinary-stand-in'], jailed=True, executable=evidence))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(start_gate, '_decision', lambda folder: {'word': 'go'})
    monkeypatch.setattr(start_gate, '_goes', lambda folder, made: True)
    launched = []
    monkeypatch.setattr(start_gate.os, 'execvp', lambda file, words: launched.append(file))

    assert start_gate.main([str(tmp_path)]) == (126 if changed else 127)
    assert launched == ([] if changed else ['ordinary-stand-in'])
