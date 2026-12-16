"""Generated watch, native record bound and shape-only diagnostic checks."""

import ast
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from quarterdeck import pending, post, ship
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_background as background
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_evidence as evidence
from quarterdeck.harness import claude_qualification_seat as probe
from quarterdeck.harness import claude_qualification_shapes as shapes
from quarterdeck.harness.claude_record import OMIT_TYPE
from quarterdeck.seat_command import watch_instruction
from .test_claude_qualification import chosen_for
from .test_temporary_seat import Sessions


SESSION = 'generated-session'
CANDIDATE = SimpleNamespace(version='2.1.332', sha256='a' * 64)
BASELINE = SimpleNamespace(version='2.1.331', sha256='b' * 64)
ZERO = datetime(2026, 1, 1, tzinfo=timezone.utc)
MARKER = 'generated row content excluded from the diagnostic'


def at(milliseconds):
    return (ZERO + timedelta(milliseconds=milliseconds)).isoformat(timespec='milliseconds')


def launch(artifact=CANDIDATE, *, resume=SESSION, pid=123, started=20):
    return dict(pane='%1', pid=pid, start=str(pid), at=at(started), version=artifact.version,
                sha256=artifact.sha256, remote='qd-release-check-aabbccdd', resume=resume)


def row(kind, ms, *, artifact=CANDIDATE, **fields):
    return dict(type=kind, timestamp=at(ms), sessionId=SESSION, version=artifact.version,
                isSidechain=False, **fields)


def record(*rows):
    return ''.join(json.dumps(entry) + '\n' for entry in rows)


def boundary(raw, **extra):
    return dict(length=len(raw.encode()), sha256=hashlib.sha256(raw.encode()).hexdigest(), **extra)


def queue(operation, ms, **fields):
    return dict(type='queue-operation', operation=operation, timestamp=at(ms), sessionId=SESSION, **fields)


def generated_collector(*, current=None):
    collector = object.__new__(probe.Collector)
    collector.baseline, collector.candidate = BASELINE, CANDIDATE
    collector.launch = current or launch()
    collector.failures = {}
    collector.remote = {}
    return collector


def bash_rows(task, ms, *, command=evidence.WATCH_COMMAND):
    call, uid = f'call-{task}', f'row-{task}'
    description = f'Run generated {task}'
    output = f'/generated/{task}.output'
    use = dict(type='tool_use', name='Bash', id=call, input=dict(
        command=command, description=description, run_in_background=True))
    ack = dict(type='tool_result', tool_use_id=call, is_error=False, content=(
        f'{background.BACKGROUND_HEADER}{task}. Output is being written to: {output}. {background.BASH_ACK_GUIDANCE}'))
    return (
        row('assistant', ms, uuid=uid, message=dict(role='assistant', content=[use])),
        row('user', ms + 1, uuid=f'ack-{task}', parentUuid=uid, sourceToolAssistantUUID=uid,
            message=dict(role='user', content=[ack]), toolUseResult=dict(backgroundTaskId=task, stdout='', stderr='',
                interrupted=False, isImage=False, noOutputExpected=False)),
        (task, call, output, description),
    )


def busy_rows(text):
    call, ack, (task, tool, output, description) = bash_rows('busy', 22)
    complete = evidence._completion_text(task, tool, output, description)
    return (
        row('user', 21, uuid='wrapped', promptId='typed', turnPromptId='typed', origin={'kind': 'human'},
            promptSource='typed', turnOrigin='human', message=dict(role='user', content=(
                f'<pasted_content id="generated">\n{evidence.WRAPPED_NATIVE}\n</pasted_content id="generated">'))),
        call, ack,
        queue('enqueue', 24, content=complete),
        row('attachment', 24, uuid='attachment', dataFlowOn=True, attachment=dict(
            type='queued_command', prompt=complete, source_uuid='command', delivery_id='delivery',
            commandMode='task-notification', origin={'kind': 'task-notification', 'producer': 'session-task'},
            rowSource='recorded', runId='generated', timestamp=at(24))),
        queue('remove', 25, content=complete, reason='absorbed_mid_turn', commandUuid='command', deliveryId='delivery'),
        row('user', 26, message=dict(role='user', content=[dict(type='tool_result', tool_use_id='read-output',
                                                            content=text)])),
        row('system', 27, subtype='turn_duration', durationMs=6),
    )


def own_rows(text):
    call, ack, (task, tool, output, description) = bash_rows('idle', 21)
    complete = evidence._completion_text(task, tool, output, description)
    rearm, rearmed, (task2, tool2, output2, description2) = bash_rows('rearmed', 27)
    return (
        call, ack,
        queue('enqueue', 23, content=complete),
        queue('dequeue', 24),
        row('user', 25, origin=dict(kind='task-notification', producer='session-task', runId='generated'),
            promptSource='system', rowSource='recorded', turnOrigin='task_notification',
            queueSkipAttachments=True, promptId='notice', turnPromptId='notice',
            message=dict(role='user', content=complete)),
        row('user', 26, message=dict(role='user', content=[dict(type='tool_result', tool_use_id='read-output',
                                                            content=text)])),
        rearm, rearmed,
        row('system', 29, subtype='turn_duration', durationMs=4),
        row('system', 30, subtype='compact_boundary', compactMetadata={'trigger': 'manual'}),
        row('attachment', 31, attachment=dict(type='task_status', taskId=task2, taskType='local_bash',
            description=description2, status='running', deltaSummary=None, outputFilePath=output2,
            shell=dict(kind='bash', command=evidence.WATCH_COMMAND, toolUseId=tool2))),
    )


def restart_rows():
    call, ack, (task, tool, output, description) = bash_rows('restart', 22, command=evidence.RESTART_COMMAND)
    identity = SimpleNamespace(task=task, call=tool)
    watch = SimpleNamespace(output=output, description=description)
    killed = background.shell_notice_text(identity, 'killed', watch)
    stopped = background.shell_notice_text(SimpleNamespace(task=task, call=tool, watch=watch), 'stopped')
    totals = dict.fromkeys(background.COST_STATE_KEYS, 0)
    totals.update(type='cost-state', sessionId=SESSION, modelUsage={}, hasUnknownModelCost=False)

    def checkpoint(uid, ms):
        return dict(type=OMIT_TYPE, messageId=uid, isSnapshotUpdate=False,
                    snapshot=dict(messageId=uid, trackedFileBackups={}, timestamp=at(ms)))

    return (
        call, ack, row('system', 26, uuid='restart-duration', subtype='turn_duration', durationMs=5), totals,
        queue('enqueue', 30, content=killed),
        queue('dequeue', 31),
        dict(type='tools-used', sessionId=SESSION, tools=['Bash']),
        checkpoint('before-stop', 32),
        queue('enqueue', 32, content=stopped),
        queue('dequeue', 33),
        queue('enqueue', 36),
        queue('dequeue', 37),
        checkpoint('before-notice', 38),
        row('user', 35, origin={'kind': 'task-notification'}, rowSource='harness', queueTranscriptOnly=True,
            parentUuid='restart-duration', message=dict(role='user', content=stopped)),
    )


def saved_record(collector, prefix, more):
    combined = prefix + record(*more)
    before = ('generated-record', 1, SESSION, prefix.encode())
    after = (*before[:3], combined.encode())
    collector.wrapped_before = before
    collector.wrapped_seen = None
    collector.inspect = lambda: None
    collector.record = lambda: (after, dict(launch=collector.launch, session=SESSION, record=combined))


def create_origin(tmp_path):
    origin = tmp_path / 'generated-origin'
    programs = origin / 'runtime' / 'programs'
    programs.mkdir(parents=True, mode=0o700)
    executable = programs / 'claude-2.1.331'
    executable.write_bytes(b'generated baseline bytes, never executed')
    executable.chmod(0o500)
    config = tmp_path / 'no-credentials'
    config.mkdir()
    digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    (origin / 'ship.toml').write_text(
        f'[ship]\nname = "generated-origin"\nworkspace = "{origin}"\n'
        f'[pools.probe]\nprovider = "anthropic"\nconfig_dir = "{config}"\n'
        f'[programs.claude]\npath = "runtime/programs/{executable.name}"\nsha256 = "{digest}"\n')
    return ship.load(origin)


def watch_stdout(seat, collector, case):
    folder, runtime = seat.ship.folder, seat.ship.runtime
    bindir = runtime / 'bin'
    bindir.mkdir(exist_ok=True)
    source = Path(qualification.__file__).resolve().parents[2]
    bootstrap = f'import sys; sys.path.insert(0, {str(source)!r}); from quarterdeck.cli import main; sys.exit(main(standalone=True))'
    shim = bindir / 'qd'
    shim.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, '-I', '-c', bootstrap]) + ' "$@"\n')
    shim.chmod(0o700)
    environment = {key: value for key, value in os.environ.items() if not key.startswith('QD_')}
    environment.update(QD_SHIP=str(folder), QD_SEAT=seat.name, PATH=str(bindir) + os.pathsep + environment['PATH'])
    with subprocess.Popen(shlex.split(evidence.WATCH_COMMAND), cwd=seat.spec.cwd, env=environment,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            deadline = time.monotonic() + 10
            while process.poll() is None and time.monotonic() < deadline:
                if post.watch_reading(runtime, seat.name).armed is True:
                    break
                time.sleep(0.02)
            else:
                if process.poll() is not None:
                    pytest.fail(f'private inbox watch did not arm: {process.communicate()}')
                pytest.fail('private inbox watch did not arm before the deadline')
            collector.ship_message(case)
            message, = [item for item in post.Store(runtime).for_seat(seat.name) if f'the {case}.' in item.body]
            output, error = process.communicate(timeout=10)
            assert process.returncode == 0, error
            assert output == post.typed([message]) + watch_instruction(evidence.WATCH_COMMAND) + '\n'
            assert post.Attempts(runtime).latest()[message.id] == 'watch'
            assert post.watch_reading(runtime, seat.name).armed is False
            return output
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()


@pytest.mark.parametrize(('case', 'pad', 'rows'), [
    ('busy-watch', 300_000, busy_rows),
    ('own-watch', 600_000, own_rows),
])
def test_private_watch_delivers_and_large_native_record_matches(tmp_path, case, pad, rows):
    candidate = b'generated candidate bytes, never executed'
    artifact = SimpleNamespace(version=CANDIDATE.version, sha256=hashlib.sha256(candidate).hexdigest())
    tmux = Sessions()
    tmux._private, tmux._owned, tmux._closed = True, object(), False
    collector = generated_collector(current=launch(artifact))
    collector.candidate = artifact
    folder = tmp_path / 'throwaway'
    with chosen_for('probe', tmp_path / qualification.SUBSCRIPTION), \
            qualification.private_seat(create_origin(tmp_path), artifact, io.BytesIO(candidate),
                                       tmux=tmux, folder=folder) as private:
        seat = collector.seat = private.baseline
        assert seat.ship.session_of(seat.spec).human is False
        assert seat.name not in ship.load(folder).seats
        owner = pending.check_inbox_owner(seat.ship.runtime, seat.name)
        assert owner['watch'] is True and owner['human'] is False
        if case == 'own-watch':
            first = watch_stdout(seat, collector, 'first')
            assert first.rstrip().endswith(evidence.WATCH_COMMAND)
        output = watch_stdout(seat, collector, case)
        prefix = record(row('summary', 1, content='x' * pad))
        saved_record(collector, prefix, rows(output))
        captured = collector.record_capture(case)
        assert captured is not None, collector.failures
        native = evidence.decode_record(json.loads(captured.evidence)['record'])
        assert any(block.get('content') == output for entry in native for block in evidence.blocks(entry, 'tool_result'))
        assert qualification.MAX_CAPTURE < len(captured.evidence) <= qualification.RECORD_CAPTURE
    with pytest.raises(ship.ShipError, match='no live check-owned'):
        pending.check_inbox_owner(seat.ship.runtime, seat.name)
    assert not seat.folder.exists()
    assert tmux.killed == ['$1']


def test_bash_restart_accepts_measured_size_native_record():
    collector = generated_collector(current=launch(started=34, pid=234))
    saved_record(collector, record(row('summary', 1, content='x' * 900_000)), restart_rows())
    captured = collector.record_capture('bash-restart', before=launch())
    assert captured is not None, collector.failures
    assert qualification.MAX_CAPTURE < len(captured.evidence) <= qualification.RECORD_CAPTURE


def test_record_capture_inventory_uses_the_record_bound():
    tree = ast.parse(inspect.getsource(probe.Collector))
    direct = set()
    for method in tree.body[0].body:
        if not isinstance(method, ast.FunctionDef):
            continue
        loops = {node.target.id: ast.literal_eval(node.iter) for node in ast.walk(method)
                 if isinstance(node, ast.For) and isinstance(node.target, ast.Name)
                 and isinstance(node.iter, ast.Tuple) and all(isinstance(item, ast.Constant) for item in node.iter.elts)}
        for call in ast.walk(method):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == 'record_capture':
                name = call.args[0]
                direct.update(loops[name.id] if isinstance(name, ast.Name) else [ast.literal_eval(name)])
    assert direct | {'baseline-turn', 'remote-resume', 'remote-cleanup', 'child'} == qualification.RECORD_EVIDENCE
    assert all(qualification.capture_bound(case) == qualification.RECORD_CAPTURE for case in direct)
    assert qualification.capture_bound('status-line') == qualification.MAX_CAPTURE


def test_remote_triple_limit_follows_saved_prefix(tmp_path):
    collector = generated_collector()
    collector.seat = SimpleNamespace(home=tmp_path)

    def triplets(number):
        for index in range(number):
            yield dict(type='bridge-session', sessionId=SESSION, bridgeSessionId=f'generated-{index}',
                       lastSequenceNum=0, ownerAccountUuid='generated-account', ownerOrganizationUuid='generated-org')
            yield row('system', 21, subtype='bridge_status')
            yield row('summary', 22)

    prefix = record(*triplets(11))
    raw = prefix + record(*triplets(10))
    collector.prefix = ('generated-record', 1, SESSION, prefix.encode())
    snapshot = (*collector.prefix[:3], raw.encode())
    data = dict(record=raw, session=SESSION)
    assert collector.remote_observation((snapshot, data))[2] == probe.REMOTE_CONTRADICTORY
    reading = collector.remote['candidate resume']
    assert reading['branch'] == 'bridge rows without native pointer'
    assert [item['pointer'] for item in reading['triples']] == list(range(34, 58, 3))
    assert reading['omitted_triples'] == 2
    assert 'generated-account' not in json.dumps(reading)


@pytest.mark.parametrize('pointer', ['oversized', 'nonregular'])
def test_native_pointer_failure_keeps_its_own_branch(tmp_path, pointer):
    collector = generated_collector(current=launch(resume=None))
    collector.seat = SimpleNamespace(home=tmp_path)
    sessions = tmp_path / 'sessions'
    sessions.mkdir()
    native = sessions / '123.json'
    if pointer == 'oversized':
        native.write_bytes(b'x' * (16 * 1024 + 1))
    else:
        native.mkdir()
    raw = record(row('bridge-session', 21), row('system', 22), row('summary', 23))
    assert collector.remote_observation((None, dict(record=raw, session=SESSION)))[2] == probe.REMOTE_UNREADABLE
    reading = dict(collector.remote['baseline'])
    trace = reading.pop('trace')  # how it reached its verdict, beside it (evidence.remote_trace)
    assert reading == dict(branch='native pointer unreadable', omitted_triples=0,
                           triples=[dict(pointer=1, measured_pointer=False, same_bridge=True, status=None, event=None)])
    assert trace['verdict'] == 'no registration' and trace['pointers']['entries'][0]['at'] == 1
    assert collector.remote_observation((None, dict(record='malformed', session=SESSION)))[2] == probe.REMOTE_UNREADABLE
    assert collector.remote['baseline']['branch'] == 'record unreadable'


def prompt(ms, content=MARKER, *, artifact=CANDIDATE, **fields):
    return row('user', ms, artifact=artifact, message=dict(role='user', content=content), **fields)


@pytest.mark.parametrize(('case', 'predicate', 'indexes', 'kind'), [
    ('baseline-turn', 'baseline turn', [1, 2, 3], 'assistant'),
    ('mixed-resume', 'mixed prefix', [1, 2], 'user'),
    ('wrapped-paste', 'wrapped chain', [2], 'user'),
    ('background-stop', 'task chain', [1], 'user'),
])
def test_failed_checks_keep_read_rows_as_bounded_shapes(case, predicate, indexes, kind):
    collector = generated_collector()
    entry = prompt(23)
    data = dict(session=SESSION, launch=collector.launch)
    if case == 'baseline-turn':
        data['launch'] = launch(BASELINE, resume=None)
        data['submission'] = boundary('', at=at(21), reservation='a' * 64)
        data['record'] = record(row('summary', 21, artifact=BASELINE),
                                prompt(22, evidence.BASELINE, artifact=BASELINE, uuid='baseline-input'),
                                row('assistant', 23, artifact=BASELINE, parentUuid='baseline-input', uuid='reply',
                                    message=dict(role='assistant', content=MARKER)))
    elif case == 'mixed-resume':
        prefix = record(prompt(19, artifact=BASELINE))
        data['prefix'] = boundary(prefix, version=BASELINE.version)
        data['record'] = prefix + record(prompt(23, artifact=BASELINE))
    elif case == 'wrapped-paste':
        prefix = record(row('summary', 21))
        data['submission'] = boundary(prefix)
        data['record'] = prefix + record(entry)
    else:
        data['record'] = record(entry)
    assert collector.capture(case, data) is None
    trace = shapes.diagnostics(failures=collector.failures)['failures'][case]
    assert trace['predicate'] == predicate
    assert trace['read_rows'] == indexes
    assert [item['row'] for item in trace['rows']] == indexes
    assert trace['rows'][-1]['shape']['keys']['type'] == {'type': 'string', 'enum': kind}
    assert MARKER not in json.dumps(trace)


def test_rejected_candidates_keep_both_ends_of_a_bounded_trace():
    collector = generated_collector()
    fields = dict(launch=collector.launch, session=SESSION,
                  record=record(*(prompt(24) for _ in range(50))))
    assert collector.capture('background-stop', fields) is None
    trace = shapes.diagnostics(failures=collector.failures)['failures']['background-stop']
    assert trace['read_count'] == 50
    assert len(trace['read_rows']) == shapes.ROW_LIMIT
    assert len(trace['rows']) == probe.FAILURE_SHAPES
    assert trace['rows'][0]['row'] == 1
    assert trace['rows'][-1]['row'] == 50
    assert MARKER not in json.dumps(trace)


def test_refused_baseline_poll_keeps_rejected_linked_row(tmp_path):
    collector = generated_collector(current=launch(BASELINE, resume=None))
    transcript = tmp_path / 'projects' / 'generated-project' / f'{SESSION}.jsonl'
    transcript.parent.mkdir(parents=True)
    transcript.write_bytes(record(
        prompt(22, evidence.BASELINE, artifact=BASELINE, uuid='baseline-input'),
        row('assistant', 23, parentUuid='baseline-input', uuid='rejected',
            message=dict(role='assistant', content=MARKER)),
    ).encode() + b'{"pending":"\xc3')
    collector.saved = SimpleNamespace(records_before=[], when=ZERO)
    collector.seat = SimpleNamespace(home=tmp_path, join=lambda: SimpleNamespace(record=transcript))
    collector.require_launch = lambda: None
    collector.baseline_read = None
    collector.baseline_attempt = shapes.input_attempt()
    collector.baseline_submission = boundary('', at=at(21), reservation='a' * 64)
    with pytest.raises(qualification.Stop, match='baseline record contradictory'):
        collector.baseline_observation(after_enter=True)
    trace = shapes.diagnostics(failures=collector.failures)['failures']['baseline-turn']
    assert trace['predicate'] == 'baseline record contradictory'
    assert trace['read_rows'] == [1, 2]
    assert trace['rows'][-1]['shape']['keys']['type'] == {'type': 'string', 'enum': 'assistant'}
    assert MARKER not in json.dumps(trace)
