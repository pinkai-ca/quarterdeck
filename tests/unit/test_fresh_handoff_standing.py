"""The ship's record-size request is never posted over another request for the seat's handoff that stands.

The first record-size request (fresh_handoff.request), its asks again (fresh_handoff._ask_again, on the pass and on the
growth reading) and the replay of one saved before its post read the one shared predicate (compaction.standing_request)
under the seat's post admission, before anything is saved or posted. A systems seat's request or the ship's threshold
request that stands, older or newer, the interval before its report included, stops it: the first request is held and
nothing is saved, so the growth reading asks again on its next sample; an ask again gives way to it, as the stage gives
way to a later request; a saved request not yet posted gives way to it unposted. A delivery hold in force is honored
whatever newer request stands beside it. The other direction holds too: a record-size request that stands stops the
threshold request.

Generated stand-ins only (test_cross_program_failover's running seat, a synthetic Codex record, as
test_record_size_refusal builds it): no live seat, program, account or tmux server is touched.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import (compaction, delivery_hold, fresh_handoff, handoff_refresh, post, record_growth,
                         record_owner)

from .test_cross_program_failover import running, usage  # noqa: F401
from .test_record_size_refusal import later_request, later_turn, not_ready_then_rest, open_requests
from .test_restart_resume_target import handoff_orders, report_body

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

REASON = 'the record is nearing its limit'
STATEMENT = 'Protected work: none open\nHanded on: none'


@pytest.fixture
def world(running):  # noqa: F811  (the imported fixture)
    """The running seat with a systems seat beside it and nothing staged yet."""
    r = running
    r.seat.ship.seats['spock'] = replace(r.seat.ship.seats['worker'], name='spock', role='systems')
    usage(r.svc, 'first', 0.2)
    return r


def stage(r):
    return r.svc.request_fresh_handoff(r.seat, reason=REASON, expected_launch=r.seat.launched())


def record_size_orders(r):
    return [m for m in handoff_orders(r) if handoff_refresh.ship_request(m) == 'record-size']


def answered_and_closed(r, request):
    """The seat's handoff on REQUEST, its clean report (closing the request), then the handoff closed too."""
    hand = r.svc.store.new('order', 'worker', 'worker', 'Synthetic notes', re=request.id)
    r.svc.store.new('report', 'worker', post.SHIP, f'Handoff: {hand.id}\n{STATEMENT}', re=request.id)
    r.svc.store.new('report', 'worker', post.SHIP, 'Synthetic: those notes are closed', re=hand.id)
    return hand


def armed(r, request, hand):
    """A delivery hold in force for HAND on REQUEST, armed as delivery_hold.arm arms it on publication."""
    held = delivery_hold.arm(r.svc.runtime, r.svc.store, hand, request, owner='refresh', operator='operator',
                             now=post.now())
    assert held is not None and delivery_hold.in_force(r.svc.runtime, r.svc.store, 'worker')['request'] == request.id
    return held


def not_ready(r, request):
    r.svc.store.new('report', 'worker', post.SHIP, handoff_refresh.NOT_READY, re=request.id)


# --- the first record-size request -------------------------------------------------------------------------------

@pytest.mark.parametrize('sender', ['spock', 'ship'])
@pytest.mark.parametrize('before_report', [False, True], ids=['open', 'its handoff posted before its report'])
def test_a_standing_request_holds_the_first_record_size_request_and_saves_nothing(world, sender, before_report):
    """A systems seat's request or the ship's threshold request, open (with the seat's handoff already posted on it
    and no report yet, or not): the record-size request is held in words naming that request, nothing is saved and
    nothing posted. Once the seat answers that request 'Not ready', nothing stands, and the next call stages it once."""
    r = world
    request = later_request(r, sender)
    if before_report:
        r.svc.store.new('order', 'worker', 'worker', 'Synthetic notes', re=request.id)
    result = stage(r)
    assert result.disposition == 'held' and request.id in result.proof
    assert record_size_orders(r) == [] and fresh_handoff.load(r.svc.runtime, 'worker') is None
    not_ready(r, request)
    assert stage(r).disposition == 'staged'
    [order] = record_size_orders(r)
    assert compaction.decode(fresh_handoff.load(r.svc.runtime, 'worker')['order']) == order
    assert stage(r).disposition == 'already-staged' and record_size_orders(r) == [order]


def test_an_answered_request_whose_handoff_is_closed_does_not_hold_it(world):
    """A systems seat's request answered and its handoff closed: nothing stands, and the record-size request is
    staged."""
    r = world
    answered_and_closed(r, later_request(r, 'spock'))
    assert stage(r).disposition == 'staged' and len(record_size_orders(r)) == 1


def test_an_active_hold_is_honored_though_a_newer_request_stands_beside_it(world):
    """The older systems request is closed with its handoff, but its delivery hold is in force; a newer request from
    the systems seat was answered 'Not ready' (so it supersedes the older and stands itself no more). The hold names
    the older request, which stands: the record-size request is held, naming it."""
    r = world
    older = later_request(r, 'spock')
    armed(r, older, answered_and_closed(r, older))
    newer = later_request(r, 'spock')
    not_ready(r, newer)
    result = stage(r)
    assert result.disposition == 'held' and older.id in result.proof and newer.id not in result.proof
    assert record_size_orders(r) == []


def test_the_growth_reading_keeps_its_warning_and_asks_again_on_its_next_sample(world):
    """The growth caller (record_growth._finish) with its warning already posted: while a request stands, its
    acceptance is not saved, nothing is staged and its warning stays as it was; on its next sample, once nothing
    stands, it stages the request once."""
    r = world
    warning = r.svc.store.new('report', post.SHIP, 'spock', f'worker: {REASON}.')
    journal = dict(version=1, first=[0, 1], last=[900, 10], published=True, crew_accepted=False,
                   report=warning.to_json(), notice=None, notice_published=False)
    path = r.seat.trusted / record_growth.FOLDER / 'forecast.json'
    request = later_request(r, 'spock')
    record_growth._finish(r.svc, r.seat, path, journal, ['spock'], r.seat.launched())
    assert journal['crew_accepted'] is False and record_size_orders(r) == [] and not path.exists()
    assert r.svc.store.get(warning.id) == warning
    not_ready(r, request)
    record_growth._finish(r.svc, r.seat, path, journal, ['spock'], r.seat.launched())
    assert journal['crew_accepted'] is True and len(record_size_orders(r)) == 1


def test_a_standing_record_size_request_holds_the_threshold_request(world):
    """The other direction: the record-size request staged and open stands, so the threshold request is not filed
    and the journal's reason names the record-size request."""
    r = world
    assert stage(r).disposition == 'staged'
    [order] = record_size_orders(r)
    data = compaction.new()
    with post.admission(r.svc.runtime, 'worker'):
        compaction.threshold(r.seat, data)
    assert data['request'] is None and order.id in data['reason']
    assert [m for m in handoff_orders(r) if handoff_refresh.ship_request(m) == 'threshold'] == []


# --- a saved request not yet posted ------------------------------------------------------------------------------

def cut_after_save(r, monkeypatch):
    """The first record-size request saved, then cut before its post: the stage waits with its saved request."""
    real, cut = fresh_handoff._publish_order, []

    def publish(store, data):
        if not cut:
            cut.append(1)
            raise OSError('synthetic: cut short after the save')
        return real(store, data)
    monkeypatch.setattr(fresh_handoff, '_publish_order', publish)
    assert stage(r).disposition == 'held'
    saved = compaction.decode(fresh_handoff.load(r.svc.runtime, 'worker')['order'])
    assert record_size_orders(r) == [] and fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'waiting'
    return saved


def test_a_saved_request_with_nothing_standing_is_posted_once_by_its_id(world, monkeypatch):
    """The replay of the saved request with nothing standing: the pass posts that same id, once."""
    r = world
    saved = cut_after_save(r, monkeypatch)
    for _ in range(2):
        r.svc.fresh_handoffs()
    assert [m.id for m in record_size_orders(r)] == [saved.id]


@pytest.mark.parametrize('sender', ['spock', 'ship'])
def test_a_saved_request_is_never_posted_over_a_request_filed_after_its_save(world, monkeypatch, sender):
    """The record-size request saved, cut before its post, and then a systems seat's request or the ship's threshold
    request posted. The replay never posts the saved request over it: the call is held, and the pass settles the stage
    once as superseded in that request's favour, with no report (nothing of it was posted). The saved request is
    never posted and no other is made, across later passes and calls."""
    r = world
    saved = cut_after_save(r, monkeypatch)
    later = later_request(r, sender)
    result = stage(r)
    assert result.disposition == 'held' and later.id in result.proof and record_size_orders(r) == []
    r.svc.fresh_handoffs()
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert data['phase'] == 'superseded' and data['yielded_to'] == later.id and 'yield_notice' not in data
    assert compaction.decode(data['order']).id == saved.id
    for _ in range(2):
        r.svc.fresh_handoffs()
    assert stage(r).disposition == 'held'
    assert record_size_orders(r) == [] and open_requests(r) == [later]
    assert fresh_handoff.load(r.svc.runtime, 'worker') == data
    assert fresh_handoff.active(r.svc.runtime, 'worker') is None, 'the yielded stage holds the seat no longer'
    assert 'a conversation handoff of it is staged' not in (handoff_refresh.lifecycle_hold(r.seat) or '')


# --- an ask again ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('route', ['pass', 'growth reading'])
def test_an_ask_again_gives_way_to_an_older_request_whose_hold_is_in_force(world, route):
    """Staged with nothing standing, then the older systems request's delivery hold is armed (its request and
    handoff closed) and a newer systems request answered 'Not ready' stands beside it no more. The seat answers the
    record-size request 'Not ready' and rests: the ask again is not posted (no later request stands, so it is no yield
    of _later_request's); the stage gives way to the older request its hold names, once, with no new request."""
    r = world
    older = later_request(r, 'spock')
    hand = answered_and_closed(r, older)
    assert stage(r).disposition == 'staged'
    [r.order] = record_size_orders(r)
    armed(r, older, hand)
    newer = later_request(r, 'spock')
    not_ready(r, newer)
    not_ready_then_rest(r)
    if route == 'pass':
        r.svc.fresh_handoffs()
    else:
        assert fresh_handoff.ask_again(r.svc, r.seat, expected_launch=r.seat.launched()) is None
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert data['phase'] == 'superseded' and data['yielded_to'] == older.id
    assert record_size_orders(r) == [r.order], 'nothing asked again'
    r.svc.fresh_handoffs()
    assert record_size_orders(r) == [r.order] and fresh_handoff.load(r.svc.runtime, 'worker') == data
    assert fresh_handoff.active(r.svc.runtime, 'worker') is None, 'the yielded stage holds the seat no longer'
    assert 'a conversation handoff of it is staged' not in (handoff_refresh.lifecycle_hold(r.seat) or '')


def test_an_ask_again_with_nothing_standing_is_posted_as_before(world):
    """The seat's 'Not ready' and a rest, with no other request standing: the ask again is posted once, as before."""
    r = world
    assert stage(r).disposition == 'staged'
    [r.order] = record_size_orders(r)
    not_ready_then_rest(r)
    r.svc.fresh_handoffs()
    [first, again] = record_size_orders(r)
    assert first == r.order and handoff_refresh.ASKED_AGAIN in again.body
    r.svc.fresh_handoffs()
    assert len(record_size_orders(r)) == 2


def test_a_stale_handoff_on_an_older_request_does_not_stop_the_ask_again(world):
    """An older systems request answered with a handoff that stays open: once a later turn proves that handoff stale,
    it keeps nothing standing, so the record-size stage, answered 'Not ready' and rested, asks again."""
    r = world
    older = later_request(r, 'spock')
    hand = r.svc.store.new('order', 'worker', 'worker', 'Synthetic notes', re=older.id)
    r.svc.store.new('report', 'worker', post.SHIP, report_body(older, hand.id), re=older.id)
    later_turn(r)
    assert stage(r).disposition == 'staged'
    [r.order] = record_size_orders(r)
    not_ready_then_rest(r)
    r.svc.fresh_handoffs()
    assert len(record_size_orders(r)) == 2 and r.svc.store.is_open(hand)


# --- the staleness reading, read only ----------------------------------------------------------------------------

def older_answered(r, *, stale=True):
    """An older systems request answered with a handoff that stays open; with STALE, a later turn after the report."""
    older = later_request(r, 'spock')
    hand = r.svc.store.new('order', 'worker', 'worker', 'Synthetic notes', re=older.id)
    r.svc.store.new('report', 'worker', post.SHIP, report_body(older, hand.id), re=older.id)
    if stale:
        later_turn(r)
    return older, hand


def forbid_writes(r, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('the standing check joined, captured, pinned or wrote')
    monkeypatch.setattr(fresh_handoff, 'idle', SimpleNamespace(reading=forbidden))
    for name in ('join', 'record', 'read_pane'):
        monkeypatch.setattr(r.seat, name, forbidden)
    monkeypatch.setattr(r.seat.tmux, 'capture', forbidden, raising=False)
    monkeypatch.setattr(record_owner, 'register', forbidden)
    monkeypatch.setattr(delivery_hold, 'save', forbidden)
    monkeypatch.setattr(delivery_hold, 'arm', forbidden)
    monkeypatch.setattr(compaction, 'save', forbidden)
    monkeypatch.setattr(fresh_handoff, 'save', forbidden)
    monkeypatch.setattr(post.Store, '_write', forbidden)


def standing_now(r):
    with post.admission(r.svc.runtime, 'worker'):
        return fresh_handoff._standing(r.svc.store, r.seat, r.seat.launched())


def test_a_stale_handoff_is_proved_by_the_read_only_reading_with_no_join_capture_or_write(world, monkeypatch):
    """The older request's handoff, stale by a later turn, keeps nothing standing; the proof reads only the bound
    record (no idle reading, join, record discovery, screen, pin registration, hold, journal or post write)."""
    r = world
    older_answered(r)
    forbid_writes(r, monkeypatch)
    assert fresh_handoff._record_state(r.seat) is not None
    assert standing_now(r) is None


@pytest.mark.parametrize('doubt', ['no bound record', 'unreadable record', 'join not retained'])
def test_a_record_in_doubt_proves_nothing_stale_and_the_request_stands(world, monkeypatch, doubt):
    """Where the bound record cannot be read that way, no staleness is inferred: the stale-looking handoff counts as
    live, the older request stands, and nothing is joined or written to find out."""
    r = world
    older, hand = older_answered(r)
    forbid_writes(r, monkeypatch)

    def unreadable(*args, **kwargs):
        raise OSError('synthetic unreadable record')
    if doubt == 'no bound record':
        monkeypatch.setattr(r.seat, 'lookup_record', lambda: None)
    elif doubt == 'unreadable record':
        monkeypatch.setattr(r.seat.harness, 'state', unreadable)
    else:
        monkeypatch.setattr(r.seat, '_join_retained', lambda record, launched: False)
    assert fresh_handoff._record_state(r.seat) is None
    found, reason = standing_now(r)
    assert found == older and hand.id in reason


def test_a_used_handoff_keeps_nothing_standing(world):
    """The older request's open handoff, not stale, stands until it is spent: once the compaction journal's used
    names it, it keeps nothing standing and is never taken as live again."""
    r = world
    older, hand = older_answered(r, stale=False)
    assert standing_now(r)[0] == older
    data = compaction.new()
    data['used'].append(hand.id)
    with post.admission(r.svc.runtime, 'worker'):
        compaction.save(r.svc.runtime, 'worker', data)
    assert standing_now(r) is None


def test_the_yield_names_an_earlier_request_as_already_in_progress(world):
    """A stage whose own request is still open giving way to a request older than it says so in fixed words, never
    'the later request'; the words for a later request are as before."""
    r = world
    older = later_request(r, 'spock')
    answered_and_closed(r, older)
    assert stage(r).disposition == 'staged'
    [order] = record_size_orders(r)
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    with post.admission(r.svc.runtime, 'worker'):
        fresh_handoff._yield(r.svc, r.seat, data, order, older)
    [notice] = [m for m in r.svc.store.replies(order) if m.kind == 'report']
    assert notice.body == fresh_handoff.GAVE_WAY_EARLIER.format(name='worker', request=older.id)
    assert 'later request' not in notice.body and not r.svc.store.is_open(order)
    assert fresh_handoff.GAVE_WAY_LATER.format(name='worker', request='ord-x') == (
        'worker: this request gave way to the later request ord-x, which is the one to answer.')


# --- the record-size post and a threshold request saved before a cut ---------------------------------------------

def test_the_record_size_post_retires_a_threshold_request_saved_and_never_posted(world, monkeypatch):
    """The compaction journal saved its threshold request and was cut before its post; the record-size request is then
    posted (nothing on file stands against it). Its post admission recovers the journal first (admitting) and, with the
    record-size request being posted, retires the saved threshold request unposted, durably: one request, never two."""
    r = world
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda runtime, name: r.seat)
    unposted = r.svc.store.prepare('order', post.SHIP, 'worker', compaction.threshold_body(),
                                   subject=handoff_refresh.SUBJECT)
    data = compaction.new()
    data.update(request=unposted.to_json(), protocol_requests=[unposted.id], intents=[unposted.to_json()])
    with post.admission(r.svc.runtime, 'worker'):
        compaction.save(r.svc.runtime, 'worker', data)
    assert stage(r).disposition == 'staged'
    [order] = record_size_orders(r)
    journal = compaction.load(r.svc.runtime, 'worker')
    assert journal['request'] is None and journal['withheld'] == [unposted.id] and journal['intents'] == []
    assert unposted.id not in {m.id for m in r.svc.store.all()} and open_requests(r) == [order]
