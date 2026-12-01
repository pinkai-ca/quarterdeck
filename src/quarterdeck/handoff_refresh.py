"""One fresh start of a seat on the handoff it posted in answer to an exact request (the refresh rule).

`qd refresh SEAT ORDER` reaches here only through the service. ORDER is the request someone posted to the seat,
with SUBJECT; the seat answered by posting its handoff as an order to itself replying to ORDER, then a report on
ORDER to ship whose lines are exactly LINES for its kind. A seat whose declaration does not set refresh = true is
refused. The act runs once for a request and its handoff, keeps every hold of the ship, and lifts only the
waiting-input checks the rule lifts: the queue, waiting or Remote Control input, the box, and the seat's own
background tools and watch. It never retries, and it asks the seat for nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import re

from . import post, post_dir
from .ship import ShipError

SUBJECT = 'Prepare your handoff for a fresh start'
WAIT_SECONDS = 8.0  # a request the service takes up later than this is refused, never applied
LOSSES = ('input still waiting in its window (keyboard, phone or a published page), a draft in its box, its own '
          'unfinished background work and its inbox watch, and the thread of the old conversation')
STATES = ('none open', 'finished')
OFFICE = ('Public release', 'Message sent in his name', 'Change on one of his accounts', 'File handed to a door')
HANDOFF = re.compile(r'Handoff: (ord-[A-Za-z0-9-]+)')
HANDED = re.compile(r'Handed on: (ord-[A-Za-z0-9-]+) to ([a-z0-9][a-z0-9-]*)')
# Delivery results that leave a message where the new conversation carries it once, or settled for good: delivered
# and watch are in the old conversation before its handoff, launch was carried by an earlier start, and withheld is
# never typed. Every other result (none yet, pending, typed, blind, queued, uncertain, unacted, abandoned,
# not-in-closed-record, resend) is in flight or unproved, and a queued report or answer is not carried as open.
SETTLED = ('delivered', 'watch', 'launch', 'withheld')
UNSETTLED_AFTER = timedelta(minutes=10)  # longer than any stop and start: the act is over


def folder(runtime):
    return runtime / 'post' / 'refresh'


def records(runtime) -> list[dict]:
    """Every use, one file per request; an unreadable one counts as used and is shown."""
    found = []
    try:
        names = sorted(path.name for path in folder(runtime).iterdir() if path.suffix == '.json')
    except FileNotFoundError:
        return []
    for name in names:
        try:
            found.append(json.loads(post_dir.read_bytes(folder(runtime) / name, limit=4096)))
        except (OSError, ValueError, ShipError):
            found.append(dict(order=name[:-5], seat='unknown', phase='unknown'))
    return found


def _open_use(use, seat) -> bool:
    """A failed, unsettled or unreadable use still holds its seat and alerts, until the records prove it over: a
    later launch of the seat recorded and up, or the very same old launch still running with no start pending."""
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
        return not (old and not relaunch_intent.pending(seat) and process_alive(launched.pid, launched.start))
    except Exception:
        return True


def _save(runtime, data):
    post_dir.ensure_directory(folder(runtime))
    post_dir.replace_bytes(folder(runtime) / f"{data['order']}.json", (json.dumps(data) + '\n').encode())


def status(ship, seat_of) -> list[str]:
    """The status line's words: a start under way, or one that failed or is unsettled, never any handoff content."""
    lines = []
    for data in records(ship.runtime):
        if data.get('seat') not in ship.seats:
            lines.append(f"a fresh start record {data.get('order')} cannot be read; every refresh is refused")
            continue
        if not _open_use(data, seat_of(data['seat'])):
            continue
        if data.get('phase') == 'starting':
            try:
                old = (post.now() - datetime.fromisoformat(data['at'])).total_seconds() > 120
            except (KeyError, TypeError, ValueError):
                old = True
            lines.append(f"{data['seat']} fresh start on handoff {data.get('handoff')} unsettled since {data.get('at')}: "
                         f"the service stopped during it; read qd watch {data['seat']}" if old else
                         f"{data['seat']} starting fresh on handoff {data.get('handoff')}; may lose {LOSSES}")
        elif data.get('phase') in ('failed', 'unknown'):
            lines.append(f"{data['seat']} fresh start on request {data['order']} failed: {data.get('state', 'its state is unknown')}")
    return lines


def request_text(person: bool) -> str:
    """The fixed words of the request, posted with subject SUBJECT by whoever takes the step."""
    lines = ([f'{kind}: none open | finished' for kind in OFFICE] if person else
             ['Protected work: none open | finished',
              "Handed on: none (or one line 'Handed on: ORDER to SEAT' for each order another seat acknowledged)"])
    return ('You will be started fresh, on a new conversation, after you answer this. Do both steps below in this '
            'same turn, as its last work, and start nothing else. 1. Post your handoff as an open order to yourself, replying to this '
            'order: what you have in hand and the next steps. Put nothing private in it: no private message, page '
            'comment, draft, account detail or secret. 2. Then report on this order to ship with exactly these lines, '
            'choosing one value in each:\nHandoff: <the id of the order you just posted>\n' + '\n'.join(lines) +
            '\n3. End your turn. A later turn makes this handoff stale.')


def _statement(report, person: bool, ship, store, seat):
    """The handoff id and why the statement does not count, or None. The ship's own records decide."""
    lines = report.body.strip().split('\n')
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


def stale(state, handoff_at, report_at) -> bool:
    """Whether the handoff and report are not both in the last turn the record proves, after its input, with no
    input after them: started <= input <= handoff <= report <= ended, with no allowance. A turn the reader leaves
    unproved, begun by a notice and not by input, is not seen here (a known gap, reported)."""
    last, given = state.completed_turns[-1] if state.completed_turns else None, state.last_input_at
    return (last is None or last.started is None or last.ended is None or not last.timed or given is None
            or not (last.started <= given <= handoff_at <= report_at <= last.ended))


def check(service, seat, order_id, store, *, own=None):
    """(handoff, why) for this request: why is None only when every check passes. ``own`` is this act's own saved
    use, which its last check does not count against itself."""
    from . import compaction, fresh_handoff, pending, recovery, refusal, relaunch_intent, resting_failover, write_bound
    from .post import Attempts
    from .door import Door
    if not seat.spec.refresh:
        return None, 'its declaration does not set refresh = true'
    uses = [use for use in records(service.runtime) if use.get('order') != own]
    if any(use.get('seat') not in seat.ship.seats for use in uses):
        return None, 'a fresh start record cannot be read'
    try:
        order = store.get(order_id)
    except ShipError:
        return None, f'request {order_id} does not exist'
    if (order.kind, order.to, order.subject) != ('order', seat.name, SUBJECT) or order.sender == seat.name:
        return None, f'{order_id} is not a request to {seat.name} with the subject "{SUBJECT}"'
    if any(use.get('order') == order_id for use in uses):
        return None, f'request {order_id} was already used'
    if any(use.get('seat') == seat.name and _open_use(use, seat) for use in uses):
        return None, f'an earlier fresh start of {seat.name} failed or is unsettled'
    reports = [reply for reply in store.replies(order) if reply.kind == 'report']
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
    if ((handoff.kind, handoff.sender, handoff.to, handoff.re) != ('order', seat.name, seat.name, order.id)
            or not (order.at <= handoff.at <= report.at) or not store.is_open(handoff)):
        return None, f'{handoff_id} is not its open handoff posted in answer to {order_id}'
    newest = max((message for message in store.all() if (message.kind, message.sender, message.to)
                  == ('order', seat.name, seat.name) and store.is_open(message)), key=lambda m: (m.at, m.id))
    if newest.id != handoff_id:
        return None, f'{handoff_id} is not its newest open order to itself, so a recovery would carry another'
    if any(use.get('handoff') == handoff_id for use in uses):
        return None, f'handoff {handoff_id} was already used'
    if handoff_id in refusal.excluded(service.runtime, seat.name):
        return None, f'its provider refused its conversation at {handoff_id}'
    launched = seat.launched()
    if launched is None or not seat.is_up or datetime.fromisoformat(launched.at) > order.at:
        return None, 'the request is not addressed to the launch that runs now'
    record = seat.record()
    if record is None:
        return None, 'its record is not joined to this launch'
    try:
        state = seat.harness.state(record)
    except OSError:
        state = None
    if state is None or state.turn_open is not False or not state.completed_turns:
        return None, 'its turn is open or cannot be read'
    if stale(state, handoff.at, report.at):
        return None, ('its handoff is stale: its handoff and report are not both in its last turn, after that '
                      "turn's input, with no turn or input after them")
    screen = Door(seat).screen()
    if screen is None or screen.working is not False:
        return None, 'its screen cannot be read, or shows a turn'
    attempts = Attempts(service.runtime)  # this launch's: an earlier launch's were carried when this one began
    since = datetime.fromisoformat(launched.at)
    current = [one for one in attempts.all() if one.seat == seat.name and datetime.fromisoformat(one.at) >= since]
    if any(result not in SETTLED for result in attempts.latest(seat.name, attempts=current).values()):
        return None, 'a delivery to it is in progress, queued or not confirmed'
    if pending.active(seat):
        return None, 'a delivery to it is in progress'
    held = (recovery.held(seat) or (write_bound.path(service.runtime, seat.name).exists() and 'its write bound')
            or (relaunch_intent.pending(seat) and 'a relaunch of it is pending')
            or (compaction.lifecycle_pending(service.runtime, seat.name) and 'a compaction start of it is pending')
            or (fresh_handoff.active(service.runtime, seat.name) and 'a conversation handoff of it is staged')
            or (refusal.launch_key(seat) in [event.get('launch') for event in refusal.load(service.runtime, seat.name)]
                and 'its provider refused this conversation'))
    if held:
        return None, f'it is held: {held}'
    resting_failover.require_clear(seat)
    from . import request_queue
    for path in sorted((service.runtime / 'requests').glob('*.json')):
        try:
            if request_queue.load(path).get('caller') == seat.name:
                return None, 'a request it filed is still open'
        except (OSError, ValueError, ShipError):
            return None, 'the open requests cannot all be read'
    return handoff, None


def act(service, data) -> str:
    """The service's one fresh start for this request. Its answer begins 'refused:' only while nothing has begun."""
    from . import compaction, relaunch_intent
    name, order_id = data['seat'], data['order']
    created = (getattr(service, 'request_metadata', None) or {}).get('created_at')
    try:
        age = (post.now() - datetime.fromisoformat(created)).total_seconds()
    except (TypeError, ValueError):
        age = None
    if age is None or not 0 <= age <= WAIT_SECONDS:
        return f'refused: {name}: the service did not take up this refresh within {WAIT_SECONDS:.0f}s; it is never applied later; nothing was ended'
    seat = service.seat(name)
    store = service.store
    desks = [spec.name for spec in seat.ship.seats.values() if spec.role == 'desk']
    if len(desks) != 1:
        return f'refused: {name}: the ship has {len(desks)} desk seats, and its notices need exactly one; nothing was ended'
    desk = desks[0]
    with seat._lifecycle():
        handoff, why = check(service, seat, order_id, store)
        if why is not None:
            return f'refused: {name}: not started fresh on request {order_id}: {why}; nothing was ended'
        use = dict(version=1, seat=name, order=order_id, handoff=handoff.id, phase='starting',
                   at=post.now().isoformat(), launch=compaction.key_for(seat.launched()))
        _save(service.runtime, use)  # one use, saved before the notice and the stop
        try:
            store.new('report', post.SHIP, desk, f'{name} starts fresh now on request {order_id}, on its handoff '
                      f'{handoff.id}. It may lose {LOSSES}.')
        except Exception as error:
            _save(service.runtime, {**use, 'phase': 'refused', 'state': 'the notice could not be posted'})
            return f'refused: {name}: the notice before its fresh start could not be posted ({error}); nothing was ended'
        _, why = check(service, seat, order_id, store, own=order_id)  # again, as late as it can be
        if why is not None:
            _save(service.runtime, {**use, 'phase': 'refused', 'state': why})
            _tell(store, desk, f'{name} was NOT started fresh on request {order_id}: {why}. Nothing was ended.')
            return f'refused: {name}: not started fresh on request {order_id}: {why}; nothing was ended'
        seat.bound_handoff = handoff.id
        try:
            with relaunch_intent.section(service, seat, 'refresh', resume=False):
                proof = seat._fresh()
        except Exception as error:
            state = _state(seat, store, handoff)
            _save(service.runtime, {**use, 'phase': 'failed', 'state': state})
            _tell(store, desk, f'{name}: its fresh start on request {order_id} failed: {error}. {state}')
            return f'failed: {name}: its fresh start on request {order_id} failed after it began: {error}. {state}'
        finally:
            seat.bound_handoff = None
        _save(service.runtime, {**use, 'phase': 'done'})
        _tell(store, desk, f'{name} started fresh on request {order_id}: {proof.splitlines()[0]}')
        return proof


def _state(seat, store, handoff) -> str:
    """The seat's state after a failed start, in words that never raise and name no unproved next step."""
    try:
        launched, up = seat.launched(), seat.is_up
        if up and launched is not None:
            return f'A program runs in {launched.pane}. Read qd watch {seat.name} before any other step.'
        kept = ' Its handoff is still open.' if store.is_open(handoff) else ''
        return f'It is down. Do not start it until its state has been checked.{kept}'
    except Exception:
        return 'Its state cannot be read. Do not start it until its state has been checked.'


def _tell(store, desk, text):
    try:
        store.new('report', post.SHIP, desk, text)
    except Exception:
        pass  # the status line still shows the result
