"""Retire one unanswered ship request with the spent launch, before either opening."""

from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import re

from . import compaction, delivery_hold, handoff_refresh, post
from .ship import ShipError


OVERTAKEN = 'Handoff request overtaken by a move from a spent subscription.'
HELD = 'spent move held: the unanswered handoff request or its retirement could not be verified'


def _require(ok):
    if not ok:
        raise ShipError(HELD)


def _stamp(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _clear(seat, store, request, report=None):
    """The store and the sender's unfiled messages are separate evidence, even under admission."""
    replies = store.replies(request)
    if not store.reply_inventory_complete() or replies != ([report] if report else []):
        return False
    return not any(m.re in (request.id, request.short) or report and m.id == report.id
                   for m in post._own_drops(seat.ship.runtime, seat.name, strict=True))


def _evidence(seat, order, launch=None):
    runtime, name = seat.ship.runtime, seat.name
    journal = compaction.load(runtime, name)
    if journal is not None:
        _require(not any(journal.get(k) is not None for k in ('reserved', 'handoff_digest', 'manual_attestation'))
                 and journal['request'] in (None, order.to_json()))
        if launch is not None and journal['request'] is not None:
            _require(journal['source_launch'] == compaction.key_for(launch))
        # Disarming changes the reason. Only the journal's identity and request must survive unchanged.
        journal = [journal[k] for k in ('generation', 'source_launch', 'request', 'protocol_requests')]
    return _stamp([journal, delivery_hold.load(runtime, name)])


def unanswered(seat, launch, store, order):
    if (not launch or post.id_sender(order.id) != post.SHIP or not handoff_refresh.ship_request(order) or order.due is not None or order.speed is not None
            or not datetime.fromisoformat(launch.at) <= order.at <= post.now()
            or not _clear(seat, store, order)):
        return None
    return dict(request=order.id, digest=delivery_hold.digest(order), pid=launch.pid, start=launch.start,
                at=launch.at, pool=launch.pool, program=launch.harness,
                hold=_evidence(seat, order, launch))


def bind(seat, intent):
    """Save the precise closing post with the destination. No publication until the source has ended."""
    pending = seat._spent_request
    _require(post.admission_owner(seat.ship.runtime, seat.name) is not None)
    store = post.Store(seat.ship.runtime)
    with post.reading_pass(store=store, fresh=True):
        request = store.get(pending['request'])
        _require(unanswered(seat, seat.launched(), store, request) == pending)
        report = store.prepare('report', seat.name, post.SHIP, OVERTAKEN, re=request)
    intent['spent'] = dict(source=pending, destination=intent['destination'], report=report.to_json())
    intent['spent_digest'] = _stamp(intent['spent'])
    _require(valid(intent))


def valid(intent):
    """Only a fresh subscription crossing can carry this fixed report. No free-form post on replay."""
    try:
        saved = intent['spent']
        source = saved['source']
        report = post.Message.from_json(saved['report'])
        return (intent['kind'] in ('failover', 'relaunch') and intent['departure'] == 'limit'
                and not intent['resume'] and 'explicit_pool' not in intent and not intent.get('pool_once')
                and saved.keys() == {'source', 'destination', 'report'} and _stamp(saved) == intent['spent_digest']
                and saved['destination'] == intent['destination']
                and source.keys() == {'request', 'digest', 'pid', 'start', 'at', 'pool', 'program', 'hold'}
                and source['program'] == intent['source_program'] != intent['destination']['harness']
                and isinstance(source['pool'], str) and source['pool'] and source['pool'] != intent['destination']['pool']
                and type(source['pid']) is int and source['pid'] > 0 and source['start'].isdigit()
                and source['at'] == intent['before'] and datetime.fromisoformat(source['at']) <= report.at
                and source['request'].startswith('ord-')
                and post.id_sender(source['request']) == post.SHIP
                and all(re.fullmatch('[0-9a-f]{64}', source[k]) for k in ('digest', 'hold'))
                and report.id.startswith(report.at.strftime('rep-%Y%m%d-%H%M-'))
                and post.id_sender(report.id) == intent['seat']
                and saved['report'] == post.Message(report.id, 'report', intent['seat'], post.SHIP,
                                                     report.at, OVERTAKEN, re=source['request']).to_json())
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return False


def _check(seat, saved, report):
    from . import fresh_handoff, pending
    runtime, name = seat.ship.runtime, seat.name
    source = saved['source']
    store = post.Store(runtime)
    with post.reading_pass(store=store, fresh=True):
        request = store.get(source['request'])
        _require(request.to == name and handoff_refresh.ship_request(request)
                 and delivery_hold.digest(request) == source['digest']
                 and datetime.fromisoformat(source['at']) <= request.at <= report.at
                 and not any(m.kind == 'order' and m.sender != name and m.subject == handoff_refresh.SUBJECT
                             and m.id != request.id and (store.is_open(m) or m.at >= datetime.fromisoformat(source['at']))
                             for m in store.for_seat(name)))
        filed = post._same_stored(store, report, saved['report'])
        _require(filed in (None, 'same') and _clear(seat, store, request, report if filed else None))
        _require(_evidence(seat, request) == source['hold'] and not pending.active(seat)
                 and not fresh_handoff.active(runtime, name) and not handoff_refresh.compaction_hold(runtime, name))
        return filed == 'same'


def settle(seat, intent):
    """A cut after the write sees the exact saved report. A different closure never counts."""
    from . import quota, relaunch_intent
    runtime, name = seat.ship.runtime, seat.name
    saved = intent['spent']
    pool = saved['destination']['pool']
    source = saved['source']
    _require(post.admission_owner(runtime, name) is not None and seat.launched() is None and seat.retiring() is None
             and seat.session.human is False and seat.spec.role != 'hand'
             and seat.declaration.for_pool(pool).harness == saved['destination']['harness']
             and source['pool'] in quota.subscriptions(seat)
             and seat.declaration.for_pool(source['pool']).harness == source['program']
             and quota.between_subscriptions(seat, pool))
    actual = relaunch_intent.read(runtime, relaunch_intent.path(runtime, name).name, {name})
    _require(relaunch_intent._strictly_equal(actual, intent))
    report = post.Message.from_json(saved['report'])
    with post.suspend_reading():
        if not _check(seat, saved, report):
            post.Store(runtime).write(report)
            _require(_check(seat, saved, report))


@contextmanager
def recovering(seat, intent):
    """Finish owns the lifecycle. Take admission through the decision just as the original move did."""
    from . import launch_teardown, subscription_break, trusted_files
    source = intent['spent']['source']
    with seat._transition(), subscription_break.carrying(seat, None, historical=True):
        seat._admit_transition()
        try:
            with (seat.trusted / trusted_files.ENDED_LAUNCH).open('rb') as stream:
                raw = stream.read(launch_teardown.BOUND + 1)
        except OSError:
            raise ShipError(HELD) from None
        ended = launch_teardown.ended_identity(raw, datetime.fromisoformat(source['at']), launch_teardown.STRENGTHENED)
        _require(ended == (source['pid'], source['start']))
        settle(seat, intent)
        yield
