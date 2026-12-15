"""A whole qd down retires the transient 'lifecycle busy' note a concurrent recovery pass left, and nothing else.

Generated cases on a drydock ship (test_ship_server_recovery's fixture): a pass meets a seat's lifecycle claim while a
down holds it, then the down completes or does not; every other state and every uncertain or changed case is kept."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from quarterdeck import cli, lifecycle, seat as seatmod, server_recovery as recovery, servicectl, trusted_files
from quarterdeck.ship import ShipError

from .test_ship_server_recovery import launch, ship  # noqa: F401 (the fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
BUSY = 'captain lifecycle busy; waiting, no attempt used'


def busy_pass(case):
    """The concurrent pass: a down holds the captain's lifecycle claim while the service's pass reads the gone server."""
    launch(case.ship, 'captain')
    with lifecycle.claim(case.runtime, 'captain'):
        assert recovery.pass_once(case.service) == f'unknown: {BUSY}'
    assert recovery.status(case.runtime) == [f'ship server unknown: {BUSY}']


def complete_down(case, *names):
    for name in names or ('captain',):
        trusted_files.path(case.runtime, name, trusted_files.LAUNCH).unlink()


def saved(case):
    return recovery.state_path(case.runtime).read_bytes()


def test_a_complete_whole_down_retires_the_concurrent_passs_busy_note_alone(ship):  # noqa: F811
    busy_pass(ship)
    data = recovery.read(ship.runtime)
    data['held'] = ['worker-1 stays down: synthetic reason']
    recovery.save(ship.runtime, data)
    complete_down(ship)
    assert recovery.retire_after_down(ship.ship, ship.server) == BUSY
    after = recovery.read(ship.runtime)
    assert after['unknown'] is None and after['stopped'] is None
    assert after['attempts'] == data['attempts'] == [] and after['held'] == ['worker-1 stays down: synthetic reason']
    assert recovery.status(ship.runtime) == ['worker-1 stays down: synthetic reason'], 'the held seat is still said'


def test_after_retiring_a_second_retire_and_the_next_pass_change_nothing(ship):  # noqa: F811
    busy_pass(ship)
    complete_down(ship)
    assert recovery.retire_after_down(ship.ship, ship.server) == BUSY
    before = saved(ship)
    assert recovery.retire_after_down(ship.ship, ship.server) is None
    assert recovery.pass_once(ship.service) is None and saved(ship) == before


@pytest.mark.parametrize('left', ['captain', 'worker-1', 'old-seat-yarrow'])
def test_an_incomplete_down_keeps_the_note(ship, left):  # noqa: F811
    busy_pass(ship)
    complete_down(ship)
    launch(ship.ship, left)  # a declared seat's launch left, or an undeclared seat's
    before = saved(ship)
    assert recovery.retire_after_down(ship.ship, ship.server) is None and saved(ship) == before


def test_a_seat_held_by_a_down_still_finishing_keeps_the_note(ship, monkeypatch):  # noqa: F811
    busy_pass(ship)
    complete_down(ship)
    monkeypatch.setattr(recovery, 'down_hold',
                        lambda seat: 'worker-1 stays down: synthetic' if seat.name == 'worker-1' else None)
    before = saved(ship)
    assert recovery.retire_after_down(ship.ship, ship.server) is None and saved(ship) == before


@pytest.mark.parametrize('reason', ['captain old launch process is not proved gone', 'captain launch unreadable',
                                    'the ship server socket is unreadable: synthetic',
                                    'old-seat-yarrow lifecycle busy; waiting, no attempt used',
                                    'captain lifecycle busy; waiting, no attempt used; and more',
                                    'Captain lifecycle busy', ''])
def test_every_other_unknown_reason_is_kept(ship, reason):  # noqa: F811
    recovery.save(ship.runtime, dict(format=recovery.FORMAT, attempts=[], stopped=None, unknown=reason or None,
                                     held=[]))
    before = saved(ship)
    assert recovery.retire_after_down(ship.ship, ship.server) is None and saved(ship) == before


def test_a_stopped_recovery_and_its_attempts_are_kept(ship):  # noqa: F811
    attempts = [dict(at='2026-12-15T10:00:00+00:00', outcome='failed: synthetic', seats=['captain'])]
    recovery.save(ship.runtime, dict(format=recovery.FORMAT, attempts=attempts, stopped='recovery failed: synthetic',
                                     unknown=BUSY, held=['worker-1 stays down: synthetic']))
    before = saved(ship)
    assert recovery.retire_after_down(ship.ship, ship.server) is None and saved(ship) == before
    assert recovery.status(ship.runtime)[0].startswith('ship server gone: recovery stopped')


def test_a_running_service_keeps_the_note(ship, monkeypatch):  # noqa: F811
    busy_pass(ship)
    complete_down(ship)
    monkeypatch.setattr(servicectl, 'TAKE_SECONDS', 0.05)
    before = saved(ship)
    with servicectl.acquire_lock(ship.runtime):  # a new service owns the ship: its own pass settles it
        assert recovery.retire_after_down(ship.ship, ship.server) is None
    assert saved(ship) == before


@pytest.mark.parametrize('name', ['captain', 'worker-1'])
def test_a_seat_transition_in_flight_keeps_the_note(ship, name):  # noqa: F811
    busy_pass(ship)
    complete_down(ship)
    before = saved(ship)
    with lifecycle.claim(ship.runtime, name):  # another up or down of a seat is running
        assert recovery.retire_after_down(ship.ship, ship.server) is None
    assert saved(ship) == before


@pytest.mark.parametrize('content', ['{', '{"format": 2}', '[]', '{"format": 1, "attempts": "none"}'])
def test_an_unreadable_state_is_kept_as_it_is(ship, content):  # noqa: F811
    path = recovery.state_path(ship.runtime)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    assert recovery.retire_after_down(ship.ship, ship.server) is None and path.read_text() == content


def test_no_state_writes_nothing(ship):  # noqa: F811
    assert recovery.retire_after_down(ship.ship, ship.server) is None
    assert not recovery.state_path(ship.runtime).exists()


def down_command(monkeypatch, *, seat=None, fail=None):
    calls = []
    fake = SimpleNamespace(runtime='synthetic-runtime', folder=SimpleNamespace(name='synthetic'))
    monkeypatch.setattr(cli, 'load_ship', lambda args: fake)
    monkeypatch.setattr('quarterdeck.scratch_teardown.bound_root', lambda ship: None)
    monkeypatch.setattr(cli.relaunch_intent, 'clear_all', lambda *a, **k: calls.append('clear'))
    monkeypatch.setattr(cli.relaunch_intent, 'clear', lambda *a, **k: calls.append('clear one'))
    monkeypatch.setattr(cli, 'caller_of', lambda ship: 'synthetic')
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: SimpleNamespace(legacy=False))

    def bring_down(ship, tmux):
        calls.append('down')
        if fail == 'down':
            raise ShipError('synthetic: a seat did not end')
        return ['seats down']

    def stop(runtime):
        calls.append('stop')
        if fail == 'stop':
            raise ShipError('synthetic: the service did not stop')
        return 'service stopped'
    monkeypatch.setattr(seatmod, 'bring_down', bring_down)
    monkeypatch.setattr(cli.service, 'stop', stop)
    monkeypatch.setattr(recovery, 'retire_after_down', lambda ship, tmux: calls.append('retire'))
    monkeypatch.setattr(cli, 'seat_of', lambda ship, name: SimpleNamespace(down=lambda: calls.append('seat down')))
    monkeypatch.setattr(seatmod, 'is_leftover', lambda ship, name: False)
    monkeypatch.setattr(seatmod, 'is_check_scratch', lambda ship, name: False)
    return calls


def test_the_whole_down_retires_only_after_every_seat_and_the_service_are_down(monkeypatch):
    calls = down_command(monkeypatch)
    assert cli.cmd_down(SimpleNamespace(seat=None)) == ['seats down', 'service stopped'], 'no new words'
    assert calls == ['clear', 'down', 'stop', 'retire']


@pytest.mark.parametrize('fail', ['down', 'stop'])
def test_a_failed_whole_down_retires_nothing(monkeypatch, fail):
    calls = down_command(monkeypatch, fail=fail)
    with pytest.raises(ShipError):
        cli.cmd_down(SimpleNamespace(seat=None))
    assert 'retire' not in calls


def test_a_single_seats_down_retires_nothing(monkeypatch):
    calls = down_command(monkeypatch)
    cli.cmd_down(SimpleNamespace(seat='captain'))
    assert calls == ['clear one', 'seat down']
