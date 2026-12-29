"""The counted act's two checks timed by their own sections, apart for first_check and recheck, in the one best-effort
counted-fresh-steps line after the act: fixed labels, counts and monotonic seconds only. A marker is a clock read and
nothing else; a section open when the act ends reads 'unknown'; a failed log or a failed marker changes no answer,
exception or start. Generated inputs only."""

import inspect
import json
from types import SimpleNamespace

import pytest

from quarterdeck import handoff_refresh, servicectl
from quarterdeck.ship import ShipError


@pytest.fixture
def ticks(monkeypatch):
    """A clock that moves one second at each reading."""
    clock = iter(range(10_000))
    monkeypatch.setattr(handoff_refresh, 'time', SimpleNamespace(monotonic=lambda: float(next(clock))))


@pytest.fixture
def lines(monkeypatch):
    found = []
    monkeypatch.setattr(servicectl, 'append_log', lambda runtime, event, **fields: found.append((event, fields)))
    return found


def steps_line(lines):
    [fields] = [fields for event, fields in lines if event == 'counted-fresh-steps']
    return fields


def a_check(*labels):
    """A check that reaches these sections in turn, each sized where it reads an inventory."""
    for label in labels:
        handoff_refresh._section(label)
        if label in handoff_refresh._Steps.SIZES:
            handoff_refresh._size(label, [object()] * 3)


def claimed(tmp_path, act, *, direct):
    """The act on its direct path (an explicit start) or its queued one (the service's refresh request)."""
    service = SimpleNamespace(runtime=tmp_path)
    options = {'explicit_start': lambda: 'started'} if direct else {}
    return handoff_refresh._claimed(service, None, None, None, 'worker', 'ord-synthetic', 'asked', **options)


# -- the timer itself ----------------------------------------------------------------------------------------------------

def test_each_checks_sections_are_timed_apart_and_end_with_their_stage(ticks):
    steps = handoff_refresh._Steps()
    steps.begin('first_check')       # t0
    steps.section('intent')          # t1
    steps.section('uses')            # t2
    steps.size('uses', [1, 2])
    steps.section('request')         # t3
    steps.end('first_check')         # t4: request closes here, the early return's own end
    steps.begin('notice')            # t5
    steps.section('newest')          # outside a check: nothing
    steps.end('notice')              # t6
    steps.begin('recheck')           # t7
    steps.section('intent')          # t8
    steps.section('uses')            # t9
    steps.section('uses')            # t10: a section entered twice counts twice and adds its time
    steps.end('recheck')             # t11
    fields = steps.inner_fields()
    assert fields['first_check_sections'] == {'intent': {'n': 1, 's': 1.0}, 'uses': {'n': 1, 's': 1.0},
                                              'request': {'n': 1, 's': 1.0}}
    assert fields['first_check_sizes'] == {'uses': 2}
    assert fields['recheck_sections'] == {'intent': {'n': 1, 's': 1.0}, 'uses': {'n': 2, 's': 2.0}}
    assert 'recheck_sizes' not in fields and steps.seconds['first_check'] == 4.0 and steps.seconds['recheck'] == 4.0


def test_a_section_open_when_the_act_ends_reads_unknown(ticks):
    steps = handoff_refresh._Steps()
    steps.begin('first_check')
    steps.section('intent')
    steps.end('first_check')
    steps.begin('recheck')
    steps.section('intent')
    steps.section('record')  # interrupted here: recheck never ends
    fields = steps.inner_fields()
    assert fields['recheck_sections'] == {'intent': {'n': 1, 's': 1.0}, 'record': {'n': 1, 's': 'unknown'}}
    assert fields['first_check_sections'] == {'intent': {'n': 1, 's': 1.0}}


def test_an_unknown_label_or_a_section_outside_both_checks_is_not_kept(ticks):
    steps = handoff_refresh._Steps()
    steps.section('intent')  # before any stage
    steps.begin('first_check')
    steps.section('not-a-section')
    steps.end('first_check')
    steps.begin('start')
    steps.section('screen')
    steps.end('start')
    assert steps.inner_fields() == {}


def test_a_stage_begun_again_keeps_its_first_start_and_never_reopens_its_sections(ticks):
    steps = handoff_refresh._Steps()
    steps.begin('first_check')
    steps.section('intent')
    steps.end('first_check')
    steps.begin('first_check')  # a second begin of an ended stage: no new sections
    steps.section('uses')
    assert steps.inner_fields()['first_check_sections'] == {'intent': {'n': 1, 's': 1.0}}


# -- the act's one line ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('direct', [False, True], ids=['queued', 'direct'])
@pytest.mark.parametrize('answer, outcome', [('worker started fresh', 'started'), ('refused: worker: x', 'refused')])
def test_the_line_carries_both_checks_sections_and_keeps_its_outer_fields(monkeypatch, tmp_path, ticks, lines,
                                                                         direct, answer, outcome):
    def act(*args, **kwargs):
        handoff_refresh._begin('first_check')
        a_check('intent', 'uses', 'request', 'newest', 'decision', 'record', 'screen', 'attempts', 'hold', 'input',
                'identity')
        handoff_refresh._end('first_check')
        handoff_refresh._begin('notice')
        handoff_refresh._end('notice')
        handoff_refresh._begin('recheck')
        a_check('intent', 'uses', 'request')  # the recheck refused early, or a shorter route
        handoff_refresh._end('recheck')
        if outcome == 'started':
            handoff_refresh._begin('start')
            handoff_refresh._end('start')
        return answer
    monkeypatch.setattr(handoff_refresh, '_claimed_act', act)
    assert claimed(tmp_path, act, direct=direct) == answer
    fields = steps_line(lines)
    assert fields['path'] == ('direct' if direct else 'queued') and fields['outcome'] == outcome
    assert all(isinstance(fields[f'{stage}_s'], float) for stage in ('first_check', 'notice', 'recheck'))
    assert fields['start_s'] == (1.0 if outcome == 'started' else 'unreached')
    assert list(fields['first_check_sections']) == list(handoff_refresh._Steps.INNER[:2]) + list(
        handoff_refresh._Steps.INNER[3:])  # every section but 'explicit', in the check's own order
    assert list(fields['recheck_sections']) == ['intent', 'uses', 'request']
    assert fields['first_check_sizes'] == {'uses': 3, 'attempts': 3} and fields['recheck_sizes'] == {'uses': 3}
    assert all(set(entry) == {'n', 's'} for entry in fields['first_check_sections'].values())
    text = json.dumps(fields)
    assert 'worker' not in text and 'ord-synthetic' not in text, 'counts and seconds only, nothing identifying'


def test_an_act_interrupted_in_its_recheck_logs_the_open_section_as_unknown(monkeypatch, tmp_path, ticks, lines):
    def act(*args, **kwargs):
        handoff_refresh._begin('first_check')
        a_check('intent')
        handoff_refresh._end('first_check')
        handoff_refresh._begin('recheck')
        a_check('intent', 'record')
        raise KeyboardInterrupt
    monkeypatch.setattr(handoff_refresh, '_claimed_act', act)
    with pytest.raises(KeyboardInterrupt):
        claimed(tmp_path, act, direct=False)
    fields = steps_line(lines)
    assert fields['outcome'] == 'error' and fields['recheck_s'] == 'unknown'
    assert fields['recheck_sections']['record'] == {'n': 1, 's': 'unknown'}


def test_a_failed_log_or_marker_changes_no_answer_or_exception(monkeypatch, tmp_path, ticks):
    def act(*args, **kwargs):
        handoff_refresh._begin('first_check')
        a_check('intent', 'uses')
        handoff_refresh._end('first_check')
        return 'refused: worker: x'
    monkeypatch.setattr(handoff_refresh, '_claimed_act', act)
    monkeypatch.setattr(servicectl, 'append_log', lambda *a, **k: (_ for _ in ()).throw(OSError('synthetic disk')))
    assert claimed(tmp_path, act, direct=False) == 'refused: worker: x'
    monkeypatch.setattr(handoff_refresh._Steps, 'section', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('x')))
    monkeypatch.setattr(handoff_refresh._Steps, 'size', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('x')))
    assert claimed(tmp_path, act, direct=True) == 'refused: worker: x'


# -- the real check's markers ----------------------------------------------------------------------------------------------

def test_the_real_check_marks_its_sections_up_to_where_it_refuses(monkeypatch, ticks):
    """check() refusing at the request lookup: its sections up to there, the uses inventory sized; the same answer."""
    monkeypatch.setattr(handoff_refresh, 'records', lambda runtime: [{'phase': 'done', 'order': 'other'}])

    def get(order_id):
        raise ShipError('no such request')
    store = SimpleNamespace(get=get)
    seat = SimpleNamespace(name='worker', spec=SimpleNamespace(refresh=True))
    service = SimpleNamespace(runtime='synthetic')
    steps = handoff_refresh._Steps()
    token = handoff_refresh._STEPS.set(steps)
    try:
        steps.begin('first_check')
        answer = handoff_refresh.check(service, seat, 'ord-synthetic', store)
        steps.end('first_check')
    finally:
        handoff_refresh._STEPS.reset(token)
    assert answer == (None, 'request ord-synthetic does not exist')
    assert list(steps.inner_fields()['first_check_sections']) == ['intent', 'uses', 'request']
    assert steps.inner_fields()['first_check_sizes'] == {'uses': 1}
    assert handoff_refresh.check(service, seat, 'ord-synthetic', store) == answer, 'the same answer with no timer'


def test_the_check_places_its_markers_in_the_timer_s_own_order():
    source = inspect.getsource(handoff_refresh.check) + inspect.getsource(handoff_refresh._check)
    positions = [source.index(f"_section('{label}')") for label in handoff_refresh._Steps.INNER]
    assert positions == sorted(positions) and all(source.count(f"_section('{label}')") == 1
                                                  for label in handoff_refresh._Steps.INNER)
    assert source.count('records(service.runtime)') == 1, 'still one reading of the use records per check'
