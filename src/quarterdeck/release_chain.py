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
attempt takes its day, and every deadline counts from it. A stage's owner records its outcome in a completion file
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
from dataclasses import dataclass, field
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
FINISH_SECONDS = 2.0  # how long an owner tries to apply its own outcome before leaving it to the next entry

# Minutes from the look. The hour is the target; two hours bound every test.
DEADLINES = {'verified': 10, 'rehearsed': 30, 'counted': 50, 'published': 60, 'outer': 120}

FOUND, REHEARSING, REHEARSED, COUNTING = 'found', 'rehearsing', 'rehearsed', 'counting'
COUNTED, EVIDENCE_ONLY, HELD = 'counted', 'evidence-only', 'held'
RUNNING = (REHEARSING, COUNTING)
TERMINAL = (COUNTED, EVIDENCE_ONLY, HELD)
STAGES = (FOUND, REHEARSING, REHEARSED, COUNTING, *TERMINAL)
REPORT_STATES = ('dispatching', 'failed', 'delivered')

_ACTIVE: set[str] = set()  # the owner tokens of stages and reports this process is running now
_ACTIVE_LOCK = threading.Lock()


class Refused(ValueError):
    """An entry the chain cannot take: an invalid route, candidate, code or look. Nothing was written."""


class Unreadable(ValueError):
    """A journal record that is not one the chain wrote: it is reported, never repaired or overwritten."""


class Oversized(ValueError):
    pass


@dataclass(frozen=True)
class Route:
    """One program's fixed path: the exact case list its rehearsal runs, the cases whose failure holds the spend,
    its contract, and whether its counted step can admit at all (an evidence-only route never does)."""

    program: str
    name: str
    cases: tuple[str, ...]
    required: frozenset[str]
    contract: str
    counted: bool

    def __post_init__(self):
        if (not NAME.fullmatch(str(self.program)) or not NAME.fullmatch(str(self.name)) or not self.cases
                or not isinstance(self.cases, tuple) or len(self.cases) > MAX_CASES
                or len(set(self.cases)) != len(self.cases)
                or not all(NAME.fullmatch(str(case)) for case in self.cases)
                or not set(self.required) <= set(self.cases) or not isinstance(self.contract, str)
                or not VERSION.fullmatch(self.contract) or type(self.counted) is not bool):
            raise Refused('invalid release route')
        object.__setattr__(self, 'required', frozenset(self.required))


@dataclass(frozen=True)
class Artifact:
    version: str
    digest: str

    def __post_init__(self):
        if not VERSION.fullmatch(str(self.version)) or not DIGEST.fullmatch(str(self.digest)):
            raise Refused('invalid release artifact')


@dataclass(frozen=True)
class Look:
    """The daily look that found the candidate, by its aware time. The counted attempt takes its UTC day."""

    at: datetime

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

    def deadline(self, name: str) -> datetime:
        return datetime.fromisoformat(self.look_at) + timedelta(minutes=DEADLINES[name])


def identity_of(route: Route, *, candidate: Artifact, baseline: Artifact, code: dict) -> dict:
    """Everything a result stands for: never only the digest."""
    return dict(route=route.name, counted=route.counted, cases=list(route.cases), required=sorted(route.required),
                contract=route.contract, candidate=dict(version=candidate.version, digest=candidate.digest),
                baseline=dict(version=baseline.version, digest=baseline.digest),
                code=dict(commit=code['commit'], tree=code['tree']))


def _valid_code(code) -> bool:
    return (isinstance(code, dict) and set(code) == {'commit', 'tree'}
            and all(isinstance(value, str) and OBJECT.fullmatch(value) for value in code.values()))


def _valid_identity(value, program_digest: str) -> bool:
    try:
        return (set(value) == {'route', 'counted', 'cases', 'required', 'contract', 'candidate', 'baseline', 'code'}
                and NAME.fullmatch(value['route']) and type(value['counted']) is bool
                and isinstance(value['cases'], list) and value['cases'] and all(NAME.fullmatch(c) for c in value['cases'])
                and isinstance(value['required'], list) and set(value['required']) <= set(value['cases'])
                and VERSION.fullmatch(value['contract']) and _valid_code(value['code'])
                and all(set(value[side]) == {'version', 'digest'} and VERSION.fullmatch(value[side]['version'])
                        and DIGEST.fullmatch(value[side]['digest']) for side in ('candidate', 'baseline'))
                and value['candidate']['digest'] == program_digest) is True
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
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError('release chain folder ownership or mode is wrong')


def folder(runtime: Path, program: str) -> Path:
    if not NAME.fullmatch(str(program)):
        raise Refused('invalid program name')
    return Path(runtime) / FOLDER / program


@contextmanager
def _locked(runtime: Path, program: str, *, wait: float = 0.0):
    """The program's journal lock, tried until WAIT seconds pass: None when another entry holds it."""
    base = Path(runtime) / FOLDER
    _private_directory(base)
    _private_directory(base / program)
    fd = os.open(base / f'{program}.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield None
                    return
                time.sleep(0.02)
        yield base / program
    finally:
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


def _durable(place: Path, name: str, value: dict, *, exclusive: bool = False) -> None:
    """Write one small file whole and durably: content, entry and rename. Oversized or unserializable values raise
    before anything is replaced."""
    try:
        raw = (json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')) + '\n').encode('ascii')
    except (TypeError, ValueError) as error:
        raise Oversized('release chain value is not serializable') from error
    if len(raw) > RECORD_BYTES:
        raise Oversized('release chain value oversized')
    temporary = place / f'.{name}.{secrets.token_hex(4)}.tmp'
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            os.link(temporary, place / name)  # an existing file stands: the first outcome recorded is the one
            temporary.unlink()
        else:
            temporary.replace(place / name)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    _fsync_directory(place)


EVIDENCE_KEYS = {'cases', 'case_list', 'teardown', 'fence_unchanged', 'delivered', 'held', 'candidate', 'baseline',
                 'code', 'contract'}
# The counted step's outcome as the journal keeps it: a fixed word, never a callback's text.
OUTCOMES = ('passed', 'evidence-only', 'held', 'busy', 'deferred', 'unresolved', 'error', 'unknown')
SETTLED = (REHEARSED, COUNTING, COUNTED, EVIDENCE_ONLY)  # stages that stand on an eligible rehearsal


def _aware(value) -> bool:
    try:
        return isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _route_of(program: str, identity: dict) -> Route:
    return Route(program, identity['route'], tuple(identity['cases']), frozenset(identity['required']),
                 identity['contract'], identity['counted'])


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


def _valid_spend(record: Record) -> bool:
    spend = record.spend
    if not isinstance(spend, dict) or not set(spend) <= {'rehearsal', 'counted'}:
        return False
    if 'rehearsal' in spend and not (isinstance(spend['rehearsal'], dict) and set(spend['rehearsal']) == {'at'}
                                     and _aware(spend['rehearsal']['at'])):
        return False
    if 'counted' in spend and not (isinstance(spend['counted'], dict) and set(spend['counted']) == {'at', 'day'}
                                   and _aware(spend['counted']['at']) and spend['counted']['day'] == _look_day(record)
                                   and 'rehearsal' in spend):
        return False
    needs = {FOUND: (), REHEARSING: ('rehearsal',), REHEARSED: ('rehearsal',), COUNTING: ('rehearsal', 'counted'),
             COUNTED: ('rehearsal', 'counted'), EVIDENCE_ONLY: ('rehearsal', 'counted'), HELD: ()}[record.stage]
    exact = record.stage in (FOUND, REHEARSING, REHEARSED)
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


def _validate(raw, program: str, digest: str) -> Record:
    """A record exactly as the chain writes it, or Unreadable: never repaired, overwritten or spent on."""
    try:
        record = Record(**raw)
    except TypeError as error:
        raise Unreadable('release chain record has unknown or missing fields') from error
    try:
        ok = (record.program == program and record.digest == digest and isinstance(record.version, str)
              and bool(VERSION.fullmatch(record.version)) and _aware(record.look_at) and record.stage in STAGES
              and (record.owner is not None) == (record.stage in RUNNING)
              and (record.owner is None or _valid_owner(record.owner))
              and (record.identity is None or _valid_identity(record.identity, digest))
              and (record.identity is not None or record.stage in (FOUND, HELD))
              and (record.identity is None or record.identity['candidate']['version'] == record.version)
              and _valid_spend(record)
              and (record.rehearsal is None or _valid_rehearsal(record.rehearsal, program, record.identity,
                                                                settled=record.stage in SETTLED))
              and (record.rehearsal is not None or record.stage not in SETTLED)
              and (record.outcome is None or record.outcome in OUTCOMES)
              and (record.outcome is not None or record.stage not in (COUNTED, EVIDENCE_ONLY))
              and (record.outcome is None or record.stage in (COUNTED, EVIDENCE_ONLY, HELD))
              and (record.stage != COUNTED or record.outcome == 'passed' and record.identity['counted'] is True)
              and (record.stage != EVIDENCE_ONLY or record.outcome == 'evidence-only'
                   or record.outcome == 'passed' and record.identity['counted'] is False)
              and ((record.stage == HELD) == (record.hold is not None))
              and (record.hold is None or isinstance(record.hold, dict) and set(record.hold) == {'stage', 'reason'}
                   and record.hold['stage'] in STAGES and isinstance(record.hold['reason'], str)
                   and len(record.hold['reason']) <= REASON_CHARS)
              and _valid_report(record))
    except (TypeError, KeyError, AttributeError, ValueError):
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


def _write(place: Path, record: Record) -> None:
    _durable(place, f'{record.digest}.json', dict(record.__dict__))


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


def advance(runtime: Path, route: Route, *, candidate: Artifact, baseline: Artifact, code: dict, look: Look,
            rehearse, qualify, report, now=None, owner: Owner | None = None, starts=process_start) -> Step:
    """Take the candidate one step along its chain, at most one spend per call.

    ``rehearse(candidate, baseline)`` returns the rehearsal's report (a dict, see ``normalized``). ``qualify(candidate,
    day)`` runs the one counted attempt and returns its outcome: 'passed', 'evidence-only' or anything else, a hold.
    ``report(record, key)`` delivers a hold to its readers, idempotently by KEY, and returns True once delivered.
    All three are called without the lock. ``now`` is a callable returning an aware time.
    """
    if not isinstance(route, Route) or not isinstance(look, Look):
        raise Refused('invalid release route or look')
    if not isinstance(candidate, Artifact) or not isinstance(baseline, Artifact) or candidate.digest == baseline.digest:
        raise Refused('a candidate must be a different artifact from its baseline')
    if not _valid_code(code):
        raise Refused('code is named by its commit and tree')
    now = now or (lambda: datetime.now(UTC))
    me = owner or current_owner()
    identity = identity_of(route, candidate=candidate, baseline=baseline, code=code)

    with _locked(runtime, route.program) as place:
        if place is None:
            return Step('busy')
        try:
            record = _read(place, route.program, candidate.digest)
        except (Unreadable, OSError):
            return Step('unreadable')
        if record is None:
            record = Record(route.program, candidate.version, candidate.digest, look.at.astimezone(UTC).isoformat())
            _write(place, record)
        try:
            step = _claim(place, record, route, identity, now(), me, starts)
        except Unreadable:
            return Step('unreadable')  # a recorded outcome that is no legal transition: nothing written over it
    if step.action == REHEARSING:
        step = _run(runtime, route.program, step.record, REHEARSING,
                    lambda: _rehearsal_outcome(route, identity, rehearse, candidate, baseline))
    elif step.action == COUNTING:
        step = _run(runtime, route.program, step.record, COUNTING,
                    lambda: _counted_outcome(route, step.record, qualify))
    if step.record is not None and step.record.stage == HELD:
        return _report(runtime, route.program, step.record, report, me, starts) or step
    return step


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


def _claim(place, record, route, identity, at, me, starts) -> Step:
    """Under the lock: apply a recorded outcome, settle a stage left by its owner, answer a terminal record only for
    its exact identity, then claim the next stage, writing it durably before any spend."""
    if record.stage in RUNNING:
        if _reconcile(place, record):
            return _claim(place, record, route, identity, at, me, starts)
        state = _owner_state(record.owner, me, starts)
        if state == 'alive':
            return Step('busy', record)
        # An owner records its outcome before it lets its token go: one seen ended may have recorded it just now.
        if _reconcile(place, record):
            return _claim(place, record, route, identity, at, me, starts)
        why = {'gone': 'its owner ended without recording an outcome'}.get(state, 'its owner cannot be read')
        return Step(HELD, _hold(place, record, record.stage, f'interrupted while {record.stage} ({why}); held for review'))
    if record.stage == HELD:
        return Step(HELD, record)
    if record.stage in (COUNTED, EVIDENCE_ONLY):
        # A terminal result answers only its own identity; any other gets no answer, and the result stays as it is.
        return Step(record.stage if record.identity == identity else 'mismatch', record)
    if record.version != identity['candidate']['version']:
        return Step(HELD, _hold(place, record, record.stage, 'the same digest names another version; held for review'))
    if record.stage == REHEARSED and record.identity != identity:
        return Step(HELD, _hold(place, record, REHEARSED, 'the route, baseline, code or contract changed since the '
                                                          'rehearsal; held for review'))
    if at > record.deadline('outer'):
        return Step(HELD, _hold(place, record, record.stage, 'two hours from the look have passed; held for review'))
    if record.stage == FOUND:
        if 'rehearsal' in record.spend:
            return Step(HELD, _hold(place, record, FOUND, 'its one rehearsal was already spent'))
        record.stage, record.owner, record.identity = REHEARSING, _owned(me), identity
        record.spend['rehearsal'] = dict(at=at.astimezone(UTC).isoformat())
        return _claimed(place, record, REHEARSING)
    verdict = judge(route, record.rehearsal.get('evidence'), identity)
    if not verdict.eligible:
        return Step(HELD, _hold(place, record, REHEARSED, held_reason(verdict.reasons)))
    if 'counted' in record.spend:
        return Step(HELD, _hold(place, record, REHEARSED, 'its one counted attempt was already spent'))
    record.stage, record.owner = COUNTING, _owned(me)
    record.spend['counted'] = dict(at=at.astimezone(UTC).isoformat(), day=_look_day(record))
    return _claimed(place, record, COUNTING)


def _claimed(place, record, stage) -> Step:
    try:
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
    if (not isinstance(outcome, dict) or not set(outcome) <= COMPLETION_KEYS[stage]
            or outcome.get('stage') not in LEGAL[stage]
            or ('hold' in outcome) != (outcome['stage'] == HELD)
            or stage == REHEARSING and outcome['stage'] == REHEARSED and 'rehearsal' not in outcome
            or stage == COUNTING and 'outcome' not in outcome):
        raise Unreadable('a recorded outcome is not a legal transition')
    moved = Record(**{**record.__dict__, 'owner': None, 'stage': outcome['stage'],
                      'spend': dict(record.spend)})
    if 'rehearsal' in outcome:
        moved.rehearsal = outcome['rehearsal']
    if 'outcome' in outcome:
        moved.outcome = outcome['outcome']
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
        _hold(place, record, stage, 'its recorded outcome could not be kept; held for review')
    return True


def _rehearsal_outcome(route, identity, rehearse, candidate, baseline) -> dict:
    try:
        raw = rehearse(candidate, baseline)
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


def _run(runtime, program, record, stage, work) -> Step:
    """Run a claimed stage outside the lock, record its outcome in its own completion file, then apply it if the
    lock comes within FINISH_SECONDS. Whatever fails, the token is released, so the next entry settles the stage."""
    token = record.owner['token']
    place = folder(runtime, program)
    try:
        outcome = work()
        name = _completion_name(record, stage, token)
        try:
            _durable(place, name, outcome, exclusive=True)
        except Oversized:
            small = dict(stage=HELD, hold=dict(stage=stage, reason='its outcome was too large to keep'))
            _durable(place, name, small if stage == REHEARSING else dict(small, outcome='unknown'), exclusive=True)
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
    return marker == dict(key=key)


def _report(runtime, program, record, report, me, starts) -> Step | None:
    """Deliver a hold once under a durable intent. Overlapping entries never dispatch together; a delivery known to
    have failed, or whose dispatcher ended without a marker, is sent again with the same key; one whose exact-key
    marker stands is never sent again."""
    with _locked(runtime, program) as place:
        if place is None:
            return Step(HELD, record)
        try:
            saved = _read(place, program, record.digest)
        except (Unreadable, OSError):
            return Step('unreadable')
        if saved is None or saved.stage != HELD:
            return None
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
            if _owner_state(intent['owner'], me, starts) == 'alive':
                return Step('busy', saved)
            if _delivered(place, saved, key):  # its dispatcher may have marked the delivery just before it ended
                return settle_delivered()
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
        except Exception:
            delivered = False
        if delivered:
            try:
                _durable(place, _delivered_name(saved, key), dict(key=key), exclusive=True)
            except FileExistsError:
                pass
            except OSError:
                return Step('pending', saved)  # delivered, unrecorded: the same key makes a resend harmless
        with _locked(runtime, program, wait=FINISH_SECONDS) as held:
            if held is None:
                return Step('reported' if delivered else HELD, saved)  # the marker, or the ended token, settles it
            try:
                current = _read(held, program, saved.digest)
            except (Unreadable, OSError):
                return Step('unreadable')
            if (current is not None and current.report is not None and current.report['key'] == key
                    and current.report['state'] == 'dispatching' and current.report['owner']['token'] == owner['token']):
                current.report = dict(key=key, state='delivered' if delivered else 'failed',
                                      attempts=current.report['attempts'])
                _write(held, current)
                saved = current
    finally:
        _release(owner['token'])
    return Step('reported' if delivered else HELD, saved)


# ---- the reading --------------------------------------------------------------------------------------------------

def status(runtime: Path, program: str, *, now=None) -> list[str]:
    """One line for each candidate that holds or has passed its stage's deadline. A journal that cannot be read
    says so; it is never read as empty."""
    try:
        at = (now or (lambda: datetime.now(UTC)))()
        found = records(runtime, program)
        lines = []
        for record in found:
            if record.stage == HELD:
                lines.append(f'{program} {record.version} held at {record.hold["stage"]} ({record.hold["reason"]})')
                continue
            target = {FOUND: 'rehearsed', REHEARSING: 'rehearsed', REHEARSED: 'counted', COUNTING: 'counted'}.get(record.stage)
            if target is not None and at > record.deadline(target):
                late = 'stalled' if at > record.deadline('outer') else 'late'
                lines.append(f'{program} {record.version} {late} at {record.stage} (look {record.look_at})')
        return lines
    except (OSError, ValueError, TypeError, KeyError):
        return [f'{program} release chain unreadable']
