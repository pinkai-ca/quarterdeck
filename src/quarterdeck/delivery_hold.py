"""Ordinary deliveries held between a seat's qualifying handoff and its fresh start.

When a seat publishes the handoff that answers its own open refresh or compaction request, the post admission arms a
hold for that seat, bound to the request, the handoff's id and bytes, the seat's launch and the machine's boot. For
ten minutes from that publication, ordinary posts to the seat are held from every delivery route (the door, a resend,
the inbox watch and its wake): none opens an attempt, and the fresh start carries every one of them, open, in the
successor's index. Ship messages and alarms keep their own route. An attempt already in flight goes on.

The hold ends at its deadline, by `qd fresh --cancel`, when the boot or the seat's launch changes, or when a fresh
start takes it over into its own launch and then records the successor (done) or fails (failed). Ordinary delivery
then resumes by its own arrival and retry paths. A handoff arms one hold at most: it never reopens one. A hold file
that cannot be read holds nothing and authorizes no fresh start; the status line says so.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

from . import durable
from .ship import ShipError

VERSION = 1
HOLD = timedelta(minutes=10)
STATES = ('holding', 'taken', 'expired', 'cancelled', 'failed', 'done')
ENDED = ('expired', 'cancelled', 'failed', 'done')
USED_KEPT = 32  # the handoffs a seat has armed holds with, newest last: none arms a second
LINE = '{seat}: deliveries held for fresh start'
UNREADABLE = '{seat}: delivery hold unreadable; deliveries go on and it authorizes no fresh start'
HELD_DETAIL = 'held for its fresh start; carried by the successor'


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


def load(runtime, seat) -> dict | None:
    try:
        data = json.loads(path(runtime, seat).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ShipError('delivery hold unreadable') from error
    keys = ('request', 'handoff', 'digest', 'boot', 'at', 'until', 'state')
    if (not isinstance(data, dict) or data.get('version') != VERSION or data.get('seat') != seat
            or any(not isinstance(data.get(key), str) for key in keys) or data['state'] not in STATES
            or not isinstance(data.get('launch'), dict) or not isinstance(data.get('used'), list)
            or any(not isinstance(item, str) for item in data['used'])):
        raise ShipError('delivery hold unreadable')
    try:
        datetime.fromisoformat(data['at']), datetime.fromisoformat(data['until'])
    except ValueError as error:
        raise ShipError('delivery hold unreadable') from error
    return data


def save(runtime, seat, data) -> None:
    target = path(runtime, seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, json.dumps(data, sort_keys=True) + '\n')


def arm(runtime, store, message, request, *, now) -> dict | None:
    """Under the seat's post admission, before the handoff is published: a prepared hold, effective only once that
    exact handoff is in the store (active() checks it). Single use: a handoff that armed a hold never arms another."""
    seat = message.to
    try:
        prior = load(runtime, seat)
    except ShipError:
        return None  # an unreadable hold is never overwritten by a guess
    used = list(prior['used']) if prior else []
    if message.id in used or prior and prior['state'] == 'taken':
        return None  # single use; a start that took a hold over keeps it until it ends
    current_launch = launch(runtime, seat)
    if current_launch is None or not all(current_launch.values()):
        return None
    data = dict(version=VERSION, seat=seat, request=request.id, handoff=message.id, digest=digest(message),
                launch=current_launch, boot=boot() or '', at=now.isoformat(), until=(now + HOLD).isoformat(),
                state='holding', used=(used + [message.id])[-USED_KEPT:])
    save(runtime, seat, data)
    return data


def qualifying(runtime, store, message):
    """The open request a seat's handoff answers, where the refresh or compaction record owns that request: an
    order from the seat to itself replying to an open order to it, either the refresh request (held_back) or the
    compaction journal's own threshold request. Else None."""
    if message.kind != 'order' or message.sender != message.to or not message.re:
        return None
    try:
        request = store.get(message.re)
    except ShipError:
        return None
    if request.kind != 'order' or request.to != message.to or not store.is_open(request):
        return None
    from . import compaction, handoff_refresh
    if handoff_refresh.held_back(runtime, store, message):
        return request
    try:
        data = compaction.load(runtime, message.to)
    except ShipError:
        return None
    from .post import Message
    try:
        owned = data and data.get('request') and Message.from_json(data['request']).id == request.id
    except (ValueError, TypeError, KeyError, ShipError):
        return None
    return request if owned else None


def proofs(runtime) -> Path:
    return Path(runtime) / 'post' / 'handoff-proofs'


def _seat(ship, name):
    from .seat import Seat
    return Seat(ship, ship.seat(name), None)


def _seat_at(runtime, name):
    """The seat as its ship file declares it, for the service's admission, which knows only the runtime."""
    from . import ship as shipmod
    return _seat(shipmod.load(Path(runtime).parent), name)


def open_turn(seat) -> dict | None:
    """The seat's joined record and its open recorded turn under its current launch, read once; None when that
    cannot be proved (no launch, no joined record, an unread record, no open turn, or the launch moving meanwhile)."""
    try:
        launched = seat.launched()
        joined = seat.join()
        if launched is None or joined.record is None:
            return None
        reading = seat.harness.compactions(joined.record)
        if (reading.reason or reading.state is None or reading.state.turn_open is not True or not reading.turn
                or seat.launched() != launched):
            return None
        return json.loads(json.dumps(dict(record=str(joined.record), conversation=reading.conversation,
                                          turn=reading.turn)))
    except Exception:
        return None


def prove(ship, message) -> Path | None:
    """At drop time, before the drop exists: the posting process's own proof and its open turn, in a private
    sidecar bound to the drop's id and bytes, the seat, its launch and the request it answers. Without a proof
    (any doubt here) the post goes on as ever and no hold is armed for it."""
    from . import request_queue
    if message.kind != 'order' or message.sender != message.to or not message.re:
        return None
    try:
        seat = _seat(ship, message.sender)
        origin = request_queue.launch_binding(seat)
        own = request_queue.own_proof(seat.name, origin)
        turn = open_turn(seat)
    except Exception:
        return None
    if turn is None:
        return None
    data = dict(version=VERSION, drop=message.id, digest=digest(message), seat=seat.name, request=message.re,
                launch=origin, own=own, turn=turn)
    target = proofs(ship.runtime) / f'{message.id}.json'
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    durable.replace_file(target, json.dumps(data, sort_keys=True) + '\n')
    target.chmod(0o600)
    return target


def _consume(runtime, message) -> dict | None:
    """The drop's own proof, taken once under the seat's admission: read, then removed whatever it shows."""
    target = proofs(runtime) / f'{message.id}.json'
    try:
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        data = None
    target.unlink(missing_ok=True)
    keys = ('drop', 'digest', 'seat', 'request')
    if (not isinstance(data, dict) or data.get('version') != VERSION
            or any(not isinstance(data.get(key), str) for key in keys)
            or any(not isinstance(data.get(key), dict) for key in ('launch', 'own', 'turn'))):
        return None
    if (data['drop'], data['digest'], data['seat'], data['request']) != (
            message.id, digest(message), message.to, message.re):
        return None
    return data


def proved(runtime, message, proof) -> bool:
    """The drop-time proof still holds at admission: the same launch the filer descended from, and the same joined
    record and open turn read once now. A post that waited into another turn is not bound to that later turn."""
    from . import request_queue
    try:
        seat = _seat_at(runtime, message.to)
        origin = request_queue.launch_binding(seat)
    except Exception:
        return False
    if origin is None or proof['launch'] != origin:
        return False
    if not request_queue.proved_own(seat.name, dict(caller=seat.name, own=proof['own'], origin=proof['launch']),
                                    origin):
        return False
    return open_turn(seat) == proof['turn']


def admitting(runtime, store, message) -> None:
    """Under the addressee's admission, before publication: a qualifying handoff, proved by its own posting process
    in its open turn, arms the seat's hold. Without that proof it is filed as ever and arms nothing."""
    from . import post
    if (request := qualifying(runtime, store, message)) is None:
        return
    proof = _consume(runtime, message)
    if proof is not None and proved(runtime, message, proof):
        arm(runtime, store, message, request, now=post.now())


def _current(runtime, data, *, now) -> bool:
    """The hold's own conditions: its boot and the seat's launch unchanged and its deadline not passed. A start that
    took it over keeps it past the deadline, but never more than one more HOLD: a start lost on the way holds no
    seat for good."""
    limit = datetime.fromisoformat(data['until']) + (HOLD if data['state'] == 'taken' else timedelta(0))
    return (data['boot'] != '' and data['boot'] == (boot() or '') and data['launch'] == launch(runtime, data['seat'])
            and now < limit)


def active(runtime, store, seat, *, now) -> dict | None:
    """The hold in force for this seat, or None: holding or taken over, current, and its exact handoff published."""
    data = load(runtime, seat)
    if data is None or data['state'] not in ('holding', 'taken') or not _current(runtime, data, now=now):
        return None
    try:
        published = store.get(data['handoff'])
    except ShipError:
        return None
    return data if digest(published) == data['digest'] else None


def ordinary(message) -> bool:
    """A post the hold holds: anything but the ship's own messages, which include its alarms."""
    from . import post
    return message.sender != post.SHIP and message.kind != 'ack'


def holds(runtime, store, seat, message, *, now) -> bool:
    """Whether an ordinary delivery of MESSAGE to SEAT must wait for the fresh start. Unreadable holds nothing."""
    if not ordinary(message):
        return False
    try:
        data = active(runtime, store, seat, now=now)
    except ShipError:
        return False
    return data is not None and message.id != data['handoff']


def held(runtime, store, seat) -> bool:
    """Whether a hold is in force for this seat now; an unreadable hold holds nothing."""
    from . import post
    try:
        return active(runtime, store, seat, now=post.now()) is not None
    except ShipError:
        return False


def for_successor(runtime, store, seat) -> set[str]:
    """The ordinary posts this seat's running hold keeps for its successor: never attempted, so they neither reached
    nor can reach the current launch. Empty without a hold in force."""
    if not held(runtime, store, seat):
        return set()
    from . import post
    attempted = post.Attempts(runtime).latest()
    return {message.id for message in store.for_seat(seat) if ordinary(message) and message.id not in attempted}


def handoffs(runtime, seat) -> set[str]:
    """Every handoff that armed a hold for this seat: none is ever typed or printed to it, after expiry too."""
    try:
        data = load(runtime, seat)
    except ShipError:
        return set()
    return set(data['used']) if data else set()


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
    data['state'] = state
    save(runtime, seat, data)
    return data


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


def cancel(runtime, seat) -> dict | None:
    """Abandon the seat's running hold under its admission: ordinary delivery resumes by its own paths."""
    from . import post
    with post.admission(runtime, seat):
        return end(runtime, seat, 'cancelled')


@contextmanager
def taken_into(runtime, seat):
    """A fresh start's launch, under the seat's admission that it already owns: a running hold is taken over on
    entry, and ends done when the start returns and failed when it raises, so that ordinary delivery then goes on
    by the lifecycle as ever."""
    from . import post
    data = take_over(runtime, post.Store(runtime), seat, now=post.now())
    try:
        yield data
    except BaseException:
        if data is not None:
            end(runtime, seat, 'failed', handoff=data['handoff'])
        raise
    if data is not None:
        end(runtime, seat, 'done', handoff=data['handoff'])


def status(runtime, seats, *, now) -> list[str]:
    from . import post
    store = post.Store(runtime)
    lines = []
    for seat in seats:
        try:
            if active(runtime, store, seat, now=now) is not None:
                lines.append(LINE.format(seat=seat))
        except ShipError:
            lines.append(UNREADABLE.format(seat=seat))
    return lines
