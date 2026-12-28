"""Synthetic native completion metadata, separate from response-call lifetimes."""
from copy import deepcopy
import json

import pytest

from quarterdeck import idle
from quarterdeck.harness import codex


AT = '2025-01-02T03:04:05+00:00'
ITEMS = [
    {'type': 'UserMessage', 'id': 'native-example', 'client_id': 'client-example',
     'content': [{'type': 'text', 'text': 'example', 'text_elements': []}]},
    {'type': 'AgentMessage', 'id': 'native-example', 'phase': 'commentary',
     'content': [{'type': 'Text', 'text': 'example'}]},
    {'type': 'Reasoning', 'id': 'native-example', 'raw_content': [], 'summary_text': []},
    {'type': 'CommandExecution', 'id': 'native-example', 'command': ['example'], 'cwd': '/example',
     'duration': {'secs': 0, 'nanos': 1}, 'exit_code': 0, 'parsed_cmd': [],
     'process_id': 'process-example', 'source': 'example', 'status': 'completed',
     'aggregated_output': ''},
    {'type': 'FileChange', 'id': 'native-example', 'changes': {}, 'status': 'completed',
     'stdout': '', 'stderr': ''},
]


def row(kind, payload):
    return {'type': kind, 'timestamp': AT, 'payload': payload}


def completed(item):
    return row('event_msg', {'type': 'item_completed', 'thread_id': 'thread-example',
                           'turn_id': 'turn-example', 'started_at_ms': 10, 'completed_at_ms': 20,
                           'item': deepcopy(item)})


def history(*middle):
    return [row('session_meta', {}), row('event_msg', {'type': 'task_started'}),
            row('response_item', {'type': 'message', 'role': 'user',
                                  'content': [{'type': 'input_text', 'text': 'example question'}]}),
            *middle, row('event_msg', {'type': 'task_complete'})]


def write(tmp_path, rows):
    path = tmp_path / 'synthetic.jsonl'
    path.write_text(''.join(json.dumps(value) + '\n' for value in rows))
    return path


@pytest.mark.parametrize('item', ITEMS, ids=lambda item: item['type'])
def test_measured_completion_metadata_retains_idle_evidence(tmp_path, item):
    state = codex.state(write(tmp_path, history(completed(item))))
    assert state.pending_tools == ()
    assert state.turn_open is False
    assert idle.check(state) is None


def test_failed_command_with_exit_code_is_terminal_metadata(tmp_path):
    item = dict(ITEMS[3], status='failed', exit_code=1)
    assert codex.state(write(tmp_path, history(completed(item)))).pending_tools == ()


def counted_message(*, phase='commentary', count=13):
    entry = completed(dict(ITEMS[1], phase=phase))
    entry['payload']['content_token_count'] = count
    return entry


@pytest.mark.parametrize(('phase', 'count'), [('commentary', 13), ('final_answer', 4)])
def test_172_agent_completion_count_is_metadata(tmp_path, phase, count):
    rows = history(counted_message(phase=phase, count=count))
    rows[0]['payload']['cli_version'] = '0.172.0'
    state = codex.state(write(tmp_path, rows))
    assert state.pending_tools == () and state.turn_open is False


@pytest.mark.parametrize('version', [None, '0.166.0', '0.172.1', '0.179.0', '0.180.1'])
def test_agent_completion_count_requires_the_measured_record_version(tmp_path, version):
    rows = history(counted_message())
    rows[0]['payload']['cli_version'] = version
    assert codex.state(write(tmp_path, rows)).pending_tools is None


@pytest.mark.parametrize('count', [True, None, -1, '13'])
def test_172_agent_completion_count_must_be_a_nonnegative_integer(tmp_path, count):
    rows = history(counted_message(count=count))
    rows[0]['payload']['cli_version'] = '0.172.0'
    assert codex.state(write(tmp_path, rows)).pending_tools is None


@pytest.mark.parametrize('version', ['0.172.0', '0.180.0'])
def test_count_admits_neither_other_items_nor_extra_fields(tmp_path, version):
    unknown_phase = counted_message(phase='future')
    command = completed(ITEMS[3])
    command['payload']['content_token_count'] = 1
    extra = counted_message()
    extra['payload']['other_count'] = 1
    for entry in (unknown_phase, command, extra):
        rows = versioned(version, entry)
        assert codex.state(write(tmp_path, rows)).pending_tools is None


@pytest.mark.parametrize('item', ITEMS, ids=lambda item: item['type'])
def test_native_completion_never_closes_response_call(tmp_path, item):
    call = row('response_item', {'type': 'function_call', 'call_id': 'call-example',
                                 'name': 'plain_echo', 'arguments': '{}'})
    rows = history(call, completed(item))
    path = write(tmp_path, rows)
    state = codex.state(path)
    assert state.pending_tools == ('plain_echo',)
    assert idle.check(state).dimension == 'tools-pending'
    # Only the matching response output can retire that call, including on cached append.
    with path.open('a') as stream:
        stream.write(json.dumps(row('response_item', {'type': 'function_call_output',
                                'call_id': 'call-example', 'output': 'example result'})) + '\n')
    assert codex.state(path).pending_tools == ()


def invalid_metadata():
    unknown = completed({'type': 'FutureExecution', 'id': 'native-example'})
    yield 'future-item', unknown
    for field, value in [('status', 'in_progress'), ('status', 'future'), ('exit_code', None),
                         ('exit_code', True), ('process_id', ''), ('duration', {'secs': 0}),
                         ('duration', {'secs': -1, 'nanos': 0}),
                         ('duration', {'secs': 0, 'nanos': 1_000_000_000}), ('command', [])]:
        yield 'command-' + field + '-' + str(value), completed(dict(ITEMS[3], **{field: value}))
    for field, value in [('item', []), ('thread_id', ''), ('turn_id', None),
                         ('started_at_ms', True), ('completed_at_ms', 9)]:
        entry = completed(ITEMS[0])
        entry['payload'][field] = value
        yield 'envelope-' + field, entry
    entry = completed(ITEMS[0])
    del entry['payload']['completed_at_ms']
    yield 'incomplete-envelope', entry
    entry = completed(ITEMS[0])
    entry['payload']['item']['content'][0]['type'] = 'future-content'
    yield 'unknown-user-content', entry
    yield 'malformed-agent-content', completed(dict(ITEMS[1], content=[None]))
    yield 'unmeasured-reasoning', completed(dict(ITEMS[2], summary_text=['example']))
    yield 'file-progress', completed(dict(ITEMS[4], status='in_progress'))
    entry = completed(ITEMS[3])
    entry['payload']['item']['future_execution'] = {}
    yield 'future-item-field', entry
    entry = completed(ITEMS[0])
    entry['timestamp'] = 'unreadable'
    yield 'unreadable-timestamp', entry


@pytest.mark.parametrize('label,entry', list(invalid_metadata()), ids=lambda value: value if isinstance(value, str) else None)
def test_unrecognized_or_progress_shapes_stay_unknown(tmp_path, label, entry):
    state = codex.state(write(tmp_path, history(entry)))
    assert state.pending_tools is None
    assert idle.check(state).dimension == 'tools-unknown'


def test_known_completion_does_not_repair_unknown_history(tmp_path):
    state = codex.state(write(tmp_path, history(row('event_msg', {'type': 'future-execution'}),
                                               completed(ITEMS[3]))))
    assert state.pending_tools is None


@pytest.mark.parametrize('version', ['0.166.0', '0.172.0'])
def test_paired_opaque_wrapper_and_native_completion_still_unknown(tmp_path, version):
    call = row('response_item', {'type': 'custom_tool_call', 'call_id': 'wrapper-example',
                                 'name': 'functions.exec', 'input': 'void 0'})
    output = row('response_item', {'type': 'custom_tool_call_output', 'call_id': 'wrapper-example',
                                  'output': [{'type': 'text', 'text': 'Script completed'}]})
    rows = history(call, completed(ITEMS[3]), output)
    rows[0]['payload']['cli_version'] = version
    if version == '0.172.0':
        rows.insert(-1, counted_message())
    state = codex.state(write(tmp_path, rows))
    assert state.pending_tools is None
    assert idle.check(state).dimension == 'tools-unknown'


def test_truncated_row_stays_unknown_and_unreadable_record_raises(tmp_path):
    path = write(tmp_path, history(completed(ITEMS[3])))
    with path.open('a') as stream:
        stream.write('{"type":')
    assert codex.state(path).pending_tools is None
    path.unlink()
    with pytest.raises(OSError):
        codex.state(path)


@pytest.mark.parametrize('cached', [False, True], ids=['initial-read', 'append'])
def test_unterminated_completion_needs_physical_line_end(tmp_path, cached):
    path = write(tmp_path, history())
    if cached:
        assert codex.state(path).pending_tools == ()
    with path.open('a') as stream:
        stream.write(json.dumps(completed(ITEMS[3])))
    assert codex.state(path).pending_tools is None
    with path.open('a') as stream:
        stream.write('\n')
    assert codex.state(path).pending_tools == ()


# ---- 0.177.1 on the subscription: auto reasoning summaries and counted agent messages (measured structure only) ----


def summarized(summary=('A generated summary line.',), raw=()):
    return completed(dict(ITEMS[2], summary_text=list(summary), raw_content=list(raw)))


def versioned(version, *middle):
    rows = history(*middle)
    rows[0]['payload']['cli_version'] = version
    return rows


def test_177_measured_completion_forms_are_metadata(tmp_path):
    """The measured turn's completions: reasoning with one summary, counted commentary and final answer."""
    rows = versioned('0.177.1', summarized(), counted_message(phase='commentary', count=7), completed(ITEMS[3]),
                     summarized(('Another generated line.',)), counted_message(phase='final_answer', count=3))
    state = codex.state(write(tmp_path, rows))
    assert state.pending_tools == () and state.turn_open is False and idle.check(state) is None


@pytest.mark.parametrize('version', [None, '0.166.0', '0.172.0', '0.177.0', '0.177.3', '0.180.0'])
def test_a_reasoning_summary_is_metadata_only_on_the_measured_version(tmp_path, version):
    assert codex.state(write(tmp_path, versioned(version, summarized()))).pending_tools is None


@pytest.mark.parametrize(('summary', 'raw'), [
    (('',), ()),  # an empty summary string
    (('line', ''), ()),
    ((1,), ()),  # not a string
    ((), ('raw reasoning text',)),  # raw reasoning, as a local model writes it
    (('line',), ('raw reasoning text',)),
], ids=['empty string', 'one empty of two', 'not a string', 'raw text', 'summary and raw text'])
def test_unmeasured_reasoning_forms_stay_unknown(tmp_path, summary, raw):
    assert codex.state(write(tmp_path, versioned('0.177.1', summarized(summary, raw)))).pending_tools is None


@pytest.mark.parametrize('version', ['0.177.1', '0.180.0'])
def test_counted_messages_keep_every_172_bound(tmp_path, version):
    missing_phase = counted_message()
    del missing_phase['payload']['item']['phase']
    for entry in (counted_message(phase='future'), counted_message(count=-1), counted_message(count=True),
                  counted_message(count='5'), missing_phase):
        assert codex.state(write(tmp_path, versioned(version, entry))).pending_tools is None


@pytest.mark.parametrize('version', ['0.177.1', '0.180.0'])
def test_code_mode_exec_stays_opaque_beside_measured_completions(tmp_path, version):
    """The measured turn ran its shell through the code-mode exec tool, with no structural link from its
    CommandExecution completion to the call: the run is not proved ended, and the tools stay unknown."""
    call = row('response_item', {'type': 'custom_tool_call', 'call_id': 'wrapper-example', 'status': 'completed',
                                 'name': 'exec', 'input': 'void 0'})
    output = row('response_item', {'type': 'custom_tool_call_output', 'call_id': 'wrapper-example',
                                  'output': [{'type': 'text', 'text': 'generated'}, {'type': 'text', 'text': 'x'}]})
    command = completed(dict(ITEMS[3], source='unified_exec_startup'))
    reasoning = [summarized()] if version == '0.177.1' else []
    rows = versioned(version, *reasoning, counted_message(), call, command, output,
                     counted_message(phase='final_answer'))
    state = codex.state(write(tmp_path, rows))
    assert state.pending_tools is None and idle.check(state).dimension == 'tools-unknown'


@pytest.mark.parametrize('version', ['0.177.1', '0.180.0'])
def test_two_completed_turns_with_counted_agent_messages(tmp_path, version):
    # Isolate the completions from the opaque calls tested above. Only the older
    # record has an empty Reasoning item before the second final answer.
    first = history(completed(ITEMS[0]), counted_message(), counted_message(phase='final_answer', count=5))
    reasoning = [summarized(())] if version == '0.177.1' else []
    second = history(completed(ITEMS[0]), *reasoning, counted_message(phase='final_answer', count=9))
    first[0]['payload'].update(cli_version=version, id='thread-example')
    for turn_id, rows in [('first', first), ('second', second)]:
        for entry in rows:
            if entry['type'] == 'event_msg':
                entry['payload']['turn_id'] = turn_id
    state, turns = codex.read(write(tmp_path, first + second[1:]))
    assert len(turns) == 2 and all(turn.successful for turn in turns)
    assert state.turn_open is False and state.pending_tools == () and idle.check(state) is None
