"""A systems seat's stop of a live seat over its current handoff (qd down SEAT --override REASON), on record.

A crew seat's down of a live seat that holds a handoff from its current launch is refused (Seat.down), so that the
handoff is used only by qd fresh, with the fresh start's own checks. A seat that must stop whatever its handoff (a
stall, a loop, a refused conversation, a runaway) is stopped by a systems seat with this override. The act is
written here before anything of the seat changes, and names the handoffs it found and the one reply that still
counts (preserved). Nothing is voided until the stop is certain: once the seat has stopped (settle) or its window is
closed and its program ending (void_unkept), every other handoff it found is void, by its id and by the stopped
launch's span (counts). A stop deferred, cut short, failed or of unknown outcome leaves every reply as it found it:
none voided, its delivery hold as it was, and a reservation this stop released given back (Seat.down); its retry
continues the same act. The kept reply's delivery hold stays. The seat's next start is ordinary recovery,
recorded once a new launch has started (recovered). The status names every act until that recovery, and the captain
is told once, before the stop, only who asked to stop which seat and why (notice). The decision is reported once the
stop is certain: the same save that persists it records the report owed (outcome), and one report from ship to ship,
linked to that notice where there is one, then states exactly the saved decision (deliver_outcomes: prepared with its
id first, published in those bytes, marked after). The stop, its retry, and the service's pass deliver it; a post
failure changes no stop. An act asked, failed or of unknown outcome owes none: its retry is the same act. An act
written before this owes none either. An old record with no preserved list loads as keeping none.

One file per seat, written only under that seat's lifecycle claim: runtime/post/override-stop/<seat>.json.
"""

from __future__ import annotations

from datetime import datetime
import json
import re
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
            for key in ('preserved', 'indexed'):  # absent on a record written before a kept reply was named
                if key in act and (not isinstance(act[key], list)
                                   or any(not isinstance(item, str) for item in act[key])):
                    raise ValueError(key)
            if act.get('unkept') is not None and not isinstance(act['unkept'], str):
                raise ValueError('unkept')  # absent on a record written before the reason was named
            outcome = act.get('outcome')  # absent on a record written before the decision was reported
            if outcome is not None and (not isinstance(outcome, dict) or set(outcome) != {'message', 'published'}
                                        or not all(item is None or isinstance(item, str)
                                                   for item in outcome.values())):
                raise ValueError('outcome')
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise ShipError(UNREADABLE) from error
    return data


def _save(runtime, seat, data) -> None:
    target = path(runtime, seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, json.dumps(data, sort_keys=True) + '\n')


def _kept(act) -> list:
    return [item for item in act.get('preserved', ()) if isinstance(item, str)]


CERTAIN = ('stopped', 'still ending')  # a stop that ended its seat, or closed its window over a program still ending


def counts(runtime, seat, handoff) -> bool:
    """Whether this handoff may still count for a fresh start: not one an override voided, by its id or as posted
    by a launch an override certainly stopped (between that launch's start and the act's last attempt). A reply the
    act kept still counts, until a finished stop voids it. A stop still asked, cut short, failed, superseded or of
    unknown outcome voids nothing by its span: every reply stays as it was found. An unreadable record voids every
    handoff of the seat: uncertainty never lets one count."""
    try:
        data = load(runtime, seat)
    except ShipError:
        return False
    if data is None:
        return True
    if handoff.id in data['voided']:
        return False
    if any(handoff.id in _kept(act) for act in data['acts']):
        return True
    at = handoff.at
    return not any(act['state'] in CERTAIN and _moment(act['launch']['at']) <= at <= _moment(act['until'])
                   for act in data['acts'])


def stopped(runtime, seat, launch) -> bool:
    """Whether an override certainly stopped this launch (pane, pid, at, start): an act of it that stopped the seat or
    closed its window over a program still ending (CERTAIN). An act still asked, failed or of unknown outcome stopped
    nothing, so the launch's next opening chooses its reply by the ordinary rules, real voids still excluded (counts).
    ShipError when the record cannot be read."""
    data = load(runtime, seat)
    if not data or not launch:
        return False
    identity = {key: launch.get(key) for key in ('pane', 'pid', 'at', 'start')}
    return any(act['launch'] == identity and act['state'] in CERTAIN for act in data['acts'])


def _now():
    from . import post
    return post.now()


def begin(runtime, seat, *, caller, why, launch, handoffs, preserved=(), indexed=(), unkept=None) -> dict:
    """Record the act before anything of the seat changes: the handoffs it found and the one reply that still counts,
    named on the act. Nothing is voided here; the stop voids the rest only once it is certain (settle, void_unkept). A
    second override of the same launch, after one cut short, failed or of unknown outcome, continues that act: its
    attempt is added, its first words and notice kept, and the kept reply is the one this call names. UNKEPT, where
    nothing is kept, is the selection check that refused the reply, in fixed words (handoff_refresh.keep_words), so
    that the notice and the status say why."""
    data = load(runtime, seat) or dict(version=VERSION, seat=seat, voided=[], acts=[])
    now = _now().isoformat()
    identity = {key: launch.get(key) for key in ('pane', 'pid', 'at', 'start')}
    found = set(handoffs)
    kept = sorted(item for item in set(preserved) if item in found and item not in data['voided'])
    indexed = sorted(set(indexed)) if kept else []
    act = data['acts'][-1] if data['acts'] else None
    # Only an uncertain act is continued or superseded. A certain one (stopped, or still ending) keeps its state, its
    # decision and any report it owes through every later begin, recorded recovery or not: a new act follows it.
    uncertain = act is not None and act['state'] not in (*CERTAIN, 'superseded')
    if uncertain and act.get('recovery') is None and act['launch'] == identity:
        act['attempts'].append(dict(at=now, caller=caller, reason=why))
        act['handoffs'] = sorted({*act['handoffs'], *found})
        act.update(until=now, state='asked', preserved=kept, indexed=indexed, unkept=None if kept else unkept)
    else:
        if uncertain and act.get('recovery') is None:
            act['state'] = 'superseded'  # its launch is gone, by no recorded start: kept for audit
        act = dict(id=secrets.token_hex(8), caller=caller, reason=why, at=now, until=now, launch=identity,
                   handoffs=sorted(found), preserved=kept, indexed=indexed, attempts=[], state='asked',
                   notified=None, recovery=None, unkept=None if kept else unkept)
        data['acts'] = _pruned(data['acts'] + [act])
    _save(runtime, seat, data)  # nothing is voided before the stop is certain (settle, void_unkept)
    return act


def _owes(act) -> bool:
    """Whether the act owes its outcome report: certain, and its report not yet published."""
    outcome = act.get('outcome')
    return isinstance(outcome, dict) and outcome.get('published') is None and act.get('state') in CERTAIN


def _pruned(acts) -> list:
    """The newest KEPT acts, and any older act whose outcome report is still owed: an unpaid report is never pruned."""
    keep = acts[-KEPT:]
    return [act for act in acts[:-KEPT] if _owes(act)] + keep


def _certain(act, state) -> None:
    """The act is certain: its state, its end, and the outcome report owed, all in the save that persists the
    decision, so an interruption before the report is prepared cannot lose it. Never owed twice."""
    act['state'] = state
    act['ended_at'] = _now().isoformat()
    act['detail'] = None
    act.setdefault('outcome', dict(message=None, published=None))


def _update(runtime, seat, act_id, **fields) -> dict | None:
    data = load(runtime, seat)
    act = next((act for act in (data or {}).get('acts', ()) if act['id'] == act_id), None)
    if act is None:
        return None
    act.update(fields)
    _save(runtime, seat, data)
    return act


def extend(runtime, seat, act_id, handoffs) -> None:
    """A handoff found at the act's last check, before the window closes: named on the act, so that the stop voids it
    too once it is certain, unless the act kept it."""
    data = load(runtime, seat)
    act = next(act for act in data['acts'] if act['id'] == act_id)
    act['handoffs'] = sorted({*act['handoffs'], *set(handoffs)})
    act['until'] = _now().isoformat()
    _save(runtime, seat, data)


def note_found(runtime, seat, act_id, found, keep=None) -> None:
    """Handoffs seen at the last check, named on the act for the void the certain stop makes (settle, void_unkept).
    Nothing is voided here: a stop that fails after this check leaves every reply as it found it. ``keep``, the reply
    the last check still calls current, is settle's to keep."""
    data = load(runtime, seat)
    act = next(act for act in data['acts'] if act['id'] == act_id)
    act['handoffs'] = sorted({*act['handoffs'], *set(found)})
    act['until'] = _now().isoformat()
    _save(runtime, seat, data)


def kept_for(runtime, seat, ending) -> tuple[set, set]:
    """The preserved handoffs and indexed requests of the act that certainly stopped this launch (stopped). Empty when
    none did, an uncertain act included, or the record cannot be read."""
    data = load(runtime, seat)
    if not data or not ending:
        return set(), set()
    identity = {key: ending.get(key) for key in ('pane', 'pid', 'at', 'start')}
    act = next((act for act in reversed(data['acts']) if act['launch'] == identity and act['state'] in CERTAIN),
               None)
    if act is None:
        return set(), set()
    preserved = {item for item in _kept(act) if item not in data['voided']}
    indexed = {item for item in act.get('indexed', ()) if isinstance(item, str)}
    return preserved, indexed


def kept_named(runtime, seat, ending) -> set:
    """The reply the latest act of this launch named as kept, whatever its outcome, minus any void. Not a stop and
    not a filter: the carriage reads such a reply's publication proof again before it types it, so an uncertain act's
    kept reply meets the same proof a certain one does. Empty where no act names one or the record cannot be read."""
    try:
        data = load(runtime, seat)
    except ShipError:
        return set()
    if not data or not ending:
        return set()
    identity = {key: ending.get(key) for key in ('pane', 'pid', 'at', 'start')}
    act = next((act for act in reversed(data['acts']) if act['launch'] == identity), None)
    return set() if act is None else {item for item in _kept(act) if item not in data['voided']}


def settle(runtime, seat, act_id, found, preserved, unkept=None) -> str | None:
    """The stop ended the seat. Keep ``preserved`` when it is still one of the handoffs found; void every other
    handoff the act names. Where nothing is kept, UNKEPT (fixed words) replaces the act's reason, else that stands.
    Returns the id kept, or None."""
    data = load(runtime, seat)
    act = next(act for act in data['acts'] if act['id'] == act_id)
    found = set(found) | set(act['handoffs'])
    keep = preserved if isinstance(preserved, str) and preserved in found and preserved not in data['voided'] else None
    previous = set(_kept(act))
    act['handoffs'] = sorted(found)
    act['preserved'] = [keep] if keep else []
    act['unkept'] = None if keep else (unkept or act.get('unkept'))
    if not keep or keep not in previous:
        act['indexed'] = []
    data['voided'] = sorted({*data['voided'], *(found - set(act['preserved']))})
    _certain(act, 'stopped')
    _save(runtime, seat, data)
    return keep


def void_unkept(runtime, seat, act_id) -> set:
    """The stop is certain without having settled: its window closed and its program still ending. Every handoff the
    act names, except the reply it kept, is void now; the kept reply stays kept. Returns the handoffs voided."""
    data = load(runtime, seat)
    act = next(act for act in data['acts'] if act['id'] == act_id)
    voided = set(act['handoffs']) - set(_kept(act))
    data['voided'] = sorted({*data['voided'], *voided})
    _certain(act, 'still ending')
    _save(runtime, seat, data)
    return voided


def ended(runtime, seat, act_id, state, detail=None) -> None:
    """The act's end. A certain act keeps the end its decision was saved with (_certain); an uncertain end never
    replaces a certain one."""
    data = load(runtime, seat)
    act = next((act for act in (data or {}).get('acts', ()) if act['id'] == act_id), None)
    if act is None or (act['state'] in CERTAIN and 'outcome' in act):
        return
    _update(runtime, seat, act_id, state=state, detail=detail, ended_at=_now().isoformat())


def _unkept(act) -> str | None:
    """The act's reason for keeping nothing, in fixed words alone: read through handoff_refresh.keep_words again,
    so that a saved record, edited or written by anything else, never puts its own text in a notice or the status.
    None on an older record that names none."""
    words = act.get('unkept')
    if not isinstance(words, str) or not words:
        return None
    from .handoff_refresh import keep_words
    return keep_words(words)


def _why_unkept(act) -> str:
    """' Not kept: WORDS.' where the act names the selection check that refused its reply; '' on an older record."""
    words = _unkept(act)
    if words is None:
        return ''
    return f' Not kept: {words}' + ('' if words.endswith('.') else '.')


def where(seat, act) -> str:
    """Where the act's saved outcome is read, by any seat, after any recovery: its record, and the status meanwhile."""
    return (f'act {act["id"]}; its outcome is reported from ship once the stop is certain, and saved with the '
            f"report's id in runtime/post/override-stop/{seat}.json; qd status shows it while it stands")


def notice(seat, act) -> str:
    """Sent before the stop: who asked to stop which seat and why, and where its outcome will be read. No decision,
    no claim that a handoff is current or void, no refusal reason and no promise of a next start."""
    again = (f' This is attempt {len(act["attempts"]) + 1} of the same stop; no notice of an earlier attempt is '
             'known to have reached you.' if act['attempts'] else '')
    return (f'A stop of {seat} over its handoff was requested by {act["caller"]} with --override. Reason: '
            f'{act["reason"]}. Its outcome is not known yet: {where(seat, act)}.{again}')


def outcome(seat, act) -> str:
    """The outcome report's words, from the act's saved decision alone, for a certain act: stopped, or its window
    closed while its program still ends (no exit is claimed). The kept reply, or none with the fixed reason where one
    is saved, and the handoffs voided."""
    kept = _kept(act)
    voided = ', '.join(item for item in act['handoffs'] if item not in kept) or 'none'
    how = ('it stopped' if act['state'] == 'stopped' else
           'its window was closed while its program was still ending; whether the program has exited is not stated')
    decision = (f'Kept: {kept[0]}; it counts for the fresh start that follows while it stays the current reply.'
                if kept else f'Kept: none; its next fresh start needs a new handoff.{_why_unkept(act)}')
    return (f'The stop of {seat} requested by {act["caller"]} with --override (act {act["id"]}) is certain: {how}. '
            f'{decision} Voided: {voided}.')


def _outcome_message(seat, act):
    """The act's saved outcome report, exactly as its decision composes it: ship's report to ship, linked to the
    notice it names or to nothing, in the exact bytes a post of it writes. Anything else raises ShipError."""
    from . import post
    saved = act['outcome']['message']
    refused = ShipError(f'{seat}: override act {act["id"]}: its saved outcome report is out of form; not posted')
    try:
        data = json.loads(saved)
        if (not isinstance(data, dict) or set(data) != _MESSAGE_KEYS or not isinstance(data['id'], str)
                or not isinstance(data['at'], str)):
            raise refused
        message = post.Message.from_json(saved)
        if not isinstance(message.id, str) or getattr(message.at, 'tzinfo', None) is None:
            raise refused
    except (ValueError, TypeError, KeyError, AttributeError):
        raise refused from None
    link = act['notified'] if isinstance(act.get('notified'), str) else None
    if (message.to_json() != saved or _REPORT_ID.fullmatch(message.id) is None
            or (message.kind, message.sender, message.to) != ('report', post.SHIP, post.SHIP)
            or message.re not in (None, link) or message.body != outcome(seat, act)
            or (message.subject, message.due, message.speed) != (None, None, None)):
        raise refused
    return message


_MESSAGE_KEYS = frozenset({'id', 'kind', 'from', 'to', 'at', 'body', 're', 'subject', 'due', 'speed'})
_REPORT_ID = re.compile(r'rep-[0-9]{8}-[0-9]{4}-ship-[0-9a-f]{4,12}')


def _link(runtime, act):
    """The notice the outcome report is linked to: the act's notice where the store holds it. None where no notice
    was sent (no receipt) and None where the notice it names is genuinely absent from the store, so that neither
    prevents the one outcome; a notice that is there but cannot be read raises, and the report waits."""
    from . import post
    notified = act.get('notified')
    if not isinstance(notified, str) or not notified:
        return None
    store = post.Store(runtime)
    try:
        (store.dir / f'{notified}.json').stat()
    except FileNotFoundError:
        return None  # genuinely absent; any other error to reach it raises below and the report waits
    return store.get(notified).id


def owed(runtime, seat) -> list[str]:
    """The ids of the seat's acts that owe their outcome report. ShipError where the record cannot be read."""
    data = load(runtime, seat)
    return [act['id'] for act in (data or {}).get('acts', ()) if _owes(act)]


def deliver_outcomes(runtime, seat) -> list[str]:
    """Report each owed outcome once, under the caller's lifecycle claim of the seat: prepared with its id and saved
    first where it is not yet, then published in exactly those bytes (post.fixed_report), then marked, after reading
    the record again, only where the act still holds that same saved report. A report the store already holds under
    its id is that same post when its bytes are the saved ones, and is only marked; other bytes there raise and
    publish nothing. Returns the report ids published or found published now. Raises ShipError or OSError, leaving
    the act owed; a later look tries it again. No stop is changed here."""
    done, errors = [], []
    for act_id in owed(runtime, seat):
        try:
            if (published := _deliver_one(runtime, seat, act_id)) is not None:
                done.append(published)
        except (ShipError, OSError, ValueError) as error:  # one bad report never starves the seat's later ones
            errors.append(error)
        except (TypeError, KeyError, AttributeError) as error:  # out of form past its checks: refused, as ShipError
            errors.append(ShipError(f'{seat}: override act {act_id}: its outcome report cannot be read '
                                    f'({type(error).__name__}); not posted'))
    if errors:
        raise errors[0]
    return done


def _deliver_one(runtime, seat, act_id) -> str | None:
    from . import post
    data = load(runtime, seat)
    act = next((item for item in data['acts'] if item['id'] == act_id), None)
    if act is None or not _owes(act):
        return None
    if act['outcome']['message'] is None:
        message = post.Store(runtime).prepare('report', post.SHIP, post.SHIP, outcome(seat, act),
                                              re=_link(runtime, act))
        act['outcome']['message'] = message.to_json()
        _save(runtime, seat, data)
    message = _outcome_message(seat, act)
    store = post.Store(runtime)
    target = store.dir / f'{message.id}.json'
    with post.admission(runtime, post.SHIP):
        try:
            existing = target.read_bytes()  # bytes: a text read would normalize line endings
        except FileNotFoundError:
            existing = None
        if existing is None:
            with post.fixed_report(store, message):
                store.new(message.kind, message.sender, message.to, message.body)
        elif existing != act['outcome']['message'].encode():
            raise ShipError(f'{seat}: override act {act_id}: another post holds its outcome report\'s id')
    data = load(runtime, seat)
    current = next((item for item in data['acts'] if item['id'] == act_id), None)
    if current is not None and _owes(current) and current['outcome']['message'] == act['outcome']['message']:
        current['outcome']['published'] = message.id
        _save(runtime, seat, data)
        return message.id
    return None


def report_outcomes(runtime, seat) -> str | None:
    """deliver_outcomes for the stop's own path: a failure is returned in words, never raised, so the stop stands."""
    try:
        deliver_outcomes(runtime, seat)
    except (ShipError, OSError, ValueError) as error:
        return str(error).splitlines()[0][:200] if str(error) else type(error).__name__
    return None


def stamp(runtime, seat):
    """The record's file stamp (inode, size, modification time), or None where there is no record: the service reads
    a record again only once its stamp changes, or while it still owes a report."""
    try:
        info = path(runtime, seat).stat()
    except FileNotFoundError:
        return None
    return (info.st_ino, info.st_size, info.st_mtime_ns)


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
    if _kept(act):
        text += '; its current handoff still counts for the fresh start that follows while it stays current'
    else:
        if state in CERTAIN:
            text += '; its next start is ordinary recovery and its next fresh start needs a new handoff'
        else:  # an uncertain act voided nothing: its handoffs stand as they were until a stop completes
            text += '; until a stop completes, its handoffs stand as they were'
        if (words := _unkept(act)) is not None:
            text += f' (not kept: {words.rstrip(".")})'
    if not act.get('notified'):
        text += '; the captain was not told'
    report = act.get('outcome')
    if isinstance(report, dict):
        text += (f'; outcome reported in {report["published"]}' if report.get('published')
                 else '; outcome report pending' if act['state'] in CERTAIN else '')
    return text


def status(runtime, names) -> list[str]:
    """One line for each seat whose latest override act has no recorded recovery yet, for each act whose outcome
    report is still owed, or whose record is unreadable. An act recovered and reported leaves the status."""
    lines = []
    for name in sorted(names):
        try:
            data = load(runtime, name)
        except ShipError:
            lines.append(f'{name}: {UNREADABLE}')
            continue
        if not data or not data['acts']:
            continue
        latest = data['acts'][-1]
        if latest.get('recovery') is None and latest['state'] != 'superseded':
            lines.append(line(name, latest))
        lines.extend(line(name, act) for act in data['acts']
                     if _owes(act) and not (act is latest and latest.get('recovery') is None))
    return lines
