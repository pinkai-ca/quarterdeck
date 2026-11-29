"""Codex 0.166.0's measured effort vocabulary at launch; see tests/fixtures/codex/0.166.0/ultra-README.md."""

import subprocess

import pytest

from quarterdeck import endpoint, harness, seat as seatmod, ship as shipmod
from quarterdeck.harness import base
from quarterdeck.harness.capabilities import validate_effort

LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")


@pytest.fixture
def no_programs(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("an effort gate tried to observe a native program or endpoint")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(base, "program_version", forbidden)
    monkeypatch.setattr(base, "_version_in_runtime", forbidden)
    monkeypatch.setattr(endpoint, "choose", forbidden)


def codex_ship(folder, effort):
    (folder / "ship.toml").write_text(f'''[ship]
name = "ship-example"
workspace = "."
[sessions.crew-example]
title = "Crew example"
[pools.pool-example]
provider = "openai"
[seats.worker-example]
session = "crew-example"
harness = "codex"
pool = ["pool-example"]
model = "gpt-6.2-astra"
effort = "{effort}"
''')
    return shipmod.load(folder)


def launch_selection(ship, monkeypatch, version):
    seat = seatmod.Seat(ship, ship.seat("worker-example"), tmux=None)
    monkeypatch.setattr(seatmod, "_version_in_runtime", lambda *args: version)
    return seat._observe_selection()


def test_an_ultra_seat_on_installed_0166_launches_with_no_unchecked_note(tmp_path, no_programs, monkeypatch):
    ship = codex_ship(tmp_path, "ultra")
    assert launch_selection(ship, monkeypatch, "0.166.0") == ("0.166.0", None)
    assert not ship.runtime.exists()


@pytest.mark.parametrize("version", (None, "0.165.0", "0.172.0"))
def test_an_ultra_seat_on_an_unmeasured_codex_keeps_its_unchecked_note(tmp_path, no_programs, monkeypatch, version):
    ship = codex_ship(tmp_path, "ultra")
    observed, note = launch_selection(ship, monkeypatch, version)
    assert observed == version
    assert note == f"levels of codex {version or 'version unknown'} not measured; 'ultra' unchecked"


@pytest.mark.parametrize("effort", LEVELS)
def test_every_named_0166_effort_passes_installed_validation(effort):
    assert validate_effort(harness.get("codex"), effort, version="0.166.0", installed=True) is None


def test_the_0166_facts_are_exact_and_version_scoped():
    reader = harness.get("codex")
    facts = reader.effort_capability("0.166.0")
    assert facts.kind == "levels" and facts.levels == LEVELS and facts.measured and not facts.complete
    for version in (None, "0.165.0", "0.172.0"):
        assert reader.effort_capability(version).measured is False


def test_a_custom_effort_is_refused_on_0166_with_its_levels_named(tmp_path, no_programs, monkeypatch):
    ship = codex_ship(tmp_path, "custom-example")  # the program would pass it through; no model offers it
    with pytest.raises(shipmod.ShipError) as caught:
        launch_selection(ship, monkeypatch, "0.166.0")
    assert "'custom-example'" in str(caught.value) and ", ".join(LEVELS) in str(caught.value)


def test_a_pure_load_refuses_no_codex_effort(tmp_path, no_programs):
    assert codex_ship(tmp_path, "custom-example").seat("worker-example").effort == "custom-example"
