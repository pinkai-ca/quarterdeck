"""The ship's record-size start on a seat's own handoff (fresh_handoff): a refusal after its report is named at once on
the status line and told once to the systems seat; a handoff that counts is not held at its queue row; one made stale
by a later turn stays held whatever its queue says, until the seat rests after it, when the ship asks again or
gives way to a later request that still stands; a restart
or a pool move that joins the request keeps that same proof; the start carries exactly the handoff the newest report
names, whatever self-order came after it; the down guard sees the record-size handoff as its launch's own
(Seat.current_handoffs); and a manual qd fresh keeps its own proof of waiting input, whose refusal beside a counted
record-size handoff names that handoff and the routes that start it (fresh_handoff.counted_route).

Generated stand-ins only (test_cross_program_failover's running seat, a synthetic Codex record): no live seat,
program, account or tmux server is touched, and no message text of any seat is used.
"""

from contextlib import ExitStack
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, end_proof, fresh_handoff, handoff_refresh, idle, post, provenance
from quarterdeck.harness.claude_admission import GROUPED_HOLD
from quarterdeck.seat import Launched
from quarterdeck.service import Service
from quarterdeck.ship import ShipError

from .test_cross_program_failover import running, usage  # noqa: F401
from .test_restart_resume_target import handoff_orders, report_body, report_handoff

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

REASON = 'the record is nearing its limit'
QUEUE = f'queue unknown: {idle.OWN_WATCH_NOTICE}'
STEP = ('worker', 'fresh_handoffs')


@pytest.fixture
def staged(running, monkeypatch):
    """The running seat with a systems seat beside it and the ship's record-size handoff order staged."""
    r = running
    r.seat.ship.seats['spock'] = replace(r.seat.ship.seats['worker'], name='spock', role='systems')
    usage(r.svc, 'first', 0.2)
    result = r.svc.request_fresh_handoff(r.seat, reason=REASON, expected_launch=r.seat.launched())
    assert result.disposition == 'staged'
    [r.order] = handoff_orders(r)
    assert fresh_handoff.record_size(fresh_handoff.load(r.svc.runtime, 'worker'))
    r.queue = {'unresolved': False, 'error': idle.OWN_WATCH_NOTICE}

    real = idle.reading

    def reading(seat, **kwargs):
        """The real reading of the synthetic record; with the switch on, its queue reads as the task notification
        queue left unresolved, as a generated Claude record would."""
        got = real(seat, **kwargs)
        if not r.queue['unresolved'] or got.state is None:
            return got
        state = replace(got.state, queue_error=r.queue['error'], queued=())
        return idle.Reading(state, idle.check(state))

    monkeypatch.setattr(fresh_handoff, 'idle', SimpleNamespace(reading=reading))
    return r


def told(r):
    return [m for m in r.svc.store.for_seat('spock') if m.sender == post.SHIP and 'its fresh start on handoff' in m.body]


def shown(svc):
    return svc.__dict__.get('seat_holds', {}).get(STEP)


def reported(r):
    handoff = report_handoff(r, r.order)
    r.source.end('Synthetic final reply')
    return handoff


def test_a_counted_handoff_starts_whatever_its_queue_row_says_and_only_once(staged):
    r = staged
    handoff = reported(r)
    r.queue['unresolved'] = True
    assert idle.check(fresh_handoff.idle.reading(r.seat).state).dimension == 'queue-unknown'
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and r.seat.launched().resume is None
    assert handoff.body in r.launches[-1][-1]
    assert shown(r.svc) is None and told(r) == []
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1, 'one handoff, one start'
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'done'


@pytest.mark.parametrize('marker', [GROUPED_HOLD, f'{idle.OWN_WATCH_NOTICE} + {GROUPED_HOLD}'])
def test_a_counted_handoff_holds_on_a_grouped_restart_unread_and_starts_once_on_its_ordinary_row(staged, marker):
    r = staged
    handoff = reported(r)
    r.queue.update(unresolved=True, error=marker)  # not waiting input: the counted handoff does not lift it
    r.svc.fresh_handoffs()
    assert not r.launches and GROUPED_HOLD in (shown(r.svc) or ''), shown(r.svc)
    r.queue['error'] = idle.OWN_WATCH_NOTICE  # the same counted handoff over its ordinary queue row, as before
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and handoff.body in r.launches[-1][-1]


def later_turn(r, *, ended=True):
    r.source.begin('Synthetic later input', r.seat.spec.model, 'high')
    if ended:
        r.source.end('Synthetic later reply')


def renew(r, *, names=None):
    """A later turn in which the seat posts a new handoff on the same request and reports it to ship (or a report
    that NAMES another order), then ends."""
    r.source.begin('Synthetic renewal input', r.seat.spec.model, 'high')
    handoff = r.svc.store.new('order', 'worker', 'worker', 'Synthetic renewed notes to carry in full', re=r.order.id)
    r.svc.store.new('report', 'worker', post.SHIP, report_body(r.order, names or handoff.id), re=r.order.id)
    r.source.end('Synthetic renewal reply')
    return handoff


def stale_words(handoff, why=fresh_handoff.STALE_RECORD):
    """The refusal of a stale handoff: on the record-size request, words that never ask a renewal on it; on a
    request a restart or a pool move joined, the renewal on the same request (fresh_handoff.STALE)."""
    return f'worker: its fresh start on handoff {handoff.id} is refused: {why}'


def unrested(monkeypatch):
    """The ship cannot prove the seat rested after its later turn: a stale handoff then stays held and named, and
    nothing asks again (fresh_handoff._rested_since)."""
    monkeypatch.setattr(fresh_handoff, '_rested_since', lambda seat, report: False)


def test_a_stale_handoff_stays_held_when_its_queue_clears_and_a_renewal_starts_once(staged, monkeypatch):
    r = staged
    unrested(monkeypatch)
    handoff = reported(r)
    later_turn(r)  # input after its report: the handoff is stale
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    words = stale_words(handoff)
    assert words in shown(r.svc) and not r.launches, 'the first refusal names the stale handoff, not its queue row'
    [notice] = told(r)
    assert notice.body.startswith(words) and handoff.body not in notice.body
    assert fresh_handoff.load(r.svc.runtime, 'worker')['refused'] == dict(handoff=handoff.id,
                                                                          why=fresh_handoff.STALE_RECORD)
    r.svc.fresh_handoffs()
    assert len(told(r)) == 1, 'told once'
    again = Service(r.seat.ship, r.seat.tmux)  # a restarted service
    try:
        again.fresh_handoffs()
        assert words in shown(again), 'shown again at once after a restart'
        assert len(told(r)) == 1, 'told once across a restart'
    finally:
        again.ledger.close()
    r.queue['unresolved'] = False  # a clean queue cannot restore a stale handoff
    r.svc.fresh_handoffs()
    r.svc.fresh_handoffs()
    assert not r.launches and words in shown(r.svc) and len(told(r)) == 1
    r.queue['unresolved'] = True  # the renewal counts, so its queue row does not hold it
    renewed = renew(r)
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and r.seat.launched().resume is None
    assert renewed.body in r.launches[-1][-1] and handoff.body not in r.launches[-1][-1], 'the renewal, not the stale'
    assert shown(r.svc) is None and len(told(r)) == 1, 'the line clears, and the renewal was never refused'
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1, 'one renewal, one start'
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'done'


def test_a_renewal_naming_no_open_handoff_of_its_own_is_refused_and_the_earlier_report_is_not_taken(staged):
    r = staged
    handoff = reported(r)  # a report that would count on its own
    stranger = r.svc.store.new('order', 'worker', 'worker', 'Synthetic unrelated notes')  # not on this request
    renew(r, names=stranger.id)
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {stranger.id} is refused: {fresh_handoff.NOT_OPEN}'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words) and handoff.id not in notice.body


def test_an_unproved_posting_turn_is_held_and_named(staged, monkeypatch):
    r = staged
    handoff = reported(r)
    monkeypatch.setattr(compaction, 'posted_in_last_turn', lambda *a: False)  # its last turn cannot be proved
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: {fresh_handoff.UNPROVED}'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


def test_its_own_reporting_turn_still_running_is_preparation_and_a_later_turn_is_a_refusal(staged):
    r = staged
    handoff = report_handoff(r, r.order)  # its reporting turn has not ended
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    assert shown(r.svc) is None and told(r) == [] and not r.launches
    r.source.end('Synthetic final reply')
    later_turn(r, ended=False)  # a later turn, after the reporting turn's proved end, is still running
    r.svc.fresh_handoffs()
    words = stale_words(handoff)
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


JOINS = {
    'a restart': dict(restart=True, immediate=False),
    'a pool move with its restart': dict(restart=True, pool='second', immediate=False, explicit=True),
}


@pytest.mark.parametrize('join', sorted(JOINS))
def test_a_join_on_a_stale_report_holds_on_the_same_proof_and_never_takes_another_report(staged, join):
    r = staged
    handoff = reported(r)
    later_turn(r)  # its report is stale before the join
    r.svc.store.new('report', 'worker', post.SHIP, 'Synthetic words that are no handoff report', re=r.order.id)
    result = fresh_handoff.request(r.seat, reason='synthetic join', expected_launch=r.seat.launched(), service=r.svc,
                                   **JOINS[join])
    assert result.disposition == 'already-staged'
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert data['restart'] and data.get('pool') == JOINS[join].get('pool') and not fresh_handoff.record_size(data)
    r.svc.fresh_handoffs()  # a pool's precheck included: the refusal is named at once, under admission
    words = stale_words(handoff, fresh_handoff.STALE)
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)
    r.svc.fresh_handoffs()
    assert not r.launches and len(told(r)) == 1, 'no other report or handoff is taken in its place'


def test_a_restart_join_starts_on_a_renewal_and_carries_it(staged):
    r = staged
    handoff = reported(r)
    later_turn(r)
    assert fresh_handoff.request(r.seat, reason='synthetic join', expected_launch=r.seat.launched(), service=r.svc,
                                 **JOINS['a restart']).disposition == 'already-staged'
    r.svc.fresh_handoffs()
    assert not r.launches and len(told(r)) == 1
    renewed = renew(r)
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and renewed.body in r.launches[-1][-1] and handoff.body not in r.launches[-1][-1]


@pytest.mark.parametrize('kind', ['on the same request', 'of its own'])
def test_an_unrelated_self_order_in_the_reporting_turn_does_not_displace_the_proved_handoff(staged, kind):
    r = staged
    s = r.seat
    handoff = report_handoff(r, r.order)  # the reporting turn: its handoff and its report
    if kind == 'on the same request':  # a newer self-order on the request, named by no report
        newer = r.svc.store.new('order', 'worker', 'worker', 'Synthetic newer notes on the request', re=r.order.id)
    else:  # a newer self-order of its own work, delivered in the same turn
        newer = r.svc.store.new('order', 'worker', 'worker', 'Synthetic newer work of its own')
        launched = s.launched()
        r.svc.attempts.close(r.svc.attempts.open(newer, s.name, launched.pane, launched.pid, launched.at), 'delivered')
    r.source.end('Synthetic final reply')
    assert newer.at > handoff.at
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and shown(r.svc) is None and told(r) == []
    assert handoff.body in r.launches[-1][-1], 'the handoff the report names is carried in full'
    assert newer.body not in r.launches[-1][-1], 'the newer self-order is not carried in its place'


def test_incoming_work_after_the_reporting_turn_is_refused_and_told_at_once(staged):
    r = staged
    handoff = reported(r)
    r.svc.store.new('order', 'issuer', 'worker', 'Synthetic newer order')  # not yet delivered
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: incoming work has not reached it yet'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


@pytest.mark.parametrize('case, why', [
    ('unavailable', 'its observed launch is no longer running'),
    ('pending', 'a delivery to it is not settled'),
    ('record', 'its record is no longer the one its handoff was asked on'),
])
def test_each_refusal_before_the_idle_proof_is_named_and_told(staged, monkeypatch, case, why):
    r = staged
    handoff = reported(r)
    if case == 'unavailable':
        monkeypatch.setattr(fresh_handoff, '_unavailable', lambda *a: True)
    elif case == 'pending':
        monkeypatch.setattr(fresh_handoff.pending, 'active', lambda seat: True)
    else:
        monkeypatch.setattr(fresh_handoff, '_current_record', lambda seat: 'synthetic-other-record')
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: {why}'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


def test_a_bare_order_with_no_report_is_no_refusal(staged):
    r = staged
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    assert shown(r.svc) is None and told(r) == [] and not r.launches


@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_a_later_launch_supersedes_the_refused_handoff_and_clears_its_line(staged, monkeypatch):
    r = staged
    unrested(monkeypatch)
    reported(r)
    later_turn(r)
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    assert shown(r.svc) is not None and len(told(r)) == 1
    r.queue['unresolved'] = False
    r.seat.fresh()  # another launch: the refused handoff is not this launch's
    r.svc.fresh_handoffs()
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'superseded'
    assert shown(r.svc) is None and len(told(r)) == 1 and len(r.launches) == 1


def s_current(r):
    return r.seat.current_handoffs(r.seat.launched())


def test_the_launch_counts_its_record_size_handoff_and_only_its_own(staged):
    r = staged
    s = r.seat
    handoff = reported(r)
    other = r.svc.store.new('order', 'issuer', 'worker', 'Synthetic order', subject=fresh_handoff.SUBJECT)
    not_ship = r.svc.store.new('order', 'worker', 'worker', 'Synthetic notes', re=other.id)
    stranger = r.svc.store.new('order', 'issuer', 'worker', 'Synthetic notes', re=r.order.id)
    found = s.current_handoffs(s.launched())
    assert handoff.id in found
    assert not_ship.id not in found and stranger.id not in found
    renewed = renew(r)
    assert {handoff.id, renewed.id} <= s_current(r), 'a renewal and the stale handoff it replaces alike'
    later = Launched('%1', 101, (post.now() + timedelta(seconds=1)).isoformat(), 'first', None, ['codex'],
                     'synthetic', 'codex', start='1', provider_route=provenance.provider_route(s.pool))
    assert handoff.id not in s.current_handoffs(later), 'a handoff from before this launch is not its own'


def test_the_down_guard_holds_a_seat_over_its_record_size_handoff(staged):
    r = staged
    reported(r)
    with ExitStack() as owned:
        with pytest.raises(ShipError, match='It holds a handoff from its current launch'):
            r.seat._down_guard_under_claim(owned, None, None)


# -- a start with no idle proof: a spent seat's immediate move and the restart of a stopped launch ------------------

ROUTES = ['an immediate move', 'a stopped restart', 'a stopped restart at the tick']


def take(r, route, monkeypatch):
    """Reach _start by ROUTE, as Service._fresh_unproved_move (an immediate move to its chosen pool) and the restart
    callers (a launch that no longer runs) do: through request(), or through the tick once a joined restart's launch
    has stopped."""
    launched = r.seat.launched()
    if route == 'an immediate move':
        result = fresh_handoff.request(r.seat, reason='synthetic spent plan', expected_launch=launched, service=r.svc,
                                       restart=True, pool='third', explicit=True)
        assert result.disposition == 'started', result.proof
        return
    if route == 'a stopped restart at the tick':
        fresh_handoff.request(r.seat, reason='synthetic restart', expected_launch=launched, service=r.svc,
                              restart=True, immediate=False)  # joined while the launch still ran
    monkeypatch.setattr(fresh_handoff, '_unavailable', lambda *a: True)  # the launch no longer runs
    if route == 'a stopped restart':
        result = fresh_handoff.request(r.seat, reason='synthetic restart', expected_launch=launched, service=r.svc,
                                       restart=True, immediate=False)
        assert result.disposition == 'started', result.proof
    else:
        r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and r.seat.launched().resume is None


def notices(r):
    return [m.body for m in r.svc.store.for_seat('worker') if m.sender == post.SHIP and 'new conversation' in m.body]


@pytest.mark.parametrize('route', ROUTES)
def test_a_start_without_an_idle_proof_carries_the_proved_handoff(staged, monkeypatch, route):
    r = staged
    handoff = reported(r)
    take(r, route, monkeypatch)
    assert handoff.body in r.launches[-1][-1] and 'no handoff carried' not in r.launches[-1][-1]
    assert all('No handoff was carried' not in body for body in notices(r))


@pytest.mark.parametrize('route', ROUTES)
def test_a_stale_report_moves_with_the_index_alone_and_names_the_missing_handoff(staged, monkeypatch, route):
    r = staged
    handoff = reported(r)
    later_turn(r)
    take(r, route, monkeypatch)
    missing = f'handoff {handoff.short} no longer counts: the seat took input after it'
    assert handoff.body not in r.launches[-1][-1] and f'qd > no handoff carried: {missing}' in r.launches[-1][-1]
    assert any(f'No handoff was carried: {missing}' in body for body in notices(r))
    assert shown(r.svc) is None and told(r) == [], 'no new hold and no refusal on this route'


@pytest.mark.parametrize('route', ROUTES)
def test_a_newer_self_order_in_the_reporting_turn_is_never_carried_in_its_place(staged, monkeypatch, route):
    r = staged
    handoff = report_handoff(r, r.order)
    newer = r.svc.store.new('order', 'worker', 'worker', 'Synthetic newer notes on the request', re=r.order.id)
    r.source.end('Synthetic final reply')
    take(r, route, monkeypatch)
    assert handoff.body in r.launches[-1][-1] and newer.body not in r.launches[-1][-1]


@pytest.mark.parametrize('route', ROUTES)
def test_with_no_record_size_request_no_self_order_is_presented_as_the_handoff(running, monkeypatch, route):
    r = running
    usage(r.svc, 'first', 0.2)
    r.svc.store.new('order', 'worker', 'worker', 'Synthetic note that is no handoff')  # the newest self-order
    take(r, route, monkeypatch)
    missing = 'no record-size handoff was asked on this launch'
    assert 'Synthetic note that is no handoff' not in r.launches[-1][-1]
    assert f'qd > no handoff carried: {missing}' in r.launches[-1][-1]
    assert any(f'No handoff was carried: {missing}' in body for body in notices(r))


# -- the proof read again under the start's own admission: the gap before it --------------------------------------


def in_the_gap(r, monkeypatch, act):
    """Run ACT once, just before the start takes its post admission: after the tick's proof, before anything ends."""
    admit, done = r.seat._admit_transition, []

    def admitted():
        if not done:
            done.append(act())
        return admit()

    monkeypatch.setattr(r.seat, '_admit_transition', admitted)
    return done


def close(r, handoff):
    """The seat reports on its own handoff order: it is no longer open to carry."""
    r.svc.store.new('report', 'worker', 'worker', 'Synthetic notes no longer needed', re=handoff.id)


def test_a_renewal_in_the_gap_holds_the_staged_start_and_the_next_pass_carries_it(staged, monkeypatch):
    r = staged
    handoff = reported(r)
    done = in_the_gap(r, monkeypatch, lambda: renew(r))
    before = fresh_handoff.load(r.svc.runtime, 'worker')
    r.svc.fresh_handoffs()
    [renewed] = done
    assert not r.launches and f'is held: its newest report now names {renewed.short}' in shown(r.svc)
    assert fresh_handoff.load(r.svc.runtime, 'worker') == before, 'its claim is put back as it was'
    assert told(r) == [], 'a proved renewal is no refusal'
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and renewed.body in r.launches[-1][-1] and handoff.body not in r.launches[-1][-1]


GAP_REFUSALS = {
    'a closure': lambda r, handoff: (close(r, handoff), handoff.id,
                                     f'the newest handoff report on {r.order.short} names no open handoff of its own '
                                     'on it'),
    'a later turn': lambda r, handoff: (later_turn(r), handoff.id,
                                        f'handoff {handoff.short} no longer counts: the seat took input after it'),
    'an invalid newest report': lambda r, handoff: (
        r.svc.store.new('report', 'worker', post.SHIP, report_body(r.order, r.order.id), re=r.order.id), r.order.id,
        f'the newest handoff report on {r.order.short} names no open handoff of its own on it'),
}


@pytest.mark.parametrize('event', sorted(GAP_REFUSALS))
def test_a_refusal_at_the_final_read_is_told_on_the_same_pass_and_never_again(staged, monkeypatch, event):
    r = staged
    handoff = reported(r)
    before = fresh_handoff.load(r.svc.runtime, 'worker')
    done = in_the_gap(r, monkeypatch, lambda: GAP_REFUSALS[event](r, handoff))
    r.svc.fresh_handoffs()
    [(_, named, why)] = done
    words = f'worker: its fresh start on handoff {named} is refused: {why}'
    assert not r.launches and words in shown(r.svc), 'shown on the first pass'
    [notice] = told(r)
    assert notice.body.startswith(words), 'told on the first pass, outside the start'
    after = fresh_handoff.load(r.svc.runtime, 'worker')
    assert after == {**before, 'refused': dict(handoff=named, why=why)}, 'the waiting claim, with its refusal kept'
    r.svc.fresh_handoffs()
    r.svc.fresh_handoffs()
    assert not r.launches and len(told(r)) == 1, 'never told again'
    assert fresh_handoff.load(r.svc.runtime, 'worker')['refused'] == dict(handoff=named, why=why)


def test_a_busy_admission_still_puts_the_claim_back(staged, monkeypatch):
    from quarterdeck.seat import TransitionBusy
    r = staged
    reported(r)
    before = fresh_handoff.load(r.svc.runtime, 'worker')

    def busy():
        raise TransitionBusy('synthetic busy admission')

    monkeypatch.setattr(r.seat, '_admit_transition', busy)
    r.svc.fresh_handoffs()
    assert not r.launches and fresh_handoff.load(r.svc.runtime, 'worker') == before


@pytest.mark.parametrize('event', ['a renewal', 'a closure'])
def test_a_stopped_restart_at_the_tick_decides_its_handoff_under_admission(staged, monkeypatch, event):
    r = staged
    handoff = reported(r)
    fresh_handoff.request(r.seat, reason='synthetic restart', expected_launch=r.seat.launched(), service=r.svc,
                          restart=True, immediate=False)
    monkeypatch.setattr(fresh_handoff, '_unavailable', lambda *a: True)
    done = in_the_gap(r, monkeypatch, (lambda: renew(r)) if event == 'a renewal' else (lambda: close(r, handoff)))
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and handoff.body not in r.launches[-1][-1]
    if event == 'a renewal':
        assert done[0].body in r.launches[-1][-1], 'the newest proof, read under admission'
    else:
        missing = f'the newest handoff report on {r.order.short} names no open handoff of its own on it'
        assert f'qd > no handoff carried: {missing}' in r.launches[-1][-1]
        assert any(f'No handoff was carried: {missing}' in body for body in notices(r))
    assert shown(r.svc) is None, 'no new hold on this route'


@pytest.mark.parametrize('route', ROUTES)
def test_an_absent_record_pin_is_no_proof_and_no_other_record_stands_for_it(staged, monkeypatch, route):
    r = staged
    handoff = reported(r)
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    fresh_handoff.save(r.svc.runtime, 'worker', {**data, 'record': None})  # no record was pinned when it was asked
    take(r, route, monkeypatch)
    missing = f'the record handoff {handoff.short} was asked on was not pinned'
    assert handoff.body not in r.launches[-1][-1] and f'qd > no handoff carried: {missing}' in r.launches[-1][-1]
    assert any(f'No handoff was carried: {missing}' in body for body in notices(r))


@pytest.mark.parametrize('join', [None, *sorted(JOINS)])
def test_a_record_size_request_needs_its_record_pin_on_every_staged_route(staged, join):
    r = staged
    handoff = reported(r)
    if join is not None:
        fresh_handoff.request(r.seat, reason='synthetic join', expected_launch=r.seat.launched(), service=r.svc,
                              **JOINS[join])
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    fresh_handoff.save(r.svc.runtime, 'worker', {**data, 'record': None})
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: {fresh_handoff.UNPINNED}'
    assert not r.launches and words in shown(r.svc)
    [notice] = told(r)
    assert notice.body.startswith(words)


def test_an_independent_staged_restart_with_no_record_pin_gets_no_new_hold(running):
    r = running
    usage(r.svc, 'first', 0.2)
    result = fresh_handoff.request(r.seat, reason='synthetic restart', expected_launch=r.seat.launched(),
                                   service=r.svc, restart=True, immediate=False)
    assert result.disposition == 'staged'
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert not data.get('record_size')
    fresh_handoff.save(r.svc.runtime, 'worker', {**data, 'record': None})
    [order] = handoff_orders(r)
    handoff = report_handoff(r, order)
    r.source.end('Synthetic final reply')
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and handoff.body in r.launches[-1][-1] and shown(r.svc) is None


# -- a manual qd fresh beside a counted record-size handoff: its own proof, and the route that does start it --------

QUEUE_WORDS = f'What waits in its program cannot be settled ({idle.OWN_WATCH_NOTICE}), so input may be waiting'


def refusing(r, monkeypatch):
    """The ordinary manual proof of waiting input refusing on the unresolved queue row, in the words end_proof gives
    it (end_proof.read: a record whose queue error cannot be settled); every other part of qd fresh is its own."""
    words = end_proof.words(r.seat, 'fresh', QUEUE_WORDS)

    def require(seat, verb):
        assert verb == 'fresh'
        raise end_proof.Held(words)

    monkeypatch.setattr(end_proof, 'require', require)
    monkeypatch.setattr(handoff_refresh, 'ordinary_fresh_notice', lambda seat: None)
    return words


def manual(r):
    """What a manual qd fresh says at its ordinary proof, and what qd down's verdict says it would refuse with."""
    with pytest.raises(end_proof.Held) as held:
        r.seat._ordinary_fresh_proof({})
    return str(held.value), r.seat._fresh_verdict()


def test_a_manual_refusal_names_the_counted_handoff_and_the_routes_that_start_it(staged, monkeypatch):
    r = staged
    handoff = reported(r)
    r.queue['unresolved'] = True
    words = refusing(r, monkeypatch)
    route = fresh_handoff.COUNTED_ROUTE.format(handoff=handoff.id, name='worker')
    refusal, verdict = manual(r)
    assert refusal == verdict == f'{words} {route}', 'its own cause kept whole, then the handoff and its route'
    assert refusal.startswith(words) and QUEUE_WORDS in refusal, 'the refusal cause is unchanged'
    assert refusal != words and handoff.id in refusal, 'never a bare queue refusal beside a counted handoff'
    routes = ('next proved rest', 'qd down worker --override REASON', 'qd up worker --fresh')
    assert all(part in route for part in routes), 'both routes are named'
    assert not r.launches and fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'waiting', 'nothing started'
    assert f'qd fresh worker refuses now: {verdict}' in r.seat._down_refusal(None), 'qd down says the same'
    r.svc.fresh_handoffs()  # the route it names: the ship's own start, over the same queue row
    assert len(r.launches) == 1 and handoff.body in r.launches[-1][-1]


@pytest.mark.parametrize('case', ['no report yet', 'its reporting turn still running', 'stale after a later turn',
                                  'an unreadable proof', 'an unproved posting turn'])
def test_without_a_counted_record_size_handoff_the_manual_refusal_is_unchanged(staged, monkeypatch, case):
    r = staged
    if case == 'its reporting turn still running':
        report_handoff(r, r.order)
    elif case != 'no report yet':
        reported(r)
    if case == 'stale after a later turn':
        later_turn(r)
    elif case == 'an unreadable proof':
        def unreadable(*a, **k):
            raise OSError('generated unreadable record')
        monkeypatch.setattr(fresh_handoff, '_proof_now', unreadable)
    elif case == 'an unproved posting turn':
        monkeypatch.setattr(compaction, 'posted_in_last_turn', lambda *a: False)
    r.queue['unresolved'] = True
    words = refusing(r, monkeypatch)
    refusal, verdict = manual(r)
    assert refusal == words and verdict == words, 'missing or doubtful evidence names no handoff and no route'
    assert not r.launches


def test_a_seat_with_no_record_size_request_keeps_its_refusal_unchanged(running, monkeypatch):
    r = running
    r.svc.store.new('order', 'worker', 'worker', 'Synthetic note that is no handoff')
    words = refusing(r, monkeypatch)
    refusal, verdict = manual(r)
    assert refusal == words and verdict == words and not r.launches


# -- a stale stage asks again at a proved rest, or gives way to a later request that still stands -------------------

def current_order(r):
    return compaction.decode(fresh_handoff.load(r.svc.runtime, 'worker')['order'])


def open_requests(r):
    """Every open request for the seat's handoff, from the ship or from a systems seat."""
    return [m for m in r.svc.store.for_seat('worker') if (m.kind, m.to, m.subject) == ('order', 'worker',
            handoff_refresh.SUBJECT) and m.sender != 'worker' and r.svc.store.is_open(m)]


def delivered(r, order):
    s = r.seat
    r.svc.attempts.close(r.svc.attempts.open(order, s.name, s.launched().pane, s.launched().pid, s.launched().at),
                         'delivered')


def later_request(r, sender):
    """A later request of the ship's (its compaction threshold, in the one form) or of the systems seat's."""
    if sender == 'ship':
        body = handoff_refresh.request_text(False, handoff_refresh.THRESHOLD_LEAD)
        return r.svc.store.new('order', post.SHIP, 'worker', body, subject=handoff_refresh.SUBJECT)
    return r.svc.store.new('order', sender, 'worker', handoff_refresh.request_text(False),
                           subject=handoff_refresh.SUBJECT)


def gave_way(r, order):
    return [m for m in r.svc.store.replies(order) if m.kind == 'report' and 'gave way to the later request' in m.body]


def test_a_stale_handoff_at_a_proved_rest_asks_again_once_and_the_answer_to_that_request_starts_once(staged):
    r = staged
    handoff = reported(r)
    later_turn(r)  # input after its report, then a rest: stale, and its words forbid a renewal on that request
    r.svc.fresh_handoffs()
    asked = current_order(r)
    assert asked.id != r.order.id and handoff_refresh.STALE_AGAIN in asked.body
    assert handoff_refresh.ASKED_AGAIN not in asked.body, 'it never says the seat reported protected work open'
    assert handoff_refresh.ship_request(asked) == 'record-size', 'the form is still the ship\'s record-size request'
    assert open_requests(r) == [asked], 'the closed request replaced: one stands'
    assert shown(r.svc) is None and told(r) == [] and not r.launches, 'asked, not refused'
    r.svc.fresh_handoffs()
    assert current_order(r).id == asked.id and len(open_requests(r)) == 1, 'asked once'
    delivered(r, asked)
    r.order = asked
    renewed = renew(r)
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and renewed.body in r.launches[-1][-1] and handoff.body not in r.launches[-1][-1]


def test_an_older_handoff_closed_after_going_stale_asks_again_once(staged):
    r = staged
    handoff = reported(r)
    later_turn(r)
    close(r, handoff)  # the seat closed its own handoff once it went stale
    r.svc.fresh_handoffs()
    asked = current_order(r)
    assert asked.id != r.order.id and open_requests(r) == [asked] and not r.launches
    r.svc.fresh_handoffs()
    assert current_order(r).id == asked.id


@pytest.mark.parametrize('sender', ['ship', 'spock'])
def test_a_stale_stage_gives_way_to_a_later_open_request_and_settles_once(staged, sender):
    """The record-size stage's handoff went stale when the seat took input; the ship's later compaction request (or
    the systems seat's) stood beside it. The stage settles in its favour, once, and holds the seat no longer."""
    r = staged
    reported(r)
    later_turn(r, ended=False)  # stale, at no proved rest yet: the later request still decides
    later = later_request(r, sender)
    r.svc.fresh_handoffs()
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert data['phase'] == 'superseded' and data['yielded_to'] == later.id and 'yield_notice' not in data
    assert open_requests(r) == [later], 'its own request was already answered: only the later one stands'
    assert gave_way(r, r.order) == [] and shown(r.svc) is None and not r.launches
    held = handoff_refresh.lifecycle_hold(r.seat) or ''
    assert 'a conversation handoff of it is staged' not in held
    again = Service(r.seat.ship, r.seat.tmux)  # a restarted service keeps the settlement and yields nothing twice
    try:
        again.fresh_handoffs()
    finally:
        again.ledger.close()
    r.svc.fresh_handoffs()
    assert fresh_handoff.load(r.svc.runtime, 'worker') == data and open_requests(r) == [later]


def test_a_request_asked_again_and_unanswered_gives_way_to_a_later_one_and_is_closed_once(staged):
    r = staged
    reported(r)
    later_turn(r)
    r.svc.fresh_handoffs()
    asked = current_order(r)
    later = later_request(r, 'ship')
    assert len(open_requests(r)) == 2  # the moment the later request is filed
    r.svc.fresh_handoffs()
    assert fresh_handoff.load(r.svc.runtime, 'worker')['yielded_to'] == later.id
    assert len(gave_way(r, asked)) == 1 and open_requests(r) == [later], 'never two requests standing after a pass'
    r.svc.fresh_handoffs()
    assert len(gave_way(r, asked)) == 1, 'closed once'


def test_a_yield_cut_short_after_its_save_publishes_its_closing_report_once(staged, monkeypatch):
    r = staged
    reported(r)
    later_turn(r)
    r.svc.fresh_handoffs()
    asked = current_order(r)
    later_request(r, 'spock')
    real, cut = fresh_handoff._publish_yield, []

    def publish(store, data):
        if not cut:
            cut.append(1)
            raise OSError('synthetic: cut short after the save')
        return real(store, data)
    monkeypatch.setattr(fresh_handoff, '_publish_yield', publish)
    r.svc.fresh_handoffs()
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert data['phase'] == 'superseded' and data['yield_notice'] and gave_way(r, asked) == []
    r.svc.fresh_handoffs()
    r.svc.fresh_handoffs()
    assert len(gave_way(r, asked)) == 1, 'published once, by its saved id'


def test_an_ask_again_cut_short_after_its_save_publishes_the_saved_request_once(staged, monkeypatch):
    r = staged
    reported(r)
    later_turn(r)
    real, cut = fresh_handoff._publish_order, []

    def publish(store, data):
        if not cut and handoff_refresh.STALE_AGAIN in compaction.decode(data['order']).body:
            cut.append(1)
            raise OSError('synthetic: cut short after the save')
        return real(store, data)
    monkeypatch.setattr(fresh_handoff, '_publish_order', publish)
    r.svc.fresh_handoffs()
    saved = current_order(r)
    assert saved.id != r.order.id and open_requests(r) == []
    r.svc.fresh_handoffs()
    r.svc.fresh_handoffs()
    assert open_requests(r) == [saved] and current_order(r).id == saved.id, 'the saved request, once'


def test_a_current_report_is_never_displaced_by_a_later_request(staged):
    r = staged
    reported(r)  # a handoff that counts
    later_request(r, 'spock')
    r.svc.fresh_handoffs()
    assert fresh_handoff.load(r.svc.runtime, 'worker').get('yielded_to') is None


def test_a_later_request_from_no_systems_seat_is_not_one_to_give_way_to(staged):
    r = staged
    reported(r)
    later_turn(r)
    r.svc.store.new('order', 'synthetic-other', 'worker', handoff_refresh.request_text(False),
                    subject=handoff_refresh.SUBJECT)
    r.svc.fresh_handoffs()
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    assert data['phase'] == 'waiting' and data.get('yielded_to') is None
    assert handoff_refresh.STALE_AGAIN in current_order(r).body, 'asked again instead'


@pytest.mark.parametrize('stands', [True, False], ids=['its handoff stands', 'its handoff was closed'])
def test_a_later_request_answered_with_a_handoff_that_still_stands_is_given_way_to(staged, stands):
    """Both later requests came before the seat's answer: the ship's threshold request and the systems seat's. In ONE
    answering turn the seat closes its old stage handoff, posts a new handoff under the threshold request, reports on
    the systems request naming it (the wrong parent) and then on the threshold request naming it. Both requests are
    closed; the threshold's handoff stands, posted and reported in the seat's last turn. The stage gives way to the
    threshold request, once across two passes, and asks nothing again. With that handoff closed in the same turn,
    nothing stands: it asks again instead."""
    from quarterdeck import idle as idle_module
    r = staged
    old = reported(r)
    threshold = later_request(r, 'ship')
    systems = later_request(r, 'spock')
    delivered(r, threshold)
    delivered(r, systems)
    r.source.begin('Synthetic answering input', r.seat.spec.model, 'high')
    r.svc.store.new('report', 'worker', post.SHIP, 'Synthetic: the earlier handoff is closed.', re=old.id)
    own = r.svc.store.new('order', 'worker', 'worker', 'Synthetic notes for the threshold request', re=threshold.id)
    systems_report = r.svc.store.new('report', 'worker', post.SHIP, report_body(systems, own.id), re=systems.id)
    threshold_report = r.svc.store.new('report', 'worker', post.SHIP, report_body(threshold, own.id), re=threshold.id)
    if not stands:
        r.svc.store.new('report', 'worker', post.SHIP, 'Synthetic: that handoff is closed too.', re=own.id)
    r.source.end('Synthetic answering reply')
    assert systems_report.at <= threshold_report.at and open_requests(r) == [], 'both later requests closed'
    state = idle_module.reading(r.seat).state
    assert compaction.posted_in_last_turn(state, own.at, threshold_report.at), 'the successor is no stale handoff'
    for _ in range(2):
        r.svc.fresh_handoffs()
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    if stands:
        assert data['phase'] == 'superseded' and data['yielded_to'] == threshold.id and not r.launches
        assert current_order(r).id == r.order.id, 'nothing asked again'
        assert shown(r.svc) is None and gave_way(r, r.order) == []
        assert [m for m in r.svc.store.for_seat('worker') if handoff_refresh.STALE_AGAIN in (m.body or '')] == []
    else:
        assert data['phase'] == 'waiting' and data.get('yielded_to') is None
        assert handoff_refresh.STALE_AGAIN in current_order(r).body


def not_ready_then_rest(r):
    delivered(r, r.order)
    r.source.begin('Synthetic preparing input', r.seat.spec.model, 'high')
    r.svc.store.new('report', 'worker', post.SHIP, handoff_refresh.NOT_READY, re=r.order.id)
    r.source.end('Synthetic preparing reply')
    later_turn(r)


@pytest.mark.parametrize('later', [False, True])
def test_the_record_size_readings_ask_again_gives_way_as_the_pass_does(staged, later):
    r = staged
    not_ready_then_rest(r)
    if later:
        request = later_request(r, 'spock')
    asked = fresh_handoff.ask_again(r.svc, r.seat, expected_launch=r.seat.launched())
    data = fresh_handoff.load(r.svc.runtime, 'worker')
    if later:
        assert asked is None and data['phase'] == 'superseded' and data['yielded_to'] == request.id
        assert len(gave_way(r, r.order)) == 0 and open_requests(r) == [request], 'no duplicate request published'
    else:
        assert asked is not None and handoff_refresh.ASKED_AGAIN in asked.body and open_requests(r) == [asked]
