"""A throwaway's lifetime: armed once at its first start, kept by a timer of its own, and at its deadline its exact
service, pinned server and recorded programs ended, its renewals offered, and every new start refused.

Synthetic and local only: an injected wall clock and sleep, a stand-in service holding the real service lock, private
tmux servers of the test's own, and stand-in programs. No provider's program runs and no sign-in is read: the live
sign-in stand-in is an empty file of mode 000 that no test opens.
"""

from __future__ import annotations

import json
import os
from contextlib import ExitStack
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import (check, cli, credential, disposable_lease as lease, pool_fence, seat as seatmod, service,
                         servicectl, setup, ship as shipmod, trusted_files)
from quarterdeck.ship import ShipError
from quarterdeck.tmux import Tmux
from tests.conftest import socket_parent
from tests.unit.test_stop_owner_lifetime import stand_in

SHIP = """[ship]
name = "throwaway"
operator = "operator"
code = "checkout"

[pools.claude-x]
provider = "anthropic"
config_dir = "{claude}"

[pools.fake]
provider = "synthetic"

[sessions.office]
title = "Office"
human = true

[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "fake"
model = "fake-1"
"""
SLEEPER = "import signal; signal.pause()"
SAFETY = 60  # seconds: only a guard against a hung test; every wait below ends on its event


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def world(tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(lease, "clock", clock)
    host = tmp_path / "host" / ".claude"
    host.mkdir(parents=True)
    os.close(os.open(host / ".credentials.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o000))  # never opened
    origin = tmp_path / "origin"
    origin.mkdir()
    (origin / "ship.toml").write_text(SHIP.format(claude=host))
    before = sorted((entry.name, entry.lstat().st_mtime_ns, entry.lstat().st_ino) for entry in host.iterdir())

    def throwaway(name, socket=None, life=None):
        root = tmp_path / name
        root.mkdir(mode=0o700)
        folder = root / "throwaway"
        folder.mkdir()
        (folder / "ship.toml").write_text((origin / "ship.toml").read_text())
        pool_fence.mark(root, life=life)
        pool_fence.stage_copy(root, folder, origin, socket=socket)
        return SimpleNamespace(root=root, folder=folder, ship=shipmod.load(folder))

    yield SimpleNamespace(clock=clock, throwaway=throwaway, tmp=tmp_path)
    after = sorted((entry.name, entry.lstat().st_mtime_ns, entry.lstat().st_ino) for entry in host.iterdir())
    assert after == before, "the live sign-in stood still"


def record(root: Path) -> dict:
    return json.loads((root / pool_fence.SCRATCH / pool_fence.RECORD).read_text())


def rewrite(root: Path, change) -> None:
    with pool_fence._locked(root):
        scratch = pool_fence._read(root)
        change(scratch.data)
        pool_fence._write(scratch)


def parsed(folder: Path, *words: str):
    args = cli.build_parser().parse_args(["--ship", str(folder), *words])
    return args


def sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", SLEEPER], stdin=subprocess.DEVNULL, start_new_session=True)


def private_server(title: str) -> Tmux:
    server = Tmux.private(socket_parent())
    server.new_session(title)
    return server


# -- the lease ---------------------------------------------------------------------------


def test_a_marked_scratch_starts_with_an_unarmed_thirty_minute_lease(world):
    t = world.throwaway("a")
    assert record(t.root)["lease"] == dict(life=30 * 60, armed_at=None, deadline=None)
    assert not lease.timer_held(t.root), "nothing runs until the first start"
    assert lease.refusal(t.folder) is None


def test_the_shared_pane_launch_refuses_an_unarmed_lease(world):
    t = world.throwaway("a")
    stub = SimpleNamespace(ship=t.ship, name="desk")
    before = record(t.root)
    with pytest.raises(ShipError, match="desk's launch refused: .*lease.*is not armed"):
        seatmod.Seat._open_window(stub, ["true"], {}, "")
    assert record(t.root) == before
    assert not lease.timer_held(t.root)


@pytest.mark.parametrize("names", [(), ("desk",)], ids=["whole ship", "one seat"])
def test_qd_up_arms_before_its_first_seat_and_the_timer_ends_it(world, monkeypatch, names):
    tmux = Tmux.private(socket_parent())
    t = world.throwaway("a", socket=tmux.socket)
    monkeypatch.setattr(Tmux, "for_ship", lambda ship: tmux)
    monkeypatch.setattr(service, "start", lambda ship: "synthetic service")
    open_window = seatmod.Seat._open_window
    expected = dict(life=1800, armed_at=world.clock.now, deadline=world.clock.now + 1800)
    openings = []

    def checked_opening(seat, *args, **kwargs):
        assert record(t.root)["lease"] == expected
        assert lease.timer_held(t.root)
        openings.append(seat.name)
        return open_window(seat, *args, **kwargs)

    monkeypatch.setattr(seatmod.Seat, "_open_window", checked_opening)
    try:
        lines = cli.cmd_up(parsed(t.folder, "up", *names))
        assert openings == ["desk"] and any(line.startswith("desk up") for line in lines)
        launched = seatmod.Seat(t.ship, t.ship.seat("desk"), tmux).launched()
        assert seatmod.process_alive(launched.pid, launched.start)
        world.clock.now = expected["deadline"]
        assert lease.run_timer(t.root) == "expired"
        assert not seatmod.process_alive(launched.pid, launched.start)
        row = json.loads((t.root / pool_fence.SCRATCH / lease.RECEIPT).read_text())["ships"]["throwaway"]
        assert row["server"] and all(word.endswith(" ended") for word in row["server"])
        assert not tmux.sessions()
    finally:
        assert tmux.close()


def test_the_first_start_arms_the_lease_and_its_timer_and_nothing_later_moves_it(world, lease_timer):
    t = world.throwaway("a")
    lease.admit(t.ship, "service start")
    armed = record(t.root)["lease"]
    assert armed == dict(life=1800, armed_at=world.clock.now, deadline=world.clock.now + 1800)
    assert lease.timer_held(t.root) and len(lease_timer.held) == 1, "the timer holds its lock before the start goes on"
    # A seat's launch, a restart, a rerun of the factory's mark, a second gate: the same deadline, the same one timer.
    world.clock.now += 600
    lease.admit(t.ship, "desk's launch")
    pool_fence.mark(t.root)
    lease.admit(t.ship, "service start")
    assert record(t.root)["lease"] == armed and len(lease_timer.held) == 1


def test_a_life_is_chosen_before_the_first_start_and_fixed_by_it(world):
    t = world.throwaway("a", life=45 * 60)
    lease.set_life(t.root, 60 * 60)  # chosen again before anything started: accepted
    pool_fence.mark(t.root, life=60 * 60)  # a rerun naming the same life: harmless
    lease.admit(t.ship, "service start")
    assert record(t.root)["lease"]["deadline"] == world.clock.now + 3600
    with pytest.raises(ShipError, match="never changed after it"):
        lease.set_life(t.root, 2 * 60 * 60)
    with pytest.raises(ShipError, match="never changed after it"):
        pool_fence.mark(t.root, life=2 * 60 * 60)
    lease.set_life(t.root, 3600)
    assert record(t.root)["lease"]["life"] == 3600
    assert lease.life_seconds("480") == 8 * 3600 and lease.life_seconds(" 1 ") == 60
    for wrong in ("0", "481", "ten", "1.5", None):
        with pytest.raises(ShipError):
            lease.life_seconds(wrong)


def test_a_timer_that_does_not_hold_its_lock_refuses_the_start_and_extends_nothing(world, monkeypatch):
    t = world.throwaway("a")
    standing = lease.spawn
    monkeypatch.setattr(lease, "spawn", lambda root: SimpleNamespace(poll=lambda: 1))
    with pytest.raises(ShipError, match="service start refused: .*timer exited at once"):
        lease.admit(t.ship, "service start")
    deadline = record(t.root)["lease"]["deadline"]
    assert deadline == world.clock.now + 1800, "armed before the timer: a refused start cannot buy a later deadline"
    monkeypatch.setattr(lease, "spawn", standing)
    world.clock.now += 100
    lease.admit(t.ship, "service start")
    assert record(t.root)["lease"]["deadline"] == deadline


LEASES = {
    "missing": lambda data: data.pop("lease"),
    "half armed": lambda data: data["lease"].update(armed_at=5.0),
    "moved deadline": lambda data: data["lease"].update(armed_at=5.0, deadline=5.0 + 7200),
    "endless life": lambda data: data["lease"].update(life=10 ** 9),
}


@pytest.mark.parametrize("form", sorted(LEASES))
def test_a_marked_scratch_without_a_whole_lease_is_refused_never_run_as_ordinary(world, form):
    t = world.throwaway("a")
    rewrite(t.root, LEASES[form])
    with pytest.raises(ShipError, match="lifetime"):
        lease.admit(t.ship, "service start")
    assert not lease.timer_held(t.root)
    assert "lifetime" in lease.refusal(t.folder)
    assert "lifetime" in cli.lease_refusal(parsed(t.folder, "up"))
    assert cli.lease_refusal(parsed(t.folder, "status")) is None, "reading it remains"
    assert pool_fence.root_of(t.folder) == t.root, "still a throwaway, never an ordinary ship"


# -- after the deadline ------------------------------------------------------------------


def test_past_the_deadline_every_start_and_new_work_is_refused(world, monkeypatch):
    t = world.throwaway("a")
    lease.admit(t.ship, "service start")
    world.clock.now += 1800
    with pytest.raises(lease.Expired, match="reached the end of its life"):
        lease.admit(t.ship, "service start")
    with pytest.raises(lease.Expired):
        servicectl.start(t.ship)  # the detached bootstrap
    with pytest.raises(lease.Expired):
        check.check(t.ship, "fake", None, minimal=True)
    with pytest.raises(lease.Expired):  # every pane: qd up, restart, fresh, and the service's queued relaunches
        seatmod.Seat._open_window(SimpleNamespace(ship=t.ship, name="desk"), ["true"], {}, "")
    # A service pass after the life does nothing of its duties, and says so once.
    logged = []
    stub = SimpleNamespace(runtime=t.ship.runtime, ship=t.ship, release_earlier_installer=lambda: None,
                           log=lambda *words, **data: logged.append(data),
                           rebind=lambda: pytest.fail("a pass after the life did work"))
    service.Service._tick(stub)
    service.Service._tick(stub)
    assert [entry["step"] for entry in logged] == ["lifetime"]
    assert not (t.ship.runtime / "service.lock").exists(), "nothing was started"


REFUSED = [("up",), ("up", "desk"), ("restart", "desk"), ("fresh", "desk"), ("fresh-ready", "desk"),
           ("post", "order", "--to", "desk", "work"), ("submit", "desk"), ("set", "desk", "model=x"), ("service",),
           ("check", "claude"), ("sync",), ("attach",), ("attach", "--follow", "--fit"), ("doctor",),
           ("doctor", "--fix"), ("profile-status",), ("press", "desk", "1. Yes"), ("type", "desk", "line")]
ALLOWED = [("status",), ("status", "--line"), ("watch", "desk"), ("ls",), ("thread", "ord-1"), ("inbox", "desk"),
           ("brief", "desk"), ("ledger",), ("controls", "desk"), ("down",), ("down", "desk"), ("stop", "desk"),
           ("credential", "release", "desk"), ("set-aside", "desk", "journal"), ("service", "--settle-barrier"),
           ("attach", "--follow")]


def test_after_the_life_only_reading_and_exact_cleanup_remain_at_the_cli(world, capsys):
    t = world.throwaway("a")
    lease.admit(t.ship, "service start")
    assert all(cli.lease_refusal(parsed(t.folder, *words)) is None for words in REFUSED + ALLOWED), "within its life"
    world.clock.now += 1800
    for words in REFUSED:
        assert "reached the end of its life" in (cli.lease_refusal(parsed(t.folder, *words)) or ""), words
    for words in ALLOWED:
        assert cli.lease_refusal(parsed(t.folder, *words)) is None, words
    assert cli.main(["--ship", str(t.folder), "up"]) == 2
    assert "reached the end of its life" in capsys.readouterr().err
    assert not t.ship.runtime.exists(), "the refused verb ran nothing"


def test_a_named_drill_sync_or_upgrade_is_refused_after_the_life_on_one_resolution(world, monkeypatch, capsys):
    """needs_ship says whether bare qd may choose the default; a drill named to a ship takes that ship all the same.
    The CLI resolves the named folder once and the handoff, the lease check and the verb share it."""
    from unittest.mock import Mock
    from quarterdeck import drill, install
    t = world.throwaway("a")
    lease.admit(t.ship, "service start")
    world.clock.now += 1800
    monkeypatch.delenv("QD_SHIP", raising=False)
    monkeypatch.delenv("QD_SEAT", raising=False)
    assert cli.lease_refusal(cli.build_parser().parse_args(["drill"])) is None, "a bare drill uses its own practice ship"
    find = Mock(wraps=shipmod.find)
    ran = Mock(side_effect=AssertionError("a refused verb ran"))
    monkeypatch.setattr(cli.shipmod, "find", find)
    monkeypatch.setattr(install, "handoff", Mock())
    monkeypatch.setattr(drill, "run", ran)
    monkeypatch.setattr(install, "upgrade", ran)
    for words, environment in ((["--ship", str(t.folder), "drill"], False), (["drill"], True),
                               (["--ship", str(t.folder), "sync"], False), (["upgrade"], True)):
        find.reset_mock()
        if environment:
            monkeypatch.setenv("QD_SHIP", str(t.folder))
        else:
            monkeypatch.delenv("QD_SHIP", raising=False)
        assert cli.main(words) == 2, words
        assert "reached the end of its life" in capsys.readouterr().err, words
        find.assert_called_once()
    ran.assert_not_called()


def test_a_marked_project_past_its_life_takes_no_setup_init_or_raise(world, monkeypatch):
    project = world.tmp / "project"
    project.mkdir(mode=0o700)
    pool_fence.mark(project)
    monkeypatch.setattr(setup.Operations, "project_folder", lambda self: project)
    assert cli.project_lease_refusal() is None
    setup.refuse_expired_project(project)
    rewrite(project, lambda data: data["lease"].update(armed_at=world.clock.now, deadline=world.clock.now + 1800))
    world.clock.now += 1800
    assert "end of its life" in cli.project_lease_refusal()
    for words in (["setup"], ["init"]):
        args = cli.build_parser().parse_args(words)
        assert "end of its life" in cli.lease_refusal(args), words
    assert "end of its life" in cli.lease_refusal(SimpleNamespace(run=cli.cmd_raise))
    with pytest.raises(ShipError, match="end of its life"):
        setup.first_step(SimpleNamespace(), operations=setup.Operations())
    with pytest.raises(ShipError, match="end of its life"):
        setup.disposable_root(project, False)
    fresh = world.tmp / "fresh"
    fresh.mkdir(mode=0o700)
    monkeypatch.setattr(setup.ships, "candidates", lambda project: [])
    assert setup.disposable_root(fresh, True, "45") == fresh.resolve()
    assert record(fresh)["lease"] == dict(life=45 * 60, armed_at=None, deadline=None)
    assert setup.disposable_root(fresh, False, "50") == fresh.resolve(), "a later setup there chooses again, unarmed"
    assert record(fresh)["lease"]["life"] == 50 * 60
    unmarked = world.tmp / "plain"
    unmarked.mkdir()
    setup.refuse_expired_project(unmarked)
    with pytest.raises(ShipError, match="only for a throwaway"):
        setup.disposable_root(unmarked, False, "45")


# -- the timer ---------------------------------------------------------------------------


@pytest.mark.parametrize("held", ["dead", "running"])
def test_the_timer_ends_exactly_what_its_scratch_recorded_at_the_deadline(world, monkeypatch, held):
    own, adjacent = private_server("Throwaway"), private_server("Adjacent")
    program, bystander, temporary_program = sleeper(), sleeper(), sleeper()
    stack = ExitStack()
    try:
        t = world.throwaway("a", socket=own.socket)
        child = None
        if held == "running":  # a service holding the real lock of this runtime, ending on SIGTERM
            runtime, child = stack.enter_context(stand_in(t.folder, response="exit"))
            assert servicectl.holder(runtime) == child.pid
        neighbor = world.throwaway("b", socket=adjacent.socket)
        lease.admit(t.ship, "service start")
        lease.pin_server(t.ship, own)
        lease.pin_server(t.ship, own)  # a second launch on the same server pins nothing new
        world.clock.now += 600
        lease.admit(neighbor.ship, "service start")
        lease.pin_server(neighbor.ship, adjacent)
        server_pid = own.server_pid()
        pins = record(t.root)["ships"]["throwaway"]["servers"]
        assert pins == [dict(socket=own.socket, pid=server_pid, start=seatmod.process_start(server_pid),
                             socket_identity=list(pool_fence._identity(Path(own.socket).lstat())))]
        # A qd check's temporary seat, its launch proved, beside the declared seat.
        name = "check-fake-1"
        (t.ship.runtime / "seats" / name).mkdir(parents=True)
        trusted_files.make(t.ship.runtime, name)
        trusted_files.path(t.ship.runtime, name, seatmod.TEMPORARY).write_text(json.dumps(
            dict(purpose="qd check", harness="fake", pool="fake", human=False)))
        launches = {"desk": SimpleNamespace(pid=program.pid, start=seatmod.process_start(program.pid)),
                    name: SimpleNamespace(pid=temporary_program.pid,
                                          start=seatmod.process_start(temporary_program.pid))}
        monkeypatch.setattr(seatmod, "_temporary_launch", lambda ship, seat: dict(
            pid=launches[seat].pid, start=launches[seat].start, pool="fake", harness="fake"))

        class Seat:
            def __init__(self, ship, spec, tmux):
                self.name, self.spec = spec.name, spec

            def launched(self):
                return launches.get(self.name)

        monkeypatch.setattr(seatmod, "Seat", Seat)
        offered = []

        def carry(ship, seats, *, wait):
            assert wait == credential.TEARDOWN_WAIT, "a held lock is polled within the shared short bound"
            offered.append(({seat.name for seat in seats},
                            program.poll() is not None and temporary_program.poll() is not None,
                            seatmod.process_alive(server_pid, pins[0]["start"])))
            return ["desk: no renewal to carry"], []

        monkeypatch.setattr(credential, "carry_before_teardown", carry)
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            world.clock.now += seconds

        monkeypatch.setattr(lease, "sleep", sleep)
        world.clock.now -= 600
        assert lease.run_timer(t.root) == "expired"
        if child is not None:
            child.wait(timeout=SAFETY)
            assert not servicectl.locked(t.ship.runtime)
        assert sleeps and max(sleeps) <= lease.POLL and world.clock.now >= 1_000_000.0 + 1800
        assert not seatmod.process_alive(server_pid, pins[0]["start"]), "the pinned server ended"
        assert adjacent.sessions() == ["Adjacent"], "the adjacent throwaway's server is untouched"
        program.wait(timeout=SAFETY)
        temporary_program.wait(timeout=SAFETY)
        assert bystander.poll() is None, "a process the scratch never recorded is untouched"
        assert offered == [({"desk", name}, True, False)], "offered once, after every program and the server ended"
        receipt = json.loads((t.root / pool_fence.SCRATCH / lease.RECEIPT).read_text())
        row = receipt["ships"]["throwaway"]
        assert row["service"].startswith("service stopped" if held == "running" else "service was not running")
        assert row["server"] == [f"server {server_pid} on {own.socket} ended"]
        assert sorted(row["programs"]) == sorted([f"desk: program {program.pid} ended",
                                                  f"{name}: program {temporary_program.pid} ended"])
        assert row["temporary"] == [name] and row["kept"] == []
        assert receipt["kept_scratch"]["path"] == str(t.root)
        assert any(name in reason for reason in receipt["kept_scratch"]["reasons"]), "the temporary seat left is named"
        assert receipt["deadline"] == 1_000_000.0 + 1800 and receipt["remaining"][-1].endswith(
            "nothing was deleted; remove the folder when its evidence is no longer needed")
        assert t.folder.is_dir() and (t.ship.runtime / "seats" / name).is_dir(), "expiry deletes nothing"
        # Afterwards: no start, the neighbor within its own life, and a rerun of the timer harmless.
        with pytest.raises(lease.Expired):
            lease.admit(t.ship, "desk's launch")
        lease.admit(neighbor.ship, "desk's launch")
        assert lease.run_timer(t.root) == "already expired"
    finally:
        stack.close()
        for process in (program, bystander, temporary_program):
            if process.poll() is None:
                process.kill()
            process.wait(timeout=SAFETY)
        assert own.close() and adjacent.close()


def test_a_server_at_the_pinned_path_with_another_identity_is_held_untouched(world, monkeypatch):
    first = private_server("Throwaway")
    t = world.throwaway("a", socket=first.socket)
    lease.pin_server(t.ship, first)
    pinned = record(t.root)["ships"]["throwaway"]["servers"][0]
    # The pinned server is gone; another of this user's servers now answers at the same path.
    assert first.close()
    other = private_server("Other")
    try:
        rewrite(t.root, lambda data: data["ships"]["throwaway"].update(socket=other.socket, servers=[
            dict(pinned, socket=other.socket)]))
        lines, proved = lease.end_servers(record(t.root)["ships"]["throwaway"])
        assert lines[0] == f"server {pinned['pid']} on {other.socket} had ended"
        assert f"server {other.server_pid()} answers on {other.socket} but was never pinned" in lines[1]
        assert not proved and other.sessions() == ["Other"], "held and named, never acted on"
        # A query that fails proves nothing: a pinned identity still alive is ended by its pid and start alone.
        stray = sleeper()
        try:
            alive = dict(socket=str(world.tmp / "gone" / "s"), pid=stray.pid, start=seatmod.process_start(stray.pid),
                         socket_identity=[0, 0])
            line, ended = lease._end_pinned(alive)
            assert ended and line.endswith("ended on SIGTERM") and stray.wait(timeout=SAFETY) == -signal.SIGTERM
        finally:
            if stray.poll() is None:
                stray.kill()
                stray.wait(timeout=SAFETY)
    finally:
        assert other.close()


def test_a_second_timer_exits_at_once_and_the_timer_leaves_with_its_root(world, lease_timer, monkeypatch):
    t = world.throwaway("a")
    lease.admit(t.ship, "service start")
    named = (t.root / pool_fence.SCRATCH / lease.TIMER_RECORD).read_text()
    assert lease.main(str(t.root)) == lease.DUPLICATE, "the fixture's stand-in holds the lock: a duplicate says so"
    assert (t.root / pool_fence.SCRATCH / lease.TIMER_RECORD).read_text() == named, "and names no owner of its own"
    monkeypatch.setattr(lease, "sleep", lambda seconds: os.rename(t.root, world.tmp / "moved"))
    assert lease.run_timer(t.root) == "root gone"
    assert not (world.tmp / "moved" / pool_fence.SCRATCH / lease.RECEIPT).exists()


def test_an_unarmed_or_already_expired_scratch_gives_the_timer_nothing_to_do(world):
    t = world.throwaway("a")
    assert lease.run_timer(t.root) == "not armed"
    lease.admit(t.ship, "service start")
    (t.root / pool_fence.SCRATCH / lease.RECEIPT).write_text("{}\n")
    assert lease.run_timer(t.root) == "already expired"


def test_the_real_timer_starts_detached_and_ends_an_expired_scratch(world, monkeypatch):
    """The production spawn: a process of its own takes the lock, expires the scratch whose deadline has passed, writes
    the receipt and leaves. Every wait ends on its event."""
    own, adjacent = private_server("Throwaway"), private_server("Adjacent")
    try:
        t = world.throwaway("a", socket=own.socket)
        lease.pin_server(t.ship, own)
        server_pid = own.server_pid()
        past = time.time() - 120
        rewrite(t.root, lambda data: data["lease"].update(armed_at=past, deadline=past + 60, life=60))
        monkeypatch.setattr(lease, "spawn", lease._spawn)
        monkeypatch.setattr(lease, "clock", time.time)  # the timer reads wall time; so does this test from here
        lease.ensure_timer(t.root)  # returns once the real timer holds its lock
        receipt = t.root / pool_fence.SCRATCH / lease.RECEIPT
        deadline = time.monotonic() + SAFETY
        while lease.timer_held(t.root):
            assert time.monotonic() < deadline, "the timer finished"
            time.sleep(0.05)
        done = json.loads(receipt.read_text())
        timer = json.loads((t.root / pool_fence.SCRATCH / lease.TIMER_RECORD).read_text())
        assert timer["pid"] != os.getpid()
        row = done["ships"]["throwaway"]
        assert row["service"] == "service was not running"
        assert row["server"] == [f"server {server_pid} on {own.socket} ended"]
        assert not seatmod.process_alive(server_pid, record(t.root)["ships"]["throwaway"]["servers"][0]["start"])
        assert adjacent.sessions() == ["Adjacent"]
        out = (t.root / pool_fence.SCRATCH / lease.TIMER_OUT).read_text()
        assert "lifetime timer: expired" in out
        assert f"gate {os.getpid()}: starting the lifetime timer " in out, "the gate records where it started the timer"
        with pytest.raises(lease.Expired):
            lease.admit(t.ship, "service start")
    finally:
        assert own.close() and adjacent.close()
