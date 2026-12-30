"""A seat taken down is never brought back by tmux server recovery while its down is unfinished.

a proof on these stand-ins showed qd down could not prove its program had ended, so it kept
launch.json and wrote retiring.json; the program then ended, the server went, and one recovery pass started the seat
again. Here the same cases hold the seat down; the ordinary retirement step settles it; a real loss with no down still
recovers; and a restart the service had begun is finished once by its own intent, after the old launch is retired.

The stand-in program outlives its closed pane until released (test_down_proves_end's lingering fixture), on a private
tmux server. A fresh Service for each pass reads the files as a service after a reboot would. The two crash windows
that leave launch.json alone, as a real loss does, are pinned as today's behaviour: they still recover.
"""

from __future__ import annotations

import json

import pytest

from quarterdeck import durable, relaunch_intent, seat as seatmod, server_recovery, service, ship as shipmod

from .test_down_proves_end import lingering, observe_waits  # noqa: F401  (the fixture is used by name)
from .test_relaunch_intent_finish import DEAD
from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

TAKEN_DOWN = ("{name} stays down: it was being shut down when the ship's terminal server stopped; its program has "
              "ended and the shutdown is finishing; nothing will start it by itself")
REFUSED = ("{name} stays down: it could not be started again while its old program was still ending; nothing will "
           "start it until someone runs qd up {name}")


def lose_server(w):
    """The ship's own private server goes, as after a crash or a reboot: its socket is gone."""
    w.seat.tmux.kill_server()
    assert server_recovery.server_gone(w.seat.tmux)[0] is True


def new_service(w, monkeypatch):
    monkeypatch.setattr(service, "seats", lambda *args: [w.seat])
    return service.Service(w.ship, w.seat.tmux)


def one_pass(w, monkeypatch):
    svc = new_service(w, monkeypatch)  # a new service each pass: as after a reboot, nothing is carried in memory
    try:
        return server_recovery.pass_once(svc)
    finally:
        svc.ledger.close()


def credentials(w, monkeypatch):
    svc = new_service(w, monkeypatch)
    try:
        svc.credentials()  # the ordinary retirement step, later in the same pass
    finally:
        svc.ledger.close()


def unfinished_down(w, monkeypatch, launched):
    monkeypatch.setattr(seatmod, "PROCESS_END_SECONDS", 0.3)
    observe_waits(monkeypatch, w, launched)
    proof = w.seat.down()
    assert proof.endswith("process still ending after 0.3s; credential and launch left for the next tick"), proof
    assert w.seat.launched() == launched and w.seat.retiring()["pid"] == launched.pid  # launch.json and retiring.json


def left_relaunch(ship, name):
    """The intent a killed service's relaunch leaves between its down and its up (test_relaunch_intent_finish.leave)."""
    from datetime import datetime, timezone
    relaunch_intent.folder(ship.runtime).mkdir(parents=True, exist_ok=True)
    data = dict(version=1, seat=name, kind='relaunch', resume=True, at=datetime.now(timezone.utc).isoformat(),
                phase=relaunch_intent.RELAUNCHING, owner=DEAD, before=None)
    relaunch_intent.path(ship.runtime, name).write_text(json.dumps(data) + '\n')


def attempts(w):
    return server_recovery.read(w.ship.runtime)['attempts']


def test_a_crew_seat_taken_down_stays_down_before_and_after_its_program_ends_then_retires(lingering, monkeypatch):
    w = lingering
    launched = w.start()
    unfinished_down(w, monkeypatch, launched)
    lose_server(w)  # the server goes while the old program still runs
    assert one_pass(w, monkeypatch) == 'unknown: captain old launch process is not proved gone'
    w.allow_exit()  # then the old program ends: as after a reboot, nothing of it runs
    words = TAKEN_DOWN.format(name='captain')
    assert one_pass(w, monkeypatch) == f'held: {words}'
    assert not w.seat.is_up and w.seat.launched() == launched and attempts(w) == [], 'nothing started, no attempt'
    assert server_recovery.status(w.ship.runtime) == [words]
    assert one_pass(w, monkeypatch) is None, 'said once'
    credentials(w, monkeypatch)
    assert w.seat.launched() is None and w.seat.retiring() is None, 'retired by the ordinary step'
    assert one_pass(w, monkeypatch) is None and not w.seat.is_up and attempts(w) == []
    assert server_recovery.status(w.ship.runtime) == []


@pytest.fixture
def lingering_desk(drydock, tmux, monkeypatch, tmp_path):
    """The same stand-in on the desk, a person's seat: test_down_proves_end's lingering fixture, seat by name."""
    import os
    import select
    import signal
    from types import SimpleNamespace
    from quarterdeck import credential
    from .test_down_proves_end import GATED_PROGRAM, Hangup
    from .waiting import start_with_conversation
    ship = shipmod.load(drydock)
    seat = seatmod.Seat(ship, ship.seat("desk"), tmux)
    release = tmp_path / "release"
    hung = Hangup(tmp_path)
    state = dict(descriptor=None)
    open_window = seat._open_window

    def open_gated(argv, env, path, **kw):
        if state['descriptor'] is not None:
            return open_window(argv, env, path, **kw)
        pane = open_window([argv[0], "-c", GATED_PROGRAM, str(hung.path), str(release), *argv[3:]], env, path, **kw)
        state['descriptor'] = os.pidfd_open(pane.pid)
        return pane

    def allow_exit():
        release.touch()
        select.select([state['descriptor']], [], [])  # its exit, however long a slow machine takes to reach it

    def start(*, conversation=False):
        start_with_conversation(seat) if conversation else seat.up(resume=False)
        return seat.launched()

    monkeypatch.setattr(seat, "_open_window", open_gated)
    monkeypatch.setattr(credential, "reseed", lambda _ship, seats, **bounds: [])
    try:
        yield SimpleNamespace(ship=ship, seat=seat, reseeded=[], start=start, allow_exit=allow_exit,
                              hung_up=lambda: hung.wait(state['descriptor']),
                              hangup=lambda: signal.pidfd_send_signal(state['descriptor'], signal.SIGHUP))
    finally:
        release.touch()
        try:
            if state['descriptor'] is not None:
                os.close(state['descriptor'])
        finally:
            hung.close()


def test_a_persons_desk_taken_down_stays_down_and_its_conversation_is_not_resumed(lingering_desk, monkeypatch):
    w = lingering_desk
    launched = w.start(conversation=True)
    unfinished_down(w, monkeypatch, launched)
    w.allow_exit()
    lose_server(w)
    assert one_pass(w, monkeypatch) == f'held: {TAKEN_DOWN.format(name="desk")}'
    assert not w.seat.is_up and w.seat.launched() == launched and attempts(w) == []


def test_a_restart_refused_while_its_program_was_ending_stays_down(lingering, monkeypatch):
    monkeypatch.setattr(seatmod, "PROCESS_END_SECONDS", 0.2)
    monkeypatch.setattr(seatmod, "RELAUNCH_END_SECONDS", 0.6)
    w = lingering
    old = w.start(conversation=True)
    observe_waits(monkeypatch, w, old)
    with pytest.raises(shipmod.ShipError, match="still ending"):
        w.seat.restart()  # refused: the seat stays down until a person's qd up
    w.allow_exit()
    lose_server(w)
    assert one_pass(w, monkeypatch) == f'held: {REFUSED.format(name="captain")}'
    assert not w.seat.is_up and attempts(w) == []


@pytest.mark.parametrize('kind', ['crew', 'person'])
def test_control_a_real_loss_with_no_down_still_recovers_and_resumes(request, monkeypatch, kind):
    w = request.getfixturevalue('lingering' if kind == 'crew' else 'lingering_desk')
    launched = w.start(conversation=True)
    w.hangup()
    w.allow_exit()  # the server's loss ends the program; no down was asked
    wait_for(lambda: not seatmod.process_alive(launched.pid, launched.start))
    lose_server(w)
    assert w.seat.retiring() is None
    assert one_pass(w, monkeypatch) == 'recovered'
    assert w.seat.is_up and w.seat.launched().resume, 'resumed, as today'


def test_a_restart_the_service_began_is_finished_once_by_its_intent_after_retirement(lingering, monkeypatch):
    """Point 4: a service relaunch cut by the server's loss, its old program slow to end. Recovery leaves it to the
    intent; the intent waits for the retirement, then brings the seat up once, through Seat._up, with no server."""
    w = lingering
    launched = w.start(conversation=True)
    unfinished_down(w, monkeypatch, launched)
    left_relaunch(w.ship, 'captain')  # a killed service's relaunch, between down and up
    w.allow_exit()
    lose_server(w)
    assert one_pass(w, monkeypatch).startswith('held: captain stays down')
    svc = new_service(w, monkeypatch)
    try:
        relaunch_intent.finish(svc)
        assert not w.seat.is_up, 'the intent waits while the old launch is not retired'
        svc.credentials()
        assert w.seat.launched() is None, 'retired'
        assert server_recovery.pass_once(svc) is None, 'no longer formerly up: recovery has nothing to do'
        relaunch_intent.finish(svc)
        assert w.seat.is_up, 'the intent finished the restart with the ship server gone'
        finished = w.seat.launched()
        assert finished != launched and finished.resume, 'on its conversation'
        assert not relaunch_intent.path(w.ship.runtime, 'captain').exists()
        relaunch_intent.finish(svc)
        assert server_recovery.pass_once(svc) is None
        assert w.seat.launched() == finished, 'never twice'
        assert attempts(w) == []
    finally:
        svc.ledger.close()


def test_remaining_limit_a_crash_inside_down_before_retiring_json_still_recovers(lingering, monkeypatch):
    """Not closed by this change: only launch.json says anything, as after a real loss (tier B closes it)."""
    w = lingering
    launched = w.start()
    real = durable.replace_file

    def crash(path, *args, **kwargs):
        if str(path).endswith(seatmod.RETIRING):
            raise SystemExit('made-up crash before retiring.json')
        return real(path, *args, **kwargs)
    monkeypatch.setattr(durable, "replace_file", crash)
    with pytest.raises(SystemExit):
        w.seat.down()
    monkeypatch.setattr(durable, "replace_file", real)
    assert w.seat.launched() == launched and w.seat.retiring() is None
    w.allow_exit()
    lose_server(w)
    assert one_pass(w, monkeypatch) == 'recovered' and w.seat.is_up


def test_remaining_limit_a_crash_between_the_two_removals_of_a_retirement_still_recovers(lingering, monkeypatch):
    """Not closed by this change: retiring.json goes before launch.json (tier B closes it)."""
    w = lingering
    launched = w.start()
    unfinished_down(w, monkeypatch, launched)
    w.allow_exit()

    def crash(self):
        raise SystemExit('made-up crash after retiring.json is removed')
    with monkeypatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(seatmod.Seat, "_mark_launch_retired", crash)
        w.seat.finish_retirement()
    assert w.seat.launched() == launched and w.seat.retiring() is None
    lose_server(w)
    assert one_pass(w, monkeypatch) == 'recovered' and w.seat.is_up


def test_the_saved_state_names_the_held_seat_in_plain_words_and_no_path(lingering, monkeypatch):
    w = lingering
    launched = w.start()
    unfinished_down(w, monkeypatch, launched)
    w.allow_exit()
    lose_server(w)
    one_pass(w, monkeypatch)
    data = json.loads(server_recovery.state_path(w.ship.runtime).read_text())
    assert data['held'] == [TAKEN_DOWN.format(name='captain')]
    assert '/' not in ''.join(data['held']) and str(w.ship.runtime) not in ''.join(data['held'])
