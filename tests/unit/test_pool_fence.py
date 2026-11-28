"""Disposable ships' private pools: staged inside the scratch, refused when they escape it, never a live write.

A renewal carried into the shared sign-in is tested in test_pool_fence_carry.py, on synthetic stand-ins.

Synthetic throughout. The stand-ins for live sign-ins are empty files of mode 000 that no test opens: an audit hook
records any open, rename, link or removal that reaches them, and their directories' metadata must stand still. The
adapter's freshness reader is replaced by one that reads metadata only, so no credential's content is read either.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import check, credential, doctor, pool_fence, quota, service, servicectl, ship as shipmod
from quarterdeck.harness import home as homes
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.ship import ShipError

TRAPPED: set[str] = set()
TOUCHED: list[tuple[str, str]] = []
_EVENTS = {"open", "os.rename", "os.replace", "os.remove", "os.unlink", "os.symlink", "os.link", "os.chmod",
           "os.chown", "os.utime", "os.truncate", "shutil.copyfile", "shutil.move"}


def _trap(event, args):
    """An open follows its links to what it reads; any other act changes the name it is given, in its folder."""
    if event not in _EVENTS or not TRAPPED:
        return
    folders = {os.path.dirname(path) for path in TRAPPED}
    for value in args[1:2] if event in ("os.symlink", "os.link") else args[:2]:
        if not isinstance(value, (str, bytes, os.PathLike)):
            continue
        try:
            name = os.fsdecode(value)
            path = (os.path.realpath(name) if event == "open" else
                    os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(name))), os.path.basename(name)))
        except (TypeError, ValueError):
            continue
        if path in TRAPPED or event != "open" and os.path.dirname(path) in folders:
            TOUCHED.append((event, path))


sys.addaudithook(_trap)


def metadata_freshness(self, path):
    """A freshness reader of metadata alone; a read that reaches a live stand-in is recorded as touched."""
    if os.path.realpath(path) in TRAPPED:
        TOUCHED.append(("freshness", os.path.realpath(path)))
        return None
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (float(info.st_mtime_ns), 0.0) if stat.S_ISREG(info.st_mode) else None


def snapshot(folder: Path) -> dict:
    """Every entry's identity, size, times and mode, and the folder's own: metadata only."""
    def row(info):
        return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode
    return {".": row(folder.lstat()), **{entry.name: row(entry.lstat()) for entry in folder.iterdir()}}


DECLARATION = """[ship]
name = "origin"

[pools.claude-x]
provider = "anthropic"
config_dir = "{claude}"

[pools.codex-x]
provider = "openai"
home = "{codex}"

[pools.fake]
provider = "synthetic"
"""


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(ClaudeHarness, "freshness", metadata_freshness)
    host = tmp_path / "host"
    claude, codex = host / ".claude", host / ".codex"
    for home, name in ((claude, ".credentials.json"), (codex, "auth.json")):
        home.mkdir(parents=True)
        os.close(os.open(home / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o000))  # empty; never opened again
    origin = tmp_path / "origin"
    origin.mkdir()
    (origin / "ship.toml").write_text(DECLARATION.format(claude=claude, codex=codex))
    root = tmp_path / "scratch"
    root.mkdir(mode=0o700)
    folder = root / "origin"
    shutil.copytree(origin, folder)
    before = {home: snapshot(home) for home in (claude, codex)}
    TRAPPED.update({os.path.realpath(claude / ".credentials.json"), os.path.realpath(codex / "auth.json")})
    TOUCHED.clear()
    pool_fence.mark(root)
    pool_fence.stage_copy(root, folder, origin, socket=str(root / "socket"))
    yield SimpleNamespace(root=root, folder=folder, origin=origin, claude=claude, codex=codex, before=before)
    try:
        assert {home: snapshot(home) for home in (claude, codex)} == before, "the live sign-ins stood still"
        assert TOUCHED == [], "nothing reached a live sign-in"
    finally:
        TRAPPED.clear()
        TOUCHED.clear()


def staged(world, pool: str) -> Path:
    return world.root / pool_fence.SCRATCH / pool_fence.POOLS / "origin" / pool


def seat(ship, name: str, pool):
    home = ship.runtime / "seats" / name / "home"
    home.mkdir(parents=True)
    launched = SimpleNamespace(pool=pool.name)
    return SimpleNamespace(name=name, pool=pool, home=home, launched=lambda: launched)


def mutate(world, text: str) -> shipmod.Ship:
    (world.folder / "ship.toml").write_text(text)
    return shipmod.load(world.folder)


def test_a_copy_stages_each_subscription_pool_with_one_approved_link(world):
    copy = shipmod.load(world.folder)
    claude, codex = staged(world, "claude-x"), staged(world, "codex-x")
    assert copy.pools["claude-x"].config_dir == claude and copy.pools["codex-x"].config_dir == codex
    assert copy.pools["fake"].config_dir is None, "a pool with no sign-in directory is not staged"
    for folder, name, source in ((claude, ".credentials.json", world.claude), (codex, "auth.json", world.codex)):
        assert [entry.name for entry in folder.iterdir()] == [name]
        assert (folder / name).is_symlink() and os.readlink(folder / name) == str(source / name)
        assert stat.S_IMODE(folder.lstat().st_mode) == 0o700
    assert "home = " in (world.folder / "ship.toml").read_text() and str(world.codex) not in (
        world.folder / "ship.toml").read_text(), "the copy's declaration names only its staged folders"
    assert str(world.claude) in (world.origin / "ship.toml").read_text(), "the origin's declaration is unchanged"
    assert pool_fence.refusals(copy) == []
    assert credential.pool_file(copy.pools["claude-x"]) == claude / ".credentials.json"
    record = json.loads((world.root / pool_fence.SCRATCH / pool_fence.RECORD).read_text())
    assert record["root"] == dict(path=str(world.root), identity=[world.root.stat().st_dev, world.root.stat().st_ino],
                                  uid=os.getuid())
    bound = record["ships"]["origin"]
    assert bound["identity"] == [world.folder.stat().st_dev, world.folder.stat().st_ino]
    assert bound["socket"] == str(world.root / "socket")
    assert bound["pools"]["claude-x"] == dict(
        provider="anthropic", staged=f"{pool_fence.SCRATCH}/{pool_fence.POOLS}/origin/claude-x",
        identity=[claude.lstat().st_dev, claude.lstat().st_ino], credential=".credentials.json",
        source=str(world.claude / ".credentials.json"),
        source_home=[world.claude.stat().st_dev, world.claude.stat().st_ino])
    assert set(bound["pools"]) == {"claude-x", "codex-x"}


def test_an_ordinary_ship_keeps_its_live_pools_untouched(world):
    origin = shipmod.load(world.origin)
    assert pool_fence.refusals(origin) == [] and not pool_fence.fenced(origin.pools["claude-x"])
    assert credential.pool_file(origin.pools["claude-x"]) == world.claude / ".credentials.json"


def test_a_fake_seat_is_linked_to_the_staged_reference(world):
    copy = shipmod.load(world.folder)
    chair = seat(copy, "chair", copy.pools["claude-x"])
    homes.credential(copy.pools["claude-x"], chair.home / ".credentials.json", "CLAUDE_CODE_OAUTH_TOKEN")
    link = chair.home / ".credentials.json"
    assert os.readlink(link) == str(staged(world, "claude-x") / ".credentials.json")
    assert credential.reseed(copy, [chair]) == [], "a link is no refresh"


MUTATIONS = {
    "outside home": lambda w: mutate(w, (w.folder / "ship.toml").read_text().replace(
        str(staged(w, "claude-x")), str(w.claude))),
    "alias inside the scratch": lambda w: (os.symlink(w.claude, w.root / "alias"), mutate(w, (
        w.folder / "ship.toml").read_text().replace(str(staged(w, "claude-x")), str(w.root / "alias"))))[1],
    "staged folder swapped for a link": lambda w: (os.rename(staged(w, "claude-x"), w.root / "aside"),
                                                    os.symlink(w.claude, staged(w, "claude-x")),
                                                    shipmod.load(w.folder))[2],
    "staged folder replaced": lambda w: (os.rename(staged(w, "claude-x"), w.root / "aside"),
                                         os.mkdir(staged(w, "claude-x"), 0o700), shipmod.load(w.folder))[2],
    "second link": lambda w: (os.symlink(w.claude / ".claude.json", staged(w, "claude-x") / ".claude.json"),
                              shipmod.load(w.folder))[1],
    "retargeted link": lambda w: (os.unlink(staged(w, "claude-x") / ".credentials.json"),
                                  os.symlink(w.codex / "auth.json", staged(w, "claude-x") / ".credentials.json"),
                                  shipmod.load(w.folder))[2],
    "unstaged pool": lambda w: mutate(w, (w.folder / "ship.toml").read_text() + (
        f'\n[pools.claude-y]\nprovider = "anthropic"\nconfig_dir = "{w.claude}"\n')),
    "provider changed": lambda w: mutate(w, (w.folder / "ship.toml").read_text().replace(
        'provider = "anthropic"', 'provider = "xai"')),
}


@pytest.mark.parametrize("how", sorted(MUTATIONS))
def test_an_escaping_pool_is_refused_at_every_entry_before_side_effects(world, how, monkeypatch):
    copy = MUTATIONS[how](world)
    name = "claude-y" if how == "unstaged pool" else "claude-x"
    pool = copy.pools[name]
    reason = pool_fence.refusal(pool)
    assert reason is not None and name in reason
    assert credential.pool_file(pool) is None and not pool_fence.fenced(pool)
    assert any(name in line for line in pool_fence.refusals(copy))
    chair = seat(copy, "chair", pool)
    with pytest.raises(ShipError, match="seat home was not built"):
        homes.credential(pool, chair.home / ".credentials.json", "CLAUDE_CODE_OAUTH_TOKEN")
    assert list(chair.home.iterdir()) == []
    os.close(os.open(chair.home / ".credentials.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    detached = (chair.home / ".credentials.json").lstat()
    assert credential.reseed(copy, [chair]) == []
    assert credential.reseed(copy, [chair], wait=credential.DOWN_WAIT, include_usage=False) == []
    assert credential.settle_held(copy) == []
    assert os.path.samestat(detached, (chair.home / ".credentials.json").lstat()), "neither relinked nor promoted"
    assert not doctor.pool_check(pool).passed
    reader = SimpleNamespace(usage=lambda _: pytest.fail("usage read"), strict_usage_interval=False)
    usage = quota.read_usage(SimpleNamespace(ledger=SimpleNamespace(prepare_usage=lambda: None)), pool, reader)
    assert usage is not None and not usage.called and usage.error == reason
    with pytest.raises(ShipError, match="service start refused"):
        servicectl.start(copy)
    assert not (copy.runtime / "log").exists(), "refused before its log or process"
    monkeypatch.setattr(service, "acquire_lock", lambda _: pytest.fail("service lock taken"))
    with pytest.raises(ShipError, match="service start refused"):
        service.Service.run(SimpleNamespace(ship=copy, runtime=copy.runtime))
    logged = []
    passing = SimpleNamespace(ship=copy, runtime=copy.runtime, release_earlier_installer=lambda: None,
                              log=lambda *words, **fields: logged.append((words, fields)),
                              rebind=lambda: pytest.fail("a running service's pass went on"))
    service.Service._tick(passing)
    service.Service._tick(passing)
    assert [(words, fields["step"]) for words, fields in logged] == [(("error",), "pool-fence")], "logged once"
    runtime = sorted(copy.runtime.rglob("*"))
    with pytest.raises(ShipError, match="qd check refused"):
        check.check(copy, "fake", None)
    assert sorted(copy.runtime.rglob("*")) == runtime, "refused before its seat, usage read or outcome"


def test_an_unbound_or_broken_scratch_refuses_rather_than_runs_ordinarily(world):
    other = world.root / "other"
    shutil.copytree(world.origin, other)
    stranger = shipmod.load(other)
    assert all("not bound" in line for line in pool_fence.refusals(stranger))
    assert credential.pool_file(stranger.pools["claude-x"]) is None
    assert credential.pool_file(stranger.pools["fake"]) is None
    replaced = world.root / "replaced"
    os.rename(world.folder, replaced)
    shutil.copytree(replaced, world.folder)
    assert any("not the folder" in line for line in pool_fence.refusals(shipmod.load(world.folder)))
    shutil.rmtree(world.folder)
    os.rename(replaced, world.folder)
    assert pool_fence.refusals(shipmod.load(world.folder)) == []
    record = world.root / pool_fence.SCRATCH / pool_fence.RECORD
    record.write_text("not json")
    assert any("unreadable" in line for line in pool_fence.refusals(shipmod.load(world.folder)))


def test_staging_refuses_before_side_effects(world, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    shutil.copytree(world.origin, outside / "origin")
    before = sorted(p.relative_to(world.root) for p in world.root.rglob("*"))
    with pytest.raises(ShipError, match="not inside the disposable scratch"):
        pool_fence.stage_copy(world.root, outside / "origin", world.origin, socket=None)
    with pytest.raises(ShipError, match="already bound"):
        pool_fence.stage_copy(world.root, world.folder, world.origin, socket=None)
    assert sorted(p.relative_to(world.root) for p in world.root.rglob("*")) == before
    open_root = tmp_path / "shared"
    open_root.mkdir()
    open_root.chmod(0o777)
    with pytest.raises(ShipError, match="writable by others"):
        pool_fence.mark(open_root)
    assert not (open_root / pool_fence.SCRATCH).exists()
    inner = world.root / "loop"
    shutil.copytree(world.origin, inner)
    text = (inner / "ship.toml").read_text().replace(str(world.claude), str(world.root / pool_fence.SCRATCH))
    with pytest.raises(ShipError, match="record folder"):
        pool_fence.stage(world.root, inner, text, inner)


def test_a_reseed_must_open_the_staged_folder_itself(world):
    copy = shipmod.load(world.folder)
    pool = copy.pools["claude-x"]
    other = world.root / "other-dir"
    other.mkdir(mode=0o700)
    assert pool_fence.opened_refusal(pool, other.lstat()) is not None
    assert pool_fence.opened_refusal(pool, staged(world, "claude-x").lstat()) is None
    assert pool_fence.opened_refusal(shipmod.load(world.origin).pools["claude-x"], other.lstat()) is None
