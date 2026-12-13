"""The queue stage's input absorbed into the running turn, as 2.1.331 writes it (measured 13 Dec 2026, 215 cases on
7 crew seats, structure only).

While the wrapped input's foreground Bash holds the turn, the queued input is enqueued, then removed with reason
absorbed_mid_turn and two distinct native ids. Its queued_command attachment (absorbed_input_attachment's exact
shape) follows the turn's tool result, parented to it, and is dated 1 to 30 ms before its own enqueue, so before its
parent. The check refused it on its parent's time, so root-turn, bash-timed and queue-settlement found no chain. The
bound is its own enqueue: at most 100 ms before it (30 ms measured, 70 ms stated margin), never after it.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification_evidence as native
from tests.unit.test_claude_qualification import (AT, CANDIDATE_VERSION, SESSION, end, fields, foreground_end,
                                                  foreground_start, jsonl, launch, old_rows, queue_row, response,
                                                  world, wrapped_root)

COMMAND, DELIVERY = 'synthetic-command-id', 'synthetic-delivery-id'
ENQUEUED = 13  # seconds after AT


def stamp(seconds):
    return (AT + timedelta(seconds=seconds)).isoformat()


def removal(seconds=13.5, **changes):
    row = dict(type='queue-operation', operation='remove', timestamp=stamp(seconds), sessionId=SESSION,
               content=native.QUEUE, reason='absorbed_mid_turn', commandUuid=COMMAND, deliveryId=DELIVERY)
    return row | changes


def attachment(lead_ms=4, parent='foreground-result', **changes):
    at = stamp(ENQUEUED - lead_ms / 1000)
    value = dict(type='queued_command', prompt=native.QUEUE, source_uuid=COMMAND, delivery_id=DELIVERY,
                 commandMode='prompt', humanTurn=True, origin={'kind': 'human'}, timestamp=at)
    row = dict(type='attachment', attachment=value, parentUuid=parent, uuid='absorbed-queue', timestamp=at,
               isSidechain=False, rendered=[{'content': 'synthetic'}], renderedRole='system', session_id=SESSION,
               sessionId=SESSION, userType='external', entrypoint='cli', cwd='/synthetic/workspace',
               version=CANDIDATE_VERSION, gitBranch='HEAD', dataFlowOn=True)
    return row | changes


def absorbed_rows(*, between=(), attached=None, removed=None):
    """The wrapped turn with the queued input absorbed: no separate queued turn follows."""
    return [wrapped_root(), foreground_start(), queue_row(ENQUEUED, 'enqueue', content=native.QUEUE),
            removed or removal(), foreground_end(), *between, attached or attachment(),
            response(15, 'wrapped-reply', 'absorbed-queue'), end(16, 'wrapped-end', 'wrapped-reply')]


def matches(world, name, rows):
    case = forms.BY_NAME[name]
    data = fields(world, case)
    data['record'] = jsonl(old_rows() + rows)
    seen = launch(world, False)
    return native.matches(case, forms.Artifact(seen['version'], seen['sha256']), forms.canonical(data))


@pytest.mark.parametrize('name', ['root-turn', 'queue-settlement', 'bash-timed'])
def test_the_measured_absorbed_queue_input_is_settled_in_its_running_turn(world, name):
    assert matches(world, name, absorbed_rows())


@pytest.mark.parametrize('lead', [1, 30, 100, 0])
def test_any_lead_up_to_the_bound_against_its_own_enqueue_passes(world, lead):
    assert matches(world, 'root-turn', absorbed_rows(attached=attachment(lead_ms=lead)))
    assert matches(world, 'queue-settlement', absorbed_rows(attached=attachment(lead_ms=lead)))


@pytest.mark.parametrize('change', [
    dict(attached=attachment(lead_ms=101)),                                          # past the bound
    dict(attached=attachment(lead_ms=-1)),                                           # after its enqueue
    dict(attached=attachment(uuid='absorbed queue')),                                # not a native id
    dict(attached=attachment(extra=1)),                                              # another key
    dict(attached=attachment(attachment=dict(attachment()['attachment'], commandMode='task-notification'))),
    dict(attached=attachment(attachment=dict(attachment()['attachment'], origin={'kind': 'task-notification'}))),
    dict(attached=attachment(attachment=dict(attachment()['attachment'], prompt='Synthetic other input'))),
    dict(attached=attachment(attachment=dict(attachment()['attachment'], source_uuid='other-command'))),
    dict(attached=attachment(attachment=dict(attachment()['attachment'], delivery_id='other-delivery'))),
    dict(attached=attachment(parent='foreground')),                                  # not the tool result
    dict(between=[response(14.5, 'between', 'foreground-result')]),                  # not immediately after it
    dict(removed=removal(reason='queued')),                                          # not a mid-turn removal
    dict(removed=removal(commandUuid=DELIVERY)),                                     # one id twice
    dict(removed=removal(seconds=12.5)),                                             # removed before its enqueue
])
def test_any_other_form_of_the_absorbed_input_is_refused(world, change):
    rows = absorbed_rows(**change)
    assert not matches(world, 'root-turn', rows)
    assert not matches(world, 'queue-settlement', rows)


@pytest.mark.parametrize('change', [
    dict(rendered=[{'content': 'synthetic'}, {'content': 'again'}]),   # another shape
    dict(userType='internal'),
    dict(attachment=dict(attachment(lead_ms=-2000)['attachment'], prompt='Synthetic other input')),
    dict(),                                                          # the exact shape, but dated after its enqueue
])
def test_an_attachment_dated_after_its_parent_settles_nothing_without_the_exact_typed_join(world, change):
    """Dated at or after its parent, the attachment needs no lead in the chain; settlement still asks the whole
    typed join of it: its shape, its prompt, its adjacency and its time against its own enqueue."""
    late = attachment(lead_ms=-2000) | change  # 15 s, after its parent's 14 s
    rows = absorbed_rows(attached=late)
    rows[-2] = response(15.5, 'wrapped-reply', 'absorbed-queue')
    rows[-1] = end(16, 'wrapped-end', 'wrapped-reply')
    assert not matches(world, 'queue-settlement', rows)


def test_a_late_attachment_not_adjacent_to_its_parent_settles_nothing(world):
    late = attachment(lead_ms=-2000)
    rows = absorbed_rows(attached=late)
    at = rows.index(late)
    rows.insert(at, dict(type='queue-operation', operation='enqueue', timestamp=stamp(14.5), sessionId=SESSION,
                         content='Synthetic other input'))  # between its parent and it: not immediately after
    rows[-2] = response(15.5, 'wrapped-reply', 'absorbed-queue')
    assert not matches(world, 'queue-settlement', rows)


def test_a_second_attachment_naming_its_ids_is_refused(world):
    rows = absorbed_rows()
    rows.insert(-2, attachment(uuid='absorbed-again', parent='absorbed-queue', lead_ms=2))
    assert not matches(world, 'queue-settlement', rows)


def test_another_typed_input_absorbed_the_same_way_is_not_the_queue_stages(world):
    other = 'Synthetic other input'
    rows = absorbed_rows(removed=removal(content=other),
                         attached=attachment(attachment=dict(attachment()['attachment'], prompt=other)))
    rows[2] = queue_row(ENQUEUED, 'enqueue', content=other)
    assert not matches(world, 'root-turn', rows)
    assert not matches(world, 'queue-settlement', rows)


def test_the_queue_settles_only_in_a_turn_that_ends(world):
    assert not matches(world, 'queue-settlement', absorbed_rows()[:-1])


@pytest.mark.parametrize('name', ['root-turn', 'queue-settlement', 'bash-timed'])
def test_the_separate_queued_turn_still_passes_as_before(world, name):
    case = forms.BY_NAME[name]
    seen = launch(world, False)
    assert native.matches(case, forms.Artifact(seen['version'], seen['sha256']), forms.canonical(fields(world, case)))
