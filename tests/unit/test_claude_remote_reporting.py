"""How a held release check reports its remote cases: each case's form is printed as what was expected, never as if
observed, and a remote hold names what each launch's evidence showed by a fixed class and branch word: missing,
observed, unproved, contradictory or unreadable. The hold's reason, its precedence and the reader are unchanged. Both
the earlier line form and the new one are read, so a saved result still reports.

Generated details only: no program, record, seat or network.
"""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_release as releases

RESUME_FORM = forms.BY_NAME['remote-resume'].form
CLEANUP_FORM = forms.BY_NAME['remote-cleanup'].form
CONTRADICTORY = qualification.REMOTE_CONTRADICTORY


def test_the_form_is_printed_as_expected():
    line = qualification.case_line('remote-resume', 'missing observation')
    assert line == f'remote-resume: missing observation (expected: {RESUME_FORM})'
    assert qualification.REMOTE_HOLDS == (qualification.REMOTE_DISCONNECTED, qualification.REMOTE_UNREADABLE,
                                          CONTRADICTORY, qualification.REMOTE_TEARDOWN), 'no hold reason is added'


def test_every_branch_word_has_one_fixed_class():
    assert qualification.REMOTE_BRANCH_CLASS == {
        'connected': 'observed', 'disconnected': 'missing', 'no proved connection': 'unproved',
        'prefix changed': 'contradictory', 'native pointer mismatched': 'contradictory',
        'bridge rows without native pointer': 'contradictory',
        'record unreadable': 'unreadable', 'native pointer unreadable': 'unreadable'}


@pytest.mark.parametrize('branches', [
    (('baseline', 'no proved connection'), ('resume', 'no proved connection')),  # the measured 2.1.333 attempt
    (('baseline', 'no proved connection'), ('resume', 'native pointer mismatched')),  # launches disagree
    (('baseline', 'connected'), ('resume', 'disconnected')),
    (('baseline', 'record unreadable'),),
    (),
])
def test_a_new_line_reads_back_its_launches_in_order(branches):
    line = qualification.case_line('remote-resume', CONTRADICTORY, branches)
    assert line.endswith(f' (expected: {RESUME_FORM})')
    assert qualification.remote_hold_branches(line, 'remote-resume', CONTRADICTORY) == branches
    assert qualification.remote_hold_branches(line, 'remote-resume', qualification.REMOTE_DISCONNECTED) is None
    assert qualification.remote_hold_branches(line, 'remote-cleanup', CONTRADICTORY) is None


def test_mixed_launches_keep_the_contradiction_visible_beside_the_unproved_one():
    line = qualification.case_line('remote-resume', CONTRADICTORY,
                                   (('baseline', 'no proved connection'), ('resume', 'native pointer mismatched')))
    assert line == (f'remote-resume: {CONTRADICTORY}; baseline unproved: no proved connection;'
                    f' resume contradictory: native pointer mismatched (expected: {RESUME_FORM})')


def test_an_earlier_line_reads_as_its_hold_with_no_branch_words():
    old = f'remote-resume: {CONTRADICTORY} ({RESUME_FORM})'
    assert qualification.remote_hold_branches(old, 'remote-resume', CONTRADICTORY) == ()
    assert qualification.remote_hold_branches(old, 'remote-resume', qualification.REMOTE_UNREADABLE) is None


@pytest.mark.parametrize('line', [
    f'remote-resume: {CONTRADICTORY}; baseline contradictory: no proved connection (expected: {RESUME_FORM})',
    f'remote-resume: {CONTRADICTORY}; baseline unproved: something else (expected: {RESUME_FORM})',
    f'remote-resume: {CONTRADICTORY}; elsewhere unproved: no proved connection (expected: {RESUME_FORM})',
    f'remote-resume: {CONTRADICTORY}; baseline unproved: no proved connection ({RESUME_FORM})',
    f'remote-resume: {CONTRADICTORY} extra (expected: {RESUME_FORM})',
    f'remote-resume: {CONTRADICTORY}; baseline unproved: no proved connection (expected: another form)',
])
def test_a_line_with_any_unfixed_word_is_not_read_as_the_hold(line):
    assert qualification.remote_hold_branches(line, 'remote-resume', CONTRADICTORY) is None


def attempt_with(holds, branches=None, *, observed=True):
    state = qualification.Attempt.__new__(qualification.Attempt)
    state.observed = {case.name: object() for case in forms.CASES if case.name not in holds} if observed else {}
    state.errors, state.holds, state.hold_branches = {}, dict(holds), dict(branches or {})
    state.advisories = {}  # no phone check failed
    return state


def test_the_attempt_prints_each_hold_with_its_launch_words():
    state = attempt_with({'remote-resume': CONTRADICTORY, 'remote-cleanup': qualification.REMOTE_DISCONNECTED},
                         {'remote-resume': (('baseline', 'no proved connection'), ('resume', 'no proved connection')),
                          'remote-cleanup': (('cleanup', 'disconnected'),)})
    assert state.missing() == (
        f'remote-resume: {CONTRADICTORY}; baseline unproved: no proved connection; resume unproved: no proved'
        f' connection (expected: {RESUME_FORM})',
        f'remote-cleanup: {qualification.REMOTE_DISCONNECTED}; cleanup missing: disconnected'
        f' (expected: {CLEANUP_FORM})')
    assert state.remote_holds() == state.missing()


@pytest.mark.parametrize('branches', [
    (('baseline', 'invented'),), (('elsewhere', 'connected'),), [('baseline', 'connected')], (('baseline',),)])
def test_a_hold_carrying_any_unfixed_word_is_malformed(branches):
    state = attempt_with({}, observed=False)
    hold = qualification.CaseHold('remote-resume', CONTRADICTORY, branches)
    with pytest.raises(qualification.Stop) as stopped:
        qualification.Attempt.observe(state, hold, SimpleNamespace(step=forms.Step.CANDIDATE_RESUME))
    assert str(stopped.value) == 'malformed observation'


def test_only_a_remote_hold_carries_branch_words():
    state = attempt_with({}, observed=False)
    hold = qualification.CaseHold('status-line', qualification.STATUSLINE_FAILED, (('baseline', 'connected'),))
    with pytest.raises(qualification.Stop):
        qualification.Attempt.observe(state, hold, SimpleNamespace(step=forms.Step.CANDIDATE_SCREEN))
    plain = qualification.CaseHold('status-line', qualification.STATUSLINE_FAILED)
    qualification.Attempt.observe(state, plain, SimpleNamespace(step=forms.Step.CANDIDATE_SCREEN))
    assert state.holds == {'status-line': qualification.STATUSLINE_FAILED} and state.hold_branches['status-line'] == ()


@pytest.fixture
def posting(tmp_path, monkeypatch):
    """report_hold against a stand-in store: the bodies it would post, and any notification already saved."""
    folder = tmp_path / 'attempt'
    folder.mkdir(mode=0o700)
    bodies, saved = {}, {}

    @contextmanager
    def directory(path, mode=None):
        yield SimpleNamespace(path=folder, fd=None)

    def saved_message(directory, label, store, to, body):
        bodies.setdefault(label, saved.get(label, body))  # a saved notification is replayed, never rebuilt
        return SimpleNamespace(id=label)

    class Store:
        dir = tmp_path / 'store'

        def __init__(self, runtime):
            pass

        def get(self, ident):
            return SimpleNamespace(id=ident)

    from quarterdeck import post
    monkeypatch.setattr(qualification.forms, 'location', lambda runtime, digest, attempt: folder)
    monkeypatch.setattr(releases, '_directory', directory)
    monkeypatch.setattr(post, 'Store', Store)
    monkeypatch.setattr(post.post_dir, 'exists', lambda path: True)
    monkeypatch.setattr(qualification, '_saved_message', saved_message)
    monkeypatch.setattr(qualification, '_publish', lambda directory, name, raw: (folder / name).write_bytes(raw))
    ship = SimpleNamespace(release_qualification=SimpleNamespace(captain='captain', desk='desk'), runtime=tmp_path)

    def report(details, stage='evidence'):
        (folder / 'holds-posted').unlink(missing_ok=True)
        bodies.clear()
        qualification.report_hold(ship, 'c' * 64, qualification.Result('held', stage, tuple(details)))
        return bodies

    return report, saved


def test_the_hold_message_names_each_launchs_evidence_from_a_new_line(posting):
    report, _ = posting
    line = qualification.case_line('remote-resume', CONTRADICTORY,
                                   (('baseline', 'no proved connection'), ('resume', 'native pointer mismatched')))
    bodies = report([line])
    assert set(bodies) == {'captain', 'desk'}
    for body in bodies.values():
        assert (f' remote-resume: {CONTRADICTORY}, baseline unproved (no proved connection),'
                f' resume contradictory (native pointer mismatched).') in body
        # A newly generated report never asks for phone evidence to release, even of an older observation.
        assert ' Advisory, never holding: remote-resume.' in body
        assert 'Evidence is still needed for remote-resume.' not in body


def test_a_saved_earlier_result_still_reports_its_remote_hold(posting):
    report, _ = posting
    bodies = report([f'remote-resume: {CONTRADICTORY} ({RESUME_FORM})',
                     f'remote-cleanup: {qualification.REMOTE_DISCONNECTED} ({CLEANUP_FORM})'])
    for body in bodies.values():
        assert f' remote-resume: {CONTRADICTORY}.' in body
        assert f' remote-cleanup: {qualification.REMOTE_DISCONNECTED}.' in body


def test_a_saved_notification_is_replayed_unchanged(posting):
    report, saved = posting
    saved['captain'] = 'the notification saved before a stop, in the earlier wording'
    line = qualification.case_line('remote-resume', CONTRADICTORY, (('baseline', 'no proved connection'),))
    bodies = report([line])
    assert bodies['captain'] == saved['captain']
    assert ', baseline unproved (no proved connection).' in bodies['desk']


def test_every_unobserved_exclusion_is_that_exclusion_and_other_gaps_stay_missing():
    state = attempt_with({}, observed=False)
    lines = state.missing()
    assert 'remote-wake' in forms.EXCLUSIONS and len(forms.EXCLUSIONS) == 4
    for name in forms.EXCLUSIONS:
        assert qualification.case_line(name, forms.EXCLUDED) in lines
        assert not any(line.startswith(f'{name}: missing observation') for line in lines)
    for name in ('bash-timed', 'remote-resume', 'manual-compact'):
        assert name not in forms.EXCLUSIONS
        assert qualification.case_line(name, 'missing observation') in lines
    assert state.observed == {}


def test_an_observed_exclusion_is_not_relabeled():
    state = attempt_with({}, observed=False)
    state.observed['remote-wake'] = seen = object()
    lines = state.missing()
    assert not any(line.startswith('remote-wake:') for line in lines)
    for name in forms.EXCLUSIONS:
        if name != 'remote-wake':
            assert qualification.case_line(name, forms.EXCLUDED) in lines
    assert state.observed == {'remote-wake': seen}


def test_an_error_or_a_hold_on_an_exclusion_stays_that_reason():
    state = attempt_with({}, observed=False)
    state.errors['usage-refusal'] = 'form differs'
    state.holds['remote-wake'] = 'explicit hold'
    state.hold_branches['remote-wake'] = (('baseline', 'connected'),)
    lines = state.missing()
    assert qualification.case_line('usage-refusal', 'form differs') in lines
    assert qualification.case_line('remote-wake', 'explicit hold', (('baseline', 'connected'),)) in lines
    assert qualification.case_line('reactive-compact', forms.EXCLUDED) in lines
    assert qualification.case_line('terminal-overload', forms.EXCLUDED) in lines
    for name in ('usage-refusal', 'remote-wake'):
        assert qualification.case_line(name, forms.EXCLUDED) not in lines
    assert state.observed == {}
    state.errors['remote-wake'] = 'bytes do not match'
    lines = state.missing()
    assert qualification.case_line('remote-wake', 'bytes do not match') in lines
    assert not any('explicit hold' in line for line in lines)


def test_a_completed_fill_reports_the_gap_and_not_the_exclusions():
    state = attempt_with({}, observed=False)
    state.candidate = forms.Artifact('2.1.332', 'ab' * 32)
    state.observed = {case.name: object() for case in forms.CASES
                      if case.name not in forms.EXCLUSIONS and case.name != 'bash-timed'}
    state.exclude()
    assert state.missing() == (qualification.case_line('bash-timed', 'missing observation'),)
    assert {name: state.observed[name].source for name in forms.EXCLUSIONS} == dict.fromkeys(forms.EXCLUSIONS,
                                                                                               forms.EXCLUDED)


def _sentence(body, marker):
    sentence = body.split(marker, 1)[1].split('.', 1)[0]
    return [name.strip() for name in sentence.split(',') if name.strip()]


def test_a_held_report_names_exclusions_apart_from_missing_evidence(posting):
    report, _ = posting
    lines = [qualification.case_line(name, forms.EXCLUDED) for name in forms.EXCLUSIONS]
    lines.append(qualification.case_line('bash-timed', 'missing observation'))
    bodies = report(lines)
    expected = ', '.join(forms.EXCLUSIONS)
    for body in bodies.values():
        assert _sentence(body, 'Evidence is still needed for ') == ['bash-timed']
        assert f'Contract exclusions: {expected}.' in body
        assert 'missing observation' not in body
        for name in forms.EXCLUSIONS:
            assert f'Evidence is still needed for {name}' not in body


def test_a_held_report_keeps_an_error_or_a_hold_out_of_the_exclusion_list(posting):
    report, _ = posting
    lines = [
        qualification.case_line('remote-wake', 'explicit hold', (('baseline', 'connected'),)),
        qualification.case_line('usage-refusal', 'form differs'),
        qualification.case_line('bash-timed', 'missing observation'),
        *[qualification.case_line(name, forms.EXCLUDED)
          for name in forms.EXCLUSIONS if name not in ('remote-wake', 'usage-refusal')],
    ]
    body = next(iter(report(lines).values()))
    assert _sentence(body, 'Evidence is still needed for ') == ['remote-wake', 'bash-timed', 'usage-refusal']
    assert _sentence(body, 'Contract exclusions: ') == ['reactive-compact', 'terminal-overload']
    assert 'explicit hold' not in body and 'form differs' not in body
