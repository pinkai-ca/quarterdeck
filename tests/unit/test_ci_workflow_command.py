"""ci.yml's test command and the CI layout's pytest argv hold together: the same words, once the local executable
(argv[0]), the evidence plugin the layout adds (-p qd_testrun_evidence) and the targets it forwards are set aside, and
nothing else. Both hand out the tests from the shared queue, with the order plugin ci.yml installs first."""
from pathlib import Path
import shlex

import pytest

from tests.testrunner import cli, run, schedule

WORKFLOW = Path(__file__).resolve().parents[2] / '.github' / 'workflows' / 'ci.yml'
STEP = '- name: Unit, contract and integration tests'
INSTALL = 'python -I tests/testrun.py install-order'
PYTHON, SCRATCH = Path('/synthetic/checkout/.venv/bin/python'), Path('/synthetic/scratch')
EVIDENCE = ['-p', 'qd_testrun_evidence']


def step_lines(text: str) -> list[str]:
    """The test step's run block, line by line, stripped."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == STEP)
    run_at = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == 'run: |')
    indent = len(lines[run_at]) - len(lines[run_at].lstrip()) + 2
    body = []
    for line in lines[run_at + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        body.append(line.strip())
    return body


def workflow_command(text: str) -> list[str]:
    """ci.yml's one pytest command, from `-m pytest` on: what `python` is given."""
    commands = [shlex.split(line) for line in step_lines(text) if ' -m pytest' in line and not line.startswith('#')]
    assert len(commands) == 1, 'one pytest invocation in the test step'
    words = commands[0]
    return words[words.index('python') + 1:]


def local_command(argv: list, targets: list[str]) -> list[str]:
    """The CI layout's argv with only what is local set aside: its executable, its evidence plugin, its targets."""
    words = [str(word) for word in argv]
    assert words[-len(targets):] == targets, 'the targets are forwarded last, unchanged and in their order'
    words = words[1:-len(targets)]
    at = next(i for i in range(len(words) - 1) if words[i:i + 2] == EVIDENCE)
    return words[:at] + words[at + 2:]


def mismatch(text: str, argv: list, targets: list[str]) -> list[str]:
    """Empty when ci.yml and the CI layout run the same pytest command; otherwise both, for the failure."""
    workflow, local = workflow_command(text), local_command(argv, targets)
    return [] if workflow == local else [f'ci.yml: {workflow}', f'CI layout: {local}']


def ci_layout_argv(workers: int, targets: list[str]) -> list:
    return run.pytest_argv(PYTHON, SCRATCH, workers, list(targets), ci_layout=True)


def workflow_workers(text: str) -> int:
    words = workflow_command(text)
    return int(words[words.index('-n') + 1])


def test_the_ci_layout_runs_exactly_the_workflows_pytest_command():
    text = WORKFLOW.read_text()
    workers = workflow_workers(text)
    whole = run.selection(cli.parser().parse_args(['run', '--ci-layout', '--whole']), WORKFLOW.parents[2])
    assert workers == whole['workers'] == 8, 'ci.yml and the CI layout\'s whole run both take eight workers'
    assert mismatch(text, ci_layout_argv(workers, whole['targets']), whole['targets']) == []
    assert workflow_command(text) == ['-m', 'pytest', '-q', '-rs', '-n', '8', *schedule.ARGS]


@pytest.mark.parametrize('broken, why', [
    ('-n 8', 'the shared queue left out (the distribution before this change)'),
    ('-n 8 -p qd_testrun_order --dist load', 'no --maxschedchunk'),
    ('-n 8 -p qd_testrun_order --dist loadfile --maxschedchunk 1', 'another distribution'),
    ('-n 4 -p qd_testrun_order --dist load --maxschedchunk 1', 'other workers'),
    ('-n 8 --dist load --maxschedchunk 1', 'no order plugin'),
    ('-n 8 -p qd_testrun_order --dist load --maxschedchunk 2', 'another chunk'),
    ('-n 8 -p qd_testrun_order --dist load --maxschedchunk 1 -x', 'one more option'),
    ('--dist load --maxschedchunk 1 -n 8 -p qd_testrun_order', 'the same options in another order'),
])
def test_a_workflow_that_differs_from_the_ci_layout_is_caught(broken, why):
    text = WORKFLOW.read_text()
    real = '-n 8 -p qd_testrun_order --dist load --maxschedchunk 1'
    assert text.count(real) == 1
    changed = text.replace(real, broken)
    assert mismatch(changed, ci_layout_argv(8, ['tests']), ['tests']), why


@pytest.mark.parametrize('local, why', [
    (lambda argv: argv[:argv.index('-n') + 2] + argv[-1:], 'the CI layout without the shared queue'),
    (lambda argv: argv[:-1] + ['-p', 'no:cacheprovider', argv[-1]], 'one more local option'),
    (lambda argv: argv[:-1] + EVIDENCE + argv[-1:], 'the evidence plugin twice'),
    (lambda argv: argv[:-1] + ['--basetemp=/synthetic/b', argv[-1]], 'a forced basetemp'),
])
def test_a_ci_layout_that_differs_from_the_workflow_is_caught(local, why):
    argv = [str(word) for word in ci_layout_argv(8, ['tests'])]
    assert mismatch(WORKFLOW.read_text(), local(argv), ['tests']), why


def test_only_the_executable_the_evidence_plugin_and_the_targets_are_set_aside():
    argv = ci_layout_argv(8, ['tests'])
    assert argv[0] == PYTHON and argv[1:3] == ['-m', 'pytest']
    assert [str(word) for word in argv].count('qd_testrun_evidence') == 1
    assert local_command(argv, ['tests']) == ['-m', 'pytest', '-q', '-rs', '-n', '8', *schedule.ARGS]


@pytest.mark.parametrize('targets', [['tests'], ['tests/unit', 'tests/contract'],
                                     ['tests/unit/test_b.py', 'tests/unit/test_a.py::test_one', 'tests/contract'],
                                     ['tests/integration/test_z.py', 'tests/integration/test_a.py']])
@pytest.mark.parametrize('workers', [1, 2, 8])
def test_named_targets_keep_their_order_and_the_workers_their_count(targets, workers):
    original = list(targets)
    argv = [str(word) for word in ci_layout_argv(workers, targets)]
    assert argv[-len(original):] == original and targets == original
    assert argv[argv.index('-n') + 1] == str(workers)
    assert argv[argv.index('-n') + 2:-len(original)] == schedule.ARGS


def test_without_workers_the_ci_layout_runs_serially_with_no_distribution():
    assert ci_layout_argv(0, ['tests']) == [PYTHON, '-m', 'pytest', '-q', '-rs', *EVIDENCE, 'tests']


def test_the_step_installs_the_checkouts_own_plugin_into_its_venv_before_pytest():
    body = step_lines(WORKFLOW.read_text())
    commands = [line for line in body if line and not line.startswith('#')]
    activate = commands.index('. .venv/bin/activate')
    install = commands.index(INSTALL)
    pytest_at = next(i for i, line in enumerate(commands) if ' -m pytest ' in line)
    assert activate < install < pytest_at, 'activated, installed, then tested'
    assert install == activate + 1, 'installed before the socket anchor exists, so a refusal leaves nothing'
    text = WORKFLOW.read_text()
    assert text.count('install-order') == 1 and text.count('qd_testrun_order') == 1
    for fetch in ('curl', 'wget', 'durations.json', 'pip download', 'actions/cache'):
        assert fetch not in text, f'the catalogue comes from the checkout alone, not {fetch}'


def test_the_install_verb_parses_and_runs_the_shared_install(monkeypatch):
    assert cli.parser().parse_args(['install-order']).verb == 'install-order'
    called = []
    monkeypatch.setattr(schedule, 'install_here', lambda: called.append(True) or 0)
    assert cli.main(['install-order'], []) == 0 and called == [True]
