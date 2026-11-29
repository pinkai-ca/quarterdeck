"""The desk's raise on the operator's word, from a real pane: live process descent and a live pane, both read for real.

A synthetic tender (tests/unit/test_raise_design) and a private tmux server of the test's own (the tmux fixture). The
desk's launch record names a real pane's pid and that process's start time from /proc; the raise runs in that pane as
the desk would, and the same command run from another pane that only claims the desk's QD_SEAT and QD_SHIP is
refused. The private server stands in for the tender's own (raise_desk.server); the unit tests prove that the route
reads the tender's own socket. No crew starts: the child records the start instead.
"""
import json
import os
from pathlib import Path
import sys
import time

from quarterdeck import post, raise_desk, ship, trusted_files

from tests.unit.test_raise_design import project  # noqa: F401  (fixture)

SRC = Path(__file__).resolve().parents[2] / "src"
CHILD = '''
import json, os, sys, time
from pathlib import Path
from quarterdeck import cli, raise_desk, raise_ship, setup
from quarterdeck.ship import ShipError
from quarterdeck.tmux import Tmux
root, tender, out, socket, go = sys.argv[1:6]
while not os.path.exists(go):
    time.sleep(0.02)
started = []
setup.Operations.project_folder = lambda self: Path(root)
setup.Operations.up = lambda self, current: started.append(str(current.folder)) or ["synthetic crew up"]
raise_desk.server = lambda tender: Tmux(socket)
args = cli.build_parser().parse_args(["--ship", tender, "raise", "design-forum", "quillmere",
                                      "--pool", "claude=lanternfold-claude", "--commissioner", "orrery@lanternfold",
                                      "--tended-by", "lanternfold", "--on-operator-word"])
try:
    result = dict(ok=True, lines=raise_ship.run(args, interactive=False), started=started, pid=os.getpid())
except ShipError as error:
    result = dict(ok=False, error=str(error), started=started, pid=os.getpid())
open(out, "w").write(json.dumps(result))
'''


def start_of(pid: int) -> str:
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]


def record_launch(folder: Path, pane) -> str:
    """The desk's launch record for this live pane, as qd writes it; returns the start time it recorded."""
    path = trusted_files.path(folder / "runtime", "bellwether", trusted_files.LAUNCH)
    path.parent.mkdir(parents=True, exist_ok=True)
    start = start_of(pane.pid)
    path.write_text(json.dumps({"pane": pane.id, "pid": pane.pid, "start": start, "pool": "fake",
                                "at": "2026-11-29T12:00:00-07:00", "resume": None, "argv": ["fake"], "version": None}))
    return start


def open_child(tmux, root: Path, folder: Path, tmp_path: Path, label: str):
    script, out, go = tmp_path / "child.py", tmp_path / f"{label}.json", tmp_path / f"{label}.go"
    script.write_text(CHILD)
    command = [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(SRC)!r}); "
               f"exec(open({str(script)!r}).read())", str(root), str(folder), str(out), tmux.socket, str(go)]
    env = {"PYTHONNOUSERSITE": "1", "QD_SEAT": "bellwether", "QD_SHIP": str(folder),
           **{key: os.environ[key] for key in os.environ if key.startswith("GIT_")}}
    pane = tmux.new_window("desk-word", label, tmp_path, command, env=env)
    return pane, out, go


def finished(out: Path) -> dict:
    deadline = time.monotonic() + 60
    while not out.is_file():
        assert time.monotonic() < deadline, "the raise in the pane never finished"
        time.sleep(0.05)
    time.sleep(0.1)
    return json.loads(out.read_text())


def test_the_desk_raises_from_its_own_pane_and_a_pane_that_claims_its_name_is_refused(project, tmp_path, tmux):
    root, folder, calls = project
    tmux.new_session("desk-word")
    stranger, stranger_out, stranger_go = open_child(tmux, root, folder, tmp_path, "stranger")
    desk, desk_out, desk_go = open_child(tmux, root, folder, tmp_path, "desk")

    start = record_launch(folder, desk)  # the desk's launch is the second pane; the first only claims its name and ship
    stranger_go.touch()
    refused = finished(stranger_out)
    assert refused["ok"] is False and "does not descend from bellwether's recorded launch" in refused["error"], refused
    assert refused["started"] == [] and not (root / "ships" / "quillmere").exists()
    assert not (folder / "runtime" / "raise" / "quillmere").exists()

    desk_go.touch()
    raised = finished(desk_out)
    assert raised["ok"] is True, raised
    assert raised["started"] == [str(root / "ships" / "quillmere")]
    decision, = (folder / "runtime" / "raise" / "quillmere").glob("*.desk-*.json")
    saved = json.loads(decision.read_text())
    assert saved["launch"] == {"pane": desk.id, "pid": desk.pid, "start": start}
    assert saved["process"]["pid"] == raised["pid"] and saved["ancestry"][0][0] == raised["pid"]
    assert [desk.pid, start] in [entry[:2] for entry in saved["ancestry"]]
    assert not list((folder / "runtime" / "raise" / "quillmere").glob("*.answer-*.json"))
    told = [m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether" and m.kind == "order"]
    assert len(told) == 1 and "on the operator's word" in told[0].body
    assert any(raise_desk.BY in line for line in raised["lines"])
