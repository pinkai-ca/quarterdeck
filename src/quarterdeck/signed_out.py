"""A crew seat that is signed out: it needs the human, and moves meanwhile to another subscription it names.

The ship's orders (the training paragraph, by the Admiral's word of 13 November 2026, kept on 12 December): a seat that
is signed out is shown in the status line as needing him, and works meanwhile on another subscription it names.

Signed out reads, for an up seat that no human owns, on a subscription (never a key or an endpoint, which sign in by
no screen), in the service's own reading of each crew seat's standing alarm (Service.needs_human):

- its program's own measured sign-in screen: the door's reading ``login``, which every adapter names so;
- the door's hold of a screen it could not read at a sign-in sign (the unread-screen delivery's own
  ``unread_screen.sign_of``, where the framework has it);
- a sign-in failure in the program past its guarded resumes (auth_failure: a reading that is not a wait).

The status line names such a seat as needing a human already, from the same readings. The observation is bound to the
seat's launch, so a move or a relaunch ends it. The failover pass then moves the seat as it moves one at a wall, to the
first destination quota.destination finds open among the subscriptions its declaration names, by the same idle proof,
never onto a key paid by use while a subscription is not proved spent, and never a seat in a session a human owns.
Where none is eligible, or the seat names no other, the hold is written here, fresh for a few seconds and refreshed on
every pass while it stands, and the status line names it (law: nothing-waits-silently). Nothing signs in, nothing is
typed, and no seat is moved back by this module: the move back to an earlier subscription is the failover's own.
"""

from __future__ import annotations

from . import move_hold

FILE = 'signed-out.json'
NO_DESTINATION = 'no other subscription it names is open'
SINGLE = 'it names no other subscription'
LOGIN = 'login'  # the door's reading of every adapter's measured sign-in screen


def eligible(seat) -> bool:
    """A seat whose sign-out the ship acts on: up, in no human's session, on a subscription."""
    pool = getattr(seat, 'pool', None)
    return (not seat.session.human and pool is not None and getattr(pool, 'endpoint', None) is None
            and not getattr(pool, 'paid_by_key', False))


def _sign_of(reason: str) -> str | None:
    try:
        from .unread_screen import sign_of  # the unread-screen delivery's own fixed kinds, where it has landed
    except ImportError:
        return None
    try:
        return sign_of(reason)
    except Exception:
        return None


def cause(reason: str | None, authentication: str | None, renewing: bool) -> str | None:
    """Why the seat reads signed out, from the readings Service.needs_human already made, or None."""
    if authentication and not renewing:
        return authentication
    if reason == LOGIN:
        return 'its program shows its sign-in screen'
    if reason and _sign_of(reason) == 'sign-in':
        return 'its screen shows a sign-in'
    return None


def observe(service, seat, why: str | None) -> None:
    """Keep the service's reading for the failover pass, bound to the launch it was read on."""
    seen = service.__dict__.setdefault('signed_out', {})
    launched = seat.launched() if why else None
    if why and launched is not None and eligible(seat):
        seen[seat.name] = (launched.pane, launched.pid, launched.at, why)
    else:
        seen.pop(seat.name, None)


def observed(service, seat) -> str | None:
    """The reading kept for this seat's current launch, or None."""
    found = service.__dict__.get('signed_out', {}).get(seat.name)
    launched = seat.launched()
    if found is None or launched is None or found[:3] != (launched.pane, launched.pid, launched.at):
        return None
    return found[3] if eligible(seat) else None


def path(seat):
    return seat.trusted / FILE


def publish(seat, why: str, detail: str) -> None:
    """The service's hold of a signed-out seat it cannot move: its cause and why, bound to its launch."""
    binding = move_hold.generation(seat)
    if binding is None:
        return
    try:
        move_hold._write(path(seat), dict(version=1, generation=binding, source=seat.pool.name, cause=why,
                                          detail=detail))
    except OSError:
        pass  # this reading grants nothing and never changes the move; the status line still names the human


def clear(seat) -> None:
    try:
        path(seat).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass  # a stale reading expires by itself within seconds


def line(seat) -> str | None:
    """The status line's words for a signed-out seat the service holds where it is, or None."""
    try:
        data = move_hold._fresh(seat, path(seat))
        if data['source'] != seat.pool.name or not isinstance(data['cause'], str) or not isinstance(data['detail'], str):
            return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return f"{seat.name}: signed out ({data['cause']}); {data['detail']}; needs the human to sign in"
