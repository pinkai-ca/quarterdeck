"""Local failure evidence from a generated drydock's settlement wait."""

from __future__ import annotations

import json
import os
import time
from collections import deque
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from . import durable, input_receipt, post_dir
from .harness import record_file
from .ship import ShipError

REGISTRATION_MODE = b'settlement\n'
SNAPSHOTS = 'settlement-expiry'
SEATS = ('captain', 'desk', 'worker-1')  # the generated drydock's declaration
OBJECT_LIMIT = 128 * 1024
TAIL_LIMIT = 256 * 1024
ROW_LIMIT = 16
ATTEMPT_LIMIT = 4
TRACE = 'drill-submit-step'
STAGES = ('reserve', 'submit', 'publish-outcome')
OUTCOMES = ('started', 'returned', 'refused', 'raised')
ERROR_CLASSES = ('FileNotFoundError', 'PermissionError', 'TimeoutError', 'OSError',
                 'TmuxError', 'ShipError', 'ValueError', 'TypeError', 'RuntimeError')
READ_ERRORS = (OSError, ShipError, ValueError, RecursionError)
JOURNAL_KEYS = ('seat', 'message', 'identity', 'at', 'since', 'payload', 'phase', 'record',
                'shown', 'attempts', 'look', 'paste_boundary', 'receipt_refresh', 'screen_queue')
LOOK_KEYS = ('at', 'outcome', 'saw', 'reason')
PHASES = ('prepared', 'pasting', 'submitting', 'submitted', 'cancelled', 'carried',
          'withheld', 'delivered', 'queued', 'abandoned', 'unacted', 'not-in-closed-record', 'uncertain')
ATTEMPT_RESULTS = ('pending', 'typed', 'blind', 'withheld', 'cancelled', 'abandoned',
                   'queued', 'delivered', 'launch', 'watch', 'unacted', 'uncertain',
                   'not-in-closed-record', 'unsettled', 'replied')
RECORD_KEYS = ('type', 'timestamp', 'message', 'content', 'operation', 'subtype', 'sessionId', 'parentUuid')
RECORD_KINDS = ('user', 'assistant', 'system', 'queue-operation')
SIMULATOR_EVENTS = ('submitted', 'accepted', 'consumed')


def armed(runtime: Path) -> bool:
    from .pending import DRILL_CAPTURE_MARKER

    try:
        marker, _ = record_file.read_bytes(runtime / DRILL_CAPTURE_MARKER, len(REGISTRATION_MODE))
        return marker == REGISTRATION_MODE
    except OSError:
        return False


def selected(relative: Path) -> bool:
    return len(relative.parts) == 2 and relative.parts[0] == SNAPSHOTS and relative.name in {
        f'{name}.json' for name in SEATS}


def timestamp(value) -> datetime | None:
    if isinstance(value, str) and len(value) <= 40:
        with suppress(ValueError):
            at = datetime.fromisoformat(value)
            if at.tzinfo is not None:
                return at
    return None


def iso(value) -> str | None:
    at = timestamp(value)
    return at.isoformat() if at is not None else None


def known(value, choices):
    return value if isinstance(value, str) and value in choices else 'unknown'


def error_class(error: BaseException) -> str:
    return next((cls.__name__ for cls in type(error).__mro__ if cls.__name__ in ERROR_CLASSES), 'unknown')


def step(runtime, proof, stage, operation, /, *args, **kwargs):
    """Observe the call boundary without deciding its outcome or changing its exception."""
    if runtime is None:
        return operation(*args, **kwargs)

    def emit(outcome, **fields):
        from .servicectl import append_log

        with suppress(Exception):  # a diagnostic write never stops or settles the submit
            append_log(runtime, TRACE, seat=proof.data['seat'], message=proof.data['message'],
                       journal=proof.path.name, stage=stage, outcome=outcome,
                       observed_at=datetime.now().astimezone().isoformat(), **fields)

    emit('started')
    began = time.monotonic_ns()
    try:
        result = operation(*args, **kwargs)
    except BaseException as error:
        emit('raised', elapsed_ms=(time.monotonic_ns() - began) // 1_000_000, error_class=error_class(error))
        raise
    emit('refused' if stage == 'submit' and result else 'returned',
         elapsed_ms=(time.monotonic_ns() - began) // 1_000_000)
    return result


def read_object(path):
    if path is None:
        return 'unidentified', {}
    try:
        row = json.loads(post_dir.read_bytes(path, limit=OBJECT_LIMIT))
        return ('read', row) if isinstance(row, dict) else ('unreadable', {})
    except FileNotFoundError:
        return 'missing', {}
    except post_dir.ReadLimit:
        return 'over-limit', {}
    except READ_ERRORS:
        return 'unreadable', {}


def read_tail(path):
    """Project one bounded extent. A cut or malformed row makes negative evidence partial."""
    try:
        descriptor, info = record_file.open_record(path)
        try:
            offset = max(0, info.st_size - TAIL_LIMIT)
            data = os.pread(descriptor, info.st_size - offset, offset)
        finally:
            os.close(descriptor)
    except FileNotFoundError:
        return 'missing', []
    except READ_ERRORS:
        return 'unreadable', []
    partial = offset > 0 or len(data) != info.st_size - offset or bool(data and not data.endswith(b'\n'))
    lines = data.split(b'\n')[1 if offset else 0:-1]  # discard a cut first row and an unterminated last row
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            partial = True
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            partial = True
    return ('partial' if partial else 'read'), rows


def service_evidence(runtime, seat, message, journal_name, since, expiry):
    status, rows = read_tail(runtime / 'log' / 'service.jsonl')
    traces, errors = deque(maxlen=ROW_LIMIT), deque(maxlen=ROW_LIMIT)
    trace_count = error_count = 0
    for row in rows:
        moment = timestamp(row.get('observed_at') if row.get('event') == TRACE else row.get('at'))
        if moment is None or moment > expiry:
            continue
        if (row.get('event') == TRACE and row.get('seat') == seat and row.get('message') == message
                and (journal_name is None or row.get('journal') == journal_name)):
            trace_count += 1
            result = dict(at=moment.isoformat(), stage=known(row.get('stage'), STAGES),
                          outcome=known(row.get('outcome'), OUTCOMES))
            if result['outcome'] == 'raised':
                result['error_class'] = known(row.get('error_class'), ERROR_CLASSES)
            elapsed = row.get('elapsed_ms')
            if type(elapsed) is int and 0 <= elapsed < 86_400_000:
                result['elapsed_ms'] = elapsed
            traces.append(result)
        elif (row.get('event') == 'error' and row.get('step') in ('looks', 'reconcile', 'deliveries')
              and row.get('seat') in (None, seat) and row.get('message') in (None, message)
              and (since is None or moment >= since.replace(microsecond=0))):
            error_count += 1
            error = row.get('error')
            # Some service rows keep only str(error); their exception class is unavailable.
            prefix = error.partition('(')[0] if isinstance(error, str) else None
            scope = 'delivery' if row.get('message') == message else ('seat' if row.get('seat') else 'pass')
            errors.append(dict(at=moment.isoformat(), stage=row['step'], scope=scope,
                               error_class=known(prefix, ERROR_CLASSES)))
    crossed = any(row['stage'] == 'submit' and row['outcome'] in OUTCOMES[1:] for row in traces)
    started = any(row['stage'] == 'submit' and row['outcome'] == 'started' for row in traces)
    submit = 'outcome-observed' if crossed else 'start-only' if started else 'unobserved'
    return dict(status=status, submit=submit, submit_steps=list(traces), errors=list(errors),
                limited=max(trace_count, error_count) > ROW_LIMIT)


def attempt_evidence(runtime, seat, message, names):
    output = []
    for name in names[:ATTEMPT_LIMIT]:
        if not isinstance(name, str) or Path(name).name != name or not name.endswith('.json'):
            output.append(dict(status='unidentified'))
            continue
        status, data = read_object(runtime / 'post' / 'attempts' / name)
        if status == 'read' and (data.get('seat'), data.get('message')) != (seat, message):
            status = 'mismatched'
        entry = dict(status=status)
        if status == 'read':
            result = data.get('result', 'unknown')
            entry.update(at=iso(data.get('at')), launched_at=iso(data.get('launched_at')),
                         result='unfinished' if result is None else known(result, ATTEMPT_RESULTS),
                         keys=[key for key in ('at', 'launched_at', 'result', 'pane', 'pid') if key in data])
        output.append(entry)
    return dict(status='selected' if names else 'unidentified', rows=output, limited=len(names) > ATTEMPT_LIMIT)


def presence(labels, matched, complete):
    return {label: 'present' if label in matched else ('absent' if complete else 'unknown') for label in labels}


def record_evidence(home, journal, expiry):
    receipts = ('accepted', 'enqueued', 'dequeued')
    reference = journal.get('record')
    if not isinstance(reference, str):
        return dict(status='unidentified', receipts=presence(receipts, (), False))
    path = Path(reference)
    # Read only the journal's record in the simulator's default project layout.
    parts = path.relative_to(home).parts if path.is_relative_to(home) else ()
    if len(parts) != 3 or parts[0] != 'projects' or '..' in parts or path.suffix != '.jsonl':
        return dict(status='unsupported-record', receipts=presence(receipts, (), False))
    status, rows = read_tail(path)
    since, payload = timestamp(journal.get('since')), journal.get('payload')
    can_match = since is not None and isinstance(payload, str)
    matched, shapes = set(), deque(maxlen=ROW_LIMIT)
    for row in rows:
        kind, moment = known(row.get('type'), RECORD_KINDS), timestamp(row.get('timestamp'))
        if moment is None or kind == 'unknown':
            if status == 'read':
                status = 'partial'
        if moment is not None and moment > expiry:
            continue
        message = row.get('message')
        fields = message if isinstance(message, dict) else {}
        if kind == 'user' and fields.get('role') == 'user' and not row.get('isMeta'):
            label, text = 'accepted', fields.get('content')
        elif kind == 'queue-operation':
            label = {'enqueue': 'enqueued', 'dequeue': 'dequeued'}.get(known(row.get('operation'), ('enqueue', 'dequeue')))
            text = row.get('content')
        else:
            label, text = None, None
        matches = (can_match and moment is not None and moment >= since and label is not None
                   and isinstance(text, str) and input_receipt.same_text(text, payload))
        if matches:
            matched.add(label)
        shapes.append(dict(at=moment.isoformat() if moment else None, kind=kind,
                           keys=[key for key in RECORD_KEYS if key in row],
                           message_keys=[key for key in ('role', 'content', 'usage') if key in fields],
                           matches_delivery=matches))
    return dict(status=status, rows=list(shapes), limited=len(rows) > ROW_LIMIT,
                receipts=presence(receipts, matched, status == 'read' and can_match))


def simulator_evidence(home, payload):
    status, rows = read_tail(home / 'synthetic-events.jsonl')
    can_match = isinstance(payload, str)
    matched = set()
    for row in rows:
        kind = known(row.get('event'), SIMULATOR_EVENTS)
        text = row.get('text')
        if kind == 'unknown' or not isinstance(text, str):
            if status == 'read':
                status = 'partial'
        elif can_match and input_receipt.same_text(text, payload):
            matched.add(kind)
    return dict(status=status, events=presence(SIMULATOR_EVENTS, matched, status == 'read' and can_match))


def capture(runtime, seat, order, attempt, proof, elapsed, guard):
    """Snapshot only the last blocking delivery, before the drill moves on or stops its service."""
    if seat.name not in SEATS:
        return
    expiry = datetime.now().astimezone()
    message, name = order.id, None
    if proof is not None:
        message, name = proof.data.get('message'), proof.path.name
    elif attempt is not None:
        message, name = attempt.message, attempt.path.name
    path = runtime / 'post' / 'pending' / seat.name / name if name else None
    status, data = read_object(path)
    last_at = proof.data.get('at') if proof is not None else attempt.at if attempt else order.at.isoformat()
    if status == 'read' and (data.get('seat'), data.get('message')) != (seat.name, message):
        status, data = 'mismatched', {}
    look = data.get('look')
    look = look if isinstance(look, dict) else {}
    names = data.get('attempts')
    if not isinstance(names, list) or not names:
        names = [name] if name else []
    output = dict(at=expiry.isoformat(), elapsed_seconds=elapsed, guard_seconds=guard,
                  delivery='waiting-order' if message == order.id else 'earlier-delivery',
                  journal=dict(status=status, phase=known(data.get('phase'), PHASES),
                               at=iso(data.get('at')), since=iso(data.get('since')),
                               keys=[key for key in JOURNAL_KEYS if key in data],
                               look=dict(at=iso(look.get('at')), keys=[key for key in LOOK_KEYS if key in look],
                                         outcome=known(look.get('outcome'), (*PHASES, 'not submitted', 'held',
                                                                          'second delivery', 'retyping')))),
                  attempts=attempt_evidence(runtime, seat.name, message, names),
                  service=service_evidence(runtime, seat.name, message, name,
                                           timestamp(data.get('at')) or timestamp(last_at), expiry),
                  record=record_evidence(seat.home, data, expiry),
                  simulator=simulator_evidence(seat.home, data.get('payload')))
    target = runtime / SNAPSHOTS
    target.mkdir(mode=0o700, exist_ok=True)
    durable.replace_file(target / f'{seat.name}.json', json.dumps(output, indent=2, allow_nan=False) + '\n')
