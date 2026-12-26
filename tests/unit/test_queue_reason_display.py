"""Private queue reasons from synthetic reader states. No native program or service."""

import ast
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import inspect
import json
from types import SimpleNamespace

import pytest

from quarterdeck import auth_failure, idle, output, presentation, status_snapshot, watch
from quarterdeck.harness import claude, claude_background, grok_record, queue_display
from quarterdeck.harness.types import AUTHENTICATION, State, TurnFailure
from tests.unit.test_status_snapshot_ordinary import published, status


GENERIC = 'task notification queue unresolved'
STOPPED = 'the stopped notice of a task the previous process left running'
GROUPED = 'grouped restart unread'
OWNER = 'task queue: dequeued-bash-owner-unproved'
EARLY = 'task queue: early-watch-binding-unproved'
CHILD_CONSUMPTION = 'task queue: finished-child-consumption-unproved'
CHILD_OWNER = 'task queue: finished-child-owner-unproved'
PAIRED = 'task queue: paired-watch-unproved'
LAUNCH = 'task queue: consumption-launch-unproved'
UNKNOWN = 'unrecognized cause'
UNKNOWN_ERROR = 'unrecognized queue error'
MIXED = ('task queue: private-value, dequeued-bash-owner-unproved, private-value',
         'private-family: private-value', EARLY, 'private-value')
DISPLAYED = ('task queue: unrecognized cause, dequeued-bash-owner-unproved, unrecognized cause',
             UNKNOWN, EARLY, UNKNOWN)
AT = datetime(2030, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Observed(State):
    queue_holds: tuple[str, ...] = ()


def synthetic(state, human, calls, *, question=False):
    def read(path):
        calls.append('record')
        return state

    return SimpleNamespace(
        name='sample', session=SimpleNamespace(human=human),
        pane=lambda: SimpleNamespace(dead=False), join=lambda: SimpleNamespace(record='synthetic'),
        record=lambda: 'synthetic', launched=lambda: None,
        harness=SimpleNamespace(state=read, reads_queue_error=True, waiting_for_human=lambda _: question))


def row(activity):
    return watch.SeatReading('sample', activity, watch.Reading(True), None, watch.ledger.Count(),
                             'pool', None, 'synthetic')


def queue_facts(seat):
    values = {}
    if 'queue' in dict(watch._steps_of(seat)):
        step = watch._run_step('queue', seat, {}, None, None, None)
        assert not step.stop
        values = {key: [value] for key, value, _ in step.ops}
    return watch.Facts('ok', 0, 0, 0, **values)


@pytest.mark.parametrize('human', [False, True])
@pytest.mark.parametrize(('state', 'primary'), [
    (Observed(queue_error=GENERIC, queue_holds=(OWNER,)), OWNER),
    (Observed(queue_error=GENERIC, queue_holds=('task queue: failed-bash-acknowledgement-unproved',)),
     'task queue: failed-bash-acknowledgement-unproved'),
    (Observed(queue_error=GENERIC, queue_holds=(EARLY,)), EARLY),
    (Observed(queue_error=GENERIC, queue_holds=(CHILD_CONSUMPTION,)), CHILD_CONSUMPTION),
    (Observed(queue_error=GENERIC, queue_holds=(CHILD_OWNER,)), CHILD_OWNER),
    (Observed(queue_error=GENERIC, queue_holds=(PAIRED,)), PAIRED),
    (Observed(queue_error=GENERIC, queue_holds=(LAUNCH,)), LAUNCH),
    (Observed(queue_error=STOPPED, queue_holds=('stopped notice: carrier-unsettled (2)',)), STOPPED),
    (Observed(queue_error=GENERIC, queue_holds=('stopped notice: carrier-unsettled (1)', EARLY)),
     'stopped notice: carrier-unsettled'),
    (Observed(queue_error=GENERIC, queue_holds=('Bash relaunch: kill-dequeue unproved (task phase pending, '
                                               'launch-boundary-unproved)',)), 'Bash relaunch: kill-dequeue unproved'),
    (Observed(queue_error=GENERIC, queue_holds=('watch completion: absorbed pending',)),
     'watch completion: absorbed pending'),
    (Observed(queue_error=GENERIC, queue_holds=('grouped restart: grouped-restart-unproved',)),
     'grouped restart: grouped-restart-unproved'),
    (Observed(queue_error=GENERIC, queue_holds=('task queue: intervening-turn',)), 'task queue: intervening-turn'),
    (State(queue_error='input or turn completion unproved'), 'input or turn completion unproved'),
    (State(queue_error='monitor callback: launch unproved'), 'monitor callback: launch unproved'),
    (State(queue_error='unknown queue operation'), 'unknown queue operation'),
    (State(queue_error='popAll identity unresolved'), 'popAll identity unresolved'),
    (State(queue_error=GENERIC), 'no reason recorded'),
    (Observed(queue_error=GENERIC), 'no reason recorded'),
    (Observed(queue_error='private-value'), UNKNOWN_ERROR),
    (Observed(queue_error='private-value ' + GROUPED), UNKNOWN_ERROR),
    (Observed(queue_error=GENERIC, queue_holds=('task queue: private-value',)), 'task queue: ' + UNKNOWN),
    (Observed(queue_error=GENERIC, queue_holds=MIXED), 'task queue: ' + UNKNOWN),
    (Observed(queue_error=GENERIC, queue_holds=MIXED[1:]), UNKNOWN),
    (Observed(queue_error='private-value', queue_holds=MIXED), UNKNOWN_ERROR),
    (Observed(queue_error=STOPPED, queue_holds=MIXED), STOPPED),
    (Observed(queue_error='private-value + ' + GROUPED, queue_holds=(*MIXED, GROUPED)),
     UNKNOWN_ERROR + ' + ' + GROUPED),
    (Observed(queue_error=GENERIC + ' + ' + GROUPED, queue_holds=(*MIXED, GROUPED)), GENERIC + ' + ' + GROUPED),
    (Observed(queue_error=GENERIC, queue_holds=('task queue: early-watch-binding-pending',)),
     'task queue: early-watch-binding-pending'),
])
def test_queue_cause_in_status_and_watch(tmp_path, monkeypatch, human, state, primary):
    calls = []
    seat = synthetic(state, human, calls)
    reading = row(watch.activity(seat))
    facts = queue_facts(seat)
    assert calls == ['record'] * (1 if human else 2)
    grouped = GROUPED in state.queue_error
    assert reading.activity.state == ('unknown' if grouped else 'idle')
    assert primary in reading.activity.detail
    data = dict(service='ok', seats=[reading], facts=facts, usage=[], open_orders=[])
    assert primary in output.value(data)['seats'][0]['activity']['detail']
    assert primary in next(line for line in watch.render_table(data) if line.startswith('sample '))
    if human:
        assert not facts.queue_unknown and not facts.queue_diagnostics
    else:
        assert facts.queue_unknown == [f'sample: {reading.activity.detail}']
        assert primary in output.value(facts)['queue_unknown'][0]

    expected = None
    if getattr(state, 'queue_holds', ())[:len(MIXED)] == MIXED:
        expected = (*DISPLAYED, GROUPED) if grouped else DISPLAYED
        summary = f'{GENERIC} · {primary}' if state.queue_error == GENERIC else primary
        assert reading.activity.detail == 'queue unknown: ' + summary
        if not human:
            assert output.value(facts)['queue_diagnostics'] == [dict(seat='sample', holds=list(expected))]
            assert '  sample: ' + ' · '.join(expected) in watch.render_table(data)
    seat.ship = SimpleNamespace(runtime=tmp_path)
    # A paired watch may add its own launch hold beside the other receipt causes.
    receipt_holds = [EARLY + ', finished-child-consumption-unproved, finished-child-owner-unproved, '
                     'paired-watch-unproved', LAUNCH]
    skip = dict(kind='queue-operation', reason='private-value')
    receipt = dict(total=1, counts=[dict(skip, count=1)], examples=[dict(skip, line=7)], omitted=0,
                   queue_holds=[*MIXED, *receipt_holds])
    receipt_holds = [*DISPLAYED, *receipt_holds]
    seat.harness.inputs = lambda path: SimpleNamespace(diagnostics=lambda: receipt)
    monkeypatch.setattr(watch, 'reading', lambda _: reading)
    monkeypatch.setattr(watch, 'Door', lambda _: SimpleNamespace(screen=lambda: calls.append('screen')))
    monkeypatch.setattr(watch, 'headline_readings', lambda *args, **kwargs: [])
    monkeypatch.setattr(watch.request_queue, 'pending', lambda *args: [])
    monkeypatch.setattr(watch.acts, 'last', lambda _: None)
    monkeypatch.setattr(watch.press_outcome, 'lookup', lambda *args: None)
    monkeypatch.setattr(watch.providers, 'identities', lambda _: {})

    def proof(_, native, screen):
        assert native is state and screen is None
        return None, None

    monkeypatch.setattr(watch, 'tool_reading', proof)
    calls.clear()
    before = idle.check(state)
    full = watch.seat_reading(seat)
    assert calls == ['record', 'screen']
    assert primary in output.value(full)['state']['queue_error']
    assert output.value(full)['receipt_skips']['queue_holds'] == receipt_holds
    assert '  receipt queue holds · ' + ' · '.join(receipt_holds) in watch.render_full(full)
    if expected:
        shown = output.value(full)['state']
        head = GENERIC if state.queue_error == GENERIC else primary
        assert shown['queue_error'] == ' · '.join((head, *expected))
        assert shown['queue_holds'] == list(expected)
        assert any('  queue unknown: ' + shown['queue_error'] in line for line in watch.render_full(full))
    for key in ('counts', 'examples'):
        assert output.value(full)['receipt_skips'][key][0]['reason'] == UNKNOWN_ERROR
        assert receipt[key][0]['reason'] == 'private-value'
    assert receipt['queue_holds'][:len(MIXED)] == list(MIXED)
    assert any('1 queue-operation: ' + UNKNOWN_ERROR in line for line in watch.render_full(full))
    assert 'private-' not in '\n'.join(watch.render_full(full) + watch.render_table(data))
    assert any(primary in line for line in watch.render_full(full) if line.startswith('  queue unknown:'))
    assert 'private-' not in json.dumps(output.value([data, full]))
    assert before == idle.check(state) == idle.Hold('queue-unknown', f'queue unknown: {state.queue_error}')


@pytest.mark.parametrize(('changes', 'expected'), [
    (dict(turn_open=None), 'unknown'),
    (dict(turn_open=True), 'working'),
    (dict(turn_open=True, last_write=AT - timedelta(minutes=11)), 'stalled'),
    (dict(failure=TurnFailure('synthetic', AT)), 'failed'),
    (dict(failure=TurnFailure('synthetic', AT, kind=AUTHENTICATION)), AUTHENTICATION),
    (dict(question=True), 'needs a human'),
])
def test_existing_activity_keeps_its_state_and_reason(monkeypatch, changes, expected):
    monkeypatch.setattr(auth_failure, 'detail', lambda *_: 'synthetic')
    question = changes.get('question', False)
    state = Observed(queue_error=GENERIC, queue_holds=(OWNER,),
                     **{k: v for k, v in changes.items() if k != 'question'})
    act = watch.activity(synthetic(state, True, [], question=question), AT)
    assert act.state == expected and OWNER in act.detail
    assert 'queue unknown' not in watch.activity(synthetic(replace(state, queue_error=None), True, [])).detail


@pytest.mark.parametrize('error', [GROUPED, GENERIC + ' + ' + GROUPED])
def test_grouped_activity_uses_the_original_error(error):
    state = Observed(queue_error=error, queue_holds=(OWNER, GROUPED))
    seat = synthetic(state, False, [])
    assert watch.activity(seat).state == 'unknown'
    assert GROUPED in queue_facts(seat).queue_unknown[0]
    assert watch.activity(synthetic(replace(state, queue_error=GENERIC), False, [])).state == 'idle'


def test_primary_and_secondary_labels_are_fixed_and_keep_their_order():
    task = (OWNER + ', early-watch-binding-unproved, finished-child-consumption-unproved, '
            'finished-child-owner-unproved, intervening-turn, paired-watch-unproved')
    relaunch = ('Bash relaunch: restart-watch unproved (restart-evidence-unproved), '
                'stop-dequeue unproved (task phase unknown, undated-evidence, task-evidence-unproved)')
    state = Observed(queue_error=GENERIC, queue_holds=(
        'task queue: private-value', task + ', /private-value', relaunch,
        'Bash relaunch: notice unproved (private-value)', 'watch completion: private-value pending',
        'stopped notice: carrier-unsettled (private-value)', 'private-value: dequeued-bash-owner-unproved'))
    seat = synthetic(state, False, [])
    act = watch.activity(seat)
    facts = queue_facts(seat)
    assert act.detail == f'queue unknown: {GENERIC} · task queue: {UNKNOWN}'
    assert facts.queue_unknown == ['sample: ' + act.detail]
    assert facts.queue_diagnostics == [dict(seat='sample', holds=(
        'task queue: ' + UNKNOWN, task + ', ' + UNKNOWN, relaunch, 'Bash relaunch: ' + UNKNOWN,
        'watch completion: ' + UNKNOWN, 'stopped notice: ' + UNKNOWN, UNKNOWN))]
    known_first = replace(state, queue_holds=(task + ', private-value', *MIXED))
    assert watch.activity(synthetic(known_first, True, [])).detail == f'queue unknown: {GENERIC} · {OWNER}'
    assert 'private-value' not in json.dumps(output.value(facts))
    assert queue_display.holds(['private-family: unknown, unknown', None]) == (UNKNOWN + ', ' + UNKNOWN, UNKNOWN)
    assert queue_display.holds('private-value') == (UNKNOWN,)


@pytest.mark.usefixtures('synthetic_disk_room')
def test_snapshot_keeps_reason_and_an_older_framework_falls_back_cold(published, monkeypatch):
    ship, _, clock, reading = published
    current = row(watch.activity(synthetic(Observed(queue_error=GENERIC, queue_holds=(EARLY,)), True, [])))
    reading = {**reading, 'seats': [current]}
    status_snapshot.publish(ship, reading, wall=clock[0], monotonic=clock[1],
                            framework=presentation.framework_stamp(), stamp=presentation.fingerprint(ship.file))
    calls = []
    monkeypatch.setattr(watch, 'status_reading', lambda *_: calls.append('cold') or reading)
    served = status()
    assert served['reading']['mode'] == 'served' and not calls
    assert EARLY in served['seats'][0]['activity']['detail']
    public = status_snapshot._projection(output.value(reading), clock[0], None, None)
    assert public['seats'][0]['activity'] == 'idle' and EARLY not in json.dumps(public)
    path = status_snapshot.path(ship.runtime)
    old = json.loads(path.read_text())
    old['framework'] = ['old']
    old['reading']['seats'][0]['activity']['detail'] = f'queue unknown: {GENERIC}'
    path.write_text(json.dumps(old))
    cold = status()
    assert cold['reading']['mode'] == 'cold' and cold['reading']['fallback_reason'] == 'framework-changed'
    assert calls == ['cold'] and EARLY in cold['seats'][0]['activity']['detail']


def words(node, reader):
    """Fixed alternatives at a reader emission site. A new expression form needs review."""
    if isinstance(node, ast.IfExp):
        return words(node.body, reader) | words(node.orelse, reader)
    if isinstance(node, ast.Tuple):
        return set().union(*(words(item, reader) for item in node.elts))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        # Launch proof combines tuples of causes.
        assert isinstance(node.right, ast.IfExp)
        return words(node.left, reader) | words(node.right, reader)
    if isinstance(node, ast.Name):
        word = getattr(reader, node.id)  # includes imported aliases
    else:
        assert isinstance(node, ast.Constant), ast.unparse(node)
        word = node.value
    assert isinstance(word, str)
    return {word}


def test_task_display_covers_reader_vocabulary():
    queue = claude_background.TaskNoticeQueue
    causes = set(queue.ATTRIBUTION | queue.NAMED)
    tree = ast.parse(inspect.getsource(claude_background.TaskNoticeQueue))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) in {
                'self.hold', 'self._unknown', 'self.rests_on', 'self.rests_on_own_slot', 'causes.add'}:
            # Both assignments to cause are collected below, including the failed notice override.
            if ast.unparse(node.args[0]) != 'cause':
                causes.update(words(node.args[0], claude_background))
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == 'cause':
            causes.update(words(node.value, claude_background))
        if isinstance(node, ast.SetComp) and isinstance(node.elt, ast.Constant):
            causes.update(words(node.elt, claude_background))
    for node in ast.walk(ast.parse(inspect.getsource(claude))):
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == 'proof_causes':
            causes.update(words(node.value, claude))
    causes.remove('stopped')  # the reader displays this as its own counted family
    assert causes == queue_display._TASK
    for cause in causes:
        line = f'task queue: {cause}'
        assert queue_display.holds([line]) == (line,)


def test_queue_errors_cover_both_readers_and_receipts():
    errors = set()
    for reader, source in ((claude, inspect.getsource(claude)), (grok_record, inspect.getsource(grok_record))):
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'skip':
                if len(node.args) == 3 and getattr(node.args[1], 'value', None) == 'queue-operation':
                    for word in words(node.args[2], reader):
                        counts = [dict(kind='queue-operation', reason=word)]
                        assert queue_display.receipt(dict(counts=counts))['counts'] == counts
            if isinstance(node, ast.keyword) and node.arg == 'queue_error':
                value = node.value
            elif isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == 'self.queue_error':
                value = node.value
            else:
                continue
            if isinstance(value, ast.BoolOp):
                # The previous error wins over the local reason in Claude's _state.
                assert ast.unparse(value) == 'state.queue_error or reason'
                method, = (m for m in ast.walk(tree) if isinstance(m, ast.FunctionDef)
                           and m.name == '_state' and node in ast.walk(m))
                value, = (a.value for a in ast.walk(method) if isinstance(a, ast.Assign)
                          and ast.unparse(a.targets[0]) == 'reason')
            if isinstance(value, ast.JoinedStr):
                head, separator, suffix = value.values
                assert ast.unparse(head.value) == 'state.queue_error' and separator.value == ' + '
                value = suffix.value
            errors.update(words(value, reader))
    assert errors == queue_display._ERRORS
    for error in errors:
        assert queue_display.reason(error, ()) == (
            GENERIC + ' · no reason recorded' if error == GENERIC else error)


def phase_words(source, constructor, position, field):
    """Initial phases and subsequent assignments, including parallel updates."""
    phases = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == constructor:
            phases.update(words(node.args[position], claude_background))
        if isinstance(node, ast.Assign):
            target, value = node.targets[0], node.value
            if isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple):
                for lhs, rhs in zip(target.elts, value.elts, strict=True):
                    if ast.unparse(lhs) == field:
                        phases.update(words(rhs, claude_background))
            elif ast.unparse(target) == field:
                phases.update(words(value, claude_background))
    assert phases
    return phases


def test_queue_display_recognizes_reader_phases():
    completion = phase_words(inspect.getsource(claude_background.WatchCompletionQueue),
                             'WatchCompletion', 4, 'pending.phase')
    relaunch = phase_words(inspect.getsource(claude_background.BashRelaunchQueue), 'WatchExit', 1, 'exit.phase')
    relaunch.update(claude_background.ORDINARY_RELAUNCH_STEPS)
    for version in (claude_background.VERSION, 'other'):
        remote = claude_background.RemoteWatchExit(SimpleNamespace(version=version), 'remote', AT, 'parent')
        relaunch.update(remote.steps)
    for family, phases in [('watch completion', completion), ('Bash relaunch', relaunch)]:
        for phase in phases:
            for state in ('pending', 'unproved'):
                line = f'{family}: {phase} {state}'
                assert queue_display.holds([line]) == (line,)
    grouped = f'grouped restart: {claude_background.GROUPED_UNPROVED}'
    assert queue_display.holds([grouped]) == (grouped,)
