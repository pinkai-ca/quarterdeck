"""A whole qd down retires the transient 'lifecycle busy' note a concurrent recovery pass left, and nothing else.

Generated cases on a drydock ship (test_ship_server_recovery's fixture): a pass meets a seat's lifecycle claim while a
down holds it, then the down completes or does not; every other state and every uncertain or changed case is kept."""
from __future__ import annotations

import json
import os
from pathlib import Path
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


def busy_state(case, **fields):
    data = dict(format=recovery.FORMAT, attempts=[], stopped=None, unknown=BUSY, held=[])
    data.update(fields)
    path = recovery.state_path(case.runtime)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')
    return path.read_bytes()


@pytest.mark.parametrize('field, value', [('unknown', 1), ('unknown', True), ('unknown', ['captain']),
                                          ('unknown', {'seat': 'captain'}), ('unknown', 1.5),
                                          ('stopped', ''), ('stopped', 0), ('stopped', False), ('stopped', []),
                                          ('stopped', {})])
def test_a_malformed_note_or_stop_is_kept_without_raising(ship, field, value):  # noqa: F811
    before = busy_state(ship, **{field: value})
    assert recovery.retire_after_down(ship.ship, ship.server) is None and saved(ship) == before


@pytest.mark.parametrize('extra', [1, recovery.KEEP, recovery.KEEP + 3])
def test_a_retirement_leaves_a_long_history_untouched(ship, extra):  # noqa: F811
    attempts = [dict(at=f'2026-12-{day:02d}T10:00:00+00:00', outcome='recovered', seats=['captain'])
                for day in range(1, extra + 1)]
    busy_state(ship, attempts=attempts, held=['worker-1 stays down: synthetic'])
    assert recovery.retire_after_down(ship.ship, ship.server) == BUSY
    after = json.loads(saved(ship))
    assert after['attempts'] == attempts and after['held'] == ['worker-1 stays down: synthetic']
    assert after['unknown'] is None and after['stopped'] is None


def trusted(case):
    return case.runtime / 'trusted'


@pytest.mark.parametrize('case', ['dangling declared launch', 'unreadable declared folder', 'trusted is a file',
                                  'dangling undeclared launch', 'undeclared launch file', 'unreadable undeclared folder',
                                  'unreadable trusted folder'])
def test_an_inventory_that_is_not_strictly_empty_keeps_the_note(ship, case):  # noqa: F811
    before = busy_state(ship)
    folder = trusted(ship)
    folder.mkdir(parents=True, exist_ok=True)
    locked = None
    if case == 'dangling declared launch':
        (folder / 'captain').mkdir(exist_ok=True)
        (folder / 'captain' / 'launch.json').symlink_to(folder / 'captain' / 'gone')
    elif case == 'unreadable declared folder':
        (folder / 'captain').mkdir(exist_ok=True)
        locked = folder / 'captain'
    elif case == 'trusted is a file':
        os.rename(folder, ship.runtime / 'trusted-aside')
        folder.write_text('synthetic')
    elif case == 'dangling undeclared launch':
        (folder / 'old-seat-yarrow').mkdir()
        (folder / 'old-seat-yarrow' / 'launch.json').symlink_to(folder / 'gone')
    elif case == 'undeclared launch file':
        (folder / 'old-seat-yarrow').mkdir()
        (folder / 'old-seat-yarrow' / 'launch.json').write_text('{')
    elif case == 'unreadable undeclared folder':
        (folder / 'old-seat-yarrow').mkdir()
        locked = folder / 'old-seat-yarrow'
    else:
        locked = folder
    if locked is not None:
        locked.chmod(0)
    try:
        assert recovery._no_launch_left(ship.ship) is False
        assert recovery.retire_after_down(ship.ship, ship.server) is None
    finally:
        if locked is not None:
            locked.chmod(0o700)
    assert saved(ship) == before


def test_a_plain_file_among_the_seat_folders_is_no_launch(ship):  # noqa: F811
    busy_state(ship)
    trusted(ship).mkdir(parents=True, exist_ok=True)
    (trusted(ship) / 'synthetic-note.txt').write_text('not a seat')
    assert recovery._no_launch_left(ship.ship) is True
    assert recovery.retire_after_down(ship.ship, ship.server) == BUSY


@pytest.mark.parametrize('change', ['held added', 'attempt added', 'stopped', 'other note', 'removed'])
def test_a_state_changed_before_the_locks_are_held_is_kept(ship, monkeypatch, change):  # noqa: F811
    busy_state(ship)
    real = servicectl.acquire_lock

    def changing(runtime):
        path = recovery.state_path(runtime)
        if change == 'removed':
            path.unlink()
        else:
            data = json.loads(path.read_text())
            data.update({'held added': {'held': ['worker-1 stays down: synthetic']},
                         'attempt added': {'attempts': [dict(at='2026-12-15T10:00:00+00:00', outcome='started',
                                                             seats=['captain'])]},
                         'stopped': {'stopped': 'recovery failed: synthetic'},
                         'other note': {'unknown': 'worker-1 lifecycle busy; waiting, no attempt used'}}[change])
            path.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')
        return real(runtime)
    monkeypatch.setattr(servicectl, 'acquire_lock', changing)
    path = recovery.state_path(ship.runtime)
    assert recovery.retire_after_down(ship.ship, ship.server) is None
    if change == 'removed':
        assert not path.exists()
    else:
        assert json.loads(path.read_text())['unknown'] != None, 'the writer\'s change stands'  # noqa: E711


@pytest.mark.parametrize('state', ['absent', 'other note', 'stopped', 'unreadable', 'not text'])
def test_the_common_path_takes_no_lock(ship, monkeypatch, state):  # noqa: F811
    if state == 'other note':
        busy_state(ship, unknown='the ship server socket is unreadable: synthetic')
    elif state == 'stopped':
        busy_state(ship, stopped='recovery failed: synthetic')
    elif state == 'unreadable':
        busy_state(ship)
        recovery.state_path(ship.runtime).write_text('{')
    elif state == 'not text':
        busy_state(ship, unknown=1)
    monkeypatch.setattr(servicectl, 'acquire_lock', lambda runtime: pytest.fail('a lock was taken'))
    monkeypatch.setattr(lifecycle, 'claim', lambda *a, **k: pytest.fail('a claim was taken'))
    assert recovery.retire_after_down(ship.ship, ship.server) is None


def down_command(monkeypatch, *, seat=None, fail=None, carried=None):
    calls = []
    fake = SimpleNamespace(runtime='synthetic-runtime', folder=SimpleNamespace(name='synthetic'))
    monkeypatch.setattr(cli, 'load_ship', lambda args: fake)
    monkeypatch.setattr('quarterdeck.scratch_teardown.bound_root',
                        lambda ship: None if carried is None else Path('synthetic-root'))

    def settle(args, ship, root, names):
        calls.append('carried')
        if carried == 'raises':
            raise ShipError('synthetic: settlement unreadable')
        if carried == 'failed':
            args.exit_code = 1
            return ['renewal not carried']
        return ['renewal carried']
    monkeypatch.setattr(cli, '_carried', settle)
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
    monkeypatch.setattr(cli, 'seat_of', lambda ship, name: SimpleNamespace(
        down=lambda **asked: calls.append(f"seat down, intent cleared {asked.get('cleared_by')!r} under its claim")))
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
    # The intent is cleared inside the seat's down, under its claim and after its guard (Seat.down), never before.
    assert calls == ["seat down, intent cleared 'qd down by synthetic' under its claim"]


def test_a_carried_settlement_that_succeeds_retires_after_it(monkeypatch):
    calls = down_command(monkeypatch, carried='clear')
    args = SimpleNamespace(seat=None)
    assert cli.cmd_down(args) == ['seats down', 'service stopped', 'renewal carried']
    assert calls == ['clear', 'down', 'stop', 'carried', 'retire'] and getattr(args, 'exit_code', 0) == 0


@pytest.mark.parametrize('carried', ['failed', 'raises'])
def test_a_failed_carried_settlement_never_retires(monkeypatch, carried):
    calls = down_command(monkeypatch, carried=carried)
    args = SimpleNamespace(seat=None)
    if carried == 'raises':
        with pytest.raises(ShipError):
            cli.cmd_down(args)
    else:
        assert cli.cmd_down(args)[-1] == 'renewal not carried' and args.exit_code == 1
    assert calls == ['clear', 'down', 'stop', 'carried'], 'the failed command keeps the note'
