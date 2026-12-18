"""One opt-in deferred launch opening, durably held until the ordinary Door confirms it.

An opted-in adapter uses this owner so its startup privacy proof precedes every input. Nothing
retries the opening, and other adapters keep their existing launch path.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import time

from . import durable, pending, service_wait, trusted_files
from .ship import ShipError


def binding(seat, launched):
    return dict(pane=launched.pane, pid=launched.pid, launch=launched.at, harness=seat.harness.name)


def path_for(seat, launched):
    key = json.dumps(binding(seat, launched), sort_keys=True).encode()
    return seat.trusted / trusted_files.LAUNCH_OPENINGS / (hashlib.sha256(key).hexdigest() + '.json')


def indexed_request(seat, rows, resume_id):
    """The journal's compaction request when this resume's index rows name it, else None.

    A row's id is that request when an open handoff descends from it. Nothing is invented when the request
    is absent, and the request is not opened.
    """
    if not isinstance(resume_id, str) or not resume_id or not rows:
        return None
    from . import compaction
    try:
        data = compaction.load(seat.ship.runtime, seat.name)
        request = compaction._request(seat.name, data)
    except (OSError, ShipError, ValueError, TypeError, AttributeError):
        return None
    if request is None or request.id not in {getattr(row, 'id', None) for row in rows}:
        return None
    return request


def receipt_indexed(seat, launched, request) -> None:
    """One index receipt of this request on this resume launch. A missing request writes nothing.

    The result is the launch's index detail. It does not claim delivery and it does not open the request.
    """
    if request is None or not getattr(launched, 'resume', None):
        return
    from . import post, post_threads
    attempts = post.Attempts(seat.ship.runtime)
    existing = [one for one in attempts.for_message(request.id)
                if (one.seat, one.pane, one.pid, one.launched_at) ==
                (seat.name, launched.pane, launched.pid, launched.at)]
    if any(one.accepted for one in existing):
        return
    attempt = existing[-1] if existing else attempts.open(
        request, seat.name, launched.pane, launched.pid, launched.at)
    attempts.close(attempt, 'launch', post_threads.INDEXED_LAUNCH_DETAIL)


def prepare(seat, launched, text, *, carried=(), indexed_request=None):
    path = path_for(seat, launched)
    if path.exists() or path.is_symlink():
        raise ShipError('launch opening already recorded; never overwritten or resent')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    recorded = dict(identity=binding(seat, launched), payload=text, phase='prepared',
                    carried=[message.id for message in carried], reason='launch opening not yet confirmed')
    if isinstance(indexed_request, str) and indexed_request:
        recorded['indexed_request'] = indexed_request
    durable.replace_file(path, json.dumps(recorded) + '\n')


class Owner:
    def __init__(self, seat, launched, *, phases=('prepared',)):
        self.seat, self.launched = seat, launched
        self.path = path_for(seat, launched)
        self.data = json.loads(self.path.read_text())
        if (self.data.get('identity') != binding(seat, launched)
                or not isinstance(self.data.get('payload'), str) or self.data.get('phase') not in phases):
            raise ShipError('launch opening is not an untouched reservation; never resent')

    def save(self, **fields):
        self.data = {**self.data, **fields}
        durable.replace_file(self.path, json.dumps(self.data) + '\n')

    def verifies(self):
        try:
            return (pending.current_identity(self.seat) == self.data['identity']
                    and self.seat.launched() == self.launched
                    and self.data['phase'] == 'delivering'
                    and not self.path.is_symlink()
                    and self.seat.harness.opening_current(self.seat.home)
                    and json.loads(self.path.read_text()) == self.data)
        except (OSError, ValueError, KeyError):
            return False


def hold(seat, owner=None):
    launched = seat.launched()
    if launched is None:
        return 'launch opening has no current launch; no input'
    try:
        path = path_for(seat, launched)
        if path.is_symlink():
            return 'launch opening journal replaced; no input'
        data = json.loads(path.read_text())
        if data.get('identity') != binding(seat, launched):
            return 'launch opening identity changed; no input'
        if data.get('phase') == 'delivered':
            return None
        if isinstance(owner, Owner) and owner.path == path and owner.verifies():
            return None  # this one owner bypasses only its own opening hold
        return 'launch opening unconfirmed; ordinary delivery held; never resent'
    except (OSError, ValueError, AttributeError, TypeError):
        return 'launch opening journal unavailable or unreadable; no input'


def delivered(seat, text):
    """Read the existing owner's exact confirmation without typing or retrying."""
    launched = seat.launched()
    if launched is None:
        return False
    try:
        path = path_for(seat, launched)
        if path.is_symlink():
            return False
        data = json.loads(path.read_text())
        return (data.get('identity') == binding(seat, launched)
                and data.get('payload') == text and data.get('phase') == 'delivered')
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def deliver(seat, launched, *, wait=True, readiness=None, service=None):
    from .door import Door

    owner = Owner(seat, launched)
    door = Door(seat)
    deadline = time.monotonic() + seat.harness.start_seconds
    reason = 'launch opening startup observation expired'
    try:
        while time.monotonic() < deadline:
            if pending.current_identity(seat) != owner.data['identity'] or seat.launched() != launched:
                raise ShipError('launch changed before opening; no input')
            screen = door.screen()
            if readiness is None:
                ready, reason = seat.harness.opening_readiness(seat.home, screen)
            else:
                ready, reason = readiness(seat.home, screen, door.captured_text)
            if ready:
                break
            # An explicit check can defer a measured incomplete frame through
            # this same deadline. Ordinary openings use their existing gate.
            if ready is not None and screen is not None and not screen.starting:
                raise ShipError(reason)
            if not wait:
                remaining = (launched.when + timedelta(seconds=seat.harness.start_seconds)
                             - datetime.now(timezone.utc)).total_seconds()
                if remaining <= 0:
                    raise ShipError(reason)
                service_wait.defer(service, at=time.monotonic() + remaining)
                return launched  # untouched reservation; another pass observes readiness
            time.sleep(0.05)
        else:
            raise ShipError(reason)
        updated = replace(launched, notice='; '.join(filter(None, (launched.notice, reason))))
        if seat.launched() != launched:
            raise ShipError('launch changed before opening proof publication; no input')
        updated.write(seat.trusted / trusted_files.LAUNCH)
        owner.launched = updated
        owner.save(phase='delivering', startup_proof=reason)
        door.opening_owner = owner
        if not wait:
            door.observation_seconds = 0  # one capture per action boundary, never a redraw wait in the pass
        result = door.deliver(owner.data['payload'], verify=owner.verifies, confirm=wait)
        if not wait and result.result == 'typed':
            owner.save(phase='submitted', since=door.since.isoformat(),
                       reason='opening submitted once; awaiting exact record confirmation')
            return updated
        if result.result != 'delivered':
            raise ShipError(f'launch opening {result}; held without retry')
        owner.save(phase='delivered', reason='exact opening confirmed by its owned record')
        settle_carried(owner)
        return updated
    except BaseException as error:
        if owner.data['phase'] != 'delivered':
            owner.save(phase='held', reason=str(error) if isinstance(error, ShipError) else type(error).__name__)
        raise


def settle_carried(owner):
    """Close indexed attempts only after the same opening's exact record confirmation."""
    from . import post, post_threads
    seat, launched = owner.seat, owner.launched
    attempts, store = post.Attempts(seat.ship.runtime), post.Store(seat.ship.runtime)
    for identifier in owner.data.get('carried', []):
        message = store.get(identifier)
        existing = [a for a in attempts.for_message(identifier) if
                    (a.seat, a.pane, a.pid, a.launched_at) ==
                    (seat.name, launched.pane, launched.pid, launched.at)]
        if any(a.accepted for a in existing):
            continue
        attempt = existing[-1] if existing else attempts.open(
            message, seat.name, launched.pane, launched.pid, launched.at)
        attempts.close(attempt, 'launch', post_threads.INDEXED_LAUNCH_DETAIL)
    identifier = owner.data.get('indexed_request')
    if isinstance(identifier, str) and identifier and getattr(launched, 'resume', None):
        try:
            message = store.get(identifier)
        except (OSError, ShipError, ValueError, TypeError, KeyError, AttributeError):
            message = None
        if message is not None:
            receipt_indexed(seat, launched, message)
    owner.save(carried_closed=True)


def advance(seat, *, service=None):
    """One service observation, using the one existing owner; never poll or resend."""
    from .door import Door, CONFIRM_SECONDS
    launched = seat.launched()
    if launched is None:
        return
    owner = Owner(seat, launched, phases=('prepared', 'submitted', 'delivered', 'held', 'delivering'))
    phase = owner.data['phase']
    if phase == 'prepared':
        service_wait.defer(service)
        return deliver(seat, launched, wait=False, service=service)
    if phase == 'delivered':
        if not owner.data.get('carried_closed'):
            settle_carried(owner)
        return
    if phase != 'submitted':
        return  # an interrupted or failed transport remains held, never resent
    if pending.current_identity(seat) != owner.data['identity'] or seat.launched() != launched:
        raise ShipError('launch changed before opening confirmation; no input')
    door = Door(seat)
    door.since = datetime.fromisoformat(owner.data['since'])
    result = door.confirm(owner.data['payload'], seconds=0)
    if result.result == 'delivered':
        owner.save(phase='delivered', reason='exact opening confirmed by its owned record')
        settle_carried(owner)
    else:
        remaining = (door.since + timedelta(seconds=CONFIRM_SECONDS) - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            owner.save(phase='held', reason='opening submitted once; record confirmation expired; never resent')
        else:
            service_wait.defer(service)
            service_wait.defer(service, at=time.monotonic() + remaining)
