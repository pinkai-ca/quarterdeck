"""A diagnostic on a held stop sequence can never qualify it."""
from copy import deepcopy

import pytest

from .test_claude_qualification import explained, jsonl, measured_launch, own_watch, restart_record


def reason(rows):
    data = dict(launch=measured_launch(6.005, pid=102), session=own_watch.SESSION,
                before=measured_launch(-1), record=jsonl(rows))
    return explained('bash-restart', data)


def inventory():
    rows = restart_record()
    early = own_watch.tool(-2, own_watch.NEW, 'first', 'Read')
    other = own_watch.tool(-1, own_watch.NEW, 'next', 'Write')
    child = dict(own_watch.tool(-1, own_watch.NEW, 'child', 'Other'), isSidechain=True)
    rows[:0] = [early, other, child, dict(deepcopy(early), uuid='again')]
    tools = next(row for row in rows if row.get('type') == 'tools-used')
    tools['tools'] = ['Read', 'Write', 'Bash']
    return rows, tools


def test_the_inventory_diagnosis_never_changes_the_stop_rule():
    rows, tools = inventory()
    assert reason(rows) == (False, 'stop join tools-used inventory match')
    tools['tools'] = ['Bash']
    assert reason(rows) == (True, None)


@pytest.mark.parametrize('names', [['Write', 'Read', 'Bash'], ['Read', 'Bash'], ['Read', 'Write', 'Bash', 'Bash'],
                                   ['Read', 'Write', 'Other', 'Bash'], ['Read', 'Write'], []])
def test_mismatched_inventory(names):
    rows, tools = inventory()
    tools['tools'] = names
    assert reason(rows) == (False, 'stop join tools-used inventory mismatch')


@pytest.mark.parametrize('fault', ['side', 'name', 'array', 'shape', 'missing'])
def test_inventory_unavailable(fault):
    rows, tools = inventory()
    if fault == 'side':
        del rows[0]['isSidechain']
    elif fault == 'name':
        del rows[0]['message']['content'][0]['name']
    elif fault == 'array':
        tools['tools'] = 'unknown'
    elif fault == 'shape':
        tools['extra'] = True
    elif fault == 'missing':
        rows = rows[:rows.index(tools)]
    assert reason(rows) == (False, 'stop join tools-used inventory unavailable')
