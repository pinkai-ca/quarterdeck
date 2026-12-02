"""Read-only, per-attempt proof for retiring evidence without changing its verdict."""

from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path
import re
import stat

from . import input_receipt, post, post_reads, post_threads, record_owner, trusted_cache, trusted_files
from .harness import NAMES, get
from .harness.base import record_fingerprint
from .record_location import resolve as record_source
from .ship import ShipError

CLASSES = frozenset({'settled-delivery', 'reported-abandonment', 'closing-report', 'closing-answer',
                     'thread-receipt', 'native-delivery', 'native-input', 'superseded-carriage'})
ABSENCE = frozenset({'abandoned', 'not-in-closed-record'})
CARRIAGE = frozenset({post_threads.INDEXED_LAUNCH_DETAIL, 'typed whole at launch, the order in hand'})
# Only outcomes whose writer positively matched the whole submission in an owned record.
# Watch receipts, recoveries from a journal phase, and opening inputs have other meanings.
EXACT_DELIVERY = frozenset({
    'exact payload in the record after paste',
    'exact payload found in owned record after paste',
    "the record shows it at the door's one look",
    'queued, then read: the record names it',
    'found in the record later',
    'exact payload found in saved closed record after framework refresh',
    'found in the record on reconciliation',
})
HEADER = re.compile(r'^qd > (?:order|report|question|answer|ack) from [^\n]+? · ([a-z]{3}-[0-9a-f]{4,6})(?= · |$)')
NATIVE_RETRY = 60.0
NATIVE_READS = 1  # one uncached relevant record per work slice, never a mandatory inventory read
READ_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, ShipError)


@dataclass(frozen=True)
class Proof:
    kind: str
    witness: str

    def saved(self):
        return [self.kind, self.witness]


def moment(text):
    try:
        result = datetime.fromisoformat(text)
        return result if result.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def launch_time(attempt):
    if not isinstance(attempt.pane, str) or not attempt.pane or type(attempt.pid) is not int or attempt.pid <= 0:
        return None
    launched, opened = moment(attempt.launched_at), moment(attempt.at)
    return launched if launched is not None and opened is not None and launched <= opened else None


def sensitive(attempt):
    return (attempt.result == 'launch' and attempt.detail in CARRIAGE) or attempt.result in ABSENCE


def indexed(attempt):
    return attempt.result == 'launch' and attempt.detail == post_threads.INDEXED_LAUNCH_DETAIL


def supersedes(previous, later):
    if (previous.result != 'launch' or later.result != 'launch'
            or previous.detail not in CARRIAGE or later.detail not in CARRIAGE
            or previous.seat != later.seat or previous.message != later.message):
        return False
    first, second = launch_time(previous), launch_time(later)
    return (first is not None and second is not None and first < second
            and moment(previous.at) < moment(later.at)
            and (previous.pane, previous.pid, previous.launched_at) != (later.pane, later.pid, later.launched_at))


def exact_delivery(attempt):
    return (attempt.result == 'delivered' and isinstance(attempt.detail, str)
            and attempt.detail.removesuffix(' · resend') in EXACT_DELIVERY)


def trusted_sources(runtime, seat):
    folder = trusted_files.folder(runtime, seat)
    return (post_reads.receipts_path(runtime, seat), *(folder / name for name in
            (trusted_files.READERS, trusted_files.LAUNCHES)))


def _bound_records(folder):
    """Use exact saved launch joins corroborated by unambiguous retained reader ownership."""
    launches = record_owner.events(folder / trusted_files.LAUNCHES)
    readers = {}
    for item in [*record_owner.registry_events(folder), *launches]:
        if item.get('harness'):
            readers.setdefault(item['record'], set()).add(item['harness'])
    joins = {}
    for item in launches:
        at, path, name = moment(item.get('at')), Path(item['record']), item.get('harness')
        if at is not None:
            joins.setdefault(at, set()).add((path, name))
    return {at: (path, name) for at, choices in joins.items() if len(choices) == 1
            for path, name in choices
            if path.is_absolute() and name in NAMES and readers.get(str(path)) == {name}}


def _positive_inputs(reader, path):
    """Index possible envelopes. This is a lookup filter; only the full-input matcher can prove a receipt."""
    found = {}
    for item in reader.inputs(path):
        if item.at is None or item.at.tzinfo is None:
            continue
        if item.kind != 'accepted' and not (
                item.kind == 'consumed' and item.consumed_at is not None and item.consumed_at >= item.at):
            continue
        text = input_receipt.without_brief_head(item.text).lstrip()
        if text.startswith('qd > second delivery of '):
            text = text.partition('\n')[2]
        if match := HEADER.match(text.partition('\n')[0]):
            found.setdefault(match[1], []).append(item)
    return found


class NativeDeferred(Exception):
    """Continue the candidate sweep with another native read in a later slice."""


class Reads:
    """Stamped reusable observations. A new selection checks their sources before consulting them."""

    def __init__(self):
        self.kept = trusted_cache.Kept()
        self.records = set()
        self.retry = {}
        self.native_keys = {}
        # Progress history survives both a lost sweep certificate and eviction of an observation.
        self.native_stamps = {}

    def retain(self, paths):
        self.records = set(paths)
        for path in self.native_keys.keys() - self.records:
            for key in self.native_keys.pop(path):
                self.kept.drop(key)
                self.retry.pop(key, None)

    def stable(self, key, paths, read, *, retained=None):
        try:
            started = trusted_cache.now()
            before = tuple(trusted_cache.link_stamp(path) for path in paths)
            if trusted_cache.certified(before, started) and (value := self.kept.get(key, before)) is not None:
                return value
            result = read()
            after = tuple(trusted_cache.link_stamp(path) for path in paths)
            if self.kept.keep(key, before, after, started, result) and retained is not None:
                retained.append(before)
            if after == before:
                return result
        except READ_ERRORS:
            self.kept.drop(key)
        return None

    def observe_native(self, key, current, progress):
        """Classify an actual read using the same identity and stamps as the native cache."""
        if current is None or current[0] is None:
            progress.native_failed += 1
            progress.selection_unproved = True
            return
        previous = self.native_stamps.get(key)
        if previous is None:
            progress.native_new += 1
        elif previous != current:
            progress.native_changed += 1
        else:
            progress.native_equal += 1
        self.native_stamps[key] = current


class Evidence:
    """One selection's evidence. Recreate under the seat and attempt locks before moving."""

    def __init__(self, runtime, reads):
        self.runtime, self.reads = runtime, reads
        self.seats = {}
        self.inputs = {}
        self.paths = set()

    def receipt(self, seat, message):
        if seat not in self.seats:
            path = post_reads.receipts_path(self.runtime, seat)
            self.seats[seat] = self.reads.stable(path, (path,), lambda: post_reads.read_times(self.runtime, seat)) or {}
        return self.seats[seat].get(message)

    def owned(self, seat, launch_times):
        if seat not in self.inputs:
            _, *paths = trusted_sources(self.runtime, seat)
            owned = self.reads.stable(paths[0], paths, lambda: _bound_records(paths[0].parent)) or {}
            self.inputs[seat] = owned, {}, {}
        owned, mapped, cached = self.inputs[seat]
        sources = {}
        for launched in launch_times:
            if launched not in owned:
                continue
            record, name = owned[launched]
            if record not in mapped:
                try:
                    mapped[record] = record_source(record)
                except READ_ERRORS:
                    mapped[record] = None
            if (path := mapped[record]) is not None:
                self.paths.add(path)
                self.reads.records.add(path)
                sources[path, name] = record
        return tuple(sources.items()), cached

    def native(self, message, since, sources, cached, progress, *, required=None):
        for (path, name), record in sources:
            progress()
            files = (path, Path(str(path) + '-wal'))
            if (path, name) not in cached:
                try:
                    reader = get(name)
                    if not stat.S_ISREG(path.lstat().st_mode):
                        progress.selection_unproved = True
                        continue
                    stamp = record_fingerprint(path)

                    key = path, name
                    self.reads.native_keys.setdefault(path, set()).add(key)
                    if progress.start >= self.reads.retry.get(key, float('inf')):
                        self.reads.retry.pop(key)
                        self.reads.kept.drop(key)

                    def read():
                        if progress.native_reads >= NATIVE_READS:
                            raise NativeDeferred
                        progress.native_reads += 1
                        try:
                            return _positive_inputs(reader, path), True
                        except READ_ERRORS:
                            self.reads.retry[key] = progress.start + NATIVE_RETRY
                            return {}, False

                    before_reads, retained = progress.native_reads, []
                    result = self.reads.stable(key, files, read, retained=retained)
                    observations, parsed = result if result is not None else ({}, False)
                    if progress.native_reads > before_reads:
                        self.reads.observe_native(key, retained[0] if retained and parsed else None, progress)
                    if not parsed:
                        progress.selection_unproved = True
                    cached[path, name] = (reader, stamp, observations or {})
                except NativeDeferred:
                    progress.blocked = True  # a partial native reading cannot certify a sweep
                    progress.selection_unproved = True
                    continue
                except READ_ERRORS:
                    progress.selection_unproved = True
                    cached[path, name] = (None, None, {})
            reader, stamp, observations = cached[path, name]
            inputs = [item for item in observations.get(message.short, ()) if item.at > since]
            if not inputs:
                continue
            try:
                if record_fingerprint(path) != stamp:
                    progress.selection_unproved = True
                    continue
                def match():
                    matches = input_receipt.matcher(reader, path, post.delivered_forms(message), since)
                    return tuple((item.at, item.kind, item.consumed_at) for item in inputs if matches(item))

                key = path, name, message.id, since
                self.reads.native_keys.setdefault(path, set()).add(key)
                matched = self.reads.stable(key, files, match)
                if matched is None:
                    progress.selection_unproved = True
                if matched:
                    if record_fingerprint(path) != stamp:
                        progress.selection_unproved = True
                        continue
                    for at, kind, consumed_at in matched:
                        # Name the exact accepted input without putting a record path or body in the index.
                        witness = repr((message.id, str(record), name, at.isoformat(), kind,
                                        consumed_at.isoformat() if consumed_at else None))
                        proof = Proof('native-input', hashlib.sha256(witness.encode()).hexdigest())
                        if required is None or proof.witness == required:
                            return proof
            except READ_ERRORS:
                progress.selection_unproved = True
                continue
        return None
