"""Decision and one-use spend for a reviewed reader correction. No launch or discovery.

Adapters supply verified facts, never a retry flag. Under their source and attempt locks they
must join the original batch, all native claims (including scheduled and legacy), diagnostics,
review and installation. They must reject ambiguous, incomplete or unstable observations.
Only consume's successful return to its *current* caller permits the native claim. A stored
digest is a reference for reconciliation, never an authorization to resume execution.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
from typing import Callable

from . import release_chain as chain

MAX_ATTEMPTS = 256  # bound the journal work per locked decision, including the proposed attempt


class Held(ValueError):
    """No start. A failure after publication leaves the pair spent."""


@dataclass(frozen=True)
class Batch:
    """Original eligible batch. Times here and below are integer UTC microseconds.

    Pin covers version, target, verified source identity, archive, size and staged bytes.
    Batch identity and the original effective deadline survive all later observations.
    """

    program: str
    artifact: str
    pin: str
    baseline: str
    batch: str
    eligible: int
    deadline: int


@dataclass(frozen=True)
class Attempt:
    """A native claim joined to its terminal result. All digest fields refer to exact evidence."""

    ordinal: int
    binding: str  # digest of the original Batch
    claim: str
    predecessor: str | None
    contract: str
    result: str
    evidence: str
    finished: int
    outcome: str
    launch: str
    tools: str
    teardown: str
    spend: str | None = None  # exact common claim digest, absent for pre-cutover attempts


@dataclass(frozen=True)
class Correction:
    commit: str
    tree: str
    contract: str


@dataclass(frozen=True)
class Review:
    """Authenticated review of the comparison on precisely the latest hold's evidence."""

    receipt: str
    prior: str  # history_digest through the exact terminal hold
    comparison: str
    evidence: str  # exact pinned input compared under both contracts
    old_contract: str
    correction: Correction
    at: int


@dataclass(frozen=True)
class Snapshot:
    original: Batch
    current: Batch | None  # recomputed from the locked batch, source, verified bytes and baseline
    source: str
    verified_at: int
    inventory: tuple[str, ...]  # independent complete census of native claim digests, oldest first
    history: tuple[Attempt, ...]
    review: Review
    landed: Correction
    installed: Correction


def digest(record) -> str:
    return hashlib.sha256(chain.canonical(asdict(record))).hexdigest()


def _prefixes(rows):
    # Bind older contracts too. A later projection cannot drop or rewrite an earlier spend.
    prefix = hashlib.sha256()
    for row in rows:
        prefix.update(bytes.fromhex(digest(row)))
        yield prefix.hexdigest()


def history_digest(rows: tuple[Attempt, ...]) -> str:
    return tuple(_prefixes(rows))[-1]


def _digests(*values):
    return all(type(value) is str and chain.DIGEST.fullmatch(value) for value in values)


def _time(*values):
    return all(type(value) is int and value >= 0 for value in values)


def _identity(program, artifact):
    if type(program) is not str or not chain.NAME.fullmatch(program) or not _digests(artifact):
        raise Held('invalid program or artifact')


def _history(snapshot):
    if (type(snapshot) is not Snapshot or type(snapshot.original) is not Batch
            or type(snapshot.review) is not Review or type(snapshot.review.correction) is not Correction):
        raise Held('missing batch or review')
    batch, rows = snapshot.original, snapshot.history
    _identity(batch.program, batch.artifact)
    if not (_digests(batch.pin, batch.baseline, batch.batch) and _time(batch.eligible, batch.deadline)
            and batch.eligible < batch.deadline):
        raise Held('invalid original batch')
    if (type(rows) is not tuple or not 0 < len(rows) < MAX_ATTEMPTS
            or any(type(row) is not Attempt for row in rows)
            or tuple(row.claim for row in rows) != snapshot.inventory):
        raise Held('incomplete native inventory')
    binding = digest(batch)
    previous, finished = None, batch.eligible
    claims, spent = set(), set()
    for ordinal, row in enumerate(rows, 1):
        if (type(row.ordinal) is not int or row.ordinal != ordinal or row.binding != binding
                or row.predecessor != previous or not _time(row.finished) or row.finished < finished
                or not _digests(row.claim, row.result, row.evidence, row.contract, row.teardown)
                or row.claim in claims):
            raise Held('conflicting native history')
        if (row.launch != 'confirmed' or row.tools != 'settled'
                or row.outcome not in ('reader-only', 'held')):
            raise Held('unresolved or ineligible native result')
        # Legacy contracts may repeat. Once a common claim appears every successor needs one.
        if row.spend is not None:
            if ordinal == 1 or not _digests(row.spend) or row.contract in spent:
                raise Held('conflicting reviewed history')
        elif ordinal > 1 and rows[ordinal - 2].spend is not None:
            raise Held('missing reviewed spend')
        claims.add(row.claim)
        spent.add(row.contract)
        previous, finished = row.claim, row.finished
    return tuple(_prefixes(rows))


def assess(snapshot: Snapshot, now: int) -> None:
    """Explain the first refusal by raising Held. A preview never confers permission."""
    _assess(snapshot, _history(snapshot), now)


def _assess(snapshot, prefixes, now):
    original, prior, review = snapshot.original, snapshot.history[-1], snapshot.review
    if prior.outcome != 'reader-only':
        raise Held('latest hold is not solely a reader mismatch')
    if snapshot.source == 'inconclusive':
        raise Held('wait for the next look')
    if (snapshot.source != 'current' or snapshot.current != original
            or digest(snapshot.current) != digest(original)):
        raise Held('source, pin, batch or baseline changed')
    if (not _time(now, review.at, snapshot.verified_at)
            or not prior.finished <= review.at <= snapshot.verified_at <= now < original.deadline):
        raise Held('outside the original window or stale evidence')
    if (not _digests(review.receipt, review.comparison) or review.prior != prefixes[-1]
            or review.evidence != prior.evidence or review.old_contract != prior.contract):
        raise Held('review does not bind the latest hold')
    fix = review.correction
    if (not all(type(value) is str and chain.OBJECT.fullmatch(value) for value in (fix.commit, fix.tree))
            or not _digests(fix.contract) or fix != snapshot.landed or fix != snapshot.installed):
        raise Held('reviewed correction is not landed and installed')
    if any(row.contract == fix.contract for row in snapshot.history):
        raise Held('contract already spent')


def _folder(place, artifact):
    # Keep the existing chain's digest records and stage markers untouched.
    root = place / 'reviewed-v1'
    chain._private_directory(root)
    folder = root / artifact
    chain._private_directory(folder)
    info = folder.lstat()
    return chain.Place(folder, identity=(info.st_dev, info.st_ino))


def _check_folder(place):
    chain._check_directory(place)
    info = place.lstat()
    if (info.st_dev, info.st_ino) != place.identity:
        raise Held('journal changed under lock')


def _reconcile(folder, snapshot, prefixes):
    """Join every durable claim once. A cut before native start leaves an unmatched spend."""
    expected = {row.contract + '.json': row for row in snapshot.history if row.spend is not None}
    receipts = set()
    with os.scandir(folder) as entries:
        for entry in entries:
            row = expected.pop(entry.name, None)
            if row is None or not entry.is_file(follow_symlinks=False):
                raise Held('unmatched spend requires reconciliation')
            saved = chain._read_json(folder / entry.name)
            prior = snapshot.history[row.ordinal - 2]
            if (not isinstance(saved, dict) or saved.get('format') != 1
                    or hashlib.sha256(chain.canonical(saved)).hexdigest() != row.spend
                    or saved.get('ordinal') != row.ordinal or saved.get('contract') != row.contract
                    or saved.get('binding') != row.binding or saved.get('predecessor') != row.predecessor
                    or saved.get('prior') != prefixes[row.ordinal - 2]
                    or not _time(saved.get('at')) or not prior.finished <= saved['at'] <= row.finished):
                raise Held('conflicting spend requires reconciliation')
            review = saved.get('review')
            if (not isinstance(review, dict) or not _digests(review.get('receipt'))
                    or review['receipt'] in receipts or review['receipt'] == snapshot.review.receipt):
                raise Held('missing or reused review')
            receipts.add(review['receipt'])
    if expected:
        raise Held('missing durable spend')


def consume(runtime: Path, program: str, artifact: str, read: Callable[[], Snapshot],
            clock: Callable[[], int]) -> str:
    """For the batch consume slot, before the native marker. Never hold this lock over a launch.

    The caller holds source then campaign locks, keeping its verified inputs stable through
    native start. Read revalidates local evidence under the final program lock. Propagate
    every exception, including failed persistence or readback, without starting anything.
    """
    _identity(program, artifact)
    with chain._locked(runtime, program) as place:
        if place is None:
            raise Held('release journal busy')
        snapshot = read()
        prefixes = _history(snapshot)
        if (snapshot.original.program, snapshot.original.artifact) != (program, artifact):
            raise Held('wrong locked artifact')
        folder = _folder(place, artifact)
        _reconcile(folder, snapshot, prefixes)
        _check_folder(place)
        at = clock()
        _assess(snapshot, prefixes, at)
        prior = snapshot.history[-1]
        review = snapshot.review
        claim = dict(format=1, binding=prior.binding, ordinal=prior.ordinal + 1,
                     predecessor=prior.claim, prior=review.prior, contract=review.correction.contract,
                     review=asdict(review), verified_at=snapshot.verified_at, at=at)
        name = claim['contract'] + '.json'
        chain._durable(folder, name, claim, exclusive=True)
        _check_folder(place)
        _check_folder(folder)
        if not chain._same(chain._read_json(folder / name), claim):
            raise Held('cannot confirm durable spend')
        end = clock()
        if not _time(end) or not at <= end < snapshot.original.deadline:
            raise Held('clock changed or deadline reached after spend')
        return hashlib.sha256(chain.canonical(claim)).hexdigest()
