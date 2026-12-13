"""Generated interactive work, with one clock for the scheduler, the screen and the record."""
from datetime import datetime
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import acts, door, harness, lifecycle, post, request_queue, service, servicectl
from quarterdeck.harness.base import Screen


class Clock:
    now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now = round(self.now + seconds, 6)


@pytest.fixture
def owner(tmp_path, monkeypatch):
    clock = Clock()
    for module in (acts, door, service):
        monkeypatch.setattr(module, 'time', clock)
    monkeypatch.setattr(door, '_clock', clock.monotonic)
    monkeypatch.setattr(door, '_sleep', clock.sleep)
    monkeypatch.setattr(post, 'render_inbox', lambda *args, **kwargs: None)
    found = object.__new__(service.Service)
    found.runtime = tmp_path / 'runtime'
    found.log_path = found.runtime / 'log' / 'service.jsonl'
    found.clock = clock
    found.quick_request_scan = found.quick_request_retry = None
    found._accounting_tick = found.delivery_ready = True
    found.filed_recipients = {}
    found.store = None
    found._viewed_seats = lambda: []
    found.drain_drops = found.status_due = lambda: None
    found.events = []
    roles = {'operator': 'systems', 'desk': 'desk', 'target': 'worker', 'other': 'worker'}
    found.ship = SimpleNamespace(name='sample', runtime=found.runtime,
                                 seats={n: SimpleNamespace(role=r) for n, r in roles.items()})
    pane = SimpleNamespace(id='%1', pid=17, width=100, height=30, in_mode=False)
    launch = SimpleNamespace(pane=pane.id, pid=pane.pid, at='start')
    found.frame = lambda: Screen('[1] Skip', None) if clock.now < 0.5 else Screen('Ready', '')
    found.tmux = SimpleNamespace(pane=lambda _: pane)
    seats = {name: SimpleNamespace(name=name, ship=found.ship, spec=found.ship.seats[name],
                                   session=SimpleNamespace(human=False),
                                   harness=harness.get('fake'), tmux=found.tmux, record=lambda: None,
                                   pane=lambda: pane, launched=lambda: launch, read_pane=lambda: (pane, found.frame()),
                                   trusted=found.runtime / 'trusted' / name) for name in roles}
    found.seat = seats.__getitem__
    monkeypatch.setattr(door.Door, 'read_frame', lambda self, pane, frame: frame)

    def send(_, text):
        found.events.append((text, clock.now, acts.last(seats['target'])['outcome']))

    found.tmux.keys = found.tmux.paste = send
    return found


def enqueue(owner, kind='press', caller='operator', **fields):
    return request_queue.enqueue(owner.runtime, kind, dict(seat='target', caller=caller, **fields))


def test_short_prompt_and_stale_prompt(owner):
    path = enqueue(owner, choice='Skip')
    owner.drain_requests()
    assert owner.events == [('1', 0.1, 'pressing')]
    assert 'choice is gone' in path.with_suffix('.done').read_text()
    assert acts.last(owner.seat('target'))['outcome'] == 'pressed'
    later = enqueue(owner, choice='Skip')
    owner.drain_requests()  # resume the previous scan
    owner.drain_requests()
    assert 'nothing is pressed' in later.with_suffix('.done').read_text()
    assert len(owner.events) == 1


@pytest.mark.parametrize('kind,caller', [('type', 'operator'), ('press', 'operator'), ('press', 'desk')])
def test_earlier_full_step_request_runs_first(owner, kind, caller):
    older = enqueue(owner, 'stop')
    newer = enqueue(owner, kind, caller)
    for order, path in enumerate((older, newer), 1):
        os.utime(path, (order, order))
    calls = []
    owner.answer = lambda data: calls.append(data['kind']) or 'ok'
    owner.drain_requests()
    assert calls == [] and newer.exists()
    owner._requests([older])
    owner.drain_requests()
    assert calls == ['stop', kind]


def test_desk_press_and_systems_type_get_separate_turns(owner):
    first = enqueue(owner, 'press', 'desk')
    second = enqueue(owner, 'type')
    for order, path in enumerate((first, second), 1):
        os.utime(path, (order, order))
    owner.answer = lambda data: 'ok'
    owner.drain_requests()
    assert not first.exists() and second.exists()
    owner.drain_requests()
    assert not second.exists()


def test_one_act_leaves_the_rest_of_the_slice_for_ordered_quick_work(owner):
    first = enqueue(owner, 'press', 'desk')
    second = enqueue(owner, 'type')
    same = enqueue(owner, 'submit')
    submit = request_queue.enqueue(owner.runtime, 'submit', dict(seat='other'), name='z-submit')
    resend = request_queue.enqueue(owner.runtime, 'resend', dict(message='example'), name='m-resend')
    refresh = request_queue.enqueue(owner.runtime, 'refresh', dict(seat='other'), name='a-refresh')
    for order, path in enumerate((first, second, same, submit, resend, refresh), 1):
        os.utime(path, (order, order))
    calls = []
    owner.answer = lambda data: calls.append(owner.request_path) or 'ok'
    owner.drain_requests()
    assert calls == [first, submit, resend, refresh]
    assert second.exists() and not request_queue.claimed(second) and same.exists()
    owner.drain_requests()
    assert calls == [first, submit, resend, refresh, second, same]


@pytest.mark.parametrize('limit', ['operations', 'time', 'busy'])
def test_skipped_acts_precede_the_unfinished_scan_and_share_its_budget(owner, monkeypatch, limit):
    first = enqueue(owner)
    second = enqueue(owner, 'type')
    third = enqueue(owner)
    resend = request_queue.enqueue(owner.runtime, 'resend', dict(message='example'))
    later = request_queue.enqueue(owner.runtime, 'submit', dict(seat='other'))
    for order, path in enumerate((first, second, third, resend, later), 1):
        os.utime(path, (order, order))
    # Resume at the sorted paths. A new scan would spend the next slice inspecting files.
    scan = owner.quick_request_scan = iter((first, second, third, resend, later))
    calls = []

    def answer(data):
        calls.append(owner.request_path)
        if limit == 'time' and owner.request_path == resend:
            owner.clock.sleep(service.QUICK_REQUEST_SECONDS)
        return 'ok'

    owner.answer = answer
    if limit == 'operations':
        monkeypatch.setattr(service, 'QUICK_REQUEST_OPERATIONS', 4)
    if limit == 'busy':
        dispatch = owner._requests

        def busy(paths, **kwargs):
            return paths != (later,) and dispatch(paths, **kwargs)

        monkeypatch.setattr(owner, '_requests', busy)
    owner.drain_requests()
    assert calls == [first, resend] and owner.quick_request_scan is scan
    if limit == 'busy':
        assert owner.quick_request_retry == later
        monkeypatch.setattr(owner, '_requests', dispatch)
    monkeypatch.setattr(service, 'QUICK_REQUEST_OPERATIONS', 1)
    owner.drain_requests()
    assert calls == [first, resend, second] and later.exists()
    monkeypatch.setattr(service, 'QUICK_REQUEST_OPERATIONS', 2)
    owner.drain_requests()
    assert calls == [first, resend, second, third, later]


def test_skipped_act_rechecks_earlier_work_before_claiming(owner):
    first = enqueue(owner)
    stop = enqueue(owner, 'stop')
    second = enqueue(owner, 'type')
    for order, path in enumerate((first, stop, second), 1):
        os.utime(path, (order, order))
    calls = []
    owner.answer = lambda data: calls.append(data['kind']) or 'ok'
    owner.drain_requests()
    owner.drain_requests()
    assert calls == ['press'] and second.exists() and not request_queue.claimed(second)
    owner.requests()
    assert calls == ['press', 'stop', 'type']


def test_during_press_status_precedes_slow_delivery_and_only_other_seat_runs(owner):
    path = enqueue(owner, choice='Skip')
    owner.filed_recipients['target'] = None
    checks = []

    def status():
        if owner.clock.now >= 0.15:
            checks.append(('alert', owner.clock.now))

    def file():
        if 'other' not in owner.filed_recipients:
            owner.filed_recipients['other'] = None

    def deliver(*, only):
        checks.append((only.name, owner.clock.now))
        # Observe the durable claim and try each lock independently, without waiting.
        with request_queue.coordination(owner.runtime, wait=False) as acquired:
            checks.append((acquired, request_queue.claimed(path), owner.request_path))
        with post.admission(owner.runtime, 'target', wait=0):
            checks.append('post free')
        with lifecycle.claim(owner.runtime, 'target', wait=0):
            checks.append('lifecycle free')
        owner.clock.sleep(1)

    owner.status_due, owner.drain_drops, owner.deliveries = status, file, deliver
    other_request = request_queue.enqueue(owner.runtime, 'submit', dict(seat='other'))
    os.utime(path, (1, 1))
    owner.drain_requests()
    assert checks == [('alert', 0.2), ('other', 0.2), (True, True, path), 'post free', 'lifecycle free']
    assert other_request.exists() and owner.request_path == path
    assert list(owner.filed_recipients) == ['target']
    assert 'pressed' in path.with_suffix('.done').read_text()


def test_recovery_barrier_and_failed_checkpoint_keep_hints_and_confirmation(owner):
    owner.delivery_ready = False
    owner.filed_recipients.update(target=None, other=None)
    calls = []

    def deliver(*, only):
        calls.append((only.name, owner.clock.now))
        if len(calls) == 1:
            raise OSError('try on next turn')

    def status():
        if owner.clock.now >= 0.3:
            owner.delivery_ready = True
        raise OSError('status unavailable')

    owner.deliveries, owner.status_due = deliver, status
    path = enqueue(owner, choice='Skip')
    owner.drain_requests()
    assert calls == [('other', 0.3), ('other', 0.4)]
    assert list(owner.filed_recipients) == ['target']
    assert owner.events == [('1', 0.1, 'pressing')]
    assert 'choice is gone' in path.with_suffix('.done').read_text()
    assert 'act-checkpoint' in owner.log_path.read_text()


def test_checkpoint_exception_cannot_end_or_restart_an_act(owner):
    owner.frame = lambda: Screen('[1] Skip', None)

    def broken(seat):
        raise RuntimeError('unrelated work failed')

    owner.act_checkpoint = broken
    path = enqueue(owner, choice='Skip')
    owner.drain_requests()
    assert owner.clock.now == door.SETTLE_SECONDS + door.ANSWER_SECONDS
    assert owner.events == [('1', 0.1, 'pressing')]
    assert 'choice still shows' in path.with_suffix('.done').read_text()
    assert acts.last(owner.seat('target'))['outcome'] == 'pressed'


def test_type_yields_during_box_draw_and_record_wait_without_restarting_deadlines(owner):
    line = 'generated example'
    # The first read of the completed box succeeds. The subsequent activity check sees one redraw.
    drawn = iter((Screen('Ready', line, working=False), Screen('Redrawing', None)))

    def frame():
        if owner.clock.now < 0.3:
            return Screen('Ready', '', working=False)
        return next(drawn, Screen('Ready', line, working=False))

    owner.frame = frame
    checks = []

    def status():
        checks.append(owner.clock.now)
        if owner.clock.now >= 0.6:
            owner.clock.sleep(0.3)  # time spent here counts against the original record deadline

    owner.status_due = status
    path = enqueue(owner, 'type', line=line)
    owner.drain_requests()
    assert owner.events == [(line, 0.1, 'typing'), ('Enter', 0.4, 'typing')]
    assert checks[:4] == [0.2, 0.3, 0.4, 0.6]
    assert owner.clock.now == 0.4 + acts.CONFIRM_SECONDS
    assert 'submitted once' in path.with_suffix('.done').read_text()
    assert line not in owner.log_path.read_text()


@pytest.mark.parametrize('timeout', [True, False])
def test_client_and_service_times_across_retry_and_late_answer(owner, monkeypatch, timeout):
    monkeypatch.setattr(servicectl, 'alive', lambda _: True)
    monkeypatch.setattr(servicectl, 'stale', lambda _: None)
    monkeypatch.setattr(servicectl, '_printed', [])
    monkeypatch.setattr(servicectl, 'ANSWER_SECONDS', 0.3)
    calls = []

    def answer(data):
        calls.append(data['line'])
        if len(calls) == 1:
            raise service.TransitionBusy()
        return data['line']

    def wait(seconds):
        owner.clock.sleep(seconds)
        if not timeout or not calls:
            owner.drain_requests()

    monkeypatch.setattr(servicectl, 'time', SimpleNamespace(monotonic=owner.clock.monotonic, sleep=wait))
    owner.answer = answer
    text = 'generated response'
    reply = servicectl.request(owner.runtime, 'type', seat='target', caller='operator', line=text)
    if timeout:
        assert 'stopped waiting' in reply
        owner.requests()
    else:
        assert reply == text
    assert calls == [text, text]
    rows = [json.loads(line) for line in owner.log_path.read_text().splitlines()]
    stages = ['timeout', 'answered'] if timeout else ['answered', 'observed']
    assert [row['phase'] for row in rows] == ['published', 'dispatched', *stages]
    assert all(set(row) == {'at', 'event', 'request', 'kind', 'phase'} and row['kind'] == 'type'
               and row['event'] == 'request-timing' and datetime.fromisoformat(row['at']).tzinfo for row in rows)
    assert len({row['request'] for row in rows}) == 1
    assert text not in str(rows) and 'target' not in str(rows)


def test_publication_time_precedes_dispatch_even_when_reader_runs_inside_publish(owner, monkeypatch):
    class Wall(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(1000 + owner.clock.now, tz)

    replace = request_queue.durable.replace_file

    def publish(path, text, **kwargs):
        replace(path, text, **kwargs)
        if path.suffix == '.json' and path.parent.name == 'requests':
            owner.clock.sleep(1)
            owner.drain_requests()
            owner.clock.sleep(1)

    owner.answer = lambda data: 'done'
    monkeypatch.setattr(request_queue, 'datetime', Wall)
    monkeypatch.setattr(request_queue.durable, 'replace_file', publish)
    path = enqueue(owner, choice='Skip')
    assert path.with_suffix('.done').read_text().strip() == 'done'
    rows = [json.loads(line) for line in owner.log_path.read_text().splitlines()]
    times = {row['phase']: datetime.fromisoformat(row['at']).timestamp() for row in rows}
    assert times == {'published': 1000, 'dispatched': 1001, 'answered': 1001}
