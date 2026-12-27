"""Derived settlement of exact informational notices; never a read receipt."""

from bisect import bisect_left
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
import json
import os
from pathlib import Path
import re
import time

from . import post, post_dir, trusted_files
from .ship import ShipError
from .harness.resume_target import NEW_CONVERSATION


POOL_MOVE = re.compile(r'moved to pool \S+ from \S+ (?:at its wall|by qd set)'
                       rf'(?: and {re.escape(NEW_CONVERSATION)})?')


def notice_class(message):
    if message.sender != post.SHIP or message.kind != 'report' or message.re is not None:
        return None
    if message.body in (f"ship's orders changed · read runtime/brief/{message.to}.md",
                        f"brief changed · read runtime/brief/{message.to}.md"):
        return 'changed orders'
    if POOL_MOVE.fullmatch(message.body):
        return 'pool move'
    return None


_FRESH = []  # built once, from handoff_refresh's own words and builders, so a notice and its form cannot drift


def _fresh_forms():
    """The fresh-start notices the ship posts, each matched whole, in the exact forms its senders give them:
    before_line as the refresh act tells the desk; started_unconfirmed as the act tells the desk once the start has
    returned, with its request, its reason, an explicit start's handoff and the first line of the start's proof, which
    on the ordinary path is that same seat's own down line (Seat._relaunch_down: pane closed, process ended, with or
    without the wait it measured); started_received as the desk is told once the successor has it, with its request;
    and stayed_line alone (the ship stopped asking, or re-asks after a refusal) or with the act's own closing
    statement. A notice with any other tail (another proof line, another seat's, a refusal that also says its record
    could not be written), a failed or unknown start, and every alarm match none."""
    if not _FRESH:
        from . import auto_refresh, handoff_refresh as h
        from .seat import PROCESS_END_SECONDS
        name = r'[a-z0-9][a-z0-9-]*'
        ident = r'[A-Za-z0-9][A-Za-z0-9@._-]*'
        moment = r'at (?:\d\d-\d\d \d\d:\d\d|a time that cannot be read)'
        before, after, loss = (re.escape(h.REMOTE_BEFORE), re.escape(h.REMOTE_AFTER), re.escape(h.REMOTE_LOSS))
        remote = rf'(?:(?:{before}(?:{after})?|{after}){loss})?'  # remote_input_line: nothing, or its warning whole
        late = r'(?: This notice is late: sent at \d\d-\d\d \d\d:\d\d\.)?'
        counted = r'(?:1 compaction|(?:[2-9]|[1-9]\d+) compactions)'
        words = '|'.join([*(re.escape(text) for text in h.REASONS.values()), rf'reason given: {counted}'])
        nxt = '|'.join(re.escape(text) for text in (
            h.NO_RETRY, h.STALE_NEXT, h.STALE_UNREAD, f'It was {auto_refresh.CAP}.',
            'The ship can ask for a new handoff at a quiet natural break if its refusal re-ask limit allows it.'))
        statement = rf'(?: Handoff {ident} was not used\.| Request {ident} \((?:{words})\) cannot be used again\.)?'
        waited = (rf'(?: · still ending after {re.escape(f"{PROCESS_END_SECONDS:g}")}s, ended after \d+s; '
                  r'the relaunch follows)?')
        _FRESH.extend(re.compile(form) for form in (
            rf'{name} starts fresh now, {moment}, (?:after {counted}|on request {ident}), on its handoff {ident}\. '
            rf'{re.escape(h.LOSS_LINE)} The old conversation stays in its record\.{remote}',
            rf'(?P<seat>{name}) started fresh \(its fresh start began {moment}\); its handoff is not yet confirmed in '
            rf'its new conversation\.{remote}{late} \(request {ident}, (?:{words})\)(?: Handoff {ident}\.)? '
            rf'(?P=seat) down · pane %\d+ closed · process ended{waited}',
            rf'{name} started fresh \(its fresh start began {moment}\) and received its handoff\.{remote}{late}'
            rf' \(request {ident}\)',
            rf'{name} stayed on its current conversation: [^\n]+\. (?:{nxt}){statement}',
        ))
    return _FRESH


def routine(message):
    """The class of a ship's routine informational notice, or None: a report from the ship naming no message, with
    no speed, whose whole body is one of the fixed notices (notice_class) or a fresh start's notice (_fresh_forms).
    Anything else the ship says, an alarm among it, is not routine. A delivery hold also holds marked timer orders
    under the same deadline (delivery_hold.ordinary). They remain open orders, never settled as notices."""
    if message.speed is not None:
        return None
    if (found := notice_class(message)) is not None:
        return found
    if message.sender != post.SHIP or message.kind != 'report' or message.re is not None:
        return None
    if any(form.fullmatch(message.body) for form in _fresh_forms()):
        return 'fresh start'
    return None


def held_request(message):
    """Only the ship's complete held-relaunch report, naming its own request."""
    if message.sender != post.SHIP or message.kind != 'report' or message.re is not None:
        return None
    tail = re.fullmatch(r'(?P<head>[^\n]+) · request (?P<request>[A-Za-z0-9][A-Za-z0-9_.-]*)', message.body)
    if tail is None:
        return None
    body = tail['head']
    for verb, name in (('restart', 'restart'), ('fresh', 'fresh start')):
        word = (f'give your own word as the last act of a turn: '
                f'qd {verb} {message.to} --release')
        held = (rf'your own {name} was not applied: your turn ended with it held · [^\n]+ · '
                rf'ask again once that has ended; or, losing what you have running, {re.escape(word)}')
        waiting = (rf'(?:your own {name} waits|a {name} of this seat, asked by [^\n]+, waits) · '
                   rf'[^\n]+ · it applies once that has ended; to apply it without waiting, losing '
                   rf'what you have running, {re.escape(word)}')
        if re.fullmatch(held, body) or re.fullmatch(waiting, body):
            return tail['request']
    return None


# Assumes one reading thread (the service's own loop). A race here could only
# repeat a read, never settle wrongly: reuse requires an unchanged stamp.
# A second reading thread takes a lock first.
class _LaunchCache:
    def __init__(self):
        self.declarations = {}
        self.owner_ship = None
        self.owners = {}
        self.launches = {}
        self.retained = {}
        self.requests = {}


def _stamp(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_mode)


def _old(stamp, started):
    return stamp is not None and all(
        max(item[3:5]) + post.POST_TIMESTAMP_TICK_NS < started
        for item in stamp if item is not None)


def _observed(cache, key, stamp, read):
    """Reuse only an unchanged, previously aged observation; never cache a failed read."""
    started = time.time_ns()
    previous = cache.pop(key, None)
    before = stamp()
    checked = time.time_ns()
    if (previous is not None and previous[0] == before and previous[1] <= started <= checked
            and _old(before, started)):
        cache[key] = previous
        return previous[2]
    value = read()
    after = stamp()
    finished = time.time_ns()
    if before != after:
        raise ValueError('notice input changed while reading')
    if started <= checked <= finished and _old(before, started):
        cache[key] = before, started, value
    return value


def launched_at(runtime, seat, *, cache=None):
    """Only a readable, validated recorded launch can settle earlier notices."""
    return _launch_times(runtime, seat, cache=cache)[0]


def _launch_times(runtime, seat, *, cache=None, retained=False):
    from .seat import Seat
    from . import ship as shipmod
    if Path(seat).name != seat or seat in ('', '.', '..'):
        return None, None
    cache = cache if cache is not None else _LaunchCache()
    try:
        ship = _observed(cache.declarations, runtime,
                         lambda: (_stamp(runtime.parent / 'ship.toml'),),
                         lambda: shipmod.load(runtime.parent))
        if cache.owner_ship is not ship:
            cache.owner_ship = ship
            cache.owners.clear()
            cache.launches.clear()
            cache.retained.clear()
        owner = cache.owners.get(seat)
        fresh = owner is None
        if fresh:
            owner = Seat(ship, ship.seat(seat), None)
            cache.owners[seat] = owner

        def read_launch():
            current = owner if fresh else Seat(ship, ship.seat(seat), None)
            cache.owners[seat] = current
            launched = current.launched()
            if launched is None:
                return None
            at = launched.when
            if at.tzinfo is None:
                raise ValueError('notice launch time has no timezone')
            return at

        launch = _observed(cache.launches, seat, owner.launch_stamp, read_launch)
        prior = _retained_at(owner, cache) if retained and launch is None else None
        return launch, prior
    except (OSError, ValueError, TypeError, shipmod.ShipError):
        return None, None  # missing/unreadable evidence grants no settlement


def _retained_at(owner, cache):
    from . import seat_migration, trusted_cache
    launch = owner.trusted / trusted_files.LAUNCH
    unconfirmed = owner.trusted / seat_migration.UNCONFIRMED
    history = owner.trusted / trusted_files.LAUNCHES
    readers = owner.trusted / trusted_files.READERS

    def stamps():
        return tuple(trusted_cache.link_stamp(path) for path in (launch, unconfirmed, history, readers))

    def read():
        if trusted_cache.link_stamp(launch) is not None or trusted_cache.link_stamp(unconfirmed) is not None:
            return None  # only a truly absent active launch admits the retained join
        return _last_retained_join(owner, history, readers)

    return _observed(cache.retained, owner.name, stamps, read)


def _last_retained_join(owner, history, readers):
    """One latest join to this seat, from trusted metadata alone."""
    from . import harness as harnesses, seat_files

    def rows(path):
        text = seat_files.read_text(path) or ''
        for line in text.splitlines():
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get('record'), str):
                    raise ValueError('unreadable retained launch evidence')
                yield row

    latest, joins = None, set()
    for row in rows(history):
        at = datetime.fromisoformat(row.get('at'))
        if at.tzinfo is None:
            return None
        if latest is None or at > latest:
            latest, joins = at, set()
        if at == latest:
            joins.add((row['record'], row.get('pool'), row.get('harness')))
    if len(joins) != 1:
        return None
    (record, pool, program), = joins
    spec = owner.ship.seat(owner.name).for_pool(pool)
    if program not in (None, spec.harness):
        return None
    path = Path(record)
    if (not path.is_absolute() or '..' in path.parts or '\0' in record
            or harnesses.get(spec.harness).home_variable is not None and not path.is_relative_to(owner.home)):
        return None
    owned = {row.get('harness') for row in rows(readers) if row['record'] == record and row.get('harness') is not None}
    return latest if owned == {spec.harness} else None



def request_records(runtime, seat, *, cache):
    """The queue's trusted record API, under the launch cache's same tick rule."""
    from . import request_queue
    return _observed(cache.requests, seat,
                     lambda: request_queue.notice_stamp(runtime, seat),
                     lambda: request_queue.notice_records(runtime, seat))


def request_state(runtime, identifier, seat, notice, *, cache):
    from . import request_queue
    from .ship import ShipError
    try:
        records = request_records(runtime, seat, cache=cache)
        return request_queue.notice_state(runtime, identifier, seat, notice, records=records)
    except (OSError, ValueError, TypeError, ShipError):
        return None


_DELIVERY = ContextVar('notice_delivery', default=None)


class DeliveryPass:
    """Fence the existing candidate read, including a store too young for timestamp reuse."""

    def __init__(self, store):
        self.store = store
        self.watch = None
        self.observation = None
        self.started = time.time_ns()
        self.observe = None
        if type(store) is post.Store and post_dir.under_post(store.dir):
            self.runtime = store.dir.parent.parent
            self.observe = (store.dir.absolute(), self.generation)

    def generation(self):
        from . import forward_post, post_index
        try:
            info = post_dir.metadata(self.store.dir)
            if info is None:
                return None
            identity = info.st_dev, info.st_ino
            if self.watch is None:
                fd = post_dir.open_directory(self.store.dir, create=False)
                try:
                    opened = os.fstat(fd)
                    self.watch = post_index.DirectoryChanges(fd, (opened.st_dev, opened.st_ino))
                finally:
                    os.close(fd)
            routes = (*forward_post.stamp(self.runtime, canonical=True),
                      _stamp(self.runtime / 'post' / 'addressed'))
            # Only store children are watched. Routing inputs still need the full timestamp margin.
            if self.watch.fd is None or self.watch.identity != identity or not _old(routes, self.started):
                return None
            if self.watch.names() != set():
                self.watch.close()  # draining an event must never make the next check look quiet
                return None
            checked = time.time_ns()
            if checked < self.started:
                return None
            self.started = checked
            return identity, info.st_mtime_ns, info.st_ctime_ns, routes
        except (ShipError, OSError, ValueError, TypeError):
            return None

    def observation_for_selection(self):
        # A nested reading_pass can join a presentation that used another observer.
        if self.watch is not None and self.watch.fd is not None and post.reading_names_complete():
            return post.store_observation(self.runtime, observer=self.observe)
        return None

    def close(self):
        if self.watch is not None:
            from . import post_index
            self.watch.close()
            post_index.observe_delivery_watch(self.store, 'notice', self.watch)

    @contextmanager
    def selected(self, observation, pending=()):
        self.observation = observation
        self.pending = {message.id: message for message in pending}
        token = _DELIVERY.set(self)
        try:
            yield
        finally:
            _DELIVERY.reset(token)
            self.observation = None
            self.pending = {}

    def excludes(self, message, seat):
        if not self.observation:
            return False
        messages, before, after = self.observation
        if (before is None or before != after or not self.store.delivery_inventory_watchable(messages)
                or type(message) is not post.Message or message.to != seat):
            return False
        # A complete canonical inventory has exactly one filename per id. Require its
        # actual frozen object, including any projection, not just a matching id.
        from . import fleet_post
        try:
            sender, _ = fleet_post.address(message.sender, None)
            if (message.kind not in post.KINDS or (message.kind == 'report' and sender == post.SHIP)
                    or not post_dir._plain_name(message.id)):
                return False
            index = bisect_left(messages, (message.at, message.id), key=lambda m: (m.at, m.id))
            if index == len(messages) or messages[index] is not message:
                return False
            # Import can qualify the sender and forwarding can replace the recipient.
            # Neither changes the sender's seat, kind or id in the immutable file.
            raw = post.Message.from_json(post_dir.read_text(self.store.dir / (message.id + '.json')))
            return (raw.id == message.id and raw.kind == message.kind
                    and fleet_post.address(raw.sender, None)[0] == sender and self.generation() == before)
        except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError):
            return False


def still_selected(store, seat, message):
    """Reuse the negative reply check only for the exact candidate under an unchanged store watch."""
    check = _DELIVERY.get()
    return (check is not None and check.store is store and check.pending.get(message.id) is message
            and check.excludes(message, seat))


def delivery_settled(store, seat, message, *, resend=False):
    """Every path below requires a report from ship. Prove exclusion anew at each check."""
    check = _DELIVERY.get()
    if not resend and check is not None and check.store is store:
        if check.excludes(message, seat):
            return False
        check.observation = None  # loss of proof lasts through admission, even after a drained event
    # A joined presentation must not supply a cached answer across admission.
    with post.suspend_reading():
        return message.id in store.settled_notices(seat)


def settled(store, seat, *, brief_at=None):
    """A later launch or newer exact notice; no durable certificate or message edits.

    brief_at is used only while planning an actual launch which supplies the brief.
    If startup fails, ordinary readers still use the unchanged recorded launch.
    """
    incoming = store.for_seat(seat)
    candidates = [(m, notice_class(m)) for m in incoming]
    candidates = [(m, kind) for m, kind in candidates if kind is not None and m.at.tzinfo is not None]
    held = [(m, held_request(m)) for m in incoming if m.at.tzinfo is not None]
    held = [(m, request) for m, request in held if request is not None]
    launch = None
    if candidates or held:
        cache = getattr(store, '_notice_launch_cache', None)
        if cache is None:
            cache = store._notice_launch_cache = _LaunchCache()
        launch, prior = _launch_times(store.dir.parent.parent, seat, cache=cache, retained=True)
        if launch is None:
            launch = prior
    if isinstance(brief_at, datetime) and brief_at.tzinfo is not None:
        launch = max(launch, brief_at) if launch is not None else brief_at
    latest = {}
    for message, kind in candidates:
        latest[kind] = max(latest.get(kind, (message.at, message.id)), (message.at, message.id))
    result = {}
    for message, kind in candidates:
        if launch is not None and message.at < launch:
            result[message.id] = f'{kind}: settled by a later launch'
        elif (message.at, message.id) < latest[kind]:
            result[message.id] = f'{kind}: settled by a newer notice'
    for message, request in held:
        if launch is not None and message.at < launch:
            result[message.id] = 'held restart: settled by a later launch'
        elif request_state(store.dir.parent.parent, request, seat, message.id, cache=cache) in ('applied', 'withdrawn', 'retired'):
            result[message.id] = 'held restart: settled by completion of its request'
    # A saved group terminal notice has no further duty after its own
    # root is closed. An arbitrary report on a closed root proves no such thing.
    terminal = [m for m in incoming if m.sender == post.SHIP and m.kind == 'report' and m.re]
    if terminal:
        from .thread_context import _terminal_notice
        by_id = store._notice_messages({m.re for m in terminal})
        for message in terminal:
            root = by_id.get(message.re)
            if (root is not None and root.to == seat and root.obligation and not store.is_open(root)
                    and _terminal_notice(store, message, root, seat, by_id)):
                result[message.id] = 'terminal notice: settled by closure of its work'
    return result


def summary(settled):
    """One bounded history line, with classes/counts only, never bodies or ids."""
    counts = Counter(settled.values())
    return ('qd > notice history: ' + '; '.join(f'{count} {reason}' for reason, count in sorted(counts.items()))
            if counts else '')
