"""The one route by which a systems seat brings back a desk that cannot hear: restart first, then a fresh start.

By the standing orders, a desk that cannot hear is the one exception to its being the Admiral's alone. A systems
seat of this ship files ``qd recover desk``; the service decides. The framework itself establishes, from evidence it
keeps and reads again at the last safe point, all three of: a message still waiting for the desk ten minutes or more
by its posted time; no inbox watch for ten minutes or more, observed under the desk's post admission on one watch
generation of one launch (every registration writes a new generation, so the same generation later proves none came
between, across a service restart too); and the Admiral quiet twenty minutes or more by the desk's own record.

An unknown tool state alone may be admitted here, and only after every other idle requirement is read again on its
own: the turn, the queue and its certainty, any known active work, a named input hold and the last input's timed
completion. Every other hold of the ship stays: an occupied or unreadable box, the locks, the program's safe end, a
refused conversation, recovery and write bounds.

One episode takes one restart and, on a separate request, one fresh start. The step is chosen and bound to the
episode when the request is filed, and the episode record moves before anything is ended, so a second copy of a
step can never become the next one. Progress that cannot be read back is uncertain and is never repeated by itself.
A watch seen armed again, or a launch this route did not make, ends the episode.

The restart step also admits a turn that has stalled (stalled_restart), and only where the stall was measured and
bound when the request was filed: the same binding must hold at the first handling, within ANSWER_SECONDS, and again
at the stop. The fresh step never admits one. The watch's absence is observed for every person's seat, so that the
same three conditions can be read for an office seat's stall restart.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import json
import re
import secrets

from . import durable, post
from .ship import ShipError

REASON = 'desk cannot hear'
WAITED = timedelta(minutes=10)
ABSENT = timedelta(minutes=10)
QUIET = timedelta(minutes=20)
RESTART, FRESH = 'restart', 'fresh'
ACTING, PROVED, REFUSED, UNCERTAIN, PENDING = 'acting', 'proved', 'refused', 'uncertain', 'readback pending'
VERSION = 1
# Two files of the desk's trusted folder, named here alone so that no reader's stamp moves for them.
WATCH_ABSENCE = 'watch-absence.json'  # the desk's watch first seen absent, on one generation of one launch
HEARING_RECOVERY = 'hearing-recovery.json'  # the episode of a systems seat's recovery of a desk that cannot hear


class Unproved(Exception):
    """A condition of the route is not established; its words are fixed and carry no content."""


def _now() -> datetime:
    return post.now()


def _aware(text) -> datetime | None:
    try:
        at = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo is not None else None


def launch_key(seat) -> dict | None:
    from . import compaction
    launched = seat.launched()
    return compaction.key_for(launched) if launched is not None else None


def _read(path):
    """The file's JSON, None when absent. Unreadable raises Unproved: unavailable evidence is never absence."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError):
        raise Unproved('its evidence cannot be read') from None
    if not isinstance(data, dict) or data.get('format') != VERSION:
        raise Unproved('its evidence is not in its form')
    return data


def is_desk(seat) -> bool:
    spec = getattr(seat, 'spec', None)
    return getattr(spec, 'role', None) == 'desk' and getattr(getattr(seat, 'session', None), 'human', False)


def is_person(seat) -> bool:
    """A seat in a person's session: the desk and every office seat."""
    return bool(getattr(getattr(seat, 'session', None), 'human', False))


# --- the watch's absence, observed by the service on every person's seat -------------------------------------------------

def absence_path(seat):
    return seat.trusted / WATCH_ABSENCE


def episode_path(seat):
    return seat.trusted / HEARING_RECOVERY


def _watch(seat):
    """The watch reading and its generation, read together under the desk's post admission: a registration publishes
    its generation and its watch file in two steps (inbox_watch.register), and admission orders them."""
    with post.admission(seat.ship.runtime, seat.name):
        return post.watch_reading(seat.ship.runtime, seat.name)


def _generation(value) -> bool:
    return isinstance(value, str) and len(value) == 32 and all(c in '0123456789abcdef' for c in value)


def observe(seat, *, now: datetime | None = None) -> None:
    """On the service's pass for a person's seat: keep when its watch was first seen absent, on one generation of one
    launch.

    An armed watch ends the absence and any open episode. An unknown reading changes nothing and never qualifies."""
    if not is_person(seat):
        return
    complete(seat)  # a readback left pending by a slow join is finished here, never replayed
    now = _now() if now is None else now
    watch = _watch(seat)
    launch = launch_key(seat)
    path = absence_path(seat)
    if watch.armed is True:
        path.unlink(missing_ok=True)
        _end_episode(seat, 'its watch was seen armed again')
        return
    if launch is None:
        path.unlink(missing_ok=True)
        return
    if watch.armed is not False or not _generation(watch.generation):
        return  # unknown: neither starts nor ends an absence
    from . import inbox_watch
    if inbox_watch.conflict(seat):
        return  # a watch that cannot be told apart is no absence: neither starts nor ends one
    try:
        data = _read(path)
    except Unproved:
        data = None  # replaced by a reading of this pass, whose 'since' starts now
    if data is not None and data.get('launch') == launch and data.get('generation') == watch.generation:
        return  # the same absence stands: its first sight is kept
    durable.replace_file(path, json.dumps(dict(format=VERSION, launch=launch, generation=watch.generation,
                                               since=now.isoformat())) + '\n')


def absent_since(seat) -> datetime:
    """The first sight of the absence that still stands now, on this launch and generation. Raises Unproved."""
    watch = _watch(seat)
    if watch.armed is True:
        raise Unproved('its watch is armed')
    if watch.armed is not False or not _generation(watch.generation):
        raise Unproved('its watch state is unknown')
    from . import inbox_watch
    if words := inbox_watch.conflict(seat):
        raise Unproved(f'it has {words}' if words == inbox_watch.RIVALS else f'its {words}')
    data = _read(absence_path(seat))
    if data is None:
        raise Unproved('no absence of its watch has been observed')
    since = _aware(data.get('since'))
    if since is None or data.get('launch') != launch_key(seat) or data.get('generation') != watch.generation:
        raise Unproved('the observed absence is not of its current launch and watch')
    return since


# --- the three conditions -----------------------------------------------------------------------------------------

def oldest_waiting(service, seat) -> datetime:
    try:
        waiting = service.attempts.undelivered(service.store, seat.name)
        complete = service.store.inventory_complete() and service.attempts.inventory_complete()
    except Exception:
        raise Unproved('its waiting messages cannot be read') from None
    if not complete:  # a partial reading can show as waiting a message already delivered
        raise Unproved('its post or attempt inventory is incomplete')
    times = [message.at for message in waiting]
    if any(not isinstance(at, datetime) or at.utcoffset() is None for at in times):
        raise Unproved('a waiting message has no readable posted time')
    if not times:
        raise Unproved('no message waits for it')
    return min(times)


def quiet_since(seat, now: datetime) -> datetime:
    from . import person_quiet
    try:
        data = person_quiet.read(seat, now)
    except Exception:
        raise Unproved("the Admiral's quiet time cannot be read") from None
    at = _aware(data.get('at')) if isinstance(data, dict) else None
    if at is None or data.get('launch') != launch_key(seat):
        raise Unproved("the Admiral's quiet time is unknown")
    return at


def conditions(service, seat, *, now: datetime | None = None, launch=None) -> dict:
    """All three, measured now on the current launch (and on ``launch`` where one is required). Raises Unproved."""
    now = _now() if now is None else now
    current = launch_key(seat)
    if current is None:
        raise Unproved('it has no current launch')
    if launch is not None and current != launch:
        raise Unproved('its launch changed')
    waited = oldest_waiting(service, seat)
    if now - waited < WAITED:
        raise Unproved('no message has waited ten minutes')
    absent = absent_since(seat)
    if now - absent < ABSENT:
        raise Unproved('its watch has not been absent ten minutes')
    quiet = quiet_since(seat, now)
    if now - quiet < QUIET:
        raise Unproved('the Admiral has not been quiet twenty minutes')
    return dict(waited=waited.isoformat(), absent=absent.isoformat(), quiet=quiet.isoformat(), launch=current)


# --- the idle reading, with an unknown tool state alone admitted --------------------------------------------------

def admitted(seat, reading) -> str | None:
    """None where the record holds nothing but, at most, an unknown tool state; else the hold's fixed words.

    The label alone proves nothing: idle.check names the first reason only, and its explicit mode passes a queue
    error. So every requirement is read again here on its own, in the ordinary mode, whether a hold was named or not:
    the turn, the queue and its certainty, known active work, a named input hold and the last input's timed completion."""
    from . import idle
    state, hold = reading
    if state is None:
        return hold.reason if hold is not None else 'it has no joined record'
    if hold is not None and (hold.dimension != 'tools-unknown' or state.pending_tools is not None):
        return hold.reason
    if state.active_tools or getattr(state, 'open_tool', None):
        return 'known work is active'
    if state.pending_tools not in (None, ()):
        return 'tools are pending'
    if state.queue_error is not None:
        return f'queue unknown: {state.queue_error}'
    if state.queued != ():
        return 'its queue is not proved empty'
    other = idle.check(replace(state, pending_tools=(), active_tools=()), explicit=False)
    return None if other is None else other.reason


# --- the episode -----------------------------------------------------------------------------------------------------

def episode(seat) -> dict | None:
    return _read(episode_path(seat))


def _save(seat, data) -> None:
    durable.replace_file(episode_path(seat), json.dumps(data, sort_keys=True) + '\n')


def _end_episode(seat, why: str) -> None:
    try:
        data = episode(seat)
    except Unproved:
        return  # an unreadable episode is never taken as ended
    if data is not None and data.get('phase') != 'ended':
        _save(seat, {**data, 'phase': 'ended', 'ended': why, 'ended_at': _now().isoformat()})


def _relevant(data) -> dict | None:
    """The launch an episode leaves the desk on: the one its step made, or the one it acted on."""
    return data.get('result_launch') or data.get('launch')


def _open(data, current) -> bool:
    """An episode still stands: not ended, and not overtaken by a launch it did not make. Progress that could not
    be read back stands whatever the launch reads, so that it is never taken as leave to act again."""
    if data is None or data.get('phase') == 'ended':
        return False
    return data.get('phase') in (ACTING, UNCERTAIN, PENDING) or _relevant(data) == current


def select(seat) -> dict:
    """At filing, in the caller's process: the step and the episode it belongs to. Read-only: the episode is written
    by the service alone, which also settles a delayed readback. Raises Unproved where the record cannot say."""
    data = episode(seat)
    current = launch_key(seat)
    if not _open(data, current):
        return dict(step=RESTART, episode=secrets.token_hex(8))
    if data.get('step') == RESTART and data.get('phase') == REFUSED and data.get('launch') == current:
        return dict(step=FRESH, episode=data['episode'])
    if data.get('step') == RESTART and data.get('phase') == PROVED and data.get('result_launch') == current:
        return dict(step=FRESH, episode=data['episode'])
    if data.get('phase') == PENDING:
        raise Unproved(f"its {data.get('step')} ran and its readback is pending; the service settles it")
    raise Unproved(f"its recovery is {data.get('phase')} after its {data.get('step')}; nothing more is done by itself")


def _bound(seat, step: str, identifier: str):
    """At action: the episode still allows exactly this step. Returns the record (or None) and the required launch."""
    complete(seat)
    data = episode(seat)
    current = launch_key(seat)
    if step == RESTART:
        if _open(data, current):
            raise Unproved('an episode of its recovery already stands')
        return None, None
    if data is None or data.get('episode') != identifier or data.get('step') != RESTART:
        raise Unproved('this fresh start is not of the episode that restarted it')
    if data.get('phase') == REFUSED and data.get('launch') == current:
        return data, current
    if data.get('phase') == PROVED and data.get('result_launch') == current:
        return data, current
    raise Unproved(f"its restart is {data.get('phase')}; a fresh start needs a proved refusal or a proved restart")


# --- the act ---------------------------------------------------------------------------------------------------------

def _refusal(seat, why: str) -> str:
    return f'refused: {seat.name}: {REASON} not acted on: {why}; nothing was ended'


def caller_proved(service, ship, meta, *, role: str = 'systems') -> str | None:
    """The request came from a seat of ``role`` of this ship (a systems seat, unless named), on the launch it still
    runs. None, or the fixed refusal."""
    from . import request_queue
    name = meta.get('caller')
    spec = getattr(ship, 'seats', {}).get(name) if isinstance(name, str) else None
    if spec is None or spec.role != role or '@' in name:
        return f'only a {role} seat of this ship may ask'
    proof, origin = meta.get('caller_proof'), meta.get('caller_origin')
    try:
        current = request_queue.launch_binding(service.seat(name))
    except Exception:
        current = None
    if (not isinstance(proof, dict) or not isinstance(origin, dict) or origin != current
            or proof.get('pane') != origin.get('pid') or proof.get('pane_start') is None
            or proof.get('pane_start') != origin.get('start')):
        return "the caller's launch is not proved"
    return None


def _final(service, seat, meta, step, identifier, required, handoff, conversation, stall=None):
    """The check at the stop boundary itself (end_proof.last_check): everything again, with nothing yet ended."""
    def check(_seat, verb):
        check.ran = True
        try:
            reading(verb)
        except StopRefused:
            raise
        except Unproved as error:
            raise StopRefused(str(error)) from None
        except Exception as error:  # nothing has ended: a reading that fails here refuses, by its kind alone
            raise StopRefused(f'its final reading failed ({type(error).__name__})') from None

    def reading(verb):
        from . import idle
        if verb != (RESTART if step == RESTART else FRESH):
            raise StopRefused('the act at its stop is not the step that was bound')
        if launch_key(seat) != meta.get('target_launch'):
            raise StopRefused('its launch is not the one the request was filed against')
        if (refused := caller_proved(service, seat.ship, meta)) is not None:
            raise StopRefused(refused)
        data = episode(seat)
        if data is None or data.get('episode') != identifier or data.get('phase') != ACTING or data.get('step') != step:
            raise StopRefused('its episode changed before its stop')
        try:
            conditions(service, seat, launch=required)
        except Unproved as error:
            raise StopRefused(str(error)) from None
        record = seat.record()
        state = seat.harness.state(record) if record is not None else None
        if stall is not None:
            from . import stalled_restart
            try:
                if stalled_restart.admit(service, seat, state) != stall:
                    raise StopRefused('a newer step, or its record changed, before its stop')
            except stalled_restart.Refused as error:
                raise StopRefused(str(error)) from None
        elif (held := admitted(seat, (state, idle.check(state, explicit=True)))) is not None:
            raise StopRefused(held)
        if step == RESTART and (_record_name(seat) or '').removesuffix('.jsonl') != conversation:
            raise StopRefused('its joined conversation changed before its stop')
        destination(seat, step, conversation)  # the mode and target the act recorded, never its verb alone
        if step == FRESH and chosen_handoff(service, seat) != handoff:
            raise StopRefused('the handoff it would carry in full changed before its stop')
        check.launches = launches(seat)  # the launches on record at the stop: exactly one more must follow
    check.ran, check.launches = False, None
    return check


class StopRefused(ShipError):
    """The route's own check refused at the stop boundary: nothing of the old program was ended."""


def act(service, seat, meta) -> str:
    """The service's one decision for a filed request. Always an answer: it never waits in the queue."""
    if not is_desk(seat) or seat.name != meta.get('target'):
        return _refusal(seat, "the route serves this ship's own desk alone")
    if (refused := caller_proved(service, seat.ship, meta)) is not None:
        return _refusal(seat, refused)
    if (spent := _spent(service, seat, meta)) is not None:
        return spent if isinstance(spent, str) else _move_first(service, seat)
    step, identifier = meta.get('step'), meta.get('episode')

    def refuse(why, reason='refused'):
        if step == FRESH:  # a refused fresh start of the desk stays shown while it cannot hear (refused_fresh)
            from . import refused_fresh
            refused_fresh.record(seat, 'systems', reason, filed_against=meta.get('target_launch'))
        return _refusal(seat, why)

    if step not in (RESTART, FRESH) or not isinstance(identifier, str):
        return refuse('its step was not bound when it was filed')
    try:
        prior, required = _bound(seat, step, identifier)
        if launch_key(seat) != meta.get('target_launch'):
            raise Unproved('its launch is not the one the request was filed against')
        found = conditions(service, seat, launch=required)
    except Unproved as error:
        return refuse(str(error))
    from . import idle
    reading = idle.reading(seat, explicit=True, relaunch=True)
    stall = None
    if meta.get('stall') is not None:
        # A request that bound a stall is that stall's restart or nothing: its binding and its answer time are always
        # read again, whatever the ordinary reading says now. A turn that ended or changed since is refused, never
        # taken as an ordinary restart.
        if step != RESTART:
            return refuse('a stall binds its restart step alone')
        stall = _stall(service, seat, meta)
        if isinstance(stall, str):
            return refuse(stall)
    elif (held := admitted(seat, reading)) is not None:
        return refuse(held)
    handoff = None
    if step == FRESH:
        try:
            handoff = chosen_handoff(service, seat)
        except Unproved as error:
            return refuse(str(error))  # unavailable, never taken as none
    before = seat.launched()
    try:
        joined_record = getattr(seat.join(), 'record', None)  # one reading: the conversation and the identity alike
    except Exception:
        joined_record = None
    old = dict(record=joined_record.name if joined_record is not None else None,
               conversation=getattr(before, 'resume', None))
    if step == RESTART and old['record'] is None:
        return refuse('its joined conversation is unknown, so a restart cannot be bound to it')
    if prior is None and step == RESTART:
        try:
            prior = episode(seat)  # an ended or overtaken episode: its evidence is kept, not overwritten
        except Unproved:
            prior = None
    history = list((prior or {}).get('history', ())) + ([{k: v for k, v in prior.items() if k != 'history'}]
                                                          if prior else [])
    data = dict(format=VERSION, reason=REASON, episode=identifier, step=step, phase=ACTING,
                caller=meta['caller'], launch=found['launch'], at=_now().isoformat(), evidence=found,
                handoff=handoff, handoff_absent=step == FRESH and handoff is None, result_launch=None,
                before=dict(at=getattr(before, 'at', None), **old), history=history)
    if stall is not None:  # a stall's restart: its binding, and the service acting on it (stalled_restart.in_progress)
        from . import stalled_restart
        data.update(stall=stall, actor=stalled_restart.actor())
    _save(seat, data)  # before anything is ended: a cut after this reads as uncertain, never as permission
    state, _ = reading
    from .service import Service
    from .seat import TransitionBusy
    from .harness import resume_target
    from . import end_proof
    refusals = ((StopRefused, None), (TransitionBusy, 'its post was busy'), (end_proof.Held, 'input waits in its program'),
                (resume_target.Unproved, 'its conversation cannot be resumed'))
    conversation = (old['record'] or '').removesuffix('.jsonl') or None
    final = _final(service, seat, meta, step, identifier, required, handoff, conversation, stall)
    identity = pre_act_identity(seat, before, found['launch'], joined_record)  # tied to the action's own sample
    from contextlib import nullcontext
    from . import stalled_restart
    try:
        with (end_proof.stalled(stalled_restart.matcher(stall)) if stall is not None else nullcontext(),
              end_proof.last_check(final)):
            answer = Service._relaunch(service, seat, step == RESTART, reading=(state, None))
    except tuple(kind for kind, _ in refusals) as error:
        # Each is raised before anything of the old launch ends: at the stop boundary, or earlier.
        words = next((text or str(error)) for kind, text in refusals if isinstance(error, kind))
        _save(seat, {**data, 'phase': REFUSED, 'refusal': words})
        reason = ('post busy' if isinstance(error, TransitionBusy) else 'input waiting'
                  if isinstance(error, end_proof.Held) else 'refused')  # one fixed class, never its words
        return refuse(words, reason)
    except Exception as error:
        kind = exception_class(error)
        if not _same_episode(seat, data):
            return _left_as_is(service, seat, identifier, step, kind)
        outcome = (_refused_under_claim(seat, identity, data, kind) if not final.ran and identity is not None
                   else NOT_PROVED)
        if outcome == REFUSED:
            return refuse(f'an unnamed failure before the stop ({kind})')  # a fresh one is kept for its own launch
        # The claim is released here. A different episode seen under it, or one changed or unreadable since (a busy
        # claim, a failed proof or an error included), is never written over: it is left as it is, and told.
        if outcome == CHANGED or not _same_episode(seat, data):
            return _left_as_is(service, seat, identifier, step, kind)
        return _uncertain(seat, {**data, 'exception': kind}, 'the act did not finish; the old program may have ended')
    if answer is None or answer.startswith('refused:'):
        wait = getattr(service, 'request_wait', None)
        label = wait[1] if isinstance(wait, tuple) and isinstance(wait[1], str) else 'it was refused'
        _save(seat, {**data, 'phase': REFUSED, 'refusal': label})
        from . import refused_fresh
        return refuse(label, refused_fresh.classify(wait[0] if isinstance(wait, tuple) else None, label))
    if not final.ran:
        return _uncertain(seat, data, 'its final check at the stop did not run')  # a stop path outside end_proof
    if not _same_episode(seat, data):
        return _left_as_is(service, seat, identifier, step, None)
    _save(seat, {**data, 'phase': PENDING, 'launches_at_stop': final.launches})
    return readback(seat, answer)


def _stall(service, seat, meta):
    """The restart step's stall: the binding filed with the request, proved again now on the reader's own reading
    (stalled_restart.record_now, never the idle reading, whose rebuilt state has dropped the reader's mark) and within
    ANSWER_SECONDS of its filing; else why not, in fixed words. Never a stall the request did not bind."""
    from . import stalled_restart
    from .servicectl import ANSWER_SECONDS
    asked = _aware(meta.get('created_at'))
    if asked is None or not 0 <= (_now() - asked).total_seconds() <= ANSWER_SECONDS:
        return 'its stall was not read within its answer time'
    try:
        stall = stalled_restart.admit(service, seat, stalled_restart.record_now(seat))
    except stalled_restart.Refused as error:
        return f'it is not proved stalled: {error}'
    if stall != meta['stall']:
        return 'its stall changed since the request was filed'
    return stall


def launches(seat) -> list[str]:
    """The launch times on the desk's launch history (trusted record-launches.jsonl), read-only. Raises Unproved."""
    from . import trusted_files
    path = seat.trusted / trusted_files.LAUNCHES
    try:
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, UnicodeError):
        raise Unproved('its launch history cannot be read') from None
    return [row['at'] for row in rows if isinstance(row, dict) and isinstance(row.get('at'), str)]


def _spent(service, seat, meta):
    """At a spent subscription (its current pool walled, another named): True, for the move first; a refusal's words
    where that cannot be read, or the desk is not proved unable to hear on the launch the request was filed against;
    None where its pool is not spent, so that the restart and fresh steps go on as ever. Idle or not: a turn the
    limit refused is one shape the move may pass, never a condition of it."""
    from . import quota
    if len(getattr(seat.spec, 'pools', ())) < 2:
        return None
    try:
        walled = quota.current_walled(seat, service.ledger)
    except Exception as error:  # an unread limit is not a spent one, and not a free one: nothing is acted on
        return _refusal(seat, f'its subscription limit could not be read ({type(error).__name__})')
    if not walled:
        return None
    try:
        if meta.get('target_launch') is None:
            raise Unproved('its launch was not bound when it was filed')
        conditions(service, seat, launch=meta['target_launch'])
    except Unproved as error:
        return _refusal(seat, str(error))
    return True


def _move_first(service, seat) -> str:
    """qd recover's first step at a spent subscription: the same pool move the service makes at a wall, by its own
    destination, holds and mutation (Service._wall_move_reading, quota.destination, Service._move_at_break), proved
    again at its last boundary and resuming the conversation. Its answer is the move, or why it did not happen:
    never a restart or a fresh start after it, since either would meet the same spent subscription."""
    from . import quota, recovery, relaunch_intent, resting_failover
    from .service import Service
    source, before = seat.pool.name, seat.launched()
    after = 'no restart or fresh start at a spent subscription'
    if getattr(seat, 'withdrawn_pool', None) is not None:
        return _refusal(seat, f'its pool {source} is spent and its move is withdrawn; {after}')
    if resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
        return _refusal(seat, f'its pool {source} is spent and a resting move holds it; {after}')
    if not seat.is_up:
        return _refusal(seat, f'its pool {source} is spent and it is down; {after}')
    if (reason := recovery.held(seat)) or relaunch_intent.pending(seat):
        return _refusal(seat, f'its pool {source} is spent and {reason or "a relaunch is pending"}; {after}')
    hold, allowance = Service._wall_move_reading(service, seat)
    if hold is not None:
        return _refusal(seat, f'its pool {source} is spent and its move waits: {hold.reason}; {after}')
    target, why = quota.destination(service.ledger, seat, lambda name: service.known_open(seat, name))
    if target is None:
        return _refusal(seat, f'its pool {source} is spent and no other subscription it names is open'
                              + (f' ({why})' if why else '') + f'; {after}')
    try:
        Service._move_at_break(service, seat, target, allowance=allowance, recheck=True)
    except Exception as error:  # the move's own holds and refusals: answered, never followed by another step
        return _refusal(seat, f'its move to {target} did not happen ({exception_class(error)}); {after}')
    current = seat.launched()
    if current is None or current == before or getattr(current, 'pool', None) != target:
        return _refusal(seat, f'its move to {target} did not pass its last check; {after}')
    return f'{seat.name}: moved to pool {target} from its spent {source}, resuming its conversation'


def _record_name(seat) -> str | None:
    try:
        joined = seat.join()
    except Exception:
        return None
    record = getattr(joined, 'record', None)
    return record.name if record is not None else None


def exception_class(error) -> str:
    """The exception's class name alone, bounded and safe to display: never its text."""
    name = type(error).__name__
    return name if name.isidentifier() and name.isascii() and len(name) <= 64 else 'Exception'


def pre_act_identity(seat, launched, launch, record):
    """The action's own sample, read once by the act: its launch (as the conditions bound it), the process start,
    the live pane, the joined record's file, and proof that this act's stop will run end_proof's own check. That
    needs end_proof wanted and no outer proof already standing on the seat, which would let _input_proved skip it.
    None where any of it cannot be read: then no unnamed failure can count as refused."""
    import os
    from . import compaction, end_proof
    try:
        pane = seat.pane()
        if (launched is None or launch is None or compaction.key_for(launched) != launch
                or pane is None or pane.dead or (pane.id, pane.pid) != (launched.pane, launched.pid)
                or not getattr(launched, 'start', None) or record is None or not end_proof.wanted()
                or getattr(seat, '_end_proof', None) is not None):
            return None
        info = os.stat(record)
        return dict(launch=launch, start=str(launched.start), pane=(pane.id, pane.pid),
                    record=(str(record), info.st_dev, info.st_ino))
    except Exception:
        return None


def _absent(path) -> bool:
    """Positive absence alone: a stat that finds nothing. A file there, or any other error reading it, is not absent."""
    import os
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def nothing_ended(seat, identity) -> bool:
    """Positive proof, read now, that no stop began and none remains in flight, and that the action's own launch runs
    on with its own record. Any reading that fails or is ambiguous is False: unknown never counts as absent."""
    import os
    from . import compaction, relaunch_intent, trusted_files
    from .seat import process_alive
    try:
        if not all(_absent(seat.trusted / name) for name in (
                trusted_files.RETIRING, trusted_files.REFUSED_RELAUNCH, trusted_files.JAIL_STOPPING)):
            return False  # a retirement, a refused relaunch, a sandbox stop, or a marker that cannot be read
        if relaunch_intent.pending(seat):
            return False  # a relaunch intent, or one that cannot be read
        launched, pane = seat.launched(), seat.pane()
        joined = getattr(seat.join(), 'record', None)
        if (launched is None or compaction.key_for(launched) != identity['launch']
                or str(launched.start) != identity['start'] or pane is None or pane.dead
                or (pane.id, pane.pid) != identity['pane'] or not process_alive(launched.pid, launched.start)
                or joined is None):
            return False
        info = os.stat(joined)
        return (str(joined), info.st_dev, info.st_ino) == identity['record']
    except Exception:
        return False


CHANGED, NOT_PROVED = 'changed', 'not-proved'  # the outcomes of _refused_under_claim besides REFUSED


def _refused_under_claim(seat, identity, data, kind) -> str:
    """Under the desk's own lifecycle claim, taken without waiting and held across every final reading: the stop
    markers, the identity, the same-episode comparison and the REFUSED write. REFUSED when written; CHANGED when the
    episode under the claim is another or unreadable (nothing written); NOT_PROVED for a busy claim or any doubt."""
    from . import lifecycle
    try:
        with lifecycle.claim(seat.ship.runtime, seat.name, wait=0):
            if not _same_episode(seat, data):
                return CHANGED
            if not nothing_ended(seat, identity):
                return NOT_PROVED
            _save(seat, {**data, 'phase': REFUSED, 'refusal': f'an unnamed failure before the stop ({kind})',
                         'exception': kind})
            return REFUSED
    except Exception:
        return NOT_PROVED


def _same_episode(seat, data) -> bool:
    """The saved action's own episode still stands, whole: never write over another or an unreadable one."""
    try:
        return episode(seat) == data
    except Unproved:
        return False


LEFT = 'desk-recovery-left'
LEFT_QUEUE = 'desk-recovery-left.json'  # in the desk's trusted folder: each left-as-is step still to be told, oldest first


def left_queue_path(seat):
    return seat.trusted / LEFT_QUEUE


def _left_entry(entry):
    """A queued step, validated, or None: its episode id, a fixed step and a bounded class (or none) alone."""
    if not isinstance(entry, dict) or set(entry) != {'episode', 'step', 'class'}:
        return None
    identifier, step, kind = entry['episode'], entry['step'], entry['class']
    # Any episode the act accepts: a string, as act checks it, with no cutoff of its own; it is never in the words.
    if not isinstance(identifier, str) or step not in (RESTART, FRESH):
        return None
    if kind is not None and not (isinstance(kind, str) and kind.isidentifier() and kind.isascii() and len(kind) <= 64):
        return None
    return dict(episode=identifier, step=step, **{'class': kind})


def _left_queue(seat) -> list:
    data = _read(left_queue_path(seat))  # Unproved when it cannot be read: never taken as empty
    if data is None:
        return []
    if not isinstance(data.get('pending'), list):
        raise Unproved('its left-as-is queue is not in its form')
    return data['pending']


def _left_save(seat, pending) -> None:
    durable.replace_file(left_queue_path(seat), json.dumps(dict(format=VERSION, pending=pending), sort_keys=True) + '\n')


def _left_words(seat, entry) -> str:
    kind = entry['class']
    return (f"{seat.name}: {REASON}: recovery {entry['step']} uncertain{f' ({kind})' if kind else ''}; its episode "
            'changed or cannot be read and was left as it is; not repeated.')


def _left_recipients(seat) -> list:
    return sorted(spec.name for spec in seat.ship.seats.values() if spec.role in ('systems', 'captain'))


def left_alarm(service, seat) -> None:
    """Tell each queued left-as-is step to the systems and captain seats through the one alarm journal, oldest first.
    alarms.notify saves its reports before it publishes and never repeats one it filed; a step leaves the queue only
    once every recipient's report is published, so a later step never overwrites an earlier one's pending reports.
    A busy post raises (ship_locks.Busy) with nothing changed, and the next pass tries again. An entry not in its form
    is kept as found, never told and never dropped, and named in the service log on each pass."""
    from . import alarms, compaction
    pending, index, kept = _left_queue(seat), 0, 0
    while index < len(pending):
        entry = _left_entry(pending[index])
        if entry is None:
            kept, index = kept + 1, index + 1
            continue
        key = [entry['episode'], entry['step'], 'left-as-is', entry['class']]
        recipients = _left_recipients(seat)
        alarms.notify(service, seat.name, True, key, _left_words(seat, entry), channel=LEFT, ship=seat.ship,
                      initial=recipients)
        journal = alarms.load(seat.ship.runtime, seat.name, LEFT)
        filed = {compaction.decode(intent).to for intent in journal['reports']
                 if compaction.decode(intent).id in journal.get('published', [])}
        if journal['key'] != key or not set(recipients) <= filed:
            break  # some recipient still waits for its report: the next pass tries again
        pending = pending[:index] + pending[index + 1:]
        _left_save(seat, pending)
    if kept and callable(log := getattr(service, 'log', None)):
        log('held', step='desk-recovery-left', seat=seat.name, reason=f'{kept} queued step(s) not in their form; kept')


def _left_as_is(service, seat, identifier, step, kind) -> str:
    """Uncertain, with the episode another's or unreadable: never written over. The step is queued durably first,
    before any recipient's post is asked for, then told to the systems and captain seats (left_alarm), outside any
    lock, with the step and class alone; whatever a busy post holds back, the service's next pass tells."""
    entry = _left_entry(dict(episode=identifier, step=step, **{'class': kind}))
    log = getattr(service, 'log', None)
    if entry is None and callable(log):  # never skipped in silence
        log('held', step='desk-recovery-left', seat=seat.name, reason='its step could not be queued in its form')
    try:
        if entry is not None:
            pending = _left_queue(seat)
            if not any(_left_entry(item) == entry for item in pending):
                _left_save(seat, [*pending, entry])
        left_alarm(service, seat)
    except Exception as error:
        from . import ship_locks
        if isinstance(error, ship_locks.Busy):
            from . import service_wait
            service_wait.defer(service)
        elif callable(log):
            log('error', step='desk-recovery-left', seat=seat.name, error=type(error).__name__)
    return (f"{seat.name}: {REASON}: its {step} is uncertain{f' ({kind})' if kind else ''}; its episode changed or "
            'cannot be read, so it is left as it is and nothing is repeated.')


def _validated(data):
    """One validated reading of an episode's uncertainty: (step, class or None), or None where it holds none."""
    if not isinstance(data, dict) or 'uncertain' not in data or data.get('step') not in (RESTART, FRESH):
        return None
    kind = data.get('exception')
    kind = kind if isinstance(kind, str) and kind.isidentifier() and kind.isascii() and len(kind) <= 64 else None
    return data['step'], kind


def _stall_interrupted(data) -> bool:
    """A stall's restart step left acting by a service no longer acting on it. An ordinary step is never read so."""
    from . import stalled_restart
    return (isinstance(data, dict) and data.get('step') == RESTART and isinstance(data.get('stall'), dict)
            and stalled_restart.interrupted(data))


def status_words(seat) -> str | None:
    """The independent status line's words while a recovery's outcome is unknown, from one validated reading."""
    try:
        data = episode(seat)
    except Unproved:
        return f'{seat.name}: recovery episode unreadable'
    if isinstance(data, dict) and data.get('phase') == ACTING and isinstance(data.get('stall'), dict):
        from . import stalled_restart
        if stalled_restart.in_progress(data):
            return f'{seat.name}: recovery restart of a stall in progress'
        return f'{seat.name}: recovery restart of a stall interrupted; uncertain; not repeated'
    found = _validated(data)
    if found is None or data.get('phase') != UNCERTAIN:
        return None
    step, kind = found
    return f"{seat.name}: recovery {step} uncertain{f' ({kind})' if kind else ''}; not repeated"


ALARM = 'desk-recovery'


def alarm(service, seat) -> None:
    """One report to the systems and captain seats for each uncertain step, from one validated reading. It stands while
    the episode keeps that uncertainty, even once a rearmed watch has ended it, so a pass that comes late still
    reports it; a new episode clears it. An unreadable episode is unknown: it neither files nor clears."""
    from . import alarms
    try:
        data = episode(seat)
    except Unproved:
        data = alarms.UNKNOWN
    found = None if data is alarms.UNKNOWN else _validated(data)
    if data is alarms.UNKNOWN:
        key, body = alarms.UNKNOWN, None
    elif found is None:
        key, body = None, None
    else:
        step, kind = found
        key = [data.get('episode'), step, 'uncertain', kind]
        body = (f"{seat.name}: {REASON}: recovery {step} uncertain{f' ({kind})' if kind else ''}; not repeated. "
                'Read it back with qd watch.')
    recipients = [spec.name for spec in seat.ship.seats.values() if spec.role in ('systems', 'captain')]
    alarms.notify(service, seat.name, True, key, body, channel=ALARM, ship=seat.ship,
                  initial=recipients if found is not None else [])


def _uncertain(seat, data, why) -> str:
    _save(seat, {**data, 'phase': UNCERTAIN, 'uncertain': why})
    return (f'{seat.name}: {REASON}: its {data["step"]} is uncertain ({why}); it is not repeated by itself. '
            f'Read {seat.name} back with qd watch before anything more.')


INLINE_HANDOFF = 'qd > your handoff, in full; read it first\n'  # carriage_plan.build's own words
FILE_HANDOFF = re.compile(r'qd > read (.+)/handoff\.txt whole first, before acting; it is your handoff')
INDEX_START = '\nqd > open threads: '  # carriage_plan.build: the instructions that begin the index account
HEADER_BYTES = 4096


def carried_in_full(seat, launched):
    """From the new launch's own opening argument: (True, short) of the handoff it typed in full, (True, None) where
    that opening proves it carried none, or (False, None) where no proof can be read here.

    Only the framework's opening argument counts, the one that begins with this seat's briefed header, and only the
    part before its index begins: subjects in the index and every other argument are never read. A handoff file is
    only this seat's own carried generation's handoff.txt, a regular file and no link, and only its first bytes are
    read, for its header line."""
    from pathlib import Path
    import os
    import stat as stat_module
    lead = f'qd > briefed as {seat.name}, '
    openings = [part for part in (getattr(launched, 'argv', None) or ()) if isinstance(part, str)
                and part.startswith(lead)]
    if len(openings) != 1 or INDEX_START not in openings[0]:
        return False, None  # no single opening of the framework's, or one with no index account
    before = openings[0].split(INDEX_START, 1)[0]
    if INLINE_HANDOFF in before:
        header = before.split(INLINE_HANDOFF, 1)[1].split('\n', 1)[0]
    else:
        found = [match for line in before.split('\n') if (match := FILE_HANDOFF.fullmatch(line))]
        if len(found) > 1 or any(line.startswith('qd > read ') and 'handoff.txt' in line and not FILE_HANDOFF.fullmatch(line)
                                 for line in before.split('\n')):
            return False, None  # a malformed marker proves nothing
        if not found:
            return True, None
        parent = Path(found[0].group(1))
        carried = Path(seat.folder) / 'carried'
        if (parent.parent != carried or len(parent.name) != 24
                or any(c not in '0123456789abcdef' for c in parent.name)):
            return False, None  # not this seat's own carried generation
        target = parent / 'handoff.txt'
        try:
            for path in (carried, parent, target):
                if stat_module.S_ISLNK(os.lstat(path).st_mode):
                    return False, None
            if not stat_module.S_ISREG(os.lstat(target).st_mode):
                return False, None
            descriptor = os.open(target, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
            try:
                head = os.read(descriptor, HEADER_BYTES)
            finally:
                os.close(descriptor)
            if b'\n' not in head:
                return False, None  # no complete header line within the bounded read
            header = head.split(b'\n', 1)[0].decode('utf-8', 'strict')  # the header alone; the body is never decoded
        except (OSError, UnicodeError):
            return False, None
    match = re.fullmatch(rf'qd > order from {re.escape(seat.name)} · ([a-z]{{3}}-[0-9a-f]+)(?: · .*)?', header)
    return (True, match.group(1)) if match else (False, None)


def chosen_handoff(service, seat) -> str | None:
    """The handoff an unbound fresh start of this desk carries in full, chosen as Seat._carry chooses it: the current
    reply to its compaction request where one is required, else its newest open self-order, a marked one preferred.
    None only where a complete store reading proves there is none. Raises Unproved."""
    from . import compaction
    try:
        chosen = seat._carry_selection(service.store, service.attempts)
        roots, refused = chosen.selection.roots, chosen.refused
        reply = compaction.current_reply(seat, service.store, roots, refused)
        if reply.required:
            handoff = reply.handoff
        else:
            handoff = seat._newest_self_order(roots, set(refused) | set(reply.excluded), prefer_marked=True)
        complete = service.store.inventory_complete() and service.attempts.inventory_complete()
    except Exception:
        raise Unproved('the handoff it would carry cannot be read') from None
    if handoff is None and not complete:
        raise Unproved('its post inventory is incomplete, so no absence of a handoff is proved')
    return handoff.id if handoff is not None else None


def destination(seat, step, conversation) -> None:
    """The destination the act recorded before retiring anything (relaunch_intent.record_destination): a resume of
    exactly the joined conversation for a restart, a new conversation for a fresh start. Raises StopRefused."""
    from . import relaunch_intent
    runtime = seat.ship.runtime
    try:
        intent = relaunch_intent.read(runtime, relaunch_intent.path(runtime, seat.name).name, {seat.name})
    except Exception:
        raise StopRefused('no destination of the act is recorded') from None
    resume, target = intent.get('resume'), intent.get('target')
    if not isinstance(intent.get('destination'), dict):
        raise StopRefused('no destination of the act is recorded')
    if step == RESTART:
        if resume is not True or not isinstance(target, dict) or target.get('id') != conversation:
            raise StopRefused('its recorded destination is not a resume of its joined conversation')
    elif resume is not False or target is not None:
        raise StopRefused('its recorded destination is not a new conversation')


def readback(seat, answer: str | None = None) -> str:
    """Prove the step by what the desk now runs: its live pane and process, and the record it has joined.

    Where the program has not joined its record yet, the readback stays pending and is finished later without
    replaying anything (complete). A changed launch with no record proves nothing."""
    from .seat import process_alive
    data = episode(seat)
    before = data['before']
    after = seat.launched()
    pane = seat.pane()
    if after is None or after.at == before['at']:
        return _uncertain(seat, data, 'no new launch reads back')
    if pane is None or pane.dead or (pane.id, pane.pid) != (after.pane, after.pid) or not process_alive(
            after.pid, getattr(after, 'start', None)):
        return _uncertain(seat, data, 'its new pane or process does not read back alive')
    try:
        now_on_record = launches(seat)
    except Unproved:
        return _uncertain(seat, data, 'its launch history cannot be read')
    since = data.get('launches_at_stop')
    if not isinstance(since, list):
        return _uncertain(seat, data, 'its launch history at the stop is not known')
    new = [at for at in now_on_record if at not in since]
    if len(new) > 1 or new and new[0] != after.at:
        return _uncertain(seat, data, 'another launch came between: it is not this step\'s alone')
    if not new:
        return _pending(seat, data, launch_key(seat))  # its launch is not on its history yet
    record = _record_name(seat)
    key = launch_key(seat)
    if data['step'] == RESTART:
        resumed = (before['record'] or '').removesuffix('.jsonl') or before['conversation']
        if after.resume is None or after.resume != resumed:
            return _uncertain(seat, data, 'the new launch is not on the same conversation')
        if record is None:
            return _pending(seat, data, key)
        if record != before['record']:
            return _uncertain(seat, data, 'its joined record is not the conversation it continued')
    else:
        if after.resume is not None:
            return _uncertain(seat, data, 'the new launch is not on a new conversation')
        if record is None:
            return _pending(seat, data, key)
        if record == before['record']:
            return _uncertain(seat, data, 'its joined record is the old conversation')
        known, short = carried_in_full(seat, after)
        if not known:
            return _uncertain(seat, data, 'its opening cannot be read back')
        if short != (post.short_of(data['handoff']) if data['handoff'] else None):
            return _uncertain(seat, data, 'its opening did not carry the chosen handoff in full')
    _save(seat, {**data, 'phase': PROVED, 'result_launch': key, 'record': record})
    carried = (f"on its newest handoff {data['handoff']}" if data['handoff'] else 'with no handoff of its own')
    done = 'restarted, keeping its conversation' if data['step'] == RESTART else f'started fresh {carried}'
    return f'{seat.name}: {REASON}: {done}; read back on its new launch.' + (f'\n{answer}' if answer else '')


def _pending(seat, data, key) -> str:
    _save(seat, {**data, 'phase': PENDING, 'result_launch': key})
    return (f'{seat.name}: {REASON}: its {data["step"]} ran; its readback waits for the new launch to join its record, '
            'and is finished without repeating anything.')


def complete(seat) -> None:
    """Finish a pending readback, on the launch it was pending on; nothing is replayed. A stall's restart that its
    service left acting is made uncertain, keeping all it recorded (stalled_restart.interrupted)."""
    try:
        data = episode(seat)
    except Unproved:
        return
    if _stall_interrupted(data):
        from . import stalled_restart
        _uncertain(seat, {**data, 'interrupted': True}, stalled_restart.INTERRUPTED)
        return
    if data is None or data.get('phase') != PENDING:
        return
    current = launch_key(seat)
    if data.get('result_launch') is not None and current != data['result_launch']:
        _uncertain(seat, data, 'its launch changed before its readback finished')
        return
    readback(seat)
