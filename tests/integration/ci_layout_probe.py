"""Ordinary real-checkout probe, selected explicitly by a focused ``run --ci-layout``.

The filename deliberately keeps this mode-specific probe out of ordinary/full collection. It verifies
the running checkout, not a copied fixture; the wrapper's retained result accounts for its final cleanup.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import shutil

import quarterdeck
from tests.testrunner import scratch as storage

ROOT = Path(__file__).resolve().parents[2]


def git(folder, *args, check=True):
    return subprocess.run(['git', '-C', str(folder), *args], check=check, capture_output=True, text=True)


def run_state():
    scratch = Path(os.environ['TESTRUN_EVIDENCE']).parent
    return scratch, json.loads((scratch / 'state.json').read_text())


def live_result():
    """The run's own result as it stands while pytest runs, in the results folder the tool recorded for this run
    (the session registry's parent, handed in TESTRUN_CI_SESSION_CONTEXT); results stay on disk, beside no scratch."""
    registry = Path(json.loads(os.environ['TESTRUN_CI_SESSION_CONTEXT'])['registry'])
    return json.loads((registry.parent / 'result.json').read_text())


def plain_temp():
    """The child's drive fallback: the run's own tmp, a sibling of the checkout, never inside it."""
    scratch, _ = run_state()
    return scratch / 'tmp' / storage.project_name(ROOT) / 't'


def test_real_checkout_identity_import_and_complete_history():
    scratch, state = run_state()
    result = live_result()
    assert result['run'] == state['run']
    assert ROOT == scratch / f"checkout-{state['run']}"
    assert (ROOT / '.git').is_dir() and not (ROOT / '.git').is_symlink()
    assert git(ROOT, 'rev-parse', '--path-format=absolute', '--git-common-dir').stdout.strip() == str(ROOT / '.git')
    assert not (ROOT / '.git/objects/info/alternates').exists()
    assert git(ROOT, 'rev-parse', 'HEAD').stdout.strip() == result['target']['head'] == state['head']
    assert git(ROOT, 'rev-parse', 'HEAD^{tree}').stdout.strip() == result['target']['tree']
    assert git(ROOT, 'rev-parse', '--is-shallow-repository').stdout.strip() == 'false'
    assert sorted(git(ROOT, 'rev-list', 'HEAD').stdout.splitlines()) == sorted(
        git(state['target'], 'rev-list', state['head']).stdout.splitlines())
    module = Path(quarterdeck.__file__).resolve()
    assert module.is_relative_to(ROOT / 'src')
    assert module.read_text() == git(ROOT, 'show', f'HEAD:{module.relative_to(ROOT)}').stdout
    assert Path(sys.prefix) == ROOT / '.venv'
    assert Path(shutil.which('python')) == ROOT / '.venv' / 'bin' / 'python'
    assert Path(shutil.which('qd')) == ROOT / '.venv' / 'bin' / 'qd'


def test_ordinary_temp_lies_outside_the_checkout_and_its_git(tmp_path):
    expected = plain_temp()
    # The session's TMPDIR is the plain folder (test_live_evidence...); each test's is its own tmp_path inside it.
    assert Path(os.environ['TMPDIR']) == Path(tempfile.gettempdir()) == tmp_path
    assert tmp_path.resolve().is_relative_to(expected)
    assert not tmp_path.resolve().is_relative_to(ROOT)
    nested = tmp_path / 'uninitialised-ship'
    nested.mkdir()
    (nested / 'ship.toml').write_text('# synthetic declaration\n')
    # A folder of a test no longer lies in the checkout's repository, as on the hosted runner's memory layout.
    found = git(nested, 'rev-parse', '--path-format=absolute', '--git-common-dir', check=False)
    assert found.returncode != 0 or found.stdout.strip() != str(ROOT / '.git')
    assert not (ROOT / '.testruns' / 't').exists()  # the old fallback inside the checkout is never made


def test_descendants_have_plain_environment_and_owned_workflow_identity(tmp_path):
    expected = tmp_path  # a child inherits its test's own temporary folder, inside the plain folder
    assert tmp_path.resolve().is_relative_to(plain_temp())
    code = ('import json, os, tempfile; '
            'f = tempfile.TemporaryFile(); '
            'print(json.dumps({"present": "TESTRUNS_RUN" in os.environ, '
            '"tmpdir": os.environ.get("TMPDIR"), "tempdir": tempfile.gettempdir()})); f.close()')
    child = subprocess.run([sys.executable, '-c', code], check=True, capture_output=True, text=True)
    assert json.loads(child.stdout) == {'present': False, 'tmpdir': str(expected), 'tempdir': str(expected)}
    assert 'TESTRUNS_RUN' not in os.environ
    assert git(ROOT, 'config', '--global', 'user.name').stdout.strip() == 'Quarterdeck CI'
    assert git(ROOT, 'config', '--global', 'user.email').stdout.strip() == 'ci@example.invalid'
    assert Path(os.environ['GIT_CONFIG_GLOBAL']).parent == Path(os.environ['HOME'])
    assert os.environ['PIP_CONFIG_FILE'] == '/dev/null'


def test_live_evidence_identifies_focused_mode_and_actual_session_layout():
    scratch, state = run_state()
    result = live_result()
    assert result['run'] == state['run'] and result['outcome']['status'] == 'running'
    assert result['mode'] == 'ci-layout'
    assert result['ci_full_invocation'] is False
    # While pytest runs the result records the runner's command; its file identity (matches_head) is written at
    # the run's end, where the report shows it.
    assert '--ci-layout' in result['runner']['argv']
    role = os.environ.get('PYTEST_XDIST_WORKER', 'main')
    events = [json.loads(line) for line in (scratch / 'evidence' / f'{role}.jsonl').read_text().splitlines()]
    layout = next(event['layout'] for event in events if event['kind'] == 'start')
    assert layout['cwd'] == str(ROOT)
    assert layout['TMPDIR'] == layout['tempdir'] == str(plain_temp())
    assert layout['testruns_run_present'] is False
