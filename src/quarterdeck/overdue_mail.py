"""A message that has waited an hour for a person's seat, told once to the systems seats and the desk.

Notification only: nothing here types, wakes, restarts or decides a delivery (law: nothing-waits-silently).

The hour runs from the posted time of the oldest message still waiting for the seat (Message.at), never from a
file's time, the service's start or its first sight, so a restart after the hour reports at once. This alarm's own
notices are left out of that age and of the catch-up, before and after a restart or a clearing, so a desk told
about itself never keeps its own alarm standing. Once due, the alarm stands under one fixed key until a reading
proves that nothing waits: a change in the state, the count or the oldest message reports nothing again. A reading
that cannot be made is unknown: it files nothing new and clears nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time

from . import alarms, post, service_wait

CHANNEL = 'overdue-mail'
DUE = timedelta(hours=1)
PREFIX = 'overdue mail: '  # this alarm's notices begin so; a seat posts in its own name, never the ship's
KEY = ['overdue']  # one key while an overdue backlog stands: its state, count and oldest are not in it
ARMED = 'watch armed; delivery overdue'
HELD = 'watch off; wake held'
UNARMED = 'watch off; no wake hold'
WATCH_UNKNOWN = 'watch state unknown'


class Unknown(Exception):
    """The waiting messages, or one's posted time, cannot be read."""


def notice(runtime, message) -> bool:
    """One of this alarm's own reports: from the ship, standalone, in its fixed words."""
    return (message.kind == 'report' and message.re is None and isinstance(message.body, str)
            and message.body.startswith(PREFIX) and alarms.report_from_ship(runtime, message))


def backlog(runtime, messages) -> list:
    """The messages that count for the hour: what waits, less this alarm's own notices."""
    return [message for message in messages if not notice(runtime, message)]


SETTLED = frozenset({'delivered', 'watch', 'launch'})  # the attempt results that mean the seat has the message


def outstanding(runtime, store, attempts, name: str):
    """What the seat has not had, read from the post itself rather than from a delivery selection, and whether the
    reading is complete enough to prove that nothing is outstanding.

    A delivery selection (Attempts.undelivered) leaves out what a compaction transition, a delivery hold or an
    unsettled attempt is holding: those still wait for the person. A message counts until the seat has read it
    whole, an attempt has delivered it, its watch has printed it or a launch has carried it, or it is a closed
    obligation, a settled notice, the seat's own post, an acknowledgment or one of this alarm's own notices."""
    read = store.read_ids(name)
    results = attempts.latest(name)
    settled = store.settled_notices(name)
    waiting = [message for message in store.for_seat(name)
               if message.kind != 'ack' and message.sender != name and message.id not in read
               and results.get(message.id) not in SETTLED and message.id not in settled
               and not (message.obligation and not store.is_open(message)) and not notice(runtime, message)]
    complete = store.inventory_complete() and attempts.inventory_complete()
    return waiting, complete


def oldest(messages) -> datetime | None:
    """The oldest posted time, or None when nothing waits. Unknown when any time is not one with its zone."""
    times = [message.at for message in messages]
    if any(not isinstance(at, datetime) or at.utcoffset() is None for at in times):
        raise Unknown('a waiting message has no posted time with its zone')
    return min(times, default=None)


def state(seat) -> str:
    """The watch and the wake, by the same readings the status line takes."""
    from . import human_wake
    watch = post.watch_reading(seat.ship.runtime, seat.name)
    if watch.armed is True:
        return ARMED
    if watch.armed is None:
        return WATCH_UNKNOWN
    from . import inbox_watch
    if inbox_watch.conflict(seat):
        return HELD  # a watch that cannot be told apart holds the wake; it is never unarmed
    return HELD if human_wake.held(seat, human_wake.status(seat)) else UNARMED


def _utc(at: datetime) -> str:
    """A posted time in UTC; Unknown where it cannot be represented."""
    try:
        return at.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    except (OverflowError, OSError, ValueError, TypeError, AttributeError):
        raise Unknown('a posted time cannot be represented') from None


def head(name: str, since: datetime, now: datetime) -> str:
    """True of the message now oldest: an hour old, or younger and waiting after an older one was delivered."""
    if now - since >= DUE:
        return f'{name} has a message waiting over an hour, since {_utc(since)}'
    return f'{name} had a message waiting over an hour; messages still wait, the oldest since {_utc(since)}'


def quiet(service, seat) -> str:
    """The desk's measured quiet time, from its kept fact alone, or unknown. Never inferred."""
    from . import person_quiet
    words = []
    for spec in seat.ship.seats.values():
        if spec.role != 'desk':
            continue
        desk = seat if spec.name == seat.name else service.seat(spec.name)
        try:  # a fact that is missing, malformed or cannot be shown is unknown: it never holds the notice back
            data = person_quiet.fact(desk)
            at = datetime.fromisoformat(data['at']) if data.get('at') is not None else None
            label = f'{spec.name} quiet since {_utc(at)}' if at is not None and at.tzinfo is not None else None
        except Exception:
            label = None
        words.append(label or f'{spec.name} quiet unknown')
    return '; '.join(words) or 'no desk declared'


def words(service, seat, since: datetime, now: datetime) -> str:
    return f'{PREFIX}{head(seat.name, since, now)}; {state(seat)}; {quiet(service, seat)}'


def recipients(service, seat) -> list[str]:
    """The systems seats (or the tender's), and every desk, the subject desk included."""
    ship = seat.ship
    systems = alarms.systems(service, seat.name, ship=ship, dormant=True)
    desks = [spec.name for spec in ship.seats.values() if spec.role == 'desk']
    return list(dict.fromkeys((*systems, *desks)))


def reading(service, seat, *, now: datetime | None = None, standing: bool):
    """The key and, when due, the time it counts from. None: not due, or caught up. alarms.UNKNOWN: unreadable."""
    runtime = seat.ship.runtime
    try:
        with post.reading_pass(store=service.store, attempts=service.attempts):
            waiting, complete = outstanding(runtime, service.store, service.attempts, seat.name)
        since = oldest(waiting)
        if since is not None:
            _utc(since)  # a time that cannot be shown is unknown, never a false recovery
    except Exception:
        return alarms.UNKNOWN, None, None
    if since is None:
        if not complete:
            return alarms.UNKNOWN, None, None  # an incomplete reading can hide work: it proves no catch-up
        return None, None, None  # proved caught up: the one reading that clears a standing alarm
    now = post.now() if now is None else now
    due = since + DUE
    if not standing and now < due:
        return None, since, due
    return KEY, since, due


def step(service, seat, *, now: datetime | None = None) -> None:
    """Observe on the existing pass of a person's seat. A journal that cannot be read raises alarms.JournalError."""
    runtime = seat.ship.runtime
    prior = alarms.load(runtime, seat.name, CHANNEL)
    standing = prior['key'] is not None
    key, since, due = reading(service, seat, now=now, standing=standing)
    if key is None and due is not None:
        remaining = (due - (post.now() if now is None else now)).total_seconds()
        service_wait.defer(service, at=time.monotonic() + max(0.0, remaining))  # due at the hour, not on a clock tick
    if key is None and not standing:
        return
    moment = post.now() if now is None else now
    body = (lambda: words(service, seat, since, moment)) if key is KEY else None
    # No saved words are accepted as they stand: a notice not yet filed is filed in this pass's own words.
    alarms.notify(service, seat.name, seat.session.human, key, body, channel=CHANNEL, ship=seat.ship,
                  initial=recipients(service, seat) if key is KEY else [])


def status(seat, store, attempts, *, now: datetime | None = None) -> str | None:
    """The status line's words for one person's seat: a standing alarm, its unreadable journal or an unknown time.

    Read-only, from the journal and the waiting messages the reading already holds. Only a notice in the store is
    'told'; one saved but not yet filed is named as prepared."""
    runtime = seat.ship.runtime
    try:
        prior = alarms.load(runtime, seat.name, CHANNEL)
    except alarms.JournalError:
        return f'{seat.name}: overdue mail alarm journal unreadable; reports held'
    try:
        waiting, complete = outstanding(runtime, store, attempts, seat.name)
        since = oldest(waiting)
        if prior['key'] is None:
            return None
        if since is None and not complete:
            return f'{seat.name}: overdue mail reading unknown; its post inventory is incomplete'
        now = post.now() if now is None else now
        lead = f'{seat.name}: a message waited over an hour' if since is None else head(seat.name, since, now)
    except Unknown:
        return f'{seat.name}: overdue mail reading unknown; a waiting message has no readable time'
    except Exception:
        return f'{seat.name}: overdue mail reading unknown; its post cannot be read'
    from . import compaction, post_dir
    store = post.Store(runtime)
    told, prepared = [], []
    for intent in prior['reports']:
        message = compaction.decode(intent)
        filed = message.id in prior.get('published', ()) or post_dir.exists(store.dir / f'{message.id}.json')
        (told if filed else prepared).append(message.to)
    parts = [lead]
    if told:
        parts.append(f"told {', '.join(sorted(set(told)))}")
    if prepared:
        parts.append(f"notice prepared, not yet filed, for {', '.join(sorted(set(prepared)))}")
    if not told and not prepared:
        parts.append('no one told yet')
    return '; '.join(parts)
