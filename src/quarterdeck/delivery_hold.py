"""Ordinary deliveries held between a seat's qualifying handoff and its fresh start.

When a seat publishes the handoff that answers its own open refresh or compaction request, proved by its own posting
process in its open turn, the same post admission arms a hold for that seat once the handoff is published, bound to
the request, the handoff's id and bytes, the seat's launch and the machine's boot. For ten minutes from that
publication, ordinary posts to the seat are held from every delivery route (the door, a resend, the inbox watch and
its wake): none opens an attempt, and the fresh start carries every one of them, open, in the successor's index. Of
the ship's own messages it holds only its routine notices (post_notices.routine) and explicitly marked timer orders
without a speed, and those never past the ten minutes,
even while a start has taken the hold over, nor once a refusal of its request is on record. A post due by the
moment the hold would release it, read as one zoned instant, passes (_due_by); a crew post whose due time cannot be
read so stays held, as every crew post is. Alarms, the ship's other orders and questions, acks and the operator's own
posts keep their route. An attempt already in flight goes on.

The hold ends at its deadline, by `qd fresh --cancel`, when the boot or the seat's launch changes, when its request can
no longer be used, or when a fresh start takes it over into its own launch and then records the successor (done) or
fails (failed). Ordinary delivery then resumes by its own arrival and retry paths. One hold per request and per
handoff, never extended: a second qualifying handoff while one runs arms nothing. A hold file that cannot be read
holds nothing, authorizes no fresh start and says so on the status line; cancel ends it.

A hold ends when the launch changes. One nested compaction-resume publication does not extend the hold or hold
ordinary delivery on the new launch.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic, sleep

from . import durable
from .ship import ShipError

VERSION = 1
HOLD = timedelta(minutes=10)
STATES = ('holding', 'taken', 'expired', 'cancelled', 'failed', 'done')
ENDED = ('expired', 'cancelled', 'failed', 'done')
OWNERS = ('refresh', 'compaction')  # the record that owns the request the handoff answers
RESUME_KIND = 'compaction-resume'  # one renewed publication on a later launch; not a second hold
KEPT = 32  # the handoffs and requests a seat has armed holds with, newest last: none arms a second
LINE = '{seat}: asked, deliveries held for fresh start'  # the seat was asked for its handoff and has given it
UNREADABLE = '{seat}: delivery hold unreadable; deliveries go on and it authorizes no fresh start'
HELD_DETAIL = 'held for its fresh start; carried by the successor'
RESEND_HELD = '{short}: {seat} holds its deliveries for its fresh start; not resent, the successor carries it'


def folder(runtime) -> Path:
    return Path(runtime) / 'post' / 'delivery-hold'


def path(runtime, seat) -> Path:
    if Path(seat).name != seat or seat in ('.', '..'):
        raise ShipError('invalid delivery hold seat identity')
    return folder(runtime) / f'{seat}.json'


def digest(message) -> str:
    return sha256(json.dumps(message.to_json(), sort_keys=True).encode()).hexdigest()


def boot() -> str | None:
    from .start_attempt import boot_id
    return boot_id()


def launch(runtime, seat) -> dict | None:
    """The seat's launch on file, by the identity a delivery reads: its pane, process and launch time."""
    from . import trusted_files
    try:
        data = json.loads(trusted_files.path(Path(runtime), seat, trusted_files.LAUNCH).read_text())
    except (OSError, ValueError, ShipError):
        return None
    if not isinstance(data, dict):
        return None
    return {key: data.get(key) for key in ('pane', 'pid', 'at')}


def _moment(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise ValueError('a hold time without its zone')
    return value


def _posting_turn(turn):
    return (isinstance(turn, dict) and isinstance(turn.get('record'), str) and bool(turn.get('turn'))
            and (turn.get('input_at') is None or _moment(turn['input_at']) is not None))


def _launch_shape(value):
    if not isinstance(value, dict) or set(value) != {'pane', 'pid', 'at'}:
        raise ValueError('delivery hold resume publication')
    if any(value[key] in (None, '') for key in ('pane', 'pid', 'at')):
        raise ValueError('delivery hold resume publication')


def _typed_launch(value):
    """A launch identity in the form publication writes: a string pane, an int pid and a zoned time."""
    _launch_shape(value)
    if (not isinstance(value.get('pane'), str) or type(value.get('pid')) is not int
            or not isinstance(value.get('at'), str)):
        raise ValueError('delivery hold resume publication')
    return _moment(value['at'])


def _resume_form(data, proof):
    """The one nested compaction-resume publication, or ValueError. A same-launch publication has no kind.

    The keys are the discriminator, the handoff, the request, the owner, the new launch, the prior launch, the
    digest, the time and the posting turn. A nonempty clearance digest may be added later, and nothing else.
    The prior launch is the hold's own launch and differs from the new one. Both launches are typed and ordered,
    and both owners are compaction, the same rule publication already requires. The turn names its start, its
    input time, its record and its conversation. This reads no boot: a reboot must not make an ordinary hold
    unreadable.
    """
    keys = {'kind', 'handoff', 'request', 'owner', 'launch', 'prior_launch', 'digest', 'at', 'turn'}
    present = set(proof)
    if present != keys and present != keys | {'clear_report'}:
        raise ValueError('delivery hold resume publication')
    if proof.get('kind') != RESUME_KIND:
        raise ValueError('delivery hold resume publication')
    if 'clear_report' in proof and (not isinstance(proof.get('clear_report'), str) or not proof['clear_report']):
        raise ValueError('delivery hold resume publication')
    if _typed_launch(proof.get('prior_launch')) >= _typed_launch(proof.get('launch')):
        raise ValueError('delivery hold resume publication')
    if proof['prior_launch'] != data['launch'] or proof['launch'] == data['launch']:
        raise ValueError('delivery hold resume publication')
    if proof.get('request') != data['request'] or proof.get('owner') != data['owner']:
        raise ValueError('delivery hold resume publication')
    if data.get('owner') != 'compaction' or proof.get('owner') != 'compaction':
        raise ValueError('delivery hold resume publication')
    if not isinstance(proof.get('handoff'), str) or not proof['handoff'] or proof['handoff'] in data['used']:
        raise ValueError('delivery hold resume publication')
    if not isinstance(proof.get('digest'), str) or not proof['digest']:
        raise ValueError('delivery hold resume publication')
    turn = proof.get('turn')
    if (not _posting_turn(turn) or turn.get('input_at') is None or not isinstance(turn.get('start'), str)
            or not turn['start'] or not isinstance(turn.get('conversation'), str) or not turn['conversation']):
        raise ValueError('delivery hold resume publication')
    if _moment(proof['at']) < _moment(data['at']):
        raise ValueError('delivery hold resume publication')


def load(runtime, seat) -> dict | None:
    """The seat's hold, or None; any field out of form reads as unreadable (ShipError), never another error."""
    try:
        data = json.loads(path(runtime, seat).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ShipError('delivery hold unreadable') from error
    try:
        strings = ('request', 'handoff', 'digest', 'boot', 'at', 'until', 'state', 'owner', 'operator')
        if (not isinstance(data, dict) or data.get('version') != VERSION or data.get('seat') != seat
                or any(not isinstance(data.get(key), str) for key in strings) or data['state'] not in STATES
                or data['owner'] not in OWNERS or not isinstance(data.get('launch'), dict)
                or set(data['launch']) != {'pane', 'pid', 'at'}
                or any(not isinstance(data.get(key), list) or any(not isinstance(item, str) for item in data[key])
                       for key in ('used', 'requests'))):
            raise ValueError('delivery hold form')
        if not _moment(data['at']) < _moment(data['until']):
            raise ValueError('delivery hold times')
        if 'turn' in data and not _posting_turn(data['turn']):
            raise ValueError('delivery hold posting turn')
        if 'publication' in data:
            proof = data['publication']
            if not isinstance(proof, dict):
                raise ValueError('delivery hold successor publication')
            if 'kind' in proof:
                # A changed launch is readable only as this strict proof. Three matching fields are not enough.
                _resume_form(data, proof)
            elif (any(proof.get(key) != data[key] for key in ('launch', 'request', 'owner'))
                    or not isinstance(proof.get('handoff'), str) or proof['handoff'] in data['used']
                    or not isinstance(proof.get('digest'), str) or _moment(proof['at']) < _moment(data['at'])
                    or not _posting_turn(proof.get('turn')) or proof['turn'].get('input_at') is None):
                raise ValueError('delivery hold successor publication')
    except (ValueError, TypeError, KeyError) as error:
        raise ShipError('delivery hold unreadable') from error
    return data


def save(runtime, seat, data) -> None:
    target = path(runtime, seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, json.dumps(data, sort_keys=True) + '\n')


# -- the drop-time proof ---------------------------------------------------------------------------------------------

def proofs(runtime) -> Path:
    return Path(runtime) / 'post' / 'handoff-proofs'


def _seat(ship, name):
    from .seat import Seat
    return Seat(ship, ship.seat(name), None)


def _seat_at(runtime, name):
    """The seat as its ship file declares it, for the service's admission, which knows only the runtime."""
    from . import ship as shipmod
    return _seat(shipmod.load(Path(runtime).parent), name)


def turn_identity(seat, record, reading, request=None, handoff_at=None):
    """The open or last turn's identity to publish and to compare for a handoff answering REQUEST, posted at
    HANDOFF_AT: the compaction reading's own turn, or, where the program's reader proves the request's one accepted
    watch batch on this launch (handoff_refresh._request_delivery, the start's own evidence) was received by the
    callback that opened the turn after that typed prompt, that callback's (capabilities.receiving_turn_reader). A post
    that answers no request (a standalone self handoff), a direct receipt, two accepted batches, no batch, or anything
    unreadable keeps the reading's own turn. Publication, admission and every check read it by this one rule."""
    from .harness import capabilities
    reader = capabilities.receiving_turn_reader(getattr(seat.harness, 'name', None))
    if reader is None or request is None or handoff_at is None:
        return reading.turn
    try:
        from . import handoff_refresh, post
        runtime = seat.ship.runtime
        launched = seat.launched()
        direct, watched = handoff_refresh._request_delivery(seat, launched, post.Store(runtime), request, handoff_at,
                                                            post.Attempts(runtime).all())
        if direct or not watched:
            return reading.turn
        return reader(seat.harness, record, reading, datetime.fromisoformat(launched.at), handoff_at, watched)
    except Exception:
        return reading.turn


def answered(runtime, message):
    """The request MESSAGE answers and MESSAGE's own time, for turn_identity; (None, None) for a post that answers
    none or whose request cannot be read, which then keeps the reading's own turn."""
    if not getattr(message, 're', None):
        return None, None
    from . import post
    try:
        return post.Store(runtime).get(message.re), message.at
    except (OSError, ValueError, TypeError, KeyError, ShipError):
        return None, None


def open_turn(seat, request=None, handoff_at=None) -> dict | None:
    """The seat's joined record and its open recorded turn under its current launch, read once; None when that
    cannot be proved (no launch, no joined record, an unread record, no open turn, or the launch moving meanwhile).
    REQUEST and HANDOFF_AT, for a handoff that answers a request, let turn_identity name the receiving callback."""
    try:
        launched = seat.launched()
        joined = seat.join()
        if launched is None or joined.record is None:
            return None
        reading = seat.harness.compactions(joined.record)
        if (reading.reason or reading.state is None or reading.state.turn_open is not True or not reading.turn
                or seat.launched() != launched):
            return None
        input_at = reading.state.last_input_at
        info = joined.record.stat()
        return json.loads(json.dumps(dict(record=str(joined.record), conversation=reading.conversation,
                                          turn=turn_identity(seat, joined.record, reading, request, handoff_at),
                                          input_at=input_at.isoformat() if input_at else None,
                                          file=[info.st_dev, info.st_ino], start=launched.start)))
    except Exception:
        return None


def posting(ship, message):
    """Snapshot the posting process and its open turn before the drop is written."""
    from . import request_queue
    seat = _seat(ship, message.sender)
    origin = request_queue.launch_binding(seat)
    own = request_queue.own_proof(seat.name, origin)
    turn = open_turn(seat, *answered(ship.runtime, message))
    if turn is None:
        return None
    return dict(version=VERSION, drop=message.id, digest=digest(message), seat=seat.name, request=message.re,
                launch=origin, own=own, turn=turn)


def prove(ship, message) -> Path | None:
    """Bind a handoff or explicit threshold clearance to its posting process and open turn before writing the drop.

    The sidecar binds the post's id and bytes, the seat, its launch and the request it answers. On failure the
    ordinary post still goes through without the proof."""
    from . import compaction
    handoff = message.kind == 'order' and message.sender == message.to and message.re
    if not handoff and compaction.clear_report_handoff(message) is None:
        return None
    target = None
    try:
        data = posting(ship, message)
        if data is None:
            return None
        target = proofs(ship.runtime) / f'{message.id}.json'
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        durable.replace_file(target, json.dumps(data, sort_keys=True) + '\n')
        target.chmod(0o600)
        return target
    except Exception:
        if target is not None:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
        return None


def _consume(runtime, message) -> dict | None:
    """The drop's own proof, taken once under the seat's admission: read, then removed whatever it shows. Every
    post consumes its own sidecar, so none is left behind for a post that does not qualify."""
    target = proofs(runtime) / f'{message.id}.json'
    try:
        return posting_proof(target, message)
    finally:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass


def posting_proof(target, message):
    """Read the exact sidecar. The poster keeps its own copy in memory before the service can consume it."""
    try:
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        return None
    keys = ('drop', 'digest', 'seat', 'request')
    if (not isinstance(data, dict) or data.get('version') != VERSION
            or any(not isinstance(data.get(key), str) for key in keys)
            or any(not isinstance(data.get(key), dict) for key in ('launch', 'own', 'turn'))):
        return None
    if (data['drop'], data['digest'], data['seat'], data['request']) != (
            message.id, digest(message), message.sender, message.re):
        return None
    return data


def proved(runtime, message, proof, *, clearance=False):
    """Recheck the posting launch and join at admission. A handoff also needs its original turn still open."""
    try:
        from . import request_queue
        seat = _seat_at(runtime, message.sender)
        origin = request_queue.launch_binding(seat)
        if origin is None or proof['launch'] != origin:
            return None
        if not request_queue.proved_own(seat.name, dict(caller=seat.name, own=proof['own'], origin=proof['launch']),
                                        origin):
            return None
        if clearance:
            # The report can reach admission after its turn closed. Explicit fresh still checks that turn's end.
            record = seat.record()
            if record is None or str(record) != proof['turn'].get('record'):
                return None
            info = record.stat()
            return seat if proof['turn'].get('file', [info.st_dev, info.st_ino]) == [info.st_dev, info.st_ino] else None
        current = open_turn(seat, *answered(runtime, message))
        filed = proof['turn']
        # A drop written by the previous copy carried only the record, conversation and turn.
        if current is not None and 'input_at' not in filed:
            for name in ('input_at', 'file', 'start'):
                current.pop(name, None)
        return seat if current == filed else None
    except Exception:
        return None


# -- arming ----------------------------------------------------------------------------------------------------------

def qualifying(runtime, store, message):
    """(request, owner) for a seat's handoff answering an open order to it that the compaction journal (its own
    threshold request) or the refresh rule (held_back) owns; else None. The journal's own request is read first: in
    the one form it carries the refresh subject too, and its hold stays the compaction journal's. The ship's
    record-size request arms no hold, as before it was in the one form: its own staged start keeps the handoff."""
    if message.kind != 'order' or message.sender != message.to or not message.re:
        return None
    try:
        request = store.get(message.re)
    except ShipError:
        return None
    if request.kind != 'order' or request.to != message.to:
        return None
    if _compaction_request(runtime, message.to) == request.id:
        return request, 'compaction'
    from . import handoff_refresh
    if handoff_refresh.ship_request(request):
        return None  # the record-size request (the threshold request is the journal's, above)
    if handoff_refresh.held_back(runtime, store, message):
        return request, 'refresh'
    return None


def _compaction_request(runtime, seat) -> str | None:
    from . import compaction
    from .post import Message
    try:
        data = compaction.load(runtime, seat)
        if not data or not data.get('request') or data.get('disabled'):
            return None
        identifier = Message.from_json(data['request']).id
        # A systems request in place of a lapsed reservation is the refresh rule's, never a ship publication.
        return None if identifier == data.get('displaced') else identifier
    except (ShipError, ValueError, TypeError, KeyError):
        return None


def compaction_reply(runtime, message):
    return (message.kind == 'order' and message.sender == message.to and message.re
            and message.re == _compaction_request(runtime, message.to))


def check_filed_handoffs(store, message, copies):
    """Return the relevant filed copy and why it may be replaced, or None for a current publication.

    The sender flock excludes another poster, not admission. The drop scan has already ruled
    out pending copies. Only the one reserved id can be current, regardless of filing order.
    """
    from . import compaction, post
    runtime, name = store.dir.parent.parent, message.sender
    data = compaction.load(runtime, name)
    request = compaction._request(name, data) if data else None
    if (request is None or request.id != message.re or data.get('disabled')
            or post._same_stored(store, request, request.to_json()) != 'same'):
        raise post.HandoffUnchecked('compaction request cannot be verified')
    held = load(runtime, name)
    reserved = next((copy for copy in copies if copy.id == data['reserved']), None)
    if reserved is None:
        earlier = max(copies, key=lambda copy: (copy.at, copy.id))
        reason = 'is no longer reserved'
    else:
        earlier = reserved
        if post._same_stored(store, earlier, earlier.to_json()) != 'same':
            raise post.HandoffUnchecked('filed handoff cannot be verified')
        evidence = publication(held, earlier.id)
        reason = ('has no accepted publication' if evidence is None else
                  _replacement_reason(runtime, data, request, earlier, held, evidence))
    if compaction.load(runtime, name) != data or load(runtime, name) != held:
        raise post.HandoffUnchecked('handoff evidence changed during the check')
    return earlier, reason


def _posting_identity(turn):
    """Compare only identities recorded by open_turn. Never complete an older proof from the live join."""
    from . import post
    file_id = turn.get('file') if isinstance(turn, dict) else None
    fields = ('record', 'conversation', 'turn', 'start', 'input_at')
    if (not isinstance(file_id, list) or len(file_id) < 2
            or any(type(value) is not int or value < 0 for value in file_id[:2])
            or any(not isinstance(turn.get(key), str) or not turn[key] for key in fields)):
        raise post.HandoffUnchecked('posting identity is incomplete')
    return (turn['record'], file_id[:2], turn['conversation'], turn['turn'], turn['start'], _moment(turn['input_at']))


def _replacement_reason(runtime, data, request, message, held, evidence):
    """Check this id's publication against the open posting turn. Never wait for a filed copy."""
    from . import compaction, handoff_refresh, override_stop, post
    name = message.sender
    seat = _seat_at(runtime, name)
    live = seat.launched()
    current_boot = boot()
    if live is None or not current_boot or not held['boot'] or not data['source_launch']:
        raise post.HandoffUnchecked('posting launch cannot be read')
    launch = compaction.key_for(live)
    _typed_launch({key: data['source_launch'][key] for key in compaction.LAUNCH_KEYS})
    _typed_launch(evidence['launch'])
    if (held['boot'] != current_boot or data['source_launch'] != launch
            or evidence['launch'] != {key: launch[key] for key in compaction.LAUNCH_KEYS}):
        return 'belongs to a stale launch'
    if (evidence['owner'] != 'compaction' or evidence['request'] != request.id
            or evidence['digest'] != digest(message) or _moment(evidence['at']) < message.at):
        return 'failed the publication check'
    if not handoff_refresh.threshold_reserves(seat, request, message, data):
        override_stop.load(runtime, name)  # counts also returns False for an unreadable override
        return 'no longer has a valid reservation'
    posted = _posting_identity(evidence.get('turn'))
    current = _posting_identity(open_turn(seat, request, message.at))
    if seat.launched() != live:
        raise post.HandoffUnchecked('open posting turn cannot be verified')
    if posted != current:
        return 'belongs to a stale posting turn'
    attempts = post.Attempts(runtime)
    with post.reading_pass(attempts=attempts, fresh=True):
        if _posted_on_launch(seat, data, request, message, held, evidence):
            return None
        if (request.at >= message.at or _moment(live.at) > message.at
                or 'publication' in held and evidence.get('kind') != RESUME_KIND):
            return 'failed the posting time check'
        # A first publication can have armed a hold before the resume receipt was checked.
        # Only a complete inventory proves absence. Reuse the same attempt reading.
        if (not handoff_refresh.indexed_attempt(runtime, name, live, request, before=message.at, attempts=attempts)
                and attempts.inventory_complete()):
            return 'has no index receipt on this launch'
        raise post.HandoffUnchecked('posting history cannot be verified')


def _posted_on_launch(seat, data, request, message, held, evidence):
    """The request followed the launch, or its indexed same-conversation resume carried it."""
    from . import handoff_refresh
    if request is None:
        return False
    launch = evidence['launch']
    launch_at = _moment(launch['at'])
    if evidence.get('kind') == RESUME_KIND:
        if evidence.get('prior_launch') != held['launch']:
            return False
    elif launch_at <= request.at < message.at:
        return True
    elif evidence.get('kind') is not None or 'publication' in held:
        return False
    live = seat.launched()
    return (request.at < launch_at <= message.at and live is not None
            and handoff_refresh.resume_transition(seat.ship.runtime, seat.name, data, launch, request, message)
            and handoff_refresh.resume_carried(seat, live, request, message))


# Monotonic seconds for this drop's publication and the final proof check, outside post admission.
# The worst measured release upper bound was 30.2s; one further slowest handoff hold, under 10s,
# is the recheck allowance, rounded up. A check that finishes at the deadline is not confirmation.
PUBLICATION_SECONDS = 40


class _FilingPending:
    """The deadline won. Falsy, so no truthy pending value can pass for a successful confirmation."""

    def __bool__(self):
        return False

    def __repr__(self):
        return 'filing-pending'


FILING_PENDING = _FilingPending()  # the wait ended before publication was proved; never a clearance


def confirmed(runtime, message, proof):
    """Wait outside admission. Only the service publishes. A prior reply is never evidence of this drop.

    True only when this drop's publication and every final check finish before the deadline. False when the
    proof is missing, or this drop's own publication is observed and a check refuses while time remains.
    Either refusal ends the wait at once and grants no clearance. FILING_PENDING when this drop's publication
    is not observed before the deadline, and when a check finishes only as the deadline passes: the deadline
    wins over that late failure. Another id, or the drop merely sitting in the store, is not a refusal.

    A first publication on this launch still needs the request at or after the launch. The same proved indexed
    same-conversation renewal may confirm that first publication when the request is earlier. A nested
    publication is that renewal alone. Absence of a hold, a receipt or either check is not confirmation.
    """
    from . import compaction, handoff_refresh, post, request_queue

    # Known before any wait: there is no posting proof to confirm. Not a late check, and not pending.
    if not proof or not proof['turn'].get('input_at') or not proof['turn'].get('start'):
        return False
    name = message.sender
    deadline = monotonic() + PUBLICATION_SECONDS

    def unfinished():
        """A refusal proved while time remains ends the wait. At the deadline the result is pending."""
        return False if monotonic() < deadline else FILING_PENDING

    try:
        while (remaining := deadline - monotonic()) > 0:
            held = load(runtime, name)
            evidence = publication(held, message.id)
            if evidence is not None:
                break
            sleep(min(0.1, remaining))
        else:
            return FILING_PENDING  # this id was never the observed publication; do not guess from another id

        # Publication of this drop is not confirmation. Every final check still has to pass, in time.
        origin = {key: proof['launch'][key] for key in compaction.LAUNCH_KEYS}
        if (not held['boot'] or held['boot'] != boot() or evidence['owner'] != 'compaction'
                or evidence['request'] != message.re or evidence['launch'] != origin
                or evidence['digest'] != proof['digest'] or evidence.get('turn') != proof['turn']
                or _moment(evidence['at']) < message.at):
            return unfinished()
        # Rejoin once, after publication. Check both small journals again after that potentially slow read.
        # The read holds no post admission. The deadline still has to be ahead when the check finishes.
        with post.reading_pass(fresh=True):
            seat = proved(runtime, message, proof)
            if seat is None:
                return unfinished()
            data = compaction.load(runtime, name)
            request = compaction._request(name, data) if data else None
            store = post.Store(runtime)
            # One deadline for every publication of this drop. A nested publication is the proved renewal
            # alone. A first publication on this launch is the ordinary request-after-launch rule, or that
            # same renewal when the request is earlier. A same-launch replacement keeps only the ordinary
            # rule and does not consult the resume checks. A missing hold is not a refusal while filing
            # can still arm one, and absent evidence is not confirmation.
            posted = _posted_on_launch(seat, data, request, message, held, evidence)
            proved_now = (request is not None and request.id == message.re and posted
                          and data['source_launch'] == compaction.launch_key(seat)
                          and post._same_stored(store, request, request.to_json()) == 'same'
                          and post._same_stored(store, message, message.to_json()) == 'same'
                          and request_queue.launch_binding(seat) == proof['launch']
                          and load(runtime, name) == held
                          and handoff_refresh.threshold_reserves(seat, request, message,
                                                                 compaction.load(runtime, name)))
            if not proved_now:
                return unfinished()
            return True if monotonic() < deadline else FILING_PENDING
    except (ShipError, OSError, ValueError, TypeError, KeyError):
        return unfinished()


def arm(runtime, store, message, request, *, owner, operator, now, turn=None) -> dict | None:
    """Under the seat's post admission, once the handoff is published. One hold per request and per handoff, never
    extended: a hold still in force is never replaced, and an unreadable one is never overwritten by a guess."""
    seat = message.to
    try:
        prior = load(runtime, seat)
    except ShipError:
        return None
    used, requests = (list(prior['used']), list(prior['requests'])) if prior else ([], [])
    if message.id in used or request.id in requests:
        return None
    if prior is not None and _in_force(runtime, store, prior, now=now):
        return None
    current_launch = launch(runtime, seat)
    if current_launch is None or not all(current_launch.values()):
        return None
    if prior is not None:
        _expire_locked(runtime, seat, prior, now=now)  # replacement can precede the service's next pass
    data = dict(version=VERSION, seat=seat, request=request.id, owner=owner, operator=operator, handoff=message.id,
                digest=digest(message), launch=current_launch, boot=boot() or '', at=now.isoformat(),
                until=(now + HOLD).isoformat(), state='holding', used=(used + [message.id])[-KEPT:],
                requests=(requests + [request.id])[-KEPT:])
    if turn is not None:
        data['turn'] = turn
    save(runtime, seat, data)
    return data


def publication(data, handoff):
    """Publication evidence for this handoff. A successor proof does not reopen a delivery hold.

    A nested compaction-resume proof is evidence while the hold is holding or expired. It is not evidence once
    the hold is cancelled: a cancel does not authorize a start. A same-launch publication, which has no kind,
    keeps the cancelled behavior it had.
    """
    if data is None or data['state'] in ('taken', 'done', 'failed') or data.get('started'):
        return None
    offered = data.get('publication', data)
    if offered.get('kind') == RESUME_KIND and data['state'] == 'cancelled':
        return None
    if (offered.get('handoff') != handoff or offered is data and data['state'] == 'cancelled'):
        return None
    return offered


def current_resume(data, ending=None):
    """The nested compaction-resume proof when the hold is holding or expired, else None.

    ``ending``, when given, is the launch that proof has to name. Taken, done, failed, started and cancelled
    holds, and a proof that is not the strict form, are None. This does not raise, and it does not revive a
    delivery: the hold's own launch is still the one ordinary delivery reads.
    """
    if not isinstance(data, dict) or data.get('state') not in ('holding', 'expired') or data.get('started'):
        return None
    proof = data.get('publication')
    if not isinstance(proof, dict) or proof.get('kind') != RESUME_KIND:
        return None
    try:
        _resume_form(data, proof)
    except (ValueError, TypeError, KeyError):
        return None
    if ending is not None and proof.get('launch') != ending:
        return None
    return proof


def published_reply(data) -> str | None:
    """The reply a holding delivery currently publishes, or None when the record publishes nothing.

    With no publication key, that is the top-level handoff when ``publication`` accepts it. A nested
    publication publishes that reply, and only that reply: a record that is not a proof does not fall
    back to the older top-level id. A successor proof does not reopen a hold that has left ``holding``."""
    if not isinstance(data, dict) or data.get('state') != 'holding' or data.get('started'):
        return None
    if 'publication' not in data:
        handoff = data.get('handoff')
        if isinstance(handoff, str) and handoff and publication(data, handoff) is not None:
            return handoff
        return None
    proof = data.get('publication')
    if not isinstance(proof, dict):
        return None
    handoff = proof.get('handoff')
    if not isinstance(handoff, str) or not handoff or publication(data, handoff) is None:
        return None
    return handoff


def lapsed_reply(data) -> str | None:
    """The reply an expired hold that no start took last published, when that is an ordinary publication: the
    top-level handoff, or the nested same-launch proof that replaced it. None for any other hold, and for a
    compaction-resume proof, which current_resume reads. This reopens no delivery and extends no window: it names
    only what the stop's own check may still keep (handoff_refresh.still_current)."""
    if not isinstance(data, dict) or data.get('state') != 'expired' or data.get('started'):
        return None
    proof = data.get('publication', data)
    if not isinstance(proof, dict) or proof.get('kind') == RESUME_KIND:
        return None
    handoff = proof.get('handoff')
    if not isinstance(handoff, str) or not handoff or publication(data, handoff) is None:
        return None
    return handoff


def _replace_publication(runtime, store, seat, message, request, owner, turn, *, now):
    """Record a new proof on the still-current request, keeping the first delivery window and its history."""
    from . import compaction, handoff_refresh

    prior = load(runtime, seat.name)
    if (prior is None or prior['state'] in ('taken', 'done', 'failed') or prior.get('started')
            or (prior['request'], prior['owner'], prior['launch']) != (request.id, owner, launch(runtime, seat.name))
            or message.id in prior['used'] or turn.get('input_at') is None):
        return
    if any(use['phase'] == 'unknown' or (use.get('order') == request.id
           and not (use['phase'] == 'refused' and use.get('unspent') is True))
           or use.get('seat') == seat.name and handoff_refresh._open_use(use, seat)
           for use in handoff_refresh.records(runtime)):
        return
    if owner == 'refresh' and (not seat.spec.refresh
                               or handoff_refresh.current_refresh_request(store, seat.name, seat.launched()) != request):
        return
    if owner == 'compaction' and not handoff_refresh.threshold_reserves(
            seat, request, message, compaction.load(runtime, seat.name)):
        return
    old = store.get(prior.get('publication', prior)['handoff'])
    if message.at <= old.at:
        return
    prior['publication'] = dict(handoff=message.id, request=request.id, owner=owner, launch=prior['launch'],
                                digest=digest(message), at=now.isoformat(), turn=turn)
    save(runtime, seat.name, prior)


def _publish_resume(runtime, store, seat, message, request, owner, turn, *, now):
    """Record one renewed compaction publication on a later launch. The hold itself is not rearmed.

    Nothing else of the hold changes: not its launch, deadline, state, history, boot, used list or clearance.
    The write is refused unless every one of these holds: the hold is holding or expired and was never started,
    whether or not its original window has elapsed, it is this compaction request, its boot is nonempty and still this boot,
    the live launch is complete and different, the handoff is newer than the publication already recorded,
    no use of the request is unknown, spent or open, the journal reserves this handoff, and the live launch
    is the joined same-conversation resume whose index receipt carries the request. A second call for the
    same handoff writes nothing. A strictly newer handoff may replace this publication.

    The original window is ten minutes from the first handoff and is not extended. The same nested proof may
    be recorded after that window has elapsed, or once the hold is expired, when the hold never started. The
    write does not change the hold's state, deadline or delivery eligibility, and it does not revive the hold.

    A resume launch receipts the journal's compaction request when the opening's index names that request,
    including a request that is already closed. This still writes nothing unless that receipt is on file. A
    missing receipt does not count, and this does not invent one.
    """
    from . import compaction, handoff_refresh

    if owner != 'compaction':
        return
    prior = load(runtime, seat.name)
    if prior is None:
        return
    current = launch(runtime, seat.name)
    if (current is None or any(current[key] in (None, '') for key in ('pane', 'pid', 'at'))
            or current == prior['launch']):
        return  # the same launch keeps _replace_publication, which has no discriminator
    if (prior['state'] not in ('holding', 'expired') or prior.get('started')
            or prior['owner'] != 'compaction' or prior['request'] != request.id
            or not prior.get('boot') or prior['boot'] != (boot() or '')
            or message.id in prior['used']):
        return
    try:
        if not (_moment(prior['launch']['at']) < _moment(current['at']) <= message.at):
            return
    except (TypeError, ValueError):
        return
    if (not isinstance(prior['launch'].get('pane'), str) or not isinstance(current.get('pane'), str)
            or type(prior['launch'].get('pid')) is not int or type(current.get('pid')) is not int
            or not isinstance(prior['launch'].get('at'), str) or not isinstance(current.get('at'), str)):
        return
    if (not isinstance(turn, dict) or turn.get('input_at') is None
            or not isinstance(turn.get('start'), str) or not turn['start']
            or not isinstance(turn.get('record'), str) or not turn['record']
            or not isinstance(turn.get('conversation'), str) or not turn['conversation']):
        return
    launched = seat.launched()
    if (launched is None or turn['start'] != launched.start
            or (launched.pane, launched.pid, launched.at) != (current['pane'], current['pid'], current['at'])):
        return
    if any(use['phase'] == 'unknown' or (use.get('order') == request.id
           and not (use['phase'] == 'refused' and use.get('unspent') is True))
           or use.get('seat') == seat.name and handoff_refresh._open_use(use, seat)
           for use in handoff_refresh.records(runtime)):
        return
    try:
        old = store.get(prior.get('publication', prior)['handoff'])
    except (OSError, ShipError, TypeError, KeyError):
        return
    if message.at <= old.at:
        return
    journal = compaction.load(runtime, seat.name)
    if not handoff_refresh.threshold_reserves(seat, request, message, journal):
        return
    source = journal.get('source') if isinstance(journal, dict) else None
    conversation = source.get('conversation') if isinstance(source, dict) else None
    if not isinstance(conversation, str) or not conversation or turn.get('conversation') != conversation:
        return
    if (not handoff_refresh.resume_transition(runtime, seat.name, journal, current, request, message)
            or not handoff_refresh.resume_carried(seat, launched, request, message)):
        return
    prior['publication'] = dict(kind=RESUME_KIND, handoff=message.id, request=request.id, owner='compaction',
                                launch=dict(current), prior_launch=dict(prior['launch']), digest=digest(message),
                                at=now.isoformat(), turn=json.loads(json.dumps(turn)))
    save(runtime, seat.name, prior)


def admitting(runtime, store, message) -> None:
    """Consume the post's sidecar under admission after publication.

    A proved handoff arms a hold. A proved threshold clearance records its digest against that handoff."""
    from . import compaction, post
    proof = _consume(runtime, message)
    if proof is None:
        return
    if (reference := compaction.clear_report_handoff(message)) is not None:
        try:
            held = load(runtime, message.sender)
            current = launch(runtime, message.sender)
            if (held is not None and current is not None and held['owner'] == 'compaction'
                    and held['request'] == message.re):
                # The same launch keeps the publication it already has. A renewed proof binds this report to
                # that publication alone, and never copies a clearance the original hold recorded.
                if held['launch'] == current:
                    candidate = held.get('publication', held)['handoff']
                    evidence = publication(held, candidate)
                else:
                    evidence = current_resume(held, current)
                    candidate = evidence['handoff'] if evidence is not None else None
                if (evidence is not None and candidate is not None
                        and reference in (candidate, post.short_of(candidate))
                        and 'clear_report' not in evidence and proved(runtime, message, proof, clearance=True)):
                    evidence['clear_report'] = digest(message)
                    save(runtime, message.sender, held)
        except (OSError, ShipError):
            pass  # the ordinary report is already published; without saved proof it cannot clear an explicit fresh
        return
    if (found := qualifying(runtime, store, message)) is None:
        return
    if (seat := proved(runtime, message, proof)) is not None:
        request, owner = found
        now = post.now()
        if not store.is_open(request) or arm(runtime, store, message, request, owner=owner,
                                             operator=str(seat.ship.operator).lower(), now=now,
                                             turn=proof['turn']) is None:
            try:
                _replace_publication(runtime, store, seat, message, request, owner, proof['turn'], now=now)
                if owner == 'compaction':
                    _publish_resume(runtime, store, seat, message, request, owner, proof['turn'], now=now)
            except (OSError, ShipError):
                pass  # publication is durable. Without this additional proof the newer handoff will not count.


# -- reading ---------------------------------------------------------------------------------------------------------

def _deadline(data):
    return _moment(data['until']) + (HOLD if data['state'] == 'taken' else timedelta(0))


def _current(runtime, data, *, now) -> bool:
    """The hold's own conditions: its boot and the seat's launch unchanged and its deadline not passed. A start that
    took it over keeps it past the deadline, but never more than one more HOLD: a start lost on the way holds no
    seat for good, and a stale takeover counts as ended."""
    return (data['boot'] != '' and data['boot'] == (boot() or '') and data['launch'] == launch(runtime, data['seat'])
            and now < _deadline(data))


def _usable(runtime, data) -> bool:
    """Whether the request the hold serves can still be used: a refresh request its rule has not refused or failed,
    or the compaction journal's own request still. An unreadable refresh use counts as unusable."""
    if data['owner'] == 'compaction':
        return _compaction_request(runtime, data['seat']) == data['request']
    from . import handoff_refresh
    try:
        use = json.loads((handoff_refresh.folder(runtime) / f"{data['request']}.json").read_text())
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return (isinstance(use, dict) and
            (use.get('phase') not in ('refused', 'failed') or
             use.get('phase') == 'refused' and use.get('unspent') is True))


def _in_force(runtime, store, data, *, now) -> bool:
    if data['state'] not in ('holding', 'taken') or not _current(runtime, data, now=now):
        return False
    if data['state'] == 'holding' and not _usable(runtime, data):
        return False
    try:
        published = store.get(data['handoff'])
    except ShipError:
        return False
    return digest(published) == data['digest']


def active(runtime, store, seat, *, now) -> dict | None:
    """The hold in force for this seat, or None: holding or taken over, current, its request usable and its exact
    handoff published. Unreadable raises ShipError, and nothing else."""
    data = load(runtime, seat)
    if data is None:
        return None
    try:
        return data if _in_force(runtime, store, data, now=now) else None
    except (ValueError, TypeError, KeyError, OSError) as error:
        raise ShipError('delivery hold unreadable') from error


ROUTINE = 'routine_held'  # only on the reading, never saved. Routine notices and timer orders share this bound.
DEADLINE = 'held_until'  # on the same reading: the moment this hold stops holding the seat's other posts


def _refused(runtime, data) -> bool:
    """A refusal of this hold's request on record: its refresh use reads refused, spent or not (an explicit retry
    that still owns its handoff included), whichever owner armed the hold."""
    from . import handoff_refresh
    try:
        use = json.loads((handoff_refresh.folder(runtime) / f"{data['request']}.json").read_text())
    except (OSError, ValueError):
        return False  # none on record, or unreadable: _usable decides the hold itself
    return isinstance(use, dict) and use.get('phase') == 'refused'


def _routine_held(runtime, data, *, now) -> bool:
    """Whether routine notices and timer orders wait under this hold, only before its own deadline, ten minutes from the
    handoff's publication as the hold file has it (so a restart reads the same one, and a takeover or a later
    publication never extends it), and only while no refusal of its request is on record."""
    return now < _moment(data['until']) and not _refused(runtime, data)


def _reading(runtime, data, *, now) -> dict:
    return {**data, ROUTINE: _routine_held(runtime, data, now=now), DEADLINE: _deadline(data).isoformat()}


def _due_by(message, deadline, *, unknown_passes) -> bool:
    """Whether MESSAGE is due at or before DEADLINE, overdue included, and so passes the hold. qd post stores --due
    as the string it was given, so a due time that is not one timezone-aware instant (a date alone, a time with no
    zone, any other words) is unknown and never guessed at: a crew post keeps its hold (``unknown_passes`` False),
    and a routine notice or timer order passes on it (True). A later due time alone exempts nothing. An empty
    due is no due time, as a post's own line reads it."""
    if not message.due:
        return False
    try:
        due = datetime.fromisoformat(message.due)
    except (TypeError, ValueError):
        return unknown_passes
    if due.utcoffset() is None:
        return unknown_passes
    return due <= deadline


def ordinary(message, data=None) -> bool:
    """A post a hold holds: anything but an ack, the operator's own posts, which are his word as his typing is, the
    ship's own messages, of which only routine notices and marked timer orders wait, and those only where the
    hold's reading says they still wait (ROUTINE), and a post due by the moment the hold would release it (_due_by,
    against the original deadline for ship posts, DEADLINE for the rest). Without a
    hold (DATA None) the classes alone decide, so that the hold is read where any post may be held."""
    from . import post, post_notices
    if message.kind == 'ack':
        return False
    if message.sender == post.SHIP:
        timer = message.kind == 'order' and message.timer is not None and message.speed is None
        if not timer and post_notices.routine(message) is None:
            return False
        if data is None:
            return True
        return data.get(ROUTINE) is True and not _due_by(message, _moment(data['until']), unknown_passes=True)
    if data is None:
        return True
    if message.sender == data.get('operator'):
        return False
    return DEADLINE in data and not _due_by(message, _moment(data[DEADLINE]), unknown_passes=False)


def holds(runtime, store, seat, message, *, now) -> bool:
    """Whether an ordinary delivery of MESSAGE to SEAT must wait for the fresh start. Unreadable holds nothing."""
    try:
        data = active(runtime, store, seat, now=now)
    except ShipError:
        return False
    return (data is not None and ordinary(message, _reading(runtime, data, now=now))
            and message.id != data['handoff'])


def in_force(runtime, store, seat) -> dict | None:
    """The hold in force for this seat now, as a reading that says whether ship posts still wait (ROUTINE), or
    None; an unreadable hold holds nothing. The reading is never saved."""
    from . import post
    now = post.now()
    try:
        data = active(runtime, store, seat, now=now)
    except ShipError:
        return None
    return None if data is None else _reading(runtime, data, now=now)


def held(runtime, store, seat) -> bool:
    return in_force(runtime, store, seat) is not None


def for_successor(runtime, store, seat) -> set[str]:
    """The ordinary posts this seat's running hold keeps for its successor: never attempted, so they neither reached
    nor can reach the current launch. Empty without a hold in force."""
    data = in_force(runtime, store, seat)
    if data is None:
        return set()
    from . import post
    attempted = post.Attempts(runtime).latest()
    return {message.id for message in store.for_seat(seat)
            if ordinary(message, data) and message.id != data['handoff'] and message.id not in attempted}


def unreached(runtime, store, seat) -> set[str]:
    """The ordinary posts this seat's hold of its current launch keeps, or kept, from that launch: never attempted, so
    none of them has reached it. compaction.incoming leaves them out of a readiness binding (for_successor says what
    a running hold still keeps for the successor; this set is the binding's alone).

    It is read against the hold's own fixed bounds: its original deadline, and the ship's routine notices counted as
    held, as they are while it holds. So it changes only when a post is attempted or a new post arrives, never by the
    hold's own expiry or a refusal of its request: a binding made while the hold held stays valid across that expiry,
    and a post delivered afterwards, a routine notice released at the deadline included, still makes it stale. A hold
    that is holding, taken over, or expired with no start taking it counts, on the boot and the launch it names. Any
    other hold (cancelled, done, failed, one a start took, another launch's or boot's) and an unreadable one keep
    nothing. Delivery never reads this set: holds() and in_force() alone decide what waits."""
    try:
        data = load(runtime, seat)
    except ShipError:
        return set()
    if (data is None or data.get('started') or data['state'] not in ('holding', 'taken', 'expired')
            or data['boot'] == '' or data['boot'] != (boot() or '') or data['launch'] != launch(runtime, seat)):
        return set()
    reading = {**data, ROUTINE: True, DEADLINE: _moment(data['until']).isoformat()}
    from . import post
    attempted = post.Attempts(runtime).latest()
    return {message.id for message in store.for_seat(seat)
            if ordinary(message, reading) and message.id != data['handoff'] and message.id not in attempted}


def handoffs(runtime, seat) -> set[str]:
    """Every handoff that armed a hold for this seat: none is ever typed or printed to it, after expiry too."""
    try:
        data = load(runtime, seat)
    except ShipError:
        return set()
    return set(data['used']) if data else set()


# -- ending ----------------------------------------------------------------------------------------------------------

def end(runtime, seat, state, *, handoff=None) -> dict | None:
    """Close a running hold (expired, cancelled, failed or done); a named handoff ends only its own hold."""
    if state not in ENDED:
        raise ValueError(state)
    try:
        data = load(runtime, seat)
    except ShipError:
        return None
    if data is None or data['state'] not in ('holding', 'taken') or handoff not in (None, data['handoff']):
        return None
    if data['state'] == 'taken':
        data['started'] = True  # ending delivery preserves the witness that a start took this request
    data['state'] = state
    save(runtime, seat, data)
    return data


def _identity(value):
    """A launch's identity, (pane, pid, at), or None where any part is missing or out of form, its time read as
    seat.parse_launch reads it (datetime.fromisoformat): a launch that cannot be named establishes nothing."""
    if not isinstance(value, dict):
        return None
    pane, pid, at = value.get('pane'), value.get('pid'), value.get('at')
    if not isinstance(pane, str) or not pane or type(pid) is not int or pid <= 0 or not isinstance(at, str) or not at:
        return None
    try:
        datetime.fromisoformat(at)
    except ValueError:
        return None
    return pane, pid, at


def succeeded(runtime, seat, data, *, request, handoff, old_launch, use_done) -> bool:
    """Whether DATA is the hold of a fresh start that has succeeded, read from the same facts every route has: the
    hold's own request and handoff (its first or its current publication) are those the caller names, its launch is
    the old launch the start ended, the seat's launch now on file is complete and another, the boot is the hold's own,
    and USE_DONE (this start's own use, where its route creates one). An uncounted start names the hold it took on
    entry (taken_into passes that hold's own request, handoff and launch), so this identifies that hold and nothing
    more; a counted start, the counted act or compaction's own start, names the handoff it was bound to and its own
    use. A done state, and the delivery-hold log line that records it, establish no choice of the successor's opening,
    which is the carriage's own. Anything else, or anything unreadable, is not proved."""
    if not isinstance(data, dict) or data.get('state') not in ('holding', 'taken'):
        return False
    published = data.get('publication') if isinstance(data.get('publication'), dict) else {}
    if data.get('request') != request or handoff not in (data.get('handoff'), published.get('handoff')):
        return False
    old, current = _identity(old_launch), _identity(launch(runtime, seat))
    return (use_done is True and old is not None and _identity(data.get('launch')) == old
            and current is not None and current != old
            and bool(data.get('boot')) and data.get('boot') == (boot() or ''))


def _use_record(runtime, request):
    """The use record of REQUEST as its own file reads now: a dict, None when there is none, or False unreadable."""
    from . import handoff_refresh
    try:
        use = json.loads((handoff_refresh.folder(runtime) / f'{request}.json').read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return False
    return use if isinstance(use, dict) else False


def this_use(runtime, *, seat, request, handoff, old_launch) -> str:
    """The use record of REQUEST, read once from its own file: 'done' when it is this start's own use, saved done (its
    seat, its exact request, its actual handoff and the old launch it ended, by identity); 'none' when there is no
    record; otherwise 'other' (not done, another seat's, handoff's or launch's, unreadable or malformed)."""
    use = _use_record(runtime, request)
    if use is None:
        return 'none'
    old = _identity(old_launch)
    if (not isinstance(use, dict) or old is None or use.get('seat') != seat or use.get('order') != request
            or use.get('handoff') != handoff or _identity(use.get('launch')) != old):
        return 'other'
    return 'done' if use.get('phase') == 'done' else 'other'


def settle_success(runtime, seat, *, request, handoff, old_launch, counted, wait=None) -> dict | None:
    """End a succeeded fresh start's own hold 'done' at once, under the seat's post admission (taken here: a start's
    transition has released it once the new launch was recorded), so that the successor's deliveries go on, and log
    it. Only on the proof of succeeded(). COUNTED says the start's route creates a use of the request (the counted act,
    compaction's own start): this start's own use must then be saved done (this_use, read once under the admission).
    A route that creates none says so itself (COUNTED False); a missing record never makes a start uncounted, and a
    use of the request on record that is not this start's own, saved done, proves nothing. A hold of another launch,
    request or handoff, or one that cannot be read, is left exactly as it is; a failed start never calls this. Best
    effort throughout: nothing here raises into the start, a post that stays busy for the whole wait leaves the hold to
    its own expiry, and a log that cannot be written changes nothing of a settled hold."""
    from . import post
    try:
        with post.admission(runtime, seat, wait=wait):
            data = load(runtime, seat)
            reading = this_use(runtime, seat=seat, request=request, handoff=handoff, old_launch=old_launch)
            if not succeeded(runtime, seat, data, request=request, handoff=handoff, old_launch=old_launch,
                             use_done=(reading == 'done') if counted else (reading in ('none', 'done'))):
                return None
            ended = end(runtime, seat, 'done', handoff=data['handoff'])
    except Exception:
        return None  # busy, unreadable or unsaved: the hold is as it was, or ended, and the start is unchanged
    if ended is not None:
        try:
            from .servicectl import append_log
            append_log(runtime, 'delivery-hold', seat=seat, state=ended['state'], request=ended['request'],
                       handoff=ended['handoff'], until=data['until'], taken=data['state'] == 'taken')
        except Exception:
            pass  # the log is best effort: the hold is ended either way
    return ended


def _expire_locked(runtime, seat, data, *, now):
    """End and record only the elapsed window under recipient admission, before it can be replaced."""
    from .servicectl import append_log
    if data and data['state'] in ('holding', 'taken') and now >= _deadline(data):
        if ended := end(runtime, seat, 'expired', handoff=data['handoff']):
            append_log(runtime, 'delivery-hold', seat=seat, state=ended['state'], request=ended['request'],
                       handoff=ended['handoff'], until=data['until'], taken=data['state'] == 'taken')


def settle_expiry(service, seat):
    """Schedule the end even without mail. Only a due window needs admission and a fresh read."""
    from . import post, service_wait
    runtime = service.runtime
    try:
        data = load(runtime, seat)
    except ShipError:
        return  # status reports an unreadable hold, leave it intact
    if not data or data['state'] not in ('holding', 'taken'):
        return
    remaining = (_deadline(data) - post.now()).total_seconds()
    if remaining > 0:
        service_wait.defer(service, at=monotonic() + remaining)
        return
    with post.admission(runtime, seat):
        # A takeover or replacement can have changed the deadline since the first read.
        _expire_locked(runtime, seat, load(runtime, seat), now=post.now())


def cancel(runtime, seat) -> dict | None:
    """Abandon the seat's hold under its admission: ordinary delivery resumes by its own paths. An unreadable hold is
    ended too: it is set aside, unchanged, beside its place, so that nothing of it is lost and nothing holds."""
    from . import post
    with post.admission(runtime, seat):
        if (ended := end(runtime, seat, 'cancelled')) is not None:
            return ended
        try:
            load(runtime, seat)
        except ShipError:
            target = path(runtime, seat)
            aside = target.with_name(f'{seat}.unreadable-{post.now().strftime("%Y%m%dT%H%M%S%f")}.json')
            target.replace(aside)
            return dict(seat=seat, state='cancelled', unreadable=str(aside))
        return None


def release_refused_refresh(runtime, seat, order, *, now, filed=None) -> None:
    """End only this unclaimed hold, under the refused refresh's lifecycle claim and recipient admission."""
    from . import handoff_refresh, post

    data = load(runtime, seat)
    if data is None or data['owner'] != 'refresh' or data['state'] != 'holding' or not _current(runtime, data, now=now):
        return
    identity = post.Store(runtime).get(order).id
    if identity != data['request']:
        return
    if any(use.get('order') in (order, identity) and use['phase'] != 'refused'
           for use in handoff_refresh.records(runtime)):
        return  # an earlier use is in flight, failed or indeterminate
    # An unused filed reply can outlive its mail window. Never reopen a
    # cancelled window or release a newer publication on the same request.
    if filed is not None:
        if publication(data, filed) is not None:
            end(runtime, seat, 'expired', handoff=data['handoff'])
        return
    end(runtime, seat, 'cancelled', handoff=data['handoff'])


def take_over(runtime, store, seat, *, now) -> dict | None:
    """A fresh start, under the seat's admission, takes a running hold into its launch: it holds until that start
    records its successor (done) or fails (failed), past the deadline, so that no gap opens between the two."""
    try:
        data = active(runtime, store, seat, now=now)
    except ShipError:
        return None
    if data is None or data['state'] != 'holding':
        return None
    data['state'] = 'taken'
    save(runtime, seat, data)
    return data


@contextmanager
def taken_into(runtime, seat, *, counted=False):
    """A fresh start's launch, under the seat's admission that it already owns: a running hold is taken over on
    entry, and ends failed when the start raises, as ever. When the start returns, an uncounted start's hold ends
    done only on the proof of its success (settle_success); a COUNTED start's hold is left taken, for its counted act
    to end once its use is saved done, at the act's own boundary."""
    from . import post
    data = take_over(runtime, post.Store(runtime), seat, now=post.now())
    try:
        yield data
    except BaseException:
        if data is not None:
            end(runtime, seat, 'failed', handoff=data['handoff'])
        raise
    if data is not None and not counted:
        settle_success(runtime, seat, request=data['request'], handoff=data['handoff'], old_launch=data['launch'],
                       counted=False)


def line(runtime, store, seat, *, now) -> str | None:
    """The seat's status line for its hold: asked, deliveries held; unreadable; or nothing. Never an error past the
    status step."""
    try:
        return LINE.format(seat=seat) if active(runtime, store, seat, now=now) is not None else None
    except ShipError:
        return UNREADABLE.format(seat=seat)
    except Exception:
        return None  # a reading that is not a ship's (a stand-in store) has no hold to name


def status(runtime, seats, *, now) -> list[str]:
    from . import post
    store = post.Store(runtime)
    return [found for seat in seats if (found := line(runtime, store, seat, now=now)) is not None]
