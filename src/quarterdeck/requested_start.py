"""The ship's own counted start of a crew seat at its break, on its systems seat's request.

A systems seat asks a crew seat for its handoff with the fixed request (handoff_refresh.SUBJECT and request_text). The
seat answers in one turn: its handoff, an open order to itself re the request, and one clean report to ship. Until now
that report woke nobody and the start waited for the issuer's own qd fresh. Here the service is the actor and the
systems seat the issuer: once the posting turn has ended and the same exact-turn gate holds nothing, the service files
the existing counted act (handoff_refresh.act, kind refresh, why 'requested', asker ship) for that request, naming the
issuer, the report, the handoff and the launch, which the act binds and checks again through its commit.

What it answers: only a refresh-enabled crew seat (no person's session, no hand), only the newest request to its
current launch, in the canonical words, from a seat the current ship file names systems, with no use yet, answered by
exactly its one self-handoff and one clean report, whose handoff's recorded publication (delivery_hold) names this
very posting turn. Anything unproved or refused is told to Systems once (break_alert, channel 'requested') and stops.

Its journal, beside the seat's other trusted files, keeps the one terminal decision per request ('decided'), which
replies, acknowledgments and restarts after it never reopen; the one filed act ('filed', saved before it is filed, so a
restart never files it twice and an act that never ran reads as unknown); and the one standing outcome to tell
('told'). Only a positively open posting turn waits: a break that cannot be proved is told once and decided. Nothing
here starts, stops or types into a seat.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json

from . import durable, post, trusted_files
from .ship import ShipError

FILE = 'requested-start.json'
VERSION = 1
WHY = 'requested'  # the act's service-only reason; the CLI's --why never offers it
OUTCOMES = ('refused', 'stale', 'duplicate', 'failed')
LAUNCH_CHANGED = 'its launch changed before its start was filed'
RECORD_UNREADABLE = 'its record cannot be read, so its break cannot be proved'
TURN_UNPROVED = 'its turn cannot be proved ended'
DUPLICATE = 'more than one report on its request'
ANSWERED = 'its request has another answer besides its handoff and its report'
NOT_CLEAN = 'its report is not a clean answer to its request'
NOT_NAMED = 'its report does not name its open handoff'
NOT_LAST = 'its handoff and report are not both in its last turn'
NOT_POSTED = 'its handoff is not proved posted from this turn'
NOT_RECORDED = 'its record does not prove its last turn'
NOT_FILED = 'its handoff or report is not the one the start was filed on'
NO_HANDOFF = 'its request has no handoff and report from it'
WRONG_DESTINATION = 'its report on its request is not addressed to ship'

# Only fixed observations of this pass go in the journal. In particular an idle hold's
# reason can contain details from the record or screen. Its dimension is the stable fact.
RECOVERY_RECHECK = 'recovery held on recheck'
DELIVERY_ACTIVE = 'delivery unsettled'
LIFECYCLE_PENDING = 'lifecycle request pending'
LIFECYCLE_UNREADABLE = 'lifecycle request unreadable'
REFRESH_PENDING = 'refresh pending or unsettled'
REFRESH_UNREADABLE = 'refresh record unreadable'
REFRESH_UNCERTAIN = 'request uncertain at refresh check'
REFRESH_HELD = 'refresh check held'
HANDOFF_HELD = 'handoff lifecycle check held'
CALLER_HELD = 'caller request open or unreadable'
RELAUNCH_PENDING = 'relaunch pending'
RECEIPT_WORDS = {
    None: 'post attempt unfinished',
    'pending': 'post receipt pending',
    'blind': 'post delivery blind',
    'queued': 'post delivery queued',
}
INCOMING = 'incoming work still waiting'
IDLE_WORDS = {
    'record': 'idle record unavailable',
    'identity': 'identity changed during idle check',
    'error-unmeasured': 'idle check found an unmeasured error',
    'turn-unknown': 'idle turn state unknown',
    'turn-open': 'idle check found an open turn',
    'queue-unknown': 'idle queue state unknown',
    'queue-pending': 'idle check found queued input',
    'queue-unrecorded': 'idle check found unrecorded queued input',
    'input-unknown': 'idle input state unknown',
    'tools-unknown': 'idle tool state unknown',
    'tools-pending': 'idle check found pending tools',
    'completion': 'idle check lacks a recorded completion',
}
IDLE_OTHER = 'idle check inconclusive'
SCREEN_MISSING = 'final screen unavailable'
SCREEN_WORKING = 'final screen shows work'
SCREEN_UNCERTAIN = 'final working state unknown'
SCREEN_UNKNOWN = 'final screen unknown'
SCREEN_INTERRUPTED = 'final screen interrupted'
SCREEN_STARTING = 'final screen shows startup'
SCREEN_BOX = 'final composer not proved empty'
SCREEN_QUEUED = 'final screen shows queued input'
FIXED_WORDS = frozenset({LAUNCH_CHANGED, RECORD_UNREADABLE, TURN_UNPROVED, DUPLICATE, ANSWERED, NOT_CLEAN, NOT_NAMED,
                         NOT_LAST, NOT_POSTED, NOT_RECORDED, NOT_FILED, NO_HANDOFF, WRONG_DESTINATION,
                         RECOVERY_RECHECK, DELIVERY_ACTIVE, LIFECYCLE_PENDING, LIFECYCLE_UNREADABLE, REFRESH_PENDING,
                         REFRESH_UNREADABLE, REFRESH_UNCERTAIN, REFRESH_HELD, HANDOFF_HELD, CALLER_HELD, RELAUNCH_PENDING,
                         *RECEIPT_WORDS.values(), INCOMING, *IDLE_WORDS.values(), IDLE_OTHER,
                         SCREEN_MISSING, SCREEN_WORKING, SCREEN_UNCERTAIN, SCREEN_UNKNOWN, SCREEN_INTERRUPTED,
                         SCREEN_STARTING, SCREEN_BOX, SCREEN_QUEUED,
                         'its counted start found its handoff stale',
                         'its counted start was refused', 'its counted start failed',
                         'the outcome of its counted start is unknown'})


def path(runtime, name):
    return trusted_files.path(runtime, name, FILE)


def load(runtime, name) -> dict:
    try:
        data = json.loads(path(runtime, name).read_text())
    except FileNotFoundError:
        return dict(version=VERSION, decided=None, filed=None, told=None)
    except (OSError, ValueError) as error:
        raise ShipError('requested start journal unreadable; nothing is filed') from error
    if (not isinstance(data, dict) or data.get('version') != VERSION
            or any(data.get(key) is not None and not isinstance(data[key], dict)
                   for key in ('decided', 'filed', 'told'))):
        raise ShipError('requested start journal unsupported; nothing is filed')
    return data


def save(runtime, name, data) -> None:
    target = path(runtime, name)
    text = json.dumps(data, sort_keys=True) + '\n'
    if target.exists() and target.read_text() == text:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, text)


def eligible(seat) -> bool:
    """A crew seat set for refresh: up, not a person's session, not a hand. Its compaction threshold does not matter."""
    spec = seat.spec
    return bool(spec.up and getattr(spec, 'refresh', False) and not seat.session.human and spec.role != 'hand')


def request(seat, store):
    """The one request the ship may act on, or None: exactly the newest "Prepare your handoff" order to this launch
    (after its last fresh start), in the canonical words for a crew seat, from a seat the current ship file names
    systems. A newer request from anyone supersedes it, so there is then none."""
    from . import handoff_refresh
    found = handoff_refresh.current_refresh_request(store, seat.name, seat.launched())
    if found is None:
        return None
    spec = seat.ship.seats.get(found.sender)
    if (spec is None or spec.role != 'systems' or spec.name == seat.name or found.re is not None
            or found.body != handoff_refresh.request_text(False) or (found.due, found.speed) != (None, None)):
        return None
    return found


def answer_shape(seat, store, order):
    """(report, handoff, why) of ORDER's replies alone, read from the store: exactly its one self-handoff and one
    report from the seat to ship, acknowledgments aside, and no other answer; why is None when that shape holds."""
    from . import handoff_refresh
    replies = [reply for reply in store.replies(order) if reply.kind != 'ack']
    handoffs = [reply for reply in replies if (reply.kind, reply.sender, reply.to) == ('order', seat.name, seat.name)]
    reports = [reply for reply in replies if (reply.kind, reply.sender, reply.to) == ('report', seat.name, post.SHIP)]
    if len(reports) > 1:
        return None, None, DUPLICATE
    if len(replies) != len(handoffs) + len(reports) or len(handoffs) > 1:
        return None, None, ANSWERED
    if len(reports) == 1 and reports[0].body.strip() == handoff_refresh.NOT_READY:
        return reports[0], None, NOT_CLEAN  # 'Not ready': no handoff, by its own words
    if not reports or not handoffs:
        return None, None, NO_HANDOFF
    return reports[0], handoffs[0], None


def proof(seat, store, order, record, reading, *, report_id=None, handoff_id=None, held=None):
    """(report, handoff, why) for ORDER's one clean answer: why is None only when every part is proved.

    Its replies are exactly its one self-handoff (the open order the request asks for, which is not a second answer)
    and one report from the seat to ship; acknowledgments claim and do not count. The report's statement is clean
    (handoff_refresh._statement) and names that very handoff. The handoff's recorded publication (delivery_hold) is
    its digest and this posting turn (compaction._posting_turn), and both posts are in the last completed turn
    (compaction.posted_in_last_turn). REPORT_ID and HANDOFF_ID, where given, must still be those very posts. HELD,
    where given (a dict), receives under 'hold' the delivery hold record this proof read, only when every part is
    proved: the very reading the publication was proved from, for the caller's decision."""
    from . import compaction, delivery_hold, handoff_refresh
    report, handoff, why = answer_shape(seat, store, order)
    if why is not None:
        return report, handoff, why
    if report_id is not None and report.id != report_id or handoff_id is not None and handoff.id != handoff_id:
        return None, None, NOT_FILED
    named, why = handoff_refresh._statement(report, False, seat.ship, store, seat)
    if why is not None:
        return report, handoff, NOT_CLEAN  # its statement's own words may name other posts: the fixed words only
    if named not in (handoff.id, handoff.short):
        return report, handoff, NOT_NAMED
    if handoff.re != order.id or not order.at <= handoff.at <= report.at or not store.is_open(handoff):
        return report, handoff, NOT_NAMED
    state = reading.state
    if state is None or not reading.complete or state.last_input_at is None:
        return report, handoff, NOT_RECORDED
    if not compaction.posted_in_last_turn(state, handoff.at, report.at):
        return report, handoff, NOT_LAST
    try:
        data = delivery_hold.load(seat.ship.runtime, seat.name)
        evidence = delivery_hold.publication(data, handoff.id)
    except ShipError:
        data = evidence = None
    if (evidence is None or evidence.get('digest') != delivery_hold.digest(handoff)
            or evidence.get('turn') != compaction._posting_turn(seat, record, reading, order, handoff.at)):
        return report, handoff, NOT_POSTED
    if held is not None:
        held['hold'] = data
    return report, handoff, None


def hold(seat, order, record, reading, *, displaced=False):
    """The exact-turn gate an armed compaction start passes, for this answer: arm_uncertainty with no lift (the
    counted-turn lift is the threshold's alone), the holds compaction.obstruction keeps, then the shared idle proof
    with its second witness, and the screen. Its words, or None.

    DISPLACED: this proved answer is the compaction journal's committed displacement of a lapsed reservation
    (compaction.lapse_commit), and so its counted turn, as a threshold's is. It then lifts the recorded queue alone, as
    the threshold's counted turn does (compaction.counted_idle): arm_uncertainty and the idle proof read the same state
    without that queue. The composer and the queue the screen shows still hold, and so does everything else; a
    grouped restart unread (idle.unlifted_queue_error) is not waiting input, and this reading keeps it whatever a later
    one says."""
    from dataclasses import replace
    from . import compaction, handoff_refresh, idle, pending, recovery, relaunch_intent
    from .door import Door
    state = reading.state
    kept = state.queue_error if idle.unlifted_queue_error(state) else None
    read = replace(state, queued=(), queue_error=kept) if displaced else state
    if (uncertain := compaction.arm_uncertainty(read, recovery.held(seat), idle.refresh_screen(Door(seat), state))) is not None:
        return uncertain
    if recovery.held(seat):
        return RECOVERY_RECHECK
    if pending.active(seat):
        return DELIVERY_ACTIVE
    # lifecycle_pending is exactly this single reading tested against None.
    selection = getattr(seat, '_queued_subscription', None)
    lifecycle = compaction.lifecycle_reading(seat.ship.runtime, seat.name, selection=selection)
    if lifecycle is not None:
        return LIFECYCLE_PENDING if lifecycle == 'pending' else LIFECYCLE_UNREADABLE
    if reason := compaction.refresh_hold(seat):
        if reason == compaction.REFRESH_PENDING:
            return REFRESH_PENDING
        if reason == compaction.REFRESH_UNREADABLE:
            return REFRESH_UNREADABLE
        if reason == compaction.LIFECYCLE_UNCERTAIN:
            return REFRESH_UNCERTAIN
        return REFRESH_HELD
    # What the counted act's own checks hold, read here first: recovery, the write bound, a pending relaunch, a
    # lifecycle request, the compaction journal's own readiness, a staged handoff, a refused conversation, and an open
    # request of the seat's own.
    if handoff_refresh.lifecycle_hold(seat):
        return HANDOFF_HELD
    if handoff_refresh.open_caller_request(seat.ship.runtime, seat.name):
        return CALLER_HELD
    if relaunch_intent.pending(seat):
        return RELAUNCH_PENDING
    attempts, store = post.Attempts(seat.ship.runtime), post.Store(seat.ship.runtime)
    for value in attempts.latest(seat.name).values():
        if value in (None, 'pending', 'blind', 'queued'):
            return RECEIPT_WORDS[value]
    if any(message.id != order.id for message in attempts.undelivered(store, seat.name)):
        # The request itself is answered by the seat's own report, as the gate excludes its threshold request.
        return INCOMING
    record_hold = None

    def observe(event, **fields):
        nonlocal record_hold
        if event == 'record':
            record_hold = fields['hold']

    proved = idle.reading(seat, observe=observe)
    found = proved.hold
    if displaced and found is not None and found.dimension in compaction.QUEUE_HOLDS:
        found, _ = compaction.counted_idle(seat, proved, record_hold)
    if found is not None:
        return IDLE_WORDS.get(found.dimension, IDLE_OTHER)
    screen = idle.refresh_screen(Door(seat), state)
    if screen is None:
        return SCREEN_MISSING
    if (working := screen.working) is not False:
        return SCREEN_WORKING if working is True else SCREEN_UNCERTAIN
    if screen.unknown:
        return SCREEN_UNKNOWN
    if screen.interruption:
        return SCREEN_INTERRUPTED
    if screen.starting:
        return SCREEN_STARTING
    if screen.box != '':
        return SCREEN_BOX
    if screen.queued:
        return SCREEN_QUEUED
    return None


RELEASES_KEPT = 8  # pending releases kept; each lasts at most its hold's own deadline


ACTIVE, OVER, UNKNOWN = 'active', 'over', 'unknown'  # a binding's hold, as read now


def _hold_binding(order, handoff, held):
    """What to release for exactly this refused, proved answer, or None: the delivery hold record the proof itself
    read under this admission (HELD), when it is complete and exactly this answer's own (the refresh rule's, holding,
    this request, handoff and digest), bound whole: its launch, boot, arming time and deadline. No second lookup, no
    absent, null or partial launch and no guessed deadline: anything less binds nothing."""
    from . import delivery_hold
    if not isinstance(held, dict) or held.get('owner') != 'refresh' or held.get('state') != 'holding':
        return None
    digest = delivery_hold.digest(handoff)
    if (held.get('request'), held.get('handoff'), held.get('digest')) != (order.id, handoff.id, digest):
        return None
    launch = held.get('launch')
    if (not isinstance(launch, dict) or not launch or not all(launch.values())
            or not isinstance(held.get('boot'), str) or not held['boot']
            or _moment(held.get('at')) is None or _moment(held.get('until')) is None):
        return None
    return dict(request=order.id, handoff=handoff.id, digest=digest, launch=launch, boot=held['boot'],
                at=held['at'], until=held['until'])


def _pending(data) -> list:
    """The journal's pending releases, each a complete binding; a malformed list reads as none and is never acted
    on or rewritten by a guess."""
    releases = data.get('releases') if isinstance(data, dict) else None
    if not isinstance(releases, list):
        return []
    return [entry for entry in releases
            if isinstance(entry, dict) and isinstance(entry.get('launch'), dict) and entry['launch']
            and all(entry['launch'].values())
            and all(isinstance(entry.get(key), str) and entry[key]
                    for key in ('request', 'handoff', 'digest', 'boot', 'at', 'until'))
            and _moment(entry['at']) is not None and _moment(entry['until']) is not None]


def _moment(text):
    """An aware moment from its ISO text, or None."""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else None


def _state(seat, entry, now):
    """ACTIVE only where the hold is positively the very one the proof read and bound, unclaimed and releasable now:
    its record readable and identical in request, handoff, digest, launch, boot, arming time and deadline, the
    refresh rule's, holding, before its deadline, on the boot and the seat's launch read now, with no use of the
    request but a refused one and its handoff published with that digest. OVER only on proof: past the binding's own
    bound, no hold on file, any of those fields different (replaced or re-armed, even with the same ids), another
    owner, an ended or taken hold, its deadline passed, or a boot or launch read now that differs. UNKNOWN for
    anything that cannot be read now, or a live use: kept, never acted on."""
    from . import delivery_hold, handoff_refresh
    runtime = seat.ship.runtime
    if now >= _moment(entry['until']) + delivery_hold.HOLD:
        return OVER  # the binding's own bound: a taken hold runs at most one more HOLD
    try:
        held = delivery_hold.load(runtime, seat.name)
    except ShipError:
        return UNKNOWN
    if held is None:
        return OVER
    if not isinstance(held, dict):
        return UNKNOWN
    if ((held.get('request'), held.get('handoff'), held.get('digest'), held.get('launch'), held.get('boot'),
         held.get('at'), held.get('until')) != (entry['request'], entry['handoff'], entry['digest'], entry['launch'],
                                                entry['boot'], entry['at'], entry['until'])
            or held.get('owner') != 'refresh'):
        return OVER  # replaced or re-armed: not the very hold the proof read, whatever its ids
    state = held.get('state')
    if state == 'taken' or state in delivery_hold.ENDED:
        return OVER  # taken over by a start, or ended
    if state != 'holding':
        return UNKNOWN
    until = _moment(held.get('until'))
    if until is None:
        return UNKNOWN
    if now >= until:
        return OVER  # expired
    current, booted = delivery_hold.launch(runtime, seat.name), delivery_hold.boot()
    if current is None or not booted:
        return UNKNOWN
    if held.get('launch') != current or held.get('boot') != booted:
        return OVER  # the seat now runs another launch or boot: this hold no longer holds it
    try:  # the request's own use record, read directly (the release's own check still reads them all)
        use = json.loads((handoff_refresh.folder(runtime) / f"{entry['request']}.json").read_text())
    except FileNotFoundError:
        use = None
    except (OSError, ValueError):
        return UNKNOWN
    if use is not None and (not isinstance(use, dict) or use.get('phase') != 'refused'):
        return UNKNOWN  # a live, failed or unreadable use: never released here, and never dropped on it
    try:
        published = post.Store(runtime).get(entry['handoff'])
    except ShipError:
        return UNKNOWN
    if delivery_hold.digest(published) != entry['digest']:
        return UNKNOWN
    return ACTIVE


def release_refused(seat) -> None:
    """After the pass's decision, outside it: end the delivery hold of a request this journal refused after proving
    its answer, and nothing else. Only for a seat still eligible (a refresh-enabled crew seat, up): a seat now a
    person's, a hand's or off keeps its bindings untouched. No lock is taken unless a binding's hold reads ACTIVE now.
    Then the seat's lifecycle claim is taken first, without waiting (another act holds the seat: a later pass looks
    again), then its post; everything is read again under both, the hold is ended by
    delivery_hold.release_refused_refresh with its own checks, and whether it ended is read again from the hold,
    never taken from the call. A binding is dropped only on proof (OVER); one ACTIVE or UNKNOWN is kept, each within its
    own bound. A save that fails after the hold ended leaves it ended; a later pass drops the binding."""
    from . import delivery_hold, lifecycle
    if not eligible(seat):
        return
    runtime = seat.ship.runtime
    try:
        pending = _pending(load(runtime, seat.name))
    except ShipError:
        return
    if not pending:
        return
    states = [_state(seat, entry, post.now()) for entry in pending]
    if ACTIVE not in states:
        if OVER in states:
            try:  # drop only what is proved over, under the post; no lifecycle claim for that
                with post.admission(runtime, seat.name):
                    data = load(runtime, seat.name)
                    kept = [entry for entry in _pending(data) if _state(seat, entry, post.now()) != OVER]
                    if kept != _pending(data):
                        data['releases'] = kept
                        save(runtime, seat.name, data)
            except (OSError, ShipError):
                pass
        return
    try:
        with seat._lifecycle(automatic=True):
            with post.admission(runtime, seat.name):
                data = load(runtime, seat.name)
                kept = []
                for entry in _pending(data):
                    state = _state(seat, entry, post.now())
                    if state == ACTIVE:
                        delivery_hold.release_refused_refresh(runtime, seat.name, entry['request'], now=post.now())
                        state = _state(seat, entry, post.now())  # read again from the hold itself
                    if state != OVER:
                        kept.append(entry)
                data['releases'] = kept
                save(runtime, seat.name, data)
    except (lifecycle.Busy, OSError, ShipError):
        return  # another act holds the seat, or a state cannot be read or saved: a later pass looks again


def _tell(data, *, order, report, handoff, issuer, outcome, word):
    data['told'] = dict(request=order, report=report, handoff=handoff, issuer=issuer, outcome=outcome, word=word)


def step(seat, store, *, now=None, service=None):
    """One look, on the service pass. Returns (order id, act name) for the caller to file after this returns, or None.

    Under the seat's post: a filed act's outcome is read (and told once); otherwise its newest systems request is
    decided once per exact set of replies, at the exact end of the posting turn. The act's name and every bound field
    are saved before the caller files it."""
    from . import auto_refresh, compaction
    if not eligible(seat):
        return None
    runtime, now = seat.ship.runtime, now or datetime.now(timezone.utc)
    with post.admission(runtime, seat.name):
        data = load(runtime, seat.name)
        filed = data.get('filed')
        if filed is not None and filed.get('outcome') is None:
            if _outcome(seat, data, filed, store, now):
                save(runtime, seat.name, data)
            return None  # one act at a time: while its outcome is open, nothing else is decided
        order = request(seat, store)
        if order is None:
            return None
        decided = data.get('decided') or {}
        if decided.get('request') == order.id or filed is not None and filed.get('id') == order.id:
            # One terminal decision per request, whatever replies, acknowledgments or restarts come after it: a new
            # request from Systems is a new decision, and a refused one keeps the notice it was given.
            return None
        if auto_refresh._used(runtime, order.id):
            return None  # spent by another act, its issuer's own qd fresh among them: that act reports its outcome
        replies = store.replies(order)
        answers = [reply for reply in replies if (reply.kind, reply.sender) == ('report', seat.name)]
        reports = [reply for reply in answers if reply.to == post.SHIP]
        if not answers:
            return None  # nothing answered yet: no record is read for it
        common = dict(order=order.id, report=(reports or answers)[-1].id, issuer=order.sender)
        try:
            record, reading, _ = compaction.current(seat)
        except (ShipError, OSError):  # either way its break cannot be proved: decided below, never later
            record = reading = None
        if reading is not None and reading.state is not None and reading.state.turn_open is True:
            # The record positively shows its posting turn open (reading.complete is that turn's own end, never true
            # here): the report waits for its exact end. An unknown or unreadable turn is decided below, once.
            return None
        if reading is None or not reading.complete or reading.state.turn_open is not False:
            # Its break cannot be proved: never a later automatic attempt on this request; Systems is told once.
            data['decided'] = dict(request=order.id, outcome='unproved')
            _tell(data, handoff=None, outcome='stale',
                  word=RECORD_UNREADABLE if reading is None else TURN_UNPROVED, **common)
            save(runtime, seat.name, data)
            return None
        handoffs = [reply for reply in replies if (reply.kind, reply.sender, reply.to) == ('order', seat.name, seat.name)]
        newest = max(handoffs, key=lambda reply: (reply.at, reply.id), default=None)
        if not reports:
            # Its only report went to another seat than ship: never a clean answer, and never asked again for one here.
            data['decided'] = dict(request=order.id, outcome='refused')
            _tell(data, handoff=newest.id if newest is not None else None, outcome='stale', word=WRONG_DESTINATION,
                  **common)
            save(runtime, seat.name, data)
            return None
        if newest is not None and (word := compaction.lapse_block(runtime, seat.name, order.id, newest.id)) is not None:
            # Another reservation stands against this answer and its lapse is not proved for it: refused, whatever the
            # queue reads or the proof would say of a hold that cannot be read, and neither reservation is released.
            data['decided'] = dict(request=order.id, outcome='refused')
            _tell(data, handoff=newest.id, outcome='refused', word=word, **common)
            save(runtime, seat.name, data)
            return None
        proved = {}  # the hold record the proof itself read, under this admission
        report, handoff, why = proof(seat, store, order, record, reading, held=proved)
        if why is not None:
            if report is not None and report.body.strip() == _not_ready():
                data['decided'] = dict(request=order.id, outcome='not-ready')
                save(runtime, seat.name, data)
                return None  # 'Not ready': the report itself tells its issuer, and the ship was asked nothing
            data['decided'] = dict(request=order.id, outcome='refused')
            outcome = 'duplicate' if why == DUPLICATE else 'stale'
            _tell(data, handoff=handoff.id if handoff is not None else None, outcome=outcome, word=why, **common)
            save(runtime, seat.name, data)
            return None
        common['report'] = report.id
        state, lapse_why = _displacement(seat, store, order, handoff, terminal=False)  # decided just below
        displaced = state == 'committed'
        if lapse_why is not None:
            # A lapse bound to this very answer that cannot be established refuses it, whatever the queue reads:
            # uncertainty never falls through to a start. Systems is told its word once.
            data['decided'] = dict(request=order.id, outcome='refused')
            _tell(data, handoff=handoff.id, outcome='refused', word=lapse_why, **common)
            save(runtime, seat.name, data)
            return None
        from . import queued_subscription
        # The request is filed after this admission. Dispatch must independently
        # prove the pair from the published queue before taking either request.
        with queued_subscription.automatic(service, seat, order):
            held = hold(seat, order, record, reading, displaced=displaced)
        if held is not None:
            data['decided'] = dict(request=order.id, outcome='refused')
            word = held if held in FIXED_WORDS else compaction.fixed_word(held)
            _tell(data, handoff=handoff.id, outcome='refused', word=word, **common)
            if (binding := _hold_binding(order, handoff, proved.get('hold'))) is not None:
                # Its own delivery hold, as it stands for exactly this proved answer, to be ended after this decision
                # (release_refused); another request's pending release stays as it is.
                others = [entry for entry in _pending(data) if entry['request'] != order.id]
                data['releases'] = (others + [binding])[-RELEASES_KEPT:]
            save(runtime, seat.name, data)
            return None
        data['decided'] = dict(request=order.id, outcome='filed')
        name = auto_refresh._act_name(now, order.id)
        data['filed'] = dict(id=order.id, act=name, filed=now.isoformat(), report=report.id, handoff=handoff.id,
                             issuer=order.sender, launch=compaction.launch_key(seat), outcome=None)
        save(runtime, seat.name, data)  # before it is filed: a restart finds it filed, never files it again
        return order.id, name


def displace_locked(seat, store, runtime):
    """Under the seat's post: (state, why) of its systems seat's current request by the one rule (compaction.
    lapse_commit), committing a bound candidate where that request's one clean answer is proved now (proof, at the
    exact end of its posting turn). 'none' where no request names a competing reservation or a displacement (the
    ordinary semantics stand); 'committed' where its displacement stands; 'refused' with the fixed word otherwise:
    against a competing reservation, an answer whose record cannot be read or whose proof fails is refused in that
    proof's own word, never taken for 'none'. Nothing is filed here; a commit whose save fails is decided and told
    once (commit, refuse), and nothing else is decided or told."""
    from . import compaction
    data = _displaceable(seat, runtime)
    if data is None:
        return 'none', None
    order = request(seat, store)
    if order is None:
        return 'none', None
    if data.get('displaced') != order.id and not compaction._competing(seat.name, data, order.id):
        return 'none', None
    handoff, why = proved_answer(seat, store, order)
    if why is not None:
        return 'refused', why
    state, word = _displacement(seat, store, order, handoff)
    return (state, None) if state == 'committed' else ('refused', word or compaction.LAPSE_UNPROVED)


def proved_answer(seat, store, order, *, read_only=False):
    """(handoff, None) for ORDER's one clean current answer at the exact end of its posting turn (proof), or (None,
    the fixed word): an open or unreadable turn, a missing, unclean, doubled or extra answer, a stale or unposted one.
    READ_ONLY reads the record as qd down's verdict does (compaction.current(read_only=True)), writing nothing."""
    from . import compaction
    try:
        record, reading, _ = compaction.current(seat, read_only=read_only)
    except (ShipError, OSError):
        return None, RECORD_UNREADABLE
    if reading is None or not reading.complete or reading.state is None or reading.state.turn_open is not False:
        return None, TURN_UNPROVED
    _, handoff, why = proof(seat, store, order, record, reading)
    return (None, why) if why is not None else (handoff, None)


def _displaceable(seat, runtime):
    """The compaction journal on file where a displacement could apply to this seat, or None: an eligible crew seat
    set for compactions whose journal holds a displacement or an unspent reservation. An unreadable journal is None:
    its own holds speak for it."""
    from . import compaction
    try:
        data = compaction.load(runtime, seat.name)
    except ShipError:
        return None
    if not data or not (data.get('displaced') or (not data.get('disabled') and data.get('reserved')
                                                  and data['reserved'] not in data['used'])):
        return None  # no displacement and no unspent reservation on file: an ordinary path reads nothing more
    if not eligible(seat) or not seat.spec.fresh_after_compactions:
        return None
    return data


def displace(seat, runtime):
    """displace_locked under the seat's own post in the ship's RUNTIME, for qd fresh before it selects. Only where a
    displacement could apply (_displaceable, read first without the post) is the post taken: an ordinary seat, a hand
    among them, meets a busy post at its own transition, in that transition's own words. Under the post everything is
    read again. A busy post or another failure there is its own error, raised as it is: never 'none', and never
    another route."""
    if _displaceable(seat, runtime) is None:
        return 'none', None
    with post.admission(runtime, seat.name):
        return displace_locked(seat, post.Store(runtime), runtime)


def _displacement(seat, store, order, handoff, *, terminal=True):
    """(state, why) for ORDER's proved answer HANDOFF, under the seat's post, by the one rule every caller shares:
    commit, read on the compaction journal on file. 'committed' where the journal holds it as its committed
    displacement of a lapsed reservation, saved; 'refused' with a fixed word where a lapse bound to that very answer
    cannot be established or its commit cannot be saved; 'none' where no reservation competes and none names it, so
    the ordinary semantics of a systems request stand. A journal that cannot be read binds nothing here, and its own
    holds speak for it."""
    from . import compaction
    try:
        data = compaction.load(seat.ship.runtime, seat.name)
    except ShipError:
        return 'none', None
    if data is None or not seat.spec.fresh_after_compactions:
        return 'none', None
    return commit(seat, store, data, order, handoff, terminal=terminal)


def commit(seat, store, data, order, handoff, *, terminal=True):
    """(state, why): one decision (compaction.lapse_commit, which reads the rule once and commits a candidate that
    passes) on DATA, the compaction journal its caller read under the seat's post, then its save. 'none' and 'refused'
    are lapse_commit's own. A save that fails is a terminal refusal: LAPSE_UNSAVED where the record on file is still
    the one before it, LAPSE_SAVE_UNCERTAIN where it is not (it may hold the commit: no rollback is claimed or tried).
    DATA is left as the file now reads, so no caller saves the commit again. TERMINAL (every command path) records the
    request decided and its issuer told once (refuse); the ship's own pass, which keeps its own journal open, records
    that itself."""
    from . import compaction
    before = json.loads(json.dumps(data))
    state, why = compaction.lapse_commit(seat, data, store, order, handoff)
    if state != 'committed' or data == before:
        return state, why
    try:
        compaction.save(seat.ship.runtime, seat.name, data)
    except (OSError, ShipError):
        try:
            left = compaction.load(seat.ship.runtime, seat.name)
        except ShipError:
            left = None
        word = compaction.LAPSE_UNSAVED if left == before else compaction.LAPSE_SAVE_UNCERTAIN
        data.clear()
        data.update(left if isinstance(left, dict) else before)
        if terminal:
            refuse(seat, store, order, handoff, word)
        return 'refused', word
    return 'committed', None


def refuse(seat, store, order, handoff, word) -> bool:
    """Record ORDER decided, refused in WORD, with its issuer's one notice (told: break_alert.requested), under the
    seat's post, unless an earlier decision of it or an act still open stands. False where this journal cannot be read
    or written: then nothing durable records the refusal (the command still refuses)."""
    runtime = seat.ship.runtime
    try:
        data = load(runtime, seat.name)
        decided, filed = data.get('decided') or {}, data.get('filed') or {}
        if (decided.get('request') == order.id or filed.get('id') == order.id
                or filed and filed.get('outcome') is None):
            return False
        reports = [reply for reply in store.replies(order)
                   if (reply.kind, reply.sender, reply.to) == ('report', seat.name, post.SHIP)]
        data['decided'] = dict(request=order.id, outcome='refused')
        _tell(data, order=order.id, report=reports[-1].id if reports else None, handoff=handoff.id,
              issuer=order.sender, outcome='refused', word=word)
        save(runtime, seat.name, data)
        return True
    except (OSError, ShipError):
        return False


def file(seat, order_id, name) -> None:
    """The existing counted act's request, filed by the service as its own act: why 'requested', asker the ship, with
    the issuer, report, handoff and launch the journal saved first, under the name it saved. Never a caller proof.

    Between the saved decision and this filing the seat may have exited and been started again (crew exit recovery):
    under the seat's post, a launch that is no longer the saved one stops this request here, settled and told once,
    and it is never filed. A launch that changes after the filing is refused by the act itself (bound)."""
    from . import compaction, request_queue
    runtime = seat.ship.runtime
    with post.admission(runtime, seat.name):
        data = load(runtime, seat.name)
        filed = data.get('filed') or {}
        if filed.get('id') != order_id or filed.get('act') != name or filed.get('outcome') is not None:
            return
        if compaction.launch_key(seat) != filed.get('launch'):
            filed['outcome'] = 'refused'
            _tell(data, order=order_id, report=filed.get('report'), handoff=filed.get('handoff'),
                  issuer=filed.get('issuer'), outcome='refused', word=LAUNCH_CHANGED)
            save(runtime, seat.name, data)
            return
    request_queue.enqueue(seat.ship.runtime, 'refresh', dict(
        seat=seat.name, order=order_id, why=WHY, asker=post.SHIP, issuer=filed['issuer'], report=filed['report'],
        handoff=filed['handoff'], launch=filed['launch']), name=name)


def bound(seat, name, requested) -> str | None:
    """Why the act named NAME may not act on REQUESTED (its issuer, report, handoff and launch), or None: it must be
    exactly the act this journal saved and filed, for the seat's current launch."""
    from . import compaction
    try:
        filed = load(seat.ship.runtime, seat.name).get('filed') or {}
    except ShipError:
        return 'its requested start journal cannot be read'
    if (filed.get('act') != name or filed.get('outcome') is not None
            or any(filed.get(key) != requested.get(key) for key in ('issuer', 'report', 'handoff', 'launch'))):
        return 'it is not the start the ship filed for this request'
    if compaction.launch_key(seat) != filed['launch']:
        return 'its launch is not the launch the start was filed for'
    return None


def _outcome(seat, data, filed, store, now) -> bool:
    """A filed act's outcome, from its use record or its own answer (auto_refresh._outcome): Systems is told once
    where the act told nobody (refused before it saved a use, or never ran). Returns whether anything changed."""
    from . import auto_refresh
    outcome = auto_refresh._outcome(seat.ship.runtime, store, seat, filed, now)
    if outcome in (None, 'answered', 'not-ready'):
        return False  # the act waits or is under way; its use decides
    filed['outcome'] = outcome
    if outcome == 'done' or outcome != 'unknown' and auto_refresh._used(seat.ship.runtime, filed['id']):
        return True  # it started, or its act saved a use and told its issuer itself: one notice, never two
    why = auto_refresh._refusal(seat.ship.runtime, filed, seat.name) or {
        'stale': 'its counted start found its handoff stale', 'refused-before-stop': 'its counted start was refused',
        'refused': 'its counted start was refused', 'failed': 'its counted start failed',
        'unknown': 'the outcome of its counted start is unknown'}.get(outcome, 'its counted start was refused')
    _tell(data, order=filed['id'], report=filed.get('report'), handoff=filed.get('handoff'),
          issuer=filed.get('issuer'), outcome='failed' if outcome in ('failed', 'unknown') else 'refused', word=why)
    return True


def _not_ready():
    from .handoff_refresh import NOT_READY
    return NOT_READY
