"""The release check's queue stage keeps each of its waits by name, as the restart stage does: proved, expired,
stopped or unreached, with its polls, its time and, for a watch wait, the three watch counts it last read. The
stage's own flow is unchanged: the same waits in the same order, the same predicates, and the same conditions for
both ship messages and every later action.

Stand-in collectors only: no program, record, seat or network.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification_seat as collector_module
from quarterdeck.harness import claude_qualification_shapes as shapes
from quarterdeck.harness.claude_qualification import Stop

PROVED = {name: 'proved' for name in collector_module.QUEUE_WAITS}


class Ticket:
    step = forms.Step.CANDIDATE_QUEUE

    def __init__(self, stop_at=None):
        self.stop_at = stop_at
        self.current = None

    def guard(self):
        if self.stop_at is not None and self.current == self.stop_at:
            raise Stop('service stopping')


@pytest.fixture
def stage(tmp_path, monkeypatch):
    """A collector at the queue stage. ``state.fails`` names the waits whose observation never succeeds; the watch
    counts follow the messages sent, as the watch would."""
    monkeypatch.setattr(collector_module, 'Door', lambda seat: None)
    monkeypatch.setattr(collector_module, 'TAKE_SECONDS', 0.2)
    c = collector_module.Collector(None, None, forms.Artifact('2.1.331', 'a' * 64), forms.Artifact('2.1.333', 'b' * 64))
    state = SimpleNamespace(fails=set(), events=[], current=None)
    c.seat = SimpleNamespace(ship=SimpleNamespace(workspace=tmp_path))
    c.launch = dict(pane='%2', pid=101)

    def failing(name, value):
        state.current = name
        return None if name in state.fails else value

    def counts():
        sent = state.events.count('message first') + state.events.count('message second')
        starts = 1 + sent if 'first enqueue' not in state.fails else 1
        return (0 if 're-arm' in state.fails else starts, 0 if 'first enqueue' in state.fails else sent,
                0 if 'callback' in state.fails else sent - 1)

    c.working_tool = lambda: failing('working tool', {'frame': True})
    c.ship_message = lambda which: state.events.append(f'message {which}')
    c.watch_reading = lambda: counts()
    c.press_input = lambda ticket: state.events.append('press')
    c.queue_frame = lambda: failing('working queue', 'working-queue proof')
    c.record_capture = lambda name: failing({'root-turn': 'root turn', 'busy-watch': 'busy watch'}.get(name, name),
                                            f'{name} proof')
    original = c.stage_wait

    def stage_wait(ticket, name, observe, **options):
        ticket.current = name
        return original(ticket, name, observe, **options)

    c.stage_wait = stage_wait
    return c, state, tmp_path


def run(c, ticket=None):
    return list(c.queue_input(ticket or Ticket()))


def outcomes(c):
    return {name: item['outcome'] for name, item in c.queue_waits.items()}


def test_every_wait_proved_keeps_the_flow_and_the_counts(stage):
    c, state, workspace = stage
    yielded = run(c)
    assert yielded == ['working-queue proof', 'root-turn proof', 'queue-settlement proof', 'busy-watch proof']
    assert state.events == ['message first', 'press', 'message second']
    assert outcomes(c) == PROVED
    assert list(c.queue_waits) == list(collector_module.QUEUE_WAITS)
    assert c.queue_waits['first enqueue']['progress'] == dict(starts=2, enqueues=1, closes=0)
    assert c.queue_waits['callback']['progress'] == dict(starts=3, enqueues=2, closes=1)
    assert 'progress' not in c.queue_waits['root turn'] and 'progress' not in c.queue_waits['working tool']
    assert all(item['polls'] >= 1 for item in c.queue_waits.values())
    assert (workspace / '.qualification-release').exists()
    assert c.waits == {}, "the restart stage's own record is untouched"


def test_no_working_tool_stops_as_before_and_leaves_the_rest_unreached(stage):
    c, state, _ = stage
    state.fails = {'working tool'}
    with pytest.raises(Stop) as stopped:
        run(c)
    assert str(stopped.value) == 'working tool unconfirmed'
    assert state.events == []
    assert outcomes(c) == {**{name: 'unreached' for name in collector_module.QUEUE_WAITS}, 'working tool': 'expired'}


def test_an_expired_first_enqueue_is_named_and_the_stage_goes_on_as_before(stage):
    c, state, _ = stage
    state.fails = {'first enqueue'}
    run(c)
    assert outcomes(c)['first enqueue'] == 'expired'
    assert c.queue_waits['first enqueue']['progress']['enqueues'] == 0
    assert state.events[:2] == ['message first', 'press']


@pytest.mark.parametrize('name', ['working queue', 'root turn', 'busy watch'])
def test_an_expired_capture_wait_is_named_and_changes_nothing_after_it(stage, name):
    c, state, _ = stage
    state.fails = {name}
    yielded = run(c)
    assert outcomes(c) == {**PROVED, name: 'expired'}
    assert state.events == ['message first', 'press', 'message second']
    assert len(yielded) == 3


def test_no_re_arm_sends_no_second_message_and_leaves_the_callback_unreached(stage):
    c, state, _ = stage
    state.fails = {'re-arm'}
    run(c)
    assert state.events == ['message first', 'press']
    assert outcomes(c)['re-arm'] == 'expired' and outcomes(c)['callback'] == 'unreached'
    assert c.queue_waits['re-arm']['progress']['starts'] == 0


def test_an_expired_callback_is_named(stage):
    c, state, _ = stage
    state.fails = {'callback'}
    run(c)
    assert outcomes(c) == {**PROVED, 'callback': 'expired'}
    assert c.queue_waits['callback']['progress']['closes'] == 0


@pytest.mark.parametrize('at', ['first enqueue', 'busy watch', 'callback'])
def test_a_stop_inside_a_wait_is_stopped_and_every_later_wait_unreached(stage, at):
    c, state, _ = stage
    state.fails = {at}  # it keeps polling, so its guard runs and stops it
    with pytest.raises(Stop):
        run(c, Ticket(stop_at=at))
    order = collector_module.QUEUE_WAITS
    seen = outcomes(c)
    assert seen[at] == 'stopped'
    assert all(seen[name] == 'proved' for name in order[:order.index(at)])
    assert all(seen[name] == 'unreached' for name in order[order.index(at) + 1:])


def test_the_trace_keeps_the_queue_waits_by_shape_and_counts_alone(stage):
    c, state, _ = stage
    state.fails = {'callback'}
    run(c)
    kept = shapes.diagnostics(queue_waits=c.queue_waits)['queue_waits']
    assert list(kept) == list(collector_module.QUEUE_WAITS)
    assert kept['callback'] == dict(outcome='expired', polls=kept['callback']['polls'],
                                    elapsed_ms=kept['callback']['elapsed_ms'], read_rows=[], rows=[],
                                    progress=dict(starts=3, enqueues=2, closes=0))
    for item in kept.values():
        assert set(item) <= {'outcome', 'polls', 'elapsed_ms', 'read_rows', 'rows', 'progress'}
        assert item['outcome'] in ('proved', 'expired', 'stopped', 'unreached')


def test_earlier_traces_are_unchanged_without_queue_waits():
    plain = shapes.diagnostics()
    assert 'queue_waits' not in plain and 'restart_waits' not in plain
    restart = dict(outcome='expired', polls=2, elapsed_ms=10, read=(1, 2), rows={})
    kept = shapes.diagnostics(waits={'close': restart})
    assert kept['restart_waits']['close'] == dict(outcome='expired', polls=2, elapsed_ms=10, read_rows=[2, 3], rows=[])
    assert 'queue_waits' not in kept


# A watch reading that cannot be counts: the driver paces on zeros as before, the trace keeps the fixed word.

@pytest.fixture
def reader(monkeypatch):
    """A collector whose record reads come from ``reads``, one per call, the last repeated."""
    monkeypatch.setattr(collector_module, 'Door', lambda seat: None)
    monkeypatch.setattr(collector_module, 'TAKE_SECONDS', 0.3)
    c = collector_module.Collector(None, None, forms.Artifact('2.1.331', 'a' * 64), forms.Artifact('2.1.333', 'b' * 64))
    c.launch = dict(pane='%2', pid=101, at='2031-01-01T00:00:00+00:00', version='2.1.333')
    reads = []

    def record():
        value = reads.pop(0) if len(reads) > 1 else reads[0]
        return None if value is None else (None, dict(record=value, session='synthetic-session'))

    c.record = record
    return c, reads


GOOD = '{"type": "custom-title"}\n'  # a complete record of one bookkeeping row: genuinely no watch events


def first_enqueue(c):
    return c.stage_wait(Ticket(), 'first enqueue', lambda: c.watch_progress()[1] >= 1, kept=c.queue_waits)


def test_a_missing_record_paces_on_zeros_and_is_kept_as_unavailable(reader):
    c, reads = reader
    reads.append(None)
    assert c.watch_progress() == (0, 0, 0)
    assert first_enqueue(c) is None
    assert c.queue_waits['first enqueue']['outcome'] == 'expired'
    assert c.queue_waits['first enqueue']['progress'] == 'record unavailable'
    kept = shapes.diagnostics(queue_waits=c.queue_waits)['queue_waits']['first enqueue']
    assert kept['progress'] == 'record unavailable'


def test_an_unreadable_record_paces_on_zeros_and_is_kept_as_unreadable(reader):
    c, reads = reader
    reads.append('{not a record\n')
    assert c.watch_progress() == (0, 0, 0)
    first_enqueue(c)
    assert c.queue_waits['first enqueue']['progress'] == 'record unreadable'


def test_a_good_read_then_an_unavailable_one_keeps_no_earlier_counts(reader):
    c, reads = reader
    reads.extend([GOOD, GOOD, None])  # a good read twice, then no record
    assert c.watch_progress() == (0, 0, 0) and c.last_progress == (0, 0, 0), 'the first read is counts'
    first_enqueue(c)
    item = c.queue_waits['first enqueue']
    assert item['polls'] >= 2 and item['progress'] == 'record unavailable'


def test_a_genuine_zero_is_kept_as_counts(reader):
    c, reads = reader
    reads.append(GOOD)
    first_enqueue(c)
    assert c.queue_waits['first enqueue']['progress'] == dict(starts=0, enqueues=0, closes=0)
    kept = shapes.diagnostics(queue_waits=c.queue_waits)['queue_waits']['first enqueue']
    assert kept['progress'] == dict(starts=0, enqueues=0, closes=0)


def test_an_unreached_wait_keeps_no_reading_at_all(stage):
    c, state, _ = stage
    state.fails = {'re-arm'}
    run(c)
    assert c.queue_waits['callback'] == dict(collector_module.UNREACHED)
    assert 'progress' not in shapes.diagnostics(queue_waits=c.queue_waits)['queue_waits']['callback']


def test_the_watch_waits_only_pace_and_prove_no_case_themselves(stage):
    """Every watch wait proved and every capture failing: the stage yields nothing, so no qualification case is
    proved by a timing wait."""
    c, state, _ = stage
    state.fails = {'working queue', 'root turn', 'busy watch'}
    c.record_capture = lambda name: None
    assert run(c) == []
    assert all(c.queue_waits[name]['outcome'] == 'proved' for name in ('first enqueue', 're-arm', 'callback'))
