"""Ordinary setup composition checks with synthetic operations and temporary ships."""
import os
from pathlib import Path
import tomllib

import pytest

from quarterdeck import doctor, harness, setup, setup_proposal, ship
from quarterdeck.drill import Check


class ProposalOperations(setup.Operations):
    def discover(self, defaults):
        return {name: (Check(name, True, "synthetic PATH"), "sign-in unknown")
                for name in harness.NAMES if not harness.get(name).synthetic}

    def credential_present(self, home, filename):
        return False

    def local_models(self, url):
        return []

    def offered_models(self, url, provider):
        return []

    def subscription_home(self, program, defaults):
        return "/synthetic/sign-in"


def proposal(tmp_path, programs, **extra):
    (tmp_path / "ships").mkdir(exist_ok=True)
    answers = dict(name="aurora", workspace=str(tmp_path), folder=str(tmp_path / "ships" / "crew"),
                   programs=programs, use_defaults="yes", **extra)
    operations = ProposalOperations()
    operations.project_folder = lambda: tmp_path
    text, orders, defaults = setup.template()
    conversation = setup.Conversation(answers, interactive=False,
                                      read=lambda _: pytest.fail("scripted setup must not prompt"),
                                      write=lambda _: None)
    return setup_proposal.build(conversation, operations, text, orders, defaults,
                                operations.discover(defaults))


@pytest.mark.parametrize("program", ["claude", "codex", "grok", "opencode", "pi"])
def test_generated_thresholds_follow_selected_harness_not_template(tmp_path, program):
    endpoint = program in ("opencode", "pi")
    fields = (dict(payment={program: "endpoint"}, provider={program: "synthetic-operator"},
                   endpoint={program: "http://127.0.0.1:8181/v1"},
                   model={program: "synthetic-model"}, key_env={program: "none"}) if endpoint else {})
    proposed = proposal(tmp_path, program, **fields)
    current = proposed.ship
    assert set(current.seats) == {"desk", "captain", "engineering"}
    raw = tomllib.loads(proposed.text)
    for name, seat in current.seats.items():
        assert seat.harness == program
        if program in ("claude", "codex"):
            assert seat.fresh_after_compactions == 2
            assert raw["seats"][name]["fresh_after_compactions"] == 2
        else:
            assert seat.fresh_after_compactions is None
            assert "fresh_after_compactions" not in raw["seats"][name]


def test_mixed_crew_and_unused_program_worker_have_matching_defaults(tmp_path):
    mixed = proposal(tmp_path, "claude,codex,grok", desk="claude", captain="grok", engineer="codex")
    assert {name: seat.fresh_after_compactions for name, seat in mixed.ship.seats.items()} == {
        "desk": 2, "captain": None, "engineering": 2}
    included = proposal(tmp_path, "claude,codex", desk="codex", captain="codex", engineer="codex")
    assert included.ship.seat("worker-claude").role == "worker"
    assert all(seat.fresh_after_compactions == 2 for seat in included.ship.seats.values())


@pytest.mark.parametrize("program,model,effort", [
    ("claude", None, "high"),
    ("codex", None, "high"),
    ("pi", "qwen3.8-27b", "high"),
    ("pi", "unclassified-model", None),
    ("grok", "grok-4.7", "high"),
    ("grok", "unclassified-model", None),
    ("grok", None, None),
    ("antigravity", None, None),
    ("opencode", "unclassified-model", None),
])
def test_new_seat_suggests_effort_for_the_selected_program_and_model(tmp_path, program, model, effort):
    programs = ",".join(dict.fromkeys(("claude", "codex", program)))
    endpoint = (dict(payment={program: "endpoint"}, provider={program: "local"},
                     endpoint={program: "http://127.0.0.1:8181/v1"}, key_env={program: "none"})
                if program in ("pi", "opencode") else {})
    fields = {"model": model} if model is not None else {}
    result = proposal(tmp_path, programs, desk="claude", captain="codex", engineer=program,
                      seats={"engineering": fields}, **endpoint)
    seat = result.ship.seat("engineering")
    assert seat.effort == effort
    assert seat.effort_mode == ("named" if effort is not None else "program-default")
    assert result.ship.seat("desk").effort == "high"


def test_new_setup_does_not_offer_a_muse_effort():
    defaults = harness.get("muse").default_metadata()
    assert setup_proposal.new_effort("muse", None, defaults.effort) == defaults.effort


def test_new_pi_suggests_effort_after_the_endpoint_supplies_the_model(tmp_path, monkeypatch):
    monkeypatch.setattr(ProposalOperations, "offered_models", lambda *_: ["qwen3.8-27b"])
    result = proposal(tmp_path, "claude,codex,pi", desk="claude", captain="codex", engineer="pi",
                      provider={"pi": "local"}, endpoint={"pi": "http://127.0.0.1:8181/v1"},
                      key_env={"pi": "none"})
    seat = result.ship.seat("engineering")
    assert (seat.model, seat.effort_mode, seat.effort) == ("qwen3.8-27b", "named", "high")


@pytest.mark.parametrize("effort", [{}, {"effort": "medium"}])
def test_editing_the_model_reconsiders_only_a_suggested_effort(tmp_path, effort):
    (tmp_path / "ships").mkdir()
    operations = ProposalOperations()
    operations.project_folder = lambda: tmp_path
    text, orders, defaults = setup.template()
    available = operations.discover(defaults)
    answers = dict(name="aurora", workspace=str(tmp_path), use_defaults="yes", programs="claude,codex,grok",
                   desk="claude", captain="codex", engineer="grok",
                   seats={"engineering": {"model": "grok-4.7", **effort}})
    conversation = setup.Conversation(answers, interactive=False,
                                      read=lambda _: "seats.engineering.model=unclassified-model",
                                      write=lambda _: None)
    first = setup_proposal.build(conversation, operations, text, orders, defaults, available)
    assert first.ship.seat("engineering").effort == effort.get("effort", "high")
    conversation.interactive = True
    assert conversation.review(lambda: []) is None
    conversation.interactive = False
    changed = setup_proposal.build(conversation, operations, text, orders, defaults, available)
    assert changed.ship.seat("engineering").effort == effort.get("effort")


def test_explicit_efforts_win_and_the_inline_primary_agrees(tmp_path):
    result = proposal(tmp_path, "claude,codex", desk="claude", captain="codex", engineer="codex",
                      seats={"desk": {"effort_mode": "program-default"},
                             "captain": {"effort": "medium", "pools": [{"harness": "codex"}]}})
    desk = result.ship.seat("desk")
    captain = result.ship.seat("captain")
    assert (desk.effort_mode, desk.effort) == ("program-default", None)
    assert captain.effort == captain.for_pool("codex").effort == "medium"
    assert result.ship.seat("engineering").effort == "high"


def test_an_extra_worker_and_inline_fallback_get_the_new_suggestions(tmp_path):
    result = proposal(tmp_path, "claude,codex,grok", desk="claude", captain="claude", engineer="claude",
                      seats={"captain": {"pools": ["claude", {"harness": "grok", "model": "grok-4.7"}]}})
    assert result.ship.seat("worker-codex").effort == "high"
    assert result.ship.seat("captain").for_pool("grok").effort == "high"
    assert result.ship.seat("worker-grok").effort_mode == "program-default"


def test_default_template_keeps_geordi_and_handoff_line(tmp_path):
    text, orders, _ = setup.template()
    current = ship._from_text(text, tmp_path)
    assert current.seat("engineering").display == "Geordi"
    assert all(seat.fresh_after_compactions == 2 for seat in current.seats.values())
    previous = "- What must survive a fresh start goes in a post, never only in your context.\n"
    line = ("- A seat that starts fresh first posts a handoff of what it has in hand, "
            "addressed to itself, so that the fresh seat reads it among its open messages.\n")
    assert previous + line in orders
    assert orders.count(line) == 1


def test_summary_keeps_five_columns_without_new_seat_annotations(tmp_path):
    current = proposal(tmp_path, "codex").ship
    data = setup_proposal.summary(current, setup_proposal.display_control)
    assert all(row["fresh_after_compactions"] == 2 for row in data["seats"])
    assert all(list(row) == ["seat", "name", "harness", "model", "effort",
                             "fresh_after_compactions"] for row in data["seats"])
    assert data["seats"][2]["name"] == "Geordi"
    rendered = setup_proposal.render_summary(data)
    assert any("Geordi" in line for line in rendered)
    assert not any("fresh after compactions:" in line for line in rendered)
    other = setup_proposal.summary(proposal(tmp_path, "grok").ship, setup_proposal.display_control)
    assert all("fresh_after_compactions" not in row for row in other["seats"])


def test_readiness_reuses_each_program_version_once(tmp_path, monkeypatch):
    current = proposal(tmp_path, "claude,codex", desk="claude", captain="codex", engineer="codex").ship
    calls, received = [], []
    monkeypatch.setattr(doctor, "program_path", lambda: str(tmp_path))
    monkeypatch.setattr(doctor.shutil, "which", lambda program, **_: "/synthetic/" + program)

    def version(reader, runtime):
        calls.append((reader.name, runtime))
        return "synthetic-version-" + reader.name

    monkeypatch.setattr(doctor, "_version_in_runtime", version)
    monkeypatch.setattr(doctor, "pool_check", lambda pool: Check(pool.name, True, "synthetic pool"))

    def readiness(chosen, *, versions):
        received.append((set(chosen.seats), versions))
        return [Check("selection", True, "synthetic readiness")]

    monkeypatch.setattr(doctor, "seat_readiness", readiness)
    rows = setup.Operations().readiness(current, ["claude", "codex"])
    assert calls == [("claude", current.runtime), ("codex", current.runtime)]
    assert received == [(set(current.seats), {"claude": "synthetic-version-claude",
                                             "codex": "synthetic-version-codex"})]
    assert all(row.passed for row in rows)
    assert rows[-1].detail == "synthetic readiness"


def test_program_check_retains_row_only_interface(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "program_path", lambda: str(tmp_path))
    row = doctor.program_check("codex", tmp_path)
    assert isinstance(row, Check)
    assert not row.passed
    assert "PATH" in row.detail


def existing_ship(tmp_path, monkeypatch, program, threshold):
    for key, value in {"GIT_AUTHOR_NAME": "Setup Example", "GIT_AUTHOR_EMAIL": "setup@example.invalid",
                       "GIT_COMMITTER_NAME": "Setup Example", "GIT_COMMITTER_EMAIL": "setup@example.invalid",
                       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.delenv("GIT_WORK_TREE", raising=False)
    original = proposal(tmp_path, program)
    text = "\n".join(line for line in original.text.splitlines()
                     if not line.startswith("fresh_after_compactions =")) + "\n"
    if threshold is not None:
        for role in ("desk", "captain", "engineering"):
            text = ship.edit(text, "seats." + role, "fresh_after_compactions", threshold)
    return ship.create(original.ship.folder, text, original.orders)


@pytest.mark.parametrize("threshold", [None, 0, 7])
@pytest.mark.parametrize("mode", ["keep", "update"])
def test_retained_harness_preserves_explicit_threshold_or_absence(tmp_path, monkeypatch, threshold, mode):
    before = existing_ship(tmp_path, monkeypatch, "codex", threshold)
    text = before.file.read_text()
    result = proposal(tmp_path, "codex", existing=mode)
    assert all(seat.fresh_after_compactions == threshold for seat in result.ship.seats.values())
    assert text == result.existing.file.read_text()
    assert not any(key == "fresh_after_compactions" for _, key, _ in result.edits)
    raw = tomllib.loads(result.text)
    assert all(("fresh_after_compactions" in fields) == (threshold is not None)
               for fields in raw["seats"].values())


def test_switch_away_discloses_retained_key_with_no_effect(tmp_path, monkeypatch):
    existing_ship(tmp_path, monkeypatch, "codex", 7)
    result = proposal(tmp_path, "grok", existing="update", desk="grok", captain="grok", engineer="grok",
                      seats={role: {"model": "synthetic-grok", "effort": "medium"}
                             for role in ("desk", "captain", "engineering")})
    assert all(seat.harness == "grok" and seat.fresh_after_compactions == 7
               for seat in result.ship.seats.values())
    assert not any(key == "fresh_after_compactions" for _, key, _ in result.edits)
    data = setup_proposal.summary(result.ship, setup_proposal.display_control, existing=result.existing)
    note = "fresh after compactions: no effect, grok does not count them (retained value: 7)"
    assert all(row["fresh_start_note"] == note for row in data["seats"])
    rendered = setup_proposal.render_summary(data)
    assert all(any(row["name"] in line and note in line for line in rendered) for row in data["seats"])


def test_switch_to_counting_harness_adds_default_with_harness_edit(tmp_path, monkeypatch):
    existing_ship(tmp_path, monkeypatch, "grok", None)
    result = proposal(tmp_path, "codex", existing="update", desk="codex", captain="codex", engineer="codex")
    assert all(seat.harness == "codex" and seat.fresh_after_compactions == 2
               for seat in result.ship.seats.values())
    data = setup_proposal.summary(result.ship, setup_proposal.display_control, existing=result.existing)
    assert all(row["fresh_start_note"] == "fresh after compactions: 2 (default added for codex)"
               for row in data["seats"])

    class RecordUpdates(ProposalOperations):
        def __init__(self):
            self.calls = []

        def change_seat(self, current, name, changes):
            self.calls.append((name, list(changes)))
            from quarterdeck.cli import parse_value
            edits = [("seats." + name, key, parse_value(value))
                     for change in changes for key, _, value in [change.partition("=")]]
            return ship.set_values(current, edits)

    operations = RecordUpdates()
    conversation = setup.Conversation({}, interactive=False, write=lambda _: None)
    current, pending = setup.update(result.existing, result.edits, operations, conversation)
    assert {name for name, _ in operations.calls} == set(current.seats)
    assert len(operations.calls) == 3
    assert all("harness=codex" in changes and "fresh_after_compactions=2" in changes
               for _, changes in operations.calls)
    assert all(seat.fresh_after_compactions == 2 for seat in current.seats.values())
    assert len(pending) == 3


def test_project_display_abbreviates_home_without_changing_json(tmp_path, monkeypatch):
    current = proposal(tmp_path, "codex").ship
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path.parent)
    data = setup_proposal.summary(current, setup_proposal.display_control)
    assert data["project_path"] == str(tmp_path)
    assert "Project path:   ~/" + tmp_path.name in setup_proposal.render_summary(data)


def test_summary_matches_approved_example_line_for_line(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    data = {
        "operator_name": "Operator", "office_name": "Office", "ship_name": "Endeavour",
        "project_path": str(tmp_path / "code/my-app"),
        "seats": [
            dict(seat="Desk", name="Clerk", harness="Claude Code", model="claude-opus-5-5", effort="max"),
            dict(seat="Captain", name="Picard", harness="Codex", model="gpt-6-astra", effort="xhigh"),
            dict(seat="Engineer", name="Geordi", harness="pi", model="qwen3.8-27b", effort="medium"),
        ],
        "runs_on": {
            "Claude Code": f"a subscription you are signed in to ({tmp_path / '.claude'})",
            "Codex": f"a subscription you are signed in to ({tmp_path / '.codex'})",
            "pi": "a local model at http://127.0.0.1:8000/v1",
        },
    }
    expected = """Operator name:  Operator
Office name:    Office

Ship name:      Endeavour
Project path:   ~/code/my-app

Seat       Name     Harness       Model             Effort
Desk       Clerk    Claude Code   claude-opus-5-5   max
Captain    Picard   Codex         gpt-6-astra       xhigh
Engineer   Geordi   pi            qwen3.8-27b       medium

Runs on
  Claude Code   a subscription you are signed in to (~/.claude)
  Codex         a subscription you are signed in to (~/.codex)
  pi            a local model at http://127.0.0.1:8000/v1""".splitlines()
    assert setup_proposal.render_summary(data) == expected
    # Rendering leaves the machine-readable paths intact.
    assert data["project_path"] == str(tmp_path / "code/my-app")
    assert str(tmp_path / ".claude") in data["runs_on"]["Claude Code"]


def test_check_and_desk_access_use_the_target_ships_server(tmp_path, monkeypatch):
    import shlex
    from quarterdeck import check, cli
    from quarterdeck.tmux import Tmux

    current = proposal(tmp_path, "codex").ship
    server, observations = object(), []
    rows = [Check("proof", True, "synthetic check")]

    def for_ship(cls, target):
        observations.append(target)
        return server

    def prove(target, program, tmux):
        observations.append((target, program, tmux))
        return rows

    monkeypatch.setattr(Tmux, "for_ship", classmethod(for_ship))
    monkeypatch.setattr(check, "check", prove)
    operations = setup.Operations()
    assert operations.check(current, "codex") is rows
    assert observations == [current, (current, "codex", server)]
    # An explicit target also reaches the desk when another ship is the default.
    words = shlex.split(operations.access(current))
    assert words[0] == "qd"
    args = cli.build_parser().parse_args(words[1:])
    assert args.run is cli.cmd_attach
    assert args.ship == str(current.folder)
    assert args.session == current.seat("desk").session
