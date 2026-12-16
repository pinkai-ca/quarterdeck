"""A systems seat's stop of a live seat over its current handoff (qd down SEAT --override REASON), on record.

A crew seat's down of a live seat that holds a handoff from its current launch is refused (Seat.down), so that the
handoff is used only by qd fresh, with the fresh start's own checks. A seat that must stop whatever its handoff (a
stall, a loop, a refused conversation, a runaway) is stopped by a systems seat with this override. The act is
written here before anything of the seat changes, and the handoffs it found are void from that moment: none of
them counts for a fresh start again (counts), on any path, even when the act was cut short. The seat's next start is
ordinary recovery, recorded once a new launch has started (recovered), and its next fresh start needs a new handoff.
The status names every act until that recovery, and the captain is told once.

One file per seat, written only under that seat's lifecycle claim: runtime/post/override-stop/<seat>.json.
"""

from __future__ import annotations

from datetime import datetime
import json
import secrets

from . import durable
from .ship import ShipError

VERSION = 1
REASON_LIMIT = 200  # one status line's worth
KEPT = 32  # acts kept for audit, newest last; the void list is never shortened
STATES = ('asked', 'stopped', 'still ending', 'unknown', 'failed', 'superseded')
UNREADABLE = 'override stop record unreadable; no handoff of it counts for a fresh start'


def folder(runtime):
    return runtime / 'post' / 'override-stop'


def path(runtime, seat):
    return folder(runtime) / f'{seat}.json'


def reason(text) -> str:
    """The override's reason as given, or ShipError: nonblank, one line, printable, at most REASON_LIMIT."""
    if not isinstance(text, str) or not text.strip():
        raise ShipError('--override needs a reason, in one line; nothing was ended')
    text = text.strip()
    if len(text.splitlines()) != 1 or not text.isprintable():
        raise ShipError('--override takes its reason in one printable line; nothing was ended')
    if len(text) > REASON_LIMIT:
        raise ShipError(f'--override takes a reason of at most {REASON_LIMIT} characters; nothing was ended')
    return text


def _moment(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise ValueError('a time without its zone')
    return value


def load(runtime, seat) -> dict | None:
    """The seat's record, or None; anything out of form is unreadable (ShipError)."""
    try:
        data = json.loads(path(runtime, seat).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ShipError(UNREADABLE) from error
    try:
        if (not isinstance(data, dict) or data.get('version') != VERSION or data.get('seat') != seat
                or not isinstance(data.get('voided'), list) or not isinstance(data.get('acts'), list)
                or any(not isinstance(item, str) for item in data['voided'])):
            raise ValueError('form')
        for act in data['acts']:
            if (not isinstance(act, dict) or act.get('state') not in STATES
                    or any(not isinstance(act.get(key), str) for key in ('id', 'caller', 'reason', 'at', 'until'))
                    or not isinstance(act.get('launch'), dict) or not isinstance(act['launch'].get('at'), str)
                    or not isinstance(act.get('handoffs'), list) or not isinstance(act.get('attempts'), list)):
                raise ValueError('act')
            if not _moment(act['launch']['at']) <= _moment(act['at']) <= _moment(act['until']):
                raise ValueError('act times')
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise ShipError(UNREADABLE) from error
    return data


def _save(runtime, seat, data) -> None:
    target = path(runtime, seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, json.dumps(data, sort_keys=True) + '\n')


def counts(runtime, seat, handoff) -> bool:
    """Whether this handoff may still count for a fresh start: not one an override voided, by its id or as posted
    by a launch an override stopped (between that launch's start and the act's last attempt). An unreadable record
    voids every handoff of the seat: uncertainty never lets one count."""
    try:
        data = load(runtime, seat)
    except ShipError:
        return False
    if data is None:
        return True
    if handoff.id in data['voided']:
        return False
    at = handoff.at
    return not any(_moment(act['launch']['at']) <= at <= _moment(act['until']) for act in data['acts'])


def stopped(runtime, seat, launch) -> bool:
    """Whether an override stopped this launch (pane, pid, at, start); ShipError when the record cannot be read."""
    data = load(runtime, seat)
    if not data or not launch:
        return False
    identity = {key: launch.get(key) for key in ('pane', 'pid', 'at', 'start')}
    return any(act['launch'] == identity for act in data['acts'])


def _now():
    from . import post
    return post.now()


def begin(runtime, seat, *, caller, why, launch, handoffs) -> dict:
    """Record the act, and void what it found, before anything of the seat changes. A second override of the same
    launch, after one cut short, continues that act: its attempt is added, its first words and notice kept."""
    data = load(runtime, seat) or dict(version=VERSION, seat=seat, voided=[], acts=[])
    now = _now().isoformat()
    identity = {key: launch.get(key) for key in ('pane', 'pid', 'at', 'start')}
    act = data['acts'][-1] if data['acts'] else None
    if act is not None and act.get('recovery') is None and act['launch'] == identity and act['state'] != 'superseded':
        act['attempts'].append(dict(at=now, caller=caller, reason=why))
        act['handoffs'] = sorted({*act['handoffs'], *handoffs})
        act.update(until=now, state='asked')
    else:
        if act is not None and act.get('recovery') is None:
            act['state'] = 'superseded'  # its launch is gone, by no recorded start: kept for audit
        act = dict(id=secrets.token_hex(8), caller=caller, reason=why, at=now, until=now, launch=identity,
                   handoffs=sorted(handoffs), attempts=[], state='asked', notified=None, recovery=None)
        data['acts'] = (data['acts'] + [act])[-KEPT:]
    data['voided'] = sorted({*data['voided'], *handoffs})
    _save(runtime, seat, data)
    return act


def _update(runtime, seat, act_id, **fields) -> dict | None:
    data = load(runtime, seat)
    act = next((act for act in (data or {}).get('acts', ()) if act['id'] == act_id), None)
    if act is None:
        return None
    act.update(fields)
    _save(runtime, seat, data)
    return act


def extend(runtime, seat, act_id, handoffs) -> None:
    """A handoff found at the act's last check, before the window closes: void it too."""
    data = load(runtime, seat)
    act = next(act for act in data['acts'] if act['id'] == act_id)
    act['handoffs'] = sorted({*act['handoffs'], *handoffs})
    act['until'] = _now().isoformat()
    data['voided'] = sorted({*data['voided'], *handoffs})
    _save(runtime, seat, data)


def ended(runtime, seat, act_id, state, detail=None) -> None:
    _update(runtime, seat, act_id, state=state, detail=detail, ended_at=_now().isoformat())


def notice(seat, act) -> str:
    """Sent before the stop: it says what was asked, never that the seat stopped, and points to the status."""
    handoffs = ', '.join(act['handoffs']) or 'none could be named'
    again = (f' This is attempt {len(act["attempts"]) + 1} of the same stop; no notice of an earlier attempt is '
             'known to have reached you.' if act['attempts'] else '')
    return (f'A stop of {seat} over its handoff was requested by {act["caller"]} with --override. Reason: '
            f'{act["reason"]}. Handoffs voided: {handoffs}; none of them counts for a fresh start again. Whether and '
            f'when {seat} ended is not known yet: qd status shows the outcome until its next start, which is ordinary '
            f'recovery; its next fresh start needs a new handoff.{again}')


def tell_captain(ship, seat, act) -> None:
    """Tell the ship's one captain, once per act; a retry tells it only if no notice went before."""
    if act.get('notified'):
        return
    from . import post
    captains = [name for name, spec in ship.seats.items() if spec.role == 'captain']
    if len(captains) != 1:
        _update(ship.runtime, seat, act['id'], notified=False, notice_error='no single captain seat')
        return
    try:
        message = post.Store(ship.runtime).new('report', post.SHIP, captains[0], notice(seat, act))
    except Exception as error:  # the stop goes on; the status says the captain was not told
        _update(ship.runtime, seat, act['id'], notified=False, notice_error=str(error).splitlines()[0][:200])
        return
    _update(ship.runtime, seat, act['id'], notified=message.id, notice_error=None)


def recovered(runtime, seat, launched, how) -> None:
    """A new launch of the seat has started: the latest act's recovery is recorded, once, as ordinary."""
    try:
        data = load(runtime, seat)
    except ShipError:
        return  # the status names the unreadable record
    if not data or not data['acts']:
        return
    act = data['acts'][-1]
    identity = {key: getattr(launched, key, None) for key in ('pane', 'pid', 'at', 'start')}
    if act.get('recovery') is not None or act['state'] == 'superseded' or act['launch'] == identity:
        return
    act['recovery'] = dict(at=_now().isoformat(), how=how, kind='ordinary', launch=identity)
    try:
        _save(runtime, seat, data)
    except OSError:
        pass  # the start stands; the status keeps naming the act until a later start records it


def line(seat, act) -> str:
    who = f'{act["caller"]} ({act["reason"]})'
    retried = f'; asked {len(act["attempts"]) + 1} times' if act['attempts'] else ''
    state = act['state']
    if state == 'asked':
        text = f'{seat}: stop over its handoff asked by {who}{retried}; outcome unknown, qd watch {seat} shows it'
    elif state == 'still ending':
        text = f'{seat}: stopped by {who} over its handoff{retried}; its program is still ending'
    elif state == 'unknown':
        text = f'{seat}: stop over its handoff by {who}{retried}; whether it ended cannot be read'
    elif state == 'failed':
        text = f'{seat}: stop over its handoff by {who} failed{retried}: {act.get("detail") or "no detail"}'
    else:
        text = f'{seat}: stopped by {who} over its handoff{retried}'
    text += '; its next start is ordinary recovery and its next fresh start needs a new handoff'
    if not act.get('notified'):
        text += '; the captain was not told'
    return text


def status(runtime, names) -> list[str]:
    """One line for each seat whose latest override act has no recorded recovery yet, or whose record is
    unreadable."""
    lines = []
    for name in sorted(names):
        try:
            data = load(runtime, name)
        except ShipError:
            lines.append(f'{name}: {UNREADABLE}')
            continue
        if data and data['acts'] and data['acts'][-1].get('recovery') is None \
                and data['acts'][-1]['state'] != 'superseded':
            lines.append(line(name, data['acts'][-1]))
    return lines
