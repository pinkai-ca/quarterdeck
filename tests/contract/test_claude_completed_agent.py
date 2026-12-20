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
INTERLEAVED = [1, -1, 2, [1], -2, [2]]
THREE = [1, -1, 2, -2, 3, -3, 4, [1, 2, 3], -4, [4]]
FOUR = [1, -1, 2, 3, [1], -2, [2], -3, [3],
        4, 5, -5, 6, -6, 7, -7, 8, [4, 5, 6, 7], -8, [8], -4]


def sidechain(actions=SINGLE, widths=(3,), *, error=False, child=CHILD, prefix='fetch'):
    rows = []

    def append(kind, uuid, parent, **fields):
        entry = row(kind, len(rows) + 2, uuid=uuid, parentUuid=parent, **fields)
        entry.update(isSidechain=True, agentId=child)
        rows.append(entry)

    def flow(items):
        rows.append(dict(type='data-flow-records', v=1, agentId=child, sessionId=SESSION, records=items))

    append('user', 'initial', None, message=dict(role='user', content='sample'))
    flow([])
    previous = 'initial'
    for action in actions:
        if isinstance(action, list):
            flow([dict(tool_name='WebFetch', tool_use_id=f'{prefix}-{number}', web=[[0] * widths[number - 1]])
                  for number in action])
            continue
        call = f'{prefix}-{abs(action)}'
        uuid = call + '-use'
        if action > 0:
            block = invocation(call, 'WebFetch', prompt='sample', url='https://example.invalid/')
            append('assistant', uuid, previous, message=dict(role='assistant', stop_reason='tool_use', content=[block]))
        else:
            block = reply(call, 'sample')
            mirror = dict(bytes=1, code=200, codeText='example', durationMs=1, result='sample', url='sample')
            if error:
                block['is_error'] = True
                mirror = 'example error'
            append('user', call + '-reply', uuid, sourceToolAssistantUUID=uuid, toolUseResult=mirror,
                   message=dict(role='user', content=[block]))
        previous = rows[-1]['uuid']
    for part in [dict(type='thinking', thinking='sample'), dict(type='text', text='done')]:
        append('assistant', part['type'], previous, message=dict(role='assistant', id='end', stop_reason='end_turn',
                                                               content=[part]))
        previous = part['type']
    return rows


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
    (SINGLE + [2, -2, [2], 3, -3, [3]], (1, 1, 1), False),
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
    (4, 'records.0.web', [[1, 2]]), (4, 'records.0.web', [[1]]), (4, 'records.0.web', [[1], [2]]),
    (5, 'message.id', 'other'), (6, 'message.stop_reason', 'tool_use'), (6, 'isApiErrorMessage', True),
    (6, 'timestamp', START.isoformat()), (6, 'timestamp', (START + timedelta(days=1)).isoformat()),
])
def test_child_near_misses_hold(tmp_path, index, field, value):
    rows = sidechain()
    item = rows[index]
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
    if fault == 'missing-result':
        rows.pop(3)
        rows[-2]['parentUuid'] = rows[2]['uuid']
    elif fault == 'missing-flow':
        rows.pop(4)
    elif fault == 'duplicate-result':
        rows.insert(4, dict(rows[3], uuid='extra'))
    elif fault == 'duplicate-flow':
        rows[4]['records'] *= 2
    elif fault == 'missing-end':
        rows.pop()
    elif fault == 'extra-row':
        rows.append(rows[1])
    elif fault == 'flow-first':
        rows[3], rows[4] = rows[4], rows[3]
    elif fault == 'result-copy':
        rows[3] = dict(type='api-request-blob', copy=rows[3])
    elif fault == 'extra-work':
        rows.insert(5, dict(type='queue-operation', operation='enqueue', content='other'))
    elif fault == 'wrong-error':
        rows = sidechain(widths=(3,), error=True)
    elif fault == 'status':
        rows.insert(5, dict(rows[3], type='attachment', uuid='status', attachment=dict(type='task_status')))
    elif fault == 'watch':
        rows[2]['message']['content'] = [invocation('fetch-1', 'Bash', command='qd inbox --wait',
                                                   run_in_background=True)]
    elif fault == 'unknown':
        rows.insert(5, dict(type='unknown'))
    held(tmp_path, parent(), rows)


@pytest.mark.parametrize('fault', ['short-batch', 'mixed-widths', 'wrong-order', 'late', 'two-early',
                                    'earlier-single', 'missing-last', 'duplicate-last', 'same-id'])
def test_only_one_measured_batch_can_precede_a_return(tmp_path, fault):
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
        write(path, [rows[4]], 'a')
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


def test_a_three_item_batch_follows_the_fourth_start(tmp_path):
    actions = [1, -1, 2, -2, 3, -3, [1, 2, 3], 4, -4, [4]]
    held(tmp_path, parent(4), sidechain(actions, (1, 1, 1, 3)))


def test_interleaved_widths_cannot_be_exchanged(tmp_path):
    held(tmp_path, parent(2), sidechain(INTERLEAVED, (1, 3)))


def test_an_async_launch_does_not_gain_the_local_exception(tmp_path):
    root = parent()
    root[2]['toolUseResult'] = dict(agentId=CHILD, status='async_launched', isAsync=True, outputFile='sample')
    held(tmp_path, root, sidechain())


def test_copies_do_not_create_events_or_replace_missing_results(tmp_path):
    root, rows = parent(), sidechain()
    root[2]['toolUseResult']['content'].append(dict(type='text', text='sample'))
    root.insert(2, dict(type='api-request-blob', sessionId=SESSION, hash='a' * 64, message=root[2]['message']))
    rows.insert(3, dict(type='api-request-blob', sessionId=SESSION, hash='b' * 64, message=rows[3]['message']))
    path, child = records(tmp_path, root, rows)
    assert idle.check(claude.state(path)) is None
    rows.pop(4)
    rows[-2]['parentUuid'] = rows[2]['uuid']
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
