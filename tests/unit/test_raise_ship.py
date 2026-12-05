"""Ordinary template proposals and successful synthetic raise lifecycles.

Authorization and consent refusal gates are owned separately on Claude.
"""
import argparse
import json
import os
import shlex
import tomllib

import pytest

from quarterdeck import cli, raise_ship, setup, ship, standing


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(setup.Operations, "project_folder", lambda _: tmp_path)
    monkeypatch.delenv("QD_SHIP", raising=False)
    monkeypatch.delenv("QD_SEAT", raising=False)
    for key, value in {
        "GIT_AUTHOR_NAME": "Raise Example", "GIT_AUTHOR_EMAIL": "raise@example.invalid",
        "GIT_COMMITTER_NAME": "Raise Example", "GIT_COMMITTER_EMAIL": "raise@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.delenv("GIT_WORK_TREE", raising=False)
    setup.init_office(argparse.Namespace(ship=None), start=False)
    office = tmp_path / "office"
    with (office / "ship.toml").open("a") as stream:
        stream.write('''
[pools.codex]
provider = "openai"
config_dir = "~/.codex"
[pools.grok]
provider = "xai"
config_dir = "~/.grok"
[pools.local]
provider = "local"
endpoint = "http://127.0.0.1:8000/v1"
context = 32768
''')
    calls = []
    monkeypatch.setattr(setup.Operations, "up", lambda _, current: calls.append(current) or ["synthetic crew up"])
    # pytest gives no terminal; the yes's terminal gate is proven on real terminals in test_raise_terminal.py.
    monkeypatch.setattr(raise_ship, "approving_terminal", lambda project: "/dev/pts/synthetic")
    return tmp_path, ship.load(office), calls


def args(kind="shuttle", name="mission", *extra, tending=("--untended",)):
    mapping = ["--pool", "anthropic=claude", "--pool", "openai=codex"] if kind == "shuttle" else []
    if kind == "forum":
        mapping += ["--model", "reviewer-4=served-model"]
    return cli.build_parser().parse_args(["raise", kind, name, *mapping, *tending, *extra])


def _check_shipped_group_freshness(root):
    tracked = ship._git(root, "ls-files", "-z", "--", ":(top,glob)ships/*/ship.toml")
    checked = set()
    for path in filter(None, tracked.split("\0")):
        template = ship.load((root / path).parent)
        for group in template.groups.values():
            for name in (group.lead, *group.members):
                fresh = template.seat(name).fresh
                assert fresh == "after-order", (
                    f"{path}: group {group.name}, seat {name}: expected fresh = 'after-order', got {fresh!r}"
                )
            checked.add(template.folder.name)
    return checked


def test_shipped_group_seats_start_fresh_after_an_order():
    missing = {"forum", "design-forum"} - _check_shipped_group_freshness(standing.project_dir())
    assert not missing, f"No groups checked in shipped templates: {sorted(missing)}"


def test_shipped_group_freshness_checks_an_additional_tracked_template(tmp_path):
    ship._git(tmp_path, "init", "--quiet")
    folder = add_ship(tmp_path, "extra-review", '''
[pools.fake]
provider = "synthetic"

[sessions.review]

[groups.panel]
lead = "lead"
members = ["reader"]

[seats.lead]
session = "review"
role = "lead"
harness = "fake"
pool = "fake"
fresh = "after-order"

[seats.reader]
session = "review"
role = "reviewer"
harness = "fake"
pool = "fake"
''')
    declaration = (folder / "ship.toml").relative_to(tmp_path).as_posix()
    assert _check_shipped_group_freshness(tmp_path) == set()
    ship._git(tmp_path, "add", "--", declaration)
    with pytest.raises(AssertionError) as failure:
        _check_shipped_group_freshness(tmp_path)
    assert str(failure.value).splitlines()[0] == (
        f"{declaration}: group panel, seat reader: expected fresh = 'after-order', got None"
    )


@pytest.mark.parametrize("kind", raise_ship.KINDS)
def test_every_complete_template_proposal_is_read_only_and_loadable(project, kind):
    root, office, calls = project
    source = standing.project_dir() / "ships" / kind
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    draft = raise_ship.proposal(args(kind), office)
    current = ship._from_text(draft.files["ship.toml"], draft.folder)
    assert current.name == "mission" and current.workspace == root
    assert tomllib.loads(draft.files["ship.toml"])["ship"].get("raising_desk") == (
        "desk@office" if kind == "shuttle" else None)
    assert draft.folder == root / "ships" / "mission"
    assert draft.files["orders.md"] == (source / "orders.md").read_text()
    for name, content in draft.files.items():
        if name not in ("ship.toml", ".gitignore"):
            assert content == (source / name).read_text()
    if kind == "forum":
        assert "work/README.md" in draft.files
    assert current.seats.keys() == ship._from_text((source / "ship.toml").read_text(), source).seats.keys()
    assert not (root / "ships").exists() and not calls
    assert before == {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}


def test_person_sees_the_proposal_and_the_exact_yes_is_saved_before_start(project):
    root, office, calls = project
    declaration = office.file.read_bytes()
    shown = []
    result = raise_ship.run(args(), interactive=True, read=lambda prompt: shown.append(prompt) or "yes", write=shown.append)
    raised = ship.load(root / "ships" / "mission")
    answers = list((office.runtime / "raise" / "mission").glob("*.answer-*.json"))
    assert len(answers) == 1 and json.loads(answers[0].read_text())["answer"] == "yes"
    assert any("Complete declaration" in line for line in shown)
    assert "synthetic crew up" in result and calls == [raised]
    assert set(ship._git(raised.folder, "ls-files").splitlines()) == set(raise_ship.proposal(args(), office).files)
    assert ship._git(raised.folder, "status", "--porcelain") == ""
    assert office.file.read_bytes() == declaration
    assert result[-1] == "Fleet address: mission"


def test_desk_reuses_an_exact_person_approval_and_resumes_without_editing(project, monkeypatch):
    root, office, calls = project
    raise_ship.run(args(), interactive=True, read=lambda _: "yes", write=lambda _: None)
    folder = root / "ships" / "mission"
    head = ship._git(folder, "rev-parse", "HEAD")
    before = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    answer_files = list((office.runtime / "raise" / "mission").glob("*.answer-*.json"))
    monkeypatch.setenv("QD_SHIP", str(office.folder))
    monkeypatch.setenv("QD_SEAT", "desk")
    lines = raise_ship.run(args(), interactive=False)
    assert "resuming without edits" in lines[0]
    assert len(calls) == 2 and ship._git(folder, "rev-parse", "HEAD") == head
    assert before == {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    assert answer_files == list((office.runtime / "raise" / "mission").glob("*.answer-*.json"))


@pytest.mark.parametrize("by_name", [False, True])
def test_cli_raise_uses_the_office_entry_in_a_persons_shell(project, monkeypatch, capsys, by_name):
    root, office, calls = project
    monkeypatch.setattr(cli, "handoff", lambda *_: pytest.fail("raise is a fleet entry"))
    monkeypatch.setattr("sys.prefix", str(office.runtime / "venv"))
    selector = ["--ship", "office"] if by_name else []
    assert cli.main([*selector, "raise", "default", "new-crew", "--untended", "--accept", "yes"]) == 0
    assert calls[0].folder == root / "ships" / "new-crew"
    assert "Fleet address: new-crew" in capsys.readouterr().out


def add_ship(root, name, text="[ship]\n"):
    folder = root / "ships" / name
    folder.mkdir(parents=True)
    (folder / "ship.toml").write_text(text)
    return folder


def test_raise_chooses_origin_then_the_existing_default_rules(project, monkeypatch):
    root, office, calls = project
    request = args(tending=())
    tender = add_ship(root, "fleet-crew", '[ship]\nname = "Display"\n')
    assert raise_ship.proposal(request, office).tended_by == "fleet-crew"
    invoking = add_ship(root, "local-crew")
    mark = root / "ships" / ship.MARK
    mark.write_text("fleet-crew\n")
    monkeypatch.setenv("QD_SHIP", str(invoking))
    assert raise_ship.proposal(request, office).tended_by == "local-crew"
    monkeypatch.setenv("QD_SHIP", str(office.folder))
    assert raise_ship.proposal(request, office).tended_by == "office"
    foreign = add_ship(root / "another-project", "local-crew")
    monkeypatch.setenv("QD_SHIP", str(foreign))
    assert raise_ship.proposal(request, office).tended_by == "fleet-crew"
    alias = root / "ships" / "alias"
    alias.symlink_to(invoking, target_is_directory=True)
    monkeypatch.setenv("QD_SHIP", str(alias))
    assert raise_ship.proposal(request, office).tended_by == "fleet-crew"
    mark.write_text("alias\n")
    with pytest.raises(ship.ShipError, match="--tended-by NAME or --untended"):
        raise_ship.proposal(request, office)
    mark.write_text("office\n")
    with pytest.raises(ship.ShipError, match="--tended-by NAME or --untended"):
        raise_ship.proposal(request, office)
    add_ship(root, "broken", '[ship]\ntended_by = "missing"\n')
    mark.write_text("broken\n")
    with pytest.raises(ship.ShipError, match="--tended-by NAME or --untended"):
        raise_ship.proposal(request, office)
    mark.unlink()
    with pytest.raises(ship.ShipError, match="--tended-by NAME or --untended"):
        raise_ship.proposal(request, office)
    explicit = raise_ship.proposal(args(tending=("--tended-by", tender.name)), office)
    assert explicit.tended_by == "fleet-crew" and 'tended_by = "fleet-crew"' in explicit.files["ship.toml"]
    assert raise_ship.proposal(args(), office).tended_by is None
    assert not calls


def test_proposal_from_a_desk_replays_in_a_plain_shell(project, monkeypatch):
    root, office, calls = project
    monkeypatch.setenv("QD_SHIP", str(office.folder))
    monkeypatch.setenv("QD_SEAT", "desk")
    request = args(tending=())
    draft = raise_ship.proposal(request, office)
    lines = raise_ship.run(request, interactive=False)
    assert not calls
    words = shlex.split(lines[-1].split("): ", 1)[1])
    assert words[0] == "qd" and words[-6:] == ["--tended-by", "office", "--approve", draft.digest, "--accept", "yes"]
    monkeypatch.delenv("QD_SHIP")
    monkeypatch.delenv("QD_SEAT")
    add_ship(root, "other")
    replay = cli.build_parser().parse_args(words[1:])
    assert raise_ship.proposal(replay, office) == draft
    assert "synthetic crew up" in raise_ship.run(replay, interactive=False)
    assert calls[0].tended_by == "office"
    folder = root / "ships" / "mission"
    head = ship._git(folder, "rev-parse", "HEAD")
    monkeypatch.setenv("QD_SHIP", str(office.folder))
    monkeypatch.setenv("QD_SEAT", "desk")
    assert "resuming without edits" in raise_ship.run(request, interactive=False)[0]
    assert ship._git(folder, "rev-parse", "HEAD") == head and len(calls) == 2
    assert "--untended" in raise_ship.approval_command(args(), office, raise_ship.proposal(args(), office))


def test_raise_needs_an_explicit_choice_without_an_origin_or_default(project):
    root, office, calls = project
    with pytest.raises(ship.ShipError, match="--tended-by NAME or --untended"):
        raise_ship.run(args(tending=()), interactive=False)
    assert not office.runtime.exists() and not (root / "ships").exists() and not calls
    with pytest.raises(ship.ShipError, match="no usable canonical declaration"):
        raise_ship.proposal(args(tending=("--tended-by", "missing")), office)


def test_untended_writes_no_line_and_a_bad_tender_is_refused_before_any_record(project):
    root, office, calls = project
    assert "tended_by" not in raise_ship.proposal(args(), office).files["ship.toml"]
    add_ship(root, "forum")
    add_ship(root, "broken", "[ship")
    for name in ("mission", "forum", "../office", "ship@fleet", "broken", "absent"):
        with pytest.raises(ship.ShipError, match="tended_by"):
            raise_ship.run(args(tending=("--tended-by", name)), interactive=False)
    assert not office.runtime.exists() and not (root / "ships" / "mission").exists() and not calls


def startless_record(root, pid):
    path = root / "office" / "runtime" / "trusted" / "example" / "launch.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"pid": pid}))
    return path


def test_a_record_without_a_start_beside_the_persons_shell_names_it_and_takes_the_yes(project):
    root, office, calls = project
    ancestors = {pid for pid, _, _ in raise_ship.process_ancestry(os.getpid())}
    stranger = next(pid for pid in range(4194303, 1, -1) if pid not in ancestors)
    path = startless_record(root, stranger)
    result = raise_ship.run(args(), interactive=True, read=lambda _: "yes", write=lambda _: None)
    note = (f"a recorded seat program without a readable start time was ignored: {path} "
            f"(its pid {stranger} is not in this process ancestry)")
    assert result[0] == note and result[-1] == "Fleet address: mission"
    assert calls == [ship.load(root / "ships" / "mission")]


def test_a_record_without_a_start_in_the_persons_ancestry_refuses_the_yes(project):
    root, office, calls = project
    path = startless_record(root, os.getpid())
    with pytest.raises(ship.ShipError, match=rf"without a readable start time \({path}\) has pid {os.getpid()}"):
        raise_ship.run(args(), interactive=True, read=lambda _: "yes", write=lambda _: None)
    assert not (root / "ships" / "mission").exists() and not calls
    assert not list((office.runtime / "raise" / "mission").glob("*.answer-*.json"))
