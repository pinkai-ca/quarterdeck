"""An admitted Claude release reads as the measured forms only where every part of the binding is proved.

The central check (claude_eligibility.admitted_gates) binds a gate only from a complete admission, with its cases
observed natively or by a witness; the four contract exclusions and the two control gates stay held. The ownership
proof binds only rows inside launches whose journal events prove the admitted executable and their boundaries.
Each replay is a generated 2.1.331 record of an existing test, relabelled to an invented candidate version: a bound
gate reads exactly as on 2.1.331, an unbound or partial binding holds as before."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import idle, provenance, trusted_files
from quarterdeck.harness import claude, claude_admission as forms, claude_background
from quarterdeck.harness import claude_eligibility as eligibility, claude_release

from tests.contract import test_claude_2331_background as background_fixture
from tests.unit import test_claude_2333_measured_forms as measured
from tests.unit import test_claude_streaming as streaming
from tests.unit.test_claude_compactions_remote_start import started

CANDIDATE = '2.1.340'
CANDIDATE_DIGEST = 'c' * 64
BASELINE = forms.Artifact('2.1.331', 'b' * 64)
EXCLUDED = frozenset(forms.EXCLUSIONS)
ORDINARY = frozenset(eligibility.GATES) - EXCLUDED - frozenset(eligibility.HELD_GATES)


def admission(*, witnessed=(), digest=CANDIDATE_DIGEST):
    candidate = forms.Artifact(CANDIDATE, digest)
    items = []
    for case in forms.CASES:
        artifact = BASELINE if case.step in forms.BASELINE_STEPS else candidate
        if case.name in forms.EXCLUSIONS and case.name not in witnessed:
            items.append(forms.excluded(case.name, artifact))
        else:
            source = forms.NATIVE if forms.NATIVE in case.sources and case.name not in witnessed else forms.WITNESS
            items.append(forms.Observation(case.name, artifact.version, artifact.sha256, source, case.form, 'e' * 64))
    return forms.Admission(candidate, BASELINE, 'f' * 64, tuple(items))


def unchecked(complete, observations):
    """An admission built past its own checks, as a damaged or partial file would read."""
    found = object.__new__(forms.Admission)
    for name, value in (('candidate', complete.candidate), ('baseline', complete.baseline),
                        ('manifest_sha256', complete.manifest_sha256), ('observations', tuple(observations))):
        object.__setattr__(found, name, value)
    return found


def bound(gates=ORDINARY):
    return eligibility.Binding(CANDIDATE, CANDIDATE_DIGEST, gates)


# -- the central check --------------------------------------------------------------------------------------------

def test_a_complete_admission_binds_every_audited_gate_but_the_exclusions_and_the_held_controls():
    assert eligibility.admitted_gates(admission()) == ORDINARY
    assert eligibility.admitted_gates(admission(witnessed=('terminal-overload',))) == ORDINARY | {'terminal-overload'}
    assert eligibility.admitted_gates(None) is None


@pytest.mark.parametrize('damage', ['missing-case', 'other-identity', 'other-form', 'excluded-ordinary-case',
                                    'altered-exclusion'])
def test_a_partial_or_mixed_admission_binds_nothing(damage):
    complete = admission()
    items = list(complete.observations)
    index = next(n for n, item in enumerate(items) if item.name == 'child')
    if damage == 'missing-case':
        del items[index]
    elif damage == 'other-identity':
        items[index] = forms.Observation('child', '2.1.341', CANDIDATE_DIGEST, forms.NATIVE, items[index].form, 'e' * 64)
    elif damage == 'other-form':
        items[index] = forms.Observation('child', CANDIDATE, CANDIDATE_DIGEST, forms.NATIVE, 'another form', 'e' * 64)
    elif damage == 'excluded-ordinary-case':
        items[index] = forms.Observation('child', CANDIDATE, CANDIDATE_DIGEST, forms.EXCLUDED, items[index].form,
                                         'e' * 64)
    else:
        overload = next(n for n, item in enumerate(items) if item.name == 'terminal-overload')
        items[overload] = forms.Observation('terminal-overload', CANDIDATE, CANDIDATE_DIGEST, forms.EXCLUDED,
                                            items[overload].form, 'e' * 64)
    assert eligibility.admitted_gates(unchecked(complete, items)) is None


def test_a_binding_extends_only_the_measured_sets_of_its_own_gates():
    binding = bound(frozenset({'watch'}))
    assert binding.versions('watch', {'2.1.331'}) == {'2.1.331', CANDIDATE}
    assert binding.versions('watch', {'2.1.317'}) == {'2.1.317'}  # a form measured only earlier is never extended
    assert binding.versions('child', {'2.1.331'}) == {'2.1.331'}
    assert binding.measured('watch', CANDIDATE) == '2.1.331' and binding.measured('child', CANDIDATE) == CANDIDATE
    assert eligibility.UNBOUND.versions('watch', {'2.1.331'}) == {'2.1.331'} and eligibility.UNBOUND.key == ()


# -- the ownership proof --------------------------------------------------------------------------------------------

ROW = {'type': 'user', 'sessionId': 'session'}


def rows(*versions):
    return b''.join(json.dumps(dict(ROW, version=version, n=n)).encode() + b'\n' for n, version in enumerate(versions))


def event(record, at, *, start=None, raw=b'', digest=CANDIDATE_DIGEST, version=CANDIDATE, info=None):
    prefix = None if start is None else dict(session='session', device=info.st_dev, inode=info.st_ino, length=start,
                                             sha256=hashlib.sha256(raw[:start]).hexdigest())
    return {'record': str(record), 'at': at, 'pool': 'example', 'harness': 'claude', 'price': None,
            eligibility.JOURNAL_FIELD: dict(sha256=digest, version=version, prefix=prefix)}


def published(runtime, found, attempt=1):
    folder = forms.location(runtime, found.candidate.sha256, attempt)
    path = runtime
    for part in folder.relative_to(runtime).parts:
        path = path / part
        path.mkdir(mode=0o700, exist_ok=True)
        path.chmod(0o700)
    candidate = claude_release.Candidate(found.candidate.version, 'linux-x64', found.candidate.sha256, 1,
                                         found.manifest_sha256)
    claim = dict(contract=forms.CONTRACT, ship='origin', candidate=candidate.receipt(), baseline=vars(found.baseline))
    if attempt > 1:
        claim['retry'] = dict(attempt=attempt, review='ans-20300101-2200-lead-' + 'a' * 6,
                              mend='1' * 40, running='2' * 40, first=dict(started='3' * 64, result='4' * 64))
        if attempt >= 3:
            claim['retry']['second'] = dict(started='5' * 64, result='6' * 64)
        if attempt == 4:
            claim['retry']['third'] = dict(started='7' * 64, result='8' * 64)
    result = dict(contract=forms.CONTRACT, state=forms.EVIDENCE_ONLY, stage='complete',
                  details=forms.EVIDENCE_DETAILS, admission=found.identity)
    for name, raw in [('started', forms.canonical(claim)), ('result', forms.canonical(result)),
                      ('admission', found.encoded())]:
        target = folder / (name + '.json')
        target.write_bytes(raw)
        target.chmod(0o400)
    return found.candidate.sha256, found.identity


@pytest.fixture
def journal(tmp_path):
    runtime, trusted = tmp_path / 'runtime', tmp_path / 'runtime/seats/worker'
    runtime.mkdir()
    trusted.mkdir(parents=True)
    record = trusted / 'home/session.jsonl'
    record.parent.mkdir()
    reference = published(runtime, admission())

    def write(raw, events):
        record.write_bytes(raw)
        (trusted / trusted_files.LAUNCHES).write_text(''.join(json.dumps(item) + '\n' for item in events))
        eligibility._proved.clear()
        return eligibility.bind_record(runtime, reference, trusted, record)
    return SimpleNamespace(record=record, write=write, runtime=runtime, trusted=trusted, reference=reference)


def test_a_new_conversation_on_the_admitted_launch_binds(journal):
    assert journal.write(rows(CANDIDATE, CANDIDATE), [event(journal.record, 'a')]) == bound()


def test_a_verified_restart_keeps_both_launches_bound(journal):
    first = rows(CANDIDATE, CANDIDATE)
    raw = first + rows(CANDIDATE)
    journal.record.write_bytes(raw)
    info = journal.record.stat()
    events = [event(journal.record, 'a'), event(journal.record, 'b', start=len(first), raw=raw, info=info)]
    assert journal.write(raw, events) == bound()


@pytest.mark.parametrize('case', ['old-launch-before', 'other-executable-range', 'changed-prefix', 'overlapping',
                                  'newest-launch-unproved', 'old-journal-only', 'resume-without-prefix'])
def test_an_unproved_candidate_row_keeps_the_whole_reading_unbound(journal, case):
    early, late = rows('2.1.331', CANDIDATE), rows(CANDIDATE)
    raw = early + late
    journal.record.write_bytes(raw)
    info = journal.record.stat()
    resumed = event(journal.record, 'b', start=len(early), raw=raw, info=info)
    if case == 'old-launch-before':  # a candidate row before the first proved boundary
        events = [{'record': str(journal.record), 'at': 'a', 'harness': 'claude'}, resumed]
    elif case == 'other-executable-range':
        events = [event(journal.record, 'a', digest='d' * 64), resumed]
    elif case == 'changed-prefix':
        events = [event(journal.record, 'a'), event(journal.record, 'b', start=len(early), raw=b'x' + raw[1:],
                                                     info=info)]
    elif case == 'overlapping':
        events = [event(journal.record, 'a'), resumed, event(journal.record, 'c', start=len(early) - 1, raw=raw,
                                                             info=info)]
    elif case == 'newest-launch-unproved':
        events = [event(journal.record, 'a'), {'record': str(journal.record), 'at': 'b', 'harness': 'claude'}]
    elif case == 'old-journal-only':
        events = [{'record': str(journal.record), 'at': 'a', 'harness': 'claude'}]
    else:
        events = [event(journal.record, 'a'), dict(resumed, **{eligibility.JOURNAL_FIELD: dict(
            resumed[eligibility.JOURNAL_FIELD], prefix=None)})]
    assert journal.write(raw, events) == eligibility.UNBOUND


def test_a_running_launch_binds_only_once_it_is_joined(journal):
    raw = rows(CANDIDATE)
    events = [event(journal.record, 'a')]
    journal.write(raw, events)
    live = SimpleNamespace(harness='claude', at='later')
    assert eligibility.bind_record(journal.runtime, journal.reference, journal.trusted, journal.record,
                                   live, journal.record) == eligibility.UNBOUND
    live = SimpleNamespace(harness='claude', at='a')
    assert eligibility.bind_record(journal.runtime, journal.reference, journal.trusted, journal.record,
                                   live, journal.record) == bound()


def test_the_journal_keeps_the_evidence_and_still_reads_an_older_join(tmp_path):
    record = tmp_path / 'session.jsonl'
    launched = SimpleNamespace(at='a', pool='example', price=None, harness='claude', version=CANDIDATE,
                               program_evidence={'sha256': CANDIDATE_DIGEST, 'prefix': None})
    fresh = provenance.launch_event(record, launched)
    assert fresh[eligibility.JOURNAL_FIELD] == dict(sha256=CANDIDATE_DIGEST, version=CANDIDATE, prefix=None)
    older = {key: value for key, value in fresh.items() if key != eligibility.JOURNAL_FIELD}
    (tmp_path / trusted_files.LAUNCHES).write_text(json.dumps(older) + '\n')
    assert provenance.retained_launch(tmp_path, record, launched)
    provenance.remember_launch(tmp_path, record, launched)
    assert (tmp_path / trusted_files.LAUNCHES).read_text().count('\n') == 1  # one line per launch
    plain = SimpleNamespace(at='b', pool='example', price=None, harness='claude', version='2.1.331')
    assert eligibility.JOURNAL_FIELD not in provenance.launch_event(record, plain)


# -- the gates, replayed ----------------------------------------------------------------------------------------------

def relabel(entries):
    entries = deepcopy(entries)
    for entry in entries:
        if entry.get('version') == claude_background.LINKED_VERSION:
            entry['version'] = CANDIDATE
    return entries


def reading(path, binding):
    state, turns = claude.read_bound(path, binding)
    reader = claude._Reader(path, binding=binding)
    reader.state()
    inputs = claude.inputs(path, binding)
    history = claude.compactions(path, binding)
    try:
        person = claude.person_inputs(path, (), binding)
    except ValueError as error:
        person = str(error)
    check = idle.check(state)
    return dict(turn_open=state.turn_open, queue_error=state.queue_error, pending_tools=state.pending_tools,
                queued=state.queued, consumed=state.consumed, last_input_at=state.last_input_at,
                input_id=state.input_id, idle=None if check is None else check.dimension,
                turns=[(turn.input, turn.successful, turn.ended) for turn in turns],
                inputs=[item.text for item in inputs], skipped=len(inputs.skipped),
                history=(history.count, history.reason), person=person,
                tasks=sorted((task.call, task.phase, task.terminal) for task in reader.background.task_states()))


def both(tmp_path, build, place):
    old_root, new_root = tmp_path / 'old', tmp_path / 'new'
    return reading(place(old_root, build(old_root)), eligibility.UNBOUND), place(new_root, relabel(build(new_root)))


# Each form, the gate whose binding reads it.
BOUND = {'watch-arm': 'watch', 'watch-dequeue-callback': 'watch', 'watch-immediate-callback': 'watch',
         'bash-notice-absorbed': 'watch', 'manual-compaction': 'manual-compact',
         'bash-notice-dequeued': 'background-stop', 'task-stop': 'background-stop',
         'bash-notice-cwd-hint': 'background-stop'}
# Forms no admission case covers, or an excluded case: held under a complete binding.
HELD = ('automatic-compaction', 'bash-timed-out', 'watch-result-first')
FORMS = {**measured.MEASURED, **measured.UNMEASURED}


@pytest.mark.parametrize('name', BOUND)
def test_a_bound_gate_reads_the_admitted_release_as_the_measured_one(tmp_path, name):
    old, path = both(tmp_path, *FORMS[name])
    assert not measured.held(old)
    assert reading(path, bound()) == old
    for binding in (eligibility.UNBOUND, bound(ORDINARY - {BOUND[name]})):  # no admission, or a partial one
        found = reading(path, binding)
        assert measured.held(found) and found != old


@pytest.mark.parametrize('name', HELD)
def test_a_form_no_bound_gate_covers_still_holds(tmp_path, name):
    old, path = both(tmp_path, *FORMS[name])
    assert not measured.held(old)
    found = reading(path, bound())
    assert measured.held(found) and found != old


@pytest.mark.parametrize('compactions', [0, 1, 2])
def test_the_remote_control_history_reads_only_under_its_gate(tmp_path, compactions):
    old = started(tmp_path / 'old', compactions)
    new = tmp_path / 'new' / old.name
    measured.write(new, relabel([json.loads(line) for line in old.read_text().splitlines()]))
    history = claude.compactions(new, bound())
    assert (history.count, history.reason) == (claude.compactions(old).count, None)
    for binding in (eligibility.UNBOUND, bound(ORDINARY - {'remote-resume'})):
        assert claude.compactions(new, binding).reason is not None


def test_an_overload_reads_only_where_a_witness_admitted_it(tmp_path):
    entries = [streaming.overload_prompt(), streaming.overload_error(),
               dict(type='last-prompt', sessionId='synthetic', leafUuid='error')]
    old = reading(measured.write(tmp_path / 'old/synthetic.jsonl', entries), eligibility.UNBOUND)
    path = measured.write(tmp_path / 'new/synthetic.jsonl', relabel(entries))
    for binding in (eligibility.UNBOUND, bound()):  # the contract exclusion keeps its hold
        assert reading(path, binding)['idle'] == 'error-unmeasured'
    assert reading(path, bound(ORDINARY | {'terminal-overload'})) == old


def test_a_child_running_its_own_shell_holds_since_no_case_covers_that_shell(tmp_path):
    root = [*background_fixture.shell_rows(background_fixture.SHELL), *background_fixture.agent_rows(),
            background_fixture.duration(6)]
    child = background_fixture.child_rows(background=True)
    (tmp_path / 'old').mkdir()
    (tmp_path / 'new').mkdir()
    old = reading(background_fixture.fixture(tmp_path / 'old', root, child), eligibility.UNBOUND)
    assert old['pending_tools'] == ('Bash', 'Bash', 'Agent')
    path = background_fixture.fixture(tmp_path / 'new', relabel(root), relabel(child))
    assert reading(path, bound())['pending_tools'] is None


# -- the readers that reach it ------------------------------------------------------------------------------------

def test_a_seat_adapter_reads_bound_and_the_bare_class_reads_as_ever(tmp_path):
    old, path = both(tmp_path, *FORMS['watch-arm'])
    seat_adapter = claude.ClaudeHarness().with_reading_binding(lambda record: bound())
    assert seat_adapter.state(path) == claude.read_bound(path, bound())[0]
    assert claude.ClaudeHarness.state(path) == claude.ClaudeHarness().state(path) == claude.state(path)
    assert seat_adapter.state(path) != claude.state(path)
    pinned = seat_adapter.with_program_pin(None)
    assert pinned.binding(path) == bound()  # a pin change keeps the seat's binder


def test_attribution_binds_through_the_one_journal_by_the_same_proof(journal, monkeypatch):
    journal.write(rows(CANDIDATE), [event(journal.record, 'a')])
    release = eligibility.Attribution(journal.runtime, journal.reference)
    assert release.binding('claude', journal.record, {journal.trusted}) == bound()
    assert release.binding('claude', journal.record, {journal.trusted, journal.trusted.parent}) == eligibility.UNBOUND
    assert release.binding('codex', journal.record, {journal.trusted}) == eligibility.UNBOUND
    adapter = release.adapter(claude.ClaudeHarness(), bound())
    assert adapter.binding(journal.record) == bound()
    unread = eligibility.Attribution(journal.runtime, journal.reference,
                                     {journal.trusted: (eligibility._UNREAD_LAUNCH, None)})
    assert unread.binding('claude', journal.record, {journal.trusted}) == eligibility.UNBOUND
    assert eligibility.binder(journal.runtime, None, journal.trusted) is None  # no admission: no binder at all
