"""Private synthetic programs, a real service pass and a genuinely unattended order."""

import json
import os
import signal

import pytest

from quarterdeck import alarms, crew_exit, seat as seatmod, seat_exit, service, ship as shipmod, shutdown, watch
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
    # A crew seat declared up has one alarm bound to its launch, in crew_exit's words, open order or not; the
    # status line still names its open order. Every other seat keeps the open-order alarm.
    alarm = (f'seat {name} ended unexpectedly with no qd act; the ship relaunches it once unless a hold stands'
             if crew_exit.scope(seat) else message)
    assert reports(svc) == [alarm]
    assert alarms.load(svc.runtime, name, seat_exit.CHANNEL)['key'] is not None
    assert len(ends(svc, name)) == 1 and 'fictional work' not in str(ends(svc, name))
    facts, cache = watch.collect(svc.ship, svc.tmux, alerts_only=True)
    assert message in facts.line()
    svc.deliveries()
    assert reports(svc) == [alarm] and len(ends(svc, name)) == 1
    svc.store.new('report', name, 'captain', 'Filed', re=order.id)
    refreshed = watch.refresh_post(cache)
    assert refreshed is not None and message not in refreshed.line()
    assert not watch.facts(svc.ship, svc.tmux, alerts_only=True).unattended_orders
    svc.deliveries()
    assert (alarms.load(svc.runtime, name, seat_exit.CHANNEL)['key'] is None) is not crew_exit.scope(seat), \
        "a crew seat's alarm is its launch's, not its order's: a report does not clear it"
    assert reports(svc) == [alarm] and len(ends(svc, name)) == 1


@pytest.mark.parametrize('known', [False, True])
@pytest.mark.parametrize('name', ['worker-1', 'helper'])
def test_no_order_alarms_a_crew_seat_once_and_leaves_others_silent(crew, known, name):
    """Changed on purpose: an unplanned loss of a crew seat declared up alarms Systems once, bound to
    its launch, whether or not an order is open, since the ship relaunches it and someone must know. A hand keeps the
    open-order rule and stays silent without one. Zero is still a known exit status."""
    svc = crew
    seat = svc.seat(name)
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
    if crew_exit.scope(seat):
        assert reports(svc) == [crew_exit.words(seat, seat_exit._saved(seat), None)]
        assert alarms.load(svc.runtime, name, seat_exit.CHANNEL)['key'] == seat_exit._identity(seat.launched())
        svc.deliveries()
        assert len(reports(svc)) == 1, 'one alarm for the identity'
    else:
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
    svc.crew_exits()  # a deliberate end is never this rule's: nothing is relaunched
    assert svc.store.is_open(order)
    assert len(ends(svc, seat.name)) == 1
    assert not reports(svc)
    assert not watch.facts(svc.ship, svc.tmux, alerts_only=True).unattended_orders
    assert crew_exit.read(svc.runtime, seat.name) is None
    if action == 'down':
        assert seat.launched() is None


def test_a_crew_seat_is_relaunched_once_then_stopped_on_a_second_loss_and_a_down_stays_down(crew):
    """A real private server and fake program, through the service's own steps: deliveries raise the one alarm,
    crew_exits relaunches once, the successor's loss within ten minutes stops it across passes, and a deliberate down
    afterwards stays down."""
    svc = crew
    seat = svc.seat('worker-1')
    assert crew_exit.scope(seat)
    seat.up(resume=False)
    first = seat.launched()
    kill_fake(seat)
    svc.deliveries()
    first_alarm = crew_exit.words(seat, seat_exit._saved(seat), None)
    assert reports(svc) == [first_alarm]
    svc.crew_exits()
    wait_for(lambda: seat.is_up)
    successor = seat.launched()
    assert seat_exit._identity(successor) != seat_exit._identity(first)
    journal = crew_exit.read(svc.runtime, seat.name)
    assert journal['state'] == crew_exit.RELAUNCHED and journal['dead'] == seat_exit._identity(first)
    assert journal['successor'] == seat_exit._identity(successor)
    relaunched = [body for body in reports(svc) if 'relaunched it once' in body]
    assert len(relaunched) == 1
    svc.deliveries()  # the living successor resolves the first alarm
    assert alarms.load(svc.runtime, seat.name, seat_exit.CHANNEL)['key'] is None
    svc.crew_exits()
    assert seat.launched() == successor, 'one attempt: nothing more while the successor lives'

    kill_fake(seat)
    svc.deliveries()
    assert alarms.load(svc.runtime, seat.name, seat_exit.CHANNEL)['key'] == seat_exit._identity(successor)
    assert any('ended again within ten minutes' in body for body in reports(svc))
    svc.crew_exits()
    assert crew_exit.read(svc.runtime, seat.name)['stopped'] == seat_exit._identity(successor)
    count = len(reports(svc))
    for _ in range(2):
        svc.deliveries()
        svc.crew_exits()
    assert seat.launched() == successor and not seat.is_up, 'stopped: left down for Systems'
    assert len(reports(svc)) == count, 'no second alarm, no further report'

    seat.down()  # a deliberate down of the stopped seat
    for _ in range(2):
        svc.deliveries()
        svc.crew_exits()
    assert seat.launched() is None and len(reports(svc)) == count
