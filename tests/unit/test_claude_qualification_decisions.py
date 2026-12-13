"""The release check's hook decisions (claude_qualification_hook.decide and note) and their screened record
(claude_qualification_shapes.tool_decisions). The hook admits exactly what it admitted before; each decision is kept by
the known tool name, allowed or refused, and a fixed code; trouble writing it changes no decision. Synthetic events."""
from __future__ import annotations

import importlib.util
import io
import itertools
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_qualification_hook as hook
from quarterdeck.harness import claude_qualification_shapes as shapes

BASE = '865ef7ba83b55729b2e1392f7fb04475406df9fc'  # the hook as it was before its decisions were kept
WATCH = '/synthetic/qd inbox --wait'
MARKERS = ('foreground', 'task', 'restart')


@pytest.fixture(scope='module')
def before(tmp_path_factory):
    folder = tmp_path_factory.mktemp('hook-before')
    source = subprocess.check_output(['git', 'show', f'{BASE}:src/quarterdeck/harness/claude_qualification_hook.py'],
                                     cwd=Path(__file__).parents[2])
    (folder / 'hook_before.py').write_bytes(source)
    spec = importlib.util.spec_from_file_location('hook_before', folder / 'hook_before.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def event(name, **arguments):
    return {'hook_event_name': 'PreToolUse', 'tool_name': name, 'tool_input': arguments}


EVENTS = [
    event('Bash', command=hook.FOREGROUND), event('Bash', command=hook.FOREGROUND, run_in_background=True),
    event('Bash', command=hook.BACKGROUND, run_in_background=True), event('Bash', command=hook.BACKGROUND),
    event('Bash', command=hook.WATCH, run_in_background=True), event('Bash', command=WATCH, run_in_background=True),
    event('Bash', command=hook.WATCH), event('Bash', command=hook.RESTART, run_in_background=True),
    event('Bash', command='synthetic other command', run_in_background=True),
    event('TaskStop', task_id='abc123'), event('TaskStop', task_id='not alnum!'),
    event('Agent', prompt='Reply QD-CHILD without tools.', run_in_background=True),
    event('Agent', prompt='Reply QD-CHILD without tools.', run_in_background='true'),
    event('Task', prompt='Reply QD-CHILD without tools.', run_in_background=True),
    event('Agent', prompt='Synthetic other prompt', run_in_background=True),
    event('Read', file_path='/synthetic'),
    {'hook_event_name': 'PostToolUse', 'tool_name': 'Bash', 'tool_input': {'command': hook.FOREGROUND}},
    {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': 'not an object'},
]


def workspace(tmp_path, markers):
    folder = tmp_path / '-'.join(markers or ('none',))
    folder.mkdir()
    for marker in markers:
        (folder / f'.qualification-{marker}').write_text('')
    return folder


@pytest.mark.parametrize('markers', [combo for size in range(4) for combo in itertools.combinations(MARKERS, size)])
def test_the_hook_admits_exactly_what_it_admitted_before_and_spends_the_same_claims(tmp_path, before, markers):
    (tmp_path / 'old').mkdir()
    (tmp_path / 'new').mkdir()
    old, new = workspace(tmp_path / 'old', markers), workspace(tmp_path / 'new', markers)
    # The child's own background forms changed by ruling (child_background, tested below); every other call is the same.
    same = [item for item in EVENTS if item['tool_name'] not in ('Agent', 'Task')
            or item['tool_input'].get('run_in_background') is True]
    for item in same * 2:  # twice: a claim spent once is refused the second time, in both
        assert hook.allowed(new, item, WATCH) == before.allowed(old, item, WATCH), item
        assert sorted(path.name for path in new.iterdir()) == sorted(path.name for path in old.iterdir())


@pytest.mark.parametrize('markers, item, expected', [
    (('foreground',), event('Bash', command=hook.FOREGROUND), (True, 'foreground')),
    ((), event('Bash', command=hook.FOREGROUND), (False, 'foreground-closed')),
    (('foreground',), event('Bash', command=hook.FOREGROUND, run_in_background=True), (False, 'foreground-mode')),
    (('task',), event('Bash', command=hook.BACKGROUND, run_in_background=True), (True, 'background')),
    (('task',), event('Bash', command=hook.BACKGROUND), (False, 'background-mode')),
    (('foreground',), event('Bash', command=hook.WATCH, run_in_background=True), (True, 'watch')),
    (('restart',), event('Bash', command=hook.RESTART, run_in_background=True), (True, 'restart')),
    (('task',), event('Bash', command='synthetic other command'), (False, 'bash-command')),
    (('task',), event('TaskStop', task_id='abc123'), (True, 'task-stop')),
    (('task',), event('TaskStop', task_id='not alnum!'), (False, 'task-stop-mode')),
    (('task',), event('Agent', prompt='Reply QD-CHILD without tools.', run_in_background=True), (True, 'child')),
    (('task',), event('Agent', prompt='Synthetic other prompt', run_in_background=True), (False, 'child-prompt')),
    ((), event('Agent', prompt='Reply QD-CHILD without tools.', run_in_background=True), (False, 'child-closed')),
    (('task',), event('Read', file_path='/synthetic'), (False, 'tool-not-admitted')),
    (('task',), {'hook_event_name': 'PostToolUse', 'tool_name': 'Bash', 'tool_input': {}}, (False, 'not-pre-tool-use')),
    (('task',), {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': []}, (False, 'arguments-not-object')),
])
def test_each_decision_names_its_fixed_code(tmp_path, markers, item, expected):
    folder = workspace(tmp_path, markers)
    assert hook.decide(folder, item, WATCH) == expected
    if expected[0]:
        spends = hook.WATCH_ARMS if expected[1] == 'watch' else 1  # the watch has its three arms, every other one
        for _ in range(spends - 1):
            assert hook.decide(folder, item, WATCH) == expected
        assert hook.decide(folder, item, WATCH)[1].endswith('-claimed'), 'a spent claim is refused by its own code'


@pytest.mark.parametrize('markers', [combo for size in range(4) for combo in itertools.combinations(MARKERS, size)])
def test_every_code_a_decision_names_is_in_its_fixed_list(tmp_path, markers):
    folder = workspace(tmp_path, markers)
    for item in EVENTS * 2:
        verdict, code = hook.decide(folder, item, WATCH)
        assert code in (hook.ALLOWED_CODES if verdict else hook.REFUSED_CODES), (item, code)


def run_main(monkeypatch, argv, raw):
    monkeypatch.setattr(sys, 'argv', ['hook', *argv])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(raw)))
    return hook.main()


def lines(folder):
    return [json.loads(line) for line in (folder / hook.DECISIONS).read_text().splitlines()]


def test_the_hook_keeps_each_decision_by_known_name_and_fixed_code_only(tmp_path, monkeypatch):
    folder = workspace(tmp_path, ('task',))
    private = event('private-tool-name', **{'private-argument': 'private value'})
    assert run_main(monkeypatch, [str(folder)], json.dumps(event('Bash', command=hook.BACKGROUND,
                                                                   run_in_background=True)).encode()) == 0
    assert run_main(monkeypatch, [str(folder)], json.dumps(private).encode()) == 2
    assert run_main(monkeypatch, [str(folder)], b'{not json') == 2
    assert lines(folder) == [{'tool': 'Bash', 'decision': 'allowed', 'code': 'background'},
                             {'tool': '<other>', 'decision': 'refused', 'code': 'tool-not-admitted'},
                             {'tool': '<other>', 'decision': 'refused', 'code': 'event-unreadable'}]
    raw = (folder / hook.DECISIONS).read_text()
    assert 'private' not in raw


def test_trouble_writing_a_decision_changes_no_decision(tmp_path, monkeypatch):
    folder = workspace(tmp_path, ('task',))
    (folder / hook.DECISIONS).mkdir()  # the name is taken by a folder: every write fails
    item = json.dumps(event('Bash', command=hook.BACKGROUND, run_in_background=True)).encode()
    assert run_main(monkeypatch, [str(folder)], item) == 0
    assert run_main(monkeypatch, [str(tmp_path / 'missing')], item) == 2  # no workspace: refused, as before


def test_the_hook_writes_no_more_than_its_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, 'DECISION_LIMIT', 3)
    folder = workspace(tmp_path, ())
    for _ in range(5):
        hook.note(folder, 'Bash', False, 'bash-command')
    assert len(lines(folder)) == 3


def test_the_record_shapes_screen_every_line_again():
    good = [{'tool': 'Agent', 'decision': 'refused', 'code': 'child-mode'},
            {'tool': 'Bash', 'decision': 'allowed', 'code': 'foreground'}]
    bad = [{'tool': 'private-tool-name', 'decision': 'refused', 'code': 'child-mode'},
           {'tool': 'Agent', 'decision': 'allowed', 'code': 'child-mode'},
           {'tool': 'Agent', 'decision': 'refused', 'code': 'private-code'},
           {'tool': 'Agent', 'decision': 'refused', 'code': 'child-mode', 'private-key': 1}]
    raw = b''.join(json.dumps(row).encode() + b'\n' for row in (*good, *bad)) + b'{cut'
    kept = shapes.tool_decisions(raw)
    assert kept['decisions'] == good and kept['unrecognized'] == 5 and kept['partial_last_line'] is True
    assert kept['by_decision'] == {'Agent refused child-mode': 1, 'Bash allowed foreground': 1}
    assert 'private' not in json.dumps(kept)
    assert shapes.tool_decisions(None) == {'status': 'absent'}
    assert shapes.tool_decisions('unreadable') == {'status': 'unreadable'}
    assert shapes.tool_decisions(b'')['count'] == 0 and shapes.tool_decisions(b'')['partial_last_line'] is False


def test_the_record_shapes_flag_the_hooks_bound(monkeypatch):
    monkeypatch.setattr(hook, 'DECISION_LIMIT', 2)
    raw = b''.join(json.dumps({'tool': 'Bash', 'decision': 'refused', 'code': 'bash-command'}).encode() + b'\n'
                   for _ in range(2))
    assert shapes.tool_decisions(raw)['bound_reached'] is True


def test_the_diagnostics_carry_the_decisions():
    assert shapes.diagnostics()['tool_decisions'] == {'status': 'absent'}
    assert shapes.diagnostics(decisions='unreadable')['tool_decisions'] == {'status': 'unreadable'}


CHILD = 'Reply QD-CHILD without tools.'


@pytest.mark.parametrize('form', ['omitted', True, 'true'])
def test_the_child_is_admitted_with_run_in_background_omitted_true_or_the_string_true(tmp_path, form):
    folder = workspace(tmp_path, ('task',))
    arguments = {'prompt': CHILD, 'description': 'd', 'subagent_type': 's'}
    if form != 'omitted':
        arguments['run_in_background'] = form
    assert hook.decide(folder, event('Agent', **arguments), WATCH) == (True, 'child')
    assert hook.decide(folder, event('Agent', **arguments), WATCH) == (False, 'child-claimed'), 'one child, as ever'


@pytest.mark.parametrize('form', ['True', False, 'false', None, 1, 'yes', ' true', 'TRUE'])
def test_a_near_form_of_the_childs_background_is_refused(tmp_path, form):
    folder = workspace(tmp_path, ('task',))
    assert hook.decide(folder, event('Agent', prompt=CHILD, run_in_background=form), WATCH) == (False, 'child-mode')
    assert not (folder / '.qualification-child').exists(), 'no claim spent on a refused form'


def test_the_childs_prompt_and_marker_stay_required(tmp_path):
    folder = workspace(tmp_path, ('task',))
    assert hook.decide(folder, event('Agent', prompt='Reply QD-CHILD.'), WATCH) == (False, 'child-prompt')
    (tmp_path / 'closed').mkdir()
    closed = workspace(tmp_path / 'closed', ())
    assert hook.decide(closed, event('Agent', prompt=CHILD), WATCH) == (False, 'child-closed')


def test_bash_keeps_its_own_boolean_rule(tmp_path):
    folder = workspace(tmp_path, ('task',))
    from quarterdeck.harness import claude_qualification_evidence as evidence
    assert hook.decide(folder, event('Bash', command=hook.BACKGROUND, run_in_background='true'), WATCH) == (
        False, 'background-mode')
    assert 'run_in_background true' in evidence.TASK.split('Then call Agent')[0], "Bash's probe still asks for it"
    assert 'run_in_background' not in evidence.TASK.split('Then call Agent')[1], 'the child is not asked for it'
