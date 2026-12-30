"""The ship files no threshold request of its own while another request for the seat's handoff stands.

A crew seat at its compaction mark is asked by the ship (compaction.threshold) only where no request for its handoff
stands for its current launch (compaction.standing_request), read under the seat's own post admission before anything
is released or prepared: a systems seat's request in its exact form, or the ship's own, that is open, or answered with
an open self-handoff that is neither spent nor proved stale, or named by the seat's delivery hold in force. Where one
stands its reason is kept and nothing is filed, released, adopted, armed, counted or closed. The ship's own threshold
request, retired while still open, is withdrawn first by a closing report saved among the journal's intents and
published once by its saved id before any new request is prepared; a systems seat's request is never withdrawn.

Synthetic records, stores and journals only, in test_crew_ready_at_break's crew world.
"""

from dataclasses import replace

import pytest

from quarterdeck import compaction, delivery_hold, handoff_refresh, post, requested_start

from . import test_crew_ready_at_break
from .test_crew_ready_at_break import answered, asked, posted, threshold

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
crew = test_crew_ready_at_break.crew  # its crew world, on claude and codex
CREW = 'Protected work: none open\nHanded on: none'
CLOSED = 'Synthetic: this handoff is closed'


def at_mark(w):
    """Two compactions recorded: the first observed below the mark, the second left for the next tick, which reaches
    the mark with no threshold request filed yet."""
    w.source[0].compact()
    compaction.tick(w.seat)
    w.source[0].compact()
    assert compaction.load(w.runtime, w.seat.name)['request'] is None


def asks(w):
    return [m for m in w.store.all() if (m.kind, m.sender, m.to) == ('order', post.SHIP, w.seat.name)]


def journal(w):
    return compaction.load(w.runtime, w.seat.name)


def unproved(w, kind, to, body, *, re):
    """The seat's post with no drop-time proof: it arms no delivery hold."""
    return w.store.new(kind, w.seat.name, to, body, re=re)


def statement(handoff):
    return f'Handoff: {handoff.id}\n{CREW}'


def hold_bytes(w):
    target = delivery_hold.path(w.runtime, w.seat.name)
    return target.read_bytes() if target.exists() else None


def forbidden(*args, **kwargs):
    raise AssertionError('lapse_commit is the only adoption route and is never called by the standing check')


def standing(w):
    with post.admission(w.runtime, w.seat.name):
        data = journal(w)
        state = compaction.current(w.seat)[1].state
        return compaction.standing_request(post.Store(w.runtime), w.seat, w.seat.launched(), data, state=state)


# --- a systems seat's request -------------------------------------------------------------------------------------

def test_an_open_systems_request_with_its_handoff_posted_before_the_report_files_nothing(crew, monkeypatch):
    """The crossing: at the mark, a systems seat's request is open with the seat's self-handoff already posted on it
    (before its clean report) and its delivery hold armed. The tick files no threshold request, keeps a reason naming
    that request, closes nothing, adopts nothing (lapse_commit is never called, no displacement, no requested start
    journal change) and leaves the hold's file byte for byte as it was. The clean report that follows (closing the
    request while its handoff stays open) still files nothing."""
    w = crew
    monkeypatch.setattr(compaction, 'lapse_commit', forbidden)
    at_mark(w)
    request = asked(w)
    w.source[0].call()
    hand = posted(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    w.source[0].result()
    assert delivery_hold.in_force(w.runtime, w.store, w.seat.name)['request'] == request.id
    hold, started = hold_bytes(w), requested_start.load(w.runtime, w.seat.name)
    compaction.tick(w.seat)
    data = journal(w)
    assert data['count'] >= w.seat.spec.fresh_after_compactions, 'at its mark'
    assert asks(w) == [] and data['request'] is None and data['protocol_requests'] == []
    assert data['reason'].startswith('a handoff request to it already stands') and request.id in data['reason']
    assert data['reserved'] is None and data['ready'] is None and data['attestation'] is None
    assert 'displaced' not in data and not data.get('lapsed')
    assert hold_bytes(w) == hold and requested_start.load(w.runtime, w.seat.name) == started
    assert w.store.is_open(request) and w.store.is_open(hand)
    assert [m for m in w.store.replies(request) if m.sender != w.seat.name] == [], 'nothing closed on its behalf'
    posted(w, 'report', post.SHIP, statement(hand), re=request.id)
    compaction.tick(w.seat)
    assert asks(w) == [] and request.id in journal(w)['reason']
    assert hold_bytes(w) == hold, 'no hold is extended or rewritten'


def test_an_answered_systems_request_whose_handoff_is_closed_lets_the_ship_ask(crew):
    """With no hold: answered with the seat's report, the request stands while its handoff is open (the reason names
    that handoff); once the seat closes that handoff nothing stands, and the next tick files the threshold request
    once."""
    w = crew
    at_mark(w)
    request = asked(w)
    hand = unproved(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    unproved(w, 'report', post.SHIP, statement(hand), re=request.id)
    assert delivery_hold.load(w.runtime, w.seat.name) is None
    compaction.tick(w.seat)
    assert asks(w) == [] and hand.id in journal(w)['reason']
    unproved(w, 'report', post.SHIP, CLOSED, re=hand.id)
    compaction.tick(w.seat)
    [ask] = asks(w)
    assert handoff_refresh.ship_request(ask) == 'threshold'
    assert compaction.decode(journal(w)['request']).id == ask.id
    for _ in range(2):
        compaction.tick(w.seat)
    assert len(asks(w)) == 1


@pytest.mark.parametrize('ended', ['cancelled', 'expired'])
def test_a_hold_in_force_alone_keeps_it_standing_until_it_ends(crew, ended):
    """The request closed by its report and its handoff closed: only the delivery hold in force names it, and that
    keeps it standing, the hold untouched. A hold that ended (cancelled, or expired by its own rule) holds nothing
    here: the next tick files."""
    w = crew
    at_mark(w)
    request = asked(w)
    hand, _ = answered(w, request)
    unproved(w, 'report', post.SHIP, CLOSED, re=hand.id)
    assert delivery_hold.in_force(w.runtime, w.store, w.seat.name)['request'] == request.id
    hold = hold_bytes(w)
    compaction.tick(w.seat)
    assert asks(w) == [] and compaction.STANDING_HELD.format(handoff=hand.id) in journal(w)['reason']
    assert hold_bytes(w) == hold
    if ended == 'cancelled':
        delivery_hold.cancel(w.runtime, w.seat.name)
    else:
        with post.admission(w.runtime, w.seat.name):
            delivery_hold.end(w.runtime, w.seat.name, 'expired')
    compaction.tick(w.seat)
    assert len(asks(w)) == 1


@pytest.mark.parametrize('case', ['used', 'stale'])
def test_a_spent_or_stale_reply_does_not_block_the_ask(crew, case):
    """An open self-handoff that is spent (in the journal's used) or proved stale by a later turn after the seat's
    report on its request (later_turn, as refused_then_stale reads it) keeps nothing standing: the tick files."""
    w = crew
    at_mark(w)
    request = asked(w)
    hand = unproved(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    unproved(w, 'report', post.SHIP, statement(hand), re=request.id)
    if case == 'used':
        with post.admission(w.runtime, w.seat.name):
            data = journal(w)
            data['used'].append(hand.id)
            compaction.save(w.runtime, w.seat.name, data)
    else:
        w.source[0].finish()
        w.source[0].begin('Synthetic later work')
        w.source[0].finish()
    assert w.store.is_open(hand)
    compaction.tick(w.seat)
    assert len(asks(w)) == 1


def test_an_old_answered_request_does_not_hide_a_newer_live_one(crew):
    """An older systems request answered with a handoff still open, then a newer one, open: the newer is the one that
    stands and is named; the older, superseded, is not."""
    w = crew
    at_mark(w)
    first = asked(w)
    hand = unproved(w, 'order', w.seat.name, 'Synthetic durable handoff', re=first.id)
    unproved(w, 'report', post.SHIP, statement(hand), re=first.id)
    second = asked(w)
    found, reason = standing(w)
    assert found == second and second.id in reason and first.id not in reason and hand.id not in reason
    compaction.tick(w.seat)
    assert asks(w) == [] and second.id in journal(w)['reason']


def test_a_not_ready_declines_its_request(crew):
    """The seat's newest word on the systems request is 'Not ready': it closes the request and declines the handoff
    posted on it before, so nothing stands and the tick files; the handoff is left as it is."""
    w = crew
    at_mark(w)
    request = asked(w)
    hand = unproved(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    unproved(w, 'report', post.SHIP, handoff_refresh.NOT_READY, re=request.id)
    compaction.tick(w.seat)
    assert len(asks(w)) == 1 and w.store.is_open(hand)


def test_a_superseded_request_does_not_stand(crew):
    """An older systems request still open is superseded by a newer one (requested_start reads only the newest), and
    the newer one answered 'Not ready' stands neither: the tick files. (A hold in force naming the superseded request
    is the next case.)"""
    w = crew
    at_mark(w)
    asked(w)
    newer = asked(w)
    unproved(w, 'report', post.SHIP, handoff_refresh.NOT_READY, re=newer.id)
    assert standing(w) is None
    compaction.tick(w.seat)
    assert len(asks(w)) == 1


def test_a_hold_in_force_on_a_superseded_request_still_stands(crew):
    """The older request's handoff armed the hold, then a newer request came and was answered 'Not ready': the older
    is superseded, but the hold in force names it, so it stands and nothing is filed."""
    w = crew
    at_mark(w)
    older = asked(w)
    hand, _ = answered(w, older)
    unproved(w, 'report', post.SHIP, CLOSED, re=hand.id)
    newer = asked(w)
    unproved(w, 'report', post.SHIP, handoff_refresh.NOT_READY, re=newer.id)
    assert delivery_hold.in_force(w.runtime, w.store, w.seat.name)['request'] == older.id
    compaction.tick(w.seat)
    assert asks(w) == [] and older.id in journal(w)['reason']


# --- the ship's own request ---------------------------------------------------------------------------------------

def unposted(w, intents):
    """The saved intents not yet on file. threshold() keeps its own published request among the intents until the next
    recover clears posted intents, so beside a withdrawal saved in the same tick that request legitimately stays saved:
    every other intent must be exactly a request already filed (posted_only)."""
    return [intent for intent in intents if not (w.store.dir / (compaction.decode(intent).id + '.json')).exists()]


def posted_only(w, intents, request):
    """Every saved intent already on file is exactly the filed REQUEST, with its saved bytes."""
    for intent in intents:
        message = compaction.decode(intent)
        if (w.store.dir / (message.id + '.json')).exists():
            assert message == request and w.store.get(message.id) == request


def retired_open(w):
    """The ship's own threshold request, retired while still open (retire_request, called as its stale paths call it,
    on a request no report has closed): its withdrawal saved in the journal's intents, the one intent not yet posted;
    any other saved intent is that request, already filed."""
    request = threshold(w)
    assert w.store.is_open(request)
    with post.admission(w.runtime, w.seat.name):
        data = journal(w)
        compaction.retire_request(w.seat, data)
        compaction.save(w.runtime, w.seat.name, data)
    data = journal(w)
    [intent] = unposted(w, data['intents'])
    posted_only(w, data['intents'], request)
    notice = compaction.decode(intent)
    assert data['request'] is None and compaction.decode(data['withdrawn']) == request
    assert (notice.kind, notice.sender, notice.to, notice.re) == ('report', w.seat.name, post.SHIP, request.id)
    assert notice.body == compaction.WITHDRAWN.format(name=w.seat.name)
    assert w.store.is_open(request), 'nothing is published before its save is recovered'
    return request, notice, intent


def reports(w, request):
    return [m for m in w.store.replies(request) if m.kind == 'report']


def test_a_stale_open_ship_request_is_withdrawn_once_before_the_new_request(crew, monkeypatch):
    """The withdrawal saved with the retirement is published once, by its saved id, before the new threshold request
    is prepared or published; the retired request is then closed and stands no more, and repeated ticks add neither a
    second withdrawal nor a second request."""
    w = crew
    request, notice, _ = retired_open(w)
    published, real = [], compaction.publish

    def publish(runtime, intent, **kwargs):
        published.append(compaction.decode(intent).id)
        return real(runtime, intent, **kwargs)
    monkeypatch.setattr(compaction, 'publish', publish)
    compaction.tick(w.seat)
    assert [m.id for m in reports(w, request)] == [notice.id] and not w.store.is_open(request)
    [first, anew] = asks(w)
    assert first.id == request.id and w.store.is_open(anew)
    assert published.index(notice.id) < published.index(anew.id)
    for _ in range(2):
        compaction.tick(w.seat)
    assert [m.id for m in reports(w, request)] == [notice.id] and len(asks(w)) == 2


def test_a_cut_after_saving_the_withdrawal_replays_it_by_id(crew, monkeypatch):
    """A cut between the saved withdrawal and its publication: no new request is prepared on that tick, the intent
    stays saved, and the next tick publishes that same id once, then files the new request once."""
    w = crew
    request, notice, intent = retired_open(w)
    real, cut = compaction.publish, {'once': True}

    def publish(runtime, text, **kwargs):
        if compaction.decode(text).id == notice.id and cut.pop('once', False):
            raise OSError('synthetic cut before the withdrawal is written')
        return real(runtime, text, **kwargs)
    monkeypatch.setattr(compaction, 'publish', publish)
    compaction.tick(w.seat)
    saved = journal(w)['intents']
    assert reports(w, request) == [] and asks(w) == [request] and unposted(w, saved) == [intent]
    posted_only(w, saved, request)
    compaction.tick(w.seat)
    assert [m.id for m in reports(w, request)] == [notice.id] and len(asks(w)) == 2
    compaction.tick(w.seat)
    assert [m.id for m in reports(w, request)] == [notice.id] and len(asks(w)) == 2


def test_a_cut_after_publishing_the_withdrawal_adds_no_second_one(crew, monkeypatch):
    """A cut after the withdrawal is published and before the new request is prepared: the next tick finds the
    withdrawal on file with its saved bytes (no second report) and files the new request once."""
    w = crew
    request, notice, _ = retired_open(w)
    real, cut = post.Store.prepare, {'once': True}

    def prepare(self, kind, sender, to, body, **kwargs):
        if (kind, sender) == ('order', post.SHIP) and cut.pop('once', False):
            raise OSError('synthetic cut before the new request is prepared')
        return real(self, kind, sender, to, body, **kwargs)
    monkeypatch.setattr(post.Store, 'prepare', prepare)
    compaction.tick(w.seat)
    assert [m.id for m in reports(w, request)] == [notice.id] and asks(w) == [request]
    compaction.tick(w.seat)
    assert [m.id for m in reports(w, request)] == [notice.id] and len(asks(w)) == 2


def test_a_systems_order_is_never_withdrawn_by_the_ship(crew):
    """A systems seat's request the journal holds in place of a lapsed reservation is retired with no withdrawal; a
    withdrawal-shaped report on a systems order is refused publication from the journal, and so is one on a forged
    copy of it in the ship's form, which the store's own post does not match."""
    w = crew
    request = asked(w)
    data = compaction.new()
    data.update(request=request.to_json(), displaced=request.id)
    compaction.retire_request(w.seat, data)
    assert data['request'] is None and data['intents'] == [] and 'withdrawn' not in data
    words = compaction.WITHDRAWN.format(name=w.seat.name)
    report = w.store.prepare('report', w.seat.name, post.SHIP, words, re=request.id)
    assert compaction.refusal(w.seat.name, dict(compaction.new(), withdrawn=request.to_json()), report) is not None
    forged = replace(request, sender=post.SHIP, body=compaction.threshold_body())
    journal_data = dict(compaction.new(), withdrawn=forged.to_json())
    assert compaction.refusal(w.seat.name, journal_data, report) is None, 'its words alone are in form'
    with pytest.raises(compaction.IntentRefused):
        compaction._publication(w.store, report.to_json(), w.seat.name, journal_data)
    assert [m for m in w.store.replies(request) if m.kind == 'report'] == []


# --- renew_not_ready ----------------------------------------------------------------------------------------------

def test_renew_not_ready_declining_releases_nothing(crew):
    """The seat answered the ship's threshold request 'Not ready' and rested after a later turn, but a systems seat's
    request now stands (open, its handoff posted before any report): the renewal is declined before any release, so
    the reservation, the request and the journal's used are as they were, and the reason names the systems request.
    Once that request is answered 'Not ready' too, nothing stands and the renewal goes ahead, once."""
    w = crew
    request = threshold(w)
    hand = unproved(w, 'order', w.seat.name, 'Synthetic durable handoff', re=request.id)
    assert journal(w)['reserved'] == hand.id
    w.source[0].begin('Synthetic answering turn')
    unproved(w, 'report', post.SHIP, handoff_refresh.NOT_READY, re=request.id)
    w.source[0].finish()
    w.source[0].begin('Synthetic later work')
    w.source[0].finish()
    systems = asked(w)
    unproved(w, 'order', w.seat.name, 'Synthetic durable handoff on the systems request', re=systems.id)
    compaction.tick(w.seat)
    data = journal(w)
    assert compaction.decode(data['request']) == request and data['reserved'] == hand.id
    assert hand.id not in data['used'] and systems.id in data['reason'] and asks(w) == [request]
    unproved(w, 'report', post.SHIP, handoff_refresh.NOT_READY, re=systems.id)
    compaction.tick(w.seat)
    data = journal(w)
    [first, again] = asks(w)
    assert first == request and again.body == compaction.threshold_body(again=True)
    assert hand.id in data['used'] and compaction.decode(data['request']).id == again.id


# --- a threshold request saved and cut before its post ------------------------------------------------------------

def cut_threshold(w, monkeypatch):
    """At the mark, the tick prepares and saves the threshold request, then is cut before its post."""
    at_mark(w)
    real, cut = compaction.publish, {'once': True}

    def publish(runtime, intent, **kwargs):
        if compaction.decode(intent).sender == post.SHIP and cut.pop('once', False):
            raise OSError('synthetic cut before the threshold request is written')
        return real(runtime, intent, **kwargs)
    monkeypatch.setattr(compaction, 'publish', publish)
    compaction.tick(w.seat)
    data = journal(w)
    saved = compaction.decode(data['request'])
    assert [compaction.decode(intent).id for intent in data['intents']] == [saved.id] and asks(w) == []
    return saved


def systems_on_file(w):
    """A systems seat's request appearing in the store with no post admission of its own (no admitting, so no
    recovery runs for it): the cut's journal is first replayed by the tick or another recovery."""
    message = w.store.prepare('order', 'systems', w.seat.name, handoff_refresh.request_text(False),
                              subject=handoff_refresh.SUBJECT)
    w.store._write(message)
    return message


def withheld_once_then_asked_anew(w, saved, request):
    """The saved threshold request was retired unposted, never posted later; once the systems request no longer
    stands the tick files one new request, never the saved one."""
    data = journal(w)
    assert data['request'] is None and saved.id in data['withheld'] and data['intents'] == []
    assert saved.id not in {m.id for m in w.store.all()} and asks(w) == []
    compaction.tick(w.seat)
    assert asks(w) == [] and request.id in journal(w)['reason'], 'nothing filed while it stands'
    unproved(w, 'report', post.SHIP, handoff_refresh.NOT_READY, re=request.id)
    for _ in range(2):
        compaction.tick(w.seat)
    [anew] = asks(w)
    assert anew.id != saved.id and saved.id not in {m.id for m in w.store.all()}


@pytest.mark.parametrize('route', ['admitting', 'tick', 'disarm'])
def test_a_threshold_request_saved_before_a_cut_is_never_posted_over_a_systems_request(crew, monkeypatch, route):
    """The threshold request saved and cut before its post; then a systems seat's request. Every recovery that
    publishes saved intents weighs it first: the systems request's own post admission (admitting, which recovers
    before it publishes), the tick's recovery, and disarm's. Each retires it unposted, durably, with its reason and
    the service log, and it is never posted later; once the systems request no longer stands, one new request is
    filed. No second request stands at any time."""
    w = crew
    saved = cut_threshold(w, monkeypatch)
    if route == 'admitting':
        request = asked(w)
    else:
        request = systems_on_file(w)
        if route == 'tick':
            compaction.tick(w.seat)
        else:
            compaction.disarm(w.seat, 'synthetic cancellation')
    withheld_once_then_asked_anew(w, saved, request)


def test_a_threshold_request_saved_before_a_cut_is_posted_once_with_nothing_standing(crew, monkeypatch):
    """With nothing standing, the replay posts the saved threshold request once, by its id."""
    w = crew
    saved = cut_threshold(w, monkeypatch)
    for _ in range(2):
        compaction.tick(w.seat)
    assert [m.id for m in asks(w)] == [saved.id] and journal(w).get('withheld') is None


def test_the_journal_request_unposted_outside_the_intents_is_never_posted_over_a_standing_request(crew):
    """threshold()'s own publication of the journal's request (the tail every tick runs) weighs an unposted one too:
    with a systems request standing it is retired unposted, not posted."""
    w = crew
    at_mark(w)
    request = asked(w)
    unposted = w.store.prepare('order', post.SHIP, w.seat.name, compaction.threshold_body(),
                               subject=handoff_refresh.SUBJECT)
    with post.admission(w.runtime, w.seat.name):
        data = journal(w)
        data.update(request=unposted.to_json(), protocol_requests=[unposted.id], intents=[])
        compaction.threshold(w.seat, data)
        assert data['request'] is None and data['withheld'] == [unposted.id]
        assert data['reason'].startswith(compaction.WITHHELD.split('{')[0]) and request.id in data['reason']
    assert unposted.id not in {m.id for m in w.store.all()}
