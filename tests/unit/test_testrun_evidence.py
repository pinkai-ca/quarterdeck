"""What recorded pytest events prove: complete counts only when every expected item reached a terminal
report and the session finished in agreement; otherwise unknown, with known failures kept."""
import json

import pytest

from tests.testrunner import evidence, report


def write(folder, role, *events):
    folder.mkdir(exist_ok=True)
    with (folder / f'{role}.jsonl').open('a') as handle:
        for event in events:
            handle.write(json.dumps({'role': role, **event}) + '\n')


def phases(nodeid, call='passed', setup='passed', teardown='passed', xfail=False, longrepr='', node=None):
    out = [{'kind': 'report', 'nodeid': nodeid, 'when': 'setup', 'outcome': setup, 'wasxfail': False,
            'longrepr': longrepr if setup == 'failed' else '', 'sections': [], 'node': node}]
    if setup == 'passed':
        out.append({'kind': 'report', 'nodeid': nodeid, 'when': 'call', 'outcome': call, 'wasxfail': xfail,
                    'longrepr': longrepr if call != 'passed' else '', 'sections': [['Captured stdout call', 'out']],
                    'node': node})
    out.append({'kind': 'report', 'nodeid': nodeid, 'when': 'teardown', 'outcome': teardown, 'wasxfail': False,
                'longrepr': longrepr if teardown == 'failed' else '', 'sections': [], 'node': node})
    return out


START = {'kind': 'start', 'plugin': 1, 'pytest': '9.0.2', 'xdist': '3.8.0', 'python': '3.14.4'}


@pytest.mark.parametrize('field', ['pytest', 'xdist', 'python'])
@pytest.mark.parametrize('value', [[], {}, 3, True])
def test_malformed_tool_metadata_is_a_named_cause_not_an_exception(tmp_path, field, value):
    write(tmp_path / 'e', 'main', {**START, field: value},
          {'kind': 'collected', 'nodeids': ['t::a']}, *phases('t::a'), {'kind': 'finish', 'exitstatus': 0})
    found = evidence.analyse(tmp_path / 'e', 0)
    assert not found['complete'] and found['tools'] == []
    assert any(cause.startswith('malformed tools in start event') for cause in found['causes'])
    assert found['observed_at_least']['passed'] == 1 and set(found['counts'].values()) == {None}


@pytest.mark.parametrize('value', [None, 'plugin', {}, [[], 'plugin'], ['plugin', 3]])
def test_malformed_plugin_metadata_is_a_named_cause_not_an_exception(tmp_path, value):
    write(tmp_path / 'e', 'main', {**START, 'plugins': value},
          {'kind': 'collected', 'nodeids': ['t::a']}, *phases('t::a'), {'kind': 'finish', 'exitstatus': 0})
    found = evidence.analyse(tmp_path / 'e', 0)
    assert not found['complete'] and found['plugins'] == []
    assert any(cause.startswith('malformed plugins in start event') for cause in found['causes'])
    assert found['observed_at_least']['passed'] == 1 and set(found['counts'].values()) == {None}


def test_optional_tool_versions_and_valid_plugin_names_are_still_summarized(tmp_path):
    write(tmp_path / 'e', 'main', {**START, 'xdist': None, 'plugins': ['beta', 'alpha']},
          {**START, 'plugins': ['alpha']}, {'kind': 'collected', 'nodeids': ['t::a']},
          *phases('t::a'), {'kind': 'finish', 'exitstatus': 0})
    found = evidence.analyse(tmp_path / 'e', 0)
    assert found['complete'] and found['plugins'] == ['alpha', 'beta']
    assert found['tools'] == [('9.0.2', None, '3.14.4'), ('9.0.2', '3.8.0', '3.14.4')]


def test_every_category_is_counted_as_pytest_counts_it(tmp_path):
    ids = ['t::passed', 't::failed', 't::setup', 't::teardown', 't::skip', 't::xfail', 't::xpass', 't::strict']
    events = [START, {'kind': 'collected', 'nodeids': ids}]
    events += phases('t::passed') + phases('t::failed', call='failed', longrepr='boom')
    events += phases('t::setup', setup='failed', longrepr='fixture broke')
    events += phases('t::teardown', teardown='failed', longrepr='teardown broke')
    events += phases('t::skip', call='skipped') + phases('t::xfail', call='skipped', xfail=True)
    events += phases('t::xpass', xfail=True)
    events += phases('t::strict', call='failed', longrepr='[XPASS(strict)] reason')
    events.append({'kind': 'finish', 'exitstatus': 1})
    write(tmp_path / 'e', 'main', *events)
    found = evidence.analyse(tmp_path / 'e', 1)
    assert found['complete'], found['causes']
    assert found['counts'] == {'passed': 2, 'failed': 2, 'error': 2, 'skipped': 1, 'xfailed': 1, 'xpassed': 1}
    assert [failure['phase'] for failure in found['failures']] == ['call', 'setup', 'teardown', 'call']


def test_a_missing_terminal_report_makes_every_count_unknown_but_keeps_what_is_known(tmp_path):
    events = [START, {'kind': 'collected', 'nodeids': ['t::a', 't::b', 't::c']}]
    events += phases('t::a', call='failed', longrepr='known failure')
    events += phases('t::b')[:2]  # setup and call, never torn down
    write(tmp_path / 'e', 'main', *events)
    found = evidence.analyse(tmp_path / 'e', None)
    assert not found['complete']
    assert found['counts'] == dict.fromkeys(evidence.CATEGORIES)
    assert found['observed_at_least']['failed'] == 1 and found['observed_at_least']['passed'] == 1
    assert found['missing'] == ['t::b', 't::c']
    assert any('did not finish' in cause for cause in found['causes'])
    assert found['failures'][0]['longrepr'] == 'known failure'


def test_collection_errors_stay_known_when_execution_is_unknown(tmp_path):
    write(tmp_path / 'e', 'main', START,
          {'kind': 'collect', 'nodeid': 'tests/test_bad.py', 'outcome': 'failed', 'longrepr': 'SyntaxError', 'sections': []},
          {'kind': 'collected', 'nodeids': []}, {'kind': 'finish', 'exitstatus': 2})
    found = evidence.analyse(tmp_path / 'e', 2)
    assert not found['complete'] and found['collection_errors'] == 1
    assert found['failures'] == [{'nodeid': 'tests/test_bad.py', 'phase': 'collection', 'node': 'main',
                                  'longrepr': 'SyntaxError', 'sections': []}]


def test_xdist_expected_set_comes_from_every_worker_and_a_lost_worker_is_incomplete(tmp_path):
    ids = ['t::a', 't::b']
    write(tmp_path / 'e', 'main', START,
          {'kind': 'node_collected', 'node': 'gw0', 'nodeids': ids},
          {'kind': 'node_collected', 'node': 'gw1', 'nodeids': ids},
          *phases('t::a', node='gw0'),
          {'kind': 'crash', 'nodeid': 't::b', 'node': 'gw1', 'longrepr': 'worker gw1 crashed'},
          {'kind': 'report', 'nodeid': 't::b', 'when': '???', 'outcome': 'failed', 'wasxfail': False,
           'longrepr': 'worker gw1 crashed while running t::b', 'sections': [], 'node': 'gw1'},
          {'kind': 'node_down', 'node': 'gw1', 'error': 'Not properly terminated'},
          {'kind': 'finish', 'exitstatus': 1})
    write(tmp_path / 'e', 'gw0', START, {'kind': 'deselected', 'nodeids': ['t::c']},
          {'kind': 'collected', 'nodeids': ids})
    found = evidence.analyse(tmp_path / 'e', 1)
    assert found['expected'] == 2 and found['deselected'] == 1 and found['xdist']
    assert not found['complete'] and found['crashed_items'] == ['t::b']
    assert found['workers_lost'] == [{'node': 'gw1', 'error': 'Not properly terminated'}]
    assert found['failures'][0]['phase'] == '???'


def test_workers_that_disagree_on_collection_are_incomplete(tmp_path):
    write(tmp_path / 'e', 'main', START, {'kind': 'node_collected', 'node': 'gw0', 'nodeids': ['t::a']},
          {'kind': 'node_collected', 'node': 'gw1', 'nodeids': ['t::a', 't::b']}, *phases('t::a'), *phases('t::b'),
          {'kind': 'finish', 'exitstatus': 0})
    found = evidence.analyse(tmp_path / 'e', 0)
    assert not found['complete'] and any('different sets' in cause for cause in found['causes'])


def test_an_exit_that_disagrees_with_the_reports_is_incomplete(tmp_path):
    write(tmp_path / 'e', 'main', START, {'kind': 'collected', 'nodeids': ['t::a']}, *phases('t::a'),
          {'kind': 'finish', 'exitstatus': 0})
    assert not evidence.analyse(tmp_path / 'e', 3)['complete']
    assert evidence.analyse(tmp_path / 'e', 0)['complete']


def test_no_tests_is_complete_only_with_exit_five(tmp_path):
    write(tmp_path / 'e', 'main', START, {'kind': 'collected', 'nodeids': []}, {'kind': 'finish', 'exitstatus': 5})
    found = evidence.analyse(tmp_path / 'e', 5)
    assert found['complete'] and found['expected'] == 0


def test_no_evidence_and_torn_lines_are_never_complete(tmp_path):
    assert not evidence.analyse(tmp_path / 'absent', 0)['complete']
    write(tmp_path / 'e', 'main', START, {'kind': 'collected', 'nodeids': []}, {'kind': 'finish', 'exitstatus': 5})
    with (tmp_path / 'e' / 'main.jsonl').open('a') as handle:
        handle.write('{"kind": "repo')
    found = evidence.analyse(tmp_path / 'e', 5)
    assert not found['complete'] and found['problems']


def test_a_run_stopped_before_collection_states_no_expected_count_and_says_where_it_stopped(tmp_path):
    in_setup = evidence.analyse(tmp_path / 'absent', None)
    write(tmp_path / 'e', 'main', START, {'kind': 'interrupt', 'text': 'KeyboardInterrupt'},
          {'kind': 'finish', 'exitstatus': 2})
    in_collection = evidence.analyse(tmp_path / 'e', 2)
    write(tmp_path / 'f', 'main', START, {'kind': 'finish', 'exitstatus': 5})
    unexplained = evidence.analyse(tmp_path / 'f', 5)
    for found in (in_setup, in_collection, unexplained):
        assert found['expected'] is None and found['collection'] == 'none'
        assert found['missing'] == [] and not found['complete']
        assert 'collection never finished (no collection was recorded)' in found['causes']
        assert set(found['counts'].values()) == {None}
    base = {'run': 'synthetic', 'target': {'top': '/t', 'head': 'h', 'tree': 't'}, 'runner': {},
            'outcome': {'status': 'timeout', 'wrapper_exit': 3}}
    setup_text = report.render(dict(base, evidence=in_setup), '', [])
    collection_text = report.render(dict(base, evidence=in_collection), '', [])
    assert 'expected unknown' in setup_text and 'expected unknown' in collection_text
    assert report.NEVER_COLLECTED_SETUP in setup_text and report.NEVER_COLLECTED_DURING not in setup_text
    assert report.NEVER_COLLECTED_DURING in collection_text and report.NEVER_COLLECTED_SETUP not in collection_text


START_2 = {**START, 'plugin': 2}
BASE = {'run': 'synthetic', 'target': {'top': '/t', 'head': 'h', 'tree': 't'}, 'runner': {},
        'outcome': {'status': 'timeout', 'wrapper_exit': 3}}


def test_an_interrupted_collection_keeps_what_it_collected_but_states_no_expected_count(tmp_path):
    write(tmp_path / 'e', 'main', START_2, {'kind': 'collected', 'nodeids': ['t::a'], 'complete': False},
          {'kind': 'interrupt', 'text': 'KeyboardInterrupt'}, {'kind': 'finish', 'exitstatus': 2})
    found = evidence.analyse(tmp_path / 'e', 2)
    assert found['collection'] == 'partial' and found['expected'] is None and not found['complete']
    assert found['missing'] == ['t::a'], 'a test known to be collected and never reported stays named'
    assert 'collection interrupted: the recorded collection is partial' in found['causes']
    text = report.render(dict(BASE, evidence=found), '', [])
    assert report.COLLECTION_INTERRUPTED in text and f'{report.PARTIAL_MISSING} (1):' in text
    assert report.NEVER_COLLECTED_DURING not in text and report.PLUGIN_1 not in text


def test_a_marked_collection_with_errors_is_complete_and_its_errors_stay_known(tmp_path):
    write(tmp_path / 'e', 'main', START_2,
          {'kind': 'collect', 'nodeid': 'tests/test_bad.py', 'outcome': 'failed', 'longrepr': 'SyntaxError', 'sections': []},
          {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True}, {'kind': 'finish', 'exitstatus': 2})
    found = evidence.analyse(tmp_path / 'e', 2)
    assert found['collection'] == 'complete' and found['expected'] == 1 and found['collection_errors'] == 1
    assert not found['complete'] and found['missing'] == ['t::a']


def test_every_xdist_worker_must_have_completed_its_own_collection(tmp_path):
    ids = ['t::a', 't::b']
    nodes = [{'kind': 'node_collected', 'node': node, 'nodeids': ids} for node in ('gw0', 'gw1')]
    write(tmp_path / 'e', 'main', START_2, *nodes)
    write(tmp_path / 'e', 'gw0', START_2, {'kind': 'collected', 'nodeids': ids, 'complete': True})
    write(tmp_path / 'e', 'gw1', START_2, {'kind': 'collected', 'nodeids': ids[:1], 'complete': False})
    found = evidence.analyse(tmp_path / 'e', None)
    assert found['collection'] == 'partial' and found['expected'] is None
    write(tmp_path / 'f', 'main', START_2, *nodes)
    for node in ('gw0', 'gw1'):
        write(tmp_path / 'f', node, START_2, {'kind': 'collected', 'nodeids': ids, 'complete': True})
    assert evidence.analyse(tmp_path / 'f', None)['expected'] == 2


def test_a_started_or_lost_worker_without_its_own_marked_collection_leaves_the_collection_partial(tmp_path):
    ids = ['t::a', 't::b']
    nodes = [{'kind': 'node_collected', 'node': node, 'nodeids': ids} for node in ('gw0', 'gw1')]
    marked = {'kind': 'collected', 'nodeids': ids, 'complete': True}
    for folder, extra in (('started', None), ('lost', 'gw2')):
        down = [{'kind': 'node_down', 'node': extra, 'error': 'synthetic worker lost'}] if extra else []
        write(tmp_path / folder, 'main', START_2, *nodes, *down)
        for node in ('gw0', 'gw1'):
            write(tmp_path / folder, node, START_2, marked)
        if not extra:
            write(tmp_path / folder, 'gw2', START_2)  # its recorder started; no collection arrived
        found = evidence.analyse(tmp_path / folder, None)
        assert found['collection'] == 'partial' and found['expected'] is None, folder
        assert found['missing'] == ids, 'what the reporting workers collected stays named'


def test_versions_that_differ_or_are_missing_leave_the_collection_unverified(tmp_path):
    marked = {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True}
    unversioned = {key: value for key, value in START.items() if key != 'plugin'}
    for folder, first in (('mixed', START), ('missing', unversioned)):
        write(tmp_path / folder, 'main', first, {'kind': 'node_collected', 'node': 'gw0', 'nodeids': ['t::a']})
        write(tmp_path / folder, 'gw0', START_2, marked)
        found = evidence.analyse(tmp_path / folder, None)
        assert found['collection'] == 'unverified' and found['expected'] is None, folder
        assert any(cause.startswith('evidence plugin versions differ or are missing') for cause in found['causes'])
        assert found['missing'] == ['t::a']
        text = report.render(dict(BASE, evidence=found), '', [])
        assert report.COLLECTION_UNVERIFIED in text and report.PLUGIN_1 not in text


def test_modern_versions_must_agree_and_a_malformed_version_is_unverified_not_an_error(tmp_path):
    marked = {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True}
    for folder, other in (('two-and-three', 3), ('malformed', ['2']), ('text', '2')):
        write(tmp_path / folder, 'main', START_2, {'kind': 'node_collected', 'node': 'gw0', 'nodeids': ['t::a']})
        write(tmp_path / folder, 'gw0', {**START, 'plugin': other}, marked)
        found = evidence.analyse(tmp_path / folder, None)
        assert found['collection'] == 'unverified' and found['expected'] is None, folder
        assert any(cause.startswith('evidence plugin versions differ or are missing') for cause in found['causes'])
        assert found['missing'] == ['t::a']
    assert evidence.analyse(tmp_path / 'two-and-three', None)['plugin'] == [2, 3]


def test_a_collection_recorded_with_no_start_is_not_complete(tmp_path):
    write(tmp_path / 'e', 'main', {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True},
          {'kind': 'finish', 'exitstatus': 1})
    found = evidence.analyse(tmp_path / 'e', 1)
    assert found['collection'] == 'unverified' and found['expected'] is None and not found['complete']
    assert 'the evidence plugin never started' in found['causes']


def test_plugin_1_evidence_is_read_as_before_and_the_report_says_so(tmp_path):
    write(tmp_path / 'e', 'main', START, {'kind': 'collected', 'nodeids': ['t::a']},
          {'kind': 'interrupt', 'text': 'KeyboardInterrupt'}, {'kind': 'finish', 'exitstatus': 2})
    found = evidence.analyse(tmp_path / 'e', 2)
    assert found['collection'] == 'complete' and found['expected'] == 1 and found['missing'] == ['t::a']
    assert report.PLUGIN_1 in report.render(dict(BASE, evidence=found), '', [])


def test_failure_files_are_complete_and_the_report_summary_points_at_them(tmp_path):
    long = '\n'.join(f'line {n}' for n in range(5000))
    failures = [{'nodeid': 't::a', 'phase': 'call', 'node': 'gw0', 'longrepr': long,
                 'sections': [['Captured stdout call', 'printed ```` with fences']]}]
    folder = tmp_path / 'results'
    folder.mkdir()
    import os
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        index = report.write_failures(fd, failures)
        result = {'run': 'synthetic', 'target': {'top': '/t', 'head': 'h', 'tree': 't'}, 'runner': {},
                  'outcome': {'status': 'failed', 'wrapper_exit': 1}, 'failures': index,
                  'evidence': {'complete': True, 'counts': {'failed': 1}}}
        report.write(fd, result, 'console ``` text', failures)
    finally:
        os.close(fd)
    text = (folder / 'failures' / '001.txt').read_text()
    assert 'line 4999' in text and 'printed ```` with fences' in text
    rendered = (folder / 'report.md').read_text()
    assert 'failures/001.txt' in rendered and 'Summary truncated' in rendered and 'line 4999' not in rendered
    assert '````\nconsole ``` text' in rendered  # a fence longer than any run of backticks inside
    assert json.loads((folder / 'result.json').read_text())['format'] == 1
    assert sorted(path.name for path in folder.iterdir()) == ['failures', 'report.md', 'result.json']


def test_a_serial_run_records_its_collection_interval_and_phase_totals():
    main = [
        {'kind': 'start', 'at': 10.0},
        {'kind': 'collected', 'at': 46.5, 'complete': True, 'nodeids': ['tests/a.py::one', 'tests/a.py::two']},
        {'kind': 'report', 'nodeid': 'tests/a.py::one', 'when': 'setup', 'duration': 0.5, 'at': 50, 'node': None},
        {'kind': 'report', 'nodeid': 'tests/a.py::one', 'when': 'call', 'duration': 2.0, 'at': 52, 'node': None},
        {'kind': 'report', 'nodeid': 'tests/a.py::one', 'when': 'teardown', 'duration': 0.25, 'at': 53, 'node': None},
        {'kind': 'report', 'nodeid': 'tests/b.py::two', 'when': 'setup', 'duration': 0.0, 'at': 54, 'node': None},
        {'kind': 'report', 'nodeid': 'tests/b.py::two', 'when': 'call', 'duration': 1.0, 'at': 55, 'node': None},
        {'kind': 'report', 'nodeid': 'tests/b.py::two', 'when': 'teardown', 'duration': 0.0, 'at': 56, 'node': None},
    ]
    found = evidence.timing(main)
    assert found['workers'] == {'main': {'busy': 3.75, 'tests': 2, 'last': 46.0}}
    assert found['groups'] == {'tests/a.py': 2.75, 'tests/b.py': 1.0}
    assert found['collection'] == {'mode': 'serial', 'serial': {'seconds': 36.5, 'complete': True},
                                   'workers': {}, 'controller': {}}
    assert found['phases']['suite'] == {'setup': {'seconds': 0.5, 'complete': True},
                                        'call': {'seconds': 3.0, 'complete': True},
                                        'teardown': {'seconds': 0.25, 'complete': True}}
    assert found['phases']['files']['tests/a.py'] == {'setup': {'seconds': 0.5, 'complete': True},
                                                      'call': {'seconds': 2.0, 'complete': True},
                                                      'teardown': {'seconds': 0.25, 'complete': True}}
    assert found['phases']['files']['tests/b.py']['setup'] == {'seconds': 0.0, 'complete': True}
    assert 'tests/a.py::one' not in json.dumps(found) and 'nodeids' not in json.dumps(found)


def test_missing_negative_and_nonfinite_times_are_not_stored_as_zero_or_complete():
    main = [
        {'kind': 'start', 'at': float('nan')},
        {'kind': 'collected', 'at': 20.0, 'complete': True, 'nodeids': ['tests/a.py::t']},
        {'kind': 'report', 'nodeid': 'tests/a.py::t', 'when': 'setup', 'duration': None, 'node': 'main'},
        {'kind': 'report', 'nodeid': 'tests/a.py::t', 'when': 'call', 'duration': -1.0, 'node': 'main'},
        {'kind': 'report', 'nodeid': 'tests/a.py::t', 'when': 'teardown', 'duration': float('inf'), 'node': 'main'},
        {'kind': 'report', 'nodeid': 'tests/b.py::u', 'when': 'call', 'duration': 1.5, 'node': 'main'},
        {'kind': 'report', 'nodeid': 'tests/b.py::u', 'when': 'call', 'duration': float('nan'), 'node': 'main'},
        {'kind': 'report', 'nodeid': 'tests/c.py::v', 'when': 'setup', 'duration': 0.0, 'node': 'main'},
        {'kind': 'report', 'nodeid': 'tests/c.py::v', 'when': 'setup', 'duration': None, 'node': 'main'},
    ]
    found = evidence.timing(main)
    assert found['collection']['mode'] == 'serial'
    assert found['collection']['serial'] == {'seconds': None, 'complete': False}
    assert found['phases']['suite']['setup'] == {'seconds': 0.0, 'complete': False}
    assert found['phases']['suite']['call'] == {'seconds': 1.5, 'complete': False}
    assert found['phases']['suite']['teardown'] == {'seconds': None, 'complete': False}
    assert found['phases']['files']['tests/a.py'] == {
        'setup': {'seconds': None, 'complete': False},
        'call': {'seconds': None, 'complete': False},
        'teardown': {'seconds': None, 'complete': False}}
    assert found['groups']['tests/a.py'] == 0.0
    assert found['groups']['tests/b.py'] == 1.5
    assert found['workers']['main']['busy'] == 1.5


def test_a_negative_or_repeated_collection_span_is_not_an_interval():
    negative = evidence.timing([{'kind': 'start', 'at': 50.0},
                                {'kind': 'collected', 'at': 40.0, 'complete': True, 'nodeids': []}])
    assert negative['collection']['serial'] == {'seconds': None, 'complete': False}
    repeated = evidence.timing([{'kind': 'start', 'at': 1.0},
                                {'kind': 'collected', 'at': 2.0, 'complete': True, 'nodeids': []},
                                {'kind': 'collected', 'at': 3.0, 'complete': True, 'nodeids': []}])
    assert repeated['collection']['serial'] == {'seconds': None, 'complete': False}


def test_a_partial_or_unmarked_collection_keeps_its_span_without_calling_it_complete():
    partial = evidence.timing([{'kind': 'start', 'at': 10.0},
                               {'kind': 'collected', 'at': 12.25, 'complete': False, 'nodeids': ['tests/a.py::t']}])
    assert partial['collection']['serial'] == {'seconds': 2.25, 'complete': False}
    unmarked = evidence.timing([{'kind': 'start', 'at': 1.0},
                                {'kind': 'collected', 'at': 4.0, 'nodeids': ['t::a']}])
    assert unmarked['collection']['serial'] == {'seconds': 3.0, 'complete': False}


def test_a_node_collection_without_a_name_is_not_read_as_a_serial_run():
    main = [{'kind': 'start', 'at': 1.0},
            {'kind': 'collected', 'at': 5.0, 'complete': True, 'nodeids': []},
            {'kind': 'node_collected', 'node': None, 'at': 4.0, 'nodeids': ['t::a']}]
    found = evidence.timing(main)
    assert found['collection'] == {'mode': 'workers', 'serial': None, 'workers': {}, 'controller': {}}


def test_worker_collection_is_separate_from_the_controller_and_ignores_worker_reports():
    main = [
        {'kind': 'start', 'at': 100.0},
        {'kind': 'node_collected', 'node': 'gw0', 'at': 136.963, 'nodeids': ['tests/a.py::one']},
        {'kind': 'node_collected', 'node': 'gw1', 'at': 140.0, 'nodeids': ['tests/a.py::one']},
        {'kind': 'node_collected', 'node': 'gw2', 'at': 138.0, 'nodeids': ['secret']},
        {'kind': 'node_collected', 'node': 'gw2', 'at': 139.0, 'nodeids': ['secret']},
        {'kind': 'node_collected', 'node': 'gw4', 'at': 90.0, 'nodeids': ['tests/a.py::one']},
        {'kind': 'report', 'nodeid': 'tests/a.py::one', 'when': 'call', 'duration': 2.0, 'at': 150.0, 'node': 'gw0'},
    ]
    events = {
        'main': main,
        'gw0': [{'kind': 'start', 'at': 101.0},
                {'kind': 'collected', 'at': 137.963, 'complete': True, 'nodeids': ['tests/a.py::one']},
                {'kind': 'report', 'nodeid': 'tests/a.py::one', 'when': 'call', 'duration': 1000.0, 'node': 'gw0'}],
        'gw1': [{'kind': 'start', 'at': 101.5},
                {'kind': 'collected', 'at': 130.0, 'complete': False, 'nodeids': ['tests/a.py::one']}],
        'gw3': [{'kind': 'start', 'at': 102.0}],
    }
    found = evidence.timing(main, events)
    assert found['collection']['mode'] == 'workers' and found['collection']['serial'] is None
    assert found['collection']['workers']['gw0'] == {'seconds': 36.963, 'complete': True}
    assert found['collection']['controller']['gw0'] == {'seconds': 36.963, 'complete': True}
    assert found['collection']['workers']['gw1'] == {'seconds': 28.5, 'complete': False}
    assert found['collection']['controller']['gw1'] == {'seconds': 40.0, 'complete': True}
    assert found['collection']['workers']['gw2'] == {'seconds': None, 'complete': False}
    assert found['collection']['controller']['gw2'] == {'seconds': None, 'complete': False}
    assert found['collection']['workers']['gw3'] == {'seconds': None, 'complete': False}
    assert found['collection']['controller']['gw3'] == {'seconds': None, 'complete': False}
    assert found['collection']['workers']['gw4'] == {'seconds': None, 'complete': False}
    assert found['collection']['controller']['gw4'] == {'seconds': None, 'complete': False}
    assert found['phases']['suite'] == {'setup': {'seconds': None, 'complete': False},
                                        'call': {'seconds': 2.0, 'complete': True},
                                        'teardown': {'seconds': None, 'complete': False}}
    assert found['groups'] == {'tests/a.py': 2.0}
    assert found['workers'] == {'gw0': {'busy': 2.0, 'tests': 0, 'last': 50.0}}
    text = json.dumps(found)
    assert 'secret' not in text and 'tests/a.py::one' not in text and 'nodeids' not in text


def test_analyse_reads_collection_from_the_recorded_files_and_still_judges_the_run(tmp_path):
    write(tmp_path / 'e', 'main',
          {'kind': 'start', 'plugin': 2, 'at': 100.0, 'pytest': '9', 'xdist': '3', 'python': '3'},
          {'kind': 'node_collected', 'node': 'gw0', 'at': 138.0, 'nodeids': ['t::a']},
          {'kind': 'report', 'nodeid': 't::a', 'when': 'setup', 'outcome': 'passed', 'wasxfail': False,
           'longrepr': '', 'sections': [], 'duration': 0.4, 'at': 140.0, 'node': 'gw0'},
          {'kind': 'report', 'nodeid': 't::a', 'when': 'call', 'outcome': 'passed', 'wasxfail': False,
           'longrepr': '', 'sections': [], 'duration': 1.0, 'at': 141.0, 'node': 'gw0'},
          {'kind': 'report', 'nodeid': 't::a', 'when': 'teardown', 'outcome': 'passed', 'wasxfail': False,
           'longrepr': '', 'sections': [], 'duration': 0.1, 'at': 142.0, 'node': 'gw0'},
          {'kind': 'finish', 'exitstatus': 0})
    write(tmp_path / 'e', 'gw0',
          {'kind': 'start', 'plugin': 2, 'at': 101.0, 'pytest': '9', 'xdist': '3', 'python': '3'},
          {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True, 'at': 137.5},
          {'kind': 'report', 'nodeid': 't::a', 'when': 'call', 'duration': 1000.0, 'outcome': 'passed',
           'wasxfail': False, 'longrepr': '', 'sections': [], 'node': 'gw0'})
    found = evidence.analyse(tmp_path / 'e', 0)
    assert found['complete'], found['causes']
    timing = found['timing']
    assert timing['collection']['workers']['gw0'] == {'seconds': 36.5, 'complete': True}
    assert timing['collection']['controller']['gw0'] == {'seconds': 38.0, 'complete': True}
    assert timing['collection']['serial'] is None
    assert timing['phases']['files']['t'] == {'setup': {'seconds': 0.4, 'complete': True},
                                              'call': {'seconds': 1.0, 'complete': True},
                                              'teardown': {'seconds': 0.1, 'complete': True}}
    assert timing['groups'] == {'t': 1.5}
    assert 't::a' not in json.dumps(timing)
    write(tmp_path / 'serial', 'main', START, {'kind': 'collected', 'nodeids': ['t::a']},
          *phases('t::a'), {'kind': 'finish', 'exitstatus': 0})
    serial = evidence.analyse(tmp_path / 'serial', 0)
    assert serial['complete']
    assert serial['timing']['collection'] == {'mode': 'serial', 'serial': {'seconds': None, 'complete': False},
                                              'workers': {}, 'controller': {}}
    assert serial['timing']['phases']['suite']['call'] == {'seconds': None, 'complete': False}
    assert serial['timing']['groups'] == {'t': 0.0}


def _started(at):
    return {'kind': 'start', 'plugin': 2, 'at': at, 'pytest': '9', 'xdist': '3', 'python': '3'}


def _report(nodeid, when, duration, at, node='main'):
    return {'kind': 'report', 'nodeid': nodeid, 'when': when, 'outcome': 'passed', 'wasxfail': False,
            'longrepr': '', 'sections': [], 'duration': duration, 'at': at, 'node': node}


def test_a_worker_known_only_by_node_down_is_timed_with_both_intervals_absent(tmp_path):
    absent = {'seconds': None, 'complete': False}
    write(tmp_path / 'beside', 'main', _started(10.0),
          {'kind': 'node_collected', 'node': 'gw0', 'at': 20.0, 'nodeids': ['t::a']},
          {'kind': 'node_down', 'node': 'gw1', 'at': 40.0, 'error': 'worker gone before its log'},
          {'kind': 'node_down', 'node': 'gw0', 'at': 50.0, 'error': 'late notice'},
          _report('t::a', 'setup', 0.2, 21.0, 'gw0'),
          _report('t::a', 'call', 1.0, 22.0, 'gw0'),
          _report('t::a', 'teardown', 0.1, 23.0, 'gw0'),
          {'kind': 'finish', 'exitstatus': 1})
    write(tmp_path / 'beside', 'gw0', _started(11.0),
          {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True, 'at': 18.0},
          _report('t::a', 'call', 1000.0, 19.0, 'gw0'))
    found = evidence.analyse(tmp_path / 'beside', 1)
    assert not found['complete'] and found['collection'] == 'partial' and found['xdist']
    assert found['workers_lost'] == [{'node': 'gw1', 'error': 'worker gone before its log'},
                                     {'node': 'gw0', 'error': 'late notice'}]
    timing = found['timing']
    assert timing['collection']['mode'] == 'workers' and timing['collection']['serial'] is None
    assert timing['collection']['workers']['gw0'] == {'seconds': 7.0, 'complete': True}
    assert timing['collection']['controller']['gw0'] == {'seconds': 10.0, 'complete': True}
    assert timing['collection']['workers']['gw1'] == absent
    assert timing['collection']['controller']['gw1'] == absent
    assert timing['phases']['suite']['call'] == {'seconds': 1.0, 'complete': True}
    assert timing['groups'] == {'t': 1.3}
    write(tmp_path / 'alone', 'main', _started(10.0),
          {'kind': 'node_down', 'node': 'gw0', 'at': 25.0, 'error': 'died before collection'},
          {'kind': 'finish', 'exitstatus': 5})
    alone = evidence.analyse(tmp_path / 'alone', 5)
    assert not alone['complete'] and alone['collection'] == 'none' and not alone['xdist']
    assert alone['workers_lost'] == [{'node': 'gw0', 'error': 'died before collection'}]
    assert alone['timing']['collection'] == {'mode': 'workers', 'serial': None,
                                             'workers': {'gw0': absent}, 'controller': {'gw0': absent}}


def test_a_repeated_start_is_not_a_collection_interval(tmp_path):
    write(tmp_path / 'worker', 'main', _started(100.0),
          {'kind': 'node_collected', 'node': 'gw0', 'at': 110.0, 'nodeids': ['t::a']},
          _report('t::a', 'call', 1.0, 120.0, 'gw0'),
          _report('t::a', 'teardown', 0.2, 121.0, 'gw0'),
          {'kind': 'finish', 'exitstatus': 0})
    write(tmp_path / 'worker', 'gw0', _started(101.0), _started(103.0),
          {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True, 'at': 108.0})
    worker = evidence.analyse(tmp_path / 'worker', 0)
    assert worker['complete'], worker['causes']
    assert worker['timing']['collection']['workers']['gw0'] == {'seconds': None, 'complete': False}
    assert worker['timing']['collection']['controller']['gw0'] == {'seconds': 10.0, 'complete': True}
    assert worker['timing']['workers']['gw0']['last'] == 21.0

    write(tmp_path / 'controller', 'main', _started(100.0), _started(104.0),
          {'kind': 'node_collected', 'node': 'gw0', 'at': 110.0, 'nodeids': ['t::a']},
          _report('t::a', 'call', 2.0, 130.0, 'gw0'),
          _report('t::a', 'teardown', 0.25, 131.0, 'gw0'),
          {'kind': 'finish', 'exitstatus': 0})
    write(tmp_path / 'controller', 'gw0', _started(102.0),
          {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True, 'at': 109.0})
    controller = evidence.analyse(tmp_path / 'controller', 0)
    assert controller['complete'], controller['causes']
    assert controller['timing']['collection']['workers']['gw0'] == {'seconds': 7.0, 'complete': True}
    assert controller['timing']['collection']['controller']['gw0'] == {'seconds': None, 'complete': False}
    assert controller['timing']['workers']['gw0']['last'] == 31.0

    write(tmp_path / 'serial', 'main', _started(10.0), _started(12.0),
          {'kind': 'collected', 'nodeids': ['t::a'], 'complete': True, 'at': 40.0},
          _report('t::a', 'call', 1.0, 48.0),
          _report('t::a', 'teardown', 0.5, 50.0),
          {'kind': 'finish', 'exitstatus': 0})
    serial = evidence.analyse(tmp_path / 'serial', 0)
    assert serial['complete'], serial['causes']
    assert serial['timing']['collection'] == {'mode': 'serial', 'serial': {'seconds': None, 'complete': False},
                                              'workers': {}, 'controller': {}}
    assert serial['timing']['workers']['main']['last'] == 40.0
    assert serial['timing']['workers']['main']['busy'] == 1.5


def test_a_phase_that_is_not_a_string_stays_out_of_the_phase_totals(tmp_path):
    write(tmp_path / 'e', 'main', _started(1.0),
          {'kind': 'collected', 'nodeids': ['tests/kept.py::t'], 'complete': True, 'at': 2.0},
          _report('tests/odd.py::t', ['call'], 1.25, 3.0),
          _report('tests/odd.py::t', {'phase': 'call'}, 2.5, 4.0),
          _report('tests/odd.py::t', 'not-a-phase', 0.4, 5.0),
          _report('tests/kept.py::t', 'setup', 0.2, 6.0),
          _report('tests/kept.py::t', 'call', 0.5, 7.0),
          _report('tests/kept.py::t', 'teardown', 0.1, 8.0),
          {'kind': 'finish', 'exitstatus': 0})
    found = evidence.analyse(tmp_path / 'e', 0)
    assert found['complete'], found['causes']
    assert found['counts'] == {'passed': 1, 'failed': 0, 'error': 0, 'skipped': 0, 'xfailed': 0, 'xpassed': 0}
    timing = found['timing']
    assert timing['collection']['serial'] == {'seconds': 1.0, 'complete': True}
    assert timing['workers']['main'] == {'busy': 4.95, 'tests': 1, 'last': 7.0}
    assert timing['groups'] == {'tests/kept.py': 0.8, 'tests/odd.py': 4.15}
    kept = {'setup': {'seconds': 0.2, 'complete': True},
            'call': {'seconds': 0.5, 'complete': True},
            'teardown': {'seconds': 0.1, 'complete': True}}
    assert timing['phases']['suite'] == kept
    assert timing['phases']['files'] == {'tests/kept.py': kept}
    assert 'not-a-phase' not in json.dumps(timing)
