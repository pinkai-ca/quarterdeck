"""The check before the grouped restart (2.1.358): the probe's acknowledged job, its close as the record's last row and
its reserved input admit the restart, with no cost row, which that release writes only when it stops; the checkpoint
wait is skipped there and kept as skipped. Every other release still needs a cost checkpoint ending the record.

Generated records and stand-in collectors only: no program, server, credential, network or saved record.
"""
from __future__ import annotations

from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_background as background
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_evidence as native
from quarterdeck.harness import claude_qualification_seat as collector_module
from quarterdeck.harness import claude_qualification_shapes as shapes
from tests.contract import test_claude_331_bash_resume as bash_resume
from tests.contract import test_claude_own_watch as own_watch
from tests.unit.test_claude_qualification import jsonl, measured_launch

GROUPED = forms.Artifact(forms.GROUPED_VERSION, 'b' * 64)
ORDINARY = forms.Artifact('2.1.333', 'b' * 64)
BEFORE = measured_launch(-1)
SUBMISSION = dict(prefix='p', reservation='r' * 64, at='t')


def probe():
    """The probe's turn: typed input, the background job, its acknowledgement, the close, the last prompt, the cost."""
    return bash_resume.before_restart(native.RESTART_COMMAND)


def close_of(rows):
    return next(n for n, row in enumerate(rows) if row.get('subtype') == 'turn_duration')


def collector(candidate):
    item = object.__new__(collector_module.Collector)
    item.candidate, item.restart_submission, item.waits = candidate, SUBMISSION, {}
    item.restart_exit = None
    return item


@pytest.fixture
def inputs(monkeypatch):
    """_restart_input as a stand-in whose answer the test sets; the calls it saw, by the close it was given."""
    seen = SimpleNamespace(answer=True, ends=[], data=[])

    def restart_input(rows, data, job, end, j=native.PLAIN):
        seen.ends.append(end)
        seen.data.append(data)
        return seen.answer
    monkeypatch.setattr(native, '_restart_input', restart_input)
    return seen


def turn(candidate, rows):
    found = (('record.jsonl', (1, 2), own_watch.SESSION, b''), dict(record=jsonl(rows)))
    return collector(candidate).unread_turn(found, BEFORE)


def test_the_grouped_turn_passes_with_the_close_last_and_the_input_proved(inputs):
    rows = probe()
    rows = rows[:close_of(rows) + 1]
    assert turn(GROUPED, rows) is True
    assert inputs.ends == [close_of(rows)]
    assert inputs.data[0]['before'] == BEFORE and inputs.data[0]['submission'] == SUBMISSION


@pytest.mark.parametrize('after', ['last-prompt', 'last-prompt and cost', 'cost'])
def test_any_row_after_the_close_holds_the_grouped_turn(inputs, after):
    rows = probe()
    end = close_of(rows)
    tail = {'last-prompt': rows[end + 1:end + 2], 'last-prompt and cost': rows[end + 1:], 'cost': rows[-1:]}[after]
    assert turn(GROUPED, rows[:end + 1] + tail) is False
    assert inputs.ends == []   # the reserved input is never consulted for a turn that does not settle


def test_no_close_holds_the_grouped_turn(inputs):
    rows = probe()
    assert turn(GROUPED, rows[:close_of(rows)]) is False


def test_an_unacknowledged_job_holds_the_grouped_turn(inputs):
    rows = probe()
    end = close_of(rows)
    assert turn(GROUPED, [row for n, row in enumerate(rows[:end + 1]) if n != 2]) is False   # the acknowledgement


def test_an_unproved_reserved_input_holds_the_grouped_turn(inputs):
    rows = probe()
    inputs.answer = False
    assert turn(GROUPED, rows[:close_of(rows) + 1]) is False
    assert inputs.ends == [close_of(rows)]


def test_the_ordinary_turn_still_needs_the_cost_checkpoint_ending_the_record(inputs):
    rows = probe()
    end = close_of(rows)
    assert turn(ORDINARY, rows) is True
    assert turn(ORDINARY, rows[:end + 1]) is False                       # the close last: no checkpoint
    assert turn(ORDINARY, rows[:end + 2]) is False                       # the last prompt alone
    assert turn(ORDINARY, rows + [rows[end + 1]]) is False               # the checkpoint no longer last


class Ticket:
    step = forms.Step.CANDIDATE_RESTART

    def guard(self):
        pass


def test_the_grouped_checkpoint_wait_is_skipped_without_a_read():
    item = collector(GROUPED)
    item.record = lambda: pytest.fail('the skipped wait reads nothing')
    item.stage_wait = lambda *args, **kwargs: pytest.fail('the skipped wait runs no wait')
    item.restart_checkpoint(Ticket(), True)
    assert item.waits == {'checkpoint': collector_module.SKIPPED}
    assert item.waits['checkpoint'] is not collector_module.SKIPPED   # a copy: the constant stays unchanged


def test_the_ordinary_checkpoint_wait_still_runs_and_is_kept():
    item = collector(ORDINARY)
    calls = []
    item.stage_wait = lambda ticket, name, observe, *, deadline=None: calls.append((name, deadline is not None))
    item.restart_checkpoint(Ticket(), False)
    assert calls == [('checkpoint', True)]
    assert 'checkpoint' not in item.waits   # stage_wait, a stand-in here, keeps it


def test_the_trace_keeps_a_skipped_wait_as_skipped_and_invents_no_evidence():
    kept = shapes.wait(collector_module.SKIPPED, aliases={})
    assert kept == {'outcome': 'skipped', 'polls': 0, 'elapsed_ms': 0, 'read_rows': [], 'rows': []}
    traced = shapes.diagnostics(waits={'checkpoint': dict(collector_module.SKIPPED)})
    assert traced['restart_waits'] == {'checkpoint': kept}


# ---- the old launch's exit, observed at the opening guard before the resumed window opens ----

ROUTE = dict(type='api-request-route', sessionId=own_watch.SESSION, provider='p', credential='c')


def exit_rows():
    """The read before the stop (the probe's turn ending at its close) and the exit block 2.1.358 writes after it, as
    measured: the last prompt linked to the close naming the reserved input, one route row, the cost state, then the
    probe's own killed notice enqueued and dequeued. Every value is synthetic."""
    rows = probe()
    end = close_of(rows)
    closed = rows[:end + 1]
    job = native._restart_acknowledged(closed, BEFORE, own_watch.SESSION)
    _, _, block, _, ack, task = job
    killed = background.shell_notice_text(SimpleNamespace(task=task, call=block['id']), 'killed', ack)
    later = lambda seconds: (native.when(rows[end]['timestamp']) + timedelta(seconds=seconds)).isoformat()
    prompt = dict(rows[end + 1], lastPrompt=native.RESTART_INPUT)
    put = dict(type='queue-operation', operation='enqueue', timestamp=later(1), sessionId=own_watch.SESSION,
               content=killed)
    take = dict(type='queue-operation', operation='dequeue', timestamp=later(2), sessionId=own_watch.SESSION)
    return closed, [prompt, dict(ROUTE), rows[-1], put, take]


def exit_world(monkeypatch, tmp_path, *, tail=None, change=None):
    """A grouped collector whose pre-stop read ends at the close, and the record, end record and processes its exit
    observation reads, changed by CHANGE. Returns (collector, checkpoint, calls)."""
    from quarterdeck import launch_teardown

    closed, block = exit_rows()
    old = jsonl(closed).encode()
    tail = block if tail is None else tail
    new = old + jsonl(tail).encode() if tail else old
    path, inode = tmp_path / 'record.jsonl', (1, 2)
    checkpoint = (path, inode, own_watch.SESSION, old)
    calls = SimpleNamespace(read=0)

    def joined(seat, found):
        calls.read += 1
        assert found == path
        raw = b'x' + new[1:] if change == 'prefix' else new
        return (path, (1, 3) if change == 'inode' else inode, own_watch.SESSION, raw)

    def read_bytes(target, bound):
        if change == 'unreadable end':
            raise OSError('unreadable')
        return b'{}', None
    monkeypatch.setattr(collector_module, 'joined_record', joined)
    monkeypatch.setattr(collector_module, 'read_bytes', read_bytes)
    monkeypatch.setattr(launch_teardown, 'ended_identity', lambda raw, at, formats: (
        (BEFORE['pid'] + 1, BEFORE['start']) if change == 'other end' else (BEFORE['pid'], BEFORE['start'])))
    monkeypatch.setattr(collector_module, 'process_alive', lambda pid, start: change == 'alive')
    item = collector(GROUPED)
    item.seat = SimpleNamespace(trusted=tmp_path, launched=lambda: 'new' if change == 'launched' else None,
                                opening_guard=None)
    return item, checkpoint, calls


def test_the_measured_exit_block_is_the_observed_exit(monkeypatch, tmp_path):
    item, checkpoint, _ = exit_world(monkeypatch, tmp_path)
    found = item.exit_observation(checkpoint, BEFORE)
    assert found[3].startswith(checkpoint[3]) and found[3] != checkpoint[3]
    first = len(exit_rows()[0])
    assert item.waits['exit']['outcome'] == 'proved' and item.waits['exit']['read'] == tuple(range(first, first + 5))
    traced = shapes.wait(item.waits['exit'], aliases={})
    assert [row['row'] for row in traced['rows']] == list(range(first + 1, first + 6))
    dumped = json.dumps(traced)
    assert '"c"' not in dumped and '"p"' not in dumped   # the route row's shape only, never its values


@pytest.mark.parametrize('change', ['prefix', 'inode', 'other end', 'unreadable end', 'alive', 'launched'])
def test_an_exit_not_the_old_launch_s_own_stops_before_the_window(monkeypatch, tmp_path, change):
    item, checkpoint, _ = exit_world(monkeypatch, tmp_path, change=change)
    with pytest.raises(qualification.Stop):
        item.exit_observation(checkpoint, BEFORE)
    assert item.waits['exit']['outcome'] == 'stopped'


def damaged(case):
    """The measured exit block with one fault: a row missing, added, moved or with one value changed."""
    closed, (prompt, route, cost, put, take) = exit_rows()
    _, _, block, _, ack, task = native._restart_acknowledged(closed, BEFORE, own_watch.SESSION)
    notice = lambda status, call: background.shell_notice_text(SimpleNamespace(task=task, call=call), status, ack)
    assert notice('killed', block['id']) == put['content']
    at_close = closed[-1]['timestamp']
    return {'nothing': [],
            'the earlier three-row exit': [prompt, route, cost],
            'only the enqueue': [prompt, route, cost, put],
            'a row after the pair': [prompt, route, cost, put, take, dict(take)],
            'no route': [prompt, cost, put, take],
            'two routes': [prompt, route, dict(route), cost, put, take],
            'no cost': [prompt, route, put, take],
            'two costs': [prompt, route, cost, dict(cost), put, take],
            'cost after the pair': [prompt, route, put, take, cost],
            'the pair swapped': [prompt, route, cost, take, put],
            'enqueue not an enqueue': [prompt, route, cost, dict(put, operation='dequeue'), take],
            'dequeue not a dequeue': [prompt, route, cost, put, dict(take, operation='enqueue')],
            'another notice': [prompt, route, cost, dict(put, content=notice('completed', block['id'])), take],
            'another call': [prompt, route, cost, dict(put, content=notice('killed', 'another-call')), take],
            'dequeue before the enqueue': [prompt, route, cost, put, dict(take, timestamp=at_close)],
            'enqueue not after the close': [prompt, route, cost, dict(put, timestamp=at_close), take],
            'pair of another session': [prompt, route, cost, put, dict(take, sessionId='other')],
            'route of another session': [prompt, dict(route, sessionId='other'), cost, put, take],
            'prompt of another close': [dict(prompt, leafUuid='other'), route, cost, put, take],
            'prompt of another input': [dict(prompt, lastPrompt='other'), route, cost, put, take],
            'enqueue key added': [prompt, route, cost, dict(put, extra=1), take],
            'dequeue with content': [prompt, route, cost, put, dict(take, content=put['content'])]}[case]


EXIT_CASES = ('nothing', 'the earlier three-row exit', 'only the enqueue', 'a row after the pair', 'no route',
              'two routes', 'no cost', 'two costs', 'cost after the pair', 'the pair swapped', 'enqueue not an enqueue',
              'dequeue not a dequeue', 'another notice', 'another call', 'dequeue before the enqueue',
              'enqueue not after the close', 'pair of another session', 'route of another session',
              'prompt of another close', 'prompt of another input', 'enqueue key added', 'dequeue with content')


@pytest.mark.parametrize('case', EXIT_CASES)
def test_an_exit_tail_other_than_the_exit_block_stops_before_the_window(monkeypatch, tmp_path, case):
    item, checkpoint, _ = exit_world(monkeypatch, tmp_path, tail=damaged(case))
    with pytest.raises(qualification.Stop):
        item.exit_observation(checkpoint, BEFORE)
    assert item.waits['exit']['outcome'] == 'stopped'


def test_the_guard_still_refuses_an_opening_and_observes_the_exit_once(monkeypatch, tmp_path):
    item, checkpoint, calls = exit_world(monkeypatch, tmp_path)
    with qualification.no_opening(item.seat):
        item.observe_exit(checkpoint, BEFORE)
        with pytest.raises(qualification.Stop, match=qualification.UNRESERVED_OPENING):
            item.seat.opening_guard('an opening')
        assert item.restart_exit is None and calls.read == 0
        item.seat.opening_guard(None)
        item.seat.opening_guard(None)
    assert item.restart_exit is not None and calls.read == 1
    assert item.seat.opening_guard is None   # no_opening restores the seat's guard


def test_only_the_exit_form_takes_the_exit_mark():
    raw = jsonl(probe()).encode()
    prefix = raw[:raw.index(b'\n') + 1]
    assert native._boundary(raw, native.exit_boundary(prefix), exit=True) == 1
    assert native._boundary(raw, native.record_boundary(prefix), exit=True) is None
    assert native._boundary(raw, native.exit_boundary(prefix)) is None
    assert native._boundary(raw, native.record_boundary(prefix)) == 1
