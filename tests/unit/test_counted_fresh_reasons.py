"""The counted fresh start's explanations: which manual_ready predicate refused the counted recheck, by a fixed label,
and the actual post admission wait against the shared budget that remained. Fixed labels and seconds only; no decision
changes, and nothing is read again to explain one."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, handoff_refresh, idle, post, ship_locks

T0 = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)
# The stand-ins manual_ready reads through, in the order its proof reaches them.
SEQUENCE = ('threshold_reserves', 'decode', 'refusal', 'store.get', 'current', 'key_for', 'matches_prefix',
            'valid_binding', '_posting_turn', 'idle.check', 'idle.second')


@dataclass
class State:
    last_input_at: datetime | None = T0
    queued: tuple = ('waiting',)
    queue_error: str | None = None
    active_tools: tuple = ()
    open_tool: object = None
    completed_turns: list = field(default_factory=lambda: [SimpleNamespace(ended=T0 + timedelta(minutes=5))])


def world(monkeypatch):
    """A generated armed crew turn that manual_ready proves, with every read it makes recorded in order."""
    calls = []
    ready = {'ready': 'generated'}
    intent = {'refused': None, 'revision': 'r1', 'binding': ready, 'report': 'generated report'}
    case = SimpleNamespace(
        calls=calls,
        seat=SimpleNamespace(name='worker-1', session=SimpleNamespace(human=False),
                             spec=SimpleNamespace(up=True, fresh_after_compactions=2, harness='codex')),
        screen=SimpleNamespace(unknown=False),
        intent=intent,
        data={'ready': ready, 'attestation': intent, 'transition': None, 'manual_revision': 'r1',
              'manual': compaction.GATE_UNKNOWN + ' generated', 'count': 2, 'source_launch': 'launch-1',
              'source': {'record': '/generated/record', 'harness': 'codex', 'conversation': 'c1'},
              'extent': 10, 'digest': 'd1'},
        handoff=SimpleNamespace(at=T0 - timedelta(minutes=1)),
        report=SimpleNamespace(kind='report', id='rep-1', at=T0 + timedelta(minutes=1)),
        state=State(),
        reserves=True, refused=None, stored=None, launch_key='launch-1', prefix=True, binding=True, turn='turn-1',
        first='tools-unknown', second='tools-unknown')
    case.reading = SimpleNamespace(complete=True, turn=True, state=case.state, count=2, conversation='c1')
    case.evidence = {'turn': 'turn-1'}
    case.selected = (SimpleNamespace(id='ord-1'), case.handoff, case.evidence)

    def seen(name, value):
        calls.append(name)
        return value

    def matches_prefix(extent, digest):
        return seen('matches_prefix', case.prefix)
    case.reading.matches_prefix = matches_prefix
    case.store = SimpleNamespace(get=lambda ident: seen('store.get', case.report if case.stored is None else case.stored))
    monkeypatch.setattr(handoff_refresh, 'threshold_reserves', lambda *a: seen('threshold_reserves', case.reserves))
    monkeypatch.setattr(compaction, 'decode', lambda raw: seen('decode', case.report))
    monkeypatch.setattr(compaction, 'refusal', lambda *a: seen('refusal', case.refused))
    monkeypatch.setattr(compaction, 'current',
                        lambda seat: seen('current', (Path('/generated/record'), case.reading, 'launched')))
    monkeypatch.setattr(compaction, 'key_for', lambda launched: seen('key_for', case.launch_key))
    monkeypatch.setattr(compaction, 'valid_binding', lambda *a: seen('valid_binding', case.binding))
    monkeypatch.setattr(compaction, '_posting_turn', lambda *a: seen('_posting_turn', case.turn))

    def check(state):
        assert state.queued == () and state.queue_error is None  # only waiting input is lifted, as before
        return seen('idle.check', None if case.first is None else SimpleNamespace(dimension=case.first))

    def second(seat, state, hold, *, screen=None):
        return seen('idle.second', (None, None if case.second is None else SimpleNamespace(dimension=case.second),
                                    None))
    monkeypatch.setattr(idle, 'check', check)
    monkeypatch.setattr(idle, 'second', second)
    return case


def later(minutes):
    return T0 + timedelta(minutes=minutes)


# Each predicate's refusal, as a generated change from the proved turn, with how many reads its proof makes first.
CASES = [
    ('human-session', lambda c: setattr(c.seat.session, 'human', True), 0),
    ('seat-not-up', lambda c: setattr(c.seat.spec, 'up', False), 0),
    ('screen-unknown', lambda c: setattr(c.screen, 'unknown', True), 0),
    ('reading-unknown', lambda c: c.data.update(reading_unknown=True), 0),
    ('transition', lambda c: c.data.update(transition='claimed'), 0),
    ('not-ready', lambda c: c.data.update(ready=None), 0),
    ('no-attestation', lambda c: c.data.update(attestation=None), 0),
    ('attestation-refused', lambda c: c.intent.update(refused=True), 0),
    ('no-revision', lambda c: c.intent.update(revision=''), 0),
    ('binding-not-ready', lambda c: c.intent.update(binding={'ready': 'other'}), 0),
    ('manual-revision', lambda c: c.data.update(manual_revision='r0'), 0),
    ('manual-not-gate-unknown', lambda c: c.data.update(manual='manual: other'), 0),
    ('threshold-not-reserved', lambda c: setattr(c, 'reserves', False), 1),
    ('report-refused', lambda c: setattr(c, 'refused', 'refused'), 3),
    ('report-kind', lambda c: setattr(c.report, 'kind', 'order'), 3),
    ('report-not-stored', lambda c: setattr(c, 'stored', SimpleNamespace(id='rep-1')), 4),
    ('report-before-handoff', lambda c: setattr(c.report, 'at', later(-2)), 4),
    ('reading-incomplete', lambda c: setattr(c.reading, 'complete', False), 5),
    ('reading-no-turn', lambda c: setattr(c.reading, 'turn', False), 5),
    ('reading-no-input', lambda c: setattr(c.state, 'last_input_at', None), 5),
    ('count-below-threshold', lambda c: (setattr(c.reading, 'count', 1), c.data.update(count=1)), 5),
    ('count-changed', lambda c: c.data.update(count=3), 5),
    ('source-launch', lambda c: setattr(c, 'launch_key', 'launch-2'), 6),
    ('source-record', lambda c: c.data.update(source={**c.data['source'], 'conversation': 'c2'}), 6),
    ('record-prefix', lambda c: setattr(c, 'prefix', False), 7),
    ('binding-invalid', lambda c: setattr(c, 'binding', False), 8),
    ('posting-turn', lambda c: setattr(c, 'turn', 'turn-2'), 9),
    ('idle-not-tools-unknown', lambda c: setattr(c, 'first', 'tools-known'), 10),
    ('active-tools', lambda c: setattr(c.state, 'active_tools', ('generated',)), 10),
    ('open-tool', lambda c: setattr(c.state, 'open_tool', 'generated'), 10),
    ('no-completed-turn', lambda c: setattr(c.state, 'completed_turns', []), 10),
    ('last-turn-open', lambda c: setattr(c.state, 'completed_turns', [SimpleNamespace(ended=None)]), 10),
    ('report-after-turn', lambda c: setattr(c.report, 'at', later(9)), 10),
    ('second-reading', lambda c: setattr(c, 'second', None), 11),
]


@pytest.mark.parametrize('label, change, reads', CASES, ids=[case[0] for case in CASES])
def test_each_predicate_names_its_refusal_after_exactly_the_reads_before_it(monkeypatch, label, change, reads):
    case = world(monkeypatch)
    change(case)
    assert compaction.manual_ready_refusal(case.seat, case.data, case.store, case.selected, case.screen) == label
    assert case.calls == list(SEQUENCE[:reads]), 'the same order, and nothing read after the refusal'
    case.calls.clear()
    assert compaction.manual_ready(case.seat, case.data, case.store, case.selected, case.screen) is False
    assert case.calls == list(SEQUENCE[:reads]), 'manual_ready decides from the same one evaluation'


def test_a_proved_turn_has_no_label_and_reads_each_source_once(monkeypatch):
    case = world(monkeypatch)
    assert compaction.manual_ready_refusal(case.seat, case.data, case.store, case.selected, case.screen) is None
    assert case.calls == list(SEQUENCE)
    case.calls.clear()
    assert compaction.manual_ready(case.seat, case.data, case.store, case.selected, case.screen) is True
    assert case.calls == list(SEQUENCE)


def log_lines(runtime: Path, event: str) -> list[dict]:
    """The named event's lines, each without its time stamp, so a test can compare every other field exactly."""
    log = runtime / 'log' / 'service.jsonl'
    if not log.exists():
        return []
    lines = [line for line in map(json.loads, log.read_text().splitlines()) if line['event'] == event]
    for line in lines:
        assert isinstance(line.pop('at'), str)
    return lines


def counted_seat(runtime):
    return SimpleNamespace(name='worker-1', ship=SimpleNamespace(runtime=runtime))


@pytest.mark.parametrize('path', ['direct', 'queued'])
def test_a_refused_counted_recheck_logs_its_fixed_label_and_path_and_no_seat(tmp_path, monkeypatch, path):
    monkeypatch.setattr(handoff_refresh, '_can_take_over', lambda seat, acting: True)
    monkeypatch.setattr(compaction, 'manual_ready_refusal', lambda *a: 'record-prefix')
    with post.shared_limit(handoff_refresh.POST_LIMIT), post.limit_label(path):
        assert handoff_refresh._counted_takeover(counted_seat(tmp_path), None, {}, None, None, None) is False
    assert log_lines(tmp_path, 'counted-fresh-refused') == [
        {'event': 'counted-fresh-refused', 'path': path, 'reason': 'record-prefix'}]


def test_a_takeover_the_act_may_not_make_is_named_without_reading_the_proof(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_refresh, '_can_take_over', lambda seat, acting: False)
    monkeypatch.setattr(compaction, 'manual_ready_refusal',
                        lambda *a: pytest.fail('the proof is not read where the act may not take over'))
    assert handoff_refresh._counted_takeover(counted_seat(tmp_path), None, {}, None, None, None) is False
    assert log_lines(tmp_path, 'counted-fresh-refused') == [
        {'event': 'counted-fresh-refused', 'path': None, 'reason': 'takeover-not-allowed'}]


def test_a_proved_takeover_logs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_refresh, '_can_take_over', lambda seat, acting: True)
    monkeypatch.setattr(compaction, 'manual_ready_refusal', lambda *a: None)
    with post.shared_limit(handoff_refresh.POST_LIMIT), post.limit_label('direct'):
        assert handoff_refresh._counted_takeover(counted_seat(tmp_path), None, {}, None, None, None) is True
    assert log_lines(tmp_path, 'counted-fresh-refused') == []


def test_a_refusal_whose_log_cannot_be_written_decides_the_same(tmp_path, monkeypatch):
    from quarterdeck import servicectl

    def unwritable(*a, **k):
        raise OSError('generated')
    monkeypatch.setattr(servicectl, 'append_log', unwritable)
    monkeypatch.setattr(handoff_refresh, '_can_take_over', lambda seat, acting: True)
    monkeypatch.setattr(compaction, 'manual_ready_refusal', lambda *a: 'posting-turn')
    assert handoff_refresh._counted_takeover(counted_seat(tmp_path), None, {}, None, None, None) is False


class Clock:
    """An injected monotonic clock for post: time moves only when a test or the generated lock moves it."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def __getattr__(self, name):  # everything else of time, as post has it
        return getattr(time, name)


class GeneratedLock:
    """ship_locks.held for a generated contended lock: it takes ``waits`` seconds of the injected clock to be
    admitted, or, when ``busy``, spends its whole bound and refuses as the real lock does. No real time passes."""

    def __init__(self, clock, *, waits=0.0, busy=False):
        self.clock, self.waits, self.busy = clock, waits, busy
        self.bounds, self.entered, self.released = [], 0, 0

    @contextmanager
    def held(self, lock, what, *, wait=ship_locks.WAIT, shared=False, create=True):
        self.bounds.append(wait)
        if self.busy:
            self.clock.now += wait
            raise ship_locks.Busy(f'{what}: generated contention')
        self.clock.now += self.waits
        self.entered += 1
        try:
            yield 7
        finally:
            self.released += 1


def generated(monkeypatch, **kwargs):
    clock = Clock()
    monkeypatch.setattr(post, 'time', clock)
    lock = GeneratedLock(clock, **kwargs)
    monkeypatch.setattr(ship_locks, 'held', lock.held)
    return clock, lock


def test_a_contended_admission_logs_its_actual_wait_against_the_whole_budget(tmp_path, monkeypatch):
    _, lock = generated(monkeypatch, waits=0.4)
    with post.shared_limit(5.0), post.limit_label('queued'):
        with post.admission(tmp_path, 'worker-1'):
            assert (lock.entered, lock.released) == (1, 0)
    assert (lock.bounds, lock.released) == ([5.0], 1)
    assert log_lines(tmp_path, 'counted-fresh-admission') == [
        {'event': 'counted-fresh-admission', 'path': 'queued', 'outcome': 'admitted',
         'waited_s': 0.4, 'bound_s': 5.0, 'budget_s': 5.0}]


def test_the_budget_logged_is_what_the_act_had_left_when_the_wait_began(tmp_path, monkeypatch):
    clock, lock = generated(monkeypatch, waits=0.5)
    with post.shared_limit(5.0), post.limit_label('direct'):
        clock.now += 3.25  # the act's checks spent part of its budget first
        with post.admission(tmp_path, 'worker-1'):
            pass
    assert lock.bounds == [1.75], 'the budget bounds the wait, as before'
    assert log_lines(tmp_path, 'counted-fresh-admission') == [
        {'event': 'counted-fresh-admission', 'path': 'direct', 'outcome': 'admitted',
         'waited_s': 0.5, 'bound_s': 1.75, 'budget_s': 1.75}]


def test_an_admission_busy_for_its_whole_budget_logs_the_wait_and_stays_busy(tmp_path, monkeypatch):
    clock, lock = generated(monkeypatch, busy=True)
    start = clock.now
    with post.shared_limit(0.3), post.limit_label('direct'):
        deadline = clock.now + 0.3  # the deadline shared_limit set, computed as it computes it
        with pytest.raises(ship_locks.Busy):
            with post.admission(tmp_path, 'worker-1'):
                pytest.fail('a busy post admits nothing')
    # The lock waited exactly what remained of the budget, unrounded: the decision is never rounded.
    assert (lock.bounds, lock.entered) == ([deadline - start], 0)
    assert clock.now - start == deadline - start, 'the generated lock spent its whole bound'
    # Only the log rounds, to milliseconds, so each field reads exactly 0.3.
    assert log_lines(tmp_path, 'counted-fresh-admission') == [
        {'event': 'counted-fresh-admission', 'path': 'direct', 'outcome': 'busy',
         'waited_s': 0.3, 'bound_s': 0.3, 'budget_s': 0.3}]


def test_an_admission_whose_log_cannot_be_written_is_admitted_and_released_as_ever(tmp_path, monkeypatch):
    from quarterdeck import servicectl

    def unwritable(*a, **k):
        raise OSError('generated')
    _, lock = generated(monkeypatch, waits=0.1)
    monkeypatch.setattr(servicectl, 'append_log', unwritable)
    admitted = []
    with post.shared_limit(5.0), post.limit_label('queued'):
        with post.admission(tmp_path, 'worker-1'):
            admitted.append(True)
    assert admitted == [True] and (lock.entered, lock.released) == (1, 1)


def test_an_unexpected_log_error_still_releases_the_admission(tmp_path, monkeypatch):
    from quarterdeck import servicectl

    def broken(*a, **k):
        raise RuntimeError('generated')
    _, lock = generated(monkeypatch, waits=0.1)
    monkeypatch.setattr(servicectl, 'append_log', broken)
    with post.shared_limit(5.0), post.limit_label('queued'):
        with pytest.raises(RuntimeError):
            with post.admission(tmp_path, 'worker-1'):
                pytest.fail('not reached: the error comes before the act is admitted')
    assert (lock.entered, lock.released) == (1, 1), 'the admission never stays held'


def test_once_the_act_owns_its_post_the_budget_is_logged_as_lifted(tmp_path):
    with post.shared_limit(5.0), post.limit_label('direct'):
        with post.own_admission(tmp_path, 'worker-1'):
            with post.admission(tmp_path, 'worker-1'):  # the owner's: admitted at once, no wait, no line
                pass
            with post.admission(tmp_path, 'desk'):
                pass
    first, second = log_lines(tmp_path, 'counted-fresh-admission')
    assert set(first) == set(second) == {'event', 'path', 'outcome', 'waited_s', 'bound_s', 'budget_s'}
    assert (first['outcome'], second['outcome']) == ('admitted', 'admitted')
    assert isinstance(first['budget_s'], float) and second['budget_s'] is None


def test_no_admission_line_without_a_named_act(tmp_path, monkeypatch):
    generated(monkeypatch, waits=0.2)
    with post.admission(tmp_path, 'worker-1'):
        pass
    with post.shared_limit(5.0):
        with post.admission(tmp_path, 'worker-1'):
            pass
    with post.shared_limit(5.0), post.limit_label('queued'):
        with post.shared_limit(5.0):  # a nested limit is its own act, unnamed
            with post.admission(tmp_path, 'worker-1'):
                pass
    assert log_lines(tmp_path, 'counted-fresh-admission') == []
    assert post.limit_name() is None


@pytest.mark.parametrize('explicit_start, path', [(None, 'queued'), (object(), 'direct')])
def test_the_counted_act_names_its_path_for_its_own_duration(monkeypatch, explicit_start, path):
    seen = []
    monkeypatch.setattr(handoff_refresh, '_claimed_act',
                        lambda *a, **k: seen.append((post.limit_name(), k['explicit_start'])) or 'proof')
    with post.shared_limit(handoff_refresh.POST_LIMIT):
        assert handoff_refresh._claimed(None, None, None, None, 'worker-1', 'ord-1', 'asked',
                                        explicit_start=explicit_start) == 'proof'
        assert post.limit_name() is None
    assert seen == [(path, explicit_start)]
