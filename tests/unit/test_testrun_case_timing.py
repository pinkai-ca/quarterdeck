"""Opt-in per-case timing from the controller's own reports: generated events only, no pytest run."""

import hashlib
import json

import pytest

from tests.testrunner import cli, evidence, report
from tests.unit.test_testrun_evidence import BASE, START, write


def case(nodeid, setup=0.1, call=1.0, teardown=0.1, *, skipped=False, node='gw0'):
    """One case's three phase reports, as the evidence plugin writes them; a value of None leaves that phase out."""
    out = []
    for when, seconds in (('setup', setup), ('call', call), ('teardown', teardown)):
        if seconds is None:
            continue
        outcome = 'skipped' if skipped and when == 'setup' else 'passed'
        out.append({'kind': 'report', 'nodeid': nodeid, 'when': when, 'outcome': outcome, 'wasxfail': False,
                    'longrepr': '', 'sections': [], 'duration': seconds, 'node': node})
        if skipped and when == 'setup':
            break
    if skipped:
        out.append({'kind': 'report', 'nodeid': nodeid, 'when': 'teardown', 'outcome': 'passed', 'wasxfail': False,
                    'longrepr': '', 'sections': [], 'duration': 0.0, 'node': node})
    return out


def digest(nodeid):
    return hashlib.sha256(nodeid.encode()).hexdigest()[:16]


ORDER = ['tests/unit/test_a.py::test_fast', 'tests/unit/test_a.py::test_slow[secret-word]',
         'tests/unit/test_b.py::test_one', 'tests/unit/test_b.py::test_skipped', 'tests/unit/test_b.py::test_crashed',
         'tests/unit/test_b.py::test_twice', 'tests/unit/test_b.py::test_bad', 'tests/unit/test_c.py::test_never']


def main_events():
    return [
        {'kind': 'start', 'at': 1.0},
        *case(ORDER[0], 0.1, 0.2, 0.1),
        *case(ORDER[1], 0.5, 30.0, 1.5),
        *case(ORDER[2], 0.2, 4.0, 0.3),
        *case(ORDER[3], skipped=True),
        *case(ORDER[4], 0.1, 2.0, None),  # its worker died after call: no teardown report
        *case(ORDER[5], 0.1, 1.0, 0.1), *case(ORDER[5], 0.1, 1.0, 0.1)[1:2],  # call reported twice
        *case(ORDER[6], 0.1, float('nan'), 0.1),
        *case('tests/unit/test_d.py::test_unlisted', 0.1, 0.1, 0.1),  # reported, never in the collection
    ]  # ORDER[7] was collected and never reported


def test_only_complete_cases_are_ranked_and_every_other_state_is_kept_and_counted():
    found = evidence.cases(main_events(), ORDER)
    assert found['counts'] == dict(collected=8, reported=8, complete=3, incomplete=6, skipped=1, invalid=1,
                                   duplicate=1, missing_phase=1, unreported=1, uncollected=1)
    longest = found['longest']
    assert [(entry['case'], entry['ordinal'], entry['total']) for entry in longest] == [
        (digest(ORDER[1]), 1, 32.0), (digest(ORDER[2]), 2, 4.5), (digest(ORDER[0]), 0, 0.4)]
    assert longest[0] == dict(path='tests/unit/test_a.py', case=digest(ORDER[1]), ordinal=1, setup=0.5, call=30.0,
                              teardown=1.5, total=32.0), 'setup, call and teardown, and their total'
    flags = {entry['case']: entry['flags'] for entry in found['incomplete']}
    assert flags == {digest(ORDER[3]): ['skipped'], digest(ORDER[4]): ['missing phase'],
                     digest(ORDER[5]): ['duplicate'], digest(ORDER[6]): ['invalid'], digest(ORDER[7]): ['unreported'],
                     digest('tests/unit/test_d.py::test_unlisted'): ['uncollected']}
    assert all(entry.get('total') is None and 'call' not in entry for entry in found['incomplete']), 'never a zero'
    files = found['files']
    within = {key: value for key, value in longest[1].items() if key != 'path'}
    assert files['tests/unit/test_b.py'] == dict(cases=5, complete=1, incomplete=4, longest=[within])
    assert files['tests/unit/test_c.py'] == dict(cases=1, complete=0, incomplete=1, longest=[])


def test_no_node_id_or_parameter_is_kept():
    text = json.dumps(evidence.cases(main_events(), ORDER))
    assert 'secret-word' not in text and '::' not in text and 'test_slow' not in text


def test_the_lists_are_bounded_and_the_counts_are_whole():
    order = [f'tests/unit/test_{n % 7}.py::test_{n}' for n in range(400)]
    main = [event for n, nodeid in enumerate(order) for event in case(nodeid, 0.0, float(n), 0.0)]
    main += [event for nodeid in order[:120] for event in case(nodeid, 0.0, 1.0, 0.0)[1:2]]  # 120 duplicates
    found = evidence.cases(main, order)
    assert found['counts']['complete'] == 280 and found['counts']['incomplete'] == 120
    assert len(found['longest']) == evidence.CASE_LONGEST and found['longest'][0]['total'] == 399.0
    assert len(found['incomplete']) == evidence.CASE_INCOMPLETE
    assert all(len(row['longest']) <= evidence.CASE_PER_FILE for row in found['files'].values())


def test_a_whole_run_shape_stays_within_its_bound():
    """About this suite's size: 1,100 files and 31,000 cases, a tenth of them incomplete."""
    order = [f'tests/integration/test_generated_file_{n % 1100:04d}.py::test_case_{n}[{n}]' for n in range(31000)]
    main = []
    for n, nodeid in enumerate(order):
        main += case(nodeid, 0.01, (n % 97) / 10, 0.01, skipped=n % 10 == 0)
    size = len(json.dumps(evidence.cases(main, order)))
    assert size < 320 * 1024, f'{size} bytes of case timing in a whole-run receipt'


def test_analyse_adds_case_timing_only_when_opted_in(tmp_path):
    write(tmp_path / 'e', 'main', {**START, 'at': 1.0}, {'kind': 'collected', 'nodeids': ORDER[:3], 'complete': True},
          *[event for event in main_events() if event.get('nodeid') in ORDER[:3]],
          {'kind': 'finish', 'exitstatus': 0})
    plain = evidence.analyse(tmp_path / 'e', 0)
    opted = evidence.analyse(tmp_path / 'e', 0, case_timing=True)
    assert 'cases' not in plain['timing'], 'the default receipt is unchanged'
    cases = opted.pop('timing').pop('cases')
    assert {**opted, 'timing': None} == {**plain, 'timing': None} and cases['counts']['complete'] == 3
    assert [entry['ordinal'] for entry in cases['longest']] == [1, 2, 0], 'ordinals in collection order'


def test_with_workers_the_ordinal_is_each_workers_collection_order(tmp_path):
    write(tmp_path / 'e', 'main', {**START, 'at': 1.0},
          {'kind': 'node_collected', 'node': 'gw0', 'nodeids': ORDER[:3]},
          {'kind': 'node_collected', 'node': 'gw1', 'nodeids': ORDER[:3]},
          *[event for event in main_events() if event.get('nodeid') in ORDER[:3]],
          {'kind': 'finish', 'exitstatus': 0})
    cases = evidence.analyse(tmp_path / 'e', 0, case_timing=True)['timing']['cases']
    assert cases['counts']['collected'] == 3 and [entry['ordinal'] for entry in cases['longest']] == [1, 2, 0]


def test_the_report_says_case_timing_was_kept_without_any_node_id(tmp_path):
    found = dict(counts={}, observed_at_least={},
                 timing={'cases': evidence.cases(main_events(), ORDER)})
    text = report.render(dict(BASE, evidence=found), '', [])
    assert '- case timing: 8 collected, 3 complete, 6 incomplete; kept by hash and ordinal' in text
    assert 'secret-word' not in text and 'test_slow' not in text
    assert '- case timing' not in report.render(dict(BASE, evidence=dict(counts={}, observed_at_least={})), '', [])


def test_the_flag_is_off_by_default_and_on_by_name():
    parser = cli.parser()
    assert parser.parse_args(['run']).case_timing is False
    assert parser.parse_args(['run', '--case-timing']).case_timing is True
