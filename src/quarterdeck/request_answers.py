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
SCAN = 50000  # directory entries of the request folder read by one listing
SCAN_SECONDS = 0.25  # measured bound on one listing's folder read
SHOWN = 10
HOUR = 3600  # an answer file older than this is not shown
MARGIN = 5.0  # seconds after the longest normal client wait in which a client may still print its answer
SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}')
UNCERTAIN = 'uncertain after a service restart'
RECORDED = 'it holds a recorded answer, not shown here'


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
    """Remove the printed answer after retirement, while it still names the very file read."""
    for suffix in ('.json', '.claimed'):
        try:
            path.with_suffix(suffix).lstat()
        except FileNotFoundError:
            continue
        return False  # the service may still need this answer to recover the request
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
            'it is kept unchanged; check whether the request took effect before asking again')


def _safe_id(stem: str) -> str:
    return stem if SAFE_ID.fullmatch(stem) else 'with an unprintable name'


def _outcome(path: Path, listed) -> tuple[str | None, str | None]:
    """A fixed outcome only where its exact text proves it; otherwise RECORDED. Never the text.

    (None, None) when the name no longer holds the file that was listed: replaced, changed or gone."""
    from .request_queue import LEGACY_RESTART_SETTLEMENT, RESTART_SETTLEMENT, SELECTION_INTERRUPTED
    expected = {(wording + '\n').encode() for wording in (RESTART_SETTLEMENT, LEGACY_RESTART_SETTLEMENT)}
    if '-select-' in path.stem:
        from .selection_outcome import REQUEST
        if REQUEST.fullmatch(path.stem):
            expected.add((SELECTION_INTERRUPTED + '\n').encode())
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None, None
    except OSError as error:
        return None, problem_of(error)
    try:
        info = os.fstat(fd)
        if _identity(info) != _identity(listed):
            return None, None
        if not any(info.st_size == len(text) for text in expected):
            return RECORDED, None
        raw = os.read(fd, info.st_size + 1)
    except OSError as error:
        return None, problem_of(error)
    finally:
        os.close(fd)
    return (UNCERTAIN if raw in expected else RECORDED), None


def recent(age_ns: int) -> bool:
    """Between the longest normal client wait and one hour, by the file's own time; a future time is never recent."""
    from .servicectl import ANSWER_SECONDS
    return int((ANSWER_SECONDS + MARGIN) * 1e9) < age_ns <= HOUR * 10 ** 9


def remaining(runtime: Path, *, now_ns: int | None = None) -> dict:
    """Answer files of the last hour that remain: bounded, content-free, read-only; older files are not mentioned."""
    folder = Path(runtime) / 'requests'
    now_ns = time.time_ns() if now_ns is None else now_ns
    found, scanned, complete = [], 0, True
    started = time.monotonic()
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if scanned >= SCAN or (scanned % 256 == 0 and time.monotonic() - started > SCAN_SECONDS):
                    complete = False
                    break
                scanned += 1
                if not entry.name.endswith('.done'):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue  # gone, or its time unknown: never shown as recent
                if not recent(now_ns - info.st_mtime_ns):
                    continue
                kind = None if stat.S_ISREG(info.st_mode) else ('a link' if stat.S_ISLNK(info.st_mode)
                                                                else 'not a regular file')
                found.append((info.st_mtime_ns, entry.name[:-5], info, kind))
    except OSError as error:
        if isinstance(error, FileNotFoundError):
            return dict(rows=[], more=False, complete=True)
        return dict(rows=[], more=False, complete=False, problem=problem_of(error))
    found.sort(key=lambda item: item[0], reverse=True)
    rows = []
    for mtime_ns, stem, info, problem in found:
        if len(rows) == SHOWN:
            return dict(rows=rows, more=True, complete=complete)
        outcome = None
        if problem is None:
            outcome, problem = _outcome(folder / f'{stem}.done', info)
            if outcome is None and problem is None:
                continue  # read, replaced or no longer recent since it was listed
        rows.append(dict(id=_safe_id(stem), age=(now_ns - mtime_ns) // 10 ** 9, outcome=outcome, problem=problem))
    return dict(rows=rows, more=False, complete=complete)


def _age(seconds: int) -> str:
    for size, unit in ((3600, 'h'), (60, 'm')):
        if seconds >= size:
            return f'{seconds // size}{unit}'
    return f'{seconds}s'


def render(listing: dict | None) -> list[str]:
    if not listing:
        return []
    if listing.get('problem'):
        return [f"  recent answer files unknown: the request folder could not be read ({listing['problem']})"]
    lines = []
    for row in listing['rows']:
        if row['problem']:
            lines.append(f"  answer file problem: request {row['id']} · {_age(row['age'])} old · {row['problem']}; "
                         "not read")
        else:
            lines.append(f"  an answer file remains: request {row['id']} · {_age(row['age'])} old · {row['outcome']}")
    if listing['more']:
        lines.append('  more answer files from the last hour may remain')
    if not listing['complete']:
        lines.append('  recent answer files may be incomplete: the request folder was too large to read in full')
    return lines
