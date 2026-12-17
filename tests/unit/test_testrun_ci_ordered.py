"""--ci-ordered is retired: the CI layout now hands out its tests from the shared queue by itself, as ci.yml does.
The option refuses with that reason before any run, and nothing of the measurement's experimental mark is left."""
import inspect
from pathlib import Path

import pytest

from tests.testrunner import cli, report, run, schedule

PYTHON, SCRATCH = Path('example-python'), Path('example-scratch')


@pytest.mark.parametrize('argv', [['run', '--ci-ordered'], ['run', '--ci-layout', '--ci-ordered'],
                                  ['run', '--ci-layout', '--whole', '--ci-ordered', '-n', '8'],
                                  ['run', '--whole', '--ci-ordered'],
                                  ['run', '--ci-layout', '--ci-ordered', 'tests/unit/test_example.py']])
def test_the_retired_option_refuses_with_its_reason_before_any_run(monkeypatch, capsys, argv):
    monkeypatch.setattr(run, 'Runner', lambda *a: pytest.fail('a run was started'))
    assert cli.main(argv, []) == 2
    err = capsys.readouterr().err
    assert 'refused: --ci-ordered is retired' in err and '--ci-layout now hands out its tests' in err


def test_the_retired_option_is_no_longer_offered_in_help():
    run_parser = next(action for action in cli.parser()._actions if action.dest == 'verb').choices['run']
    assert '--ci-ordered' not in run_parser.format_help()
    assert '--ci-layout' in run_parser.format_help()


def test_the_runner_and_its_command_have_no_ordered_switch():
    assert 'ci_ordered' not in inspect.signature(run.pytest_argv).parameters
    args = cli.parser().parse_args(['run', '--ci-layout', '--whole'])
    assert not hasattr(run.Runner(args, []), 'ci_ordered')
    source = inspect.getsource(run) + inspect.getsource(report)
    assert 'experimental' not in source and 'ci_ordered' not in source


@pytest.mark.parametrize('workers', [1, 2, 4, 8, 16])
def test_the_ci_layout_orders_by_itself_with_its_own_temp_roots_and_cache(workers):
    command = run.pytest_argv(PYTHON, SCRATCH, workers, ['tests'], ci_layout=True)
    assert command == [PYTHON, '-m', 'pytest', '-q', '-rs', '-p', 'qd_testrun_evidence', '-n', str(workers),
                       *schedule.ARGS, 'tests']
    assert not any(str(item).startswith('--basetemp') for item in command), 'the CI layout keeps its own temp roots'
    assert 'no:cacheprovider' not in command, 'and its own cache behaviour'


BASE = {'run': 'synthetic', 'target': {'top': '/t', 'head': 'h', 'tree': 't'}, 'runner': {},
        'outcome': {'status': 'passed', 'wrapper_exit': 0}, 'mode': 'ci-layout'}


@pytest.mark.parametrize('full', [True, False])
def test_the_report_of_a_ci_layout_run_states_its_full_invocation_and_nothing_experimental(full):
    text = report.render(dict(BASE, ci_full_invocation=full), '', [])
    assert 'experimental' not in text and f'full CI-layout invocation: {full}' in text
