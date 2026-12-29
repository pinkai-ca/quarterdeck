"""One form of request for a crew seat's handoff, taken by qd refresh as its exact request: a systems seat's request,
the ship's own compaction threshold request (posted by the compaction journal's own writer) and the ship's record-size
request, each answered by the seat's one report in the form's three lines, start the seat fresh on that handoff with no
second request. Every refresh check stays: a request to another seat, a stale handoff, a missing line, work handed on
that nobody acknowledged, a second report and a 'Not ready' each refuse as before; a request in a form posted before
the one form is no request of qd refresh; an armed compaction journal and a staged record-size handoff hold it, and
nothing clears them.

Stand-ins only (test_handoff_refresh's Case): a drydock copy, the fake harness, a private tmux server, synthetic words.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from quarterdeck import compaction, fresh_handoff, handoff_refresh, post
from quarterdeck.harness.types import Turn

from . import test_handoff_refresh
from .test_handoff_refresh import CREW, Case, refused

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
ship = test_handoff_refresh.ship  # its drydock fixture, with refresh = true on worker-1 and desk
REASON = 'worker-1: record 100.8 MiB of its 128.0 MiB read bound. It grew at 2.4 MiB/h over 0.28 h'
FORMS = ('systems', 'threshold', 'record-size')


def answer(case, order, statement=CREW):
    """The seat's answer to ORDER in its last turn, as Case builds one: its handoff, then its one report."""
    case.order = order
    case.handoff = case.store.new('order', case.name, case.name, 'synthetic handoff: next steps', re=order.id)
    case.report = case.store.new('report', case.name, post.SHIP, f'Handoff: {case.handoff.id}\n{statement}',
                                 re=order.id)
    turn = Turn(index=1, started=order.at, ended=case.report.at + timedelta(milliseconds=50), input='synthetic',
                reply='', model=None, tokens=None, timed=True)
    case.state = replace(case.state, completed_turns=(turn,), last_input_at=order.at)
    return case


def threshold_request(case):
    """The ship's threshold request, as the compactions duty posts it: the journal's own writer saves and publishes it,
    and the next pass's housekeeping (recover) leaves no intent unpublished."""
    data = compaction.new()
    compaction.threshold(case.seat, data)
    compaction.recover(case.ship.runtime, data, case.name)
    compaction.save(case.ship.runtime, case.name, data)
    return case.store.get(compaction.decode(data['request']).id)


def record_size_request(case, to=None):
    body, subject = fresh_handoff._request_form(REASON, record=True)
    return case.store.new('order', post.SHIP, to or case.name, body, subject=subject)


def request(case, form):
    if form == 'systems':
        return case.store.new('order', 'operator', case.name, handoff_refresh.request_text(False),
                              subject=handoff_refresh.SUBJECT)
    return threshold_request(case) if form == 'threshold' else record_size_request(case)


def asks(case):
    return [m.id for m in case.store.for_seat(case.name)
            if m.kind == 'order' and m.to == case.name and m.sender != case.name]


@pytest.mark.parametrize('form', FORMS)
def test_each_request_of_the_one_form_is_exact_and_its_one_answer_starts_the_seat_with_no_second_request(
        ship, tmux, monkeypatch, form):
    case = Case(ship, tmux, monkeypatch)
    order = request(case, form)
    assert order.subject == handoff_refresh.SUBJECT and order.body.endswith(handoff_refresh.request_text(False))
    assert handoff_refresh.ship_request(order) == {'systems': None}.get(form, form)
    answer(case, order)
    before = asks(case)
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line(case.name, order.id), said
    assert case.now().launched().pid != case.pid
    [use] = case.uses()
    assert (use['phase'], use['order'], use['handoff']) == ('done', order.id, case.handoff.id)
    assert asks(case) == before, 'no second request: the one answer was the handoff it started on'


def test_the_threshold_path_from_the_posted_order_to_its_start_reads_the_journal_as_its_own(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    general = case.order  # Case's own general refresh request, posted before the ship asked
    order = threshold_request(case)
    data = compaction.load(ship.runtime, case.name)
    assert compaction._request(case.name, data) == order and order.id in data['protocol_requests']
    assert order.body == compaction.threshold_body() and 'fresh-ready' not in order.body
    assert 'Handed on:' in order.body and handoff_refresh.NOT_READY in order.body
    answer(case, order)
    assert compaction.clearance_handoff(case.report, order) == case.handoff.id, 'its clearance on its own routes too'
    assert handoff_refresh.current_refresh_request(case.store, case.name, case.seat.launched()) == general, (
        "the ship's own request is not the general refresh request a manual fresh start selects")
    saved = compaction.load(ship.runtime, case.name)
    assert data['intents'] == [] and [compaction.decode(intent).id for intent in saved['intents']] == [case.handoff.id], (
        'the reservation admitting saved for the filed handoff awaits the next housekeeping pass, and does not hold')
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line(case.name, order.id), said


@pytest.mark.parametrize('armed', ['attested', 'armed'])
def test_an_armed_or_attested_compaction_journal_holds_the_refresh_and_is_left_as_it_was(ship, tmux, monkeypatch,
                                                                                       armed):
    case = Case(ship, tmux, monkeypatch)
    answer(case, threshold_request(case))
    data = compaction.load(ship.runtime, case.name)
    # What clearance_arm writes once the turn ends: its attestation, and once armed, its readiness.
    data.update(reserved=case.handoff.id, attestation=dict(revision='a' * 32, binding={}, report=case.report.to_json(),
                                                           form='clearance'))
    if armed == 'armed':
        data['ready'] = {}
    compaction.save(ship.runtime, case.name, data)
    kept = (compaction.path(ship.runtime, case.name)).read_text()
    refused(case, case.act(), 'it is held: a compaction')
    assert compaction.path(ship.runtime, case.name).read_text() == kept, 'the hold is neither cleared nor bypassed'


@pytest.mark.parametrize('unfinished', ['an unpublished intent', 'an unresolved error'])
def test_unfinished_compaction_work_beside_the_threshold_posts_still_holds_and_is_left_as_it_was(ship, tmux, monkeypatch,
                                                                                                 unfinished):
    """Only the threshold request's own posts and the reservation of its filed handoff are excused as already
    published: another saved intent that was never filed, or an unresolved error, is unfinished work and holds."""
    case = Case(ship, tmux, monkeypatch)
    answer(case, threshold_request(case))
    data = compaction.load(ship.runtime, case.name)
    if unfinished == 'an unpublished intent':
        later = case.store.prepare('order', post.SHIP, case.name, 'Synthetic later work')  # prepared, never filed
        data['intents'].append(later.to_json())
    else:
        data['error'] = 'immutable intent publication unresolved; automatic fresh held'
    compaction.save(ship.runtime, case.name, data)
    kept = compaction.path(ship.runtime, case.name).read_text()
    refused(case, case.act(), 'it is held: its compaction record holds unfinished work')
    assert compaction.path(ship.runtime, case.name).read_text() == kept, 'the hold is neither cleared nor bypassed'


def test_a_staged_record_size_handoff_holds_the_refresh_and_stays_staged(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    order = record_size_request(case)
    answer(case, order)
    claim = dict(version=1, seat=case.name, launch=compaction.launch_key(case.seat), record=None, phase='waiting',
                 reason=REASON, callers=[], order=order.to_json(), restart=False, explicit_act=False, record_size=True)
    fresh_handoff.save(ship.runtime, case.name, claim)
    refused(case, case.act(), 'a conversation handoff of it is staged')
    assert fresh_handoff.load(ship.runtime, case.name) == claim, 'the staged claim is neither cleared nor bypassed'


@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('fault, words', [
    ('missing handed-on line', 'Handed on'),
    ('missing protected-work line', 'Protected work'),
    ('two-line clearance', 'Handed on'),
    ('unacknowledged work', 'has not acknowledged'),
    ('stale handoff', 'stale'),
    ('second report', 'reports'),
])
def test_every_refresh_check_still_refuses_on_each_request_of_the_one_form(ship, tmux, monkeypatch, form, fault,
                                                                           words):
    case = Case(ship, tmux, monkeypatch)
    order = request(case, form)
    statement = {'missing handed-on line': 'Protected work: none open',
                 'missing protected-work line': 'Handed on: none',
                 'two-line clearance': 'Protected work: finished'}.get(fault, CREW)
    if fault == 'unacknowledged work':
        work = case.store.new('order', case.name, 'captain', 'synthetic work handed on')
        statement = f'Protected work: none open\nHanded on: {work.id} to captain'
    answer(case, order, statement)
    if fault == 'stale handoff':
        last = case.state.completed_turns[-1]
        later = replace(last, index=2, started=case.report.at + timedelta(seconds=5),
                        ended=case.report.at + timedelta(seconds=9))
        case.state = replace(case.state, completed_turns=(last, later))
    if fault == 'second report':
        case.store.new('report', case.name, post.SHIP, f'Handoff: {case.handoff.id}\n{CREW}', re=order.id)
    refused(case, case.act(), words)


@pytest.mark.parametrize('form', FORMS)
def test_a_not_ready_answer_starts_nothing_and_asks_for_a_new_request(ship, tmux, monkeypatch, form):
    case = Case(ship, tmux, monkeypatch)
    order = request(case, form)
    case.order = order
    case.report = case.store.new('report', case.name, post.SHIP, handoff_refresh.NOT_READY, re=order.id)
    refused(case, case.act(), 'a new request is needed')


@pytest.mark.parametrize('form', ['threshold', 'record-size'])
def test_the_ships_request_to_another_seat_is_not_its_request(ship, tmux, monkeypatch, form):
    case = Case(ship, tmux, monkeypatch)
    if form == 'threshold':
        other = case.store.new('order', post.SHIP, 'desk', compaction.threshold_body(), subject=handoff_refresh.SUBJECT)
    else:
        other = record_size_request(case, to='desk')
    assert handoff_refresh.ship_request(other) == form
    answer(case, other)
    refused(case, case.act(), f'is not a request to {case.name}')


@pytest.mark.parametrize('old', ['threshold', 'legacy threshold', 'staged'])
def test_a_request_in_an_earlier_form_keeps_its_own_route_beside_a_new_one(ship, tmux, monkeypatch, old):
    case = Case(ship, tmux, monkeypatch)
    body = {'threshold': compaction.THRESHOLD_BODY, 'legacy threshold': compaction.LEGACY_THRESHOLD_BODY}.get(old)
    if body is not None:
        earlier = case.store.new('order', post.SHIP, case.name, body)
        assert compaction.threshold_form(earlier) and handoff_refresh.ship_request(earlier) is None
        two = 'Handoff: {}\nProtected work: none open'
    else:
        body, subject = fresh_handoff._request_form(REASON, record=False)
        assert subject == fresh_handoff.SUBJECT and fresh_handoff.LATER in body
        earlier = case.store.new('order', post.SHIP, case.name, body, subject=subject)
        two = 'Handoff: {}'
    answer(case, earlier, CREW)
    refused(case, case.act(), 'subject')  # no request of qd refresh, whatever its answer says
    if old != 'staged':
        cleared = case.store.new('report', case.name, post.SHIP, two.format(case.handoff.id), re=earlier.id)
        assert compaction.clearance_handoff(cleared, earlier) == case.handoff.id, 'its two lines on its own routes'
        assert compaction.clearance_handoff(case.report, earlier) is None, 'the one form\'s lines are not its form'
    newer = threshold_request(case)  # the ship's request in the one form, beside the earlier one
    answer(case, newer)
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line(case.name, newer.id), said
