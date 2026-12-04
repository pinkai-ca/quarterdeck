"""One delivery to the generated drydock's worker, through a split redraw."""

import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import disposable_lease, drill, input_receipt, post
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
        disposable_lease.admit(self.ship, 'generated drill startup')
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


@pytest.mark.parametrize('case', ['expiry', 'another-check-failed', 'capture-error'])
def test_settlement_expiry_keeps_the_drills_earlier_evidence(
        case, tmp_path, private_socket_root, monkeypatch, drill_evidence):
    from quarterdeck import drill_settlement, pending
    from quarterdeck.harness.synthetic_record import ClaudeShape
    from quarterdeck.servicectl import append_log
    from quarterdeck.tmux import TmuxError

    local = tmp_path / 'local-expiry'
    monkeypatch.setenv(drill.FAILURE_EVIDENCE_VARIABLE, str(local))
    secret = 'synthetic text excluded from the snapshot'
    made = {}

    if case == 'capture-error':
        def fail_capture(*_args):
            made['capture_failed'] = True
            raise OSError('generated capture failure')

        monkeypatch.setattr(drill_settlement, 'capture', fail_capture)

    def exercise(self):
        runtime = self.ship.runtime
        assert drill_settlement.armed(runtime)
        worker = Seat(self.ship, self.ship.seats['worker-1'], self.tmux)
        blocker = self.store.new('report', 'captain', worker.name, f'prior drill work {secret}')
        order = self.store.new('order', 'ship', worker.name, 'still open across fresh')
        payload = post.typed([blocker])
        launch = post.now().isoformat()
        earlier_paths = []
        if case == 'another-check-failed':
            earlier = self.store.new('order', 'ship', worker.name, 'earlier matrix check')
            delivered = self.attempts.open(earlier, worker.name, '%1', 123, launch)
            self.attempts.close(delivered, 'delivered', 'generated matrix check delivery')
            earlier_paths.append(delivered.path)
            self.check('earlier matrix check', False, 'generated report missing after delivery')
        attempt = self.attempts.open(blocker, worker.name, '%1', 123, launch)
        self.attempts.close(attempt, 'blind', secret)
        writer = ClaudeShape(worker.home, self.ship.folder, 'generated-session', 'simulator')
        writer.begin(f'unrelated input {secret}', 'simulator', 'ordinary')
        proof = pending.Proof(runtime / 'post/pending' / worker.name / attempt.path.name, {})
        proof.save(seat=worker.name, message=blocker.id,
                   identity=dict(pane='%1', pid=123, launch=launch, harness='fake'),
                   at=attempt.at, since=attempt.at, payload=payload, phase='pasting', record=str(writer.path),
                   shown=None, attempts=[attempt.path.name], **{secret: 'unknown key'})

        def submit(_pane):
            raise TmuxError(secret)

        save = proof.save

        def save_until_outcome(**fields):
            if 'submit_raise' in fields:
                raise OSError('generated outcome write interruption')
            return save(**fields)

        door = SimpleNamespace(submit=submit)
        with monkeypatch.context() as patch:
            patch.setattr(proof, 'save', save_until_outcome)
            with pytest.raises(OSError, match='generated outcome write interruption'):
                pending._submit_from_box(door, proof, SimpleNamespace(id='%1'), SimpleNamespace(box=secret),
                                         at=post.now().isoformat(), saw=secret, runtime=runtime)
        append_log(runtime, 'error', step='looks', seat=worker.name, error=secret, trace=secret)
        append_log(runtime, 'error', step='reconcile', seat=worker.name, message=blocker.id,
                   error=f'ValueError({secret})')
        append_log(runtime, 'error', step='looks', seat='captain', error=f'PermissionError({secret})')
        append_log(runtime, drill_settlement.TRACE, seat=worker.name, message=order.id,
                   observed_at=post.now().isoformat(), stage='publish-outcome', outcome='returned')
        simulator = worker.home / 'synthetic-events.jsonl'
        with simulator.open('w') as stream:
            stream.write(json.dumps(dict(event='submitted', text=f'unrelated {secret}')) + '\n')
            stream.write('{"event":')  # partial writer row makes non-observation unknown
        clock = [0.0]
        self.settlement_clock = lambda: clock[0]
        self.settlement_guard = 4.0

        def expire(_notifications, duration):
            assert duration == drill.SETTLEMENT_FALLBACK
            clock[0] = self.settlement_guard
            return False

        def unexpected_fresh(_seat):
            pytest.fail('an active submission cannot start fresh')

        monkeypatch.setattr(drill.service_wait.Arrivals, 'wait', expire)
        monkeypatch.setattr(Seat, 'fresh', unexpected_fresh)
        fresh, detail = self.fresh_after_delivery(worker, order)
        assert fresh is None and 'expired after 4.0s (bound 4.0s)' in detail and 'submitting:' in detail
        self.check('expiry fixture', False, detail)
        made.update(proof=proof, writer=writer, runtime=runtime, payload=payload,
                    paths=[*earlier_paths, attempt.path, proof.path, writer.path, simulator])
        return self.checks

    def teardown(ship, _tmux):
        capture = ship.runtime / drill_settlement.SNAPSHOTS / 'worker-1.json'
        if case == 'capture-error':
            assert made['capture_failed'] and not capture.exists()
        else:
            assert capture.is_file(), 'capture must precede teardown'
        made['proof'].save(phase='delivered')
        writer = made['writer']
        writer.begin(made['payload'], 'simulator', 'ordinary')
        (made['runtime'] / 'log/service.jsonl').unlink()
        made['files'] = {path.relative_to(ship.runtime): path.read_bytes() for path in made['paths']}

    monkeypatch.setattr(drill.Drill, 'run', exercise)
    monkeypatch.setattr(drill.seatmod, 'bring_down', teardown)
    passed, lines = drill.run(None)
    assert not passed and any('expiry fixture' in line for line in lines)
    if case == 'another-check-failed':
        assert any('earlier matrix check' in line and 'generated report missing' in line for line in lines)
    assert not made['runtime'].exists()
    scratch_copy, = drill_evidence.iterdir()
    assert (scratch_copy / 'drydock' / 'ship.toml').is_file()
    for path, data in made['files'].items():
        assert (scratch_copy / 'drydock' / 'runtime' / path).read_bytes() == data

    scratch, results = tmp_path / 'runner-scratch', tmp_path / 'runner-results'
    (scratch / 'evidence').mkdir(mode=0o700, parents=True)
    staging = scratch / 'evidence' / 'failed-drills'
    (results / 'failures').mkdir(mode=0o700, parents=True)
    item = SimpleNamespace(nodeid='ordinary expiry fixture', funcargs={'local_drill_evidence': local})
    assert conftest.retain_drill_evidence(item, SimpleNamespace(when='call', failed=True),
                                          source='local_drill_evidence', destination=staging)
    scratch_fd = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY)
    results_fd = os.open(results, os.O_RDONLY | os.O_DIRECTORY)
    try:
        kept = report.write_drill_evidence(results_fd, scratch_fd)
    finally:
        os.close(scratch_fd)
        os.close(results_fd)
    assert kept and not kept.get('error') and not kept.get('limited')
    assert kept['folder'] == 'failures/drill'
    archived, = (results / kept['folder']).glob('*/qd-drill-*')
    assert not (archived / 'ship.toml').exists()
    for path, data in made['files'].items():
        assert (archived / path).read_bytes() == data
    snapshot = archived / drill_settlement.SNAPSHOTS / 'worker-1.json'
    if case == 'capture-error':
        assert not snapshot.exists()
        return
    text = snapshot.read_text()
    assert secret not in text and made['payload'] not in text and 'generated-session' not in text
    evidence = json.loads(text)
    assert evidence['delivery'] == 'earlier-delivery'
    assert evidence['elapsed_seconds'] == evidence['guard_seconds'] == 4.0
    assert evidence['journal']['phase'] == 'submitting'
    assert evidence['journal']['look']['outcome'] == 'submitting'
    assert evidence['attempts']['rows'][0]['result'] == 'blind'
    assert evidence['record']['status'] == 'read' and evidence['record']['receipts']['accepted'] == 'absent'
    assert evidence['record']['rows'][0]['message_keys'] == ['role', 'content']
    assert evidence['simulator']['status'] == 'partial' and evidence['simulator']['events']['submitted'] == 'unknown'
    assert [(row['stage'], row['outcome']) for row in evidence['service']['submit_steps']] == [
        ('reserve', 'started'), ('reserve', 'returned'), ('submit', 'started'), ('submit', 'raised'),
        ('publish-outcome', 'started'), ('publish-outcome', 'raised')]
    raised = evidence['service']['submit_steps'][3]
    assert raised['error_class'] == 'TmuxError' and raised['elapsed_ms'] >= 0
    assert evidence['service']['submit_steps'][-1]['error_class'] == 'OSError'
    assert [(row['stage'], row['scope'], row['error_class']) for row in evidence['service']['errors']] == [
        ('looks', 'seat', 'unknown'), ('reconcile', 'delivery', 'ValueError')]
