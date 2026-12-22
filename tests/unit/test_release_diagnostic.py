"""The one approved diagnostic observation of a spent candidate: every binding refuses on its own, the exact positive
case reserves durably once before its script and closes clean after it, the launch check is single-use and required,
a closure is held for each unproved part, a race reserves once, an interruption stays spent until reconciled and
after, status only reads, reconciliation removes nothing, and the ordinary gate and claim are untouched. Generated
files and stand-ins only: no program runs, no account is used and nothing is read from a real ship.
"""

from datetime import UTC, datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

from quarterdeck import copy_state, journal_generation, post, release_chain, release_diagnostic as rd
from quarterdeck import release_rehearsal as rr
from quarterdeck import ship as shipmod
from quarterdeck.post_message import Message

PROGRAM = 'generated'
CANDIDATE = 'c' * 64
COMMIT = 'a' * 40
PACKAGE = 'b' * 64
CLAIM_RUN = 'generated-run'
CLAIM_AT = '2026-12-20T22:21:58+00:00'
SETTLED = ('own', 'removed')
APPROVAL_ID = '-'.join(['ans', '20261222', '0900', 'approver', '0a0b0c'])  # built, so no id stands in the file
SCRIPT = '''
def observe(authorized):
    import os
    from quarterdeck import release_diagnostic as rd
    authorized.launch()
    reserved, closed = rd.reservation(authorized.origin, authorized.program, authorized.bundle.digest)
    seen = dict(reserved=os.path.lexists(reserved), closed=os.path.lexists(closed))
    return dict(left=dict(folders=0, listeners=0, processes=0, sockets=0), seen=seen)
'''


class Case:
    """A generated ship: its runtime, the spent claim and receipt, the candidate state, the store and the script."""

    def __init__(self, tmp_path: Path, monkeypatch):
        tmp_path = tmp_path.resolve()  # the script is named by a path with no link in it
        self.tmp, self.monkeypatch = tmp_path, monkeypatch
        self.project = tmp_path / 'project'
        self.folder = self.project / 'ships' / 'generated'
        self.folder.mkdir(parents=True)
        (self.folder / 'ship.toml').write_text('# generated\n')
        self.runtime = self.folder / 'runtime'
        self.runtime.mkdir()
        self.table = self.fresh = shipmod.ReleaseDiagnostic('approver', 'operator')
        self.origin = SimpleNamespace(runtime=self.runtime, folder=self.folder, file=self.folder / 'ship.toml',
                                      release_diagnostic=self.table)
        self.env = {'QD_SEAT': 'operator', 'QD_SHIP': str(self.folder)}
        evidence = self.runtime / rr.EVIDENCE / PROGRAM
        (evidence / 'attempts').mkdir(parents=True)
        (evidence / CLAIM_RUN).mkdir()
        self.claim = evidence / 'attempts' / f'{CANDIDATE}.json'
        self.claim.write_text(json.dumps(dict(run=CLAIM_RUN, at=CLAIM_AT)))
        self.receipt = evidence / CLAIM_RUN / 'measurement.json'
        self.write_receipt(dict(run=CLAIM_RUN, verdict='held', left=dict(folders=0, listeners=0, processes=0, sockets=0),
                                settled=dict(own=True, removed=True)))
        state = self.runtime / 'program-releases' / PROGRAM
        state.mkdir(parents=True)
        (state / 'state.json').write_text(json.dumps(dict(candidate=dict(bundle_digest=CANDIDATE))))
        notes = self.project / 'work' / 'notes-generated'
        notes.mkdir(parents=True)
        self.script = notes / 'observe.py'
        self.script.write_text(SCRIPT)
        now = datetime.now(UTC)
        self.start, self.end, self.at = now - timedelta(minutes=1), now + timedelta(minutes=60), now - timedelta(minutes=5)
        self.messages = {}
        self.sender, self.to, self.kind = 'approver', 'operator', 'answer'
        self.rechecks = []
        self.stand_ins()

    def write_receipt(self, value) -> None:
        self.receipt.write_text(json.dumps(value))

    def line(self, **changes) -> str:
        fields = dict(program=PROGRAM, candidate=CANDIDATE, claim=sha(self.claim), claim_bytes=size(self.claim),
                      claim_run=CLAIM_RUN, claim_at=CLAIM_AT, receipt=f'{CLAIM_RUN}/measurement.json',
                      receipt_sha256=sha(self.receipt), receipt_bytes=size(self.receipt), settled=','.join(SETTLED),
                      installed=f'{COMMIT}:{PACKAGE}', script=sha(self.script), start=int(self.start.timestamp()),
                      end=int(self.end.timestamp()))
        fields.update(changes)
        return (f"release-diagnostic program={fields['program']} candidate={fields['candidate']} "
                f"claim={fields['claim']} claim-bytes={fields['claim_bytes']} claim-run={fields['claim_run']} "
                f"claim-at={fields['claim_at']} receipt={fields['receipt']} receipt-sha256={fields['receipt_sha256']} "
                f"receipt-bytes={fields['receipt_bytes']} settled={fields['settled']} installed={fields['installed']} "
                f"script={fields['script']} from={fields['start']} until={fields['end']}")

    def approve(self, body: str | None = None, message_id: str = APPROVAL_ID) -> str:
        body = self.line() if body is None else body
        self.messages[message_id] = Message(message_id, self.kind, self.sender, self.to, self.at,
                                            'Approved, generated prose.\n' + body + '\n')
        return message_id

    def stand_ins(self) -> None:
        case, monkeypatch = self, self.monkeypatch

        class Store:
            def __init__(self, runtime):
                assert runtime == case.runtime

            def get(self, ref):
                found = [message for message in case.messages.values() if ref in (message.id, message.short)]
                if len(found) != 1:
                    raise shipmod.ShipError('generated: no such message')
                return found[0]
        monkeypatch.setattr(post, 'Store', Store)
        monkeypatch.setattr(rd, 'declaration', lambda origin: case.fresh)  # the ship file, read again
        import quarterdeck
        self.package = Path(quarterdeck.__file__).resolve().parent
        self.installed = dict(current=dict(commit=COMMIT, package_digest=PACKAGE), pending=None)
        self.recomputed, self.usable = PACKAGE, None
        monkeypatch.setattr(copy_state, 'read', lambda runtime: self.installed)
        monkeypatch.setattr(copy_state, 'current', lambda data: (data or {}).get('current'))
        monkeypatch.setattr(copy_state, 'usable', lambda root, fact: self.usable)
        monkeypatch.setattr(copy_state, 'package_digest', lambda package: self.recomputed)
        monkeypatch.setattr(journal_generation, '_package', lambda root: self.package)
        bundle = SimpleNamespace(digest=CANDIDATE, program=PROGRAM)
        monkeypatch.setattr(rr, 'bind_bundle', lambda origin, program, digest, rehearsal=None: bundle)
        monkeypatch.setattr(rr, 'recheck', lambda found: self.rechecks.append(found.digest))
        monkeypatch.setattr(rr, 'sweep_hold', lambda now=None, **_: None)
        monkeypatch.setattr(rr, '_pool_reading', lambda origin, rehearsal: 'valid')

    def run(self, message_id: str = APPROVAL_ID, **kwargs):
        kwargs.setdefault('env', self.env)
        return rd.run(self.origin, message_id, self.script, self.project, rehearsal=SimpleNamespace(), **kwargs)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def size(path: Path) -> int:
    return path.stat().st_size


@pytest.fixture
def case(tmp_path, monkeypatch):
    return Case(tmp_path, monkeypatch)


# -- the exact positive case ---------------------------------------------------------------------------------------

def test_the_approved_diagnostic_reserves_before_its_script_and_closes_after_it(case):
    case.approve()
    claim, receipt, fence = case.claim.read_bytes(), case.receipt.read_bytes(), rr.fence(case.origin)
    record = case.run()
    reserved, closed = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    held = json.loads(reserved.read_text())
    assert held['approval'] == APPROVAL_ID and held['operator'] == 'operator' and held['run'] == record['run']
    assert record['outcome'] == 'returned' and record['within_interval'] is True and record['fence_unchanged'] is True
    assert record['launch'] == 'passed' and record['verdict'] == 'clean' and record['reasons'] == []
    assert record['left'] == dict(folders=0, listeners=0, processes=0, sockets=0)
    assert json.loads(closed.read_text()) == record
    assert case.claim.read_bytes() == claim and case.receipt.read_bytes() == receipt, 'the spent run is untouched'
    assert rr.fence(case.origin) == fence, 'no release state, claim or declaration changed'
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'closed: returned, clean'


def test_the_script_sees_its_reservation_already_taken(case):
    case.approve()
    seen = {}

    def execute(code, path, authorized):
        seen.update(rd._execute(code, path, authorized)['seen'])
    case.run(execute=execute)
    assert seen == dict(reserved=True, closed=False)


def test_a_candidate_has_one_diagnostic_ever(case):
    case.approve()
    case.run()
    with pytest.raises(rr.Refused, match='never repeated'):
        case.run()


def test_the_script_runs_the_bytes_that_were_checked_not_a_later_rewrite(case):
    case.approve()

    def execute(code, path, authorized):
        path.write_text('def observe(authorized):\n    raise SystemExit("rewritten")\n')
        return rd._execute(code, path, authorized)
    assert case.run(execute=execute)['outcome'] == 'returned'


# -- the gate: LiveGate's own, with the reservation in place of the claim -----------------------------------------

def gate_case(case):
    case.approve()
    holder = {}

    def execute(code, path, authorized):
        result = rr.Result(authorized.run, PROGRAM, True)
        holder['gate'] = gate = authorized.gate(result)
        with pytest.raises(rr.Refused, match='one gate'):
            authorized.gate(result)
        gate.bind('candidate', authorized.bundle)
        with pytest.raises(rr.Refused, match='only after its one launch check passed'):
            gate.admit([CANDIDATE])
        authorized.launch()
        with pytest.raises(rr.Refused, match='launches once'):
            authorized.launch()
        gate.admit([CANDIDATE])
        with pytest.raises(rr.Refused, match='admits its launch once'):
            gate.admit([CANDIDATE])
        gate.take('tool')
        gate.take('plain')
        with pytest.raises(rr.Refused, match='one tool turn per version'):
            gate.take('tool')
        return dict(left=dict(folders=0, listeners=0, processes=0, sockets=0))
    return holder, case.run(execute=execute)


def test_the_gate_is_given_once_and_keeps_livegates_limits(case):
    holder, record = gate_case(case)
    assert record['gate'] is True and record['admitted'] is True and record['paid_turns'] == 2
    assert record['launch'] == 'passed' and record['verdict'] == 'clean'
    assert case.rechecks == [CANDIDATE], 'the bundle is checked again at the launch'
    assert json.loads(case.claim.read_text()) == dict(run=CLAIM_RUN, at=CLAIM_AT), 'the ordinary claim is not taken'


def test_the_gate_observes_only_the_approved_candidate(case):
    case.approve()

    def execute(code, path, authorized):
        gate = authorized.gate(rr.Result(authorized.run, PROGRAM, True))
        with pytest.raises(rr.Refused, match='only its approved candidate'):
            gate.bind('baseline', authorized.bundle)
        with pytest.raises(rr.Refused, match='only its approved candidate'):
            gate.bind('candidate', SimpleNamespace(digest='d' * 64))
    case.run(execute=execute)


def test_the_gate_refuses_a_result_that_is_not_this_runs(case):
    case.approve()

    def execute(code, path, authorized):
        with pytest.raises(rr.Refused, match="not this diagnostic's live run"):
            authorized.gate(rr.Result('another-run', PROGRAM, True))
    case.run(execute=execute)


@pytest.mark.parametrize('stage', ['launch', 'admit', 'input'])
def test_the_clock_is_read_again_at_the_launch_admission_and_each_paid_input(case, monkeypatch, stage):
    case.approve()

    def execute(code, path, authorized):
        gate = authorized.gate(rr.Result(authorized.run, PROGRAM, True))
        gate.bind('candidate', authorized.bundle)
        late = authorized.approval.end - rd.TEARDOWN_RESERVE + timedelta(seconds=1)
        if stage != 'launch':
            authorized.launch()
        if stage == 'input':
            gate.admit([CANDIDATE])
        monkeypatch.setattr(rd, 'clock', lambda found, at, now=None, real=rd.clock: real(found, at, late))
        with pytest.raises(rr.Refused, match=f'{stage}: too late'):
            {'launch': authorized.launch, 'admit': lambda: gate.admit([CANDIDATE]),
             'input': lambda: gate.take('tool')}[stage]()
        return dict(left=LEFT)
    record = case.run(execute=execute)
    assert record['verdict'] == ('held' if stage == 'launch' else 'clean')


def test_the_ordinary_gate_still_refuses_the_spent_candidate_after_a_diagnostic(case):
    case.approve()
    case.run()
    bundle = SimpleNamespace(digest=CANDIDATE)
    gate = rr.LiveGate(case.origin, SimpleNamespace(), rr.Result('ordinary-run', PROGRAM, True), bundle, None)
    gate.bind('candidate', bundle)
    with pytest.raises(rr.Refused, match='had its one live attempt'):
        gate.admit([CANDIDATE])


# -- every binding, refused on its own, before anything is reserved -------------------------------------------------

def refused(case, match, message_id=APPROVAL_ID, **kwargs):
    with pytest.raises(rr.Refused, match=match):
        case.run(message_id, **kwargs)
    reserved, closed = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    assert not os.path.lexists(reserved) and not os.path.lexists(closed), 'nothing reserved'


def test_without_the_table_the_route_is_off(case):
    case.approve()
    case.origin.release_diagnostic = None
    refused(case, 'route is off')


@pytest.mark.parametrize('env, match', [
    (dict(QD_SEAT='approver'), 'only the declared operator'),
    (dict(QD_SEAT='someone'), 'only the declared operator'),
    (dict(QD_SHIP='/generated/elsewhere'), "not this ship"),
    (dict(QD_SHIP=None), "not this ship"),
])
def test_only_the_declared_operator_on_this_ship(case, env, match):
    case.approve()
    changed = {key: value for key, value in {**case.env, **env}.items() if value is not None}
    refused(case, match, env=changed)


@pytest.mark.parametrize('attribute, value, match', [
    ('sender', 'operator', 'declared approver'),
    ('sender', 'someone', 'declared approver'),
    ('to', 'approver', 'declared approver'),
    ('kind', 'report', 'declared approver'),
    ('kind', 'question', 'declared approver'),
])
def test_the_approval_comes_from_the_approver_to_the_operator(case, attribute, value, match):
    setattr(case, attribute, value)
    case.approve()
    refused(case, match)


def test_the_approval_is_named_by_its_exact_full_id(case):
    case.approve()
    refused(case, 'exact full message id', message_id='-'.join(['ans', '0a0b0c']))
    refused(case, 'not in the ship', message_id='-'.join(['ans', '20261222', '0900', 'approver', 'ffffff']))


def test_the_approval_was_given_before_its_interval(case):
    case.at = case.start + timedelta(seconds=1)
    case.approve()
    refused(case, 'before its interval began')


@pytest.mark.parametrize('body, match', [
    ('', 'holds 0 release-diagnostic lines'),
    ('release-diagnostic program=generated', 'fixed form'),
])
def test_the_approval_holds_exactly_one_line_of_the_fixed_form(case, body, match):
    case.approve(body)
    refused(case, match)


def test_two_binding_lines_refuse(case):
    case.approve(case.line() + '\n' + case.line())
    refused(case, 'holds 2 release-diagnostic lines')


@pytest.mark.parametrize('changes, match', [
    (dict(receipt='other-run/measurement.json'), "not lie in the spent claim's run"),
    (dict(settled='own,own'), 'settled key twice'),
    (dict(candidate='C' * 64), 'fixed form'),
    (dict(claim_bytes=0), 'fixed form'),
    (dict(claim_at='2026-12-20T22:21:58Z'), 'fixed form'),
    (dict(installed=f'{COMMIT}{PACKAGE}'), 'fixed form'),
])
def test_a_malformed_binding_refuses(case, changes, match):
    case.approve(case.line(**changes))
    refused(case, match)


@pytest.mark.parametrize('length', [timedelta(0), rd.MAX_INTERVAL + timedelta(seconds=1)])
def test_the_interval_is_positive_and_bounded(case, length):
    case.end = case.start + length
    case.approve()
    refused(case, 'interval must be positive and at most')


def test_the_interval_has_begun_and_leaves_the_teardown_reserve(case):
    case.start, case.at = datetime.now(UTC) + timedelta(minutes=5), datetime.now(UTC)
    case.end = case.start + timedelta(minutes=30)
    case.approve()
    refused(case, 'has not begun')
    case.start, case.at = datetime.now(UTC) - timedelta(minutes=20), datetime.now(UTC) - timedelta(minutes=30)
    case.end = datetime.now(UTC) + rd.TEARDOWN_RESERVE - timedelta(seconds=30)
    case.approve()
    refused(case, 'reservation: too late')


@pytest.mark.parametrize('change, match', [
    (lambda case: case.installed.update(pending={'commit': COMMIT}), 'install pending'),
    (lambda case: case.installed.pop('pending'), 'install pending'),
    (lambda case: case.installed['current'].update(commit='e' * 40), 'not the one the approval names'),
    (lambda case: case.installed['current'].update(package_digest='e' * 64), 'not the one the approval names'),
    (lambda case: setattr(case, 'recomputed', 'e' * 64), "bytes are not the approved"),
    (lambda case: setattr(case, 'usable', 'copy directory is missing'), "bytes are not the approved"),
    (lambda case: setattr(case, 'package', case.tmp), 'only from the installed copy'),
])
def test_the_running_code_is_the_approved_installed_copy(case, change, match):
    case.approve()
    change(case)
    refused(case, match)


def test_the_claim_must_be_spent_exactly_as_approved(case):
    line = case.line()
    case.claim.unlink()
    case.approve(line)
    refused(case, 'spent claim is missing')


@pytest.mark.parametrize('value, match', [
    (dict(run='other-run', at=CLAIM_AT), "run or time is not the approved"),
    (dict(run=CLAIM_RUN, at='2026-12-20T22:21:59+00:00'), "run or time is not the approved"),
])
def test_the_claims_run_and_time_are_the_approved_ones(case, value, match):
    case.claim.write_text(json.dumps(value))
    case.approve()
    refused(case, match)


def test_the_claims_bytes_are_pinned(case):
    line = case.line()
    case.claim.write_text(json.dumps(dict(run=CLAIM_RUN, at=CLAIM_AT)) + ' ')
    case.approve(line)
    refused(case, 'spent claim is not the approved bytes')


def test_a_linked_claim_refuses(case):
    line = case.line()
    target = case.tmp / 'elsewhere.json'
    target.write_bytes(case.claim.read_bytes())
    case.claim.unlink()
    case.claim.symlink_to(target)
    case.approve(line)
    refused(case, 'missing or not a plain file')


LEFT = dict(folders=0, listeners=0, processes=0, sockets=0)


@pytest.mark.parametrize('receipt, match', [
    (dict(run=CLAIM_RUN, verdict='held', held='oversized'), 'four left counts'),
    (dict(run='other-run', left=LEFT, settled=dict(own=True, removed=True)), "not the spent run's"),
    (dict(run=CLAIM_RUN, left={**LEFT, 'sockets': 1}, settled=dict(own=True, removed=True)), 'four left counts'),
    (dict(run=CLAIM_RUN, left={**LEFT, 'sockets': True}, settled=dict(own=True, removed=True)), 'four left counts'),
    (dict(run=CLAIM_RUN, left={**LEFT, 'sockets': 0.0}, settled=dict(own=True, removed=True)), 'four left counts'),
    (dict(run=CLAIM_RUN, left=dict(folders=0, listeners=0, processes=0), settled=dict(own=True, removed=True)),
     'four left counts'),
    (dict(run=CLAIM_RUN, left={**LEFT, 'other': 0}, settled=dict(own=True, removed=True)), 'four left counts'),
    (dict(run=CLAIM_RUN, left=LEFT, settled=dict(own=True)), 'settled keys'),
    (dict(run=CLAIM_RUN, left=LEFT, settled=dict(own=True, removed=True, more=True)), 'settled keys'),
    (dict(run=CLAIM_RUN, left=LEFT, settled=dict(own=True, removed=1)), 'settled keys'),
    (dict(run=CLAIM_RUN, left=LEFT, settled=dict(own=True, removed=False)), 'settled keys'),
    (dict(run=CLAIM_RUN, verdict='complete'), 'four left counts'),
])
def test_the_receipt_shows_closed_cleanup_itself_never_by_its_verdict(case, receipt, match):
    case.write_receipt(receipt)
    case.approve()
    refused(case, match)


def test_the_receipts_bytes_are_pinned(case):
    line = case.line()
    case.write_receipt(dict(run=CLAIM_RUN, left=LEFT, settled=dict(removed=True, own=True)))
    case.approve(line)
    refused(case, 'receipt is not the approved bytes')


def test_a_missing_receipt_refuses(case):
    line = case.line()
    case.receipt.unlink()
    case.approve(line)
    refused(case, 'receipt is missing')


def test_a_superseded_candidate_refuses(case):
    case.approve()
    state = case.runtime / 'program-releases' / PROGRAM / 'state.json'
    state.write_text(json.dumps(dict(candidate=dict(bundle_digest='d' * 64))))
    refused(case, 'no longer the current one')
    state.write_text('not json')
    refused(case, 'cannot be read')


def test_a_bundle_that_no_longer_verifies_refuses(case, monkeypatch):
    case.approve()

    def bind(origin, program, digest, rehearsal=None):
        raise rr.Refused('generated: the bundle does not verify')
    monkeypatch.setattr(rr, 'bind_bundle', bind)
    refused(case, 'does not verify')


def test_the_script_is_exactly_the_reviewed_bytes(case):
    case.approve()
    case.script.write_text(SCRIPT + '\n# changed\n')
    refused(case, 'script is not the approved bytes')


def test_the_script_lies_outside_every_worktree_and_the_framework(case):
    worktree = case.project / 'work' / 'generated-worktree'
    worktree.mkdir(parents=True)
    (worktree / '.git').write_text('gitdir: generated\n')
    inside = worktree / 'observe.py'
    inside.write_text(SCRIPT)
    case.script = inside
    case.approve()
    refused(case, 'inside a worktree')
    framework = case.project / 'src' / 'observe.py'
    framework.parent.mkdir()
    framework.write_text(SCRIPT)
    case.script = framework
    case.approve()
    refused(case, "framework's own tree")


def test_the_script_is_named_by_a_plain_absolute_path(case):
    case.approve()
    link = case.tmp / 'link.py'
    link.symlink_to(case.script)
    case.script = link
    refused(case, 'no link in it')


# -- contention and interruption ------------------------------------------------------------------------------------

def test_an_active_diagnostic_holds_the_lock_and_a_second_is_refused(case):
    case.approve()
    fd = rd.locked(rd.prepared(case.origin, PROGRAM))
    try:
        refused(case, 'is active')
    finally:
        os.close(fd)


def test_two_racing_operators_reserve_once(case):
    case.approve()
    inside, release = threading.Event(), threading.Event()
    outcomes = []

    def execute(code, path, authorized):
        inside.set()
        release.wait(10)
        return dict(left=LEFT)

    def attempt():
        try:
            outcomes.append(case.run(execute=execute)['outcome'])
        except rr.Refused as error:
            outcomes.append(str(error))
    first = threading.Thread(target=attempt)
    first.start()
    assert inside.wait(10)
    attempt()  # the second, while the first holds the lock
    release.set()
    first.join(10)
    assert sorted(outcomes) == ['a diagnostic of this program is active', 'returned']
    attempt()  # and after it, the candidate's one diagnostic is spent
    assert outcomes[-1] == 'this candidate has had its one diagnostic; it is never repeated'


def test_an_exception_in_the_script_is_closed_and_spent(case):
    case.approve()

    def execute(code, path, authorized):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        case.run(execute=execute)
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'closed: raised, held'
    refused_again = pytest.raises(rr.Refused, match='never repeated')
    with refused_again:
        case.run()


def test_a_killed_run_stays_spent_until_reconciled_and_after(case, tmp_path, monkeypatch):
    case.approve()
    real = rd._publish

    def publish(path, value, identity, *args):  # the process ends inside its script: it never closes
        if path.name.endswith('.closed.json'):
            raise KeyboardInterrupt
        real(path, value, identity, *args)
    monkeypatch.setattr(rd, '_publish', publish)
    with pytest.raises(KeyboardInterrupt):
        case.run()
    monkeypatch.setattr(rd, '_publish', real)
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'interrupted: spent, needs reconciliation'
    with pytest.raises(rr.Refused, match='never repeated'):
        case.run()
    record = rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    assert record['outcome'] == 'interrupted' and record['verdict'] == 'held'
    assert record['processes'] == 'unproved' and record['listeners'] == 'unproved', 'never asserted without proof'
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'closed: interrupted, held'
    reserved, _ = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    assert reserved.is_file(), 'the spend is never cleared'
    with pytest.raises(rr.Refused, match='never repeated'):
        case.run()


def interrupted(case):
    """A positively identified reservation with no closed record, as a killed run leaves one."""
    reserved, _ = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    rd.prepared(case.origin, PROGRAM)
    rd._publish(reserved, dict(approval=APPROVAL_ID, operator='operator', run='diagnostic-' + '0' * 12,
                               reserved_at='2026-12-22T17:00:00+00:00', line='e' * 64), None, rd.RESERVATION_BYTES)
    return reserved


def test_reconciliation_never_runs_beside_an_active_diagnostic_or_rehearsal(case, tmp_path):
    interrupted(case)
    fd = rd.locked(rd.prepared(case.origin, PROGRAM))
    try:
        with pytest.raises(rr.Refused, match='is active'):
            rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    finally:
        os.close(fd)
    root = rr.disposable_root(tmp_path / 'tmp')
    held = os.open(root / '.lock', os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(rr.Refused, match='another rehearsal owns'):
            rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    finally:
        os.close(held)
    _, closed = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    assert not os.path.lexists(closed), 'nothing was closed'


def test_reconciliation_removes_nothing_and_proves_nothing_it_did_not_see(case, tmp_path):
    interrupted(case)
    root = rr.disposable_root(tmp_path / 'tmp')
    other = root / f'{rr.LIVE_PREFIX}unrelated'
    (other / 'home').mkdir(parents=True)
    record = rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    assert other.is_dir() and (other / 'home').is_dir(), 'unrelated work is left as it is'
    assert record['disposables_present'] == 1 and record['verdict'] == 'held'
    assert record['processes'] == 'unproved' and record['listeners'] == 'unproved'


def test_reconciliation_is_the_operators_and_only_for_an_identified_interrupted_one(case, tmp_path):
    with pytest.raises(rr.Refused, match='no interrupted diagnostic'):
        rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    reserved = interrupted(case)
    with pytest.raises(rr.Refused, match='only the declared operator'):
        rd.reconcile(case.origin, PROGRAM, CANDIDATE, env={**case.env, 'QD_SEAT': 'approver'}, base=tmp_path / 'tmp')
    case.fresh = shipmod.ReleaseDiagnostic('approver', 'someone')  # the ship file as it reads now
    with pytest.raises(rr.Refused, match='only the declared operator'):
        rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    case.fresh = case.table
    rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    with pytest.raises(rr.Refused, match='no positively identified'):
        rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    assert reserved.is_file(), 'the spend stays'


@pytest.mark.parametrize('written', [b'', b'{}', b'not json', b'{"run": "diagnostic-000000000000"}'])
def test_a_partial_reservation_stays_spent_and_is_never_reconciled(case, tmp_path, written):
    case.approve()
    reserved, closed = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    rd.prepared(case.origin, PROGRAM)
    reserved.write_bytes(written)
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'uncertain: spent'
    with pytest.raises(rr.Refused, match='no positively identified'):
        rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    with pytest.raises(rr.Refused, match='never repeated'):
        case.run()
    assert not os.path.lexists(closed)


def test_a_reservation_that_is_no_plain_file_is_read_without_blocking(case, tmp_path):
    case.approve()
    reserved, _ = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    rd.prepared(case.origin, PROGRAM)
    os.mkfifo(reserved)
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'uncertain: spent'
    with pytest.raises(rr.Refused, match='no positively identified'):
        rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')


def test_status_only_reads(case):
    where = rd.reservation(case.origin, PROGRAM, CANDIDATE)[0].parent
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'none'
    assert not os.path.lexists(where), 'status makes nothing'


@pytest.mark.parametrize('program, candidate', [
    ('../generated', CANDIDATE), ('Generated', CANDIDATE), ('', CANDIDATE),
    (PROGRAM, 'c' * 63), (PROGRAM, 'C' * 64), (PROGRAM, '../' + 'c' * 61),
])
def test_status_and_reconcile_check_their_labels_before_any_filesystem_use(case, tmp_path, program, candidate):
    runtime = sorted(str(path) for path in case.runtime.rglob('*'))
    with pytest.raises(rr.Refused, match='by its label|full bundle digest'):
        rd.status(case.origin, program, candidate)
    with pytest.raises(rr.Refused, match='by its label|full bundle digest'):
        rd.reconcile(case.origin, program, candidate, env=case.env, base=tmp_path / 'tmp')
    assert sorted(str(path) for path in case.runtime.rglob('*')) == runtime


# -- durability, the fresh declaration and the clock's last readings -----------------------------------------------

def spies(monkeypatch, events):
    """The release journal's writer and folder sync, recorded in order and still run."""
    real_durable, real_folder = release_chain._durable, release_chain._fsync_directory
    monkeypatch.setattr(release_chain, '_durable', lambda place, name, value, **kwargs: (
        events.append(('publish', name)), real_durable(place, name, value, **kwargs))[1])
    monkeypatch.setattr(release_chain, '_fsync_directory', lambda path: (
        events.append(('folder', str(path))), real_folder(path))[1])


def test_the_reservation_is_published_by_the_journal_writer_after_the_folder_and_before_the_script(case, monkeypatch):
    case.approve()
    events = []
    spies(monkeypatch, events)

    def execute(code, path, authorized):
        events.append(('execute', None))
        return rd._execute(code, path, authorized)
    case.run(execute=execute)
    reserved, closed = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    assert events == [('folder', str(reserved.parent)), ('folder', str(reserved.parent.parent)),
                      ('publish', reserved.name), ('execute', None), ('publish', closed.name)]
    for path in (reserved, closed):
        assert os.stat(path).st_mode & 0o777 == 0o600
        assert path.read_bytes() == release_chain.canonical(json.loads(path.read_bytes())) + b'\n', 'the journal form'
    assert sorted(entry.name for entry in reserved.parent.iterdir()) == sorted([rd.LOCK, reserved.name, closed.name])


def test_a_folder_an_earlier_cut_left_is_still_made_durable(case, monkeypatch):
    case.approve()
    reserved, _ = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    reserved.parent.mkdir(mode=0o755)  # made by an interrupted creation, never synced, its mode not yet set
    events = []
    spies(monkeypatch, events)
    rd.prepared(case.origin, PROGRAM)
    assert events == [('folder', str(reserved.parent)), ('folder', str(reserved.parent.parent))]
    assert os.stat(reserved.parent).st_mode & 0o777 == 0o700, "the journal writer's private folder"


def test_a_sync_that_fails_before_the_reservation_refuses_and_runs_nothing(case, monkeypatch):
    case.approve()

    def failing(path):
        raise OSError('generated')
    monkeypatch.setattr(release_chain, '_fsync_directory', failing)
    ran = []
    refused(case, 'cannot be made durable', execute=lambda *args: ran.append(True))
    assert ran == []


def test_a_publication_that_fails_before_its_name_appears_spends_nothing(case, monkeypatch):
    case.approve()

    def failing(place, name, value, **kwargs):
        (place / f'.{name}.0a0b0c0d.tmp').write_text('partial')  # what a cut inside the writer can leave
        raise OSError('generated')
    monkeypatch.setattr(release_chain, '_durable', failing)
    ran = []
    with pytest.raises(OSError):
        case.run(execute=lambda *args: ran.append(True))
    assert ran == [] and rd.status(case.origin, PROGRAM, CANDIDATE) == 'none', 'a temporary is never a record'
    monkeypatch.undo()
    case.stand_ins()
    assert case.run()['verdict'] == 'clean', 'the leftover temporary does not stand in the way'


def test_a_publication_that_fails_after_its_name_appears_stays_spent_and_runs_nothing(case, monkeypatch):
    case.approve()
    real = release_chain._durable

    def failing(place, name, value, **kwargs):
        real(place, name, value, **kwargs)
        raise OSError('generated: the folder sync after the link')
    monkeypatch.setattr(release_chain, '_durable', failing)
    ran = []
    with pytest.raises(OSError):
        case.run(execute=lambda *args: ran.append(True))
    assert ran == []
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'interrupted: spent, needs reconciliation'


def test_a_readback_that_differs_stays_spent_and_runs_nothing(case, monkeypatch):
    case.approve()
    monkeypatch.setattr(release_chain, '_read_json', lambda path: {})
    ran = []
    with pytest.raises(rr.Refused, match='read back is not the one written'):
        case.run(execute=lambda *args: ran.append(True))
    assert ran == []
    reserved, _ = rd.reservation(case.origin, PROGRAM, CANDIDATE)
    assert reserved.is_file(), 'the record stands: spent'


def test_a_record_over_its_bound_or_into_another_folder_is_never_published(case):
    case.approve()
    where = rd.prepared(case.origin, PROGRAM)
    path = where / f'{CANDIDATE}.json'
    with pytest.raises(rr.Refused, match='exceeds its bound'):
        rd._publish(path, dict(note='x' * rd.RESERVATION_BYTES), rd._identity(where), rd.RESERVATION_BYTES)
    with pytest.raises(release_chain.FolderChanged):
        rd._publish(path, dict(note='x'), (0, 0))
    assert not os.path.lexists(path)
    assert [entry.name for entry in where.iterdir()] == [], 'no temporary either'


def test_an_existing_record_is_never_replaced(case):
    where = rd.prepared(case.origin, PROGRAM)
    path = where / f'{CANDIDATE}.closed.json'
    rd._publish(path, dict(outcome='first'), rd._identity(where))
    with pytest.raises(FileExistsError):
        rd._publish(path, dict(outcome='second'), rd._identity(where))
    assert json.loads(path.read_text()) == dict(outcome='first')


def test_the_module_makes_no_sync_of_its_own():
    import ast
    tree = ast.parse(Path(rd.__file__).read_text())
    calls = [node.func.attr for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
    assert not {'fsync', 'fdatasync', 'sync_folder'} & set(calls)


def test_the_reservation_reads_the_ship_file_again(case):
    case.approve()
    case.fresh = shipmod.ReleaseDiagnostic('approver', 'someone')
    refused(case, 'only the declared operator')
    case.fresh = None
    refused(case, 'route is off')


def test_the_clock_is_read_after_the_last_binding_and_before_the_script(case, monkeypatch):
    case.approve()
    events = []
    real_clock, real_current = rd.clock, rd.current
    monkeypatch.setattr(rd, 'clock', lambda found, stage, now=None: (events.append(stage), real_clock(found, stage, now))[1])
    monkeypatch.setattr(rd, 'current', lambda *args: (events.append('current'), real_current(*args))[1])

    def execute(code, path, authorized):
        events.append('execute')
        return dict(left=LEFT)
    case.run(execute=execute)
    last = len(events) - 1 - events[::-1].index('current')
    assert events[last + 1:last + 4] == ['reservation', 'execution', 'execute']


def test_the_launch_check_is_consumed_even_when_it_fails(case):
    case.approve()

    def execute(code, path, authorized):
        case.approve(case.line(settled='own,removed,more'))  # the stored approval no longer reads as reserved
        with pytest.raises(rr.Refused, match='approval changed'):
            authorized.launch()
        with pytest.raises(rr.Refused, match='launches once'):
            authorized.launch()
        gate = authorized.gate(rr.Result(authorized.run, PROGRAM, True))
        gate.bind('candidate', authorized.bundle)
        with pytest.raises(rr.Refused, match='only after its one launch check passed'):
            gate.admit([CANDIDATE])
        return dict(left=LEFT)
    record = case.run(execute=execute)
    assert record['launch'] == 'attempted' and record['verdict'] == 'held'


@pytest.mark.parametrize('change, match', [
    (lambda case: setattr(case, 'recomputed', 'e' * 64), "bytes are not the approved"),
    (lambda case: (case.runtime / 'program-releases' / PROGRAM / 'state.json').write_text(
        json.dumps(dict(candidate=dict(bundle_digest='d' * 64)))), 'no longer the current one'),
    (lambda case: setattr(case, 'fresh', shipmod.ReleaseDiagnostic('someone', 'operator')), 'declared approver'),
])
def test_the_launch_check_reads_the_installed_copy_candidate_and_declaration_again(case, change, match):
    case.approve()

    def execute(code, path, authorized):
        change(case)
        with pytest.raises(rr.Refused, match=match):
            authorized.launch()
        return dict(left=LEFT)
    assert case.run(execute=execute)['verdict'] == 'held'


# -- the closure: held for each unproved part, even when the script returns ------------------------------------------

@pytest.mark.parametrize('returned, reason', [
    (None, 'the cleanup was not shown'),
    (dict(left={**LEFT, 'processes': 1}), 'the cleanup left something'),
    (dict(left={**LEFT, 'processes': True}), 'the cleanup was not shown'),
    (dict(left=dict(folders=0)), 'the cleanup was not shown'),
])
def test_a_returned_script_without_proved_cleanup_is_held(case, returned, reason):
    case.approve()

    def execute(code, path, authorized):
        authorized.launch()
        return returned
    record = case.run(execute=execute)
    assert record['outcome'] == 'returned' and record['verdict'] == 'held' and reason in record['reasons']
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'closed: returned, held'


def test_a_script_that_never_launched_is_held(case):
    case.approve()
    record = case.run(execute=lambda code, path, authorized: dict(left=LEFT))
    assert record['launch'] == 'not-taken' and 'no launch check passed' in record['reasons']


def test_a_changed_fence_is_held(case):
    case.approve()

    def execute(code, path, authorized):
        authorized.launch()
        case.origin.file.write_text('# changed\n')
        return dict(left=LEFT)
    record = case.run(execute=execute)
    assert record['fence_unchanged'] is False and record['verdict'] == 'held'


def test_an_overrun_is_held_and_cleanup_may_run_past_the_cutoff(case, monkeypatch):
    case.approve()

    def execute(code, path, authorized):
        authorized.launch()
        late = authorized.approval.end + timedelta(seconds=1)
        monkeypatch.setattr(rd, '_now', lambda: late)  # its teardown ran on; nothing stopped it
        return dict(left=LEFT)
    record = case.run(execute=execute)
    assert record['outcome'] == 'returned' and record['within_interval'] is False
    assert 'it ended after the approved interval' in record['reasons'] and record['verdict'] == 'held'


# -- the declaration ------------------------------------------------------------------------------------------------

def declare(drydock: Path, table: str):
    file = drydock / 'ship.toml'
    file.write_text(file.read_text() + '\n[release_diagnostic]\n' + table)
    return shipmod.load(drydock)


def test_without_the_table_a_ship_declares_no_diagnostic(drydock):
    assert shipmod.load(drydock).release_diagnostic is None


def test_the_table_names_two_declared_different_seats(drydock):
    found = declare(drydock, 'approver = "captain"\noperator = "worker-1"\n').release_diagnostic
    assert found == shipmod.ReleaseDiagnostic('captain', 'worker-1')


@pytest.mark.parametrize('table, match', [
    ('approver = "captain"\noperator = "captain"\n', 'different seats'),
    ('approver = "captain"\n', 'takes approver'),
    ('approver = "captain"\noperator = "worker-1"\nextra = "desk"\n', 'takes approver'),
    ('approver = "captain"\noperator = "nobody"\n', 'not a declared seat'),
    ('approver = 1\noperator = "worker-1"\n', 'must name a declared seat'),
])
def test_a_malformed_table_refuses_loading(drydock, table, match):
    with pytest.raises(shipmod.ShipError, match=match):
        declare(drydock, table)


# -- the script loader: a real transient module, the script's own compiler flags, sys.modules restored ------------

POSTPONED = '''from __future__ import annotations
import dataclasses
import sys
from typing import ClassVar


@dataclasses.dataclass
class Stamp:
    at: int
    count: int = 0
    kind: ClassVar[str] = 'stamp'


def observe(authorized):
    return dict(fields=[item.name for item in dataclasses.fields(Stamp)], value=Stamp(1, 2).count,
                registered=sys.modules[__name__].Stamp is Stamp, name=__name__, annotation=Stamp.__annotations__['at'])
'''
EAGER = POSTPONED.replace('from __future__ import annotations\n', '')


def scripts() -> list[str]:
    return [name for name in sys.modules if name.startswith(rd.SCRIPT_MODULE)]


def test_a_script_with_postponed_annotations_loads_its_dataclass_as_a_real_module(tmp_path):
    found = rd._execute(POSTPONED.encode(), tmp_path / 'observe.py', SimpleNamespace())
    assert found['fields'] == ['at', 'count'] and found['value'] == 2, 'its ClassVar is read through its module'
    assert found['registered'] is True and found['name'].startswith(rd.SCRIPT_MODULE)
    assert found['annotation'] == 'int', "the script's own future import holds"
    assert not scripts(), 'the module is gone once it returned'


def test_a_script_inherits_no_compiler_flag_of_the_runner(tmp_path):
    found = rd._execute(EAGER.encode(), tmp_path / 'observe.py', SimpleNamespace())
    assert found['annotation'] is int, "the runner's own postponed annotations are not the script's"
    assert found['fields'] == ['at', 'count']


@pytest.mark.parametrize('body, raised', [
    (POSTPONED.replace("    return dict(", "    raise RuntimeError('generated')\n    return dict("), RuntimeError),
    ('VALUE = 1\n', rr.Refused),
    ('raise KeyboardInterrupt\n', KeyboardInterrupt),
])
def test_sys_modules_is_restored_on_every_exit(tmp_path, body, raised):
    with pytest.raises(raised):
        rd._execute(body.encode(), tmp_path / 'observe.py', SimpleNamespace())
    assert not scripts()


def test_the_approved_run_loads_a_postponed_dataclass_script(case):
    case.script.write_text(POSTPONED + (
        '\n\n_inner = observe\n\n\ndef observe(authorized):\n    authorized.launch()\n'
        "    assert _inner(authorized)['fields'] == ['at', 'count']\n"
        '    return dict(left=dict(folders=0, listeners=0, processes=0, sockets=0))\n'))
    case.approve()
    record = case.run()
    assert record['outcome'] == 'returned' and record['verdict'] == 'clean'


# -- the launch check reads the clock last; status tells an active run from a proved interruption ------------------

def test_the_launch_check_reads_the_clock_after_its_slower_checks(case, monkeypatch):
    case.approve()
    events = []

    def execute(code, path, authorized):
        for name in ('installed', 'current', 'clock'):
            real = getattr(rd, name)
            monkeypatch.setattr(rd, name, lambda *args, real=real, name=name, **kwargs: (
                events.append(name), real(*args, **kwargs))[1])
        authorized.launch()
        return dict(left=LEFT)
    case.run(execute=execute)
    assert events == ['installed', 'current', 'clock']


def test_status_tells_an_active_run_from_a_proved_interruption(case):
    reserved = interrupted(case)
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'unclosed: spent, not proved interrupted', 'no lock to read'
    fd = rd.locked(reserved.parent)
    try:
        assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'active: spent'
    finally:
        os.close(fd)
    assert rd.status(case.origin, PROGRAM, CANDIDATE) == 'interrupted: spent, needs reconciliation'


# -- reconciliation counts only what it could list or proved absent ------------------------------------------------

def test_reconciliation_counts_zero_only_for_a_proved_absence(case, tmp_path):
    interrupted(case)
    record = rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=tmp_path / 'tmp')
    assert record['disposables_present'] == 0 and record['server_records_present'] == 0


@pytest.mark.parametrize('shape', ['root-link', 'root-file', 'servers-link'])
def test_reconciliation_reports_unknown_for_what_it_cannot_list(case, tmp_path, shape):
    interrupted(case)
    base = tmp_path / 'tmp'
    base.mkdir()
    root = base / f'{rr.ROOT_PREFIX}{os.getuid()}'
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    if shape == 'root-link':
        root.symlink_to(elsewhere)
    elif shape == 'root-file':
        root.write_text('generated')
    else:
        root.mkdir(mode=0o700)
        (root / f'{rr.LIVE_PREFIX}generated').mkdir()
        (root / rr.SERVERS).symlink_to(elsewhere)
    record = rd.reconcile(case.origin, PROGRAM, CANDIDATE, env=case.env, base=base)
    if shape == 'servers-link':
        assert record['disposables_present'] == 1 and record['server_records_present'] == 'unknown'
    else:
        assert record['disposables_present'] == 'unknown' and record['server_records_present'] == 'unknown'
    assert record['verdict'] == 'held'
