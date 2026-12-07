"""Launch observations from generated executables, with no native program or tmux server."""

from dataclasses import replace
import os
from types import SimpleNamespace

import pytest

from quarterdeck import harness
from quarterdeck.seat import Seat, temporary_seat
from quarterdeck.tmux import Pane

from .test_claude_program_pin import machines  # noqa: F401 -- shared stand-in install fixture


@pytest.fixture
def simulated_launch(monkeypatch):
    sessions = set()
    tmux = SimpleNamespace(
        pane=lambda ident: None,
        has_session=lambda name: name in sessions,
        new_session=lambda name, **kwargs: sessions.add(name) or name,
        kill_session_id=sessions.discard,
        status_line=lambda *args: None,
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

    monkeypatch.setattr(seat, '_path', lambda: f"{other}{os.pathsep}{os.environ['PATH']}")

    proof = seat.up(resume=False)
    assert seat.launched().version is None
    assert 'claude unknown' in proof
