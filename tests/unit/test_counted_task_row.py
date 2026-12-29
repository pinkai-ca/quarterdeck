"""The ship's staged start on a seat's counted handoff (fresh_handoff) over an unresolved task row: a queued task whose
owner is unproved leaves the seat's tool state unknown, and where the screen cannot settle it the counted handoff lifts
it with the row, as it lifts what waits in the program. Only that: the lift needs the counted queue path and the
record's own unresolved task evidence. An unlifted queue error, named work, an input of unknown standing, an error form,
an unrecorded completion, the box, a stale handoff and a missing report each still hold. The counted handoff is the
seat's own affirmative witness that its protected work is finished or handed on, so no open order's text is read: a
seat that reports protected work open has none and stays, its latest word standing even within one turn, and the
ship's own acts for the seat still hold a counted one, each through the whole route: a delivery not settled, a
conversation its provider refused, an earlier start cut short, a request it filed still open, its compaction hold, and
the write bound at the start's preflight, a failed start named on the status line in its own words. A seat that
answered 'Not ready' is asked again by the ship itself, at its next proved rest after a later turn or on the next
record-size reading while the bound approaches, one request at a time, and the handoff it then reports starts it once.

Generated stand-ins only (test_record_size_refusal's staged seat over a synthetic record): no live seat, program,
account or tmux server is touched, and no message text of any seat is used.
"""

from dataclasses import dataclass, replace
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import (compaction, fresh_handoff, handoff_refresh, idle, post, post_dir, record_growth, refusal,
                         relaunch_intent, write_bound)
from quarterdeck.harness.claude_admission import GROUPED_HOLD
from quarterdeck.harness.types import Screen, State, Tokens, Turn

from .test_cross_program_failover import running, usage  # noqa: F401
from .test_record_size_refusal import in_the_gap, later_turn, reported, shown, staged, stale_words, told, unrested  # noqa: F401,E501
from .test_restart_resume_target import handoff_orders, report_handoff

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

ROW = idle.OWN_WATCH_NOTICE  # the reader's own words for the task notification queue left unresolved
UNKNOWN = idle.REASONS['tools-unknown']


@pytest.fixture
def rowed(request, monkeypatch):
    """The staged seat whose record reads, with r.shape set, as the given queue and tool evidence over the real
    synthetic record; and idle.second observed where the shared proof asks the screen."""
    r = request.getfixturevalue('staged')
    r.shape = None
    real = idle.reading

    def reading(seat, **kwargs):
        got = real(seat, **kwargs)
        if r.shape is None or got.state is None:
            return got
        state = replace(got.state, **r.shape)
        return idle.Reading(state, idle.check(state))

    monkeypatch.setattr(fresh_handoff, 'idle', SimpleNamespace(
        reading=reading, check=idle.check, Reading=idle.Reading, OWN_WATCH_NOTICE=idle.OWN_WATCH_NOTICE,
        unlifted_queue_error=idle.unlifted_queue_error))
    second, r.seconds = idle.second, []

    def observed(*args, **kwargs):
        result = second(*args, **kwargs)
        r.seconds.append(result[1].dimension if result[1] is not None else None)
        return result

    monkeypatch.setattr(idle, 'second', observed)
    return r


def task_row(**more):
    """The refused seat's shape, structure only: an unresolved task row in the queue error, nothing queued, the
    tools unknown. MORE replaces any of these fields, or adds another."""
    return {**dict(queue_error=ROW, queued=(), pending_tools=None, active_tools=()), **more}


def refused(handoff, why):
    return f'worker: its fresh start on handoff {handoff.id} is refused: {why}'


def started_once(r, handoff):
    assert len(r.launches) == 1 and r.seat.launched().resume is None
    assert handoff.body in r.launches[-1][-1]
    assert shown(r.svc) is None and told(r) == []
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1, 'one handoff, one start'


def test_a_counted_handoff_starts_over_an_unresolved_task_row_whose_tools_the_screen_cannot_settle(rowed):
    r = rowed
    handoff = reported(r)
    r.shape = task_row()
    assert idle.check(fresh_handoff.idle.reading(r.seat).state).dimension == 'queue-unknown'
    r.svc.fresh_handoffs()
    assert r.seconds and set(r.seconds) == {'tools-unknown'}, 'the screen was asked and did not settle the tools'
    started_once(r, handoff)


def test_the_same_row_with_more_detail_in_its_words_starts_too(rowed):
    r = rowed
    handoff = reported(r)
    r.shape = task_row(queue_error=f'{ROW} (synthetic detail)')
    r.svc.fresh_handoffs()
    started_once(r, handoff)


@pytest.mark.parametrize('marker', [GROUPED_HOLD, f'{ROW} + {GROUPED_HOLD}'])
def test_an_unlifted_queue_error_beside_unknown_tools_still_holds(rowed, marker):
    r = rowed
    handoff = reported(r)
    r.shape = task_row(queue_error=marker)
    r.svc.fresh_handoffs()
    assert not r.launches and GROUPED_HOLD in (shown(r.svc) or ''), shown(r.svc)
    [notice] = told(r)
    assert notice.body.startswith(refused(handoff, f'queue unknown: {marker}'))


def test_named_work_beside_the_row_still_holds(rowed):
    r = rowed
    handoff = reported(r)
    r.shape = task_row(pending_tools=('Bash',))
    r.svc.fresh_handoffs()
    assert not r.launches and 'tools pending' in (shown(r.svc) or ''), shown(r.svc)
    assert len(told(r)) == 1 and handoff.id in told(r)[0].body


@pytest.mark.parametrize('shape', ['queued input', 'no queue'])
def test_unknown_tools_without_the_records_unresolved_task_row_still_hold(rowed, shape):
    r = rowed
    handoff = reported(r)
    r.shape = (dict(queue_error=None, queued=('synthetic queued input',), pending_tools=None, active_tools=())
               if shape == 'queued input' else dict(queue_error=None, queued=(), pending_tools=None, active_tools=()))
    r.svc.fresh_handoffs()
    assert not r.launches and refused(handoff, UNKNOWN) in (shown(r.svc) or ''), shown(r.svc)
    assert len(told(r)) == 1


def test_a_draft_in_the_box_still_holds_after_the_lift(rowed, monkeypatch):
    r = rowed
    handoff = reported(r)
    r.shape = task_row()
    monkeypatch.setattr(type(r.seat.harness), 'screen', lambda *a: Screen('', 'Synthetic draft', working=False))
    r.svc.fresh_handoffs()
    assert not r.launches and refused(handoff, 'the box is not proved empty and idle') in (shown(r.svc) or ''), \
        shown(r.svc)


def test_a_turn_after_the_handoff_makes_it_stale_whatever_the_row_says(rowed, monkeypatch):
    r = rowed
    unrested(monkeypatch)  # held and named, not yet asked again
    handoff = reported(r)
    later_turn(r)
    r.shape = task_row()
    r.svc.fresh_handoffs()
    assert not r.launches and stale_words(handoff) in (shown(r.svc) or ''), shown(r.svc)


@pytest.mark.parametrize('posted', [False, True])
def test_without_its_report_no_start_and_no_refusal_whatever_the_row_says(rowed, posted):
    """The seat's own attestation: it reports only once nothing is half done. With no report there is nothing counted
    to lift, and the bare order is its preparation, not a refusal."""
    r = rowed
    r.source.begin('Synthetic preparing input', r.seat.spec.model, 'high')
    if posted:
        r.svc.store.new('order', 'worker', 'worker', 'Synthetic notes to carry in full', re=r.order.id)
    r.source.end('Synthetic preparing reply')
    r.shape = task_row()
    r.svc.fresh_handoffs()
    assert not r.launches and shown(r.svc) is None and told(r) == []
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'waiting'


def test_a_seat_reporting_protected_work_open_has_no_counted_handoff_and_stays(rowed):
    """The counted handoff is the seat's affirmative witness that its protected work is finished or handed on: a seat
    that reports protected work open instead gives none, and nothing is lifted."""
    r = rowed
    r.source.begin('Synthetic preparing input', r.seat.spec.model, 'high')
    r.svc.store.new('report', 'worker', post.SHIP, handoff_refresh.NOT_READY, re=r.order.id)
    r.source.end('Synthetic preparing reply')
    r.shape = task_row()
    r.svc.fresh_handoffs()
    assert not r.launches and shown(r.svc) is None and told(r) == []
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'waiting'


def test_a_counted_handoff_with_a_ship_act_in_progress_for_the_seat_stays(rowed, monkeypatch):
    """A structured act of the ship's own still holds a counted handoff over the task row: here a delivery to the seat
    that is not settled."""
    r = rowed
    handoff = reported(r)
    r.shape = task_row()
    monkeypatch.setattr(fresh_handoff.pending, 'active', lambda seat: True)
    r.svc.fresh_handoffs()
    words = refused(handoff, 'a delivery to it is not settled')
    assert not r.launches and words in (shown(r.svc) or ''), shown(r.svc)
    [notice] = told(r)
    assert notice.body.startswith(words)


# -- the recheck itself, on a synthetic state: only the tool dimension is set aside --------------------------------


@dataclass(frozen=True)
class Held(State):
    input_hold: str | None = None
    error_hold: str | None = None


def counted_state(**more):
    at = post.now()
    turn = Turn(1, at - timedelta(seconds=5), at, '', '', None, Tokens())
    return Held(turn_open=False, last_input_at=at - timedelta(seconds=4), completed_turns=(turn,), **task_row(**more))


def test_the_recheck_sets_aside_the_tools_alone():
    assert fresh_handoff._unresolved_task(counted_state())
    assert fresh_handoff._counted_tools(counted_state()) is None


@pytest.mark.parametrize('more, dimension', [
    (dict(input_hold='synthetic input of unknown standing'), 'input-unknown'),
    (dict(error_hold='synthetic unmeasured error form'), 'error-unmeasured'),
    (dict(turn_open=None), 'turn-unknown'),
    (dict(completed_turns=()), 'completion'),
])
def test_every_other_dimension_holds_after_the_recheck(more, dimension):
    state = replace(counted_state(), **more)
    assert fresh_handoff._counted_tools(state).dimension == dimension


@pytest.mark.parametrize('error', [None, 'unknown queue operation', GROUPED_HOLD, f'{ROW} + {GROUPED_HOLD}'])
def test_only_the_records_unresolved_task_row_is_evidence(error):
    assert not fresh_handoff._unresolved_task(replace(counted_state(), queue_error=error))


# -- the request's protected-work rule and the seat's latest word ----------------------------------------------------


def not_ready(r):
    return r.svc.store.new('report', 'worker', post.SHIP, handoff_refresh.NOT_READY, re=r.order.id)


def test_the_request_carries_the_protected_work_rule_and_its_not_ready_line(rowed):
    order = rowed.order
    body = order.body
    assert (order.subject, handoff_refresh.ship_request(order)) == (handoff_refresh.SUBJECT, 'record-size')
    assert f"'{handoff_refresh.NOT_READY}'" in body and 'protected work' in body
    assert body.endswith(handoff_refresh.request_text(False)), 'the one form: the fixed words and their three lines'
    assert fresh_handoff.LATER not in body and fresh_handoff.ASKED_AGAIN not in body


def test_a_later_not_ready_in_the_same_turn_displaces_its_handoff(rowed):
    r = rowed
    report_handoff(r, r.order)  # its handoff and its report, then in the same turn its later word
    not_ready(r)
    r.source.end('Synthetic final reply')
    r.shape = task_row()
    r.svc.fresh_handoffs()
    assert not r.launches and shown(r.svc) is None and told(r) == []
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'waiting'


def test_after_not_ready_a_handoff_reported_on_the_request_in_a_later_turn_counts_and_starts_once(rowed):
    r = rowed
    r.source.begin('Synthetic preparing input', r.seat.spec.model, 'high')
    not_ready(r)
    r.source.end('Synthetic preparing reply')
    r.svc.fresh_handoffs()
    assert not r.launches
    handoff = reported(r)  # asked again on the same request, in a later turn: its newest word now
    r.shape = task_row()
    r.svc.fresh_handoffs()
    started_once(r, handoff)


def test_a_not_ready_in_the_gap_is_refused_at_the_final_read(rowed, monkeypatch):
    r = rowed
    handoff = reported(r)
    r.shape = task_row()
    done = in_the_gap(r, monkeypatch, lambda: not_ready(r))
    r.svc.fresh_handoffs()
    assert done and not r.launches
    words = refused(handoff, f'its newest report on {r.order.short} says its protected work is open')
    assert words in (shown(r.svc) or ''), shown(r.svc)
    [notice] = told(r)
    assert notice.body.startswith(words)


# -- the ship's own acts hold a counted handoff over the task row, through the whole route ---------------------------


def held_by(r, why):
    handoff = r.counted
    words = refused(handoff, why)
    assert not r.launches and words in (shown(r.svc) or ''), shown(r.svc)
    [notice] = told(r)
    assert notice.body.startswith(words)
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'waiting'


@pytest.fixture
def counted(rowed):
    rowed.counted = reported(rowed)
    rowed.shape = task_row()
    return rowed


def test_a_refused_conversation_holds_and_is_left_to_its_own_route(counted):
    r = counted
    refusal.save(r.svc.runtime, 'worker', [{'stage': 'held', 'launch': refusal.launch_key(r.seat), 'record': 'x',
                                            'turn': None, 'code': None, 'words': '', 'quarantined': [],
                                            'notices': [], 'reason': 'synthetic'}])
    r.svc.fresh_handoffs()
    held_by(r, fresh_handoff.REFUSED)


def test_an_earlier_start_cut_short_holds_the_plain_staged_start_and_its_intent_is_left_as_it_was(counted):
    r = counted
    assert fresh_handoff.load(r.svc.runtime, 'worker').get('return_from') is None, 'the plain staged route'
    post_dir.ensure_directory(relaunch_intent.folder(r.svc.runtime))
    target = relaunch_intent.path(r.svc.runtime, 'worker')
    owner = dict(version=1, pid=999999999, start='synthetic-start', token='synthetic-owner', device=1, inode=1)
    target.write_text(json.dumps(dict(version=1, seat='worker', kind='relaunch', resume=False,
                                      at=post.now().isoformat(), phase=relaunch_intent.RELAUNCHING, owner=owner,
                                      before=r.seat.launched().at)) + '\n')  # what a start cut short leaves
    before = target.read_bytes()
    r.svc.fresh_handoffs()
    held_by(r, fresh_handoff.UNFINISHED)
    assert target.read_bytes() == before
    r.svc.fresh_handoffs()
    assert not r.launches and len(told(r)) == 1, 'held on every pass, told once, never started twice'


@pytest.mark.parametrize('reader, why', [
    ('open_caller_request', 'a request it filed is still open'),
    ('compaction_hold', 'a compaction fresh start of it is claimed or unresolved'),
])
def test_an_open_requested_start_and_the_compaction_hold_each_hold(counted, monkeypatch, reader, why):
    r = counted
    asked = []

    def holding(runtime, name, **kwargs):
        asked.append(name)
        return why

    monkeypatch.setattr(handoff_refresh, reader, holding)
    r.svc.fresh_handoffs()
    assert asked == ['worker']
    held_by(r, why)


def test_the_write_bound_refuses_at_the_starts_preflight_in_its_own_words(counted, monkeypatch):
    r = counted
    words = 'stopped at its write bound (synthetic); held: qd up worker lifts it'
    monkeypatch.setattr(write_bound, 'reason', lambda runtime, name: words if name == 'worker' else None)
    pane = r.live['pane']
    r.svc.fresh_handoffs()
    assert not r.launches and r.live['pane'] is pane, 'refused before anything of the old launch ended'
    assert any(m.sender == post.SHIP and words in m.body for m in r.svc.store.for_seat('worker'))
    assert words in (shown(r.svc) or ''), shown(r.svc)
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert data['phase'] == 'failed' and data['problem'] == f'worker: its fresh start failed: worker: {words}'
    r.svc.fresh_handoffs()
    assert not r.launches and f'its fresh start failed: worker: {words}' in (shown(r.svc) or ''), \
        'a failed start of this launch stays named on the status line, in its own words, on every pass'


# -- asked again after 'Not ready', by the ship itself --------------------------------------------------------------


def asked(r):
    return [m for m in handoff_orders(r) if m.sender == post.SHIP]


def answered_not_ready(r):
    r.source.begin('Synthetic preparing input', r.seat.spec.model, 'high')
    not_ready(r)
    r.source.end('Synthetic preparing reply')


def test_not_ready_then_the_protected_work_ends_the_ship_asks_again_and_the_later_handoff_starts_once(rowed):
    r = rowed
    answered_not_ready(r)
    r.svc.fresh_handoffs()
    assert asked(r) == [r.order] and not r.launches, 'its answer alone asks nothing again'
    r.source.begin('Synthetic later work that finishes the protected work', r.seat.spec.model, 'high')
    r.source.end('Synthetic later work done')
    r.svc.fresh_handoffs()  # its next proved rest after a later turn
    [first, again] = asked(r)
    assert first == r.order and fresh_handoff.ASKED_AGAIN in again.body and again.re is None
    assert fresh_handoff.LATER not in again.body and handoff_refresh.ship_request(again) == 'record-size'
    assert again.body.endswith(handoff_refresh.request_text(False)), 'asked again in the same one form'
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert compaction.decode(data['order']).id == again.id and data['phase'] == 'waiting'
    r.svc.fresh_handoffs()
    assert len(asked(r)) == 2 and not r.launches, 'one request at a time, not one every pass'
    handoff = report_handoff(r, again)
    r.source.end('Synthetic final reply')
    r.shape = task_row()
    r.svc.fresh_handoffs()
    started_once(r, handoff)
    assert len(asked(r)) == 2


def test_the_record_size_reading_asks_again_once_while_the_bound_approaches(rowed):
    r = rowed
    answered_not_ready(r)
    launch = r.seat.launched()
    record_growth._finish(r.svc, r.seat, None, dict(published=True, crew_accepted=True), (), None)
    assert asked(r) == [r.order], 'no current forecast: nothing asked'
    record_growth._finish(r.svc, r.seat, None, dict(published=True, crew_accepted=True), (), launch)
    [_, again] = asked(r)
    assert fresh_handoff.ASKED_AGAIN in again.body
    record_growth._finish(r.svc, r.seat, None, dict(published=True, crew_accepted=True), (), launch)
    assert len(asked(r)) == 2, 'its new request unanswered: nothing asked again'
    handoff = reported_on(r, again)
    r.svc.fresh_handoffs()
    started_once(r, handoff)


def reported_on(r, order):
    handoff = report_handoff(r, order)
    r.source.end('Synthetic final reply')
    return handoff


def test_a_handoff_reported_on_the_replaced_request_never_counts_and_the_newest_one_does(rowed):
    r = rowed
    answered_not_ready(r)
    r.source.begin('Synthetic later work', r.seat.spec.model, 'high')
    r.source.end('Synthetic later work done')
    r.svc.fresh_handoffs()
    [_, again] = asked(r)
    reported_on(r, r.order)  # its handoff on the replaced, closed request
    r.shape = task_row()
    r.svc.fresh_handoffs()
    assert not r.launches and shown(r.svc) is None and told(r) == [] and len(asked(r)) == 2
    handoff = reported_on(r, again)
    r.svc.fresh_handoffs()
    started_once(r, handoff)


@pytest.mark.parametrize('case', ['handoff', 'other launch', 'record moved', 'no pin', 'no request'])
def test_asking_again_keeps_the_latest_word_the_launch_and_the_pin(rowed, monkeypatch, case):
    r = rowed
    launch = r.seat.launched()
    if case == 'handoff':
        reported(r)  # its newest word is a handoff, not 'Not ready'
    elif case != 'no request':
        answered_not_ready(r)
    if case == 'other launch':
        launch = replace(launch, at='2000-01-01T00:00:00+00:00')
    if case == 'record moved':
        monkeypatch.setattr(fresh_handoff, '_current_record', lambda seat: 'synthetic-other-record')
    if case == 'no pin':
        data = fresh_handoff.load(r.svc.runtime, 'worker')
        fresh_handoff.save(r.svc.runtime, 'worker', {**data, 'record': None})
    if case == 'no request':
        fresh_handoff.path(r.svc.runtime, 'worker').unlink()
    assert fresh_handoff.ask_again(r.svc, r.seat, expected_launch=launch) is None
    assert asked(r) == [r.order]
