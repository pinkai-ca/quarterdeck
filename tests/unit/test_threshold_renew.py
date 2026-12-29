"""After a crew seat's own 'Not ready' on its threshold request, the ship asks again by itself: at the seat's next proved
rest after a later turn, the closed request is replaced once, in the one form, under the compaction pass's own post
admission, and the handoff the seat then reports on the new request counts and starts it fresh. A rest alone (the
answering turn) and a turn alone (still open) ask nothing; a repeated pass, a restarted pass and a publication cut short
never ask twice; only the new request is outstanding and a reply to the replaced one never counts; a staged handoff
stays authoritative; a handoff reported on the request its 'Not ready' closed is no proved clearance and starts nothing,
and the next later turn retires it, so the ship asks anew.

Synthetic records and stand-ins only (test_crew_ready_at_break's crew world).
"""

import pytest

from quarterdeck import compaction, fresh_handoff, handoff_refresh, post
from quarterdeck.ship import ShipError

from . import test_crew_ready_at_break
from .test_crew_ready_at_break import posted, threshold

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
crew = test_crew_ready_at_break.crew  # its crew world, on claude and codex
CREW = 'Protected work: none open\nHanded on: none'


def asks(w):
    return [m for m in w.store.all() if m.sender == post.SHIP and m.to == w.seat.name and m.kind == 'order']


def outstanding(w):
    return [m for m in asks(w) if w.store.is_open(m)]


def not_ready(w, request):
    """The seat's answering turn: protected work open, so no handoff, the one line, and the turn ends."""
    w.source[0].begin('Synthetic answering turn')
    report = posted(w, 'report', post.SHIP, handoff_refresh.NOT_READY, re=request.id)
    w.source[0].finish()
    return report


def later_turn(w, *, end=True):
    w.source[0].begin('Synthetic later work that finishes the protected work')
    if end:
        w.source[0].finish()


def answer(w, request):
    """A turn that posts the handoff and the one form's three lines on REQUEST, then ends."""
    w.source[0].begin('Synthetic turn that answers the request')
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\n{CREW}', re=request.id)
    w.source[0].result()
    w.source[0].finish()
    return hand


def renewed(w, request):
    not_ready(w, request)
    later_turn(w)
    w.svc.compactions()
    [first, again] = asks(w)
    assert first.id == request.id
    return again


def test_not_ready_then_a_rest_after_a_later_turn_asks_again_once_and_the_new_handoff_starts_it(crew):
    w = crew
    request = threshold(w)
    assert request.body == compaction.threshold_body()
    not_ready(w, request)
    w.svc.compactions()
    assert asks(w) == [request] and not w.calls, 'a rest alone, after the answering turn, asks nothing'
    later_turn(w, end=False)
    w.svc.compactions()
    assert asks(w) == [request], 'a turn alone, still open, asks nothing'
    w.source[0].finish()
    w.svc.compactions()
    [first, again] = asks(w)
    assert outstanding(w) == [again], 'only the new request is outstanding: the Not ready closed the old one'
    assert first == request and again.re is None and again.subject == handoff_refresh.SUBJECT
    assert again.body == compaction.threshold_body(again=True) and handoff_refresh.ASKED_AGAIN in again.body
    assert handoff_refresh.ship_request(again) == 'threshold' and compaction.threshold_form(again)
    data = compaction.load(w.runtime, w.seat.name)
    assert compaction._request(w.seat.name, data) == again and data['reason'] == compaction.ASKED_AGAIN_REASON
    assert request.id in data['protocol_requests'] and again.id in data['protocol_requests']
    for _ in range(2):
        w.svc.compactions()
    assert len(asks(w)) == 2, 'one request at a time: nothing asks again until it is answered'
    hand = answer(w, again)
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1], 'the new handoff counts and starts it fresh'
    assert len(asks(w)) == 2


def test_a_reply_to_the_replaced_request_never_counts(crew):
    w = crew
    request = threshold(w)
    again = renewed(w, request)
    old = answer(w, request)  # the closed request answered after all, in a later turn
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['reserved'] != old.id and compaction._request(w.seat.name, data) == again
    assert outstanding(w) == [again]
    # qd refresh takes exactly one report on a request: the old one holds its Not ready and this report, two.
    assert len([m for m in w.store.replies(request) if m.kind == 'report' and m.sender == w.seat.name]) == 2
    assert compaction.clearance_handoff(
        [m for m in w.store.replies(request) if m.kind == 'report'][-1], request) == old.id, (
        'its lines are in form; only the replaced request makes it count for nothing')
    assert len(asks(w)) == 2


def test_a_late_handoff_on_the_closed_request_starts_nothing_and_its_next_later_turn_asks_anew(crew):
    """The 'Not ready' closed the request (its addressee reported on it), so a handoff posted on it later has no
    publication of its delivery hold (delivery_hold.admitting arms none on a closed request, and no earlier
    publication stands to replace): its clearance is not proved posted from its turn and is refused, once, in the
    journal's own words, and nothing starts. Its newest word is that report, not 'Not ready', so it is not asked again
    here; the refused clearance goes stale at the seat's next later turn (refused_then_stale), which retires the
    request, and the next pass asks anew. No permanent wait, and no start on the unproved report."""
    w = crew
    request = threshold(w)
    not_ready(w, request)
    assert not w.store.is_open(request), 'the Not ready closed it'
    hand = answer(w, request)
    w.svc.compactions()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data['ready'] is None and data['attestation'] is None, 'no start on an unproved report'
    assert data['reserved'] == hand.id and data['clearance']['handoff'] == hand.id
    assert data['break']['outcome'] == 'refused' and data['break']['request'] == request.id, data['break']
    assert asks(w) == [request], 'its newest word is a handoff report: not asked again for a Not ready'
    w.svc.compactions()
    assert not w.calls and asks(w) == [request], 'decided once; nothing repeats'
    later_turn(w)
    w.svc.compactions()  # its refused clearance is stale: released and its request retired
    data = compaction.load(w.runtime, w.seat.name)
    assert data['request'] is None and hand.id in data['used']
    w.svc.compactions()  # the next pass asks anew
    [first, anew] = asks(w)
    assert first == request and anew.body == compaction.threshold_body() and outstanding(w) == [anew]
    assert not w.calls


def test_a_staged_handoff_stays_authoritative_and_asks_nothing(crew, monkeypatch):
    w = crew
    request = threshold(w)
    not_ready(w, request)
    later_turn(w)
    monkeypatch.setattr(fresh_handoff, 'active', lambda runtime, name: {'phase': 'waiting'})
    w.svc.compactions()
    assert asks(w) == [request], 'a staged handoff holds it'

    def unreadable(runtime, name):
        raise ShipError('synthetic unreadable staged state')
    monkeypatch.setattr(fresh_handoff, 'active', unreadable)
    w.svc.compactions()
    assert asks(w) == [request], 'a staged state that cannot be read holds it too'


def test_a_restarted_pass_and_a_publication_cut_short_never_ask_twice(crew, monkeypatch):
    w = crew
    request = threshold(w)
    not_ready(w, request)
    later_turn(w)
    real = compaction.publish
    cut = {'once': True}

    def publish(runtime, intent, **kwargs):
        if compaction.decode(intent).body == compaction.threshold_body(again=True) and cut.pop('once', False):
            raise OSError('synthetic cut before the post is written')
        return real(runtime, intent, **kwargs)
    monkeypatch.setattr(compaction, 'publish', publish)
    w.svc.compactions()  # the new request is saved in the journal, its post not yet written
    data = compaction.load(w.runtime, w.seat.name)
    saved = compaction.decode(data['request'])
    assert saved.id != request.id and saved.body == compaction.threshold_body(again=True)
    for _ in range(3):  # the next passes, as a restarted service runs them: the saved request, published once
        compaction.tick(w.seat)
    assert [m.id for m in asks(w)] == [request.id, saved.id]
    assert [m.id for m in outstanding(w)] == [saved.id], 'across recovery only the new request is outstanding'
    assert compaction._request(w.seat.name, compaction.load(w.runtime, w.seat.name)).id == saved.id
