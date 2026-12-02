"""Finished delivery evidence, moved unchanged out of the service's working folders.

Retired attempts remain in Attempts.all through immutable batch metadata. Original
files are retained verbatim; named readers resolve either location. A batch index
is published before its first rename, so process interruption preserves history.
Power-loss persistence is left to the operating system; retirement forces no sync.
"""

from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
import json
import hashlib
from pathlib import Path
import secrets
import stat
import time

from . import trusted_files
from . import durable, post_dir, ship_locks
from .ship import ShipError

# These are finished outcomes, not a pending input or an unresolved receipt.
FINISHED = frozenset({'delivered', 'watch', 'launch', 'withheld', 'cancelled', 'abandoned',
                      'not-in-closed-record', 'unacted'})
SETTLED = frozenset({'delivered', 'watch'})
JOURNALS = frozenset({'delivered', 'cancelled', 'abandoned', 'unacted'})
BATCH = 1000
SECONDS = 1.0
HEARTBEAT = 0.1
INTERVAL = 300.0
NEGATIVE_RECHECK = 60.0
NEGATIVE_REASONS = ('unfinished', 'missing_message', 'open_message', 'unsettled_latest',
                    'unfinished_sibling', 'current_launch', 'journal_blocked', 'service_boundary')
STALLED_AFTER = 300.0
STATUS = 'retirement-status.json'
PHASES = frozenset({'start', 'recovery', 'ledger catch-up', 'attempts read', 'store read', 'eligibility',
                    'seat selection', 'journals read', 'batch', 'moves'})


def retired(path: Path, runtime: Path) -> Path:
    """The retained location of one original attempt or pending journal citation."""
    relative = path.relative_to(runtime / 'post')
    if (relative.parts[0] not in ('attempts', 'pending') or '..' in relative.parts
            or len(relative.parts) != (2 if relative.parts[0] == 'attempts' else 3)):
        raise ShipError('not a delivery evidence path')
    return runtime / 'post' / 'retired' / relative


def resolve(path: Path, runtime: Path) -> Path:
    """Prefer an original still in place; do not enumerate historical folders."""
    return path if path.exists() else retired(path, runtime)


def row(attempt):
    return {key: value for key, value in asdict(attempt).items() if key != 'path'}


def _folders(paths):
    """Create the batch's archive layout without forcing it to storage."""
    for path in paths:
        post_dir.ensure_directory(path)


def _replace_file(path: Path, text: str):
    """Publish a whole index or completion record, without a storage sync."""
    post_dir.replace_bytes(path, text.encode('utf-8'))


def move(source: Path, destination: Path) -> bool:
    """Rename one whole file on the same filesystem, without a storage sync."""
    try:
        if not post_dir.exists(source):
            return False
    except FileNotFoundError:
        return False
    try:
        if post_dir.exists(destination):
            raise ShipError('retired delivery destination already exists; both files retained')
    except FileNotFoundError:
        pass
    try:
        post_dir.rename(source, destination)
    except ShipError as error:
        if 'already exists' in str(error):
            raise ShipError('retired delivery destination already exists; both files retained') from error
        raise
    return True


def _files(runtime, data):
    seat = data['seat']
    for name, digest in data['journals'].items():
        yield runtime / 'post' / 'pending' / seat / name, digest
    for name in data['attempts']:
        yield runtime / 'post' / 'attempts' / name, None


def _resume(service, path, data, progress, counts):
    """Replay a prepublished batch; a done marker follows its whole-file moves."""
    runtime = service.runtime
    moved = getattr(progress, 'moved_attempts', None)
    progress.phase = 'moves'
    for source, digest in _files(runtime, data):
        progress()
        destination = retired(source, runtime)
        if post_dir.exists(source):
            if digest is not None:
                if hashlib.sha256(post_dir.read_bytes(source)).hexdigest() != digest:
                    raise ShipError('retirement journal changed; original retained')
            else:
                if json.loads(post_dir.read_text(source)) != data['attempts'][source.name]:
                    raise ShipError('retirement attempt changed; original retained')
            if move(source, destination):
                counts['journals' if digest is not None else 'attempts'] += 1
                if digest is None and moved is not None:
                    moved.add(source.name)
                    progress.negatives.entries.pop(source.name, None)
        elif not post_dir.exists(destination):
            raise ShipError('retirement evidence missing; batch remains unfinished')
    done = runtime / 'post' / 'retired' / 'completed' / path.name
    if not post_dir.exists(done):
        _replace_file(done, json.dumps(dict(format=1, batch=path.name)) + '\n')
    return counts


def _watch_candidates(folder, attempts, archive, progress):
    """Read the whole generation before removing a member of any printed batch."""
    from . import inbox_watch

    generation = folder.name
    candidates, held_batches = [], set()
    for path in post_dir.json_paths(folder):
        progress()
        evidence = inbox_watch._read_evidence(path)
        if not isinstance(evidence, dict):
            continue
        proof = evidence.get('print')
        if proof is not None and not inbox_watch.valid_print(proof, generation):
            continue
        attempt = attempts.get(path.name)
        if (attempt is not None and (path.name in progress.moved_attempts or attempt.path.parent == archive)
                and attempt.result in FINISHED
                and evidence == inbox_watch._evidence(attempt, generation, proof)):
            candidates.append((path, attempt, proof))
        elif proof is not None:
            held_batches.add(proof['batch'])
    return [(path, attempt) for path, attempt, proof in candidates
            if proof is None or proof['batch'] not in held_batches]


def _prune_watch_evidence(service, counts, progress, limit, *, records=None):
    """Use the mover's locked inventory or take a fresh one under the same lock."""
    from . import inbox_watch

    root = service.runtime / 'post' / 'watch-evidence'
    try:
        generations = sorted(name for name, mode in post_dir.list_children(root)
                             if stat.S_ISDIR(mode) and inbox_watch._hex(name, 32))
    except (OSError, ShipError):
        return counts
    if not generations or limit <= 0:
        return counts
    cursor = bisect_right(generations, getattr(service, 'post_watch_evidence_cursor', '')) % len(generations)
    if len(generations) > BATCH:
        progress.watch_pending = cursor + BATCH < len(generations)
        generations = generations[cursor:cursor + BATCH]
    else:
        generations = generations[cursor:] + generations[:cursor]
    archive = root.parent / 'retired' / 'attempts'
    phase = progress.phase
    try:
        with service.attempts._locked() if records is None else nullcontext():
            if records is None:
                records = progress.read('attempts read', service.attempts.all, progress=progress)
            attempts = {a.path.name: a for a in records}
            for generation in generations:
                progress()
                service.post_watch_evidence_cursor = generation
                folder = root / generation
                try:
                    candidates = progress.read('watch evidence', _watch_candidates, folder, attempts, archive, progress)
                except (OSError, ShipError, ValueError, RecursionError):
                    continue  # partial evidence cannot rule out a shared batch
                for path, attempt in candidates:
                    progress()
                    if counts.get('watch_evidence', 0) >= limit:
                        raise SliceEnded()
                    try:
                        # An index precedes the rename. Confirm earlier moves
                        # against the named archived original and its contents.
                        if (path.name not in progress.moved_attempts
                                and json.loads(post_dir.read_text(attempt.path)) != row(attempt)):
                            continue
                        post_dir.remove(path)
                    except (OSError, ShipError, ValueError, RecursionError):
                        continue
                    counts['watch_evidence'] = counts.get('watch_evidence', 0) + 1
                try:
                    post_dir.remove_empty_directory(folder)
                except (OSError, ShipError):
                    pass  # missing or shared generation, including non-companion files
    except SliceEnded:
        progress.watch_pending = True
    finally:
        progress.phase = phase
    return counts


def _recover(service, progress, counts, limit):
    """Finish one published intent before authorizing another batch."""
    from . import lifecycle, post
    root = service.runtime / 'post' / 'retired'
    for path in post_dir.json_paths(root / 'index'):
        progress()
        if post_dir.exists(root / 'completed' / path.name):
            continue
        try:
            data = json.loads(post_dir.read_text(path))
        except FileNotFoundError:
            if not post_dir.gone(path):
                raise
            continue
        if 'seat' not in data:
            continue  # older immutable metadata without a batch intent
        name = data['seat']
        if Path(name).name != name or name in ('.', '..'):
            raise ShipError('retirement batch seat invalid; originals retained')
        try:
            with lifecycle.claim(service.runtime, name), post.admission(service.runtime, name), service.attempts._locked():
                records = progress.read('attempts read', service.attempts.all, progress=progress)
                messages = _settled(service.store, records, progress)
                if any(message not in messages for message in data['messages']):
                    return {**counts, 'held': 'batch delivery unsettled'}
                _resume(service, path, data, progress, counts)
                return _prune_watch_evidence(service, counts, progress, limit, records=records)
        except (lifecycle.Busy, ship_locks.Busy):  # a busy post blocks as a busy lifecycle does: tried later
            progress.blocked = True
            continue
    return None


def _batch(service, name, mine, proofs, progress, counts, known):
    runtime = service.runtime
    root = runtime / 'post' / 'retired'
    progress()
    _folders([root / 'index', root / 'completed', root / 'attempts', root / 'pending' / name])
    journals = {}
    for proof in proofs:
        try:
            journals[proof.path.name] = hashlib.sha256(post_dir.read_bytes(proof.path)).hexdigest()
        except FileNotFoundError:
            if not post_dir.gone(proof.path):
                raise
    proofs = [proof for proof in proofs if proof.path.name in journals]
    message_ids = {a.message for a in mine.values()}
    message_ids.update(known[n].message for p in proofs for n in p.data['attempts'])
    data = dict(format=1, seat=name, messages=sorted(message_ids),
                attempts={n: row(a) for n, a in mine.items()},
                journals=journals)
    path = root / 'index' / (secrets.token_hex(16) + '.json')
    # Exactly one immutable index publication per pass, before its first rename.
    _replace_file(path, json.dumps(data, sort_keys=True) + '\n')
    return _resume(service, path, data, progress, counts)


class SliceEnded(Exception):
    """Ordinary progress: the next scheduled pass resumes from intact files."""


def _settled(store, records, progress):
    # Take one whole message snapshot and finish classifying it against the whole attempt inventory.
    # A partial inventory cannot establish either a final attempt or closure.
    messages = progress.read('store read', store.all)
    return progress.read('eligibility', _settled_messages, records, messages, progress)


def _settled_messages(records, messages, progress):
    latest = {}
    for index, attempt in enumerate(records):
        if index % 200 == 0:
            progress()
        latest[attempt.message] = attempt
    _, closed, reported = _closure(messages, progress)
    settled = set()
    for index, message in enumerate(messages):
        if index % 200 == 0:
            progress()
        identifier = message.id
        attempt = latest.get(identifier)
        if attempt is not None and _settled_latest(attempt, message, identifier in reported) and (
                not message.obligation or identifier in closed):
            settled.add(identifier)
    return settled


def _closure(messages, progress):
    by_id = {m.id: m for m in messages}
    closed = set()
    reported = set()
    for index, message in enumerate(messages):
        if index % 200 == 0:
            progress()
        parent = by_id.get(message.re)
        if parent is not None and message.kind == 'report' and message.sender == parent.to:
            reported.add(parent.id)
        if parent is not None and (parent.kind == 'question' and message.kind == 'answer'
                or parent.kind == 'order' and message.kind == 'report' and message.sender == parent.to):
            closed.add(parent.id)
    return by_id, closed, reported


def _settled_latest(attempt, message, reported):
    from .pending_lifecycle import REPORTED
    return (attempt.result in SETTLED or reported and attempt.seat == message.to
            and attempt.result == 'abandoned' and attempt.detail == REPORTED)


@dataclass(frozen=True)
class _Negative:
    stamp: tuple
    reason: str
    evidence: object = None


class _Negatives:
    """Visit dependent evidence again within a fixed monotonic window."""

    def __init__(self):
        self.entries = {}
        self.until = None
        self.last = None

    def expire(self, now):
        expired = (self.until is not None and now >= self.until
                   or self.last is not None and now < self.last)
        self.last = now
        if expired:
            self.entries = {name: entry for name, entry in self.entries.items() if entry.reason == 'unfinished'}
            self.until = None
        return expired

    def remember(self, name, stamp, reason, evidence, now):
        self.entries[name] = _Negative(stamp, reason, evidence)
        if reason != 'unfinished' and self.until is None:
            self.until = now + NEGATIVE_RECHECK


def _launch_stamp(path):
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISREG(info.st_mode):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode)
    return None


def _boundary_absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def _group_negative(group, message, closed, reported):
    if message is None:
        return 'missing_message', None
    if message.obligation and not closed:
        return 'open_message', None
    latest = group[-1]
    if not _settled_latest(latest, message, reported):
        return 'unsettled_latest', (latest, message.to, reported)
    sibling = next((a for a in group if a.result not in FINISHED), None)
    if sibling is not None:
        return 'unfinished_sibling', sibling
    return None, None


def _selection(service, records, messages, progress):
    """Skip negative candidate work while preserving the entire evidence inventory."""
    active, stamps, by_name, groups = [], {}, {}, {}
    reader = service.attempts
    cache = progress.negatives
    for index, attempt in enumerate(records):
        if index % 200 == 0:
            progress()
        name = attempt.path.name
        by_name[name] = attempt
        groups.setdefault(attempt.message, []).append(attempt)
        if attempt.path.parent == reader.dir:
            active.append(attempt)
            stamps[name] = reader.active_stamp(attempt)
    for name in cache.entries.keys() - stamps.keys():
        cache.entries.pop(name)
    complete = service.store.inventory_complete() and all(stamps.values())
    if not complete:
        progress.blocked = True
    by_id, closed, reported = _closure(messages, progress)
    group_results, launch_stamps = {}, {}
    candidates, pinned, pinned_seats = set(), {}, set()
    count = 0
    for index, attempt in enumerate(active):
        if index % 200 == 0:
            progress()
        name, identifier = attempt.path.name, attempt.message
        stamp = stamps[name]
        entry = cache.entries.get(name)
        reason = entry.reason if entry is not None and entry.stamp == stamp else None
        if complete and reason == 'unfinished':
            progress.skipped += 1
            progress.reasons[reason] += 1
            continue
        message = by_id.get(identifier)
        group = groups[identifier]
        is_closed, has_report = identifier in closed, identifier in reported
        if complete and reason is not None:
            witness = entry.evidence
            valid = False
            if reason == 'missing_message':
                valid = message is None
            elif reason == 'open_message':
                valid = message is not None and message.obligation and not is_closed
            elif reason == 'unsettled_latest':
                valid = (message is not None and group[-1] is witness[0]
                         and message.to == witness[1] and has_report == witness[2])
            elif reason == 'unfinished_sibling':
                valid = by_name.get(witness.path.name) is witness
            elif reason == 'current_launch':
                if attempt.seat not in launch_stamps:
                    path = trusted_files.path(service.runtime, attempt.seat, trusted_files.LAUNCH)
                    launch_stamps[attempt.seat] = _launch_stamp(path)
                valid = (launch_stamps[attempt.seat] == witness[0]
                         and by_name.get(witness[1].path.name) is witness[1])
                if valid:
                    pinned[name] = entry
                    pinned_seats.add(attempt.seat)
                    count += 1
            if valid:
                progress.skipped += 1
                progress.reasons[reason] += 1
                continue
        cache.entries.pop(name, None)
        progress.examined += 1
        if attempt.result not in FINISHED:
            reason, witness = 'unfinished', None
        else:
            if identifier not in group_results:
                group_results[identifier] = _group_negative(group, message, is_closed, has_report)
            reason, witness = group_results[identifier]
        if reason is None:
            candidates.add(attempt.seat)
            count += 1
        elif complete:
            progress.reasons[reason] += 1
            cache.remember(name, stamp, reason, witness, progress.start)
    return candidates, pinned, pinned_seats, count


def _locked_candidates(current, reader, seat, old, settled, known_pins, progress):
    all_names, groups = {}, {}
    for index, attempt in enumerate(current):
        if index and index % 200 == 0:
            progress()
        all_names[attempt.path.name] = attempt
        groups.setdefault(attempt.message, []).append(attempt)
    mine, pinned, group_results = {}, [], {}
    for index, attempt in enumerate(current):
        if index and index % 200 == 0:
            progress()
        if attempt.seat != seat or attempt.path.parent != reader.dir or attempt.message not in settled:
            continue
        name = attempt.path.name
        entry = known_pins.get(name)
        if entry is not None and reader.active_stamp(attempt) == entry.stamp:
            _, witness = entry.evidence
            if all_names.get(witness.path.name) is witness and not old(witness):
                continue  # the fresh launch and inventory independently confirm the pin
        progress.locked_examined += 1
        if attempt.message not in group_results:
            group = groups[attempt.message]
            group_results[attempt.message] = (all(a.result in FINISHED for a in group),
                                              next((a for a in group if not old(a)), None))
        finished, sibling = group_results[attempt.message]
        if finished:
            if sibling is None:
                mine[name] = attempt
            else:
                pinned.append((attempt, sibling))
    return all_names, groups, mine, pinned


class _Progress:
    """The service fits complete mandatory inventories around its work allowance."""

    def __init__(self, service, seconds, complete_reads, prior_names=()):
        self.service = service
        self.start = time.monotonic()
        self.deadline = self.start + seconds
        self.last_beat = self.start - HEARTBEAT
        self.complete_reads = complete_reads
        self.reading = False
        self.read_seconds = 0.0
        self.phase = 'start'
        self.candidates = None
        self.retirable = 0
        self.blocked = False
        self.names = None
        self.visited = set()
        self.prior_names = frozenset(prior_names)
        self.moved_attempts = set()
        self.watch_pending = False
        if getattr(service, '_post_retirement_negatives', None) is None:
            service._post_retirement_negatives = _Negatives()
        self.negatives = service._post_retirement_negatives
        self.expired_negatives = self.negatives.expire(self.start)
        if self.expired_negatives:
            self.prior_names = frozenset()
        self.examined = self.skipped = self.locked_examined = 0
        self.reasons = dict.fromkeys(NEGATIVE_REASONS, 0)

    @contextmanager
    def examining(self, name):
        yield
        self.visited.add(name)  # an interrupted examination never reaches this line

    def __call__(self):
        now = time.monotonic()
        if now - self.last_beat >= HEARTBEAT:
            beat = getattr(self.service, 'heartbeat', None)
            if beat is not None:
                beat()
            self.last_beat = now
        if not self.reading and now >= self.deadline:
            raise SliceEnded()

    def read(self, phase, reader, *args, **kwargs):
        self.phase = phase
        start = time.monotonic()
        self.reading = self.complete_reads
        try:
            return reader(*args, **kwargs)
        finally:
            elapsed = max(0.0, time.monotonic() - start)
            self.read_seconds += elapsed
            if self.complete_reads:
                self.deadline += elapsed
            self.reading = False


def run(service, *, limit=BATCH, seconds=SECONDS, complete_reads=False, prior_names=()):
    """Fresh locked evidence always decides; service inventories finish before yielding.

    Direct callers retain the wall-time slice. The service separately accounts for
    complete inventories and their settlement checks, leaving the ordinary work
    allowance for selection and whole-file moves. No partial reading is authority.
    """
    counts = dict(attempts=0, journals=0)
    progress = _Progress(service, seconds, complete_reads, prior_names)
    result = None
    try:
        progress()
        result = _run(service, limit, counts, progress)
    except SliceEnded:
        result = {**counts, 'paused': True}
    finally:
        service._post_retirement_progress = progress
        service.post_retirement_counts = dict(counts)
        service.post_retirement_observation = dict(
            seconds=time.monotonic() - progress.start, phase=progress.phase,
            read_seconds=progress.read_seconds, candidates=progress.candidates,
            retirable=progress.retirable, blocked=progress.blocked, attempts_examined=progress.examined,
            negatives_skipped=progress.skipped, locked_attempts_examined=progress.locked_examined,
            negative_reasons=progress.reasons)
    return result


def _run(service, limit, counts, progress):
    from . import lifecycle, pending, post, receipt_refresh
    if service.ledger.catching_up():
        progress.phase = 'ledger catch-up'
        return {**counts, 'held': 'ledger catch-up'}
    progress.phase = 'recovery'
    recovered = _recover(service, progress, counts, limit)
    if recovered is not None:
        return recovered
    records = progress.read('attempts read', service.attempts.all, progress=progress)
    messages = progress.read('store read', service.store.all)
    candidates, pinned, pinned_seats, progress.candidates = progress.read(
        'eligibility', _selection, service, records, messages, progress)
    progress.phase = 'seat selection'
    pending_root = service.runtime / 'post' / 'pending'
    pending_names = set(post_dir.directory_names(pending_root))
    pointer = service.runtime / 'service.delivery'
    if pinned_seats:
        if _boundary_absent(pointer):
            # Pinned attempts can leave selection while journals still get a turn.
            for name in pending_names & (pinned_seats - candidates):
                progress()
                if not post_dir.json_paths(pending_root / name):
                    pending_names.remove(name)
        else:
            candidates.update(pinned_seats)
    names = sorted(candidates | pending_names)
    progress.names = frozenset(names)
    cursor = getattr(service, 'post_retirement_cursor', None)
    if cursor in names:
        position = names.index(cursor)
        names = names[position:] + names[:position]
    for position, name in enumerate(names):
        if name in progress.prior_names:
            continue  # completed under this same stable sweep input, never permission for a move
        progress()
        if counts['attempts'] >= limit:
            break
        try:
            with progress.examining(name), lifecycle.claim(service.runtime, name), post.admission(service.runtime, name):
                # Reload beneath admission; message closure and a delivery can no
                # longer change between the eligibility read and the rename.
                with service.attempts._locked():
                    if service.ledger.catching_up():
                        return {**counts, 'held': 'ledger catch-up'}
                    current = progress.read('attempts read', service.attempts.all, progress=progress)
                    launch_path = trusted_files.path(service.runtime, name, trusted_files.LAUNCH)
                    launch_stamp = _launch_stamp(launch_path)
                    try:
                        launch = json.loads(launch_path.read_text())
                        live_join = (launch['pane'], launch['pid'], launch['at'])
                    except FileNotFoundError:
                        live_join = None
                    except (OSError, ValueError, KeyError, TypeError):
                        progress.blocked = True
                        continue  # current ownership is unknown, so preserve this seat's files
                    def old(a):
                        return live_join is None or (a.pane, a.pid, a.launched_at) != live_join

                    settled = _settled(service.store, current, progress)
                    all_names, groups, mine, launch_negatives = _locked_candidates(
                        current, service.attempts, name, old, settled, pinned, progress)
                    if (launch_negatives and launch_stamp is not None and live_join is not None
                            and isinstance(live_join[0], str) and live_join[0]
                            and type(live_join[1]) is int and live_join[1] > 0
                            and isinstance(live_join[2], str) and live_join[2]
                            and _launch_stamp(launch_path) == launch_stamp and service.store.inventory_complete()):
                        for index, (attempt, sibling) in enumerate(launch_negatives):
                            if index and index % 200 == 0:
                                progress()
                            stamp = service.attempts.active_stamp(attempt)
                            sibling_known = (sibling.path.parent != service.attempts.dir
                                             or service.attempts.active_stamp(sibling) is not None)
                            if stamp is not None and sibling_known:
                                progress.reasons['current_launch'] += 1
                                progress.negatives.remember(attempt.path.name, stamp, 'current_launch',
                                                            (launch_stamp, sibling), progress.start)
                    proofs, errors = progress.read('journals read', pending._journals,
                                                   service.runtime, name, progress=progress)
                    progress.phase = 'eligibility'
                    if errors:
                        progress.blocked = True
                        continue  # incomplete journal inventory cannot authorize a move
                    blocked, unknown, finished = set(), set(), []
                    for proof in proofs:
                        progress()
                        selected = set(proof.data['attempts'])
                        if not selected <= all_names.keys():
                            unknown.update(selected)
                            progress.blocked = True
                            continue
                        if (proof.data['phase'] not in JOURNALS or receipt_refresh.unfinished(proof.data)
                                or any(all_names[n].message not in settled
                                       or any(v.result not in FINISHED or not old(v)
                                              for v in groups[all_names[n].message]) for n in selected)):
                            blocked.update(selected)
                        else:
                            finished.append(proof)
                    if service.store.inventory_complete():
                        progress.reasons['journal_blocked'] += len(mine.keys() & blocked)
                    blocked.update(unknown)
                    # A recorded service boundary still cites its original path.
                    if pointer.exists():
                        try:
                            data = json.loads(pointer.read_text())
                            relative = data['journal']
                            inflight = service.runtime / relative
                            own = next((p for p in proofs if p.path == inflight), None)
                            if own:
                                cited = set(own.data['attempts'])
                                if service.store.inventory_complete() and cited <= all_names.keys():
                                    progress.reasons['service_boundary'] += len((mine.keys() & cited) - blocked)
                                blocked.update(cited)
                                progress.blocked = True
                            elif not isinstance(relative, str) or not inflight.is_file():
                                progress.blocked = True
                                continue
                        except (OSError, ValueError, KeyError, TypeError):
                            progress.blocked = True
                            continue
                    mine = {n: a for n, a in mine.items() if n not in blocked}
                    mine = dict(list(mine.items())[:max(0, limit - counts['attempts'])])
                    selected = [proof for proof in finished
                                if not set(proof.data['attempts']) & blocked][:limit]
                    if mine or selected:
                        progress.retirable += len(mine) + len(selected)
                        progress.phase = 'batch'
                        _batch(service, name, mine, selected, progress, counts, all_names)
                        return _prune_watch_evidence(service, counts, progress, limit, records=current)
        except (lifecycle.Busy, ship_locks.Busy):  # a busy post blocks as a busy lifecycle does: tried later
            progress.blocked = True
            continue
        finally:
            # A bounded pass must not repeatedly spend its whole slice scanning
            # already-settled early seats while later seats never get a turn.
            service.post_retirement_cursor = names[(position + 1) % len(names)]
    if not progress.blocked:
        progress.candidates = 0  # a complete examination found no movable candidate
    return _prune_watch_evidence(service, counts, progress, limit)


def reading(runtime):
    """Derived display evidence only; never a retirement eligibility decision."""
    try:
        path = runtime / STATUS
        if path.stat().st_size > 4096:
            return 'retirement status unreadable'
        data = json.loads(path.read_text())
        if (not isinstance(data, dict) or set(data) != {'format', 'since', 'phase', 'misses'}
                or type(data['format']) is not int or data['format'] != 2
                or type(data['misses']) is not int or not 1 <= data['misses'] <= 2
                or type(data['since']) not in (int, float) or data['phase'] not in PHASES):
            return 'retirement status unreadable'
        age = time.time() - data['since']
        if not 0 <= age < float('inf'):
            return 'retirement status unreadable'
        return f"retirement stalled: {data['phase']}" if age >= STALLED_AFTER and data['misses'] >= 2 else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError):
        return 'retirement status unreadable'


def _status(service, result, observation):
    path = service.runtime / STATUS
    waiting = (result.get('paused') or observation['retirable']
               or observation['candidates'] and observation['blocked'])
    complete_empty = (not result.get('paused') and not result.get('held')
                      and observation['candidates'] == 0 and not observation['blocked'])
    if result['attempts'] or result['journals'] or complete_empty:
        path.unlink(missing_ok=True)
        return
    if not waiting and not path.exists():
        return  # no existing stall and no new evidence of one
    since, misses = time.time(), 0
    try:
        previous = json.loads(path.read_text())
        if reading(service.runtime) != 'retirement status unreadable':
            since, misses = previous['since'], previous['misses']
    except (OSError, ValueError, TypeError, KeyError):
        pass
    if result.get('held') != 'ledger catch-up':
        misses = min(2, misses + 1)
    durable.replace_file(path, json.dumps(dict(format=2, since=since, phase=observation['phase'],
                                             misses=max(1, misses))) + '\n')


def activity_stamp(runtime):
    """A few fixed directory observations for scheduling, never delivery evidence."""
    if not isinstance(runtime, Path):
        return None
    found = []
    for path in (runtime / 'post/store', runtime / 'post/attempts', runtime / 'requests'):
        try:
            info = path.lstat()
        except FileNotFoundError:
            found.append(None)
            continue
        except OSError:
            return None
        if not stat.S_ISDIR(info.st_mode):
            return None
        found.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(found)


def due(service, *, idle=False):
    now = time.monotonic()
    negatives = getattr(service, '_post_retirement_negatives', None)
    expired = negatives is not None and negatives.expire(now)
    gate = None
    if getattr(service, 'ship', None) is not None and getattr(service, 'ledger', None) is not None:
        from .retirement_gate import Gate
        if getattr(service, 'post_retirement_gate', None) is None:
            service.post_retirement_gate = Gate()
        gate = service.post_retirement_gate
        if expired:
            gate.reject()
        if not gate.begin(service, now):
            return
    elif not idle and not expired and now < getattr(service, 'post_retirement_due', 0):
        return
    result = None
    try:
        result = (run(service, complete_reads=True, prior_names=gate.prior()) if gate is not None
                  else run(service, complete_reads=True))
    finally:
        recheck_at = getattr(getattr(service, '_post_retirement_negatives', None), 'until', None)
        service.post_retirement_due = time.monotonic() + INTERVAL
        if recheck_at is not None:
            service.post_retirement_due = min(service.post_retirement_due, recheck_at)
        observation = service.post_retirement_observation
        if result is None:
            result = {**getattr(service, 'post_retirement_counts', dict(attempts=0, journals=0)),
                      'paused': True, 'failed': True}
        if gate is not None:
            gate.finish(service, result, getattr(service, '_post_retirement_progress', None), INTERVAL,
                        recheck_at=recheck_at)
        _status(service, result, observation)
        # Catch-up gates retirement before any inventory/pass can begin.
        # Actual passes, including failures and zero moves, always have a line.
        if result.get('held') != 'ledger catch-up':
            service.log('post-retired', **result, **observation)
