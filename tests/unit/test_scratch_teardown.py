"""Every framework teardown of a disposable scratch carries its seats' renewals before anything of it is removed.

Synthetic throughout, on the world of test_pool_fence_carry: the "live" sign-in is a temporary folder of made-up bytes
whose freshness is its mtime, the seats are stand-ins or records written here, and no program, provider, tmux server
or person's record is involved. Each teardown path is driven with its end, carry and removal recorded in order: the
programs end first, the carry runs with the launch evidence in place, and the scratch goes only once nothing is kept.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import cli, credential, daily_live, disposable_lease, drill, pool_fence, provenance, scratch_teardown
from quarterdeck import pending_lifecycle, seat as seatmod, servicectl
from quarterdeck import ship as shipmod, trusted_files
from quarterdeck.drill import Check

from .test_pool_fence_carry import (CARRIED, LEAF, T0, UNPROVED, chair, lock_live, metadata_freshness, renew,
                                    shared, snapshot, write)  # noqa: F401  (shared is the fixture)
from tests.unit.private_server_stand_in import answer

RENEWAL = b"synthetic renewal"


@pytest.fixture
def order(monkeypatch):
    """What each teardown did, in order: its programs ended, the carry, and the scratch removed."""
    steps: list[str] = []
    carry = credential.carry_before_teardown
    rmtree = shutil.rmtree

    def carrying(ship, seats, **kwargs):
        steps.append("carry")
        return carry(ship, seats, **kwargs)

    def removing(path, *args, **kwargs):
        name = Path(path).name  # a marked root is removed from the tombstone it was moved aside to, by its own name
        if name.startswith(".") and ".removing-" in name:
            name = name[1:].rsplit(".removing-", 1)[0]
        steps.append(f"remove {name}")
        return rmtree(path, *args, **kwargs)

    monkeypatch.setattr(credential, "carry_before_teardown", carrying)
    monkeypatch.setattr(scratch_teardown.shutil, "rmtree", removing)
    return steps


def seated(monkeypatch, world, *seats):
    """The copy's seats for its teardown, as stand-ins whose recorded program has ended."""
    monkeypatch.setattr(scratch_teardown, "teardown_seats", lambda ship: (ship, list(seats), []))


def framework_made(world) -> None:
    """The shared scratch as a framework factory leaves it: its record carries the creation evidence."""
    with pool_fence._locked(world.root):
        scratch = pool_fence._read(world.root)
        root = scratch.data["root"]
        scratch.data["created"] = dict(pool_fence.creation("drill-drydock", None), identity=root["identity"],
                                       uid=root["uid"], at=0)
        pool_fence._write(scratch)


def carried(world) -> bool:
    return (world.live / LEAF).read_bytes() == RENEWAL


# -- the one sequence ------------------------------------------------------------------------------------------------

def test_a_newer_renewal_is_carried_before_the_scratch_is_removed(shared, monkeypatch, order):
    seat = chair(shared)
    renew(seat, RENEWAL, T0 + 10**9)
    seated(monkeypatch, shared, seat)
    lines, retained = scratch_teardown.remove(shared.root)
    assert retained is None and lines[0] == CARRIED
    assert order == ["carry", "remove scratch"]
    assert carried(shared) and not shared.root.exists()


def test_a_lock_held_for_a_moment_settles_within_the_bound(shared, monkeypatch, order):
    seat = chair(shared)
    renew(seat, RENEWAL, T0 + 10**9)
    seated(monkeypatch, shared, seat)
    descriptor = lock_live(shared)
    polls = []

    def pause(seconds):  # the holder lets go the first time the carry waits for it: no real time is relied on
        polls.append(seconds)
        if len(polls) == 1:
            os.close(descriptor)

    monkeypatch.setattr(credential.time, "sleep", pause)
    lines, retained = scratch_teardown.remove(shared.root, wait=3600)
    assert polls, "the held lock was polled, not refused at once"
    assert retained is None and CARRIED in lines and carried(shared) and not shared.root.exists()


def test_a_lock_held_past_the_bound_keeps_the_scratch_and_names_it(shared, monkeypatch, order):
    seat = chair(shared)
    judged = renew(seat, RENEWAL, T0 + 10**9)
    seated(monkeypatch, shared, seat)
    before = snapshot(shared.live)
    descriptor = lock_live(shared)
    try:
        lines, retained = scratch_teardown.remove(shared.root, wait=0)
    finally:
        os.close(descriptor)
    assert order == ["carry"], "nothing was removed"
    assert retained == (f"throwaway retained at {shared.root}: chair: its renewal was not carried; its home "
                        f"{shared.copy.runtime / 'seats' / 'chair'} is kept; nothing of it was removed")
    assert any("the shared sign-in's lock was held" in line for line in lines)
    assert os.path.samestat((seat.home / LEAF).lstat(), judged) and snapshot(shared.live) == before


def test_an_unproved_freshness_keeps_the_scratch(shared, monkeypatch, order):
    seat = chair(shared)
    judged = renew(seat, RENEWAL, T0 + 10**9)
    UNPROVED.add(os.path.realpath(seat.home / LEAF))
    seated(monkeypatch, shared, seat)
    lines, retained = scratch_teardown.remove(shared.root)
    assert retained.startswith(f"throwaway retained at {shared.root}: chair: its renewal was not carried")
    assert order == ["carry"] and os.path.samestat((seat.home / LEAF).lstat(), judged)


def test_a_program_not_proved_ended_keeps_the_scratch_unjudged(shared, monkeypatch, order):
    seat = chair(shared)
    judged = renew(seat, RENEWAL, T0 + 10**9)
    alive = SimpleNamespace(pool=shared.pool.name, pid=os.getpid(), start=seatmod.process_start(os.getpid()))
    seat.launched = lambda: alive
    seated(monkeypatch, shared, seat)
    lines, retained = scratch_teardown.remove(shared.root)
    assert lines == ["chair: its program's end is not proved; its home is kept unjudged"]
    assert retained == (f"throwaway retained at {shared.root}: chair: its program's end is not proved; its home "
                        f"{shared.copy.runtime / 'seats' / 'chair'} is kept; nothing of it was removed")
    assert "renewal was not carried" not in retained and order == ["carry"]
    assert os.path.samestat((seat.home / LEAF).lstat(), judged) and not carried(shared)


def test_a_home_held_for_review_keeps_the_scratch(shared, monkeypatch, order):
    seated(monkeypatch, shared)
    record = shared.copy.runtime / credential.HELD / "check-claude-ab12.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"seat": "check-claude-ab12", "pool": "claude-x", "review": True,
                                  "adapter": "claude"}) + "\n")
    _, retained = scratch_teardown.remove(shared.root)
    assert retained == (f"throwaway retained at {shared.root}: check-claude-ab12: held for credential review; "
                        f"{record} and its home are kept; nothing of it was removed")
    assert shared.root.exists() and order == []


def test_a_ship_that_cannot_be_read_keeps_the_scratch(shared, order):
    (shared.folder / "ship.toml").write_text("not toml [")
    _, retained = scratch_teardown.remove(shared.root)
    assert retained.startswith(f"throwaway retained at {shared.root}: {shared.folder}: its renewals were not carried")
    assert shared.root.exists() and order == []


def test_a_scratch_where_nothing_started_is_removed_without_a_carry(tmp_path, order):
    marked = tmp_path / "marked"
    marked.mkdir(mode=0o700)
    pool_fence.mark(marked)  # marked, then stopped before any ship was staged: the record binds none
    unmarked = tmp_path / "unmarked"
    unmarked.mkdir()  # a stand-in's folder, never marked: no staged pool, nothing to carry
    assert scratch_teardown.remove(marked) == ([], None) and scratch_teardown.remove(unmarked) == ([], None)
    assert order == ["remove marked", "remove unmarked"]


def test_an_unreadable_scratch_record_keeps_the_scratch(shared, order):
    (shared.root / pool_fence.SCRATCH / pool_fence.RECORD).write_text("{")
    _, retained = scratch_teardown.remove(shared.root)
    assert retained.startswith(f"throwaway retained at {shared.root}: the disposable scratch record")
    assert shared.root.exists() and order == []


def test_every_ship_the_scratch_binds_is_carried_before_it_goes(shared, monkeypatch, order):
    second = shared.root / "second"
    shutil.copytree(shared.folder, second, ignore=shutil.ignore_patterns("runtime"))
    (second / "ship.toml").write_text((shared.root.parent / "origin" / "ship.toml").read_text())
    pool_fence.stage_copy(shared.root, second, shared.root.parent / "origin", socket=None)
    carried_ships = []
    monkeypatch.setattr(scratch_teardown, "teardown_seats",
                        lambda ship: (carried_ships.append(ship.folder.name), (ship, [], []))[1])
    assert scratch_teardown.remove(shared.root) == ([], None)
    assert carried_ships == ["origin", "second"] and not shared.root.exists()


def test_a_temporary_seat_left_in_the_runtime_is_carried_with_its_record(shared, order):
    """No stand-in here: the seat is found from its own records, as qd down finds one left behind."""
    name = "check-claude-ab12"
    home = shared.copy.runtime / "seats" / name / "home"
    home.mkdir(parents=True)
    write(home / LEAF, RENEWAL, T0 + 10**9)
    record = trusted_files.path(shared.copy.runtime, name, seatmod.TEMPORARY)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"purpose": "qd check", "harness": "claude", "pool": "claude-x", "human": False}))
    treated, seats, unproved = scratch_teardown.teardown_seats(shared.copy)
    assert [seat.name for seat in seats] == [name] and unproved == []
    assert treated.seats[name].temporary and seats[0].home == home
    _, retained = scratch_teardown.remove(shared.root)
    assert retained is None and carried(shared) and order == ["carry", "remove scratch"]


# -- each teardown path ----------------------------------------------------------------------------------------------

class Server:
    def __init__(self, steps, closes=True):
        self.steps, self.closes, self.socket, self.held = steps, closes, "/synthetic/private/socket", "synthetic"

    def close(self):
        self.steps.append("close server")
        return self.closes


def drilled(monkeypatch, steps, checks=(Check("synthetic", True),)):
    monkeypatch.setattr(drill.Drill, "run", lambda self: list(checks))
    monkeypatch.setattr(drill.seatmod, "bring_down", lambda ship, tmux: steps.append("end programs") or [])


@pytest.mark.parametrize("layout", ["private drydock", "live copy"])
def test_the_drill_carries_after_its_programs_end_and_before_its_scratch_goes(shared, monkeypatch, order, layout):
    framework_made(shared)
    seat = chair(shared)
    renew(seat, RENEWAL, T0 + 10**9)
    seated(monkeypatch, shared, seat)
    drilled(monkeypatch, order)
    server = Server(order)
    if layout == "private drydock":
        monkeypatch.setattr(drill, "temporary_drydock", lambda: (shared.copy, server, shared.root))
        passed, lines = drill.run(None)
        assert order == ["end programs", "close server", "carry", "remove scratch"]
    else:
        monkeypatch.setattr(drill, "temporary_copy", lambda ship: (shared.copy, shared.root))
        monkeypatch.setattr(drill.Tmux, "for_ship", lambda ship: server)
        passed, lines = drill.run(SimpleNamespace(folder=shared.folder))
        assert order == ["end programs", "carry", "remove scratch"]
    assert passed and lines == ["PASS  synthetic", "all passed of 1 checks"]
    assert carried(shared) and not shared.root.exists()


def test_a_drill_whose_carry_does_not_settle_fails_and_names_its_scratch(shared, monkeypatch, order):
    framework_made(shared)
    seat = chair(shared)
    renew(seat, RENEWAL, T0 + 10**9)
    seated(monkeypatch, shared, seat)
    drilled(monkeypatch, order)
    monkeypatch.setattr(credential, "TEARDOWN_WAIT", 0)
    monkeypatch.setattr(drill, "temporary_drydock", lambda: (shared.copy, Server(order), shared.root))
    descriptor = lock_live(shared)
    try:
        passed, lines = drill.run(None)
    finally:
        os.close(descriptor)
    assert not passed and lines[0].startswith(f"FAIL  cleanup: throwaway retained at {shared.root}: chair:")
    assert shared.root.exists() and order == ["end programs", "close server", "carry"]


def test_a_drill_that_raises_carries_and_names_a_kept_scratch_on_its_error(shared, monkeypatch, order):
    framework_made(shared)
    seat = chair(shared)
    renew(seat, RENEWAL, T0 + 10**9)
    UNPROVED.add(os.path.realpath(seat.home / LEAF))
    seated(monkeypatch, shared, seat)
    monkeypatch.setattr(drill.Drill, "run", lambda self: (_ for _ in ()).throw(RuntimeError("synthetic drill fault")))
    monkeypatch.setattr(drill.seatmod, "bring_down", lambda ship, tmux: order.append("end programs") or [])
    monkeypatch.setattr(drill, "temporary_drydock", lambda: (shared.copy, Server(order), shared.root))
    with pytest.raises(RuntimeError) as raised:
        drill.run(None)
    assert any(note.startswith(f"throwaway retained at {shared.root}") for note in raised.value.__notes__)
    assert shared.root.exists() and order == ["end programs", "close server", "carry"]


def test_the_daily_check_carries_its_copy_before_removing_it(tmp_path, monkeypatch, order):
    """The whole daily invoke: its check leaves a temporary seat's newer renewal in the copy, as a check whose own
    teardown could not settle would, and the cleanup carries it after the server closes and before the copy goes."""
    from quarterdeck.harness.claude import ClaudeHarness

    monkeypatch.setattr(ClaudeHarness, "freshness", metadata_freshness)
    live = tmp_path / "host" / ".claude"
    live.mkdir(parents=True)
    write(live / LEAF, b"synthetic live", T0)
    origin_folder = tmp_path / "origin"
    origin_folder.mkdir()
    (origin_folder / "ship.toml").write_text(
        f'[ship]\nname = "synthetic"\ncode = "checkout"\n\n[pools.claude]\nprovider = "anthropic"\n'
        f'config_dir = {json.dumps(str(live))}\n\n[pools.synthetic]\nprovider = "synthetic"\n')
    origin = shipmod.load(origin_folder)
    places = []

    real_run = daily_live.subprocess.run

    def check(argv, **kwargs):
        if argv[:1] == ["git"]:
            return real_run(argv, **kwargs)  # the copy's runtime is fenced before the check, as any ship's is
        copied = shipmod.load(Path(argv[argv.index("--ship") + 1]))
        places.append(copied.folder.parent)
        name = "check-claude-ab12"
        home = copied.runtime / "seats" / name / "home"
        home.mkdir(parents=True)
        write(home / LEAF, RENEWAL, T0 + 10**9)
        record = trusted_files.path(copied.runtime, name, seatmod.TEMPORARY)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps({"purpose": "qd check", "harness": "claude", "pool": "claude", "human": False}))
        order.append("check ended")
        return SimpleNamespace(returncode=0, stdout="synthetic check", stderr="")

    monkeypatch.setattr(daily_live, "open_private", lambda parent, environment=None: SimpleNamespace(
        socket="/synthetic/private/socket", close=lambda: order.append("close server") or True,
        new_session=lambda name: "bootstrap", kill_session_id=lambda identity: None, run=answer(environment)))
    monkeypatch.setattr(daily_live.subprocess, "run", check)
    monkeypatch.setattr(disposable_lease, "pin_server", lambda ship, server: None)  # a stand-in server has no pid
    mark = pool_fence.mark
    evidence = []
    monkeypatch.setattr(pool_fence, "mark", lambda root, **kwargs: evidence.append(kwargs.get("created")) or mark(
        root, **kwargs))
    result = daily_live.invoke(origin, "fake", tmp_path / "scratch", "/synthetic/qd")
    expected = pool_fence.creation("daily-live", origin.runtime)
    assert [{key: value for key, value in found.items() if key != "token"} for found in evidence] == [
        dict(by=expected["by"], origin=expected["origin"])], "the framework made the copy, and which ship"
    assert len(evidence[0]["token"]) == 32 and evidence[0]["token"] != expected["token"], "a token of its own"
    assert result.exit_code == 0 and result.retained is None
    assert order == ["check ended", "close server", "carry", f"remove {places[0].name}"]
    assert (live / LEAF).read_bytes() == RENEWAL and not places[0].exists()


def test_a_daily_check_whose_carry_does_not_settle_reports_its_kept_copy(shared, monkeypatch, order):
    seat = chair(shared)
    renew(seat, RENEWAL, T0 + 10**9)
    UNPROVED.add(os.path.realpath(seat.home / LEAF))
    seated(monkeypatch, shared, seat)
    retained = daily_live._release(SimpleNamespace(close=lambda: order.append("close server") or True),
                                   shared.root)
    assert retained.startswith(f"throwaway retained at {shared.root}: chair: its renewal was not carried")
    assert shared.root.exists() and order == ["close server", "carry"]
    run = daily_live.CheckRun("fake", 0, "synthetic check", place=str(shared.root), retained=retained)
    choice = daily_live.Choice("fake", "check", "unused", "not used that day")
    body = daily_live.report_body(daily_live.current_time(), [choice], {"fake": run}, None)
    assert "check failed (exit 0)" in body and f"retained: {retained}" in body


def downed(monkeypatch, steps, ship):
    monkeypatch.setattr(cli, "load_ship", lambda args: ship)
    monkeypatch.setattr(cli, "caller_of", lambda ship: "operator")
    monkeypatch.setattr(cli.relaunch_intent, "clear_all", lambda ship, why: None)
    monkeypatch.setattr(cli.relaunch_intent, "clear", lambda runtime, name, why: None)
    monkeypatch.setattr(cli.Tmux, "for_ship", lambda ship: SimpleNamespace(legacy=False))
    monkeypatch.setattr(cli.seatmod, "bring_down", lambda ship, tmux: steps.append("end programs") or ["seats down"])
    monkeypatch.setattr(cli.seatmod, "is_leftover", lambda ship, name: False)
    monkeypatch.setattr(cli.seatmod, "is_check_scratch", lambda ship, name: False)
    monkeypatch.setattr(cli.service, "stop", lambda runtime: steps.append("stop service") or "service stopped")
    monkeypatch.setattr(cli, "seat_of", lambda ship, name: SimpleNamespace(
        down=lambda **asked: steps.append(f"end {name}") or f"{name} down"))  # qd down passes its caller's words


def test_qd_down_of_a_throwaway_carries_and_says_it_may_be_removed(shared, monkeypatch, order):
    seat = chair(shared)
    renew(seat, RENEWAL, T0 + 10**9)
    seated(monkeypatch, shared, seat)
    downed(monkeypatch, order, shared.copy)
    args = argparse.Namespace(seat=None)
    proofs = cli.cmd_down(args)
    assert order == ["end programs", "stop service", "carry"], "it removes nothing itself"
    assert proofs == ["seats down", "service stopped", CARRIED, "chair relinked to claude-x",
                      f"every seat's renewal carried and every ship of the throwaway {shared.root} is down · "
                      "it may be removed"]
    assert getattr(args, "exit_code", 0) == 0 and carried(shared)


def bind_sibling(world, name="office"):
    """A second ship bound in the same scratch, as a throwaway project's office beside its crew."""
    folder = world.root / name
    folder.mkdir()
    (folder / "ship.toml").write_text((world.root.parent / "origin" / "ship.toml").read_text())
    pool_fence.stage_copy(world.root, folder, world.root.parent / "origin", socket=None)
    return shipmod.load(folder)


def test_qd_down_of_one_ship_never_says_a_shared_scratch_may_go_while_a_sibling_stands(shared, monkeypatch, order):
    office = bind_sibling(shared)
    record = office.runtime / credential.HELD / "check-claude-ab12.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"seat": "check-claude-ab12", "pool": "claude-x"}) + "\n")
    downed(monkeypatch, order, shared.copy)
    args = argparse.Namespace(seat=None)
    proofs = cli.cmd_down(args)
    assert proofs[-1] == (f"every seat's renewal of origin carried; the throwaway {shared.root} must stay until its "
                          f"other ships are down: check-claude-ab12: held for its renewal; {record} and its home are "
                          "kept")
    assert getattr(args, "exit_code", 0) == 0, "this ship's own down succeeded"
    assert office.runtime.exists() and record.exists(), "the sibling is read, never acted on"
    record.unlink()
    monkeypatch.setattr(servicectl, "alive", lambda runtime: runtime == office.runtime)
    assert cli.cmd_down(argparse.Namespace(seat=None))[-1].endswith(
        f"must stay until its other ships are down: {office.folder}: its service still runs")


def test_qd_down_of_a_check_scratch_takes_the_same_check(shared, monkeypatch, order):
    downed(monkeypatch, order, shared.copy)
    seated(monkeypatch, shared)
    monkeypatch.setattr(cli.seatmod, "is_check_scratch", lambda ship, name: True)
    monkeypatch.setattr(cli.seatmod, "down_check_scratch",
                        lambda ship, tmux, name: order.append(f"retire {name}") or f"{name}: empty check scratch retired")
    record = shared.copy.runtime / credential.HELD / "check-claude-ab12.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"seat": "check-claude-ab12", "pool": "claude-x", "review": True,
                                  "adapter": "claude"}) + "\n")
    args = argparse.Namespace(seat="check-claude-ab12")
    proofs = cli.cmd_down(args)
    assert order == ["retire check-claude-ab12"]
    assert args.exit_code == 1 and proofs[0] == "check-claude-ab12: empty check scratch retired"
    assert "check-claude-ab12: held for credential review" in proofs[-1]


# -- the proved end of a seat's own down ----------------------------------------------------------------------------

def disposable_seat(world, monkeypatch, *, temporary):
    """A real Seat of the throwaway, its program ended, its launch record standing as down finds it."""
    name = "chair"
    spec = shipmod.SeatSpec(name, "qd-chair", "worker", "claude", ("claude-x",), cwd=world.copy.workspace,
                            temporary=temporary)
    ship = dataclasses.replace(world.copy, seats={name: spec},
                               sessions={**world.copy.sessions, "qd-chair": shipmod.Session("qd-chair", "qd-chair")})
    seat = seatmod.Seat(ship, spec, None)
    seat.home.mkdir(parents=True)
    write(seat.home / LEAF, RENEWAL, T0 + 10**9)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    (seat.trusted / trusted_files.LAUNCH).write_text("{}")
    launched = SimpleNamespace(pool="claude-x", pid=os.getpid(), start="ended", pane="%1", at="2026-11-28T00:00:00+00:00")
    seat.launched = lambda: launched
    monkeypatch.setattr(pending_lifecycle, "link_launch_record", lambda seat, launched: None)
    monkeypatch.setattr(provenance, "launch_route_path", lambda folder, launch: folder / "synthetic-route.json")
    return seat, launched


@pytest.mark.parametrize("temporary", [False, True])
def test_a_throwaway_seat_carries_at_its_proved_end_before_its_launch_goes(shared, monkeypatch, order, temporary):
    seat, launched = disposable_seat(shared, monkeypatch, temporary=temporary)
    assert seat._finish_retirement(launched) is True
    assert order == ["carry"] and carried(shared), "the throwaway takes the carry, which judges its proved end"
    assert not (seat.trusted / trusted_files.LAUNCH).exists(), "the launch goes only after the carry"


@pytest.mark.parametrize("temporary", [False, True])
def test_a_throwaway_seat_the_carry_keeps_keeps_its_launch_and_home(shared, monkeypatch, order, temporary):
    seat, launched = disposable_seat(shared, monkeypatch, temporary=temporary)
    judged = (seat.home / LEAF).lstat()
    monkeypatch.setattr(credential, "TEARDOWN_WAIT", 0)
    descriptor = lock_live(shared)
    try:
        assert seat._finish_retirement(launched) is False
    finally:
        os.close(descriptor)
    assert (seat.trusted / trusted_files.LAUNCH).exists() and os.path.samestat((seat.home / LEAF).lstat(), judged)
    binding = json.loads((seat.trusted / seatmod.RETIRING).read_text())
    assert binding["credential_pool"] == "claude-x", "the service's tick retires it once the carry settles"
    assert "the shared sign-in's lock was held" in seat.carry_kept
    assert (shared.copy.runtime / credential.HELD / "chair.json").exists() is temporary
    assert seat.relaunch_refused() == "chair: its process ended; credential renewal for claude-x pending"


def test_an_ordinary_seat_still_takes_the_reseed_at_its_proved_end(tmp_path, monkeypatch):
    folder = tmp_path / "ordinary"
    folder.mkdir()
    (folder / "ship.toml").write_text('[ship]\nname = "ordinary"\n\n[pools.claude-x]\nprovider = "anthropic"\n'
                                      f'config_dir = {json.dumps(str(tmp_path / "sign-in"))}\n')
    world = SimpleNamespace(copy=shipmod.load(folder))
    seat, launched = disposable_seat(world, monkeypatch, temporary=False)
    reseeded = []
    monkeypatch.setattr(credential, "reseed", lambda ship, seats, **k: reseeded.append(k["wait"]) or [])
    monkeypatch.setattr(credential, "carry_before_teardown", lambda *a, **k: pytest.fail("an ordinary ship is as was"))
    assert seat._finish_retirement(launched) is True
    assert reseeded == [credential.DOWN_WAIT]


def test_qd_down_of_one_throwaway_seat_that_keeps_its_renewal_fails_and_names_it(shared, monkeypatch, order):
    seat = chair(shared)
    other = chair(shared, "other")
    renew(seat, RENEWAL, T0 + 10**9)
    seated(monkeypatch, shared, seat, other)
    downed(monkeypatch, order, shared.copy)
    monkeypatch.setattr(credential, "TEARDOWN_WAIT", 0)
    args = argparse.Namespace(seat="chair")
    descriptor = lock_live(shared)
    try:
        proofs = cli.cmd_down(args)
    finally:
        os.close(descriptor)
    assert order == ["end chair", "carry"]
    assert args.exit_code == 1 and proofs[0] == "chair down"
    assert proofs[-1] == (f"throwaway retained at {shared.root}: chair: its renewal was not carried; its home "
                          f"{shared.copy.runtime / 'seats' / 'chair'} is kept; nothing of it was removed; "
                          "qd down again once the reason is settled")


def test_qd_down_of_an_ordinary_ship_is_unchanged(tmp_path, monkeypatch, order):
    folder = tmp_path / "ordinary"
    folder.mkdir()
    (folder / "ship.toml").write_text('[ship]\nname = "ordinary"\n')
    downed(monkeypatch, order, shipmod.load(folder))
    monkeypatch.setattr(scratch_teardown, "settle", lambda *a, **k: pytest.fail("an ordinary ship is not settled"))
    args = argparse.Namespace(seat=None)
    assert cli.cmd_down(args) == ["seats down", "service stopped"]
    assert cli.cmd_down(argparse.Namespace(seat="captain")) == "captain down"
    assert order == ["end programs", "stop service", "end captain"] and getattr(args, "exit_code", 0) == 0


# -- each kept seat in the words of its own cause --------------------------------------------------------------------

def test_each_kept_cause_has_its_own_words():
    home = Path("/synthetic/home")
    words = {cause: scratch_teardown.kept_words("chair", home, cause) for cause in (
        credential.KEPT_PROGRAM, credential.KEPT_RENEWAL, credential.KEPT_FENCE, credential.KEPT_UNREADABLE, None)}
    assert words == {
        credential.KEPT_PROGRAM: "chair: its program's end is not proved; its home /synthetic/home is kept",
        credential.KEPT_RENEWAL: "chair: its renewal was not carried; its home /synthetic/home is kept",
        credential.KEPT_FENCE: "chair: its pool is refused by the fence; its home /synthetic/home is kept",
        credential.KEPT_UNREADABLE: "chair: its launch is unreadable; its home /synthetic/home is kept",
        None: "chair: kept by its carry, cause not stated; its home /synthetic/home is kept"}


def test_a_seat_whose_program_still_runs_is_kept_for_that_cause_alone(shared, monkeypatch, order):
    seat = chair(shared)
    alive = SimpleNamespace(pool=shared.pool.name, pid=os.getpid(), start=seatmod.process_start(os.getpid()))
    seat.launched = lambda: alive
    seated(monkeypatch, shared, seat)
    settled = scratch_teardown.settle(shared.copy)
    assert settled.reasons == settled.ending and settled.transient
    assert [getattr(name, "cause", None) for name in credential.carry_before_teardown(shared.copy, [seat])[1]] == [
        credential.KEPT_PROGRAM]


def test_an_unreadable_launch_is_kept_for_that_cause(shared, monkeypatch, order):
    seat = chair(shared)

    def unreadable():
        raise shipmod.ShipError("synthetic unreadable launch")

    seat.launched = unreadable
    seated(monkeypatch, shared, seat)
    settled = scratch_teardown.settle(shared.copy)
    assert settled.reasons == [scratch_teardown.kept_words("chair", shared.copy.runtime / "seats" / "chair",
                                                           credential.KEPT_UNREADABLE)]
    assert not settled.transient


def test_a_pool_the_fence_refuses_is_kept_for_that_cause(shared, monkeypatch, order):
    seat = chair(shared)
    seated(monkeypatch, shared, seat)
    monkeypatch.setattr(pool_fence, "refusal", lambda pool: "synthetic fence refusal")
    monkeypatch.setattr(credential, "reseed", lambda *args, **kwargs: [])
    settled = scratch_teardown.settle(shared.copy)
    assert settled.reasons == [scratch_teardown.kept_words("chair", shared.copy.runtime / "seats" / "chair",
                                                           credential.KEPT_FENCE)]


def test_a_held_home_stays_named_beside_a_seat_kept_for_its_program(shared, monkeypatch, order):
    seat = chair(shared)
    alive = SimpleNamespace(pool=shared.pool.name, pid=os.getpid(), start=seatmod.process_start(os.getpid()))
    seat.launched = lambda: alive
    seated(monkeypatch, shared, seat)
    record = shared.copy.runtime / "held" / "chair.json"
    hold = SimpleNamespace(name="chair", review=False, keep=None, pool=shared.pool.name)
    monkeypatch.setattr(credential, "_held", lambda ship: iter([(record, hold)]))
    monkeypatch.setattr(credential, "settle_held", lambda ship, wait: [])
    settled = scratch_teardown.settle(shared.copy)
    assert settled.reasons == [
        scratch_teardown.kept_words("chair", shared.copy.runtime / "seats" / "chair", credential.KEPT_PROGRAM),
        f"chair: held for its renewal; {record} and its home are kept"]
    assert not settled.transient, "a held home is not a program still ending"
    lines, retained = scratch_teardown.remove(shared.root)
    assert "held for its renewal" in retained and shared.root.exists()


def test_a_root_found_without_its_scratch_is_kept_by_a_cleanup_bound_to_it(shared, monkeypatch, order):
    made = dict(identity=pool_fence._read(shared.root).data["root"]["identity"], token="0" * 32)
    os.rename(shared.root / pool_fence.SCRATCH, shared.root.parent / "scratch-folder-aside")
    lines, retained = scratch_teardown.remove(shared.root, made=made)
    assert retained and "not proved the root made" in retained and shared.root.exists() and order == []


def test_a_cleanup_bound_to_its_root_keeps_one_without_creation_evidence(shared, monkeypatch, order):
    seated(monkeypatch, shared)
    made = dict(identity=pool_fence._read(shared.root).data["root"]["identity"], token="0" * 32)
    lines, retained = scratch_teardown.remove(shared.root, made=made)
    assert retained and "does not prove the framework made this very folder" in retained
    assert shared.root.exists() and order == []


def test_the_foreground_teardown_never_removes_a_folder_put_in_the_roots_place(shared, monkeypatch, order):
    seated(monkeypatch, shared)
    standing = shared.root.parent / "standing-aside"
    os.rename(shared.root, standing)
    shutil.copytree(standing, shared.root, symlinks=True)  # same contents, another folder
    lines, retained = scratch_teardown.remove(shared.root)
    assert retained and shared.root.exists() and standing.exists() and order == []


def test_a_drill_whose_root_does_not_prove_it_made_it_keeps_the_root(shared, monkeypatch, order):
    seated(monkeypatch, shared)
    drilled(monkeypatch, order)
    monkeypatch.setattr(drill, "temporary_drydock", lambda: (shared.copy, Server(order), shared.root))
    passed, lines = drill.run(None)
    assert not passed and lines[0].startswith(f"FAIL  cleanup: throwaway retained at {shared.root}")
    assert shared.root.exists() and "remove scratch" not in order
