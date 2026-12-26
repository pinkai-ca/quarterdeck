"""A crew seat's door closed for a reason that clears by time while messages wait for it, told to the systems seats once
it has stood BOUND seconds.

Notification only: nothing here types, wakes, restarts or decides a delivery (law: nothing-waits-silently). The door,
its reading and the delivery are unchanged, and so is every other alarm: a reason that needs a human keeps its own
alarm at once (Service.needs_human), and a person's seat keeps its hour alarm (overdue_mail) and is not read here.

The clock runs while the door reads closed for any reason that clears by time ('current activity unknown', 'blank
screen', a start that does not end...) and a message waits for the seat. A change from one such reason to another does
not restart it: a seat that flips between two of them is as stuck as one that stays on either. It starts over only on
an observed clear, each on its own: a complete reading that nothing waits, whatever the screen shows or whether it was
read at all, so a later delivery's wait counts from zero; or the door read open. Every other reading is unknown: no
door read on this pass (a hold that comes first), a capture busy for one pass, a turn the door reads as working, a
closed door for any other kind of reason, or an empty waiting list from an incomplete inventory with the door not read
open. Unknown neither files nor clears, and its time counts, since the door has not been seen open.

The clock is the alarm journal's own (alarms.notify with its delay): its first observation is kept in the seat's
trusted folder, so a restart keeps it, and a restart past the bound reports at once. Between the first observation and
the bound a pass only asks to be woken at the bound: it takes no seat's post admission and writes nothing, so a fresh
start that holds the seat's post costs the pass no wait. Once due, one report is filed to
each recipient the door's own alarm takes (Service.alarm_recipients), under one key: a later change of reason, count
or age files nothing new. A report filed later in the same standing, such as the desk's escalation, carries the words
of the reading then, the reason standing at that moment included. Its words name the seat, the reason standing, how
many messages wait and the oldest's age in whole minutes; never a message's words, subject or id.
"""

from __future__ import annotations

from datetime import datetime
import time

from . import alarms, post, service_wait

CHANNEL = 'door-wait'
BOUND = 900  # seconds: longer than any start-up or redraw should take; the stall that asked for it stood 3.5 hours
PREFIX = 'door closed: '  # this alarm's reports begin so
KEY = ['door-wait']  # one key while the closed door stands: its reason, count and oldest are not in it


def classify(reading, waiting, complete: bool, *, busy: bool = False):
    """KEY while a reason that clears by time stands with a message waiting; None on an observed clear;
    alarms.UNKNOWN otherwise. READING is the door's (None when the door was not read on this pass)."""
    if not waiting and complete:
        return None  # proved: nothing waits, whatever the screen; a later delivery's wait starts from zero
    if reading is None or busy:
        return alarms.UNKNOWN
    if reading.open:
        return None  # the door read open: an observed clear
    if not waiting:
        return alarms.UNKNOWN  # an incomplete reading proves nothing about what waits
    if reading.clears == 'time' and reading.working is not True:
        return KEY
    return alarms.UNKNOWN


def oldest_minutes(waiting, now: datetime) -> int | None:
    """The oldest waiting message's age in whole minutes, or None where a posted time is not one with its zone."""
    times = [message.at for message in waiting]
    if not times or any(not isinstance(at, datetime) or at.utcoffset() is None for at in times):
        return None
    return max(0, int((now - min(times)).total_seconds() // 60))


def words(name: str, reason: str, waiting, now: datetime) -> str:
    count = len(waiting)
    age = oldest_minutes(waiting, now)
    oldest = (f'the oldest {age} {"minute" if age == 1 else "minutes"} old' if age is not None
              else 'the oldest of unknown age')
    return (f'{PREFIX}{name} over {BOUND // 60} minutes, for reasons that clear by time; now {reason}; '
            f'{count} {"message" if count == 1 else "messages"} waiting, {oldest}')


def step(service, seat, reading, waiting, *, complete: bool, busy: bool = False) -> None:
    """Observe on the seat's delivery pass, with the door reading and the waiting list that pass already holds.
    A journal that cannot be read raises alarms.JournalError; a busy post raises ship_locks.Busy."""
    if seat.session.human:
        return  # a person's seat keeps its own alarms (overdue_mail, the door's own)
    key = classify(reading, waiting, complete, busy=busy)
    prior = alarms.load(seat.ship.runtime, seat.name, CHANNEL)
    if key is KEY and prior['key'] == KEY and not prior['reports'] and prior['first_at'] is not None:
        elapsed = (alarms.now() - datetime.fromisoformat(prior['first_at'])).total_seconds()
        if elapsed < BOUND:  # standing, not yet due: only the wake at the bound, with no post admission or write
            service_wait.defer(service, at=time.monotonic() + BOUND - elapsed)
            return
    moment = post.now()
    reason = getattr(reading, 'reason', '')
    body = (lambda: words(seat.name, reason, waiting, moment)) if key is KEY else None
    initial = service.alarm_recipients(seat, PREFIX) if key is KEY else []
    alarms.notify(service, seat.name, False, key, body, channel=CHANNEL, ship=seat.ship, initial=initial,
                  delay=BOUND)
