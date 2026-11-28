"""A disposable seat's newer renewal is carried into the one live file its staged pool's approved link names.

Synthetic throughout: the "live" sign-in is a temporary folder holding a file of made-up bytes, and freshness is read
from metadata alone (the file's mtime), so no real credential, provider or person's record is involved. Each test
checks the live folder by its metadata: only the one leaf the link names may change, by one atomic rename, and the
staged link and every other entry stand still.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import credential, pool_fence, seat as seatmod, ship as shipmod
from quarterdeck.harness import home as homes
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.ship import ShipError

LEAF = ".credentials.json"
T0 = 1_700_000_000 * 10**9
UNPROVED: set[str] = set()

DECLARATION = """[ship]
name = "origin"

[pools.claude-x]
provider = "anthropic"
config_dir = "{claude}"
"""


def metadata_freshness(self, path):
    """Freshness from metadata alone: the file's mtime; None for a path a test marks unprovable."""
    if os.path.realpath(path) in UNPROVED:
        return None
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (float(info.st_mtime_ns), 0.0) if stat.S_ISREG(info.st_mode) else None


def write(path: Path, data: bytes, mtime_ns: int) -> None:
    path.write_bytes(data)
    os.chmod(path, 0o600)
    os.utime(path, ns=(mtime_ns, mtime_ns))


def snapshot(folder: Path) -> dict:
    def row(info):
        return info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode
    return {".": row(folder.lstat()), **{entry.name: row(entry.lstat()) for entry in folder.iterdir()}}


@pytest.fixture
def shared(tmp_path, monkeypatch):
    monkeypatch.setattr(ClaudeHarness, "freshness", metadata_freshness)
    UNPROVED.clear()
    live = tmp_path / "host" / ".claude"
    live.mkdir(parents=True)
    write(live / LEAF, b"synthetic live", T0)
    write(live / "settings.json", b"synthetic neighbour", T0)
    origin = tmp_path / "origin"
    origin.mkdir()
    (origin / "ship.toml").write_text(DECLARATION.format(claude=live))
    root = tmp_path / "scratch"
    root.mkdir(mode=0o700)
    folder = root / "origin"
    shutil.copytree(origin, folder)
    pool_fence.mark(root)
    pool_fence.stage_copy(root, folder, origin, socket=None)
    copy = shipmod.load(folder)
    staged = copy.pools["claude-x"].config_dir
    yield SimpleNamespace(root=root, folder=folder, live=live, copy=copy, pool=copy.pools["claude-x"], staged=staged,
                          link=(staged / LEAF).lstat(), neighbour=(live / "settings.json").lstat())
    UNPROVED.clear()


def chair(world, name="chair", *, temporary=False):
    home = world.copy.runtime / "seats" / name / "home"
    home.mkdir(parents=True)
    # Its program has ended: the recorded start is no live process's.
    launched = SimpleNamespace(pool=world.pool.name, pid=os.getpid(), start="ended")
    spec = SimpleNamespace(temporary=temporary, sandbox=None, pools=[world.pool.name])
    seat = SimpleNamespace(name=name, pool=world.pool, home=home, launched=lambda: launched, spec=spec)
    homes.credential(world.pool, home / LEAF, "CLAUDE_CODE_OAUTH_TOKEN")
    return seat


def renew(seat, data: bytes, mtime_ns: int) -> os.stat_result:
    """The seat's program renamed its own renewal over its link."""
    (seat.home / LEAF).unlink()
    write(seat.home / LEAF, data, mtime_ns)
    return (seat.home / LEAF).lstat()


def assert_link_kept(world, seat=None):
    link = world.staged / LEAF
    assert os.path.samestat(link.lstat(), world.link) and os.readlink(link) == str(world.live / LEAF)
    assert [entry.name for entry in world.staged.iterdir()] == [LEAF], "nothing else lands in the staged folder"
    if seat is not None:
        assert os.readlink(seat.home / LEAF) == str(link), "the seat is relinked to the staged link"


def assert_live_unchanged(world, before):
    assert snapshot(world.live) == before
    assert (world.live / LEAF).read_bytes() == b"synthetic live"


def lock_live(world):
    descriptor = os.open(world.live, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return descriptor


CARRIED = "claude-x: chair's newer renewal carried into the shared sign-in it stages · the staged link kept"


@pytest.mark.parametrize("entry", ["pass", "down"])
def test_a_newer_renewal_is_carried_into_the_one_live_file_alone(shared, entry):
    seat = chair(shared)
    judged = renew(seat, b"synthetic renewal", T0 + 10**9)
    before = snapshot(shared.live)
    if entry == "down":
        proofs = credential.reseed(shared.copy, [seat], wait=credential.DOWN_WAIT, include_usage=False)
    else:
        proofs = credential.reseed(shared.copy, [seat])
    assert proofs == [CARRIED, "chair relinked to claude-x"]
    after = snapshot(shared.live)
    assert set(after) == set(before), "no name is added to or removed from the live folder: no backup, no temporary"
    assert after["settings.json"] == before["settings.json"] and os.path.samestat(
        (shared.live / "settings.json").lstat(), shared.neighbour), "the neighbour stands still"
    assert after[LEAF][0] != before[LEAF][0], "the leaf was replaced by one rename, not written in place"
    installed = (shared.live / LEAF).lstat()
    assert stat.S_ISREG(installed.st_mode) and stat.S_IMODE(installed.st_mode) == 0o600
    assert installed.st_mtime_ns == judged.st_mtime_ns
    assert (shared.live / LEAF).read_bytes() == b"synthetic renewal"
    assert_link_kept(shared, seat)
    assert not (shared.copy.runtime / "credentials").exists(), "no copy is parked in the throwaway either"
    assert credential.reseed(shared.copy, [seat]) == [], "settled: nothing is left to judge"


@pytest.mark.parametrize("offset", [-10**9, 0])
def test_an_older_or_equal_renewal_is_never_carried(shared, offset):
    seat = chair(shared)
    renew(seat, b"synthetic stale", T0 + offset)
    before = snapshot(shared.live)
    assert credential.reseed(shared.copy, [seat]) == ["chair relinked to claude-x"]
    assert_live_unchanged(shared, before)
    assert_link_kept(shared, seat)


def test_a_held_live_lock_keeps_the_renewal_in_the_seat_until_it_frees(shared):
    seat = chair(shared)
    judged = renew(seat, b"synthetic renewal", T0 + 10**9)
    before = snapshot(shared.live)
    descriptor = lock_live(shared)
    try:
        proofs = credential.reseed(shared.copy, [seat], wait=0)
    finally:
        os.close(descriptor)
    assert proofs == ["credential reseed skipped for claude-x: the shared sign-in's lock was held; the newer renewal "
                      "stays in the throwaway; the next round retries"]
    assert credential.deferred(proofs)
    assert_live_unchanged(shared, before)
    assert os.path.samestat((seat.home / LEAF).lstat(), judged), "the unresolved renewal is retained in the seat"
    assert_link_kept(shared)
    assert credential.reseed(shared.copy, [seat]) == [CARRIED, "chair relinked to claude-x"]


UNPROVABLE = {
    "live freshness unreadable": lambda w: UNPROVED.add(os.path.realpath(w.live / LEAF)),
    "live folder replaced": lambda w: (os.rename(w.live, w.live.with_name("aside")), w.live.mkdir(),
                                       write(w.live / LEAF, b"synthetic other", T0)),
    "live folder reached through a link": lambda w: (os.rename(w.live, w.live.with_name("aside")),
                                                     os.symlink(w.live.with_name("aside"), w.live)),
    "live credential not a plain file": lambda w: ((w.live / LEAF).unlink(), os.symlink("elsewhere", w.live / LEAF)),
    "live credential missing": lambda w: (w.live / LEAF).unlink(),
    "not signed in when staged": lambda w: _edit_record(w, source_home=None),
}


def _edit_record(world, **fields):
    record = world.root / pool_fence.SCRATCH / pool_fence.RECORD
    data = json.loads(record.read_text())
    data["ships"]["origin"]["pools"]["claude-x"].update(fields)
    record.write_text(json.dumps(data))


@pytest.mark.parametrize("how", sorted(UNPROVABLE))
def test_an_unproved_target_or_freshness_is_refused_and_the_renewal_kept(shared, how):
    seat = chair(shared)
    judged = renew(seat, b"synthetic renewal", T0 + 10**9)
    UNPROVABLE[how](shared)
    live = shared.live.with_name("aside") if (shared.live.with_name("aside")).exists() else shared.live
    before = snapshot(live)
    proofs = credential.reseed(shared.copy, [seat])
    assert len(proofs) == 1 and proofs[0].startswith("credential reseed skipped for claude-x: "), proofs
    assert credential.deferred(proofs)
    assert snapshot(live) == before, "nothing of the live folder was written"
    assert os.path.samestat((seat.home / LEAF).lstat(), judged), "the renewal stays in the seat"
    assert [entry.name for entry in shared.staged.iterdir()] == [LEAF]


def test_the_locked_proof_needs_the_exact_approved_target(shared, monkeypatch, tmp_path):
    """A link whose value merely stays stable under the lock is not enough: it must name the approved leaf."""
    seat = chair(shared)
    judged = renew(seat, b"synthetic renewal", T0 + 10**9)
    other = tmp_path / "other"
    other.mkdir()
    write(other / LEAF, b"synthetic other", T0)
    claimed = pool_fence.Approved(other, LEAF, [other.stat().st_dev, other.stat().st_ino])
    monkeypatch.setattr(pool_fence, "approved_source", lambda pool: claimed)
    before, elsewhere = snapshot(shared.live), snapshot(other)
    proofs = credential.reseed(shared.copy, [seat])
    assert proofs == ["credential reseed skipped for claude-x: the staged link is not the approved one; "
                      "the next round retries"]
    assert snapshot(shared.live) == before and snapshot(other) == elsewhere
    assert os.path.samestat((seat.home / LEAF).lstat(), judged)


def test_a_renewal_that_cannot_be_judged_stays_in_its_home(shared):
    seat = chair(shared)
    judged = renew(seat, b"synthetic unknown", T0 + 10**9)
    UNPROVED.add(os.path.realpath(seat.home / LEAF))
    before = snapshot(shared.live)
    proofs = credential.reseed(shared.copy, [seat])
    assert proofs == ["credential reseed skipped for claude-x: chair's renewal cannot be judged; it stays in its home; "
                      "the next round retries"]
    assert credential.deferred(proofs)
    lines, kept = credential.carry_before_teardown(shared.copy, [seat])
    assert lines == proofs and kept == ["chair"]
    assert os.path.samestat((seat.home / LEAF).lstat(), judged), "never relinked away"
    assert_live_unchanged(shared, before)


REPLACED = {
    "approved link missing": lambda w: (w.staged / LEAF).unlink(),
    "a plain file in its place": lambda w: ((w.staged / LEAF).unlink(), write(w.staged / LEAF, b"synthetic own", T0)),
}


@pytest.mark.parametrize("how", sorted(REPLACED))
def test_a_pool_staged_with_a_link_never_becomes_standalone(shared, how):
    seat = chair(shared, temporary=True)
    judged = renew(seat, b"synthetic renewal", T0 + 10**9)
    REPLACED[how](shared)
    staged = snapshot(shared.staged)
    before = snapshot(shared.live)
    reason = pool_fence.refusal(shared.pool)
    assert reason is not None and "approved link" in reason
    assert pool_fence.approved_source(shared.pool) == reason
    assert credential.pool_file(shared.pool) is None
    assert credential.reseed(shared.copy, [seat]) == [], "a refused pool judges nothing"
    lines, kept = credential.carry_before_teardown(shared.copy, [seat])
    assert kept == ["chair"] and lines == [f"chair: {reason}; its home is kept unjudged"]
    credential.retire_home(shared.copy, seat)
    assert os.path.samestat((seat.home / LEAF).lstat(), judged), "the renewal is kept, not lost with the home"
    assert (shared.copy.runtime / credential.HELD / "chair.json").exists()
    assert snapshot(shared.staged) == staged
    assert_live_unchanged(shared, before)


def test_a_temporary_seat_carries_before_its_home_is_removed(shared):
    seat = chair(shared, temporary=True)
    renew(seat, b"synthetic renewal", T0 + 10**9)
    credential.retire_home(shared.copy, seat)
    assert (shared.live / LEAF).read_bytes() == b"synthetic renewal", "carried first"
    assert not seat.home.parent.exists(), "then the home went"
    assert_link_kept(shared)


def test_a_temporary_seat_whose_carry_is_held_keeps_its_home_until_it_settles(shared, monkeypatch):
    monkeypatch.setattr(credential, "DOWN_WAIT", 0)
    seat = chair(shared, temporary=True)
    judged = renew(seat, b"synthetic renewal", T0 + 10**9)
    before = snapshot(shared.live)
    descriptor = lock_live(shared)
    try:
        credential.retire_home(shared.copy, seat)
        assert os.path.samestat((seat.home / LEAF).lstat(), judged), "the home is held with its renewal"
        assert (shared.copy.runtime / credential.HELD / "chair.json").exists(), "and named on the status line"
        assert credential.settle_held(shared.copy, wait=0) == [
            "credential reseed skipped for claude-x: the shared sign-in's lock was held; the newer renewal stays in "
            "the throwaway; the next round retries"]
        assert seat.home.exists()
    finally:
        os.close(descriptor)
    assert_live_unchanged(shared, before)
    lines = credential.settle_held(shared.copy)
    assert lines[0] == CARRIED and lines[-1] == "chair's home removed once its held renewal was judged for claude-x"
    assert not seat.home.parent.exists()
    assert (shared.live / LEAF).read_bytes() == b"synthetic renewal"


@pytest.mark.parametrize("temporary", [False, True])
def test_the_teardown_entry_carries_or_names_the_homes_that_stay(shared, temporary):
    seat = chair(shared, temporary=temporary)
    judged = renew(seat, b"synthetic renewal", T0 + 10**9)
    descriptor = lock_live(shared)
    try:
        lines, kept = credential.carry_before_teardown(shared.copy, [seat], wait=0)
    finally:
        os.close(descriptor)
    assert credential.deferred(lines) and kept == ["chair"]
    assert os.path.samestat((seat.home / LEAF).lstat(), judged), "nothing removes a home that did not settle"
    assert (shared.copy.runtime / credential.HELD / "chair.json").exists() is temporary
    lines, kept = credential.carry_before_teardown(shared.copy, [seat], wait=0)
    assert lines == [CARRIED, "chair relinked to claude-x"] and kept == []
    assert seat.home.exists(), "the entry removes nothing itself"
    assert_link_kept(shared, seat)


def test_the_teardown_entry_judges_only_a_program_proved_ended(shared):
    running = chair(shared, "running")
    unread = chair(shared, "unread")
    alive = SimpleNamespace(pool=shared.pool.name, pid=os.getpid(), start=seatmod.process_start(os.getpid()))
    running.launched = lambda: alive
    unread.launched = lambda: (_ for _ in ()).throw(ShipError("launch record unreadable"))
    judged = {seat.name: renew(seat, b"synthetic renewal", T0 + 10**9) for seat in (running, unread)}
    before = snapshot(shared.live)
    lines, kept = credential.carry_before_teardown(shared.copy, [running, unread])
    assert kept == ["running", "unread"]
    assert lines == ["running: its program's end is not proved; its home is kept unjudged",
                     "unread: launch unreadable (launch record unreadable); its home is kept unjudged"]
    assert_live_unchanged(shared, before)
    for seat in (running, unread):
        assert os.path.samestat((seat.home / LEAF).lstat(), judged[seat.name])
