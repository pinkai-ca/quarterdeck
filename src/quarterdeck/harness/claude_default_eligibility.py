"""Whether a complete Claude admission may become the default.

``admitted_gates`` is the only authority for which gates bind. A returned set binds those gates; the two control
gates stay held with their own reasons; any other gate outside the set is an approved exclusion. None binds no
ordinary gate. Ordinary gates and reactive compaction block while they are not bound. Usage refusal does not:
a spent allowance moves the seat, and an unrecognized refusal is already named on the status line. A first wave
is only the case where reactive compaction is the one remaining block, and that case is not eligible. This module
does not stage a policy file, publish a release, or move a seat. Accounting is bound only when that set contains
every ordinary gate. The tests then prove a synthetic measured record accounts, through the ledger, to known tokens.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import admission_keys
from . import claude_admission as forms
from . import claude_eligibility as eligibility

BOUND = 'bound'
HELD = 'held'
EXCLUDED = 'excluded'
ADVISORY = 'advisory'  # a phone case (forms.ADVISORY): unbound, its reader holds stay, and it never blocks
ACCOUNTING = 'accounting'
ACCOUNTING_HOLD = 'synthetic measured-form accounting not proved'
NO_ADMISSION_HOLD = 'partial admission: no admission'
MEASURED_HOLD = 'partial admission: candidate version is the measured release'

# Ordinary crew reading blocks while these are not bound. Remote wake, terminal overload, the two controls and
# usage refusal stay on their holds and do not block, nor does the phone link's remote resume
# (forms.ADVISORY). Usage refusal stays off this set because a proved allowance
# move, not the refusal row, takes a walled seat to its next subscription, and an unrecognized refusal is named
# for a person by the status line.
_ORDINARY = (frozenset(eligibility.GATES) - frozenset(forms.EXCLUSIONS) - frozenset(forms.ADVISORY)
             - frozenset(eligibility.HELD_GATES))
_BLOCKING = _ORDINARY | {'reactive-compact'}


@dataclass(frozen=True)
class Gate:
    """One gate, or accounting, as the decision reports it. ``hold`` is empty when ``state`` is bound."""

    name: str
    state: str
    hold: str


@dataclass(frozen=True)
class Decision:
    """``gates`` follows ``GATES`` order. ``blocking`` is the names that block ordinary crew work, then accounting.

    ``first_wave`` is true only when reactive compaction is the single remaining block. It is not eligibility and
    it does not move a seat.
    """

    gates: tuple[Gate, ...]
    accounting: Gate
    blocking: tuple[str, ...]
    eligible: bool
    first_wave: bool


def decide(admission: forms.Admission | None) -> Decision:
    """One admission's eligibility. ``admission`` is an Admission or none: no runtime lookup."""
    admitted = eligibility.admitted_gates(admission)
    # Only a complete admission with the observed hold can remove this gate from
    # the required set. Neither an absent case nor another release can do so.
    observed = frozenset()
    if admitted is None:
        reason = _refusal(admission)
        gates = tuple(_unbound(admission, name, reason) for name in eligibility.GATES)
        accounting = Gate(ACCOUNTING, HELD, ACCOUNTING_HOLD)
    else:
        observed = {name for name in eligibility.GATES if forms.grouped_case(name, admission.candidate.version)}
        gates = tuple(Gate(name, EXCLUDED, forms.GROUPED_HOLD) if name in observed else _admitted(name, admitted)
                      for name in eligibility.GATES)
        accounting = (Gate(ACCOUNTING, BOUND, '') if _ORDINARY - observed <= admitted
                      else Gate(ACCOUNTING, HELD, ACCOUNTING_HOLD))
    blocking = tuple(gate.name for gate in gates if gate.name in _BLOCKING - observed and gate.state != BOUND)
    if accounting.state != BOUND:
        blocking = blocking + (ACCOUNTING,)
    return Decision(gates, accounting, blocking, not blocking, blocking == ('reactive-compact',))


def named_holds(decision: Decision) -> tuple[str, ...]:
    """Every nonblocking hold, in gate order, ``name: reason``. A blocking hold is not named."""
    blocked = set(decision.blocking)
    return tuple(f'{gate.name}: {gate.hold}' for gate in decision.gates
                 if gate.state != BOUND and gate.name not in blocked and gate.hold)


def decision_for_launch(ship, launched, resolved=None, *, seat_name=None) -> Decision | None:
    """The decision for the admission this launch proved, or none.

    One lookup of the pin's reference, the same call ``bind_record`` makes. That lookup is
    ``claude_admission.resolve``: the one complete attempt, not a second walk. The launch's evidence must name
    that admission's executable and its version. A matching version with another digest is not this admission.

    ``resolved`` remembers that one lookup for the rest of a single collection. The admission does not change
    during the collection, so a later seat does not read it again. A later collection passes a new map, or none.
    """
    try:
        reference = admission_keys.reference(ship) if ship is not None else None
        trial = getattr(ship, 'compaction_trial', None)
        if trial and seat_name == trial.seat and launched is not None:
            evidence = eligibility.journal_evidence(launched)
            if evidence and evidence['sha256'] == trial.sha256:
                reference = trial.pair
        if reference is None or launched is None:
            return None
        evidence = eligibility.journal_evidence(launched)
        if evidence is None:
            return None
        admission = _resolved_admission(ship, reference, resolved)
        if admission is None:
            return None
        candidate = admission.candidate
        if (evidence['sha256'], evidence['version']) != (candidate.sha256, candidate.version):
            return None
        return decide(admission)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _resolved_admission(ship, reference, resolved):
    if resolved is None:
        return forms.resolve(Path(ship.runtime), *reference)
    key = (str(Path(ship.runtime)), reference)
    if key not in resolved:
        try:
            resolved[key] = forms.resolve(Path(ship.runtime), *reference)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            resolved[key] = None
            raise
    return resolved[key]


def _admitted(name: str, admitted: frozenset) -> Gate:
    if name in admitted:
        return Gate(name, BOUND, '')
    if name in eligibility.HELD_GATES:
        return Gate(name, HELD, eligibility.HELD_GATES[name])
    if name in forms.EXCLUSIONS:
        return Gate(name, EXCLUDED, forms.EXCLUSIONS[name])
    if name in forms.ADVISORY:
        return Gate(name, ADVISORY, forms.ADVISORY[name])
    return Gate(name, HELD, f'partial admission: {name}: not admitted')


def _unbound(admission, name: str, reason: str) -> Gate:
    cases = eligibility.GATES[name]
    if (forms.grouped_case(name, getattr(getattr(admission, 'candidate', None), 'version', None))
            and _intact(admission, cases, {forms.EXCLUDED})):
        return Gate(name, EXCLUDED, forms.GROUPED_HOLD)
    if all(case in forms.EXCLUSIONS for case in cases) and _intact(admission, cases, {forms.EXCLUDED}):
        return Gate(name, EXCLUDED, forms.EXCLUSIONS[name])
    if all(case in forms.ADVISORY for case in cases) and _intact(admission, cases, {forms.ADVISED}):
        return Gate(name, ADVISORY, forms.ADVISORY[name])
    if name in eligibility.HELD_GATES and _intact(admission, cases, eligibility.SOURCES):
        return Gate(name, HELD, eligibility.HELD_GATES[name])
    return Gate(name, HELD, reason)


def _refusal(admission) -> str:
    if admission is None:
        return NO_ADMISSION_HOLD
    try:
        version = admission.candidate.version
    except AttributeError:
        return 'partial admission: unreadable'
    if version == eligibility.MEASURED:
        return MEASURED_HOLD
    return _case_fault(admission)


def _case_fault(admission) -> str:
    """The first case that keeps the admission from binding, named for the hold. Not a second binding check."""
    observed, items = _items(admission)
    if observed is None:
        return 'partial admission: unreadable'
    expected = tuple(forms.BY_NAME)
    if tuple(observed) != expected:
        found = [getattr(item, 'name', None) for item in items]
        for name in expected:
            if name not in found:
                return f'partial admission: {name}: missing'
        for name in found:
            if name not in forms.BY_NAME:
                return f'partial admission: {name}: unexpected'
        return 'partial admission: observations are out of order'
    for case in forms.CASES:
        try:
            artifact = admission.baseline if case.step in forms.BASELINE_STEPS else admission.candidate
            diff = forms.difference(case, observed[case.name], artifact)
        except (AttributeError, TypeError, ValueError):
            return f'partial admission: {case.name}: unreadable'
        if diff is not None:
            return f'partial admission: {case.name}: {diff}'
    for _gate, cases in eligibility.GATES.items():
        sources = {observed[name].source for name in cases}
        if forms.grouped_case(_gate, admission.candidate.version):
            if sources != {forms.EXCLUDED}:
                return f'partial admission: {_gate}: required grouped restart unread observation missing'
            continue
        if sources <= eligibility.SOURCES:
            continue
        if sources == {forms.EXCLUDED} and all(name in forms.EXCLUSIONS for name in cases):
            continue
        if sources == {forms.ADVISED} and all(name in forms.ADVISORY for name in cases):
            continue
        for name in cases:
            source = observed[name].source
            if source not in eligibility.SOURCES:
                return f'partial admission: {name}: {source}'
        return f'partial admission: {cases[0]}: mixed sources'
    return 'partial admission'


def _intact(admission, cases, sources: set) -> bool:
    observed, _items_list = _items(admission)
    if observed is None or any(name not in observed for name in cases):
        return False
    for name in cases:
        case = forms.BY_NAME[name]
        try:
            artifact = admission.baseline if case.step in forms.BASELINE_STEPS else admission.candidate
            if forms.difference(case, observed[name], artifact) is not None or observed[name].source not in sources:
                return False
        except (AttributeError, TypeError, ValueError, KeyError):
            return False
    return True


def _items(admission):
    try:
        items = tuple(admission.observations)
    except (AttributeError, TypeError):
        return None, None
    try:
        return {item.name: item for item in items}, items
    except AttributeError:
        return None, None
