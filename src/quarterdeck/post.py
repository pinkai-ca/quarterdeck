"""Post: orders, reports, questions, answers and acknowledgments as immutable files.

Each message is one JSON file in ``post/store/``, the canonical copy (law: post-is-files).
Only a report from the order's addressee closes an order; an ack claims it for the Ledger
and closes nothing (law: open-until-closed). ``post/inbox/<seat>.md`` is the rendered
view: open obligations first, oldest first, then what was already delivered.
"""

from __future__ import annotations

import json
import hashlib
from heapq import merge
from collections.abc import Callable, Collection
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import fcntl
import os
import secrets
import shlex
import stat
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

from . import durable, post_dir, post_timer, ship_locks
from .ship import ShipError
from .post_message import KINDS, REPLY_VERB, SECOND, Message, delivered_forms, line_ends, short_of, typed

SPEEDS = ("now", "interrupt")
HANDOFF_SPEED = 'fresh'  # stored marker for an explicit handoff, filed with post order --handoff
SHIP = "ship"  # the sender of the ship's own notices, and an inbox a seat may answer to
POST_TIMESTAMP_TICK_NS = 2_000_000_000  # conservative filesystem tick; see docs/design/post.md
_FIXED_REPORT = ContextVar('quarterdeck_fixed_report', default=None)
_READING = ContextVar('quarterdeck_post_reading', default=None)
_READERS = ContextVar('quarterdeck_post_readers', default=None)


@dataclass
class _Reading:
    stores: dict = field(default_factory=dict)
    attempts: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)
    delivery_candidates: bool = False
    delivery_attempts: _DeliveryAttemptPass | None = None
    observe_store: tuple[Path, Callable] | None = None
    observe_body: tuple[Store, Callable] | None = None
    names_complete: bool = True
    filed_to: str | None = None


@contextmanager
def reader_scope(*, store=None, attempts=None, delivery_candidates=False):
    """Reuse readers across readings, with optional candidates scoped to one delivery pass."""
    readers = _READERS.get()
    if readers is not None:
        yield readers
        return
    readers = _Reading()
    if store is not None and isinstance(getattr(store, 'dir', None), Path) and callable(getattr(store, '_load_current', None)):
        readers.stores[store.dir.absolute()] = store
    if attempts is not None and isinstance(getattr(attempts, 'dir', None), Path) and callable(getattr(attempts, '_all_current', None)):
        readers.attempts[attempts.dir.absolute()] = attempts
        if delivery_candidates and isinstance(attempts, Attempts):
            readers.delivery_attempts = _DeliveryAttemptPass(attempts)
    token = _READERS.set(readers)
    try:
        yield readers
    finally:
        _READERS.reset(token)
        if readers.delivery_attempts is not None:
            readers.delivery_attempts.close()


def delivery_attempt_pass(runtime):
    readers = _READERS.get()
    if readers is not None and readers.delivery_attempts is not None:
        candidates = readers.delivery_attempts
        if candidates.attempts.dir.absolute() == (runtime / 'post' / 'attempts').absolute():
            return candidates
    return None


def delivery_candidate_results(runtime):
    """Selection and observation only. Delivery admission reads current attempts."""
    candidates = delivery_attempt_pass(runtime)
    return candidates.results() if candidates is not None else None


@contextmanager
def reading_pass(*, store=None, attempts=None, delivery_candidates=False, observe_store=None, fresh=False,
                 filed_to=None, on_body_read=None):
    """One post/attempt view for a read-only presentation, discarded when it ends."""
    if not fresh and _READING.get() is not None:
        yield
        return
    reading = _Reading(delivery_candidates=delivery_candidates, observe_store=observe_store, filed_to=filed_to)
    if on_body_read is not None:
        reading.observe_body = (store, on_body_read)
    readers = _READERS.get()
    if readers is not None:
        reading.stores = readers.stores
        reading.attempts = readers.attempts
    if store is not None and isinstance(getattr(store, 'dir', None), Path) and callable(getattr(store, '_load_current', None)):
        reading.stores[store.dir.absolute()] = store
    if attempts is not None and isinstance(getattr(attempts, 'dir', None), Path) and callable(getattr(attempts, '_all_current', None)):
        reading.attempts[attempts.dir.absolute()] = attempts
    token = _READING.set(reading)
    try:
        yield
    finally:
        _READING.reset(token)


@contextmanager
def suspend_reading():
    """An inbox walk may yield between seats. Its snapshot cannot authorize writes or outlive the yield."""
    reading = _READING.get()
    token = _READING.set(None)
    try:
        yield
    finally:
        _READING.reset(token)
        if reading is not None:
            reading.values.clear()


def reading_value(kind, key, read):
    """Share successful observations only inside the current presentation."""
    reading = _READING.get()
    if reading is None:
        return read()
    key = kind, key
    if key not in reading.values:
        reading.values[key] = read()
    return reading.values[key]


def store_observation(runtime, *, observer=None):
    """Return the complete reading only to the requested observer when one is specified."""
    reading = _READING.get()
    if reading is not None and (observer is None or reading.observe_store is observer):
        return reading.values.get(('complete_store', (runtime / 'post' / 'store').absolute()))


def reading_names(folder):
    """A presentation's directory inventory; None outside a read-only view."""
    reading = _READING.get()
    if reading is None:
        return None
    key = folder.absolute()

    def missed(name):
        if name.endswith('.json'):
            reading.names_complete = False

    def read():
        try:
            return frozenset(name for name, _ in post_dir.list_children(folder, on_missing=missed))
        except FileNotFoundError:
            return frozenset()
    return reading_value('names', key, read)


def reading_names_complete():
    """Whether the current pass's name inventories lost any listed post files."""
    reading = _READING.get()
    return reading is None or reading.names_complete


def reading_missing(folder, name):
    """A valid absent leaf in this view; other names keep the ordinary reader."""
    if not post_dir._plain_name(name):
        return False
    names = reading_names(folder)
    return names is not None and name not in names


@contextmanager
def fixed_report(store, message):
    """Retain the four-field notification sink while publishing a saved identity.

    The caller owns admission and the durable intent. Small injected sinks keep
    their ordinary ``new`` interface; the real Store writes these exact bytes.
    """
    token = _FIXED_REPORT.set((store, message))
    try:
        yield
    finally:
        _FIXED_REPORT.reset(token)


def report_sink(message, default):
    fixed = _FIXED_REPORT.get()
    return fixed[0] if fixed is not None and fixed[1] == message else default


def now() -> datetime:
    return datetime.now().astimezone()


def __getattr__(name):
    if name == 'LockBusy':  # the bounded wait's refusal, by the name the jailed wait uses
        from .ship_locks import Busy
        return Busy
    raise AttributeError(name)


def _admission_lock(runtime: Path, seat: str) -> Path:
    from . import ship_locks
    return ship_locks.path(runtime, 'admission', hashlib.sha256(seat.encode()).hexdigest() + '.lock')


class AdmissionOwner:
    """One seat transition's own post admission: the exact lock it holds, by whom it was taken. A nested act of the
    same transition is admitted by it alone, never by opening the lock again (flock is not reentrant)."""

    def __init__(self, runtime: Path, seat: str, descriptor: int):
        info = os.fstat(descriptor)
        self.runtime, self.seat, self.descriptor = str(Path(runtime).resolve()), seat, descriptor
        self.lock = _admission_lock(runtime, seat)
        self.identity = (info.st_dev, info.st_ino)
        self.process, self.thread, self.active = os.getpid(), threading.get_ident(), True

    def owns(self, runtime: Path, seat: str) -> bool:
        """This very holder: the same seat and runtime, this process and thread, its descriptor still the lock."""
        if not self.active or seat != self.seat or str(Path(runtime).resolve()) != self.runtime:
            return False
        if os.getpid() != self.process or threading.get_ident() != self.thread:
            return False
        try:
            held, current = os.fstat(self.descriptor), self.lock.lstat()
        except OSError:
            return False
        return (held.st_dev, held.st_ino) == self.identity == (current.st_dev, current.st_ino)


_ADMISSION_OWNERS: ContextVar[tuple] = ContextVar('admission_owners', default=())

# A message saved straight into the store (Store.write: the service's own posts, and the few writers outside it named
# in the design note) waits past the longest relaunch hold (the old program's end, RELAUNCH_END_SECONDS 60 s, then the
# carriage and the window under the ordinary 30 s), one deadline for all its parties together, so that it never fails
# because its addressee is restarting. qd post does not wait here: it saves a drop at once (write_drop), which the
# service files later (publish_text) under the ordinary wait, retrying on a later pass.
POST_WAIT = 90.0
PASS_WAIT = 1.0  # a service pass waits at most this long in all for one seat's admission, then skips that seat
_PASS: ContextVar[dict | None] = ContextVar('service_pass_admission', default=None)
_FILED = ContextVar('service_filed_recipients', default=None)
_APPEND = ContextVar('service_delivery_append', default=None)
_LIMIT: ContextVar[dict | None] = ContextVar('shared_admission_limit', default=None)
_FINAL: ContextVar[dict | None] = ContextVar('final_transition_reserve', default=None)
_ASIDE: ContextVar[tuple | None] = ContextVar('delivery_aside', default=None)


@contextmanager
def delivery_aside(seat, why):
    """For the log alone (delivery_wait): one seat's waiting read, inside this scope, tells WHY what it set aside."""
    token = _ASIDE.set((seat, why))
    try:
        yield
    finally:
        _ASIDE.reset(token)
_OWNING: ContextVar[tuple | None] = ContextVar('owning_admission_wait', default=None)


@contextmanager
def final_reserve(runtime: Path, seat: str, seconds: float):
    """Arm one floor of SECONDS for SEAT's next own_admission under the current shared limit: the counted act's final
    transition admission, at its boundary. It is capped by that admission's base wait (an explicit wait, a service
    pass share or ship_locks.WAIT), used once, and never given to another seat, another owner, a nested or later
    shared limit, a plain admission (the notice's among them) or anything after this scope ends. Every other wait is
    as before, so an act's admission waits before its stop are at most its shared limit plus this one floor."""
    limit = _LIMIT.get()
    token = _FINAL.set(None if limit is None else dict(runtime=Path(runtime), seat=seat, seconds=seconds, limit=limit,
                                                      used=False))
    try:
        yield
    finally:
        _FINAL.reset(token)
# Who holds a seat's post admission, by a fixed kind its code path names (holder), for the one line a long hold writes
# once the lock is released: the innermost named path at the moment the lock is taken; 'other' where none is named.
HOLDER_KINDS = ('delivery', 'inbox render', 'model mismatch', 'compaction', 'qd post', 'fresh start', 'other')
SLOW_HOLD_SECONDS = 2.0  # a hold strictly longer than this is logged, compared unrounded
_HOLDER: ContextVar[str] = ContextVar('post_admission_holder', default='other')


@contextmanager
def holder(kind: str):
    """Name the code path under which every post admission taken here is held, by one of HOLDER_KINDS. Nothing of
    a wait, a hold or a decision changes; a nested path names its own admissions."""
    if kind not in HOLDER_KINDS:
        raise ValueError(f'unknown post admission holder kind: {kind}')
    token = _HOLDER.set(kind)
    try:
        yield
    finally:
        _HOLDER.reset(token)


@contextmanager
def shared_limit(seconds: float):
    """One deadline, ``seconds`` from now, for every post admission an act waits for: across every seat, explicit
    waits included, and counting the time the act spends on anything else, its checks too. Once the act owns a seat's
    admission for its transition (own_admission, before its stop), the deadline is lifted for the rest of this act,
    and the transition's own waits stand, even after it releases that admission. A deadline that runs out before
    then stays. Each call is its own act: a nested or later one starts afresh and lifts only itself."""
    token = _LIMIT.set({'deadline': time.monotonic() + seconds, 'lifted': False})
    try:
        yield
    finally:
        _LIMIT.reset(token)


@contextmanager
def limit_label(label: str):
    """Name the act under the current shared limit (shared_limit) by a fixed label, so that each post admission it
    waits for is logged with the seconds it waited and the budget that remained (_held). Nothing of the wait, the
    budget or the decision changes. Without a shared limit it names nothing; a nested shared_limit is unnamed."""
    limit = _LIMIT.get()
    if limit is None:
        yield
        return
    previous = limit.get('label')
    limit['label'] = label
    try:
        yield
    finally:
        if previous is None:
            limit.pop('label', None)
        else:
            limit['label'] = previous


def limit_name() -> str | None:
    """The fixed label of the act under the current shared limit, or None."""
    limit = _LIMIT.get()
    return limit.get('label') if limit is not None else None


def _log_admission_wait(runtime: Path, label: str, began: float, budget: float | None, bound: float,
                        outcome: str) -> None:
    """One line in the service's log: a named act's admission, its actual wait, the bound it waited under and the
    shared budget that remained when it began (None once the act owns its post and the budget is lifted). Fixed labels
    and seconds only, no seat name; a log that cannot be written changes nothing."""
    from .servicectl import append_log
    try:
        append_log(runtime, 'counted-fresh-admission', path=label, outcome=outcome,
                   waited_s=round(time.monotonic() - began, 3), bound_s=round(bound, 3),
                   budget_s=None if budget is None else round(budget, 3))
    except OSError:
        pass


@contextmanager
def service_pass(*, filed=None):
    """One service pass: an admission taken with the ordinary wait waits at most PASS_WAIT in all per seat. Once one
    seat's share is spent, each later admission of it in the pass makes one try without waiting: it is taken if the
    post has freed, else Busy at once. A caller that must keep an order (the drops of one sender) holds back its later
    acts itself; the next pass gives every seat its share again."""
    from .post_append import DeliveryAppend
    finish_filed_reading()
    append = DeliveryAppend(filed[0]) if filed is not None else None
    watching = _APPEND.set(append)
    token = _PASS.set({})
    observing = _FILED.set(filed)
    try:
        yield
    finally:
        _FILED.reset(observing)
        _PASS.reset(token)
        _APPEND.reset(watching)
        if append is not None:
            append.close()


def finish_filed_reading():
    """Drop any remaining evidence when a targeted drain ends or is skipped."""
    append = _APPEND.get()
    if append is not None:
        append.close()


@contextmanager
def ordinary_waits():
    """Inside a service pass, the ordinary wait (ship_locks.WAIT) again, as main has it: for a protocol that cannot
    skip a busy post safely once it has begun (compaction's fresh start, the finish of a recorded relaunch), whose
    carriage comes after its old launch was ended or retired."""
    token = _PASS.set(None)
    try:
        yield
    finally:
        _PASS.reset(token)


def _bounded(seat: str, wait: float | None) -> tuple[float, dict | None]:
    """The wait to use: an explicit one as given; the ordinary one, within a service pass, what is left of PASS_WAIT."""
    from . import ship_locks
    spent = _PASS.get()
    if wait is not None or spent is None:
        seconds, spent = (ship_locks.WAIT if wait is None else wait), None
    else:
        seconds = max(0.0, PASS_WAIT - spent.get(seat, 0.0))
    base = seconds
    limit = _LIMIT.get()
    if limit is not None and not limit['lifted']:
        seconds = min(seconds, max(0.0, limit['deadline'] - time.monotonic()))
        final, owning = _FINAL.get(), _OWNING.get()
        if (final is not None and not final['used'] and final['limit'] is limit and final['seat'] == seat
                and owning == (final['runtime'], seat)):
            final['used'] = True  # the transition's own admission, once: its floor, capped by its base wait
            seconds = max(seconds, min(base, final['seconds']))
    return seconds, spent


@contextmanager
def _held(runtime: Path, seat: str, wait: float | None):
    from . import ship_locks
    seconds, spent = _bounded(seat, wait)
    limit = _LIMIT.get()
    label = limit.get('label') if limit is not None else None
    budget = None if label is None or limit['lifted'] else max(0.0, limit['deadline'] - time.monotonic())
    began = time.monotonic()
    stack = ExitStack()
    try:
        descriptor = stack.enter_context(ship_locks.held(_admission_lock(runtime, seat), f'{seat}: post admission',
                                                         wait=seconds))
    except ship_locks.Busy:
        if spent is not None:
            spent[seat] = PASS_WAIT  # its share is spent: later tries in this pass do not wait
        if label is not None:
            _log_admission_wait(runtime, label, began, budget, seconds, 'busy')
        raise
    kind = _HOLDER.get()  # the path that took the lock
    acquired = time.monotonic()  # the hold is measured from here: its wait is not part of it
    if spent is not None:
        spent[seat] = spent.get(seat, 0.0) + (acquired - began)
    try:
        with stack:  # the admission is released whatever the log line meets
            if label is not None:
                _log_admission_wait(runtime, label, began, budget, seconds, 'admitted')
            yield descriptor
    finally:
        _log_long_hold(runtime, kind, seat, acquired)  # once the lock is released, whatever the act met


def _log_long_hold(runtime: Path, kind: str, seat: str, acquired: float) -> None:
    """One line in the service's log for a post admission held strictly longer than SLOW_HOLD_SECONDS, written after
    its lock is released: the holder's fixed kind, the seat whose lock it is and the seconds it was held, rounded to
    milliseconds only in the line. Best effort: nothing it meets reaches the act."""
    try:
        held = time.monotonic() - acquired
        if held > SLOW_HOLD_SECONDS:
            from .servicectl import append_log
            append_log(runtime, 'post-admission-held', kind=kind, seat=seat, held_s=round(held, 3))
    except Exception:
        pass


def admission_owner(runtime: Path, seat: str) -> AdmissionOwner | None:
    return next((owner for owner in _ADMISSION_OWNERS.get() if owner.owns(runtime, seat)), None)


@contextmanager
def _as_owner(runtime: Path, seat: str, descriptor: int):
    owner = AdmissionOwner(runtime, seat, descriptor)
    token = _ADMISSION_OWNERS.set(_ADMISSION_OWNERS.get() + (owner,))
    try:
        yield owner
    finally:
        owner.active = False
        _ADMISSION_OWNERS.reset(token)


@contextmanager
def reserve_notice(runtime: Path, desk: str):
    """Try the desk in name order without waiting. Activate its owner only around the notice, nested
    inside the seat's longer ownership, so releasing the desk restores the seat's token."""
    with _held(runtime, desk, 0) as descriptor:
        yield _as_owner(runtime, desk, descriptor)


@contextmanager
def own_admission(runtime: Path, seat: str, *, wait: float | None = None):
    """Take this seat's post admission for a whole transition, as its owner (AdmissionOwner)."""
    owning = _OWNING.set((Path(runtime), seat))  # only this acquisition may take an armed final_reserve
    try:
        with _held(runtime, seat, wait) as descriptor:
            _OWNING.reset(owning)
            owning = None
            if (limit := _LIMIT.get()) is not None:
                limit['lifted'] = True  # the act owns its post for its transition: its own waits stand from here
            with _as_owner(runtime, seat, descriptor) as owner:
                yield owner
    finally:
        if owning is not None:
            _OWNING.reset(owning)


@contextmanager
def admission(runtime: Path, seat: str, *, wait: float | None = None):
    """Serialize publication/transition claims, never program startup; locks are not reentrant.

    The lock lives under runtime/locks, which every jail hides, and the wait for it is bounded. Inside a transition
    that owns this seat's admission (own_admission), in its own process and thread, the owner admits the act; any
    other caller waits for the lock as always: within a service pass, the ordinary wait is the pass's short one."""
    if admission_owner(runtime, seat) is not None:
        yield
        return
    with _held(runtime, seat, wait):
        yield


def as_read(imports: dict, identifier: str) -> dict:
    """The import record a load read for a message, as projected's argument; nothing where it read none."""
    return {'imported': imports[identifier]} if identifier in imports else {}


def parties(runtime: Path, message: Message) -> set[str]:
    """Admit a potential closing reply at its sender as well as its recipient. The sender may be the
    addressee of the original order or question even when the reply goes to ship."""
    from .fleet_post import local_view
    viewed = local_view(runtime, message)
    names = {viewed.to}
    if message.kind in ('report', 'answer') and message.re:
        names.add(viewed.sender)
    return names


def marked_handoff(runtime: Path, message: Message) -> bool:
    """Recognize a filed local handoff independently of today's seat declaration."""
    if message.speed != HANDOFF_SPEED or message.kind != 'order' or message.sender != message.to:
        return False
    from . import fleet_post, forward_post
    if message.to == SHIP or not fleet_post.component(message.to):
        return False
    return (fleet_post.provenance(runtime, message.id) is None
            and forward_post.recorded(runtime, message.id, imported=None) is None)


def self_reply(message: Message) -> bool:
    """A report or answer a local seat sent to itself: filed and readable in its thread, never typed into its pane,
    since nothing in it is for the seat to act on. A seat of another ship keeps its qualified address, so the same
    name on two ships is two seats."""
    return message.kind in ('report', 'answer') and message.sender == message.to and '@' not in message.to


def successor_only(runtime: Path, store, message: Message) -> bool:
    """Identify the seat's own handoff independently of any current reservation or delivery window."""
    if message.kind != 'order' or message.sender != message.to:
        return False
    if marked_handoff(runtime, message):
        return True
    if not message.re:
        return False
    from . import compaction, fresh_handoff, handoff_refresh
    try:
        request = store.get(message.re)
    except ShipError:
        return False
    if handoff_refresh.refresh_reply(runtime, message, request):
        return True
    if (request.id, request.kind, request.sender, request.to) != (message.re, 'order', SHIP, message.to):
        return False
    if compaction.threshold_form(request):
        return True
    if request.subject in fresh_handoff.SUBJECTS and request.re is None:
        return True
    try:
        data = compaction.load(runtime, message.to)
    except ShipError:
        return False
    return data is not None and request.id in data['protocol_requests']


def _eligible_handoff(runtime: Path, message: Message) -> bool:
    """A new marked drop must come from a currently declared seat that carries handoffs."""
    if not marked_handoff(runtime, message):
        return False
    from . import ship
    folder = runtime.parent
    seats = reading_value('handoff-seats', folder.absolute(), lambda: ship._from_text(
        (folder / 'ship.toml').read_text(), folder, resolve_paths=False).seats)
    spec = seats.get(message.to)
    return spec is not None and spec.role != 'hand'


def _single_link(info):
    """Link count is optional for reading, required for a directory watch."""
    try:
        count = info.st_nlink
    except Exception:
        return False
    return type(count) is int and count == 1


def _arrival_order(message: Message):
    return message.at, message.id


def _file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode


class _Inventory:
    """The service's own store, kept proved complete across its filings and drains, taking in only changed names.

    A watch on the store directory (post_index.DirectoryChanges) is made before a canonical read's stamp and listing
    (arm); whatever it had reported is consumed there and forces that read to list. When that read listed the store,
    nothing touched the directory during it, the path still names the watched directory at its stamp, the inventory
    is complete and single-link, and the projection's own inputs (service_inbox.projection: the ship file, the
    post's import, addressed and forwarded folders, with their ancestors) stood the same before and after it and are
    aged, the read becomes the baseline (seeded); a reused older listing never does.
    A later read takes in only the names the watch reports since (read). Each drain is bracketed by the path's
    identity and stamps; an empty drain must leave the stamp as the baseline had it; and nothing is published, quiet
    or changed, before a final drain is empty, the path's stamp is the same, the projection's inputs are unchanged and
    aged, and the reading's names are complete. Anything else, at any step, is a canonical refresh that lists the
    store whatever its stamp says: a lost or overflowed watch, a replaced directory, movement within a bracket, a
    second name before the finish, a temporary alone, a removed, rewritten, linked or unreadable file, a declared
    route, a young or changed projection input, a clock that went back. The baseline is invalidated before anything
    that can fail and restored only by a publication; consumed names are never retried from it, and no certificate
    survives a failed seed.

    Publication builds new lists and mappings and assigns them at once; nothing a reading pass already holds is
    changed, and a quiet read copies nothing. The watch never grants the time certificate: _cache_at is given only by
    the canonical listing's own rule, so a quiet reading whose stamps have aged without one goes to that listing
    once, and a quiet reading keeps a certificate it already had, unchanged. Where the watch is unsupported, or routes
    are declared, the store reads canonically, aged reuse included, and nothing here forces a full read again.
    """

    def __init__(self, store: 'Store'):
        self.store = store
        self.runtime = store.dir.parent.parent
        self.watch = None
        self.armed = False
        self.armed_context = None  # the projection's inputs as they stood when the watch was armed
        self.baseline = None  # (cache, validated, imports, projection inputs): what was last published, apart
        self.started = None  # the last seed's or publication's clock
        self.retry_at = float('-inf')  # an unsupported watch is tried again only after the index's retry interval
        self.tried = False  # whether a watch has been tried at all: before that, its availability is unknown
        self.unavailable = None  # why the last try could not make a watch (file_watch's fixed words), else None
        self.copied = 0  # entries copied into new structures, for the cost's own measure
        self.taken = 0  # names taken in by deltas

    @property
    def watched(self) -> bool:
        return self.baseline is not None

    def close(self) -> None:
        self.baseline, self.armed = None, False
        if self.watch is not None:
            watch, self.watch = self.watch, None
            watch.close()

    def _lose(self) -> None:
        """Every failed proof ends here: the next read lists the store, whatever its stamp says."""
        self.close()
        self.store._cache = None
        self.store._cache_at = None

    def arm(self) -> bool:
        """Before a canonical read: make the watch, or drain it. True when that consumed a report or found the watch
        lost, so that the read must list rather than reuse a certified stamp."""
        self.armed, self.baseline, self.armed_context = False, None, None
        try:
            return self._arm()
        except Exception:
            self.close()  # an optional watch never changes the canonical read
            return True

    def _arm(self) -> bool:
        from .forward_post import declared
        consumed = False
        if declared(self.runtime):
            self.close()  # routes preclude it: canonical, as before
            return False
        if self.watch is not None:
            others = []
            names = self.watch.names(others=others)
            if names is None:
                self.close()
                consumed = True
            elif names or others:
                consumed = True
        if self.watch is None:
            if time.monotonic() < self.retry_at:
                return consumed
            from .post_index import WATCH_RETRY_SECONDS, DirectoryChanges
            try:
                descriptor = post_dir.open_directory(self.store.dir, create=False)
            except FileNotFoundError:
                return consumed
            try:
                info = os.fstat(descriptor)
                watch = DirectoryChanges(descriptor, (info.st_dev, info.st_ino))
            finally:
                os.close(descriptor)
            self.tried = True
            if watch.fd is None:
                self.unavailable = watch.cause or 'unsupported'  # said by the service, never by this reader
                self.retry_at = time.monotonic() + WATCH_RETRY_SECONDS
                return consumed
            self.unavailable = None
            self.watch = watch
        self.armed_context = self._projection()  # before the listing: a change during it forbids the seed
        self.armed = True
        return consumed

    def _path(self):
        """The store path's own identity and times, only while it names the watched directory."""
        info = post_dir.metadata(self.store.dir)
        if (info is None or not stat.S_ISDIR(info.st_mode) or self.watch is None
                or (info.st_dev, info.st_ino) != self.watch.identity):
            return None
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns

    def _bracket(self):
        """One drain between two readings of the path: the names, whether anything else stirred, the stamp."""
        before = self._path()
        if before is None:
            return None
        others = []
        names = self.watch.names(others=others)
        if names is None or self._path() != before:
            return None  # lost, overflowed, or moved within the bracket
        return names, bool(others), before

    def _projection(self):
        from .service_inbox import projection
        return projection(self.runtime)

    @staticmethod
    def _aged(context, started) -> bool:
        now = time.time_ns()
        return all(item.aged(started) and item.changed <= now for item in context)

    def _context(self, context, started) -> bool:
        """The projection's own inputs, unwatched: no declared route, unchanged since the baseline, all aged."""
        from .forward_post import declared
        return not declared(self.runtime) and self._projection() == context and self._aged(context, started)

    def _finish(self, stamp, context, started) -> bool:
        """Before any publication: a final empty drain at the same stamp, the projection again, complete names."""
        final = self._bracket()
        return (final is not None and not final[0] and not final[1] and final[2] == stamp
                and self._context(context, started) and reading_names_complete())

    def seeded(self, started: int, *, listed: bool) -> None:
        """After a canonical read: keep it as the baseline only if it listed the store under this watch, nothing
        stirred during it, the projection's inputs stood the same before and after it, and it is proved. Whatever
        else, no certificate it leaves can stand for a change the watch reported or lost."""
        if not self.armed:
            return
        self.armed = False
        armed_context, self.armed_context = self.armed_context, None
        store = self.store
        try:
            others = []
            names = self.watch.names(others=others)
            if names is None or names or others:
                if names is None:
                    self.close()
                store._cache_at = None  # what stirred is consumed: the next read lists again
                return
            cache = store._cache
            if (not listed or cache is None or not store._validated_complete or not store._single_links
                    or not reading_names_complete()):
                return  # a reused older listing, or one that cannot establish a negative, seeds nothing
            if self._path() != cache[0][:4]:
                self.close()
                store._cache_at = None
                return
            from .forward_post import stamp as projection_stamp
            context = self._projection()
            if (context != armed_context
                    or projection_stamp(self.runtime, canonical=True) != cache[0][4]):
                store._cache_at = None  # the projection moved during the read: never a seed, nor a certificate
                return
            if (not self._aged(context, started) or self.started is not None and started < self.started):
                return
        except Exception:
            self.close()
            store._cache_at = None
            return
        self.baseline, self.started = (cache, store._validated, store._imports, context), started

    def read(self, cached_at):
        """The kept inventory with only the reported names taken in, or None for the canonical read."""
        baseline, self.baseline = self.baseline, None  # invalidated first; only a publication restores it
        if baseline is None:
            return None
        try:
            kept = self._read(baseline, cached_at)
        except Exception:
            kept = None  # the canonical read meets whatever is real, and raises it there as before
        if kept is None:
            self._lose()
        return kept

    def _read(self, baseline, cached_at):
        cache, validated, imports, context = baseline
        started = time.time_ns()
        if self.watch is None or started < self.started:
            return None
        first = self._bracket()
        if first is None or not self._context(context, started):
            return None
        names, others, stamp = first
        if not names:
            if others or stamp != cache[0][:4]:
                return None  # a temporary alone, or a move nothing explains
            return self._quiet(baseline, cached_at, started, stamp)
        built = self._delta(cache, validated, imports, names, started)
        if built is None or not self._finish(stamp, context, started):
            return None  # not quiet at the finish: canonical, no retry from the old baseline
        messages, replies, validated, imports = built
        self._publish(((*stamp, cache[0][4]), messages, replies), validated, imports, context, started)
        self.taken += len(names)
        return messages, replies

    def _publish(self, cache, validated, imports, context, started, cached_at=None) -> None:
        store = self.store
        store._validated, store._imports = validated, imports
        store._validated_complete = store._single_links = True
        store._validated_context = (cache[0][0], cache[0][1], cache[0][4])
        store._cache, store._cache_at = cache, cached_at
        self.baseline, self.started = (cache, validated, imports, context), started

    def _quiet(self, baseline, cached_at, started, stamp):
        """Nothing changed: the baseline again, unchanged and uncopied, after its own final drain."""
        cache, validated, imports, context = baseline
        if cached_at is not None and self.store._cache is cache and cached_at <= started:
            certified = cached_at  # certified before by the listing rule, and still the very same reading
        else:
            newest = max(stamp[2], stamp[3], *(max(item[-2:]) for item in cache[0][4] if item is not None),
                         *(item.changed for item in context))
            if newest + POST_TIMESTAMP_TICK_NS < started:
                return None  # aged without a certificate: the canonical listing gives it, by its own rule
            certified = None
        if not self._finish(stamp, context, started):
            return None
        self._publish(cache, validated, imports, context, started, certified)
        return cache[1], cache[2]

    def _message(self, path, record):
        from .fleet_post import local_view, stable_bytes
        store = self.store
        if record is None:
            text = store._read_body(path, post_dir.read_text)
            return local_view(self.runtime, Message.from_json(text), imported=None)
        data = store._read_body(path, stable_bytes)
        return local_view(self.runtime, Message.from_json(data.decode('utf-8')), data=data, imported=record)

    def _delta(self, cache, validated, imports, names, started):
        """New structures with exactly the reported names inserted, or None at the first doubt."""
        from bisect import insort
        from .fleet_post import provenance, unrouted
        store = self.store
        local = unrouted(self.runtime)
        messages, replies = list(cache[1]), dict(cache[2])
        validated, imports = dict(validated), dict(imports)
        self.copied += len(messages) + len(replies) + len(validated) + len(imports)
        for name in sorted(names):
            path = store.dir / name
            if not post_dir._plain_name(name) or name in validated:
                return None  # a held file touched, or a name not plain: immutability doubted
            info = post_dir.metadata(path)
            if (info is None or not stat.S_ISREG(info.st_mode) or not _single_link(info)
                    or max(info.st_mtime_ns, info.st_ctime_ns) > time.time_ns()):
                return None  # removed, linked, not a file, or from the future
            record = None if local is not None and local(path.stem) else provenance(self.runtime, path.stem)
            message = self._message(path, record)
            after = post_dir.metadata(path)
            if after is None or _file_identity(after) != _file_identity(info) or name != f'{message.id}.json':
                return None
            checked = time.time_ns()
            changed = max(info.st_mtime_ns, info.st_ctime_ns)
            certified = started if changed + POST_TIMESTAMP_TICK_NS < started <= checked else None
            validated[name] = (_file_identity(info), record, message, certified)
            imports[path.stem] = record
            insort(messages, message, key=_arrival_order)
            if message.re:
                thread = list(replies.get(message.re, ()))
                self.copied += len(thread)
                insort(thread, message, key=_arrival_order)
                replies[message.re] = thread
        return messages, replies, validated, imports


class Store:
    """Every message of a ship, one immutable file each."""

    def __init__(self, runtime: Path, *, inventory: bool = False):
        self.dir = runtime / "post" / "store"
        # The service's own store alone keeps a watched inventory across its filings and drains (_Inventory);
        # every other Store reads as before.
        self._inventory = _Inventory(self) if inventory else None
        self._cache: tuple[tuple[object, ...], list[Message], dict[str, list[Message]]] | None = None
        self._cache_at: int | None = None
        self._validated: dict[str, tuple[tuple[int, ...], object, Message, int | None]] = {}
        self._validated_context: tuple[object, ...] | None = None
        self._single_links = False
        self._validated_complete = False  # every listed message has a validated entry
        self._reference_messages: list[Message] | None = None
        self._references: dict[str, list[Message]] = {}
        self._delivery_recipients = None
        self._short_messages: list[Message] | None = None
        self._short_set: frozenset[str] = frozenset()
        self._imports: dict[str, object] = {}

    def new(self, kind: str, sender: str, to: str, body: str, **fields) -> Message:
        fixed = _FIXED_REPORT.get()
        if fixed is not None and fixed[0] is self:
            message = fixed[1]
            if (kind, sender, to, body) != (message.kind, message.sender, message.to, message.body) or fields:
                raise ShipError('fixed notification differs from its saved intent')
            self._write(message)  # its publisher already owns admission
            return message
        message = self.prepare(kind, sender, to, body, **fields)
        self.write(message)
        from .fleet_post import local_view, provenance
        from .forward_post import projected
        runtime = self.dir.parent.parent
        imported = provenance(runtime, message.id)  # read once: the view and its route lookup take it as read
        return projected(runtime, local_view(runtime, message, imported=imported),
                         open_obligation=message.kind in ("order", "question"), imported=imported)

    def prepare(self, kind: str, sender: str, to: str, body: str, *, taken: set[str] | None = None,
                short_taken=None, re: str | Message | None = None, **fields) -> Message:
        """Construct an immutable intent before publication, without changing its format.

        A caller that already resolved a reply in this reading can pass its Message as ``re``.
        ``taken`` is a filing round's set of shorts (see ``_new_id``); the short chosen here is added to it."""
        if kind not in KINDS:
            raise ShipError(f"no message kind {kind!r}; the kinds are {', '.join(KINDS)}")
        if fields.get("speed") not in (None, *SPEEDS):
            raise ShipError(f"no speed {fields['speed']!r}; --now or --interrupt")
        if isinstance(re, Message):
            re = re.id
        elif re:
            re = self.get(re).id
        from .fleet_post import wire_parties
        sender, to = wire_parties(self.dir.parent.parent, sender, to)
        at = now()
        message = Message(self._new_id(kind, sender, at, taken=taken, short_taken=short_taken),
                          kind, sender, to, at, body, re=re, **fields)
        return message

    def _new_id(self, kind: str, sender: str, at: datetime, *, taken: set[str] | None = None, short_taken=None) -> str:
        """A fresh id whose short no stored message and no listed drop holds, in a bounded number of draws.

        Avoided: the store's shorts, and either a filing round's ``taken`` (the shorts it has prepared and the
        drop windows it has listed, to which the chosen short is added) or, outside a round, each drop folder's
        window of DROP_MAX_FILES names. No drop folder is listed past its window: a queued short beyond it may
        be drawn again, and Store.get then refuses that short as ambiguous, never guesses. The sender's own
        drop is asked by name for the exact candidate, which no window can miss. After ID_DRAWS draws it
        refuses with a fixed reason; it never spins.
        """
        if short_taken is None:
            short_taken = self._shorts().__contains__
        avoid = set(window_shorts(self.dir.parent.parent) if taken is None else taken)
        from .post_view import taken_shorts
        avoid.update(taken_shorts(self.dir.parent))  # inside a jail's view, the shorts other seats' messages hold
        try:
            own = drop_dir(self.dir.parent.parent, sender)
        except ShipError:
            own = None
        for _ in range(ID_DRAWS):
            candidate = f"{kind[:3]}-{at.strftime('%Y%m%d-%H%M')}-{sender}-{secrets.token_hex(SHORT_ID_BYTES)}"
            short = short_of(candidate)
            if short in avoid or short_taken(short) or (own is not None and not _absent(own / f"{candidate}.json")):
                continue
            if taken is not None:
                taken.add(short)
            return candidate
        raise IdSpaceExhausted(ID_SPACE_REASON)

    def write(self, message: Message) -> Path:
        return self._admitted(message, lambda: self._write(message), wait=POST_WAIT)

    def publish_text(self, message: Message, text: str) -> Path:
        """File a drop's exact text. Admission is taken here; the bytes are not rewritten."""
        if Message.from_json(text) != message:
            raise ShipError("drop bytes are not this message")

        def publish():
            return self._write_text(message, text)

        def replay():
            # An eligible local ship order only. Other writes never enter here.
            # One publish. A later call in this pass could file the label after readiness released.
            if not post_timer.eligible(message):
                return None
            self._reserve_publication(message)  # destination, before any label moves
            post_timer.publish(self.dir.parent.parent, message, text)  # drop check, then the label, once
            from .fleet_post import local_view
            return local_view(self.dir.parent.parent, message)

        append = _APPEND.get()
        if append is None:
            return self._admitted(message, publish, replay=replay)
        with append.filing(self, message, text):
            return self._admitted(message, publish, replay=replay)

    def _admitted(self, message: Message, publish, *, wait: float | None = None, replay=None) -> Path:
        """Take admission for the message's parties, then publish it through the given writer. A post's own save
        waits POST_WAIT; a drop's filing (publish_text) waits as ordinary, and in a service pass is retried later.

        For an eligible local ship order, ``replay`` files its label once, after the destination check, and returns
        the view the three hooks share. That view is taken before the message bytes are written."""
        runtime = self.dir.parent.parent
        from .fleet_post import local_view
        viewed = local_view(runtime, message)
        names = parties(runtime, message)
        deadline = None if wait is None else time.monotonic() + wait  # one deadline for every party
        with ExitStack() as held:
            for name in sorted(names):
                left = None if deadline is None else max(0.0, deadline - time.monotonic())
                held.enter_context(admission(runtime, name, wait=left))
            if replay is not None and (replayed := replay()) is not None:
                viewed = replayed
            from . import compaction, delivery_hold
            try:
                compaction.protect_closure(runtime, viewed)
                compaction.admitting(runtime, viewed)
            except ShipError as error:
                # Only this fixed producer reason is safe to show in a hold.
                if error.args == (DROP_ADMISSION_REASON,):
                    raise _AdmissionRefused(DROP_ADMISSION_REASON) from None
                raise
            published = publish()
            # Only a published handoff arms a hold, under the same admission: a failed publication arms nothing.
            delivery_hold.admitting(runtime, self, viewed)
            from . import raise_order
            raise_order.admitting(runtime, viewed)  # a raise order's filing record, kept only for the captain's proof
            # A scheduling hint only. Never enter a door, read attempts or take another lock here.
            # Include service posts through a second Store, but never another ship's traffic.
            filed = _FILED.get()
            if filed is not None and runtime == filed[0] and viewed.kind != 'ack':
                filed[1].setdefault(viewed.to, None)
            return published

    def _write(self, message: Message) -> Path:
        """Publish while the caller holds admission; fixed-intent recovery verifies first."""
        return self._write_text(message, message.to_json())

    def _reserve_publication(self, message: Message) -> Path:
        """Destination checks only. Creates no message file and moves no timer label."""
        post_dir.ensure_directory(self.dir)
        if '@' in message.to:
            from .fleet_post import prepare_outbound
            prepare_outbound(self.dir.parent.parent)
        from .forward_post import prepare
        prepare(self.dir.parent.parent, message)
        path = self.dir / f"{message.id}.json"
        if post_dir.exists(path):
            raise ShipError(f"{message.id} exists; messages are immutable")  # law: post-is-files
        if message.timer is not None:
            raise ShipError('post a timer order through the ship drop')
        return path

    def _write_text(self, message: Message, text: str) -> Path:
        """Publish while the caller holds admission. A name already there is refused, link or not.

        The timer label is not moved here. An eligible drop files it once, before these bytes."""
        path = self._reserve_publication(message)
        durable.replace_file(path, text)
        self._cache = None
        self._cache_at = None
        return path

    def _loaded(self) -> tuple[list[Message], dict[str, list[Message]]]:
        reading = _READING.get()
        if reading is not None:
            key = self.dir.absolute()
            reader = reading.stores.setdefault(key, self)
            observation = reading.observe_store
            if observation is not None and key == observation[0] and ('store', key) not in reading.values:
                return reading_value('store', key, lambda: reader._observe_current(reading, key, observation[1]))
            return reading_value('store', key, reader._load_current)
        return self._load_current()

    def _observe_current(self, reading, key, generation):
        before = generation()
        loaded = self._load_current()
        # Completeness of this read is distinct from whether a later pass
        # can reuse it across the filesystem timestamp bucket.
        if self._validated_complete and self._cache is not None and self._cache[1] is loaded[0]:
            reading.values['complete_store', key] = (loaded[0], before, generation())
        return loaded

    def _read_body(self, path, read):
        """Count a returned body before parsing it, only in the observing presentation."""
        reading = _READING.get()
        observer = reading.observe_body if reading is not None else None
        if observer is None or observer[0] is not self:
            return read(path)
        try:
            data = read(path)
        except UnicodeDecodeError:
            observer[1]()  # the bytes were read, even if they were not text
            raise
        observer[1]()
        return data

    def _refresh_messages(self, children, context, started):
        """Reuse immutable files only after a complete, unchanged identity inventory."""
        from .fleet_post import local_view, provenance, stable_bytes, unrouted
        runtime = self.dir.parent.parent
        local = unrouted(runtime)  # in a reading pass, one listing answers for every message without an import
        previous = self._validated
        self._validated = {}  # a failed refresh cannot leave a partial certificate
        self._validated_complete = False
        self._validated_context, old_context = context, self._validated_context
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_mode)
        inventory = []
        self._imports = imports = {}  # each message's import record as read here, for the route lookup after
        reread = context != old_context
        complete = True
        self._single_links = True
        for name, info in sorted(children):
            if not name.endswith('.json'):
                continue
            path = self.dir / name
            if stat.S_ISLNK(info.st_mode):
                if post_dir.gone(path):
                    complete = False
                    continue
                post_dir._link_held(path)
            if not stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                complete = False
                continue
            if self._single_links and not _single_link(info):
                self._single_links = False  # a write via another name can escape this directory's watch
            record = None if local is not None and local(path.stem) else provenance(runtime, path.stem)
            imports[path.stem] = record
            key = identity(info)
            cached = previous.get(path.name)
            if cached is not None and (cached[0] != key or cached[1] != record):
                reread = True
            inventory.append((path, info, key, record, cached))
        if previous.keys() - {path.name for path, *_ in inventory}:
            reread = True
        messages, validated = [], {}
        for path, info, key, record, cached in inventory:
            if cached is not None and cached[3] is not None and cached[3] <= started and not reread:
                message = cached[2]
                validated[path.name] = cached
            else:
                try:
                    # The import record was read above (or known absent from the listing): local_view and its
                    # route lookup take it as read, so each message's files are read once.
                    if record is None:
                        text = self._read_body(path, post_dir.read_text)
                        message = local_view(runtime, Message.from_json(text), imported=None)
                    else:
                        data = self._read_body(path, stable_bytes)
                        message = local_view(runtime, Message.from_json(data.decode('utf-8')), data=data,
                                             imported=record)
                except post_dir.NotRegular:
                    complete = False
                    continue
                except FileNotFoundError:
                    if not post_dir.gone(path):
                        raise
                    complete = False
                    continue
                try:
                    after = path.lstat()
                except FileNotFoundError:
                    after = None
                checked = time.time_ns()
                # A recent read cannot certify a coarse or racing file timestamp.
                if after is not None and identity(after) == key and stat.S_ISREG(info.st_mode):
                    certified = (started if max(info.st_mtime_ns, info.st_ctime_ns)
                                 + POST_TIMESTAMP_TICK_NS < started <= checked else None)
                    validated[path.name] = (key, record, message, certified)
                else:
                    complete = False  # changed while read: never reused, and the listing stays untrusted
            if path.name != f'{message.id}.json':
                complete = False
            messages.append(message)
        self._validated, self._validated_complete = validated, complete
        return messages

    def _load_current(self) -> tuple[list[Message], dict[str, list[Message]]]:
        """Immutable messages and replies; recent directory listings stay untrusted."""
        reading = _READING.get()
        if reading is not None and reading.filed_to is not None:
            append = _APPEND.get()
            if append is not None and append.watch is not None:
                result = append.read(self, reading.filed_to, selection=reading.delivery_candidates)
                if result is not None:
                    return result
        cached_at = self._cache_at
        self._cache_at = None  # a failed refresh cannot certify the previous listing
        started = time.time_ns()
        if not post_dir.under_post(self.dir):
            try:
                info = self.dir.stat()
            except FileNotFoundError:
                self._cache = None
                return [], {}
            checked = time.time_ns()
            from .forward_post import stamp as projection_stamp
            stamp = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns,
                     projection_stamp(self.dir.parent.parent))
            if (self._cache is None or self._cache[0] != stamp or cached_at is None
                    or not cached_at <= started <= checked):
                with os.scandir(self.dir) as entries:
                    paths = [self.dir / entry.name for entry in entries if entry.name.endswith('.json')]
                from .fleet_post import local_view, provenance, stable_bytes

                imports = {}

                def read(path):
                    # The import record is read once, and passed on to the view and, below, the route lookup.
                    imported = imports[path.stem] = provenance(self.dir.parent.parent, path.stem)
                    if imported is None:
                        text = self._read_body(path, type(path).read_text)
                        return local_view(self.dir.parent.parent, Message.from_json(text), imported=None)
                    data = self._read_body(path, stable_bytes)
                    return local_view(self.dir.parent.parent, Message.from_json(data.decode('utf-8')), data=data,
                                      imported=imported)

                messages = []
                for path in paths:
                    try:
                        messages.append(read(path))
                    except FileNotFoundError:
                        if not post_dir.gone(path):
                            raise
                messages.sort(key=lambda m: (m.at, m.id))
                replies: dict[str, list[Message]] = {}
                for message in messages:
                    if message.re:
                        replies.setdefault(message.re, []).append(message)
                # Decide openness before projecting declarations: an old closing report
                # must keep its order closed, and settled history keeps its old address.
                from .forward_post import declared, projected
                routes = declared(self.dir.parent.parent)
                if routes:
                    messages = [projected(self.dir.parent.parent, m, open_obligation=(
                        m.kind in ("order", "question") and not any(
                            r.kind == ("report" if m.kind == "order" else "answer")
                            and (m.kind != "order" or r.sender == m.to)
                            for r in replies.get(m.id, ()))), **as_read(imports, m.id))
                        if m.to in routes else m for m in messages]
                    replies = {}
                    for message in messages:
                        if message.re:
                            replies.setdefault(message.re, []).append(message)
                self._cache = (stamp, messages, replies)
                finished = time.time_ns()
                # Certify only a listing begun after the entire timestamp bucket.
                # An unsafe listing must be refreshed even when its stamp has aged.
                if max(info.st_mtime_ns, info.st_ctime_ns) + POST_TIMESTAMP_TICK_NS < started <= checked <= finished:
                    self._cache_at = started
            else:
                self._cache_at = cached_at
            return self._cache[1], self._cache[2]
        inventory = self._inventory
        if inventory is not None:
            kept = inventory.read(cached_at)
            if kept is not None:
                return kept
            if self._cache is None:
                cached_at = None  # a lost inventory forces the listing below, never a stale stamp's reuse
            if inventory.arm():  # its watch exists before the stamp and the listing below
                cached_at = None  # what it had reported is consumed: this read lists
            before = self._cache
        try:
            descriptor = post_dir.open_directory(self.dir, create=False)
        except FileNotFoundError:
            self._cache = None
            self._validated = {}
            self._validated_complete = True  # the canonical store is absent
            return [], {}
        try:
            info = os.fstat(descriptor)
            checked = time.time_ns()
            from .forward_post import stamp as projection_stamp
            stamp = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns,
                     projection_stamp(self.dir.parent.parent, canonical=True))
            if (self._cache is None or self._cache[0] != stamp or cached_at is None
                    or not cached_at <= started <= checked):
                listed = True

                def missed(name):
                    nonlocal listed
                    if name.endswith('.json'):
                        listed = False

                try:
                    children = post_dir.list_children(self.dir, with_stat=True, on_missing=missed)
                except FileNotFoundError:
                    children = []
                    listed = False
                messages = self._refresh_messages(children, (stamp[0], stamp[1], stamp[4]), started)
                self._validated_complete = listed and self._validated_complete and reading_names_complete()
                imports = self._imports
                messages.sort(key=lambda m: (m.at, m.id))
                replies: dict[str, list[Message]] = {}
                for message in messages:
                    if message.re:
                        replies.setdefault(message.re, []).append(message)
                # Decide openness before projecting declarations: an old closing report
                # must keep its order closed, and settled history keeps its old address.
                from .forward_post import declared, projected
                routes = declared(self.dir.parent.parent)
                if routes:
                    messages = [projected(self.dir.parent.parent, m, open_obligation=(
                        m.kind in ("order", "question") and not any(
                            r.kind == ("report" if m.kind == "order" else "answer")
                            and (m.kind != "order" or r.sender == m.to)
                            for r in replies.get(m.id, ()))), **as_read(imports, m.id))
                        if m.to in routes else m for m in messages]
                    replies = {}
                    for message in messages:
                        if message.re:
                            replies.setdefault(message.re, []).append(message)
                self._cache = (stamp, messages, replies)
                finished = time.time_ns()
                # Certify only a listing begun after the entire timestamp bucket.
                # An unsafe listing must be refreshed even when its stamp has aged.
                projection_times = (max(item[-2:]) for item in stamp[4] if item is not None)
                newest = max(info.st_mtime_ns, info.st_ctime_ns, max(projection_times, default=0))
                if (self._validated_complete and all(entry[3] is not None for entry in self._validated.values())
                        and newest + POST_TIMESTAMP_TICK_NS < started <= checked <= finished):
                    self._cache_at = started
            else:
                self._cache_at = cached_at
            if inventory is not None:
                inventory.seeded(started, listed=self._cache is not before)
            return self._cache[1], self._cache[2]
        finally:
            os.close(descriptor)

    def all(self) -> list[Message]:
        """Every message, oldest first."""
        return list(self._loaded()[0])

    def certified_inventory_stamp(self, messages):
        """The complete, aged inventory that supplied this reading, if it has one."""
        if (self._validated_complete and self._cache_at is not None and self._cache is not None
                and self._cache[1] == messages):
            return self._cache[0]
        return None

    def canonical_inventory(self) -> list[Message]:
        """Read afresh, keeping the reader-owned list's identity while its proof holds."""
        with reading_pass(store=self, fresh=True):
            return self._loaded()[0]

    def proved_inventory(self) -> list[Message] | None:
        """The current presentation's messages, only from an aged, complete canonical read."""
        messages = self._loaded()[0]
        if not post_dir.under_post(self.dir) or not self._validated_complete:
            return None
        if self._cache is None or (self._cache[1] is messages and self._cache_at is not None):
            return messages
        return None

    def inventory_complete(self) -> bool:
        """Whether the last canonical store reading can establish negative evidence."""
        return self._validated_complete

    def close(self) -> None:
        """Close the kept inventory's watch, if this store keeps one; the store reads canonically afterwards."""
        if self._inventory is not None:
            self._inventory.close()

    def reply_inventory_complete(self):
        """The reader supplying this pass must have seen the whole store to prove a receipt."""
        reading = _READING.get()
        reader = reading.stores.get(self.dir.absolute(), self) if reading is not None else self
        return reading_names_complete() and (not post_dir.under_post(self.dir) or reader.inventory_complete())

    def delivery_inventory_watchable(self, messages):
        """Only the same complete, single-link inventory can be covered by a directory watch."""
        return (self._cache is not None and self._cache[1] is messages
                and self.inventory_complete() and self._single_links)

    def _shorts(self) -> frozenset[str]:
        """The stored shorts, built once for each load of the store as get's index is, not once for each id."""
        messages = self._loaded()[0]
        if messages is not self._short_messages:
            self._short_messages, self._short_set = messages, frozenset(m.short for m in messages)
        return self._short_set

    def get(self, ref: str) -> Message:
        """A message by its id or its short form; ambiguity refused, never guessed."""
        messages = self._loaded()[0]
        if messages is not self._reference_messages:
            references: dict[str, list[Message]] = {}
            for message in messages:
                for name in {message.id, message.short}:
                    references.setdefault(name, []).append(message)
            self._reference_messages, self._references = messages, references
        found = self._references.get(ref, ())
        if not found:
            raise ShipError(f"no message {ref!r} in {self.dir}")
        if len(found) > 1:
            raise ShipError(f"{ref!r} names {len(found)} messages; use the full id")
        return found[0]

    def for_seat(self, seat: str) -> list[Message]:
        from .fleet_post import context_only, unrouted
        runtime = self.dir.parent.parent
        def read():
            local = unrouted(runtime)  # in a reading pass, one listing answers for every message without a route
            candidates = self._delivery_messages(seat)
            messages = self.all() if candidates is None else candidates
            return [m for m in messages if m.to == seat
                    and (local is not None and local(m.id) or not context_only(runtime, m.id))]
        return list(reading_value('seat', (self.dir.absolute(), seat), read))

    def _delivery_messages(self, seat: str):
        """Index only addresses from the canonical listing this candidate read verified."""
        reading = _READING.get()
        if reading is None or not reading.delivery_candidates:
            return None
        messages, _ = self._loaded()
        if self._cache is None or self._cache_at is None or self._cache[1] is not messages:
            self._delivery_recipients = None
            return None
        if self._delivery_recipients is None or self._delivery_recipients[0] is not messages:
            recipients: dict[str, list[Message]] = {}
            for message in messages:
                recipients.setdefault(message.to, []).append(message)
            self._delivery_recipients = messages, recipients
        return self._delivery_recipients[1].get(seat, ())

    def replies(self, message: Message) -> list[Message]:
        return list(self._loaded()[1].get(message.id, []))

    def closing_report(self, order: Message) -> Message | None:
        """The report from the addressee that closes the order, if any."""
        return next((m for m in self.replies(order) if m.kind == "report" and m.sender == order.to), None)  # law: open-until-closed

    def receipt_reply(self, message: Message, seat: str) -> Message | None:
        """Only the addressee's own closing post proves receipt. Another answer can close a question."""
        if message.to != seat or not message.obligation:
            return None
        kind = REPLY_VERB[message.kind]
        return next((reply for reply in self.replies(message)
                     if reply.re == message.id and reply.kind == kind and reply.sender == seat), None)

    def closing(self, message: Message) -> Message | None:
        """What closed a message, by the one rule of its kind (law: open-until-closed).

        An order is closed by its addressee's report, a question by an answer, the first in time.
        Any other kind is never open: it stands closed by itself.
        """
        if message.kind == "order":
            return self.closing_report(message)
        if message.kind == "question":
            return min((m for m in self.replies(message) if m.kind == "answer"), key=lambda m: m.at, default=None)
        return message

    def is_open(self, message: Message) -> bool:
        return self.closing(message) is None

    def open_for(self, seat: str) -> list[Message]:
        return [m for m in self.for_seat(seat) if self.is_open(m)]

    def read_ids(self, seat: str, *, after: dict[str, datetime] | None = None) -> frozenset[str]:
        """Non-obligations this recipient read whole or reported on; openness has its own rule.

        ``after``: a moment per message, the latest launch that carried it as an index line alone. A reading
        receipted at or before that moment does not count for it: the conversation that read it is not the one
        that launch began. A report on it counts whenever it was sent."""
        from . import post_reads

        def read():
            seen = post_reads.read_times(self.dir.parent.parent, seat)
            messages, replies = self._read_id_sources(seat)
            found = []
            for message in messages:
                if message.to != seat or message.obligation or message.kind == 'ack':
                    continue
                moment = seen.get(message.id)
                reported = any(reply.kind == 'report' and reply.sender == seat for reply in replies(message))
                if message.id in seen or reported:
                    found.append((message.id, moment, reported))
            return tuple(found)

        found = reading_value('body-read', (self.dir.absolute(), seat), read)
        return frozenset(identifier for identifier, moment, reported in found
                         if reported or after is None or identifier not in after or moment > after[identifier])

    def _read_id_sources(self, seat):
        messages, replies = self._loaded()
        candidates = self._delivery_messages(seat)
        return (messages if candidates is None else candidates), lambda message: replies.get(message.id, ())

    def _notice_messages(self, references: Collection[str]) -> dict[str, Message]:
        return {message.id: message for message in self.all()}

    def settled_notices(self, seat: str, *, brief_at=None) -> dict[str, str]:
        """Informational history, independent of actual read receipts and obligations."""
        from . import post_notices
        return dict(reading_value('settled-notices', (self.dir.absolute(), seat, brief_at),
                                  lambda: post_notices.settled(self, seat, brief_at=brief_at)))

    def claimed(self, seat: str, before: datetime) -> str | None:
        """The message the seat last claimed with an ack and still had open at ``before``, for the Ledger.

        A claim ends when its message closes, by the same rule as ``is_open``, read at ``before``:
        an order by its addressee's report, a question by an answer. A message closed later was
        still claimed at an earlier ``before``.
        """
        messages = self.all()
        by_id = {m.id: m for m in messages}
        for ack in reversed([m for m in messages if m.kind == "ack" and m.sender == seat and m.re and m.at <= before]):
            claim = by_id.get(ack.re)
            closed = self.closing(claim) if claim else None
            if claim and (closed is None or closed.at > before):
                return claim.id
        return None


# -- drop folders ------------------------------------------------------------------------

# A seat writes a new message only here. The service files it and is the one that sets the sender.
DROP_MAX_FILES = 128
SHORT_ID_BYTES = 3  # six hex digits: 16,777,216 values per kind; existing shorts keep their exact width
ID_DRAWS = 64  # this many taken draws refuse, never spin, regardless of the suffix width
ID_SPACE_REASON = "no free short id"
DROP_COUNT_REASON = "drop filing budget reached repeatedly"
DROP_STALLED_REASON = "drop filing window made no progress"
DROP_BACKLOG_ROUNDS = 3
DROP_MAX_BYTES = 1024 * 1024
DROP_SIZE_REASON = "drop exceeds size limit"
DROP_HANDOFF_REASON = "invalid conversation handoff"
DROP_ADMISSION_REASON = "the reserved handoff stays open for the successor; cancel readiness first"
DROP_FILING_IO_REASON = "drop filing failed: I/O error"
DROP_FILING_FAILED_REASON = "drop filing failed"
# A seat's publish writes its drop whole into a temporary beside the name (post_dir.temporary_name) and renames it in.
# The temporary holds at most DROP_MAX_BYTES, written in one loop with no storage sync and no lock to wait for, so it
# lives for milliseconds, seconds on a machine stalled under load or swap. A pass that lists it meanwhile skips it. One
# older than five minutes is no publish in flight but a writer that died mid-publish, and is held under its own reason.
DROP_TEMPORARY_SECONDS = 300.0
DROP_TEMPORARY_REASON = "drop temporary left unfinished"
DROP_HOLD_REASONS = (
    "from names another seat",
    "not a regular file",
    "id already stored",
    "not a message",
    "drop folder is not a directory",
    "drop unreadable",
    DROP_HANDOFF_REASON,
    DROP_ADMISSION_REASON,
    DROP_FILING_IO_REASON,
    DROP_FILING_FAILED_REASON,
    # a staged group intent's own reasons, one for each way it is held (group_post.INTENT_REASONS)
    "group intent unreadable",
    "group intent malformed",
    "group intent names another root",
    "group not declared",
    "group root not found",
    "group root unreadable",
    "group root malformed",
    "group root id does not match its filename",
    "group root id malformed",
    "group root not an order to the lead",
    "forward of an order not open in the store",
    "link held in the post folder",
    "group publication refused",
    "group publication I/O error",
    "group journal malformed",
    DROP_SIZE_REASON,
    DROP_COUNT_REASON,
    DROP_STALLED_REASON,
    DROP_TEMPORARY_REASON,
    ID_SPACE_REASON,
)


class _AdmissionRefused(ShipError):
    """The admission refusal identified by the fixed store wording."""


class IdSpaceExhausted(ShipError):
    """No free short drawn in ID_DRAWS tries: refused with the one fixed reason."""


def drop_dir(runtime: Path, seat: str) -> Path:
    if not seat or seat in {".", ".."} or "/" in seat or "\\" in seat:
        raise ShipError(f"no drop folder for sender {seat!r}")
    return runtime / "post" / "drop" / seat


def id_sender(message_id: str) -> str | None:
    """The seat named by ``ord-<date>-<time>-<seat>-<suffix>``, or None when the id has another shape.

    The seat is between the minute and a four- or six-hex suffix; names may contain hyphens.
    """
    parts = message_id.split("-")
    if len(parts) < 5:
        return None
    kind, date, minute, suffix = parts[0], parts[1], parts[2], parts[-1]
    sender = "-".join(parts[3:-1])
    if kind not in {name[:3] for name in KINDS}:
        return None
    if len(date) != 8 or not date.isdigit() or len(minute) != 4 or not minute.isdigit():
        return None
    if len(suffix) not in (4, 6) or any(character not in "0123456789abcdef" for character in suffix):
        return None
    if not sender or sender in {".", ".."} or "/" in sender or "\\" in sender:
        return None
    return sender


def drop_size_error() -> ShipError:
    return ShipError(f'message exceeds the {DROP_MAX_BYTES:,}-byte post limit; shorten it or name a file in the message')


def write_drop(runtime: Path, message: Message, *, seat: str | None = None, bounded: bool = False) -> Path:
    """The seat's write: one regular file in its own drop folder, returned before the service files it.

    The bytes are the message's own JSON. The service copies them, or holds them (law: can-post).
    The walk is the post folder's own: a link on the way is a hold, never followed. ``seat`` names
    the folder when the sender is written in its ship-qualified form, for a post to another ship.
    A bounded caller refuses oversize or invalid UTF-8 before publishing a drop.
    """
    document = message.to_json()
    if bounded:
        try:
            if len(document.encode('utf-8')) > DROP_MAX_BYTES:
                raise drop_size_error()
        except UnicodeEncodeError:
            raise ShipError('the request and working directory must be UTF-8; correct them and retry') from None
    folder = drop_dir(runtime, seat or message.sender)
    post_dir.ensure_directory(folder)
    path = folder / f"{message.id}.json"
    if _mode(path) is not None:
        raise ShipError(f"{message.id} exists; messages are immutable")  # law: post-is-files
    if message.timer is not None:
        post_timer.stage(runtime, path, message, document)
    else:
        durable.replace_file(path, document, encoding='utf-8' if bounded else None)
    return path


REPEATS_REFUSED = ("report", "answer", "ack")  # an order or a question is never deduplicated


def already_posted(store: Store, message: Message, *, seat: str | None = None) -> Message | None:
    """The message this seat already posted with the same kind, re, addressee and byte-identical body, or None.

    Only a report, an answer or an ack that names a message is checked: posting the same one twice
    says nothing new, and a seat that took the command's answer for a failure would otherwise file
    it again and again. A post with no re is never refused, so a standing report may recur. An ack is
    refused only while the identical one is still the seat's latest ack: the Ledger reads the latest
    claim, so acking A, then B, then A again moves the claim back and is posted.

    The search reads only what the poster can see: its own drop folder, then the replies to that re
    in the post store as it is shown here (a jailed seat's view of it), from the reply map the store's
    load already builds, never a pass over every message. An ack also looks at the messages stored
    after the one it matches, newest first, and stops there. The drop is read first, so a drop the
    service files between the two readings is found in the store by the second. Nothing is written or
    widened.
    """
    if message.kind not in REPEATS_REFUSED or not message.re:
        return None
    runtime = store.dir.parent.parent
    folder = seat or message.sender
    senders = _drop_senders(runtime, folder) | {message.sender}

    def mine(found: Message) -> bool:
        return found.id != message.id and found.kind == message.kind and found.sender in senders

    drops = [found for found in _own_drops(runtime, folder) if mine(found)]
    stored, replies = store._loaded()
    same = [found for found in (*drops, *replies.get(message.re, ()))
            if mine(found) and found.re == message.re and found.to == message.to and found.body == message.body]
    if not same:
        return None
    order = lambda found: (found.at, found.id)
    if message.kind != "ack":
        return min(same, key=order)
    latest = max(same, key=order)
    if any(order(found) > order(latest) for found in drops):
        return None  # a later claim waits in the drop
    for index in range(len(stored) - 1, -1, -1):  # newest first, stopping at the matching ack
        found = stored[index]
        if order(found) <= order(latest):
            break
        if mine(found):
            return None  # a later claim moved the seat on: this ack moves it back
    return latest


@dataclass(frozen=True)
class HandoffMatch:
    earlier: Message
    reason: str
    blocks: bool


def same_handoff(store: Store, message: Message) -> HandoffMatch | None:
    """Check an active threshold reply. A drop can overlap its filing, or vanish during the scan.

    Keep positive pending evidence across the fresh store read. Only after removal can we use
    the absence of publication proof to retry a filed copy.
    """
    if message.kind != 'order' or not message.re or message.sender != message.to:
        return None
    runtime = store.dir.parent.parent

    def match(found: Message) -> bool:
        return (found.id != message.id and found.kind == message.kind and found.sender == message.sender
                and found.to == message.to and found.re == message.re and found.body == message.body)

    drops = [found for found in _own_drops(runtime, message.sender, strict=True) if match(found)]
    store._cache_at = None  # a filing that just landed has to be visible across the drop's removal
    with reading_pass(store=store, fresh=True):
        _stored, replies = store._loaded()
        if drops:
            return HandoffMatch(min(drops, key=lambda found: (found.at, found.id)), 'is pending', True)
        if not store.inventory_complete():
            raise HandoffUnchecked('the store listing is incomplete; nothing written')
        same = [found for found in replies.get(message.re, ()) if match(found)]
        if not same:
            return None
        from . import delivery_hold
        earlier, reason = delivery_hold.check_filed_handoffs(store, message, same)
        return HandoffMatch(earlier, reason or 'has the current publication', reason is None)


class HandoffUnchecked(ShipError):
    """The duplicate check did not finish. The caller writes nothing."""


# The same bound as a ship lock (ship_locks.WAIT). This flock is not post admission and is not open-ended.
HANDOFF_LOCK_WAIT = ship_locks.WAIT


@contextmanager
def _handoff_post_lock(runtime: Path, sender: str):
    """One seat's handoff check and drop write. Not post admission, so the service files meanwhile.

    The wait is a nonblocking poll, the same practice as a ship lock, and it gives up at
    HANDOFF_LOCK_WAIT. Released by the caller before any wait for publication. A link for the drop
    directory is a hold. Contention raises HandoffUnchecked and the caller does not write.
    """
    try:
        descriptor = post_dir.open_directory(drop_dir(runtime, sender), create=True)
    except (OSError, ShipError) as error:
        raise HandoffUnchecked('handoff lock unavailable') from error
    try:
        deadline = time.monotonic() + max(0.0, HANDOFF_LOCK_WAIT)
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HandoffUnchecked(
                        f'handoff check busy: lock still held after {HANDOFF_LOCK_WAIT:g}s; nothing written') from None
                time.sleep(min(ship_locks.POLL, remaining))
            except OSError as error:
                raise HandoffUnchecked('handoff lock unavailable') from error
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def claim_same_handoff(store: Store, message: Message, publish) -> HandoffMatch | None:
    """Check and write under one bounded sender flock. Never classify a failed write as an unchecked claim."""
    with _handoff_post_lock(store.dir.parent.parent, message.sender):
        try:
            found = same_handoff(store, message)
        except HandoffUnchecked:
            raise
        except (OSError, ShipError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise HandoffUnchecked('handoff check incomplete') from error
        if found is None or not found.blocks:
            publish()
        return found


def _own_drops(runtime: Path, seat: str, *, strict: bool = False) -> list[Message]:
    """The messages still waiting in one seat's drop folder, by the no-follow walk; a name that is no message is skipped.

    A missing folder is none. With ``strict``, a failed read is HandoffUnchecked, never an empty list:
    the handoff check must not treat an unreadable drop as absence and write another. A present file
    that is not a message is a failed read in that mode. A file that is gone between the listing and
    the read is not: the name was taken, and the store read is what can still name it. An ordinary
    caller still skips a file that is not a message.
    """
    folder = drop_dir(runtime, seat)
    try:
        files = post_dir.list_children(folder)
    except FileNotFoundError:
        return []
    except (OSError, ShipError) as error:
        if strict:
            raise HandoffUnchecked('pending drops could not be read') from error
        return []
    found = []
    for name, kind in sorted(files):
        if not name.endswith(".json") or name.endswith(".group.json"):
            continue
        if not stat.S_ISREG(kind):
            if strict:
                raise HandoffUnchecked('pending drops could not be read')
            continue
        try:
            text = _read_regular(folder / name)
        except UnicodeDecodeError as error:
            if strict:
                raise HandoffUnchecked('pending drops could not be read') from error
            continue
        except post_dir.ReadLimit:
            raise
        if text is None:
            if strict and not _absent(folder / name):
                raise HandoffUnchecked('pending drops could not be read')
            continue
        try:
            item = Message.from_json(text)
            if strict and (name != f'{item.id}.json' or item.kind not in KINDS
                           or not item.id.startswith(item.kind[:3] + '-') or id_sender(item.id) != item.sender
                           or item.sender not in _drop_senders(runtime, seat) or item.at.tzinfo is None
                           or not isinstance(item.to, str) or not isinstance(item.body, str)
                           or any(value is not None and not isinstance(value, str)
                                  for value in (item.re, item.subject, item.due, item.speed))):
                raise HandoffUnchecked('pending drops could not be read')
            found.append(item)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            if strict:
                raise HandoffUnchecked('pending drops could not be read') from error
            continue
    return found


def _mode(path: Path) -> int | None:
    """The name's own mode, never following it; None when missing. A link on the way is a hold."""
    return post_dir.mode(path)


def _regular(path: Path) -> bool:
    try:
        found = _mode(path)
    except (OSError, ShipError):
        return False
    return found is not None and stat.S_ISREG(found)


def _read_regular(path: Path, *, limit: int | None = None) -> str | None:
    """The text of a regular file, or None when the name is missing, a link or not a regular file.

    The post folder's no-follow read: a link is never read through, and a name swapped during
    the read is refused. A caller's size-limit refusal propagates as ReadLimit so the drop
    filing door can record its fixed folder hold.
    """
    try:
        return post_dir.read_text(path, limit=limit)
    except post_dir.ReadLimit:
        raise
    except (OSError, ShipError):
        return None


def _absent(path: Path) -> bool:
    """True only when the name is certainly missing; a link, an unreadable way or any other name is taken."""
    try:
        return _mode(path) is None
    except (OSError, ShipError):
        return False


def window_shorts(runtime: Path) -> set[str]:
    """Short ids queued in each drop folder's window: at most DROP_MAX_FILES names listed per folder.

    Nothing here raises for a link: a seat's planted link must not stop another writer's id.
    """
    root = runtime / "post" / "drop"
    try:
        seats = post_dir.list_children(root)
    except (OSError, ShipError):
        return set()
    found: set[str] = set()
    for name, mode in seats:
        if not stat.S_ISDIR(mode):
            continue
        try:
            found |= queued_shorts(post_dir.list_children(root / name, limit=DROP_MAX_FILES))
        except (OSError, ShipError):
            continue
    return found


def queued_shorts(files) -> set[str]:
    """The shorts of the queued messages in one listed window of (name, mode) pairs."""
    return {short_of(file[:-5]) for file, kind in files
            if stat.S_ISREG(kind) and file.endswith(".json") and not file.endswith(".group.json")
            and "-" in file[:-5]}


DROP_WAIT_SECONDS = 120.0


def drop_waits(runtime: Path, *, at: float | None = None) -> list[str]:
    """Aged drop folders from no-follow metadata only; no message bytes or names are displayed."""
    root = runtime / 'post' / 'drop'
    cutoff = (time.time() if at is None else at) - DROP_WAIT_SECONDS
    try:
        children = post_dir.list_children(root)
    except FileNotFoundError:
        return []
    except (OSError, ShipError):
        return ['post drop waiting: drop (age unknown)']
    lines = []
    for name, mode in sorted(children):
        if not stat.S_ISDIR(mode):
            continue  # the existing hold reader names non-directory entries
        folder = f'drop/{name}'
        descriptor = None
        try:
            files = post_dir.list_children(root / name, limit=DROP_MAX_FILES)
            descriptor = post_dir.open_directory(root / name, create=False)
            for file, _ in files:
                try:
                    info = os.stat(file, dir_fd=descriptor, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_mtime <= cutoff:
                    lines.append(f'post drop waiting: {folder} (over 2m)')
                    break
        except FileNotFoundError:
            if not post_dir.gone(root / name):
                lines.append(f'post drop waiting: {folder} (age unknown)')
        except (OSError, ShipError):
            lines.append(f'post drop waiting: {folder} (age unknown)')
        finally:
            if descriptor is not None:
                os.close(descriptor)
    return lines


def _hold_dir(runtime: Path) -> Path:
    return runtime / "post" / "drop-holds"


def _hold_name(folder: str, reason: str) -> str:
    return hashlib.sha256(f"{folder}\n{reason}".encode()).hexdigest()[:16]


def drop_admission_words(runtime: Path, seat: str, *, succeeded: bool | None = None) -> str:
    """The words for a drop held on DROP_ADMISSION_REASON, from the seat's own facts (compaction.start_succeeded, read
    once here unless the caller passes its one reading as SUCCEEDED): once its fresh start has succeeded, they say so,
    and never that a successor still waits. The stored reason, the hold's key, its sweep and every behaviour stay the
    fixed reason's; only the words read the facts."""
    if succeeded is None:
        from .compaction import start_succeeded
        succeeded = start_succeeded(runtime, seat)
    if succeeded:
        # Only the report's own filing: never that a successor waits, that delivery is held, or how the old hold ended.
        return ("it would close the handoff its fresh start carried; that start has succeeded, and this report is "
                f"filed by itself once that start is settled, or after qd fresh-ready {shlex.quote(seat)} --cancel")
    return ("it would close the handoff reserved for the seat's fresh start; "
            f"filed by itself after that start, or after qd fresh-ready {shlex.quote(seat)} --cancel")


def drop_event_reason(runtime: Path, folder: str, reason: str) -> str:
    """The reason a drop-held event records: the stored reason, except that a drop held on DROP_ADMISSION_REASON
    after its seat's fresh start has succeeded is told in drop_admission_words, from the same facts as the status
    line. Before that, the event keeps its fixed reason as ever."""
    root, _, seat = folder.partition("/")
    if reason != DROP_ADMISSION_REASON or root != "drop" or not seat:
        return reason
    from .compaction import start_succeeded
    succeeded = start_succeeded(runtime, seat)  # one reading for this event: a later change cannot reverse its words
    return drop_admission_words(runtime, seat, succeeded=True) if succeeded else reason


def drop_alarms(runtime: Path, *, seats: Collection[str] = ()) -> list[str]:
    """Status-line lines for drops the service refused. Each names the folder."""
    folder = _hold_dir(runtime)
    try:
        children = post_dir.list_children(folder)
    except FileNotFoundError:
        return []
    except (OSError, ShipError):
        return ["post drop held: drop-holds"]
    lines = []
    for name, mode in sorted(children):
        if not name.endswith(".json"):
            continue
        if not stat.S_ISREG(mode):
            lines.append("post drop held: drop-holds")
            continue
        try:
            data = json.loads(post_dir.read_text(folder / name))
            if data.get("format") == 1 and data.get("reason") in DROP_HOLD_REASONS and isinstance(data.get("folder"), str):
                if data['reason'] == DROP_COUNT_REASON:
                    rounds = data.get('rounds')
                    if type(rounds) is not int or not 1 <= rounds <= DROP_BACKLOG_ROUNDS:
                        lines.append("post drop held: drop-holds")
                        continue
                    if rounds >= DROP_BACKLOG_ROUNDS:
                        lines.append(f"post drop waiting: {data['folder']}: {data['reason']}")
                    continue
                drop, reason = data["folder"], data["reason"]
                if reason == DROP_ADMISSION_REASON:
                    from .fleet_post import component
                    root, _, seat = drop.partition("/")
                    if (type(data["format"]) is not int or root != "drop" or seat not in seats
                            or not component(seat) or seat.startswith("-")
                            or name != f"{_hold_name(drop, reason)}.json"):
                        lines.append("post drop held: drop-holds")
                        continue
                    reason = drop_admission_words(runtime, seat)
                lines.append(f"post drop held: {drop}: {reason}")
                continue
        except FileNotFoundError:
            if post_dir.gone(folder / name):
                continue
        except (OSError, ShipError, ValueError, TypeError, AttributeError):
            pass
        lines.append("post drop held: drop-holds")
    return lines


def _remember(runtime: Path, current: set[tuple[str, str]], fresh: list[tuple[str, str]], folder: str, reason: str) -> None:
    current.add((folder, reason))
    directory = _hold_dir(runtime)
    post_dir.ensure_directory(directory)
    path = directory / f"{_hold_name(folder, reason)}.json"
    payload = json.dumps({"format": 1, "folder": folder, "reason": reason}) + "\n"
    if _read_regular(path) == payload:
        return
    durable.replace_file(path, payload)
    fresh.append((folder, reason))



def _note_drop_round(runtime: Path, current, fresh, folder: str, *, full: bool) -> None:
    """Capped consecutive budget use; no exact count beyond the listed window is inferred."""
    if not full:
        return  # the completed scan sweeps this folder's old counter/alert
    current.add((folder, DROP_COUNT_REASON))
    directory = _hold_dir(runtime)
    post_dir.ensure_directory(directory)
    path = directory / f"{_hold_name(folder, DROP_COUNT_REASON)}.json"
    rounds = 0
    try:
        old = json.loads(post_dir.read_text(path))
        if (old.get('format') == 1 and old.get('folder') == folder
                and old.get('reason') == DROP_COUNT_REASON
                and type(old.get('rounds')) is int and 1 <= old['rounds'] <= DROP_BACKLOG_ROUNDS):
            rounds = old['rounds']
    except (OSError, ShipError, ValueError, TypeError, AttributeError):
        pass
    if rounds == DROP_BACKLOG_ROUNDS:
        return
    rounds += 1
    payload = dict(format=1, folder=folder, reason=DROP_COUNT_REASON, rounds=rounds)
    durable.replace_file(path, json.dumps(payload) + '\n')
    if rounds == DROP_BACKLOG_ROUNDS:
        fresh.append((folder, DROP_COUNT_REASON))

def _sweep_holds(runtime: Path, current: set[tuple[str, str]], *, folders: frozenset[str] | None = None) -> None:
    folder = _hold_dir(runtime)
    try:
        children = post_dir.list_children(folder)
    except (OSError, ShipError):
        return
    for name, mode in children:
        if not name.endswith(".json") or not stat.S_ISREG(mode):
            continue
        try:
            data = json.loads(post_dir.read_text(folder / name))
            key = (data.get("folder"), data.get("reason"))
        except (OSError, ShipError, ValueError, TypeError, AttributeError):
            continue
        if folders is not None and key[0] not in folders:
            continue
        if key not in current:
            try:
                post_dir.remove(folder / name)
            except (OSError, ShipError):
                pass


def _same_stored(store: Store, message: Message, text: str) -> str | None:
    """'same' when the store already has these exact bytes, 'differs' when the id is taken, None when free.

    A link at the store name is 'differs': it is not read and not replaced.
    """
    path = store.dir / f"{message.id}.json"
    found = _mode(path)
    if found is None:
        return None
    if not stat.S_ISREG(found):
        return "differs"
    try:
        existing = post_dir.read_text(path)
    except UnicodeDecodeError:
        return "differs"
    return "same" if existing == text else "differs"


FILING_BUSY_PASSES = 3
FILING_BUSY_REASON = 'post filing waits: filing lock busy'


def _filing_folder(runtime: Path) -> Path:
    return ship_locks.folder(runtime)


def _filing_misses(runtime: Path) -> int | None:
    try:
        data = json.loads((_filing_folder(runtime) / 'filing-wait.json').read_text())
        passes = data['passes']
        if (data.get('format') == 1 and type(passes) is int
                and 1 <= passes <= FILING_BUSY_PASSES and data.get('reason') == FILING_BUSY_REASON):
            return passes
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def filing_waits(runtime: Path) -> list[str]:
    """Disposable lock-contention evidence, visible independently of the service."""
    misses = _filing_misses(runtime)
    if misses is None:
        return ['post filing wait unknown']
    return [FILING_BUSY_REASON] if misses >= FILING_BUSY_PASSES else []


def _note_filing_busy(runtime: Path) -> None:
    misses = _filing_misses(runtime)
    if misses == FILING_BUSY_PASSES:
        return  # bounded evidence: a held lock does not cause a write on every pass
    data = dict(format=1, passes=min((misses if misses is not None else FILING_BUSY_PASSES) + 1,
                                     FILING_BUSY_PASSES), reason=FILING_BUSY_REASON)
    durable.replace_file(_filing_folder(runtime) / 'filing-wait.json', json.dumps(data) + '\n')


def file_drops(store: Store, ship=None, *, seats: frozenset[str] | None = None,
               service_absent: bool = False, filing: FilingSlice | None = None) -> list[tuple[str, str]]:
    """One filing door, serialized for the service and a check's scoped fallback.

    The fallback checks service ownership under the filing lock. A service starting
    afterward uses this same lock, so it cannot race that pass. Busy filers yield
    to the next ordinary pass; neither caller waits while holding another lock.
    """
    runtime = store.dir.parent.parent
    with ExitStack() as locks:
        try:
            descriptor = locks.enter_context(ship_locks.held(ship_locks.path(runtime, 'filing.lock'), 'post filing', wait=0))
        except ship_locks.Busy:
            _note_filing_busy(runtime)
            return []
        (_filing_folder(runtime) / 'filing-wait.json').unlink(missing_ok=True)
        if service_absent:
            from . import servicectl
            if servicectl.alive(runtime):
                return []
        revision = os.pread(descriptor, 8, 0)
        if filing is not None:
            return filing.advance(store, ship, seats=seats, revision=revision)
        # A whole host pass can change holds/drops while the service scan is paused.
        # Its next advance starts afresh rather than sweeping from an older snapshot.
        os.pwrite(descriptor, (int.from_bytes(revision, 'big') + 1).to_bytes(8, 'big'), 0)
        os.ftruncate(descriptor, 8)
        return _file_drops(store, ship, seats=seats)


class FilingSlice:
    """A resumable scan; its caller holds the filing lock only during advance().

    The budget is cooperative: directory operations and one message/group intent
    finish before yielding. No descriptor or admission lock spans two advances.
    Immutable publication and the ordinary checks remain in the same scan.
    """
    def __init__(self, *, seconds: float = 0.02, operations: int = 128):
        self.seconds, self.operations = seconds, operations
        self.steps = None
        self.scope = None
        self.fresh: list[tuple[str, str]] = []

    def advance(self, store: Store, ship=None, *, seats=None, revision=b'') -> list[tuple[str, str]]:
        scope = (store.dir, seats, ship, revision)
        if self.steps is not None and self.scope != scope:
            self.steps.close()
            self.steps = None
        if self.steps is None:
            self.scope = scope
            self.steps = _drop_steps(store, ship, seats=seats, fresh=self.fresh)
        deadline = time.monotonic() + self.seconds
        try:
            for _ in range(self.operations):
                next(self.steps)
                if time.monotonic() >= deadline:
                    break
        except StopIteration:
            self.steps = None
        except BaseException:
            self.steps = None
            raise
        result = list(self.fresh)
        self.fresh.clear()
        return result


def _file_drops(store: Store, ship=None, *, seats: frozenset[str] | None = None) -> list[tuple[str, str]]:
    fresh: list[tuple[str, str]] = []
    for _ in _drop_steps(store, ship, seats=seats, fresh=fresh):
        pass
    return fresh


def _drop_steps(store: Store, ship=None, *, seats: frozenset[str] | None = None, fresh):
    """File each seat's drops into the store. A refusal is held, named, and never deleted.

    Append newly recorded holds for the caller to log once, and yield only outside admission.
    Group intents are published first, when the ship is known; a root that still has an
    intent beside it is left for that pass. Every name is walked by the post folder's
    no-follow helpers: a link in a drop is held as not a regular file, never followed.
    """
    from .pr_screen import held as screening
    runtime = store.dir.parent.parent
    root = store.dir.parent / "drop"
    current: set[tuple[str, str]] = set()
    folders = None if seats is None else frozenset({"drop", *(f"drop/{name}" for name in seats)})

    def hold(folder: str, reason: str) -> None:
        _remember(runtime, current, fresh, folder, reason)

    try:
        found = _mode(root)
    except (OSError, ShipError):
        found = None
        hold("drop", "drop unreadable")
    if found is None:
        _sweep_holds(runtime, current, folders=folders)
        return
    if not stat.S_ISDIR(found):
        hold("drop", "drop folder is not a directory")
        _sweep_holds(runtime, current, folders=folders)
        return
    try:
        children = sorted(post_dir.list_children(root))
    except (OSError, ShipError):
        hold("drop", "drop unreadable")
        return
    windows = []
    for name, mode in children:
        yield  # a folder listing is one cooperative operation
        if seats is not None and name not in seats:
            continue
        folder = f"drop/{name}"
        if not stat.S_ISDIR(mode):
            hold(folder, "drop folder is not a directory")
            continue
        try:
            files = sorted(post_dir.list_children(root / name, limit=DROP_MAX_FILES))
        except FileNotFoundError:
            if not post_dir.gone(root / name):
                hold(folder, "drop unreadable")
            continue
        except (OSError, ShipError):
            hold(folder, "drop unreadable")
            continue
        if screening(runtime, name):
            continue  # a hand screening a pull request: nothing it posts is filed while it screens (pr_screen)
        windows.append((name, files))
    # A drop that met a busy post holds back this walk's later drops from the same folder that share a party with it,
    # so a sender's messages to a seat are never filed out of the walk's order; the next walk tries them in order.
    blocked: dict[str, set[str]] = {}
    # Group and ordinary passes share exactly these windows; no second folder listing. The round's ids avoid
    # the shorts queued in them and the shorts this round prepares.
    if ship is not None and seats is None:
        from . import group_post
        taken = set().union(*(queued_shorts(files) for _, files in windows))
        for name, files in windows:
            for held in group_post.staged_folder_steps(ship, store, name, files, taken=taken,
                                                       blocked=blocked.setdefault(name, set())):
                if held is not None:
                    hold(*held)
                yield
    for name, files in windows:
        folder = f"drop/{name}"
        waiting = blocked.setdefault(name, set())  # parties whose post was busy in this walk: their later drops wait
        for file, kind in files:
            yield  # finish a whole filing operation before the next slice may yield
            if file.endswith(".group.json"):
                continue
            path = root / name / file
            if not stat.S_ISREG(kind):
                hold(folder, "not a regular file")
                continue
            if post_dir.is_temporary(file):  # a publish not yet renamed in: never read as a message
                try:
                    info = post_dir.metadata(path)
                except (OSError, ShipError):
                    hold(folder, "drop unreadable")
                    continue
                if info is not None and time.time() - info.st_mtime > DROP_TEMPORARY_SECONDS:
                    hold(folder, DROP_TEMPORARY_REASON)  # its writer died mid-publish: named, never filed nor removed
                continue
            try:
                intent = _mode(path.with_name(f"{path.stem}.group.json"))
            except (OSError, ShipError):
                hold(folder, "drop unreadable")
                continue
            if intent is not None:
                continue  # the group pass owns this root, even beyond the bounded window
            try:
                text = post_dir.read_text(path, limit=DROP_MAX_BYTES)
            except post_dir.ReadLimit:
                hold(folder, DROP_SIZE_REASON)
                continue
            except UnicodeDecodeError:
                hold(folder, "not a message")
                continue
            except post_dir.NotRegular:
                hold(folder, "not a regular file")
                continue
            except FileNotFoundError:
                if not post_dir.gone(path):
                    hold(folder, "drop unreadable")
                continue
            except (OSError, ShipError):
                hold(folder, "drop unreadable")
                continue
            try:
                message = Message.from_json(text)
            except (ValueError, KeyError, TypeError, AttributeError):
                hold(folder, "not a message")
                continue
            if message.id != path.stem or "/" in message.id:
                hold(folder, "not a message")
                continue
            named = id_sender(message.id)
            if named is None or not isinstance(message.kind, str) or message.id[:3] != message.kind[:3]:
                hold(folder, "not a message")  # the id does not name its sender in today's form
                continue
            if named != message.sender or message.sender not in _drop_senders(runtime, name):
                hold(folder, "from names another seat")  # id, from and folder are one seat, or the drop is held
                continue
            try:
                stored = _same_stored(store, message, text)
            except OSError:
                hold(folder, DROP_FILING_IO_REASON)
                continue
            except (ShipError, ValueError, TypeError):
                hold(folder, DROP_FILING_FAILED_REASON)
                continue
            if stored == "same":
                _remove_drop(path)
                continue
            if stored == "differs":
                hold(folder, "id already stored")  # law: post-is-files
                continue
            try:
                if message.speed == HANDOFF_SPEED and not _eligible_handoff(runtime, message):
                    hold(folder, DROP_HANDOFF_REASON)
                    continue
                involved = parties(runtime, message)
            except (OSError, ShipError, ValueError, TypeError):
                if message.speed == HANDOFF_SPEED:
                    hold(folder, DROP_FILING_FAILED_REASON)
                    continue
                involved = None
            if involved is not None and involved & waiting:
                continue  # an earlier drop to one of its parties waits: this one waits behind it
            try:
                store.publish_text(message, text)
            except ship_locks.Busy:
                waiting |= involved or set()  # nothing was filed: the drop, and the later ones it holds back, wait
                continue
            except _AdmissionRefused:
                hold(folder, DROP_ADMISSION_REASON)
                continue
            except OSError:
                hold(folder, DROP_FILING_IO_REASON)
                continue
            except (ShipError, ValueError, TypeError):
                hold(folder, DROP_FILING_FAILED_REASON)
                continue
            _remove_drop(path)
        full = len(files) == DROP_MAX_FILES
        _note_drop_round(runtime, current, fresh, folder, full=full)
        if full and not any(post_dir.gone(root / name / file) for file, _ in files):
            hold(folder, DROP_STALLED_REASON)
    _sweep_holds(runtime, current, folders=folders)


def _drop_senders(runtime: Path, seat: str) -> set[str]:
    """The senders a seat's folder may file: the seat, and the seat qualified by this ship to another ship."""
    from .fleet_post import owner
    here = owner(runtime)
    return {seat} if here is None else {seat, f"{seat}@{here}"}


def _remove_drop(path: Path) -> None:
    """Remove a filed drop; a name that is no longer a regular file is left for the next pass to hold."""
    if _regular(path):
        try:
            post_dir.remove(path)
        except (OSError, ShipError):
            pass


# -- the typed form ----------------------------------------------------------------------


def briefed_header(seat: str, role: str, open_messages: list[Message]) -> str:
    orders = sum(m.kind == "order" for m in open_messages)
    questions = len(open_messages) - orders
    what = ", ".join(filter(None, [
        f"{orders} order{'s' if orders != 1 else ''} open" if orders else "",
        f"{questions} question{'s' if questions != 1 else ''} open" if questions else "",
    ])) or "nothing open"
    return f"qd > briefed as {seat}, {role} · {what}"


# -- the inbox ---------------------------------------------------------------------------


INBOX_TAIL_AGE = timedelta(hours=24)
INBOX_TAIL_MESSAGES = 200
INBOX_TAIL_BYTES = 256 * 1024


class InboxContext:
    """What inbox readings need from beyond the store, loaded once for a pass over many seats: each seat's refusal
    journal, read once for what it withholds and whom it told, and the ship, read only when a refused message without
    a notice needs to say whether its sender is a seat, each sender's answer kept."""

    def __init__(self, store: Store):
        self._runtime = store.dir.parent.parent
        self._store = store
        self._journals: dict[str, tuple[frozenset[str] | None, frozenset[str]]] = {}
        self._test = None
        self._senders: dict[str, bool | None] = {}

    def refused(self, seat: str) -> tuple[frozenset[str] | None, frozenset[str]]:
        """What the seat's journal withholds (None where it cannot be read) and which of those its sender was told.
        Inside a jailed seat's view, what the view says the service withheld (``_in_view``)."""
        if seat not in self._journals:
            from . import refusal
            view = _in_view(self._store)
            if view is not None:
                self._journals[seat] = (view.withheld, view.told)
                return self._journals[seat]
            try:
                events = refusal.load(self._runtime, seat)
            except refusal.JournalError:
                self._journals[seat] = (None, frozenset())
            else:
                self._journals[seat] = (frozenset(q['message'] for event in events for q in event['quarantined']),
                                        frozenset(n['message'] for event in events for n in event['notices']))
        return self._journals[seat]

    def sender_seat(self, sender: str) -> bool | None:
        view = _in_view(self._store)
        if view is not None:
            return view.sender_seat(sender)
        if sender not in self._senders:
            if self._test is None:
                self._test = _sender_seat(self._store)
            self._senders[sender] = self._test(sender)
        return self._senders[sender]


class _OperatorInboxStore(Store):
    """One indexed inbox reading, with the Store's closure and receipt rules."""

    def __init__(self, store, index):
        super().__init__(store.dir.parent.parent)
        self._index = index

    def get(self, ref: str) -> Message:
        """A batch of self-replies can share one indexed lookup of their exact parent."""
        if ref == short_of(ref):
            return super().get(ref)  # short names still require the Store's ambiguity check
        message = reading_value('operator-message', (self.dir.absolute(), ref), lambda: self._index.get(ref))
        if message is None:
            raise ShipError(f"no message {ref!r} in {self.dir}")
        return message

    def for_seat(self, seat: str) -> list[Message]:
        return reading_value('seat', (self.dir.absolute(), seat), lambda: self._index.for_seat(seat))

    def replies(self, message: Message) -> list[Message]:
        return reading_value('replies', (self.dir.absolute(), message.id), lambda: self._index.replies(message.id))

    def _read_id_sources(self, seat):
        # Context-only messages are never eligible for this watch to print.
        return self.for_seat(seat), self.replies

    def _notice_messages(self, references: Collection[str]) -> dict[str, Message]:
        messages = {}
        for ref in references:
            root = self._index.get(ref)
            if root is not None:
                messages[root.id] = root
                messages.update((reply.id, reply) for reply in self.replies(root))
        return messages


def read_operator_inbox(store: Store, read):
    """Read the operator's inbox, restarting the entire reading if the cache is unavailable."""
    from .post_index import IndexUnavailable, MessageIndex

    try:
        with reading_pass(store=store), MessageIndex(store) as index:
            return read(_OperatorInboxStore(store, index))
    except IndexUnavailable:
        with reading_pass(store=store):
            return read(store)


def inbox_reading(store: Store, seat: str, *, recent: bool = False, open_only: bool = False,
                  context: InboxContext | None = None, exclude: Collection[str] = (),
                  received_cutoff: datetime | None = None) -> dict:
    context = InboxContext(store) if context is None else context
    withheld, told = context.refused(seat)
    messages = [_shown(m, withheld, told, context.sender_seat) for m in store.for_seat(seat) if m.id not in exclude]
    if open_only:
        return dict(seat=seat, open=[m for m in messages if store.is_open(m)],
                    received=[], closed_by={}, open_only=True)
    data = {"seat": seat, "open": [m for m in messages if store.is_open(m)],
            "received": list(reversed([m for m in messages if not store.is_open(m)])),
            "closed_by": {m.id: closed.id for m in messages if m.kind == "order"
                          and (closed := store.closing_report(m))}}
    settled = store.settled_notices(seat)
    if settled:
        data['settled'] = settled
    if recent:
        received = data["received"]
        cutoff = now() - INBOX_TAIL_AGE if received_cutoff is None else received_cutoff
        # Include headings and the closing line in the received tail's byte budget.
        size = len((f"## Received ({INBOX_TAIL_MESSAGES})\n\n" + _older_line(len(received)) + "\n").encode("utf-8"))
        tail = []
        for message in received:
            entry_size = len(("\n".join(_entry(message, data["closed_by"].get(message.id),
                                           settled.get(message.id))) + "\n").encode("utf-8"))
            if (message.at < cutoff or len(tail) >= INBOX_TAIL_MESSAGES
                    or size + entry_size > INBOX_TAIL_BYTES):
                break
            tail.append(message)
            size += entry_size
        data["received"] = tail
        data["older_received"] = len(received) - len(tail)
        if 'settled' in data:
            data['settled'] = {m.id: settled[m.id] for m in tail if m.id in settled}
    return data


def _older_line(count: int) -> str:
    return (f"Older received messages: {count}. Read the whole history with `qd inbox --all`. "
            "`qd thread <id>` prints a thread whole, as far as the seat sent or received it.")


class ViewRefusals:
    """What a jailed seat's view says the service withheld from it, as the service read the seat's refusal journal
    outside the jail: the refused messages (None where the journal could not be read, so that every body is
    withheld), those whose sender was told, and for each refused message's sender whether it is a seat."""

    def __init__(self, withheld: frozenset[str] | None, told: frozenset[str], senders: dict[str, bool | None]):
        self.withheld, self.told, self._senders = withheld, told, senders

    def sender_seat(self, sender: str) -> bool | None:
        return False if sender == SHIP else self._senders.get(sender)


def _in_view(store: Store) -> ViewRefusals | None:
    """Inside a jailed seat's view of the post, what the view says was refused; None outside a view.

    Inside a jail the refusal journal is not visible (``runtime/trusted`` is an empty tmpfs there), so its absence
    is never read as 'nothing refused': the reading relies on the view the service wrote, whose refused messages are
    already their notices, and claims nothing else. A view that cannot say (its account missing or unreadable)
    withholds every body."""
    from .post_view import REFUSED, SHORTS
    folder = store.dir.parent
    if not any(os.path.lexists(folder / name) for name in (SHORTS, REFUSED)):
        return None  # the post itself, never a view: the service writes both into every view, and only there
    try:
        data = json.loads(post_dir.read_text(folder / REFUSED))
        if data.get('journal') != 'read':
            raise ValueError('the journal was not read')
        withheld, told = frozenset(data['withheld']), frozenset(data['told'])
        if not all(isinstance(item, str) for item in withheld | told):
            raise ValueError('not message ids')
        senders = {str(sender): value for sender, value in data['senders'].items()
                   if value is None or isinstance(value, bool)}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ShipError):
        return ViewRefusals(None, frozenset(), {})
    return ViewRefusals(withheld, told, senders)


UNREADABLE = 'withheld: refusal journal unreadable; inspect runtime/trusted/<seat>'


def _withheld(store: Store, seat: str) -> frozenset[str] | None:
    """What this seat's provider refused, never shown it again; None when that cannot be read."""
    from . import refusal
    view = _in_view(store)
    if view is not None:
        return view.withheld
    try:
        return refusal.excluded(store.dir.parent.parent, seat)
    except refusal.JournalError:
        return None


def _told(store: Store, seat: str) -> frozenset[str]:
    """The refused messages whose sender the refusal's event holds a notice for; none when it cannot be read."""
    from . import refusal
    view = _in_view(store)
    if view is not None:
        return view.told
    try:
        return refusal.told(store.dir.parent.parent, seat)
    except refusal.JournalError:
        return frozenset()


def _sender_seat(store: Store):
    """A test of whether a sender is a seat of this ship or its fleet: True, False, or None where that cannot be
    known (the ship cannot be read). 'ship' is never a seat, whatever the ship file says. Inside a view, what the
    view says of each refused message's sender."""
    from . import refusal, ship as shipmod
    view = _in_view(store)
    if view is not None:
        return view.sender_seat
    try:
        ship = shipmod.load(store.dir.parent.parent.parent)
    except (ShipError, OSError, ValueError):
        ship = None

    def test(sender):
        if sender == SHIP:
            return False
        return None if ship is None else refusal.sender_seat(ship, sender)
    return test


def _shown(message: Message, withheld: frozenset[str] | None, told: frozenset[str] = frozenset(),
           seat=None) -> Message:
    """The refused message as a notice without its subject or body (law: context-is-cache).

    An unreadable refusal journal withholds every body: the store keeps the text, nothing is lost.
    """
    from .refusal import withheld_words
    if withheld is None:
        return replace(message, subject=None, timer=None, body=UNREADABLE)
    if message.id not in withheld:
        return message
    told_it = message.id in told  # never a notice not made, never a seat not declared
    words = withheld_words(told_it, None if told_it or seat is None else seat(message.sender))
    return replace(message, subject=None, timer=None, body=words)


def inbox_text(store: Store, seat: str, *, open_only: bool | None = None, context: InboxContext | None = None) -> str:
    if open_only is None:
        from . import ship as shipmod
        try:
            spec = shipmod.load(store.dir.parent.parent.parent).seats.get(seat)
            open_only = spec is not None and spec.role == 'hand'
        except (ShipError, OSError, ValueError):
            open_only = False
    return render_inbox_reading(inbox_reading(store, seat, recent=True, open_only=open_only, context=context))


def render_inbox_reading(data: dict) -> str:
    lines = [f"# Inbox: {data['seat']}", ""]
    sections = (("Open", "open"),) if data.get('open_only') else (("Open", "open"), ("Received", "received"))
    for title, key in sections:
        lines += [f"## {title} ({len(data[key])})", ""]
        for message in data[key]:
            lines += _entry(message, data["closed_by"].get(message.id), data.get('settled', {}).get(message.id))
    if data.get('open_only'):
        lines += ['Other messages stay in the message store. `qd thread <id>` reads a thread; '
                  '`qd inbox --all` prints the complete history.']
    elif "older_received" in data:
        lines += [_older_line(data["older_received"])]
    return "\n".join(lines).rstrip() + "\n"


def _entry(message: Message, closed: str | None, settled: str | None = None) -> list[str]:
    head = f"### {message.kind} {message.short} from {message.sender} · {message.at.strftime('%m-%d %H:%M')}"
    if message.subject:
        head += f" · {message.subject}"
    details = []
    if settled:
        details.append(settled)
    if message.re:
        details.append(f"re {message.re}")
    if message.timer:
        details.append(f"timer {message.timer}")
    if message.due:
        details.append(f"due {message.due}")
    if message.kind == "order":
        details.append(f"closed by {short_of(closed)}" if closed else f"open · reply: qd post report --re {message.short}")
    return [head, *([" · ".join(details)] if details else []), "", message.body.rstrip(), ""]


def render_inbox(runtime: Path, store: Store, seat: str, *, open_only: bool | None = None,
                 context: InboxContext | None = None) -> Path:
    text = inbox_text(store, seat, open_only=open_only, context=context)
    return write_inbox(runtime, seat, text)[0]


def write_inbox(runtime: Path, seat: str, text: str) -> tuple[Path, bool]:
    """Publish rendered bytes through the ordinary post writer, only when different."""
    folder = runtime / "post" / "inbox"
    path = folder / f"{seat}.md"
    try:
        current = post_dir.read_text(path)
    except FileNotFoundError:
        post_dir.ensure_directory(folder)
        current = None
    if current == text:
        return path, False
    durable.replace_file(path, text)
    return path, True


# -- delivery attempts -----------------------------------------------------------------------

ACCEPTED = ("delivered", "queued", "launch", "watch")
# Typed and taken, but the turn ended in a recorded error: unacted proved no model output, so the
# next start carries it; uncertain could not tell, so it waits for a hand (law: one-door).
UNSETTLED = ("unacted", "uncertain")
# A message whose latest attempt reads one of these is never typed again by the service (law: one-door).
HELD = (*ACCEPTED, "blind", None, "pending", "abandoned", "uncertain", "not-in-closed-record", "replied")


def attempt_holds_delivery(result, *, for_launch=False):
    if result == 'replied':
        return not for_launch  # the launch applies its own closure and carriage rules
    return result in HELD or result == 'unacted' and not for_launch  # law: one-door


@dataclass(frozen=True)
class Attempt:
    """A transport attempt opened before delivery, or a single finished receipt for a closing reply."""

    message: str
    seat: str
    at: str
    pane: str | None = None
    pid: int | None = None
    launched_at: str | None = None
    result: str | None = None
    detail: str = ""
    path: Path | None = None

    @property
    def accepted(self) -> bool:
        return self.result in ACCEPTED

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(self.at)

    @property
    def receipt_since(self) -> datetime:
        """Old second-only attempts cannot distinguish inputs within that same second."""
        return self.when if "." in self.at else self.when + timedelta(seconds=1)


def attempt_path(runtime: Path, name: str) -> Path:
    """Resolve an original attempt filename, including a retired cited receipt."""
    if Path(name).name != name or name in ('.', '..'):
        raise ShipError('invalid attempt filename')
    from .post_retirement import resolve
    return resolve(runtime / 'post' / 'attempts' / name, runtime)


class Attempts:
    def __init__(self, runtime: Path):
        self.dir = runtime / "post" / "attempts"
        self._cache = {}
        self._retired_cache = {}
        self._inventory_complete = False
        self._delivery_results = None

    @contextmanager
    def _locked(self, wait: float | None = None):
        from . import ship_locks
        post_dir.ensure_directory(self.dir)  # the attempts' own folder, which the lock once made beside it
        with ship_locks.held(ship_locks.path(self.dir.parent.parent, 'attempts.lock'), 'delivery attempts',
                             wait=ship_locks.WAIT if wait is None else wait):
            yield

    def _next_path(self, identifier, paths):
        number = max((int(p.stem.rsplit('-', 1)[1]) for p in paths), default=0) + 1
        return self.dir / f"{identifier}-{number}.json"

    def settle_replies(self, store: Store, seat: str, messages, *, wait=None) -> set[str]:
        """Under seat admission, check the selected posts again before recording any receipts.

        Return the proved ids, including where transport or a previous receipt won the race.
        Only the delivery owners call this. No transient opening, watch marker or shutdown claim is made.
        """
        if not messages:
            return set()
        with reading_pass(store=store, fresh=True):
            # A partial listing neither proves receipt nor adds a delivery hold. Read errors
            # still propagate. Check completeness before looking up potentially ambiguous ids.
            store._loaded()
            if not store.reply_inventory_complete():
                return set()
            replies = {}
            for message in messages:
                if message.to != seat or store.get(message.id) != message:
                    raise ShipError('delivery address or message changed during selection')
                if reply := store.receipt_reply(message, seat):
                    replies[message.id] = reply.id
        if not replies:
            return set()
        with self._locked(wait):
            history = {identifier: [] for identifier in replies}
            for attempt in self._all_current():
                if attempt.message in history:
                    history[attempt.message].append(attempt)
            if not self.inventory_complete():
                raise ShipError('incomplete attempt inventory at delivery admission')
            for identifier, previous in history.items():
                # Preserve every transport, including one opened since selection and an explicit watch reoffer.
                if any(a.result not in ('withheld', 'cancelled') for a in previous):
                    continue
                path = self._next_path(identifier, (a.path for a in previous))
                if post_dir.exists(path):
                    raise ShipError('conflicting attempt filename at delivery admission')
                self._write(Attempt(identifier, seat, now().isoformat(timespec='microseconds'),
                                    result='replied', detail=replies[identifier], path=path))
        return set(replies)

    def after_replies(self, store, seat, waiting, replied, *, wait=None):
        """Keep the original batch order until admission proves which posts to remove."""
        if not replied:
            return waiting
        proved = self.settle_replies(store, seat, replied, wait=wait)
        return [m for m in waiting if m.id not in proved]

    def open(self, message: Message, seat: str, pane: str | None, pid: int | None, launched_at: str | None, *,
             wait: float | None = None, watch_generation: str | None = None) -> Attempt:
        with self._locked(wait):
            at = now()
            prefix = f'{message.id}-'
            history = [path for path in post_dir.json_paths(self.dir) if path.name.startswith(prefix)]
            history += [a.path for name, a in self._retired().items()
                        if name.startswith(prefix) and name.endswith('.json')]
            attempt = Attempt(message.id, seat, at.isoformat(timespec="microseconds"), pane, pid, launched_at,
                              path=self._next_path(message.id, history))
            data = {k: v for k, v in asdict(attempt).items() if k != "path"}
            if watch_generation is not None:
                from . import inbox_watch
                inbox_watch.begin_attempt(self.dir.parent.parent, watch_generation)
            # law: one-door -- retain the initial attempt before typing, never type twice.
            durable._replace_law_record(attempt.path, json.dumps(data, indent=2) + "\n")
            from . import shutdown
            shutdown.opened(self.dir.parent.parent, attempt)
            if watch_generation is not None:
                inbox_watch.retain_open(self.dir.parent.parent, attempt, watch_generation)
        return attempt

    def close(self, attempt: Attempt, result: str, detail: str = "", *, wait: float | None = None,
              watch_print: dict | None = None) -> Attempt:
        with self._locked(wait):
            source = attempt_path(self.dir.parent.parent, attempt.path.name)
            current = Attempt(**json.loads(post_dir.read_text(source)), path=source)
            if source.parent != self.dir:
                return current  # retired finished evidence is immutable
            if current.result in ("abandoned", "not-in-closed-record", "replied", *UNSETTLED):
                return current  # terminal even if an old door/watch finishes after cleanup or a receipt
            done = replace(attempt, result=result, detail=detail)
            if done == current:
                return current  # current disk data only; no durability/repair assertion
            if watch_print is not None and result == 'watch' and current.result is None and attempt == current:
                from . import inbox_watch
                inbox_watch.retain_print(self.dir.parent.parent, current, watch_print)
            self._write(done)
            return done

    def judge(self, attempt: Attempt, result: str, detail: str = "") -> bool:
        """Judge only an unfinished attempt; an intervening door/watch verdict stands."""
        with self._locked():
            source = attempt_path(self.dir.parent.parent, attempt.path.name)
            current = Attempt(**json.loads(post_dir.read_text(source)), path=source)
            if source.parent != self.dir:
                return False
            if current.result is not None:
                return False
            self._write(replace(current, result=result, detail=detail))
            return True

    def settle_missing_identity(self, expected: list[Attempt], detail: str) -> list[Attempt] | None:
        """Retire only matching legacy uncertainty; another verdict is never overwritten."""
        return self.settle_unresolved(expected, detail)

    def settle_unresolved(self, expected: list[Attempt], detail: str) -> list[Attempt] | None:
        """Abandon matching unresolved attempts, preserving every terminal verdict."""
        unresolved = {None, 'pending', 'blind', 'typed', 'queued', 'withheld', 'cancelled'}
        terminal = {'delivered', 'watch', 'launch', 'abandoned', 'not-in-closed-record', 'replied', *UNSETTLED}
        with self._locked():
            updated, writes = [], []
            for original in expected:
                if original.path.parent != self.dir:
                    return None
                current = Attempt(**json.loads(post_dir.read_text(original.path)), path=original.path)
                if (current.message, current.seat, current.at, current.pane, current.pid, current.launched_at) != (
                        original.message, original.seat, original.at, original.pane, original.pid, original.launched_at):
                    return None
                if current.result in terminal:
                    updated.append(current)
                elif current == original and current.result in unresolved:
                    target = replace(current, result='abandoned', detail=detail)
                    updated.append(target)
                    writes.append(target)
                else:
                    return None
            for current in writes:
                self._write(current)
        return updated

    def settle_closed_receipt(self, expected: list[Attempt], intent=None) -> str:
        """Complete only a saved positive closed-record decision, never generic close.

        The service holds seat admission first. All snapshots must still match,
        or already be this decision's delivered write after an interrupted pass.
        The intent callback publishes journal ownership before any attempt changes.
        """
        detail = 'exact payload found in saved closed record after framework refresh'
        eligible = {None, 'pending', 'blind', 'queued', 'not-in-closed-record',
                    'launch', 'uncertain', 'unsettled'}
        if not expected or any(a.result not in eligible or a.path.parent != self.dir for a in expected):
            return 'superseded'
        with self._locked():
            updates = []
            for original in expected:
                current = Attempt(**json.loads(post_dir.read_text(original.path)), path=original.path)
                target = replace(original, result='delivered', detail=detail)
                if current != original and current != target:
                    if (current.message, current.seat, current.at, current.pane, current.pid, current.launched_at) != (
                            original.message, original.seat, original.at, original.pane, original.pid, original.launched_at):
                        return 'superseded'
                    if current.result in {'delivered', 'withheld', 'cancelled', 'abandoned', 'replied',
                                          'unacted', 'carried', 'launch', 'uncertain', 'unsettled'}:
                        return 'superseded'
                    return 'retry'  # still-unresolved progress made this snapshot stale
                updates.append((current, target))
            owned = {old.path for old in expected}
            for other in self.all():
                if other.path not in owned and other.result in {'delivered', 'watch', 'abandoned', 'unacted'} and any(
                        other.message == old.message and other.seat == old.seat
                        and other.when >= old.when
                        for old in expected):
                    return 'superseded'  # another attempt already settled the message
                # A distinct "launch; not confirmed read" stays latest and unchanged;
                # it does not forbid a true receipt for an older carried submission.
            if intent is not None:
                intent()
            for current, target in updates:
                if current != target:
                    self._write(target)
        return 'settled'

    def abandon(self, seat: str, detail: str, *, attempts=None) -> list[Attempt]:
        """Plan from the supplied inventory, but read each candidate again under the write lock."""
        changed = []
        terminal = ('delivered', 'launch', 'watch', 'abandoned', 'not-in-closed-record', 'replied')
        with self._locked():
            for attempt in self.all() if attempts is None else attempts:
                if attempt.path.parent != self.dir or attempt.seat != seat or attempt.result in terminal:
                    continue
                if attempts is not None:
                    source = attempt_path(self.dir.parent.parent, attempt.path.name)
                    if source.parent != self.dir:
                        continue
                    attempt = Attempt(**json.loads(post_dir.read_text(source)), path=source)
                    if attempt.seat != seat or attempt.result in terminal:
                        continue
                done = replace(attempt, result="abandoned",
                               detail=f"{detail}; previous result: {attempt.result or 'unfinished'}")
                self._write(done)
                changed.append(done)
        return changed

    def _write(self, attempt: Attempt) -> None:
        data = {k: v for k, v in asdict(attempt).items() if k != "path"}
        durable.replace_file(attempt.path, json.dumps(data, indent=2) + "\n")

    def _retired(self, progress=None, *, children=None) -> dict[str, Attempt]:
        """Immutable batch metadata: stat batches, never every retained receipt."""
        folder = self.dir.parent / 'retired' / 'index'
        found, cache = {}, {}
        if children is None:
            children = self._inventory_children(folder)
        for name, info in children:
            path = folder / name
            if progress is not None:
                progress()
            if stat.S_ISLNK(info.st_mode):
                if post_dir.gone(path):
                    continue
                post_dir._link_held(path)
            stamp = self._inventory_stamp(info)
            cached = self._retired_cache.get(path.name)
            if cached is None or cached[0] != stamp:
                try:
                    data = json.loads(post_dir.read_text(path))
                except FileNotFoundError:
                    if not post_dir.gone(path):
                        raise
                    self._retired_cache.pop(path.name, None)
                    continue
                if (not isinstance(data, dict) or data.get('format') != 1
                        or not isinstance(data.get('attempts'), dict)):
                    raise ShipError('retired attempt index unreadable; delivery held')
                rows = {}
                for name, fields in data['attempts'].items():
                    if Path(name).name != name or not name.endswith('.json'):
                        raise ShipError('retired attempt index filename invalid; delivery held')
                    rows[name] = Attempt(**fields, path=self.dir.parent / 'retired' / 'attempts' / name)
                try:
                    confirmed = self._inventory_stamp(path.lstat()) == stamp
                except FileNotFoundError:
                    confirmed = False
                cached = (stamp if confirmed else None), rows
            cache[path.name] = cached
            for name, attempt in cached[1].items():
                if name in found and found[name] != attempt:
                    raise ShipError('retired attempt indices disagree; delivery held')
                found[name] = attempt
        self._retired_cache = cache
        return found

    def all(self, *, progress=None) -> list[Attempt]:
        reading = _READING.get()
        if reading is not None:
            key = self.dir.absolute()
            reader = reading.attempts.setdefault(key, self)
            return list(reading_value('attempts', key, lambda: reader._all_current(progress=progress)))
        return self._all_current(progress=progress)

    @staticmethod
    def _inventory_stamp(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                info.st_mode, info.st_nlink)

    @staticmethod
    def _inventory_children(folder, *, on_missing=None):
        try:
            return [(name, info) for name, info in post_dir.list_children(folder, with_stat=True, on_missing=on_missing)
                    if name.endswith('.json')]
        except FileNotFoundError:
            return []

    def _inventory_metadata(self):
        """One no-follow stat per name, including the retired index batches."""
        complete = True

        def missed(name):
            nonlocal complete
            if name.endswith('.json'):
                complete = False

        # Retirement publishes its index before moving the current receipt. Keep
        # the original read order: a move during the current scan is seen next pass.
        retired = self._inventory_children(self.dir.parent / 'retired/index', on_missing=missed)
        current = self._inventory_children(self.dir, on_missing=missed)
        return current, retired, complete

    def inventory_complete(self):
        return self._inventory_complete

    def inventory_snapshot(self, records):
        """Pass-local read boundary, captured immediately after the first inventory.

        This is never authority to settle: writers still reread under their locks.
        A later legacy read must recheck every current file and retired batch.
        """
        return (records, {name: item[0] for name, item in self._cache.items()},
                {name: item[0] for name, item in self._retired_cache.items()}, self._inventory_complete)

    def archived_batches(self):
        """Batch identities and their receipt names at the latest whole attempt inventory."""
        for filename, (stamp, rows) in self._retired_cache.items():
            yield filename, stamp, rows.keys()

    def active_stamp(self, attempt):
        """No-follow file identity paired with this exact active inventory row."""
        cached = self._cache.get(attempt.path.name)
        return cached[0] if cached is not None and cached[1] is attempt else None

    def recheck_inventory(self, snapshot, *, progress=None):
        """Re-stat before legacy handling; decode changes, preserving in-place visibility.

        Every read rechecks the inventory. Changed listings get a full sort;
        otherwise only changed rows are sorted and merged into the earlier order.
        Any failed listing or read propagates without publishing a partial result.
        """
        records, current, retired, complete = snapshot
        self._inventory_complete = False
        active_children, retired_children, listed = self._inventory_metadata()

        def stamps(children, interval):
            result = {}
            for index, (name, info) in enumerate(children):
                if progress is not None and index % interval == 0:
                    progress()
                result[name] = self._inventory_stamp(info)
            return result

        retired_stamps = stamps(retired_children, 1)
        active_stamps = stamps(active_children, 200)
        if complete and listed and (active_stamps, retired_stamps) == (current, retired):
            self._inventory_complete = True
            return records
        same_names = (complete and listed and active_stamps.keys() == current.keys()
                      and retired_stamps.keys() == retired.keys())
        return self._all_current(progress=progress, metadata=(active_children, retired_children, listed),
                                 ordered=records if same_names else None)

    def _all_current(self, *, progress=None, metadata=None, ordered=None) -> list[Attempt]:
        # Attempts are mutable, including writes from another process. Directory
        # times alone miss same-path edits; stat every entry, parse only changes.
        self._inventory_complete = False
        children, retired_children, listed = self._inventory_metadata() if metadata is None else metadata
        retired = self._retired(progress, children=retired_children)
        current = {}
        for index, (name, info) in enumerate(children):
            if progress is not None and index % 200 == 0:
                progress()
            if not name.endswith('.json'):
                continue
            if stat.S_ISLNK(info.st_mode):
                if post_dir.gone(self.dir / name):
                    self._cache.pop(name, None)
                    continue
                post_dir._link_held(self.dir / name)
            path = self.dir / name
            stamp = self._inventory_stamp(info)
            cached = self._cache.get(name)
            if cached is None or cached[0] != stamp:
                try:
                    attempt = Attempt(**json.loads(post_dir.read_text(path)), path=path)
                except FileNotFoundError:
                    if not post_dir.gone(path):
                        raise
                    self._cache.pop(name, None)
                    continue
                # The guarded reader can return a whole replacement during a read.
                # Keep that row as evidence, but never pair it with the replaced stamp.
                try:
                    confirmed = self._inventory_stamp(path.lstat()) == stamp
                except FileNotFoundError:
                    confirmed = False
                cached = (stamp if confirmed else None), attempt
                # Retain parsed work even if a retirement slice ends mid-scan.
                # Re-list and re-stat on every call; this cache is no snapshot.
                self._cache[name] = cached
            current[name] = cached
        # A failed scan/read must propagate, never certify a partial snapshot.
        self._cache = current
        retired.update((name, value[1]) for name, value in current.items())
        key = lambda a: (a.at, a.path.name)
        if ordered is None or {a.path.name for a in ordered} != retired.keys():
            records = sorted(retired.values(), key=key)
        else:
            # Keep the order of equal rows, using the object paired with the fresh stamp.
            unchanged = [retired[a.path.name] for a in ordered if retired[a.path.name] == a]
            unchanged_names = {a.path.name for a in unchanged}
            changed = [a for a in retired.values() if a.path.name not in unchanged_names]
            records = list(merge(unchanged, sorted(changed, key=key), key=key))
        self._inventory_complete = (listed and len(current) == len(children)
                                    and len(self._retired_cache) == len(retired_children)
                                    and all(stamp is not None for stamp, _ in current.values())
                                    and all(stamp is not None for stamp, _ in self._retired_cache.values()))
        return records

    def for_message(self, message_id: str) -> list[Attempt]:
        return [a for a in self.all() if a.message == message_id]

    def latest(self, seat: str | None = None, *, attempts=None) -> dict[str, str | None]:
        """Each message's latest attempt result, at one seat or at any: the latest attempt is the one that speaks."""
        results: dict[str, str | None] = {}
        for attempt in self.all() if attempts is None else attempts:
            if seat is None or attempt.seat == seat:
                results[attempt.message] = attempt.result
        return results

    def delivery_results(self):
        """Fold the latest results for candidate selection after verifying every attempt identity."""
        previous = self._delivery_results
        self._delivery_results = None
        if previous is not None:
            snapshot, results = previous
            records = self.recheck_inventory(snapshot)
            if records is snapshot[0]:
                self._delivery_results = previous
                return results
        else:
            records = self._all_current()
        results = MappingProxyType(self.latest(attempts=records))
        self._delivery_results = self.inventory_snapshot(records), results
        return results

    def delivery_inventory_watchable(self):
        """Single-link regular publications can be observed through their directory."""
        if not self._inventory_complete or self._delivery_results is None:
            return False
        _, active, retired, _ = self._delivery_results[0]
        return all(stat.S_ISREG(stamp[-2]) and stamp[-1] == 1
                   for stamps in (active, retired) for stamp in stamps.values())

    def last_results(self, seat: str) -> dict[str, str | None]:
        return self.latest(seat)

    def accepted_ids(self) -> set[str]:
        return {m for m, result in self.latest().items() if result in ACCEPTED}

    def blind_ids(self) -> set[str]:
        """Messages whose latest attempt is blind: typed, unconfirmed, waiting for a hand (``qd post resend``)."""
        return {m for m, result in self.latest().items() if result == "blind"}

    def queued_ids(self) -> set[str]:
        """Messages whose latest attempt says queued: taken by the program, not yet read."""
        return {m for m, result in self.latest().items() if result == "queued"}

    def unfinished(self) -> list[Attempt]:
        """Attempts with no result: the service died between typing and confirming."""
        return [a for a in self.all() if a.result is None]

    def undelivered(self, store: Store, seat: str, *, results=None, for_launch=False, replied=None) -> list[Message]:
        """What is addressed to the seat and never reached it, oldest first.

        A blind message waits for a hand, one with an attempt still open is being judged, so
        neither is sent again by the service (law: one-door); an acknowledgment claims and
        never wakes, so it is never delivered at all (law: open-until-closed). A delivery owner can collect
        otherwise eligible messages with closing replies. They stay in the batch until the owner
        calls after_replies under admission outside this read-only pass. Inside delivery_aside for this seat, it also
        tells that scope what this same read set aside and why, in fixed words, and hands it, by reference, the
        complete reply index this read already holds, so a closing report ends a logged wait (delivery_wait): for
        the log alone, never changing the list and never reading again.
        """
        results = self.latest() if results is None else results
        if for_launch:
            return self._waiting(store, seat, results, for_launch, replied)
        with reading_pass(store=store):
            return self._waiting(store, seat, results, for_launch, replied)

    def _waiting(self, store, seat, results, for_launch, replied):
        try:
            scope = _ASIDE.get()
            why = scope[1] if scope is not None and scope[0] == seat and not for_launch else None
        except Exception:
            why = None

        def aside(messages, kept, word):
            """For the log alone (delivery_wait), in memory: contained here, so nothing of it can raise into this read
            or change its list."""
            if why is None:
                return
            try:  # what this read set aside, from the reading it already made, and when it did
                kept, watched, seen = {m.id for m in kept}, getattr(why, 'watched', None), now()
                why.update((m.id, (word, m.at, seen)) for m in messages if m.id not in kept and m.id not in why
                           and (watched is None or word not in why.ENDS or m.id in watched))
            except Exception:
                pass

        def skipped(identifier: str) -> bool:
            # No attempt and an unfinished attempt are distinct observations.
            return identifier in results and attempt_holds_delivery(results[identifier], for_launch=for_launch)

        reserved = set()
        read = store.read_ids(seat)  # messages this seat has already read whole are not delivered again
        from .pr_screen import spent_instructions  # a screen's instruction is never delivered again (pr_screen)
        read |= spent_instructions(store.dir.parent.parent, seat, store)
        if not for_launch:
            from .compaction import withheld
            reserved, transitioning = withheld(store.dir.parent.parent, seat)
            if transitioning:
                return []
        # Only the seat's own messages are judged, never every message's latest result.
        mine = store.for_seat(seat)
        waiting = [m for m in mine
                   if m.id not in reserved and m.id not in read and not skipped(m.id) and m.kind != "ack"
                   and not self_reply(m)]  # law: open-until-closed; a seat's reply to itself stays filed, untyped
        if why is not None:  # from this same reading: a watched wait now read, and a reservation that holds one
            try:  # first, before anything is set aside: the closing reports this same complete reading holds
                closure = getattr(why, 'closure', None)
                if (closure is not None and not isinstance(store, _OperatorInboxStore)
                        and store.reply_inventory_complete()):
                    closure(mine, store._loaded()[1])  # the reply index this pass already read: no new read
            except Exception:
                pass
            try:
                if watched := getattr(why, 'watched', None):
                    aside([m for m in mine if m.id in watched and m.id in read], (), 'read or reported on')
                if reserved:
                    aside([m for m in mine if m.id in reserved and m.id not in read and not skipped(m.id)
                           and m.kind != "ack" and not self_reply(m)], (), 'reserved')
            except Exception:
                pass
        if not for_launch:  # handoffs held from the current conversation still belong to the next opening
            runtime = store.dir.parent.parent
            before, waiting = waiting, [m for m in waiting if not successor_only(runtime, store, m)]
            aside(before, waiting, 'successor handoff')
            from . import delivery_hold  # a seat's handoff to its fresh start: the successor carries what it holds
            armed = delivery_hold.handoffs(runtime, seat)
            before, waiting = waiting, [m for m in waiting if m.id not in armed]
            aside(before, waiting, 'successor handoff')
            hold = delivery_hold.in_force(runtime, store, seat) if any(map(delivery_hold.ordinary, waiting)) else None
            if hold is not None:
                before, waiting = waiting, [m for m in waiting if not delivery_hold.ordinary(m, hold)]
                aside(before, waiting, 'delivery hold')

            def needs_delivery(message):
                if not message.obligation or results.get(message.id) == 'resend':
                    return True
                if store.receipt_reply(message, seat) is None:
                    return True
                if replied is None:
                    return not store.reply_inventory_complete()
                # The operator index can suggest a reply. Only the fresh canonical read can prove it.
                if isinstance(store, _OperatorInboxStore) or store.reply_inventory_complete():
                    replied.append(message)
                return True

            waiting = [m for m in waiting if needs_delivery(m)]
        # Settlement can affect only informational ship reports still eligible
        # for delivery. Accepted history must not trigger another notice scan.
        if not any(m.sender == SHIP and m.kind == 'report' for m in waiting):
            return waiting
        settled = store.settled_notices(seat)
        before, waiting = waiting, [m for m in waiting if m.id not in settled]
        aside(before, waiting, 'settled')
        return waiting


class _DeliveryAttemptPass:
    """Reuse a complete metadata reading only within one covered delivery pass."""

    def __init__(self, attempts):
        self.attempts = attempts
        self._folders = (attempts.dir, attempts.dir.parent / 'retired/index')
        self._watches = {}
        self._results = None

    def close(self):
        self._results = None
        for _, watch in self._watches.values():
            if watch is not None:
                watch.close()
        self._watches.clear()

    @contextmanager
    def _directory(self, folder):
        try:
            fd = post_dir.open_directory(folder, create=False)
        except FileNotFoundError:
            yield None, None
            return
        try:
            info = os.fstat(fd)
            yield fd, (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
        finally:
            os.close(fd)

    def _arm(self):
        from .post_index import DirectoryChanges

        for folder in self._folders:
            with self._directory(folder) as (fd, stamp):
                watch = DirectoryChanges(fd, stamp[:2]) if fd is not None else None
                self._watches[folder] = stamp, watch
                if watch is not None and watch.fd is None:
                    return False
        return True

    def _quiet(self):
        # A current path must still name the watched directory. The watch
        # covers changes to JSON children even when directory times are equal.
        for folder, (stamp, watch) in self._watches.items():
            with self._directory(folder) as (_, current):
                if current != stamp or (watch is not None and watch.names() != set()):
                    return False
        return True

    def results(self):
        try:
            if self._results is not None and self.attempts.inventory_complete() and self._quiet():
                return self._results
        except (OSError, ShipError):
            pass  # the ordinary attempt reader still owns its errors and holds
        self.close()
        try:
            armed = self._arm()
        except (OSError, ShipError):
            armed = False
        results = self.attempts.delivery_results()
        try:
            if armed and self.attempts.delivery_inventory_watchable() and self._quiet():
                self._results = results
        except (OSError, ShipError):
            pass
        if self._results is None:
            self.close()
        return results


WAIT_RESCAN_SECONDS = 60.0  # a waiting watch reads every attempt in full at least this often


class AttemptsLook:
    """A waiting watch's reading of each message's latest attempt result, read in full only when it may have changed.

    Every attempt the framework writes is renamed into ``post/attempts`` (``post_dir.replace_bytes``), and
    retirement publishes its batch into ``post/retired/index`` before it moves an attempt out of that folder, so
    any change moves one of the two folders' times. A matching stamp of both is trusted only under the store's
    racy-timestamp rule (docs/design/post.md): the reading in hand began more than a tick after both folders'
    times, and only a reading whose inventory was complete. Anything else, and at least every WAIT_RESCAN_SECONDS,
    reads every attempt again as ``Attempts.all`` does, so an edit made in place is still seen. The watch reads it
    first outside the seat's admission (_watch_scan), and then, only where something may wait, again under it: a
    look skipped can only delay a delivery, and what is delivered is decided under the admission from a reading
    equal to a full one. The stamp is taken before the reading, so a change during the reading is never certified.
    """

    def __init__(self, attempts: 'Attempts', *, rescan: float = WAIT_RESCAN_SECONDS):
        self.attempts, self.rescan = attempts, rescan
        self._results: dict[str, str | None] | None = None
        self._stamp = None
        self._certified_at: int | None = None
        self._read_at = 0.0
        self.full_reads = 0

    def _folders_stamp(self):
        stamp = []
        for folder in (self.attempts.dir, self.attempts.dir.parent / 'retired' / 'index'):
            try:
                info = os.lstat(folder)
            except FileNotFoundError:
                stamp.append(None)
                continue
            if not stat.S_ISDIR(info.st_mode):
                return None  # a link or anything else is never trusted; the full read judges it
            stamp.append((info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
        return tuple(stamp)

    def latest(self) -> dict[str, str | None]:
        certified_at, self._certified_at = self._certified_at, None  # a failed read certifies nothing
        started = time.time_ns()
        stamp = self._folders_stamp()
        checked = time.time_ns()
        if (self._results is not None and stamp is not None and stamp == self._stamp and certified_at is not None
                and certified_at <= started <= checked and time.monotonic() - self._read_at < self.rescan):
            self._certified_at = certified_at
            return self._results
        self._results, self._stamp = None, None
        read_at = time.monotonic()
        results = self.attempts.latest()
        self.full_reads += 1
        self._results, self._stamp, self._read_at = results, stamp, read_at
        times = [max(part[2], part[3]) for part in stamp or () if part is not None]
        # An incomplete inventory (a name gone between listing and stat, a file gone or replaced while read) certifies
        # nothing, though it raised nothing: the next look reads in full again.
        if (stamp is not None and (not times or max(times) + POST_TIMESTAMP_TICK_NS < started)
                and started <= time.time_ns() and self.attempts.inventory_complete()):
            self._certified_at = started
        return results


# -- the watch: how a seat in a human session is reached -----------------------------------------


def watch_file(runtime: Path, seat: str) -> Path:
    return runtime / "seats" / seat / "watch"


@dataclass(frozen=True)
class WatchReading:
    armed: bool | None
    generation: str | None = None
    reason: str = ""


def watch_reading(runtime: Path, seat: str) -> WatchReading:
    """Old PID/time watch files remain valid; unreadable evidence is not absence."""
    from .turn_failure import metadata

    path = watch_file(runtime, seat)
    try:
        generation = metadata(path.parent / 'watch-generation').strip()
        if len(generation) != 32 or any(c not in '0123456789abcdef' for c in generation):
            raise ValueError('invalid watch generation')
    except FileNotFoundError:
        generation = None  # old watches have no durable arm-episode marker
    except (OSError, ValueError, UnicodeError):
        return WatchReading(None, reason='inbox watch generation unreadable; no waking input')
    try:
        retired = json.loads(metadata(path.parent / 'watch-retirement.json'))
        if (retired.get('format') != 1 or not isinstance(retired.get('generation'), str)
                or len(retired['generation']) != 32
                or any(c not in '0123456789abcdef' for c in retired['generation'])
                or retired.get('reason') != 'inbox watch retirement unconfirmed; inspect watch metadata'):
            raise ValueError('invalid watch retirement evidence')
        if generation is None or generation == retired['generation']:
            return WatchReading(None, generation, retired['reason'])
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, AttributeError):
        return WatchReading(None, generation, 'inbox watch retirement unconfirmed; evidence unreadable')
    try:
        fields = metadata(path).split()
        if len(fields) != 2 or int(fields[0]) <= 0 or datetime.fromisoformat(fields[1]).tzinfo is None:
            raise ValueError('invalid watch evidence')
        pid = int(fields[0])
    except FileNotFoundError:
        return WatchReading(False, generation)
    except (OSError, ValueError, UnicodeError):
        return WatchReading(None, generation, 'inbox watch evidence unreadable; no waking input')
    from . import watch_broker
    held = watch_broker.lease_held(runtime, seat, generation)
    if held is not None:
        # A jailed watch's process id is its jail's own; its lease in its seat folder says whether it lives.
        return WatchReading(held, generation)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return WatchReading(False, generation)
    except OSError:
        return WatchReading(None, generation, 'inbox watch process unknown; no waking input')
    return WatchReading(True, generation)


def watch_armed(runtime: Path, seat: str) -> bool:
    return watch_reading(runtime, seat).armed is True


def watch_retirement_warning(path: Path, generation: str) -> None:
    """Retain an operational warning without replacing a wait result or primary error."""
    reason = 'inbox watch retirement unconfirmed; inspect watch metadata'
    try:
        durable.replace_file(path.parent / 'watch-retirement.json',
                             json.dumps(dict(format=1, generation=generation, reason=reason)) + '\n')
    except Exception:
        reason += '; operational warning could not be saved'
    try:
        import sys
        print(reason, file=sys.stderr)
    except Exception:
        pass  # preserving the primary return/error takes precedence if stderr also fails


def operator_ready(runtime: Path, operator: str) -> tuple[list[Message], list[Attempt], set[str]] | None:
    """Claim mail already waiting for a person's shell without arming a seat's watch."""
    store, attempts = Store(runtime), Attempts(runtime)
    with admission(runtime, operator), suspend_reading():
        inventory = attempts.all()
        results = attempts.latest(operator, attempts=inventory)

        def select(view):
            replied = []
            return attempts.undelivered(view, operator, results=results, replied=replied), replied

        messages, replied = read_operator_inbox(store, select)
        messages = attempts.after_replies(store, operator, messages, replied)
        if not messages:
            return None
        # Count prior deliveries before this batch adds its own attempts.
        identifiers = {message.id for message in messages}
        second = {a.message for a in inventory if a.seat == operator and a.message in identifiers}
        opened = [attempts.open(message, operator, None, None, None) for message in messages]
        return messages, opened, second


def wait_batch(runtime: Path, seat: str, interval: float = 1.0, stop_after: float | None = None, *, validate=None,
               bind=None) -> tuple[list[Message], list[Attempt]] | None:
    """Block until something new is addressed to ``seat``; return it in full, with its open attempts.

    The caller prints the text and then closes the attempts with ``printed``, so a wait
    that dies between the two leaves them open to be judged, never silently taken. The
    wait registers itself while it runs, so the service and the status line know a watch
    is armed. Nothing is typed into the seat's pane: this is the Office's one path.
    """
    from . import watch_broker
    if watch_broker.needed(runtime):
        # Inside a jail the post folder is read-only: the service opens and closes this watch's attempts.
        return watch_broker.wait(runtime, seat, interval, stop_after, validate)
    store, attempts = Store(runtime), Attempts(runtime)
    look = AttemptsLook(attempts)
    if validate is not None:
        validate()
    from . import inbox_watch
    registration = None

    def retain_registration(value):
        nonlocal registration
        registration = value

    told = set()

    def busy(words):
        if words not in told:  # once for each spell of a busy post, in plain words
            told.add(words)
            _watch_say(seat, words)

    try:
        called = datetime.now().timestamp()
        while registration is None:
            try:
                # The helper retains this token before restoring SIGINT or returning to this assignment.
                registration = inbox_watch.register(runtime, seat, validate=validate,
                                                     on_registered=retain_registration)
            except ship_locks.Busy:
                # Nothing is registered yet, so nothing is left behind: wait out its own busy post and try again.
                if stop_after is not None and datetime.now().timestamp() > called + stop_after:
                    return None
                busy(WATCH_NOT_ARMED)
                time.sleep(interval)
        told.clear()
        deadline = None if stop_after is None else datetime.now().timestamp() + stop_after
        while True:
            # The costly reading runs first, outside the admission, and decides nothing (_watch_scan). The admission
            # is still taken on every look, for validation and so that a busy post is said, but only a look that
            # may find something reads again under it and decides.
            maybe = _watch_scan(store, attempts, look, seat)
            entered = False
            try:
                with admission(runtime, seat):
                    entered = True
                    if validate is not None:
                        validate()
                    from . import render_lend
                    if maybe and not render_lend.held(runtime, seat):
                        # The deciding look reads under the admission, as before. It reuses only what its own stamps
                        # prove unchanged, so nothing the scan read is acted on. One reading pass per check: imports
                        # and forwarded are listed once, after the store is loaded, not walked three times for every
                        # message the seat ever received. It ends before anything opens.
                        replied = []
                        with reading_pass(store=store, attempts=attempts, fresh=True):
                            waiting = attempts.undelivered(store, seat, results=look.latest(), replied=replied)
                        waiting = attempts.after_replies(store, seat, waiting, replied)
                        if waiting:
                            if bind is not None:  # the seat's own waiter binds its live generation first
                                try:  # (retain_offered)
                                    bind(registration)
                                except Exception:
                                    pass  # a binding is evidence only: the delivery goes on without it
                            opened = [attempts.open(message, seat, None, None, None,
                                                    watch_generation=registration['generation'])
                                      for message in waiting]
                            return waiting, opened
            except ship_locks.Busy:
                if entered:
                    raise  # a lock inside the look: its own path, as before
                # Its own post held by another act for longer than one wait: still registered, so still armed.
                # It waits that out and looks again, rather than ending and leaving its retirement unconfirmed.
                busy(WATCH_STILL_ARMED)
            else:
                told.clear()
            if deadline is not None and datetime.now().timestamp() > deadline:
                return None
            time.sleep(interval)
    finally:
        if registration is not None:
            _retire_watch(runtime, seat, registration, interval)


def _watch_scan(store: Store, attempts: 'Attempts', look: AttemptsLook, seat: str) -> bool:
    """Whether anything may wait for an inbox watch's seat, read outside the seat's admission: the reading whose cost
    scales with the whole post, so that an idle watch no longer holds its post for it on every filing anywhere.

    It writes nothing and decides nothing. It settles no reply, binds nothing and opens nothing, and only says
    whether the deciding look, under the admission, is to read again. So a stale reading costs one look at most and
    never delivers: a stale 'yes' finds nothing under the admission; a stale 'no' is a look skipped, which can only
    delay a delivery until the next look. What it leaves in the caches is trusted later only on the caches' own
    proof: each reading takes its folder stamps before it lists (Store._load_current, AttemptsLook.latest), and
    certifies a listing only once it began more than POST_TIMESTAMP_TICK_NS after the newest of them. Who held the
    admission plays no part in that proof. A message that lands during the scan therefore moves a stamp the next
    look reads again; it is never hidden until some unrelated filing. Any failure, an unreadable or partly written
    file included, and a store listing or an attempt inventory that cannot establish a negative, count as 'maybe',
    so the deciding look reads under the admission and raises there what is real. An incomplete attempt inventory is
    never certified either (AttemptsLook.latest), so the deciding look reads it again."""
    try:
        with reading_pass(store=store, attempts=attempts, fresh=True):
            waiting = attempts.undelivered(store, seat, results=look.latest(), replied=[])
            complete = ((not post_dir.under_post(store.dir) or store.inventory_complete())
                        and attempts.inventory_complete())
    except Exception:  # noqa: BLE001 - nothing is decided here; the deciding look meets it again
        return True
    return bool(waiting) or not complete


WATCH_NOT_ARMED = "its post is busy; this watch is not armed yet and tries again"
WATCH_STILL_ARMED = "its post is busy; this watch is still armed and tries again"
WATCH_RETIRING = "its post is busy; this watch is still armed until it retires, and tries again"
WATCH_RETIRE_PATIENCE = 600.0  # seconds a retirement waits out its own busy post before it leaves its warning


def _watch_say(seat: str, words: str) -> None:
    import sys
    try:
        print(f'qd inbox --wait: {seat}: {words}', file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass  # a closed stream says nothing; the watch goes on


def _retire_watch(runtime: Path, seat: str, registration: dict, interval: float) -> None:
    """Retire this watch's registration, waiting out its own busy post for WATCH_RETIRE_PATIENCE. Only where it
    still cannot, or anything else fails or interrupts it, does it leave the waking journal's warning, so that a
    registration it could not confirm retired is never read as armed or not armed. An interruption still
    propagates once the warning is kept; a failure does not replace the primary outcome."""
    from . import inbox_watch
    patience = time.monotonic() + WATCH_RETIRE_PATIENCE
    said = False
    try:
        while True:
            try:
                inbox_watch.retire(runtime, seat, registration)
                return
            except ship_locks.Busy:
                if time.monotonic() >= patience:
                    raise
                if not said:
                    said = True
                    _watch_say(seat, WATCH_RETIRING)
                time.sleep(interval)
    except Exception:
        watch_retirement_warning(watch_file(runtime, seat), registration['generation'])
    except BaseException:
        watch_retirement_warning(watch_file(runtime, seat), registration['generation'])
        raise


def wait(runtime: Path, seat: str, interval: float = 1.0, stop_after: float | None = None) -> tuple[str, list[Attempt]] | None:
    batch = wait_batch(runtime, seat, interval, stop_after)
    return (typed(batch[0]), batch[1]) if batch is not None else None


def printed(runtime: Path, opened: list[Attempt], *, proof=None) -> None:
    """Close a watch's attempts once their text has reached the seat.

    A jailed watch cannot write them: its receipts go in its own seat folder, and the service closes them.
    """
    from . import watch_broker
    if watch_broker.needed(runtime):
        watch_broker.receipt(runtime, opened, proof=proof)
        return
    attempts = Attempts(runtime)
    for attempt in opened:
        attempts.close(attempt, "watch", "printed by qd inbox --wait", watch_print=proof)
