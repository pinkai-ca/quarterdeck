"""A named drill never touches the live ship: it runs on a copy with its own sessions and runtime."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from quarterdeck import drill, follow_geometry, ship as shipmod
from quarterdeck.tmux import Tmux, ship_socket


def test_a_named_ship_is_drilled_on_a_copy_with_its_own_sessions(enterprise_ship: Path):
    (enterprise_ship / "runtime" / "post" / "store").mkdir(parents=True)
    (enterprise_ship / "runtime" / "post" / "store" / "live-message.json").write_text("{}")
    live = shipmod.load(enterprise_ship)
    copy, folder = drill.temporary_copy(live)
    try:
        assert copy.folder != live.folder and copy.folder.parent == folder
        assert [s.title for s in copy.sessions.values()] == ["qd-drill Ship's Bridge", "qd-drill Operator's Office", "qd-drill Crew"]
        assert copy.pools.keys() == live.pools.keys() and copy.seats.keys() == live.seats.keys(), "the real pools and programs"
        assert not (copy.folder / "runtime").exists() and not (copy.folder / ".git").exists(), "no live state, no repository"
        assert follow_geometry.disposable(copy, Tmux(str(ship_socket(copy)), ship=True))
        assert not follow_geometry.disposable(copy, Tmux(str(ship_socket(live)), ship=True))
        assert (enterprise_ship / "runtime" / "post" / "store" / "live-message.json").exists(), "the live runtime is untouched"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_a_drill_copy_stages_its_subscription_pools_before_it_loads(enterprise_ship: Path):
    from quarterdeck import credential, pool_fence

    live = shipmod.load(enterprise_ship)
    copy, folder = drill.temporary_copy(live)
    try:
        scratch = folder / pool_fence.SCRATCH / pool_fence.POOLS / copy.folder.name
        for name in ("claude-primary", "claude-secondary", "codex", "google"):
            assert copy.pools[name].config_dir == scratch / name, f"{name} is staged inside the scratch"
            assert live.pools[name].config_dir != copy.pools[name].config_dir
        claude = copy.pools["claude-primary"]
        assert os.readlink(credential.pool_file(claude)) == str(live.pools["claude-primary"].config_dir.resolve()
                                                               / ".credentials.json")
        assert copy.pools["anthropic-api"].api_key and copy.pools["local"].endpoint, "keys and endpoints stay"
        assert pool_fence.refusals(copy) == []
        record = json.loads((folder / pool_fence.SCRATCH / pool_fence.RECORD).read_text())
        assert record["ships"][copy.folder.name]["socket"] == str(ship_socket(copy))
        assert sorted(record["ships"][copy.folder.name]["pools"]) == [
            "claude-primary", "claude-secondary", "codex", "google"]
        assert pool_fence.refusals(live) == [] and credential.pool_file(claude) != credential.pool_file(
            live.pools["claude-primary"]), "the live ship is ordinary and keeps its own pools"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_the_drydock_copy_is_bound_to_its_scratch_and_socket():
    from quarterdeck import pool_fence

    ship, tmux, folder = drill.temporary_drydock()
    try:
        record = json.loads((folder / pool_fence.SCRATCH / pool_fence.RECORD).read_text())
        assert record["ships"] == {"drydock": dict(identity=[ship.folder.stat().st_dev, ship.folder.stat().st_ino],
                                                   socket=tmux.socket, pools={})}
        assert pool_fence.refusals(ship) == []
    finally:
        assert tmux.close()
        shutil.rmtree(folder, ignore_errors=True)
