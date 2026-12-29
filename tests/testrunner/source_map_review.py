"""Explicit measurement, matched comparison and advisory inversion. Never used by run."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import time

from . import evidence, gitops, run, selection_preview, source_map, standing
from .layout import RESULTS, Refused, Root, read_json, write_json
from .selection_check import read_receipt, run_name
from .source_map import require


CLOCK = 'source-map-time.json'


@contextmanager
def folder(project, name):
    root = Root(project, create=False)
    try:
        fd = root.child(RESULTS, run_name(name), create=False)
        try:
            yield fd
        finally:
            os.close(fd)
    finally:
        root.close()


def measure(args, runner_files):
    start, monotonic = time.time_ns(), time.monotonic_ns()
    runner = run.Runner(args, runner_files)
    status = runner.main()
    elapsed, end = time.monotonic_ns() - monotonic, time.time_ns()
    if status:
        return status
    with folder(runner.root.project, runner.run) as fd:
        raw = evidence.read_owned(fd, 'result.json', runner.run)
        result = json.loads(raw)
        require(result['source_map']['available'] is True, result['source_map'].get('reason', 'no evidence'))
        write_json(fd, CLOCK, {'run': runner.run, 'started_ns': start, 'ended_ns': end, 'elapsed_ns': elapsed,
                               'receipt_sha256': source_map.digest(raw.encode())})
    print(f'Candidate only. Wall including setup and finalization {elapsed / 1e9:.3f} s. Compare both runs before use.')
    return 0


def clock(project, result):
    name = result['run']
    with folder(project, name) as fd:
        saved = read_json(fd, CLOCK, CLOCK)
        raw = evidence.read_owned(fd, 'result.json', name)
    require(saved and saved['run'] == name and saved['receipt_sha256'] == source_map.digest(raw.encode())
            and result == json.loads(raw), 'missing time record or changed receipt')
    require(saved['elapsed_ns'] > 0 and saved['ended_ns'] >= saved['started_ns'], 'invalid comparison clock')
    return saved


def comparison(project, args):
    baseline, measured, data = source_map.pair(project, args.baseline, args.measured)
    first, second = clock(project, baseline), clock(project, measured)
    now = time.time_ns()
    require(first['ended_ns'] <= second['started_ns'] <= second['ended_ns'] <= now,
            'comparison runs overlap, are reversed or are in the future')
    elapsed = [item['elapsed_ns'] / 1e9 for item in (first, second)]
    report = {'baseline': source_map.timing(baseline) | {'wall_seconds': elapsed[0]},
              'measured': source_map.timing(measured) | {'wall_seconds': elapsed[1]},
              'wall_difference_seconds': elapsed[1] - elapsed[0],
              'as_of': datetime.fromtimestamp(second['ended_ns'] / 1e9, timezone.utc).isoformat(),
              'age_seconds': (now - second['ended_ns']) / 1e9, 'revision': data['head'],
              'unknown_nodes_by_reason': data['unknown'], 'nodes': data['nodes'],
              'collection': data['collection'], 'outside': data['outside'], 'signing': []}
    for name, wall in getattr(args, 'signing', []):
        result = read_receipt(project, run_name(name))
        source_map.passing(result)
        require(result['selection']['name'] in ('whole', 'targets') and source_map.PROBE not in result['argv']
                and result['selection']['workers'] == measured['selection']['workers']
                and result['working_storage']['kind'] == measured['working_storage']['kind'],
                'ordinary timing needs matched workers and storage')
        # The legacy signing receipt ends its timer before cleanup. Never
        # infer a full wall duration or speedup from that interval.
        measured_wall = None if wall == 'unknown' else float(wall)
        require(measured_wall is None or (math.isfinite(measured_wall) and measured_wall > 0 and
                                         measured_wall >= result['seconds'] - 0.05),
                'signing wall must cover the recorded run')
        report['signing'].append(source_map.timing(result) | {'external_wall_seconds': measured_wall})
    return report, data


def invert(data, production, tests):
    files = {key: set() for key in ('raw', 'shared', 'children', 'python-qd')}
    reasons = defaultdict(set)
    observed = set()
    for node, row in data['tests'].items():
        path = node.partition('::')[0]
        if path not in tests:
            continue
        observed.add(path)
        reasons[path].update(row['unknown'])
        for phase, reading in row['phases'].items():
            if production.intersection(reading['modules']):
                files['shared' if phase == 'shared' else 'raw'].add(path)
            if reading['children']:
                files['children'].add(path)
            if {'python', 'qd'}.intersection(reading['children']):
                files['python-qd'].add(path)
    for path in tests - observed:
        reasons[path].add('unmapped file')
    files['unknown'] = {p for p, problems in reasons.items() if problems}
    return files, {p: sorted(v) for p, v in sorted(reasons.items()) if v}


def preview(args, report, data):
    base = selection_preview.revision('base', args.base)
    tip = selection_preview.revision('tip', args.tip)
    tests, static, changed, production, warnings, readers, _ = selection_preview.analyse(base, tip)
    whole, nodes = selection_preview.read_lists(args.lists)
    listed = whole | set(nodes)
    files, reasons = invert(data, production, tests)
    files['standing'] = tests.intersection(standing.FILES)
    files['changed'] = changed
    files['builder'] = listed & tests
    files['missing'] = listed - tests
    files['static'] = static
    files['inspected'] = readers
    files['inspected-omitted'] = readers - whole
    additions = ('raw', 'shared', 'python-qd', 'standing', 'changed', 'builder', 'inspected')
    files['advisory'] = set().union(*(files[key] for key in additions))
    files['static-only'] = static - files['advisory']
    files['omitted'] = (static | files['advisory']) - whole
    files['node-only'] = files['omitted'] & nodes.keys()
    files['unobserved-sources'] = production - {p for row in data['tests'].values()
                                                for phase in row['phases'].values() for p in phase['modules']}
    if data['head'] != base:
        warnings.add('map revision differs from the base, this is a replay estimate')
    recorded = selection_preview.snapshot(data['head'])
    current = selection_preview.snapshot(tip)
    files['changed-since-map'] = {p for p in tests if recorded.get(p) != current.get(p)}
    if files['changed-since-map']:
        warnings.add('test files changed or added since measurement require review')
    if files['unobserved-sources']:
        warnings.add('unobserved production paths require static review')
    if files['unknown']:
        warnings.add('unknown activity cannot establish independence, review unknown.txt and static-only.txt')
    report.update(base=base, tip=tip, production=sorted(production), warnings=sorted(warnings),
                  counts={key: len(files[key]) for key in files}, unknown_files=reasons)
    args.out.mkdir(parents=True, exist_ok=True)
    for key, paths in sorted(files.items()):
        selection_preview.write(args.out / (key + '.txt'), ''.join(path + '\n' for path in sorted(paths)))
    selection_preview.write(args.out / 'summary.json', json.dumps(report, indent=2, sort_keys=True) + '\n')
    print(f"Advisory map {data['head']}, age {report['age_seconds']:.0f} s. "
          f"{len(files['raw'])} direct, {len(files['advisory'])} proposed, {len(files['unknown'])} unknown files.")
    print(f"Review {args.out / 'summary.json'} and {args.out / 'omitted.txt'}. No tests run.")


def command(args, runner_files):
    try:
        if args.action in ('baseline', 'measure'):
            return measure(args, runner_files)
        project = gitops.resolve(Path.cwd()).project
        report, data = comparison(project, args)
        if args.action == 'preview':
            preview(args, report, data)
        else:
            print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    except (KeyError, TypeError, ValueError, AttributeError, OSError, IndexError) as error:
        raise Refused(f'cannot use source map evidence: {error}') from None
