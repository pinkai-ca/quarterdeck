"""The stopped notice a machine restart settles: a task that a launch ended by the machine's restart started cannot
still be running, since no process survives a boot, so the resumed launch's stopped notice of it is that task's end,
not current work.

Read only by the two consumers that may act on it, the subscription move (idle.move_reading) and the automatic
counted decision (handoff_refresh.check, and there only after its decision on the ordinary reading refused on exactly
that notice, in its fixed REFUSAL, and on the same launch and record), and only where the ordinary reading holds on
exactly that notice (HOLD): never by a general reading, the status line or the accounting. It proves, with a
disposable reading of its own and for every stopped notice of the record (all or none):

1. the launch before the current one was ended by the machine's restart (earlier_launches.ended_by_boot: begun more
   than its margin before the boot, the current launch after it, the current launch's pre-gate prefix remeasured),
   and the prefix's row count P is the restart's physical cut (handoff_prefix.restart_cut);
2. the notice names its task by both ids, and that task is the reader's own: its one assistant call row and its one
   result row carrying its background task id (its start and acknowledgement are that row's time), placed by the
   reader's own ordinals to physical lines inside the prefix (at most P), each the only row of its kind the native
   evidence holds for that id, and dated inside the earlier launch's window; rows that merely restate the
   conversation are neither;
3. the notice itself lies after the cut (a physical line past P), dated at or after the current launch's start, and
   it is the only evidence about that task beyond its call and acknowledgement: its one native callback at that very
   place, at most its two carriers (the queue enqueue and the transcript row), each this very stopped notice, no
   stop asked of it and no status seen, and the reading's one invalidation of it is the notice's own;
4. the record, the launch and the boot read the same before and after.

Times alone never place a row: equal timestamps cannot tell a second event from the first, so every row is placed by
its ordinal, and the native counts prove there is no other. The settled reading (settled_read) passes the proved
notices to the reader (claude._Reader.state RESTART), which counts them as settled and leaves their tasks out of its
tool projection; every other check of either consumer stands.
"""

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path

from .claude_background import STOPPED_RESUME, notification

HOLD = STOPPED_RESUME  # the one queue reason this proof may settle
WORDS = 'the notice settled by the restart proof'  # the fixed words of an outcome that used it
NOTICE_INVALIDATION = ('unmeasured-or-conflicting-task-notification',)
# The counted decision's own refusal naming exactly this notice (ClaudeHarness.refresh_handoff_turn: tools unresolved,
# with the reading's queue error), alone or as the native fallback's reason (handoff_refresh._fallback_refusal).
REFUSAL = f'its tools are open or cannot all be read: {HOLD}'


def notice_refusal(why: str) -> bool:
    """Whether WHY is exactly REFUSAL, alone or as the native fallback's own reason; nothing else counts."""
    return (why == REFUSAL or why == f'{REFUSAL}. The native fallback gave the same reason'
            or why.endswith(f'. The native fallback refused because {REFUSAL}'))


@dataclass(frozen=True)
class Settlement:
    """PAIRS: each settled notice as (its index in the reading's stopped notices, its task's call). RECORD: the record's
    (device, inode, size, mtime_ns) the proof read. LAUNCH: the current launch's (pane, pid, at). BOOT: the boot's
    start. ROWS: the prefix's row count P. WORDS: the fixed words an outcome that used it carries."""
    pairs: frozenset
    record: tuple
    launch: tuple
    boot: datetime
    rows: int
    words: str = WORDS


def _identity(record) -> tuple:
    info = os.stat(record)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _launch(launched) -> tuple:
    return launched.pane, launched.pid, launched.at


def unchanged(record, launched, settlement) -> bool:
    """Whether RECORD and LAUNCHED are still exactly those SETTLEMENT was proved on: the final admission's recheck."""
    try:
        return (launched is not None and _launch(launched) == settlement.launch
                and _identity(Path(record)) == settlement.record)
    except (OSError, AttributeError):
        return False


def settle(seat, launched, record, binding) -> Settlement | None:
    """The Settlement of every stopped notice of RECORD, or None wherever any part is not proved. Errors of a reading
    prove nothing."""
    from .. import earlier_launches, trusted_files
    from . import handoff_prefix
    from .claude import _Reader

    try:
        record = Path(record)
        if launched is None or seat.launched() != launched or seat.record() != record:
            return None
        before = _identity(record)
        current = datetime.fromisoformat(launched.at)
        history = earlier_launches._history(trusted_files.folder(seat.ship.runtime, seat.name))
        if not history or len(history) < 2:
            return None
        ended = earlier_launches.ended_by_boot(seat, launched, str(record), history)
        if ended is None:
            return None
        lower, boot = ended
        rows = handoff_prefix.restart_cut(seat, launched, record, current)
        if not rows:
            return None
        reader = _Reader(record, binding=binding)
        pairs = _proved(reader, current, lower, boot, rows)
        if pairs is None:
            return None
        if (_identity(record) != before or seat.launched() != launched or seat.record() != record
                or earlier_launches.boot_time() != boot):
            return None
        return Settlement(pairs, before, _launch(launched), boot, rows)
    except Exception:  # noqa: BLE001 - an unreadable record, journal, prefix or boot proves nothing
        return None


def _proved(reader, current, lower, boot, rows) -> frozenset | None:
    """The proved (index, call) of every stopped notice READER holds (parts 2 and 3 above), or None."""
    queue, background = reader.task_queue, reader.background
    notices, places = list(queue.stopped), list(queue.stopped_rows)
    if not notices or len(notices) != len(places) or background.unbound or background.early:
        return None
    snapshot = queue._snapshot() if queue._snapshot is not None else None
    if (snapshot is None or snapshot.skipped or not snapshot.ends_newline
            or len(snapshot.rows) != queue.ledger.count or background.native_rows != queue.ledger.count):
        return None
    lines = snapshot.rows

    def line(ordinal):
        return lines[ordinal - 1][0] if type(ordinal) is int and 0 < ordinal <= len(lines) else None

    pairs, calls = set(), set()
    for index, ((at, call, identity), place) in enumerate(zip(notices, places)):
        task = background.tasks.get(call)
        if (at is None or at.utcoffset() is None or at < current or call in calls or task is None
                or task.call != call or task.task != identity or background.task_calls.get(identity) != call
                or task.kind != 'Bash' or task.watch is not None or call in background.unknown_calls
                or task.phase != 'unknown' or not task.invalid or task.evidence_errors != NOTICE_INVALIDATION
                or task.undated_evidence or task.latest != task.acknowledged_at
                or task.running_seen or task.called_at is None or task.acknowledged_at is None
                or task.started != task.acknowledged_at or task.other_evidence_at != at
                or not lower <= task.called_at <= task.acknowledged_at < boot):
            return None
        called, acknowledged, noticed = line(task.call_index), line(task.ack_index), line(place)
        if (called is None or acknowledged is None or noticed is None
                or not called < acknowledged <= rows < noticed):
            return None
        native = background.native
        call_seen, ack_seen, task_seen = (native.get(('call', call)), native.get(('ack', call)),
                                          native.get(('task', identity)))
        if (call_seen is None or ack_seen is None or task_seen is None
                or call_seen.count != 1 or call_seen.place != task.call_index or call_seen.void
                or ack_seen.count != 1 or ack_seen.place != task.ack_index or ack_seen.names != {identity}
                or ack_seen.void or task_seen.void or task_seen.contrary is not None or task_seen.names != {call}
                or task_seen.callbacks != 1 or task_seen.callback_place != place or not 1 <= task_seen.notices <= 2
                or not task_seen.texts or any((fields := notification(text)) is None or fields[:3] != (
                    call, identity, 'stopped') for text in task_seen.texts)):
            return None  # its queue enqueue and its transcript row at most, both this very stopped notice
        pairs.add((index, call))
        calls.add(call)
    return frozenset(pairs)


def settled_read(harness, record, settlement):
    """(state, turns) of a disposable reading of RECORD with SETTLEMENT's notices settled, where the record still reads
    as the proof read it; else None. Never a shared or cached reading."""
    from .claude import _Reader

    try:
        record = Path(record)
        if _identity(record) != settlement.record:
            return None
        reader = _Reader(record, binding=harness.binding(record))
        state = reader.state(restart=settlement.pairs)
        turns = list(reader.turns)
        if _identity(record) != settlement.record:
            return None
        return state, turns
    except Exception:  # noqa: BLE001 - a reading that cannot be made settles nothing
        return None
