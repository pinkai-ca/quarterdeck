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

from quarterdeck import cli, doctor, setup, setup_proposal, setup_save, ship, standing
from quarterdeck.drill import Check
from quarterdeck.harness.capabilities import SuggestedValue


SAVE = {"accept": "yes", "check": "no", "start": "no"}
CODE_LINE = re.compile(r"^Proposal code: (v1:[0-9a-f]{64})$", re.MULTILINE)
OFFICE_FILES = ("ship.toml", "orders.md", "README.md", "roles/desk.md", ".gitignore")
CREW_FILES = ("ship.toml", "orders.md", ".gitignore")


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
    assert str(path) in out.err and "nothing was saved" in out.err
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

    class FailingOutput(io.StringIO):
        def write(self, value):
            needle = {"discovery": "stand-in discovery", "proposal": "Runs on", "code": "Proposal code:"}.get(phase)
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
