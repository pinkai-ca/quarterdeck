"""Once-per-digest qualification of a staged Claude release."""

from __future__ import annotations

from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shlex
import shutil
import sys
import threading
from types import SimpleNamespace
import time
from datetime import timedelta
from typing import Callable

from ..seat_command import qd_command
from ..ship import ProgramPinError, ShipError
from . import claude_admission as forms
from . import claude_release as releases
from . import claude_qualification_usage as meter
from .claude_admission import EVIDENCE_ONLY, EVIDENCE_DETAILS, Step

SWEEP_LEAD = 300
COSTS = {
    Step.BASELINE_INPUT: (1, 0, 0),
    Step.CANDIDATE_INPUT: (0, 1, 0),
    Step.CANDIDATE_QUEUE: (0, 1, 0),
    Step.CANDIDATE_TASK: (0, 1, 1),
    Step.CANDIDATE_COMPACT: (0, 1, 0),
    Step.CANDIDATE_RESTART: (0, 1, 0),
}
ZERO = (0, 0, 0)
LIMITS = (1, 5, 1)
# The paid ceiling (contract 4): eight paid turns, the baseline's, five candidate inputs', the child's and the own
# watch's callback, and two candidate launches, the resume and the same-version restart.
PAID_TURNS = 8
CANDIDATE_LAUNCHES = 2
ABORTS = ('sign-in required', 'launch failed', 'unfamiliar account question')
WRAPPED_UNCONFIRMED = 'wrapped-paste: exact submission unconfirmed'
CANDIDATE_COMPOSER_UNPROVED = 'candidate composer unproved'  # no frame the evidence reads as ready, within the wait
# The same-version restart stage's own waits, each its own word (its submission's is 'exact submission unconfirmed'):
# no ready composer before its input, no acknowledgement of the probe's exact background job, no close of that turn.
# Its checkpoint wait stops nothing: bash-restart judges the checkpoint itself. On the grouped release it is skipped.
RESTART_COMPOSER_UNPROVED = 'restart composer unproved'
RESTART_UNACKNOWLEDGED = 'restart job acknowledgement unconfirmed'
RESTART_UNCLOSED = 'restart turn close unconfirmed'
UNRESERVED_OPENING = 'unreserved launch opening'  # a launch would carry an opening no ticket reserved
PRIVATE_PATH_TOO_LONG = 'private tmux path too long'
PRIVATE_RENEWAL_HELD = 'private renewal held'
PRIVATE_HOME_UNPROVED = 'private home not in place'  # a stage judged outside the attempt's private roots
RECORD_SHAPES = 'record-shapes.json'
REMOTE_DISCONNECTED = 'remote control did not connect'
REMOTE_UNREADABLE = 'remote control evidence unreadable'
REMOTE_CONTRADICTORY = 'remote control evidence contradictory'
REMOTE_TEARDOWN = 'remote control teardown unconfirmed'
REMOTE_HOLDS = (REMOTE_DISCONNECTED, REMOTE_UNREADABLE, REMOTE_CONTRADICTORY, REMOTE_TEARDOWN)
# What one launch's remote evidence showed, by the reader's fixed branch word: missing ('disconnected': no native
# pointer and no bridge rows), observed ('connected'), observed but unproved ('no proved connection': a pointer
# whose bridge no measured triple proves), contradictory ('prefix changed', 'native pointer mismatched', 'bridge rows
# without native pointer') or unreadable ('record unreadable', 'native pointer unreadable').
# Each branch's class, as a hold displays it: the reason a remote hold takes, and its precedence over the two
# launches, are unchanged; this only says which kind of evidence each launch showed.
REMOTE_BRANCH_CLASS = {
    'connected': 'observed', 'disconnected': 'missing', 'no proved connection': 'unproved',
    'prefix changed': 'contradictory', 'native pointer mismatched': 'contradictory',
    'bridge rows without native pointer': 'contradictory',
    'record unreadable': 'unreadable', 'native pointer unreadable': 'unreadable',
}
REMOTE_BRANCHES = tuple(REMOTE_BRANCH_CLASS)
REMOTE_LAUNCHES = ('baseline', 'resume', 'cleanup')
STATUSLINE_FAILED = 'status line renderer failed'  # the ordinary footer renderer failed under the throwaway's wrapper
GUARD_STOPS = ('sweep state unavailable', 'old sweep is running', 'old sweep is due within five minutes',
               'service stopping')
BASELINE_RECORD_STOPS = ('baseline record file still missing', 'baseline record still undated',
                         'baseline record tail still pending', 'baseline record session unproved',
                         'baseline record unreadable', 'baseline record oversized', 'baseline record malformed',
                         'baseline record contradictory')
# The private seat's subscription: the attempt's one choice, or none (choose_subscription, chosen_pool).
NO_CHOICE = 'no subscription was chosen for this attempt'
CHOICE_CHANGED = "the attempt's recorded subscription is not its choice"
GROUPED_UNPROVED = 'bash-restart: grouped restart unread proof incomplete'
SAFE_STOPS = (GROUPED_UNPROVED, *ABORTS, *GUARD_STOPS, *BASELINE_RECORD_STOPS,
              'input or child budget exhausted', 'malformed observation', 'undeclared observation case',
              UNRESERVED_OPENING, 'exact submission unconfirmed', 'baseline submit transport unconfirmed',
              'working tool unconfirmed',
              'baseline record unavailable', 'baseline record ambiguous', 'baseline record changed',
              'baseline composer unproved', CANDIDATE_COMPOSER_UNPROVED, RESTART_COMPOSER_UNPROVED,
              RESTART_UNACKNOWLEDGED, RESTART_UNCLOSED, 'qualification launch changed',
              'baseline prefix unavailable', 'baseline evidence unproved', 'resumed record unavailable',
              'resumed record identity changed', 'baseline prefix changed', 'private cleanup unconfirmed',
              'operator executable unavailable',
              'operator executable changed', 'qualification interrupted', WRAPPED_UNCONFIRMED,
              PRIVATE_PATH_TOO_LONG, PRIVATE_RENEWAL_HELD, PRIVATE_HOME_UNPROVED, NO_CHOICE, CHOICE_CHANGED)
MAX_CAPTURE = 256 * 1024
# The cases whose saved evidence is the native record itself. Each replays on every row: one session on every row
# for all of them, and per case the reserved input, the prefix digest, the turn's chain or the resumed prefix. A
# record already holds the baseline's 0.2 to 0.9 MB, so these take the record read's own bound. Every other case
# saves a launch, a screen frame or the operator's reading and keeps MAX_CAPTURE.
RECORD_CAPTURE = 4 * 1024 * 1024
RECORD_EVIDENCE = frozenset((
    'baseline-turn', 'candidate-ready', 'remote-resume', 'mixed-resume', 'wrapped-paste', 'root-turn',
    'working-queue', 'queue-settlement', 'bash-timed', 'background-stop', 'child', 'manual-compact',
    'reactive-compact', 'terminal-overload', 'usage-refusal', 'remote-cleanup', 'effort', 'model',
    'busy-watch', 'own-watch', 'bash-restart',
))


def capture_bound(name):
    """The largest evidence one observation case may save: the record bound for a record case, else MAX_CAPTURE."""
    return RECORD_CAPTURE if name in RECORD_EVIDENCE else MAX_CAPTURE


@dataclass(frozen=True)
class Sweep:
    active: bool
    next_due: float | None


@dataclass(frozen=True)
class Result:
    state: str
    stage: str
    details: tuple[str, ...] = ()
    admission: str | None = None
    usage: dict | None = field(default=None, compare=False, repr=False)


def _evidence_result(identity: str) -> Result:
    return Result(EVIDENCE_ONLY, 'complete', EVIDENCE_DETAILS, identity)


@dataclass(frozen=True)
class Capture:
    """A private observer's normalized reading and the bounded evidence it came from."""

    observation: forms.Observation
    evidence: bytes


@dataclass(frozen=True)
class CaseHold:
    name: str
    reason: str
    branches: tuple = ()  # a remote hold's (launch, branch) words: what each launch's evidence showed


def case_line(name, reason, branches=()):
    """One case of a result as the hold prints it: its reason, each launch's remote branch word where a remote hold
    has them, and the case's form as what was expected, never as if it had been observed."""
    shown = ''.join(f'; {launch} {REMOTE_BRANCH_CLASS[branch]}: {branch}' for launch, branch in branches)
    return f'{name}: {reason}{shown} (expected: {forms.BY_NAME[name].form})'


def remote_hold_branches(line, name, hold):
    """The branch words of this remote hold's line, or None when the line is not that hold. A line in the earlier
    form, '<name>: <hold> (<form>)', has none; an unknown word makes the line not this hold."""
    form = forms.BY_NAME[name].form
    prefix = f'{name}: {hold}'
    if line == f'{prefix} ({form})':
        return ()
    suffix = f' (expected: {form})'
    if not (line.startswith(prefix) and line.endswith(suffix)):
        return None
    middle = line[len(prefix):len(line) - len(suffix)]
    if not middle:
        return ()
    if not middle.startswith('; '):
        return None
    branches = []
    for part in middle[2:].split('; '):
        label, _, branch = part.partition(': ')
        launch, _, kind = label.partition(' ')
        if launch not in REMOTE_LAUNCHES or REMOTE_BRANCH_CLASS.get(branch) != kind:
            return None
        branches.append((launch, branch))
    return tuple(branches)


class Stop(Exception):
    """The transport may stop at any action boundary without retrying it."""


LAUNCH_FAILED = 'launch failed'
# Which step or check ended a start, each a fixed word: never an exception's text, a path, an argument or the
# environment. 'start' and 'restart' are the seat's own launch raising; the rest are the launch record's checks.
CAUSE_PRIVATE_SERVER = 'private server'
CAUSE_START = 'start'
CAUSE_RESTART = 'restart'
CAUSE_NO_RECORD = 'no launch record'
CAUSE_VERSION = 'version'
CAUSE_PIN = 'pin'
CAUSE_HARNESS = 'harness'
CAUSE_REMOTE_CONTROL = 'remote control'
CAUSE_RESUME = 'resume'
CAUSE_SCRATCH = 'conversation binding'
CAUSE_ARGUMENTS = 'arguments'
CAUSE_PROGRAM = 'program'
LAUNCH_CAUSES = (CAUSE_PRIVATE_SERVER, CAUSE_START, CAUSE_RESTART, CAUSE_NO_RECORD, CAUSE_VERSION, CAUSE_PIN,
                 CAUSE_HARNESS, CAUSE_REMOTE_CONTROL, CAUSE_RESUME, CAUSE_SCRATCH, CAUSE_ARGUMENTS, CAUSE_PROGRAM)
# An exception's class is kept only by one of these names; any other is 'other'.
ERROR_CLASSES = ('ShipError', 'KeyRefused', 'OSError', 'FileNotFoundError', 'FileExistsError', 'PermissionError',
                 'TimeoutError', 'TmuxError', 'TmuxNoServer', 'TmuxUnanswered', 'PrivateTmuxError', 'ValueError')
LAUNCH_CHECK = 'launch check: '  # the result detail's prefix; its value is a cause, with a class in brackets
# Every detail line a failed start can leave, exactly: a report renders only a line that is one of these.
LAUNCH_LABELS = frozenset([LAUNCH_CHECK + cause for cause in LAUNCH_CAUSES]
                          + [f'{LAUNCH_CHECK}{cause} ({name})' for cause in LAUNCH_CAUSES
                             for name in (*ERROR_CLASSES, 'other')])


def error_class(error) -> str | None:
    if error is None:
        return None
    name = type(error).__name__
    return name if name in ERROR_CLASSES else 'other'


class LaunchFailed(Stop):
    """'launch failed', with the one fixed cause that ended the start."""

    def __init__(self, cause: str, error: BaseException | None = None):
        super().__init__(LAUNCH_FAILED)
        self.cause = cause if cause in LAUNCH_CAUSES else 'other'
        self.error_class = error_class(error)

    def detail(self) -> str:
        return LAUNCH_CHECK + self.cause + (f' ({self.error_class})' if self.error_class else '')

    def fields(self) -> dict:
        return dict(cause=self.cause, error_class=self.error_class)


def _blocked(sweep, clock) -> str | None:
    try:
        reading = sweep()
        now = clock()
    except (OSError, ValueError):
        return 'sweep state unavailable'
    if (not isinstance(reading, Sweep) or type(reading.active) is not bool
            or reading.next_due is not None and (type(reading.next_due) not in (int, float)
                                                 or not math.isfinite(reading.next_due))
            or type(now) not in (int, float) or not math.isfinite(now)):
        return 'sweep state unavailable'
    if reading.active:
        return 'old sweep is running'
    if reading.next_due is not None and reading.next_due <= now + SWEEP_LEAD:
        return 'old sweep is due within five minutes'
    return None


def _publish(folder: releases.Directory, name: str, raw: bytes) -> None:
    scratch = folder.path / ('.write-' + secrets.token_hex(8))
    fd = releases._owned_file(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(fd, 0o400)
            os.fsync(fd)
        os.link(scratch, folder.path / name)
        os.fsync(folder.fd)
    finally:
        scratch.unlink()


def _entry(origin, candidate, baseline):
    return {
        'contract': forms.CONTRACT, 'candidate': candidate.receipt(),
        'baseline': {'version': baseline.version, 'sha256': baseline.sha256},
        'ship': origin.name,
    }


@dataclass(frozen=True)
class Ticket:
    step: Step
    baseline_inputs: int
    candidate_inputs: int
    children: int
    reservation: str
    clock: Callable = field(repr=False, compare=False)
    input: Callable = field(repr=False, compare=False)
    guard: Callable = field(repr=False, compare=False)
    outcome: Callable = field(default=lambda: None, repr=False, compare=False)


def reservation_bytes(step, cost, candidate, baseline):
    fields = dict(contract=forms.CONTRACT, stage=step, baseline_inputs=cost[0],
                  candidate_inputs=cost[1], children=cost[2])
    if step == Step.BASELINE_INPUT:
        from .claude_qualification_evidence import BASELINE

        fields.update(payload_sha256=hashlib.sha256(BASELINE.encode()).hexdigest(),
                      candidate=candidate.sha256, baseline=baseline.sha256)
    return forms.canonical(fields)


# What one reserved input's transport did, kept beside its reservation ticket as NN.input.json: its submit key sent,
# never sent, or begun with its outcome unknown. A reservation alone proves no submission.
INPUT_SUBMITTED = 'submitted'
INPUT_NOT_SUBMITTED = 'not submitted'
INPUT_UNCERTAIN = 'uncertain'
INPUT_STATES = (INPUT_SUBMITTED, INPUT_NOT_SUBMITTED, INPUT_UNCERTAIN)
SPENT_FIELDS = ('baseline_inputs', 'candidate_inputs', 'children')


def input_receipt_name(index):
    return f'{index:02d}.input.json'


def spend(folder: Path) -> dict:
    """What an attempt reserved and what its transport really submitted, per counter, from its own files alone: every
    reservation ticket, and each input's receipt. A reserved input whose receipt is absent, unreadable, of another
    contract or not its own ticket's is uncertain, never submitted; a child counts with its stage's input."""
    totals = {name: dict.fromkeys(('reserved', *INPUT_STATES), 0) for name in SPENT_FIELDS}
    for path in sorted(folder.iterdir()):
        name = path.name
        if not (len(name) == 7 and name.endswith('.json') and name[:2].isdigit()):
            continue
        try:
            ticket = _saved_metadata(path)
            raw = forms.canonical(ticket)  # its exact bytes: the read refuses any that are not canonical
            cost = tuple(ticket[field] for field in SPENT_FIELDS)
            if not all(type(count) is int and count >= 0 for count in cost):
                raise ValueError('invalid reservation')
        except (OSError, ValueError, TypeError, KeyError, RecursionError, releases.Held):
            raise ValueError('reservation unreadable') from None
        if not any(cost):
            continue
        state = INPUT_UNCERTAIN
        try:
            receipt = _saved_metadata(folder / input_receipt_name(int(name[:2])))
            if (receipt.keys() == {'contract', 'stage', 'reservation', 'input'}
                    and type(receipt['contract']) is int and receipt['contract'] == forms.CONTRACT
                    and receipt['reservation'] == hashlib.sha256(raw).hexdigest()
                    and receipt['stage'] == ticket['stage'] and receipt['input'] in INPUT_STATES):
                state = receipt['input']
        except (OSError, ValueError, TypeError, RecursionError, releases.Held):
            pass
        for field, count in zip(SPENT_FIELDS, cost, strict=True):
            totals[field]['reserved'] += count
            totals[field][state] += count
    return totals


def spend_sentence(totals) -> str:
    """The attempt's inputs as the hold says them: reserved, then really submitted, never sent and unknown."""
    inputs = {key: totals['baseline_inputs'][key] + totals['candidate_inputs'][key]
              for key in ('reserved', *INPUT_STATES)}
    children = totals['children']
    return (f' Inputs reserved {inputs["reserved"]}: submitted {inputs[INPUT_SUBMITTED]}, '
            f'not submitted {inputs[INPUT_NOT_SUBMITTED]}, uncertain {inputs[INPUT_UNCERTAIN]}.'
            f' Children reserved {children["reserved"]}: with a submitted input {children[INPUT_SUBMITTED]},'
            f' uncertain {children[INPUT_UNCERTAIN]}.')


class Attempt:
    def __init__(self, folder, candidate, baseline, sweep, clock):
        self.folder = folder
        self.candidate = candidate
        self.baseline = baseline
        self.sweep = sweep
        self.clock = clock
        self.observed = {}
        self.errors = {}
        self.holds = {}
        self.hold_branches = {}
        self.advisories = {}  # a phone case's own hold or rejection: kept as its advisory word, never a hold
        self.baseline_launch = self.candidate_launch = None
        self.remote_history = self.restart_binding = None
        # The grouped hold is provisional until the private context has closed.
        self.restart_pending = self.restart_end = None
        self.private = None
        self.spent = ZERO

    @contextmanager
    def reserve(self, step, cost):
        self.guard()
        spent = tuple(total + added for total, added in zip(self.spent, cost, strict=True))
        if any(total > limit for total, limit in zip(spent, LIMITS, strict=True)):
            raise Stop('input or child budget exhausted')
        index = list(Step).index(step)
        raw = reservation_bytes(step, cost, self.candidate, self.baseline)
        _publish(self.folder, f'{index:02d}.json', raw)
        self.spent = spent
        expired = False
        submitted = False
        sent = None  # the input's own outcome: None until its transport began

        def send_once(action, outcome=None):
            nonlocal submitted, sent
            if expired or submitted or sum(cost[:2]) != 1:
                raise Stop('input or child budget exhausted')
            submitted = True
            self.guard()
            sent = INPUT_UNCERTAIN
            try:
                return action()
            finally:
                try:
                    read = outcome() if outcome is not None else None
                except Exception:
                    read = None
                sent = read if read in INPUT_STATES else INPUT_UNCERTAIN

        try:
            yield Ticket(step, *cost, hashlib.sha256(raw).hexdigest(), self.clock, send_once, self.guard, lambda: sent)
        finally:
            expired = True
            if sum(cost[:2]) == 1:
                # The reservation above charged the ceiling before any transport; this receipt says what the
                # transport really did with it. One that is absent or unreadable reads as uncertain (spend()).
                with suppress(OSError, releases.Held):
                    _publish(self.folder, input_receipt_name(index), forms.canonical(dict(
                        contract=forms.CONTRACT, stage=step, reservation=hashlib.sha256(raw).hexdigest(),
                        input=sent if sent is not None else INPUT_NOT_SUBMITTED)))

    def guard(self):
        from .. import shutdown

        if shutdown.requested():
            raise Stop('service stopping')
        if reason := _blocked(self.sweep, self.clock):
            raise Stop(reason)

    def observe(self, capture, ticket):
        from .claude_qualification_evidence import matches

        step = ticket.step
        if isinstance(capture, CaseHold):
            case = forms.BY_NAME.get(capture.name)
            named = ((case.name in ('remote-resume', 'remote-cleanup') and capture.reason in REMOTE_HOLDS)
                     or (case.name == 'status-line' and capture.reason == STATUSLINE_FAILED)) if case else False
            branches = capture.branches
            fixed = (isinstance(branches, tuple) and (not branches or (case is not None and case.name in (
                'remote-resume', 'remote-cleanup'))) and all(
                isinstance(item, tuple) and len(item) == 2 and item[0] in REMOTE_LAUNCHES and item[1] in REMOTE_BRANCHES
                for item in branches))
            if (case is None or case.step != step or not named or not fixed or case.name in self.observed
                    or case.name in self.holds or case.name in self.advisories):
                raise Stop('malformed observation')
            if case.name in forms.ADVISORY:
                self.advisories[case.name] = capture.reason  # a phone check, failed or unproved, never holds
                return
            self.holds[case.name] = capture.reason
            self.hold_branches[case.name] = branches
            return
        if not isinstance(capture, Capture):
            raise Stop('malformed observation')
        item = capture.observation
        if not isinstance(item, forms.Observation) or not isinstance(item.name, str):
            raise Stop('malformed observation')
        case = forms.BY_NAME.get(item.name)
        if case is None:
            raise Stop('undeclared observation case')
        if (item.name == 'bash-restart' and self.restart_pending is not None
                or item.name in self.observed or item.name in self.errors or item.name in self.holds
                or item.name in self.advisories):
            if item.name in forms.ADVISORY:
                self.observed.pop(item.name, None)  # a phone case seen twice is never passed
            self.reject(item.name, 'duplicate observation')
            return
        grouped = forms.grouped_case(case.name, self.candidate.version)
        if (grouped or item.source == forms.NATIVE) and step != case.step:
            self.reject(item.name, 'native observation arrived in the wrong stage')
            return
        if item.source != (forms.EXCLUDED if grouped else forms.NATIVE):
            self.reject(item.name, 'native evidence differs from the contract' if grouped
                        else 'prior evidence must be supplied before launch')
            return
        artifact = self.baseline if case.step in forms.BASELINE_STEPS else self.candidate
        if reason := forms.difference(case, item, artifact):
            self.reject(item.name, reason)
        elif (not isinstance(capture.evidence, bytes) or not 0 < len(capture.evidence) <= capture_bound(item.name)
              or hashlib.sha256(capture.evidence).hexdigest() != item.evidence):
            self.reject(item.name, 'evidence bytes do not match the reported digest')
        elif not matches(case, artifact, capture.evidence, baseline=self.baseline):
            self.reject(item.name, 'native evidence differs from the contract')
        elif not self.bound(case, capture.evidence, ticket):
            self.reject(item.name, 'native evidence is not bound to the accepted launch and reservation')
        elif grouped:
            from .claude_qualification_evidence import RESTART_INPUT, record_boundary

            data = json.loads(capture.evidence)
            pair = data['before'], data['launch'], data['restart_prefix']
            self.restart_pending = item, dict(
                binding=pair, capture=item.evidence, record=record_boundary(data['record'].encode()),
                pane=data['before']['pane'], reservation=ticket.reservation,
                payload=hashlib.sha256(RESTART_INPUT.encode()).hexdigest(),
                ended=dict(format=2, launch=data['launch']['at'], pid=data['launch']['pid'],
                           start=data['launch']['start']),
                events=['loaded', 'pasted', 'submitted', 'exited', 'retired', 'closed'])
        else:
            self.observed[item.name] = forms.Observation(case.name, artifact.version, artifact.sha256,
                                                        forms.NATIVE, case.form, item.evidence)

    def reject(self, name, reason):
        """A case's rejected evidence. A phone case's stays its advisory word (forms.ADVISORY): it never holds."""
        if name in forms.ADVISORY:
            self.advisories.setdefault(name, reason)
        else:
            self.errors[name] = reason

    def bound(self, case, raw, ticket):
        launch_bound = ('candidate-pin', 'remote-resume', 'remote-cleanup', 'bash-restart')
        if case.step not in forms.BASELINE_STEPS and case.name not in launch_bound:
            return True
        data = json.loads(raw)
        if case.name == 'baseline-pin':
            self.baseline_launch = data['launch']
            return True
        if case.name == 'candidate-pin':
            self.candidate_launch = data['launch']
            return True
        if case.name == 'remote-resume':
            from .claude_qualification_evidence import resume_history

            if data['launch'] != self.candidate_launch or data['baseline_remote']['launch'] != self.baseline_launch:
                return False
            if 'prefix' in data:
                self.remote_history = resume_history(data)
            return True
        if case.name == 'remote-cleanup':
            if 'history' not in data:
                # A grouped restart always has a binding, even without a remote history.
                return (self.remote_history is None and data['launch'] == self.candidate_launch
                        and (self.restart_binding is None or self.restart_pending is not None
                             and self.restart_binding == self.restart_pending[1]['binding']))
            return (self.remote_history is not None and data['history'] == self.remote_history
                    and self.restart_binding == (self.remote_history['launch'], data['launch'], data['restart_prefix'])
                    and self.candidate_launch in (self.remote_history['launch'], data['launch']))
        if case.name == 'bash-restart':
            # The same-version restart's own launch replaces the candidate's for every later case.
            if forms.grouped_case(case.name, self.candidate.version) and (
                    data['submission']['reservation'] != ticket.reservation or ticket.outcome() != INPUT_SUBMITTED):
                return False
            if data['before'] != self.candidate_launch:
                return False
            self.candidate_launch = data['launch']
            return True
        if data['launch'] != self.baseline_launch:
            return False
        return case.name != 'baseline-turn' or data['submission']['reservation'] == ticket.reservation

    def prior(self, runtime, receipts):
        for name, digest in receipts.items():
            case = forms.BY_NAME[name]
            artifact = self.baseline if case.step in forms.BASELINE_STEPS else self.candidate
            item = read_witness(runtime, case, artifact, digest)
            if item is None:
                self.errors[name] = 'same-digest witness receipt is unavailable or mismatched'
            else:
                self.observed[name] = item

    def collect(self, transport, stage):
        required = {
            Step.BASELINE_INPUT: ('baseline-pin', 'baseline-ready'),
            Step.CANDIDATE_RESUME: ('baseline-pin', 'baseline-ready', 'baseline-turn'),
        }.get(stage, ())
        if any(name not in self.observed for name in required):
            raise Stop('baseline evidence unproved')
        if self.restart_pending is not None and getattr(transport, 'restart_end', None) is not None:
            raise Stop(GROUPED_UNPROVED)  # the collector cannot have closed before the CLOSE ticket
        cost = COSTS.get(stage, ZERO)
        with self.reserve(stage, cost) as ticket:
            for item in transport.measure(ticket):
                if (isinstance(item, Capture) and isinstance(item.observation, forms.Observation)
                        and isinstance(item.observation.name, str)
                        and (prior := self.observed.get(item.observation.name)) is not None
                        and prior.source == forms.WITNESS):
                    continue
                self.observe(item, ticket)
            if stage == Step.CANDIDATE_RESTART:
                # The launch comes from the restart stage, never from the later cleanup capture.
                self.restart_binding = getattr(transport, 'restart_binding', None)
                if self.restart_pending is not None and (
                        self.restart_binding != self.restart_pending[1]['binding']
                        or getattr(transport, 'restart_end', None) is not None):
                    raise Stop(GROUPED_UNPROVED)
            elif stage == Step.CLOSE and self.restart_pending is not None:
                self.restart_end = getattr(transport, 'restart_end', None)

    def finish_restart(self, transport):
        """Only after CLOSE and a successful private context exit. Compare the collector's
        independent teardown receipt to the exact capture and this attempt's saved authority.
        Nothing here can manufacture a missing observation or a missing submit receipt.
        """
        if self.restart_pending is None:
            return
        item, expected = self.restart_pending
        operator = self.observed.get('operator-program')
        if (operator is None or self.errors or not isinstance(self.restart_end, bytes)
                or self.restart_end != getattr(transport, 'restart_end', None)
                or self.restart_binding != expected['binding'] or self.candidate_launch != expected['binding'][1]
                or getattr(transport, 'restart_binding', None) != self.restart_binding):
            raise Stop(GROUPED_UNPROVED)
        restart = Step.CANDIDATE_RESTART
        index = list(Step).index(restart)
        reserved = reservation_bytes(restart, COSTS[restart], self.candidate, self.baseline)
        digest = hashlib.sha256(reserved).hexdigest()
        receipt = dict(contract=forms.CONTRACT, stage=restart, reservation=digest, input=INPUT_SUBMITTED)
        final = forms.canonical(expected | dict(operator=operator.evidence))
        try:
            def saved(name):
                return forms.canonical(_saved_metadata(self.folder.path / name))

            if (self.restart_end != final or digest != expected['reservation']
                    or saved(f'{index:02d}.json') != reserved
                    or saved(input_receipt_name(index)) != forms.canonical(receipt)
                    or saved(f'{list(Step).index(Step.CLOSE):02d}.json') != reservation_bytes(
                        Step.CLOSE, ZERO, self.candidate, self.baseline)):
                raise Stop(GROUPED_UNPROVED)
        except (OSError, TypeError, ValueError, RecursionError, releases.Held):
            raise Stop(GROUPED_UNPROVED) from None
        self.observed[item.name] = replace(item, evidence=hashlib.sha256(final).hexdigest())
        self.restart_pending = None

    def exclude(self):
        """The approved exclusions (forms.EXCLUSIONS), only where nothing observed the case: a native or witnessed
        observation of an excluded form stands as itself."""
        for name in forms.EXCLUSIONS:
            if name not in self.observed and name not in self.errors and name not in self.holds:
                self.observed[name] = forms.excluded(name, self.candidate)
        for name in forms.ADVISORY:  # recorded as advisory where nothing observed it natively: never as passed
            if name not in self.observed:
                self.observed[name] = forms.advised(name, self.candidate)

    def missing(self):
        """Cases still unproved, in contract order. An error, then an explicit hold, is that reason. An unobserved
        name in the shared table forms.EXCLUSIONS is that exclusion. Every other unobserved case is missing evidence.
        An observed case stands as itself and is named here only when its observation was rejected."""
        def reason(name):
            if name in self.errors:
                return self.errors[name], ()
            if name in self.holds:
                return self.holds[name], self.hold_branches.get(name, ())
            if name in forms.EXCLUSIONS:
                return forms.EXCLUDED, ()
            if name in forms.ADVISORY and name in self.advisories:  # a phone check that failed: advisory, never held
                return f'{forms.ADVISED}: {advisory_reason(self.advisories[name])}', ()
            # Never attempted (a phone case included, before the attempt ends and exclude() records it as advisory):
            # the same bytes as ever, which the held preparation's details and its reviewed retry compare exactly.
            return 'missing observation', ()

        return tuple(case_line(case.name, *reason(case.name))
                     for case in forms.CASES if case.name not in self.observed or case.name in self.errors)

    def remote_holds(self):
        return tuple(case_line(name, reason, self.hold_branches.get(name, ())) for name, reason in self.holds.items())

    def rejects(self):
        return tuple(case_line(case.name, self.errors[case.name]) for case in forms.CASES if case.name in self.errors)


def _terminal(folder, result):
    if result.state == EVIDENCE_ONLY:
        (folder.path / RECORD_SHAPES).unlink(missing_ok=True)
    if result.usage is None:
        result = replace(result, usage=meter.unmeasured())
    _publish(folder, 'result.json', forms.canonical({
        'usage': result.usage,
        'contract': forms.CONTRACT,
        'state': result.state, 'stage': result.stage, 'details': result.details, 'admission': result.admission,
    }))
    return result


ADVISORY_RECORD = 'advisory.json'
ADVISORY_FAILED = 'failed'  # a phone case's failure whose reason is none of the fixed words below
# The fixed words a phone case's failure is kept and reported by: the remote holds, and the attempt's own rejections
# of evidence (Attempt.observe, forms.difference). Nothing else a capture or a record carries is ever kept or posted.
ADVISORY_REASONS = frozenset((
    *REMOTE_HOLDS, 'duplicate observation', 'native observation arrived in the wrong stage',
    'prior evidence must be supplied before launch', 'evidence bytes do not match the reported digest',
    'native evidence differs from the contract', 'native evidence is not bound to the accepted launch and reservation',
    'executable identity differs', 'evidence source is not allowed', 'observed form differs',
    'evidence digest is missing or invalid', 'advisory record is not approved for this case',
    'advisory record differs from the contract'))


def advisory_reason(reason) -> str:
    """A phone case's failure in fixed words alone: the reason itself where it is one of ADVISORY_REASONS."""
    return reason if isinstance(reason, str) and reason in ADVISORY_REASONS else ADVISORY_FAILED


def advisory_record(advisories) -> bytes | None:
    """What an attempt keeps of its phone cases' failures: each failed case by its fixed reason (advisory_reason), or
    None where none failed. Its absence says only that no failure was recorded, never that no check was attempted:
    the file is written only for a failure, and a write that fails is not retried. A file that is never written
    changes no earlier folder, shape or replay."""
    failed = {name: advisory_reason(reason) for name, reason in advisories.items() if name in forms.ADVISORY}
    return forms.canonical({'contract': forms.CONTRACT, 'failed': failed}) if failed else None


def _measure(runtime, folder, candidate, baseline, *, prior, transport, executable, sweep, clock):
    artifact = forms.Artifact(candidate.version, candidate.sha256)
    state = Attempt(folder, artifact, baseline, sweep, clock)
    result = _collect(state, runtime, candidate, baseline, prior, transport, executable)
    if (raw := advisory_record(state.advisories)) is not None:
        with suppress(OSError, releases.Held):  # a record that cannot be written changes no outcome
            _publish(folder, ADVISORY_RECORD, raw)
    # The close step or the context's unwind has now sampled the disposable seat.
    try:
        usage = state.private.usage
        if meter.valid(usage):
            return replace(result, usage=usage)
    except Exception:
        pass  # an absent or failed meter cannot change the qualification outcome
    return replace(result, usage=meter.unmeasured())


def _collect(state, runtime, candidate, baseline, prior, transport, executable):
    artifact = state.candidate
    sweep, clock = state.sweep, state.clock
    stage = 'prior evidence'
    try:
        state.prior(runtime, prior or {})
        if errors := state.rejects():
            return Result('held', stage, errors)
        if reason := _blocked(sweep, clock):
            return Result('held', 'preflight', (reason,))
        stage = 'private preparation'
        with transport(candidate, executable) as private:
            state.private = private
            for step in Step:
                stage = step.value
                # Prior same-digest evidence can settle a paid stage.
                # Otherwise the budget charges it before the transport acts.
                cases = [case for case in forms.CASES if case.step == step]
                if step in (Step.CANDIDATE_TASK, Step.CANDIDATE_COMPACT) and all(
                        case.name in state.observed for case in cases):
                    continue
                state.collect(private, step)
                if errors := state.rejects():
                    return Result('held', stage, (*errors, *state.remote_holds()))
        state.finish_restart(private)
    except Stop as error:
        reason = str(error)
        reasons = (reason if reason in SAFE_STOPS else 'witness held',)
        if isinstance(error, LaunchFailed):
            reasons += (error.detail(),)  # which check ended the start, by its fixed word
        previous = error.__cause__ or error.__context__
        if (reason == PRIVATE_RENEWAL_HELD or stage == Step.BASELINE_INPUT) and isinstance(previous, Stop):
            # The cleanup's hold names itself first; retain the reason that began the cleanup.
            earlier = str(previous)
            reasons += (earlier if earlier in SAFE_STOPS else 'witness held',)
        return Result('held', stage, (*reasons, *state.missing()))
    except Exception as error:
        reasons = ('private transport failed',)
        previous = error.__cause__ or error.__context__
        if stage == Step.BASELINE_INPUT and isinstance(previous, Stop):
            earlier = str(previous)
            if earlier in SAFE_STOPS:
                reasons += (earlier,)
        return Result('held', stage, (*reasons, *state.missing()))

    state.exclude()
    if missing := state.missing():
        return Result('held', 'evidence', missing)
    admission = forms.Admission(artifact, baseline, candidate.manifest_sha256,
                                tuple(state.observed[case.name] for case in forms.CASES))
    _publish(state.folder, 'admission.json', admission.encoded())
    return _evidence_result(admission.identity)


def qualify(origin, *, digest: str, sweep, clock, transport, prior=None) -> Result:
    """Check the current receipt and own one attempt at the named digest.

    The transport is a context manager for an isolated disposable ship. It
    receives only a verified executable and the candidate descriptor. Each
    measure call receives one persisted ticket. Cleanup runs on every exit.
    The coordinator never schedules itself and never retries a claimed digest.
    """
    if not forms.valid_digest(digest):
        return Result('held', 'preflight', ('invalid candidate digest',))
    try:
        candidate = releases.staged_candidate(origin.runtime)
        if candidate is None or candidate.sha256 != digest:
            return Result('held', 'preflight', ('candidate is not the verified pending release',))
        pin = origin.program_pins.get(forms.PROGRAM)
        baseline = forms.Artifact(releases._active_version(pin), pin.sha256)
        if (releases._version_parts(candidate.version) <= releases._version_parts(baseline.version)
                or baseline.sha256 == candidate.sha256):
            return Result('held', 'preflight', ('candidate must be newer than the baseline and have a different digest',))
        if os.path.lexists(forms.location(origin.runtime, digest) / 'started.json'):
            return Result('already attempted', 'preflight', ('consult the saved qualification',))
        # Before the claim: a declaration whose form the private ship cannot carry, or no subscription with room,
        # spends no attempt.
        try:
            private_declaration(origin, candidate, forms.location(origin.runtime, digest) / 'private')
            choose_subscription(origin)
        except PrivateForm as refusal:
            return Result('held', 'preflight', (str(refusal),))
        if reason := _blocked(sweep, clock):
            return Result('deferred', 'preflight', (reason,))
        with releases._directory(origin.runtime) as root, releases._state_folder(root) as source:
            with releases._directory(source.path / 'qualifications', 0o700, create_in=source) as parent:
                lock = releases._owned_file(parent.path / 'attempt.lock', os.O_RDWR | os.O_CREAT, 0o600)
                try:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return Result('deferred', 'preflight', ('qualification already running',))
                    with releases._directory(parent.path / digest, 0o700, create_in=parent) as folder:
                        if os.path.lexists(folder.path / 'started.json'):
                            return Result('already attempted', 'preflight', ('consult the saved qualification',))
                        pin.verified()
                        with releases.verified_executable(origin.runtime, candidate) as executable:
                            if reason := _blocked(sweep, clock):
                                return Result('deferred', 'preflight', (reason,))
                            try:
                                choice = choose_subscription(origin)  # read again at the claim itself
                            except PrivateForm as refusal:
                                return Result('held', 'preflight', (str(refusal),))
                            _publish(folder, 'started.json', forms.canonical(_entry(origin, candidate, baseline)))
                            _record_choice(folder, choice)
                            with chosen(choice, folder.path / SUBSCRIPTION):
                                result = _measure(origin.runtime, folder, candidate, baseline, prior=prior,
                                                  transport=transport, executable=executable, sweep=sweep,
                                                  clock=clock)
                            return _terminal(folder, result)
                finally:
                    os.close(lock)
    except (OSError, releases.Held, ValueError, ProgramPinError):
        return Result('held', 'storage', ('verified artifact or qualification storage unavailable',))


def ordinary_statusline(pool_name: str) -> list[str]:
    """The ordinary footer command, as the Claude adapter gives every seat (ClaudeHarness.build_home)."""
    from . import claude_statusline
    return [sys.executable, '-I', '-S', str(Path(claude_statusline.__file__).resolve()),
            f'{claude_statusline.LAUNCH_POOL}{pool_name}']


class PrivateForm(ValueError):
    """The ship declares its program in a form the private ship cannot carry; named before any attempt is claimed."""


NO_PRIVATE_POOL = 'no Claude subscription pool with a sign-in folder declared'


def private_declaration(origin, candidate, folder: Path):
    """The private ship's baseline pin and the candidate's staging path, from the declaration alone.

    The baseline keeps the origin's own form, a flat file or a release-directory bundle, at the same path below
    runtime/programs. The private ship declares no admission and no candidate of the origin's: it runs the
    baseline artifact, then the verified candidate staged flat beside it. Its pool is the attempt's one recorded
    choice (choose_subscription), never chosen here; a ship with no compatible subscription is refused here all
    the same. A form it cannot carry raises PrivateForm; qualify asks before the claim.
    """
    baseline = origin.program_pins.get(forms.PROGRAM)
    if baseline is None:
        raise PrivateForm('no baseline program pin declared')
    pin = replace(baseline.for_ship(folder), admission_sha256=None)
    target = folder / 'runtime' / 'programs' / f'{forms.PROGRAM}-{candidate.version}'
    if target in (pin.path, pin.bundle):
        raise PrivateForm("baseline pin is declared at the candidate's staging path")
    if not _subscriptions(origin):
        raise PrivateForm(NO_PRIVATE_POOL)
    return pin, target


# ---- the subscription an attempt runs on --------------------------------------------------------------------------
#
# Every attempt, the service's own and each reviewed one, runs on one Claude subscription, chosen from the origin's
# ledger before its claim and again under the attempt lock just before it: every compatible subscription in
# declaration order is read, in one read of the book, by the predicate a running seat's move at a limit reads
# (quota.current_walled: the pool's walls and the refusals charged to it, under the paying provider's model scope),
# with room_known and a current reading of every window that could wall it besides (_pool_state). Any allowance that
# cannot be known refuses, even where another has room; all spent refuses; neither claims anything. The first with
# room is taken. Never a key.
#
# The choice is published after the claim, as subscription.json, so an interruption between the two publications
# leaves a claim without it (an interrupted attempt, settled so) and never a side file before a claim. The choice
# itself travels to the private seat in memory, once; the seat refuses to start when the published record is not
# exactly that choice, so a changed or missing file stops the attempt and never switches its subscription.

SUBSCRIPTION = 'subscription.json'
ALL_SPENT = 'every Claude subscription is spent'
ALLOWANCE_UNKNOWN = "a Claude subscription's allowance is unknown"
LEDGER_UNREADABLE = 'the ledger cannot be read'
ROOM, SPENT, UNKNOWN = 'room', 'spent', 'unknown'
CHOICE_SEAT = 'release-check'  # the private seat's own name is drawn at its start; no refusal is charged to it


class NoRoom(PrivateForm):
    """No subscription may be chosen now: every one spent, one unknown, or the book unreadable. Nothing is claimed."""


@dataclass(frozen=True)
class Choice:
    pool: str
    considered: tuple[tuple[str, str], ...]  # every compatible subscription in declaration order, by a fixed word

    def encoded(self) -> bytes:
        return forms.canonical({'contract': forms.CONTRACT, 'pool': self.pool,
                                'considered': [list(item) for item in self.considered]})


def _subscriptions(origin) -> dict:
    """The compatible Claude subscriptions, in declaration order: a sign-in folder, no key, accepted by the adapter."""
    from .. import keyfile
    from .claude import ClaudeHarness

    harness = ClaudeHarness()
    return {name: pool for name, pool in getattr(origin, 'pools', {}).items()
            if pool.kind == 'subscription' and pool.config_dir is not None
            and getattr(pool, 'paid_by_key', None) is False and keyfile.accepts(harness, pool) is None}


def _scope(origin, name):
    """The model scope quota.model_scope gives a seat on this pool whose declaration names no model, as the private
    seat's does: the paying provider's adapter where it scopes its quota, else none."""
    from .. import harness as harnesses, quota

    reader = harnesses.native_for(origin.pools[name].provider)
    if not (reader.model_scoped_usage or reader.model_scoped_quota):
        return None
    return quota.ModelScope(name, reader, None)


def _window_unknown(reading, scope, name, now) -> bool:
    """Whether one blocking usage window could wall this seat and the book cannot say: one that applies without a
    current reading, or one whose model scope cannot be placed (a grouped window, the seat's model undeclared) that
    reads spent or not current. A grouped window with room walls no model, so it leaves nothing unknown."""
    from ..quota import window_applies

    applies = window_applies(scope, name, reading.group)
    if applies is False:
        return False
    current = reading.complete and reading.current(now)
    if applies is True:
        return not current
    return not current or reading.used is None or reading.used >= 1.0


def _pool_state(book, origin, name, now) -> str:
    """'spent' by the walls and refusals a running seat's move reads (quota.current_walled: Ledger.walled and
    Quotas.blocked under the pool's scope); else 'unknown' where no usage window that applies to it (a general
    allowance) was read, a refusal's scope cannot be placed (room_known), a usage window could wall it unseen
    (_window_unknown: an applicable one without a current, complete reading free of error, or a group of uncertain
    applicability read spent or not fresh), or its stored timing is invalid. Only the check's own choice reads this:
    no seat's policy, private model or production move changes."""
    scope = _scope(origin, name)
    if book.walled(name, origin, scope=scope) or book.quota.blocked(CHOICE_SEAT, name, scope=scope) is not None:
        return SPENT
    from ..quota import window_applies

    readings = [reading for reading in book.usage.rows(name) if reading.blocks]
    general = [reading for reading in readings if window_applies(scope, name, reading.group) is True]
    if (not general or any(_window_unknown(reading, scope, name, now) for reading in readings)
            or not book.quota.room_known(name, scope=scope) or book.quota.pacing_error(name, now=now) is not None):
        return UNKNOWN  # no current, complete reading of an allowance that applies, or one that could wall it unseen
    return ROOM


def choose_subscription(origin) -> Choice:
    """The first compatible subscription with room, every one read first in one read of the origin's ledger."""
    import sqlite3
    from datetime import UTC, datetime
    from ..ledger import Ledger

    names = list(_subscriptions(origin))
    if not names:
        raise PrivateForm(NO_PRIVATE_POOL)
    try:
        book = Ledger.reading(origin.runtime / 'ledger.sqlite')
        if book is None:
            raise NoRoom(LEDGER_UNREADABLE)
        with book:
            book.db.execute('BEGIN')  # one snapshot for every pool
            try:
                now = datetime.now(UTC)
                states = tuple((name, _pool_state(book, origin, name, now)) for name in names)
            finally:
                book.db.rollback()
    except NoRoom:
        raise
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, ShipError):
        raise NoRoom(LEDGER_UNREADABLE) from None
    if any(state == UNKNOWN for _, state in states):
        raise NoRoom(ALLOWANCE_UNKNOWN)
    pool = next((name for name, state in states if state == ROOM), None)
    if pool is None:
        raise NoRoom(ALL_SPENT)
    return Choice(pool, states)


_CHOSEN = ContextVar('claude_qualification_choice', default=None)


@contextmanager
def chosen(choice: Choice, record: Path):
    """The attempt's one choice, for its private seat, with the path of the record published for it."""
    token = _CHOSEN.set((choice, record))
    try:
        yield
    finally:
        _CHOSEN.reset(token)


def _record_choice(folder, choice):
    """Published after the claim and before any launch (see above)."""
    _publish(folder, SUBSCRIPTION, choice.encoded())


def chosen_pool(origin):
    """The declared pool of the attempt's choice, only when its published record is exactly that choice."""
    held = _CHOSEN.get()
    if held is None:
        raise Stop(NO_CHOICE)
    choice, record = held
    try:
        fd = releases._owned_file(record, releases.FILE_READ, 0o400)
        with os.fdopen(fd, 'rb') as stream:
            raw = stream.read(forms.METADATA_LIMIT + 1)
    except (OSError, releases.Held, ValueError):
        raise Stop(CHOICE_CHANGED) from None
    pool = _subscriptions(origin).get(choice.pool)
    if raw != choice.encoded() or pool is None:
        raise Stop(CHOICE_CHANGED)
    return pool


@contextmanager
def private_seat(origin, candidate, executable, *, tmux, folder: Path, geometry=None):
    """Prepare the seat for a separately authorized collector.

    The caller owns the private server and the disposable folder and calls
    the ordinary seat/door operations with each ticket. This helper never
    starts a program or submits input. The baseline keeps the origin's form,
    a file or a bundle, through the shared staging path; the candidate has a
    flat filename (private_declaration).
    """
    from .. import pool_fence, ship as shipmod
    from ..seat import temporary_seat

    private_runtime = forms.location(origin.runtime, candidate.sha256)
    within_origin = folder.resolve().is_relative_to(origin.folder.resolve())
    if (not tmux._private or tmux._owned is None or tmux._closed
            or within_origin and not folder.resolve().is_relative_to(private_runtime)):
        raise ValueError('qualification needs a creator-owned private server and a disposable folder')
    try:
        pin, target = private_declaration(origin, candidate, folder)
    except PrivateForm as refusal:
        # Only a declaration changed since qualify's check before the claim reaches here.
        if str(refusal) == NO_PRIVATE_POOL:
            raise Stop('sign-in required') from None
        raise
    pool = chosen_pool(origin)  # the attempt's one choice, as recorded; never chosen again here
    folder.mkdir(mode=0o700)
    workspace = folder / 'workspace'
    workspace.mkdir(mode=0o700)
    # A fenced origin's pool is its staged folder: the private ship shares it as written, and is bound below.
    fenced = pool_fence.root_of(origin.folder) is not None
    config_dir = os.path.abspath(pool.config_dir) if fenced else str(pool.config_dir.resolve())
    declaration = ''
    for table, values in (
        ('ship', {'name': folder.name, 'workspace': str(workspace)}),
        (f'pools.{pool.name}', {'provider': pool.provider, 'config_dir': config_dir}),
        (f'programs.{forms.PROGRAM}', {'path': str(pin.path.relative_to(folder)), 'sha256': pin.sha256}),
    ):
        for key, value in values.items():
            declaration = shipmod.edit(declaration, table, key, value)
    (folder / 'ship.toml').write_text(declaration)
    if fenced:
        # Before any seat or server of it starts: renewals carry to the origin's live sign-in, and the origin's lease
        # ends this ship's private server and seat programs too.
        pool_fence.bind_nested(origin.folder, folder, [pool.name], socket=tmux.socket)
    copied = shipmod.load(folder)
    shipmod.stage_program_artifact(origin, copied, forms.PROGRAM)
    with target.open('xb') as out:
        shutil.copyfileobj(executable, out)
        os.fchmod(out.fileno(), 0o500)
    selected = shipmod.ProgramPin(forms.PROGRAM, target, candidate.sha256)
    selected.verified()
    token = secrets.token_hex(4)
    hook = Path(__file__).with_name('claude_qualification_hook.py')
    from .claude_qualification_hook import STATUSLINE
    settings = {'hooks': {'PreToolUse': [{'hooks': [{'type': 'command', 'timeout': 5,
                  # the brief's own absolute watch, rendered as standing.py renders the brief (seat_command)
                  'command': shlex.join([sys.executable, '-I', str(hook), str(workspace),
                                         qd_command(copied.folder, 'inbox', '--wait')])}]}]},
                # This throwaway's settings alone: its footer runs the ordinary renderer through the wrapper, which
                # keeps the callback's fields for the status-line case and changes nothing it draws.
                'statusLine': {'type': 'command', 'refreshInterval': 30, 'command': shlex.join(
                    [sys.executable, '-I', str(hook), STATUSLINE, str(workspace), '--',
                     *ordinary_statusline(pool.name)])}}
    spec = shipmod.SeatSpec(f'release-check-{token}', f'qd-release-check-{token}', 'worker',
                            forms.PROGRAM, (pool.name,), persona=f'qd-release-check-{token}', cwd=workspace,
                            remote_control=False, settings=settings)  # no phone link
    # Qualification uses the normal crew door and its own temporary watch.
    with temporary_seat(copied, tmux, spec, [], 'release qualification', check_inbox=True, check_watch=True) as seat:
        if geometry is not None:
            width, height = geometry
            tmux.run('set-option', '-t', f'={spec.session}:', 'default-size', f'{width}x{height}')
        yield PrivateSeat(seat, selected)


# The placeholder window's name: the one a new session opens on, which a seat's window closes once it exists
# (Tmux.new_window). Measured on retry 2 of 2.1.333: restarting the seat closed the session's only window, so tmux
# ended the session and the server with it, and the candidate opened in a new session at tmux's own 80x24 instead of
# the session's 120x50, where the evidence refuses every frame for its size.
PLACEHOLDER = 'qd'


@contextmanager
def no_opening(seat):
    """Every launch of the release check carries no opening: it reserves no input for one. The seat's own plan calls
    this guard with the opening it finally planned, file fallback included, before any window opens, so a message
    that arrives after the preview (first_message) stops the launch instead of reaching the program."""
    def guard(opening):
        if opening is not None:
            raise Stop(UNRESERVED_OPENING)

    seat.opening_guard = guard
    try:
        yield
    finally:
        seat.opening_guard = None


@contextmanager
def held_session(seat):
    """Keep the seat's session, and the geometry it holds, across the seat's restart: a placeholder window opened in
    it before the restart closes the seat's own window. The seat's next window closes it as it opens; whatever the
    restart did, any placeholder still there is closed afterwards, by its exact window name and its own pane id
    (never a name target, which tmux would also match as a prefix of the seat's own window)."""
    title = seat.session.title

    def release():
        for pane in seat.tmux.panes(title):
            if pane.window == PLACEHOLDER:
                seat.tmux.run('kill-window', '-t', pane.id)

    seat.tmux.run('new-window', '-d', '-t', f'={title}:', '-n', PLACEHOLDER, 'cat')
    try:
        yield
    except BaseException:
        try:
            release()
        except Exception:
            pass  # the restart's own failure is the one reported; the session's teardown ends what is left
        raise
    release()


@dataclass(frozen=True)
class PrivateSeat:
    baseline: object
    candidate_pin: object

    def start(self):
        """Start the baseline through the normal temporary seat entry point."""
        from ..tmux import TmuxError

        try:
            if self.baseline.first_message()[0] is not None:
                raise Stop(UNRESERVED_OPENING)
            with no_opening(self.baseline):
                self.baseline.up(resume=False)
        except (OSError, ShipError, TmuxError) as error:
            raise LaunchFailed(CAUSE_START, error) from None
        return self.baseline

    def resume(self):
        """Change the disposable declaration, then resume the same seat normally."""
        from .. import durable, ship as shipmod
        from ..seat import Seat
        from ..tmux import TmuxError

        origin = self.baseline.ship
        section = f'programs.{forms.PROGRAM}'
        text = shipmod.edit(origin.file.read_text(), section, 'path', str(self.candidate_pin.path.relative_to(origin.folder)))
        text = shipmod.edit(text, section, 'sha256', self.candidate_pin.sha256)
        durable.replace_file(origin.file, text)
        declared = shipmod.load(origin.folder)
        resumed = Seat(replace(origin, program_pins=declared.program_pins), self.baseline.spec, self.baseline.tmux)
        try:
            record = self.baseline.record()
            target = resumed.harness.session_id(record) if record is not None else None
            if not target or resumed.first_message(resume_id=target)[0] is not None:
                raise Stop(UNRESERVED_OPENING)
            with held_session(self.baseline), no_opening(resumed):
                resumed.restart(strict=(forms.PROGRAM, self.candidate_pin.sha256))
        except (OSError, ShipError, TmuxError) as error:
            raise LaunchFailed(CAUSE_RESTART, error) from None
        return resumed



def _saved_metadata(path):
    fd = releases._owned_file(path, releases.FILE_READ, 0o400)
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(forms.METADATA_LIMIT + 1)
    if len(raw) > forms.METADATA_LIMIT:
        raise ValueError('oversized qualification receipt')
    fields = json.loads(raw)
    if not isinstance(fields, dict) or forms.canonical(fields) != raw:
        raise ValueError('invalid qualification receipt')
    return fields



def saved_result(runtime: Path, digest: str, *, attempt: int = 1) -> Result | None:
    """Read a terminal result or report a claim left without one: the first attempt's, or its reviewed retry's."""
    folder = forms.location(runtime, digest, attempt)
    if not os.path.lexists(folder / 'started.json'):
        return None
    try:
        claim = _saved_metadata(folder / 'started.json')
        if claim.get('contract') != forms.CONTRACT:
            return Result('held', 'storage', ('earlier qualification receipt; no automatic retry',))
    except (OSError, ValueError, TypeError, RecursionError, releases.Held):
        return Result('held', 'storage', ('qualification claim unreadable',))
    try:
        fields = _saved_metadata(folder / 'result.json')
        if (not _result_keys(fields) or fields.get('contract') != forms.CONTRACT
                or fields['state'] not in ('held', EVIDENCE_ONLY)
                or not isinstance(fields['stage'], str)
                or not isinstance(fields['details'], list) or not all(isinstance(item, str) for item in fields['details'])):
            raise ValueError('invalid outcome')
        if fields['state'] == EVIDENCE_ONLY:
            if forms.read(runtime, digest, fields['admission'], attempt=attempt) is None:
                raise ValueError('invalid evidence')
            return replace(_evidence_result(fields['admission']), usage=fields.get('usage'))
        return Result(fields['state'], fields['stage'], tuple(fields['details']), fields['admission'], fields.get('usage'))
    except FileNotFoundError:
        # A stop after evidence publication can leave the status result absent.
        try:
            fd = releases._owned_file(folder / 'admission.json', releases.FILE_READ, 0o400)
            with os.fdopen(fd, 'rb') as stream:
                raw = stream.read(forms.METADATA_LIMIT + 1)
            identity = hashlib.sha256(raw).hexdigest()
            if len(raw) <= forms.METADATA_LIMIT and forms.read(runtime, digest, identity, attempt=attempt) is not None:
                return _evidence_result(identity)
        except (OSError, releases.Held):
            pass
        return Result('claimed', 'incomplete', ('awaiting a result or interrupted; no automatic retry',))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, releases.Held):
        return Result('held', 'storage', ('qualification result unreadable',))


@dataclass(frozen=True)
class Declaration:
    sweep_timer: str
    captain: str
    desk: str
    witnesses: dict[str, str]


def declaration(table, seats):
    from ..unit_hold import valid_unit

    if table is None:
        return None
    if not isinstance(table, dict) or table.keys() - {'sweep_timer', 'captain', 'desk', 'witnesses'}:
        raise ShipError('invalid release_qualification declaration')
    timer, captain, desk = (table.get(name) for name in ('sweep_timer', 'captain', 'desk'))
    witnesses = table.get('witnesses', {})
    if (not valid_unit(timer) or not timer.endswith('.timer')
            or not isinstance(captain, str) or not isinstance(desk, str)
            or captain not in seats or desk not in seats or captain == desk
            or not isinstance(witnesses, dict)
            or any(name not in forms.BY_NAME or forms.WITNESS not in forms.BY_NAME[name].sources
                   or not forms.valid_digest(digest) for name, digest in witnesses.items())):
        raise ShipError('release_qualification needs a user timer, two distinct declared recipients and valid witness digests')
    return Declaration(timer, captain, desk, witnesses.copy())


def witness_bytes(observation) -> bytes:
    from dataclasses import asdict

    return forms.canonical({'contract': forms.CONTRACT, 'observation': asdict(observation)})


def read_witness(runtime, case, artifact, trusted_digest):
    """Only a digest authorized by the declaration can stand for a prior native capture."""
    if (forms.grouped_case(case.name, artifact.version) or forms.WITNESS not in case.sources
            or not forms.valid_digest(trusted_digest)):
        return None
    try:
        with releases._directory(runtime) as root, releases._state_folder(root) as source:
            with releases._directory(source.path / 'witnesses', 0o700) as folder:
                fd = releases._owned_file(folder.path / (trusted_digest + '.json'), releases.FILE_READ, 0o400)
                with os.fdopen(fd, 'rb') as stream:
                    raw = stream.read(forms.METADATA_LIMIT + 1)
        if len(raw) > forms.METADATA_LIMIT or hashlib.sha256(raw).hexdigest() != trusted_digest:
            return None
        item = forms.Observation(**json.loads(raw)['observation'])
        if (item.name == case.name and item.source == forms.WITNESS and witness_bytes(item) == raw
                and forms.difference(case, item, artifact) is None):
            return item
    except (OSError, ValueError, KeyError, TypeError, RecursionError, releases.Held):
        pass
    return None


def observe_sweep(timer, clock):
    from ..unit_hold import timer_observation

    before = clock()
    active, remaining = timer_observation(timer)
    return Sweep(active, None if remaining is None else before + remaining)


def _saved_message(folder, label, store, to, body):
    from ..post import Message, SHIP

    name = f'hold-{label}.json'
    path = folder.path / name
    if not os.path.lexists(path):
        message = store.prepare('report', SHIP, to, body)
        _publish(folder, name, message.to_json().encode('utf-8'))
    fd = releases._owned_file(path, releases.FILE_READ, 0o400)
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(forms.METADATA_LIMIT + 1)
    if len(raw) > forms.METADATA_LIMIT:
        raise ValueError('notification exceeds its bound')
    return Message.from_json(raw.decode('utf-8'))


def report_hold(ship, digest, result, *, attempt=1):
    """Retain a post identity before publishing it, including across process death."""
    from .. import post

    allowed_stages = {*Step, 'prior evidence', 'preflight', 'private preparation', 'evidence', 'storage'}
    if result.stage not in allowed_stages:
        return
    config = ship.release_qualification
    path = forms.location(ship.runtime, digest, attempt)
    with releases._directory(path, 0o700) as folder:
        if os.path.lexists(folder.path / 'holds-posted'):
            return
        lock = releases._owned_file(folder.path / 'holds.lock', os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if os.path.lexists(folder.path / 'holds-posted'):
                return
            store = post.Store(ship.runtime)
            # Reconstruct safe detail from the contract. Native text and paths never leave the attempt.
            # An unobserved exclusion is labeled from forms.EXCLUSIONS. It is not missing evidence. An error or an
            # explicit hold on that case keeps its own line and stays with the other gaps.
            labeled = [name for name in forms.EXCLUSIONS if case_line(name, forms.EXCLUDED) in result.details]
            # A phone case (forms.ADVISORY) is never missing evidence either, attempted or not: named apart by name.
            advisory = [name for name in forms.ADVISORY if any(line.startswith(name + ':') for line in result.details)]
            names = [name for name in forms.BY_NAME if name not in labeled and name not in advisory
                     and any(line.startswith(name + ':') for line in result.details)]
            reason = next((line for line in result.details if line in SAFE_STOPS), None)
            details = f' The reason was {reason}.' if reason else ''
            cause = next((line.removeprefix(LAUNCH_CHECK) for line in result.details if line in LAUNCH_LABELS), None)
            if cause is not None:
                details += f' The launch check that failed was {cause}.'
            if names:
                details += f' Evidence is still needed for {", ".join(names)}.'
            if labeled:
                details += f' Contract exclusions: {", ".join(labeled)}.'
            if advisory:
                # A phone case with a failure recorded keeps a fixed word beside its name, never a stored line's own
                # text: one of ADVISORY_REASONS where the line is exactly that reason's, otherwise 'failed'.
                failed = {}
                for name in advisory:
                    for reason in (*sorted(ADVISORY_REASONS), ADVISORY_FAILED):
                        if case_line(name, f'{forms.ADVISED}: {reason}') in result.details:
                            failed[name] = reason
                    if name not in failed and any(line.startswith(f'{name}: {forms.ADVISED}: ')
                                                  for line in result.details):
                        failed[name] = ADVISORY_FAILED
                details += ' Advisory, never holding: ' + ', '.join(
                    f'{name} (failed: {failed[name]})' if name in failed else name for name in advisory) + '.'
            try:
                totals = spend(folder.path)
            except ValueError:
                details += ' Its reservations are unreadable, so what it spent is unknown.'
            else:
                if any(totals[field]['reserved'] for field in SPENT_FIELDS):
                    details += spend_sentence(totals)
            for name in ('remote-resume', 'remote-cleanup'):
                for hold in REMOTE_HOLDS:
                    found = [branches for line in result.details
                             if (branches := remote_hold_branches(line, name, hold)) is not None]
                    if found:
                        shown = ''.join(f', {launch} {REMOTE_BRANCH_CLASS[branch]} ({branch})'
                                        for launch, branch in found[0])
                        details += f' {name}: {hold}{shown}.'
            for label, recipient in (('captain', config.captain), ('desk', config.desk)):
                which = {2: 'reviewed retry of the staged release qualification',
                         3: 'reviewed third attempt of the staged release qualification',
                         4: 'reviewed fourth attempt of the staged release qualification'}.get(
                    attempt, 'staged release qualification')
                body = f'The {which} stopped at {result.stage}.{details}'
                message = _saved_message(folder, label, store, recipient, body)
                if not post.post_dir.exists(store.dir / (message.id + '.json')):
                    store.write(message)
                elif store.get(message.id) != message:
                    raise ValueError('notification identity differs')
            _publish(folder, 'holds-posted', b'complete\n')
        finally:
            os.close(lock)


def run_pending(ship, *, clock=time.time):
    """Normal entry. Staging owns discovery while qualification only reads a good receipt."""
    config = getattr(ship, 'release_qualification', None)
    if config is None:
        return None
    candidate = releases.staged_candidate(ship.runtime)
    if candidate is None:
        return None
    saved = saved_result(ship.runtime, candidate.sha256)
    if saved is None:
        from .claude_qualification_seat import open_collector

        sweep = lambda: observe_sweep(config.sweep_timer, clock)
        result = qualify(ship, digest=candidate.sha256, sweep=sweep, clock=clock,
                         transport=lambda candidate, executable: open_collector(ship, candidate, executable),
                         prior=config.witnesses)
        saved = saved_result(ship.runtime, candidate.sha256)
    else:
        result = saved
    if saved is not None and saved.state == 'claimed':
        saved = _settle_interrupted(ship.runtime, candidate.sha256) or saved
        if saved.state == 'held':
            result = saved
    if saved is not None and saved.state == 'held':
        report_hold(ship, candidate.sha256, saved)
    return result


def _settle_interrupted(runtime, digest, *, attempt=1):
    path = forms.location(runtime, digest, attempt)
    lock = releases._owned_file(forms.location(runtime, digest).parent / 'attempt.lock', os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        result = saved_result(runtime, digest, attempt=attempt)
        if result is None or result.state != 'claimed':
            return result
        with releases._directory(path, 0o700) as folder:
            return _terminal(folder, Result('held', 'evidence', ('qualification interrupted',)))
    finally:
        os.close(lock)


# ---- the one reviewed retry ---------------------------------------------------------------------------------------
#
# A digest's first attempt is spent once (started.json) and the service never tries it again. One reviewed second
# attempt may follow, by an operator's explicit command alone, on the captain's review message naming exactly what it
# retries: the digest, the first attempt's started.json and result.json by their SHA-256, the mend's commit and the
# contract. It retries only a first attempt that held at its zero-input baseline launch ('launch failed', no input
# reserved), or one that held at its candidate's same-version restart launch by its arguments check after every
# earlier stage was reserved and every input submitted (_restart_attempt); that second shape is rechecked whole under
# the lock and has no reviewed third attempt. Either retry measures against its own fresh ceiling. Its claim,
# scratch, evidence, result and holds are all its own, in the digest's retry-2 folder; the first attempt's folder is
# never written. It is consumed under the same attempt lock, held to its terminal result, before any launch, so
# neither an interruption nor an overlapping entry can give a third attempt.

REVIEW_HOURS = 24  # a review older than this approves nothing
RETRY_REVIEW = 'claude release retry approved: digest {digest} attempt 2 started {started} result {result} ' \
               'mend {mend} contract {contract}'
RETRY_SPENT = 'the reviewed retry was spent; another attempt needs a new review and a new mend'
# The one reviewed third attempt: after the reviewed retry held, on a new mend, by a fresh review naming the retry's
# own claim and result. Manual only, like the retry; nothing takes it by itself.
THIRD_REVIEW = 'claude release retry approved: digest {digest} attempt 3 started {started} result {result} ' \
               'mend {mend} contract {contract}'
THIRD_SPENT = 'the reviewed third attempt was spent; no further attempt is offered'
RETRY_RUNNING = 'the reviewed retry was consumed by another entry, which still holds the attempt'
THIRD_RUNNING = 'the reviewed third attempt was consumed by another entry, which still holds the attempt'
# The one reviewed fourth attempt, of one measured history alone (fourth_history).
FOURTH_SPENT = 'the reviewed fourth attempt was spent; no further attempt is offered'
FOURTH_RUNNING = 'the reviewed fourth attempt was consumed by another entry, which still holds the attempt'
RETRY_ATTEMPTS = (2, 3, 4)
SPENT_REASONS = {2: RETRY_SPENT, 3: THIRD_SPENT, 4: FOURTH_SPENT}
RUNNING_REASONS = {2: RETRY_RUNNING, 3: THIRD_RUNNING, 4: FOURTH_RUNNING}


class RetryRefused(ValueError):
    """The retry cannot be taken here. ``spent`` says whether its one claim was already made, by this entry or an
    earlier one; otherwise nothing was claimed or launched. Its text names no path, key or native value."""

    def __init__(self, reason: str, *, spent: bool = False):
        super().__init__(reason)
        self.spent = spent


def _attempt_files(folder):
    """The first attempt's claim and result, by their bytes, and its reservation tickets, as the attempt left them."""
    raws = {}
    for name in ('started.json', 'result.json'):
        fd = releases._owned_file(folder / name, releases.FILE_READ, 0o400)
        with os.fdopen(fd, 'rb') as stream:
            raw = stream.read(forms.METADATA_LIMIT + 1)
        if len(raw) > forms.METADATA_LIMIT:
            raise RetryRefused('the first attempt is larger than its bound')
        raws[name] = raw
    result = json.loads(raws['result.json'], object_pairs_hook=releases._unique)
    if not _result_keys(result):
        raise ValueError('invalid qualification result')
    tickets = sorted(path.name for path in folder.iterdir() if len(path.name) == 7 and path.name.endswith('.json')
                     and path.name[:2].isdigit())
    return raws, tickets


def _first_attempt(runtime, digest):
    """The first attempt's two digests and its claim, only when it held at a zero-input baseline launch. Every field
    is compared by its exact canonical bytes, so neither false for 0 nor 4.0 for 4 passes."""
    folder = forms.location(runtime, digest)
    try:
        raws, tickets = _attempt_files(folder)
        started, result = (json.loads(raws[name]) for name in ('started.json', 'result.json'))
        ticket = _saved_metadata(folder / '00.json') if tickets == ['00.json'] else None
        zero = dict(contract=forms.CONTRACT, stage=Step.BASELINE_START.value, baseline_inputs=0, candidate_inputs=0,
                    children=0)
        details = result['details']
        exact = (isinstance(started, dict) and isinstance(result, dict) and isinstance(ticket, dict)
                 and forms.canonical(ticket) == forms.canonical(zero)
                 and forms.canonical([started['contract'], result['contract'], result['state'], result['stage'],
                                      result['admission']])
                 == forms.canonical([forms.CONTRACT, forms.CONTRACT, 'held', Step.BASELINE_START.value, None])
                 and isinstance(details, list) and details[:1] == [LAUNCH_FAILED]
                 and all(type(line) is str for line in details)
                 and isinstance(started['candidate'], dict) and isinstance(started['baseline'], dict))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, releases.Held):
        raise RetryRefused('the first attempt cannot be read whole') from None
    if not exact:
        raise RetryRefused(FIRST_NOT_BASELINE)
    return dict(started=hashlib.sha256(raws['started.json']).hexdigest(),
                result=hashlib.sha256(raws['result.json']).hexdigest()), started


FIRST_NOT_BASELINE = 'the first attempt is not a held zero-input baseline launch'
FIRST_NOT_RETRIABLE = ('the first attempt is neither a held zero-input baseline launch, a held same-version '
                       'restart launch of the one reviewed shape, nor a held private preparation before any ticket')
RESTART_NO_THIRD = 'a first attempt held at its same-version restart launch has one reviewed retry and no third attempt'
# The one other first attempt a reviewed retry takes: every stage from the baseline's start to the candidate's
# same-version restart reserved in order, each by its own exact ticket (one baseline input, five candidate inputs,
# one child), every input's receipt bound to its ticket and saying 'submitted', and nothing else in that namespace;
# held at the restart's own launch by its arguments check, with no admission.
RESTART_STEPS = tuple(Step)[:list(Step).index(Step.CANDIDATE_RESTART) + 1]
RESTART_DETAILS = (LAUNCH_FAILED, LAUNCH_CHECK + CAUSE_ARGUMENTS)
STARTED_KEYS = frozenset(('contract', 'candidate', 'baseline', 'ship'))
RESULT_KEYS = frozenset(('contract', 'state', 'stage', 'details', 'admission'))


def _result_keys(result):
    return (isinstance(result, dict) and (result.keys() == RESULT_KEYS
            or result.keys() == RESULT_KEYS | {'usage'} and meter.valid(result['usage'])))


def _restart_attempt(runtime, digest):
    """The first attempt's two digests and its claim, only when it is exactly the one held same-version restart
    launch above. Every ticket and receipt is compared by its exact canonical bytes against the ones this code would
    write for the claim's own candidate and baseline, so neither a substituted digest nor an uncertain receipt
    passes."""
    folder = forms.location(runtime, digest)
    try:
        raws, tickets = _attempt_files(folder)
        started, result = (json.loads(raws[name]) for name in ('started.json', 'result.json'))
        exact = (isinstance(started, dict) and isinstance(result, dict)
                 and started.keys() == STARTED_KEYS  # _attempt_files checked the exact result schema
                 and isinstance(started['candidate'], dict) and isinstance(started['baseline'], dict)
                 and forms.canonical([started['contract'], result['contract'], result['state'], result['stage'],
                                      result['admission']])
                 == forms.canonical([forms.CONTRACT, forms.CONTRACT, 'held', Step.CANDIDATE_RESTART.value, None])
                 and isinstance(result['details'], list) and all(type(line) is str for line in result['details'])
                 and tuple(result['details'][:2]) == RESTART_DETAILS
                 and started['candidate'].get('sha256') == digest)
        if exact:
            exact = _as_planned(folder, tickets, RESTART_STEPS, digest, started['baseline']['sha256'])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, releases.Held):
        raise RetryRefused('the first attempt cannot be read whole') from None
    if not exact:
        raise RetryRefused(FIRST_NOT_RETRIABLE)
    return dict(started=hashlib.sha256(raws['started.json']).hexdigest(),
                result=hashlib.sha256(raws['result.json']).hexdigest()), started


def _planned(steps, digest, baseline_digest, *, last_input=INPUT_SUBMITTED):
    """The reservation tickets and submitted-input receipts an attempt that reached each of STEPS in order writes, by
    their exact canonical bytes, and what they reserve in all. LAST_INPUT is the word of the last step's receipt, where
    that step reserves an input: 'submitted' for every shape but the measured one that stopped before its last input."""
    candidate, baseline = SimpleNamespace(sha256=digest), SimpleNamespace(sha256=baseline_digest)
    expected, receipts, spent = {}, {}, ZERO
    for step in steps:
        index = list(Step).index(step)
        cost = COSTS.get(step, ZERO)
        raw = reservation_bytes(step, cost, candidate, baseline)
        expected[f'{index:02d}.json'] = raw
        spent = tuple(total + added for total, added in zip(spent, cost, strict=True))
        if sum(cost[:2]) == 1:
            receipts[input_receipt_name(index)] = forms.canonical(dict(
                contract=forms.CONTRACT, stage=step, reservation=hashlib.sha256(raw).hexdigest(),
                input=last_input if step == steps[-1] else INPUT_SUBMITTED))
    return expected, receipts, spent


def _as_planned(folder, tickets, steps, digest, baseline_digest, *, ceiling=True, last_input=INPUT_SUBMITTED):
    """Whether the attempt's numbered files are exactly the plan's for STEPS: every ticket and every receipt saying
    'submitted' (the last step's saying LAST_INPUT), each by its exact bytes, nothing else in that namespace, and (with
    CEILING) the whole paid ceiling reserved."""
    expected, receipts, spent = _planned(steps, digest, baseline_digest, last_input=last_input)
    numbered = sorted(path.name for path in folder.iterdir() if path.name[:2].isdigit())
    return ((not ceiling or spent == LIMITS) and tickets == sorted(expected)
            and numbered == sorted((*expected, *receipts))
            and all(forms.canonical(_saved_metadata(folder / name)) == raw
                    for name, raw in (*expected.items(), *receipts.items())))


# The third first-attempt shape a reviewed retry takes: held at its private preparation, before any ticket, because its
# private transport failed to start (measured on 2.1.347's first attempt, where the service could not give its private
# server a scope). Its folder holds exactly the claim, the result, the socket, the empty shapes reading and the private
# home's verdicts, each by its exact bytes, and at most the hold notices; nothing numbered, no scratch, no usage.
PREPARATION_STAGE = 'private preparation'
PREPARATION_DETAIL = 'private transport failed'
PREPARATION_FILES = frozenset(('started.json', 'result.json', 'socket.json', RECORD_SHAPES,
                               'private-home.json'))  # claude_qualification_seat.PRIVATE_HOME
PREPARATION_NOTICES = frozenset(('hold-captain.json', 'hold-desk.json', 'holds-posted', 'holds.lock'))
PREPARATION_CALLER = ('a retry of a first attempt held at its private preparation is taken only by the declared first '
                      'officer in its own seat')
PREPARATION_NO_THIRD = 'a first attempt held at its private preparation has one reviewed retry and no third attempt'


def _preparation_details():
    """The details the generic transport failure writes before any ticket: its word, then every case unproved, in
    contract order, with nothing observed, no prior evidence among them."""
    return (PREPARATION_DETAIL, *(case_line(case.name, forms.EXCLUDED if case.name in forms.EXCLUSIONS
                                            else 'missing observation') for case in forms.CASES))


def _evidence_bytes(folder, name):
    fd = releases._owned_file(folder / name, releases.FILE_READ, 0o400)
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(forms.METADATA_LIMIT + 1)
    if len(raw) > forms.METADATA_LIMIT:
        raise RetryRefused('the first attempt is larger than its bound')
    return raw


def _preparation_attempt(runtime, digest):
    """The first attempt's two digests and its claim, only when it is exactly the held private preparation above:
    every file by its exact canonical bytes, nothing missing and nothing else in its folder. Read only."""
    from .claude_qualification_seat import HOME_STAGES, PRIVATE_HOME
    from . import claude_qualification_shapes as shapes

    folder = forms.location(runtime, digest)
    try:
        with os.scandir(folder) as items:
            # Each file regular; the reviewed retry's own folder, once claimed, a real folder beside them.
            entries = {item.name: (item.is_dir(follow_symlinks=False) if item.name == forms.RETRY_FOLDER
                                   else item.is_file(follow_symlinks=False)) for item in items}
    except OSError:
        raise RetryRefused('the first attempt cannot be read whole') from None
    if not (PREPARATION_FILES <= entries.keys()
            <= PREPARATION_FILES | PREPARATION_NOTICES | {SUBSCRIPTION, forms.RETRY_FOLDER}
            and all(entries.values())):
        raise RetryRefused(FIRST_NOT_RETRIABLE)  # another shape, a missing or extra file: never read further
    try:
        raws, tickets = _attempt_files(folder)
        started, result = (json.loads(raws[name]) for name in ('started.json', 'result.json'))
        evidence = {name: _evidence_bytes(folder, name) for name in ('socket.json', RECORD_SHAPES, PRIVATE_HOME)}
        socket = json.loads(evidence['socket.json'])
        exact = (tickets == []
                 and isinstance(started, dict) and started.keys() == STARTED_KEYS
                 and raws['started.json'] == forms.canonical(started)
                 and isinstance(started['candidate'], dict) and isinstance(started['baseline'], dict)
                 and started['candidate'].get('sha256') == digest
                 and isinstance(result, dict) and result.keys() == RESULT_KEYS | {'usage'}
                 and raws['result.json'] == forms.canonical(result)
                 and forms.canonical([started['contract'], result['contract'], result['state'], result['stage'],
                                      result['admission'], result['usage']])
                 == forms.canonical([forms.CONTRACT, forms.CONTRACT, 'held', PREPARATION_STAGE, None,
                                     meter.unmeasured()])
                 and isinstance(result['details'], list) and tuple(result['details']) == _preparation_details()
                 and isinstance(socket, dict) and isinstance(socket.get('socket'), str) and socket['socket']
                 and evidence['socket.json'] == forms.canonical({'contract': forms.CONTRACT, 'socket': socket['socket']})
                 and evidence[RECORD_SHAPES] == forms.canonical(shapes.diagnostics())
                 and evidence[PRIVATE_HOME] == forms.canonical(
                     {'contract': forms.CONTRACT, 'home': dict.fromkeys(HOME_STAGES, 'not observed')}))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, releases.Held):
        raise RetryRefused('the first attempt cannot be read whole') from None
    if not exact:
        raise RetryRefused(FIRST_NOT_RETRIABLE)
    return dict(started=hashlib.sha256(raws['started.json']).hexdigest(),
                result=hashlib.sha256(raws['result.json']).hexdigest()), started


# The fourth first-attempt shape a reviewed retry takes, for one release only: Claude Code 2.1.348's first attempt
# (WALLED_DIGEST, the public release's own digest) ran on the first declared subscription while that subscription's
# weekly window was spent, as the origin's ledger read it before and after. Its baseline started, its one input was
# submitted and answered nothing, and it held at 'baseline input' before any candidate stage. Its folder holds exactly
# the claim, the result, the baseline's two tickets and the input's receipt (each by the plan's exact bytes), the
# socket, the shapes reading and the private home's verdicts, and at most the hold notices. One reviewed retry, by
# the first officer, on the captain's line naming both files, the folder's whole inventory and the subscription. The
# wall is proved here from the ledger's retained weekly readings, never taken from the line, and recorded in the
# retry's own claim, so that a reviewed publication reads it there after those readings expire. No third attempt.
WALLED_DIGEST = '4b9d91c439fe61367d06c797a894a59838b82b8b381425660361cf04cfcc5257'
WALLED_STEPS = (Step.BASELINE_START, Step.BASELINE_INPUT)
WALLED_DETAIL = 'baseline evidence unproved'
WALLED_FILES = frozenset(('started.json', 'result.json', '00.json', '01.json', input_receipt_name(1), 'socket.json',
                          RECORD_SHAPES, 'private-home.json'))  # claude_qualification_seat.PRIVATE_HOME
WALLED_REVIEW = ('claude release retry approved after a spent subscription: digest {digest} attempt 2 started '
                 '{started} result {result} files {files} pool {pool} mend {mend} contract {contract}')
WALLED_CALLER = ('a retry of a first attempt held at a spent subscription is taken only by the declared first officer '
                 'in its own seat')
WALLED_NO_THIRD = 'a first attempt held at a spent subscription has one reviewed retry and no third attempt'
WALLED_OTHER_DIGEST = 'a first attempt held at a spent subscription is retried for one release only'
WALLED_CHANGED = 'the first attempt changed since its review'
WALL_POOL = "no subscription is the one the first attempt's declaration chose"
WALL_UNPROVED = 'the wall at the first attempt cannot be proved from the ledger'
WALL_CHANGED = 'the wall at the first attempt changed since its review'
WALL_UNRECORDED = 'the reviewed retry does not record the wall its review names'
WALL_SPAN = timedelta(hours=1)  # the readings either side of the attempt, at most this far apart


def _unanswered(usage):
    return all(forms.canonical(usage[part]['answered_prompts']) == forms.canonical(0) for part in ('root', 'child'))


def _marks(folder, names):
    """Each file's identity, as the folder holds it: device, inode, size, modification time and mode."""
    marks = {}
    for name in sorted(names):
        info = os.stat(folder / name, follow_symlinks=False)
        marks[name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)
    return marks


def _walled_attempt(runtime, digest):
    """The first attempt's two digests, its claim, its folder's inventory and its files' identities, only when it is
    exactly the held baseline above, of WALLED_DIGEST. Read only; the identities are the same before and after."""
    folder = forms.location(runtime, digest)
    try:
        with os.scandir(folder) as items:
            entries = {item.name: (item.is_dir(follow_symlinks=False) if item.name == forms.RETRY_FOLDER
                                   else item.is_file(follow_symlinks=False)) for item in items}
    except OSError:
        raise RetryRefused('the first attempt cannot be read whole') from None
    if not (WALLED_FILES <= entries.keys() <= WALLED_FILES | PREPARATION_NOTICES | {forms.RETRY_FOLDER}
            and all(entries.values())):
        raise RetryRefused(FIRST_NOT_RETRIABLE)  # another shape, a missing or extra file: never read further
    files = [name for name in entries if name != forms.RETRY_FOLDER]
    try:
        marks = _marks(folder, files)
        raws, tickets = _attempt_files(folder)
        started, result = (json.loads(raws[name], object_pairs_hook=releases._unique)
                           for name in ('started.json', 'result.json'))  # duplicate fields refuse
        exact = (isinstance(started, dict) and started.keys() == STARTED_KEYS
                 and raws['started.json'] == forms.canonical(started)
                 and isinstance(started['candidate'], dict) and isinstance(started['baseline'], dict)
                 and started['candidate'].get('sha256') == digest
                 and isinstance(result, dict) and result.keys() == RESULT_KEYS | {'usage'}
                 and raws['result.json'] == forms.canonical(result)
                 and forms.canonical([started['contract'], result['contract'], result['state'], result['stage'],
                                      result['admission']])
                 == forms.canonical([forms.CONTRACT, forms.CONTRACT, 'held', Step.BASELINE_INPUT.value, None])
                 and isinstance(result['details'], list) and result['details'][:1] == [WALLED_DETAIL]
                 and all(type(line) is str for line in result['details'])
                 and meter.valid(result['usage']) and _unanswered(result['usage']))
        if exact:  # the baseline's start and its one submitted input, nothing of the candidate's
            exact = _as_planned(folder, tickets, WALLED_STEPS, digest, started['baseline']['sha256'], ceiling=False)
        inventoried = inventory(folder, skip=forms.RETRY_FOLDER) if exact else None
        if exact and _marks(folder, files) != marks:
            raise ValueError('a file of the first attempt changed while it was read')
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, releases.Held):
        raise RetryRefused('the first attempt cannot be read whole') from None
    if not exact:
        raise RetryRefused(FIRST_NOT_RETRIABLE)
    if digest != WALLED_DIGEST:
        raise RetryRefused(WALLED_OTHER_DIGEST)
    return (dict(started=hashlib.sha256(raws['started.json']).hexdigest(),
                 result=hashlib.sha256(raws['result.json']).hexdigest()), started, inventoried, marks)


# The fifth first-attempt shape a reviewed retry takes, for one release only: Claude Code 2.1.351's first attempt
# (EVIDENCE_DIGEST, the public release's own digest) ran its whole plan, every stage from the baseline's start to the
# private cleanup reserved in order by its exact ticket and every input's receipt saying 'submitted', proved its private
# home and its teardown, and held at evidence with the cases it could not observe; bash-restart among them, whose
# 2.1.351 form the readers now prove. Its folder holds exactly the claim, the result, the plan's numbered files, the
# socket, the shapes reading, the private home's verdicts (each 'private') and the subscription it chose, and at most
# the hold notices. One reviewed retry, by the first officer, on the captain's line naming both files and the folder's
# whole inventory. No third attempt, but after the one measured later stop of its retry (_second_after_evidence).
EVIDENCE_DIGEST = 'cfd667c3c11e5d8678bc2230a69553bd3941332fb163b201dca7187584440850'
EVIDENCE_FILES = frozenset(('started.json', 'result.json', 'socket.json', RECORD_SHAPES,
                            'private-home.json', SUBSCRIPTION))  # claude_qualification_seat.PRIVATE_HOME
EVIDENCE_CASE = 'bash-restart'  # the held case the reviewed mend reads, held as missing observation
EVIDENCE_TEARDOWN = 'remote-cleanup'  # held as contradictory remote evidence, its branch words named
# The approval says the reviewers found no remains of the first attempt: its files cannot prove its program ended
# (its remote-cleanup hold has a writer that skips that check), so that proof is the reviewers' own, independent one.
EVIDENCE_REVIEW = ('claude release retry approved after evidence, no remains of the first attempt found: digest '
                   '{digest} attempt 2 started {started} result {result} files {files} mend {mend} contract {contract}')
EVIDENCE_REMAINS = 'the first attempt left a witness root, its private socket or a process of its own; it is held'
EVIDENCE_REMAINS_UNKNOWN = "whether the first attempt left anything cannot be checked; it is held"
UNIX_SOCKETS = '/proc/net/unix'  # the kernel's list of bound unix sockets, by path
PROC = '/proc'  # the processes, each read for this attempt's own folder or socket alone
EVIDENCE_CALLER = ('a retry of a first attempt held at evidence is taken only by the declared first officer in its '
                   'own seat')
EVIDENCE_NO_THIRD = 'a first attempt held at evidence has one reviewed retry and no third attempt'
EVIDENCE_OTHER_DIGEST = 'a first attempt held at evidence is retried for one release only'
EVIDENCE_CHANGED = 'the first attempt changed since its review'
# The same whole plan held at evidence, for one more release, in a shape of its own: Claude Code 2.1.352's first
# attempt (EVIDENCE_352_DIGEST) ran every stage in order, each by its exact ticket and every input's receipt saying
# 'submitted', proved its private home, and held at evidence with exactly these eight cases as missing observation, in
# contract order, and no other line: no remote hold, no rejection. Each release's entry reads its own lines alone, so
# neither takes the other's shape, and nothing of 2.1.351's remote-cleanup hold is read for it. Its review line names
# the baseline the first attempt ran and the eight cases besides the 2.1.351 line's values. One reviewed retry, by the
# first officer, with the same affirmative no-remains check; a third attempt only as for 2.1.351.
EVIDENCE_352_DIGEST = '8bc94a846d365351c589c3e249b3c15de0f4fa7b17e32b903ad137d9cfdfa2fa'
EVIDENCE_352_CASES = ('root-turn', 'queue-settlement', 'busy-watch', 'bash-timed', 'background-stop', 'child',
                      'own-watch', 'bash-restart')
EVIDENCE_352_REVIEW = ('claude release retry approved after evidence, missing observation of {cases}, no remains of '
                       'the first attempt found: digest {digest} baseline {baseline} attempt 2 started {started} '
                       'result {result} files {files} mend {mend} contract {contract}')


# And for Claude Code 2.1.353's first attempt (EVIDENCE_353_DIGEST), in an entry of its own: the same whole plan,
# held at evidence with exactly its own eight missing-observation lines, in contract order, and no other line. Its
# review line is in the same words as 2.1.352's, and names its own digest and the baseline its first attempt ran.
EVIDENCE_353_DIGEST = '6c8bbf41f69362e84ab62bfc261cd6d191de8c8c004fe4c4a93774e4c08df399'
EVIDENCE_353_CASES = ('root-turn', 'queue-settlement', 'busy-watch', 'bash-timed', 'background-stop', 'child',
                      'own-watch', 'bash-restart')
EVIDENCE_353_REVIEW = EVIDENCE_352_REVIEW


# And for Claude Code 2.1.358's first attempt (EVIDENCE_358_DIGEST, its public release's digest), in an entry of its
# own: the same whole plan, held at evidence with exactly its own seven missing-observation lines, in contract order,
# and no other line: no background-stop or search line. Its review line is in 2.1.352's words, with its own seven
# cases, its own digest and the baseline its first attempt ran.
EVIDENCE_358_DIGEST = 'b4867406bbf4053e627d466a46dde08b509962e4f0cd240deefc08ed440617d5'
EVIDENCE_358_CASES = ('root-turn', 'queue-settlement', 'busy-watch', 'bash-timed', 'child', 'own-watch',
                      'bash-restart')
EVIDENCE_358_REVIEW = EVIDENCE_352_REVIEW


def _case_lines_352(details) -> bool:
    """The 2.1.352 hold's details exactly: the eight cases' missing-observation lines in contract order, as
    state.missing() wrote them, and nothing else."""
    return list(details) == [case_line(name, 'missing observation') for name in EVIDENCE_352_CASES]


def _case_lines_353(details) -> bool:
    """The 2.1.353 hold's details exactly, as _case_lines_352 reads 2.1.352's: its own eight lines and nothing else."""
    return list(details) == [case_line(name, 'missing observation') for name in EVIDENCE_353_CASES]


def _case_lines_358(details) -> bool:
    """The 2.1.358 hold's details exactly, as _case_lines_352 reads 2.1.352's: its own seven lines and nothing else."""
    return list(details) == [case_line(name, 'missing observation') for name in EVIDENCE_358_CASES]


def _held_lines(digest, details) -> bool:
    """The held lines this release's entry reads: 2.1.352's, 2.1.353's and 2.1.358's own for their digests, the
    2.1.351 shape for every other."""
    if digest == EVIDENCE_352_DIGEST:
        return _case_lines_352(details)
    if digest == EVIDENCE_353_DIGEST:
        return _case_lines_353(details)
    if digest == EVIDENCE_358_DIGEST:
        return _case_lines_358(details)
    return _case_lines(details)


def _case_lines(details) -> bool:
    """An evidence hold's details as state.missing() wrote them at the first attempt: only case lines, each of a
    distinct contract case in contract order, its reason non-empty and on one line, ending in that case's exact
    expected form; bash-restart's line exactly its missing observation, and remote-cleanup's exactly the held
    contradictory remote evidence with its branch words. 'qualification interrupted', every stop word and any other
    class of either case are refused."""
    found = []
    for line in details:
        case = next((case for case in forms.CASES if line.startswith(f'{case.name}: ')
                     and line.endswith(f' (expected: {case.form})')), None)
        if case is None:
            return False
        reason = line[len(case.name) + 2:-len(f' (expected: {case.form})')]
        if not reason.strip() or reason != reason.strip() or '\n' in reason or '\r' in reason:
            return False
        found.append(case.name)
    names = [case.name for case in forms.CASES]
    return (len(set(found)) == len(found) and found == sorted(found, key=names.index)
            and case_line(EVIDENCE_CASE, 'missing observation') in details
            and sum(remote_hold_branches(line, EVIDENCE_TEARDOWN, REMOTE_CONTRADICTORY) not in (None, ())
                    for line in details) == 1)


def _subscription_shape(raw) -> bool:
    """The subscription the attempt chose, as Choice.encoded wrote it: its exact canonical bytes and fields."""
    choice = json.loads(raw, object_pairs_hook=releases._unique)
    return (isinstance(choice, dict) and choice.keys() == {'contract', 'pool', 'considered'}
            and raw == forms.canonical(choice)
            and forms.canonical(choice['contract']) == forms.canonical(forms.CONTRACT)
            and isinstance(choice['pool'], str) and bool(choice['pool'])
            and isinstance(choice['considered'], list)
            and all(isinstance(item, list) and len(item) == 2 and all(type(part) is str for part in item)
                    for item in choice['considered']))


def _evidence_attempt(runtime, digest, *, third=False, fourth=False):
    """The first attempt's two digests, its claim, its folder's inventory and its files' identities, only when it is
    exactly the held evidence above, of EVIDENCE_DIGEST. Read only; the identities are the same before and after.
    THIRD, on the reviewed third attempt's route alone, also stands that attempt's own folder beside the retry's, as a
    real folder outside the files the inventory binds: the first attempt's reading is then the same before that
    attempt's claim, at it and at its publication. FOURTH, on the one reviewed fourth attempt's route alone
    (fourth_history), stands the fourth attempt's folder beside both in the same way. Every reading of the retry's
    route keeps both False."""
    from .claude_qualification_seat import HOME_STAGES, PRIVATE_HOME

    folder = forms.location(runtime, digest)
    folders = ({forms.RETRY_FOLDER, forms.THIRD_FOLDER, forms.FOURTH_FOLDER} if fourth
               else {forms.RETRY_FOLDER, forms.THIRD_FOLDER} if third else {forms.RETRY_FOLDER})
    try:
        with os.scandir(folder) as items:
            entries = {item.name: (item.is_dir(follow_symlinks=False) if item.name in folders
                                   else item.is_file(follow_symlinks=False)) for item in items}
    except OSError:
        raise RetryRefused('the first attempt cannot be read whole') from None
    witnesses = {name for name in entries if name.startswith('witness-')}
    entries = {name: kind for name, kind in entries.items() if name not in witnesses}
    numbered = {name for name in entries if name[:2].isdigit()}
    if not (EVIDENCE_FILES <= entries.keys()
            <= EVIDENCE_FILES | numbered | PREPARATION_NOTICES | folders
            and all(entries.values())):
        raise RetryRefused(FIRST_NOT_RETRIABLE)  # another shape, a missing or extra file: never read further
    files = [name for name in entries if name not in folders]
    try:
        marks = _marks(folder, files)
        raws, tickets = _attempt_files(folder)
        started, result = (json.loads(raws[name], object_pairs_hook=releases._unique)
                           for name in ('started.json', 'result.json'))  # duplicate fields refuse
        evidence = {name: _evidence_bytes(folder, name) for name in ('socket.json', PRIVATE_HOME, SUBSCRIPTION)}
        socket = json.loads(evidence['socket.json'], object_pairs_hook=releases._unique)
        exact = (isinstance(started, dict) and started.keys() == STARTED_KEYS
                 and raws['started.json'] == forms.canonical(started)
                 and isinstance(started['candidate'], dict) and isinstance(started['baseline'], dict)
                 and started['candidate'].get('sha256') == digest
                 and isinstance(result, dict) and result.keys() == RESULT_KEYS | {'usage'}
                 and raws['result.json'] == forms.canonical(result) and meter.valid(result['usage'])
                 and forms.canonical([started['contract'], result['contract'], result['state'], result['stage'],
                                      result['admission']])
                 == forms.canonical([forms.CONTRACT, forms.CONTRACT, 'held', 'evidence', None])
                 and isinstance(result['details'], list) and all(type(line) is str for line in result['details'])
                 and _held_lines(digest, result['details'])
                 and isinstance(socket, dict) and isinstance(socket.get('socket'), str) and socket['socket']
                 and evidence['socket.json']
                 == forms.canonical({'contract': forms.CONTRACT, 'socket': socket['socket']})
                 and evidence[PRIVATE_HOME] == forms.canonical(
                     {'contract': forms.CONTRACT, 'home': dict.fromkeys(HOME_STAGES, 'private')})
                 and _subscription_shape(evidence[SUBSCRIPTION]))
        if exact:  # the whole plan, through the private cleanup, with the whole ceiling reserved
            exact = _as_planned(folder, tickets, tuple(Step), digest, started['baseline']['sha256'])
        inventoried = inventory(folder, skip=folders) if exact and not witnesses else None
        if exact and _marks(folder, files) != marks:
            raise ValueError('a file of the first attempt changed while it was read')
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, releases.Held):
        raise RetryRefused('the first attempt cannot be read whole') from None
    if not exact:
        raise RetryRefused(FIRST_NOT_RETRIABLE)
    if witnesses:
        raise RetryRefused(EVIDENCE_REMAINS)  # exactly this shape, its scratch outlived it: held; no other shape moves
    if digest not in (EVIDENCE_DIGEST, EVIDENCE_352_DIGEST, EVIDENCE_353_DIGEST, EVIDENCE_358_DIGEST):
        raise RetryRefused(EVIDENCE_OTHER_DIGEST)
    return (dict(started=hashlib.sha256(raws['started.json']).hexdigest(),
                 result=hashlib.sha256(raws['result.json']).hexdigest()), started, inventoried, marks)


UNIX_HEADER = ('Num', 'RefCount', 'Protocol', 'Flags', 'Type', 'St', 'Inode', 'Path')
WINDOW_SLACK = 1.0  # seconds either side of the attempt's own window: the kernel counts a start in clock ticks


class Unavailable(ValueError):
    """Evidence the no-remains check needs cannot be read or is malformed: the attempt is held, never cleared."""


def _unix_sockets() -> set[str]:
    """Every path the kernel lists for a bound unix socket, its spaces kept. The table is validated whole: its header
    exactly, every row's seven fixed fields, the path the rest of the row. Unreadable or malformed raises."""
    try:
        with open(UNIX_SOCKETS, encoding='utf-8', errors='strict') as stream:
            lines = stream.read().split('\n')
    except (OSError, UnicodeError) as error:
        raise Unavailable('the kernel socket list cannot be read') from error
    if not lines or tuple(lines[0].split()) != UNIX_HEADER:
        raise Unavailable('the kernel socket list has another header')
    paths = set()
    for line in lines[1:]:
        if not line:
            continue
        fields = line.split(maxsplit=7)
        fixed = fields[:7]
        if (len(fixed) != 7 or not fixed[0].endswith(':')
                or not all(len(part) > 0 and all(c in '0123456789ABCDEFabcdef' for c in part.rstrip(':'))
                           for part in fixed)):
            raise Unavailable('the kernel socket list has a malformed row')
        if len(fields) == 8:
            paths.add(fields[7])  # the rest of the row, its inner and trailing spaces kept
    return paths


def _absent(path: str) -> bool:
    """True only where the path is positively absent; present is False; anything unreadable raises."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError as error:
        raise Unavailable('a path of the attempt cannot be checked') from error
    return False


def _proc_text(base: str, name: str) -> str | None:
    """A process file's text, None where the process has gone; unreadable or undecodable raises."""
    try:
        with open(os.path.join(base, name), 'rb') as stream:
            return stream.read().decode('utf-8', 'strict')
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, UnicodeError) as error:
        raise Unavailable('a process of this machine cannot be read') from error


def _boot_time() -> float:
    text = _proc_text(PROC, 'stat')
    found = [line.split() for line in (text or '').splitlines() if line.startswith('btime ')]
    if len(found) != 1 or len(found[0]) != 2 or not found[0][1].isdigit():
        raise Unavailable('the boot time cannot be read')
    return float(found[0][1])


def _clock_ticks() -> int:
    return os.sysconf('SC_CLK_TCK')


def _started(base: str, boot: float) -> float | None:
    """A process's start, by the kernel's own count, in seconds since the epoch; None where it has gone."""
    text = _proc_text(base, 'stat')
    if text is None:
        return None
    rest = text.rpartition(')')[2].split()
    if not text.rstrip().count(')') or len(rest) < 20 or not rest[19].isdigit():
        raise Unavailable('a process start cannot be read')
    return boot + int(rest[19]) / _clock_ticks()


def _owner(base: str) -> int | None:
    """A process's owner, by its own /proc folder's owner, which the kernel shows every user even where the process's
    files are hidden from them (hidepid); None where it has gone."""
    try:
        return os.stat(base).st_uid
    except (FileNotFoundError, ProcessLookupError):
        return None
    except OSError as error:
        raise Unavailable('a process owner cannot be read') from error


def _executable_digest(base: str) -> str | None:
    """The SHA-256 of the program a process runs, read through its exe link, so a deleted file still reads; None
    where it has no executable (a kernel thread, a zombie) or has gone."""
    try:
        with open(os.path.join(base, 'exe'), 'rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
    except (FileNotFoundError, ProcessLookupError):
        return None
    except OSError as error:
        raise Unavailable('a process of this attempt\'s window cannot be read') from error


def _readable_direct(base: str, names) -> bool:
    """A process's direct evidence where it can be read: its arguments or working directory naming this attempt's
    socket or folder. Unreadable or gone is no evidence either way; the caller has already judged the process by its
    owner or its start, positively."""
    try:
        arguments = _proc_text(base, 'cmdline')
    except Unavailable:
        arguments = None
    if arguments is not None and any(names(word) for word in arguments.split('\0') if word):
        return True
    try:
        return names(os.readlink(os.path.join(base, 'cwd')))
    except OSError:
        return False


def _attempt_process(folder: str, socket: str, window: tuple[float, float], executables: set[str]) -> bool:
    """Whether a process of this attempt still runs, by positive evidence of its own:
    - any process whose arguments or working directory, where they can be read, name the attempt's socket or a path
      in its folder;
    - one of this user's processes the kernel says started inside the attempt's own window (its claim to its
      result, WINDOW_SLACK either side) that runs the candidate's or the baseline's executable (by its digest, deleted
      files included), or whose arguments, working directory or environment name the socket or folder.
    Unrelated, by positive evidence alone: another user's process (the attempt ran as this one), and one of this
    user's whose kernel start lies before or after the window (no launch of the attempt started then); for these only
    what can be read is read, and an unreadable field is no evidence. Inside the window every field is required: what
    cannot be read there holds. A process that ends while read is gone. Only a window process has its environment and
    executable read. The list, the boot time, an owner or this user's start unreadable or malformed raises."""
    inside, uid = folder.rstrip('/') + '/', os.getuid()
    began, ended = window[0] - WINDOW_SLACK, window[1] + WINDOW_SLACK

    def names(value: str) -> bool:
        return value == socket or value.startswith(socket + ',') or value == folder or value.startswith(inside)

    try:
        entries = [entry for entry in os.listdir(PROC) if entry.isdigit()]
    except OSError as error:
        raise Unavailable('the process list cannot be read') from error
    boot = _boot_time()
    for entry in entries:
        base = os.path.join(PROC, entry)
        owner = _owner(base)
        if owner is None:
            continue  # gone while read
        if owner != uid:
            if _readable_direct(base, names):
                return True
            continue  # another user's: not this attempt's, which ran as this user
        started = _started(base, boot)
        if started is None:
            continue  # gone while read
        if not began <= started <= ended:
            if _readable_direct(base, names):
                return True
            continue  # started before or after the attempt's window: none of its launches
        # Inside the window: every field required.
        arguments = _proc_text(base, 'cmdline')
        if arguments is None:
            continue
        if any(names(word) for word in arguments.split('\0') if word):
            return True
        try:
            if names(os.readlink(os.path.join(base, 'cwd'))):
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as error:
            raise Unavailable("a process of this attempt's window cannot be read") from error
        if _executable_digest(base) in executables:
            return True
        environment = _proc_text(base, 'environ')
        if environment is not None and any(names(item.partition('=')[2]) for item in environment.split('\0') if item):
            return True
    return False


def _evidence_remains(runtime, digest, claim, marks, *, attempt=1) -> None:
    """Nothing of the first attempt (or of ATTEMPT) is left, by an affirmative check of its own evidence: no witness
    root in its folder, its recorded private socket positively absent from disk and from the kernel's list, and no
    process of its own (_attempt_process, over the window its claim and result were written in, and the candidate's and
    baseline's executables by digest). Anything found holds; anything that cannot be read or is malformed holds too."""
    folder = forms.location(runtime, digest, attempt)
    try:
        if any(name.startswith('witness-') for name in os.listdir(folder)):
            raise RetryRefused(EVIDENCE_REMAINS)
        socket = json.loads(_evidence_bytes(folder, 'socket.json'), object_pairs_hook=releases._unique)['socket']
        if not isinstance(socket, str) or not socket:
            raise Unavailable('no recorded socket')
        window = (marks['started.json'][3] / 1e9, marks['result.json'][3] / 1e9)
        executables = {claim['candidate']['sha256'], claim['baseline']['sha256']}
        if not all(forms.valid_digest(key) for key in executables):
            raise Unavailable('the claim names no executable to look for')
        if not _absent(socket) or socket in _unix_sockets() or _attempt_process(os.fspath(folder), socket, window,
                                                                                executables):
            raise RetryRefused(EVIDENCE_REMAINS)
    except RetryRefused:
        raise
    except (Unavailable, OSError, ValueError, TypeError, KeyError, UnicodeError, releases.Held):
        raise RetryRefused(EVIDENCE_REMAINS_UNKNOWN) from None


def evidence_preflight(runtime, digest=None) -> str:
    """The first officer's read-only preflight of the one evidence retry, rerunnable at any time: the exact shape and
    the affirmative no-remains check, as the retry itself runs them, and the values its review line binds (2.1.352's,
    2.1.353's and 2.1.358's with their baseline). It writes nothing and claims nothing; a refusal is returned as its
    reason."""
    digest = digest or EVIDENCE_DIGEST
    try:
        first, claim, files, marks = _evidence_attempt(runtime, digest)
        _evidence_remains(runtime, digest, claim, marks)
        if _evidence_attempt(runtime, digest)[2] != files:
            raise RetryRefused(EVIDENCE_CHANGED)
    except RetryRefused as refused:
        return f'held: {refused}'
    baseline = (f" baseline {claim['baseline']['sha256']}"
                if digest in (EVIDENCE_352_DIGEST, EVIDENCE_353_DIGEST, EVIDENCE_358_DIGEST) else '')
    return (f"no remains of the first attempt found; digest {digest}{baseline} started {first['started']} "
            f"result {first['result']} files {files}")


def evidence_approval(digest, first, files, claim):
    """The evidence retry's review line, as a function of its mend: 2.1.352's, 2.1.353's and 2.1.358's each name their
    baseline, from the first attempt's own claim, and their own cases (eight, eight and seven); every other release's
    is the 2.1.351 line."""
    if digest == EVIDENCE_352_DIGEST:
        return lambda mend: EVIDENCE_352_REVIEW.format(
            cases=' '.join(EVIDENCE_352_CASES), digest=digest, baseline=claim['baseline']['sha256'],
            started=first['started'], result=first['result'], files=files, mend=mend, contract=forms.CONTRACT)
    if digest == EVIDENCE_353_DIGEST:
        return lambda mend: EVIDENCE_353_REVIEW.format(
            cases=' '.join(EVIDENCE_353_CASES), digest=digest, baseline=claim['baseline']['sha256'],
            started=first['started'], result=first['result'], files=files, mend=mend, contract=forms.CONTRACT)
    if digest == EVIDENCE_358_DIGEST:
        return lambda mend: EVIDENCE_358_REVIEW.format(
            cases=' '.join(EVIDENCE_358_CASES), digest=digest, baseline=claim['baseline']['sha256'],
            started=first['started'], result=first['result'], files=files, mend=mend, contract=forms.CONTRACT)
    return lambda mend: EVIDENCE_REVIEW.format(digest=digest, started=first['started'], result=first['result'],
                                              files=files, mend=mend, contract=forms.CONTRACT)


def _first_rule(origin):
    """The subscription the first attempt's declaration took: the first compatible one, by the declaration alone."""
    return next(iter(_subscriptions(origin)), None)


def _wall(origin, pool, marks) -> dict:
    """The first attempt's wall, from the origin ledger's retained weekly readings of POOL alone: one ungrouped weekly
    window (so one that applies to every model) read spent at or before the claim was written and again at or after
    the result was, at most WALL_SPAN apart, with one reset after both, and every reading of that window between them
    spent with that same reset. Anything less, or a reading that cannot be read, refuses; nothing is inferred."""
    import sqlite3
    from datetime import UTC, datetime
    from ..ledger import Ledger
    from ..usage_cache import parse
    from ..usage_forecast import same_reset, weekly

    if pool is None or pool != _first_rule(origin):
        raise RetryRefused(WALL_POOL)
    began, ended = (datetime.fromtimestamp(marks[name][3] / 1e9, UTC) for name in ('started.json', 'result.json'))
    try:
        book = Ledger.reading(origin.runtime / 'ledger.sqlite')
        if book is None:
            raise RetryRefused(WALL_UNPROVED)
        with book:
            rows = book.db.execute('SELECT window, read_at, used, resets_at FROM usage_samples '
                                   'WHERE pool=? AND group_name IS NULL', (pool,)).fetchall()
    except RetryRefused:
        raise
    except (sqlite3.Error, OSError):
        raise RetryRefused(WALL_UNPROVED) from None
    for window in sorted({row[0] for row in rows if isinstance(row[0], str) and weekly(row[0])}):
        series = []
        for name, read_at, used, resets_at in rows:
            if name == window:
                at, reset = parse(read_at), parse(resets_at)
                if at is None or reset is None:
                    raise RetryRefused(WALL_UNPROVED)
                series.append((at, read_at, used, reset))
        series.sort(key=lambda item: item[0])
        before = next((item for item in reversed(series) if item[0] <= began), None)
        after = next((item for item in series if item[0] >= ended), None)
        if before is None or after is None or after[0] - before[0] > WALL_SPAN:
            continue
        between = [item for item in series if before[0] <= item[0] <= after[0]]
        if all(type(used) in (int, float) and used >= 1.0 and same_reset(reset, before[3]) and reset > after[0]
               for _, _, used, reset in between):
            return dict(pool=pool, window=window, before=before[1], after=after[1])
    raise RetryRefused(WALL_UNPROVED)


def walled_approval(digest, first, files, pool):
    return lambda mend: WALLED_REVIEW.format(digest=digest, started=first['started'], result=first['result'],
                                             files=files, pool=pool, mend=mend, contract=forms.CONTRACT)


def _claimed_wall(runtime, digest):
    """The wall the reviewed retry's own claim records, or None where it has no claim or records none."""
    path = forms.location(runtime, digest, 2) / 'started.json'
    if not os.path.lexists(path):
        return None
    try:
        retry = _saved_metadata(path)['retry']
        if not forms._retry(retry, 2):
            raise ValueError('invalid retry links')
    except (OSError, ValueError, TypeError, KeyError, RecursionError, releases.Held):
        raise RetryRefused('the reviewed retry cannot be read whole') from None
    return retry.get('wall')


def retry_approval(ship, digest, first, shape):
    """Attempt 2's approval line, as a function of its mend, for a reviewed publication: the shape's own. The held
    spent subscription's names the subscription and inventory its retry's claim recorded, read from that claim and
    never from the ledger, whose readings expire; every other shape's retry records no wall."""
    wall = _claimed_wall(ship.runtime, digest)
    if shape != 'walled':
        if wall is not None:
            raise RetryRefused(WALL_UNRECORDED)
        if shape == 'evidence':  # its line names the first attempt's whole inventory, read again from the folder
            _, claim, files, _ = _evidence_attempt(ship.runtime, digest)
            return evidence_approval(digest, first, files, claim)
        return lambda mend: _approval(digest, first, mend, attempt=2)
    _, _, files, _ = _walled_attempt(ship.runtime, digest)
    if wall is None or wall['files'] != files:
        raise RetryRefused(WALL_UNRECORDED)
    return walled_approval(digest, first, files, wall['pool'])


def _retriable_first(runtime, digest):
    """The first attempt a reviewed retry may take, and which shape it is: the zero-input baseline launch, read
    exactly as before, or else the one held same-version restart launch, or else the one held private preparation, or
    else the one baseline held at a spent subscription, or else the one whole plan held at evidence."""
    try:
        return (*_first_attempt(runtime, digest), 'baseline')
    except RetryRefused as refused:
        if str(refused) != FIRST_NOT_BASELINE:
            raise
    try:
        return (*_restart_attempt(runtime, digest), 'restart')
    except RetryRefused as refused:
        if str(refused) != FIRST_NOT_RETRIABLE:
            raise
    try:
        return (*_preparation_attempt(runtime, digest), 'preparation')
    except RetryRefused as refused:
        if str(refused) != FIRST_NOT_RETRIABLE:
            raise
    try:
        return (*_walled_attempt(runtime, digest)[:2], 'walled')
    except RetryRefused as refused:
        if str(refused) != FIRST_NOT_RETRIABLE:
            raise
    return (*_evidence_attempt(runtime, digest)[:2], 'evidence')


def _second_attempt(runtime, digest, claim):
    """The reviewed retry's two digests, only when it held after exactly its three reservations (the baseline's start,
    its one input and the candidate's resume: one baseline input and no candidate input), as attempt 2 of the first
    attempt's own candidate and baseline. Every reservation is compared by its exact bytes."""
    folder = forms.location(runtime, digest, 2)
    try:
        raws, tickets = _attempt_files(folder)
        started, result = (json.loads(raws[name]) for name in ('started.json', 'result.json'))
        candidate, baseline = SimpleNamespace(sha256=digest), SimpleNamespace(sha256=claim['baseline']['sha256'])
        expected = [reservation_bytes(Step.BASELINE_START, (0, 0, 0), candidate, baseline),
                    reservation_bytes(Step.BASELINE_INPUT, (1, 0, 0), candidate, baseline),
                    reservation_bytes(Step.CANDIDATE_RESUME, (0, 0, 0), candidate, baseline)]
        saved = ([forms.canonical(_saved_metadata(folder / name)) for name in tickets]
                 if tickets == ['00.json', '01.json', '02.json'] else None)
        details = result['details']
        exact = (isinstance(started, dict) and isinstance(result, dict) and saved == expected
                 and forms.canonical([started['contract'], result['contract'], result['state'], result['admission']])
                 == forms.canonical([forms.CONTRACT, forms.CONTRACT, 'held', None])
                 and isinstance(result['stage'], str) and isinstance(details, list) and details
                 and all(type(line) is str for line in details)
                 and isinstance(started['retry'], dict)
                 and forms.canonical(started['retry']['attempt']) == forms.canonical(2)
                 and forms.canonical([started['candidate'], started['baseline']])
                 == forms.canonical([claim['candidate'], claim['baseline']]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, releases.Held):
        raise RetryRefused('the reviewed retry cannot be read whole') from None
    if not exact:
        raise RetryRefused('the reviewed retry is not a held attempt of one baseline input and no candidate input')
    return dict(started=hashlib.sha256(raws['started.json']).hexdigest(),
                result=hashlib.sha256(raws['result.json']).hexdigest())


# The one other reviewed third attempt: after a first attempt held at its same-version restart launch (the
# _restart_attempt shape) and its reviewed retry held at evidence, neither admitted. The retry reached every stage in
# order, each reserved by its exact ticket and every input's receipt saying 'submitted' (_as_planned over every Step),
# its claim is attempt 2 of the first's own candidate, baseline and ship, linked to the first's exact files, and its
# result carries a valid usage. Its whole folder is bound besides by INVENTORY, which the approval names. Only the
# declared first officer, in that seat, takes it (retry_caller.admit), and nothing else about a third attempt changes.
RESTART_THIRD_REVIEW = ('claude release third attempt approved after restart: digest {digest} first {first_started} '
                        '{first_result} second {started} {result} files {files} mend {mend} contract {contract}')
RESTART_THIRD_CALLER = 'this third attempt is taken only by the declared first officer in its own seat'
ENTRY_DIFFERS = "the first attempt's claim is not this ship's entry for the pending release and baseline"
SECOND_NOT_EVIDENCE = 'the reviewed retry is not a held attempt of every stage, its inputs submitted, held at evidence'
INVENTORY_FILES = 256  # a retry folder's bound, in regular files
INVENTORY_FILE_BYTES = 8 * 1024 * 1024  # each one's: above a record capture's own bound (claude_qualification_seat)
INVENTORY_BYTES = 32 * 1024 * 1024  # and all of them together
INVENTORY_CHUNK = 1024 * 1024  # read and hashed incrementally, never held whole


def inventory(folder, *, skip=()) -> str:
    """The SHA-256 of an attempt folder's whole contents: forms.canonical of the sorted list of [name, SHA-256 of its
    raw bytes] for every entry, each a regular file opened without following a link and within its bound. Any other
    entry (a link, a folder, a device), an unreadable file, or more than the bound refuses; it is never skipped.

    SKIP names the attempt folders beneath it (one name, or several), each left out only as a real folder.

    The same recipe by hand, for a folder that holds regular files only:
    sha256( json.dumps(sorted([name, sha256(bytes).hexdigest()] for each file), sort_keys=True,
                       separators=(',', ':')) + '\\n' ), the JSON in ASCII."""
    pairs, total = [], 0
    skipped = {skip} if isinstance(skip, str) else set(skip or ())
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name in skipped and entry.is_dir(follow_symlinks=False):
                continue  # only the named attempt folders, as real folders, stand outside the files it binds
            if len(pairs) >= INVENTORY_FILES or not entry.is_file(follow_symlinks=False):
                raise ValueError('not an attempt folder of bounded regular files')
            descriptor = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(descriptor, 'rb') as stream:
                if not os.path.samestat(os.fstat(stream.fileno()), entry.stat(follow_symlinks=False)):
                    raise ValueError('an attempt file changed while it was read')
                digest, size = hashlib.sha256(), 0
                while chunk := stream.read(INVENTORY_CHUNK):
                    size += len(chunk)
                    total += len(chunk)
                    if size > INVENTORY_FILE_BYTES or total > INVENTORY_BYTES:
                        raise ValueError('an attempt folder is larger than its bound')
                    digest.update(chunk)
            pairs.append([entry.name, digest.hexdigest()])
    return hashlib.sha256(forms.canonical(sorted(pairs))).hexdigest()


def _second_after_restart(runtime, digest, first, claim):
    """The reviewed retry's two digests and its folder's inventory, only when it is exactly the retry held at evidence
    of the held restart above: compared by exact bytes against the plan and the first attempt's own claim."""
    folder = forms.location(runtime, digest, 2)
    try:
        raws, tickets = _attempt_files(folder)
        started, result = (json.loads(raws[name], object_pairs_hook=releases._unique)
                           for name in ('started.json', 'result.json'))  # duplicate fields refuse
        exact = (isinstance(started, dict) and isinstance(result, dict)
                 and raws['result.json'] == forms.canonical(result)
                 and started.keys() == STARTED_KEYS | {'retry'}
                 and result.keys() == RESULT_KEYS | {'usage'} and meter.valid(result['usage'])
                 and forms.canonical([started['contract'], result['contract'], result['state'], result['stage'],
                                      result['admission']])
                 == forms.canonical([forms.CONTRACT, forms.CONTRACT, 'held', 'evidence', None])
                 and isinstance(result['details'], list) and result['details']
                 and all(type(line) is str for line in result['details'])
                 and forms.canonical([started['candidate'], started['baseline'], started['ship']])
                 == forms.canonical([claim['candidate'], claim['baseline'], claim['ship']])
                 and forms._retry(started['retry'], 2)
                 and forms.canonical(started['retry']['first']) == forms.canonical(first)
                 # Its whole claim, by its raw bytes: the first attempt's own entry and this retry's links.
                 and raws['started.json'] == forms.canonical(dict(claim, retry=started['retry'])))
        exact = exact and _as_planned(folder, tickets, tuple(Step), digest, claim['baseline']['sha256'])
        files = inventory(folder) if exact else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, releases.Held):
        raise RetryRefused('the reviewed retry cannot be read whole') from None
    if not exact:
        raise RetryRefused(SECOND_NOT_EVIDENCE)
    return dict(started=hashlib.sha256(raws['started.json']).hexdigest(),
                result=hashlib.sha256(raws['result.json']).hexdigest()), files


# One more reviewed third attempt: after a first attempt held at evidence that its reviewed retry may take
# (_evidence_attempt, read exactly as that retry reads it), and that very retry, linked to it, held at the candidate's
# same-version restart by the grouped unread stop before its last input, as measured on 2.1.358. The retry reserved
# every stage from the baseline's start to that restart in order, each by its exact ticket; the five earlier inputs'
# receipts say 'submitted' and the restart's says 'not submitted', each by its exact bytes, and an uncertain or absent
# receipt refuses. Its result is held at that stage with no admission, a valid usage, the stop as its first line and
# then only case lines, distinct and in contract order, bash-restart's missing observation among them. Its folder holds
# exactly the claim, the result, the plan's numbered files, the socket, the shapes reading, the private home (every
# stage 'private') and the subscription, and at most the hold notices: no witness root and no folder. Each earlier
# attempt is bound by its whole inventory and checked for remains independently, the first officer alone takes it, on
# a fresh line of its own naming both attempts' files and inventories, the stage and a mend strictly newer than the
# code the retry ran; the review is never the retry's own. Any other later stop of such a retry has no third attempt.
EVIDENCE_THIRD_STAGE = Step.CANDIDATE_RESTART
EVIDENCE_THIRD_REVIEW = ('claude release third attempt approved after evidence and a restart hold, no remains of either '
                         'attempt found: digest {digest} first {first_started} {first_result} files {first_files} '
                         'second {started} {result} files {files} stage {stage} mend {mend} contract {contract}')
EVIDENCE_THIRD_CALLER = ('a third attempt after evidence and a restart hold is taken only by the declared first officer '
                         'in its own seat')
SECOND_NOT_RESTART = ('the reviewed retry is not a held attempt through the same-version restart, its last input not '
                      'submitted, held at the grouped unread stop')
EVIDENCE_THIRD_CHANGED = 'an earlier attempt changed since its review'
EVIDENCE_THIRD_REUSED = "the review is the reviewed retry's own; a third attempt needs a fresh approval of its own"
SECOND_LINKS = frozenset(('attempt', 'review', 'mend', 'running', 'first'))


def _restart_lines(details) -> bool:
    """The held retry's details exactly: the grouped unread stop first, then only case lines, each of a distinct
    contract case in contract order, its reason non-empty and on one line, ending in that case's exact expected form,
    bash-restart's missing observation among them."""
    if not details or details[0] != GROUPED_UNPROVED:
        return False
    found = []
    for line in details[1:]:
        case = next((case for case in forms.CASES if line.startswith(f'{case.name}: ')
                     and line.endswith(f' (expected: {case.form})')), None)
        if case is None:
            return False
        reason = line[len(case.name) + 2:-len(f' (expected: {case.form})')]
        if not reason.strip() or reason != reason.strip() or '\n' in reason or '\r' in reason:
            return False
        found.append(case.name)
    names = [case.name for case in forms.CASES]
    return (len(set(found)) == len(found) and found == sorted(found, key=names.index)
            and case_line(EVIDENCE_CASE, 'missing observation') in details[1:])


def _second_after_evidence(runtime, digest, first, claim):
    """The reviewed retry's two digests, its folder's whole inventory and its files' identities, only when it is
    exactly the held restart above, attempt 2 of the first attempt's own entry and linked to its exact files. Read
    only; the identities are the same before and after."""
    return _held_at_restart(runtime, digest, claim, attempt=2, links=dict(first=first))


def _held_at_restart(runtime, digest, claim, *, attempt, links):
    """The held restart above, of ATTEMPT (2, the reviewed retry; or 3, the reviewed third attempt, on the fourth
    attempt's route alone): its two digests, its folder's whole inventory and its files' identities, only when it is
    exactly that shape, that attempt of the first attempt's own entry, and its claim links exactly LINKS, the earlier
    attempts' files (the first's; for attempt 3 the retry's too). Read only; the identities are the same before and
    after."""
    from .claude_qualification_seat import HOME_STAGES, PRIVATE_HOME

    unreadable = ('the reviewed retry cannot be read whole' if attempt == 2
                  else 'the reviewed third attempt cannot be read whole')
    refused = SECOND_NOT_RESTART if attempt == 2 else THIRD_NOT_RESTART
    expected = SECOND_LINKS if attempt == 2 else THIRD_LINKS
    folder = forms.location(runtime, digest, attempt)
    try:
        with os.scandir(folder) as items:
            entries = {item.name: item.is_file(follow_symlinks=False) for item in items}
    except OSError:
        raise RetryRefused(unreadable) from None
    numbered = {name for name in entries if name[:2].isdigit()}
    if not (EVIDENCE_FILES <= entries.keys() <= EVIDENCE_FILES | numbered | PREPARATION_NOTICES
            and all(entries.values())):
        raise RetryRefused(refused)  # another shape, a witness root, a folder or another file
    files = sorted(entries)
    try:
        marks = _marks(folder, files)
        raws, tickets = _attempt_files(folder)
        started, result = (json.loads(raws[name], object_pairs_hook=releases._unique)
                           for name in ('started.json', 'result.json'))  # duplicate fields refuse
        evidence = {name: _evidence_bytes(folder, name) for name in ('socket.json', PRIVATE_HOME, SUBSCRIPTION)}
        socket = json.loads(evidence['socket.json'], object_pairs_hook=releases._unique)
        exact = (isinstance(started, dict) and started.keys() == STARTED_KEYS | {'retry'}
                 and isinstance(started['retry'], dict) and started['retry'].keys() == expected
                 and forms._retry(started['retry'], attempt)
                 and all(forms.canonical(started['retry'][name]) == forms.canonical(link)
                         for name, link in links.items()) and links.keys() == expected & {'first', 'second'}
                 # Its whole claim, by its raw bytes: the first attempt's own entry and this retry's links.
                 and raws['started.json'] == forms.canonical(dict(claim, retry=started['retry']))
                 and isinstance(result, dict) and result.keys() == RESULT_KEYS | {'usage'}
                 and raws['result.json'] == forms.canonical(result) and meter.valid(result['usage'])
                 and forms.canonical([result['contract'], result['state'], result['stage'], result['admission']])
                 == forms.canonical([forms.CONTRACT, 'held', EVIDENCE_THIRD_STAGE.value, None])
                 and isinstance(result['details'], list) and all(type(line) is str for line in result['details'])
                 and _restart_lines(result['details'])
                 and isinstance(socket, dict) and isinstance(socket.get('socket'), str) and socket['socket']
                 and evidence['socket.json']
                 == forms.canonical({'contract': forms.CONTRACT, 'socket': socket['socket']})
                 and evidence[PRIVATE_HOME] == forms.canonical(
                     {'contract': forms.CONTRACT, 'home': dict.fromkeys(HOME_STAGES, 'private')})
                 and _subscription_shape(evidence[SUBSCRIPTION]))
        if exact:  # every stage to the restart, its five earlier inputs submitted and its own not
            exact = _as_planned(folder, tickets, RESTART_STEPS, digest, claim['baseline']['sha256'],
                                last_input=INPUT_NOT_SUBMITTED)
        inventoried = inventory(folder) if exact else None
        if exact and _marks(folder, files) != marks:
            raise ValueError('a file of an earlier reviewed attempt changed while it was read')
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, releases.Held):
        raise RetryRefused(unreadable) from None
    if not exact:
        raise RetryRefused(refused)
    return (dict(started=hashlib.sha256(raws['started.json']).hexdigest(),
                 result=hashlib.sha256(raws['result.json']).hexdigest()), inventoried, marks)


def _evidence_restart(runtime, digest):
    """Both earlier attempts of the shape above, as one reading: (first's files, first's claim, the retry's files,
    both inventories, both attempts' file identities). The first attempt is read with the third attempt's own folder
    allowed beside the retry's; anything less than exactly this shape refuses."""
    first, claim, first_files, first_marks = _evidence_attempt(runtime, digest, third=True)
    if not os.path.lexists(forms.location(runtime, digest, 2) / 'started.json'):
        raise RetryRefused(EVIDENCE_NO_THIRD)  # no reviewed retry: as before
    try:
        second, files, marks = _second_after_evidence(runtime, digest, first, claim)
    except RetryRefused as unfit:
        if str(unfit) == SECOND_NOT_RESTART:
            raise RetryRefused(EVIDENCE_NO_THIRD) from None  # any other later stop: as before
        raise
    return first, claim, second, dict(first=first_files, second=files), dict(first=first_marks, second=marks)


def _evidence_first_beside_third(runtime, digest):
    """The first attempt of the evidence-restart shape, read under the lock with the third attempt's folder allowed."""
    return _evidence_attempt(runtime, digest, third=True)


def _second_review(runtime, digest):
    """The review the reviewed retry's own claim records, by its full id."""
    try:
        return _saved_metadata(forms.location(runtime, digest, 2) / 'started.json')['retry']['review']
    except (OSError, ValueError, TypeError, KeyError, RecursionError, releases.Held):
        raise RetryRefused('the reviewed retry cannot be read whole') from None


def evidence_third_preflight(runtime, digest) -> str:
    """The first officer's read-only preflight of the third attempt after evidence and a restart hold, rerunnable at
    any time: the exact shape of both earlier attempts and the affirmative no-remains check of each, as the attempt
    itself runs them, and the values its review line binds. It writes nothing and claims nothing; a refusal is
    returned as its reason."""
    try:
        first, claim, second, files, marks = _evidence_restart(runtime, digest)
        _evidence_remains(runtime, digest, claim, marks['first'])
        _evidence_remains(runtime, digest, claim, marks['second'], attempt=2)
        if _evidence_restart(runtime, digest)[3] != files:
            raise RetryRefused(EVIDENCE_THIRD_CHANGED)
    except RetryRefused as refused:
        return f'held: {refused}'
    return (f"no remains of either attempt found; digest {digest} first {first['started']} {first['result']} "
            f"files {files['first']} second {second['started']} {second['result']} files {files['second']} "
            f"stage {EVIDENCE_THIRD_STAGE.value}")


def third_chain(runtime, digest):
    """The earlier attempts a reviewed third attempt stands on, as one reading for the attempt and for its
    publication: (first's files, first's claim, the retry's files, shape, inventories or None). The shape is
    'baseline' (a held zero-input first attempt and its retry held after three reservations, exactly as before),
    'restart' (the held restart above and its retry held at evidence, with the retry's inventory) or
    'evidence-restart' (a first attempt held at evidence and its retry held at the restart's grouped unread stop, with
    both inventories). Anything else refuses, as before."""
    try:
        first, claim = _first_attempt(runtime, digest)
    except RetryRefused as refused:
        if str(refused) != FIRST_NOT_BASELINE:
            raise
        try:
            first, claim = _restart_attempt(runtime, digest)
        except RetryRefused:
            try:
                _preparation_attempt(runtime, digest)
            except RetryRefused:
                try:
                    _walled_attempt(runtime, digest)
                except RetryRefused as walled:
                    if str(walled) != WALLED_OTHER_DIGEST:
                        try:
                            _evidence_attempt(runtime, digest, third=True)
                        except RetryRefused as held:
                            if str(held) != EVIDENCE_OTHER_DIGEST:
                                raise refused from None
                            raise RetryRefused(EVIDENCE_NO_THIRD) from None
                        first, claim, second, files, _ = _evidence_restart(runtime, digest)
                        return first, claim, second, 'evidence-restart', files
                raise RetryRefused(WALLED_NO_THIRD) from None
            raise RetryRefused(PREPARATION_NO_THIRD) from None
        if not os.path.lexists(forms.location(runtime, digest, 2) / 'started.json'):
            raise RetryRefused(RESTART_NO_THIRD)  # no reviewed retry: as before
        try:
            second, files = _second_after_restart(runtime, digest, first, claim)
        except RetryRefused as unfit:
            if str(unfit) == SECOND_NOT_EVIDENCE:
                raise RetryRefused(RESTART_NO_THIRD) from None
            raise
        return first, claim, second, 'restart', files
    return first, claim, _second_attempt(runtime, digest, claim), 'baseline', None


def third_approval(digest, first, second, shape, files):
    """The approval line of a third attempt of SHAPE, as a function of its mend: the existing line for the baseline
    shape, naming the retry's files; the restart shape's own line, naming both attempts' files and the inventory; and
    the evidence-restart shape's own, naming both attempts' files and inventories and the retry's stage."""
    if shape == 'baseline':
        return lambda mend: _approval(digest, second, mend, attempt=3)
    if shape == 'evidence-restart':
        return lambda mend: EVIDENCE_THIRD_REVIEW.format(
            digest=digest, first_started=first['started'], first_result=first['result'], first_files=files['first'],
            started=second['started'], result=second['result'], files=files['second'],
            stage=EVIDENCE_THIRD_STAGE.value, mend=mend, contract=forms.CONTRACT)
    return lambda mend: RESTART_THIRD_REVIEW.format(
        digest=digest, first_started=first['started'], first_result=first['result'], started=second['started'],
        result=second['result'], files=files, mend=mend, contract=forms.CONTRACT)


# One reviewed fourth attempt, of one measured history alone: Claude Code 2.1.358 (EVIDENCE_358_DIGEST) beside its
# 2.1.331 baseline (FOURTH_BASELINE), whose first attempt held at evidence, whose reviewed retry held at the
# candidate's same-version restart by the grouped unread stop before its last input, and whose reviewed third attempt,
# linked to both, held at that same stop in that same shape. The stop was the reader's: the grouped unread proof read a
# finished Agent notice as queued, which the landed reader correction settles on both measured orders
# (READER_CORRECTION); the running code must contain it. All three attempts are bound by their files and whole
# inventories, each checked for remains independently, and the invocation record must show each reviewed attempt taken
# exactly once on its own review, its outcome recorded, held. The first officer alone takes it, on a fresh line of its
# own naming all three attempts' files and inventories, the stage, the correction and a mend strictly newer than the
# code the third attempt ran; the review is never an earlier attempt's own. Any other digest, baseline or history has
# no fourth attempt, and nothing of the limits, the contract, its exclusions, the usage or the publication changes.
FOURTH_BASELINE = '4c00839cf46beb2b38ec310105f2d538f7f9321fe46c636299b74bcab94626b1'
FOURTH_STAGE = Step.CANDIDATE_RESTART
READER_CORRECTION = ('75195d083d5da22105934a206b545cbfd5529e5c',  # the queued finished child on both measured orders
                     '32dd5566ad09e5379a314e8560a9f4ef64957003',  # its consumption proved inside one launch
                     '292cd82cf1de0f0dd690a595422030a6bce83242')  # the paired inbox watch in one proved launch
FOURTH_REVIEW = ('claude release fourth attempt approved after evidence and two restart holds, on the grouped unread '
                 'proof the landed reader corrects, no remains of any attempt found: digest {digest} first '
                 '{first_started} {first_result} files {first_files} second {second_started} {second_result} files '
                 '{second_files} third {third_started} {third_result} files {third_files} stage {stage} correction '
                 '{correction} mend {mend} contract {contract}')
FOURTH_CALLER = 'a fourth attempt is taken only by the declared first officer in its own seat'
FOURTH_NONE = ('no fourth attempt is offered but after the one measured history: evidence, then two holds at the '
               'grouped unread stop of the same-version restart')
THIRD_NOT_RESTART = ('the reviewed third attempt is not a held attempt through the same-version restart, its last '
                     'input not submitted, held at the grouped unread stop')
THIRD_LINKS = SECOND_LINKS | {'second'}
FOURTH_CHANGED = 'an earlier attempt changed since its review'
FOURTH_REUSED = "the review is an earlier attempt's own; a fourth attempt needs a fresh approval of its own"
FOURTH_INVOKED = 'the earlier reviewed attempts are not each recorded as taken once on their own review and held'
CORRECTION_MISSING = 'the running code does not contain the landed reader correction of the grouped unread proof'
HELD_OUTCOMES = {2: 'the reviewed retry held at ', 3: 'the reviewed third attempt held at '}  # the command's own words


def fourth_history(runtime, digest):
    """The three earlier attempts the one reviewed fourth attempt stands on, as one reading for the attempt and for its
    publication: (first's files, first's claim, the later attempts' files by name, inventories by name, file identities
    by name). The first attempt is read as its retry read it, with the later attempts' folders beside it; the retry
    and the third attempt each exactly as the held restart above, linked in turn. Anything else refuses."""
    if digest != EVIDENCE_358_DIGEST:
        raise RetryRefused(FOURTH_NONE)
    first, claim, first_files, first_marks = _evidence_attempt(runtime, digest, fourth=True)
    try:
        baseline = claim['baseline']['sha256']
    except (TypeError, KeyError):
        raise RetryRefused(FOURTH_NONE) from None
    if baseline != FOURTH_BASELINE:
        raise RetryRefused(FOURTH_NONE)
    if not all(os.path.lexists(forms.location(runtime, digest, number) / 'started.json') for number in (2, 3)):
        raise RetryRefused(FOURTH_NONE)
    try:
        second, second_files, second_marks = _second_after_evidence(runtime, digest, first, claim)
        third, third_files, third_marks = _held_at_restart(runtime, digest, claim, attempt=3,
                                                           links=dict(first=first, second=second))
    except RetryRefused as unfit:
        if str(unfit) in (SECOND_NOT_RESTART, THIRD_NOT_RESTART):
            raise RetryRefused(FOURTH_NONE) from None
        raise
    return (first, claim, dict(second=second, third=third),
            dict(first=first_files, second=second_files, third=third_files),
            dict(first=first_marks, second=second_marks, third=third_marks))


def _evidence_first_beside_fourth(runtime, digest):
    """The first attempt of the fourth attempt's history, read under the lock with the later attempts' folders."""
    return _evidence_attempt(runtime, digest, fourth=True)


def _earlier_reviews(runtime, digest):
    """The reviews the reviewed retry's and the reviewed third attempt's own claims record, by their full ids."""
    reviews = {}
    for number in (2, 3):
        try:
            reviews[number] = _saved_metadata(forms.location(runtime, digest, number) / 'started.json')['retry'][
                'review']
        except (OSError, ValueError, TypeError, KeyError, RecursionError, releases.Held):
            raise RetryRefused(FOURTH_CHANGED) from None
    return reviews


def _invoked_once(runtime, digest, reviews):
    """The invocation record (retry_caller.JOURNAL) shows the reviewed retry and the reviewed third attempt of DIGEST
    each asked exactly once, on the review its own claim records, and that invocation closed by exactly one outcome
    line of its own process: exit 1, nothing raised, the command's own held words at the measured stage. No other line
    of either attempt of this digest, open, settled or closed, stands. The fourth attempt's own lines are not read."""
    from .. import retry_caller

    path = runtime / 'program-releases' / forms.PROGRAM / retry_caller.JOURNAL
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError('no invocation record')
        entries = [json.loads(line) for line in path.read_bytes().decode().splitlines() if line.strip()]
    except (OSError, ValueError, UnicodeError):
        raise RetryRefused(FOURTH_INVOKED) from None
    if not all(isinstance(entry, dict) for entry in entries):
        raise RetryRefused(FOURTH_INVOKED)
    for number, review in reviews.items():
        lines = [entry for entry in entries if entry.get('digest') == digest and entry.get('attempt') == number]
        asked = [entry for entry in lines if entry.get('act') == 'asked']
        closed = [entry for entry in lines if entry.get('act') != 'asked']
        if len(asked) != 1 or len(closed) != 1 or asked[0].get('review') != review:
            raise RetryRefused(FOURTH_INVOKED)
        outcome, words = closed[0], HELD_OUTCOMES[number] + FOURTH_STAGE.value + ' ('
        if (outcome.get('act') != 'outcome' or retry_caller._identity(outcome) != retry_caller._identity(asked[0])
                or type(outcome.get('exit')) is not int or outcome['exit'] != 1 or 'raised' in outcome
                or not isinstance(outcome.get('outcome'), str) or not outcome['outcome'].startswith(words)):
            raise RetryRefused(FOURTH_INVOKED)


def _fourth_remains(runtime, digest, claim, marks) -> None:
    """Nothing of any of the three earlier attempts is left, each by its own affirmative check (_evidence_remains)."""
    for number, name in ((1, 'first'), (2, 'second'), (3, 'third')):
        _evidence_remains(runtime, digest, claim, marks[name], attempt=number)


def fourth_approval(digest, first, links, files):
    """The fourth attempt's approval line, as a function of its mend: all three attempts' files and inventories, the
    stage, the reader correction and the contract."""
    return lambda mend: FOURTH_REVIEW.format(
        digest=digest, first_started=first['started'], first_result=first['result'], first_files=files['first'],
        second_started=links['second']['started'], second_result=links['second']['result'],
        second_files=files['second'], third_started=links['third']['started'],
        third_result=links['third']['result'], third_files=files['third'], stage=FOURTH_STAGE.value,
        correction=' '.join(READER_CORRECTION), mend=mend, contract=forms.CONTRACT)


def evidence_fourth_preflight(runtime, digest) -> str:
    """The first officer's read-only preflight of the one reviewed fourth attempt, rerunnable at any time: the exact
    history of the three earlier attempts, the affirmative no-remains check of each and the invocation record, as the
    attempt itself runs them, and the values its review line binds. It writes nothing and claims nothing; a refusal is
    returned as its reason. The mend and the running code are the attempt's own checks."""
    try:
        first, claim, links, files, marks = fourth_history(runtime, digest)
        _fourth_remains(runtime, digest, claim, marks)
        _invoked_once(runtime, digest, _earlier_reviews(runtime, digest))
        if fourth_history(runtime, digest)[2:4] != (links, files):
            raise RetryRefused(FOURTH_CHANGED)
    except RetryRefused as refused:
        return f'held: {refused}'
    return (f"no remains of any attempt found; digest {digest} first {first['started']} {first['result']} "
            f"files {files['first']} second {links['second']['started']} {links['second']['result']} "
            f"files {files['second']} third {links['third']['started']} {links['third']['result']} "
            f"files {files['third']} stage {FOURTH_STAGE.value} correction {' '.join(READER_CORRECTION)}")


def _review(ship, review):
    """The captain's own message, by its full id, from a captain seat of this ship (never another ship's)."""
    from .. import post

    captains = {name for name, spec in ship.seats.items() if getattr(spec, 'role', None) == 'captain'}
    try:
        message = post.Store(ship.runtime).get(review)
    except (ShipError, OSError, ValueError):
        raise RetryRefused('the review message cannot be read') from None
    if message.id != review:
        raise RetryRefused('the review is named by its full message id')
    if message.sender not in captains or message.kind not in ('answer', 'order', 'report'):
        raise RetryRefused("the review is not this ship's captain's own message")
    return message


def _approval(digest, first, mend, *, attempt=2):
    """The approval line of ATTEMPT: attempt 2 names the first attempt's files, attempt 3 the reviewed retry's."""
    form = RETRY_REVIEW if attempt == 2 else THIRD_REVIEW
    return form.format(digest=digest, started=first['started'], result=first['result'], mend=mend,
                       contract=forms.CONTRACT)


def _recent(message, now) -> bool:
    at = message.at if message.at.tzinfo is not None else None
    return at is not None and now - timedelta(hours=REVIEW_HOURS) <= at <= now


MEND_NOT_NEWER = 'the reviewed mend is not strictly newer than the code the reviewed retry ran'
PREVIOUS_RUNNING_UNKNOWN = 'the code the reviewed retry ran cannot be read'


def _previous_running(runtime, digest, attempt=2):
    """The commit the reviewed retry (attempt 2), or for a fourth attempt the reviewed third attempt, recorded as
    running, from its own started.json; refuses unknown."""
    try:
        started = json.loads((forms.location(runtime, digest, attempt) / 'started.json').read_text(),
                             object_pairs_hook=releases._unique)
        running = started['retry']['running']
    except (OSError, ValueError, KeyError, TypeError):
        raise RetryRefused(PREVIOUS_RUNNING_UNKNOWN) from None
    if not isinstance(running, str) or len(running) != 40 or any(c not in '0123456789abcdef' for c in running):
        raise RetryRefused(PREVIOUS_RUNNING_UNKNOWN)
    return running


def _newer(ship, digest, mend, descends, previous_attempt=2):
    """A third attempt's mend descends strictly from the code the reviewed retry ran, and a fourth attempt's from the
    code the reviewed third attempt ran (PREVIOUS_ATTEMPT): equal, older, unrelated, missing or uncertain history all
    refuse. The running-contains-mend check stays as well."""
    previous = _previous_running(ship.runtime, digest, previous_attempt)
    if mend == previous:
        raise RetryRefused(MEND_NOT_NEWER)
    try:
        newer = descends(previous, mend)
    except Exception:
        newer = False
    if newer is not True:
        raise RetryRefused(MEND_NOT_NEWER)


def _reviewed(ship, review, digest, first, *, now, running, contains, attempt=2, approval=None, descends=None):
    """The captain's review message: its whole body exactly one approval line (a final newline allowed), naming this
    digest, these first-attempt files and the contract, and a mend the running code contains; never dated ahead,
    and from the last REVIEW_HOURS. Returns the message, the mend's commit and the running commit."""
    import re

    message = _review(ship, review)
    if not _recent(message, now()):
        raise RetryRefused(f'the review is not from the last {REVIEW_HOURS} hours')
    body = message.body[:-1] if message.body.endswith('\n') else message.body
    line = approval('MEND') if approval is not None else _approval(digest, first, 'MEND', attempt=attempt)
    match = re.fullmatch(re.escape(line).replace('MEND', '([0-9a-f]{40})'), body)
    if match is None:
        raise RetryRefused('the review is not exactly one approval of exactly this retry of this first attempt')
    mend = match[1]
    commit = running()
    try:
        inside = contains(mend, commit)
    except Exception:
        inside = False
    if not inside:
        raise RetryRefused('the running code does not contain the reviewed mend')
    if attempt == 3:
        _newer(ship, digest, mend, descends or _contains(ship))
    elif attempt == 4:
        _newer(ship, digest, mend, descends or _contains(ship), previous_attempt=3)
        _corrected(commit, contains)
    return message, mend, commit


def _corrected(commit, contains) -> None:
    """The running code contains every commit of the landed reader correction (READER_CORRECTION)."""
    for correction in READER_CORRECTION:
        try:
            inside = contains(correction, commit)
        except Exception:
            inside = False
        if inside is not True:
            raise RetryRefused(CORRECTION_MISSING)


def _running_commit(ship):
    """The commit of the code running this retry: only the ship's own installed copy, recorded as good, with no copy
    operation pending, and only when this very process runs from it."""
    from .. import copy_state, install

    selected = copy_state.select(ship.folder)
    if selected.checkout or selected.qd is None or selected.warning is not None or selected.fact is None:
        raise RetryRefused("the retry runs only from the ship's own installed copy, with no copy operation pending")
    if not install.running_from(selected.qd.parent):
        raise RetryRefused("this process is not the ship's installed copy")
    return selected.fact['commit']


def _contains(ship):
    """Whether the mend is the running commit or one of its ancestors, in the ship's own framework checkout."""
    import subprocess
    from .. import install

    def contains(mend, commit):
        repo = install.source_repo(ship)
        done = subprocess.run(['git', '-C', str(repo), 'merge-base', '--is-ancestor', mend, commit],
                              capture_output=True, timeout=30)
        return done.returncode == 0
    return contains


def _first_officer(ship, reason=RESTART_THIRD_CALLER):
    """The restart shape's third attempt, and the retry of a held private preparation, are the declared first
    officer's alone, proved running in its own seat: retry_caller.admit's officer branch, with an operator shell
    refused too."""
    from .. import retry_caller

    try:
        caller = retry_caller.admit(ship)
    except ShipError as error:
        raise RetryRefused(f'{reason} ({error})') from None
    if getattr(caller, 'seat', None) is None:
        raise RetryRefused(reason)
    return caller


def retry(ship, digest, review, *, attempt=2, transport=None, sweep=None, clock=time.time, now=None, running=None,
          contains=None, descends=None) -> Result:
    """Take the one reviewed second attempt of DIGEST on the captain's REVIEW message, or with ATTEMPT 3 its one
    reviewed third attempt, after the second held, on a new mend and a fresh review naming the second's own files.
    An explicit operator action: the service never calls it. Raises RetryRefused before any claim; returns the
    attempt's result otherwise."""
    from datetime import UTC, datetime

    if type(attempt) is not int or attempt not in RETRY_ATTEMPTS:
        raise RetryRefused('a reviewed attempt is attempt 2, attempt 3 or the one measured fourth attempt')
    spent_reason = SPENT_REASONS[attempt]
    config = getattr(ship, 'release_qualification', None)
    if config is None:
        raise RetryRefused('release qualification is not declared')
    if not forms.valid_digest(digest):
        raise RetryRefused('invalid candidate digest')
    now = now or (lambda: datetime.now(UTC))
    running = running or (lambda: _running_commit(ship))
    contains = contains or _contains(ship)
    descends = descends or contains  # is-ancestor: strictness is _newer's own, by the equality it refuses
    sweep = sweep or (lambda: observe_sweep(config.sweep_timer, clock))
    if transport is None:
        from .claude_qualification_seat import open_collector
        transport = lambda candidate, executable: open_collector(ship, candidate, executable, attempt=attempt)
    retried = forms.location(ship.runtime, digest, attempt)
    if os.path.lexists(retried / 'started.json'):
        saved = saved_result(ship.runtime, digest, attempt=attempt)
        if saved is not None and saved.state == 'claimed':
            saved = _settle_interrupted(ship.runtime, digest, attempt=attempt) or saved
        if saved is not None and saved.state == 'held':
            report_hold(ship, digest, saved, attempt=attempt)
        raise RetryRefused(spent_reason, spent=True)
    files = approval = wall = marks = pool = links = None
    if attempt == 2:
        first, claim, shape = _retriable_first(ship.runtime, digest)
        named = first  # attempt 2 is approved on the first attempt's own files
        if shape == 'preparation':
            _first_officer(ship, PREPARATION_CALLER)  # whoever enters, by the command or directly
        elif shape == 'walled':
            _first_officer(ship, WALLED_CALLER)  # whoever enters, by the command or directly
            _, _, files, marks = _walled_attempt(ship.runtime, digest)
            pool = _first_rule(ship)
            wall = dict(files=files, **_wall(ship, pool, marks))  # proved here, from the ledger, before any review
            approval = walled_approval(digest, first, files, pool)
        elif shape == 'evidence':
            _first_officer(ship, EVIDENCE_CALLER)  # whoever enters, by the command or directly
            _, _, files, marks = _evidence_attempt(ship.runtime, digest)
            _evidence_remains(ship.runtime, digest, claim, marks)
            approval = evidence_approval(digest, first, files, claim)
    elif attempt == 4:
        shape = 'fourth'
        first, claim, links, files, marks = fourth_history(ship.runtime, digest)
        named = links['third']
        _first_officer(ship, FOURTH_CALLER)  # whoever enters, by the command or directly
        reviews = _earlier_reviews(ship.runtime, digest)
        if review in reviews.values():
            raise RetryRefused(FOURTH_REUSED)  # an earlier attempt's approval never stands for this one
        _fourth_remains(ship.runtime, digest, claim, marks)
        _invoked_once(ship.runtime, digest, reviews)
        if fourth_history(ship.runtime, digest)[2:5] != (links, files, marks):
            raise RetryRefused(FOURTH_CHANGED)
        approval = fourth_approval(digest, first, links, files)
    else:
        first, claim, named, shape, files = third_chain(ship.runtime, digest)
        if shape == 'restart':
            _first_officer(ship)  # whoever enters, by the command or directly
            approval = third_approval(digest, first, named, shape, files)
        elif shape == 'evidence-restart':
            _first_officer(ship, EVIDENCE_THIRD_CALLER)  # whoever enters, by the command or directly
            if review == _second_review(ship.runtime, digest):
                raise RetryRefused(EVIDENCE_THIRD_REUSED)  # the retry's own approval never stands for this one
            again = _evidence_restart(ship.runtime, digest)
            if (again[0], again[2], again[3]) != (first, named, files):
                raise RetryRefused(EVIDENCE_THIRD_CHANGED)
            marks = again[4]
            _evidence_remains(ship.runtime, digest, claim, marks['first'])
            _evidence_remains(ship.runtime, digest, claim, marks['second'], attempt=2)
            approval = third_approval(digest, first, named, shape, files)
    message, mend, commit = _reviewed(ship, review, digest, named, now=now, running=running, contains=contains,
                                      attempt=attempt, approval=approval, descends=descends)
    try:
        candidate = releases.staged_candidate(ship.runtime)
        pin = ship.program_pins.get(forms.PROGRAM)
        baseline = forms.Artifact(releases._active_version(pin), pin.sha256)
    except (OSError, releases.Held, ValueError, AttributeError):
        raise RetryRefused('the verified pending release or the baseline pin cannot be read') from None
    if candidate is None or candidate.sha256 != digest or candidate.receipt() != claim.get('candidate'):
        raise RetryRefused('the verified pending release is not the one the first attempt claimed')
    if dict(version=baseline.version, sha256=baseline.sha256) != claim.get('baseline'):
        raise RetryRefused('the baseline pin is not the one the first attempt ran')
    current_entry = lambda: hashlib.sha256(forms.canonical(_entry(ship, candidate, baseline))).hexdigest()
    if ((attempt == 3 and shape in ('restart', 'evidence-restart') or attempt == 4
         or shape in ('preparation', 'walled', 'evidence'))
            and current_entry() != first['started']):
        raise RetryRefused(ENTRY_DIFFERS)  # the first attempt's whole claim, as this ship would write it now
    try:
        private_declaration(ship, candidate, retried / 'private')
        choose_subscription(ship)  # no subscription with room, or one unknown: nothing is claimed
    except PrivateForm as refusal:
        raise RetryRefused(str(refusal)) from None
    third = at_claim = None
    if attempt == 4:
        def third():
            """Everything the fourth attempt stands on, decided again under the lock before its claim: all three
            earlier attempts' exact files, inventories and identities and the no-remains check of each, the
            invocation record, the staged release's whole receipt and the baseline pin, the review read again as a
            fresh approval of exactly these and never an earlier attempt's own, the strictly newer running mend with
            the reader correction, and the first attempt's entry."""
            try:
                again = fourth_history(ship.runtime, digest)
            except RetryRefused:
                raise RetryRefused(FOURTH_CHANGED) from None
            if (again[0], again[2], again[3], again[4]) != (first, links, files, marks):
                raise RetryRefused(FOURTH_CHANGED)
            _fourth_remains(ship.runtime, digest, claim, marks)  # again under the lock
            reviews_now = _earlier_reviews(ship.runtime, digest)
            if review in reviews_now.values():
                raise RetryRefused(FOURTH_REUSED)
            _invoked_once(ship.runtime, digest, reviews_now)
            try:
                staged = releases.staged_candidate(ship.runtime)
                current = ship.program_pins.get(forms.PROGRAM)
                active = forms.Artifact(releases._active_version(current), current.sha256)
            except (OSError, releases.Held, ValueError, AttributeError):
                raise RetryRefused('the verified pending release or the baseline pin cannot be read') from None
            if staged is None or staged.receipt() != claim.get('candidate') or staged != candidate:
                raise RetryRefused('the verified pending release changed since its review')
            if active != baseline or current != pin:
                raise RetryRefused('the baseline pin changed since its review')
            reviewed, mended, running_now = _reviewed(ship, review, digest, named, now=now, running=running,
                                                      contains=contains, attempt=4, approval=approval,
                                                      descends=descends)  # strictly newer, again under the lock
            if (reviewed.body, mended, running_now) != (message.body, mend, commit):
                raise RetryRefused('the review or the running mend changed since its review')
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)

        def at_claim():
            """Once the artifacts are verified again and the sweep is read, at the claim itself: the review still
            fresh, the first attempt's entry still this ship's, the invocation record unchanged, and nothing of any
            earlier attempt left."""
            if not _recent(message, now()):
                raise RetryRefused(f'the review is not from the last {REVIEW_HOURS} hours')
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)
            _invoked_once(ship.runtime, digest, reviews)
            _fourth_remains(ship.runtime, digest, claim, marks)
    elif attempt == 3 and shape == 'evidence-restart':
        def third():
            """Everything this third attempt stands on, decided again under the lock before its claim: both earlier
            attempts' exact files, inventories and identities and the no-remains check of each, the staged release's
            whole receipt and the baseline pin, the review read again as a fresh approval of exactly these and never
            the retry's own, the strictly newer running mend, and the first attempt's entry."""
            try:
                again = _evidence_restart(ship.runtime, digest)
            except RetryRefused:
                raise RetryRefused(EVIDENCE_THIRD_CHANGED) from None
            if (again[0], again[2], again[3], again[4]) != (first, named, files, marks):
                raise RetryRefused(EVIDENCE_THIRD_CHANGED)
            _evidence_remains(ship.runtime, digest, claim, marks['first'])  # again under the lock
            _evidence_remains(ship.runtime, digest, claim, marks['second'], attempt=2)
            if review == _second_review(ship.runtime, digest):
                raise RetryRefused(EVIDENCE_THIRD_REUSED)
            try:
                staged = releases.staged_candidate(ship.runtime)
                current = ship.program_pins.get(forms.PROGRAM)
                active = forms.Artifact(releases._active_version(current), current.sha256)
            except (OSError, releases.Held, ValueError, AttributeError):
                raise RetryRefused('the verified pending release or the baseline pin cannot be read') from None
            if staged is None or staged.receipt() != claim.get('candidate') or staged != candidate:
                raise RetryRefused('the verified pending release changed since its review')
            if active != baseline or current != pin:
                raise RetryRefused('the baseline pin changed since its review')
            reviewed, mended, running_now = _reviewed(ship, review, digest, named, now=now, running=running,
                                                      contains=contains, attempt=3, approval=approval,
                                                      descends=descends)  # strictly newer, again under the lock
            if (reviewed.body, mended, running_now) != (message.body, mend, commit):
                raise RetryRefused('the review or the running mend changed since its review')
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)

        def at_claim():
            """Once the artifacts are verified again and the sweep is read, at the claim itself: the review still
            fresh, the first attempt's entry still this ship's, and nothing of either earlier attempt left."""
            if not _recent(message, now()):
                raise RetryRefused(f'the review is not from the last {REVIEW_HOURS} hours')
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)
            _evidence_remains(ship.runtime, digest, claim, marks['first'])
            _evidence_remains(ship.runtime, digest, claim, marks['second'], attempt=2)
    elif attempt == 3 and shape == 'restart':
        def third():
            """Everything this third attempt stands on, decided again under the lock before its claim: both earlier
            attempts' exact files and the retry's inventory, the staged release's whole receipt and the baseline pin,
            the review read again as a fresh approval of exactly these, and the running mend."""
            try:
                again = _second_after_restart(ship.runtime, digest, first, claim)
            except RetryRefused:
                raise RetryRefused('the reviewed retry changed since its review') from None
            if again != (named, files):
                raise RetryRefused('the reviewed retry changed since its review')
            try:
                staged = releases.staged_candidate(ship.runtime)
                current = ship.program_pins.get(forms.PROGRAM)
                active = forms.Artifact(releases._active_version(current), current.sha256)
            except (OSError, releases.Held, ValueError, AttributeError):
                raise RetryRefused('the verified pending release or the baseline pin cannot be read') from None
            if staged is None or staged.receipt() != claim.get('candidate') or staged != candidate:
                raise RetryRefused('the verified pending release changed since its review')
            if active != baseline or current != pin:
                raise RetryRefused('the baseline pin changed since its review')
            reviewed, mended, running_now = _reviewed(ship, review, digest, named, now=now, running=running,
                                                      contains=contains, attempt=3, approval=approval,
                                                      descends=descends)  # strictly newer, again under the lock
            if (reviewed.body, mended, running_now) != (message.body, mend, commit):
                raise RetryRefused('the review or the running mend changed since its review')
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)

        def at_claim():
            """Once the artifacts are verified again and the sweep is read, at the claim itself: the review still
            fresh and the first attempt's entry still this ship's."""
            if not _recent(message, now()):
                raise RetryRefused(f'the review is not from the last {REVIEW_HOURS} hours')
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)
    elif attempt == 3:
        def third():
            """Everything attempt 3 stands on, decided again under the lock: the reviewed retry's files, the staged
            release's receipt (its signed manifest's digest with it) and the baseline pin, and the running mend."""
            if _second_attempt(ship.runtime, digest, claim) != named:
                raise RetryRefused('the reviewed retry changed since its review')
            try:
                staged = releases.staged_candidate(ship.runtime)
                current = ship.program_pins.get(forms.PROGRAM)
                active = forms.Artifact(releases._active_version(current), current.sha256)
            except (OSError, releases.Held, ValueError, AttributeError):
                raise RetryRefused('the verified pending release or the baseline pin cannot be read') from None
            if staged is None or staged.receipt() != claim.get('candidate') or staged != candidate:
                raise RetryRefused('the verified pending release changed since its review')
            if active != baseline or current != pin:
                raise RetryRefused('the baseline pin changed since its review')
            try:
                inside = running() == commit and contains(mend, commit)
            except Exception:
                inside = False
            if not inside:
                raise RetryRefused('the running code is no longer the reviewed mend')
            _newer(ship, digest, mend, descends)  # strictly newer than the retry's own code, again under the lock
    elif shape == 'walled':
        def third():
            """Everything the retry of the held spent subscription stands on, decided again under the lock: the first
            attempt's files, inventory and identities, the staged release and the baseline pin, the review and the
            running mend, the claim as this ship's entry, and the wall, proved again from the ledger as it was."""
            try:
                again = _walled_attempt(ship.runtime, digest)
            except RetryRefused:
                raise RetryRefused(WALLED_CHANGED) from None
            if (again[0], again[2], again[3]) != (first, files, marks):
                raise RetryRefused(WALLED_CHANGED)
            try:
                staged = releases.staged_candidate(ship.runtime)
                current = ship.program_pins.get(forms.PROGRAM)
                active = forms.Artifact(releases._active_version(current), current.sha256)
            except (OSError, releases.Held, ValueError, AttributeError):
                raise RetryRefused('the verified pending release or the baseline pin cannot be read') from None
            if staged is None or staged.receipt() != claim.get('candidate') or staged != candidate:
                raise RetryRefused('the verified pending release changed since its review')
            if active != baseline or current != pin:
                raise RetryRefused('the baseline pin changed since its review')
            again, mended, running_now = _reviewed(ship, review, digest, first, now=now, running=running,
                                                   contains=contains, approval=approval)
            if (again.body, mended, running_now) != (message.body, mend, commit):
                raise RetryRefused('the review or the running mend changed since its review')
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)
            try:
                proved = dict(files=files, **_wall(ship, _first_rule(ship), marks))
            except RetryRefused:
                raise RetryRefused(WALL_CHANGED) from None
            if proved != wall:
                raise RetryRefused(WALL_CHANGED)

        def at_claim():
            """At the claim itself, after the slow steps: the first attempt's claim still this ship's entry."""
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)
    elif shape == 'evidence':
        def third():
            """Everything the retry of the whole plan held at evidence stands on, decided again under the lock: the
            first attempt's files, inventory and identities, the staged release and the baseline pin, the review and
            the running mend, and the claim as this ship's entry."""
            try:
                again = _evidence_attempt(ship.runtime, digest)
            except RetryRefused:
                raise RetryRefused(EVIDENCE_CHANGED) from None
            if (again[0], again[2], again[3]) != (first, files, marks):
                raise RetryRefused(EVIDENCE_CHANGED)
            _evidence_remains(ship.runtime, digest, again[1], again[3])  # again under the lock
            try:
                staged = releases.staged_candidate(ship.runtime)
                current = ship.program_pins.get(forms.PROGRAM)
                active = forms.Artifact(releases._active_version(current), current.sha256)
            except (OSError, releases.Held, ValueError, AttributeError):
                raise RetryRefused('the verified pending release or the baseline pin cannot be read') from None
            if staged is None or staged.receipt() != claim.get('candidate') or staged != candidate:
                raise RetryRefused('the verified pending release changed since its review')
            if active != baseline or current != pin:
                raise RetryRefused('the baseline pin changed since its review')
            again, mended, running_now = _reviewed(ship, review, digest, first, now=now, running=running,
                                                   contains=contains, approval=approval)
            if (again.body, mended, running_now) != (message.body, mend, commit):
                raise RetryRefused('the review or the running mend changed since its review')
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)

        def at_claim():
            """At the claim itself, after the slow steps: the first attempt's claim still this ship's entry."""
            if current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)
            _evidence_remains(ship.runtime, digest, claim, marks)  # and at the claim itself
    elif shape in ('restart', 'preparation'):
        def third():
            """Everything a retry of the held restart, or of the held private preparation, stands on, decided again
            under the lock, never wider than before it: the first attempt's files, the staged release and the baseline
            pin, the review itself and the running mend; for the private preparation, its whole claim as this ship's
            entry too."""
            try:
                staged = releases.staged_candidate(ship.runtime)
                current = ship.program_pins.get(forms.PROGRAM)
                active = forms.Artifact(releases._active_version(current), current.sha256)
            except (OSError, releases.Held, ValueError, AttributeError):
                raise RetryRefused('the verified pending release or the baseline pin cannot be read') from None
            if staged is None or staged.receipt() != claim.get('candidate') or staged != candidate:
                raise RetryRefused('the verified pending release changed since its review')
            if active != baseline or current != pin:
                raise RetryRefused('the baseline pin changed since its review')
            again, mended, running_now = _reviewed(ship, review, digest, first, now=now, running=running,
                                                   contains=contains)
            if (again.body, mended, running_now) != (message.body, mend, commit):
                raise RetryRefused('the review or the running mend changed since its review')
            if shape == 'preparation' and current_entry() != first['started']:
                raise RetryRefused(ENTRY_DIFFERS)

        if shape == 'preparation':
            def at_claim():
                """At the claim itself, after the slow steps: the first attempt's claim still this ship's entry."""
                if current_entry() != first['started']:
                    raise RetryRefused(ENTRY_DIFFERS)
    try:
        result = _retry_locked(ship, digest, review, first, mend, commit, candidate, pin, baseline,
                               transport=transport, sweep=sweep, clock=clock, fresh=lambda: _recent(message, now()),
                               attempt=attempt, second=(named if attempt == 3 else links['second'] if attempt == 4
                                                        else None), third=third,
                               reread={'restart': _restart_attempt, 'preparation': _preparation_attempt,
                                       'walled': _walled_attempt, 'evidence': _evidence_attempt,
                                       'evidence-restart': _evidence_first_beside_third,
                                       'fourth': _evidence_first_beside_fourth}.get(shape),
                               at_claim=at_claim, wall=wall, third_link=links['third'] if attempt == 4 else None)
    except RetryRefused:
        raise
    except (OSError, releases.Held, ValueError, ProgramPinError):
        if not os.path.lexists(retried / 'started.json'):
            raise RetryRefused('verified artifact or qualification storage unavailable; nothing was claimed') from None
        result = saved_result(ship.runtime, digest, attempt=attempt) or Result(
            'held', 'storage', ('verified artifact or qualification storage unavailable',))
    if result.state == 'held':
        report_hold(ship, digest, result, attempt=attempt)
    return result


def _retry_locked(ship, digest, review, first, mend, commit, candidate, pin, baseline, *, transport, sweep, clock,
                  fresh, attempt=2, second=None, third=None, reread=None, at_claim=None, wall=None, third_link=None):
    folder_name = forms.FOLDERS[attempt]
    spent_reason, running_reason = SPENT_REASONS[attempt], RUNNING_REASONS[attempt]
    with releases._directory(ship.runtime) as root, releases._state_folder(root) as source:
        with releases._directory(source.path / 'qualifications', 0o700, create_in=source) as parent:
            lock = releases._owned_file(parent.path / 'attempt.lock', os.O_RDWR | os.O_CREAT, 0o600)
            try:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if os.path.lexists(forms.location(ship.runtime, digest, attempt) / 'started.json'):
                        raise RetryRefused(running_reason, spent=True) from None
                    return Result('deferred', 'preflight', ('qualification already running',))
                # Held to the terminal result: everything below is decided again under the lock.
                if (reread or _first_attempt)(ship.runtime, digest)[0] != first:
                    raise RetryRefused('the first attempt changed since its review')
                if not fresh():
                    raise RetryRefused(f'the review is not from the last {REVIEW_HOURS} hours')
                if third is not None:
                    third()
                with releases._directory(parent.path / digest, 0o700) as attempted, \
                        releases._directory(attempted.path / folder_name, 0o700, create_in=attempted) as folder:
                    if os.path.lexists(folder.path / 'started.json'):
                        raise RetryRefused(spent_reason, spent=True)
                    pin.verified()  # both artifacts are verified again before the claim
                    with releases.verified_executable(ship.runtime, candidate) as executable:
                        if reason := _blocked(sweep, clock):
                            return Result('deferred', 'preflight', (reason,))
                        if at_claim is not None:
                            at_claim()  # after the slow steps above, nothing yet claimed
                        try:
                            choice = choose_subscription(ship)  # read again at the claim itself
                        except PrivateForm as refusal:
                            raise RetryRefused(str(refusal)) from None
                        entry = dict(_entry(ship, candidate, baseline), retry=dict(
                            attempt=attempt, review=review, mend=mend, running=commit, first=first,
                            **({'second': second} if second is not None else {}),
                            **({'third': third_link} if third_link is not None else {}),
                            **({'wall': wall} if wall is not None else {})))
                        _publish(folder, 'started.json', forms.canonical(entry))  # consumed, before any launch
                        _record_choice(folder, choice)
                        # The same private route, budget and witnesses as the service's own attempt.
                        prior = getattr(getattr(ship, 'release_qualification', None), 'witnesses', None)
                        with chosen(choice, folder.path / SUBSCRIPTION):
                            result = _measure(ship.runtime, folder, candidate, baseline, prior=prior,
                                              transport=transport, executable=executable, sweep=sweep, clock=clock)
                        return _terminal(folder, result)
            finally:
                os.close(lock)


def settlement_finding(ship, digest, attempt, review, settle):
    """What a reviewed attempt's own files prove, for a settlement of one invocation's unrecorded outcome
    (retry_caller.settle): 'unclaimed', 'held' or 'evidence', handed to ``settle(found, folder)`` while the attempt
    lock is still held, and its answer returned. Nothing here writes. ShipError for anything less than proof: the
    lock held by a running attempt; the qualification history before this attempt not readable whole; an attempt
    folder holding anything but no claim; a claim of another candidate, attempt or review; a claim without a whole
    terminal result; a result or its tickets not readable whole; evidence its admission does not prove. Why an
    invocation took nothing is never inferred: an absent claim is proved by reading the digest's folder whole."""
    if type(attempt) is not int or attempt not in RETRY_ATTEMPTS or not forms.valid_digest(digest):
        raise ShipError('a settlement names a reviewed attempt (2, 3 or 4) of a valid digest; nothing was settled')
    first = forms.location(ship.runtime, digest)
    folder = forms.location(ship.runtime, digest, attempt)
    try:
        lock = releases._owned_file(first.parent / 'attempt.lock', os.O_RDWR, 0o600)
    except (OSError, releases.Held):
        raise ShipError('the qualification history cannot be read: no attempt lock; nothing was settled') from None
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ShipError('an attempt of this digest holds its lock: nothing was settled') from None
        try:
            for earlier in range(1, attempt):  # the first attempt, and before a third the reviewed retry, whole
                _attempt_files(forms.location(ship.runtime, digest, earlier))
            present = folder.name in os.listdir(first)
            if present and (os.path.islink(folder) or not os.path.isdir(folder)):
                raise ValueError('not an attempt folder')
            contents = os.listdir(folder) if present else []
        except (OSError, ValueError, TypeError, KeyError, RecursionError, releases.Held, RetryRefused):
            raise ShipError('the qualification history cannot be read whole; nothing was settled') from None
        if not contents:
            return settle('unclaimed', folder)  # no claim, result, ticket or evidence: this attempt was not taken
        if 'started.json' not in contents:
            raise ShipError("the attempt's folder holds files but no claim: its outcome is not certain; "
                            'nothing was settled')
        try:
            claim = _saved_metadata(folder / 'started.json')
            retry = claim['retry']
            ours = (forms.canonical([claim['contract'], claim['candidate']['sha256'], retry['attempt']])
                    == forms.canonical([forms.CONTRACT, digest, attempt]) and retry['review'] == review)
        except (OSError, ValueError, TypeError, KeyError, RecursionError, releases.Held):
            raise ShipError("the attempt's claim cannot be read whole; nothing was settled") from None
        if not ours:
            raise ShipError("the attempt's claim names another candidate, attempt or review; nothing was settled")
        if 'result.json' not in contents:
            raise ShipError('the attempt is claimed and its result is not known: running the retry again settles '
                            'the attempt first; nothing was settled')
        try:
            _attempt_files(folder)  # the claim and result whole, and the result's keys
            result = _saved_metadata(folder / 'result.json')
            spend(folder)  # every reservation ticket readable whole
            terminal = (forms.canonical(result['contract']) == forms.canonical(forms.CONTRACT)
                        and result['state'] in ('held', EVIDENCE_ONLY) and isinstance(result['stage'], str)
                        and isinstance(result['details'], list) and result['details']
                        and all(type(line) is str for line in result['details']))
            if terminal and result['state'] == EVIDENCE_ONLY:
                terminal = forms.read(ship.runtime, digest, result['admission'], attempt=attempt) is not None
        except (OSError, ValueError, TypeError, KeyError, RecursionError, releases.Held, RetryRefused):
            raise ShipError("the attempt's result or tickets cannot be read whole; nothing was settled") from None
        if not terminal:
            raise ShipError("the attempt's result is not a terminal result it proves; nothing was settled")
        return settle('evidence' if result['state'] == EVIDENCE_ONLY else 'held', folder)
    finally:
        os.close(lock)


class Schedule:
    """Only the enabled ship's background worker reads the staged receipt and timer."""

    def __init__(self):
        self.worker = None
        self.due = 0.0

    def tick(self, ship):
        if not getattr(ship, 'release_qualification', None) or time.monotonic() < self.due:
            return
        if self.worker is not None and self.worker.is_alive():
            return
        self.worker = threading.Thread(target=self.work, args=(ship,), name='release-qualification', daemon=True)
        self.worker.start()

    def work(self, ship):
        try:
            run_pending(ship)
        except (OSError, ValueError, ShipError, releases.Held):
            pass  # the status reading can show the hold; retry only discovery of work or posting, never a claimed action
        finally:
            self.due = time.monotonic() + 30
