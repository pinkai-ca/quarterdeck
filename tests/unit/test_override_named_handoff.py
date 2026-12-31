"""A counted reply outlives its delivery hold's expiry; a systems seat's stop for a fresh start names its reply.

The sequence, on the Codex stand-in of test_counted_stop_recovery:
- an earlier self-handoff of the same launch, never attempted;
- the threshold request and its counted reply, with the clearance, in one closed turn;
- the clearance waiting on a screen the ship cannot read;
- the hold's window ending with no start taking it, through the hold's own expiry (_expire_locked);
- the ship's refresh refused;
- `qd down --override --handoff` keeping that reply, which the next fresh start then carries.
The turn is genuinely unchanged throughout: the record proves the reply and its report in its last turn, and no
later turn. Before this change the expiry alone brought the never-attempted posts back into the clearance's binding
(compaction.incoming), so the tick released the reply and the ship asked again over it. Controls: a post actually
delivered still makes the binding stale; a newer request refuses the named stop before anything changes; a check
failing at the last binding refuses there and voids nothing; and the unnamed stop voids as before, saying why.

The record-size case, on test_record_size_refusal's staged seat: a stop named for that handoff is refused before
anything changes, since fresh_handoff's start alone carries it; the unnamed stop is unchanged.

Generated stand-ins only: no live seat, program, account or tmux server is touched, and no message text of any seat
is used.
"""

from datetime import timedelta
import hashlib
import json

import pytest

from quarterdeck import compaction, delivery_hold, handoff_refresh, override_stop, post, ship_locks
from quarterdeck.caller_seat import Caller
from quarterdeck.harness.base import Screen
from quarterdeck.seat import BUSY_WORDS, TransitionBusy
from quarterdeck.ship import ShipError

from .test_counted_stop_recovery import PROOF, SYSTEMS, codex, counted, fresh_opening, outcome_reports, refused
from .test_cross_program_failover import running, usage  # noqa: F401 - the staged seat's fixtures
from .test_record_size_refusal import reported, staged  # noqa: F401
from .test_restart_input_proof import direct_fresh, publish_reply, went_ahead

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

UNREAD = 'synthetic unread form'  # a screen whose form is not read at all
FOR_FRESH = 'fresh on its handoff after the refresh was refused (screen unread)'


def old_incoming(runtime, store, name, request):
    """compaction.incoming as it read before this change: held posts left out only while the hold holds."""
    excluded = {post.Message.from_json(request).id}
    data = compaction.load(runtime, name)
    if data and data.get('reserved'):
        excluded.add(data['reserved'])
    held = delivery_hold.in_force(runtime, store, name)
    if held is not None:
        attempted = post.Attempts(runtime).latest()
        excluded |= {m.id for m in store.for_seat(name)
                     if delivery_hold.ordinary(m, held) and m.id != held['handoff'] and m.id not in attempted}
    ids = [m.id for m in store.for_seat(name) if m.kind != 'ack' and m.id not in excluded]
    return hashlib.sha256(json.dumps(ids).encode()).hexdigest()


def unchanged_turn(r, reply, report):
    """The record proves the reply and its report in its last, closed turn, and no turn after the report."""
    state = r.seat.harness.state(r.source.path)
    assert state.turn_open is False
    assert compaction.posted_in_last_turn(state, reply.at, report.at)
    assert not compaction.later_turn(state, report.at)


def until_expiry(r, monkeypatch):
    """The sequence up to the expiry: the earlier self-handoff, the counted reply and clearance, the wait on an unread
    screen, then the hold's own expiry with no start taking it. Returns what the rest of the sequence reads."""
    runtime = r.ship.runtime
    store = post.Store(runtime)
    earlier = store.new('order', 'worker', 'worker', 'Synthetic earlier handoff', subject='Synthetic earlier')
    order, reply = counted(r, monkeypatch)
    report = next(m for m in store.replies(order) if (m.kind, m.sender, m.to) == ('report', 'worker', post.SHIP))
    r.live['text'] = ''
    r.live['screens'] = [Screen('synthetic', '', working=None, unknown=UNREAD)]
    compaction.tick(r.seat)  # the clearance arms on the unread screen and waits within the hold
    data = compaction.load(runtime, 'worker')
    intent = data['attestation']
    assert data['reserved'] == reply.id and intent['form'] == 'clearance' and intent.get('waiting'), data
    assert earlier.id in delivery_hold.unreached(runtime, store, 'worker')
    assert old_incoming(runtime, store, 'worker', data['request']) == intent['binding']['incoming']
    hold = delivery_hold.load(runtime, 'worker')
    assert hold['state'] == 'holding' and hold['handoff'] == reply.id
    shift = delivery_hold._moment(hold['until']) - post.now() + timedelta(seconds=15)
    real_now = post.now
    monkeypatch.setattr(post, 'now', lambda: real_now() + shift)
    with post.admission(runtime, 'worker'):  # the hold's own expiry, as Service.deliveries settles it (settle_expiry)
        delivery_hold._expire_locked(runtime, 'worker', delivery_hold.load(runtime, 'worker'), now=post.now())
    hold = delivery_hold.load(runtime, 'worker')
    assert hold['state'] == 'expired' and not hold.get('started') and delivery_hold.published_reply(hold) is None
    assert delivery_hold.lapsed_reply(hold) == reply.id
    unchanged_turn(r, reply, report)
    return store, earlier, order, reply, report, intent['binding']


def new_requests(store, order):
    return [m for m in store.for_seat('worker') if m.sender == post.SHIP and m.kind == 'order' and m.id != order.id
            and m.at > order.at]


def test_a_counted_reply_outlives_its_hold_and_the_named_stop_keeps_and_carries_it(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    store, earlier, order, reply, report, binding = until_expiry(r, monkeypatch)

    # The old failure, with the turn unchanged: the expiry alone brought the earlier self-handoff back into the
    # binding, so the tick released the reply and the next one asked again over it.
    data = compaction.load(runtime, 'worker')
    assert old_incoming(runtime, store, 'worker', data['request']) != binding['incoming']
    assert compaction.incoming(runtime, 'worker', data['request']) == binding['incoming']
    assert earlier.id in delivery_hold.unreached(runtime, store, 'worker')

    for _ in range(2):  # the next two ticks: no release, no replacement request
        compaction.tick(r.seat)
    data = compaction.load(runtime, 'worker')
    assert data['reserved'] == reply.id and reply.id not in data['used']
    assert compaction.decode(data['request']).id == order.id and new_requests(store, order) == []
    assert data['attestation'] is None  # the wait itself ended with its hold: refused once, the reservation kept

    # The ship's refresh refused before any start, as its route records it (handoff_refresh, settled).
    handoff_refresh._save(runtime, dict(version=1, seat='worker', order=order.id, handoff=reply.id, phase='refused',
                                        at=post.now().isoformat(), launch=compaction.launch_key(r.seat),
                                        why='compactions', state='its screen cannot be read', unspent=True))
    compaction.tick(r.seat)
    data = compaction.load(runtime, 'worker')
    assert data['reserved'] == reply.id and new_requests(store, order) == []
    unchanged_turn(r, reply, report)

    # The stop named for the fresh start keeps exactly that reply; the next fresh start carries it.
    old = r.seat.launched()
    monkeypatch.setattr(compaction, '_ending_launch', lambda seat: dict(pane=old.pane, pid=old.pid, at=old.at,
                                                                        start=old.start))
    r.seat.down(caller=SYSTEMS, override=FOR_FRESH, cleared_by='qd down by spock', handoff=reply.short)
    assert r.live['killed'] == ['%1']
    recorded = override_stop.load(runtime, 'worker')
    act = recorded['acts'][-1]
    assert act['state'] == 'stopped' and act['preserved'] == [reply.id] and act['unkept'] is None
    assert reply.id not in recorded['voided'] and override_stop.counts(runtime, 'worker', reply)
    told = [m for m in store.for_seat('kirk') if m.sender == post.SHIP]
    assert len(told) == 1 and 'Kept' not in told[0].body and 'Not kept' not in told[0].body
    [(_, report)] = outcome_reports(runtime)
    assert report.re == told[0].id and f'Kept: {reply.id};' in report.body and 'Not kept' not in report.body
    opening = fresh_opening(r)
    assert opening.count(reply.body) == 1


def test_a_refresh_reply_lapsed_on_its_refused_start_is_kept_by_a_plain_stop_and_carried(tmp_path, monkeypatch):
    """The lapsed-hold shape: another seat's refresh request and the seat's own current reply to it, in one launch and
    its closed last turn; the reply's top-level publication, owner refresh, never started and with no nested proof;
    its fresh start refused before anything was spent, so release_refused_refresh(filed=) ends the unused publication
    expired before its deadline; no crossing or later request, no deferred stop. A plain systems override, naming no
    reply, then keeps exactly that reply, the certain stop leaves it kept and not voided, and the separate fresh
    opening that follows carries its body. The expiry stands: nothing reopens the delivery."""
    r = codex(tmp_path, monkeypatch, refresh=True)
    runtime = r.ship.runtime
    store = post.Store(runtime)
    request = store.new('order', 'desk', 'worker', handoff_refresh.request_text(False), subject=handoff_refresh.SUBJECT)
    reply = publish_reply(r, store, request, monkeypatch)
    r.source.end('Synthetic final answer')
    hold = delivery_hold.load(runtime, 'worker')
    assert (hold['owner'], hold['state'], hold['request'], hold['handoff']) == ('refresh', 'holding', request.id,
                                                                                 reply.id)
    assert 'publication' not in hold and not hold.get('started') and hold.get('turn')
    # Its fresh start refused before any start, as its route records it; the unused publication ends expired early.
    handoff_refresh._save(runtime, dict(version=1, seat='worker', order=request.id, handoff=reply.id, phase='refused',
                                        at=post.now().isoformat(), launch=compaction.launch_key(r.seat),
                                        why='screen', state='its screen cannot be read', unspent=True))
    delivery_hold.release_refused_refresh(runtime, 'worker', request.id, now=post.now(), filed=reply.id)
    hold = delivery_hold.load(runtime, 'worker')
    assert hold['state'] == 'expired' and post.now() < delivery_hold._moment(hold['until']), 'expired before its time'
    assert delivery_hold.published_reply(hold) is None and delivery_hold.current_resume(hold) is None
    assert delivery_hold.lapsed_reply(hold) == reply.id
    assert handoff_refresh.still_current(r.seat, reply.id)
    old = r.seat.launched()
    monkeypatch.setattr(compaction, '_ending_launch', lambda seat: dict(pane=old.pane, pid=old.pid, at=old.at,
                                                                        start=old.start))
    r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')  # no --handoff
    assert r.live['killed'] == ['%1']
    recorded = override_stop.load(runtime, 'worker')
    act = recorded['acts'][-1]
    assert act['state'] == 'stopped' and act['preserved'] == [reply.id] and act['unkept'] is None
    assert reply.id not in recorded['voided'] and override_stop.counts(runtime, 'worker', reply)
    assert delivery_hold.load(runtime, 'worker')['state'] == 'expired', 'the stop reopened no delivery'
    [(_, report)] = outcome_reports(runtime)
    assert f'Kept: {reply.id};' in report.body and act['outcome']['published'] == report.id
    opening = fresh_opening(r)
    assert opening.count(reply.body) == 1, 'its body, not only an index line'


@pytest.mark.parametrize('case', ['delivered', 'newer request'])
def test_true_later_work_and_a_newer_request_still_decide(tmp_path, monkeypatch, case):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    store, earlier, order, reply, report, binding = until_expiry(r, monkeypatch)
    if case == 'delivered':
        # A post actually delivered to the launch is work that reached it: the binding is stale, as ever.
        launched = r.seat.launched()
        attempts = post.Attempts(runtime)
        attempts.close(attempts.open(earlier, 'worker', launched.pane, launched.pid, launched.at), 'delivered')
        data = compaction.load(runtime, 'worker')
        assert compaction.incoming(runtime, 'worker', data['request']) != binding['incoming']
        compaction.tick(r.seat)
        data = compaction.load(runtime, 'worker')
        assert data['reserved'] is None and reply.id in data['used']
        compaction.tick(r.seat)
        assert len(new_requests(store, order)) == 1, 'the ship asks again once, after true later work'
        return
    # The journal moved on to a newer request, here by the retirement the tick made before this change.
    data = compaction.load(runtime, 'worker')
    compaction.release(data, 'synthetic stale clearance')
    compaction.retire_request(r.seat, data)
    compaction.save(runtime, 'worker', data)
    compaction.tick(r.seat)
    [newer] = new_requests(store, order)
    words = refused(r, caller=SYSTEMS, override=FOR_FRESH, handoff=reply.id)
    assert f'its named handoff {reply.id}' in words and f'request {newer.id} stands for its handoff' in words
    assert 'Nothing was ended' in words and override_stop.load(runtime, 'worker') is None
    # The emergency stop without --handoff is as before, and now says which check refused the reply.
    r.seat.down(caller=SYSTEMS, override='a runaway loop', cleared_by='qd down by spock')
    recorded = override_stop.load(runtime, 'worker')
    act = recorded['acts'][-1]
    assert act['preserved'] == [] and reply.id in recorded['voided'] and act['unkept'] == PROOF
    assert f'Not kept: {PROOF}.' in override_stop.outcome('worker', act)
    assert 'Not kept' not in override_stop.notice('worker', act)
    assert f'(not kept: {PROOF})' in override_stop.line('worker', act)


def test_a_named_reply_lost_at_the_last_check_is_refused_there_and_voids_nothing(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _store, _earlier, _order, reply, _report, _binding = until_expiry(r, monkeypatch)
    real = r.seat._disarm_compaction

    def disarm_then_lose():
        real()
        monkeypatch.setattr(handoff_refresh, 'still_current', lambda seat, handoff_id: False)
    monkeypatch.setattr(r.seat, '_disarm_compaction', disarm_then_lose)
    with pytest.raises(ShipError) as error:
        r.seat.down(caller=SYSTEMS, override=FOR_FRESH, cleared_by='qd down by spock', handoff=reply.id)
    assert handoff_refresh.KEEP_LAST_CHECK in str(error.value) and 'Nothing was ended' in str(error.value)
    assert r.live['killed'] == [] and r.launches == []
    recorded = override_stop.load(runtime, 'worker')
    act = recorded['acts'][-1]
    assert act['state'] == 'failed' and act['preserved'] == [reply.id] and reply.id not in recorded['voided']
    assert override_stop.counts(runtime, 'worker', reply)


def test_handoff_is_given_with_an_override_alone_and_names_one_handoff_of_the_launch(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _order, reply = counted(r, monkeypatch)
    assert '--override alone' in refused(r, caller=SYSTEMS, handoff=reply.id)
    assert 'does not name one handoff' in refused(r, caller=SYSTEMS, override=FOR_FRESH, handoff='no-such-handoff')


def test_a_named_reply_stale_by_a_later_turn_is_refused_before_anything_changes_and_never_revived(tmp_path,
                                                                                                  monkeypatch):
    """The selection alone still picks the reply after a later turn (it leaves that turn to the publication's proof):
    the named stop proves the publication current first, so it refuses with nothing recorded, notified, cleared or
    disarmed, and no later check brings the reply back."""
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _order, reply = counted(r, monkeypatch)
    r.source.begin('Synthetic later input', 'synthetic-model', 'high')  # a genuine later turn on the record
    r.source.end('Synthetic later reply')
    state = r.seat.harness.state(r.source.path)
    assert compaction.later_turn(state, reply.at)
    found = r.seat.current_handoffs(r.seat.launched())
    assert handoff_refresh.preserved_selection(r.seat, found)[0] == reply.id, 'the selection alone would keep it'
    assert handoff_refresh.named_keep_refusal(r.seat, reply.id) == handoff_refresh.KEEP_NOT_CURRENT
    told_before = [m.id for m in post.Store(runtime).for_seat('kirk')]
    words = refused(r, caller=SYSTEMS, override=FOR_FRESH, handoff=reply.id)  # every file as it was, nothing killed
    assert handoff_refresh.KEEP_NOT_CURRENT in words and 'Nothing was ended' in words
    assert override_stop.load(runtime, 'worker') is None
    assert [m.id for m in post.Store(runtime).for_seat('kirk')] == told_before, 'no notice'
    assert handoff_refresh.published_keep(r.seat, reply.id, found) == (None, None)
    again = refused(r, caller=SYSTEMS, override=FOR_FRESH, handoff=reply.short)
    assert handoff_refresh.KEEP_NOT_CURRENT in again and override_stop.load(runtime, 'worker') is None
    # The unnamed stop still ends the seat; its own check reads the same proof, keeps nothing and voids the reply.
    r.seat.down(caller=SYSTEMS, override='a runaway loop', cleared_by='qd down by spock')
    recorded = override_stop.load(runtime, 'worker')
    act = recorded['acts'][-1]
    assert act['preserved'] == [] and reply.id in recorded['voided']
    assert act['unkept'] == handoff_refresh.KEEP_NOT_CURRENT and not override_stop.counts(runtime, 'worker', reply)


# -- a stop deferred or failed leaves the reply as it found it; its retry carries it in full ------------------------

def reservation(runtime):
    data = compaction.load(runtime, 'worker')
    return data['reserved'], data['handoff_digest'], list(data['used'])


@pytest.mark.parametrize('where', ['busy before the act', 'busy after the disarm', 'cut at the window',
                                   'outcome unknown'])
def test_a_stop_deferred_or_failed_leaves_the_reply_as_found_and_its_retry_carries_it_in_full(
        tmp_path, monkeypatch, where):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    store = post.Store(runtime)
    order, reply = counted(r, monkeypatch)
    note = store.new('order', 'worker', 'worker', 'Synthetic note to itself')  # within the act's window, never found
    old = r.seat.launched()
    monkeypatch.setattr(compaction, '_ending_launch', lambda seat: dict(pane=old.pane, pid=old.pid, at=old.at,
                                                                        start=old.start))
    # Readiness armed before the stop: the clearance waits on a screen the ship cannot read, with nothing started.
    r.live['text'] = ''
    r.live['screens'] = [Screen('synthetic', '', working=None, unknown=UNREAD)]
    compaction.tick(r.seat)
    armed = compaction.load(runtime, 'worker')
    assert armed['attestation'] is not None and armed['attestation'].get('waiting') and r.launches == []
    original = compaction.path(runtime, 'worker').read_bytes()
    held, reserved = delivery_hold.path(runtime, 'worker').read_bytes(), reservation(runtime)
    assert reserved[0] == reply.id and reply.id not in reserved[2]
    with monkeypatch.context() as fault:
        if where == 'busy before the act':  # the post busy at the guard, before anything is recorded
            def busy(*args, **kwargs):
                raise ship_locks.Busy('synthetic busy post')
            fault.setattr(post, 'own_admission', busy)
        elif where == 'busy after the disarm':  # a later step deferred once the act is recorded and disarmed
            disarm = r.seat._disarm_compaction

            def disarmed_then_busy():
                disarm()
                raise TransitionBusy(BUSY_WORDS.format(seat='worker'))
            fault.setattr(r.seat, '_disarm_compaction', disarmed_then_busy)
        elif where == 'cut at the window':
            fault.setattr(r.seat, '_retire_window', lambda launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
        else:  # the stop returns, but whether the seat ended cannot be read
            fault.setattr(r.seat, '_down', lambda: 'worker: synthetic stop whose end cannot be read')
        if where == 'outcome unknown':
            r.seat.down(caller=SYSTEMS, override=FOR_FRESH, cleared_by='qd down by spock', handoff=reply.id)
        else:
            with pytest.raises(ShipError):
                r.seat.down(caller=SYSTEMS, override=FOR_FRESH, cleared_by='qd down by spock', handoff=reply.id)
    assert r.live['killed'] == [] and r.launches == []
    recorded = override_stop.load(runtime, 'worker')
    if where == 'busy before the act':
        assert recorded is None, 'nothing recorded, voided or told'
    else:
        act = recorded['acts'][-1]
        assert act['state'] in ('asked', 'failed', 'unknown') and act['preserved'] == [reply.id]
        assert recorded['voided'] == [], 'a stop that did not complete voids nothing'
    # As found: the reply counts, its hold is byte for byte as it was, its reservation given back, and it is as
    # eligible as before; a handoff posted inside the act's window is not voided by its span.
    assert override_stop.counts(runtime, 'worker', reply) and override_stop.counts(runtime, 'worker', note)
    assert delivery_hold.path(runtime, 'worker').read_bytes() == held
    assert reservation(runtime) == reserved
    data = compaction.load(runtime, 'worker')
    if where == 'busy before the act':  # before admission: the journal exactly as it was, readiness included
        assert compaction.path(runtime, 'worker').read_bytes() == original
    else:  # after the disarm: the original valid reservation and digest back, and no automatic start armed again
        assert (data['reserved'], data['handoff_digest']) == (armed['reserved'], armed['handoff_digest'])
        assert data['ready'] is None and data['attestation'] is None and data.get('transition') is None
    public, why = handoff_refresh.explicit_handoff(r.seat, store, expected=reply.id)
    assert why is None and public[1].id == reply.id
    r.seat.down(caller=SYSTEMS, override=FOR_FRESH, cleared_by='qd down by spock', handoff=reply.id)  # the retry
    recorded = override_stop.load(runtime, 'worker')
    assert len(recorded['acts']) == 1 and recorded['acts'][0]['state'] == 'stopped'
    assert recorded['acts'][0]['preserved'] == [reply.id] and reply.id not in recorded['voided']
    assert not override_stop.counts(runtime, 'worker', note), 'the certain stop voids by its span'
    assert len([m for m in store.for_seat('kirk') if m.sender == post.SHIP]) == 1, 'told once'
    assert fresh_opening(r).count(reply.body) == 1, 'the retry carries the reply in full'


def test_a_window_closed_over_a_program_still_ending_is_certain(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _order, reply = counted(r, monkeypatch)
    note = post.Store(runtime).new('order', 'worker', 'worker', 'Synthetic note to itself')
    held = delivery_hold.path(runtime, 'worker').read_bytes()
    monkeypatch.setattr(r.seat, '_down', lambda: 'worker: window closed; process still ending')
    r.seat.down(caller=SYSTEMS, override=FOR_FRESH, cleared_by='qd down by spock', handoff=reply.id)
    recorded = override_stop.load(runtime, 'worker')
    act = recorded['acts'][-1]
    assert act['state'] == 'still ending' and act['preserved'] == [reply.id] and reply.id not in recorded['voided']
    assert override_stop.counts(runtime, 'worker', reply) and not override_stop.counts(runtime, 'worker', note)
    assert delivery_hold.path(runtime, 'worker').read_bytes() == held, 'the kept reply keeps its hold'
    assert reservation(runtime)[0] is None and reply.id in reservation(runtime)[2], 'certain: nothing given back'


# -- an uncertain act stopped nothing: the launch's next opening carries a later valid reply ---------------------------

def reply_to(r, store, request, body):
    """The seat's own handoff on REQUEST with BODY, and its clearance, in one closed turn (as publish_reply posts)."""
    r.source.begin('Generated handoff posting turn', 'synthetic-model', 'high')
    handoff = store.prepare('order', 'worker', 'worker', body, re=request.id)
    assert delivery_hold.prove(r.ship, handoff) is not None
    store.write(handoff)
    report = store.prepare('report', 'worker', post.SHIP, f'Handoff: {handoff.short}\nProtected work: none open',
                           re=request.id)
    assert delivery_hold.prove(r.ship, report) is not None
    store.write(report)
    r.source.end('Synthetic final answer')
    return handoff


@pytest.mark.parametrize('earlier', ['none kept', 'an earlier reply kept'])
def test_a_failed_act_drops_no_later_valid_reply_from_the_next_fresh_opening(tmp_path, monkeypatch, earlier):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    store = post.Store(runtime)
    _order, first = counted(r, monkeypatch)
    if earlier == 'none kept':  # a later turn: the stop's own check keeps nothing
        r.source.begin('Synthetic later input', 'synthetic-model', 'high')
        r.source.end('Synthetic later reply')
    with monkeypatch.context() as fault:  # the unnamed stop fails before its window closes
        fault.setattr(r.seat, '_retire_window', lambda launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
        with pytest.raises(ShipError, match='synthetic cut'):
            r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    recorded = override_stop.load(runtime, 'worker')
    act = recorded['acts'][-1]
    assert act['state'] == 'failed' and recorded['voided'] == []
    assert act['preserved'] == ([] if earlier == 'none kept' else [first.id])
    launched = r.seat.launched()
    assert not override_stop.stopped(runtime, 'worker', dict(pane=launched.pane, pid=launched.pid, at=launched.at,
                                                             start=launched.start)), 'an uncertain act stopped nothing'
    assert 'needs a new handoff' not in override_stop.line('worker', act)
    # The still-live launch moves on: the journal asks again, and the seat posts a new, valid counted reply.
    data = compaction.load(runtime, 'worker')
    compaction.release(data, 'synthetic: the journal moved on')
    compaction.retire_request(r.seat, data)
    compaction.save(runtime, 'worker', data)
    delivery_hold.end(runtime, 'worker', 'expired', handoff=first.id)
    compaction.tick(r.seat)
    request = compaction.decode(compaction.load(runtime, 'worker')['request'])
    second = reply_to(r, store, request, 'Generated later handoff')
    monkeypatch.setattr(compaction, '_ending_launch', lambda seat: dict(pane=launched.pane, pid=launched.pid,
                                                                        at=launched.at, start=launched.start))
    assert went_ahead(second) in direct_fresh(r)(), 'its first fresh start, with no retry of the stop between'
    opening = r.launches[-1][-1]
    assert opening.count(second.body) == 1 and first.body not in opening


def test_voids_persisted_by_an_earlier_failed_act_still_hold(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _order, reply = counted(r, monkeypatch)
    launched = r.seat.launched()
    identity = dict(pane=launched.pane, pid=launched.pid, at=launched.at, start=launched.start)
    act = override_stop.begin(runtime, 'worker', caller='spock', why='a stall', launch=identity, handoffs={reply.id})
    override_stop.ended(runtime, 'worker', act['id'], 'failed', 'synthetic cut')
    data = override_stop.load(runtime, 'worker')
    data['voided'] = [reply.id]  # what a failed act wrote before voids waited for a certain stop
    override_stop.path(runtime, 'worker').write_text(json.dumps(data, sort_keys=True) + '\n')
    assert not override_stop.counts(runtime, 'worker', reply), 'a persisted void stays void'
    assert not override_stop.stopped(runtime, 'worker', identity)
    assert handoff_refresh.explicit_handoff(r.seat, post.Store(runtime), expected=reply.id)[0] is None


# -- the record-size reply -------------------------------------------------------------------------------------------

def test_a_stop_named_for_a_record_size_handoff_is_refused_before_anything_changes(staged):
    r = staged
    handoff = reported(r)
    caller = Caller('seat', 'spock', 'QD_SEAT names it')
    paths = [r.seat.trusted / 'launch.json', override_stop.path(r.svc.runtime, 'worker'),
             r.svc.runtime / 'post' / 'fresh-handoff' / 'worker.json', compaction.path(r.svc.runtime, 'worker')]
    before = [path.read_bytes() if path.exists() else None for path in paths]
    with pytest.raises(ShipError) as error:
        r.seat.down(caller=caller, override=FOR_FRESH, cleared_by='qd down by spock', handoff=handoff.id)
    words = str(error.value)
    assert handoff_refresh.KEEP_RECORD_SIZE in words and 'Nothing was ended' in words
    assert [path.read_bytes() if path.exists() else None for path in paths] == before
    assert r.seat.launched() is not None and r.launches == []
    assert handoff_refresh.record_size_reply(r.svc.store, handoff.id)
    # Control: the guard sees it as its launch's own handoff, and the unnamed stop voids it as before, saying why.
    found = r.seat.current_handoffs(r.seat.launched())
    assert handoff.id in found and handoff_refresh.preserved_selection(r.seat, found)[:2] == (None, None)
    r.seat.down(caller=caller, override='a runaway loop', cleared_by='qd down by spock')
    recorded = override_stop.load(r.svc.runtime, 'worker')
    act = recorded['acts'][-1]
    assert act['preserved'] == [] and handoff.id in recorded['voided']
    assert act['unkept'] == handoff_refresh.keep_words(act['unkept']) and act['unkept']
    assert f'Not kept: {act["unkept"]}' in override_stop.outcome('worker', act)
