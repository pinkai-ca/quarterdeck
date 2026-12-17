"""Claude-owned proof of the CI socket hazard at a hosted-length checkout, inside this run's own scratch.

A synthetic Git checkout is made under tmp_path, at least as long as GitHub's default workspace. It
holds byte copies of this checkout's tests/__init__.py, tests/conftest.py, tests/testrun.py, tests/testrunner and
pyproject.toml, plus one synthetic test, so the real session guard runs while collection is limited by
what the checkout contains: pytest's own argv is never changed. The workflow's test step is taken verbatim from
.github/workflows/ci.yml and run as GitHub runs a step that sets no shell: `bash -e <script>`, with BASH_ENV
unset as it is on the runner. The stricter `--noprofile --norc -eo pipefail` is what GitHub uses only when a
step names `shell: bash`; this one does not.

The step installs the order plugin into the checkout's .venv before its pytest, so that .venv is a real private venv
of the checkout's own (private_venv), made from this run's interpreter. Its only way to this run's test tools is one
folder of read-only links: pytest-xdist and every distribution its installed metadata requires, each with its
metadata and its packages, and the package the session guard imports. The running environment's own site-packages is
not on its path, and nothing is written there. The order plugin it loads can only be its own copy.

With TMUX_TMPDIR unset, the checkout's sockets live in its project's short root under /tmp, whose length does not
depend on the checkout's: a hosted-length checkout runs there and leaves no container. A RUNNER_TEMP too long for
the guard is still refused. A short RUNNER_TEMP would need a folder outside the run's own scratch, which is not
allowed; that success path is left to the first private GitHub run.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import sysconfig

import pytest

from tests import conftest
from tests.testrunner import socket_roots

HOSTED = "/home/runner/work/quarterdeck/quarterdeck"  # GitHub's default workspace for this repository
STEP = "- name: Unit, contract and integration tests"
SYNTHETIC_TEST = "def test_synthetic_session_reaches_a_test():\n    pass\n"
DROPPED = ("TMUX_TMPDIR", "TMUX", "TMUX_PANE", "QD_SHIP", "QD_SEAT", "QD_TMUX_SOCKET", "RUNNER_TEMP",
           "BASH_ENV")  # bash -e reads BASH_ENV when it is set; the runner sets none
# A hosted runner has none of the test tool's variables: no run, no session records, no jail.
DROPPED_PREFIXES = ("TESTRUN",)
# What the private venv links to, from this run's interpreter: pytest-xdist and everything its installed metadata
# requires (pytest, and pytest's own requirements, pygments among them where that pytest requires it), and the package
# the session guard imports. Never the run's own site-packages as a whole, where its order plugin lies.
ROOTS = ("pytest-xdist",)
GUARD_PACKAGES = ("quarterdeck",)


def deepest(anchor: Path) -> int:
    return len(os.fsencode(anchor / (conftest.SESSION_PREFIX + "12345678") / "qs-12345678/qd-pt-12345678/s-replacement"))


def checkout(tmp_path: Path) -> Path:
    folder = tmp_path / "synthetic-hosted-length-checkout"
    folder.mkdir()
    # Its inner pytest takes memory storage of its own and makes no .testruns: name it to this test's teardown.
    conftest.synthetic_project(folder)
    conftest.git(folder, "init", "--quiet")
    (folder / "tests").mkdir()
    for name in ("__init__.py", "conftest.py", "testrun.py"):
        shutil.copyfile(conftest.ROOT / "tests" / name, folder / "tests" / name)
    shutil.copytree(conftest.ROOT / "tests/testrunner", folder / "tests/testrunner",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(conftest.ROOT / "pyproject.toml", folder / "pyproject.toml")
    (folder / "tests/test_synthetic_probe.py").write_text(SYNTHETIC_TEST)
    assert (folder / "tests/conftest.py").read_bytes() == (conftest.ROOT / "tests/conftest.py").read_bytes()
    assert len(os.fsencode(folder)) >= len(HOSTED)
    assert deepest(folder / ".testruns/s") + conftest.SOCKET_MARGIN > conftest.SOCKET_LIMIT, \
        "the synthetic checkout must be long enough that an anchor inside it could not fit"
    return folder


def private_venv(folder: Path) -> Path:
    """The checkout's own .venv, made from this run's interpreter; its site-packages, which the step installs into.
    Its path reaches this run's test tools through one folder of links, named one by one, and nothing else."""
    venv = folder / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, capture_output=True,
                   timeout=120, env=environment())
    purelib = Path(subprocess.run([str(venv / "bin/python"), "-I", "-c",
                                   "import sysconfig; print(sysconfig.get_path('purelib'))"],
                                  check=True, capture_output=True, text=True, timeout=60).stdout.strip())
    assert purelib.is_relative_to(venv) and purelib.is_dir()
    links = venv / "synthetic-links"
    links.mkdir()
    for distribution in requirement_closure(ROOTS):
        info = Path(distribution._path)  # its metadata: xdist's pytest11 entry point gives pytest its -n
        (links / info.name).symlink_to(info)
        linked = [link(links, name) for name in import_names(distribution)]
        assert any(linked), f"{info.name}: none of its packages can be found"
    for name in GUARD_PACKAGES:
        assert link(links, name), f"{name} cannot be found"
    assert not [path for path in links.iterdir() if path.name.startswith("qd_testrun")]
    (purelib / "synthetic-links.pth").write_text(f"{links}\n")
    return purelib


def requirement_closure(roots) -> list:
    """The installed distributions ROOTS need: their requirements, followed through each distribution's own metadata,
    with every environment marker evaluated here and no extras. A required distribution that is missing fails."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    found, queue, seen = [], list(roots), set()
    while queue:
        name = canonicalize_name(queue.pop(0))
        if name in seen:
            continue
        seen.add(name)
        distribution = importlib.metadata.distribution(name)
        found.append(distribution)
        for text in distribution.requires or []:
            requirement = Requirement(text)
            if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
                queue.append(requirement.name)
    return found


def import_names(distribution) -> list[str]:
    """A distribution's top-level import names: as it declares them, else from its file list, else its own name."""
    declared = distribution.read_text("top_level.txt")
    if declared:
        return declared.split()
    if distribution.files:
        tops = {file.parts[0] for file in distribution.files}
        return sorted(name.removesuffix(".py") for name in tops
                      if name not in ("..", "__pycache__") and not name.endswith((".dist-info", ".data", ".pth")))
    return [distribution.metadata["Name"].lower().replace("-", "_")]


def link(links: Path, name: str) -> bool:
    """Link the module or package NAME, where this run's interpreter finds it; False where it finds none."""
    spec = importlib.util.find_spec(name)
    if spec is None or not spec.origin:
        return False
    origin = Path(spec.origin)
    source = origin.parent if origin.name == "__init__.py" else origin
    if not (links / source.name).exists():
        (links / source.name).symlink_to(source)
    return True


def running_order_files() -> dict[str, bytes | None]:
    """This run's own installed order plugin and catalogue, if any: read only, to show nothing wrote to them."""
    purelib = Path(sysconfig.get_path("purelib"))
    return {name: (purelib / name).read_bytes() if (purelib / name).exists() else None
            for name in ("qd_testrun_order.py", "qd_testrun_order.json")}


def environment(**extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if key not in DROPPED and not key.startswith(DROPPED_PREFIXES)}
    env.update(extra)
    return env


def step_body() -> str:
    """The test step's run block, verbatim, from the candidate workflow."""
    lines = (conftest.ROOT / ".github/workflows/ci.yml").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == STEP)
    run = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "run: |")
    indent = len(lines[run]) - len(lines[run].lstrip()) + 2
    body = []
    for line in lines[run + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        body.append(line[indent:])
    assert not any(line.strip().startswith("shell:") for line in lines[start:run]), "GitHub's default shell is assumed"
    text = "\n".join(body).rstrip() + "\n"
    assert "python -m pytest" in text and "RUNNER_TEMP" in text and "TMUX_TMPDIR" in text
    assert "python -I tests/testrun.py install-order" in text
    return text


def short_root(folder: Path) -> Path:
    """The checkout's own short socket root under /tmp, named for its project."""
    return socket_roots.path(folder.resolve())


def remove_short_root(folder: Path) -> None:
    """Remove the short root this test's checkout caused, and only when it names that checkout."""
    root = short_root(folder)
    if root.is_symlink() or not root.is_dir():
        return
    try:
        record = json.loads((root / socket_roots.PROJECT).read_text())
    except (OSError, ValueError):
        return
    if record.get("project") == str(folder.resolve()):
        shutil.rmtree(root)


def test_a_hosted_length_checkout_runs_on_its_short_root_without_a_supplied_root(tmp_path):
    """With TMUX_TMPDIR unset, the session's sockets live in the project's short root, whatever the checkout's
    length; the session passes, and leaves the root private and its anchor empty."""
    folder = checkout(tmp_path)
    root = short_root(folder)
    assert not root.exists() and not root.is_symlink(), f"{root} is already there; this checkout is new"
    try:
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:xdist"], cwd=folder,
                              env=environment(), capture_output=True, text=True, timeout=120)
        output = done.stdout + done.stderr
        assert done.returncode == 0 and "1 passed" in output, output[-2000:]
        assert len(os.fsencode(root)) == len(os.fsencode(short_root(Path("/p")))), "the root's length is fixed"
        assert deepest(root / "s") + conftest.SOCKET_MARGIN <= conftest.SOCKET_LIMIT
        info = root.lstat()
        assert stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid()
        assert json.loads((root / socket_roots.PROJECT).read_text())["project"] == str(folder.resolve())
        anchor = root / "s"
        assert anchor.is_dir() and not anchor.is_symlink() and not any(anchor.iterdir()), \
            "the session leaves no socket container"
        assert not (folder / ".testruns/s").exists(), "no socket anchor in the long checkout itself"
    finally:
        remove_short_root(folder)


def test_the_workflow_step_on_a_too_long_runner_temp_fails_and_leaves_it_empty(tmp_path):
    """The candidate step itself, on a RUNNER_TEMP too long for the unchanged guard: nonzero, nothing retained.
    The refusal must name the step's own mktemp anchor under RUNNER_TEMP, the root the step supplies; the
    checkout's own short root, used only when none is supplied, is never the cause."""
    folder = checkout(tmp_path)
    purelib = private_venv(folder)
    running = running_order_files()
    runner_temp, done = run_step(tmp_path, folder)
    output = done.stdout + done.stderr
    assert done.returncode != 0 and "too long" in output, output[-2000:]
    named = set(re.findall(r"test socket anchor (/\S*) gives sockets", output))  # not the traceback's {parent}
    owned = re.compile(re.escape(str(runner_temp.resolve())) + r"/qs\.[A-Za-z0-9]{8}")
    assert len(named) == 1 and owned.fullmatch(next(iter(named))), \
        f"the refusal must name the step's own mktemp anchor under RUNNER_TEMP, not {sorted(named)}"
    assert "/.testruns/s gives sockets" not in output, "the checkout's own anchor must not be the refusal's cause"
    assert "Private CI socket anchor retained" not in output
    assert list(runner_temp.iterdir()) == [], "the step removes its own empty anchor and nothing else is left"
    # The step installed the checkout's own plugin and catalogue, exactly, into its own venv, and pytest loaded it there.
    assert "installed in " + str(purelib) in output and "Error importing plugin" not in output
    assert (purelib / "qd_testrun_order.py").read_bytes() == (folder / "tests/testrunner/order_plugin.py").read_bytes()
    assert (purelib / "qd_testrun_order.json").read_bytes() == (folder / "tests/testrunner/durations.json").read_bytes()
    assert loaded_plugin(folder) == purelib / "qd_testrun_order.py"
    assert running_order_files() == running, "nothing was written to this run's own environment"


def run_step(tmp_path: Path, folder: Path) -> tuple[Path, subprocess.CompletedProcess]:
    """The verbatim test step on a RUNNER_TEMP too long for the guard, so its pytest stops at the session fixture."""
    runner_temp = tmp_path / ("synthetic-runner-temp-" + "w" * 40)
    runner_temp.mkdir()
    assert deepest(runner_temp / "qs.XXXXXXXX") + conftest.SOCKET_MARGIN > conftest.SOCKET_LIMIT
    script = tmp_path / "synthetic-step.sh"
    script.write_text(step_body())
    done = subprocess.run(["bash", "-e", str(script)], cwd=folder,
                          env=environment(RUNNER_TEMP=str(runner_temp)), capture_output=True, text=True, timeout=180)
    return runner_temp, done


def loaded_plugin(folder: Path) -> Path:
    """Where the checkout's venv imports qd_testrun_order from, as pytest's -p does; no other copy is on its path."""
    probe = ("import json, sys, qd_testrun_order\n"
             "print(json.dumps({'file': qd_testrun_order.__file__, 'path': sys.path}))\n")
    done = subprocess.run([str(folder / ".venv/bin/python"), "-c", probe], cwd=folder, env=environment(),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    found = json.loads(done.stdout)
    file = Path(found["file"])
    others = [entry for entry in found["path"] if entry and Path(entry) != file.parent
              and (Path(entry) / "qd_testrun_order.py").exists()]
    assert not others, f"another order plugin is on the checkout venv's path: {others}"
    assert str(Path(sysconfig.get_path("purelib"))) not in found["path"], "this run's site-packages is not its path"
    return file


STALE_CATALOGUE = b'{"format": 1, "groups": {}, "workers": 8}\n'


@pytest.mark.parametrize("catalogue", [None, b"not json\n", b'{"format": 2, "groups": {}, "workers": 8}\n',
                                       b'{"format": 1, "groups": {"/etc/x.py": 1}, "workers": 8}\n'],
                         ids=["missing", "unreadable", "other-format", "bad-group"])
def test_the_workflow_step_refuses_a_bad_catalogue_before_pytest_even_beside_a_stale_install(tmp_path, catalogue):
    """A catalogue that cannot be read or checked stops the step at its install, before pytest starts and before
    the socket anchor exists, even when the venv already holds an order plugin and catalogue. Nothing is removed
    or written before the catalogue is checked, so the stale pair stays as it was, and pytest never reads it."""
    folder = checkout(tmp_path)
    purelib = private_venv(folder)
    stale_plugin = (folder / "tests/testrunner/order_plugin.py").read_bytes()
    (purelib / "qd_testrun_order.py").write_bytes(stale_plugin)
    (purelib / "qd_testrun_order.json").write_bytes(STALE_CATALOGUE)
    source = folder / "tests/testrunner/durations.json"
    if catalogue is None:
        source.unlink()
    else:
        source.write_bytes(catalogue)
    running = running_order_files()
    runner_temp, done = run_step(tmp_path, folder)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output[-2000:]
    assert "testrun: refused:" in output and f"{source}:" in output, output[-2000:]
    assert "too long" not in output and "INTERNALERROR" not in output, "pytest never started"
    assert not re.search(r" in [0-9.]+s\b", output), "no pytest summary: pytest never started"
    assert list(runner_temp.iterdir()) == [], "the step stopped before its socket anchor"
    assert (purelib / "qd_testrun_order.py").read_bytes() == stale_plugin
    assert (purelib / "qd_testrun_order.json").read_bytes() == STALE_CATALOGUE
    assert running_order_files() == running
