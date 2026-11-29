"""A release qualification's private ship inside a disposable origin keeps the origin's fence and lease.

Synthetic throughout: the "live" sign-in is a temporary folder of made-up bytes, freshness is read from file metadata
alone, the staged release is fixture bytes that never run, and the seat programs are local sleepers on a private tmux
server of the test's own. No provider program runs and no real sign-in is read.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from quarterdeck import (check, credential, disposable_lease as lease, pool_fence, seat as seatmod,
                         ship as shipmod, trusted_files)
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_release as release
from quarterdeck.harness.claude import ClaudeHarness
from tests.unit.test_claude_qualification import staged_world
from tests.unit.test_disposable_lease import SAFETY, private_server, sleeper
from tests.unit.test_pool_fence_carry import LEAF, T0, metadata_freshness, snapshot, write

DECLARATION = """[ship]
name = "origin"

[pools.claude-x]
provider = "anthropic"
config_dir = "{claude}"
"""
CARRIED = "claude-x: release-check's newer renewal carried into the shared sign-in it stages · the staged link kept"


@pytest.fixture
def fenced(tmp_path, monkeypatch):
    """A disposable origin whose one subscription pool is staged with an approved link to a synthetic live sign-in,
    holding a staged release candidate and a baseline pin."""
    monkeypatch.setattr(ClaudeHarness, "freshness", metadata_freshness)
    live = tmp_path / "host" / ".claude"
    live.mkdir(parents=True)
    write(live / LEAF, b"synthetic live", T0)
    source = tmp_path / "source"
    source.mkdir()
    (source / "ship.toml").write_text(DECLARATION.format(claude=live))
    root = tmp_path / "scratch"
    root.mkdir(mode=0o700)
    folder = root / "origin"
    shutil.copytree(source, folder)
    pool_fence.mark(root)
    pool_fence.stage_copy(root, folder, source, socket=None)
    staged = staged_world(folder)
    origin = replace(shipmod.load(folder), program_pins=staged.origin.program_pins)
    pool = origin.pools["claude-x"]
    yield SimpleNamespace(root=root, folder=folder, live=live, origin=origin, pool=pool, staged=pool.config_dir,
                          link=(pool.config_dir / LEAF).lstat(), world=staged, tmp=tmp_path)


def assert_link_kept(fenced):
    link = fenced.staged / LEAF
    assert os.path.samestat(link.lstat(), fenced.link) and os.readlink(link) == str(fenced.live / LEAF)
    assert [entry.name for entry in fenced.staged.iterdir()] == [LEAF], "nothing else lands in the staged folder"


def renewed_seat(ship, pool, name="release-check"):
    """A temporary seat whose program has ended after renaming its own renewal over its link."""
    home = ship.runtime / "seats" / name / "home"
    home.mkdir(parents=True)
    launched = SimpleNamespace(pool=pool.name, pid=os.getpid(), start="ended")
    spec = SimpleNamespace(temporary=True, sandbox=None, pools=[pool.name])
    seat = SimpleNamespace(name=name, pool=pool, home=home, launched=lambda: launched, spec=spec)
    write(home / LEAF, b"synthetic renewal", T0 + 10**9)
    return seat


def private_folder(fenced, token="witness-test"):
    parent = forms.location(fenced.origin.runtime, fenced.world.candidate.sha256) / token
    parent.mkdir(mode=0o700, parents=True)
    return parent / "ship"


def nested_declaration(folder: Path, staged: Path) -> shipmod.Ship:
    folder.mkdir(mode=0o700, parents=True)
    text = ""
    for table, values in (("ship", {"name": folder.name, "workspace": str(folder / "workspace")}),
                          ("pools.claude-x", {"provider": "anthropic", "config_dir": str(staged)})):
        for key, value in values.items():
            text = shipmod.edit(text, table, key, value)
    (folder / "ship.toml").write_text(text)
    return shipmod.load(folder)


def test_the_private_ship_of_a_fenced_origin_carries_a_renewal_to_the_live_sign_in(fenced, monkeypatch):
    private = SimpleNamespace(_private=True, _owned=object(), _closed=False,
                              socket=str(fenced.tmp / "private-endpoint"))
    seen = {}

    @contextmanager
    def temporary(copied, tmux, spec, orders, purpose):
        pool = copied.pools["claude-x"]
        seen["fence"] = (pool_fence.refusal(pool), pool_fence.approved_source(pool))
        seen["entry"] = pool_fence.ship_entry(copied.folder)[1]
        seat = renewed_seat(copied, pool)
        seen["proofs"] = credential.reseed(copied, [seat], wait=credential.DOWN_WAIT, include_usage=False)
        yield SimpleNamespace(ship=copied, tmux=tmux, spec=spec, name=spec.name)

    monkeypatch.setattr(check, "check_pool", lambda origin, adapter: (origin.pools["claude-x"], None))
    monkeypatch.setattr(seatmod, "temporary_seat", temporary)
    folder = private_folder(fenced)
    with release.verified_executable(fenced.origin.runtime, fenced.world.candidate) as stream:
        with qualification.private_seat(fenced.origin, fenced.world.candidate, stream, tmux=private, folder=folder):
            pass
    refusal, approved = seen["fence"]
    assert refusal is None and isinstance(approved, pool_fence.Approved), "the private pool answers as the origin's"
    assert approved.directory == fenced.live and approved.leaf == LEAF
    assert seen["entry"]["socket"] == private.socket, "the private server's endpoint is bound before any start"
    assert seen["proofs"][0] == CARRIED
    assert_link_kept(fenced)
    assert (fenced.live / LEAF).read_bytes() == b"synthetic renewal", "the live sign-in holds the renewal"
    assert pool_fence.refusal(fenced.pool) is None, "the origin's pool stays fenced and accepted"
    relative = folder.relative_to(fenced.root).as_posix()
    assert relative in json.loads((fenced.root / pool_fence.SCRATCH / pool_fence.RECORD).read_text())["ships"]
    pool_fence.release_nested(folder)  # a standing folder stays bound
    assert pool_fence.ship_entry(folder) is not None
    shutil.rmtree(folder.parent)
    pool_fence.release_nested(folder)
    assert relative not in json.loads((fenced.root / pool_fence.SCRATCH / pool_fence.RECORD).read_text())["ships"]


def test_an_unbound_nested_ship_is_refused_and_overwrites_nothing(fenced):
    nested = nested_declaration(private_folder(fenced), fenced.staged)
    pool = nested.pools["claude-x"]
    assert pool_fence.root_of(nested.folder) == fenced.root
    assert "is not bound" in pool_fence.refusal(pool)
    assert credential.pool_file(pool) is None
    before = snapshot(fenced.live)
    seat = renewed_seat(nested, pool)
    credential.reseed(nested, [seat], wait=credential.DOWN_WAIT, include_usage=False)
    assert_link_kept(fenced)
    assert snapshot(fenced.live) == before and (fenced.live / LEAF).read_bytes() == b"synthetic live"
    assert (seat.home / LEAF).read_bytes() == b"synthetic renewal", "the renewal stays in the seat's home"
    assert pool_fence.refusal(fenced.pool) is None


def test_an_ordinary_reseed_never_writes_over_a_staged_link(fenced):
    elsewhere = nested_declaration(fenced.tmp / "elsewhere" / "ship", fenced.staged)
    pool = elsewhere.pools["claude-x"]
    assert pool_fence.root_of(elsewhere.folder) is None and pool_fence.approved_source(pool) is None
    before = snapshot(fenced.live)
    seat = renewed_seat(elsewhere, pool)
    proofs = credential.reseed(elsewhere, [seat], wait=credential.DOWN_WAIT, include_usage=False)
    assert any("carried only by its fence" in line for line in proofs), proofs
    assert_link_kept(fenced)
    assert snapshot(fenced.live) == before
    assert pool_fence.refusal(fenced.pool) is None


def test_bind_nested_refuses_a_folder_outside_its_origins_runtime(fenced):
    with pytest.raises(shipmod.ShipError, match="not inside the runtime"):
        pool_fence.bind_nested(fenced.folder, fenced.tmp / "outside" / "ship", ["claude-x"], socket=None)
    with pytest.raises(shipmod.ShipError, match="never staged"):
        pool_fence.bind_nested(fenced.folder, private_folder(fenced), ["absent"], socket=None)
    ordinary = fenced.tmp / "ordinary"
    ordinary.mkdir()
    assert pool_fence.bind_nested(ordinary, ordinary / "runtime" / "x" / "ship", ["claude-x"], socket=None) is False


def test_the_lease_ends_the_private_server_and_seat_and_the_attempt_settles_interrupted(fenced, monkeypatch):
    """The origin's deadline arrives mid-attempt: the private server and the temporary seat's program are ended as
    the scratch's own, and the claim left behind settles as an interrupted qualification."""
    clock = SimpleNamespace(now=1_000_000.0)
    monkeypatch.setattr(lease, "clock", lambda: clock.now)
    monkeypatch.setattr(lease, "sleep", lambda seconds: setattr(clock, "now", clock.now + seconds))
    own = private_server("Private")
    program = sleeper()
    stack = ExitStack()
    try:
        digest = fenced.world.candidate.sha256
        with release._directory(fenced.origin.runtime) as root, release._state_folder(root) as source:
            with release._directory(source.path / "qualifications", 0o700, create_in=source) as parent:
                os.close(release._owned_file(parent.path / "attempt.lock", os.O_RDWR | os.O_CREAT, 0o600))
                with release._directory(parent.path / digest, 0o700, create_in=parent) as attempt:
                    qualification._publish(attempt, "started.json", b"{}")
        folder = private_folder(fenced)
        nested = nested_declaration(folder, fenced.staged)
        assert pool_fence.bind_nested(fenced.folder, folder, ["claude-x"], socket=own.socket)
        lease.admit(nested, "release-check's launch")  # the temporary seat's own gates, on the private ship
        lease.pin_server(nested, own)
        name = "release-check-test"
        (nested.runtime / "seats" / name).mkdir(parents=True)
        trusted_files.make(nested.runtime, name)
        trusted_files.path(nested.runtime, name, seatmod.TEMPORARY).write_text(json.dumps(
            dict(purpose="release qualification", harness="claude", pool="claude-x", human=False)))
        started = seatmod.process_start(program.pid)
        monkeypatch.setattr(seatmod, "_temporary_launch", lambda ship, seat: dict(
            pid=program.pid, start=started, pool="claude-x", harness="claude"))

        class Seat:
            def __init__(self, ship, spec, tmux):
                self.name, self.spec = spec.name, spec

            def launched(self):
                return SimpleNamespace(pid=program.pid, start=started) if self.name == name else None

        monkeypatch.setattr(seatmod, "Seat", Seat)
        monkeypatch.setattr(credential, "carry_before_teardown", lambda ship, seats, *, wait: ([], []))
        server_pid = own.server_pid()
        server_start = seatmod.process_start(server_pid)
        clock.now += 30 * 60
        assert lease.run_timer(fenced.root) == "expired"
        program.wait(timeout=SAFETY)
        assert not seatmod.process_alive(server_pid, server_start), "no private server answers"
        receipt = json.loads((fenced.root / pool_fence.SCRATCH / lease.RECEIPT).read_text())
        row = receipt["ships"][folder.relative_to(fenced.root).as_posix()]
        assert row["server"] == [f"server {server_pid} on {own.socket} ended"]
        assert row["programs"] == [f"{name}: program {program.pid} ended"]
        assert qualification.saved_result(fenced.origin.runtime, digest).state == "claimed"
        settled = qualification._settle_interrupted(fenced.origin.runtime, digest)
        assert (settled.state, settled.details) == ("held", ("qualification interrupted",))
        with pytest.raises(lease.Expired):
            lease.admit(nested, "release-check's launch")
    finally:
        stack.close()
        if program.poll() is None:
            program.kill()
        program.wait(timeout=SAFETY)
        own.close()
