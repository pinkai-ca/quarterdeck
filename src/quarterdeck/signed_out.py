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

The seat remembers each subscription it was observed signed out on (``trusted_files.SIGNED_OUT_POOLS``), across
passes, moves and restarts of the service, so that two signed-out subscriptions are never moved between on every
pass. Each is bound to the identity of that pool's credential file, read by ``stat`` alone (device, inode, size and
times): nothing of the file's content is read, copied or kept. A remembered subscription is never an automatic
destination of the seat (quota.candidate_pools, and the move back from a key). It is forgotten only once that pool
is proved signed in again: its credential file changed, or a turn the adapter proves successful ended on a launch on
it after the sign-out was observed. Starting a launch there proves nothing. Where every other subscription the seat
names is remembered, the seat moves nowhere and the status line names each of them as needing the human's sign-in.
A seat in a session a human owns is never observed, so it remembers nothing.
"""

from __future__ import annotations

from datetime import datetime
import json

from . import durable, move_hold, trusted_files

FILE = 'signed-out.json'
NO_DESTINATION = 'no other subscription it names is open'
SINGLE = 'it names no other subscription'
EVERY = 'every other subscription it names is signed out'
UNKEPT = 'its sign-out could not be kept, so it moves nowhere'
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
        remember(seat, launched, why)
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


# The memory of the subscriptions a seat was observed signed out on.

UNKNOWN = None  # a credential file that could not be read: no change is judged on it


def memory_path(seat):
    return seat.trusted / trusted_files.SIGNED_OUT_POOLS


def _credential_file(pool):
    from . import credential
    return credential.pool_file(pool)


def identity(pool):
    """The pool's credential file's identity, by stat alone: 'none' for a pool that shares no file, 'missing' for one
    that is not there, UNKNOWN for one that cannot be read. Its content is never opened."""
    try:
        source = _credential_file(pool) if pool is not None else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return UNKNOWN
    if source is None:
        return 'none'
    try:
        info = source.stat()
    except FileNotFoundError:
        return 'missing'
    except OSError:
        return UNKNOWN
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


class Unreadable(ValueError):
    """The memory is there but cannot be read: never overwritten, and the seat moves nowhere for a sign-out."""


def _load(seat) -> dict:
    """The remembered subscriptions; none where the file is absent. Unreadable where it is there but cannot be read
    whole, so that nothing forgotten by a damaged file is ever chosen again by a move that trusted it."""
    try:
        text = memory_path(seat).read_text()
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise Unreadable(f'its memory of signed-out subscriptions cannot be read ({type(error).__name__})') from error
    try:
        data = json.loads(text)
        pools = data['pools']
        if (data.get('version') != 1 or not isinstance(pools, dict)
                or not all(isinstance(name, str) and isinstance(entry, dict)
                           and all(isinstance(entry.get(key), str) for key in ('launch', 'observed', 'cause'))
                           for name, entry in pools.items())):
            raise ValueError('malformed')
        return pools
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise Unreadable('its memory of signed-out subscriptions cannot be read') from error


def _save(seat, pools: dict) -> bool:
    """Whether the memory now holds ``pools``. A failure is reported to the caller, never assumed away."""
    target = memory_path(seat)
    try:
        if not pools:
            target.unlink(missing_ok=True)
            return True
        target.parent.mkdir(parents=True, exist_ok=True)
        durable.replace_file(target, json.dumps(dict(version=1, pools=pools), sort_keys=True) + '\n')
        return True
    except OSError:
        return False


def _pool(seat, name):
    try:
        return seat.ship.pools[name]
    except (KeyError, AttributeError, TypeError):
        return None


def _changed(seat, name, entry) -> bool:
    """Whether the pool's credential file is no longer the one the sign-out was observed on."""
    now = identity(_pool(seat, name))
    return now is not UNKNOWN and entry.get('identity') is not UNKNOWN and now != entry.get('identity')


def remember(seat, launched, why: str) -> None:
    """Keep the subscription this launch was observed signed out on, bound to its credential file's identity. A
    launch whose subscription was proved signed in again since (its file changed) is not remembered a second time:
    its own sign-in screen may stand until it is relaunched."""
    name = getattr(launched, 'pool', None)
    if not isinstance(name, str) or name != getattr(seat.pool, 'name', None):
        return
    try:
        pools = _load(seat)
    except Unreadable:
        return  # never overwritten: kept() then holds the seat where it is
    entry = pools.get(name)
    if entry is not None and entry['launch'] == launched.at:
        return  # observed on this launch already, standing or proved signed in since
    pools[name] = dict(identity=identity(seat.pool), launch=launched.at,
                       observed=datetime.now().astimezone().isoformat(), cause=why)
    _save(seat, pools)


def kept(seat) -> str | None:
    """None where the memory holds this launch's sign-out, so a move off it can never be undone by the next pass;
    otherwise why not, and the signed-out move holds the seat where it is (an unwritten or unreadable memory would
    let two signed-out subscriptions trade the seat on every pass)."""
    launched = seat.launched()
    try:
        entry = _load(seat).get(getattr(launched, 'pool', None))
    except Unreadable as error:
        return str(error)
    if launched is None or entry is None or entry['launch'] != launched.at:
        return UNKEPT
    return None


def _succeeded_since(seat, launched, observed: str) -> bool:
    """A turn the adapter proves successful, ended on this launch after the sign-out was observed: launching alone
    proves nothing."""
    try:
        since = max(datetime.fromisoformat(observed), datetime.fromisoformat(launched.at))
        if since.tzinfo is None:
            return False
        record = seat.record()
        state = seat.harness.state(record) if record is not None else None
    except Exception:
        return False
    return any(turn.successful is True and turn.ended is not None and turn.ended > since
               for turn in getattr(state, 'completed_turns', None) or ())


def settle(seat) -> None:
    """Forget each remembered subscription proved signed in again, and each the seat no longer names."""
    try:
        pools = _load(seat)
    except Unreadable:
        return  # left as it is for a person to look at; the signed-out move holds meanwhile
    if not pools:
        return
    launched = seat.launched()
    current = getattr(launched, 'at', None)
    kept = {}
    for name, entry in pools.items():
        if name not in seat.spec.pools:
            continue
        if entry.get('cleared'):
            if entry['launch'] == current:
                kept[name] = entry  # proved signed in on this very launch: never remembered again on it
            continue
        if _changed(seat, name, entry):
            if entry['launch'] == current:
                kept[name] = dict(entry, cleared='its credential file changed')
            continue
        if (launched is not None and launched.pool == name
                and _succeeded_since(seat, launched, entry['observed'])):
            continue
        kept[name] = entry
    if kept != pools:
        _save(seat, kept)


def remembered(seat, *, strict=False) -> tuple[str, ...]:
    """The subscriptions the seat names that it was observed signed out on and that are not proved signed in again,
    in its declared order. A seat in a session a human owns remembers none."""
    if getattr(getattr(seat, 'session', None), 'human', False):
        return ()
    try:
        pools = _load(seat)
    except Unreadable:
        if strict:
            raise
        return ()  # the signed-out move holds on it (kept); the status line names it
    if not pools:
        return ()
    return tuple(name for name in seat.spec.pools
                 if (entry := pools.get(name)) is not None and not entry.get('cleared')
                 and not _changed(seat, name, entry))


def every_other_remembered(seat) -> bool:
    """Whether every other subscription the seat names is remembered as signed out."""
    from . import quota
    others = [name for name in quota.subscriptions(seat) if name != seat.pool.name]
    held = set(remembered(seat))
    return bool(others) and all(name in held for name in others)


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
    """The status line's words for a signed-out seat the service holds where it is, naming every subscription it is
    remembered signed out on; or, for a seat working elsewhere, the subscriptions it passes over; or None."""
    try:
        names = remembered(seat)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        names = ()
    unreadable = None
    if not getattr(getattr(seat, 'session', None), 'human', False):
        try:
            _load(seat)
        except Unreadable as error:
            unreadable = str(error)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
    try:
        data = move_hold._fresh(seat, path(seat))
        if data['source'] != seat.pool.name or not isinstance(data['cause'], str) or not isinstance(data['detail'], str):
            data = None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        data = None
    if data is not None:
        others = tuple(name for name in names if name != seat.pool.name)
        if not others:
            return f"{seat.name}: signed out ({data['cause']}); {data['detail']}; needs the human to sign in"
        named = ', '.join((seat.pool.name, *others))
        if data['detail'].startswith(EVERY):  # naming each one says it, within the line's width
            return f"{seat.name}: signed out ({data['cause']}); needs the human to sign in to {named}"
        return f"{seat.name}: signed out ({data['cause']}); {data['detail']}; needs the human to sign in to {named}"
    if unreadable:
        return f"{seat.name}: {unreadable}; needs the human"
    if names:
        # A subscription passed over until he signs in is named, wherever the seat works (law: nothing-waits-silently).
        return f"{seat.name}: {', '.join(names)} signed out, passed over; needs the human to sign in"
    return None


def departure(seat):
    """Retain the exact observation through settlement, without reading any file contents."""
    launch = seat.launched()
    entry = _load(seat).get(launch.pool)
    if (entry and entry['launch'] == launch.at and not entry.get('cleared')
            and not _changed(seat, launch.pool, entry)):
        return dict(source=launch.pool, launch=launch.at, identity=entry.get('identity'))


def valid_observation(value):
    if not isinstance(value, dict) or set(value) != {'source', 'launch', 'identity'}:
        return False
    file = value['identity']
    return (all(isinstance(value[k], str) and value[k] for k in ('source', 'launch'))
            and (file in (None, 'none', 'missing') or
                 isinstance(file, list) and len(file) == 5 and all(type(n) is int for n in file)))


def restored(seat, observation):
    """A missing alert, missing file, or a change to an unrelated subscription proves nothing."""
    source = observation['source']
    if source not in seat.spec.pools or source in remembered(seat, strict=True):
        return False
    now = identity(_pool(seat, source))
    return isinstance(now, list) and observation['identity'] is not UNKNOWN and now != observation['identity']
