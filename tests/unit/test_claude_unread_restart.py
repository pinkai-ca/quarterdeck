"""Generated records and in-memory readings for an unread grouped stop."""
from types import SimpleNamespace

import pytest

from quarterdeck import headlines, idle, watch
from quarterdeck.harness import claude, claude_background, claude_eligibility
from tests.unit import test_claude_grouped_restart as grouped

VERSION = '2.1.358'
BINDING = claude_eligibility.Binding(VERSION, '0' * 64, {'watch', 'background-stop', 'root-turn'})
forms = grouped.forms


def rows(**options):
    return grouped.sequence(version=VERSION, watch=lambda: grouped.exact_origin(VERSION), **options)


def classify(items):
    return claude.unread_stop(list(enumerate(items, 1)), forms.SESSION, len(items))


def test_specific_stop_held_in_both_readings_without_a_join(tmp_path):
    items = rows()
    record = forms.record(tmp_path, items)
    found = claude.inputs(record, BINDING)
    state, turns = claude.read_bound(record, BINDING)
    assert claude.GROUPED_UNREAD in found.queue_holds
    assert found.skip_counts['queue-operation', 'task notification queue unresolved']
    assert not found.grouped
    assert state.queue_error == 'grouped restart unread'
    assert state.pending_tools is None and idle.check(state).dimension == 'queue-unknown'
    assert state.queued == tuple(row['content'] for row in items if row.get('operation') == 'enqueue')
    assert len(turns) == 1
    assert VERSION not in claude_background.GROUPED_RESTART_VERSIONS
    seat = SimpleNamespace(pane=lambda: SimpleNamespace(dead=False), join=lambda: SimpleNamespace(record=record),
                           harness=SimpleNamespace(state=lambda _: state, waiting_for_human=lambda _: False))
    assert watch.activity(seat).state == 'unknown'
    assert claude.GROUPED_UNREAD in watch.activity(seat).detail


def test_grouped_summary_and_other_queue_errors_remain_distinct():
    facts = watch.Facts('ok', 0, 0, 0, queue_unknown=[
        'a: queue unknown: grouped restart unread', 'b: queue unknown: unknown queue operation'])
    assert 'grouped restart unread' in headlines.status_line(facts)
    assert all(item in headlines.details(facts) for item in facts.queue_unknown)


def test_aggregate_labels_are_not_membership_or_neutrality(tmp_path):
    items = rows(routes=(True, True), between=[
        dict(type='tools-used', sessionId=forms.SESSION, tools=['Bash']),
        dict(type='derived-from', sessionId=forms.SESSION, v=1,
             sessions=[dict(type='claude_code_session', id='synthetic', via='branch')])])
    stop = classify(items)
    assert len(stop.kills) == 1 and stop.kills[0][1:3] == (forms.CALL, forms.TASK)
    assert all(classify(items[:i]) is None for i in range(len(items)))
    state, _ = claude.read_bound(forms.record(tmp_path, items), BINDING)
    assert claude.GROUPED_UNREAD in state.queue_error
    assert state.pending_tools is None
    assert not hasattr(state, '_unread_restart')  # ordinary bookkeeping still holds independently


@pytest.mark.parametrize('damage', ['other version', 'parent', 'session', 'duplicate', 'missing', 'extra',
                                    'unknown metadata', 'wrong carrier', 'broken header', 'early', 'gap'])
def test_incomplete_or_other_forms_get_no_grouped_identity(damage):
    items = rows()
    if damage == 'other version':
        items[-1]['version'] = '2.1.353'
    if damage == 'parent':
        items[-1]['parentUuid'] = 'different'
    if damage == 'session':
        items[-3]['sessionId'] = 'other'
    if damage == 'duplicate':
        items.insert(-4, items[-5])
    if damage == 'missing':
        items.pop(-4)
    if damage == 'extra':
        items.insert(-3, forms.queue('dequeue', 4.2))
    if damage == 'unknown metadata':
        items.insert(-3, grouped.route() | {'other': True})
    if damage == 'wrong carrier':
        items[-1]['message']['content'] += ' '
    if damage == 'broken header':
        items[-5]['content'] = 'unknown'
    if damage == 'early':
        items[-2]['timestamp'] = forms.stamp(1)
    if damage == 'gap':
        numbered = list(enumerate(items, 1))
        numbered[-1] = len(items) + 1, items[-1]
        assert claude.unread_stop(numbered, forms.SESSION, len(items)) is None
        return
    assert classify(items) is None


def test_extra_input_survives_as_an_independent_hold(tmp_path):
    items = rows() + [forms.queue('enqueue', 5, content='another input')]
    state, _ = claude.read_bound(forms.record(tmp_path, items), BINDING)
    assert 'another input' in state.queued and state.pending_tools is None
    assert not hasattr(state, '_unread_restart')


def test_sole_observation_keeps_doubt_and_needs_the_joined_launch(tmp_path):
    import json
    from quarterdeck import trusted_files
    from quarterdeck.seat import Launched

    record = forms.record(tmp_path, rows())
    folder = grouped.trusted(tmp_path, version=VERSION)
    filename = folder / trusted_files.LAUNCH
    saved = json.loads(filename.read_text()) | {'start': '4243'}
    filename.write_text(json.dumps(saved))
    harness = claude.ClaudeHarness(binder=lambda _: BINDING)
    state = harness.state(record)
    launch = Launched(**saved)
    assert harness.unread_restart(record, state, launch) == classify(rows())
    assert idle.check(state).dimension == 'queue-unknown'
    assert idle.check(state, explicit=True).dimension == 'queue-pending'
    assert harness.unread_restart(record, state, Launched(**(saved | {'start': '4244'}))) is None


def test_later_work_keeps_the_label_but_cannot_prove_a_sole_stop(tmp_path):
    items = rows() + [forms.typed(6, 'next', 'New turn') | {'version': VERSION}]
    state, _ = claude.read_bound(forms.record(tmp_path, items), BINDING)
    assert claude.GROUPED_UNREAD in state.queue_error
    assert not hasattr(state, '_unread_restart')
