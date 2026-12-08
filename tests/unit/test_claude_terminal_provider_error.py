"""Generated records for the interactive Claude API-error endings."""

from dataclasses import replace
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import follow, idle, output_limit, record_follow, status_snapshot, turn_failure, watch
from quarterdeck.harness import claude, claude_record, json_record
from quarterdeck.harness.claude_background import COST_STATE_KEYS
from quarterdeck.harness.types import Join
from quarterdeck.seat import Seat


SESSION = 'generated-session'
VERSION = '2.1.331'
START = '2032-01-02T03:04:00Z'
FAILED = '2032-01-02T03:04:10Z'
AFTER = '2032-01-02T03:04:11Z'


def root(kind, uuid, parent, timestamp, **fields):
    return dict(type=kind, uuid=uuid, parentUuid=parent, timestamp=timestamp, sessionId=SESSION,
                version=VERSION, isSidechain=False, **fields)


def write(record, *rows):
    with record.open('a', encoding='utf-8') as stream:
        for row in rows:
            stream.write(json.dumps(row) + '\n')


def incident(form):
    prompt = root('user', 'prompt', None, START, message=dict(role='user', content='Generated prompt.'))
    if form == 'http':
        prior = [root('assistant', 'call', 'prompt', START, message=dict(
            role='assistant', model='example', content=[dict(type='tool_use', id='toolu_Generated', name='Read', input={})])),
            root('user', 'result', 'call', START, message=dict(
                role='user', content=[dict(type='tool_result', tool_use_id='toolu_Generated', content='Generated result.')]))]
        fields = dict(apiErrorStatus=522, failedResponseHadNoToolCall=True)
    else:
        prior = [root('assistant', 'partial', 'prompt', START, message=dict(
            role='assistant', model='example', stop_reason='end_turn',
            content=[dict(type='text', text='Generated partial response.')]))]
        fields = dict(apiError='connection_failed', streamCutCause='stale_connection', truncatedAfterOutput=True)
    error = root('assistant', 'error', prior[-1]['uuid'], FAILED, session_id=SESSION, entrypoint='cli',
                 madeBy='model', userType='external', isApiErrorMessage=True, error='server_error', **fields,
                 message=dict(role='assistant', type='message', model='<synthetic>', id='synthetic-error',
                              stop_reason='stop_sequence', stop_sequence='', stop_details=None, diagnostics=None,
                              usage=dict(input_tokens=0, output_tokens=0, cache_creation_input_tokens=0,
                                         cache_read_input_tokens=0),
                              content=[dict(type='text', text='Generated error body.')]))
    return [prompt, *prior, error]


def bookkeeping():
    cost = dict.fromkeys(COST_STATE_KEYS, 0)
    cost.update(type='cost-state', sessionId=SESSION, modelUsage={}, hasUnknownModelCost=False)
    history = {'type': 'file-history-snapshot', 'messageId': 'error', 'snapshot': {}}
    return [dict(type='last-prompt', sessionId=SESSION, leafUuid='error', lastPrompt='Generated prompt.'),
            dict(type='data-flow-records', sessionId=SESSION, v=1, records=[]), cost,
            dict(type='tools-used', sessionId=SESSION, tools=['Read']),
            dict(history, isSnapshotUpdate=False), dict(history, isSnapshotUpdate=True)]


def assert_failure(state, turns, form):
    assert state.turn_open is False
    assert state.turns == len(turns) == 1
    assert state.completed_turns == tuple(turns)
    turn, = turns
    assert turn.successful is False and turn.ended.isoformat() == FAILED.replace('Z', '+00:00')
    assert turn.failure == state.failure and state.failure.kind == 'provider error'
    assert turn.end_reason == ('server_error' if form == 'http' else 'connection_failed')
    assert state.failure.code == turn.end_reason
    expected = '522' if form == 'http' else 'mid-response'
    assert expected in state.failure.message
    assert state.ended_at_limit is None and state.walls == ()


@pytest.mark.parametrize('compatibility', [False, True], ids=['streamed', 'whole-file'])
@pytest.mark.parametrize('form', ['http', 'connection'])
def test_failed_tail_matches_each_cold_read(tmp_path, monkeypatch, compatibility, form):
    live = tmp_path / SESSION / f'{SESSION}.jsonl'
    live.parent.mkdir()
    rows = incident(form)
    if compatibility:
        monkeypatch.setattr(claude_record, 'ROW_BYTES', 2048)
        rows.insert(1, dict(type='file-history-snapshot', message={'content': 'x' * 2048}))
    terminal_index = len(rows) - 1
    if form == 'http':
        rows.extend(bookkeeping())
    rows.append(dict(type='system', subtype='api_error', timestamp=AFTER, retryAttempt=1, maxRetries=3, retryInMs=5))
    streamed_reader = None
    for index, entry in enumerate(rows):
        write(live, entry)
        state, turns = claude.read(live)
        assert state.projection_usage.compatibility is (compatibility and index > 0)
        if not compatibility:
            reader, _, _ = json_record._snapshots[live].readers[claude._Reader]
            if streamed_reader is None:
                streamed_reader = reader
            assert reader is streamed_reader
        cold = tmp_path / str(index) / live.name
        cold.parent.mkdir()
        write(cold, *rows[:index + 1])
        whole, whole_turns = claude.read(cold)
        assert replace(state, last_write=whole.last_write) == whole
        assert turns == whole_turns
        if terminal_index <= index < len(rows) - 1:
            assert_failure(state, turns, form)
        else:
            assert state.failure is None and not state.completed_turns
            if index >= terminal_index:
                assert state.turn_open is True


@pytest.mark.parametrize('change', [
    {'version': '2.1.332'}, {'entrypoint': 'sdk'}, {'session_id': 'different'}, {'isSidechain': True},
    {'madeBy': 'other'}, {'parentUuid': 'unlinked'}, {'error': 'unknown'}, {'apiErrorIsTransient': True},
    {'quotaLimits': {}}, {'apiErrorStatus': 529}, {'apiErrorStatus': 522.0}, {'failedResponseHadNoToolCall': False},
    {'error': 'rate_limit', 'apiError': 'usage_limit_reached', 'apiErrorStatus': 429},
])
def test_nearby_http_envelopes_stay_open(tmp_path, change):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = incident('http')
    write(record, *prior, dict(error, **change))
    state, turns = claude.read(record)
    assert state.turn_open is True and state.failure is None and not turns


@pytest.mark.parametrize(('status', 'detail'), [
    (503, 'The provider returned HTTP 503.'), (None, 'The provider reported a server error.'),
])
def test_the_native_http_error_shape_concludes_with_or_without_its_status(tmp_path, status, detail):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = incident('http')
    if status is None:
        del error['apiErrorStatus']
    else:
        error['apiErrorStatus'] = status
    write(record, *prior, error)
    state, turns = claude.read(record)
    assert state.turn_open is False and state.failure.message == detail
    assert turns[0].end_reason == 'server_error' and turns[0].successful is False


def test_a_system_retry_keeps_the_turn_open_until_the_final_assistant_error(tmp_path):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = incident('http')
    retry = dict(type='system', subtype='api_error', level='error', error={'status': 522},
                 retryInMs=500, retryAttempt=1, maxRetries=2, source='request_retry', timestamp=FAILED)
    write(record, *prior, retry)
    state, turns = claude.read(record)
    assert state.turn_open is True and state.failure is None and not turns
    write(record, error)
    assert_failure(*claude.read(record), 'http')


@pytest.mark.parametrize('change', [
    {'apiError': 'computer_slept'}, {'streamCutCause': 'network_down'}, {'truncatedAfterOutput': False},
    {'failedResponseHadNoToolCall': False}, {'apiErrorStatus': None},
])
def test_nearby_connection_errors_stay_open(tmp_path, change):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = incident('connection')
    write(record, *prior, dict(error, **change))
    state, turns = claude.read(record)
    assert state.turn_open is True and state.failure is None and not turns


@pytest.mark.parametrize('kind', ['known-queue', 'textless-queue', 'tool', 'earlier-error'])
def test_existing_work_holds_the_terminal_error(tmp_path, kind):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = incident('http')
    if kind == 'tool':
        pending = root('assistant', 'pending', 'call', START, message=dict(
            role='assistant', model='example', content=[dict(type='tool_use', id='toolu_Pending', name='Write', input={})]))
        prior.insert(-1, pending)
        prior[-1]['parentUuid'] = 'pending'
    elif kind == 'earlier-error':
        prior.insert(1, dict(error, uuid='unproved', error='unknown', parentUuid='prompt'))
    else:
        queued = dict(type='queue-operation', operation='enqueue', timestamp=START, sessionId=SESSION)
        if kind == 'known-queue':
            queued['content'] = 'Queued generated prompt.'
        prior.append(queued)
    write(record, *prior, error)
    state, turns = claude.read(record)
    assert state.turn_open is True and state.failure is None and not turns
    if kind == 'tool':
        assert state.pending_tools == ('Write',)
    elif kind.endswith('-queue'):
        assert state.queued


@pytest.mark.parametrize('later', [
    {'type': 'unmeasured-bookkeeping'}, {'type': 'tools-used', 'sessionId': SESSION, 'tools': [], 'timestamp': AFTER},
    {'type': 'tools-used', 'sessionId': SESSION, 'tools': {}},
    {'type': 'api-request', 'timestamp': AFTER},
    {'type': 'queue-operation', 'operation': 'enqueue', 'content': 'Generated work.', 'timestamp': AFTER},
    root('user', 'next-prompt', 'error', AFTER, message=dict(role='user', content='Generated next prompt.')),
    root('assistant', 'output', 'error', AFTER, message=dict(role='assistant', model='example',
                                                            content=[dict(type='text', text='Generated output.')])),
])
def test_any_later_work_voids_the_error_even_after_allowed_bookkeeping(tmp_path, later):
    record = tmp_path / f'{SESSION}.jsonl'
    write(record, *incident('http'), *bookkeeping())
    assert_failure(*claude.read(record), 'http')
    write(record, later, *bookkeeping())
    state, _ = claude.read(record)
    assert state.turn_open is True and state.failure is None and not state.completed_turns


@pytest.mark.parametrize('part', ['json', 'newline'])
def test_only_complete_terminal_and_bookkeeping_lines_count(tmp_path, part):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = incident('http')
    write(record, *prior)
    row = json.dumps(error)
    split = -6 if part == 'json' else len(row)
    with record.open('a', encoding='utf-8') as stream:
        stream.write(row[:split])
    assert claude.state(record).turn_open is True
    with record.open('a', encoding='utf-8') as stream:
        stream.write(row[split:] + '\n')
    assert_failure(*claude.read(record), 'http')
    with record.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(bookkeeping()[0]))
    assert claude.state(record).turn_open is True
    with record.open('a', encoding='utf-8') as stream:
        stream.write('\n')
    assert_failure(*claude.read(record), 'http')


def test_the_existing_watch_limit_tail_still_ends_at_its_first_later_row(tmp_path):
    from .test_claude_plan_limit_turn import SESSION as limit_session, generated_rows

    record = tmp_path / f'{limit_session}.jsonl'
    *prior, limit = generated_rows()
    write(record, *prior, limit)
    assert claude.state(record).ended_at_limit is True
    suffix = [dict(row, sessionId=limit_session) if 'sessionId' in row else row for row in bookkeeping()]
    suffix[0]['leafUuid'] = limit['uuid']
    suffix[-2]['messageId'] = suffix[-1]['messageId'] = limit['uuid']
    for row in suffix:
        write(record, row)
        state = claude.state(record)
        assert state.ended_at_limit is None and state.turn_open is True


@pytest.mark.parametrize('form', ['http', 'connection'])
def test_record_consumers_report_a_provider_failure_and_then_clear_it(tmp_path, monkeypatch, form):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = incident(form)
    write(record, *prior)
    seat = Mock(spec=Seat)
    seat.name = 'generated'
    seat.spec = SimpleNamespace(name=seat.name)
    seat.session = SimpleNamespace(human=False)
    seat.pane.return_value = SimpleNamespace(dead=False)
    seat.join.return_value = Join(record)
    seat.harness = claude.ClaudeHarness()
    seat.record.return_value = seat.lookup_record.return_value = record
    seat.launched.return_value = SimpleNamespace(pane='%1', pid=1, at=START)
    monkeypatch.setattr(follow, 'read_seat', lambda *_: seat)
    assert follow.observe(None, [seat.spec], None)[seat.name].turn_open is True
    write(record, error)
    state = record_follow.state(seat, record)
    assert seat.harness.state_for_relaunch(record, None) == state
    assert idle.check(state) is None
    assert seat.harness.closed_for_refresh(state, VERSION) is None
    assert follow.observe(None, [seat.spec], None)[seat.name].turn_open is False
    assert turn_failure.current(seat) == state.failure
    assert output_limit.reading(seat) is None
    activity = watch.activity(seat, datetime.fromtimestamp(record.stat().st_mtime, timezone.utc))
    assert activity.state == status_snapshot._public_activity(activity.state) == 'failed'
    assert state.failure.message in activity.detail and 'Generated error body.' not in activity.detail
    write(record, dict(type='system', subtype='api_error', timestamp=AFTER, retryAttempt=1))
    assert follow.observe(None, [seat.spec], None)[seat.name].turn_open is True
    assert turn_failure.current(seat) is None
