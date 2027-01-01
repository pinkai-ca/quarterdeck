"""One fresh start of a seat on the handoff it posted in answer to an exact request (the refresh rule).

`qd refresh SEAT ORDER` reaches here only through the service. ORDER is the request someone posted to the seat,
with SUBJECT; the seat answered by posting its handoff as an order to itself replying to ORDER, then a report on
ORDER to ship whose lines are exactly LINES for its kind. A seat whose declaration does not set refresh = true is
refused. The act runs once for a request and its handoff, keeps every hold of the ship, and lifts only the
waiting-input checks the rule lifts: the queue, waiting or Remote Control input, the box, and the seat's own
background tools and watch. It never retries, and it asks the seat for nothing.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import json
import os
import re
import time
from pathlib import Path

from . import post, post_dir
from .ship import ShipError

SUBJECT = 'Prepare your handoff for a fresh start'
# A refresh is taken at the service's first pause between duties after it is filed (the quick lane), or refused: one
# that a pause passed over is never applied later. WAIT_SECONDS caps it whatever the pauses: a hung pass applies none
# late. 180 s: two of the service's passes at their measured pace (60 to 70 s, 29 Dec 2026), with margin; at 90 s a
# request filed early in one long stretch of work could miss its pause (on 1-2 Dec the longest work between two pauses,
# status work, ran 63 s). Its asker waits for the act too, ASKER_SECONDS in all.
WAIT_SECONDS = 180.0
# 'asked': the operator's own ask, given with a request alone; nothing starts a seat on it by itself.
REASONS = {'compactions': 'reason given: two or more compactions', 'plan-spent': 'reason given: its plan is spent',
           'asked': 'reason given: its operator asked for it',
           'requested': 'reason given: its systems seat asked for it, and it answered with a clean report'}
# 'requested': the ship acts (the service files the act itself, requested_start.step) on a systems seat's request,
# answered by the crew seat's one clean report; the act names both, and checks both again (_requested_problem).


def compactions(count) -> str:
    return f'{count} compaction' if count == 1 else f'{count} compactions'


def given(reason, count=None, *, issuer=None, report=None) -> str:
    """The reason's words. Where the ship asked by itself after COUNT compactions, it says that count, never a
    fixed one; a request's own reason stays as it was given. A systems request answered by a clean report names its
    issuer and that report: the ship is the actor, the issuer asked."""
    if reason == 'compactions' and isinstance(count, int) and not isinstance(count, bool) and count > 0:
        return f'reason given: {compactions(count)}'
    if reason == 'requested' and issuer and report:
        return f'reason given: {issuer} asked for it, and its clean report {report} answered; the ship starts it'
    return REASONS[reason]


def _requested_problem(seat, store, order_id, requested) -> str | None:
    """Why the ship may not act on a systems request answered by a clean report, or None. Checked before the act's
    claim, again under it before anything is saved or told, and again at its recheck after the notice, just before the
    start. The act must be exactly the one the service saved and filed (requested_start.bound: its name, issuer,
    report, handoff and the seat's current launch); the seat a refresh-enabled crew seat; its issuer still a systems
    seat in the current ship file and the request's sender; the request still the newest to this launch in its
    canonical words; and its answer still exactly that handoff and report, posted from that recorded turn."""
    from . import compaction, requested_start
    if not requested_start.eligible(seat):
        return 'it is not a crew seat the ship starts by itself'
    if (why := requested_start.bound(seat, requested.get('act'), requested)) is not None:
        return why
    order = requested_start.request(seat, store)
    if order is None or order.id != order_id or order.sender != requested.get('issuer'):
        return 'its request is not the newest from its systems seat to this launch'
    try:
        record, reading, _ = compaction.current(seat)
    except (ShipError, OSError):
        return requested_start.RECORD_UNREADABLE
    _, _, why = requested_start.proof(seat, store, order, record, reading, report_id=requested.get('report'),
                                      handoff_id=requested.get('handoff'))
    return why

POST_LIMIT = 30.0  # one deadline from the act's start, its checks' time included, for every post wait before the stop
FINAL_RESERVE = 5.0  # one floor for the final counted transition admission alone (post.final_reserve)
ASKER_SECONDS = WAIT_SECONDS + POST_LIMIT + FINAL_RESERVE  # how long qd refresh waits for its answer; past it, unknown
COUNTED_UNSETTLED = 'its counted handoff has an unsettled fresh start'
LOSSES = ('input still waiting in its window (keyboard, phone or a published page), a draft in its box, its own '
          'unfinished background work and its inbox watch, and the thread of the old conversation')
STATES = ('none open', 'finished')
OFFICE = ('Public release', "Message sent in the operator's name", "Change on one of the operator's accounts",
          'File handed to a door')
LOSS_LINE = 'Input waiting in its window, a draft in its box and its unfinished background work may be lost.'
REMOTE_BEFORE = ' The record shows untimed Remote Control activity before the request was received.'
REMOTE_AFTER = ' A Remote Control event came after the handoff.'
REMOTE_LOSS = ' Any input from that activity that never arrived will not carry over.'
INPUT_UNPROVED = 'its person-input evidence cannot be read'
NO_RETRY = 'Nothing is tried again by itself.'
STALE_NEXT = 'The ship asks it for a new handoff at its next natural break.'
STALE_UNREAD = 'Whether the ship asks it for a new handoff again cannot be read.'
NOT_READY = 'Not ready: protected work open'  # the one-line report that posts no handoff: it closes the request
HANDOFF = re.compile(r'Handoff: (ord-[A-Za-z0-9-]+)')
HANDED = re.compile(r'Handed on: (ord-[A-Za-z0-9-]+) to ([a-z0-9][a-z0-9-]*)')
# Delivery results that leave a message where the new conversation has it once: delivered and watch are in the old
# conversation before its handoff, launch was carried by an earlier start, and withheld (the door could not type it)
# and queued but unread are carried by the new start's own carriage, once, with a launch receipt, for every kind:
# order, question, report and answer (tests/integration/test_refresh_waiting_messages.py). Every other result (none
# yet, pending, typed, blind, uncertain, unacted, abandoned, not-in-closed-record, resend) is in flight or unproved.
SETTLED = ('delivered', 'watch', 'launch', 'withheld', 'queued', 'replied')
PHASES = ('starting', 'failed', 'refused', 'done')
UNSETTLED_AFTER = timedelta(minutes=10)  # longer than any stop and start: the act is over
OWN_NOTICE_SHOWN = timedelta(minutes=30)  # how long the status line shows the desk's own start's latest line
LATE_AFTER = timedelta(minutes=10)  # a notice sent more than this after the start it reports says it is late


def folder(runtime):
    return runtime / 'post' / 'refresh'


def held_back(runtime, store, message) -> bool:
    """A seat's handoff for a refresh request: no delivery route types or prints it, and only a fresh start carries it.

    It is an order from the seat to itself replying to an order to that seat with SUBJECT, from another sender, posted
    no later than the handoff, while the seat's declaration sets refresh = true. Read from the immutable messages and
    the ship file, so it holds from the moment the handoff is saved. A ship file that cannot be read holds it too:
    held is never lost, since the next fresh start carries it."""
    if message.kind != 'order' or message.sender != message.to or not message.re:
        return False
    try:
        request = store.get(message.re)
    except ShipError:
        return False
    return refresh_reply(runtime, message, request)


def refresh_reply(runtime, message, request):
    """The refresh rule for a self-order with its parent already resolved."""
    if ((request.kind, request.to, request.subject) != ('order', message.to, SUBJECT) or request.sender == message.to
            or request.at > message.at):
        return False
    return _refresh_set(Path(runtime), message.to)


_SETTINGS: dict = {}


def _refresh_set(runtime, seat) -> bool:
    from . import ship as shipmod
    try:
        folder = runtime.parent  # the ship's folder holds its runtime and its ship file
        stamp = os.stat(folder / 'ship.toml').st_mtime_ns
        if _SETTINGS.get('key') != (folder, stamp):
            _SETTINGS.update(key=(folder, stamp), seats={name: spec.refresh for name, spec in shipmod.load(folder).seats.items()})
        return _SETTINGS['seats'].get(seat, False)
    except Exception:
        return True


def records(runtime) -> list[dict]:
    """Every use, one file per request; an unreadable one counts as used and is shown."""
    found = []
    try:
        names = sorted(path.name for path in folder(runtime).iterdir() if path.suffix == '.json')
    except FileNotFoundError:
        return []
    for name in names:
        try:
            data = json.loads(post_dir.read_bytes(folder(runtime) / name, limit=4096))
            if not _shaped(data):
                raise ValueError('not a use record')
            found.append(data)
        except (OSError, ValueError, ShipError):
            found.append(dict(order=name[:-5], seat=None, phase='unknown'))
    return found


def _shaped(data) -> bool:
    try:
        datetime.fromisoformat(data['at'])
        # An approval id is optional. Present and not a nonempty string, the record is unreadable, so it counts
        # as unknown rather than as a use a stricter reader could drop.
        if 'approval' in data and (not isinstance(data.get('approval'), str) or not data['approval']):
            return False
        return (isinstance(data, dict) and data.get('version') == 1 and data.get('phase') in PHASES
                and all(isinstance(data.get(key), str) and data[key] for key in ('seat', 'order', 'handoff'))
                and isinstance(data.get('launch'), (dict, type(None))) and isinstance(data.get('state', ''), str)
                and isinstance(data.get('why'), str) and data['why'] in REASONS)
    except (KeyError, TypeError, ValueError):
        return False


def _acting_successor(seat, acting):
    """The counted fresh start acting now, proved: a service act on its published request for this handoff (acting's
    request and its metadata), whose relaunch intent is proved its own again from disk (relaunch_intent.
    acting_own_intent: the active section's intent, exact, under the lifecycle claim held here). Its intent, or None.
    Never a caller's name, a release word or a queue file's name."""
    from . import relaunch_intent
    handoff, metadata = getattr(acting, 'handoff', None), getattr(acting, 'metadata', None)
    if (not isinstance(getattr(acting, 'request', None), Path) or not isinstance(handoff, str) or not handoff
            or not isinstance(metadata, dict) or metadata.get('expected_handoff') != handoff):
        return None
    return relaunch_intent.acting_own_intent(seat)


def _open_use(use, seat, acting=None) -> bool:
    """A failed, unsettled or unreadable use still holds its seat and alerts, until the records prove it over: a
    later launch of the seat recorded and up, or the very same old launch still running with no start pending.
    ``acting``, passed by the acting counted start's own selection and checks alone: an earlier starting use of
    another handoff, on the very same up and live launch and past the ten minutes, does not hold against the one
    pending intent that is proved to be this start's own (_acting_successor); any other intent still holds, and every
    other caller reads the rule as before."""
    if use.get('phase') not in ('starting', 'failed', 'unknown'):
        return False
    try:
        from . import compaction, relaunch_intent
        from .seat import process_alive
        launched = seat.launched()
        if launched is None or not seat.is_up:
            return True
        if compaction.key_for(launched) != use.get('launch'):
            return False
        old = post.now() - datetime.fromisoformat(use['at']) > UNSETTLED_AFTER
        # The acting successor whose own intent is gone holds as if a relaunch were pending: never released by its loss.
        pending = relaunch_intent.pending(seat) or (acting is not None and relaunch_intent.own_intent_lost(seat))
        if pending and old and acting is not None and use.get('phase') == 'starting':
            intent = _acting_successor(seat, acting)
            if (intent is not None and use.get('handoff') != acting.handoff
                    and datetime.fromisoformat(use['at']) < datetime.fromisoformat(intent['at'])):
                pending = False  # the one pending intent is this acting successor's own: it ends that use, not waits
        return not (old and not pending and process_alive(launched.pid, launched.start))
    except Exception:
        return True


def _save(runtime, data):
    post_dir.ensure_directory(folder(runtime))
    post_dir.replace_bytes(folder(runtime) / f"{data['order']}.json", (json.dumps(data) + '\n').encode())


def _intent_state(runtime, name) -> str | None:
    """A refresh's intent of this seat: 'under way' while its service runs its act, 'left' once that service has
    ended (relaunch_intent.status then gives this start's one line), or None when none is on file."""
    from . import relaunch_intent
    if not relaunch_intent._refresh_intent(runtime, name):
        return None
    try:
        data = relaunch_intent.read(runtime, relaunch_intent.path(runtime, name).name, {name})
    except Exception:
        return 'left'
    if data['phase'] == relaunch_intent.RELAUNCHING and not relaunch_intent._gone(data['owner']):
        return 'under way'
    return 'left'


def status(ship, seat_of) -> list[str]:
    """The status line's words: a start under way, failed or cut short, never any handoff content. Never raises.
    ONE line for each start: where a refresh's intent is on file, relaunch_intent.status gives it, and none here."""
    from . import relaunch_intent
    lines = []
    try:  # inside the guard: a ship whose seats cannot be read shows no desk's own notice, and still never raises
        desks = {name for name, spec in ship.seats.items() if spec.role == 'desk'}
    except Exception:
        desks = set()
    for data in records(ship.runtime):
        try:
            notices = data.get('notices')
            if ((data.get('seat') in desks or data.get('posted_reply') is True)
                    and data.get('phase') in ('done', 'refused') and isinstance(notices, list)
                    and notices and post.now() - datetime.fromisoformat(data['at']) <= OWN_NOTICE_SHOWN):
                # Include this bound reply's outcome even for another seat. A
                # refusal can leave only the before notice on file.
                if data.get('posted_reply') is True and data['phase'] == 'refused':
                    lines.append(f"{data['seat']} stayed on its old conversation (request {data['order']})")
                else:
                    lines.append(str(notices[-1]))
                continue
            if data['phase'] == 'unknown':
                lines.append(f"a fresh start record {data['order']} cannot be read; every refresh is refused")
                continue
            if data['phase'] in ('done', 'refused'):
                continue
            name = data['seat']
            try:
                held = name not in ship.seats or _open_use(data, seat_of(name))
            except Exception:
                held = True
            intent = _intent_state(ship.runtime, name)
            if not held or intent == 'left':
                continue
            words = given(data['why'], data.get('count'))
            # The ship's own start shows the before line, the desk's agreed words, as its one line while under way.
            before = data['notices'][0] if ((data.get('count') is not None or data.get('remote_input'))
                                            and isinstance(notices, list) and notices
                                            and isinstance(notices[0], str)) else None
            starting = before or f"{name} starting fresh on handoff {data['handoff']} ({words}); may lose {LOSSES}"
            if data['phase'] == 'starting' and intent == 'under way':
                lines.append(starting)
            elif data['phase'] == 'failed':
                try:  # its state now, not as it was when it failed
                    store = post.Store(ship.runtime)
                    state = _state(seat_of(name), store, store.get(data['handoff']))
                except Exception:
                    state = 'Its state cannot be read. Do not start it until its state has been checked.'
                lines.append(f"{name} fresh start on request {data['order']} ({words}) failed: {state}")
            elif post.now() - datetime.fromisoformat(data['at']) > timedelta(minutes=2):
                # Cut short, and no intent records how far: nothing proves whether its program was ended.
                lines.append(relaunch_intent.CUT_SHORT.format(seat=name))
            else:
                lines.append(starting)
        except Exception:
            order = data.get('order')
            named = (isinstance(order, str) and re.fullmatch(r'[A-Za-z0-9._-]+', order)
                     and (folder(ship.runtime) / f'{order}.json').is_file())
            lines.append(f"a fresh start record {order} could not be shown (a fault in qd); "
                         + (f"read runtime/post/refresh/{order}.json before any refresh" if named
                            else "read it before any refresh"))
    return lines


def request_text(person: bool, lead: str | None = None) -> str:
    """The one form of a request for a seat's handoff, posted with subject SUBJECT by whoever asks: its fixed words,
    the protected-work rule, the 'Not ready' answer and the reply lines for its kind. A systems seat's request is the
    fixed words alone. The ship's own requests for a crew seat (its compaction threshold and its record size) put
    LEAD, their reason and any ask-again sentence, before the same words, so that each is a request this act takes as
    its exact request and its report the statement it reads (_statement)."""
    lines = ([f'{kind}: none open | finished' for kind in OFFICE] if person else
             ['Protected work: none open | finished',
              "Handed on: none (or one line 'Handed on: ORDER to SEAT' for each order another seat acknowledged)"])
    protected = ("If any of the four kinds of work below is open and you cannot finish it in this turn, post no "
                 f"handoff: report on this order with --to ship in the one line '{NOT_READY}', and end your turn."
                 if person else
                 "If protected work of yours is open and you can neither finish it nor hand it on in this turn, post "
                 f"no handoff: report on this order with --to ship in the one line '{NOT_READY}', and end your turn.")
    end = ('3. End your turn as always, with your inbox watch armed: it does not print this handoff. A later turn '
           'makes this handoff stale.' if person else '3. End your turn. A later turn makes this handoff stale.')
    end += (' If that happens, leave the handoff open. Do not post another handoff or report on this request. '
            'Wait for a new request, then close the old handoff as directed above.')
    text = ('You are to be started fresh, on a new conversation, once you have answered this and every check has '
            'passed. Do the three steps below in this same turn, as its last work, and start nothing else. First close '
            'any older handoff of yours with a report to ship, never to yourself: a message to yourself starts a new '
            f'turn. {protected} 1. Post your handoff as an open order to yourself, replying to this order: what you '
            'have in hand and the next steps. Put nothing private in it: no private message, page comment, draft, '
            'account detail or secret. 2. Then report on this order with --to ship with exactly these lines, choosing '
            'one value in each:\nHandoff: <the id of the order you just posted>\n' + '\n'.join(lines) + '\n' + end)
    return f'{lead.strip()} {text}' if lead and lead.strip() else text


# The ship's own requests for a crew seat's handoff put one of these leads before the one form's fixed words, and are
# known by them exactly (ship_request): the compaction threshold request's fixed sentence, or the record-size request's
# marker, its reason on one line and, asked again after a 'Not ready', ASKED_AGAIN.
THRESHOLD_LEAD = 'Compaction threshold reached.'
RECORD_SIZE_LEAD = 'Record size:'
ASKED_AGAIN = ('You reported protected work open on the earlier request; this asks again, and only this request '
               'counts now.')
# The record-size request asked again because the handoff the seat reported on it went stale (or it closed it): the
# seat reported no protected work open, and is never told to renew on the request its words forbid.
STALE_AGAIN = 'Your handoff on the earlier request went stale; this asks again, and only this request counts now.'


def record_size_lead(reason, again=False, *, stale=False) -> str:
    """The record-size request's lead: its marker, its reason on one line, and when it asks again ASKED_AGAIN (after a
    'Not ready') or STALE_AGAIN (after a handoff that went stale)."""
    reason = ' '.join(str(reason).split()).rstrip('.')
    return f'{RECORD_SIZE_LEAD} {reason}.' + (f' {STALE_AGAIN if stale else ASKED_AGAIN}' if again else '')


def ship_request(order) -> str | None:
    """Which of the ship's own requests for a crew seat's handoff in the one form ORDER is, by its sender, subject and
    exact shape: 'threshold' (THRESHOLD_LEAD, then ASKED_AGAIN where it asks again, and the fixed crew words, nothing
    else) or 'record-size' (record_size_lead and the same words); else None, whatever other words stand before the
    fixed ones. Each is an exact request of this
    act; neither is the general refresh request that a manual fresh start selects (current_refresh_request), so a
    systems seat's request and the explicit selection read exactly what they read before the ship asked in this form."""
    if (order.kind, order.sender, order.subject, order.re) != ('order', post.SHIP, SUBJECT, None):
        return None
    body = order.body if isinstance(order.body, str) else ''
    fixed = request_text(False)
    if body in (request_text(False, THRESHOLD_LEAD), request_text(False, f'{THRESHOLD_LEAD} {ASKED_AGAIN}')):
        return 'threshold'
    again = f'(?: (?:{re.escape(ASKED_AGAIN)}|{re.escape(STALE_AGAIN)}))?'
    shape = rf'{re.escape(RECORD_SIZE_LEAD)} [^\n]*[^\s.\n]\.{again} {re.escape(fixed)}'
    return 'record-size' if re.fullmatch(shape, body) else None


def crew_statement(body) -> str | None:
    """The handoff id a crew report names in the one form's lines (request_text), read for their form alone: the Handoff
    line, a Protected work line of none open or finished, and 'Handed on: none' or one or more Handed on lines in the
    fixed form. Whether it counts is _statement's, which reads the ship's records; None where the form is not this."""
    lines = [line.strip() for line in body.strip().split('\n')] if isinstance(body, str) else []
    first = HANDOFF.fullmatch(lines[0]) if lines else None
    if first is None or len(lines) < 3:
        return None
    if not lines[1].startswith('Protected work: ') or lines[1][16:] not in STATES:
        return None
    handed = lines[2:]
    if handed != ['Handed on: none'] and not all(HANDED.fullmatch(line) for line in handed):
        return None
    return first[1]


def names_handoff(body) -> bool:
    """The report begins with the Handoff line, as the act's own statement check reads it (_statement)."""
    lines = body.strip().split('\n') if isinstance(body, str) else []
    return bool(lines) and HANDOFF.fullmatch(lines[0].strip()) is not None


def _statement(report, person: bool, ship, store, seat):
    """The handoff id and why the statement does not count, or None. The ship's own records decide."""
    lines = report.body.strip().split('\n')
    if report.body.strip() == NOT_READY:
        return None, 'its report says that protected work is open, so it posted no handoff; a new request is needed'
    first = HANDOFF.fullmatch(lines[0].strip()) if lines else None
    if first is None:
        return None, 'its report does not begin with the Handoff line'
    rest = [line.strip() for line in lines[1:]]
    if person:
        expected = [f'{kind}: ' for kind in OFFICE]
        if len(rest) != len(OFFICE) or any(not line.startswith(head) or line[len(head):] not in STATES
                                           for line, head in zip(rest, expected)):
            return first[1], 'its statement is not the four office lines, each none open or finished'
        return first[1], None
    if not rest or not rest[0].startswith('Protected work: ') or rest[0][16:] not in STATES:
        return first[1], 'its statement has no Protected work line of none open or finished'
    handed = rest[1:]
    if handed == ['Handed on: none']:
        return first[1], None
    if not handed:
        return first[1], 'its statement has no Handed on line'
    for line in handed:
        found = HANDED.fullmatch(line)
        if found is None:
            return first[1], 'a Handed on line is not in the fixed form'
        try:
            order = store.get(found[1])
        except ShipError:
            return first[1], f'handed-on order {found[1]} does not exist'
        other = found[2]
        if (order.kind, order.sender, order.to) != ('order', seat.name, other) or not store.is_open(order):
            return first[1], f'handed-on order {found[1]} is not an open order from it to {other}'
        if not any(reply.kind == 'ack' and reply.sender == other for reply in store.replies(order)):
            return first[1], f'{other} has not acknowledged {found[1]}'
        spec = ship.seats.get(other)
        if spec is None or not spec.up or any(data.get('seat') == other and data.get('phase') == 'starting'
                                              for data in records(ship.runtime)):
            return first[1], f'{other} is not up and settled to take {found[1]}'
    return first[1], None


def _identity(record):
    info = os.stat(record)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def joined_record(seat):
    """The join as a queued act can retain it while the same record grows."""
    try:
        if (record := seat.record()) is not None:
            return [str(record), *_identity(record)[:2]]
    except (OSError, ValueError, ShipError):
        pass
    return None


UNPROVED_END = 'its end is not proved by its record'
NO_SETTLEMENT = 'no machine restart settlement is proved'  # check's second pass only; never returned by check
TAIL_UNPROVED = 'its handoff is stale or unproved: a later record row is not proved to be post-turn bookkeeping'
STALE_HANDOFF = ('its handoff is stale: its handoff and report are not both in its last turn, after that '
                 "turn's input, with no turn or input after them")


def unproved(state, turns) -> str | None:
    """Why the last turn the reading closed is not its last proved complete turn, or None. Its reason is the reading's
    own fixed queue reason where it gives one, else UNPROVED_END. Refused as before, but never called stale: a later
    turn the reading proved, or input after the handoff, is still a stale handoff (stale())."""
    last = state.completed_turns[-1] if state.completed_turns else None
    if not turns or last is not None and (turns[-1].index, turns[-1].started, turns[-1].ended) == (
            last.index, last.started, last.ended):
        return None
    return state.queue_error or UNPROVED_END


def stale(state, turns, handoff_at, report_at) -> bool:
    """Whether the handoff and report are not both in the record's last turn, after its input, with no input after
    them: started <= input <= handoff <= report <= ended, with no allowance. ``turns`` are every turn the same reading
    closed, proved or not: the last of them must be that very turn, so any later turn of any kind makes it stale."""
    last, given = state.completed_turns[-1] if state.completed_turns else None, state.last_input_at
    if not turns or last is None or (turns[-1].index, turns[-1].started, turns[-1].ended) != (
            last.index, last.started, last.ended):
        return True
    return (last.started is None or last.ended is None or not last.timed or given is None
            or not (last.started <= given <= handoff_at <= report_at <= last.ended))


def _later_input(seat, launched, record, handoff_at, store, attempts, *, waiting_input_lifted=False,
                 counted_lift=False) -> str | None:
    """Check classified person input and exact accepted or consumed receipts on this launch's owned record.
    ``counted_lift``: the seat posted the handoff that counts and its turn end is proved (the counted and explicit
    routes): the check on waiting input is lifted, person input unread or later and pending ship input alike, and only
    the deliveries' own launch and seat are checked. A later turn is not decided here: the turn-end proof that made
    the lift excludes any row after that turn but its own bookkeeping."""
    from . import input_receipt, person_quiet

    launch = (launched.pane, launched.pid, launched.at)
    confirmed = [one for one in attempts if one.result in ('delivered', 'queued')]
    if any((one.pane, one.pid, one.launched_at) != launch for one in confirmed):
        return 'its ship delivery does not name the current launch'
    messages = {identifier: store.get(identifier) for identifier in {one.message for one in confirmed}}
    if any(message.to != seat.name for message in messages.values()):
        return 'its ship delivery does not name this seat'
    if counted_lift:
        return None
    if not waiting_input_lifted:  # this classification includes input still waiting in the program
        transports = person_quiet.transport_lines(messages.values())
        try:
            times = seat.harness.person_inputs(record, transports)
            if times is None or any(at.utcoffset() is None for at in times):
                return INPUT_UNPROVED
            if any(at > handoff_at for at in times):
                return 'its handoff is stale: the record shows the person typed after it'
        except (OSError, ValueError, TypeError, AttributeError, ShipError):
            return INPUT_UNPROVED

    if not confirmed:
        return None
    try:
        from .harness import handoff_prefix
        inputs = handoff_prefix.receipt_inputs(seat, launched, record)
        if inputs is None:
            return 'its ship delivery evidence cannot be read'
        for attempt in confirmed:
            forms = post.delivered_forms(messages[attempt.message])
            since = attempt.receipt_since
            matches = input_receipt.matcher(seat.harness, record, forms, since)
            witnessed = False
            for item in inputs:
                if not matches(item):
                    continue
                if item.at is None or item.at.utcoffset() is None:
                    return 'its ship delivery time cannot be proved from the record'
                if item.at < since or item.kind == 'queued':
                    continue
                at = item.consumed_at if item.kind == 'consumed' else item.at if item.kind == 'accepted' else None
                if at is None or at.utcoffset() is None or at < item.at:
                    return 'its ship delivery time cannot be proved from the record'
                witnessed = True
                if at > handoff_at:
                    return 'its handoff is stale: the record shows a ship delivery after it'
            if attempt.result == 'delivered' and not witnessed:
                return 'its ship delivery time cannot be proved from the record'
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ShipError):
        return 'its ship delivery evidence cannot be read'
    return None


def _request_delivery(seat, launched, store, order, handoff_at, attempts):
    """Return direct receipt bounds and the accepted watch batch's bound, from durable evidence only."""
    from . import inbox_watch

    launch = (launched.pane, launched.pid, launched.at)
    candidates = [one for one in attempts if one.seat == seat.name and one.message == order.id
                  and order.at <= one.when <= handoff_at]
    direct = tuple(one.receipt_since for one in candidates if one.result in ('delivered', 'queued')
                   and (one.pane, one.pid, one.launched_at) == launch)
    batches = {}
    for batch, proof, marker in inbox_watch.accepted_prints(seat, launched, attempts, candidates):
        lower = max(one.when for one in batch)
        if order.at <= lower <= handoff_at and all(store.get(one.message).to == seat.name for one in batch):
            batches[proof['generation']] = lower, marker
    # Two accepted generations cannot both identify the receiving native turn.
    return direct, tuple(batches.values()) if len(batches) == 1 else ()


def indexed_attempt(runtime, name, launch, order, *, before, attempts=None) -> bool:
    """An index receipt for ``order`` on this launch, at or after the launch and the request, and at or before
    ``before``.

    The receipt is one attempt: result ``launch``, the index detail, this seat and message, and this pane, pid and
    launched_at. A bare index file is not a receipt. A receipt before the launch, before the request, or after
    ``before`` is not this carriage."""
    from .post_threads import INDEXED_LAUNCH_DETAIL

    pane = launch['pane'] if isinstance(launch, dict) else launch.pane
    pid = launch['pid'] if isinstance(launch, dict) else launch.pid
    at = launch['at'] if isinstance(launch, dict) else launch.at
    try:
        launch_at = at if isinstance(at, datetime) else datetime.fromisoformat(at)
        if launch_at.tzinfo is None or launch_at.utcoffset() is None:
            return False
        opened = max(order.at, launch_at)
    except (TypeError, ValueError, AttributeError):
        return False
    found = attempts.for_message(order.id) if attempts is not None else post.Attempts(runtime).for_message(order.id)
    return any(one.seat == name and one.result == 'launch' and one.detail == INDEXED_LAUNCH_DETAIL
               and (one.pane, one.pid, one.launched_at) == (pane, pid, at)
               and opened <= one.when <= before for one in found)


def resume_carried(seat, launched, order, handoff, attempts=None) -> bool:
    """Whether this launch's resume index carried ``order`` for the joined conversation before ``handoff`` was posted.

    The launch names a resume id, the joined record's session is that id, and an index receipt falls at or after
    the launch and the request and at or before the handoff. A fresh launch, another conversation, another launch
    or another seat does not count.
    Door results stay what they are: this is not request delivery for ``_request_delivery``."""
    return _resume_refusal(seat, launched, order, handoff, attempts) is None


def _resume_refusal(seat, launched, order, handoff, attempts=None, *, read_only=False):
    """One reading distinguishes the joined conversation from its request receipt."""
    from . import approval_words
    resume = getattr(launched, 'resume', None)
    if not isinstance(resume, str) or not resume:
        return approval_words.NEW_SESSION
    if datetime.fromisoformat(launched.at) > handoff.at:
        return 'its counted handoff is stale: the posting launch is no longer current'
    try:
        record = seat.lookup_record() if read_only else seat.record()
        session = seat.harness.session_id(record) if record is not None else None
    except (OSError, ValueError, AttributeError, ShipError):
        return approval_words.SESSION_UNPROVED
    if session != resume:
        return approval_words.RESUME_CHANGED if session else approval_words.SESSION_UNPROVED
    if not indexed_attempt(seat.ship.runtime, seat.name, launched, order, before=handoff.at, attempts=attempts):
        return approval_words.RESUME_UNPROVED
    return None


def resume_transition(runtime, name, data, launch, request, reply) -> bool:
    """Whether the journal's own transition carried ``request`` into this launch before ``reply`` was posted.

    ``observe`` copies ``source_launch`` onto a resume of the same conversation and refuses that copy for a fresh
    launch, so a journal whose counted launch is this one, whose request is earlier, and whose source names that
    conversation, is the transition. The index receipt on this launch has to fall at or after that launch and the
    request, and at or before the reply.
    """
    counted = (data or {}).get('source_launch')
    source = (data or {}).get('source') if isinstance(data, dict) else None
    conversation = source.get('conversation') if isinstance(source, dict) else None
    if (not isinstance(counted, dict) or not isinstance(conversation, str) or not conversation
            or any(counted.get(key) != launch[key] for key in ('pane', 'pid', 'at'))):
        return False
    try:
        launch_at = datetime.fromisoformat(launch['at'])
    except (TypeError, ValueError):
        return False
    if not request.at < launch_at <= reply.at:
        return False
    return indexed_attempt(runtime, name, launch, request, before=reply.at)


def lifecycle_hold(seat, *, acting=None, published=(), takeover=None) -> str | None:
    """Why the seat is held, or None. ``acting`` is a hand fresh start checking its own seat's handoff (end_proof):
    its own relaunch intent and its own request (``acting.request``) are not another change of it."""
    from . import compaction, fresh_handoff, recovery, refusal, relaunch_intent, write_bound

    runtime, name = seat.ship.runtime, seat.name
    own = getattr(acting, 'request', None)

    def requests():
        # One reading, as before; an inventory that cannot be read also says so, after the same words.
        selection = getattr(seat, '_queued_subscription', None)
        if selection is not None:
            selection.check(seat)
        reading = compaction.lifecycle_reading(runtime, name, excluding=own,
                                               selection=selection)
        return reading is not None and ('a request that could change it is pending, or a request cannot be read'
                                        + (' (request inventory unreadable)' if reading == 'unreadable' else ''))
    return (recovery.held(seat) or ((write_bound.path(runtime, name).exists()
                                   or getattr(acting, 'handoff', None) is not None and write_bound.reason(runtime, name))
                                  and 'its write bound')
            or (relaunch_intent.pending(seat) and not (acting is not None and relaunch_intent.own(seat))
                and 'a relaunch of it is pending')
            or requests()
            or compaction_hold(runtime, name, published=published, takeover=takeover)
            or (fresh_handoff.active(runtime, name) and 'a conversation handoff of it is staged')
            or (refusal.launch_key(seat) in [event.get('launch')
                                             for event in refusal.conversations(refusal.load(runtime, name))]
                and 'its provider refused this conversation'))


def open_caller_request(runtime, name, *, excluding=None) -> str | None:
    from . import request_queue

    for path in sorted((runtime / 'requests').glob('*.json')):
        if excluding is not None and path == excluding:
            continue  # the act's own request
        try:
            if request_queue.load(path).get('caller') == name:
                return 'a request it filed is still open'
        except (OSError, ValueError, ShipError):
            return 'the open requests cannot all be read'
    return None


def _handoff_origin(runtime, seat, launch, store, order, handoff, *, owner='refresh'):
    """The qualifying publication's durable evidence of the posting process and actual launch."""
    from . import delivery_hold

    held = delivery_hold.load(runtime, seat.name)
    if held is None:
        return 'its handoff has no durable posting-launch proof'
    expected = (owner, order.id, handoff.id, dict(pane=launch.pane, pid=launch.pid, at=launch.at),
                delivery_hold.digest(handoff))
    if held['handoff'] != handoff.id:
        if delivery_hold.active(runtime, store, seat.name, now=post.now()) is not None:
            return 'its delivery hold is bound to another handoff or launch'
        return 'its handoff has no durable posting-launch proof'
    if (held['owner'], held['request'], held['handoff'], held['launch'], held['digest']) != expected:
        return 'its delivery hold is bound to another handoff or launch'
    return None


def current_refresh_request(store, name, launched):
    """The latest general refresh request to this launch, including one closed by the seat's report; never one of the
    ship's own threshold or record-size requests (ship_request), which their own journals own."""
    if launched is None:
        return None
    since = datetime.fromisoformat(launched.at)
    return max((order for order in store.for_seat(name)
                if (order.kind, order.to, order.subject) == ('order', name, SUBJECT)
                and order.sender != name and order.at >= since and not ship_request(order)),
               key=lambda order: (order.at, order.id), default=None)


def threshold_reserves(seat, request, handoff, data):
    from . import compaction, override_stop

    return (data is not None and not data.get('disabled') and seat.spec.fresh_after_compactions
            and compaction._request(seat.name, data) == request and data['reserved'] == handoff.id
            and data['handoff_digest'] == compaction.digest(handoff.to_json()) and handoff.id not in data['used']
            and override_stop.counts(seat.ship.runtime, seat.name, handoff))


def explicit_handoff(seat, store=None, *, expected=None, own=None, uses=None, read_only=False, acting=None):
    """Select from the live requests, then require this exact handoff's durable posting proof. ``uses`` is the
    calling check's own fresh reading of every use record, read once for that one check. A reply that disarm
    has released stays used here, including when ``expected`` names it. The stop's own check is ``published_keep``."""
    candidate, why = _explicit_handoff(seat, store, expected=expected, own=own, uses=uses, read_only=read_only,
                                       acting=acting)
    if candidate is None and expected is None and getattr(getattr(seat, 'spec', None), 'fresh_after_compactions', None):
        ordinary_fresh_notice(seat)  # refuse before choosing ordinary recovery; check again under admission
    return candidate, why


HOLDS_UNTIL = ('It holds {seat} until a later launch of it is recorded and up, or, more than ten minutes after it '
               'began, until the very same original process is still running and up with no relaunch pending.')
STAYS_USED = ('Separately, request {order} stays used: it cannot be used again unless its saved result is a refusal '
              'that left it unspent.')


def unsettled_words(seat, request_id=None) -> str | None:
    """The plain words for this seat's unsettled fresh start, or None: one that still holds the seat (_open_use), or
    one for REQUEST_ID that never settled though it no longer holds the seat. Which start, then each of the two
    separate conditions that applies, as _open_use and check apply them. Neither elapsed time nor a newer handoff is
    said to release anything, and no notice or error text is quoted."""
    try:
        mine = [use for use in records(seat.ship.runtime) if use.get('seat') == seat.name]
        holding = [use for use in mine if _open_use(use, seat)]
        unsettled = [use for use in mine if request_id is not None and use.get('order') == request_id
                     and use.get('phase') in ('starting', 'failed', 'unknown')]
    except Exception:
        return f'{seat.name}: its fresh start records cannot be read, so whether a start of it is unsettled is unknown'
    uses = holding or unsettled
    if not uses:
        return None
    use = max(uses, key=lambda item: (str(item.get('at')), str(item.get('order'))))
    if use.get('phase') == 'unknown':
        return f"{seat.name}: a fresh start record {use.get('order')} cannot be read, so it holds {seat.name}"
    words = (f"{seat.name}: a fresh start on handoff {use.get('handoff')} for request {use.get('order')}, begun "
             f"{use.get('at')}, is not settled.")
    if holding:
        words += ' ' + HOLDS_UNTIL.format(seat=seat.name)
    return f"{words} {STAYS_USED.format(order=use.get('order'))}"


def ordinary_fresh_notice(seat) -> str | None:
    """Hold a claim or an armed reply. Otherwise explain what ordinary recovery leaves behind."""
    from . import compaction, end_proof
    try:
        data = compaction.load(seat.ship.runtime, seat.name)
    except ShipError:
        # Carriage would refuse an open compaction reply or the ending launch's own hold. Find it while
        # the old program is still running, with a new view of the post even inside a service reading.
        with post.suspend_reading(), post.reading_pass():
            store = post.Store(seat.ship.runtime)
            try:
                compaction.unreadable_journal_reply(seat, store, store.open_for(seat.name))
            except ShipError as error:
                raise end_proof.Held(f'{error}. Nothing was ended.') from None
        return f'{seat.name}: its compaction journal cannot be read. Automatic fresh stays held.'
    if data is None:
        return None
    if data['transition'] is not None:
        raise end_proof.Held('a compaction fresh start of it is claimed or unresolved')
    if data['ready'] is None and data['attestation'] is None:
        return None
    request = compaction._request(seat.name, data)
    if request is None:
        return f'{seat.name}: no current compaction request could be identified. Readiness cleared.'
    # Reservation precedes publication. Check the posts themselves, including a reply the reservation missed.
    with post.suspend_reading():
        replies = post.Store(seat.ship.runtime).replies(request)
    for reply in reversed(replies):
        if (reply.kind, reply.sender, reply.to) == ('order', seat.name, seat.name):
            if (unsettled := unsettled_words(seat, request.id)) is not None:
                # The reply was published; a start on it is what stands unsettled. Say that, never a publication fault.
                raise end_proof.Held(f'{unsettled} Nothing was ended.')
            raise end_proof.Held(f'{seat.name}: its reply {reply.short} to its compaction request {request.short} '
                                 'is not proved by its publication for this fresh start; nothing was ended')
    return f'{seat.name}: no reply posted to its compaction request {request.short}. Readiness cleared.'


def _reply_proved_before_disarm(seat, expected) -> bool:
    """Whether ``expected`` is the reply this stop's selection accepted before disarm released it.

    ``begin`` writes that id on the open act of this launch before disarm moves the reservation into
    ``used``. A cut-short continuation of the same act and launch still names it. An id already used,
    stale, unproved or unsettled before that selection is not on the act. Publication alone is not
    this proof: a reply the selection refused stays off the list."""
    if not isinstance(expected, str) or not expected:
        return False
    from . import override_stop
    try:
        launched = seat.launched()
        recorded = override_stop.load(seat.ship.runtime, seat.name)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ShipError):
        return False
    if launched is None or not recorded or not recorded.get('acts'):
        return False
    identity = dict(pane=launched.pane, pid=launched.pid, at=launched.at, start=launched.start)
    act = recorded['acts'][-1]
    if (not isinstance(act, dict) or act.get('recovery') is not None or act.get('state') == 'superseded'
            or act.get('launch') != identity or expected in recorded.get('voided', ())):
        return False
    return expected in [item for item in act.get('preserved') or () if isinstance(item, str)]


def _explicit_handoff(seat, store, *, expected, own, uses=None, released_authority=False, read_only=False,
                      acting=None):
    from . import compaction, delivery_hold

    try:
        runtime = seat.ship.runtime
        if store is None:
            store = post.Store(runtime)
        launch = seat.launched()
        if launch is None or not compaction.live_identity(seat):
            return None, 'its counted handoff is stale: the posting launch is no longer current'
        held = delivery_hold.load(runtime, seat.name)
        data = compaction.load(runtime, seat.name) if seat.spec.fresh_after_compactions else None
        # Disarm appends the reserved reply to used and clears the reservation before the last
        # binding. Only the stop's check passes released_authority, and only for the reply the
        # open act of this launch names. Every other selector, including one that names that id,
        # refuses a reply already in used. A later turn is not decided here: the stop reads it
        # in still_current before it asks.
        released = expected is not None and data is not None and expected in data['used']
        proved = released and released_authority and _reply_proved_before_disarm(seat, expected)
        if released and not proved:
            return None, 'its counted handoff has already been used or released'
        if getattr(acting, 'self_release', False):
            from . import counted_reply
            if (not expected or not getattr(acting, 'posted_reply', False)
                    or held and held['state'] in ('holding', 'taken')
                    or data and data.get('reserved')):
                return None, COUNTED_UNSETTLED
            return counted_reply.self_candidate(seat, store, expected, acting)
        candidates = []
        if data is not None and data['reserved'] is not None:
            order = compaction._request(seat.name, data)
            handoff = store.get(data['reserved'])
            # A displacing request is its systems seat's, whose handoff's hold is the refresh rule's (selected below).
            if (order is not None and store.get(order.id) == order and threshold_reserves(seat, order, handoff, data)
                    and compaction.open_self_handoff(store, seat.name, handoff) and handoff.re == order.id
                    and order.id != data.get('displaced')):
                candidates.append((order, handoff, 'compaction'))
        elif proved:
            # The reservation this stop released. A different id still reserved is another current
            # handoff and stays on the branch above. The digest disarm cleared is read again from
            # the publication below, with the posting and the use records.
            order = compaction._request(seat.name, data)
            handoff = store.get(expected)
            if (order is not None and store.get(order.id) == order and not data.get('disabled')
                    and seat.spec.fresh_after_compactions and order.id != data.get('displaced')
                    and compaction.open_self_handoff(store, seat.name, handoff) and handoff.re == order.id):
                candidates.append((order, handoff, 'compaction'))
        if seat.spec.refresh and (order := current_refresh_request(store, seat.name, launch)) is not None:
            handoff = max((reply for reply in store.replies(order)
                           if reply.at > order.at and compaction.open_self_handoff(store, seat.name, reply)),
                          key=lambda reply: (reply.at, reply.id), default=None)
            if handoff is not None:
                candidates.append((order, handoff, 'refresh'))
        if not candidates:
            return None, 'its counted handoff no longer has the exact posting proof'
        order, handoff, owner = max(candidates, key=lambda candidate: (candidate[1].at, candidate[1].id))
        if expected is not None and handoff.id != expected:
            return None, 'its counted handoff no longer has the exact posting proof: a different handoff is current'
        launch_at = datetime.fromisoformat(launch.at)
        # The request may predate a resume that indexed it. The handoff is still posted on this launch, after the
        # request, and the receipt is that index, not a later attempt.
        if not (order.at < handoff.at and launch_at <= handoff.at):
            return None, 'its counted handoff is stale: the posting launch is no longer current'
        if order.at < launch_at:
            if why := _resume_refusal(seat, launch, order, handoff, read_only=read_only):
                return None, why
        if held is not None and held['request'] == order.id:
            if held['state'] in ('taken', 'failed') or held.get('started') and held['state'] == 'cancelled':
                return None, COUNTED_UNSETTLED
            if held['state'] == 'done':
                return None, 'its counted handoff has already been used'
        if any(use.get('seat') == seat.name and (use.get('order'), use.get('handoff')) != (own, handoff.id)
               and _open_use(use, seat, acting) for use in (records(runtime) if uses is None else uses)):
            return None, COUNTED_UNSETTLED
        evidence = delivery_hold.publication(held, handoff.id)
        if evidence is None:
            return None, 'its counted handoff no longer has the exact posting proof'
        if (evidence['owner'], evidence['request'], evidence['launch'], evidence['digest']) != (
                owner, order.id, dict(pane=launch.pane, pid=launch.pid, at=launch.at), delivery_hold.digest(handoff)):
            return None, 'its delivery proof is bound to another handoff or launch'
        posting = evidence.get('turn', {})
        if held['boot'] != delivery_hold.boot() or posting.get('start', launch.start) != launch.start:
            return None, 'its counted handoff is stale: the posting launch is no longer current'
        if evidence.get('kind') == 'compaction-resume':
            # The nested proof is this launch's reply. The original publication is not a fallback.
            ending = dict(pane=launch.pane, pid=launch.pid, at=launch.at)
            if (evidence.get('prior_launch') != held['launch'] or not isinstance(data, dict)
                    or not resume_transition(runtime, seat.name, data, ending, order, handoff)):
                from .approval_words import TRANSITION
                return None, TRANSITION
            if why := _resume_refusal(seat, launch, order, handoff, read_only=read_only):
                return None, why
        if datetime.fromisoformat(evidence['at']) < handoff.at:
            return None, 'its counted handoff has no proved publication after its post'
        return (order, handoff, evidence), None
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ShipError):
        return None, 'its counted handoff evidence cannot be read'


KEEP_NOT_GIVEN = 'its selected handoff is not one this launch gave'
KEEP_RECORD_SIZE = 'its handoff answers a record-size request, whose carriage no override can prove'
KEEP_UNREADABLE = 'its handoffs could not be read'
KEEP_LAST_CHECK = 'its kept reply was no longer current at the last check before the stop'
KEEP_NOT_CURRENT = ('its publication is not current on its record: a later turn, a closed reply or another '
                    'publication followed it')
KEEP_EVIDENCE = 'its publication cannot be read against its record and last turn'
KEEP_UNKNOWN = 'its counted handoff could not be selected'


def keep_words(why) -> str:
    """Why a stop kept no reply, in fixed words alone: the selection check's own sentence where it is one of
    _explicit_handoff's fixed refusals or this module's KEEP_ words, else KEEP_UNKNOWN. An error's text, a path or
    anything read from a record never passes, so the stop's notice and the status can name it."""
    from . import approval_words
    fixed = {
        'its counted handoff is stale: the posting launch is no longer current',
        'its counted handoff has already been used or released',
        'its counted handoff no longer has the exact posting proof',
        'its counted handoff no longer has the exact posting proof: a different handoff is current',
        'its counted handoff has already been used',
        'its delivery proof is bound to another handoff or launch',
        'its counted handoff has no proved publication after its post',
        'its counted handoff evidence cannot be read',
        COUNTED_UNSETTLED, KEEP_NOT_GIVEN, KEEP_RECORD_SIZE, KEEP_UNREADABLE, KEEP_LAST_CHECK, KEEP_NOT_CURRENT,
        KEEP_EVIDENCE,
        approval_words.TRANSITION, approval_words.NEW_SESSION, approval_words.SESSION_UNPROVED,
        approval_words.RESUME_CHANGED, approval_words.RESUME_UNPROVED}
    return why if isinstance(why, str) and why in fixed else KEEP_UNKNOWN


def preserved_selection(seat, found):
    """``(handoff, request, why)``: the reply a recorded override may keep and its request, the one
    ``_explicit_handoff`` would select when that reply is among ``found``; or ``(None, None, why)``, WHY being the
    selection check that refused, in keep_words' fixed words. The raising wrapper is not called, so the stop is not
    held by the ordinary notice."""
    try:
        candidate, why = _explicit_handoff(seat, None, expected=None, own=None)
    except (OSError, ValueError, ShipError):
        return None, None, KEEP_UNKNOWN
    if why is not None or not candidate:
        return None, None, keep_words(why)
    order, handoff, _evidence = candidate
    if handoff.id not in found:
        return None, None, KEEP_NOT_GIVEN
    return handoff.id, order.id, None


def preserved_candidate(seat, found):
    """The reply a recorded override may keep, and its request (preserved_selection, without its reason).
    ``(None, None)`` when the proof is missing, stale, unsettled or unreadable."""
    handoff, order, _why = preserved_selection(seat, found)
    return handoff, order


def named_keep_refusal(seat, handoff_id) -> str | None:
    """Why the stop's own check would not keep HANDOFF_ID now, in fixed words, or None where it would: its
    publication current on the record, with no later turn after it (still_current, the same posting proof the final
    binding reads), and the selection, the carriage's own, accepting exactly that reply (accepted_keep). A named stop
    asks this before anything changes, since _explicit_handoff leaves a later turn to still_current."""
    try:
        if not still_current(seat, handoff_id):
            return KEEP_NOT_CURRENT
    except ShipError:
        return KEEP_EVIDENCE
    kept, _order = accepted_keep(seat, handoff_id)
    return None if kept == handoff_id else KEEP_UNKNOWN


def named_refusal(seat, store, launched, handoff_id, why) -> str:
    """The refusal of ``qd down --override --handoff HANDOFF_ID`` when that reply cannot be kept: which check refused
    it (keep_words), and what is known of a newer request for the seat's handoff. A request that stands by
    compaction.standing_request's own rule (read only, with no record read: an unread record proves nothing stale) is
    named as standing; else a newer one in the one form, posted after the reply's own request, is named only as
    posted, since it may be closed, declined or retired; else none is known; and a reading that fails says so. Ids and
    fixed words only. Nothing was ended."""
    from . import compaction
    try:
        handoff = store.get(handoff_id)
        own = store.get(handoff.re) if handoff.re else None
        data = compaction.load(seat.ship.runtime, seat.name) or compaction.new()
        standing = compaction.standing_request(store, seat, launched, data, exclude=own.id if own else None)
        later = [request for request in compaction._candidates(store, seat, launched).values()
                 if own is None or (request.id != own.id and (request.at, request.id) > (own.at, own.id))]
        newest = compaction._newest(later)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ShipError):
        known = 'whether a newer request for its handoff stands could not be read'
    else:
        if standing is not None:
            known = f'request {standing[0].id} stands for its handoff'
        elif newest is not None:
            known = f'a newer request {newest.id} was posted after its own, and none is proved to stand'
        else:
            known = 'no newer request for its handoff is known'
    return (f'{seat.name}: not stopped; its named handoff {handoff_id} is not the reply a fresh start would carry '
            f'({keep_words(why)}); {known}. Nothing was ended; qd down {seat.name} --override without --handoff '
            f'stops it whatever its handoff.')


def record_size_reply(store, handoff_id) -> bool:
    """Whether HANDOFF_ID answers one of the ship's record-size requests (ship_request): a staged handoff that
    fresh_handoff's own start carries, which no override can keep. False where it cannot be read."""
    try:
        handoff = store.get(handoff_id)
        return bool(handoff.re) and ship_request(store.get(handoff.re)) == 'record-size'
    except (OSError, ValueError, TypeError, KeyError, ShipError):
        return False


def accepted_keep(seat, handoff_id):
    """The request of ``handoff_id`` when the stop's selection still accepts that exact reply.

    This is the one caller that may keep a reply that disarm has released into ``used``, and only when the open
    act of this launch names it. ``published_keep`` asks this after ``still_current``. An ordinary
    ``explicit_handoff``, including one that names the id, does not. ``(None, None)`` when the reply is
    unsettled, stale, unproved, already used before this stop proved it, or otherwise ruled out. A
    fallback that keeps a published id asks this, so it cannot bring back a reply the selection already
    refused. The raising wrapper is not called."""
    if not isinstance(handoff_id, str) or not handoff_id:
        return None, None
    try:
        candidate, why = _explicit_handoff(seat, None, expected=handoff_id, own=None, released_authority=True)
    except (OSError, ValueError, ShipError):
        return None, None
    if why is not None or not candidate:
        return None, None
    order, handoff, _evidence = candidate
    if handoff.id != handoff_id:
        return None, None
    return handoff_id, order.id


def same_posting(seat, handoff, evidence, *, read_only=False) -> bool | None:
    """Whether ``handoff`` is still open on the record and closed last turn its publication names.

    True when that reading matches. False when the reading proves it does not: the reply is closed, the record
    path or its stable file identity differs, the turn is not closed, or a later turn or a failure followed it.
    None when the publication names no record, file identity or input time, or the file cannot be read, or its
    identity changes while it is read. None is missing evidence: the caller holds, and does not treat the reply
    as stale. A missing file id is not filled in from the file now on disk. A seat that is down has no live
    join; the publication's own record is read only when that file's identity is still the one it recorded.
    The identity is read again after the record, as ``check`` does, and a change across that read is None.
    READ_ONLY is the evidence keeper's reading (retry_standing), never the stop's: it reads only an already-pinned
    join (Seat.lookup_record), discovering and publishing none, and a seat with no pinned join is None; and it judges
    the state by _kept_posting, where only positive evidence of a later turn or another disqualifier is False."""
    if not isinstance(evidence, dict):
        return None
    posting = evidence.get('turn')
    if not isinstance(posting, dict):
        return None
    record_name = posting.get('record')
    file_id = posting.get('file')
    input_at = posting.get('input_at')
    if (not isinstance(record_name, str) or not record_name or not isinstance(file_id, list) or len(file_id) < 2
            or not isinstance(input_at, str) or not input_at):
        return None
    try:
        if not post.Store(seat.ship.runtime).is_open(handoff):
            return False
        record = seat.lookup_record() if read_only else seat.record()
        if record is None and read_only:
            return None  # no pinned join: unknown, never read through the publication's own path
        if record is None:
            candidate = Path(record_name)
            if list(_identity(candidate)[:2]) == list(file_id[:2]):
                record = candidate
        if record is None or record_name != str(record):
            return False
        before = _identity(record)
        state, _turns = seat.harness.read(record)
        after = _identity(record)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ShipError):
        return None
    if after != before:
        return None
    if list(before[:2]) != list(file_id[:2]):
        return False
    if state is None:
        return None
    if read_only:
        return _kept_posting(state, input_at, handoff)
    if state.turn_open is not False:
        return False
    try:
        posted = datetime.fromisoformat(input_at)
    except ValueError:
        return None
    if state.last_input_at is None or posted != state.last_input_at:
        return False
    if any(turn.timed and turn.started is not None and turn.started > handoff.at for turn in state.completed_turns):
        return False
    if state.failure is not None or getattr(state, 'error_hold', None):
        return False
    return True


def _kept_posting(state, input_at, handoff) -> bool | None:
    """same_posting's verdict for the evidence keeper: False only on positive evidence that the posting turn is over
    for good, a later turn (an input after the posting turn's, or a timed turn begun after the handoff, whether it is
    still open or closed) or a failure that ended it; True where the posting turn is proved closed last; None for
    everything else, above all the posting turn itself still open, an open state the program could not read, a
    missing input time, or an input time earlier than the posting turn's. The stop reads none of this."""
    try:
        posted = datetime.fromisoformat(input_at)
    except ValueError:
        return None
    given = state.last_input_at
    if given is not None and given > posted:
        return False  # a later input: a later turn, open or closed
    if any(turn.timed and turn.started is not None and turn.started > handoff.at for turn in state.completed_turns):
        return False
    if given is None or given != posted or state.turn_open is not False:
        return None  # unread, or the posting turn itself still open: it may yet close as the handoff's own
    if state.failure is not None or getattr(state, 'error_hold', None):
        return False
    return True


UNREAD = 'unread'  # _reply_standing: a read the verdict rests on failed, so nothing is proved either way


def still_current(seat, handoff_id) -> bool:
    """Whether ``handoff_id`` is the hold's current published reply, still open on its posting turn.

    The reply is ``published_reply``: the nested publication when the hold has one, otherwise the top-level
    handoff; for a hold that expired with no start taking it, ``lapsed_reply`` names it the same way, or
    ``current_resume`` for a compaction-resume proof. An older id that a publication replaced is not current. A
    replacement counts only when its message is later than the one the hold first armed. ``same_posting`` None
    raises, so a stop is held rather than voiding the reply or keeping the older one; False is not current. An
    unreadable hold is not current. Carriage reads the same proof again."""
    verdict = _reply_standing(seat, handoff_id)
    if verdict is None:
        raise ShipError(f'{seat.name}: its publication cannot be read against the joined record and last turn')
    return verdict is True  # UNREAD is not current here, as ever


def retry_standing(seat, handoff_id) -> bool | None:
    """still_current's own verdict for keeping evidence (post_retirement._retryable): True while the reply is
    current, False where it is proved not to be (another or no publication, a stale turn, another launch, a closed
    reply), and None wherever a read it rests on failed (the handoff, the hold, the launch, the record), where the stop
    reads False or raises. The record is read through the pinned join alone, publishing none."""
    verdict = _reply_standing(seat, handoff_id, read_only=True)
    return None if verdict is None or verdict == UNREAD else verdict


def _reply_standing(seat, handoff_id, *, read_only=False):
    """True, False, UNREAD (a read failed) or None (same_posting could not read): still_current's one body."""
    from . import delivery_hold

    runtime = seat.ship.runtime
    try:
        handoff = post.Store(runtime).get(handoff_id)
        hold = delivery_hold.load(runtime, seat.name)
        launched = seat.launched()
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ShipError):
        return UNREAD
    if launched is None or hold is None:
        return UNREAD
    if (handoff.kind, handoff.sender, handoff.to) != ('order', seat.name, seat.name):
        return False
    published = delivery_hold.published_reply(hold)
    if published == handoff_id:
        pass
    elif published is None:
        # An expired nested proof still names the reply. Expiry is not a delivery hold. So does an ordinary
        # publication whose hold expired with no start taking it: its reservation outlives the window
        # (delivery_hold.for_successor), and the stop's own check reads it here, reopening no delivery.
        resume = delivery_hold.current_resume(hold)
        if not ((isinstance(resume, dict) and resume.get('handoff') == handoff_id)
                or delivery_hold.lapsed_reply(hold) == handoff_id):
            return False
    else:
        return False
    launch = dict(pane=launched.pane, pid=launched.pid, at=launched.at)
    evidence = delivery_hold.publication(hold, handoff_id)
    if (evidence is None or (evidence.get('request'), evidence.get('launch'), evidence.get('digest'))
            != (handoff.re, launch, delivery_hold.digest(handoff))):
        return False
    if evidence.get('kind') == 'compaction-resume':
        from . import compaction
        try:
            journal = compaction.load(runtime, seat.name)
            request = post.Store(runtime).get(handoff.re)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, ShipError):
            return UNREAD
        if (evidence.get('prior_launch') != hold.get('launch')
                or not resume_carried(seat, launched, request, handoff)
                or not resume_transition(runtime, seat.name, journal, launch, request, handoff)):
            return False
    if 'publication' in hold:
        try:
            original = post.Store(runtime).get(hold.get('handoff'))
        except (OSError, ValueError, TypeError, AttributeError, KeyError, ShipError):
            return UNREAD
        if not handoff.at > original.at:
            return False
    # The stop's own call is the one it always made; only the evidence keeper reads through the pinned join.
    verdict = (same_posting(seat, handoff, evidence, read_only=True) if read_only
               else same_posting(seat, handoff, evidence))
    return None if verdict is None else verdict is True


def published_keep(seat, handoff_id, found):
    """A published reply a fallback may keep, and its request.

    The id has to be among ``found``, still the current publication, and still selected by the stop's
    check. ``still_current`` raises when that publication cannot be read, so the stop is held. An
    unsettled, stale or unproved reply is ``(None, None)``, as is one already used before this stop
    proved it. The reply that proof names stays selected after disarm releases it, on this check alone.
    Publication alone does not bring a ruled-out reply back."""
    if not isinstance(handoff_id, str) or handoff_id not in found:
        return None, None
    if not still_current(seat, handoff_id):
        return None, None
    return accepted_keep(seat, handoff_id)


def _refresh_watch_rest(seat, launch, state, screen, background, task, *, handoff_closed_at, record=None,
                        earlier=None, counted=None):
    """Use the same armed watch as ordinary idle, bound to one native acknowledgement. Where the registration's
    binding was saved, it must name this very call; a saved file in doubt refuses. The selection must agree as well,
    and it is left unbound while any other watch call could own the registration.

    ``earlier``, given by the automatic counted decision alone (earlier_launches.Proof), sets aside, for this decision
    only, the watch calls of this record's earlier launches as rivals, and the tools the adapter's counted projection
    (``counted``) proved the seat's own unfinished background work: of its earlier launches, and this launch's own
    shells that run no watch. Nothing is claimed ended, no watch of this launch is set aside, and nothing else is
    lifted. Without that projection the tools stay as they are."""
    from . import idle, inbox_watch

    registration, binding, aside, why = _registered_binding(seat, launch, background, record, earlier, call=task.call)
    if why is not None:
        return why
    if earlier is not None and len(state.active_tools) != 1:
        set_aside = getattr(seat.harness, 'counted_set_aside', None)
        if not callable(set_aside):
            return 'its post-report inbox watch is not proved to be the only armed tool'
        state, why = set_aside(state, counted, task.called_at)
        if why is not None:
            return why
    calls = getattr(state, 'watch_calls', None)
    if calls is not None and aside:
        # The watch calls set aside as rivals above are set aside wherever the registration's rivals are read again
        # (inbox_watch.current, from idle.execution and idle.own_watch_call), the sole registered watch's included,
        # and nowhere else.
        state = replace(state, watch_calls=tuple(entry for entry in calls if entry.call not in aside))
    if len(state.active_tools) != 1 or state.active_tools[0].inbox_watch_started != task.called_at:
        return 'its post-report inbox watch is not proved to be the only armed tool'
    rest = idle.execution(seat, state)
    if state.pending_tools is None and len(state.active_tools) == 1 and state.open_tool is None:
        # The native turn has already excluded new input and queue activity and proved its own closure.
        waiting_lifted = replace(state, queued=(), queue_error=None)
        rest, hold, _ = idle.second(seat, waiting_lifted, idle.Hold('tools-unknown', idle.REASONS['tools-unknown']),
                                    screen=screen, own_watch_only=True, handoff_closed_at=handoff_closed_at)
        if hold is not None:
            return 'its post-report inbox watch has unproved tool state: ' + hold.reason
    if rest.pending_tools != () or rest.active_tools or rest.open_tool is not None:
        return 'its post-report inbox watch is not proved to be the only armed tool'
    if held := getattr(rest, 'input_hold', None) or getattr(rest, 'error_hold', None):
        return held
    if inbox_watch.unoffered_registration(seat, launch) != registration:
        return 'its post-report inbox watch changed or was offered a delivery'
    return None


def _registered_binding(seat, launch, background, record, earlier, *, call=None):
    """(registration, binding, aside, why): the seat's one unoffered inbox watch registration on LAUNCH, its saved
    binding where one is kept, and that registration's exact native acknowledgement on this launch
    (watch_acknowledgement), with the earlier launches' watch calls set aside as rivals where EARLIER is given
    (earlier_launches.calls_set_aside, ASIDE). CALL, where the caller already holds the acknowledged call, must be that
    call, checked in the order the watch rest always has; without it the acknowledgement names the call and the saved
    binding is checked against it. WHY names the first part not proved, in the watch rest's own words; None else."""
    from . import inbox_watch
    registration = inbox_watch.unoffered_registration(seat, launch)
    if registration is None:
        return (None, None, frozenset(),
                'its post-report inbox watch has no proved unoffered registration on this launch')
    found = None
    binding_dir = getattr(seat.harness, 'inbox_watch_binding_dir', None)
    if callable(binding_dir):
        folder = binding_dir(record) if record is not None else None
        found = ('doubt' if folder is None else
                 seat.harness.inbox_watch_binding_state(folder / f"{registration['generation']}.json", registration)[0])
        if found not in ('absent', 'proved'):
            return (registration, None, frozenset(),
                    "its post-report inbox watch's saved binding cannot be read as this call's")
        if found == 'proved' and call is not None and seat.harness.inbox_watch_retained(record, registration) != call:
            return (registration, None, frozenset(),
                    'its post-report inbox watch cannot be told apart from another watch call')
    registered = datetime.fromisoformat(registration['watch'].split()[1])
    ended_of = getattr(seat.harness, 'inbox_watch_ended', None)
    ended = ended_of(record) if callable(ended_of) and record is not None else frozenset()
    aside = frozenset()
    if earlier is not None:
        from . import earlier_launches
        aside = earlier_launches.calls_set_aside(background.watch_inventory(), earlier)
        ended = ended | aside
    binding = background.watch_acknowledgement(datetime.fromisoformat(launch.at), registered, registration['previous'],
                                               ended)
    if binding is None or call is not None and binding['call'] != call:
        return (registration, None, aside,
                "its post-report inbox watch does not have this launch's exact acknowledgement")
    if (found == 'proved' and call is None
            and seat.harness.inbox_watch_retained(record, registration) != binding['call']):
        return registration, None, aside, 'its post-report inbox watch cannot be told apart from another watch call'
    return registration, binding, aside, None


def _counted_aside(seat, launch, record, earlier, kept, registration):
    """The explicit counted route's set-aside, for the adapter's counted execution reading (refresh_handoff_turn with
    counted_reply and EARLIER): exactly the automatic route's (_refresh_watch_rest), on the same exact registered watch
    binding (_registered_binding), and the registered watch is never set aside (counted_set_aside). Returns a function
    of (background, state, counted), the adapter's counted projection: (state with the proved own tools set aside,
    None), or (state, why). What it set aside is appended to KEPT, for the execution recheck (acting.counted_aside).
    The registration must be REGISTRATION, the one the earlier launches' proof was made on."""
    def aside(background, state, counted):
        found, binding, _, why = _registered_binding(seat, launch, background, record, earlier)
        if why is not None:
            return state, why
        if found != registration:
            return state, 'its post-report inbox watch changed or was offered a delivery'
        set_aside = getattr(seat.harness, 'counted_set_aside', None)
        if not callable(set_aside):
            return state, "its remaining tools are not proved to be this seat's own background work"
        rest, why = set_aside(state, counted, datetime.fromisoformat(binding['called_at']))
        if why is not None:
            return state, why
        removed = list(state.active_tools)
        for tool in rest.active_tools:
            removed.remove(tool)
        kept.append(tuple(removed))
        return rest, None
    return aside


def _counted_route(seat, order, report, *, automatic, acting, requested, explicit, posted, standalone,
                   threshold) -> bool:
    """The two counted routes of a person's seat, both under exactly the same positive conditions: the ship's own
    counted request (its exact counted text, re nothing) to a person's seat, answered by its one report to the ship,
    neither a threshold nor a self release, and no systems request. The routes: the ship's own automatic counted
    decision, on the count it asked for by itself (no act, no explicit handoff); and the explicit counted fresh start on
    the seat's counted posting of that handoff (qd refresh on the request, or qd fresh, the approval route among them),
    whose act names exactly that handoff. Nothing else. A machine restart's stopped notice may be settled on either
    (idle.restart_settled); the earlier launches' proof also needs the measured seat (_earlier_route)."""
    if (standalone or threshold or not seat.session.human or requested is not None
            or report is None or report.to != post.SHIP or order.re is not None
            or (order.sender, order.body) != (post.SHIP, request_text(True))):
        return False
    if automatic:
        return acting is None and explicit is None
    return (acting is not None and posted is True and explicit is not None
            and explicit == getattr(acting, 'handoff', None))


def _earlier_route(seat, order, report, *, automatic, acting, requested, explicit, posted, standalone, threshold,
                   measured_human) -> bool:
    """The routes on which a person's seat's earlier launches' own unfinished background work may be set aside
    (earlier_launches): the two counted routes (_counted_route), on a person's measured seat alone."""
    return measured_human and _counted_route(seat, order, report, automatic=automatic, acting=acting,
                                             requested=requested, explicit=explicit, posted=posted,
                                             standalone=standalone, threshold=threshold)


def _settle_pass(automatic, acting, requested, explicit) -> bool:
    """Whether check may decide again on a machine restart's settled notice after the ordinary pass refused on exactly
    it: only on a counted route's own shape (_counted_route), the automatic decision or the explicit counted act on the
    seat's counted posting. The settled pass then requires every condition of _counted_route itself."""
    if requested is not None:
        return False
    if automatic:
        return acting is None and explicit is None
    return (acting is not None and getattr(acting, 'posted_reply', False) is True and explicit is not None
            and explicit == getattr(acting, 'handoff', None))


def _fallback_refusal(ordinary: str | None, fallback: str) -> str:
    if ordinary is None:
        return fallback
    if ordinary == fallback:
        return f'{ordinary}. The native fallback gave the same reason'
    return f'{ordinary}. The native fallback refused because {fallback}'


def _reports_for_handoff(store, order, handoff, reports, *, threshold=False):
    """A report naming an earlier own handoff is separate when it preceded the current handoff."""
    from . import compaction

    ready = f'Ready at a natural break for request {order.id}, open handoff '
    current = []
    for report in reports:
        line = report.body.strip().partition('\n')[0]
        if line.startswith(ready):
            reference = line[len(ready):].partition('. ')[0]
            if report.body != compaction.ATTESTATION_BODY.format(request=order.id, handoff=reference):
                reference = None
        elif threshold:
            # The first line alone cannot separate a malformed or conflicting clearance.
            reference = compaction.clearance_handoff(report, order)
        elif match := HANDOFF.fullmatch(line):
            reference = match[1]
        else:
            reference = None
        if ((report.sender, report.to, report.re) == (handoff.sender, post.SHIP, order.id)
                and report.at < handoff.at and reference):
            try:
                earlier = store.get(reference)
            except ShipError:
                pass  # unclear references still count against a clear current report
            else:
                if ((earlier.kind, earlier.sender, earlier.to, earlier.re) ==
                        ('order', handoff.sender, handoff.to, order.id)
                        and order.at < earlier.at <= report.at):
                    continue
        current.append(report)
    return current


def _threshold_report(store, seat, order, handoff, held, reports):
    from . import compaction, delivery_hold

    author = (seat.name, post.SHIP)
    automatic = compaction.ATTESTATION_BODY.format(request=order.id, handoff=handoff.id)
    reports = [report for report in reports
               if (report.sender, report.to, report.re, report.body) != (*author, order.id, automatic)]
    if any(report.sender == seat.name and report.body.strip() == NOT_READY for report in reports):
        return None, 'its report says that protected work is open'
    if len(reports) != 1 or (reports[0].sender, reports[0].to) != author:
        return None, 'its threshold request needs exactly one report from the seat to ship clearing protected work'
    report = reports[0]
    reference = compaction.clearance_handoff(report, order)
    try:
        named = store.get(reference) if reference else None
    except ShipError:
        named = None  # the short reference must still identify a unique handoff
    if report.re != order.id or named != handoff or held.get('clear_report') != delivery_hold.digest(report):
        return None, 'its threshold report does not prove that protected work is clear on this handoff'
    return report, None


def _can_take_over(seat, acting):
    """A direct caller or the service's enqueue evidence, never the daemon's own environment."""
    from . import counted_approval, request_queue, tended_access

    # A marked approval is decided here, before a direct caller or a systems role can take the act over.
    if counted_approval.marked_acting(acting):
        return counted_approval.takeover_allowed(seat, acting)
    if getattr(acting, 'direct', False):
        caller = tended_access.caller()
        if caller == seat.name:
            return bool(request_queue.own_proof(seat.name, request_queue.launch_binding(seat)))
    else:
        meta = getattr(acting, 'metadata', None)
        if not meta or meta.get('origin') != request_queue.launch_binding(seat):
            return False
        caller = meta.get('caller')
        if caller == seat.name:
            return request_queue.proved_own(seat.name, meta, meta['origin'])
        if meta.get('expected_handoff') != acting.handoff:
            return False
        if tended_access.qualified(caller):
            return tended_access.authority(seat.ship, caller, 'fresh', seat) is None
    spec = seat.ship.seats.get(caller) if isinstance(caller, str) else None
    return spec is not None and spec.role == 'systems'


def _grouped_fresh(seat, acting, order_id, launched, record, state, screen):
    """The existing counted Systems request alone. The caller and target binding are the
    service's filing metadata. No authority is inferred from an empty screen or from a hold."""
    from . import idle, refresh_attempts, request_queue
    from .seat import process_alive

    meta = getattr(acting, 'metadata', None)
    observe = getattr(seat.harness, 'unread_restart', None)
    if (not getattr(acting, 'explicit_fresh', False) or not refresh_attempts.counted(meta)
            or getattr(getattr(acting, 'request', None), 'stem', None) != meta['attempt']
            or getattr(acting, 'approval', None) or seat.ship.kind != 'crew' or seat.session.human is not False
            or seat.session.name == 'office' or seat.spec.temporary or seat.name == 'desk'
            or seat.spec.role in ('desk', 'office')
            or not callable(observe) or launched.harness != seat.harness.name or not launched.start
            or meta.get('attempt_seat') != seat.name or meta.get('counted_request') != order_id
            or meta.get('expected_handoff') != acting.handoff or meta.get('origin') != request_queue.launch_binding(seat)
            or not acting.counted_record or meta.get('counted_record') != acting.counted_record
            or meta.get('caller') == seat.name or not isinstance(meta.get('caller'), str)
            or getattr(seat.ship.seats.get(meta['caller']), 'role', None) != 'systems'
            or not idle.at_rest(screen) or seat.harness.background(screen, launched.version)
            or state.turn_open is not False or state.queued is None
            or state.pending_tools is not None or state.open_tool or state.failure or state.ended_at_limit
            or getattr(state, 'input_hold', None) or getattr(state, 'error_hold', None)
            or getattr(state, 'unrecorded_hold', None)):
        return None
    pane = seat.pane()
    if (pane is None or pane.dead or (pane.id, pane.pid) != (launched.pane, launched.pid)
            or not process_alive(launched.pid, launched.start)):
        return None
    stop = observe(record, state, launched)
    # The counted handoff must be of a later, completed turn on the current
    # launch. The old turn that the carrier names can never supply it.
    if (stop is not None and state.completed_turns and state.completed_turns[-1].started is not None
            and state.completed_turns[-1].started >= stop.written):
        return stop
    return None


def _grouped_delivery_clear(seat, store, attempts, inventory):
    """An eligible post may have no attempt yet. A queued receipt may still lack consumption.
    Keep the ordinary handoff and lifecycle checks, including the pending journal, in _check.
    """
    results = attempts.latest(seat.name, attempts=inventory)
    if (any(result not in SETTLED for result in results.values())
            or attempts.undelivered(store, seat.name, results=results)
            or 'queued' in results.values() and seat._queued_unread(store, attempts)):
        return False
    return store.reply_inventory_complete() and attempts.inventory_complete()


def _systems_decision(seat, store, order, handoff, own, requested, projected, inventory) -> str | None:
    """The refusal of a refresh check for a request from its systems seat, or None. Only that order's own fields are
    read, never another's. A crew seat's request from a seat the ship file names systems, with the refresh subject but
    not the one form (request_text, no reply, due or speed), never counts (compaction.CUSTOM_WORD). In the one form,
    where another reservation competes with it or a displacement names it, the decision is the one rule's
    (compaction.lapse_state, read here without writing): the filed requested act itself counts on its own decision
    and use (_displaced_act); every other check counts only the exact committed displacement, and qd down's read-only
    verdict (PROJECTED) also a proof that would commit whole. With neither, a systems request keeps its ordinary
    semantics, and so does every other issuer's."""
    from . import compaction, requested_start
    if seat.session.human or order.subject != SUBJECT:
        return None  # a person's seat, or another subject: the ship file is not read
    spec = seat.ship.seats.get(order.sender)
    if spec is None or spec.role != 'systems':
        return None
    if (order.body, order.re, order.due, order.speed) != (request_text(False), None, None, None):
        return compaction.CUSTOM_WORD
    if requested_start.request(seat, store) != order:
        return None  # not its newest: the ordinary checks below refuse it in their own words
    try:
        data = compaction.load(seat.ship.runtime, seat.name)
    except ShipError:
        return None  # the journal's own holds speak for it
    if not data or (data.get('displaced') != order.id and not compaction._competing(seat.name, data, order.id)):
        return None
    if _displaced_act(seat, order.id, handoff.id, requested):
        return None
    if projected:
        # qd down's verdict, committed or not: the same complete proof the commit takes, read only.
        answered, why = requested_start.proved_answer(seat, store, order, read_only=True)
    else:
        # Every other check: the same one answer, from the store alone, so no new reply counts after the selection;
        # this check's own record read proves its turn and posting.
        _, answered, why = requested_start.answer_shape(seat, store, order)
    if why is not None:
        return why
    if answered.id != handoff.id:
        return requested_start.NOT_FILED
    state, why = compaction.lapse_state(seat, json.loads(json.dumps(data)), store, order, handoff, own=own,
                                        uses=inventory)  # this check's own one reading of the use records
    if state != 'committed':
        return why or compaction.LAPSE_UNPROVED
    if data.get('displaced') != order.id and not projected:
        return compaction.LAPSE_NOT_COMMITTED  # a proof that would commit is not a displacement until it is saved
    return None


def _displaced_act(seat, order_id, handoff_id, requested) -> bool:
    """Whether this check is the ship's own requested act (REQUESTED: its act, issuer, report, handoff and launch) that
    its journal saved and filed for exactly this request and handoff on the current launch (requested_start.bound),
    and that answer is the compaction journal's committed displacement (compaction.displaced_answer). Its own decision
    and use, on file by then, are that act's; every other use still holds where the check reads it."""
    if not isinstance(requested, dict) or requested.get('handoff') != handoff_id:
        return False
    from . import compaction, requested_start
    try:
        if requested_start.bound(seat, requested.get('act'), requested) is not None:
            return False
        filed = requested_start.load(seat.ship.runtime, seat.name).get('filed') or {}
    except (ShipError, OSError, ValueError, TypeError):
        return False
    return filed.get('id') == order_id and compaction.displaced_answer(seat.ship.runtime, seat.name, order_id,
                                                                       handoff_id)


def check(service, seat, order_id, store, *, own=None, acting=None, evidence=None, requested=None, projected=False,
          automatic=False, settled=None):
    """(handoff, why) for this request: why is None only when every check passes. ``own`` is this act's own saved
    use, which its last check does not count against itself. ``acting`` is a hand fresh start's own act (end_proof),
    whose own relaunch intent and request (lifecycle_hold) do not count against it. The act's evidence list
    receives the exact Remote Control rows if this check used that permission. ``automatic`` is set by the ship's own
    refresh act alone, on the count it asked for by itself (_claimed_act): there, and on the explicit counted fresh
    start on the seat's counted posting under the same conditions (_earlier_route), may a person's seat's earlier
    launches' own unfinished background work be set aside (earlier_launches). On both, a machine restart's stopped
    notice may be settled (_settle_pass). What the admitting pass proved (its proved tools, its set-aside and the
    settlement it read) is published on the act by that pass alone; every check starts with none."""
    _section('intent')  # the timed sections of this check (_Steps.INNER): a monotonic read each, nothing else
    if acting is not None:
        # No set-aside or settlement of an earlier check stands: only this check's admitting pass publishes them.
        acting.counted_aside, acting.restart_settlement, acting.proved_tools = (), None, None
        from . import relaunch_intent
        state = relaunch_intent.own_intent_state(seat)
        if state not in (None, 'intact'):
            # Within the counted successor's section, its own intent must still be its latest own write at every
            # check, the final admission included, with or without an earlier use: gone, changed or unreadable holds.
            why = {'gone': 'its own relaunch intent is gone during this fresh start',
                   'changed': 'its own relaunch intent changed during this fresh start',
                   'unreadable': 'its own relaunch intent cannot be read during this fresh start'}[state]
            if getattr(acting, 'approval', None):
                from .approval_words import checked
                return None, checked(why)
            return None, why
    explicit = getattr(acting, 'handoff', None)
    _section('uses')
    inventory = records(service.runtime)  # one fresh reading of every use for this one check
    _size('uses', inventory)
    selected = why = found = None
    if explicit is not None:
        _section('explicit')
        selected, why = explicit_handoff(seat, store, expected=explicit, own=own, uses=inventory, acting=acting)
        if why is None and selected[0].id != order_id:
            why = 'its counted handoff no longer answers the same request'
    if why is None and getattr(acting, 'posted_reply', False):
        from . import counted_reply
        if own is not None:
            matching = [item for item in inventory if item.get('order') == own]
            if matching != [getattr(acting, 'starting_use', None)]:
                return None, 'its counted fresh start record changed'
        # A self release has just reread both its filing and its posting in self_candidate.
        if selected[2]['owner'] != 'self' and not counted_reply.current(seat, store, selected, acting.metadata):
            return None, 'its counted posting, record or permission changed since filing'
    if why is None:
        # The decision on the ordinary reading first. Only where it refuses on exactly a machine restart's stopped
        # notice (_notice_refusal: the program's own fixed refusal naming that notice, on a reading that holds on it)
        # is the settled notice read (idle.restart_settled), and the whole decision taken again on it, on the same
        # launch and the same record identity as the ordinary pass read, or not at all. Only then does the caller hear
        # that the settlement admitted it. Each pass keeps its own evidence; the ordinary refusal and its evidence
        # stand wherever the settled pass does not admit.
        options = dict(own=own, acting=acting, requested=requested, projected=projected, automatic=automatic,
                       explicit=explicit, selected=selected, inventory=inventory)
        ordinary, observed, proved = (None if evidence is None else []), {}, {}
        found, why = _check(service, seat, order_id, store, evidence=ordinary, observed=observed, pass_out=proved,
                            **options)
        chosen = ordinary
        if (why is not None and _settle_pass(automatic, acting, requested, explicit)
                and _notice_refusal(seat, why, observed)):
            trial, trial_proved = (None if evidence is None else []), {}
            again, because = _check(service, seat, order_id, store, evidence=trial, settled=settled,
                                    settle_notice=observed, pass_out=trial_proved, **options)
            if because is None:
                found, why, chosen, proved = again, None, trial, trial_proved
        if evidence is not None:
            evidence.extend(chosen)
        if why is None and acting is not None:
            for name, value in proved.items():  # the admitting pass's own, and no refused pass's
                setattr(acting, name, value)
    if why is not None and getattr(acting, 'approval', None):
        from .approval_words import checked
        return found, checked(why)
    return found, why


def _notice_refusal(seat, why, observed) -> bool:
    """Whether the ordinary pass refused on exactly a machine restart's stopped notice: its reading held on that notice
    (OBSERVED, the ordinary pass's own reading) and its refusal is the program's own fixed refusal naming it
    (harness capability restart_settlement). Any other refusal, or a reading that did not hold on it, is not."""
    from .harness import capabilities
    proof = capabilities.restart_settlement(getattr(seat.harness, 'name', None))
    return (proof is not None and observed.get('queue_error') == proof.HOLD and isinstance(why, str)
            and proof.notice_refusal(why))


def _counted_end(seat, record, selected, earliest, handoff, report_at) -> bool:
    """Whether a counted handoff's own turn is proved ended from its record alone, where the program's ordinary close
    proof cannot say (capabilities.counted_turn_end_reader; claude_turn_end). Only where the counted handoff stands: its
    publication's posting turn on the joined record. The proved turn must hold the handoff's window: the request (or
    the launch) before its prompt, its prompt before the posting turn's input, that input before the handoff, the
    handoff before its report, and the report before the turn's end. False for every other program, and wherever the
    proof holds: the ordinary refusal then stands. Every other hold of _check is unchanged."""
    from .harness import capabilities
    reader = capabilities.counted_turn_end_reader(seat.harness.name)
    posting = selected[2].get('turn') if selected is not None and isinstance(selected[2], dict) else None
    if reader is None or not isinstance(posting, dict) or posting.get('record') != str(record):
        return False
    try:
        input_at = datetime.fromisoformat(posting['input_at'])
    except (KeyError, TypeError, ValueError):
        return False
    found, why = reader(record, posting)
    return (why is None and found is not None
            and earliest <= found.started <= input_at <= handoff.at <= report_at <= found.ended)


def _check(service, seat, order_id, store, *, own, acting, evidence, explicit, selected, inventory, requested=None,
           projected=False, automatic=False, settled=None, settle_notice=None, observed=None, pass_out=None):
    """CHECK's one decision. OBSERVED (the ordinary pass) receives what its reading read: the launch, the record, its
    identity and the reading's queue error. SETTLE_NOTICE (check's second pass, after the ordinary pass refused on
    exactly the notice) is that observation: where this reading is not the same launch, record and identity holding on
    the same notice, or no settlement is proved, it returns NO_SETTLEMENT at once; else it reads the settled notice in
    place of the ordinary reading, and SETTLED receives the settlement where this decision admits on it. PASS_OUT
    receives what this pass proved for the act (proved_tools, counted_aside, restart_settlement); check sets them on
    the act only from the pass that admitted."""
    if pass_out is None:
        pass_out = {}
    from . import idle, pending, refusal, resting_failover
    from .post import Attempts
    from .door import Door
    _section('request')
    use_records = inventory  # attempts reuse the name later; the admission keeps this exact reading
    threshold = selected is not None and selected[2]['owner'] == 'compaction'
    standalone = selected is not None and selected[2]['owner'] == 'self'
    # A self release takes the same declaration as the ordinary own counted route; only the threshold has its own.
    if not threshold and not seat.spec.refresh:
        return None, 'its declaration does not set refresh = true'
    approved = getattr(acting, 'approval', None)
    if approved:
        from . import counted_approval
        def precise(use, approved=approved):
            return counted_approval.saved_use(use, order=order_id, handoff=explicit, approval=approved)
        uses = [use for use in inventory
                if not precise(use) and not (use.get('phase') == 'refused' and use.get('unspent') is True)]
        if counted_approval.approval_used(inventory, approved, saved=precise):
            return None, 'order already used'
    else:
        uses = [use for use in inventory if use.get('order') != own
                and not (use.get('phase') == 'refused' and use.get('unspent') is True)]
    if any(use['phase'] == 'unknown' for use in uses):
        return None, 'a fresh start record cannot be read'
    try:
        order = store.get(order_id)
    except ShipError:
        return None, f'request {order_id} does not exist'
    if (not threshold and not standalone
            and ((order.kind, order.to, order.subject) != ('order', seat.name, SUBJECT) or order.sender == seat.name)):
        return None, f'{order_id} is not a request to {seat.name} with the subject "{SUBJECT}"'
    if any(use.get('order') == order_id for use in uses):
        return None, f'request {order_id} was already used'
    if any(use.get('seat') == seat.name and _open_use(use, seat, acting) for use in uses):
        return None, f'an earlier fresh start of {seat.name} failed or is unsettled'
    if not standalone:
        reports = [reply for reply in store.replies(order) if reply.kind == 'report']
        if explicit is not None:
            reports = _reports_for_handoff(store, order, selected[1], reports, threshold=threshold)
    if standalone or threshold:
        handoff = selected[1]
        report = None  # self_candidate checked the filing, threshold checks its report after the turn
    else:
        if len(reports) != 1 or (reports[0].sender, reports[0].to) != (seat.name, post.SHIP):
            return None, f'{order_id} has {len(reports)} reports; exactly one, from {seat.name} to ship, counts'
        report = reports[0]  # it closed the request: its addressee reported on it
        handoff_id, why = _statement(report, seat.session.human, seat.ship, store, seat)
        if why is not None:
            return None, why
        try:
            handoff = store.get(handoff_id)
        except ShipError:
            return None, f'handoff {handoff_id} does not exist'
    handoff_id = handoff.id  # a short id, as qd post prints it first, is compared and recorded by its full id
    from . import override_stop
    if not override_stop.counts(service.runtime, seat.name, handoff):
        return None, f'{handoff_id} was voided when a systems seat stopped {seat.name} over it; a new handoff counts'
    parent = None if standalone else order.id
    if ((handoff.kind, handoff.sender, handoff.to, handoff.re) != ('order', seat.name, seat.name, parent)
            or order.at > handoff.at or report is not None and handoff.at > report.at or not store.is_open(handoff)
            or explicit is not None and handoff_id != explicit):
        return None, f'{handoff_id} is not its open handoff posted in answer to {order_id}'
    attempts = getattr(service, 'attempts', None) or Attempts(service.runtime)  # the service's warm readers
    _section('newest')
    newest = seat.newest_handoff(store, attempts)  # the carriage's own choice, by its own list, order and refused rule
    if newest is None or newest.id != handoff_id:
        return None, f'{handoff_id} is not its newest open order to itself, so a recovery would carry another'
    if any(use.get('handoff') == handoff_id for use in uses):
        return None, f'handoff {handoff_id} was already used'
    _section('decision')
    if not threshold and not standalone and (why := _systems_decision(
            seat, store, order, handoff, own, requested, projected, use_records)):
        return None, why
    # The counted turn: an explicit handoff, or the ship's own requested act filed for exactly this answer when that
    # answer is the compaction journal's committed displacement of a lapsed reservation. Only these lift waiting input.
    counted_turn = explicit is not None or _displaced_act(seat, order_id, handoff_id, requested)
    if handoff_id in refusal.excluded(service.runtime, seat.name):
        return None, f'its provider refused the turn that took {handoff_id}; it is withheld'
    launched = seat.launched()
    launch_at = datetime.fromisoformat(launched.at) if launched is not None else None
    # A request indexed by this launch's resume may predate the launch. The handoff is still of this launch, and
    # the receipt has to precede it. Any other earlier request is not addressed to the launch that runs now.
    if launched is None or not seat.is_up or launch_at > handoff.at:
        return None, 'the request is not addressed to the launch that runs now'
    if launch_at > order.at:
        if why := _resume_refusal(seat, launched, order, handoff, attempts):
            return None, why if approved else 'the request is not addressed to the launch that runs now'
    _section('record')
    record = seat.record()
    if record is None:
        return None, 'its record is not joined to this launch'
    try:
        before = _identity(record)
        counted_record = getattr(acting, 'counted_record', None)
        if counted_record is not None and counted_record != [str(record), *before[:2]]:
            return None, 'its joined record changed'
        state, turns = seat.harness.read(record)  # one reading: the state and every turn it closed
    except (OSError, ValueError, ShipError):
        before, state, turns = None, None, []
    seen = dict(launch=(launched.pane, launched.pid, launched.at), record=str(record), identity=before,
                queue_error=getattr(state, 'queue_error', None))
    if observed is not None:
        observed.update(seen)
    restart = None
    if settle_notice is not None and seen != settle_notice:
        return None, NO_SETTLEMENT  # the launch, the record or its reading changed since the ordinary refusal
    if (settle_notice is not None and state is not None
            and _counted_route(seat, order, report, automatic=automatic, acting=acting, requested=requested,
                               explicit=explicit, posted=getattr(acting, 'posted_reply', False),
                               standalone=standalone, threshold=threshold)):
        # The automatic counted decision, or the explicit counted fresh start on the seat's counted posting, on the
        # ship's own request under the same conditions (_counted_route): a machine restart's stopped notice may be
        # settled (idle.restart_settled), and the whole decision then reads that one settled reading.
        found = idle.restart_settled(seat, launched, record, state)
        if found is not None:
            (state, turns), restart = found
    if settle_notice is not None and restart is None:
        return None, NO_SETTLEMENT  # nothing to decide again on: the ordinary decision's refusal stands
    if explicit is not None:
        if state is not None:
            later = next((turn for turn in state.completed_turns
                          if turn.timed and turn.started is not None and turn.started > handoff.at), None)
            if later is not None:
                return None, f'its handoff is stale: a later turn began at {later.started.isoformat()}'
            if state.last_input_at is not None and state.last_input_at > handoff.at:
                last = state.completed_turns[-1] if state.completed_turns else None
                if (state.turn_open is True and last is not None and last.timed and last.ended is not None
                        and handoff.at <= last.ended < state.last_input_at):
                    return None, f'its handoff is stale: a later turn took input at {state.last_input_at.isoformat()}'
                return None, STALE_HANDOFF
            if state.failure is not None or getattr(state, 'error_hold', None):
                return None, 'its last turn ended with an unresolved failure'
            posting = selected[2].get('turn')
            if posting is not None and (posting.get('record') != str(record)
                    or posting.get('file', list(before[:2])) != list(before[:2])
                    or posting.get('input_at') and (state.last_input_at is None
                        or datetime.fromisoformat(posting['input_at']) != state.last_input_at)):
                return None, 'its counted handoff does not match the joined record and posting turn'
    posted = getattr(acting, 'posted_reply', False)
    tool_doubt = None
    if state is None or state.turn_open is not False:
        return None, 'its turn is open or its record cannot be read'
    if posted:
        from . import counted_reply
        if not counted_reply.same_turn(seat, record, selected[2], order, handoff):
            return None, 'its handoff may be stale because the ship cannot prove it was posted in the last closed turn'
        tool_doubt = counted_reply.independent_hold(seat, state)
        if tool_doubt and tool_doubt != counted_reply.BACKGROUND_UNPROVED:
            return None, tool_doubt
    if threshold:
        report, why = _threshold_report(store, seat, order, handoff, selected[2], reports)
        if why is not None:
            return None, why
        if report.at < handoff.at:
            return None, 'its protected-work report predates the handoff'
    report_at = datetime.fromisoformat(acting.metadata['created_at']) if standalone else report.at
    earliest = launch_at if standalone else order.at
    if explicit is not None:
        report_at = max(report_at, datetime.fromisoformat(selected[2]['at']))
    closed_for_refresh = getattr(seat.harness, 'closed_for_refresh', None)
    close = closed_for_refresh(state, launched.version) if closed_for_refresh is not None else NotImplemented
    prove_turn = getattr(seat.harness, 'refresh_handoff_turn', None)
    measured_human = (not threshold and (seat.session.human or standalone)
                      and close is not NotImplemented and prove_turn is not None)
    if tool_doubt and not (measured_human and hasattr(seat.harness, 'counted_background')):
        return None, tool_doubt
    ordinary_refusal = None
    from .harness import after_turn
    waiting = {'waiting_input_lifted': True} if counted_turn else {}
    proved = []

    def counted_end() -> bool:
        """Read once, where the program's ordinary close proof cannot say: the counted turn end (_counted_end)."""
        if not proved:
            proved.append(_counted_end(seat, record, selected, earliest, handoff, report_at))
        return proved[0]

    if close is not NotImplemented:
        if measured_human and state.failure is not None:
            return None, f'its last turn ended with a {state.failure.kind}'
        if close is None:
            if not counted_end():
                ordinary_refusal = f'its last turn is not proved complete: {UNPROVED_END}'
        elif not (earliest <= close.turn.started <= close.input_at <= handoff.at <= report_at <= close.turn.ended):
            return None, STALE_HANDOFF
        elif explicit is not None and (not turns or (turns[-1].index, turns[-1].started, turns[-1].ended) !=
                                       (close.turn.index, close.turn.started, close.turn.ended)):
            return None, 'its counted handoff is stale or its latest turn is unproved'
        elif not close.tail_clear and (not counted_turn or after_turn.later_work(
                seat.harness.name, record, close.turn.ended, waiting_input_lifted=True) is not None) \
                and not counted_end():
            ordinary_refusal = TAIL_UNPROVED
        if ordinary_refusal is not None and not measured_human:
            return None, ordinary_refusal
    else:
        if not state.completed_turns:
            return None, 'its turn is open or its record cannot be read'
        if (why := unproved(state, turns)) is not None and not counted_end():
            return None, f'its last turn is not proved complete: {why}'
        if stale(state, turns, handoff.at, report_at):
            return None, STALE_HANDOFF
        if (later := after_turn.later_work(seat.harness.name, record, state.completed_turns[-1].ended,
                                          **waiting)) is not None and not counted_end():
            return None, f'its handoff is stale or unproved: {later}'
    try:
        if _identity(record) != before:
            return None, 'its record changed while it was read'
    except OSError:
        return None, 'its record changed while it was read'
    _section('screen')
    # The plain route reads the screen as the refresh gate does, through idle.history_rest: old activity markers
    # above a closed turn's last clock are not a running turn.
    screen = (idle.refresh_screen(Door(seat), state) if requested is not None
              else idle.history_rest(seat, state, Door(seat).screen()))
    if screen is None or screen.working is not False:
        return None, 'its screen cannot be read, or shows a turn'
    if explicit is not None and (screen.starting or screen.interruption):
        return None, 'its program is starting or stopped at a question'
    grouped = 'grouped restart unread' in (getattr(state, 'queue_error', None) or '')
    if grouped or getattr(acting, 'grouped_stop', None) is not None:
        if not grouped:
            return None, 'its grouped restart reading changed'
        stop = _grouped_fresh(seat, acting, order_id, launched, record, state, screen)
        if stop is None or getattr(acting, 'grouped_stop', stop) != stop:
            return None, 'grouped restart unread and its explicit recovery is unproved'
        acting.grouped_stop = stop
        acting.grouped_reading = (before, launched, stop, screen)
    since = datetime.fromisoformat(launched.at)
    _section('attempts')
    try:
        with post.reading_pass(attempts=attempts, store=store if grouped else None, fresh=True):
            inventory = attempts.all()
            _size('attempts', inventory)
            current = [one for one in inventory if one.seat == seat.name and one.when >= since]
            if (grouped or close is not NotImplemented) and not attempts.inventory_complete():
                return None, 'its delivery attempts cannot all be read'
            if grouped and not _grouped_delivery_clear(seat, store, attempts, inventory):
                return None, 'a delivery to it remains pending or unproved'
    except (OSError, ValueError, TypeError, ShipError):
        return None, 'its delivery attempts cannot all be read'
    if any(result not in SETTLED for result in attempts.latest(seat.name, attempts=current).values()):
        return None, 'a delivery to it is in progress or not confirmed'
    if pending.active(seat):
        return None, 'a delivery to it is in progress'
    # A threshold request and its handoff were read as exact immutable posts above: on the threshold's own route, or
    # for the ship's threshold request in the one form (ship_request), as this act's exact request and the open handoff
    # its report names. Their publication intents (the request's, and the reservation compaction.admitting saved before
    # the handoff was filed) may still await the journal's next housekeeping pass, but neither can publish anything
    # different. Every other intent, an error or a readiness still holds (compaction_hold).
    _section('hold')
    published = (order.to_json(), handoff.to_json()) if threshold or ship_request(order) == 'threshold' else ()
    verified = takeover_problem = None

    def take_over(data):
        nonlocal verified, takeover_problem
        if approved:
            takeover_problem = _takeover_problem(seat, acting, data, store, selected, screen)
            if takeover_problem is not None:
                return False
        elif not _counted_takeover(seat, acting, data, store, selected, screen):
            return False
        verified = data['attestation']
        return True

    if getattr(acting, 'approval', None):
        # The ready branch itself, on this check's own candidate. Readiness that has disappeared is a refusal,
        # not an ordinary start. The candidate and this reading are what the last admission uses.
        from . import counted_approval
        if selected is None:
            return None, counted_approval.words('publication')
        acting.admission_candidate = selected
        publication = selected[2] if isinstance(selected[2], dict) else {}
        acting.admission_revision = publication.get('turn')
        acting.admission_uses = use_records
        why = counted_approval.bound_refusal(seat, acting, store, screen, candidate=selected)
        if why is not None:
            return None, why
    if held := lifecycle_hold(seat, acting=acting, published=published, takeover=take_over if threshold else None):
        return None, takeover_problem or f'it is held: {held}'
    if explicit is not None:
        # Keep the same automatic revision through the notice, the lifecycle claim and the admitted last check.
        if getattr(acting, 'takeover', verified) != verified:
            return None, 'its compaction readiness changed'
        acting.takeover = verified
    resting_failover.require_clear(seat)
    if why := open_caller_request(service.runtime, seat.name, excluding=getattr(acting, 'request', None)):
        return None, why
    _section('input')
    if close is not NotImplemented or explicit is not None:
        try:
            ordinary_input_unknown = False
            direct = []
            if standalone and (tool_doubt or ordinary_refusal):
                if why := _later_input(seat, launched, record, handoff.at, store, current, **waiting):
                    return None, why
                ordinary_refusal = ordinary_refusal or tool_doubt
            elif tool_doubt:
                # The native proof below independently binds this one request to
                # its receiving root. No other delivery gets that substitution.
                direct = [item for item in current if item.message == order.id
                          and item.result in ('delivered', 'queued')]
                if len(direct) > 1 or any(
                        (item.pane, item.pid, item.launched_at) != (launched.pane, launched.pid, launched.at)
                        or not order.at <= item.when <= handoff.at for item in direct):
                    return None, 'its request delivery is ambiguous or on another launch'
                others = [item for item in current if item not in direct]
                if why := _later_input(seat, launched, record, handoff.at, store, others, **waiting):
                    return None, why
                ordinary_refusal = ordinary_refusal or tool_doubt
            if ordinary_refusal is None:
                # The counted and explicit routes, the counted handoff standing and its turn end proved above: the
                # orders lift the check on waiting input for such a seat (counted_lift). The plain route keeps it.
                lift = {'counted_lift': True} if acting is not None and selected is not None else {}
                why = _later_input(seat, launched, record, handoff.at, store, current, **waiting, **lift)
                ordinary_input_unknown = acting is None and measured_human and why == INPUT_UNPROVED
                if why is not None and not ordinary_input_unknown:
                    return None, why
                ordinary_refusal = why
            remote_events = ((), ())
            counted_aside = []  # what the explicit counted route's set-aside set aside (_counted_aside), if it ran
            if ordinary_refusal is not None:
                from . import input_receipt

                if any(one.result in ('watch', 'delivered', 'queued', 'launch') and one.when > handoff.at
                       for one in current):
                    return None, 'its handoff is stale: the ship delivered or queued input after the handoff'
                if standalone:
                    # There is no incoming order. The exact prompt was recorded
                    # at both posting and filing, and just proved closed last.
                    delivery = matches_request = None
                else:
                    delivery = _request_delivery(seat, launched, store, order, handoff.at, inventory)
                    if direct and delivery[1]:
                        return None, 'its request has both direct and watch delivery evidence'
                    if why := _handoff_origin(service.runtime, seat, launched, store, order, handoff):
                        return None, _fallback_refusal(ordinary_refusal, why)
                    if not any(delivery):
                        return None, _fallback_refusal(ordinary_refusal,
                                                       'the request is not proved taken on this launch before the handoff')
                    forms = post.delivered_forms(order)

                    def matches_request(text):
                        return input_receipt.same_input(text, forms)

                earlier = None
                if _earlier_route(seat, order, report, automatic=automatic, acting=acting, requested=requested,
                                  explicit=explicit, posted=posted, standalone=standalone, threshold=threshold,
                                  measured_human=measured_human):
                    # The automatic counted decision, or the explicit counted fresh start on the seat's counted posting,
                    # on the ship's own request to a person's seat (_earlier_route): the earlier launches' own
                    # unfinished background work may be set aside, ended or not, where the order of launches and one
                    # live watch are proved (earlier_launches).
                    from . import earlier_launches, inbox_watch
                    registration = inbox_watch.unoffered_registration(seat, launched)
                    registered = (None if registration is None else
                                  (int(registration['watch'].split()[0]), str(registration['process_start'])))
                    earlier = earlier_launches.proved(seat, launched, registered)

                def watch_rest(background, task, proved_state, closed_at, counted=None):
                    return _refresh_watch_rest(seat, launched, proved_state, screen, background, task, record=record,
                                               handoff_closed_at=closed_at if acting is None else None,
                                               earlier=earlier, counted=counted)

                options = {'counted_reply': True} if posted and hasattr(seat.harness, 'counted_background') else {}
                if earlier is not None:
                    options['earlier'] = earlier
                    if restart is not None:
                        options['restart'] = restart.pairs
                        # What the machine ended, for the adapter's counted projection.
                        options['boot'] = (restart.boot, restart.rows)
                    if options.get('counted_reply'):
                        options['counted_aside'] = _counted_aside(seat, launched, record, earlier, counted_aside,
                                                                  registration)
                elif restart is not None and options.get('counted_reply'):
                    # The explicit counted execution reading reads what this decision read: the settled notices.
                    options['restart'] = restart.pairs
                    options['boot'] = (restart.boot, restart.rows)
                if standalone:
                    options.update(self_turn=selected[2]['turn'], asked_at=report_at)
                why, remote_events = prove_turn(record, launched, order, handoff, report, matches_request=matches_request,
                                                delivery=delivery, state=state, watch_rest=watch_rest,
                                                ordinary_input_unknown=ordinary_input_unknown,
                                                allow_remote=acting is None or posted, **options)
                if why is not None:
                    return None, _fallback_refusal(ordinary_refusal, why)
                if counted_aside and inbox_watch.unoffered_registration(seat, launched) != registration:
                    # The explicit counted route's set-aside stands only on the registration its proof was made on.
                    return None, _fallback_refusal(ordinary_refusal,
                                                   'its post-report inbox watch changed or was offered a delivery')
                if ordinary_input_unknown and not any(remote_events):
                    return None, INPUT_UNPROVED
                if not standalone and (why := _handoff_origin(service.runtime, seat, launched, store, order, handoff)):
                    return None, _fallback_refusal(ordinary_refusal, why)
            if seat.launched() != launched or seat.record() != record or _identity(record) != before:
                return None, 'its launch or record changed while its later input was read'
            if posted:
                # An idle projection may remove one registered watch. Compare
                # it only with tools proved by this full check.
                # Published on the act by check from the admitting pass alone (PASS_OUT).
                pass_out['proved_tools'] = state.active_tools
                # The explicit counted route's set-aside, proved just now on the same reading (_counted_aside): the
                # execution recheck sets aside exactly these tools and no others (counted_reply.independent_hold).
                pass_out['counted_aside'] = counted_aside[-1] if counted_aside else ()
                if getattr(acting, 'remote_events', remote_events) != remote_events:
                    return None, 'its Remote Control evidence changed before retirement'
                acting.remote_events = remote_events
            if any(remote_events) and evidence is not None:
                evidence.append((launched, record, before, handoff.id, remote_events))
        except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, ShipError):
            return None, _fallback_refusal(ordinary_refusal, 'its input binding or ship delivery evidence cannot be read')
    _section('identity')
    if explicit is not None and (seat.launched() != launched or seat.record() != record or _identity(record) != before):
        return None, 'its launch or record changed during its counted handoff check'
    if restart is not None:
        # The settled reading decided: the record and launch it was proved on stand, and the caller is told it was used.
        from .harness import capabilities
        proof = capabilities.restart_settlement(seat.harness.name)
        if (proof is None or seat.launched() != launched or seat.record() != record
                or not proof.unchanged(record, launched, restart)):
            return None, 'its launch or record changed after its restart settlement was proved'
        if settled is not None:
            settled.append(restart)
        # The execution recheck reads this same settlement again, or holds (counted_reply.independent_hold).
        pass_out['restart_settlement'] = restart
    return handoff, None


def start_of(use) -> datetime | None:
    """When a refresh's fresh start began: its use record's 'at', saved before its first notice and before the stop.
    None where it is missing, unreadable or names no offset: then no notice claims a time for it."""
    try:
        at = datetime.fromisoformat(use['at'])
    except (KeyError, TypeError, ValueError):
        return None
    return at if at.utcoffset() is not None else None


def shown(at: datetime) -> str:
    """A moment in the operator's local time, as the ship shows times elsewhere (MM-DD HH:MM)."""
    return at.astimezone().strftime('%m-%d %H:%M')


def _at(start) -> str:
    return f'at {shown(start)}' if start is not None else 'at a time that cannot be read'


def _began(start) -> str:
    """When the act began, said as that: the use record's time precedes the successor's own launch by the act's
    checks, the stop and the start (seconds, at most about two minutes), so it is never said to be the new
    conversation's start."""
    return f'its fresh start began {_at(start)}'


def _late(start, sent) -> str:
    """' This notice is late: sent at T.' for a notice sent more than LATE_AFTER after the start it reports, else ''.
    Where either time is unknown nothing is claimed either way."""
    if start is None or sent is None or sent - start <= LATE_AFTER:
        return ''
    return f' This notice is late: sent at {shown(sent)}.'


def remote_input_line(positions) -> str:
    """The fixed warning for the observed positions, without record details."""
    if not isinstance(positions, (list, tuple)):
        return ''
    if 'untimed' in positions:
        return ' The record shows untimed Remote Control activity.' + REMOTE_LOSS
    before = REMOTE_BEFORE if 'before' in positions else ''
    after = REMOTE_AFTER if 'after' in positions else ''
    return before + after + (REMOTE_LOSS if before or after else '')


def before_line(name, handoff_id, *, at, order_id=None, count=None, remote_input=()) -> str:
    """The one notice before any refresh, whoever asked: only the asker differs (the ship after N compactions, or a
    request). AT is the start it reports, the use record's own time."""
    asker = f'after {compactions(count)}' if count is not None else f'on request {order_id}'
    return (f'{name} starts fresh now, {_at(at)}, {asker}, on its handoff {handoff_id}. {LOSS_LINE} '
            'The old conversation stays in its record.' + remote_input_line(remote_input))


def started_unconfirmed(name, at, sent=None, *, remote_input=()) -> str:
    return (f'{name} started fresh ({_began(at)}); its handoff is not yet confirmed in its new conversation.'
            + remote_input_line(remote_input) + _late(at, sent))


def started_received(name, at, sent=None, *, remote_input=()) -> str:
    return (f'{name} started fresh ({_began(at)}) and received its handoff.'
            + remote_input_line(remote_input) + _late(at, sent))


def stayed_line(name, why, *, automatic=False, final=False) -> str:
    """Nothing was ended; NEXT says what happens. A stale handoff of the ship's own asking is asked for anew, unless
    its request was the last the ship makes in this conversation (FINAL True: the allowance is spent), and where that
    cannot be read (FINAL None) no next step is claimed. Other automatic refusals have a separate seat-wide limit."""
    from .auto_refresh import CAP
    if automatic and 'stale' in why:
        nxt = STALE_NEXT if final is False else f'It was {CAP}.' if final else STALE_UNREAD
    elif automatic and final is False:
        nxt = 'The ship can ask for a new handoff at a quiet natural break if its refusal re-ask limit allows it.'
    elif automatic and final is True:
        nxt = f'It was {CAP}.'
    else:
        nxt = NO_RETRY
    return f'{name} stayed on its current conversation: {why}. {nxt}'


def failed_line(name, state, at, sent=None) -> str:
    return (f"{name}'s fresh start, begun {_at(at)}, failed: {state} It is not tried again by itself."
            + _late(at, sent))


def unknown_line(name, at, sent=None) -> str:
    return (f"The outcome of {name}'s fresh start, begun {_at(at)}, is unknown; check its state before it is started "
            "again."
            + _late(at, sent))


def started_line(name, order_id) -> str:
    """The one first line of a start's answer; the CLI exits 0 for this exact line, and for taken_line."""
    return f'{name} started fresh on request {order_id}.'


def taken_line(name, order_id) -> str:
    """The first line of an answer to a request that was not applied because another request for the same order
    already started the seat fresh on it (order_outcome 'started'): the order's outcome, proved; this request's own
    is said on the next line. The CLI exits 0 for this exact line, as for started_line."""
    return f'{name} was started fresh on request {order_id} by another request.'


OUTCOME_COMMAND = 'qd refresh {seat} {order} --outcome'  # read-only: files nothing, ends nothing
REQUEST_OPTION = ' --request {request}'  # the asking request's own queue name, where the caller knows it
_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
# A refresh request's queue name, as every writer names one: servicectl.request (request_queue.request_name: its
# time, kind and pid, with a counter where a name is taken) and the ship's own acts (auto_refresh._act_name: its time,
# kind and the order's hash).
_REQUEST_NAME = re.compile(r'[0-9]{6}-refresh-[A-Za-z0-9]{1,32}(?:-[0-9]{1,6})?')
# One outcome's queue walk: at most SCAN_BOUND directory entries in all (the queue listing's own measured bound: retained answers, however many, count there but are never opened), and at most
# QUEUE_BOUND refresh-named requests opened. Past either the rest is not known: the outcome is unknown, never none.
SCAN_BOUND = 50000
QUEUE_BOUND = 2048
REQUEST_BYTES = 64 * 1024  # one queued request's read bound; a larger one may still be an act: not known
OUTCOME_EXITS = {'started': 0, 'failed': 4, 'refused': 2}  # every other state: 3, the result not known


@dataclass(frozen=True)
class OrderOutcome:
    """What happened on one request (order) of one seat, read from the records alone: STATE, one of started, failed,
    refused, under-way, unsettled, waiting, unreadable, mismatched, ambiguous or none; WORDS, one clause in fixed
    words with ids proved by the store and times only, never a record's or a message's text; ORDER, the order's
    canonical id where the store proved it (the only id a command is ever printed with), else None."""
    state: str
    words: str
    order: str | None = None
    forms: tuple = ()  # the order's ids that evidence may name: its full id, and its short id where that is unique
    doubtful: str | None = None  # its short id where the store finds it names several messages: never evidence

    @property
    def exit(self) -> int:
        return OUTCOME_EXITS.get(self.state, 3)


def lookup_command(seat, outcome, request=None) -> str | None:
    """The read-only lookup for OUTCOME's order, with the asking REQUEST's own queue name where it has the queue's own
    form: None where the store did not prove the order's id, so no unproved id is ever printed as an argument."""
    if outcome is None or outcome.order is None:
        return None
    command = OUTCOME_COMMAND.format(seat=seat, order=outcome.order)
    if isinstance(request, str) and _REQUEST_NAME.fullmatch(request):
        command += REQUEST_OPTION.format(request=request)
    return command


class _Unresolved(Exception):
    def __init__(self, state, words):
        super().__init__(words)
        self.state, self.words = state, words


def _order_ids(store, seat, order_id):
    """(canonical id, forms, doubtful) for ORDER_ID through the store, which refuses an ambiguous short id. FORMS are
    the ids evidence may name it by, since a use file and a queued request are named by the id their caller gave:
    its full id, and its short id only where the store resolves that short id to this very message alone. DOUBTFUL is
    its short id where that names several messages: evidence naming it is never taken for this order by string
    equality. Raises _Unresolved where the id is not a plain identifier, names no message or several, or names no
    order to SEAT."""
    if not isinstance(order_id, str) or not _IDENTIFIER.fullmatch(order_id):
        raise _Unresolved('unreadable', 'the request id given is not an identifier its records can be read by')
    try:
        message = store.get(order_id)
    except ShipError as error:
        if 'names' in str(error):
            raise _Unresolved('ambiguous', 'the request id given names several messages; give its full id') from None
        raise _Unresolved('none', 'no such request is in the store') from None
    except (OSError, ValueError, TypeError, KeyError):
        raise _Unresolved('unreadable', 'the store could not be read') from None
    if (message.kind, message.to) != ('order', seat):
        raise _Unresolved('mismatched', 'the request id given is not an order to this seat')
    if not isinstance(message.id, str) or not _IDENTIFIER.fullmatch(message.id):
        raise _Unresolved('unreadable', 'the request id the store gives is not an identifier its records can be read by')
    short, doubtful = getattr(message, 'short', None), None
    if isinstance(short, str) and _IDENTIFIER.fullmatch(short) and short != message.id:
        try:
            unique = store.get(short).id == message.id
        except (ShipError, OSError, ValueError, TypeError, KeyError):
            unique = False
        if not unique:
            short, doubtful = None, short
    else:
        short = None
    return message.id, tuple(form for form in (message.id, short) if form), doubtful


def _order_use(runtime, forms):
    """('missing', None), ('unreadable', None), ('conflicting', None) or ('found', the use): every form's use file,
    each read once and bounded (4096 bytes, as records reads). Two files for one order that differ are conflicting."""
    found = []
    for identifier in forms:
        try:
            data = json.loads(post_dir.read_bytes(folder(runtime) / f'{identifier}.json', limit=4096))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, ShipError):
            return 'unreadable', None
        if not _shaped(data):
            return 'unreadable', None
        found.append(data)
    if not found:
        return 'missing', None
    if any(data != found[0] for data in found[1:]):
        return 'conflicting', None
    return 'found', found[0]


def _read_request(path):
    """One queued request's payload, read bounded and without following a link, or None where it can never be an act
    (gone, or not a request the service could dispatch); raises OSError where it may be one that cannot be read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    try:
        raw = os.read(fd, REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > REQUEST_BYTES:
        raise OSError('request beyond its read bound')
    try:
        from . import request_queue
        return request_queue._payload(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError, ShipError):
        return None  # the service settles it as unreadable: it is never applied as an act


def _queued_for(runtime, seat, forms, exclude, *, doubtful=None):
    """(waiting, taken, unknown): the queue names of refresh requests still queued for SEAT on any form of the order,
    not taken yet or taken (claimed, no answer yet), and how many entries could not be settled (beyond their read
    bound, unreadable for the system, named by an ambiguous short id, or past SCAN_BOUND entries or QUEUE_BOUND
    reads). One directory walk with no sorted listing; only entries named as every writer names a refresh request
    (_REQUEST_NAME) are opened, so retained answers and other kinds cost a name each. An entry the service could
    never dispatch is not counted; EXCLUDE, the asking request's own name, is left out."""
    waiting, taken, unknown = [], [], 0
    try:
        entries = os.scandir(runtime / 'requests')
    except FileNotFoundError:
        return waiting, taken, unknown
    except OSError:
        return waiting, taken, 1
    opened = 0
    with entries:
        for index, entry in enumerate(entries):
            if index >= SCAN_BOUND:
                return waiting, taken, unknown + 1
            if (not entry.name.endswith('.json') or not _REQUEST_NAME.fullmatch(entry.name[:-5])
                    or entry.name[:-5] in exclude):
                continue
            opened += 1
            if opened > QUEUE_BOUND:
                return waiting, taken, unknown + 1
            try:
                data = _read_request(Path(entry.path))
            except OSError:
                unknown += 1
                continue
            if data is None or data.get('kind') != 'refresh' or data.get('seat') != seat:
                continue
            if doubtful is not None and data.get('order') == doubtful:
                unknown += 1  # named by an ambiguous short id: it may be a request for this order, or not
                continue
            if data.get('order') not in forms:
                continue
            (taken if os.path.lexists(Path(entry.path).with_suffix('.claimed')) else waiting).append(entry.name[:-5])
    return waiting, taken, unknown


def _handoff_proved(store, seat, use, forms) -> bool:
    """The use's handoff is the seat's own order to itself replying to exactly this order, read from the store; it
    need not still be open (a start leaves it open for its successor to close)."""
    try:
        handoff = store.get(use['handoff'])
    except (ShipError, OSError, ValueError, TypeError, KeyError):
        return False
    return (handoff.kind, handoff.sender, handoff.to) == ('order', seat, seat) and handoff.re in forms


def order_outcome(runtime, seat, order_id, *, exclude=(), now=None, store=None) -> OrderOutcome:
    """The outcome of request ORDER_ID of SEAT, read-only, from its one use record (one file per request, written by
    whichever request's act took it) and the refresh requests for it still queued, EXCLUDE aside. Nothing is filed,
    claimed or changed, and no service is needed.

    The order is resolved through the store, both ways (full and short), and an ambiguous id is declined. A use for
    exactly this seat and order, whose handoff the store proves is the seat's own reply to it, decides: done is
    started, failed is failed, and a refused one is refused unless another request for it is still queued, which may
    yet act on it (waiting); a start begun and not settled is under way, and past UNSETTLED_AFTER unsettled. A use
    that cannot be read is unreadable, two that differ or one for another seat or handoff mismatched. With no use, a
    queued request for it is waiting, and an entry that may be one and cannot be settled leaves it unreadable; nothing
    at all is none. The use is read before and after the queue: a change between (another request acting, a request
    retired) is read again once, and a second change is unsettled, never guessed."""
    now = now or post.now()
    store = store or post.Store(runtime)
    try:
        canonical, forms, doubtful = _order_ids(store, seat, order_id)
    except _Unresolved as unresolved:
        return OrderOutcome(unresolved.state, unresolved.words)
    for _ in range(2):  # once, and once more where the use changed under the queue's reading
        first = _order_use(runtime, forms)
        waiting, taken, unknown = _queued_for(runtime, seat, forms, set(exclude), doubtful=doubtful)
        last = _order_use(runtime, forms)
        if first == last:
            break
    else:
        return OrderOutcome('unsettled', f'the records of request {canonical} changed while they were read; read '
                                         'them again', canonical, forms, doubtful)
    if doubtful is not None and os.path.lexists(folder(runtime) / f'{doubtful}.json'):
        return OrderOutcome('ambiguous', f'a record of a fresh start is named by the short id {doubtful}, which names '
                                         f'several messages, so it is not taken for request {canonical}', canonical,
                            forms, doubtful)
    found = _decide(store, seat, canonical, forms, last, waiting, taken, unknown, now)
    return replace(found, forms=forms, doubtful=doubtful)


def _decide(store, seat, shown, forms, read, waiting, taken, unknown, now) -> OrderOutcome:
    found, use = read
    queued = ''
    if waiting or taken:
        parts = ([f'waiting: {", ".join(waiting)}'] if waiting else []) + ([f'taken: {", ".join(taken)}'] if taken else [])
        queued = f'; requests for it still in the queue ({"; ".join(parts)})'
    if found == 'unreadable':
        return OrderOutcome('unreadable', f'the record of the fresh start on request {shown} cannot be read{queued}', shown)
    if found == 'conflicting':
        return OrderOutcome('mismatched', f'request {shown} has two records of a fresh start that differ{queued}', shown)
    if found == 'found':
        if use.get('seat') != seat or use.get('order') not in forms or not _handoff_proved(store, seat, use, forms):
            return OrderOutcome('mismatched', f'the record of the fresh start on request {shown} names another seat, '
                                              f'request or handoff{queued}', shown)
        phase, handoff = use['phase'], use['handoff']
        at = datetime.fromisoformat(use['at'])  # _shaped proved it reads
        by = (f", by the ship on {use['issuer']}'s request" if use.get('actor') == post.SHIP
              and isinstance(use.get('issuer'), str) and _IDENTIFIER.fullmatch(use['issuer']) else '')
        if phase == 'done':
            return OrderOutcome('started', f'{seat} was started fresh on request {shown}, on handoff {handoff}, '
                                           f'the start begun {_at(at)}{by}', shown)
        if phase == 'failed':
            return OrderOutcome('failed', f'the fresh start of {seat} on request {shown}, on handoff {handoff}, begun '
                                          f'{_at(at)}{by}, failed and is not tried again by itself', shown)
        if phase == 'refused':
            stale = '; its handoff was stale' if 'stale' in str(use.get('state', '')) else ''
            if waiting or taken or unknown:
                return OrderOutcome('waiting', f'a request on request {shown} was refused before any stop{stale}, '
                                               f'and another may still act on it{queued}', shown)
            return OrderOutcome('refused', f'the fresh start of {seat} on request {shown} was refused before any '
                                           f'stop{stale}; nothing was ended', shown)
        if phase != 'starting':
            # A phase this reader does not know (PHASES may grow): never taken for a take-up, a start or a refusal.
            return OrderOutcome('unreadable', f'the record of the fresh start on request {shown} is in a phase this '
                                              f'reader does not know{queued}', shown)
        try:
            old = now - at > UNSETTLED_AFTER
        except TypeError:  # a time with no zone beside an aware one: never taken for settled
            old = True
        if old:
            return OrderOutcome('unsettled', f'the fresh start of {seat} on request {shown}, begun {_at(at)}, is not '
                                             'settled: check its state before it is started again', shown)
        return OrderOutcome('under-way', f'the fresh start of {seat} on request {shown}, on handoff {handoff}, began '
                                         f'{_at(at)}{by} and is under way', shown)
    if waiting or taken:
        return OrderOutcome('waiting', f'no fresh start on request {shown} is on record yet{queued}', shown)
    if unknown:
        return OrderOutcome('unreadable', f'no fresh start on request {shown} is on record, and {unknown} queued '
                                          'entry or entries cannot be settled, so another request may still act on it',
                            shown)
    return OrderOutcome('none', f'no fresh start on request {shown} is on record, and no request for it is queued',
                        shown)


REPLY_STATES = ('waiting', 'taken', 'applied', 'not-applied', 'refused', 'failed', 'unknown', 'settled', 'unbound',
                'unreadable', 'mismatched', 'ambiguous', 'absent')


@dataclass(frozen=True)
class RequestReply:
    """What became of one asking request, by its exact queue name: STATE, one of REPLY_STATES (taken is a claim
    alone: taken up, never proved applied); WORDS in fixed words; TEXT, its retained answer in full, only where that
    answer is bound to this seat and order by its own words, else None; REASON, the service's refusal of this one
    submission, scoped to it (submission_reason), where the answer holds one."""
    state: str
    words: str
    text: str | None = None
    reason: str | None = None


def request_reply(runtime, seat, outcome, request, *, read_answer) -> RequestReply:
    """The asking request's own state and retained answer, read-only and bounded, never guessed from absence.

    While queued, its payload binds it (its seat and a form of the order): waiting, or taken (claimed, no answer yet:
    taken up, not proved applied). Once answered, only its answer file remains, so the answer must bind itself
    positively: its first line is the act's own for this seat (started_line or taken_line for this order, or
    'refused:', 'failed:' or 'unknown:' naming the seat), it names at least one request, and every request it names is
    a form of this order (OUTCOME.forms: never an ambiguous short id). An answer that names no request, as every
    refusal did before each named its order, is unbound and its result unknown, whatever its first line says; one that
    names another request is mismatched, and an ambiguous short id ambiguous. Only a bound answer is shown. A
    restart's settlement is said as such, unknown. No file at all is absent, which proves nothing. READ_ANSWER is the
    caller's single-file answer reader (cli.cmd_refresh passes the request answers' own read), called once, after the
    queue is read, so that a request answered between the two reads is never said to be absent."""
    from . import request_queue
    if not isinstance(request, str) or not _REQUEST_NAME.fullmatch(request):
        return RequestReply('unreadable', 'the request name given is not in the queue\'s own form')
    if outcome.order is None:
        return RequestReply('unreadable', 'its order could not be proved, so no request is bound to it')
    forms = outcome.forms or (outcome.order,)
    path = runtime / 'requests' / f'{request}.json'
    try:
        data = _read_request(path)
    except OSError:
        return RequestReply('unreadable', f'request {request} cannot be read')
    if data is not None:
        if outcome.doubtful is not None and data.get('order') == outcome.doubtful:
            return RequestReply('ambiguous', f'request {request} names its order by a short id that names several '
                                             'messages')
        if data.get('kind') != 'refresh' or data.get('seat') != seat or data.get('order') not in forms:
            return RequestReply('mismatched', f'request {request} is not a refresh of {seat} on request {outcome.order}')
        if os.path.lexists(path.with_suffix('.claimed')):
            return RequestReply('taken', f'request {request} was taken up by the service and has no answer yet; taken '
                                         'up is not applied')
        return RequestReply('waiting', f'request {request} waits in the queue, not taken up yet')
    read = read_answer(path.with_suffix('.done'))
    if read is None:
        if os.path.lexists(path.with_suffix('.claimed')):
            return RequestReply('taken', f'request {request} was taken up and has no answer yet; taken up is not applied')
        return RequestReply('absent', f'no record of request {request} is retained; its absence proves nothing')
    if read.problem:
        return RequestReply('unreadable', f'the answer of request {request} cannot be read ({read.problem})')
    text = read.text.rstrip('\n')
    first = text.split('\n', 1)[0]
    if text in (request_queue.RESTART_SETTLEMENT, request_queue.LEGACY_RESTART_SETTLEMENT):
        return RequestReply('settled', f'request {request} was settled when the service that took it ended: its own '
                                       'outcome is unknown, and the settlement names no order', text)
    named = set(re.findall(r'request (ord-[A-Za-z0-9-]+)', text))
    if outcome.doubtful is not None and outcome.doubtful in named:
        return RequestReply('ambiguous', f'the answer of request {request} names a short id that names several '
                                         'messages, so it is not shown')
    if not named:
        return RequestReply('unbound', f'the answer of request {request} names no request, so it is not bound to '
                                       f'request {outcome.order} and its result is unknown; it is not shown')
    if not named <= set(forms):
        return RequestReply('mismatched', f'the answer of request {request} names another request, so it is not '
                                          'shown')
    states = [(line(seat, form), word) for form in forms
              for line, word in ((started_line, 'applied'), (taken_line, 'not-applied'))]  # as the act was given it
    state = next((word for line, word in states if first == line), None)
    if state is None:
        state = next((word for prefix, word in (('refused', 'refused'), ('failed', 'failed'), ('unknown', 'unknown'))
                      if first.startswith(f'{prefix}: {seat}: ')), None)
    if state is None:
        return RequestReply('unbound', f'the answer of request {request} does not name {seat} in the act\'s own words, '
                                       'so it is not shown')
    reason = submission_reason(seat, kept_refusal(seat, text))
    return RequestReply(state, f'request {request} was answered: {state}', text, reason)


# A retained answer that says the order's own result must agree with the order's records; one that disagrees leaves
# the result unknown, whichever is right (lookup_reading).
AGREES = {'applied': ('started',), 'not-applied': ('started',), 'failed': ('failed',)}


def lookup_reading(seat, found, reply=None) -> tuple[list[str], int]:
    """The read-only lookup's lines and exit, for qd refresh SEAT ORDER --outcome [--request REQUEST], from the order's
    outcome FOUND and, where asked, the submission's own REPLY.

    The order's records decide: started 0, failed 4, refused 2 (nothing else queued), anything else 3. A submission's
    own bound refusal gives 2 only where the order has no record and nothing is queued for it; a retained answer that
    says the order's result (applied, not applied because another request started it, failed) and disagrees with its
    records gives 3, said so. A retained answer is shown whole only where it stands alone and agrees: a refusal with
    no record and nothing queued for the order, or a start the records show. Otherwise the submission is described in
    fixed words, with its refusal reason scoped to it, never in words that speak for the order."""
    lines = [f'{seat}: request {found.order or "as given"}: {found.state}: {found.words}.']
    code = found.exit
    if reply is None:
        return lines, code
    if reply.state in AGREES and found.state not in AGREES[reply.state]:
        lines.append(f'{reply.words}; its answer and the records of the order disagree ({reply.state} against '
                     f'{found.state}), so the result is unknown.')
        return lines, 3
    alone = reply.state == 'refused' and found.state in ('none', 'refused')
    if alone and found.state == 'none':
        code = 2
    if reply.text is not None and (alone or reply.state == 'applied' or reply.state == 'settled'):
        lines.append(f'{reply.words}:\n{reply.text}')
    else:
        lines.append(f'{reply.words}.' + (f'\n{SUBMISSION_REFUSED}{reply.reason}.' if reply.reason else ''))
    return lines, code


NOT_APPLIED = 'this submission was not applied'
SUBMISSION_REFUSED = "This submission's own refusal by the service: "
# Words that speak for the order, never for a submission: kept out of every reconciled answer (submission_reason).
ABSOLUTE = ('never applied later', 'nothing was ended', 'not started fresh')


def submission_reason(name, refusal) -> str | None:
    """The service's own reason for refusing one submission, scoped to that submission: REFUSAL ('refused: NAME:
    ...') without its 'not started fresh on request ORDER: ' head and without its absolute tails ('it is never applied
    later', 'nothing was ended'), which speak for the order and may be false where another request acts on it. None
    where REFUSAL is not the act's own refusal for NAME, or where words that speak for the order would remain."""
    head = f'refused: {name}: '
    if not isinstance(refusal, str) or not refusal.startswith(head):
        return None
    reason = re.sub(r'^not started fresh on request [A-Za-z0-9._-]+: ', '', refusal[len(head):].strip())
    for tail in ('; it is never applied later', '; nothing was ended'):
        if tail in reason:
            reason = reason[:reason.index(tail)]
    reason = reason.strip().rstrip('.;')
    if not reason or any(word in reason for word in ABSOLUTE):
        return None
    return reason


def _beside(service, name, order_id, own, refusal, *, began=None) -> str | None:
    """The answer for a submission the service refused (REFUSAL, its own words, already released and accounted as
    before), where another request for the same order has acted or may still act on it (order_outcome). The whole
    answer then speaks of the order only by its outcome and of this submission only by its own refusal reason, scoped
    to it (submission_reason): never 'never applied later', 'nothing was ended' or 'not started fresh' for an order
    that started or still may. Started: taken_line (exit 0). Failed: 'failed:' (exit 4). Under way, unsettled,
    waiting, unreadable, ambiguous or mismatched: 'unknown:' (exit 3), naming the read-only lookup with this
    submission's queue name (OWN, left out of the queue reading). The last line keeps the reason, which kept_refusal
    reads back for the refusal's accounting. None where nothing else is on record or queued, another request was
    refused too, or no such order to this seat is in the store: then REFUSAL, standing alone, is the whole answer.
    BEGAN, for a refusal inside the window: a use, done, failed, under way or unsettled, counts as another request's
    only where it began before this act did; this act's own record never does."""
    try:
        found = order_outcome(service.runtime, name, order_id, exclude={own} if own else (),
                              store=getattr(service, 'store', None))
    except Exception:  # the lookup itself failed: the result is not known, never a refusal
        found = OrderOutcome('unreadable', f'the records of request {order_id} could not be read')
    if found.order is None and found.state in ('none', 'mismatched'):
        return None  # no such order to this seat in the store: no request can act on it, so this refusal stands
    if found.state in ('none', 'refused'):
        return None
    if (began is not None and found.state in ('started', 'failed', 'under-way', 'unsettled')
            and not _begun_before(service.runtime, found, began)):
        # This act's own record, not another request's: its refusal is the whole answer. That includes its own use
        # still reading 'starting' where its refusal could not be saved over it.
        return None
    reason = submission_reason(name, refusal) or 'the service refused it'
    lookup = lookup_command(name, found, own)
    tail = f'; {lookup} reads its outcome' if lookup else ''
    last = f'{SUBMISSION_REFUSED}{reason}.'
    if found.state == 'started':
        return f'{taken_line(name, order_id)}\nThis submission was not applied. {found.words}.\n{last}'
    word = 'failed' if found.state == 'failed' else 'unknown'
    return f'{word}: {name}: {NOT_APPLIED}; {found.words}{tail}\n{last}'


def kept_refusal(name, answer) -> str | None:
    """The service's own refusal of a submission, read back from its answer for the refusal's accounting: the answer
    itself where it is one ('refused: NAME: '), or, from an answer _beside made (the order's outcome first), the
    refusal its last line scopes to the submission, in the act's own form ('refused: NAME: REASON'), which classifies
    as the refusal alone does; else None."""
    if not isinstance(answer, str) or not isinstance(name, str):
        return None
    if answer.startswith(f'refused: {name}: '):
        return answer
    lines = answer.split('\n')
    first = lines[0]
    made = (first.startswith(f'{name} was started fresh on request ') and first.endswith(' by another request.')
            or first.startswith((f'failed: {name}: {NOT_APPLIED}', f'unknown: {name}: {NOT_APPLIED}')))
    if not made or len(lines) < 2 or not lines[-1].startswith(SUBMISSION_REFUSED):
        return None
    return f'refused: {name}: {lines[-1][len(SUBMISSION_REFUSED):].rstrip(".")}'


def _begun_before(runtime, found, began) -> bool:
    """Whether the order's use, read again, began strictly before BEGAN: another request's, not this act's own."""
    try:
        state, use = _order_use(runtime, found.forms or (found.order,))
        return state == 'found' and datetime.fromisoformat(use['at']) < began
    except (TypeError, ValueError, KeyError):
        return False


def _release_refused(service, name, order_id) -> None:
    """The refused act still owns the lifecycle claim. Leave an unresolved admission as it was."""
    from . import delivery_hold

    try:
        with post.admission(service.runtime, name):
            meta = getattr(service, 'request_metadata', None) or {}
            if 'posted_reply' in meta:
                bound = meta['posted_reply']
                target = bound.get('target') if isinstance(bound, dict) else None
                if isinstance(target, dict) and target.get('handoff'):
                    delivery_hold.release_refused_refresh(service.runtime, name, order_id, now=post.now(),
                                                          filed=target['handoff'])
            else:
                delivery_hold.release_refused_refresh(service.runtime, name, order_id, now=post.now())
    except (OSError, ShipError):
        pass  # no hold is guessed or replaced when its state cannot be read or saved


def remaining(created):
    try:
        age = (post.now() - datetime.fromisoformat(created)).total_seconds()
    except (TypeError, ValueError):
        return None
    return WAIT_SECONDS - age if age >= 0 else None


def act(service, data) -> str:
    """The service's one fresh start for this request. 'refused:' means nothing was ended, 'failed:' that the start
    began and failed, 'unknown:' that its result could not be saved; a start begins with started_line()."""
    name, order_id, why = data['seat'], data['order'], data.get('why')
    from . import lifecycle

    def refused_early(words):
        # These checks run before the act takes its usual claim. A concurrent transition keeps its hold.
        try:
            with lifecycle.claim(service.runtime, name):
                _release_refused(service, name, order_id)
        except ShipError:
            pass
        return words

    if not isinstance(why, str) or why not in REASONS:
        return refused_early(f'refused: {name}: not started fresh on request {order_id}: no reason was given with it '
                             '(compactions, plan-spent or asked); nothing was ended')
    began = post.now()  # a use begun before this moment is another request's, never this act's own
    created = (getattr(service, 'request_metadata', None) or {}).get('created_at')
    left = remaining(created)
    path = getattr(service, 'request_path', None)
    own = path.stem if path is not None else None
    # This request is not applied, and is refused as before: its hold released (refused_early) and its refusal
    # accounted. Another request for the same order may have taken it already, or still may: the order's outcome
    # is then said first (_beside), with this refusal kept whole as the answer's last line.
    # Each refusal names its order, so that its answer, read back later, is bound to that order by its own words.
    if left is None or left < 0:
        words = refused_early(f'refused: {name}: not started fresh on request {order_id}: the service did not take '
                              f'up this refresh within {WAIT_SECONDS:.0f} s; it is never applied later; nothing was '
                              'ended')
        return _beside(service, name, order_id, own, words) or words
    # A pause between duties that saw this request and left it (service._requests) passed it over, for what stood
    # before it: request_queue.earlier_waiting's 'earlier' or 'unknown'.
    ahead = (service.__dict__.get('refresh_passed_over') or {}).pop(path.name, None) if path is not None else None
    if ahead == 'earlier':
        words = refused_early(f'refused: {name}: not started fresh on request {order_id}: an earlier request for it '
                              'stood before this refresh, so the service did not take it; it is never applied later; '
                              'nothing was ended')
        return _beside(service, name, order_id, own, words) or words
    if ahead is not None:
        words = refused_early(f'refused: {name}: not started fresh on request {order_id}: the service passed this '
                              'refresh over at a pause between duties; it is never applied later; nothing was ended')
        return _beside(service, name, order_id, own, words) or words
    seat = service.seat(name)
    store = service.store
    desks = [spec.name for spec in seat.ship.seats.values() if spec.role == 'desk']
    if len(desks) != 1:
        return refused_early(f'refused: {name}: the ship has {len(desks)} desk seats, and its notices need exactly '
                             'one; nothing was ended')
    desk = desks[0]
    # The ordinary 30 s wait for the act's post admissions, never a later pass: a refresh is never applied later.
    # The automatic claim waits for no other transition and disarms nothing; compaction is disarmed only once every
    # check has passed, just before the stop.
    with post.ordinary_waits(), post.shared_limit(POST_LIMIT), post.holder('fresh start'):
        try:
            with seat._lifecycle(automatic=True):
                if why == 'requested':  # the ship acts on a systems request: never a count, its issuer and report
                    if data.get('asker') != post.SHIP:
                        return refused_early(f'refused: {name}: not started fresh on request {order_id}: only the ship '
                                             'files a requested start; nothing was ended')
                    act_name = path.stem if path is not None else None  # the act's own file: the name the journal saved
                    asked = dict(requested=dict(act=act_name, issuer=data.get('issuer'), report=data.get('report'),
                                                handoff=data.get('handoff'), launch=data.get('launch')))
                else:
                    asked = dict(count=data.get('count')) if data.get('asker') == post.SHIP else {}  # the ship's own
                from . import counted_reply
                acting = counted_reply.refresh_act(service, data, seat, order_id)
                if acting is not None:
                    asked['acting'] = acting
                result = _claimed(service, seat, store, desk, name, order_id, why, **asked)
                if result.startswith('refused:'):
                    _release_refused(service, name, order_id)
                    # Inside the window another request may have finished on this order first (its use: 'order
                    # already used'). The act and its accounting stand as they are; the answer keeps this refusal
                    # whole and says the order's outcome beside it.
                    return _beside(service, name, order_id, own, result, began=began) or result
                return result
        except lifecycle.Busy:
            return (f'refused: {name}: not started fresh on request {order_id}: another change of it is under way; '
                    'nothing was ended')


def _counted_takeover(seat, acting, data, store, selected, screen) -> bool:
    """The counted recheck's takeover decision (check's take_over), as before: the act may take over, and
    manual_ready's proof holds. Where it refuses, the fixed label of what refused is logged from this same evaluation."""
    return _takeover_problem(seat, acting, data, store, selected, screen) is None


def _takeover_problem(seat, acting, data, store, selected, screen):
    from . import compaction, counted_approval
    if getattr(acting, 'approval', None):
        why = counted_approval.takeover_refusal(seat, acting)
    else:
        why = None if _can_take_over(seat, acting) else 'takeover-not-allowed'
    if why is not None:
        _log_counted_refusal(seat, 'takeover-not-allowed')
        return why
    refused = compaction.manual_ready_refusal(seat, data, store, selected, screen)
    if refused is not None:
        _log_counted_refusal(seat, refused)
        return counted_approval.words(refused)
    return None


def _log_counted_refusal(seat, label: str) -> None:
    """One line in the service's log when the counted recheck refuses a manual takeover (compaction_hold), with no
    seat name: the fixed label of the first predicate that differed, as the deciding evaluation gave it, and the act's path where it runs
    under its labelled limit. Nothing is read again to explain it; a log that cannot be written changes nothing."""
    from .servicectl import append_log
    try:
        append_log(seat.ship.runtime, 'counted-fresh-refused', path=post.limit_name(), reason=label)
    except OSError:
        pass


def compaction_hold(runtime, name, *, published=(), takeover=None) -> str | None:
    """Why this seat's compaction journal holds a refresh, or None, read by compaction's own reader. It holds what
    could start or recover the seat, or publish its messages: a readiness ('ready'), the seat's automatic attestation,
    a claimed or unresolved fresh transition, saved intents not yet published or an unresolved error, and a journal
    that cannot be read. An open compaction request, a reserved handoff, a manual attestation, a disabled or finished
    journal start nothing, so they do not hold. Only the counted explicit act can prove a manual takeover of
    the same readiness. Even that act cannot take over a transition, an unfinished intent or an error. A readiness
    that holds says what it is and what follows (compaction.readiness_hold): armed, waiting for its screen until its
    hold's deadline, refused, or attested and not yet armed."""
    from . import compaction
    try:
        data = compaction.load(runtime, name)
    except ShipError:
        return 'its compaction record cannot be read'
    except OSError:
        return 'its compaction record cannot be read'
    if data is None:
        return None
    if data.get('transition') is not None:
        return 'a compaction fresh start of it is claimed or unresolved'
    if any(intent not in published for intent in data['intents']) or data.get('error') is not None:
        return 'its compaction record holds unfinished work'
    if data.get('ready') is not None or data.get('attestation') is not None:
        if takeover is None or not takeover(data):
            return compaction.readiness_hold(data)  # its state and what follows, never a bare 'ready'
    return None


def _bound_threshold_posts(runtime, seat) -> tuple:
    """For an act bound to its checked handoff (seat.bound_handoff) on the journal's own request where that request is
    the ship's threshold request in the one form (ship_request): the request and that handoff exactly as filed, whose
    publication intents the checks excused as already published (_check). () for any other journal or request, a
    handoff that does not answer it, or a post that cannot be read, which excuses nothing."""
    from . import compaction
    bound = getattr(seat, 'bound_handoff', None)
    try:
        data = compaction.load(runtime, seat.name)
        request = compaction._request(seat.name, data) if data is not None else None
        if not bound or request is None or ship_request(request) != 'threshold':
            return ()
        store = post.Store(runtime)
        filed, handoff = store.get(request.id), store.get(bound)
    except ShipError:
        return ()
    return (filed.to_json(), handoff.to_json()) if handoff.re == request.id else ()


def _disarm_unless_held(seat) -> str | None:
    """Disarm a prepared compaction under the seat's post, but only if, read again under that post, its journal still
    holds nothing (compaction_hold): a journal made ready or claimed since the checks is left exactly as it is, and
    the act is refused. A post busy for the whole wait changed nothing: the busy transition, in its words."""
    from . import compaction, ship_locks
    from .seat import BUSY_WORDS, TransitionBusy
    runtime = seat.ship.runtime
    try:
        with post.admission(runtime, seat.name):
            # The one-form threshold request's own posts are excused here as in the checks; nothing else is.
            if held := compaction_hold(runtime, seat.name, published=_bound_threshold_posts(runtime, seat)):
                return held
            if compaction.path(runtime, seat.name).exists():
                compaction.disarm_locked(seat, 'ordinary lifecycle action; prepare a current handoff',
                                         adopt_successor=True)
    except ship_locks.Busy:
        raise TransitionBusy(BUSY_WORDS.format(seat=seat.name)) from None
    return None


def first_check(service, seat, name, order_id, store, *, acting=None, evidence=None, requested=None, projected=False,
                automatic=False):
    """(handoff, None), or (None, the act's refusal in its own words): the counted act's first check, before its use
    is saved, so no use of its own is excluded. A crew seat's refused down quotes it (Seat._fresh_verdict)."""
    try:
        options = {'acting': acting} if acting is not None else {}
        if automatic:
            options['automatic'] = True
        handoff, why = check(service, seat, order_id, store, evidence=[] if evidence is None else evidence,
                             requested=requested, projected=projected, **options)
    except Exception as error:
        from . import approval_words
        handoff = None
        why = (approval_words.failure(error, 'unknown') if getattr(acting, 'approval', None)
               else f'a check could not be made ({error})')
    if why is not None:
        return None, f'refused: {name}: not started fresh on request {order_id}: {why}; nothing was ended'
    return handoff, None


def _claimed(service, seat, store, desk, name, order_id, reason, *, count=None, acting=None, explicit_start=None,
             requested=None) -> str:
    """The act under its claim (_claimed_act), its shared limit named by its path: 'direct' for the explicit counted
    fresh start (Seat._fresh_with_counted_handoff), 'queued' for the service's refresh request."""
    label = 'direct' if explicit_start is not None else 'queued'
    steps = _Steps()
    token = _STEPS.set(steps)
    outcome = 'error'
    try:
        from . import queued_subscription
        path = getattr(acting, 'request', None) or getattr(service, 'request_path', None)
        with post.limit_label(label), queued_subscription.counted(seat, path, order_id):
            answer = _claimed_act(service, seat, store, desk, name, order_id, reason, count=count, acting=acting,
                                  explicit_start=explicit_start, requested=requested)
        outcome = next((kind for kind in ('refused', 'failed', 'unknown') if answer.startswith(kind + ':')), 'started')
        return answer
    except BaseException as error:
        from .seat import TransitionBusy
        outcome = 'busy' if isinstance(error, TransitionBusy) else 'error'
        raise
    finally:
        _STEPS.reset(token)
        steps.log(service, label, outcome)  # best effort: never changes the answer or the exception


class _Steps:
    """The counted act's own stages, timed on the monotonic clock: fixed labels, counts and seconds only, best effort.

    Inside first_check and recheck, each check's own sections (INNER) are timed apart for each of the two: a section
    runs from its marker (_section) to the next marker or to the end of its stage, so a check that returns early
    closes its last section at the stage's end. Each reached section counts its entries; SIZES are the lengths of the
    check's two inventories as it read them. A marker costs one monotonic read: no IO, no extra pass, nothing shared
    between the two checks or across the notice."""
    STAGES = ('first_check', 'notice', 'recheck', 'start')
    CHECKED = ('first_check', 'recheck')
    INNER = ('intent', 'uses', 'explicit', 'request', 'newest', 'decision', 'record', 'screen', 'attempts', 'hold',
             'input', 'identity')
    SIZES = ('uses', 'attempts')

    def __init__(self):
        self.started, self.seconds = {}, {}
        self.outer = self.inner = self.inner_at = None
        self.inner_seconds, self.inner_counts, self.sizes = {}, {}, {}

    def begin(self, stage):
        self.started.setdefault(stage, time.monotonic())
        if stage in self.CHECKED and stage not in self.seconds:
            self.outer = stage

    def end(self, stage):
        """Once, for a stage that began: its time ends here, before any refusal handling or follow-up notice."""
        now = time.monotonic()
        if stage == self.outer:
            self._close(now)
            self.outer = None
        if stage in self.started and stage not in self.seconds:
            self.seconds[stage] = round(now - self.started[stage], 3)

    def section(self, label):
        """A check's section begins: the one before it ends here. Outside first_check and recheck, nothing."""
        if self.outer is None or label not in self.INNER:
            return
        now = time.monotonic()
        self._close(now)
        self.inner, self.inner_at = label, now
        key = (self.outer, label)
        self.inner_counts[key] = self.inner_counts.get(key, 0) + 1

    def size(self, label, items):
        if self.outer is not None and label in self.SIZES:
            self.sizes[(self.outer, label)] = len(items)

    def _close(self, now):
        if self.inner is not None:
            key = (self.outer, self.inner)
            self.inner_seconds[key] = self.inner_seconds.get(key, 0.0) + (now - self.inner_at)
            self.inner = self.inner_at = None

    def inner_fields(self):
        """{'<stage>_sections': {label: {'n': entries, 's': seconds or 'unknown'}}, '<stage>_sizes': {label: n}} for
        each checked stage that reached a section; a section still open when the act ended reads 'unknown'."""
        fields = {}
        for stage in self.CHECKED:
            sections = {label: {'n': self.inner_counts[(stage, label)],
                                's': (round(self.inner_seconds[(stage, label)], 3)
                                      if (stage, label) in self.inner_seconds
                                      and not (self.outer == stage and self.inner == label) else 'unknown')}
                        for label in self.INNER if (stage, label) in self.inner_counts}
            if sections:
                fields[f'{stage}_sections'] = sections
            sizes = {label: self.sizes[(stage, label)] for label in self.SIZES if (stage, label) in self.sizes}
            if sizes:
                fields[f'{stage}_sizes'] = sizes
        return fields

    def log(self, service, label, outcome):
        """One line, best effort: the runtime's lookup, the import and the write are all inside the guard, and a
        service with no runtime writes nothing."""
        try:
            runtime = getattr(service, 'runtime', None)
            if runtime is None:
                return
            from .servicectl import append_log
            append_log(runtime, 'counted-fresh-steps', path=label, outcome=outcome,
                       **{f'{stage}_s': self.seconds.get(stage, 'unknown' if stage in self.started else 'unreached')
                          for stage in self.STAGES}, **self.inner_fields())
        except Exception:
            pass  # a log that cannot be written changes nothing


_STEPS = ContextVar('counted_fresh_steps', default=None)


def _begin(stage):
    if (steps := _STEPS.get()) is not None:
        steps.begin(stage)


def _end(stage):
    if (steps := _STEPS.get()) is not None:
        steps.end(stage)


def _section(label):
    """A timed section of a check begins (_Steps.section); best effort, it never raises."""
    try:
        if (steps := _STEPS.get()) is not None:
            steps.section(label)
    except Exception:
        pass


def _size(label, items):
    try:
        if (steps := _STEPS.get()) is not None:
            steps.size(label, items)
    except Exception:
        pass


def _approved_unspent(seat, target) -> bool:
    """An approved refusal is unspent only before retirement, with the target kept from admission still running.

    That target is the launch read at admission, kept in memory, and it includes the process start. The shared
    compaction key stays pane, pid, at and harness. A retiring or retired proof, an attempt already begun, a
    launch that is gone or whose pane, pid, at or harness differs, a start that is missing, different or
    unreadable, or any failure to read the launch, is spent.
    """
    from . import compaction
    from .seat import process_alive
    try:
        proof = getattr(seat, '_end_proof', None)
        if isinstance(proof, dict) and (proof.get('retiring') or proof.get('retired')):
            return False
        if getattr(seat, '_retirement_attempted', False):
            return False
        if not isinstance(target, dict):
            return False
        start = target.get('start')
        if not isinstance(start, str) or not start:
            return False
        old = seat.launched()
        if old is None or not seat.is_up:
            return False
        admitted = {key: target.get(key) for key in ('pane', 'pid', 'at', 'harness')}
        if compaction.key_for(old) != admitted or old.start != start:
            return False
        return bool(process_alive(old.pid, start))
    except Exception:
        return False


def _claimed_act(service, seat, store, desk, name, order_id, reason, *, count=None, acting=None,
                 explicit_start=None, requested=None) -> str:
    """The act under its claim: every check, the one use, the notice, every check again, then the start.

    The notices go to the desk, never to the old conversation of the seat being started: where that seat is the desk
    itself, they are kept in the use record (its status line shows them) and staged into the fresh desk's opening.
    ``count`` is set where the ship asked by itself, after that many compactions."""
    from . import approval_words
    approved_act = bool(getattr(acting, 'approval', None))
    requested = requested if reason == 'requested' else None
    words = given(reason, count, **({key: requested[key] for key in ('issuer', 'report')} if requested else {}))
    if reason == 'requested':
        # The ship's own start on a systems request, checked under the claim before anything is saved or told.
        problem = ('it was filed without its issuer and report' if requested is None
                   else _requested_problem(seat, store, order_id, requested))
        if problem is not None:
            return f'refused: {name}: not started fresh on request {order_id}: {problem}; nothing was ended'
    issuer = requested['issuer'] if requested else None
    automatic = count is not None
    own = name == desk  # the desk's own start: no post to its old conversation, whose watch would print it
    from . import compaction, relaunch_intent
    from .seat import TransitionBusy, process_alive
    evidence = []
    options = {'acting': acting} if acting is not None else {}  # the recheck below takes the same act
    _begin('first_check')
    # The ship's own act on the count it asked for by itself, with no other act or systems request: the one route on
    # which a person's seat's earlier launches' own unfinished background work may be set aside (check).
    counted_options = {'automatic': True} if automatic and acting is None and requested is None else {}
    handoff, refused = first_check(service, seat, name, order_id, store, acting=acting, evidence=evidence,
                                   requested=requested, **counted_options)
    _end('first_check')
    if refused is not None:
        return refused
    _begin('notice')  # the use record and the notice before the stop
    try:
        admitted = seat.launched()  # one reading: the compaction key and, for an approval, its process start
        launch = compaction.key_for(admitted)
        start = post.now()  # the start every notice of this refresh reports
        remote_input = []
        if evidence:
            earlier, later = evidence[0][-1]
            if getattr(acting, 'self_release', False):
                remote_input = ['untimed']
            else:
                remote_input = [position for position, rows in (('before', earlier), ('after', later)) if rows]
        use = dict(version=1, seat=name, order=order_id, handoff=handoff.id, phase='starting',
                   at=start.isoformat(), launch=launch, why=reason, count=count,
                   notices=[before_line(name, handoff.id, at=start, order_id=order_id, count=count,
                                        remote_input=remote_input)])
        if issuer is not None:  # the actor and the issuer, both named, with the report it answered
            use.update(actor=post.SHIP, issuer=issuer, report=requested['report'])
            use['notices'][0] += f' The ship acts on it: {words}.'
        approval = getattr(acting, 'approval', None)
        approved_target = None
        if isinstance(approval, str) and approval:
            use['approval'] = approval
            # In memory for this act alone. The use record keeps the shared compaction key, which has no start.
            if isinstance(launch, dict):
                approved_target = dict(launch, start=admitted.start)
        if remote_input:
            use['remote_input'] = remote_input
        if getattr(acting, 'posted_reply', False):
            use['posted_reply'] = True
        _save(service.runtime, use)  # one use, saved before the notice and the stop
        if getattr(acting, 'posted_reply', False):
            acting.starting_use = dict(use)
        from . import refresh_attempts
        try:  # the counted attempt that carried this act is started from here
            refresh_attempts.started(service.runtime, getattr(acting, 'request', None))
        except Exception:
            pass
    except Exception as error:
        _end('notice')
        if approved_act:
            return f'refused: {name}: {approval_words.words("save")}'
        return (f'refused: {name}: not started fresh on request {order_id}: the record of this fresh start could not '
                f'be saved ({error}); nothing was ended')
    # Keep the use before the notice so a cut-short start cannot be replayed. Only a proved pre-stop refusal of
    # an explicit fresh can release it without spending it.
    used_up = (f'handoff {handoff.id} was not used' if explicit_start is not None else
               f'request {order_id} cannot be used again')
    earlier_steps = 'Earlier steps of this act may already have taken effect.'

    def tell(text):
        """A notice to the desk; for the desk's own start, the use record keeps it for its status line instead."""
        if own:
            use['notices'] = [*use['notices'], text]
            try:
                _save(service.runtime, use)
            except Exception:
                pass  # the act's own answer still says it
        elif desk is not None:
            _tell(store, desk, text)
        if issuer is not None and issuer != desk:
            _tell(store, issuer, text)

    def settled(why):
        """Record the refusal; the words that say so when it could not be recorded, or ''."""
        if explicit_start is not None:
            approved = isinstance(use.get('approval'), str) and bool(use.get('approval'))
            # A refused explicit fresh that is not an approved act never used its handoff. An approved act is
            # unspent only while the target kept from admission, start included, is still that process and
            # retirement has not been attempted.
            use['unspent'] = _approved_unspent(seat, approved_target) if approved else True
        try:
            _save(service.runtime, {**use, 'phase': 'refused', 'state': why})
        except Exception as error:
            if approved_act:
                return approval_words.words('save')
            return f'Its refusal could not be recorded ({error}), so its record still reads as starting.'
        use.update(phase='refused', state=why)  # so a notice the use record keeps saves this phase, never 'starting'
        return ''

    def not_started(why, *, earlier=False):
        extra = ' '.join(filter(None, [earlier_steps if earlier else '', settled(why)]))
        from .auto_refresh import last_allowed
        recorded = automatic and use['phase'] == 'refused'
        final = last_allowed(service.runtime, name, order_id) if recorded else None
        statement = (f'Handoff {handoff.id} was not used.' if explicit_start is not None else
                     f'Request {order_id} ({words}) cannot be used again.')
        tell(f'{stayed_line(name, why, automatic=recorded, final=final)} {statement}'
             + (f' {extra}' if extra else ''))
        return (f'refused: {name}: not started fresh on request {order_id}: {why}; nothing was ended; {used_up}'
                + (f'. {extra}' if extra else ''))
    try:
        if not own and desk is not None:
            store.new('report', post.SHIP, desk, use['notices'][0])
        if issuer is not None and issuer != desk:
            store.new('report', post.SHIP, issuer, use['notices'][0])
    except Exception as error:
        _end('notice')
        unsaved = settled('the notice could not be posted')
        if approved_act:
            return f'refused: {name}: {approval_words.words("notice")} {unsaved}'.rstrip()
        return (f'refused: {name}: the notice before its fresh start could not be posted ({error}); nothing was ended; '
                f'{used_up}' + (f'. {unsaved}' if unsaved else ''))
    _end('notice')
    _begin('recheck')
    rechecked = []
    restart_used = []  # the final admission's own word that it read a machine restart's settled notice (_check)
    try:
        _, why = check(service, seat, order_id, store, own=order_id, evidence=rechecked, requested=requested, **options,
                       **counted_options, settled=restart_used)
    except Exception as error:
        why = approval_words.failure(error, 'unknown') if approved_act else f'a check could not be made ({error})'
    _end('recheck')
    if why is None and issuer is not None:
        why = _requested_problem(seat, store, order_id, requested)  # its issuer and report again, at the commit
    if why is not None:
        return not_started(why)
    if rechecked != evidence:
        return not_started(approval_words.words('remote') if approved_act else
                           'its Remote Control evidence changed while its fresh start was being prepared')
    seat.bound_handoff = handoff.id
    # A counted start: its delivery hold is not ended when the start returns, but here, once its use is saved done.
    seat.counted_start = True
    from . import delivery_hold
    old_launch = delivery_hold.launch(service.runtime, name)  # the launch this start ends, as delivery reads it
    if own:  # the fresh desk finds both lines in its opening; the second is true wherever that opening is read
        seat.staged_notices = (use['notices'][0], started_unconfirmed(name, start, remote_input=remote_input))
    _begin('start')
    try:
        if explicit_start is not None:
            # The transition boundary: its own admission alone may take the one floor (post.final_reserve).
            with post.final_reserve(seat.ship.runtime, name, FINAL_RESERVE):
                proof = explicit_start()  # the ordinary fresh path owns its intent, final check, retirement and start
        elif getattr(acting, 'posted_reply', False):
            # Reuse explicit fresh's final counted admission and its hold takeover
            # after retirement. No second claim, use, or notice for this refresh.
            with relaunch_intent.section(service, seat, 'refresh', resume=False, counted_successor=True):
                with seat._input_proved('fresh'), post.final_reserve(seat.ship.runtime, name, FINAL_RESERVE):
                    seat._end_proof.update(order=order_id, handoff=handoff.id, acting=acting)
                    proof = seat._fresh()
        else:
            if held := _disarm_unless_held(seat):  # every check has passed: a prepared compaction no longer starts it
                _end('start')
                return not_started(f'it is held: {held}')
            with relaunch_intent.section(service, seat, 'refresh', resume=False):
                with post.final_reserve(seat.ship.runtime, name, FINAL_RESERVE):
                    proof = seat._fresh()
        _end('start')
    except TransitionBusy as error:  # its post was busy for the whole wait before anything was ended
        _end('start')
        if explicit_start is not None and not getattr(acting, 'posted_reply', False):
            settled('its post was busy for the whole wait')
            raise
        from .seat import BUSY_WORDS
        detail = '' if str(error) == BUSY_WORDS.format(seat=name) else f' ({error})'  # never the busy words twice
        return not_started(f'its post was busy for the whole wait{detail}', earlier=True)
    except Exception as error:
        _end('start')
        try:  # the old launch still running proves that nothing was ended
            approved = explicit_start is not None and isinstance(use.get('approval'), str) and bool(use.get('approval'))
            if approved:
                # Not-ended is not itself intact. Uncertainty after retirement was attempted is spent.
                # The same admitted target, start included, as the settled refusal.
                intact = _approved_unspent(seat, approved_target)
            else:
                old = seat.launched()
                intact = (old is not None and compaction.key_for(old) == launch and seat.is_up
                          and process_alive(old.pid, old.start))
                if explicit_start is not None:
                    proof_state = seat._end_proof
                    intact = not proof_state['ended'] or not proof_state.get('retired') and intact
        except Exception:
            intact = False
        detail = approval_words.failure(error, 'preflight', seat) if approved else str(error)
        if intact:
            return not_started(f'its start was refused before the stop ({detail})', earlier=True)
        if approved:
            detail = approval_words.words('after-stop')
        state = _state(seat, store, handoff)
        try:
            _save(service.runtime, {**use, 'phase': 'failed', 'state': state})
            use.update(phase='failed', state=state)  # so a notice the use record keeps saves this phase, never 'starting'
        except Exception:
            with post.shared_limit(POST_LIMIT):
                tell(f'{unknown_line(name, start, post.now())} (request {order_id}, {words})')
            return (f'unknown: {name}: its fresh start on request {order_id} failed after it began ({detail}), and '
                    f'that could not be saved, so its result is unknown. {state}')
        with post.shared_limit(POST_LIMIT):  # best effort, and never longer than the act's own limit
            tell(f'{failed_line(name, f"{detail}. {state}", start, post.now())} (request {order_id}, {words})')
        return f'failed: {name}: its fresh start on request {order_id} failed after it began: {detail}. {state}'
    finally:
        seat.bound_handoff = None
        seat.staged_notices = ()
        seat.counted_start = False
    first = (proof or '').splitlines()[0] if (proof or '').strip() else 'the start gave no proof line'
    after = started_unconfirmed(name, start, post.now(), remote_input=remote_input)
    restart = restart_used[-1].words if restart_used else None  # the final admission read the settled notice
    if restart:
        after = f'{after} It went ahead on {restart}.'
    use['notices'] = [*use['notices'], after]
    try:
        _save(service.runtime, {**use, 'phase': 'done'})
    except Exception:
        pass  # a later launch, now up, settles the use by the records
    else:
        # Succeeded and saved done: its own delivery hold ends now, on the same proof every route reads (its use done
        # read again from its record), so that the successor's deliveries go on at once.
        delivery_hold.settle_success(service.runtime, name, request=order_id, handoff=handoff.id,
                                     old_launch=old_launch, counted=True)
    if not own and desk is not None:
        with post.shared_limit(POST_LIMIT):  # best effort, and never longer than the act's own limit
            named = f' Handoff {handoff.id}.' if explicit_start is not None else ''
            _tell(store, desk, f'{after} (request {order_id}, {words}){named} {first}')
    if issuer is not None and issuer != desk:
        with post.shared_limit(POST_LIMIT):
            _tell(store, issuer, f'{after} (request {order_id}, {words}) {first}')
    from .end_proof import on_handoff  # the hand fresh start's own words for going ahead on a counting handoff
    return (f'{started_line(name, order_id)}\n{proof or ""}'.rstrip() + f'\n{name}: {on_handoff(handoff.id)}'
            + (f'\n{name}: it went ahead on {restart}.' if restart else ''))


def _state(seat, store, handoff) -> str:
    """The seat's state after a failed start, in words that never raise and name no unproved next step."""
    from . import trusted_files
    unknown = 'Its state cannot be read. Do not start it until its state has been checked.'
    try:
        launched, up = seat.launched(), seat.is_up
        if up and launched is not None:
            return f'A program runs in {launched.pane}. Read qd watch {seat.name} before any other step.'
        if launched is None and not (seat.trusted / trusted_files.RECORD).exists():
            # The new window opens only after the record pin goes (Seat._up): with neither a launch nor a pin, a
            # program may run in a window no record names, so it is not proved down.
            return unknown
        kept = ' Its handoff is still open.' if store.is_open(handoff) else ''
        return ('It is down. Do not start it until its state has been checked: a plain qd up or qd restart may bring '
                f'back its old conversation.{kept}')
    except Exception:
        return unknown


def _tell(store, desk, text):
    try:
        store.new('report', post.SHIP, desk, text)
    except Exception:
        pass  # the status line still shows the result
