"""One shared journal that gates a release's counted test on its exact, complete rehearsal.

Every entry, the daily batch and a manual one alike, goes through ``advance`` and the one journal of its program:
``runtime/release-chain/<program>/<digest>.json``, a folder 0700 and files 0600, written under the program's lock
and made durable, entry and rename included, before any spend. The lock is taken without waiting and held only to
read, reconcile and claim, never across a rehearsal, a test or a report, so no entry waits on another's long work.

Two identities are kept apart. The *spend* identity is the program and the candidate's bundle digest: each digest
has at most one rehearsal and one counted attempt started by the chain, ever. A changed baseline, a new code tip, a
new day or a restart never starts either again by itself. The *evidence* identity is everything a result stands
for: the route's name, its counted mode, its exact case list and required set, both artifacts by version and
digest, the code (commit and tree) and the contract. It is bound when the rehearsal is claimed, and every later
step, a replay of a terminal result included, is answered only for that exact identity: any other gets no counted
answer and no spend, and the record already written is kept as it is.

A rehearsal's report is *complete* when every case of the route's fixed list reached a verdict and the teardown,
the fence and the delivery are all on record. It is *eligible* only when it is complete, both artifacts were
verified as the ones named, the code and the contract are the expected ones, nothing was left behind, the fence
held, the report was delivered, and no required case failed or went unreached. An observation labelled
``differs`` is evidence: it never holds by itself. A route that is evidence-only never admits, however it ends.
Only a compact, fixed form of the report is kept: verdicts, labels, counts and booleans, never its raw text.

The look that found a candidate is kept as it was, across midnight: its time stays the first one, the counted
attempt takes its day, and deadlines count from it unless the source requires a wait. In that case they
count from the fixed end of the wait, even after a restart. Only an adapter-confirmed daily recovery can
use its scheduled look after an unspent miss. A stage's owner records its outcome in a completion file
of its own, without waiting for the lock; the next entry under the lock applies it. A stage whose owner is gone, or
cannot be read, or ended without recording an outcome, holds for review and is not retried.

A hold is reported under a durable intent and a delivery key derived from the hold alone, so a report that went out
is never dispatched again, overlapping entries never dispatch together, and a report known to have failed, or
whose dispatcher ended, is sent again with the same key, never by running anything again.

This module has no live input, no schedule and no publication of its own: the rehearsal, the counted test and the
report are passed in, and the chain only decides, claims and records.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time

from .harness.release_sources import EXPIRING_REHEARSALS, confirmed_recovery, wait_end

FOLDER = 'release-chain'
RECORD_BYTES = 64 * 1024
DIGEST = re.compile(r'[a-f0-9]{64}')
OBJECT = re.compile(r'[a-f0-9]{40}|[a-f0-9]{64}')
NAME = re.compile(r'[a-z0-9][a-z0-9.+-]{0,63}')
VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,63}')
TOKEN = re.compile(r'[a-f0-9]{32}')
VERDICTS = ('passed', 'failed', 'not-reached')
LABELS = ('shared', 'differs', 'unknown')
TEARDOWN = ('processes', 'listeners', 'folders', 'sockets')
MAX_CASES = 64  # with names of at most 64 characters, the largest record fits RECORD_BYTES with room to report
REASON_CHARS = 512
REHEARSAL_SECONDS = 600
DELIVERY_SECONDS = 60
FINISH_SECONDS = 2.0  # how long an owner tries to apply its own outcome before leaving it to the next entry
# An ordinary route's evidence, kept only once verified: each phase's proof in at most PROOF_BYTES canonical bytes.
# Two full proofs beside the largest eligible rehearsal still fit RECORD_BYTES with room to report.
PROOF_BYTES = 12 * 1024
POOL = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._+-]{0,127}')  # a pool name, in qualification.LABEL's form
TARGET = re.compile(r'[A-Za-z0-9._+-]{1,64}')
SEGMENT = re.compile(r'[A-Za-z0-9._+-]+')
PATH_CHARS = 256
ENTRIES = ('daily', 'manual')
_ENTRY_UNSET = object()  # only the existing ordinary route has a daily default
RESULTS = ('passed', 'incomplete', 'uncertain')  # a verifier's word for one phase's proof
JSON_DEPTH = 32
ANSWER_BYTES = 4096  # a verifier's answer: its word, the claim it passed and a digest

# Minutes from discovery or the fixed end of a declared source wait.
DEADLINES = {'verified': 10, 'rehearsed': 30, 'counted': 50, 'checked': 58, 'published': 60, 'outer': 120}

FOUND, REHEARSING, REHEARSED, COUNTING = 'found', 'rehearsing', 'rehearsed', 'counting'
QUALIFIED, CHECKING = 'qualified', 'checking'  # an ordinary route only: its counted proof passed; its ordinary check
COUNTED, EVIDENCE_ONLY, HELD = 'counted', 'evidence-only', 'held'
RUNNING = (REHEARSING, COUNTING, CHECKING)
EXPIRED = 'expired'
TERMINAL = (COUNTED, EVIDENCE_ONLY, HELD, EXPIRED)
STAGES = (FOUND, REHEARSING, REHEARSED, COUNTING, QUALIFIED, CHECKING, *TERMINAL)
REPORT_STATES = ('dispatching', 'failed', 'delivered')
CEILINGS = (None, REHEARSED)  # an entry that may go no further than the rehearsal (ceiling=REHEARSED)
REHEARSAL_HOLDS = (FOUND, REHEARSING, REHEARSED)  # the stages a hold of the rehearsal names

_ACTIVE: set[str] = set()  # the owner tokens of stages and reports this process is running now
_ACTIVE_LOCK = threading.Lock()


class Refused(ValueError):
    """An entry the chain cannot take: an invalid route, candidate, code or look. Nothing was written."""


class Unreadable(ValueError):
    """A journal record that is not one the chain wrote: it is reported, never repaired or overwritten."""


class FolderChanged(PermissionError):
    """The program's folder is no longer the one its claim was made in, or is not private: nothing is written."""


class Declined(Exception):
    """Raised by a rehearse callable that declines to run at all, with one fixed line: the rehearsal holds with that
    line, not as one that did not finish. Its claim stays spent."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = str(reason)[:REASON_CHARS]


class Oversized(ValueError):
    pass


@dataclass(frozen=True)
class Route:
    """One program's fixed path: the exact case list its rehearsal runs, the cases whose failure holds the spend,
    its contract, whether its counted step can admit at all (an evidence-only route never does), and whether an
    ordinary check, under a claim of its own, must pass after the counted test before the candidate is counted."""

    program: str
    name: str
    cases: tuple[str, ...]
    required: frozenset[str]
    contract: str
    counted: bool
    ordinary: bool = False

    def __post_init__(self):
        if (not NAME.fullmatch(str(self.program)) or not NAME.fullmatch(str(self.name)) or not self.cases
                or not isinstance(self.cases, tuple) or len(self.cases) > MAX_CASES
                or len(set(self.cases)) != len(self.cases)
                or not all(NAME.fullmatch(str(case)) for case in self.cases)
                or not set(self.required) <= set(self.cases) or not isinstance(self.contract, str)
                or not VERSION.fullmatch(self.contract) or type(self.counted) is not bool
                or type(self.ordinary) is not bool or self.ordinary and not self.counted):
            raise Refused('invalid release route')
        object.__setattr__(self, 'required', frozenset(self.required))

    @property
    def supports_bounded_rehearsal(self) -> bool:
        return self.counted and not self.ordinary


@dataclass(frozen=True)
class Artifact:
    version: str
    digest: str

    def __post_init__(self):
        if not VERSION.fullmatch(str(self.version)) or not DIGEST.fullmatch(str(self.digest)):
            raise Refused('invalid release artifact')


def _relative_path(value) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= PATH_CHARS or value.startswith('/'):
        return False
    return all(SEGMENT.fullmatch(part) and part not in ('.', '..') for part in value.split('/'))


@dataclass(frozen=True)
class Staged:
    """The verified staged identity an ordinary route binds beside the candidate: its target, its relative entry
    path and its signed release identity."""

    target: str
    path: str
    release_identity: str

    def __post_init__(self):
        if (not isinstance(self.target, str) or not TARGET.fullmatch(self.target) or not _relative_path(self.path)
                or not isinstance(self.release_identity, str) or not DIGEST.fullmatch(self.release_identity)):
            raise Refused('invalid staged identity')


@dataclass(frozen=True)
class Look:
    """The daily look that found the candidate, by its aware time. The counted attempt takes its UTC day."""

    at: datetime
    wait_until: datetime | None = None
    recovery_at: datetime | None = None

    def __post_init__(self):
        if not isinstance(self.at, datetime) or self.at.tzinfo is None:
            raise Refused('a look needs an aware time')


@dataclass(frozen=True)
class Owner:
    pid: int
    start: str


@dataclass(frozen=True)
class Gate:
    complete: bool
    eligible: bool
    reasons: tuple[str, ...] = ()


@dataclass
class Record:
    program: str
    version: str
    digest: str
    look_at: str
    stage: str = FOUND
    owner: dict | None = None
    identity: dict | None = None
    rehearsal: dict | None = None
    spend: dict = field(default_factory=dict)
    outcome: str | None = None
    hold: dict | None = None
    report: dict | None = None
    counted_result: dict | None = None  # an ordinary route only, and written only there
    ordinary_result: dict | None = None
    timing: dict | None = None  # bounded daily rehearsal only, including its first delivery and overdue notices
    closure: dict | None = None  # terminal supersession, preserving the original fields above
    wait_until: str | None = None  # fixed end of a declared source wait, absent on legacy records
    recovery_at: str | None = None  # the scheduled look that recovered a missed, unspent window

    def deadline(self, name: str) -> datetime:
        start = self.recovery_at or self.wait_until or self.look_at
        return datetime.fromisoformat(start) + timedelta(minutes=DEADLINES[name])


def identity_of(route: Route, *, candidate: Artifact, baseline: Artifact, code: dict, pool: str | None = None,
                staged: Staged | None = None) -> dict:
    """Everything a result stands for: never only the digest. An ordinary route binds its pool and the staged
    identity too, with the candidate as one object."""
    identity = dict(route=route.name, counted=route.counted, cases=list(route.cases), required=sorted(route.required),
                    contract=route.contract, candidate=dict(version=candidate.version, digest=candidate.digest),
                    baseline=dict(version=baseline.version, digest=baseline.digest),
                    code=dict(commit=code['commit'], tree=code['tree']))
    if route.ordinary:
        identity['candidate'].update(target=staged.target, path=staged.path, release_identity=staged.release_identity)
        identity.update(ordinary=True, pool=pool)
    return identity


def _ordinary(identity) -> bool:
    return isinstance(identity, dict) and identity.get('ordinary') is True


def _valid_code(code) -> bool:
    return (isinstance(code, dict) and set(code) == {'commit', 'tree'}
            and all(isinstance(value, str) and OBJECT.fullmatch(value) for value in code.values()))


IDENTITY_KEYS = {'route', 'counted', 'cases', 'required', 'contract', 'candidate', 'baseline', 'code'}


def _valid_identity(value, program_digest: str) -> bool:
    try:
        ordinary = 'ordinary' in value
        artifact = {'version', 'digest'}
        staged = {'target', 'path', 'release_identity'}
        candidate = value['candidate']
        return (set(value) == (IDENTITY_KEYS | {'ordinary', 'pool'} if ordinary else IDENTITY_KEYS)
                and NAME.fullmatch(value['route']) and type(value['counted']) is bool
                and isinstance(value['cases'], list) and value['cases'] and all(NAME.fullmatch(c) for c in value['cases'])
                and isinstance(value['required'], list) and set(value['required']) <= set(value['cases'])
                and VERSION.fullmatch(value['contract']) and _valid_code(value['code'])
                and set(value['baseline']) == artifact
                and set(candidate) == (artifact | staged if ordinary else artifact)
                and all(isinstance(value[side][key], str) for side in ('candidate', 'baseline') for key in value[side])
                and all(VERSION.fullmatch(value[side]['version']) and DIGEST.fullmatch(value[side]['digest'])
                        for side in ('candidate', 'baseline'))
                and value['candidate']['digest'] == program_digest
                and (not ordinary or bool(value['ordinary'] is True and value['counted'] is True
                                          and isinstance(value['pool'], str) and POOL.fullmatch(value['pool'])
                                          and TARGET.fullmatch(candidate['target'])
                                          and _relative_path(candidate['path'])
                                          and DIGEST.fullmatch(candidate['release_identity'])))) is True
    except (TypeError, KeyError, AttributeError):
        return False


# ---- storage ------------------------------------------------------------------------------------------------------

def _fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _private_directory(path: Path) -> None:
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    else:
        _fsync_directory(path.parent)  # the new entry is durable before anything is claimed inside it
    _check_directory(path)


def _check_directory(path: Path) -> None:
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError('release chain folder ownership or mode is wrong')


def folder(runtime: Path, program: str) -> Path:
    if not NAME.fullmatch(str(program)):
        raise Refused('invalid program name')
    return Path(runtime) / FOLDER / program


LOCK_RETRIES = 8  # a folder replaced under its holder this often in one entry: the entry returns busy


class Place(type(Path())):
    """The program's folder as its lock holder found it: the path, and the device and inode the lock is held on.
    Every write made through it (``_durable``) is made only into that very folder."""

    def __init__(self, *parts, identity: tuple[int, int] | None = None):
        super().__init__(*parts)
        self.identity = identity


@contextmanager
def _locked(runtime: Path, program: str, *, wait: float = 0.0, create: bool = True):
    """The program's journal lock, tried until WAIT seconds pass: None when another entry holds it.

    The lock is the program's folder itself, held by a descriptor of it. The folder holds the journal, so it is not
    replaced while records stand in it; and after the lock is taken, the folder now at the path must still be the one
    locked, private and the caller's, or the lock is let go and the folder now there is taken instead. So two entries
    never decide at once on two folders, as they could on a separate lock file that one removed and the other created
    again. What the holder writes goes into the locked folder alone (``Place``)."""
    base = Path(runtime) / FOLDER
    directory = _private_directory if create else _check_directory
    directory(base)
    path = base / program
    deadline = time.monotonic() + wait
    fd, replaced = None, 0
    try:
        while True:
            directory(path)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise FolderChanged('release chain folder ownership or mode is wrong')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                fd = None
                if time.monotonic() >= deadline:
                    yield None
                    return
                time.sleep(0.02)
                continue
            try:
                there = os.lstat(path)
            except FileNotFoundError:
                there = None
            if there is not None and (there.st_dev, there.st_ino) == (info.st_dev, info.st_ino):
                break
            os.close(fd)  # the folder locked is no longer the program's folder
            fd = None
            replaced += 1
            if replaced >= LOCK_RETRIES:
                yield None
                return
        yield Place(path, identity=(info.st_dev, info.st_ino))
    finally:
        if fd is not None:
            os.close(fd)


def _read_json(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise Unreadable('release chain file ownership or mode is wrong')
        raw = stream.read(RECORD_BYTES + 1)
    if len(raw) > RECORD_BYTES:
        raise Unreadable('release chain file oversized')
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise Unreadable('release chain file is not JSON') from error


def _durable(place: Path, name: str, value: dict, *, exclusive: bool = False,
             expected: tuple[int, int] | None = None) -> None:
    """Write one small file whole and durably: content, entry and rename. Oversized or unserializable values raise
    before anything is replaced. Every step works from one descriptor of the folder, checked private first and, with
    EXPECTED, checked to be the folder the claim was made in (``FolderChanged``): a folder replaced since is never
    written into."""
    try:
        raw = (json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')) + '\n').encode('ascii')
    except (TypeError, ValueError) as error:
        raise Oversized('release chain value is not serializable') from error
    if len(raw) > RECORD_BYTES:
        raise Oversized('release chain value oversized')
    if expected is None:
        expected = getattr(place, 'identity', None)  # a locked folder: its writes go into it alone
    folder_fd = os.open(place, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(folder_fd)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700
                or expected is not None and (info.st_dev, info.st_ino) != tuple(expected)):
            raise FolderChanged('release chain folder is not the one claimed')
        temporary = f'.{name}.{secrets.token_hex(4)}.tmp'
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder_fd)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if exclusive:
                # an existing file stands: the first outcome recorded is the one
                os.link(temporary, name, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
                os.unlink(temporary, dir_fd=folder_fd)
            else:
                os.replace(temporary, name, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=folder_fd)
            except FileNotFoundError:
                pass
            raise
        os.fsync(folder_fd)
    finally:
        os.close(folder_fd)


EVIDENCE_KEYS = {'cases', 'case_list', 'teardown', 'fence_unchanged', 'delivered', 'held', 'candidate', 'baseline',
                 'code', 'contract'}
# The counted step's outcome as the journal keeps it: a fixed word, never a callback's text.
OUTCOMES = ('passed', 'evidence-only', 'held', 'busy', 'deferred', 'unresolved', 'error', 'unknown')
SETTLED = (REHEARSED, COUNTING, QUALIFIED, CHECKING, COUNTED, EVIDENCE_ONLY)  # stages on an eligible rehearsal


def _aware(value) -> bool:
    try:
        return isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _route_of(program: str, identity: dict) -> Route:
    return Route(program, identity['route'], tuple(identity['cases']), frozenset(identity['required']),
                 identity['contract'], identity['counted'], _ordinary(identity))


# ---- an ordinary route's proofs -----------------------------------------------------------------------------------

def _json_walk(value, limit: int) -> str:
    """'ok', 'shape' or 'size'. Plain JSON by exact type, all the way down: dicts with string keys, lists, strings,
    integers that are not booleans, booleans and None; no float, tuple or other type, so nothing two readings could
    equate differently. Walked without recursion, and stopped as soon as the least its serialized form could take
    passes LIMIT bytes, so a vast or deep value from a callback is never walked or serialized whole."""
    stack, size = [(value, 0)], 0
    while stack:
        item, depth = stack.pop()
        if depth > JSON_DEPTH:
            return 'shape'
        kind = type(item)
        if item is None or kind is bool:
            size += 4
        elif kind is int:
            size += max(1, item.bit_length() * 3 // 10)  # no fewer digits than this
        elif kind is str:
            size += len(item) + 2
        elif kind is list or kind is dict:
            size += 1 + max(1, len(item))  # its brackets and separators, before any member is looked at
            if size > limit:
                return 'size'
            if kind is dict:
                for key, member in item.items():
                    if type(key) is not str:
                        return 'shape'
                    size += len(key) + 3
                    if size > limit:
                        return 'size'
                    stack.append((member, depth + 1))
            else:
                stack.extend((member, depth + 1) for member in item)
        else:
            return 'shape'
        if size > limit:
            return 'size'
    return 'ok'


def _exact_json(value, limit: int = RECORD_BYTES) -> bool:
    return _json_walk(value, limit) == 'ok'


def canonical(value) -> bytes:
    """The one byte form every digest and comparison uses: sorted keys, compact, ASCII, no newline."""
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')


def _snapshot(value):
    """An independent copy, rebuilt from its canonical bytes, of a value already proved exact JSON."""
    return json.loads(canonical(value))


def _same(left, right) -> bool:
    try:
        return _exact_json(left) and _exact_json(right) and canonical(left) == canonical(right)
    except (TypeError, ValueError, RecursionError):
        return False


def claim_of(record: Record, phase: str) -> dict:
    """The claim one phase was made under, projected from the record alone: its own token, the time its spend was
    claimed (started_at, canonical UTC), the look's day, and the identity's pool, contract, code and candidate with
    its staged identity. Baseline, entry and program stay in the chain."""
    identity = record.identity
    candidate = identity['candidate']
    return dict(phase=phase, token=record.spend[phase]['claim'], started_at=record.spend[phase]['at'],
                day=_look_day(record), pool=identity['pool'], contract=identity['contract'],
                commit=identity['code']['commit'], tree=identity['code']['tree'],
                candidate={key: candidate[key] for key in ('version', 'digest', 'target', 'path', 'release_identity')})


def counted_of(record: Record) -> dict:
    """The retained counted pass as the ordinary phase receives it: its three result fields, never its proof."""
    kept = record.counted_result
    return dict(outcome=kept['outcome'], claim=_snapshot(kept['claim']), sha256=kept['sha256'])


def _valid_result(kept, record: Record, phase: str) -> bool:
    """A kept result in its exact form: a pass with the claim the record itself projects and a verified proof
    whose canonical bytes have that digest, or a hold's word alone."""
    if not isinstance(kept, dict) or not _exact_json(kept):
        return False
    if set(kept) == {'outcome'}:
        return kept['outcome'] in RESULTS[1:]
    if set(kept) != {'outcome', 'claim', 'sha256', 'proof'} or kept['outcome'] != 'passed':
        return False
    if not isinstance(kept['sha256'], str) or not DIGEST.fullmatch(kept['sha256']) or type(kept['proof']) is not dict:
        return False
    raw = canonical(kept['proof'])
    return (len(raw) <= PROOF_BYTES and hashlib.sha256(raw).hexdigest() == kept['sha256']
            and _same(kept['claim'], claim_of(record, phase)))


def _passed(kept) -> bool:
    return isinstance(kept, dict) and kept.get('outcome') == 'passed'


def _valid_results(record: Record) -> bool:
    counted, ordinary = record.counted_result, record.ordinary_result
    if not _ordinary(record.identity):
        return counted is None and ordinary is None
    if counted is not None and ('counted' not in record.spend or not _valid_result(counted, record, 'counted')):
        return False
    if ordinary is not None and ('ordinary' not in record.spend or not _passed(counted)
                                 or not _valid_result(ordinary, record, 'ordinary')):
        return False
    if record.stage in (QUALIFIED, CHECKING) and not (_passed(counted) and ordinary is None):
        return False
    if record.stage == COUNTED and not (_passed(counted) and _passed(ordinary)):
        return False
    return record.stage != EVIDENCE_ONLY  # an ordinary route admits through both proofs or not at all


def _valid_evidence(kept, identity) -> bool:
    """A kept report in its exact fixed form for IDENTITY's case list: nothing missing, nothing extra, strict types."""
    if not isinstance(kept, dict) or set(kept) != EVIDENCE_KEYS:
        return False
    cases = kept['cases']
    if not isinstance(cases, dict) or sorted(cases) != sorted(identity['cases']):  # the journal sorts its keys
        return False
    for case in cases.values():
        if not (isinstance(case, dict) and set(case) == {'verdict', 'label'}
                and (case['verdict'] is None or case['verdict'] in VERDICTS)
                and (case['label'] is None or case['label'] in LABELS)):
            return False
    teardown = kept['teardown']
    if teardown is not None and not (isinstance(teardown, dict) and set(teardown) == set(TEARDOWN)
                                     and all(type(n) is int and n >= 0 for n in teardown.values())):
        return False
    for side in ('candidate', 'baseline'):
        seen = kept[side]
        if seen is not None and not (isinstance(seen, dict) and set(seen) == {'version', 'digest', 'verified'}
                                     and (seen['version'] is None or isinstance(seen['version'], str)
                                          and VERSION.fullmatch(seen['version']))
                                     and (seen['digest'] is None or isinstance(seen['digest'], str)
                                          and DIGEST.fullmatch(seen['digest']))
                                     and type(seen['verified']) is bool):
            return False
    return (type(kept['case_list']) is bool and type(kept['held']) is bool
            and all(kept[key] is None or type(kept[key]) is bool for key in ('fence_unchanged', 'delivered'))
            and (kept['code'] is None or _valid_code(kept['code']))
            and (kept['contract'] is None or isinstance(kept['contract'], str) and VERSION.fullmatch(kept['contract'])))


def _valid_rehearsal(value, program: str, identity: dict | None, *, settled: bool) -> bool:
    """A kept rehearsal whose verdict, recomputed from its own evidence against the saved identity, is the one it
    records; one that a settled stage stands on must be complete and eligible."""
    try:
        if identity is None or not isinstance(value, dict) or set(value) != {'evidence', 'complete', 'eligible', 'reasons'}:
            return False
        if type(value['complete']) is not bool or type(value['eligible']) is not bool or not isinstance(value['reasons'], list):
            return False
        kept = value['evidence']
        if kept is not None and not _valid_evidence(kept, identity):
            return False
        verdict = judge(_route_of(program, identity), kept, identity)
        return ((verdict.complete, verdict.eligible, list(verdict.reasons))
                == (value['complete'], value['eligible'], value['reasons'])
                and (not settled or verdict.eligible))
    except (TypeError, KeyError, AttributeError, ValueError):
        return False


def _valid_owner(owner) -> bool:
    return (isinstance(owner, dict) and set(owner) == {'pid', 'start', 'token'} and type(owner['pid']) is int
            and isinstance(owner['start'], str) and isinstance(owner['token'], str) and bool(TOKEN.fullmatch(owner['token'])))


def _moment(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _canonical_utc(value) -> bool:
    return _aware(value) and _moment(value).astimezone(UTC).isoformat() == value


def rehearsal_deadline(record: Record) -> datetime:
    """The original look and claim include cleanup. All sends share the first delivery's remaining minute."""
    end = record.deadline('rehearsed')
    if 'rehearsal' in record.spend:
        end = min(end, _moment(record.spend['rehearsal']['at']) + timedelta(seconds=REHEARSAL_SECONDS))
    if record.timing['delivery_at'] is not None:
        end = min(end, _moment(record.timing['delivery_at']) + timedelta(seconds=DELIVERY_SECONDS))
    return end


def _on_time(record, at):
    start = record.timing['delivery_at'] or record.spend.get('rehearsal', {}).get('at') or record.look_at
    return isinstance(at, datetime) and at.tzinfo is not None and _moment(start) <= at < rehearsal_deadline(record)


def _valid_timing(record):
    timing = record.timing
    if timing is None:
        return True
    if (record.stage not in (*REHEARSAL_HOLDS, HELD)
            or record.identity is not None and (_ordinary(record.identity) or not record.identity['counted'])
            or not _canonical_utc(record.look_at) or not isinstance(timing, dict)
            or set(timing) != {'recipients', 'delivery_at', 'completed_at', 'alarms'}):
        return False
    pairs, alarms = timing['recipients'], timing['alarms']
    if (not isinstance(pairs, dict) or set(pairs) != {'engineering', 'captain'}
            or not all(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._@-]{0,127}', name)
                       for name in pairs.values()) or pairs['engineering'] == pairs['captain']
            or not isinstance(alarms, dict) or not set(alarms) <= {REHEARSING, 'dispatching'}
            or not all(isinstance(token, str) and TOKEN.fullmatch(token) for token in alarms.values())):
        return False
    claim = record.spend.get('rehearsal', {}).get('at')
    if claim is not None and (not _canonical_utc(claim)
                              or not _moment(record.look_at) <= _moment(claim) < record.deadline('rehearsed')):
        return False
    start, finish = timing['delivery_at'], timing['completed_at']
    if start is not None and (not _canonical_utc(start) or _moment(start) < _moment(claim or record.look_at)
                              or not _on_time(record, _moment(start)) or record.stage == FOUND):
        return False
    if record.report is not None and start is None:
        return False
    if REHEARSING in alarms and (claim is None or record.stage == REHEARSING
                                  and alarms[REHEARSING] != record.owner['token']):
        return False
    if 'dispatching' in alarms and (record.report is None or record.report['state'] == 'dispatching'
                                    and alarms['dispatching'] != record.report['owner']['token']):
        return False
    if record.stage == REHEARSED:
        return start is not None and _canonical_utc(finish) and _on_time(record, _moment(finish))
    return finish is None


def delivery_claim(claim: Record, current: Record, deadline: datetime) -> bool:
    """Admit exactly one change to a running claim: its first delivery start, with the resulting bound."""
    try:
        if (not isinstance(claim, Record) or not isinstance(current, Record) or claim.stage != REHEARSING
                or not claim.timing or claim.timing['delivery_at'] is not None or not current.timing
                or current.timing['delivery_at'] is None or not _valid_timing(current)):
            return False
        expected = replace(claim, timing=dict(claim.timing, delivery_at=current.timing['delivery_at']))
        return current == expected and rehearsal_deadline(current) == deadline
    except (TypeError, KeyError, ValueError, AttributeError, OverflowError):
        return False


def _valid_claim_spend(spend: dict, record: Record) -> bool:
    """A phase's own claim time, look day, entry and token."""
    return (isinstance(spend, dict) and set(spend) == {'at', 'day', 'entry', 'claim'} and _canonical_utc(spend['at'])
            and spend['day'] == _look_day(record) and spend['entry'] in ENTRIES
            and isinstance(spend['claim'], str) and bool(TOKEN.fullmatch(spend['claim'])))


def _valid_spend(record: Record) -> bool:
    spend = record.spend
    ordinary = _ordinary(record.identity)
    if not isinstance(spend, dict) or not set(spend) <= ({'rehearsal', 'counted', 'ordinary'} if ordinary
                                                         else {'rehearsal', 'counted'}):
        return False
    if 'rehearsal' in spend and not (isinstance(spend['rehearsal'], dict) and set(spend['rehearsal']) == {'at'}
                                     and _aware(spend['rehearsal']['at'])):
        return False
    if 'counted' in spend and 'rehearsal' not in spend:
        return False
    if ordinary:
        if 'rehearsal' in spend and not _canonical_utc(spend['rehearsal']['at']):
            return False
        if 'counted' in spend and not _valid_claim_spend(spend['counted'], record):
            return False
        running = {COUNTING: 'counted', CHECKING: 'ordinary'}.get(record.stage)
        if running is not None and (not isinstance(record.owner, dict) or running not in spend
                                    or record.owner.get('token') != spend[running]['claim']):
            return False  # a running phase is owned by the very claim its spend names
        if 'ordinary' in spend and ('counted' not in spend or not _valid_claim_spend(spend['ordinary'], record)
                                    or spend['ordinary']['claim'] == spend['counted']['claim']
                                    or _moment(spend['ordinary']['at']) < _moment(spend['counted']['at'])):
            return False  # each claim its own, and the ordinary phase never starts before the counted one
    elif 'counted' in spend:
        counted = spend['counted']
        if isinstance(counted, dict) and set(counted) == {'at', 'day'}:
            # Earlier claims of either entry had just these fields. Their origin stays unknown even on recovery.
            if not _aware(counted['at']) or counted['day'] != _look_day(record):
                return False
        elif not _valid_claim_spend(counted, record):
            return False
        elif record.stage == COUNTING and record.owner['token'] != counted['claim']:
            return False
    needs = {FOUND: (), REHEARSING: ('rehearsal',), REHEARSED: ('rehearsal',), COUNTING: ('rehearsal', 'counted'),
             QUALIFIED: ('rehearsal', 'counted'), CHECKING: ('rehearsal', 'counted', 'ordinary'),
             COUNTED: ('rehearsal', 'counted', 'ordinary') if ordinary else ('rehearsal', 'counted'),
             EVIDENCE_ONLY: ('rehearsal', 'counted'), HELD: ()}[record.stage]
    exact = record.stage in (FOUND, REHEARSING, REHEARSED, QUALIFIED)
    if record.stage in (QUALIFIED, CHECKING) and not ordinary:
        return False
    return all(name in spend for name in needs) and (not exact or set(spend) == set(needs))


def _valid_report(record: Record) -> bool:
    report = record.report
    if report is None:
        return True
    if record.stage != HELD or not isinstance(report, dict) or report.get('key') != delivery_key(record):
        return False
    attempts = report.get('attempts')
    if type(attempts) is not int or attempts < 1:
        return False
    if report.get('state') == 'dispatching':
        return set(report) == {'key', 'state', 'owner', 'attempts'} and _valid_owner(report['owner'])
    return report.get('state') in ('failed', 'delivered') and set(report) == {'key', 'state', 'attempts'}


def _valid_expiry(record):
    """Verify the prior state under its own rules. A binding alone never had a claim or addressees."""
    end = record.closure
    if (record.program not in EXPIRING_REHEARSALS or not isinstance(end, dict)
            or set(end) != {'prior', 'at', 'batch', 'successor', 'version', 'look_at', 'new_batch', 'binding'}
            or end['prior'] not in ('binding', FOUND, HELD)
            or not all(_canonical_utc(at) for at in (record.look_at, end['at'], end['look_at']))
            or not all(DIGEST.fullmatch(value) for value in (record.digest, end['successor'], end['binding']))
            or end['successor'] == record.digest or not TOKEN.fullmatch(end['new_batch'])
            or end['batch'] == end['new_batch'] or not _moment(record.look_at) < _moment(end['look_at'])
            or not _moment(end['look_at']) <= _moment(end['at']) < (
                _moment(end['look_at']) + timedelta(minutes=DEADLINES['rehearsed']))):
        return False

    bare = end['prior'] == 'binding'
    prior = replace(record, stage=FOUND if bare else end['prior'], closure=None)
    _validate(_fields(prior), prior.program, prior.digest)
    if (bare != (prior.timing is None) or prior.outcome is not None or set(prior.spend) - {'rehearsal'}
            or not prior.spend and prior.rehearsal is not None):
        return False
    if prior.stage == HELD:
        if (prior.hold['stage'] not in REHEARSAL_HOLDS or (prior.report or {}).get('state') == 'delivered'
                or bool(prior.spend) != (prior.hold['stage'] != FOUND)):
            return False
    if prior.identity is None:
        if prior.stage != HELD or prior.hold['stage'] != FOUND or prior.spend or end['batch'] is not None:
            return False
    elif not TOKEN.fullmatch(end['batch']) or _ordinary(prior.identity) or not prior.identity['counted']:
        return False
    deadline = prior.deadline('rehearsed') if bare else rehearsal_deadline(prior)
    return _moment(end['at']) >= deadline and EXPIRING_REHEARSALS[prior.program](prior, end['version'])


def _valid_wait(record):
    if record.wait_until is None:
        return record.recovery_at is None
    if record.recovery_at is not None and (not _canonical_utc(record.recovery_at)
            or _moment(record.recovery_at) < _moment(record.wait_until) + timedelta(minutes=DEADLINES['verified'])):
        return False
    return (_ordinary(record.identity) and record.timing is None
            and _canonical_utc(record.look_at) and _canonical_utc(record.wait_until)
            and _moment(record.wait_until) == wait_end(record.program, _moment(record.look_at))
            and all(_moment(row['at']) >= _moment(record.recovery_at or record.wait_until)
                    and (phase == 'rehearsal' or row['entry'] == 'daily')
                    for phase, row in record.spend.items()))


def _validate(raw, program: str, digest: str) -> Record:
    """A record exactly as the chain writes it, or Unreadable: never repaired, overwritten or spent on."""
    try:
        record = Record(**raw)
    except TypeError as error:
        raise Unreadable('release chain record has unknown or missing fields') from error
    try:
        if record.stage == EXPIRED:
            if record.program == program and record.digest == digest and _valid_expiry(record):
                return record
            raise Unreadable('inconsistent expiry')
        ok = (record.closure is None and record.program == program and record.digest == digest
              and isinstance(record.version, str)
              and bool(VERSION.fullmatch(record.version)) and _aware(record.look_at) and record.stage in STAGES
              and (record.owner is not None) == (record.stage in RUNNING)
              and (record.owner is None or _valid_owner(record.owner))
              and (record.identity is None or _valid_identity(record.identity, digest))
              and (record.identity is not None or record.stage in (FOUND, HELD))
              and (record.identity is None or record.identity['candidate']['version'] == record.version)
              and _valid_spend(record) and _valid_wait(record)
              and (record.rehearsal is None or _valid_rehearsal(record.rehearsal, program, record.identity,
                                                                settled=record.stage in SETTLED))
              and (record.rehearsal is not None or record.stage not in SETTLED)
              and (record.outcome is None or record.outcome in OUTCOMES)
              and (record.outcome is not None or record.stage not in (COUNTED, EVIDENCE_ONLY))
              and (record.outcome is None or record.stage in (COUNTED, EVIDENCE_ONLY, HELD))
              and (record.stage != COUNTED or record.outcome == 'passed' and record.identity['counted'] is True)
              and (record.stage != EVIDENCE_ONLY or record.outcome == 'evidence-only'
                   or record.outcome == 'passed' and record.identity['counted'] is False)
              and (not _ordinary(record.identity) or record.outcome is None or record.stage == COUNTED)
              and _valid_results(record)
              and ((record.stage == HELD) == (record.hold is not None))
              and (record.hold is None or isinstance(record.hold, dict) and set(record.hold) == {'stage', 'reason'}
                   and record.hold['stage'] in STAGES and record.hold['stage'] != EXPIRED
                   and isinstance(record.hold['reason'], str)
                   and len(record.hold['reason']) <= REASON_CHARS)
              and _valid_report(record) and _valid_timing(record))
    except (TypeError, KeyError, AttributeError, ValueError, OverflowError):
        ok = False
    if not ok:
        raise Unreadable('release chain record is inconsistent')
    return record


def _read(place: Path, program: str, digest: str) -> Record | None:
    try:
        raw = _read_json(place / f'{digest}.json')
    except FileNotFoundError:
        return None
    return _validate(raw, program, digest)


def _fields(record: Record) -> dict:
    """The record as written: an ordinary route's two results only where they stand, so a route without ordinary
    work writes exactly the fields it always has."""
    optional = ('counted_result', 'ordinary_result', 'timing', 'closure', 'wait_until', 'recovery_at')
    return {key: value for key, value in record.__dict__.items() if key not in optional or value is not None}


def _write(place: Path, record: Record) -> None:
    _durable(place, f'{record.digest}.json', _fields(record))


def read(runtime: Path, program: str, digest: str) -> Record | None:
    """The journal's record of one candidate, read without the lock: a reading, never a claim."""
    return _read(folder(runtime, program), program, digest)


def records(runtime: Path, program: str) -> list[Record]:
    place = folder(runtime, program)
    try:
        names = sorted(os.listdir(place))
    except FileNotFoundError:
        return []
    return [_read(place, program, name.removesuffix('.json')) for name in names
            if name.endswith('.json') and DIGEST.fullmatch(name.removesuffix('.json'))]


# ---- owners -------------------------------------------------------------------------------------------------------

def process_start(pid: int) -> str | None:
    from .seat import process_start as start
    return start(pid)


def current_owner() -> Owner:
    pid = os.getpid()
    start = process_start(pid)
    if start is None:
        raise PermissionError('this process cannot prove its own start time')
    return Owner(pid, start)


def _owned(owner: Owner) -> dict:
    token = secrets.token_hex(16)
    with _ACTIVE_LOCK:
        _ACTIVE.add(token)
    return dict(pid=owner.pid, start=owner.start, token=token)


def _release(token: str) -> None:
    with _ACTIVE_LOCK:
        _ACTIVE.discard(token)


def _owner_state(owner: dict | None, me: Owner, starts) -> str:
    """'alive' for running work, 'gone' for an owner that has ended or whose work in this process has ended,
    'unknown' where it cannot be told."""
    if not isinstance(owner, dict) or type(owner.get('pid')) is not int or not isinstance(owner.get('start'), str):
        return 'unknown'
    if owner['pid'] == me.pid and owner['start'] == me.start:
        with _ACTIVE_LOCK:
            return 'alive' if owner.get('token') in _ACTIVE else 'gone'
    try:
        start = starts(owner['pid'])
    except Exception:
        return 'unknown'
    return 'alive' if start == owner['start'] else 'gone'


# ---- the gate -----------------------------------------------------------------------------------------------------

def normalized(route: Route, rehearsal) -> dict | None:
    """The compact, fixed form of a rehearsal report that the journal keeps: verdicts, labels, counts and booleans
    from the route's own case list, never the report's text. None for anything that is not a report."""
    if not isinstance(rehearsal, dict):
        return None
    cases = rehearsal.get('cases') if isinstance(rehearsal.get('cases'), dict) else {}
    kept = {}
    for name in route.cases:
        case = cases.get(name)
        verdict = case.get('verdict') if isinstance(case, dict) else None
        label = case.get('label', 'unknown') if isinstance(case, dict) else None
        kept[name] = dict(verdict=verdict if verdict in VERDICTS else None, label=label if label in LABELS else None)
    teardown = rehearsal.get('teardown')
    teardown = ({key: teardown[key] for key in TEARDOWN}
                if isinstance(teardown, dict) and set(teardown) == set(TEARDOWN)
                and all(type(teardown[key]) is int and 0 <= teardown[key] < 2 ** 31 for key in TEARDOWN) else None)

    def artifact(value):
        if not isinstance(value, dict):
            return None
        version, digest = value.get('version'), value.get('digest')
        return dict(version=version if isinstance(version, str) and VERSION.fullmatch(version) else None,
                    digest=digest if isinstance(digest, str) and DIGEST.fullmatch(digest) else None,
                    verified=value.get('verified') is True)

    code = rehearsal.get('code')
    flag = lambda value: value if type(value) is bool else None
    return dict(cases=kept, case_list=sorted(cases) == sorted(route.cases), teardown=teardown,
                fence_unchanged=flag(rehearsal.get('fence_unchanged')), delivered=flag(rehearsal.get('delivered')),
                held=rehearsal.get('held') is not None,
                candidate=artifact(rehearsal.get('candidate')), baseline=artifact(rehearsal.get('baseline')),
                code=dict(code) if _valid_code(code) else None,
                contract=rehearsal.get('contract') if isinstance(rehearsal.get('contract'), str)
                and VERSION.fullmatch(rehearsal.get('contract')) else None)


def judge(route: Route, kept: dict | None, identity: dict) -> Gate:
    """Whether a normalized report is complete, and whether it opens the counted attempt for IDENTITY. Pure."""
    if kept is None:
        return Gate(False, False, ('no rehearsal on record',))
    missing = []
    if not kept['case_list']:
        missing.append('the fixed case list')
    for name in route.cases:
        if kept['cases'][name]['verdict'] is None:
            missing.append(f'{name}: no verdict')
        elif kept['cases'][name]['label'] is None:
            missing.append(f'{name}: unreadable label')
    for key, name in (('teardown', 'teardown evidence'), ('fence_unchanged', 'fence evidence'),
                      ('delivered', 'delivery evidence')):
        if kept[key] is None:
            missing.append(name)
    if missing:
        return Gate(False, False, tuple(f'incomplete: {item}' for item in missing))
    reasons = []
    if kept['held']:
        reasons.append('the rehearsal held')
    for side in ('candidate', 'baseline'):
        seen, expected = kept[side], identity[side]
        if seen is None or seen['digest'] != expected['digest'] or seen['version'] != expected['version'] \
                or not seen['verified']:
            reasons.append(f'{side} artifact not verified as {expected["version"]}')
    if kept['code'] != identity['code']:
        reasons.append('rehearsed on other code')
    if kept['contract'] != identity['contract']:
        reasons.append('rehearsed under another contract')
    if any(kept['teardown'][key] for key in TEARDOWN):
        reasons.append('teardown left something behind')
    if not kept['fence_unchanged']:
        reasons.append('the ship changed during the rehearsal')
    if not kept['delivered']:
        reasons.append('the rehearsal report was not delivered')
    for name in route.cases:
        verdict = kept['cases'][name]['verdict']
        if name in route.required and verdict != 'passed':
            reasons.append(f'{name}: {verdict}')
    return Gate(True, not reasons, tuple(reasons))


def gate(route: Route, rehearsal, *, candidate: Artifact, baseline: Artifact, code: dict) -> Gate:
    """Judge a raw rehearsal report against the route and the exact artifacts and code."""
    return judge(route, normalized(route, rehearsal), identity_of(route, candidate=candidate, baseline=baseline, code=code))


# ---- the chain ----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Step:
    """What one call did: 'busy', 'mismatch', 'unreadable', 'pending', a stage, or 'reported'."""

    action: str
    record: Record | None = None


@dataclass(frozen=True)
class Proved:
    """An ordinary route's four callables. Each takes and returns plain JSON values only, and the chain imports
    nothing of the program's:

    ``count(claim)`` runs the one counted test under its claim and returns its proof.
    ``check(claim, counted)`` runs the one ordinary check under its own claim, given the retained counted pass
    (outcome, claim and sha256), and returns its proof.
    ``verify_counted(claim, proof)`` and ``verify_ordinary(claim, proof, counted)`` are pure, and return a result:
    {outcome: passed | incomplete | uncertain, claim, sha256}, the claim and the proof's canonical digest on a pass,
    both None otherwise.
    """

    count: object
    check: object
    verify_counted: object
    verify_ordinary: object

    def __post_init__(self):
        if not all(callable(value) for value in (self.count, self.check, self.verify_counted, self.verify_ordinary)):
            raise Refused('an ordinary route needs its four callables')


def advance(runtime: Path, route: Route, *, candidate: Artifact, baseline: Artifact, code: dict, look: Look,
            rehearse, report, qualify=None, proved: Proved | None = None, pool: str | None = None,
            staged: Staged | None = None, entry=_ENTRY_UNSET, now=None, owner: Owner | None = None,
            starts=process_start, ceiling: str | None = None, bounded_recipients=None) -> Step:
    """Take the candidate one step along its chain, at most one spend per call.

    ``rehearse(candidate, baseline)`` returns the rehearsal's report (a dict, see ``normalized``). On a route without
    ordinary work, ``qualify(candidate, day)`` runs the one counted attempt and returns its outcome: 'passed',
    'evidence-only' or anything else, a hold. An ordinary route takes ``proved``, its pool and its staged identity
    instead: its counted test and its ordinary check each run under a claim of their own, and each proof is kept only
    once its verifier passed it. ``report(record, key)`` delivers a hold to its readers, idempotently by KEY, and
    returns True once delivered. Every callable is called without the lock. ``entry`` records which entry claimed a
    phase ('daily' or 'manual'). A new counted claim without ordinary work needs an explicit entry. A later
    caller cannot change that choice by finishing the claim. ``now`` returns an aware time.

    ``ceiling=REHEARSED`` takes the candidate no further than its rehearsal: it claims, runs, settles or reports only
    the rehearsal, under the lock in both reconciliation paths, and needs neither ``qualify`` nor ``proved`` (an
    ordinary route still binds its pool and staged identity, which are identity). A rehearsed record and every later
    stage, a hold of counted or ordinary work included, are returned exactly as they are: no verifier, claim, hold or
    report. A hold of the rehearsal is still reported, so its delivery recovers on any entry.

    With bounded_recipients, the daily rehearsal callback takes a third argument, begin_delivery. Call it once
    before settlement for the first delivery time and deadline. Bounded records stay under this ceiling.
    """
    if not isinstance(route, Route) or not isinstance(look, Look):
        raise Refused('invalid release route or look')
    if not isinstance(candidate, Artifact) or not isinstance(baseline, Artifact) or candidate.digest == baseline.digest:
        raise Refused('a candidate must be a different artifact from its baseline')
    if not _valid_code(code):
        raise Refused('code is named by its commit and tree')
    if entry is _ENTRY_UNSET:
        entry = 'daily' if route.ordinary else None
    elif entry not in ENTRIES:
        raise Refused('an entry is daily or manual')
    if ceiling not in CEILINGS:
        raise Refused('the only ceiling is the rehearsal')
    capped = ceiling == REHEARSED
    if bounded_recipients is not None and (not capped or not route.supports_bounded_rehearsal or entry != 'daily'):
        raise Refused('only a daily rehearsal without an ordinary phase can take a bounded claim')
    if route.ordinary:
        if (qualify is not None or not (isinstance(proved, Proved) or capped and proved is None)
                or not isinstance(staged, Staged) or not isinstance(pool, str) or not POOL.fullmatch(pool)):
            raise Refused('an ordinary route takes its proved callables, its pool and its staged identity')
    elif (not (callable(qualify) or capped and qualify is None) or proved is not None or pool is not None
          or staged is not None):
        raise Refused('a route without ordinary work takes its counted test alone')
    due = wait_end(route.program, look.at.astimezone(UTC)) if route.ordinary and entry == 'daily' else None
    if look.wait_until is not None and look.wait_until != due:
        raise Refused('the daily source wait must match the original look')
    now = now or (lambda: datetime.now(UTC))
    me = owner or current_owner()
    identity = identity_of(route, candidate=candidate, baseline=baseline, code=code, pool=pool, staged=staged)
    recovery = None
    if look.recovery_at is not None:
        if (due is None or look.wait_until is None or not isinstance(look.recovery_at, datetime)
                or look.recovery_at.utcoffset() is None
                or look.recovery_at < due + timedelta(minutes=DEADLINES['verified'])
                or not confirmed_recovery(runtime, route.program, look, identity)):
            raise Refused('unconfirmed daily recovery')
        recovery = look.recovery_at.astimezone(UTC).isoformat()
    reverified = _reverify(runtime, route, candidate, identity, proved) if route.ordinary and not capped else None

    with _locked(runtime, route.program) as place:
        if place is None:
            return Step('busy')
        try:
            record = _read(place, route.program, candidate.digest)
        except (Unreadable, OSError):
            return Step('unreadable')
        if record is not None and record.stage == EXPIRED:
            return Step(EXPIRED, record)
        if reverified is not None and (record is None or canonical(_fields(record)) != reverified[0]):
            # The record verified outside the lock is gone or another now: nothing is created, applied, held,
            # reported or claimed on what was not verified. The next entry reads it anew.
            return Step('changed', record)
        if record is None:
            if _completions_left(place, candidate.digest):
                return Step('unreadable')  # a journal gone with its stages' outcomes still on disk: never respent
            if due is not None and look.wait_until is None:
                raise Refused('missing daily source wait')
            record = Record(route.program, candidate.version, candidate.digest, look.at.astimezone(UTC).isoformat())
            if due is not None:
                record.wait_until = due.isoformat()
                record.recovery_at = recovery
                record.identity = identity
            if bounded_recipients is not None:
                record.timing = dict(recipients=dict(bounded_recipients), delivery_at=None, completed_at=None, alarms={})
                if not _valid_timing(record):
                    raise Refused('a bounded rehearsal needs engineering and the captain')
            _write(place, record)
        if record.wait_until is not None or look.wait_until is not None:
            if (look.wait_until is None or record.wait_until != due.isoformat() or _moment(record.look_at) != look.at
                    or record.recovery_at != recovery or not _same(record.identity, identity)):
                return Step('mismatch', record)
        elif due is not None and record.stage not in TERMINAL:
            return Step('mismatch', record)  # no new daily spend or migration from a legacy clock
        if record.timing is not None or bounded_recipients is not None:
            if (record.timing is None or bounded_recipients is None
                    or record.timing['recipients'] != dict(bounded_recipients)
                    or _moment(record.look_at) != look.at or record.version != candidate.version
                    or record.identity is not None and not _same(record.identity, identity)):
                return Step('mismatch', record)
        try:
            seen = place.identity
            step = _claim(place, record, route, identity, now(), me, starts, entry, reverified, ceiling)
        except Unreadable:
            return Step('unreadable')  # a recorded outcome that is no legal transition: nothing written over it
    if step.action == REHEARSING:
        def run(cand, base):
            if record.timing is None:
                return rehearse(cand, base)
            if not _on_time(record, now()):
                raise Declined('the rehearsal deadline passed before work began')
            return rehearse(cand, base, lambda: _begin_delivery(runtime, record, seen, now))

        step = _run(runtime, route.program, step.record, REHEARSING,
                    lambda: _rehearsal_outcome(route, identity, run, candidate, baseline), seen, now=now)
    elif capped:
        pass  # under the ceiling a later stage is only returned: its work is never run from here
    elif step.action == COUNTING and route.ordinary:
        claim = claim_of(step.record, 'counted')
        step = _run(runtime, route.program, step.record, COUNTING,
                    lambda: _proof_outcome('counted', claim, None, proved.count, proved.verify_counted), seen)
    elif step.action == COUNTING:
        step = _run(runtime, route.program, step.record, COUNTING,
                    lambda: _counted_outcome(route, step.record, qualify), seen)
    elif step.action == CHECKING:
        claim, counted = claim_of(step.record, 'ordinary'), counted_of(step.record)
        step = _run(runtime, route.program, step.record, CHECKING,
                    lambda: _proof_outcome('ordinary', claim, counted, proved.check, proved.verify_ordinary), seen)
    if step.record is not None and step.record.stage == HELD and (
            not capped or (step.record.hold or {}).get('stage') in REHEARSAL_HOLDS):
        return _report(runtime, route.program, step.record, report, me, starts, now) or step
    return step


def _reverify(runtime, route, candidate, identity, proved) -> tuple[bytes, bool] | None:
    """Outside the lock: a qualified record's kept counted proof given to its verifier again, from snapshots the
    verifier cannot change. The record's canonical bytes come back with the verdict, so the claim under the lock is
    made only on the very record that was verified. None when there is nothing to reverify."""
    try:
        record = read(runtime, route.program, candidate.digest)
    except (Unreadable, OSError, Refused):
        return None
    if record is None or record.stage != QUALIFIED or not _same(record.identity, identity):
        return None
    seen = canonical(_fields(record))
    kept = record.counted_result
    try:
        said = proved.verify_counted(_snapshot(kept['claim']), _snapshot(kept['proof']))
    except Exception:
        return seen, False
    return seen, _same(said, counted_of(record))


def _marker_name(digest: str, stage: str) -> str:
    """A stage's claim marker: one per digest and stage, created exclusively before the stage's claim is written,
    and never removed by the chain. It stands for a spend started, whatever record stands beside it later."""
    return f'{digest}.{stage}.claim.json'


def _completed(place: Path, digest: str, stage: str) -> bool:
    """Whether this candidate's STAGE was ever claimed or has ever recorded an outcome, under any owner: a claim
    marker or a durable completion stands for a spend made, whatever record now stands beside it."""
    try:
        return any(name == _marker_name(digest, stage)
                   or name.startswith(f'{digest}.{stage}.') and name.endswith('.done.json')
                   for name in os.listdir(place))
    except OSError:
        return True


def _completions_left(place: Path, digest: str) -> bool:
    """Whether any stage of this candidate was claimed, or has recorded an outcome or a delivery: its record was
    written first."""
    try:
        return any(name.startswith(f'{digest}.') and name.endswith(('.done.json', '.claim.json'))
                   for name in os.listdir(place))
    except OSError:
        return True



def held_reason(reasons) -> str:
    """The hold's one line from a verdict's reasons, within REASON_CHARS: as many whole reasons as fit, then how many
    more there are. The complete list stays in the kept rehearsal."""
    reasons = list(reasons)
    for count in range(len(reasons), -1, -1):
        shown = '; '.join(reasons[:count])
        rest = len(reasons) - count
        line = shown if not rest else (f'{shown}; and {rest} more' if shown else f'{rest} reasons')
        if len(line) <= REASON_CHARS:
            return line
    return f'{len(reasons)} reasons'


def _hold(place: Path, record: Record, stage: str, reason: str) -> Record:
    record.stage, record.owner, record.hold = HELD, None, dict(stage=stage, reason=reason[:REASON_CHARS])
    _write(place, record)
    return record


def _claim(place, record, route, identity, at, me, starts, entry, reverified=None, ceiling=None) -> Step:
    """Under the lock: apply a recorded outcome, settle a stage left by its owner, answer a terminal record only for
    its exact identity, then claim the next stage, writing it durably before any spend. Under the rehearsal ceiling
    only the rehearsal is settled or claimed: a rehearsed record and every later stage are returned untouched."""
    if record.stage == EXPIRED:
        return Step(EXPIRED, record)
    if ceiling == REHEARSED and (record.stage not in (FOUND, REHEARSING, HELD)
                                 or record.stage == HELD and (record.hold or {}).get('stage') not in REHEARSAL_HOLDS):
        return Step(record.stage, record)  # rehearsed, or counted or ordinary work: not this entry's to touch
    if record.stage in RUNNING:
        if _reconcile(place, record):
            return _claim(place, record, route, identity, at, me, starts, entry, ceiling=ceiling)
        state = _owner_state(record.owner, me, starts)
        if state == 'alive':
            return Step('busy', record)
        # An owner records its outcome before it lets its token go: one seen ended may have recorded it just now.
        if _reconcile(place, record):
            return _claim(place, record, route, identity, at, me, starts, entry, ceiling=ceiling)
        if record.timing is not None and state == 'unknown':
            return Step('unknown', record)
        why = {'gone': 'its owner ended without recording an outcome'}.get(state, 'its owner cannot be read')
        return Step(HELD, _hold(place, record, record.stage, f'interrupted while {record.stage} ({why}); held for review'))
    if record.stage == HELD:
        return Step(HELD, record)
    if record.stage in (COUNTED, EVIDENCE_ONLY):
        # A terminal result answers only its own identity; any other gets no answer, and the result stays as it is.
        return Step(record.stage if _same(record.identity, identity) else 'mismatch', record)
    if record.version != identity['candidate']['version']:
        return Step(HELD, _hold(place, record, record.stage, 'the same digest names another version; held for review'))
    if record.stage in (REHEARSED, QUALIFIED) and not _same(record.identity, identity):
        return Step(HELD, _hold(place, record, record.stage, 'the route, baseline, code, contract, pool or staged '
                                                             'identity changed since the rehearsal; held for review'))
    if record.timing is not None and not _on_time(record, at):
        return Step(HELD, _hold(place, record, FOUND, 'the rehearsal clock is outside the original look window'))
    if record.wait_until is not None:
        if any(at < _moment(row['at']) for row in record.spend.values()):
            return Step(HELD, _hold(place, record, record.stage, 'the clock went back before a recorded claim'))
        if at < _moment(record.recovery_at or record.wait_until):
            return Step('waiting', record)
        if at > record.deadline('outer'):
            return Step(HELD, _hold(place, record, record.stage, 'two hours from the stage clock have passed'))
        limit = {FOUND: 'verified', REHEARSED: 'rehearsed', QUALIFIED: 'counted'}[record.stage]
        if at > record.deadline(limit) or (record.stage == FOUND and at == record.deadline(limit)):
            return Step(HELD, _hold(place, record, record.stage, 'the stage deadline after the source wait passed'))
    elif at > record.deadline('outer'):
        return Step(HELD, _hold(place, record, record.stage, 'two hours from the look have passed; held for review'))
    if record.stage == QUALIFIED:
        return _claim_ordinary(place, record, at, me, entry, reverified)
    if record.stage == FOUND:
        if 'rehearsal' in record.spend or _completed(place, record.digest, REHEARSING):
            return Step(HELD, _hold(place, record, FOUND, 'its one rehearsal was already spent'))
        record.stage, record.owner, record.identity = REHEARSING, _owned(me), identity
        record.spend['rehearsal'] = dict(at=at.astimezone(UTC).isoformat())
        return _claimed(place, record, REHEARSING)
    verdict = judge(route, record.rehearsal.get('evidence'), identity)
    if not verdict.eligible:
        return Step(HELD, _hold(place, record, REHEARSED, held_reason(verdict.reasons)))
    if 'counted' in record.spend or _completed(place, record.digest, COUNTING):
        # A record restored to before its counted claim never spends it again: its completion is on disk.
        return Step(HELD, _hold(place, record, REHEARSED, 'its one counted attempt was already spent'))
    if entry is None:
        raise Refused('a new counted claim needs an explicit daily or manual entry')
    record.stage, record.owner = COUNTING, _owned(me)
    record.spend['counted'] = dict(at=at.astimezone(UTC).isoformat(), day=_look_day(record), entry=entry,
                                   claim=record.owner['token'])
    return _claimed(place, record, COUNTING)


def _claim_ordinary(place, record, at, me, entry, reverified) -> Step:
    """Under the lock, from a qualified record: the ordinary check's own claim, never inferred from the counted one.
    It is made only on the very record whose counted proof was verified again outside the lock; a record that has
    changed since is left exactly as it is, and the next entry verifies it anew."""
    if reverified is None or reverified[0] != canonical(_fields(record)):
        return Step(QUALIFIED, record)
    if not reverified[1]:
        return Step(HELD, _hold(place, record, QUALIFIED, 'its counted proof no longer verifies; held for review'))
    if 'ordinary' in record.spend or _completed(place, record.digest, CHECKING):
        return Step(HELD, _hold(place, record, QUALIFIED, 'its one ordinary check was already spent'))
    if at < _moment(record.spend['counted']['at']):
        return Step(HELD, _hold(place, record, QUALIFIED, 'the clock went back before its counted claim; '
                                                          'held for review'))
    record.stage, record.owner = CHECKING, _owned(me)
    record.spend['ordinary'] = dict(at=at.astimezone(UTC).isoformat(), day=_look_day(record), entry=entry,
                                    claim=record.owner['token'])
    return _claimed(place, record, CHECKING)


def _claimed(place, record, stage) -> Step:
    """Mark the stage claimed, exclusively and durably, then write the claim: a record later restored, removed or
    replaced still finds the marker, and the stage is never spent twice."""
    try:
        try:
            _durable(place, _marker_name(record.digest, stage), dict(stage=stage, token=record.owner['token']),
                     exclusive=True)
        except FileExistsError:
            raise Unreadable('a claim marker already stands for this stage') from None
        _write(place, record)
    except BaseException:
        _release(record.owner['token'])
        raise
    return Step(stage, record)


def _look_day(record: Record) -> str:
    return datetime.fromisoformat(record.look_at).astimezone(UTC).date().isoformat()


def _completion_name(record: Record, stage: str, token: str) -> str:
    return f'{record.digest}.{stage}.{token}.done.json'


LEGAL = {REHEARSING: (REHEARSED, HELD), COUNTING: (COUNTED, EVIDENCE_ONLY, HELD)}
COMPLETION_KEYS = {REHEARSING: {'stage', 'rehearsal', 'hold'}, COUNTING: {'stage', 'outcome', 'hold'}}
# An ordinary route's two proved phases: each completes with its kept result, never a callback's word.
PROVED_LEGAL = {COUNTING: (QUALIFIED, HELD), CHECKING: (COUNTED, HELD)}
PROVED_FIELD = {COUNTING: 'counted_result', CHECKING: 'ordinary_result'}


def _reconcile(place: Path, record: Record) -> bool:
    """Under the lock: apply the running stage's own recorded outcome, once. True when the record moved on. An
    outcome that is not a legal transition of that stage, or that would leave an inconsistent record, makes the
    journal unreadable: nothing is written over it."""
    stage = record.stage
    name = _completion_name(record, stage, record.owner['token'])
    try:
        outcome = _read_json(place / name)
    except FileNotFoundError:
        return False
    completed = None
    if record.timing is not None and isinstance(outcome, dict) and outcome.get('stage') == REHEARSED:
        # The completion is decisive even if this reader is much later. Bind its time to this delivery.
        completed = outcome.pop('completed_at', None)
        if (not _canonical_utc(completed) or record.timing['delivery_at'] is None
                or outcome.pop('delivery_at', None) != record.timing['delivery_at']
                or not _on_time(record, _moment(completed))):
            raise Unreadable('the rehearsal lacks a timely completion')
    proved = _ordinary(record.identity) and stage in PROVED_LEGAL
    if (not isinstance(outcome, dict)
            or not (set(outcome) == {'stage', 'result'} | ({'hold'} if outcome.get('stage') == HELD else set())
                    if proved else set(outcome) <= COMPLETION_KEYS.get(stage, set()))
            or outcome.get('stage') not in (PROVED_LEGAL if proved else LEGAL).get(stage, ())
            or ('hold' in outcome) != (outcome['stage'] == HELD)
            or stage == REHEARSING and outcome['stage'] == REHEARSED and 'rehearsal' not in outcome
            or stage == COUNTING and not proved and 'outcome' not in outcome):
        raise Unreadable('a recorded outcome is not a legal transition')
    moved = Record(**{**record.__dict__, 'owner': None, 'stage': outcome['stage'],
                      'spend': dict(record.spend)})
    if record.timing is not None and moved.stage == REHEARSED:
        moved.timing = dict(record.timing, completed_at=completed)
    if 'rehearsal' in outcome:
        moved.rehearsal = outcome['rehearsal']
    if 'outcome' in outcome:
        moved.outcome = outcome['outcome']
    if proved:
        setattr(moved, PROVED_FIELD[stage], outcome['result'])
        if outcome['stage'] == COUNTED:
            moved.outcome = 'passed'
    if outcome['stage'] == HELD:
        hold = outcome['hold']
        if not isinstance(hold, dict) or set(hold) != {'stage', 'reason'} or hold['stage'] not in (stage, REHEARSED):
            raise Unreadable('a recorded hold is not a legal transition')
        moved.hold = dict(hold)
    _validate(dict(moved.__dict__), record.program, record.digest)  # raises Unreadable: nothing is written
    record.__dict__.update(moved.__dict__)
    try:
        _write(place, record)
    except Oversized:
        # Bounded routes keep every outcome inside the cap; should one still not fit, the stage is never stranded:
        # it holds, small, without the evidence that did not fit.
        record.rehearsal = None
        if record.timing is not None:
            record.timing['completed_at'] = None
        record.counted_result = record.ordinary_result = None
        record.outcome = None if _ordinary(record.identity) else record.outcome
        _hold(place, record, stage, 'its recorded outcome could not be kept; held for review')
    return True


def _rehearsal_outcome(route, identity, rehearse, candidate, baseline) -> dict:
    try:
        raw = rehearse(candidate, baseline)
    except Declined as declined:
        return dict(stage=HELD, hold=dict(stage=REHEARSING, reason=declined.reason))
    except Exception as error:
        return dict(stage=HELD, hold=dict(stage=REHEARSING, reason='the rehearsal did not finish; held for review'))
    try:
        kept = normalized(route, raw)
    except Exception:
        kept = None
    verdict = judge(route, kept, identity)
    rehearsal = dict(evidence=kept, complete=verdict.complete, eligible=verdict.eligible, reasons=list(verdict.reasons))
    if verdict.eligible:
        return dict(stage=REHEARSED, rehearsal=rehearsal)
    # The rehearsal ended and its report is kept: it holds where the counted step would have opened.
    return dict(stage=HELD, rehearsal=rehearsal, hold=dict(stage=REHEARSED, reason=held_reason(verdict.reasons)))


def _counted_outcome(route, record, qualify) -> dict:
    try:
        said = qualify(Artifact(record.version, record.digest), record.spend['counted']['day'])
    except Exception:
        said = 'error'
    outcome = said if isinstance(said, str) and said in OUTCOMES else 'unknown'  # never the callback's own text
    if outcome == 'passed' and route.counted:
        return dict(stage=COUNTED, outcome=outcome)
    if outcome in ('passed', EVIDENCE_ONLY):
        return dict(stage=EVIDENCE_ONLY, outcome=outcome)  # an evidence-only route or result never admits
    return dict(stage=HELD, outcome=outcome, hold=dict(stage=COUNTING, reason=f'counted attempt: {outcome}'))


def _proof_outcome(phase, claim, counted, produce, verify) -> dict:
    """One proved phase, outside the lock: its callable gives a proof, its verifier judges it, and the completion
    keeps the proof only when the verifier passed exactly this claim and this proof's canonical digest. The
    callable and the verifier each get snapshots of their own, so neither can change what the chain checks. A
    proof that is absent, not exact JSON or too large, and anything a verifier says other than a clean pass, keeps
    its word alone: no payload of a failure is kept."""
    stage = COUNTING if phase == 'counted' else CHECKING
    passed_stage = QUALIFIED if phase == 'counted' else COUNTED

    def held(word, why):
        return dict(stage=HELD, result=dict(outcome=word),
                    hold=dict(stage=stage, reason=f'{phase} proof {why}; held for review'))

    try:
        proof = produce(_snapshot(claim)) if counted is None else produce(_snapshot(claim), _snapshot(counted))
    except Exception:
        return held('incomplete', 'incomplete: its run did not finish')
    try:
        shape = _json_walk(proof, PROOF_BYTES) if type(proof) is dict else 'shape'
        if shape == 'size':
            return held('uncertain', f'uncertain: it is larger than {PROOF_BYTES} bytes')
        if shape != 'ok':
            return held('uncertain', 'uncertain: it is not plain JSON')
        raw = canonical(proof)
    except (TypeError, ValueError, RecursionError):
        return held('uncertain', 'uncertain: it is not plain JSON')
    if len(raw) > PROOF_BYTES:
        return held('uncertain', f'uncertain: it is larger than {PROOF_BYTES} bytes')
    kept, digest = json.loads(raw), hashlib.sha256(raw).hexdigest()
    try:
        args = (_snapshot(claim), json.loads(raw)) + (() if counted is None else (_snapshot(counted),))
        said = verify(*args)
    except Exception:
        return held('uncertain', 'uncertain: its verifier did not answer')
    if (type(said) is not dict or not _exact_json(said, ANSWER_BYTES) or set(said) != {'outcome', 'claim', 'sha256'}
            or said['outcome'] not in RESULTS):
        return held('uncertain', 'uncertain: its verifier gave no result')
    if said['outcome'] != 'passed':
        if said['claim'] is not None or said['sha256'] is not None:
            return held('uncertain', 'uncertain: its verifier gave no result')
        return held(said['outcome'], said['outcome'])
    if not _same(said['claim'], claim) or said['sha256'] != digest:
        return held('uncertain', 'uncertain: its verifier passed another claim or proof')
    return dict(stage=passed_stage, result=dict(outcome='passed', claim=_snapshot(claim), sha256=digest, proof=kept))


def _begin_delivery(runtime, record, seen, now):
    # Set the first send time under the same claim before the caller arms its one settlement timer.
    with _locked(runtime, record.program) as place:
        if place is None or place.identity != seen or _read(place, record.program, record.digest) != record:
            raise Declined('the rehearsal claim could not be confirmed for delivery')
        at = now()
        if record.timing['delivery_at'] is not None or not _on_time(record, at):
            raise Declined('the rehearsal deadline passed before delivery')
        record.timing['delivery_at'] = at.astimezone(UTC).isoformat()
        _write(place, record)
    return at, rehearsal_deadline(record)


def _run(runtime, program, record, stage, work, seen=None, *, now=None) -> Step:
    """Run a claimed stage outside the lock, record its outcome in its own completion file, then apply it if the
    lock comes within FINISH_SECONDS. Whatever fails, the token is released, so the next entry settles the stage.
    The outcome is written only into the folder SEEN under the claim's lock, checked by descriptor."""
    token = record.owner['token']
    place = folder(runtime, program)
    try:
        outcome = work()
        if record.timing is not None and outcome['stage'] == REHEARSED:
            # Check after the whole callback (including teardown, delivery and any final validation).
            at = now()
            if record.timing['delivery_at'] is None or not _on_time(record, at):
                outcome = dict(stage=HELD, hold=dict(stage=stage, reason='the rehearsal missed its deadline'))
            else:
                outcome.update(delivery_at=record.timing['delivery_at'], completed_at=at.astimezone(UTC).isoformat())
        name = _completion_name(record, stage, token)
        try:
            _durable(place, name, outcome, exclusive=True, expected=seen)
        except Oversized:
            small = dict(stage=HELD, hold=dict(stage=stage, reason='its outcome was too large to keep'))
            if stage == REHEARSING:
                pass
            elif 'result' in outcome:
                small['result'] = dict(outcome='uncertain')
            else:
                small['outcome'] = 'unknown'
            _durable(place, name, small, exclusive=True, expected=seen)
    except OSError:
        _release(token)
        return Step('pending', record)  # nothing recorded: the next entry finds the token ended and holds
    finally:
        _release(token)
    with _locked(runtime, program, wait=FINISH_SECONDS) as held:
        if held is None:
            return Step('pending', record)  # recorded; the next entry under the lock applies it
        try:
            saved = _read(held, program, record.digest)
        except (Unreadable, OSError):
            return Step('unreadable')
        if saved is not None and saved.stage == stage and saved.owner and saved.owner.get('token') == token:
            try:
                _reconcile(held, saved)
            except Unreadable:
                return Step('unreadable')
        return Step(saved.stage if saved is not None else 'unreadable', saved)


# ---- reporting ----------------------------------------------------------------------------------------------------

def delivery_key(record: Record) -> str:
    """Derived from the hold alone: the same hold is always the same delivery, whoever sends it and however often."""
    hold = record.hold or {}
    text = json.dumps([record.program, record.digest, hold.get('stage'), hold.get('reason')], separators=(',', ':'))
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _delivered_name(record: Record, key: str) -> str:
    return f'{record.digest}.report.{key}.done.json'


def _delivered(place: Path, record: Record, key: str) -> bool:
    """A valid delivery marker for exactly KEY. Any other file there is no proof of delivery."""
    try:
        marker = _read_json(place / _delivered_name(record, key))
    except FileNotFoundError:
        return False
    except Unreadable:
        return False
    if record.timing is None:
        return marker == dict(key=key)
    intent = record.report
    return (intent is not None and intent['state'] == 'dispatching' and isinstance(marker, dict)
            and set(marker) == {'key', 'token', 'completed_at'} and marker['key'] == key
            and marker['token'] == intent['owner']['token'] and _canonical_utc(marker['completed_at'])
            and _on_time(record, _moment(marker['completed_at'])))


def _report(runtime, program, record, report, me, starts, now, *, existing_only=False) -> Step | None:
    """Deliver a hold once under a durable intent. Overlapping entries never dispatch together; a delivery known to
    have failed, or whose dispatcher ended without a marker, is sent again with the same key; one whose exact-key
    marker stands is never sent again."""
    with _locked(runtime, program, create=not existing_only) as place:
        if place is None:
            return Step('busy' if existing_only else HELD, record)
        try:
            saved = _read(place, program, record.digest)
        except (Unreadable, OSError):
            return Step('unreadable')
        if saved is None or saved.stage != HELD:
            return None
        if (record.timing is not None or saved.timing is not None) and saved != record:
            return Step('changed', saved)
        seen = place.identity
        key = delivery_key(saved)
        intent = saved.report if saved.report is not None and saved.report['key'] == key else None
        attempts = intent['attempts'] if intent is not None else 0

        def settle_delivered():
            saved.report = dict(key=key, state='delivered', attempts=max(attempts, 1))
            _write(place, saved)
            return Step(HELD, saved)

        if intent is not None and intent['state'] == 'delivered':
            return Step(HELD, saved)
        if _delivered(place, saved, key):
            return settle_delivered()
        if intent is not None and intent['state'] == 'dispatching':
            state = _owner_state(intent['owner'], me, starts)
            if state == 'alive' or saved.timing is not None and state == 'unknown':
                return Step('busy' if state == 'alive' else 'unknown', saved)
            if _delivered(place, saved, key):  # its dispatcher may have marked the delivery just before it ended
                return settle_delivered()
        if saved.timing is not None:
            at = now()
            if saved.timing['alarms'] or not _on_time(saved, at):
                return Step(HELD, saved)  # status retains the keyed hold, never start a late send
            if saved.timing['delivery_at'] is None:
                saved.timing['delivery_at'] = at.astimezone(UTC).isoformat()
        owner = _owned(me)
        saved.report = dict(key=key, state='dispatching', owner=owner, attempts=attempts + 1)
        try:
            _write(place, saved)
        except BaseException:
            _release(owner['token'])
            raise
    try:
        try:
            delivered = report(saved, key) is True
            marker = dict(key=key)
            if delivered and saved.timing is not None:
                at = now()
                delivered = _on_time(saved, at)
                if delivered:
                    marker.update(token=owner['token'], completed_at=at.astimezone(UTC).isoformat())
        except Exception:
            delivered = False
        if delivered:
            try:
                _durable(place, _delivered_name(saved, key), marker, exclusive=True, expected=seen)
            except FileExistsError:
                if saved.timing is not None and not _delivered(place, saved, key):
                    return Step('unreadable')
            except OSError:
                return Step('pending', saved)  # delivered, unrecorded: the same key makes a resend harmless
        with _locked(runtime, program, wait=FINISH_SECONDS, create=not existing_only) as held:
            if held is None:
                return Step('reported' if delivered else HELD, saved)  # the marker, or the ended token, settles it
            try:
                current = _read(held, program, saved.digest)
            except (Unreadable, OSError):
                return Step('unreadable')
            if existing_only and current != saved:
                return Step('changed', current)
            if (current is not None and current.report is not None and current.report['key'] == key
                    and current.report['state'] == 'dispatching' and current.report['owner']['token'] == owner['token']):
                current.report = dict(key=key, state='delivered' if delivered else 'failed',
                                      attempts=current.report['attempts'])
                _write(held, current)
                saved = current
    finally:
        _release(owner['token'])
    return Step('reported' if delivered else HELD, saved)


# ---- bounded rehearsal owners ---------------------------------------------------------------------------------------


def _check_owner(place, record, now, me, starts) -> Step:
    """Read a bounded claim under the journal lock. Never dispatch, release or replace an owner here."""
    if record.stage == EXPIRED:
        return Step(EXPIRED, record)
    if record.stage == REHEARSING:
        stage, owner = REHEARSING, record.owner

        def completed():
            return _reconcile(place, record)

    elif (record.report or {}).get('state') == 'dispatching':
        stage, owner = 'dispatching', record.report['owner']

        def completed():
            if not _delivered(place, record, record.report['key']):
                return False
            record.report = dict(key=record.report['key'], state='delivered', attempts=record.report['attempts'])
            _write(place, record)
            return True
    else:
        return Step(record.stage, record)

    if completed():
        return Step(record.stage, record)
    state = _owner_state(owner, me, starts)
    try:
        at = now()
    except Exception:
        at = None
    if completed():  # a completion can appear without this lock, even during the owner read
        return Step(record.stage, record)
    if state != 'alive':
        return Step(state, record)
    start = record.timing['delivery_at'] or record.spend['rehearsal']['at']
    if not isinstance(at, datetime) or at.tzinfo is None or at < _moment(start):
        return Step('clock-unknown', record)
    if at > rehearsal_deadline(record) + timedelta(seconds=FINISH_SECONDS):
        # Retain the obligation even if this owner exits during a cut between the two recipients.
        alarms = record.timing['alarms']
        if alarms.get(stage) != owner['token']:
            alarms[stage] = owner['token']
            _write(place, record)
        return Step('overdue', record)
    return Step('busy', record)


def check_owners(runtime, program, *, recipients, now, owner, starts) -> list[Step]:
    """One pass at entry, including other digests of this program. No lock held while sending alarms."""
    if not isinstance(program, str) or not NAME.fullmatch(program):
        raise Refused('invalid program name')
    steps = []
    with _locked(runtime, program) as place:
        if place is None:
            return [Step('lock-busy')]
        for name in sorted(os.listdir(place)):
            if not name.endswith('.json') or not DIGEST.fullmatch(name[:-5]):
                continue
            try:
                record = _read(place, program, name[:-5])
                if record is None or record.stage == EXPIRED or record.timing is None:
                    continue
                if record.timing['recipients'] != dict(recipients):
                    steps.append(Step('mismatch', record))
                else:
                    steps.append(_check_owner(place, record, now, owner, starts))
            except (OSError, Unreadable, OverflowError, TypeError, ValueError):
                steps.append(Step('unreadable'))
    return steps


# ---- the reading --------------------------------------------------------------------------------------------------

def _expiry_line(record):
    reason = 'expired: report not delivered' if record.closure['prior'] == HELD else 'expired: not started'
    return (f"{record.program} {record.version} {reason} "
            f"(superseded by {record.closure['version']} at {record.closure['at']})")


def expiry_lines(runtime, *, day=None):
    """For the full status table or the civil date covered by an existing daily report."""
    lines = []
    for program in EXPIRING_REHEARSALS:
        try:
            lines.extend(_expiry_line(row) for row in records(runtime, program)
                         if row.stage == EXPIRED and (day is None or
                             _moment(row.closure['at']).astimezone(day.tzinfo).date() == day.date()))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            lines.append(f'{program} release chain unreadable')
    return lines


def status(runtime: Path, program: str, *, now=None) -> list[str]:
    """One line for each candidate that holds or has passed its stage's deadline. A journal that cannot be read
    says so; it is never read as empty."""
    try:
        at = (now or (lambda: datetime.now(UTC)))()
        found = records(runtime, program)
        lines = []
        for record in found:
            if record.stage == EXPIRED:
                lines.append(_expiry_line(record))
                continue
            if record.stage == HELD:
                pending = ''
                if record.timing is not None and (record.report or {}).get('state') != 'delivered':
                    pending = f' (delivery {delivery_key(record)} outstanding)'
                lines.append(f'{program} {record.version} held at {record.hold["stage"]} ({record.hold["reason"]}){pending}')
                continue
            target = {FOUND: 'rehearsed', REHEARSING: 'rehearsed', REHEARSED: 'counted', COUNTING: 'counted',
                      QUALIFIED: 'checked', CHECKING: 'checked'}.get(record.stage)
            if target is not None and at > record.deadline(target):
                late = 'stalled' if at > record.deadline('outer') else 'late'
                wait = f', waited until {record.wait_until}' if record.wait_until else ''
                if record.recovery_at:
                    wait += f', recovered at {record.recovery_at}'
                lines.append(f'{program} {record.version} {late} at {record.stage} (look {record.look_at}{wait})')
        return lines
    except (OSError, ValueError, TypeError, KeyError):
        return [f'{program} release chain unreadable']
