"""At its lease's end a throwaway the framework made is removed, once every proof holds again; anything else stays.

Synthetic and local only, on the world of test_disposable_lease: an injected wall clock and sleep, no tmux server,
stand-in seats whose launches are stand-ins, and the renewal carry stood in by its causes. The creating ship is a
runtime folder of the test's own; its log and alerts are read back from it.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import credential, disposable_lease as lease, headlines, pool_fence, scratch_teardown
from quarterdeck import seat as seatmod, servicectl, watch
from quarterdeck.ship import ShipError

from .test_disposable_lease import rewrite, world  # noqa: F401  (world is the fixture)

LIFE = 1800


class Carry:
    """The renewal carry by its causes: what it keeps for each call, in order; the last answer repeats."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers) or [[]], 0

    def __call__(self, ship, seats, *, wait):
        answer = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        return [], [credential.Kept(name, cause) for name, cause in answer]


@pytest.fixture
def made(world, monkeypatch):
    """A throwaway made as a framework creator makes one: its root, the creation evidence naming the creating ship's
    runtime, its ship staged, and its lease armed. Its seats are stand-ins with no live program."""
    monkeypatch.setattr(credential, "carry_before_teardown", Carry())

    class Seat:
        def __init__(self, ship, spec, tmux):
            self.name, self.spec = spec.name, spec

        def launched(self):
            return None

    monkeypatch.setattr(seatmod, "Seat", Seat)
    sleeps = []

    def sleep(seconds):
        assert seconds <= lease.POLL
        sleeps.append(seconds)
        world.clock.now += seconds

    monkeypatch.setattr(lease, "sleep", sleep)

    def make(name="qd-daily-live-0123", *, by="daily-live", creator=True):
        runtime = world.tmp / "creator" / "runtime"
        runtime.mkdir(parents=True, exist_ok=True)
        root = world.tmp / name
        root.mkdir(mode=0o700)
        folder = root / "throwaway"
        folder.mkdir()
        (folder / "ship.toml").write_text((world.tmp / "origin" / "ship.toml").read_text())
        pool_fence.mark(root, created=pool_fence.creation(by, runtime if creator else None))
        pool_fence.stage_copy(root, folder, world.tmp / "origin", socket=None)
        armed = world.clock.now
        rewrite(root, lambda data: data["lease"].update(armed_at=armed, deadline=armed + LIFE))
        return SimpleNamespace(root=root, folder=folder, runtime=runtime, deadline=armed + LIFE)

    return SimpleNamespace(make=make, sleeps=sleeps, world=world)


def log(runtime: Path) -> list[dict]:
    path = runtime / "log" / "service.jsonl"
    if not path.exists():
        return []
    return [row for row in map(json.loads, path.read_text().splitlines()) if row.get("event") == "scratch-lease"]


def expire_only(root: Path) -> pool_fence.Scratch:
    """The expiry alone, as the timer runs it before its removal decision."""
    scratch = pool_fence._read(root)
    lease.expire(scratch, lease._lease(scratch))
    return scratch


def past(t, world) -> None:
    world.clock.now = t.deadline + 1


# -- removal at the end ----------------------------------------------------------------------------------------------

def test_a_root_the_framework_made_is_removed_at_its_lease_end(made):
    t = made.make()
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert scratch_teardown.gone(t.root) and not list(t.root.parent.glob(f".{t.root.name}.removing-*"))
    rows = log(t.runtime)
    assert [row["decision"] for row in rows] == ["removed"]
    assert isinstance(rows[0]["at"], str) and "T" in rows[0]["at"], "the log keeps its own ISO time"
    assert lease.alerts(t.runtime) == []


def test_creation_evidence_is_written_only_with_the_record_that_makes_it(made):
    t = made.make()
    pool_fence.mark(t.root, created=pool_fence.creation("drill", None))  # a second mark keeps the first record
    found = pool_fence.created(pool_fence._read(t.root))
    assert found["by"] == "daily-live" and found["origin"]["runtime"] == str(t.runtime)
    with pytest.raises(ShipError):
        pool_fence.creation("a user's project", None)


def test_a_dated_reason_delays_the_folder_not_the_expiry_and_needs_no_other_launch(made, monkeypatch):
    t = made.make()
    until = t.deadline + 600  # any finite end after now: the retain test takes a month
    scratch_teardown.retain(t.root, "evidence kept for its reader", until)
    expired_at = []
    expire = lease.expire
    monkeypatch.setattr(lease, "expire", lambda scratch, lease_, **kwargs: expired_at.append(lease.clock()) or expire(
        scratch, lease_, **kwargs))
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert expired_at and expired_at[0] < until, "the processes ended at the deadline"
    assert made.world.clock.now >= until and scratch_teardown.gone(t.root)
    assert [row["decision"] for row in log(t.runtime)] == ["delayed", "removed"]
    assert lease.alerts(t.runtime) == []


def test_a_retained_reason_is_one_finite_line_ending_after_now(made):
    t = made.make()
    now = made.world.clock.now
    for reason, until in (("", now + 60), ("two\nlines", now + 60), ("why", now), ("why", float("inf")),
                          ("why", float("nan")), ("why", True)):
        with pytest.raises(ShipError):
            scratch_teardown.retain(t.root, reason, until)
    scratch_teardown.retain(t.root, "why", now + 30 * 24 * 3600)
    assert scratch_teardown.held_until(pool_fence._read(t.root)) == (now + 30 * 24 * 3600, "why")


def test_a_delayed_alert_shows_only_once_its_end_has_passed_unremoved(made):
    t = made.make()
    past(t, made.world)
    scratch = expire_only(t.root)
    lease._decide(t.root, pool_fence.created(scratch), "delayed", "kept until", until=made.world.clock.now + 60,
                  alert=True)
    assert lease.alerts(t.runtime) == []
    made.world.clock.now += 61
    assert lease.alerts(t.runtime) == [f"scratch {t.root}: kept past its retained reason's end"]


# -- what is never removed -------------------------------------------------------------------------------------------

def test_a_project_a_user_marked_is_never_removed(world, made):
    t = world.throwaway("project")  # marked as init or setup --disposable marks it: no creation evidence
    rewrite(t.root, lambda data: data["lease"].update(armed_at=world.clock.now, deadline=world.clock.now + LIFE))
    world.clock.now += LIFE + 1
    assert lease.run_timer(t.root) == "expired"
    receipt = json.loads((t.root / pool_fence.SCRATCH / lease.RECEIPT).read_text())
    assert receipt["removal"]["decision"] == "not framework-created" and receipt["removal"]["final"]
    assert receipt["remaining"][-1].endswith("nothing was deleted; remove the folder when its evidence is no longer "
                                             "needed")
    assert t.folder.is_dir() and lease.run_timer(t.root) == "already expired"


@pytest.mark.parametrize("change", ["legacy", "another root", "unknown creator"])
def test_a_record_without_proved_creation_evidence_is_kept(made, change):
    t = made.make()
    edits = {"legacy": lambda data: data.pop("created"),
             "another root": lambda data: data["created"].update(identity=[0, 0]),
             "unknown creator": lambda data: data["created"].update(by="someone")}
    rewrite(t.root, edits[change])
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert t.folder.is_dir() and log(t.runtime) == [] and lease.alerts(t.runtime) == [], "no creating ship is told"


def test_a_renewal_not_carried_keeps_the_root_and_names_it_on_its_creators_status(made, monkeypatch):
    t = made.make()
    monkeypatch.setattr(credential, "carry_before_teardown", Carry([("desk", credential.KEPT_RENEWAL)]))
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert t.folder.is_dir() and made.sleeps == [], "a renewal is not retried"
    assert [row["decision"] for row in log(t.runtime)] == ["kept"]
    assert lease.alerts(t.runtime) == [f"scratch {t.root}: kept, {scratch_teardown.CAUSE_SETTLE}"]
    assert lease.removal_settled(t.root) and lease.run_timer(t.root) == "already expired"


def test_what_the_expiry_could_not_prove_is_never_read_as_proved(made, monkeypatch):
    t = made.make()

    def stuck(runtime):
        raise RuntimeError("synthetic stop not confirmed")

    monkeypatch.setattr(servicectl, "stop", stuck)
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert t.folder.is_dir()
    assert lease.alerts(t.runtime) == [f"scratch {t.root}: kept, {scratch_teardown.CAUSE_RUNNING}"]
    # A timer started again, its receipt's decision lost: the receipt's unproved service still keeps it.
    receipt = t.root / pool_fence.SCRATCH / lease.RECEIPT
    data = json.loads(receipt.read_text())
    data.pop("removal")
    receipt.write_text(json.dumps(data))
    assert lease.run_timer(t.root) == "already expired" and t.folder.is_dir()
    # A receipt that says nothing of what it could not prove proves nothing either.
    data.pop("blockers")
    receipt.write_text(json.dumps(data))
    assert lease.run_timer(t.root) == "already expired" and t.folder.is_dir()


def test_a_service_running_at_the_removal_keeps_the_root(made, monkeypatch):
    t = made.make()
    past(t, made.world)
    first = expire_only(t.root)
    monkeypatch.setattr(servicectl, "alive", lambda runtime: True)
    assert lease.conclude(t.root, first) == f"kept: {scratch_teardown.CAUSE_RUNNING}"
    assert t.folder.is_dir()


def test_a_bound_set_changed_after_the_expiry_keeps_the_root(made):
    t = made.make()
    past(t, made.world)
    first = expire_only(t.root)
    rewrite(t.root, lambda data: data["ships"].update(extra=dict(data["ships"]["throwaway"])))
    assert lease.conclude(t.root, first) == f"kept: {scratch_teardown.CAUSE_CHANGED}"
    assert t.folder.is_dir()


def test_a_root_holding_another_scratch_is_kept(made):
    t = made.make()
    (t.folder / "inner" / pool_fence.SCRATCH).mkdir(parents=True)
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert t.folder.is_dir()
    assert lease.alerts(t.runtime) == [f"scratch {t.root}: kept, {scratch_teardown.CAUSE_NESTED}"]


def test_a_root_replaced_after_the_expiry_is_never_removed_or_written(made):
    t = made.make()
    past(t, made.world)
    first = expire_only(t.root)
    aside = t.root.parent / "aside"
    os.rename(t.root, aside)
    shutil.copytree(aside, t.root, symlinks=True)
    copied = json.loads((t.root / pool_fence.SCRATCH / lease.RECEIPT).read_text())
    assert lease.conclude(t.root, first).startswith("kept")
    assert t.root.is_dir() and aside.is_dir()
    assert json.loads((t.root / pool_fence.SCRATCH / lease.RECEIPT).read_text()) == copied, "nothing written into it"


def test_the_tombstone_move_never_takes_a_folder_put_in_the_roots_place(made):
    t = made.make()
    identity = pool_fence._read(t.root).data["root"]["identity"]
    os.rename(t.root, t.root.parent / "aside")
    t.root.mkdir()
    assert scratch_teardown._rename_aside(t.root, identity) == (
        None, f"{t.root} is no longer the folder its record names; it was left as it is")
    assert t.root.is_dir()


# -- a program still ending ------------------------------------------------------------------------------------------

def test_a_program_still_ending_at_its_first_teardown_is_read_again_at_the_expiry(made, monkeypatch):
    t = made.make()
    carry = Carry([("desk", credential.KEPT_PROGRAM)], [])
    monkeypatch.setattr(credential, "carry_before_teardown", carry)
    lines, retained = scratch_teardown.remove(t.root, made=scratch_teardown.made_binding(t.root))  # its program exiting
    assert "desk: its program's end is not proved" in retained and "renewal" not in retained and t.folder.is_dir()
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert scratch_teardown.gone(t.root) and [row["decision"] for row in log(t.runtime)] == ["removed"]


def test_a_program_ending_after_the_expiry_is_read_again_within_its_bound(made, monkeypatch):
    t = made.make()
    ending = [("desk", credential.KEPT_PROGRAM)]
    monkeypatch.setattr(credential, "carry_before_teardown", Carry(ending, ending, ending, []))  # expiry, then rounds
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert scratch_teardown.gone(t.root) and made.sleeps
    assert [row["decision"] for row in log(t.runtime)] == ["waiting", "removed"]
    assert lease.alerts(t.runtime) == []


def test_a_program_still_running_past_the_bound_keeps_the_root_named(made, monkeypatch):
    t = made.make()
    monkeypatch.setattr(credential, "carry_before_teardown", Carry([("desk", credential.KEPT_PROGRAM)]))
    past(t, made.world)
    start = made.world.clock.now
    seen = []
    sleep = lease.sleep

    def watching(seconds):
        seen.append(lease.alerts(t.runtime))
        sleep(seconds)

    lease.sleep = watching
    try:
        assert lease.run_timer(t.root) == "expired"
    finally:
        lease.sleep = sleep
    assert seen[0] and "read again until" in seen[0][0], "named at once, while it is read again"
    assert made.world.clock.now - start >= lease.REMOVAL_RETRY and t.folder.is_dir()
    assert lease.alerts(t.runtime) == [f"scratch {t.root}: kept, {scratch_teardown.CAUSE_ENDING}"]


# -- what the foreground does, and the timer started again ------------------------------------------------------------

def test_a_root_its_own_teardown_already_removed_is_logged_and_never_alerts(made):
    t = made.make()
    past(t, made.world)
    first = expire_only(t.root)
    assert scratch_teardown.remove(t.root, made=scratch_teardown.made_binding(t.root))[1] is None
    assert lease.conclude(t.root, first) == "already removed"
    assert [row["decision"] for row in log(t.runtime)] == ["already removed"] and lease.alerts(t.runtime) == []


def test_a_partial_removal_by_any_teardown_stays_named_until_what_is_left_is_gone(made, monkeypatch):
    t = made.make()
    past(t, made.world)
    first = expire_only(t.root)
    rmtree = shutil.rmtree

    def partly(path, *args, **kwargs):
        rmtree(Path(path) / "throwaway")
        raise OSError(16, "synthetic busy")

    monkeypatch.setattr(scratch_teardown.shutil, "rmtree", partly)
    lines, retained = scratch_teardown.remove(t.root, made=scratch_teardown.made_binding(t.root))  # the foreground
    (left,) = t.root.parent.glob(f".{t.root.name}.removing-*")
    assert "not removed whole" in retained and str(left) in retained
    assert lease.alerts(t.runtime) == [f"scratch {t.root}: not removed whole; what is left stays at {left}"]
    assert lease.conclude(t.root, first) == "already removed"
    assert lease.alerts(t.runtime) == [f"scratch {t.root}: not removed whole; what is left stays at {left}"], \
        "the timer's 'already removed' does not clear what the partial removal left"
    rmtree(left)
    assert lease.alerts(t.runtime) == [], "resolved once what was left is gone"


def test_an_alert_whose_folder_cannot_be_read_is_never_taken_for_gone(made, tmp_path):
    t = made.make()
    past(t, made.world)
    scratch = expire_only(t.root)
    closed = tmp_path / "closed"
    closed.mkdir()
    (closed / "left").mkdir()
    lease._decide(t.root, pool_fence.created(scratch), "kept", "synthetic", cause=scratch_teardown.CAUSE_SETTLE,
                  left=closed / "left", alert=True)
    os.chmod(closed, 0)
    try:
        assert lease.alerts(t.runtime) == [f"scratch {t.root}: its folder cannot be read"]
    finally:
        os.chmod(closed, 0o700)


def test_a_timer_stopped_while_a_reason_runs_resumes_the_removal(made, monkeypatch):
    t = made.make()
    scratch_teardown.retain(t.root, "kept a while", t.deadline + 600)
    past(t, made.world)

    class Stopped(Exception):
        pass

    def stop(seconds):
        raise Stopped

    monkeypatch.setattr(lease, "sleep", stop)
    with pytest.raises(Stopped):
        lease.run_timer(t.root)
    assert t.folder.is_dir() and not lease.removal_settled(t.root)
    made.world.clock.now = t.deadline + 601
    assert lease.run_timer(t.root) == "already expired"
    assert scratch_teardown.gone(t.root)
    assert [row["decision"] for row in log(t.runtime)] == ["delayed", "removed"]


def test_a_drill_with_no_creating_ship_keeps_its_decision_in_the_timer_output(made, monkeypatch, capsys):
    t = made.make("qd-drill-abcd", by="drill-drydock", creator=False)
    monkeypatch.setattr(credential, "carry_before_teardown", Carry([("desk", credential.KEPT_RENEWAL)]))
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    receipt = json.loads((t.root / pool_fence.SCRATCH / lease.RECEIPT).read_text())
    assert receipt["removal"]["decision"] == "kept" and "removal: kept:" in capsys.readouterr().err
    assert log(t.runtime) == []


def test_a_creating_ship_replaced_since_the_creation_is_told_nothing(made):
    t = made.make()
    fresh = t.runtime.parent / "fresh"
    fresh.mkdir()
    os.rename(t.runtime, t.runtime.parent / "old")  # the old folder stays, so its inode is not reused
    os.rename(fresh, t.runtime)
    past(t, made.world)
    assert lease.run_timer(t.root) == "expired"
    assert scratch_teardown.gone(t.root) and log(t.runtime) == []


def test_the_status_line_names_a_kept_throwaway_right_after_the_disk_alerts(made, monkeypatch):
    t = made.make()
    monkeypatch.setattr(credential, "carry_before_teardown", Carry([("desk", credential.KEPT_RENEWAL)]))
    past(t, made.world)
    lease.run_timer(t.root)
    facts = watch.Facts("ok", 0, 0, 0, disks=[("/synthetic", 97)], scratch_leases=lease.alerts(t.runtime))
    groups = headlines.sections(facts).immediate
    summaries = [group.summary for group in groups]
    shown = groups[summaries.index("1 disk alert") + 1]
    assert shown.summary == "1 throwaway alert"
    assert shown.details == (f"scratch {t.root}: kept, {scratch_teardown.CAUSE_SETTLE}",)


@pytest.mark.parametrize("when", ["before the deadline", "at the deadline"])
def test_the_timer_never_follows_another_marked_folder_put_at_its_root(made, monkeypatch, when):
    t = made.make()
    aside = t.root.parent / "aside"

    def replace(seconds):
        made.world.clock.now += seconds if when == "before the deadline" else LIFE + 1
        if not aside.exists():
            os.rename(t.root, aside)
            t.root.mkdir(mode=0o700)
            pool_fence.mark(t.root, created=pool_fence.creation("daily-live", t.runtime))  # validly marked, anew
            armed = made.world.clock.now - LIFE - 1
            rewrite(t.root, lambda data: data["lease"].update(armed_at=armed, deadline=armed + LIFE))

    monkeypatch.setattr(lease, "sleep", replace)
    assert lease.run_timer(t.root) == "root not proved"
    assert not (t.root / pool_fence.SCRATCH / lease.RECEIPT).exists(), "nothing written into the replacement"
    assert t.root.is_dir() and (aside / "throwaway").is_dir()
    rows = log(t.runtime)
    if when == "at the deadline":
        assert [(row["decision"], row["cause"]) for row in rows] == [("kept", scratch_teardown.CAUSE_CHANGED)]
    else:
        assert rows == []


def test_a_scratch_folder_gone_at_the_expiry_is_told_and_never_removed(made, monkeypatch):
    t = made.make()

    def strip(seconds):
        made.world.clock.now += LIFE + 1
        shutil.rmtree(t.root / pool_fence.SCRATCH)

    monkeypatch.setattr(lease, "sleep", strip)
    assert lease.run_timer(t.root) == "root not proved"
    assert t.folder.is_dir()
    assert [(row["decision"], row["cause"]) for row in log(t.runtime)] == [("kept", scratch_teardown.CAUSE_CHANGED)]


# -- the foreground bound to the very folder it made ------------------------------------------------------------------

def test_the_foreground_never_removes_a_marked_project_put_at_its_root(made):
    t = made.make()
    binding = scratch_teardown.made_binding(t.root)
    aside = t.root.parent / "aside"
    os.rename(t.root, aside)
    t.root.mkdir(mode=0o700)
    pool_fence.mark(t.root)  # a user's disposable project, correctly marked, at the same path
    lines, retained = scratch_teardown.remove(t.root, made=binding)
    assert retained and "another folder than the one made" in retained
    assert (t.root / pool_fence.SCRATCH).is_dir() and (aside / "throwaway").is_dir()


def test_the_foreground_never_removes_a_folder_with_another_creation_token(made):
    t = made.make()
    binding = scratch_teardown.made_binding(t.root)
    rewrite(t.root, lambda data: data["created"].update(token="f" * 32))  # as a reused inode would carry
    lines, retained = scratch_teardown.remove(t.root, made=binding)
    assert retained and "does not prove the framework made this very folder" in retained and t.folder.is_dir()


def test_the_foreground_bound_to_its_root_removes_it(made):
    t = made.make()
    assert scratch_teardown.remove(t.root, made=scratch_teardown.made_binding(t.root)) == ([], None)
    assert scratch_teardown.gone(t.root)


def test_an_unmarked_root_left_by_a_failed_first_setup_is_still_removed(made):
    root = made.world.tmp / "qd-daily-live-unmarked"
    (root / "throwaway").mkdir(parents=True)
    assert scratch_teardown.remove(root) == ([], None)
    assert scratch_teardown.gone(root)


def test_a_creation_token_is_the_roots_own(made):
    first, second = (pool_fence.creation("daily-live", None) for _ in range(2))
    assert len(first["token"]) == 32 and first["token"] != second["token"]
    t = made.make()
    rewrite(t.root, lambda data: data["created"].pop("token"))
    assert pool_fence.created(pool_fence._read(t.root)) is None, "evidence without its token proves nothing"
