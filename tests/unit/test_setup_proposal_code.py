"""The approved save uses synthetic discovery and private Git repositories only."""
from contextlib import suppress
from dataclasses import replace
from hashlib import sha256
import io
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import cli, doctor, output, setup, setup_proposal, setup_save, ship, standing
from quarterdeck.drill import Check
from quarterdeck.harness.capabilities import SuggestedValue


SAVE = {"accept": "yes", "check": "no", "start": "no"}
CODE_LINE = re.compile(r"^Proposal code: (v1:[0-9a-f]{64})$", re.MULTILINE)
OFFICE_FILES = ("ship.toml", "orders.md", "README.md", "roles/desk.md", ".gitignore")
CREW_FILES = ("ship.toml", "orders.md", ".gitignore")
PLANNED_FILES = tuple((folder, name) for folder, names in (("office", OFFICE_FILES), ("crew", CREW_FILES))
                      for name in names) + (("mark", ""),)


def tree(root):
    result = {}
    for path in sorted(root.rglob("*")):
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            value = os.readlink(path)
        elif stat.S_ISREG(mode):
            try:
                value = sha256(path.read_bytes()).hexdigest()
            except PermissionError:
                value = "unreadable", path.lstat().st_ino, path.lstat().st_size
        else:
            value = None
        result[path.relative_to(root)] = mode, value
    return result


@pytest.fixture
def machine(tmp_path, monkeypatch, capsys):
    home = tmp_path / "made-up-home"
    home.mkdir()
    project = tmp_path / "quarterdeck"
    (project / "ships").mkdir(parents=True)
    work = tmp_path / "workspace"
    work.mkdir()
    templates = tmp_path / "template-source"
    for name in ("office", "default"):
        shutil.copytree(standing.project_dir() / "ships" / name, templates / "ships" / name)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.chdir(project)
    for key in os.environ:
        if key.startswith(("QD_", "GIT_")) or key in ("TMUX", "TMUX_PANE"):
            monkeypatch.delenv(key, raising=False)
    config = home / "gitconfig"
    config.write_text("[user]\n\tname = Synthetic Example\n\temail = synthetic@example.invalid\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(standing, "project_dir", lambda: templates)
    real_git = ship._git

    def git_without_maintenance(folder, *args):
        """Each repository the test makes has Git's automatic maintenance off in its own configuration, set right
        after its init and before anything is written there: a background run would add and remove files under
        .git while tree() walks it. Set through the real Git, so a test's own wrapper of ship._git never sees it."""
        result = real_git(folder, *args)
        if args[:1] == ("init",):
            real_git(folder, "config", "maintenance.auto", "false")
            real_git(folder, "config", "gc.auto", "0")
        return result

    monkeypatch.setattr(ship, "_git", git_without_maintenance)

    state = SimpleNamespace(home=home, project=project, work=work, templates=templates, config=config,
                            models=["qwen3.8-27b"], available={"claude", "codex", "pi"},
                            credentials=set(), events=[], approved=None)
    state.office = project / "office"
    state.crew = project / "ships" / "Endeavour"
    state.mark = project / "ships" / ".default"
    state.answers = {
        "name": "Endeavour", "operator": "Synthetic Operator", "workspace": str(work), "desk": "claude",
        "use_defaults": "yes", "provider": {"pi": "local"},
        "endpoint": {"pi": "http://127.0.0.1:8000/v1"}, "key_env": {"pi": "none"},
        "seats": {
            "desk": {"name": "Desk"},
            "captain": {"name": "Captain", "harness": "codex"},
            "engineering": {"name": "Engineer", "harness": "pi"},
        },
    }

    class Operations(setup.Operations):
        def project_folder(self):
            return state.project

        def discover(self, defaults):
            return {name: (Check(name, name in state.available, "stand-in discovery"),
                           "credential present" if name in state.credentials else "sign-in unknown")
                    for name in ("claude", "codex", "pi")}

        def offered_models(self, url, provider):
            assert url.startswith("http://127.0.0.1:") and provider == "local"
            return list(state.models)

        def credential_present(self, *args):
            return False

        def readiness(self, *args):
            if state.approved is not None:
                pytest.fail("coded setup called readiness")
            state.events.append("ordinary readiness")
            return [Check("synthetic readiness", True, "stand-in")]

        def check(self, *args):
            pytest.fail("setup called a live check")

        def up(self, *args):
            pytest.fail("setup started a crew")

        def up_desk(self, *args):
            pytest.fail("setup started a desk")

    original_freeze = setup_save.freeze

    def freeze(*args):
        state.approved = original_freeze(*args)
        return state.approved

    monkeypatch.setattr(setup, "Operations", Operations)
    monkeypatch.setattr(setup_save, "freeze", freeze)
    answers = home / "answers.json"

    def call(data, *extra, json_output=False):
        answers.write_text(json.dumps(data))
        before = tree(tmp_path)
        args = ["setup", "--answers", str(answers), *extra]
        if json_output:
            args.append("--json")
        code = cli.main(args)
        return code, capsys.readouterr(), before == tree(tmp_path)

    def preview(data=None, *, json_output=False):
        rc, out, unchanged = call(state.answers if data is None else data, json_output=json_output)
        assert (rc, unchanged) == (2, True)
        visible = out.err if json_output else out.out
        assert "Runs on\n" in visible and "missing answer accept" in out.err
        match = CODE_LINE.search(visible)
        assert match is not None, out
        return match[1], out

    def save(code, *extra, json_output=False):
        return call({**state.answers, **SAVE, "proposal_code": code}, *extra, json_output=json_output)

    state.call, state.preview, state.save = call, preview, save
    state.snapshot = lambda: tree(tmp_path)
    return state


@pytest.mark.parametrize("json_output", [False, True])
def test_preview_and_matching_save(machine, monkeypatch, json_output):
    code, preview = machine.preview(json_output=json_output)
    if json_output:
        assert preview.out == ""
    frozen = machine.approved
    traced = []
    original = ship._git

    def git(folder, *args):
        if folder in (machine.office, machine.crew):
            traced.append("commit" if args[0] == "-c" else args[0])
            for repo in (frozen.office, frozen.crew):
                if repo.folder.exists():
                    assert all((repo.folder / name).read_bytes() == content for name, content in repo.files)
        return original(folder, *args)

    def forbidden(*args, **kwargs):
        pytest.fail("coded setup used a reader, readiness or ordinary writer")

    monkeypatch.setattr(ship, "_git", git)
    for module, names in ((ship, ("load", "create", "mark_default")),
                          (setup, ("init_office", "disposable_root", "sign_in_hints")),
                          (doctor, ("checks", "program_observation", "pool_check", "seat_readiness"))):
        for name in names:
            monkeypatch.setattr(module, name, forbidden)
    result, output, _ = machine.save(code, "--proposal-code", code, json_output=json_output)
    assert result == 0, output
    assert traced == ["init", "add", "status", "commit", "rev-parse", "rev-parse",
                      "init", "add", "status", "commit", "rev-parse"]
    assert machine.mark.read_bytes() == b"Endeavour\n"
    assert "Readiness was not checked." in output.out and "To continue" not in output.out
    assert "Proposal code:" not in output.out + output.err
    if json_output:
        assert set(json.loads(output.out)) == {
            "operator_name", "office_name", "ship_name", "project_path", "seats",
            "runs_on", "fallback_order", "office_path", "result",
        }
    assert machine.events == []


@pytest.mark.parametrize("change", ["model", "default model", "program", "credential", "endpoint", "home", "workspace", "crew",
                                    "project", "crew template", "office template", *OFFICE_FILES[1:4]])
def test_changed_proposal_requires_new_code(machine, monkeypatch, change):
    if change in ("program", "credential"):
        machine.answers["desk"] = "codex"
        del machine.answers["seats"]["captain"]["harness"]
    code, _ = machine.preview()
    if change == "model":
        machine.models[:] = ["other-served-model"]
    elif change == "default model":
        default_metadata = setup.Operations.default_metadata

        def new_default(self, program):
            existing = default_metadata(self, program)
            return replace(existing, model=SuggestedValue("gpt-6.2-sol", "named")) if program == "codex" else existing

        monkeypatch.setattr(setup.Operations, "default_metadata", new_default)
    elif change == "program":
        machine.available.remove("claude")
    elif change == "credential":
        machine.credentials.add("codex")
    elif change == "endpoint":
        machine.answers["endpoint"]["pi"] = "http://127.0.0.1:8001/v1"
    elif change == "home":
        machine.answers["subscription_home"] = {"codex": str(machine.home / "somewhere-else")}
    elif change == "workspace":
        workspace = machine.work / "other"
        workspace.mkdir()
        machine.answers["workspace"] = str(workspace)
    elif change == "crew":
        machine.answers["folder"] = str(machine.crew.with_name("Another"))
    elif change == "project":
        machine.project = machine.project.with_name("other-quarterdeck")
        (machine.project / "ships").mkdir(parents=True)
    else:
        path = machine.templates / "ships"
        if change in ("crew template", "office template"):
            kind = "default" if change == "crew template" else "office"
            path = path / kind / "ship.toml"
            path.write_text(path.read_text().replace("[ship]\n", "[ship]\n# changed template\n", 1))
        else:
            path = path / "office" / change
            path.write_text(path.read_text() + "\nSynthetic companion update.\n")
    result, output, unchanged = machine.save(code)
    assert result == 2 and unchanged, output
    assert "nothing was saved" in output.err
    assert "Runs on\n" in output.out and CODE_LINE.search(output.out)[1] != code
    assert str(machine.home / "somewhere-else") not in output.err


@pytest.mark.parametrize("role,field", itertools.product(("desk", "captain", "engineering"),
                                                        ("name", "harness", "model", "effort", "pools")))
def test_seat_choices_are_bound(machine, role, field):
    seat = machine.answers["seats"][role]
    old_harness = {"desk": "claude", "captain": "codex", "engineering": "pi"}[role]
    machine.answers["key_fallback"] = {"claude": "synthetic-anthropic", "codex": "synthetic-openai"}
    code, _ = machine.preview()
    if field == "name":
        seat[field] = "Changed " + seat[field]
    elif field == "harness":
        seat[field] = "codex" if old_harness == "claude" else "claude"
        if role == "desk":
            machine.answers["desk"] = seat[field]
    elif field == "model":
        seat[field] = "other-served-model" if old_harness == "pi" else (
            "gpt-6.2-sol" if old_harness == "codex" else "claude-sonnet-4-6")
    elif field == "effort":
        seat[field] = "low"
    else:
        # Remove the automatically appended key for subscriptions, or select a second native pool for pi.
        seat[field] = [old_harness]
        if old_harness == "pi":
            seat[field] += [{"pool": "codex", "harness": "codex", "model": "gpt-6-astra", "effort": "high"}]
    result, output, unchanged = machine.save(code)
    assert result == 2 and unchanged and "nothing was saved" in output.err, output
    assert CODE_LINE.search(output.out)[1] != code


@pytest.mark.parametrize("program", ["claude", "codex", "pi"])
def test_payment_and_only_key_names_bound(machine, program):
    code, _ = machine.preview()
    machine.answers["payment"] = {program: "local" if program == "pi" else "key"}
    machine.answers["key_env"][program] = "synthetic-key-name"
    result, output, unchanged = machine.save(code)
    assert result == 2 and unchanged, output
    assert CODE_LINE.search(output.out)[1] != code
    assert b"keys:synthetic-key-name" in dict(
        (machine.approved.office if program == "claude" else machine.approved.crew).files)["ship.toml"]


@pytest.mark.parametrize("accept,check,start", itertools.product((None, "no", "yes"), repeat=3))
def test_code_supplies_no_consent(machine, accept, check, start):
    code, _ = machine.preview()
    answers = {**machine.answers, "proposal_code": code}
    answers.update({field: value for field, value in zip(("accept", "check", "start"), (accept, check, start))
                    if value is not None})
    result, output, unchanged = machine.call(answers)
    if (accept, check, start) == ("yes", "no", "no"):
        assert result == 0 and machine.mark.is_file()
    else:
        field = "accept" if accept != "yes" else "check" if check != "no" else "start"
        assert result == 2 and unchanged and f"requires explicit {field}=" in output.err


@pytest.mark.parametrize("kind", ["old file", "cli only", "different", "malformed", "version", "reused",
                                  "office only", "throwaway", "existing choice", "no answers file"])
def test_code_forms_and_modes(machine, capsys, kind):
    code, _ = machine.preview()
    data, extra = {**machine.answers, **SAVE}, []
    if kind != "old file":
        data["proposal_code"] = code
    if kind == "no answers file":
        before = machine.snapshot()
        assert cli.main(["setup", "--proposal-code", code, "--accept", "yes", "--check", "no", "--start", "no"]) == 2
        assert "requires --answers FILE" in capsys.readouterr().err
        assert machine.snapshot() == before
        return
    if kind == "cli only":
        del data["proposal_code"]
        extra = ["--proposal-code", code]
    if kind == "different":
        extra = ["--proposal-code", "v1:" + "f" * 64]
    if kind == "malformed":
        data["proposal_code"] = "invalid input"
    if kind == "version":
        data["proposal_code"] = code.replace("v1:", "v9:")
    if kind == "office only":
        data = {"proposal_code": code, "desk": "claude", **SAVE}
    if kind == "throwaway":
        data["disposable"] = "yes"
    if kind == "existing choice":
        data["existing"] = "keep"
    if kind == "reused":
        assert machine.save(code)[0] == 0
    if kind == "old file":
        machine.approved = None
    result, output, unchanged = machine.call(data, *extra)
    if kind in ("old file", "cli only"):
        assert result == 0, output
        assert ("To continue" in output.out) == (kind == "old file")
        assert machine.events == (["ordinary readiness"] if kind == "old file" else [])
    else:
        assert result == 2 and unchanged, output
        assert "invalid input" not in output.err and "Proposal code:" not in output.out
        if kind == "office only":
            assert "require both a new office and a new crew" in output.err


@pytest.mark.parametrize("target", ["office", "crew", "mark"])
@pytest.mark.parametrize("kind", ["directory", "file", "link", "unreadable"])
def test_existing_targets_are_refused(machine, target, kind):
    code, _ = machine.preview()
    path = getattr(machine, target)
    if kind == "directory":
        path.mkdir()
    elif kind == "link":
        path.symlink_to(machine.home / "missing")
    else:
        path.write_text("pre-existing synthetic content")
        if kind == "unreadable":
            path.chmod(0)
    result, out, unchanged = machine.save(code)
    assert result == 2 and unchanged, out
    assert str(path) in out.err
    if (target, kind) == ("office", "link"):
        # The ordinary office check refuses before it would read the answers file.
        assert "the office must be a real folder" in out.err
    else:
        assert "nothing was saved" in out.err
    if kind == "unreadable":
        path.chmod(0o600)
        assert path.read_text() == "pre-existing synthetic content"


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_broken_output_before_saving(machine, monkeypatch, capsys, stream):
    code, _ = machine.preview()
    answers = machine.home / "broken-output.json"
    answers.write_text(json.dumps({**machine.answers, **SAVE, "proposal_code": code}))
    read_end, write_end = os.pipe()
    os.close(read_end)
    before = machine.snapshot()
    with monkeypatch.context() as patch:
        if stream == "stderr":
            # The ordinary proposal goes to stdout. Detect that the idle stream is broken too.
            patch.setattr(sys, stream, os.fdopen(write_end, "w"))
            patch.setattr(cli, "completed_error", lambda *_: None)
        else:
            patch.setattr(sys, stream, os.fdopen(write_end, "w"))
        try:
            assert cli.main(["setup", "--answers", str(answers)]) == 2
        finally:
            with suppress(BrokenPipeError):
                getattr(sys, stream).close()
    capsys.readouterr()
    assert machine.snapshot() == before


def test_mutating_templates_and_answers_after_compare_cannot_change_the_save(machine, monkeypatch):
    code, _ = machine.preview()
    frozen = machine.approved
    original = setup_save.check_output

    def checked():
        original()
        for path in (machine.templates / "ships").rglob("*.md"):
            path.write_text("Changed after the code check.\n")
        (machine.home / "answers.json").write_text("{}")

    monkeypatch.setattr(setup_save, "check_output", checked)
    result, output, _ = machine.save(code)
    assert result == 0, output
    assert machine.mark.read_bytes() == frozen.mark_bytes
    for repo in (frozen.office, frozen.crew):
        assert all((repo.folder / name).read_bytes() == data for name, data in repo.files)


def test_added_home_template_is_ignored_by_the_save(machine, monkeypatch):
    machine.answers["seats"]["captain"]["model_mode"] = "program-default"
    code, _ = machine.preview()
    install_hook(machine, "post-commit", """#!/bin/sh
if [ "${PWD##*/}" = Endeavour ]; then
    mkdir -p homes/codex
    printf '%s\n' 'model = "synthetic-model"' > homes/codex/config.toml
fi
""")
    monkeypatch.setattr(doctor, "seat_readiness", lambda *_: pytest.fail("readiness ran"))
    result, out, _ = machine.save(code)
    assert result == 0 and "Readiness was not checked." in out.out
    assert (machine.crew / "homes/codex/config.toml").is_file()
    assert not (machine.crew / "runtime").exists()


def test_git_templates_and_clean_filters_remain_active(machine):
    code, _ = machine.preview()
    template = machine.home / "git-template"
    template.mkdir()
    (template / "synthetic-note").write_text("unplanned Git template file\n")
    attributes = machine.home / "attributes"
    attributes.write_text("orders.md filter=synthetic\n")
    with machine.config.open("a") as stream:
        stream.write(f"[init]\n\ttemplateDir = {template}\n[core]\n\tattributesFile = {attributes}\n"
                     '\n[filter "synthetic"]\n\tclean = sed s/^/synthetic-filter:/\n')
    result, out, _ = machine.save(code)
    assert result == 0, out
    for repo in (machine.approved.office, machine.approved.crew):
        assert (repo.folder / ".git/synthetic-note").is_file()
        assert (repo.folder / "orders.md").read_bytes() == dict(repo.files)["orders.md"]
        assert ship._git(repo.folder, "show", "HEAD:orders.md").startswith("synthetic-filter:")


def test_default_created_by_git_is_left_as_found(machine):
    code, _ = machine.preview()
    install_hook(machine, "post-commit", """#!/bin/sh
if [ "${PWD##*/}" = Endeavour ]; then
    printf '%s\n' 'synthetic-other-default' > ../.default
fi
""")
    result, out, _ = machine.save(code)
    assert result == 2 and "Default mark: present" in out.err
    assert machine.mark.read_bytes() == b"synthetic-other-default\n"


def install_hook(machine, name, script):
    hooks = machine.home / "hooks"
    hooks.mkdir(exist_ok=True)
    if "[core]" not in machine.config.read_text():
        with machine.config.open("a") as stream:
            stream.write(f"[core]\n\thooksPath = {hooks}\n")
    hook = hooks / name
    hook.write_text(script)
    hook.chmod(0o700)


@pytest.mark.parametrize("repo_name,filename",
                         [("office", name) for name in OFFICE_FILES] + [("Endeavour", name) for name in CREW_FILES])
def test_changed_planned_files_stop_after_commit(machine, repo_name, filename):
    code, _ = machine.preview()
    install_hook(machine, "post-commit", f"""#!/bin/sh
if [ "${{PWD##*/}}" = {repo_name} ]; then
    printf '%s\n' 'synthetic edit by Git hook' >> '{filename}'
fi
""")
    result, output, _ = machine.save(code)
    folder = machine.office if repo_name == "office" else machine.crew
    assert result == 2 and not machine.mark.exists(), output
    assert f"saved file changed: {str(folder / filename)!r}" in output.err
    assert "synthetic edit by Git hook" not in output.err
    assert "Default mark: absent" in output.err and "cannot continue" in output.err
    assert ship._git(folder, "rev-parse", "--verify", "HEAD")
    assert machine.crew.exists() == (repo_name == "Endeavour")


@pytest.mark.parametrize("effect", ["delete", "unreadable", "same bytes replacement", "link", "git failure",
                                    "restored bytes"])
def test_git_state_and_diagnostics(machine, effect):
    code, _ = machine.preview()
    body = {
        "delete": "rm -- orders.md",
        "unreadable": "chmod 000 orders.md",
        "same bytes replacement": "cp orders.md copy && mv -f copy orders.md",
        "link": "mv orders.md original && ln -s original orders.md",
        "git failure": "printf 'private synthetic hook notice\n' >&2; exit 5",
        "restored bytes": "cp orders.md copy; printf 'transient\n' >> orders.md; cat copy > orders.md; rm copy",
    }[effect]
    install_hook(machine, "pre-commit" if effect == "git failure" else "post-commit", "#!/bin/sh\n" + body + "\n")
    result, out, _ = machine.save(code)
    if effect == "restored bytes":
        assert result == 0 and machine.mark.exists(), out
    else:
        assert result == 2 and not machine.crew.exists() and not machine.mark.exists(), out
        assert "Default mark: absent" in out.err
    if effect == "git failure":
        assert "Git commit failed" in out.err and "private synthetic hook notice" not in out.err
        assert "Git commit commands succeeded in: none" in out.err
    if effect == "unreadable":
        (machine.office / "orders.md").chmod(0o600)


@pytest.mark.parametrize("phase", ["before office", "before office declaration", "after office declaration",
                                   "before office commit", "after office commit", "before crew declaration",
                                   "after crew declaration", "before crew commit", "after crew commit",
                                   "before mark", "after mark"])
def test_partial_save_reports_only_completed_steps(machine, monkeypatch, phase):
    code, _ = machine.preview()
    git, write, verify = setup_save.Save.git, setup_save.Save.write, setup_save.Save.verify
    original_mkdir = setup_save.Save.mkdir

    def mkdir(self, path):
        if phase == "before office" and path == machine.office:
            raise OSError("stand-in filesystem error")
        original_mkdir(self, path)

    def git_step(self, folder, *args):
        repo = "office" if folder == machine.office else "crew"
        if args[0] == "-c" and phase == f"before {repo} commit":
            raise OSError("stand-in filesystem error")
        result = git(self, folder, *args)
        if args[0] == "-c" and phase == f"after {repo} commit":
            raise OSError("stand-in filesystem error")
        return result

    def write_file(self, path, content):
        if path == machine.mark and phase == "before mark":
            raise OSError("stand-in filesystem error")
        declaration = {machine.office / "ship.toml": "office", machine.crew / "ship.toml": "crew"}.get(path)
        if declaration is not None and phase == f"before {declaration} declaration":
            raise OSError("stand-in filesystem error")
        write(self, path, content)
        if declaration is not None and phase == f"after {declaration} declaration":
            raise OSError("stand-in filesystem error")

    def verify_file(self, path):
        if path == machine.mark and phase == "after mark":
            raise OSError("stand-in filesystem error")
        verify(self, path)

    monkeypatch.setattr(setup_save.Save, "mkdir", mkdir)
    monkeypatch.setattr(setup_save.Save, "git", git_step)
    monkeypatch.setattr(setup_save.Save, "write", write_file)
    monkeypatch.setattr(setup_save.Save, "verify", verify_file)
    result, out, _ = machine.save(code)
    assert result == 2 and "cannot continue" in out.err
    assert "To continue" not in out.out + out.err and "rerun" not in out.err
    assert machine.mark.exists() == (phase == "after mark")
    assert f"Default mark: {'present' if machine.mark.exists() else 'absent'}" in out.err
    if phase == "before office":
        assert "Planned files written: none" in out.err and not machine.office.exists()
    for folder in (machine.office, machine.crew):
        file = folder / "ship.toml"
        if file.exists():
            assert str(file) in out.err


def test_after_last_check_changed_file_cannot_be_adopted(machine, monkeypatch):
    code, _ = machine.preview()
    verify = setup_save.Save.verify

    def change(self, path):
        verify(self, path)
        if path == machine.mark:
            (machine.crew / "ship.toml").write_text("changed after the last check\n")

    monkeypatch.setattr(setup_save.Save, "verify", change)
    result, out, _ = machine.save(code)
    assert result == 0 and machine.mark.read_bytes() == b"Endeavour\n"
    assert machine.crew.joinpath("ship.toml").read_text() == "changed after the last check\n"
    assert "Readiness was not checked" in out.out and "exact" not in out.out


@pytest.mark.parametrize("target", ["office", "crew", "mark"])
def test_late_link_refuses_without_following_it(machine, monkeypatch, target):
    code, _ = machine.preview()
    check = setup_save.check_output
    link = getattr(machine, target)
    outside = machine.home / "outside"
    outside.mkdir()

    def link_after_compare():
        check()
        link.symlink_to(outside)

    monkeypatch.setattr(setup_save, "check_output", link_after_compare)
    result, out, _ = machine.save(code)
    assert result == 2 and link.is_symlink() and not list(outside.iterdir())
    assert str(link) in out.err
    assert "Planned files written: none" in out.err


def test_parent_replaced_after_code_check_is_refused(machine, monkeypatch):
    code, _ = machine.preview()
    check = setup_save.check_output
    ships = machine.crew.parent
    aside = ships.with_name("synthetic-previous-ships")

    def replace():
        check()
        ships.rename(aside)
        ships.mkdir()

    monkeypatch.setattr(setup_save, "check_output", replace)
    result, out, _ = machine.save(code)
    assert result == 2 and "folder changed" in out.err
    assert "Planned files written: none" in out.err
    assert not machine.office.exists() and not list(ships.iterdir()) and not list(aside.iterdir())


def test_order_of_answer_fields_does_not_change_the_code(machine):
    code, _ = machine.preview()
    reordered = dict(reversed(list(machine.answers.items())))
    reordered["seats"] = dict(reversed(list(reordered["seats"].items())))
    assert machine.preview(reordered)[0] == code


@pytest.mark.parametrize("phase", ["discovery", "proposal", "code", "flush"])
def test_short_preview_output_fails_without_saving(machine, monkeypatch, phase):
    answers = machine.home / "output-answers.json"
    answers.write_text(json.dumps(machine.answers))
    before = machine.snapshot()

    from quarterdeck.harness import setup_programs
    first = setup_programs.STANDARD_PROGRAMS[0]
    assert first in machine.available  # so discovery's listing writes its found line
    listing = f"{setup_programs.label(first)}: found on PATH"  # show_programs' own first program line, nowhere else

    class FailingOutput(io.StringIO):
        def write(self, value):
            needle = {"discovery": listing, "proposal": "Runs on", "code": "Proposal code:"}.get(phase)
            if needle is not None and needle in value:
                return len(value) - 1
            return super().write(value)

        def flush(self):
            if phase == "flush" and "Proposal code:" in self.getvalue():
                raise OSError("stand-in flush error")

    out, err = FailingOutput(), io.StringIO()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", out)
        patch.setattr(sys, "stderr", err)
        assert cli.main(["setup", "--answers", str(answers)]) == 2
    assert "could not finish writing stdout" in err.getvalue()
    assert machine.snapshot() == before


FILE_ACTIONS = {
    "open folder for": "open",
    "create temporary file for": "open",
    "write temporary file for": "write",
    "close temporary file for": "close",
    "publish": "link",
    "remove temporary link for": "unlink",
}


@pytest.mark.parametrize("planned", PLANNED_FILES)
@pytest.mark.parametrize("action", FILE_ACTIONS)
@pytest.mark.parametrize("when", ["before", "after"])
def test_file_faults_report_progress_and_exact_temporary(machine, monkeypatch, planned, action, when):
    code, _ = machine.preview()
    repo, name = planned
    path = getattr(machine, repo)
    if name:
        path = path / name
    active = []
    injected = []
    run = setup_save.Save.run
    original_close = os.close
    operation = FILE_ACTIONS[action]
    original = getattr(os, operation)
    stage = f"{action} {str(path)!r}"

    def observe(self, *args):
        active.append(self)
        return run(self, *args)

    def fault(*args, **kwargs):
        hit = active and not injected and active[0].step == stage
        if hit and action == "open folder for":
            hit = args[0] == path.parent.name
        if not hit:
            return original(*args, **kwargs)
        injected.append(True)
        if when == "after":
            result = original(*args, **kwargs)
            if operation == "open":
                original_close(result)
        elif operation == "close":
            # The process normally exits on this path. Release our injected open fd in the test.
            original_close(args[0])
        raise RuntimeError("synthetic private failure text")

    with monkeypatch.context() as patch:
        patch.setattr(setup_save.Save, "run", observe)
        patch.setattr(os, operation, fault)
        rc, out, _ = machine.save(code)
    assert injected and rc == 2 and stage in out.err
    assert "RuntimeError" in out.err and "synthetic private failure text" not in out.err
    assert "Traceback" not in out.err and "cannot continue" in out.err and "Readiness" not in out.out
    assert f"Default mark: {'present' if machine.mark.exists() else 'absent'}." in out.err
    assert str(machine.office) in out.err and not machine.events
    candidates = [item for item, final in active[0].temporary.items() if final == path]
    if action == "open folder for":
        assert candidates == [] and not path.exists()
        return
    assert len(candidates) == 1
    temporary = candidates[0]
    remains = (action, when) in (("create temporary file for", "after"), ("remove temporary link for", "before"))
    assert temporary.exists() is remains
    assert f"{str(temporary)!r} ({'remains' if remains else 'proved gone'}" in out.err
    if action == "remove temporary link for" and when == "before":
        assert temporary.samefile(path)
        assert f"extra hard link to {str(path)!r}" in out.err
    if action == "publish" and when == "after":
        assert path.is_file() and f"planned path {str(path)!r} is present" in out.err


@pytest.mark.parametrize("folder_name", ["office", "roles", "Endeavour"])
@pytest.mark.parametrize("when", ["before mkdir", "after mkdir", "before open", "after open"])
def test_folder_faults_report_remains(machine, monkeypatch, folder_name, when):
    code, _ = machine.preview()
    folder = {"office": machine.office, "roles": machine.office / "roles",
              "Endeavour": machine.crew}[folder_name]
    original_open, original_mkdir = os.open, os.mkdir
    hit = []

    def open_folder(path, *args, **kwargs):
        if path != folder.name or not folder.is_dir() or not when.endswith("open") or hit:
            return original_open(path, *args, **kwargs)
        hit.append(True)
        if when == "after open":
            os.close(original_open(path, *args, **kwargs))
        raise KeyboardInterrupt

    def mkdir(path, *args, **kwargs):
        if path != folder.name or not when.endswith("mkdir") or hit:
            return original_mkdir(path, *args, **kwargs)
        hit.append(True)
        if when == "after mkdir":
            original_mkdir(path, *args, **kwargs)
        raise PermissionError("synthetic private detail")

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", open_folder)
        patch.setattr(os, "mkdir", mkdir)
        rc, out, _ = machine.save(code)
    assert hit and rc == 2 and not machine.mark.exists(), out
    assert folder.exists() == (when != "before mkdir")
    assert str(folder) in out.err and "Traceback" not in out.err and "synthetic private detail" not in out.err
    if when.endswith("mkdir"):
        state = "present" if when == "after mkdir" else "absent"
        assert f"Unconfirmed folder create: {str(folder)!r} ({state})." in out.err


GIT_STEPS = ("init", "add", "status", "commit", "head")


@pytest.mark.parametrize("repo,step", tuple(itertools.product(("office", "crew"), GIT_STEPS))
                         + (("office", "verify-head"),))
@pytest.mark.parametrize("when", ["before", "after"])
def test_each_git_fault_reports_only_known_results(machine, monkeypatch, repo, step, when):
    code, _ = machine.preview()
    path = getattr(machine, repo)
    git = ship._git
    hit = []

    def injected(folder, *args):
        command = {"-c": "commit", "rev-parse": "verify-head" if "--verify" in args else "head"}.get(args[0], args[0])
        if folder != path or command != step or hit:
            return git(folder, *args)
        hit.append(True)
        if when == "after":
            git(folder, *args)
        raise RuntimeError("synthetic private Git traceback text")

    monkeypatch.setattr(ship, "_git", injected)
    rc, out, _ = machine.save(code)
    assert hit and rc == 2 and not machine.mark.exists(), out
    assert f"Git {'rev-parse' if step.endswith('head') else step} in {str(path)!r}" in out.err
    assert "RuntimeError" in out.err and "traceback" not in out.err.lower()
    assert "Temporary paths:" in out.err and "proved gone" in out.err
    assert machine.crew.exists() == (repo == "crew")


@pytest.mark.parametrize("stage", ["resolve Git identity", "check output before saving"])
@pytest.mark.parametrize("error", [ValueError, KeyboardInterrupt])
def test_prewrite_coded_exceptions_report_no_save(machine, monkeypatch, stage, error):
    code, _ = machine.preview()

    def fail(*args):
        raise error("synthetic hidden error")

    if stage == "resolve Git identity":
        monkeypatch.setattr(setup, "git_identity", fail)
    else:
        monkeypatch.setattr(setup_save, "check_output", fail)
    rc, out, unchanged = machine.save(code)
    assert (rc, unchanged) == (2, True) and stage in out.err
    assert "Nothing was saved." in out.err and "Temporary paths: none" in out.err
    assert error.__name__ in out.err and "synthetic hidden error" not in out.err


@pytest.mark.parametrize("role", ["GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_each_git_identity_failure_is_private_and_prewrite(machine, monkeypatch, role, when):
    code, _ = machine.preview()
    git = ship._git
    hit = []

    def injected(folder, *args):
        if folder != machine.project or args[-2:] != ("var", role):
            return git(folder, *args)
        hit.append(True)
        if when == "after":
            git(folder, *args)
        raise ship.ShipError("synthetic private Git identity")

    monkeypatch.setattr(ship, "_git", injected)
    rc, out, unchanged = machine.save(code)
    assert hit and (rc, unchanged) == (2, True)
    assert "resolve Git identity" in out.err and "Nothing was saved." in out.err
    assert "Temporary paths: none." in out.err and "synthetic private" not in out.err


@pytest.mark.parametrize("problem", ["exception", "interrupt", "closed pipe", "both streams"])
def test_completed_result_fault_does_not_change_saved_state(machine, monkeypatch, problem):
    code, _ = machine.preview()
    original = output.emit

    class FailedDiagnostic(io.StringIO):
        def write(self, text):
            raise ValueError("synthetic hidden stderr")

    def emit(result, **kwargs):
        if result is None:
            return original(result, **kwargs)
        assert machine.mark.read_bytes() == b"Endeavour\n"
        if problem == "closed pipe":
            return False  # The shared output layer's completed-act result on EPIPE.
        if problem == "both streams":
            monkeypatch.setattr(sys, "stderr", FailedDiagnostic())
        if problem == "interrupt":
            raise KeyboardInterrupt
        raise RuntimeError("synthetic hidden stdout")

    with monkeypatch.context() as patch:
        patch.setattr(output, "emit", emit)
        stderr = sys.stderr
        try:
            rc, out, _ = machine.save(code)
        finally:
            sys.stderr = stderr
    assert rc == (0 if problem == "closed pipe" else 2)
    assert machine.mark.read_bytes() == b"Endeavour\n" and not machine.events
    assert machine.office.joinpath(".git").is_dir() and machine.crew.joinpath(".git").is_dir()
    assert not tuple(machine.project.rglob(".qd-setup-*.tmp"))
    if problem != "both streams":
        assert "The save checks completed before the output failed." in out.err
        assert "Default mark: present." in out.err and "proved gone" in out.err
    assert "Traceback" not in out.err and "synthetic hidden" not in out.err


def test_unknown_temporary_path_is_reported_without_following_replaced_directory(machine, monkeypatch):
    code, _ = machine.preview()
    write = setup_save.Save.write
    later = machine.office.with_name("displaced-office")
    outside = machine.home / "outside"
    outside.mkdir()

    def replaced(self, path, content):
        write(self, path, content)
        if path == machine.office / "ship.toml":
            machine.office.rename(later)
            machine.office.symlink_to(outside)
            raise OSError("synthetic mutation")

    monkeypatch.setattr(setup_save.Save, "write", replaced)
    rc, out, _ = machine.save(code)
    assert rc == 2 and machine.office.is_symlink() and not list(outside.iterdir())
    assert re.search(r"\.qd-setup-[0-9a-f]+\.tmp' \(unknown\)", out.err)
    assert later.joinpath("ship.toml").is_file()


def golden_plan(project):
    office, crew = project / "office", project / "ships/Crew"
    return setup_save.Plan(
        setup_save.Repository(office, tuple((name, f"office/{name}\n".encode()) for name in OFFICE_FILES),
                              "qd init: declare office"),
        setup_save.Repository(crew, tuple((name, f"crew/{name}\n".encode()) for name in CREW_FILES),
                              "qd setup: declare crew"),
        project / "ships/.default", b"Crew\n", (),
    )


GOLDEN_SUMMARY = {
    "operator_name": "Operator", "office_name": "Office", "ship_name": "Crew",
    "project_path": "/work/sample", "office_path": "/synthetic/project/office",
    "seats": [{"seat": "Desk", "name": "Desk", "harness": "Synthetic", "model": "synthetic",
               "effort": "high", "fresh_after_compactions": 2, "location": "Office"}],
    "runs_on": {"Synthetic": "an API key (synthetic-key-label, in the key file)"},
    "fallback_order": {"desk": ["first", "second"]},
    "note": "The program's default is not checked against the account.",
}


def test_the_v1_canonical_plan_is_order_independent_and_path_sensitive():
    plan = golden_plan(Path("/synthetic/project"))
    notes = ["synthetic validation note"]
    code = plan.code(GOLDEN_SUMMARY, notes)
    assert code == "v1:b50a0b66b96a17c7f0539dea2e77ea90749ab124aefc6a1493fd8f8c9667facd"
    reordered = replace(plan, office=replace(plan.office, files=tuple(reversed(plan.office.files))))
    assert reordered.code(dict(reversed(list(GOLDEN_SUMMARY.items()))), notes) == code
    assert golden_plan(Path("/synthetic/elsewhere")).code(GOLDEN_SUMMARY, notes) != code
    assert replace(plan, mark=plan.mark.with_name(".elsewhere")).code(GOLDEN_SUMMARY, notes) != code
    assert replace(plan, mark_bytes=b"Another\n").code(GOLDEN_SUMMARY, notes) != code
    assert replace(plan, crew=replace(plan.crew, message="Another message")).code(GOLDEN_SUMMARY, notes) != code
    assert plan.code(GOLDEN_SUMMARY, ["changed validation note"]) != code
    for field in GOLDEN_SUMMARY:
        assert plan.code({key: value for key, value in GOLDEN_SUMMARY.items() if key != field}, notes) != code
    for field in GOLDEN_SUMMARY["seats"][0]:
        row = {key: value for key, value in GOLDEN_SUMMARY["seats"][0].items() if key != field}
        assert plan.code({**GOLDEN_SUMMARY, "seats": [row]}, notes) != code
    for repo in ("office", "crew"):
        content = getattr(plan, repo)
        for name, _ in content.files:
            changed = replace(content, files=tuple((leaf, b"changed" if leaf == name else data)
                                                   for leaf, data in content.files))
            assert replace(plan, **{repo: changed}).code(GOLDEN_SUMMARY, notes) != code


def test_equivalent_destination_spelling_keeps_the_same_v1_code(machine):
    code, _ = machine.preview()
    assert machine.preview({**machine.answers, "folder": "./ships/Endeavour"})[0] == code


@pytest.mark.parametrize("office_type", ["linked", "bad declaration"])
@pytest.mark.parametrize("file_type", ["invalid", "unreadable"])
def test_old_answer_failure_keeps_the_ordinary_office_error_first(machine, monkeypatch, capsys, office_type, file_type):
    if office_type == "linked":
        machine.office.symlink_to(machine.home / "absent")
    else:
        machine.office.mkdir()
        machine.office.joinpath("ship.toml").write_text("[invalid\n")
    bad_answers = machine.home / "invalid.json"
    bad_answers.write_text("{invalid")
    if file_type == "unreadable":
        bad_answers.chmod(0)
    read = Path.read_text

    def old_office_first(path, *args, **kwargs):
        if path == bad_answers:
            pytest.fail("the ordinary wizard must refuse the office before reading these answers")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", old_office_first)
    before = machine.snapshot()
    assert cli.main(["setup", "--answers", str(bad_answers)]) == 2
    err = capsys.readouterr().err
    expected = "the office must be a real folder" if office_type == "linked" else "not valid TOML"
    assert expected in err and machine.snapshot() == before
    if file_type == "unreadable":
        bad_answers.chmod(0o600)


@pytest.mark.parametrize("state", ["linked project", "linked workspace", "linked source", "unreadable companion",
                                  "wrong owner", "read only"])
def test_unsafe_preview_keeps_the_ordinary_proposal_without_a_code(machine, monkeypatch, state):
    if state == "linked project":
        alias = machine.home / "project-alias"
        alias.symlink_to(machine.project)
        machine.project = alias
    elif state == "linked workspace":
        alias = machine.home / "workspace-alias"
        alias.symlink_to(machine.work)
        machine.answers["workspace"] = str(alias)
    elif state in ("linked source", "unreadable companion"):
        path = machine.templates / "ships/office/README.md"
        if state == "linked source":
            other = machine.home / "template"
            path.rename(other)
            path.symlink_to(other)
        else:
            path.chmod(0)
    elif state == "wrong owner":
        owned = setup_save.owned_folder

        def another_owner(descriptor, folder):
            if folder == machine.project:
                raise setup_save.UnsupportedPlan("stand-in wrong owner")
            return owned(descriptor, folder)

        monkeypatch.setattr(setup_save, "owned_folder", another_owner)
    else:
        machine.crew.parent.chmod(0o555)
    rc, out, unchanged = machine.call(machine.answers)
    assert rc == 2 and unchanged and not machine.events
    assert "Runs on\n" in out.out and "missing answer accept" in out.err and "Proposal code:" not in out.out
