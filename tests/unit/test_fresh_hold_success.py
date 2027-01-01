"""A fresh start's delivery hold ends once that start has succeeded, on every route that takes one (delivery_hold).

Success is read from the same facts on every route: the hold's own request and handoff, its launch the old launch the
start ended, a complete and distinct launch recorded for the successor, the hold's own boot, and, where the route
creates a use of the request (the counted act, compaction's own start), that use saved done, read again from its
record. That settles the hold taken on entry and nothing more: its done state proves no choice of the start's opening,
which is the carriage's own, read here apart from what the carriage's index carries. A failed start keeps each route's
failure as before; a hold of another launch, request, handoff or boot is never ended; a missing use never makes a start
uncounted; an automatic start under a compaction hold of its ending launch is refused before its stop, as on base.
Generated records and stood-in launches only: the worlds of tests/unit/test_compaction_protocol.py,
tests/unit/test_delivery_hold.py and tests/unit/test_crew_ready_at_break.py."""

from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import compaction, delivery_hold, end_proof, fresh_handoff, handoff_refresh, post, servicectl
from quarterdeck.seat import FreshPreflight
from quarterdeck.ship import ShipError

from .test_approved_fresh_start import _forbid, _stub_known_gates
from .test_compaction_protocol import world  # noqa: F401  (the fixture under held, and the refresh-only world)
from .test_crew_ready_at_break import answered, asked, clearance, crew, posted, threshold  # noqa: F401
from .test_delivery_hold import handoff, held, ordinary, state, waiting  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def successor(seat):
    """The successor's launch, recorded as a start records it: the same file, a later launch."""
    path = seat.trusted / 'launch.json'
    data = json.loads(path.read_text())
    path.write_text(json.dumps(dict(data, pid=data['pid'] + 1, at='2031-01-01T00:00:00+00:00')))


def relaunch(seat, **fields):
    """The seat's launch file with only FIELDS changed, as a launch whose other parts stay the old one's."""
    path = seat.trusted / 'launch.json'
    path.write_text(json.dumps(dict(json.loads(path.read_text()), **fields)))


def use(w, hand, phase, *, launch, seat=None, request=None):
    """A use record of the request in its own file, as the counted act or compaction's start writes it: its seat,
    order, handoff and the launch it started from (compaction.key_for's form)."""
    runtime, request = w.svc.runtime, request or w.request.id
    handoff_refresh.folder(runtime).mkdir(parents=True, exist_ok=True)
    (handoff_refresh.folder(runtime) / f'{request}.json').write_text(json.dumps(dict(
        version=1, seat=seat or w.seat.name, order=request, handoff=hand, phase=phase, at=post.now().isoformat(),
        why='compactions', launch=None if launch is None else dict(launch, harness='synthetic'))))


def hold_bytes(w):
    return delivery_hold.path(w.svc.runtime, w.seat.name).read_bytes()


# -- the delivery hold's own boundary ---------------------------------------------------------------------------------

def test_an_uncounted_start_that_records_its_successor_ends_its_hold_at_once_and_later_posts_go_on(held):  # noqa: F811  (the imported fixture)
    w = held
    hand = handoff(w)
    before = ordinary(w, 'Synthetic work held for the successor')
    with delivery_hold.taken_into(w.svc.runtime, w.seat.name) as taken:
        assert taken['state'] == 'taken' and before.id not in waiting(w)
        successor(w.seat)
    assert state(w)['state'] == 'done' and state(w)['handoff'] == hand.id
    later = ordinary(w, 'Synthetic work posted after the start')
    assert later.id in waiting(w), 'a post after the start is delivered at once'
    assert not delivery_hold.holds(w.svc.runtime, w.svc.store, w.seat.name, later, now=post.now())


def test_an_uncounted_start_with_no_successor_recorded_is_not_proved_and_keeps_its_hold(held):  # noqa: F811  (the imported fixture)
    w = held
    handoff(w)
    with delivery_hold.taken_into(w.svc.runtime, w.seat.name):
        pass  # returned, but no new launch is on file
    assert state(w)['state'] == 'taken', 'a return alone proves nothing'


def test_a_failed_start_keeps_its_failure_as_before(held):  # noqa: F811  (the imported fixture)
    w = held
    handoff(w)
    with pytest.raises(ShipError):
        with delivery_hold.taken_into(w.svc.runtime, w.seat.name):
            successor(w.seat)
            raise ShipError('synthetic start failure')
    assert state(w)['state'] == 'failed'


@pytest.mark.parametrize('saved', ['done', 'starting', 'failed', 'absent', 'unreadable'])
def test_a_counted_start_ends_its_hold_only_once_its_use_is_saved_done(held, saved):  # noqa: F811  (the imported fixture)
    """The counted start's return leaves its hold taken; its act ends it at its own boundary, only on the use saved
    done in its record. A use not saved (absent, unreadable, still starting, failed) leaves the hold as it is."""
    w = held
    hand = handoff(w)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    with delivery_hold.taken_into(w.svc.runtime, w.seat.name, counted=True):
        successor(w.seat)
    assert state(w)['state'] == 'taken', 'never on the return alone'
    if saved == 'unreadable':
        handoff_refresh.folder(w.svc.runtime).mkdir(parents=True, exist_ok=True)
        (handoff_refresh.folder(w.svc.runtime) / f'{w.request.id}.json').write_text('{not json')
    elif saved != 'absent':
        use(w, hand.id, saved, launch=old)
    before = hold_bytes(w)
    ended = delivery_hold.settle_success(w.svc.runtime, w.seat.name, request=w.request.id, handoff=hand.id,
                                         old_launch=old, counted=True)
    if saved == 'done':
        assert ended['state'] == 'done' and state(w)['state'] == 'done'
    else:
        assert ended is None and hold_bytes(w) == before


@pytest.mark.parametrize('other', ['launch', 'request', 'handoff', 'boot', 'no successor'])
def test_a_hold_of_another_launch_request_handoff_or_boot_is_never_ended(held, monkeypatch, other):  # noqa: F811  (the imported fixture)
    w = held
    hand = handoff(w)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    use(w, hand.id, 'done', launch=old)
    if other != 'no successor':
        successor(w.seat)
    claim = dict(request=w.request.id, handoff=hand.id, old_launch=old)
    if other == 'launch':
        claim['old_launch'] = dict(old, pid=old['pid'] + 7)  # a start that ended another launch than the hold's
    elif other == 'request':
        claim['request'] = 'ord-synthetic-other-request'
    elif other == 'handoff':
        claim['handoff'] = 'ord-synthetic-other-handoff'
    elif other == 'boot':
        monkeypatch.setattr(delivery_hold, 'boot', lambda: 'synthetic-other-boot')
    before = hold_bytes(w)
    for counted in (True, False):
        assert delivery_hold.settle_success(w.svc.runtime, w.seat.name, counted=counted, **claim) is None
    assert hold_bytes(w) == before and state(w)['state'] == 'holding'


@pytest.mark.parametrize('phase', ['starting', 'failed', 'refused', 'unreadable'])
def test_an_uncounted_start_with_a_use_of_its_request_on_record_not_done_is_not_proved(held, phase):  # noqa: F811  (the imported fixture)
    """A route that creates no use is uncounted by its own word, never by a missing record; a use of the request on
    record that is not done, or cannot be read, proves nothing either way, and the hold stays."""
    w = held
    hand = handoff(w)
    if phase == 'unreadable':
        handoff_refresh.folder(w.svc.runtime).mkdir(parents=True, exist_ok=True)
        (handoff_refresh.folder(w.svc.runtime) / f'{w.request.id}.json').write_text('{not json')
    else:
        use(w, hand.id, phase, launch=delivery_hold.launch(w.svc.runtime, w.seat.name))
    with delivery_hold.taken_into(w.svc.runtime, w.seat.name):
        successor(w.seat)
    assert state(w)['state'] == 'taken'


@pytest.mark.parametrize('foreign', ['seat', 'handoff', 'launch', 'launch missing', 'launch malformed'])
def test_a_done_use_of_the_same_request_that_is_not_this_start_s_own_proves_nothing(held, foreign):  # noqa: F811
    """Saved done, but another seat's, another handoff's or another launch's use of the same request, or one whose
    launch cannot be named: not this start's success, counted or uncounted, and the hold stays."""
    w = held
    hand = handoff(w)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    record = dict(launch=old)
    if foreign == 'seat':
        record['seat'] = 'synthetic-other-seat'
    elif foreign == 'handoff':
        record['hand'] = 'ord-synthetic-other-handoff'
    elif foreign == 'launch':
        record['launch'] = dict(old, pid=old['pid'] + 7)
    elif foreign == 'launch missing':
        record['launch'] = None
    else:
        record['launch'] = dict(old, pid=str(old['pid']))
    use(w, record.pop('hand', hand.id), 'done', **record)
    successor(w.seat)
    before = hold_bytes(w)
    for counted in (True, False):
        assert delivery_hold.settle_success(w.svc.runtime, w.seat.name, request=w.request.id, handoff=hand.id,
                                            old_launch=old, counted=counted) is None
    assert hold_bytes(w) == before


@pytest.mark.parametrize('field', ['pane', 'pid', 'at'])
def test_a_launch_with_a_missing_field_cannot_establish_success(held, field):  # noqa: F811
    w = held
    hand = handoff(w)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    successor(w.seat)
    path = w.seat.trusted / 'launch.json'
    path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != field}))
    assert delivery_hold.settle_success(w.svc.runtime, w.seat.name, request=w.request.id, handoff=hand.id,
                                        old_launch=old, counted=False) is None
    assert state(w)['state'] == 'holding'


@pytest.mark.parametrize('which', ['successor', 'old launch'])
def test_a_launch_time_that_is_not_a_time_establishes_nothing(held, which):  # noqa: F811
    """Read as seat.parse_launch reads it (datetime.fromisoformat): an old launch otherwise unchanged, with only its
    time changed to one that is not a time, is no distinct successor; nor is an old launch named with such a time."""
    w = held
    hand = handoff(w)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    use(w, hand.id, 'done', launch=old)
    claim = dict(request=w.request.id, handoff=hand.id, old_launch=old)
    if which == 'successor':
        relaunch(w.seat, at='synthetic not a time')
    else:
        successor(w.seat)
        claim['old_launch'] = dict(old, at='synthetic not a time')
    before = hold_bytes(w)
    for counted in (True, False):
        assert delivery_hold.settle_success(w.svc.runtime, w.seat.name, counted=counted, **claim) is None
    assert hold_bytes(w) == before and state(w)['state'] == 'holding'


def test_a_log_that_cannot_be_written_never_undoes_a_settled_hold(held, monkeypatch):  # noqa: F811
    w = held
    hand = handoff(w)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    successor(w.seat)

    def broken(*args, **kwargs):
        raise OSError('synthetic log failure')
    monkeypatch.setattr(servicectl, 'append_log', broken)
    ended = delivery_hold.settle_success(w.svc.runtime, w.seat.name, request=w.request.id, handoff=hand.id,
                                         old_launch=old, counted=False)
    assert ended['state'] == 'done' and state(w)['state'] == 'done'


def test_a_busy_post_leaves_a_succeeded_hold_to_its_own_expiry(held, monkeypatch):  # noqa: F811  (the imported fixture)
    from quarterdeck import ship_locks
    w = held
    hand = handoff(w)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    successor(w.seat)
    before = hold_bytes(w)

    def busy(*args, **kwargs):
        raise ship_locks.Busy('synthetic busy post')
    monkeypatch.setattr(post, 'admission', busy)
    assert delivery_hold.settle_success(w.svc.runtime, w.seat.name, request=w.request.id, handoff=hand.id,
                                        old_launch=old, counted=False) is None
    assert hold_bytes(w) == before


# -- the uncounted routes through their real callers ------------------------------------------------------------------
# Done settles the hold taken on entry, and nothing more: the start's opening is its carriage's own choice, read here as
# the start computed it, and apart from it what the carriage's index rows name. Neither is claimed from the other.

def stand_ins(w, monkeypatch):
    """The hold's two stand-ins, as the held fixture gives them: the seat lookup and the pane ancestry."""
    monkeypatch.setattr(delivery_hold, '_seat', lambda ship, name: w.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda runtime, name: w.seat)


def refresh_held(w):
    """A refresh-owned hold of the current launch in a world with no compaction journal at all: the ship's refresh
    request, the seat's handoff answering it, and the hold armed for them as delivery_hold.arm arms it."""
    assert compaction.load(w.svc.runtime, w.seat.name) is None, 'a refresh-only world: no compaction journal'
    request = w.svc.store.new('order', post.SHIP, w.seat.name, 'Synthetic refresh request',
                              subject=handoff_refresh.SUBJECT)
    hand = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic refresh handoff', re=request.id)
    w.svc.store.write(hand)  # as the handoff helper files it: prepared, then written
    data = delivery_hold.arm(w.svc.runtime, w.svc.store, hand, request, owner='refresh', operator='operator',
                             now=post.now())
    assert data is not None and (data['owner'], data['state'], data['handoff']) == ('refresh', 'holding', hand.id)
    return request, hand


def self_order(w, monkeypatch, body, *, at, marked=False):
    """An open self-order posted at AT. A later AT moves the world's clock on to it; an earlier one leaves the clock as
    it was. MARKED files it as a handoff (post.HANDOFF_SPEED), as qd post order --handoff does."""
    now = post.now
    monkeypatch.setattr(post, 'now', lambda: at)
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, body)
    if marked:
        message = replace(message, speed=post.HANDOFF_SPEED)
    w.svc.store.write(message)
    monkeypatch.setattr(post, 'now', now if at <= now() else (lambda: max(now(), at)))
    assert post.marked_handoff(w.svc.runtime, message) is marked
    return message


def opened(w, monkeypatch):
    """Each carriage the start's own launch computes, as it computed it: the real carriage_preview, which the world's
    launch reaches through first_message, recorded only while that launch runs and returned unchanged."""
    seen, inside = [], []
    preview, up = w.seat.carriage_preview, w.seat._up

    def recorded(*args, **kwargs):
        carriage = preview(*args, **kwargs)
        if inside:
            seen.append(carriage)
        return carriage

    def launching(*args, **kwargs):
        inside.append(True)
        try:
            return up(*args, **kwargs)
        finally:
            inside.pop()
    monkeypatch.setattr(w.seat, 'carriage_preview', recorded)
    monkeypatch.setattr(w.seat, '_up', launching)
    return seen


def opens_with(carriage, chosen, candidates):
    """The carriage's opening is CHOSEN, typed whole exactly as the carriage types its handoff (post.typed, whose
    envelope names a message by its short id alone), and no other candidate's body is in it. The index is read apart,
    by full ids (indexed)."""
    assert carriage.text == post.typed([chosen], whole=True)
    for other in candidates:
        if other is not chosen:
            assert other.body not in carriage.text, 'a candidate not chosen is not opened'


def indexed(carriage):
    """Each open message the carriage's index rows list, by its row: the row's root and its active members, as
    post_threads.index_rows lists them. Membership in the index only, never a use or a publication."""
    return {member: row.id for row in carriage.rows for member in (row.id, *row.active)}


@pytest.mark.parametrize('opening', ['held', 'newer', 'marked older'])
def test_an_automatic_fresh_start_under_a_refresh_hold_ends_it_done_whatever_its_opening_selects(
        world, monkeypatch, opening):  # noqa: F811  (the imported fixture)
    """S1. The route of an automatic recovery: seat.fresh under end_proof.automatic, as refusal.py and the service's
    after-order start call it, unbound and unstaged, so the carriage asks current_reply, and a refresh-owned hold is not
    the compaction hold that reply guards. The world's stop is its stand-in; its launch computes the real carriage and
    records a distinct successor. The hold ends done, and the opening is the carriage's own: a marked self-order first,
    else the newest, with the held handoff in the index whichever it opens with."""
    w = world
    stand_ins(w, monkeypatch)
    request, hand = refresh_held(w)
    older = self_order(w, monkeypatch, 'Synthetic older marked self-order', at=hand.at - timedelta(seconds=1),
                       marked=True) if opening == 'marked older' else None
    newer = self_order(w, monkeypatch, 'Synthetic newer self-order', at=hand.at + timedelta(seconds=1)) \
        if opening == 'newer' else None
    seen = opened(w, monkeypatch)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    with end_proof.automatic():
        w.seat.fresh()
    assert 'fresh' in w.calls and delivery_hold.launch(w.svc.runtime, w.seat.name) != old
    ended = state(w)
    assert (ended['state'], ended['request'], ended['handoff']) == ('done', request.id, hand.id)
    assert ended['owner'] == 'refresh'
    [carriage] = seen
    chosen = older or newer or hand
    opens_with(carriage, chosen, [m for m in (older, hand, newer) if m is not None])
    rows = indexed(carriage)
    assert rows[hand.id] == request.id, "the held handoff is listed in its request's row"
    assert rows[chosen.id] == (request.id if chosen is hand else chosen.id), 'the opening is listed in the index too'
    if chosen is not hand:
        assert hand.body not in carriage.text, 'the held handoff is indexed, not opened'


@pytest.mark.parametrize('outcome', ['failed', 'no successor'])
def test_an_automatic_fresh_start_under_a_refresh_hold_that_fails_or_records_no_successor_does_not_end_it_done(
        world, monkeypatch, outcome):  # noqa: F811  (the imported fixture)
    """S1's other outcomes: a launch that raises after computing its real carriage leaves the hold failed, as ever; one
    that returns with no successor's launch on file proves nothing, and the hold stays taken."""
    w = world
    stand_ins(w, monkeypatch)
    _, hand = refresh_held(w)

    def start(resume=True, *, observation=None, target=None):
        w.seat.first_message()  # the start's real carriage, as the world's launch computes it
        if outcome == 'failed':
            raise ShipError('synthetic launch failure')
        return 'synthetic launch with no successor recorded'
    monkeypatch.setattr(w.seat, '_up', start)
    with end_proof.automatic():
        if outcome == 'failed':
            with pytest.raises(ShipError, match='synthetic launch failure'):
                w.seat.fresh()
        else:
            w.seat.fresh()
    assert (state(w)['state'], state(w)['handoff']) == ('failed' if outcome == 'failed' else 'taken', hand.id)


@pytest.mark.parametrize('opening', ['held', 'newer', 'marked older'])
def test_a_staged_start_on_a_chosen_pool_ends_its_hold_done_whatever_its_opening_selects(
        held, monkeypatch, opening):  # noqa: F811  (the imported fixture)
    """S2. The real caller of a start on a chosen pool: fresh_handoff.request with the pool chosen and an immediate
    start (a walled program's move), staged into _fresh_on_pool by fresh_handoff._start, with the compaction-owned hold
    of the ending launch holding. Staged, the carriage does not ask current_reply. The world's stop is its stand-in;
    its launch computes the real carriage and records a distinct successor. The hold ends done. No record-size request
    proves a handoff on this launch, and the held reply is a publication from an open turn, never a reported answer:
    so no self-order is opened as the handoff, marked or not. The move goes ahead with the open index
    alone, every candidate and the held reply in it, and names the missing handoff."""
    w = held
    hand = handoff(w)
    older = self_order(w, monkeypatch, 'Synthetic older marked self-order', at=hand.at - timedelta(seconds=1),
                       marked=True) if opening == 'marked older' else None
    newer = self_order(w, monkeypatch, 'Synthetic newer self-order', at=hand.at + timedelta(seconds=1)) \
        if opening == 'newer' else None
    assert (state(w)['state'], state(w)['owner'], state(w)['handoff']) == ('holding', 'compaction', hand.id)
    seen = opened(w, monkeypatch)
    old = delivery_hold.launch(w.svc.runtime, w.seat.name)
    result = fresh_handoff.request(w.seat, reason='synthetic wall', pool=w.seat.pool.name, service=w.svc)
    assert result.disposition == 'started', result.proof
    assert 'fresh' in w.calls and delivery_hold.launch(w.svc.runtime, w.seat.name) != old
    assert fresh_handoff.load(w.svc.runtime, w.seat.name)['phase'] == 'done'
    ended = state(w)
    assert (ended['state'], ended['request'], ended['handoff']) == ('done', w.request.id, hand.id)
    [carriage] = seen
    assert carriage.text is None, 'no self-order is opened as the handoff'
    assert 'qd > no handoff carried: no record-size handoff was asked on this launch' in carriage.header
    rows = indexed(carriage)
    assert rows[hand.id] == w.request.id, "the held reply is listed in its compaction request's row"
    if newer is not None:
        assert rows[newer.id] == newer.id, 'the newer self-order is listed in its own row, not opened'
    if older is not None:
        assert older.id in rows, 'the marked older self-order is listed in the index, not opened'


@pytest.mark.parametrize('outcome', ['failed', 'no successor'])
def test_a_staged_start_that_fails_or_records_no_successor_does_not_end_its_hold_done(
        held, monkeypatch, outcome):  # noqa: F811  (the imported fixture)
    """S2's other outcomes: a launch that raises after computing its real carriage leaves the hold failed and the
    handoff's start failed, as ever; one that returns with no successor's launch on file proves nothing, and the hold
    stays taken."""
    w = held
    hand = handoff(w)

    def start(resume=True, *, observation=None, target=None):
        w.seat.first_message()  # the start's real carriage, as the world's launch computes it
        if outcome == 'failed':
            raise ShipError('synthetic launch failure')
        return 'synthetic launch with no successor recorded'
    monkeypatch.setattr(w.seat, '_up', start)
    result = fresh_handoff.request(w.seat, reason='synthetic wall', pool=w.seat.pool.name, service=w.svc)
    if outcome == 'failed':
        assert result.disposition == 'start-failed', result.proof
        assert fresh_handoff.load(w.svc.runtime, w.seat.name)['phase'] == 'failed'
    else:
        assert result.disposition == 'started', result.proof
    assert (state(w)['state'], state(w)['handoff']) == ('failed' if outcome == 'failed' else 'taken', hand.id)


def test_an_automatic_fresh_start_under_a_compaction_hold_of_its_ending_launch_is_refused_before_its_stop(
        held, monkeypatch):  # noqa: F811  (the imported fixture)
    """Kept as on base. seat.fresh under end_proof.automatic, with the real stop (Seat._down) and its preview
    (_end_down's _preflight_fresh) in place of the world's stand-in stop, retirement forbidden. The start takes the
    hold on entry (taken_into), so its own carriage preview reads it taken: ReplyHeld 'a start not yet settled', raised
    as FreshPreflight before retirement. The hold ends failed and nothing is launched."""
    w = held
    handoff(w)
    assert (state(w)['state'], state(w)['owner']) == ('holding', 'compaction')
    _stub_known_gates(monkeypatch, w.seat)
    monkeypatch.delattr(w.seat, '_down')  # the real stop, Seat._down, and so _end_down and its preview
    monkeypatch.setattr(w.seat, '_retire_window', _forbid('retirement'))
    with end_proof.automatic():
        with pytest.raises(FreshPreflight, match='start not yet settled') as caught:
            w.seat.fresh()
    assert isinstance(caught.value.__cause__, compaction.ReplyHeld)
    assert w.seat._retirement_attempted is False
    assert 'fresh' not in w.calls and state(w)['state'] == 'failed'


# -- compaction's own start (the route that never ended its hold) -----------------------------------------------------

def held_now(w):
    return delivery_hold.load(w.runtime, w.seat.name)


def test_compaction_s_automatic_start_ends_its_hold_once_it_has_succeeded(crew):  # noqa: F811  (the imported fixture)
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    assert held_now(w)['state'] == 'holding' and held_now(w)['owner'] == 'compaction'
    w.source[0].finish()
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh']
    [record] = [u for u in handoff_refresh.records(w.runtime) if u['order'] == request.id]
    assert record['phase'] == 'done'
    after = held_now(w)
    assert (after['state'], after['request'], after['handoff']) == ('done', request.id, hand.id)
    later = w.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic work after the start')
    assert not delivery_hold.holds(w.runtime, w.store, w.seat.name, later, now=post.now())


def test_compaction_s_start_with_a_log_that_cannot_be_written_still_settles(crew, monkeypatch):  # noqa: F811
    w = crew
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()
    real = servicectl.append_log

    def broken(runtime, event, **fields):
        if event == 'delivery-hold':
            raise OSError('synthetic log failure')
        return real(runtime, event, **fields)
    monkeypatch.setattr(servicectl, 'append_log', broken)
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh']
    [record] = [u for u in handoff_refresh.records(w.runtime) if u['order'] == request.id]
    assert record['phase'] == 'done' and held_now(w)['state'] == 'done'


def test_compaction_s_start_that_fails_keeps_its_hold_as_before(crew, monkeypatch):  # noqa: F811  (the imported fixture)
    w = crew
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()

    def up(*args, **kwargs):
        w.calls.append('fresh')
        raise ShipError('synthetic start failure')
    monkeypatch.setattr(w.seat, '_up', up)
    try:
        compaction.tick(w.seat)
    except ShipError:
        pass  # whether the pass shows it or raises it, the start failed after its claim
    assert w.calls == ['down', 'fresh']
    [record] = [u for u in handoff_refresh.records(w.runtime) if u['order'] == request.id]
    assert record['phase'] == 'failed'
    assert held_now(w)['state'] == 'holding', 'a failed start keeps it, as now'


@pytest.mark.parametrize('lost', ['save failed', 'another wrote done'])
def test_compaction_s_start_settles_only_on_its_own_success(crew, monkeypatch, lost):  # noqa: F811
    """compaction.settle_use returns the original use unchanged when its save fails or the record is no longer its
    own, even with a done use on disk that another writer left: the route's own success is not established, and the
    hold is left to its own expiry."""
    w = crew
    request = threshold(w)
    clearance(w, request)
    w.source[0].finish()
    settle = compaction.settle_use

    def unsaved(seat, record, phase, **kw):
        if phase != 'done':
            return settle(seat, record, phase, **kw)
        if lost == 'another wrote done':
            handoff_refresh._save(seat.ship.runtime, dict(record, phase='done'))  # the same identity, not its own save
        return record
    monkeypatch.setattr(compaction, 'settle_use', unsaved)
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh']
    assert held_now(w)['state'] == 'holding'


# -- the counted act's own boundary (the service's requested start, a counted route) ---------------------------------

@pytest.mark.parametrize('save', ['saved', 'save fails'])
def test_the_counted_act_ends_its_hold_only_after_its_use_is_saved_done(crew, monkeypatch, save):  # noqa: F811  (the imported fixture)
    w = crew
    request = asked(w)
    hand, _ = answered(w, request)
    assert held_now(w)['state'] == 'holding' and held_now(w)['owner'] == 'refresh'
    if save == 'save fails':
        real = handoff_refresh._save

        def failing(runtime, record):
            if record.get('phase') == 'done':
                raise OSError('synthetic save failure')
            return real(runtime, record)
        monkeypatch.setattr(handoff_refresh, '_save', failing)
    w.source[0].finish()
    w.svc.requested_starts()
    w.svc.requests()
    assert w.calls == ['down', 'fresh']
    if save == 'saved':
        assert (held_now(w)['state'], held_now(w)['handoff']) == ('done', hand.id)
    else:
        assert held_now(w)['state'] == 'taken', 'a return alone, its use not saved done, proves nothing'


# -- the drop-held words, from the same facts --------------------------------------------------------------------------

def file_scan(w):
    """Complete one cooperative scan, even when its time budget runs out before the first drop."""
    for _ in range(1000):
        w.svc.file_drops()
        if w.svc.drop_filer.steps is None:
            return
    pytest.fail('filing scan did not finish')


def drop_events(w):
    try:
        lines = w.svc.log_path.read_text().splitlines()
    except FileNotFoundError:
        return []
    return [event for event in map(json.loads, lines) if event.get('event') == 'drop-held']


@pytest.mark.parametrize('when', ['reserved before the start', 'after the start succeeded', 'its use not this start'])
def test_a_held_drop_says_the_start_has_succeeded_only_once_it_has(crew, when):  # noqa: F811
    """Words only, on the service's own drop-held event and the status line alike: the stored reason, the hold's key
    and its matching stay the fixed reason's, and the drop stays held either way. 'its use not this start': the start
    succeeded, but the done use on record names another handoff than the journal's, so success is not proved."""
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    if when != 'reserved before the start':
        w.source[0].finish()
        compaction.tick(w.seat)
        assert held_now(w)['state'] == 'done'
        assert compaction.load(w.runtime, w.seat.name)['transition'] is not None, 'not yet settled by a later pass'
    if when == 'its use not this start':
        path = handoff_refresh.folder(w.runtime) / f'{request.id}.json'
        path.write_text(json.dumps(dict(json.loads(path.read_text()), handoff='ord-synthetic-other-handoff')))
    closing = w.store.prepare('report', w.seat.name, post.SHIP, 'Synthetic closure of its handoff', re=hand.id)
    post.write_drop(w.runtime, closing)
    file_scan(w)
    [stored] = (w.runtime / 'post' / 'drop-holds').glob('*.json')
    assert json.loads(stored.read_text())['reason'] == post.DROP_ADMISSION_REASON
    [event] = drop_events(w)
    [line] = post.drop_alarms(w.runtime, seats={w.seat.name})
    assert event['folder'] == f'drop/{w.seat.name}'
    if when == 'after the start succeeded':
        assert event['reason'] == post.drop_admission_words(w.runtime, w.seat.name)
        assert 'that start has succeeded' in event['reason'] and 'that start has succeeded' in line
        assert 'stays open for the successor' not in event['reason'] and 'reserved for the seat' not in line
    else:
        assert event['reason'] == post.DROP_ADMISSION_REASON, 'before success the fixed reason, as ever'
        assert ("it would close the handoff reserved for the seat's fresh start; filed by itself after that start"
                in line)
    file_scan(w)
    assert len(drop_events(w)) == 1, 'held and logged once'


def test_a_successor_whose_launch_time_is_not_a_time_is_never_told_as_succeeded(crew):  # noqa: F811
    """The same reading for the words: the start succeeded, then the launch on file keeps its pane and process but
    names no time; the facts no longer prove it, so the event and the status line say what they said before."""
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    compaction.tick(w.seat)
    assert compaction.start_succeeded(w.runtime, w.seat.name)
    relaunch(w.seat, at='synthetic not a time')
    assert not compaction.start_succeeded(w.runtime, w.seat.name)
    folder = f'drop/{w.seat.name}'
    assert post.drop_event_reason(w.runtime, folder, post.DROP_ADMISSION_REASON) == post.DROP_ADMISSION_REASON
    assert 'reserved for the seat' in post.drop_admission_words(w.runtime, w.seat.name)


def test_one_drop_held_event_reads_its_facts_once(crew, monkeypatch):  # noqa: F811
    """One observation per rendered event: a start read as succeeded is told so, even if a second read (the transition
    settled in between) would read otherwise. The stored reason and key stay the fixed ones."""
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    compaction.tick(w.seat)
    w.svc.drop_filer = post.FilingSlice(operations=1)  # force the yield before the seat's first drop
    readings = iter([True, False, False])
    calls = []

    def once(runtime, name):
        calls.append(name)
        return next(readings)
    monkeypatch.setattr(compaction, 'start_succeeded', once)
    closing = w.store.prepare('report', w.seat.name, post.SHIP, 'Synthetic closure of its handoff', re=hand.id)
    post.write_drop(w.runtime, closing)
    file_scan(w)
    [event] = drop_events(w)
    assert event['reason'] == post.drop_admission_words(w.runtime, w.seat.name, succeeded=True)
    assert calls == [w.seat.name], 'one reading for the event'
    [stored] = (w.runtime / 'post' / 'drop-holds').glob('*.json')
    assert json.loads(stored.read_text())['reason'] == post.DROP_ADMISSION_REASON


@pytest.mark.parametrize('old_hold', ['inactive after a busy post', 'expired after a busy post'])
def test_a_succeeded_start_whose_hold_was_not_ended_is_still_told_as_succeeded(crew, monkeypatch, old_hold):  # noqa: F811
    """The busy exception (every route): the post stays busy for the whole bounded reacquisition after success, so the
    old hold is left, now inactive (its launch is no longer the seat's), to its normal expiry. The start is still a
    success, and the event and the status line say so, with the journal's transition still pending: they speak of
    the report waiting to be filed, never of a successor waiting, of delivery held, or of how the old hold ended."""
    from quarterdeck import ship_locks
    w = crew
    request = threshold(w)
    hand, _ = clearance(w, request)
    w.source[0].finish()
    real = delivery_hold.settle_success

    def busy(*args, **kwargs):
        raise ship_locks.Busy('synthetic busy post')

    def settle_while_busy(*args, **kwargs):
        with monkeypatch.context() as scoped:
            scoped.setattr(post, 'admission', busy)
            return real(*args, **kwargs)
    monkeypatch.setattr(delivery_hold, 'settle_success', settle_while_busy)
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh']
    assert held_now(w)['state'] == 'holding', 'left as it was by the busy post'
    if old_hold == 'expired after a busy post':
        w.clock.offset += delivery_hold.HOLD + timedelta(minutes=1)
        delivery_hold.settle_expiry(w.svc, w.seat.name)
        assert held_now(w)['state'] == 'expired'
    assert delivery_hold.active(w.runtime, w.store, w.seat.name, now=post.now()) is None, 'inactive: nothing held'
    assert delivery_hold.status(w.runtime, [w.seat.name], now=post.now()) == []
    assert compaction.load(w.runtime, w.seat.name)['transition'] is not None, 'the transition still pending'
    closing = w.store.prepare('report', w.seat.name, post.SHIP, 'Synthetic closure of its handoff', re=hand.id)
    post.write_drop(w.runtime, closing)
    file_scan(w)
    [event] = drop_events(w)
    [line] = post.drop_alarms(w.runtime, seats={w.seat.name})
    assert event['reason'] == post.drop_admission_words(w.runtime, w.seat.name, succeeded=True)
    assert line == f"post drop held: drop/{w.seat.name}: {event['reason']}"
    for words in (event['reason'], line):
        assert 'that start has succeeded' in words and 'this report is filed by itself' in words
        assert not any(wrong in words for wrong in ('successor', 'deliver', 'held for', 'waits', 'waiting', 'done',
                                                    'expired', 'reserved for the seat'))
    [stored] = (w.runtime / 'post' / 'drop-holds').glob('*.json')
    assert json.loads(stored.read_text())['reason'] == post.DROP_ADMISSION_REASON
