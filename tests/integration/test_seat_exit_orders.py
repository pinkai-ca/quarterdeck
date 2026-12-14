"""Private synthetic programs, a real service pass and a genuinely unattended order."""

import json
import os
import signal

import pytest

from quarterdeck import alarms, seat as seatmod, seat_exit, service, ship as shipmod, shutdown, watch
from quarterdeck.harness.synthetic_control import Rendezvous
from .waiting import wait_for


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def autostart():
    return True


@pytest.fixture
def crew(drydock, tmux, autostart):
    file = drydock / 'ship.toml'
    declaration = file.read_text() + '''
[seats.helper]
session = "crew"
role = "hand"
harness = "fake"
pool = "fake"
model = "fake-1"
fresh = "after-order"

[seats.sentry]
session = "bridge"
role = "systems"
harness = "fake"
pool = "fake"
model = "fake-1"
'''
    if not autostart:
        for name in ('helper', 'worker-1'):
            declaration = shipmod.edit(declaration, f'seats.{name}', 'up', False)
    file.write_text(declaration)
    ship = shipmod.load(drydock)
    sentry = seatmod.Seat(ship, ship.seat('sentry'), tmux)
    sentry.up(resume=False)
    svc = service.Service(ship, tmux)
    try:
        yield svc
    finally:
        svc.ledger.close()


def ends(svc, name):
    return [row for line in svc.log_path.read_text().splitlines()
            if (row := json.loads(line))['event'] == 'seat-exit' and row['seat'] == name]


def reports(svc):
    return [m.body for m in svc.store.for_seat('sentry') if m.kind == 'report' and m.sender == 'ship']


def kill_fake(seat, *, window=False):
    launch = seat.launched()
    assert seat.tmux._private and seat.spec.harness == 'fake'

    def verify():
        pane = seat.pane()
        assert pane and not pane.dead and (pane.id, pane.pid) == (launch.pane, launch.pid)
        assert seat.launched() == launch and seatmod.process_alive(launch.pid, launch.start)

    if window or not (hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal')):
        verify()
        seat.tmux.kill_window(launch.pane, expected_pid=launch.pid)
    else:
        descriptor = os.pidfd_open(launch.pid)
        try:
            verify()
            signal.pidfd_send_signal(descriptor, signal.SIGKILL)
        finally:
            os.close(descriptor)
    wait_for(lambda: shutdown.process_gone(dict(pid=launch.pid, start=launch.start)))
    wait_for(lambda: (pane := seat.pane()) is None or pane.dead)


@pytest.mark.parametrize('autostart', [True, False], ids=['default', 'manual'])
@pytest.mark.parametrize('name, kind, window', [('worker-1', 'seat', False), ('helper', 'hand', False),
                                                ('helper', 'hand', True)])
def test_killed_during_order_alarms_on_first_pass_until_report(crew, name, kind, window, autostart):
    svc = crew
    seat = seatmod.Seat(svc.ship, svc.ship.seat(name), svc.tmux)
    assert seat.spec.up is autostart
    seat.up(resume=False)
    with Rendezvous(seat.home, 'step', 'fictional work') as step:
        order = svc.store.new('order', 'captain', name, 'fictional work', subject='Private title')
        svc.deliveries()
        assert wait_for(step.reached)['pid'] == seat.launched().pid
        assert seat.harness.state(seat.record()).turn_open
        kill_fake(seat, window=window)
    svc.deliveries()
    message = f'{kind} {name} is down with an open order'
    assert reports(svc) == [message]
    assert alarms.load(svc.runtime, name, seat_exit.CHANNEL)['key'] is not None
    assert len(ends(svc, name)) == 1 and 'fictional work' not in str(ends(svc, name))
    facts, cache = watch.collect(svc.ship, svc.tmux, alerts_only=True)
    assert message in facts.line()
    svc.deliveries()
    assert reports(svc) == [message] and len(ends(svc, name)) == 1
    svc.store.new('report', name, 'captain', 'Filed', re=order.id)
    refreshed = watch.refresh_post(cache)
    assert refreshed is not None and message not in refreshed.line()
    assert not watch.facts(svc.ship, svc.tmux, alerts_only=True).unattended_orders
    svc.deliveries()
    assert alarms.load(svc.runtime, name, seat_exit.CHANNEL)['key'] is None
    assert reports(svc) == [message] and len(ends(svc, name)) == 1


@pytest.mark.parametrize('known', [False, True])
def test_no_order_logs_without_alarm_and_zero_is_a_known_status(crew, known):
    svc = crew
    seat = svc.seat('worker-1')
    seat.up(resume=False)
    if known:
        svc.tmux.keys(seat.launched().pane, 'C-c')
        wait_for(lambda: (pane := seat.pane()) and pane.dead and pane.exit_status == 0)
    else:
        kill_fake(seat)
    svc.deliveries()
    event, = ends(svc, seat.name)
    if known:
        assert event['status'] == 0
    assert not reports(svc)
    assert not watch.facts(svc.ship, svc.tmux, alerts_only=True).unattended_orders


@pytest.mark.parametrize('action', ['down', 'fresh'])
@pytest.mark.parametrize('name, autostart', [('worker-1', True), ('helper', False)])
def test_intentional_exit_with_open_order_does_not_page_systems(crew, action, name, autostart):
    svc = crew
    seat = seatmod.Seat(svc.ship, svc.ship.seat(name), svc.tmux)
    assert seat.spec.up is autostart
    seat.up(resume=False)
    launch = seat.launched()
    assert launch is not None
    order = svc.store.new('order', 'captain', seat.name, 'carried work')
    getattr(seat, action)()
    assert shutdown.process_gone(dict(pid=launch.pid, start=launch.start))
    ended = seat_exit._saved(seat)
    assert ended['identity'] == seat_exit._identity(launch) and ended['intentional']
    if action == 'down':
        assert seat.launched() is None
    else:
        assert seat.launched() != launch and seat.is_up
    svc.deliveries()
    assert svc.store.is_open(order)
    assert len(ends(svc, seat.name)) == 1
    assert not reports(svc)
    assert not watch.facts(svc.ship, svc.tmux, alerts_only=True).unattended_orders
