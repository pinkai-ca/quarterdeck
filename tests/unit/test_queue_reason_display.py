"""Private queue reasons from synthetic reader states. No native program or service."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from quarterdeck import auth_failure, idle, output, presentation, status_snapshot, watch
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
    (Observed(queue_error='private-value'), 'no reason recorded'),
    (Observed(queue_error=GENERIC, queue_holds=('task queue: private-value',)), 'no reason recorded'),
    (Observed(queue_error=GENERIC, queue_holds=('task queue: early-watch-binding-pending',)),
     'task queue: early-watch-binding-pending'),
])
def test_queue_cause_in_status_and_watch(tmp_path, monkeypatch, human, state, primary):
    calls = []
    seat = synthetic(state, human, calls)
    reading = row(watch.activity(seat))
    facts = queue_facts(seat)
    assert calls == ['record'] * (1 if human else 2)
    assert reading.activity.state == 'idle'
    assert primary in reading.activity.detail
    data = dict(service='ok', seats=[reading], facts=facts, usage=[], open_orders=[])
    assert primary in output.value(data)['seats'][0]['activity']['detail']
    assert primary in next(line for line in watch.render_table(data) if line.startswith('sample '))
    if human:
        assert not facts.queue_unknown and not facts.queue_diagnostics
    else:
        assert facts.queue_unknown == [f'sample: {reading.activity.detail}']
        assert primary in output.value(facts)['queue_unknown'][0]

    seat.ship = SimpleNamespace(runtime=tmp_path)
    # A paired watch may add its own launch hold beside the other receipt causes.
    receipt_holds = [EARLY + ', finished-child-consumption-unproved, finished-child-owner-unproved, '
                     'paired-watch-unproved', LAUNCH]
    receipt = dict(total=1, counts=[], examples=[], omitted=0,
                   queue_holds=['task queue: private-value', *receipt_holds])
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
    assert receipt['queue_holds'][0] == 'task queue: private-value'
    assert 'private-value' not in '\n'.join(watch.render_full(full))
    assert any(primary in line for line in watch.render_full(full) if line.startswith('  queue unknown:'))
    assert 'private-value' not in json.dumps(output.value([data, full]))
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
    assert act.detail == f'queue unknown: {GENERIC} · {OWNER}'
    assert facts.queue_unknown == ['sample: ' + act.detail]
    assert facts.queue_diagnostics == [dict(seat='sample', holds=(task, relaunch))]
    assert 'private-value' not in json.dumps(output.value(facts))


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
