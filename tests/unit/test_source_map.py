"""Synthetic map receipts and inversion, never a real measurement."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.testrunner import cli, report, run, source_map as maps, source_map_review as review, standing
from tests.testrunner.layout import Refused

NODE = 'tests/test_one.py::test_one'
OTHER = 'tests/test_two.py::test_two'
MODULE = 'src/package/entry.py'


def reading(*modules, child=False):
    return {'modules': list(modules), 'children': ['python'] if child else [],
            'unknown': ['child execution'] if child else []}


def events():
    rows = [{'kind': 'collected', 'complete': True, 'nodeids': [NODE, OTHER]}]
    for node in [NODE, OTHER]:
        for phase in maps.PHASES:
            rows.append({'kind': 'report', 'when': phase, 'nodeid': node,
                         'outcome': 'skipped' if node == OTHER and phase == 'call' else 'passed'})
    return {'main': rows}


def worker():
    return {'worker': 'main', 'tool': 3, 'collection': reading('src/imported.py'), 'outside': reading(),
            'tests': {NODE: {'setup': reading(), 'call': reading(MODULE), 'teardown': reading(), 'shared': reading()},
                      OTHER: {'setup': reading(), 'call': reading(child=True), 'teardown': reading(),
                              'shared': reading('src/shared.py')}}}


def receipt(action):
    argv = run.pytest_argv('python', Path('scratch'), 0, ['tests'])
    if action == 'measure':
        argv[3:3] = ['-p', maps.PROBE]
    return {'run': action, 'mode': 'isolated', 'argv': argv,
            'target': {'head': 'a', 'tree': 'tree'},
            'selection': {'name': 'map-' + action, 'targets': ['tests'], 'workers': 0, 'slots': 1},
            'environment': {'fixed': {'TESTRUNS_RUN': action}, 'PATH': '/bin', 'cpus': 4, 'uid': 1, 'memory_mib': 8192},
            'working_storage': {'kind': 'disk'}, 'runner': {'head': 'a', 'matches_head': True, 'files': {'x': 'same'}},
            'cleanup': {'outcome': 'complete', 'scratch': 'scratch'},
            'outcome': {'status': 'passed', 'wrapper_exit': 0, 'pytest_exit': 0},
            'evidence': {'complete': True, 'collection': 'complete', 'expected': 2, 'terminal': 2, 'missing': [],
                         'workers_lost': [], 'collection_errors': 0, 'deselected': 0, 'plugins': [], 'tools': [],
                         'counts': {'passed': 1, 'skipped': 1}, 'timing': {'phases': {'suite': {}}, 'collection': {}}},
            'seconds': 1}


def pair():
    evidence = maps.observations(events(), 0)
    return (receipt('baseline'), receipt('measure'), maps.assemble(*evidence, None),
            maps.assemble(*evidence, {'main': worker()}))


@pytest.mark.parametrize('action', ['measure', 'baseline'])
def test_map_lanes_are_separate_from_all_normal_selections(tmp_path, action):
    parser = cli.parser()
    args = parser.parse_args(['map', action, '--whole', '-n', '4'])
    selection = run.selection(args, tmp_path)
    assert selection == {'name': 'map-' + action, 'targets': ['tests'], 'workers': 4, 'slots': 1}
    assert 'non-signing' in report.selection_label(selection)
    with pytest.raises(SystemExit):
        parser.parse_args(['map', action, '-n', '4'])
    with pytest.raises(SystemExit):
        parser.parse_args(['run', '--whole', '--measure'])
    assert maps.PROBE not in run.pytest_argv('python', tmp_path, 4, ['tests'])


@pytest.mark.parametrize('action', ['baseline', 'measure'])
def test_whole_map_receipt_covers_present_standing_files(tmp_path, monkeypatch, action):
    present, absent = 'tests/test_present.py', 'tests/test_absent.py'
    monkeypatch.setattr(standing, 'CLAUDE_ONLY', (present, absent))
    (tmp_path / 'tests').mkdir()
    (tmp_path / present).touch()
    args = cli.parser().parse_args(['map', action, '--whole', '-n', '4'])
    selected = run.selection(args, tmp_path)
    coverage = run.claude_standing(args, tmp_path, selected)
    assert coverage == dict(included=False, covered=[present], absent=[absent], selected=[], partial=[], omitted=[])
    assert selected['targets'] == ['tests']


def test_eligible_pair_and_separate_raw_shared_unknown_additions():
    baseline, measured, first, second = pair()
    maps.verify_pair(baseline, measured, first, second)
    assert second['unknown'] == {'child execution': 1, 'skipped or xfailed': 1}
    tests = {'tests/test_one.py', 'tests/test_two.py', 'tests/test_new.py'}
    files, reasons = review.invert(second, {MODULE, 'src/shared.py'}, tests)
    assert files['raw'] == {'tests/test_one.py'}
    assert files['shared'] == files['children'] == files['python-qd'] == {'tests/test_two.py'}
    assert files['unknown'] == {'tests/test_new.py', 'tests/test_two.py'}
    assert reasons['tests/test_new.py'] == ['unmapped file']
    assert not review.invert(second, {'src/imported.py'}, tests)[0]['raw']


@pytest.mark.parametrize('group,key,value', [
    ('target', 'tree', 'changed'), ('target', 'head', 'stale'), ('runner', 'files', {}),
    ('selection', 'workers', 1), ('selection', 'name', 'whole'), ('working_storage', 'kind', 'memory'),
    ('environment', 'memory_mib', 123), ('outcome', 'status', 'interrupted'), ('cleanup', 'outcome', 'held'),
    ('evidence', 'collection', 'partial'), ('evidence', 'deselected', 1), ('evidence', 'terminal', 1),
])
def test_mismatched_runs_cannot_displace_an_eligible_pair(group, key, value):
    original = pair()
    changed = deepcopy(original[1])
    changed[group][key] = value
    with pytest.raises(Refused):
        maps.verify_pair(original[0], changed, *original[2:])
    maps.verify_pair(*original)


def test_exact_outcomes_matter_even_with_the_same_counts():
    baseline, measured, first, second = pair()
    second['outcomes'] = 'different skip identities'
    with pytest.raises(Refused, match='outcomes'):
        maps.verify_pair(baseline, measured, first, second)


def test_incomplete_collection_duplicate_terminal_and_absent_worker_data_are_refused():
    sample = events()
    sample['main'][0]['complete'] = False
    with pytest.raises(Refused):
        maps.observations(sample, 0)
    sample = events()
    sample['main'].append(sample['main'][-1])
    with pytest.raises(Refused):
        maps.observations(sample, 0)
    info = maps.observations(events(), 0)
    part = worker()
    del part['tests'][NODE]
    with pytest.raises(Refused, match='missing observation'):
        maps.assemble(*info, {'main': part})


def test_no_reading_and_incomplete_runs_are_explicit_unknowns():
    part = worker()
    part['tests'][NODE]['call'] = reading()
    data = maps.assemble(*maps.observations(events(), 0), {'main': part})
    assert data['unknown']['no source reading'] == 1
    assert maps.retain({}, {'complete': False, 'expected': 5}, None, None, None)['unknown'] == 5


def test_preview_keeps_static_only_and_builder_evidence_separate(tmp_path, monkeypatch):
    _, _, _, data = pair()
    data['head'] = 'old'
    reader = 'tests/test_reader.py'
    files = {'tests/test_one.py', 'tests/test_two.py', 'tests/test_other.py', 'tests/test_added.py', standing.FILES[0], reader}
    monkeypatch.setattr(review.selection_preview, 'revision', lambda side, value: value)
    monkeypatch.setattr(review.selection_preview, 'snapshot', lambda ref: dict.fromkeys(files, ref))
    monkeypatch.setattr(review.selection_preview, 'analyse', lambda base, tip:
                        (files, {'tests/test_other.py', reader}, set(), {MODULE}, set(), {reader}, []))
    listing = tmp_path / 'files'
    listing.write_text('tests/test_added.py\ntests/test_other.py::test_method\n')
    args = SimpleNamespace(base='base', tip='tip', lists=[listing], out=tmp_path / 'preview')
    review.preview(args, {'age_seconds': 123}, data)
    assert (args.out / 'raw.txt').read_text().splitlines() == ['tests/test_one.py']
    assert (args.out / 'node-only.txt').read_text().splitlines() == ['tests/test_other.py']
    assert (args.out / 'advisory.txt').read_text().splitlines() == sorted(files)
    assert (args.out / 'inspected.txt').read_text().splitlines() == [reader]
    assert (args.out / 'inspected-omitted.txt').read_text().splitlines() == [reader]
    assert reader not in (args.out / 'static-only.txt').read_text().splitlines()
    summary = json.loads((args.out / 'summary.json').read_text())
    assert summary['counts']['changed-since-map'] == len(files)
    assert any('replay estimate' in warning for warning in summary['warnings'])


def test_worker_evidence_must_agree_and_every_observation_belongs_to_its_worker():
    collected, *reports = events()['main']
    logs = {'main': [r | {'node': 'gw0' if r['nodeid'] == NODE else 'gw1'} for r in reports],
            'gw0': [collected], 'gw1': [deepcopy(collected)]}
    one, two = worker(), worker()
    one['worker'], two['worker'] = 'gw0', 'gw1'
    del one['tests'][OTHER]
    del two['tests'][NODE]
    observed = maps.observations(logs, 2)
    data = maps.assemble(*observed, {'gw0': one, 'gw1': two})
    assert data['tests'][OTHER]['worker'] == 'gw1'
    one['tests'][OTHER] = two['tests'].pop(OTHER)
    with pytest.raises(Refused, match='misplaced'):
        maps.assemble(*observed, {'gw0': one, 'gw1': two})
    logs['gw1'][0]['nodeids'].reverse()
    with pytest.raises(Refused, match='differ'):
        maps.observations(logs, 2)


def test_retention_reads_only_generated_worker_and_phase_evidence(tmp_path):
    import os

    scratch, result = tmp_path / 'scratch', tmp_path / 'results'
    folder = scratch / 'evidence'
    folder.mkdir(parents=True)
    result.mkdir()
    (folder / 'main.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in events()['main']))
    (folder / 'main.map').write_text(json.dumps(worker()))
    sample = receipt('measure')
    found = sample['evidence'] | {'session_exit': 0}
    before = os.open(scratch, maps.DIRECTORY)
    after = os.open(result, maps.DIRECTORY)
    try:
        record = maps.retain(sample, found, before, after, scratch)
        assert record['available'] and record['nodes'] == 2
        retained = (result / maps.CANDIDATE).read_bytes()
        assert maps.digest(retained) == record['sha256']
        assert json.loads(retained)['unknown']['child execution'] == 1
        (folder / 'main.map').write_text('{')
        assert not maps.retain(sample, found, before, after, scratch)['available']
        assert (result / maps.CANDIDATE).read_bytes() == retained
    finally:
        os.close(after)
        os.close(before)


@pytest.mark.parametrize('index', [0, 1])
def test_experimental_marker_excludes_either_arm_even_if_labelled_isolated(index):
    comparison = pair()
    comparison[index]['experimental'] = {'ci_ordered': True}
    with pytest.raises(Refused, match='experimental'):
        maps.verify_pair(*comparison)


def timed_pair(monkeypatch):
    baseline, measured, _, data = pair()
    data['head'] = 'a'
    monkeypatch.setattr(maps, 'pair', lambda *args: (baseline, measured, data))
    times = {'baseline': {'started_ns': 1, 'ended_ns': 3, 'elapsed_ns': 2_000_000_000},
             'measure': {'started_ns': 4, 'ended_ns': 9, 'elapsed_ns': 5_000_000_000}}
    monkeypatch.setattr(review, 'clock', lambda project, result: times[result['run']])
    return SimpleNamespace(baseline='baseline', measured='measure'), times


def test_comparison_includes_finalization_and_rejects_overlap(monkeypatch):
    args, times = timed_pair(monkeypatch)
    result, _ = review.comparison(None, args)
    assert result['wall_difference_seconds'] == 3
    assert result['measured']['pre_cleanup_seconds'] == 1
    assert result['measured']['wall_seconds'] == 5
    times['measure']['started_ns'] = 2
    with pytest.raises(Refused, match='overlap'):
        review.comparison(None, args)


def test_signing_timings_exclude_experimental_ci(monkeypatch):
    args, _ = timed_pair(monkeypatch)
    signing = receipt('baseline')
    signing['run'] = '20260101-000000-aaaa'
    signing['selection']['name'] = 'whole'
    monkeypatch.setattr(review, 'read_receipt', lambda project, name: signing)
    args.signing = [(signing['run'], '2')]
    result, _ = review.comparison(None, args)
    assert result['signing'] == [maps.timing(signing) | {'external_wall_seconds': 2}]
    signing['mode'] = 'ci-layout'
    with pytest.raises(Refused, match='layout'):
        review.comparison(None, args)
    signing['mode'] = 'isolated'
    signing['experimental'] = {'ci_ordered': True}
    with pytest.raises(Refused, match='experimental'):
        review.comparison(None, args)
    del signing['experimental']
    signing['runner']['argv'] = ['tests/testrun.py', 'run', '--ci-layout', '--ci-ordered', '--whole']
    with pytest.raises(Refused, match='experimental'):
        review.comparison(None, args)


@pytest.mark.parametrize('marker', ['selection', 'argv'])
def test_quiet_fallback_to_eight_is_still_non_signing(marker):
    result = receipt('baseline')
    result['selection'].update(name='whole', workers=8)
    if marker == 'selection':
        result['selection']['quiet_machine'] = {'requested': 24, 'actual': 8}
    else:
        result['runner']['argv'] = ['tests/testrun.py', 'run', '--whole', '--quiet-machine']
    with pytest.raises(Refused, match='non-signing'):
        maps.passing(result)
