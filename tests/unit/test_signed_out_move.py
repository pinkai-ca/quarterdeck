"""A crew seat that is signed out needs the human, and moves meanwhile to another subscription it names.

The real lifecycle and record adapters with synthetic processes and walls (test_cross_program_failover's ``running``
fixture): a Codex seat on 'first', with 'second' and 'third' on Claude declared after it. Its first subscription has
room, so nothing but the sign-out moves it. Nobody signs in and no program is reached.
"""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import door as doormod, signed_out, watch
from quarterdeck.door import Reading
from quarterdeck.harness.types import AUTHENTICATION
from tests.unit.test_cross_program_failover import current_handoff, running, usage  # noqa: F401  (the fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

SCREEN = 'its program shows its sign-in screen'


def signed_out_by(monkeypatch, reason):
    """The door's alarm reading of the seat: its measured sign-in screen, or another reason."""
    monkeypatch.setattr(doormod.Door, 'human_obstruction',
                        lambda self: (Reading(False, reason, 'needs a human'), reason))


def line(r):
    return watch.facts(r.seat.ship, r.seat.tmux, walls=[], login=[]).line()


def holds(r):
    """The seat's holds whole, as qd status lists them; the line itself may shorten them to fit its width."""
    facts = watch.facts(r.seat.ship, r.seat.tmux, walls=[], login=[])
    assert 'worker' in facts.needs_human
    return ' · '.join(facts.seat_holds)


def test_the_signed_out_causes_are_read_from_the_alarm_reading_alone():
    assert signed_out.cause('login', None, False) == SCREEN
    assert signed_out.cause(None, f'{AUTHENTICATION}; relaunch did not cure it; needs attention', False).startswith(
        AUTHENTICATION)
    assert signed_out.cause(None, f'{AUTHENTICATION}; sign-in: waiting for the renewed pass', True) is None, \
        "a renewal still being waited for moves nothing"
    assert signed_out.cause('unknown dialog: x', None, False) is None
    assert signed_out.cause(None, None, False) is None


def test_a_crew_seat_at_its_sign_in_screen_moves_to_the_next_subscription_it_names(running, monkeypatch):
    r = running
    current_handoff(r)
    usage(r.svc, 'first', 0.0)  # no wall: only the sign-out moves it
    signed_out_by(monkeypatch, 'login')
    r.svc.needs_human(r.seat)
    assert signed_out.observed(r.svc, r.seat) == SCREEN
    r.svc.failover()
    assert r.seat.pool.name == 'second' and len(r.launches) == 1
    reports = [m.body for m in r.svc.store.for_seat('worker') if m.kind == 'report']
    assert any(f'moved to pool second from first: signed out: {SCREEN}' in body for body in reports), reports
    assert signed_out.observed(r.svc, r.seat) is None, "the reading was bound to the launch the move ended"
    r.svc.failover()
    assert len(r.launches) == 1, "moved once; the new launch is not signed out"


def test_with_no_other_subscription_open_the_hold_is_named_on_the_status_line(running, monkeypatch):
    r = running
    usage(r.svc, 'first', 0.0)
    for pool in ('second', 'third'):
        usage(r.svc, pool, 1.0)
    signed_out_by(monkeypatch, 'login')
    before = r.seat.launched()
    r.svc.needs_human(r.seat)
    r.svc.failover()
    assert r.seat.launched() == before and not r.launches
    shown = line(r)
    assert f'worker: signed out ({SCREEN}); {signed_out.NO_DESTINATION}' in shown
    assert 'needs the human to sign in' in shown
    signed_out_by(monkeypatch, None)  # signed in again: the hold ends with the reading
    r.svc.needs_human(r.seat)
    r.svc.failover()
    assert 'signed out' not in line(r) and not signed_out.path(r.seat).exists()


def test_a_seat_that_names_one_subscription_is_held_and_named(running, monkeypatch):
    r = running
    usage(r.svc, 'first', 0.0)
    spec = r.seat.ship.seats['worker']
    monkeypatch.setitem(r.seat.ship.seats, 'worker', replace(spec, pools=spec.pools[:1]))
    r.seat.spec = r.seat.ship.seats['worker']
    signed_out_by(monkeypatch, 'login')
    r.svc.needs_human(r.seat)
    r.svc.failover()
    assert not r.launches and f'{signed_out.SINGLE}; needs the human to sign in' in line(r)


def test_a_sign_in_failure_past_its_resumes_moves_the_seat_too(running, monkeypatch):
    from quarterdeck import auth_failure
    r = running
    current_handoff(r)
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, None)
    failed = f'{AUTHENTICATION}; relaunch did not cure it; needs attention'
    monkeypatch.setattr(auth_failure, 'status', lambda seat: failed)
    r.svc.needs_human(r.seat)
    r.svc.failover()
    assert r.seat.pool.name == 'second'


def test_a_renewal_being_waited_for_moves_nothing(running, monkeypatch):
    from quarterdeck import auth_failure
    r = running
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, None)
    monkeypatch.setattr(auth_failure, 'status', lambda seat: f'{AUTHENTICATION}; {auth_failure.WAITING}')
    r.svc.needs_human(r.seat)
    r.svc.failover()
    assert r.seat.pool.name == 'first' and not r.launches


@pytest.mark.parametrize('running', [True], indirect=True, ids=['human'])
def test_a_seat_in_a_human_session_is_never_moved_for_a_sign_out(running, monkeypatch):
    r = running
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, 'login')
    r.svc.needs_human(r.seat)
    assert signed_out.observed(r.svc, r.seat) is None
    r.svc.failover()
    assert r.seat.pool.name == 'first' and not r.launches
    assert signed_out.remembered(r.seat) == () and not signed_out.memory_path(r.seat).exists(), \
        "a human's seat remembers nothing"


def test_keys_and_endpoints_never_read_signed_out():
    seat = SimpleNamespace(session=SimpleNamespace(human=False), pool=SimpleNamespace(endpoint=None, paid_by_key=True))
    assert not signed_out.eligible(seat)
    seat.pool = SimpleNamespace(endpoint='http://127.0.0.1:8000/v1', paid_by_key=False)
    assert not signed_out.eligible(seat)
    seat.pool = SimpleNamespace(endpoint=None, paid_by_key=False)
    assert signed_out.eligible(seat)


# The memory of the subscriptions a seat was observed signed out on: bound to each pool's credential file
# by stat alone, never chosen again until that pool is proved signed in, and every one named on the status line.

TOKEN = 'synthetic-credential-value-never-copied'


@pytest.fixture
def credentials(running, monkeypatch, tmp_path):
    """A synthetic credential file for each pool, which the seat's memory binds to by its identity."""
    folder = tmp_path / 'synthetic-credentials'
    folder.mkdir()
    for name in ('first', 'second', 'third'):
        (folder / name).write_text(TOKEN)
    monkeypatch.setattr(signed_out, '_credential_file', lambda pool: folder / pool.name)
    return folder


def sign_in(folder, name):
    """A sign-in on the pool, as its program writes it: a new file put in the old one's place."""
    fresh = folder / f'.{name}.new'
    fresh.write_text(TOKEN + '-renewed')
    fresh.replace(folder / name)


def two_subscriptions(r, monkeypatch):
    spec = r.seat.ship.seats['worker']
    monkeypatch.setitem(r.seat.ship.seats, 'worker', replace(spec, pools=spec.pools[:2]))
    r.seat.spec = r.seat.ship.seats['worker']


def passes(r, count=3):
    for _ in range(count):
        r.svc.needs_human(r.seat)
        r.svc.failover()


def test_two_signed_out_subscriptions_move_once_and_then_hold_not_loop(running, credentials, monkeypatch):
    r = running
    current_handoff(r)
    two_subscriptions(r, monkeypatch)
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, 'login')
    passes(r, 1)
    assert r.seat.pool.name == 'second' and len(r.launches) == 1
    assert signed_out.remembered(r.seat) == ('first',), "the subscription it left signed out is remembered"
    passes(r)
    assert r.seat.pool.name == 'second' and len(r.launches) == 1, "held, never moved back to a signed-out first"
    assert signed_out.remembered(r.seat) == ('first', 'second')
    shown = holds(r)
    assert f'worker: signed out ({SCREEN}); needs the human to sign in to second, first' in shown, shown
    r.svc.__dict__.pop('signed_out', None)  # the service's own reading goes; the memory is the seat's file
    r.svc.failover()
    assert len(r.launches) == 1
    kept = signed_out.memory_path(r.seat).read_text()
    assert TOKEN not in kept and str(credentials) not in kept, "only the file's identity is kept"


def test_a_sign_in_on_one_clears_it_and_the_seat_moves_there_once(running, credentials, monkeypatch):
    r = running
    current_handoff(r)
    two_subscriptions(r, monkeypatch)
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, 'login')
    passes(r)
    assert r.seat.pool.name == 'second' and len(r.launches) == 1
    sign_in(credentials, 'first')
    assert signed_out.remembered(r.seat) == ('second',), "a changed credential file proves first signed in"
    passes(r, 1)
    assert r.seat.pool.name == 'second' and len(r.launches) == 1
    current_handoff(r)
    r.seat.fresh()
    assert r.seat.pool.name == 'first' and len(r.launches) == 2, "moved there once"
    passes(r)
    assert r.seat.pool.name == 'first' and len(r.launches) == 2, \
        "its launch there proved nothing: seen signed out again, it is remembered again and held"
    assert signed_out.remembered(r.seat) == ('first', 'second')
    assert f'worker: signed out ({SCREEN}); needs the human to sign in to first, second' in holds(r)


def test_a_successful_turn_on_a_remembered_subscription_clears_it(running, credentials, monkeypatch):
    r = running
    current_handoff(r)
    two_subscriptions(r, monkeypatch)
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, 'login')
    passes(r)
    assert signed_out.remembered(r.seat) == ('first', 'second')
    signed_out_by(monkeypatch, None)
    passes(r, 1)
    assert signed_out.remembered(r.seat) == ('first', 'second'), "its screen alone proves nothing"
    record = r.created[-1]
    record.begin('synthetic input after the sign-in', r.seat.spec.model, 'none')
    record.end('synthetic reply after the sign-in')
    passes(r, 1)
    assert signed_out.remembered(r.seat) == ('first',), "a successful turn on second, after the sign-out, clears it"
    assert r.seat.pool.name == 'second' and len(r.launches) == 1
    assert 'worker: first signed out, passed over; needs the human to sign in' in holds(r)


def test_a_move_at_a_wall_never_takes_a_remembered_subscription(running, credentials, monkeypatch):
    r = running
    current_handoff(r)
    usage(r.svc, 'first', 0.0)
    usage(r.svc, 'third', 1.0)
    signed_out_by(monkeypatch, 'login')
    passes(r, 1)
    assert r.seat.pool.name == 'second' and signed_out.remembered(r.seat) == ('first',)
    signed_out_by(monkeypatch, None)
    usage(r.svc, 'second', 1.0)  # second at its wall; third spent; only the remembered first has room
    passes(r)
    assert r.seat.pool.name == 'second' and len(r.launches) == 1
    assert 'worker: first signed out, passed over; needs the human to sign in' in holds(r)
    sign_in(credentials, 'first')
    passes(r, 1)
    assert r.seat.pool.name == 'second' and len(r.launches) == 1
    current_handoff(r)
    r.seat.fresh()
    assert r.seat.pool.name == 'first' and len(r.launches) == 2, "signed in again, first takes it at a fresh start"


def test_a_pool_the_seat_no_longer_names_is_forgotten(running, credentials, monkeypatch):
    r = running
    current_handoff(r)
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, 'login')
    passes(r, 1)
    assert signed_out.remembered(r.seat) == ('first',)
    spec = r.seat.ship.seats['worker']
    monkeypatch.setitem(r.seat.ship.seats, 'worker', replace(spec, pools=spec.pools[1:]))
    r.seat.spec = r.seat.ship.seats['worker']
    signed_out.settle(r.seat)
    assert signed_out.remembered(r.seat) == () and not signed_out.memory_path(r.seat).exists()


def test_an_unreadable_credential_file_judges_no_sign_in(tmp_path, monkeypatch):
    monkeypatch.setattr(signed_out, '_credential_file', lambda pool: tmp_path / 'absent')
    assert signed_out.identity(SimpleNamespace(name='x')) == 'missing'
    monkeypatch.setattr(signed_out, '_credential_file', lambda pool: None)
    assert signed_out.identity(SimpleNamespace(name='x')) == 'none'

    def unreadable(pool):
        raise OSError('synthetic')
    monkeypatch.setattr(signed_out, '_credential_file', unreadable)
    assert signed_out.identity(SimpleNamespace(name='x')) is signed_out.UNKNOWN
    seat = SimpleNamespace(ship=SimpleNamespace(pools={'x': SimpleNamespace(name='x')}))
    assert not signed_out._changed(seat, 'x', dict(identity=[1, 2, 3, 4, 5])), "unknown is never a change"


def test_a_sign_out_whose_memory_cannot_be_written_holds_the_seat_where_it_is(running, credentials, monkeypatch):
    r = running
    current_handoff(r)
    two_subscriptions(r, monkeypatch)
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, 'login')

    from quarterdeck import trusted_files
    original, failing = signed_out.durable.replace_file, {'on': True}

    def refused(target, *a, **k):
        if failing['on'] and Path(target).name == trusted_files.SIGNED_OUT_POOLS:
            raise OSError('synthetic: the memory cannot be written')
        return original(target, *a, **k)
    monkeypatch.setattr(signed_out.durable, 'replace_file', refused)
    passes(r)
    assert r.seat.pool.name == 'first' and not r.launches, "a move the next pass could undo is never made"
    assert f'worker: signed out ({SCREEN}); {signed_out.UNKEPT}; needs the human to sign in' in holds(r)
    failing['on'] = False
    passes(r, 1)
    assert r.seat.pool.name == 'second' and len(r.launches) == 1, "kept at last, it moves once"


def test_an_unreadable_memory_is_never_overwritten_and_holds_the_seat(running, credentials, monkeypatch):
    r = running
    two_subscriptions(r, monkeypatch)
    usage(r.svc, 'first', 0.0)
    signed_out_by(monkeypatch, 'login')
    damaged = signed_out.memory_path(r.seat)
    damaged.write_text('{"version": 1, "pools": {"second": "damaged"}}\n')
    passes(r)
    assert r.seat.pool.name == 'first' and not r.launches
    assert damaged.read_text() == '{"version": 1, "pools": {"second": "damaged"}}\n', "left for a person to see"
    shown = holds(r)
    assert 'its memory of signed-out subscriptions cannot be read' in shown, shown
    assert signed_out.remembered(r.seat) == ()
