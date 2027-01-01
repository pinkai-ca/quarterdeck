"""Generated: an automatic compaction start that meets the seat's lifecycle claim held at its entry defers to the next
pass. Nothing is claimed, saved, flagged or ended; any error once the claim is held keeps its own path."""

import pytest

from quarterdeck import compaction, delivery_hold, handoff_refresh, lifecycle, ship_locks
from quarterdeck.seat import BusyHeld
from quarterdeck.ship import ShipError
from .test_manual_compaction_takeover import manual  # noqa: F401  (the fixture: a crew seat armed at its break)
from .test_restart_input_proof import direct_fresh, went_ahead

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def saves(monkeypatch):
    """Every journal the tick saves, in order."""
    found, real = [], compaction.save

    def save(runtime, name, data):
        found.append(dict(data))
        return real(runtime, name, data)
    monkeypatch.setattr(compaction, 'save', save)
    return found


def test_a_held_claim_at_entry_defers_with_nothing_written(manual, monkeypatch):
    r = manual
    runtime = r.ship.runtime
    saved = saves(monkeypatch)
    with lifecycle.claim(runtime, 'worker'):  # another caller owns the seat's transition
        assert compaction.tick(r.seat) is None
    data = compaction.load(runtime, 'worker')
    assert len(saved) == 1  # the pass's own reading, before the claim; nothing after it
    assert not data.get('reading_unknown') and 'lifecycle transition' not in (data.get('reason') or '')
    assert data.get('transition') is None and data['ready'] and not r.live['killed'] and not r.launches
    compaction.tick(r.seat)  # the next pass, the claim free: it weighs the start again from the start
    assert len(saved) >= 3 and not compaction.load(runtime, 'worker').get('reading_unknown')


def test_an_existing_failure_is_not_reset_by_the_deferral(manual, monkeypatch):
    r = manual
    runtime = r.ship.runtime
    data = compaction.load(runtime, 'worker')
    data['reason'] = 'synthetic earlier failure'
    compaction.save(runtime, 'worker', data)
    before = compaction.load(runtime, 'worker')
    saved = saves(monkeypatch)
    with lifecycle.claim(runtime, 'worker'):
        compaction.tick(r.seat)
    assert len(saved) == 1
    after = compaction.load(runtime, 'worker')
    assert after.get('reading_unknown') == before.get('reading_unknown') and after.get('error') == before.get('error')


def test_the_explicit_takeover_holds_the_claim_and_the_pass_defers(manual, monkeypatch):
    """A direct counted fresh start (the systems seat's takeover of the armed break) holds the lifecycle claim through
    its checks; a service pass in that window defers, and the takeover goes ahead once, as before."""
    r = manual
    runtime = r.ship.runtime
    settle, during = r.seat._settle_under_claim, []

    def settle_then_pass():
        settle()
        if not during:
            during.append(compaction.tick(r.seat))  # the service's pass, while the takeover holds the claim
            data = compaction.load(runtime, 'worker')
            during.append((data.get('reading_unknown'), data.get('transition'), data.get('reason')))
    monkeypatch.setattr(r.seat, '_settle_under_claim', settle_then_pass)
    monkeypatch.setenv('QD_SEAT', 'systems')
    proof = direct_fresh(r)()
    assert during[0] is None and not during[1][0] and during[1][1] is None
    assert 'lifecycle transition' not in (during[1][2] or '')
    assert went_ahead(r.hand) in proof
    data = compaction.load(runtime, 'worker')
    assert data['used'] == [r.hand.id] and not data.get('reading_unknown')
    assert delivery_hold.load(runtime, 'worker')['state'] == 'done'
    [use] = handoff_refresh.records(runtime)
    assert use['phase'] == 'done'
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1  # one start: the takeover's


@pytest.mark.parametrize('inside', ['settle', 'admit', 'other-claim'])
def test_errors_within_the_claimed_scope_keep_their_path(manual, monkeypatch, inside):
    r = manual
    reached = []
    if inside == 'settle':  # a Busy raised once the claim is held, not by the claim itself
        monkeypatch.setattr(r.seat, '_settle_under_claim', lambda: (_ for _ in ()).throw(lifecycle.Busy('synthetic')))
    elif inside == 'admit':
        # The start's checks now run before its take of the post, so its tool state is known idle (the fixture's own
        # stand-in) for the start to pass them and reach the take, where the error is raised.
        r.tools = ()

        def admit():
            reached.append('take')
            raise ShipError('synthetic within')
        monkeypatch.setattr(r.seat, '_admit_transition', admit)
    else:  # another seat's claim held at entry is not this seat's contention
        def other():
            busy = lifecycle.Busy('synthetic other')
            busy.claim_held = 'another-seat'
            raise busy
        monkeypatch.setattr(r.seat, '_settle_under_claim', other)
    compaction.tick(r.seat)
    if inside == 'admit':
        assert reached == ['take'], 'the error is raised at the take itself, once'
    data = compaction.load(r.ship.runtime, 'worker')
    assert data['reading_unknown'] is True and 'synthetic' in data['reason']  # as before the change
    assert not r.live['killed']


def test_a_busy_post_before_the_claim_is_held_as_before(manual, monkeypatch):
    r = manual
    from quarterdeck import post
    real = post.admission

    def busy(runtime, name, *a, **k):
        raise ship_locks.Busy('synthetic: post admission busy')
    monkeypatch.setattr(post, 'admission', busy)
    with pytest.raises(BusyHeld):
        compaction.tick(r.seat)
    monkeypatch.setattr(post, 'admission', real)
    assert not compaction.load(r.ship.runtime, 'worker').get('reading_unknown')


def test_only_the_claim_s_own_timeout_is_marked(tmp_path):
    with lifecycle.claim(tmp_path, 'worker'):
        with pytest.raises(lifecycle.Busy) as caught:
            with lifecycle.claim(tmp_path, 'worker', wait=0):
                pass
    assert type(caught.value) is lifecycle.Busy and caught.value.claim_held == 'worker'
    assert not hasattr(lifecycle.Busy('plain'), 'claim_held')


def test_the_tick_keeps_its_reading_pass_and_the_deferral_is_a_plain_exception():
    import inspect
    assert inspect.getsource(compaction.tick).lstrip().startswith('@resting_failover.reading_pass()\ndef tick(')
    assert isinstance(compaction._ClaimDeferred, type) and issubclass(compaction._ClaimDeferred, Exception)
    assert not issubclass(compaction._ClaimDeferred, ShipError)  # never a reading failure's path


@pytest.mark.parametrize('route, fault', [
    ('automatic', 'destination'), ('automatic', 'changed'), ('automatic', 'unknown'), ('automatic', 'retiring'),
    ('explicit', 'destination'), ('explicit', 'changed'),
])
def test_subscription_return_before_and_at_retirement(manual, monkeypatch, route, fault):
    """Stand in for the choice only. Exercise the claim, last binding, refusal and settlement together."""
    from quarterdeck import end_proof, subscription_break
    from quarterdeck.seat import FreshPreflight
    from quarterdeck.subscription_choice import Choice

    r = manual
    seat, runtime = r.seat, r.ship.runtime
    launch = seat.launched()
    saved = saves(monkeypatch)
    chosen = Choice(seat.pool.name, 'return'), r.hand.id
    checks = []
    accept = seat._accept_pool

    def home(target):
        assert target is seat
        checks.append(seat.bound_handoff)
        if len(checks) == 1:
            return chosen
        assert seat.bound_handoff == r.hand.id and not seat._retirement_attempted
        if fault == 'unknown':
            raise ShipError('unreadable return evidence')
        if fault == 'changed':
            r.live['alive'] = True  # the explicit route also verifies the original process
            return None
        return chosen

    def accept_pool(spec=None, pool=None):
        if fault == 'destination' and pool is not None:
            assert checks and pool.name == chosen[0].pool
            r.live['alive'] = True
            raise ShipError('return destination refused')
        accept(spec, pool)

    def retire(old):
        assert fault == 'retiring' and old == launch and seat._retirement_attempted
        raise FreshPreflight('late refusal')

    monkeypatch.setattr(subscription_break, 'home', home)
    monkeypatch.setattr(seat, '_accept_pool', accept_pool)
    monkeypatch.setattr(seat, '_retire_window', retire)
    if route == 'automatic':
        r.tools = ()
        compaction.tick(seat)
    else:
        with pytest.raises(end_proof.Held):
            direct_fresh(r)()

    assert checks == [r.hand.id] * (1 if fault == 'destination' else 2)
    assert seat.is_up and seat.launched() == launch and not r.live['killed'] and not r.launches
    assert getattr(seat, '_retirement_attempted', False) == (fault == 'retiring')
    assert getattr(seat, '_pool_recheck', None) is None
    data = compaction.load(runtime, 'worker')
    uses = handoff_refresh.records(runtime)
    if route == 'explicit':
        [use] = uses
        assert use['phase'] == 'refused' and use['unspent'] and use['handoff'] == r.hand.id
        assert data['transition'] is None and data['reserved'] == r.hand.id
        return
    claim = next(row['transition'] for row in saved if row.get('transition'))
    assert claim == dict(source=compaction.key_for(launch), generation=data['generation'],
                         handoff=r.hand.id, witness=data.get('witness'))
    if fault in ('unknown', 'retiring'):
        assert data['transition'] == claim and data['reading_unknown']
        [use] = uses
        assert use['phase'] == 'failed' and use['handoff'] == r.hand.id
    else:
        assert data['transition'] is None and not data.get('reading_unknown') and not uses
        assert data['ready'] and data['reserved'] == r.hand.id
        assert data['reason'] == ('return destination refused' if fault == 'destination' else
                                  'subscription return evidence changed before retirement')
        assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
