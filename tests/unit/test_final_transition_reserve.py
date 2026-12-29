"""Generated observations of the one floor for a counted fresh start's final transition admission.

The lock itself is a stand-in that records the wait it is given; nothing is launched or ended."""

from contextlib import contextmanager
import inspect
import json

import pytest

from quarterdeck import handoff_refresh, post, servicectl, ship_locks


@pytest.fixture
def clock(monkeypatch, tmp_path):
    state = dict(now=1000.0, waits=[], busy=False, interrupt=False)
    monkeypatch.setattr(post.time, 'monotonic', lambda: state['now'])

    @contextmanager
    def held(lock, name, *, wait):
        state['waits'].append(round(wait, 3))
        if state['interrupt']:
            raise KeyboardInterrupt
        if state['busy']:
            raise ship_locks.Busy(name)
        yield 7

    monkeypatch.setattr(ship_locks, 'held', held)
    state['runtime'] = tmp_path
    return state


def spend(clock, seconds):
    clock['now'] += seconds


def own(clock, seat='desk', **kw):
    with post.own_admission(clock['runtime'], seat, **kw):
        pass


def plain(clock, seat='desk', **kw):
    with post.admission(clock['runtime'], seat, **kw):
        pass


@pytest.mark.parametrize('spent, expected', [(30, 5.0), (29.9, 5.0), (26, 5.0), (18, 12.0), (0, 30.0)])
def test_the_final_admission_gets_the_floor_even_after_the_checks_spent_the_limit(clock, spent, expected):
    with post.shared_limit(30):
        spend(clock, spent)
        with post.final_reserve(clock['runtime'], 'desk', 5.0):
            own(clock)
    assert clock['waits'] == [expected]


@pytest.mark.parametrize('case, expected', [
    ('plain then owner', [0.0, 5.0]),   # the notice's kind of admission takes no floor; the transition does
    ('another owner', [0.0]),           # another seat's owner admission: no floor
    ('after the boundary', [0.0]),      # disarmed once its scope ends
    ('a later act', [0.0]),             # a nested, later shared limit is not the armed one
])
def test_never_by_another_seat_a_plain_admission_or_a_later_act(clock, case, expected):
    with post.shared_limit(30):
        spend(clock, 30)
        if case == 'after the boundary':
            with post.final_reserve(clock['runtime'], 'desk', 5.0):
                pass
            own(clock)
        else:
            with post.final_reserve(clock['runtime'], 'desk', 5.0):
                if case == 'plain then owner':
                    plain(clock)
                    own(clock)
                elif case == 'another owner':
                    own(clock, 'worker')
                else:
                    with post.shared_limit(30):
                        spend(clock, 30)
                        own(clock)
    assert clock['waits'] == expected


def test_the_floor_is_used_once(clock):
    with post.shared_limit(30):
        spend(clock, 30)
        with post.final_reserve(clock['runtime'], 'desk', 5.0):
            token = post._OWNING.set((clock['runtime'], 'desk'))
            try:
                assert post._bounded('desk', None)[0] == 5.0
                assert post._bounded('desk', None)[0] == 0.0
            finally:
                post._OWNING.reset(token)


def test_the_floor_is_capped_by_the_base_wait(clock):
    with post.shared_limit(30):
        spend(clock, 30)
        with post.final_reserve(clock['runtime'], 'desk', 5.0):
            own(clock, wait=2.0)  # an explicit, shorter wait stands
    with post.service_pass():
        with post.shared_limit(30):
            spend(clock, 30)
            with post.final_reserve(clock['runtime'], 'desk', 5.0):
                own(clock)  # a service pass share (PASS_WAIT) stands
    assert clock['waits'] == [2.0, post.PASS_WAIT]


def test_no_floor_without_a_shared_limit_or_once_it_is_lifted(clock):
    with post.final_reserve(clock['runtime'], 'desk', 5.0):
        own(clock)  # no shared limit: the ordinary wait
    with post.shared_limit(30):
        with post.own_admission(clock['runtime'], 'worker'):  # the act owns a post: its limit is lifted
            spend(clock, 40)
            with post.final_reserve(clock['runtime'], 'desk', 5.0):
                own(clock)
    assert clock['waits'] == [ship_locks.WAIT, 30.0, ship_locks.WAIT]


def test_the_aggregate_admission_wait_before_the_stop_is_at_most_thirty_plus_five(clock):
    with post.shared_limit(30):
        for _ in range(4):  # every wait the act's checks and notice take, each to its full bound
            plain(clock, 'captain')
            spend(clock, clock['waits'][-1])
        with post.final_reserve(clock['runtime'], 'desk', 5.0):
            own(clock)
    assert sum(clock['waits']) <= 35.0 and clock['waits'][-1] == 5.0


@pytest.mark.parametrize('failure', ['busy', 'interrupt'])
def test_a_busy_or_interrupted_final_admission_leaves_nothing_armed(clock, failure):
    clock[failure] = True
    with post.shared_limit(30):
        spend(clock, 30)
        with post.final_reserve(clock['runtime'], 'desk', 5.0):
            with pytest.raises(ship_locks.Busy if failure == 'busy' else KeyboardInterrupt):
                own(clock)
            clock[failure] = False
            own(clock)  # one floor only, however the first try ended
    assert post._OWNING.get() is None and post._FINAL.get() is None
    assert clock['waits'] == [5.0, 0.0]


def test_the_refresh_asker_waits_for_the_floor_too_and_the_request_window_is_unchanged():
    assert handoff_refresh.WAIT_SECONDS == 180.0  # two measured passes of 60 to 70 s, with margin
    assert handoff_refresh.ASKER_SECONDS == 180.0 + 30.0 + 5.0


def test_the_floor_is_armed_only_around_the_two_starts():
    source = inspect.getsource(handoff_refresh._claimed_act)
    lines = source.splitlines()
    armed = [index for index, line in enumerate(lines)
             if line.strip().startswith('with post.final_reserve(')]  # the arming statements, never a comment
    assert len(armed) == 2
    following = [lines[index + 1].strip() for index in armed]
    assert following[0].startswith('proof = explicit_start()') and following[1] == 'proof = seat._fresh()'
    notice = next(index for index, line in enumerate(lines) if "store.new('report', post.SHIP, desk" in line)
    assert notice < armed[0]  # never the notice


@pytest.mark.parametrize('answer, outcome', [('refused: x', 'refused'), ('failed: x', 'failed'),
                                             ('unknown: x', 'unknown'), ('desk started fresh', 'started')])
def test_one_step_line_with_fixed_labels_and_unreached_stages(monkeypatch, tmp_path, answer, outcome):
    lines = []
    monkeypatch.setattr(servicectl, 'append_log', lambda runtime, event, **fields: lines.append((event, fields)))

    def act(*args, **kwargs):
        handoff_refresh._begin('first_check')
        handoff_refresh._end('first_check')
        return answer

    monkeypatch.setattr(handoff_refresh, '_claimed_act', act)
    service = type('S', (), {'runtime': tmp_path})()
    assert handoff_refresh._claimed(service, None, None, None, 'desk', 'o', 'asked') == answer
    event, fields = lines[0]
    assert event == 'counted-fresh-steps' and fields['path'] == 'queued' and fields['outcome'] == outcome
    assert isinstance(fields['first_check_s'], float)
    assert fields['notice_s'] == fields['recheck_s'] == fields['start_s'] == 'unreached'
    assert 'desk' not in json.dumps(fields)


def test_a_busy_transition_is_logged_as_busy_and_a_failed_log_changes_nothing(monkeypatch, tmp_path):
    from quarterdeck.seat import TransitionBusy
    lines = []
    monkeypatch.setattr(servicectl, 'append_log', lambda runtime, event, **fields: lines.append(fields['outcome']))
    monkeypatch.setattr(handoff_refresh, '_claimed_act', lambda *a, **k: (_ for _ in ()).throw(TransitionBusy('b')))
    service = type('S', (), {'runtime': tmp_path})()
    with pytest.raises(TransitionBusy):
        handoff_refresh._claimed(service, None, None, None, 'desk', 'o', 'asked', explicit_start=lambda: '')
    assert lines == ['busy']
    monkeypatch.setattr(servicectl, 'append_log', lambda *a, **k: (_ for _ in ()).throw(OSError('disk')))
    monkeypatch.setattr(handoff_refresh, '_claimed_act', lambda *a, **k: 'refused: x')
    assert handoff_refresh._claimed(service, None, None, None, 'desk', 'o', 'asked') == 'refused: x'


def test_each_check_reads_the_use_records_once(monkeypatch):
    source = inspect.getsource(handoff_refresh.check)
    assert source.count('records(service.runtime)') == 1 and 'uses=inventory' in source
    assert "(records(runtime) if uses is None else uses)" in inspect.getsource(handoff_refresh._explicit_handoff)



@pytest.fixture
def act_path(monkeypatch, tmp_path):
    """The real _claimed_act, its checks and records stood in, on a clock that moves one second a reading."""
    from contextlib import nullcontext
    from types import SimpleNamespace
    from quarterdeck import compaction, relaunch_intent
    from quarterdeck.seat import TransitionBusy
    lines, filed, ticks = [], [], iter(range(1000))
    monkeypatch.setattr(servicectl, 'append_log', lambda runtime, event, **fields: lines.append((event, fields)))
    monkeypatch.setattr(handoff_refresh, 'time', SimpleNamespace(monotonic=lambda: float(next(ticks))))
    monkeypatch.setattr(handoff_refresh, 'check', lambda *a, **k: (SimpleNamespace(id='h1'), None))
    monkeypatch.setattr(handoff_refresh, '_save', lambda runtime, use: None)
    monkeypatch.setattr(handoff_refresh, '_disarm_unless_held', lambda seat: None)
    monkeypatch.setattr(relaunch_intent, 'section', lambda *a, **k: nullcontext())
    monkeypatch.setattr(compaction, 'key_for', lambda launched: dict(at='x'))
    state = SimpleNamespace(notice_fails=False)

    def new(kind, sender, to, body):
        if state.notice_fails and not filed:
            filed.append('failed')
            raise OSError('store')
        filed.append(kind)

    def busy():
        raise TransitionBusy('worker: its post was busy')

    seat = SimpleNamespace(name='worker', launched=lambda: SimpleNamespace(at='x', pid=1, start='1'),
                           ship=SimpleNamespace(runtime=tmp_path), _fresh=busy, bound_handoff=None,
                           staged_notices=(), is_up=True, _end_proof={'ended': False})
    service = SimpleNamespace(runtime=tmp_path)
    store = SimpleNamespace(new=new)
    return SimpleNamespace(lines=lines, seat=seat, service=service, store=store, state=state, busy=busy,
                           TransitionBusy=TransitionBusy)


def steps_line(lines):
    found = [fields for event, fields in lines if event == 'counted-fresh-steps']
    assert len(found) == 1
    return found[0]


def test_a_busy_direct_transition_times_its_start(act_path):
    with pytest.raises(act_path.TransitionBusy):
        handoff_refresh._claimed(act_path.service, act_path.seat, act_path.store, 'desk', 'worker', 'ord', 'asked',
                                 explicit_start=act_path.busy)
    fields = steps_line(act_path.lines)
    assert fields['path'] == 'direct' and fields['outcome'] == 'busy'
    assert all(isinstance(fields[f'{stage}_s'], float) for stage in ('first_check', 'notice', 'recheck', 'start'))


def test_a_busy_queued_transition_times_its_start_and_keeps_its_refusal(act_path):
    answer = handoff_refresh._claimed(act_path.service, act_path.seat, act_path.store, 'desk', 'worker', 'ord',
                                      'asked')
    assert answer.startswith('refused: worker: not started fresh on request ord: its post was busy for the whole wait')
    fields = steps_line(act_path.lines)
    assert fields['path'] == 'queued' and fields['outcome'] == 'refused'
    assert isinstance(fields['start_s'], float) and fields['start_s'] == 1.0  # ends before the refusal's notices


def test_a_failed_notice_times_its_stage_and_reaches_no_later_one(act_path):
    act_path.state.notice_fails = True
    answer = handoff_refresh._claimed(act_path.service, act_path.seat, act_path.store, 'desk', 'worker', 'ord',
                                      'asked')
    assert answer.startswith('refused: worker: the notice before its fresh start could not be posted')
    fields = steps_line(act_path.lines)
    assert fields['outcome'] == 'refused' and isinstance(fields['notice_s'], float)
    assert fields['recheck_s'] == fields['start_s'] == 'unreached'



@pytest.mark.parametrize('service', [None, type('S', (), {})()])
def test_an_absent_runtime_writes_nothing_and_keeps_the_answer_and_the_exception(monkeypatch, service):
    from quarterdeck.seat import TransitionBusy
    written = []
    monkeypatch.setattr(servicectl, 'append_log', lambda *a, **k: written.append(a))
    monkeypatch.setattr(handoff_refresh, '_claimed_act', lambda *a, **k: 'refused: kept')
    assert handoff_refresh._claimed(service, None, None, None, 'desk', 'o', 'asked') == 'refused: kept'
    original = TransitionBusy('the original')
    monkeypatch.setattr(handoff_refresh, '_claimed_act', lambda *a, **k: (_ for _ in ()).throw(original))
    with pytest.raises(TransitionBusy) as caught:
        handoff_refresh._claimed(service, None, None, None, 'desk', 'o', 'asked', explicit_start=lambda: '')
    assert caught.value is original and written == []
