"""The design forum's raise: its tender's desk proposes, the person answers, the tender's pins start nothing unverified.

Every ship here is synthetic: a tender under a temporary project's ships/, with a desk in a human session, a
commissioning seat, subscription, local and key pools, and pins of invented executables. No program starts: the
crew's start is a recorded fake operation, and the yes's terminal gate is proven on real terminals elsewhere.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import tomllib

import pytest

from quarterdeck import cli, post, raise_design, raise_ship, setup, ship, standing

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "ships" / "design-forum"
CLAUDE_BYTES = b"#!/bin/sh\necho synthetic claude 0.0.1\n"
GROK_BYTES = b"#!/bin/sh\necho synthetic grok 0.0.1\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tender_text(*, desks=("bellwether",), human=True, extra=""):
    seats = "".join(f'[seats.{name}]\nsession = "office"\nrole = "desk"\nharness = "fake"\npool = "fake"\n'
                    for name in desks)
    return f'''[ship]
name = "lanternfold"
operator = "person"

[pools.fake]
provider = "fake"
[pools.lanternfold-claude]
provider = "anthropic"
config_dir = "~/.claude"
[pools.codex]
provider = "openai"
home = "~/.codex"
[pools.grok]
provider = "xai"
config_dir = "~/.grok"
[pools.lanternfold-local]
provider = "local"
endpoint = "http://127.0.0.1:18080/v1"
[pools.paid]
provider = "anthropic"
api_key = "keys:anthropic"

[programs.claude]
path = "runtime/programs/claude-synthetic"
sha256 = "{sha(CLAUDE_BYTES)}"
[programs.grok]
path = "runtime/programs/grok-synthetic"
sha256 = "{sha(GROK_BYTES)}"

[sessions.office]
title = "Synthetic office"
human = {str(human).lower()}
[sessions.crew]
title = "Synthetic crew"

{seats}
[seats.orrery]
session = "office"
role = "curator"
harness = "fake"
pool = "fake"
{extra}'''


def stage_origin(folder: Path) -> None:
    programs = folder / "runtime" / "programs"
    programs.mkdir(parents=True, exist_ok=True)
    programs.chmod(0o700)
    for name, data in (("claude-synthetic", CLAUDE_BYTES), ("grok-synthetic", GROK_BYTES)):
        path = programs / name
        if path.exists():
            path.chmod(0o700)
        path.write_bytes(data)
        path.chmod(0o500)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(setup.Operations, "project_folder", lambda _: tmp_path)
    for key in ("QD_SHIP", "QD_SEAT", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {
        "GIT_AUTHOR_NAME": "Raise Example", "GIT_AUTHOR_EMAIL": "raise@example.invalid",
        "GIT_COMMITTER_NAME": "Raise Example", "GIT_COMMITTER_EMAIL": "raise@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(key, value)
    folder = tmp_path / "ships" / "lanternfold"
    folder.mkdir(parents=True)
    (folder / "ship.toml").write_text(tender_text())
    stage_origin(folder)
    calls = []
    monkeypatch.setattr(setup.Operations, "up",
                        lambda _, current, **start: calls.append(current) or ["synthetic crew up"])
    monkeypatch.setattr(raise_ship, "approving_terminal", lambda project: "/dev/pts/synthetic")
    return tmp_path, folder, calls


MAPPING = ("--pool", "claude=lanternfold-claude")


def parse(*extra, commissioner="orrery@lanternfold", tended="lanternfold", ship_folder=None, mapping=MAPPING):
    head = ["--ship", str(ship_folder)] if ship_folder else []
    tail = ["--commissioner", commissioner] if commissioner else []
    tail += ["--tended-by", tended] if tended else []
    return cli.build_parser().parse_args([*head, "raise", "design-forum", "quillmere", *mapping, *tail, *extra])


def as_desk(monkeypatch, folder, seat="bellwether"):
    monkeypatch.setenv("QD_SHIP", str(folder))
    monkeypatch.setenv("QD_SEAT", seat)


def as_person(monkeypatch):
    monkeypatch.delenv("QD_SHIP", raising=False)
    monkeypatch.delenv("QD_SEAT", raising=False)


def draft_of(request, folder):
    tender = ship.load(folder)
    return raise_ship.proposal(request, tender)


def test_template_is_packaged_registered_and_generic():
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["data-files"]
    files = {str(path.relative_to(ROOT)) for path in TEMPLATE.rglob("*") if path.is_file()}
    assert files == {name for names in declared.values() for name in names if name.startswith("ships/design-forum/")}
    assert files >= {"ships/design-forum/ship.toml", "ships/design-forum/orders.md", "ships/design-forum/README.md",
                     "ships/design-forum/roles/lead.md", "ships/design-forum/roles/reviewer.md",
                     "ships/design-forum/work/README.md"}
    assert "design-forum" in ship.TEMPLATES and raise_ship.DESIGN == "design-forum"
    assert raise_ship.KINDS == ("default", "forum", "shuttle"), "the existing kinds are unchanged"
    assert standing.project_dir() / "ships" / "design-forum" == TEMPLATE
    text = "\n".join(path.read_text() for path in TEMPLATE.rglob("*") if path.is_file()).lower()
    for rule in ("material to judge", "commissioner", "commit", "stills/phone", "stills/desktop", "brief.md",
                 "server or deployment", "sign-in", "dissent", "no judgment", "file and line"):
        assert rule in text, rule
    template = ship._from_text((TEMPLATE / "ship.toml").read_text(), Path("/nonexistent/ships/quillmere"))
    assert {spec.harness for spec in template.seats.values()} == {"claude", "codex", "grok"}
    assert template.groups["reviewers"].members == ("reviewer-claude", "reviewer-codex", "reviewer-grok")


# A literal absolute path in text: a slash that starts a word, not one inside a relative path or after a variable.
ABSOLUTE = re.compile(r"(?<![\w$}.~/<>-])/(?=[A-Za-z_.])[^\s\"'`)\]]*")
# The only ones the template may hold: the documented placeholder for a project folder, and the declaration's
# file name that the lead card appends to $QD_SHIP to read its commissioner.
PLACEHOLDER_PATHS = {"/path/to/project/ships/TENDER", "/ship.toml"}


def identities(tender: ship.Ship, forum: str, commissioner: str) -> set[str]:
    """The fixture's own names, which no public text may hold: the ships, every seat of the tender, the commissioner."""
    return {tender.folder.name, tender.name, forum, commissioner, *tender.seats}


def leaks(text: str, names: set[str]) -> set[str]:
    return {name for name in names if name.lower() in text.lower()}


def test_no_fixture_name_or_literal_path_in_the_template_or_outside_the_proposals_bound_fields(project, monkeypatch):
    root, folder, _ = project
    as_desk(monkeypatch, folder)
    tender = ship.load(folder)
    request = parse()
    draft = draft_of(request, folder)
    names = identities(tender, request.name, request.commissioner)
    assert names >= {"lanternfold", "quillmere", "bellwether", "orrery"}, "the fixture's names are its own inventions"
    for path in TEMPLATE.rglob("*"):
        if path.is_file():
            text = path.read_text()
            assert not leaks(text, names), path
            assert set(ABSOLUTE.findall(text)) <= PLACEHOLDER_PATHS, path

    # The declaration names them only in the fields the raise validates and binds; each is checked, then exempted.
    declared = tomllib.loads(draft.files["ship.toml"])
    assert declared["ship"]["name"] == request.name and declared["ship"]["tended_by"] == tender.folder.name
    assert declared["ship"]["commissioner"] == draft.commissioner == request.commissioner
    bound = {("ship", "name"), ("ship", "tended_by"), ("ship", "commissioner")}
    for program, filename, digest in draft.pins:
        assert declared["programs"][program] == {"path": f"runtime/programs/{filename}", "sha256": digest}
        bound |= {(f"programs.{program}", "path"), (f"programs.{program}", "sha256")}
    chosen = {"claude": "lanternfold-claude", "codex": "codex", "grok": "grok"}
    for alias, pool in declared["pools"].items():
        for key in ("config_dir", "home"):
            if key in pool:  # the tender's own credential reference, as it resolves
                assert Path(pool[key]) == tender.pools[chosen[alias]].config_dir, (alias, key)
                bound.add((f"pools.{alias}", key))
    table, rest = None, []
    for line in draft.files["ship.toml"].splitlines():
        if line.startswith("["):
            table = line.strip("[]")
        key = line.split("=", 1)[0].strip() if "=" in line and not line.startswith("#") else None
        if (table, key) not in bound:
            rest.append(line)
    assert len(rest) == len(draft.files["ship.toml"].splitlines()) - len(bound), "each bound field is one line"
    rest = "\n".join(rest)
    assert not leaks(rest, names) and not ABSOLUTE.findall(rest)
    for name, text in draft.files.items():
        if name != "ship.toml":
            assert not leaks(text, names), name
            assert set(ABSOLUTE.findall(text)) <= PLACEHOLDER_PATHS, name

def test_desk_proposal_binds_tender_commissioner_files_and_pins_without_writes(project, monkeypatch):
    root, folder, calls = project
    as_desk(monkeypatch, folder)
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    draft = draft_of(parse(), folder)
    assert draft.folder == root / "ships" / "quillmere" and draft.tended_by == "lanternfold"
    assert draft.commissioner == "orrery@lanternfold"
    assert draft.pins == (("claude", "claude-synthetic", sha(CLAUDE_BYTES)), ("grok", "grok-synthetic", sha(GROK_BYTES)))
    raised = ship._from_text(draft.files["ship.toml"], draft.folder)
    assert raised.tended_by == "lanternfold" and raised.operator == "person"
    assert 'workspace = "work"' in draft.files["ship.toml"], "the packet workspace is the template's own"
    assert {name: pin.sha256 for name, pin in raised.program_pins.items()} == {
        "claude": sha(CLAUDE_BYTES), "grok": sha(GROK_BYTES)}
    assert "codex" not in raised.program_pins, "an unpinned program stays unpinned; nothing is taken from PATH"
    assert {name: pool.kind for name, pool in raised.pools.items()} == {
        "claude": "subscription", "codex": "subscription", "grok": "subscription"}
    assert raised.pools["claude"].config_dir == Path("~/.claude").expanduser()
    assert 'commissioner = "orrery@lanternfold"' in draft.files["ship.toml"]
    assert draft.files[".gitignore"] == "runtime/\nwork/packets/\n"
    for name in ("orders.md", "README.md", "roles/lead.md", "roles/reviewer.md", "work/README.md"):
        assert draft.files[name] == (TEMPLATE / name).read_text()
    summary = draft.summary
    assert "Commissioner: orrery@lanternfold" in summary and "Tended by and proposed by: lanternfold" in summary
    assert f"Program pin: claude claude-synthetic sha256 {sha(CLAUDE_BYTES)}" in summary
    assert "Unpinned program: codex" in summary
    assert not (root / "ships" / "quillmere").exists() and not calls
    assert before == {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_the_digest_binds_commissioner_tender_and_each_pin(project, monkeypatch):
    root, folder, _ = project
    as_desk(monkeypatch, folder)
    first = draft_of(parse(), folder)
    assert first.digest == draft_of(parse(), folder).digest
    (folder / "ship.toml").write_text(tender_text().replace(
        '[seats.orrery]', '[seats.marigold]\nsession = "office"\nrole = "curator"\nharness = "fake"\npool = "fake"\n\n[seats.orrery]'))
    assert draft_of(parse(commissioner="marigold@lanternfold"), folder).digest != first.digest
    (folder / "ship.toml").write_text(tender_text().replace(sha(GROK_BYTES), "0" * 64))
    changed = draft_of(parse(), folder)
    assert changed.digest != first.digest and changed.pins[1] == ("grok", "grok-synthetic", "0" * 64)
    swapped = raise_ship.Proposal(first.kind, first.name, first.folder, first.files, first.tended_by,
                                  first.commissioner, first.pins[:1], first.programs)
    assert swapped.digest != first.digest, "the pin list itself is bound, not only its lines in ship.toml"
    other = raise_ship.Proposal("forum", "x", Path("/x"), {"a": "b"}, None)
    assert other.digest == hashlib.sha256(json.dumps(["forum", "x", "/x", {"a": "b"}], sort_keys=True).encode()).hexdigest()


@pytest.mark.parametrize("case, expected", [
    ("not-the-desk", "only bellwether, the desk of lanternfold, proposes a design-forum from a seat; orrery cannot"),
    ("no-desk", "lanternfold declares 0 desks"),
    ("two-desks", "lanternfold declares 2 desks"),
    ("desk-outside-human", "lanternfold's desk bellwether is not in a human session"),
    ("no-origin", "only as the desk of its tender"),
    ("other-ship", "only for its own ship"),
    ("desk-without-ship", "only with --ship naming its own ship"),
    ("untended", "needs --tended-by NAME"),
    ("workspace", "--workspace is refused"),
    ("tender-mismatch", "must name the ship that proposes"),
])
def test_proposal_owner_refusals_are_named(project, monkeypatch, case, expected):
    root, folder, calls = project
    request = parse(ship_folder=folder)
    seat = "bellwether"
    if case == "not-the-desk":
        seat = "orrery"
    elif case == "no-desk":
        (folder / "ship.toml").write_text(tender_text(desks=()))
    elif case == "two-desks":
        (folder / "ship.toml").write_text(tender_text(desks=("bellwether", "bellwether-two")))
    elif case == "desk-outside-human":
        (folder / "ship.toml").write_text(tender_text(human=False))
    elif case == "other-ship":
        other = root / "ships" / "other"
        other.mkdir()
        (other / "ship.toml").write_text(tender_text().replace('name = "lanternfold"', 'name = "other"'))
        request = parse(ship_folder=other)
    elif case == "desk-without-ship":
        request = parse()
    elif case == "untended":
        request = parse("--untended", tended=None, ship_folder=folder)
    elif case == "workspace":
        request = parse("--workspace", str(root), ship_folder=folder)
    elif case == "tender-mismatch":
        request = parse(tended="other", ship_folder=folder)
    if case == "no-origin":
        monkeypatch.setenv("QD_SEAT", "bellwether")
        monkeypatch.delenv("QD_SHIP", raising=False)
    else:
        as_desk(monkeypatch, folder, seat)
    with pytest.raises(ship.ShipError) as refused:
        raise_ship.run(request, interactive=False)
    assert expected in str(refused.value)
    assert not (folder / "runtime" / "raise").exists() and not (root / "ships" / "quillmere").exists() and not calls


@pytest.mark.parametrize("mapping, commissioner, expected", [
    (("--pool", "claude=paid"), "orrery@lanternfold", "pool paid (for claude) is a key pool paid by key"),
    (("--pool", "claude=lanternfold-local", "--model", "lead=served", "--model", "reviewer-claude=served"), "orrery@lanternfold",
     "requires its native Anthropic subscription"),
    (MAPPING, "nobody@lanternfold", "must name a declared seat of lanternfold"),
    (MAPPING, "orrery@elsewhere", "must name a declared seat of lanternfold"),
    (MAPPING, "orrery", "must name a declared seat of lanternfold"),
    (MAPPING, None, "needs --commissioner"),
])
def test_pool_and_commissioner_refusals(project, monkeypatch, mapping, commissioner, expected):
    root, folder, calls = project
    as_desk(monkeypatch, folder)
    with pytest.raises(ship.ShipError) as refused:
        raise_ship.run(parse(mapping=mapping, commissioner=commissioner, ship_folder=folder), interactive=False)
    assert expected in str(refused.value)
    assert not (root / "ships" / "quillmere").exists() and not calls


def test_the_commissioner_names_the_tenders_fleet_address_not_its_display_name(project, monkeypatch):
    root, folder, _ = project
    (folder / "ship.toml").write_text(tender_text().replace('name = "lanternfold"', 'name = "Display Name"'))
    as_desk(monkeypatch, folder)
    assert draft_of(parse(), folder).commissioner == "orrery@lanternfold"
    with pytest.raises(ship.ShipError, match="must name a declared seat of lanternfold as SEAT@lanternfold"):
        draft_of(parse(commissioner="orrery@Display Name"), folder)


def test_a_local_endpoint_pool_is_eligible_and_a_remote_keyed_one_is_not(project):
    root, folder, _ = project
    tender = ship.load(folder)
    raise_design.eligible_pools(tender, {"reviewer": "lanternfold-local", "claude": "lanternfold-claude"})
    with pytest.raises(ship.ShipError, match="subscriptions and local endpoints only"):
        raise_design.eligible_pools(tender, {"claude": "paid"})


def test_commissioner_is_refused_on_every_other_kind(project, monkeypatch):
    root, folder, _ = project
    request = cli.build_parser().parse_args(["raise", "default", "crew", "--untended", "--commissioner", "a@b"])
    with pytest.raises(ship.ShipError, match="--commissioner is for design-forum and a shuttle its tender.s desk proposes alone"):
        raise_ship.proposal(request, ship.load(folder))


def replay(printed: str, program: str = "qd") -> argparse.Namespace:
    words = shlex.split(printed.split(": ", 1)[1])
    assert words[0] == program
    return cli.build_parser().parse_args(words[1:])


def install_qd(folder: Path) -> Path:
    """A synthetic installed copy laid out as an install leaves it: runtime/bin/qd linking to the venv's entry."""
    venv = folder / "runtime" / "venv" / "bin"
    venv.mkdir(parents=True)
    entry = venv / "qd"
    entry.write_text("#!/bin/sh\nexit 0\n")
    entry.chmod(0o755)
    link = folder / "runtime" / "bin" / "qd"
    link.parent.mkdir(parents=True)
    link.symlink_to(entry)
    return link


def test_the_printed_answer_names_the_tenders_installed_qd_and_resumes_twice(project, monkeypatch):
    root, folder, calls = project
    installed = install_qd(folder)
    as_desk(monkeypatch, folder)
    command = raise_ship.run(parse(ship_folder=folder), interactive=False)[-1]
    words = shlex.split(command.split(": ", 1)[1])
    assert words[0] == str(installed) and Path(words[0]).is_absolute()
    assert words[1:4] == ["--ship", str(folder), "raise"] and words[4:6] == ["design-forum", "quillmere"]
    digest = draft_of(parse(), folder).digest
    assert words[-4:] == ["--approve", digest, "--accept", "yes"]
    as_person(monkeypatch)
    first = raise_ship.run(replay(command, str(installed)), interactive=False)
    second = raise_ship.run(replay(command, str(installed)), interactive=False)
    assert first[-1] == second[-1] == "Fleet address: quillmere" and len(calls) == 2
    assert "resuming without edits" in second[0]
    assert len(list((folder / "runtime" / "raise" / "quillmere").glob("*.answer-*.json"))) == 1
    assert len([m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether"]) == 1


@pytest.mark.parametrize("state", ["absent", "not-executable", "dangling"])
def test_without_an_installed_qd_the_printed_answer_names_qd(project, monkeypatch, state):
    root, folder, _ = project
    if state != "absent":
        link = install_qd(folder)
        if state == "not-executable":
            link.resolve().chmod(0o644)
        else:
            link.resolve().unlink()
    as_desk(monkeypatch, folder)
    command = raise_ship.run(parse(ship_folder=folder), interactive=False)[-1]
    assert shlex.split(command.split(": ", 1)[1])[0] == "qd"


def test_other_kinds_still_print_qd_beside_an_installed_copy(project):
    root, folder, _ = project
    install_qd(folder)
    request = cli.build_parser().parse_args(["raise", "default", "crew", "--untended"])
    draft = raise_ship.Proposal("default", "crew", root / "ships" / "crew", {"ship.toml": ""}, None)
    assert raise_ship.approval_command(request, ship.load(folder), draft).startswith("qd --ship ")


def test_desk_proposes_person_answers_printed_command_and_pins_are_staged_before_start(project, monkeypatch):
    root, folder, calls = project
    as_desk(monkeypatch, folder)
    pending = raise_ship.run(parse(ship_folder=folder), interactive=False)
    draft = draft_of(parse(), folder)
    command = pending[-1]
    assert "pending the person's answer" in pending[1] and not calls
    for part in ("--ship " + str(folder), "raise design-forum quillmere", "--commissioner orrery@lanternfold",
                 "--pool claude=lanternfold-claude", "--tended-by lanternfold", f"--approve {draft.digest}", "--accept yes"):
        assert part in command, part
    records = folder / "runtime" / "raise" / "quillmere"
    assert [p.name for p in records.iterdir()] == [f"{draft.digest}.request.json"]
    with pytest.raises(ship.ShipError, match="the desk cannot answer for the person"):
        raise_ship.run(replay(command), interactive=False)

    as_person(monkeypatch)
    lines = raise_ship.run(replay(command), interactive=False)
    raised = ship.load(root / "ships" / "quillmere")
    assert calls == [raised] and lines[-1] == "Fleet address: quillmere"
    assert "claude pin claude-synthetic staged and verified" in lines
    assert "grok pin grok-synthetic staged and verified" in lines
    for program, data in (("claude", CLAUDE_BYTES), ("grok", GROK_BYTES)):
        pin = raised.program_pins[program]
        assert pin.verified().read_bytes() == data and stat.S_IMODE(pin.path.stat().st_mode) == 0o500
    assert set(ship._git(raised.folder, "ls-files").splitlines()) == set(draft.files)
    assert ship._git(raised.folder, "status", "--porcelain") == ""
    answer, = records.glob("*.answer-*.json")
    saved = json.loads(answer.read_text())
    assert saved["answer"] == "yes" and saved["digest"] == draft.digest and saved["by"] == "person"
    notice = [m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether" and m.kind == "order"]
    assert len(notice) == 1 and "Ship quillmere was raised" in notice[0].body

    again = raise_ship.run(replay(command), interactive=False)  # the exact printed yes, a second time
    assert "resuming without edits" in again[0] and len(calls) == 2
    assert list(records.glob("*.answer-*.json")) == [answer] and answer.read_text() == json.dumps(saved, sort_keys=True, indent=2) + "\n"
    assert len([m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether"]) == 1
    assert f"the desk is told on {notice[0].id}" in "\n".join(again), "the first notice is reused"

    as_desk(monkeypatch, folder)
    again = raise_ship.run(parse(ship_folder=folder), interactive=False)
    assert "resuming without edits" in again[0] and len(calls) == 3
    assert list(records.glob("*.answer-*.json")) == [answer]
    assert len([m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether"]) == 1


@pytest.mark.parametrize("fault", ["missing", "changed"])
def test_a_pin_that_cannot_be_staged_starts_nothing_and_the_same_yes_resumes(project, monkeypatch, fault):
    root, folder, calls = project
    as_desk(monkeypatch, folder)
    command = raise_ship.run(parse(ship_folder=folder), interactive=False)[-1]
    as_person(monkeypatch)
    origin = folder / "runtime" / "programs" / "grok-synthetic"
    origin.chmod(0o700)
    if fault == "missing":
        origin.unlink()
    else:
        origin.write_bytes(b"#!/bin/sh\necho another program\n")
        origin.chmod(0o500)
    with pytest.raises(ship.ShipError) as refused:
        raise_ship.run(replay(command), interactive=False)
    assert "grok pin" in str(refused.value) and "No crew started" in str(refused.value)
    assert calls == []
    assert not [m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether"], "the desk is told only at a start"
    staged = root / "ships" / "quillmere" / "runtime" / "programs"
    assert not (staged / "grok-synthetic").exists()
    answers = list((folder / "runtime" / "raise" / "quillmere").glob("*.answer-*.json"))
    assert len(answers) == 1

    stage_origin(folder)
    lines = raise_ship.run(replay(command), interactive=False)  # the same printed yes, its consent reused
    assert "resuming without edits" in lines[0] and len(calls) == 1
    assert list((folder / "runtime" / "raise" / "quillmere").glob("*.answer-*.json")) == answers
    told = [m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether"]
    assert len(told) == 1 and answers[0].name in told[0].body
    raise_ship.run(replay(command), interactive=False)
    assert len(calls) == 2 and list((folder / "runtime" / "raise" / "quillmere").glob("*.answer-*.json")) == answers
    assert len([m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether"]) == 1
    assert ship.load(root / "ships" / "quillmere").program_pins["grok"].verified().read_bytes() == GROK_BYTES


def test_a_staged_copy_that_differs_is_refused_and_never_replaced(project, monkeypatch):
    root, folder, calls = project
    as_person(monkeypatch)
    raise_ship.run(parse("--accept", "yes", ship_folder=folder), interactive=False)
    staged = root / "ships" / "quillmere" / "runtime" / "programs" / "claude-synthetic"
    staged.chmod(0o700)
    staged.write_bytes(b"#!/bin/sh\necho planted\n")
    staged.chmod(0o500)
    with pytest.raises(ship.ShipError, match="SHA-256 does not match"):
        raise_ship.run(parse(ship_folder=folder), interactive=False)
    assert len(calls) == 1 and staged.read_bytes() == b"#!/bin/sh\necho planted\n"


def test_a_person_without_ship_uses_the_project_tender_and_records_there(project, monkeypatch):
    root, folder, calls = project
    as_person(monkeypatch)
    result = raise_ship.run(parse("--accept", "no"), interactive=False)
    assert "declined" in result[1] and not calls
    assert list((folder / "runtime" / "raise" / "quillmere").glob("*.answer-*.json"))
    assert not (root / "office").exists()
