"""Disabled, data-only collection of synthetic observations for one fresh invocation.

The chain owns exclusive reservations and replay. A prefix cannot authorize
recovery or another spend. Only complete, verified proofs leave this module.
"""

from datetime import datetime
import json
import re

from . import codex_admission as admission, codex_cases


def _require(condition):
    if not condition:
        raise ValueError('inconsistent observation')


def _snapshot(value):
    _require(admission._plain(value))
    raw = admission._canonical(value)
    _require(len(raw) <= admission.PROOF_BYTES)
    return json.loads(raw)


def _origin(take, step, claim):
    data = take(step, 'staged receipt_sha256 verified commit tree contract clean')
    _require(data['verified'] is True and data['clean'] is True
             and re.fullmatch('[0-9a-f]{64}', data['receipt_sha256'])
             and all(data[key] == claim[key] for key in ('commit', 'tree', 'contract'))
             and data['staged'] == claim['candidate'])
    return data


def _launch(take, seat, copy):
    launch = take(seat + '_launch', 'path digest version entry pool provider_route')
    pin = copy['pin']
    route = copy['pool_route']
    _require(launch['entry'] == launch['path'] == pin['path']
             and launch['digest'] == pin['digest'] and launch['version'] == pin['version']
             and launch['pool'] == route['name'] and launch['provider_route'] == route['route'])
    return launch


def _ordinary(take, copy, prior):
    before = take('check_start', 'previous_sequence mark_absent_before started_at minimal')
    launch = _launch(take, 'task', copy)
    _require(take('task_exit', 'notice')['notice'] is False)
    _launch(take, 'wake', copy)
    _require(take('wake_exit', 'notice')['notice'] is False)
    result = take('check_result', 'history tested_path tested_digest tested_version checked unique passed notice')
    _require(result.pop('unique') is True and result.pop('passed') is True)
    # The tested mark has second precision. Its upper bound is the definitive
    # outcome checked by verify_ordinary_json. Neither clock sets the look day.
    start = datetime.fromisoformat(before.pop('started_at'))
    _require(start.utcoffset() is not None and datetime.fromisoformat(result['checked']) >= start.replace(microsecond=0))
    return launch, result.pop('notice'), dict(counted_sha256=prior['sha256'], **before, **result)


def _collect(phase, expected, observations, counted=None):
    try:
        _require(type(observations) is list)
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
        reserved = take('reserved', 'claim history' if qualifying else 'claim reverified')
        claim = reserved['claim']
        _require(claim == expected)
        if qualifying:
            _require(reserved['history'] == 'unused')
        else:
            counted = _snapshot(counted)
            _require(reserved['reverified'] == counted and counted['outcome'] == 'passed')

        before = _origin(take, 'origin_before', claim)
        if qualifying:
            spent = take('consumed', 'day consumed')
            _require(spent['day'] == claim['day'] and spent['consumed'] is True)
        copy = take('copy', 'commit tree contract clean pin verified pool_route')
        _require(copy['clean'] is True and copy['verified'] is True
                 and all(copy[key] == claim[key] for key in ('commit', 'tree', 'contract'))
                 and copy['pin'].keys() == {'path', 'digest', 'version'})
        if qualifying:
            launch = _launch(take, 'task', copy)
            measurements = take('measured', 'cases')['cases']
            notice = take('task_exit', 'notice')['notice']
        else:
            launch, notice, proof = _ordinary(take, copy, reserved['reverified'])

        teardown = take('teardown', 'removed')
        returned = take('returned', 'exit_code skipped retained')
        cleanup = dict(token=claim['token'], notice=notice, **teardown, **returned)
        after = _origin(take, 'origin_after', claim)
        _require(before == after)
        run = dict(claim=claim, before=before['staged'], after=after['staged'],
                   path=launch['path'], digest=launch['digest'], version=launch['version'],
                   pool_route=copy['pool_route'], cleanup=cleanup)
        if qualifying:
            campaign = take('campaign', 'state admitted unique readback_sha256')
            state = campaign['state']
            _require(campaign['unique'] is True and campaign['readback_sha256'] == admission._hash(state))
            ordered = [[name, state['cases'][name]] for name in codex_cases.CASES]
            _require(admission._canonical(measurements) == admission._canonical(ordered))
            proof = dict(run=run, state=state, admitted=campaign['admitted'])
            result = admission.verify_counted_json(expected, proof)
        else:
            proof['run'] = run
            result = admission.verify_ordinary_json(expected, proof, counted)
        for _ in events:
            raise ValueError('extra observation')
        if result['outcome'] == 'passed':
            return dict(**result, proof=proof)
        return dict(outcome=result['outcome'])
    except StopIteration:
        return dict(outcome='incomplete')
    except admission._INVALID:
        return dict(outcome='uncertain')


def collect_counted(claim, observations):
    return _collect('counted', claim, observations)


def collect_ordinary(claim, observations, counted):
    return _collect('ordinary', claim, observations, counted)
