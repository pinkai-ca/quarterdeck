"""The stopped notice a machine restart settles: a task that a launch ended by the machine's restart started cannot
still be running, since no process survives a boot, so the resumed launch's stopped notice of it is that task's end,
not current work.

Read only by the two consumers that may act on it, the subscription move (idle.move_reading) and the counted
decision of a person's seat, automatic or the explicit counted fresh start on its counted posting under the same
conditions (handoff_refresh.check, and there only after its decision on the ordinary reading refused on exactly that
notice, in its fixed REFUSAL, and on the same launch and record; the explicit route's execution recheck reads the same
settlement again, counted_reply.independent_hold), and only where the ordinary reading holds on
exactly that notice (HOLD): never by a general reading, the status line or the accounting. It proves, with a
disposable reading of its own and for every stopped notice of the record (all or none):

1. the launch before the current one was ended by the machine's restart (earlier_launches.ended_by_boot: begun more
   than its margin before the boot, the current launch after it, the current launch's pre-gate prefix remeasured),
   and the prefix's row count P is the restart's physical cut (handoff_prefix.restart_cut);
2. the notice names its task by both ids, the stopped list names that task exactly once, and the task is the reader's
   own background Bash task (a shell, a watch or a call the reader does not know: whatever it was ended with the
   machine): its one assistant call row and its one result row carrying its background task id (its start and
   acknowledgement are that row's time), placed by the reader's own ordinals to physical lines inside the prefix (at
   most P), each the only row of its kind the native evidence holds for that id, and dated inside one earlier launch's
   window on this record, before the boot less its margin; rows that merely restate the conversation are neither;
3. the notice lies after the cut (a physical line past P, dated at or after the current launch's start, written by
   the current launch) or inside the prefix (written by an earlier resumed launch, after the task's acknowledgement and
   before the current launch); the task reads invalidated by exactly one invalidation, the notice's own, its other
   evidence dated at one of its carriers; its notice carriers are its stopped notices with the resume note and, beside
   them, at most one 'killed' notice without a note in a queue enqueue inside the prefix, dated inside that window up
   to the boot (the earlier process's own end of the task as it died); its one native callback lies at the notice.
   Inside the prefix any evidence of the task may stand, a status or a stop asked of it included: it is all the
   earlier launch's. After the cut a row may name the task only where the reader places nothing by it (a restatement,
   a copy, the notice's own bookkeeping) or it is a carrier, and no contrary lies there;
4. the record, the launch and the boot read the same before and after.

Times alone never place a row: equal timestamps cannot tell a second event from the first, so every row is placed by
its ordinal, and the native counts prove there is no other. The settled reading (settled_read) passes the proved
notices to the reader (claude._Reader.state RESTART), which counts them as settled, leaves their tasks out of its
tool projection and their own queued carriers out of its queue (claude.settled_carriers: each such notice's killed or
stopped text); every other queued item, and every other check of either consumer, stands.
"""

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path

from .claude_background import RESUME_NOTES, STOPPED_RESUME, notification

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
        pairs = _proved(reader, current, lower, boot, rows, history, record)
        if pairs is None:
            return None
        if (_identity(record) != before or seat.launched() != launched or seat.record() != record
                or earlier_launches.boot_time() != boot):
            return None
        return Settlement(pairs, before, _launch(launched), boot, rows)
    except Exception:  # noqa: BLE001 - an unreadable record, journal, prefix or boot proves nothing
        return None


def _proved(reader, current, lower, boot, rows, history=None, record=None) -> frozenset | None:
    """The proved (index, call) of every stopped notice READER holds (parts 2 and 3 above), or None: every check of
    checks() holds."""
    pairs, results, _ = checks(reader, current, lower, boot, rows, history, record)
    return pairs if results and all(ok for _, ok in results) else None


def _carriers(lines, call, identity):
    """(line, kind, status, note, time) of every row of LINES that carries a task notification naming CALL and
    IDENTITY, by the reader's own carriers (BackgroundBash's queue operation, transcript row and queued command)."""
    found = []
    for number, row in lines:
        kind, text = row.get('type'), None
        if kind == 'queue-operation' and row.get('operation') in ('enqueue', 'remove'):
            text = row.get('content')
        elif (kind == 'user' and isinstance(row.get('origin'), dict)
              and row['origin'].get('kind') == 'task-notification'):
            message = row.get('message')
            text = message.get('content') if isinstance(message, dict) else None
        elif (kind == 'attachment' and isinstance(row.get('attachment'), dict)
              and row['attachment'].get('type') == 'queued_command'):
            text = row['attachment'].get('prompt')
        fields = notification(text) if isinstance(text, str) else None
        if fields is not None and fields[:2] == (call, identity):
            found.append((number, kind, fields[2], fields[3], _when(row.get('timestamp'))))
    return found


def _when(value):
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return moment if moment is not None and moment.utcoffset() is not None else None


def _window(task, lower, boot, history, record):
    """(start, end, end without the margin) of the earlier launch window on RECORD that holds the task's call and
    acknowledgement: it ends at the next launch's start and in any case before the boot's start less its margin
    (earlier_launches.BOOT_MARGIN, which guards a launch's start against a clock step); END WITHOUT THE MARGIN ends at
    the next launch's start or the boot's start. The launch just before the current one (LOWER) ends at the boot.
    None where no one window holds them."""
    from ..earlier_launches import BOOT_MARGIN
    spans = [(lower, boot)]
    if history is not None and record is not None:
        spans = [(at, min(history[index + 1][0], boot)) for index, (at, joined) in enumerate(history[:-1])
                 if joined == str(record)]
    if task.called_at is None or task.acknowledged_at is None:
        return None
    held = [(begin, min(end, boot - BOOT_MARGIN), end) for begin, end in spans
            if begin <= task.called_at <= task.acknowledged_at < min(end, boot - BOOT_MARGIN)]
    return held[0] if len(held) == 1 else None


def _names(row, values) -> bool:
    """Whether any string anywhere in ROW is one of VALUES."""
    if isinstance(row, str):
        return row in values
    if isinstance(row, dict):
        return any(_names(value, values) for value in row.values())
    if isinstance(row, list):
        return any(_names(value, values) for value in row)
    return False


def checks(reader, current, lower, boot, rows, history=None, record=None):
    """(pairs, [(name, holds)], facts) of parts 2 and 3 for every stopped notice READER holds, each check named and
    all of them evaluated (a later check never raises for an earlier one that failed); FACTS are counts and yes/no
    that no check requires. A notice lies after the cut (written by the current launch) or inside the prefix (written
    by an earlier resumed launch). Either way its task is a background Bash task (a shell, a watch or a call the reader
    does not know: whatever it was ended with the machine) whose call and acknowledgement lie inside the prefix, in an
    earlier launch's window on this record before the boot less its margin. Inside the prefix any evidence of that
    task may stand, a status included: it is all that launch's. After the cut only its own notice carriers may name it,
    and its other evidence is dated at one of its carriers. Beside the stopped notice's own carriers, exactly one
    'killed' notice of the same task with no note may stand, its carrier inside the prefix and dated inside that
    window up to the boot: the earlier process's own end of that task as it died. Any other notice holds."""
    queue, background = reader.task_queue, reader.background
    notices, places = list(queue.stopped), list(queue.stopped_rows)
    results, facts, pairs, calls = [], [], set(), set()

    def check(name, holds):
        results.append((name, bool(holds)))
        return bool(holds)

    check('notices', notices and len(notices) == len(places))
    check('no unbound task', not background.unbound)
    check('no early task', not background.early)
    snapshot = queue._snapshot() if queue._snapshot is not None else None
    whole = check('whole snapshot', snapshot is not None and not snapshot.skipped and snapshot.ends_newline
                  and len(snapshot.rows) == queue.ledger.count and background.native_rows == queue.ledger.count)
    lines = snapshot.rows if whole else []

    def line(ordinal):
        return lines[ordinal - 1][0] if type(ordinal) is int and 0 < ordinal <= len(lines) else None

    for index, ((at, call, identity), place) in enumerate(zip(notices, places)):
        task = background.tasks.get(call)
        fact = {'index': index}
        facts.append(fact)
        known = check(f'{index}: task known', task is not None and call not in calls)
        check(f'{index}: named once', sum(1 for _, _, other in notices if other == identity) == 1)
        if not known:
            continue
        check(f'{index}: call id', task.call == call)
        check(f'{index}: task id', task.task == identity and background.task_calls.get(identity) == call)
        check(f'{index}: background Bash task', task.kind == 'Bash')
        fact.update(watch=task.watch is not None, unknown_call=call in background.unknown_calls,
                    running_seen=bool(task.running_seen))
        check(f'{index}: phase unknown', task.phase == 'unknown')
        check(f'{index}: invalid', bool(task.invalid))
        check(f'{index}: the one invalidation', task.evidence_errors == NOTICE_INVALIDATION)
        check(f'{index}: no undated evidence', not task.undated_evidence)
        check(f'{index}: called', task.called_at is not None)
        check(f'{index}: started at its acknowledgement', task.acknowledged_at is not None
              and task.started == task.acknowledged_at)
        span = _window(task, lower, boot, history, record)
        check(f'{index}: earlier window', span is not None)
        called, acknowledged, noticed = line(task.call_index), line(task.ack_index), line(place)
        placed = called is not None and acknowledged is not None and noticed is not None
        check(f'{index}: call and acknowledgement in the prefix', placed and called < acknowledged <= rows)
        after = placed and noticed > rows
        fact['notice after the cut'] = after
        check(f'{index}: notice after its acknowledgement', placed and noticed > acknowledged)
        check(f'{index}: notice dated', at is not None and at.utcoffset() is not None
              and (at >= current if after else (task.acknowledged_at is not None and task.acknowledged_at <= at
                                                 < current)))
        carriers = _carriers(lines, call, identity)
        killed = [entry for entry in carriers if entry[2] == 'killed']
        stopped = [entry for entry in carriers if entry[2] == 'stopped']
        fact.update(carriers=len(carriers), killed=len(killed), stopped=len(stopped))
        check(f'{index}: only stopped notices and one killed', len(killed) + len(stopped) == len(carriers)
              and len(killed) <= 1 and stopped)
        check(f'{index}: stopped notices carry the resume note', stopped
              and all(entry[3] in RESUME_NOTES for entry in stopped))
        if killed:
            number, kind, _, note, when = killed[0]
            check(f'{index}: killed without a note', note is None)
            check(f'{index}: killed in a queue enqueue', kind == 'queue-operation')
            check(f'{index}: killed in the prefix', number <= rows)
            check(f'{index}: killed dated', when is not None)
            check(f'{index}: killed in the window up to the boot', span is not None and when is not None
                  and span[0] <= when < span[2])
            fact['killed before the boot less the margin'] = span is not None and when is not None and when < span[1]
        times = {entry[4] for entry in carriers if entry[4] is not None} | ({at} if at is not None else set())
        check(f'{index}: other evidence at a carrier', task.other_evidence_at in times)
        check(f'{index}: latest at its acknowledgement, a carrier or before the boot', task.latest is not None
              and (task.latest == task.acknowledged_at or task.latest in times or task.latest < boot))
        native = background.native
        seen = native.get(('call', call)), native.get(('ack', call)), native.get(('task', identity))
        # After the cut a row may name the task where the reader places nothing by it (a restatement, a copy, the
        # notice's own bookkeeping): not the task's native evidence, at none of its times, no stopped-list place.
        placed = {ordinal for entry in seen if entry is not None
                  for ordinal in (entry.place, entry.callback_place, entry.contrary) if ordinal is not None}
        stopped_places = set(places)
        carrier_lines = {entry[0] for entry in carriers}
        naming = [(ordinal, number, row) for ordinal, (number, row) in enumerate(lines, 1)
                  if number > rows and number not in carrier_lines and _names(row, {call, identity})]
        placing = [number for ordinal, number, row in naming
                   if ordinal in placed or ordinal in stopped_places or _when(row.get('timestamp')) in times]
        fact.update({'other rows after the cut naming it': len(naming),
                     'of them placing something': len(placing)})
        check(f'{index}: after the cut nothing else placed', not placing)
        if None not in seen:
            fact.update(call_count=seen[0].count, ack_count=seen[1].count, notices=seen[2].notices,
                        callbacks=seen[2].callbacks, texts=len(seen[2].texts),
                        callback_at_notice=seen[2].callback_place == place, task_names=len(seen[2].names),
                        task_names_are_the_call=seen[2].names == {call}, task_void=bool(seen[2].void),
                        task_contrary=seen[2].contrary is not None)
        if not check(f'{index}: native rows seen', None not in seen):
            continue
        call_seen, ack_seen, task_seen = seen
        check(f'{index}: one call row', call_seen.count == 1 and call_seen.place == task.call_index
              and not call_seen.void)
        check(f'{index}: one acknowledgement row', ack_seen.count == 1 and ack_seen.place == task.ack_index
              and ack_seen.names == {identity} and not ack_seen.void)
        check(f'{index}: task evidence not void', not task_seen.void)
        # A contrary (a stop asked of the task, or its status seen) inside the prefix and dated before the boot is
        # the earlier launch's; one after the cut holds.
        contrary = line(task_seen.contrary) if task_seen.contrary is not None else None
        contrary_row = next((row for number, row in lines if number == contrary), None) if contrary else None
        fact['contrary inside the prefix'] = None if task_seen.contrary is None else bool(contrary and contrary <= rows)
        check(f'{index}: no contrary after the cut', task_seen.contrary is None or (
            contrary is not None and contrary <= rows and contrary_row is not None
            and (moment := _when(contrary_row.get('timestamp'))) is not None and moment < boot))
        check(f'{index}: task evidence names only its call', task_seen.names == {call})
        check(f'{index}: one callback at the notice', task_seen.callbacks == 1 and task_seen.callback_place == place)
        check(f'{index}: notice carriers', 1 <= task_seen.notices <= 2 + len(killed))
        check(f'{index}: texts are this task\'s', task_seen.texts and all(
            (fields := notification(text)) is not None and fields[:2] == (call, identity)
            and (fields[2] == 'stopped' and fields[3] in RESUME_NOTES or fields[2] == 'killed' and fields[3] is None)
            for text in task_seen.texts))
        pairs.add((index, call))
        calls.add(call)
    return frozenset(pairs), results, facts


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
