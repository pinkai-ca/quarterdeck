"""Generated interactive work, with one clock for the scheduler, the screen and the record."""
from datetime import datetime
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import acts, cli, door, harness, lifecycle, post, press_outcome, request_queue, service, servicectl
from quarterdeck.ship import ShipError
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
    launch = SimpleNamespace(pane=pane.id, pid=pane.pid, at='start', start='123', harness='fake')
    found.frame = lambda: Screen('[1] Skip', None) if clock.now < 0.5 else Screen('Ready', '')
    found.tmux = SimpleNamespace(pane=lambda _: pane)
    seats = {name: SimpleNamespace(name=name, ship=found.ship, spec=found.ship.seats[name],
                                   session=SimpleNamespace(human=False),
                                   harness=harness.get('fake'), tmux=found.tmux, record=lambda: None, lookup_record=lambda: None,
                                   pane=lambda: pane, launched=lambda: launch, read_pane=lambda: (pane, found.frame()),
                                   trusted=found.runtime / 'trusted' / name) for name in roles}
    found.seat = seats.__getitem__
    monkeypatch.setattr(door.Door, 'read_frame', lambda self, pane, frame: frame)

    def send(_, text):
        found.events.append((text, clock.now, acts.last(seats['target'])['outcome']))

    found.tmux.keys = found.tmux.paste = send
    return found


def enqueue(owner, kind='press', caller='operator', **fields):
    if kind == 'press' and 'target_launch' not in fields:
        fields['target_launch'] = press_outcome.binding(owner.seat('target'))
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


def _request_id(path):
    return hashlib.sha256(os.fsencode(path.name)).hexdigest()[:32]


def _timing_rows(owner, path, kind, mixed_log):
    expected = _request_id(path)
    if mixed_log:
        # Backdate only the extra hold. The request itself still uses the real admission clock.
        acquired = post.time.monotonic() - post.SLOW_HOLD_SECONDS - 1
        post._log_long_hold(owner.runtime, 'other', 'other', acquired)
        other = path.with_name('other.json')
        request_queue.act_timing(other, kind, 'published')
        servicectl.append_log(owner.runtime, 'other-event', request=expected)

    rows = [json.loads(line) for line in owner.log_path.read_text().splitlines()]
    if mixed_log:
        assert any(row['event'] == 'post-admission-held' and row['seat'] == 'other'
                   and row['held_s'] > post.SLOW_HOLD_SECONDS for row in rows)
        assert any(row['event'] == 'request-timing' and row['request'] == _request_id(other) for row in rows)
        assert any(row['event'] == 'other-event' and row['request'] == expected for row in rows)
    return [row for row in rows if row.get('event') == 'request-timing' and row.get('request') == expected]


@pytest.mark.parametrize('mixed_log', [False, True])
@pytest.mark.parametrize('timeout', [True, False])
def test_client_and_service_times_across_retry_and_late_answer(owner, monkeypatch, timeout, mixed_log):
    monkeypatch.setattr(servicectl, 'alive', lambda _: True)
    monkeypatch.setattr(servicectl, 'stale', lambda _: None)
    monkeypatch.setattr(servicectl, '_printed', [])
    monkeypatch.setattr(servicectl, 'ANSWER_SECONDS', 0.3)
    calls = []

    def answer(data):
        calls.append((owner.request_path, data['line']))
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
    assert calls == [(owner.request_path, text)] * 2
    rows = _timing_rows(owner, owner.request_path, 'type', mixed_log)
    stages = ['timeout', 'answered'] if timeout else ['answered', 'observed']
    assert [row['phase'] for row in rows] == ['published', 'dispatched', *stages]
    assert all(set(row) == {'at', 'event', 'request', 'kind', 'phase'} and row['kind'] == 'type'
               and row['event'] == 'request-timing' and datetime.fromisoformat(row['at']).tzinfo for row in rows)
    assert len({row['request'] for row in rows}) == 1
    assert text not in str(rows) and 'target' not in str(rows)


@pytest.mark.parametrize('mixed_log', [False, True])
def test_publication_time_precedes_dispatch_even_when_reader_runs_inside_publish(owner, monkeypatch, mixed_log):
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
    rows = _timing_rows(owner, path, 'press', mixed_log)
    assert len(rows) == 3  # A repeated phase must not disappear in the dictionary.
    times = {row['phase']: datetime.fromisoformat(row['at']).timestamp() for row in rows}
    assert times == {'published': 1000, 'dispatched': 1001, 'answered': 1001}


@pytest.mark.parametrize('decision', ['missing', 'option', 'sent'])
def test_press_after_client_timeout_by_id_and_latest(owner, monkeypatch, decision):
    from quarterdeck import tended_access

    monkeypatch.setattr(cli, 'load_ship', lambda _: owner.ship)
    monkeypatch.setattr(cli, 'seat_of', lambda ship, name: owner.seat(name))
    monkeypatch.setattr(tended_access, 'caller', lambda: 'operator')
    owner.ship.seat = owner.seat
    monkeypatch.setattr(servicectl, 'alive', lambda _: True)
    monkeypatch.setattr(servicectl, 'stale', lambda _: None)
    monkeypatch.setattr(servicectl, 'time', owner.clock)
    choice = 'Generated label' if decision != 'sent' else 'Skip'
    reply = cli.cmd_press(SimpleNamespace(seat='target', choice=choice))
    path, = (owner.runtime / 'requests').glob('*.json')
    assert owner.clock.now >= 8 and 'stopped waiting' in reply and choice not in reply
    assert f'qd watch --press {path.stem}' in reply
    assert request_queue.load(path)['target_launch'] == press_outcome.binding(owner.seat('target'))
    assert press_outcome.lookup(owner.runtime, None, path.stem)['outcome'] == 'unknown'
    if decision == 'option':
        reason = "the choice 'Generated label' is not one a systems seat presses: a decline or a move past a notice"
        monkeypatch.setattr(acts, 'guard', lambda *a, **kw: reason)
        monkeypatch.setattr(acts, 'tell', lambda *a: ('already told', 'captain'))
    if decision != 'missing':
        owner.frame = lambda: Screen('[1] ' + choice, None) if not owner.events else Screen('Ready', '')
    owner.requests()
    done = path.with_suffix('.done')
    assert done.exists() and not path.exists()
    parser = cli.build_parser()
    reading = cli.cmd_watch(parser.parse_args(['watch', '--press', path.stem]))
    result = reading.data
    assert result == cli.cmd_watch(parser.parse_args(['watch', 'target', '--press', 'latest'])).data
    assert result['outcome'] == ('acted' if decision == 'sent' else 'refused')
    assert result['reason'] == press_outcome.REASONS[decision]
    assert choice not in reading.render(result) + str(result)
    assert choice not in (owner.runtime / 'press-outcomes' / path.stem).read_text()
    assert done.exists() and len(owner.events) == int(decision == 'sent')
    if decision == 'sent':
        assert acts.last(owner.seat('target'))['request'] == path.stem
    else:
        assert acts.last(owner.seat('target')) is None
    # A printed answer retires normally, then a later press replaces only the latest pointer.
    monkeypatch.setattr(servicectl, '_printed', [])
    proof = servicectl._answered(done, path, path.stem, final=True)
    servicectl.answers_printed(proof)
    assert not done.exists()
    later = enqueue(owner, choice='Absent')
    owner.requests()
    assert press_outcome.lookup(owner.runtime, 'target')['request'] == later.stem
    assert press_outcome.lookup(owner.runtime, None, path.stem) == result
    assert press_outcome.lookup(owner.runtime, 'other', path.stem)['outcome'] == 'unknown'
    assert len(owner.events) == int(decision == 'sent')


@pytest.mark.parametrize('change', ['at', 'pane', 'pid', 'start', 'harness', 'record', 'unbound', 'after-intent'])
def test_press_stays_with_the_launch_at_filing(owner, monkeypatch, change):
    seat = owner.seat('target')
    seat.lookup_record = lambda: owner.runtime / 'first'
    path = enqueue(owner, choice='Skip', **({'target_launch': None} if change == 'unbound' else {}))
    if change == 'record':
        seat.lookup_record = lambda: owner.runtime / 'replacement'
    elif change == 'after-intent':
        write = acts.write

        def changed(seat, entry):
            write(seat, entry)
            seat.launched().start = '456'

        monkeypatch.setattr(acts, 'write', changed)
    elif change != 'unbound':
        setattr(seat.launched(), change, 18 if change == 'pid' else 'different')
    owner.requests()
    result = press_outcome.lookup(owner.runtime, 'target', path.stem)
    assert result['outcome'] == 'refused' and result['reason'] == press_outcome.REASONS['launch']
    assert not owner.events


def test_press_without_an_initial_record_can_act_after_join(owner):
    seat = owner.seat('target')
    path = enqueue(owner, choice='Skip')
    seat.lookup_record = lambda: owner.runtime / 'joined'
    owner.requests()
    assert press_outcome.lookup(owner.runtime, None, path.stem)['outcome'] == 'acted'
    assert len(owner.events) == 1


@pytest.mark.parametrize('failure', ['transport', 'interrupted', 'observation'])
def test_no_second_press_when_the_effect_is_uncertain(owner, monkeypatch, failure):
    path = enqueue(owner, choice='Skip')
    calls = []

    def send(*args):
        calls.append(args)
        assert press_outcome.lookup(owner.runtime, 'target')['reason'] == press_outcome.REASONS['attempt']
        if failure == 'transport':
            raise acts.TmuxError('generated transport detail')
        if failure == 'interrupted':
            raise service.TransitionBusy()
        owner.frame = lambda: (_ for _ in ()).throw(service.TransitionBusy())

    monkeypatch.setattr(owner.tmux, 'keys', send)
    owner.requests()
    owner.requests()
    result = press_outcome.lookup(owner.runtime, 'target', path.stem)
    assert result['outcome'] == ('acted' if failure == 'observation' else 'unknown')
    assert result['reason'] == press_outcome.REASONS[dict(transport='transport', interrupted='attempt',
                                                        observation='sent')[failure]]
    assert 'generated transport detail' not in str(result)
    assert len(calls) == 1 and not path.exists()


def test_restart_with_only_press_intent_keeps_uncertainty(owner, monkeypatch):
    path = enqueue(owner, choice='Skip')
    data = request_queue.load(path)
    request_queue.claim(path, path.read_text(), {})
    assert press_outcome.Receipt(path, 'target').begin()
    monkeypatch.setattr(request_queue, 'stale_claim', lambda *a, **kw: True)
    assert owner.settle_stale_claims()
    owner.requests()
    result = press_outcome.lookup(owner.runtime, None, path.stem)
    assert result['outcome'] == 'unknown' and result['reason'] == press_outcome.REASONS['attempt']
    assert not path.exists() and not owner.events
    assert path.with_suffix('.done').read_text().strip() == request_queue.RESTART_SETTLEMENT
    owner.request_path = path
    assert 'no repeat' in owner.answer(data)
    assert not owner.events


def test_retained_answers_are_read_only_and_never_quoted(tmp_path):
    request = 'a' * 32
    done = tmp_path / 'requests' / f'{request}.done'
    done.parent.mkdir()
    for code, answer in (
        ('missing', "refused: no visible choice on target's screen is named 'Generated label'; nothing is pressed"),
        ('option', "refused: the choice 'Generated label' is not one a systems seat presses: a decline or a notice; "
                   "any other answer is the desk's; nothing is pressed; the captain was told already (example)"),
        ('sent', "target: pressed 'Generated label' by key 1 · the choice still shows · recorded in example"),
        ('unknown', "target: press 'Generated label': not pressed · generated failure"),
        ('unknown', 'Generated label'),
        ('restart', request_queue.RESTART_SETTLEMENT),
    ):
        done.write_text(answer + '\n')
        result = press_outcome.lookup(tmp_path, None, request)
        assert result['reason'] == press_outcome.REASONS[code]
        assert 'Generated label' not in str(result) and done.read_text() == answer + '\n'
        assert press_outcome.lookup(tmp_path, 'other', request)['outcome'] == 'unknown'
    done.write_text(answer)
    assert press_outcome.lookup(tmp_path, None, request)['outcome'] == 'unknown'
    with pytest.raises(ShipError):
        press_outcome.lookup(tmp_path, None, 'not an id')
    with pytest.raises(ShipError):
        press_outcome.lookup(tmp_path, None)


def test_press_refused_before_dispatch_has_a_receipt(owner, monkeypatch):
    from quarterdeck import tended_access

    monkeypatch.setattr(tended_access, 'service_refusal', lambda *a: 'refused: generated explanation')
    path = enqueue(owner, choice='Skip')
    owner.requests()
    result = press_outcome.lookup(owner.runtime, None, path.stem)
    assert result['outcome'] == 'refused' and result['reason'] == press_outcome.REASONS['authority']
    assert not owner.events and 'generated explanation' not in str(result)


def test_press_retained_success_when_recording_the_completion_fails(owner, monkeypatch):
    path = enqueue(owner, choice='Skip')
    replace = request_queue.durable.replace_file

    def unavailable(target, text, **kwargs):
        if target.name == path.stem and target.parent.name == 'press-outcomes' and json.loads(text)['code'] == 'sent':
            raise OSError('generated write failure')
        replace(target, text, **kwargs)

    monkeypatch.setattr(request_queue.durable, 'replace_file', unavailable)
    owner.requests()
    assert 'receipt incomplete' in path.with_suffix('.done').read_text()
    assert press_outcome.lookup(owner.runtime, 'target')['outcome'] == 'acted'
    assert len(owner.events) == 1


def test_no_press_without_receipt_and_no_guess_on_corrupt_evidence(owner, monkeypatch):
    path = enqueue(owner, choice='Skip')
    monkeypatch.setattr(press_outcome.Receipt, 'begin', lambda receipt: False)
    owner.requests()
    assert press_outcome.lookup(owner.runtime, 'target')['outcome'] == 'refused'
    saved = owner.runtime / 'press-outcomes' / path.stem
    saved.write_text('{"code":"sent"}\n')
    assert press_outcome.lookup(owner.runtime, 'target')['outcome'] == 'unknown'
    assert not owner.events
