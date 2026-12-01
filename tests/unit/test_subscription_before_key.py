"""A key paid by use is a seat's fallback only when every subscription it names is spent for it.

Synthetic ships, readings and keys only: no provider is read and no key is called (the adapters' usage reader fails
the test if it is asked).
"""

from dataclasses import replace
from datetime import timedelta
from itertools import product
from types import SimpleNamespace

import pytest

from quarterdeck import post, quota, resting_failover, watch
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.service import Service
from quarterdeck.ship import Pool, load
from . import test_cross_program_failover as failover_fixture
from .test_cross_program_failover import running, usage  # noqa: F401
from .test_key_moves import key_return, report_return_handoff, return_orders  # noqa: F401
from .test_key_pool_doors import KEY, keyed
from .test_status_holds import read, view  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


# -- the decision, for every place of the key in every list ------------------------------------------------------------

def lists():
    """Every list of one, two or three subscriptions with one key at every place in it."""
    for count in (1, 2, 3):
        subscriptions = [f'sub{n}' for n in range(1, count + 1)]
        for place in range(count + 1):
            yield tuple(subscriptions[:place] + ['paid'] + subscriptions[place:])


CASES = [(pools, source, room) for pools in lists() for source in pools for room in (True, False)]


def expected(pools, source, room):
    """The rule, written out on its own: later choices then earlier ones, every subscription before the key, and the
    key only when every subscription is spent."""
    index = pools.index(source)
    rotation = pools[index + 1:] + pools[:index]
    subscriptions = [name for name in rotation if name != 'paid']
    if room and subscriptions:
        return subscriptions[0]
    return 'paid' if 'paid' in rotation else None


@pytest.fixture
def matrix(tmp_path, key_file, monkeypatch):
    monkeypatch.setattr(CodexHarness, 'usage', lambda *a: pytest.fail('test queried a real provider'))
    key_file.write(paid=KEY)
    built = []

    def make(pools, source):
        folder = tmp_path / f'ship-{len(built)}'
        folder.mkdir()
        declared = ''.join(f'[pools.{name}]\nprovider="openai"\n' for name in pools if name != 'paid')
        (folder / 'ship.toml').write_text('[ship]\nname="synthetic"\n' + declared
                                          + '[pools.paid]\nprovider="openai"\napi_key="keys:paid"\n'
                                          + '[sessions.crew]\n[seats.worker]\nsession="crew"\nharness="codex"\n'
                                          + f'pool={list(pools)!r}\n'.replace("'", '"'))
        ship = load(folder)
        tmux = SimpleNamespace(pane=lambda ident: None, capture=lambda *a, **k: '')
        svc = Service(ship, tmux)
        built.append(svc)
        seat = svc.seat('worker')
        seat.move_to(source)
        return svc, seat

    yield make
    for svc in built:
        svc.ledger.close()


@pytest.mark.parametrize('pools,source,room', CASES,
                         ids=[f"{'-'.join(p)}:from-{s}:{'room' if r else 'spent'}" for p, s, r in CASES])
def test_every_subscription_comes_before_the_key_wherever_it_stands(matrix, pools, source, room):
    svc, seat = matrix(pools, source)
    for name in pools:
        if name != 'paid':
            usage(svc, name, 1.0 if name == source or not room else 0.2)
    if source == 'paid':
        seat.ship.pools['paid'] = replace(seat.ship.pools['paid'], budget='0.000001 USD/day')
        svc.ledger.spend = lambda pool, since: (1.0, 0) if pool == 'paid' else (0.0, 0)
    ordered = quota.candidate_pools(seat)
    assert source == 'paid' or ordered[-1] == 'paid', 'the key last'
    chosen, waits = quota.destination(svc.ledger, seat, lambda name: quota.cached_open(seat.ship, svc.ledger, name, seat))
    assert chosen == expected(pools, source, room)
    assert waits is None, 'every subscription is either open or proved spent here'


# -- each state of a subscription, on every automatic route ------------------------------------------------------------

def age(svc, pool, hours=2):
    svc.ledger.db.execute('UPDATE pools SET read_at=? WHERE pool=?', ((post.now() - timedelta(hours=hours)).isoformat(), pool))
    svc.ledger.db.commit()


def state(svc, pool, kind):
    """``third`` in one state. Only 'spent' proves it spent; only 'room' gives it room."""
    at = post.now()
    if kind == 'room':
        usage(svc, pool, 0.2)
    elif kind == 'spent':
        usage(svc, pool, 1.0)
    elif kind == 'unread':
        svc.ledger.record_usage(pool, Usage((), at, 'synthetic unread'))
    elif kind == 'stale':
        usage(svc, pool, 1.0)
        age(svc, pool)
    elif kind == 'reset':
        svc.ledger.record_usage(pool, Usage((Window('5h', 1.0, at - timedelta(minutes=1)),), at - timedelta(hours=5)))
    elif kind == 'resting':
        usage(svc, pool, 0.2)
        age(svc, pool, hours=6)  # nobody reads it: the last reading shows room, too old to route by
    else:
        raise AssertionError(kind)


STATES = ['room', 'spent', 'unread', 'stale', 'resting']
OUTCOME = {'room': 'third', 'spent': 'second'}  # every other state: the seat waits at its wall


@pytest.fixture(params=[False, True], ids=['crew', 'person'])
def on_first(request, monkeypatch, tmp_path, key_file):
    """first (a subscription, spent), second (the key), third (a subscription): a crew seat or a person's."""
    r = request.getfixturevalue('view')
    if request.param:
        r.seat.ship.sessions['crew'] = replace(r.seat.ship.sessions['crew'], human=True)
    key_file.write(paid=KEY)
    keyed(r, 'second')
    return r


@pytest.mark.parametrize('kind', STATES)
def test_every_automatic_route_decides_alike(on_first, kind, monkeypatch):
    r = on_first
    state(r.svc, 'third', kind)
    want = OUTCOME.get(kind)
    # the status line's preview
    held = read(r).held
    if want is None:
        assert held == ['worker (its key waits until third is proved spent)']
        assert 'its key waits until third is proved spent' in read(r).line()
    else:
        assert held == []
    # the restart or fresh start of a walled seat
    choice, why = r.seat.launch_choice(current_walled=True)
    assert choice == (want or 'first'), why
    # the resting move: tried only where no subscription or key can be taken
    trials = []
    monkeypatch.setattr(resting_failover, 'eligible_source', lambda seat: True)
    monkeypatch.setattr(Service, '_try_resting_failover', lambda self, seat, *a: trials.append(a[0]))
    # the move at a limit
    r.svc.failover()
    assert r.seat.pool.name == (want or 'first')
    assert len(r.launches) == (0 if want is None else 1)
    assert trials == ([] if want else [('third', 'second')]), 'a resting subscription is tried before any key'


def test_the_resting_moves_admission_reads_the_same_decision(on_first):
    r = on_first
    state(r.svc, 'third', 'resting')
    chosen, waits = quota.destination(r.svc.ledger, r.seat, lambda n: quota.cached_open(r.seat.ship, r.svc.ledger, n, r.seat))
    assert (chosen, waits) == (None, 'its key waits until third is proved spent'), \
        'an open key no longer keeps the resting subscription from its trial'


@pytest.mark.parametrize('kind', ['room', 'unread', 'stale', 'reset', 'resting'])
def test_a_change_between_the_decision_and_the_move_keeps_the_seat_off_its_key(on_first, kind):
    r = on_first
    state(r.svc, 'third', 'spent')
    assert quota.destination(r.svc.ledger, r.seat, lambda n: r.svc.known_open(r.seat, n))[0] == 'second'
    state(r.svc, 'third', kind)  # after the decision, before the move
    r.svc._move_at_break(r.seat, 'second')
    assert r.seat.pool.name == 'first' and r.launches == []


def test_an_unchanged_decision_still_moves_to_the_key(on_first):
    r = on_first
    state(r.svc, 'third', 'spent')
    r.svc._move_at_break(r.seat, 'second')
    assert r.seat.pool.name == 'second' and len(r.launches) == 1


# -- limits of the whole subscription and of one model's window --------------------------------------------------------

SCOPED = ('["first", {pool="second",harness="claude",model="synthetic-target"}, '
          '{pool="third",harness="claude",model="claude-fable-5-2"}]')


@pytest.fixture
def scoped(monkeypatch, request, key_file):
    monkeypatch.setattr(failover_fixture, 'CHOICES', SCOPED)
    r = request.getfixturevalue('running')
    key_file.write(paid=KEY)
    keyed(r, 'second')
    return r


@pytest.mark.parametrize('window,want', [
    (Window('5h', 1.0, None), 'second'),  # the whole subscription
    (Window('fable / 7d', 1.0, None, group='fable'), 'second'),  # this seat's model's window
    (Window('sonnet / 7d', 1.0, None, group='sonnet'), 'third'),  # another model's window: room for this seat
], ids=['whole', 'its-model', 'another-model'])
def test_a_subscription_is_spent_for_this_seats_model(scoped, window, want):
    r = scoped
    at = post.now()
    others = [] if window.name == '5h' else [Window('5h', 0.2, at + timedelta(hours=1))]
    r.svc.ledger.record_usage('third', Usage((replace(window, resets_at=at + timedelta(hours=1)), *others), at))
    r.svc.failover()
    assert r.seat.pool.name == want and len(r.launches) == 1


# -- the key itself --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('fault', ['missing', 'refused', 'budget'])
def test_a_key_missing_refused_or_over_its_budget_is_never_taken(on_first, key_file, fault, monkeypatch):
    r = on_first
    state(r.svc, 'third', 'spent')
    if fault == 'missing':
        key_file.write(other=KEY)
    elif fault == 'refused':
        key_file.path.write_text(f'paid = "{KEY}\n')  # not a key file it can read
    else:
        ship = r.seat.ship
        ship.pools['second'] = replace(ship.pools['second'], budget='1 USD/month')
        monkeypatch.setattr(r.svc.ledger, 'spend', lambda pool, since: (2.0, 0) if pool == 'second' else (0.0, 0))
    r.svc.failover()
    assert r.seat.pool.name == 'first' and r.launches == []
    assert read(r).held == ['worker'], 'held at its limit, as before; nothing waits for a subscription'


# -- back from a key, and no loop -------------------------------------------------------------------------------------

def test_a_seat_on_its_key_goes_back_and_never_loops(key_return):
    r = key_return  # on its key once first and third were spent; first then has room, and a return is staged
    for _ in range(3):
        r.svc.failover()
    [order] = return_orders(r)
    report_return_handoff(r, order)
    r.created[-1].end('Handoff ready.')
    r.svc.fresh_handoffs()
    assert r.seat.pool.name == 'first' and len(r.launches) == 2, 'back to the first earlier subscription with room'
    for _ in range(3):
        r.svc.fresh_handoffs()
        r.svc.failover()
    assert r.seat.pool.name == 'first' and len(r.launches) == 2, 'nothing moves back and forth'


def test_a_seat_on_its_key_keeps_the_return_rule_of_today_for_a_later_subscription(running, key_file):
    """[first, key, third]: on its key, the seat goes back only to an earlier subscription with room, as today. A
    later one with room does not call it back; it is taken at the key's own limit, before any other key."""
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'second')
    usage(r.svc, 'third', 1.0)
    r.svc.failover()
    assert r.seat.pool.name == 'second' and len(r.launches) == 1
    usage(r.svc, 'third', 0.2)
    for _ in range(3):
        r.svc.failover()
    assert r.seat.pool.name == 'second' and len(r.launches) == 1, 'the return rule is unchanged'
    r.seat.ship.pools['second'] = replace(r.seat.pool, budget='0.000001 USD/day')
    r.svc.account()
    r.svc.ledger.spend = lambda pool, since: (1.0, 0) if pool == 'second' else (0.0, 0)
    assert quota.current_walled(r.seat, r.svc.ledger)
    r.svc.failover()
    assert r.seat.pool.name == 'third' and len(r.launches) == 2


def test_a_just_reset_subscription_is_read_again_before_any_key(on_first, monkeypatch):
    r = on_first
    at = post.now()
    r.svc.ledger.record_usage('third', Usage((Window('5h', 1.0, at - timedelta(minutes=1)),), at - timedelta(hours=5)))
    assert read(r).held == ['worker (its key waits until third is proved spent)'], 'the preview reads nothing'
    reads = []

    def provider(service, pool, reader):
        reads.append(pool.name)
        return Usage((Window('5h', 0.0, post.now() + timedelta(hours=5)),), post.now())
    monkeypatch.setattr(quota, 'read_usage', provider)
    r.svc.failover()
    assert reads == ['third'] and r.seat.pool.name == 'third' and len(r.launches) == 1


def test_a_seat_at_a_limit_never_takes_a_key_it_does_not_name(view):
    r = view
    state(r.svc, 'third', 'spent')
    usage(r.svc, 'second', 1.0)
    r.svc.failover()
    assert r.seat.pool.name == 'first' and r.launches == [] and read(r).held == ['worker']
