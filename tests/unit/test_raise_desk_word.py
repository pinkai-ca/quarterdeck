"""A review forum, or a shuttle its tender's desk proposes, raised by that desk on the operator's word, and every
refusal around that route.

Every ship here is synthetic, as in test_raise_design: a tender under a temporary project's ships/, its one desk in a
human session, invented pins, and no program started (the crew's start is a recorded fake). The desk's launch is this
test process itself: its launch record names this process's pid and its real start time from /proc, so the ancestry
read is the live one. Only the tender's tmux server is a stand-in here; tests/integration/test_raise_desk_pane.py
proves the same route from a real pane of a private server.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

from quarterdeck import post, raise_design, raise_desk, raise_notice, raise_ship, ship, standing, trusted_files
from quarterdeck.tmux import Pane

from .test_raise_design import (as_desk, as_person, draft_of, parse, project, replay,  # noqa: F401  (fixture)
                               stage_origin)
from .test_raise_shuttle_tender import parse as shuttle

WORD = "--on-operator-word"


def start_of(pid: int) -> str:
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]


def launch(folder: Path, seat: str = "bellwether", *, pid: int | None = None, start: str | None = "live",
           pane: str = "%7") -> Path:
    pid = os.getpid() if pid is None else pid
    data = {"pane": pane, "pid": pid, "at": "2026-11-29T12:00:00-07:00", "pool": "fake", "resume": None,
            "argv": ["fake"], "version": None}
    if start is not None:
        data["start"] = start_of(pid) if start == "live" else start
    path = trusted_files.path(folder / "runtime", seat, trusted_files.LAUNCH)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


class Server:
    """The tender's own server, standing in: the panes it holds, by id."""

    def __init__(self, panes: dict):
        self.panes, self.socket, self.asked = panes, "/dev/null", []

    def pane(self, pane_id):
        self.asked.append(pane_id)
        return self.panes.get(pane_id)


def a_pane(pid: int, *, dead=False, pane="%7") -> Pane:
    return Pane(pane, "office", "@1", pid, 80, 24, False, dead, None)


@pytest.fixture
def desk(project, monkeypatch):
    """The desk's live launch: this process, recorded, owning pane %7 of the tender's server."""
    root, folder, calls = project
    launch(folder)
    server = Server({"%7": a_pane(os.getpid())})
    monkeypatch.setattr(raise_desk, "server", lambda tender: server)
    as_desk(monkeypatch, folder)
    return root, folder, calls, server


def records(folder: Path) -> Path:
    return folder / "runtime" / "raise" / "quillmere"


def decisions(folder: Path) -> list[Path]:
    return sorted(records(folder).glob("*.desk-*.json"))


def answers(folder: Path) -> list[Path]:
    return sorted(records(folder).glob("*.answer-*.json"))


def told(folder: Path) -> list:
    return [m for m in post.Store(ship.load(folder).runtime).all() if m.to == "bellwether" and m.kind == "order"]


def word(folder: Path, *extra):
    return raise_ship.run(parse(WORD, *extra, ship_folder=folder), interactive=False)


def nothing_raised(root: Path, folder: Path, calls: list, *, written=False) -> None:
    assert calls == [] and not (root / "ships" / "quillmere").exists() and not told(folder)
    assert not decisions(folder) and not answers(folder)
    if not written:
        assert not records(folder).exists(), "a refused caller writes nothing, not even a request"
    assert not (records(folder).exists() and list(records(folder).glob("*.tmp"))), "no staged decision is left"


# -- the route itself -------------------------------------------------------------------------------------------


def test_the_desk_raises_on_the_operators_word_with_a_decision_of_its_own(desk):
    root, folder, calls, server = desk
    lines = word(folder)
    raised = ship.load(root / "ships" / "quillmere")
    assert calls == [raised] and lines[-1] == "Fleet address: quillmere"
    assert "claude pin claude-synthetic staged and verified" in lines
    decision, = decisions(folder)
    draft = draft_of(parse(), folder)
    assert decision.name == f"{draft.digest}.desk-00000001.json" and answers(folder) == []
    saved = json.loads(decision.read_text())
    assert set(saved) == {"format", "digest", "decision", "by", "basis", "desk", "launch", "process", "ancestry", "at"}
    assert (saved["digest"], saved["by"], saved["decision"], saved["desk"]) == (draft.digest, "desk", "raise",
                                                                                "bellwether@lanternfold")
    assert saved["launch"] == {"pane": "%7", "pid": os.getpid(), "start": start_of(os.getpid())}
    assert saved["at"].endswith("+00:00"), "UTC"
    assert [os.getpid(), start_of(os.getpid())] == saved["ancestry"][0][:2]
    assert any(f"raised by {raise_desk.BY}: recorded the desk's decision {decision}" == line for line in lines)
    assert server.asked and set(server.asked) == {"%7"}


def test_the_notice_names_the_desk_never_a_terminal_and_stays_until_the_desk_reports(desk):
    root, folder, calls, _ = desk
    word(folder)
    notice, = told(folder)
    decision, = decisions(folder)
    body = notice.body
    assert "raised by the desk bellwether@lanternfold on the operator's word" in body
    assert f"(decision record {decision})" in body and "terminal" not in body.replace("No terminal gave a yes", "")
    assert "Tell person in plain words that you raised it, before you report on this order" in body
    record, = (records(folder)).glob("notice-*.json")
    data = json.loads(record.read_text())
    assert data["raiser"] == "bellwether@lanternfold" and "terminal" not in data and data["decision"] == str(decision)
    store = post.Store(ship.load(folder).runtime)
    assert raise_notice.unseen(ship.load(folder).runtime, store) == [
        f"ship quillmere raised by the desk bellwether@lanternfold on the operator's word: "
        f"the desk tells the operator, then its report on {notice.short} clears this"]
    store.new("report", "bellwether", post.SHIP, "told the person in plain words", re=notice.id)
    assert raise_notice.unseen(ship.load(folder).runtime, post.Store(ship.load(folder).runtime)) == []


def test_a_matching_retry_reuses_the_decision_and_the_notice(desk):
    root, folder, calls, _ = desk
    word(folder)
    first, = decisions(folder)
    notice, = told(folder)
    again = word(folder)
    assert "resuming without edits" in "\n".join(again) and len(calls) == 2
    assert decisions(folder) == [first] and told(folder) == [notice]
    assert f"raised by {raise_desk.BY}: reusing the desk's decision {first}" in again
    assert f"the desk is told on {notice.id}" in "\n".join(again)


def test_a_fresh_raise_under_an_old_digest_takes_a_new_decision_on_a_new_proof(desk):
    root, folder, calls, _ = desk
    word(folder)
    first, = decisions(folder)
    subprocess.run(["rm", "-rf", str(root / "ships" / "quillmere")], check=True)  # the forum was taken down
    word(folder)
    assert [p.name.rsplit(".desk-", 1)[1] for p in decisions(folder)] == ["00000001.json", "00000002.json"]
    assert decisions(folder)[0] == first and len(told(folder)) == 2 and len(calls) == 2


def test_a_pin_that_cannot_stage_keeps_the_decision_for_the_same_folders_resume(desk, monkeypatch):
    root, folder, calls, _ = desk
    from quarterdeck import raise_design
    real = raise_design.stage
    monkeypatch.setattr(raise_design, "stage", lambda *a: (_ for _ in ()).throw(ship.ShipError("grok pin: staged copy "
                                                                                                "missing. No crew started")))
    with pytest.raises(ship.ShipError, match="No crew started"):
        word(folder)
    first, = decisions(folder)
    assert calls == [] and not told(folder) and (root / "ships" / "quillmere").is_dir()
    monkeypatch.setattr(raise_design, "stage", real)
    word(folder)
    assert decisions(folder) == [first] and len(calls) == 1 and len(told(folder)) == 1


# -- separate records (La'an 1) ---------------------------------------------------------------------------------


def test_a_desk_decision_never_approves_the_person_route_nor_the_desk_without_the_switch(desk, monkeypatch):
    root, folder, calls, _ = desk
    monkeypatch.setattr(raise_ship.raise_design, "stage", lambda *a: (_ for _ in ()).throw(ship.ShipError("held")))
    with pytest.raises(ship.ShipError, match="held"):
        word(folder)
    assert decisions(folder) and not answers(folder)
    subprocess.run(["rm", "-rf", str(root / "ships" / "quillmere")], check=True)
    pending = raise_ship.run(parse(ship_folder=folder), interactive=False)  # the desk, no switch
    assert "pending the person's answer" in pending[1] and calls == []
    as_person(monkeypatch)
    pending = raise_ship.run(parse(ship_folder=folder), interactive=False)  # the person, no answer given
    assert "pending the person's answer" in pending[1] and calls == [] and not answers(folder)


def test_a_persons_yes_never_stands_in_for_the_desks_live_proof(desk, monkeypatch):
    root, folder, calls, server = desk
    as_person(monkeypatch)
    raise_ship.run(parse("--accept", "no", ship_folder=folder), interactive=False)
    command = raise_ship.run(parse(ship_folder=folder), interactive=False)[-1]
    monkeypatch.setattr(raise_ship, "person_approval", lambda project: {"terminal": "/dev/pts/9", "notes": []})
    raise_ship.run(replay(command), interactive=False)  # the person's yes, recorded and raised
    assert len(answers(folder)) == 2 and len(calls) == 1
    as_desk(monkeypatch, folder)
    server.panes.clear()  # the desk's launch no longer owns its pane
    with pytest.raises(ship.ShipError, match="no longer owns a live pane"):
        word(folder)
    assert not decisions(folder) and len(calls) == 1
    server.panes["%7"] = a_pane(os.getpid())
    word(folder)  # proved: the desk writes its own decision beside the person's yes, never reading it
    assert len(decisions(folder)) == 1 and len(answers(folder)) == 2 and len(calls) == 2


# -- the narrow switch (La'an 2) --------------------------------------------------------------------------------


def test_review_kinds_are_registered_in_installed_code_alone():
    assert raise_ship.REVIEW_KINDS == frozenset({"design-forum"})


@pytest.mark.parametrize("kind", ["forum", "default"])
def test_the_switch_is_refused_for_every_unregistered_kind(project, monkeypatch, kind):
    from quarterdeck import cli
    root, folder, calls = project
    as_desk(monkeypatch, folder)
    args = cli.build_parser().parse_args(["--ship", str(folder), "raise", kind, "quillmere", WORD])
    with pytest.raises(ship.ShipError, match=f"{kind} keeps the yes from the person's own terminal") as refused:
        raise_ship.run(args, interactive=False)
    assert "(design-forum) and a shuttle its tender's desk proposes" in str(refused.value)
    assert calls == [] and not (root / "ships" / "quillmere").exists()
    assert not (folder / "runtime" / "raise").exists() and not (root / "office").exists()


@pytest.mark.parametrize("extra", [("--accept", "yes"), ("--accept", "no"), ("--approve", "0" * 64)])
def test_the_switch_never_goes_with_a_persons_answer(desk, extra):
    root, folder, calls, _ = desk
    with pytest.raises(ship.ShipError, match="never goes with --approve or --accept"):
        word(folder, *extra)
    nothing_raised(root, folder, calls)


def test_the_switch_needs_a_seat(desk, monkeypatch):
    root, folder, calls, _ = desk
    as_person(monkeypatch)
    with pytest.raises(ship.ShipError, match="QD_SEAT is absent"):
        word(folder)
    nothing_raised(root, folder, calls)


def test_another_seat_of_the_tender_is_refused(desk, monkeypatch):
    root, folder, calls, _ = desk
    launch(folder, "orrery")
    as_desk(monkeypatch, folder, seat="orrery")
    with pytest.raises(ship.ShipError, match="only bellwether, the desk of lanternfold"):
        word(folder)
    nothing_raised(root, folder, calls)


def test_a_paid_pool_is_refused_before_any_decision(desk):
    root, folder, calls, _ = desk
    with pytest.raises(ship.ShipError, match="paid by key"):
        raise_ship.run(parse(WORD, ship_folder=folder, mapping=("--pool", "claude=paid")), interactive=False)
    nothing_raised(root, folder, calls)


# -- a shuttle its tender's desk proposes --------------------------------------------------------------------------


def shuttle_word(folder: Path, *extra):
    return raise_ship.run(shuttle(WORD, *extra, ship_folder=folder), interactive=False)


def test_the_desk_raises_a_shuttle_it_proposes_on_the_operators_word(desk):
    root, folder, calls, server = desk
    request = shuttle(WORD, ship_folder=folder)
    assert raise_design.routes_to_tender(request)
    lines = shuttle_word(folder)
    raised = ship.load(root / "ships" / "errand")
    assert calls == [raised] and lines[-1] == "Fleet address: errand"
    assert raised.tended_by == "lanternfold" and "claude pin claude-synthetic staged and verified" in lines
    head = tomllib.loads(raised.file.read_text())["ship"]
    assert (head["raising_desk"], head["commissioner"]) == ("bellwether@lanternfold", "orrery@lanternfold")
    kept = folder / "runtime" / "raise" / "errand"
    draft = raise_ship.proposal(shuttle(ship_folder=folder), ship.load(folder))
    decision, = sorted(kept.glob("*.desk-*.json"))
    assert decision.name == f"{draft.digest}.desk-00000001.json" and not list(kept.glob("*.answer-*.json"))
    saved = json.loads(decision.read_text())
    assert (saved["digest"], saved["by"], saved["decision"], saved["desk"]) == (draft.digest, "desk", "raise",
                                                                                "bellwether@lanternfold")
    assert saved["launch"] == {"pane": "%7", "pid": os.getpid(), "start": start_of(os.getpid())}
    assert f"raised by {raise_desk.BY}: recorded the desk's decision {decision}" in lines
    notice, = told(folder)
    assert "raised by the desk bellwether@lanternfold on the operator's word" in notice.body
    assert f"(decision record {decision})" in notice.body
    assert server.asked and set(server.asked) == {"%7"}
    again = shuttle_word(folder)  # the same command resumes the matching shuttle on that decision
    assert "resuming without edits" in "\n".join(again) and len(calls) == 2
    assert sorted(kept.glob("*.desk-*.json")) == [decision] and told(folder) == [notice]
    assert f"raised by {raise_desk.BY}: reusing the desk's decision {decision}" in again


@pytest.mark.parametrize("caller", ["office-desk", "person-shell"])
def test_the_offices_shuttle_route_keeps_the_persons_yes(project, monkeypatch, caller):
    root, folder, calls = project
    owner = root / "office"
    owner.mkdir()
    text = (standing.project_dir() / "ships" / "office" / "ship.toml").read_text()
    text = ship.edit(text, "pools.codex", "provider", "openai")
    (owner / "ship.toml").write_text(ship.edit(text, "pools.codex", "home", "codex-home"))
    mapping = ("--pool", "anthropic=claude", "--pool", "openai=codex")
    if caller == "office-desk":
        as_desk(monkeypatch, owner, "desk")
        request = shuttle(WORD, commissioner=None, ship_folder=owner, mapping=mapping)
    else:
        as_person(monkeypatch)
        request = shuttle(WORD, commissioner=None, mapping=mapping)
    assert not raise_design.routes_to_tender(request)
    with pytest.raises(ship.ShipError, match="the office's shuttle keeps the yes from the person's own terminal"):
        raise_ship.run(request, interactive=False)
    assert calls == [] and not (root / "ships" / "errand").exists()
    assert not (owner / "runtime" / "raise").exists() and not (folder / "runtime" / "raise").exists()


# -- live proof from the program (La'an 3, Pike 2) --------------------------------------------------------------


@pytest.fixture
def stranger():
    """A live process of this user that is no ancestor of this one: another seat's program."""
    child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
    try:
        yield child.pid
    finally:
        child.kill()
        child.wait()


def test_another_seat_that_sets_the_desks_qd_seat_and_qd_ship_is_refused(desk, stranger):
    """The desk's launch is another process (the real desk); this caller only claims its name and ship."""
    root, folder, calls, server = desk
    launch(folder, pid=stranger)
    server.panes["%7"] = a_pane(stranger)
    with pytest.raises(ship.ShipError, match="does not descend from bellwether's recorded launch"):
        word(folder)
    nothing_raised(root, folder, calls)


def test_the_desks_tree_after_its_launch_changed_is_refused(desk, stranger):
    """This process was the desk's launch; the desk has since been relaunched as another process."""
    root, folder, calls, server = desk
    word(folder)
    assert len(calls) == 1
    launch(folder, pid=stranger, pane="%9")
    server.panes["%9"] = a_pane(stranger, pane="%9")
    with pytest.raises(ship.ShipError, match="does not descend from bellwether's recorded launch"):
        word(folder)
    assert len(calls) == 1 and len(decisions(folder)) == 1


def test_the_same_pid_at_another_start_is_another_launch(desk):
    root, folder, calls, _ = desk
    launch(folder, start=str(int(start_of(os.getpid())) + 1))
    with pytest.raises(ship.ShipError, match="does not descend from bellwether's recorded launch"):
        word(folder)
    nothing_raised(root, folder, calls)


@pytest.mark.parametrize("start", [None, "", "soon"])
def test_a_launch_record_without_a_readable_start_is_refused(desk, start):
    root, folder, calls, _ = desk
    launch(folder, start=start)
    with pytest.raises(ship.ShipError, match="no readable start time"):
        word(folder)
    nothing_raised(root, folder, calls)


def test_no_launch_record_is_refused(desk):
    root, folder, calls, _ = desk
    trusted_files.path(folder / "runtime", "bellwether", trusted_files.LAUNCH).unlink()
    with pytest.raises(ship.ShipError, match="bellwether has no recorded launch"):
        word(folder)
    nothing_raised(root, folder, calls)


def test_two_launch_records_matching_the_ancestry_are_refused(desk):
    root, folder, calls, _ = desk
    launch(folder, "orrery")  # another record naming the same process and start
    with pytest.raises(ship.ShipError, match="2 recorded launches match"):
        word(folder)
    nothing_raised(root, folder, calls)


def test_a_startless_record_whose_pid_is_in_the_ancestry_is_refused(desk):
    root, folder, calls, _ = desk
    other = root / "ships" / "harbor"
    other.mkdir()
    launch(other, "desk", pid=os.getppid(), start=None)
    with pytest.raises(ship.ShipError, match="without a readable start time has a pid in this process's ancestry"):
        word(folder)
    nothing_raised(root, folder, calls)


@pytest.mark.parametrize("pane", ["gone", "other pid", "dead"])
def test_a_launch_that_no_longer_owns_a_live_pane_is_refused(desk, pane):
    root, folder, calls, server = desk
    if pane == "gone":
        server.panes.clear()
    else:
        server.panes["%7"] = a_pane(os.getppid() if pane == "other pid" else os.getpid(), dead=pane == "dead")
    with pytest.raises(ship.ShipError, match="no longer owns a live pane on lanternfold's own tmux server"):
        word(folder)
    nothing_raised(root, folder, calls)


def test_the_tenders_server_is_its_own_socket_never_tmux(project, monkeypatch):
    root, folder, calls = project
    from quarterdeck.tmux import ship_socket
    monkeypatch.setenv("TMUX", "/tmp/elsewhere,1,0")
    monkeypatch.setenv("QD_TMUX_SOCKET", "/tmp/elsewhere")
    tender = ship.load(folder)
    own = raise_desk.server(tender)
    assert own.socket == str(ship_socket(tender)) and own.socket.startswith(str(folder / "runtime"))
    assert raise_desk._pane(tender, "%7") is None, "no server running under the tender's runtime: no pane"


def test_a_launch_that_changes_during_the_write_publishes_no_decision(desk, monkeypatch):
    root, folder, calls, _ = desk
    real, seen = raise_desk.prove, []

    def prove(tender, desk_name, project):
        proof = real(tender, desk_name, project)
        seen.append(proof)
        return proof if len(seen) < 3 else raise_desk.Proof(proof.desk, "%8", *proof.launch[1:], proof.process,
                                                            proof.ancestry)
    monkeypatch.setattr(raise_desk, "prove", prove)
    with pytest.raises(ship.ShipError, match="launch changed since it was proved"):
        word(folder)
    assert len(seen) == 3, "before any write, before the decision, and around its write"
    nothing_raised(root, folder, calls, written=True)


def test_authority_is_read_again_before_any_seat_starts(desk, monkeypatch):
    root, folder, calls, server = desk
    from quarterdeck import raise_design
    real = raise_design.stage

    def stage(*args):
        lines = real(*args)
        server.panes.clear()  # the desk's pane went away while its pins were staged
        return lines
    monkeypatch.setattr(raise_design, "stage", stage)
    with pytest.raises(ship.ShipError, match="no longer owns a live pane"):
        word(folder)
    assert calls == [] and not told(folder) and len(decisions(folder)) == 1


def test_the_tenders_bound_pins_are_verified_before_the_decision_is_recorded(desk):
    root, folder, calls, _ = desk
    origin = folder / "runtime" / "programs" / "grok-synthetic"
    origin.chmod(0o700)
    origin.write_bytes(b"#!/bin/sh\necho another program\n")
    origin.chmod(0o500)
    with pytest.raises(ship.ShipError, match="No decision recorded, no ship started"):
        word(folder)
    nothing_raised(root, folder, calls, written=True)
    stage_origin(folder)
    word(folder)
    assert len(decisions(folder)) == 1 and len(calls) == 1
