"""Generated records, Claude Code 2.1.331: the notice forms measured at a person's wall (a desk refused at its
subscription limit twice), read with the watch recogniser bound to the record's own place, each only in its exact
measured position, and every near form still held.

1. The session's metadata run within a failed Bash notice's callback ends in the bridge pointer, right after its latch.
2. That callback passes its deferred_tools_record, a silent_turn_reminder of exactly a type and a text, and the
   queued_command attachment on which the seat's own watch completion absorbed into it settles.
3. The seat's own watch completion, absorbed after the turn's one direct Bash foreground call, passes the ordered,
   untimed, versionless run and its exact pointer, then at once its own remove, each on the next physical line.
4. A turn whose work the provider's limit refusal ended, followed only by complete uuid-less queue rows, does not hide
   the tools from the seat's own watch completion delivered next.

Every watch here is armed with the ship's own absolute watch command, derived from the test's runtime exactly as
production derives it, in the production record layout (runtime/seats/<seat>/home/projects/<slug>/<session>.jsonl).
The forms the corrected reading did not witness (a Bash absorption through the run, a direct Write foreground, a
file-history delta beside it, an earlier turn's completion in a callback, an ordinary Bash nested in a callback, an
ordinary Bash delivered after a refusal) are read as before and held. Every row is invented."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest

from quarterdeck import service
from quarterdeck.harness import claude, claude_background, claude_record, json_record
from quarterdeck.seat_command import qd_command

from . import test_claude_2331_background as bash
from .test_claude_2331_background import AT, SESSION, queue, row
from .test_claude_spent_turn_move import walled  # noqa: F401 (the walled seat fixture)
from tests.unit.test_idle_second_witness import NOTHING, Case, case, text  # noqa: F401 (the case fixture)
from tests.unit.test_spent_only_walls import terminal_refusal_rows

MEASURED_FORMS = Path(__file__).parents[1] / 'fixtures/claude/2.1.331/notice-queued-input-ahead.jsonl'
# The session's metadata run as measured on 2.1.331, in its order (claude_background.METADATA_RUN), before its pointer.
RUN = ('last-prompt', 'custom-title', 'agent-name', 'mode', 'permission-mode', 'session-owner', 'atis-latch')
UNRESOLVED = 'task notification queue unresolved'
DESC = 'Wait for the inbox'


# -- the production layout and the ship's own watch command -------------------------------------------------------

def layout(tmp_path: Path) -> Path:
    return tmp_path / 'runtime/seats/quill/home/projects/workspace' / f'{SESSION}.jsonl'


def own_watch(tmp_path: Path) -> str:
    """The ship's absolute watch command, as ship_watch_commands derives it from the record's place."""
    return qd_command(tmp_path, 'inbox', '--wait')


def physical(entry) -> str:
    """An entry's physical line: a row as JSON, or a raw line (a blank, an unreadable line) written as it is."""
    return entry if isinstance(entry, str) else json.dumps(entry) + '\n'


def write(path: Path, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(physical(entry) for entry in rows))
    return path


def agree(path: Path, rows):
    """The record appended row by row and read at every step, then read cold: the reading and its receipts agree."""
    write(path, rows[:1])
    for entry in rows[1:]:
        with path.open('a') as stream:
            stream.write(physical(entry))
        claude.read(path)
        claude.inputs(path)
    warm, turns = claude.read(path)
    receipts = claude.inputs(path)
    json_record.release(path)
    cold, cold_turns = claude.read(path)
    cold_receipts = claude.inputs(path)
    assert replace(warm, last_write=cold.last_write) == cold and turns == cold_turns
    assert receipts == cold_receipts and receipts.skipped == cold_receipts.skipped
    return warm, receipts


# -- rows ---------------------------------------------------------------------------------------------------------

def stamp(second):
    return (AT + timedelta(seconds=second)).isoformat()


def bridge(**changes):
    return dict(dict(type='bridge-session', sessionId=SESSION, bridgeSessionId='synthetic-bridge', lastSequenceNum=0,
                     ownerAccountUuid='synthetic-account', ownerOrganizationUuid='synthetic-organization'), **changes)


def metadata_run():
    """The measured run of the session's metadata rows, untimed and versionless, without its pointer."""
    measured = {}
    for entry in map(json.loads, MEASURED_FORMS.read_text().splitlines()):
        measured.setdefault(entry['type'], entry)
    rows = [dict(measured[kind], sessionId=SESSION) for kind in RUN]
    assert all('timestamp' not in entry and 'version' not in entry and 'uuid' not in entry for entry in rows)
    return rows


def typed(second, prompt, uuid, parent=None):
    entry = bash.prompt(second)
    entry.update(uuid=uuid, promptSource='typed', turnOrigin='human', promptId=prompt, turnPromptId=prompt)
    if parent is not None:
        entry['parentUuid'] = parent
    return entry


def output(tag):
    return f'/synthetic/{tag}.output'


def background(second, tag, prompt, parent, *, command='sleep 120', description='Synthetic'):
    """An explicitly backgrounded Bash call and its plain acknowledgement, in turn PROMPT."""
    call, task = f'toolu_shell_{tag}', f'bshell{tag}'
    acknowledgement = (f'{claude_record.BACKGROUND_HEADER}{task}. Output is being written to: {output(tag)}. '
                       + claude_background.BASH_ACK_GUIDANCE)
    called = bash.tool(second, call, 'Bash', command=command, description=description, run_in_background=True)
    called.update(uuid=f'shell-{tag}-call', parentUuid=parent)
    acked = bash.result(second + .1, call, acknowledgement, backgroundTaskId=task, interrupted=False, isImage=False,
                        noOutputExpected=False, stdout='', stderr='')
    acked.update(uuid=f'shell-{tag}-ack', promptId=prompt, parentUuid=called['uuid'],
                 sourceToolAssistantUUID=called['uuid'], cwd='/synthetic/working')
    acked['message']['content'][0]['is_error'] = False
    return [called, acked]


def arm(second, tag, prompt, parent, command):
    """The seat's own watch, armed with COMMAND, as its own exact acknowledgement shows it."""
    return background(second, tag, prompt, parent, command=command, description=DESC)


def completed(tag, description='Synthetic'):
    return (f'<task-notification>\n<task-id>bshell{tag}</task-id>\n<tool-use-id>toolu_shell_{tag}</tool-use-id>\n'
            f'<output-file>{output(tag)}</output-file>\n<status>completed</status>\n'
            f'<summary>Background command "{description}" completed (exit code 0)</summary>\n</task-notification>')


def watch_done(tag):
    return completed(tag, DESC)


def failed(tag, code='3'):
    return completed(tag).replace('<status>completed', '<status>failed').replace(
        'completed (exit code 0)', f'failed with exit code {code}')


def answer(second, uuid, parent, words='Synthetic answer.'):
    return row('assistant', second, uuid=uuid, parentUuid=parent, message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text=words)]))


def end(second, uuid, parent):
    return bash.native_end(second, uuid, parent)


def model(second, uuid, parent, block, request='synthetic-request'):
    return row('assistant', second, uuid=uuid, parentUuid=parent, session_id=SESSION, madeBy='model',
               requestRef=request, message=dict(role='assistant', stop_reason='tool_use', content=[block]))


def foreground(second, uuid, parent, call, name='Bash', **arguments):
    arguments = arguments or (dict(command='sleep 5') if name == 'Bash' else
                              dict(file_path='/synthetic/written', content='synthetic'))
    return model(second, uuid, parent, dict(type='tool_use', id=call, name=name, input=arguments,
                                            caller=dict(type='direct')))


def answered(second, uuid, parent, call, prompt):
    entry = bash.result(second, call)
    entry.update(uuid=uuid, parentUuid=parent, sourceToolAssistantUUID=parent, session_id=SESSION, promptId=prompt)
    entry['message']['content'][0]['is_error'] = False
    return entry


def delivered(second, words, prompt, uuid, parent):
    """A notice enqueued, dequeued and written as its own root user row: it opens a notice turn."""
    enqueue, dequeue, carrier = bash.agent_notice(second)
    enqueue['content'] = carrier['message']['content'] = words
    carrier.update(uuid=uuid, parentUuid=parent, promptId=prompt, turnPromptId=prompt)
    return [enqueue, dequeue, carrier]


def removal(second, words, tag):
    return queue(second, 'remove', content=words, reason='absorbed_mid_turn', commandUuid=f'command-{tag}',
                 deliveryId=f'delivery-{tag}')


def absorbed(enqueued, words, tag, uuid, parent):
    """The queued_command attachment of a notice absorbed mid-turn, in its measured form and time."""
    return row('attachment', enqueued, uuid=uuid, parentUuid=parent, session_id=SESSION, renderedRole='system',
               userType='external', entrypoint='cli', cwd='/synthetic', gitBranch='main', dataFlowOn=True,
               rendered=[dict(content=words)], renderedInHumanTurn=[dict(content=words)],
               attachment=dict(type='queued_command', prompt=words, source_uuid=f'command-{tag}',
                               delivery_id=f'delivery-{tag}', commandMode='task-notification',
                               origin=dict(kind='task-notification', producer='session-task'), rowSource='recorded',
                               runId=f'run-{tag}', timestamp=stamp(enqueued)))


def attachment(second, kind, uuid, parent, **value):
    return row('attachment', second, uuid=uuid, parentUuid=parent, attachment=dict(type=kind, **value))


def refusal(second, uuid, parent, **changes):
    entry = terminal_refusal_rows(at=AT + timedelta(seconds=second), session=SESSION)[-1]
    entry.update(parentUuid=parent, uuid=uuid, version=bash.VERSION)
    entry.update(changes)
    return entry


def task_of(path, tag):
    return claude._Reader(path).background.tasks[f'toolu_shell_{tag}']


def settled(path, tag, terminal):
    found = task_of(path, tag)
    return found.terminal == terminal and found.phase == 'ended' and not found.invalid


def held(path, tag):
    found = task_of(path, tag)
    return found.terminal is None and found.phase != 'ended'


def is_watch(path, tag):
    found = task_of(path, tag)
    return found.watch is not None and found.inbox_watch_started is not None and found.bash_ack is None


# -- forms 1 and 2: a failed callback through the run, with the watch absorbed into it --------------------------

def callback(watch, *, near=None):
    """A typed turn arms the seat's own watch W and backgrounds B, and ends. B's failed notice opens its callback
    turn: a foreground Bash; the metadata run and its pointer; W's completion enqueued and removed first; the
    foreground's result; W's attachment on it; the turn's deferred_tools_record and silent_turn_reminder; an answer
    and the turn's end."""
    command = 'sleep 120' if near == 'ordinary-nested' else watch  # an ordinary call, acknowledged the same way
    rows = [typed(0, 'prompt-1', 'input-1'), *arm(1, 'w', 'prompt-1', 'input-1', command),
            *background(2, 'b', 'prompt-1', 'shell-w-ack'), answer(3, 'answer-1', 'shell-b-ack'),
            end(4, 'end-1', 'answer-1')]
    rows += delivered(10, failed('b'), 'prompt-b-cb', 'carrier-b', 'end-1')
    run = metadata_run() + [bridge()]
    if near == 'inexact-pointer':
        run[-1] = bridge(noHistoryBackfill=True)
    elif near == 'foreign-pointer':
        run[-1] = bridge(sessionId='synthetic-other-session')
    elif near == 'bare-pointer':
        run = [bridge()]
    elif near == 'pointer-out-of-place':
        run = run[:-3] + [run[-1]]
    elif near == 'lone-latch':  # the latch alone, then the pointer: no run before it
        run = [run[-2], run[-1]]
    elif near == 'missing-run-row':
        del run[1]
    elif near == 'out-of-order-run':
        run[2], run[3] = run[3], run[2]
    elif near == 'timed-run-row':
        run[2] = dict(run[2], timestamp=stamp(11.5))
    words = watch_done('w')
    late = absorbed(12, words, 'w', 'absorbed-w', 'fg-b-result')
    if near == 'unsettled-attachment':
        late['attachment']['delivery_id'] = 'delivery-other'
    deferred = attachment(14, 'deferred_tools_record', 'deferred-b', 'absorbed-w')
    reminder = attachment(14, 'silent_turn_reminder', 'reminder-b', 'deferred-b', text='Synthetic reminder.')
    if near == 'reminder-extra-key':
        reminder['attachment']['extra'] = True
    elif near == 'unlinked':
        deferred['parentUuid'] = 'synthetic-unrelated'
    elif near == 'other-session':
        reminder['sessionId'] = 'synthetic-other-session'
    elif near == 'other-context':  # root context the callback never measured
        reminder = attachment(14, 'date', 'reminder-b', 'deferred-b')
    rows += [foreground(11, 'fg-b', 'carrier-b', 'toolu_fg_b'), *run, queue(12, 'enqueue', content=words),
             removal(13, words, 'w'), answered(13.5, 'fg-b-result', 'fg-b', 'toolu_fg_b', 'prompt-b-cb'), late,
             deferred, reminder, answer(15, 'reply-b', 'reminder-b'), end(16, 'end-b-cb', 'reply-b')]
    return rows


@pytest.fixture
def journal(monkeypatch):
    """The record's own trusted launch history, as claude_watch reads it."""
    def use(*seconds):
        times = tuple(AT + timedelta(seconds=second) for second in seconds)
        monkeypatch.setattr('quarterdeck.harness.claude_watch.record_launch_times', lambda record: times)
    return use


def test_forms1_and_2_the_watch_nested_in_a_failed_callback_settles_both(tmp_path, journal):
    journal(-1)
    path = layout(tmp_path)
    rows = callback(own_watch(tmp_path))
    state, receipts = agree(path, rows)
    assert is_watch(path, 'w'), 'the ship\'s absolute watch command, at the record\'s own place'
    assert settled(path, 'w', 'completed') and settled(path, 'b', 'failed')
    assert state.queue_error is None and state.pending_tools == () and state.turn_open is False
    assert not receipts.skipped


@pytest.mark.parametrize('near', ['inexact-pointer', 'foreign-pointer', 'bare-pointer', 'pointer-out-of-place',
                                  'lone-latch', 'missing-run-row', 'out-of-order-run', 'timed-run-row',
                                  'reminder-extra-key', 'unsettled-attachment', 'unlinked', 'other-session',
                                  'other-context', 'ordinary-nested'])
def test_forms1_and_2_a_near_form_holds_the_failed_callback(tmp_path, journal, near):
    journal(-1)
    path = layout(tmp_path)
    state, _ = agree(path, callback(own_watch(tmp_path), near=near))
    assert held(path, 'b') and state.queue_error == UNRESOLVED
    assert 'task-callback-end-unproved' in {cause for cause, _ in claude._Reader(path).task_queue.holds}


def test_form1_a_monitors_callback_never_passes_the_pointer(tmp_path):
    """A standalone Monitor event's callback, the same native branch as a failed notice's: the run and its pointer in
    its turn keep the callback's end unproved, as before."""
    start, _, _ = bash.absorbed_bash_transcript()
    monitor = bash.tool(4, bash.MONITOR_CALL, 'Monitor', command='synthetic', timeout_ms=300000)
    monitor.update(uuid='synthetic-monitor-start', parentUuid=start[-1]['uuid'])
    acknowledgement = bash.result(4.5, bash.MONITOR_CALL, f'Monitor started: {bash.MONITOR_TASK}',
                                  persistent=False, timeoutMs=300000, taskId=bash.MONITOR_TASK)
    acknowledgement.update(uuid='synthetic-monitor-ack', parentUuid=monitor['uuid'],
                           sourceToolAssistantUUID=monitor['uuid'], promptId='synthetic-prompt')
    start.extend([monitor, acknowledgement, bash.native_end(5, 'synthetic-previous-end', acknowledgement['uuid'])])
    rows = bash.standalone_task_callback(bash.monitor_payload())
    rows[3:3] = metadata_run() + [bridge()]  # after the callback's own row, before its reply
    record = bash.fixture(tmp_path, start + rows)
    bash.assert_notice_readings_agree(tmp_path, record, start + rows)
    assert 'monitor-callback-end-unproved' in {cause for cause, _ in claude._Reader(record).task_queue.holds}


def test_forms1_and_2_at_a_place_outside_the_seat_layout_the_absolute_command_is_no_watch(tmp_path, journal):
    """Only the bare command is a watch away from the seat layout: the same rows read the call as ordinary Bash."""
    journal(-1)
    path = write(tmp_path / 'elsewhere' / f'{SESSION}.jsonl', callback(own_watch(tmp_path)))
    assert not is_watch(path, 'w') and held(path, 'b')


# -- form 3: the watch absorbed after its Bash foreground, through the run and its pointer ------------------------

DATA_FLOW = dict(type='data-flow-records', v=1, sessionId=SESSION, records=[])  # no reader hands it to the queue
UNREAD = '{"type": "last-prompt", \n'  # a complete line that is not JSON
GAPS_IN_RUN = {'data-flow-in-run': DATA_FLOW, 'blank-in-run': '\n', 'unread-in-run': UNREAD}
GAPS_BEFORE_REMOVE = {'data-flow-before-remove': DATA_FLOW, 'blank-before-remove': '\n',
                      'unread-before-remove': UNREAD}


def absorbed_watch(watch, *, near=None):
    """A typed turn arms the seat's own watch W and backgrounds X, and ends. X's completion, delivered, opens a notice
    turn; in it W's completion is enqueued, then the turn's thinking, its one direct Bash foreground call, the run and
    its pointer, W's remove, the foreground's result and W's attachment; an answer and the turn's end."""
    rows = [typed(0, 'prompt-1', 'input-1'), *arm(1, 'w', 'prompt-1', 'input-1', watch),
            *background(2, 'x', 'prompt-1', 'shell-w-ack'), answer(3, 'answer-1', 'shell-x-ack'),
            end(4, 'end-1', 'answer-1')]
    rows += delivered(10, completed('x'), 'prompt-x', 'carrier-x', 'end-1')
    words = watch_done('w')
    thinking = model(12.5, 'thinking-w', 'carrier-x', dict(type='thinking', thinking=''))
    call = foreground(12.6, 'fg-w', 'thinking-w', 'toolu_fg_w', *(('Write',) if near == 'other-foreground' else ()))
    if near == 'no-direct-caller':
        del call['message']['content'][0]['caller']
    run = metadata_run()
    if near == 'partial-prefix':
        del run[1]
    elif near == 'wrong-order':
        run[2], run[3] = run[3], run[2]
    elif near == 'timed-run-row':
        run[2]['timestamp'] = stamp(12.7)
    elif near == 'versioned-run-row':
        run[2]['version'] = bash.VERSION
    elif near == 'foreign-run-row':
        run[2]['sessionId'] = 'synthetic-other-session'
    elif near == 'intervening-row':
        run.insert(0, DATA_FLOW)
    elif near in GAPS_IN_RUN:
        run.insert(3, GAPS_IN_RUN[near])
    pointer = {'inexact-pointer': bridge(noHistoryBackfill=True),
               'foreign-pointer': bridge(sessionId='synthetic-other-session')}.get(near, bridge())
    tail = [removal(13, words, 'w'), answered(13.5, 'fg-w-result', 'fg-w', 'toolu_fg_w', 'prompt-x'),
            absorbed(12, words, 'w', 'absorbed-w', 'fg-w-result'), answer(15, 'reply-x', 'absorbed-w'),
            end(16, 'end-x', 'reply-x')]
    if near == 'second-pointer':
        tail.insert(0, bridge())
    elif near in GAPS_BEFORE_REMOVE:
        tail.insert(0, GAPS_BEFORE_REMOVE[near])
    elif near == 'missing-remove':
        tail[0], tail[1] = tail[1], tail[0]
    return rows + [queue(12, 'enqueue', content=words), thinking, call, *run, pointer, *tail]


def test_form3_the_watch_absorbed_through_its_run_and_pointer_settles(tmp_path, journal):
    journal(-1)
    path = layout(tmp_path)
    state, receipts = agree(path, absorbed_watch(own_watch(tmp_path)))
    assert is_watch(path, 'w') and settled(path, 'w', 'completed') and settled(path, 'x', 'completed')
    assert state.queue_error is None and state.pending_tools == () and state.turn_open is False
    assert not receipts.skipped


@pytest.mark.parametrize('near', ['partial-prefix', 'wrong-order', 'timed-run-row', 'versioned-run-row',
                                  'foreign-run-row', 'intervening-row', 'inexact-pointer', 'foreign-pointer',
                                  'other-foreground', 'no-direct-caller', 'second-pointer', 'missing-remove',
                                  'data-flow-in-run', 'data-flow-before-remove', 'blank-in-run',
                                  'blank-before-remove'])
def test_form3_a_near_form_holds_the_watch(tmp_path, journal, near):
    journal(-1)
    path = layout(tmp_path)
    rows = absorbed_watch(own_watch(tmp_path), near=near)
    state, _ = agree(path, rows)
    assert is_watch(path, 'w') and held(path, 'w') and state.queue_error == UNRESOLVED


@pytest.mark.parametrize('near', ['unread-in-run', 'unread-before-remove'])
def test_form3_an_unread_line_on_the_way_holds_the_watch(tmp_path, journal, near):
    """The measured interval had no line between the foreground and the remove: an unreadable one, which no reader
    hands to the queue, still takes its physical line, and the watch holds, in both walks."""
    journal(-1)
    path = layout(tmp_path)
    state, receipts = agree(path, absorbed_watch(own_watch(tmp_path), near=near))
    assert is_watch(path, 'w') and held(path, 'w') and state.queue_error is not None
    assert receipts.skipped


def test_form3_the_pointer_is_never_passed_inside_a_failed_callback(tmp_path, journal):
    """The run complete and the absorption the watch's own: the pointer passes outside a callback, never inside."""
    journal(-1)
    path = layout(tmp_path)
    rows = absorbed_watch(own_watch(tmp_path))
    pointer_at = next(index for index, entry in enumerate(rows) if entry['type'] == 'bridge-session')
    write(path, rows[:pointer_at])
    reader = claude._Reader(path)
    absorption = reader.task_queue.pending.completion
    latch_line = pointer_at  # one row per line: the latch is on line pointer_at, the pointer would be the next
    assert absorption.watch_owned() and absorption.run == len(RUN) and absorption.line == latch_line
    background_reader = reader.background
    assert absorption.watch_pointer(rows[pointer_at], background_reader, True, latch_line + 1) is False
    absorption.run, absorption.line = len(RUN), latch_line  # the same candidate, outside the callback
    assert absorption.watch_pointer(rows[pointer_at], background_reader, False, latch_line + 1) is True


def test_form3_the_same_rows_for_an_ordinary_bash_completion_hold_as_before(tmp_path, journal):
    journal(-1)
    path = layout(tmp_path)
    write(path, absorbed_watch('sleep 120'))  # an ordinary call, acknowledged the same way
    assert not is_watch(path, 'w') and held(path, 'w') and claude.state(path).queue_error == UNRESOLVED


# -- form 4: two refusals, and the watch delivered between them ---------------------------------------------------

def two_refusals(watch, *, near=None, running=False):
    """A typed turn arms the watch W and backgrounds X (and, RUNNING, Z, which never ends), and ends. X's completion,
    delivered, opens a notice turn: one answered Read, then the provider's limit refusal. W's completion is enqueued,
    dequeued and delivered; a request blob; the second refusal on W's row, the record's last."""
    rows = [typed(0, 'prompt-1', 'input-1'), *arm(1, 'w', 'prompt-1', 'input-1', watch),
            *background(2, 'x', 'prompt-1', 'shell-w-ack')]
    last = 'shell-x-ack'
    if running:
        rows += background(2.5, 'z', 'prompt-1', last)
        last = 'shell-z-ack'
    rows += [answer(3, 'answer-1', last), end(4, 'end-1', 'answer-1')]
    rows += delivered(10, completed('x'), 'prompt-x', 'carrier-x', 'end-1')
    read = bash.tool(11, 'toolu_read_r', 'Read', file_path='/synthetic/read')
    read.update(uuid='call-r', parentUuid='carrier-x')
    rows.append(read)
    if near != 'live-tool':
        done = bash.result(11.5, 'toolu_read_r', 'synthetic', type='text')
        done.update(uuid='result-r', parentUuid='call-r', sourceToolAssistantUUID='call-r', promptId='prompt-x')
        done['message']['content'][0]['is_error'] = False
        rows.append(done)
    first = refusal(12, 'refusal-1', 'call-r' if near in ('live-tool', 'unchained') else 'result-r')
    if near == 'unproved':
        first['apiErrorParams']['rate_limit_info']['isUsingOverage'] = True
    rows.append(first)
    if near == 'uuid-row':
        rows.append(row('system', 13, subtype='synthetic', uuid='system-between', parentUuid='refusal-1'))
    words = completed('y') if near == 'ordinary' else watch_done('w')
    if near == 'ordinary':
        rows[5:5] = background(2.2, 'y', 'prompt-1', 'shell-x-ack')
    notice = delivered(14, words, 'prompt-w', 'carrier-w', 'system-between' if near == 'uuid-row' else 'refusal-1')
    if near == 'sidechain-queue-row':
        notice[0]['isSidechain'] = True
    rows += notice
    rows += [dict(type='api-request-blob', sessionId=SESSION, hash='a' * 64,
                  message=dict(role='system', content=[dict(type='text', text='synthetic')])),
             refusal(15, 'refusal-2', 'carrier-w')]
    return rows


def test_form4_the_second_refusal_is_proved_with_the_tools_known(tmp_path):
    path = layout(tmp_path)
    agree(path, two_refusals(own_watch(tmp_path)))
    state = claude.state(path)
    assert is_watch(path, 'w') and settled(path, 'w', 'completed') and settled(path, 'x', 'completed')
    assert state.turn_open is True and state.pending_tools == () and state.active_tools == ()
    assert state.queue_error is None and state.queued == ()
    assert getattr(state, '_limit_refused', None) == claude.LimitRefused(AT + timedelta(seconds=15), 'limit:refusal-2')


@pytest.mark.parametrize('near', ['ordinary', 'uuid-row', 'live-tool', 'unchained', 'unproved', 'sidechain-queue-row'])
def test_form4_a_near_form_hides_the_tools_as_before(tmp_path, near):
    path = layout(tmp_path)
    agree(path, two_refusals(own_watch(tmp_path), near=near))
    state = claude.state(path)
    assert state.pending_tools is None and getattr(state, '_limit_refused', None) is None


def test_form4_a_call_still_running_keeps_the_fact_away(tmp_path):
    path = layout(tmp_path)
    agree(path, two_refusals(own_watch(tmp_path), running=True))
    state = claude.state(path)
    assert [tool.name for tool in state.active_tools] == ['Bash']
    assert getattr(state, '_limit_refused', None) is None


# -- the forms the corrected reading did not witness: held as before ---------------------------------------------

def test_an_ordinary_bash_absorption_through_the_run_holds_as_before(tmp_path):
    start, sequence, tail = bash.absorbed_bash_transcript()
    sequence[4:4] = metadata_run() + [bridge()]
    path = write(layout(tmp_path), start + sequence + tail)
    assert claude.state(path).queue_error == UNRESOLVED


@pytest.mark.parametrize('form', ['write-foreground', 'write-and-delta'])
def test_a_direct_write_foreground_and_its_delta_hold_as_before(tmp_path, form):
    start, sequence, tail = bash.absorbed_bash_transcript()
    call, result = sequence[3], sequence[5]
    call['message']['content'][0].update(name='Write', input=dict(file_path='/synthetic/written', content='x'))
    del result['message']['content'][0]['is_error']
    if form == 'write-and-delta':
        sequence.insert(4, dict(type='file-history-delta', sessionId=SESSION, timestamp=stamp(5.4)))
    path = write(layout(tmp_path), start + sequence + tail)
    assert claude.state(path).queue_error == UNRESOLVED


def test_an_earlier_turns_ordinary_completion_in_a_failed_callback_holds_as_before(tmp_path, journal):
    """Form 4 of the first reading came out: an ordinary completion acknowledged in an earlier turn, absorbed into a
    failed callback's turn, holds whatever the launch journal shows."""
    journal(-1)
    path = layout(tmp_path)
    write(path, callback(own_watch(tmp_path), near='ordinary-nested'))
    assert held(path, 'b')


# -- the desk's wall, rebuilt from synthetic rows -----------------------------------------------------------------

TOKENS = ('toolu_', 'bshell', 'prompt-', 'input-', 'shell-', 'answer-', 'end-', 'carrier-', 'fg-', 'reply-',
          'command-', 'delivery-', 'run-', 'absorbed-', 'deferred-', 'reminder-', 'call-r', 'result-r', 'refusal-',
          'thinking-')


def relocate(rows, offset, tag, watch):
    """ROWS moved OFFSET seconds later, every invented id and output path made TAG's own; the session and the ship's
    watch command are unchanged."""
    raw = json.dumps(rows).replace(json.dumps(watch)[1:-1], '\0WATCH\0')
    raw = raw.replace('/synthetic/', f'/synthetic/{tag}/').replace('synthetic-', f'synthetic{tag}-')
    for token in TOKENS:
        raw = raw.replace(token, f'{tag}{token}')
    raw = raw.replace(f'synthetic{tag}-session', SESSION).replace('\0WATCH\0', json.dumps(watch)[1:-1])
    moved = json.loads(raw)
    for entry in moved:
        for holder in (entry, entry.get('attachment') if isinstance(entry.get('attachment'), dict) else {}):
            if isinstance(holder.get('timestamp'), str):
                holder['timestamp'] = (datetime.fromisoformat(holder['timestamp'])
                                       + timedelta(seconds=offset)).isoformat()
    return moved


def desk_wall(watch, *, running=False):
    """The wall in the measured order: a failed callback absorbing the watch (forms 1 and 2); the watch absorbed
    through its run and pointer (form 3); then two refusals around the watch's delivery (form 4)."""
    return (relocate(callback(watch), 0, 'p', watch) + relocate(absorbed_watch(watch), 100, 'q', watch)
            + relocate(two_refusals(watch, running=running), 200, 'r', watch))


def test_the_desk_wall_reads_its_refusal_proved_with_every_call_ended(tmp_path, journal):
    journal(-1)
    state = claude.state(write(layout(tmp_path), desk_wall(own_watch(tmp_path))))
    assert state.turn_open is True and state.pending_tools == () and state.active_tools == ()
    assert state.queue_error is None and state.queued == ()
    assert getattr(state, '_limit_refused', None) == claude.LimitRefused(AT + timedelta(seconds=215),
                                                                          'limit:rrefusal-2')


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'person'])
def test_the_desk_wall_moves_keeping_its_conversation(walled, tmp_path, journal, human):
    journal(-1)
    move = walled(write(layout(tmp_path), desk_wall(own_watch(tmp_path))), human=human,
                  at=(AT - timedelta(seconds=1)).isoformat(), pid=101001)
    assert service.Service._wall_move_reading(move.svc, move.seat) == (None, service.LIMIT_REFUSED)
    move.svc.failover()
    assert move.moves == ['pool-oak'] and move.readies == ['pool-oak'] and move.fresh == []


def test_the_desk_wall_with_a_call_still_running_holds(walled, tmp_path, journal):
    journal(-1)
    move = walled(write(layout(tmp_path), desk_wall(own_watch(tmp_path), running=True)), human=True,
                  at=(AT - timedelta(seconds=1)).isoformat(), pid=101001)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is not None and allowance is None
    move.svc.failover()
    assert move.moves == [] and move.fresh == []
