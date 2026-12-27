"""Generated records for the Claude turns a failed connection ends, in the two forms measured on 2.1.331.

Form A: retries that never reach the provider end in the failed-request envelope naming a connection failure. Its
two measured parents are the last context attachment of a typed prompt's first request and the result of a tool.
Form B: a reply cut off mid-stream, whose parent may be an assistant row of thinking alone. Every value is fictional.
"""

from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import follow, idle, record_follow, turn_failure
from quarterdeck.harness import claude, claude_record, json_record
from quarterdeck.harness.types import Join
from quarterdeck.seat import Seat

from .test_claude_terminal_provider_error import AFTER, FAILED, SESSION, START, VERSION, bookkeeping, incident, root, write

FORMS = ('typed', 'result', 'thinking')
OUTPUT = {'typed': False, 'result': None, 'thinking': True}
CONTEXT = (('session_context', dict(context=dict(userEmail='generated', gitStatus='generated'))),
           ('date', dict(date='2032-01-02')),
           ('credential_org', dict(organizationUuid='generated-organization')),
           ('prompt_snapshot', dict(systemPrompt=['Generated system prompt.'], reminderFold=False, systemTurns=True,
                                    toolChangeHeader=True, inlineTools=True, keptReminders=True,
                                    echoWireToolInputs=True, contextRendering='announced')))


def prompt():
    return root('user', 'prompt', None, START, message=dict(role='user', content='Generated prompt.'))


def context(parent='prompt', kinds=None):
    rows = []
    for kind, fields in CONTEXT if kinds is None else [item for name in kinds for item in CONTEXT if item[0] == name]:
        rows.append(root('attachment', f'context-{kind}', parent, START, session_id=SESSION,
                         attachment=dict(type=kind, **fields)))
        parent = rows[-1]['uuid']
    return rows


def envelope(parent, **fields):
    _, *_, error = incident('http')
    del error['apiErrorStatus'], error['failedResponseHadNoToolCall']
    return dict(error, parentUuid=parent, apiError='connection_failed', **fields)


def unreached(parent):
    return envelope(parent, failedResponseHadNoToolCall=True)


def form(name):
    """The measured rows of each form, its error last."""
    if name == 'typed':
        prior = [prompt(), *context()]
        return [*prior, unreached(prior[-1]['uuid'])]
    if name == 'result':
        *prior, _ = incident('http')  # a prompt, a tool call and its result
        return [*prior, unreached(prior[-1]['uuid'])]
    prior = [prompt(), root('assistant', 'thinking', 'prompt', START, message=dict(
        role='assistant', model='example', stop_reason='end_turn',
        content=[dict(type='thinking', thinking='Generated thinking.', signature='generated')]))]
    return [*prior, envelope('thinking', streamCutCause='stale_connection', truncatedAfterOutput=True)]


def measured_bookkeeping():
    """The untimed rows measured after each failure, the derived-from row included."""
    rows = bookkeeping()
    rows.insert(-2, dict(type='derived-from', sessionId=SESSION, v=1,
                         sessions=[dict(type='claude_code_session', id='generated-earlier', via='resume')]))
    return rows


def assert_failed(state, turns, name):
    assert state.turn_open is False and state.queued == () and state.pending_tools == ()
    turn, = turns
    assert state.completed_turns == (turn,) and turn.successful is False
    assert turn.ended.isoformat() == FAILED.replace('Z', '+00:00')
    failure = state.failure
    assert turn.failure == failure and failure.kind == 'provider error' and failure.code == 'connection_failed'
    assert turn.end_reason == 'connection_failed'
    assert failure.model_output is OUTPUT[name]
    assert failure.message == ('The provider connection was lost mid-response.' if name == 'thinking'
                               else claude.UNREACHED)
    assert getattr(state, 'error_hold', None) is None
    assert idle.check(state) is None


def assert_open(state, turns):
    assert state.turn_open is True and state.failure is None and not turns and not state.completed_turns


@pytest.mark.parametrize('compatibility', [False, True], ids=['streamed', 'whole-file'])
@pytest.mark.parametrize('name', FORMS)
def test_each_measured_form_ends_failed_on_every_read(tmp_path, monkeypatch, compatibility, name):
    live = tmp_path / SESSION / f'{SESSION}.jsonl'
    live.parent.mkdir()
    rows = form(name)
    if compatibility:
        monkeypatch.setattr(claude_record, 'ROW_BYTES', 2048)
        rows.insert(1, dict(type='file-history-snapshot', message={'content': 'x' * 2048}))
    error = len(rows) - 1
    rows.extend(measured_bookkeeping())
    rows.append(dict(type='system', subtype='api_error', timestamp=AFTER, retryAttempt=1, maxRetries=3, retryInMs=5))
    streamed = None
    for index, entry in enumerate(rows):
        write(live, entry)
        state, turns = claude.read(live)
        if not compatibility:
            reader, _, _ = json_record._snapshots[live].readers[claude._Reader]
            streamed = streamed or reader
            assert reader is streamed  # the cached appends are read by the one reader
        cold = tmp_path / str(index) / live.name
        cold.parent.mkdir()
        write(cold, *rows[:index + 1])
        whole, whole_turns = claude.read(cold)
        assert replace(state, last_write=whole.last_write) == whole and turns == whole_turns
        if error <= index < len(rows) - 1:
            assert_failed(state, turns, name)
        else:
            assert state.failure is None and not state.completed_turns
            assert state.turn_open is True


def test_the_earlier_connection_form_now_holds_across_the_measured_bookkeeping(tmp_path):
    record = tmp_path / f'{SESSION}.jsonl'
    write(record, *incident('connection'))
    for row in measured_bookkeeping():
        write(record, row)
        state, turns = claude.read(record)
        assert state.turn_open is False and state.failure.code == 'connection_failed'
        assert state.failure.model_output is True and turns[0].end_reason == 'connection_failed'


@pytest.mark.parametrize('change', [
    {'apiErrorStatus': 503}, {'truncatedAfterOutput': True}, {'truncatedAfterOutput': False},
    {'streamCutCause': 'stale_connection'}, {'streamWatchdogGaveUp': False}, {'apiErrorParams': {}},
    {'failedResponseHadNoToolCall': False}, {'apiError': 'computer_slept'}, {'apiErrorIsTransient': True},
    {'version': '2.1.358'}, {'version': '2.1.332'}, {'error': 'unknown'}, {'madeBy': 'other'}, {'entrypoint': 'sdk'},
    {'session_id': 'different'}, {'isSidechain': True}, {'quotaLimits': {}}, {'parentUuid': 'unlinked'},
])
@pytest.mark.parametrize('name', ['typed', 'result'])
def test_nearby_unreached_envelopes_stay_open(tmp_path, name, change):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = form(name)
    write(record, *prior, dict(error, **change))
    assert_open(*claude.read(record))


@pytest.mark.parametrize('change', [
    {'streamCutCause': 'network_down'}, {'truncatedAfterOutput': False}, {'failedResponseHadNoToolCall': True},
    {'apiErrorStatus': None}, {'version': '2.1.358'}, {'parentUuid': 'prompt'},
])
def test_nearby_cut_replies_stay_open(tmp_path, change):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = form('thinking')
    write(record, *prior, dict(error, **change))
    assert_open(*claude.read(record))


@pytest.mark.parametrize('parent', [
    dict(stop_reason='tool_use'), dict(stop_reason=None), dict(model='<synthetic>'), dict(model=''),
    dict(content=[dict(type='thinking', thinking='Generated.', signature='generated'),
                  dict(type='tool_use', id='toolu_Generated', name='Read', input={})]),
    dict(content=[]), dict(content='Generated text.'), 'error', 'sidechain', 'version',
])
def test_only_the_measured_thinking_parent_counts(tmp_path, parent):
    record = tmp_path / f'{SESSION}.jsonl'
    rows = form('thinking')
    thinking = rows[1]
    if parent == 'error':
        rows[1] = dict(thinking, error='server_error')
    elif parent == 'sidechain':
        rows[1] = dict(thinking, isSidechain=True)
    elif parent == 'version':
        rows[1] = dict(thinking, version='2.1.358')
    else:
        rows[1] = dict(thinking, message=dict(thinking['message'], **parent))
    write(record, *rows)
    state, turns = claude.read(record)
    assert state.failure is None and not turns


@pytest.mark.parametrize('kinds', [
    ('session_context', 'date', 'prompt_snapshot'),
    ('date', 'session_context', 'credential_org', 'prompt_snapshot'),
    ('session_context', 'date', 'credential_org'),
    ('session_context', 'date', 'credential_org', 'prompt_snapshot', 'date'),
    (),
])
def test_the_typed_lineage_counts_only_whole_and_in_order(tmp_path, kinds):
    record = tmp_path / f'{SESSION}.jsonl'
    prior = [prompt(), *context(kinds=kinds)]
    write(record, *prior, unreached(prior[-1]['uuid']))
    assert_open(*claude.read(record))


@pytest.mark.parametrize('change', ['extra', 'meta', 'unlinked', 'error-on-earlier', 'sidechain'])
def test_a_broken_typed_lineage_stays_open(tmp_path, change):
    record = tmp_path / f'{SESSION}.jsonl'
    rows = form('typed')
    if change == 'extra':
        other = root('attachment', 'context-other', 'context-date', START, session_id=SESSION,
                     attachment=dict(type='environment'))
        rows.insert(3, other)
        rows[4] = dict(rows[4], parentUuid='context-other')
    elif change == 'meta':
        rows[2] = dict(rows[2], isMeta=True)
    elif change == 'unlinked':
        rows[3] = dict(rows[3], parentUuid='prompt')
    elif change == 'error-on-earlier':
        rows[-1] = dict(rows[-1], parentUuid='context-date')
    else:
        rows[1] = dict(rows[1], isSidechain=True)
    write(record, *rows)
    assert_open(*claude.read(record))



def other_attachment(uuid, parent):
    return root('attachment', uuid, parent, START, session_id=SESSION, attachment=dict(type='environment'))


@pytest.mark.parametrize('case', ['stale-after-extra', 'repeated-interior', 'repeated-root', 'failure-reuses-id',
                                  'root-id-not-native'])
def test_only_an_unbroken_chain_of_distinct_ids_gives_the_typed_parent(tmp_path, case):
    record = tmp_path / f'{SESSION}.jsonl'
    rows = form('typed')
    *lineage, error = rows
    if case == 'stale-after-extra':
        # The whole lineage, then one more attachment: an error naming the earlier snapshot is no longer its tail.
        rows = [*lineage, other_attachment('context-extra', lineage[-1]['uuid']), error]
    elif case == 'repeated-interior':
        lineage[3] = dict(lineage[3], uuid='context-session_context')
        lineage[4] = dict(lineage[4], parentUuid='context-session_context')
        rows = [*lineage, error]
    elif case == 'repeated-root':
        lineage[2] = dict(lineage[2], uuid='prompt')
        lineage[3] = dict(lineage[3], parentUuid='prompt')
        rows = [*lineage, error]
    elif case == 'failure-reuses-id':
        rows = [*lineage, dict(error, uuid='context-date')]
    else:
        lineage[0] = dict(lineage[0], uuid='generated prompt')
        lineage[1] = dict(lineage[1], parentUuid='generated prompt')
        rows = [*lineage, error]
    write(record, *rows)
    assert_open(*claude.read(record))


@pytest.mark.parametrize('between', ['attachment', 'system'])
@pytest.mark.parametrize('name', ['result', 'thinking'])
def test_a_row_between_the_parent_and_the_error_keeps_the_turn_open(tmp_path, name, between):
    """The measured connection forms continue the chain directly; an error naming a parent that a later row with a
    uuid has followed is not their shape."""
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = form(name)
    parent = prior[-1]['uuid']
    if between == 'attachment':
        row = other_attachment('between', parent)
    else:
        row = root('system', 'between', parent, START, subtype='informational', content='Generated notice.',
                   level='info', isMeta=False)
    write(record, *prior, row, error)
    assert_open(*claude.read(record))


def test_the_http_form_is_unchanged_by_the_chain_rule(tmp_path):
    """The HTTP form keeps its own parent rule, as it read before this change."""
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = incident('http')
    write(record, *prior, other_attachment('between', prior[-1]['uuid']), error)
    state, turns = claude.read(record)
    assert state.turn_open is False and state.failure.code == 'server_error' and turns[0].successful is False


def test_an_open_turn_with_no_error_row_still_waits(tmp_path):
    for name in FORMS:
        record = tmp_path / name / f'{SESSION}.jsonl'
        record.parent.mkdir()
        write(record, *form(name)[:-1], *measured_bookkeeping())
        state, turns = claude.read(record)
        assert state.turn_open is True and state.failure is None and not turns
        assert idle.check(state).dimension == 'turn-open'


@pytest.mark.parametrize('name', FORMS)
def test_queued_input_still_holds_the_failed_turn(tmp_path, name):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = form(name)
    queued = dict(type='queue-operation', operation='enqueue', timestamp=START, sessionId=SESSION,
                  content='Queued generated prompt.')
    write(record, *prior, queued, error)
    state, turns = claude.read(record)
    assert state.turn_open is True and state.failure is None and not turns and state.queued
    assert idle.check(state) is not None


@pytest.mark.parametrize('later', [
    {'type': 'unmeasured-bookkeeping'},
    {'type': 'derived-from', 'sessionId': SESSION, 'v': 1, 'sessions': []},
    {'type': 'derived-from', 'sessionId': SESSION, 'v': 1, 'timestamp': AFTER,
     'sessions': [dict(type='claude_code_session', id='generated-earlier', via='resume')]},
    {'type': 'api-request', 'timestamp': AFTER},
    {'type': 'queue-operation', 'operation': 'enqueue', 'content': 'Generated work.', 'timestamp': AFTER},
    root('user', 'next-prompt', 'error', AFTER, message=dict(role='user', content='Generated next prompt.')),
    root('assistant', 'output', 'error', AFTER, message=dict(role='assistant', model='example',
                                                            content=[dict(type='text', text='Generated output.')])),
])
@pytest.mark.parametrize('name', FORMS)
def test_any_later_work_voids_the_failure(tmp_path, name, later):
    record = tmp_path / f'{SESSION}.jsonl'
    write(record, *form(name), *measured_bookkeeping())
    assert_failed(*claude.read(record), name)
    write(record, later, *measured_bookkeeping())
    state, _ = claude.read(record)
    assert state.turn_open is True and state.failure is None and not state.completed_turns


@pytest.mark.parametrize('part', ['json', 'newline'])
@pytest.mark.parametrize('name', FORMS)
def test_only_complete_lines_end_the_turn(tmp_path, name, part):
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = form(name)
    write(record, *prior)
    row = json.dumps(error)
    split = -6 if part == 'json' else len(row)
    with record.open('a', encoding='utf-8') as stream:
        stream.write(row[:split])
    assert claude.state(record).turn_open is True
    with record.open('a', encoding='utf-8') as stream:
        stream.write(row[split:] + '\n')
    assert_failed(*claude.read(record), name)


@pytest.mark.parametrize('name', FORMS)
def test_the_restart_path_reads_the_failed_turn_as_ended(tmp_path, monkeypatch, name):
    """What a restart reads before it acts (service._relaunch through idle.reading, Seat.is_working): the record shows
    the turn ended failed, so neither waits on an open turn; the door's own reading is unchanged."""
    record = tmp_path / f'{SESSION}.jsonl'
    *prior, error = form(name)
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
    assert Seat.is_working(seat) is True
    assert idle.check(record_follow.state(seat, record)).dimension == 'turn-open'
    write(record, error, *measured_bookkeeping())
    state = record_follow.state(seat, record)
    assert seat.harness.state_for_relaunch(record, None) == state
    assert Seat.is_working(seat) is False
    assert idle.check(state) is None and idle.check(state, explicit=True) is None
    assert follow.observe(None, [seat.spec], None)[seat.name].turn_open is False
    assert turn_failure.current(seat) == state.failure
    assert turn_failure.unsettled(state.failure) == {False: 'unacted', None: 'uncertain', True: None}[OUTPUT[name]]
    write(record, root('user', 'next-prompt', 'error', AFTER, message=dict(role='user', content='Generated next.')))
    assert Seat.is_working(seat) is True and turn_failure.current(seat) is None


def test_the_measured_version_alone(tmp_path):
    assert VERSION == claude.TERMINAL_ERROR_VERSION == '2.1.331'
    assert claude.TYPED_REQUEST_ATTACHMENTS == tuple(kind for kind, _ in CONTEXT)
