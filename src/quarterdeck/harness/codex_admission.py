"""Pure verification of supplied Codex phase evidence. No caller or spending path.

The chain owns reservations, rehearsal eligibility and recovery. Its caller must
supply independent observations from the disposable run and the origin. Never
fill gaps in those observations from the expected claim.
"""

from dataclasses import asdict, dataclass, replace
from datetime import datetime
import hashlib
import json
import re

from .. import check_outcome, release_discovery, release_qualification as qualification
from . import codex_cases, codex_release


def _hash(data):
    encoded = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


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
