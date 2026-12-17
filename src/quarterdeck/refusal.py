"""A crew seat whose provider refused its conversation starts fresh, once, without the refused message.

The refusal is read from the seat's own record, in the one native form its adapter classifies as a
refusal (law: record-first); an allowance wall, any other error or an unknown reading is never one.
A provider that refused one turn has not refused the conversation: the record has shown both a conversation
that took its next turn and one that refused every later turn, and the refused row alone cannot tell them
apart. So a refused turn is ``noted``: its message is withheld and its sender told as below, and the seat is
neither held nor started fresh; the conversation goes on with its next message. The adapter reads a second
refused turn in a row, with no turn completed normally between, as the refused conversation.
The refused message is the single ship message the refused turn took. It stays open and unchanged in
the store, its sender is told, and it is never typed into the seat again: not by a tick, not at a
launch and not by a resend. Every other open message is carried by the ordinary fresh start (law:
context-is-cache). What cannot be proved is held where the status line shows it, never guessed.

``runtime/trusted/<seat>/refusal.json`` keeps one event per refused turn, written before any notice or
relaunch, so a service that dies mid-way neither repeats a fresh start nor loses the quarantine.
A separately proved settlement ends a historical hold while keeping its original event.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from . import trusted_files
from . import durable, harness, input_receipt, lifecycle, post, provenance, record_owner, recovery
from . import relaunch_intent, resting_failover, ship_locks, start_attempt, trusted_cache
from .harness import claude_opening
from .seat import TransitionBusy
from .ship import ShipError
from .tmux import TmuxError
from .turn_failure import REFUSAL, TURN_REFUSAL, current, describe

if TYPE_CHECKING:
    from .harness.types import TurnFailure
    from .seat import Seat
    from .service import Service

FILE = 'refusal.json'
FORMAT = 1
NOTED = 'noted'  # a refused turn, withheld and told, never started fresh: never a refusal of the conversation
SETTLED = 'settled'
STAGES = ('claimed', 'launched', 'held', NOTED, SETTLED)
FRESH_STEP = 'refusal fresh start'


class JournalError(ValueError):
    pass


def path(runtime: Path, seat: str) -> Path:
    return trusted_files.path(runtime, seat, FILE)


def load(runtime: Path, seat: str) -> list[dict]:
    """The seat's refusal events; an unreadable or unfamiliar journal raises and holds."""
    try:
        text = path(runtime, seat).read_text()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError) as error:
        raise JournalError(f'refusal journal unreadable: {error}') from None
    try:
        data = json.loads(text)
        if data.get('format') != FORMAT or data.get('seat') != seat or not isinstance(data.get('events'), list):
            raise JournalError('refusal journal of an unknown format')
        _validate_journal(data['events'])
        return data['events']
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        raise JournalError(f'refusal journal unreadable: {error}') from None


def validate(event: dict) -> None:
    if (not isinstance(event, dict) or event.get('stage') not in STAGES
            or not isinstance(event.get('launch'), dict) or not isinstance(event.get('turn'), (str, type(None)))
            or not isinstance(event.get('quarantined'), list) or not isinstance(event.get('notices'), list)
            or not all(isinstance(q, dict) and isinstance(q.get('message'), str) for q in event['quarantined'])
            or not all(isinstance(n, dict) and isinstance(n.get('id'), str) and isinstance(n.get('at'), str)
                       for n in event['notices'])):
        raise JournalError('malformed refusal event')


def _time(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError('a refusal settlement time needs an offset')
    return at


def _held_key(event: dict) -> tuple:
    launch = event['launch']
    return launch.get('pane'), launch.get('pid'), launch.get('at'), event.get('record'), event['turn']


def _bound_hold(event: dict) -> datetime:
    pane, pid, at, record, turn = _held_key(event)
    if (event['launch'].keys() != {'pane', 'pid', 'at'}
            or not isinstance(pane, str) or re.fullmatch(r'%[0-9]+', pane) is None
            or type(pid) is not int or pid <= 0
            or not isinstance(record, str) or not Path(record).is_absolute()):
        raise ValueError('refusal hold lacks its launch and record')
    launched = _time(at)
    if turn is not None and _time(turn) < launched:
        raise ValueError('refusal turn precedes its launch')
    return launched


def _validate_journal(events: list[dict]) -> None:
    holds, settled = {}, set()
    for event in events:
        validate(event)
        if event['stage'] == 'held':
            key = _held_key(event)
            # Legacy holds with incomplete bindings still hold. They cannot have a settlement.
            if all(isinstance(item, (str, int, type(None))) for item in key):
                if key in settled:
                    raise JournalError('a settled refusal hold was recorded again')
                holds[key] = holds.get(key, 0) + 1
        elif event['stage'] == SETTLED:
            launched = _bound_hold(event)
            key = _held_key(event)
            later = event['later']
            if (event.keys() != {'stage', 'launch', 'record', 'turn', 'quarantined', 'notices', 'later'}
                    or event['quarantined'] or event['notices']
                    or later.keys() != {'at', 'record', 'harness', 'started', 'ended', 'before'}
                    or not isinstance(later['record'], str) or not Path(later['record']).is_absolute()
                    or later['harness'] not in harness.NAMES
                    or not launched < _time(later['at']) < _time(later['started']) <= _time(later['ended'])
                    or later['before'] is not None and _time(later['ended']) >= _time(later['before'])
                    or event['turn'] is not None and _time(event['turn']) >= _time(later['at'])
                    or holds.get(key) != 1 or key in settled):
                raise JournalError('unbound or duplicate refusal settlement')
            settled.add(key)


def held_events(events: list[dict]) -> list[dict]:
    settled = [_held_key(event) for event in events if event['stage'] == SETTLED]
    return [event for event in events if event['stage'] == 'held' and _held_key(event) not in settled]


def _same_record(named, record: Path) -> bool:
    """Whether a journal event's record is ``record``, by its path as written or as it is found now."""
    if not isinstance(named, str) or not named:
        return False
    if Path(named) == Path(record):
        return True
    from .record_location import resolve
    try:
        return resolve(Path(named)) == resolve(Path(record))
    except (OSError, ValueError):
        return False


def resume_hold(seat: Seat, record: Path) -> str | None:
    """Why no launch may continue the conversation in ``record``: its provider refused that conversation, or whether it
    did cannot be told. None only where the journal and the record both show no refusal of it that still stands. The
    words are a resume_target.HoldReason, whose kind says which: a proved refusal, an unreadable refusal journal or an
    unreadable record. Each holds every resume; only a proved refusal names qd fresh as its way on.

    Read only, and the same reading for every route that would resume: a restart, a down seat's qd up, the tmux
    server's recovery, a move at a limit to a pool of the same program and the finish of a relaunch intent. A refused
    turn (``noted``) never refused the conversation and holds nothing; a ``settled`` hold no longer holds. A refusal of
    another conversation of the same seat does not hold this one: the check works from the record's identity, never
    from a time alone. Nothing here starts anything: the seat stays as it is, and ``qd fresh`` is the explicit act
    that begins a new conversation, carrying the journal's quarantine (law: context-is-cache)."""
    from .harness.resume_target import (HoldReason, JOURNAL_UNREADABLE, PROVIDER_REFUSAL,
                                        RECORD_UNREADABLE)
    name = seat.name
    tail = f'; its conversation is not resumed, and qd fresh {name} starts a new one'
    # Not a refusal: what was not read holds the resume, and the next try reads it again.
    unread = '; its conversation is not resumed until it reads, and the next try reads it again'
    try:
        events = load(seat.ship.runtime, name)
    except JournalError as error:
        return HoldReason(f'{name}: its refusal journal could not be read ({error}){unread}', JOURNAL_UNREADABLE)
    settled = [event for event in events if event['stage'] == SETTLED]
    standing = [event for event in conversations(events)
                if not (event['stage'] == 'held' and _held_key(event) in {_held_key(s) for s in settled})]
    for event in standing:
        if _same_record(event.get('record'), record):
            words = {'claimed': 'its automatic fresh start is claimed', 'launched': 'it was started fresh since',
                     'held': 'its refusal is held'}[event['stage']]
            return HoldReason(f'{name}: its provider refused this conversation ({words}){tail}', PROVIDER_REFUSAL)
    from . import record_follow
    from .harness.record_file import PastBound
    from .record_location import resolve
    if not os.path.lexists(resolve(Path(record))):
        return None  # no conversation there to continue: the resume's own proof refuses it, in its own words
    try:
        state = record_follow.state(seat, record)
    except PastBound:
        # Past its reader's bound the record is read by no reader of the ship, the refusal step's included, and its
        # resume rests on the bounded identity read alone (resume_target.identify). The journal above is then the
        # whole reading; the size rule, not this check, is what starts such a conversation fresh.
        return None
    except (OSError, ValueError, UnicodeError, ShipError):
        return HoldReason(f'{name}: its record could not be read, so whether this conversation was refused cannot be '
                          f'told{unread}', RECORD_UNREADABLE)
    failure = getattr(state, 'failure', None)
    if failure is None or failure.kind != REFUSAL:
        return None
    turn = failure.at.isoformat() if failure.at else None
    if any(_same_record(event['record'], record) and event['turn'] == turn for event in settled):
        return None  # this very refusal's hold was settled by a later completed turn
    return HoldReason(f'{name}: its record ends in a refusal of its conversation ({describe(failure)}){tail}',
                      PROVIDER_REFUSAL)


def save(runtime: Path, seat: str, events: list[dict]) -> None:
    _validate_journal(events)
    target = path(runtime, seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    # law: context-is-cache -- retain the quarantine/claim so refused text is not typed again.
    durable._replace_law_record(target, json.dumps({'format': FORMAT, 'seat': seat, 'events': events}, indent=2) + '\n')


def conversations(events: list[dict]) -> list[dict]:
    """The events of refused conversations. A noted event is one refused turn: it keeps its quarantine and its
    notice, but it never reads as a refusal of the conversation, and so never holds a seat."""
    return [event for event in events if event['stage'] not in (NOTED, SETTLED)]


def excluded(runtime: Path, seat: str) -> frozenset[str]:
    """Message ids never typed into this seat again (law: one-door). Read-only; an unreadable journal raises.

    A claim keeps its quarantine when it is later held: its sender has been told it will not be typed again.
    """
    return frozenset(q['message'] for event in load(runtime, seat) for q in event['quarantined'])


WITHHELD = 'withheld: refused by the provider · sender told'
NOT_TOLD = 'withheld: refused by the provider · its sender is not a seat and was not told'
UNTOLD = 'withheld: refused by the provider · its sender was not told'


def withheld_words(told: bool, seat: bool | None = None) -> str:
    """What a refused message's stub says of its sender, true in every case: told only where the event holds its
    notice; else not a seat where its sender is none, and plainly not told where it is a seat or that is unknown."""
    if told:
        return WITHHELD
    return NOT_TOLD if seat is False else UNTOLD


def stub(message: post.Message, told: bool = True, seat: bool | None = None) -> str:
    """The refused message as a notice for its addressee: no subject and no body (law: context-is-cache)."""
    return f"qd > {message.kind} from {message.sender} · {message.short} · {withheld_words(told, seat)}"


def told(runtime: Path, seat: str) -> frozenset[str]:
    """The refused messages whose sender was given a notice, as the journal holds them. Read-only; an unreadable
    journal raises."""
    return frozenset(n['message'] for event in load(runtime, seat) for n in event['notices'])


def sender_seat(ship, sender: str) -> bool:
    """Whether a refused message's sender is a seat that can be told: one of this ship's, or a seat of another ship
    of the fleet by its address, told through the fleet post as the same file (law: post-is-files). 'ship' and any
    other name are no seat."""
    if sender in ship.seats:
        return True
    from .fleet import peers
    from .fleet_post import address
    here = ship.folder.name
    try:
        seat, name = address(sender, here)
    except ShipError:
        return False
    if name == here:
        return False
    other = peers(ship).get(name)
    return other is not None and seat in other.seats


def launch_key(seat: Seat) -> dict | None:
    return _launch_key(seat.launched())


def _launch_key(launched) -> dict | None:
    return {'pane': launched.pane, 'pid': launched.pid, 'at': launched.at} if launched else None


def _event_for(events: list[dict], launch: dict, failure: TurnFailure) -> dict | None:
    turn = failure.at.isoformat() if failure.at else None
    return next((e for e in events if e['launch'] == launch and e['turn'] == turn), None)


def state_note(seat: Seat) -> str:
    """What the ship does about the current refusal, for the door's reason and the status line."""
    if seat.session.human:
        return 'a human session: the desk starts it fresh'
    try:
        events = load(seat.ship.runtime, seat.name)
    except JournalError as error:
        return f'{error}; no automatic fresh'
    failure, launch = current(seat), launch_key(seat)
    # A noted event is one refused turn, never a claim of the conversation's fresh start; it still keeps the step
    # from handling the same turn twice (step's own lookup), so it is named here as what it is.
    event = _event_for(conversations(events), launch, failure) if failure and launch else None
    if event is None:
        if failure and launch and _event_for(events, launch, failure) is not None:
            return (f'this turn was noted as one refused turn, so no automatic fresh start follows it; '
                    f'inspect, then qd fresh {seat.name}')
        return 'automatic fresh pending'
    if event['stage'] == 'held' and not event['quarantined']:
        return (f"held: {event['reason']}; the refused message is not identified and must be kept out by hand "
                f"before any qd fresh {seat.name}")
    if event['stage'] == 'held':
        return f"held: {event['reason']}; the refused message is withheld; inspect, then qd fresh {seat.name}"
    return 'automatic fresh claimed; waiting for the relaunch'


def turn_hold(seat: Seat, failure: TurnFailure) -> str | None:
    """Why the door holds after a refused turn: only until its event is in the journal, so the message that turn
    took is withheld before the conversation takes the next. A person's seat, which the service does not step,
    is never held for one."""
    if seat.session.human:
        return None
    launch = launch_key(seat)
    try:
        events = load(seat.ship.runtime, seat.name)
    except JournalError as error:
        return f'{error}; the refused message cannot be withheld'
    if launch is None or _event_for(events, launch, failure) is None:
        return 'withholding the refused message before the next'
    return None


def culprit(seat: Seat, failure: TurnFailure, launch: dict, store: post.Store,
            attempts: post.Attempts, record: Path | None = None) -> tuple[post.Message | None, str | None]:
    """The one ship message the refused turn took, or why it cannot be named without guessing. Each message is read
    in the forms the receipt reads it in, from the seat's record."""
    if not failure.inputs:
        return None, 'the refused turn names no input'
    mine = [a for a in attempts.all() if a.seat == seat.name and a.launched_at == launch['at'] and a.pane is not None]
    named = set()
    for item in failure.inputs:
        found = set()
        for attempt in mine:
            try:
                message = store.get(attempt.message)
            except ShipError:
                continue
            forms, ignoring = input_receipt.read_forms(getattr(seat, 'harness', None), record,
                                                       post.delivered_forms(message), attempt.receipt_since)
            if (item.at is not None and item.at >= attempt.receipt_since
                    and input_receipt.same_input(item.text, forms, ignoring)):
                found.add(message.id)
        if len(found) != 1:
            return None, ('an input of the refused turn is not one message the door typed on this launch'
                          if not found else 'an input of the refused turn matches several messages')
        named |= found
    if len(named) != 1:
        return None, f'the refused turn took {len(named)} messages; the refused one is not guessed'
    return store.get(named.pop()), None


def _after_auto_fresh(events: list[dict], launch: dict, state) -> bool:
    """This launch is the successor of an automatic fresh and has not yet completed a turn normally."""
    return (any(e['stage'] == 'launched' and e.get('successor') == launch['at'] for e in events)
            and not any(t.failure is None for t in state.completed_turns))


def notice(event: dict, entry: dict, seat: str, runtime: Path | None = None) -> post.Message:
    if event['stage'] == 'noted':  # a stage that never changes, so its words never do
        body = (f"{seat}'s provider refused the turn that took your {entry['kind']} "
                f"{post.short_of(entry['message'])} ({event['code'] or 'refusal'}, {event['turn'] or 'time unknown'}). "
                f"{seat} is still up in its conversation, and its next message is the test: a second refusal in a "
                f"row would start it fresh. The ship will not type your {entry['kind']} to {seat} again. It stays "
                f"open: send a reworded message, or close it.")
    else:
        body = (f"{seat}'s provider refused its conversation at your {entry['kind']} {post.short_of(entry['message'])} "
                f"({event['code'] or 'refusal'}, {event['turn'] or 'time unknown'}). The ship will not type it to {seat} "
                f"again: a fresh start of {seat} carries only a notice of it. It stays open: send a reworded message, "
                f"or close it.")  # the same words at every stage, so a republication matches the published notice
    record = next(n for n in event['notices'] if n['message'] == entry['message'])
    sender, to = post.SHIP, entry['sender']
    if runtime is not None:  # a seat of another ship is told as the fleet post carries it: the wire form
        from .fleet_post import wire_parties
        sender, to = wire_parties(runtime, sender, to)
    return post.Message(record['id'], 'report', sender, to, datetime.fromisoformat(record['at']), body,
                        re=entry['message'])


def _publish(store: post.Store, message: post.Message) -> None:
    """Publish the fixed intent once; an existing identical file is the earlier publication."""
    target = store.dir / f'{message.id}.json'
    if target.exists():
        if post.Message.from_json(target.read_text()) != message:
            raise ShipError(f'{message.id}: refusal notice conflicts with an immutable post')
        return
    store.write(message)


@resting_failover.reading_pass()
def run(service: Service) -> None:
    """Each seat's step on its own: a seat's refusal failure (its journal, a notice, its files) is logged once
    while it stands, and never stops the next seat."""
    logged = service.__dict__.setdefault('refusal_errors', {})
    for seat in service.resolved_seats():
        if seat.session.human:
            continue  # a human's own seats stay with the desk
        try:
            step(service, seat)
        except (JournalError, ShipError, OSError) as error:  # anything else is a fault for the tick, as before
            text = str(error)
            busy = isinstance(error, ship_locks.Busy)
            key = (busy, text)
            if logged.get(seat.name) != key:
                logged[seat.name] = key
                if busy:
                    service.log('skipped', step='refusals', seat=seat.name, reason=text)
                else:
                    service.log('error', step='refusals', seat=seat.name, error=text)
            continue
        logged.pop(seat.name, None)


def _ended(seat: Seat, launch: dict) -> bool:
    """Use a missing process or the retained retirement of this exact start."""
    try:
        os.kill(launch['pid'], 0)
    except ProcessLookupError:
        return True
    except OverflowError:
        return False
    except PermissionError:
        pass  # the PID exists, but can still have been reused after a proved retirement

    matching = []
    for attempt in start_attempt.every(seat.trusted):
        made = attempt.decision()
        if made is None or made['word'] != start_attempt.GO or any(made[k] != launch[k] for k in launch):
            continue
        matching.append((attempt, made))
    if len(matching) != 1:
        return False
    attempt, made = matching[0]
    retired = attempt.retired()
    return (retired is not None and retired['attempt'] == attempt.id
            and tuple(retired['identity']) == start_attempt.identity_of(made))


def _completion(seat: Seat, join: dict, when: datetime, before: datetime | None) -> dict | None:
    """Find an explicit successful completion inside this owned record's launch interval."""
    from . import record_location
    from .harness.base import record_fingerprint

    record = Path(join['record'])
    if join.get('harness') not in harness.NAMES or record_owner.lookup_reader(seat, record) != join['harness']:
        return None
    reader = harness.get(join['harness'])
    source = record_location.resolve(record)
    stamp = record_fingerprint(source)
    state = reader.state(source)
    if stamp != record_fingerprint(source):
        return None
    for turn in reversed(state.completed_turns):
        if (turn.timed and turn.failure is None and turn.started is not None and turn.ended is not None
                and when < turn.started <= turn.ended and (before is None or turn.ended < before)
                and turn.successful is True):
            return dict(at=join['at'], record=str(record), harness=join['harness'], started=turn.started.isoformat(),
                        ended=turn.ended.isoformat(), before=before.isoformat() if before is not None else None)
    return None


def _later_completion(seat: Seat, launched, joins: dict[datetime, list[dict]],
                      after: datetime) -> dict | None:
    """Walk separately joined launch intervals, including a current launch that has yet to join."""
    current = launched.when if launched is not None else None
    if current is not None:
        if max(joins) > current:
            return None  # the retained history and the current launch disagree
        joins.setdefault(current, [])
    before = None
    for when in sorted(joins, reverse=True):
        if when <= after:
            break
        entries = joins[when]
        if len(entries) == 1:
            [join] = entries
            if (when != current or (seat.lookup_record() == Path(join['record'])
                                    and claude_opening.same_launch(
                                        provenance.launch_event(Path(join['record']), launched), join))):
                try:
                    if completion := _completion(seat, join, when, before):
                        return completion
                except (OSError, ValueError, TypeError, KeyError):
                    pass  # a different independently proved interval may still have a completion
        elif when != current:
            return None  # an ambiguous intervening join cannot bound an older witness
        before = when
    return None


def _settle_held(service: Service, seat: Seat, events: list[dict], launch: dict | None) -> None:
    holds = held_events(events)
    if not holds or all(event['launch'] == launch for event in holds):
        return
    try:
        with lifecycle.claim(service.runtime, seat.name):
            launched = seat.launched()
            if launch != _launch_key(launched):
                return
            registry = seat.trusted / trusted_files.LAUNCHES
            stamp = trusted_cache.stamp(registry)
            joins = {}
            for join in record_owner.events(registry):
                at = _time(join['at'])
                same_time = joins.setdefault(at, [])
                if join not in same_time:
                    same_time.append(join)
            if not joins:
                return
            latest = max(joins)
            stale = []
            for event in holds:
                if event['launch'] == launch:
                    continue
                try:
                    at = _bound_hold(event)
                except (TypeError, ValueError):
                    continue
                previous = joins.get(at, ())
                after = at if event['turn'] is None else _time(event['turn'])
                if (after < latest and len(previous) == 1 and previous[0]['record'] == event['record']
                        and _ended(seat, event['launch'])):
                    stale.append((after, event))
            if not stale:
                return
            later = _later_completion(seat, launched, joins, min(after for after, _ in stale))
            if later is None or seat.launched() != launched or stamp != trusted_cache.stamp(registry):
                return
            successor = _time(later['at'])
            settlements = [dict(stage=SETTLED, launch=event['launch'], record=event['record'], turn=event['turn'],
                                quarantined=[], notices=[], later=later) for after, event in stale if after < successor]
            save(service.runtime, seat.name, events + settlements)
            events.extend(settlements)
    except (OSError, ValueError, TypeError, KeyError, ShipError, start_attempt.Damaged):
        return  # unreadable provenance or a busy transition proves no settlement

    for event in settlements:
        service.log('refusal', seat=seat.name, stage=SETTLED, successor=later['at'], prior=event['launch']['at'])


def step(service: Service, seat: Seat) -> None:
    lock = ship_locks.for_seat_file(seat.trusted, FILE)
    with ship_locks.held(lock, f'{seat.name}: refusal journal', wait=0):
        _step(service, seat)


def _step(service: Service, seat: Seat) -> None:
    runtime = service.runtime
    events = load(runtime, seat.name)
    launch = launch_key(seat)
    for event in events:
        if event['stage'] in ('held', 'noted'):
            _tell(service, seat, event)  # completes a notice a crash left between the durable hold and its publication
    _settle_held(service, seat, events, launch)
    claim = next((event for event in events if event['stage'] == 'claimed'), None)
    if claim is not None and launch == claim['launch']:
        relaunch(service, seat, events, claim)
        return
    service._clear_relaunch_retry(seat, FRESH_STEP)
    if claim is not None:
        if launch is not None:
            claim['stage'], claim['successor'] = 'launched', launch['at']  # a later launch is adopted, never repeated
            save(runtime, seat.name, events)
            service.log('refusal', seat=seat.name, stage='launched', successor=launch['at'])
        else:
            _tell(service, seat, claim)
            if (relaunch_intent.pending(seat)
                    or resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR):
                return
            claim['stage'], claim['reason'] = 'held', f'the automatic fresh start was interrupted; qd fresh {seat.name}'
            save(runtime, seat.name, events)
        return
    if launch is None or not seat.is_up:
        return
    failure = current(seat)
    if (failure is None or failure.kind not in (REFUSAL, TURN_REFUSAL)
            or _event_for(events, launch, failure) is not None):
        return
    record = seat.record()
    try:
        state = seat.harness.state(record)
    except OSError:
        return
    if state.turn_open is not False or state.queued or state.pending_tools:
        return  # still ending: an open turn, queued input or a running tool; the door holds meanwhile
    event = {'launch': launch, 'record': str(record), 'turn': failure.at.isoformat() if failure.at else None,
             'code': failure.code, 'words': describe(failure), 'quarantined': [], 'notices': [],
             'stage': 'held', 'reason': None, 'successor': None}
    # A named refused message is quarantined and its sender told whether or not the fresh start may proceed;
    # what cannot be named is never quarantined on a guess (law: context-is-cache).
    message, why = culprit(seat, failure, launch, service.store, service.attempts, record)
    if message is not None:
        event['quarantined'] = [{'message': message.id, 'sender': message.sender, 'kind': message.kind}]
        if sender_seat(service.ship, message.sender):  # this ship's seat, or another ship's by its address
            intent = service.store.prepare('report', post.SHIP, message.sender, '', re=message.id)
            event['notices'] = [{'message': message.id, 'id': intent.id, 'at': intent.at.isoformat()}]
    if failure.kind == TURN_REFUSAL:
        event['stage'], event['reason'] = 'noted', why  # the conversation goes on: no hold and no fresh start
    elif message is None:
        event['reason'] = why
    elif state.queue_error or state.pending_tools is None:
        event['reason'] = 'its queue or tool set is unknown in the record; an empty one is not proved'
    elif _after_auto_fresh(events, launch, state):
        event['reason'] = 'refused again before the fresh conversation completed a turn; not started fresh twice'
    else:
        event['stage'] = 'claimed'
    events.append(event)
    save(runtime, seat.name, events)  # the quarantine and the claim are durable before any notice or relaunch
    service.log('refusal', seat=seat.name, stage=event['stage'], reason=event['reason'],
                quarantined=[q['message'] for q in event['quarantined']])
    if event['stage'] == 'claimed':
        relaunch(service, seat, events, event)
    else:
        _tell(service, seat, event)


CODE = re.compile(r'[A-Za-z0-9_.:-]{1,80}')
NOTICE_ID = re.compile(r'rep-[A-Za-z0-9-]{1,80}(@[A-Za-z0-9-]{1,80})?')  # a report's plain name, '@' in a fleet's


def checked(service: Service, seat: Seat, event: dict, entry: dict, record: dict) -> tuple[dict, dict] | str:
    """The event and entry a notice may be built from, every field checked against the service's own; else why not.

    The journal sits in the seat's folder, which its jail can write. So the notice's recipient, and the kind it
    names, come from the refused message in the store, addressed to this seat; its sender must be a seat the ship
    declares, as when the notice was made. The code and the turn must be a short token and a time. Nothing of the
    file's own words reaches the notice.
    """
    if not isinstance(record.get('id'), str) or NOTICE_ID.fullmatch(record['id']) is None:
        return 'its notice id is not a plain report id'
    try:
        datetime.fromisoformat(record['at'])
    except (TypeError, ValueError):
        return 'its notice time is not a time'
    try:
        refused = service.store.get(entry['message'])
    except ShipError:
        return 'it names no message in the store'
    if refused.id != entry['message'] or refused.to != seat.name:
        return 'it names a message not addressed to this seat'
    if not sender_seat(service.ship, refused.sender):
        return 'the refused message was not sent by a seat of this ship or of its fleet'
    code, turn = event.get('code'), event.get('turn')
    if code is not None and (not isinstance(code, str) or CODE.fullmatch(code) is None):
        return 'its code is not a short token'
    if turn is not None:
        try:
            datetime.fromisoformat(turn)
        except (TypeError, ValueError):
            return 'its turn is not a time'
    return ({**event, 'code': code, 'turn': turn},
            {'message': refused.id, 'sender': refused.sender, 'kind': refused.kind})


def _tell(service: Service, seat: Seat, event: dict) -> None:
    """Publish each notice not yet published. One already published is recognized by its id and never rebuilt,
    so a later change of the notice's words never conflicts with a notice an earlier version wrote. A notice whose
    fields are not the service's own (``checked``) is refused, logged once, and never published."""
    for entry in event['quarantined']:
        record = next((n for n in event['notices'] if n['message'] == entry['message']), None)
        if record is None or (service.store.dir / f"{record['id']}.json").exists():
            continue
        found = checked(service, seat, event, entry, record)
        if isinstance(found, str):
            refused = service.__dict__.setdefault('refusal_notices_refused', set())
            if (seat.name, record.get('id')) not in refused:
                refused.add((seat.name, record.get('id')))
                service.log('refusal-notice-refused', seat=seat.name, notice=str(record.get('id'))[:80], reason=found)
            continue
        _publish(service.store, notice(*found, seat.name, service.runtime))


def relaunch(service: Service, seat: Seat, events: list[dict], event: dict) -> None:
    _tell(service, seat, event)
    if recovery.held(seat):
        service._clear_relaunch_retry(seat, FRESH_STEP)
        return
    service._automatic_transition(seat, FRESH_STEP, lambda: _fresh(service, seat, events, event))


def _fresh(service: Service, seat: Seat, events: list[dict], event: dict) -> None:
    from . import program_holds

    try:
        with relaunch_intent.section(service, seat, 'refusal', resume=False, automatic=True):
            from . import end_proof  # an automatic recovery under its own rules: the hand's input proof is not its route
            with end_proof.automatic():
                proof = seat.fresh()  # law: context-is-cache -- every open message but the refused one, in full
    except (program_holds.Blocked, resting_failover.Held, relaunch_intent.Pending, TransitionBusy):
        raise  # the other lifecycle hold owns the outcome; a busy post ended nothing and the claim waits a pass
    except ShipError as error:
        reason = f'the automatic fresh start failed: {error}'
    except OSError:
        reason = 'the automatic fresh start failed (filesystem error)'
    except TmuxError:
        reason = 'the automatic fresh start failed (tmux error)'
    else:
        event['stage'], event['successor'] = 'launched', (launch_key(seat) or {}).get('at')
        save(service.runtime, seat.name, events)
        service.log('fresh', seat=seat.name, proof=proof, reason='provider refusal')
        return

    # The quarantine and notice stand. An uncertain relaunch keeps its own intent.
    event['stage'], event['reason'] = 'held', reason
    save(service.runtime, seat.name, events)
    service.log('error', step='refusals', seat=seat.name, error=reason, stage='held')
