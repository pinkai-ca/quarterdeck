"""qd check takes its throwaway seat down on every way out; a seat a killed check left is named until qd down takes it.

Synthetic ship, fake harness, a stand-in tmux; the "program" is a short-lived child process of the test.
"""

import argparse
import json
import signal
import subprocess
import sys
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path

import pytest

from quarterdeck import brief_change, check, check_outcome, cli, pending, post, seat as seatmod, ship_locks, trusted_files, watch
from quarterdeck.drill import Check
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.seat import Launched
from quarterdeck.servicectl import process_start
from quarterdeck.ship import ShipError
from .test_check_lifetime import synthetic_ship


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


class Server:
    """The ship's tmux server as a check sees it: sessions, and one pane per seat whose process the test owns."""

    def __init__(self):
        self.sessions, self.panes, self.programs = {}, {}, {}
        self.legacy, self.socket = False, None

    # sessions
    def has_session(self, name):
        return name in self.sessions

    def sessions_list(self):
        return list(self.sessions)

    def new_session(self, name, **kwargs):
        assert name not in self.sessions
        self.sessions[name] = f"${len(self.sessions) + 1}"
        return self.sessions[name]

    def kill_session_id(self, ident):
        for name in [n for n, value in self.sessions.items() if value == ident]:
            self.end(name)

    def kill_session(self, name):
        self.end(name)

    def end(self, name):
        del self.sessions[name]
        for pane, (session, _) in list(self.panes.items()):
            if session == name:
                self.close(pane)

    def status_line(self, *args):
        pass

    def session_label(self, session, owner):
        return False

    # panes
    def start(self, session, pane, *, stubborn=False):
        program = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.panes[pane] = (session, program)
        self.programs[pane] = (program, stubborn)
        return program

    def pane(self, ident):
        from types import SimpleNamespace
        found = self.panes.get(ident)
        return SimpleNamespace(id=ident, pid=found[1].pid, dead=False, session=found[0]) if found else None

    def kill_window(self, pane_id, expected_pid=None):
        self.close(pane_id)

    def close(self, pane_id):
        session, program = self.panes.pop(pane_id)
        if not self.programs[pane_id][1]:  # a stubborn program outlives its pane, as one still writing does
            stop(program)

    def started(self):
        return None


def stop(program):
    if program.poll() is None:
        program.kill()
    program.wait(timeout=10)


def launch(seat, server, pane="%7", *, stubborn=False):
    """What qd up leaves: a pane in the seat's session running its program, and launch.json naming both."""
    seat.home.mkdir(parents=True, exist_ok=True)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    program = server.start(seat.spec.session, pane, stubborn=stubborn)
    launched = Launched(pane, program.pid, (post.now() - timedelta(seconds=5)).isoformat(), seat.pool.name,
                        None, [seat.harness.name], "synthetic", harness=seat.harness.name,
                        start=process_start(program.pid))
    launched.write(seat.trusted / "launch.json")
    return program


@pytest.fixture
def world(tmp_path, monkeypatch):
    ship, server = synthetic_ship(tmp_path), Server()
    monkeypatch.setattr(FakeHarness, "version", lambda self: "synthetic")
    monkeypatch.setattr(check, "probe_wake", lambda seat, orders: [Check("human-session waking line", True, "stubbed")])
    monkeypatch.setattr(seatmod, "PROCESS_END_SECONDS", 2.0)
    yield ship, server
    for program, _ in server.programs.values():
        stop(program)


def no_seat_left(ship, server):
    assert server.sessions == {} and server.panes == {}
    assert not list((ship.runtime / "seats").glob("check-*")), "no check seat's home is left"
    assert all(program.poll() is not None for program, _ in server.programs.values()), "every program ended"
    assert seatmod.leftover_seats(ship) == []


STEPS = ["launch", "door", "paste", "task", "turn read", "model"]


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("how", ["fails", "raises"])
def test_a_check_failing_at_any_step_leaves_no_seat(world, monkeypatch, step, how):
    ship, server = world
    seen = {}

    def probe(checked_ship, seat, orders=None, **kwargs):
        seen["seat"] = seat
        launch(seat, server)
        if how == "raises":
            raise RuntimeError(f"synthetic failure at {step}")
        return [Check(name, name != step, "synthetic") for name in STEPS]

    monkeypatch.setattr(check, "probe", probe)
    if how == "raises":
        with pytest.raises(RuntimeError, match=step):
            check.check(ship, "fake", server)
    else:
        assert any(c.passed is False for c in check.check(ship, "fake", server))
    assert seen["seat"].name.startswith("check-fake-")
    no_seat_left(ship, server)


def test_full_check_with_a_held_lock_still_proves_wake_and_keeps_its_evidence(world, monkeypatch):
    ship, server = world
    names = []
    locks = []
    with ExitStack() as holder:
        def run(seat, *, hold=False):
            launch(seat, server, pane=f'%{len(names) + 7}')
            names.append(seat.name)
            brief_change.mark(ship.runtime, seat.name, 'Synthetic brief')
            lock = ship_locks.for_seat_file(seat.trusted, trusted_files.READERS)
            locks.append(lock)
            if hold:
                holder.enter_context(ship_locks.held(lock, 'synthetic'))
            else:
                with ship_locks.held(lock, 'synthetic'):
                    pass
                (seat.trusted / trusted_files.HUMAN_WAKE).write_text('Synthetic wake evidence\n')
            return [Check('synthetic step', True)]

        monkeypatch.setattr(check, 'probe', lambda _, seat, *a, **k: run(seat, hold=True))
        monkeypatch.setattr(check, 'probe_wake', lambda seat, _: run(seat))
        rows = check.check(ship, 'fake', server)
        assert all(row.passed for row in rows)
        assert any(row.name.startswith('proven:') for row in rows)
        assert len(names) == 2 and names[1].startswith('check-wake-')
        assert locks[0].exists() and not locks[1].exists()
        assert any(f'{locks[0].name}: held seat-file lock retained' in str(row) for row in rows)
    assert all(brief_change.told(ship.runtime, name) is None for name in names)
    assert (ship.runtime / 'check' / f'{names[1]}-human-wake.json').read_text() == 'Synthetic wake evidence\n'
    no_seat_left(ship, server)


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_a_check_interrupted_by_a_signal_takes_its_seat_down_and_a_second_signal_waits_for_it(world, monkeypatch, number):
    ship, server = world
    real_down = seatmod.Seat.down
    order = []

    def probe(checked_ship, seat, orders=None, **kwargs):
        launch(seat, server)
        signal.raise_signal(number)  # as a terminal closing, or a tool's timeout, would send it
        pytest.fail("the signal ends the check where it stands")

    def down(seat):
        signal.raise_signal(signal.SIGHUP if number == signal.SIGTERM else signal.SIGTERM)  # held until teardown ends
        order.append("down")
        return real_down(seat)

    monkeypatch.setattr(check, "probe", probe)
    monkeypatch.setattr(seatmod.Seat, "down", down)
    with pytest.raises(check.CheckInterrupted) as raised:
        check.check(ship, "fake", server)
    assert isinstance(raised.value.__context__, check.CheckInterrupted), "the held signal acted once teardown ended"
    assert order == ["down"]
    no_seat_left(ship, server)
    events, _ = check_outcome.collect(ship.runtime)
    assert "interrupted" in str(events)


def leaked(ship, server, *, stubborn=False):
    """What a check killed outright leaves: its seat's home, launch, session and running program."""
    name = "check-fake-d93c"
    spec = seatmod.SeatSpec(name, "qd-" + name, "worker", "fake", ("fake",), cwd=ship.workspace)
    from dataclasses import replace
    from quarterdeck.ship import Session
    treated = replace(ship, sessions={**ship.sessions, spec.session: Session(spec.session, spec.session)},
                      seats={**ship.seats, name: spec})
    seat = seatmod.Seat(treated, spec, server)
    seat.folder.mkdir(parents=True)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    server.new_session(spec.session)
    program = launch(seat, server, stubborn=stubborn)
    with pending.transient_lock(ship.runtime, name) as owned:
        assert owned  # its check is gone: the lock it held is free
    return name, program


def test_a_seat_a_killed_check_left_is_named_in_the_status_line_and_qd_down_removes_it(world, monkeypatch):
    ship, server = world
    name, program = leaked(ship, server)
    words = seatmod.leftover_seats(ship)
    assert words == [f"{name} outlived its qd check: its program still runs; qd down {name}"]
    facts = watch.facts(ship, server, walls=[], login=[])
    assert facts.leftover_seats == words and f"qd down {name}" in facts.line()
    table = watch.render_table({"service": "up", "facts": facts, "seats": [], "usage": [], "open_orders": [],
                                "requests": [], "programs": [], "programs_error": None,
                                "check_outcomes": [], "check_outcome_errors": []})
    assert table[1] == words[0], "qd status names it at the head of its table"
    crowded = watch.Facts("up", 0, 0, 0, leftover_seats=words, pending=["synthetic " * 30] * 3)
    line = crowded.line()
    assert "3 pending" in line and f"qd down {name}" in line and line.endswith(" · qd status")

    monkeypatch.setattr(cli.Tmux, "for_ship", classmethod(lambda cls, ship: server))
    monkeypatch.setattr(cli, "load_ship", lambda args: ship)
    proof = cli.cmd_down(argparse.Namespace(ship=None, seat=name))
    assert proof.startswith(f"{name} down: ") and "process ended" in proof and "home removed" in proof
    assert program.poll() is not None
    no_seat_left(ship, server)
    assert not (ship.runtime / "post" / "transient" / f"{name}.check.json").exists()


def test_a_program_that_outlives_qd_down_keeps_its_home_and_its_name_until_it_has_ended(world, monkeypatch):
    ship, server = world
    # The stubborn program never ends while down watches it, so down's watch runs its whole window whatever its
    # length: shortened for this test alone. What is proved, still ending and the launch kept, does not depend on it.
    monkeypatch.setattr(seatmod, "PROCESS_END_SECONDS", 0.2)
    name, program = leaked(ship, server, stubborn=True)
    proof = seatmod.down_leftover(ship, server, name)
    assert "still ending" in proof and f"qd down {name} again" in proof
    assert (ship.runtime / "trusted" / name / "launch.json").exists(), "nothing proved its end: the launch stays"
    assert seatmod.leftover_seats(ship) == [f"{name} outlived its qd check: its program still runs; qd down {name}"]
    stop(program)
    assert seatmod.leftover_seats(ship) == [f"{name} outlived its qd check: its program has ended; qd down {name}"]
    assert "home removed" in seatmod.down_leftover(ship, server, name)
    no_seat_left(ship, server)


def test_a_check_launch_with_only_legacy_fields_is_still_readable(world):
    ship, server = world
    name, program = leaked(ship, server)
    stop(program)
    path = ship.runtime / "trusted" / name / "launch.json"
    launch = json.loads(path.read_text())
    for field in ("harness", "records_before", "start"):
        del launch[field]
    path.write_text(json.dumps(launch))

    assert seatmod.leftover_seats(ship) == [f"{name} outlived its qd check: its program has ended; qd down {name}"]
    assert "home removed" in seatmod.down_leftover(ship, server, name)
    no_seat_left(ship, server)


def test_a_running_checks_seat_is_neither_named_nor_taken_down(world, monkeypatch):
    ship, server = world
    seen = {}

    def probe(checked_ship, seat, orders=None, **kwargs):
        launch(seat, server)
        seen["line"] = seatmod.leftover_seats(ship)
        with pytest.raises(ShipError, match="its qd check is still running"):
            seatmod.down_leftover(ship, server, seat.name)
        return [Check("synthetic", True)]

    monkeypatch.setattr(check, "probe", probe)
    check.check(ship, "fake", server)
    assert seen["line"] == []
    no_seat_left(ship, server)


@pytest.mark.parametrize("name", ["check-fake-zzzz", "checker", "survivor-1234"])
def test_qd_down_takes_by_name_only_a_check_seat_left_behind(world, name):
    ship, server = world
    with pytest.raises(ShipError, match="no temporary seat left behind"):
        seatmod.down_leftover(ship, server, name)


# -- every temporary seat, by the record temporary_seat writes: a doctor's as much as a check's -------------------

def stuck_down(monkeypatch):
    """A down that cannot close the seat's window, so nothing proves its program ended."""
    def stuck(self, launched):
        raise ShipError("synthetic: the window would not close")
    monkeypatch.setattr(seatmod.Seat, "_retire_window", stuck)


def raised(ship, server, name, purpose, monkeypatch, *, inside=None, stubborn=True):
    """A temporary seat raised as its run raises it, launched, and left behind by a down that fails."""
    spec = seatmod.SeatSpec(name, "qd-" + name, "engineering", "fake", ("fake",), cwd=ship.folder)
    with monkeypatch.context() as patch:
        with pytest.raises(ShipError):
            with seatmod.temporary_seat(ship, server, spec, [], purpose) as seat:
                program = launch(seat, server, stubborn=stubborn)
                if inside is not None:
                    inside(seat)
                stuck_down(patch)
    return seat, program


def test_a_doctor_seat_left_behind_is_named_and_qd_down_takes_it_by_its_own_teardown(world, monkeypatch):
    ship, server = world
    name = "doctor-1a2b"
    seat, program = raised(ship, server, name, "qd doctor", monkeypatch)
    assert seat.folder.is_dir(), "nothing proved its program ended: the home stays"
    words = seatmod.leftover_seats(ship)
    assert words == [f"{name} outlived its qd doctor: its program still runs; qd down {name}"]
    assert f"qd down {name}" in watch.facts(ship, server, walls=[], login=[]).line()
    monkeypatch.setattr(cli.Tmux, "for_ship", classmethod(lambda cls, ship: server))
    monkeypatch.setattr(cli, "load_ship", lambda args: ship)
    stop(program)
    proof = cli.cmd_down(argparse.Namespace(ship=None, seat=name))
    assert proof.startswith(f"{name} down: ") and "home removed" in proof
    assert not seat.folder.exists() and not seat.trusted.exists()
    assert seatmod.leftover_seats(ship) == []


def test_a_live_doctor_runs_seat_is_neither_named_nor_taken_down(world):
    ship, server = world
    spec = seatmod.SeatSpec("doctor-3c4d", "qd-doctor-3c4d", "engineering", "fake", ("fake",), cwd=ship.folder)
    with seatmod.temporary_seat(ship, server, spec, [], "qd doctor") as seat:
        launch(seat, server)
        assert seatmod.leftover_seats(ship) == []
        assert seatmod.is_leftover(ship, seat.name), "qd down takes the name, to refuse it"
        with pytest.raises(ShipError, match="its qd doctor is still running"):
            seatmod.down_leftover(ship, server, seat.name)
    assert not seat.folder.exists() and seatmod.leftover_seats(ship) == []


def test_a_declared_seat_or_an_unrecorded_home_is_no_temporary_seat(world):
    ship, server = world
    (ship.runtime / "seats" / "doctor-5e6f" / "home").mkdir(parents=True)  # no record of a raising: not ours to take
    assert seatmod.leftover_seats(ship) == [] and not seatmod.is_leftover(ship, "doctor-5e6f")
    with pytest.raises(ShipError, match="no temporary seat left behind"):
        seatmod.down_leftover(ship, server, "doctor-5e6f")
    assert (ship.runtime / "seats" / "doctor-5e6f" / "home").is_dir()


def test_an_unreadable_launch_still_retires_transport_and_its_line_says_what_the_person_does(world, monkeypatch):
    ship, server = world
    name = "doctor-7a8b"
    abandoned = []
    real_abandon = pending.abandon
    monkeypatch.setattr(pending, "abandon", lambda runtime, seat, reason, **kw: (
        abandoned.append(seat), real_abandon(runtime, seat, reason, **kw))[1])
    launch_file = ship.runtime / "trusted" / name / "launch.json"
    seat, program = raised(ship, server, name, "qd doctor", monkeypatch,
                           inside=lambda seat: launch_file.write_text("{not json"), stubborn=False)
    assert abandoned == [name], "its transport was retired although its launch could not be read"
    assert seat.folder.is_dir() and launch_file.exists(), "nothing proved its program ended: the home stays"
    cure = (f"its launch is unreadable: end its program, move runtime/trusted/{name}/launch.json aside, "
            f"then qd down {name}")
    assert seatmod.leftover_seats(ship) == [f"{name} outlived its qd doctor: {cure}"]
    with pytest.raises(ShipError) as refused:
        seatmod.down_leftover(ship, server, name)
    assert str(refused.value) == f"{name}: {cure}", "qd down says the same as the line"
    assert program.poll() is not None  # its session ended with its run: the person ends it where it did not
    launch_file.rename(launch_file.with_name("launch.json.aside"))  # the line's own step
    assert seatmod.leftover_seats(ship) == [f"{name} outlived its qd doctor: its program has ended; qd down {name}"]
    assert "home removed" in seatmod.down_leftover(ship, server, name)
    assert not seat.folder.exists() and seatmod.leftover_seats(ship) == []


@pytest.mark.parametrize(("name", "purpose"), [("check-fake-1234", "qd check"), ("doctor-1234", "qd doctor")])
@pytest.mark.parametrize("content", ["null", "[1]", "[]", '"launch"', "7", '{"pid": 1}'])
def test_invalid_launch_shapes_are_named_and_qd_down_gives_the_same_cure(world, monkeypatch, name, purpose, content):
    ship, server = world
    seat, program = raised(ship, server, name, purpose, monkeypatch)
    launch_file = seat.trusted / "launch.json"
    launch_file.write_text(content)
    cure = (f"its launch is unreadable: end its program, move runtime/trusted/{name}/launch.json aside, "
            f"then qd down {name}")
    monkeypatch.setattr(cli.Tmux, "for_ship", classmethod(lambda cls, ship: server))
    monkeypatch.setattr(cli, "load_ship", lambda args: ship)
    args = argparse.Namespace(ship=None, seat=name)

    assert watch.facts(ship, server, walls=[], login=[]).leftover_seats == [f"{name} outlived its {purpose}: {cure}"]
    with pytest.raises(ShipError) as refused:
        cli.cmd_down(args)
    assert str(refused.value) == f"{name}: {cure}"
    assert program.poll() is None and seat.home.is_dir() and launch_file.read_text() == content

    stop(program)
    launch_file.rename(launch_file.with_name("launch.json.aside"))
    assert seatmod.leftover_seats(ship) == [f"{name} outlived its {purpose}: its program has ended; qd down {name}"]
    assert "home removed" in cli.cmd_down(args)
    assert not seat.folder.exists() and seatmod.leftover_seats(ship) == []
