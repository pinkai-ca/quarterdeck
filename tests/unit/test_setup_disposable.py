"""qd init --disposable and qd setup in a marked project: every subscription pool staged in the project's scratch and
each ship bound to it before anything of it starts. Synthetic operations only; no sign-in is read."""
import json
import os
from pathlib import Path

import pytest

from quarterdeck import cli, pool_fence, setup, setup_answers, ship
from quarterdeck.tmux import ship_socket

from .test_office_init import office_project  # noqa: F401
from .test_setup_flow import ScriptedOperations, answers, execute  # noqa: F401


def record(project: Path) -> dict:
    return json.loads((project / pool_fence.SCRATCH / pool_fence.RECORD).read_text())


def subscription_homes(current) -> dict:
    return {name: pool.config_dir for name, pool in current.pools.items()
            if pool.kind == "subscription" and pool.config_dir is not None}


class Watching(ScriptedOperations):
    """Records, at each step that could start or read anything, whether the ship's pools were fenced."""

    def readiness(self, current, selected):
        self.calls.append(("fenced", tuple(pool_fence.refusals(current)), tuple(subscription_homes(current).values())))
        return super().readiness(current, selected)

    def up(self, current):
        self.calls.append(("fenced at up", tuple(pool_fence.refusals(current))))
        return super().up(current)


def test_init_disposable_binds_the_office_before_its_desk_starts(office_project, monkeypatch):
    project, _ = office_project
    seen = []

    def up_desk(_, office):
        seen.append((pool_fence.refusals(office), office.pools["claude"].config_dir))
        return ["synthetic desk up"]

    monkeypatch.setattr(setup.Operations, "up_desk", up_desk)
    lines = setup.init_office(cli.build_parser().parse_args(["init", "--disposable"]))
    office = ship.load(project / "office")
    staged = project / pool_fence.SCRATCH / pool_fence.POOLS / "office" / "claude"
    assert seen == [([], staged)], "staged and bound before the desk's up"
    assert os.readlink(staged / ".credentials.json") == str(
        Path("~/.claude").expanduser().resolve() / ".credentials.json")
    assert [entry.name for entry in staged.iterdir()] == [".credentials.json"]
    bound = record(project)["ships"]["office"]
    assert bound["socket"] == str(ship_socket(office)) and list(bound["pools"]) == ["claude"]
    assert any("bound to the disposable scratch" in line for line in lines)
    assert ship._git(project / "office", "status", "--porcelain") == ""


def test_init_without_the_option_leaves_an_ordinary_office(office_project):
    project, calls = office_project
    setup.init_office(cli.build_parser().parse_args(["init"]))
    office = ship.load(project / "office")
    assert office.pools["claude"].config_dir == Path("~/.claude").expanduser()
    assert not (project / pool_fence.SCRATCH).exists() and pool_fence.refusals(office) == []
    assert calls == [office]


def test_setup_in_a_marked_project_stages_the_crew_without_a_second_flag(answers):
    project = Path(answers["workspace"])
    pool_fence.mark(project)  # as qd init --disposable leaves the project
    result, lines, operations = execute(answers, Watching())
    folder = Path(answers["folder"])
    current = ship.load(folder)
    homes = subscription_homes(current)
    assert homes and all(home.is_relative_to(project / pool_fence.SCRATCH / pool_fence.POOLS / "ships%2Fcrew")
                         for home in homes.values())
    assert all(os.readlink(home / "auth.json") == str(Path(answers["subscription_home"]["codex"]) / "auth.json")
               for home in homes.values())
    assert operations.calls[1] == ("fenced", (), tuple(homes.values())), "bound before readiness reads anything"
    assert ("fenced at up", ()) in operations.calls
    assert operations.calls.index(("fenced at up", ())) > operations.calls.index(("check", "codex"))
    bound = record(project)["ships"]["ships/crew"]
    assert bound["socket"] == str(ship_socket(current)) and set(bound["pools"]) == set(homes)
    assert any("Bound to the disposable scratch" in line for line in lines)
    assert ship._git(folder, "status", "--porcelain") == ""


def test_setup_disposable_answer_marks_a_new_project(answers):
    project = Path(answers["workspace"])
    answers["disposable"] = "yes"
    execute(answers, Watching())
    current = ship.load(Path(answers["folder"]))
    assert pool_fence.marked(project) and pool_fence.refusals(current) == []
    assert all(home.is_relative_to(project / pool_fence.SCRATCH) for home in subscription_homes(current).values())


def test_ordinary_setup_is_unchanged(answers):
    project = Path(answers["workspace"])
    execute(answers)
    current = ship.load(Path(answers["folder"]))
    assert set(subscription_homes(current).values()) == {Path(answers["subscription_home"]["codex"])}
    assert not (project / pool_fence.SCRATCH).exists() and pool_fence.refusals(current) == []


def test_a_project_holding_a_ship_cannot_be_marked_and_nothing_is_written(answers):
    project = Path(answers["workspace"])
    (project / "ships" / "old").mkdir()
    (project / "ships" / "old" / "ship.toml").write_text('[ship]\nname = "old"\n')
    answers["disposable"] = "yes"
    with pytest.raises(ship.ShipError, match="cannot become a throwaway"):
        execute(answers)
    assert not (project / pool_fence.SCRATCH).exists() and not Path(answers["folder"]).exists()
    assert pool_fence.refusals(ship.load(project / "ships" / "old")) == []


def test_the_disposable_answer_is_an_explicit_yes_or_no_never_an_edit(tmp_path):
    with pytest.raises(ship.ShipError, match="disposable: choose yes or no"):
        setup_answers.validate({"disposable": "maybe"})
    args = cli.build_parser().parse_args(["setup", "--disposable", "yes", "--edit", "disposable=no"])
    with pytest.raises(ship.ShipError, match="supply disposable separately"):
        setup_answers.read_answers(args)
    args = cli.build_parser().parse_args(["setup", "--disposable", "yes"])
    assert setup_answers.read_answers(args)["disposable"] == "yes"
    assert not setup_answers.names_office({"disposable": "yes"}) and not setup_answers.asks_for_crew(
        {"disposable": "yes"})
