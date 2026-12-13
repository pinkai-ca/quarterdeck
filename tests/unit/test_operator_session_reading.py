"""The commands taken from an operator shell alone read the caller as the reviewed retry's operator branch does
(retry_caller.operator_only): no QD_SEAT and no seat's session is the operator; anything else is a seat, refused
before the command does anything. A seat's process with QD_SEAT unset gains nothing.

The session this process runs in is given, as post_sender.seat_session reads it; that reading is post_sender's own,
tested there."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import cli, post_sender, program_rollout, tended_access
from quarterdeck.harness import release_sources
from quarterdeck.ship import ShipError

FOLDER = Path('/synthetic/ship')
SEAT = 'worker'

COMMANDS = {
    'release-move': (['release-move', SEAT, 'candidate', 'proof'], cli.cmd_release_move,
                     'release moves are requested from an operator shell'),
    'release-catch-up': (['release-catch-up', SEAT, 'proof'], cli.cmd_release_move,
                         'release moves are requested from an operator shell'),
    'release-qualify-route': (['release-qualify-route', SEAT, 'pool', 'proof'], cli.cmd_release_qualify_route,
                              'release route qualification is requested from an operator shell'),
    'release-qualify-authorized': (['release-qualify-authorized', 'synthetic', 'v1', 'a' * 64],
                                   cli.cmd_release_qualify_authorized,
                                   'an authorized release is qualified from an operator shell'),
    'release-unfreeze': (['release-unfreeze', 'synthetic', 'proof', 'reason'], cli.cmd_release_review,
                         'release waves are reviewed from an operator shell'),
    'release-supersede': (['release-supersede', 'synthetic', 'proof', 'reason'], cli.cmd_release_review,
                          'release waves are reviewed from an operator shell'),
}


@pytest.fixture
def world(monkeypatch):
    """Each command's own work replaced by a mark, the ship by a stand-in, and the session this process runs in
    given; returns (acts, runs_in)."""
    acts = []
    ship = SimpleNamespace(folder=FOLDER, runtime=FOLDER / 'runtime', seat=lambda name: None, seats={SEAT: None})
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli, 'seat_of', lambda ship, name: name)
    monkeypatch.setattr(cli.service, 'request', lambda runtime, verb, **kw: acts.append(verb) or 'done')
    monkeypatch.setattr(program_rollout, 'qualify_route', lambda *a: acts.append('route') or 'done')
    row = dict(path='synthetic', bundle_digest='b' * 64, version='v1', target='synthetic', archive_sha256='a' * 64)
    result = dict(state='consumed', outcome='passed', candidate=row, consumed_at='then')
    source = SimpleNamespace(Refused=type('Refused', (Exception,), {}), Held=type('Held', (Exception,), {}),
                             DISPLAY_NAME='Synthetic', qualify_authorized=lambda *a: acts.append('authorized') or result)
    monkeypatch.setattr(release_sources, 'authorized', lambda program: source)
    monkeypatch.setattr(tended_access, '_actor', None)
    session = [None]
    monkeypatch.setattr(post_sender, 'seat_session', lambda ship, **_: session[0])

    def runs_in(seat, *, qd_seat):
        session[0] = None if seat is None else post_sender.SeatSession(FOLDER, seat, '%9', 4242)
        if qd_seat:
            monkeypatch.setenv('QD_SEAT', seat or SEAT)
        else:
            monkeypatch.delenv('QD_SEAT', raising=False)
    return acts, runs_in


def run(name):
    words, command, _ = COMMANDS[name]
    return command(cli.build_parser().parse_args(words))


@pytest.mark.parametrize('name', COMMANDS)
def test_an_operator_shell_is_admitted(world, name):
    acts, runs_in = world
    runs_in(None, qd_seat=False)
    assert run(name) and len(acts) == 1


@pytest.mark.parametrize('name', COMMANDS)
def test_a_seat_in_its_session_is_refused(world, name):
    acts, runs_in = world
    runs_in(SEAT, qd_seat=True)
    with pytest.raises(ShipError, match=COMMANDS[name][2]):
        run(name)
    assert acts == []


@pytest.mark.parametrize('name', COMMANDS)
def test_qd_seat_alone_is_refused(world, name):
    acts, runs_in = world
    runs_in(None, qd_seat=True)
    with pytest.raises(ShipError, match=COMMANDS[name][2]):
        run(name)
    assert acts == []


@pytest.mark.parametrize('name', COMMANDS)
def test_a_seats_process_with_qd_seat_unset_is_refused(world, name):
    acts, runs_in = world
    runs_in(SEAT, qd_seat=False)
    with pytest.raises(ShipError, match=COMMANDS[name][2]) as refused:
        run(name)
    assert f"this process runs in seat {SEAT}'s session" in str(refused.value)
    assert acts == []


@pytest.mark.parametrize('name', COMMANDS)
def test_a_tended_ships_actor_is_refused(world, name, monkeypatch):
    acts, runs_in = world
    runs_in(None, qd_seat=False)
    monkeypatch.setattr(tended_access, '_actor', 'una@enterprise')
    with pytest.raises(ShipError, match=COMMANDS[name][2]):
        run(name)
    assert acts == []


def test_the_first_officer_gains_nothing_here(world, monkeypatch):
    """Who else each command admits stays as it was: nobody. The retry's first officer is not added."""
    acts, runs_in = world
    runs_in('una', qd_seat=False)
    for name in COMMANDS:
        with pytest.raises(ShipError, match=COMMANDS[name][2]):
            run(name)
    assert acts == []
