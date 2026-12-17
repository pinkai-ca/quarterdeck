"""Generated: the phone link's two cases are advisory. A check of the link, failed or unproved, never holds
a Claude Code release, and the release check starts no link: remote-resume and remote-cleanup are recorded as advisory,
never as passed. Their reader gate stays unbound, so every unmeasured Remote Control form still holds its seat, while
the release itself is not held by it. The real teardown of the private seat and server is still proved, and stops the
attempt where it is not. Every other case, exclusion and source keeps its rule. No program, server or link is used.
"""
from __future__ import annotations

from hashlib import sha256
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_default_eligibility as policy
from quarterdeck.harness import claude_eligibility as eligibility
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_seat as seats

from .test_claude_release_binding import BASELINE, CANDIDATE, CANDIDATE_DIGEST

ARTIFACT = forms.Artifact(CANDIDATE, CANDIDATE_DIGEST)
PHONE = ('remote-resume', 'remote-cleanup')


def admission(*, advisory=PHONE, observed_natively=()):
    """A complete admission: the four exclusions excluded, the phone cases advisory, every other case native."""
    items = []
    for case in forms.CASES:
        artifact = BASELINE if case.step in forms.BASELINE_STEPS else ARTIFACT
        if case.name in forms.EXCLUSIONS:
            items.append(forms.excluded(case.name, artifact))
        elif case.name in advisory and case.name not in observed_natively:
            items.append(forms.advised(case.name, artifact))
        else:
            source = forms.NATIVE if forms.NATIVE in case.sources else forms.WITNESS
            items.append(forms.Observation(case.name, artifact.version, artifact.sha256, source, case.form, 'e' * 64))
    return forms.Admission(ARTIFACT, BASELINE, 'f' * 64, tuple(items))


# -- the contract ---------------------------------------------------------------------------------------------------

def test_the_advisory_cases_are_the_two_phone_cases_and_no_other():
    assert set(forms.ADVISORY) == set(PHONE)
    assert not set(forms.ADVISORY) & set(forms.EXCLUSIONS)
    assert forms.CONTRACT == 4  # the first attempt's contract, which the reviewed retry compares by its bytes


@pytest.mark.parametrize('name', PHONE)
def test_an_advisory_record_is_its_contract_its_case_and_its_words(name):
    item = forms.advised(name, ARTIFACT)
    assert (item.source, item.form, item.evidence) == (forms.ADVISED, forms.BY_NAME[name].form,
                                                      forms.advisory_digest(name))
    assert forms.difference(forms.BY_NAME[name], item, ARTIFACT) is None


def test_no_other_case_can_be_recorded_as_advisory():
    for name in sorted(forms.BY_NAME.keys() - forms.ADVISORY.keys()):
        case = forms.BY_NAME[name]
        artifact = BASELINE if case.step in forms.BASELINE_STEPS else ARTIFACT
        forged = forms.Observation(name, artifact.version, artifact.sha256, forms.ADVISED, case.form,
                                   sha256(name.encode()).hexdigest())
        assert forms.difference(case, forged, artifact) == 'advisory record is not approved for this case'
        with pytest.raises(ValueError):
            forms.advised(name, artifact)


@pytest.mark.parametrize('change', ['evidence', 'form', 'identity'])
def test_an_altered_advisory_record_is_refused(change):
    case = forms.BY_NAME['remote-resume']
    item = forms.advised('remote-resume', ARTIFACT)
    altered = {'evidence': SimpleNamespace(evidence=forms.advisory_digest('remote-cleanup')),
               'form': SimpleNamespace(form='another form'),
               'identity': SimpleNamespace(sha256='0' * 64)}[change]
    forged = forms.Observation(**{**vars(item), **vars(altered)})
    assert forms.difference(case, forged, ARTIFACT) is not None


def test_a_complete_admission_carries_the_phone_cases_as_advisory():
    found = admission()
    assert {item.name: item.source for item in found.observations if item.name in PHONE} == dict.fromkeys(
        PHONE, forms.ADVISED)


# -- the reader binding and the release's eligibility ---------------------------------------------------------------

def test_the_phone_gate_stays_unbound_and_every_other_gate_binds():
    gates = eligibility.admitted_gates(admission())
    assert gates is not None and 'remote-resume' not in gates, 'never a pass: its readers keep their holds'
    native = eligibility.admitted_gates(admission(observed_natively=PHONE))
    assert gates == native - {'remote-resume'}


def test_an_advisory_phone_case_never_blocks_the_release():
    decision = policy.decide(admission())
    assert 'remote-resume' not in decision.blocking
    assert decision.blocking == policy.decide(admission(observed_natively=PHONE)).blocking
    gate = next(gate for gate in decision.gates if gate.name == 'remote-resume')
    assert (gate.state, gate.hold) == (policy.ADVISORY, forms.ADVISORY['remote-resume'])
    assert 'remote-resume' in {line.split(': ', 1)[0] for line in policy.named_holds(decision)}, 'named, not hidden'


def test_a_mixed_phone_gate_refuses_the_whole_admission():
    """An advisory case beside a native one of the same gate is never read: here the gate has one case, so a mixed
    source can only come from a forged admission, which the contract itself refuses."""
    item = forms.advised('remote-resume', ARTIFACT)
    case = forms.BY_NAME['mixed-resume']
    assert forms.difference(case, forms.Observation(case.name, *[getattr(item, key) for key in (
        'version', 'sha256', 'source', 'form', 'evidence')]), ARTIFACT) is not None


# -- the attempt ----------------------------------------------------------------------------------------------------

def attempt():
    return qualification.Attempt(SimpleNamespace(path=None), ARTIFACT, BASELINE, None, None)


@pytest.mark.parametrize('name', PHONE)
@pytest.mark.parametrize('reason', qualification.REMOTE_HOLDS)
def test_a_phone_hold_is_advisory_and_holds_nothing(name, reason):
    state = attempt()
    case = forms.BY_NAME[name]
    state.observe(qualification.CaseHold(name, reason), SimpleNamespace(step=case.step))
    assert state.holds == {} and state.errors == {} and state.advisories == {name: reason}
    state.exclude()
    assert state.observed[name] == forms.advised(name, ARTIFACT)
    assert not any(line.startswith(f'{name}:') for line in state.missing()), 'never missing evidence'


@pytest.mark.parametrize('name', PHONE)
def test_rejected_phone_evidence_is_advisory_and_holds_nothing(name):
    state = attempt()
    case = forms.BY_NAME[name]
    raw = b'{}'
    item = forms.Observation(name, ARTIFACT.version, ARTIFACT.sha256, forms.NATIVE, case.form, '0' * 64)
    state.observe(qualification.Capture(item, raw), SimpleNamespace(step=case.step))
    assert state.errors == {} and state.rejects() == () and name in state.advisories
    state.exclude()
    assert state.observed[name].source == forms.ADVISED


def test_a_rejected_ordinary_case_still_holds():
    state = attempt()
    case = forms.BY_NAME['bash-timed']
    item = forms.Observation('bash-timed', ARTIFACT.version, ARTIFACT.sha256, forms.NATIVE, case.form, '0' * 64)
    state.observe(qualification.Capture(item, b'{}'), SimpleNamespace(step=case.step))
    assert state.errors == {'bash-timed': 'evidence bytes do not match the reported digest'}
    assert state.advisories == {}


def test_an_unattempted_phone_case_keeps_the_missing_observation_bytes_in_a_held_result():
    """Before the attempt ends, a phone case never attempted is written as ever: the held preparation's details and
    its reviewed retry compare those exact bytes (_preparation_details). Only a failed phone check is advisory."""
    state = attempt()
    lines = state.missing()
    for name in PHONE:
        assert qualification.case_line(name, 'missing observation') in lines
    assert qualification.case_line('bash-timed', 'missing observation') in lines


def test_the_hold_report_names_the_phone_cases_apart_from_the_missing_evidence(tmp_path):
    """report_hold's words: the advisory cases are named as advisory, never among 'Evidence is still needed for'."""
    from quarterdeck import post
    from quarterdeck.harness import claude_release as release
    from .test_claude_qualification import staged_world

    world = staged_world(tmp_path / 'origin')
    world.origin.release_qualification = SimpleNamespace(captain='captain', desk='desk')
    digest = world.candidate.sha256
    with release._directory(world.origin.runtime) as top, release._state_folder(top) as source:
        with release._directory(source.path / 'qualifications', 0o700, create_in=source) as parent:
            with release._directory(parent.path / digest, 0o700, create_in=parent):
                pass
    result = qualification.Result('held', 'evidence', (
        qualification.case_line('bash-restart', 'missing observation'),
        *(qualification.case_line(name, forms.ADVISED) for name in PHONE)))
    qualification.report_hold(world.origin, digest, result)
    bodies = [message.body for message in post.Store(world.origin.runtime).all()]
    assert len(bodies) == 2
    for body in bodies:
        assert ' Evidence is still needed for bash-restart.' in body
        assert ' Advisory, never holding: remote-resume, remote-cleanup.' in body


# -- the throwaway: no link asked for, no link read, the real teardown still proved -----------------------------------

class Closing:
    """The collector's close step, with its launch and seat home as the test sets them."""

    def __init__(self, tmp_path, *, alive, home):
        self.closed = 0
        self.launch = dict(pid=1, start='1', pane='%1') if alive is not None else None
        self.seat = SimpleNamespace(home=tmp_path / 'home')
        if home:
            self.seat.home.mkdir()
        self.alive = alive
        self.operator_checked = 0
        self.operator_before = self.operator_after = 'operator'

    def close(self):
        self.closed += 1

    def check_operator(self):
        self.operator_checked += 1

    def capture(self, name, fields):
        return ('captured', name)

    def operator(self):
        return 'operator'


@pytest.mark.parametrize('alive, home, stops', [(False, False, False), (True, False, True), (False, True, True),
                                                (None, False, True)])
def test_the_close_step_proves_the_teardown_and_never_reads_a_phone_link(tmp_path, monkeypatch, alive, home, stops):
    closing = Closing(tmp_path, alive=alive, home=home)
    monkeypatch.setattr(seats, 'process_alive', lambda pid, start: bool(alive))
    steps = seats.Collector.closed(closing, None)
    if stops:
        with pytest.raises(qualification.Stop, match='private cleanup unconfirmed'):
            list(steps)
        assert closing.operator_checked == 0
    else:
        assert list(steps) == [('captured', 'operator-program')]
        assert closing.operator_checked == 1
    assert closing.closed == 1
    assert 'private cleanup unconfirmed' in qualification.SAFE_STOPS


# -- a failed phone check is kept apart from one never attempted, without changing any replay ------------------------

def test_the_advisory_record_keeps_only_a_failed_phone_check():
    assert qualification.advisory_record({}) is None, 'no failure: no record, no new file'
    raw = qualification.advisory_record({'remote-resume': qualification.REMOTE_CONTRADICTORY, 'bash-timed': 'x'})
    assert raw == forms.canonical({'contract': forms.CONTRACT,
                                   'failed': {'remote-resume': qualification.REMOTE_CONTRADICTORY}})


def test_a_held_result_names_a_failed_phone_check_by_its_reason():
    state = attempt()
    case = forms.BY_NAME['remote-resume']
    state.observe(qualification.CaseHold('remote-resume', qualification.REMOTE_UNREADABLE),
                  SimpleNamespace(step=case.step))
    lines = state.missing()
    assert qualification.case_line('remote-resume', f'{forms.ADVISED}: {qualification.REMOTE_UNREADABLE}') in lines
    assert qualification.case_line('remote-cleanup', 'missing observation') in lines, 'not attempted: as ever'


def _held_report(tmp_path, details):
    from quarterdeck import post
    from quarterdeck.harness import claude_release as release
    from .test_claude_qualification import staged_world

    world = staged_world(tmp_path / 'origin')
    world.origin.release_qualification = SimpleNamespace(captain='captain', desk='desk')
    digest = world.candidate.sha256
    with release._directory(world.origin.runtime) as top, release._state_folder(top) as source:
        with release._directory(source.path / 'qualifications', 0o700, create_in=source) as parent:
            with release._directory(parent.path / digest, 0o700, create_in=parent):
                pass
    qualification.report_hold(world.origin, digest, qualification.Result('held', 'evidence', tuple(details)))
    return [message.body for message in post.Store(world.origin.runtime).all()]


def test_only_fixed_words_reach_a_record_or_a_report(tmp_path):
    assert qualification.advisory_reason('private words from a capture') == qualification.ADVISORY_FAILED
    assert qualification.advisory_record({'remote-cleanup': 'private words'}) == forms.canonical(
        {'contract': forms.CONTRACT, 'failed': {'remote-cleanup': qualification.ADVISORY_FAILED}})
    bodies = _held_report(tmp_path, (
        qualification.case_line('remote-resume', f'{forms.ADVISED}: private words from a stored line'),))
    for body in bodies:
        assert 'private words' not in body
        assert ' Advisory, never holding: remote-resume (failed: failed), remote-cleanup.' not in body
        assert ' Advisory, never holding: remote-resume (failed: failed).' in body


def test_the_report_names_a_failed_phone_check_with_its_reason(tmp_path):
    bodies = _held_report(tmp_path, (
        qualification.case_line('bash-restart', 'missing observation'),
        qualification.case_line('remote-resume', f'{forms.ADVISED}: {qualification.REMOTE_CONTRADICTORY}'),
        qualification.case_line('remote-cleanup', forms.ADVISED)))
    for body in bodies:
        assert (f' Advisory, never holding: remote-resume (failed: {qualification.REMOTE_CONTRADICTORY}), '
                'remote-cleanup.') in body
        assert ' Evidence is still needed for bash-restart.' in body


def test_an_attempt_records_a_failed_phone_check_and_still_qualifies(tmp_path):
    from .test_claude_qualification import EVIDENCE_STATE, Transport, run, staged_world

    world = staged_world(tmp_path / 'origin')

    def contradictory(item):
        if getattr(item, 'observation', None) is not None and item.observation.name == 'remote-resume':
            return qualification.CaseHold('remote-resume', qualification.REMOTE_CONTRADICTORY)
        return item

    result = run(world, Transport(world, modify=contradictory))
    assert result.state == EVIDENCE_STATE
    admission = forms.read(world.origin.runtime, world.candidate.sha256, result.admission)
    sources = {item.name: item.source for item in admission.observations if item.name in PHONE}
    assert sources['remote-resume'] == forms.ADVISED, 'a failed phone check is never passed'
    assert (world.folder / qualification.ADVISORY_RECORD).read_bytes() == qualification.advisory_record(
        {'remote-resume': qualification.REMOTE_CONTRADICTORY})
    saved = qualification.saved_result(world.origin.runtime, world.candidate.sha256)
    assert (saved.state, saved.admission) == (EVIDENCE_STATE, result.admission), 'the replay reads as before'


def test_an_attempt_with_no_phone_failure_writes_no_record(tmp_path):
    from .test_claude_qualification import EVIDENCE_STATE, run, staged_world

    world = staged_world(tmp_path / 'origin')
    assert run(world).state == EVIDENCE_STATE
    assert not (world.folder / qualification.ADVISORY_RECORD).exists()


def test_an_unconfirmed_cleanup_still_holds_the_attempt(tmp_path):
    from .test_claude_qualification import Transport, run, staged_world

    world = staged_world(tmp_path / 'origin')

    def cleanup(ticket):
        if ticket.step == forms.Step.CLOSE:
            raise qualification.Stop('private cleanup unconfirmed')

    result = run(world, Transport(world, before=cleanup))
    assert (result.state, result.stage, result.details[0]) == ('held', forms.Step.CLOSE, 'private cleanup unconfirmed')
    assert not (world.folder / 'admission.json').exists()


def test_the_report_names_an_unattempted_phone_case_as_advisory_never_as_needed_evidence(tmp_path):
    bodies = _held_report(tmp_path, (qualification.case_line('bash-restart', 'missing observation'),
                                     *(qualification.case_line(name, 'missing observation') for name in PHONE)))
    assert len(bodies) == 2
    for body in bodies:
        assert ' Evidence is still needed for bash-restart.' in body
        assert ' Advisory, never holding: remote-resume, remote-cleanup.' in body
