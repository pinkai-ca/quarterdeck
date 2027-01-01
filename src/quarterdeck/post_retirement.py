"""Finished delivery evidence, moved unchanged out of the service's working folders.

Retired attempts remain in Attempts.all through immutable batch metadata. Original
files are retained verbatim; named readers resolve either location. A batch index
is published before its first rename, so process interruption preserves history.
Power-loss persistence is left to the operating system; retirement forces no sync.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import json
import re
import hashlib
import os
from pathlib import Path
import secrets
import stat
import time

from . import retirement_proof, trusted_files
from .retirement_proof import Proof
from . import durable, post_dir, ship_locks
from .ship import ShipError

# These are finished outcomes, not a pending input or an unresolved receipt.
FINISHED = frozenset({'delivered', 'watch', 'launch', 'withheld', 'cancelled', 'abandoned', 'replied',
                      'not-in-closed-record', 'unacted'})
SETTLED = frozenset({'delivered', 'watch'})
JOURNALS = frozenset({'delivered', 'cancelled', 'abandoned', 'unacted'})
BATCH = 1000
PRELIMINARY_LIMIT = 16_384
SECONDS = 1.0
HEARTBEAT = 0.1
INTERVAL = 300.0
NEGATIVE_RECHECK = 60.0
NEGATIVE_REASONS = ('unfinished', 'missing_message', 'open_message', 'unsettled_latest',
                    'unfinished_sibling', 'current_launch', 'journal_blocked', 'service_boundary')
STALLED_AFTER = 300.0
STALLED_SLICES = 5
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
    """Read the whole generation before removing a member of any printed batch.

    A seat's fresh start may still prove a request taken by the accepted print of this very generation (the native
    fallback's accepted_prints), so the evidence of a member whose message is a fresh start's request stays, the whole
    printed batch with it, while that request is in use: named by the seat's delivery hold while it holds or a start
    has taken it, or while a counted publication on that hold can still be retried (_retryable: its reply still the
    seat's current one on its publication's launch, through a refusal and an expired hold), or by a refresh use not
    yet settled (handoff_refresh._open_use: a starting, failed or unreadable use that is not proved over). Read afresh
    here, under the attempts lock the caller holds; what cannot be read keeps the evidence, and an absent hold or use
    keeps nothing. Ordinary pruning resumes once the hold has ended, its reply is stale or its launch has changed, and
    the use is settled."""
    from . import inbox_watch

    generation = folder.name
    runtime = folder.parents[2]  # runtime/post/watch-evidence/<generation>
    kept = {}

    def in_use(attempt):
        key = (attempt.seat, attempt.message)
        if not all(isinstance(part, str) for part in key):
            return True  # an attempt record out of form cannot be judged, nor keyed: kept
        if key not in kept:
            kept[key] = _refresh_in_use(runtime, getattr(progress, 'service', None), *key)
        return kept[key]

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
            if not in_use(attempt):
                candidates.append((path, attempt, proof))
            elif proof is not None:
                held_batches.add(proof['batch'])  # the whole accepted batch, its other members too
        elif proof is not None:
            held_batches.add(proof['batch'])
    return [(path, attempt) for path, attempt, proof in candidates
            if proof is None or proof['batch'] not in held_batches]


def _launch_identity(launch):
    """A launch identity in its proper form, as the seat writes it (seat.py: a pane %N, a timezone-aware launch
    instant) with a positive process id: (pane, pid, instant), or None where any part is out of form."""
    if not isinstance(launch, dict) or set(launch) != {'pane', 'pid', 'at'}:
        return None
    pane, pid, at = launch['pane'], launch['pid'], launch['at']
    if not isinstance(pane, str) or re.fullmatch(r'%[0-9]+', pane) is None:
        return None
    if type(pid) is not int or pid <= 0 or not isinstance(at, str):
        return None
    try:
        instant = datetime.fromisoformat(at)
    except ValueError:
        return None
    return (pane, pid, instant) if instant.tzinfo is not None else None


def _hold_may_be_current(runtime, seat, hold, *, now) -> bool:
    """Whether a holding or taken hold has not been proved over, for keeping a receipt (never for holding mail, which
    delivery_hold._current decides): it is over only by its own deadline, the takeover's extension included, or by a
    boot or a launch of the seat read and proved other than its own. A boot or a launch that cannot be read, or either
    launch identity out of form, the saved one or the current one, proves nothing, and the hold may still be current;
    launch times are compared as instants."""
    from . import delivery_hold
    try:
        limit = delivery_hold._moment(hold['until']) + (delivery_hold.HOLD if hold['state'] == 'taken' else timedelta(0))
    except (KeyError, TypeError, ValueError, OverflowError):
        return True  # a deadline that cannot be read or extended: deferred
    if now >= limit:
        return False  # its deadline passed: positively over
    boot = delivery_hold.boot()
    if isinstance(boot, str) and boot and hold['boot'] and boot != hold['boot']:
        return False  # the machine started again since: proved over
    saved, current = _launch_identity(hold['launch']), _launch_identity(delivery_hold.launch(runtime, seat))
    if saved is not None and current is not None and saved != current:
        return False  # the seat runs another launch now: proved over
    return True  # current, or its identity cannot be read now: kept


def _retryable(runtime, service, seat, hold) -> bool:
    """Whether a counted publication on SEAT's hold can still be retried, for keeping its request's print
    (_refresh_in_use): the reply the hold publishes, or the one it last published before it expired with no start
    taking it (a refused refresh's expiry included), still the seat's current reply on the publication's own launch
    and the hold's boot (handoff_refresh.retry_standing, the stop's own check with its read failures told apart). A
    boot or the publication's launch read and proved other, or a reply proved stale, lets the evidence go, as before; a
    seat, a reply, a launch or a record that cannot be read keeps it.

    A compaction-resume proof keeps nothing here: its request reaches the later launch it names by that launch's own
    index receipt (handoff_refresh.resume_carried), and a start's fallback reads only prints of its current launch
    (inbox_watch.accepted_prints), so no print of the request can prove it. Such a hold keeps what the holding and
    taken rule keeps, as before.

    Nothing here takes the attempts lock that the sweep holds, or a registry's: the reply, the hold and the launch are
    read, and the record only through its pinned join (Seat.lookup_record)."""
    from . import delivery_hold, handoff_refresh
    reply = delivery_hold.published_reply(hold) or delivery_hold.lapsed_reply(hold)
    evidence = delivery_hold.publication(hold, reply) if isinstance(reply, str) and reply else None
    if not isinstance(evidence, dict) or evidence.get('kind') == delivery_hold.RESUME_KIND:
        return False
    boot = delivery_hold.boot()
    if isinstance(boot, str) and boot and hold['boot'] and boot != hold['boot']:
        return False  # the machine started again since: no start can retry it
    saved, current = _launch_identity(evidence.get('launch')), _launch_identity(delivery_hold.launch(runtime, seat))
    if saved is not None and current is not None and saved != current:
        return False  # the seat runs another launch than the one that published it: its publication is over
    if service is None:
        return True  # no seat to prove the reply stale: kept
    try:
        return handoff_refresh.retry_standing(service.seat(seat), reply) is not False
    except Exception:
        return True  # the reply cannot be judged now: kept, never pruned on a guess


def _refresh_in_use(runtime, service, seat, message) -> bool:
    """Whether MESSAGE to SEAT is a fresh start's request still in use (_watch_candidates): True keeps its evidence.
    Names are checked before any path is built from them; an unreadable or inconsistent reading keeps it."""
    from . import delivery_hold, handoff_refresh, post
    if not isinstance(seat, str) or not isinstance(message, str):
        return True  # an attempt record out of form cannot be judged: kept
    if Path(seat).name == seat and seat not in ('', '.', '..'):  # no hold file can exist under another name
        try:
            hold = delivery_hold.load(runtime, seat)
        except ShipError:
            return True  # unreadable hold: never pruned on a guess
        if (hold is not None and hold['state'] in ('holding', 'taken') and hold['request'] == message
                and _hold_may_be_current(runtime, seat, hold, now=post.now())):
            return True
        if hold is not None and hold['request'] == message and _retryable(runtime, service, seat, hold):
            return True
    if post.id_sender(message) is None or Path(message).name != message:
        return False  # no use file is named so: a refresh use bears its request's own post id
    try:
        raw = post_dir.read_bytes(handoff_refresh.folder(runtime) / f'{message}.json', limit=4096)
    except FileNotFoundError:
        return False  # no use on record: nothing of a refresh holds it
    except (OSError, ShipError):
        return True
    try:
        use = json.loads(raw)
        if not handoff_refresh._shaped(use) or use['order'] != message or use['seat'] != seat:
            return True
    except (ValueError, UnicodeError, KeyError, TypeError):
        return True
    if use['phase'] in ('done', 'refused'):
        return False  # settled
    if service is None:
        return True  # an open-looking use with no seat to prove it over: kept
    try:
        return handoff_refresh._open_use(use, service.seat(seat))
    except Exception:
        return True


def _prune_watch_evidence(service, counts, progress, limit, *, records=None):
    """Use the mover's locked inventory or recheck under the same lock."""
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
                records = progress.attempts()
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
                records = progress.attempts()
                messages = progress.messages()
                targets = _batch_targets(data)
                if targets is None:
                    return {**counts, 'held': 'batch proof unreadable'}
                selection = select_seat(service, name, records, messages, {}, progress, targets=targets,
                                        legacy='proofs' not in data)
                if selection is None or not _batch_still_eligible(service.runtime, data, selection):
                    return {**counts, 'held': 'batch delivery unsettled'}
                _resume(service, path, data, progress, counts)
                return _prune_watch_evidence(service, counts, progress, limit, records=records)
        except (lifecycle.Busy, ship_locks.Busy):  # a busy post blocks as a busy lifecycle does: tried later
            progress.blocked = True
            continue
    return None


def _batch_targets(data):
    """Legacy batches have no per-attempt proof. A damaged new field is never legacy."""
    attempts = data.get('attempts')
    if not isinstance(attempts, dict):
        return None
    if 'proofs' not in data:
        return dict.fromkeys(attempts)
    proofs = data['proofs']
    if (not isinstance(proofs, dict) or proofs.keys() != attempts.keys()
            or any(not isinstance(proof, list) or len(proof) != 2
                   or not all(isinstance(part, str) and part for part in proof)
                   or proof[0] not in retirement_proof.CLASSES for proof in proofs.values())):
        return None
    return proofs


def _batch_still_eligible(runtime, data, selection):
    if not data['attempts'].keys() <= selection.attempts.keys():
        return False
    if 'proofs' not in data and any(not selection.eligibility.legacy_proof(message)
                                   for message in data['messages']):
        return False
    restored = {proof.path.name for proof in selection.journals}
    for name in data['journals']:
        source = runtime / 'post' / 'pending' / data['seat'] / name
        if name not in restored and (post_dir.exists(source) or not post_dir.exists(retired(source, runtime))):
            return False
    return True


def _batch(service, name, mine, proofs, progress, counts, known, *, attempt_proofs=None):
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
    if attempt_proofs is not None:
        data['proofs'] = {n: attempt_proofs[n].saved() for n in mine}
    path = root / 'index' / (secrets.token_hex(16) + '.json')
    # Exactly one immutable index publication per pass, before its first rename.
    _replace_file(path, json.dumps(data, sort_keys=True) + '\n')
    return _resume(service, path, data, progress, counts)


class SliceEnded(Exception):
    """Ordinary progress: the next scheduled pass resumes from intact files."""


def _closure(messages, progress):
    by_id = {m.id: m for m in messages}
    closed, strict_closed, reported = {}, {}, {}
    for index, message in enumerate(messages):
        if index % 200 == 0:
            progress()
        parent = by_id.get(message.re)
        if parent is None:
            continue
        by_addressee = message.sender == parent.to
        if by_addressee and message.kind == 'report':
            reported.setdefault(parent.id, message)
        if (parent.kind, message.kind) == ('question', 'answer') or (
                by_addressee and (parent.kind, message.kind) == ('order', 'report')):
            closed.setdefault(parent.id, message)
            if by_addressee:
                strict_closed.setdefault(parent.id, message)
    return by_id, closed, strict_closed, reported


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
        self.unfinished = {}
        self.until = None
        self.last = None

    def expire(self, now):
        expired = (self.until is not None and now >= self.until
                   or self.last is not None and now < self.last)
        self.last = now
        if expired:
            self.entries.clear()
            self.until = None
        return expired

    def remember(self, name, stamp, reason, evidence, now):
        self.entries[name] = _Negative(stamp, reason, evidence)
        if self.until is None:
            self.until = now + NEGATIVE_RECHECK


def _launch_stamp(path):
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISREG(info.st_mode):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode)
    return None


def _join(attempt):
    return attempt.pane, attempt.pid, attempt.launched_at


def _boundary_absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


class _Eligibility:
    """Shared attempt predicates for preliminary selection, locked selection and replay."""

    def __init__(self, service, groups, closure, progress, *, legacy=False, preliminary=False):
        self.groups = groups
        self.messages, self.closed, self.strict_closed, self.reported = closure
        self.evidence = retirement_proof.Evidence(service.runtime, progress.reads)
        self.progress = progress
        self.legacy = legacy
        self.preliminary = preliminary
        self.unfinished = {}
        self.by_attempt = {}

    def legacy_proof(self, identifier):
        group = self.groups.get(identifier)
        message = self.messages.get(identifier)
        if not group or message is None or message.obligation and identifier not in self.closed:
            return None
        latest = group[-1]
        if latest.result == 'replied':
            closing = self.strict_closed.get(identifier)
            if closing is not None and latest.seat == message.to and latest.detail == closing.id:
                return Proof('closing-' + closing.kind, closing.id)
            return None
        if latest.result in SETTLED:
            return Proof('settled-delivery', latest.path.name)
        if _settled_latest(latest, message, identifier in self.reported):
            return Proof('reported-abandonment', self.reported[identifier].id)
        return None

    def decision(self, attempt):
        identifier = attempt.message
        message = self.messages.get(identifier)
        group = self.groups[identifier]
        if message is None:
            return None, 'missing_message', None
        strict = not self.legacy and retirement_proof.sensitive(attempt)
        closed = self.strict_closed if strict else self.closed
        open_message = message.obligation and identifier not in closed
        if open_message and (not strict or attempt.result != 'launch'):
            return None, 'open_message', None
        if identifier not in self.unfinished:
            self.unfinished[identifier] = next((a for a in group if a.result not in FINISHED), None)
        if (sibling := self.unfinished[identifier]) is not None:
            return None, 'unfinished_sibling', sibling
        key = attempt.path.name
        if key not in self.by_attempt:
            if not strict:
                self.by_attempt[key] = self.legacy_proof(identifier)
            else:
                self.by_attempt[key] = self.positive(attempt, message, group)
        proof = self.by_attempt[key]
        if proof is not None:
            return proof, None, None
        if open_message:
            return None, 'open_message', None
        return None, 'unsettled_latest', (group[-1], message.to, identifier in self.reported)

    def positive(self, attempt, message, group, *, saved=None):
        if attempt.seat != message.to:
            return None

        def accept(proof):
            return proof is not None and (saved is None or proof.saved() == saved)

        if closing := self.strict_closed.get(message.id):
            proof = Proof('closing-' + closing.kind, closing.id)
            if accept(proof):
                return proof
        from .pending_lifecycle import REPORTED
        if (attempt.result == 'abandoned' and attempt.detail == REPORTED
                and (report := self.reported.get(message.id)) is not None):
            proof = Proof('reported-abandonment', report.id)
            if accept(proof):
                return proof
        since = retirement_proof.moment(attempt.at)
        if since is None:
            return None
        same_seat = [a for a in group if a.seat == attempt.seat]
        if not message.obligation and (saved is None or saved[0] == 'thread-receipt'):
            carries = [retirement_proof.moment(a.at) for a in same_seat if retirement_proof.indexed(a)]
            receipt = self.evidence.receipt(attempt.seat, message.id)
            # A later whole reading still supports replay if it is after the latest carry.
            proof = Proof('thread-receipt', message.id)
            if receipt is not None and None not in carries and receipt > max([since, *carries]) and accept(proof):
                return proof
        if not message.obligation and (saved is None or saved[0] == 'native-delivery'):
            for later in reversed(same_seat):
                when = retirement_proof.moment(later.at)
                if when is not None and when > since and retirement_proof.exact_delivery(later):
                    proof = Proof('native-delivery', later.path.name)
                    if accept(proof):
                        return proof
        if saved is None or saved[0] == 'superseded-carriage':
            if proof := self.supersession(attempt, saved=saved):
                return proof
        if not message.obligation and (saved is None or saved[0] == 'native-input'):
            launches = [retirement_proof.launch_time(a) for a in same_seat if a is attempt
                        or a.result == 'launch' and retirement_proof.moment(a.at) is not None
                        and retirement_proof.moment(a.at) > since]
            sources, cached = self.evidence.owned(message.to, launches)
            if sources and self.preliminary:
                return Proof('native-candidate', message.id)  # schedule locked work, never publish this class
            proof = self.evidence.native(message, since, sources, cached, self.progress,
                                         required=None if saved is None else saved[1])
            if accept(proof):
                return proof
        return None

    def supersession(self, attempt, *, saved=None):
        message = self.messages.get(attempt.message)
        if self.legacy or message is None or message.to != attempt.seat or attempt.result != 'launch':
            return None
        for later in reversed(self.groups[attempt.message]):
            if retirement_proof.supersedes(attempt, later):
                proof = Proof('superseded-carriage', later.path.name)
                if saved is None or proof.saved() == saved:
                    return proof
        return None

    def confirms(self, attempt, saved):
        proof, reason, _ = self.decision(attempt)
        if reason in ('missing_message', 'open_message', 'unfinished_sibling'):
            return False
        if proof is not None and proof.saved() == saved:
            return True
        if not self.legacy and retirement_proof.sensitive(attempt):
            return self.positive(attempt, self.messages[attempt.message], self.groups[attempt.message],
                                 saved=saved) is not None
        # A later ordinary delivery can become latest between interrupted passes.
        # The named historical positive remains evidence, subject to the same holds.
        return (saved[0] == 'settled-delivery'
                and any(a.path.name == saved[1] and a.result in SETTLED
                        for a in self.groups[attempt.message])
                and self.legacy_proof(attempt.message) is not None)


def _selection(service, records, messages, progress):
    """Skip negative candidate work while preserving the entire evidence inventory."""
    inventory = progress.attempt_view(records)
    cache = progress.negatives
    if cache.entries:
        for name in cache.entries.keys() - inventory.stamps.keys():
            cache.entries.pop(name)
    complete = service.store.inventory_complete() and inventory.stamped
    if not complete:
        progress.blocked = True
        inventory.next_candidate = 0
        inventory.covered = False
        inventory.record_paths.clear()
    unfinished = inventory.unfinished
    if complete:
        skipped = len(unfinished) if cache.unfinished is unfinished else sum(
            cache.unfinished.get(name) == stamp for name, stamp in unfinished.items())
        progress.skipped += skipped
        progress.reasons['unfinished'] += len(unfinished)
        progress.examined += len(unfinished) - skipped
        cache.unfinished = unfinished
    else:
        progress.examined += len(unfinished)
    eligibility = _Eligibility(service, inventory.groups, progress.closure(messages), progress, preliminary=True)
    by_id, closed, reported = eligibility.messages, eligibility.closed, eligibility.reported
    launch_stamps = {}
    candidates, pinned, pinned_seats = set(), {}, set()
    count = 0
    progress.phase = 'eligibility'
    # Leave half the available work time for seat locks and moves.
    stop = (time.monotonic() + progress.deadline) / 2
    size = len(inventory.finished)
    offset = inventory.next_candidate
    for position in range(offset, size):
        index = position - offset
        if index >= PRELIMINARY_LIMIT or time.monotonic() >= stop:
            inventory.next_candidate = position
            progress.preliminary = inventory, offset, position
            if complete:
                inventory.record_paths.update(eligibility.evidence.paths)
            if not inventory.covered:
                progress.preliminary_deferred = size - position
                candidates.update(inventory.by_seat)
            return candidates, pinned, pinned_seats, count + progress.preliminary_deferred
        if index % 32 == 0:
            progress()
        attempt = inventory.finished[position]
        name, identifier = attempt.path.name, attempt.message
        stamp = inventory.stamps[name]
        entry = cache.entries.get(name)
        reason = entry.reason if entry is not None and entry.stamp == stamp else None
        message = by_id.get(identifier)
        group = inventory.groups[identifier]
        is_closed, has_report = identifier in closed, identifier in reported
        if complete and reason is not None:
            witness = entry.evidence
            valid = False
            if reason == 'missing_message':
                valid = message is None
            elif reason == 'open_message':
                valid = (message is not None and message.obligation
                         and (eligibility.decision(attempt)[1] == reason if retirement_proof.sensitive(attempt)
                              else not is_closed))
            elif reason == 'unsettled_latest':
                valid = (message is not None and group[-1] is witness[0]
                         and message.to == witness[1] and has_report == witness[2]
                         and (not retirement_proof.sensitive(attempt)
                              or eligibility.decision(attempt)[1] == 'unsettled_latest'))
            elif reason == 'unfinished_sibling':
                valid = inventory.known.get(witness.path.name) is witness
            elif reason == 'current_launch':
                if attempt.seat not in launch_stamps:
                    path = trusted_files.path(service.runtime, attempt.seat, trusted_files.LAUNCH)
                    launch_stamps[attempt.seat] = _launch_stamp(path)
                valid = (launch_stamps[attempt.seat] == witness[0]
                         and inventory.known.get(witness[1].path.name) is witness[1]
                         and (_join(attempt) == _join(witness[1]) or not eligibility.supersession(attempt)))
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
        _, reason, witness = eligibility.decision(attempt)
        if reason is None:
            candidates.add(attempt.seat)
            count += 1
        elif complete:
            progress.reasons[reason] += 1
            cache.remember(name, stamp, reason, witness, progress.start)
    progress.preliminary = inventory, offset, size
    if complete:
        inventory.covered = True
        inventory.record_paths.update(eligibility.evidence.paths)
        progress.reads.retain(inventory.record_paths)
        inventory.record_paths.clear()
    inventory.next_candidate = 0
    return candidates, pinned, pinned_seats, count


@dataclass
class _AttemptView:
    known: dict
    groups: dict
    stamps: dict
    stamped: bool
    unfinished: dict
    finished: list
    by_seat: dict
    active_by_seat: dict
    archived_batches: dict
    next_candidate: int = 0  # where to resume filtering an unchanged inventory
    covered: bool = False
    record_paths: set = field(default_factory=set)


def _attempt_view(records, reader, progress):
    known, groups, stamps, unfinished, by_seat = {}, {}, {}, {}, {}
    active_by_seat, archived_batches = {}, {}
    finished = []
    for index, attempt in enumerate(records):
        if index % 200 == 0:
            progress()
        name = attempt.path.name
        known[name] = attempt
        groups.setdefault(attempt.message, []).append(attempt)
        if attempt.path.parent == reader.dir:
            stamps[name] = reader.active_stamp(attempt)
            active_by_seat.setdefault(attempt.seat, []).append(attempt)
            if attempt.result in FINISHED:
                finished.append(attempt)
                by_seat.setdefault(attempt.seat, []).append(attempt)
            else:
                unfinished[name] = stamps[name]
    for filename, stamp, names in reader.archived_batches():
        progress()
        for name in names:
            archived_batches.setdefault(name, []).append((filename, stamp))
    return _AttemptView(known, groups, stamps, all(stamps.values()), unfinished, finished,
                        by_seat, active_by_seat, archived_batches)


def _selection_membership(folders, reader):
    """Observe directory identity without listing either inventory."""
    stamps = []
    try:
        for folder in folders:
            info = post_dir.metadata(folder)
            if info is not None and not stat.S_ISDIR(info.st_mode):
                return None
            stamps.append(reader._inventory_stamp(info) if info is not None else None)
    except (OSError, ShipError):
        return None
    return tuple(stamps)


class _SelectionChanged(Exception):
    """The quiet selection needs the ordinary lock-held inventory."""


@dataclass(frozen=True)
class _SelectionScope:
    folders: tuple
    membership: tuple
    started: int

    def current(self, reader, inventory, name, journals, progress):
        from . import post

        checked = post.time.time_ns()
        if checked < self.started or _selection_membership(self.folders, reader) != self.membership:
            return False
        cited = {filename for journal in journals for filename in journal.data['attempts']}
        if not cited <= inventory.known.keys() or any(inventory.known[n].seat != name for n in cited):
            return False
        messages = {attempt.message for attempt in inventory.active_by_seat.get(name, ())}
        messages.update(inventory.known[filename].message for filename in cited)
        active, archived = {}, {}
        for identifier in messages:
            for sibling in inventory.groups[identifier]:
                filename = sibling.path.name
                if filename in inventory.stamps:
                    active[filename] = inventory.stamps[filename]
                archived.update(inventory.archived_batches.get(filename, ()))
        try:
            for folder, files in zip(self.folders, (active, archived), strict=True):
                if not files:
                    continue
                descriptor = post_dir.open_directory(folder, create=False)
                try:
                    for index, (filename, stamp) in enumerate(files.items()):
                        if index % 200 == 0:
                            progress()
                        info = os.stat(filename, dir_fd=descriptor, follow_symlinks=False)
                        if stamp is None or reader._inventory_stamp(info) != stamp:
                            return False
                finally:
                    os.close(descriptor)
        except (OSError, ShipError):
            return False
        return _selection_membership(self.folders, reader) == self.membership and post.time.time_ns() >= checked


def _read_selection_inventory(progress):
    from . import post

    reader = progress.service.attempts
    folders = (reader.dir, reader.dir.parent / 'retired' / 'index')
    started = post.time.time_ns()
    before = _selection_membership(folders, reader) if progress.complete_reads else None
    records = progress.attempts()
    if (before is not None and reader.inventory_complete()
            and all(max(stamp[3:5]) + post.POST_TIMESTAMP_TICK_NS < started
                    for stamp in before if stamp is not None)
            and _selection_membership(folders, reader) == before and post.time.time_ns() >= started):
        return records, _SelectionScope(folders, before, started)
    return records, None


@dataclass
class _Inventories:
    attempts: tuple | None = None
    closure: tuple | None = None


def _locked_candidates(current, reader, seat, old, eligibility, known_pins, progress, *, targets=None):
    mine, selection_proofs, pinned, live_siblings = {}, {}, [], {}
    for index, attempt in enumerate(current):
        if index % 200 == 0:
            progress()
        name = attempt.path.name
        if (attempt.seat != seat or attempt.result not in FINISHED
                or (attempt.path.parent != reader.dir if targets is None else name not in targets)):
            continue
        entry = known_pins.get(name)
        if entry is not None and reader.active_stamp(attempt) == entry.stamp:
            _, witness = entry.evidence
            if (any(a is witness for a in eligibility.groups[attempt.message]) and not old(witness)
                    and (not old(attempt) or not eligibility.supersession(attempt))):
                continue  # the fresh launch and inventory independently confirm the pin
        proof, _, _ = eligibility.decision(attempt)
        if proof is None:
            continue
        progress.locked_examined += 1
        if attempt.message not in live_siblings:
            live_siblings[attempt.message] = next((a for a in eligibility.groups[attempt.message] if not old(a)), None)
        saved = None if targets is None else targets[name]
        if (sibling := live_siblings[attempt.message]) is not None:
            # Only supersession exempts an older row from the current sibling hold.
            # A replay must keep the proof it originally published.
            proof = eligibility.supersession(attempt, saved=saved) if old(attempt) else None
            if proof is None:
                pinned.append((attempt, sibling))
                continue
        if saved is None or eligibility.confirms(attempt, saved):
            mine[name] = attempt
            selection_proofs[name] = proof
    return mine, selection_proofs, pinned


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
        if getattr(service, '_post_retirement_inventories', None) is None:
            service._post_retirement_inventories = _Inventories()
        self.inventories = service._post_retirement_inventories
        if getattr(service, '_post_retirement_negatives', None) is None:
            service._post_retirement_negatives = _Negatives()
        self.negatives = service._post_retirement_negatives
        if getattr(service, '_post_retirement_reads', None) is None:
            service._post_retirement_reads = retirement_proof.Reads()
        self.reads = service._post_retirement_reads
        self.expired_negatives = self.negatives.expire(self.start)
        if self.expired_negatives:
            self.prior_names = frozenset()
        self.native_reads = self.native_new = self.native_changed = self.native_equal = self.native_failed = 0
        self.seats_completed = 0
        self.selection_unproved = False
        self.selection_incomplete = False
        self.examined = self.skipped = self.locked_examined = 0
        self.preliminary_deferred = 0
        self.preliminary = None
        self.reasons = dict.fromkeys(NEGATIVE_REASONS, 0)

    def attempts(self):
        """Pair an ordered inventory with its stamps, then recheck every listing."""
        reader = self.service.attempts
        previous, self.inventories.attempts = self.inventories.attempts, None
        if previous is not None and previous[0] is reader:
            snapshot = previous[1]
            records = self.read('attempts read', reader.recheck_inventory, snapshot, progress=self)
            if records is snapshot[0] and reader.inventory_complete():
                self.inventories.attempts = previous
                return records
        else:
            records = self.read('attempts read', reader._all_current, progress=self)
        if reader.inventory_complete():
            self.inventories.attempts = reader, reader.inventory_snapshot(records), None
        return records

    def attempt_view(self, records):
        reader = self.service.attempts
        previous = self.inventories.attempts
        if previous is not None and previous[0] is reader and previous[1][0] is records:
            if previous[2] is not None:
                return previous[2]
        view = self.read('attempts read', _attempt_view, records, reader, self)
        if (previous is not None and previous[0] is reader and previous[1][0] is records
                and view.stamped and reader.inventory_complete()):
            self.inventories.attempts = reader, previous[1], view
        return view

    def messages(self):
        store = self.service.store
        previous, self.inventories.closure = self.inventories.closure, None
        messages = self.read('store read', store.canonical_inventory)
        if previous is not None and previous[0] is store and previous[1] is messages and store.inventory_complete():
            self.inventories.closure = previous
        return messages

    def closure(self, messages):
        store = self.service.store
        previous = self.inventories.closure
        if previous is not None and previous[0] is store and previous[1] is messages and store.inventory_complete():
            return previous[2]
        closure = self.read('store read', _closure, messages, self)
        if store.inventory_complete():
            self.inventories.closure = store, messages, closure
        return closure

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
            preliminary_deferred=progress.preliminary_deferred,
            negatives_skipped=progress.skipped, locked_attempts_examined=progress.locked_examined,
            negative_reasons=progress.reasons, native_records_read=progress.native_reads,
            native_records_new=progress.native_new, native_records_changed=progress.native_changed,
            native_records_equal=progress.native_equal, native_records_failed=progress.native_failed,
            seat_selections_completed=progress.seats_completed)
    return result


def _run(service, limit, counts, progress):
    from . import lifecycle, post
    if service.ledger.catching_up():
        progress.phase = 'ledger catch-up'
        return {**counts, 'held': 'ledger catch-up'}
    progress.phase = 'recovery'
    recovered = _recover(service, progress, counts, limit)
    if recovered is not None:
        return recovered
    records, scope = _read_selection_inventory(progress)
    messages = progress.messages()
    candidates, pinned, pinned_seats, progress.candidates = _selection(service, records, messages, progress)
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
    if cursor is not None and names:
        position = bisect_left(names, cursor)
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
                    selection = None
                    if scope is not None and name not in candidates:
                        messages = progress.messages()
                        try:
                            selection = select_seat(service, name, records, messages, pinned, progress, scope=scope)
                        except _SelectionChanged:
                            scope = None
                    # A likely move goes directly to the whole proof. A scoped
                    # reading can only finish a quiet selection.
                    if (scope is None or name in candidates
                            or (selection is not None and (selection.attempts or selection.journals))):
                        records, scope = _read_selection_inventory(progress)
                        messages = progress.messages()
                        selection = select_seat(service, name, records, messages, pinned, progress)
                    if selection is None:
                        continue
                    if progress.selection_unproved:
                        progress.selection_incomplete = True
                    else:
                        progress.seats_completed += 1
                    mine = dict(list(selection.attempts.items())[:max(0, limit - counts['attempts'])])
                    selected = selection.journals[:limit]
                    if mine or selected:
                        progress.retirable += len(mine) + len(selected)
                        progress.phase = 'batch'
                        _batch(service, name, mine, selected, progress, counts, selection.known,
                               attempt_proofs=selection.proofs)
                        return _prune_watch_evidence(service, counts, progress, limit, records=records)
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


@dataclass(frozen=True)
class SeatSelection:
    known: dict
    attempts: dict
    proofs: dict
    journals: list
    eligibility: _Eligibility


def select_seat(service, name, records, messages, pinned, progress, *, targets=None, legacy=False, scope=None):
    """Apply production move predicates without taking locks or writing anything."""
    from . import pending, receipt_refresh

    progress.selection_unproved = False
    launch_path = trusted_files.path(service.runtime, name, trusted_files.LAUNCH)
    launch_stamp = _launch_stamp(launch_path)
    try:
        launch = json.loads(launch_path.read_text())
        live_join = (launch['pane'], launch['pid'], launch['at'])
        if (not isinstance(live_join[0], str) or not live_join[0]
                or type(live_join[1]) is not int or live_join[1] <= 0
                or retirement_proof.moment(live_join[2]) is None or launch_stamp is None):
            raise ValueError('invalid launch identity')
    except FileNotFoundError:
        live_join = None
    except (OSError, ValueError, KeyError, TypeError):
        progress.blocked = True
        return None

    def old(attempt):
        return live_join is None or _join(attempt) != live_join

    inventory = progress.attempt_view(records)
    if not inventory.stamped:
        progress.blocked = True
        return None
    journals = None
    if scope is not None:
        journals, errors = progress.read('journals read', pending._journals, service.runtime, name, progress=progress)
        if errors or not progress.read('attempts read', scope.current, service.attempts, inventory, name, journals,
                                       progress):
            raise _SelectionChanged()
    known, groups = inventory.known, inventory.groups
    eligibility = _Eligibility(service, groups, progress.closure(messages), progress, legacy=legacy)
    current = inventory.by_seat.get(name, ()) if targets is None else sorted(
        (known[key] for key in targets if key in known), key=lambda a: (a.at, a.path.name))
    progress.phase = 'seat selection'
    mine, proofs, launch_negatives = _locked_candidates(
        current, service.attempts, name, old, eligibility, pinned, progress, targets=targets)
    complete = service.store.inventory_complete()
    if not complete and post_dir.under_post(service.store.dir):
        progress.blocked = True
        return None
    if _launch_stamp(launch_path) != launch_stamp:
        progress.blocked = True
        return None
    if complete and launch_negatives and launch_stamp is not None and live_join is not None:
        for index, (attempt, sibling) in enumerate(launch_negatives):
            if index % 200 == 0:
                progress()
            stamp = service.attempts.active_stamp(attempt)
            sibling_known = (sibling.path.parent != service.attempts.dir
                             or service.attempts.active_stamp(sibling) is not None)
            if stamp is not None and sibling_known:
                progress.reasons['current_launch'] += 1
                progress.negatives.remember(attempt.path.name, stamp, 'current_launch',
                                            (launch_stamp, sibling), progress.start)
    if journals is None:
        journals, errors = progress.read('journals read', pending._journals, service.runtime, name, progress=progress)
        if errors:
            progress.blocked = True
            return None
    progress.phase = 'eligibility'
    blocked, finished = set(), []
    for journal in journals:
        progress()
        selected = set(journal.data['attempts'])
        if not selected <= known.keys() or any(known[n].seat != name for n in selected):
            blocked.update(selected)
            progress.blocked = True
            progress.selection_unproved = True
            continue
        # A journal must still have its ordinary delivery proof. A superseded
        # carriage or a positive proof for an attempt grants no new journal proof.
        if (journal.data['phase'] not in JOURNALS or receipt_refresh.unfinished(journal.data)
                or any(eligibility.legacy_proof(known[n].message) is None
                       or any(a.result not in FINISHED or not old(a) for a in groups[known[n].message])
                       for n in selected)):
            blocked.update(selected)
        else:
            finished.append(journal)
    progress.reasons['journal_blocked'] += len(mine.keys() & blocked)
    pointer = service.runtime / 'service.delivery'
    if not _boundary_absent(pointer):
        try:
            relative = json.loads(pointer.read_text())['journal']
            inflight = service.runtime / relative
            own = next((journal for journal in journals if journal.path == inflight), None)
            if own:
                cited = set(own.data['attempts'])
                if cited <= known.keys():
                    progress.reasons['service_boundary'] += len((mine.keys() & cited) - blocked)
                blocked.update(cited)
                progress.blocked = True
                progress.selection_unproved = True
            elif not inflight.is_file():
                progress.blocked = True
                return None
        except (OSError, ValueError, KeyError, TypeError):
            progress.blocked = True
            return None
    return SeatSelection(known, {n: a for n, a in mine.items() if n not in blocked}, proofs,
                         [journal for journal in finished if not set(journal.data['attempts']) & blocked],
                         eligibility)


def reading(runtime):
    """Derived display evidence only; never a retirement eligibility decision."""
    try:
        path = runtime / STATUS
        if path.stat().st_size > 4096:
            return 'retirement status unreadable'
        data = json.loads(path.read_text())
        if (not isinstance(data, dict) or set(data) != {'format', 'since', 'phase', 'misses'}
                or type(data['format']) is not int or data['format'] not in (2, 3)
                or type(data['misses']) is not int
                or not 1 <= data['misses'] <= (2 if data['format'] == 2 else STALLED_SLICES)
                or type(data['since']) not in (int, float) or data['phase'] not in PHASES):
            return 'retirement status unreadable'
        age = time.time() - data['since']
        if not 0 <= age < float('inf'):
            return 'retirement status unreadable'
        if data['format'] == 3 and age >= STALLED_AFTER and data['misses'] == STALLED_SLICES:
            return f"retirement stalled: {data['phase']}"
        return None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError):
        return 'retirement status unreadable'


@dataclass(frozen=True)
class _Streak:
    since: float
    misses: int
    wall: float
    monotonic: float


def _status(service, result, observation, started):
    path = service.runtime / STATUS
    progress = getattr(service, '_post_retirement_progress', None)
    complete = (not result.get('paused') and not result.get('held')
                and observation['candidates'] == 0 and not observation['blocked']
                and not getattr(progress, 'selection_incomplete', False)
                and not getattr(progress, 'watch_pending', False))
    if (complete or result['attempts'] or result['journals'] or observation.get('seat_selections_completed')
            or observation.get('native_records_new') or observation.get('native_records_changed')):
        service._post_retirement_streak = None
        path.unlink(missing_ok=True)
        return
    wall = time.time()
    previous = getattr(service, '_post_retirement_streak', None)
    if previous is not None and (wall < previous.wall or started < previous.monotonic):
        previous = None
    if result.get('held') == 'ledger catch-up':
        if previous is None:
            service._post_retirement_streak = None
            path.unlink(missing_ok=True)
        return  # accounting holds run no retirement work
    since = wall if previous is None else previous.since
    misses = 1 if previous is None else min(STALLED_SLICES, previous.misses + 1)
    service._post_retirement_streak = _Streak(since, misses, wall, started)
    durable.replace_file(path, json.dumps(dict(format=3, since=since, phase=observation['phase'], misses=misses)) + '\n')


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
    reads = getattr(service, '_post_retirement_reads', None)
    if reads is not None and any(now >= retry for retry in reads.retry.values()):
        expired = True
    gate = None
    if getattr(service, 'ship', None) is not None and getattr(service, 'ledger', None) is not None:
        from .retirement_gate import Gate
        if getattr(service, 'post_retirement_gate', None) is None:
            service.post_retirement_gate = Gate()
        gate = service.post_retirement_gate
        if expired:
            gate.reject()
        if not gate.begin(service, now):
            from . import service_wait
            service_wait.defer(service, at=gate.until)
            return
    elif not idle and not expired and now < getattr(service, 'post_retirement_due', 0):
        return
    result = None
    try:
        result = (run(service, complete_reads=True, prior_names=gate.prior()) if gate is not None
                  else run(service, complete_reads=True))
    finally:
        recheck_at = getattr(getattr(service, '_post_retirement_negatives', None), 'until', None)
        reads = getattr(service, '_post_retirement_reads', None)
        retry_at = min(reads.retry.values(), default=None) if reads is not None else None
        if retry_at is not None:
            recheck_at = retry_at if recheck_at is None else min(recheck_at, retry_at)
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
        from . import service_wait
        if result.get('paused') or result.get('failed') or gate is not None and gate.sweep is not None:
            service_wait.defer(service)
        elif gate is not None and gate.until is not None:
            service_wait.defer(service, at=gate.until)
        _status(service, result, observation, now)
        # Catch-up gates retirement before any inventory/pass can begin.
        # Actual passes, including failures and zero moves, always have a line.
        if result.get('held') != 'ledger catch-up':
            service.log('post-retired', **result, **observation)
