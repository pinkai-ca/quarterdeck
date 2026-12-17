"""A failed drill-backed test keeps its drill's scratch for a screened upload; nothing else does.

The drill copies its scratch, bounded and without following a link, into the test's own folder before removing it
(drill.keep_evidence). Only a failed phase of a test that ran a drill moves that copy into the workflow's retention
folder (conftest.retain_drill_evidence). The workflow's collect step, taken verbatim from .github/workflows/ci.yml and run as
GitHub runs a step with no shell named, screens it with the fake-drill upload's own sign-in and credential checks
before the upload step may run. Credential-shaped bytes here are assembled at run time and exist only in tmp_path.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

from quarterdeck import drill
from tests import conftest

WORKFLOW = conftest.ROOT / ".github/workflows/ci.yml"
COLLECT = "Collect failed drill-backed test scratch"
UPLOAD = "Upload failed drill-backed test scratch"
FAKE_COLLECT = "Collect failed fake-harness drill evidence"
FAKE_UPLOAD = "Upload failed fake-harness drill runtime"
CONDITION = "failure() && steps.pytest.outcome == 'failure'"


def _scalar(text: str) -> str:
    """A plain or quoted one-line value as the workflow writes it, without a trailing comment."""
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text.split(" #", 1)[0].rstrip()


def steps() -> dict[str, dict]:
    """The ubuntu job's named steps, read with the standard library alone: each step's one-line keys, its nested env
    and with mappings, and its literal ``run: |`` block, kept verbatim and dedented as YAML keeps it."""
    lines = WORKFLOW.read_text().splitlines()
    start = lines.index("  ubuntu:")
    begin = next(i for i in range(start, len(lines)) if lines[i] == "    steps:") + 1
    found, step, mapping, block, i = [], None, None, None, begin
    while i < len(lines):
        line = lines[i]
        indent = len(line) - len(line.lstrip())
        if block is not None:
            if not line.strip() or indent > 8:
                block.append(line)
                i += 1
                continue
            while block and not block[-1].strip():
                block.pop()
            depth = min(len(text) - len(text.lstrip()) for text in block if text.strip())
            step["run"] = "\n".join(text[depth:] for text in block) + "\n"
            block = None
        if line.strip() and indent < 6:
            break
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if indent == 6 and stripped.startswith("- "):
            step, mapping = {}, None
            found.append(step)
            stripped, indent = stripped[2:], 8
        key, _, value = stripped.partition(":")
        if indent == 8:
            mapping = None
            if value.strip() == "|":
                block = []
            elif value.strip():
                step[key] = _scalar(value)
            else:
                mapping = step[key] = {}
        elif indent == 10 and mapping is not None:
            mapping[key] = _scalar(value)
        else:
            raise AssertionError(f"unexpected workflow line {i + 1}: {line!r}")
        i += 1
    if block is not None:
        while block and not block[-1].strip():
            block.pop()
        depth = min(len(text) - len(text.lstrip()) for text in block if text.strip())
        step["run"] = "\n".join(text[depth:] for text in block) + "\n"
    return {step["name"]: step for step in found if "name" in step}


def screening_lines(script: str) -> list[str]:
    """The sign-in names and credential pattern, as written in a step's script."""
    lines = script.splitlines()
    start = next(i for i, line in enumerate(lines) if line.lstrip().startswith("sign_in = {"))
    end = next(i for i in range(start, len(lines)) if lines[i].rstrip().endswith(", re.I"))
    return [line.strip() for line in lines[start:end + 2]]


def collect(tmp_path: Path, retained: Path) -> tuple[subprocess.CompletedProcess, str]:
    script = tmp_path / "collect.sh"
    script.write_text(steps()[COLLECT]["run"])
    output = tmp_path / "github-output"
    output.write_text("")
    env = {"PATH": os.environ["PATH"], "PYTHON": sys.executable, "RETAINED": str(retained),
           "GITHUB_OUTPUT": str(output), "HOME": str(tmp_path)}
    done = subprocess.run(["bash", "-e", str(script)], env=env, capture_output=True, text=True, timeout=60)
    return done, output.read_text()


def failed_test(retained: Path, name: str = "tests_integration_test_x.py__test_y-call") -> Path:
    scratch = retained / name / "qd-drill-abcd1234"
    (scratch / ".qd-disposable").mkdir(parents=True)
    (scratch / ".qd-disposable/timer.out").write_text("gate 41: starting the lifetime timer standalone\n"
                                                      "gate 41: the timer pid 42 exited with status 3\n")
    (scratch / "drydock/runtime").mkdir(parents=True)
    (scratch / "drydock/runtime/service.log").write_text("service started\n")
    return scratch


def credential_bytes() -> bytes:
    return ("token " + "gh" + "p_" + "A" * 30 + "\n").encode()


# -- the drill's copy --------------------------------------------------------------------


def test_the_drill_copies_its_scratch_regular_files_without_following_a_link(tmp_path, monkeypatch):
    root = tmp_path / "qd-drill-abcd1234"
    (root / ".qd-disposable").mkdir(parents=True)
    (root / ".qd-disposable/timer.out").write_text("lifetime timer: expired\n")
    (root / ".qd-disposable/timer.json").write_text('{"pid": 1}\n')
    (root / "drydock/runtime/logs").mkdir(parents=True)
    (root / "drydock/runtime/logs/service.log").write_text("a\n")
    outside = tmp_path / "outside-secret"
    outside.write_text("never copied\n")
    (root / "drydock/runtime/link").symlink_to(outside)
    (root / "drydock/linked-folder").symlink_to(tmp_path, target_is_directory=True)
    os.mkfifo(root / "drydock/runtime/fifo")
    (root / "drydock/runtime/large").write_bytes(b"x" * 64)
    monkeypatch.setattr(drill, "EVIDENCE_FILE_LIMIT", 32)
    kept = drill.keep_evidence(root, tmp_path / "evidence")
    assert kept == tmp_path / "evidence" / root.name
    copied = sorted(str(path.relative_to(kept)) for path in kept.rglob("*") if path.is_file())
    assert copied == [".qd-disposable/timer.json", ".qd-disposable/timer.out", "drydock/runtime/logs/service.log",
                      "evidence-skipped.txt"]
    assert not any(path.is_symlink() for path in kept.rglob("*"))
    skipped = (kept / "evidence-skipped.txt").read_text()
    assert "drydock/runtime/link: not a regular file" in skipped and "drydock/runtime/fifo: not a regular file" in skipped
    assert "drydock/runtime/large: more than 32 bytes, past the bound" in skipped
    assert "never copied" not in "".join(path.read_text() for path in kept.rglob("*") if path.is_file())


def scratch_root(tmp_path: Path) -> Path:
    root = tmp_path / "qd-drill-abcd1234"
    (root / ".qd-disposable").mkdir(parents=True)
    (root / ".qd-disposable/timer.out").write_text("gate 1: up\n")  # 11 bytes
    (root / "drydock").mkdir()
    return root


def test_the_bounds_hold_on_the_bytes_read_and_the_opened_file_is_judged(tmp_path, monkeypatch):
    """A file that grows after the walk saw it, one replaced before it is opened, and a hard link are each named and
    none of their content is kept; the total bound holds across files."""
    root = scratch_root(tmp_path)
    growing, replaced = root / "drydock/growing.log", root / "drydock/replaced.log"
    growing.write_bytes(b"g" * 10)
    replaced.write_bytes(b"old\n")
    (root / "drydock/one").write_bytes(b"1" * 20)
    os.link(root / "drydock/one", root / "drydock/twin")
    (root / "drydock/y-first").write_bytes(b"y" * 30)
    (root / "drydock/z-second").write_bytes(b"z" * 30)
    monkeypatch.setattr(drill, "EVIDENCE_FILE_LIMIT", 32)
    monkeypatch.setattr(drill, "EVIDENCE_TOTAL_LIMIT", 11 + 30 + 15)  # timer.out and y-first fit; z-second does not
    real_open = os.open

    def opening(path, *args, **kwargs):
        if Path(path) == growing:
            with open(growing, "ab") as more:
                more.write(b"G" * 40)  # grows between the walk's lstat and the read
        elif Path(path) == replaced:
            fresh = root / "drydock/fresh"
            fresh.write_bytes(b"new\n")
            os.replace(fresh, replaced)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", opening)
    kept = drill.keep_evidence(root, tmp_path / "evidence")
    monkeypatch.undo()
    copied = {str(path.relative_to(kept)): path.read_bytes() for path in kept.rglob("*") if path.is_file()}
    skipped = copied.pop("evidence-skipped.txt").decode()
    assert sorted(copied) == [".qd-disposable/timer.out", "drydock/y-first"], sorted(copied)
    assert "drydock/growing.log: more than 32 bytes, past the bound" in skipped
    assert "drydock/replaced.log: replaced while it was read" in skipped
    assert "drydock/one: 2 links" in skipped and "drydock/twin: 2 links" in skipped
    assert "drydock/z-second: more than 15 bytes, past the bound" in skipped
    assert sum(len(data) for data in copied.values()) == 11 + 30


class HeldServer:
    socket, held = "/nonexistent/socket", "a pane still answering"

    def __init__(self, close):
        self.close = close


def failing_drill(tmp_path, monkeypatch, close):
    root = scratch_root(tmp_path)
    folder = root / "drydock"
    ship = SimpleNamespace(folder=folder, sessions={})

    class Failing:
        def __init__(self, *args):
            pass

        def run(self):
            raise RuntimeError("the drill's own failure")

    monkeypatch.setattr(drill, "temporary_drydock", lambda: (ship, HeldServer(close), folder))
    monkeypatch.setattr(drill, "Drill", Failing)
    monkeypatch.setattr(drill.seatmod, "bring_down", lambda ship, tmux: None)
    monkeypatch.setattr(drill.scratch_teardown, "remove",
                        lambda folder, **kwargs: pytest.fail("removed despite a held close"))
    return root


def test_a_failed_private_close_still_leaves_the_scratch_copy_and_the_original_failure(tmp_path, monkeypatch,
                                                                                         drill_evidence):
    from quarterdeck.tmux import TmuxError

    def raising():
        raise TmuxError("the private server did not answer")

    for case, close, message in (("raised", raising, "did not answer"), ("held", lambda: False, "cleanup held")):
        case_path = tmp_path / case
        case_path.mkdir()
        root = failing_drill(case_path, monkeypatch, close)
        with pytest.raises(TmuxError, match=message) as failed:
            drill.run(None)
        assert isinstance(failed.value.__context__, RuntimeError), "the drill's own failure is kept beside it"
        kept = drill_evidence / root.name
        assert (kept / ".qd-disposable/timer.out").read_text().startswith("gate 1:")
        os.rename(kept, tmp_path / f"kept-{case}")


def test_every_test_gets_its_own_drill_folder(drill_evidence, tmp_path):
    assert os.environ[drill.EVIDENCE_VARIABLE] == str(drill_evidence) == str(tmp_path / "drill-evidence")


# -- what a failed test keeps --------------------------------------------------------------


def item_with(folder: Path) -> SimpleNamespace:
    return SimpleNamespace(nodeid="tests/integration/test_x.py::test_y[a/b]", funcargs={"drill_evidence": folder})


def test_only_a_failed_test_that_ran_a_drill_moves_its_copy(tmp_path, monkeypatch):
    retained = tmp_path / "retained"
    folder = tmp_path / "drill-evidence"
    (folder / "qd-drill-abcd1234/.qd-disposable").mkdir(parents=True)
    (folder / "qd-drill-abcd1234/.qd-disposable/timer.out").write_text("x\n")
    failed, passed = SimpleNamespace(failed=True, when="call"), SimpleNamespace(failed=False, when="call")
    monkeypatch.delenv(conftest.DRILL_RETAINED, raising=False)
    assert conftest.retain_drill_evidence(item_with(folder), failed) is None, "no retention folder: the local test tool"
    monkeypatch.setenv(conftest.DRILL_RETAINED, str(retained))
    assert conftest.retain_drill_evidence(item_with(folder), passed) is None and not retained.exists(), "a passing test"
    empty = tmp_path / "unrelated"
    empty.mkdir()
    assert conftest.retain_drill_evidence(item_with(empty), failed) is None and not retained.exists(), \
        "a failed test that ran no drill"
    assert conftest.retain_drill_evidence(SimpleNamespace(nodeid="t", funcargs={}), failed) is None
    target = conftest.retain_drill_evidence(item_with(folder), failed)
    assert target == retained / "tests_integration_test_x.py_test_y_a_b-call"
    assert (target / "qd-drill-abcd1234/.qd-disposable/timer.out").read_text() == "x\n" and not folder.exists()


# -- the workflow --------------------------------------------------------------------------


def test_the_workflow_uploads_only_after_the_test_step_fails_and_keeps_the_fake_drill_upload():
    named = steps()
    order = list(named)
    test_step = named["Unit, contract and integration tests"]
    assert test_step["id"] == "pytest"
    assert test_step["env"]["QD_CI_DRILL_EVIDENCE"] == named[COLLECT]["env"]["RETAINED"] \
        == "${{ runner.temp }}/qd-failed-drill-tests"
    assert order.index("Unit, contract and integration tests") + 1 == order.index(COLLECT) == order.index(UPLOAD) - 1
    assert named[COLLECT]["if"] == CONDITION and named[COLLECT]["id"] == "test_drill_evidence"
    assert named[UPLOAD]["if"] == CONDITION + " && steps.test_drill_evidence.outputs.archive != ''"
    assert named[UPLOAD]["with"] == {"name": "failed-drill-test-scratch-${{ matrix.python }}",
                                     "path": "${{ steps.test_drill_evidence.outputs.archive }}",
                                     "if-no-files-found": "error"}
    assert named[UPLOAD]["uses"] == named[FAKE_UPLOAD]["uses"]
    assert named[FAKE_COLLECT]["if"] == "failure() && steps.fake_drill.outcome == 'failure'"
    assert named[FAKE_UPLOAD]["if"] == ("failure() && steps.fake_drill.outcome == 'failure' && "
                                        "steps.drill_evidence.outputs.archive != ''")
    assert named[FAKE_UPLOAD]["with"]["name"] == "failed-fake-drill-runtime"
    assert screening_lines(named[COLLECT]["run"]) == screening_lines(named[FAKE_COLLECT]["run"]), \
        "the same sign-in names and credential pattern as the fake-drill upload"


def test_nothing_is_collected_when_no_failed_test_kept_a_scratch(tmp_path):
    done, output = collect(tmp_path, tmp_path / "retained")
    assert done.returncode == 0, done.stderr
    assert "nothing to upload" in done.stdout and output == ""
    (tmp_path / "retained").mkdir()
    done, output = collect(tmp_path, tmp_path / "retained")
    assert done.returncode == 0 and output == ""


def test_a_clean_retained_scratch_is_archived_and_its_timer_output_shown(tmp_path):
    retained = tmp_path / "retained"
    failed_test(retained)
    done, output = collect(tmp_path, retained)
    assert done.returncode == 0, done.stderr
    archive = Path(output.strip().removeprefix("archive="))
    assert archive == tmp_path / "failed-drill-test-scratch.tar.gz"
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert names and all(name.startswith("failed-drill-tests/") for name in names)
    assert "failed-drill-tests/tests_integration_test_x.py__test_y-call/qd-drill-abcd1234/.qd-disposable/timer.out" \
        in names
    assert "| gate 41: the timer pid 42 exited with status 3" in done.stdout


def test_a_retained_scratch_that_fails_the_screen_is_held(tmp_path):
    cases = {
        "credential-like content": lambda scratch: (scratch / "drydock/runtime/service.log").write_bytes(
            credential_bytes()),
        "sign-in or key file": lambda scratch: (scratch / "drydock/.credentials.json").write_text("{}\n"),
        "unexpected link": lambda scratch: (scratch / "drydock/link").symlink_to(tmp_path),
        "unexpected hard link": lambda scratch: os.link(scratch / "drydock/runtime/service.log",
                                                        scratch / "drydock/twin"),
    }
    for number, (reason, spoil) in enumerate(cases.items()):
        case = tmp_path / f"case-{number}"
        case.mkdir()
        retained = case / "retained"
        spoil(failed_test(retained))
        done, output = collect(case, retained)
        assert done.returncode == 0, done.stderr
        assert f"Failed drill-backed test upload held: {reason}" in done.stdout, (reason, done.stdout)
        assert output == "", "the upload step's condition stays false"
        assert credential_bytes().decode().split()[1] not in done.stdout


# -- end to end: a real pytest session, then the collect step ------------------------------

PROBE = '''
def keep(folder, name):
    scratch = folder / name / ".qd-disposable"
    scratch.mkdir(parents=True)
    (scratch / "timer.out").write_text(f"gate 1: kept by {name}\\n")


def test_failed_after_a_drill(drill_evidence):
    keep(drill_evidence, "qd-drill-failed1")
    assert False, "a drill-backed failure"


def test_passed_after_a_drill(drill_evidence):
    keep(drill_evidence, "qd-drill-passed1")


def test_failed_without_a_drill():
    assert False, "an unrelated failure"
'''


def test_a_real_session_keeps_only_the_failed_drill_backed_tests_scratch(tmp_path):
    """The checkout's own conftest, byte for byte, in a synthetic checkout: of a failed drill-backed test, a passing
    one and an unrelated failure, only the first is retained and uploaded; runs of only the others upload nothing."""
    from tests.integration import test_ci_socket_anchor as hosted

    folder = hosted.checkout(tmp_path)
    (folder / "tests/test_retention_probe.py").write_text(PROBE)
    try:
        for selection, failures in (("passed_after", 0), ("failed_without", 1), ("probe", 2)):
            retained = tmp_path / f"retained-{selection}"
            done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:xdist", "-k", selection,
                                   "tests/test_retention_probe.py"], cwd=folder, capture_output=True, text=True,
                                  env=hosted.environment(QD_CI_DRILL_EVIDENCE=str(retained)), timeout=120)
            output = done.stdout + done.stderr
            assert (done.returncode != 0) == bool(failures) and (f"{failures} failed" in output or not failures), \
                output[-2000:]
            step = tmp_path / f"step-{selection}"
            step.mkdir()
            collected, archive = collect(step, retained)
            assert collected.returncode == 0, collected.stderr
            if selection != "probe":
                assert not retained.exists() and archive == "", f"{selection}: nothing is kept or uploaded"
                assert "nothing to upload" in collected.stdout
                continue
            kept = sorted(path.name for path in retained.iterdir())
            assert kept == ["tests_test_retention_probe.py_test_failed_after_a_drill-call"], kept
            with tarfile.open(archive.strip().removeprefix("archive=")) as tar:
                names = tar.getnames()
            assert any(name.endswith("qd-drill-failed1/.qd-disposable/timer.out") for name in names)
            assert not any("passed1" in name for name in names)
            assert "| gate 1: kept by qd-drill-failed1" in collected.stdout
    finally:
        hosted.remove_short_root(folder)
