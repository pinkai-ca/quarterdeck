"""Ordinary deliveries held between a seat's qualifying handoff and its fresh start.

When a seat publishes the handoff that answers its own open refresh or compaction request, proved by its own posting
process in its open turn, the same post admission arms a hold for that seat once the handoff is published, bound to
the request, the handoff's id and bytes, the seat's launch and the machine's boot. For ten minutes from that
publication, ordinary posts to the seat are held from every delivery route (the door, a resend, the inbox watch and
its wake): none opens an attempt, and the fresh start carries every one of them, open, in the successor's index. Ship
messages, alarms and the operator's own posts keep their route. An attempt already in flight goes on.

The hold ends at its deadline, by `qd fresh --cancel`, when the boot or the seat's launch changes, when its request can
no longer be used, or when a fresh start takes it over into its own launch and then records the successor (done) or
fails (failed). Ordinary delivery then resumes by its own arrival and retry paths. One hold per request and per
handoff, never extended: a second qualifying handoff while one runs arms nothing. A hold file that cannot be read
holds nothing, authorizes no fresh start and says so on the status line; cancel ends it.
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
OWNERS = ('refresh', 'compaction')  # the record that owns the request the handoff answers
KEPT = 32  # the handoffs and requests a seat has armed holds with, newest last: none arms a second
LINE = '{seat}: deliveries held for fresh start'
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
    """Bind a handoff or explicit threshold clearance to its posting process and open turn before writing the drop.

    The sidecar binds the post's id and bytes, the seat, its launch and the request it answers. On failure the
    ordinary post still goes through without the proof."""
    from . import compaction
    handoff = message.kind == 'order' and message.sender == message.to and message.re
    if not handoff and compaction.clear_report_handoff(message) is None:
        return None
    target = None
    try:
        from . import request_queue
        seat = _seat(ship, message.sender)
        origin = request_queue.launch_binding(seat)
        own = request_queue.own_proof(seat.name, origin)
        turn = open_turn(seat)
        if turn is None:
            return None
        data = dict(version=VERSION, drop=message.id, digest=digest(message), seat=seat.name, request=message.re,
                    launch=origin, own=own, turn=turn)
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
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        data = None
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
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
            return seat if record is not None and str(record) == proof['turn'].get('record') else None
        return seat if open_turn(seat) == proof['turn'] else None
    except Exception:
        return None


# -- arming ----------------------------------------------------------------------------------------------------------

def qualifying(runtime, store, message):
    """(request, owner) for a seat's handoff answering an open order to it that the refresh rule (held_back) or the
    compaction journal (its own threshold request) owns; else None."""
    if message.kind != 'order' or message.sender != message.to or not message.re:
        return None
    try:
        request = store.get(message.re)
    except ShipError:
        return None
    if request.kind != 'order' or request.to != message.to or not store.is_open(request):
        return None
    from . import handoff_refresh
    if handoff_refresh.held_back(runtime, store, message):
        return request, 'refresh'
    return (request, 'compaction') if _compaction_request(runtime, message.to) == request.id else None


def _compaction_request(runtime, seat) -> str | None:
    from . import compaction
    from .post import Message
    try:
        data = compaction.load(runtime, seat)
        return Message.from_json(data['request']).id if data and data.get('request') and not data.get('disabled') \
            else None
    except (ShipError, ValueError, TypeError, KeyError):
        return None


def arm(runtime, store, message, request, *, owner, operator, now) -> dict | None:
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
    data = dict(version=VERSION, seat=seat, request=request.id, owner=owner, operator=operator, handoff=message.id,
                digest=digest(message), launch=current_launch, boot=boot() or '', at=now.isoformat(),
                until=(now + HOLD).isoformat(), state='holding', used=(used + [message.id])[-KEPT:],
                requests=(requests + [request.id])[-KEPT:])
    save(runtime, seat, data)
    return data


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
            if (held is not None and held['owner'] == 'compaction' and held['request'] == message.re
                    and reference in (held['handoff'], post.short_of(held['handoff']))
                    and held['launch'] == launch(runtime, message.sender)
                    and 'clear_report' not in held and proved(runtime, message, proof, clearance=True)):
                held['clear_report'] = digest(message)
                save(runtime, message.sender, held)
        except (OSError, ShipError):
            pass  # the ordinary report is already published; without saved proof it cannot clear an explicit fresh
        return
    if (found := qualifying(runtime, store, message)) is None:
        return
    if (seat := proved(runtime, message, proof)) is not None:
        request, owner = found
        arm(runtime, store, message, request, owner=owner, operator=str(seat.ship.operator).lower(), now=post.now())


# -- reading ---------------------------------------------------------------------------------------------------------

def _current(runtime, data, *, now) -> bool:
    """The hold's own conditions: its boot and the seat's launch unchanged and its deadline not passed. A start that
    took it over keeps it past the deadline, but never more than one more HOLD: a start lost on the way holds no
    seat for good, and a stale takeover counts as ended."""
    limit = _moment(data['until']) + (HOLD if data['state'] == 'taken' else timedelta(0))
    return (data['boot'] != '' and data['boot'] == (boot() or '') and data['launch'] == launch(runtime, data['seat'])
            and now < limit)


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


def ordinary(message, data=None) -> bool:
    """A post a hold holds: anything but the ship's own messages (its alarms among them), an ack, and the operator's
    own posts, which are his word as his typing is."""
    from . import post
    if message.sender == post.SHIP or message.kind == 'ack':
        return False
    return data is None or message.sender != data.get('operator')


def holds(runtime, store, seat, message, *, now) -> bool:
    """Whether an ordinary delivery of MESSAGE to SEAT must wait for the fresh start. Unreadable holds nothing."""
    try:
        data = active(runtime, store, seat, now=now)
    except ShipError:
        return False
    return data is not None and ordinary(message, data) and message.id != data['handoff']


def in_force(runtime, store, seat) -> dict | None:
    """The hold in force for this seat now, or None; an unreadable hold holds nothing."""
    from . import post
    try:
        return active(runtime, store, seat, now=post.now())
    except ShipError:
        return None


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
    data['state'] = state
    save(runtime, seat, data)
    return data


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


def release_refused_refresh(runtime, seat, order, *, now) -> None:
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


def line(runtime, store, seat, *, now) -> str | None:
    """The seat's status line for its hold: held, unreadable, or nothing; never an error past the status step."""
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
