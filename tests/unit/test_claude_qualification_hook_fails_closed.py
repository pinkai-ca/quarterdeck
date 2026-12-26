"""The release check's pre-tool hook refuses a call whenever it fails (claude_qualification_hook.main and pre_tool).

Claude Code blocks a pre-tool call only on exit 2; any other failing exit lets the call through. So every failure the
hook did not foresee, in reading the event, deciding, or noting the decision, refuses the call with exit 2, and the
refusal is noted under the fixed code 'hook-error' where the log can still be written. That line is best effort and
never a condition of exit 2: a failure inside note(), even KeyboardInterrupt or SystemExit raised there, cannot turn a
refusal into any other exit. Every decision that worked before is unchanged. The exceptions are injected; deep nesting
is kept only as a regression case, since on the hook's own interpreter a nesting within the 64 KiB bound parses and is
refused without this change. Synthetic events only.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_qualification_hook as hook
from quarterdeck.harness import claude_qualification_shapes as shapes

ADMITTED = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
            'tool_input': {'command': hook.BACKGROUND, 'run_in_background': True}}
INJECTED = [KeyError('synthetic'), RuntimeError('synthetic'), RecursionError('synthetic')]
BASE_EXCEPTIONS = [MemoryError(), KeyboardInterrupt(), SystemExit(0)]


def workspace(tmp_path):
    folder = tmp_path / 'workspace'
    folder.mkdir()
    (folder / '.qualification-task').touch()  # the task step: the background job is admitted, once
    return folder


def run_main(monkeypatch, argv, raw):
    monkeypatch.setattr(sys, 'argv', ['hook', *argv])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(raw)))
    return hook.main()


def lines(folder):
    path = folder / hook.DECISIONS
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_the_admitted_call_is_still_admitted(tmp_path, monkeypatch):
    folder = workspace(tmp_path)
    assert run_main(monkeypatch, [str(folder)], json.dumps(ADMITTED).encode()) == 0
    assert lines(folder) == [{'tool': 'Bash', 'decision': 'allowed', 'code': 'background'}]


@pytest.mark.parametrize('depth', [2000, 30000])
def test_regression_a_deeply_nested_event_is_refused_as_unreadable(tmp_path, monkeypatch, depth):
    folder = workspace(tmp_path)
    raw = b'[' * depth + b']' * depth if depth * 2 <= 64 * 1024 else b'[' * depth
    assert run_main(monkeypatch, [str(folder)], raw) == 2
    assert lines(folder) == [{'tool': '<other>', 'decision': 'refused', 'code': 'event-unreadable'}]


def test_regression_the_installed_hook_refuses_a_deeply_nested_event_as_its_own_process(tmp_path):
    """The hook file itself, run as Claude Code runs it: its exit status is 2, not a traceback's 1."""
    folder = workspace(tmp_path)
    done = subprocess.run([sys.executable, '-I', '-B', str(Path(hook.__file__)), str(folder)],
                          input=b'[' * (64 * 1024), capture_output=True, timeout=60, check=False)
    assert done.returncode == 2 and done.stderr == b''
    assert lines(folder) == [{'tool': '<other>', 'decision': 'refused', 'code': 'event-unreadable'}]


@pytest.mark.parametrize('error', INJECTED + BASE_EXCEPTIONS, ids=repr)
def test_an_exception_in_decide_refuses_the_call(tmp_path, monkeypatch, error):
    folder = workspace(tmp_path)

    def failing(*args):
        raise error

    monkeypatch.setattr(hook, 'decide', failing)
    assert run_main(monkeypatch, [str(folder)], json.dumps(ADMITTED).encode()) == 2
    code = 'event-unreadable' if isinstance(error, RecursionError) else 'hook-error'
    assert lines(folder) == [{'tool': 'Bash', 'decision': 'refused', 'code': code}]


def test_an_exception_reading_the_event_refuses_the_call(tmp_path, monkeypatch):
    folder = workspace(tmp_path)

    class Failing:
        def read(self, size):
            raise RuntimeError('synthetic')

    monkeypatch.setattr(sys, 'argv', ['hook', str(folder)])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=Failing()))
    assert hook.main() == 2
    assert lines(folder) == [{'tool': '<other>', 'decision': 'refused', 'code': 'hook-error'}]


@pytest.mark.parametrize('error', INJECTED + BASE_EXCEPTIONS, ids=repr)
def test_an_exception_in_note_refuses_an_admitted_call_and_notes_the_refusal(tmp_path, monkeypatch, error):
    folder = workspace(tmp_path)
    original, calls = hook.note, []

    def failing_once(*args):
        calls.append(args[1:])
        if len(calls) == 1:
            raise error
        return original(*args)

    monkeypatch.setattr(hook, 'note', failing_once)
    assert run_main(monkeypatch, [str(folder)], json.dumps(ADMITTED).encode()) == 2
    assert calls == [('Bash', True, 'background'), ('Bash', False, 'hook-error')]
    assert lines(folder) == [{'tool': 'Bash', 'decision': 'refused', 'code': 'hook-error'}]


@pytest.mark.parametrize('admitted', [True, False], ids=['admitted', 'refused'])
@pytest.mark.parametrize('error', INJECTED + BASE_EXCEPTIONS, ids=repr)
def test_a_note_that_always_fails_never_changes_the_exit_from_2(tmp_path, monkeypatch, error, admitted):
    """The refused line is best effort: whatever note() raises, every time, the call is refused with exit 2."""
    folder = workspace(tmp_path)

    def failing(*args):
        raise error

    monkeypatch.setattr(hook, 'note', failing)
    item = ADMITTED if admitted else dict(ADMITTED, tool_name='Read')
    assert run_main(monkeypatch, [str(folder)], json.dumps(item).encode()) == 2
    assert lines(folder) == []


def test_foreseen_trouble_writing_a_decision_still_changes_no_decision(tmp_path, monkeypatch):
    folder = workspace(tmp_path)
    (folder / hook.DECISIONS).mkdir()  # every write fails with an OSError, which note() itself absorbs, as before
    assert run_main(monkeypatch, [str(folder)], json.dumps(ADMITTED).encode()) == 0


def test_the_outer_guard_refuses_whatever_escapes(tmp_path, monkeypatch):
    def failing():
        raise RuntimeError('synthetic')

    monkeypatch.setattr(hook, 'pre_tool', failing)
    assert run_main(monkeypatch, [str(workspace(tmp_path))], json.dumps(ADMITTED).encode()) == 2


def test_the_new_code_is_a_fixed_refused_code_the_record_shapes_keep():
    assert hook.HOOK_ERROR == 'hook-error' and hook.HOOK_ERROR in hook.REFUSED_CODES
    assert not set(hook.ALLOWED_CODES) & set(hook.REFUSED_CODES)
    raw = (json.dumps({'tool': 'Bash', 'decision': 'refused', 'code': 'hook-error'}) + '\n').encode()
    kept = shapes.tool_decisions(raw)
    assert kept['count'] == 1 and kept['unrecognized'] == 0
