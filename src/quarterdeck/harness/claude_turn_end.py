"""The end of a counted handoff's own turn, proved from its Claude Code record alone (handoff_refresh._check).

A seat whose counted handoff stands is started on what that handoff needs and nothing more: the handoff was posted in
the turn that ends its conversation, and no turn follows it. The record is read once, bounded, and proved the same
file with its prefix unchanged across the reading (compactions.PrefixProof). Within that snapshot:
- the turn's prompt is the one row whose identity is the publication's turn (the identity compactions gives it);
- the turn's end is the last system turn_duration row that descends from that prompt by its parent links, never the
  last row or a row near it;
- before the end, a typed prompt after the turn's own is a later turn, and holds; any other row is physically before
  the end and is no later turn, whatever its kind and whether it has a time of its own;
- after the end, only that turn's own trailing bookkeeping may stand, in the order the existing reader keeps
  (claude_background.BashRelaunchQueue.remember): a last-prompt of the same session bound to this exact end's leaf
  (BashRelaunchQueue.last_prompt), then a cost-state that cost_checkpoint accepts. A cost row alone binds no turn. Any
  other row after the end holds: an unknown kind, a row with no time, another session's row, a queue operation.
Rows written after the snapshot are outside it; a record that changes during the proof holds. No recognizer here is
new or looser: the trailing forms are the existing reader's own. Fixed words only; nothing of a row is returned.

A counted publication names its turn by the row that received its request (receiving_turn): the typed prompt the
compaction history gives, or, where the request's accepted watch batch ties it to the watch's callback that opened the
turn after that prompt, that callback. The compaction history never takes a callback as a turn, so without this a
request the watch delivered would name an earlier typed prompt, whose turn ended long before.
This module is outside every reader-stamp set: it is reached only through capabilities.counted_turn_end_reader and
capabilities.receiving_turn_reader.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path

from . import claude_record, compactions, record_file
from .claude_background import BashRelaunchQueue, cost_checkpoint

NOT_WHOLE = 'its record is not whole'
OTHER_FILE = "its record is not the publication's file"
CHANGED = 'its record changed while its turn end was proved'
NO_PROMPT = "its record does not hold the publication's turn exactly once"
NO_END = 'its turn has no end that descends from its prompt'
UNTIMED = 'its turn end or prompt has no time of its own'
LATER_TURN = 'a later turn began before its turn ended'
AFTER_END = 'a row after its turn end is not that turn\'s own bookkeeping'


@dataclass(frozen=True)
class TurnEnd:
    """The proved turn: its prompt's time, its end's time, the end row's id and its place, and the snapshot read."""

    started: datetime
    ended: datetime
    leaf: str
    position: int
    extent: int


def _time(row):
    text = row.get('timestamp')
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _identity(row) -> str:
    """The row's identity as the compaction history gives it: the projected row's own, else the canonical digest."""
    own = getattr(row, 'identity', None)
    return own if isinstance(own, str) else compactions.identity(row)


def _typed_prompt(row) -> bool:
    from .claude import prompt_text
    from .claude_eligibility import UNBOUND
    return row.get('type') == 'user' and prompt_text(row, UNBOUND) is not None


def receiving_turn(harness, record, reading, since, handoff_at, watched) -> str | None:
    """The identity of the watch callback that received a counted handoff's request, to bind at publication and to
    compare at each check; the reading's own turn wherever that callback is not proved.

    ``reading`` is the compaction reading of ``record``; its turn is the last typed prompt, the one row the compaction
    history takes as a turn. ``watched`` is the request's one accepted watch batch on this launch, as the start's
    native fallback reads it (handoff_refresh._request_delivery): its lower bound and the watch's marker. The callback
    is the row the start's own proof binds the request to (claude._refresh_request_root, with no direct receipt): the
    latest root input at or before ``handoff_at`` since the launch, taken only where the reader's watch receipt names
    that very row and the watch's retained binding for the batch's generation owns its task, unrivalled, with the
    batch printed within that task's window. It is bound only where, besides, it is a root notice callback of the form
    the compaction history skips, it follows the reading's typed prompt, the reading dates the seat's last input at
    its own time, and no root input, typed or a callback, follows it in the record. A notice that reaches the turn
    after the delivery without opening a turn of its own changes nothing; one that opens a later turn, another batch's
    callback included, leaves the reading's own turn, which then holds. Raises nothing."""
    turn = getattr(reading, 'turn', None)
    state = getattr(reading, 'state', None)
    given = getattr(state, 'last_input_at', None)
    if not isinstance(turn, str) or not turn or not isinstance(given, datetime) or not watched:
        return turn
    try:
        from . import json_record
        from .claude import _Reader, _refresh_request_root, prompt_text
        from .claude_background import DEQUEUE_VERSIONS, linked_notice_origin, linked_root
        binding = harness.binding(record)
        callbacks = binding.versions('watch', DEQUEUE_VERSIONS)  # the compaction history's own skip
        with json_record._read_lock:
            snapshot = claude_record.parse(Path(record))
            if not snapshot.ends_newline or snapshot.skipped:
                return turn
            root = _refresh_request_root(snapshot, record, since, handoff_at, lambda _text: False, ((), tuple(watched)),
                                         _Reader.for_snapshot(record, snapshot))
        if root is None or root[1] is not None:
            return turn  # not proved, or an absorbed receipt, whose root is the typed prompt itself
        rows = [row for _, row in snapshot.rows]
        index, opened = root[0], rows[root[0]]
        prompts = [place for place, row in enumerate(rows) if isinstance(row, dict) and _identity(row) == turn]
        if (len(prompts) != 1 or prompts[0] >= index or not linked_notice_origin(opened, callbacks)
                or _time(opened) != given):
            return turn
        session = opened.get('sessionId')
        for row in rows[index + 1:]:
            if not isinstance(row, dict) or row.get('type') != 'user' or row.get('isSidechain'):
                continue
            if (linked_notice_origin(row, callbacks) and linked_root(row, session)
                    and row.get('isMeta', False) is False) or prompt_text(row, binding) is not None:
                return turn  # a later root input: the open or last turn is no longer the receiving one
        return _identity(opened)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return turn


def counted_turn_end(record, publication) -> tuple[TurnEnd | None, str | None]:
    """(TurnEnd, None) where the record proves the publication's turn ended and only its own bookkeeping follows;
    (None, fixed words) otherwise. ``publication`` is the delivery hold's posting turn: its record, its file (device
    and inode) and its turn (the prompt row's identity). Raises nothing for a record it cannot read: that holds."""
    try:
        path = Path(record)
        if str(path) != publication.get('record') or not isinstance(publication.get('turn'), str):
            return None, OTHER_FILE
        named, info = record_file.open_record(path)
        os.close(named)
        if [info.st_dev, info.st_ino] != list(publication.get('file') or ()):
            return None, OTHER_FILE
        parsed = claude_record.parse(path)
        if not parsed.ends_newline or parsed.skipped:
            return None, NOT_WHOLE
        extent, checksum = parsed.total_bytes, parsed.raw_digest
        if checksum is None:
            raw = compactions.snapshot_bytes(parsed)
            extent, checksum = len(raw), compactions.digest(raw)
        rows = [row for _, row in parsed.rows]
        found, why = _proved(rows, publication['turn'], extent)
        proof = compactions.PrefixProof(path, parsed.source or compactions.resolve(path), parsed.stamp,
                                        parsed.previous_prefix, record_file.bound_of(path, 'claude'))
        if not proof.matches(extent, checksum, checksum):
            return None, CHANGED
    except record_file.RecordError:
        return None, CHANGED
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None, NOT_WHOLE
    return found, why


def _proved(rows, turn, extent):
    prompts = [index for index, row in enumerate(rows) if isinstance(row, dict) and _identity(row) == turn]
    if len(prompts) != 1:
        return None, NO_PROMPT
    start = prompts[0]
    prompt = rows[start]
    root = prompt.get('uuid')
    if not isinstance(root, str) or not root:
        return None, NO_PROMPT
    parents = {row['uuid']: row.get('parentUuid') for row in rows
               if isinstance(row, dict) and isinstance(row.get('uuid'), str)}

    def descends(row):
        seen, ancestor = set(), row.get('parentUuid')
        while isinstance(ancestor, str) and ancestor not in seen:
            if ancestor == root:
                return True
            seen.add(ancestor)
            ancestor = parents.get(ancestor)
        return False

    ends = [index for index in range(start + 1, len(rows))
            if isinstance(rows[index], dict) and rows[index].get('type') == 'system'
            and rows[index].get('subtype') == 'turn_duration' and descends(rows[index])]
    if not ends:
        return None, NO_END
    end = ends[-1]
    leaf = rows[end].get('uuid')
    started, ended = _time(prompt), _time(rows[end])
    if not isinstance(leaf, str) or started is None or ended is None:
        return None, UNTIMED
    if any(isinstance(rows[index], dict) and _typed_prompt(rows[index]) for index in range(start + 1, end)):
        return None, LATER_TURN
    session = prompt.get('sessionId')
    checkpoint = None
    for row in rows[end + 1:]:
        if not isinstance(row, dict) or row.get('sessionId') != session:
            return None, AFTER_END
        if checkpoint is None and BashRelaunchQueue.last_prompt(row, leaf):
            checkpoint = 'last-prompt'
        elif checkpoint == 'last-prompt' and cost_checkpoint(row):
            checkpoint = 'cost-state'
        else:
            return None, AFTER_END
    return TurnEnd(started=started, ended=ended, leaf=leaf, position=end, extent=extent), None
