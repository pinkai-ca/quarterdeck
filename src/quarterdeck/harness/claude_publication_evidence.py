"""Read a complete qualification under the discovery and attempt locks, without launching anything."""

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
import os
import secrets
import shutil

from .. import release_chain, ship as ships, write_bound
from . import claude_admission as forms, claude_qualification as qualification, claude_release as releases


class Hold(Exception):
    """A fixed, reportable reason, never text from a record or an exception."""


class Refused(Hold):
    """The supplied request does not name the reviewed result."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


@dataclass(frozen=True)
class Request:
    digest: str
    admission_digest: str
    attempt: int
    review: str | None


def _daily(ship, request, candidate, baseline, hashes):
    """The later daily driver calls only after the program's counted chain has settled."""
    kept = release_chain.read(ship.runtime, forms.PROGRAM, candidate.sha256)
    require(kept is not None and kept.stage == release_chain.COUNTED and kept.outcome == 'passed'
            and kept.digest == candidate.sha256 and kept.version == candidate.version
            and not release_chain._ordinary(kept.identity)
            and kept.identity['candidate'] == dict(version=candidate.version, digest=candidate.sha256)
            and kept.identity['baseline'] == dict(version=baseline.version, digest=baseline.sha256),
            'the daily counted result is missing or differs')
    spend = kept.spend['counted']
    require(release_chain._valid_claim_spend(spend, kept) and spend['entry'] == 'daily',
            'the counted attempt has no proved daily origin')
    token = spend['claim']
    try:
        # Daily wiring alone can prove the callback actually claimed a new first attempt.
        from . import claude_daily_publication
        verified = claude_daily_publication.verify_locked(ship, request.digest, request.admission_digest, claim=token)
    except Exception as error:
        raise Hold('the daily qualification receipt could not be verified') from error
    require(verified == hashes, 'the daily claim or result file hashes differ')
    require(release_chain.read(ship.runtime, forms.PROGRAM, candidate.sha256) == kept,
            'the counted claim changed during publication')
    return token


def _claims(ship, request, candidate, baseline):
    """Compare the actual prior bytes, including usage when present, against every link in the retry chain."""
    runtime, digest = ship.runtime, request.digest
    entry = qualification._entry(ship, candidate, baseline)
    links = {}
    if request.attempt == 2:
        links['first'], _, _ = qualification._retriable_first(runtime, digest)
    elif request.attempt == 3:  # either third shape, read exactly as the attempt read it (third_chain)
        links['first'], _, links['second'], _, _ = qualification.third_chain(runtime, digest)
    elif request.attempt == 4:  # the one fourth attempt's history, read exactly as the attempt read it
        links['first'], _, later, _, _ = qualification.fourth_history(runtime, digest)
        links.update(later)
    for number in range(1, request.attempt + 1):
        folder = forms.location(runtime, digest, number)
        claim = qualification._saved_metadata(folder / 'started.json')
        result = qualification._saved_metadata(folder / 'result.json')
        expected = entry
        if number > 1:
            retry = claim['retry']
            if number == request.attempt and retry.get('review') != request.review:
                raise Refused('the request names another review')
            require(forms._retry(retry, number) and retry['first'] == links['first']
                    and (number < 3 or retry['second'] == links['second'])
                    and (number < 4 or retry['third'] == links['third']),
                    'the reviewed claim or its earlier file hashes differ')
            expected = dict(entry, retry=retry)
        require(forms.canonical(claim) == forms.canonical(expected), 'the claim differs from the ship or release')
        if number < request.attempt:
            require(result['state'] == 'held' and result['admission'] is None, 'an earlier attempt was not held')
        else:
            require(result['admission'] == request.admission_digest and result['state'] == forms.EVIDENCE_ONLY
                    and result['stage'] == 'complete', 'the named attempt has no matching complete result')
            return tuple(sha256(forms.canonical(item)).hexdigest() for item in (claim, result))


def _eligible(ship, request, admission):
    """Return any proof the claim must preserve, without consuming the attempt."""
    from . import claude_default_eligibility, claude_trial_proof

    decision = claude_default_eligibility.decide(admission)
    if decision.eligible is True:
        return None
    proof = claude_trial_proof.supplemental(ship, request) if decision.first_wave else None
    require(proof is not None, 'default eligibility is pending')
    return proof


def _reviewed(ship, request):
    from . import claude_reviewed_publication
    try:
        return claude_reviewed_publication.verify_locked(
            ship, request.digest, request.admission_digest, attempt=request.attempt, review=request.review)
    except claude_reviewed_publication.Refused as error:
        raise Refused('the request does not identify the reviewed invocation') from error


def verify(ship, request, candidate, pin):
    """Return the two verified hashes and any daily token and trial proof. Both entries decide eligibility here."""
    previous = ship.program_pins[forms.PROGRAM]
    baseline = forms.Artifact(releases._active_version(previous), previous.sha256)
    require(releases._version_parts(candidate.version) > releases._version_parts(baseline.version),
            'the staged version does not advance the current pin')
    digest, identity = request.digest, request.admission_digest
    result = qualification._saved_metadata(forms.location(ship.runtime, digest, request.attempt) / 'result.json')
    if forms.valid_digest(result.get('admission')) and result['admission'] != identity:
        raise Refused('the admission digest does not match this result')
    admission = forms.resolve(ship.runtime, digest, identity)
    require(admission is not None and admission.baseline == baseline
            and admission.candidate == forms.Artifact(candidate.version, candidate.sha256)
            and admission.manifest_sha256 == candidate.manifest_sha256,
            'the complete admission is missing, ambiguous or mismatched')
    with ExitStack() as opened:
        folder = forms._folder(opened, ship.runtime, digest, request.attempt)
        require(forms._complete(folder, digest, request.attempt) == (identity, admission),
                'the named attempt is incomplete')
    require({item.name for item in admission.observations if item.source == forms.WITNESS}
            == ship.release_qualification.witnesses.keys(), 'the declared witness list differs')
    for item in admission.observations:
        if item.source == forms.WITNESS:
            case = forms.BY_NAME[item.name]
            artifact = baseline if case.step in forms.BASELINE_STEPS else admission.candidate
            trusted = ship.release_qualification.witnesses.get(item.name)
            require(qualification.read_witness(ship.runtime, case, artifact, trusted) == item,
                    'a declared witness is missing or differs')
    hashes = _claims(ship, request, candidate, baseline)
    proof = _eligible(ship, request, admission)
    daily_claim = _daily(ship, request, candidate, baseline, hashes) if request.attempt == 1 else None
    _stage(ship, candidate, pin)
    if request.attempt != 1:
        try:
            verified = _reviewed(ship, request)
        except Refused:
            raise
        except Exception as error:
            raise Hold('the original review and retry interval could not be verified') from error
        require(verified == hashes, 'the reviewed result file hashes differ')
    require(_claims(ship, request, candidate, baseline) == hashes
            and forms.resolve(ship.runtime, digest, identity) == admission,
            'the qualification changed before publication')
    with releases.verified_executable(ship.runtime, candidate):
        pin.verified()
    return (*hashes, daily_claim, proof)


def pin_for(ship, candidate, identity):
    """A nested program path denotes a bundle. Keep the executable hash with a flat verified pin instead."""
    name = f'claude-{candidate.version}'
    return ships.ProgramPin(forms.PROGRAM, ship.runtime / 'programs' / name, candidate.sha256,
                            admission_sha256=identity)


def _stage(ship, candidate, pin):
    with releases.verified_executable(ship.runtime, candidate) as source:
        if not os.path.lexists(pin.path):
            free, total = write_bound.disk_space(str(pin.path.parent))
            require(free - candidate.size >= write_bound.floor(total), 'insufficient room for the verified pin')
            with releases._directory(ship.runtime) as root, releases._directory(root.path / 'programs', 0o700) as folder:
                temporary = folder.path / ('.publish-' + secrets.token_hex(8))
                fd = releases._owned_file(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, 'wb') as stream:
                        shutil.copyfileobj(source, stream)
                        os.fchmod(fd, 0o500)
                    releases._publish_once(temporary, folder.path / pin.path.name)
                finally:
                    temporary.unlink(missing_ok=True)
