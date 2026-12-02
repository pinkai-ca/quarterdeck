"""Office creation and the first setup step, with synthetic launch operations."""
import argparse
import os
import shlex
from pathlib import Path

import pytest

from quarterdeck import cli, fleet_post, install, post, setup, ship, standing


@pytest.fixture
def office_project(tmp_path, monkeypatch):
    monkeypatch.setattr(setup.Operations, "project_folder", lambda _: tmp_path)
    for name, value in {
        "GIT_AUTHOR_NAME": "Office Example", "GIT_AUTHOR_EMAIL": "office@example.invalid",
        "GIT_COMMITTER_NAME": "Office Example", "GIT_COMMITTER_EMAIL": "office@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.delenv("GIT_WORK_TREE", raising=False)
    calls = []
    monkeypatch.setattr(setup.Operations, "up_desk", lambda _, office: calls.append(office) or ["synthetic desk up", "synthetic service started"])
    monkeypatch.setattr(setup.Operations, "access", lambda _, office: "example desk access")
    return tmp_path, calls


def initialize():
    return setup.init_office(argparse.Namespace(ship=None))


@pytest.mark.parametrize('empty_office', [False, True])
def test_init_copies_and_commits_the_office_then_starts_only_its_desk(office_project, empty_office):
    # law: one-folder
    project, calls = office_project
    if empty_office:
        (project / 'office').mkdir()
    template = standing.project_dir() / "ships" / "office"
    before = {p.relative_to(template): p.read_bytes() for p in template.rglob("*") if p.is_file()}
    lines = initialize()
    folder = project / "office"
    current = ship.load(folder)
    assert current.kind == "office" and list(current.seats) == ["desk"]
    assert calls == [current]
    assert "synthetic service started" in lines
    assert any("Desk access:" in line for line in lines)
    assert ship._git(folder, "log", "-1", "--format=%s") == "qd init: declare office"
    assert ship._git(folder, "status", "--porcelain") == ""
    assert set(ship._git(folder, "ls-files").splitlines()) == {
        "ship.toml", "orders.md", "README.md", "roles/desk.md", ".gitignore"}
    for path, content in before.items():
        assert (folder / path).read_bytes() == content
        assert (template / path).read_bytes() == content
    assert not (project / "ships").exists()
    assert (folder / ".gitignore").read_text() == "/runtime/\n"


def test_empty_fleet_mountpoints_are_not_ships_or_peers(office_project):
    from quarterdeck import fleet
    project, calls = office_project
    office = project/'office'
    ships = project/'ships'
    office.mkdir()
    ships.mkdir()
    assert ship.candidates(project) == []
    setup.refuse_embedded_office(project)
    for folder in (office, ships):
        with pytest.raises(ship.ShipError, match='holds no ship.toml'):
            ship.load(folder)
    crew = ships/'alpha'
    crew.mkdir()
    (crew/'ship.toml').write_text('[ship]\nname="Synthetic crew"\n')
    current = ship.load(crew)
    assert fleet.declaration_files(current) == (crew/'ship.toml',)
    assert set(fleet.peers(current)) == {'alpha'}
    assert ship.candidates(project) == ['alpha']
    setup.refuse_embedded_office(project)
    assert list(office.iterdir()) == []
    assert calls == []


def test_existing_office_keeps_its_declaration_cards_and_person_declared_seats(office_project):
    project, calls = office_project
    initialize()
    folder = project / "office"
    with (folder / "ship.toml").open("a") as stream:
        stream.write('''
[seats.counsel]
session = "office"
role = "counsel"
harness = "claude"
pool = "claude"
model_mode = "program-default"
effort_mode = "program-default"
''')
    (folder / "roles" / "desk.md").write_text("My own desk card\n")
    before = {p: p.read_bytes() for p in (folder / "ship.toml", folder / "roles" / "desk.md")}
    head = ship._git(folder, "rev-parse", "HEAD")
    lines = initialize()
    assert all(path.read_bytes() == content for path, content in before.items())
    assert ship._git(folder, "rev-parse", "HEAD") == head
    assert set(calls[-1].seats) == {"desk", "counsel"}
    assert not any("office created" in line for line in lines)


def test_office_is_kept_when_a_launch_fails_and_the_next_init_resumes_it(office_project, monkeypatch):
    project, calls = office_project
    def unavailable(*_):
        raise ship.ShipError("synthetic program unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(setup.Operations, "up_desk", unavailable)
        with pytest.raises(ship.ShipError, match="program unavailable"):
            initialize()
    head = ship._git(project / "office", "rev-parse", "HEAD")
    initialize()
    assert ship._git(project / "office", "rev-parse", "HEAD") == head
    assert len(calls) == 1


def test_init_uses_normal_up_with_the_desk_named_explicitly(office_project, monkeypatch):
    project, _ = office_project
    initialize()
    observed = []
    monkeypatch.setattr(cli, "cmd_up", lambda args: observed.append(args) or ["normal up"])
    # Bind the original operation captured before fixtures replace the live boundary.
    assert UP_DESK(setup.Operations(), ship.load(project / "office")) == ["normal up"]
    assert vars(observed[0]) == {"ship": str(project / "office"), "seat": "desk", "fresh": False}


UP_DESK = setup.Operations.up_desk
PROJECT_FOLDER = setup.Operations.project_folder
GENERAL_PROJECT_REFUSAL = "qd: cannot identify the Quarterdeck project folder; run init or setup from the Quarterdeck checkout\n"


def framework_folder(folder):
    folder.mkdir(parents=True)
    (folder / ".git").mkdir()
    source_landmarks(folder)


def source_landmarks(folder):
    (folder / "standing-orders").mkdir(parents=True)
    (folder / "pyproject.toml").write_text('[project]\nname = "quarterdeck"\n')
    package = folder / "src" / "quarterdeck"
    package.mkdir(parents=True)
    (package / "install.py").write_text("")
    return package


def test_an_installed_office_finds_its_project_at_the_new_depth(tmp_path, monkeypatch):
    project = tmp_path / "project"
    framework_folder(project)
    text, _, _ = setup.template("office")
    office = ship._from_text(text, project / "office")
    monkeypatch.setattr(install, "__file__", str(tmp_path / "prefix" / "lib" / "quarterdeck" / "install.py"))
    assert install.source_repo(office) == project


def test_packaged_init_can_identify_the_checkout_from_its_current_directory(tmp_path, monkeypatch):
    project = tmp_path / "project"
    framework_folder(project)
    nested = project / "notes"
    nested.mkdir()
    monkeypatch.chdir(nested)
    package = tmp_path / "prefix" / "lib" / "quarterdeck"
    monkeypatch.setattr(install, "__file__", str(package / "install.py"))
    monkeypatch.setattr(standing, "__file__", str(package / "standing.py"))
    assert PROJECT_FOLDER(setup.Operations()) == project


@pytest.fixture
def project_lookup(tmp_path, monkeypatch):
    # Keep the real project finder while supplying synthetic code locations and a synthetic desk.
    resources = standing.project_dir()
    monkeypatch.setattr(standing, "project_dir", lambda: resources)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Office Example")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "office@example.invalid")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "QD_SHIP", "QD_SEAT"):
        monkeypatch.delenv(name, raising=False)
    starts = []
    monkeypatch.setattr(setup.Operations, "up_desk", lambda _, office: starts.append(office.folder) or [])
    outer = tmp_path / "outer"
    source_landmarks(outer)
    ship._git(outer, "init", "--quiet")
    notes = outer / "notes"
    notes.mkdir()

    def invoke(package, cwd, *args):
        monkeypatch.setattr(install, "__file__", str(package / "install.py"))
        monkeypatch.setattr(standing, "__file__", str(package / "standing.py"))
        monkeypatch.chdir(cwd)
        return cli.main(list(args))

    return outer, notes, starts, invoke


def tree_contents(folder):
    return {path.relative_to(folder): path.read_bytes() if path.is_file() else None
            for path in folder.rglob("*")}


@pytest.mark.parametrize("verb", ["setup", "init"])
@pytest.mark.parametrize("entry", ["source", "source-from-outer", "packaged"])
@pytest.mark.parametrize("marker", ["absent", "symlink"])
def test_archive_cannot_select_the_enclosing_checkout(project_lookup, tmp_path, capsys, entry, marker, verb):
    outer, notes, starts, invoke = project_lookup
    archive = outer / "quarterdeck-archive"
    package = source_landmarks(archive)
    if marker == "symlink":
        (archive / ".git").symlink_to(outer / ".git", target_is_directory=True)
    cwd = notes if entry == "source-from-outer" else archive
    if entry == "packaged":
        package = tmp_path / "prefix" / "lib" / "site-packages" / "quarterdeck"
    args = (verb, "--accept", "yes", "--start", "no") if verb == "setup" else (verb,)
    before = tree_contents(tmp_path)

    result = invoke(package, cwd, *args)
    output = capsys.readouterr()

    assert result == 2, output.out
    assert output.out == ""
    archive_refusal = (
        f"qd: the copy of Quarterdeck at {archive} is not a Git clone. "
        "Clone Quarterdeck with Git, install it from the clone, then run this command again there.\n"
    )
    assert output.err == (archive_refusal if marker == "absent" else GENERAL_PROJECT_REFUSAL)
    assert not starts
    assert not (archive / "office").exists()
    assert not (outer / "office").exists()
    assert tree_contents(tmp_path) == before


@pytest.mark.parametrize("verb", ["setup", "init"])
@pytest.mark.parametrize("case", [
    "missing-project-metadata", "unreadable-source-marker", "unreadable-packaged-marker", "linked-source-marker",
])
def test_incomplete_project_uses_the_general_refusal(project_lookup, tmp_path, capsys, monkeypatch, case, verb):
    outer, _, starts, invoke = project_lookup
    source = outer / "source"
    package = source_landmarks(source)
    ship._git(source, "init", "--quiet")
    marker = source / ".git"
    if case == "missing-project-metadata":
        (source / "pyproject.toml").unlink()
    if case == "linked-source-marker":
        metadata = marker.rename(tmp_path / "source-git")
        marker.symlink_to(metadata, target_is_directory=True)
        assert ship._git(source, "rev-parse", "--show-toplevel") == str(source)
    if case == "unreadable-packaged-marker":
        package = tmp_path / "prefix" / "lib" / "site-packages" / "quarterdeck"
    args = (verb, "--accept", "yes", "--start", "no") if verb == "setup" else (verb,)
    before = tree_contents(tmp_path)
    lstat = Path.lstat

    def unreadable(path):
        if path == marker:
            raise PermissionError("synthetic unreadable .git entry")
        return lstat(path)

    with monkeypatch.context() as patch:
        if case.startswith("unreadable-"):
            patch.setattr(Path, "lstat", unreadable)
        result = invoke(package, source, *args)
    output = capsys.readouterr()

    assert result == 2, output.out
    assert output.out == ""
    assert output.err == GENERAL_PROJECT_REFUSAL
    assert not starts
    assert tree_contents(tmp_path) == before


@pytest.mark.parametrize("entry", ["clone", "linked-worktree", "packaged"])
def test_setup_and_init_use_the_proved_project(project_lookup, tmp_path, capsys, entry):
    outer, notes, starts, invoke = project_lookup
    if entry == "packaged":
        project = outer
        package = tmp_path / "prefix" / "lib" / "site-packages" / "quarterdeck"
    else:
        project = tmp_path / "source"
        if entry == "linked-worktree":
            ship._git(outer, "commit", "--allow-empty", "-m", "Test source")
            ship._git(outer, "worktree", "add", "--detach", str(project), "HEAD")
            assert (project / ".git").is_file()
        package = source_landmarks(project)
        if entry == "clone":
            ship._git(project, "init", "--quiet")
    folder = project / "office"
    before = tree_contents(tmp_path)

    assert invoke(package, notes, "setup", "--accept", "no") == 0
    output = capsys.readouterr()
    assert f"Office proposal (not written): {folder}" in output.out.splitlines()
    assert output.err == ""
    assert not starts and tree_contents(tmp_path) == before

    assert invoke(package, notes, "init") == 0
    output = capsys.readouterr()
    assert f"office created at {folder} · committed " in output.out
    assert output.err == ""
    assert starts == [folder]
    assert ship._git(folder, "log", "-1", "--format=%s") == "qd init: declare office"
    assert not (notes / "office").exists()
    if project != outer:
        assert not (outer / "office").exists()


def test_init_cli_does_not_take_the_inherited_ship_or_default(office_project, monkeypatch, capsys):
    project, calls = office_project
    monkeypatch.setenv("QD_SHIP", str(project / "unrelated"))
    monkeypatch.setenv("QD_SEAT", "example")
    monkeypatch.setattr(cli, "handoff", lambda *_: pytest.fail("init must not hand off to an existing ship"))
    assert cli.main(["init"]) == 0
    assert len(calls) == 1 and calls[0].folder == project / "office"
    assert "Office ready" in capsys.readouterr().out
    assert not (project / "unrelated").exists()


def test_first_setup_initializes_only_the_office_then_keeps_the_crew_wizard(office_project, monkeypatch):
    project, calls = office_project
    wizard = []
    monkeypatch.setattr(setup, "run", lambda args, **kwargs: wizard.append(args) or ["crew wizard"])
    args = cli.build_parser().parse_args(["setup", "--accept", "yes", "--start", "yes"])
    result = setup.first_step(args)
    assert len(calls) == 1 and not wizard
    assert "Office ready" in result[-1]
    assert setup.first_step(args) == ["crew wizard"]
    assert wizard == [args]


def test_first_setup_cli_has_no_project_workspace_question(office_project, monkeypatch, capsys):
    project, calls = office_project
    monkeypatch.setattr(setup, "run", lambda *_: pytest.fail("no crew wizard on first setup"))
    assert cli.main(["setup", "--accept", "yes", "--start", "yes"]) == 0
    assert len(calls) == 1
    assert "Office ready" in capsys.readouterr().out
    assert not (project / "ships").exists()


def test_desk_brief_and_post_use_the_current_project_seat_addresses(office_project, monkeypatch, capsys):
    project, _ = office_project
    assert cli.main(["setup", "--accept", "yes", "--start", "yes"]) == 0
    capsys.readouterr()
    office = ship.load(project / "office")
    monkeypatch.setenv("QD_SHIP", str(office.folder))
    monkeypatch.setenv("QD_SEAT", "desk")

    def brief():
        assert cli.main(["brief", "desk"]) == 0
        return capsys.readouterr().out

    def crew(folder, captain, other, other_role):
        return ship.create(project / "ships" / folder, f'''[ship]
name = "Display name"
[pools.fake]
provider = "fake"
[sessions.crew]
[seats.{captain}]
role = "captain"
session = "crew"
harness = "fake"
pool = "fake"
[seats.{other}]
role = "{other_role}"
session = "crew"
harness = "fake"
pool = "fake"
''', "Synthetic crew")

    def reject(address, reason):
        assert cli.main(["post", "order", "--to", address, "Review the README."]) == 2
        output = capsys.readouterr()
        assert output.out == ""
        assert reason in output.err
        return output.err

    assert "No project ships found." in brief()
    (project / "ships").mkdir()
    alpha = crew("alpha", "pike", "captain", "worker")
    listed_alpha = "- alpha — captain@alpha, pike@alpha (captain)"
    current_brief = brief()
    assert listed_alpha in current_brief
    command = shlex.quote(str(office.runtime / "bin" / "qd"))
    assert f"Replace `ADDRESS` with a listed address in `{command} post order --to ADDRESS 'Your order.'`." in current_brief
    assert "Project ship addresses" not in standing.brief(alpha, alpha.seat("pike")).text
    assert not alpha.runtime.exists()
    error = reject("captain", "no seat 'captain' to address")
    assert listed_alpha in error
    assert "Use --to pike@alpha for the declared captain role." in error
    assert listed_alpha in reject("seat-name@ship-folder", "no ship 'ship-folder' in this project")

    beta = crew("beta", "sulu", "geordi", "engineering")
    listed_beta = "- beta — geordi@beta, sulu@beta (captain)"
    current_brief = brief()
    assert listed_alpha in current_brief and listed_beta in current_brief
    error = reject("captain", "no seat 'captain' to address")
    assert listed_alpha in error and listed_beta in error and "Use --to" not in error
    error = reject("captain@missing", "no ship 'missing' in this project")
    assert listed_alpha in error and listed_beta in error and "Use --to" not in error
    error = reject("captain@beta", "no seat 'captain' in ship beta")
    assert "Use --to sulu@beta for the declared captain role." in error
    error = reject("engineering@alpha", "no seat 'engineering' in ship alpha")
    assert "Use --to geordi@beta for the declared engineering role." in error
    assert "Use --to" not in reject("unknown@beta", "no seat 'unknown' in ship beta")
    assert not list((office.runtime / "post").rglob("*.json"))
    assert not beta.runtime.exists()

    # A qualified seat named captain still goes to that seat, regardless of its role.
    assert cli.main(["post", "order", "--to", "captain@alpha", "Review the README."]) == 0
    assert "waiting for the addressee ship to fetch" in capsys.readouterr().out
    origin = post.Store(office.runtime)
    destination = post.Store(alpha.runtime)
    assert post.file_drops(origin, office) == []
    assert fleet_post.run(office, origin) == []
    assert fleet_post.run(alpha, destination) == []
    received, = destination.for_seat("captain")
    assert received.sender == "desk@office"
    assert received.body == "Review the README."
    assert destination.for_seat("pike") == []


def test_first_setup_keeps_explicit_save_without_launch_consent(office_project):
    project, calls = office_project
    args = cli.build_parser().parse_args(["setup", "--accept", "yes", "--start", "no"])
    result = setup.first_step(args)
    assert ship.load(project / "office").kind == "office"
    assert not calls
    assert "desk not started" in result[-1]


def test_first_setup_keeps_explicit_decline_before_writing(office_project):
    project, calls = office_project
    args = cli.build_parser().parse_args(["setup", "--accept", "no"])
    result = setup.first_step(args)
    assert "no office changes" in result[0]
    assert not (project / "office").exists()
    assert not calls


def test_init_never_replaces_an_existing_non_office_folder(office_project):
    project, calls = office_project
    folder = project / "office"
    folder.mkdir()
    (folder / "note.txt").write_text("keep me")
    with pytest.raises(ship.ShipError, match="holds no ship.toml"):
        initialize()
    assert (folder / "note.txt").read_text() == "keep me"
    assert list(folder.iterdir()) == [folder / "note.txt"]
    assert not calls


@pytest.mark.parametrize("verb", ["init", "setup"])
def test_an_existing_persons_desk_requires_an_explicit_office_move(office_project, capsys, verb):
    project, calls = office_project
    (project / "ships").mkdir()
    text, orders, _ = setup.template("default")
    legacy = ship.create(project / "ships" / "established", text, orders)
    legacy.runtime.mkdir()
    (legacy.runtime / "keep.txt").write_text("Existing office records stay here.\n")
    before = {p.relative_to(legacy.folder): p.read_bytes()
              for p in legacy.folder.rglob("*") if p.is_file()}
    consent = ["--accept", "yes", "--start", "yes"] if verb == "setup" else []
    assert cli.main([verb, *consent]) == 2
    refusal = capsys.readouterr().err
    assert "office still lives in ship established" in refusal
    assert "person's step once forwarding is proven" in refusal
    assert not (project / "office").exists()
    assert not calls
    assert before == {p.relative_to(legacy.folder): p.read_bytes()
                      for p in legacy.folder.rglob("*") if p.is_file()}


def test_a_crew_without_a_persons_desk_does_not_prevent_first_office(office_project):
    project, calls = office_project
    (project / "ships").mkdir()
    text, orders, _ = setup.template("shuttle")
    ship.create(project / "ships" / "mission", text, orders)
    initialize()
    assert len(calls) == 1 and calls[0].kind == "office"
