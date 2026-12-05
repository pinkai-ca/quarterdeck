"""A shuttle proposed by its tender's desk: the design forum's tender-owned path, with the person's yes kept.

Every ship here is synthetic and reuses the design forum's fixture: a tender under a temporary project's ships/,
with a desk in a human session, a commissioning seat, subscription, local and key pools, and pins of invented
executables. No program starts: the crew's start is a recorded fake operation.
"""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import tomllib

import pytest

from quarterdeck import cli, post, raise_design, raise_ship, setup, ship, standing
from tests.unit.test_raise_design import (CLAUDE_BYTES, as_desk, as_person, project, replay, sha,  # noqa: F401
                                          stage_origin, tender_text)

TEMPLATE = standing.project_dir() / "ships" / "shuttle"
MAPPING = ("--pool", "anthropic=lanternfold-claude", "--pool", "openai=codex")
CREW_SEAT = '[seats.tinker]\nsession = "crew"\nrole = "worker"\nharness = "fake"\npool = "fake"\n'


def parse(*extra, commissioner="orrery@lanternfold", tended="lanternfold", ship_folder=None, mapping=MAPPING,
          workspace=None):
    head = ["--ship", str(ship_folder)] if ship_folder else []
    tail = ["--commissioner", commissioner] if commissioner else []
    tail += ["--tended-by", tended] if tended else []
    tail += ["--workspace", str(workspace)] if workspace else []
    return cli.build_parser().parse_args([*head, "raise", "shuttle", "errand", *mapping, *tail, *extra])


def draft_of(request, folder):
    return raise_ship.proposal(request, ship.load(folder))


def told(folder):
    return [m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether" and m.kind == "order"]


def test_the_desk_proposes_a_shuttle_bound_to_tender_commissioner_pools_and_pins_without_writes(project, monkeypatch):
    root, folder, calls = project
    as_desk(monkeypatch, folder)
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    request = parse("--model", "engineer=example-model", "--effort", "engineer=max", ship_folder=folder,
                    workspace=root)
    assert raise_design.routes_to_tender(request)
    draft = draft_of(request, folder)
    assert draft.kind == "shuttle" and draft.tender_owned
    assert draft.folder == root / "ships" / "errand" and draft.tended_by == "lanternfold"
    assert draft.commissioner == "orrery@lanternfold"
    assert draft.pins == (("claude", "claude-synthetic", sha(CLAUDE_BYTES)),), "only the programs these seats run"
    assert draft.programs == frozenset({"claude", "codex"})
    raised = ship._from_text(draft.files["ship.toml"], draft.folder)
    assert raised.tended_by == "lanternfold" and raised.operator == "person" and raised.workspace == root
    assert raised.seats["engineer"].model == "example-model" and raised.seats["engineer"].effort == "max"
    assert raised.seats["captain"].effort == "high", "a seat the raise does not name keeps the template's effort"
    assert {name: pin.sha256 for name, pin in raised.program_pins.items()} == {"claude": sha(CLAUDE_BYTES)}
    assert {name: pool.kind for name, pool in raised.pools.items()} == {"anthropic": "subscription",
                                                                        "openai": "subscription"}
    assert tomllib.loads(draft.files["ship.toml"])["ship"]["commissioner"] == "orrery@lanternfold"
    assert draft.files[".gitignore"] == "runtime/\n"
    for name in ("orders.md", "README.md", "mission-record.md", "roles/captain.md", "roles/engineering.md",
                 "roles/first-officer.md"):
        assert draft.files[name] == (TEMPLATE / name).read_text()
    summary = draft.summary
    assert summary.startswith("Raise shuttle ship errand at ")
    assert "Commissioner: orrery@lanternfold" in summary and "Tended by and proposed by: lanternfold" in summary
    assert f"Program pin: claude claude-synthetic sha256 {sha(CLAUDE_BYTES)}" in summary
    assert "Unpinned program: codex" in summary
    assert not (root / "ships" / "errand").exists() and not calls
    assert before == {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_without_a_commissioner_the_proposal_still_names_the_raising_desk(project, monkeypatch):
    root, folder, _ = project
    as_desk(monkeypatch, folder)
    request = parse(commissioner=None, ship_folder=folder)
    draft = draft_of(request, folder)
    assert draft.commissioner is None and "commissioner" not in tomllib.loads(draft.files["ship.toml"])["ship"]
    assert "Commissioner: none\n" in draft.summary
    assert 'raising_desk = "bellwether@lanternfold"' in draft.summary
    assert ship._from_text(draft.files["ship.toml"], draft.folder).workspace == root, "the project by default"
    command = raise_ship.run(request, interactive=False)[-1]
    assert "--commissioner" not in command and f"--approve {draft.digest}" in command


def assert_card_decisions(raised, *, accept, decline):
    brief = standing.brief(raised, raised.seat("captain")).text
    card = (raised.folder / "roles" / "captain.md").read_text()
    orders = (raised.folder / "orders.md").read_text()
    assert card.strip() in brief and orders.strip() in brief
    assert all(field in orders for field in ("`raising_desk`", "`commissioner`", "exact `seat@ship`"))
    command = card.split("```sh\n", 1)[1].split("```", 1)[0]
    for verdict, senders in (("accept", accept), ("decline", decline)):
        for sender in senders:
            env = {**os.environ, "QD_SHIP": str(raised.folder), "sender": sender}
            result = subprocess.check_output(["sh", "-c", command], env=env, text=True)
            assert result.strip() == verdict, sender


@pytest.mark.parametrize("route", ["office", "tender", "tender-with-commissioner"])
def test_approved_shuttle_card_uses_its_declared_mission_senders(project, monkeypatch, route):
    root, tender, calls = project
    if route == "office":
        owner = root / "office"
        owner.mkdir()
        text = (TEMPLATE.parent / "office" / "ship.toml").read_text()
        text = ship.edit(text, "pools.codex", "provider", "openai")
        (owner / "ship.toml").write_text(ship.edit(text, "pools.codex", "home", "codex-home"))
        desk, mapping, commissioner = "desk", ("--pool", "anthropic=claude", "--pool", "openai=codex"), None
    else:
        owner = tender
        desk, mapping = "bellwether", MAPPING
        commissioner = "orrery@lanternfold" if route == "tender-with-commissioner" else None
    as_desk(monkeypatch, owner, desk)
    request = parse(commissioner=commissioner, ship_folder=owner, mapping=mapping)
    draft = draft_of(request, owner)
    declaration = draft.files["ship.toml"]
    head = tomllib.loads(declaration)["ship"]
    raising_desk = f"{desk}@{owner.name}"
    assert head["raising_desk"] == raising_desk and head["tended_by"] == tender.name
    assert head.get("commissioner") == commissioner
    changed = ship.edit(declaration, "ship", "raising_desk", f"{desk}@other")
    assert replace(draft, files={**draft.files, "ship.toml": changed}).digest != draft.digest

    pending = raise_ship.run(request, interactive=False)
    assert not calls and f"--approve {draft.digest}" in pending[-1]
    as_person(monkeypatch)
    raise_ship.run(replay(pending[-1]), interactive=False)
    raised, = calls
    assert raised.file.read_text() == declaration
    accept = [raised.operator.lower(), raising_desk]
    decline = ["stranger@lanternfold", desk, f"{desk}@other", "desk@lanternfold", "orrery@other"]
    if commissioner:
        accept.append(commissioner)
    else:
        decline.append("orrery@lanternfold")
    assert_card_decisions(raised, accept=accept, decline=decline)


def test_manual_shuttle_without_a_raising_desk_uses_only_its_declared_sources(tmp_path):
    (tmp_path / "roles").mkdir()
    for name in ("roles/captain.md", "orders.md"):
        (tmp_path / name).write_text((TEMPLATE / name).read_text())
    text = (TEMPLATE / "ship.toml").read_text()
    text = ship.edit(text, "ship", "tended_by", "lanternfold")
    text = ship.edit(text, "ship", "commissioner", "orrery@lanternfold")
    (tmp_path / "ship.toml").write_text(text)
    raised = ship.load(tmp_path)
    assert_card_decisions(raised, accept=["operator", "orrery@lanternfold"],
                          decline=["desk@office", "desk@lanternfold", "bellwether@lanternfold", ""])


def test_the_digest_binds_commissioner_pins_effort_and_the_tenders_route(project, monkeypatch):
    root, folder, _ = project
    as_desk(monkeypatch, folder)
    first = draft_of(parse(ship_folder=folder), folder)
    assert first.digest == draft_of(parse(ship_folder=folder), folder).digest
    assert draft_of(parse(commissioner=None, ship_folder=folder), folder).digest != first.digest
    assert draft_of(parse("--effort", "captain=medium", ship_folder=folder), folder).digest != first.digest
    (folder / "ship.toml").write_text(tender_text().replace(sha(CLAUDE_BYTES), "0" * 64))
    assert draft_of(parse(ship_folder=folder), folder).digest != first.digest
    (folder / "ship.toml").write_text(tender_text())
    for changed in (dict(pins=()), dict(tended_by="other"), dict(tender_owned=False)):
        fields = {**first.__dict__, **changed}
        assert raise_ship.Proposal(**fields).digest != first.digest, changed
    office_route = raise_ship.Proposal("shuttle", "x", Path("/x"), {"a": "b"}, None)
    assert office_route.digest == raise_ship.Proposal("shuttle", "x", Path("/x"), {"a": "b"}, None,
                                                      "a@b", (("p", "f", "d"),)).digest, \
        "an office proposal's digest is unchanged: only the tender's route binds those fields"


def test_the_desk_proposes_the_person_answers_and_the_pins_are_staged_before_start(project, monkeypatch):
    root, folder, calls = project
    as_desk(monkeypatch, folder)
    request = parse("--model", "engineer=example-model", "--effort", "engineer=max", ship_folder=folder,
                    workspace=root)
    pending = raise_ship.run(request, interactive=False)
    draft = draft_of(request, folder)
    command = pending[-1]
    assert "pending the person's answer" in pending[1] and not calls
    words = shlex.split(command.split(": ", 1)[1])
    for part in (["--ship", str(folder)], ["raise", "shuttle", "errand"], ["--commissioner", "orrery@lanternfold"],
                 ["--pool", "anthropic=lanternfold-claude"], ["--pool", "openai=codex"],
                 ["--model", "engineer=example-model"], ["--effort", "engineer=max"], ["--workspace", str(root)],
                 ["--tended-by", "lanternfold"], ["--approve", draft.digest, "--accept", "yes"]):
        assert any(words[i:i + len(part)] == part for i in range(len(words))), part
    records = folder / "runtime" / "raise" / "errand"
    assert [p.name for p in records.iterdir()] == [f"{draft.digest}.request.json"]
    with pytest.raises(ship.ShipError, match="the desk cannot answer for the person"):
        raise_ship.run(replay(command), interactive=False)

    as_person(monkeypatch)
    lines = raise_ship.run(replay(command), interactive=False)
    raised = ship.load(root / "ships" / "errand")
    assert calls == [raised] and lines[-1] == "Fleet address: errand"
    assert "claude pin claude-synthetic staged and verified" in lines
    pin = raised.program_pins["claude"]
    assert pin.verified().read_bytes() == CLAUDE_BYTES and stat.S_IMODE(pin.path.stat().st_mode) == 0o500
    assert raised.tended_by == "lanternfold" and raised.seats["engineer"].effort == "max"
    assert set(ship._git(raised.folder, "ls-files").splitlines()) == set(draft.files)
    answer, = records.glob("*.answer-*.json")
    saved = json.loads(answer.read_text())
    assert saved["answer"] == "yes" and saved["digest"] == draft.digest and saved["by"] == "person"
    assert saved["terminal"] == "/dev/pts/synthetic"
    notice = told(folder)
    assert len(notice) == 1 and "Ship errand was raised" in notice[0].body

    again = raise_ship.run(replay(command), interactive=False)  # the exact printed yes, a second time
    assert "resuming without edits" in again[0] and len(calls) == 2
    assert list(records.glob("*.answer-*.json")) == [answer] and len(told(folder)) == 1


def test_a_pin_that_cannot_be_staged_starts_no_shuttle(project, monkeypatch):
    root, folder, calls = project
    as_desk(monkeypatch, folder)
    command = raise_ship.run(parse(ship_folder=folder), interactive=False)[-1]
    as_person(monkeypatch)
    origin = folder / "runtime" / "programs" / "claude-synthetic"
    origin.chmod(0o700)
    origin.unlink()
    with pytest.raises(ship.ShipError) as refused:
        raise_ship.run(replay(command), interactive=False)
    assert "claude pin" in str(refused.value) and "No crew started" in str(refused.value)
    assert calls == [] and not told(folder)
    stage_origin(folder)
    assert raise_ship.run(replay(command), interactive=False)[-1] == "Fleet address: errand" and len(calls) == 1


@pytest.mark.parametrize("case, expected", [
    ("crew-seat", "only bellwether, the desk of lanternfold, proposes a shuttle from a seat; tinker cannot"),
    ("not-the-desk", "only bellwether, the desk of lanternfold, proposes a shuttle from a seat; orrery cannot"),
    ("other-ships-desk", "--tended-by lanternfold must name the ship that proposes"),
    ("desk-without-ship", "only with --ship naming its own ship"),
    ("untended", "shuttle needs --tended-by NAME"),
    ("desk-outside-human", "lanternfold's desk bellwether is not in a human session"),
    ("key-pool", "pool paid (for anthropic) is a key pool paid by key; a shuttle takes subscriptions"),
    ("bad-commissioner", "must name a declared seat of lanternfold"),
    ("operator-word", "shuttle keeps the yes from the person's own terminal"),
    ("bad-effort", "--effort names a seat absent from the selected template"),
])
def test_refusals_write_nothing_and_start_nothing(project, monkeypatch, case, expected):
    root, folder, calls = project
    (folder / "ship.toml").write_text(tender_text(extra=CREW_SEAT, human=case != "desk-outside-human"))
    request, seat, origin = parse(ship_folder=folder), "bellwether", folder
    if case == "crew-seat":
        seat = "tinker"
    elif case == "not-the-desk":
        seat = "orrery"
    elif case == "other-ships-desk":
        other = root / "ships" / "other"
        other.mkdir()
        (other / "ship.toml").write_text(tender_text().replace('name = "lanternfold"', 'name = "other"'))
        request, origin = parse(ship_folder=other), other
    elif case == "desk-without-ship":
        request = parse()
    elif case == "untended":
        request = parse("--untended", tended=None, ship_folder=folder)
    elif case == "key-pool":
        request = parse(mapping=("--pool", "anthropic=paid", "--pool", "openai=codex"), ship_folder=folder)
    elif case == "bad-commissioner":
        request = parse(commissioner="nobody@lanternfold", ship_folder=folder)
    elif case == "operator-word":
        request = parse("--on-operator-word", ship_folder=folder)
    elif case == "bad-effort":
        request = parse("--effort", "nobody=high", ship_folder=folder)
    as_desk(monkeypatch, origin, seat)
    with pytest.raises(ship.ShipError) as refused:
        raise_ship.run(request, interactive=False)
    assert expected in str(refused.value)
    assert not (root / "ships" / "errand").exists() and not calls
    assert not list(root.glob("ships/*/runtime/raise/errand/*.answer-*.json"))


def test_a_person_names_the_tender_with_ship_and_answers_directly(project, monkeypatch):
    root, folder, calls = project
    as_person(monkeypatch)
    lines = raise_ship.run(parse("--accept", "no", ship_folder=folder), interactive=False)
    assert "declined" in lines[1] and not calls
    assert list((folder / "runtime" / "raise" / "errand").glob("*.answer-*.json"))
    assert not (root / "office").exists()


def test_the_office_keeps_its_own_shuttle_route(project, monkeypatch, tmp_path_factory):
    root, folder, _ = project
    elsewhere = tmp_path_factory.mktemp("officeproject")  # a tender's human desk is an office of its own here
    monkeypatch.setattr(setup.Operations, "project_folder", lambda _: elsewhere)
    setup.init_office(argparse.Namespace(ship=None), start=False)
    office = elsewhere / "office"
    request = cli.build_parser().parse_args(["raise", "shuttle", "errand", *MAPPING, "--untended"])
    as_person(monkeypatch)
    assert not raise_design.routes_to_tender(request), "a person's shell without --ship keeps the office's route"
    monkeypatch.setenv("QD_SHIP", str(office))
    monkeypatch.setenv("QD_SEAT", "desk")
    assert not raise_design.routes_to_tender(request), "the office's desk keeps the office's route"
    as_person(monkeypatch)
    request = cli.build_parser().parse_args(["--ship", str(office), "raise", "shuttle", "errand", "--untended"])
    assert not raise_design.routes_to_tender(request)
    assert not raise_design.owned("shuttle", ship.load(office)) and raise_design.owned("shuttle", ship.load(folder))
    for kind in ("default", "forum"):
        request = cli.build_parser().parse_args(["--ship", str(folder), "raise", kind, "errand", "--untended"])
        assert not raise_design.routes_to_tender(request), kind
