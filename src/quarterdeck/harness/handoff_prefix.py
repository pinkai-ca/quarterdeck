"""A Claude resume's old physical rows, for the confirmed ship-delivery check alone."""

import codecs
from collections import Counter
from datetime import datetime
import hashlib
import json
import os

from .. import provenance, trusted_cache, trusted_files
from . import record_file

JOURNAL_LIMIT = 1 << 20  # same envelope as claude_watch.record_launch_times
PROGRAM_REFERENCE = 'program_evidence'


def before_start(ship, program, argv, target, pin, previous):
    """After retirement and before the gate opens. The executable check runs exactly as on every launch."""
    from . import admission_keys
    can_prove = after_exit(program, target, previous)
    evidence = admission_keys.launch_evidence(ship, program, argv, target, pin)
    return evidence, capture(target, evidence) if can_prove else None


def after_exit(program, target, previous):
    """Before either prefix read. A retired launch is removed only after its end has been proved."""
    if program != 'claude' or target is None:
        return False
    from ..shutdown import process_gone
    return previous is None or process_gone(dict(pid=previous.pid, start=previous.start))


def _measure(record, session, length=None):
    """Capture at EOF or remeasure that many bytes. Count LF rows only in the native newline layout."""
    from .claude_record import OTHER_LINES

    if not session or session != record.stem:
        raise ValueError('unjoined session')
    bound = record_file.CLAUDE_STREAM_BOUND
    with record_file.Opened(record, bound) as source:
        info = source.stat
        length = info.st_size if length is None else length
        if not 0 < length <= info.st_size <= bound:
            raise ValueError('unproved length')
        digest, left, rows = hashlib.sha256(), length, 0
        decoder = codecs.getincrementaldecoder('utf-8')()
        while left:
            block = source.read(min(left, record_file.MiB))
            if not block:
                raise ValueError('short prefix')
            left -= len(block)
            if OTHER_LINES.search(decoder.decode(block, final=not left)):
                raise ValueError('ambiguous physical lines')
            digest.update(block)
            rows += block.count(b'\n')
        stamp = trusted_cache.stamp_of(info)
        if (not block.endswith(b'\n') or trusted_cache.stamp_of(os.fstat(source.descriptor)) != stamp
                or trusted_cache.link_stamp(record) != stamp):
            raise ValueError('incomplete or changing launch prefix')
        return dict(record=str(record), session=session, device=info.st_dev, inode=info.st_ino,
                    length=length, sha256=digest.hexdigest()), rows


def capture(target, program_evidence):
    """Keep the one proof in its original location. Never supply evidence to executable admission."""
    if program_evidence is not None:
        return PROGRAM_REFERENCE
    try:
        return _measure(target.record, target.id)[0]
    except (OSError, ValueError):
        return None  # optional proof, never a launch decision


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('ambiguous journal field')
    return result


def _metadata(path, bound=1 << 20):
    data, info = record_file.read_bytes(path, bound)
    if trusted_cache.link_stamp(path) != trusted_cache.stamp_of(info):
        raise ValueError('launch evidence changed')
    return data.decode('utf-8')


def _same(left, right):
    # A bool or a real number in a projection cannot witness an integer.
    return json.dumps(left, allow_nan=False, sort_keys=True) == json.dumps(right, allow_nan=False, sort_keys=True)


def _saved(folder, launched, record):
    """Check the exact join and both bounded originals, including fields a generic JSON reader could collapse."""
    if _metadata(folder / trusted_files.RECORD, 4096).strip() != str(record):
        return False
    launch = json.loads(_metadata(folder / trusted_files.LAUNCH), object_pairs_hook=_unique)
    route = json.loads(_metadata(provenance.launch_route_path(folder, launched)), object_pairs_hook=_unique)
    identity = provenance.launch_route_binding(launched)
    return (_same({key: launch[key] for key in identity}, identity) and _same(route['identity'], identity)
            and launch['resume'] == launched.resume and launch['version'] == launched.version
            and _same(launch.get('program_evidence'), launched.program_evidence)
            and _same(route['handoff_prefix'], launched.handoff_prefix))


def _joined(raw, launched, record):
    """The exact join, with no other candidate at that instant, even under another record name."""
    if not raw.endswith(b'\n'):
        return False
    start = datetime.fromisoformat(launched.at)
    found = False
    for line in raw.decode('utf-8').split('\n')[:-1]:
        event = json.loads(line, object_pairs_hook=_unique)
        if (not isinstance(event, dict) or not isinstance(event.get('record'), str) or not event['record']
                or not isinstance(event.get('pool'), str) or not event['pool']):
            return False
        at = datetime.fromisoformat(event['at'])
        if at.utcoffset() is None or at > start:
            return False
        if at == start:
            # Strict types as ever; a line joined before the restart-opening field existed is read without it.
            if found or not _same(event, provenance.expected_line(provenance.launch_event(record, launched), event)):
                return False
            found = True
    return found


def _old_rows(seat, launched, record):
    proved = _proved_prefix(seat, launched, record)
    return 0 if proved is None else proved[1]


def _proved_prefix(seat, launched, record):
    """(the launch's own pre-gate prefix, its row count), remeasured now under its unique join, saved launch and route
    (_old_rows' whole proof); None wherever any part is not proved. Errors of a reading propagate, as ever."""
    from . import admission_keys, claude_admission

    if (seat.harness.name != 'claude' or launched.harness != 'claude' or not launched.start
            or not launched.resume or launched.route_unproved):
        return None
    prefix = launched.handoff_prefix
    evidence = launched.program_evidence
    if evidence is not None:
        if (prefix != PROGRAM_REFERENCE or evidence.keys() != {'sha256', 'prefix'}
                or not claude_admission.valid_digest(evidence['sha256'])
                or not claude_admission.VERSION.fullmatch(launched.version)):
            return 0
        prefix = evidence['prefix']
    if (not isinstance(prefix, dict) or prefix.keys() != {'record', 'session', 'device', 'inode', 'length', 'sha256'}
            or prefix['record'] != str(record) or prefix['session'] != launched.resume
            or not claude_admission.valid_digest(prefix['sha256'])
            or any(type(prefix[key]) is not int for key in ('device', 'inode', 'length'))
            or (evidence is not None and prefix['length'] > admission_keys.MAX_RECORD_PROOF)):
        return None
    journal = seat.trusted / trusted_files.LAUNCHES
    raw, info = record_file.read_bytes(journal, JOURNAL_LIMIT)
    if not _saved(seat.trusted, launched, record) or not _joined(raw, launched, record):
        return None
    measured, rows = _measure(record, launched.resume, prefix['length'])
    if measured != prefix or trusted_cache.link_stamp(journal) != trusted_cache.stamp_of(info):
        return None
    return prefix, rows


# The rows after a restart's cut, read whole. A day of a busy seat's launch writes far less; the whole record the
# Claude reader streams is bounded at record_file.CLAUDE_STREAM_BOUND (1 GiB), eight times this, and the executable
# proof's own prefix at admission_keys.MAX_RECORD_PROOF (8 MiB), a sixteenth of it. A longer tail holds.
TAIL_BOUND = 128 * record_file.MiB


def restart_cut(seat, launched, record, start):
    """The current launch's pre-gate prefix as the physical cut of a machine restart (earlier_launches.ended_by_boot):
    its row count where _old_rows' whole proof holds, where every row after the prefix dates itself at or after START
    (the current launch's journal start, zoned) by the times the counted projection places by, and where the prefix
    reads the same again after that tail; else 0.

    The counted projection (claude._Reader._counted_owned, Children.owned_agents) places each time by a row's own
    top-level 'timestamp': a task's call (Task.called_at: the assistant row that calls it), its start and
    acknowledgement (Task.started, Task.acknowledged_at: the one result row carrying its background task id), its
    latest and other evidence (Task.latest, Task.other_evidence_at: its notices, running status, queue ends and
    relaunch settlement), an unresolved exit's failure time (the row that broke it), and an agent's start and
    acknowledgement (Agent.started, Agent.acknowledged: its call row and its launch result row). The sole exception is
    an ordinary relaunch exit's own time (exit.at), which a file-history checkpoint can set
    (BashRelaunchQueue.advance_ordinary, restart_checkpoint): that row has no top-level time and dates itself by its
    snapshot's 'timestamp' (claude_record.file_history_checkpoint). So the cut reads a row's top-level 'timestamp'
    where it is present, and the snapshot's 'timestamp' of a row of the exact empty checkpoint shape, whatever that
    value is; every other nested time is the other readers' (receipts, queue slots, the late Bash attachment), places
    nothing in a window, and is not read here. Either value must be a string with an explicit zone, at or after START;
    an old, naive, unparseable or non-string one holds. A row with neither places nothing. No row written after the
    cut can then be placed inside any earlier launch's window. A line that is not whole JSON, a tail past TAIL_BOUND,
    or a record that changes while it is read holds. Errors of a reading propagate."""
    if not isinstance(start, datetime) or start.utcoffset() is None:
        return 0
    proved = _proved_prefix(seat, launched, record)
    if proved is None or not _dated_from(record, proved[0], start):
        return 0
    if _measure(record, launched.resume, proved[0]['length'])[0] != proved[0]:
        return 0  # the prefix read again after the tail, the same
    return proved[1]


def _dated_from(record, prefix, start):
    """Every row of RECORD after PREFIX, whole, dated at or after START by each time the counted projection places by
    (restart_cut): its own top-level 'timestamp' where present, and the snapshot's 'timestamp' of the exact empty
    file-history checkpoint shape (claude_record.file_history_checkpoint's, matched whatever its time is, since that
    reader's None cannot tell an invalid time from another row). A present value is a string, explicitly zoned, at or
    after START, or the tail holds. A row with neither places nothing; no other nested value is read."""
    from .claude_record import OMIT_TYPE, OTHER_LINES

    with record_file.Opened(record, TAIL_BOUND) as source:
        info = source.stat
        if [info.st_dev, info.st_ino] != [prefix['device'], prefix['inode']] or info.st_size < prefix['length']:
            return False
        if info.st_size - prefix['length'] > TAIL_BOUND:
            return False
        source.seek(prefix['length'])
        left, tail = info.st_size - prefix['length'], bytearray()
        while left:
            block = source.read(min(left, record_file.MiB))
            if not block:
                return False
            left -= len(block)
            tail += block
        stamp = trusted_cache.stamp_of(info)
        if (trusted_cache.stamp_of(os.fstat(source.descriptor)) != stamp
                or trusted_cache.link_stamp(record) != stamp):
            return False
    if not tail:
        return True
    if not tail.endswith(b'\n'):
        return False  # a row still being written: its time is not yet read
    text = tail.decode('utf-8')  # strict: an undecodable tail is not whole
    if OTHER_LINES.search(text):
        return False
    for line in text.split('\n')[:-1]:
        row = json.loads(line)
        if not isinstance(row, dict):
            return False
        times = [row['timestamp']] if 'timestamp' in row else []
        snapshot = row.get('snapshot')
        if (row.keys() == {'type', 'messageId', 'snapshot', 'isSnapshotUpdate'} and row['type'] == OMIT_TYPE
                and row['isSnapshotUpdate'] is False and isinstance(snapshot, dict)
                and snapshot.keys() == {'messageId', 'trackedFileBackups', 'timestamp'}
                and snapshot['messageId'] == row['messageId'] and snapshot['trackedFileBackups'] == {}):
            times.append(snapshot['timestamp'])  # the one nested time a placement takes (an ordinary exit's)
        for value in times:
            if not isinstance(value, str):
                return False
            try:
                moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
            except ValueError:
                return False
            if moment.utcoffset() is None or moment < start:
                return False
    return True


def receipts_readable(seat, launched, record, inputs):
    """The caller checks the launch, join and record stamp around the whole reading. Never filter inputs."""
    skipped = getattr(inputs, 'skipped', ())
    if not skipped:
        return not getattr(inputs, 'skip_counts', None)
    try:
        if any(type(item['line']) is not int or item['line'] < 0 for item in skipped):
            return False
        last = max(item['line'] for item in skipped)
        counts = getattr(inputs, 'skip_counts', None)
        if counts is None:
            return last == 0
        # Inputs retains only eight examples. An omitted ninth might be in the current launch.
        if Counter((item['kind'], item['reason']) for item in skipped) != counts:
            return False
        if not last:
            return True  # nonphysical queue diagnostics remain with their own checks
        if any(item['kind'] in ('json', 'non-object', 'record') for item in skipped):
            return False
        return last <= _old_rows(seat, launched, record)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        return False


def _observation(seat, launched, record):
    """Stamp the actual names, including the companion even if a rewrite would leave equal values."""
    if getattr(launched, 'handoff_prefix', None) is None:
        return None
    try:
        paths = (record, provenance.launch_route_path(seat.trusted, launched),
                 *(seat.trusted / name for name in (trusted_files.LAUNCH, trusted_files.PRICE,
                                                  trusted_files.RECORD, trusted_files.LAUNCHES)))
        stamps = tuple(trusted_cache.link_stamp(path) for path in paths)
        return None if None in stamps else stamps
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def receipt_inputs(seat, launched, record):
    """Only an exemption requires the extra evidence. Keep ordinary, unskipped receipt reads unchanged."""
    before = _observation(seat, launched, record)
    inputs = seat.harness.inputs(record)
    if not receipts_readable(seat, launched, record, inputs):
        return None
    if any(item['line'] for item in getattr(inputs, 'skipped', ())):
        if before is None or before != _observation(seat, launched, record):
            return None
    return inputs
