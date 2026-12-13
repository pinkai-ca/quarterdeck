"""Select one crew worker for a first-wave release, until the baseline changes or the trial is cancelled."""

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from io import StringIO
import re
import secrets

from .. import ship as ships
from . import claude_admission as forms

TABLE = 'claude_worker_compaction_trial'
PROGRAM = forms.PROGRAM
GATE = 'reactive-compact'


@dataclass(frozen=True)
class Trial:
    seat: str
    sha256: str
    admission_sha256: str
    attempt: int
    generation: str

    @property
    def pair(self):
        return self.sha256, self.admission_sha256


def declaration(data):
    if TABLE not in data:
        return None
    row = data[TABLE]
    if (not isinstance(row, dict) or row.keys() != Trial.__dataclass_fields__.keys()
            or not isinstance(row['seat'], str) or not row['seat']
            or not all(forms.valid_digest(row[k]) for k in ('sha256', 'admission_sha256'))
            or type(row['attempt']) is not int or row['attempt'] not in forms.ATTEMPTS
            or not isinstance(row['generation'], str) or not re.fullmatch('[0-9a-f]{32}', row['generation'])):
        raise ships.ShipError(f'invalid [{TABLE}] declaration')
    return Trial(**row)


def _worker(ship, name):
    spec = ship.seat(name)
    if (ship.kind != 'crew' or ship.session_of(spec).human or spec.role != 'worker' or spec.temporary
            or spec.harness != PROGRAM or ship.jailed(spec) or name == 'desk'
            or not ship.release_qualification or name in (ship.release_qualification.captain,
                                                         ship.release_qualification.desk)):
        raise ships.ShipError('name one declared Claude crew worker outside a human session or sandbox')
    if ship.tended_by or PROGRAM in ship.program_candidates or PROGRAM not in ship.program_pins:
        raise ships.ShipError('the trial requires a single, locally managed Claude default')


def _complete(runtime, digest, number):
    try:
        with ExitStack() as opened:
            return forms._complete(forms._folder(opened, runtime, digest, number), digest, number)
    except (FileNotFoundError, TypeError, ValueError, KeyError, RecursionError):
        return None


def active(ship, name):
    """A stale selection never follows a newer artifact or becomes active against a different baseline."""
    from . import claude_release as releases, claude_default_eligibility as policy

    trial = getattr(ship, 'compaction_trial', None)
    if trial is None or name != trial.seat:
        return None
    _worker(ship, name)
    stable = ship.program_pins[PROGRAM]
    if stable.sha256 == trial.sha256:
        return None
    admission = forms.resolve(ship.runtime, *trial.pair)
    if admission is None or admission.baseline.sha256 != stable.sha256:
        return None
    try:
        baseline = releases._active_version(stable)
    except releases.Held:
        return None
    if (admission.baseline.version != baseline
            or releases._version_parts(admission.candidate.version) <= releases._version_parts(admission.baseline.version)
            or not policy.decide(admission).first_wave
            or _complete(ship.runtime, trial.sha256, trial.attempt) != (trial.admission_sha256, admission)):
        return None
    from . import claude_qualification as qualification
    folder = forms.location(ship.runtime, trial.sha256, trial.attempt)
    try:
        if qualification._saved_metadata(folder / 'started.json').get('ship') != ship.name:
            return None
    except (releases.Held, OSError, ValueError):
        return None
    return admission


def pin_for_seat(ship, program, name):
    """Only the command stages. Every other selection reads the already verified flat program path."""
    from . import claude_publication_evidence as evidence

    if program != PROGRAM or (admission := active(ship, name)) is None:
        return None
    trial = ship.compaction_trial
    if not committed(ship):
        raise ships.ShipError('the compaction trial declaration changed or is uncommitted')
    return replace(evidence.pin_for(ship, admission.candidate, trial.admission_sha256), trial=trial)


def committed(ship):
    from . import claude_publication as publication

    if not ship.is_repository or not publication._clean(ship):
        return False
    raw, current = publication._prior(ship, publication._head(ship))
    return (raw == ship.file.read_bytes() and current.compaction_trial == ship.compaction_trial
            and current.program_pins.get(PROGRAM) == ship.program_pins.get(PROGRAM))


@contextmanager
def _locked(ship, *, cancel=False):
    from . import claude_publication as publication, claude_release as releases

    try:
        with publication._locked(ship) as (source, _), ExitStack() as locks:
            # Cancellation also works if all qualification evidence has since gone away.
            if not cancel or (source.path / 'qualifications').exists():
                locks.enter_context(publication._evidence_locks(source))
            current = ships.load(ship.folder)
            if not committed(current):
                raise ships.ShipError('commit or restore the edits to ship.toml first')
            yield current
    except (publication.Hold, releases.Held, OSError, ValueError, KeyError) as error:
        raise ships.ShipError('the trial declaration, qualification or publication could not be verified') from error


def declare_seat(ship, name):
    from . import claude_publication as publication, claude_publication_evidence as evidence, claude_release as releases

    _worker(ship, name)
    with _locked(ship) as current:
        _worker(current, name)
        candidate = releases.staged_candidate(current.runtime)
        if candidate is None:
            raise ships.ShipError('no staged Claude release')
        attempts = [(i, found[0]) for i in forms.ATTEMPTS if (found := _complete(current.runtime, candidate.sha256, i))]
        if len(attempts) != 1:
            raise ships.ShipError('the staged release needs exactly one complete attempt')
        attempt, identity = attempts[0]
        trial = Trial(name, candidate.sha256, identity, attempt, secrets.token_hex(16))
        admission = active(replace(current, compaction_trial=trial), name)
        if (admission is None or admission.manifest_sha256 != candidate.manifest_sha256
                or admission.candidate.version != candidate.version):
            raise ships.ShipError('the staged release must be a first wave on this exact default')
        folder = forms.location(current.runtime, trial.sha256, attempt)
        from . import claude_qualification as qualification
        started = qualification._saved_metadata(folder / 'started.json')
        if started.get('ship') != current.name or started.get('candidate') != candidate.receipt():
            raise ships.ShipError('the attempt belongs to a different ship or artifact')
        pin = evidence.pin_for(current, candidate, identity)
        current.program_pins[PROGRAM].verified()
        evidence._stage(current, candidate, pin)
        pin.verified()
        lines = ships.set_values(current, [(TABLE, k, v) for k, v in asdict(trial).items()])
        loaded = publication._readback(current, current.program_pins[PROGRAM])
        if loaded.compaction_trial != trial or pin_for_seat(loaded, PROGRAM, name) != replace(pin, trial=trial):
            raise ships.ShipError('the committed trial did not reload')
        return lines


def return_trial(ship):
    """Remove only the trial. A published trial is already on the default and needs no later commit."""
    from . import claude_publication as publication

    with _locked(ship, cancel=True) as current:
        trial = current.compaction_trial
        if trial is None:
            return ['no compaction trial is declared']
        pin = current.program_pins[PROGRAM]
        pin.verified()
        if trial.pair == (pin.sha256, pin.admission_sha256):
            publication._readback(current, pin, allow_trial=False)
            return ['the worker already uses the default at its next launch']
        original = current.file.read_text()
        text = original
        for key in asdict(trial):
            text = ships.edit(text, TABLE, key, ships.REMOVED)
        lines = StringIO(text).readlines()
        start, _ = ships._table_span(lines, TABLE)
        if start is None:
            raise ships.ShipError('expected a separate trial table')
        del lines[start]
        text = ''.join(lines)
        declared = ships._from_text(text, current.folder)
        ships._validate(declared)
        if declared != replace(current, compaction_trial=None) or current.file.read_text() != original:
            raise ships.ShipError('the trial cannot be removed in isolation')
        ships._write_atomically(current.file, text)
        commit = ships.commit(current.folder, [current.file.name], 'Return the compaction trial worker to the default')
        loaded = publication._readback(current, pin, allow_trial=False)
        if loaded.compaction_trial is not None:
            raise ships.ShipError('the trial was not removed')
        return [f'{trial.seat} returns to the default at its next launch · committed {commit}']
