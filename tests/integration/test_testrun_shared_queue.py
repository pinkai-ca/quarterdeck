"""The shared queue in real runs of the tool, on generated tests: what it proves and what it refuses."""
import shutil
import sys
import subprocess

import pytest

from tests.integration.testrun_synthetic import ROOT, make, result, tool

QUEUE = ['-p', 'qd_testrun_order', '--dist', 'load', '--maxschedchunk', '1']
PASSING = {f'test_{name}.py': 'def test_one():\n    pass\n\ndef test_two():\n    pass\n' for name in 'acd'}


def test_a_failed_item_still_fails_a_run_of_the_shared_queue(tmp_path):
    project, worktree = make(tmp_path, {**PASSING, 'test_b.py': 'def test_fails():\n    assert False\n'})
    done = tool('run', '--target', str(worktree), '-n', '2', cwd=project)
    found = result(project)
    assert done.returncode == 1, done.stdout + done.stderr
    assert found['outcome']['status'] == 'failed' and found['evidence']['complete'] is True
    assert found['evidence']['counts']['failed'] == 1 and found['evidence']['counts']['passed'] == 7
    start = found['argv'].index('-n')
    assert found['argv'][start:start + 2 + len(QUEUE)] == ['-n', '2', *QUEUE]
    assert found['tools']['schedule']['catalogue']['blob'] in found['runner']['files'].values()
    assert set(found['evidence']['timing']['workers']) == {'gw0', 'gw1'}


def test_an_unstarted_item_leaves_the_evidence_incomplete_and_the_run_not_passing(tmp_path):
    stops = 'import pytest\n\ndef test_one():\n    pytest.exit("a generated stop", returncode=2)\n\ndef test_two():\n    pass\n'
    project, worktree = make(tmp_path, {**PASSING, 'test_b.py': stops})
    done = tool('run', '--target', str(worktree), '-n', '2', cwd=project)
    found = result(project)
    assert done.returncode != 0, done.stdout + done.stderr
    assert found['outcome']['status'] != 'passed' and found['evidence']['complete'] is False
    assert 'tests/test_b.py::test_two' in found['evidence']['missing']
    assert any(cause.endswith('expected item(s) never reached a terminal report')
               for cause in found['evidence']['causes'])


def test_a_worker_whose_collection_order_differs_aborts_the_run(tmp_path):
    reverses = ('import os\nimport pytest\n\n@pytest.hookimpl(hookwrapper=True)\n'
                'def pytest_collection_modifyitems(items):\n    yield\n'
                '    if os.environ.get("PYTEST_XDIST_WORKER") == "gw1":\n        items.reverse()\n')
    project, worktree = make(tmp_path, {**PASSING, 'conftest.py': reverses})
    done = tool('run', '--target', str(worktree), '-n', '2', cwd=project)
    found = result(project)
    assert done.returncode != 0, done.stdout + done.stderr
    assert found['outcome']['status'] != 'passed' and found['evidence']['complete'] is False
    assert found['evidence']['observed_at_least']['passed'] == 0  # xdist ran nothing
    assert 'Different tests were collected' in (worktree.parent.parent / '.testruns' / 'results' /
                                                found['run'] / 'failures' / '001.txt').read_text()


@pytest.mark.parametrize('groups', [
    '{"src/test_a.py": 1}', '{"tests/../test_a.py": 1}', '{"tests/test_a.py::test_one": 1}',
    '{"tests/test_a.py": NaN}', '{"tests/test_a.py": Infinity}', '{"tests/test_a.py": -1}',
], ids=['outside-tests', 'parent', 'node-separator', 'nan', 'infinite', 'negative'])
def test_a_malformed_catalogue_refuses_the_run_before_pytest(tmp_path, groups):
    project, worktree = make(tmp_path, PASSING)
    copy = tmp_path / 'tool'
    shutil.copytree(ROOT / 'tests' / 'testrunner', copy / 'testrunner', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(ROOT / 'tests' / 'testrun.py', copy / 'testrun.py')
    (copy / 'testrunner' / 'durations.json').write_text('{"format": 1, "workers": 2, "groups": %s}\n' % groups)
    done = subprocess.run([sys.executable, '-I', str(copy / 'testrun.py'), 'run', '--target', str(worktree), '-n', '2'],
                          cwd=project, capture_output=True, text=True, timeout=300)
    found = result(project)
    causes = found['evidence']['causes']
    assert done.returncode == 5 and found['outcome']['status'] == 'incomplete', done.stdout + done.stderr
    assert causes[0].startswith(f'setup refused: {copy / "testrunner" / "durations.json"}: ')
    assert 'the evidence plugin never started' in causes  # pytest never started
    assert found['evidence']['counts']['passed'] is None and 'schedule' not in found['tools']
