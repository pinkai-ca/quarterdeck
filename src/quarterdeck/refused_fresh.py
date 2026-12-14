"""A fresh start of a person's seat that was refused, kept until that launch can hear again.

Written at the refusal itself, with the launch and the time of that moment and one fixed reason class, never from a
later observation; nothing of the refusal's words, an input, a message or a handoff is kept. The status line shows it
while that same launch cannot hear (the status line's own 'cannot hear': its watch off, its wake held, mail waiting).
A watch seen armed, or a new launch, clears it. An unknown or unreadable reading proves no recovery: the record stays,
and an unreadable record is shown as such. Recording is best effort and never changes a decision.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json

from . import durable, post

FILE = 'fresh-refused.json'  # in the seat's trusted folder; named here alone, so no reader's stamp moves for it
VERSION = 1
PATHS = ('queued', 'counted', 'manual', 'direct', 'systems')
CLASSES = {
    'tools-unknown': 'tool state unknown', 'tools-pending': 'tools running', 'turn-open': 'a turn is open',
    'turn-unknown': 'turn state unknown', 'queue-unknown': 'queue unknown', 'queue-pending': 'input queued',
    'queue-unrecorded': 'input queued', 'input-unknown': 'an input of unknown time', 'completion':
    'last input not completed', 'post-busy': 'post busy', 'recovery': 'a recovery holds it', 'record': 'no record',
    'error-unmeasured': 'an unmeasured error', 'continuity': 'conversation not resumable', 'undecided': 'refused',
}
PHRASES = (  # the service's own fixed refusal words, by what they say, never quoted
    ("superseded by the person's later input", 'superseded by later input'),
    ('asking turn', 'asking turn not proved'),
    ('handoff', 'handoff not proved'),
    ('not proved at an immediate break', 'not at a break'),
    ('expired', 'request expired'),
    ('launch changed', 'launch changed'),
    ('another change of it is under way', 'another change under way'),
    ('input waits', 'input waiting'),
)


def path(seat):
    return seat.trusted / FILE


def human(seat) -> bool:
    return bool(getattr(getattr(seat, 'session', None), 'human', False))


def classify(dimension: str | None, words: str | None = None) -> str:
    """One fixed class: the measured hold where the service named one, else what its fixed words say."""
    if dimension in CLASSES and dimension != 'undecided':
        return CLASSES[dimension]
    text = words if isinstance(words, str) else ''
    return next((label for phrase, label in PHRASES if phrase in text), 'refused')


def record(seat, route: str, reason: str, *, now: datetime | None = None, filed_against=None) -> None:
    """At the refusal: this launch, this moment and the class. Best effort; never raises.

    ``filed_against`` is the launch a queued request was filed against (its pane, pid and launch time). Where it is
    given and is not the launch running now, the refusal is of an earlier launch: nothing is kept, so a stale
    request never stands as a later launch's refusal, nor replaces that launch's own."""
    try:
        if not human(seat) or route not in PATHS:
            return
        from . import compaction
        launched = seat.launched()
        if launched is None:
            return
        if filed_against is not None and (
                not isinstance(filed_against, dict)
                or (filed_against.get('pane'), filed_against.get('pid'), filed_against.get('at'))
                != (launched.pane, launched.pid, launched.at)):
            return
        at = (post.now() if now is None else now).astimezone(timezone.utc)
        data = dict(format=VERSION, launch=compaction.key_for(launched), at=at.isoformat(), route=route,
                    reason=reason if reason in CLASSES.values() or reason in dict(PHRASES).values() or reason == 'refused'
                    else 'refused')
        durable.replace_file(path(seat), json.dumps(data, sort_keys=True) + '\n')
    except Exception:
        pass  # the refusal stands on its own answer; only its later display is lost


def read(seat):
    """The record for the current launch, None, or 'unreadable'. A record of an earlier launch is None."""
    from . import compaction
    try:
        data = json.loads(path(seat).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError):
        return 'unreadable'
    try:
        if not isinstance(data, dict) or data.get('format') != VERSION:
            return 'unreadable'
        at = datetime.fromisoformat(data['at'])
        if at.tzinfo is None or not isinstance(data.get('reason'), str) or data.get('route') not in PATHS:
            return 'unreadable'
        launched = seat.launched()
    except Exception:
        return 'unreadable'
    if launched is None or data.get('launch') != compaction.key_for(launched):
        return None
    return dict(data, at=at)


def words(seat) -> str | None:
    """The status line's item for this seat, or None."""
    found = read(seat)
    if found is None:
        return None
    if found == 'unreadable':
        return f'{seat.name}: fresh start refusal record unreadable'
    try:
        when = found['at'].astimezone(timezone.utc).strftime('%H:%M UTC')
    except (OverflowError, OSError, ValueError):
        return f'{seat.name}: fresh start refusal record unreadable'
    return f"{seat.name}: fresh start refused at {when} ({found['reason']})"


def observe(seat) -> None:
    """On the service's pass: a watch seen armed, or a launch other than the refused one, clears the record.
    An unknown watch or an unreadable record clears nothing."""
    from . import compaction
    try:
        data = json.loads(path(seat).read_text())
    except FileNotFoundError:
        return
    except (OSError, ValueError, UnicodeError):
        return
    if not isinstance(data, dict) or data.get('format') != VERSION or not isinstance(data.get('launch'), dict):
        return  # unreadable: kept, and shown as unreadable
    launched = seat.launched()
    if launched is None:
        return
    if data['launch'] != compaction.key_for(launched):
        path(seat).unlink(missing_ok=True)  # a new launch: the refusal was of another
        return
    if post.watch_reading(seat.ship.runtime, seat.name).armed is True:
        path(seat).unlink(missing_ok=True)
