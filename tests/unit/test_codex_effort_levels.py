"""Codex 0.166.0's measured effort vocabulary at launch; see tests/fixtures/codex/0.166.0/ultra-README.md."""

import subprocess

import pytest

from quarterdeck import endpoint, harness, seat as seatmod, ship as shipmod, version_reading
from quarterdeck.harness import base
from quarterdeck.harness.capabilities import EffortCapability, effort_facts, validate_effort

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
    monkeypatch.setattr(version_reading, "observe", lambda *args, **kwargs: version_reading.Observation(version))
    observed, note = seat._observe_selection()
    return observed.version, note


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
    facts = effort_facts(reader, "0.166.0")
    assert facts.kind == "levels" and facts.levels == LEVELS and facts.measured and not facts.complete
    assert facts.custom and facts.version == "0.166.0"
    for version in (None, "0.165.0", "0.172.0"):
        other = effort_facts(reader, version)
        assert (other.kind, other.levels, other.custom, other.measured, other.complete) == \
            ("unknown", (), False, False, False)
        assert other.version == version


@pytest.mark.parametrize("version", (None, "0.165.0", "0.166.0", "0.172.0"))
def test_the_adapter_capability_stays_unknown(version):
    """The adapter's own reading, which `qd controls --harness codex` shows with no version, holds no vocabulary."""
    facts = harness.get("codex").effort_capability(version)
    assert (facts.kind, facts.levels, facts.custom, facts.measured, facts.complete) == \
        ("unknown", (), False, False, False)


@pytest.mark.parametrize("effort", ("custom-example", "bogus"))
def test_a_custom_effort_launches_on_0166_with_an_explicit_unchecked_note(tmp_path, no_programs, monkeypatch, effort):
    """0.166.0 takes any other string as a custom effort and draws it by name (the measured "bogus" launch)."""
    ship = codex_ship(tmp_path, effort)
    observed, note = launch_selection(ship, monkeypatch, "0.166.0")
    assert observed == "0.166.0"
    assert note == (f"{effort!r} is not one of codex 0.166.0's named efforts ({', '.join(LEVELS)}); "
                    "the program takes it as a custom effort; unchecked")
    assert ship.seat("worker-example").effort == effort, "the string reaches the launch unchanged"


@pytest.mark.parametrize("version", (None, "0.165.0", "0.172.0"))
def test_a_custom_effort_on_an_unmeasured_codex_keeps_the_ordinary_note(tmp_path, no_programs, monkeypatch, version):
    observed, note = launch_selection(codex_ship(tmp_path, "custom-example"), monkeypatch, version)
    assert note == f"levels of codex {version or 'version unknown'} not measured; 'custom-example' unchecked"


@pytest.mark.parametrize("complete", (True, False))
def test_a_measured_vocabulary_without_custom_acceptance_still_refuses(monkeypatch, complete):
    reader = harness.get("fake")
    monkeypatch.setattr(reader, "efforts", EffortCapability("levels", ("fixture-light",), ("fixture-version",),
                                                            complete=complete))
    with pytest.raises(shipmod.ShipError, match="the levels are fixture-light"):
        validate_effort(reader, "custom-example", version="fixture-version", installed=True)


def test_custom_acceptance_never_loosens_a_complete_vocabulary(monkeypatch):
    reader = harness.get("fake")
    monkeypatch.setattr(reader, "efforts", EffortCapability("levels", ("fixture-light",), ("fixture-version",),
                                                            complete=True, custom=True))
    with pytest.raises(shipmod.ShipError, match="the levels are fixture-light"):
        validate_effort(reader, "custom-example", version="fixture-version", installed=True)


def test_only_codex_declares_custom_acceptance():
    assert [name for name in harness.NAMES if effort_facts(harness.get(name), "0.166.0").custom] == ["codex"]
    assert not any(harness.get(name).effort_capability(version).custom
                   for name in harness.NAMES for version in (None, "0.166.0"))


def test_a_pure_load_refuses_no_codex_effort(tmp_path, no_programs):
    assert codex_ship(tmp_path, "custom-example").seat("worker-example").effort == "custom-example"
