"""A launch's observed end and the separate, reversible alarm for it.

A crew seat declared up (crew_exit.scope) gets one alarm per launch identity for an unplanned end, whether or not an
order is open: its words come from crew_exit, which relaunches it once. Every other seat keeps the open-order alarm."""

from datetime import datetime, timezone
import json

from . import alarms, durable, jail_end, lifecycle, post, relaunch_intent, seat_files, service_wait
from . import shutdown, start_attempt
from .ship import ShipError
from .tmux import TmuxError

FILE = 'seat-exit.json'
CHANNEL = 'exit-orders'


def _identity(launch):
    return [launch.pane, launch.pid, launch.start, launch.at]


def _gone(launch):
    # Never turn a missing window, a removed launch or an unreadable process into an exit.
    return shutdown.process_gone(dict(pid=launch.pid, start=launch.start))


def _saved(seat):
    raw = seat_files.read_text(seat.trusted / FILE)
    if raw is None:
        return None
    data = json.loads(raw)
    if (not isinstance(data, dict) or type(data.get('intentional')) is not bool
            or not isinstance(data.get('identity'), list)):
        raise ShipError('unreadable seat exit observation')
    return data


def _planned(seat, launch):
    """Only positive intent sticks to the launch. Unreadable state gets another look."""
    # The up setting controls ship startup. A manually started seat can still lose its process.
    if (retiring := seat.retiring()) is not None:
        if retiring.get('pid') is None:
            return None
        binding = dict(pane=launch.pane, at=launch.at)
        if (retiring['pid'] == launch.pid and retiring.get('start', launch.start) == launch.start
                and retiring.get('launch', binding) == binding):
            return True
    if (held := jail_end.held(seat.trusted)) is not None:
        return True if held.get('pids') else None
    try:
        if relaunch_intent.pending(seat):
            intent = relaunch_intent.read(seat.ship.runtime, f'{seat.name}.json', {seat.name})
            if intent.get('before') == launch.at and intent['phase'] != relaunch_intent.FAILED:
                return True
        latest = start_attempt.latest(seat.trusted)
        if latest is not None and (retired := latest.retired()) is not None:
            return retired['identity'] == _identity(launch)
    except (start_attempt.Damaged, ShipError, OSError):
        return None
    return False


def _record(seat, launch, pane, intentional, log):
    """Under lifecycle ownership, retain the first observation and merge later tmux facts."""
    identity = _identity(launch)
    prior = _saved(seat)
    first = prior is None or prior['identity'] != identity
    row = (dict(identity=identity, observed_at=datetime.now(timezone.utc).isoformat(), logged=False,
                intentional=False, died=None, status=None, signal=None) if first else dict(prior))
    row['intentional'] |= intentional is True
    if pane is not None and pane.dead and (pane.id, pane.pid) == (launch.pane, launch.pid):
        when = pane.died_at
        if when is None or when.timestamp() >= int(datetime.fromisoformat(launch.at).timestamp()):
            if when is not None:
                row['died'] = when.isoformat(timespec='seconds')
            if pane.exit_status is not None:
                row['status'] = pane.exit_status
            if getattr(pane, 'dead_signal', None) is not None:
                row['signal'] = pane.dead_signal
    if row != prior:
        durable.replace_file(seat.trusted / FILE, json.dumps(row) + '\n')
    if not row['logged']:
        try:
            log('seat-exit', seat=seat.name, observed_at=row['observed_at'], died=row['died'],
                status=row['status'] if row['status'] is not None else 'unknown', signal=row['signal'])
        except OSError:
            return row  # retry this observation independently of the order alarm
        row['logged'] = True
        durable.replace_file(seat.trusted / FILE, json.dumps(row) + '\n')
    return row


def retirement(seat, launch, pane=None):
    """The synchronous end can precede the next service pass and removal leaves no launch to check."""
    from . import servicectl
    if launch is None or getattr(seat.spec, 'temporary', False):
        return
    try:
        if _gone(launch):
            _record(seat, launch, pane, True, lambda event, **data: servicectl.append_log(seat.ship.runtime, event, **data))
    except (OSError, ValueError, ShipError):
        # A diagnostic must not strand a transition after its pane was closed.
        return


def _words(seat):
    kind = 'hand' if seat.spec.role == 'hand' else 'seat'
    return f'{kind} {seat.name} is down with an open order'


def _open(store, name):
    return any(message.kind == 'order' and message.to == name for message in store.open_for(name))


def _notify(service, seat, key, words=None):
    name = seat.name
    previous = alarms.load(seat.ship.runtime, name, CHANNEL)['key']
    if key is None and previous is None:
        return
    if previous != key:
        service.source_status_changed()  # even an in-flight pre-exit collection is obsolete
    with post.suspend_reading():
        alarms.notify(service, name, seat.session.human, key, (words or _words(seat)) if key else None,
                      channel=CHANNEL, recover_initial=False)


def _crew_words(seat, row):
    """The crew alarm's words, from durable evidence alone: the same on every pass for one identity. An unreadable
    recovery journal still alarms, with the first-loss words; crew_exit holds on it."""
    from . import crew_exit
    try:
        journal = crew_exit.read(seat.ship.runtime, seat.name)
    except ShipError:
        journal = None
    return crew_exit.words(seat, row, journal)


def observe(service, seat):
    """The normal service pass, independent of record accounting and of delivery eligibility."""
    if not hasattr(seat, 'trusted'):
        return  # a delivery-only view supplies no trusted launch evidence
    launch = seat.launched()
    runtime = seat.ship.runtime
    gone = launch is not None and _gone(launch)
    if not gone:
        if not alarms.path(runtime, seat.name, CHANNEL).exists():
            return
        prior = alarms.load(runtime, seat.name, CHANNEL)['key']
        if prior is None or launch is not None and prior == _identity(launch):
            return
    try:
        with lifecycle.claim(runtime, seat.name):
            if seat.launched() != launch:
                service_wait.defer(service)
                return
            if not gone:
                # A living successor or completed down resolves the old alert. An inconclusive
                # process check for the same launch does not.
                _notify(service, seat, None)
                return
            try:
                pane = seat.pane()
            except (OSError, TmuxError):
                pane = None  # process evidence still stands, but there is no exit status
            if seat.launched() != launch:
                service_wait.defer(service)
                return
            if pane is not None and not pane.dead and (pane.id, pane.pid) == (launch.pane, launch.pid):
                # A matching live pane contradicts process loss even with a recorded start.
                service_wait.defer(service)
                return
            planned = _planned(seat, launch)
            row = _record(seat, launch, pane, planned, service.log)
            if not row['logged']:
                service_wait.defer(service)
            if row['intentional']:
                _notify(service, seat, None)
                return
            if planned is None:
                service_wait.defer(service)
                return
            from . import crew_exit
            if crew_exit.scope(seat) and (alarms.load(runtime, seat.name, CHANNEL)['key'] == row['identity']
                                          or crew_exit.server_owns(service) is None):
                # One alarm bound to this launch's identity, with or without an open order: never a second one, and
                # kept once raised. A whole server's loss keeps the open-order route below: server_recovery says it.
                _notify(service, seat, row['identity'], _crew_words(seat, row))
                return
            with post.reading_pass(store=service.store, delivery_candidates=True):
                open_order = _open(service.store, seat.name)
                if not service.store.inventory_complete():
                    service_wait.defer(service)
                    return
            _notify(service, seat, row['identity'] if open_order else None)
    except lifecycle.Busy:
        service_wait.defer(service)


def headlines(seats, store):
    """Read again on post-only refresh too. Neither pending delivery nor an ack closes an order."""
    result = []
    if getattr(store, 'held', False):
        return result
    for seat in seats:
        if not hasattr(seat, 'trusted'):
            continue
        try:
            row = _saved(seat)
            if row is None or row['intentional']:
                continue
            launch = seat.launched()
            if (launch is not None and row['identity'] == _identity(launch)
                    and _planned(seat, launch) is False and _open(store, seat.name)):
                result.append(_words(seat))
        except (OSError, ShipError, ValueError, KeyError):
            continue  # the service's per-seat hold reports unreadable evidence
    return result
