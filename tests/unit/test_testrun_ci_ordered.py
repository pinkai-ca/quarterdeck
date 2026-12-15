"""The measurement-only ordered CI layout (--ci-ordered, arm B): the CI layout's command plus the shared queue's
distribution, marked experimental, and nothing else; the CI layout without it (arm A) is exactly as before."""
from pathlib import Path

import pytest

from tests.testrunner import cli, report, run, schedule
from tests.testrunner.layout import Refused

PYTHON, SCRATCH = Path('example-python'), Path('example-scratch')


def arm_a(workers, targets=('tests',)):
    return run.pytest_argv(PYTHON, SCRATCH, workers, list(targets), ci_layout=True)


def arm_b(workers, targets=('tests',)):
    return run.pytest_argv(PYTHON, SCRATCH, workers, list(targets), ci_layout=True, ci_ordered=True)


def test_the_option_is_off_by_default_and_parses_beside_the_ci_layout():
    assert cli.parser().parse_args(['run', '--ci-layout', '--whole']).ci_ordered is False
    args = cli.parser().parse_args(['run', '--ci-layout', '--whole', '--ci-ordered', '-n', '8'])
    assert (args.ci_layout, args.ci_ordered, args.lane, args.workers) == (True, True, 'whole', 8)


@pytest.mark.parametrize('argv', [['run', '--ci-ordered'], ['run', '--whole', '--ci-ordered'],
                                  ['run', '--ci-ordered', 'tests/unit/test_example.py']])
def test_without_the_ci_layout_it_is_refused_before_any_run(monkeypatch, capsys, argv):
    monkeypatch.setattr(run, 'Runner', lambda *a: pytest.fail('a run was started'))
    assert cli.main(argv, []) == 2
    assert 'refused: --ci-ordered' in (err := capsys.readouterr().err) and 'it requires --ci-layout' in err


@pytest.mark.parametrize('workers', [1, 2, 4, 8, 16])
@pytest.mark.parametrize('targets', [('tests',), ('tests/unit', 'tests/contract'), ('tests/unit/test_example.py::test_one',)])
def test_arm_b_is_arm_a_with_the_shared_queue_and_nothing_else(workers, targets):
    a, b = arm_a(workers, targets), arm_b(workers, targets)
    assert b == a[:-len(targets)] + schedule.ARGS + list(targets), 'the same command, the distribution added before the targets'
    assert b[:len(a) - len(targets)] == a[:-len(targets)]
    assert b.count('--maxschedchunk') == 1 and b[b.index('--maxschedchunk') + 1] == '1'
    assert b[b.index('--dist') + 1] == 'load' and b[b.index('-p', b.index('-n')) + 1] == 'qd_testrun_order'
    assert not any(str(item).startswith('--basetemp') for item in b), 'the CI layout keeps its own temp roots'
    assert 'no:cacheprovider' not in b, 'and its own cache behaviour'


@pytest.mark.parametrize('workers', [0, 1, 8])
def test_arm_a_is_unchanged_whatever_the_new_option(workers):
    expected = [PYTHON, '-m', 'pytest', '-q', '-rs', '-p', 'qd_testrun_evidence']
    if workers:
        expected += ['-n', str(workers)]
    assert arm_a(workers) == expected + ['tests']
    assert run.pytest_argv(PYTHON, SCRATCH, workers, ['tests'], ci_layout=True, ci_ordered=False) == arm_a(workers)


@pytest.mark.parametrize('ci_layout, workers', [(False, 8), (True, 0), (False, 0)])
def test_the_ordered_command_needs_the_ci_layout_and_workers(ci_layout, workers):
    with pytest.raises(Refused, match='ordered CI layout'):
        run.pytest_argv(PYTHON, SCRATCH, workers, ['tests'], ci_layout=ci_layout, ci_ordered=True)


@pytest.mark.parametrize('ci_layout, ci_ordered, expected', [(True, True, True), (True, False, False),
                                                            (False, True, False), (False, False, False)])
def test_a_runner_orders_only_under_the_ci_layout(ci_layout, ci_ordered, expected):
    args = cli.parser().parse_args(['run', '--whole'] + (['--ci-layout'] if ci_layout else [])
                                   + (['--ci-ordered'] if ci_ordered else []))
    assert run.Runner(args, []).ci_ordered is expected


BASE = {'run': 'synthetic', 'target': {'top': '/t', 'head': 'h', 'tree': 't'}, 'runner': {},
        'outcome': {'status': 'passed', 'wrapper_exit': 0}, 'mode': 'ci-layout'}


def test_the_report_marks_an_ordered_run_experimental_and_no_full_ci_invocation():
    ordered = dict(BASE, ci_full_invocation=False,
                   experimental={'ci_ordered': True, 'distribution': schedule.ARGS[2:], 'note': 'synthetic'})
    text = report.render(ordered, '', [])
    assert '**experimental, measurement only**' in text and '--dist load --maxschedchunk 1' in text
    assert 'full CI-layout invocation: False' in text


@pytest.mark.parametrize('full', [True, False])
def test_the_report_of_an_unordered_run_says_nothing_new(full):
    text = report.render(dict(BASE, ci_full_invocation=full), '', [])
    assert 'experimental' not in text and f'full CI-layout invocation: {full}' in text
