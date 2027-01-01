"""Claude Code 2.1.358's grouped restart check before input, on both measured orders in one whole history (generated
records only; nothing is launched, and every identity, text and time here is invented).

The release check stopped twice at its grouped check before the restart input, before any record comparison. Its saved
row structures hold one history, in two file orders of its last delivery. This rebuilds that history from the examples
the reader's tests already prove, in the order the saved structures give, in one record:

- the inbox watch armed; a busy turn in which the watch's completion and a human input, typed while busy, are both
  queued and absorbed together (the paired absorption of test_claude_paired_watch);
- the watch armed again, and its completion delivered on its own: an enqueue, a textless dequeue and the separate
  callback turn it carries (the standalone callback of test_claude_own_watch);
- the watch armed a third time, which stays armed;
- an Agent launched, and its finished notice carried either directly after the launch turn's end (the direct order) or
  across that turn's own answer and duration (the intervening order), then its callback turn (the two orders of
  test_claude_358_child_queue);
- a manual compaction.

Each order is read through the seat's own grouped predicate check (Collector.unread_state) on the probe's own binding
(Collector.probe_binding: every gate less the contract's exclusions and advisories, the held gates and bash-restart), at
every segment's end, cold and appended row by row. A real queued input appended after the history is the control: it
must read as queued. The surrounding wait's transport, inventory, launch and opening steps are not exercised here.
"""
from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from quarterdeck import trusted_files
from quarterdeck.harness import claude, claude_background as background
from quarterdeck.harness.claude_qualification_seat import Collector
from tests.contract import test_claude_own_watch as own
from tests.unit import test_claude_358_child_queue as child
from tests.unit import test_claude_paired_watch as pair

VERSION = '2.1.358'
ORDERS = child.ORDERS
BINDING = Collector.probe_binding(SimpleNamespace(candidate=SimpleNamespace(version=VERSION, sha256='a' * 64)))
SEAT = SimpleNamespace(probe_binding=lambda: BINDING)  # what unread_state reads of its seat: the probe's binding
FOLLOW_UP = 'Synthetic human follow-up.'
SEGMENTS = ('paired absorption', 'second watch armed', 'separate callback', 'third watch armed', 'finished child',
            'manual compaction')


def stamp(seconds):
    return own.stamp(seconds)


def moved(rows):
    """Rows the child-queue examples date from their own origin, dated the same seconds from this history's."""
    out = []
    for entry in rows:
        entry = dict(entry)
        if 'timestamp' in entry:
            entry['timestamp'] = (own.AT + (datetime.fromisoformat(entry['timestamp']) - child.AT)).isoformat()
        out.append(entry)
    return out


def completed(task, call, output):
    """A watch's completed notice, in the form test_claude_own_watch measures, for this watch's own identities."""
    return (f'<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>{call}</tool-use-id>\n'
            f'<output-file>{output}</output-file>\n<status>completed</status>\n'
            f'<summary>Background command "{own.DESC}" completed (exit code 0)</summary>\n</task-notification>')


def arm(t, name, parent):
    """One whole typed turn that arms the inbox watch again (test_claude_358_child_queue.watch_rows' form)."""
    call, task, output = f'toolu_Watch{name}', f'watch{name.lower()}', f'/synthetic/watch-{name.lower()}.output'
    handle = (f'Command running in background with ID: {task}. Output is being written to: {output}. '
              + background.BASH_ACK_GUIDANCE)
    prompt = f'prompt-{name.lower()}'
    rows = [
        child.typed(t, prompt, 'Arm the inbox watch again.', f'u-{name.lower()}-prompt', parent),
        child.row('assistant', t + 1, uuid=f'{name.lower()}-call', parentUuid=f'u-{name.lower()}-prompt',
                  message=child.message(f'{name.lower()}-call', 'tool_use', [
                      dict(type='tool_use', id=call, name='Bash', input=dict(
                          command='qd inbox --wait', description=own.DESC, run_in_background=True))])),
        child.row('user', t + 2, uuid=f'u-{name.lower()}-result', parentUuid=f'{name.lower()}-call',
                  sourceToolAssistantUUID=f'{name.lower()}-call', promptId=prompt, message=dict(role='user', content=[
                      dict(type='tool_result', tool_use_id=call, content=handle, is_error=False)]),
                  toolUseResult=dict(backgroundTaskId=task, stdout='', stderr='', interrupted=False, isImage=False,
                                     noOutputExpected=False)),
        child.answer(t + 2.5, f'u-{name.lower()}-answer', f'u-{name.lower()}-result'),
        child.duration(t + 3, f'u-{name.lower()}-end', f'u-{name.lower()}-answer'),
    ]
    return moved(rows), (call, task, output), f'u-{name.lower()}-end'


def callback(t, watch, parent):
    """The armed watch's completion delivered on its own, after its arming turn closed: the enqueue, the textless
    dequeue, the callback turn it carries (its row, its session context, its answer and its duration)
    (test_claude_own_watch.standalone_watch_callback's form)."""
    text = completed(watch[1], watch[0], watch[2])  # WATCH: (its call, its task, its output)
    return [
        own.queue('enqueue', t, content=text),
        own.queue('dequeue', t + 0.5),
        own.row('user', t + 0.6, VERSION, uuid='u-watch-callback', parentUuid=parent, promptSource='system',
                rowSource='recorded', turnOrigin='task_notification', promptId='prompt-watch-callback',
                turnPromptId='prompt-watch-callback', queueSkipAttachments=True,
                origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run-watch'),
                message=dict(role='user', content=text)),
        own.row('attachment', t + 0.65, VERSION, uuid='u-watch-context', parentUuid='u-watch-callback',
                session_id=own.SESSION, attachment=dict(type='session_context')),
        own.row('assistant', t + 1.5, VERSION, uuid='u-watch-callback-answer', parentUuid='u-watch-context',
                madeBy='model', message=dict(role='assistant', stop_reason='end_turn',
                                             content=[dict(type='text', text='Synthetic response.')])),
        own.row('system', t + 1.6, VERSION, subtype='turn_duration', uuid='u-watch-callback-end',
                parentUuid='u-watch-callback-answer', durationMs=1200),
    ]


def history(order):
    """(the segments of the whole history, each a list of root rows, in file order; the child's own record rows)."""
    paired = pair.paired(VERSION)  # 0 to 16: armed, then the busy turn's paired absorption, closed at 'first-end'
    second, watch, end = arm(17, 'Second', 'first-end')
    called = callback(21, watch, end)
    third, _, end = arm(24, 'Third', 'u-watch-callback-end')
    t0 = 30
    launched = moved(child.launch_rows(t0, end) + child.order_rows(order, t0, child.notice()))
    compacted = moved(child.compaction(t0 + 20, 'u-cb-dur'))
    children = moved(child.child_rows(t0 + (4 if order == 'direct' else 2.5)))
    return [paired, second, called, third, launched, compacted], children


def journal(path):
    """The seat's trusted launch evidence, honest to the record's release: one 2.1.358 launch of this record joined
    before its first row, as the service writes it (test_claude_358_child_queue.journal's form, on this origin)."""
    folder = path.parents[5] / 'trusted' / 'quill'
    folder.mkdir(parents=True, exist_ok=True)
    moment = stamp(-30)
    (folder / trusted_files.LAUNCH).write_text(json.dumps(dict(
        pane='%7', pid=4243, at=moment, pool='pool-elm', resume=own.SESSION,
        argv=['/synthetic/claude', '--resume', own.SESSION], version=VERSION, harness='claude')))
    (folder / trusted_files.RECORD).write_text(f'{path}\n')
    (folder / trusted_files.LAUNCHES).write_text(json.dumps(dict(
        record=str(path), at=moment, pool='pool-elm', harness='claude')) + '\n')


def recorded(folder, root, children):
    path = child.record_path(folder)
    child.write(path, root)
    child.write(path.with_suffix('') / 'subagents' / f'agent-{child.CHILD}.jsonl', children)
    journal(path)
    return path


def grouped(path):
    """The seat's own grouped check before input: its first failed predicate, in its own word, or None."""
    return Collector.unread_state(SEAT, ((path, None, own.SESSION, b''), {}))


def reading(path):
    """What the report names for one reading: the first failed predicate, every predicate, the holds, the queue."""
    state, turns = claude.read_bound(path, BINDING)
    return dict(first=grouped(path), predicates=child.predicates(state), holds=child.holds(state),
                queued=state.queued, pending=state.pending_tools,
                active=[tool.name for tool in state.active_tools]), state, turns


def table(rows):
    return '\n'.join(f'  {name}: first={read["first"]}, queue_error={read["predicates"]["queue_error"]}, '
                     f'holds={read["holds"]}, queued={read["queued"]}' for name, read in rows)


@pytest.mark.parametrize('order', ORDERS)
def test_the_grouped_check_before_input_reads_each_order_settled_at_every_segment(tmp_path, order):
    segments, children = history(order)
    root, seen = [], []
    for name, segment in zip(SEGMENTS, segments):
        root += segment
        read, _, _ = reading(recorded(tmp_path / name.replace(' ', '-'), root, children))
        seen.append((name, read))
    if any(read['first'] is not None for _, read in seen):
        pytest.fail(f'{order} order: a segment end is not settled\n' + table(seen), pytrace=False)
    final = seen[-1][1]
    assert final['predicates'] == child.CLEAR and final['holds'] == [] and final['queued'] == ()
    # The child ended once; only the third watch stays armed and pending.
    assert final['active'] == ['Bash'] and final['pending'] == ('Bash',)


@pytest.mark.parametrize('order', ORDERS)
def test_every_prefix_reads_alike_cold_and_appended(tmp_path, order):
    segments, children = history(order)
    root = [entry for segment in segments for entry in segment]
    grown = child.record_path(tmp_path / 'grown')
    child.write(grown.with_suffix('') / 'subagents' / f'agent-{child.CHILD}.jsonl', children)
    child.write(grown, [])
    journal(grown)
    for number, entry in enumerate(root, 1):
        child.write(grown, [entry], 'a')
        appended, state, turns = reading(grown)
        cold, cold_state, cold_turns = reading(recorded(tmp_path / f'cold-{number}', root[:number], children))
        assert appended == cold, number
        assert child.summary(state, turns) == child.summary(cold_state, cold_turns), number


@pytest.mark.parametrize('order', ORDERS)
def test_a_real_queued_input_after_the_history_is_the_control(tmp_path, order):
    segments, children = history(order)
    root = [entry for segment in segments for entry in segment]
    root.append(own.queue('enqueue', 60, content=FOLLOW_UP))
    read, state, _ = reading(recorded(tmp_path, root, children))
    assert read['first'] == 'queued' and read['queued'] == (FOLLOW_UP,), table([('control', read)])
    assert state.active_tools and read['active'] == ['Bash']
