"""Generated: 2.1.351's bash-restart case proves its grouped stop, binds its gate, and admits nothing of 2.1.331's
one-exit relaunch reader on it (claude_eligibility.PRESERVED).

The same mandatory case of contract 4 is required for the release, as ever; it reads the grouped form on 2.1.351
alone, through the reader's own joiner and proof (claude_background.grouped_sequence, claude_watch.grouped_proof), and
its gate binds where it passes. Bound, the gate's matcher keeps 2.1.351 its own version: never MEASURED, never added
to a MEASURED-only set. So the one-exit, remote and restart-run relaunch arms, measured on 2.1.331 alone, never read a
2.1.351 row, and the bash-restart gate's joined launches never take a 2.1.351 launch. A missing or failed case refuses
the whole admission. No program, seat or record of the ship is used.
"""
from __future__ import annotations

import copy
import json

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_background as background
from quarterdeck.harness import claude_eligibility as eligibility
from quarterdeck.harness import claude_qualification_evidence as native

from tests.contract import test_claude_331_bash_resume as bash_resume
from tests.contract import test_claude_own_watch as own_watch
from tests.unit.test_claude_grouped_restart import AGGREGATE, carrier
from tests.unit.test_claude_release_binding import unchecked

NEW = '2.1.351'
ARTIFACT = forms.Artifact(NEW, 'd' * 64)
BASELINE = forms.Artifact('2.1.331', 'b' * 64)
PHONE = ('remote-resume', 'remote-cleanup')


def admission(*, missing=(), failed=()):
    """A complete 2.1.351 admission (exclusions excluded, the phone cases advisory, every other case observed), less
    MISSING cases, with FAILED ones observed under a form that is not the case's own."""
    items = []
    for case in forms.CASES:
        artifact = BASELINE if case.step in forms.BASELINE_STEPS else ARTIFACT
        if case.name in missing:
            continue
        if case.name in forms.EXCLUSIONS:
            items.append(forms.excluded(case.name, artifact))
        elif case.name in PHONE:
            items.append(forms.advised(case.name, artifact))
        else:
            source = forms.NATIVE if forms.NATIVE in case.sources else forms.WITNESS
            form = 'not-the-case-form' if case.name in failed else case.form
            items.append(forms.Observation(case.name, artifact.version, artifact.sha256, source, form, 'e' * 64))
    if missing or failed:  # a damaged or partial file, read past its own checks
        complete = admission()
        return unchecked(complete, items)
    return forms.Admission(ARTIFACT, BASELINE, 'f' * 64, tuple(items))


# -- admission and the bound gate ----------------------------------------------------------------------------------

def test_a_complete_admission_binds_bash_restart_and_keeps_its_matcher_on_the_release_itself():
    gates = eligibility.admitted_gates(admission())
    assert gates is not None and 'bash-restart' in gates, 'the mandatory case binds its gate, as every other'
    bound = eligibility.Binding(NEW, ARTIFACT.sha256, gates)
    assert bound.admits('bash-restart', NEW) and bound.preserved('bash-restart')
    assert bound.measured('bash-restart', NEW) == NEW, 'never aliased to the measured release'
    assert NEW not in bound.versions('bash-restart', background.CALL_VERSIONS)
    assert bound.measured('watch', NEW) == eligibility.MEASURED, 'every other gate as ever'
    assert NEW in bound.versions('background-stop', background.CALL_VERSIONS)
    assert bound.key[0] == eligibility.POLICY == 2


def test_another_release_keeps_the_ordinary_alias():
    other = eligibility.Binding('2.1.340', 'c' * 64, {'bash-restart'})
    assert not other.preserved('bash-restart') and other.measured('bash-restart', '2.1.340') == eligibility.MEASURED
    assert '2.1.340' in other.versions('bash-restart', background.CALL_VERSIONS)


def test_the_preserved_releases_are_the_grouped_joiners_own():
    assert eligibility.PRESERVED == {'bash-restart': background.GROUPED_RESTART_VERSIONS}


@pytest.mark.parametrize('how', ['missing', 'failed'])
def test_a_missing_or_failed_bash_restart_case_refuses_the_whole_admission(how):
    damaged = admission(**{how: ('bash-restart',)})
    assert eligibility.admitted_gates(damaged) is None


# -- the one-exit relaunch reader never reads a 2.1.351 row --------------------------------------------------------

def production():
    return eligibility.Binding(NEW, ARTIFACT.sha256, eligibility.admitted_gates(admission()))


def test_the_one_exit_reader_and_the_stopped_notice_never_take_a_bound_2_1_351_row():
    binding = production()
    bg = background.BackgroundBash(None, binding)
    bg.session = own_watch.SESSION
    relaunch = background.BashRelaunchQueue(bg)
    assert relaunch._linked(NEW) is False, 'its one-exit, remote and restart-run arms stay on 2.1.331'
    stopped = own_watch.resume_notice()
    stopped['version'] = NEW
    assert background.stopped_resume_notice(stopped, own_watch.SESSION, binding) is None
    rows = copy.deepcopy(bash_resume.before_restart())
    for entry in rows:
        if 'version' in entry:
            entry['version'] = NEW
    for entry in rows + [own_watch.queue('enqueue', 4, content=bash_resume.resume_rows()[0]['content'])]:
        assert relaunch.take(entry, background.when(entry.get('timestamp')), queue_empty=True) is False
    assert relaunch.exit is None and not relaunch.restarted and not relaunch.failures


def test_the_bash_restart_gate_never_joins_a_2_1_351_launch_while_the_tasks_gate_does(tmp_path):
    from tests.unit.test_claude_grouped_restart import trusted
    from quarterdeck.harness import claude_watch
    trusted(tmp_path)
    record = own_watch.record_path(tmp_path)
    binding = production()
    assert claude_watch.joined_launches(record, binding, 'bash-restart') is None
    assert claude_watch.joined_launches(record, binding, 'background-stop') is not None


# -- the release check reads the same grouped proof ----------------------------------------------------------------

def launch_of(second, pid):
    return dict(pane='%2', pid=pid, at=own_watch.stamp(second), start=str(2000 + pid), version=NEW,
                sha256=ARTIFACT.sha256, remote='qd-release-check-aabbccdd', resume=own_watch.SESSION)


def grouped_record(*, kills=True, route=False, parent=own_watch.END):
    rows = copy.deepcopy(bash_resume.before_restart())
    for entry in rows:
        if 'version' in entry:
            entry['version'] = NEW
    killed = bash_resume.resume_rows()[0]['content']  # the probe's own killed text, from its acknowledgement
    if route:  # the measured early place: between the last-prompt and the cost-state
        rows.insert(5, dict(type='api-request-route', sessionId=own_watch.SESSION, credential=None, provider='y'))
    rows += [own_watch.queue('enqueue', 4, content=killed)] if kills else []
    rows += [own_watch.queue('dequeue', 4.01), own_watch.queue('enqueue', 4.7, content=AGGREGATE),
             own_watch.queue('dequeue', 4.8)]
    late = dict(type='api-request-route', sessionId=own_watch.SESSION, credential=None, provider='y')
    rows += [late] if route else []
    rows += [carrier(4.81, parent=parent)]
    return rows


def ended(before, *, form=2):
    return json.dumps(dict(format=form, launch=before['at'], pid=before['pid'], start=before['start'])) + '\n'


def explained(data):
    case = forms.BY_NAME['bash-restart']
    raw = forms.canonical(data)
    return native.matches(case, ARTIFACT, raw), native.explain(case, ARTIFACT, raw)[0]


def evidence(**changes):
    before, launch = launch_of(-1, 101), launch_of(3.5, 102)
    record = ''.join(json.dumps(entry) + '\n' for entry in grouped_record())
    data = dict(launch=launch, session=own_watch.SESSION, record=record, before=before, ended=ended(before))
    data.update(changes)
    return data


def test_the_release_check_proves_the_grouped_stop_with_the_readers_own_proof():
    assert explained(evidence()) == (True, None)


@pytest.mark.parametrize(('change', 'reason'), [
    ('no-kill', 'grouped stop join'),
    ('parent', 'grouped stop join'), ('format-one', 'grouped stop teardown format 2'),
    ('no-teardown', 'grouped stop teardown format 2'), ('other-launch', 'grouped stop teardown format 2'),
    ('no-ended-field', 'evidence fields'),
])
def test_every_missing_link_fails_the_case_by_its_own_name(change, reason):
    data = evidence()
    before = data['before']
    if change == 'no-kill':
        data['record'] = ''.join(json.dumps(r) + '\n' for r in grouped_record(kills=False))
    elif change == 'parent':
        data['record'] = ''.join(json.dumps(r) + '\n' for r in grouped_record(parent='another-turn'))
    elif change == 'format-one':
        data['ended'] = ended(before, form=1)
    elif change == 'no-teardown':
        data['ended'] = None
    elif change == 'other-launch':
        data['ended'] = ended(dict(before, pid=999))
    else:
        del data['ended']
    assert explained(data) == (False, reason)


def test_the_release_check_takes_both_measured_route_rows_as_the_joins_bookkeeping():
    record = ''.join(json.dumps(entry) + '\n' for entry in grouped_record(route=True))
    assert explained(evidence(record=record)) == (True, None)
