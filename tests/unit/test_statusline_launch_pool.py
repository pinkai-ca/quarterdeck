"""Claude's footer marks the subscription its seat was launched on, never the shared cache's older seat reading.

Made-up pools, cached readings and launch records only. Each draw runs as Claude Code runs it: the exact command the
launch's home build wrote."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time

import pytest

from quarterdeck.harness import claude_statusline as line
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.ship import Pool, SeatSpec

SHIP = ('[pools.codex]\nprovider = "openai"\n[pools.claude]\nprovider = "anthropic"\n'
        '[pools.claude-primary]\nprovider = "anthropic"\n[pools.claude-secondary]\nprovider = "anthropic"\n'
        '[seats.engineer]\npool = ["codex", "claude", "claude-primary", "claude-secondary"]\n')
POOLS = {"codex": 0.31, "claude": 0.12, "claude-primary": 0.44, "claude-secondary": 0.07}


def ship_on(folder: Path, cached: str) -> Path:
    """One seat, every subscription current, and the shared cache, inside its seat TTL, naming ``cached``."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ship.toml").write_text(SHIP)
    cache = folder / "runtime" / "statusline" / "readings.json"
    cache.parent.mkdir(parents=True)
    now = time.time()
    resets = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    cache.write_text(json.dumps(dict(
        ledger_attempted_at=now, ledger_at=now, ledger_unavailable=False, seats_attempted_at=now, seats_at=now,
        seats={"engineer": cached}, pools={name: "subscription" for name in POOLS}, launched_pools=list(POOLS),
        windows=[dict(pool=name, wall=False, current=True, complete=True, failed=False, window="7d", used=used,
                      resets_at=resets, blocks=True, group=None) for name, used in POOLS.items()])))
    return cache


def launch_record(folder: Path, pool: str, **changes) -> Path:
    """The seat's committed launch record, as Seat._up writes it."""
    record = dict(pane="%1", pid=4242, at=datetime.now(timezone.utc).isoformat(), pool=pool, resume=None,
                  argv=["claude"], version="2.1.331", harness="claude", records_before=[], start="4242")
    record.update(changes)
    path = folder / "runtime" / "trusted" / "engineer" / "launch.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record))
    return path


def build(tmp_path: Path, pool: Pool, template: Path | None = None, settings=None, home=None) -> list[str]:
    seat = SeatSpec("engineer", "crew", "engineering", "claude", tuple(POOLS), settings=settings or {})
    home = home or tmp_path / "home"
    ClaudeHarness().build_home(home, seat, pool, template)
    return shlex.split(json.loads((home / "settings.json").read_text())["statusLine"]["command"])


def draw(command: list[str], folder: Path) -> str:
    env = {**os.environ, "QD_SHIP": str(folder), "QD_SEAT": "engineer", "QD_STATUSLINE_WIDTH": "200"}
    done = subprocess.run(command, input="{}", text=True, capture_output=True, env=env, timeout=20)
    assert done.returncode == 0, done.stderr
    return line.ANSI.sub("", done.stdout)


def marked(text: str) -> list[str]:
    return re.findall(r"● (\S+)", text)


def test_a_move_to_claude_inside_the_old_seat_ttl_marks_claude_on_the_first_draw(tmp_path):
    folder = tmp_path / "ship"
    cache = ship_on(folder, "codex")
    command = build(tmp_path, Pool("claude", "anthropic"))
    assert command[-1] == "--launch-pool=claude"
    launch_record(folder, "claude")
    text = draw(command, folder)
    assert marked(text) == ["Claude"], text
    assert "seat subscription unknown" not in text and "12%" in text and "31%" in text
    assert json.loads(cache.read_text())["seats"] == {"engineer": "codex"}, "the shared cache still names Codex"


def test_a_same_program_move_rebuilds_the_command_and_marks_the_new_pool(tmp_path):
    """Claude to Claude, primary to secondary with the conversation kept: the same home is built again."""
    folder = tmp_path / "ship"
    ship_on(folder, "claude-primary")
    home = tmp_path / "home"
    first = build(tmp_path, Pool("claude-primary", "anthropic"), home=home)
    launch_record(folder, "claude-primary")
    assert marked(draw(first, folder)) == ["Primary"]
    moved = build(tmp_path, Pool("claude-secondary", "anthropic"), home=home)
    assert moved[-1] == "--launch-pool=claude-secondary" and moved[:-1] == first[:-1]
    launch_record(folder, "claude-secondary")
    assert marked(draw(moved, folder)) == ["Secondary"]
    assert marked(draw(first, folder)) == [], "a command naming the pool the launch has left marks nothing"


@pytest.mark.parametrize("evidence", ["missing", "malformed", "not an object", "another program", "no pool",
                                      "oversized", "a link", "a folder"])
def test_launch_evidence_that_does_not_prove_the_pool_draws_no_mark(tmp_path, evidence):
    folder = tmp_path / "ship"
    ship_on(folder, "codex")
    command = build(tmp_path, Pool("claude", "anthropic"))
    path = launch_record(folder, "claude")
    if evidence == "missing":
        path.unlink()
    elif evidence == "malformed":
        path.write_text('{"pool": "claude", "harness": "claude"')
    elif evidence == "not an object":
        path.write_text('["claude"]')
    elif evidence == "another program":
        launch_record(folder, "claude", harness="codex")
    elif evidence == "no pool":
        launch_record(folder, "")
    elif evidence == "oversized":
        launch_record(folder, "claude", argv=["x" * (line.LAUNCH_LIMIT + 1)])
    elif evidence == "a link":
        real = path.with_name("elsewhere.json")
        path.rename(real)
        path.symlink_to(real)
    elif evidence == "a folder":
        path.unlink()
        path.mkdir()
    text = draw(command, folder)
    assert marked(text) == [], text
    assert "seat subscription unknown" in text, "never the cache's Codex, never the declaration's first pool"


def test_a_record_on_another_pool_than_the_command_draws_no_mark(tmp_path):
    folder = tmp_path / "ship"
    ship_on(folder, "claude")
    launch_record(folder, "codex")
    assert marked(draw(build(tmp_path, Pool("claude", "anthropic")), folder)) == []


@pytest.mark.parametrize("change", ["replaced", "rewritten"])
def test_a_record_that_changes_while_it_is_read_proves_nothing(tmp_path, monkeypatch, change):
    folder = tmp_path / "ship"
    path = launch_record(folder, "claude")
    assert line.launch_pool(folder, "engineer") == "claude"
    real = os.read

    def reading(descriptor, size):
        data = real(descriptor, size)
        if data:
            if change == "replaced":  # a new launch's record put in place by rename, as the seat writes it
                newer = path.with_name("newer.json")
                newer.write_text(path.read_text())
                os.replace(newer, path)
            else:
                with open(path, "a") as handle:
                    handle.write(" ")
        return data

    monkeypatch.setattr(line.os, "read", reading)
    assert line.launch_pool(folder, "engineer") is None


@pytest.mark.parametrize("seat", ["", ".", "..", "a/b", "nul\0seat"])
def test_a_seat_name_that_is_not_one_folder_reads_nothing(tmp_path, seat):
    assert line.launch_pool(tmp_path, seat) is None


def test_an_older_command_without_the_pool_keeps_the_cached_reading(tmp_path):
    folder = tmp_path / "ship"
    ship_on(folder, "codex")
    launch_record(folder, "claude")
    command = build(tmp_path, Pool("claude", "anthropic"))[:-1]
    assert marked(draw(command, folder)) == ["Codex"]


def test_display_only_marks_the_same_and_refresh_reads_as_before(tmp_path, monkeypatch):
    folder = tmp_path / "ship"
    cache = ship_on(folder, "codex")
    launch_record(folder, "claude")
    command = build(tmp_path, Pool("claude", "anthropic"))
    assert marked(draw([*command, "--show"], folder)) == ["Claude"]
    before = json.loads(cache.read_text())
    calls = []
    monkeypatch.setattr(line, "qd_reading", lambda *args: calls.append(args))
    monkeypatch.setattr(line.sys, "argv", [command[3], "--refresh", command[-1]])
    monkeypatch.setenv("QD_SHIP", str(folder))
    line.main()
    assert [args[1] for args in calls] == ["ledger"] and json.loads(cache.read_text())["seats"] == before["seats"]


def test_a_ship_or_seat_status_line_keeps_its_precedence(tmp_path):
    template = tmp_path / "template"
    template.mkdir()
    (template / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": "ship footer"}}))
    assert build(tmp_path, Pool("claude", "anthropic"), template) == ["ship", "footer"]
    seat_line = {"statusLine": {"type": "command", "command": "seat footer"}}
    assert build(tmp_path, Pool("claude", "anthropic"), template, settings=seat_line) == ["seat", "footer"]


@pytest.mark.parametrize("name", ["claude it's", "claude-$HOME", "claude;two", "claude `x`"])
def test_the_pool_is_one_shell_quoted_word(tmp_path, name):
    command = build(tmp_path, Pool(name, "anthropic"))
    assert command[-1] == f"--launch-pool={name}" and len(command) == 5


def test_a_key_or_endpoint_pool_gets_no_cell_and_no_mark(tmp_path):
    folder = tmp_path / "ship"
    ship_on(folder, "codex")
    launch_record(folder, "local-endpoint")
    text = draw(build(tmp_path, Pool("local-endpoint", "local")), folder)
    assert marked(text) == [] and "seat subscription unknown" not in text and "31%" in text
