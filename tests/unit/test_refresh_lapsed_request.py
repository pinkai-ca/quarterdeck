"""A lapsed compaction reservation gives way to its systems seat's newer request, on generated cases only.

The sequence: the ship's threshold request is reserved by a handoff whose delivery hold then expires with no start
taking it, and a later turn follows. Systems then asks in the ship's one form (handoff_refresh.SUBJECT and
request_text), and the seat answers in one turn with its handoff and its one clean three-line report to ship. When the
newer handoff is posted, before its own hold can replace the older one, the older hold's exact proof is bound as a
candidate; at the exact end of the turn, on that one clean answer, the candidate is committed and the older reservation
kept whole as lapsed. That committed displacement is the counted turn: the ship's own start and qd fresh go ahead on the
newer handoff over an unresolved queue row, with no override, and once.

Nothing is displaced without that proof: a hold still running or taken, a reservation whose hold proof cannot be read
or was replaced before it could be bound, another issuer, a request superseded or used, or a later turn. Canonical
answers without a displacement keep their behaviour. fresh-ready arms nothing on a systems request and adds no report;
on one in another form it names qd refresh SEAT --request-text and its issuing systems seat is woken once.
"""

from dataclasses import replace
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, delivery_hold, end_proof, handoff_refresh, post, request_queue, requested_start
from quarterdeck.harness.claude_admission import GROUPED_HOLD
from quarterdeck.ship import ShipError

from . import test_restart_input_proof as rip
from .test_codex_background_177 import framed
from .test_crew_ready_at_break import answered, asked, crew, filed, posted, threshold, to_ship  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

QUEUE = dict(queue_error='Synthetic queue row')


def queue_row(seat, monkeypatch, changes=QUEUE):
    """An unresolved queue row in the program's record (CHANGES), read by all three of its readers: the state, the
    compaction reading and the one reading (read) the counted act's checks take."""
    harness = seat.harness
    state, compactions, read = harness.state, harness.compactions, harness.read
    monkeypatch.setattr(harness, 'state', lambda path: replace(state(path), **changes))

    def observe(path):
        found = compactions(path)
        return replace(found, state=replace(found.state, **changes))

    def whole(path):
        found, turns = read(path)
        return replace(found, **changes), turns

    monkeypatch.setattr(harness, 'compactions', observe)
    monkeypatch.setattr(harness, 'read', whole)


def per_check(seat, monkeypatch):
    """Each call of handoff_refresh.check, in order, with its own OWN (None at the service's preflight of a counted
    request and at the act's first check, the request at the act's own recheck and at the explicit start's pre-stop
    check), the queue each record read inside that very call saw, and
    the waiting-input treatment each later-input read inside it received. Wrapped after queue_row."""
    from quarterdeck.harness import after_turn
    calls, open_ = [], []
    check, later_input, later_work, read = (handoff_refresh.check, handoff_refresh._later_input, after_turn.later_work,
                                            seat.harness.read)

    def checking(*args, own=None, **kwargs):
        call = dict(own=own, reads=[], lifts=[])
        calls.append(call)
        open_.append(call)
        try:
            return check(*args, own=own, **kwargs)
        finally:
            open_.pop()

    def reading(path):
        found = read(path)
        if open_:
            open_[-1]['reads'].append(found[0].queue_error)
        return found

    def input_read(*args, waiting_input_lifted=False, **kwargs):
        if open_:
            open_[-1]['lifts'].append(waiting_input_lifted)
        return later_input(*args, waiting_input_lifted=waiting_input_lifted, **kwargs)

    def work_read(*args, waiting_input_lifted=False, **kwargs):
        if open_:
            open_[-1]['lifts'].append(waiting_input_lifted)
        return later_work(*args, waiting_input_lifted=waiting_input_lifted, **kwargs)
    monkeypatch.setattr(handoff_refresh, 'check', checking)
    monkeypatch.setattr(seat.harness, 'read', reading)
    monkeypatch.setattr(handoff_refresh, '_later_input', input_read)
    monkeypatch.setattr(after_turn, 'later_work', work_read)
    return calls


def carriage_seen(w, monkeypatch, hand, first, request):
    """Diagnostics only, observational: on the seat whose launch previews its carriage, the facts at that preview, as
    true or false. Immediately before the existing preview: the handoff bound to the seat, whether HAND and REQUEST are
    open, and whether HAND is in the refused set (refusal.excluded, read only). Immediately after it returns: HAND's and
    FIRST's exact membership, by id, in the very list it returned, what it typed whole, and whether an index row lists
    HAND. A preview that raises keeps the facts taken before it, marked raised, and the error goes on unchanged. The
    planned opening that first_message returns is noted apart, by HAND's short id, as the opening formats it. Nothing
    is previewed a second time and nothing returned is changed."""
    from quarterdeck import refusal
    seen, preview, opening = [], w.seat.carriage_preview, w.seat.first_message

    def recorded(*args, **kwargs):
        bound = getattr(w.seat, 'bound_handoff', None)
        try:
            refused = hand.id in refusal.excluded(w.runtime, w.seat.name)
        except Exception:
            refused = None
        facts = dict(bound_hand=bound == hand.id, bound_first=bound == first.id, bound_none=bound is None,
                     hand_open=w.svc.store.is_open(hand), request_open=w.svc.store.is_open(request),
                     hand_refused=refused is True, refused_unreadable=refused is None, raised=True, returned=False)
        seen.append(facts)
        carriage = preview(*args, **kwargs)
        ids = [message.id for message in carriage.carried]
        members = {m for row in carriage.rows for m in (row.id, *row.active)}
        facts.update(raised=False, returned=True, hand_returned=hand.id in ids, first_returned=first.id in ids,
                     typed_hand=carriage.text == post.typed([hand], whole=True),
                     typed_first=carriage.text == post.typed([first], whole=True), typed_none=carriage.text is None,
                     hand_indexed=hand.id in members)
        return carriage

    def planned(*args, **kwargs):
        start, text = len(seen), None
        try:
            text, carried = opening(*args, **kwargs)
        finally:
            for facts in seen[start:]:  # the previews this launch's own first_message made, raised or not
                facts.update(via_opening=True, opening_names_hand=text is not None and hand.short in text)
        return text, carried
    monkeypatch.setattr(w.seat, 'carriage_preview', recorded)
    monkeypatch.setattr(w.seat, 'first_message', planned)
    return seen


def carried_why(w, seen, hand, first, request):
    """Diagnostics only, read in a failing assertion's message: the facts taken at the last preview the launch's own
    first_message made (carriage_seen), apart from the stand-in's saved observation (its last carried list, by id),
    and whether this very use (REQUEST, HAND) was saved done. True or false facts and counts alone, with no
    identifier or text."""
    saved = [message.id for message in w.carried[-1]] if w.carried else []
    uses = [use for use in handoff_refresh.records(w.runtime) if use['order'] == request.id]
    launched = [facts for facts in seen if facts.get('via_opening')]
    return dict(previews=len(seen), launch_previews=len(launched), at_preview=dict(launched[-1]) if launched else None,
                observed_hand=hand.id in saved, observed_first=first.id in saved,
                use_saved=bool(uses), use_done=any(use['handoff'] == hand.id and use['phase'] == 'done' for use in uses))


def lifted_with_the_queue(calls, order, kinds):
    """KINDS names each check in order ('preflight', 'first', 'recheck', 'pre-stop'): the service's own check of a
    counted relaunch request before it runs the act (Service, handoff_refresh.check with no OWN) and the act's first
    check with no OWN, the others with the request; each read the queue row at its own record read and lifted waiting
    input at its own later-input read."""
    assert [call['own'] for call in calls] == [
        None if kind in ('preflight', 'first') else order.id for kind in kinds], calls
    for kind, call in zip(kinds, calls):
        assert call['reads'] and all(call['reads']), (kind, call)
        assert call['lifts'] and all(call['lifts']), (kind, call)


# --- the ship's own start, through the real service pass ---------------------------------------------------------

def reserved(w):
    """The ship's threshold request, delivered and witnessed: its timed attempt opened, its delivered words taken as the
    native input of the seat's next turn, the attempt closed delivered. In that turn the seat posts its handoff, which
    reserves it, and the turn ends. The request is then no longer undelivered."""
    request = threshold(w)
    attempts, launched = post.Attempts(w.runtime), w.seat.launched()
    w.source[0].finish()
    attempt = attempts.open(request, w.seat.name, launched.pane, launched.pid, launched.at)
    w.source[0].begin(post.delivered_forms(request)[0])
    attempts.close(attempt, 'delivered')
    w.source[0].call()
    first = posted(w, 'order', w.seat.name, 'Synthetic first handoff', re=request.id)
    w.source[0].result()
    w.source[0].finish()
    data = compaction.load(w.runtime, w.seat.name)
    assert data['reserved'] == first.id and data['ready'] is None
    assert request.id not in {m.id for m in post.Attempts(w.runtime).undelivered(w.store, w.seat.name)}
    return request, first


def expire(w, *, taken=False):
    """The service's own end of the elapsed window (_expire_locked, as settle_expiry calls it under the seat's post), at
    a moment past its deadline (one more HOLD once taken). The record's clock is left alone, so later turns read true."""
    if taken:
        assert delivery_hold.take_over(w.runtime, w.store, w.seat.name, now=post.now()) is not None
    with post.admission(w.runtime, w.seat.name):
        held = delivery_hold.load(w.runtime, w.seat.name)
        delivery_hold._expire_locked(w.runtime, w.seat.name, held,
                                     now=delivery_hold._deadline(held) + timedelta(seconds=1))
    held = delivery_hold.load(w.runtime, w.seat.name)
    assert held['state'] == 'expired' and bool(held.get('started')) is taken


def later_turn(w):
    w.source[0].begin('Synthetic later work')
    w.source[0].finish()


def request_turn(w, **kwargs):
    """Systems' newer request as the input of a new turn, the one its answer is then posted in: main's own lifecycle
    for a request after a closed turn (test_crew_ready_at_break's 'Synthetic next request'). Without it the answer's
    rows follow a closed turn with no input of their own, and no turn of the record holds them."""
    w.source[0].begin('Synthetic newer request')
    return asked(w, **kwargs)


def lapsed(w, monkeypatch, case='lapsed', *, queued=True):
    """The timing, generated: the reservation, its hold's end, a later turn; then Systems' request answered in one
    turn; then the unresolved queue row (QUEUED). CASE varies one fact. 'pre-change': the newer handoff's post kept no
    candidate, as a post before this rule could not, while the older hold it replaced is gone."""
    request, first = reserved(w)
    if case == 'unproved':
        delivery_hold.path(w.runtime, w.seat.name).unlink()  # replaced before any proof was kept: none on record
    elif case == 'unreadable':
        delivery_hold.path(w.runtime, w.seat.name).write_text('{')
    elif case != 'live':
        expire(w, taken=case == 'taken')
    later_turn(w)
    newer = request_turn(w, sender='desk' if case == 'wrong issuer' else 'systems')
    if case == 'used':
        handoff_refresh._save(w.runtime, dict(version=1, seat=w.seat.name, order=newer.id, handoff=first.id,
                                              phase='refused', at=post.now().isoformat(), launch=None,
                                              why='requested'))
    hand, report = answered(w, newer)
    if case == 'pre-change':
        with post.admission(w.runtime, w.seat.name):
            data = compaction.load(w.runtime, w.seat.name)
            data.pop('lapse')
            compaction.save(w.runtime, w.seat.name, data)
    if case == 'superseded':
        asked(w)
    w.source[0].finish()
    if case == 'later turn':
        later_turn(w)
    if queued:
        queue_row(w.seat, monkeypatch)
    return request, first, newer, hand, report


def test_the_lapsed_reservation_s_proof_is_bound_before_the_newer_hold_replaces_it(crew, monkeypatch):
    w = crew
    request, first, newer, hand, report = lapsed(w, monkeypatch)
    data = compaction.load(w.runtime, w.seat.name)
    lapse = data['lapse']
    assert (lapse['request'], lapse['handoff'], lapse['word']) == (newer.id, hand.id, None)
    assert lapse['prior'] == dict(request=request.to_json(), reserved=first.id,
                                  handoff_digest=compaction.digest(first.to_json()))
    assert (lapse['hold']['request'], lapse['hold']['handoff'], lapse['hold']['state'], lapse['hold']['started']) == (
        request.id, first.id, 'expired', False)
    held = delivery_hold.load(w.runtime, w.seat.name)
    assert (held['owner'], held['request'], held['handoff']) == ('refresh', newer.id, hand.id), 'the older hold is gone'
    assert (data['request'], data['reserved'], data.get('displaced')) == (request.to_json(), first.id, None), \
        'a candidate releases nothing'
    assert first.id not in data['used']


def test_the_ship_starts_the_newer_handoff_once_over_the_queue_row(crew, monkeypatch):
    w = crew
    request, first, newer, hand, report = lapsed(w, monkeypatch)
    monkeypatch.setattr(end_proof, 'require', lambda *a: pytest.fail('the input proof ran on the counted answer'))
    w.svc.requested_starts()
    data = compaction.load(w.runtime, w.seat.name)
    assert data['displaced'] == newer.id and 'lapse' not in data
    [kept] = data['lapsed']
    assert (kept['request'], kept['reserved'], kept['by'], kept['hold']['state']) == (
        request.to_json(), first.id, newer.id, 'expired')
    assert first.id in data['used'], 'the lapsed handoff is spent'
    [item] = filed(w)
    assert (item['order'], item['handoff'], item['report']) == (newer.id, hand.id, report.id)
    calls = per_check(w.seat, monkeypatch)
    seen = carriage_seen(w, monkeypatch, hand, first, newer)
    w.svc.requests()
    assert w.calls == ['down', 'fresh']
    lifted_with_the_queue(calls, newer, ['first', 'recheck'])  # the automatic act, each check over the queue row
    # Once means typed whole, and one start. The newer handoff is the one bound and typed whole; the spent one is not
    # typed. It stays open and listed in the index until the fresh seat reports on it, since only its addressee's
    # report closes an order, and the journal keeps it spent (above).
    why = carried_why(w, seen, hand, first, newer)
    at = why['at_preview'] or {}
    assert hand in w.carried[-1] and at.get('bound_hand') and at.get('typed_hand') and not at.get('typed_first'), (
        'the newer handoff is the one typed whole', json.dumps(why, sort_keys=True))
    [use] = [use for use in handoff_refresh.records(w.runtime) if use['order'] == newer.id]
    assert (use['phase'], use['handoff']) == ('done', hand.id)
    for _ in range(2):
        w.svc.requested_starts()
        w.svc.requests()
    assert w.calls == ['down', 'fresh'], 'never a second start'
    assert not any(use['handoff'] == first.id for use in handoff_refresh.records(w.runtime))
    w.svc.compactions()  # the proved fresh successor's first observation
    data = compaction.load(w.runtime, w.seat.name)
    assert data['lapsed'] == [kept] and data.get('displaced') is None and data['request'] is None


def split_row(seat, monkeypatch, original, later):
    """The decision's original reading (the compaction reading) with ORIGINAL as its queue error, and every later
    reading (the state the idle proof takes and the one reading the act's checks take) with LATER."""
    harness = seat.harness
    state, compactions, read = harness.state, harness.compactions, harness.read
    monkeypatch.setattr(harness, 'state', lambda path: replace(state(path), queue_error=later))

    def observe(path):
        found = compactions(path)
        return replace(found, state=replace(found.state, queue_error=original))

    def whole(path):
        found, turns = read(path)
        return replace(found, queue_error=later), turns

    monkeypatch.setattr(harness, 'compactions', observe)
    monkeypatch.setattr(harness, 'read', whole)


ROW, COMPOSITE = QUEUE['queue_error'], f"{QUEUE['queue_error']} + {GROUPED_HOLD}"


@pytest.mark.parametrize('original,later', [(GROUPED_HOLD, GROUPED_HOLD), (COMPOSITE, COMPOSITE),
                                            (GROUPED_HOLD, ROW), (COMPOSITE, ROW),
                                            (ROW, GROUPED_HOLD), (ROW, COMPOSITE)])
def test_a_grouped_restart_unread_holds_the_displaced_act(crew, monkeypatch, original, later):
    """The displaced answer lifts its queue row as the threshold's counted turn does, but never a grouped restart
    unread, which is not waiting input, wherever it is read: in the decision's original reading (requested_start.hold,
    before arm_uncertainty) whatever a later one says, and in the later idle proof (compaction.counted_idle) whatever
    the original said. Nothing is filed and nothing starts."""
    w = crew
    lapsed(w, monkeypatch, queued=False)
    split_row(w.seat, monkeypatch, original, later)
    w.svc.requested_starts()
    assert filed(w) == []
    assert (requested_start.load(w.runtime, w.seat.name).get('decided') or {}).get('outcome') != 'filed'
    w.svc.requests()
    assert w.calls == []


def test_genuine_later_work_still_refuses_the_displaced_act(crew, monkeypatch):
    """The lift is the waiting input alone: a later turn between the filing and the act still refuses it."""
    w = crew
    lapsed(w, monkeypatch)
    w.svc.requested_starts()
    assert len(filed(w)) == 1 and compaction.load(w.runtime, w.seat.name)['displaced']
    later_turn(w)
    w.svc.requests()
    assert not w.calls


def test_an_unrelated_use_still_holds_the_displaced_act(crew, monkeypatch):
    """Only the act's own decision and use are its own: an unsettled start of another request still holds it."""
    w = crew
    lapsed(w, monkeypatch)
    w.svc.requested_starts()
    handoff_refresh._save(w.runtime, dict(version=1, seat=w.seat.name, order='ord-20300101-0000-systems-0ther0',
                                          handoff='ord-20300101-0000-worker-0ther0', phase='starting',
                                          at=post.now().isoformat(), launch=compaction.launch_key(w.seat),
                                          why='requested'))
    w.svc.requests()
    assert not w.calls


TOLD = {'live': compaction.LAPSE_LIVE, 'taken': compaction.LAPSE_TAKEN, 'unproved': compaction.LAPSE_UNPROVED,
        'unreadable': compaction.LAPSE_UNREADABLE, 'pre-change': compaction.LAPSE_UNPROVED,
        'later turn': requested_start.NOT_LAST}


@pytest.mark.parametrize('case', ['live', 'taken', 'unproved', 'unreadable', 'pre-change', 'wrong issuer',
                                  'superseded', 'used', 'later turn'])
@pytest.mark.parametrize('queued', [True, False])
def test_nothing_is_displaced_without_its_proof(crew, monkeypatch, case, queued):
    """Neither reservation is released; the issuer is told the specific reason once, whatever the queue reads, and an
    unreadable older hold is told as itself, never as the newer handoff's missing publication."""
    w = crew
    request, first, newer, hand, report = lapsed(w, monkeypatch, case, queued=queued)
    for _ in range(2):
        w.svc.requested_starts()
        w.svc.requests()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and filed(w) == [], case
    assert data.get('displaced') is None and not data.get('lapsed'), case
    assert compaction._request(w.seat.name, data) == request, "the older request stays the journal's own"
    assert data['reserved'] == first.id and first.id not in data['used'], 'the older reservation is not released'
    lapse = data.get('lapse')
    if case in ('live', 'taken', 'unproved', 'unreadable'):
        assert lapse['hold'] is None and lapse['word'] == TOLD[case]
    elif case in ('wrong issuer', 'pre-change'):
        assert lapse is None
    told = to_ship(w)
    if case in TOLD:
        [one] = told
        assert TOLD[case] in one.body and newer.id in one.body, (case, one.body)
    else:
        assert told == [], case  # another issuer, a superseded or a used request: the ship decides nothing here


def test_a_pre_change_reservation_is_told_once_across_a_restart(crew, monkeypatch):
    """No candidate on file, the older hold already replaced, and a clear queue: unproved, told once by the first pass
    and never again by a service built anew."""
    from quarterdeck.service import Service
    w = crew
    lapsed(w, monkeypatch, 'pre-change', queued=False)
    again = Service(w.svc.ship, w.svc.tmux)
    monkeypatch.setattr(again, 'resolved_seats', lambda: [w.seat])
    monkeypatch.setattr(again, 'seat', lambda _name: w.seat)
    monkeypatch.setattr(again, 'systems_recipients', lambda _seat: ['systems'])
    try:
        w.svc.requested_starts()
        for _ in range(2):
            again.requested_starts()
            again.requests()
    finally:
        again.ledger.close()
    [told] = to_ship(w)
    assert compaction.LAPSE_UNPROVED in told.body and not w.calls


def test_a_canonical_answer_without_a_displacement_keeps_its_refusal_and_loses_its_evidence(crew, monkeypatch):
    """No reservation at all: the queue row still refuses the ship's own start, as before, and the refusal ends the
    request's own hold as cancelled, which is then no publication evidence for any selection."""
    w = crew
    threshold(w)
    newer = asked(w)
    hand, _ = answered(w, newer)
    w.source[0].finish()
    queue_row(w.seat, monkeypatch)
    w.svc.requested_starts()
    assert not w.calls and filed(w) == []
    [told] = to_ship(w)
    assert compaction.ARM_UNCERTAINTIES[0] in told.body
    held = delivery_hold.load(w.runtime, w.seat.name)
    assert (held['handoff'], held['state']) == (hand.id, 'cancelled')
    assert delivery_hold.publication(held, hand.id) is None
    candidate, why = handoff_refresh._explicit_handoff(w.seat, w.store, expected=None, own=None)
    assert candidate is None and 'exact posting proof' in why


def test_a_restart_between_the_post_and_the_pass_keeps_the_bound_proof(crew, monkeypatch):
    """Everything is on file: a service built anew finds the candidate as it was bound and commits it the same way."""
    from quarterdeck.service import Service
    w = crew
    request, first, newer, hand, _ = lapsed(w, monkeypatch)
    bound = compaction.load(w.runtime, w.seat.name)['lapse']
    again = Service(w.svc.ship, w.svc.tmux)
    monkeypatch.setattr(again, 'resolved_seats', lambda: [w.seat])
    monkeypatch.setattr(again, 'seat', lambda _name: w.seat)
    monkeypatch.setattr(again, 'systems_recipients', lambda _seat: ['systems'])
    try:
        assert compaction.load(w.runtime, w.seat.name)['lapse'] == bound
        again.requested_starts()
        data = compaction.load(w.runtime, w.seat.name)
        assert data['displaced'] == newer.id and data['lapsed'][0]['hold'] == bound['hold']
    finally:
        again.ledger.close()


# --- fresh-ready on a systems request -------------------------------------------------------------------------------

def ready(w, request, handoff):
    with pytest.raises(ShipError) as refused:
        compaction.prepare_ready(w.seat, request.id, handoff.id)
    return str(refused.value)


def reports_of(w, request):
    return [m for m in w.store.replies(request) if m.kind == 'report' and m.sender == w.seat.name]


@pytest.mark.parametrize('form', ['subject', 'words', 'both, cleared to systems'])
def test_fresh_ready_on_another_form_names_the_one_form_and_wakes_its_issuer_once(crew, form):
    w = crew
    threshold(w)
    request = asked(w, subject=handoff_refresh.SUBJECT if form == 'words' else 'Synthetic other subject',
                    body='Synthetic other request words' if form != 'subject' else None)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    if form.endswith('systems'):
        posted(w, 'report', 'systems', f'Handoff: {hand.id}\nProtected work: none open', re=request.id)
    before = reports_of(w, request)
    for _ in range(2):
        words = ready(w, request, hand)
        assert words == compaction.SYSTEMS_CUSTOM.format(request=request.id, handoff=hand.id, seat=w.seat.name,
                                                          issuer='systems', subject=handoff_refresh.SUBJECT)
        assert f'qd refresh {w.seat.name} --request-text' in words
    assert reports_of(w, request) == before, 'no report is added'
    data = compaction.load(w.runtime, w.seat.name)
    assert data['ready'] is None and data['attestation'] is None
    w.source[0].result()
    w.source[0].finish()
    for _ in range(3):
        w.svc.compactions()
        w.svc.requested_starts()  # another form is never the ship's own start's: no second wake on its channel
    [told] = to_ship(w)
    assert f'qd refresh {w.seat.name} --request-text' in told.body and hand.id in told.body
    assert 'Synthetic other' not in told.body, 'none of its own words are quoted'


@pytest.mark.parametrize('case', ['another sender', 'unlinked handoff'])
def test_fresh_ready_keeps_its_refusal_for_any_other_pair(crew, case):
    w = crew
    threshold(w)
    request = asked(w, sender='desk' if case == 'another sender' else 'systems', subject='Synthetic other subject',
                    body='Synthetic other request words')
    other = asked(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff',
                  re=other.id if case == 'unlinked handoff' else request.id)
    words = ready(w, request, hand)
    assert words == 'readiness needs the current reserved open self-handoff and request'
    w.source[0].result()
    w.source[0].finish()
    for _ in range(2):
        w.svc.compactions()
    assert to_ship(w) == []


def test_fresh_ready_on_the_one_form_says_where_its_answer_stands_and_adds_nothing(crew):
    w = crew
    request, first = reserved(w)
    expire(w)
    later_turn(w)
    newer = request_turn(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=newer.id)
    words = dict(request=newer.id, handoff=hand.id, seat=w.seat.name, issuer='systems',
                 subject=handoff_refresh.SUBJECT)
    assert ready(w, newer, hand) == compaction.SYSTEMS_BEFORE.format(**words), 'before its report'
    report = posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: none open\nHanded on: none',
                    re=newer.id)
    w.source[0].result()
    assert ready(w, newer, hand) == compaction.SYSTEMS_OPEN.format(report=report.id, **words), 'its turn still open'
    assert compaction.load(w.runtime, w.seat.name).get('displaced') is None
    w.source[0].finish()
    assert ready(w, newer, hand) == compaction.SYSTEMS_ENDED.format(report=report.id, **words), 'proved, turn ended'
    data = compaction.load(w.runtime, w.seat.name)
    assert data['displaced'] == newer.id and data['lapsed'][0]['reserved'] == first.id, 'committed, not stranded'
    assert data['ready'] is None and data['attestation'] is None
    assert reports_of(w, newer) == [report], 'never a second report'
    # A repeat in another open turn after the commit: never the ship-only readiness, never an attestation report.
    w.source[0].begin('Synthetic next turn')
    assert ready(w, newer, hand) == compaction.SYSTEMS_OPEN.format(report=report.id, **words)
    data = compaction.load(w.runtime, w.seat.name)
    assert data['ready'] is None and data['attestation'] is None and data['intents'] == []
    assert reports_of(w, newer) == [report]
    attestation = w.store.prepare('report', w.seat.name, 'systems',
                                  compaction.ATTESTATION_BODY.format(request=newer.id, handoff=hand.id), re=newer.id)
    assert compaction.refusal(w.seat.name, data, newer) == 'a systems request is never published from the journal'
    assert compaction.refusal(w.seat.name, data, attestation) is not None, 'nor an attestation on it, after a restart'
    assert compaction.refusal(w.seat.name, data, hand) is None, "the seat's own handoff stays its own"
    assert delivery_hold._compaction_request(w.runtime, w.seat.name) is None, 'never a ship publication'
    w.source[0].finish()
    assert ready(w, newer, hand) == compaction.SYSTEMS_REFUSED.format(why=requested_start.NOT_LAST, **words)


@pytest.mark.parametrize('case', ['no handed-on line', 'two reports', 'later turn'])
def test_fresh_ready_never_says_ready_for_an_answer_that_does_not_count(crew, case):
    w = crew
    reserved(w)
    expire(w)
    later_turn(w)
    newer = request_turn(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=newer.id)
    lines = 'Protected work: none open' + ('' if case == 'no handed-on line' else '\nHanded on: none')
    posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\n{lines}', re=newer.id)
    if case == 'two reports':
        posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: finished\nHanded on: none', re=newer.id)
    w.source[0].result()
    w.source[0].finish()
    if case == 'later turn':
        later_turn(w)
    words = ready(w, newer, hand)
    why = {'no handed-on line': requested_start.NOT_CLEAN, 'two reports': requested_start.DUPLICATE,
           'later turn': requested_start.NOT_LAST}[case]
    assert words.startswith(f'request {newer.id}: its answer does not count ({why})')
    assert 'counts:' not in words
    assert compaction.load(w.runtime, w.seat.name).get('displaced') is None


# --- qd down and qd fresh, on the stand-in program ---------------------------------------------------------------

SYSTEMS = '''[seats.systems]
session="crew"
role="systems"
harness="{harness}"
model="synthetic-model"
pool="only"
'''


@pytest.fixture
def seat(tmp_path, monkeypatch):
    """A crew seat set for refresh and for its compaction threshold, on a ship whose file names a systems seat: main's
    measured Codex 0.177.1 stand-in at rest (test_counted_stop_recovery.codex), whose record proves each turn's own end
    to the compaction reading the one rule's proof takes."""
    original = rip.ship_with

    def ship_with_systems(path, harness, provider, **options):
        original(path, harness, provider, **options)
        (path / 'ship.toml').write_text((path / 'ship.toml').read_text() + SYSTEMS.format(harness=harness))
        return rip.load(path)

    monkeypatch.setattr(rip, 'ship_with', ship_with_systems)
    r = rip.stand_in(tmp_path, monkeypatch, harness='codex', version='0.177.1', refresh=True, threshold=True)
    r.live['text'] = framed()
    monkeypatch.setattr(delivery_hold, '_seat', lambda *a: r.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda *a: r.seat)
    monkeypatch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
    return r


def ship_request(r):
    """The ship's threshold request by main's own lifecycle (test_counted_stop_recovery.counted): two compactions in
    the record, then the journal's own tick."""
    for i in range(2):
        r.source.line('compacted', {'message': f'Synthetic checkpoint {i}'})
    compaction.tick(r.seat)
    return compaction.decode(compaction.load(r.ship.runtime, 'worker')['request'])


def handed(r, store, order, body=None):
    """The seat's handoff on ORDER and, with BODY, its report to ship, posted in one turn through the post's own path."""
    r.source.begin('Generated handoff posting turn', 'synthetic-model', 'high')
    handoff = store.prepare('order', 'worker', 'worker', 'Generated handoff', re=order.id)
    assert delivery_hold.prove(r.ship, handoff) is not None
    store.write(handoff)
    if body is not None:
        report = store.prepare('report', 'worker', post.SHIP, body.format(handoff=handoff.id), re=order.id)
        delivery_hold.prove(r.ship, report)
        store.write(report)
    r.source.end('Generated reply')
    return handoff


def stand_in_lapsed(r):
    """The lapsed sequence on the stand-in program: (newer request, first handoff, second handoff)."""
    runtime, store = r.ship.runtime, post.Store(r.ship.runtime)
    old = ship_request(r)
    first = handed(r, store, old)
    with post.admission(runtime, 'worker'):
        held = delivery_hold.load(runtime, 'worker')
        delivery_hold._expire_locked(runtime, 'worker', held,
                                     now=delivery_hold._moment(held['until']) + timedelta(seconds=1))
    r.source.begin('Generated later turn', 'synthetic-model', 'high')
    r.source.end('Generated later reply')
    newer = store.new('order', 'systems', 'worker', handoff_refresh.request_text(False),
                      subject=handoff_refresh.SUBJECT)
    second = handed(r, store, newer, 'Handoff: {handoff}\nProtected work: none open\nHanded on: none')
    return newer, first, second


def test_qd_down_says_fresh_replaces_it_and_qd_fresh_goes_ahead_on_the_newer_handoff(seat, monkeypatch):
    r = seat
    runtime, store = r.ship.runtime, post.Store(r.ship.runtime)
    old = ship_request(r)
    first = handed(r, store, old)
    assert compaction.load(runtime, 'worker')['reserved'] == first.id
    with post.admission(runtime, 'worker'):
        held = delivery_hold.load(runtime, 'worker')
        delivery_hold._expire_locked(runtime, 'worker', held,
                                     now=delivery_hold._moment(held['until']) + timedelta(seconds=1))
    r.source.begin('Generated later turn', 'synthetic-model', 'high')
    r.source.end('Generated later reply')
    newer = store.new('order', 'systems', 'worker', handoff_refresh.request_text(False),
                      subject=handoff_refresh.SUBJECT)
    second = handed(r, store, newer, 'Handoff: {handoff}\nProtected work: none open\nHanded on: none')
    assert compaction.load(runtime, 'worker')['lapse']['handoff'] == second.id
    queue_row(r.seat, monkeypatch)
    monkeypatch.setattr(end_proof, 'require', lambda *a: pytest.fail('the input proof ran on a counting handoff'))
    assert r.seat._fresh_verdict() is None, 'qd fresh would go ahead on a proof that would commit whole'
    assert 'qd fresh worker replaces it on that proof.' in r.seat._down_refusal(None), 'the down itself still refuses'
    direct = SimpleNamespace(request=None, handoff=second.id, counted_record=None, direct=True)
    _, unsaved = handoff_refresh.first_check(SimpleNamespace(runtime=runtime), r.seat, 'worker', newer.id, store,
                                             acting=direct)
    assert unsaved is not None and compaction.LAPSE_NOT_COMMITTED in unsaved, 'a real check counts no unsaved proof'
    assert compaction.load(runtime, 'worker').get('displaced') is None, 'the verdict wrote nothing'
    assert not r.live['killed'] and not r.launches
    calls = per_check(r.seat, monkeypatch)
    proof = rip.direct_fresh(r)()
    # qd fresh files a counted request: the service checks it before the act (preflight), then the act's own first
    # check and recheck, and the explicit start's pre-stop check. qd down's projected verdict above ran before these
    # were counted, and wrote nothing.
    lifted_with_the_queue(calls, newer, ['preflight', 'first', 'recheck', 'pre-stop'])
    assert rip.went_ahead(second) in proof.splitlines()
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1
    data = compaction.load(runtime, 'worker')
    assert data['displaced'] == newer.id and data['lapsed'][0]['reserved'] == first.id
    [use] = [use for use in handoff_refresh.records(runtime) if use['order'] == newer.id]
    assert (use['phase'], use['handoff']) == ('done', second.id)
    assert not any(use['handoff'] == first.id for use in handoff_refresh.records(runtime))


@pytest.mark.parametrize('case', ['unproved', 'used', 'no reservation'])
def test_fresh_ready_says_ready_only_on_an_actual_displacement(crew, case):
    w = crew
    if case == 'no reservation':
        threshold(w)
        newer = asked(w)
    else:
        reserved(w)
        if case == 'unproved':
            delivery_hold.path(w.runtime, w.seat.name).unlink()
        else:
            expire(w)
        later_turn(w)
        newer = request_turn(w)
    hand, report = answered(w, newer)
    if case == 'used':
        handoff_refresh._save(w.runtime, dict(version=1, seat=w.seat.name, order=newer.id, handoff=hand.id,
                                              phase='refused', at=post.now().isoformat(), launch=None,
                                              why='requested'))
    w.source[0].finish()
    words = dict(request=newer.id, handoff=hand.id, seat=w.seat.name, issuer='systems',
                 subject=handoff_refresh.SUBJECT, report=report.id)
    expected = {'unproved': compaction.SYSTEMS_REFUSED.format(why=compaction.LAPSE_UNPROVED, **words),
                'used': compaction.SYSTEMS_REFUSED.format(why=compaction.USED, **words),
                'no reservation': compaction.SYSTEMS_ORDINARY.format(**words)}[case]
    assert ready(w, newer, hand) == expected
    data = compaction.load(w.runtime, w.seat.name)
    assert data.get('displaced') is None and not data.get('lapsed') and reports_of(w, newer) == [report]


def test_a_report_to_systems_alone_is_refused_and_told_once(crew):
    """The one form answered to the wrong seat: never asked for a second report, refused at its break with that word,
    and its issuer told once on one channel."""
    w = crew
    threshold(w)
    newer = asked(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=newer.id)
    wrong = posted(w, 'report', 'systems', f'Handoff: {hand.id}\nProtected work: none open\nHanded on: none',
                   re=newer.id)
    w.source[0].result()
    words = dict(request=newer.id, handoff=hand.id, seat=w.seat.name, issuer='systems',
                 subject=handoff_refresh.SUBJECT, report=wrong.id)
    refusal = compaction.SYSTEMS_REFUSED.format(why=requested_start.WRONG_DESTINATION, **words)
    assert ready(w, newer, hand) == refusal, 'never a prompt for a second report'
    w.source[0].finish()
    assert ready(w, newer, hand) == refusal
    for _ in range(3):
        w.svc.requested_starts()
        w.svc.compactions()
    [told] = to_ship(w)
    assert requested_start.WRONG_DESTINATION in told.body and newer.id in told.body
    assert reports_of(w, newer) == [wrong] and not w.calls and filed(w) == []


def test_an_unbound_start_after_the_displacement_takes_the_ordinary_choice(crew):
    """Between the displacement and its start, an ordinary carriage reads no ship publication of this conversation: the
    displaced request is not the ship's, so nothing holds it on a reply the refresh rule owns."""
    w = crew
    reserved(w)
    expire(w)
    later_turn(w)
    newer = request_turn(w)
    hand, report = answered(w, newer)
    w.source[0].finish()
    ready(w, newer, hand)
    data = compaction.load(w.runtime, w.seat.name)
    assert data['displaced'] == newer.id
    choice = compaction._choose_reply(w.seat, w.store, list(w.store.open_for(w.seat.name)), (), data, None)
    assert not choice.required and choice.handoff is None


# --- the same decision at selection and start ----------------------------------------------------------------------

def direct_check(w, order, handoff=None):
    """The counted act's first check as a selection reads it: (refusal or None)."""
    acting = (SimpleNamespace(request=None, handoff=handoff.id, counted_record=None, direct=True)
              if handoff is not None else None)
    return handoff_refresh.first_check(SimpleNamespace(runtime=w.runtime), w.seat, w.seat.name, order.id, w.store,
                                       acting=acting)[1]


def test_a_refused_decision_after_the_commit_never_counts_elsewhere(crew, monkeypatch):
    """The ship's own start commits, then its gate refuses on a typed composer: decided. No other check counts that
    request afterwards, nothing starts, and the displacement stays on record as it was."""
    from quarterdeck.harness.types import Screen
    w = crew
    request, first, newer, hand, report = lapsed(w, monkeypatch)
    screen = w.seat.harness.screen
    monkeypatch.setattr(w.seat.harness, 'screen', lambda _: Screen('synthetic', 'typed', working=False))
    w.svc.requested_starts()
    monkeypatch.setattr(w.seat.harness, 'screen', screen)
    data = compaction.load(w.runtime, w.seat.name)
    assert data['displaced'] == newer.id and requested_start.load(w.runtime, w.seat.name)['decided']['outcome'] == \
        'refused'
    refusal = direct_check(w, newer)
    assert refusal is not None and compaction.LAPSE_DECIDED in refusal
    for _ in range(2):
        w.svc.requested_starts()
        w.svc.requests()
    assert not w.calls and filed(w) == []


def failing_commit(monkeypatch):
    """compaction.save refuses the one save that would commit a displacement, and no other."""
    saving = compaction.save

    def failing(runtime, name, data):
        if data.get('displaced'):
            raise OSError('synthetic full disk')
        return saving(runtime, name, data)
    monkeypatch.setattr(compaction, 'save', failing)


def test_a_failed_save_of_the_commit_at_the_pass_refuses_and_releases_nothing(crew, monkeypatch):
    """An otherwise valid candidate and a clean report, whose commit cannot be saved: refused with its word and told
    once, nothing started, and the journal on file exactly as before."""
    w = crew
    lapsed(w, monkeypatch)
    before = compaction.load(w.runtime, w.seat.name)
    failing_commit(monkeypatch)
    for _ in range(2):
        w.svc.requested_starts()
        w.svc.requests()
    assert not w.calls and filed(w) == [] and compaction.load(w.runtime, w.seat.name) == before
    [told] = to_ship(w)
    assert compaction.LAPSE_UNSAVED in told.body


def test_a_failed_save_of_the_commit_at_qd_fresh_refuses_with_no_other_route(seat, monkeypatch):
    r = seat
    stand_in_lapsed(r)
    before = compaction.load(r.ship.runtime, 'worker')
    failing_commit(monkeypatch)
    with pytest.raises(end_proof.Held) as held:
        rip.direct_fresh(r)()
    assert compaction.LAPSE_UNSAVED in str(held.value) and not r.live['killed'] and not r.launches
    assert compaction.load(r.ship.runtime, 'worker') == before


@pytest.mark.parametrize('fault', ['no until', 'pid as text', 'malformed time', 'unlinked old handoff'])
def test_an_incomplete_or_mistyped_saved_proof_is_unproved(crew, monkeypatch, fault):
    w = crew
    request, first, newer, hand, report = lapsed(w, monkeypatch, queued=False)
    with post.admission(w.runtime, w.seat.name):
        data = compaction.load(w.runtime, w.seat.name)
        held = data['lapse']['hold']
        if fault == 'no until':
            del held['until']
        elif fault == 'pid as text':
            held['launch']['pid'] = str(held['launch']['pid'])
        elif fault == 'malformed time':
            held['at'] = 'not a time'
        else:
            data['lapse']['prior']['reserved'] = newer.id  # not a self-order replying to the older request
        compaction.save(w.runtime, w.seat.name, data)
    w.svc.requested_starts()
    w.svc.requests()
    data = compaction.load(w.runtime, w.seat.name)
    assert not w.calls and data.get('displaced') is None and data['reserved'] == first.id
    [told] = to_ship(w)
    assert compaction.LAPSE_UNPROVED in told.body or compaction.LAPSE_CHANGED in told.body, told.body


def test_a_save_that_fails_after_replacing_the_record_is_uncertain_and_never_retried(crew, monkeypatch):
    """The new record reached the disk and then the save failed: refused as uncertain, never claimed unchanged, and
    the request decided, so no pass commits or starts it again by itself."""
    w = crew
    lapsed(w, monkeypatch)
    saving = compaction.save

    def replaced_then_failed(runtime, name, data):
        saving(runtime, name, data)
        if data.get('displaced'):
            raise OSError('synthetic failure after the rename')
    monkeypatch.setattr(compaction, 'save', replaced_then_failed)
    for _ in range(2):
        w.svc.requested_starts()
        w.svc.requests()
    assert not w.calls and filed(w) == []
    assert compaction.load(w.runtime, w.seat.name)['displaced'], 'what the disk holds is not claimed unchanged'
    [told] = to_ship(w)
    assert compaction.LAPSE_SAVE_UNCERTAIN in told.body


def test_an_extra_reply_refuses_at_the_pass_with_its_own_word(crew, monkeypatch):
    w = crew
    request, first, newer, hand, report = lapsed(w, monkeypatch, queued=False)
    w.store.new('answer', w.seat.name, 'systems', 'Synthetic extra answer', re=newer.id)
    for _ in range(2):
        w.svc.requested_starts()
        w.svc.requests()
    assert not w.calls and compaction.load(w.runtime, w.seat.name).get('displaced') is None
    [told] = to_ship(w)
    assert requested_start.ANSWERED in told.body


def test_the_refresh_subject_in_another_form_never_counts_after_fresh_ready_refused_it(crew):
    w = crew
    threshold(w)
    request = asked(w, body='Synthetic other request words')
    hand, report = answered(w, request)
    w.source[0].finish()
    assert ready(w, request, hand).startswith(f'request {request.id} is not in the ship')
    assert direct_check(w, request) is not None and compaction.CUSTOM_WORD in direct_check(w, request)
    verdict = w.seat._fresh_verdict()
    assert verdict is not None and (compaction.CUSTOM_WORD in verdict or 'exact posting proof' in verdict), verdict
    for _ in range(2):
        w.svc.compactions()
        w.svc.requested_starts()
    assert len(to_ship(w)) == 1 and not w.calls


def test_a_report_to_ship_before_its_handoff_is_its_timing_not_its_destination(crew):
    w = crew
    threshold(w)
    newer = asked(w)
    w.source[0].call()
    early = posted(w, 'report', post.SHIP, 'Handoff: none yet\nProtected work: none open\nHanded on: none',
                   re=newer.id)
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=newer.id)
    words = dict(request=newer.id, handoff=hand.id, seat=w.seat.name, issuer='systems',
                 subject=handoff_refresh.SUBJECT, report=early.id)
    assert ready(w, newer, hand) == compaction.SYSTEMS_REFUSED.format(why=compaction.REPORT_EARLY, **words)


def test_an_extra_reply_refuses_qd_fresh_and_its_verdict_with_no_other_route(seat, monkeypatch):
    """A competing reservation, a clean handoff and report, and one extra non-ack reply, on a clear queue: the down's
    verdict and qd fresh both refuse in the proof's own word, and nothing is ended."""
    r = seat
    newer, first, second = stand_in_lapsed(r)
    post.Store(r.ship.runtime).new('answer', 'worker', 'systems', 'Generated extra answer', re=newer.id)
    verdict = r.seat._fresh_verdict()
    assert verdict is not None and requested_start.ANSWERED in verdict
    with pytest.raises(end_proof.Held) as held:
        rip.direct_fresh(r)()
    assert requested_start.ANSWERED in str(held.value) and not r.live['killed'] and not r.launches
    assert compaction.load(r.ship.runtime, 'worker').get('displaced') is None


def test_qd_fresh_refuses_the_refresh_subject_in_another_form_and_its_issuer_hears_once(seat, monkeypatch):
    from quarterdeck import break_alert
    from quarterdeck.service import Service
    r = seat
    store = post.Store(r.ship.runtime)
    ship_request(r)  # the ship's own reservation-less threshold request, as main's lifecycle files it
    other = store.new('order', 'systems', 'worker', 'Generated other request words', subject=handoff_refresh.SUBJECT)
    hand = handed(r, store, other, 'Handoff: {handoff}\nProtected work: none open\nHanded on: none')
    with pytest.raises(ShipError, match="not in the ship's form"):
        compaction.prepare_ready(r.seat, other.id, hand.id)
    with pytest.raises((end_proof.Held, ShipError)) as held:
        rip.direct_fresh(r)()
    assert compaction.CUSTOM_WORD in str(held.value) and not r.live['killed'] and not r.launches
    svc = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(svc, 'seat', lambda _name: r.seat)
    monkeypatch.setattr(svc, 'systems_recipients', lambda _seat: ['systems'])
    try:
        for _ in range(2):
            break_alert.step(svc, r.seat)
    finally:
        svc.ledger.close()
    told = [m for m in store.all() if m.sender == post.SHIP and m.to == 'systems' and m.kind == 'report']
    assert len(told) == 1 and 'qd refresh worker --request-text' in told[0].body


# --- a failed save of the commit is terminal on every path --------------------------------------------------------

def replaced_then_failing(monkeypatch):
    """compaction.save writes the committing record, then fails: the record on file may hold the commit."""
    saving = compaction.save

    def replaced(runtime, name, data):
        saving(runtime, name, data)
        if data.get('displaced'):
            raise OSError('synthetic failure after the rename')
    monkeypatch.setattr(compaction, 'save', replaced)


def stand_in_service(r, monkeypatch):
    from quarterdeck.service import Service
    svc = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(svc, 'seat', lambda _name: r.seat)
    monkeypatch.setattr(svc, 'resolved_seats', lambda: [r.seat])
    monkeypatch.setattr(svc, 'systems_recipients', lambda _seat: ['systems'])
    return svc


def told_systems(store):
    return [m for m in store.all() if m.sender == post.SHIP and m.to == 'systems' and m.kind == 'report']


@pytest.mark.parametrize('when', ['after replacement', 'before replacement'])
def test_qd_fresh_s_failed_commit_save_is_terminal_across_a_rebuilt_service(seat, monkeypatch, when):
    r = seat
    newer, first, second = stand_in_lapsed(r)
    saving = compaction.save
    if when == 'after replacement':
        replaced_then_failing(monkeypatch)
    else:
        failing_commit(monkeypatch)
    word = compaction.LAPSE_SAVE_UNCERTAIN if when == 'after replacement' else compaction.LAPSE_UNSAVED
    with pytest.raises(end_proof.Held) as held:
        rip.direct_fresh(r)()
    assert word in str(held.value) and not r.live['killed'] and not r.launches
    assert requested_start.load(r.ship.runtime, 'worker')['decided'] == dict(request=newer.id, outcome='refused')
    monkeypatch.setattr(compaction, 'save', saving)  # healthy again
    svc = stand_in_service(r, monkeypatch)
    try:
        for _ in range(3):
            svc.requested_starts()
            svc.requests()
    finally:
        svc.ledger.close()
    assert not r.live['killed'] and not r.launches and not list((r.ship.runtime / 'requests').glob('*.json'))
    [told] = told_systems(post.Store(r.ship.runtime))
    assert word in told.body, 'its issuer is told once, in the precise word'
    with pytest.raises((end_proof.Held, ShipError)) as again:
        rip.direct_fresh(r)()  # no explicit retry past it
    assert not r.live['killed'] and not r.launches, str(again.value)


@pytest.mark.parametrize('when', ['after replacement', 'before replacement'])
def test_fresh_ready_s_failed_commit_save_is_terminal_across_a_rebuilt_service(crew, monkeypatch, when):
    from quarterdeck.service import Service
    w = crew
    reserved(w)
    expire(w)
    later_turn(w)
    newer = request_turn(w)
    hand, report = answered(w, newer)
    w.source[0].finish()
    saving = compaction.save
    if when == 'after replacement':
        replaced_then_failing(monkeypatch)
    else:
        failing_commit(monkeypatch)
    word = compaction.LAPSE_SAVE_UNCERTAIN if when == 'after replacement' else compaction.LAPSE_UNSAVED
    words = dict(request=newer.id, handoff=hand.id, seat=w.seat.name, issuer='systems',
                 subject=handoff_refresh.SUBJECT, report=report.id)
    assert ready(w, newer, hand) == compaction.SYSTEMS_REFUSED.format(why=word, **words)
    monkeypatch.setattr(compaction, 'save', saving)
    again = Service(w.svc.ship, w.svc.tmux)
    monkeypatch.setattr(again, 'resolved_seats', lambda: [w.seat])
    monkeypatch.setattr(again, 'seat', lambda _name: w.seat)
    monkeypatch.setattr(again, 'systems_recipients', lambda _seat: ['systems'])
    try:
        for _ in range(3):
            again.requested_starts()
            again.requests()
    finally:
        again.ledger.close()
    assert not w.calls and filed(w) == []
    [told] = to_ship(w)
    assert word in told.body
    refusal = direct_check(w, newer, hand)
    assert refusal is not None and not w.calls, 'no explicit retry past it'


def test_a_reply_added_after_the_commit_never_counts_at_the_verdict_or_qd_fresh(seat, monkeypatch):
    r = seat
    newer, first, second = stand_in_lapsed(r)
    with pytest.raises(ShipError) as ended:
        compaction.prepare_ready(r.seat, newer.id, second.id)
    assert 'that answer counts' in str(ended.value)
    assert compaction.load(r.ship.runtime, 'worker')['displaced'] == newer.id, 'committed by fresh-ready'
    post.Store(r.ship.runtime).new('answer', 'worker', 'systems', 'Generated extra answer', re=newer.id)
    verdict = r.seat._fresh_verdict()
    assert verdict is not None and requested_start.ANSWERED in verdict, 'the verdict promises no start'
    with pytest.raises(end_proof.Held) as held:
        rip.direct_fresh(r)()
    assert requested_start.ANSWERED in str(held.value) and not r.live['killed'] and not r.launches


# --- one act at a time, one decision per call ----------------------------------------------------------------------

def open_earlier_act(w):
    """The ship's own start of an earlier systems request, filed and still open, in the requested journal."""
    data = requested_start.load(w.runtime, w.seat.name)
    data['filed'] = dict(id='ord-20300101-0000-systems-e4r1er', act='synthetic-earlier-act', filed=post.now().isoformat(),
                         report='rep-20300101-0000-worker-e4r1er', handoff='ord-20300101-0000-worker-e4r1er',
                         issuer='systems', launch=compaction.launch_key(w.seat), outcome=None)
    requested_start.save(w.runtime, w.seat.name, data)
    return requested_start.load(w.runtime, w.seat.name)


@pytest.mark.parametrize('save', ['healthy', 'failing'])
def test_an_open_earlier_act_holds_every_decision_before_anything_changes(crew, monkeypatch, save):
    """While the ship's own start of an earlier request is open, fresh-ready, the explicit check and the verdict's
    projection refuse before any commit: the compaction journal, the earlier act and its outcome stay as they were,
    so no failed save can lose a terminal refusal behind it."""
    w = crew
    reserved(w)
    expire(w)
    later_turn(w)
    newer = request_turn(w)
    hand, report = answered(w, newer)
    w.source[0].finish()
    journal = open_earlier_act(w)
    before = compaction.load(w.runtime, w.seat.name)
    if save == 'failing':
        failing_commit(monkeypatch)
    words = dict(request=newer.id, handoff=hand.id, seat=w.seat.name, issuer='systems',
                 subject=handoff_refresh.SUBJECT, report=report.id)
    assert ready(w, newer, hand) == compaction.SYSTEMS_REFUSED.format(why=compaction.LAPSE_OPEN_ACT, **words)
    refusal = direct_check(w, newer, hand)
    assert refusal is not None and compaction.LAPSE_OPEN_ACT in refusal
    projected = handoff_refresh.first_check(
        SimpleNamespace(runtime=w.runtime), w.seat, w.seat.name, newer.id, w.store,
        acting=SimpleNamespace(request=None, handoff=hand.id, counted_record=None, direct=True), projected=True)[1]
    assert projected is not None and compaction.LAPSE_OPEN_ACT in projected
    assert compaction.load(w.runtime, w.seat.name) == before, 'nothing changed: no commit was attempted'
    assert requested_start.load(w.runtime, w.seat.name) == journal, "the earlier act's journal is its own"
    assert not w.calls


def test_a_successful_fresh_ready_reads_the_use_records_once(crew, monkeypatch):
    w = crew
    reserved(w)
    expire(w)
    later_turn(w)
    newer = request_turn(w)
    hand, report = answered(w, newer)
    w.source[0].finish()
    records, reads = handoff_refresh.records, []

    def counted(runtime):
        reads.append(1)
        return records(runtime)
    monkeypatch.setattr(handoff_refresh, 'records', counted)
    assert 'that answer counts' in ready(w, newer, hand)
    assert len(reads) == 1, reads
    assert compaction.load(w.runtime, w.seat.name)['displaced'] == newer.id


def test_qd_fresh_reads_only_the_journal_where_nothing_competes(tmp_path):
    """qd fresh's lapse step on its ordinary path: no journal, a journal with no reservation, or one whose reservation
    is spent, is 'none' from the journal alone. The seat is a bare name, so any other read of it would fail."""
    runtime, seat, spent = tmp_path / 'runtime', SimpleNamespace(name='worker'), 'ord-20300101-0000-worker-5pent0'
    assert requested_start.displace(seat, runtime) == ('none', None)
    data = compaction.new()
    compaction.save(runtime, 'worker', data)
    assert requested_start.displace(seat, runtime) == ('none', None)
    data.update(reserved=spent, used=[spent])
    compaction.save(runtime, 'worker', data)
    assert requested_start.displace(seat, runtime) == ('none', None)


def test_qd_fresh_takes_the_post_for_a_displacement_only_where_one_could_apply(seat, monkeypatch):
    """qd fresh's displacement step (requested_start.displace) reads the journal first without the seat's post: with
    nothing on file that a displacement could apply to, it takes no post, so a busy post meets the transition's own
    busy words. With an unspent reservation on file it takes the post and reads everything again there."""
    r = seat
    real, busy, taken = requested_start.post.admission, [], []

    def admission(runtime, name, *args, **kwargs):
        if busy:
            taken.append(name)
            raise ShipError('synthetic busy post')
        return real(runtime, name, *args, **kwargs)

    monkeypatch.setattr(requested_start.post, 'admission', admission)
    busy.append(True)
    assert requested_start.displace(r.seat, r.ship.runtime) == ('none', None) and taken == [], 'no journal: no post'
    busy.clear()
    old = ship_request(r)
    handed(r, post.Store(r.ship.runtime), old)
    data = compaction.load(r.ship.runtime, 'worker')
    assert data['reserved'] and data['reserved'] not in data['used']
    busy.append(True)
    with pytest.raises(ShipError, match='synthetic busy post'):
        requested_start.displace(r.seat, r.ship.runtime)
    assert taken == ['worker'], 'an unspent reservation: the post is taken, and its busy is its own error'
