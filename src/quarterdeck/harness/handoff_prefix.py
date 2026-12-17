"""A Claude resume's old physical rows, for the confirmed ship-delivery check alone."""

import codecs
from collections import Counter
from datetime import datetime
import hashlib
import json
import os

from .. import provenance, trusted_cache, trusted_files
from . import claude_opening, record_file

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
            if found or not _same(event, claude_opening.expected(provenance.launch_event(record, launched), event)):
                return False
            found = True
    return found


def _old_rows(seat, launched, record):
    from . import admission_keys, claude_admission

    if (seat.harness.name != 'claude' or launched.harness != 'claude' or not launched.start
            or not launched.resume or launched.route_unproved):
        return 0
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
        return 0
    journal = seat.trusted / trusted_files.LAUNCHES
    raw, info = record_file.read_bytes(journal, JOURNAL_LIMIT)
    if not _saved(seat.trusted, launched, record) or not _joined(raw, launched, record):
        return 0
    measured, rows = _measure(record, launched.resume, prefix['length'])
    if measured != prefix or trusted_cache.link_stamp(journal) != trusted_cache.stamp_of(info):
        return 0
    return rows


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
