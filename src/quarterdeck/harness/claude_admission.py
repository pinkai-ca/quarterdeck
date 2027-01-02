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
CONTRACT = 4  # claim, reservation, result and original admission format
GROUPED_ADMISSION = 5  # only a receipt with the observed exclusion, never a new claim or attempt
GROUPED_VERSION = '2.1.358'
GROUPED_HOLD = 'grouped restart unread'
DIGEST = re.compile(r'[0-9a-f]{64}')
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}')
METADATA_LIMIT = 32 * 1024
NATIVE = 'native'
WITNESS = 'same-digest witness'
EMITTER = 'exact emitter'
FIXTURE = 'sanctioned fixture'
EXCLUDED = 'contract exclusion'
ADVISED = 'advisory'
# The four forms no step of an attempt can produce, excluded from admission by name, each with the visible hold the
# ship shows instead where the form appears unmeasured. Only these four can stand without an observation.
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

# The phone link's cases: a check of the link, failed or unproved, never holds a release, and the release
# check no longer starts the link. Each is recorded as advisory, never as passed: an admission carries it in place of
# an observation, its reader gate stays unbound (claude_eligibility), and every unmeasured remote form keeps the hold
# the reader gives it. A native observation, were one ever made, stands as itself.
ADVISORY = {
    'remote-resume': ('the release check starts no phone link; an unmeasured Remote Control form is refused by the '
                      'reader and holds the seat'),
    'remote-cleanup': ("the release check starts no phone link; the private seat's and server's teardown is proved by "
                       "the check's own cleanup, which stops the attempt where it is unconfirmed"),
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


def grouped_case(name, version):
    return name == 'bash-restart' and version == GROUPED_VERSION


def exclusion_digest(name: str) -> str:
    """The evidence of an approved exclusion: its contract, its case and the hold the ship shows instead."""
    return hashlib.sha256(canonical({'contract': CONTRACT, 'case': name, 'hold': EXCLUSIONS[name]})).hexdigest()


def excluded(name: str, artifact: Artifact) -> Observation:
    """An approved exclusion as the admission carries it, in place of an observation. Only EXCLUSIONS' names."""
    if name not in EXCLUSIONS:
        raise ValueError('not an approved exclusion')
    return Observation(name, artifact.version, artifact.sha256, EXCLUDED, BY_NAME[name].form, exclusion_digest(name))


def advisory_digest(name: str) -> str:
    """The record of an advisory case: its contract, its case and the words the ship shows for it."""
    return hashlib.sha256(canonical({'contract': CONTRACT, 'case': name, 'advisory': ADVISORY[name]})).hexdigest()


def advised(name: str, artifact: Artifact) -> Observation:
    """An advisory case as the admission carries it, in place of an observation. Only ADVISORY's names."""
    if name not in ADVISORY:
        raise ValueError('not an advisory case')
    return Observation(name, artifact.version, artifact.sha256, ADVISED, BY_NAME[name].form, advisory_digest(name))


def difference(case: Case, item: Observation, artifact: Artifact) -> str | None:
    if (item.version, item.sha256) != (artifact.version, artifact.sha256):
        return 'executable identity differs'
    if item.source == ADVISED:
        if case.name not in ADVISORY:
            return 'advisory record is not approved for this case'
        if item.form != case.form or item.evidence != advisory_digest(case.name):
            return 'advisory record differs from the contract'
        return None
    if item.source == EXCLUDED:
        if grouped_case(case.name, artifact.version):
            # The closing receipt hashes the verified capture, launch pair, reserved
            # submission and teardown. There is no fixed exclusion_digest for this case.
            if item.form != GROUPED_HOLD or not valid_digest(item.evidence):
                return 'exclusion record differs from the contract'
            return None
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
            if (item.source not in (NATIVE, WITNESS, EXCLUDED, ADVISED)
                    or difference(case, item, artifact) is not None):
                raise ValueError('mismatched admission evidence')

    def encoded(self) -> bytes:
        grouped = any(grouped_case(item.name, item.version) and item.source == EXCLUDED
                      for item in self.observations)
        return canonical({'contract': GROUPED_ADMISSION if grouped else CONTRACT, **asdict(self)})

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
        if grouped_case(case, self.candidate.version):
            return None
        spec = BY_NAME.get(case)
        return spec.form if spec is not None and spec.step not in BASELINE_STEPS else None


def canonical(value) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode('ascii')


RETRY_FOLDER = 'retry-2'  # the one reviewed second attempt of a digest: its own claim, evidence and result
THIRD_FOLDER = 'retry-3'  # the one reviewed third attempt, after a held reviewed retry and a new mend
FOURTH_FOLDER = 'retry-4'  # the one reviewed fourth attempt of one measured history alone, after a held third
ATTEMPTS = (1, 2, 3, 4)
FOLDERS = {2: RETRY_FOLDER, 3: THIRD_FOLDER, 4: FOURTH_FOLDER}


def location(runtime: Path, binary_digest: str, attempt: int = 1) -> Path:
    """A digest's attempt folder: the first attempt's own, or its one reviewed retry's, its one reviewed third
    attempt's or its one reviewed fourth attempt's, beneath it."""
    if not valid_digest(binary_digest):
        raise ValueError('invalid executable digest')
    if attempt not in ATTEMPTS:
        raise ValueError('a digest has one attempt, at most one reviewed retry, at most one reviewed third attempt '
                         'and at most one reviewed fourth attempt')
    first = runtime / 'program-releases' / PROGRAM / 'qualifications' / binary_digest
    return first if attempt == 1 else first / FOLDERS[attempt]


# The result schema belongs to the admission contract. A record reader can check
# the saved counts without importing the collector or reading a disposable home.
EVIDENCE_ONLY = 'qualified as evidence'
MISSING_RUNTIME_SUPPORT = (
    'remote-resume', 'remote-wake', 'bash-restart', 'busy-watch', 'own-watch', 'background-stop',
    'child', 'model', 'effort', 'reactive-compact', 'terminal-overload', 'usage-refusal',
    'accounting and attribution interpretation',
)
EVIDENCE_DETAILS = ('not eligible: runtime support missing for ' + ', '.join(MISSING_RUNTIME_SUPPORT),)
COUNTERS = ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')
FIELDS = ('records', 'unreadable_records', 'partial_records', 'prompts', 'unreserved_prompts', 'unlinked_prompts',
          'answered_prompts', 'unreserved_answered_prompts', 'notice_rows',
          'turns', 'unreserved_turns', 'unlinked_turns', 'duplicate_rows', 'conflicts', 'unidentified_rows',
          'unproved_records', 'missing_records', *COUNTERS, *('unavailable_' + name for name in COUNTERS))
LIMIT = 2**63 - 1


def valid_usage(value):
    if (type(value) is not dict or value.keys() != {'spend_unmeasured', 'root', 'child'}
            or type(value['spend_unmeasured']) is not int or value['spend_unmeasured'] not in (0, 1)):
        return False
    for counts in (value['root'], value['child']):
        if (type(counts) is not dict or counts.keys() != set(FIELDS)
                or any(type(n) is not int or not 0 <= n <= LIMIT for n in counts.values())
                or counts['unreserved_prompts'] + counts['unlinked_prompts'] > counts['prompts']
                or counts['answered_prompts'] > min(counts['prompts'], counts['turns'])
                or counts['unreserved_answered_prompts'] > min(counts['answered_prompts'], counts['unreserved_prompts'])
                or counts['turns'] and not counts['records']
                or any(counts[key] > counts['records'] for key in ('partial_records', 'unreadable_records',
                                                                   'unproved_records'))
                or counts['unreserved_turns'] + counts['unlinked_turns'] > counts['turns']
                or any(counts['unavailable_' + name] > counts['turns']
                       or counts['unavailable_' + name] == counts['turns'] and counts[name] for name in COUNTERS)):
            return False
    return value['spend_unmeasured'] == usage_incomplete(value)


def usage_incomplete(value):
    gaps = ('unreadable_records', 'partial_records', 'unidentified_rows', 'conflicts', 'missing_records',
            *('unavailable_' + name for name in COUNTERS))
    return int(not value['root']['turns'] or any(
        group['answered_prompts'] < group['prompts'] or any(group[key] for key in gaps)
        for group in (value['root'], value['child'])))


def _folder(opened, runtime, binary_digest, attempt):
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(runtime, directory)
    opened.callback(os.close, parent)
    for name in location(runtime, binary_digest, attempt).relative_to(runtime).parts:
        parent = os.open(name, directory, dir_fd=parent)
        opened.callback(os.close, parent)
        info = os.fstat(parent)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('invalid qualification directory')
    return parent


def _metadata(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, 'rb') as stream:
        mode = os.fstat(stream.fileno())
        if (not stat.S_ISREG(mode.st_mode) or stat.S_IMODE(mode.st_mode) != 0o400
                or mode.st_uid != os.getuid()):
            raise ValueError('invalid qualification file')
        raw = stream.read(METADATA_LIMIT + 1)
    if len(raw) > METADATA_LIMIT:
        raise ValueError('oversized qualification file')
    return raw


def _admission(parent, binary_digest, evidence_digest):
    raw = _metadata(parent, 'admission.json')
    if hashlib.sha256(raw).hexdigest() != evidence_digest:
        return None
    fields = json.loads(raw)
    result = Admission(Artifact(**fields['candidate']), Artifact(**fields['baseline']),
                       fields['manifest_sha256'], tuple(Observation(**item) for item in fields['observations']))
    return result if result.candidate.sha256 == binary_digest and result.encoded() == raw else None


def read(runtime: Path, binary_digest: str, evidence_digest: str, *, attempt: int = 1) -> Admission | None:
    """Only this attempt's admission, including the interval before its terminal result is published."""
    if not valid_digest(evidence_digest) or not valid_digest(binary_digest) or attempt not in ATTEMPTS:
        return None
    try:
        with ExitStack() as opened:
            return _admission(_folder(opened, runtime, binary_digest, attempt), binary_digest, evidence_digest)
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        return None


def _prior(link):
    return (isinstance(link, dict) and link.keys() == {'started', 'result'}
            and all(valid_digest(value) for value in link.values()))


WALL_KEYS = frozenset(('files', 'pool', 'window', 'before', 'after'))


def _wall(wall):
    """A reviewed retry's recorded wall (claude_qualification._wall): the first attempt's inventory, the subscription
    and the window, and the two readings' own stored times, each a short printable word."""
    return (isinstance(wall, dict) and wall.keys() == WALL_KEYS and valid_digest(wall['files'])
            and all(isinstance(wall[key], str) and 0 < len(wall[key]) <= 64 and wall[key].isprintable()
                    for key in WALL_KEYS - {'files'}))


def _retry(retry, attempt):
    """Check the recorded links. Publication separately verifies the review and the files they name. Only a retry
    (attempt 2) of a first attempt held at a spent subscription records its wall besides. A fourth attempt links all
    three earlier attempts."""
    prior = ('first',) if attempt == 2 else ('first', 'second', 'third') if attempt == 4 else ('first', 'second')
    links = {'attempt', 'review', 'mend', 'running', *prior}
    return (isinstance(retry, dict)
            and (retry.keys() == links or attempt == 2 and retry.keys() == links | {'wall'} and _wall(retry['wall']))
            and type(retry['attempt']) is int and retry['attempt'] == attempt
            and re.fullmatch(r'(?:ans|ord|rep)-[0-9]{8}-[0-9]{4}-[A-Za-z0-9_.-]+-(?:[a-f0-9]{4}|[a-f0-9]{6})',
                             retry['review'])
            and all(re.fullmatch('[0-9a-f]{40}', retry[key]) for key in ('mend', 'running'))
            and all(_prior(retry[key]) for key in prior))


def _claim(raw, attempt, admission):
    """Reconstruct the contract's staged receipt from the admission and the attempt's own platform and size."""
    fields = json.loads(raw)
    candidate = fields['candidate']
    platform, size, ship = candidate['platform'], candidate['size'], fields['ship']
    if (platform not in ('linux-x64', 'linux-arm64') or type(size) is not int or not 0 < size <= 1024 ** 3
            or not isinstance(ship, str) or not ship.strip()):
        return False
    artifact = admission.candidate
    # The provenance fields are those of contract 4, independent of the current publisher and staged files.
    receipt = dict(version=artifact.version, sha256=artifact.sha256, manifest_sha256=admission.manifest_sha256,
                   platform=platform, size=size,
                   path=f'runtime/programs/claude-{artifact.version}-{platform}-{artifact.sha256}/claude',
                   origin=f'https://downloads.claude.ai/claude-code-releases/{artifact.version}/{platform}/claude',
                   signing_fingerprint='31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE')
    expected = dict(contract=CONTRACT, ship=ship, candidate=receipt, baseline=asdict(admission.baseline))
    if attempt != 1:
        if not _retry(fields['retry'], attempt):
            return False
        expected['retry'] = fields['retry']
    return raw == canonical(expected)


def _complete(parent, binary_digest, attempt):
    raw = _metadata(parent, 'result.json')
    result = json.loads(raw)
    identity = result['admission']
    if not valid_digest(identity):
        return None
    expected = dict(contract=CONTRACT, state=EVIDENCE_ONLY, stage='complete', details=EVIDENCE_DETAILS,
                    admission=identity)
    if 'usage' in result:
        if not valid_usage(result['usage']):
            return None
        expected['usage'] = result['usage']
    if raw != canonical(expected):
        return None
    admission = _admission(parent, binary_digest, identity)
    if admission is not None and _claim(_metadata(parent, 'started.json'), attempt, admission):
        return identity, admission
    return None


def resolve(runtime: Path, binary_digest: str, evidence_digest: str) -> Admission | None:
    """Resolve a pin only when this executable has exactly one complete attempt and its evidence matches.

    Look for all successes, including ones with a different evidence digest.
    Only saved_result can recover status from an admission alone.
    """
    if not valid_digest(binary_digest) or not valid_digest(evidence_digest):
        return None
    found = None
    for attempt in ATTEMPTS:
        try:
            with ExitStack() as opened:
                parent = _folder(opened, runtime, binary_digest, attempt)
                complete = _complete(parent, binary_digest, attempt)
        except (FileNotFoundError, TypeError, ValueError, KeyError, RecursionError):
            continue
        except OSError:
            return None
        if complete is not None:
            if found is not None or complete[0] != evidence_digest:
                return None
            found = complete[1]
    return found
