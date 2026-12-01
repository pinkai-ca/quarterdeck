"""qd restart and qd fresh of a person's seat from a seat's process: always the service's person rules.

A drydock copy, the fake harness, the fixture's private tmux server, and a stand-in for the service's answer. No
real seat, request or service. An ordinary terminal and every crew target keep the direct route they had.
"""
from __future__ import annotations

import hashlib
import json
import os

import pytest

from quarterdeck import caller_seat, cli, relaunch_intent, seat as seatmod, service, ship as shipmod, write_bound
from quarterdeck.tmux import Tmux

from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
SECOND_PERSON = '\n[seats.parlour]\nsession = "office"\nrole = "office"\nharness = "fake"\npool = "fake"\n'


@pytest.fixture
def ship(drydock, tmux, monkeypatch):
    (drydock / 'ship.toml').write_text((drydock / 'ship.toml').read_text() + SECOND_PERSON)
    monkeypatch.setenv("QD_TMUX_SOCKET", tmux.socket)
    monkeypatch.setenv("QD_SHIP", str(drydock))
    monkeypatch.delenv("QD_SEAT", raising=False)
    monkeypatch.setattr(caller_seat, '_ancestry', lambda: set())  # the test process descends from no seat
    loaded = shipmod.load(drydock)
    assert loaded.session_of(loaded.seat('desk')).human if hasattr(loaded, 'session_of') else True
    return loaded


def up(ship, tmux, name):
    seat = seatmod.Seat(ship, ship.seat(name), tmux)
    seat.up()
    wait_for(lambda: seat.is_working() is False)
    return seat


def snapshot(ship, name):
    """Every file of the runtime that a refused call must leave as it was, with the seat's process."""
    seat = seatmod.Seat(ship, ship.seat(name), Tmux.for_ship(ship))
    launched, pane = seat.launched(), seat.pane()
    files = {}
    for path in sorted(ship.runtime.rglob('*')):
        relative = path.relative_to(ship.runtime).as_posix()
        if path.is_file() and not path.is_symlink() and not relative.startswith(('logs/', 'heartbeat')):
            files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(pid=launched.pid if launched else None, pane=pane.id if pane else None,
                intent=relaunch_intent.pending(seat), files=files)


def hold_a_write_bound(ship, name):
    write_bound.record(ship.runtime, {'version': 1, 'seat': name, 'at': '2026-12-01T00:00:00+00:00', 'group': 'seat', 'held': 2, 'bound': 1, 'why': 'synthetic bound', 'by': 'a stand-in'})
    assert write_bound.path(ship.runtime, name).exists()


class StandIn:
    """The service's answer, recorded; it never acts."""

    def __init__(self, monkeypatch, *, alive=True, answer='refused: desk: synthetic person rule; no deferred restart',
                 raises=None, dies=False):
        self.calls, self.alive_now = [], alive

        def is_alive(runtime):
            return self.alive_now

        def request(runtime, kind, **data):
            self.calls.append((kind, data))
            if dies:
                self.alive_now = False
            if raises:
                raise raises
            return answer
        monkeypatch.setattr(service, 'alive', is_alive)
        monkeypatch.setattr(service, 'request', request)


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out.strip(), out.err.strip()


CALLERS = {'crew seat': 'worker-1', 'its own seat': 'desk', 'another person': 'parlour', 'bridge seat': 'captain'}


@pytest.mark.parametrize('verb', ['fresh', 'restart'])
@pytest.mark.parametrize('caller', sorted(CALLERS))
def test_a_seat_caller_never_starts_an_idle_person_seat_directly(ship, tmux, capsys, monkeypatch, verb, caller):
    up(ship, tmux, 'desk')
    hold_a_write_bound(ship, 'desk')
    monkeypatch.setenv('QD_SEAT', CALLERS[caller])
    stand_in = StandIn(monkeypatch)
    before = snapshot(ship, 'desk')
    code, out, err = run(capsys, verb, 'desk')
    after = snapshot(ship, 'desk')
    assert (code, out) == (0, 'refused: desk: synthetic person rule; no deferred restart'), (code, out, err)
    assert after == before, 'no write bound lifted, intent cleared, request retired or seat ended in this process'
    [(kind, data)] = stand_in.calls
    assert kind == 'relaunch' and data['seat'] == 'desk' and data['caller'] == CALLERS[caller]
    assert data['resume'] is (verb == 'restart') and data['origin']['pid'] == before['pid']


@pytest.mark.parametrize('verb', ['fresh', 'restart'])
def test_with_the_service_down_nothing_is_ended_and_qd_up_is_not_suggested(ship, tmux, capsys, monkeypatch, verb):
    up(ship, tmux, 'desk')
    hold_a_write_bound(ship, 'desk')
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    stand_in = StandIn(monkeypatch, alive=False)
    before = snapshot(ship, 'desk')
    code, out, err = run(capsys, verb, 'desk')
    done = 'restarted' if verb == 'restart' else 'started fresh'
    assert code == 2 and err == (f'qd: desk was not {done}. This command came from a seat, so the service must '
                                 'decide, and it is not running. Nothing was ended.')
    assert 'qd up' not in err and stand_in.calls == [] and snapshot(ship, 'desk') == before


def test_a_service_that_stops_before_the_request_is_filed_ends_nothing(ship, tmux, capsys, monkeypatch):
    up(ship, tmux, 'desk')
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    StandIn(monkeypatch, raises=cli.ShipError('service down; qd up restarts it'), dies=True)
    before = snapshot(ship, 'desk')
    code, out, err = run(capsys, 'fresh', 'desk')
    assert code == 2 and err.endswith('it is not running. Nothing was ended.') and 'qd up' not in err
    assert snapshot(ship, 'desk') == before


@pytest.mark.parametrize('named', [True, False])
def test_a_service_that_stops_after_the_request_may_have_reached_it_says_the_result_is_unknown(
        ship, tmux, capsys, monkeypatch, named):
    up(ship, tmux, 'desk')
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    waited = ('pending: the service has not answered within 8s' + (' (request 120000-relaunch-7)' if named else '')
              + '; it applies when it can')
    StandIn(monkeypatch, answer=waited, dies=True)  # filed, then the service stopped: it may have taken it
    code, out, err = run(capsys, 'fresh', 'desk')
    assert code == 0 and out == ('qd stopped waiting for the service to decide about desk'
                                 + (' (request 120000-relaunch-7)' if named else '') + ', so the result is unknown. '
                                 'The service may still apply or refuse it. Check whether it took effect before '
                                 'asking again.')
    assert 'Nothing was ended' not in out and 'not restarted' not in out


def test_a_slow_service_gives_words_that_stay_true_after_the_time_out(ship, tmux, capsys, monkeypatch):
    up(ship, tmux, 'desk')
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    StandIn(monkeypatch, answer='pending: the service has not answered within 8s (request 120000-relaunch-7); it '
                                'applies when it can; desk: request 120000-relaunch-7 fresh since t; waiting: x')
    code, out, err = run(capsys, 'fresh', 'desk')
    assert out == ('qd stopped waiting for the service to decide about desk (request 120000-relaunch-7), so the '
                   'result is unknown. The service may still apply or refuse it. Check whether it took effect before '
                   'asking again.')
    assert 'applies when it can' not in out and 'qd fresh' not in out


@pytest.mark.parametrize('state', ['conflicting', 'unknown seat', 'two seats', 'ancestry unreadable'])
def test_an_uncertain_caller_holds_and_ends_nothing(ship, tmux, capsys, monkeypatch, state):
    desk = up(ship, tmux, 'desk')
    worker = up(ship, tmux, 'worker-1')
    own = (desk.launched().pid, desk.launched().start)
    other = (worker.launched().pid, worker.launched().start)
    claimed, ancestry = {'conflicting': ('worker-1', {own}), 'unknown seat': ('ghost', set()),
                         'two seats': (None, {own, other}), 'ancestry unreadable': (None, None)}[state]
    if claimed:
        monkeypatch.setenv('QD_SEAT', claimed)
    monkeypatch.setattr(caller_seat, '_ancestry', lambda: ancestry)
    stand_in = StandIn(monkeypatch)
    before = snapshot(ship, 'desk')
    code, out, err = run(capsys, 'fresh', 'desk')
    why = {'conflicting': "QD_SEAT names worker-1 but this process runs in desk's pane",
           'unknown seat': "QD_SEAT names 'ghost', which is no seat of this ship",
           'two seats': 'this process descends from more than one seat (desk, worker-1)',
           'ancestry unreadable': "this process's ancestry cannot be read"}[state]
    assert code == 2 and err == (f'qd: desk was not started fresh. qd could not tell which seat this command came '
                                 f'from ({why}). Nothing was ended.')
    assert stand_in.calls == [] and snapshot(ship, 'desk') == before


def test_a_seat_process_without_qd_seat_is_found_by_its_ancestry(ship, tmux, capsys, monkeypatch):
    up(ship, tmux, 'desk')
    worker = up(ship, tmux, 'worker-1')
    monkeypatch.setattr(caller_seat, '_ancestry', lambda: {(worker.launched().pid, worker.launched().start)})
    stand_in = StandIn(monkeypatch)
    code, out, err = run(capsys, 'fresh', 'desk')
    assert code == 0 and stand_in.calls[0][1]['caller'] == 'worker-1'


@pytest.mark.parametrize('target', ['down', 'dead pane'])
def test_a_down_or_dead_person_seat_is_still_the_services_to_decide(ship, tmux, capsys, monkeypatch, target):
    desk = up(ship, tmux, 'desk')
    if target == 'down':
        desk.down()
    else:
        os.kill(desk.launched().pid, 9)  # the fixture's own fake program, on the private server
        wait_for(lambda: (pane := desk.pane()) is not None and pane.dead)
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    stand_in = StandIn(monkeypatch)
    code, out, err = run(capsys, 'fresh', 'desk')
    assert code == 0 and len(stand_in.calls) == 1


def test_an_ordinary_terminal_keeps_its_direct_start_its_known_hazard(ship, tmux, capsys, monkeypatch):
    """Unchanged and NOT safe: with no QD_SEAT and no seat above it, qd starts the idle person's seat itself."""
    desk = up(ship, tmux, 'desk')
    stand_in = StandIn(monkeypatch, alive=False)
    before = desk.launched().pid
    code, out, err = run(capsys, 'fresh', 'desk')
    assert code == 0 and 'desk started a new conversation on the explicit fresh request.' in out
    assert seatmod.Seat(ship, ship.seat('desk'), tmux).launched().pid != before and stand_in.calls == []


def test_a_crew_target_keeps_its_direct_route_from_a_seat(ship, tmux, capsys, monkeypatch):
    worker = up(ship, tmux, 'worker-1')
    monkeypatch.setenv('QD_SEAT', 'captain')
    stand_in = StandIn(monkeypatch, alive=False)
    before = worker.launched().pid
    code, out, err = run(capsys, 'fresh', 'worker-1')
    assert code == 0 and stand_in.calls == []
    assert seatmod.Seat(ship, ship.seat('worker-1'), tmux).launched().pid != before


def test_a_command_stopped_while_it_asks_has_changed_nothing_itself(ship, tmux, capsys, monkeypatch):
    up(ship, tmux, 'desk')
    hold_a_write_bound(ship, 'desk')
    monkeypatch.setenv('QD_SEAT', 'worker-1')
    StandIn(monkeypatch, raises=KeyboardInterrupt())
    before = snapshot(ship, 'desk')
    assert cli.main(['fresh', 'desk']) == 130
    assert snapshot(ship, 'desk') == before
