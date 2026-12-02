"""One delivery to the generated drydock's worker, through a split redraw."""

import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import drill, input_receipt, post
from quarterdeck.door import Door
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.harness.synthetic_control import events
from quarterdeck.seat import Seat
from quarterdeck.service import Service
from tests import conftest
from tests.testrunner import report


RULE = "────────"
PARTIAL = f"{RULE}\n\n{RULE}\n"


@pytest.mark.parametrize("footer", ["", "fake claude · model fake-1 · effort medium · work",
                                    "fake claude · model fake-1 · effort medium · idle · que"])
def test_two_rules_without_a_complete_footer_do_not_prove_an_idle_box(footer):
    frame = FakeHarness().screen(PARTIAL + footer)
    assert frame.box is None and frame.working is None


def test_partial_final_frame_is_followed_by_the_complete_frame(tmp_path, private_socket_root, monkeypatch):
    local = tmp_path / "test-drill-captures"
    monkeypatch.setenv(drill.FAILURE_EVIDENCE_VARIABLE, str(local))
    original_read, original_submit = Seat.read_pane, Door.submit
    final = False
    reads = []
    seen = {}

    def submit(door, pane):
        nonlocal final
        final = True
        try:
            return original_submit(door, pane)
        finally:
            final = False

    def read_pane(seat):
        found = original_read(seat)
        if not final or seat.name != "worker-1" or found is None:
            return found
        pane, capture = found
        capture = PARTIAL if not reads else capture
        reads.append(seat.harness.screen(capture))
        return pane, capture

    def exercise(self):
        worker = Seat(self.ship, self.ship.seats["worker-1"], self.tmux)
        worker.up()
        assert drill.wait_for(lambda: Door(worker).reading().open, 10)
        service = Service(self.ship, self.tmux)
        order = self.store.new("order", "ship", worker.name, "drill: still open across a fresh start")
        with monkeypatch.context() as observations:
            observations.setattr(Door, "submit", submit)
            observations.setattr(Seat, "read_pane", read_pane)
            service._deliver(worker, order)
        assert len(reads) >= 2 and reads[0].working is None and reads[-1].box
        attempt, = self.attempts.for_message(order.id)
        assert attempt.result == "delivered", attempt.detail
        record = worker.record()
        assert record is not None
        forms = post.delivered_forms(order)
        assert input_receipt.confirmed(worker.harness, record, forms, attempt.receipt_since) == "delivered"
        matching = [entry["event"] for entry in events(worker.home) if entry["text"] in {f.strip() for f in forms}]
        assert matching == ["submitted", "accepted"]
        seen.update(record=record.name, attempt=attempt.path.name)
        self.check("retain synthetic delivery evidence", False, "exercise failure output")
        return self.checks

    monkeypatch.setattr(drill.Drill, "run", exercise)
    passed, lines = drill.run(None)
    assert not passed and any("exercise failure output" in line for line in lines)
    assert not list(tmp_path.glob("qd-drill-*"))

    scratch = tmp_path / "runner-scratch"
    results = tmp_path / "runner-results"
    (scratch / "evidence").mkdir(mode=0o700, parents=True)
    (results / "failures").mkdir(mode=0o700, parents=True)
    staging = scratch / "evidence" / "failed-drills"
    item = SimpleNamespace(nodeid="tests/integration/test_drill_fresh_frame.py::fixture",
                           funcargs={"local_drill_evidence": local})
    assert conftest.retain_drill_evidence(item, SimpleNamespace(when="call", failed=True),
                                          source="local_drill_evidence", destination=staging)
    scratch_fd = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY)
    results_fd = os.open(results, os.O_RDONLY | os.O_DIRECTORY)
    try:
        kept = report.write_drill_evidence(results_fd, scratch_fd)
    finally:
        os.close(scratch_fd)
        os.close(results_fd)
    assert kept and kept["files"] == 4
    archived = results / kept["folder"]
    attempt_path, = archived.glob(f"*/qd-drill-*/post/attempts/{seen['attempt']}")
    assert "exact payload in the record" in attempt_path.read_text()
    journal_path, = archived.glob("*/qd-drill-*/post/pending/worker-1/*.json")
    captures = json.loads(journal_path.read_text())["drill_box_captures"]
    assert all(entry["reading"] == "box visible" for entry in captures.values())
    assert all(any("[Pasted text" in row for row in entry["rows"]) for entry in captures.values())
    assert list(archived.rglob(seen["record"])) and list(archived.rglob("synthetic-events.jsonl"))
