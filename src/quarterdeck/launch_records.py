"""The records a launch found before it began, as its saved launch names them.

A launch names them in one of two forms. The older is the inline list ``records_before``. The newer is the fixed-size
``records_prefix``: the exact byte length, the sha256 and the number of distinct record paths of the beginning of the
seat's record-reader journal (``trusted_files.READERS``), which only appends. The launch writes it only once, under
the journal's own lock, it has found that beginning to hold exactly the records it found, so the launch file keeps
its size however long the seat's history grows. A later append leaves that beginning as it was, and a path named in
it stays a member even when its file is gone or a later row names it again.

Every reader of a saved launch takes its records from ``members``: the seat's launch reader, its fresh join, the
door's evidence, compaction and a record reader's ending of a launch alike. A reference that cannot be read, that the
journal no longer holds byte for byte (replaced, truncated, rewritten), whose count differs, or that stands beside an
inline list is refused whole: no reader guesses a membership.

Standard library only, beside ``trusted_files``, so that a record reader may name it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from . import trusted_files

FIELD = 'records_prefix'
INLINE = 'records_before'
# The registry envelope seat migration reads a journal in (seat_migration.REGISTRY_LIMIT): a reference to a longer
# beginning is never written, and one that names a longer one is refused.
PREFIX_BOUND = 64 << 20
_KEYS = ('bytes', 'sha256', 'count')
_DIGEST = re.compile(r'[0-9a-f]{64}')


class Unproved(ValueError):
    """A saved launch's records cannot be proved: its reference is malformed, or the journal no longer holds it."""


def valid_reference(value) -> bool:
    """Whether ``value`` has the shape a launch writes: exact keys, a positive length within the bound, a positive
    count and a lowercase sha256."""
    return (isinstance(value, dict) and tuple(sorted(value)) == tuple(sorted(_KEYS))
            and type(value['bytes']) is int and 0 < value['bytes'] <= PREFIX_BOUND
            and type(value['count']) is int and 0 < value['count'] <= value['bytes']
            and isinstance(value['sha256'], str) and _DIGEST.fullmatch(value['sha256']) is not None)


def _paths(raw: bytes) -> list[str]:
    """The distinct record paths of whole journal rows, first appearance first; Unproved on any row record_owner
    itself would refuse, or on a beginning that does not end a row."""
    if raw and not raw.endswith(b'\n'):
        raise Unproved('the journal beginning does not end a row')
    try:
        # Each nonblank line exactly one row, as record_owner.events reads the journal.
        rows = [json.loads(line) for line in raw.decode('utf-8').splitlines() if line.strip()]
    except (UnicodeError, ValueError, RecursionError):
        raise Unproved('the journal beginning is unreadable') from None
    seen: dict[str, None] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('record'), str) or not row['record']:
            raise Unproved('the journal beginning holds a row with no record')
        seen.setdefault(row['record'], None)
    return list(seen)


def _observed(info: os.stat_result) -> tuple[int, int, int, int, int]:
    """What an observation of the journal compares: its device, inode, size and nanosecond modification and change
    times. Every write after a stat moves them (fine-grained timestamps once a stat has seen them, as ext4 and tmpfs
    keep on this machine's kernel)."""
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _named(path: Path) -> tuple[int, int, int, int, int] | None:
    """The observation of the regular file at the journal's name, not following a link; None for anything else."""
    try:
        now = os.lstat(path)
    except OSError:
        return None
    return _observed(now) if stat.S_ISREG(now.st_mode) else None


def _read_exact(descriptor: int, length: int) -> bytes:
    """Exactly ``length`` bytes from the start of the open journal, by pread from offset 0."""
    raw = bytearray()
    while len(raw) < length:
        part = os.pread(descriptor, min(1 << 20, length - len(raw)), len(raw))
        if not part:
            raise Unproved('the record-reader journal is shorter than the launch names')
        raw.extend(part)
    return bytes(raw)


def _stable_beginning(path: Path, descriptor: int, length: int) -> bytes:
    """The first ``length`` bytes read inside one stable observation: the open file and the file at the journal's
    name observed the same before the read, after it, and at the name check. A file that grew during the read is
    observed once more, and its exact beginning read again inside that observation, so an ordinary append is
    accepted. A replacement, a cut, or any other change in the observation holds."""
    for attempt in range(2):  # the observation, and the one re-observation an append may need
        before = _observed(os.fstat(descriptor))
        if _named(path) != before:
            raise Unproved('the record-reader journal was replaced while it was read')
        if before[2] < length:
            raise Unproved('the record-reader journal is shorter than the launch names')
        raw = _read_exact(descriptor, length)
        after, named = _observed(os.fstat(descriptor)), _named(path)
        if after == before and named == before:
            return raw
        if named is None or named[:2] != before[:2]:
            raise Unproved('the record-reader journal was replaced while it was read')
        if after[2] < length or named[2] < length:
            raise Unproved('the record-reader journal was cut while it was read')
        if attempt or after[2] <= before[2]:
            break  # a change that is no append, or a second unstable observation
    raise Unproved('the record-reader journal changed while it was read')


def resolve(trusted: Path, reference) -> list[str]:
    """The records ``reference`` names in the seat's journal in its trusted folder, sorted; Unproved where it cannot
    be proved.

    The beginning is read inside one stable observation of the journal (_stable_beginning), and only those bytes are
    verified: their digest, each nonblank line exactly one row, their count. An append during the read is accepted
    from the re-observation; a file put in the name's place (even with the same bytes), a cut, a rewrite in place
    (even at the same size) or an unstable final observation proves nothing. Nothing is promised after the last
    accepted observation: a later change is the next reading's to find, and the kept launch is stamped with the
    journal."""
    if not valid_reference(reference):
        raise Unproved('malformed records reference')
    path = Path(trusted) / trusted_files.READERS
    length = reference['bytes']
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise Unproved('the record-reader journal is gone') from None
    except OSError as error:
        raise Unproved(f'the record-reader journal cannot be opened ({type(error).__name__})') from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise Unproved('the record-reader journal is not a regular file')
        raw = _stable_beginning(path, descriptor, length)
    except OSError as error:
        raise Unproved(f'the record-reader journal cannot be read ({type(error).__name__})') from None
    finally:
        os.close(descriptor)
    if hashlib.sha256(raw).hexdigest() != reference['sha256']:
        raise Unproved('the record-reader journal no longer holds the beginning the launch names')
    paths = _paths(raw)
    if len(paths) != reference['count']:
        raise Unproved('the record-reader journal beginning names another number of records')
    return sorted(paths)


def members(trusted: Path, data) -> list[str]:
    """The records a saved launch (its parsed JSON) found before it began, whichever form names them; Unproved where
    neither form proves them, or both stand together."""
    if not isinstance(data, dict):
        raise Unproved('the launch is not an object')
    if FIELD in data:
        if INLINE in data:
            raise Unproved('the launch names its records twice')
        return resolve(trusted, data[FIELD])
    inline = data.get(INLINE, [])
    if not isinstance(inline, list) or not all(isinstance(item, str) for item in inline):
        raise Unproved('malformed inline records')
    return list(inline)


def journal(trusted: Path) -> bytes | None:
    """The seat's whole journal, for a writer that holds its lock; None where it is absent, not a regular file, past
    the bound or unreadable."""
    path = Path(trusted) / trusted_files.READERS
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > PREFIX_BOUND:
            return None
        raw = bytearray()
        while len(raw) <= PREFIX_BOUND:
            part = os.read(descriptor, min(1 << 20, PREFIX_BOUND + 1 - len(raw)))
            if not part:
                break
            raw.extend(part)
        if len(raw) > PREFIX_BOUND or not (_observed(os.fstat(descriptor)) == _observed(info) == _named(path)):
            return None  # past the bound, or not one stable observation of the file at the journal's name
        return bytes(raw)
    except OSError:
        return None
    finally:
        os.close(descriptor)


def reference(journal: bytes | None, prior) -> dict | None:
    """The reference for a launch whose records are ``prior``, from the journal's whole bytes as read under its lock:
    only where those bytes end a row and name exactly ``prior``, each once or more and nothing else. None otherwise,
    and the launch keeps its inline list."""
    wanted = {str(path) for path in prior}
    if not wanted or journal is None or not journal or len(journal) > PREFIX_BOUND:
        return None
    try:
        paths = _paths(journal)
    except Unproved:
        return None
    if set(paths) != wanted or len(paths) != len(wanted):
        return None
    return {'bytes': len(journal), 'sha256': hashlib.sha256(journal).hexdigest(), 'count': len(paths)}
