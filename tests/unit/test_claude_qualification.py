"""Synthetic staged releases and private transport, with no model process or account."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
from types import SimpleNamespace

import pytest

from quarterdeck import (check, daily_live, harness, post, program_bundle, provenance, seat, ship, trusted_files,
                         unit_hold, version_reading, watch)
from quarterdeck.door import Delivery, Door
from quarterdeck.service import Service
from quarterdeck.tmux import SOCKET_LIMIT, TmuxError, socket_bytes
from quarterdeck.harness import admission_keys, claude_admission as forms
from quarterdeck.harness import claude_background
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_release as release
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.harness import claude_qualification_evidence as native
from quarterdeck.harness import claude_qualification_seat as collector
from quarterdeck.harness import claude_qualification_shapes as record_shapes
from quarterdeck.harness import claude_qualification_hook as tool_hook
from tests.contract.test_claude_2331_background import agent_notice
from tests.unit.test_claude_data_flow_metadata import remote_control_startup
from tests.unit.test_claude_streaming import overload_error
from tests.unit.test_compactions_incremental import candidate_boundary
from tests.unit.test_ledger_pass_boundaries import world as accounting_world
from tests.unit.test_spent_only_walls import terminal_refusal_rows


CANDIDATE_VERSION = '2.1.999'
EVIDENCE_STATE = 'qualified as evidence'
EVIDENCE_DETAIL = (
    'not eligible: runtime support missing for remote-resume, remote-wake, bash-restart, busy-watch, own-watch, '
    'background-stop, child, model, effort, reactive-compact, terminal-overload, usage-refusal, '
    'accounting and attribution interpretation'
)
EVIDENCE_NOTICE = f'claude release qualification {EVIDENCE_STATE}; {EVIDENCE_DETAIL}'


@pytest.fixture
def world(tmp_path):
    return staged_world(tmp_path / 'origin')


def room_ledger(runtime, used, *, at=None, resets=None):
    """A synthetic origin ledger: one complete reading of each named pool at AT (now by default), resetting at RESETS
    (three days after AT by default). A pool's value is its ungrouped weekly window's used fraction, or the reading's
    every window as (name, fraction, model group or None). No provider is read."""
    from quarterdeck.harness.limits import Usage, Window
    from quarterdeck.ledger import Ledger

    at = at or datetime.now(timezone.utc)
    with Ledger(runtime / 'ledger.sqlite') as book:
        for pool, value in used.items():
            windows = (('7d', value, None),) if isinstance(value, (int, float)) else value
            book.record_usage(pool, Usage(tuple(Window(name, fraction, resets or at + timedelta(days=3), group=group)
                                                for name, fraction, group in windows), at))


@contextmanager
def chosen_for(pool, record):
    """The one recorded choice an attempt hands its private seat, as qualify publishes it, for a test that enters the
    private seat directly."""
    choice = qualification.Choice(pool, ((pool, qualification.ROOM),))
    record.unlink(missing_ok=True)
    record.write_bytes(choice.encoded())
    record.chmod(0o400)
    with qualification.chosen(choice, record):
        yield choice


def staged_world(folder):
    runtime = folder / 'runtime'
    programs = runtime / 'programs'
    programs.mkdir(mode=0o700, parents=True)
    baseline = programs / 'claude-2.1.317'
    baseline.write_bytes(b'ordinary baseline fixture')
    baseline.chmod(0o500)
    pin = ship.ProgramPin(forms.PROGRAM, baseline, sha256(baseline.read_bytes()).hexdigest())
    body = b'new staged fixture that is never executable code'
    candidate = release.Candidate(CANDIDATE_VERSION, 'linux-x64', sha256(body).hexdigest(), len(body), 'c' * 64)
    staged = folder / candidate.path
    staged.parent.mkdir(mode=0o700)
    staged.write_bytes(body)
    staged.chmod(0o500)
    staged.parent.chmod(0o500)
    with release._directory(runtime) as root, release._state_folder(root, create=True) as source:
        release._write_state(source, release.State(result='staged', version=candidate.version, pending=candidate.receipt()))
        # As discovery leaves it: its poll lock beside the saved state (status reads both).
        os.close(release._owned_file(source.path / 'poll.lock', os.O_RDWR | os.O_CREAT, 0o600))
    pools = {'subscription': ship.Pool('subscription', 'anthropic', config_dir=folder / 'subscription-config')}
    origin = SimpleNamespace(name='origin', folder=folder, runtime=runtime, program_pins={forms.PROGRAM: pin},
                             release_sources=(forms.PROGRAM,), pools=pools)
    room_ledger(runtime, {'subscription': 0.25})  # the origin's book: its one subscription read now, with room
    return SimpleNamespace(origin=origin, pin=pin, candidate=candidate, staged=staged, body=body,
                           folder=forms.location(runtime, candidate.sha256), now=1000, sweep=qualification.Sweep(False, 4000))



AT = datetime(2031, 3, 1, tzinfo=timezone.utc)
# A native session is a UUID, as its launch binds it: the scratch binding below parses it with UUID(SESSION), so a
# plain name cannot stand in. Built here from its groups, since the leak test refuses a UUID written whole.
SESSION = '-'.join(('5e551011', '0000', '4000', '8000', '000000000001'))
READY = '────────────\n❯ \n────────────\n'
WORKING = READY + '✽ Working… (1s)\nctrl+x ctrl+s to send now'
OPERATOR = ['/synthetic/bin/claude', '/synthetic/claude-2.1.317', '2.1.317']
DIRECT = {
    'baseline-pin', 'baseline-ready', 'baseline-turn', 'candidate-pin', 'candidate-ready', 'mixed-resume',
    'wrapped-paste', 'root-turn', 'working-queue', 'queue-settlement', 'bash-timed', 'manual-compact',
    'remote-resume', 'remote-cleanup', 'operator-program', 'effort', 'model', 'allowance', 'composer',
}


def moment(second):
    return (AT + timedelta(seconds=second)).isoformat()


def launch(world, baseline):
    return dict(pane='%1' if baseline else '%2', pid=100 if baseline else 101, at=moment(0 if baseline else 10),
                start='1000' if baseline else '2000',
                version='2.1.317' if baseline else world.candidate.version,
                sha256=world.pin.sha256 if baseline else world.candidate.sha256,
                remote='qd-release-check-aabbccdd', resume=None if baseline else SESSION)


def row(kind, second, uid, parent=None, **values):
    return dict(type=kind, timestamp=moment(second), uuid=uid, parentUuid=parent, isSidechain=False, sessionId=SESSION,
                version='2.1.317' if second < 10 else CANDIDATE_VERSION, **values)


def root(second, uid, text, parent=None):
    return row('user', second, uid, parent, message={'role': 'user', 'content': text})


def response(second, uid, parent, **content):
    return row('assistant', second, uid, parent,
               message={'role': 'assistant', 'model': 'synthetic-model', 'usage': {'input_tokens': 1, 'output_tokens': 2},
                        'content': [{'type': 'text', 'text': 'Synthetic reply'}], **content})


def end(second, uid, parent):
    return row('system', second, uid, parent, subtype='turn_duration', durationMs=1000)


def jsonl(rows):
    return ''.join(json.dumps(item, ensure_ascii=False) + '\n' for item in rows)


def old_rows():
    return [root(1, 'old', native.BASELINE), response(2, 'old-reply', 'old') | {'effort': 'high'},
            end(3, 'old-end', 'old-reply')]


# The measured first write of a reserved baseline input: 194404 bytes at its first sighting, 196507, then 306675.
MEASURED_SIZES = (194404, 196507, 306675)


def snapshot_rows(path, size):
    """The program's own undated file-history-snapshot rows, each about 1.2 KB of tracked file backups, appended
    until the record holds ``size`` bytes or up to 2 KB more: a few hundred rows, within the decoder's 1024."""
    rows, have = [], path.stat().st_size if path.exists() else 0
    while have < size:
        name = f'synthetic-snapshot-{have:07d}'
        backups = {f'/synthetic/workspace/file-{index:03d}.txt': dict(
            backupFileName=f'synthetic-backup-{have:07d}-{index:03d}', version=1, backupTime=moment(0.1))
            for index in range(8)}
        item = dict(type='file-history-snapshot', messageId=name, snapshot=dict(
            messageId=name, trackedFileBackups=backups, timestamp=moment(0.1)), isSnapshotUpdate=False)
        rows.append(item)
        have += len(jsonl([item]).encode())
    return rows


def wrapped_root():
    from tests.unit.test_claude_331_paste_receipt import wrapped

    value = root(11, 'wrapped', wrapped(native.WRAPPED_NATIVE), 'old-end')
    return value | dict(origin={'kind': 'human'}, promptId='wrapped-prompt', turnPromptId='wrapped-prompt',
                        promptSource='typed', turnOrigin='human')


def foreground_start():
    return response(12, 'foreground', 'wrapped', content=[
        {'type': 'tool_use', 'name': 'Bash', 'id': 'foreground-tool', 'input': {'command': native.FOREGROUND}},
    ])


def foreground_end():
    return row('user', 14, 'foreground-result', 'foreground', message={'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': 'foreground-tool', 'content': 'ok'},
    ]})


def queue_row(second, operation, **values):
    return dict(type='queue-operation', operation=operation, timestamp=moment(second), sessionId=SESSION, **values)


def candidate_rows():
    return [wrapped_root(), foreground_start(), queue_row(13, 'enqueue', content=native.QUEUE),
            foreground_end(), response(15, 'wrapped-reply', 'foreground-result'),
            end(16, 'wrapped-end', 'wrapped-reply'), queue_row(17, 'dequeue'),
            root(18, 'queued', native.QUEUE, 'wrapped-reply'), response(19, 'queued-reply', 'queued'),
            end(20, 'queued-end', 'queued-reply'),
            row('system', 21, 'compact', subtype='compact_boundary', content='Conversation compacted',
                compactMetadata={'trigger': 'manual'}, logicalParentUuid='queued-reply'),
            root(22, 'summary', 'summary', 'compact') | {'isCompactSummary': True}]


def startup_rows():
    return bridge_rows(baseline=True)


def bridge_rows(*, baseline):
    rows = remote_control_startup(SESSION)
    if not baseline:
        rows = rows[-3:]
    pointer, status, event = rows[-3:]
    second = 0 if baseline else 10
    if not baseline:
        pointer['bridgeSessionId'] += '-resumed'
        status['url'] += '-resumed'
        status['content'] += '-resumed'
        status['uuid'] += '-resumed'
        event['records'][0]['event_id'] = event['records'][0]['event_id'][:-1] + '2'
    status.update(version='2.1.317' if baseline else CANDIDATE_VERSION, timestamp=moment(second))
    return rows


def bridge_registration(seen, rows):
    return dict(sessionId=SESSION, pid=seen['pid'], bridgeSessionId=rows[-3]['bridgeSessionId'])


def restart_rows():
    """The restart probe's background Bash, acknowledged at its start, its turn closed and the cost checkpoint written
    while it runs (the measured ordinary relaunch's first part)."""
    call = response(30, 'restart-call', 'summary', stop_reason='tool_use', content=[
        {'type': 'tool_use', 'id': 'restart-tool', 'name': 'Bash',
         'input': {'command': native.RESTART_COMMAND, 'description': 'Synthetic restart probe',
                   'run_in_background': True}}])
    task = 'restarttask'
    ack = row('user', 30.5, 'restart-ack', 'restart-call', promptId='restart-prompt',
              sourceToolAssistantUUID='restart-call', message={'role': 'user', 'content': [
                  {'type': 'tool_result', 'tool_use_id': 'restart-tool', 'is_error': False,
                   'content': f'Command running in background with ID: {task}. Output is being written to: '
                              f'/synthetic/{task}.output. {claude_background.BASH_ACK_GUIDANCE}'}]},
              toolUseResult={'backgroundTaskId': task, 'stdout': '', 'stderr': '', 'interrupted': False,
                             'isImage': False, 'noOutputExpected': False})
    cost = dict(type='cost-state', sessionId=SESSION, totalCostUSD=0, totalAPIDuration=0,
                totalAPIDurationWithoutRetries=0, totalToolDuration=0, totalLinesAdded=0, totalLinesRemoved=0,
                totalDuration=100, startTime=100, modelUsage={}, hasUnknownModelCost=False)
    return [call, ack, response(31, 'restart-reply', 'restart-ack'), end(32, 'restart-end', 'restart-reply'), cost]


def control_rows(name, value, second, display=None):
    """The measured local command group of /NAME VALUE, as the candidate writes it at SECOND."""
    prompt = f'{name}-command-prompt'
    caveat = row('user', second, f'{name}-caveat', 'old-end', isMeta=True, promptId=prompt,
                 message={'role': 'user', 'content': '<local-command-caveat>Synthetic caveat.</local-command-caveat>'})
    command = row('user', second, f'{name}-command', f'{name}-caveat', promptId=prompt, message={
        'role': 'user', 'content': f'<command-name>/{name}</command-name>{native.CONTROL_INDENT}'
                                   f'<command-message>{name}</command-message>{native.CONTROL_INDENT}'
                                   f'<command-args>{value}</command-args>'})
    if name == 'model':
        result = f'Set model to {display or value} and saved as your default for new sessions'
    else:
        result = f'Set effort level to {value} (this session only): Synthetic effort note'
    stdout = row('user', second, f'{name}-stdout', f'{name}-command', promptId=prompt,
                 message={'role': 'user', 'content': f'<local-command-stdout>{result}</local-command-stdout>'})
    return [caveat, command, stdout]


def composer_text(shown):
    return f'────────────\n❯ {shown}\n────────────\n'


FOLDED = f"[Pasted text #1 +{native.WRAPPED.count(chr(10))} lines]"


ALLOWANCE = [dict(window='5h', used=0.24, resets_at='2031-03-01T05:00:00+00:00', complete=True, current=True)]


def fields(world, case):
    baseline = case.step in forms.BASELINE_STEPS
    seen = launch(world, baseline)
    name = case.name
    data = dict(launch=seen, session=SESSION, record=jsonl(old_rows() + ([] if baseline else candidate_rows())))
    if name == 'baseline-ready':
        data = dict(launch=seen)
    if name == 'baseline-turn':
        raw = qualification.reservation_bytes(case.step, qualification.COSTS[case.step],
                                             forms.Artifact(world.candidate.version, world.candidate.sha256),
                                             forms.Artifact('2.1.317', world.pin.sha256))
        data['submission'] = dict(length=0, sha256=sha256(b'').hexdigest(), reservation=sha256(raw).hexdigest(),
                                  at=moment(0.5))
    if name == 'operator-program':
        return dict(operator=[OPERATOR, OPERATOR])
    if name == 'allowance':
        return dict(launch=seen, pool='subscription', readings=ALLOWANCE)
    if name == 'composer':
        def frame(text):
            return dict(pane=seen['pane'], pid=seen['pid'], width=120, height=50, text=text)
        return dict(launch=seen, frames=dict(empty=frame(READY), held=frame(composer_text(native.QUEUE)),
                                             folded=frame(composer_text(FOLDED))))
    if name in ('effort', 'model'):
        value = 'high' if name == 'effort' else 'synthetic-model'
        data['record'] = jsonl(old_rows() + control_rows(name, value, 10.5) + candidate_rows())
        data['selection'] = value
    if name.endswith('-pin'):
        return dict(launch=seen)
    if name in ('remote-resume', 'remote-cleanup'):
        bridge = bridge_rows(baseline=False)
        data['remote'] = bridge_registration(seen, bridge)
        data['record'] = jsonl([*startup_rows(), *old_rows(), *bridge])
        if name == 'remote-resume':
            first = launch(world, True)
            data['baseline_remote'] = dict(launch=first, remote=bridge_registration(first, startup_rows()))
        else:
            data['closed'] = dict(pane=seen['pane'], pid=seen['pid'], start=seen['start'], sessionId=SESSION,
                                  bridgeSessionId=data['remote']['bridgeSessionId'],
                                  event=bridge[-1]['records'][0]['event_id'], seat_retired=True, server_removed=True)
    if name.endswith('-ready') or name == 'working-queue':
        data['frame'] = dict(pane=seen['pane'], pid=seen['pid'], width=120, height=50,
                             text=WORKING if name == 'working-queue' else READY)
    if name == 'mixed-resume':
        prefix = jsonl(old_rows()).encode()
        data['prefix'] = dict(length=len(prefix), sha256=sha256(prefix).hexdigest(), version='2.1.317')
    if name in native.WRAPPED_CASES or name == 'model':
        chosen = control_rows('model', 'synthetic-model', 10.5) if name == 'model' else []
        prefix = jsonl(old_rows() + chosen).encode()
        data['submission'] = dict(length=len(prefix), sha256=sha256(prefix).hexdigest())
    return data


def capture(world, case):
    raw = forms.canonical(fields(world, case))
    seen = launch(world, case.step in forms.BASELINE_STEPS)
    return qualification.Capture(forms.Observation(case.name, seen['version'], seen['sha256'], forms.NATIVE, case.form,
                                                    sha256(raw).hexdigest()), raw)


def witnesses(world, names):
    folder = world.origin.runtime / 'program-releases' / forms.PROGRAM / 'witnesses'
    folder.mkdir(mode=0o700, exist_ok=True)
    result = {}
    for name in names:
        case = forms.BY_NAME[name]
        item = replace(capture(world, case).observation, source=forms.WITNESS)
        raw = qualification.witness_bytes(item)
        digest = sha256(raw).hexdigest()
        path = folder / (digest + '.json')
        if not path.exists():
            path.write_bytes(raw)
            path.chmod(0o400)
        result[name] = digest
    return result


class Transport:
    def __init__(self, world, *, before=None, modify=None, prior=()):
        self.world = world
        self.before = before
        self.modify = modify
        self.prior = set(prior)
        self.opened = 0
        self.closed = 0
        self.tickets = []
        self.submissions = []

    @contextmanager
    def open(self, candidate, executable):
        assert candidate == self.world.candidate
        assert executable.read() == self.world.body
        self.opened += 1
        try:
            yield self
        finally:
            self.closed += 1

    def measure(self, ticket):
        self.tickets.append(ticket)
        if self.before:
            self.before(ticket)
        if ticket.baseline_inputs or ticket.candidate_inputs:
            # The current slot must be on disk before even the first action.
            index = list(forms.Step).index(ticket.step)
            path = self.world.folder / f'{index:02d}.json'
            assert json.loads(path.read_bytes())['stage'] == ticket.step
            ticket.input(lambda: self.submissions.append(ticket.step))
        for case in forms.CASES:
            if case.step == ticket.step and case.name in DIRECT and case.name not in self.prior:
                found = capture(self.world, case)
                if self.modify:
                    found = self.modify(found)
                if found is not None:
                    yield found


def run(world, transport=None, **options):
    transport = transport or Transport(world)
    options.setdefault('prior', witnesses(world, forms.BY_NAME.keys() - DIRECT))
    return qualification.qualify(world.origin, digest=world.candidate.sha256, clock=lambda: world.now,
                                 sweep=lambda: world.sweep, transport=transport.open, **options)


def test_staged_digest_has_one_durable_attempt_and_one_baseline_four_candidate_one_child(world):
    transport = Transport(world)
    first = run(world, transport)
    assert first.state == EVIDENCE_STATE
    assert (transport.opened, transport.closed) == (1, 1)
    assert transport.submissions == list(qualification.COSTS)
    reserved = [json.loads(path.read_bytes()) for path in sorted(world.folder.glob('0?.json'))]
    assert [sum(item[field] for item in reserved) for field in ('baseline_inputs', 'candidate_inputs', 'children')] == [1, 5, 1]
    # This stand-in transport says nothing of its submit key, so its six reservations prove no submission.
    totals = qualification.spend(world.folder)
    assert [totals[field]['reserved'] for field in qualification.SPENT_FIELDS] == [1, 5, 1]
    assert [totals[field]['uncertain'] for field in qualification.SPENT_FIELDS] == [1, 5, 1]
    assert sum(totals[field]['submitted'] for field in qualification.SPENT_FIELDS) == 0
    assert qualification.saved_result(world.origin.runtime, world.candidate.sha256) == first
    result_path = world.folder / 'result.json'
    result_path.unlink()
    assert qualification.saved_result(world.origin.runtime, world.candidate.sha256) == first
    assert release.status(world.origin) == ([], [EVIDENCE_NOTICE])
    assert native.BASELINE.encode() not in (world.folder / 'admission.json').read_bytes()

    # Earlier terminal receipts keep the digest spent without supplying new-format evidence.
    legacy = forms.canonical(dict(state='admitted', stage='complete', details=[], admission=first.admission))
    result_path.write_bytes(legacy)
    result_path.chmod(0o400)
    stale = qualification.saved_result(world.origin.runtime, world.candidate.sha256)
    assert (stale.state, stale.stage, stale.admission) == ('held', 'storage', None)
    assert result_path.read_bytes() == legacy

    again = Transport(world)
    assert run(world, again).state == 'already attempted'
    assert again.opened == 0 and again.submissions == []


@pytest.mark.parametrize('step', [forms.Step.BASELINE_START, forms.Step.BASELINE_INPUT])
def test_a_reserved_ticket_cannot_submit_twice_or_submit_under_zero_budget(world, step):
    def twice(ticket):
        if ticket.step == step:
            ticket.input(lambda: None)

    result = run(world, Transport(world, before=twice))
    assert (result.state, result.stage, result.details[0]) == (
        'held', step, 'input or child budget exhausted')


@pytest.mark.parametrize('reading', [
    None, qualification.Sweep(True, 9999), qualification.Sweep(False, 1300), qualification.Sweep(False, 999),
])
def test_unavailable_running_or_imminent_sweep_defers_without_claim(world, reading):
    world.sweep = reading
    transport = Transport(world)
    assert run(world, transport).state == 'deferred'
    assert not world.folder.exists() and transport.opened == 0
    world.sweep = qualification.Sweep(False, 1301)
    assert run(world, transport).state == EVIDENCE_STATE


def test_missing_baseline_readiness_observation_blocks_the_next_reservation(world):
    transport = Transport(world, modify=lambda item: None if item.observation.name == 'baseline-ready' else item)
    result = run(world, transport)
    assert (result.state, result.stage, result.details[0]) == (
        'held', forms.Step.BASELINE_INPUT, 'baseline evidence unproved')
    assert transport.submissions == [] and not (world.folder / '01.json').exists()


def test_sweep_crossing_blocks_input_after_the_stage_reservation(world):
    def sweep_became_due(ticket):
        if ticket.step == forms.Step.BASELINE_INPUT:
            world.now = world.sweep.next_due - 300

    transport = Transport(world, before=sweep_became_due)
    result = run(world, transport)
    assert result.state == 'held'
    assert result.stage == forms.Step.BASELINE_INPUT
    assert result.details[0] == 'old sweep is due within five minutes'
    assert transport.submissions == [] and transport.closed == 1
    assert run(world).state == 'already attempted'


@pytest.mark.parametrize('reason', qualification.ABORTS)
def test_sign_in_launch_failure_or_unknown_question_stops_immediately(world, reason):
    def stop(ticket):
        if ticket.step == forms.Step.CANDIDATE_RESUME:
            raise qualification.Stop(reason)

    transport = Transport(world, before=stop)
    result = run(world, transport)
    assert result.state == 'held'
    assert result.stage == forms.Step.CANDIDATE_RESUME
    assert result.details[0] == reason
    assert transport.submissions == [forms.Step.BASELINE_INPUT]
    assert transport.closed == 1
    assert not (world.folder / 'admission.json').exists()
    assert run(world).state == 'already attempted'
    assert release.status(world.origin)[0] == ['claude release qualification held at candidate resume']


def test_interrupted_claim_prevents_a_retry_after_process_restart(world):
    def interrupt(ticket):
        if ticket.step == forms.Step.BASELINE_INPUT:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(world, Transport(world, before=interrupt))
    assert qualification.saved_result(world.origin.runtime, world.candidate.sha256).state == 'claimed'
    assert run(world).state == 'already attempted'


@pytest.mark.parametrize(('edit', 'detail'), [
    (lambda item: None, 'missing observation'),
    (lambda item: replace(item, observation=replace(item.observation, sha256='a' * 64)), 'identity differs'),
    (lambda item: replace(item, observation=replace(item.observation, form='unmeasured')), 'form differs'),
    (lambda item: replace(item, evidence=b'not the captured bytes'), 'bytes do not match'),
    (lambda item: replace(item, observation=replace(item.observation, evidence=sha256(b'wrong native evidence').hexdigest()),
                          evidence=b'wrong native evidence'), 'native evidence differs'),
])
def test_incomplete_or_mismatched_evidence_names_the_case(world, edit, detail):
    def modify(item):
        return edit(item) if item.observation.name == 'bash-timed' else item

    result = run(world, Transport(world, modify=modify))
    assert result.state == 'held'
    assert any(line.startswith('bash-timed:') and detail in line for line in result.details)
    assert not (world.folder / 'admission.json').exists()




@pytest.mark.parametrize('case_name', ['candidate-ready', 'wrapped-paste', 'mixed-resume'])
def test_rehashed_native_shape_still_needs_exact_bytes_and_join(world, case_name):
    def alter(item):
        if item.observation.name != case_name:
            return item
        payload = json.loads(item.evidence)
        if case_name == 'candidate-ready':
            payload['frame']['pid'] += 1
        elif case_name == 'wrapped-paste':
            payload['record'] = payload['record'].replace('TAB-LED LINE', 'DIFFERENT LINE')
        else:
            payload['prefix']['sha256'] = '0' * 64
        raw = forms.canonical(payload)
        return replace(item, evidence=raw, observation=replace(item.observation, evidence=sha256(raw).hexdigest()))

    result = run(world, Transport(world, modify=alter))
    assert result.state == 'held'
    assert result.details[0].startswith(f'{case_name}: native evidence differs')


def test_candidate_compaction_requires_the_measured_reactive_shape(world):
    case = forms.BY_NAME['reactive-compact']
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    data = fields(world, case)
    rows = candidate_rows()[:-2]
    boundary = row('system', 21, 'auto', subtype='compact_boundary', logicalParentUuid='queued-reply')
    history = SimpleNamespace(rows=rows, compact=lambda: rows.append(boundary))
    candidate_boundary(history, 'auto')['version'] = world.candidate.version
    rows.append(root(22, 'synthetic-summary', 'summary', 'auto') | {'isCompactSummary': True})
    data['record'] = jsonl(rows)
    assert native.matches(case, artifact, forms.canonical(data))
    boundary['compactMetadata']['trigger'] = 'manual'
    assert not native.matches(case, artifact, forms.canonical(data | {'record': jsonl(rows)}))


def test_candidate_remote_resume_requires_the_measured_bridge_shape(world):
    case = forms.BY_NAME['remote-resume']
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    data = fields(world, case)
    baseline = forms.Artifact('2.1.317', world.pin.sha256)
    bridge = bridge_rows(baseline=False)
    assert native.matches(case, artifact, forms.canonical(data), baseline=baseline)
    assert not native.matches(case, artifact, forms.canonical(data | {'record': jsonl([*old_rows(), *bridge])}),
                              baseline=baseline)
    status = bridge[1]
    status['version'] = '2.1.331'
    assert not native.matches(case, artifact, forms.canonical(data | {'record': jsonl([*startup_rows(), *bridge])}),
                              baseline=baseline)


def test_candidate_child_requires_the_measured_completion_notice(world):
    case = forms.BY_NAME['child']
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    data = fields(world, case)
    child, output, call = 'child-id', '/synthetic/child', 'agent-call'
    notice = dict(agent_notice(0, task=child, output=output)[-1], timestamp=moment(26),
                  sessionId=SESSION, version=world.candidate.version)
    rows = [root(21, 'task', native.TASK), response(22, 'call', 'task', content=[
        dict(type='tool_use', name='Agent', id=call, input={'prompt': 'Reply QD-CHILD without tools.'}),
    ]), row('user', 23, 'mirror', 'call', message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id=call, content='started'),
    ]), toolUseResult=dict(agentId=child, outputFile=output, isAsync=True, status='async_launched')), notice]
    ending = dict(response(24, 'child-end', None, stop_reason='end_turn'), isSidechain=True, agentId=child)
    data['child'] = dict(name=f'agent-{child}.jsonl', record=jsonl([ending]))
    data['record'] = jsonl(rows)
    assert native.matches(case, artifact, forms.canonical(data))
    notice['rowSource'] = 'unknown'
    assert not native.matches(case, artifact, forms.canonical(data | {'record': jsonl(rows)}))


@pytest.mark.parametrize('name', ['terminal-overload', 'usage-refusal'])
def test_candidate_terminal_evidence_requires_bound_native_ancestry(world, name):
    case = forms.BY_NAME[name]
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    data = fields(world, case)
    if name == 'terminal-overload':
        rows = [root(11, 'input', 'Synthetic task.'), dict(overload_error(), timestamp=moment(12), sessionId=SESSION)]
    else:
        at = AT + timedelta(seconds=12)
        rows = terminal_refusal_rows(at=at, reset=at + timedelta(hours=1), session=SESSION)
    for entry in rows:
        entry['version'] = world.candidate.version
    data['record'] = jsonl(rows)
    assert native.matches(case, artifact, forms.canonical(data))
    rows[-1]['parentUuid'] = 'unjoined'
    assert not native.matches(case, artifact, forms.canonical(data | {'record': jsonl(rows)}))


def test_authenticated_prior_evidence_can_save_inputs(world):
    task = {case.name for case in forms.CASES if case.step == forms.Step.CANDIDATE_TASK}
    proof = witnesses(world, (forms.BY_NAME.keys() - DIRECT) | task)
    transport = Transport(world, prior=proof)
    assert run(world, transport, prior=proof).state == EVIDENCE_STATE
    assert forms.Step.CANDIDATE_TASK not in transport.submissions


def test_prior_receipt_must_match_declared_digest_case_and_artifact(world):
    proof = witnesses(world, {'busy-watch'})
    digest, = proof.values()
    folder = world.origin.runtime / 'program-releases' / forms.PROGRAM / 'witnesses'
    case = forms.BY_NAME['busy-watch']
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    assert qualification.read_witness(world.origin.runtime, case, artifact, digest).name == case.name
    assert qualification.read_witness(world.origin.runtime, forms.BY_NAME['own-watch'], artifact, digest) is None
    assert qualification.read_witness(world.origin.runtime, case, replace(artifact, sha256='0' * 64), digest) is None
    path = folder / (digest + '.json')
    path.chmod(0o600)
    path.write_bytes(path.read_bytes() + b' ')
    path.chmod(0o400)
    result = run(world, prior=proof)
    assert result.details[0].startswith('busy-watch: same-digest witness receipt')
    assert [line.split(':', 1)[0] for line in result.details] == ['busy-watch']


def test_earlier_contract_receipts_remain_on_disk_without_admitting_or_retrying(world):
    first = run(world)
    receipt = world.folder / 'admission.json'
    claim = world.folder / 'started.json'
    diagnostic = world.folder / qualification.RECORD_SHAPES
    diagnostic.write_bytes(b'{"format":1}\n')

    def earlier(path):
        fields = json.loads(path.read_bytes())
        raw = forms.canonical(fields | {'contract': forms.CONTRACT - 1})
        path.chmod(0o600)
        path.write_bytes(raw)
        path.chmod(0o400)
        return raw

    old_receipt = earlier(receipt)
    assert forms.read(world.origin.runtime, world.candidate.sha256, sha256(old_receipt).hexdigest()) is None
    assert qualification.saved_result(world.origin.runtime, world.candidate.sha256).admission is None
    old_claim = earlier(claim)
    result = qualification.saved_result(world.origin.runtime, world.candidate.sha256)
    assert result.details == ('earlier qualification receipt; no automatic retry',)
    transport = Transport(world)
    assert run(world, transport).state == 'already attempted'
    assert transport.opened == 0 and first.admission is not None
    assert receipt.read_bytes() == old_receipt and claim.read_bytes() == old_claim
    assert diagnostic.read_bytes() == b'{"format":1}\n'

    digest = witnesses(world, {'busy-watch'})['busy-watch']
    folder = world.origin.runtime / 'program-releases' / forms.PROGRAM / 'witnesses'
    raw = earlier(folder / f'{digest}.json')
    old_digest = sha256(raw).hexdigest()
    (folder / f'{digest}.json').rename(folder / f'{old_digest}.json')
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    assert qualification.read_witness(world.origin.runtime, forms.BY_NAME['busy-watch'], artifact, old_digest) is None


def test_baseline_turn_receipt_is_bound_to_the_durable_reservation(world):
    def change(item):
        if item.observation.name != 'baseline-turn':
            return item
        fields = json.loads(item.evidence)
        fields['submission']['reservation'] = 'a' * 64
        raw = forms.canonical(fields)
        return replace(item, evidence=raw, observation=replace(item.observation, evidence=sha256(raw).hexdigest()))

    transport = Transport(world, modify=change)
    result = run(world, transport)
    assert result.stage == forms.Step.BASELINE_INPUT
    assert result.details[0].startswith('baseline-turn: native evidence is not bound')
    assert transport.submissions == [forms.Step.BASELINE_INPUT] and transport.closed == 1
    assert not (world.folder / '02.json').exists()


@pytest.mark.parametrize('accepted', [True, False])
def test_the_door_checks_the_bound_draft_at_enter(accepted):
    door = Door.__new__(Door)
    pane = SimpleNamespace(id='%1', pid=100, in_mode=False)
    draft = replace(ClaudeHarness().screen(READY), box=native.BASELINE)
    keys = []
    door.tmux = SimpleNamespace(pane=lambda target: pane, keys=lambda *args: keys.append(args))
    door.harness, door.before_submit, door.proof = ClaudeHarness(), draft, None
    door.activity_screen = lambda: draft
    door.adapter_obstruction = lambda _: None

    def before_enter(screen, current):
        assert screen is draft and current is pane and not keys
        return accepted

    reason = door.submit(pane.id, before_enter=before_enter)
    assert (reason is None) == accepted
    assert keys == ([(pane.id, 'Enter')] if accepted else [])


def test_a_held_publisher_pointer_or_altered_binary_cannot_start(world):
    state_file = world.origin.runtime / 'program-releases' / forms.PROGRAM / 'state.json'
    original = state_file.read_bytes()
    state = json.loads(original)
    state['result'] = 'held'
    state_file.write_text(json.dumps(state))
    transport = Transport(world)
    assert run(world, transport).stage == 'preflight'
    state_file.write_bytes(original)
    world.staged.chmod(0o700)
    world.staged.write_bytes(b'x' * len(world.body))
    world.staged.chmod(0o500)
    assert run(world, transport).stage == 'storage'
    assert transport.opened == 0 and not (world.folder / 'started.json').exists()


def test_admission_snapshot_survives_pruning_and_changes_only_claude_keys(world):
    result = run(world)
    admission = forms.read(world.origin.runtime, world.candidate.sha256, result.admission)
    world.staged.parent.chmod(0o700)
    shutil.rmtree(world.staged.parent)
    origin = SimpleNamespace(runtime=world.origin.runtime, program_pins={
        forms.PROGRAM: ship.ProgramPin(forms.PROGRAM, world.pin.path.parent / f'claude-{world.candidate.version}',
                                      world.candidate.sha256, admission_sha256=result.admission),
    })
    selected = admission_keys.snapshot(origin)
    assert selected == (world.candidate.sha256, admission.identity)
    for stamps in (admission_keys.readers, admission_keys.attributions):
        old, new = stamps(None), stamps(selected)
        assert {name for name in old if old[name] != new[name]} == {forms.PROGRAM}
    assert admission.form('wrapped-paste', version=world.candidate.version,
                          launch_digest=world.candidate.sha256) == forms.BY_NAME['wrapped-paste'].form
    assert admission.form('wrapped-paste', version='2.1.317', launch_digest=world.candidate.sha256) is None
    assert admission.form('wrapped-paste', version=world.candidate.version, launch_digest=None) is None
    assert admission.form('wrapped-paste', version=None, launch_digest=world.pin.sha256) is None
    assert admission.form('queue-normalized-paste', version=world.candidate.version,
                          launch_digest=world.candidate.sha256) is None

    admission_file = world.folder / 'admission.json'
    admission_file.chmod(0o600)
    admission_file.write_bytes(admission_file.read_bytes() + b' ')
    admission_file.chmod(0o400)
    assert forms.read(origin.runtime, world.candidate.sha256, result.admission) is None
    assert admission_keys.snapshot(origin) != selected


def declared_form(world, form):
    """The baseline pin as each declaration form writes it: a flat file, a release-directory bundle, a pin carrying
    its admission, or a flat file beside a declared Claude candidate."""
    pin, candidates, programs = world.pin, {}, world.origin.runtime / 'programs'
    if form == 'bundle':
        directory = programs / f'claude-2.1.317-linux-x64-{"d" * 64}'
        for folder in (directory, directory / 'vendor'):
            folder.mkdir(mode=0o700)
        for path, body in ((directory / 'claude', b'bundled baseline fixture'),
                           (directory / 'vendor' / 'companion', b'bundled companion fixture')):
            path.write_bytes(body)
            path.chmod(0o500)
        pin = ship.ProgramPin(forms.PROGRAM, directory / 'claude',
                              program_bundle.bundle_digest(directory, Path('claude')), directory)
    elif form == 'admission':
        pin = replace(pin, admission_sha256='a' * 64)
    elif form == 'candidate':
        # The origin's declared candidate has the very flat name the private ship stages its candidate under.
        path = programs / f'claude-{world.candidate.version}'
        path.write_bytes(world.body)
        path.chmod(0o500)
        candidates = {forms.PROGRAM: ship.ProgramPin(forms.PROGRAM, path, world.candidate.sha256)}
    return {forms.PROGRAM: pin}, candidates


PIN_FORMS = ('file', 'bundle', 'admission', 'candidate')


@pytest.mark.parametrize('form', PIN_FORMS)
def test_disposable_host_uses_normal_pin_pool_and_seat_entries_without_launch(world, tmp_path, monkeypatch, form):
    configuration = tmp_path / 'empty-subscription-config'
    configuration.mkdir()
    pins, candidates = declared_form(world, form)
    origin = ship.Ship(world.origin.folder, 'origin', 'operator', world.origin.folder, {
        'subscription': ship.Pool('subscription', 'anthropic', config_dir=configuration),
        'paid-key': ship.Pool('paid-key', 'anthropic', api_key='synthetic-key-reference'),
    }, {}, {}, program_pins=pins, program_candidates=candidates)
    selected = []
    lifecycle = []

    def choose_pool(origin, adapter):
        assert isinstance(adapter, ClaudeHarness) and set(origin.pools) == {'subscription'}
        return origin.pools['subscription'], None

    private = SimpleNamespace(_private=True, _owned=object(), _closed=False,
                              run=lambda *words: lifecycle.append(('tmux', *words)), panes=lambda session: [])

    @contextmanager
    def temporary(copied, tmux, spec, orders, purpose, *, check_inbox=False, check_watch=False):
        assert check_inbox and check_watch  # the private seat registers its own inbox and its watch
        assert tmux is private and spec.remote_control and spec.pools == ('subscription',)
        assert copied.folder != origin.folder and copied.workspace.is_relative_to(copied.folder)
        # The same artifact in the origin's own form, verified as staged; no admission or candidate comes with it.
        staged, declared = copied.program_pins[forms.PROGRAM], pins[forms.PROGRAM]
        assert staged.verified().read_bytes() == declared.path.read_bytes()
        assert staged == replace(declared.for_ship(copied.folder), admission_sha256=None)
        assert (staged.bundle is not None) == (form == 'bundle') and copied.program_candidates == {}
        assert orders == [] and purpose == 'release qualification'
        def up(*, resume):
            lifecycle.append(('up', resume))

        yield SimpleNamespace(ship=copied, tmux=tmux, spec=spec, name=spec.name, up=up, first_message=lambda: (None, []),
                              record=lambda: tmp_path / 'joined.jsonl', session=SimpleNamespace(title=spec.session))

    def resumed(copied, spec, tmux):
        assert tmux is private
        assert copied.program_pins[forms.PROGRAM].sha256 == world.candidate.sha256
        assert ship.load(copied.folder).program_pins == copied.program_pins
        return SimpleNamespace(name=spec.name, restart=lambda *, strict: lifecycle.append(('restart', spec.name, strict)),
                               harness=SimpleNamespace(session_id=lambda path: SESSION),
                               first_message=lambda **options: (None, []))

    monkeypatch.setattr(check, 'check_pool', choose_pool)
    monkeypatch.setattr(seat, 'temporary_seat', temporary)
    class Resumed(seat.Seat):  # launched() reads through the class name: a stand-in keeps the real class's methods
        def __new__(cls, *args):
            return resumed(*args)
    monkeypatch.setattr(seat, 'Seat', Resumed)
    with release.verified_executable(origin.runtime, world.candidate) as stream, \
            chosen_for('subscription', tmp_path / qualification.SUBSCRIPTION):
        with qualification.private_seat(origin, world.candidate, stream, tmux=private, folder=tmp_path / 'disposable') as private_seat:
            pin = private_seat.candidate_pin
            selected.append(pin)
            assert private_seat.baseline.name.startswith('release-check-') and pin.verified().read_bytes() == world.body
            assert private_seat.start().name == private_seat.resume().name
    assert len(selected) == 1
    # The session is held by its placeholder before the restart closes the seat's only window (retry 2 of 2.1.333).
    held = ('tmux', 'new-window', '-d', '-t', f'={private_seat.baseline.spec.session}:', '-n', 'qd', 'cat')
    assert lifecycle == [('up', False), held,
                         ('restart', private_seat.baseline.name, (forms.PROGRAM, world.candidate.sha256))]



@pytest.mark.parametrize('form', PIN_FORMS)
def test_each_declared_pin_form_claims_and_completes_its_one_attempt(world, form):
    world.origin.program_pins, world.origin.program_candidates = declared_form(world, form)
    world.pin = world.origin.program_pins[forms.PROGRAM]  # the generated evidence names the declared baseline
    transport = Transport(world)
    assert run(world, transport).state == EVIDENCE_STATE and transport.opened == 1


def test_a_declaration_the_private_ship_cannot_carry_is_refused_before_the_claim(world):
    pools = world.origin.pools
    world.origin.pools = {'paid-key': ship.Pool('paid-key', 'anthropic', api_key='synthetic-key-reference')}
    transport = Transport(world)
    assert run(world, transport) == qualification.Result('held', 'preflight', (qualification.NO_PRIVATE_POOL,))
    assert transport.opened == 0 and not (world.folder / 'started.json').exists()
    # The attempt was not spent: the corrected declaration claims it.
    world.origin.pools = pools
    assert run(world, transport).state == EVIDENCE_STATE and transport.opened == 1


def test_configured_admission_rereads_only_claude_records_and_attribution_evidence(world, tmp_path, monkeypatch):
    result = run(world)
    w = accounting_world(tmp_path / 'accounting', monkeypatch, records=('first', 'second'))
    first, second = w.paths
    w.owned[second] = replace(w.owned[second], name=forms.PROGRAM)
    registry = w.seat.trusted / 'record-readers.jsonl'
    rows = [json.loads(line) for line in registry.read_text().splitlines()]
    registry.write_text(''.join(json.dumps(dict(row, harness=forms.PROGRAM if row['record'] == str(second) else 'fake'))
                                + '\n' for row in rows))
    native_get = harness.get
    monkeypatch.setattr(harness, 'get', lambda name: w.seat.harness if name == forms.PROGRAM else native_get(name))
    w.svc.account_records()
    assert w.reads == [first, second]
    prior_inputs = sorted(w.input_reads)
    shutil.copytree(world.origin.runtime / 'program-releases', w.svc.runtime / 'program-releases')
    w.svc.ship = SimpleNamespace(runtime=w.svc.runtime, program_pins={
        forms.PROGRAM: ship.ProgramPin(forms.PROGRAM, w.svc.runtime / 'programs' / 'claude-qualified',
                                      world.candidate.sha256, admission_sha256=result.admission),
    })
    w.svc.account_records()
    assert w.reads == [first, second, second]
    assert sorted(w.input_reads) == sorted([*prior_inputs, second])


@pytest.mark.parametrize('case', ['absent', 'conflicting', 'too-long'])
def test_normal_collector_owns_an_explicit_runtime_socket(private_socket_root, monkeypatch, case):
    # Match a 52-byte ship runtime, as the invented Halcyon ship has. A longer test
    # anchor still exercises the same path separation.
    length = SOCKET_LIMIT if case == 'too-long' else 52
    padding = max(1, length - len(os.fsencode(private_socket_root / 'runtime')) - 1)
    folder = private_socket_root / (case[0] * padding)
    world = staged_world(folder)
    runtime = world.origin.runtime
    assert len(os.fsencode(runtime)) == max(length, len(os.fsencode(private_socket_root / 'q' / 'runtime')))
    ambient = private_socket_root / 'ambient'
    ambient.mkdir()
    if case == 'absent':
        monkeypatch.delenv('TMUX_TMPDIR', raising=False)
    else:
        monkeypatch.setenv('TMUX_TMPDIR', str(ambient))
    monkeypatch.setenv('LANG', 'C')
    monkeypatch.setenv('HTTPS_PROXY', 'https://fixture.invalid:8443')
    monkeypatch.setenv('CLAUDE_CODE_CHILD_SESSION', 'fixture-child')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '/fixture/caller/config')
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://override.invalid')
    monkeypatch.setenv('QD_SEAT', 'caller')
    config = folder / 'empty-subscription-config'
    config.mkdir()
    origin = ship.Ship(folder, 'origin', 'operator', folder,
                       {'subscription': ship.Pool('subscription', 'anthropic', config_dir=config)}, {}, {},
                       program_pins=world.origin.program_pins,
                       release_qualification=qualification.Declaration('test-sweep.timer', 'captain', 'desk', {}))
    monkeypatch.setattr(qualification, 'observe_sweep', lambda *_: world.sweep)
    socket_receipt = world.folder / 'socket.json'
    observed = []
    stopped = []
    open_collector = collector.open_collector

    @contextmanager
    def observe_stop(*args):
        try:
            with open_collector(*args) as opened:
                yield opened
        except Exception as error:
            stopped.append(error)
            raise

    monkeypatch.setattr(collector, 'open_collector', observe_stop)

    def stop_before_launch(self, ticket):
        server = self.host.baseline.tmux
        endpoint = Path(server.socket)
        observed.append(endpoint)
        assert ticket.step == forms.Step.BASELINE_START
        assert endpoint.parent.parent == runtime and endpoint.is_socket()
        assert socket_bytes(endpoint) <= SOCKET_LIMIT
        assert stat.S_IMODE(endpoint.parent.stat().st_mode) == 0o700
        assert server.run('display-message', '-p', '#{socket_path}').strip() == str(endpoint)
        target = f'={self.host.baseline.spec.session}:'
        assert server.run('show-options', '-v', '-t', target, 'default-size').strip() == '120x50'
        assert json.loads(socket_receipt.read_bytes()) == {'contract': forms.CONTRACT, 'socket': str(endpoint)}
        environment = dict(line.split('=', 1) for line in server.run('show-environment', '-g').splitlines()
                           if '=' in line)
        assert environment['LANG'] == 'C'
        assert environment['HTTPS_PROXY'] == 'https://fixture.invalid:8443'
        assert not {'CLAUDE_CODE_CHILD_SESSION', 'ANTHROPIC_BASE_URL', 'QD_SEAT'} & environment.keys()
        # The caller's own homes never reach it: HOME, the XDG roots and every program's home variable are the
        # attempt's private roots, inside its scratch, which the attempt's teardown removes.
        scratch = Path(environment[version_reading.PRIVATE_ROOT])
        assert scratch.parent == world.folder and scratch.name.startswith('witness-')
        names = environment[version_reading.PRIVATE_NAMES].split(':')
        assert sorted(names) == sorted(daily_live.home_names()) and {'HOME', 'CLAUDE_CONFIG_DIR'} <= set(names)
        assert all(environment[name] == str(scratch / 'private-home' / name.lower()) for name in names)
        assert environment['CLAUDE_CONFIG_DIR'] != '/fixture/caller/config'
        assert server.session_environment(self.host.baseline.spec.session, 'QD_SHIP') == str(
            self.host.baseline.ship.folder)
        # A later client's desktop settings have the same filtered environment as the creator.
        monkeypatch.setenv('DISPLAY', ':fixture-late')
        another = server.new_session('fixture-copy')
        assert server.session_environment('fixture-copy', 'DISPLAY') != ':fixture-late'
        server.kill_session_id(another)
        assert not list(ambient.iterdir())
        raise qualification.Stop('sign-in required')

    monkeypatch.setattr(collector.Collector, 'start', stop_before_launch)
    try:
        result = qualification.run_pending(origin, clock=lambda: world.now)
        assert qualification.saved_result(runtime, world.candidate.sha256) == result
        assert result.state == 'held'
        assert not list(world.folder.glob('witness-*'))
        assert not list(runtime.glob('qd-pt-*'))
        assert not list(ambient.iterdir())
        assert os.environ.get('TMUX_TMPDIR') == (None if case == 'absent' else str(ambient))
        assert os.environ['CLAUDE_CONFIG_DIR'] == '/fixture/caller/config'
        home = json.loads((world.folder / collector.PRIVATE_HOME).read_bytes())
        assert home['contract'] == forms.CONTRACT and sorted(home['home']) == sorted(collector.HOME_STAGES)  # canonical: keys sorted
        if case == 'too-long':
            assert home['home'] == dict.fromkeys(collector.HOME_STAGES, 'not observed')  # never 'private' unseen
            assert not observed and not socket_receipt.exists()
            shapes = json.loads((world.folder / qualification.RECORD_SHAPES).read_bytes())
            assert shapes['saved_prefix'] == {'status': 'unavailable'}
            assert shapes['before_cleanup'] == {'status': 'unavailable'}
            assert result.stage == 'private preparation' and result.details[0] == 'private tmux path too long'
            assert not list(world.folder.glob('[0-9][0-9].json'))
            reports = post.Store(runtime).all()
            assert {message.to for message in reports} == {'captain', 'desk'}
            assert all('The reason was private tmux path too long.' in message.body for message in reports)
        else:
            # Its server was judged before any program; the start was stopped before a launch was judged.
            assert home['home']['server'] == 'private' and home['home']['launch'] == 'not observed'
            assert home['home']['probes'] in ('private', 'not observed')
            assert len(observed) == 1 and not observed[0].parent.exists(), stopped
            assert json.loads(socket_receipt.read_bytes()) == {'contract': forms.CONTRACT, 'socket': str(observed[0])}
            assert result.stage == forms.Step.BASELINE_START and result.details[0] == 'sign-in required'
            assert [json.loads(ticket.read_bytes()) for ticket in world.folder.glob('[0-9][0-9].json')] == [
                {'contract': forms.CONTRACT, 'stage': forms.Step.BASELINE_START,
                 'baseline_inputs': 0, 'candidate_inputs': 0, 'children': 0}]
    finally:
        if not list(runtime.glob('qd-pt-*')):
            world.staged.parent.chmod(0o700)
            shutil.rmtree(folder)
        ambient.rmdir()


START_HOLDS = {
    'no-composer': 'baseline composer unproved',
    'wrong-geometry': 'baseline composer unproved',
    'login-screen': 'sign-in required',
    'launch-changed-at-ready': 'qualification launch changed',
    'implicit-opening': 'launch failed',
    'unbound-fresh-launch': 'launch failed',
}
# A fresh launch without its conversation pair is not the seat's own launch, whatever else matches.
LAUNCH_CAUSES = {'implicit-opening': 'arguments', 'unbound-fresh-launch': 'conversation binding'}
TURN_HOLDS = {
    'guard-before-reservation': 'old sweep is running',
    'join-lost-before-submit': 'baseline record changed',
    'launch-changed-before-submit': 'qualification launch changed',
    'changed-draft': 'exact submission unconfirmed',
    'working-draft': 'exact submission unconfirmed',
    'stale-draft-after-wait': 'exact submission unconfirmed',
    'competing-record': 'baseline record ambiguous',
    'unreadable-inventory': 'baseline record unreadable',
    'partial-record': 'baseline record tail still pending',
    'tail-before-enter-stuck': 'baseline record tail still pending',
    'foreign-session': 'baseline record contradictory',
    'malformed-before-paste': 'baseline record malformed',
    'unknown-send': 'baseline submit transport unconfirmed',
    'no-prefix': 'baseline record changed',
    'no-new-record': 'baseline record file still missing',
    'join-replaced': 'baseline record changed',
    'join-rewritten': 'baseline record changed',
    'tail-partial': 'baseline record tail still pending',
    'undated-only': 'baseline record still undated',
    'rewrite-pending-tail': 'baseline record changed',
    'post-unreadable': 'baseline record unreadable',
    'post-ambiguous': 'baseline record ambiguous',
    'post-malformed': 'baseline record malformed',
    'post-launch-changed': 'qualification launch changed',
    'post-bad-duration': 'baseline record contradictory',
    'guard-after-enter': 'old sweep is running',
    'cleanup-read-failure': 'baseline record tail still pending',
    'cleanup-fails': 'private transport failed',
    'unproved-baseline': 'baseline evidence unproved',
    'unlinked-usage': 'baseline evidence unproved',
    'unlinked-close': 'baseline evidence unproved',
    'stale-baseline': 'baseline record contradictory',
    'duplicate-baseline': 'baseline record contradictory',
    'wrong-input': 'baseline record contradictory',
    'wrong-version': 'baseline record contradictory',
    'wrong-session': 'baseline record contradictory',
    'startup-attachments-2ms': 'baseline record contradictory',
    'oversized-record': 'baseline record oversized',
}
NO_BASELINE_SUBMIT = {
    'guard-before-reservation', 'join-lost-before-submit', 'launch-changed-before-submit', 'changed-draft', 'working-draft', 'competing-record',
    'unreadable-inventory', 'partial-record', 'foreign-session', 'tail-before-enter-stuck', 'stale-draft-after-wait',
    'unknown-send', 'malformed-before-paste',
}
REMOTE_CASES = {
    'remote-baseline-absent': qualification.REMOTE_DISCONNECTED,
    'remote-candidate-absent': qualification.REMOTE_DISCONNECTED,
    'remote-candidate-unreadable': qualification.REMOTE_UNREADABLE,
    'remote-candidate-contradictory': qualification.REMOTE_CONTRADICTORY,
}
RESUME_HOLDS = {
    'candidate-wrong-geometry': 'candidate composer unproved',
    'unavailable-resume': 'resumed record unavailable',
    'resume-replaced': 'resumed record identity changed',
    'resume-session': 'resumed record identity changed',
    'resume-rewrite': 'baseline prefix changed',
}


@pytest.mark.parametrize('missing', [None, 'wrapped-paste', 'ambiguous', 'rewritten-prefix', 'changed-inode',
                                     'manual-compact', 'late-append', 'no-record', 'startup-appends', 'absent-then-startup',
                                     'tail-completes', 'undated-record', 'tail-before-enter', 'dated-during-join',
                                     'record-advances-during-poll', 'partial-first-row', 'dated-tail-without-newline',
                                     'startup-attachments-early',
                                     'startup-measured-undated', 'startup-measured-dated',
                                     *START_HOLDS, *TURN_HOLDS, *RESUME_HOLDS, *REMOTE_CASES])
def test_staged_service_entry_uses_private_collector_then_saves_evidence_or_posts_one_hold(
        world, tmp_path, monkeypatch, missing):
    folder = world.origin.folder
    conf = tmp_path / 'empty-pool'
    conf.mkdir()
    receipts = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    declaration = ''
    for table, values in (
        ('ship', {'name': 'origin', 'workspace': str(folder)}),
        ('pools.subscription', {'provider': 'anthropic', 'config_dir': str(conf)}),
        ('programs.claude', {'path': str(world.pin.path.relative_to(folder)), 'sha256': world.pin.sha256}),
        ('release_qualification', {'sweep_timer': 'harness-sweep.timer', 'captain': 'captain', 'desk': 'desk'}),
        ('release_qualification.witnesses', receipts),
        ('sessions.crew', {'title': 'Crew'}),
        ('seats.captain', {'harness': 'claude', 'session': 'crew', 'pool': ['subscription']}),
        ('seats.desk', {'harness': 'claude', 'session': 'crew', 'pool': ['subscription']}),
    ):
        for key, value in values.items():
            declaration = ship.edit(declaration, table, key, value)
    (folder / 'ship.toml').write_text(declaration)
    origin = ship.load(folder)
    assert not origin.release_sources
    assert qualification.run_pending(replace(origin, release_qualification=None)) is None

    state = SimpleNamespace(due=299, active='inactive', submits=[], local_commands=[], restarted=False, cleaned=0,
                            already_released=False,
                            elapsed=0, pending_append=None, baseline_append=None, fresh_appended=False, resumed=False,
                            replaced_pid=False, baseline_keys=0, baseline_pastes=0, shape_bytes=None,
                            baseline_boundary=None, post_reads=0, baseline_turn_bytes=None, measured_sizes=None)
    shape_path = world.folder / qualification.RECORD_SHAPES
    private = SimpleNamespace(_private=True, _owned=object(), _closed=False,
                              socket=str(folder / 'runtime' / 'fake-socket' / 's'))

    def close():
        private._closed = True
        state.cleaned += 1
        return True

    private.close = close

    def geometry(*words):
        if words == ('show-environment', '-g'):  # the server's own environment, as it was born with it
            return ''.join(f'{name}={value}\n' for name, value in state.server_environment.items())
        assert words[:2] in (('set-option', '-t'), ('new-window', '-d')), words
        if words[0] == 'new-window':  # the session held across a restart (held_session), by its placeholder alone
            assert words[2] == '-t' and words[3].startswith('=qd-release-check-') and words[3].endswith(':')
            assert words[4:] == ('-n', qualification.PLACEHOLDER, 'cat')
            state.held = getattr(state, 'held', 0) + 1
            return ''
        assert words[2].startswith('=qd-release-check-')
        assert words[2].endswith(':')
        assert words[3:] == ('default-size', '120x50')

    private.run = geometry
    private.panes = lambda session: []
    def private_server(path, *, use_environment, environment):
        assert path == origin.runtime and not use_environment
        state.server_environment = environment
        return private

    monkeypatch.setattr(collector.Tmux, 'private', private_server)
    monkeypatch.setattr(collector, 'operator_program', lambda: OPERATOR)
    monkeypatch.setattr(collector, 'process_alive', lambda *_: not private._closed and not state.replaced_pid)
    from quarterdeck import usage_cache
    reading = usage_cache.Reading('subscription', '5h', 0.24, '2031-03-01T05:00:00+00:00', moment(9), False, None,
                                  None, None, None, None)
    # The origin's ledger reading for the pool, as status reads it (the private seat shares that pool).
    monkeypatch.setattr(watch, 'headline_readings', lambda ship, *, pools=None: [
        dict(pool='subscription', reading=reading, complete=True, current=True)] if pools == {'subscription'} else [])
    monkeypatch.setattr(unit_hold, '_show', lambda name, *_:
                        {'ActiveState': 'active', 'SubState': 'waiting', 'Unit': 'harness-sweep.service', 'WakeSystem': 'no'}
                        if name.endswith('.timer') else {'ActiveState': state.active})
    monkeypatch.setattr(unit_hold, '_timer_remaining', lambda *_: state.due * 1_000_000)

    def advance(seconds):
        state.elapsed += seconds
        if state.baseline_append is not None:
            assert state.submits == ([] if missing in ('tail-before-enter', 'stale-draft-after-wait') else [native.BASELINE])
            assert not (world.folder / '02.json').exists()
            append, state.baseline_append = state.baseline_append, None
            append()  # an append may queue the next one: the measured startup grows over several polls
        if state.pending_append is not None:
            assert state.submits == [native.BASELINE, native.WRAPPED]
            next_step = list(forms.Step).index(forms.Step.CANDIDATE_QUEUE)
            assert not (world.folder / f'{next_step:02d}.json').exists()
            state.pending_append()
            state.pending_append = None
            state.fresh_appended = True

    monkeypatch.setattr(collector, 'time', SimpleNamespace(monotonic=lambda: state.elapsed, sleep=advance))
    iterdir = Path.iterdir

    def records_directory(path):
        fail = missing == 'unreadable-inventory' or (missing == 'post-unreadable' and state.submits == [native.BASELINE])
        if fail and path.name == 'projects' and path.is_relative_to(world.folder):
            raise PermissionError('private directory failure marker')
        return iterdir(path)

    monkeypatch.setattr(Path, 'iterdir', records_directory)
    read_bytes = collector.read_bytes

    def read_advancing_file(path, bound):
        value = read_bytes(path, bound)
        if missing == 'record-advances-during-poll' and state.submits == [native.BASELINE]:
            state.post_reads += 1
            if state.post_reads == 2:
                with path.open('a') as stream:
                    stream.write(jsonl(old_rows()))
        return value

    monkeypatch.setattr(collector, 'read_bytes', read_advancing_file)
    capture = collector.Collector.capture

    def capture_baseline(instance, name, fields):
        if name == 'baseline-turn':
            state.baseline_boundary = fields['submission']
            state.baseline_turn_bytes = len(forms.canonical(fields))
        proof = capture(instance, name, fields)
        if missing == 'guard-before-reservation' and name == 'baseline-ready' and proof is not None:
            state.active = 'active'
        return proof

    monkeypatch.setattr(collector.Collector, 'capture', capture_baseline)

    class PrivateSeat(seat.Seat):
        def __init__(self, copied, spec, tmux, *, resumed=False):
            super().__init__(copied, spec, tmux)
            # The reader scans every project folder of the home, so the folder name is the fixture's own: one
            # derived from the temporary path could pass the 255-byte name limit under a longer test root.
            self.raw = self.home / 'projects' / 'qualification-workspace' / (SESSION + '.jsonl')
            self.resumed = resumed

        def publish_launch(self):
            seen = launch(world, not self.resumed)
            if state.restarted:
                seen.update(pid=102, start='3000', at=moment(34))
            spec = self.adapter_spec()
            brief = self.ship.runtime / 'brief' / f'{self.name}.md'
            native_launch = self.harness.launch(spec, self.pool, self.home, brief, seen['resume'], None)
            assert spec.cwd == self.ship.workspace
            assert Path(native_launch.env['CLAUDE_CONFIG_DIR']) == self.raw.parents[2]
            if seen['resume'] is None and missing != 'unbound-fresh-launch':
                # As the seat's own fresh launch does: the new conversation's scratch binding, registered first.
                from quarterdeck.harness import scratch
                from uuid import UUID
                binding = scratch.Binding(self.folder, self.trusted / scratch.BINDINGS, UUID(SESSION), True)
                if not binding.marker.exists():
                    binding.prepare(self.name)
                native_launch = binding.apply(native_launch)
            receipt = seat.Launched(seen['pane'], seen['pid'], seen['at'], self.pool.name, seen['resume'],
                                    list(native_launch.argv), seen['version'], self.spec.harness, start=seen['start'])
            self.planned_launch = (seen['resume'], None)  # as the seat's own plan records it: no opening
            if missing == 'implicit-opening':
                receipt.argv.append('Unreserved opening')
            receipt.write(self.trusted / trusted_files.LAUNCH)

        def register_bridge(self, rows):
            seen = launch(world, not self.resumed)
            if state.restarted:
                seen.update(pid=102, start='3000', at=moment(34))
            path = self.home / 'sessions' / f"{seen['pid']}.json"
            path.parent.mkdir(exist_ok=True)
            fields = bridge_registration(seen, rows)
            if self.resumed and missing == 'remote-candidate-contradictory':
                fields['pid'] += 1
            path.write_text('{' if self.resumed and missing == 'remote-candidate-unreadable' else json.dumps(fields))

        def first_message(self, **options):
            return None, []

        def up(self, *, resume):
            assert not resume and not self.resumed
            self.publish_launch()
            self.raw.parent.mkdir(parents=True)
            (self.home / '.claude.json').write_text('{"hasSeenAutoDefaultNudge": true}')
            rows = startup_rows()
            if missing == 'undated-record':
                self.append(rows[:1])
                assert self.join().record is None
            elif missing == 'partial-record':
                self.raw.write_text(jsonl(rows).rstrip('\n'))
            elif missing == 'foreign-session':
                self.append([rows[0], dict(rows[-2], sessionId='foreign-native-session')])
            elif missing == 'malformed-before-paste':
                self.raw.write_text('{private-malformed-row-marker}\n')
            elif missing == 'remote-baseline-absent':
                self.append([row('system', 0, 'startup', subtype='info')])
            elif missing not in ('no-record', 'no-new-record', 'startup-appends', 'absent-then-startup',
                                 'undated-only', 'dated-during-join', 'partial-first-row', 'dated-tail-without-newline',
                                 'startup-measured-undated', 'startup-measured-dated', 'oversized-record'):
                self.append(rows)
                self.register_bridge(rows)
                if missing == 'competing-record':
                    self.raw.with_name('other.jsonl').write_text(jsonl(rows))

        def restart(self, *, strict):
            assert self.resumed and self.raw.is_file()
            assert strict == (forms.PROGRAM, world.candidate.sha256)
            if state.resumed:  # the same-version restart of the restart step: the candidate stopped and resumed
                state.restarted = True
                self.publish_launch()
                if missing != 'remote-candidate-absent':
                    rows = bridge_rows(baseline=False)
                    rows[1].update(uuid='last-status', timestamp=moment(35))
                    event = rows[2]['records'][0]
                    event['event_id'] = event['event_id'][:-1] + '3'
                    self.append(rows)
                    self.register_bridge(rows)
                return
            state.resumed = True
            self.publish_launch()
            if missing == 'resume-rewrite':
                self.raw.write_text(self.raw.read_text().replace('Synthetic reply', 'Private rewrite value'))
            elif missing == 'resume-replaced':
                replacement = self.raw.with_suffix('.new')
                replacement.write_bytes(self.raw.read_bytes())
                replacement.replace(self.raw)
            elif missing == 'resume-session':
                self.raw.write_text(jsonl([dict(item, sessionId='foreign-native-session')
                                           for item in [*startup_rows(), *old_rows()]]))
            elif missing == 'late-append':
                self.append([
                    end(4, 'late-duration-id', 'old-end'),
                    dict(type='data-flow-records', v=1, sessionId=SESSION, snapshot=True,
                         records=[dict(response_id='private-native-response', mark_sent_by='private-native-sender')]),
                    row('attachment', 6, 'late-attachment-id', 'late-duration-id',
                        attachment={'type': 'prompt_snapshot', 'content': 'private prompt snapshot',
                                    'runtime-key-with-native-id': 'private value'}),
                ])
            if missing != 'remote-candidate-absent':
                rows = bridge_rows(baseline=False)
                self.append(rows)
                self.register_bridge(rows)

        def pane(self):
            bound = self.launched()
            narrow = missing == 'wrong-geometry' or missing == 'candidate-wrong-geometry' and self.resumed
            width = 119 if narrow else 120
            return SimpleNamespace(id=bound.pane, pid=bound.pid, width=width, height=50, dead=False, in_mode=False)

        def join(self, **kwargs):
            joined = super().join(**kwargs)
            if (missing == 'dated-during-join' and state.submits == [native.BASELINE]
                    and joined.reason == 'no record yet' and state.baseline_append is not None):
                state.baseline_append()
                state.baseline_append = None
            return joined

        def record(self):
            if missing == 'cleanup-read-failure' and state.submits:
                raise RuntimeError('private cleanup read marker')
            if self.resumed and missing == 'unavailable-resume':
                return None
            gate = self.ship.workspace / '.qualification-release'
            if gate.exists() and not state.already_released:
                self.append(candidate_rows()[3:-2])
                state.already_released = True
            return super().record()

        def append(self, rows):
            with self.raw.open('a') as stream:
                stream.write(jsonl(rows))

    @contextmanager
    def temporary(copied, tmux, spec, orders, purpose, *, check_inbox=False, check_watch=False):
        assert check_inbox and check_watch
        assert tmux is private
        assert spec.remote_control and spec.pools == ('subscription',)
        assert 'PreToolUse' in spec.settings['hooks']
        assert copied.workspace.is_relative_to(world.folder) and not orders
        spec = replace(spec, temporary=True)
        treated = replace(copied, seats={spec.name: spec}, sessions={spec.session: ship.Session(spec.session, spec.session)})
        instance = PrivateSeat(treated, spec, tmux)
        try:
            yield instance
        finally:
            state.shape_bytes = shape_path.read_bytes()
            assert instance.raw.exists() == (missing not in ('no-new-record', 'no-prefix', 'join-lost-before-submit'))
            # As the real teardown does once the program is proved ended: its launch record goes, then its home.
            (instance.trusted / trusted_files.LAUNCH).unlink(missing_ok=True)
            shutil.rmtree(instance.home, ignore_errors=True)
            if missing == 'cleanup-fails':
                raise RuntimeError('private cleanup failure marker')

    class Wire(Door):
        """Raise no process. Deliver the prescribed native records at each transport event."""

        def __init__(self, private_seat):
            super().__init__(private_seat)
            self.draft = ''
            self.working_draft = False
            if not private_seat.resumed:
                private.paste = self.paste_baseline
                private.keys = self.send_baseline
                private.pane = lambda _: self.seat.pane()

        def screen(self):
            working = (native.WRAPPED in state.submits and not state.already_released
                       and not (self.seat.ship.workspace / '.qualification-release').exists())
            self.captured_pane = self.seat.pane()
            self.captured_text = WORKING if working or missing == 'no-composer' else READY
            if missing == 'login-screen':
                self.captured_text += 'Not logged in\n'
            if missing == 'launch-changed-at-ready':
                state.replaced_pid = True
            screen = self.seat.harness.screen(self.captured_text)
            if self.draft:
                screen = replace(screen, box=self.draft, working=self.working_draft)
            return screen

        def matches(self, box, screen):
            return box.matches(screen.box)

        def reading(self, screen):
            return SimpleNamespace(open=screen.box == '')

        def append_wrapped(self):
            rows = candidate_rows()[:2]
            if missing == 'ambiguous':
                rows.append(dict(wrapped_root(), uuid='another-wrapped'))
            elif missing == 'rewritten-prefix':
                self.seat.raw.write_text(self.seat.raw.read_text().replace('earlier-wrapped', 'changed-wrapped'))
            elif missing == 'changed-inode':
                replacement = self.seat.raw.with_suffix('.replacement')
                replacement.write_bytes(self.seat.raw.read_bytes())
                replacement.replace(self.seat.raw)
            self.seat.append(rows)

        def paste_baseline(self, pane, payload):
            assert pane == self.seat.pane().id
            assert payload == native.BASELINE and not self.draft and not state.submits
            state.baseline_pastes += 1
            self.draft = payload
            if missing in ('tail-before-enter', 'tail-before-enter-stuck', 'stale-draft-after-wait'):
                raw = jsonl([dict(type='custom-title', sessionId=SESSION, customTitle='Private tail')])
                with self.seat.raw.open('a') as stream:
                    stream.write(raw[:1])

                def finish_before_enter():
                    with self.seat.raw.open('a') as stream:
                        stream.write(raw[1:])
                    if missing == 'stale-draft-after-wait':
                        self.draft = 'private changed draft marker'

                if missing != 'tail-before-enter-stuck':
                    state.baseline_append = finish_before_enter
            if missing == 'join-lost-before-submit':
                self.seat.raw.unlink()
            if missing == 'launch-changed-before-submit':
                state.replaced_pid = True

        def submit(self, pane, *, before_enter=None):
            if missing == 'changed-draft':
                self.draft = 'private changed draft marker'
            if missing == 'working-draft':
                self.working_draft = True
            return super().submit(pane, before_enter=before_enter)

        def send_baseline(self, pane, key):
            assert pane == self.seat.pane().id and key == 'Enter'
            assert self.draft == native.BASELINE and not state.submits
            state.baseline_keys += 1
            if missing == 'unknown-send':
                raise TmuxError('private key-send error marker')
            self.draft = ''
            state.submits.append(native.BASELINE)
            if missing == 'no-prefix':
                self.seat.raw.unlink()
            elif missing in ('startup-measured-undated', 'startup-measured-dated', 'oversized-record'):
                # Missing at Enter, then the measured first write: undated as ordered, or dated as the program's
                # startup attachments and the typed root are, with the turn still open.
                rows = startup_rows()
                # Undated, the padding precedes the bridge pointer: the pointer, its status and its link event stay
                # one run, as the program writes them.
                head = rows[:5] if missing != 'startup-measured-dated' else [*rows, old_rows()[0]]
                sizes = list(MEASURED_SIZES if missing != 'oversized-record' else [collector.RECORD_BYTES + 1])
                state.measured_sizes = []

                def grow():
                    if not self.seat.raw.exists():
                        self.seat.append(head)
                    self.seat.append(snapshot_rows(self.seat.raw, sizes.pop(0)))
                    state.measured_sizes.append(self.seat.raw.stat().st_size)
                    state.baseline_append = grow if sizes else finish if missing != 'oversized-record' else None

                def finish():
                    rest = rows[5:] + old_rows() if missing == 'startup-measured-undated' else old_rows()[1:]
                    self.seat.append(rest)
                    self.seat.register_bridge(rows)

                state.baseline_append = grow
            elif missing in ('startup-appends', 'absent-then-startup', 'undated-only', 'guard-after-enter',
                             'dated-during-join'):
                if missing != 'absent-then-startup':
                    self.seat.append(startup_rows()[:1])

                def finish_startup():
                    start = 0 if missing == 'absent-then-startup' else 1
                    self.seat.append(startup_rows()[start:] + old_rows())
                    self.seat.register_bridge(startup_rows())

                if missing in ('startup-appends', 'absent-then-startup', 'dated-during-join'):
                    state.baseline_append = finish_startup
                if missing == 'guard-after-enter':
                    state.active = 'active'
            elif missing in ('partial-first-row', 'dated-tail-without-newline'):
                rows = startup_rows()
                raw = jsonl(rows[:7])
                split = 1 if missing == 'partial-first-row' else len(raw) - 1
                self.seat.raw.write_text(raw[:split])

                def finish_first_rows():
                    with self.seat.raw.open('a') as stream:
                        stream.write(raw[split:] + jsonl(rows[7:] + old_rows()))
                    self.seat.register_bridge(rows)

                state.baseline_append = finish_first_rows
            elif missing in ('tail-completes', 'tail-partial', 'rewrite-pending-tail', 'cleanup-read-failure',
                             'cleanup-fails'):
                raw = jsonl(old_rows())
                with self.seat.raw.open('a') as stream:
                    stream.write(raw[:2])

                def finish_tail():
                    if missing == 'rewrite-pending-tail':
                        prior = self.seat.raw.read_bytes()
                        self.seat.raw.write_bytes(prior[:-1] + b' ')
                        return
                    with self.seat.raw.open('a') as stream:
                        stream.write(raw[2:])

                if missing in ('tail-completes', 'rewrite-pending-tail'):
                    state.baseline_append = finish_tail
            elif missing == 'post-ambiguous':
                self.seat.raw.with_name('private-second-file.jsonl').touch()
            elif missing == 'post-malformed':
                with self.seat.raw.open('a') as stream:
                    stream.write('{private-malformed-row-marker}\n')
            elif missing not in ('no-new-record', 'record-advances-during-poll'):
                rows = old_rows()
                if missing in ('startup-attachments-early', 'startup-attachments-2ms'):
                    # As the seventh witness measured: the root's startup attachments, the first two stamped early.
                    lead = 0.001 if missing == 'startup-attachments-early' else 0.002
                    chain, parent = [], rows[0]['uuid']
                    kinds = ('environment', 'model', 'deferred_tools_delta', 'agent_listing_delta')
                    for index, kind in enumerate(kinds):
                        uid = f'old-startup-{index}'
                        chain.append(row('attachment', 1 - lead if index < 2 else 1, uid, parent,
                                         attachment={'type': kind}))
                        parent = uid
                    rows[1]['parentUuid'] = parent
                    rows = [rows[0], *chain, *rows[1:]]
                if missing == 'undated-record':
                    self.seat.append(startup_rows()[1:])
                    self.seat.register_bridge(startup_rows())
                if missing == 'no-record':
                    self.seat.append(startup_rows())
                    self.seat.register_bridge(startup_rows())
                elif missing == 'join-replaced':
                    replacement = self.seat.raw.with_suffix('.replacement')
                    replacement.write_bytes(self.seat.raw.read_bytes())
                    replacement.replace(self.seat.raw)
                elif missing == 'join-rewritten':
                    self.seat.raw.write_text(self.seat.raw.read_text().replace('Synthetic seat', 'Changed title'))
                elif missing == 'post-launch-changed':
                    state.replaced_pid = True
                elif missing == 'post-bad-duration':
                    rows[-1]['durationMs'] = -1
                elif missing == 'unproved-baseline':
                    rows.pop()
                elif missing == 'unlinked-usage':
                    rows[1]['parentUuid'] = 'different-input'
                elif missing == 'unlinked-close':
                    rows[-1]['parentUuid'] = 'different-answer'
                elif missing == 'stale-baseline':
                    rows[0]['timestamp'] = moment(0.25)
                elif missing == 'duplicate-baseline':
                    rows.append(root(4, 'duplicate-input', native.BASELINE))
                elif missing == 'wrong-input':
                    rows[0]['message']['content'] = 'Other input'
                elif missing == 'wrong-version':
                    rows[0]['version'] = CANDIDATE_VERSION
                elif missing == 'wrong-session':
                    rows[0]['sessionId'] = 'foreign-native-session'
                self.seat.append(rows)

        def deliver(self, payload, *, confirm=True, verify=None, before_enter=None):
            if payload.startswith(('/effort ', '/model ')):
                # The screen step's local command: unpaid, never confirmed by a turn; its measured group follows.
                assert not confirm and verify is None and before_enter is None
                name, value = payload[1:].split(' ', 1)
                state.local_commands.append(payload)
                self.seat.append(control_rows(name, value, 10.5))
                return Delivery('typed', 'synthetic transport')
            step = next(step for step, expected in native.ACTION.items() if payload == expected)
            ticket = world.folder / f'{list(forms.Step).index(step):02d}.json'
            assert (world.folder / 'started.json').is_file() and json.loads(ticket.read_bytes())['stage'] == step
            assert confirm == (payload not in (native.BASELINE, native.WRAPPED))
            if payload == native.BASELINE:
                assert before_enter is not None
                return super().deliver(payload, confirm=confirm, verify=verify, before_enter=before_enter)
            assert verify() and payload not in state.submits
            if payload == native.WRAPPED:
                # Already present at submit, although dated within the candidate launch.
                self.seat.append([dict(wrapped_root(), uuid='earlier-wrapped', timestamp=moment(10))])
            assert verify()
            self.before_submit = self.screen()
            shown = {native.WRAPPED: FOLDED, native.QUEUE: native.QUEUE}.get(payload)
            if shown is not None:  # the measured box just before Enter: the paste folded, the short draft held
                self.captured_text = composer_text(shown)
                self.before_submit = self.seat.harness.screen(self.captured_text)
            state.submits.append(payload)
            if payload == native.WRAPPED:
                if missing != 'wrapped-paste':
                    state.pending_append = self.append_wrapped
                return Delivery('typed', 'synthetic transport')
            elif payload == native.QUEUE:
                assert state.fresh_appended
                self.seat.append(candidate_rows()[2:3])
            elif payload == native.COMPACT and missing not in ('manual-compact', 'late-append'):
                self.seat.append(candidate_rows()[-2:])
            elif payload == native.RESTART_INPUT:
                self.seat.append(restart_rows())
            return Delivery('queued' if payload == native.QUEUE else 'delivered', 'synthetic transport')

    monkeypatch.setattr(seat, 'temporary_seat', temporary)
    class Resumed(seat.Seat):  # launched() reads through the class name: a stand-in keeps the real class's methods
        def __new__(cls, *args):
            return PrivateSeat(*args, resumed=True)
    monkeypatch.setattr(seat, 'Seat', Resumed)
    monkeypatch.setattr(collector, 'Door', Wire)
    assert qualification.run_pending(origin, clock=lambda: 1000).state == 'deferred'
    state.due, state.active = 1200, 'active'
    assert qualification.run_pending(origin, clock=lambda: 1000).state == 'deferred'
    assert not world.folder.exists()

    class SynchronousSchedule:
        def tick(self, configured):
            state.result = qualification.run_pending(configured, clock=lambda: AT.timestamp() + 0.5)

    monkeypatch.setattr(qualification, 'Schedule', SynchronousSchedule)
    state.active = 'inactive'
    service = SimpleNamespace(ship=origin)
    Service.stage_program_releases(service)
    # The measured first write joins, and every record case's evidence, past MAX_CAPTURE, keeps the record bound:
    # the run passes every stage to the evidence-only end, as the ordinary run does.
    measured = missing in ('startup-measured-undated', 'startup-measured-dated')
    wrapped_hold = missing in ('wrapped-paste', 'ambiguous', 'rewritten-prefix', 'changed-inode')
    expected = list(native.ACTION.values())
    if missing in START_HOLDS:
        assert state.submits == []
        tickets = [json.loads(path.read_bytes()) for path in sorted(world.folder.glob('[0-9][0-9].json'))]
        assert tickets == [{'contract': forms.CONTRACT, 'stage': forms.Step.BASELINE_START, 'baseline_inputs': 0,
                            'candidate_inputs': 0, 'children': 0}]
    elif missing in TURN_HOLDS or missing in RESUME_HOLDS:
        assert state.submits == ([] if missing in NO_BASELINE_SUBMIT else expected[:1])
    else:
        assert state.submits == (expected[:2] if wrapped_hold else expected), state.result
    assert state.resumed == (missing not in START_HOLDS and missing not in TURN_HOLDS)
    # Each restart, the candidate's resume and the bash-restart step's, held the session first (retry 2 of 2.1.333).
    assert getattr(state, 'held', 0) == int(state.resumed) + int(getattr(state, 'restarted', False))
    attempt = json.loads(state.shape_bytes)['baseline_input_attempt']
    if missing in START_HOLDS:
        assert attempt == record_shapes.input_attempt()
    elif missing in NO_BASELINE_SUBMIT:
        assert state.baseline_keys == int(missing == 'unknown-send')
        assert attempt['poll_count'] == 0 and attempt['home_file'] == 'unseen'
        assert attempt['submit'] == ('unconfirmed' if missing == 'unknown-send' else 'never attempted')
        stage = ('guard' if missing == 'guard-before-reservation' else 'submit transport' if missing == 'unknown-send'
                 else 'before Enter' if state.baseline_pastes else 'before paste')
        if missing == 'guard-before-reservation':
            assert not (world.folder / '01.json').exists()
            assert attempt['hold'] == 'old sweep is running'
        assert attempt['stage'] == stage
    else:
        assert state.baseline_keys == state.baseline_pastes == 1
        assert attempt['submit'] == 'returned'
        assert attempt['submit_offset_ms'] == 500
        assert attempt['polls'][0]['offset_ms'] == 0
        if missing in ('no-new-record', 'tail-partial', 'undated-only', 'cleanup-read-failure', 'cleanup-fails'):
            assert attempt['stage'] == 'post-Enter timeout'
            assert 125 <= attempt['poll_count'] <= 127
            assert len(attempt['polls']) == collector.POLL_LIMIT
            assert attempt['polls'][-1]['offset_ms'] == 25000
            outcome = {'no-new-record': 'missing file', 'undated-only': 'undated'}.get(missing, 'pending tail')
            assert {poll['outcome'] for poll in attempt['polls']} == {outcome}
            assert attempt['hold'] == ('baseline record tail still pending' if missing == 'cleanup-fails'
                                       else TURN_HOLDS[missing])
            assert attempt['file_seen'] is (missing != 'no-new-record')
        elif missing == 'guard-after-enter':
            assert attempt['stage'] == 'guard' and attempt['poll_count'] == 1
            assert attempt['hold'] == 'old sweep is running'
        elif missing == 'post-unreadable':
            assert attempt['stage'] == 'post-Enter poll' and attempt['home_file'] == 'unreadable'
            assert attempt['polls'] == [{'offset_ms': 0, 'outcome': 'unreadable', 'home_file': 'unreadable'}]
        elif missing in ('post-ambiguous', 'post-malformed', 'post-launch-changed', 'post-bad-duration'):
            outcome, presence = {
                'post-ambiguous': ('ambiguous', 'present'), 'post-malformed': ('malformed', 'present'),
                'post-launch-changed': ('changed', 'unseen'), 'post-bad-duration': ('contradictory', 'present'),
            }[missing]
            assert attempt['polls'] == [{'offset_ms': 0, 'outcome': outcome, 'home_file': presence}]
        elif missing in TURN_HOLDS:
            if missing == 'oversized-record':
                # A first write past the record's read bound is its own hold, never 'unreadable'.
                assert len(state.measured_sizes) == 1 and state.measured_sizes[0] > collector.RECORD_BYTES
                assert [poll['outcome'] for poll in attempt['polls']] == ['missing file', 'oversized']
                assert attempt['home_file'] == 'present' and state.baseline_turn_bytes is None
            assert attempt['stage'] in ('post-Enter poll', 'post-Enter timeout')
        else:
            if measured:
                # Missing at Enter; then 194, 196 and 306 KB, each read whole and still pending; then the dated
                # receipt joins, and the turn's evidence, past MAX_CAPTURE, is saved under its own bound.
                assert [low <= size <= low + 2048 for size, low in zip(state.measured_sizes, MEASURED_SIZES)] == [
                    True] * 3
                pending = 'undated' if missing == 'startup-measured-undated' else 'turn pending'
                assert [poll['outcome'] for poll in attempt['polls']] == ['missing file', *[pending] * 3, 'accepted']
                assert qualification.MAX_CAPTURE < state.baseline_turn_bytes <= qualification.RECORD_CAPTURE
                assert (state.result.stage, state.result.details) == ('complete', (EVIDENCE_DETAIL,))
            assert attempt['stage'] == 'accepted' and attempt['hold'] is None
            assert attempt['polls'][-1]['outcome'] == 'accepted'
            first = {'startup-appends': 'undated', 'absent-then-startup': 'missing file',
                     'startup-measured-undated': 'missing file', 'startup-measured-dated': 'missing file',
                     'tail-completes': 'pending tail', 'record-advances-during-poll': 'pending tail',
                     'dated-during-join': 'join pending', 'partial-first-row': 'pending tail',
                     'dated-tail-without-newline': 'pending tail'}.get(missing, 'accepted')
            assert attempt['polls'][0]['outcome'] == first
            if missing in ('undated-record', 'tail-before-enter'):
                expected_rows = startup_rows()[:1] if missing == 'undated-record' else [
                    *startup_rows(), dict(type='custom-title', sessionId=SESSION, customTitle='Private tail')]
                raw_boundary = jsonl(expected_rows).encode()
                assert state.baseline_boundary['length'] == len(raw_boundary)
                assert state.baseline_boundary['sha256'] == sha256(raw_boundary).hexdigest()
    held = missing and missing not in ('no-record', 'startup-appends', 'absent-then-startup', 'dated-during-join',
                                      'tail-completes', 'undated-record', 'tail-before-enter',
                                      'record-advances-during-poll', 'partial-first-row',
                                      'dated-tail-without-newline', 'startup-measured-undated',
                                      'startup-measured-dated', 'startup-attachments-early')
    assert (state.cleaned, state.result.state) == (1, 'held' if held else EVIDENCE_STATE), state.result.details
    first_result = state.result
    Service.stage_program_releases(service)
    assert state.cleaned == 1
    reports = post.Store(origin.runtime).all()
    assert not list(world.folder.glob('witness-*'))
    if held:
        if missing in START_HOLDS:
            reason = START_HOLDS[missing]
            assert state.result.details[0] == reason
            assert state.result.stage == forms.Step.BASELINE_START
            if missing in LAUNCH_CAUSES:  # which launch check failed, by its fixed word, in result and report
                word = LAUNCH_CAUSES[missing]
                assert state.result.details[1] == f'launch check: {word}'
                assert all(f'The launch check that failed was {word}.' in message.body for message in reports)
            else:
                assert not any(line.startswith('launch check:') for line in state.result.details)
        elif missing in TURN_HOLDS:
            reason = TURN_HOLDS[missing]
            assert state.result.details[0] == reason
            assert state.result.stage == forms.Step.BASELINE_INPUT
            assert not (world.folder / '02.json').exists()
        elif missing in RESUME_HOLDS:
            reason = RESUME_HOLDS[missing]
            assert state.result.details[0] == reason
            assert state.result.stage == forms.Step.CANDIDATE_RESUME
        elif wrapped_hold:
            reason = 'wrapped-paste'
            assert state.result.details[0] == qualification.WRAPPED_UNCONFIRMED
            assert state.result.stage == forms.Step.CANDIDATE_INPUT
        elif missing in REMOTE_CASES:
            reason = REMOTE_CASES[missing]
            remote = [name for name in ('remote-resume', 'remote-cleanup') if
                      any(line.startswith(f'{name}: {reason}') for line in state.result.details)]
            assert remote == (['remote-resume'] if missing == 'remote-baseline-absent'
                              else ['remote-resume', 'remote-cleanup'])
            # Each launch's evidence by its fixed class and branch word, the form as expected, never as observed.
            words = {'remote-baseline-absent': '; baseline missing: disconnected; resume observed: connected',
                     'remote-candidate-absent': '; baseline observed: connected; resume missing: disconnected',
                     'remote-candidate-unreadable': ('; baseline observed: connected;'
                                                     ' resume unreadable: native pointer unreadable'),
                     'remote-candidate-contradictory': ('; baseline observed: connected;'
                                                        ' resume contradictory: native pointer mismatched')}[missing]
            line = next(line for line in state.result.details if line.startswith('remote-resume:'))
            assert line == (f'remote-resume: {reason}{words} (expected: {forms.BY_NAME["remote-resume"].form})')
            assert all(f'remote-resume: {reason}' in message.body and 'baseline ' in message.body
                       for message in reports)
            assert all(item.endswith(')') and ' (expected: ' in item for item in state.result.details
                       if item.split(':')[0] in forms.BY_NAME)
            assert state.result.stage == 'evidence'
            assert not any(line.startswith('remote-wake:') for line in state.result.details)
        else:
            reason = 'manual-compact'
            assert state.result.details[0].startswith(f'{reason}:')
        assert {message.to for message in reports} == {'captain', 'desk'}
        if missing == 'cleanup-fails':
            reason = 'baseline record tail still pending'
            assert reason in state.result.details
        assert len(reports) == 2 and all(reason in message.body and '/compact' not in message.body
                                        for message in reports)

        raw = shape_path.read_bytes()
        for value in ('Reply with QD-BASELINE', 'Synthetic reply', 'Private rewrite value', 'old-reply',
                      'late-duration-id', 'late-attachment-id', 'private-native-response', 'private-native-sender',
                      'runtime-key-with-native-id', 'private prompt snapshot', 'private value',
                      'foreign-native-session', 'Private tail', 'private changed draft marker',
                      'private directory failure marker', 'private key-send error marker', 'private cleanup read marker',
                      'private cleanup failure marker', 'private-malformed-row-marker', 'private-second-file.jsonl',
                      moment(1), str(folder)):
            assert value.encode() not in raw
        assert stat.S_IMODE(shape_path.stat().st_mode) == 0o400
        shapes = json.loads(raw)
        assert shapes['format'] == 6
        resumed = shapes['resume_comparison']
        saved = shapes['saved_prefix']
        assert all('text' not in reading for kept in shapes['frames'].values()
                   for reading in (kept['first'], *kept['last'])), 'a judged frame is kept as fields alone'
        if missing == 'candidate-wrong-geometry':
            # The looser test of old accepted this frame; the evidence's own keeps the wait polling, then fails by name.
            kept = shapes['frames']['candidate ready']
            assert kept['count'] > 1 and not kept['first']['ready'] and not any(item['ready'] for item in kept['last'])
            assert kept['first']['width'] == 119 and kept['first']['box_empty'] and kept['first']['working'] is False
            assert shapes['frames']['baseline ready']['last'][-1]['ready']
        if missing == 'manual-compact':
            assert shapes['failures']['manual-compact']['predicate'] == 'compact boundary'
        if missing in REMOTE_CASES:
            branches = {'remote-baseline-absent': ('baseline', 'disconnected'),
                        'remote-candidate-absent': ('candidate resume', 'disconnected'),
                        'remote-candidate-unreadable': ('candidate resume', 'native pointer unreadable'),
                        'remote-candidate-contradictory': ('candidate resume', 'native pointer mismatched')}
            stage, branch = branches[missing]
            assert shapes['remote'][stage]['branch'] == branch
            if missing != 'remote-baseline-absent':
                connected = shapes['remote']['baseline']
                assert connected['branch'] == 'connected' and connected['triples']
                assert all(part['measured_pointer'] and part['status'] and part['event']
                           for part in connected['triples'])
        if missing in LAUNCH_CAUSES:
            assert shapes['launch_failure']['cause'] == LAUNCH_CAUSES[missing]
            assert shapes['launch_failure']['error_class'] is None
            assert shapes['launch_failure']['pool_sign_in'] in (*collector.SIGN_IN_WORDS, 'unreadable')
        else:
            assert 'launch_failure' not in shapes
        if missing in START_HOLDS:
            assert saved['status'] == 'unavailable'
            assert shapes['baseline_input_time'] == 'unavailable'
            assert not shapes['baseline_ready_proved'] and not shapes['baseline_turn_proved']
        elif missing in ('no-prefix', 'join-lost-before-submit'):
            assert saved['status'] == 'unavailable'
            assert shapes['baseline_ready_proved'] and not shapes['baseline_turn_proved']
            assert shapes['baseline_input_time'] == 'unavailable'
        elif missing == 'unproved-baseline':
            assert saved['status'] == 'unavailable'
            assert saved['last_baseline_read']['row_count'] == len(startup_rows()) + 2
            assert shapes['baseline_ready_proved'] and not shapes['baseline_turn_proved']
        elif missing == 'unavailable-resume':
            assert resumed == {'status': 'unavailable'}
        elif missing == 'resume-replaced':
            assert resumed['comparison']['same_path'] and not resumed['comparison']['same_file']
            assert resumed['comparison']['starts_with_saved_bytes']
        elif missing == 'resume-session':
            assert resumed['comparison']['same_file'] and not resumed['comparison']['same_session']
        elif missing == 'resume-rewrite':
            comparison = resumed['comparison']
            assert comparison['same_file'] and comparison['same_session'] and not comparison['starts_with_saved_bytes']
            assert comparison['changed_rows'] == 1
            assert [entry['coverage'] for entry in resumed['rows']] == (
                ['unchanged'] * (len(startup_rows()) + 1) + ['changed', 'unchanged'] + ['beyond saved rows'] * 3)
        elif missing == 'late-append':
            comparison = resumed['comparison']
            assert comparison['starts_with_saved_bytes'] and comparison['changed_rows'] == 0
            count = len(startup_rows()) + len(old_rows())
            assert saved['row_count'] == count
            assert [entry['coverage'] for entry in saved['rows']] == ['saved'] * count
            tail = resumed['rows'][count:count + 3]
            assert [entry['coverage'] for entry in tail] == ['appended'] * 3
            assert [entry['offset_ms'] for entry in tail] == [3000, None, 5000]
            duration, flow, attachment = [entry['shape']['keys'] for entry in tail]
            assert duration['subtype']['enum'] == 'turn_duration'
            assert flow['type']['enum'] == 'data-flow-records'
            assert flow['records']['items'][0]['keys']['response_id']['type'] == 'string'
            assert attachment['attachment']['shape']['keys']['type']['enum'] == 'prompt_snapshot'
            assert attachment['attachment']['shape']['other_key_types'] == {'string': 1}
            assert duration['uuid']['equal'] == attachment['parentUuid']['equal']
            assert duration['sessionId']['equal'] == flow['sessionId']['equal']
    else:
        assert not shape_path.exists()
        assert reports == []
        evidence = (world.folder / 'admission.json').read_bytes()
        # Synthetic replies without native message or request identities cannot prove spend.
        assert first_result.usage['spend_unmeasured'] == 1
        assert first_result.usage['root']['records'] == 1
        assert first_result.usage['root']['unidentified_rows'] > 0
        assert json.loads((world.folder / 'result.json').read_bytes()) == {
            'usage': first_result.usage,
            'contract': forms.CONTRACT, 'state': EVIDENCE_STATE, 'stage': 'complete', 'details': [EVIDENCE_DETAIL],
            'admission': sha256(evidence).hexdigest(),
        }
        assert state.result == first_result
        assert (folder / 'ship.toml').read_text() == declaration

        monkeypatch.setattr(watch, 'seats', lambda *_: [])  # status needs no pane reads
        reloaded = ship.load(folder)
        assert reloaded.program_pins == origin.program_pins
        assert admission_keys.reference(reloaded) is None
        for interrupted in (False, True):
            if interrupted:
                (world.folder / 'result.json').unlink()
            reading = watch.status_reading(reloaded, None)
            assert reading['facts'].release_failures == []
            assert reading['facts'].release_notices == [EVIDENCE_NOTICE]
            assert f'    {EVIDENCE_NOTICE}' in watch.render_table(reading)
        assert (world.folder / 'admission.json').read_bytes() == evidence


def test_diagnostic_shape_limits_keep_first_changed_row_and_omit_unknown_literals(world):
    rows = old_rows() + [{'type': 'unpublished-kind', 'hidden-path-key': 'unpublished-value'}] * 50
    rows[30] = response(5, 'private-assistant-id', 'old', content=[
        {'type': 'tool_use', 'name': 'unpublished-tool', 'input': {'type': 'dynamic-map-value'}},
        *[{'type': 'text', 'text': 'unpublished-block'}] * 8,
    ])
    prefix = ('private-path', (10, 20), SESSION, jsonl(rows).encode())
    changed = rows.copy()
    changed[30] = rows[30] | {'uuid': 'replacement-private-id'}
    current = (*prefix[:3], jsonl(changed).encode())
    shapes = record_shapes.diagnostics(prefix=prefix, baseline_launch=launch(world, True), cleanup=current)
    view = shapes['before_cleanup']
    assert view['omitted_rows'] == len(rows) - record_shapes.ROW_LIMIT
    assert view['comparison']['changed_rows'] == 1
    assert [entry['row'] for entry in view['rows']] == sorted(entry['row'] for entry in view['rows'])
    observed = next(entry for entry in view['rows'] if entry['coverage'] == 'changed')
    assert observed['row'] == 31
    message = observed['shape']['keys']['message']['shape']['keys']
    assert message['content']['omitted_items'] == 9 - record_shapes.ARRAY_LIMIT
    tool = message['content']['items'][0]['keys']
    assert tool['name'] == {'type': 'string'}
    assert tool['input'] == {'type': 'object'}
    assert view['rows'][-1]['shape'] == {
        'keys': {'type': {'type': 'string'}}, 'other_key_types': {'string': 1},
    }
    raw = forms.canonical(shapes)
    for marker in ('private-path', 'unpublished-', 'hidden-path-key', 'dynamic-map-value', 'private-id'):
        assert marker.encode() not in raw


def test_probe_hook_reserves_one_child_before_launching_it(tmp_path):
    event = dict(hook_event_name='PreToolUse', tool_name='Agent',
                 tool_input={'prompt': 'Reply QD-CHILD without tools.', 'run_in_background': True})
    assert not tool_hook.allowed(tmp_path, event)
    (tmp_path / '.qualification-task').touch()
    assert tool_hook.allowed(tmp_path, event)
    assert not tool_hook.allowed(tmp_path, event)
    assert not tool_hook.allowed(tmp_path, dict(event, tool_name='Task'))
    assert not tool_hook.allowed(tmp_path, dict(event, tool_name='Bash', tool_input={'command': 'unmeasured'}))


@pytest.mark.parametrize('fault', [None, 'missing-version', 'old-version', 'unknown-shape', 'ambiguous'])
def test_live_door_uses_admission_only_on_the_owned_resume_suffix(world, tmp_path, fault):
    result = run(world)
    destination = world.pin.path.with_name(f'claude-{world.candidate.version}')
    destination.write_bytes(world.body)
    destination.chmod(0o500)
    pin = ship.ProgramPin(forms.PROGRAM, destination, world.candidate.sha256, admission_sha256=result.admission)
    origin = SimpleNamespace(program_pins={forms.PROGRAM: pin}, runtime=world.origin.runtime)
    adapter = ClaudeHarness(pin)
    record = tmp_path / (SESSION + '.jsonl')
    trusted = tmp_path / 'trusted'
    trusted.mkdir()
    earlier = wrapped_root()
    earlier['uuid'], earlier['timestamp'] = 'old-paste', moment(11)
    record.write_text(jsonl([*old_rows(), earlier]))
    preparation = admission_keys.launch_evidence(origin, forms.PROGRAM, [str(pin.path)],
                                                 SimpleNamespace(record=record, id=SESSION))
    active = seat.Launched('%2', 101, moment(10), 'subscription', SESSION, [str(pin.path)],
                           world.candidate.version, forms.PROGRAM, program_evidence=preparation)
    (trusted / trusted_files.LAUNCHES).write_text(jsonl([provenance.launch_event(record, active)]))
    owned = SimpleNamespace(ship=origin, harness=adapter, trusted=trusted, tmux=None, record=lambda: record,
                            lookup_record=lambda: record, launched=lambda: active, pane=lambda: object())
    door = Door(owned)
    door.since = AT + timedelta(seconds=10)
    assert door.confirm(native.WRAPPED, seconds=0).result == 'blind'
    assert door.confirm(native.WRAPPED_NATIVE, seconds=0).result == 'delivered'
    valid = wrapped_root()
    valid['uuid'], valid['timestamp'] = 'new-paste', moment(12)
    added = [valid]
    if fault == 'missing-version':
        del valid['version']
    elif fault == 'old-version':
        valid['version'] = '2.1.331'
    elif fault == 'unknown-shape':
        valid['turnPromptId'] = 'other-prompt'
    elif fault == 'ambiguous':
        added.append(root(12, 'plain-copy', native.WRAPPED_NATIVE))
    with record.open('a') as stream:
        stream.write(jsonl(added))
    assert door.confirm(native.WRAPPED, seconds=0).result == ('blind' if fault else 'delivered')
    assert door.confirm(native.WRAPPED_NATIVE, seconds=0).result == 'delivered'
    owned.ship = SimpleNamespace(program_pins={forms.PROGRAM: replace(pin, admission_sha256=None)},
                                 runtime=origin.runtime)
    assert door.confirm(native.WRAPPED, seconds=0).result == 'blind'
    owned.ship = origin
    active = replace(active, program_evidence=None)
    assert door.confirm(native.WRAPPED, seconds=0).result == 'blind'
    active = replace(active, program_evidence=preparation)
    owned.lookup_record = lambda: None
    assert door.confirm(native.WRAPPED, seconds=0).result == 'blind'


def test_a_record_read_is_bounded_apart_from_the_saved_evidence():
    # Reads cover startup and a first turn, measured at 0.2 to 0.9 MB; saved evidence keeps its own cap.
    assert collector.RECORD_BYTES == 4 * 1024 * 1024
    assert qualification.MAX_CAPTURE == 256 * 1024
    assert collector.OVERSIZED == 'baseline record oversized'
    assert collector.OVERSIZED in qualification.BASELINE_RECORD_STOPS
    assert collector.OVERSIZED in qualification.SAFE_STOPS
    assert qualification.RECORD_CAPTURE == collector.RECORD_BYTES


# The cases whose saved evidence is the native record; every other declared case keeps MAX_CAPTURE.
RECORD_EVIDENCE = {
    'baseline-turn', 'candidate-ready', 'remote-resume', 'mixed-resume', 'wrapped-paste', 'root-turn', 'working-queue',
    'queue-settlement', 'bash-timed', 'background-stop', 'child', 'manual-compact', 'reactive-compact',
    'terminal-overload', 'usage-refusal', 'remote-cleanup', 'effort', 'model', 'busy-watch', 'own-watch',
    'bash-restart',
}


def test_the_record_cases_are_a_fixed_list():
    assert qualification.RECORD_EVIDENCE == RECORD_EVIDENCE and RECORD_EVIDENCE <= forms.BY_NAME.keys()
    # The four natively captured cases that save no record: a launch, a screen frame or the operator's reading.
    native_only = {name for name, case in forms.BY_NAME.items() if case.sources == (forms.NATIVE,)}
    assert native_only - RECORD_EVIDENCE == {'baseline-pin', 'baseline-ready', 'candidate-pin', 'operator-program'}
    assert {name: qualification.capture_bound(name) for name in forms.BY_NAME} == {
        name: qualification.RECORD_CAPTURE if name in RECORD_EVIDENCE else qualification.MAX_CAPTURE
        for name in forms.BY_NAME}


ARTIFACTS = dict(baseline=SimpleNamespace(version='2.1.331', sha256='0' * 64),
                 candidate=SimpleNamespace(version='2.1.333', sha256='1' * 64))


@pytest.mark.parametrize('name', sorted(forms.BY_NAME))
def test_only_a_record_case_captures_evidence_past_max_capture(monkeypatch, name):
    # The size gate comes before the contract check: with the contract stubbed to pass, only size decides.
    monkeypatch.setattr(collector.evidence, 'matches', lambda *args, **kwargs: True)
    instance = SimpleNamespace(**ARTIFACTS)
    fields = {'record': 'x' * qualification.MAX_CAPTURE}
    assert len(forms.canonical(fields)) > qualification.MAX_CAPTURE
    assert (collector.Collector.capture(instance, name, fields) is not None) == (name in RECORD_EVIDENCE)
    assert collector.Collector.capture(instance, name, {'record': 'x' * qualification.RECORD_CAPTURE}) is None


@pytest.mark.parametrize('name', sorted(name for name, case in forms.BY_NAME.items() if forms.NATIVE in case.sources))
def test_only_a_record_case_is_accepted_past_max_capture(name):
    # The same list holds where the attempt accepts an observation: a record case past MAX_CAPTURE reaches the
    # contract check, every other case is refused at the size gate, and past the record bound every case is.
    case = forms.BY_NAME[name]
    artifact = ARTIFACTS['baseline' if case.step in forms.BASELINE_STEPS else 'candidate']
    for size, reaches in ((qualification.MAX_CAPTURE + 1, name in RECORD_EVIDENCE), (qualification.RECORD_CAPTURE + 1,
                                                                                     False)):
        raw = b'x' * size
        item = forms.Observation(name, artifact.version, artifact.sha256, forms.NATIVE, case.form,
                                 sha256(raw).hexdigest())
        attempt = SimpleNamespace(observed={}, errors={}, holds={}, hold_branches={}, **ARTIFACTS)
        qualification.Attempt.observe(attempt, qualification.Capture(item, raw), SimpleNamespace(step=case.step))
        assert attempt.errors == {name: 'native evidence differs from the contract' if reaches
                                  else 'evidence bytes do not match the reported digest'}


# -- a failing case names its first failing check and the rows its checks read (the failure trace) ------------------

def broken(world, name, change):
    """The case's matching evidence with one change made to its decoded record or its fields."""
    case = forms.BY_NAME[name]
    data = fields(world, case)
    rows = [json.loads(line) for line in data['record'].splitlines()] if 'record' in data else None
    change(data, rows)
    if rows is not None:
        data['record'] = jsonl(rows)
    seen = launch(world, case.step in forms.BASELINE_STEPS)
    return case, forms.Artifact(seen['version'], seen['sha256']), forms.canonical(data)


def where(world, name, *uids):
    rows = [json.loads(line) for line in fields(world, forms.BY_NAME[name])['record'].splitlines()]
    return [index for index, row in enumerate(rows) if row.get('uuid') in uids]


def where_in(raw, *uids):
    """The indexes of the named rows in the evidence as changed, the record a failing check read."""
    rows = [json.loads(line) for line in json.loads(raw)['record'].splitlines()]
    return [index for index, row in enumerate(rows) if row.get('uuid') in uids]


BASELINE = forms.Artifact('2.1.317', '0' * 64)


@pytest.mark.parametrize('name', sorted(DIRECT - {'operator-program'}))
def test_matching_evidence_explains_as_matching(world, name):
    case = forms.BY_NAME[name]
    seen = launch(world, case.step in forms.BASELINE_STEPS)
    artifact = forms.Artifact(seen['version'], seen['sha256'])
    raw = forms.canonical(fields(world, case))
    baseline = forms.Artifact('2.1.317', world.pin.sha256)
    assert native.matches(case, artifact, raw, baseline=baseline) == (native.explain(case, artifact, raw,
                                                                                     baseline=baseline)[0] is None)


def drop(*uids):
    return lambda data, rows: rows.__setitem__(slice(None), [row for row in rows if row.get('uuid') not in uids])


def unflag_summary(data, rows):
    next(row for row in rows if row.get('uuid') == 'summary').pop('isCompactSummary')


def other_enqueue(data, rows):
    next(row for row in rows if row.get('operation') == 'enqueue')['content'] = 'Synthetic other input'


def working_frame(data, rows):
    data['frame'] = dict(data['frame'], text=WORKING)


@pytest.mark.parametrize(('name', 'change', 'predicate', 'uids'), [
    # A rejected turn keeps every user row its chain read: the queued prompt that ends it and the later summary.
    ('root-turn', drop('wrapped-end'), 'turn duration',
     ('wrapped', 'foreground', 'foreground-result', 'wrapped-reply', 'queued', 'summary')),
    ('manual-compact', unflag_summary, 'compact summary', ('compact',)),
    ('working-queue', other_enqueue, 'literal enqueue', ()),
    ('candidate-ready', working_frame, 'ready screen', ()),
], ids=['turn-end', 'compact-summary', 'enqueue', 'ready-screen'])
def test_a_failing_case_names_its_check_and_the_rows_it_read(world, name, change, predicate, uids):
    case, artifact, raw = broken(world, name, change)
    assert not native.matches(case, artifact, raw)
    found, read = native.explain(case, artifact, raw)
    assert found == predicate
    if name == 'working-queue':
        rows = [json.loads(line) for line in json.loads(raw)['record'].splitlines()]
        assert read == [index for index, row in enumerate(rows) if row.get('type') == 'queue-operation']
    else:
        assert read == where_in(raw, *uids)


def test_a_wrong_baseline_version_is_named(world):
    case = forms.BY_NAME['mixed-resume']
    seen = launch(world, False)
    raw = forms.canonical(fields(world, case))
    assert native.explain(case, forms.Artifact(seen['version'], seen['sha256']), raw,
                          baseline=forms.Artifact('2.1.316', world.pin.sha256))[0] == 'baseline version'


def test_the_collector_keeps_a_failure_as_shapes_alone(world):
    case, artifact, raw = broken(world, 'root-turn', drop('wrapped-end'))
    data = json.loads(raw)
    instance = SimpleNamespace(baseline=BASELINE, candidate=artifact, failures={})
    assert collector.Collector.capture(instance, 'root-turn', data) is None
    assert collector.Collector.capture(instance, 'root-turn', data) is None
    kept = instance.failures['root-turn']
    assert (kept['predicate'], kept['attempts'], kept['read']) == (
        'turn duration', 2, where_in(raw, 'wrapped', 'foreground', 'foreground-result', 'wrapped-reply', 'queued',
                                     'summary'))
    trace = record_shapes.diagnostics(failures=instance.failures)
    shown = trace['failures']['root-turn']
    assert shown['read_rows'] == [index + 1 for index in kept['read']]
    assert len(shown['rows']) == collector.FAILURE_SHAPES
    assert shown['rows'][0]['shape']['keys']['type']['enum'] == 'user'
    text = json.dumps(trace)
    for value in ('Synthetic reply', native.FOREGROUND, 'QD-FOREGROUND', 'TAB-LED LINE', SESSION + '"'):
        assert value not in text
    good = fields(world, forms.BY_NAME['root-turn'])
    assert collector.Collector.capture(instance, 'root-turn', good) is not None
    assert 'root-turn' not in instance.failures, 'a case that matches later keeps no failure'


def test_the_trace_names_the_kinds_the_reader_knows():
    known = record_shapes.ENUMS[((), 'type')]
    assert {'frame-link', 'artifact-comment-monitor', 'artifact-autoreact-ledger', 'history-suppression'} <= known
    assert 'unknown-native-kind' not in known


# -- the four approved exclusions (contract 4) ----------------------------------------------------------------------

def _held_at_resume(ticket):
    if ticket.step == forms.Step.CANDIDATE_RESUME:
        raise qualification.Stop('sign-in required')


def test_a_held_stop_labels_every_unobserved_exclusion_and_keeps_a_real_gap(world):
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT - forms.EXCLUSIONS.keys())
    result = run(world, Transport(world, before=_held_at_resume), prior=prior)
    assert (result.state, result.stage, result.details[0]) == ('held', forms.Step.CANDIDATE_RESUME, 'sign-in required')
    assert 'remote-wake' in forms.EXCLUSIONS
    for name in forms.EXCLUSIONS:
        assert qualification.case_line(name, forms.EXCLUDED) in result.details
        assert not any(line.startswith(f'{name}: missing observation') for line in result.details)
    assert qualification.case_line('bash-timed', 'missing observation') in result.details
    assert qualification.case_line('candidate-pin', 'missing observation') in result.details
    assert not any(line.startswith('baseline-pin:') or line.startswith('busy-watch:') for line in result.details)
    assert not (world.folder / 'admission.json').exists()


def test_a_transport_failure_labels_the_same_unobserved_exclusions(world):
    def fail(ticket):
        if ticket.step == forms.Step.CANDIDATE_RESUME:
            raise RuntimeError('synthetic transport')

    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT - forms.EXCLUSIONS.keys())
    result = run(world, Transport(world, before=fail), prior=prior)
    assert result.details[0] == 'private transport failed'
    for name in forms.EXCLUSIONS:
        assert qualification.case_line(name, forms.EXCLUDED) in result.details
    assert qualification.case_line('remote-resume', 'missing observation') in result.details


def test_a_witnessed_exclusion_stays_unlabeled_on_a_held_stop(world):
    def stop(ticket):
        if ticket.step == forms.Step.CANDIDATE_RESUME:
            raise qualification.Stop('sign-in required')

    prior = witnesses(world, (forms.BY_NAME.keys() - DIRECT - forms.EXCLUSIONS.keys()) | {'remote-wake'})
    result = run(world, Transport(world, before=stop), prior=prior)
    assert not any(line.startswith('remote-wake:') for line in result.details)
    for name in forms.EXCLUSIONS:
        if name != 'remote-wake':
            assert qualification.case_line(name, forms.EXCLUDED) in result.details


def test_an_evidence_hold_names_the_gap_and_not_the_filled_exclusions(world):
    def drop_bash(item):
        return None if item.observation.name == 'bash-timed' else item

    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT - forms.EXCLUSIONS.keys())
    result = run(world, Transport(world, modify=drop_bash), prior=prior)
    assert result.state == 'held' and result.stage == 'evidence'
    assert result.details == (qualification.case_line('bash-timed', 'missing observation'),)
    assert not (world.folder / 'admission.json').exists()


def test_a_completed_result_keeps_its_evidence_line(world):
    result = run(world)
    assert result.state == EVIDENCE_STATE
    assert result.details == (EVIDENCE_DETAIL,)


def test_an_attempt_admits_the_four_exclusions_by_name_and_no_other(world):
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT - forms.EXCLUSIONS.keys())
    result = run(world, prior=prior)
    assert result.state == EVIDENCE_STATE
    admission = forms.read(world.origin.runtime, world.candidate.sha256, result.admission)
    sources = {item.name: item.source for item in admission.observations}
    assert {name for name, source in sources.items() if source == forms.EXCLUDED} == set(forms.EXCLUSIONS)
    for item in admission.observations:
        if item.source == forms.EXCLUDED:
            assert item.evidence == forms.exclusion_digest(item.name) and item.form == forms.BY_NAME[item.name].form


def test_an_exclusion_of_any_other_case_or_record_is_refused(world):
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    for name in sorted(forms.BY_NAME.keys() - forms.EXCLUSIONS.keys()):
        case = forms.BY_NAME[name]
        if case.step in forms.BASELINE_STEPS:
            continue
        forged = forms.Observation(name, artifact.version, artifact.sha256, forms.EXCLUDED, case.form,
                                   sha256(name.encode()).hexdigest())
        assert forms.difference(case, forged, artifact) == 'exclusion is not approved for this case'
        with pytest.raises(ValueError):
            forms.excluded(name, artifact)
    case = forms.BY_NAME['usage-refusal']
    altered = replace(forms.excluded('usage-refusal', artifact), evidence=forms.exclusion_digest('terminal-overload'))
    assert forms.difference(case, altered, artifact) == 'exclusion record differs from the contract'
    assert forms.difference(case, forms.excluded('usage-refusal', artifact), artifact) is None


def test_an_observed_form_stands_as_itself_and_is_never_replaced_by_its_exclusion(world):
    result = run(world)  # every non-direct case witnessed, the four among them
    admission = forms.read(world.origin.runtime, world.candidate.sha256, result.admission)
    assert {item.name: item.source for item in admission.observations if item.name in forms.EXCLUSIONS} == {
        name: forms.WITNESS for name in forms.EXCLUSIONS}



# -- the unpaid screen step: effort and model re-selected, the pool's allowance (contract 4) -----------------------

def selected(world, name, change):
    return broken(world, name, change)


@pytest.mark.parametrize(('name', 'change', 'predicate'), [
    ('effort', lambda data, rows: rows.__setitem__(slice(None), [r for r in rows if r.get('uuid') != 'effort-stdout']),
     'effort selection'),
    ('effort', lambda data, rows: data.__setitem__('selection', 'low'), 'effort selection'),
    ('model', lambda data, rows: next(r for r in rows if r.get('uuid') == 'foreground')['message'].__setitem__(
        'model', 'another-model'), 'next native model identity'),
    ('model', lambda data, rows: next(r for r in rows if r.get('uuid') == 'model-stdout')['message'].__setitem__(
        'content', '<local-command-stdout>Set model to nothing</local-command-stdout>'), 'model result'),
    ('allowance', lambda data, rows: data.__setitem__('readings', [dict(ALLOWANCE[0], current=False)]),
     'current allowance'),
    ('allowance', lambda data, rows: data.__setitem__('readings', [dict(ALLOWANCE[0], extra=1)]), 'allowance fields'),
], ids=['effort-no-result', 'effort-other-value', 'model-other-answer', 'model-bad-result', 'allowance-stale',
        'allowance-extra-field'])
def test_the_screen_step_cases_name_what_fails(world, name, change, predicate):
    case, artifact, raw = selected(world, name, change)
    assert not native.matches(case, artifact, raw)
    assert native.explain(case, artifact, raw)[0] == predicate


def test_a_second_selection_makes_the_command_ambiguous(world):
    def twice(data, rows):
        index = next(i for i, r in enumerate(rows) if r.get('uuid') == 'effort-stdout')
        rows[index + 1:index + 1] = [dict(r, uuid=r['uuid'] + '-2', promptId='effort-command-prompt-2',
                                          parentUuid=(r['parentUuid'] + '-2' if r['uuid'] != 'effort-caveat'
                                                      else r['parentUuid']))
                                     for r in control_rows('effort', 'high', 10.6)]
    case, artifact, raw = selected(world, 'effort', twice)
    assert native.explain(case, artifact, raw)[0] == 'effort selection'


def test_model_is_observed_with_the_wrapped_input_and_the_screen_step_types_no_paid_input():
    assert forms.BY_NAME['model'].step == forms.Step.CANDIDATE_INPUT
    assert qualification.COSTS.get(forms.Step.CANDIDATE_SCREEN, qualification.ZERO) == qualification.ZERO



def replace_frame(name, text):
    def change(data, rows):
        data['frames'][name] = dict(data['frames'][name], text=text)
    return change


@pytest.mark.parametrize(('change', 'predicate'), [
    (replace_frame('empty', WORKING), 'empty box'),
    (replace_frame('held', composer_text('[Pasted text #1]')), 'held box'),
    (replace_frame('held', composer_text('Another draft')), 'held box'),
    (replace_frame('folded', composer_text(native.QUEUE)), 'folded box'),
    (lambda data, rows: data['frames'].pop('held'), 'evidence fields'),
], ids=['not-ready', 'held-folded', 'held-other', 'folded-literal', 'frame-missing'])
def test_the_composer_names_the_box_that_fails(world, change, predicate):
    case, artifact, raw = broken(world, 'composer', change)
    assert not native.matches(case, artifact, raw)
    assert native.explain(case, artifact, raw)[0] == predicate


def test_the_composer_contract_marks_expanded_not_yet_measured():
    case = forms.BY_NAME['composer']
    assert case.step == forms.Step.CANDIDATE_QUEUE and 'expanded boxes not yet measured' in case.form
    assert set(forms.EXCLUSIONS) == {'remote-wake', 'reactive-compact', 'terminal-overload', 'usage-refusal'}


# -- the status line: the throwaway's wrapper around the ordinary footer renderer ----------------------------------

CALLBACK = dict(callbacks=1, fields=dict(model='synthetic-model', effort='high', context_used=12),
                renderer_status=0, rendered='\x1b[2mSynthetic footer line\x1b[0m\n')
STDIN = json.dumps(dict(model=dict(id='synthetic-model', display_name='Synthetic'), effort=dict(level='high'),
                        context_window=dict(used_percentage=12), session_id='synthetic')).encode()


def status_fields(world, frame_text=READY + 'Synthetic footer line\n', **callback):
    seen = launch(world, False)
    return dict(launch=seen, callback=dict(CALLBACK, **callback),
                frame=dict(pane=seen['pane'], pid=seen['pid'], width=120, height=50, text=frame_text))


def status_case(world, data):
    case = forms.BY_NAME['status-line']
    seen = launch(world, False)
    return case, forms.Artifact(seen['version'], seen['sha256']), forms.canonical(data)


def test_a_status_line_with_its_callback_fields_and_drawn_footer_matches(world):
    case, artifact, raw = status_case(world, status_fields(world))
    assert native.matches(case, artifact, raw) and native.explain(case, artifact, raw)[0] is None


@pytest.mark.parametrize(('change', 'predicate'), [
    (dict(fields=dict(model='', effort='high', context_used=12)), 'callback fields'),
    (dict(fields=dict(model='synthetic-model', effort='high', context_used=140)), 'callback fields'),
    (dict(renderer_status=3), 'renderer status'),
    (dict(rendered='Another footer\n'), 'idle footer'),
], ids=['no-model', 'context-out-of-range', 'renderer-failed', 'footer-not-drawn'])
def test_the_status_line_names_what_fails(world, change, predicate):
    case, artifact, raw = status_case(world, status_fields(world, **change))
    assert native.explain(case, artifact, raw)[0] == predicate


def test_the_wrapper_runs_the_ordinary_footer_command_every_seat_gets(tmp_path):
    from quarterdeck.ship import Pool, SeatSpec
    home = tmp_path / 'home'
    pool = Pool('subscription', 'claude', config_dir=tmp_path / 'conf')
    ClaudeHarness().build_home(home, SeatSpec('synthetic', 'crew', 'worker', 'claude', ('subscription',)), pool, None)
    settings = json.loads((home / 'settings.json').read_text())
    import shlex
    assert shlex.split(settings['statusLine']['command']) == qualification.ordinary_statusline('subscription')


def wrapped(workspace, command, stdin, env=None):
    import subprocess
    import sys
    hook = Path(tool_hook.__file__)
    return subprocess.run([sys.executable, '-I', str(hook), tool_hook.STATUSLINE, str(workspace), '--', *command],
                          input=stdin, capture_output=True, timeout=30, env=env)


def test_the_wrapper_draws_byte_for_byte_what_the_ordinary_renderer_draws(tmp_path):
    import subprocess
    env = {key: value for key, value in os.environ.items() if not key.startswith(('QD_', 'TMUX'))}
    env.update(QD_SHIP=str(tmp_path / 'no-ship'), COLUMNS='120')
    command = qualification.ordinary_statusline('subscription')
    ordinary = subprocess.run(command, input=STDIN, capture_output=True, timeout=30, env=env)
    through = wrapped(tmp_path, command, STDIN, env)
    assert (through.stdout, through.returncode) == (ordinary.stdout, ordinary.returncode)
    kept = json.loads((tmp_path / tool_hook.STATUSLINE_RECORD).read_text())
    assert kept['fields'] == dict(model='synthetic-model', effort='high', context_used=12)
    assert kept['callbacks'] == 1 and kept['renderer_status'] == ordinary.returncode
    assert kept['rendered'] == ordinary.stdout.decode(errors='replace')


def test_a_failing_renderer_is_carried_through_and_kept_as_failed(tmp_path):
    import sys
    command = [sys.executable, '-I', '-c', 'import sys; sys.stdout.write("partial"); sys.exit(3)']
    through = wrapped(tmp_path, command, STDIN)
    assert (through.stdout, through.returncode) == (b'partial', 3)
    kept = json.loads((tmp_path / tool_hook.STATUSLINE_RECORD).read_text())
    assert kept['renderer_status'] == 3


def test_a_failed_renderer_holds_the_status_line_case_by_name_and_no_other(world):
    attempt = SimpleNamespace(observed={}, errors={}, holds={}, hold_branches={}, **ARTIFACTS)
    ticket = SimpleNamespace(step=forms.Step.CANDIDATE_SCREEN)
    qualification.Attempt.observe(attempt, qualification.CaseHold('status-line', qualification.STATUSLINE_FAILED),
                                  ticket)
    assert attempt.holds == {'status-line': qualification.STATUSLINE_FAILED}
    with pytest.raises(qualification.Stop):
        qualification.Attempt.observe(attempt, qualification.CaseHold('composer', qualification.STATUSLINE_FAILED),
                                      SimpleNamespace(step=forms.Step.CANDIDATE_QUEUE))


# -- the watch and restart cases, on the reader's own measured fixtures (2.1.331) -----------------------------------

from tests.contract import test_claude_331_bash_resume as bash_resume
from tests.contract import test_claude_own_watch as own_watch
from tests.contract.test_claude_watch_absorbed_mid_turn import worked_on

MEASURED = forms.Artifact(own_watch.NEW, 'e' * 64)


def measured_launch(second, *, pid=101, resume=own_watch.SESSION):
    return dict(pane='%2', pid=pid, at=own_watch.stamp(second), start=str(2000 + pid), version=own_watch.NEW,
                sha256=MEASURED.sha256, remote='qd-release-check-aabbccdd', resume=resume)


def explained(name, data):
    case = forms.BY_NAME[name]
    raw = forms.canonical(data)
    return native.matches(case, MEASURED, raw), native.explain(case, MEASURED, raw)[0]


def busy_record():
    return own_watch.started_watch() + worked_on()


def test_busy_watch_reads_the_measured_absorption_and_close(monkeypatch):
    rows = busy_record()
    # The busy turn's typed root stands in for the wrapped input, whose chain finds it.
    monkeypatch.setattr(native, 'wrapped_chain', lambda found, data, launch, j=None: [r for r in found
                                                                             if r.get('promptId') == 'prompt-busy'][:1])
    data = dict(launch=measured_launch(-1), session=own_watch.SESSION, record=jsonl(rows),
                submission=dict(length=1, sha256='0' * 64))
    assert explained('busy-watch', data) == (True, None)
    removal = next(i for i, r in enumerate(rows) if r.get('operation') == 'remove')
    without = rows[:removal] + rows[removal + 1:]
    assert explained('busy-watch', dict(data, record=jsonl(without)))[1] == 'absorbed removal'
    attachment = next(i for i, r in enumerate(rows) if r.get('type') == 'attachment'
                      and r['attachment'].get('type') == 'queued_command')
    shifted = [dict(r, timestamp=own_watch.stamp(5)) if i == attachment else r for i, r in enumerate(rows)]
    assert explained('busy-watch', dict(data, record=jsonl(shifted)))[1] == 'absorbed attachment'


def own_record(*, restored=True, rearm=True):
    """The watch completes after its turn, its carrier wakes one callback turn that re-arms a second watch, and the
    manual compaction restores that second, running watch."""
    rows = own_watch.started_watch()
    text = own_watch.completed_notice()
    carrier = own_watch.row('user', 6, own_watch.NEW, uuid='callback-carrier', promptId='callback-prompt',
                            turnPromptId='callback-prompt', promptSource='system', rowSource='recorded',
                            turnOrigin='task_notification', queueSkipAttachments=True,
                            origin=dict(kind='task-notification', producer='session-task', runId='run-callback'),
                            message=dict(role='user', content=text))
    second_call, second_task = 'toolu_WatchQuillTwo', 'synthwatchtwo'
    call = own_watch.tool(7, own_watch.NEW, second_call, 'Bash', command='qd inbox --wait',
                          description=own_watch.DESC, run_in_background=True)
    call['uuid'] = 'rearm-call'
    ack = own_watch.row('user', 7.5, own_watch.NEW, uuid='rearm-ack', parentUuid='rearm-call',
                        sourceToolAssistantUUID='rearm-call', promptId='callback-prompt',
                        message=dict(role='user', content=[dict(
                            type='tool_result', tool_use_id=second_call, is_error=False,
                            content=f'Command running in background with ID: {second_task}. Output is being written '
                                    f'to: /synthetic/two.output. {claude_background.BASH_ACK_GUIDANCE}')]),
                        toolUseResult=dict(backgroundTaskId=second_task, stdout='', stderr='', interrupted=False,
                                           isImage=False, noOutputExpected=False))
    rows += [own_watch.queue('enqueue', 5, content=text), own_watch.queue('dequeue', 5.5), carrier]
    if rearm:
        rows += [call, ack]
    rows += [own_watch.answer(8, 'callback-answer'), own_watch.duration(8.5, 'callback-answer', 'callback-end')]
    status = dict(type='task_status', taskId=second_task, taskType='local_bash', description=own_watch.DESC,
                  status='running', deltaSummary=None, outputFilePath='/synthetic/two.output',
                  shell=dict(kind='bash', command='qd inbox --wait', toolUseId=second_call))
    rows += [own_watch.row('system', 9, own_watch.NEW, subtype='compact_boundary',
                           compactMetadata=dict(trigger='manual')),
             own_watch.row('attachment', 9.1, own_watch.NEW, attachment=status if restored else dict(status,
                                                                                                    status='killed'))]
    return rows


def test_own_watch_reads_completion_callback_rearm_and_restoration():
    data = dict(launch=measured_launch(-1), session=own_watch.SESSION, record=jsonl(own_record()))
    assert explained('own-watch', data) == (True, None)
    assert explained('own-watch', dict(data, record=jsonl(own_record(restored=False))))[1] == 'compact restoration'
    assert explained('own-watch', dict(data, record=jsonl(own_record(rearm=False))))[1] == 'callback re-arm'


def restart_record(*, checkpoint=True, notice=True):
    rows = bash_resume.before_restart() + bash_resume.resume_rows()
    if not checkpoint:
        rows = [r for r in rows if r.get('type') != 'cost-state']
    if not notice:
        rows = rows[:-1]
    return rows


def test_bash_restart_reads_the_measured_background_stop_join():
    data = dict(launch=measured_launch(6.005, pid=102), session=own_watch.SESSION, record=jsonl(restart_record()),
                before=measured_launch(-1))
    assert explained('bash-restart', data) == (True, None)
    assert explained('bash-restart', dict(data, record=jsonl(restart_record(checkpoint=False))))[1] == 'cost checkpoint'
    assert explained('bash-restart', dict(data, record=jsonl(restart_record(notice=False))))[1] == 'stop join notice'
    assert explained('bash-restart', dict(data, before=data['launch']))[1] == 'restarted launch'


def test_bash_restart_names_each_of_its_steps_and_holds_on_a_missing_checkpoint():
    """The job, its acknowledgement, its close, the kill and the checkpoint each fail by a name of their own; a missing
    checkpoint holds this case alone (its own check), after the job and the close that admitted the restart."""
    rows = restart_record()
    first, call, ack, end = rows[:4]
    data = dict(launch=measured_launch(6.005, pid=102), session=own_watch.SESSION, before=measured_launch(-1))

    def reason(changed):
        return explained('bash-restart', dict(data, record=jsonl(changed)))

    assert reason(rows) == (True, None)
    assert reason([row for row in rows if row is not call])[1] == 'restart bash call'
    foreground = json.loads(json.dumps(call))
    foreground['message']['content'][0]['input']['run_in_background'] = False
    assert reason([foreground if row is call else row for row in rows])[1] == 'restart bash call'
    assert reason([row for row in rows if row is not ack])[1] == 'background acknowledgement'
    unowned = json.loads(json.dumps(ack))
    unowned['toolUseResult']['backgroundTaskId'] = 'not a native task'
    assert reason([unowned if row is ack else row for row in rows])[1] == 'background acknowledgement'
    assert reason([row for row in rows if row is not end])[1] == 'turn close'
    killed = next(n for n, row in enumerate(rows) if row.get('type') == 'queue-operation')
    assert reason(rows[:killed])[1] == 'kill notice'
    # A checkpoint written only after the kill, at the stop, is not the one this case reads.
    cost = next(row for row in rows if row.get('type') == 'cost-state')
    late = [row for row in rows if row is not cost]
    late.insert(killed, cost)
    assert reason(late)[1] == 'cost checkpoint'


def test_the_restart_progress_reads_the_same_job_close_and_checkpoint_as_the_case():
    rows = restart_record()
    first, call, ack, end = rows[:4]
    launch, session = measured_launch(-1), own_watch.SESSION
    before = rows[:6]  # the turn, its job, its close, the last prompt and the 2.1.331 checkpoint, before any stop
    assert native.restart_progress(before, launch, session) == ('checkpoint', (1, 2, 3, 5))
    without = [row for row in before if row.get('type') != 'cost-state']
    assert native.restart_progress(without, launch, session) == ('close', (1, 2, 3))
    assert native.restart_progress(before[:3], launch, session) == ('acknowledgement', (1, 2))
    assert native.restart_progress([first, call], launch, session) == (None, ())
    assert native.restart_progress([first, ack, end], launch, session) == (None, ())
    # Another launch's job is not this launch's: the reading is bound to the launch it is given.
    assert native.restart_progress(before, measured_launch(6.005, pid=102), session)[0] is None


def test_the_hook_admits_three_watch_arms_and_one_restart_probe(tmp_path):
    (tmp_path / '.qualification-foreground').touch()
    watch = dict(hook_event_name='PreToolUse', tool_name='Bash',
                 tool_input=dict(command=tool_hook.WATCH, run_in_background=True))
    assert [tool_hook.allowed(tmp_path, watch) for _ in range(4)] == [True, True, True, False]
    restart = dict(watch, tool_input=dict(command=tool_hook.RESTART, run_in_background=True))
    assert not tool_hook.allowed(tmp_path, restart), 'only once the restart step opens it'
    (tmp_path / '.qualification-restart').touch()
    assert [tool_hook.allowed(tmp_path, restart) for _ in range(2)] == [True, False]


def test_the_paid_ceiling_is_eight_turns_and_two_candidate_launches():
    assert qualification.LIMITS == (1, 5, 1) and qualification.PAID_TURNS == 8
    assert qualification.CANDIDATE_LAUNCHES == 2
    assert qualification.COSTS[forms.Step.CANDIDATE_RESTART] == (0, 1, 0)
    assert forms.BY_NAME['bash-restart'].form == 'acknowledged background Bash followed by the same-version stop join'


def _defer_the_first_look(world):
    """The look switched on: its first day only defers, keeping the saved receipt (release_discovery.claim_day)."""
    first_day = datetime(2031, 3, 1, 17, tzinfo=timezone.utc)
    release.poll(world.origin.runtime, world.pin, clock=lambda: first_day)
    with release._directory(world.origin.runtime) as root, release._state_folder(root) as source:
        state = release._read_state(source.path)
    assert (state.result, state.used_date, state.error) == ('deferred', '2031-03-01', None)
    return state


def test_a_first_day_deferral_reaches_the_one_qualification_with_its_saved_receipt(world, monkeypatch):
    state = _defer_the_first_look(world)
    assert state.candidate() == world.candidate
    attempts = []

    def qualify(origin, *, digest, sweep, clock, transport, prior=None):
        attempts.append(digest)
        return qualification.Result('deferred', 'preflight', ('synthetic',))

    monkeypatch.setattr(qualification, 'qualify', qualify)
    configured = SimpleNamespace(**vars(world.origin), release_qualification=SimpleNamespace(
        sweep_timer='harness-sweep.timer', captain='captain', desk='desk', witnesses={}))
    assert qualification.run_pending(configured, clock=lambda: 1000).state == 'deferred'
    assert attempts == [world.candidate.sha256]


def test_a_spent_digest_is_not_attempted_again_after_a_deferral(world):
    _defer_the_first_look(world)
    world.folder.mkdir(parents=True)
    (world.folder / 'started.json').write_bytes(b'{}\n')

    def transport(candidate, executable):
        raise AssertionError('a spent digest never opens a transport')

    result = qualification.qualify(world.origin, digest=world.candidate.sha256, sweep=lambda: world.sweep,
                                   clock=lambda: world.now, transport=transport)
    assert result.state == 'already attempted'


@pytest.mark.parametrize('saved', ['held', 'no receipt'])
def test_a_deferral_without_a_good_receipt_reaches_no_qualification(world, monkeypatch, saved):
    with release._directory(world.origin.runtime) as root, release._state_folder(root) as source:
        fields = dict(result='staged', version=world.candidate.version, pending=world.candidate.receipt())
        if saved == 'held':
            fields.update(result='held', error=release.Reason.INTERRUPTED)
        else:
            fields.update(pending=None)
        release._write_state(source, release.State(**fields))
    release.poll(world.origin.runtime, world.pin, clock=lambda: datetime(2031, 3, 1, 17, tzinfo=timezone.utc))
    monkeypatch.setattr(qualification, 'qualify', lambda *a, **k: pytest.fail('nothing to qualify'))
    configured = SimpleNamespace(**vars(world.origin), release_qualification=SimpleNamespace(
        sweep_timer='harness-sweep.timer', captain='captain', desk='desk', witnesses={}))
    assert qualification.run_pending(configured) is None
