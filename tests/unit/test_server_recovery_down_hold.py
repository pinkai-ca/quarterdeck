"""Server recovery leaves down a seat that today's own records show was being taken down (server_recovery.down_hold).

The same stand-ins as test_ship_server_recovery: real sockets and real dead processes, Seat._up stood in so nothing
launches. The records are written as qd down and a refused relaunch leave them; nothing of a real seat is read.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import jail_end, seat as seatmod, server_recovery as recovery, trusted_files, watch

from .test_ship_server_recovery import launch, reports, ship  # noqa: F401  (the fixture is used by name)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

TAKEN_DOWN = ("{name} stays down: it was being shut down when the ship's terminal server stopped; its program has "
              "ended and the shutdown is finishing; nothing will start it by itself")
UNREADABLE = ("{name} stays down: the ship cannot tell whether it was being shut down, so nothing will start it by "
              "itself; a person decides, with qd up {name}")
REFUSED = ("{name} stays down: it could not be started again while its old program was still ending; nothing will "
           "start it until someone runs qd up {name}")


def seat(case, name):
    return seatmod.Seat(case.ship, case.ship.seat(name), case.server)


def trusted(case, name):
    return case.ship.runtime / 'trusted' / name


def started(case, name):
    """A launch on file whose program, a real dead process, carries its start time as every real launch does."""
    from dataclasses import replace
    launch(case.ship, name)
    one = seat(case, name)
    replace(one.launched(), start='synthetic-start-1').write(trusted(case, name) / trusted_files.LAUNCH)
    return one


def taken_down(case, name):
    """What qd down leaves when it cannot prove the program ended: launch.json, and retiring.json bound to it."""
    one = started(case, name)
    retiring = json.dumps(one._retirement_binding(one.launched())) + '\n'
    (trusted(case, name) / trusted_files.RETIRING).write_text(retiring)
    assert one.retiring() is not None and one.retiring()['pid'] == one.launched().pid
    return one


def attempts(case):
    return recovery.read(case.runtime)['attempts']


def test_a_seat_taken_down_is_left_down_with_no_attempt_and_said_once(ship):
    taken_down(ship, 'captain')
    words = TAKEN_DOWN.format(name='captain')
    assert recovery.pass_once(ship.service) == f'held: {words}'
    assert ship.calls == [] and attempts(ship) == [], 'nothing starts and no attempt is used'
    assert reports(ship) == [f'ship tmux server gone; {words}']
    assert recovery.status(ship.runtime) == [words]
    facts = watch.Facts(service='ok', waiting=0, oldest=None, blind=0, server_recovery=recovery.status(ship.runtime))
    assert '1 server recovery alert' in facts.line(), 'the line counts it; qd status gives the sentence'
    assert recovery.pass_once(ship.service) is None, 'the same hold is not said again'
    assert len(reports(ship)) == 1 and ship.calls == []


def test_the_hold_clears_once_the_ordinary_retirement_removes_the_launch(ship):
    taken_down(ship, 'captain')
    recovery.pass_once(ship.service)
    for name in (trusted_files.RETIRING, trusted_files.LAUNCH):  # as the credentials step's retirement leaves it
        (trusted(ship, 'captain') / name).unlink()
    assert recovery.pass_once(ship.service) is None and ship.calls == []
    assert recovery.status(ship.runtime) == [] and recovery.read(ship.runtime)['held'] == []


@pytest.mark.parametrize('form', ['not json', 'partial', 'another launch', 'an empty file'])
def test_an_unreadable_partial_or_unbound_retirement_record_holds_and_a_person_decides(ship, form):
    one = taken_down(ship, 'captain')
    marker = trusted(ship, 'captain') / trusted_files.RETIRING
    binding = one._retirement_binding(one.launched())
    marker.write_text({'not json': '{ not json',
                       'partial': json.dumps({k: v for k, v in binding.items() if k != 'launch'}),
                       'another launch': json.dumps(dict(binding, pid=binding['pid'] + 1)),
                       'an empty file': ''}[form])
    assert one.retiring() == dict(pid=None, start=None)
    words = UNREADABLE.format(name='captain')
    assert recovery.pass_once(ship.service) == f'held: {words}'
    assert ship.calls == [] and attempts(ship) == [] and reports(ship) == [f'ship tmux server gone; {words}']


def test_a_relaunch_refused_while_its_program_was_ending_is_left_down(ship):
    launch(ship.ship, 'captain')
    (trusted(ship, 'captain') / trusted_files.REFUSED_RELAUNCH).write_text('{}\n')  # even with no retiring.json
    words = REFUSED.format(name='captain')
    assert recovery.pass_once(ship.service) == f'held: {words}'
    assert ship.calls == [] and attempts(ship) == []


@pytest.mark.parametrize('hold', ['unreadable', 'processes'])
def test_a_held_sandbox_is_left_down_in_its_own_words(ship, hold):
    launch(ship.ship, 'captain')
    path = trusted(ship, 'captain') / trusted_files.JAIL_HELD
    path.write_text('{ not json' if hold == 'unreadable' else json.dumps(dict(pids={'4242': 'synthetic-start'})))
    words = jail_end.words('captain', jail_end.held(trusted(ship, 'captain')))
    assert recovery.pass_once(ship.service) == f'held: {words}'
    assert ship.calls == [] and attempts(ship) == []


def test_a_down_record_that_cannot_be_read_at_all_holds(ship, monkeypatch):
    launch(ship.ship, 'captain')
    monkeypatch.setattr(seatmod.Seat, 'retiring', lambda self: (_ for _ in ()).throw(OSError('synthetic')))
    assert recovery.pass_once(ship.service) == f'held: {UNREADABLE.format(name="captain")}'
    assert ship.calls == []


def test_a_real_loss_with_no_down_record_still_recovers_beside_a_held_seat(ship):
    taken_down(ship, 'captain')
    launch(ship.ship, 'worker-1')
    words = TAKEN_DOWN.format(name='captain')
    assert recovery.pass_once(ship.service) == 'recovered'
    assert [name for name, _, _ in ship.calls] == ['worker-1'], 'only the seat with no down record'
    assert [a['seats'] for a in attempts(ship)] == [['worker-1']]
    said = [body for body in reports(ship) if body.startswith('ship tmux server')]
    assert len(said) == 1 and said[0].startswith('ship tmux server was gone; recovered 1 seat(s) (worker-1), attempt 1')
    assert said[0].endswith(f'; {words}')
    assert recovery.status(ship.runtime) == [words]


def test_a_down_record_written_between_the_proof_and_the_effect_wins(ship, monkeypatch):
    one = started(ship, 'captain')
    real, calls = recovery.down_hold, []

    def later(reading):
        calls.append(len(attempts(ship)))
        if len(calls) == 2:  # after the attempt is saved, before the effect: the down's record appears
            (trusted(ship, 'captain') / trusted_files.RETIRING).write_text(
                json.dumps(one._retirement_binding(one.launched())) + '\n')
        return real(reading)
    monkeypatch.setattr(recovery, 'down_hold', later)
    assert recovery.pass_once(ship.service) == 'recovered'
    assert calls == [0, 1] and ship.calls == [], 'read again under the same claim as the effect, and held'
    words = TAKEN_DOWN.format(name='captain')
    assert reports(ship) == [f'ship tmux server was gone; recovered 0 seat(s) (), attempt 1 of 2 this hour; {words}']
    assert recovery.read(ship.runtime)['held'] == [words]


def test_a_stopped_recovery_names_the_held_seats_too(ship):
    taken_down(ship, 'captain')
    launch(ship.ship, 'worker-1')
    now = recovery.now().isoformat()
    recovery.save(ship.runtime, dict(format=1, stopped=None, unknown=None,
                                     attempts=[dict(at=now, outcome='recovered', seats=['worker-1'])] * 2))
    assert recovery.pass_once(ship.service) == 'stopped' and ship.calls == []
    words = TAKEN_DOWN.format(name='captain')
    assert reports(ship) == ['ship tmux server gone; recovery stopped (2 attempts in the last hour); needs a human: '
                             f'qd up; {words}']
    assert recovery.read(ship.runtime)['held'] == [words]


def test_a_seat_on_a_key_is_held_before_any_pool_or_key_is_read(ship, monkeypatch):
    taken_down(ship, 'captain')

    def never(*args, **kwargs):
        raise AssertionError('a held seat reads no pool and no key')
    for name in ('_accept_pool', '_up_with_pool_choice'):
        monkeypatch.setattr(seatmod.Seat, name, never)
    assert recovery.pass_once(ship.service).startswith('held: ')


def test_held_is_read_strictly_and_an_older_file_without_it_reads_as_none_held(ship):
    recovery.save(ship.runtime, dict(format=1, stopped=None, unknown=None, attempts=[]))
    assert json.loads(recovery.state_path(ship.runtime).read_text()).get('held') is None
    assert recovery.read(ship.runtime)['held'] == [] and recovery.status(ship.runtime) == []
    for bad in ('words', [1], {'captain': 'x'}):
        recovery.state_path(ship.runtime).write_text(json.dumps(dict(format=1, attempts=[], held=bad)))
        with pytest.raises(recovery.ShipError, match='unreadable'):
            recovery.read(ship.runtime)


def test_the_installed_copy_reads_the_new_state_as_before(ship, tmp_path):
    """d7d289e1's server_recovery, loaded from git as the installed copy: the 'held' entry is kept and ignored."""
    old = subprocess.run(['git', 'show', 'd7d289e17b3d0e0bfe0878fcf14e7efc92766b3f:src/quarterdeck/server_recovery.py'],
                         capture_output=True, text=True, cwd=recovery.__file__.rsplit('/src/', 1)[0])
    if old.returncode != 0:
        pytest.skip('the base commit is not in this repository')
    path = tmp_path / 'installed_server_recovery.py'
    path.write_text(old.stdout)
    spec = importlib.util.spec_from_file_location('quarterdeck._installed_server_recovery', path)
    installed = importlib.util.module_from_spec(spec)
    installed.__package__ = 'quarterdeck'
    sys.modules[spec.name] = installed
    try:
        spec.loader.exec_module(installed)
        taken_down(ship, 'captain')
        recovery.pass_once(ship.service)
        data = installed.read(ship.runtime)
        assert data['held'] == [TAKEN_DOWN.format(name='captain')] and data['stopped'] is None
        assert installed.status(ship.runtime) == [], 'the older status line says nothing of it'
        installed.save(ship.runtime, data)
        assert recovery.read(ship.runtime)['held'] == data['held'], 'an older save keeps it'
    finally:
        sys.modules.pop(spec.name, None)


def test_the_down_hold_is_read_under_the_seats_claim(ship, monkeypatch):
    taken_down(ship, 'captain')
    seen = []
    real = recovery.down_hold

    def inside(one):
        try:
            with one._lifecycle(automatic=True):
                seen.append(False)
        except recovery.ShipError:
            seen.append(True)
        return real(one)
    monkeypatch.setattr(recovery, 'down_hold', inside)
    recovery.pass_once(ship.service)
    assert seen == [True]
