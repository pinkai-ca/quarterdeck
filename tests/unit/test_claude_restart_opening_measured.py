"""The restart opening in the form measured once on Claude Code 2.1.331 (generated records and launch evidence only;
nothing is launched, and no recorded evidence is read).

At that restart the program delivered the ship's opening through its own queue as a queued human root, with the
argv opening's one trailing newline removed, then five context attachments ending in remote_session_change, the
bridge rows and a snapshot, and one data-flow row carrying the Remote Control input beside a response companion.
Before the root stood the previous launch's own relaunch. The reader recognizes that form exactly and says why it is
held: a textless enqueue before the root has no proved origin, the request write before the root has no classified
parent or payload, and the remote session change's own fields were never measured with their keys and types. So it
never binds. Every hold of the walk stays as it is, and any difference from the measured form is a hold of its own.
"""

from __future__ import annotations

import copy
from datetime import timedelta

import pytest

from quarterdeck.harness import claude

from tests.contract import test_claude_own_watch as forms
from tests.unit.test_claude_restart_opening_input import LAUNCH_AT, adapter_argv, launched

OPENING = 'qd > you were restarted; your open messages follow.\n'  # the argv opening ends in one newline
ROOT_TEXT = OPENING[:-1]  # as measured: that one newline removed, nothing else
MIXED = ('data-flow-records', claude.MIXED_REMOTE_INPUT)
MEASURED_VERDICT = claude.MEASURED_HELD + '; '.join((claude.TEXTLESS_HELD, claude.REQUEST_HELD, claude.REMOTE_CHANGE_HELD))
CONTEXT = dict(cwd='/synthetic/workspace', gitBranch='HEAD', entrypoint='cli', userType='external', dataFlowOn=True)


def at(seconds):
    return forms.stamp(seconds)


def prior_turn():
    """The previous launch's last turn, ending in its answer: the last activity before the launch's place."""
    answer = forms.row('assistant', 2.5, forms.NEW, uuid='measured-old-answer',
                       message=dict(role='assistant', stop_reason='end_turn', content=[dict(type='text', text='x')]))
    return [*forms.origin(forms.NEW)[:3], answer]


def passage():
    """After the launch's place, in their measured order: the previous turn's end, its last-prompt naming it and its
    cost-state; then its relaunch: a killed and a stopped notice of the record's own call, each with its plain
    dequeue, tools-used and a snapshot, the textless enqueue and its dequeue, a snapshot, the stopped notice's
    carrier, and an untied request write."""
    end = forms.row('system', 3, forms.NEW, subtype='turn_duration', uuid=forms.END, parentUuid='measured-old-answer',
                    durationMs=10, messageCount=4, isMeta=False, **CONTEXT)
    last_prompt = dict(type='last-prompt', sessionId=forms.SESSION, lastPrompt='Arm the inbox watch.',
                       leafUuid=forms.END)
    cost = dict(type='cost-state', sessionId=forms.SESSION, totalCostUSD=0.1, totalAPIDuration=10,
                totalAPIDurationWithoutRetries=10, totalToolDuration=10, totalLinesAdded=0, totalLinesRemoved=0,
                totalDuration=100, startTime=100, modelUsage={'synthetic': {}}, hasUnknownModelCost=False)
    carrier = forms.row('user', 12.6, forms.NEW, parentUuid=forms.END, uuid='measured-carrier',
                        promptId='measured-carrier-prompt', origin=dict(kind='task-notification'),
                        promptSource='system', rowSource='harness', queueSkipAttachments=True,
                        queueTranscriptOnly=True, permissionMode='bypassPermissions', **CONTEXT,
                        message=dict(role='user', content=forms.notice()))
    snapshot = dict(type='file-history-snapshot', messageId='measured-snapshot', snapshot={}, isSnapshotUpdate=False)
    blobs = [dict(type='api-request-blob', sessionId=forms.SESSION, hash=digit * 64,
                  message={'role': role, 'content': [{'type': 'text', 'text': 'Synthetic.'}]})
             for digit, role in (('1', 'system'), ('2', 'user'))]
    request = dict(type='api-request', sessionId=forms.SESSION, id='measured-request', timestamp=at(12.8),
                   version=forms.NEW, querySource='repl_main_thread', shapeHash='3' * 64, params={}, keep=0,
                   tail=['1' * 64, '2' * 64], cacheControl=[], requestDigest='4' * 64)
    return [
        end, last_prompt, cost,
        forms.queue('enqueue', 12, content=forms.notice(killed=True)), forms.queue('dequeue', 12.1),
        dict(type='tools-used', sessionId=forms.SESSION, tools=['Bash']), dict(snapshot),
        forms.queue('enqueue', 12.2, content=forms.notice()), forms.queue('dequeue', 12.3),
        forms.queue('enqueue', 12.4), forms.queue('dequeue', 12.5), dict(snapshot),
        carrier, *blobs, request,
    ]


def opening():
    """The root, the five attachments, the bridge rows, the snapshot, the mixed event and the answer."""
    root = forms.row('user', 13, forms.NEW, uuid='measured-root', parentUuid='measured-carrier',
                     promptId='measured-prompt', turnPromptId='measured-prompt', turnOrigin='human',
                     turnPosition=0, promptSource='queued', origin=dict(kind='human'),
                     permissionMode='bypassPermissions', **CONTEXT, message=dict(role='user', content=ROOT_TEXT))
    chain = [root]
    for kind in claude.MEASURED_ATTACHMENTS:
        chain.append(forms.row('attachment', 13, forms.NEW, uuid=f'measured-{kind}', parentUuid=chain[-1]['uuid'],
                               rendered=True, renderedRole='user', **CONTEXT, attachment={'type': kind}))
    chain[-1].update(renderedBesideToolResult=False, session_id=forms.SESSION)
    status = forms.bridge_status(13.1, chain[-1]['uuid'], 'measured-bridge-status')
    snapshot = dict(type='file-history-snapshot', messageId='measured-snapshot-2', snapshot={},
                    isSnapshotUpdate=False)
    event = forms.flow('data-flow-records', records=[
        dict(tool_name='RemoteControlInput', event_id=forms.TYPED_EVENT),
        dict(response_id='msg_synthetic1', listed=['msg_synthetic0'])])
    answer = forms.row('assistant', 14, forms.NEW, uuid='measured-answer', parentUuid='measured-bridge-status',
                       message=dict(role='assistant', stop_reason='end_turn',
                                    content=[dict(type='text', text='Read.')]))
    return [*chain, forms.bridge_pointer(), status, snapshot, event, answer]


def measured_rows():
    return prior_turn() + passage() + opening()


def restart(tmp_path, first=OPENING):
    launched(tmp_path, argv=adapter_argv(tmp_path, first=first))


def verdict(tmp_path, rows, *, first=OPENING):
    restart(tmp_path, first)
    path = forms.record(tmp_path, rows)
    return claude.restart_opening_verdict(path)


def line_of(rows, kind, **match):
    return next(number for number, entry in enumerate(rows, 1)
                if entry.get('type') == kind and all(entry.get(key) == value for key, value in match.items()))


def event_of(rows):
    return next(number for number, entry in enumerate(rows, 1) if entry.get('type') == 'data-flow-records'
                and any(item.get('tool_name') == 'RemoteControlInput' for item in entry.get('records', ())))


# -- the measured form, recognized and held ------------------------------------------------------------------------

def test_the_measured_form_is_recognized_and_held_by_its_three_unproved_parts(tmp_path):
    rows = measured_rows()
    assert verdict(tmp_path, rows) == (MEASURED_VERDICT, None)


def test_the_measured_form_changes_no_reading_of_the_walk(tmp_path):
    """The event stays a Remote Control input of unknown time, the tools stay unknown, and no line is bound."""
    rows = measured_rows()
    restart(tmp_path)
    path = forms.record(tmp_path, rows)
    found = claude.inputs(path)
    assert found.skip_counts[MIXED] >= 1
    assert claude.restart_opening_lines(path) == frozenset()
    assert claude.state(path).pending_tools is None
    assert len(found.opening[2]) == 1 and found.opening[2][0]['event_line'] == event_of(rows)


def test_the_measured_candidate_keeps_only_structure_of_the_rows_before_its_root(tmp_path):
    rows = measured_rows()
    restart(tmp_path)
    found = claude.inputs(forms.record(tmp_path, rows))
    candidate = found.opening[2][0]
    words = tuple(word for _, word, _, _ in candidate['before'])
    assert words[-len(claude.MEASURED_PASSAGE):] == claude.MEASURED_PASSAGE
    assert candidate['root_line'] == line_of(rows, 'user', uuid='measured-root')
    assert candidate['parent'] == 'measured-carrier' and candidate['holds'] == (claude.REMOTE_CHANGE_HELD,)


@pytest.mark.parametrize('version', ['2.1.330', '2.1.332'])
def test_an_adjacent_unlisted_version_is_not_the_measured_form(tmp_path, version):
    rows = measured_rows()
    for entry in rows[-12:]:
        if entry.get('version') == forms.NEW:
            entry['version'] = version
    assert verdict(tmp_path, rows) == ('no candidate', None), 'no reader takes the root of an unlisted version'


# -- the root against the opening --------------------------------------------------------------------------------

def test_a_root_with_the_newline_kept_is_not_the_measured_form(tmp_path):
    rows = measured_rows()
    rows[line_of(rows, 'user', uuid='measured-root') - 1]['message']['content'] = OPENING
    assert verdict(tmp_path, rows) == ('no candidate for the opening', None), 'recorded, but it carries no opening'


@pytest.mark.parametrize('ending', [' ', '\t', '\n'])
def test_more_terminal_whitespace_than_the_one_measured_newline_is_its_own_rejection(tmp_path, ending):
    rows = measured_rows()
    rows[line_of(rows, 'user', uuid='measured-root') - 1]['message']['content'] = ROOT_TEXT + ending
    assert verdict(tmp_path, rows, first=ROOT_TEXT + ending + '\n') == (claude.MORE_WHITESPACE, None)


@pytest.mark.parametrize('first', ['qd > you were restarted; your open messages follow!\n',
                                   OPENING + '\n', ' ' + OPENING, OPENING[:-1]])
def test_an_opening_that_differs_by_anything_but_the_one_newline_is_not_carried(tmp_path, first):
    assert verdict(tmp_path, measured_rows(), first=first) == ('no candidate for the opening', None)


ROOT_FAULTS = {
    'typed': dict(promptSource='typed'),
    'origin': dict(origin=dict(kind='task-notification')),
    'turn origin': dict(turnOrigin='system'),
    'prompt ids': dict(turnPromptId='another-prompt'),
    'meta': dict(isMeta=True),
    'sidechain': dict(isSidechain=True),
    'session': dict(sessionId='another-session'),
    'no data flow': dict(dataFlowOn=False),
}


@pytest.mark.parametrize('fault', sorted(ROOT_FAULTS))
def test_a_root_out_of_its_measured_form_is_not_the_measured_form(tmp_path, fault):
    rows = measured_rows()
    rows[line_of(rows, 'user', uuid='measured-root') - 1].update(ROOT_FAULTS[fault])
    assert verdict(tmp_path, rows) == ('no candidate', None)


def test_a_root_missing_a_measured_key_is_not_the_measured_form(tmp_path):
    rows = measured_rows()
    del rows[line_of(rows, 'user', uuid='measured-root') - 1]['turnPosition']
    assert verdict(tmp_path, rows) == ('no candidate', None)


def test_a_second_root_carrying_the_opening_makes_it_not_unique(tmp_path):
    rows = measured_rows()
    rows.append(forms.typed(15, 'prompt-again', ROOT_TEXT))
    assert verdict(tmp_path, rows) == ('opening not unique', None)


# -- the chain after the root --------------------------------------------------------------------------------------

def chain_fault(rows, fault):
    index = {kind: line_of(rows, 'attachment', uuid=f'measured-{kind}') - 1 for kind in claude.MEASURED_ATTACHMENTS}
    change = line_of(rows, 'attachment', uuid='measured-remote_session_change') - 1
    status = line_of(rows, 'system', uuid='measured-bridge-status') - 1
    event = event_of(rows) - 1
    if fault.startswith('missing '):
        del rows[index[fault[len('missing '):]]]
    elif fault == 'swapped':
        first, second = index['skill_listing'], index['total_tokens_reminder']
        rows[first]['attachment'], rows[second]['attachment'] = rows[second]['attachment'], rows[first]['attachment']
    elif fault == 'extra kind':
        extra = copy.deepcopy(rows[index['skill_listing']])
        extra.update(uuid='measured-extra', attachment={'type': 'agent_listing_delta'})
        rows.insert(index['skill_listing'] + 1, extra)
    elif fault == 'broken parent':
        rows[index['skill_listing']]['parentUuid'] = 'measured-elsewhere'
    elif fault == 'time backwards':
        rows[index['total_tokens_reminder']]['timestamp'] = at(12.9)
    elif fault == 'change extra key':
        rows[change]['extra'] = True
    elif fault == 'change missing key':
        del rows[change]['renderedBesideToolResult']
    elif fault == 'change other session':
        rows[change]['session_id'] = 'another-session'
    elif fault == 'no bridge session':
        del rows[change + 1]
    elif fault == 'bridge session extra key':
        rows[change + 1]['extra'] = 1
    elif fault == 'status parent':
        rows[status]['parentUuid'] = 'measured-root'
    elif fault == 'no snapshot':
        del rows[status + 1]
    elif fault == 'snapshot extra key':
        rows[status + 1]['extra'] = 1
    elif fault == 'snapshot field missing':
        del rows[status + 1]['snapshot']  # three keys: no proof the field was ever there
    elif fault == 'snapshot missing messageId':
        del rows[status + 1]['messageId']
    elif fault == 'snapshot missing update flag':
        del rows[status + 1]['isSnapshotUpdate']
    elif fault == 'one-item event':
        rows[event]['records'] = rows[event]['records'][:1]
    elif fault == 'three items':
        rows[event]['records'].append(dict(response_id='msg_synthetic2'))
    elif fault == 'companion first':
        rows[event]['records'].reverse()
    elif fault == 'companion marked':
        rows[event]['records'][1]['mark_sent_by'] = 'synthetic'
    elif fault == 'companion unlisted':
        del rows[event]['records'][1]['listed']
    elif fault == 'event version 2':
        rows[event]['v'] = 2
    elif fault == 'event other session':
        rows[event]['sessionId'] = 'another-session'
    elif fault == 'answer parent':
        rows[event + 1]['parentUuid'] = 'measured-root'
    elif fault == 'sidechain answer':
        rows[event + 1]['isSidechain'] = True
    elif fault == 'end at the event':
        del rows[event + 1:]
    elif fault == 'enqueue after the event':
        rows.insert(event + 1, forms.queue('enqueue', 13.9))
    elif fault == 'row between':
        rows.insert(status + 1, dict(type='tools-used', sessionId=forms.SESSION, tools=['Bash']))
    return rows


CHAIN_FAULTS = [*(f'missing {kind}' for kind in claude.MEASURED_ATTACHMENTS), 'swapped', 'extra kind',
                'broken parent', 'time backwards', 'change extra key', 'change missing key', 'change other session',
                'no bridge session', 'bridge session extra key', 'status parent', 'no snapshot', 'snapshot extra key',
                'snapshot field missing', 'snapshot missing messageId', 'snapshot missing update flag',
                'one-item event', 'three items', 'companion first', 'companion marked', 'companion unlisted',
                'event version 2', 'event other session', 'answer parent', 'sidechain answer', 'end at the event',
                'enqueue after the event', 'row between']


@pytest.mark.parametrize('fault', CHAIN_FAULTS)
def test_every_difference_in_the_chain_ends_the_candidate(tmp_path, fault):
    rows = chain_fault(measured_rows(), fault)
    assert verdict(tmp_path, rows) == ('no candidate', None), 'the candidate ends there, and no other reader takes the root'


def test_a_one_item_remote_input_before_the_measured_event_ends_the_candidate(tmp_path):
    rows = measured_rows()
    rows.insert(event_of(rows) - 1, forms.flow('data-flow-records', records=[
        dict(tool_name='RemoteControlInput', event_id='event_00000000-0000-4000-8000-000000000077')]))
    assert verdict(tmp_path, rows) == ('no candidate', None)


# -- the rows before the root ------------------------------------------------------------------------------------

def before_fault(rows, fault):
    root = line_of(rows, 'user', uuid='measured-root') - 1
    start = root - len(claude.MEASURED_PASSAGE)
    if fault == 'carrier parent':
        rows[root]['parentUuid'] = 'measured-elsewhere'
    elif fault == 'unpaired carrier':
        rows[start + 12]['message']['content'] = forms.notice(task='another-task')
    elif fault == 'killed of another call':
        rows[start + 3]['content'] = forms.notice(killed=True, call='toolu_Elsewhere')
    elif fault == 'stopped of another call':
        rows[start + 7]['content'] = forms.notice(call='toolu_Elsewhere')
    elif fault == 'enqueue of the opening':
        rows[start + 9]['content'] = OPENING
    elif fault == 'extra dequeue':
        rows.insert(start + 5, forms.queue('dequeue', 12.15))
    elif fault == 'snapshot moved':
        rows.insert(start + 4, rows.pop(start + 6))
    elif fault in ('first snapshot field missing', 'second snapshot field missing'):
        del rows[start + (6 if fault.startswith('first') else 11)]['snapshot']  # no proof the field was there
    elif fault in ('first snapshot extra key', 'second snapshot extra key'):
        rows[start + (6 if fault.startswith('first') else 11)]['extra'] = 1
    elif fault == 'tools-used extra key':
        rows[start + 5]['extra'] = 1
    elif fault == 'last-prompt of another turn':
        rows[start + 1]['leafUuid'] = 'measured-elsewhere'
    elif fault == 'cost-state extra key':
        rows[start + 2]['extra'] = 1
    elif fault == 'turn end extra key':
        rows[start]['extra'] = 1
    elif fault == 'typed root before':
        rows.insert(root, forms.typed(12.9, 'prompt-person', 'From the phone.'))
    elif fault == 'answer before':
        rows.insert(root, forms.row('assistant', 12.9, forms.NEW, uuid='measured-early',
                                    message=dict(role='assistant', content=[dict(type='text', text='x')])))
    elif fault == 'no request write':
        del rows[start + 13:root]
    elif fault == 'no request row':
        del rows[start + 15]
    elif fault == 'no textless pair':
        del rows[start + 9:start + 11]
    return rows


BEFORE_REASONS = {
    'carrier parent': "the opening root is not parented to the stopped notice's carrier",
    'unpaired carrier': 'the carrier is not paired to its stopped notice',
    **dict.fromkeys(('killed of another call', 'stopped of another call', 'enqueue of the opening', 'extra dequeue',
                     'snapshot moved', 'tools-used extra key', 'typed root before', 'answer before',
                     'first snapshot field missing', 'second snapshot field missing', 'first snapshot extra key',
                     'second snapshot extra key',
                     'no textless pair', 'last-prompt of another turn', 'cost-state extra key',
                     'turn end extra key'), 'activity before the opening'),
}


@pytest.mark.parametrize('fault', sorted(BEFORE_REASONS))
def test_any_row_before_the_root_out_of_its_measured_place_holds_and_never_binds(tmp_path, fault):
    assert verdict(tmp_path, before_fault(measured_rows(), fault)) == (BEFORE_REASONS[fault], None)


@pytest.mark.parametrize('fault', ['no request write', 'no request row'])
def test_a_passage_short_of_its_measured_request_is_activity_before_the_opening(tmp_path, fault):
    """The measured order is strict: every passage that passes ends in the request, so one that stops at the carrier
    or at the blobs is outside it, and is never read as fewer holds."""
    assert verdict(tmp_path, before_fault(measured_rows(), fault)) == ('activity before the opening', None)


def test_an_unread_line_before_the_root_holds(tmp_path):
    rows = measured_rows()
    restart(tmp_path)
    path = forms.record(tmp_path, rows)
    lines = path.read_text().splitlines()
    root = line_of(rows, 'user', uuid='measured-root')
    lines.insert(root - 3, '{not json')
    path.write_text('\n'.join(lines) + '\n')
    assert claude.restart_opening_verdict(path) == ('unread row since the launch', None)


# -- the launch's half ----------------------------------------------------------------------------------------------

def test_before_the_restart_launch_is_written_nothing_is_said_of_the_measured_form(tmp_path):
    path = forms.record(tmp_path, measured_rows())
    assert claude.restart_opening_verdict(path) == ('no restart opening', None)


def test_a_launch_journal_line_without_the_field_proves_no_opening(tmp_path):
    launched(tmp_path, argv=adapter_argv(tmp_path, first=OPENING), journal=False)
    path = forms.record(tmp_path, measured_rows())
    assert claude.restart_opening_verdict(path) == ('no restart opening', None)


def test_a_passage_dated_before_the_launch_is_behind_its_place(tmp_path):
    rows = measured_rows()
    for entry in rows:
        if entry.get('type') == 'queue-operation':
            entry['timestamp'] = at(5)
    # The launch's place then falls after the textless pair: the stopped notice is behind it, so the carrier pairs
    # with nothing in the passage.
    assert verdict(tmp_path, rows) == ('the carrier is not paired to its stopped notice', None)


def test_the_answer_at_or_after_the_next_launch_is_not_this_windows(tmp_path):
    rows = measured_rows()
    later = forms.AT + timedelta(seconds=14)
    from tests.unit.test_claude_restart_opening_input import EARLIER_AT, launch
    launched(tmp_path, history=[launch(tmp_path, EARLIER_AT, argv=adapter_argv(tmp_path, resume=None, first=None),
                                       resume=None),
                                launch(tmp_path, LAUNCH_AT, argv=adapter_argv(tmp_path, first=OPENING))],
             at=later, argv=adapter_argv(tmp_path, first='qd > another opening.\n'))
    verdicts = claude.restart_opening_verdicts(forms.record(tmp_path, rows))
    assert [(reason, line) for _, reason, line in verdicts] == [('no candidate for the opening', None)] * 2


# -- the snapshot rows as the parser hands them to a reader ----------------------------------------------------------

def snapshot_lines(rows):
    """The three measured snapshot rows: the passage's two, then the opening's."""
    return [index for index, entry in enumerate(rows) if entry.get('type') == 'file-history-snapshot']


@pytest.mark.parametrize('position', [0, 1, 2])
@pytest.mark.parametrize('form', ['dated checkpoint', 'large row'])
def test_each_snapshot_position_reads_the_measured_form_through_either_parser_path(tmp_path, position, form):
    """The parser removes every snapshot value; a dated empty checkpoint and a row past the per-row bound each keep its
    proof that the field was there, at every position, and the measured verdict is unchanged."""
    from quarterdeck.harness import claude_record
    rows = measured_rows()
    index = snapshot_lines(rows)[position]
    message = rows[index]['messageId']
    if form == 'dated checkpoint':
        rows[index]['snapshot'] = dict(messageId=message, trackedFileBackups={}, timestamp=at(12.05))
    else:
        rows[index]['snapshot'] = dict(pad='x' * (claude_record.ROW_BYTES + 1024))
    assert verdict(tmp_path, rows) == (MEASURED_VERDICT, None)


@pytest.mark.parametrize('position', [0, 1, 2])
def test_a_bare_three_key_snapshot_at_any_position_is_never_read_as_the_measured_form(tmp_path, position):
    rows = measured_rows()
    del rows[snapshot_lines(rows)[position]]['snapshot']
    expected = ('activity before the opening', None) if position < 2 else ('no candidate', None)
    assert verdict(tmp_path, rows) == expected
