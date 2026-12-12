"""Disabled, data-only collection of synthetic observations for one fresh invocation.

The chain owns exclusive reservations and replay. A prefix cannot authorize
recovery or another spend. Only complete, verified proofs leave this module.
"""

import hashlib
import json

from .. import release_qualification as qualification
from . import codex_admission as admission


def _require(condition):
    if not condition:
        raise ValueError('inconsistent observation')


def _snapshot(value):
    admission._bounded(value)
    # Preserve the order of nested mappings until the writer bytes are bound.
    return json.loads(json.dumps(value, allow_nan=False))


def _launch(take, seat):
    return take(seat + '_launch', 'path digest version entry pool provider_route')


def _collect(phase, expected, observations, counted=None):
    try:
        _require(type(observations) is list and len(observations) <= 13)
        events = iter(observations)
        expected = _snapshot(expected)
        admission._from_json(admission.Claim, expected)
        _require(expected['phase'] == phase)
        token = expected['token']

        def take(step, fields):
            event = _snapshot(next(events))
            _require(event.keys() == {'step', 'phase', 'token', 'data'}
                     and (event['step'], event['phase'], event['token']) == (step, phase, token))
            data = event['data']
            _require(data.keys() == set(fields.split()))
            return data

        qualifying = phase == 'counted'
        reserved = take('reserved', 'claim started_at ' + ('history' if qualifying else 'reverified'))
        claim = reserved['claim']
        _require(claim == expected)
        if not qualifying:
            counted = _snapshot(counted)
            prior = reserved['reverified']
            _require(prior == counted and counted['outcome'] == 'passed')

        origin = 'staged receipt_sha256 verified commit tree contract clean'
        before = take('origin_before', origin)
        consumption = None
        if qualifying:
            consumption = take('consumed', 'day consumed')
            consumption['history'] = reserved['history']
        copy = take('copy', 'commit tree contract clean pin verified pool_route')
        if not qualifying:
            start = take('check_start', 'previous_sequence mark_absent_before started_at minimal')
        task = _launch(take, 'task')
        if qualifying:
            measurements = take('measured', 'cases')['cases']
        task.update(take('task_exit', 'notice'))
        wake = None
        if qualifying:
            notice = task['notice']
        else:
            wake = _launch(take, 'wake')
            wake.update(take('wake_exit', 'notice'))
            result = take('check_result', 'history tested_path tested_digest tested_version checked '
                          'unique passed notice observed_at')
            notice = result.pop('notice')
            proof = dict(counted_sha256=prior['sha256'], counted_token=prior['claim']['token'],
                         check_started_at=start.pop('started_at'), **start, **result)

        teardown = take('teardown', 'removed')
        returned = take('returned', 'exit_code skipped retained')
        cleanup = dict(token=claim['token'], notice=notice, **teardown, **returned)
        if qualifying:
            # Snapshot the state supplied to the writer independently of the
            # later file read. Canonicalizing it here would change its bytes.
            state = take('written', 'state')['state']
            saved = admission._saved(admission._from_json(qualification.State, state))
            campaign = take('campaign', 'readback admitted unique')
            proof = dict(state=state, written_sha256=hashlib.sha256(saved).hexdigest(),
                         measured_sha256=admission._hash(measurements), **campaign)
        after = take('origin_after', origin + ' finished_at')
        for _ in events:
            raise ValueError('extra observation')
        proof['run'] = dict(claim=claim, before=before.pop('staged'), after=after.pop('staged'),
                            path=task['path'], digest=task['digest'], version=task['version'],
                            pool_route=copy.pop('pool_route'), cleanup=cleanup,
                            started_at=reserved['started_at'], finished_at=after.pop('finished_at'),
                            origin_before=before, origin_after=after, copy=copy, consumption=consumption,
                            task=task, wake=wake)
        if qualifying:
            result = admission.verify_counted_json(expected, proof)
        else:
            result = admission.verify_ordinary_json(expected, proof, counted)
        if result['outcome'] == 'passed':
            return dict(**result, proof=proof)
        return dict(outcome=result['outcome'])
    except StopIteration:
        return dict(outcome='incomplete')
    except admission._INVALID:
        return dict(outcome='uncertain')


def collect_counted(claim, observations):
    """Supply the independent file readback as ASCII decoded directly from bytes."""
    return _collect('counted', claim, observations)


def collect_ordinary(claim, observations, counted):
    """Requires the chain's matching verify_counted_json result before the reservation."""
    return _collect('ordinary', claim, observations, counted)
