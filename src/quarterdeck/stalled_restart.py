"""Restarting a seat whose open turn has stalled, keeping its conversation: one explicit route, decided once.

A turn can stay open with no step at all: a program resending one request that never completes, its record growing
only by its own bookkeeping. The ordinary restart cannot end it. A crew seat's restart waits for the turn to end, and
a person's seat is restarted by another caller only at an immediate break. A stalled turn has neither. This is the one
route that may end such a turn, and only where the stall is measured, never inferred from silence or a digest:

- the record's own mark of the turn's last progress step (its time and its identity: turn, sequence and line), the
  tail after it fully classified, its time trustworthy, on this launch, standing for the ship's stalled_turn (900 s
  by default);
- no tool or background item running, no queued input, no input or error hold, no unsettled delivery;
- the door's own empty box, read twice alike (the program's placeholder counts only as the door proves it), with
  its working sign allowed;
- for a person's seat, the three conditions of a desk that cannot hear (desk_hearing.conditions).

The request is explicit: ``qd restart SEAT --stalled`` for a crew or office seat, and the desk's own ``qd recover
desk`` restart step (desk_hearing). An ordinary restart never becomes one by waiting. The request binds the launch and
the measured step when it is filed, and the service decides it at its first handling, within ANSWER_SECONDS, against
the same binding: it never waits, never defers and never falls back to a fresh start. The whole binding is read again
at the stop boundary (end_proof.last_check), and end_proof lets the open turn pass only for this binding
(end_proof.stalled). The destination the act recorded must resume exactly the same conversation before anything
ends, on every path (desk_hearing.destination). One act per launch and step, recorded before anything ends; an outcome
that cannot be read back is uncertain, kept across a service restart, shown, and never repeated by itself.

Every other hold of the ship stays and is read again at the stop: resting failover, the recovery hold, write bounds,
the lifecycle claim and post admission, a counted handoff, a refused conversation, program pins, move holds, a
question waiting for a person, and the program's safe end.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os

from . import durable, post
from .harness import capabilities
from .ship import ShipError

ROUTE = 'stall-restart'
EPISODE = 'stall-restart.json'  # in the seat's trusted folder; named here alone, so that no reader's stamp moves for it
VERSION = 1
ACTING, PROVED, REFUSED, UNCERTAIN, PENDING = 'acting', 'proved', 'refused', 'uncertain', 'readback pending'
OPEN_PHASES = (ACTING, UNCERTAIN, PENDING)
INTERRUPTED = 'the service ended while it acted; the old program may have ended'
# A reading at the stop that did not prove nothing waits: neither waiting input nor a newer step is proved by it.
HELD_AT_STOP = 'its program was not proved settled at its stop (input or a newer step may stand)'

# The reader's measured step is read here alone, through the program's own progress accessor
# (capabilities.progress_reader): it returns a Progress (its time .at; its identity .turn, .sequence and .line;
# .time_trusted and .tail_known) or None, and None for any state rebuilt since the reader read it. A program with no
# accessor keeps no mark, and refuses in words.
IDENTITY = ('turn', 'sequence', 'line')

# A delivery whose latest result is one of these has settled; anything else holds, and an unknown result refuses.
SETTLED = ('delivered', 'launch', 'watch', 'replied', 'abandoned', 'not-in-closed-record')
UNSETTLED = (None, 'pending', 'blind', 'queued', 'uncertain', 'unacted', 'typed')


class Refused(Exception):
    """A condition of the route is not established; its words are fixed and carry no content."""


def _now() -> datetime:
    return post.now()


def _aware(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.utcoffset() is not None else None
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return at if at.utcoffset() is not None else None


# --- the measured step -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Step:
    at: datetime
    identity: tuple  # (turn, sequence, line): bound whole, even where two steps share a time


def _plain(value) -> bool:
    """An identity value that keeps its identity across JSON: a string or an integer, never a flag."""
    return isinstance(value, str) or isinstance(value, int) and not isinstance(value, bool)


def measured_step(seat, state) -> Step:
    """The turn's last progress step, as the reader measured it, or Refused in its own fixed words."""
    progress = capabilities.progress_reader(getattr(getattr(seat, 'harness', None), 'name', None))
    if progress is None:
        raise Refused('its program keeps no stall mark')
    try:
        found = progress(state)
    except Exception:
        raise Refused('its stall mark cannot be read') from None
    if found is None:
        raise Refused('its stall mark is unknown (no step it could measure)')
    at = getattr(found, 'at', None)
    if not isinstance(at, datetime) or _aware(at) is None:
        raise Refused('its stall mark is unknown (a step it could not date)')
    identity = tuple(getattr(found, name, None) for name in IDENTITY)
    if not all(_plain(value) for value in identity):
        raise Refused('its last step cannot be identified')
    if getattr(found, 'time_trusted', None) is not True:
        raise Refused("its last step's time cannot be trusted")
    tail = getattr(found, 'tail_known', None)
    if tail is False:
        raise Refused('its record holds an item the ship cannot read since its last step')
    if tail is not True:
        raise Refused("its record's items since its last step are unmeasured")
    return Step(at, identity)


def stamp(state, program: str | None) -> tuple | None:
    """The step's facts as plain values, for end_proof's whole comparison of its two readings; None where PROGRAM's
    reader keeps none for this reading."""
    progress = capabilities.progress_reader(program)
    if progress is None:
        return None
    try:
        found = progress(state)
    except Exception:
        return ('unreadable',)
    if found is None:
        return None
    at = getattr(found, 'at', None)
    return (at.isoformat() if isinstance(at, datetime) else repr(at),
            *(getattr(found, name, None) for name in (*IDENTITY, 'time_trusted', 'tail_known')))


# --- admission ---------------------------------------------------------------------------------------------------------

def _record_identity(seat) -> list | None:
    try:
        record = getattr(seat.join(), 'record', None)
        if record is None:
            return None
        info = os.stat(record)
    except Exception:
        return None
    return [str(record), info.st_dev, info.st_ino]


def _launch(seat):
    from . import desk_hearing
    return seat.launched(), desk_hearing.launch_key(seat)


def qualify(seat, state, *, now: datetime | None = None) -> dict:
    """The record's reading of a stalled turn, bound whole; Refused, in fixed words, wherever any part is not proved.

    ``state`` is the reader's own reading (record_now), never one rebuilt since: the reader marks its measured step on
    the reading itself, and a rebuilt state (idle.execution's, the relaunch reader's, a screen's second reading) carries
    none. The mark is read first, from that reading; only then is the seat's own registered watch set aside, on a copy,
    for the tool check alone. No mark is ever made or copied onto a rebuilt state."""
    from . import idle
    now = _now() if now is None else now
    if state is None:
        raise Refused('its record cannot be read')
    if seat.harness.waiting_for_human(state):
        raise Refused('a question waits for a person; that is not a stalled turn')
    if state.turn_open is False:
        raise Refused('its turn is not open; an ordinary restart applies')
    if state.turn_open is not True:
        raise Refused('its turn state is unknown')
    if getattr(state, 'error_hold', None):
        raise Refused('a provider error the ship has not measured holds its turn')
    step = measured_step(seat, state)
    launched, key = _launch(seat)
    started = _aware(getattr(launched, 'at', None))
    if launched is None or key is None or started is None:
        raise Refused('its launch cannot be read')
    if step.at > now:
        raise Refused('its stall mark is ahead of the clock')
    if step.at < started:
        raise Refused('its stall mark predates its launch')
    threshold = float(getattr(seat.ship, 'stalled_turn'))
    elapsed = (now - step.at).total_seconds()
    if elapsed < threshold:
        raise Refused(f'its turn made a step {int(elapsed)} s ago; a stall needs {int(threshold)} s')
    state = idle.execution(seat, state)  # its own registered inbox watch is infrastructure, never its work
    if state.pending_tools is None:
        raise Refused('its tool state is unknown')
    if state.open_tool or state.active_tools or state.pending_tools:
        raise Refused('a tool or background item it started is still running')
    if state.queue_error or getattr(state, 'queue_holds', ()):
        raise Refused('what waits in its program cannot be settled')
    if state.queued is None:
        raise Refused('what waits in its program cannot be read')
    if state.queued:
        raise Refused('input is queued in its program')
    if getattr(state, 'input_hold', None):
        raise Refused('an input of unknown standing is in its record')
    if not isinstance(state.conversation, str) or not state.conversation:
        raise Refused('its conversation is unknown')
    record = _record_identity(seat)
    if record is None:
        raise Refused('its joined record cannot be read')
    return dict(seat=seat.name, verb=ROUTE, launch=key, record=record, conversation=state.conversation,
                turn=dict(input_id=state.input_id, input_at=None if state.last_input_at is None
                          else state.last_input_at.isoformat(), turns=state.turns,
                          completed=len(state.completed_turns or ())),
                step=[step.at.isoformat(), *step.identity])


def deliveries_settled(seat) -> None:
    """A complete, current, seat-specific reading of the ship's deliveries to it: every one settled. Raises Refused."""
    from . import pending
    try:
        attempts = post.Attempts(seat.ship.runtime)
        results = attempts.latest(seat.name)
        complete = attempts.inventory_complete()
    except Exception:
        raise Refused('its deliveries cannot be read') from None
    if not complete:
        raise Refused('its delivery inventory is incomplete')
    for result in results.values():
        if result in SETTLED:
            continue
        if result in UNSETTLED:
            raise Refused('a delivery to it is not settled')
        raise Refused('a delivery to it has a result the ship does not know')
    try:
        journals = [proof for proof in pending.active(seat) if proof.same_launch(seat)]
    except Exception:
        raise Refused('its pending deliveries cannot be read') from None
    if journals:
        raise Refused('a message the ship typed into it is not yet settled')


def box(seat) -> None:
    """The door's own reading, twice alike: an empty box (a placeholder only as the door proves it), nothing queued or
    unknown on the screen. Its working sign may show: a stalled turn draws it. Raises Refused."""
    from .door import Door
    try:
        door = Door(seat)
        first = door.screen()
        first_text = door.captured_text
        second = door.screen()
        same = first_text == door.captured_text and first == second
    except Exception:
        raise Refused('its screen cannot be read') from None
    if first is None or second is None:
        raise Refused('its screen cannot be read')
    if not same:
        raise Refused('its screen changed while it was read')
    if second.box is None:
        raise Refused('its box cannot be read')
    if second.box != '':
        raise Refused('a draft is in its box')
    if second.queued or second.unknown or second.interruption or second.starting or second.fresh:
        raise Refused('its screen shows more than a stalled turn')


def person(service, seat, launch) -> None:
    """A person's seat: the three conditions of a desk that cannot hear, on this launch. Raises Refused."""
    from . import desk_hearing
    try:
        desk_hearing.conditions(service, seat, launch=launch)
    except desk_hearing.Unproved as error:
        raise Refused(str(error)) from None


def admit(service, seat, state, *, now: datetime | None = None) -> dict:
    """Everything the route requires, read now: the binding, or Refused."""
    binding = qualify(seat, state, now=now)
    deliveries_settled(seat)
    box(seat)
    if getattr(getattr(seat, 'session', None), 'human', False):
        person(service, seat, binding['launch'])
    return binding


def record_now(seat):
    """The reader's own reading of the record, read directly as the stop boundary reads it (desk_hearing._final), so
    that it carries the reader's mark of its measured step; nothing is published. Every stall decision reads this,
    never idle.reading, whose rebuilt state has dropped the mark. Raises Refused where the record cannot be read."""
    try:
        record = seat.record()
        return seat.harness.state(record) if record is not None else None
    except Exception:
        raise Refused('its record cannot be read') from None


def matcher(binding: dict):
    """end_proof's check of one reading of an open turn: it passes only for exactly this binding."""
    def matches(seat, state) -> bool:
        try:
            return qualify(seat, state) == binding
        except Exception:
            return False
    return matches


# --- callers -----------------------------------------------------------------------------------------------------------

def caller_refusal(service, seat, meta) -> str | None:
    """Who may ask. A crew seat: as its ordinary restart. The desk: its own qd recover route alone. Another person's
    seat: the desk, proved on its own launch, or the operator's own terminal. None, or the fixed refusal."""
    from . import desk_hearing
    if desk_hearing.is_desk(seat):
        return "the desk's stall restart is qd recover desk, by a systems seat"
    if not getattr(getattr(seat, 'session', None), 'human', False):
        return None
    caller = meta.get('caller')
    if caller is None:
        return None  # the operator's own terminal, as a request with no seat caller is everywhere
    spec = getattr(seat.ship, 'seats', {}).get(caller) if isinstance(caller, str) else None
    if spec is None or spec.role != 'desk' or '@' in caller:
        return "an office seat's stall restart is the desk's or the operator's to ask"
    return desk_hearing.caller_proved(service, seat.ship, meta, role='desk')


# --- the episode -------------------------------------------------------------------------------------------------------

def episode_path(seat):
    return seat.trusted / EPISODE


def episode(seat) -> dict | None:
    """The seat's last stall act, None when there is none. Unreadable raises Refused: never taken as none."""
    try:
        data = json.loads(episode_path(seat).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError):
        raise Refused('its last stall restart cannot be read') from None
    if not isinstance(data, dict) or data.get('format') != VERSION:
        raise Refused('its last stall restart is not in its form')
    return data


def _save(seat, data) -> None:
    durable.replace_file(episode_path(seat), json.dumps(data, sort_keys=True) + '\n')


def actor() -> dict:
    """The acting service process, recorded with an act before anything ends: its pid, start and boot."""
    from . import start_attempt
    from .seat import process_start
    pid = os.getpid()
    return dict(pid=pid, start=process_start(pid), boot=start_attempt.boot_id())


def in_progress(data) -> bool:
    """An act recorded as acting is still in progress: the very service process that recorded it runs now, on the
    same boot. Anything else, an actor gone, another boot, or an actor not recorded or not readable, is an interrupted
    act: never permission, never repeated."""
    from . import start_attempt
    from .seat import process_alive
    found = data.get('actor') if isinstance(data, dict) else None
    if not isinstance(found, dict):
        return False
    pid, start, boot = found.get('pid'), found.get('start'), found.get('boot')
    if type(pid) is not int or pid <= 0 or not isinstance(start, str) or not start:
        return False
    now = start_attempt.boot_id()
    if not isinstance(boot, str) or now is None or boot != now:
        return False
    return process_alive(pid, start)


def interrupted(data) -> bool:
    """An act left acting by a service that is no longer acting on it."""
    return isinstance(data, dict) and data.get('phase') == ACTING and not in_progress(data)


def _same(seat, data) -> bool:
    try:
        return episode(seat) == data
    except Refused:
        return False


def bound(seat, binding: dict) -> dict | None:
    """The prior act, where a new one may follow it; Refused where one stands or this very stall was acted on."""
    prior = episode(seat)
    if prior is None:
        return None
    if prior.get('phase') in OPEN_PHASES:
        raise Refused(f"its last stall restart is {prior.get('phase')}; nothing more is done by itself")
    previous = prior.get('binding') if isinstance(prior.get('binding'), dict) else {}
    if previous.get('launch') == binding['launch'] and previous.get('step') == binding['step'] \
            and prior.get('phase') == PROVED:
        raise Refused('this stall was already acted on')
    return prior


# --- the act -------------------------------------------------------------------------------------------------------

def refusal(seat, why: str) -> str:
    return f'refused: {seat.name}: not restarted as stalled: {why}; nothing was ended'


class StopRefused(ShipError):
    """The route's own check refused at the stop boundary: nothing of the old program was ended."""


def final(service, seat, binding: dict, conversation: str):
    """The check at the stop boundary (end_proof.last_check): everything again, with nothing yet ended."""
    def check(_seat, verb):
        check.ran = True
        from . import desk_hearing
        try:
            if verb != 'restart':
                raise StopRefused('the act at its stop is not a restart')
            if admit(service, seat, record_now(seat)) != binding:
                raise StopRefused('a newer step, or its record changed, before its stop')
            if (desk_hearing._record_name(seat) or '').removesuffix('.jsonl') != conversation:
                raise StopRefused('its joined conversation changed before its stop')
            desk_hearing.destination(seat, desk_hearing.RESTART, conversation)
            check.launches = desk_hearing.launches(seat)
        except StopRefused:
            raise
        except desk_hearing.StopRefused as error:
            raise StopRefused(str(error)) from None
        except (Refused, desk_hearing.Unproved) as error:
            raise StopRefused(str(error)) from None
        except Exception as error:  # nothing has ended: a reading that fails here refuses, by its kind alone
            raise StopRefused(f'its final reading failed ({type(error).__name__})') from None
    check.ran, check.launches = False, None
    return check


def act(service, seat, meta) -> str:
    """The service's one decision for a filed stall restart. Always an answer: it never waits in the queue."""
    from . import desk_hearing, end_proof
    from .servicectl import ANSWER_SECONDS
    if seat.name != meta.get('target'):
        return refusal(seat, 'the request does not name this seat')
    if (refused := caller_refusal(service, seat, meta)) is not None:
        return refusal(seat, refused)
    asked, now = _aware(meta.get('created_at')), _now()
    if asked is None or not 0 <= (now - asked).total_seconds() <= ANSWER_SECONDS:
        return refusal(seat, 'the request expired before the service read it; no deferred restart')
    try:
        launched, current = _launch(seat)
        if current is None or current != meta.get('target_launch'):
            raise Refused('its launch is not the one the request was filed against')
        state = record_now(seat)
        binding = admit(service, seat, state, now=now)
        if binding != meta.get('binding'):
            raise Refused('its turn, its record or its last step changed since the request was filed')
        prior = bound(seat, binding)
    except Refused as error:
        return refusal(seat, str(error))
    try:
        joined = getattr(seat.join(), 'record', None)
    except Exception:
        joined = None
    if joined is None:
        return refusal(seat, 'its joined conversation is unknown')
    history = list((prior or {}).get('history', ())) + ([{k: v for k, v in prior.items() if k != 'history'}]
                                                          if prior else [])
    data = dict(format=VERSION, phase=ACTING, caller=meta.get('caller'), launch=current, binding=binding,
                at=now.isoformat(), before=dict(at=launched.at, record=joined.name, conversation=binding['conversation']),
                result_launch=None, history=history, actor=actor())
    _save(seat, data)  # before anything is ended: a cut after this reads as uncertain, never as permission
    from .service import Service
    from .seat import TransitionBusy
    from .harness import resume_target
    refusals = ((StopRefused, None), (TransitionBusy, 'its post was busy'), (end_proof.Held, HELD_AT_STOP),
                (resume_target.Unproved, 'its conversation cannot be resumed'),
                (resume_target.Refused, 'its conversation was refused by its provider'))
    check = final(service, seat, binding, binding['conversation'])
    identity = desk_hearing.pre_act_identity(seat, launched, current, joined)
    try:
        with end_proof.stalled(matcher(binding)), end_proof.last_check(check):
            # The relaunch itself, never Service.relaunch: an unproved resume refuses and never becomes a fresh start.
            answer = Service._relaunch(service, seat, True, reading=(state, None))
    except tuple(kind for kind, _ in refusals) as error:
        words = next((text or str(error)) for kind, text in refusals if isinstance(error, kind))
        _save(seat, {**data, 'phase': REFUSED, 'refusal': words})
        return refusal(seat, words)
    except Exception as error:
        kind = desk_hearing.exception_class(error)
        if not _same(seat, data):
            return _uncertain_words(seat, kind)
        if not check.ran and identity is not None and _refused_under_claim(seat, identity, data, kind):
            return refusal(seat, f'an unnamed failure before the stop ({kind})')
        return _uncertain(seat, {**data, 'exception': kind}, 'the act did not finish; the old program may have ended')
    if answer is None or answer.startswith('refused:'):
        wait = getattr(service, 'request_wait', None)
        service.request_wait = None  # decided at its first handling: nothing waits in the queue
        label = wait[1] if isinstance(wait, tuple) and isinstance(wait[1], str) else 'it was refused'
        _save(seat, {**data, 'phase': REFUSED, 'refusal': label})
        return refusal(seat, label)
    if not check.ran:
        return _uncertain(seat, data, 'its final check at the stop did not run')
    if not _same(seat, data):
        return _uncertain_words(seat, None)
    _save(seat, {**data, 'phase': PENDING, 'launches_at_stop': check.launches})
    return readback(seat, answer)


def _refused_under_claim(seat, identity, data, kind) -> bool:
    """Under the seat's own lifecycle claim, taken without waiting: positive proof that nothing ended, then REFUSED."""
    from . import desk_hearing, lifecycle
    try:
        with lifecycle.claim(seat.ship.runtime, seat.name, wait=0):
            if not _same(seat, data) or not desk_hearing.nothing_ended(seat, identity):
                return False
            _save(seat, {**data, 'phase': REFUSED, 'refusal': f'an unnamed failure before the stop ({kind})',
                         'exception': kind})
            return True
    except Exception:
        return False


def _uncertain(seat, data, why) -> str:
    _save(seat, {**data, 'phase': UNCERTAIN, 'uncertain': why})
    return (f'{seat.name}: its stall restart is uncertain ({why}); it is not repeated by itself. '
            f'Read {seat.name} back with qd watch before anything more.')


def _uncertain_words(seat, kind) -> str:
    return (f"{seat.name}: its stall restart is uncertain{f' ({kind})' if kind else ''}; its record changed or cannot "
            'be read, so it is left as it is and nothing is repeated.')


def readback(seat, answer: str | None = None) -> str:
    """Prove the act by what the seat now runs: exactly one new launch, alive, on the same conversation and record."""
    from . import desk_hearing
    from .seat import process_alive
    data = episode(seat)
    before = data['before']
    after, pane = seat.launched(), seat.pane()
    if after is None or after.at == before['at']:
        return _uncertain(seat, data, 'no new launch reads back')
    if pane is None or pane.dead or (pane.id, pane.pid) != (after.pane, after.pid) or not process_alive(
            after.pid, getattr(after, 'start', None)):
        return _uncertain(seat, data, 'its new pane or process does not read back alive')
    try:
        on_record = desk_hearing.launches(seat)
    except desk_hearing.Unproved:
        return _uncertain(seat, data, 'its launch history cannot be read')
    since = data.get('launches_at_stop')
    if not isinstance(since, list):
        return _uncertain(seat, data, 'its launch history at the stop is not known')
    new = [at for at in on_record if at not in since]
    if len(new) > 1 or new and new[0] != after.at:
        return _uncertain(seat, data, 'another launch came between: it is not this act\'s alone')
    key = desk_hearing.launch_key(seat)
    if not new:
        return _pending(seat, data, key)
    if after.resume is None or after.resume != before['conversation']:
        return _uncertain(seat, data, 'the new launch is not on the same conversation')
    record = desk_hearing._record_name(seat)
    if record is None:
        return _pending(seat, data, key)
    if record != before['record']:
        return _uncertain(seat, data, 'its joined record is not the conversation it continued')
    _save(seat, {**data, 'phase': PROVED, 'result_launch': key})
    return (f'{seat.name}: restarted as stalled, keeping its conversation; read back on its new launch.'
            + (f'\n{answer}' if answer else ''))


def _pending(seat, data, key) -> str:
    _save(seat, {**data, 'phase': PENDING, 'result_launch': key})
    return (f'{seat.name}: its stall restart ran; its readback waits for the new launch to join its record, and is '
            'finished without repeating anything.')


def complete(seat) -> None:
    """Finish a pending readback on the launch it was pending on, and make an act its service left acting uncertain,
    keeping all it recorded; nothing is replayed. Cheap where no act stands."""
    if not os.path.lexists(episode_path(seat)):
        return
    try:
        data = episode(seat)
    except Refused:
        return
    if interrupted(data):
        _uncertain(seat, {**data, 'interrupted': True}, INTERRUPTED)
        return
    if data is None or data.get('phase') != PENDING:
        return
    from . import desk_hearing
    current = desk_hearing.launch_key(seat)
    if data.get('result_launch') is not None and current != data['result_launch']:
        _uncertain(seat, data, 'its launch changed before its readback finished')
        return
    readback(seat)


def status_words(seat) -> str | None:
    """The status line's words while a stall restart's outcome is unknown (law: nothing-waits-silently)."""
    if not os.path.lexists(episode_path(seat)):
        return None
    try:
        data = episode(seat)
    except Refused:
        return f'{seat.name}: stall restart record unreadable'
    if data is not None and data.get('phase') == PENDING:
        return f'{seat.name}: stall restart readback pending; finished by the service, never repeated'
    if data is not None and data.get('phase') == ACTING:
        if in_progress(data):
            return f'{seat.name}: stall restart in progress'
        return f'{seat.name}: stall restart interrupted; uncertain; not repeated'
    if data is None or data.get('phase') != UNCERTAIN:
        return None
    return f'{seat.name}: stall restart uncertain; not repeated'


ALARM = 'stall-restart'


def alarm(service, seat) -> None:
    """One report to the systems and captain seats for an uncertain act, from one reading; a new act clears it."""
    from . import alarms
    if not os.path.lexists(episode_path(seat)) and alarms.load(seat.ship.runtime, seat.name, ALARM).get('key') is None:
        return
    try:
        data = episode(seat)
    except Refused:
        data = alarms.UNKNOWN
    if data is alarms.UNKNOWN:
        key, body, uncertain = alarms.UNKNOWN, None, False
    elif data is None or (data.get('phase') != UNCERTAIN and not interrupted(data)):
        key, body, uncertain = None, None, False
    else:
        # An interrupted act is one uncertainty, before and after the service records it as such: one report.
        cut = data.get('interrupted') is True or data.get('phase') == ACTING
        key = [data.get('at'), 'uncertain', 'interrupted' if cut else data.get('exception')]
        body = (f"{seat.name}: its stall restart is uncertain{' (interrupted)' if cut else ''}; not repeated. "
                'Read it back with qd watch.')
        uncertain = True
    recipients = [spec.name for spec in seat.ship.seats.values() if spec.role in ('systems', 'captain')]
    alarms.notify(service, seat.name, True, key, body, channel=ALARM, ship=seat.ship,
                  initial=recipients if uncertain else [])
