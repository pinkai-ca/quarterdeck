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

The publication names the turn by the row that opened it (receiving_turn): the typed prompt the compaction history
gives, or, where a notice's callback opened the turn after that prompt and the reading dates the seat's last input at
that very callback (the watch's delivery), that callback. The compaction history never takes a callback as a turn, so
without this a request the watch delivered would name an earlier typed prompt, whose turn ended long before.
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


def receiving_turn(harness, record, reading) -> str | None:
    """The identity of the row that opened the reading's open turn, to bind at publication and compare at each check.

    ``reading`` is the compaction reading of ``record``; its turn is the last typed prompt, the one row the compaction
    history takes as a turn. Where, after that prompt, a root notice callback of the form the compaction history skips
    as no typed turn opened a later turn, and the reading dates the seat's last input at that callback's own time, that
    callback received the input and its identity is returned. Otherwise the reading's own turn is returned unchanged:
    no callback after the prompt, a later one the reading does not date the input at, a record not read whole, or a
    typed prompt the reading has not yet taken. The row is chosen by its identity and its place in one snapshot, never
    by a time alone: the time only confirms that the reading's input is that row's. Raises nothing."""
    turn = getattr(reading, 'turn', None)
    state = getattr(reading, 'state', None)
    given = getattr(state, 'last_input_at', None)
    if not isinstance(turn, str) or not turn or not isinstance(given, datetime):
        return turn
    try:
        from .claude import prompt_text
        from .claude_background import DEQUEUE_VERSIONS, linked_notice_origin, linked_root, native_task_id
        binding = harness.binding(record)
        callbacks = binding.versions('watch', DEQUEUE_VERSIONS)  # the compaction history's own skip
        parsed = claude_record.parse(Path(record))
        if not parsed.ends_newline or parsed.skipped:
            return turn
        rows = [row for _, row in parsed.rows]
        prompts = [index for index, row in enumerate(rows) if isinstance(row, dict) and _identity(row) == turn]
        if len(prompts) != 1:
            return turn
        session = rows[prompts[0]].get('sessionId')
        opened = None
        for row in rows[prompts[0] + 1:]:
            if not isinstance(row, dict) or row.get('type') != 'user' or row.get('isSidechain'):
                continue
            if linked_notice_origin(row, callbacks):
                if (linked_root(row, session) and row.get('isMeta', False) is False
                        and native_task_id(row.get('uuid'))):
                    opened = row
            elif prompt_text(row, binding) is not None:
                return turn  # a typed prompt the reading has not taken: it reads as before, and a check then holds
        if opened is None or _time(opened) != given:
            return turn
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
