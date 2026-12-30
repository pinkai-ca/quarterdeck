"""Per-seat record evidence below a full accounting job's global barriers.

Only committed jobs advance stable observations. A young record stays dirty;
scoped jobs never renew the full-scan deadline or claim global completion.
"""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import stat

from . import accounting_history


RECORD_CLASSES = frozenset(('record', '-wal'))
POST_CLASS = 'post-folder'
# The post's own reading: Threads.scope at an unbounded end, which holds every message any of the seat's verdicts can see.
SCOPE_END = '9999-12-31T23:59:59+00:00'
POST_FOLDERS = ('store', 'imports', 'forwarded', 'addressed')


def records(reading):
    classes = dict(reading.classes)
    return {path: stamp for path, stamp in reading.inputs[0] if classes.get(path) in RECORD_CLASSES}


def globals_of(reading, set_aside=()):
    """Every input but the records, the post folders and the paths set aside (a known seat's own launch files, judged
    seat by seat). The post is no global barrier: each seat's attribution scope (Threads.scope) carries it, seat by
    seat (Partitions.record_scopes)."""
    classes = dict(reading.classes)
    return (tuple((path, stamp) for path, stamp in reading.inputs[0]
                  if classes.get(path) not in RECORD_CLASSES and classes.get(path) != POST_CLASS
                  and path not in set_aside), *reading.inputs[1:])


def post_of(reading):
    """The post folders' stamps in a reading, or None when one is young: a message may still be landing within the
    filesystem's tick, so this reading cannot stand for the post."""
    paths = {path for path, kind in reading.classes if kind == POST_CLASS}
    if paths & set(reading.young):
        return None
    return tuple((path, stamp) for path, stamp in reading.inputs[0] if path in paths)


def post_names(runtime):
    """The message files of the post folders, each with its identity (device, inode) and size. Messages are
    immutable: a file that leaves, or whose identity or size changes under its name, breaks the post's contract
    (post_kept)."""
    names = {}
    for folder in POST_FOLDERS:
        try:
            with os.scandir(Path(runtime) / 'post' / folder) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    names[folder + '/' + entry.name] = (info.st_dev, info.st_ino, info.st_size)
        except FileNotFoundError:
            continue
    return names


def post_kept(before, now):
    """Every message file listed before is still here as it was: under its name, with its identity and its size."""
    return all(now.get(name) == identity for name, identity in before.items())


def global_valid(reading, set_aside=()):
    if reading is None:
        return False
    classes = dict(reading.classes)
    return not {path for path in reading.young
                if classes.get(path) != POST_CLASS and path not in set_aside}.difference(records(reading))


REGISTRIES = ('record-readers.jsonl', 'record-launches.jsonl')


def metadata_seat(path, runtime):
    """The seat whose own launch file this is: runtime/trusted/<seat>/... or runtime/seats/<seat>/..., else None."""
    try:
        parts = Path(path).relative_to(Path(runtime)).parts
    except ValueError:
        return None
    return parts[1] if len(parts) >= 3 and parts[0] in ('trusted', 'seats') else None


def seat_files(reading, runtime, seats):
    """{seat: {path: stamp}} of these seats' own launch files in a reading, and the seats with a young one."""
    files, young = {}, set()
    stamps = dict(reading.inputs[0])
    for path, kind in reading.classes:
        if kind != 'launch-metadata':
            continue
        seat = metadata_seat(path, runtime)
        if seat in seats:
            files.setdefault(seat, {})[path] = stamps.get(path)
            if path in reading.young:
                young.add(seat)
    return files, young


def named_records(path, offset=0):
    """The records a registry names, from ``offset`` on: each line's 'record'. Unreadable lines name nothing."""
    import json
    named = set()
    try:
        with open(path, 'rb') as stream:
            stream.seek(offset)
            data = stream.read()
    except OSError:
        return None
    for line in data.splitlines():
        try:
            record = json.loads(line).get('record')
        except (ValueError, AttributeError):
            continue
        if isinstance(record, str):
            named.add(str(Path(os.path.abspath(record))))
    return named


def prefix_digest(path, size):
    """The digest of a registry's first ``size`` bytes: an append leaves it as it was, a rewrite does not."""
    import hashlib
    try:
        with open(path, 'rb') as stream:
            data = stream.read(size)
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest() if len(data) == size else None


def seat_metadata(reading, runtime, seats):
    """These seats' own launch metadata in a reading: the files of their trusted folders and their homes'
    conversations.owned. A seat's identity is these files, so the retry that re-reads the seat whole reads them too."""
    roots = [Path(runtime) / 'trusted' / seat for seat in seats] + [Path(runtime) / 'seats' / seat for seat in seats]
    return {path for path, kind in reading.classes
            if kind == 'launch-metadata' and any(Path(path).is_relative_to(root) for root in roots)}


def barriers(first, last, set_aside, young, own_changes):
    """Which global barriers moved between two readings, as classes: the class of each changed or young path (post
    folder, launch metadata, settings), the declarations, the ship's settings, the reader hashes, the epoch, the
    ledger's identity, and other writers' ledger rows. Never a path or a seat."""
    classes = dict(first.classes) | dict(last.classes)
    found = {classes.get(path, 'launch-metadata') + '-young' for path in young}
    files = [dict(globals_without(reading, set_aside)[0]) for reading in (first, last)]
    found.update(classes.get(path, 'launch-metadata') for path in files[0].keys() | files[1].keys()
                 if files[0].get(path) != files[1].get(path))
    for index, name in ((1, 'declarations'), (2, 'settings'), (3, 'hashes'), (4, 'epoch')):
        if first.inputs[index] != last.inputs[index]:
            found.add(name)
    if first.sql[:2] != last.sql[:2] or first.sql[3:] != last.sql[3:]:
        found.add('ledger-identity')
    elif written(last) - written(first) != own_changes:
        found.add('other-writers')
    return sorted(found)


def globals_without(reading, paths):
    classes = dict(reading.classes)
    return (tuple((path, stamp) for path, stamp in reading.inputs[0]
                  if classes.get(path) not in RECORD_CLASSES and classes.get(path) != POST_CLASS
                  and path not in paths), *reading.inputs[1:])


def written(reading):
    """The ledger rows a reading saw written, less those of duties proven to touch no table the accounting job reads
    (Service.NON_ACCOUNTING_DUTIES): what the other-writers barrier compares."""
    return reading.sql[2] - getattr(reading, 'foreign', 0)


def global_equal(before, after, own=0, set_aside=()):
    return (global_valid(before, set_aside) and global_valid(after, set_aside)
            and globals_of(before, set_aside) == globals_of(after, set_aside)
            and before.sql[:2] == after.sql[:2] and before.sql[3:] == after.sql[3:]
            and written(after) - written(before) == own)


def no_checkpoint(db, record):
    """Only a new checkpoint can prove that this retry completed the newly joined source."""
    try:
        return db.execute('SELECT 1 FROM record_accounting WHERE record=?', (record,)).fetchone() is None
    except sqlite3.Error:
        return False


def completed_join(book, seat, child, joined, at):
    """Require the committed absence notice and the new launch and complete read. No source I/O here."""
    from .ledger import GONE_EVIDENCE
    try:
        launch = datetime.fromisoformat(at)
        if launch.tzinfo is None:
            return False
        db = book.db
        return (db.execute('SELECT seat,evidence FROM records WHERE record=?', (child,)).fetchone()
                == (seat, GONE_EVIDENCE)
                and db.execute('SELECT seat,at FROM record_launches WHERE record=? LIMIT 2', (joined,)).fetchall()
                == [(seat, launch.astimezone(timezone.utc).isoformat())]
                and db.execute('SELECT 1 FROM record_accounting WHERE record=?', (joined,)).fetchone() is not None
                and db.execute('SELECT 1 FROM records WHERE record=?', (joined,)).fetchone() is None
                and not book.has_unread_span(Path(child)) and not book.has_unread_span(Path(joined)))
    except (sqlite3.Error, ValueError, TypeError, OverflowError, AttributeError):
        return False


def settled_directory(parent, child, joined, nearby, rows, marks):
    """The same directory changed during the full job and settled before the retry.

    The joined file and its WAL are the only new observations here. A second incident,
    stale listing or shared claim in this directory needs the ordinary full job.
    """
    start, end, before, after = rows
    directory = start.get(parent)
    if (not directory or not stat.S_ISDIR(directory[2]) or not after.get(parent)
            or directory[:3] != after[parent][:3] or directory == end.get(parent)
            or end.get(parent) != before.get(parent) or before.get(parent) != after[parent]):
        return False
    added = {joined, joined + '-wal'}
    if (not after.get(joined) or not stat.S_ISREG(after[joined][2])
            or any(key in start or key in end for key in added)
            or any(child not in row or row[child] is not None for row in rows)
            or any(key not in after or after[key] is not None for key in (child + '-wal', joined + '-wal'))):
        return False
    for key in nearby:
        if not any(key in row for row in rows):
            # A historical logical name may be watched at its stable retained location.
            continue
        if key not in marks or key not in after or marks[key] != after[key]:
            return False
        if key not in added and any(key not in row or row[key] != after[key] for row in rows):
            return False
    return True


class Partitions:
    def __init__(self):
        self.baseline = None
        self.sources, self.joins = {}, {}
        self.raw = frozenset()
        self.marks, self.listed, self.owners = {}, {}, {}
        self.retained = {}  # physical keys proved at the stitch, separate from the inventory and ledger
        self.seats, self.dirty = set(), set()
        self.duplicate = False
        self.read = set()  # the seats the current job read whole: those its collect did not skip
        self.due = 0.0
        self.pending = None  # a full job some seats moved under, waiting for its retries (stitch)
        self.unrouted = set()
        self.claim_counts = {}
        self.refusal = []  # the barrier classes that refused the last stitch: classes only, never a path or seat
        self.refusal_counts = {}
        # The post, seat by seat: each seat's attribution scope (Threads.scope at SCOPE_END) as its last whole read
        # used it, the seats whose scope has moved since, the post folders' stamps every seat's scope was last
        # compared at, and the message files then present.
        self.certified, self.dirty_seats = {}, set()
        self.post_seen, self.post_names, self.post_due = None, None, False
        # Each known seat's own launch files, seat by seat: their stamps at the reading its last whole read began
        # from (None when one was young there), and the records each registry then named.
        self.runtime, self.meta_seen, self.meta_named = None, {}, {}
        self.meta_prefix = {}  # each registry's first certified-size bytes, as a digest: an append keeps it
        # The ownership a scoped job's configure replaced (None for a full job), so that a reset scoped job can refuse
        # a claim that its own inventory lost or made ambiguous; and whether the last finish kept the baseline across
        # an ordinary scoped reset (keep_after_reset), for the gate's decision alone.
        self.listed_prior = None
        self.kept_reset = False

    def reject(self, *, keep_pending=False):
        self.refusal_counts = {}
        self.kept_reset = False
        self.baseline = None
        self.marks.clear()
        self.retained = {}
        self.dirty.clear()
        self.certified, self.dirty_seats = {}, set()
        self.post_seen, self.post_names = None, None
        self.meta_seen, self.meta_named, self.meta_prefix = {}, {}, {}
        if not keep_pending:
            self.pending = None

    def set_aside(self, *readings):
        """The known seats' own launch files in these readings: no global barrier, judged seat by seat instead."""
        if self.runtime is None:
            return frozenset()
        return frozenset(path for reading in readings if reading is not None
                         for files in seat_files(reading, self.runtime, self.seats)[0].values() for path in files)

    def record_meta(self, before, read):
        """The seats a committed job read whole are certified at their launch files' stamps in ``before``, the
        reading the job began from; a seat with a young launch file there is certified at none (read again)."""
        if self.runtime is None:
            return
        files, young = seat_files(before, self.runtime, set(read))
        for seat in read:
            self.meta_seen[seat] = None if seat in young else dict(files.get(seat, {}))
            for path in files.get(seat, {}):
                if Path(path).name in REGISTRIES:
                    self.meta_named[path] = named_records(path) or set()
                    stamp = files[seat][path]
                    self.meta_prefix[path] = prefix_digest(path, stamp[3]) if stamp is not None else None

    def meta_dirty(self, reading):
        """The seats whose own launch files moved since their last whole read, and the owners of every record a moved
        registry names: its new lines after the old size under the same file, or, rewritten or shrunk, every record
        it names now and named then. None when a record so named has an owner the partitions do not know."""
        if self.runtime is None:
            return set(self.seats)
        files, dirty = seat_files(reading, self.runtime, self.seats)
        dirty = set(dirty)
        for seat in self.seats:
            seen, now = self.meta_seen.get(seat), files.get(seat, {})
            if seen is None:
                dirty.add(seat)
                continue
            if now == seen:
                continue
            dirty.add(seat)
            for path in seen.keys() | now.keys():
                if Path(path).name not in REGISTRIES or seen.get(path) == now.get(path):
                    continue
                old, new = seen.get(path), now.get(path)
                if (old is not None and new is not None and old[:2] == new[:2] and new[3] >= old[3]
                        and self.meta_prefix.get(path) is not None
                        and prefix_digest(path, old[3]) == self.meta_prefix[path]):
                    named = named_records(path, old[3])  # an append: what follows the old size is all that moved
                else:
                    named = (named_records(path) or set()) | self.meta_named.get(path, set())
                if named is None:
                    return None
                for record in named:
                    owners = self.record_owners(record)
                    if not owners <= self.seats:
                        self.unrouted = {record}
                        return None
                    dirty |= owners
        return dirty

    def record_scopes(self, before, scopes, read, runtime):
        """A committed job's post, seat by seat. ``scopes`` are the attribution scopes of every seat at the job's own
        post (its child's Threads, built after ``before``): the seats it read whole are certified at theirs, and every
        seat whose scope differs from its certified one is dirty, to be read by a scoped job. The post is then
        compared up to ``before``'s stamps, unless a post folder was young there. A message file that has left
        breaks the post's contract: False, and nothing is certified."""
        if scopes is None or runtime is None:
            return False
        names = post_names(runtime)
        if self.post_names is not None and not post_kept(self.post_names, names):
            return False
        for seat in read:
            self.certified[seat] = scopes.get(seat)
        self.dirty_seats = {seat for seat in self.seats
                            if self.certified.get(seat) is None or scopes.get(seat) != self.certified[seat]}
        self.post_seen, self.post_names = post_of(before), names
        return True

    def hold_full(self, before, after, own, moved, runtime, scopes=None):
        """A full job found these seats moved: what it read whole of every other seat waits for their retries, which
        read the moved seats whole once. Nothing is certified until they have."""
        self.reject()
        if before is None or after is None:
            return
        kept = set(self.seats) - set(moved)
        self.pending = dict(runtime=runtime, readings=[(before, after, kept, own, True)], discarded=0,
                            scopes=[scopes], post_names=post_names(runtime), owners=[self.owners],
                            sources=self.sources, retry=set(moved), reset=False,
                            inventory=set(self.sources), raw=[self.raw], duplicate=self.duplicate)

    def discard_retry(self, own):
        """A retry that was itself reset: it certifies nothing, but its own ledger writes are the job's, not another
        writer's, so the stitch counts them once."""
        self.reject(keep_pending=True)
        if self.pending is not None:
            self.pending['discarded'] += own
            self.pending['reset'] = True

    def add_retry(self, before, after, scope, own, scopes=None):
        """A retry of moved seats read them whole: its readings certify those seats' records. A seat its read failed
        for was not read whole: the retry certifies nothing of it, and its records go dirty at the stitch."""
        if self.pending is not None and before is not None and after is not None:
            self.pending['duplicate'] |= self.duplicate
            if set(scope) != self.read:
                self.pending['partial'] = True
            self.pending['readings'].append((before, after, set(scope) & self.read, own, False))
            self.pending['scopes'].append(scopes)
            self.pending['owners'].append(self.owners)
            self.pending['raw'].append(self.raw)
            self.pending['inventory'].update(self.sources)

    def retained_owners(self, pairs, indices, historical=None):
        """Bind a retained file and its WAL together. No direct or historical claim may contradict the
        current logical owner. An entirely unlisted record keeps the ordinary full-job rule."""
        result = {}
        for source, path in pairs:
            names = self.listed.get(source, frozenset())
            keys = (source, source + '-wal', path, path + '-wal')
            if any(not index.get(key, frozenset()) <= names for index in indices for key in keys):
                return None
            if not names:
                continue
            if len(names) != 1:
                return None
            if not names <= self.seats:
                if ((historical or {}).get(path) != names or path in self.owners
                        or path + '-wal' in self.owners or source + '-wal' in self.listed):
                    return None
            for key in (path, path + '-wal'):
                if key in result and result[key] != names:
                    return None
                result[key] = names
        return result

    def same_reader(self, pending, keys, seat, joined):
        """Every logical sibling needs the same sole reader throughout, including its WAL claim.
        A duplicate, ledger-only source, dropped listing or direct WAL alias cannot lend that proof."""
        old, new = pending['owners']
        direct = keys.intersection(self.sources)
        aliases = {key + '-wal' for key in direct}
        if direct & aliases or keys != direct | aliases:
            return False
        for key in direct:
            source = self.sources[key]
            if not source or source[0] != seat:
                return False
            if key != joined and pending['sources'].get(key) != source:
                return False
            for path in (key, key + '-wal'):
                if new.get(path) != {seat} or old.get(path) != (None if key == joined else {seat}):
                    return False
        return True

    def covered_absences(self, pending, parents, marks, book):
        """Only a single complete retry can re-date a known absence. Never route a directory."""
        if (book is None or pending['reset'] or pending.get('partial') or len(pending['readings']) != 2
                or any(not scopes or any(scopes.get(s) is None for s in self.seats)
                       for scopes in pending['scopes'])):
            return
        full, retry = pending['readings']
        if retry[2] != pending['retry'] or (full[2] | retry[2]) != self.seats:
            return
        span = (*full[:2], *retry[:2])
        rows = [records(r) for r in span]
        old, new = pending['owners']
        watches = defaultdict(set)
        for r in span:
            for parent, child in r.absences:
                watches[parent].add(child)
        # Group the actual keys once. An unrelated seat can still owe a changed record elsewhere.
        nearby = defaultdict(set)
        for key in set().union(old, new, *rows):
            directory = os.path.dirname(key)
            if directory in parents:
                nearby[directory].add(key)
        for parent in parents:
            if (len(watches[parent]) != 1 or parent in old or parent in new
                    or parent in retry[0].young or parent in retry[1].young):
                continue
            child, = watches[parent]
            if any((parent, child) not in r.absences for r in span):
                continue
            source = pending['sources'].get(child)
            if not source or source != self.sources.get(child):
                continue
            seat, reader = source
            if seat not in retry[2] or seat not in self.joins:
                continue
            joined, at = self.joins[seat]
            if joined not in nearby[parent] or self.sources.get(joined) != (seat, reader):
                continue
            if not self.same_reader(pending, nearby[parent], seat, joined):
                continue
            if not settled_directory(parent, child, joined, nearby[parent], rows, marks):
                continue
            if completed_join(book, seat, child, joined, at):
                yield parent

    def refuse_records(self, counts, losses):
        """Only an existing refusal publishes history losses. They never enter the decision."""
        self.reject()
        self.refusal = ['record-owner']
        self.refusal_counts = dict(sorted({**counts, **losses}.items()))
        return False

    def stitch(self, now, backstop, *, book=None):
        """The full job's continuation has emptied: every seat was read whole once, by the full job or by a retry.
        Each record is marked only where its readings in the job that read it are equal and settled; every other
        record goes dirty. The global barriers must hold across the whole span, with every job's own ledger changes
        counted, or nothing is certified and the next job is full. The backstop runs from the stitch, as a completed
        full job's runs from its end: a span longer than the backstop still gives a certificate that holds."""
        pending, self.pending = self.pending, None
        self.refusal = []
        self.refusal_counts = {}
        if pending is None:
            return False
        readings = pending['readings']
        first, last = readings[0][0], readings[-1][1]
        # The global barriers hold across the whole span: the post folder, settings, the declarations, every other
        # seat's launch metadata and every other writer's ledger rows. A moved seat's own launch metadata (its
        # identity, which moved) is judged instead by the retry that re-read it: equal and settled within that retry.
        moved = set().union(*(seats for _, _, seats, _, full in readings if not full))
        runtime = pending['runtime']
        own = seat_metadata(first, runtime, moved) | seat_metadata(last, runtime, moved) | self.set_aside(first, last)
        posts = {path for reading in (first, last) for path, kind in reading.classes if kind == POST_CLASS}
        young = (set(first.young) | set(last.young)) - set(records(first)) - set(records(last)) - own - posts
        own_changes = sum(reading[3] for reading in readings) + pending.get('discarded', 0)
        refusal = barriers(first, last, own, young, own_changes)
        if refusal:
            self.reject()
            self.refusal = refusal
            return False
        for before, after, seats, _, full in readings:
            if full:
                continue
            theirs = seat_metadata(before, runtime, seats) | seat_metadata(after, runtime, seats)
            stamps_before, stamps_after = dict(before.inputs[0]), dict(after.inputs[0])
            if any(stamps_before.get(path) != stamps_after.get(path) or path in before.young or path in after.young
                   for path in theirs):
                self.reject()  # a retried seat's identity moved again within its own retry: nothing certified
                self.refusal = ['retried-seat-moved']
                return False
        # Retirement between jobs is covered by a settled retry. A return to the original, or a move
        # within the retry, cannot use that proof. Include owners from before scoped replacement too.
        historical, losses = accounting_history.stable(self, pending)
        retained = self.retained_owners(last.retained, pending['owners'], historical)
        locations = [r.retained for before, after, *_ in readings for r in (before, after)]
        causes = Counter()
        if retained is None:
            causes['binding-conflict'] = 1
        if any(not a <= b for a, b in zip(locations, locations[1:])):
            causes['binding-lost'] = 1
        if any(before.retained != after.retained for before, after, *_ in readings[1:]):
            causes['retry-rebound'] = 1
        if causes:
            return self.refuse_records(causes, losses)
        self.retained = retained
        marks, observed = {}, set()
        for (before, after, seats, _, full), index in zip(readings, pending['owners']):
            old, current = records(before), records(after)
            observed.update(old.keys() | current.keys())
            # A physical key might already have been watched independently of its new logical name.
            unbound = {key for source, path in last.retained
                       if (source, path) not in before.retained or index.get(source) != self.owners.get(source)
                       for key in (path, path + '-wal')}
            for path, stamp in current.items():
                if path in unbound:
                    continue
                owners = self.record_owners(path)
                # A record is the job's to certify that read every one of its owners; one no seat lists is the full
                # job's, which read the whole inventory and the ledger.
                if not (owners <= seats if owners else full):
                    continue
                if (path in old and old[path] == stamp
                        and path not in before.young and path not in after.young):
                    marks[path] = stamp
        current = records(last)
        young = set(last.young)
        dirty = {path for path in observed if path not in current or path not in marks
                 or current[path] != marks[path] or path in young}
        parents = {parent for before, after, *_ in readings for r in (before, after)
                   for parent, _ in r.absences}
        if dirty & parents:
            for parent in self.covered_absences(pending, dirty & parents, marks, book):
                marks[parent] = current[parent]
                dirty.remove(parent)
        # Do not contribute historical marks to a directory proof. Never mark a directory.
        if historical is None:
            causes['claim-changed'] = 1
        else:
            for path in historical.keys() - parents:
                marks[path] = current[path]
                dirty.discard(path)
        if any(self.dirty_owner(path) is None for path in dirty) or causes:
            # Routing stops at one failure. Classify the entire set independently of that order.
            for path in dirty:
                owners = self.record_owners(path)
                if not owners:
                    causes['dirty-parent' if path in parents else 'dirty-unlisted'] += 1
                elif not owners <= self.seats:
                    causes['dirty-outside'] += 1
                elif len(owners) > 1:
                    causes['dirty-split'] += 1
            self.unrouted = dirty
            retired = {name: proof for name, proof in first.retired.items()
                       if all(r.retired.get(name) == proof for a, b, *_ in readings for r in (a, b))}
            mixed, unknown = set(), set()
            for before, after, *_ in readings:
                mixed.update(before.mixed, after.mixed)
                unknown.update(before.unknown, after.unknown)
            self.claim_counts = accounting_history.split(self, dirty - parents, retired, last.retained, mixed, unknown)
            return self.refuse_records(causes, losses)
        # The post, seat by seat: each seat is certified at the scope its own reading's child used, and the newest
        # child's scopes say which seats the post has moved since. The certificate's post stands only at the stamps
        # those digests were taken after; a later message keeps the post due (choose) until a job covers it.
        certified = {}
        for (_, _, seats, _, _), scopes in zip(readings, pending['scopes']):
            for seat in seats:
                certified[seat] = scopes.get(seat) if scopes else None
        self.certified, self.post_names = certified, pending['post_names']
        self.meta_seen, self.meta_named, self.meta_prefix = {}, {}, {}
        for before, _, seats, _, _ in readings:
            self.record_meta(before, seats)
        if not self.record_scopes(readings[-1][0], pending['scopes'][-1], set(), runtime):
            self.reject()
            self.refusal = ['post-unscoped' if pending['scopes'][-1] is None else 'post-removed']
            return False
        self.marks = {path: stamp for path, stamp in marks.items() if path in current}
        self.dirty = dirty
        self.baseline = last
        self.due = now + backstop
        return True

    def configure(self, service, inventory, scope):
        self.runtime = getattr(service, 'runtime', None)
        self.refusal_counts = {}
        self.unrouted = set()
        self.claim_counts = {}
        owners = defaultdict(set)
        self.sources, self.joins = {}, {}
        parents = set()
        if scope is not None and self.pending:
            parents = {parent for parent, _ in self.pending['readings'][0][0].absences}
        for item in inventory:
            name = item['name']
            for path, *detail in item['sources']:
                key = str(Path(os.path.abspath(path)))
                owners[key].add(name)
                # A turn row or a WAL alias cannot prove that this inventory actually read a source.
                usable = (key == path and key not in self.sources and len(detail) == 3
                          and detail[0] and detail[1] is None and detail[2] is False)
                self.sources[key] = (name, detail[0]) if usable else None
            joined = item.get('record')
            if (parents and joined and item.get('launch') and os.path.dirname(joined) in parents
                    and joined not in self.pending['owners'][0]
                    and no_checkpoint(service.ledger.db, joined)):
                self.joins[name] = (joined, item['launch'].get('at'))
        db = service.ledger.db
        rows = list(accounting_history.turns(db)) if scope is None or self.pending else None
        claims = rows if rows is not None else db.execute('SELECT DISTINCT record,seat FROM turns')
        for path, seat, *_ in claims:
            owners[str(Path(os.path.abspath(path)))].add(seat)
        listed = {path: frozenset(names) for path, names in owners.items()}
        self.read = {item['name'] for item in inventory}
        self.duplicate = len(self.read) != len(inventory)
        self.listed_prior = None if scope is None else dict(self.listed)
        if scope is None:
            self.retained = {}
            self.listed = listed
            self.seats = {item['name'] for item in inventory}
            self.pending = None  # a new full job: an earlier one's stitch is no longer its to complete
        else:
            # A scoped job read only the inventory of the scoped seats it collected: it replaces their own entries, and
            # keeps every other seat's as it stands, a scoped seat whose read failed included. An owner it did not read
            # is never removed, so a record another seat also lists stays ambiguous, and a change to it still calls
            # for the full job.
            scoped = set(scope) & self.read
            merged = {path: names - scoped for path, names in self.listed.items()}
            for path, names in listed.items():
                merged[path] = merged.get(path, frozenset()) | names
            self.listed = {path: names for path, names in merged.items() if names}
        # A WAL key can itself have a direct claim. Only a listed record may lend its owner to an alias.
        self.owners = self.listed.copy()
        for path, names in self.listed.items():
            self.owners[path + '-wal'] = self.owners.get(path + '-wal', frozenset()) | names
        self.raw = accounting_history.outside(rows or (), service.runtime, self.seats)
        if self.retained and self.retained_owners(self.baseline.retained, [self.owners], self.retained) != self.retained:
            self.reject()  # confirm must replan if the scoped inventory invalidated the binding

    def refresh_dirty(self, reading):
        current = records(reading)
        self.dirty.update(path for path in current.keys() | self.marks.keys()
                          if path not in current or path not in self.marks
                          or current[path] != self.marks[path] or path in reading.young)
        return current

    def record_owners(self, path):
        return self.retained.get(path, self.owners.get(path, frozenset()))

    def dirty_owner(self, path):
        owners = self.record_owners(path)
        return next(iter(owners)) if len(owners) == 1 and owners <= self.seats else None

    def claims_kept(self):
        """Every claim the scoped job's configure replaced is kept: none lost, none made ambiguous. A new claim by one
        seat is no loss. False where there is no replaced listing to compare (a full job)."""
        if self.listed_prior is None:
            return False
        for path in self.listed_prior.keys() | self.listed.keys():
            was, now = self.listed_prior.get(path, frozenset()), self.listed.get(path, frozenset())
            if was != now and (not was <= now or len(now) != 1):
                return False
        return True

    def keep_after_reset(self, before, after, own, scope, runtime):
        """An ordinary scoped job reset by a scoped seat's identity keeps the certified baseline only on the whole
        proof: a baseline to keep; every global input unchanged, with the ledger moved by exactly this job's own
        committed slices (counted once) and no other write; retained ownership unchanged; no claim lost or made
        ambiguous; every changed record with a proven owner; and every message file of the certified post still
        there as it was. Else it rejects, as any other unproved finish does.

        Nothing of the interrupted job is certified: every scoped seat stays dirty, whether or not its read
        succeeded, its certified scope is dropped and its marks are kept as they were, and no post, scope or launch
        file evidence is recorded, so the next job compares them afresh. A changed record joins dirty, routed to its
        owner. The backstop is not renewed."""
        if (self.baseline is None or not global_equal(before, after, own, set_aside=self.set_aside(before, after))
                or self.retained and before.retained != after.retained or not self.claims_kept()):
            self.reject()
            return
        old, current = records(before), records(after)
        young = set(before.young) | set(after.young)
        stale = {path for path in old.keys() | current.keys()
                 if path not in old or path not in current or old[path] != current[path] or path in young}
        if any(self.dirty_owner(path) is None for path in stale):
            self.unrouted = stale
            self.reject()
            return
        if self.post_names is not None and (runtime is None or not post_kept(self.post_names, post_names(runtime))):
            self.reject()  # a message file left or changed: the post's contract is broken, nothing is kept
            return
        self.dirty.update(stale)
        self.dirty_seats |= set(scope)
        for seat in scope:
            self.certified.pop(seat, None)
        self.baseline = after
        self.kept_reset = True

    def choose(self, reading, now, *, catching_up=False):
        """None means full, an empty set waits, otherwise these seats are dirty."""
        self.unrouted = set()
        if self.baseline is None or catching_up or now >= self.due:
            return None
        if not global_equal(self.baseline, reading, set_aside=self.set_aside(self.baseline, reading)):
            return None
        if self.retained and reading.retained != self.baseline.retained:
            return None
        self.refresh_dirty(reading)
        selected = set()
        for path in self.dirty:
            owner = self.dirty_owner(path)
            if owner is None:
                self.unrouted = self.dirty.copy()
                return None  # ambiguous, retired or unknown ownership is a full-job barrier
            selected.add(owner)
        if not self.dirty_seats <= self.seats:
            return None
        selected |= self.dirty_seats
        moved = self.meta_dirty(reading)  # the seats whose own launch files moved, and whom their registries reach
        if moved is None:
            return None
        selected |= moved  # the seats whose attribution scope the post has moved
        # The post has changed since the stamps every seat's scope was last compared at, or could not be read: a job
        # must take the seats' scopes again before anything stands on this post. With nothing else to read, that job
        # reads no seat (Gate.allowed).
        self.post_due = self.post_seen is None or post_of(reading) != self.post_seen
        return selected

    def finish(self, before, after, own, now, backstop, *, scope, full, committed, retry, scopes=None, runtime=None,
               reset=False):
        """``reset``: an ordinary scoped job reset by a scoped seat's identity (not a retry, no held full job, no
        catch-up): its baseline is kept only on the whole proof of keep_after_reset."""
        self.kept_reset = False
        if reset and not committed and not retry and not full and scope is not None and self.pending is None:
            self.keep_after_reset(before, after, own, scope, runtime)
            return
        if (not committed or retry or not global_equal(before, after, own, set_aside=self.set_aside(before, after))
                or scope is None and not full
                or self.retained and before.retained != after.retained):
            self.reject()
            return
        old, current = records(before), records(after)
        young = set(before.young) | set(after.young)
        stale = {path for path in old.keys() | current.keys()
                 if path not in old or path not in current or old[path] != current[path] or path in young}
        # Keep the committed partitions only when every stale path, including a vanished path, has a proven
        # owner to replay with its whole attribution history.
        if any(self.dirty_owner(path) is None for path in stale):
            self.unrouted = stale
            self.reject()
            return
        if scope is not None:
            scope = set(scope) & self.read  # a scoped seat whose read failed is outside the job: nothing of it is marked
        else:
            # A full job's child built its post afresh: every seat it read is certified at it, and no earlier post
            # listing is its to compare.
            self.certified, self.post_names = {}, None
        if not self.record_scopes(before, scopes, self.read if scope is None else scope, runtime):
            self.reject()
            return
        if scope is None:
            self.meta_seen, self.meta_named, self.meta_prefix = {}, {}, {}
        self.record_meta(before, self.read if scope is None else scope)
        if scope is None:
            self.marks.clear()
            self.dirty = stale
            self.due = now + backstop
        else:
            self.dirty.update(stale)
            # An owner replayed while its path was absent in both observations has settled that absence.
            for path in self.dirty - old.keys() - current.keys():
                if self.dirty_owner(path) in scope:
                    self.marks.pop(path, None)
                    self.dirty.remove(path)
        for path, stamp in current.items():
            if scope is not None:
                owners = self.record_owners(path)
                if not owners or not owners <= scope:
                    continue
            if path not in stale:
                self.marks[path] = stamp
                self.dirty.discard(path)
        self.baseline = after
