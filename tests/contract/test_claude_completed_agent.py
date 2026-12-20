"""Synthetic synchronous Agent results and their own sidechains on the measured release."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest

from quarterdeck import idle
from quarterdeck.harness import claude, claude_children


START = datetime(2033, 3, 1, tzinfo=timezone.utc)
VERSION = '2.1.331'
SESSION = 'example-session'
CHILD = 'example-child'


def row(kind, stamp, **extra):
    return dict(type=kind, sessionId=SESSION, version=VERSION, isSidechain=False,
                timestamp=(START + timedelta(seconds=stamp)).isoformat(), **extra)


def invocation(call, name, **args):
    return dict(type='tool_use', name=name, id=call, caller=dict(type='direct'), input=args)


def reply(call, content):
    return dict(type='tool_result', tool_use_id=call, content=content)


def parent(count=1, child=CHILD, call='parent-call'):
    prompt = row('user', 0, origin=dict(kind='human'), message=dict(role='user', content='example'))
    use = invocation(call, 'Agent', description='sample', prompt='sample', subagent_type='example')
    assistant = row('assistant', 1, uuid=call + '-use', message=dict(
        role='assistant', stop_reason='tool_use', content=[use]))
    text = [dict(type='text', text='sample')]
    stats = dict(bashCount=0, editFileCount=0, linesAdded=0, linesRemoved=0, otherToolCount=count,
                 readCount=0, searchCount=0)
    mirror = dict(status='completed', agentId=child, agentType='example', canContinueAgent=True,
                  content=text * 2, harnessNoteCount=0, harnessSectionHash='sample', harnessTailCount=0,
                  prompt='sample', resolvedModel='example', toolStats=stats, toolsUsed=['WebFetch'],
                  totalDurationMs=1000, totalTokens=10, totalToolUseCount=count, usage={})
    result = row('user', 100, session_id=SESSION, uuid=call + '-reply', parentUuid=assistant['uuid'],
                 sourceToolAssistantUUID=assistant['uuid'], toolUseResult=mirror,
                 message=dict(role='user', content=[reply(call, text)]))
    return [prompt, assistant, result, row('system', 101, subtype='turn_duration')]


# Synthetic actions in native order. A number starts a fetch, its negative returns it,
# and a list groups the fetches whose counters were written together.
SINGLE = [1, -1, [1]]
CONTINUE = ['context', 'thinking', 'text']
SERIAL = ['thinking', *SINGLE, *CONTINUE, 2, -2, [2], *CONTINUE, 3, -3, [3]]
INTERLEAVED = ['thinking', 1, -1, 2, [1], -2, [2]]
THREE = ['thinking', 1, -1, 2, -2, 3, -3, 4, [1, 2, 3], -4, [4]]
FOUR = [1, -1, 2, 3, [1], -2, [2], -3, [3],
        *CONTINUE, 4, 5, -5, 6, -6, 7, -7, 8, [4, 5, 6, 7], -8, [8], -4]


def sidechain(actions=SINGLE, widths=(3,), *, error=False, child=CHILD, prefix='fetch'):
    rows = []
    count = len(widths)
    previous = None
    request = 0
    snapshot = dict(contextRendering='sample', echoWireToolInputs=False, reminderFold=False,
                    systemPrompt=['example'] * 4)

    def append(kind, uuid, *, parent=None, **fields):
        nonlocal previous
        entry = row(kind, len(rows) + 2, uuid=uuid, parentUuid=parent or previous, **fields)
        entry.update(isSidechain=True, agentId=child)
        rows.append(entry)
        previous = uuid

    def attach(name, **fields):
        extra = dict(cwd='sample', dataFlowOn=True, entrypoint='sample', gitBranch='example', userType='example')
        if count in (4, 8) or count == 1 and not error:
            extra['slug'] = 'example'
        if name not in ('credential_org', 'prompt_snapshot'):
            role = 'user' if name in ('session_context', 'remote_session_change') else 'synthetic-role'
            extra.update(renderedRole=role, rendered=[dict(content='sample')])
        if name == 'remote_session_change':
            extra['renderedBesideToolResult'] = True
        append('attachment', f'context-{len(rows)}', attachment=dict(type=name, **fields), **extra)

    def metadata(copies):
        nonlocal request
        request += 1
        for _ in range(copies):
            rows.append(dict(type='api-request-blob', sessionId=SESSION, hash='b' * 64, message={}))
        rows.append(dict(type='api-request', sessionId=SESSION))

    def after_results():
        if request == 1:
            attach('prompt_snapshot', **snapshot, cliPrefix='sample', inlineTools=True, keptReminders=False,
                   systemTurns=False, toolChangeHeader=True, tools=[{}])
            attach('mcp_instructions_delta', addedBlocks=['sample'] * 3, addedNames=['sample'] * 3,
                   removedNames=[])
        attach('total_tokens_reminder', text='sample')
        metadata(2 if count in (1, 3) else 3)

    def assistant(block, uuid):
        append('assistant', uuid, message=dict(role='assistant', id=f'message-{request}',
                                               stop_reason='tool_use', content=[block]))

    def flow(items):
        rows.append(dict(type='data-flow-records', v=1, agentId=child, sessionId=SESSION, records=items))

    append('user', 'initial', message=dict(role='user', content='sample'))
    attach('environment', snapshot={})
    attach('model', identity={}, text='sample')
    flow([])
    attach('session_context', context={})
    attach('date', date='sample')
    attach('credential_org', organizationUuid='sample')
    attach('remote_session_change', commit='sample', pr='sample', url='sample', managedCommit=False,
           managedPr=False, sendUserFileHint=True)
    attach('prompt_snapshot', **snapshot)
    rows.append(dict(type='api-request-shape', sessionId=SESSION))
    metadata(2)
    for action in actions:
        if action == 'context':
            after_results()
            continue
        if action in ('thinking', 'text'):
            assistant(dict(type=action, **{action: 'sample'}), f'part-{len(rows)}')
            continue
        if isinstance(action, list):
            flow([dict(tool_name='WebFetch', tool_use_id=f'{prefix}-{number}', web=[[0] * widths[number - 1]])
                  for number in action])
            continue
        call = f'{prefix}-{abs(action)}'
        uuid = call + '-use'
        if action > 0:
            block = invocation(call, 'WebFetch', prompt='sample', url='https://example.invalid/')
            assistant(block, uuid)
        else:
            block = reply(call, 'sample')
            mirror = dict(bytes=1, code=200, codeText='example', durationMs=1, result='sample', url='sample')
            if error:
                block['is_error'] = True
                mirror = 'example error'
            append('user', call + '-reply', parent=uuid, sourceToolAssistantUUID=uuid, toolUseResult=mirror,
                   message=dict(role='user', content=[block]))
    after_results()
    for part in [dict(type='thinking', thinking='sample'), dict(type='text', text='done')]:
        append('assistant', part['type'], message=dict(role='assistant', id='end', stop_reason='end_turn',
                                                      content=[part]))
    return rows


def work(rows):
    """The rows targeted by the call, result, flow and end mutations, independent of context placement."""
    return [entry for entry in rows if entry['type'] in ('user', 'assistant', 'data-flow-records')]


def attachment(rows, name, index=0):
    return [entry for entry in rows if entry.get('attachment', {}).get('type') == name][index]


def write(path, rows, mode='w'):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode) as stream:
        stream.writelines(json.dumps(item) + '\n' for item in rows)


def records(tmp_path, root, rows):
    path = tmp_path / f'{SESSION}.jsonl'
    child = path.with_suffix('') / 'subagents' / f'agent-{CHILD}.jsonl'
    write(path, root)
    if rows is not None:
        write(child, rows)
    return path, child


def held(tmp_path, root, rows):
    path, _ = records(tmp_path, root, rows)
    state = claude.state(path)
    assert state.pending_tools is None
    assert idle.check(state) is not None


@pytest.mark.parametrize('actions,widths,error', [
    (SINGLE, (3,), False), (SINGLE, (1,), True),
    (SERIAL, (1, 1, 1), False),
    (INTERLEAVED, (3, 1), False), (THREE, (1, 1, 1, 3), False), (FOUR, (3,) * 8, False),
])
def test_only_the_paired_end_settles_local_fetches(tmp_path, actions, widths, error):
    rows = sidechain(actions, widths, error=error)
    path, child = records(tmp_path, parent(len(widths)), rows)
    state = claude.state(path)
    assert state.pending_tools == () and state.active_tools == () and idle.check(state) is None
    assert not claude_children.Leaf(child, SESSION, claude.INPUT_IGNORED, claude.ai_title).known


@pytest.mark.parametrize('fault', [
    'source', 'parent', 'missing-call', 'call-id', 'wrong-role', 'wrong-session', 'result-session', 'sidechain',
    'duplicate-use', 'duplicate-reply', 'duplicate-uuid', 'extra-block', 'error', 'input', 'async-flag',
    'wrong-status', 'missing-key', 'wrong-type', 'extra-key', 'bool-count', 'other-tool', 'stats', 'count',
    'early-result', 'late-call', 'undated', 'compact', 'other-child', 'missing-file', 'other-version', 'blob',
])
def test_an_envelope_or_a_child_alone_proves_nothing(tmp_path, fault):
    root, rows = parent(), sidechain()
    _, use, result, _ = root
    mirror = result['toolUseResult']
    block = result['message']['content'][0]
    if fault == 'source':
        result.pop('sourceToolAssistantUUID')
    elif fault == 'parent':
        result['parentUuid'] = 'other'
    elif fault == 'missing-call':
        root.remove(use)
    elif fault == 'call-id':
        block['tool_use_id'] = 'other'
    elif fault == 'wrong-role':
        use['message']['role'] = 'user'
    elif fault == 'wrong-session':
        use['sessionId'] = 'other'
    elif fault == 'result-session':
        result['session_id'] = 'other'
    elif fault == 'sidechain':
        result['isSidechain'] = True
    elif fault == 'duplicate-use':
        root.insert(2, deepcopy(use))
    elif fault == 'duplicate-reply':
        root.insert(3, deepcopy(result))
    elif fault == 'duplicate-uuid':
        result['uuid'] = use['uuid']
    elif fault == 'extra-block':
        result['message']['content'].append(dict(type='text', text='sample'))
    elif fault == 'error':
        block['is_error'] = True
    elif fault == 'input':
        use['message']['content'][0]['input']['run_in_background'] = True
    elif fault == 'async-flag':
        mirror['isAsync'] = False
    elif fault == 'wrong-status':
        mirror['status'] = 'pending'
    elif fault == 'missing-key':
        mirror.pop('usage')
    elif fault == 'wrong-type':
        mirror['canContinueAgent'] = 1
    elif fault == 'extra-key':
        mirror['outputFile'] = 'unmeasured'
    elif fault == 'bool-count':
        mirror['totalToolUseCount'] = True
    elif fault == 'other-tool':
        mirror['toolsUsed'].append('Bash')
    elif fault == 'stats':
        mirror['toolStats']['bashCount'] = 1
    elif fault == 'count':
        mirror['toolStats']['otherToolCount'] = mirror['totalToolUseCount'] = 2
    elif fault == 'early-result':
        result['timestamp'] = rows[0]['timestamp']
    elif fault == 'late-call':
        use['timestamp'] = rows[-1]['timestamp']
    elif fault == 'undated':
        use.pop('timestamp')
    elif fault == 'compact':
        root.insert(2, row('system', 2, subtype='compact_boundary', compactMetadata=dict(trigger='manual')))
    elif fault == 'other-child':
        mirror['agentId'] = 'other'
    elif fault == 'missing-file':
        rows = None
    elif fault == 'other-version':
        for entry in root + rows:
            if 'version' in entry:
                entry['version'] = '2.1.351'
    elif fault == 'blob':
        root[2] = dict(type='api-request-blob', copy=result)
    held(tmp_path, root, rows)


@pytest.mark.parametrize('index,field,value', [
    (0, 'version', '2.1.351'), (2, 'agentId', 'other'), (2, 'sessionId', 'other'), (2, 'isSidechain', False),
    (2, 'message.content.0.name', 'Bash'), (2, 'message.content.0.name', 'Agent'),
    (2, 'message.content.0.name', 'Monitor'), (2, 'message.content.0.name', 'other'),
    (2, 'message.content.0.input.run_in_background', True), (2, 'message.content.0.input.prompt', 3),
    (2, 'message.content.0.caller.type', 'indirect'), (2, 'message.content.0.id', 'parent-call'),
    (3, 'parentUuid', 'initial'), (3, 'sourceToolAssistantUUID', None), (3, 'timestamp', None),
    (3, 'message.content.0.tool_use_id', 'other'), (3, 'message.content.0.is_error', True),
    (3, 'toolUseResult.bytes', True), (3, 'toolUseResult.backgroundTaskId', 'other'),
    (3, 'toolUseResult', 'no explicit error'), (3, 'uuid', 'initial'),
    (3, 'uuid', 'parent-call-reply'),
    (4, 'agentId', 'other'), (4, 'sessionId', 'other'), (4, 'v', True), (4, 'additional', True),
    (4, 'records.0.tool_use_id', 'other'), (4, 'records.0.tool_name', 'other'),
    (4, 'records.0.web', [[True, 1, 2]]), (4, 'records.0.web', [[-1, 1, 2]]),
    (4, 'records.0.web', [[1, 2]]), (4, 'records.0.web', [[]]), (4, 'records.0.web', [[1], [2]]),
    (5, 'message.id', 'other'), (6, 'message.stop_reason', 'tool_use'), (6, 'isApiErrorMessage', True),
    (6, 'timestamp', START.isoformat()), (6, 'timestamp', (START + timedelta(days=1)).isoformat()),
])
def test_child_near_misses_hold(tmp_path, index, field, value):
    rows = sidechain()
    item = work(rows)[index]
    *keys, last = field.split('.')
    for key in keys:
        item = item[int(key)] if isinstance(item, list) else item[key]
    item[last] = value
    held(tmp_path, parent(), rows)


@pytest.mark.parametrize('fault', ['missing-result', 'missing-flow', 'duplicate-result', 'duplicate-flow',
                                    'missing-end', 'extra-row', 'flow-first', 'result-copy', 'extra-work',
                                    'wrong-error', 'status', 'watch', 'unknown'])
def test_unsettled_lifetime(tmp_path, fault):
    rows = sidechain()
    _, _, call, result, flow, _, _ = work(rows)
    place = rows.index(result)
    later = rows.index(flow) + 1
    if fault == 'missing-result':
        rows.remove(result)
        attachment(rows, 'prompt_snapshot', 1)['parentUuid'] = call['uuid']
    elif fault == 'missing-flow':
        rows.remove(flow)
    elif fault == 'duplicate-result':
        rows.insert(place + 1, dict(result, uuid='extra'))
    elif fault == 'duplicate-flow':
        flow['records'] *= 2
    elif fault == 'missing-end':
        rows.pop()
    elif fault == 'extra-row':
        rows.append(work(rows)[1])
    elif fault == 'flow-first':
        rows[place:place + 2] = [flow, result]
    elif fault == 'result-copy':
        rows[place] = dict(type='api-request-blob', copy=result)
    elif fault == 'extra-work':
        rows.insert(later, dict(type='queue-operation', operation='enqueue', content='other'))
    elif fault == 'wrong-error':
        rows = sidechain(widths=(3,), error=True)
    elif fault == 'status':
        rows.insert(later, dict(result, type='attachment', uuid='status', attachment=dict(type='task_status')))
    elif fault == 'watch':
        call['message']['content'] = [invocation('fetch-1', 'Bash', command='qd inbox --wait',
                                                run_in_background=True)]
    elif fault == 'unknown':
        rows.insert(later, dict(type='unknown'))
    held(tmp_path, parent(), rows)


@pytest.mark.parametrize('fault', ['short-batch', 'mixed-widths', 'wrong-order', 'late', 'two-early',
                                    'earlier-single', 'missing-last', 'duplicate-last', 'same-id'])
def test_only_the_first_item_of_four_can_precede_its_return(tmp_path, fault):
    actions = deepcopy(FOUR)
    widths = [3] * 8
    batch = actions.index([4, 5, 6, 7])
    if fault == 'short-batch':
        actions[batch:batch + 1] = [[4, 5], [6, 7]]
    elif fault == 'mixed-widths':
        widths[4] = 1
    elif fault == 'wrong-order':
        actions[batch].reverse()
    elif fault == 'late':
        actions.insert(batch, actions.pop())
    elif fault == 'two-early':
        actions.append(actions.pop(actions.index(-7)))
    elif fault == 'earlier-single':
        actions[-3], actions[-2] = actions[-2], actions[-3]
    elif fault == 'missing-last':
        actions.pop()
    elif fault == 'duplicate-last':
        actions.append(-4)
    elif fault == 'same-id':
        actions[batch][0] = 5
    held(tmp_path, parent(8), sidechain(actions, widths))


@pytest.mark.parametrize('fault', ['duplicate-owner', 'extra-child', 'partial', 'bad-row', 'reopen',
                                    'duplicate-root', 'root-partial', 'root-flow'])
def test_new_evidence_revokes_proof_without_changing_the_other_record(tmp_path, fault):
    root, rows = parent(), sidechain()
    path, child = records(tmp_path, root, rows)
    assert idle.check(claude.state(path)) is None
    if fault == 'duplicate-owner':
        write(path, parent(call='other-call'), 'a')
    elif fault == 'extra-child':
        write(child.with_name('agent-other.jsonl'), sidechain(child='other'))
    elif fault == 'partial':
        child.write_bytes(child.read_bytes()[:-1])
    elif fault == 'bad-row':
        child.write_bytes(b'{\n' + child.read_bytes())
    elif fault == 'reopen':
        write(child, [rows[0]], 'a')
    elif fault == 'duplicate-root':
        write(path, [root[2]], 'a')
    elif fault == 'root-partial':
        path.write_bytes(path.read_bytes()[:-1])
    elif fault == 'root-flow':
        write(path, [work(rows)[4]], 'a')
    assert claude.state(path).pending_tools is None


def test_a_child_end_does_not_settle_the_roots_call(tmp_path):
    root = parent()
    other = invocation('other', 'Read', path='synthetic')
    root.insert(3, row('assistant', 100, uuid='another-use',
                       message=dict(role='assistant', stop_reason='tool_use', content=[other])))
    path, _ = records(tmp_path, root, sidechain())
    state = claude.state(path)
    assert state.pending_tools == ('Read',) and idle.check(state).dimension == 'tools-pending'


def test_one_owner_per_fetch_across_distinct_children(tmp_path):
    root = parent()
    _, use, result, _ = parent(child='sibling', call='second-call')
    root.insert(2, use)
    root.insert(4, result)
    path, first = records(tmp_path, root, sidechain())
    second = first.with_name('agent-sibling.jsonl')
    write(second, sidechain(child='sibling', prefix='another'))
    assert idle.check(claude.state(path)) is None
    write(second, sidechain(child='sibling'))
    assert claude.state(path).pending_tools is None


@pytest.mark.parametrize('actions,widths', [
    ([1, 2, -2, [2], -1, [1]], (3, 1)),
    (INTERLEAVED, (1, 3)),
    ([1, -1, [1], *CONTINUE, 2, -2, [2]], (1, 3)),
    ([1, 2, -2, [2], -1, [1], *CONTINUE, 3, -3, [3]], (1, 3, 1)),
    (['thinking', 1, -1, 2, -2, 3, -3, [1, 2, 3], 4, -4, [4]], (1, 1, 1, 3)),
    ([1, 2, -2, 3, -3, 4, -4, [1, 2, 3, 4], -1], (3,) * 4),
    ([*SINGLE, *CONTINUE, 2, -2, [2], 3, -3, 4, -4, 5, -5, [3, 4, 5]], (1, 3, 1, 1, 1)),
])
def test_fetches_settle_by_identity_across_different_sequences(tmp_path, actions, widths):
    path, _ = records(tmp_path, parent(len(widths)), sidechain(actions, widths))
    state = claude.state(path)
    assert state.pending_tools == () and state.active_tools == () and idle.check(state) is None


@pytest.mark.parametrize('actions,widths', [
    ([1, -1, *CONTINUE, 2, [1], -2, [2]], (1, 3)),
    ([1, 2, -2, [2], *CONTINUE, 3, -1, [1], -3, [3]], (1, 3, 1)),
    ([1, 2, -2, 3, -3, 4, -4, [1, 2, 3, 4], *CONTINUE, 5, -1, -5, [5]], (3,) * 5),
    ([*SINGLE, *CONTINUE, 2, -2, *CONTINUE, 3, [2], -3, [3]], (1, 1, 1)),
])
def test_each_group_must_settle_before_its_context(tmp_path, actions, widths):
    # Every call has both a return and a flow item by the end of the file.
    held(tmp_path, parent(len(widths)), sidechain(actions, widths))


@pytest.mark.parametrize('change', ['single-counter', 'no-slugs'])
def test_singleton_width_and_consistent_slug_presence_are_independent(tmp_path, change):
    rows = sidechain()
    if change == 'single-counter':
        work(rows)[4]['records'][0]['web'] = [[1]]
    else:
        for entry in rows:
            if entry['type'] == 'attachment':
                entry.pop('slug')
    path, _ = records(tmp_path, parent(), rows)
    assert idle.check(claude.state(path)) is None


@pytest.mark.parametrize('actions,widths', [
    ([-1, 1, [1]], (3,)),
    ([1, -1, [2], 2, -2, [1]], (1, 3)),
    ([*SINGLE, 2, -2, [1], [2]], (1, 3)),
    ([*SINGLE, 2, -2, [2], 3, -3, [3], 4, -4, [4], 5], (1,) * 5),
    ([1, 2, -2, 3, -3, 4, -4, [1, 2, 3, 4]], (3,) * 4),
    ([1, -1, 2, 3, -3, 4, -4, [1, 2, 3, 4], -2], (3,) * 4),
    ([1, -1, 2, -2, 3, -3, [1, 2, 3]], (3,) * 3),
    ([1, -1, 2, -2, 3, -3, 4, -4, [1, 2, 4], [3]], (1,) * 4),
    ([1, -1, 2, -2, 3, [1, 2, 3], -3], (1,) * 3),
    ([1, 2, -2, 3, -3, 4, -4, [1, 2, 3, 4], -1], (1,) * 4),
])
def test_call_result_and_flow_membership_are_checked_separately(tmp_path, actions, widths):
    held(tmp_path, parent(len(widths)), sidechain(actions, widths))


def test_completed_call_id_cannot_be_reused_with_new_links(tmp_path):
    rows = sidechain(INTERLEAVED, (1, 3))
    first, second = [entry for entry in rows if entry.get('uuid') in ('fetch-1-use', 'fetch-2-use')]
    second['message']['content'][0]['id'] = first['message']['content'][0]['id']
    held(tmp_path, parent(2), rows)


def test_early_item_requires_the_measured_response(tmp_path):
    rows = sidechain(FOUR, (3,) * 8)
    delayed = next(entry for entry in rows if entry.get('uuid') == 'fetch-4-reply')
    delayed['message']['content'][0]['is_error'] = True
    delayed['toolUseResult'] = 'example error'
    held(tmp_path, parent(8), rows)


@pytest.mark.parametrize('actions', [
    ['text', *SINGLE], ['thinking', 'thinking', *SINGLE], ['thinking', 'text', *SINGLE],
    [1, 'thinking', -1, [1]], [1, -1, 'text', [1]], [*SINGLE, 'thinking', 'text'],
    ['context', *SINGLE], [*SINGLE, 'context'], [*SINGLE, *CONTINUE],
    [*SINGLE, 'context', 2, -2, [2]], [*SINGLE, 'context', 'thinking', 2, -2, [2]],
    [*SINGLE, 'context', 'text', 'thinking', 2, -2, [2]],
    [*SINGLE, 'thinking', 'text', 2, -2, [2]], [1, *CONTINUE, 2, -2, [2], -1, [1]],
    [1, -1, *CONTINUE, [1], 2, -2, [2]],
])
def test_context_and_continuations_cannot_split_or_replace_work(tmp_path, actions):
    count = 2 if 2 in actions else 1
    held(tmp_path, parent(count), sidechain(actions, (3,) * count))


def test_an_async_launch_does_not_gain_the_local_exception(tmp_path):
    root = parent()
    root[2]['toolUseResult'] = dict(agentId=CHILD, status='async_launched', isAsync=True, outputFile='sample')
    held(tmp_path, root, sidechain())


def test_copies_do_not_create_events_or_replace_missing_results(tmp_path):
    root, rows = parent(), sidechain()
    call, result = work(rows)[2:4]
    root[2]['toolUseResult']['content'].append(dict(type='text', text='sample'))
    root.insert(2, dict(type='api-request-blob', sessionId=SESSION, hash='a' * 64, message=root[2]['message']))
    copies = [entry for entry in rows if entry['type'] == 'api-request-blob']
    copies[-1]['message'] = result['message']
    path, child = records(tmp_path, root, rows)
    assert idle.check(claude.state(path)) is None
    rows.remove(result)
    attachment(rows, 'prompt_snapshot', 1)['parentUuid'] = call['uuid']
    write(child, rows)
    assert claude.state(path).pending_tools is None


def test_the_same_association_is_required_on_incremental_reads(tmp_path):
    root, rows = parent(), sidechain()
    path, child = records(tmp_path, root[:2], None)
    assert claude.state(path).pending_tools == ('Agent',)
    write(path, root[2:], 'a')
    assert claude.state(path).pending_tools is None
    write(child, rows[:-1])
    assert claude.state(path).pending_tools is None
    write(child, rows[-1:], 'a')
    assert idle.check(claude.state(path)) is None


@pytest.mark.parametrize('name,field,value', [
    ('environment', 'attachment.snapshot', []),
    ('model', 'attachment.identity', 'sample'),
    ('session_context', 'attachment.context', []),
    ('date', 'attachment.date', 1),
    ('credential_org', 'attachment.organizationUuid', {}),
    ('remote_session_change', 'attachment.managedPr', 0),
    ('remote_session_change', 'attachment.sendUserFileHint', 1),
    ('remote_session_change', 'renderedBesideToolResult', False),
    ('prompt_snapshot', 'attachment.systemPrompt', ['sample'] * 3),
    ('prompt_snapshot', 'attachment.reminderFold', 1),
    ('mcp_instructions_delta', 'attachment.addedBlocks', ['sample', 'sample']),
    ('mcp_instructions_delta', 'attachment.addedNames', ['sample', 'sample', {}]),
    ('mcp_instructions_delta', 'attachment.removedNames', ['sample']),
    ('total_tokens_reminder', 'attachment.text', None),
    ('total_tokens_reminder', 'attachment.type', 'watch'),
    ('total_tokens_reminder', 'attachment.type', 'task_status'),
    ('total_tokens_reminder', 'attachment.taskId', 'unsettled'),
    ('total_tokens_reminder', 'attachment.extra', False),
    ('total_tokens_reminder', 'sourceToolAssistantUUID', 'other'),
    ('total_tokens_reminder', 'dataFlowOn', 1),
    ('total_tokens_reminder', 'version', '2.1.351'),
    ('total_tokens_reminder', 'agentId', 'another'),
    ('total_tokens_reminder', 'parentUuid', 'initial'),
    ('total_tokens_reminder', 'rendered', []),
    ('total_tokens_reminder', 'rendered', [dict(content='sample', extra=True)]),
    ('total_tokens_reminder', 'renderedRole', 'user'),
    ('session_context', 'renderedRole', 'synthetic-role'),
    ('session_context', 'renderedBesideToolResult', True),
    ('credential_org', 'rendered', [dict(content='sample')]),
    ('model', 'slug', None),
])
def test_exact_context_envelopes(tmp_path, name, field, value):
    rows = sidechain()
    entry = attachment(rows, name)
    *keys, last = field.split('.')
    for key in keys:
        entry = entry[key]
    entry[last] = value
    held(tmp_path, parent(), rows)


@pytest.mark.parametrize('fault', [
    'bare-unknown', 'hidden-watch', 'missing-slug', 'missing-role', 'missing-rendering',
    'short-instead-of-long', 'wrong-tools', 'extra-snapshot', 'missing-reminder', 'misplaced-reminder',
    'out-of-order', 'empty-flow-moved', 'missing-request', 'extra-request', 'attachment-time',
])
def test_only_the_measured_context_at_its_own_place_is_inert(tmp_path, fault):
    rows = sidechain()
    reminder = attachment(rows, 'total_tokens_reminder')
    delta = attachment(rows, 'mcp_instructions_delta')
    short, long = [attachment(rows, 'prompt_snapshot', i) for i in range(2)]
    if fault == 'bare-unknown':
        short['attachment'] = dict(type='unknown')
    elif fault == 'hidden-watch':
        long['attachment'] = dict(type='background_watch', status='running')
    elif fault == 'missing-slug':
        reminder.pop('slug')
    elif fault == 'missing-role':
        reminder.pop('renderedRole')
    elif fault == 'missing-rendering':
        reminder.pop('rendered')
    elif fault == 'short-instead-of-long':
        long['attachment'] = short['attachment']
    elif fault == 'wrong-tools':
        long['attachment']['tools'] = ['other']
    elif fault == 'extra-snapshot':
        extra = dict(long, uuid='additional', parentUuid=long['uuid'])
        rows.insert(rows.index(delta), extra)
        delta['parentUuid'] = extra['uuid']
    elif fault == 'missing-reminder':
        rows.remove(reminder)
        rows[-2]['parentUuid'] = delta['uuid']
    elif fault == 'misplaced-reminder':
        delta['attachment'], reminder['attachment'] = reminder['attachment'], delta['attachment']
    elif fault == 'out-of-order':
        first, second = attachment(rows, 'environment'), attachment(rows, 'model')
        first['attachment'], second['attachment'] = second['attachment'], first['attachment']
    elif fault == 'empty-flow-moved':
        empty = work(rows)[1]
        rows.remove(empty)
        rows.insert(1, empty)
    elif fault == 'missing-request':
        rows.pop(-3)
    elif fault == 'extra-request':
        rows.insert(-2, dict(type='api-request'))
    elif fault == 'attachment-time':
        reminder['timestamp'] = long['timestamp']
    held(tmp_path, parent(), rows)


@pytest.mark.parametrize('fault', [
    'different-thinking-parent', 'different-text-parent', 'reused-id', 'prior-user-id', 'empty-id', 'same-uuid',
    'early-thinking', 'same-thinking-time', 'same-text-time', 'interposed-copy', 'interposed-attachment',
    'interposed-flow', 'extra-work', 'after-end', 'second-end',
])
def test_only_a_fresh_adjacent_end_on_the_final_reminder_closes_the_child(tmp_path, fault):
    rows = sidechain()
    thinking, text = rows[-2:]
    reminder = attachment(rows, 'total_tokens_reminder')
    if fault == 'different-thinking-parent':
        thinking['parentUuid'] = work(rows)[3]['uuid']
    elif fault == 'different-text-parent':
        text['parentUuid'] = reminder['uuid']
    elif fault in ('reused-id', 'empty-id'):
        prior = work(rows)[2]['message']['id']
        thinking['message']['id'] = text['message']['id'] = prior if fault == 'reused-id' else ''
    elif fault == 'prior-user-id':
        rows[0]['message']['id'] = thinking['message']['id']
    elif fault == 'same-uuid':
        text['uuid'] = thinking['uuid']
    elif fault == 'early-thinking':
        thinking['timestamp'] = work(rows)[3]['timestamp']
    elif fault == 'same-thinking-time':
        thinking['timestamp'] = reminder['timestamp']
    elif fault == 'same-text-time':
        text['timestamp'] = thinking['timestamp']
    elif fault == 'interposed-copy':
        rows.insert(-1, dict(type='api-request-blob'))
    elif fault == 'interposed-attachment':
        rows.insert(-1, dict(reminder, uuid='later', parentUuid=thinking['uuid'], timestamp=thinking['timestamp']))
        text['parentUuid'] = 'later'
    elif fault == 'interposed-flow':
        rows.insert(-1, work(rows)[1])
    elif fault == 'extra-work':
        rows.insert(-2, dict(type='queue-operation', operation='enqueue', content='other'))
    elif fault == 'after-end':
        rows.append(dict(type='api-request-blob'))
    elif fault == 'second-end':
        for part in (thinking, text):
            extra = deepcopy(part)
            extra.update(uuid='next-' + part['uuid'], parentUuid=rows[-1]['uuid'],
                         timestamp=(START + timedelta(seconds=len(rows) + 2)).isoformat())
            extra['message']['id'] = 'second'
            rows.append(extra)
    held(tmp_path, parent(), rows)


def test_context_does_not_need_copies_or_equal_instruction_lists(tmp_path):
    rows = [entry for entry in sidechain() if entry['type'] != 'api-request-blob']
    delta = attachment(rows, 'mcp_instructions_delta')['attachment']
    delta['addedBlocks'] = ['other'] * 4
    attachment(rows, 'model')['renderedRole'] = 'another-non-user-role'
    path, child = records(tmp_path, parent(), rows)
    assert idle.check(claude.state(path)) is None
    attachment(rows, 'model')['parentUuid'] = 'initial'
    write(child, rows)
    assert claude.state(path).pending_tools is None


def test_copy_limits_apply_to_each_request_gap(tmp_path):
    rows = sidechain()
    copy = dict(type='api-request-blob')
    rows.insert(-3, copy)
    path, _ = records(tmp_path, parent(), rows)
    assert idle.check(claude.state(path)) is None
    held(tmp_path, parent(), rows[:-3] + [copy] + rows[-3:])
    first = next(i for i, entry in enumerate(rows) if entry['type'] == 'api-request')
    held(tmp_path, parent(), rows[:first] + [copy] + rows[first:])


def test_delayed_return_must_still_link_to_its_own_call(tmp_path):
    rows = sidechain(FOUR, (3,) * 8)
    results = [entry for entry in rows if 'toolUseResult' in entry]
    last = results[-1]
    last['parentUuid'] = last['sourceToolAssistantUUID'] = results[-2]['uuid']
    held(tmp_path, parent(8), rows)
