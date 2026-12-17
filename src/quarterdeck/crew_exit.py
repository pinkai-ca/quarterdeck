"""One automatic relaunch of a crew seat whose program ended with no act of the ship behind it.

A crew seat (not a person's session, not a hand or the desk, not temporary) declared up = true whose launch's process
is proved gone, with seat_exit's own observation of that exact launch recorded as not intentional and nothing planned
behind it (seat_exit._planned False), is relaunched once by the ship, on qd up's own path: its conversation resumed
where it can be proved, otherwise one fresh start. A relaunch is one restart or one fresh start, never several.

No attempt is made without positive evidence: seat_exit's one alarm for exactly this launch published, and, under the
seat's lifecycle claim, the same evidence read again, no hold, the ship's server still proved alive and the launch's
own pane not alive. The attempt is charged before any effect, in a service-owned journal outside the seat's own
folder, keyed by the dead launch's identity (seat_exit._identity). A crash after the charge still counts; an attempt
whose outcome was never written is never repeated, and is reported once.

The automatic successor is the launch read under the effect's own claim, whatever the start said (an error after a
start, or a program that died at once): proved ours. A second unplanned loss of it within WINDOW of its start is
never relaunched: the journal stops on that identity, which holds across a service restart, and Systems is told by
seat_exit's one alarm for that identity, never by a second one here. Where the outcome is ambiguous (never confirmed,
or a fresh start read under a later claim) any launch started after the charge and lost within WINDOW of it stops
the same way. An attempt that proved no launch of its own leaves a later launch to whoever made it: its loss, like a
loss after the window or of a later act's launch, is a new first exit.

Nothing is relaunched under any hold of the ship (holds): a retirement in any form, a refused relaunch or
conversation, a held sandbox, a pending relaunch, server choice, handoff or fresh start, a resting or recovery hold,
a write bound, a rollout or endpoint or resume hold, or a lifecycle request queued. A ship server that is not proved
alive, or whose recovery stopped or holds a note, is server_recovery's alone (server_owns): this rule does nothing then.
An unreadable reading holds. The pass runs as its own service step, after the delivery pass and outside every
lifecycle claim it does not take itself, so no lifecycle claim is ever nested.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from . import durable
from .ship import ShipError

FORMAT = 1
WINDOW = timedelta(minutes=10)  # from the proved automatic successor's start
KIND = 'exit-recovery'
# WAITING: held before any charge (no attempt used; tried again once the hold lifts). Every other state follows
# the one charge: ATTEMPTING until its outcome, then RELAUNCHED, REFUSED, FAILED or UNCONFIRMED; STOPPED on a second loss.
WAITING, ATTEMPTING, RELAUNCHED, REFUSED, FAILED, UNCONFIRMED, STOPPED = (
    'waiting', 'attempting', 'relaunched', 'refused', 'failed', 'unconfirmed', 'stopped')
STATES = frozenset({WAITING, ATTEMPTING, RELAUNCHED, REFUSED, FAILED, UNCONFIRMED, STOPPED})


def path(runtime: Path, name: str) -> Path:
    return runtime / 'recovery' / 'crew-exit' / f'{name}.json'


def read(runtime: Path, name: str) -> dict | None:
    """The saved journal; absent is None. Malformed raises: it is never read as absent."""
    try:
        data = json.loads(path(runtime, name).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError):
        raise ShipError(f'{name}: crew exit recovery journal unreadable') from None
    if (not isinstance(data, dict) or data.get('format') != FORMAT or data.get('state') not in STATES
            or not isinstance(data.get('dead'), list) or not isinstance(data.get('at'), str)
            or not isinstance(data.get('reported', []), list)
            or data.get('successor') is not None and not isinstance(data.get('successor'), list)
            or data.get('stopped') is not None and not isinstance(data.get('stopped'), list)
            or type(data.get('successor_proved', False)) is not bool):
        raise ShipError(f'{name}: crew exit recovery journal unreadable')
    data.setdefault('reported', [])
    return data


def save(runtime: Path, name: str, data: dict) -> None:
    target = path(runtime, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, json.dumps(data, sort_keys=True) + '\n')


def now() -> datetime:
    return datetime.now(timezone.utc)


def scope(seat) -> bool:
    """A crew seat this rule serves: not a person's, not a hand or the desk, not temporary, declared up."""
    spec = getattr(seat, 'spec', None)
    session = getattr(seat, 'session', None)
    return bool(spec is not None and session is not None and hasattr(seat, 'trusted')
                and not getattr(session, 'human', True) and spec.role not in ('hand', 'desk')
                and not getattr(spec, 'temporary', False) and spec.up is True)


def _moment(text) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else None


def second_exit(journal: dict | None, row: dict) -> bool:
    """Whether this loss ends the one attempt's own successor within WINDOW, so that it stops and is never relaunched.

    The automatic successor is proved when it was read under the same lifecycle claim as the effect (successor_proved):
    then only that identity counts, from its own start. Where the outcome is ambiguous (an attempt never confirmed, or
    a successor read under a later claim, after a fresh start on its own claim), any launch started at or after the
    charge counts, from the charge: a person's act in between cannot be told apart, so it stops too, the safe way.
    A moment that cannot be read counts as within: an uncertain second loss stops, it is never relaunched again."""
    if journal is None or journal.get('dead') == row['identity'] or journal.get('state') == WAITING:
        return False
    identity = row['identity']
    if journal.get('successor') is not None and journal.get('successor_proved'):
        if journal['successor'] != identity:
            return False  # not ours: a later act's launch, or a launch after its proved successor
        started = _moment(journal.get('successor_at'))
    elif journal.get('state') in (ATTEMPTING, UNCONFIRMED) or journal.get('successor') is not None:
        charged = _moment(journal.get('at'))
        launched = _moment(identity[3]) if isinstance(identity, list) and len(identity) == 4 else None
        if charged is not None and launched is not None and launched < charged:
            return False  # started before the charge: not its successor
        started = charged
    else:
        return False  # its attempt proved no launch of its own: a later launch is someone else's
    ended = _moment(row.get('died')) or _moment(row.get('observed_at'))
    if started is None or ended is None or ended < started:
        return True
    return ended - started < WINDOW


def words(seat, row: dict, journal: dict | None) -> str:
    """The one alarm's words for this launch identity: fixed by durable evidence, the same on every pass."""
    if second_exit(journal, row) or journal is not None and journal.get('stopped') == row['identity']:
        return (f'seat {seat.name} ended again within ten minutes of its automatic relaunch; left down for Systems: '
                f'qd up {seat.name}')
    return f'seat {seat.name} ended unexpectedly with no qd act; the ship relaunches it once unless a hold stands'


def server_owns(service) -> str | None:
    """Why a lost launch is the whole-server recovery's and not this rule's (server_recovery owns a server that is
    gone, unknown, or whose recovery stopped or holds a note); None while the ship's server is proved alive and its
    recovery holds nothing. Unreadable is owned: never relaunched one seat at a time."""
    from . import server_recovery
    try:
        state = server_recovery.read(service.ship.runtime)
        if state['stopped'] or state['unknown']:
            return 'the ship server recovery owns the ship'
        gone, why = server_recovery.server_gone(service.tmux)
    except Exception as error:
        return f'the ship server could not be read ({type(error).__name__})'
    return None if gone is False else why


def _handoff_hold(seat) -> str | None:
    """A conversation handoff the ship holds for this seat: one waiting or starting, or a size renewal's claim not yet
    done (its fresh start in hand, or unconfirmed), or a superseded size request whose renewal is recorded and still
    to be decided by that claim. An unreadable state raises, and holds."""
    from . import fresh_handoff
    data = fresh_handoff.load(seat.ship.runtime, seat.name)
    if data is None:
        return None
    if data['phase'] in ('waiting', 'starting'):
        return 'a handoff for its next conversation is pending'
    if data.get('claim') is not None and data['phase'] != 'done':
        return f"its size renewal's fresh start is {'unconfirmed' if data['phase'] == 'failed' else 'in hand'}"
    if data['phase'] == 'superseded' and data.get('renewal') is not None:
        return 'its size renewal is still to be decided'
    return None


def holds(seat) -> str | None:
    """Why the ship leaves this seat down, or None. Each reading fails closed: one that cannot be read holds."""
    from . import compaction, program_rollout, refused_fresh, relaunch_intent, resting_failover, server_recovery
    from . import write_bound
    name, runtime = seat.name, seat.ship.runtime
    try:
        for reason in (server_recovery.down_hold(seat), server_recovery.refused_hold(seat)):
            if reason is not None:
                return reason
        if (reason := relaunch_intent.held(seat)) is not None:  # recovery, refusal, retirement, write bound, jail
            return f'{name} stays down: {reason}'
        if relaunch_intent.pending(seat) or relaunch_intent.pending_server_choice(seat.ship, name):
            return f'{name} stays down: a relaunch of it is already in progress'
        if resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
            return f'{name} stays down: a pool move of it is unfinished'
        if (reason := _handoff_hold(seat)) is not None:
            return f'{name} stays down: {reason}'
        if compaction.lifecycle_pending(runtime, name):
            return f'{name} stays down: a lifecycle request for it is queued'
        for reason in (write_bound.reason(runtime, name), refused_fresh.words(seat), program_rollout.launch_held(seat),
                       seat.local_endpoint_hold(), seat.route_resume_hold()):
            if reason is not None:
                return f'{name} stays down: {reason.removeprefix(f"{name}: ")}'
    except Exception as error:  # an unreadable reading holds
        return f'{name} stays down: its holds could not be read ({type(error).__name__})'
    return None


def _report(service, journal: dict, key: str, text: str) -> None:
    """The one outcome of this identity's attempt, to the systems seats (or the desk), once: never on every pass.
    The loss itself is seat_exit's one alarm; this is never a second alarm for it."""
    from . import alarms
    if key in journal['reported']:
        return
    ship = service.ship
    desks = [spec.name for spec in ship.seats.values() if spec.role == 'desk']
    for name in alarms.systems(service) or desks:
        service.store.new('report', 'ship', name, text)
    journal['reported'].append(key)


def _candidate(seat):
    """The dead launch and its observation where this rule may act: the recorded row is the current launch's, logged,
    not intentional, its process proved gone, and nothing planned behind it. None otherwise."""
    from . import seat_exit
    row = seat_exit._saved(seat)
    if row is None or row['intentional'] or not row.get('logged'):
        return None
    launch = seat.launched()
    if launch is None or seat_exit._identity(launch) != row['identity']:
        return None  # taken down, or relaunched since: not this rule's
    if not seat_exit._gone(launch) or seat_exit._planned(seat, launch) is not False:
        return None
    return launch, row


def _alarmed(seat, identity) -> bool:
    """Positive evidence that seat_exit's one alarm for exactly this launch was published: no attempt without it (an
    observation still uncertain, or one cleared since, never raised it)."""
    from . import alarms, seat_exit
    try:
        saved = alarms.load(seat.ship.runtime, seat.name, seat_exit.CHANNEL)
    except Exception:
        return False
    return saved.get('key') == identity and bool(saved.get('published'))


def _live_pane(seat, launch) -> bool:
    """Whether a pane contradicts the loss: the launch's own pane alive. A pane that cannot be read contradicts it."""
    try:
        pane = seat.pane()
    except Exception:
        return True
    return pane is not None and not pane.dead and (pane.id, pane.pid) == (launch.pane, launch.pid)


def _launched_after(seat, identity):
    """The seat's launch now, if it is not the dead one: (identity, at), else None. An unreadable launch raises."""
    from . import seat_exit
    launch = seat.launched()
    if launch is None or seat_exit._identity(launch) == identity:
        return None
    return seat_exit._identity(launch), launch.at


def pass_once(service, seats) -> list[str]:
    """One service pass over the crew seats in scope, outside the delivery pass and every lifecycle claim. Each seat
    is read on its own: one seat's unreadable evidence never keeps another from its recovery. Returns what it did,
    one line per seat whose journal changed or whose reading failed."""
    done, owned = [], []
    for seat in seats:
        try:
            if not scope(seat):
                continue
            outcome = _one(service, seat, owned)
        except Exception as error:
            outcome = f'{getattr(seat, "name", "?")}: {type(error).__name__}: {str(error)[:200]}'
        if outcome:
            done.append(outcome)
    return done


def _new(identity, state, **more) -> dict:
    return dict(format=FORMAT, dead=identity, state=state, at=now().isoformat(), successor=None, successor_at=None,
                successor_proved=False, stopped=None, reported=[], **more)


def _one(service, seat, owned: list) -> str | None:
    from . import fresh_handoff, relaunch_intent
    from .harness import resume_target
    runtime, name = seat.ship.runtime, seat.name
    try:
        journal = read(runtime, name)
    except ShipError:
        if _candidate(seat) is None:
            return None  # nothing to decide: it is named once a loss stands
        raise  # a loss stands and its journal cannot be read: held, named by the service
    if journal is not None and journal['state'] == ATTEMPTING:
        # Charged by an earlier service whose outcome was never written (it stopped mid-way). Every attempt this
        # service makes is settled before _one returns, so this one is not running: never repeated, told once. An
        # interrupted relaunch section is finished at most once by relaunch_intent.finish, never by this rule.
        journal['state'] = UNCONFIRMED
        _report(service, journal, UNCONFIRMED, f'{name}: its automatic relaunch after an unexpected end was started '
                                               f'but never confirmed; not tried again; check it: qd watch {name}')
        save(runtime, name, journal)
        return f'{name}: unconfirmed'
    found = _candidate(seat)
    if found is None:
        return None
    launch, row = found
    identity = row['identity']
    if journal is not None and (journal.get('stopped') == identity
                                or journal['dead'] == identity and journal['state'] != WAITING):
        return None  # this identity had its one attempt, or stopped: across any restart
    if not owned:
        owned.append(server_owns(service))  # read once a pass, and only where a loss stands
    if owned[0] is not None:
        return None  # the whole server's loss is server_recovery's; seat_exit kept its open-order route for it
    if second_exit(journal, row):
        journal.update(state=STOPPED, stopped=identity)  # said by seat_exit's alarm for this identity, not here
        save(runtime, name, journal)
        return f'{name}: stopped'
    if not _alarmed(seat, identity):
        return None  # no published alarm for this launch yet: nothing is done unseen
    if (reason := holds(seat)) is not None:
        if journal is not None and journal['dead'] == identity:
            return None  # waiting already, said once for this identity
        held = _new(identity, WAITING, reason=reason)
        _report(service, held, WAITING, f'{name} ended unexpectedly; the ship does not relaunch it while '
                                        f'{reason.removeprefix(f"{name} stays down: ")}')
        save(runtime, name, held)
        return f'{name}: waiting'
    charged, unproved, failure, after = None, None, None, None
    try:
        with seat._lifecycle(automatic=True):
            # Read again under the same claim as the effect, which every qd act takes: a deliberate act wins, and so
            # does a server that has gone since, a pane that contradicts the loss, or an alarm that was cleared.
            again = _candidate(seat)
            if (again is None or again[1]['identity'] != identity or holds(seat) is not None
                    or not _alarmed(seat, identity) or server_owns(service) is not None or _live_pane(seat, launch)):
                return None  # changed, or held, since the first reading: no attempt used; the next pass says it
            charged = _new(identity, ATTEMPTING)
            save(runtime, name, charged)  # charged before any effect: a crash after this line still counts
            seat.defer_opening = True  # its opening is observed on a later service pass
            try:
                with relaunch_intent.section(service, seat, KIND, resume=True):
                    seat._up_with_pool_choice(True, require_resume_target=True)
            except resume_target.Unproved as error:
                unproved = error  # one fresh start in its place, after this claim is left
            except Exception as error:  # an error after a start may still have launched: read below
                failure = error
            if unproved is None:
                after = _launched_after(seat, identity)  # under the effect's own claim: no other act between
    except Exception as error:
        if charged is None:
            return None  # nothing was charged (its claim was busy, say): a later pass looks again
        return _settle(service, seat, charged, UNCONFIRMED, f'its outcome could not be read ({type(error).__name__})')
    if charged is None:
        return None
    if unproved is None:
        return _outcome(service, seat, charged, after, failure, proved=True)
    # Its conversation's resume could not be proved: one fresh start in its place, on fresh_handoff's own claim.
    try:
        result = fresh_handoff.request(seat, reason=unproved.reason, expected_launch=launch, service=service,
                                       restart=True, pool=unproved.pool, immediate=False)
        if result.disposition != 'started':
            failure = ShipError(str(result.proof)[:200])
    except Exception as error:
        failure = error
    try:  # read under a later claim: another act may have come between, so a successor here is not proved ours
        with seat._lifecycle(automatic=True):
            after = _launched_after(seat, identity)
    except Exception as error:
        return _settle(service, seat, charged, UNCONFIRMED, f'its outcome could not be read ({type(error).__name__})')
    return _outcome(service, seat, charged, after, failure, proved=False)


def _outcome(service, seat, journal: dict, after, failure, *, proved: bool) -> str:
    """Settle the one attempt from what its launch reads now. A new launch is recorded as the successor whatever the
    start said, so that its own loss within WINDOW stops; whether it is up is for the next pass's observation."""
    from .harness import resume_target
    name = seat.name
    if after is not None:
        journal.update(successor=after[0], successor_at=after[1], successor_proved=proved)
        if failure is None:
            journal['state'] = RELAUNCHED
            _report(service, journal, RELAUNCHED, f'{name} ended unexpectedly with no qd act; the ship relaunched '
                                                  'it once')
        else:
            journal.update(state=FAILED, reason=f'{type(failure).__name__}: {str(failure)[:200]}')
            _report(service, journal, FAILED, f'{name} ended unexpectedly; its one automatic relaunch started a '
                                              f'launch but reported an error; not tried again: qd watch {name}')
        save(seat.ship.runtime, name, journal)
        return f'{name}: {journal["state"]}'
    if failure is None:
        return _settle(service, seat, journal, FAILED, 'no new launch followed its relaunch')
    state = REFUSED if isinstance(failure, resume_target.Refused) else FAILED
    reason = str(failure.reason) if state == REFUSED else f'{type(failure).__name__}: {failure}'
    return _settle(service, seat, journal, state, reason[:200])


def _settle(service, seat, journal: dict, state: str, reason: str) -> str:
    journal.update(state=state, reason=reason)
    _report(service, journal, state, f'{seat.name} ended unexpectedly; its one automatic relaunch is {state} '
                                     f'({reason}); not tried again: qd watch {seat.name}')
    save(seat.ship.runtime, seat.name, journal)
    return f'{seat.name}: {state}'
