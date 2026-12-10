"""A hosted runner's long temp path, given as the run's socket anchor, still leaves every test socket within the limit.

GitHub's runner gives the suite a private anchor made by mktemp under its temp folder (.github/workflows: TMUX_TMPDIR,
`${RUNNER_TEMP}/qs.XXXXXXXX`, 35 bytes there). That anchor passes the suite's own check, but a short test folder made
beside the session's container there cannot anchor a nested run: its sockets come to 98 bytes, over the 95 that the
107-byte limit less the 12-byte margin allows, and every nested run was refused at setup. Short test folders then go
under the project's own fixed-length socket root instead; the allowance and the margin are unchanged. A generated
private folder of the same byte length stands in for the runner's.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from tests.testrunner import socket_paths, socket_roots
from tests.testrunner.layout import RUN_SOCKETS, Refused

ROOT = Path(__file__).resolve().parents[2]
HOSTED = '/home/runner/work/_temp/qs.XXXXXXXX'  # the runner's anchor form; only its byte length is used
FAILED_THERE = ('tests/integration/test_testrun_tmux_environment.py::test_pytest_cannot_query_inherited_parent_server'
                '[direct]', 'tests/unit/test_sandbox.py::test_no_folder_bound_back_is_the_home_or_contains_it')


@contextmanager
def hosted_length_anchor():
    """A private folder whose absolute path has the runner's anchor's byte length, removed afterwards."""
    with tempfile.TemporaryDirectory(prefix='qh-', dir='/tmp') as base:
        pad = len(os.fsencode(HOSTED)) - len(os.fsencode(base)) - 1
        anchor = Path(base) / ('q' * pad)
        anchor.mkdir(mode=0o700)
        assert len(os.fsencode(anchor)) == len(os.fsencode(HOSTED))
        yield anchor


def test_the_runners_anchor_passes_but_cannot_anchor_a_nested_run():
    with hosted_length_anchor() as anchor:
        socket_paths.check(anchor)  # the session's own anchor is accepted, as it was there
        assert not socket_paths.nested_fits(anchor)
        with pytest.raises(Refused, match='gives sockets of 98 bytes'):
            socket_paths.check(anchor / socket_paths.NESTED)
    assert (socket_paths.SOCKET_LIMIT, socket_paths.SOCKET_MARGIN) == (107, 12), 'the allowance is unchanged'


def test_the_projects_own_roots_leave_room_for_a_nested_run():
    project = socket_roots.path(Path('/synthetic/project'))
    for name in ('s', RUN_SOCKETS):
        assert socket_paths.nested_fits(project / name), name


def test_short_folders_fit_under_the_runners_anchor_through_a_nested_run(tmp_path):
    """The two tests the runner refused, run by pytest as the runner runs it, with the generated anchor inherited."""
    with hosted_length_anchor() as anchor:
        child = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'TMUX_PANE', 'PYTEST_ADDOPTS')}
        child.update(TMUX_TMPDIR=str(anchor), QD_TMUX_SOCKET=str(anchor / 'qd.sock'), OPENBLAS_NUM_THREADS='1')
        command = ['timeout', '--kill-after=5s', '150s', sys.executable, '-m', 'pytest', '-c', str(ROOT / 'pyproject.toml'),
                   '--basetemp=' + str(tmp_path / 'child-tmp'), '-q', *FAILED_THERE]
        result = subprocess.run(command, cwd=ROOT, env=child, capture_output=True, text=True, timeout=170)
        (tmp_path / 'child-output.txt').write_text(result.stdout + result.stderr)
        assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
        assert '2 passed' in result.stdout, result.stdout[-2000:]
        assert list(anchor.iterdir()) == [], 'the session left nothing under the inherited anchor'
