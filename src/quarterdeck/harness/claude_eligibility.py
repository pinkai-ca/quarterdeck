"""Which audited Claude reader gates an admitted release may read as its measured forms, and on which rows.

A qualification's admission (claude_admission) is evidence only. This module is the one place that turns it into a
reader binding, and it does so only where every part is proved:

- the admission is complete under its contract, every case at its own executable identity;
- each gate's cases were observed natively or by a same-digest witness; a gate whose case is one of the four
  contract exclusions or the observed grouped restart stays unbound and keeps its hold, and so does a gate with an
  advisory phone case (forms.ADVISORY): never a pass, never a hold on the release;
- the reading's launch ran the admitted executable (its launch evidence names the digest the pin verified) at the
  admitted native version;
- every row of that version in the record lies in the launch's own suffix, after the prefix proved before it started.

Anything partial, mixed or unreadable gives UNBOUND, and every matcher keeps its old version pin and its hold. The
admitted version reads only as the forms measured on MEASURED, the version whose shapes the qualification checks: a
form measured only on an earlier release is never extended to it.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import threading

from . import claude_admission as forms

MEASURED = '2.1.331'  # claude_background.LINKED_VERSION: the forms the qualification's shapes were measured on
POLICY = 2  # the original binding policy, including the literal 2.1.351 join
GROUPED_POLICY = 3  # only the release whose observed restart exclusion changes what a binding admits
# A gate bound on a release whose supported form differs from MEASURED's: its matcher keeps the release's own version,
# never aliased to MEASURED nor added to a MEASURED-only set, so no MEASURED form is read on it. 2.1.351 restarts as a
# group (claude_background.GROUPED_RESTART_VERSIONS, read on its literal release), and none of 2.1.331's one-exit,
# remote or restart-run relaunch forms was measured on it: its bash-restart case proves the grouped form, binds the
# gate, and admits nothing of the one-exit reader.
PRESERVED = {'bash-restart': frozenset({'2.1.351'})}
SOURCES = frozenset({forms.NATIVE, forms.WITNESS})

# Each audited gate and the admission cases that prove it. A gate binds only when all its cases are native or
# witnessed; the reader's version checks of that gate then take the admitted version.
GATES = {
    'remote-resume': ('remote-resume',),
    'remote-wake': ('remote-wake',),
    'root-turn': ('root-turn', 'wrapped-paste'),
    'queue': ('working-queue', 'queue-settlement'),
    'bash-timed': ('bash-timed',),
    'background-stop': ('background-stop',),
    'child': ('child',),
    'watch': ('own-watch', 'busy-watch'),
    'bash-restart': ('bash-restart',),
    'manual-compact': ('manual-compact',),
    'reactive-compact': ('reactive-compact',),
    'model': ('model',),
    'effort': ('effort',),
    'terminal-overload': ('terminal-overload',),
    'usage-refusal': ('usage-refusal',),
}

# Audited gates that hold even under a complete admission: a path they need cannot prove its launch's ownership, so
# a partial binding would read the record while the control acting on it refuses.
HELD_GATES = {
    'model': "the control's answer compares the launch's own version, with no record to prove it by",
    'effort': 'the request-bound effort check takes a bare version, with no record to prove it by',
}


@dataclass(frozen=True)
class Binding:
    """One reading's admitted version and its bound gates; UNBOUND admits nothing."""

    version: str | None = None
    sha256: str | None = None
    gates: frozenset = frozenset()

    def __post_init__(self):
        object.__setattr__(self, 'gates', frozenset(self.gates))  # one immutable, hashable value per reading

    def admits(self, gate: str, version: object) -> bool:
        return self.version is not None and version == self.version and gate in self.gates

    def measured(self, gate: str, version):
        """The version a gate's matcher compares: MEASURED for an admitted row, the row's own otherwise, and the row's
        own wherever the gate keeps that release's own form (PRESERVED)."""
        return MEASURED if self.admits(gate, version) and not self.preserved(gate) else version

    def preserved(self, gate: str) -> bool:
        """Whether this binding's release keeps its own form at GATE (PRESERVED): bound, never read as MEASURED."""
        return isinstance(self.version, str) and self.version in PRESERVED.get(gate, ())

    def versions(self, gate: str, base) -> frozenset:
        """A gate's measured set, with the admitted version only where the set holds MEASURED."""
        base = frozenset(base)
        if self.version is None or gate not in self.gates or MEASURED not in base or self.preserved(gate):
            return base
        return base | {self.version}

    @property
    def key(self) -> tuple:
        """The binding's part of a reading's identity and of its caches."""
        policy = GROUPED_POLICY if self.version == forms.GROUPED_VERSION else POLICY
        return (policy, self.version, self.sha256, tuple(sorted(self.gates))) if self.version is not None else ()


UNBOUND = Binding()


def admitted_gates(admission: forms.Admission | None) -> frozenset | None:
    """The central check: the gates a complete admission binds, or None for any partial or mixed set.

    An exclusion or an advisory case leaves its gate unbound; any other source, a missing case or an identity that
    differs refuses the whole admission, so no gate binds from a partial set.
    """
    if admission is None or admission.candidate.version == MEASURED:
        return None
    observed = {item.name: item for item in admission.observations}
    if tuple(observed) != tuple(forms.BY_NAME):
        return None
    for case in forms.CASES:
        artifact = admission.baseline if case.step in forms.BASELINE_STEPS else admission.candidate
        if forms.difference(case, observed[case.name], artifact) is not None:
            return None
    gates = set()
    for gate, cases in GATES.items():
        sources = {observed[name].source for name in cases}
        if forms.grouped_case(gate, admission.candidate.version):
            if sources != {forms.EXCLUDED}:
                return None
            continue
        if sources <= SOURCES:
            gates.add(gate)
        elif not (sources == {forms.EXCLUDED} and all(name in forms.EXCLUSIONS for name in cases)
                  or sources == {forms.ADVISED} and all(name in forms.ADVISORY for name in cases)):
            return None
    return frozenset(gates - HELD_GATES.keys())


JOURNAL_FIELD = 'program_evidence'  # the launch journal's own copy of a launch's executable evidence


def journal_evidence(launched) -> dict | None:
    """What a launch's journal event keeps of its executable evidence (admission_keys.launch_evidence): the digest
    the pin verified, the native version, and for a resume the joined prefix. Only an admitted pin's launch has any."""
    evidence = getattr(launched, 'program_evidence', None)
    if not isinstance(evidence, dict) or evidence.keys() != {'sha256', 'prefix'}:
        return None
    prefix = evidence['prefix']
    kept = None if prefix is None else {key: prefix[key] for key in ('session', 'device', 'inode', 'length', 'sha256')}
    return {'sha256': evidence['sha256'], 'version': getattr(launched, 'version', None), 'prefix': kept}


@dataclass(frozen=True)
class Range:
    start: int  # the byte where the launch's own rows begin
    start_sha256: str | None  # the digest of the bytes before it, measured before the launch; None at 0
    sha256: str  # the executable the launch ran
    version: str


def _range(evidence, record, first: bool, info) -> Range | None:
    if not isinstance(evidence, dict) or evidence.keys() != {'sha256', 'version', 'prefix'}:
        return None
    digest, version, prefix = evidence['sha256'], evidence['version'], evidence['prefix']
    if not forms.valid_digest(digest) or not isinstance(version, str) or not forms.VERSION.fullmatch(version):
        return None
    if prefix is None:
        return Range(0, None, digest, version) if first else None  # a new conversation begins the record
    if (not isinstance(prefix, dict) or prefix.keys() != {'session', 'device', 'inode', 'length', 'sha256'}
            or prefix['session'] != Path(record).stem or (prefix['device'], prefix['inode']) != (info.st_dev, info.st_ino)
            or type(prefix['length']) is not int or prefix['length'] <= 0 or not forms.valid_digest(prefix['sha256'])):
        return None
    return Range(prefix['length'], prefix['sha256'], digest, version)


def ranges(events, record, info) -> tuple[Range, ...] | None:
    """The proved launches of a record's journal: the unbroken run of launches with executable evidence that ends at
    its newest launch, in order, each beginning after the last. None where any boundary is malformed or overlaps; an
    event with no evidence (an older launch, or one without an admitted pin) ends nothing and begins nothing proved."""
    own = [event for event in events if event.get('record') == str(record)]
    run = []
    for index in range(len(own) - 1, -1, -1):
        evidence = own[index].get(JOURNAL_FIELD)
        if evidence is None:
            break
        found = _range(evidence, record, index == 0, info)
        if found is None:
            return None
        run.append(found)
    run.reverse()
    if any(later.start <= earlier.start for earlier, later in zip(run, run[1:])):
        return None  # overlapping or unordered boundaries prove no range
    return tuple(run)


CHUNK = 1024 * 1024


def proved(record, run: tuple[Range, ...], admitted: forms.Artifact) -> bool:
    """Every boundary's prefix digest holds, and the admitted version appears only inside the admitted launches'
    ranges: nowhere before the run, nor inside a range another executable or version wrote."""
    from .record_file import bound_of, open_record, past_bound

    if not run:
        return False
    needle = f'"{admitted.version}"'.encode()
    starts = [item.start for item in run]
    # The regions the admitted version must not appear in: before the run, and every range not the admitted one's.
    closed = [(0, run[0].start)]
    for index, item in enumerate(run):
        if (item.sha256, item.version) != (admitted.sha256, admitted.version):
            closed.append((item.start, starts[index + 1] if index + 1 < len(run) else None))
    bound = bound_of(record, PROGRAM_READER)
    descriptor, info = open_record(record)
    try:
        if info.st_size > bound:
            raise past_bound(record, info.st_size, bound)
        if info.st_size < starts[-1]:
            return False
        digest, offset, tail, boundaries = hashlib.sha256(), 0, b'', list(run)
        while True:
            part = os.read(descriptor, CHUNK)
            if not part:
                break
            # Check every boundary this chunk reaches, then the closed regions it overlaps.
            while boundaries and boundaries[0].start <= offset + len(part):
                item = boundaries.pop(0)
                if item.start_sha256 is not None:
                    edge = digest.copy()
                    edge.update(part[:item.start - offset])
                    if (edge.hexdigest() != item.start_sha256
                            or part[item.start - offset - 1:item.start - offset] != b'\n'):
                        return False
            window = tail + part
            base = offset - len(tail)
            at = window.find(needle)
            while at != -1:
                if any(low <= base + at < (high if high is not None else float('inf')) for low, high in closed):
                    return False
                at = window.find(needle, at + 1)
            digest.update(part)
            offset += len(part)
            tail = window[-(len(needle) - 1):] if len(needle) > 1 else b''
        return not boundaries and offset <= bound
    finally:
        os.close(descriptor)


PROGRAM_READER = 'claude'
_proved: dict = {}  # a run proved once for a record's identity, its boundaries and its size
_proved_lock = threading.Lock()
_PROVED_LIMIT = 256


def bind_record(runtime, reference, trusted, record, live=None, target=None) -> Binding:
    """The binding of one reading of a record whose journal is ``trusted``'s; UNBOUND unless every part is proved.

    ``reference`` is the Claude pin's (executable digest, admission digest), as admission_keys.reference gives it.

    ``live`` is the seat's current launch, if one runs: a Claude launch must already be joined in the journal (to
    ``target``, its record), or rows it wrote before its join could sit in another launch's range.
    """
    from ..ship import ShipError
    from .. import seat_files, trusted_files
    if reference is None or len(reference) != 2 or record is None or trusted is None:
        return UNBOUND
    try:
        admission = forms.resolve(Path(runtime), *reference)
        gates = admitted_gates(admission)
        if not gates:
            return UNBOUND
        text = seat_files.read_text(Path(trusted) / trusted_files.LAUNCHES) or ''
        events = [json.loads(line) for line in text.splitlines() if line.strip()]
        if live is not None and getattr(live, 'harness', None) == forms.PROGRAM:
            # The running launch is joined: its own event names its record and its start.
            if target is None or not any(event.get('record') == str(target) and event.get('at') == getattr(live, 'at', None)
                                         for event in events):
                return UNBOUND
        info = Path(record).stat()
        run = ranges(events, record, info)
        if not run or info.st_size < run[-1].start or not any((item.sha256, item.version) == (admission.candidate.sha256, admission.candidate.version)
                              for item in run):
            return UNBOUND
        # The run's bytes before its last boundary are proved once. A last range the admitted launch wrote may grow
        # without a new proof; any other last range is closed to the admitted version, so its growth is read again.
        grows = (run[-1].sha256, run[-1].version) != (admission.candidate.sha256, admission.candidate.version)
        key = (info.st_dev, info.st_ino, info.st_size if grows else None, run, admission.candidate)
        with _proved_lock:
            known = _proved.get(key)
        if known is None:
            known = proved(Path(record), run, admission.candidate)
            with _proved_lock:
                if len(_proved) >= _PROVED_LIMIT:
                    _proved.clear()
                _proved[key] = known
        return Binding(admission.candidate.version, admission.candidate.sha256, gates) if known else UNBOUND
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ShipError):
        return UNBOUND  # an unreadable or changing proof holds: the reading stays unbound


def bind(seat, record) -> Binding:
    """A seat's reading of one of its records."""
    from ..ship import ShipError
    from . import admission_keys

    ship = getattr(seat, 'ship', None)
    reference = admission_keys.reference(ship) if ship is not None else None
    if reference is None:
        return UNBOUND  # the ordinary case: no pin names an admission
    try:
        live, target = seat.launched(), seat.lookup_record()
    except (OSError, ValueError, AttributeError, ShipError):
        return UNBOUND  # an unreadable launch holds the reading unbound
    return bind_record(ship.runtime, reference, getattr(seat, 'trusted', None), record, live, target)


def binder(runtime, reference, trusted, live=None, target=None):
    """A reader's binder for a seat known only by its saved facts (the accounting child, attribution)."""
    if reference is None or len(reference) != 2:
        return None
    return lambda record: bind_record(runtime, reference, trusted, record, live, target)


class Attribution:
    """Attribution's binders: a record binds only through the one seat folder whose launch journal names it, with that
    seat's live launch joined where it runs, by the same proof as every other reading. A record two journals name,
    or one no journal names, reads unbound."""

    def __init__(self, runtime, reference, live=None):
        self.runtime = runtime
        self.reference = tuple(reference) if reference is not None and len(reference) == 2 else None
        self.live = dict(live or {})  # seat folder -> (its live launch, the record it is joined to)

    def binding(self, reader, record, folders) -> Binding:
        if self.reference is None or reader != forms.PROGRAM or len(folders) != 1:
            return UNBOUND
        folder = next(iter(folders))
        live, target = self.live.get(Path(folder), (None, None))
        return bind_record(self.runtime, self.reference, folder, record, live, target)

    @staticmethod
    def adapter(adapter, binding: Binding):
        if not binding.key or not hasattr(adapter, 'with_reading_binding'):
            return adapter
        return adapter.with_reading_binding(lambda record: binding)


_UNREAD_LAUNCH = type('UnreadLaunch', (), {'harness': forms.PROGRAM})()


def attribution_for(ship, seats) -> Attribution | None:
    """The service's attribution binders: its ship's pin reference and each seat's live launch and joined record."""
    from ..ship import ShipError
    from . import admission_keys

    reference = admission_keys.reference(ship) if ship is not None else None
    if reference is None:
        return None
    live = {}
    for seat in seats:
        try:
            live[Path(seat.trusted)] = seat.launched(), seat.lookup_record()
        except (OSError, ValueError, AttributeError, ShipError):
            # Unreadable: taken as a running Claude launch that is not joined, so no record of the seat binds.
            live[Path(seat.trusted)] = _UNREAD_LAUNCH, None
    return Attribution(ship.runtime, reference, live)
