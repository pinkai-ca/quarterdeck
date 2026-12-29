"""One form of request for a crew seat's handoff: its words, how the ship's own two requests are known, the clearance
each threshold request takes on its own routes, and the record-size staged start on the form's three lines.

The ship's threshold and record-size requests are the systems seat's fixed words after an exact lead, known by that
lead's shape and their sender, never by other words in front of the same fixed words. Every other staged request keeps
its own subject, words and one-line report, and so does a request posted before the one form. On the record-size
request the staged start reads the three lines as qd refresh reads them: a one-line report, a statement that hands work
on to a seat that never acknowledged it, and a missing line each leave the seat as it is.

Synthetic words and stand-ins only (test_record_size_refusal's staged seat over a generated record).
"""

from dataclasses import replace

import pytest

from quarterdeck import compaction, fresh_handoff, handoff_refresh, post
from quarterdeck.post_message import Message

from .test_cross_program_failover import running, usage  # noqa: F401
from . import test_record_size_refusal
from .test_record_size_refusal import told
from .test_restart_resume_target import report_body

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

staged = test_record_size_refusal.staged  # the staged record-size seat
FIXED = handoff_refresh.request_text(False)
REASON = 'worker: record 100.8 MiB of its 128.0 MiB read bound. It grew at 2.4 MiB/h over 0.28 h'
CREW = 'Protected work: none open\nHanded on: none'


def order(body, *, sender=post.SHIP, subject=handoff_refresh.SUBJECT, to='worker', re=None):
    return Message(id='ord-synthetic-request', kind='order', sender=sender, to=to, at=post.now(), body=body,
                   re=re, subject=subject)


def report(body, re='ord-synthetic-request'):
    return Message(id='rep-synthetic-report', kind='report', sender='worker', to=post.SHIP, at=post.now(),
                   body=body, re=re)


# -- the words ------------------------------------------------------------------------------------------------------


def test_the_three_writers_ask_in_one_form_with_one_subject_and_the_same_reply_lines():
    threshold = compaction.threshold_body()
    record, subject = fresh_handoff._request_form(REASON, record=True)
    again, again_subject = fresh_handoff._request_form(REASON, record=True, again=True)
    assert subject == again_subject == handoff_refresh.SUBJECT == fresh_handoff.RECORD_SUBJECT
    for body in (threshold, record, again, FIXED):
        assert body.endswith(FIXED), 'the same fixed words, the protected-work rule and the reply lines'
        assert body.count('Handoff: <the id') == 1 and 'Protected work: none open | finished' in body
        assert 'Handed on: none' in body and f"'{handoff_refresh.NOT_READY}'" in body
        assert fresh_handoff.LATER not in body and 'fresh-ready' not in body, 'no second report, no readiness'
    assert threshold == f'{handoff_refresh.THRESHOLD_LEAD} {FIXED}'
    assert record == f'{handoff_refresh.RECORD_SIZE_LEAD} {REASON}. {FIXED}'
    assert again == f'{handoff_refresh.RECORD_SIZE_LEAD} {REASON}. {handoff_refresh.ASKED_AGAIN} {FIXED}'
    assert fresh_handoff.ASKED_AGAIN == handoff_refresh.ASKED_AGAIN


@pytest.mark.parametrize('again', [False, True])
def test_every_other_staged_request_keeps_its_own_subject_words_and_renewal(again):
    body, subject = fresh_handoff._request_form(REASON, record=False, again=again)
    assert subject == fresh_handoff.SUBJECT == 'Prepare a conversation handoff'
    assert body == fresh_handoff._staged_body(REASON, again=again) and fresh_handoff.LATER in body
    assert 'Handoff: HANDOFF_ID' in body and (fresh_handoff.ASKED_AGAIN in body) is again
    assert handoff_refresh.ship_request(order(body, subject=subject)) is None


# -- how the ship's own requests are known --------------------------------------------------------------------------


@pytest.mark.parametrize('body, kind', [
    (compaction.threshold_body(), 'threshold'),
    (fresh_handoff._request_form(REASON, record=True)[0], 'record-size'),
    (fresh_handoff._request_form(REASON, record=True, again=True)[0], 'record-size'),
    (fresh_handoff._request_form('one word', record=True)[0], 'record-size'),
    (FIXED, None),  # a systems seat's words alone, even from the ship
    (f'Please also do this. {FIXED}', None),  # other words before the fixed ones are no lead the ship writes
    (f'{handoff_refresh.THRESHOLD_LEAD} Also this. {FIXED}', None),
    (f'{handoff_refresh.RECORD_SIZE_LEAD} {FIXED}', None),  # a marker with no reason
    (f'{handoff_refresh.RECORD_SIZE_LEAD} a reason\non two lines. {FIXED}', None),
    (f'{handoff_refresh.RECORD_SIZE_LEAD} {REASON}. {FIXED} And more.', None),
    (compaction.THRESHOLD_BODY, None),
    (compaction.LEGACY_THRESHOLD_BODY, None),
    (handoff_refresh.request_text(True, handoff_refresh.THRESHOLD_LEAD), None),  # a person's words
])
def test_the_ships_own_requests_are_known_by_their_exact_shapes_alone(body, kind):
    assert handoff_refresh.ship_request(order(body)) == kind


@pytest.mark.parametrize('change', [dict(sender='systems'), dict(subject=None), dict(subject='something else'),
                                    dict(re='ord-synthetic-systems')])
def test_a_ship_lead_from_another_sender_or_without_its_subject_or_as_a_reply_is_no_ship_request(change):
    assert handoff_refresh.ship_request(order(compaction.threshold_body(), **change)) is None
    assert handoff_refresh.ship_request(order(fresh_handoff._request_form(REASON, record=True)[0], **change)) is None


def test_the_threshold_request_is_known_in_its_one_form_and_in_each_earlier_form():
    assert compaction.threshold_form(order(compaction.threshold_body()))
    assert compaction.threshold_form(order(compaction.THRESHOLD_BODY, subject=None))
    assert compaction.threshold_form(order(compaction.LEGACY_THRESHOLD_BODY, subject=None))
    assert not compaction.threshold_form(order(compaction.threshold_body(), subject=None))
    assert not compaction.threshold_form(order(compaction.THRESHOLD_BODY))
    assert not compaction.threshold_form(order(FIXED))


# -- the statement and the clearance ----------------------------------------------------------------------------------


@pytest.mark.parametrize('body, named', [
    (f'Handoff: ord-a\n{CREW}', 'ord-a'),
    ('Handoff: ord-a\nProtected work: finished\nHanded on: ord-b to seat-a\nHanded on: ord-c to seat-b', 'ord-a'),
    ('Handoff: ord-a', None),
    ('Handoff: ord-a\nProtected work: none open', None),
    ('Handoff: ord-a\nHanded on: none', None),
    ('Handoff: ord-a\nProtected work: maybe\nHanded on: none', None),
    ('Handoff: ord-a\nProtected work: none open\nHanded on: none\nHanded on: ord-b to seat-a', None),
    ('Handoff: ord-a\nProtected work: none open\nHanded on: somebody', None),
    (handoff_refresh.NOT_READY, None),
])
def test_the_crew_statement_is_read_for_its_three_line_form(body, named):
    assert handoff_refresh.crew_statement(body) == named


@pytest.mark.parametrize('body, one_form, earlier', [
    (f'Handoff: ord-a\n{CREW}', 'ord-a', None),
    ('Handoff: ord-a\nProtected work: finished\nHanded on: none', 'ord-a', None),
    ('Handoff: ord-a\nProtected work: none open', 'ord-a', 'ord-a'),  # the two lines on the threshold's own routes
    ('Handoff: ord-a\nProtected work: none open\nHanded on: ord-b to seat-a', None, None),
    ('Handoff: ord-a', None, None),
    (handoff_refresh.NOT_READY, None, None),
])
def test_a_threshold_clearance_is_read_in_its_requests_own_form(body, one_form, earlier):
    new, old = order(compaction.threshold_body()), order(compaction.THRESHOLD_BODY, subject=None)
    assert compaction.clearance_handoff(report(body), new) == one_form
    assert compaction.clearance_handoff(report(body), old) == earlier


@pytest.mark.parametrize('body, one_form, earlier', [
    (f'Handoff: ord-a\n{CREW}', 'ord-a', None),
    ('Handoff: ord-a', None, 'ord-a'),
    ('Handoff: ord-a\nProtected work: none open', None, None),
    (handoff_refresh.NOT_READY, None, None),
])
def test_a_staged_report_names_its_handoff_in_its_orders_own_form(body, one_form, earlier):
    new = order(fresh_handoff._request_form(REASON, record=True)[0], subject=fresh_handoff.RECORD_SUBJECT)
    old = order(fresh_handoff._request_form(REASON, record=False)[0], subject=fresh_handoff.SUBJECT)
    assert fresh_handoff._named(new, report(body)) == one_form
    assert fresh_handoff._named(old, report(body)) == earlier


def test_the_general_refresh_request_is_never_one_of_the_ships_own():
    class Store:
        def __init__(self, messages):
            self.messages = messages

        def for_seat(self, name):
            return self.messages

    launched = type('Launched', (), {'at': '2000-01-01T00:00:00+00:00'})()
    ship_asks = [order(compaction.threshold_body()), order(fresh_handoff._request_form(REASON, record=True)[0])]
    assert handoff_refresh.current_refresh_request(Store(ship_asks), 'worker', launched) is None
    systems = replace(order(FIXED, sender='systems'), id='ord-synthetic-systems')
    assert handoff_refresh.current_refresh_request(Store([systems, *ship_asks]), 'worker', launched) == systems


# -- the record-size staged start on the one form's lines -------------------------------------------------------------


def test_the_record_size_request_is_staged_in_the_one_form_and_starts_on_its_three_lines(staged):
    r = staged
    assert (r.order.subject, handoff_refresh.ship_request(r.order)) == (fresh_handoff.RECORD_SUBJECT, 'record-size')
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'waiting'
    handoff = test_record_size_refusal.reported(r)  # its three lines (report_body)
    assert report_body(r.order, handoff.id).endswith(CREW)
    r.queue['unresolved'] = True  # as test_record_size_refusal's counted start: its queue row does not hold it
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and handoff.body in r.launches[-1][-1]


@pytest.mark.parametrize('fault', ['one line', 'missing line', 'unacknowledged work'])
def test_a_record_size_answer_outside_the_three_lines_or_handing_on_unacknowledged_work_starts_nothing(staged, fault):
    r = staged
    s = r.seat
    r.svc.attempts.close(r.svc.attempts.open(r.order, s.name, s.launched().pane, s.launched().pid,
                                             s.launched().at), 'delivered')
    r.source.begin('Made-up handoff preparation', s.spec.model, 'high')
    handoff = r.svc.store.new('order', s.name, s.name, 'Made-up notes to carry in full', re=r.order.id)
    body = {'one line': f'Handoff: {handoff.id}', 'missing line': f'Handoff: {handoff.id}\nProtected work: none open'}
    if fault == 'unacknowledged work':
        systems = sorted(name for name, spec in s.ship.seats.items() if spec.role == 'systems')[0]  # the fixture's
        work = r.svc.store.new('order', s.name, systems, 'Made-up work handed on')
        body[fault] = f'Handoff: {handoff.id}\nProtected work: none open\nHanded on: {work.id} to {systems}'
    r.svc.store.new('report', s.name, post.SHIP, body[fault], re=r.order.id)
    r.source.end('Synthetic final reply')
    r.queue['unresolved'] = True  # the same reading on which the three lines start it (the test above)
    r.svc.fresh_handoffs()
    assert not r.launches, 'the seat stays as it is'
    if fault == 'unacknowledged work':
        [notice] = told(r)
        assert 'does not count' in notice.body and 'has not acknowledged' in notice.body, notice.body
