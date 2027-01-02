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
    def prior_window(seat, data, record, reading, launched, saved, taken=None):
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


def test_callback_prices_a_proved_past_summary_and_a_conflict_prices_nothing_new(callback, tmp_path):
    # Replaces the forward-only expectation: a later authenticated sample of the same writer and model now prices an
    # earlier summary whose own record proves both. A second window for the tuple prices nothing not already priced.
    native, sample, observe, journal = callback
    boundary(native, 1)
    sample(200)
    observe()
    assert journal['count'] == 0 and journal['sizes'][0]['verdict'] == 'small'
    assert journal['sizes'][0]['window_key'] == journal['context_window']['key']
    saved = json.loads((tmp_path / 'runtime/statusline/context-demo.json').read_text())
    assert saved.keys() == {'key', 'stamp', 'window'} and saved['window'] == 200
    assert not any(text in str(saved) for text in [OPUS, 'generated', 'irrelevant', str(native.path)])
    stored = (tmp_path / 'runtime/compaction-windows.json').read_text()
    assert not any(text in stored for text in ['generated', 'irrelevant', str(native.path)])  # no conversation,
    entry = json.loads(stored)['tuples'][0]                                                     # path or display
    assert (entry['program'], entry['version'], entry['model'], entry['window'], entry['seat']) == (
        'claude', '2.1.317', OPUS, 200, 'demo')                                                 # the origin seat, kept
    assistant(native, SONNET)
    boundary(native, 1, OPUS)  # a swap away and back: the event's own writer and model still prove the tuple
    observe()
    assert journal['count'] == 0 and 'context_window' not in journal
    sample(201)
    observe()
    assert journal['count'] == 0  # the receipts already priced stand
    boundary(native, 1)
    observe()
    assert journal['count'] == 1 and journal['sizes'][-1]['verdict'] == 'unknown window'
    assert compaction.fresh_count(claude.compactions(native.path), journal) == journal['count']


def test_authenticated_tuple_outlives_the_sample_file(callback, tmp_path):
    # Replaces the forward-only expectation: the sample file is gone, but the tuple it proved still prices a later
    # summary of the same writer and model.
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
    assert journal['count'] == 0
    assert [entry['verdict'] for entry in journal['sizes']] == ['small', 'small']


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
    # Replaces the forward-only expectation: the lost receipt is priced again from the event's own proved tuple.
    assert journal['count'] == 0 and journal['protocol_requests'] == ['synthetic-prior-request']
    assert [entry['verdict'] for entry in journal['sizes']] == ['small', 'small']


@pytest.mark.parametrize('missing', [True, False], ids=['missing', 'short'])
@pytest.mark.parametrize('append_first', [False, True], ids=['same-snapshot', 'appended'])
def test_lost_receipts_are_priced_only_from_the_proved_tuple(callback, tmp_path, missing, append_first):
    # Replaces the forward-only expectation: the armed window still never reaches back, but the durable tuple,
    # proved for the events' own writer and model, prices them again after a reload.
    native, sample, observe, journal = callback
    boundary(native, 10)
    boundary(native, 20)
    observe()
    assert journal['count'] == 2
    sample(200)
    observe()
    assert journal['count'] == 0  # both earlier summaries prove the tuple the sample authenticated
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
        assert journal['count'] == 0
    boundary(native, 30)
    observe()
    assert [entry['verdict'] for entry in journal['sizes']] == ['small', 'small', 'small']
    assert journal['count'] == 0 and journal['context_window']['raw_count'] == 3
    journal['sizes'].pop()
    observe()
    assert journal['count'] == 0 and journal['sizes'][-1]['verdict'] == 'small'
    (tmp_path / 'runtime/compaction-windows.json').unlink()  # without the tuple, a lost receipt stays unknown
    journal['sizes'].pop()
    observe()
    assert journal['count'] == 1 and journal['sizes'][-1]['verdict'] == 'unknown window'


def test_legacy_window_needs_a_new_proved_prefix(callback):
    native, sample, observe, journal = callback
    boundary(native, 10)
    sample(200)
    observe()
    del journal['context_window']['raw_count']
    del journal['sizes']
    boundary(native, 20)
    observe()
    # Replaces the forward-only expectation: the legacy interval is still dropped, but the tuple proved on the first
    # observation prices every summary of the same writer and model.
    assert journal['count'] == 0 and 'context_window' not in journal
    sample(200)
    observe()
    boundary(native, 30)
    observe()
    assert [entry['verdict'] for entry in journal['sizes']] == ['small', 'small', 'small']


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


# ---------------------------------------------------------------------------------------------------------------------
# Summary writer and model (Fable on 2.1.331), descent through sibling tool results, and the ship's durable tuples.

FABLE = 'claude-fable-5-2'
LINKED = '2.1.331'


def step(native, *, version=LINKED, model=OPUS, parent=None):
    """A root assistant that calls one tool; PARENT overrides the previous row."""
    row = native.add('assistant', version=version, message=dict(
        role='assistant', model=model, stop_reason='tool_use',
        content=[dict(type='tool_use', id=f'synthetic-call-{native.serial}', name='Bash', input={})]))
    if parent is not None:
        row['parentUuid'] = parent
    native.flush()
    return row


def result(native, call, *, version=LINKED, parent=None):
    row = native.add('user', version=version, message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id=call['message']['content'][0]['id'], content='Synthetic result')]))
    if parent is not None:
        row['parentUuid'] = parent
    native.flush()
    return row


def close(native, tokens=15, *, version=LINKED, parent=None):
    native.compact()
    row = native.rows[-1]
    row.update(version=version, compactMetadata=dict(trigger='manual', preTokens=tokens, postTokens=1))
    if parent is not None:
        row['logicalParentUuid'] = parent
    native.flush()
    return row


@pytest.mark.parametrize('version,model,measured', [
    (LINKED, FABLE, True), ('2.1.317', FABLE, False), (LINKED, OPUS, True), (LINKED, 'claude-fable-5-2[1m]', False)])
def test_fable_summary_is_measured_on_its_one_writer(tmp_path, version, model, measured):
    native = Native(tmp_path / 'claude.jsonl', 'claude')
    assistant(native, model, version)
    close(native, version=version)
    found = claude.compactions(native.path)
    assert found.count == 1
    size = found.sizes[0]
    assert (size.model, size.version, size.external_window) == ((model, version, True) if measured else (None, None, False))
    assert size.verdict == ('unknown window' if measured else 'unknown model')
    assert FABLE not in claude.MODEL_IDENTITIES


@pytest.mark.parametrize('version,kept', [(LINKED, True), ('2.1.317', False)])
def test_sibling_results_of_the_latest_assistant_keep_the_model(tmp_path, version, kept):
    native = Native(tmp_path / 'claude.jsonl', 'claude')
    first = step(native, version=version)
    second = step(native, version=version)          # the latest eligible assistant
    result(native, first, version=version, parent=second['uuid'])
    sibling = result(native, second, version=version, parent=second['uuid'])  # not the previous row
    close(native, version=version, parent=sibling['uuid'])
    size = claude.compactions(native.path).sizes[0]
    assert (size.model == OPUS) is kept and size.verdict == ('unknown window' if kept else 'unknown model')


@pytest.mark.parametrize('fault', ['earlier assistant', 'after a prompt', 'system link', 'other version',
                                   'different assistant', 'across a boundary', 'local command'])
def test_a_branch_needs_descent_from_the_latest_eligible_assistant(tmp_path, fault):
    native = Native(tmp_path / 'claude.jsonl', 'claude')
    earlier = step(native)
    latest = step(native)
    first = result(native, latest)
    parent = latest['uuid']
    if fault == 'earlier assistant':
        parent = earlier['uuid']                    # a sibling outside the span
    elif fault == 'after a prompt':
        native.begin('Synthetic new input')          # a reset: the old span no longer proves descent
    elif fault == 'system link':
        link = native.add('system', subtype='informational', version=LINKED, content='Synthetic')
        result(native, latest)                       # strict: parented to the system row
        parent = link['uuid']                        # an arbitrary system row proves no branch
    elif fault == 'other version':
        pass
    elif fault == 'different assistant':
        step(native, model='unrecognized')           # an invalid latest assistant ends the span
    elif fault == 'across a boundary':
        close(native)
    elif fault == 'local command':
        native.add('system', subtype='local_command', version=LINKED, content='Synthetic')
    sibling = result(native, latest, version='2.1.317' if fault == 'other version' else LINKED, parent=parent)
    close(native, parent=sibling['uuid'])
    found = claude.compactions(native.path)
    assert found.sizes[-1].model is None and found.sizes[-1].verdict == 'unknown model'
    assert first['uuid'] != sibling['uuid']


def test_tuple_store_records_once_conflicts_durably_and_prices_nothing_unreadable(tmp_path, monkeypatch):
    from quarterdeck import compaction_windows as windows, durable
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    writes = []
    real = durable.replace_file
    monkeypatch.setattr(durable, 'replace_file', lambda *a, **k: (writes.append(a[0]), real(*a, **k)))
    assert windows.load(runtime) == {}
    assert windows.record(runtime, 'claude', LINKED, FABLE, 1000000, 'a' * 64, 'other')
    assert not windows.record(runtime, 'claude', LINKED, FABLE, 1000000, 'b' * 64, 'other')  # one origin key: the first stays
    assert len(writes) == 1
    tuples = windows.load(runtime)
    assert windows.lookup(tuples, 'claude', LINKED, FABLE) == (1000000, 'a' * 64)
    assert windows.lookup(tuples, 'claude', '2.1.317', FABLE) is None  # another writer is another tuple
    assert windows.lookup(tuples, 'codex', LINKED, FABLE) is None       # another program too
    assert windows.record(runtime, 'claude', LINKED, FABLE, 200000, 'c' * 64, 'other')
    tuples = windows.load(runtime)
    assert windows.conflicted(tuples, 'claude', LINKED, FABLE) and windows.lookup(tuples, 'claude', LINKED, FABLE) is None
    assert not windows.record(runtime, 'claude', LINKED, FABLE, 1000000, 'a' * 64, 'other')  # a conflict never clears
    assert len(writes) == 2
    for bad in ('not json', json.dumps({'format': 1, 'tuples': [{'program': 'claude'}]}), json.dumps([])):
        windows.path(runtime).write_text(bad)
        assert windows.load(runtime) is windows.UNREADABLE
        assert windows.conflicted(windows.UNREADABLE, 'claude', LINKED, FABLE)
        assert not windows.record(runtime, 'claude', LINKED, OPUS, 1, 'a' * 64, 'other')
        assert windows.path(runtime).read_text() == bad  # an unreadable file is left as it is
    for invalid in ((None, LINKED, FABLE, 1, 'a' * 64), ('claude', LINKED, FABLE, 0, 'a' * 64),
                    ('claude', LINKED, FABLE, True, 'a' * 64), ('claude', LINKED, FABLE, 1, 'short')):
        assert not windows.record(runtime, *invalid, 'other')


@pytest.mark.parametrize('order', ['first', 'second'])
def test_conflicting_writers_agree_whatever_their_order(tmp_path, order):
    from quarterdeck import compaction_windows as windows
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    samples = [(1000000, 'a' * 64), (200000, 'b' * 64)]
    for window, key in samples if order == 'first' else reversed(samples):
        windows.record(runtime, 'claude', LINKED, OPUS, window, key, 'other')
    saved = json.loads(windows.path(runtime).read_text())
    assert saved == {'format': 1, 'tuples': [{'program': 'claude', 'version': LINKED, 'model': OPUS,
                                             'conflict': [{'window': 200000, 'seat': 'other'},
                                                          {'window': 1000000, 'seat': 'other'}], 'exceeded': []}]}


def relaunch(callback_launch, tmp_path, monkeypatch, pid):
    callback_launch.pid, callback_launch.start, callback_launch.resume = pid, str(pid), 'generated'
    callback_launch.at = f'2030-01-02T00:00:{pid % 60:02d}+00:00'
    trusted = tmp_path / 'runtime/trusted/demo'
    (trusted / 'launch.json').write_text(json.dumps({k: v for k, v in vars(callback_launch).items() if k != 'when'}))
    monkeypatch.setattr(footer, '_descends', lambda p, s: (p, s) == (pid, str(pid)))


def test_a_later_launch_sample_prices_an_earlier_launch_summary(callback, tmp_path, monkeypatch):
    native, sample, observe, journal = callback
    boundary(native, 80)                         # written under the first launch, no sample there
    observe()
    assert journal['count'] == 1 and journal['sizes'][0]['verdict'] == 'unknown window'
    relaunch(callback_launch_of(observe), tmp_path, monkeypatch, 456)
    assistant(native)
    sample(200)                                   # authenticated against the second launch's own source
    observe()
    assert journal['count'] == 0 and journal['sizes'][0]['verdict'] == 'small'
    assert journal['sizes'][0]['window_key'] == journal['context_window']['key']


def callback_launch_of(observe):
    """The callback fixture's launch object, reached through observe's closure."""
    cells = {name: cell.cell_contents for name, cell in zip(observe.__code__.co_freevars, observe.__closure__)}
    return cells['launch']


def test_another_seats_authenticated_tuple_prices_this_seats_summary(callback, tmp_path):
    from quarterdeck import compaction_windows as windows
    native, _, observe, journal = callback
    boundary(native, 80)
    windows.record(tmp_path / 'runtime', 'claude', '2.1.317', OPUS, 200, 'e' * 64, 'other')  # as another seat's path left it
    observe()
    assert journal['count'] == 0 and journal['sizes'][0]['window_key'] == 'e' * 64
    windows.record(tmp_path / 'runtime', 'claude', '2.1.317', OPUS, 500, 'f' * 64, 'other')
    boundary(native, 80)
    observe()
    assert [e['verdict'] for e in journal['sizes']] == ['small', 'unknown window']
    assert journal['count'] == 1


def test_priced_receipts_survive_reload_append_and_status_and_a_changed_prefix_prices_nothing(callback, tmp_path):
    native, sample, observe, journal = callback
    journal['protocol_requests'].append('synthetic-outstanding-request')
    boundary(native, 20)
    sample(200)
    observe()
    runtime = tmp_path / 'runtime'
    compaction.save(runtime, 'demo', journal)
    reloaded = compaction.load(runtime, 'demo')
    json_record._snapshots.clear()
    cold = claude.compactions(native.path)
    assert compaction.fresh_count(cold, reloaded) == reloaded['count'] == journal['count'] == 0
    assert reloaded['protocol_requests'] == ['synthetic-outstanding-request']
    before = (runtime / 'compaction-windows.json').stat().st_mtime_ns
    compaction.fresh_count(cold, reloaded)       # status reads only receipts: it never writes the store
    assert (runtime / 'compaction-windows.json').stat().st_mtime_ns == before
    boundary(native, 30)                         # append
    observe()
    assert journal['count'] == 0 and compaction.fresh_count(claude.compactions(native.path), journal) == 0
    native.rows = native.rows[:-3]              # a changed prefix
    native.flush()
    with pytest.raises(compaction.ShipError):
        observe()
    assert (runtime / 'compaction-windows.json').stat().st_mtime_ns == before


def test_unreadable_store_prices_nothing_not_even_the_armed_window(callback, tmp_path):
    native, sample, observe, journal = callback
    (tmp_path / 'runtime/compaction-windows.json').write_text('not json')
    assistant(native)
    sample(200)
    observe()
    boundary(native, 10)
    observe()
    assert journal['count'] == 1 and journal['sizes'][0]['verdict'] == 'unknown window'
    assert (tmp_path / 'runtime/compaction-windows.json').read_text() == 'not json'


@pytest.mark.parametrize('tokens,expected', [(129199, 0), (129200, 1)])
def test_codex_0180_astra_is_measured_with_every_join(tmp_path, tokens, expected):
    native = Native(tmp_path / 'rollout-synthetic.jsonl', 'codex')
    checkpoint(native, tokens, version='0.180.0')
    found = codex.compactions(native.path)
    assert found.sizes == (Size('codex compaction input', ASTRA, tokens, 258400, '0.180.0'),)
    assert compaction.fresh_count(found) == expected


def settings_checkpoint(native, tokens=42):
    data = checkpoint(native, tokens, version='0.180.0')
    meta, start, _, context, count, preceding, _ = (row['payload'] for row in native.rows)
    meta.update(session_id=native.conversation, model_provider='provider', cwd='/project',
                runtime_workspace_roots=['/project'])
    start.update(collaboration_mode_kind='default')
    saved = data['resume_metadata']['previous_turn_settings']
    saved.update(cyber_access_program='synthetic', comp_hash='synthetic-hash', realtime_active=False)
    context.update(saved, cwd='/project', summary='none', effort='high', disabled_plugin_ids=[],
                   approval_policy='never', approvals_reviewer='user', permission_profile=dict(type='disabled'))
    nested = dict(model=ASTRA, reasoning_effort='high', developer_instructions='Synthetic instructions')
    settings = dict(model=ASTRA, model_provider_id='provider', cwd='/project', runtime_workspace_roots=['/project'],
                    disabled_plugin_ids=[], approval_policy='never', approvals_reviewer='user',
                    requested_approvals_reviewer='user', permission_profile=dict(type='disabled'),
                    reasoning_effort='high', collaboration_mode=dict(mode='default', settings=nested),
                    reasoning_summary='auto', service_tier='default',
                    guardian_retention=dict(assistant_record_bytes=32, user_record_bytes=16))
    event = dict(type='thread_settings_applied', thread_id=native.conversation, thread_settings=settings)
    native.rows.insert(4, dict(type='event_msg', timestamp=native.rows[3]['timestamp'], payload=event))
    return dict(meta=meta, start=start, context=context, event=event, settings=settings, nested=nested,
                window=count['info'], preceding=preceding, latest=data['latest_token_usage_record'], saved=saved)


@pytest.mark.parametrize('tokens,expected', [(129199, 0), (129200, 1)])
def test_adjacent_settings_keep_the_measured_window_across_an_append(tmp_path, monkeypatch, tokens, expected):
    native = Native(tmp_path / 'rollout-synthetic.jsonl', 'codex')
    settings_checkpoint(native, tokens)
    tail = native.rows[4:]
    del native.rows[4:]
    native.flush()
    before = codex.compactions(native.path)
    assert before.count == 0
    with native.path.open('a') as stream:
        for row in tail:
            stream.write(json.dumps(row) + '\n')
    found = codex.compactions(native.path)
    assert found.matches_prefix(before.extent, before.digest)
    assert found.sizes == (Size('codex compaction input', ASTRA, tokens, 258400, '0.180.0'),)
    assert compaction.fresh_count(found) == expected
    json_record._snapshots.clear()
    assert codex.compactions(native.path) == found
    monkeypatch.setattr(record_file, 'LINES_BOUND', 64)
    assert codex.compactions(native.path) == found


@pytest.mark.parametrize('part,key,value', [
    ('meta', 'cli_version', '0.177.1'), ('meta', 'session_id', None),
    ('meta', 'model_provider', 'changed'), ('meta', 'cwd', '/different'),
    ('meta', 'runtime_workspace_roots', ['/other']), ('start', 'collaboration_mode_kind', 'plan'),
    ('start', 'model_context_window', True), ('window', 'model_context_window', 475000),
    ('context', 'turn_id', 'other'), ('context', 'root_turn_id', 'other'),
    ('context', 'summary', 'auto'), ('context', 'effort', 'low'), ('context', 'cwd', '/elsewhere'),
    ('event', 'thread_id', 'different'), ('event', 'thread_settings', None), ('event', 'turn_id', 'extra'),
    ('settings', 'model', 'different'), ('settings', 'reasoning_effort', 'low'),
    ('settings', 'approval_policy', 'changed'), ('settings', 'approvals_reviewer', 'changed'),
    ('settings', 'requested_approvals_reviewer', 'changed'), ('settings', 'disabled_plugin_ids', ['changed']),
    ('settings', 'permission_profile', dict(type='other')), ('settings', 'service_tier', 'other'),
    ('settings', 'reasoning_summary', 'none'), ('settings', 'new_selector', 'unknown'),
    ('settings', 'guardian_retention', dict(assistant_record_bytes=True, user_record_bytes=16)),
    ('nested', 'model', 'different'), ('nested', 'reasoning_effort', 'low'),
    ('nested', 'developer_instructions', None), ('preceding', 'response_id', 'other'),
    ('saved', 'comp_hash', 'changed'), ('saved', 'cyber_access_program', 'changed'),
    ('saved', 'realtime_active', 0), ('context', 'comp_hash', None),
    ('latest', 'model', 'different'), ('latest', 'root_turn_id', 'different'),
    ('latest', 'turn_token_usage', None), ('latest', 'session_id', 'other'),
    ('latest', 'thread_token_usage', {}), ('latest', 'extra', 'unknown'), ('saved', 'extra', 'unknown'),
])
def test_unproved_settings_lose_the_compaction_model(tmp_path, part, key, value):
    native = Native(tmp_path / 'rollout-synthetic.jsonl', 'codex')
    fields = settings_checkpoint(native)
    if value is None:
        del fields[part][key]
    else:
        fields[part][key] = value
    if part == 'latest':
        native.rows[-2]['payload'] = deepcopy(fields['latest'])
    native.flush()
    found = codex.compactions(native.path)
    assert found.sizes == (Size('codex compaction input'),)
    assert compaction.fresh_count(found) == 1


@pytest.mark.parametrize('fault', [
    'gap', 'duplicate', 'new context', 'reroute', 'stale', 'empty response', 'roots', 'changed model', 'mode',
])
def test_settings_cannot_bridge_an_ambiguous_turn_or_usage(tmp_path, fault):
    native = Native(tmp_path / 'rollout-synthetic.jsonl', 'codex')
    fields = settings_checkpoint(native)
    if fault == 'gap':
        native.rows.insert(4, native.rows[5])
    elif fault == 'duplicate':
        native.rows.insert(5, native.rows[4])
    elif fault == 'new context':
        native.rows.insert(5, native.rows[3])
    elif fault == 'reroute':
        native.rows.insert(5, dict(native.rows[4], payload=dict(type='model_reroute')))
    elif fault == 'stale':
        native.rows.pop(-2)
    elif fault == 'roots':
        fields['meta']['runtime_workspace_roots'] = fields['settings']['runtime_workspace_roots'] = ['/other']
    elif fault == 'changed model':
        fields['settings']['model'] = fields['nested']['model'] = 'different'
    elif fault == 'mode':
        fields['settings']['collaboration_mode']['mode'] = 'plan'
    else:
        native.rows[-1]['payload']['compaction_response_id'] = ''
        fields['preceding']['response_id'] = fields['latest']['response_id'] = ''
    native.flush()
    assert codex.compactions(native.path).sizes == (Size('codex compaction input'),)


def test_a_result_reached_through_a_system_row_proves_no_branch(tmp_path):
    native = Native(tmp_path / 'claude.jsonl', 'claude')
    latest = step(native)
    native.add('system', subtype='informational', version=LINKED, content='Synthetic')
    first = result(native, latest)                  # strict, but its parent is the system row, not a span member
    result(native, latest)                          # strict, parented to the first result
    sibling = result(native, latest, parent=first['uuid'])
    close(native, parent=sibling['uuid'])
    assert claude.compactions(native.path).sizes[-1].verdict == 'unknown model'
    strict = Native(tmp_path / 'strict.jsonl', 'claude')  # the previous strict path is kept
    latest = step(strict)
    strict.add('system', subtype='informational', version=LINKED, content='Synthetic')
    result(strict, latest)
    close(strict)
    assert claude.compactions(strict.path).sizes[-1].model == OPUS


def failing_saves(monkeypatch, failure):
    from quarterdeck import durable, ship_locks

    def busy(*args, **kwargs):
        raise ship_locks.Busy('synthetic held lock')

    def broken(*args, **kwargs):
        raise OSError('synthetic write failure')

    if failure == 'lock':
        monkeypatch.setattr(ship_locks, 'held', busy)
    else:
        monkeypatch.setattr(durable, 'replace_file', broken)


@pytest.mark.parametrize('failure', ['lock', 'write'])
@pytest.mark.parametrize('seen', ['conflict', 'new'])
def test_an_unsaved_sample_still_holds_its_tuple_for_the_decision(callback, tmp_path, monkeypatch, failure, seen):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    runtime = tmp_path / 'runtime'
    if seen == 'conflict':
        windows.record(runtime, 'claude', '2.1.317', OPUS, 500, 'd' * 64, 'other')  # an earlier proved window
    boundary(native, 150)                            # large under 200, small under 500: unpriced so far
    sample(200)                                      # authenticated and taken on this prefix at the observation
    with monkeypatch.context() as patch:
        failing_saves(patch, failure)                # ... which cannot save it
        observe()
        observe()                                    # unchanged again: the sample is no longer new proof
    assert journal['count'] == 1 and journal['sizes'][0]['verdict'] == 'unknown window'
    if seen == 'new':
        assert 'window_disputes' not in journal and windows.load(runtime) == {}  # no stale sample becomes proof
        return
    assert journal['window_disputes'] == [dict(program='claude', version='2.1.317', model=OPUS, conflict=[dict(window=200, seat='demo'), dict(window=500, seat='other')], exceeded=[])]
    compaction.save(runtime, 'demo', journal)        # a reload after the failed save ...
    journal.clear()
    journal.update(compaction.load(runtime, 'demo'))
    (runtime / 'statusline/context-demo.json').unlink()  # ... the footer gone ...
    boundary(native, 150)                            # ... and an append
    with monkeypatch.context() as patch:
        failing_saves(patch, failure)
        observe()
    assert [e['verdict'] for e in journal['sizes']] == ['unknown window', 'unknown window']
    observe()                                        # saves work again: the file records the disagreement
    assert windows.conflicted(windows.load(runtime), 'claude', '2.1.317', OPUS)
    assert 'window_disputes' not in journal and journal['count'] == 2


@pytest.mark.parametrize('failure', ['lock', 'write'])
def test_an_armed_window_never_prices_against_a_saved_disagreeing_one(callback, tmp_path, monkeypatch, failure):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    runtime = tmp_path / 'runtime'
    windows.record(runtime, 'claude', '2.1.317', OPUS, 500, 'd' * 64, 'other')
    assistant(native)
    sample(200)
    with monkeypatch.context() as patch:
        failing_saves(patch, failure)
        observe()                                    # arms 200; its conflict with 500 could not be saved
        assert journal['context_window']['window'] == 200
        boundary(native, 150)                        # large under 200, small under 500
        observe()
        observe()                                    # unchanged: the receipt's index no longer reaches the armed check
        assert journal['count'] == 1 and journal['sizes'][-1]['verdict'] == 'unknown window'
        compaction.save(runtime, 'demo', journal)
        journal.clear()
        journal.update(compaction.load(runtime, 'demo'))
        (runtime / 'statusline/context-demo.json').unlink()
        observe()                                    # reloaded, no footer, no armed window: the journal still holds it
        assert journal['count'] == 1 and journal['sizes'][-1]['verdict'] == 'unknown window'
    observe()
    assert windows.conflicted(windows.load(runtime), 'claude', '2.1.317', OPUS)
    assert 'window_disputes' not in journal and journal['count'] == 1


def test_a_carried_dispute_is_minimal_and_a_malformed_carry_is_kept(tmp_path):
    from quarterdeck import compaction_windows as windows
    two = [dict(window=200, seat='demo'), dict(window=500, seat='other')]
    good = dict(program='claude', version='2.1.317', model=OPUS, conflict=two, exceeded=[])
    sized = dict(good, conflict=two[:1], exceeded=[dict(size=250, seat='demo')])
    bad = [{'program': 'claude'}, dict(good, conflict=two[:1]), dict(good, conflict=[*two, dict(window=900, seat='x')]),
           dict(good, conflict=[two[1], two[0]]), dict(good, conflict=[dict(window=200, seat='bad seat'), two[1]]),
           dict(sized, exceeded=[dict(size=150, seat='demo')]),        # a size that exceeds nothing proves nothing
           dict(good, exceeded=[dict(size=900, seat='demo')]),          # not minimal: two windows need no size
           {k: v for k, v in good.items() if k != 'exceeded'}]
    name = ('claude', '2.1.317', OPUS)
    assert windows.disputes_of(None) == ([], [])
    assert windows.disputes_of('junk') == ([], ['junk'])
    assert windows.disputes_of([good, sized, *bad]) == (
        [(name, windows.Conflict(((200, 'demo'), (500, 'other')))),
         (name, windows.Conflict(((200, 'demo'),), ((250, 'demo'),)))], bad)
    assert windows.dispute_items(windows.disputes_of([good, sized])[0]) == [good, sized]
    held = windows.dispute({name: (500, 'd' * 64, 'other')}, name,
                           windows.Conflict.of([(100, 'a'), (200, 'b'), (500, 'other')], [(900, 'c')]))
    assert held[name] == windows.Conflict(((100, 'a'), (200, 'b')))  # two windows suffice
    assert windows.conflicted(held, *name) and windows.lookup(held, *name) is None
    assert windows.Conflict.of([(200, 'a')], [(200, 'b')]) is None     # equality is no contradiction
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    windows.record(runtime, 'claude', '2.1.317', OPUS, 500, 'd' * 64, 'other')
    windows.record(runtime, 'claude', '2.1.317', OPUS, 300, 'e' * 64, 'third')   # recorded: a conflict
    windows.record(runtime, 'claude', '2.1.317', OPUS, 700, 'f' * 64, 'fourth')  # a further window: evidence only
    assert windows.load(runtime)[name].windows == ((300, 'third'), (500, 'other'), (700, 'fourth'))
    before = windows.path(runtime).stat().st_mtime_ns
    assert windows.settle(runtime, [(name, windows.Conflict.of([(100, 'a'), (200, 'b')]))]) == []
    assert windows.path(runtime).stat().st_mtime_ns == before                     # any durable conflict suffices


def callback_cell(observe, name):
    cells = {key: cell.cell_contents for key, cell in zip(observe.__code__.co_freevars, observe.__closure__)}
    return cells[name]


@pytest.mark.parametrize('failure', ['lock', 'write'])
def test_a_full_carry_is_never_cut_short(callback, tmp_path, monkeypatch, failure):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(windows, 'MAX_DISPUTES', 2)
    windows.record(runtime, 'claude', '2.1.317', OPUS, 500, 'd' * 64, 'other')
    full = [dict(program='claude', version='2.1.317', model=model,
                 conflict=[dict(window=100, seat='a'), dict(window=200, seat='b')], exceeded=[])
            for model in ('claude-haiku-5-5', SONNET)]
    journal['window_disputes'] = deepcopy(full)       # the carry is full
    boundary(native, 150)
    sample(200)                                       # a new disagreement on a third tuple
    with monkeypatch.context() as patch:
        failing_saves(patch, failure)                 # ... and the write fails
        observe()
        assert len(journal['window_disputes']) == 3 and journal['window_disputes'][:2] == full
        assert journal['sizes'][0]['verdict'] == 'unknown window'
        compaction.save(runtime, 'demo', journal)      # reload
        journal.clear()
        journal.update(compaction.load(runtime, 'demo'))
        (runtime / 'statusline/context-demo.json').unlink()
        observe()
        assert len(journal['window_disputes']) == 3 and journal['count'] == 1
    observe()                                         # recorded at last, in one write
    tuples = windows.load(runtime)
    assert all(windows.conflicted(tuples, 'claude', '2.1.317', model) for model in ('claude-haiku-5-5', SONNET, OPUS))
    assert 'window_disputes' not in journal and journal['count'] == 1


@pytest.mark.parametrize('failure', ['lock', 'write'])
def test_a_dispute_crosses_a_real_fresh_successor(callback, tmp_path, monkeypatch, failure):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    runtime = tmp_path / 'runtime'
    windows.record(runtime, 'claude', '2.1.317', OPUS, 500, 'd' * 64, 'other')
    boundary(native, 150)
    sample(200)
    seat, launch = callback_cell(observe, 'seat'), callback_cell(observe, 'launch')
    with monkeypatch.context() as patch:
        failing_saves(patch, failure)
        observe()
        assert journal['window_disputes'] == [dict(program='claude', version='2.1.317', model=OPUS, conflict=[dict(window=200, seat='demo'), dict(window=500, seat='other')], exceeded=[])]
        successor = Native(tmp_path / 'successor.jsonl', 'claude', 'successor')
        launch.pid, launch.start, launch.at = 789, '789', '2030-01-01T00:00:00.500000+00:00'
        launch.when = claude.when(launch.at)
        (tmp_path / 'runtime/trusted/demo/record').write_text(str(successor.path))
        boundary(successor, 150)
        found = claude.compactions(successor.path)
        compaction.observe(seat, journal, successor.path, found, launch)   # a proved fresh successor
        assert journal['reason'] == 'proved fresh successor'
        assert journal['window_disputes'] == [dict(program='claude', version='2.1.317', model=OPUS, conflict=[dict(window=200, seat='demo'), dict(window=500, seat='other')], exceeded=[])]
        assert journal['count'] == 1 and journal['sizes'][0]['verdict'] == 'unknown window'
    compaction.observe(seat, journal, successor.path, claude.compactions(successor.path), launch)
    assert windows.conflicted(windows.load(runtime), 'claude', '2.1.317', OPUS)
    assert 'window_disputes' not in journal and journal['count'] == 1


def test_store_reads_never_block_and_take_only_strict_integers(tmp_path):
    import os
    from quarterdeck import compaction_windows as windows
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    os.mkfifo(windows.path(runtime))                 # a reader would block on it
    assert windows.load(runtime) is windows.UNREADABLE
    os.unlink(windows.path(runtime))
    entry = dict(program='claude', version=LINKED, model=OPUS, key='a' * 64, seat='other')
    windows.path(runtime).write_text(json.dumps({'format': 1, 'tuples': [dict(entry, window=1000000)]}))
    assert windows.lookup(windows.load(runtime), 'claude', LINKED, OPUS) == (1000000, 'a' * 64)  # the valid control
    for bad in (dict(entry, window=1000000.0), dict(entry, window=True), dict(entry, window=-1),
                dict(entry, window=2**63)):
        windows.path(runtime).write_text(json.dumps({'format': 1, 'tuples': [bad]}))
        assert windows.load(runtime) is windows.UNREADABLE
    windows.path(runtime).write_text(json.dumps({'format': True, 'tuples': []}))
    assert windows.load(runtime) is windows.UNREADABLE
    windows.path(runtime).write_text(json.dumps({'format': 1, 'tuples': [dict(entry, window=1)] * 2}))
    assert windows.load(runtime) is windows.UNREADABLE
    windows.path(runtime).write_text(' ' * (windows.MAX_BYTES + 1))
    assert windows.load(runtime) is windows.UNREADABLE


@pytest.mark.parametrize('variant', ['claude-opus-5-5[1m]', 'claude-opus-5-5-1m'])
def test_a_distinct_model_spelling_at_either_end_is_never_joined(callback, tmp_path, variant):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    boundary(native, 150)
    sample(1000000, model=variant)                  # the footer names another spelling than the record proves
    observe()
    assert journal['count'] == 1 and journal['sizes'][0]['verdict'] == 'unknown window'
    assert windows.load(tmp_path / 'runtime') == {}  # not authenticated, so never a tuple
    suffixed = Native(tmp_path / 'suffixed.jsonl', 'claude')
    assistant(suffixed, variant)
    close(suffixed, version='2.1.317')
    assert claude.compactions(suffixed.path).sizes[0].verdict == 'unknown model'  # no setting inferred for the past


def test_detail_shows_recorded_and_pending_holds_with_their_seats_and_writes_nothing(callback, tmp_path, monkeypatch):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    runtime = tmp_path / 'runtime'
    seat = callback_cell(observe, 'seat')
    windows.record(runtime, 'claude', '2.1.317', OPUS, 500, 'd' * 64, 'other')
    boundary(native, 150)
    sample(200)
    with monkeypatch.context() as patch:
        failing_saves(patch, 'write')
        observe()
    before = (windows.path(runtime).read_bytes(), deepcopy(journal))
    shown = compaction._held_detail(seat, journal)
    assert shown == f' · claude {OPUS} on 2.1.317 held (pending): 200 from demo, 500 from other'
    assert (windows.path(runtime).read_bytes(), journal) == before  # a detailed reading writes nothing
    assert 'd' * 64 not in shown
    observe()                                         # recovery: the file records it
    assert compaction._held_detail(seat, journal) == f' · claude {OPUS} on 2.1.317 held (recorded): 200 from demo, 500 from other'
    windows.path(runtime).write_text('not json')
    assert "window file is unreadable" in compaction._held_detail(seat, journal)
    assert windows.path(runtime).read_text() == 'not json'


def test_a_seats_own_change_of_window_is_shown_as_its_own(callback, tmp_path):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    assistant(native)
    sample(200)
    observe()
    sample(300)                                       # the same seat, the same tuple, another window
    observe()
    boundary(native, 120)
    observe()
    assert windows.load(tmp_path / 'runtime')[('claude', '2.1.317', OPUS)] == windows.Conflict(((200, 'demo'), (300, 'demo')))
    shown = compaction._held_detail(callback_cell(observe, 'seat'), journal)
    assert shown == f' · claude {OPUS} on 2.1.317 held (recorded): 200 from demo, 300 from demo'


def test_no_write_beyond_the_encoded_bound(tmp_path, monkeypatch):
    from quarterdeck import compaction_windows as windows
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    assert windows.record(runtime, 'claude', '2.1.317', OPUS, 500, 'd' * 64, 'other')
    saved = windows.path(runtime).read_bytes()
    monkeypatch.setattr(windows, 'MAX_BYTES', len(saved) + 10)
    assert not windows.record(runtime, 'claude', '2.1.317', SONNET, 500, 'e' * 64, 'other')  # would outgrow the bound
    name = ('claude', '2.1.317', SONNET)
    conflict = windows.Conflict.of([(100, 'a'), (200, 'b')])
    assert windows.settle(runtime, [(name, conflict)]) == [(name, conflict)]
    assert windows.path(runtime).read_bytes() == saved


@pytest.mark.parametrize('saved,armed', [(500, 200), (100, 200)], ids=['descending', 'ascending'])
@pytest.mark.parametrize('first_save', ['succeeds', 'fails'])
def test_the_armed_only_disagreement_is_canonical_in_file_and_journal(callback, tmp_path, monkeypatch,
                                                                      saved, armed, first_save):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    runtime = tmp_path / 'runtime'
    windows.record(runtime, 'claude', '2.1.317', SONNET, 400, 'f' * 64, 'other')  # an unrelated proved tuple
    assistant(native)
    sample(armed)
    (runtime / 'compaction-windows.json').rename(runtime / 'kept.json')          # the file is absent ...
    with monkeypatch.context() as patch:
        failing_saves(patch, 'write')                                            # ... and the sample cannot save
        observe()
    assert journal['context_window']['window'] == armed and 'window_disputes' not in journal
    (runtime / 'kept.json').rename(runtime / 'compaction-windows.json')
    windows.record(runtime, 'claude', '2.1.317', OPUS, saved, 'd' * 64, 'other')  # another seat saves its window
    boundary(native, 150)                             # the footer keeps its stamp: armed, not taken
    expected = [dict(window=w, seat=s) for w, s in sorted([(saved, 'other'), (armed, 'demo')])]
    if first_save == 'succeeds':
        observe()
        assert 'window_disputes' not in journal
    else:
        with monkeypatch.context() as patch:
            failing_saves(patch, 'lock')
            observe()
        assert journal['window_disputes'] == [dict(program='claude', version='2.1.317', model=OPUS, conflict=expected,
                                                   exceeded=[])]
        compaction.save(runtime, 'demo', journal)      # reload, the footer gone
        journal.clear()
        journal.update(compaction.load(runtime, 'demo'))
        (runtime / 'statusline/context-demo.json').unlink()
        observe()                                     # recovery
        assert 'window_disputes' not in journal
    tuples = windows.load(runtime)
    assert tuples is not windows.UNREADABLE          # the file stays readable
    assert windows.recorded(tuples, ('claude', '2.1.317', OPUS))
    assert json.loads(windows.path(runtime).read_text())['tuples'][0]['conflict'] == expected
    assert windows.lookup(tuples, 'claude', '2.1.317', SONNET) == (400, 'f' * 64)  # unrelated tuples still usable
    assert journal['count'] == 1 and journal['sizes'][0]['verdict'] == 'unknown window'


def test_detail_skips_malformed_sizes(tmp_path):
    seat = SimpleNamespace(name='demo', ship=SimpleNamespace(runtime=tmp_path), spec=SimpleNamespace(harness='claude'))
    data = {'sizes': [dict(verdict='unknown window', model=['not text'], version='2.1.317'),
                      dict(verdict='unknown window', model=OPUS, version={'not': 'text'}),
                      dict(verdict='unknown window', model='', version='2.1.317'), 'not a dict']}
    assert compaction._held_detail(seat, data) == ''


def test_public_status_keeps_its_summary_and_alert_lines(person):
    from quarterdeck import compaction_windows as windows
    boundary(person.native, 100)
    compaction.tick(person.seat)
    runtime = person.ship.runtime
    windows.record(runtime, 'claude', '2.1.317', OPUS, 200, 'a' * 64, 'other')
    windows.record(runtime, 'claude', '2.1.317', OPUS, 300, 'b' * 64, 'third')
    detailed = compaction.status(person.seat)
    assert detailed.endswith(f' · claude {OPUS} on 2.1.317 held (recorded): 200 from other, 300 from third')
    summary = compaction.status(person.seat, summary=True)
    assert 'held' not in summary and summary == detailed.split(' · claude ')[0]
    assert compaction.status(person.seat, alerts_only=True) is None
    before = windows.path(runtime).read_bytes()
    compaction.status(person.seat)
    assert windows.path(runtime).read_bytes() == before


@pytest.mark.parametrize('order', ['window first', 'summaries first'])
def test_a_summary_larger_than_the_window_holds_the_tuple_whatever_the_order(callback, tmp_path, order):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    runtime = tmp_path / 'runtime'
    windows.record(runtime, 'claude', '2.1.317', SONNET, 400, 'f' * 64, 'other')  # an unrelated proved tuple
    if order == 'window first':
        boundary(native, 90)
        sample(200)
        observe()
        assert journal['sizes'][0]['verdict'] == 'small'  # priced before any contradiction: it stands
        boundary(native, 250)                             # its own size exceeds the window the tuple supplies
        observe()
        assert [e['verdict'] for e in journal['sizes']] == ['small', 'unknown window']
        assert journal['count'] == 1
    else:
        boundary(native, 90)                              # small at 200 ...
        boundary(native, 250)                             # ... but this one contradicts 200
        sample(200)
        observe()                                         # found before any receipt: neither is discounted
        assert [e['verdict'] for e in journal['sizes']] == ['unknown window', 'unknown window']
        assert journal['count'] == 2
    saved = json.loads(windows.path(runtime).read_text())['tuples']
    entry = next(item for item in saved if item['model'] == OPUS)
    assert entry['conflict'] == [dict(window=200, seat='demo')]             # the candidate window and its origin
    assert entry['exceeded'] == [dict(size=250, seat='demo')]               # the size and its reporting seat, apart
    assert windows.lookup(windows.load(runtime), 'claude', '2.1.317', SONNET) == (400, 'f' * 64)
    assert compaction._held_detail(callback_cell(observe, 'seat'), journal).endswith(
        f'claude {OPUS} on 2.1.317 held (recorded): 200 from demo; a summary of 250 from demo exceeds it')


def test_a_summary_equal_to_the_window_is_no_contradiction(callback, tmp_path):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    boundary(native, 200)
    sample(200)
    observe()
    assert journal['sizes'][0]['verdict'] == 'large' and 'window_disputes' not in journal
    assert windows.lookup(windows.load(tmp_path / 'runtime'), 'claude', '2.1.317', OPUS) is not None


@pytest.mark.parametrize('failure', ['lock', 'write'])
def test_a_size_contradiction_against_another_seats_window_is_carried_and_recovered(callback, tmp_path,
                                                                                    monkeypatch, failure):
    from quarterdeck import compaction_windows as windows
    native, sample, observe, journal = callback
    runtime = tmp_path / 'runtime'
    windows.record(runtime, 'claude', '2.1.317', OPUS, 200, 'd' * 64, 'other')  # another seat's window
    boundary(native, 90)
    boundary(native, 250)
    with monkeypatch.context() as patch:
        failing_saves(patch, failure)
        observe()
    carried = dict(program='claude', version='2.1.317', model=OPUS, conflict=[dict(window=200, seat='other')],
                   exceeded=[dict(size=250, seat='demo')])
    assert journal['window_disputes'] == [carried] and journal['count'] == 2
    assert compaction._held_detail(callback_cell(observe, 'seat'), journal).endswith(
        'held (pending): 200 from other; a summary of 250 from demo exceeds it')
    compaction.save(runtime, 'demo', journal)
    journal.clear()
    journal.update(compaction.load(runtime, 'demo'))
    observe()                                         # recovery
    assert 'window_disputes' not in journal and journal['count'] == 2
    assert windows.load(runtime)[('claude', '2.1.317', OPUS)] == windows.Conflict(((200, 'other'),), ((250, 'demo'),))
