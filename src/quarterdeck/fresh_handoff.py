"""One crew handoff and fresh start for a launch that needs a new conversation."""

from contextlib import suppress
from dataclasses import dataclass, replace
import json
import re

from . import alarms, compaction, handoff_refresh, idle, keyfile, lifecycle, pending, post, post_dir, program_holds, quota, recovery, relaunch_intent, resting_failover
from .harness import resume_target
from .ship import ShipError
from .seat import BusyHeld, FreshPreflight, TransitionBusy
from .tmux import TmuxError


# A staged request's subject. The record-size request is in the one form of a request for a crew seat's handoff
# (handoff_refresh.request_text after record_size_lead, with RECORD_SUBJECT), so qd refresh takes it as its exact
# request too, and its report is the one form's three lines. Every other staged request (a pool move, a return, a
# restart that joins one) keeps SUBJECT and its words (_staged_body), and its report is the one line REPORT, as is a
# record-size request posted before the one form.
SUBJECT = 'Prepare a conversation handoff'
RECORD_SUBJECT = handoff_refresh.SUBJECT
SUBJECTS = (SUBJECT, RECORD_SUBJECT)
LIMIT = 16 * 1024
REPORT = re.compile(r'Handoff: (ord-[A-Za-z0-9-]+)')


@dataclass(frozen=True)
class FreshHandoffResult:
    disposition: str
    proof: str


def folder(runtime):
    return runtime / 'post' / 'fresh-handoff'


def path(runtime, name):
    return folder(runtime) / (name + '.json')


def load(runtime, name):
    try:
        data = json.loads(post_dir.read_bytes(path(runtime, name), limit=LIMIT))
    except FileNotFoundError:
        return None
    except (ValueError, OSError) as error:
        raise ShipError(f'{name}: conversation handoff state unreadable') from error
    if (not isinstance(data, dict) or data.get('version') != 1 or data.get('seat') != name
            or data.get('phase') not in ('waiting', 'starting', 'done', 'superseded', 'failed')
            or not isinstance(data.get('callers'), list) or not all(isinstance(c, str) for c in data['callers'])
            or not isinstance(data.get('reason'), str) or type(data.get('restart')) is not bool
            or data['phase'] == 'waiting' and not isinstance(data.get('order'), str)
            or type(data.get('pool_once', False)) is not bool
            or ('explicit_act' in data and type(data['explicit_act']) is not bool)
            or ('record_size' in data and type(data['record_size']) is not bool)
            or ('return_from' in data and (not isinstance(data['return_from'], str)
                                          or not isinstance(data.get('pool'), str)))):
        raise ShipError(f'{name}: conversation handoff state invalid')
    if data.get('order') is not None:
        order = compaction.decode(data['order'])
        if ((order.kind, order.sender, order.to, order.re) != ('order', post.SHIP, name, None)
                or order.subject not in SUBJECTS):
            raise ShipError(f'{name}: conversation handoff order invalid')
    return data


def save(runtime, name, data):
    post_dir.ensure_directory(folder(runtime))
    post_dir.replace_bytes(path(runtime, name), (json.dumps(data) + '\n').encode())


def _clear_move_alarm(runtime, name):
    # A settled handoff can retry housekeeping on a later pass.
    with suppress(OSError, ShipError):
        post_dir.remove(alarms.path(runtime, name, 'staged-move'))


def active(runtime, name):
    data = load(runtime, name)
    return data if data is not None and data['phase'] in ('waiting', 'starting') else None


def blocks_delivery(runtime, message):
    data = active(runtime, message.to)
    if data is None:
        return False
    if data['phase'] == 'starting':
        return True  # later arrivals are carried by the successor
    return (message.kind == 'order' and message.sender == message.to
            and message.re == compaction.decode(data['order']).id)


def _publish_order(store, data):
    order = compaction.decode(data['order'])
    target = store.dir / (order.id + '.json')
    if post_dir.exists(target):
        if post_dir.read_bytes(target, limit=LIMIT) != order.to_json().encode():
            raise ShipError('conversation handoff order differs from its saved publication')
    else:
        compaction.admitting(store.dir.parent.parent, order)
        store._write(order)
    return order


def _current_record(seat):
    record = seat.lookup_record()
    return str(record) if record is not None else None


def _caller(seat, caller):
    operator = seat.ship.operator.lower()
    return caller if caller in seat.ship.seats or caller == operator else operator if caller else None


def _unavailable(seat, launched, pane):
    if launched is None:
        return seat.retiring() is None
    if pane is not None:
        return pane.dead
    from .server_recovery import pid_dead
    return pid_dead(launched.pid) is True


def resume_unproved(seat, error, *, caller=None, service=None, selected_pool=None, pool_once=False):
    """Recover an unproved resume on the selected route, with a handoff while the old program can run."""
    pool = selected_pool or (error.pool if error.pool is not None and error.pool != seat.pool.name else None)
    return request(seat, reason=error.reason, caller=caller, expected_launch=error.launch,
                   service=service, restart=True, pool=pool, immediate=False, explicit=True, pool_once=pool_once)


ASKED_AGAIN = handoff_refresh.ASKED_AGAIN
LATER = ('Once that work is finished or handed on, post your handoff and report it on this order, as below, in a '
         'later turn; if the ship has asked you again by then, answer only its newest request, since a handoff '
         'reported on an earlier request does not count.')


def _staged_body(reason, *, again=False):
    """A staged request other than the record-size one (a pool move, a return, a restart that joins one): the first ask
    or the ask again after its 'Not ready' (_ask_again), in its own words, with SUBJECT and the one line REPORT."""
    from .handoff_refresh import NOT_READY
    return (
        f'{reason}. ' + (f'{ASKED_AGAIN} ' if again else '') + 'Update the notes needed to continue your work. '
        'If protected work of yours is open and you can neither finish it nor hand it on in this '
        'turn, post no handoff: report on this order to ship with the one line '
        f"'{NOT_READY}', and end your turn. {LATER} "
        'Otherwise post an open order to yourself replying to this order with your handoff '
        'and subject "Conversation handoff". Leave the handoff open for the next conversation. '
        'When no protected work of yours is left unfinished or not handed on, report on this '
        'order to ship with this one line: Handoff: HANDOFF_ID. Use the ID of the '
        'self-addressed order you just posted. End your turn without starting another task.'
    )


def _request_form(reason, *, record, again=False, stale=False):
    """(body, subject) of the ship's staged request. RECORD, the record-size request: the one form of a request for a
    crew seat's handoff (handoff_refresh.request_text after record_size_lead), asked again with ASKED_AGAIN in its lead.
    After a 'Not ready' the seat waits for a new request, as its fixed words say for a stale handoff, since qd refresh
    takes exactly one report on a request. Every other staged request keeps its own words (_staged_body)."""
    if record:
        lead = handoff_refresh.record_size_lead(reason, again, stale=stale)
        return handoff_refresh.request_text(False, lead), RECORD_SUBJECT
    return _staged_body(reason, again=again), SUBJECT


def _one_form(order) -> bool:
    """The staged request is the record-size request in the one form (its subject), whose report is three lines."""
    return order.subject == RECORD_SUBJECT


def _named(order, report) -> str | None:
    """The handoff id a handoff report on ORDER names, in ORDER's own form: the one form's three lines
    (handoff_refresh.crew_statement) on a request in it, and only those; the one line REPORT on any other staged
    request, as before; None for anything else, which is no handoff word at all."""
    if _one_form(order):
        return handoff_refresh.crew_statement(report.body)
    found = REPORT.fullmatch(report.body.strip())
    return found[1] if found is not None else None


def _statement_refusal(store, seat, order, report) -> str | None:
    """Why the newest report's statement on a request in the one form does not count, or None: it is read as qd
    refresh reads it (handoff_refresh._statement: its protected work, and each order handed on open, from the seat to a
    seat that acknowledged it and is up and settled). A request in another form has no statement to read."""
    if not _one_form(order):
        return None
    _, why = handoff_refresh._statement(report, False, seat.ship, store, seat)
    return None if why is None else f'its newest report on {order.short} does not count: {why}'


@resting_failover.reading_pass()
def request(seat, *, reason, caller=None, expected_launch=None, service=None, restart=False,
            pool=None, enclosed=False, immediate=None, ready=None, return_from=None, explicit=None, pool_once=False,
            record_size=False):
    """Stage once per live launch, or start immediately when this program cannot take a turn.

    ``pool`` is a destination the caller already chose. ``immediate`` defaults to that choice being set, which is
    how a walled program starts at once: it cannot write its handoff. A caller whose current pool is still open
    passes ``immediate=False`` so the same handoff is staged, bound to ``pool``, and started at the idle break
    after the report. A later request for the same launch does not start another. ``enclosed`` means the caller
    already holds this seat's relaunch section. An explicit move supplies its own idle proof before starting.
    An automatic return also binds the key it is leaving, so tick checks the original routing decision.
    ``record_size`` marks the record-size request (record_growth), whose handoffs Seat.current_handoffs counts.
    """
    runtime, name = seat.ship.runtime, seat.name
    reason = reason.rstrip('.')
    if seat.session.human:
        return FreshHandoffResult('held', str(resume_target.Unproved(name, reason)))
    if pool is not None and pool not in seat.spec.pools:
        return FreshHandoffResult('held', f'{name}: {pool} is not one of its declared choices.')
    if immediate is None:
        immediate = pool is not None
    if explicit is None:
        explicit = program_holds.explicit_for(seat)
    store = service.store if service is not None else post.Store(runtime)
    starting = False
    try:
        with seat._lifecycle(automatic=True):
            resting_failover.require_clear(seat)
            launched = seat.launched()
            launch = compaction.key_for(launched)
            if (restart or expected_launch is not None) and compaction.key_for(expected_launch) != launch:
                return FreshHandoffResult('changed-launch', f'{name}: the launch changed before its handoff was requested.')
            if pool is not None and not explicit:
                program = program_holds.policy(seat)
                if program.hold.restricts:
                    if refusal := program.blocked(name, seat.declaration.for_pool(pool).harness):
                        return FreshHandoffResult('program-hold', refusal)
            held = recovery.held(seat) or ('the seat is declared down' if not seat.spec.up and not restart else None)
            if held:
                return FreshHandoffResult('held', f'{name}: the handoff is held because {held}.')
            pane = seat._lifecycle_pane(launched)
            stopped = _unavailable(seat, launched, pane)
            if stopped and not restart and not immediate:
                return FreshHandoffResult('held', f'{name}: the observed launch is no longer running.')
            if not stopped and not immediate and (pane is None or pane.dead):
                return FreshHandoffResult(
                    'held',
                    f'{name}: its program or pane could not be identified. The restart waits.\n'
                    f'Check the seat with `qd watch {name}`. Run `qd restart {name}` again once the ship sees '
                    "the seat's original pane, or once the old program has exited and the ship can confirm it. "
                    "`qd stop` does not settle this, and no command can force it. If neither happens, "
                    "the operator has to look at the seat's pane and program.",
                )
            with post.admission(runtime, name):
                data = load(runtime, name)
                current = data is not None and data.get('launch') == launch
                if current and data['phase'] != 'waiting':
                    if data['phase'] in ('starting', 'failed'):
                        return FreshHandoffResult('start-failed', f'{name}: the previous fresh start is unconfirmed.')
                    return FreshHandoffResult('held', f'{name}: a handoff for this launch was already handled.')
                if not current:
                    data = dict(version=1, seat=name, launch=launch, record=_current_record(seat),
                                phase='waiting', reason=reason, callers=[], order=None, restart=False,
                                explicit_act=explicit)
                data['restart'] = data['restart'] or restart
                if record_size:
                    data['record_size'] = True
                if pool is not None:
                    data['pool_once'] = pool_once
                who = _caller(seat, caller)
                if who and who not in data['callers']:
                    data['callers'].append(who)
                if not stopped and not immediate:
                    if not current and record_size and pool is None and not restart:
                        # The new record-size request, under the post every request to the seat is published under:
                        # never while another request for its handoff stands. Nothing is saved; the growth reading
                        # asks again on its next sample while its forecast stands (record_growth._finish).
                        if (standing := _standing(store, seat, launched)) is not None:
                            if service is not None:
                                service.log('fresh-handoff', seat=name, held=standing[0].id)
                            return FreshHandoffResult('held', _held_words(name, standing))
                    if not current:
                        body, subject = _request_form(reason, record=record_size)
                        data['order'] = store.prepare('order', post.SHIP, name, body, subject=subject).to_json()
                    if pool is not None:
                        data.update(pool=pool, explicit_act=explicit)
                        if return_from is not None:
                            data['return_from'] = return_from
                        else:
                            data.pop('return_from', None)  # an explicit pool choice takes over
                        if not current:
                            _clear_move_alarm(runtime, name)
                    if current and (standing := _unposted_standing(store, seat, data, launched)) is not None:
                        # Its saved request not yet on file, and another stands now: not posted over it. The pass
                        # (_tick) settles the stage in that request's favour (_give_way_unposted).
                        return FreshHandoffResult('held', _held_words(name, standing))
                    save(runtime, name, data)  # publish the intent before the immutable post
                    order = _publish_order(store, data)
                    disposition = 'already-staged' if current else 'staged'
                    return FreshHandoffResult(disposition, f'{name}: {reason}. The handoff order {order.short} '
                                              'waits for its report and an idle break before starting a new conversation.')
                if ready is not None and not ready():
                    return FreshHandoffResult('waiting-idle', f'{name}: the pool move still waits for an idle break.')
                previous = load(runtime, name)  # what a busy post puts back: this start ends nothing then
                data.update(phase='starting', explicit_act=explicit)
                data.pop('return_from', None)  # the wall move owns the handoff now
                if pool is not None:
                    data['pool'] = pool
                    for spec in seat.ship.seats.values():
                        if spec.role == 'systems' and spec.name != name and spec.name not in data['callers']:
                            data['callers'].append(spec.name)
                save(runtime, name, data)
            starting = True
            return FreshHandoffResult('started', _start(service, seat, store, data, previous=previous,
                                                        unable=not immediate, pool=pool, enclosed=enclosed))
    except (OSError, ShipError) as error:
        if ready is not None and isinstance(error, lifecycle.Busy):
            raise
        if isinstance(error, TransitionBusy):
            raise  # nothing was ended and the handoff is as it was: its caller waits a pass
        if starting:
            return FreshHandoffResult('start-failed', f'{name}: the fresh start could not be confirmed. {error}')
        return FreshHandoffResult('held', f'{name}: the conversation handoff is held. {error}')


def _not_ready(report) -> bool:
    """The report is the seat's own word that its protected work is open: the request's one line for it."""
    from .handoff_refresh import NOT_READY
    return report.body.strip() == NOT_READY


def _reported_handoff(store, order):
    """The seat's newest word to ship on ORDER, a handoff report or its 'Not ready' line, and the handoff a handoff
    report names: (report, handoff), or (report, None) where it names no open order of the seat's own on ORDER posted
    between the two or where the newest word is 'Not ready' (_not_ready), or None before either. The newest word
    decides, on every staged route, within one turn too: a renewal replaces every earlier report, a later 'Not ready'
    displaces an earlier handoff, and no earlier report and no other self-order is ever taken in its place."""
    reports = [report for report in store.replies(order)
               if (report.kind, report.sender, report.to) == ('report', order.to, post.SHIP)
               and (_named(order, report) is not None or _not_ready(report))]
    if not reports:
        return None
    report = reports[-1]  # replies come oldest first
    if _not_ready(report):
        return report, None
    try:
        handoff = store.get(_named(order, report))
    except ShipError:
        return report, None
    if ((handoff.kind, handoff.sender, handoff.to, handoff.re) == ('order', order.to, order.to, order.id)
            and order.at <= handoff.at <= report.at and store.is_open(handoff)):
        return report, handoff
    return report, None


def _proof_now(store, seat, data, order, *, pinned):
    """(handoff, NAMED, None) or (None, NAMED, the words naming what is missing), read afresh under the start's own post admission,
    so that no report or closure can land after it: the newest report on ORDER names the seat's own open handoff, its
    record is the one the handoff was asked on, and that handoff still counts in the record's last completed turn.
    PINNED: no record pinned when the handoff was asked is no proof, and no other record is found to stand for it.
    Otherwise an unpinned record is not compared. NAMED is the handoff id the newest report names, as _readiness names
    it, or None before any report."""
    with post.suspend_reading():  # never a snapshot taken earlier in the pass
        result = _reported_handoff(store, order)
    if result is None:
        return None, None, f'no handoff was reported on {order.short}'
    report, handoff = result
    if handoff is None and _not_ready(report):
        return None, None, f'its newest report on {order.short} says its protected work is open'
    if handoff is None:
        return (None, _named(order, report),
                f'the newest handoff report on {order.short} names no open handoff of its own on it')
    if (why := _statement_refusal(store, seat, order, report)) is not None:
        return None, handoff.id, why
    if data['record'] is None:
        if pinned:
            return None, handoff.id, f'the record handoff {handoff.short} was asked on was not pinned'
    elif _current_record(seat) != data['record']:
        return None, handoff.id, f'handoff {handoff.short} was posted in a record that is no longer its own'
    try:
        state = idle.reading(seat).state
    except (OSError, ValueError, ShipError):
        state = None
    if state is None:
        return None, handoff.id, f'handoff {handoff.short} cannot be proved: its record cannot be read'
    if not compaction.posted_in_last_turn(state, handoff.at, report.at):
        why = 'the seat took input after it' if _stale(state, handoff, report) else 'its posting turn is not proved'
        return None, handoff.id, f'handoff {handoff.short} no longer counts: {why}'
    return handoff, handoff.id, None


def _carried_handoff(store, seat, data):
    """For a start that takes no idle proof (a spent seat's immediate move, the restart of a stopped launch): the
    exact handoff the record-size request on this launch proves, while it still counts, as (handoff, None); else
    (None, the words naming the missing handoff). Never another self-order, and no hold: the start goes on with its
    open index alone. Asked only under the start's own post admission (_start)."""
    raw = data.get('order') if data.get('record_size') else None
    if not isinstance(raw, str):
        return None, 'no record-size handoff was asked on this launch'
    proved, _, missing = _proof_now(store, seat, data, compaction.decode(raw), pinned=True)
    return proved, missing


COUNTED_ROUTE = ('Its counted record-size handoff {handoff} stands, and a manual fresh start keeps its own proof of '
                 'waiting input: the ship starts it fresh on that handoff by itself at its next proved rest; a '
                 'systems seat that will not wait stops it with qd down {name} --override REASON and starts it with '
                 'qd up {name} --fresh, which voids that handoff for a counted start and carries it among its open '
                 'orders.')


def counted_route(seat, words: str) -> str:
    """WORDS, a manual fresh start's refusal, as they stand, followed where the seat's record-size handoff counts now
    (_proof_now: the newest report on the waiting record-size request names the seat's own open handoff, in its pinned
    record, counted in its last completed turn) by that handoff and the route that does start it. Read only. Anything
    missing, doubtful or unreadable adds nothing: the refusal stays exactly as it was."""
    try:
        store = post.Store(seat.ship.runtime)
        data = load(seat.ship.runtime, seat.name)
        if data is None or data['phase'] != 'waiting' or not record_size(data):
            return words
        handoff, _, missing = _proof_now(store, seat, data, compaction.decode(data['order']), pinned=True)
    except Exception:  # noqa: BLE001 - an unreadable proof names nothing; the refusal itself stands
        return words
    if handoff is None or missing is not None:
        return words
    return f'{words} ' + COUNTED_ROUTE.format(handoff=handoff.id, name=seat.name)


def _notice(store, seat, data, text):
    for caller in dict.fromkeys([seat.name, *data['callers']]):
        store.new('report', post.SHIP, caller, text)


def _settle_superseded(store, seat, data):
    """Close the handoff order this launch carried, only once its replacement has started.

    A start that raises leaves the order open. Any other open order, including the seat's own handoff, stays.
    """
    raw = data.get('order')
    if not isinstance(raw, str):
        return
    try:
        order = compaction.decode(raw)
        if ((order.kind, order.sender, order.to) != ('order', post.SHIP, seat.name)
                or order.subject not in SUBJECTS):
            return
        if not store.is_open(order):
            return
        store.new('report', seat.name, post.SHIP,
                  f'{seat.name}: the handoff was superseded by its new conversation.', re=order.id)
    except (OSError, ShipError):
        return


def _start(service, seat, store, data, *, previous, unable=False, pool=None, enclosed=False, handoff=None):
    """Start the new conversation, carrying HANDOFF (its id) in full where the proof named one: that very order, never
    the newest self-order in its place, and not started where it cannot be carried (Seat.bound_handoff). With none
    named (an immediate move, a stopped launch's restart), it carries the record-size request's proved handoff while
    it still counts, or none, and its notice and opening name the missing handoff (_carried_handoff). Both are decided
    under the start's own post admission (decided), where a staged proof that changed holds. ``previous``
    is the handoff file as it was before this start claimed it (None: no file): a post busy for the whole wait ends
    nothing, so the claim goes back to exactly that and the busy is raised for the caller to wait a pass, with no
    failure saved and no notice sent."""
    runtime, name = seat.ship.runtime, seat.name
    explanation = data['reason']
    if unable:
        explanation += ' and its old program could no longer run'
    returning = data.get('return_from') is not None
    words = []  # the start's notice, once its handoff is decided under admission

    def restore():
        if previous is None:
            path(runtime, name).unlink(missing_ok=True)
        else:
            save(runtime, name, previous)

    def decided():
        """Under the start's own post admission, before anything ends: the handoff to carry and the missing words.
        A staged proof that no longer holds puts its claim back and is never replaced here: a proved renewal holds
        for the next pass to prove; a closure, a stale or unproved handoff, an invalid newest report or a missing pin
        is the first refusal, recorded on the waiting claim and told once on this pass (tick, _Refused)."""
        if handoff is None:  # no idle proof named one: only the record-size request's proved handoff, or none
            proved, missing = _carried_handoff(store, seat, data)
            return (proved.id if proved is not None else None), missing
        order = compaction.decode(data['order'])
        proved, named, why = _proof_now(store, seat, data, order, pinned=bool(data.get('record_size')))
        if proved is not None and proved.id == handoff:
            return handoff, None
        restore()
        if proved is not None:  # a renewal, proved: the next pass proves and starts it
            raise ShipError(f'{name}: its fresh start on handoff {handoff} is held: its newest report now names '
                            f'{proved.short}; the next pass proves it again')
        named = named or handoff
        waiting = dict(previous) if previous is not None else {**data, 'phase': 'waiting'}
        refused = waiting.get('refused') if isinstance(waiting.get('refused'), dict) else {}
        if refused.get('handoff') != named:  # the first reason for this handoff is the one kept
            waiting['refused'] = dict(handoff=named, why=why)
            if previous is not None:
                save(runtime, name, waiting)
        raise _Refused(_refused_words(name, named, waiting['refused']['why']), waiting, order)

    def begin():
        with seat._transition():
            try:
                seat._admit_transition()  # before anything is cleared or ended
            except TransitionBusy:
                restore()
                raise
            return started(*decided())

    def started(carried, missing):
        note = f'{name} {resume_target.NEW_CONVERSATION} because {explanation}.'
        if missing is not None:
            note += f' No handoff was carried: {missing}; it starts with its open messages alone.'
        words.append(note)
        if data.get('pool') is not None:
            _clear_move_alarm(runtime, name)
        try:
            seat._staged_handoff, seat.bound_handoff, seat.missing_handoff = True, carried, missing
            try:
                proof = seat._fresh_on_pool(pool) if pool is not None else seat._fresh()
            finally:
                seat._staged_handoff, seat.bound_handoff, seat.missing_handoff = False, None, None
            if returning:
                launch = seat.launched()
                if (launch is None or launch.pool != pool or compaction.key_for(launch) == data['launch']
                        or not seat.is_up):
                    raise ShipError('the return did not confirm a new launch')
        except (OSError, ShipError, TmuxError) as error:
            data['phase'] = 'failed'
            if returning:
                data.update(problem=f'return to {pool} held: new conversation launch outcome unknown',
                            failed_launch=compaction.launch_key(seat))
            elif isinstance(error, FreshPreflight):
                # Refused before anything ended (the write bound among them): a failed start of this launch, named on
                # the status line in its own words on every pass (_tick) until another launch settles it.
                data.update(problem=f'{name}: its fresh start failed: {error}',
                            failed_launch=compaction.launch_key(seat))
            save(runtime, name, data)
            _notice(store, seat, data, f'{name}: its new conversation could not start. {error}')
            if returning:
                raise ShipError(data['problem']) from error
            raise
        _settle_superseded(store, seat, data)  # the order was open while this launch carried it
        data['phase'] = 'done'
        save(runtime, name, data)
        _notice(store, seat, data, note)
        if service is not None:
            service.log('fresh-handoff', seat=name, proof=note)
        return proof

    explicit = data.get('explicit_act', False) and not returning
    if enclosed:
        with program_holds.explicit_act(seat, explicit=explicit):
            proof = begin()
    else:
        with relaunch_intent.section(service, seat, 'fresh-handoff', resume=False, automatic=returning,
                                     explicit=explicit, pool_once=data.get('pool_once', False),
                                     selected_pool=pool if data.get('explicit_act', True) and not returning else None):
            proof = begin()
    return f'{proof}\n{words[0]}'


def _interrupted(service, seat, data):
    name, runtime = seat.name, seat.ship.runtime
    action = f'return to {data["pool"]}' if data.get('return_from') is not None else 'fresh start'
    explanation = f'{name}: the service stopped during its {action} and could not confirm the outcome. Inspect qd watch {name}.'
    data.update(phase='failed', problem=explanation, failed_launch=compaction.launch_key(seat))
    save(runtime, name, data)
    _notice(service.store, seat, data, explanation)
    if data.get('pool') is not None:
        _clear_move_alarm(runtime, name)
    raise ShipError(explanation)


def _can_prepare(seat):
    runtime, name = seat.ship.runtime, seat.name
    return seat.spec.up and not recovery.held(seat) and not compaction.lifecycle_pending(runtime, name)


def record_size(data) -> bool:
    """The staged handoff is the record-size request alone (record_growth's): Seat.current_handoffs counts its
    handoffs as the launch's own. Its start keeps the one proof every staged route keeps (_readiness)."""
    return bool(data.get('record_size')) and data.get('pool') is None and not data['restart']


def _ready(service, seat, data, order, launched):
    """Return the unavailable flag and the report/notes proof, or None while the handoff waits."""
    return _readiness(service, seat, data, order, launched).ready


@dataclass(frozen=True)
class Readiness:
    """READY as _ready gives it. Once the seat has reported a handoff on its request and it is still not ready:
    HANDOFF_ID and WHY, the first reason in the ship's own words: a refusal, shown at once and told to its systems seat.
    Before any report, and while the turn in which it reported is still running, there is none: that is its
    preparation."""
    ready: tuple | None
    handoff_id: str | None = None
    why: str | None = None
    again: bool = False  # its newest word is 'Not ready' and it has rested after a later turn (_rested_since)
    stale: bool = False  # its newest report's handoff went stale, or was closed after it was posted
    renew: bool = False  # that stale or closed handoff, and the seat has rested after a later turn (_rested_since)
    no_report: bool = False  # the seat has said nothing yet on this request: no current report to displace


STALE = 'its handoff is stale: the seat took input after posting it, so a renewed handoff on the same request is needed'
# The record-size request's words forbid a renewal on it: the ship asks again by itself instead (_tick).
STALE_RECORD = 'its handoff is stale: the seat took input after posting it, and the ship asks again at its next proved rest'
UNPROVED = 'its handoff is not proved posted from its last completed turn'
NOT_OPEN = 'its newest handoff report names no open handoff of its own posted on this request'
UNPINNED = 'the record its handoff was asked on was not pinned'


def _not_ready_word(service, order) -> bool:
    result = _reported_handoff(service.store, order)
    return result is not None and result[1] is None and _not_ready(result[0])


def _reporting_turn_running(state, report) -> bool:
    """Its record has not yet proved the end of the turn in which it reported (no completed turn ends at or after the
    report): its preparation, not a refusal. A later turn, after that end, is not this."""
    last = state.completed_turns[-1] if state is not None and state.completed_turns else None
    return last is None or last.ended is None or last.ended < report.at


def _stale(state, handoff, report) -> bool:
    """The seat took input after its handoff, or a later turn began after its report: the record proves it stale."""
    last = state.completed_turns[-1] if state.completed_turns else None
    return ((state.last_input_at is not None and state.last_input_at > handoff.at)
            or (last is not None and last.started is not None and last.started > report.at))


def _rested_since(seat, report) -> bool:
    """The seat's record proves a rest after a turn begun after REPORT (its 'Not ready'): its turn is closed, and its
    last completed turn, timed, began after the report and holds its last input. The turn in which it reported is
    never that turn, so an answer of 'Not ready' alone never asks again."""
    try:
        state = idle.reading(seat).state
    except (OSError, ValueError, ShipError):
        return False
    last = state.completed_turns[-1] if state is not None and state.completed_turns else None
    return bool(state is not None and state.turn_open is False and last is not None and last.timed
                and last.started is not None and last.ended is not None and last.started > report.at
                and state.last_input_at is not None and last.started <= state.last_input_at <= last.ended)


def _askable(seat, data) -> bool:
    """Under the seat's post admission: the request still waits, on the launch it was asked on, with its record still
    the pinned one; a record-size request with no pin asks nothing, since no handoff on it could count (UNPINNED)."""
    if data is None or data['phase'] != 'waiting' or data['launch'] != compaction.launch_key(seat):
        return False
    if data['record'] is None and data.get('record_size'):
        return False
    return data['record'] is None or _current_record(seat) == data['record']


def _may_ask_again(service, seat, data) -> bool:
    """Under the seat's post admission: askable (_askable), and the waiting request's newest word is 'Not ready'. One
    request stands at a time: the order asked again replaces it, and until the seat answers that one nothing asks
    again; a handoff reported on the replaced order never counts (_reported_handoff reads the current order alone)."""
    if not _askable(seat, data):
        return False
    result = _reported_handoff(service.store, compaction.decode(data['order']))
    return result is not None and result[1] is None and _not_ready(result[0])


def _closed_own(store, order, report, named) -> bool:
    """The handoff REPORT names is the seat's own order to itself on ORDER, posted between the two, and now closed: the
    seat closed it after posting it (as it may once it went stale). Read only."""
    if named is None:
        return False
    try:
        handoff = store.get(named)
    except ShipError:
        return False
    return ((handoff.kind, handoff.sender, handoff.to, handoff.re) == ('order', order.to, order.to, order.id)
            and order.at <= handoff.at <= report.at and not store.is_open(handoff))


def _answered_successor(store, seat, request) -> bool:
    """REQUEST was answered by the seat with a handoff that still stands: its newest report to ship on it names, in the
    one form's lines (handoff_refresh.crew_statement), the seat's own open order to itself replying to REQUEST, posted
    between the two. A report naming a handoff whose parent is another request is no answer to this one. Read only."""
    reports = [reply for reply in store.replies(request)
               if (reply.kind, reply.sender, reply.to) == ('report', seat.name, post.SHIP)]
    if not reports:
        return False
    named = handoff_refresh.crew_statement(reports[-1].body)
    if named is None:
        return False
    try:
        handoff = store.get(named)
    except ShipError:
        return False
    return ((handoff.kind, handoff.sender, handoff.to, handoff.re) == ('order', seat.name, seat.name, request.id)
            and request.at <= handoff.at <= reports[-1].at and store.is_open(handoff))


def _later_request(store, seat, order, launched):
    """The newest request to the seat, on this launch and after ORDER, from the ship (a one-form threshold or
    record-size request, handoff_refresh.ship_request) or from a seat the ship file names systems (the one form's
    exact words), that still stands: open, or answered with a handoff of the seat's own that still stands on it
    (_answered_successor). The request a stale record-size stage gives way to; None where there is none. Read only."""
    from datetime import datetime
    since = datetime.fromisoformat(launched.at) if launched is not None else None
    found = []
    for message in store.for_seat(seat.name):
        if ((message.kind, message.to, message.subject, message.re) != ('order', seat.name, handoff_refresh.SUBJECT, None)
                or message.id == order.id or message.at <= order.at or (since is not None and message.at < since)):
            continue
        if message.sender == post.SHIP:
            valid = handoff_refresh.ship_request(message) is not None
        else:
            spec = seat.ship.seats.get(message.sender)
            valid = spec is not None and spec.role == 'systems' and message.body == handoff_refresh.request_text(False)
        if valid and (store.is_open(message) or _answered_successor(store, seat, message)):
            found.append(message)
    return max(found, key=lambda message: (message.at, message.id), default=None)


HELD = ('{name}: its record-size handoff request is not posted while another request for its handoff stands: '
        '{reason}')


def _record_state(seat):
    """The seat's record state for a staleness proof (compaction.later_turn) alone, read only, or None, which proves
    nothing stale. Only the current launch's record as already bound: its pin as recorded (Seat.lookup_record, which
    discovers, registers and publishes nothing, its reader checked by the retained evidence without publishing), that
    join's retained publication checked without writing (Seat._join_retained), then the adapter's own reading of that
    file (harness.state). No join, pin, registration, screen capture, execution reading or hold is made, as idle.reading
    would. Any doubt (no launch, no pin, a reader or join not retained, a launch or pin that moved while it was read,
    any error) is None."""
    try:
        launched = seat.launched()
        record = seat.lookup_record()
        if launched is None or record is None or not seat._join_retained(record, launched):
            return None
        state = seat.harness.state(record)
        if seat.launched() != launched or seat.lookup_record() != record:
            return None
        return state
    except Exception:  # noqa: BLE001 - doubt proves nothing stale; the handoff then counts as live
        return None


def _standing(store, seat, launched, *, exclude=None):
    """The one shared reading (compaction.standing_request) of a request for the seat's handoff that stands for its
    current launch, under the seat's post admission (its caller's): (request, reason) or None. The compaction journal
    gives its spent handoffs and retired requests; one that cannot be read gives none, so that more stands, never less.
    The record is read only where a handoff's staleness decides."""
    try:
        journal = compaction.load(seat.ship.runtime, seat.name) or compaction.new()
    except ShipError:
        journal = compaction.new()
    return compaction.standing_request(store, seat, launched, journal, state=lambda: _record_state(seat),
                                       exclude=exclude)


def _held_words(name, standing):
    return HELD.format(name=name, reason=standing[1])


def _unposted_standing(store, seat, data, launched):
    """For a record-size stage whose saved request is not yet on file (a cut between its save and its post): the
    request for the seat's handoff that stands now (_standing), or None. A request on file, or any other stage, is
    None: only that one publication is weighed here."""
    if not record_size(data):
        return None
    order = compaction.decode(data['order'])
    if post_dir.exists(store.dir / (order.id + '.json')):
        return None
    from datetime import datetime
    # The record-size requests on this launch are this stage's own: the one on file it replaces (an ask again cut
    # short) never stands against its own replacement.
    own = [message for message in store.for_seat(seat.name)
           if (message.kind, message.sender) == ('order', post.SHIP) and handoff_refresh.ship_request(message) == 'record-size'
           and (launched is None or message.at >= datetime.fromisoformat(launched.at))]
    replaced = max(own, key=lambda message: (message.at, message.id), default=None)
    return _standing(store, seat, launched, exclude=replaced.id if replaced is not None else None)


def _give_way_unposted(service, seat, data, standing) -> None:
    """A record-size stage whose saved request was never posted gives way to the request that stands now, as a posted
    stage with no report gives way to a later request (_yield): settled as superseded with the request it yielded to,
    under the seat's lifecycle claim and post admission, with no report, since nothing of it was posted to close, and
    its saved request is never posted. It holds the seat no longer (handoff_refresh.lifecycle_hold reads an active
    stage), so the standing request's own start is not held by it."""
    request, reason = standing
    data.update(phase='superseded', yielded_to=request.id)
    save(seat.ship.runtime, seat.name, data)
    service.log('fresh-handoff', seat=seat.name, yielded_to=request.id, unposted=compaction.decode(data['order']).id,
                why=reason)


def _publish_yield(store, data) -> None:
    """The closing report a yielding stage prepared and saved before anything was posted, published once by its own id:
    one already on file is only compared."""
    raw = data.get('yield_notice')
    if not isinstance(raw, str):
        return
    message = post.Message.from_json(raw)
    target = store.dir / (message.id + '.json')
    if post_dir.exists(target):
        if post_dir.read_bytes(target, limit=LIMIT) != message.to_json().encode():
            raise ShipError('conversation handoff yield report differs from its saved publication')
        return
    store._write(message)


GAVE_WAY_LATER = '{name}: this request gave way to the later request {request}, which is the one to answer.'
GAVE_WAY_EARLIER = ('{name}: this request gave way to the request {request}, already in progress before it, which is '
                    'the one to answer.')


def _yield(service, seat, data, order, later) -> None:
    """A record-size stage gives way to LATER, under the seat's lifecycle claim and post admission: settled as
    superseded, with the request it yielded to, saved before anything is posted, so a restart keeps it and never
    yields twice. Where its own request is still open (asked, never answered), it is closed by a report prepared in
    that same save and published once by its id (_publish_yield), so that two requests never stand at once."""
    runtime, name = seat.ship.runtime, seat.name
    data.update(phase='superseded', yielded_to=later.id)
    if service.store.is_open(order):
        words = (GAVE_WAY_LATER if (later.at, later.id) > (order.at, order.id) else GAVE_WAY_EARLIER)
        notice = service.store.prepare('report', name, post.SHIP, words.format(name=name, request=later.id),
                                       re=order.id)
        data['yield_notice'] = notice.to_json()
    save(runtime, name, data)
    _publish_yield(service.store, data)
    service.log('fresh-handoff', seat=name, yielded_to=later.id, order=order.id)


def _ask_again(service, seat, data, why, *, stale=False):
    """Ask the seat again for its handoff after its 'Not ready', or (STALE) after the handoff it reported went stale,
    under its post admission (the caller's): a new order of the same request, saved before its immutable post as the
    first ask is, which replaces the closed one on the waiting claim. Its pin, callers, pool and every other part of
    the claim stay as they are. A stale ask never says the seat reported protected work open. A record-size request is
    never asked again while another request for the seat's handoff stands, older or newer (_standing, the request it
    replaces aside), read before anything is saved: the stage gives way to it (_yield), as it gives way to a later
    request, and None is returned."""
    runtime, name = seat.ship.runtime, seat.name
    asked = compaction.decode(data['order'])  # asked again in the form it was first asked in
    if record_size(data) and (standing := _standing(service.store, seat, seat.launched(), exclude=asked.id)) is not None:
        _yield(service, seat, data, asked, standing[0])
        return None
    body, subject = _request_form(data['reason'], record=_one_form(asked), again=True, stale=stale)
    order = service.store.prepare('order', post.SHIP, name, body, subject=subject)
    data['order'] = order.to_json()
    save(runtime, name, data)
    order = _publish_order(service.store, data)
    service.log('fresh-handoff', seat=name, asked_again=order.id, why=why)
    return order


def ask_again(service, seat, *, expected_launch):
    """The record-size reading's own ask again (record_growth): while the bound still approaches, a seat whose newest
    word on its record-size request is 'Not ready' is asked again once per reading, on the launch the reading proved.
    Nothing is read or taken beyond a cheap look unless a record-size request waits."""
    runtime, name = service.runtime, seat.name
    data = load(runtime, name)
    if data is None or data['phase'] != 'waiting' or not record_size(data):
        return None
    with seat._lifecycle(automatic=True), post.admission(runtime, name):
        data = load(runtime, name)
        if (data is None or not record_size(data) or compaction.key_for(expected_launch) != data['launch']
                or not _may_ask_again(service, seat, data)):
            return None
        order = compaction.decode(data['order'])
        later = _later_request(service.store, seat, order, seat.launched())
        if later is not None:  # the same rule as the pass (_tick): a later request counts, and the stage gives way
            _yield(service, seat, data, order, later)
            return None
        return _ask_again(service, seat, data, 'record-size reading')


REFUSED = 'its provider refused this conversation'
UNFINISHED = 'an earlier start of it is not finished'


def _acts_hold(seat) -> str | None:
    """The ship's own acts for the seat that hold a staged start whatever its handoff proves, in their own fixed words,
    as the counted act's lifecycle hold reads them (handoff_refresh.lifecycle_hold): a conversation its provider
    refused, whose own route (refusal) starts it without the refused message; an earlier start cut short, whose intent
    a plain staged start's section would otherwise write over (relaunch_intent.section writes over it unless
    automatic); a request the seat filed still open; and its compaction journal's hold. A journal that cannot be read
    raises, and the service's seat guard holds. Recovery and a lifecycle request are held before this (_can_prepare),
    and the write bound at the start's preflight (Seat._preflight_fresh), each in its own words."""
    from . import handoff_refresh, refusal
    runtime, name = seat.ship.runtime, seat.name
    launch = refusal.launch_key(seat)
    if launch is not None and launch in [event.get('launch')
                                         for event in refusal.conversations(refusal.load(runtime, name))]:
        return REFUSED
    if relaunch_intent.pending(seat):
        return UNFINISHED
    return handoff_refresh.open_caller_request(runtime, name) or handoff_refresh.compaction_hold(runtime, name)


def _unresolved_task(state) -> bool:
    """The record's own evidence of an unresolved task row: its queue error names the task notification queue left
    unresolved (idle.OWN_WATCH_NOTICE), and carries no marker that is not waiting input (idle.unlifted_queue_error).
    Queued input alone, or tools unknown with no such row, is not this."""
    error = state.queue_error
    return isinstance(error, str) and idle.OWN_WATCH_NOTICE in error and not idle.unlifted_queue_error(state)


def _counted_tools(state):
    """The hold that stands once a counted handoff has lifted its queue's unresolved task row (_unresolved_task) and
    the tool state is still unknown: a row whose owner is unproved leaves its tasks unknown, and that is the seat's own
    unfinished background work, which the counted handoff lifts with what waits in its program (the orders). The rest
    of the record is checked again without that one dimension: an error form, an input of unknown standing and an
    unrecorded completion still hold, and so does named work, which is tools-pending and never reaches here. The
    screen, the box and the deliveries are checked after (Service.handoff_quiet)."""
    return idle.check(replace(state, pending_tools=(), active_tools=()), ignore_waiting=True)


def _readiness(service, seat, data, order, launched) -> Readiness:
    """The one proof of every staged route that starts a new conversation on a handoff: the handoff its newest report
    names, posted by the seat after it was asked and reported in its last completed turn with no input after it. A
    stopped launch a restart asked for starts with no handoff (True, None), as before."""
    pane = seat._lifecycle_pane(launched)
    stopped = _unavailable(seat, launched, pane)
    if stopped and data['restart']:
        return Readiness((True, None))
    result = _reported_handoff(service.store, order)
    if result is None:
        return Readiness(None, no_report=True)
    report, handoff = result
    if handoff is None and _not_ready(report):
        # Its own word that protected work is open: no counted handoff, and it stays as it is, until the ship asks
        # again (_ask_again) once it has rested after a later turn.
        return Readiness(None, again=_rested_since(seat, report))
    named = handoff.id if handoff is not None else _named(order, report)
    if handoff is None:
        closed = _closed_own(service.store, order, report, named)  # it closed its own handoff, which then went stale
        return Readiness(None, named, NOT_OPEN, stale=closed, renew=closed and _rested_since(seat, report))
    if (why := _statement_refusal(service.store, seat, order, report)) is not None:
        return Readiness(None, named, why)
    if stopped:  # a forecast never reopens a stopped seat
        return Readiness(None, named, 'its observed launch is no longer running')
    if pane is None:
        return Readiness(None, named, 'its window cannot be identified')
    if pending.active(seat):
        return Readiness(None, named, 'a delivery to it is not settled')
    if (acted := _acts_hold(seat)) is not None:
        return Readiness(None, named, acted)
    if data['record'] is None and data.get('record_size'):
        return Readiness(None, named, UNPINNED)  # a record-size request's handoff needs its record pinned (_proof_now)
    if data['record'] is not None and _current_record(seat) != data['record']:
        return Readiness(None, named, 'its record is no longer the one its handoff was asked on')
    proved = idle.reading(seat)
    state, hold = proved
    # Its handoff counts once its report lies in its last completed turn, with no input after it. A handoff that does
    # not count is held whatever its queue says: a later turn made it stale, and nothing but a renewed report on the
    # same request lifts that. One that counts is not held by a row of its queue (the orders): the rest of the idle
    # proof is checked again without that one dimension.
    counted = state is not None and compaction.posted_in_last_turn(state, handoff.at, report.at)
    if state is not None and not counted and not _reporting_turn_running(state, report):
        if _stale(state, handoff, report):
            return Readiness(None, named, STALE_RECORD if record_size(data) else STALE, stale=True,
                             renew=_rested_since(seat, report))
        return Readiness(None, named, UNPROVED)
    if hold is not None and hold.dimension == 'queue-unrecorded':
        hold = None  # a fresh start on the seat's own handoff goes ahead whatever waits in its program (the orders)
    elif hold is not None and counted and hold.dimension in compaction.QUEUE_HOLDS:
        hold, _ = compaction.counted_idle(seat, proved, None)
        if hold is not None and hold.dimension == 'tools-unknown' and _unresolved_task(state):
            hold = _counted_tools(state)
    if hold is not None:
        if hold.dimension == 'turn-open' and _reporting_turn_running(state, report):
            return Readiness(None)
        return Readiness(None, named, hold.reason)
    if _reporting_turn_running(state, report):
        return Readiness(None)  # the turn in which the seat reported has not yet proved its end
    if (quiet := service.handoff_quiet(seat, state, hold, unrecorded=True, counted=counted)) is not None:
        return Readiness(None, named, quiet[1])
    if any(message.id != handoff.id for message in service.attempts.undelivered(service.store, seat.name)):
        return Readiness(None, named, 'incoming work has not reached it yet')
    return Readiness((False, (report, handoff)))


def _refused_words(name, handoff_id, why):
    return f'{name}: its fresh start on handoff {handoff_id} is refused: {why}'


def _tell_refusal(service, seat, data, order):
    """The first refusal of this handoff, told once to the systems seat: its words are the ones kept first in the
    handoff file (data['refused']), so a later reason never tells again, across a restart too (the alarm journal keys
    it by the order and the handoff)."""
    refused = data.get('refused') if isinstance(data.get('refused'), dict) else None
    if refused is None:
        return
    name = seat.name
    body = (_refused_words(name, refused['handoff'], refused['why'])
            + '. It is not started while that holds; the ship checks again on every pass.')
    systems = alarms.systems(service, name, ship=seat.ship, dormant=True)
    alarms.notify(service, name, None, [order.id, refused['handoff']], body, channel='fresh-handoff', up=systems)


class _Refused(Exception):
    """A refusal after the seat's proved report, raised out of the seat's post so it is shown and told outside it."""

    def __init__(self, words, data, order):
        super().__init__(words)
        self.words, self.data, self.order = words, data, order


@resting_failover.reading_pass()
def tick(service, seat):
    """One pass for this seat's staged handoff. A refusal after its proved report is named at once: on the status line,
    by the service's seat guard, while it holds (it clears on the first pass it no longer does), and to its systems
    seat once (_tell_refusal)."""
    try:
        return _tick(service, seat)
    except _Refused as refused:
        _tell_refusal(service, seat, refused.data, refused.order)
        raise ShipError(refused.words) from None  # the service's seat guard publishes the named hold


def _tick(service, seat):
    from . import service_wait
    runtime, name = seat.ship.runtime, seat.name
    data = None if seat.session.human else load(runtime, name)
    if data is None:
        return
    if data['phase'] not in ('waiting', 'starting'):
        if data['phase'] == 'superseded' and data.get('yield_notice'):
            with seat._lifecycle(automatic=True), post.admission(runtime, name):
                if load(runtime, name) == data:
                    _publish_yield(service.store, data)  # a yield cut short after its save: published once, now
        if post_dir.exists(alarms.path(runtime, name, 'staged-move')):
            with seat._lifecycle(automatic=True):
                if load(runtime, name) == data:
                    _clear_move_alarm(runtime, name)  # retry skipped or unsuccessful cleanup after settlement
        if data['phase'] == 'failed' and 'problem' in data and data['failed_launch'] == compaction.launch_key(seat):
            raise ShipError(data['problem'])  # keep the hold until another launch establishes a new outcome
        return
    service_wait.defer(service)
    if resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
        return
    observed, readiness, destination = data, None, None
    pool = observed.get('pool')
    returning = observed.get('return_from') is not None
    if observed['phase'] == 'waiting' and pool is not None:
        launched = seat.launched()
        if observed['launch'] == compaction.key_for(launched) and _can_prepare(seat):
            readiness = _ready(service, seat, observed, compaction.decode(observed['order']), launched)
        if readiness is not None and observed['launch'] == compaction.launch_key(seat):
            # This can refresh usage with a provider call. Reprove readiness before using its result.
            if returning:
                if not quota.current_walled(seat, service.ledger):
                    service._key_return_target(seat)
                destination = (None, False)
            else:
                destination = service.select_destination(seat, pool)
    with seat._lifecycle(automatic=True):
        if resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
            return
        data = active(runtime, name)
        if data is None:
            return
        if data['phase'] == 'starting':
            if destination is None:
                _interrupted(service, seat, data)
            return
        if (returning or destination is not None) and data != observed:
            return
        launched = seat.launched()
        if data['launch'] != compaction.key_for(launched):
            if destination is not None:
                return  # let the next pass settle the superseded handoff
            if returning and launched is not None and seat.is_up:
                _settle_superseded(service.store, seat, data)
            data['phase'] = 'superseded'
            save(runtime, name, data)
            if data.get('pool') is not None:
                _clear_move_alarm(runtime, name)
            return
        with post.admission(runtime, name):
            if not _can_prepare(seat):
                return
            if (standing := _unposted_standing(service.store, seat, data, launched)) is not None:
                _give_way_unposted(service, seat, data, standing)  # its saved request is never posted over another
                return
            order = _publish_order(service.store, data)
            pool = data.get('pool')
            if returning:
                if relaunch_intent.pending(seat) or quota.current_walled(seat, service.ledger):
                    _clear_move_alarm(runtime, name)
                    return  # let the pending or ordinary wall path take over
            # Under admission, before a pool's precheck can end the pass: a refusal there is named here at once.
            found = _readiness(service, seat, data, order, launched)
            ready = found.ready
            if record_size(data) and ready is None and (found.no_report or found.again or found.stale
                                                        or (found.why is None and _not_ready_word(service, order))):
                # No current report stands on its request (none, its 'Not ready', or a stale or closed handoff): a
                # later request of the ship's or of its systems seat's to the same seat is the one that counts, and the
                # stage gives way to it, so that two never stand and the stage never waits for a renewal its own
                # words forbid. Read under this same admission, as every request to the seat is published.
                if (later := _later_request(service.store, seat, order, launched)) is not None and _askable(seat, data):
                    _yield(service, seat, data, order, later)
                    return
            if found.again and _may_ask_again(service, seat, data):
                _ask_again(service, seat, data, 'proved rest')
                return
            if found.renew and record_size(data) and _askable(seat, data):
                # Its handoff went stale (or it closed it) and it has rested after a later turn: asked again once,
                # under the same rule, replacing the closed request; nothing waits for a renewal on that request.
                _ask_again(service, seat, data, 'stale handoff', stale=True)
                return
            if found.why is not None:
                refused = data.get('refused') if isinstance(data.get('refused'), dict) else {}
                if refused.get('handoff') != found.handoff_id:  # the first reason for this handoff is the one kept
                    data['refused'] = dict(handoff=found.handoff_id, why=found.why)
                    save(runtime, name, data)
                raise _Refused(_refused_words(name, found.handoff_id, found.why), data, order)
            if pool is not None and destination is None:
                return
            if (ready is None or (pool is not None and ready != readiness)
                    or data['launch'] != compaction.launch_key(seat)):
                return
            unable, _ = ready
            refusal, unknown = destination if pool is not None else (None, False)
            if returning:
                if unable or not seat.is_up:
                    return
                if seat.pool.name != data['return_from'] or not keyfile.usable(seat.pool):
                    refusal = 'the source key is no longer usable'
                elif service._key_return_target(seat, cached=True) != pool:
                    refusal = f'{pool} is no longer the first earlier subscription known to have room'
            blocked = None
            if (pool is None or pool in seat.spec.pools) and (returning or not data.get('explicit_act', False)):
                program = program_holds.policy(seat)
                if program.hold.restricts:
                    harness = seat.spec.harness if pool is None else seat.declaration.for_pool(pool).harness
                    blocked = program.blocked(name, harness)
            if blocked is not None:
                refusal = blocked
            if refusal is None:
                previous = load(runtime, name)  # what a busy post puts back: this start ends nothing then
                data['phase'] = 'starting'
                save(runtime, name, data)  # claim under the same admission used by input delivery and post
        if refusal is not None:
            reason = (blocked or (f'return to {pool} held: {refusal}'
                                  if returning else f'staged pool move held. {refusal}'))
            systems = alarms.systems(service, name, ship=seat.ship, dormant=True)
            alarms.notify(service, name, None, [order.id, pool, refusal], reason if blocked else f'{name}: {reason}',
                          channel='staged-move', up=systems)
            raise ShipError(reason)  # the service's seat guard publishes the named hold
        source = seat.pool.name if pool is not None else None
        try:
            proved = ready[1][1] if ready[1] is not None else None  # the handoff the proof named, or none
            proof = _start(service, seat, service.store, data, previous=previous, unable=unable, pool=pool,
                           handoff=proved.id if proved is not None else None)
        except TransitionBusy:  # the handoff is back as it was: the next pass weighs it again
            act, due = ((f'return to {pool}', 'return') if returning else (f'move to {pool}', 'move') if pool is not None
                        else ('fresh start', 'fresh start'))
            raise BusyHeld(act, due) from None
        if returning:
            service._report_failover(seat, pool, source, proof, returning=True)
        elif pool is not None:
            service.report_pool_move(seat, f'moved to pool {pool} from {source} by qd set')
            service.log('select', seat=name, pool=pool, came_from=source, usage_unknown=unknown, proof=proof)
