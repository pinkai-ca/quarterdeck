"""Pure verification of supplied Codex phase evidence. No caller or spending path.

The chain owns reservations, rehearsal eligibility and recovery. Its caller must
supply independent observations from the disposable run and the origin. Never
fill gaps in those observations from the expected claim.
"""

from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
import hashlib
import json
import re
from typing import get_args

from .. import check_outcome, release_discovery, release_qualification as qualification
from . import codex_cases, codex_release


PROOF_BYTES = 12 * 1024


def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')


def _hash(data):
    return hashlib.sha256(_canonical(data)).hexdigest()


def _campaign(state, admitted, release, day):
    """The admission receipt alone has neither the claimed day nor the teardown state."""
    names = codex_cases.CASES
    if type(state) is not qualification.State or type(admitted) is not dict:
        return False
    # Discovered campaigns are unscoped. The actual subscription must be proved
    # independently by the run. A reviewed receipt needs its own matching state.
    qualification._checked_state(state, release, names, release.contract, None)
    receipt = qualification._passing(state, names)
    return (state.used_date == day and state.failures == 0 and state.reason is None
            and receipt is not None and admitted == receipt and _hash(admitted) == _hash(receipt))


def _full_check(history, version, checked):
    """Only the ordinary copy's latest definitive pass and its own new tested mark."""
    data = check_outcome._data(history, 'codex')
    event = data['latest_attempt']
    if event != data['definitive'] or event['outcome'] != 'passed' or event['version'] != version:
        return False
    at = datetime.fromisoformat(checked)
    return at.utcoffset() is not None and at <= datetime.fromisoformat(event['at'])


@dataclass(frozen=True)
class Staged:
    """Identity from the verified origin receipt, including its relative entry point."""
    version: str
    digest: str
    target: str
    path: str
    release_identity: str


@dataclass(frozen=True)
class Claim:
    phase: str
    token: str
    day: str
    pool: str
    contract: str
    commit: str
    tree: str
    candidate: Staged


@dataclass(frozen=True)
class Cleanup:
    token: str
    exit_code: int
    skipped: bool
    retained: bool
    removed: bool
    notice: bool


@dataclass(frozen=True)
class Run:
    claim: Claim
    before: Staged
    after: Staged
    # Observed in the disposable copy. Paths are relative to each ship's root.
    path: str
    digest: str
    version: str
    pool_route: dict
    cleanup: Cleanup


@dataclass(frozen=True)
class Counted:
    run: Run
    state: qualification.State
    admitted: dict


@dataclass(frozen=True)
class Ordinary:
    run: Run
    counted_sha256: str
    minimal: bool
    previous_sequence: int
    history: dict
    mark_absent_before: bool
    tested_path: str
    tested_digest: str
    tested_version: str
    checked: str


@dataclass(frozen=True)
class Result:
    outcome: str
    claim: Claim | None = None
    sha256: str | None = None


INCOMPLETE = Result('incomplete')
UNCERTAIN = Result('uncertain')
_INVALID = (AttributeError, LookupError, TypeError, ValueError, OverflowError, RecursionError, qualification.Held)


def _valid(claim, phase):
    if type(claim) is not Claim or type(claim.candidate) is not Staged:
        return False
    s = claim.candidate
    bundle = codex_release.bundle_name(s.version, s.target, s.digest)
    return (claim.phase == phase and re.fullmatch('[0-9a-f]{32}', claim.token)
            and release_discovery.used_day(claim.day) is not None
            and qualification.LABEL.fullmatch(claim.pool)
            and all(re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', value) for value in (claim.commit, claim.tree))
            and all(qualification.SHA256.fullmatch(value)
                    for value in (claim.contract, s.digest, s.release_identity))
            and codex_release.VERSION.fullmatch(s.version) and s.target in codex_release.TARGETS.values()
            and s.path == f'runtime/programs/{bundle}/{codex_release.ENTRY}')


def _matches(claim, run):
    if type(run) is not Run:
        return False
    s = claim.candidate
    cleanup = run.cleanup
    route = dict(name=claim.pool, kind='subscription', paid_by_key=False,
                 route=dict(provider='openai', address='default'))
    return (run.claim == claim and run.before == s == run.after
            and (run.path, run.digest, run.version) == (s.path, s.digest, s.version)
            and run.pool_route == route and run.pool_route['paid_by_key'] is False
            and type(cleanup) is Cleanup and cleanup.token == claim.token
            and type(cleanup.exit_code) is int and cleanup.exit_code == 0
            and cleanup.skipped is False and cleanup.retained is False
            and cleanup.removed is True and cleanup.notice is False)


def verify_counted(claim: Claim, proof: Counted) -> Result:
    """Check the single counted qualification, including reviewed history."""
    if claim is None or proof is None:
        return INCOMPLETE
    try:
        if type(proof) is not Counted or not _valid(claim, 'counted'):
            return UNCERTAIN
        if proof.run is None:
            return INCOMPLETE
        if not _matches(claim, proof.run):
            return UNCERTAIN
        if proof.state is None or proof.admitted is None:
            return INCOMPLETE
        row = asdict(claim.candidate)
        row['bundle_digest'] = row.pop('digest')
        release = codex_release.release(row, claim.contract)
        if not _campaign(proof.state, proof.admitted, release, claim.day):
            return UNCERTAIN
        return Result('passed', claim, _hash(asdict(proof)))
    except _INVALID:
        return UNCERTAIN


def verify_ordinary(claim: Claim, proof: Ordinary, counted: Result) -> Result:
    """The chain supplies its retained counted result and a separate ordinary reservation."""
    if claim is None or proof is None or counted is None:
        return INCOMPLETE
    try:
        if type(proof) is not Ordinary or not _valid(claim, 'ordinary'):
            return UNCERTAIN
        if proof.run is None or counted == INCOMPLETE:
            return INCOMPLETE
        if not _matches(claim, proof.run):
            return UNCERTAIN
        if (type(counted) is not Result or counted.outcome != 'passed' or not _valid(counted.claim, 'counted')
                or counted.claim.token == claim.token or not qualification.SHA256.fullmatch(counted.sha256)
                or proof.counted_sha256 != counted.sha256
                or replace(counted.claim, phase='ordinary', token=claim.token) != claim):
            return UNCERTAIN
        if proof.history is None:
            return INCOMPLETE
        if (proof.minimal is not False or proof.mark_absent_before is not True
                or (proof.tested_path, proof.tested_digest, proof.tested_version)
                != (proof.run.path, proof.run.digest, proof.run.version)
                or not _full_check(proof.history, proof.run.version, proof.checked)
                or type(proof.previous_sequence) is not int or proof.previous_sequence < 0
                # check publishes an incomplete attempt on entry, then the definitive result.
                or proof.history['latest_attempt']['sequence'] != proof.previous_sequence + 2):
            return UNCERTAIN
        return Result('passed', claim, _hash(asdict(proof)))
    except _INVALID:
        return UNCERTAIN


# The generic chain exchanges JSON values only. Rebuild each observation on
# its own, without borrowing a single field from the preceding claim or run.
_RECORDS = (Staged, Claim, Cleanup, Run, Counted, Ordinary, Result, qualification.State)


def _plain(value):
    """Check the whole grammar before equality or encoding, including untyped mappings."""
    if type(value) is dict:
        return all(type(key) is str and _plain(item) for key, item in value.items())
    if type(value) is list:
        return all(_plain(item) for item in value)
    return value is None or type(value) in (str, int, bool)


def _rebuild(kind, value):
    # The only unions in the records are T | None. Even a nullable field
    # must be present, including every defaulted qualification.State field.
    optional = get_args(kind)
    if optional:
        if value is None and type(None) in optional:
            return None
        kind, = (item for item in optional if item is not type(None))
    if kind not in _RECORDS:
        if type(value) is not kind:
            raise ValueError('wrong field type')
        return value
    schema = fields(kind)
    if type(value) is not dict or value.keys() != {field.name for field in schema}:
        raise ValueError('wrong record fields')
    record = kind(**{field.name: _rebuild(field.type, value[field.name]) for field in schema})
    if kind is Claim and not qualification.LABEL.fullmatch(record.pool):
        raise ValueError('invalid pool')
    if kind in (Staged, Run, Ordinary):
        path = record.tested_path if kind is Ordinary else record.path
        if (not re.fullmatch(r'[A-Za-z0-9._+/-]{1,256}', path)
                or any(part in ('', '.', '..') for part in path.split('/'))):
            raise ValueError('invalid relative program path')
    if kind is Result:
        if record.outcome == 'passed':
            if record.claim is None or not qualification.SHA256.fullmatch(record.sha256):
                raise ValueError('missing pass identity')
        elif record not in (INCOMPLETE, UNCERTAIN):
            raise ValueError('invalid held result')
    return record


def _from_json(kind, data):
    if kind not in _RECORDS or not _plain(data):
        raise ValueError('invalid JSON evidence')
    if kind in (Counted, Ordinary) and len(_canonical(data)) > PROOF_BYTES:
        raise ValueError('oversized proof')
    return _rebuild(kind, data)


def verify_counted_json(claim, proof):
    """Verify the counted observation supplied by the chain and return a plain result."""
    try:
        expected = _from_json(Claim, claim)
        observed = None if proof is None else _from_json(Counted, proof)
        return asdict(verify_counted(expected, observed))
    except _INVALID:
        return asdict(UNCERTAIN)


def verify_ordinary_json(claim, proof, counted):
    """The counted result is reconstructed independently, without its journal wrapper."""
    try:
        expected = _from_json(Claim, claim)
        observed = None if proof is None else _from_json(Ordinary, proof)
        earlier = _from_json(Result, counted)
        return asdict(verify_ordinary(expected, observed, earlier))
    except _INVALID:
        return asdict(UNCERTAIN)
