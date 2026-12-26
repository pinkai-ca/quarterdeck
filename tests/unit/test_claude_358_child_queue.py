"""Claude Code 2.1.358: a finished Agent notice that names its call, carried through the private task queue (generated
records only; nothing is launched, and every identity, text and time here is invented).

The release check's grouped restart read 'queued' on its first poll. Its saved row structures hold two file orders of
the same delivery: the launch turn's end, an untimed data-flow-records row, then the enqueue, the textless dequeue 4 ms
later and the recorded carrier parented to that end (the direct order); and the enqueue, the dequeue 277 ms later,
then data-flow-records, the launch turn's own end_turn answer and its turn_duration (both dated before the dequeue) and
only then the carrier, parented to that duration (the intervening order, which the earlier structure census also
showed). Each is read here through the bound reader on the probe's gate set (every gate, less the contract's exclusions
and advisories, the held gates and bash-restart), cold and appended row by row, before and after a manual compaction,
with and without an armed inbox watch.

Before the mend these readings held the notice queued (characterized and run as such on f79681fa): the private queue
walk did not read the form, the ledger never opened its slot and the carrier was held as unmatched. Now the walk reads
it on that bound release alone (queued_finished_call), the ledger follows its carrier (finished_call_carrier), and the
notice settles only on the measured order, the exact head, the one textless dequeue, the one carrier the ledger opened
and a one-to-one Agent join from the root rows; it then holds as its own cause until the ledger proves its whole turn.
Every other shape stays held. The fixture's own control, the 2.1.331 finished form with no call, reads as before.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from quarterdeck import idle, trusted_files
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
FOLLOW_UP = 'Human follow-up.'
UNRESOLVED = 'task notification queue unresolved'
CONSUMPTION, OWNER = background.FINISHED_CHILD_CONSUMPTION, background.FINISHED_CHILD_OWNER
ORDERS = ('direct', 'intervening')
CLEAR = {'queued': False, 'queue_error': None, 'turn_open': False, 'failure': False, 'limit': False,
         'error_hold': False, 'input_hold': False, 'unrecorded_hold': False}
# Output tokens of each assistant step, so each turn's usage is its own steps' alone, counted once.
WRITTEN = {'watch-call': 1, 'u-watch-answer': 2, 'u-call': 3, 'u-answer': 5, 'u-cb-answer': 7}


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


def message(uuid, stop, content):
    return dict(role='assistant', id=f'msg-{uuid}', model='synthetic-model', stop_reason=stop, content=content,
                usage=dict(input_tokens=10, output_tokens=WRITTEN.get(uuid, 11)))


def answer(seconds, uuid, parent, stop='end_turn'):
    return row('assistant', seconds, uuid=uuid, parentUuid=parent,
               message=message(uuid, stop, [dict(type='text', text='Synthetic reply.')]))


def duration(seconds, uuid, parent, ms=1200):
    return row('system', seconds, subtype='turn_duration', uuid=uuid, parentUuid=parent, durationMs=ms)


def notice(call=CALL, *, task=CHILD, output=OUTPUT):
    """The finished Agent notice; with CALL, the form FINISHED_CALL_VERSIONS names (2.1.358 among them)."""
    header = f'<task-id>{task}</task-id>\n'
    if call is not None:
        header += f'<tool-use-id>{call}</tool-use-id>\n'
    header += f'<output-file>{output}</output-file>\n<status>completed</status>\n'
    body = (f'<summary>Agent "Reply child" finished</summary>\n<note>{background.FINISHED}</note>\n'
            '<result>QD-CHILD</result>\n<usage><subagent_tokens>8</subagent_tokens><tool_uses>0</tool_uses>'
            '<duration_ms>1000</duration_ms></usage>\n')
    return f'<task-notification>\n{header}{body}</task-notification>'


def carrier(seconds, parent, text, uuid='u-carrier', prompt='prompt-callback'):
    return row('user', seconds, uuid=uuid, parentUuid=parent, promptSource='system', rowSource='recorded',
               turnOrigin='task_notification', promptId=prompt, turnPromptId=prompt, queueSkipAttachments=True,
               origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run-child'),
               message=dict(role='user', content=text))


def agent_call(seconds, uuid='u-call', parent='u-prompt'):
    return row('assistant', seconds, uuid=uuid, parentUuid=parent, message=message(uuid, 'tool_use', [dict(
        type='tool_use', id=CALL, name='Agent', input=dict(description='Reply child', prompt=PROMPT))]))


def agent_result(seconds, uuid='u-result', parent='u-call'):
    return row('user', seconds, uuid=uuid, parentUuid=parent, sourceToolAssistantUUID=parent,
               promptId='prompt-launch', message=dict(role='user', content=[
                   dict(type='tool_result', tool_use_id=CALL, content=[dict(type='text', text='Synthetic launch.')])]),
               toolUseResult=dict(isAsync=True, status='async_launched', agentId=CHILD, description='Reply child',
                                  prompt=PROMPT, outputFile=OUTPUT, canReadOutputFile=True))


def launch_rows(t0, parent=None):
    return [typed(t0, 'prompt-launch', 'Start the child.', 'u-prompt', parent), agent_call(t0 + 1),
            agent_result(t0 + 2)]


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
    """A manual compaction: its boundary, its summary and the /compact command's rows."""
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
        row('assistant', 1, uuid='watch-call', parentUuid='u-watch-prompt', message=message('watch-call', 'tool_use', [
            dict(type='tool_use', id=WATCH_CALL, name='Bash',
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


def journal(path, version=VERSION, launches=(-30,)):
    """The seat's trusted launch evidence, honest to the record's release: its launches (seconds from AT) joined to
    this record, the newest in launch.json, with the record pointer and the launch journal, as the service writes them.
    By default one launch of VERSION before the record's first row."""
    folder = path.parents[5] / 'trusted' / 'quill'
    folder.mkdir(parents=True, exist_ok=True)
    moments = [(AT + timedelta(seconds=second)).isoformat() for second in launches]
    (folder / trusted_files.LAUNCH).write_text(json.dumps(dict(
        pane='%7', pid=4243, at=moments[-1], pool='pool-elm', resume=SESSION,
        argv=['/synthetic/claude', '--resume', SESSION], version=version, harness='claude')))
    (folder / trusted_files.RECORD).write_text(f'{path}\n')
    (folder / trusted_files.LAUNCHES).write_text(''.join(json.dumps(dict(
        record=str(path), at=moment, pool='pool-elm', harness='claude')) + '\n' for moment in moments))


def recorded(folder, root, child, *, launched=True):
    path = record_path(folder)
    write(path, root)
    write(path.with_suffix('') / 'subagents' / f'agent-{CHILD}.jsonl', child)
    if launched:
        journal(path)
    return path


# Every settlement resting on its own slot also needs its whole consumption inside one launch of the seat's journal
# (claude.py's expiry check). 2.1.358's settled finished child notices read that journal under their own bound scope
# (claude.child_launch_scope), so an honest 2.1.358 launch counts; any failure of it holds as this one line.
LAUNCH_HOLD = 'task queue: consumption-launch-unproved'


def assert_settled(state, *, watch=False):
    """The settled reading: nothing queued or held, every unread predicate clear, the child ended."""
    assert state.queued == state.consumed == ()
    assert [tool.name for tool in state.active_tools] == (['Bash'] if watch else [])
    assert predicates(state) == CLEAR and first_failed(state) is None and holds(state) == []
    assert state.pending_tools == (('Bash',) if watch else ())
    assert idle.check(state) is None if not watch else idle.check(state).dimension == 'tools-pending'


def assert_launch_held(path):
    """Settled in the queue's own walk, held only by the launch proof, in the state and the receipts alike."""
    state, _ = claude.read_bound(path, BINDING)
    assert predicates(state) == {**CLEAR, 'queue_error': UNRESOLVED} and state.queued == ()
    assert holds(state) == [LAUNCH_HOLD] and state.pending_tools is None and state.active_tools == ()
    found = claude.inputs(path, BINDING)
    assert list(found.queue_holds) == [LAUNCH_HOLD]
    assert found.skip_counts['queue-operation', UNRESOLVED] == 1


def place(root, kind, **match):
    """The one-based ordinal of the one row of KIND (an operation, a subtype or a type) matching MATCH."""
    found = [number for number, entry in enumerate(root, 1)
             if (entry.get('operation') or entry.get('subtype') or entry['type']) == kind
             and all(entry.get(key) == value for key, value in match.items())]
    assert len(found) == 1
    return found[0]


def at(root, uuid):
    return next(entry for entry in root if entry.get('uuid') == uuid)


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


def holds(state):
    return list(getattr(state, 'queue_holds', ()))


def summary(state, turns):
    """Everything a cold and an appended reading must agree on."""
    return (predicates(state), state.queued, state.consumed, holds(state), state.pending_tools,
            [tool.name for tool in state.active_tools], turns)


def test_the_queued_form_is_read_only_on_its_bound_release():
    text = notice()
    read = background.queued_finished_call(text, VERSION, BINDING)
    assert (read.kind, read.task, read.call, read.output) == ('finished', CHILD, CALL, OUTPUT)
    assert background.FINISHED_QUEUE_VERSIONS == frozenset({VERSION})
    assert background.queued_task_notice(text) is None  # the unbound walk is unchanged
    for version, binding in (('2.1.355', eligibility.Binding('2.1.355', '0' * 64, GATES)),
                             (VERSION, eligibility.Binding(VERSION, '0' * 64, GATES - {'child'})),
                             (VERSION, eligibility.Binding(VERSION, '0' * 64, GATES - {'watch'})),
                             (VERSION, eligibility.Binding('2.1.355', '0' * 64, GATES)),
                             (VERSION, eligibility.UNBOUND), ('2.1.331', BINDING)):
        assert background.queued_finished_call(text, version, binding) is None
    assert background.queued_finished_call(notice(None), VERSION, BINDING) is None  # no call: the 2.1.331 form
    row_ = carrier(5, 'u-dur', text)
    assert background.recorded_task_notice_text(row_) is None  # every other reader's 2.1.331 default stays
    assert background.finished_call_carrier(row_, BINDING) == text
    assert background.finished_call_carrier(row_, eligibility.Binding(VERSION, '0' * 64, GATES - {'child'})) is None
    assert background.finished_call_carrier(dict(row_, version='2.1.355'), BINDING) is None
    assert background.finished_call_carrier(dict(row_, rowSource='harness'), BINDING) is None


@pytest.mark.parametrize('compact', [False, True], ids=['before-compaction', 'after-compaction'])
@pytest.mark.parametrize('watch', [False, True], ids=['no-watch', 'watch'])
@pytest.mark.parametrize('order', ORDERS)
def test_the_notice_settles_once_in_both_orders(tmp_path, order, watch, compact):
    root, child = build(order, watch=watch, compact=compact)
    path = recorded(tmp_path, root, child)
    state, turns = claude.read_bound(path, BINDING)
    found = claude.inputs(path, BINDING)
    # The child ends once; only the armed watch stays active.
    assert_settled(state, watch=watch)
    assert list(found.queue_holds) == [] and not {key: count for key, count in found.skip_counts.items() if count}
    # Every turn accounted once, the callback's own included, each with its own steps' usage alone.
    expected = ([3] if watch else []) + [WRITTEN['u-call'] + WRITTEN['u-answer'], WRITTEN['u-cb-answer']]
    assert [turn.tokens.written for turn in turns] == expected
    assert all(turn.timed and turn.index >= 0 and turn.tokens.unmeasured == 0 for turn in turns)
    assert turns[-1].started.isoformat() == at(root, 'u-carrier')['timestamp']
    assert turns[-1].ended.isoformat() == at(root, 'u-cb-dur')['timestamp']
    assert [entry.kind for entry in found] == ['accepted'] * (2 if watch else 1)


@pytest.mark.parametrize('compact', [False, True], ids=['before-compaction', 'after-compaction'])
@pytest.mark.parametrize('watch', [False, True], ids=['no-watch', 'watch'])
@pytest.mark.parametrize('order', ORDERS)
def test_the_ledger_and_the_child_prove_each_join_from_the_rows(tmp_path, order, watch, compact):
    root, child = build(order, watch=watch, compact=compact)
    path = recorded(tmp_path, root, child)
    reader = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING)  # the bound walk, with its ledgers
    enqueue, dequeue = place(root, 'enqueue'), place(root, 'dequeue')
    ledger, tasks = reader.task_queue.ledger, reader.task_queue
    slot = ledger.unique(notice())
    assert slot is not None and [s for group in ledger.by_text.values() for s in group] == [slot]
    assert (slot.index, slot.exact, slot.position, slot.moved_index) == (enqueue, True, 'dequeued', dequeue)
    assert (slot.opened, slot.opener, slot.chain) == (1, 'u-carrier', {'u-carrier', 'u-cb-answer'})
    assert slot.last.isoformat() == at(root, 'u-cb-dur')['timestamp']
    assert not slot.crossed and not slot.invalid and ledger.proved(slot)
    # The ordinary reader never saw it: no queued slot, no hold.
    assert reader.queue_slots == [] and reader.queued == [] and reader.hold is None
    # Settled once, resting on its own slot, which the ledger proves; nothing held or raised.
    assert tasks.pending is None and tasks.holds == {} and tasks.raises == []
    assert tasks.provisional_owners == {(CONSUMPTION, slot): slot} and tasks.causes == set()
    assert set(tasks.child_settled) == {('call', CALL), ('child', CHILD), ('output', OUTPUT)}
    assert all([item.notice.task for item in items] == [CHILD] for items in tasks.child_settled.values())
    assert dict(tasks.child_notices) == {CHILD: 1}
    assert tasks.agent_calls[CALL] == 1 and tasks.agent_results[CALL] == 1
    assert tasks.end is None if compact else tasks.end[0] == 'u-cb-dur'
    assert tasks.agent_call_rows[CALL] == (datetime.fromisoformat(at(root, 'u-call')['timestamp']),
                                           place(root, 'assistant', uuid='u-call'), 'u-call')
    assert dict(tasks.agent_claims) == {CHILD: 1} and dict(tasks.agent_outputs) == {OUTPUT: 1}
    assert [launch[:2] for launch in tasks.agent_launches[CHILD]] == [(CALL, OUTPUT)]
    agent = reader.children.agents[CALL]
    assert (agent.child, agent.output, agent.invalid) == (CHILD, OUTPUT, False)
    assert agent.finished_at == slot.at and agent.compacted is compact


@pytest.mark.parametrize('watch', [False, True], ids=['no-watch', 'watch'])
@pytest.mark.parametrize('order', ORDERS)
def test_every_prefix_reads_alike_cold_and_appended(tmp_path, order, watch):
    root, child = build(order, watch=watch)
    grown = record_path(tmp_path / 'grown')
    write(grown.with_suffix('') / 'subagents' / f'agent-{CHILD}.jsonl', child)
    write(grown, [])
    journal(grown)
    enqueue, carried = place(root, 'enqueue'), place(root, 'user', uuid='u-carrier')
    end = place(root, 'turn_duration', uuid='u-cb-dur')
    for number, entry in enumerate(root, 1):
        write(grown, [entry], 'a')
        state, turns = claude.read_bound(grown, BINDING)
        cold = recorded(tmp_path / f'cold-{number}', root[:number], child)
        assert summary(state, turns) == summary(*claude.read_bound(cold, BINDING)), number
        if enqueue <= number < carried:  # private, pending until its carrier: never an ordinary queued item
            assert state.queued == () and state.queue_error == UNRESOLVED
        elif carried <= number < end:  # settled, held as its own cause while its turn runs
            assert state.queued == () and holds(state) == [f'task queue: {CONSUMPTION}']
            assert state.turn_open is True
        elif number >= end:
            assert_settled(state, watch=watch)


@pytest.mark.parametrize('order', ORDERS)
def test_a_partially_written_carrier_waits_and_then_settles(tmp_path, order):
    root, child = build(order, compact=False)
    carried = place(root, 'user', uuid='u-carrier')
    path = recorded(tmp_path, root[:carried - 1], child)
    with path.open('a') as stream:
        stream.write(json.dumps(root[carried - 1]))
    state, _ = claude.read_bound(path, BINDING)
    assert state.queue_error == UNRESOLVED and state.queued == ()
    with path.open('a') as stream:
        stream.write('\n' + ''.join(json.dumps(entry) + '\n' for entry in root[carried:]))
    state, _ = claude.read_bound(path, BINDING)
    assert_settled(state)


def variant(order, change):
    """The settled record with one measured equality broken, or one row added, removed or moved."""
    text = {'other-child': notice(task='asynthchild02'), 'other-output': notice(output='/synthetic/other.output'),
            'other-call': notice('toolu_SynthAgent02')}.get(change)
    root, child = build(order, compact=False, text=text)
    index = {entry.get('uuid'): number for number, entry in enumerate(root)}
    dequeue = next(number for number, entry in enumerate(root) if entry.get('operation') == 'dequeue')
    enqueue = next(number for number, entry in enumerate(root) if entry.get('operation') == 'enqueue')
    if change == 'stale-parent':
        root[index['u-carrier']]['parentUuid'] = 'u-answer'
    elif change == 'duplicate-result':
        root.insert(index['u-result'] + 1, agent_result(2.5, uuid='u-result-2'))
    elif change == 'duplicate-call':
        root.insert(index['u-result'] + 1, agent_call(2.5, uuid='u-call-2', parent='u-result'))
    elif change == 'competing-input':  # a real input queued behind the notice, before the dequeue
        follow = queue('enqueue', 0, content=FOLLOW_UP)
        moment = datetime.fromisoformat(root[enqueue]['timestamp']) + timedelta(milliseconds=1)
        follow['timestamp'] = moment.isoformat()
        root.insert(enqueue + 1, follow)
    elif change == 'malformed-claim':
        root[index['u-result']]['toolUseResult']['agentId'] = 123
    elif change == 'no-dequeue':
        del root[dequeue]
    elif change == 'extra-row':
        root.insert(index['u-carrier'], row('attachment', 3.281 if order == 'intervening' else 5.0045,
                                            uuid='u-extra', parentUuid='u-dur',
                                            attachment=dict(type='total_tokens_reminder')))
    elif change == 'extra-answer':
        root.insert(index['u-carrier'], answer(5.0045 if order == 'direct' else 3.281, 'u-extra', 'u-dur'))
    elif change == 'late-duration':
        root[index['u-dur']]['timestamp'] = stamp(3.28)
    elif change == 'wrong-role':
        root[index['u-answer']]['message']['stop_reason'] = 'tool_use'
    elif change == 'repeated-notice':
        text = notice()
        root += [queue('enqueue', 9, content=text), queue('dequeue', 9.004),
                 carrier(9.005, 'u-cb-dur', text, uuid='u-carrier-2', prompt='prompt-callback-2'),
                 answer(10, 'u-again-answer', 'u-carrier-2'), duration(10.1, 'u-again-dur', 'u-again-answer')]
    elif change == 'boundary-before-enqueue':
        root[enqueue:enqueue] = compaction(4.5, 'u-dur')[:2]
    elif change == 'other-session':
        root[index['u-carrier']]['sessionId'] = 'other-session'
    elif change == 'carrier-version':
        root[index['u-carrier']]['version'] = '2.1.355'
    elif change == 'malformed-carrier-version':
        root[index['u-carrier']]['version'] = ['2.1.358']
    elif change == 'crossed-source':  # the result's source names another row than its parent, the calling row
        root[index['u-result']]['sourceToolAssistantUUID'] = 'u-prompt'
    elif change == 'calling-role':
        root[index['u-call']]['message']['role'] = 'user'
    elif change == 'early-result':  # a result of the same call written before the call itself
        root.insert(0, row('user', -1, uuid='u-early', parentUuid=None, message=dict(role='user', content=[
            dict(type='tool_result', tool_use_id=CALL, content='Synthetic.')])))
    elif change == 'off-chain-tip':  # the answer parented on a row that is not on the turn's chain
        root.insert(enqueue, attachment(2.9, 'u-off', 'u-elsewhere'))
        root[index['u-answer'] + 1]['parentUuid'] = 'u-off'
    elif change == 'wrong-version-tip':
        off = attachment(2.9, 'u-off', 'u-result')
        off['version'] = '2.1.355'
        root.insert(enqueue, off)
        root[index['u-answer'] + 1]['parentUuid'] = 'u-off'
    elif change == 'unrelated-duration':  # a duration that closes no proved chain, then the carrier on it
        root.insert(index['u-dur'] + 1, duration(3.2, 'u-dur-2', 'u-elsewhere'))
        root[index['u-carrier'] + 1]['parentUuid'] = 'u-dur-2'
    elif change == 'row-after-end':
        root.insert(index['u-dur'] + 1, attachment(3.2, 'u-after', 'u-dur'))
    elif change == 'call-row-extra':  # the call's own row holds a further, non-block element
        root[index['u-call']]['message']['content'].append('not a block')
    return root, child


def attachment(seconds, uuid, parent):
    return row('attachment', seconds, uuid=uuid, parentUuid=parent, attachment=dict(type='total_tokens_reminder'))


# Each change, the orders it applies to, and whether the notice's own attribution cause must be among the holds.
HELD = [
    ('stale-parent', ORDERS, True), ('other-child', ORDERS, True), ('other-output', ORDERS, True),
    ('other-call', ORDERS, True), ('duplicate-result', ORDERS, None), ('duplicate-call', ORDERS, None),
    ('competing-input', ORDERS, None), ('no-dequeue', ORDERS, None), ('extra-row', ORDERS, None),
    ('extra-answer', ('direct',), None), ('late-duration', ('intervening',), True),
    ('wrong-role', ('intervening',), None), ('repeated-notice', ORDERS, None),
    ('boundary-before-enqueue', ('direct',), True), ('other-session', ORDERS, None),
    ('carrier-version', ORDERS, None), ('malformed-claim', ORDERS, True),
    ('malformed-carrier-version', ORDERS, None), ('crossed-source', ('direct',), True), ('calling-role', ORDERS, None),
    ('early-result', ORDERS, True), ('off-chain-tip', ('intervening',), None),
    ('wrong-version-tip', ('intervening',), None), ('unrelated-duration', ('direct',), True),
    ('row-after-end', ('direct',), True), ('call-row-extra', ORDERS, True),
]


@pytest.mark.parametrize('order', ORDERS)
def test_an_own_row_on_the_chain_before_the_answer_still_settles(tmp_path, order):
    root, child = build(order)
    index = {entry.get('uuid'): number for number, entry in enumerate(root)}
    root.insert(index['u-result'] + 1, attachment(2.5, 'u-on', 'u-result'))
    root[index['u-answer'] + 1]['parentUuid'] = 'u-on'
    state, _ = claude.read_bound(recorded(tmp_path, root, child), BINDING)
    assert_settled(state)


def test_a_crossed_result_source_in_the_intervening_order_holds_at_its_still_open_call(tmp_path):
    """The Agent result names another row as its source than its parent, the calling row. So the queue's call
    tracking (_note_calls) never closes that call, and the launching turn still has a call open when its last answer
    comes. _prior_answer refuses an answer while any call of the turn is open, so the answer is an intervening turn
    and the notice is held there, before any carrier or Agent join is read. That is the right hold: a turn whose call
    never returned has not finished, whatever answer follows it.

    Its carrier then comes with no notice pending, so it is held as unmatched. The ledger still follows that carrier
    on its own release (finished_call_carrier) and, at the callback's duration, proves the slot's whole consumption,
    which discharges both holds (a discharged hold's evidence is that consumption span). Their spans are not a
    settled finished child's: they keep the unbound launch scope, which refuses an honest 2.1.358 launch, so the one
    line left is consumption-launch-unproved. The notice is never settled and the queue stays unresolved."""
    root, child = variant('intervening', 'crossed-source')
    answer_at = place(root, 'assistant', uuid='u-answer')
    carried = place(root, 'user', uuid='u-carrier')
    path = recorded(tmp_path / 'before-answer', root[:answer_at - 1], child)
    before = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING).task_queue
    assert before.open_calls == {'u-call': {CALL}} and before.pending is not None and before.pending.child
    path = recorded(tmp_path / 'before-end', root[:place(root, 'turn_duration', uuid='u-cb-dur') - 1], child)
    open_ = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING).task_queue
    unproved = open_.ledger.unique(notice())
    assert not open_.ledger.proved(unproved) and {hold.cause for hold in open_.holds.values()} == {
        'intervening-turn', 'recorded-carrier-unmatched'} and not any(map(open_.discharged, open_.holds.values()))
    path = recorded(tmp_path, root, child)
    reader = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING)
    tasks = reader.task_queue
    slot = tasks.ledger.unique(notice())
    assert tasks.raises == [('intervening-turn', slot, answer_at), ('recorded-carrier-unmatched', slot, carried)]
    assert set(tasks.holds) == {('intervening-turn', slot), ('recorded-carrier-unmatched', slot)}
    assert tasks.ledger.proved(slot) and all(map(tasks.discharged, tasks.holds.values())) and tasks.causes == set()
    assert tasks.provisional_owners == {} and tasks.expiry_spans() == [tasks.ledger.consumption_span(slot)]
    state, _ = claude.read_bound(path, BINDING)
    assert predicates(state) == {**CLEAR, 'queue_error': UNRESOLVED} and state.queued == ()
    assert holds(state) == [LAUNCH_HOLD]


@pytest.mark.parametrize('order', ORDERS)
def test_without_the_seats_launch_journal_the_settled_notice_holds_on_the_launch_proof(tmp_path, order):
    """The launch rule, shown: the queue's own walk settles (no cause of its own), but with no trusted launch
    journal its consumption lies in no launch, so the reading holds as consumption-launch-unproved."""
    root, child = build(order)
    path = recorded(tmp_path, root, child, launched=False)
    tasks = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING).task_queue
    assert tasks.causes == set() and tasks.holds == {} and tasks.pending is None
    assert_launch_held(path)


@pytest.mark.parametrize('case', ['wrong-release', 'measured-release', 'early', 'crossed'])
@pytest.mark.parametrize('order', ORDERS)
def test_a_child_span_outside_one_bound_launch_holds_on_the_launch_proof(tmp_path, order, case):
    """Only a 2.1.358 launch joined before the enqueue, with no later launch before the callback's end, owns the
    consumption: a journal of another release (2.1.355, or 2.1.331, which the bound read's version set admits but the
    child scope's exact version refuses), a launch after the enqueue, or a second launch inside the span each holds."""
    root, child = build(order)
    path = recorded(tmp_path, root, child, launched=False)
    enqueued = datetime.fromisoformat(next(r for r in root if r.get('operation') == 'enqueue')['timestamp'])
    inside = (enqueued - AT).total_seconds() + 0.002  # after the enqueue, before the callback's end
    journal(path, **{'wrong-release': dict(version='2.1.355'), 'measured-release': dict(version='2.1.331'),
                     'early': dict(launches=(inside,)), 'crossed': dict(launches=(-30, inside))}[case])
    assert_launch_held(path)


@pytest.mark.parametrize('order', ORDERS)
def test_a_coincident_other_span_keeps_the_unbound_scope(tmp_path, order):
    """Mixed spans: another settlement resting on the very same slot is read under the unbound scope as ever, so on
    2.1.358 it holds even where the child's own span is proved under its bound scope."""
    root, child = build(order)
    path = recorded(tmp_path, root, child)
    reader = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING)
    assert_settled(reader.state())
    slot = reader.task_queue.ledger.unique(notice())
    others, children = reader.task_queue.expiry_parts()
    assert others == [] and len(children) == 1
    reader.task_queue.provisional_owners['removed-carrier-unproved', slot] = slot
    others, children = reader.task_queue.expiry_parts()
    assert others == children and len(others) == 1
    assert LAUNCH_HOLD in list(getattr(reader.state(), 'queue_holds', ()))


@pytest.mark.parametrize('order', ORDERS)
def test_every_span_expiry_spans_gives_beside_a_settled_child_keeps_the_unbound_scope(tmp_path, order, monkeypatch):
    """expiry_spans stays the authority for the unbound launch check: a further span it gives (here one the test adds,
    as the restart contract tests add theirs) is read under the unbound scope beside a settled child notice whose own
    span is proved under its bound scope, and holds there, in the state and the receipts alike."""
    root, child = build(order)
    path = recorded(tmp_path, root, child)
    original = background.TaskNoticeQueue.expiry_spans
    extra = background.ConsumptionSpan(AT + timedelta(seconds=1), AT + timedelta(seconds=2))
    monkeypatch.setattr(background.TaskNoticeQueue, 'expiry_spans', lambda self: [extra, *original(self)])
    reader = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING)
    slot = reader.task_queue.ledger.unique(notice())
    others, children = reader.task_queue.expiry_parts()
    assert others == [extra] and children == [reader.task_queue.ledger.consumption_span(slot)]
    assert_launch_held(path)


def test_the_child_scope_needs_two_agreeing_reads_under_the_exact_double_binding(tmp_path, monkeypatch):
    from quarterdeck.harness import claude_watch
    root, child = build('direct')
    path = recorded(tmp_path, root, child)
    scope = claude.child_launch_scope(path, BINDING)
    assert scope is not None and claude.monitor_launch_scope(path) is None  # the unbound scope refuses 2.1.358
    for binding in (eligibility.Binding(VERSION, '0' * 64, GATES - {'child'}),
                    eligibility.Binding(VERSION, '0' * 64, GATES - {'watch'}),
                    eligibility.Binding('2.1.355', '0' * 64, GATES), eligibility.UNBOUND):
        assert claude.child_launch_scope(path, binding) is None
    reads = iter([scope, (scope[0], [])])
    monkeypatch.setattr(claude_watch, 'joined_launches', lambda *args, **kwargs: next(reads))
    assert claude.child_launch_scope(path, BINDING) is None
    older = (dict(scope[0], version='2.1.331'), scope[1])  # two agreeing reads of a launch of another release
    monkeypatch.setattr(claude_watch, 'joined_launches', lambda *args, **kwargs: older)
    assert claude.child_launch_scope(path, BINDING) is None


@pytest.mark.parametrize('order, change, owner', [(order, change, owner) for change, orders, owner in HELD
                                                  for order in orders])
def test_any_other_shape_stays_held(tmp_path, order, change, owner):
    root, child = variant(order, change)
    path = recorded(tmp_path, root, child)
    state, turns = claude.read_bound(path, BINDING)
    assert first_failed(state) in ('queued', 'queue_error')
    assert state.queue_error is not None or state.queued != ()
    if owner:
        assert any(OWNER in line for line in holds(state))
    half = len(root) // 2  # appended: read once at the half, then the rest
    grown = recorded(tmp_path / 'grown', root[:half], child)
    claude.read_bound(grown, BINDING)
    write(grown, root[half:], 'a')
    assert summary(state, turns) == summary(*claude.read_bound(grown, BINDING))


def later(change):
    """Evidence written after the settled notice's turn and compaction that takes its one-to-one join away."""
    if change == 'result':
        return [agent_result(30, uuid='u-late')]
    if change == 'claim':
        return [row('user', 30, uuid='u-late', parentUuid='u-stdout', message=dict(role='user', content=[
            dict(type='tool_result', tool_use_id='toolu_SynthOther', content='Synthetic.')]),
            toolUseResult=dict(agentId=CHILD))]
    if change == 'call':
        return [typed(29, 'prompt-late', 'Again.', 'u-late-prompt'),
                agent_call(30, uuid='u-late', parent='u-late-prompt')]
    if change == 'result-block':  # one row answering the same call twice
        return [row('user', 30, uuid='u-late', parentUuid='u-stdout', message=dict(role='user', content=[
            dict(type='tool_result', tool_use_id=CALL, content='Synthetic.'),
            dict(type='tool_result', tool_use_id=CALL, content='Synthetic.')]))]
    return [queue('enqueue', 30, content=notice())]  # a second notice of the settled child


@pytest.mark.parametrize('change', ['result', 'claim', 'call', 'notice', 'result-block'])
@pytest.mark.parametrize('order', ORDERS)
def test_later_evidence_takes_a_settled_join_away_in_both_readings(tmp_path, order, change):
    root, child = build(order)
    path = recorded(tmp_path, root, child)
    settled, _ = claude.read_bound(path, BINDING)
    assert_settled(settled)
    write(path, later(change), 'a')
    state, turns = claude.read_bound(path, BINDING)
    assert state.queue_error is not None and any(OWNER in line for line in holds(state))
    cold = recorded(tmp_path / 'cold', root + later(change), child)
    assert summary(state, turns) == summary(*claude.read_bound(cold, BINDING))


@pytest.mark.parametrize('order', ORDERS)
def test_malformed_identities_neither_credit_nor_break_the_reading(tmp_path, order):
    root, child = build(order)
    root[3:3] = [row('user', 2.6, uuid='u-odd-result', parentUuid='u-result', message='not a message'),
                 row('user', 2.7, uuid='u-odd-claim', parentUuid='u-result', message=dict(role='user', content=[
                     dict(type='tool_result', tool_use_id=None, content='Synthetic.')]),
                     toolUseResult=dict(agentId=['not', 'an', 'id'])),
                 row('assistant', 2.8, uuid='u-odd-call', parentUuid='u-result', message=message(
                     'u-odd-call', 'tool_use', [dict(type='tool_use', id={'not': 'an id'}, name='Agent', input={})])),
                 *(row('user', 2.9, uuid=f'u-odd-{n}', parentUuid='u-result', message=dict(role='user', content=[
                     dict(type='tool_result', tool_use_id=odd, content='Synthetic.')]))
                   for n, odd in enumerate((['not', 'an', 'id'], {'not': 'an id'})))]
    path = recorded(tmp_path, root, child)
    reader = claude._Reader(path, claude._Reader.parse_snapshot(path), BINDING)
    tasks = reader.task_queue
    assert dict(tasks.agent_calls) == {CALL: 1} and dict(tasks.agent_claims) == {CHILD: 1}
    assert dict(tasks.agent_results) == {CALL: 1} and dict(tasks.agent_outputs) == {OUTPUT: 1}
    state, turns = claude.read_bound(path, BINDING)
    assert summary(state, turns) == summary(*claude.read_bound(recorded(tmp_path / 'cold', root, child), BINDING))


@pytest.mark.parametrize('odd', [['not', 'an', 'id'], {'not': 'an id'}, None, 7, ''], ids=repr)
def test_a_malformed_result_identifier_names_no_call(tmp_path, odd):
    """_note_agent itself, on a bound queue: a single result block whose id is not a native identifier is counted
    under no call and looked up under none, whether or not any Agent call exists, and its claim still counts."""
    queue_ = background.TaskNoticeQueue(background.BackgroundBash(record_path(tmp_path), BINDING))
    when_ = datetime.fromisoformat(stamp(1))
    result = row('user', 1, uuid='u-odd', parentUuid='u-call', sourceToolAssistantUUID='u-call', message=dict(
        role='user', content=[dict(type='tool_result', tool_use_id=odd, content='Synthetic.')]),
        toolUseResult=dict(isAsync=True, status='async_launched', agentId=CHILD, outputFile=OUTPUT))
    assert queue_._note_agent(result, when_) == [('child', CHILD)]
    queue_._note_agent(agent_call(0.5), datetime.fromisoformat(stamp(0.5)))
    assert queue_._note_agent(result, when_) == [('child', CHILD)]
    assert dict(queue_.agent_results) == {} and dict(queue_.agent_outputs) == {} and not queue_.agent_launches
    assert dict(queue_.agent_claims) == {CHILD: 2}


@pytest.mark.parametrize('order', ORDERS)
def test_an_independent_queue_error_after_the_settled_notice_stays_its_own(tmp_path, order):
    root, child = build(order)
    root.append(queue('popAll', 30, content='A draft never queued.'))
    state, _ = claude.read_bound(recorded(tmp_path, root, child), BINDING)
    assert state.queue_error is not None and not any(OWNER in line for line in holds(state))
    assert state.queued == () and state.active_tools == ()


@pytest.mark.parametrize('order', ORDERS)
def test_without_the_child_gate_the_notice_stays_held(tmp_path, order):
    root, child = build(order)
    state, _ = claude.read_bound(recorded(tmp_path, root, child), eligibility.Binding(VERSION, '0' * 64,
                                                                                     GATES - {'child'}))
    assert first_failed(state) in ('queued', 'queue_error')


@pytest.mark.parametrize('binding', [
    eligibility.Binding(VERSION, '0' * 64, GATES - {'watch'}),
    eligibility.Binding('2.1.355', '0' * 64, GATES),
], ids=['no-watch-gate', 'other-release'])
@pytest.mark.parametrize('order', ORDERS)
def test_characterisation_only_the_unchanged_base_without_the_watch_gate(tmp_path, order, binding):
    """A characterisation of the unchanged base reader, not approved behaviour. Without the watch gate on its
    release (a binding that lacks it, or one for another release), the private walk never reads 2.1.358 queue rows,
    nothing of this change engages, and the ordinary reader takes the notice by its text: every unread predicate is
    clear and nothing is queued, while the Agent is still read as active and the tools do not read rest. No 2.1.358
    admission yields such a binding; whether the base should hold here is a separate question."""
    root, child = build(order)
    state, _ = claude.read_bound(recorded(tmp_path, root, child), binding)
    assert predicates(state) == CLEAR and first_failed(state) is None and state.queued == ()
    assert 'Agent' in [tool.name for tool in state.active_tools] and state.pending_tools != ()


@pytest.mark.parametrize('order', ORDERS)
def test_real_input_after_the_settled_notice_stays_its_own(tmp_path, order):
    root, child = build(order)
    root.append(queue('enqueue', 40, content=FOLLOW_UP))
    state, _ = claude.read_bound(recorded(tmp_path, root, child), BINDING)
    assert state.queued == (FOLLOW_UP,) and first_failed(state) == 'queued' and state.active_tools == ()
    assert state.pending_tools == () and holds(state) == []


@pytest.mark.parametrize('order', ORDERS)
def test_the_fixtures_own_control_settles_the_direct_order_and_holds_the_intervening_one(tmp_path, order):
    """The 2.1.331 finished form, with no call, which the private queue walk does read: the direct order settles
    whole; the intervening order still holds at the intervening answer, so a version alone cannot settle it."""
    root, child = build(order, text=notice(None))
    state, turns = claude.read_bound(recorded(tmp_path, root, child), BINDING)
    if order == 'direct':
        assert predicates(state) == CLEAR
        # A settled reading is a plain State: it carries no queue_holds at all.
        assert state.pending_tools == () and state.active_tools == () and getattr(state, 'queue_holds', ()) == ()
        assert len(turns) == 2
    else:
        assert predicates(state) == {**CLEAR, 'queue_error': UNRESOLVED}
        assert first_failed(state) == 'queue_error'
        assert holds(state) == ['task queue: intervening-turn, recorded-carrier-unmatched']
        assert state.pending_tools is None and len(turns) == 1


@pytest.mark.parametrize('order', ORDERS)
def test_the_independent_child_judgment_and_the_reader_now_agree(tmp_path, order):
    root, child = build(order)
    chain = [entry for entry in root if 'timestamp' in entry and entry.get('type') != 'queue-operation']
    data = {'child': {'name': f'agent-{CHILD}.jsonl', 'record': ''.join(json.dumps(entry) + '\n' for entry in child)},
            'session': SESSION}
    judge = evidence.Judge()
    judge.rows(root)
    assert evidence._child(chain, data, {'version': VERSION, 'at': stamp(-1)}, root, judge) is True
    state, _ = claude.read_bound(recorded(tmp_path, root, child), BINDING)
    assert_settled(state)
