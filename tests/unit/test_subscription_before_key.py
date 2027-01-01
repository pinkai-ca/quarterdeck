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
from quarterdeck.seat import Launched, Seat
from quarterdeck.ship import Pool, ShipError, load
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
    if want == 'third':
        failover_fixture.current_handoff(r)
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
    if want == 'third':
        failover_fixture.current_handoff(r)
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
    failover_fixture.current_handoff(r)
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


# -- the seat's own subscription, read afresh at every admission of a key ---------------------------------------------

def own(svc, kind):
    """``first``, the seat's own subscription, after the decision that chose the key."""
    at = post.now()
    if kind == 'spent':
        usage(svc, 'first', 1.0)
    elif kind == 'open':
        usage(svc, 'first', 0.2)
    elif kind == 'reset':
        svc.ledger.db.execute("UPDATE pools SET used=1.0, resets_at=?, read_at=? WHERE pool='first'",
                              ((at - timedelta(minutes=1)).isoformat(), (at - timedelta(hours=5)).isoformat()))
        svc.ledger.db.commit()
    elif kind == 'stale':
        age(svc, 'first')
    elif kind == 'unreadable':
        svc.ledger.db.execute("UPDATE pools SET error='synthetic unreadable' WHERE pool='first'")
        svc.ledger.db.commit()
    elif kind == 'resting':
        usage(svc, 'first', 0.2)
        age(svc, 'first', hours=6)
    else:
        raise AssertionError(kind)


@pytest.mark.parametrize('kind', ['spent', 'open', 'reset', 'stale', 'unreadable', 'resting'])
def test_the_move_at_a_limit_reads_the_seats_own_subscription_again_before_its_key(on_first, kind):
    r = on_first
    state(r.svc, 'third', 'spent')
    assert quota.destination(r.svc.ledger, r.seat, lambda n: r.svc.known_open(r.seat, n)) == ('second', None)
    own(r.svc, kind)  # between the decision and the move
    r.svc._move_at_break(r.seat, 'second')
    moved = kind == 'spent'
    assert r.seat.pool.name == ('second' if moved else 'first') and len(r.launches) == int(moved)
    if not moved:
        assert quota.key_wait(r.svc.ledger, r.seat) == 'its key waits until first is proved spent'


@pytest.mark.parametrize('kind', ['spent', 'open', 'reset', 'stale', 'unreadable', 'resting'])
def test_a_restart_off_a_wall_reads_it_again_before_the_source_is_retired(on_first, kind, monkeypatch):
    r = on_first
    state(r.svc, 'third', 'spent')
    assert r.seat.launch_choice(current_walled=True)[0] == 'second'
    original = Seat._observe_selection

    def changes_meanwhile(seat, *args, **kwargs):
        own(r.svc, kind)  # after the choice, before the last admission
        return original(seat, *args, **kwargs)
    monkeypatch.setattr(Seat, '_observe_selection', changes_meanwhile)
    moved = r.seat._relaunch_off_wall(resume=True)
    if kind == 'spent':
        assert moved is not None and r.seat.pool.name == 'second' and len(r.launches) == 1
    else:
        assert moved is None and r.seat.pool.name == 'first' and r.launches == [], 'relaunched where it is'


# -- a launch that chooses its pool by itself -------------------------------------------------------------------------

LAUNCH_STATES = ['all-spent', 'room', 'unread', 'stale', 'reset']
LAUNCH_CASES = [(pools, saved, kind) for pools in lists() for saved in (None, *pools) for kind in LAUNCH_STATES]


def first_subscription(pools):
    return next(name for name in pools if name != 'paid')


def subscription_state(svc, name, kind):
    at = post.now()
    if kind in ('all-spent', 'stale'):
        usage(svc, name, 1.0)
        if kind == 'stale':
            age(svc, name)
    elif kind == 'room':
        usage(svc, name, 0.2)
    elif kind == 'unread':
        svc.ledger.record_usage(name, Usage((), at, 'synthetic unread'))
    elif kind == 'reset':
        usage(svc, name, 1.0)
        svc.ledger.db.execute('UPDATE pools SET resets_at=?, read_at=? WHERE pool=?',
                              ((at - timedelta(minutes=1)).isoformat(), (at - timedelta(hours=5)).isoformat(), name))
        svc.ledger.db.commit()


@pytest.mark.parametrize('pools,saved,kind', LAUNCH_CASES,
                         ids=[f"{'-'.join(p)}:saved-{s}:{k}" for p, s, k in LAUNCH_CASES])
def test_a_launch_takes_a_key_listed_after_a_subscription_only_once_every_subscription_is_spent(matrix, pools, saved,
                                                                                                    kind):
    svc, seat = matrix(pools, saved or pools[0])
    if saved is None:
        (seat.trusted / 'pool').unlink()  # a first launch: nothing saved
    unproved = first_subscription(pools)
    for name in pools:
        if name != 'paid':
            subscription_state(svc, name, kind if name == unproved else 'all-spent')
    first_choice = pools[0] == 'paid'
    try:
        choice, why = seat.launch_choice()
    except ShipError as error:
        choice, why = None, str(error)
    if first_choice or kind == 'all-spent':
        assert choice == 'paid', why  # a key listed first is the seat's own first choice; else every one is spent
    elif kind == 'room':
        assert choice == unproved, why
    else:
        assert choice == unproved, why  # kept where it is saved and unproved; else the first not proved spent


DESK = ('secondary', 'primary', 'paid')


def desk_reset(svc):
    """Just after a reset: primary saved and spent, secondary reset and not read since."""
    usage(svc, 'primary', 1.0)
    subscription_state(svc, 'secondary', 'reset')


READINGS = ['open', 'unread', 'resting', 'stale', 'reset', 'spent']


def reading(svc, name, kind):
    if kind == 'open':
        usage(svc, name, 0.2)
    elif kind == 'resting':
        usage(svc, name, 0.2)
        age(svc, name, hours=6)
    else:
        subscription_state(svc, name, {'spent': 'all-spent'}.get(kind, kind))


@pytest.mark.parametrize('saved_spent', [True, False], ids=['saved-proved-spent', 'saved-not-proved'])
@pytest.mark.parametrize('kind', READINGS)
@pytest.mark.parametrize('saved', ['secondary', 'primary'])
@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
def test_the_desks_list_for_each_saved_choice_and_reading(matrix, saved, kind, saved_spent, human):
    svc, seat = matrix(DESK, saved)
    if human:
        seat.ship.sessions['crew'] = replace(seat.ship.sessions['crew'], human=True)
    other = 'primary' if saved == 'secondary' else 'secondary'
    reading(svc, saved, 'spent' if saved_spent else 'stale')
    reading(svc, other, kind)
    choice, why = seat.launch_choice()
    if kind == 'open':
        want = other
    elif not saved_spent:
        want = saved  # not proved spent: kept, as before
    elif kind == 'spent':
        want = 'paid'  # every subscription proved spent
    else:
        want = other
        assert why == (f'its saved {saved} is proved spent; {other} is the first subscription not proved spent, its '
                       f'room not proved; its key waits until {other} is proved spent')
    assert choice == want, why


def test_the_desks_list_just_after_a_reset_launches_on_no_key(matrix):
    svc, seat = matrix(DESK, 'primary')
    desk_reset(svc)
    assert seat.launch_choice() == ('secondary', (
        'its saved primary is proved spent; secondary is the first subscription not proved spent, its room not '
        'proved; its key waits until secondary is proved spent'))


def test_a_repeated_launch_settles_and_never_goes_back_and_forth(matrix):
    svc, seat = matrix(DESK, 'primary')
    desk_reset(svc)
    for _ in range(3):
        choice, _ = seat.launch_choice()
        assert choice == 'secondary'
        seat.move_to(choice)  # it launched there
    usage(svc, 'secondary', 1.0)  # its room then proves spent after the start
    for _ in range(3):
        assert seat.launch_choice()[0] == 'paid', 'every subscription proved spent: the key, and nothing back'
    seat.move_to('paid')
    usage(svc, 'primary', 0.2)
    assert seat.launch_choice()[0] == 'primary'


def test_a_list_with_no_fallback_key_launches_as_before(matrix):
    svc, seat = matrix(('secondary', 'primary'), 'primary')
    desk_reset(svc)
    assert seat.launch_choice() == ('primary', 'saved choice retained; room unknown on secondary')


def test_a_saved_key_no_one_chose_for_this_launch_is_no_choice(matrix):
    svc, seat = matrix(DESK, 'paid')
    desk_reset(svc)
    assert seat.launch_choice() == ('secondary', (
        'its saved key paid is a fallback no one chose for this launch; secondary is the first subscription not '
        'proved spent, its room not proved; its key waits until secondary is proved spent'))


def test_a_persons_explicit_choice_of_the_key_for_this_launch_still_wins(matrix):
    svc, seat = matrix(DESK, 'primary')
    desk_reset(svc)
    seat.move_to('paid', explicit=True)
    assert seat.launch_choice() == ('paid', 'chosen for this launch by qd set')


def test_with_no_ledger_a_launch_never_reaches_its_key(matrix, monkeypatch):
    from quarterdeck import ledger
    svc, seat = matrix(DESK, 'paid')
    monkeypatch.setattr(ledger.Ledger, 'reading', lambda path: None)
    choice, why = seat.launch_choice()
    assert choice == 'secondary' and 'no ledger proves its subscriptions spent' in why


def test_a_saved_choice_no_longer_declared_never_reaches_the_key(matrix):
    svc, seat = matrix(DESK, 'primary')
    (seat.trusted / 'pool').write_text('withdrawn\n')
    usage(svc, 'primary', 1.0)
    usage(svc, 'secondary', 1.0)
    age(svc, 'secondary')  # shown spent, not proved: no declared choice is shown to have room
    choice, why = seat.launch_choice()
    assert choice == 'secondary' and 'no longer declared' in why and 'its key waits until secondary' in why


def test_an_unusable_saved_key_never_reaches_a_fallback_key(matrix, key_file):
    svc, seat = matrix(DESK, 'paid')
    key_file.write(other=KEY)  # the saved key's own key is missing
    desk_reset(svc)
    choice, why = seat.launch_choice()
    assert choice == 'secondary' and choice != 'paid'


def test_an_ordinary_up_and_a_reboot_launch_on_no_key(running, key_file):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third')  # [first, second, third (the key)]
    r.seat.move_to('second')
    usage(r.svc, 'second', 1.0)
    subscription_state(r.svc, 'first', 'reset')
    r.live['pane'] = None  # down: after qd down, or after the machine restarted
    proof = r.seat.up()
    assert r.seat.pool.name == 'first' and 'its room not proved' in proof, 'the first not proved spent, never the key'


def test_a_reading_that_changes_between_the_choice_and_the_launch_stops_the_key(running, key_file, monkeypatch):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third')
    usage(r.svc, 'second', 1.0)
    r.live['pane'] = None
    assert r.seat.launch_choice()[0] == 'third', 'every subscription is spent when it is chosen'
    chose = Seat.launch_choice

    def then_resets(seat, **kwargs):
        found = chose(seat, **kwargs)
        usage(r.svc, 'first', 0.2)  # the seat's first choice resets after the choice, before the launch
        return found
    monkeypatch.setattr(Seat, 'launch_choice', then_resets)
    with pytest.raises(ShipError, match='^worker: not launched on its key third: its key waits until first is proved spent$'):
        r.seat.up()
    assert r.launches == []


def test_the_status_preview_of_a_launch_says_the_same(matrix, tmp_path):
    from quarterdeck import cli
    svc, seat = matrix(DESK, 'paid')
    for name in ('secondary', 'primary'):
        usage(svc, name, 1.0)
    age(svc, 'secondary')
    words = cli.pool_order_guidance(seat.ship, seat, '["secondary", "primary", "paid"]')
    assert ('qd up worker launches it on secondary (its saved key paid is a fallback no one chose for this launch; '
            'secondary is the first subscription not proved spent, its room not proved; its key waits until '
            'secondary is proved spent)') in words


def test_a_restart_never_moves_a_seat_that_is_up_by_the_launch_rule(on_first):
    r = on_first
    reading(r.svc, 'third', 'stale')  # not proved spent: no key; no subscription known open: no move
    choice, why = r.seat.launch_choice(current_walled=True)
    assert choice == 'first' and 'its key waits until third is proved spent' in why


# -- whose choice a saved key is --------------------------------------------------------------------------------------

def test_a_persons_one_time_choice_is_used_by_one_launch_and_then_the_rule_decides(running, key_file):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third')
    usage(r.svc, 'second', 1.0)
    subscription_state(r.svc, 'first', 'reset')
    r.live['pane'] = None
    r.seat.move_to('third', explicit=True)  # qd set worker pool=third on a down seat
    assert r.seat.launch_choice() == ('third', 'chosen for this launch by qd set')
    r.seat.up()
    assert r.seat.pool.name == 'third' and not (r.seat.trusted / 'pool-explicit').exists(), 'used once'
    r.live['pane'] = None
    assert r.seat.launch_choice()[0] == 'first', 'the next launch: a fallback no one chose for it'


@pytest.mark.parametrize('record', ['old', 'unreadable', 'live-selection'])
def test_no_other_record_counts_as_a_persons_choice_of_the_key(matrix, record):
    svc, seat = matrix(DESK, 'paid')
    desk_reset(svc)
    explicit = seat.trusted / 'pool-explicit'
    if record == 'old':
        explicit.write_text('primary\n')  # a choice for a launch that is not this one: it names another pool
    elif record == 'unreadable':
        explicit.mkdir()
    else:  # a person's qd set on the live launch binds that launch only
        Launched('%9', 9, post.now().isoformat(), 'paid', None, ['codex'], 'synthetic', 'codex',
                 pool_selected='paid').write(seat.trusted / 'launch.json')
    try:
        choice, why = seat.launch_choice()
    except (OSError, ShipError) as error:
        choice, why = None, str(error)
    assert choice != 'paid', why


# -- a recorded key, replayed by the next service after a restart between the down and the up -------------------------

class Crash(BaseException):
    pass


DEAD = dict(version=1, pid=999999999, start='synthetic-start-zzzz', token='synthetic-owner-zzzz', device=1, inode=1)


def recorded(r, kind='failover', *, pool='second', harness='claude', resume=False):
    """What a service that died after its down and before its up leaves: the intent naming the key it chose."""
    from quarterdeck import relaunch_intent
    import json
    from datetime import datetime, timezone
    before = r.seat.launched().at
    r.live['pane'] = None
    folder = relaunch_intent.folder(r.svc.runtime)
    folder.mkdir(parents=True, exist_ok=True)
    relaunch_intent.path(r.svc.runtime, 'worker').write_text(json.dumps(dict(
        version=1, seat='worker', kind=kind, resume=resume, at=datetime.now(timezone.utc).isoformat(),
        phase=relaunch_intent.RELAUNCHING, owner=DEAD, before=before,
        destination={'pool': pool, 'harness': harness})) + '\n')


def next_service(r):
    from quarterdeck import relaunch_intent
    logs = []
    svc = SimpleNamespace(runtime=r.svc.runtime, ship=r.seat.ship, seat=lambda name: r.seat, store=r.svc.store,
                          log=lambda event, **data: logs.append((event, data)))
    relaunch_intent.finish(svc)
    return logs


def intent(r):
    from quarterdeck import relaunch_intent
    import json
    path = relaunch_intent.path(r.svc.runtime, 'worker')
    return json.loads(path.read_text()) if path.exists() else None


@pytest.fixture(params=[False, True], ids=['crew', 'person'])
def keyed_down(request, key_file):
    r = request.getfixturevalue('running')
    if request.param:
        r.seat.ship.sessions['crew'] = replace(r.seat.ship.sessions['crew'], human=True)
    key_file.write(paid=KEY)
    keyed(r, 'second')
    usage(r.svc, 'third', 1.0)  # when the key was chosen, every subscription was spent
    return r


@pytest.mark.parametrize('kind', ['open', 'unread', 'resting', 'stale', 'reset', 'spent'])
def test_a_recorded_key_is_replayed_only_while_the_rule_still_admits_it(keyed_down, kind):
    r = keyed_down
    recorded(r)
    reading(r.svc, 'third', kind)  # meanwhile, before the next service
    logs = next_service(r)
    if kind == 'spent':
        assert r.seat.pool.name == 'second' and len(r.launches) == 1
    else:
        assert r.seat.pool.name == 'third' and len(r.launches) == 1, logs
        assert any(d.get('outcome') == 'rechosen' and d.get('key') == 'second' and d.get('pool') == 'third'
                   for _, d in logs)
        assert any('Moved to pool third' in m.body for m in r.svc.store.for_seat('worker')), 'it says truly where'
    assert intent(r) is None


@pytest.mark.parametrize('kind', ['failover', 'relaunch', 'after-order', 'refusal', 'compaction', 'server-recovery'])
def test_every_automatic_kind_chooses_again_and_a_persons_choice_replays(keyed_down, kind):
    r = keyed_down
    recorded(r, kind)
    reading(r.svc, 'third', 'open')
    next_service(r)
    assert r.seat.pool.name == 'third' and len(r.launches) == 1


def test_a_persons_recorded_choice_of_the_key_is_replayed_as_it_was(keyed_down):
    r = keyed_down
    recorded(r, 'select')
    reading(r.svc, 'third', 'open')
    next_service(r)
    assert r.seat.pool.name == 'second' and len(r.launches) == 1


def test_an_unknown_kind_is_never_a_persons_choice_and_nothing_starts(keyed_down):
    r = keyed_down
    recorded(r, 'bogus')
    reading(r.svc, 'third', 'open')
    logs = next_service(r)
    assert r.launches == [] and any(d.get('outcome') == 'refused' for _, d in logs)


def test_a_reading_that_changes_between_the_recovery_and_the_launch_stops_the_key(keyed_down, monkeypatch):
    from quarterdeck import relaunch_intent
    r = keyed_down
    recorded(r)
    decided = relaunch_intent._key_rechosen

    def then_opens(*args):
        found = decided(*args)  # still admitted here: every subscription spent
        reading(r.svc, 'third', 'open')
        return found
    monkeypatch.setattr(relaunch_intent, '_key_rechosen', then_opens)
    logs = next_service(r)
    assert r.launches == [] and r.seat.pool.name == 'first'
    assert intent(r)['phase'] == relaunch_intent.FAILED and 'is not replayed' in intent(r)['error']
    assert next_service(r) == [] and r.launches == [], 'named once, and nothing loops'


@pytest.mark.parametrize('point', ['after-choice', 'after-launch'])
def test_a_crash_at_each_point_never_replays_the_old_key_or_launches_twice(keyed_down, point, monkeypatch):
    from quarterdeck import relaunch_intent
    r = keyed_down
    recorded(r)
    reading(r.svc, 'third', 'open')
    patch = monkeypatch.context()
    m = patch.__enter__()

    if point == 'after-choice':
        m.setattr(Seat, '_up_on_recorded_pool', lambda *a, **k: (_ for _ in ()).throw(Crash()))
    else:
        original = relaunch_intent._remove

        def dies(runtime, name):
            raise Crash()
        m.setattr(relaunch_intent, '_remove', dies)
    with pytest.raises(Crash):
        next_service(r)
    saved = intent(r)
    assert saved['destination']['pool'] == 'third', 'the saved intent shows the new choice, never the old key'
    patch.__exit__(None, None, None)
    reading(r.svc, 'third', 'open')
    next_service(r)  # the service after that
    assert len(r.launches) == (0 if point == 'after-choice' else 1)
    assert r.seat.pool.name != 'second'


def test_no_ledger_never_replays_the_key(keyed_down, monkeypatch):
    from quarterdeck import ledger
    r = keyed_down
    recorded(r)
    monkeypatch.setattr(ledger.Ledger, 'reading', lambda path: None)
    next_service(r)
    assert r.seat.pool.name != 'second'


@pytest.mark.parametrize('fault', ['missing', 'refused', 'budget'])
def test_a_recorded_key_that_cannot_pay_is_never_started(keyed_down, key_file, fault, monkeypatch):
    r = keyed_down
    recorded(r)
    if fault == 'missing':
        key_file.write(other=KEY)
    elif fault == 'refused':
        key_file.path.write_text(f'paid = "{KEY}\n')
    else:
        ship = r.seat.ship
        ship.pools['second'] = replace(ship.pools['second'], budget='1 USD/month')
        monkeypatch.setattr(r.svc.ledger, 'spend', lambda pool, since: (2.0, 0) if pool == 'second' else (0.0, 0))
    next_service(r)
    assert not (r.seat.is_up and r.seat.pool.name == 'second'), 'never started on that key'


def test_a_rechosen_subscription_whose_launch_fails_is_named_once(keyed_down, monkeypatch):
    r = keyed_down
    recorded(r)
    reading(r.svc, 'third', 'open')
    monkeypatch.setattr(Seat, '_up', lambda *a, **k: (_ for _ in ()).throw(ShipError('synthetic: unavailable')))
    next_service(r)
    assert intent(r)['phase'] == 'failed' and r.launches == []
    assert next_service(r) == []


def test_a_move_off_a_wall_takes_later_choices_then_earlier_ones(matrix):
    svc, seat = matrix(('sub1', 'sub2', 'sub3', 'paid'), 'sub2')
    for name, used in (('sub1', 0.2), ('sub2', 1.0), ('sub3', 0.2)):
        usage(svc, name, used)
    assert seat.launch_choice(current_walled=True)[0] == 'sub3', 'later first, as at every limit'
    usage(svc, 'sub3', 1.0)
    assert seat.launch_choice(current_walled=True)[0] == 'sub1'


@pytest.mark.parametrize('hold', ['refusal', 'declared-down'])
def test_holds_still_come_first_for_a_recorded_key(keyed_down, hold):
    from quarterdeck import refusal
    r = keyed_down
    recorded(r)
    reading(r.svc, 'third', 'open')
    if hold == 'refusal':
        refusal.save(r.svc.runtime, 'worker', [{'stage': 'held', 'launch': {'pane': '%1', 'pid': 101, 'at': 'x'},
                                                'record': 'x', 'turn': None, 'code': None, 'words': '',
                                                'quarantined': [], 'notices': [], 'reason': 'synthetic'}])
    else:
        r.seat.spec = replace(r.seat.spec, up=False)
    logs = next_service(r)
    assert r.launches == [] and intent(r)['destination']['pool'] == 'second', 'nothing read or launched past a hold'
    assert not any(d.get('outcome') == 'rechosen' for _, d in logs)


def test_server_recovery_reads_the_key_again_at_its_launch(running, key_file, monkeypatch):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third')
    usage(r.svc, 'second', 1.0)
    r.live['pane'] = None  # the tmux server is gone; recovery brings the seat back as server_recovery does
    chose = Seat.launch_choice

    def then_resets(seat, **kwargs):
        found = chose(seat, **kwargs)
        usage(r.svc, 'first', 0.2)
        return found
    monkeypatch.setattr(Seat, 'launch_choice', then_resets)
    with pytest.raises(ShipError, match='not launched on its key third: its key waits until first is proved spent'):
        r.seat._up_with_pool_choice(True, require_resume_target=True)
    assert r.launches == []


def test_a_fresh_start_from_a_withdrawn_pool_reads_the_key_again(running, key_file, monkeypatch):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third')
    usage(r.svc, 'second', 1.0)
    monkeypatch.setattr(Seat, 'withdrawn_pool', property(lambda seat: 'withdrawn'))
    chose = Seat.launch_choice

    def then_resets(seat, **kwargs):
        found = chose(seat, **kwargs)
        usage(r.svc, 'first', 0.2)
        return found
    monkeypatch.setattr(Seat, 'launch_choice', then_resets)
    with pytest.raises(ShipError, match='not started fresh on its key third: its key waits until first is proved spent'):
        r.seat.fresh(explicit=True)
    assert r.launches == []


# -- (b): a recorded resumed move whose key may not be replayed continues on a subscription of the same program -------

def four_pools(tmp_path, choices):
    from quarterdeck.ship import load as load_ship
    (tmp_path / 'ship.toml').write_text('''[ship]
name="synthetic"
[pools.first]
provider="openai"
[pools.second]
provider="openai"
api_key="keys:paid"
[pools.third]
provider="openai"
[pools.fourth]
provider="anthropic"
[sessions.crew]
[seats.worker]
session="crew"
harness="codex"
model="synthetic-source"
effort="high"
pool=''' + choices + '''
[seats.worker.settings]
source_only=true
''')
    return load_ship(tmp_path)


FOURTH = '{pool="fourth",harness="claude",model="synthetic-fourth"}'


@pytest.fixture(params=[('crew', 'last'), ('person', 'last'), ('crew', 'first')],
                ids=['crew', 'person', 'other-program-listed-first'])
def resumed(request, monkeypatch, key_file):
    """[first, second (a codex key), third, fourth (claude)], on first (codex): the key was taken, resumed, when every
    subscription was spent, and the service died between the down and the up."""
    who, where = request.param
    choices = (f'["first", "second", "third", {FOURTH}]' if where == 'last'
               else f'[{FOURTH}, "first", "second", "third"]')
    def declared(tmp_path, _):
        saved = tmp_path / 'runtime' / 'trusted' / 'worker' / 'pool'
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text('first\n')  # it runs on first, wherever first stands in its list
        return four_pools(tmp_path, choices)
    monkeypatch.setattr(failover_fixture, 'declaration', declared)
    r = request.getfixturevalue('running')
    if who == 'person':
        r.seat.ship.sessions['crew'] = replace(r.seat.ship.sessions['crew'], human=True)
    key_file.write(paid=KEY)
    usage(r.svc, 'third', 1.0)
    usage(r.svc, 'fourth', 1.0)
    recorded(r, pool='second', harness='codex', resume=True)
    return r


def relaunch_status(r):
    from quarterdeck import relaunch_intent
    return relaunch_intent.status(r.seat.ship, {'worker': r.seat})


@pytest.mark.parametrize('kind', ['open', 'unread', 'stale'])
def test_a_resumed_move_continues_on_a_subscription_of_the_same_program(resumed, kind):
    r = resumed
    reading(r.svc, 'third', kind)
    usage(r.svc, 'fourth', 0.2)  # another program with room is never room for a resumed conversation
    logs = next_service(r)
    assert r.seat.pool.name == 'third' and len(r.launches) == 1 and 'resume' in r.launches[0], logs
    assert intent(r) is None


def test_with_no_same_program_subscription_left_it_stays_down_and_is_named(resumed):
    r = resumed
    usage(r.svc, 'fourth', 0.2)  # room only on another program; every codex subscription spent
    next_service(r)
    assert r.launches == []
    words = ('its recorded key second is not replayed (its key waits until fourth is proved spent); no subscription '
             'running codex may continue its conversation, and no new one is started in its place')
    assert intent(r)['error'] == words
    print('\nSTATUS', relaunch_status(r))
    assert relaunch_status(r) == [f'worker: relaunch not finished from its intent ({words[:200]}); needs a human: qd up worker']
    assert next_service(r) == [] and r.launches == [], 'named once; nothing loops'


def test_a_resume_that_cannot_be_proved_on_the_chosen_pool_stays_down(resumed, monkeypatch):
    from quarterdeck.harness import resume_target
    r = resumed
    reading(r.svc, 'third', 'open')
    monkeypatch.setattr(Seat, '_require_resume', lambda seat, *a, **k: (_ for _ in ()).throw(
        resume_target.Unproved('worker', 'synthetic: not proved')))
    next_service(r)
    assert r.launches == []
    assert intent(r)['error'].startswith('its recorded key second is not replayed (its conversation is not proved on '
                                         'third); no subscription running codex may continue its conversation')



@pytest.mark.parametrize('point', ['before-choosing', 'after-choosing', 'after-saving', 'after-launching',
                                   'after-a-refusal'])
def test_a_crash_at_each_point_launches_once_at_most_and_never_the_old_key(resumed, point, monkeypatch):
    from quarterdeck import relaunch_intent
    r = resumed
    reading(r.svc, 'third', 'open')
    patch = monkeypatch.context()
    m = patch.__enter__()
    if point == 'after-choosing':
        chosen = relaunch_intent._key_rechosen

        def dies(*args):
            chosen(*args)
            raise Crash()
        m.setattr(relaunch_intent, '_key_rechosen', dies)
    elif point == 'after-saving':
        m.setattr(Seat, '_up_on_recorded_pool', lambda *a, **k: (_ for _ in ()).throw(Crash()))
    elif point == 'after-launching':
        m.setattr(relaunch_intent, '_remove', lambda *a: (_ for _ in ()).throw(Crash()))
    elif point == 'after-a-refusal':
        m.setattr(Seat, '_up', lambda *a, **k: (_ for _ in ()).throw(ShipError('synthetic launch refused')))
    if point in ('after-choosing', 'after-saving', 'after-launching'):
        with pytest.raises(Crash):
            next_service(r)
    elif point == 'after-a-refusal':
        next_service(r)
    patch.__exit__(None, None, None)
    reading(r.svc, 'third', 'open')
    for _ in range(3):
        next_service(r)  # each later service
    assert len(r.launches) <= 1 and not (r.seat.is_up and r.seat.pool.name == 'second')
    saved = intent(r)
    if point == 'after-saving':
        assert saved['destination']['pool'] == 'third' and saved['phase'] == relaunch_intent.FINISHING
        assert r.launches == []
    elif point == 'after-a-refusal':
        assert saved['phase'] == relaunch_intent.FAILED and saved['error'] == 'synthetic launch refused'
        assert r.launches == []
    else:
        assert saved is None and r.seat.pool.name == 'third' and len(r.launches) == 1
    print(point, relaunch_status(r))


# -- the key's own usability, read again at the last boundary before the source is retired ------------------------------

OTHER_KEY = 'sk-synthetic-R8xN3yD0uA5mQ9wS4oJ7'
KEY_STATES = ['missing', 'unreadable', 'refused', 'replaced', 'working']


def key_now(key_file, how):
    """The key file after the key was chosen: never a real key, never read for its value here."""
    if how == 'missing':
        key_file.write(other=KEY)
    elif how == 'unreadable':
        key_file.path.chmod(0o000)
    elif how == 'refused':
        key_file.path.write_text('paid = "unterminated\n')
    elif how == 'replaced':
        key_file.write(paid=OTHER_KEY)


def after(monkeypatch, owner, name, effect):
    original = getattr(owner, name)

    def then(*args, **kwargs):
        found = original(*args, **kwargs)
        effect()
        return found
    monkeypatch.setattr(owner, name, then)


def source_kept(r):
    return r.live['pane'] is not None and r.seat.pool.name == 'first' and r.launches == []


@pytest.mark.parametrize('how', KEY_STATES)
def test_the_move_at_a_limit_reads_its_key_again_before_the_source_is_retired(on_first, key_file, monkeypatch, how):
    r = on_first
    state(r.svc, 'third', 'spent')
    after(monkeypatch, Seat, '_observe_selection', lambda: key_now(key_file, how))  # the door's own key read
    r.svc.failover()
    if how in ('replaced', 'working'):
        assert r.seat.pool.name == 'second' and len(r.launches) == 1
    else:
        assert source_kept(r), 'the source is left as it is'


@pytest.mark.parametrize('change', ['subscription-open', 'own-reset', 'key-budget'])
def test_the_move_at_a_limit_reads_the_whole_rule_again_at_that_boundary(on_first, monkeypatch, change):
    r = on_first
    state(r.svc, 'third', 'spent')

    def effect():
        if change == 'subscription-open':
            state(r.svc, 'third', 'room')
        elif change == 'own-reset':
            own(r.svc, 'reset')
        else:
            r.seat.ship.pools['second'] = replace(r.seat.ship.pools['second'], budget='1 USD/month')
            monkeypatch.setattr(r.svc.ledger, 'spend', lambda pool, since: (2.0, 0) if pool == 'second' else (0.0, 0))
    after(monkeypatch, Seat, '_observe_selection', effect)
    r.svc.failover()
    assert source_kept(r)


@pytest.mark.parametrize('how', KEY_STATES)
def test_a_restart_off_a_wall_reads_its_key_again_before_the_source_is_retired(on_first, key_file, monkeypatch, how):
    r = on_first
    state(r.svc, 'third', 'spent')
    after(monkeypatch, Seat, '_observe_selection', lambda: key_now(key_file, how))
    moved = r.seat._relaunch_off_wall(resume=True)
    if how in ('replaced', 'working'):
        assert moved is not None and r.seat.pool.name == 'second'
    else:
        assert moved is None and source_kept(r), 'relaunched where it is'


@pytest.mark.parametrize('how', KEY_STATES)
def test_a_launch_of_a_down_seat_reads_its_key_again(running, key_file, monkeypatch, how):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third')
    usage(r.svc, 'second', 1.0)
    r.live['pane'] = None
    after(monkeypatch, Seat, 'launch_choice', lambda: key_now(key_file, how))
    if how in ('replaced', 'working'):
        r.seat.up()
        assert r.seat.pool.name == 'third' and len(r.launches) == 1
    else:
        with pytest.raises(ShipError, match=r'^worker: (not launched on its key third: its key third cannot be used: '
                                            r'.*|its pool third: .*; nothing was started)$'):
            r.seat.up()  # refused at the launch's own key door, or at the key rule's: before anything starts
        assert r.launches == [] and r.seat.pool.name == 'first', 'nothing started, its saved choice unchanged'


@pytest.mark.parametrize('how', KEY_STATES)
def test_a_fresh_start_from_a_withdrawn_pool_reads_its_key_again(running, key_file, monkeypatch, how):
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third')
    usage(r.svc, 'second', 1.0)
    monkeypatch.setattr(Seat, 'withdrawn_pool', property(lambda seat: 'withdrawn'))
    after(monkeypatch, Seat, 'launch_choice', lambda: key_now(key_file, how))
    monkeypatch.setattr(Seat, '_fresh_on_pool', lambda seat, pool: f'started on {pool}')  # its launch, after the check
    if how in ('replaced', 'working'):
        assert r.seat.fresh(explicit=True) == 'started on third'
    else:
        with pytest.raises(ShipError, match='^worker: not started fresh on its key third: its key third cannot be used'):
            r.seat.fresh(explicit=True)
        assert r.live['pane'] is not None


@pytest.mark.parametrize('how', ['missing', 'unreadable', 'refused'])
def test_a_recorded_key_that_cannot_be_used_is_chosen_again_never_replayed(keyed_down, key_file, how):
    r = keyed_down
    recorded(r)  # a recorded fresh start; every subscription spent
    key_now(key_file, how)
    logs = next_service(r)
    assert not (r.seat.is_up and r.seat.pool.name == 'second')
    assert any(d.get('outcome') == 'rechosen' and 'cannot be used' in d.get('reason', '') for _, d in logs), logs


@pytest.mark.parametrize('how', ['missing', 'unreadable', 'refused'])
def test_a_persons_unusable_key_is_refused_without_falling_back(on_first, key_file, monkeypatch, how):
    from quarterdeck.ship import KeyRefused
    r = on_first
    after(monkeypatch, Seat, '_observe_selection', lambda: key_now(key_file, how))
    with pytest.raises(KeyRefused, match='^worker: its pool second: .*; nothing was started$'):
        r.seat.failover_to('second')  # qd set worker pool=second: no key rule, its own door
    assert source_kept(r)


@pytest.mark.parametrize('how', ['missing', 'unreadable', 'refused'])
def test_a_first_listed_key_that_cannot_be_used_gives_way(matrix, key_file, how):
    svc, seat = matrix(('paid', 'sub1'), 'paid')
    usage(svc, 'sub1', 0.2)
    key_now(key_file, how)
    assert seat.launch_choice()[0] == 'sub1'


# -- the window that remains: a key changed after the last check, inside the down itself --------------------------------

def key_gone_after_the_preflight(monkeypatch, key_file):
    """The key goes after the fresh start's preflight, the last check before the stop: inside the down itself."""
    gone = []
    after(monkeypatch, Seat, '_preflight_fresh', lambda: (key_now(key_file, 'missing'), gone.append(True)))
    return gone


def test_after_the_last_check_at_a_limit_the_launch_refuses_and_the_seat_is_named_down(on_first, key_file, monkeypatch):
    r = on_first
    state(r.svc, 'third', 'spent')
    gone = key_gone_after_the_preflight(monkeypatch, key_file)  # the last in-process check
    r.svc.failover()
    assert gone == [True], 'the move was preflighted with its key in place'
    assert r.live['pane'] is None and r.launches == [], 'the source was retired; the launch refused at its own door'
    assert any('move to second held: seat is down after the failed transition; needs a human' in line
               for line in watch.service_holds(r.svc.runtime))


def test_after_the_last_check_off_a_wall_the_launch_refuses_nothing_started(on_first, key_file, monkeypatch):
    from quarterdeck.ship import KeyRefused
    r = on_first
    state(r.svc, 'third', 'spent')
    gone = key_gone_after_the_preflight(monkeypatch, key_file)
    with pytest.raises(KeyRefused, match='^worker: its pool second: key paid is not in .*; nothing was started$'):
        r.seat._relaunch_off_wall(resume=True)
    assert gone == [True]
    assert r.live['pane'] is None and r.launches == []


def test_a_key_gone_before_the_preflight_refuses_the_move_and_leaves_the_source_up(on_first, key_file, monkeypatch):
    """The refusal the launch would make is proved before the stop: the seat stays up where it was, nothing started."""
    from quarterdeck.seat import FreshPreflight
    r = on_first
    state(r.svc, 'third', 'spent')
    after(monkeypatch, Seat, '_key_admission', lambda: key_now(key_file, 'missing'))  # after the move's own key check
    with pytest.raises(FreshPreflight, match='^worker: its pool second: key paid is not in .*; nothing was started$'):
        r.seat._relaunch_off_wall(resume=True)
    assert source_kept(r)


# -- an interrupted start on a key that is the seat's own first choice, or on a seat that names only keys ----------------

@pytest.fixture(params=[False, True], ids=['crew', 'person'])
def first_choice_down(request, key_file):
    """[first (a codex key, its first choice), second, third (subscriptions)], down after a start was cut short."""
    r = request.getfixturevalue('running')
    if request.param:
        r.seat.ship.sessions['crew'] = replace(r.seat.ship.sessions['crew'], human=True)
    key_file.write(paid=KEY)
    keyed(r, 'first')
    return r


AUTOMATIC_KINDS = ['failover', 'relaunch', 'after-order', 'refusal', 'compaction', 'server-recovery']


@pytest.mark.parametrize('kind', AUTOMATIC_KINDS)
@pytest.mark.parametrize('later', ['open', 'unread', 'stale', 'spent'])
def test_a_first_choice_key_is_replayed_by_the_launch_rule_resumed(first_choice_down, later, kind):
    r = first_choice_down
    reading(r.svc, 'second', later)
    recorded(r, kind, pool='first', harness='codex', resume=True)
    logs = next_service(r)
    assert r.seat.pool.name == 'first' and len(r.launches) == 1, logs
    assert 'resume' in r.launches[0], 'the same conversation is kept'
    assert intent(r) is None and not any(d.get('outcome') == 'rechosen' for _, d in logs)


@pytest.mark.parametrize('kind', AUTOMATIC_KINDS)
@pytest.mark.parametrize('later', ['open', 'unread', 'stale', 'spent'])
def test_a_first_choice_key_is_replayed_by_the_launch_rule_fresh(first_choice_down, later, kind):
    r = first_choice_down
    reading(r.svc, 'second', later)
    recorded(r, kind, pool='first', harness='codex', resume=False)
    logs = next_service(r)
    assert r.seat.pool.name == 'first' and len(r.launches) == 1, logs
    assert 'resume' not in r.launches[0] and intent(r) is None


@pytest.fixture(params=['["first"]', '["first", {pool="second",harness="claude",model="synthetic-target"}]'],
                ids=['one-key', 'two-keys'])
def keys_only_down(request, key_file, monkeypatch):
    """A seat that names only keys: one, or two of them, every one of its pools paid by a key."""
    monkeypatch.setattr(failover_fixture, 'CHOICES', request.param)
    r = request.getfixturevalue('running')
    key_file.write(paid=KEY)
    for name in r.seat.spec.pools:
        keyed(r, name)
    assert quota.fallback_keys(r.seat) == [] and not quota.subscriptions(r.seat)
    recorded(r, 'failover', pool='first', harness='codex', resume=False)
    return r


@pytest.mark.parametrize('state', ['ordinary', 'no-ledger', 'catching-up', 'budget-spent'])
def test_a_seat_that_names_only_keys_is_replayed_as_before(keys_only_down, state, monkeypatch):
    from quarterdeck import ledger
    r = keys_only_down
    if state == 'no-ledger':
        monkeypatch.setattr(ledger.Ledger, 'reading', lambda path: None)
    elif state in ('catching-up', 'budget-spent'):
        r.seat.ship.pools['first'] = replace(r.seat.ship.pools['first'], budget='1 USD/month')
        if state == 'catching-up':
            monkeypatch.setattr(type(r.svc.ledger), 'catching_up', lambda self: True)
        else:
            monkeypatch.setattr(type(r.svc.ledger), 'spend', lambda self, pool, since: (2.0, 0))
    logs = next_service(r)
    assert r.seat.pool.name == 'first' and len(r.launches) == 1, logs
    assert intent(r) is None and not any(d.get('outcome') == 'rechosen' for _, d in logs)


@pytest.mark.parametrize('how', ['missing', 'unreadable', 'refused'])
def test_an_unusable_first_choice_key_still_cannot_start_and_its_door_says_why(first_choice_down, key_file, how):
    r = first_choice_down
    recorded(r, 'failover', pool='first', harness='codex', resume=False)
    key_now(key_file, how)
    next_service(r)
    assert r.launches == [] and intent(r)['phase'] == 'failed'
    assert intent(r)['error'].startswith('worker: its pool first: key'), \
        'the launch door refuses it: keyfile.problem in Seat._accept_pool, before anything is started'
