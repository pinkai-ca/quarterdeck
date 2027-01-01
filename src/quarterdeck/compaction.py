"""Explicit compaction handoffs. Optional runtime intent; immutable posts stay authoritative.

Lock order is lifecycle, rollout, the seat's own admission, attempts. Admission never spans native startup. The desk's
admission for an automatic start's before notice is only ever tried, never waited for, and only around that notice.
Only a recorded, unchanged turn plus the seat's own attestation may claim an automatic fresh. The attestation
binds the turn and the seat; neither it nor arming asks anything of the tool state. That is read once, at the gate
before the automatic fresh start, from the one shared idle proof (idle.reading) that relaunch, failover and select
use, with its second witness. What that proof cannot settle stays ready for manual fresh.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import replace
import hashlib
import json
import re
from pathlib import Path
import secrets

from . import trusted_files
from . import durable, post, record_owner, resting_failover
from .ship import ShipError

VERSION = 1
MANUAL = 'ready for manual fresh: '
GATE_UNKNOWN = MANUAL + 'execution unknown'
NOT_ATTESTED = MANUAL + 'not attested; choose an idle break'


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def path(runtime, name):
    if Path(name).name != name or name in ('.', '..'):
        raise ShipError('invalid compaction seat identity')
    return trusted_files.path(runtime, name, trusted_files.COMPACTION)


def load(runtime, name):
    try:
        data = json.loads(path(runtime, name).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ShipError('compaction journal unreadable; automatic fresh held') from error
    if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != VERSION or not isinstance(data.get('generation'), str):
        raise ShipError('compaction journal unsupported; automatic fresh held')
    required = {'count', 'source', 'source_launch', 'request', 'protocol_requests', 'reserved', 'handoff_digest', 'used', 'ready', 'attestation', 'transition', 'error', 'intents', 'reason'}
    if (not required <= data.keys() or data['count'] is not None and (type(data['count']) is not int or data['count'] < 0)
            or any(data[key] is not None and not isinstance(data[key], dict)
                   for key in ('source', 'source_launch', 'ready', 'attestation', 'transition'))
            or any(data[key] is not None and not isinstance(data[key], str) for key in ('request', 'reserved', 'handoff_digest', 'error'))
            or any(not isinstance(data[key], list) for key in ('used', 'intents', 'protocol_requests'))
            or any(not isinstance(item, str) for key in ('used', 'intents', 'protocol_requests') for item in data[key])
            or not isinstance(data['reason'], str)):
        raise ShipError('compaction journal invalid; automatic fresh held')
    if (data['source'] is not None and any(not isinstance(data['source'].get(key), str) for key in ('record', 'harness', 'conversation'))
            or data['attestation'] is not None and (not isinstance(data['attestation'].get('revision'), str)
                or not isinstance(data['attestation'].get('report'), str) or not isinstance(data['attestation'].get('binding'), dict))):
        raise ShipError('compaction journal identity invalid; automatic fresh held')
    manual = data.get('manual_attestation')
    if manual is not None and (not isinstance(manual, dict) or not isinstance(manual.get('launch'), dict)
                               or any(not isinstance(manual.get(key), str) for key in ('handoff', 'digest', 'at'))):
        raise ShipError('manual fresh attestation invalid')
    for intent in [*data['intents'], data['request'], (data['attestation'] or {}).get('report')]:
        if intent is not None:
            decode(intent)
    return data


def save(runtime, name, data):
    target = path(runtime, name)
    text = json.dumps(data, sort_keys=True) + '\n'
    try:
        if target.read_text() == text:
            return
    except FileNotFoundError:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    # law: context-is-cache -- retain the quarantine/claim so refused text is not typed again.
    durable._replace_law_record(target, text)


def new():
    return dict(version=VERSION, generation=secrets.token_hex(16), count=None, source=None, source_launch=None,
                request=None, protocol_requests=[], reserved=None, handoff_digest=None, used=[], ready=None,
                attestation=None, transition=None, error=None, intents=[], reason='count unknown')


def launch_key(seat):
    return key_for(seat.launched())


def key_for(launched):
    return dict(pane=launched.pane, pid=launched.pid, at=launched.at,
                harness=record_owner.launch_reader(launched)) if launched else None


def live_identity(seat, launch=None):
    launch = launch_key(seat) if launch is None else launch
    pane = seat.pane()
    return bool(launch and pane and not pane.dead and (pane.id, pane.pid) == (launch['pane'], launch['pid']))


def config_key(seat):
    # Configuration identity, never work-content inspection.
    declaration = seat.ship.folder / 'ship.toml'
    try:
        raw = declaration.read_bytes()
    except OSError:
        raw = b'declaration unavailable'
    return hashlib.sha256(repr((seat.spec, seat.session)).encode() + raw).hexdigest()


def release(data, reason):
    if data.get('reserved') and data['reserved'] not in data['used']:
        data['used'].append(data['reserved'])
    data.update(reserved=None, handoff_digest=None, ready=None, attestation=None, reason=reason)
    data.pop('witness', None)
    data.pop('census', None)
    data.pop('manual_revision', None)  # the notification itself can outlive the arm


def disarm(seat, reason='ordinary lifecycle action; prepare a current handoff', *, adopt_successor=False):
    """Called inside the ordinary lifecycle claim, or by explicit cancellation/disable."""
    if not path(seat.ship.runtime, seat.name).exists():
        return 'no prepared compaction readiness'
    with post.admission(seat.ship.runtime, seat.name):
        return disarm_locked(seat, reason, adopt_successor=adopt_successor)


def disarm_locked(seat, reason, *, disabled=None, clear_transition=True, adopt_successor=False, keep_manual=False):
    """The caller owns recipient admission (including a declaration edit)."""
    try:
        data = load(seat.ship.runtime, seat.name)
    except ShipError:
        # An unreadable journal cannot arm; never make it a veto on lawful recovery.
        return 'compaction journal unknown and retained; automatic fresh held'
    if data is None:
        return 'no prepared compaction readiness'
    if adopt_successor and data.get('transition'):
        # Ordinary lifecycle may run before the next observation tick. Adopt while
        # the fresh launch and its owned record still prove the successor's origin;
        # resume will replace that launch evidence. This never authorizes startup.
        try:
            record, reading, launched = current(seat)
            observe(seat, data, record, reading, launched)
        except (OSError, ShipError) as error:
            # Ambiguity holds automation, not the caller's explicit recovery.
            data['reading_unknown'] = True
            reason = f'{reason}; {error}'
    try:
        recover(seat.ship.runtime, data, seat.name)
    except (OSError, ShipError):
        data['error'] = 'immutable intent publication unresolved; automatic fresh held'
    release(data, reason)
    if not keep_manual:
        data.pop('manual', None)
        data.pop('manual_attestation', None)
    if clear_transition:
        data['transition'] = None
    if disabled is not None:
        data['disabled'] = disabled
    save(seat.ship.runtime, seat.name, data)
    return reason


def admitting(runtime, message):
    """Before publication, under recipient admission: reserve handoffs, invalidate later work."""
    try:
        data = load(runtime, message.to)
    except ShipError:
        return  # unknown holds automation, never guesses a reservation or vetoes ordinary posts
    if data is None:
        return
    if data.get('transition'):
        return
    asked = data.get('request')
    try:
        recover(runtime, data, message.to, incoming=message)
    except (OSError, ShipError):
        data['error'] = 'immutable intent publication unresolved; automatic fresh held'
        release(data, data['error'])
        save(runtime, message.to, data)
        return
    manual = data.pop('manual_attestation', None) if message.kind != 'ack' else None
    request = post.Message.from_json(data['request']) if data.get('request') else None
    if (lapse := _lapse_candidate(runtime, data, message)) is not None:
        data['lapse'] = lapse  # a candidate only: nothing is released for it until its one clean answer (lapse_commit)
    if (request and message.kind == 'order' and message.sender == message.to
            and message.re == request.id and not data.get('disabled')):
        release(data, 'handoff published; waiting for explicit readiness')
        data.update(reserved=message.id, handoff_digest=digest(message.to_json()))
        data['intents'].append(message.to_json())
        save(runtime, message.to, data)  # before its immutable name is reader-visible
    elif (message.kind != 'ack' and (data.get('ready') or data.get('attestation'))
          and not _for_successor(runtime, message)):
        clearance = (data.get('attestation') or {}).get('form') == 'clearance'
        release(data, 'new incoming work; prepare a new handoff and renew readiness')
        if clearance:
            data['reask'] = True  # the tick retires its request, and the ship asks for a new handoff
        save(runtime, message.to, data)
    elif manual is not None or lapse is not None or (asked and data.get('request') is None):
        save(runtime, message.to, data)  # a threshold request withheld unposted (recover) is retired durably


def _for_successor(runtime, message):
    from . import delivery_hold
    return delivery_hold.holds(runtime, post.Store(runtime), message.to, message, now=post.now())


# A reservation that lapsed: its delivery hold expired with no start taking it, and a newer handoff supersedes it.
LAPSE_UNREADABLE = "its earlier reservation's delivery hold cannot be read, so its lapse cannot be proved"
LAPSE_UNPROVED = ("its earlier reservation's delivery hold is not on record as that reservation's own, so its expiry "
                  "with no start taking it cannot be proved")
LAPSE_LIVE = 'its earlier reservation is still live, so it is not displaced'
LAPSE_TAKEN = 'its earlier reservation was taken by a start, so it did not lapse'
LAPSED = 'its reservation lapsed; a newer request from its systems seat took its place'


def _lapse_candidate(runtime, data, message) -> dict | None:
    """The lapse candidate a seat's newer handoff binds, or None; never raises, so no post is refused for it.

    Under the seat's post, before the handoff is published and before its hold is armed, which would replace the older
    hold and its proof (delivery_hold.arm): the handoff is the seat's order to itself replying to its systems seat's
    request, in the ship's one form (requested_start.request: Systems' newest to this launch, after its last fresh start,
    from the seat the ship file names systems), for a crew seat set for refresh, while this journal reserves an older
    handoff, unused, on its own older request, with nothing armed, attested or claimed. The older hold is read as it
    stands: one still holding past its own deadline is first ended by its own rule (_expire_locked), as arm would end
    it. Only that reservation's own hold, ended expired with no start taking it, is the proof, kept whole with the
    reservation it ends. A hold still running, taken by a start or ended otherwise proves the reservation is not lapsed:
    nothing is kept or said. A hold that cannot be read, or that is not that reservation's own (replaced before this
    change kept its proof), keeps the candidate with its specific word and no proof: it never commits, and its systems
    seat is told the word once (requested_start). Nothing is released here."""
    try:
        return _lapse_reading(runtime, data, message)
    except Exception:
        return None


def _lapse_reading(runtime, data, message):
    from . import delivery_hold, requested_start
    if message.kind != 'order' or message.sender != message.to or not message.re:
        return None
    if data.get('disabled') or data.get('transition'):
        return None
    old = _request(message.to, data)
    if old is None or message.re == old.id or not data.get('reserved') or data['reserved'] in data['used']:
        return None
    store = post.Store(runtime)
    request = store.get(message.re)
    seat = delivery_hold._seat_at(runtime, message.to)
    if not requested_start.eligible(seat) or not seat.spec.fresh_after_compactions:
        return None
    if requested_start.request(seat, store) != request or old.at >= request.at:
        return None
    prior = store.get(data['reserved'])
    if digest(prior.to_json()) != data.get('handoff_digest') or prior.at >= message.at:
        return None
    candidate = dict(request=request.id, handoff=message.id, digest=digest(message.to_json()), hold=None, word=None,
                     prior=dict(request=data['request'], reserved=data['reserved'],
                                handoff_digest=data['handoff_digest']))
    if data.get('ready') or data.get('attestation'):
        return dict(candidate, word=LAPSE_LIVE)  # an armed or attested reservation is live
    try:
        held = delivery_hold.load(runtime, message.to)
    except ShipError:
        return dict(candidate, word=LAPSE_UNREADABLE)
    owner = 'compaction' if old.sender == post.SHIP else 'refresh'  # a displacing request's hold is the refresh rule's
    if (held is None or held['owner'] != owner or held['request'] != old.id or held['handoff'] != prior.id
            or held['digest'] != delivery_hold.digest(prior)):
        return dict(candidate, word=LAPSE_UNPROVED)  # not that reservation's own: its proof was not kept
    if held['state'] in ('holding', 'taken') and post.now() >= delivery_hold._deadline(held):
        delivery_hold._expire_locked(runtime, message.to, held, now=post.now())
        held = delivery_hold.load(runtime, message.to)
    if held is None:
        return dict(candidate, word=LAPSE_UNPROVED)
    if held['state'] == 'holding':
        return dict(candidate, word=LAPSE_LIVE)  # still running: the older reservation stands, never displaced
    if held['state'] == 'taken' or held.get('started'):
        return dict(candidate, word=LAPSE_TAKEN)  # a start took it: not lapsed
    if held['state'] != 'expired':
        return dict(candidate, word=LAPSE_UNPROVED)  # ended otherwise than by its own expiry: not proved lapsed
    proof = {key: held[key] for key in ('request', 'handoff', 'digest', 'launch', 'at', 'until', 'state')}
    return dict(candidate, hold=dict(proof, started=False))


LAPSE_NOT_CREW = 'its seat is not a crew seat set for refresh and for its compaction threshold'
LAPSE_LAUNCH = 'its current launch identity is not proved'
LAPSE_CHANGED = 'its compaction record changed after its newer handoff was posted'
LAPSE_NOT_NEWEST = "its request is no longer its systems seat's newest"
LAPSE_DECIDED = 'its request was already decided by the ship'
LAPSE_CLOSED = 'its handoff is no longer open'
LAPSE_UNSAVED = 'its lapse could not be saved'
LAPSE_SAVE_UNCERTAIN = 'its lapse may have been saved before its save failed; its record must be checked'
LAPSE_NOT_COMMITTED = 'its lapse is not committed'
LAPSE_OPEN_ACT = "the ship's own start of an earlier request of it is still open"
LAPSE_WORDS = frozenset({LAPSE_UNREADABLE, LAPSE_UNPROVED, LAPSE_LIVE, LAPSE_TAKEN, LAPSE_NOT_CREW, LAPSE_LAUNCH,
                         LAPSE_CHANGED, LAPSE_NOT_NEWEST, LAPSE_DECIDED, LAPSE_CLOSED, LAPSE_UNSAVED,
                         LAPSE_SAVE_UNCERTAIN, LAPSE_NOT_COMMITTED, LAPSE_OPEN_ACT})
PROOF_KEYS = frozenset({'request', 'handoff', 'digest', 'launch', 'at', 'until', 'state', 'started'})


def _proof_whole(store, lapse) -> bool:
    """Whether a lapse candidate's saved proof is whole and its own: the prior reservation's handoff on file with the
    digest the journal bound, and the older hold's proof with exactly its fields, typed, that handoff's own digest, its
    launch whole, its window in order, ended expired with no start taking it."""
    from datetime import datetime
    from . import delivery_hold
    prior, held = lapse.get('prior'), lapse.get('hold')
    if not isinstance(prior, dict) or not isinstance(held, dict) or set(held) != PROOF_KEYS:
        return False
    def moment(text):
        value = datetime.fromisoformat(text) if isinstance(text, str) else None
        if value is None or value.utcoffset() is None:
            raise ValueError('not an aware moment')
        return value

    try:
        old = decode(prior['request'])
        handoff = store.get(prior['reserved'])
        launch = held['launch']
        if (digest(handoff.to_json()) != prior.get('handoff_digest') or held['request'] != old.id
                or (handoff.kind, handoff.sender, handoff.to, handoff.re) != ('order', old.to, old.to, old.id)
                or held['handoff'] != handoff.id or not isinstance(held['digest'], str)
                or held['digest'] != delivery_hold.digest(handoff)
                or not isinstance(launch, dict) or set(launch) != {'pane', 'pid', 'at'}
                or not isinstance(launch['pane'], str) or not launch['pane']
                or type(launch['pid']) is not int or launch['pid'] <= 0
                or held['state'] != 'expired' or held['started'] is not False):
            return False
        moment(launch['at'])
        return moment(held['at']) < moment(held['until'])
    except (ShipError, KeyError, TypeError, ValueError, AttributeError):
        return False


def _competing(name, data, order_id) -> bool:
    """Whether another reservation stands in this journal against ORDER_ID: its own request, not that one and not its
    committed displacement, with a reserved handoff not yet spent. The journal is this conversation's own."""
    if not data or data.get('disabled') or data.get('displaced') == order_id:
        return False
    old = _request(name, data)
    return old is not None and old.id != order_id and bool(data.get('reserved')) and data['reserved'] not in data['used']


def _lapse_block(name, data, order_id, handoff_id) -> str | None:
    """Against a competing reservation (_competing): the fixed word that refuses ORDER_ID's answer HANDOFF_ID, or None
    only for a candidate bound to exactly that answer with its older hold's proof kept, which lapse_state decides. No
    candidate at all is the older reservation's proof lost before it could be bound (a hold replaced before this rule
    kept it): unproved, never inferred from absence or time."""
    if data.get('ready') or data.get('attestation'):
        return LAPSE_LIVE
    lapse = data.get('lapse')
    if not isinstance(lapse, dict) or (lapse.get('request'), lapse.get('handoff')) != (order_id, handoff_id):
        return LAPSE_UNPROVED
    if lapse.get('word') is not None:
        return lapse['word'] if lapse['word'] in LAPSE_WORDS else LAPSE_UNPROVED
    if not isinstance(lapse.get('hold'), dict):
        return LAPSE_UNPROVED
    return None


def lapse_state(seat, data, store, order, handoff, *, own=None, uses=None):
    """(state, why) of ORDER's handoff HANDOFF against this journal's lapse, read under the seat's post: 'none' where
    no other reservation stands against it and no displacement names it (the ordinary semantics of a systems request
    stand), 'committed' where its displacement stands or may be committed now, 'refused' with its fixed word otherwise:
    a competing reservation without its lapse proved for exactly this answer (_lapse_block) among them.

    The one rule every caller shares (requested_start.step, qd fresh through requested_start.displace, fresh-ready):
    a crew seat set for refresh and for its threshold, its live launch identity, the candidate's own proof word, the
    journal's prior exactly as the candidate bound it (request, reservation and digest, nothing armed, attested,
    claimed or disabled), the bound hold proof naming that prior, expired with no start taking it, the request still
    its systems seat's newest in the ship's form, no fresh start record of it and no decision of the ship's own start
    on it, and its handoff open. Its caller has proved the request's one clean current answer (requested_start.proof).
    OWN, the counted act's own request at its recheck, excludes only that act's own saved use: exactly one record of
    the request, this seat's, this handoff's, still starting (_used_by_another). USES, a counted check's own one reading
    of every use record, is read instead of reading them again."""
    from . import requested_start
    lapse = data.get('lapse') if isinstance(data.get('lapse'), dict) else {}
    displaced = data.get('displaced') == order.id
    if not displaced:
        if not _competing(seat.name, data, order.id):
            return 'none', None  # no other reservation stands: the ordinary semantics of a systems request
        if (word := _lapse_block(seat.name, data, order.id, handoff.id)) is not None:
            return 'refused', word
    if not requested_start.eligible(seat) or not seat.spec.fresh_after_compactions:
        return 'refused', LAPSE_NOT_CREW
    if not live_identity(seat):
        return 'refused', LAPSE_LAUNCH
    if displaced:
        # Every check precedes the act's own disarm (handoff_refresh._claimed_act's recheck, Seat._require_counted_
        # handoff): a reservation released before it was released by another, and refuses.
        if (data.get('reserved') != handoff.id or handoff.id in data['used'] or _request(seat.name, data) != order
                or data.get('disabled') or data.get('transition')):
            return 'refused', LAPSE_CHANGED
    else:
        prior, held = lapse.get('prior') or {}, lapse.get('hold')
        old = _request(seat.name, data)
        if (lapse.get('digest') != digest(handoff.to_json()) or data.get('disabled') or data.get('transition')
                or data.get('ready') or data.get('attestation') or old is None
                or (data.get('request'), data.get('reserved'), data.get('handoff_digest'))
                != (prior.get('request'), prior.get('reserved'), prior.get('handoff_digest'))
                or data['reserved'] in data['used']):
            return 'refused', LAPSE_CHANGED
        if (not isinstance(held, dict) or (held.get('request'), held.get('handoff'), held.get('state'),
                                           held.get('started')) != (old.id, data['reserved'], 'expired', False)
                or not _proof_whole(store, lapse)):
            return 'refused', LAPSE_UNPROVED
    if requested_start.request(seat, store) != order:
        return 'refused', LAPSE_NOT_NEWEST
    if _used_by_another(seat, order, handoff, own, uses):
        return 'refused', USED
    try:
        journal = requested_start.load(seat.ship.runtime, seat.name)
    except ShipError:
        return 'refused', LAPSE_DECIDED  # unknown is never taken for undecided
    filed = journal.get('filed') or {}
    if (journal.get('decided') or {}).get('request') == order.id or filed.get('id') == order.id:
        return 'refused', LAPSE_DECIDED
    if filed and filed.get('outcome') is None:
        # The ship's own start of an earlier request is still open: one act at a time, as its pass serializes them
        # (requested_start.step), before anything changes, so its outcome and journal stay its own.
        return 'refused', LAPSE_OPEN_ACT
    if not open_self_handoff(store, seat.name, handoff):
        return 'refused', LAPSE_CLOSED
    return 'committed', None


def _used_by_another(seat, order, handoff, own, uses=None) -> bool:
    """Whether a fresh start record of ORDER stands other than the counted act's own saved use: at its recheck (OWN is
    that request) the one record of it, this seat's, on this handoff, still starting; anything more or else is used."""
    from . import handoff_refresh
    inventory = handoff_refresh.records(seat.ship.runtime) if uses is None else uses
    uses = [use for use in inventory if use.get('order') == order.id]
    if own != order.id:
        return bool(uses)
    return not (len(uses) == 1 and uses[0].get('seat') == seat.name and uses[0].get('handoff') == handoff.id
                and uses[0].get('phase') == 'starting')


def lapse_commit(seat, data, store, order, handoff):
    """lapse_state, committing a bound candidate when it passes: the older reservation kept whole as lapsed, with its
    proof, its handoff spent (release), and the request and the newer handoff made this journal's own (_request reads
    it while 'displaced' names it). The caller holds the seat's post and saves the journal. Returns (state, why)."""
    state, why = lapse_state(seat, data, store, order, handoff)
    if state != 'committed' or data.get('displaced') == order.id:
        return state, why
    lapse = data['lapse']
    lapsed = [item for item in data.get('lapsed') or () if isinstance(item, dict)]
    data['lapsed'] = [*lapsed, dict(lapse['prior'], hold=lapse['hold'], by=order.id, at=post.now().isoformat())]
    release(data, LAPSED)
    data.update(request=order.to_json(), displaced=order.id, reserved=handoff.id, handoff_digest=lapse['digest'])
    data.pop('lapse', None)
    return state, why


def displaced_answer(runtime, name, order_id, handoff_id) -> bool:
    """Whether the journal holds exactly ORDER_ID and HANDOFF_ID as its committed displacement, still reserved and
    unspent: the counted turn of that one answer (handoff_refresh._check). Unreadable is not."""
    try:
        data = load(runtime, name)
    except ShipError:
        return False
    return bool(data and data.get('displaced') == order_id and data.get('reserved') == handoff_id
                and handoff_id not in data['used'] and decode(data['request']).id == order_id)


def lapse_block(runtime, name, order_id, handoff_id) -> str | None:
    """_lapse_block read from the journal on file: the word that refuses this answer where another reservation stands
    against it and no proof of its lapse was kept for exactly this answer; None where no reservation competes, or where
    a bound proof leaves the decision to lapse_state. An unreadable journal binds nothing here: its own holds speak."""
    try:
        data = load(runtime, name)
    except ShipError:
        return None
    if not _competing(name, data, order_id):
        return None
    return _lapse_block(name, data, order_id, handoff_id)


def _systems_form(name, request) -> bool:
    """A request in the ship's one form from a seat to NAME (the form alone: who sent it was proved at its commit)."""
    from .handoff_refresh import SUBJECT, request_text
    return (request.kind == 'order' and request.to == name and request.sender not in (name, post.SHIP)
            and request.re is None and request.subject == SUBJECT and request.body == request_text(False)
            and (request.due, request.speed) == (None, None) and _id_of(request))


def start_succeeded(runtime, name) -> bool:
    """Whether the seat's claimed fresh start has succeeded, from the facts its delivery hold's settlement reads: the
    journal's transition names its handoff and the launch that start ended, the seat's launch on file now is complete
    and another, and this start's own use (the seat, the journal's request, that handoff, that launch) is saved done.
    A launch field missing or out of form, or anything unreadable, is not proved. For words only: nothing is allowed
    or closed on it."""
    from . import delivery_hold
    try:
        data = load(runtime, name)
        transition = (data or {}).get('transition')
        if not isinstance(transition, dict) or not data.get('request'):
            return False
        request, ended, handoff = decode(data['request']).id, transition.get('source'), transition.get('handoff')
    except (ShipError, ValueError, TypeError, KeyError):
        return False
    old, current = delivery_hold._identity(ended), delivery_hold._identity(delivery_hold.launch(runtime, name))
    if old is None or current is None or current == old or not isinstance(handoff, str):
        return False
    return delivery_hold.this_use(runtime, seat=name, request=request, handoff=handoff, old_launch=ended) == 'done'


def protect_closure(runtime, message):
    """A report can close only an order to its sender; that admission lock is held."""
    if message.kind != 'report' or not message.re:
        return
    try:
        data = load(runtime, message.sender)
    except ShipError:
        return  # the unreadable journal cannot authorize automation
    if data and message.re in (data.get('reserved'), (data.get('transition') or {}).get('handoff')):
        raise ShipError('the reserved handoff stays open for the successor; cancel readiness first')


def protocol_requests(seat):
    data = load(seat.ship.runtime, seat.name)
    return set(data['protocol_requests']) if data else set()


def withheld(runtime, name):
    try:
        data = load(runtime, name)
    except ShipError:
        return set(), False
    return ({data['reserved']} if data and data.get('reserved') else set(),
            bool(data and data.get('transition')))


def decode(intent):
    try:
        message = post.Message.from_json(intent)
        if not isinstance(message.id, str) or not message.id or Path(message.id).name != message.id:
            raise ValueError('intent identity')
        return message
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        raise ShipError('compaction immutable intent invalid; automatic fresh held') from error


THRESHOLD_HANDOFF = (
    'Compaction threshold reached. Post an open self-addressed handoff replying to this request: '
    'qd post order --to SELF --re REQUEST --body-file handoff.txt. Leave that handoff open. ')
THRESHOLD_READINESS = (
    'For proved automatic readiness at a natural break, run qd fresh-ready --request '
    'REQUEST --handoff HANDOFF --at-break with the actual ids. This explicitly attests '
    'no review, signature or landing is half done and that this turn will finish without '
    'starting another task. Readiness alone does not fresh until that exact turn completes. '
    'Human-owned sessions remain manual-only; qd fresh-ready --cancel releases readiness '
    'and preserves all posts. Use qd fresh at the chosen moment.')
LEGACY_THRESHOLD_BODY = (
    THRESHOLD_HANDOFF
    + 'If status says ready for manual fresh, report that you left the handoff and let the outside '
    'controller choose the idle break. From outside the seat, qd fresh-ready SEAT --cancel '
    'releases the reservation, then explicit qd fresh SEAT carries the open handoff. '
    + THRESHOLD_READINESS)
THRESHOLD_BODY = (
    THRESHOLD_HANDOFF
    + 'For an explicit fresh start on that handoff, leave the reservation in place. In the same turn, '
    'report to ship on REQUEST with exactly two lines: "Handoff: HANDOFF" (use its actual id) and '
    '"Protected work: none open" or "Protected work: finished". If protected work is still open or '
    'you cannot tell, do not give that clearance. End your turn and let the outside controller choose the break. '
    + THRESHOLD_READINESS)
# The threshold request the ship posts now is the one form (handoff_refresh.request_text, with its subject) after its
# fixed reason (handoff_refresh.THRESHOLD_LEAD), so that qd refresh takes it as its exact request and the seat's one
# report as its statement. The two bodies above are the forms posted before it, with no subject, still read as the
# ship's threshold requests (threshold_form), each with its two-line clearance (clearance_handoff).
ATTESTATION_BODY = ('Ready at a natural break for request {request}, open handoff {handoff}. '
                    'I attest no review, signature or landing is half done; I will finish this turn '
                    'without starting another task.')


def threshold_body(again=False) -> str:
    """The words of the ship's threshold request in the one form: its fixed reason, then the fixed crew words; AGAIN,
    the request that replaces one the seat answered 'Not ready' (renew_not_ready), says after its reason that only it
    counts now (handoff_refresh.ASKED_AGAIN)."""
    from .handoff_refresh import ASKED_AGAIN, THRESHOLD_LEAD, request_text
    return request_text(False, f'{THRESHOLD_LEAD} {ASKED_AGAIN}' if again else THRESHOLD_LEAD)


def threshold_form(message) -> bool:
    """Whether MESSAGE's subject and words are a threshold request's: the one form with its subject, or one of the
    two forms posted before it, with no subject. Who sent it and to whom are its callers' to check."""
    from .handoff_refresh import SUBJECT
    return ((message.subject == SUBJECT and message.body in (threshold_body(), threshold_body(again=True)))
            or (message.subject is None and message.body in (THRESHOLD_BODY, LEGACY_THRESHOLD_BODY)))


def _id_of(message) -> bool:
    """A plain id of this kind's prefix. One already in the store is only compared, never written again."""
    return re.fullmatch(rf'{re.escape(message.kind[:3])}-[A-Za-z0-9-]{{1,80}}', message.id) is not None


def _request(name, data):
    """The journal's threshold request, when it is exactly the service's own to this seat, or its systems seat's request
    committed in place of a lapsed reservation (lapse_commit); else None."""
    try:
        request = decode(data['request']) if data.get('request') else None
    except ShipError:
        return None
    if (request is not None and request.sender != post.SHIP and data.get('displaced') == request.id
            and _systems_form(name, request)):
        return request  # its systems seat's request, committed in place of a lapsed reservation (lapse_commit)
    if (request is None or request.kind != 'order' or request.sender != post.SHIP or request.to != name
            or request.re is not None or not threshold_form(request) or not _id_of(request)
            or (request.due, request.speed) != (None, None)):
        return None
    return request


def _cleared(lines) -> str | None:
    """The handoff named by two clearance lines: 'Handoff: HANDOFF' and a Protected work line of none open or
    finished."""
    if len(lines) != 2 or lines[1] not in ('Protected work: none open', 'Protected work: finished'):
        return None
    first = re.fullmatch(r'Handoff: (ord-[A-Za-z0-9-]+)', lines[0])
    return first[1] if first else None


def clearance_handoff(message, request) -> str | None:
    """The handoff a report clears on REQUEST, a threshold request, on the threshold's own routes (its clearance arm
    and its explicit fresh start), or None. On a request in the one form (its subject): the one form's three lines with
    'Handed on: none', or the two clearance lines these routes always took. On a request in a form posted before it:
    those two lines alone, as before. A statement that names work handed on clears no threshold route, and qd refresh
    reads none of this: it takes the one form's three lines alone, checking each order handed on
    (handoff_refresh._statement)."""
    from .handoff_refresh import SUBJECT
    if request.subject == SUBJECT:
        return clear_report_handoff(message)
    if message.kind != 'report' or message.to != post.SHIP or not message.re:
        return None
    return _cleared(message.body.strip().splitlines())


def clear_report_handoff(message) -> str | None:
    """The handoff named by a report in either threshold clearance form, read without its request: the two clearance
    lines, or the one form's three with 'Handed on: none'. The post path binds such reports to their posting turn
    (delivery_hold); which clearance counts on a given request is clearance_handoff's."""
    if message.kind != 'report' or message.to != post.SHIP or not message.re:
        return None
    lines = message.body.strip().splitlines()
    if len(lines) == 3 and lines[2] == 'Handed on: none':
        lines = lines[:2]
    return _cleared(lines)


def refusal(name, data, message) -> str | None:
    """Why a saved compaction message may not be published from the journal; None when it may.

    The journal sits in the seat's folder, which its jail can write. Only the protocol's two messages the service
    builds itself are published from it, each checked here against the service's own words: the threshold request
    (ship to the seat) and the seat's attestation report (the seat to ship, re that request, naming its reserved
    handoff). The one other is the seat's own handoff: an order from the seat to itself, re that request, which is
    the post the seat files itself and names no other seat.
    """
    if not _id_of(message):
        return 'not a message the compaction protocol writes'
    auto = data.get('auto') if isinstance(data.get('auto'), dict) else {}
    if any(isinstance(item, dict) and item.get('id') == message.id for item in auto.get('requests') or ()):
        from .handoff_refresh import SUBJECT, request_text
        if (message.kind == 'order' and message.sender == post.SHIP and message.to == name and message.re is None
                and message.subject == SUBJECT and message.body == request_text(True)
                and (message.due, message.speed) == (None, None)):
            return None  # the ship's own fixed refresh request to this seat (auto_refresh), and no other words
        return 'not the refresh request the service wrote'
    request = _request(name, data)
    displaced = request is not None and request.id == data.get('displaced')  # its systems seat's own post
    if request is not None and message.id == request.id:
        if displaced:
            return 'a systems request is never published from the journal'
        return None if message == request else 'not the threshold request the service wrote'
    if (request is not None and not displaced and message.kind == 'report' and message.sender == name
            and message.to == request.sender
            and message.re == request.id and isinstance(data.get('reserved'), str)
            and (message.subject, message.due, message.speed) == (None, None, None)
            and message.body == ATTESTATION_BODY.format(request=request.id, handoff=data['reserved'])):
        return None
    if (request is not None and message.kind == 'order' and message.sender == name and message.to == name
            and message.re == request.id and (message.due, message.speed) == (None, None)):
        return None  # the seat's own handoff to itself, the very post its own qd post files: no other seat's name
    withdrawn = _withdrawn(name, data)
    if (withdrawn is not None and message.kind == 'report' and message.sender == name and message.to == post.SHIP
            and message.re == withdrawn.id and (message.subject, message.due, message.speed) == (None, None, None)
            and message.body == WITHDRAWN.format(name=name)):
        return None  # the closing report of the ship's own retired threshold request (_withdraw), in its fixed words
    return 'not a message the compaction protocol writes'


def _publication(store, intent, name, data):
    """Read the existing post or validate the missing one, without publishing it."""
    message = decode(intent)
    target = store.dir / (message.id + '.json')
    if target.exists():
        return message, target.read_text()
    reason = 'no seat to check it against' if name is None else refusal(name, data or {}, message)
    if (reason is None and message.kind == 'report' and (withdrawn := _withdrawn(name, data or {})) is not None
            and message.re == withdrawn.id):
        try:
            on_file = store.get(withdrawn.id)
        except ShipError:
            on_file = None
        if on_file != withdrawn:
            reason = 'not the request the ship filed'  # a withdrawal closes only the ship's own request, as filed
    if reason is not None:
        raise IntentRefused(f'compaction intent {message.id} refused: {reason}')
    return message, None


def publish(runtime, intent, *, name=None, data=None):
    """Recover a fixed intent under admission, refusing conflicting immutable bytes."""
    store = post.Store(runtime)
    message, existing = _publication(store, intent, name, data)
    if existing is None:
        store._write(message)
    elif existing != intent:
        raise ShipError('compaction immutable post conflict')
    return message


class IntentRefused(ShipError):
    """A saved compaction message that is not the service's own: never published."""


def pending_publication(runtime, name, data):
    """Under admission, find the first post disarm's recovery would add to the opening.

    Check before release clears the reservation used to validate a report. Requests and
    reports can change the index and its budget even when there is no handoff to carry.
    """
    store = post.Store(runtime)
    for intent in data['intents']:
        try:
            if (_withheld(runtime, data, name, intent) or (None,))[0] == 'retire':
                continue  # recover retires it unposted: never posted over a request that stands
            message, existing = _publication(store, intent, name, data)
        except IntentRefused:
            continue  # recover logs this one and goes on
        except (OSError, UnicodeError) as error:
            raise ShipError('cannot check pending compaction publication') from error
        if existing is None:
            return message
        if existing != intent:
            break  # an immutable conflict stops recover before any later intent
    return None


def recover(runtime, data, name, *, incoming=None):
    """Publish each saved intent that is the service's own; a refused one is dropped and logged, never published.

    The journal's own threshold request saved and not yet posted (a cut between its save and its post) is never posted
    over another request for the seat's handoff that stands now, or over INCOMING, the request in the one form being
    posted to the seat under this same admission (admitting): it is retired unposted (_withhold), so that it is never
    posted later, and its reason is kept and logged. One that cannot be weighed now is kept, unposted, for the next
    recovery. Every caller (the tick, admitting, disarm_locked, observe, threshold) holds the seat's post."""
    from .servicectl import append_log
    kept = []
    for intent in data['intents']:
        try:
            held = _withheld(runtime, data, name, intent, incoming=incoming)
        except ShipError:
            held = None  # not a message: publish refuses it, as before
        if held is not None:
            verdict, why = held
            if verdict == 'keep':
                kept.append(intent)
            else:
                _withhold(runtime, data, name, decode(intent).id, why)
            continue
        try:
            publish(runtime, intent, name=name, data=data)
        except IntentRefused as error:
            append_log(runtime, 'compaction-intent-refused', seat=name, reason=str(error))
    data['intents'] = kept  # the immutable posts are now durable; keep only one that waits to be weighed


WITHHELD = ('its threshold request {request} was saved but never posted, and another request for its handoff stands, '
            'so it is retired unposted and is never posted later: {why}')
UNWEIGHED = 'its saved threshold request {request} cannot be weighed against the requests to it now, so it waits unposted'


def _withheld(runtime, data, name, intent, *, incoming=None, seat=None):
    """For INTENT, the journal's own threshold request (the ship's, not a displacing systems request) saved and not on
    file: ('retire', words) where another request for the seat's handoff stands (standing_request, read only, with no
    record: doubt proves no handoff stale) or INCOMING is one being posted now (_handoff_request); ('keep', words)
    where the seat cannot be read to weigh it; None for every other intent and for one with nothing standing."""
    message = decode(intent)
    own = _request(name, data)
    if own is None or own.id != message.id or own.sender != post.SHIP or own.id == data.get('displaced'):
        return None
    store = post.Store(runtime)
    if (store.dir / (message.id + '.json')).exists():
        return None  # on file: only compared, as before
    try:
        if seat is None:
            from . import delivery_hold
            seat = delivery_hold._seat_at(runtime, name)
        if incoming is not None and incoming.id != message.id and _handoff_request(seat, incoming):
            return 'retire', WITHHELD.format(request=message.id,
                                             why=f'{incoming.id} from {incoming.sender} is being posted to it')
        found = standing_request(store, seat, seat.launched(), data, exclude=message.id)
    except Exception:  # noqa: BLE001 - unweighed is never posted, and never dropped
        return 'keep', UNWEIGHED.format(request=message.id)
    return None if found is None else ('retire', WITHHELD.format(request=message.id, why=found[1]))


def _withhold(runtime, data, name, request_id, why) -> None:
    """The journal's own threshold request, saved and never posted, retired unposted: the journal holds no request
    (its id stays in protocol_requests), its reason says why, and the service log keeps it; threshold() asks anew only
    once nothing stands. Nothing was posted, reserved or armed on it, so nothing else is released."""
    from .servicectl import append_log
    data['request'] = None
    data['intents'] = [intent for intent in data['intents'] if decode(intent).id != request_id]
    kept = data.get('withheld') if isinstance(data.get('withheld'), list) else []
    data['withheld'] = [*kept[-7:], request_id]  # the last eight withheld, none ever posted
    data['reason'] = why
    append_log(runtime, 'compaction-intent-withheld', seat=name, reason=why)


def incoming(runtime, name, request):
    excluded = {post.Message.from_json(request).id} if request else set()
    data = load(runtime, name)
    if data and data.get('reserved'):
        excluded.add(data['reserved'])
    store = post.Store(runtime)
    from . import delivery_hold  # held from this launch by its hold, a post that has not reached it
    excluded |= delivery_hold.unreached(runtime, store, name)
    ids = [m.id for m in store.for_seat(name) if m.kind != 'ack' and m.id not in excluded]
    return hashlib.sha256(json.dumps(ids).encode()).hexdigest()


UNFINISHED = 'an earlier start of it is not finished; automatic fresh held'


class UnfinishedStart(ShipError):
    """The gate holds an earlier start of the seat (its launch is refused): a hold, never a failed reading."""


def current(seat, *, read_only=False):
    """Read the same launch and conversation. A form can only use an existing pin."""
    from .seat import LaunchUnreadable
    try:
        launched = seat.launched()
    except LaunchUnreadable:
        raise UnfinishedStart(UNFINISHED) from None
    try:
        record = seat.lookup_record() if read_only else seat.join().record
        reader = record_owner.lookup_reader if read_only else record_owner.pinned_reader
        if record is None or reader(seat, record) != seat.spec.harness:
            raise ShipError('current owned record identity not proved')
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ShipError('current launch/record identity unreadable') from error
    from .harness.claude_trial_proof import visible_hold
    if visible_hold(seat, launched):
        raise ShipError('compaction count unknown: reactive-compact held')
    reading = seat.harness.compactions(record)
    if reading.reason or reading.count is None or reading.state is None:
        raise ShipError(reading.reason or 'compaction count unknown')
    from . import idle
    reading = replace(reading, state=idle.execution(seat, reading.state))
    if launched and launched.resume and launched.resume != reading.conversation:
        raise ShipError('saved resume does not name the joined native conversation')
    if seat.launched() != launched:
        raise ShipError('launch changed during compaction read')
    return record, reading, launched


class _PrefixUnproved(ShipError):
    """The observed prefix could not be checked against the same native bytes."""


def _measured(reading, saved, armed=None, tuples=None, program=None):
    """Reuse an earlier event's own measurement only on the same native sequence. A window armed at
    the preceding observation applies strictly after that prefix and only within its model selection.

    TUPLES, given only by the observation path (compaction_windows.load), may price an event its own record has
    proved to be of PROGRAM, writer version and model, past or present, with the one window an authenticated sample
    proved for exactly that tuple. A valid earlier receipt always stands. A conflicting or unreadable store prices
    nothing new, the armed window included. Status passes no TUPLES and reads the receipts alone."""
    from . import compaction_windows
    sizes = getattr(reading, 'sizes', ())
    for index, size in enumerate(sizes):
        if size.external_window:
            priced = False
            if index < len(saved):
                prior = saved[index]
                if (isinstance(prior, dict) and type(window := prior.get('window')) is int and window > 0
                        and isinstance(key := prior.get('window_key'), str) and re.fullmatch('[0-9a-f]{64}', key)):
                    candidate = replace(size, window=window, window_key=key)
                    if candidate.receipt() == prior:
                        size, priced = candidate, True
            held = tuples is not None and compaction_windows.conflicted(tuples, program, size.version, size.model)
            found = compaction_windows.lookup(tuples, program, size.version, size.model)
            if not priced and not held:
                if (index >= len(saved) and armed and index >= armed['raw_count']
                        and armed['context'] == [size.version, size.model, size.epoch]):
                    # An armed window that disagrees with the tuple's saved one is a conflict no store recorded.
                    if found is None or found[0] == armed['window']:
                        size = replace(size, window=armed['window'], window_key=armed['key'])
                elif found is not None:
                    size = replace(size, window=found[0], window_key=found[1])
        yield size


def fresh_count(reading, data=None):
    """The threshold discounts only proved small events. Readiness still binds every native boundary."""
    sizes = getattr(reading, 'sizes', ())
    if reading.count != len(sizes):
        return reading.count  # unsupported, or an earlier reader with no measurements
    saved = (data or {}).get('sizes')
    return sum(size.verdict != 'small' for size in _measured(reading, saved if isinstance(saved, list) else []))


def _windows(seat, data, record, reading, launched, saved, taken=None):
    """An adapter's sample can arm only events after the snapshot it measured. One authenticated at its origin and
    taken on this very prefix is also handed back in TAKEN as (program, version, model, window, key, its own seat)."""
    previous = data.pop('context_window', None)
    if not getattr(reading, 'context', None):
        return None
    try:
        sample = seat.harness.compaction_window(seat.ship.runtime, seat.name, record, reading, launched)
        if sample is None:
            return None
        key, window, stamp = sample
        current = dict(key=key, window=window, context=list(reading.context))
        # A changed launch, changed model (even away and back), changed capacity or missing observation
        # cannot supply the old interval. Only the exact file stamp can start a new interval.
        # Missing receipts never move the start of the interval into the proved prefix.
        bound = previous.get('raw_count') if isinstance(previous, dict) else None
        same = (type(bound) is int and len(saved) <= bound <= reading.count
                and previous == dict(current, raw_count=bound) and data.get('source_launch') == key_for(launched))
        if same or stamp == list(reading.prefix.stamp):
            data['context_window'] = dict(current, raw_count=reading.count)
        if stamp == list(reading.prefix.stamp) and taken is not None:
            # Authenticated at its origin (the key), taken on this very prefix (the stamp): the tuple may price a
            # summary of the same program, writer version and model wherever that summary's own record proves it.
            version, model, _ = reading.context
            taken.append((seat.spec.harness, version, model, window, key, seat.name))
        return previous if same else None
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None


def _tuples(seat, data, reading, armed, taken):
    """The authenticated windows this observation may use (compaction_windows), with every known disagreement held.

    A sample taken on this prefix is saved where it can be (take). A disagreement is known where such a sample could
    not save its conflict, where the armed window (authenticated when it was armed) differs from the tuple's saved
    window, where a summary of the tuple whose own proved size strictly exceeds a window the tuple would supply (the
    saved one, or the armed one where it applies to that summary), or where this seat's journal still carries one.
    All are found before any summary is priced, so no order of events lets one be discounted. Each holds its whole
    tuple for this decision, whatever the index or epoch, and is written to the file once it can be; until then the
    journal carries it, every one of them, across a proved successor too. A malformed or overfull carry holds every
    new window. A disagreement only ever stops a window being used: no sample, stale or not, and no size becomes proof
    here."""
    from . import compaction_windows as windows
    runtime, program = seat.ship.runtime, seat.spec.harness
    carried, malformed = windows.disputes_of(data.get('window_disputes'))
    tuples = windows.load(runtime)
    for sample in taken:
        tuples = windows.take(runtime, tuples, *sample)
    found = {}

    def add(name, conflict):
        if conflict is not None:
            found[name] = found[name].merged(conflict) if name in found else conflict

    for name, conflict in carried:
        add(name, conflict)
    if isinstance(tuples, dict):
        disk = windows.load(runtime)
        for name, state in tuples.items():
            if windows.recorded(tuples, name) and not windows.recorded(disk, name):
                add(name, state)  # a conflict this observation saw but could not save
        context = armed.get('context') if armed else None
        if isinstance(context, list) and len(context) == 3:
            name = (program, context[0], context[1])
            saved = windows.origin(tuples, name)
            if saved is not None and saved[0] != armed['window']:
                # The saved window keeps the seat that proved it; the armed one is this seat's own sample.
                add(name, windows.Conflict.of([saved, (armed['window'], seat.name)]))
        for index, size in enumerate(getattr(reading, 'sizes', ())):
            if not (size.external_window and size.model and size.version and type(size.tokens) is int):
                continue
            name = (program, size.version, size.model)
            candidates = [windows.origin(tuples, name)]
            if (armed and index >= armed['raw_count']
                    and armed['context'] == [size.version, size.model, size.epoch]):
                candidates.append((armed['window'], seat.name))
            for candidate in candidates:
                if candidate is not None and size.tokens > candidate[0]:  # equality is allowed
                    add(name, windows.Conflict.of([candidate], [(size.tokens, seat.name)]))
    for name, conflict in found.items():
        tuples = windows.dispute(tuples, name, conflict)
    pending = windows.settle(runtime, list(found.items())) if found else []
    if pending or malformed:
        data['window_disputes'] = windows.dispute_items(pending) + malformed  # never cut short, never dropped
    else:
        data.pop('window_disputes', None)
    if malformed or len(pending) > windows.MAX_DISPUTES:
        return windows.UNREADABLE  # held whole until every carried dispute is recorded or read
    return tuples


def _held_detail(seat, data) -> str:
    """For a detailed reading alone, read-only: each tuple of this seat's unpriced summaries that a known disagreement
    holds, the windows and the seats whose authenticated samples gave them, recorded in the ship's file or still
    pending in this seat's journal. Nothing is written, and no key or private text is shown."""
    from . import compaction_windows as windows
    names = []
    for item in data['sizes']:
        if (isinstance(item, dict) and item.get('verdict') == 'unknown window'
                and isinstance(item.get('model'), str) and item['model']
                and isinstance(item.get('version'), str) and item['version']):
            name = (seat.spec.harness, item['version'], item['model'])
            if name not in names:
                names.append(name)
    if not names:
        return ''
    tuples = windows.load(seat.ship.runtime)
    carried, malformed = windows.disputes_of(data.get('window_disputes'))
    parts = []
    if malformed:
        parts.append('an unreadable carried window disagreement holds new windows')
    for name in names:
        state = windows.held(tuples, carried, name)
        if state == 'unreadable':
            parts.append('the ship\'s window file is unreadable and holds new windows')
            break
        if state is not None:
            how, conflict = state
            shown = ', '.join(f'{window} from {origin}' for window, origin in conflict.windows)
            shown += ''.join(f'; a summary of {size} from {reporter} exceeds it' for size, reporter in conflict.sizes)
            parts.append(f'{name[0]} {name[2]} on {name[1]} held ({how}): {shown}')
    return ''.join(f' · {part}' for part in parts)


def observe(seat, data, record, reading, launched):
    if seat.launched() != launched:
        raise ShipError('launch changed before compaction observation')
    source = dict(record=str(record), harness=seat.spec.harness, conversation=reading.conversation)
    prior = data.get('source')
    key = key_for(launched)
    # The already-durable launch and its owned first record are enough even if
    # service died immediately after startup. Never infer a successor from a new PID alone.
    fresh = bool(launched and key != data['source_launch'] and launched.resume is None
                 and str(record) not in launched.records_before and reading.origin >= launched.when)
    if prior and prior != source:
        same = (prior['harness'], prior['conversation']) == (source['harness'], source['conversation'])
        if not fresh or same:
            raise ShipError('conversation changed without a proved fresh successor')
        replacement = new()
        recover(seat.ship.runtime, data, seat.name)
        replacement['protocol_requests'] = data['protocol_requests']
        if isinstance(data.get('lapsed'), list) and data['lapsed']:
            replacement['lapsed'] = data['lapsed']  # the lapsed reservations, in order: kept, never dropped
        if 'window_disputes' in data:
            replacement['window_disputes'] = data['window_disputes']  # a known disagreement outlives the conversation
        manual = data.get('manual_attestation')
        if manual and manual['launch'] == key:
            replacement['manual_attestation'] = manual
        replacement['reason'] = 'proved fresh successor'
        from . import auto_refresh  # the old receipt's filed acts, whose answers go once their outcome is kept
        if acts := auto_refresh.carried(seat.ship.runtime, data):
            replacement['auto_acts'] = acts
        if auto_refresh.REFUSAL_REASK_AT in data:
            replacement[auto_refresh.REFUSAL_REASK_AT] = data[auto_refresh.REFUSAL_REASK_AT]
        data.clear()
        data.update(replacement)
    elif prior:
        if key and data['source_launch'] and key != data['source_launch'] and launched.resume is None:
            raise ShipError('fresh launch has not proved a new native origin')
        if data.get('error'):
            raise ShipError(data['error'])
        extent = data.get('extent', 0)
        try:
            same_prefix = reading.matches_prefix(extent, data.get('digest'))
        except OSError as error:
            raise _PrefixUnproved('native history changed during its prefix proof; count unknown') from error
        if not same_prefix:
            data['error'] = 'native history rewritten or truncated; count unknown'
            raise ShipError(data['error'])
    if prior == source and data.get('transition'):
        raise ShipError('fresh transition claimed; successor not yet proved')
    saved = data.get('sizes')
    if not isinstance(saved, list):
        saved = []
    taken = []
    armed = _windows(seat, data, record, reading, launched, saved, taken)
    tuples = _tuples(seat, data, reading, armed, taken)
    data['sizes'] = [size.receipt() for size in _measured(reading, saved, armed, tuples, seat.spec.harness)]
    data.update(source=source, count=fresh_count(reading, data), extent=reading.extent, digest=reading.digest,
                source_launch=key or data['source_launch'], disabled=False, reading_unknown=False)


STANDING = ('a handoff request to it already stands: {request} from {sender}, {why}; the ship files no request of its '
            'own until that one no longer stands')
STANDING_OPEN = 'still open'
STANDING_HANDOFF = 'with its handoff {handoff} open on it'
STANDING_HELD = 'with its delivery hold for handoff {handoff} in force'
WITHDRAWN = ('{name}: this threshold request was retired by the ship once its handoff went stale; it is not to be '
             'answered, and a new request takes its place.')


def _handoff_request(seat, message) -> bool:
    """A request for the seat's handoff in the one form (handoff_refresh.SUBJECT, not a reply), to this seat: the
    ship's own (a threshold or record-size request, handoff_refresh.ship_request) or a seat's the ship file names
    systems, in its exact words (requested_start.request's form). The reading fresh_handoff._later_request takes."""
    from . import handoff_refresh
    if (message.kind, message.to, message.subject, message.re) != ('order', seat.name, handoff_refresh.SUBJECT, None):
        return False
    if message.sender == post.SHIP:
        return handoff_refresh.ship_request(message) is not None
    spec = seat.ship.seats.get(message.sender)
    return (spec is not None and spec.role == 'systems' and spec.name != seat.name
            and message.body == handoff_refresh.request_text(False) and (message.due, message.speed) == (None, None))


def _retired(data, request) -> bool:
    """REQUEST is a threshold request this journal filed itself (protocol_requests) and no longer holds: retired
    (retire_request) or replaced (renew_not_ready), each on its own proofs."""
    try:
        own = decode(data['request']).id if data.get('request') else None
    except ShipError:
        own = None
    return request.sender == post.SHIP and request.id in data['protocol_requests'] and request.id != own


def _candidates(store, seat, launched) -> dict:
    """The one-form requests to the seat's current launch (_handoff_request), by id."""
    from datetime import datetime
    since = datetime.fromisoformat(launched.at) if launched is not None else None
    return {message.id: message for message in store.for_seat(seat.name)
            if (since is None or message.at >= since) and _handoff_request(seat, message)}


def _newest(messages):
    return max(messages, key=lambda message: (message.at, message.id), default=None)


def _stands(store, seat, data, request, state_of) -> str | None:
    """Why REQUEST stands for the seat's current launch, or None. Its newest word to ship decides first: a 'Not
    ready' closes it and declines any handoff on it. Open (no report of the seat's closes it), it stands, a self-handoff
    posted before its report included. Closed, it stands while an open self-handoff of the seat's replies to it that is
    neither spent (the journal's used) nor proved stale by a later turn after its newest report on it, or after the
    handoff itself before any report (later_turn, the proof refused_then_stale and clearance_still_proved read). The
    record (STATE_OF) is read only there, and an unreadable one proves nothing stale. A threshold request this journal
    retired never stands by a handoff: a reply to it never counts again."""
    from .handoff_refresh import NOT_READY
    replies = store.replies(request)
    words = [reply for reply in replies if (reply.kind, reply.sender, reply.to) == ('report', seat.name, post.SHIP)]
    if words and words[-1].body.strip() == NOT_READY:
        return None
    if store.is_open(request):
        return STANDING_OPEN
    if _retired(data, request):
        return None
    for handoff in reversed(replies):
        if ((handoff.kind, handoff.sender, handoff.to, handoff.re) != ('order', seat.name, seat.name, request.id)
                or handoff.at < request.at or handoff.id in data['used'] or not open_self_handoff(store, seat.name, handoff)):
            continue
        after = [word for word in words if word.at >= handoff.at]
        if (state := state_of()) is not None and later_turn(state, (after[-1] if after else handoff).at):
            continue
        return STANDING_HANDOFF.format(handoff=handoff.id)
    return None


def standing_request(store, seat, launched, data, *, state=None, exclude=None):
    """(request, reason) for a request for the seat's handoff that stands for its current launch, or None; read only,
    under the seat's post admission, as every publication to the seat is made.

    The candidates are the one-form requests to this launch (_handoff_request). EXCLUDE, a request its caller is
    replacing itself (renew_not_ready), never stands here, though it still supersedes older ones. A newer request
    supersedes an older one as each family's own reader has it: of the systems seats' requests only the newest general
    refresh request counts, and none where that is another seat's (handoff_refresh.current_refresh_request, as
    requested_start.request reads it; the ship's own never supersede it); of the ship's own, the newest of each of its
    two (handoff_refresh.ship_request: the threshold request, the compaction journal's, and the record-size request,
    fresh_handoff's), since neither replaces the other. Each counted one stands by _stands. Whatever supersession says,
    a request named by the seat's delivery hold in force (delivery_hold.in_force: holding or taken, current, usable,
    its handoff published) stands until that hold ends by its own rule; a hold cancelled, expired or otherwise ended,
    or one that cannot be read, holds nothing here. Of those that stand, the newest is named. Nothing is adopted,
    armed, counted or closed here.

    STATE is the seat's record state, or a callable that reads it, called at most once and only where a handoff's
    staleness decides (fresh_handoff passes one, so that a publication with nothing to weigh reads no record). The
    reading is bounded: one listing of the messages to the seat (as fresh_handoff._later_request reads it), filtered to
    this launch and the one form, then at most three counted requests and the one the hold names, each by its own
    replies."""
    from . import delivery_hold, handoff_refresh
    memo = []

    def state_of():
        if not memo:
            memo.append(state() if callable(state) else state)
        return memo[0]
    candidates = _candidates(store, seat, launched)
    newest = handoff_refresh.current_refresh_request(store, seat.name, launched)
    ships = [_newest(message for message in candidates.values()
                     if message.sender == post.SHIP and handoff_refresh.ship_request(message) == kind)
             for kind in ('threshold', 'record-size')]
    counted = [request for request in (newest, *ships)
               if request is not None and request.id in candidates and request.id != exclude]
    found = [(request, STANDING.format(request=request.id, sender=request.sender, why=why))
             for request in counted if (why := _stands(store, seat, data, request, state_of)) is not None]
    held = delivery_hold.in_force(seat.ship.runtime, store, seat.name)
    if held is not None and held['request'] in candidates and held['request'] != exclude:
        request = candidates[held['request']]
        why = STANDING_HELD.format(handoff=held['handoff'])
        found.append((request, STANDING.format(request=request.id, sender=request.sender, why=why)))
    return max(found, key=lambda item: (item[0].at, item[0].id), default=None)


def _withdraw(seat, data, request) -> bool:
    """The ship's own threshold request, retired while still open in the store: its closing report (the seat's own
    report to ship on it, the one post that closes an order, in fixed words, as fresh_handoff._yield closes a stage's
    request) is prepared and saved among the journal's intents with the request it closes (`withdrawn`), so that
    recover publishes it once, by its saved id, before any new request is prepared (threshold); a cut between its save
    and its publication replays that same id. A request of a systems seat's is never withdrawn by the ship, nor one
    not exactly the ship's threshold request (_request). Returns whether a withdrawal was prepared."""
    if (request.sender != post.SHIP or request.id == data.get('displaced')
            or _request(seat.name, {'request': request.to_json()}) != request):
        return False
    store = post.Store(seat.ship.runtime)
    try:
        if store.get(request.id) != request or not store.is_open(request):
            return False
    except ShipError:
        return False  # not on file: nothing stands to withdraw
    notice = store.prepare('report', seat.name, post.SHIP, WITHDRAWN.format(name=seat.name), re=request.id)
    data['withdrawn'] = request.to_json()
    data['intents'].append(notice.to_json())
    return True


def _withdrawn(name, data):
    """The ship's own threshold request the journal saved as withdrawn, when it is exactly that; else None."""
    if not isinstance(data.get('withdrawn'), str):
        return None
    return _request(name, {'request': data['withdrawn']})


def threshold(seat, data, *, again=False, reading=None, exclude=None):
    """The ship's threshold request: prepared and saved before its publication, once, where the journal holds none.
    Before it is prepared, under the tick's own post admission: a withdrawal saved earlier is published by its id
    (recover), the newest threshold request this journal retired is withdrawn first where it is still open, and
    nothing is prepared where another request for the seat's handoff stands (standing_request), whose reason the
    journal keeps. READING gives the record that proves a handoff stale; EXCLUDE, the request renew_not_ready
    replaces."""
    runtime = seat.ship.runtime
    prepared = False
    if data.get('request') is None:
        from .handoff_refresh import SUBJECT
        store = post.Store(runtime)
        if data['intents']:
            recover(runtime, data, seat.name)  # a withdrawal saved earlier, published once by its id
        launched = seat.launched()
        from .handoff_refresh import ship_request
        own = _newest(message for message in _candidates(store, seat, launched).values()
                      if message.sender == post.SHIP and ship_request(message) == 'threshold')
        if own is not None and own.id != exclude and _retired(data, own) and _withdraw(seat, data, own):
            save(runtime, seat.name, data)  # saved before its post, so that a cut replays this same id
            recover(runtime, data, seat.name)
        state = reading.state if reading is not None else None
        if (found := standing_request(store, seat, launched, data, state=state, exclude=exclude)) is not None:
            data['reason'] = found[1]
            return
        message = store.prepare('order', post.SHIP, seat.name, threshold_body(again), subject=SUBJECT)
        data['request'] = message.to_json()
        data['protocol_requests'].append(message.id)
        data['intents'].append(message.to_json())
        data['reason'] = (ASKED_AGAIN_REASON if again else 'threshold reached; waiting for open handoff/readiness')
        save(runtime, seat.name, data)
        prepared = True  # weighed just now (standing_request), under the same admission
    if decode(data['request']).id != data.get('displaced'):  # a displacing request is its systems seat's, already posted
        if not prepared and (held := _withheld(runtime, data, seat.name, data['request'], seat=seat)) is not None:
            if held[0] == 'retire':
                # saved before a cut, never posted over one that stands
                _withhold(runtime, data, seat.name, decode(data['request']).id, held[1])
            else:
                data['reason'] = held[1]
            return
        publish(runtime, data['request'], name=seat.name, data=data)


def binding(seat, data, reading):
    """Which turn, by which seat: the launch and conversation, the turn, its latest input and the compaction count.

    Never the tool state: a tool started or ended inside the turn leaves the binding as it was. A new input, a new
    turn, another compaction, new incoming work or a changed handoff or configuration makes it stale.
    """
    latest = reading.state.last_input_at if reading.state is not None else None
    return dict(generation=data['generation'], launch=launch_key(seat), source=data['source'],
                turn=reading.turn, count=reading.count, input=latest.isoformat() if latest is not None else None,
                incoming=incoming(seat.ship.runtime, seat.name, data['request']), config=config_key(seat),
                handoff=data.get('reserved'), handoff_digest=data.get('handoff_digest'))


def valid_binding(seat, data, reading, saved):
    return saved == binding(seat, data, reading)


def open_self_handoff(store, name, handoff):
    """An open order of the seat to itself that may still count: none an override voided (override_stop)."""
    from . import override_stop
    return ((handoff.kind, handoff.sender, handoff.to) == ('order', name, name) and store.is_open(handoff)
            and override_stop.counts(store.dir.parent.parent, name, handoff))


def open_handoff(runtime, data):
    if not data.get('reserved'):
        return False
    from . import override_stop
    store = post.Store(runtime)
    handoff = store.get(data['reserved'])
    return (digest(handoff.to_json()) == data.get('handoff_digest') and store.is_open(handoff)
            and override_stop.counts(runtime, handoff.sender, handoff))


def attest_manual(seat, handoff_ref):
    """Record the seat's declaration for a person choosing an explicit fresh start."""
    runtime, name = seat.ship.runtime, seat.name
    with post.admission(runtime, name):
        launch = launch_key(seat)
        if launch is None or not live_identity(seat, launch):
            raise ShipError('current live launch identity not proved')
        store = post.Store(runtime)
        handoff = store.get(handoff_ref)
        if not open_self_handoff(store, name, handoff):
            raise ShipError("manual readiness needs the seat's own open self-addressed handoff order")
        if launch_key(seat) != launch:
            raise ShipError('launch changed during manual readiness attestation')
        data = load(runtime, name) or new()
        data['manual_attestation'] = dict(launch=launch, handoff=handoff.id,
                                          digest=digest(handoff.to_json()), at=post.now().isoformat())
        save(runtime, name, data)
    return f'{name}: {_manual_label(handoff)}'


def _manual_label(handoff):
    return f'{MANUAL}attested with {handoff.short}. Choose an idle break.'


def manual_status(seat, data):
    saved = data.get('manual_attestation')
    if not saved:
        return None
    runtime, name = seat.ship.runtime, seat.name
    store = post.Store(runtime)
    try:
        launch = launch_key(seat)
        if launch != saved['launch'] or not live_identity(seat, launch):
            return None
        handoff = store.get(saved['handoff'])
        if (digest(handoff.to_json()) == saved['digest'] and open_self_handoff(store, name, handoff)
                and launch_key(seat) == launch):
            return _manual_label(handoff)
    except (OSError, ShipError):
        return None
    return None


# fresh-ready on its systems seat's request, which the ship counts by its own start (requested_start), never by an arm.
SYSTEMS_CUSTOM = ('request {request} is not in the ship\'s form for a refresh request, so its handoff {handoff} cannot '
                  'be counted; nothing was armed and no report was added. {issuer} asks again with qd refresh {seat} '
                  '--request-text: the subject "{subject}", answered by the three-line report to ship')
SYSTEMS_BEFORE = ('request {request} is its systems seat\'s request: report on it to ship, in this turn, with the three '
                  'lines Handoff, Protected work and Handed on; fresh-ready arms nothing and adds no report')
SYSTEMS_OPEN = ('request {request} has its report {report} to ship; the ship reads that answer at the exact end of '
                'this turn and starts it only if it counts; fresh-ready arms nothing and adds no second report')
SYSTEMS_REFUSED = ('request {request}: its answer does not count ({why}); fresh-ready arms nothing and adds no report')
SYSTEMS_ORDINARY = ('request {request} is answered by its report {report} to ship; the ship decides it at its break by '
                    'its own start, as it does every request from its systems seat; fresh-ready arms nothing and adds no '
                    'second report')
SYSTEMS_ENDED = ('request {request} is answered by its report {report} to ship, and that answer counts: the ship starts it '
                 'at its break when every check holds, or qd fresh {seat} does; fresh-ready arms nothing and adds no '
                 'second report')
SYSTEMS_DISPLACED = ('request {request} is its systems seat\'s request in place of a lapsed reservation; the ship decides '
                     'it by its own start; fresh-ready arms nothing and adds no report')
REPORT_EARLY = 'its report on its request precedes its handoff'
CUSTOM_WORD = 'its request is not in the ship\'s form for a refresh request'


def _systems_ready(seat, data, request_ref, handoff_ref) -> str | None:
    """fresh-ready's words for a crew seat's own open handoff on a request from its systems seat, or None for every
    other pair (the ordinary refusal stands). Machine evidence alone decides it: the command names the request and the
    handoff; the request is an order to the seat, not a reply, from a seat the ship file names systems, and is not this
    journal's own; the handoff is the seat's open order to itself replying to it. Only that request's own subject and
    words are compared, exactly, with the ship's one form (handoff_refresh.SUBJECT and request_text). Another form is
    refused, and its issuer is told once (_break, outcome 'custom', break_alert). The ship's form is never armed here and
    no report is added: the ship counts it by its own start, and the words say where the seat stands, before its report
    or after it, in its open turn or after that turn has ended. The caller holds the seat's post; what this changes it
    saves itself, and a commit whose save fails is a terminal refusal (requested_start.commit)."""
    from . import handoff_refresh
    if seat.session.human or seat.spec.role == 'hand':
        return None
    store = post.Store(seat.ship.runtime)
    try:
        request, handoff = store.get(request_ref), store.get(handoff_ref)
        own = decode(data['request']).id if data.get('request') else None
    except ShipError:
        return None
    spec = seat.ship.seats.get(request.sender)
    if ((request.id == own and own != data.get('displaced')) or request.kind != 'order' or request.to != seat.name
            or request.re is not None
            or spec is None or spec.role != 'systems' or spec.name == seat.name or handoff.re != request.id
            or handoff.at < request.at or not open_self_handoff(store, seat.name, handoff)):
        return None
    words = dict(request=request.id, handoff=handoff.id, seat=seat.name, issuer=request.sender,
                 subject=handoff_refresh.SUBJECT)
    if ((request.subject, request.body, request.due, request.speed)
            != (handoff_refresh.SUBJECT, handoff_refresh.request_text(False), None, None)):
        _break(data, request=request.id, handoff=handoff.id, report=None, outcome='custom', word=CUSTOM_WORD,
               issuer=request.sender)
        save(seat.ship.runtime, seat.name, data)
        return SYSTEMS_CUSTOM.format(**words)
    answers = [reply for reply in store.replies(request) if (reply.kind, reply.sender) == ('report', seat.name)]
    to_ship = [reply for reply in answers if reply.to == post.SHIP]
    reports = [reply for reply in to_ship if reply.at >= handoff.at]
    if not answers:
        return SYSTEMS_BEFORE.format(**words)  # no report of any kind yet: the one place a report is asked for
    from . import requested_start
    if not to_ship:  # answered, but not to ship: refused, and never asked for a second report
        words['report'] = answers[-1].id
        return SYSTEMS_REFUSED.format(why=requested_start.WRONG_DESTINATION, **words)
    if not reports:  # to ship, but before its handoff: its timing, not its destination
        words['report'] = to_ship[-1].id
        return SYSTEMS_REFUSED.format(why=REPORT_EARLY, **words)
    words['report'] = reports[-1].id
    try:
        record, reading, _ = current(seat)
    except (OSError, ShipError):
        return SYSTEMS_OPEN.format(**words)  # its turn cannot be read: no claim that it counts
    if reading is None or not reading.complete or reading.state is None or reading.state.turn_open is not False:
        return SYSTEMS_OPEN.format(**words)  # before the exact end of its turn nothing counts yet, either way
    if requested_start.request(seat, store) != request:
        return SYSTEMS_REFUSED.format(why='it is not its systems seat\'s newest request to this launch', **words)
    _, answered, why = requested_start.proof(seat, store, request, record, reading)
    if why is None and answered.id != handoff.id:
        why = requested_start.NOT_FILED
    if why is not None:
        return SYSTEMS_REFUSED.format(why=why, **words)  # a missing, unclean, doubled or stale answer: never ready words
    state, why = requested_start.commit(seat, store, data, request, handoff)  # one decision: saved, or refused
    if state == 'refused':
        return SYSTEMS_REFUSED.format(why=why, **words)
    return (SYSTEMS_ENDED if state == 'committed' else SYSTEMS_ORDINARY).format(**words)


def prepare_ready(seat, request_ref, handoff_ref):
    """The explicit seat command publishes its own ordinary attestation; never arms by prose. On its systems seat's
    request it arms nothing and says where it stands (_systems_ready)."""
    runtime = seat.ship.runtime
    with post.admission(runtime, seat.name):
        data = load(runtime, seat.name)
        if data is not None and not data.get('disabled') and seat.spec.fresh_after_compactions:
            if (systems := _systems_ready(seat, data, request_ref, handoff_ref)) is not None:
                raise ShipError(systems)  # whatever it changed it saved itself; a failed commit is never saved again
        if data is None or not data.get('request') or data.get('disabled') or not seat.spec.fresh_after_compactions:
            raise ShipError('no enabled compaction threshold request')
        if not live_identity(seat):
            raise ShipError('current live launch identity not proved')
        record, reading, launched = current(seat)
        observe(seat, data, record, reading, launched)
        if data['count'] < seat.spec.fresh_after_compactions:
            raise ShipError('current conversation is below its compaction threshold')
        store = post.Store(runtime)
        request, handoff = store.get(request_ref), store.get(handoff_ref)
        if request.id == data.get('displaced'):
            raise ShipError(SYSTEMS_DISPLACED.format(request=request.id))  # never an attestation report on it
        if (request.to_json() != data['request'] or handoff.id != data.get('reserved')
                or digest(handoff.to_json()) != data.get('handoff_digest') or handoff.id in data['used']
                or not open_self_handoff(store, seat.name, handoff)):
            raise ShipError('readiness needs the current reserved open self-handoff and request')
        if reading.state.turn_open is not True or not reading.turn:
            # The seat attests inside the turn it promises to end. Its tool state is not asked here.
            data['reason'] = 'readiness needs the seat\'s own open recorded turn; run fresh-ready inside it'
            save(runtime, seat.name, data)
            raise ShipError(data['reason'])
        bound = binding(seat, data, reading)
        intent = data.get('attestation')
        if intent is not None and intent['binding'] != bound:
            release(data, 'attestation stale; prepare a new handoff and renew readiness')
            save(runtime, seat.name, data)
            raise ShipError(data['reason'])
        if intent is None:
            report = store.prepare('report', seat.name, request.sender,
                                   ATTESTATION_BODY.format(request=request.id, handoff=handoff.id), re=request.id)
            intent = dict(revision=secrets.token_hex(16), binding=bound, report=report.to_json())
            data['attestation'] = intent
            data['intents'].append(report.to_json())
            data['reason'] = 'attestation report prepared; readiness control unconfirmed'
            save(runtime, seat.name, data)
        report = publish(runtime, intent['report'], name=seat.name, data=data)
        return dict(revision=intent['revision'], report=report.id, binding=bound)


ARM_UNCERTAINTIES = ('task notification queue unresolved', 'input queued', 'recovery held', 'composer unreadable',
                     'working state unknown', 'composer not empty', 'screen shows queued input', 'screen unknown',
                     'screen interrupted', 'program starting')


# The arm words that say only that the screen could not be read, never what it shows. A readiness refused on one of
# them, within its own delivery hold, waits (_waits) for a later pass whose screen reads at rest (rearm_waiting).
TRANSIENT = ('composer unreadable', 'working state unknown', 'screen unknown')
BUSY = 'screen shows work'  # legible, but not at rest: a waiting readiness is not armed on it, and waits on
SETTLING = (*TRANSIENT, BUSY)
WAITING = ('readiness waits for its screen to read at rest ({word}); the ship arms it on the first pass that reads it '
           'so and starts it there when every check holds, before any held delivery, until {until}')
UNSETTLED = 'screen not proved at rest ({word}); automatic fresh held'


def settling(screen, *, rested=False) -> str | None:
    """Which SETTLING word a screen gives, or None where it reads legible and at rest (or not at all on that account:
    an interruption, a start, a box or a queue is another hold, decided by its own words). RESTED says the record
    itself proves rest (record_rest): an unmeasured working sign then says nothing against it and gives no word; the
    sign stays unknown, and a screen that shows work, or cannot be read at all, still gives its word."""
    if screen is None:
        return TRANSIENT[0]
    if screen.working is None and not rested:
        return TRANSIENT[1]
    if screen.unknown:
        return TRANSIENT[2]
    if screen.interruption or screen.starting:
        return None
    return BUSY if screen.working is True else None


def record_rest(reading) -> bool:
    """The record's own positive proof of rest, with no reading of the screen: a complete reading whose turn is closed
    by its timed completion of the last input, with nothing queued and no queue doubt, no call open or unknown, and no
    input or error hold (idle.check, on the record alone). Only this lets a working sign the screen does not measure
    stand beside rest; where the record cannot prove it, the unknown stays unknown."""
    from . import idle
    state = getattr(reading, 'state', None)
    return bool(getattr(reading, 'complete', False)) and state is not None and idle.check(state) is None


def wait_hold(seat, data):
    """The delivery hold a readiness may wait within, as read now (delivery_hold.in_force), or None: holding, not taken,
    owned by this journal for exactly its threshold request and its reserved handoff. While it stands the seat's
    ordinary deliveries wait too; an unreadable hold, or any other, holds no wait."""
    from . import delivery_hold
    request = _request(seat.name, data)
    if request is None or not data.get('reserved'):
        return None
    try:
        hold = delivery_hold.in_force(seat.ship.runtime, post.Store(seat.ship.runtime), seat.name)
    except (ShipError, OSError):
        return None
    if (not isinstance(hold, dict) or hold.get('owner') != 'compaction' or hold.get('state') != 'holding'
            or (hold.get('request'), hold.get('handoff')) != (request.id, data['reserved'])
            or _moment(hold.get('until')) is None):
        return None
    return hold


def _moment(text):
    """An aware moment from its ISO text, or None."""
    from datetime import datetime
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else None


def _deadline(intent):
    """The one deadline of a readiness's wait: its hold's, as read at its first wait, never moved after (wait_until)."""
    return _moment(intent.get('wait_until')) if isinstance(intent, dict) else None


def _waits(seat, data, intent, word) -> bool:
    """Keep INTENT unarmed and waiting on WORD in place of a refusal: only a crew seat's, only on a SETTLING word, only
    within its own hold (wait_hold), and only before the deadline its first wait read from that hold, which a changed
    or later hold never moves. No wake is recorded and nothing is refused; the reason says what waits and until when.
    True where it waits; otherwise nothing changes here."""
    if seat.session.human or word not in SETTLING:
        return False
    hold = wait_hold(seat, data)
    if hold is None:
        return False
    intent.setdefault('wait_until', hold['until'])
    deadline = _deadline(intent)
    if deadline is None or post.now() >= deadline:
        return False
    intent.pop('refused', None)
    intent['waiting'] = dict(word=word, until=intent['wait_until'])
    data['reason'] = WAITING.format(word=word, until=intent['wait_until'])
    return True


# -- why a readiness waits: one diagnostic line per wait decision ---------------------------------------------------
# Every wait of a readiness (the first arm, explicit or clearance; the waiting rearm, a busy screen included; and the
# first gate's return to waiting) writes one 'readiness-wait' line to the service's log, made from that very
# decision's own readings: no new read, capture or proof, and no counted check the decision did not make itself. Fixed
# fields only, each bounded and validated, with 'unknown' where a value cannot be named and 'not-evaluated' where the
# decision never asked; never a screen's, record's or message's content, an exception's text or a new id. Exactly one
# line per saved wait decision, each written only once that decision is saved: two identical waits are two lines. A
# line that cannot be made or written changes nothing, and nothing kept for it can change a decision.

WAIT_EVENT = 'readiness-wait'
WAIT_ROUTES = ('arm-explicit', 'arm-clearance', 'rearm', 'gate')
WAIT_LIFTS = ('lifted', 'not-lifted', 'not-evaluated')
RECORD_DIMENSIONS = frozenset({'record', 'turn-unknown', 'turn-open', 'queue-unknown', 'queue-pending',
                               'queue-unrecorded', 'input-unknown', 'tools-unknown', 'tools-pending', 'completion',
                               'error-unmeasured'})
WITNESSES = {'record': 'record', 'record and screen': 'record-and-screen', 'record and its own word': 'record-and-word'}
WINDOW_LIMIT = 10000
# The measured condition of the plain crew composer that declined this capture, as its reader decided it (the
# reader's own CREW_180_CHECKS), or 'record-rest' where its resting layout matched and the record did not prove rest
# (door.Door._crew_composer). Present only where the decision's own capture named one.
COMPOSER_CHECKS = ('size', 'status-row', 'right-field', 'placeholder', 'widths', 'activity', 'clock', 'gap',
                   'record-rest')


def _release(launched) -> str:
    version = getattr(launched, 'version', None) if launched is not None else None
    if launched is None:
        return 'not-evaluated'
    return version if isinstance(version, str) and re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}', version) else 'unknown'


def _capture_fields(door, screen, launched) -> dict:
    """The capture's outcome and the bound window, from the decision's own door: read, busy, failed or absent; the
    window's width and height where its pane is the launch's own, 'unbound' where it is another's."""
    if door is None:
        return dict(capture='not-evaluated', width='not-evaluated', height='not-evaluated')
    if screen is not None:
        outcome = 'read'
    else:
        outcome = ('busy' if getattr(door, 'capture_busy', False) is True
                   else 'failed' if getattr(door, 'capture_failed', False) is True else 'absent')
    pane = getattr(door, 'captured_pane', None)
    if pane is None or launched is None:
        return dict(capture=outcome, width='unknown', height='unknown')
    if (getattr(pane, 'id', None), getattr(pane, 'pid', None)) != (launched.pane, launched.pid):
        return dict(capture=outcome, width='unbound', height='unbound')
    size = [getattr(pane, name, None) for name in ('width', 'height')]
    width, height = (value if type(value) is int and 0 < value <= WINDOW_LIMIT else 'unknown' for value in size)
    return dict(capture=outcome, width=width, height=height)


def _composer_field(door, screen, launched) -> dict:
    """{'composer': word} where the decision's own door named the crew composer's failed condition on the very capture
    this decision read, for the launch it read it on; {} everywhere else (no crew composer reader, a reading, another
    hold, another capture or launch). Never raises."""
    try:
        if door is None or screen is None or launched is None:
            return {}
        check, frame = getattr(door, 'composer_check', None), getattr(door, 'last_frame', None)
        if (type(check) is not tuple or len(check) != 2 or check[0] not in COMPOSER_CHECKS
                or type(frame) is not tuple or len(frame) != 2 or frame[1] is not screen
                or check[1] != (launched.pane, launched.pid, launched.at, launched.version)):
            return {}
        return dict(composer=check[0])
    except Exception:
        return {}


def _record_dimension(reading) -> str:
    """The record's own rest, as record_rest decides it: the first dimension that holds (idle.check on the state alone,
    no seat and no read), else 'incomplete' for a reading not complete, else 'rest'; 'unknown' without a state."""
    from . import idle
    state = getattr(reading, 'state', None) if reading is not None else None
    if state is None:
        return 'unknown'
    hold = idle.check(state)
    if hold is not None:
        return hold.dimension if hold.dimension in RECORD_DIMENSIONS else 'other'
    return 'rest' if getattr(reading, 'complete', False) else 'incomplete'


def _wait_fields(seat, route, word, *, launched=None, reading=None, door=None, screen=None, lift='not-evaluated',
                 witness='not-evaluated') -> dict:
    """One wait decision's fixed fields: its route, the program and its release, the bound window, the capture's
    outcome, the arm or wait word, the counted waiting-input lift, the record's rest, at the gate alone, the idle
    proof's witness (the gate's own, distinct from the record's rest) and, only where its capture named one, the crew
    composer's failed condition (_composer_field)."""
    program = getattr(seat.spec, 'harness', None)
    return dict(seat=seat.name, route=route if route in WAIT_ROUTES else 'unknown',
                program=program if isinstance(program, str) and re.fullmatch(r'[a-z]{1,16}', program) else 'unknown',
                release=_release(launched), **_capture_fields(door, screen, launched),
                word=word if word in SETTLING else 'other', lift=lift if lift in WAIT_LIFTS else 'unknown',
                record=_record_dimension(reading),
                witness=witness if witness == 'not-evaluated' else WITNESSES.get(witness, 'unknown'),
                **_composer_field(door, screen, launched))


def _emit_wait(seat, fields) -> None:
    """Write one saved wait decision's line; nothing that fails here holds."""
    try:
        from .servicectl import append_log
        append_log(seat.ship.runtime, WAIT_EVENT, **fields)
    except Exception:
        pass


def _note_wait(seat, route, word, notes=None, **evidence) -> None:
    """The wait decision's line: made now from its own readings, written now, or kept in NOTES for its caller to write
    once the decision is saved. A failure to make it changes nothing."""
    try:
        fields = _wait_fields(seat, route, word, **evidence)
    except Exception:
        return
    if notes is None:
        _emit_wait(seat, fields)
        return
    try:
        notes.append(fields)
    except Exception:
        pass


def _at_rest(reading, screen) -> bool:
    """The record's turn ended and the screen legible and idle, or, where the record itself proves rest (record_rest),
    a screen that shows no work and only leaves its working sign unmeasured: the only readings a waiting readiness is
    armed on, so that the gate can take it on the same pass."""
    return (reading.state is not None and reading.state.turn_open is False
            and settling(screen, rested=record_rest(reading)) is None)


def _readiness_screen(door, state, data):
    """Keep only this reading's refusal for the owner's existing save, without re-reading or locking."""
    from . import idle

    def observe(event, **fields):
        if event == idle.CENSUS_REFUSED:
            data['census'] = fields

    data.pop('census', None)
    return idle.refresh_screen(door, state, observe=observe)


def rearm_waiting(seat, data, record, reading, *, launched=None, notes=None) -> None:
    """A readiness kept waiting (_waits), decided again on this pass under the seat's post, before the tick's gate.
    Its binding was checked just before (the tick releases a stale one) and is checked again here. On one screen
    reading: an arm word other than a SETTLING one refuses it once, as its first arm would have; a screen that still
    cannot be read, or reads legible but not at rest, keeps it waiting within its hold and deadline, with no notice;
    one at rest after its turn's end arms it, so that the gate takes it on this same pass. Its hold gone or its
    deadline passed refuses it once in its last word. A refusal keeps the explicit attestation's word on it and
    withdraws a clearance (withdraw_clearance). Nothing here starts, stops or types into the seat."""
    from .door import Door
    intent = data.get('attestation')
    if (seat.session.human or not isinstance(intent, dict) or not isinstance(intent.get('waiting'), dict)
            or data.get('ready') or data.get('transition')):
        return
    if not valid_binding(seat, data, reading, intent['binding']):
        return  # stale: the tick's own release decides it, never a wait
    data.pop('census', None)
    word = intent['waiting'].get('word')
    uncertain = word if word in TRANSIENT else GATE_WORD
    if _within(seat, data, intent):
        door = Door(seat)
        screen = _readiness_screen(door, reading.state, data)
        found, lift = _arm_reading(seat, data, record, reading, screen)
        # The hold and the deadline again at the decision itself, after the reading: a pass that began inside the
        # wait but proved rest only after its deadline, or after its hold ended, arms nothing and is refused below.
        if found is None and _at_rest(reading, screen) and _within(seat, data, intent):
            _arm_commit(seat, data, intent, intent['binding'])
            return  # armed on this pass's own reading: the gate below takes it now
        if found is None:
            found = settling(screen, rested=record_rest(reading)) or BUSY  # not at rest, or its turn not ended: waits
        if _waits(seat, data, intent, found):
            _note_wait(seat, 'rearm', found, notes, launched=launched, reading=reading, door=door, screen=screen,
                       lift=lift)
            return
        if found not in SETTLING or found in TRANSIENT:
            uncertain = found  # another arm word, or its hold or deadline ended on this very reading
    _refuse_waiting(seat, data, intent, uncertain)


def _within(seat, data, intent) -> bool:
    """The wait still stands as read now: its own hold in force (wait_hold) and the deadline its first wait read not
    yet reached. An armed start is never bounded by it."""
    deadline = _deadline(intent)
    return wait_hold(seat, data) is not None and deadline is not None and post.now() < deadline


def _refuse_waiting(seat, data, intent, word) -> None:
    """End a wait as its first arm would have ended: refused once, in WORD (break_alert tells its requester)."""
    intent.pop('waiting', None)
    if intent.get('form') == 'clearance':
        withdraw_clearance(seat, data, word)
        data['reason'] = f'readiness refused: {word}'
        return
    request = _request(seat.name, data)
    intent['refused'] = data['reason'] = f'readiness refused: {word}'
    if request is not None:
        _break(data, request=request.id, handoff=data.get('reserved'), report=decode(intent['report']).id,
               outcome='refused', word=word, issuer=post.SHIP)


def wait_again(seat, data, reason) -> bool:
    """A clearance arm whose first gate found only its screen not at rest (UNSETTLED, before any use is saved or notice
    sent) waits again within its hold and deadline (_waits), unarmed, instead of being withdrawn; True where it does.
    Any other reason, the explicit route (whose arm stands and is gated again on the next pass), or a wait whose hold or
    deadline is gone keeps the existing decision."""
    intent = data.get('attestation')
    if not isinstance(intent, dict) or intent.get('form') != 'clearance' or not isinstance(reason, str):
        return False
    word = next((word for word in SETTLING if reason == UNSETTLED.format(word=word)), None)
    if word is None or not _waits(seat, data, intent, word):
        return False
    data['ready'] = None
    for key in ('manual', 'manual_revision', 'witness'):
        data.pop(key, None)
    return True


def readiness_hold(data) -> str:
    """What a standing readiness or attestation means for another start of the seat, in fixed words: armed, waiting
    for its screen (and until when), refused, or attested and not yet armed; never a bare 'ready'. Nothing read from
    the journal is quoted unless it is one of the fixed words or the reserved handoff's id."""
    handoff = data.get('reserved')
    on = (f' on handoff {handoff}' if isinstance(handoff, str) and re.fullmatch(r'ord-[A-Za-z0-9-]{1,80}', handoff)
          else '')
    if data.get('ready') is not None:
        held = ''
        if isinstance(data.get('manual'), str) and data['manual'].startswith(GATE_UNKNOWN):
            # The gate's standing hold, in its fixed words: an armed start is never 'ready' while its gate holds it.
            held = (' and held at its gate, because neither its record nor its screen proves its tools at rest '
                    '(execution unknown); a manual fresh start decides that unknown by its own checks')
        elif data.get('reason') in FIXED_WORDS or data.get('reason') in {UNSETTLED.format(word=word)
                                                                          for word in SETTLING}:
            held = f' and held at its gate ({data["reason"]})'
        return (f'a compaction fresh start of it{on} is armed{held}; the ship starts it on the first pass on which '
                'its checks hold nothing')
    intent = data.get('attestation') if isinstance(data.get('attestation'), dict) else {}
    waiting = intent.get('waiting')
    if isinstance(waiting, dict):
        word = waiting.get('word')
        read = f' ({word})' if word in SETTLING else ''
        deadline = _deadline(intent)
        if deadline is not None and post.now() >= deadline:
            return (f'a compaction readiness of it{on} waited for its screen to read at rest{read} until '
                    f'{deadline.isoformat()} and was not armed, so nothing starts it by itself; the seat renews it '
                    'with qd fresh-ready on a current handoff')
        until = f', until {deadline.isoformat()}' if deadline is not None else ''
        return (f'a compaction fresh start of it{on} waits for its screen to read at rest{read}; the ship starts it '
                f'on the first pass that reads it so, before any held delivery{until}')
    refused = intent.get('refused')
    if isinstance(refused, str):
        word = refused.removeprefix('readiness refused: ')
        word = word if word in ARM_UNCERTAINTIES else GATE_WORD
        return (f'its compaction readiness{on} was refused ({word}), so nothing starts it by itself; the seat renews '
                'it with qd fresh-ready on a current handoff')
    return f'a compaction readiness of it{on} is attested and not yet armed; its own arming request decides it'


def _posting_turn(seat, record, reading, request=None, handoff_at=None):
    """The posting turn as the delivery hold's publication records it (delivery_hold.open_turn), read now; REQUEST
    and HANDOFF_AT are the handoff's, so the turn is named by the same rule (delivery_hold.turn_identity)."""
    from . import delivery_hold
    info = record.stat()
    return dict(record=str(record), file=[info.st_dev, info.st_ino], conversation=reading.conversation,
                turn=delivery_hold.turn_identity(seat, record, reading, request, handoff_at),
                input_at=reading.state.last_input_at.isoformat(), start=seat.launched().start)


def _counted_turn(seat, data, record, reading):
    """Under post admission, only the crew reply the carriage proves, still reserved in this attested turn."""
    from . import delivery_hold, handoff_refresh

    if seat.session.human or not data.get('reserved') or not reading.turn or not reading.state.last_input_at:
        return False
    runtime = seat.ship.runtime
    try:
        store = post.Store(runtime)
        chosen = seat._carry_selection(store, post.Attempts(runtime))
        roots = chosen.selection.roots
        reply = current_reply(seat, store, roots, chosen.refused).handoff
        if (reply is None or reply != seat._newest_self_order(roots, chosen.refused)
                or not handoff_refresh.threshold_reserves(seat, store.get(reply.re), reply, data)):
            return False
        evidence = delivery_hold.publication(delivery_hold.load(runtime, seat.name), reply.id)
        return (evidence is not None and reading.state.last_input_at <= reply.at
                and evidence.get('turn') == _posting_turn(seat, record, reading, store.get(reply.re), reply.at))
    except (ShipError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def arm_uncertainty(state, recovery_held, screen, *, ignore_waiting=False, rested=False):
    """The first reason readiness cannot arm, in fixed words (ARM_UNCERTAINTIES), or None. RESTED (record_rest): the
    record proves rest itself, so a working sign the screen leaves unmeasured is not a reason; every other is."""
    if not ignore_waiting and state.queue_error:
        return ARM_UNCERTAINTIES[0]
    for reason, found in zip(ARM_UNCERTAINTIES[1:], (
            lambda: not ignore_waiting and state.queued, lambda: recovery_held, lambda: screen is None,
            lambda: screen.working is None and not rested, lambda: not ignore_waiting and screen.box != '',
            lambda: not ignore_waiting and screen.queued, lambda: screen.unknown, lambda: screen.interruption,
            lambda: screen.starting)):
        if found():
            return reason
    return None


def arm(seat, revision, report, binding):
    report_ref, bound = report, binding
    runtime = seat.ship.runtime
    with post.admission(runtime, seat.name):
        data = load(runtime, seat.name)
        if not data or not seat.spec.fresh_after_compactions:
            raise ShipError('compaction readiness disabled or unknown')
        if not live_identity(seat):
            raise ShipError('current live launch identity not proved')
        record, reading, launched = current(seat)
        observe(seat, data, record, reading, launched)
        intent = data.get('attestation')
        if (not intent or intent['revision'] != revision or intent['binding'] != bound
                or not valid_binding(seat, data, reading, bound)
                or not open_handoff(runtime, data)
                or post.Store(runtime).get(report_ref).to_json() != intent['report']):
            raise ShipError('readiness control is stale or does not name the exact seat attestation')
        trace = {}
        uncertain = _arm_locked(seat, data, record, reading, intent, bound, trace=trace)
        if uncertain is not None and _waits(seat, data, intent, uncertain):
            save(runtime, seat.name, data)
            _note_wait(seat, 'arm-explicit', uncertain, launched=launched, reading=reading, **trace)
            return data['reason']  # never 'refused:': the ship arms and starts it on a later pass (rearm_waiting)
        if uncertain is not None:
            if not seat.session.human:
                _break(data, request=decode(data['request']).id, handoff=data.get('reserved'),
                       report=decode(intent['report']).id, outcome='refused', word=uncertain, issuer=post.SHIP)
            save(runtime, seat.name, data)
            # The fixed class, then the word itself, so the request's answer keeps what refused it.
            raise ShipError(f'readiness cannot arm with queue/composer/recovery uncertainty: {uncertain}')
        save(runtime, seat.name, data)
        return data['reason']


def _arm_locked(seat, data, record, reading, intent, bound, *, trace=None):
    """The one arming decision, for the explicit attestation and the clearance alike, under the seat's post: the
    waiting-input lift only where _counted_turn proves this turn, then arm_uncertainty. The word that refused it, kept
    against this exact attestation (which stays unarmed), or None once armed. TRACE, where given, receives that
    decision's own door, screen and lift, for its wait line alone."""
    from .door import Door
    door = Door(seat)
    screen = _readiness_screen(door, reading.state, data)
    uncertain, lift = _arm_reading(seat, data, record, reading, screen)
    if trace is not None:
        try:
            trace.update(door=door, screen=screen, lift=lift)
        except Exception:
            pass  # the wait line's bookkeeping never touches the decision
    if uncertain is not None:
        # Kept against this exact attestation, which stays unarmed, in place of the provisional reason.
        intent.pop('waiting', None)
        intent['refused'] = data['reason'] = f'readiness refused: {uncertain}'
        return uncertain
    _arm_commit(seat, data, intent, bound)
    return None


def _arm_word(seat, data, record, reading, screen):
    """_arm_locked's decision alone, on SCREEN, changing nothing: the word that refuses the arm, or None."""
    return _arm_reading(seat, data, record, reading, screen)[0]


def _arm_reading(seat, data, record, reading, screen):
    """_arm_word's decision and, beside it, its counted waiting-input lift as it decided it: 'lifted', 'not-lifted',
    or 'not-evaluated' where nothing waited and the counted check was never made."""
    from . import recovery
    state = reading.state
    # The tool state is not asked here: the gate reads it once, after the turn has ended.
    waiting = state.queue_error or state.queued or screen is not None and (screen.box != '' or screen.queued)
    ignore = bool(waiting) and _counted_turn(seat, data, record, reading)
    lift = 'lifted' if ignore else 'not-lifted' if waiting else 'not-evaluated'
    word = arm_uncertainty(state, recovery.held(seat), screen, ignore_waiting=ignore, rested=record_rest(reading))
    return word, lift


def _arm_commit(seat, data, intent, bound):
    """_arm_locked's arm, once its word is None: the attestation armed on BOUND."""
    intent.pop('refused', None)
    intent.pop('waiting', None)
    told = data.get('break') if isinstance(data.get('break'), dict) else {}
    if told.get('outcome') == 'refused' and told.get('report') == decode(intent['report']).id:
        data.pop('break', None)  # the same attestation armed after all: its refusal no longer stands to be told
    if data.get('ready') != bound or data.get('manual_revision') != intent['revision']:
        # A standing alert survives handoff publication. Only this turn's gate can offer the new arm.
        data.pop('manual', None)
        data.pop('manual_revision', None)
    data['ready'] = bound
    data['reason'] = 'manual-only readiness' if seat.session.human else 'ready; waiting for exact turn completion'


def _break(data, *, request, handoff, report, outcome, word, issuer):
    """The fallback's one standing record in this journal: what the requester is told, once (break_alert). A new
    record replaces it, and the alarm journal's key keeps each one told only once, across a restart too."""
    data['break'] = dict(request=request, handoff=handoff, report=report, outcome=outcome, word=word, issuer=issuer)


def posted_in_last_turn(state, handoff_at, report_at) -> bool:
    """The exact posting turn, from the record alone: its turn has ended, and its last completed turn is timed with
    started <= input <= handoff <= report <= ended, no allowance: the shape the counted act's own stale check takes."""
    last = state.completed_turns[-1] if state.completed_turns else None
    given = state.last_input_at
    return bool(state.turn_open is False and last is not None and last.timed and last.started is not None
                and last.ended is not None and given is not None
                and last.started <= given <= handoff_at <= report_at <= last.ended)


def _clean_reports(store, name, request, handoff, clean):
    """The seat's own reports to ship on REQUEST, filed at or after HANDOFF, that CLEAN reads as a clearance of that
    exact handoff (its full or short id); and how many reports it filed there in all."""
    reports = [reply for reply in store.replies(request) if reply.kind == 'report'
               and (reply.sender, reply.to, reply.re) == (name, post.SHIP, request.id) and reply.at >= handoff.at]
    return [report for report in reports if clean(report) in (handoff.id, handoff.short)], len(reports)


POSTING_UNPROVED = 'its handoff and clearance are not proved posted from this turn'
DUPLICATE = 'more than one report on its request'


def _posted_from_turn(seat, handoff, report, record, reading) -> bool:
    """The exact posting identity, whatever is queued: the delivery hold's publication of this handoff, with this very
    clearance recorded against it (its digest) and this posting turn (_posting_turn)."""
    from . import delivery_hold
    try:
        evidence = delivery_hold.publication(delivery_hold.load(seat.ship.runtime, seat.name), handoff.id)
        return (evidence is not None and evidence.get('clear_report') == delivery_hold.digest(report)
                and evidence.get('turn') == _posting_turn(seat, record, reading,
                                                          *delivery_hold.answered(seat.ship.runtime, handoff)))
    except (ShipError, OSError, ValueError, TypeError, AttributeError):
        return False


def later_turn(state, at) -> bool:
    """Whether the record proves a turn after AT, by the turns themselves and not only an input's time: a completed
    turn begun after it, or an open turn after a completed one that ended after it."""
    turns = state.completed_turns or ()
    if any(turn.started is not None and turn.started > at for turn in turns):
        return True
    last = turns[-1] if turns else None
    if state.turn_open is True and last is not None and last.ended is not None and last.ended >= at:
        return True
    return state.last_input_at is not None and state.last_input_at > at


def clearance_still_proved(seat, data, record, reading) -> str | None:
    """A clearance arm's own proofs again, whatever is queued: still exactly one clean clearance, the armed one, of
    the reserved handoff; both still in the last turn; and the handoff's recorded publication still names that very
    report and this posting turn. Its fixed words where any fails; CLEARANCE_STALE for a later turn."""
    request = _request(seat.name, data)
    intent = data.get('attestation') or {}
    try:
        store = post.Store(seat.ship.runtime)
        handoff = store.get(data['reserved'])
        report = decode(intent['report'])
    except (ShipError, KeyError, TypeError):
        return POSTING_UNPROVED
    if request is None:
        return GATE_WORD
    clean, filed = _clean_reports(store, seat.name, request, handoff, lambda report: clearance_handoff(report, request))
    if len(clean) != 1 or filed != 1:
        return DUPLICATE
    if clean[0] != report:
        return POSTING_UNPROVED
    if later_turn(reading.state, report.at) or not posted_in_last_turn(reading.state, handoff.at, report.at):
        return CLEARANCE_STALE
    if not _posted_from_turn(seat, handoff, report, record, reading):
        return POSTING_UNPROVED
    return None


def refused_then_stale(seat, data, reading, store) -> None:
    """A clearance decided and refused earlier, its reservation still that very handoff: once the record proves a later
    turn after its report, the handoff is stale, so it is released and its request retired, and the ship asks for a new
    one. A replacement reservation is never touched; the earlier wake is not repeated."""
    seen = data.get('clearance') if isinstance(data.get('clearance'), dict) else {}
    request = _request(seat.name, data)
    if (seat.spec.role == 'hand' or data.get('ready') or data.get('attestation') is not None or data.get('transition')
            or request is None or seen.get('request') != request.id or not data.get('reserved')
            or seen.get('handoff') != data['reserved'] or not seen.get('reports')):
        return
    try:
        report = store.get(seen['reports'][-1])
    except ShipError:
        return
    if reading.state is not None and later_turn(reading.state, report.at):
        release(data, 'its refused clearance went stale; the ship asks it for a new handoff')
        retire_request(seat, data)


ASKED_AGAIN_REASON = 'its Not ready was followed by a rest after a later turn; the ship asked again'


def rested_after(state, at) -> bool:
    """The record proves a rest after a turn begun after AT: its turn is closed, and its last completed turn, timed,
    began after AT and holds its last input. The turn in which the seat answered at AT is never that turn, and an open
    later turn is no rest (as fresh_handoff._rested_since reads a record-size request's 'Not ready')."""
    last = state.completed_turns[-1] if state is not None and state.completed_turns else None
    return bool(state is not None and state.turn_open is False and last is not None and last.timed
                and last.started is not None and last.ended is not None and last.started > at
                and state.last_input_at is not None and last.started <= state.last_input_at <= last.ended)


def renew_not_ready(seat, data, reading, store) -> bool:
    """A crew seat whose newest word on its own threshold request is 'Not ready': once its record proves a rest after
    a later turn (rested_after), that closed request is replaced, once, by a new one in the same form that says only it
    counts now (threshold, AGAIN), under the tick's own post admission and in the same save, so that one request stands
    at a time and the newest alone counts. A handoff reserved on the replaced request is released with it, and a reply
    to the replaced request never counts again: the journal owns the new request alone. Nothing is asked again where
    the journal holds anything that could start the seat or publish its messages (a readiness, an attestation, a
    transition, an error), where a systems seat's request displaced the ship's, where the seat's staged handoff
    (fresh_handoff) stands, or where that state cannot be read. Nor where another request for the seat's handoff stands
    (standing_request, the request it replaces aside), read before anything is released: its reason is kept and
    nothing is released or filed. Returns whether it asked again. The caller holds the seat's post and saves the
    journal."""
    from . import fresh_handoff
    from .handoff_refresh import NOT_READY
    if (seat.session.human or seat.spec.role == 'hand' or data.get('disabled') or data.get('ready')
            or data.get('attestation') is not None or data.get('transition') or data.get('error')):
        return False
    request = _request(seat.name, data)
    if request is None or request.id == data.get('displaced'):
        return False
    try:
        if fresh_handoff.active(seat.ship.runtime, seat.name):
            return False  # the staged handoff stays authoritative over the seat's next start
    except ShipError:
        return False
    words = [reply for reply in store.replies(request)
             if (reply.kind, reply.sender, reply.to) == ('report', seat.name, post.SHIP)]
    if not words or words[-1].body.strip() != NOT_READY:
        return False  # its newest word decides: a handoff reported after a 'Not ready' stands on its own routes
    if not rested_after(reading.state, words[-1].at):
        return False
    if (found := standing_request(store, seat, seat.launched(), data, state=reading.state,
                                  exclude=request.id)) is not None:
        data['reason'] = found[1]  # before any release: the reservation and the request stay as they are
        return False
    release(data, ASKED_AGAIN_REASON)
    data['request'] = None
    threshold(seat, data, again=True, reading=reading, exclude=request.id)
    return data.get('request') is not None


def retire_request(seat, data) -> None:
    """A clearance gone stale by a later turn or new work: its threshold request is retired (its id stays in
    protocol_requests, its handoff in used), so the next tick's threshold() asks for a new handoff, once per request.
    Where the retired request is the ship's own and still open in the store, its withdrawal is saved with it
    (_withdraw) and published by its id before any new request is prepared; a systems seat's request is never
    withdrawn by the ship."""
    request = _request(seat.name, data)
    if seat.session.human or seat.spec.role == 'hand' or request is None or data.get('transition'):
        return
    data['request'] = None
    data['reason'] = 'its clearance went stale; the ship asks it for a new handoff'
    _withdraw(seat, data, request)


def unreadable_clearance(seat, data, store) -> None:
    """The tick could not read the record. A clearance arm is withdrawn; a clearance the store and the delivery hold
    prove present, not yet decided, is decided: both told once, never retried once the record recovers. Nothing
    before a report changes. The caller holds the seat's post and saves the journal."""
    from . import delivery_hold
    if (seat.session.human or seat.spec.role == 'hand' or data.get('transition')
            or not seat.spec.fresh_after_compactions):
        return
    if (data.get('attestation') or {}).get('form') == 'clearance':
        withdraw_clearance(seat, data, RECORD_UNREADABLE)
        return
    if data.get('ready') or data.get('attestation') is not None:
        return
    request = _request(seat.name, data)
    if (request is None or not data.get('reserved') or data['reserved'] in data['used']
            or request.id == data.get('displaced')):
        return
    seen = data.get('clearance') if isinstance(data.get('clearance'), dict) else {}
    if seen.get('request') == request.id and seen.get('handoff') == data['reserved']:
        return
    try:
        handoff = store.get(data['reserved'])
        clean, filed = _clean_reports(store, seat.name, request, handoff, lambda report: clearance_handoff(report, request))
        evidence = delivery_hold.publication(delivery_hold.load(seat.ship.runtime, seat.name), handoff.id)
    except (ShipError, OSError):
        return
    if (len(clean) != 1 or filed != 1 or evidence is None
            or evidence.get('clear_report') != delivery_hold.digest(clean[0])):
        return  # no clearance is proved present: nothing is decided
    data['clearance'] = dict(request=request.id, handoff=handoff.id, reports=[clean[0].id])
    _break(data, request=request.id, handoff=handoff.id, report=clean[0].id, outcome='refused',
           word=RECORD_UNREADABLE, issuer=post.SHIP)


def clearance_arm(seat, data, record, reading, store, *, launched=None, notes=None) -> None:
    """A crew seat's exact two-line clearance on its own threshold request arms the same gate as fresh-ready.

    Only for its reserved, open, own, unused handoff, with no attestation already standing, decided once per request
    and handoff, and only once the posting turn has ended with handoff and report both in it (posted_in_last_turn); a
    turn the record cannot prove ended is decided too, never waited on. The report waits for that
    exact end and waives nothing: the decision is _arm_locked's, the explicit route's own, and from there the tick's
    gate (obstruction, the shared idle proof and its second witness, carried_handoff) decides as for any arm. A refusal,
    a stale or a doubled clearance is recorded for the requester's one wake (_break). The caller holds the seat's post.
    """
    if (seat.session.human or seat.spec.role == 'hand' or data.get('ready') or data.get('transition')
            or data.get('attestation') is not None):
        return
    request = _request(seat.name, data)
    if (request is None or not data.get('reserved') or data['reserved'] in data['used']
            or request.id == data.get('displaced')):  # its systems seat's request is counted by the ship's own start
        return
    try:
        handoff = store.get(data['reserved'])
    except ShipError:
        return
    if digest(handoff.to_json()) != data.get('handoff_digest') or not open_self_handoff(store, seat.name, handoff):
        return
    clean, filed = _clean_reports(store, seat.name, request, handoff, lambda report: clearance_handoff(report, request))
    if not clean:
        return
    seen = data.get('clearance') if isinstance(data.get('clearance'), dict) else {}
    if seen.get('request') == request.id and seen.get('handoff') == handoff.id:
        return  # one terminal decision per request and handoff: later reports or restarts never reopen it
    state = reading.state
    if state is not None and state.turn_open is True:
        # The record positively shows its posting turn open (reading.complete is that turn's own end, so it is never
        # true here): the clearance waits for its exact end. An unknown or unreadable turn is decided below, once.
        data['reason'] = 'clearance received; waiting for the exact end of its turn'
        return
    ids = sorted(report.id for report in clean)
    report = clean[-1]
    data['clearance'] = dict(request=request.id, handoff=handoff.id, reports=ids)
    common = dict(request=request.id, handoff=handoff.id, report=report.id, issuer=post.SHIP)
    if not reading.complete or state.turn_open is not False:
        data['reason'] = 'clearance received, but the end of its turn cannot be proved; not armed'
        _break(data, outcome='refused', word=TURN_UNPROVED, **common)
        return
    if len(clean) != 1 or filed != 1:
        data['reason'] = 'more than one report on its request; not armed'
        _break(data, outcome='duplicate', word=DUPLICATE, **common)
        return
    if not posted_in_last_turn(state, handoff.at, report.at):
        # A later turn: the clearance is stale. Its handoff is spent and the ship asks for a new one (retire_request).
        release(data, 'clearance not in its last turn; a new handoff is asked for')
        retire_request(seat, data)
        return
    if not _posted_from_turn(seat, handoff, report, record, reading):
        data['reason'] = f'{POSTING_UNPROVED}; not armed'
        _break(data, outcome='refused', word=POSTING_UNPROVED, **common)
        return
    bound = binding(seat, data, reading)
    intent = dict(revision=secrets.token_hex(16), binding=bound, report=report.to_json(), form='clearance')
    data['attestation'] = intent
    trace = {}
    uncertain = _arm_locked(seat, data, record, reading, intent, bound, trace=trace)
    if uncertain is not None and _waits(seat, data, intent, uncertain):
        _note_wait(seat, 'arm-clearance', uncertain, notes, launched=launched, reading=reading, **trace)
        return  # the screen could not be read at its turn's end: it waits within its hold (rearm_waiting)
    if uncertain is not None:
        # Nothing stands armed or attested on its words: the reservation and the clearance stay for the requester's
        # own explicit fresh start, as before this route; the refusal stays in the reason and the one wake.
        data['attestation'] = None
        _break(data, outcome='refused', word=fixed_word(uncertain), **common)


def manual_reading(seat, data):
    """What the tick names before the gate reads: a human-owned session; while readiness stands, the gate's own
    last 'execution unknown'; and a seat that has neither attested nor armed once the bound has run from its
    threshold request (law: nothing-waits-silently). The bound is the ship's alarm bound, alarms.ESCALATE_SECONDS."""
    from .alarms import ESCALATE_SECONDS
    if seat.session.human:
        return f'{MANUAL}human-owned session; choose an idle break'
    if data.get('ready'):
        kept = data.get('manual')
        return kept if isinstance(kept, str) and kept.startswith(GATE_UNKNOWN) else None
    if data.get('attestation') is not None or not data.get('request'):
        return None
    try:
        request = decode(data['request'])
        asked = request.at
    except ShipError:
        return None
    if (post.now() - asked).total_seconds() < ESCALATE_SECONDS:
        return None
    told = data.get('break') if isinstance(data.get('break'), dict) else {}
    if told.get('request') == request.id:
        # Its requester was told once already (break_alert): the status shows the reason, and the manual-fresh alert
        # does not wake anyone a second time. It attested or cleared; it is never called 'not attested'.
        return None
    return NOT_ATTESTED


QUEUE_HOLDS = ('queue-pending', 'queue-unknown', 'queue-unrecorded')


def counted_idle(seat, proved, record_hold):
    """(hold, witness) of the shared idle proof PROVED once a counted answer lifts only its waiting-input queue: the
    same execution state checked again without that one dimension. Its caller has proved the counted turn and reads a
    queue hold (QUEUE_HOLDS); RECORD_HOLD is the record's own hold that proof observed, or None."""
    from . import idle
    hold, witness = proved.hold, proved.witness
    if idle.unlifted_queue_error(proved.state):
        # Not waiting input: no counted lift clears it, and its queue hold stands as the reading gave it.
        if hold.dimension != 'queue-unknown':
            hold = idle.Hold('queue-unknown', f'queue unknown: {proved.state.queue_error}')
        return hold, witness
    # Only the screen can turn tools-unknown into the sole remaining unrecorded queue hold.
    if hold.dimension == 'queue-unrecorded' and record_hold is not None and record_hold.dimension == 'tools-unknown':
        witness = idle.RECORD_AND_SCREEN
    # A queue can mask a second hold. Recheck the same execution state without that one dimension.
    hold = idle.check(proved.state, ignore_waiting=True)
    if hold is not None and hold.dimension == 'tools-unknown':
        rest = replace(proved.state, queued=(), queue_error=None)
        _, hold, _ = idle.second(seat, rest, hold)
        if hold is None:
            witness = idle.RECORD_AND_SCREEN
    return hold, witness


def obstruction(seat, data, record, reading, *, own=None, keep=None):
    """Why the automatic fresh start may not go now, or None. The tool state is read here and nowhere else in the
    protocol, once, from the shared idle proof. Where that proof cannot settle it, ``data['manual']`` says ready for
    manual fresh; where it settles it, rest or work, the manual reading clears."""
    from . import idle, pending, recovery, relaunch_intent
    from .door import Door
    data.pop('census', None)
    if seat.session.human:
        return 'human-owned session; manual fresh only'
    if (hold := resting_failover.hold_state(seat)) is not resting_failover.Hold.CLEAR:
        return resting_failover.reason(seat, hold)
    if not seat.spec.up or not live_identity(seat):
        return 'current live launch identity not proved; automatic fresh held'
    if not data.get('ready'):
        return data.get('reason') or 'waiting for explicit readiness'
    if not valid_binding(seat, data, reading, data['ready']):
        return 'readiness stale; prepare a new handoff and renew readiness'
    state = reading.state
    if not reading.complete or state.turn_open is not False:
        return 'waiting for exact recorded turn completion'
    if not any(turn.timed and turn.started is not None and turn.ended is not None
               and state.last_input_at is not None and turn.started <= state.last_input_at <= turn.ended
               for turn in state.completed_turns[-1:]):
        return 'exact timed completion not proved'
    # Reuse this one decision only within the admitted gate. An ordinary empty reading needs no extra inventory.
    from functools import cache

    evaluated = []  # the counted check's own value, as this gate evaluated it (for its wait line alone)

    @cache
    def counted():
        found = _counted_turn(seat, data, record, reading)
        evaluated.append(found)
        return found

    if (state.queue_error or state.queued) and not counted():
        return 'queue unknown or queued; automatic fresh held'
    if idle.unlifted_queue_error(state):  # this reading's own: the counted turn lifts waiting input, never this
        return f'queue unknown: {state.queue_error}; automatic fresh held'
    if recovery.held(seat) or pending.active(seat):
        return 'recovery or delivery uncertainty; automatic fresh held'
    selection = getattr(seat, '_queued_subscription', None)
    if selection is not None:
        selection.check(seat)
        if not counted():
            return 'subscription change requires a counted handoff; automatic fresh held'
    if lifecycle_reading(seat.ship.runtime, seat.name, selection=selection):
        return 'explicit lifecycle request pending or uncertain; automatic fresh held'
    if reason := refresh_hold(seat, own=own):
        return reason
    if (data.get('attestation') or {}).get('form') == 'clearance':
        # A clearance arm also waits on what the counted act's own checks hold: recovery, the write bound, a pending
        # relaunch, a lifecycle request, a staged handoff, a refused conversation, and the seat's own open request.
        from . import handoff_refresh
        held = (handoff_refresh.lifecycle_hold(seat, takeover=lambda _data: True)
                or handoff_refresh.open_caller_request(seat.ship.runtime, seat.name))
        if held:
            return f'{held}; automatic fresh held'
    if relaunch_intent.pending(seat):  # an earlier start cut short (a refresh's among them) is left to its own finish
        return UNFINISHED
    attempts, store = post.Attempts(seat.ship.runtime), post.Store(seat.ship.runtime)
    latest = attempts.latest(seat.name)
    if any(value in (None, 'pending', 'blind', 'queued') for value in latest.values()):
        return 'unconfirmed or queued post receipt; automatic fresh held'
    request = decode(data['request'])
    if any(message.id != request.id for message in attempts.undelivered(store, seat.name)):
        return 'incoming work has not reached the seat; automatic fresh held'
    # The tool state, once, from the one proof relaunch, failover and select use: the record first, the screen
    # second where the record cannot say. Never from this protocol's own reading.
    record_hold = None

    def observe(event, **fields):
        nonlocal record_hold
        if event == 'record':
            record_hold = fields['hold']
        elif event == idle.CENSUS_REFUSED:
            data['census'] = fields

    proved = idle.reading(seat, observe=observe)
    hold, witness = proved.hold, proved.witness
    if hold is not None and hold.dimension in QUEUE_HOLDS and counted():
        hold, witness = counted_idle(seat, proved, record_hold)
    if hold is not None:
        if hold.dimension == 'tools-unknown':
            data['manual'] = f'{GATE_UNKNOWN} ({hold.reason}); choose an idle break'
            data['manual_revision'] = (data.get('attestation') or {}).get('revision')
            return data['manual']
        if hold.dimension == 'tools-pending':
            data['manual'] = None
            data.pop('manual_revision', None)
        return f'{hold.reason}; automatic fresh held'
    data['manual'] = None
    data.pop('manual_revision', None)
    data['witness'] = witness
    door = Door(seat)
    screen = _readiness_screen(door, reading.state, data)
    # An unmeasured working sign stands beside rest only where the record proves it alone (record_rest); a sign that
    # shows work, an unread screen and every composer, queue, interruption and start keep their holds.
    rested = witness == idle.RECORD and record_rest(reading)
    if (screen is None or (screen.working is not False and not (screen.working is None and rested))
            or screen.unknown or screen.interruption or screen.starting
            or (screen.box != '' or screen.queued) and not counted()):
        word = settling(screen, rested=rested)
        if word is not None and (screen is None or (screen.box == '' and not screen.queued) or counted()):
            if keep is not None:  # the first gate's own reading, for its wait line alone: no check made for it
                try:
                    keep.update(door=door, screen=screen, witness=witness,
                                lift=('lifted' if evaluated[0] else 'not-lifted') if evaluated else 'not-evaluated')
                except Exception:
                    pass
            return UNSETTLED.format(word=word)  # only not at rest: a clearance waits again (wait_again)
        return 'composer/queue not proved empty and idle'
    return None


def manual_ready(seat, data, store, selected, screen):
    """Prove the gate's execution-unknown result again for this exact armed crew turn.

    The counted fresh check owns the independent holds, including protected work and other lifecycle requests.
    The gate's saved label alone cannot establish the turn, the automatic control or current execution.
    """
    return manual_ready_refusal(seat, data, store, selected, screen) is None


def manual_ready_refusal(seat, data, store, selected, screen, *, read_only=False):
    """manual_ready's proof, as the fixed label of the first predicate that differed, or None where it is proved.

    The predicates are evaluated in manual_ready's order, each only once and only where every earlier one held, so
    the decision and everything it reads are unchanged; the label only names which one refused. A label is a fixed
    word and never carries screen, record, handoff or message data.
    """
    from . import handoff_refresh, idle

    order, handoff, evidence = selected
    ready, intent = data['ready'], data['attestation']
    if seat.session.human:
        return 'human-session'
    if not seat.spec.up:
        return 'seat-not-up'
    if screen.unknown:
        return 'screen-unknown'
    if data.get('reading_unknown'):
        return 'reading-unknown'
    if data['transition'] is not None:
        return 'transition'
    if not ready:
        return 'attestation-waiting' if isinstance((intent or {}).get('waiting'), dict) else 'not-ready'
    if not intent:
        return 'no-attestation'
    if intent.get('refused'):
        return 'attestation-refused'
    if not intent['revision']:
        return 'no-revision'
    if intent['binding'] != ready:
        return 'binding-not-ready'
    if data.get('manual_revision') != intent['revision']:
        return 'manual-revision'
    if not isinstance(data.get('manual'), str) or not data['manual'].startswith(GATE_UNKNOWN):
        return 'manual-not-gate-unknown'
    if not handoff_refresh.threshold_reserves(seat, order, handoff, data):
        return 'threshold-not-reserved'
    report = decode(intent['report'])
    if intent.get('form') == 'clearance':
        # Armed by the seat's own clearance in its request's form (clearance_arm): its words name this reserved
        # handoff exactly.
        if clearance_handoff(report, order) not in (handoff.id, handoff.short) or handoff.id != data.get('reserved'):
            return 'report-refused'
    elif refusal(seat.name, data, report):
        return 'report-refused'
    if report.kind != 'report':
        return 'report-kind'
    if store.get(report.id) != report:
        return 'report-not-stored'
    if report.at < handoff.at:
        return 'report-before-handoff'
    record, reading, launched = current(seat, read_only=True) if read_only else current(seat)
    if not reading.complete:
        return 'reading-incomplete'
    if not reading.turn:
        return 'reading-no-turn'
    if not reading.state.last_input_at:
        return 'reading-no-input'
    count = fresh_count(reading, data)
    if count < seat.spec.fresh_after_compactions:
        return 'count-below-threshold'
    if count != data['count']:
        return 'count-changed'
    if data['source_launch'] != key_for(launched):
        return 'source-launch'
    if data['source'] != dict(record=str(record), harness=seat.spec.harness, conversation=reading.conversation):
        return 'source-record'
    if not reading.matches_prefix(data['extent'], data['digest']):
        return 'record-prefix'
    if not valid_binding(seat, data, reading, ready):
        return 'binding-invalid'
    if evidence.get('turn') != _posting_turn(seat, record, reading, order, handoff.at):
        return 'posting-turn'
    # Only waiting input has already been lifted. A known tool, even beside an unknown one, still holds.
    state = replace(reading.state, queued=(), queue_error=None)
    hold = idle.check(state)
    if not hold or hold.dimension != 'tools-unknown':
        return 'idle-not-tools-unknown'
    if state.active_tools:
        return 'active-tools'
    if state.open_tool:
        return 'open-tool'
    if not state.completed_turns:
        return 'no-completed-turn'
    if not state.completed_turns[-1].ended:
        return 'last-turn-open'
    if report.at > state.completed_turns[-1].ended:
        return 'report-after-turn'
    _, hold, _ = idle.second(seat, state, hold, screen=screen)
    if hold is None or hold.dimension != 'tools-unknown':
        return 'second-reading'
    return None


def carried_handoff(seat, data):
    """Why this start may not carry its reserved handoff, or None: the last check before the claim and the stop. The
    reserved handoff, by its saved digest, open, and the newest open order to itself by the carriage's own choice, so
    the start never carries another self-order (a refresh request's handoff among them). Its post is held from here to
    the new launch, so what is checked here is what the carriage reads."""
    if not open_handoff(seat.ship.runtime, data):
        return 'handoff not open; automatic fresh held'
    newest = seat.newest_handoff()
    if newest is None or newest.id != data['reserved']:
        return 'its reserved handoff is not its newest open order to itself; automatic fresh held'
    return None


REPLY_HELD = '{name}: {why}; not started. A resumed start carries no handoff and is not held by this'


def _ending_launch(seat):
    """The identity (pane, pid, at, start) of the launch now ending: the launch on file, or once a down has retired
    it, the identity its start's own attempt marked retired before the record went. Never a time alone: None when
    neither proves it whole."""
    from . import start_attempt
    try:
        if (launched := seat.launched()) is not None:
            return dict(pane=launched.pane, pid=launched.pid, at=launched.at, start=launched.start)
        attempt = start_attempt.latest(seat.trusted)
        retired = attempt.retired() if attempt is not None else None
    except (OSError, ValueError, ShipError, start_attempt.Damaged):
        return None
    identity = retired.get('identity') if isinstance(retired, dict) else None
    if not isinstance(identity, list) or len(identity) != len(start_attempt.IDENTITY):
        return None
    named = dict(zip(start_attempt.IDENTITY, identity))
    if any(named[key] in (None, '') for key in start_attempt.IDENTITY):
        return None
    return {key: named[key] for key in ('pane', 'pid', 'at', 'start')}


def _compaction_requests(store, name, data):
    """Every compaction threshold request this seat was asked: the journal's own, and the ship's by its exact subject
    and words, of the one form or a form posted before it (threshold_form)."""
    asked = set(data['protocol_requests']) if data else set()
    asked |= {m.id for m in store.all() if (m.kind, m.sender, m.to) == ('order', post.SHIP, name)
              and threshold_form(m)}
    return asked


class ReplyChoice:
    """A start's choice of the seat's compaction reply: ``required`` when the ending conversation's request decides
    it (``handoff``, or None with ``note`` saying why none is typed); otherwise the ordinary choice stands, never
    taking an order in ``excluded`` (a reply to a compaction request, which only its own conversation's start carries)."""

    def __init__(self, *, required=False, handoff=None, note=None, excluded=frozenset()):
        self.required, self.handoff, self.note, self.excluded = required, handoff, note, frozenset(excluded)


LAUNCH_KEYS = ('pane', 'pid', 'at')
LIVE = object()  # current_reply loads the live journal and hold; None is a real projected absence
UNREADABLE = object()  # disarm retains an unreadable journal, including its ordinary recovery rules


class ReplyHeld(ShipError):
    """Carriage cannot establish which compaction reply this launch may carry."""


def _resume_borne(seat, hold, proof, request, data, ending, launch) -> bool:
    """Whether the journal and the live launch bear out a nested publication that names this ending launch."""
    from . import delivery_hold, handoff_refresh
    if request is None or hold.get('request') != request.id or proof.get('prior_launch') != hold.get('launch'):
        return False
    turn = proof.get('turn') if isinstance(proof.get('turn'), dict) else {}
    if turn.get('start') != ending.get('start'):
        return False
    if not hold.get('boot') or hold['boot'] != (delivery_hold.boot() or ''):
        return False
    counted = (data or {}).get('source_launch')
    if not isinstance(counted, dict) or any(counted.get(key) != launch[key] for key in LAUNCH_KEYS):
        return False
    try:
        reply = post.Store(seat.ship.runtime).get(proof['handoff'])
    except (OSError, ShipError, ValueError, TypeError, KeyError):
        return False
    live = seat.launched()
    if live is not None:
        if (live.pane, live.pid, live.at) != (launch['pane'], launch['pid'], launch['at']):
            return False
        if not handoff_refresh.resume_carried(seat, live, request, reply):
            return False
    elif ending is None:
        return False
    # After retirement the launch file is gone. The proved ending identity and the journal's transition
    # carry the reply. The joined resume is required only while that launch is still up.
    return handoff_refresh.resume_transition(seat.ship.runtime, seat.name, data, launch, request, reply)


def current_reply(seat, store, roots, refused, *, journal=LIVE, hold=LIVE):
    """What a fresh start with no handoff bound to it carries of the seat's replies to its compaction requests.

    The launch now ending is proved by identity (_ending_launch). The journal's request decides the start when it is
    the ship's own threshold request to this seat, as stored, and the journal's counted launch is, whole, that launch:
    the start then carries the seat's newest reply to it, marked or not, posted after the request, which was asked in
    that launch, and only as the delivery hold's own publication proves it: that request, that launch, that handoff by
    digest, its supersession and its state, the posting turn's own recorded start, on this boot. Evidence that names a
    current reply which cannot be so proved holds the start before launch, with words that say why: a reservation
    naming an absent reply, a reservation and a publication that disagree, a delivery hold of the launch now ending
    that the journal does not bear out (missing, unreadable, without its request, of another request or an
    incomplete counted launch), a reply that is closed or not carried. No reply and no such evidence types no
    handoff, and a refused reply is not typed; a note says so. No other order stands in. A reply to a compaction
    request is never the ordinary choice; where the journal cannot be read or the launch now ending cannot be
    identified, an open one holds the start, since whether it is current is unknown. With no request and no such
    evidence the ordinary choice stands. ``journal`` and ``hold`` of ``LIVE`` read the files. None projects absence.
    ``UNREADABLE`` projects a retained unreadable journal. A dict projects the state after disarm."""
    if journal is UNREADABLE:
        return unreadable_journal_reply(seat, store, roots, hold=hold)
    if journal is LIVE:
        try:
            data = load(seat.ship.runtime, seat.name)
        except ShipError:
            return unreadable_journal_reply(seat, store, roots, hold=hold)
    else:
        data = journal
    return _choose_reply(seat, store, roots, refused, data, None, hold=hold)


def unreadable_journal_reply(seat, store, roots, *, hold=LIVE):
    """Apply the same unknown-journal hold before retirement and at carriage, even for a refused reply."""
    return _choose_reply(seat, store, roots, (), None, 'its compaction journal cannot be read', hold=hold)


def _choose_reply(seat, store, roots, refused, data, unknown, *, hold=LIVE):
    from datetime import datetime
    from . import delivery_hold
    runtime, name = seat.ship.runtime, seat.name

    def held(why):
        return ReplyHeld(REPLY_HELD.format(name=name, why=why))

    asked = _compaction_requests(store, name, data)
    replies = [m for m in store.all() if m.kind == 'order' and m.sender == name and m.to == name and m.re in asked]
    excluded = {m.id for m in replies}
    if hold is LIVE:
        try:
            hold = delivery_hold.load(runtime, name)
        except ShipError:
            hold = 'unreadable'
    if unknown is None and hold is None and not (data and data.get('request')):
        return ReplyChoice(excluded=excluded)  # no request and no hold: the ordinary choice, without compaction replies
    ending = _ending_launch(seat)
    launch = {key: ending[key] for key in LAUNCH_KEYS} if ending else None
    if unknown is None and ending is None:
        unknown = 'the launch now ending cannot be identified'
    ours = (isinstance(hold, dict) and hold['owner'] == 'compaction' and launch is not None and hold['launch'] == launch)
    if unknown is not None:
        if ours:  # the hold of the launch now ending names its reply, whether or not that reply is still open
            raise held(f'{unknown}, and its delivery hold of the launch now ending names '
                       f'{post.short_of(hold.get("publication", hold)["handoff"])}, which cannot be proved current')
        if open_replies := [m for m in roots if m.id in excluded]:
            raise held(f'{unknown}, so whether its compaction reply {open_replies[-1].short} is current is unknown')
        return ReplyChoice(excluded=excluded)
    from . import override_stop
    try:
        stopped = override_stop.stopped(runtime, name, ending)
        kept, _indexed = override_stop.kept_for(runtime, name, ending) if stopped else (set(), set())
        override_kept = override_stop.kept_named(runtime, name, ending)  # its proof is read again below, never a filter
    except ShipError as error:
        raise held(str(error)) from None
    void_note = 'its handoff was voided when a systems seat stopped it; its open messages are indexed'
    if stopped and not kept:
        # A systems seat stopped the launch now ending over its handoff, and no reply of it still counts. None is
        # typed. A start of that reply not yet settled is a hold of its own, and stands.
        if ours and (hold['state'] in ('taken', 'failed') or hold.get('started') and hold['state'] == 'cancelled'):
            raise held('a start of its voided compaction reply is not yet settled')
        return ReplyChoice(required=True, excluded=excluded, note=void_note)
    named = hold.get('publication', hold)['handoff'] if ours else None
    counted = (data or {}).get('source_launch')
    whole = isinstance(counted, dict) and all(counted.get(key) not in (None, '') for key in LAUNCH_KEYS)
    requested = data is not None and bool(data.get('request')) and not data.get('disabled')
    request = _request(name, data) if requested else None
    if request is not None and request.id == data.get('displaced'):
        # Its systems seat's request in place of a lapsed reservation: no ship publication of this conversation. Its
        # handoff is the refresh rule's to carry, as any systems request's is; the ordinary choice stands here.
        requested, request = False, None
    if requested and request is not None:
        try:
            stored = store.get(request.id)
        except (ShipError, OSError, ValueError):
            stored = None
        if stored != request:
            request = None
    borne = False
    if not ours and isinstance(hold, dict) and launch is not None:
        # A nested proof that names this launch is kept. One that the journal does not bear out holds the start
        # here, before the path that would drop another launch's hold as proving nothing.
        resume_proof = delivery_hold.current_resume(hold, launch)
        if resume_proof is not None:
            if not _resume_borne(seat, hold, resume_proof, request, data, ending, launch):
                raise held('its publication names the ending launch but the journal does not bear it out')
            named = resume_proof['handoff']
            borne = True
    current = request is not None and whole and {key: counted[key] for key in LAUNCH_KEYS} == launch
    if not current:
        if ours:
            why = ('its compaction journal is missing' if data is None
                   else 'its compaction journal names no request' if not requested
                   else "its journal's request is not the ship's own stored threshold request" if request is None
                   else "its journal's counted launch is not whole" if not whole
                   else "its journal counts another launch")
            raise held(f'its delivery hold of the launch now ending names {post.short_of(named)} '
                       f'for compaction request {post.short_of(hold["request"])}, but {why}')
        if requested and (request is None or not whole):
            if open_replies := [m for m in roots if m.id in excluded]:
                raise held(f'its compaction request cannot be proved for the launch now ending, so whether its '
                           f'compaction reply {open_replies[-1].short} is current is unknown')
        return ReplyChoice(excluded=excluded)  # no request of the conversation now ending
    if hold == 'unreadable':
        raise held(f'its delivery hold cannot be read, so the reply its compaction request {request.short} '
                   'requires cannot be proved')
    if ours and hold['request'] != request.id:
        raise held(f'its delivery hold of the launch now ending names compaction request '
                   f'{post.short_of(hold["request"])}, not {request.short}')
    if not ours and not borne:
        hold, named = None, None  # another launch's, and no renewed proof of this one: it proves nothing here
    elif hold['state'] in ('taken', 'failed') or hold.get('started') and hold['state'] == 'cancelled':
        raise held(f'the reply its compaction request {request.short} requires is in a start not yet settled')
    elif hold['state'] == 'done':
        raise held(f'the reply its compaction request {request.short} requires has already been used')
    expected = [ref for ref in (data.get('reserved'), named) if ref]
    answering = sorted((m for m in replies if m.re == request.id), key=lambda m: (m.at, m.id))
    present = {m.id for m in answering}
    for ref in expected:  # never another reply in its place, an older one of the same request included
        if ref not in present:
            raise held(f'its reserved reply {post.short_of(ref)} to its compaction request {request.short} is absent')
    if len(set(expected)) > 1:
        raise held(f'its reservation names {post.short_of(expected[0])} but its publication names '
                   f'{post.short_of(expected[1])} for its compaction request {request.short}')
    if stopped and kept:
        answering = [message for message in answering if message.id in kept]
    if not answering:
        if stopped and kept:
            return ReplyChoice(required=True, excluded=excluded, note=void_note)
        return ReplyChoice(required=True, excluded=excluded,
                           note=f'no reply to its compaction request {request.short} to carry')
    reply = answering[-1]
    about = f'its reply {reply.short} to its compaction request {request.short}'
    if reply.id in refused:
        return ReplyChoice(required=True, excluded=excluded, note=f'{about} was refused by its provider')
    if not request.at < reply.at:
        raise held(f'{about} is not posted after its request')
    if not datetime.fromisoformat(launch['at']) <= request.at:
        # source_launch already matches this launch. observe copies that key onto a resume of the same
        # conversation and refuses the copy for a fresh launch, so the index receipt is what carried the request.
        from . import handoff_refresh
        if not handoff_refresh.resume_transition(runtime, name, data, launch, request, reply):
            if stopped and kept:
                return ReplyChoice(required=True, excluded=excluded, note=void_note)
            raise held(f'its compaction request {request.short} was not asked in the launch now ending')
    # The explicit start's own checks (handoff_refresh): its publication, superseded or not, in that launch, by
    # digest, posted in that program's own recorded turn, on this boot, and published after its post. A posting turn
    # that names no start proves no launch: it is never filled in from the launch it is checked against.
    evidence = delivery_hold.publication(hold, reply.id) if hold is not None else None
    posting = evidence.get('turn') if evidence is not None else None
    if (evidence is None or (evidence['owner'], evidence['request'], evidence['launch'], evidence['digest'])
            != ('compaction', request.id, launch, delivery_hold.digest(reply))
            or not isinstance(posting, dict) or not isinstance(posting.get('start'), str)
            or posting['start'] != ending['start']
            or datetime.fromisoformat(evidence['at']) < reply.at):
        raise held(f'{about} is not proved by its publication in the launch now ending')
    if not hold['boot'] or hold['boot'] != (delivery_hold.boot() or ''):
        raise held(f'{about} was published on another boot, so its posting launch is not proved')
    if not store.is_open(reply):
        raise held(f'{about} is closed')
    carried = next((m for m in roots if m.id == reply.id), None)
    if carried is None:
        raise held(f'{about} is not among the open messages this start carries')
    # The stop's last check used this same proof. Carriage reads it again for a reply an override named as kept
    # (by a certain stop, or by an act that did not complete), and for a request posted before this launch (a
    # resume). An ordinary reply posted in the launch now ending is unchanged: its publication proof above is
    # enough, including where the turn is still open. None holds. False voids a certainly kept reply and refuses
    # any other.
    from . import handoff_refresh
    if (stopped and reply.id in kept) or reply.id in override_kept or request.at < datetime.fromisoformat(launch['at']):
        verdict = handoff_refresh.same_posting(seat, reply, evidence)
        if verdict is None:
            raise held(f'{about} cannot be read against the joined record and last turn of its publication')
        if not verdict:
            if stopped and reply.id in kept:
                return ReplyChoice(required=True, excluded=excluded, note=void_note)
            raise held(f'{about} does not match the joined record and last turn of its publication')
    return ReplyChoice(required=True, handoff=carried, excluded=excluded)


REFRESH_PENDING = 'a refresh of it is pending or unsettled; automatic fresh held'
REFRESH_UNREADABLE = 'a refresh record cannot be read; automatic fresh held'
LIFECYCLE_UNCERTAIN = 'explicit lifecycle request pending or uncertain; automatic fresh held'


def refresh_hold(seat, *, own=None) -> str | None:
    """Why a refresh holds the automatic fresh start, or None; a refresh goes first. A refresh request for this seat,
    filed or claimed, or a use of it that the records do not prove over: REFRESH_PENDING. A use record that cannot be
    read, of any seat (handoff_refresh's own rule): REFRESH_UNREADABLE. A request file that cannot be read, or one of
    this seat's of no known kind (the lifecycle check before this one holds them first; seen here only if one changes
    between the two): that check's own words, since which request it is, is not known."""
    from . import handoff_refresh
    folder = seat.ship.runtime / 'requests'
    for request in [*folder.glob('*.json'), *folder.glob('*.claimed')]:
        try:
            data = json.loads(request.read_text())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return LIFECYCLE_UNCERTAIN
        if isinstance(data, dict) and data.get('seat') == seat.name:
            if not isinstance(data.get('kind'), str):
                return LIFECYCLE_UNCERTAIN
            if data['kind'] == 'refresh':
                return REFRESH_PENDING
    uses = [use for use in handoff_refresh.records(seat.ship.runtime) if own is None or use.get('order') != own]
    if any(use.get('phase') != 'unknown' and use.get('seat') == seat.name and handoff_refresh._open_use(use, seat)
           for use in uses):
        return REFRESH_PENDING
    if any(use.get('phase') == 'unknown' for use in uses):
        return REFRESH_UNREADABLE
    return None


def lifecycle_reading(runtime, name, kinds=None, *, excluding=None, selection=None):
    """One reading of request routing metadata under the same lock as control publication: None, 'pending' for a
    readable request that could change the seat, or 'unreadable' for a request that cannot be read, whichever the
    scan meets first, as lifecycle_pending always stopped. ``excluding`` is the queued request of the act that asks,
    whose own file and claim are not another request. A checked subscription selection excludes only its
    exact unclaimed payload. Its claim would mean the move may already have begun."""
    from .servicectl import LIFECYCLE_REQUESTS
    kinds = LIFECYCLE_REQUESTS if kinds is None else kinds
    folder = runtime / 'requests'
    for request in [*folder.glob('*.json'), *folder.glob('*.claimed')]:
        if selection is not None and request == selection.path:
            continue  # exact unclaimed payload paired with this counted start, never its .claimed file
        if excluding is not None and request.with_suffix('.json') == excluding.with_suffix('.json'):
            continue
        try:
            data = json.loads(request.read_text())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return 'unreadable'  # absence of a conflicting action is not proved
        if isinstance(data, dict) and data.get('seat') == name:
            if not isinstance(data.get('kind'), str) or data['kind'] in kinds:
                return 'pending'
    return None


def lifecycle_pending(runtime, name, kinds=None, *, excluding=None):
    """Whether a request could change the seat or cannot be read (lifecycle_reading), as a boolean."""
    return lifecycle_reading(runtime, name, kinds, excluding=excluding) is not None


def armed(runtime, name):
    try:
        return bool((load(runtime, name) or {}).get('ready'))
    except ShipError:
        return False


class _ClaimDeferred(Exception):
    """The automatic start met this seat's lifecycle claim held at its entry: deferred to the next pass."""


@contextmanager
def _automatic_claim(seat):
    """The seat's zero-wait automatic lifecycle claim. Contention at its own entry, the claim held by another caller
    (a direct or counted fresh start, an explicit takeover), defers the whole act: nothing is claimed, saved or ended,
    and no flag is written. Any error once the claim is held, or another lock's, keeps its own path."""
    from . import lifecycle
    with ExitStack() as held:
        try:
            held.enter_context(seat._lifecycle(automatic=True))
        except lifecycle.Busy as busy:
            if getattr(busy, 'claim_held', None) != seat.name:
                raise  # not this claim's own contention: its own path, as before
            raise _ClaimDeferred() from None
        yield


def _desk_busy(seat, data):
    """Identify this arm and its original delivery deadline, even after the service has settled expiry."""
    from . import delivery_hold
    from .seat import DeskBusy
    request, handoff = decode(data['request']).id, data['reserved']
    start = (data['generation'], request, handoff, (data.get('attestation') or {}).get('revision'))
    until = None
    try:
        hold = delivery_hold.load(seat.ship.runtime, seat.name)
        if (hold and hold['owner'] == 'compaction' and hold['request'] == request
                and hold['state'] in ('holding', 'expired') and hold['boot'] == delivery_hold.boot()
                and (proof := delivery_hold.publication(hold, handoff)) is not None
                and proof['launch'] == delivery_hold.launch(seat.ship.runtime, seat.name)):
            until = delivery_hold._moment(hold['until'])
    except ShipError:
        pass  # a deadline we cannot read supplies no new bound
    return DeskBusy(start, until)


@resting_failover.reading_pass()
def tick(seat, *, store=None, service=None):
    from . import ship_locks
    from .seat import BusyHeld, FreshPreflight, TransitionBusy
    runtime = seat.ship.runtime
    if getattr(seat.spec, 'refresh', False) and seat.session.human:
        from . import auto_refresh
        auto_refresh.confirm(seat)  # a finished refresh's 'received its handoff', once its record shows it
    if not seat.spec.fresh_after_compactions:
        if path(runtime, seat.name).exists():
            with post.admission(runtime, seat.name):
                disarm_locked(seat, 'compaction automation disabled', disabled=True, keep_manual=True)
        return

    if resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
        return
    retry_available, lifecycle_taken = True, False
    auto_act = None
    claimed_transition = None
    from . import auto_refresh

    def proved_observation(data, observation):
        nonlocal retry_available
        try:
            observe(seat, data, *observation)
        except _PrefixUnproved:
            if not retry_available:
                raise
            retry_available = False
            observation = current(seat)
            observe(seat, data, *observation)
        return observation

    try:
        observation = current(seat)
        with post.admission(runtime, seat.name):
            data = load(runtime, seat.name) or new()
            if data.get('disabled') and seat.ship.file.is_file():
                from .ship import load as load_ship
                declared = load_ship(seat.ship.folder).seats.get(seat.name)
                if declared is None or not declared.fresh_after_compactions:
                    return  # a declaration edit won admission before this tick's older view
            record, reading, launched = proved_observation(data, observation)
            recover(runtime, data, seat.name)
            waited = []  # this pass's wait lines, written once its journal is saved
            automatic = auto_refresh.eligible(seat)
            at_threshold = data['count'] >= seat.spec.fresh_after_compactions
            if at_threshold:
                if automatic:  # a person's seat set for refresh: the ship asks for its handoff (auto_refresh)
                    auto_act = auto_refresh.step(seat, data, reading, store=store)
                else:
                    threshold(seat, data, reading=reading)
            else:
                data['reason'] = 'below compaction threshold'
            prepared = data.get('ready') or (data.get('attestation') or {}).get('binding')
            if prepared and not valid_binding(seat, data, reading, prepared):
                stale_clearance = (data.get('attestation') or {}).get('form') == 'clearance'
                release(data, 'readiness stale; prepare a new handoff and renew readiness')
                if stale_clearance:
                    retire_request(seat, data)  # a later turn: the ship asks for a new handoff
            if data.pop('reask', False):
                retire_request(seat, data)  # new incoming work released a clearance arm (admitting)
            if at_threshold and not automatic and not seat.session.human:
                # Its 'Not ready' on the threshold request, then a rest after a later turn: asked again, once.
                renew_not_ready(seat, data, reading, store or post.Store(runtime))
                rearm_waiting(seat, data, record, reading, launched=launched, notes=waited)  # armed here
                refused_then_stale(seat, data, reading, store or post.Store(runtime))
                clearance_arm(seat, data, record, reading, store or post.Store(runtime), launched=launched,
                              notes=waited)
            manual = manual_reading(seat, data) if at_threshold and not automatic else None
            data['manual'] = manual
            save(runtime, seat.name, data)
            for fields in waited:
                _emit_wait(seat, fields)
            if automatic:
                auto_refresh.retire_answers(seat, data)  # each act's answer, once its outcome is kept as saved
        if auto_act is not None and auto_act[0] == 'file':  # after the admission: filing takes it again
            auto_refresh.file(seat, auto_act[1], data.get('count'), name=auto_refresh.act_name(data, auto_act[1]))
            return
        if auto_act is not None and auto_act[0] == 'tell':  # after the admission: the desk's post takes its own
            auto_refresh.tell(seat, auto_act[1])
            return
        if not at_threshold or seat.session.human or not data.get('ready'):
            return
        lifecycle_taken = True
        after = []  # (desk, line): posted once the seat's post is no longer held, so recipient admissions stay sorted

        def gate(data, own=None, keep=None):
            """Every check before the start, in order; (refusal, observation). The refusal is None when all hold."""
            observation = proved_observation(data, current(seat))
            record, reading, launched = observation
            if data['count'] < seat.spec.fresh_after_compactions:
                return 'below compaction threshold', observation
            if reason := obstruction(seat, data, record, reading, own=own, keep=keep):
                return reason, observation
            latest_record, latest_reading, latest_launch = current(seat)
            if ((latest_record, latest_reading.digest, latest_launch) != (record, reading.digest, launched)
                    or fresh_count(latest_reading, data) != data['count']):
                return RECORD_CHANGED, observation
            if reason := carried_handoff(seat, data):
                return reason, observation
            if (data.get('attestation') or {}).get('form') == 'clearance':
                if reason := clearance_still_proved(seat, data, record, reading):
                    return reason, observation
            return None, observation

        def refused(data, reason):
            """A refusal before the stop: the reason stands. A clearance arm gone stale (a later turn or new work) is
            released and its request retired, so the ship asks anew; any other refusal decides and withdraws it."""
            data['reason'] = reason
            if (data.get('attestation') or {}).get('form') == 'clearance' and reason != 'below compaction threshold':
                if reason in STALE_REASONS:
                    release(data, reason)
                    retire_request(seat, data)
                else:
                    withdraw_clearance(seat, data, reason)
            save(runtime, seat.name, data)

        use, clearance = None, False

        def not_started(why, *, busy=False):
            """Before the claim nothing was ended. A clearance arm's use stays, refused and unspent (terminal, and no
            manual option spent); an explicit arm's own use is removed, so its next pass starts over as today; a busy
            post removes it on both routes. The desk is told it was not started."""
            nonlocal use
            settled = settle_use(seat, use, 'refused', unspent=True, state=why)  # only while it is still ours
            line, use = handoff_refresh_words('refused', seat, settled, why=why)
            after.append((_desk(seat), line))
            if busy or not clearance:
                drop_use(seat, use)  # only while it is still exactly ours

        try:
            from . import program_rollout
            with _automatic_claim(seat), ExitStack() as rollout, seat._transition():
                if resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
                    return
                # Rollout precedes both posts. Its refusal still belongs after the first gate and required notice,
                # at the launch check. A failed reservation can never reach the second gate.
                rollout_error = None
                try:
                    rollout.enter_context(program_rollout.launch_scope(seat))
                except (OSError, ShipError) as error:
                    rollout_error = error
                desk = _desk(seat)
                # The seat's own post first, with its ordinary wait: no other post is held, so it waits for nothing
                # but its own. The desk's post is never held across a gate, a record reading or any wait: only a
                # try that never waits, once a start is decided, around begin_use and the before notice (below).
                try:
                    seat._own_transition_post(wait=None)
                except TransitionBusy:  # before any effect: nothing noticed, claimed or ended
                    raise BusyHeld('fresh start', 'fresh start') from None
                data = load(runtime, seat.name)
                from . import queued_subscription
                selection = rollout.enter_context(queued_subscription.automatic(
                    service, seat, _request(seat.name, data)))
                kept = {}
                reason, observation = gate(data, keep=kept)
                if reason and wait_again(seat, data, reason):
                    save(runtime, seat.name, data)  # before any use or notice: nothing spent, nothing told
                    word = next((word for word in SETTLING if reason == UNSETTLED.format(word=word)), None)
                    _note_wait(seat, 'gate', word, launched=observation[2], reading=observation[1], **kept)
                    return
                if reason:
                    refused(data, reason)
                    return
                clearance = (data.get('attestation') or {}).get('form') == 'clearance'
                if clearance and desk is None:
                    refused(data, NO_DESK)  # as the counted act: exactly one desk takes the notice, or no start
                    return
                with ExitStack() as checks:
                    # A try that never waits cannot deadlock, whatever the names' order: it comes after the gate.
                    # Busy, the start defers with nothing spent or told (DeskBusy); any other failure is the
                    # notice's own, and nothing is ended without the notice.
                    notice = notice_error = None
                    if desk is not None:
                        try:
                            notice = checks.enter_context(post.reserve_notice(runtime, desk))
                        except Exception as error:
                            notice_error = error
                    if isinstance(notice_error, ship_locks.Busy):
                        raise _desk_busy(seat, data)
                    seen = (data.get('request'), data.get('reserved'), data.get('ready'))
                    use, reason = begin_use(seat, data, post.now())
                    if reason:
                        refused(data, reason)
                        return
                    try:
                        if notice_error is not None:
                            raise notice_error
                        if desk is not None:
                            with notice:
                                post.Store(runtime).new('report', post.SHIP, desk, use['notices'][0])
                    except Exception:  # the before notice is required: without it nothing is ended
                        checks.close()  # the desk's post is released before the refusal is written
                        not_started(NOTICE_FAILED)
                        refused(load(runtime, seat.name), NOTICE_FAILED)
                        return
                try:
                    seat._admit_transition()  # require_launch at its original point, already the post's owner
                    if rollout_error is not None:
                        raise rollout_error
                except TransitionBusy:
                    not_started('its post was busy', busy=True)
                    raise BusyHeld('fresh start', 'fresh start') from None
                with post.admission(runtime, seat.name):  # the owner's: admitted at once
                    data = load(runtime, seat.name)
                    if (not own_use(seat, use) or (data.get('request'), data.get('reserved'), data.get('ready')) != seen
                            or launch_key(seat) != use['launch']):
                        # Not the start this tick announced: its record, request, reservation, arming or launch
                        # changed. A record that is not ours is left alone; a replacement reservation is not touched.
                        not_started(RECORD_CHANGED)
                        if (data.get('reserved') == use['handoff'] and data.get('ready') == seen[2]
                                and (data.get('attestation') or {}).get('form') == 'clearance'):
                            refused(data, RECORD_CHANGED)
                        else:
                            data['reason'] = RECORD_CHANGED
                            save(runtime, seat.name, data)
                        return
                    reason, observation = gate(data, own=use['order'])  # every check again, after the notice
                    if reason:
                        not_started(reason)
                        refused(data, reason)
                        return
                    data['transition'] = dict(source=launch_key(seat), generation=data['generation'],
                                              handoff=data['reserved'], witness=data.get('witness'))
                    claimed_transition = dict(source=data['transition']['source'], generation=data['generation'],
                                              handoff=data['reserved'], witness=data['transition'].get('witness'))
                    data['reason'] = 'fresh transition claimed; waiting for proved successor'
                    save(runtime, seat.name, data)
                # The post stays held: an arrival waits (qd post's drop is saved at once) and belongs to the successor.
                from . import delivery_hold, relaunch_intent
                old_launch = delivery_hold.launch(runtime, seat.name)  # the launch this start ends
                seat.bound_handoff = data['reserved']  # the start carries this handoff or none
                seat._retirement_attempted = False
                try:
                    # A stop waits out the down and up.
                    with relaunch_intent.section(None, seat, 'compaction', resume=False), ExitStack() as routing:
                        # A knowable refusal here, including the pool the launch would accept, is the same preflight.
                        # Once retirement may have started, the transition stays and the reading is unknown.
                        try:
                            try:
                                # A launch _up would refuse (a key missing or refused) leaves it running.
                                seat._accept_pool()
                            except ShipError as error:
                                raise FreshPreflight(str(error)) from error
                            from . import subscription_break
                            returning = None if selection else subscription_break.home(seat)
                            if returning is subscription_break.MISSING:
                                raise FreshPreflight(returning.reason)
                            if selection or returning:
                                pool = routing.enter_context(selection.choosing(seat) if selection else
                                                             subscription_break.fresh_return(seat, returning))
                                try:
                                    selected = seat.declaration.for_pool(pool)
                                    seat._accept_pool(selected, seat.ship.pool(pool))
                                    relaunch_intent.record_destination(seat, False, pool=pool, harness=selected.harness)
                                except ShipError as error:
                                    raise FreshPreflight(str(error)) from error
                                with seat._scoped_destination(resume=False, pool=pool, harness=selected.harness):
                                    seat._relaunch_down()
                            else:
                                with seat._scoped_destination(resume=False):
                                    seat._relaunch_down()
                        except FreshPreflight as error:
                            if getattr(seat, '_retirement_attempted', False):
                                raise
                            if _release_preflight(seat, claimed_transition, error):
                                not_started(PREFLIGHT_REFUSED)  # proved: nothing ended; a clearance's is final
                            return
                        if refused_relaunch := seat.relaunch_refused():
                            raise ShipError(refused_relaunch)
                        if selection or returning:
                            with seat._starting_on(pool):
                                seat._up(resume=False)
                        else:
                            seat._up(resume=False)
                finally:
                    seat.bound_handoff = None
                settled = settle_use(seat, use, 'done')
                # This route's own success: settle_use saved this very use done (it returns the use unchanged when
                # the record is no longer its own or the save failed, whatever another writer left on disk).
                own_success = settled is not use and settled.get('phase') == 'done'
                line, use = handoff_refresh_words('done', seat, settled)
                after.append((desk, line))
                if own_success:  # its own delivery hold ends now, so that the successor's deliveries go on at once
                    delivery_hold.settle_success(runtime, seat.name, request=settled['order'],
                                                 handoff=settled['handoff'], old_launch=old_launch, counted=True)
        except BaseException as error:
            if use is not None and use.get('phase') == 'starting':
                if claimed_transition is None:  # nothing was claimed or ended
                    not_started(RECORD_UNREADABLE, busy=isinstance(error, (ship_locks.Busy, BusyHeld)))
                else:  # the stop or the start failed after the claim: spent, held and shown
                    line, use = handoff_refresh_words(
                        'failed', seat, settle_use(seat, use, 'failed', state=handoff_refresh_state(seat, use)))
                    after.append((_desk(seat), line))
            raise
        finally:
            for desk, line in after:
                if desk is not None and line:
                    from .handoff_refresh import _tell
                    _tell(post.Store(runtime), desk, line)  # best effort: the use record keeps it for the status line
    except BusyHeld:
        raise  # its words are the whole hold; nothing of the journal changes
    except _ClaimDeferred:
        return  # another caller holds the seat's transition: the next pass looks again, and nothing here changed
    except UnfinishedStart as held:  # before any claim: nothing is claimed or ended, and the reading is not unknown
        try:
            with post.admission(runtime, seat.name):
                try:
                    data = load(runtime, seat.name) or new()
                except ShipError:
                    return
                data['reason'] = str(held)
                save(runtime, seat.name, data)
        except ship_locks.Busy:
            return  # its post busy: nothing saved, and the next pass looks again
    except (OSError, ShipError) as error:
        if isinstance(error, ship_locks.Busy) and not lifecycle_taken and armed(runtime, seat.name):
            raise BusyHeld('fresh start', 'fresh start') from None  # before the claim: nothing saved or ended
        with post.admission(runtime, seat.name):
            try:
                data = load(runtime, seat.name) or new()
            except ShipError:
                return  # unreadable/unsupported journal remains visibly unknown via status()
            data['reason'] = str(error)
            data['reading_unknown'] = True
            if data.get('source') and 'rewritten' in str(error):
                data['error'] = str(error)
            if not isinstance(error, ship_locks.Busy):
                unreadable_clearance(seat, data, post.Store(runtime))  # a reported clearance is decided, never retried
            save(runtime, seat.name, data)


def _release_preflight(seat, written, error):
    """Clear only the transition this tick wrote, when the refusal is proved and that same launch is still up.

    The witness is part of the transition. A mismatch, another session, a launch that is not that source, or a
    seat that is down leaves the transition. A failure to read or write it leaves it too. This does not mark
    the reading unknown.
    """
    if not isinstance(written, dict) or getattr(seat, '_retirement_attempted', False):
        return
    try:
        with post.admission(seat.ship.runtime, seat.name):
            data = load(seat.ship.runtime, seat.name)
            if not isinstance(data, dict) or not isinstance(data.get('transition'), dict):
                return
            live = data['transition']
            if any(live.get(key) != written.get(key) for key in ('source', 'generation', 'handoff', 'witness')):
                return
            if not live_identity(seat) or key_for(seat.launched()) != written.get('source') or not seat.is_up:
                return
            data['transition'] = None
            data['reason'] = str(error)
            if (data.get('attestation') or {}).get('form') == 'clearance':
                withdraw_clearance(seat, data, PREFLIGHT_REFUSED)  # a proved refusal is terminal for a clearance arm
            save(seat.ship.runtime, seat.name, data)
            return True
    except (OSError, ShipError):
        return False
    return False


# Fixed words of the automatic start's refusals and of the requester's one wake (break_alert): never a message's text.
RECORD_CHANGED = 'record changed during fresh check; waiting for stable proof'
RECORD_UNREADABLE = 'its record cannot be read, so its break cannot be proved'
TURN_UNPROVED = 'its turn cannot be proved ended'
NOTICE_FAILED = 'the notice before its fresh start could not be posted'
PREFLIGHT_REFUSED = 'its start was refused before the stop'
USED = 'its request already has a fresh start record'
GATE_WORD = 'the gate did not prove its break'
NO_DESK = 'the ship has no single desk for its notice'
CLEARANCE_STALE = 'its handoff and clearance are no longer in its last turn'
STALE_REASONS = frozenset({'readiness stale; prepare a new handoff and renew readiness', CLEARANCE_STALE})
FIXED_WORDS = frozenset({RECORD_CHANGED, RECORD_UNREADABLE, TURN_UNPROVED, NOTICE_FAILED, PREFLIGHT_REFUSED, USED,
                         GATE_WORD, NO_DESK, CLEARANCE_STALE, CUSTOM_WORD, REPORT_EARLY, *LAPSE_WORDS,
                         'its handoff and clearance are not proved posted from this turn',
                         'more than one report on its request'})


def fixed_word(reason) -> str:
    """A refusal in the ship's fixed words: an arming word or one of FIXED_WORDS as it is, any other as GATE_WORD."""
    return reason if reason in ARM_UNCERTAINTIES or reason in FIXED_WORDS else GATE_WORD


def withdraw_clearance(seat, data, reason) -> None:
    """A clearance arm whose break was refused or could not be proved: terminal. Nothing stays armed or attested on its
    words and it is never started by itself later; the reservation stays for the explicit and counted manual routes;
    the requester is told once (_break) in fixed words. The caller holds the seat's post and saves the journal."""
    intent = data.get('attestation') or {}
    request = _request(seat.name, data)
    data.update(ready=None, attestation=None)
    for key in ('manual', 'manual_revision', 'witness'):
        data.pop(key, None)
    if request is None or not data.get('reserved') or not isinstance(intent.get('report'), str):
        return
    data['clearance'] = dict(data.get('clearance') or {}, request=request.id, handoff=data['reserved'])
    _break(data, request=request.id, handoff=data['reserved'], report=decode(intent['report']).id, outcome='refused',
           word=fixed_word(reason), issuer=post.SHIP)


def _desk(seat):
    """The one desk that takes the ship's notices of another seat's fresh start, or None."""
    desks = [spec.name for spec in seat.ship.seats.values() if spec.role == 'desk' and spec.name != seat.name]
    return desks[0] if len(desks) == 1 else None


def begin_use(seat, data, start):
    """(use, None) for this automatic start, its before line made and its record saved; or (None, reason). A use is
    keyed by its order: an existing one, whatever its phase (a manual start's, or an earlier refusal of this route), is
    never overwritten, and this route then holds."""
    from . import handoff_refresh
    request = _request(seat.name, data)
    if request is None or not data.get('reserved'):
        return None, GATE_WORD
    if any(use.get('order') == request.id for use in handoff_refresh.records(seat.ship.runtime)):
        return None, USED
    before = handoff_refresh.before_line(seat.name, data['reserved'], at=start, order_id=request.id,
                                         count=data['count'])
    use = dict(version=1, seat=seat.name, order=request.id, handoff=data['reserved'], phase='starting',
               at=start.isoformat(), launch=launch_key(seat), why='compactions', count=data['count'],
               actor=post.SHIP, route='compaction', notices=[before])
    handoff_refresh._save(seat.ship.runtime, use)
    return use, None


def own_use(seat, use) -> bool:
    """Whether the persisted use is still exactly the record this route last wrote. A missing, changed or unreadable
    record is someone else's, or unknown: it is never overwritten, recreated, settled or removed."""
    from . import handoff_refresh
    try:
        target = handoff_refresh.folder(seat.ship.runtime) / f"{use['order']}.json"
        return json.loads(target.read_text()) == use
    except (OSError, ValueError, KeyError, TypeError):
        return False


def settle_use(seat, use, phase, *, unspent=None, state=None):
    """This route's own use, settled, only while the persisted record is still exactly the one it wrote (own_use); a
    record that is not is left as it is, and the use returned unchanged. Best effort: the status line still reads the
    journal's reason."""
    from . import handoff_refresh
    if not own_use(seat, use):
        return use
    settled = dict(use, phase=phase)
    if unspent is not None:
        settled['unspent'] = unspent
    if state is not None:
        settled['state'] = state
    try:
        handoff_refresh._save(seat.ship.runtime, settled)
    except Exception:
        return use
    return settled


def drop_use(seat, use) -> None:
    """Remove this route's own use, only while it is still exactly the record it wrote: never another's."""
    from . import handoff_refresh
    if own_use(seat, use):
        try:
            (handoff_refresh.folder(seat.ship.runtime) / f"{use['order']}.json").unlink()
        except OSError:
            pass


def handoff_refresh_state(seat, use) -> str:
    from . import handoff_refresh
    try:
        store = post.Store(seat.ship.runtime)
        return handoff_refresh._state(seat, store, store.get(use['handoff']))
    except Exception:
        return 'Its state cannot be read. Do not start it until its state has been checked.'


def handoff_refresh_words(kind, seat, use, why=None):
    """(line, use): the desk's line after this route's start, in the counted act's own fixed words, kept in the use
    as saved."""
    from . import handoff_refresh
    start, now = __import__('datetime').datetime.fromisoformat(use['at']), post.now()
    if kind == 'done':
        line = handoff_refresh.started_unconfirmed(seat.name, start, now)
    elif kind == 'failed':
        line = handoff_refresh.failed_line(seat.name, use.get('state') or '', start, now)
    else:
        why = fixed_word(why if why is not None else use.get('state'))
        line = f"{handoff_refresh.stayed_line(seat.name, why)} Handoff {use['handoff']} was not used."
    line += f" (request {use['order']}, {handoff_refresh.given('compactions', use.get('count'))})"
    if not own_use(seat, use):
        return line, use  # not this route's record any more: the line is still told, and the record left alone
    kept = dict(use, notices=[*(use.get('notices') or []), line])
    try:
        handoff_refresh._save(seat.ship.runtime, kept)
    except Exception:
        return line, use
    return line, kept


# Only the stable live fresh branch below can produce this pending reason.
_FRESH_PENDING = 'new conversation not yet joined'
_REACTIVE_HOLD = 'compaction count unknown: reactive-compact held'


def fresh_record_status(seat, data):
    """A fresh launch cannot use its predecessor's cached count; no journal is changed."""
    try:
        launched = seat.launched()
        if (launched is None or launched.resume is not None
                or key_for(launched) == (data or {}).get('source_launch')):
            return None
        if record_owner.launch_reader(launched) != seat.spec.harness or not live_identity(seat):
            return 'current fresh launch identity not proved', False
        joined = seat.join()
        if seat.launched() != launched:
            return 'launch changed during compaction read', False
        if joined.record is None:
            if joined.reason == 'no record yet':
                return _FRESH_PENDING, True
            return joined.reason or 'current record join unknown', False
        prior = (data or {}).get('source') or {}
        if str(joined.record) in launched.records_before or str(joined.record) == prior.get('record'):
            return 'fresh launch has not proved a new native origin', False
        return 'awaiting compaction observation for the new conversation', False
    except (OSError, ValueError, TypeError, KeyError, ShipError):
        return 'current launch/record identity unreadable', False


def _asks(seat) -> bool:
    """Whether the ship asks this seat for its handoff on a count by itself (auto_refresh)."""
    from . import auto_refresh
    try:
        return auto_refresh.eligible(seat)
    except Exception:
        return False


_asks.suffix = '; it is not asked for a handoff on a count'


_ROW_SHAPE_CHECKS = frozenset({
    'unknown native data-flow metadata', 'unknown native history', 'unknown title bookkeeping',
    'unknown history suppression', 'unknown compaction boundary', 'row shape',
    *(f'unknown automatic compaction boundary ({check})' for check in (
        'row fields', 'fixed row values', 'organisations cover start', 'metadata fields',
        'artifact read versions', 'precomputed form', 'discovered tools', 'preserved messages shape')),
})
_ROW_LABELS = frozenset({
    'ai-title', 'assistant', 'data-flow-incomplete', 'data-flow-records', 'derived-from', 'history-suppression',
    'queue-operation', 'system', 'system compact_boundary', 'system turn_duration', 'user',
})


_DATA_FLOW_ITEMS = 'unknown native data-flow metadata ('


def _summary_reason(reason: str) -> str:
    """Project the journal's fixed history reason for status and alerts."""
    prefix = 'native compaction history refused at '
    if reason.startswith(prefix):
        label, _, check = reason[len(prefix):].partition(' row: ')
        if check.startswith(_DATA_FLOW_ITEMS):
            check = check.partition(' (')[0]  # a refused data-flow row's item kinds stay in qd watch's detail
        if check in _ROW_SHAPE_CHECKS:
            words = 'its record has a row of a kind the ship does not know yet'
            return f'{words} [{label}]' if label in _ROW_LABELS else words
    return reason


def display_status(raw: str) -> str:
    """Render only the count states that travel unchanged through status JSON."""
    if raw == f'compaction count pending: {_FRESH_PENDING}':
        return 'Waiting for the first message to count compactions'
    prefix = 'compaction count unknown: '
    if raw.startswith(prefix) and raw != _REACTIVE_HOLD:
        return 'Cannot count compactions from this record yet · ' + raw[len(prefix):]
    return raw


def status(seat, *, alerts_only=False, summary=False):
    """Read the journal for detailed watch, summary status or actionable status-line entries."""
    threshold = seat.spec.fresh_after_compactions
    try:
        from .harness import admission_keys
        if admission_keys.trial_context(seat.ship):
            from .harness.claude_trial_proof import visible_hold
            if visible_hold(seat, seat.launched()):
                return _REACTIVE_HOLD
        data = load(seat.ship.runtime, seat.name)
    except ShipError as error:
        return str(error)
    claimed = data is not None and data['transition'] is not None
    if data and not claimed and not data.get('ready') and (manual := manual_status(seat, data)):
        return manual
    if not threshold:
        if claimed:
            return 'compaction automation disabled; transition already claimed'
        if alerts_only or (threshold is None and data is None):
            return None
        return 'compaction automation disabled'
    fresh = fresh_record_status(seat, data)
    if fresh is not None:
        reason, pending = fresh
        if pending and alerts_only and not claimed:
            return None
        label = f"compaction count {'pending' if pending else 'unknown'}: {reason}"
        if not pending and _asks(seat):
            label += _asks.suffix
        return f'fresh transition claimed; {label}' if claimed else label
    if data is None or data.get('error') or data.get('reading_unknown') or data.get('count') is None:
        reason = data['reason'] if data else 'awaiting current record'
        if summary:
            reason = _summary_reason(reason)
        if claimed:
            label = 'fresh transition claimed; compaction count unknown'
            return label if alerts_only else f'{label}: {reason}'
        return f'compaction count unknown: {reason}' + (_asks.suffix if _asks(seat) else '')
    count = data['count']
    if claimed:
        detail = 'fresh transition claimed; waiting for proved successor'
    elif count >= threshold:
        detail = data.get('manual') or data['reason']
    elif alerts_only:
        return None
    else:
        detail = 'below compaction threshold'
    if not alerts_only and isinstance(data.get('sizes'), list):
        verdicts = [item.get('verdict') for item in data['sizes'] if isinstance(item, dict)]
        if small := verdicts.count('small'):
            detail += f' · {small} small skipped'
        for reason in ('unknown model', 'unknown window', 'unknown size'):
            if unknown := verdicts.count(reason):
                detail += f' · {unknown} counted with {reason}'
        if not summary:
            detail += _held_detail(seat, data)
    return f'compactions {count}/{threshold}: {detail}'
