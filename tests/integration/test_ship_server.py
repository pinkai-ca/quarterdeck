"""A ship on its own tmux server, and a ship moved there from tmux's default server, on private servers only.

The ship's own server here is a real tmux server on the ship's socket, in a short folder of this
session's private root; tmux's default server is stood in for by the private ``tmux`` fixture.
Every cleanup names its socket with -S.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from quarterdeck import cli, install, seat as seatmod, ship as shipmod, tmux as tmuxmod, watch
from quarterdeck.ship import ShipError
from quarterdeck.tmux import Tmux, ship_socket

from ..conftest import ROOT, TEST_TICK
from tests.own_tmux_servers import OwnServers


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def ship(monkeypatch):
    """The drydock in a short folder, so that its own socket fits; its server is ended by its path."""
    folder = Path(tempfile.mkdtemp(prefix="h", dir=os.environ["TMUX_TMPDIR"])) / "dd"
    shutil.copytree(ROOT / "ships" / "drydock", folder)
    file = folder / "ship.toml"
    file.write_text(shipmod.edit(file.read_text(), "ship", "tick", TEST_TICK))
    monkeypatch.delenv("QD_TMUX_SOCKET", raising=False)
    monkeypatch.delenv("QD_SEAT", raising=False)
    monkeypatch.setenv("QD_SHIP", str(folder))
    monkeypatch.setattr(install, "handoff", lambda folder, argv: None)
    loaded = shipmod.load(folder)
    try:
        yield loaded
    finally:
        socket = ship_socket(loaded)
        if socket.exists():
            subprocess.run(["tmux", "-S", str(socket), "kill-server"], capture_output=True, timeout=10)
        shutil.rmtree(folder.parent)


def program_environment(pid: int, seconds: float = 10) -> dict[str, str]:
    """The pane's process environment once launch.sh has handed over to the program."""
    deadline = time.monotonic() + seconds
    while True:
        raw = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
        found = dict(item.split("=", 1) for item in raw.split("\0") if "=" in item)
        if "QD_SEAT" in found or time.monotonic() >= deadline:
            return found
        time.sleep(0.05)


def test_a_seat_runs_on_the_ships_own_server_and_cannot_reach_it_by_TMUX(ship, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")  # what a server started from a Claude seat would carry
    server = Tmux.for_ship(ship)
    socket = ship_socket(ship)
    assert server.ship and not server.legacy and server.socket == str(socket)
    captain = seatmod.Seat(ship, ship.seat("captain"), server)
    try:
        captain.up(resume=False)
        assert socket.is_socket() and (socket.parent.stat().st_mode & 0o777) == 0o700
        listed = subprocess.run(["tmux", "-S", str(socket), "list-sessions", "-F", "#{session_name}"],
                                capture_output=True, text=True, timeout=10).stdout.split()
        assert "Bridge" in listed
        env = program_environment(captain.pane().pid)
        assert "TMUX" not in env and "TMUX_PANE" not in env and "CLAUDE_CODE_CHILD_SESSION" not in env
        first = Path(env["TMUX_TMPDIR"])
        assert first.parent == captain.folder / "tmux" and not list(first.iterdir())
        assert (first.stat().st_mode & 0o777) == 0o700 and (first.parent.stat().st_mode & 0o777) == 0o700
        assert env["QD_TMUX_SOCKET"] == str(socket) and env["QD_SEAT"] == "captain"
        monkeypatch.setenv("QD_TMUX_SOCKET", env["QD_TMUX_SOCKET"])
        assert Tmux.for_ship(ship).socket == str(socket)  # qd inside the seat finds the same server
        monkeypatch.delenv("QD_TMUX_SOCKET")

        captain.down()
        captain.up(resume=False)  # each launch its own folder; the earlier, empty, is gone
        again = Path(program_environment(captain.pane().pid)["TMUX_TMPDIR"])
        assert again != first and again.parent == first.parent and not first.exists()
    finally:
        seatmod.bring_down(ship, server)


@pytest.mark.parametrize("whole_ship", [False, True])
def test_new_detached_crew_windows_use_the_session_default(ship, whole_ship):
    server = Tmux.for_ship(ship)
    ordinary = server.new_session("Ordinary")
    server.run("set-option", "-g", "default-size", "83x27")
    names = ("captain", "desk", "worker-1")
    seats = [seatmod.Seat(ship, ship.seat(name), server) for name in names]
    try:
        if whole_ship:
            seatmod.bring_up(ship, server)
        else:
            for seat in seats:
                seat.up(resume=False)

        for seat in seats:
            session = f"={seat.session.title}:"
            expected = "83x27" if seat.session.human else "120x30"
            local = server.run("show-options", "-qv", "-t", session, "default-size").strip()
            assert local == ("" if seat.session.human else expected)
            assert server.run("display-message", "-p", "-t", seat.pane().id,
                              "#{session_attached} #{pane_width}x#{pane_height}").strip() == f"0 {expected}"
        assert server.run("show-options", "-gv", "default-size").strip() == "83x27"
        assert not server.run("show-options", "-qv", "-t", ordinary.id, "default-size").strip()
    finally:
        seatmod.bring_down(ship, server)
        server.kill_session_id(ordinary)


@pytest.mark.parametrize("whole_ship", [False, True])
def test_declared_size_precedes_the_first_program_in_a_new_crew_window(ship, whole_ship, monkeypatch):
    file = ship.folder / "ship.toml"
    file.write_text(shipmod.edit(file.read_text(), "sessions.crew", "window_size", "318x71"))
    ship = shipmod.load(ship.folder)
    server = Tmux.for_ship(ship)
    worker = seatmod.Seat(ship, ship.seat("worker-1"), server)
    observed = ship.folder / "first-size"
    launch = seatmod.launch_script

    def measure(name, words):
        script = launch(name, words)
        if name == worker.name:
            return f"stty size > {shlex.quote(str(observed))}\n" + script
        return script

    monkeypatch.setattr(seatmod, "launch_script", measure)
    try:
        if whole_ship:
            seatmod.bring_up(ship, server)
        else:
            worker.up(resume=False)
        pane = worker.pane()
        assert observed.read_text().strip() == "71 318"
        assert (pane.width, pane.height) == (318, 71)
        assert server.run("show-options", "-wv", "-t", pane.id, "window-size").strip() == "manual"
        assert server.run("show-options", "-v", "-t", pane.id, "default-size").strip() == "120x30"
    finally:
        seatmod.bring_down(ship, server)


@pytest.mark.parametrize("fixed", [False, True])
def test_an_existing_crew_session_keeps_its_window_default(ship, fixed):
    if fixed:
        file = ship.folder / "ship.toml"
        file.write_text(shipmod.edit(file.read_text(), "sessions.bridge", "window_size", "318x71"))
        ship = shipmod.load(ship.folder)
    server = Tmux.for_ship(ship)
    captain = seatmod.Seat(ship, ship.seat("captain"), server)
    session = server.new_session(captain.session.title, env={"QD_SHIP": str(ship.folder)}, default_size="91x29")
    try:
        existing = server.new_window(captain.session.title, "existing", ship.cwd_of(captain.spec), ["cat"])
        server.run("resize-window", "-t", existing.id, "-x", "65", "-y", "13")
        captain.up(resume=False)
        assert server.run("show-options", "-qv", "-t", session.id, "default-size").strip() == "91x29"
        expected = "318x71" if fixed else "91x29"
        assert server.run("display-message", "-p", "-t", captain.pane().id,
                          "#{session_attached} #{pane_width}x#{pane_height}").strip() == f"0 {expected}"
        assert server.run("display-message", "-p", "-t", existing.id,
                          "#{pane_width}x#{pane_height}").strip() == "65x13"
    finally:
        seatmod.bring_down(ship, server)


def unit_listed(unit: str) -> bool:
    shown = subprocess.run(["systemctl", "--user", "list-units", "--all", "--no-legend", "--plain", unit],
                           capture_output=True, text=True, timeout=10)
    return any(line.split()[:1] == [unit] for line in shown.stdout.splitlines())


def test_the_ships_server_is_born_in_a_scope_of_its_own_and_its_scope_ends_with_it(ship):
    # The throwaway ship is built as every test here builds it: a drydock copy whose Tmux.for_ship is the ship's
    # OWN server (ship=True, not legacy) on its socket under the ship's runtime, in this session's private
    # TMUX_TMPDIR root. That is the server the wrap is for; a named private server is never wrapped.
    from types import SimpleNamespace
    from quarterdeck import servicectl
    from quarterdeck.jail_environment import unjailed_environment

    words, why = servicectl.scoped(SimpleNamespace(name=ship.name), unjailed_environment(os.environ),
                                   kind="tmux-server")
    if why:
        pytest.skip(f"the user's service manager cannot be reached here, so no scope can be made: {why}")
    server = Tmux.for_ship(ship)
    socket = ship_socket(ship)
    assert server.ship and not server.legacy and not socket.exists()
    captain = seatmod.Seat(ship, ship.seat("captain"), server)
    try:
        proof = captain.up(resume=False)
        found = re.search(r"tmux server started in its own scope (qd-tmux-server-[A-Za-z0-9_.-]+\.scope)", proof)
        assert found, proof
        unit = found.group(1)
        pid = int(subprocess.run(["tmux", "-S", str(socket), "display-message", "-p", "#{pid}"],
                                 capture_output=True, text=True, timeout=10).stdout)
        cgroup = Path(f"/proc/{pid}/cgroup").read_text()
        assert f"/{unit}" in cgroup, cgroup
        assert unit_listed(unit)
    finally:
        # Only through its own private socket: never the operator's server, never a bare kill-server.
        subprocess.run(["tmux", "-S", str(socket), "kill-server"], capture_output=True, timeout=10)
    deadline = time.monotonic() + 10
    while unit_listed(unit) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not unit_listed(unit), f"{unit} outlived its server"


def test_a_private_tmux_folder_open_to_others_refuses_the_launch(ship):
    server = Tmux.for_ship(ship)
    captain = seatmod.Seat(ship, ship.seat("captain"), server)
    folder = captain.folder / "tmux"
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    try:
        with pytest.raises(tmuxmod.TmuxError, match="mode 755"):
            captain.up(resume=False)
        assert (folder.stat().st_mode & 0o777) == 0o755 and not list(folder.iterdir())
    finally:
        seatmod.bring_down(ship, server)


def test_a_ship_in_two_places_starts_nothing_more(ship, tmux, monkeypatch):
    server = Tmux.for_ship(ship)
    captain = seatmod.Seat(ship, ship.seat("captain"), server)
    try:
        captain.up(resume=False)
        tmux.new_session("Crew", env={"QD_SHIP": str(ship.folder)})  # the stand-in default server holds another
        monkeypatch.setattr(tmuxmod, "_default_sockets", lambda: [Path(tmux.socket)])
        resolved = Tmux.for_ship(ship)
        assert resolved.socket == str(ship_socket(ship))  # its own server holds a session: that one is used
        worker = seatmod.Seat(ship, ship.seat("worker-1"), resolved)
        with pytest.raises(ShipError, match="runs in two places"):
            worker.up(resume=False)
        assert not worker.is_up and "Crew" not in resolved.sessions()
    finally:
        seatmod.bring_down(ship, server)


def test_a_ship_on_the_default_server_keeps_running_there_until_one_down_and_up(ship, tmux, monkeypatch, capsys):
    monkeypatch.setattr(tmuxmod, "_default_sockets", lambda: [Path(tmux.socket)])
    assert not Tmux.for_ship(ship).legacy  # nothing of this ship there yet: its own server
    tmux.new_session("Bridge", env={"QD_SHIP": str(ship.folder)})
    tmux.new_session("Bridge of another ship", env={"QD_SHIP": "/elsewhere"})
    found = Tmux.for_ship(ship)
    assert found.legacy and found.socket == tmux.socket

    captain = seatmod.Seat(ship, ship.seat("captain"), found)
    captain.up(resume=False)  # a launch before the move goes where the ship is, with the clean environment
    assert captain.pane() is not None and not Path(ship_socket(ship)).exists()
    env = program_environment(captain.pane().pid)
    assert "TMUX" not in env and env["QD_TMUX_SOCKET"] == tmux.socket  # told the server it runs on, explicitly
    worker = seatmod.Seat(ship, ship.seat("worker-1"), found)
    worker.up(resume=False)  # a newly created crew session on the legacy endpoint also keeps its defaults
    assert not found.run("show-options", "-qv", "-t", "=Crew:", "default-size").strip()

    facts = watch.facts(ship, found)
    assert facts.cutover == f"tmux: still on the default server {tmux.socket}; qd down, then qd up, moves it"

    from quarterdeck.service import Service
    service = Service(ship, found)  # a service started before the move

    assert cli.main(["down"]) == 0
    out = capsys.readouterr().out
    assert f"brought down on tmux's default server {tmux.socket}, which is left running" in out
    assert f"qd up now starts this ship on its own server {ship_socket(ship)}" in out
    assert tmux.running() and "Bridge of another ship" in tmux.sessions() and "Bridge" not in tmux.sessions()
    moved = Tmux.for_ship(ship)
    assert moved.ship and not moved.legacy and moved.socket == str(ship_socket(ship))
    service.rebind()
    assert service.tmux.socket == str(ship_socket(ship)) and not service.tmux.legacy


@pytest.fixture
def plain_default(ship):
    """A stand-in for tmux's default server that is no private namespace: a plain socket in a short folder."""
    folder = Path(tempfile.mkdtemp(prefix="p", dir=os.environ["TMUX_TMPDIR"]))
    socket = folder / "default"
    servers = OwnServers()  # ended by the pid it ran as, never through its socket (tests/own_tmux_servers.py)
    try:
        servers.start(socket, "-s", "Bridge", "-e", f"QD_SHIP={ship.folder}", "sleep 600")
        yield socket
    finally:
        servers.close()
        shutil.rmtree(folder)


def test_a_seat_told_the_default_server_is_held_to_it_only_while_the_ship_is_there(ship, plain_default, monkeypatch):
    monkeypatch.setenv("QD_TMUX_SOCKET", str(plain_default))
    told = Tmux.for_ship(ship)
    assert told.legacy and told.socket == str(plain_default)
    subprocess.run(["tmux", "-S", str(plain_default), "new-session", "-d", "-s", "Other",
                    "-e", "QD_SHIP=/elsewhere", "sleep 600"], check=True, capture_output=True, timeout=10)
    subprocess.run(["tmux", "-S", str(plain_default), "kill-session", "-t", "=Bridge:"], check=True, timeout=10)
    subprocess.run(["tmux", "-S", str(plain_default), "rename-session", "-t", "=Other:", "Bridge"], check=True, timeout=10)
    with pytest.raises(tmuxmod.TmuxError, match="will not run this ship there"):
        Tmux.for_ship(ship)  # another ship's session of the same name is not this ship's
