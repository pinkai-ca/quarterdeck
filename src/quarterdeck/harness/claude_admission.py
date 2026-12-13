"""Claude release observations, and the immutable admissions built from them."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import asdict, dataclass
from enum import StrEnum
import hashlib
import json
import os
from pathlib import Path
import re
import stat

PROGRAM = 'claude'
CONTRACT = 4  # 4: the four approved exclusions (EXCLUSIONS)
DIGEST = re.compile(r'[0-9a-f]{64}')
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}')
METADATA_LIMIT = 32 * 1024
NATIVE = 'native'
WITNESS = 'same-digest witness'
EMITTER = 'exact emitter'
FIXTURE = 'sanctioned fixture'
EXCLUDED = 'contract exclusion'
# The four forms no step of an attempt can produce, excluded from admission by name, each with the visible hold the
# ship shows instead where the form appears unmeasured. No other case is ever excluded.
EXCLUSIONS = {
    'remote-wake': ("no driver can produce a person's remote input; an unmeasured remote input form is refused by "
                    "the reader and holds the seat"),
    'reactive-compact': ('a reactive compaction costs a whole context; the compaction history refuses it as '
                         "'unknown automatic compaction boundary (program version)'"),
    'terminal-overload': ("an overload cannot be produced safely; an unmeasured error form holds the seat as "
                          "'api error form unmeasured'"),
    'usage-refusal': ("a walled seat is read from its pool's allowance, not the refusal row; an unmeasured error form "
                      "holds the seat as 'api error form unmeasured'"),
}


class Step(StrEnum):
    BASELINE_START = 'baseline start'
    BASELINE_INPUT = 'baseline input'
    CANDIDATE_RESUME = 'candidate resume'
    CANDIDATE_SCREEN = 'candidate screen and local controls'
    CANDIDATE_INPUT = 'candidate wrapped input'
    CANDIDATE_QUEUE = 'candidate queue input'
    CANDIDATE_TASK = 'candidate task input'
    CANDIDATE_COMPACT = 'candidate manual compact'
    CANDIDATE_RESTART = 'candidate same-version restart'
    CLOSE = 'private cleanup'


@dataclass(frozen=True)
class Case:
    step: Step
    name: str
    form: str
    sources: tuple[str, ...] = (NATIVE, WITNESS)


# A witness normalizes only after observing all parts of the named form. A prior
# witness must name the same executable digest and native version as the reading.
CASES = (
    Case(Step.BASELINE_START, 'baseline-pin', 'verified launch executable and native version', (NATIVE,)),
    Case(Step.BASELINE_START, 'baseline-ready', 'owned signed-in idle empty composer with measured geometry', (NATIVE,)),
    Case(Step.BASELINE_INPUT, 'baseline-turn', 'one reserved root input after its submit boundary, linked native usage and timed close',
         (NATIVE,)),
    Case(Step.CANDIDATE_RESUME, 'candidate-pin', 'verified launch executable and native version', (NATIVE,)),
    Case(Step.CANDIDATE_RESUME, 'candidate-ready', 'signed-in ready composer and owned record', (NATIVE,)),
    Case(Step.CANDIDATE_INPUT, 'mixed-resume', 'same session and unchanged old prefix with candidate append',
         (NATIVE,)),
    Case(Step.CANDIDATE_RESUME, 'remote-resume', 'observed remote connections on both launches of the same conversation',
         (NATIVE,)),
    Case(Step.CANDIDATE_SCREEN, 'effort', 'measured selection and matching dated native result'),
    Case(Step.CANDIDATE_SCREEN, 'status-line', 'native model, effort and context callback plus measured idle footer'),
    Case(Step.CANDIDATE_SCREEN, 'allowance', 'measured status and allowance fields from the same pool',
         (NATIVE, WITNESS, FIXTURE)),
    Case(Step.CANDIDATE_INPUT, 'wrapped-paste', 'idle root wrapper IDs, leading tab, U+200B and opening line receipt'),
    # Selected in the unpaid screen step; the wrapped input's native answer names the model that ran (contract 4).
    Case(Step.CANDIDATE_INPUT, 'model', 'measured selection, dated local result and next native model identity'),
    Case(Step.CANDIDATE_QUEUE, 'root-turn', 'dated root input, native usage and explicit close'),
    Case(Step.CANDIDATE_QUEUE, 'working-queue', 'working composer, exact literal enqueue and measured queue screen'),
    Case(Step.CANDIDATE_QUEUE, 'queue-settlement', 'explicit joined removal and materialization with turn disposition'),
    # Read from the frames the inputs already show (no typing): empty from the ready frame, held from the queue
    # input and folded from the wrapped input, each before Enter (contract 4). Expanded has no measured form yet.
    Case(Step.CANDIDATE_QUEUE, 'composer',
         'empty, held and folded boxes with measured geometry; expanded boxes not yet measured'),
    Case(Step.CANDIDATE_QUEUE, 'busy-watch', 'bound absorbed_mid_turn removal, attachment and timed root close'),
    Case(Step.CANDIDATE_QUEUE, 'remote-wake', 'observed remote wake and measured person quiet interval', (WITNESS,)),
    Case(Step.CANDIDATE_TASK, 'bash-timed', 'timed native Bash call and result for the same tool ID'),
    Case(Step.CANDIDATE_TASK, 'background-stop', 'bound background Bash task and matching successful TaskStop'),
    Case(Step.CANDIDATE_TASK, 'child', 'one child with linked Agent call, child end and matching final notice'),
    Case(Step.CANDIDATE_COMPACT, 'manual-compact', 'manual boundary, marked summary, time and logical parent'),
    Case(Step.CANDIDATE_COMPACT, 'reactive-compact', 'interactive reactive auto boundary with measured ancestry',
         (NATIVE, WITNESS, EMITTER)),
    Case(Step.CANDIDATE_COMPACT, 'terminal-overload', 'root synthetic 529 no-tool error and no ordinary duration',
         (NATIVE, WITNESS, EMITTER)),
    Case(Step.CANDIDATE_COMPACT, 'usage-refusal', 'root synthetic 429 no-tool error and rejected plan-window evidence'),
    # The watch completed, its callback re-armed it, and the manual compaction restored it (contract 4).
    Case(Step.CANDIDATE_COMPACT, 'own-watch', 'bound watch completion, resume or compact restoration, and re-arm'),
    # Contract 4 names the measured form: the stop join is measured for a Bash acknowledged in the background.
    Case(Step.CANDIDATE_RESTART, 'bash-restart', 'acknowledged background Bash followed by the same-version stop join'),
    Case(Step.CLOSE, 'remote-cleanup', 'proved remote connection and linked private seat and server teardown', (NATIVE,)),
    Case(Step.CLOSE, 'operator-program', 'same operator link and native version before and after', (NATIVE,)),
)
BY_NAME = {case.name: case for case in CASES}
BASELINE_STEPS = (Step.BASELINE_START, Step.BASELINE_INPUT)


def valid_digest(value: object) -> bool:
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


@dataclass(frozen=True)
class Artifact:
    version: str
    sha256: str

    def __post_init__(self):
        if not isinstance(self.version, str) or not VERSION.fullmatch(self.version) or not valid_digest(self.sha256):
            raise ValueError('invalid executable identity')


@dataclass(frozen=True)
class Observation:
    name: str
    version: str
    sha256: str
    source: str
    form: str
    evidence: str


def exclusion_digest(name: str) -> str:
    """The evidence of an approved exclusion: its contract, its case and the hold the ship shows instead."""
    return hashlib.sha256(canonical({'contract': CONTRACT, 'case': name, 'hold': EXCLUSIONS[name]})).hexdigest()


def excluded(name: str, artifact: Artifact) -> Observation:
    """An approved exclusion as the admission carries it, in place of an observation. Only EXCLUSIONS' names."""
    if name not in EXCLUSIONS:
        raise ValueError('not an approved exclusion')
    return Observation(name, artifact.version, artifact.sha256, EXCLUDED, BY_NAME[name].form, exclusion_digest(name))


def difference(case: Case, item: Observation, artifact: Artifact) -> str | None:
    if (item.version, item.sha256) != (artifact.version, artifact.sha256):
        return 'executable identity differs'
    if item.source == EXCLUDED:
        if case.name not in EXCLUSIONS:
            return 'exclusion is not approved for this case'
        if item.form != case.form or item.evidence != exclusion_digest(case.name):
            return 'exclusion record differs from the contract'
        return None
    if item.source not in case.sources:
        return 'evidence source is not allowed'
    if item.form != case.form:
        return 'observed form differs'
    if not valid_digest(item.evidence):
        return 'evidence digest is missing or invalid'
    return None


@dataclass(frozen=True)
class Admission:
    candidate: Artifact
    baseline: Artifact
    manifest_sha256: str
    observations: tuple[Observation, ...]

    def __post_init__(self):
        if (not valid_digest(self.manifest_sha256) or self.candidate.version == self.baseline.version
                or self.candidate.sha256 == self.baseline.sha256
                or tuple(item.name for item in self.observations) != tuple(BY_NAME)):
            raise ValueError('incomplete admission')
        for case, item in zip(CASES, self.observations, strict=True):
            artifact = self.baseline if case.step in BASELINE_STEPS else self.candidate
            if item.source not in (NATIVE, WITNESS, EXCLUDED) or difference(case, item, artifact) is not None:
                raise ValueError('mismatched admission evidence')

    def encoded(self) -> bytes:
        return canonical({'contract': CONTRACT, **asdict(self)})

    @property
    def identity(self) -> str:
        return hashlib.sha256(self.encoded()).hexdigest()

    def form(self, case: str, *, version: str | None, launch_digest: str | None) -> str | None:
        """Use an independently proved launch of the row, never the ship's current pin.

        A versioned row disproves a conflicting launch. A caller can pass the
        digest for an unversioned form only when it has proved that form belongs
        to the launch. A bare version string does not identify an executable.
        """
        if launch_digest != self.candidate.sha256 or version not in (None, self.candidate.version):
            return None
        spec = BY_NAME.get(case)
        return spec.form if spec is not None and spec.step not in BASELINE_STEPS else None


def canonical(value) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode('ascii')


RETRY_FOLDER = 'retry-2'  # the one reviewed second attempt of a digest: its own claim, evidence and result
THIRD_FOLDER = 'retry-3'  # the one reviewed third attempt, after a held reviewed retry and a new mend
ATTEMPTS = (1, 2, 3)


def location(runtime: Path, binary_digest: str, attempt: int = 1) -> Path:
    """A digest's attempt folder: the first attempt's own, or its one reviewed retry's, or its one reviewed third
    attempt's, beneath it."""
    if not valid_digest(binary_digest):
        raise ValueError('invalid executable digest')
    if attempt not in ATTEMPTS:
        raise ValueError('a digest has one attempt, at most one reviewed retry and at most one reviewed third attempt')
    first = runtime / 'program-releases' / PROGRAM / 'qualifications' / binary_digest
    return first if attempt == 1 else first / (RETRY_FOLDER if attempt == 2 else THIRD_FOLDER)


def read(runtime: Path, binary_digest: str, evidence_digest: str, *, attempt: int = 1) -> Admission | None:
    """Take one bounded, canonical snapshot; the staged binary need not exist."""
    if not valid_digest(evidence_digest) or not valid_digest(binary_digest) or attempt not in ATTEMPTS:
        return None
    try:
        directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with ExitStack() as opened:
            parent = os.open(runtime, directory)
            opened.callback(os.close, parent)
            for name in location(runtime, binary_digest, attempt).relative_to(runtime).parts:
                parent = os.open(name, directory, dir_fd=parent)
                opened.callback(os.close, parent)
                info = os.fstat(parent)
                if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                    return None
            fd = os.open('admission.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, 'rb') as stream:
                mode = os.fstat(stream.fileno())
                if (not stat.S_ISREG(mode.st_mode) or stat.S_IMODE(mode.st_mode) != 0o400
                        or mode.st_uid != os.getuid()):
                    return None
                raw = stream.read(METADATA_LIMIT + 1)
        if len(raw) > METADATA_LIMIT or hashlib.sha256(raw).hexdigest() != evidence_digest:
            return None
        fields = json.loads(raw)
        result = Admission(Artifact(**fields['candidate']), Artifact(**fields['baseline']),
                           fields['manifest_sha256'], tuple(Observation(**item) for item in fields['observations']))
        return result if result.candidate.sha256 == binary_digest and result.encoded() == raw else None
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        return None
