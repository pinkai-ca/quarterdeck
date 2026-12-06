"""The desk's raise on the operator's word, from a real pane: live process descent and a live pane, both read for real.

A synthetic tender (tests/unit/test_raise_design) and a private tmux server of the test's own (the tmux fixture). The
desk's launch record names a real pane's pid and that process's start time from /proc; the raise runs in that pane as
the desk would, and the same command run from another pane that only claims the desk's QD_SEAT and QD_SHIP is
refused. The private server stands in for the tender's own (raise_desk.server); the unit tests prove that the route
reads the tender's own socket. No crew starts: the child records the start instead.

The last test lets the raise make its ordinary start: the whole ship's qd up, handed to the raised ship's installed
copy and run there as a process of its own, through qd's command boundary. Only the first install (which lays a copy
of this source), the provider programs and the service are stand-ins: the copy's qd records the start it was admitted
to make.
"""
import json
import os
from pathlib import Path
import sys
import time

import pytest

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
setup.Operations.up = lambda self, current, **start: started.append(str(current.folder)) or ["synthetic crew up"]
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


# The raised ship's installed qd: this source, with the provider programs and the service standing in.
ENTRY = '''
import json, os, sys
sys.path.insert(0, {src!r})
from quarterdeck import cli, raise_desk, seat, service, tended_access
from quarterdeck.tmux import Tmux
raise_desk.server = lambda tender: Tmux({socket!r})


def bring_up(ship, tmux):
    seen = dict(ship=str(ship.folder), caller=tended_access.caller(), python=sys.executable,
                environment={{name: os.environ.get(name) for name in ("QD_SEAT", "QD_SHIP", "TMUX", "QD_ACTOR",
                                                                   raise_desk.START_ENV)}})
    with open({starts!r}, "a") as stream:
        stream.write(json.dumps(seen) + "\\n")
    return ["synthetic crew up"]


seat.bring_up = bring_up
service.start = lambda ship, **kwargs: "synthetic service up"
sys.exit(cli.main(sys.argv[1:]))
'''

INSTALLED = '''
import json, os, subprocess, sys, time
from pathlib import Path
from quarterdeck import cli, install, raise_desk, raise_ship, setup
from quarterdeck.ship import ShipError
from quarterdeck.tmux import Tmux
root, tender, out, socket, go, entry, *words = sys.argv[1:]
while not os.path.exists(go):
    time.sleep(0.02)
setup.Operations.project_folder = lambda self: Path(root)
raise_desk.server = lambda tender: Tmux(socket)


def first_install(ship, *args, **kwargs):  # the copy an install leaves, laid without building one
    venv = ship.runtime / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").symlink_to(sys.executable)
    qd = venv / "bin" / "qd"
    qd.write_text(f"#!{venv}/bin/python -I\\n" + Path(entry).read_text())
    qd.chmod(0o755)
    laws = venv / "share" / "quarterdeck" / "standing-orders" / "laws.md"
    laws.parent.mkdir(parents=True)
    laws.write_text("- `example` synthetic law\\n")
    fact = dict(commit="1" * 40, ref="synthetic", at="2026-12-05T00:00:00+00:00", proof="good", have_laws=True)
    (ship.runtime / "installed.json").write_text(json.dumps(dict(format=1, current=fact, previous_copy=None,
                                                                 pending=None, last_failure=None)))
    return ["synthetic copy installed"]


install.upgrade = first_install
args = lambda: cli.build_parser().parse_args(["--ship", tender, "raise", *words, "--on-operator-word"])
results = []
for attempt in ("first", "resume"):
    try:
        results.append(dict(ok=True, lines=raise_ship.run(args(), interactive=False)))
    except ShipError as error:
        results.append(dict(ok=False, error=str(error)))
qd = Path(root) / "ships" / words[1] / "runtime" / "venv" / "bin" / "qd"
alone = subprocess.run([str(qd), "--ship", str(qd.parents[3]), "up"], capture_output=True, text=True)
open(out, "w").write(json.dumps(dict(results=results, pid=os.getpid(), alone=[alone.returncode, alone.stderr])))
'''

KINDS = {
    "design-forum": ["design-forum", "quillmere", "--pool", "claude=lanternfold-claude",
                     "--commissioner", "orrery@lanternfold", "--tended-by", "lanternfold"],
    "shuttle": ["shuttle", "errand", "--pool", "anthropic=lanternfold-claude", "--pool", "openai=codex",
                "--commissioner", "orrery@lanternfold", "--tended-by", "lanternfold"],
}


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_the_desks_raise_starts_its_crew_through_the_installed_copy_and_the_desk_alone_still_cannot(
        project, tmp_path, tmux, kind):
    root, folder, calls = project
    words = KINDS[kind]
    name = words[1]
    starts, entry = tmp_path / "starts.jsonl", tmp_path / "entry.py"
    entry.write_text(ENTRY.format(src=str(SRC), socket=tmux.socket, starts=str(starts)))
    tmux.new_session("desk-word")
    script, out, go = tmp_path / "installed.py", tmp_path / "installed.json", tmp_path / "installed.go"
    script.write_text(INSTALLED)
    command = [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(SRC)!r}); "
               f"exec(open({str(script)!r}).read())", str(root), str(folder), str(out), tmux.socket, str(go),
               str(entry), *words]
    env = {"PYTHONNOUSERSITE": "1", "QD_SEAT": "bellwether", "QD_SHIP": str(folder),
           **{key: os.environ[key] for key in os.environ if key.startswith("GIT_")}}
    desk = tmux.new_window("desk-word", "desk", tmp_path, command, env=env)
    record_launch(folder, desk)
    go.touch()
    done = finished(out)
    first, resume = done["results"]
    assert first["ok"] is True and resume["ok"] is True, done
    raised = root / "ships" / name
    assert "resuming without edits" in "\n".join(resume["lines"])
    for result in (first, resume):
        assert "synthetic crew up" in result["lines"] and result["lines"][-1] == f"Fleet address: {name}"
    seen = [json.loads(line) for line in starts.read_text().splitlines()]
    assert len(seen) == 2, "one start on the first raise and one on its matching resume, each in the copy"
    for start in seen:
        assert start["ship"] == str(raised) and start["caller"] == "bellwether@lanternfold"
        assert start["python"] == str(raised / "runtime" / "venv" / "bin" / "python"), "the installed copy started it"
        assert start["environment"] == {"QD_SEAT": None, "QD_SHIP": str(raised), "TMUX": None, "QD_ACTOR": None,
                                        raise_desk.START_ENV: None}
    kept = folder / "runtime" / "raise" / name
    decision, = kept.glob("*.desk-*.json")
    assert not list(kept.glob("*.start.json")), "the grant lasts only as long as the start"
    returncode, said = done["alone"]  # the desk's own qd up on the tended ship it just raised: refused as before
    assert returncode == 2 and "bellwether@lanternfold may call only these on a tended ship" in said, said
    assert len(starts.read_text().splitlines()) == 2
