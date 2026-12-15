"""The Watch on the example ship: activity, door, the table, the line, the saved screen."""

from __future__ import annotations

import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quarterdeck import cli, post, seat as seatmod, ship as shipmod, watch
from quarterdeck.tmux import Tmux

from .waiting import wait_for


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def ship(drydock: Path, tmux: Tmux, monkeypatch) -> shipmod.Ship:
    text = (drydock / "ship.toml").read_text()
    text += '\n[seats.captain.settings]\nsteps = "3"\nstep_seconds = "0.8"\n\n[seats.worker-1.settings]\ndialog = "unknown"\n'
    (drydock / "ship.toml").write_text(text)
    monkeypatch.setenv("QD_TMUX_SOCKET", tmux.socket)
    monkeypatch.setenv("QD_SHIP", str(drydock))
    return shipmod.load(drydock)


def qd(capsys, *argv: str) -> str:
    assert cli.main(list(argv)) == 0
    return capsys.readouterr().out.rstrip("\n")


def test_activity_and_door_from_record_and_screen(ship: shipmod.Ship, tmux: Tmux):
    captain = seatmod.Seat(ship, ship.seat("captain"), tmux)
    assert str(watch.activity(captain)) == "off, down"
    captain.up()
    wait_for(lambda: watch.reading(captain).door.open)
    assert watch.activity(captain) == watch.Activity("idle", "no record yet")
    assert str(watch.activity(captain)) == "waiting for its first record"
    tmux.paste(captain.pane().id, "work")
    tmux.keys(captain.pane().id, "Enter")
    wait_for(lambda: watch.activity(captain).state == "working")
    act = wait_for(lambda: a if (a := watch.activity(captain)).detail.startswith("in Read") else None)
    assert act.state == "working" and act.detail.startswith("in Read ")  # law: record-first
    later = datetime.now(timezone.utc) + timedelta(seconds=watch.STALL_SECONDS + 1)
    assert watch.activity(captain, now=later).state == "stalled"
    wait_for(lambda: watch.activity(captain).state == "idle", seconds=15)
    assert watch.activity(captain) == watch.Activity("idle")
    r = watch.reading(captain)
    assert r.today.known > 0 and r.today.unmeasured == 0 and r.model == "fake-1" and r.pool == "fake" and r.harness == "fake" and r.version == "fake"
    captain.down()
    shutil.rmtree(captain.trusted / 'attempts')  # the hand-made record below models a launch from before the gate
    tmux.new_session("Bridge") if not tmux.has_session("Bridge") else None
    pane = tmux.new_window("Bridge", "Chair", ship.folder, ["sh", "-c", "exit 7"])
    (ship.runtime / "trusted" / "captain" / "launch.json").write_text(
        '{"pane": "%s", "pid": %d, "at": "2026-11-07T00:00:00+00:00", "pool": "fake", "resume": null, "argv": [], "version": "fake"}'
        % (pane.id, pane.pid))
    # The terminal's close can mark the pane dead before tmux has reaped its exit status: wait for both, one read each.
    wait_for(lambda: (p := tmux.pane(pane.id)) is not None and p.dead and p.exit_status is not None)
    assert str(watch.activity(captain)) == "off, exited 7"


def test_the_table_and_the_line(ship: shipmod.Ship, tmux: Tmux, capsys, monkeypatch):
    seatmod.bring_up(ship, tmux)
    worker = seatmod.Seat(ship, ship.seat("worker-1"), tmux)
    wait_for(lambda: "unknown dialog" in watch.reading(worker).door.reason)
    assert watch.reading(worker).needs_human
    store = post.Store(ship.runtime)
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(post, 'now', lambda: now - timedelta(minutes=2))
    order = store.new("order", "desk", "worker-1", "waits behind the dialog")
    monkeypatch.setattr(post, 'now', lambda: now)
    store.new("question", "operator", "desk", "no watch armed")
    rows = qd(capsys, "status").splitlines()
    assert rows[0].startswith("service down")
    listed = rows.index("open orders: 1")
    # seat rows by name; indented rows are a seat's detail, and "program ..." rows each program's last use
    seated = [row for row in rows[2:listed] if not row.startswith((" ", "program "))]
    table = {row.split()[0]: row for row in seated}
    assert len(seated) == 3 and sorted(table) == ["captain", "desk", "worker-1"]
    assert "waiting for its first record" in table["captain"] and "open" in table["captain"]
    assert "obstructed: unknown dialog: Something else, needs a human" in table["worker-1"] and order.short in table["worker-1"]
    assert "obstructed: a human's session, its watch delivers" in table["desk"]
    assert rows[listed] == "open orders: 1" and rows[listed + 1].startswith(f"  {order.short} desk → worker-1")
    line = qd(capsys, "status", "--line")
    assert line == "SERVICE DOWN · worker-1 needs a human · 2 waiting, oldest 2m (worker-1) · desk: no watch armed · qd status"
    facts = watch.facts(ship, tmux)
    assert facts.needs_human == ["worker-1"] and facts.unarmed == ["desk"] and facts.blind == 0
    full = qd(capsys, "watch", "worker-1")
    assert full.startswith("worker-1: waiting for its first record · door obstructed: unknown dialog")
    assert "record absent:" not in full and "notice: unknown: Something else" in full
    saved = qd(capsys, "watch", "worker-1", "--save-screen")
    path = Path(saved.split("screen saved to ")[1])
    assert path.parent == ship.runtime / "screens" and "┌ Something else" in path.read_text()
