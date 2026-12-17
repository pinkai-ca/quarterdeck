"""Generated native summaries. Only the checkpoint request or boundary itself supplies its size."""

from copy import deepcopy
import io
import json
import sys
from types import SimpleNamespace

import pytest

from quarterdeck import compaction
from quarterdeck.harness import claude, claude_statusline as footer, codex, json_record, record_file
from quarterdeck.harness.compactions import Compactions, Size
from tests.compaction_shapes import Native
from .test_compaction_protocol import ready, world  # noqa: F401
from .test_compaction_status import ship_view  # noqa: F401
from .test_auto_refresh_tick import person, ship_requests  # noqa: F401


ASTRA = 'gpt-6.3-astra'
OPUS = 'claude-opus-5-5'
SONNET = 'claude-sonnet-5-5'


def checkpoint(native, tokens, *, model=ASTRA, window=258400, version='0.177.1'):
    native.rows[0]['payload']['cli_version'] = version
    start = native.rows[-2]['payload']
    turn = dict(turn_id=native.turn_id, root_turn_id=native.turn_id)
    start.update(turn, model_context_window=window)
    native.add('turn_context', payload=dict(turn, model=model))
    native.add('event_msg', payload=dict(type='token_count', info=dict(
        model_context_window=window, last_token_usage=dict(total_tokens=17))))
    native.compact()
    row = native.rows.pop()
    data = row['payload']
    usage = dict(input_tokens=tokens, cached_input_tokens=1, output_tokens=123, total_tokens=tokens + 123)
    latest = dict(turn, thread_id=native.conversation, session_id=native.conversation,
                  response_id=data['compaction_response_id'], usage=usage,
                  thread_token_usage=dict(total_tokens=10**7), turn_token_usage=dict(total_tokens=10**6))
    if version != '0.166.0':
        latest['model'] = model
    native.add('token_usage_record', payload=deepcopy(latest))
    data.update(latest_token_usage_record=latest, resume_metadata=dict(
        last_started_turn_id=native.turn_id, previous_turn_settings=dict(model=model)))
    native.rows.append(row)
    native.flush()
    return data


@pytest.mark.parametrize('tokens,expected', [(129199, 0), (129200, 1), (129201, 1)])
def test_compaction_request_input_not_summary_or_spend(tmp_path, tokens, expected):
    native = Native(tmp_path / 'rollout-synthetic.jsonl', 'codex')
    checkpoint(native, tokens)
    result = codex.compactions(native.path)
    assert result.count == 1 and compaction.fresh_count(result) == expected
    assert result.sizes == (Size('codex compaction input', ASTRA, tokens, 258400, '0.177.1'),)
    native.add('event_msg', payload=dict(type='context_compacted'))
    assert codex.compactions(native.path).sizes == result.sizes
    native.rows.append(native.rows[-2])
    native.flush()
    assert codex.compactions(native.path).count is None  # ambiguous checkpoint remains refused


@pytest.mark.parametrize('fault', [
    'model', 'response', 'session', 'turn', 'context', 'window', 'stale', 'missing', 'boolean', 'conflict', 'version',
])
def test_unproved_small_input_counts(tmp_path, fault):
    native = Native(tmp_path / 'rollout-synthetic.jsonl', 'codex')
    data = checkpoint(native, 42)
    latest = data['latest_token_usage_record']
    if fault == 'model':
        data['resume_metadata']['previous_turn_settings']['model'] = 'gpt-6.2-sol'
    elif fault == 'response':
        data['compaction_response_id'] = 'another'
    elif fault == 'session':
        latest['session_id'] = 'another'
    elif fault == 'turn':
        latest['root_turn_id'] = 'another'
    elif fault == 'context':
        native.rows[3]['payload']['turn_id'] = 'previous'
    elif fault == 'window':
        native.rows[1]['payload']['model_context_window'] = False
    elif fault == 'stale':
        native.rows.pop(-2)
    elif fault == 'missing':
        del latest['usage']['input_tokens']
    elif fault == 'boolean':
        latest['usage'].update(input_tokens=True, total_tokens=124)
    elif fault == 'conflict':
        native.rows[4]['payload']['info']['model_context_window'] = 475000
    elif fault == 'version':
        native.rows[0]['payload']['cli_version'] = 'unmeasured'
    if fault != 'stale':
        native.rows[-2]['payload'] = deepcopy(latest)
    native.flush()
    result = codex.compactions(native.path)
    assert compaction.fresh_count(result) == 1
    assert result.sizes[0].verdict.startswith('unknown ')


def test_native_window_cannot_be_replaced_by_a_saved_sample(tmp_path):
    native = Native(tmp_path / 'rollout-synthetic.jsonl', 'codex')
    checkpoint(native, 129200)
    result = codex.compactions(native.path)
    other = Size('codex compaction input', ASTRA, 129200, 475000, '0.177.1', window_key='a' * 64)
    assert other.verdict == 'small'
    assert compaction.fresh_count(result, {'sizes': [other.receipt()]}) == 1


def test_earlier_model_change_append_and_stream(tmp_path, monkeypatch):
    native = Native(tmp_path / 'rollout-synthetic.jsonl', 'codex')
    checkpoint(native, 237499, model='gpt-6.2-sol', window=475000, version='0.166.0')
    first = codex.compactions(native.path)
    assert compaction.fresh_count(first) == 0
    native.finish()
    native.begin()
    checkpoint(native, 129200, model='gpt-6-astra', version='0.166.0')
    second = codex.compactions(native.path)
    assert second.matches_prefix(first.extent, first.digest)
    assert second.count == 2 and compaction.fresh_count(second) == 1
    assert [s.window for s in second.sizes] == [475000, 258400]
    assert len(first.sizes) == 1 and first.frontier != second.frontier
    json_record._snapshots.clear()
    assert codex.compactions(native.path) == second
    monkeypatch.setattr(record_file, 'LINES_BOUND', 64)
    assert codex.compactions(native.path) == second


@pytest.fixture
def measured(monkeypatch):
    # Stand in only for the callback in lifecycle fixtures with an unversioned synthetic launch.
    def prior_window(seat, data, record, reading, launched, saved):
        if reading.context:
            return dict(context=list(reading.context), window=201, key='a' * 64, raw_count=len(saved))

    monkeypatch.setattr(compaction, '_windows', prior_window)


def assistant(native, model=OPUS, version='2.1.317'):
    native.add('assistant', version=version, message=dict(
        role='assistant', model=model, content=[dict(type='text', text='Generated')], stop_reason='end_turn'))


def boundary(native, tokens, model=OPUS, *, trigger='auto', version='2.1.317'):
    assistant(native, model, version)
    native.compact()
    row = native.rows[-1]
    row.update(version=version, compactMetadata=dict(trigger=trigger, preTokens=tokens, postTokens=1))
    native.flush()
    return row


@pytest.fixture
def callback(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    trusted = runtime / 'trusted' / 'demo'
    trusted.mkdir(parents=True)
    (runtime / 'statusline').mkdir()
    native = Native(tmp_path / 'generated.jsonl', 'claude', 'generated')
    launch = SimpleNamespace(pid=123, start='12', at='2030-01-01T00:00:00+00:00', version='2.1.317',
                             harness='claude', pane='%2', pool='pool', resume=None, records_before=[],
                             when=claude.when('2030-01-01T00:00:00+00:00'))
    seat = SimpleNamespace(name='demo', ship=SimpleNamespace(runtime=runtime), launched=lambda: launch,
                           harness=claude.ClaudeHarness(),
                           spec=SimpleNamespace(harness='claude'))
    (trusted / 'launch.json').write_text(json.dumps({k: v for k, v in vars(launch).items() if k != 'when'}))
    (trusted / 'record').write_text(str(native.path))
    monkeypatch.setattr(sys, 'argv', ['footer', '--launch-pool=pool'])
    monkeypatch.setattr(footer, '_descends', lambda pid, start: (pid, start) == (123, '12'))
    journal = compaction.new()

    def observe():
        result = claude.compactions(native.path)
        compaction.observe(seat, journal, native.path, result, launch)
        return result

    def sample(window, model=OPUS, **changes):
        session = dict(model=dict(id=model, display_name='irrelevant'), version=launch.version,
                       transcript_path=str(native.path), session_id='generated',
                       context_window=dict(context_window_size=window, used_percentage=77))
        session.update(changes)
        footer.record_window(tmp_path, 'demo', session)

    return native, sample, observe, journal


@pytest.mark.parametrize('trigger', ['auto', 'manual'])
def test_boundary_model_and_size_stay_with_the_event(callback, trigger):
    native, sample, observe, journal = callback
    for model, window, tokens in ((OPUS, 201, 100), (SONNET, 200, 100), (OPUS, 201, 101)):
        assistant(native, model)
        sample(window, model)
        observe()
        assert journal['context_window']['window'] == window
        boundary(native, tokens, model, trigger=trigger)
        result = observe()
        if result.count == 1:
            first = result
            assert journal['count'] == 0
    assert [item['verdict'] for item in journal['sizes']] == ['small', 'large', 'large']
    assert journal['sizes'][-1]['window_key'] == journal['context_window']['key']
    assert result.count == 3 and journal['count'] == 2
    assert result.matches_prefix(first.extent, first.digest)
    json_record._snapshots.clear()
    assert observe() == result and journal['count'] == 2


def test_callback_cannot_reprice_the_past_or_span_a_swap(callback, tmp_path):
    native, sample, observe, journal = callback
    boundary(native, 1)
    sample(200)
    observe()
    assert journal['count'] == 1 and journal['sizes'][0]['verdict'] == 'unknown window'
    saved = json.loads((tmp_path / 'runtime/statusline/context-demo.json').read_text())
    assert saved.keys() == {'key', 'stamp', 'window'} and saved['window'] == 200
    assert not any(text in str(saved) for text in [OPUS, 'generated', 'irrelevant', str(native.path)])
    assistant(native, SONNET)
    boundary(native, 1, OPUS)
    observe()
    assert journal['count'] == 2 and 'context_window' not in journal
    sample(201)
    observe()
    assert journal['count'] == 2
    boundary(native, 1)
    observe()
    assert journal['count'] == 2 and journal['sizes'][-1]['verdict'] == 'small'


def test_missing_sample_disarms_only_future_boundaries(callback, tmp_path):
    native, sample, observe, journal = callback
    assistant(native)
    sample(200)
    observe()
    boundary(native, 10)
    observe()
    assert journal['count'] == 0
    (tmp_path / 'runtime/statusline/context-demo.json').unlink()
    boundary(native, 20)
    observe()
    assert 'context_window' not in journal
    assert journal['count'] == 1
    assert [entry['verdict'] for entry in journal['sizes']] == ['small', 'unknown window']


def test_ordinary_draw_only_and_no_change_to_rendering(callback, tmp_path, monkeypatch, capsys):
    native, _, observe, journal = callback
    assistant(native)
    (tmp_path / 'ship.toml').write_text('[seats.demo]\npool = ["pool"]\n')
    monkeypatch.setenv('QD_SHIP', str(tmp_path))
    monkeypatch.setenv('QD_SEAT', 'demo')
    monkeypatch.setattr(footer, 'usage_marker', lambda ship: None)
    monkeypatch.setattr(footer, 'renew_in_background', lambda path: None)
    monkeypatch.setattr(footer, 'columns_of_terminal', lambda: 120)
    callback_data = dict(model=dict(id=OPUS, display_name='Generated'), version='2.1.317',
                         transcript_path=str(native.path), session_id=native.conversation,
                         context_window=dict(context_window_size=201, used_percentage=32))

    def draw(*options):
        monkeypatch.setattr(sys, 'argv', ['footer', '--launch-pool=pool', *options])
        monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(callback_data)))
        footer.main()
        return capsys.readouterr().out

    before = draw('--show')
    observe()
    assert 'context_window' not in journal
    assert draw() == before
    observe()
    assert journal['context_window']['window'] == 201
    callback_data['context_window']['context_window_size'] = 100
    boundary(native, 60)
    draw()
    observe()
    assert journal['sizes'][0]['verdict'] == 'unknown window'
    assert journal['context_window']['window'] == 100


def test_new_measurement_does_not_reinterpret_an_earlier_journal(callback):
    native, sample, observe, journal = callback
    boundary(native, 20)
    observe()
    journal.pop('sizes')
    journal['protocol_requests'].append('synthetic-prior-request')
    sample(200)
    observe()
    boundary(native, 20)
    observe()
    assert journal['count'] == 1 and journal['protocol_requests'] == ['synthetic-prior-request']
    assert [entry['verdict'] for entry in journal['sizes']] == ['unknown window', 'small']


@pytest.mark.parametrize('missing', [True, False], ids=['missing', 'short'])
@pytest.mark.parametrize('append_first', [False, True], ids=['same-snapshot', 'appended'])
def test_armed_window_cannot_discount_lost_receipts(callback, tmp_path, missing, append_first):
    native, sample, observe, journal = callback
    boundary(native, 10)
    boundary(native, 20)
    observe()
    sample(200)
    observe()
    assert journal['count'] == 2
    if missing:
        del journal['sizes']
    else:
        journal['sizes'].pop()
    runtime = tmp_path / 'runtime'
    compaction.save(runtime, 'demo', journal)
    journal.clear()
    journal.update(compaction.load(runtime, 'demo'))
    if not append_first:
        observe()
        assert journal['count'] == 2
    boundary(native, 30)
    observe()
    assert [entry['verdict'] for entry in journal['sizes']] == ['unknown window', 'unknown window', 'small']
    assert journal['count'] == 2 and journal['context_window']['raw_count'] == 3
    # The last discounted event is now inside the prefix too, even though the threshold count is two.
    journal['sizes'].pop()
    observe()
    assert journal['count'] == 3 and journal['sizes'][-1]['verdict'] == 'unknown window'


def test_legacy_window_needs_a_new_proved_prefix(callback):
    native, sample, observe, journal = callback
    boundary(native, 10)
    sample(200)
    observe()
    del journal['context_window']['raw_count']
    del journal['sizes']
    boundary(native, 20)
    observe()
    assert journal['count'] == 2 and 'context_window' not in journal
    sample(200)
    observe()
    boundary(native, 30)
    observe()
    assert [entry['verdict'] for entry in journal['sizes']] == ['unknown window', 'unknown window', 'small']


@pytest.mark.parametrize('fault', ['pool', 'pid', 'version', 'session', 'path', 'boolean', 'zero', 'model', 'stale'])
def test_callback_needs_exact_launch_record_and_model(callback, monkeypatch, fault):
    native, sample, observe, journal = callback
    assistant(native)
    if fault == 'pool':
        monkeypatch.setattr(sys, 'argv', ['footer', '--launch-pool=other'])
    if fault == 'pid':
        monkeypatch.setattr(footer, '_descends', lambda *args: False)
    changes = {'version': dict(version='2.1.331'), 'session': dict(session_id='different'),
               'path': dict(transcript_path='/another/generated.jsonl')}.get(fault, {})
    sample({'boolean': True, 'zero': 0}.get(fault, 201), SONNET if fault == 'model' else OPUS, **changes)
    if fault == 'stale':
        assistant(native)
    observe()
    boundary(native, 1)
    observe()
    assert journal['count'] == 1 and 'context_window' not in journal


@pytest.mark.parametrize('fault', ['sidechain', 'different branch', 'new input', 'writer', 'model', 'window',
                                   'negative', 'absent', 'boolean', 'float'])
def test_missing_size_proof_never_discounts(tmp_path, fault):
    native = Native(tmp_path / 'claude.jsonl', 'claude')
    row = boundary(native, 15, trigger='manual')
    if fault == 'sidechain':
        native.rows[-2]['isSidechain'] = True
        row['logicalParentUuid'] = native.rows[0]['uuid']
    elif fault == 'different branch':
        row['logicalParentUuid'] = native.rows[0]['uuid']
    elif fault == 'new input':
        native.rows.pop()
        native.previous = native.rows[-1]['uuid']
        native.begin()
        row['logicalParentUuid'] = native.previous
        native.rows.append(row)
    elif fault == 'writer':
        row['version'] = '2.1.999'
    elif fault == 'model':
        native.rows[-2]['message']['model'] = 'unrecognized'
    elif fault == 'window':
        native.rows[-2]['message']['model'] = 'claude-haiku-5-5'
    elif fault == 'absent':
        del row['compactMetadata']['preTokens']
    else:
        row['compactMetadata']['preTokens'] = {'negative': -1, 'boolean': True, 'float': 1.5}[fault]
    native.flush()
    result = claude.compactions(native.path)
    assert result.count == 1 and compaction.fresh_count(result) == 1
    assert result.sizes[0].verdict.startswith('unknown ')
    assert compaction.fresh_count(Compactions()) is None
    assert compaction.fresh_count(Compactions(count=2, reason=None)) == 2


def test_automatic_request_and_status_use_the_same_count(person, measured):
    boundary(person.native, 100)
    boundary(person.native, 101)
    compaction.tick(person.seat)
    assert ship_requests(person) == []
    assert compaction.status(person.seat) == 'compactions 1/2: below compaction threshold · 1 small skipped'
    person.native.compact()
    compaction.tick(person.seat)
    compaction.tick(person.seat)
    assert len(ship_requests(person)) == 1
    data = compaction.load(person.ship.runtime, person.seat.name)
    assert data['count'] == 2
    assert [item['verdict'] for item in data['sizes']] == ['small', 'large', 'unknown model']
    assert data['sizes'][0]['tokens'] == 100 and data['sizes'][0]['window'] == 201
    assert '1 counted with unknown model' in compaction.status(person.seat)


@pytest.mark.parametrize('world', ['claude'], indirect=True)
@pytest.mark.usefixtures('synthetic_disk_room')
def test_small_boundary_still_invalidates_earlier_readiness(world, measured):
    _, hand, _ = ready(world)
    native = world.source[0]
    native.result()
    boundary(native, 100)
    compaction.tick(world.seat)
    data = compaction.load(world.svc.runtime, world.seat.name)
    assert data['count'] == 2 and len(data['sizes']) == 3
    assert data['ready'] is None and hand.id in data['used'] and world.svc.store.is_open(hand)
    assert not world.calls
