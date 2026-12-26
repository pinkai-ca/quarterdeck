"""Claude Code 2.1.358: a finished Agent notice that names its call, waiting in the private task queue (generated
records only; nothing is launched, and every identity, text and time here is invented).

The release check's grouped restart read 'queued' on its first poll. Its saved row structures hold two file orders of
the same delivery: the launch turn's end, an untimed data-flow-records row, then the enqueue, the textless dequeue 4 ms
later and the recorded carrier parented to that end (the direct order); and the enqueue, the dequeue 277 ms later,
then data-flow-records, the launch turn's own end_turn answer and its turn_duration (both dated before the dequeue) and
only then the carrier, parented to that duration (the intervening order, which the earlier structure census also
showed). Each is read here through the
bound reader on the probe's gate set (every gate, less the contract's exclusions and advisories, the held gates and
bash-restart), cold and appended row by row, before and after a manual compaction, with and without an armed inbox
watch.

This is the reading before the mend, as a passing characterization (PRE_MEND): the notice's form is read with its
version alone (linked_notice), so the private queue walk (queued_task_notice) leaves its enqueue to the ordinary
reader, whose textless dequeue makes it pending; the ledger never opens its slot (recorded_task_notice_text keeps its
2.1.331 default), the carrier is held as unmatched, and the child stays active. The fixture's own control, the
2.1.331 finished form with no call, settles the direct order and still holds the intervening one.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from quarterdeck import idle
from quarterdeck.harness import claude, claude_admission as forms, claude_background as background
from quarterdeck.harness import claude_eligibility as eligibility
from quarterdeck.harness import claude_qualification_evidence as evidence

VERSION = '2.1.358'
GATES = (set(eligibility.GATES) - set(forms.EXCLUSIONS) - set(forms.ADVISORY) - set(eligibility.HELD_GATES)
         - {'bash-restart'})  # the probe's own set (claude_qualification_seat.probe_binding)
BINDING = eligibility.Binding(VERSION, '0' * 64, GATES)
AT = datetime(2040, 1, 2, tzinfo=timezone.utc)
SESSION = 'synthetic-session-quill'
CALL, CHILD, OUTPUT = 'toolu_SynthAgent01', 'asynthchild01', '/synthetic/child.output'
WATCH_CALL, WATCH_TASK, WATCH_OUT = 'toolu_WatchQuill', 'synthwatch', '/synthetic/watch.output'
PROMPT = 'Reply QD-CHILD without tools.'
UNRESOLVED = 'task notification queue unresolved'
ORDERS = ('direct', 'intervening')


def stamp(seconds):
    return (AT + timedelta(seconds=seconds)).isoformat()


def row(kind, seconds, **fields):
    return dict(type=kind, timestamp=stamp(seconds), version=VERSION, isSidechain=False, sessionId=SESSION,
                **fields)


def queue(operation, seconds, **fields):
    return dict(type='queue-operation', operation=operation, timestamp=stamp(seconds), sessionId=SESSION, **fields)


def typed(seconds, prompt, text, uuid, parent=None):
    return row('user', seconds, uuid=uuid, parentUuid=parent, promptId=prompt, turnPromptId=prompt,
               turnOrigin='human', promptSource='typed', origin=dict(kind='human'),
               message=dict(role='user', content=text))


def answer(seconds, uuid, parent):
    return row('assistant', seconds, uuid=uuid, parentUuid=parent, message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic reply.')]))


def duration(seconds, uuid, parent, ms=1200):
    return row('system', seconds, subtype='turn_duration', uuid=uuid, parentUuid=parent, durationMs=ms)


def notice(call=CALL):
    """The finished Agent notice; with CALL, the form FINISHED_CALL_VERSIONS names (2.1.358 among them)."""
    header = f'<task-id>{CHILD}</task-id>\n'
    if call is not None:
        header += f'<tool-use-id>{call}</tool-use-id>\n'
    header += f'<output-file>{OUTPUT}</output-file>\n<status>completed</status>\n'
    body = (f'<summary>Agent "Reply child" finished</summary>\n<note>{background.FINISHED}</note>\n'
            '<result>QD-CHILD</result>\n<usage><subagent_tokens>8</subagent_tokens><tool_uses>0</tool_uses>'
            '<duration_ms>1000</duration_ms></usage>\n')
    return f'<task-notification>\n{header}{body}</task-notification>'


def carrier(seconds, parent, text):
    return row('user', seconds, uuid='u-carrier', parentUuid=parent, promptSource='system', rowSource='recorded',
               turnOrigin='task_notification', promptId='prompt-callback', turnPromptId='prompt-callback',
               queueSkipAttachments=True,
               origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run-child'),
               message=dict(role='user', content=text))


def launch_rows(t0, parent=None):
    return [
        typed(t0, 'prompt-launch', 'Start the child.', 'u-prompt', parent),
        row('assistant', t0 + 1, uuid='u-call', parentUuid='u-prompt', message=dict(
            role='assistant', stop_reason='tool_use', content=[dict(
                type='tool_use', id=CALL, name='Agent', input=dict(description='Reply child', prompt=PROMPT))])),
        row('user', t0 + 2, uuid='u-result', parentUuid='u-call', sourceToolAssistantUUID='u-call',
            promptId='prompt-launch', message=dict(role='user', content=[
                dict(type='tool_result', tool_use_id=CALL, content=[dict(type='text', text='Synthetic launch.')])]),
            toolUseResult=dict(isAsync=True, status='async_launched', agentId=CHILD, description='Reply child',
                               prompt=PROMPT, outputFile=OUTPUT, canReadOutputFile=True)),
    ]


def order_rows(order, t0, text):
    callback = [answer(t0 + 8, 'u-cb-answer', 'u-carrier'), duration(t0 + 8.1, 'u-cb-dur', 'u-cb-answer')]
    if order == 'direct':
        # end, its duration, untimed data-flow-records, enqueue, dequeue 4 ms later, the carrier on that duration
        return [answer(t0 + 3, 'u-answer', 'u-result'), duration(t0 + 3.1, 'u-dur', 'u-answer', 3100),
                data_flow(), queue('enqueue', t0 + 5, content=text), queue('dequeue', t0 + 5.004),
                carrier(t0 + 5.005, 'u-dur', text), *callback]
    # enqueue, dequeue 277 ms later, data-flow-records, the end and its duration dated before the dequeue, the carrier
    return [queue('enqueue', t0 + 3, content=text), queue('dequeue', t0 + 3.277), data_flow(),
            answer(t0 + 3.1, 'u-answer', 'u-result'), duration(t0 + 3.2, 'u-dur', 'u-answer', 3200),
            carrier(t0 + 3.282, 'u-dur', text), *callback]


def data_flow():
    """The untimed data-flow-records row both orders carry: its type, its v, its session and an empty records array."""
    return dict(type='data-flow-records', v=1, sessionId=SESSION, records=[])


def compaction(t0, parent):
    """A manual compaction after the callback turn: its boundary, its summary and the /compact command's rows."""
    return [
        row('system', t0, subtype='compact_boundary', content='Conversation compacted', level='info',
            parentUuid=None, logicalParentUuid=parent, uuid='u-boundary',
            compactMetadata=dict(trigger='manual', preTokens=1000)),
        row('user', t0 - 0.2, uuid='u-summary', parentUuid='u-boundary', isCompactSummary=True,
            message=dict(role='user', content='Synthetic summary.')),
        row('user', t0 + 0.1, uuid='u-caveat', parentUuid='u-summary', isMeta=True,
            message=dict(role='user', content='<local-command-caveat>Synthetic caveat.</local-command-caveat>')),
        row('user', t0 + 0.2, uuid='u-command', parentUuid='u-caveat',
            message=dict(role='user', content='<command-name>/compact</command-name>')),
        row('user', t0 + 0.3, uuid='u-stdout', parentUuid='u-command',
            message=dict(role='user', content='<local-command-stdout>Compacted.</local-command-stdout>')),
    ]


def watch_rows():
    handle = (f'Command running in background with ID: {WATCH_TASK}. Output is being written to: {WATCH_OUT}. '
              + background.BASH_ACK_GUIDANCE)
    return [
        typed(0, 'prompt-first', 'Arm the inbox watch.', 'u-watch-prompt'),
        row('assistant', 1, uuid='watch-call', parentUuid='u-watch-prompt', message=dict(
            role='assistant', stop_reason='tool_use', content=[dict(
                type='tool_use', id=WATCH_CALL, name='Bash',
                input=dict(command='qd inbox --wait', description='Wait for the inbox', run_in_background=True))])),
        row('user', 2, uuid='u-watch-result', parentUuid='watch-call', sourceToolAssistantUUID='watch-call',
            promptId='prompt-first', message=dict(role='user', content=[
                dict(type='tool_result', tool_use_id=WATCH_CALL, content=handle, is_error=False)]),
            toolUseResult=dict(backgroundTaskId=WATCH_TASK, stdout='', stderr='', interrupted=False, isImage=False,
                               noOutputExpected=False)),
        answer(2.5, 'u-watch-answer', 'u-watch-result'),
        duration(3, 'u-watch-dur', 'u-watch-answer'),
    ]


def child_rows(end_at):
    common = dict(version=VERSION, sessionId=SESSION, isSidechain=True, agentId=CHILD)
    return [dict(type='user', timestamp=stamp(end_at - 0.4), uuid='c-prompt', parentUuid=None,
                 message=dict(role='user', content=PROMPT), **common),
            dict(type='data-flow-records', v=1, sessionId=SESSION, agentId=CHILD, records=[]),
            dict(type='assistant', timestamp=stamp(end_at), uuid='c-answer', parentUuid='c-prompt',
                 message=dict(role='assistant', stop_reason='end_turn', content=[dict(type='text', text='QD-CHILD')]),
                 **common)]


def build(order, *, watch=False, compact=True, text=None):
    t0 = 10 if watch else 0
    text = notice() if text is None else text
    root = (watch_rows() if watch else []) + launch_rows(t0, 'u-watch-dur' if watch else None)
    root += order_rows(order, t0, text)
    if compact:
        root += compaction(t0 + 20, 'u-cb-dur')
    return root, child_rows(t0 + (4 if order == 'direct' else 2.5))


def record_path(folder):
    return folder / 'runtime/seats/quill/home/projects/workspace' / f'{SESSION}.jsonl'


def write(path, rows, mode='w'):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode) as stream:
        stream.writelines(json.dumps(entry) + '\n' for entry in rows)


def recorded(folder, root, child):
    path = record_path(folder)
    write(path, root)
    write(path.with_suffix('') / 'subagents' / f'agent-{CHILD}.jsonl', child)
    return path


def place(root, kind, **match):
    """The one-based ordinal of the one row of KIND (an operation, a subtype or a type) matching MATCH."""
    found = [number for number, entry in enumerate(root, 1)
             if (entry.get('operation') or entry.get('subtype') or entry['type']) == kind
             and all(entry.get(key) == value for key, value in match.items())]
    assert len(found) == 1
    return found[0]


def predicates(state):
    """unread_state's predicates, every one of them, in its own order (claude_qualification_seat.unread_state)."""
    return {'queued': state.queued != (), 'queue_error': state.queue_error, 'turn_open': state.turn_open,
            'failure': bool(state.failure), 'limit': bool(state.ended_at_limit),
            'error_hold': bool(getattr(state, 'error_hold', None)),
            'input_hold': bool(getattr(state, 'input_hold', None)),
            'unrecorded_hold': bool(getattr(state, 'unrecorded_hold', None))}


def first_failed(state):
    """unread_state's first failed predicate, in its words, or None."""
    read = predicates(state)
    failed = dict(read, queue_error=read['queue_error'] is not None, turn_open=read['turn_open'] is not False)
    return next((word for word, value in failed.items() if value), None)


# The reading before the mend, as measured on these records. The mend's order turns it into regression expectations.
PRE_MEND = dict(
    predicates={'queued': True, 'queue_error': UNRESOLVED, 'turn_open': False, 'failure': False, 'limit': False,
                'error_hold': False, 'input_hold': False, 'unrecorded_hold': False},
    first_failed='queued',
    holds=['task queue: recorded-carrier-unmatched'],
    skips={('queue-operation', UNRESOLVED): 1},
    idle='queue-unknown', idle_explicit='queue-pending',
)


def test_the_finished_form_with_its_call_is_read_only_with_its_version():
    text = notice()
    read = background.linked_notice(text, VERSION)
    assert (read.kind, read.task, read.call, read.output) == ('finished', CHILD, CALL, OUTPUT)
    assert VERSION in background.FINISHED_CALL_VERSIONS
    assert background.linked_notice(text) is None
    assert background.queued_task_notice(text) is None  # the private queue walk names no version
    assert background.queued_task_notice(notice(None)) is not None  # the fixture's control, the 2.1.331 form
    row_ = carrier(5, 'u-dur', text)
    assert background.recorded_task_notice_text(row_) is None  # the ledger's and carrier_turn's 2.1.331 default
    assert background.recorded_task_notice_text(row_, versions=(VERSION,)) == text
    found = background.linked_user_notice_shape(row_, version=VERSION)
    assert (found.kind, found.task, found.call, found.output) == ('finished', CHILD, CALL, OUTPUT)


@pytest.mark.parametrize('compact', [False, True], ids=['before-compaction', 'after-compaction'])
@pytest.mark.parametrize('watch', [False, True], ids=['no-watch', 'watch'])
@pytest.mark.parametrize('order', ORDERS)
def test_before_the_mend_the_notice_waits_as_a_pending_ordinary_slot(tmp_path, order, watch, compact):
    root, child = build(order, watch=watch, compact=compact)
    path = recorded(tmp_path, root, child)
    state, turns = claude.read_bound(path, BINDING)
    found = claude.inputs(path, BINDING)
    assert predicates(state) == PRE_MEND['predicates']
    assert first_failed(state) == PRE_MEND['first_failed']
    assert state.queued == (notice(),) and state.consumed == ()
    assert list(state.queue_holds) == list(found.queue_holds) == PRE_MEND['holds']
    assert {key: count for key, count in found.skip_counts.items() if count} == PRE_MEND['skips']
    assert idle.check(state).dimension == PRE_MEND['idle']
    assert idle.check(state, explicit=True).dimension == PRE_MEND['idle_explicit']
    # Accounting: the callback turn is not counted; the child stays active, beside the armed watch where there is one.
    assert state.pending_tools is None
    assert [tool.name for tool in state.active_tools] == (['Bash'] if watch else []) + ['Agent']
    assert len(turns) == sum(turn.timed for turn in turns) == (2 if watch else 1)
    assert [entry.kind for entry in found] == ['accepted'] * (2 if watch else 1)
    assert state.last_input_at.isoformat() == stamp(10 if watch else 0)


@pytest.mark.parametrize('compact', [False, True], ids=['before-compaction', 'after-compaction'])
@pytest.mark.parametrize('watch', [False, True], ids=['no-watch', 'watch'])
@pytest.mark.parametrize('order', ORDERS)
def test_before_the_mend_the_slot_is_dequeued_at_the_head_and_never_opened(tmp_path, order, watch, compact):
    root, child = build(order, watch=watch, compact=compact)
    path = recorded(tmp_path, root, child)
    reader = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING)  # the bound walk, with its ledgers
    enqueue, dequeue = place(root, 'enqueue'), place(root, 'dequeue')
    carried = place(root, 'user', uuid='u-carrier')
    ledger, tasks = reader.task_queue.ledger, reader.task_queue
    assert ledger.count == len(root)
    slots = [slot for group in ledger.by_text.values() for slot in group]
    assert len(slots) == 1 and ledger.unique(notice()) is slots[0]
    slot = slots[0]
    # The exact head, taken by the one textless dequeue, and never opened: its carrier is not read at 2.1.358.
    assert (slot.index, slot.exact, slot.position, slot.legacy, slot.moved_index) == (
        enqueue, True, 'dequeued', 'dequeued', dequeue)
    assert (slot.opened, slot.opener, slot.chain, slot.last, slot.crossed, slot.invalid) == (
        0, None, set(), None, False, False)
    assert slot.turn == (None if order == 'direct' else 'prompt-launch')
    assert not ledger.following and ledger.dequeued_slot(slot, dequeue)
    assert not ledger.dequeued_carrier(slot, 'u-carrier', None, dequeue)
    # The ordinary reader keeps the enqueue at its head, made pending by the textless dequeue, and opens no hold.
    assert [(item.text == notice(), item.phase, item.uncertain, item.known) for item in reader.queue_slots] == [
        (True, 'pending', False, False)]
    assert reader.queued == [notice()] and reader.hold is None and reader.queue_version == VERSION
    # The private queue: no pending notice, the carrier held as unmatched against the enqueue, raised at the carrier.
    assert tasks.pending is None and tasks.carrier_slot is None
    assert tasks.provisional == [] and tasks.owned_dequeues == []
    assert [(cause, held.index) for cause, held in tasks.holds] == [('recorded-carrier-unmatched', enqueue)]
    assert [(cause, held.index, ordinal) for cause, held, ordinal in tasks.raises] == [
        ('recorded-carrier-unmatched', enqueue, carried)]
    # The child ledger: the Agent is linked to its child and output, and its finish is never taken.
    agent = reader.children.agents[CALL]
    assert (agent.child, agent.output, agent.invalid, agent.finished_at) == (CHILD, OUTPUT, False, None)
    assert agent.compacted is compact


@pytest.mark.parametrize('order', ORDERS)
def test_before_the_mend_appended_reads_agree_with_the_cold_one_through_the_compaction(tmp_path, order):
    root, child = build(order)
    cold = recorded(tmp_path / 'cold', root, child)
    grown = record_path(tmp_path / 'grown')
    write(grown.with_suffix('') / 'subagents' / f'agent-{CHILD}.jsonl', child)
    write(grown, [])
    enqueue, carried = place(root, 'enqueue'), place(root, 'user', uuid='u-carrier')
    launch_end = place(root, 'turn_duration', uuid='u-dur')
    for number, entry in enumerate(root, 1):
        write(grown, [entry], 'a')
        state, _ = claude.read_bound(grown, BINDING)
        holds = list(claude.inputs(grown, BINDING).queue_holds)
        if number < enqueue:
            assert state.queued == () and state.queue_error is None and holds == []
        elif number < carried:  # queued from the enqueue on, with no hold and no error until the carrier
            assert state.queued == (notice(),) and state.queue_error is None and holds == []
            assert state.pending_tools == ('Agent',)
            assert first_failed(state) == 'queued'
        else:
            assert predicates(state) == PRE_MEND['predicates'] and holds == PRE_MEND['holds']
            assert state.pending_tools is None
        assert state.turn_open is (number < launch_end)
    state, turns = claude.read_bound(grown, BINDING)
    fresh, fresh_turns = claude.read_bound(cold, BINDING)
    assert predicates(state) == predicates(fresh) and state.queued == fresh.queued
    assert list(state.queue_holds) == list(fresh.queue_holds)
    assert [tool.name for tool in state.active_tools] == [tool.name for tool in fresh.active_tools]
    assert turns == fresh_turns


@pytest.mark.parametrize('order', ORDERS)
def test_the_fixtures_own_control_settles_the_direct_order_and_holds_the_intervening_one(tmp_path, order):
    """The 2.1.331 finished form, with no call, which the private queue walk does read: the direct order settles
    whole; the intervening order still holds at the intervening answer, so a version alone cannot settle it."""
    root, child = build(order, text=notice(None))
    state, turns = claude.read_bound(recorded(tmp_path, root, child), BINDING)
    if order == 'direct':
        assert predicates(state) == {**PRE_MEND['predicates'], 'queued': False, 'queue_error': None}
        # A settled reading is a plain State: it carries no queue_holds at all.
        assert state.pending_tools == () and state.active_tools == () and getattr(state, 'queue_holds', ()) == ()
        assert len(turns) == 2
    else:
        assert predicates(state) == {**PRE_MEND['predicates'], 'queued': False}
        assert first_failed(state) == 'queue_error'
        assert list(state.queue_holds) == ['task queue: intervening-turn, recorded-carrier-unmatched']
        assert state.pending_tools is None and len(turns) == 1


@pytest.mark.parametrize('order', ORDERS)
def test_the_independent_child_judgment_finds_the_notice_the_reader_holds(tmp_path, order):
    root, child = build(order)
    chain = [entry for entry in root if 'timestamp' in entry and entry.get('type') != 'queue-operation']
    data = {'child': {'name': f'agent-{CHILD}.jsonl', 'record': ''.join(json.dumps(entry) + '\n' for entry in child)},
            'session': SESSION}
    judge = evidence.Judge()
    judge.rows(root)
    assert evidence._child(chain, data, {'version': VERSION, 'at': stamp(-1)}, root, judge) is True
    state, _ = claude.read_bound(recorded(tmp_path, root, child), BINDING)
    assert [tool.name for tool in state.active_tools] == ['Agent'] and state.queued == (notice(),)
