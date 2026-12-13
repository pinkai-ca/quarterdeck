"""A crew seat that is signed out needs the human, and moves meanwhile to another subscription it names.

The real lifecycle and record adapters with synthetic processes and walls (test_cross_program_failover's ``running``
fixture): a Codex seat on 'first', with 'second' and 'third' on Claude declared after it. Its first subscription has
room, so nothing but the sign-out moves it. Nobody signs in and no program is reached.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import door as doormod, signed_out, watch
from quarterdeck.door import Reading
from quarterdeck.harness.types import AUTHENTICATION
from tests.unit.test_cross_program_failover import running, usage  # noqa: F401  (the fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

SCREEN = 'its program shows its sign-in screen'


def signed_out_by(monkeypatch, reason):
    """The door's alarm reading of the seat: its measured sign-in screen, or another reason."""
    monkeypatch.setattr(doormod.Door, 'human_obstruction',
                        lambda self: (Reading(False, reason, 'needs a human'), reason))


def line(r):
    return watch.facts(r.seat.ship, r.seat.tmux, walls=[], login=[]).line()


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


def test_keys_and_endpoints_never_read_signed_out():
    seat = SimpleNamespace(session=SimpleNamespace(human=False), pool=SimpleNamespace(endpoint=None, paid_by_key=True))
    assert not signed_out.eligible(seat)
    seat.pool = SimpleNamespace(endpoint='http://127.0.0.1:8000/v1', paid_by_key=False)
    assert not signed_out.eligible(seat)
    seat.pool = SimpleNamespace(endpoint=None, paid_by_key=False)
    assert signed_out.eligible(seat)
