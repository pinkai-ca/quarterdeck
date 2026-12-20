"""Counted fresh-start attempts: one bounded outcome per filed attempt, kept apart from the queue that carried it.

A counted fresh start is filed with the service alone (cli.relaunch, request_queue.file_counted). The durable queue
publication is the one filing point: before it nothing exists, and metadata without a published request is no
attempt. From that publication on the service owns the act. Until the service's first write, the published queue entry
(its metadata: the attempt's name and binding) is the attempt's pending identity; the service then writes this
attempt's record at its claim, marks it started when the act saves its use, and writes its terminal outcome before the
answer that ends the queue's evidence (request_queue.answer). The record is the attempt's alone, under its own name: a
later attempt never replaces it, and neither does the queue's retirement, the removal of an answer, nor the per-request
use file (handoff_refresh._save), whose checks stay authoritative.

Every field is fixed: names, ids, the launch binding, the joined record, booleans and one outcome word from OUTCOMES.
No notice, no proof line and no error text is kept. A missing or unreadable outcome reads 'unknown', which never
authorizes reuse. At most BOUND records per seat are kept; only settled ones are pruned."""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from . import durable, post
from .ship import ShipError

BOUND = 32  # records kept per seat; only settled ones are pruned
RECORD_BYTES = 4096  # one record's bound: a larger file is unreadable, never trusted
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,127}')
PHASES = ('claimed', 'started', 'done', 'failed', 'refused', 'unknown')
SETTLED = frozenset({'done', 'failed', 'refused', 'unknown'})  # ended: never filed again (a refused, unspent one excepted)
PRUNABLE = frozenset({'done', 'failed', 'refused'})  # resolved: unknown is unresolved, kept, and counts in the bound
OUTCOMES = ('done', 'refused-stale', 'refused-unsettled', 'refused-publication', 'refused-record-changed',
            'refused-launch-changed', 'refused-superseded', 'refused-cancelled', 'refused', 'failed-after-start',
            'unknown')
TARGET = ('seat', 'counted_request', 'handoff', 'origin')  # one act: its seat, request, handoff and launch
IDENTITY = (*TARGET, 'joined_record')  # an attempt's whole binding: the act and the record it was filed against
FIELDS = frozenset({'version', 'attempt', *IDENTITY, 'caller', 'own', 'release', 'filed_at', 'phase', 'outcome',
                    'unspent', 'updated_at'})


def folder(runtime: Path, seat: str) -> Path:
    if not NAME.fullmatch(seat):
        raise ShipError('an attempt needs a plain seat name')
    return Path(runtime) / 'post' / 'refresh-attempts' / seat


def path(runtime: Path, seat: str, attempt: str) -> Path:
    if not NAME.fullmatch(attempt):
        raise ShipError('an attempt needs a plain name')
    return folder(runtime, seat) / f'{attempt}.json'


def counted(meta) -> bool:
    """Whether a relaunch request's metadata carries a counted attempt's binding."""
    return (isinstance(meta, dict) and isinstance(meta.get('attempt'), str) and NAME.fullmatch(meta['attempt'])
            is not None and isinstance(meta.get('expected_handoff'), str) and bool(meta['expected_handoff']))


def binding(meta, seat, data) -> dict:
    """The attempt's binding as its filer published it: the metadata's binding and the request body's own option."""
    return dict(attempt=meta['attempt'], seat=seat, counted_request=meta.get('counted_request'),
                handoff=meta.get('expected_handoff'), origin=meta.get('origin'),
                joined_record=meta.get('counted_record'), caller=meta.get('caller'),
                own='own' in meta,
                release=(data.get('release') is True) if isinstance(data, dict) and data else meta.get('attempt_release')
                is True,
                filed_at=meta.get('created_at'))


def _valid(record) -> bool:
    return (isinstance(record, dict) and record.keys() == FIELDS and record['version'] == 1
            and isinstance(record['attempt'], str) and NAME.fullmatch(record['attempt']) is not None
            and isinstance(record['seat'], str) and record['phase'] in PHASES and record['outcome'] in (None, *OUTCOMES)
            and isinstance(record['own'], bool) and isinstance(record['release'], bool)
            and isinstance(record['unspent'], bool)
            and (record['phase'] in SETTLED) == (record['outcome'] is not None))


def read(file: Path) -> dict:
    """One record, bounded and validated; anything else raises, and its caller holds."""
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > RECORD_BYTES:
            raise ValueError('attempt record out of form')
        raw = os.read(fd, RECORD_BYTES + 1)
    finally:
        os.close(fd)
    record = json.loads(raw)
    if not _valid(record) or record['attempt'] != file.stem:
        raise ValueError('attempt record out of form')
    return record


def records(runtime: Path, seat: str) -> list[dict]:
    """This seat's records alone. An unreadable one raises: nothing is decided past it."""
    where = folder(runtime, seat)
    try:
        names = sorted(entry for entry in os.listdir(where) if entry.endswith('.json'))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        try:
            record = read(where / name)
        except FileNotFoundError:
            continue  # pruned meanwhile
        except (OSError, ValueError, TypeError) as error:
            raise ShipError(f'{seat}: a counted fresh-start attempt record cannot be read ({name}); held') from error
        if record['seat'] != seat:
            raise ShipError(f'{seat}: a counted fresh-start attempt record names another seat ({name}); held')
        found.append(record)
    return found


def _write(runtime: Path, record: dict) -> None:
    text = json.dumps(record, sort_keys=True) + '\n'
    if not _valid(record) or len(text.encode()) > RECORD_BYTES:
        raise ShipError('attempt record out of form; not written')
    target = path(runtime, record['seat'], record['attempt'])
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, text)


def _existing(runtime, seat, attempt):
    try:
        return read(path(runtime, seat, attempt))
    except FileNotFoundError:
        return None


def claimed(runtime: Path, request: Path, meta: dict, data: dict) -> None:
    """The service's first write for this attempt, at its claim: the binding from the queue metadata, phase claimed.
    A record already written (a claim taken again after a service restart) keeps its phase."""
    seat = data.get('seat')
    if data.get('kind') != 'relaunch' or not isinstance(seat, str) or not counted(meta):
        return
    if _existing(runtime, seat, meta['attempt']) is not None:
        return
    now = post.now().isoformat()
    _write(runtime, dict(binding(meta, seat, data), version=1, phase='claimed', outcome=None, unspent=False,
                         updated_at=now))


def started(runtime: Path, request: Path | None) -> None:
    """The act saved its use: the attempt is started. Only a claimed record moves; nothing is created here."""
    if request is None:
        return
    from . import request_queue
    try:
        meta = request_queue.metadata(request)
        data = request_queue.load(request.with_suffix('.claimed')) if not request.exists() else request_queue.load(request)
    except (OSError, ValueError, ShipError):
        return
    seat = data.get('seat') if isinstance(data, dict) else None
    if not isinstance(seat, str) or not counted(meta):
        return
    record = _existing(runtime, seat, meta['attempt'])
    if record is not None and record['phase'] == 'claimed':
        _write(runtime, dict(record, phase='started', updated_at=post.now().isoformat()))


def classify(proof: str, *, seat: str, counted_request, was_started: bool) -> tuple[str, str]:
    """(phase, outcome) for a request's answer, by its fixed forms alone. Only the act's own start line is done."""
    from .handoff_refresh import COUNTED_UNSETTLED, started_line
    from .harness.resume_target import NEW_CONVERSATION
    first = proof.splitlines()[0] if proof.strip() else ''
    if isinstance(counted_request, str):
        # The start line for this seat and request, first; or immediately after this seat's own explicit-fresh line
        # (Seat.fresh puts it first for a person's seat). Exact lines at literal LF boundaries, nothing later.
        start = started_line(seat, counted_request)
        lines = proof.split('\n')
        if lines[0] == start or (lines[0] == f'{seat} {NEW_CONVERSATION} on the explicit fresh request.'
                                 and len(lines) > 1 and lines[1] == start):
            return 'done', 'done'
    lowered = proof.lower()
    if first.startswith('failed:'):
        # After its use was saved it failed after it began; a failure the record never saw start proves nothing.
        return ('failed', 'failed-after-start') if was_started else ('unknown', 'unknown')
    from .request_queue import STALE_CLAIM_ENDED
    if first.startswith('unknown:') or 'outcome unknown' in lowered or STALE_CLAIM_ENDED in proof:
        return 'unknown', 'unknown'  # a dead claim, cancelled or settled after its owner ended: its use is unknown
    if 'superseded' in lowered:
        return 'refused', 'refused-superseded'
    if 'cancel' in lowered:
        return 'refused', 'refused-cancelled'
    if first.startswith('refused:') or not was_started:
        if COUNTED_UNSETTLED in proof or 'unsettled' in lowered:
            return 'refused', 'refused-unsettled'
        if 'launch changed' in lowered:
            return 'refused', 'refused-launch-changed'
        if 'record' in lowered and ('changed' in lowered or 'not joined' in lowered):
            return 'refused', 'refused-record-changed'
        if 'publication' in lowered or 'posting proof' in lowered:
            return 'refused', 'refused-publication'
        if 'stale' in lowered:
            return 'refused', 'refused-stale'
        return 'refused', 'refused'
    return 'unknown', 'unknown'


def _attempt_unspent(runtime, seat, counted_request) -> bool:
    """Whether a refused attempt left its request unspent, by the existing per-request use rule (handoff_refresh.check):
    every use for this request, read by its request first and whatever its time, must be this seat's refusal saved as
    unspent. No use at all means the act never began. An unreadable, inconsistent or spent use, older than this filing
    or not, means spent; so does a use record that cannot be read at all."""
    from . import handoff_refresh
    try:
        uses = [use for use in handoff_refresh.records(runtime) if use.get('order') == counted_request]
    except Exception:
        return False
    return all(use.get('seat') == seat and use.get('phase') == 'refused' and use.get('unspent') is True
               for use in uses)


def settle(runtime: Path, request: Path, proof: str) -> None:
    """The attempt's terminal outcome, written by the service alone before its answer (Service: its answers and
    finish_request_terminal). Where its claim record was never written, it is made here from the queue's metadata and
    body. A failure to save raises to the service, which answers anyway, never replays, and keeps the queue's metadata
    as the last evidence: lookup then reads the attempt as unknown."""
    from . import request_queue
    meta = request_queue.metadata(request)
    if not counted(meta):
        return
    raw = request if request.exists() else request.with_suffix('.claimed')
    data = request_queue.load(raw)
    seat = data.get('seat') if isinstance(data, dict) else None
    if data.get('kind') != 'relaunch' or not isinstance(seat, str):
        return
    record = _existing(runtime, seat, meta['attempt'])
    if record is not None and record['phase'] in SETTLED:
        return  # settled once; a later answer of the same request never rewrites it
    base = record or dict(binding(meta, seat, data), version=1, phase='claimed', outcome=None, unspent=False,
                          updated_at=None)
    phase, outcome = classify(proof, seat=seat, counted_request=base['counted_request'],
                              was_started=base['phase'] == 'started')
    unspent = phase == 'refused' and _attempt_unspent(runtime, seat, base['counted_request'])
    _write(runtime, dict(base, phase=phase, outcome=outcome, unspent=unspent, updated_at=post.now().isoformat()))
    prune(runtime, seat)


def prune(runtime: Path, seat: str) -> None:
    """Keep at most BOUND records: the oldest settled ones go; a pending or unresolved one never does."""
    try:
        kept = records(runtime, seat)
    except ShipError:
        return  # an unreadable record holds every decision; nothing is pruned past it
    settled = sorted((r for r in kept if r['phase'] in PRUNABLE), key=lambda r: (r['updated_at'] or '', r['attempt']))
    for record in settled[:max(0, len(kept) - BOUND)]:
        path(runtime, seat, record['attempt']).unlink(missing_ok=True)


def _queue_entries(runtime: Path, seat: str) -> dict:
    """Published, unsettled queue entries of this seat that carry a counted attempt: pending identity until the
    service's first write."""
    from . import request_queue
    found = {}
    where = Path(runtime) / 'requests'
    try:
        names = sorted(os.listdir(where))
    except FileNotFoundError:
        return found
    for name in names:
        if not name.endswith(('.json', '.claimed')):
            continue
        entry = where / name
        request = entry.with_suffix('.json')
        try:
            data = request_queue.load(entry)
            meta = request_queue.metadata(request)
        except FileNotFoundError:
            continue  # moved meanwhile: the caller's second scan sees where it went
        except (OSError, ValueError, TypeError, ShipError):
            continue  # an unrelated unreadable request keeps its own named outcome
        if not isinstance(data, dict) or data.get('kind') != 'relaunch' or data.get('seat') != seat or not counted(meta):
            continue  # a cancelled or superseded attempt stays pending here until the service settles its intent
        found[meta['attempt']] = dict(binding(meta, seat, data),
                                      phase='filed' if name.endswith('.json') else 'claimed',
                                      outcome=None, unspent=False, source='queue')
    return found


def _state_entries(runtime: Path, seat: str) -> dict:
    """Bindings the queue kept past its request: metadata the service touched (a claim or a terminal intent) whose
    request file and claim are gone, with no record written. Its outcome could not be saved: it is unknown, and never
    filed again. Metadata no service touched is the orphan of a cut filing, and no attempt."""
    from . import request_queue
    found = {}
    state = Path(runtime) / 'request-state'
    try:
        names = sorted(os.listdir(state))
    except FileNotFoundError:
        return found
    for name in names:
        if not name.endswith('.state'):
            continue
        request = Path(runtime) / 'requests' / f'{name[:-len(".state")]}.json'
        if os.path.lexists(request) or os.path.lexists(request.with_suffix('.claimed')):
            continue  # still published: _queue_entries reads it
        try:
            meta = request_queue.metadata(request)
        except (OSError, ValueError, TypeError, ShipError):
            continue
        if (not counted(meta) or meta.get('attempt_seat') != seat
                or not ('claim_owner' in meta or 'terminal' in meta)):
            continue
        found[meta['attempt']] = dict(binding(meta, seat, {}), phase='unknown', outcome='unknown', unspent=False,
                                      source='state')
    return found


def _published(runtime: Path, attempt: str) -> bool:
    request = Path(runtime) / 'requests' / f'{attempt}.json'
    return os.path.lexists(request) or os.path.lexists(request.with_suffix('.claimed'))


def _scan(runtime: Path, seat: str) -> list[dict]:
    entries = {}
    for record in records(runtime, seat):
        entry = dict(record, source='record')
        if record['phase'] not in SETTLED and not _published(runtime, record['attempt']):
            # Claimed or started, and its queue evidence is gone without a saved outcome: unknown, never pending.
            entry.update(phase='unknown', outcome='unknown', unspent=False)
        entries[record['attempt']] = entry
    for attempt, entry in {**_state_entries(runtime, seat), **_queue_entries(runtime, seat)}.items():
        entries.setdefault(attempt, entry)
    return sorted(entries.values(), key=lambda e: (e.get('filed_at') or '', e['attempt']))


def lookup(runtime: Path, seat: str) -> list[dict]:
    """Every attempt of this seat: its records, then its published entries not yet recorded. Read twice to agree; a
    request that keeps moving while read holds. Read only."""
    for _ in range(3):
        first, second = _scan(runtime, seat), _scan(runtime, seat)
        if first == second:
            return second
    raise ShipError(f'{seat}: its counted fresh-start attempts kept moving while read; held')


def target(entry) -> tuple:
    return tuple(entry.get(key) for key in TARGET)


def identity(entry) -> tuple:
    return tuple(entry.get(key) for key in IDENTITY)


def line(entry) -> str:
    """One attempt in fixed words and ids only."""
    phase = entry['phase']
    state = entry['outcome'] if phase in SETTLED else ('pending' if phase == 'filed' else phase)
    unspent = ', unspent' if entry.get('unspent') else ''
    return (f"attempt {entry['attempt']}: request {entry.get('counted_request')}, handoff {entry.get('handoff')}, "
            f"filed {entry.get('filed_at')}: {state}{unspent}")


def render(runtime: Path, seat: str, attempt: str | None = None) -> str:
    """qd fresh SEAT --outcome [ATTEMPT]: read only, with or without the service. It never files, selects or starts."""
    entries = lookup(runtime, seat)
    if attempt:
        if not NAME.fullmatch(attempt):
            raise ShipError(f'{seat}: {attempt!r} is not an attempt name')
        chosen = [entry for entry in entries if entry['attempt'] == attempt]
        if len(chosen) != 1:
            return (f'{seat}: attempt {attempt}: unknown; no record or published request of it can be read. '
                    'That never means nothing started.')
        return f'{seat}: {line(chosen[0])}'
    if not entries:
        return f'{seat}: no counted fresh-start attempt is recorded or pending'
    return '\n'.join([f'{seat}: counted fresh-start attempts, newest first:',
                      *(f'  {line(entry)}' for entry in reversed(entries))])
