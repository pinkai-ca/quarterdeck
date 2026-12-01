"""A request's answer file: read safely by its own waiting client, and listed by qd status without its text.

Nothing here applies, cancels, retries, delivers, settles, moves or changes a request or an answer. The client
removes its answer only after printing it (servicectl.answers_printed), and only the very file it read.
"""

from __future__ import annotations

from dataclasses import dataclass
import errno
import os
from pathlib import Path
import re
import stat
import time

LIMIT = 64 * 1024  # bytes of one answer; the service writes one line or a few
SCAN = 2000  # directory entries of the request folder read by one listing
SHOWN = 10
MARGIN = 5.0  # seconds after the longest normal client wait in which a client may still print its answer
SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}')
UNCERTAIN = 'uncertain after a service restart'


@dataclass(frozen=True)
class Answer:
    text: str | None  # the complete answer, stripped as the client always printed it
    problem: str | None  # a safe kind of failure: never a path or the file's content
    identity: tuple | None  # the file actually read, for removal of that file alone


def _identity(info) -> tuple:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def problem_of(error: OSError) -> str:
    if error.errno in (errno.EACCES, errno.EPERM):
        return 'permission denied'
    if error.errno == errno.ELOOP:
        return 'a link'
    if error.errno in (errno.EISDIR, errno.ENXIO):
        return 'not a regular file'
    return errno.errorcode.get(error.errno or 0, 'unknown error').lower().removeprefix('e') + ' error'


def read(path: Path) -> Answer | None:
    """None when no answer exists; otherwise the complete answer or a problem, never a partial text."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as error:
        return Answer(None, problem_of(error), None)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return Answer(None, 'not a regular file', None)
        if info.st_size > LIMIT:
            return Answer(None, 'too large', None)
        raw = b''
        while len(raw) <= LIMIT:
            chunk = os.read(fd, LIMIT + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
        after = os.fstat(fd)
    except OSError as error:
        return Answer(None, problem_of(error), None)
    finally:
        os.close(fd)
    if len(raw) > LIMIT:
        return Answer(None, 'too large', None)
    if _identity(after) != _identity(info) or len(raw) != after.st_size:
        return Answer(None, 'changed while it was read', None)
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        return Answer(None, 'not text', None)
    if '\x00' in text:
        return Answer(None, 'not text', None)
    if not text.endswith('\n') or not text.strip():
        return Answer(None, 'incomplete', None)  # the service always writes a complete line, by atomic rename
    return Answer(text.strip(), None, _identity(after))


def remove_if_same(path: Path, identity: tuple) -> bool:
    """Remove the answer only while the name still holds the very file that was read and printed."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or _identity(info) != identity:
        return False  # replaced or changed since it was read: another answer, kept
    path.unlink()
    return True


def unreadable(name: str, problem: str) -> str:
    return (f'result unknown: an answer for request {name} exists but could not be read ({problem}); '
            'it is kept unchanged')


def _safe_id(stem: str) -> str:
    return stem if SAFE_ID.fullmatch(stem) else 'with an unprintable name'


def _outcome(path: Path, size: int) -> tuple[str | None, str | None]:
    """A fixed outcome only where its exact text proves it; otherwise 'recorded answer'. Never the text."""
    from .request_queue import RESTART_SETTLEMENT
    expected = RESTART_SETTLEMENT + '\n'
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None, None
    except OSError as error:
        return None, problem_of(error)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, 'not a regular file'
        if info.st_size != len(expected.encode()) or size != info.st_size:
            return 'recorded answer', None
        raw = os.read(fd, info.st_size + 1)
    except OSError as error:
        return None, problem_of(error)
    finally:
        os.close(fd)
    return (UNCERTAIN if raw == expected.encode() else 'recorded answer'), None


def remaining(runtime: Path, *, now: float | None = None) -> dict:
    """Answer files left after the longest normal client wait: bounded, content-free, read-only."""
    from .servicectl import ANSWER_SECONDS
    folder = Path(runtime) / 'requests'
    now = time.time() if now is None else now
    found, scanned, complete = [], 0, True
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if scanned >= SCAN:
                    complete = False
                    break
                scanned += 1
                if not entry.name.endswith('.done'):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    found.append((now, entry.name[:-5], None, 'unknown entry'))
                    continue
                if now - info.st_mtime <= ANSWER_SECONDS + MARGIN:
                    continue  # its client may still be waiting, or printing it
                kind = None if stat.S_ISREG(info.st_mode) else ('a link' if stat.S_ISLNK(info.st_mode)
                                                                else 'not a regular file')
                found.append((info.st_mtime, entry.name[:-5], info.st_size, kind))
    except FileNotFoundError:
        return dict(rows=[], count=0, complete=True)
    except OSError as error:
        return dict(rows=[], count=None, complete=False, problem=problem_of(error))
    rows, gone = [], 0
    for mtime, stem, size, problem in sorted(found, key=lambda item: item[0], reverse=True)[:SHOWN]:
        outcome = None
        if problem is None:
            outcome, problem = _outcome(folder / f'{stem}.done', size)
            if outcome is None and problem is None:
                gone += 1
                continue  # read since it was listed
        rows.append(dict(id=_safe_id(stem), age=max(0, int(now - mtime)), outcome=outcome, problem=problem))
    return dict(rows=rows, count=len(found) - gone if complete else None, complete=complete)


def _age(seconds: int) -> str:
    for size, unit in ((86400, 'd'), (3600, 'h'), (60, 'm')):
        if seconds >= size:
            return f'{seconds // size}{unit}'
    return f'{seconds}s'


def render(listing: dict | None) -> list[str]:
    if not listing:
        return []
    if listing.get('problem'):
        return [f"  answer files unknown: the request folder could not be read ({listing['problem']})"]
    lines = []
    for row in listing['rows']:
        if row['problem']:
            lines.append(f"  answer file problem: request {row['id']} · {_age(row['age'])} old · {row['problem']}; "
                         "not read")
        else:
            lines.append(f"  an answer file remains: request {row['id']} · {_age(row['age'])} old · {row['outcome']}")
    if not listing['complete']:
        lines.append(f'  more answer files may remain: only {SCAN} entries of the request folder were read')
    elif listing['count'] > len(listing['rows']):
        lines.append(f"  {listing['count'] - len(listing['rows'])} more answer files remain")
    return lines
