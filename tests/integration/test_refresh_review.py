"""The review's rules for a cut-short refresh: its intent and warning outlive every command and section,
its 'window' mark keeps the unrecorded-window line whatever happens later, each start shows one line, true now.

The fake program on a private tmux server; in-process services and sections; no service process is started."""
from __future__ import annotations

import json

import pytest

from quarterdeck import handoff_refresh, relaunch_intent, request_queue, seat as seatmod, shutdown, write_bound
from quarterdeck.ship import ShipError

from .test_handoff_refresh import Case, case_seat, ship  # noqa: F401
from .test_refresh_cut_short import RI, cut_short, next_service, shown_lines, status

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def intent_bytes(ship):
    return relaunch_intent.path(ship.runtime, 'worker-1').read_bytes()


def every_line(case):
    """The whole status of this start: the intents' lines and the uses' lines, as qd status joins them."""
    return [line for line in status(case) + handoff_refresh.status(case.ship, case_seat(case.ship, case.seat.tmux))
            if 'worker-1' in line]


@pytest.mark.parametrize('fails', [False, True])
def test_a_persons_start_runs_under_the_refresh_intent_and_writes_or_removes_nothing(ship, tmux, monkeypatch, fails):
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    before = intent_bytes(ship)
    seat = case.now()
    with shutdown.Stop(ship.runtime).installed():
        with pytest.raises(RuntimeError) if fails else _nothing():
            with relaunch_intent.section(None, seat, 'relaunch', resume=False):
                assert relaunch_intent._active.get() is None, 'no section of its own: no destination is recorded'
                relaunch_intent.record_destination(seat, False)  # a no-op under the refresh's intent
                assert intent_bytes(ship) == before
                if fails:
                    raise RuntimeError('synthetic: the start failed')
    assert intent_bytes(ship) == before, 'the refresh intent is as it was, after a start or its failure'


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize('kind', ['compaction', 'refresh'])
def test_compactions_start_and_another_refresh_are_refused_before_they_change_anything(ship, tmux, monkeypatch, kind):
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    before = intent_bytes(ship)
    with shutdown.Stop(ship.runtime).installed():
        with pytest.raises(ShipError) as refused:
            with relaunch_intent.section(None, case.now(), kind, resume=False):
                pytest.fail('it started')
    assert str(refused.value) == RI.REFRESH_REFUSES.format(seat='worker-1')
    assert intent_bytes(ship) == before


def test_an_automatic_start_is_still_pending_under_it(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    with shutdown.Stop(ship.runtime).installed():
        with pytest.raises(relaunch_intent.Pending):
            with relaunch_intent.section(None, case.now(), 'after-order', resume=False, automatic=True):
                pytest.fail('it started')


def test_the_opening_mark_keeps_the_warning_through_a_later_start(ship, tmux, monkeypatch):
    """Cut just after its window opened: a later qd up beside it, up and running, clears nothing."""
    case = Case(ship, tmux, monkeypatch)
    data = cut_short(case, monkeypatch, 'just after the new window opens')
    assert data['window'] == 'opening'
    case.now().up(resume=False)  # a person's later start: a new launch on file, up, beside the window no record names
    assert case.now().is_up
    assert [line['outcome'] for line in next_service(case)] == ['kept']
    assert shown_lines(case, 'worker-1') == [RI.CUT_SHORT_MAYBE_NEW.format(seat='worker-1')]


def test_without_the_mark_a_later_start_proves_the_act_over(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    data = cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    assert 'window' not in data, 'cut before its window: no mark'
    case.now().up(resume=False)  # a later fresh start: this stand-in has no conversation to resume
    assert [line['outcome'] for line in next_service(case)] == ['cleared']
    assert every_line(case) == []


@pytest.mark.parametrize('where, kept', [('before the window', False), ('after the window', True)])
def test_a_failure_keeps_the_intent_only_when_its_window_may_have_opened(ship, tmux, monkeypatch, where, kept):
    case = Case(ship, tmux, monkeypatch)
    if where == 'before the window':
        monkeypatch.setattr(write_bound, 'require_clear', lambda seat: (_ for _ in ()).throw(ShipError('synthetic')))
    else:
        monkeypatch.setattr(seatmod.Launched, 'write', lambda *a, **k: (_ for _ in ()).throw(ShipError('synthetic')))
    with shutdown.Stop(ship.runtime).installed():
        said = case.act()
    assert said.startswith('failed: '), said
    target = relaunch_intent.path(ship.runtime, 'worker-1')
    assert target.exists() == kept
    if kept:
        assert json.loads(target.read_bytes())['window'] == 'opening'


def test_each_start_shows_one_line_while_under_way_and_once_cut_short(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    real, during = seatmod.Seat._fresh, []

    def fresh(seat):
        during.append(every_line(case))  # its own service runs it: the act's own line alone
        return real(seat)
    monkeypatch.setattr(seatmod.Seat, '_fresh', fresh)
    with shutdown.Stop(ship.runtime).installed():
        case.act()
    assert len(during[0]) == 1 and 'starting fresh on handoff' in during[0][0]
    monkeypatch.undo()
    other = Case(ship, tmux, monkeypatch, name='desk')
    cut_short(other, monkeypatch, 'just after the new window opens')
    lines = [line for line in status(other) + handoff_refresh.status(ship, case_seat(ship, tmux))
             if line.startswith('desk')]
    assert lines == [RI.CUT_SHORT_MAYBE_NEW.format(seat='desk')], 'the intent\'s line, and none from its use'


def test_each_line_is_true_now_after_a_later_qd_down(ship, tmux, monkeypatch):
    """Cut before its stop, its program still runs; a later down ends it: the line says it has ended, and never that
    the start was cut short after that end."""
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(relaunch_intent, '_pending_request', lambda seat: True)  # keeps the old launch's proof off
    cut_short(case, monkeypatch, 'before the stop')
    assert shown_lines(case, 'worker-1') == [RI.CUT_SHORT_RUNS.format(seat='worker-1')]
    case.now().down()
    [line] = shown_lines(case, 'worker-1')
    assert line in (RI.CUT_SHORT_ENDED.format(seat='worker-1'), RI.CUT_SHORT_ENDED_NO_PIN.format(seat='worker-1'))
    assert 'after its program was ended' not in line and 'before its program was ended' not in line


def test_a_filed_control_request_is_named_as_a_request_that_could_change_it(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    request_queue.enqueue(ship.runtime, 'control', {'seat': 'worker-1', 'name': 'model', 'value': 'x'}, name='c-1')
    said = case.act()
    assert said.startswith('refused: ') and ('it is held: a request that could change it is pending, or a request '
                                             'cannot be read') in said


def test_qd_down_then_qd_up_after_a_cut_at_the_window_keeps_the_one_warning(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'just after the new window opens')
    case.now().down()  # nothing on file to take down: the window no record names is left as it is
    case.now().up(resume=False)  # then a later start beside it
    assert [line['outcome'] for line in next_service(case)] == ['kept']
    assert every_line(case) == [RI.CUT_SHORT_MAYBE_NEW.format(seat='worker-1')]


def test_a_persons_start_killed_under_the_refresh_intent_leaves_it_and_is_never_finished(ship, tmux, monkeypatch):
    from .test_refresh_cut_short import ServiceEnded, snapshot
    case = Case(ship, tmux, monkeypatch)
    cut_short(case, monkeypatch, 'after the stop, before the record pin goes')
    before = intent_bytes(ship)
    with shutdown.Stop(ship.runtime).installed():
        with pytest.raises(ServiceEnded):
            with relaunch_intent.section(None, case.now(), 'relaunch', resume=False):
                raise ServiceEnded('the service killed during a person\'s start under the intent')
    assert intent_bytes(ship) == before
    seen = snapshot(case)
    assert [line['outcome'] for line in next_service(case)] == ['kept'], 'nothing finished, nothing started'
    assert snapshot(case) == seen
