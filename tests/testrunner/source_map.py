"""Keep a candidate with its result. A map only exists for a checked, matching pair."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path

from . import evidence
from .layout import DIRECTORY, RESULTS, Refused, Root, run_name, write_atomic
from .selection_check import read_receipt


PROBE = 'qd_testrun_source_map'
CANDIDATE = 'source-map.json'
PHASES = ('setup', 'call', 'teardown')


def require(condition, message):
    if not condition:
        raise Refused(f'source map: {message}')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True).encode()


def roles(workers):
    return [f'gw{i}' for i in range(workers)] if workers else ['main']


def observations(events, workers):
    """Use ordinary collection and report events in both arms. Include exact skip identities."""
    ids = None
    skipped = set()
    for role in roles(workers):
        log = events[role]
        collections = [r for r in log if r['kind'] == 'collected']
        require(len(collections) == 1 and collections[0]['complete'] is True, 'partial collection')
        seen = collections[0]['nodeids']
        require(seen and len(seen) == len(set(seen)), 'empty or duplicate collection')
        require(ids is None or ids == seen, 'worker collections differ')
        ids = seen
        skipped.update(r['nodeid'] for r in log if r['kind'] == 'collect' and r['outcome'] == 'skipped')
    outcomes = {node: {} for node in ids}
    owners = {}
    for event in events['main']:
        if event['kind'] != 'report':
            continue
        node, phase = event['nodeid'], event['when']
        owner = event.get('node') or 'main'
        require(node in outcomes and phase in PHASES and phase not in outcomes[node], 'unexpected or repeated report')
        require(owners.setdefault(node, owner) == owner, 'test moved between workers')
        outcomes[node][phase] = [event['outcome'], bool(event.get('wasxfail'))]
    for phases in outcomes.values():
        require('setup' in phases and 'teardown' in phases, 'missing setup or teardown report')
        require('call' in phases or phases['setup'][0] == 'skipped', 'missing call report')
    return outcomes, owners, sorted(skipped)


def check_reading(item):
    require(set(item) == {'modules', 'children', 'unknown'} and
            all(isinstance(values, list) and all(isinstance(s, str) for s in values) for values in item.values()),
            'invalid observation')
    require(all(p.startswith('src/') and '..' not in Path(p).parts for p in item['modules']), 'foreign module path')


def assemble(outcomes, owners, skipped, parts):
    data = {'version': 1, 'nodes': len(outcomes), 'skipped_collectors': skipped,
            'outcomes': digest(encoded(outcomes)), 'collection': {}, 'outside': {}, 'tests': {}}
    if parts is None:
        return data
    tests = data['tests']
    for role, part in parts.items():
        require(part['worker'] == role and part['tool'] in (3, 4), 'wrong worker or monitoring slot')
        for group in ('collection', 'outside'):
            check_reading(part[group])
            data[group][role] = part[group]
        for node, row in part['tests'].items():
            require(node not in tests and owners.get(node) == role, 'duplicate or misplaced test observation')
            phases = outcomes[node]
            require(set(row) == set(phases) | {'shared'}, 'phase observations disagree with reports')
            for observation in row.values():
                check_reading(observation)
            unknown = {reason for reading in row.values() for reason in reading['unknown']}
            if any(outcome == 'skipped' for outcome, _ in phases.values()):
                unknown.add('skipped or xfailed')
            if not any(reading['modules'] for reading in row.values()):
                unknown.add('no source reading')
            tests[node] = {'worker': role, 'phases': row, 'unknown': sorted(unknown)}
    require(tests.keys() == outcomes.keys(), 'missing observation')
    require(any(reading['modules'] for row in tests.values() for reading in row['phases'].values()),
            'no production modules observed in any test')
    data['unknown'] = dict(Counter(reason for row in tests.values() for reason in row['unknown']))
    return data


def retain(result, found, scratch_fd, results_fd, scratch):
    """Only the two comparison lanes pay for reading the full events again."""
    if not found['complete'] or found['deselected'] or found['session_exit'] != 0:
        return {'available': False, 'reason': 'incomplete, filtered or failed run', 'unknown': found['expected']}
    try:
        workers = result['selection']['workers']
        logs, problems = evidence.load(scratch / 'evidence', parent_fd=scratch_fd)
        require(not problems and set(logs) == {'main', *roles(workers)}, 'incomplete worker logs')
        outcomes, owners, skipped = observations(logs, workers)
        require(len(outcomes) == found['expected'] == found['terminal'], 'test totals differ')
        parts = None
        if result['selection']['name'] == 'map-measure':
            folder = os.open('evidence', DIRECTORY, dir_fd=scratch_fd)
            try:
                parts = {role: json.loads(evidence.read_owned(folder, role + '.map', role)) for role in roles(workers)}
            finally:
                os.close(folder)
        candidate = assemble(outcomes, owners, skipped, parts)
        candidate.update(run=result['run'], head=result['target']['head'], tree=result['target']['tree'])
        raw = encoded(candidate)
        write_atomic(results_fd, CANDIDATE, raw)
        return {'available': True, 'sha256': digest(raw), 'nodes': len(outcomes),
                'skipped_collectors': len(skipped), 'unknown': candidate.get('unknown')}
    except (Refused, OSError, KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        return {'available': False, 'reason': str(error), 'unknown': found['expected']}


def candidate(project, result):
    run = run_name(result['run'])
    info = result.get('source_map', {})
    require(info.get('available') is True, f'{run} has no usable observations')
    root = Root(project, create=False)
    try:
        fd = root.child(RESULTS, run, create=False)
        try:
            raw = evidence.read_owned(fd, CANDIDATE, CANDIDATE).encode()
        finally:
            os.close(fd)
    finally:
        root.close()
    require(digest(raw) == info['sha256'], 'candidate changed since the run')
    data = json.loads(raw)
    require(data['version'] == 1 and data['run'] == run and data['head'] == result['target']['head']
            and data['tree'] == result['target']['tree'] and data['nodes'] == result['evidence']['expected'],
            'candidate identity differs from receipt')
    return data


def passing(result):
    outcome, found = result['outcome'], result['evidence']
    require(outcome['status'] == 'passed' and outcome['wrapper_exit'] == outcome['pytest_exit'] == 0
            and result['cleanup']['outcome'] == 'complete', 'run or cleanup did not pass')
    require(found['complete'] is True and found['collection'] == 'complete' and found['expected'] > 0
            and found['terminal'] == found['expected'] and not found['deselected'] and not found['missing']
            and not found['collection_errors'] and not found['workers_lost'], 'incomplete or filtered run')
    # Both map arms and any signing samples must be ordinary isolated runs.
    require('quiet_machine' not in result.get('selection', {}) and '--quiet-machine' not in result['runner'].get('argv', ()),
            'non-signing quiet trial cannot be used for comparison')
    # An experimental receipt cannot qualify by claiming an isolated layout.
    require('experimental' not in result and '--ci-ordered' not in result['runner'].get('argv', ()),
            'experimental CI timing cannot be used for comparison')
    require(result['mode'] == 'isolated' and result['runner']['matches_head'] is True, 'unmatched tool or layout')


def signature(result):
    env = result['environment']
    fixed = {k: v for k, v in env['fixed'].items() if k != 'TESTRUNS_RUN'}
    return (result['target']['head'], result['target']['tree'], result['selection']['workers'],
            result['working_storage']['kind'], result['runner']['files'], result['evidence']['tools'],
            result['evidence']['plugins'], env['memory_mib'], env['PATH'], env['cpus'], env['uid'], fixed)


def verify_pair(baseline, measured, first, second):
    from .run import pytest_argv

    for result, lane in ((baseline, 'map-baseline'), (measured, 'map-measure')):
        passing(result)
        selection = result['selection']
        require(selection['name'] == lane and selection['targets'] == ['tests'] and selection['slots'] == 1,
                'only the two explicit comparison lanes form a pair')
        argv = result['argv']
        expected = pytest_argv(argv[0], Path(result['cleanup']['scratch']), selection['workers'], ['tests'],
                               excluded=selection.get('excluded', ()))  # a run from another program ignores them
        if lane == 'map-measure':
            expected[3:3] = ['-p', PROBE]
        require(argv == expected, 'unexpected instrumentation or target')
        require(result['runner']['head'] == result['target']['head'], 'comparison needs its own committed tool')
    require(baseline['run'] != measured['run'] and signature(baseline) == signature(measured),
            'pair differs in revision, runner, tools, storage or workers')
    require(first['outcomes'] == second['outcomes'] and first['skipped_collectors'] == second['skipped_collectors']
            and first['nodes'] == second['nodes'] == len(second['tests'])
            and baseline['evidence']['counts'] == measured['evidence']['counts'], 'collection or outcomes differ')
    require(not first['skipped_collectors'], 'a collector skipped part of the suite')
    require(not first['tests'] and set(second['collection']) == set(roles(measured['selection']['workers'])),
            'missing measurement or baseline instrumented')


def timing(result):
    seconds = result['seconds']
    require(math.isfinite(seconds) and seconds >= 0, 'missing elapsed time')
    data = result['evidence']['timing']
    return {'run': result['run'], 'head': result['target']['head'], 'workers': result['selection']['workers'],
            'storage': result['working_storage']['kind'], 'pre_cleanup_seconds': seconds,
            'counts': result['evidence']['counts'],
            'phases': data['phases']['suite'], 'collection': data['collection']}


def pair(project, before, after):
    baseline, measured = (read_receipt(project, run_name(name)) for name in (before, after))
    first, second = candidate(project, baseline), candidate(project, measured)
    verify_pair(baseline, measured, first, second)
    return baseline, measured, second
