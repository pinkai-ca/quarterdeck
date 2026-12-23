"""Antigravity's check-only deadline reading: the last stage its record proves for a check's confirmed input.

Supplied to the generic check through ``capabilities.check_deadline_reader`` and called once, at a minimal check's first
failed wait. One read-only snapshot of the joined record, through the wire reader's own query, is read for the turn
that the check's exact confirmed input opened, and the last proved stage is named by one of ``STAGES``. A stage the
record cannot prove is unknown: nothing is inferred from an open turn or from time. The step and status constants and
the tool failure helper are the record reader's own, imported as they stand; the reader and its stamp are unchanged.
"""

from __future__ import annotations

from .antigravity_record import (
    ABORTED_STATUSES, ACTIVE_STATUSES, EXECUTOR_CANCELED, KNOWN_STATUSES, STEP_GENERIC, STEP_PLANNER_RESPONSE,
    STEP_USER_INPUT, TERMINATION_REASONS, _tool_failed,
)
from .antigravity_wire import _bytes, _int, _proto, _snapshot_query, _str
from .base import record_fingerprint
from ..input_receipt import same_text

STAGES = ('input-only', 'planner-reply', 'tool-pending', 'tool-completed', 'ended', 'unknown')


def _input_text(payload: dict) -> str | None:
    user_input = _proto(_bytes(payload, 19))
    return _str(user_input, 2) or _str(user_input, 1)


DONE = 3  # a step's own "done": the one status that proves a planner reply whole or a tool's result returned


def stage_of(steps, exec_rows, payload_text: str) -> str:
    """The last stage proved for the turn the one exact input opened; unknown wherever a step cannot be placed.

    The input must open its own execution: one already seen on an earlier step was taken into a running turn. A
    reply is a done planner step carrying the reply text the reader reads (its fields 8 or 1) and no call.
    A tool is completed only when a planner step asked for it by one id and a tool step with that id is done; one
    canceled, interrupted, in error or otherwise finished is unknown, and so is a result no request pairs, or one done
    whose error details or command outcome the reader's own _tool_failed reads as failed. A later input in the
    execution, which the reader takes into the turn, is unknown. The turn
    is ended only where the record reader would close it: its executor ended past the turn's last step, for a
    reason the reader knows, and not with a step still active unless it was canceled. As in the reader, the last
    executor row of the execution decides.
    """
    rows = []
    errors = {}
    for idx, kind, status, _, meta_blob, err_blob, payload_blob in steps:
        payload = _proto(payload_blob)
        meta = _proto(meta_blob) or (_proto(_bytes(payload, 5)) if 5 in payload else {})
        rows.append((idx, kind, status, meta, payload))
        errors[idx] = err_blob
    opened = [row for row in rows if row[1] == STEP_USER_INPUT
              and (text := _input_text(row[4])) is not None and same_text(text, payload_text)]
    if len(opened) != 1:
        return 'unknown'  # absent, or typed twice: never guessed between
    start, _, status, meta, _ = opened[0]
    execution = _str(meta, 12)
    if not execution or status not in KNOWN_STATUSES:
        return 'unknown'
    if any(row[0] < start and _str(row[3], 12) == execution for row in rows):
        return 'unknown'  # an input taken into a running execution, not the opening of its own turn
    later = [row for row in rows if row[0] > start]
    if any(row[2] not in KNOWN_STATUSES or _str(row[3], 12) != execution for row in later):
        return 'unknown'  # another execution, an unplaced step or a status the reader does not know
    if any(row[1] == STEP_USER_INPUT for row in later):
        return 'unknown'  # an input the reader takes into the turn, leaving its activity as it was: never decided here
    active = status in ACTIVE_STATUSES  # as the reader keeps it: the latest active or aborted status decides
    for row in later:
        if row[2] in ACTIVE_STATUSES | ABORTED_STATUSES:
            active = row[2] in ACTIVE_STATUSES
    final = max((row[0] for row in later), default=start)
    ends = [(_int(executor, 1), _int(executor, 3)) for executor in (_proto(data) for _, data in exec_rows)
            if _str(executor, 9) == execution]
    if ends:
        reason, through = ends[-1]  # the reader keeps the last row of an execution, in the query's order
        if reason in TERMINATION_REASONS and (reason == EXECUTOR_CANCELED or not active) \
                and (through is None or through >= final):
            return 'ended'
        return 'unknown'  # an execution whose end the reader would not accept
    requested: set[str] = set()
    pending: set[str] = set()
    last = 'input-only'
    for idx, kind, status, meta, payload in later:
        if kind == STEP_PLANNER_RESPONSE:
            if status != DONE:
                return 'unknown'  # a reply still generating, or cut off: incomplete
            planner = _proto(_bytes(payload, 20))
            calls = [_str(_proto(call), 1) for call in planner.get(7, ())]
            if any(not call or call in requested for call in calls) or len(set(calls)) != len(calls):
                return 'unknown'  # a call without its id, or asked twice in any step: no pairing is proved
            if not calls and not (_str(planner, 8) or _str(planner, 1)):
                return 'unknown'  # neither a call nor a reply the reader would read: not proved a reply
            requested.update(calls)
            pending.update(calls)
            last = 'tool-pending' if calls else 'planner-reply'
        elif kind == STEP_GENERIC or 4 in meta:
            call = _str(_proto(_bytes(meta, 4)), 1) if 4 in meta else None
            if not call or call not in pending:
                return 'unknown'  # a result no request pairs, or one already answered
            if status in ACTIVE_STATUSES:
                last = 'tool-pending'
            elif status == DONE:
                if _tool_failed(status, errors[idx], payload) is True:
                    return 'unknown'  # done, but the reader's own helper proves the tool failed
                pending.discard(call)
                last = 'tool-completed'
            else:
                return 'unknown'  # canceled, interrupted, in error or otherwise finished: not a completed tool
        else:
            return 'unknown'  # an input taken into the turn, an error step or any other kind: not a stage named here
    return 'tool-pending' if pending else last


def record_stage(seat, payload_text: str) -> str:
    """One snapshot of this check seat's joined record; any drift or failure is unknown."""
    try:
        record = seat.record()
        if record is None:
            return 'unknown'
        before = record_fingerprint(record)
        after, _, _, steps, _, exec_rows = _snapshot_query(record)
        if after != before:
            return 'unknown'  # the record moved while it was read
        return stage_of(steps, exec_rows, payload_text)
    except Exception:  # unreadable stays unknown, whatever the reader raised
        return 'unknown'
