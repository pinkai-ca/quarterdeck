"""Synthetic registered continuations across both qualification resumes."""
import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_evidence as native
from .test_claude_qualification import SESSION, fields, jsonl, moment, row, world
from .test_claude_qualification_bridge_forms import BODY, measured


def continued(launch, earlier, uid, parent, second, body=BODY):
    pointer, status = measured(pointer_id='cse_' + body, tail='session_' + body)[1:3]
    pointer.update(sessionId=SESSION, noHistoryBackfill=True, ownerAccountUuid='x'*36, ownerOrganizationUuid='y'*36)
    status.update(sessionId=SESSION, version=launch['version'], uuid=uid, timestamp=moment(second),
                  parentUuid=parent, slug='synthetic-slug')
    return dict(launch=launch, session=SESSION, record=jsonl([*earlier, pointer, status]),
                remote=dict(sessionId=SESSION, pid=launch['pid'], bridgeSessionId='session_' + body))


def resume(world):
    data = fields(world, forms.BY_NAME['remote-resume'])
    earlier = native.decode_record(data['record'])[:-3]
    earlier[-1]['slug'] = 'synthetic-slug'
    return continued(data['launch'], earlier, 'current', 'old-end', 11) | dict(
        baseline_remote=data['baseline_remote'], prefix=native.record_boundary(jsonl(earlier).encode()))


def cleanup(data):
    launch = data['launch'] | dict(at=moment(32), pid=103, start='3000')
    prior = native.decode_record(data['record']) + [row('user', 30, 'last', 'current', slug='synthetic-slug')]
    result = continued(launch, prior, 'cleanup', 'last', 33, 'X' + BODY[1:])
    result.update(history=native.resume_history(data), restart_prefix=native.record_boundary(jsonl(prior).encode()),
                  closed=dict(pane=launch['pane'], pid=launch['pid'], start=launch['start'], sessionId=SESSION,
                              bridgeSessionId=result['remote']['bridgeSessionId'], event='status:cleanup',
                              seat_retired=True, server_removed=True))
    return result


def matches(world, name, data):
    return native.matches(forms.BY_NAME[name], forms.Artifact(world.candidate.version, world.candidate.sha256),
                          forms.canonical(data), baseline=forms.Artifact('2.1.317', world.pin.sha256))


def test_both_measured_pointer_forms_require_the_same_bound_status(world):
    data = resume(world)
    assert matches(world, 'remote-resume', data)
    rows = native.decode_record(data['record'])
    del rows[-2]['noHistoryBackfill']
    assert matches(world, 'remote-resume', data | dict(record=jsonl(rows)))


@pytest.mark.parametrize('fault', ['slug', 'missing', 'extra', 'parent', 'borrowed', 'duplicate', 'date', 'old',
                                   'pointer', 'sequence', 'width', 'conflict', 'prefix', 'pid', 'url', 'relative', 'original'])
def test_near_continuations_hold(world, fault):
    data = resume(world)
    rows = native.decode_record(data['record'])
    pointer, status = rows[-2:]
    if fault == 'slug':
        status['slug'] = 'another-name'
    elif fault == 'missing':
        del status['slug']
    elif fault == 'extra':
        status['extra'] = True
    elif fault == 'parent':
        status['parentUuid'] = 'missing'
    elif fault == 'borrowed':
        status['uuid'] = rows[-3]['uuid']
    elif fault == 'duplicate':
        rows.append(dict(status, uuid='another'))
    elif fault == 'date':
        status['timestamp'] = moment(9)
    elif fault == 'old':
        status['version'] = '2.1.317'
    elif fault == 'pointer':
        pointer['noHistoryBackfill'] = 1
    elif fault == 'sequence':
        pointer['lastSequenceNum'] = False
    elif fault == 'width':
        pointer['ownerAccountUuid'] = 'short'
    elif fault == 'conflict':
        rows.append(dict(measured()[-1], sessionId=SESSION))
    elif fault == 'prefix':
        data['prefix']['length'] -= 1
    elif fault == 'pid':
        data['remote']['pid'] += 1
    elif fault == 'url':
        status['url'] += 'X'
        status['content'] += 'X'
    elif fault == 'relative':
        before = status['url']
        status['url'] = '/' + data['remote']['bridgeSessionId']
        status['content'] = status['content'].replace(before, status['url'])
    elif fault == 'original':
        rows = rows[-3:]
        data['prefix'] = native.record_boundary(jsonl(rows[:1]).encode())
    assert not matches(world, 'remote-resume', data | dict(record=jsonl(rows)))


def test_cleanup_after_unproved_stop_needs_the_separately_observed_restart(world):
    data = resume(world)
    current = cleanup(data)
    assert matches(world, 'remote-cleanup', current)
    state = qualification.Attempt(world.folder, world.candidate, world.pin, world.sweep, lambda: 0)
    state.baseline_launch, state.candidate_launch = data['baseline_remote']['launch'], data['launch']
    assert state.bound(forms.BY_NAME['remote-resume'], forms.canonical(data), None)
    case, raw = forms.BY_NAME['remote-cleanup'], forms.canonical(current)
    assert not state.bound(case, raw, None)
    state.restart_binding = data['launch'], current['launch'], current['restart_prefix']
    assert state.bound(case, raw, None)
    assert 'bash-restart' not in state.observed and state.candidate_launch == data['launch']
    state.restart_binding = data['launch'], dict(current['launch'], pid=104), current['restart_prefix']
    assert not state.bound(case, raw, None)


@pytest.mark.parametrize('fault', ['original', 'observed', 'restart', 'borrowed', 'changed', 'teardown', 'event'])
def test_cleanup_rechecks_all_three_launches_and_teardown(world, fault):
    current = cleanup(resume(world))
    if fault in ('original', 'observed'):
        current['history']['prefix' if fault == 'original' else 'observed']['sha256'] = '0'*64
    elif fault == 'restart':
        current['restart_prefix']['length'] -= 1
    elif fault == 'borrowed':
        current['remote']['pid'] = current['history']['launch']['pid']
    elif fault == 'changed':
        current['record'] = current['record'].replace('synthetic-slug', 'changed-slug')
    elif fault == 'teardown':
        current['closed']['server_removed'] = False
    elif fault == 'event':
        current['closed']['event'] = 'status:current'
    assert not matches(world, 'remote-cleanup', current)
