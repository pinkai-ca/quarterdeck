"""Synthetic Codex records only. Reporting a completion must never grant reader credit."""
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from quarterdeck import release_rehearsal as rr
from quarterdeck.harness import codex, codex_rehearsal as rehearsal
from .test_codex_completed_items_ordinary import (
    ITEMS, completed, counted_message, invalid_metadata, row, summarized, versioned, write,
)
from .test_codex_checkpoint_metadata import variants
from .test_release_rehearsal import StandIn, quiet_sweep, run, ship, stand_in_invoke  # noqa: F401


PRIVATE = 'PrivateFutureKey'
VERSION = '0.177.1'


def observe(tmp_path, *middle, version=VERSION):
    return rehearsal.record_structure(write(tmp_path, versioned(version, *middle)))['turn_facts']


@pytest.mark.parametrize(('count', 'kind', 'sign', 'failure'), [
    (0, 'integer', 'zero', 'none'), (1, 'integer', 'positive', 'none'),
    (-1, 'integer', 'negative', 'count-negative'), (False, 'boolean', 'invalid', 'payload-shape'),
    (None, 'null', 'invalid', 'payload-shape'), ('1', 'string', 'invalid', 'payload-shape'),
    (1.0, 'float', 'invalid', 'payload-shape'),
])
def test_exact_count_and_real_reader_agree(tmp_path, count, kind, sign, failure):
    path = write(tmp_path, versioned(VERSION, counted_message(count=count)))
    before = path.read_bytes()
    facts = rehearsal.record_structure(path)['turn_facts']
    message, = facts['rows']
    assert message['payload']['types']['content_token_count'] == kind and message['count'] == sign
    assert facts['first_failure'] == message['failure'] == failure
    assert (codex.state(path).pending_tools == ()) == (failure == 'none')
    assert path.read_bytes() == before


def test_future_release_is_measured_without_credit_or_content(tmp_path):
    message = counted_message()
    item = message['payload']['item']
    item.update(id=PRIVATE, **{PRIVATE: PRIVATE})
    item['content'][0].update(text=PRIVATE, **{PRIVATE: PRIVATE})
    message['payload'].update(thread_id=PRIVATE, turn_id=PRIVATE, **{PRIVATE: PRIVATE})
    del item['phase']
    reasoning = summarized([PRIVATE, '', None, False], [PRIVATE])
    rows = versioned('99.99.99', message, reasoning)
    rows[0]['payload']['id'] = rows[1]['payload']['turn_id'] = PRIVATE
    path = write(tmp_path, rows)
    facts = rehearsal.record_structure(path)['turn_facts']
    assert PRIVATE not in json.dumps(facts)
    assert facts['coverage'] == 'complete' and facts['first_failure'] == 'count-version'
    agent, reason = facts['rows']
    assert agent['item']['types']['phase'] == 'absent'
    assert agent['item']['extra'] == agent['payload']['extra'] == 1
    assert agent['thread_id_matches'] and agent['turn_id_matches']
    assert agent['content_failure'] == 'content-shape'
    assert reason['failure'] == 'raw-content'
    assert reason['raw'] == dict(count=1, types=['string'], empty_strings=False)
    assert reason['summary'] == dict(count=4, types=['boolean', 'null', 'string'], empty_strings=True)
    assert codex.state(path).pending_tools is None


def test_each_version_and_each_failure_comes_from_the_reader(tmp_path, monkeypatch):
    middle = [completed(item) for item in ITEMS] + variants() + [summarized()]
    assert observe(tmp_path, *middle)['first_failure'] == 'none'
    assert observe(tmp_path, summarized(), version='99.99.99')['first_failure'] == 'summary-version'
    for _, invalid in invalid_metadata():
        facts = observe(tmp_path, invalid, version='0.166.0')
        assert facts['first_failure'] not in ('none', 'unknown')
    # Both paths must call the same predicate. A second validator in the observer would disagree.
    monkeypatch.setattr(codex, 'completion_failure', lambda payload, version, dated: 'sentinel')
    path = write(tmp_path, versioned(VERSION, counted_message()))
    assert rehearsal.record_structure(path)['turn_facts']['first_failure'] == 'sentinel'
    assert codex.state(path).pending_tools is None


def test_dated_row_ids_and_clock_order_are_independent_of_the_first_failure(tmp_path):
    message = completed(dict(ITEMS[1], id=''))
    message['timestamp'] = PRIVATE
    message['payload'].update(thread_id='', turn_id=None, started_at_ms=-1, completed_at_ms=-2)
    facts = observe(tmp_path, message, counted_message(count=-1))
    first, second = facts['rows']
    assert not first['dated'] and first['timestamp'] == 'string'
    assert first['failure'] == facts['first_failure'] == 'timestamp' and second['failure'] == 'count-negative'
    assert first['start'] == first['end'] == 'negative' and first['ordered'] is False
    assert first['thread'] == first['turn'] == first['identity'] == 'invalid'
    assert first['count'] == 'absent'
    del message['timestamp'], message['payload']['turn_id'], message['payload']['item']['id']
    message['payload']['started_at_ms'] = True
    missing, = observe(tmp_path, message)['rows']
    assert missing['turn'] == missing['identity'] == missing['timestamp'] == 'absent'
    assert missing['start'] == 'invalid' and missing['ordered'] == 'unknown'


def test_reasoning_shapes_never_collapse_absent_invalid_and_empty(tmp_path):
    absent, invalid, empty = (summarized([]) for _ in range(3))
    item = absent['payload']['item']
    del item['raw_content'], item['summary_text']
    invalid['payload']['item'].update(raw_content=False, summary_text=None)
    a, b, c, d = observe(tmp_path, absent, invalid, empty, summarized(['']))['rows']
    assert a['raw'] == a['summary'] == 'absent'
    assert b['raw'] == 'boolean' and b['summary'] == 'null'
    assert c['raw']['count'] == c['summary']['count'] == 0 and c['failure'] == 'none'
    assert d['failure'] == 'summary-part'


def test_later_metadata_never_grants_credit_to_an_earlier_form(tmp_path):
    path = write(tmp_path, [counted_message(), row('session_meta', dict(cli_version=VERSION)), counted_message()])
    before, after = rehearsal.record_structure(path)['turn_facts']['rows']
    assert before['version'] == 'absent' and before['failure'] == 'count-version'
    assert after['version'] == 'present' and after['failure'] == 'none'
    future = completed(dict(type=PRIVATE, id=PRIVATE, **{PRIVATE: PRIVATE}))
    facts = observe(tmp_path, future)
    assert facts['rows'][0]['kind'] == 'other' and facts['first_failure'] == 'item-kind'
    assert PRIVATE not in json.dumps(facts)


def test_process_links_look_back_only_and_cannot_finish_an_opaque_call(tmp_path):
    call = row('response_item', dict(type='custom_tool_call', name='exec', input=PRIVATE, call_id=PRIVATE))
    out = row('response_item', dict(type='custom_tool_call_output', call_id=PRIVATE,
                                    output=json.dumps(dict(session_id=739512))))
    command = completed(dict(ITEMS[3], id=PRIVATE, process_id='739512', cwd=PRIVATE))
    early = dict(command, timestamp='2020-01-01T00:00:00Z')
    path = write(tmp_path, versioned(VERSION, command, call, early, out, command))
    facts = rehearsal.record_structure(path)['turn_facts']
    before, _, reversed_time, output, after = facts['rows']
    assert before['item_call'] == 'no-prior' and reversed_time['item_call'] == 'reversed-clock'
    assert output['call_link'] == after['item_call'] == after['item_output'] == after['process_session'] == 'prior'
    assert after['process_call'] == 'no-prior' and after['process'] == 'present'
    assert PRIVATE not in json.dumps(facts) and '739512' not in json.dumps(facts)
    assert codex.state(path).pending_tools is None
    assert observe(tmp_path, call, call, command)['rows'][-1]['item_call'] == 'unknown'
    end = row('event_msg', dict(type='task_complete'))
    start = row('event_msg', dict(type='task_started'))
    assert observe(tmp_path, call, end, start, command)['rows'][-1]['item_call'] == 'no-prior'
    command['payload']['item']['id'] = []
    assert observe(tmp_path, command)['rows'][0]['item_call'] == 'invalid'


@pytest.mark.parametrize('gap', ['line-limit', 'shape-limit', 'fact-limit', 'syntax', 'unfinished', 'ordinal', 'wrong-kind'])
def test_a_cut_or_gap_cannot_report_no_failures_or_absence(tmp_path, gap):
    rows = versioned(VERSION, counted_message())
    if gap == 'shape-limit':
        rows += [row('turn_context', {'model': 'synthetic'} if i % 2 else {}) for i in range(601)]
    if gap == 'fact-limit':
        rows += [counted_message()] * rehearsal.FACT_LIMIT
    if gap == 'ordinal':
        rows[0]['ordinal'], rows[1]['ordinal'] = 1, 3
    if gap == 'wrong-kind':
        rows[-2]['type'] = 'response_item'
    path = write(tmp_path, rows)
    if gap == 'syntax':
        path.write_bytes(b'{\n' + path.read_bytes())
    if gap == 'unfinished':
        path.write_bytes(path.read_bytes().rstrip(b'\n'))
    facts = rehearsal.record_structure(path, limit=2 if gap == 'line-limit' else rehearsal.RECORD_LINES)['turn_facts']
    assert facts['coverage'] == facts['first_failure'] == facts['completions'] == 'unknown'
    assert len(facts['rows']) <= rehearsal.FACT_LIMIT
    assert observe(tmp_path)['completions'] == 0


class WithFacts(StandIn):
    def exercise(self, origin, bundle, reading, **kwargs):
        exercise = super().exercise(origin, bundle, reading, **kwargs)

        def capture(copied, *args):
            exercise(copied, *args)
            path = write(copied.folder.parent, versioned(VERSION, *[completed(ITEMS[3])] * rehearsal.FACT_LIMIT))
            reading['record'] = rehearsal.record_structure(path)
            self.record = path
        return capture


def test_both_versions_retain_the_bounded_rows_after_cleanup_without_an_extra_input(ship, tmp_path):
    adapter, invoke = WithFacts(), stand_in_invoke()
    result = run(ship, tmp_path, adapter=adapter, live=True, invoke=invoke)
    assert not adapter.record.exists() and result.paid_turns == 4 and len(invoke.calls) == 2
    assert result.held is None and result.bound is None and result.fence['unchanged']
    folder = Path(result.evidence)
    saved = json.loads((folder / 'result.json').read_bytes())
    for side in ('candidate', 'baseline'):
        live = saved['versions'][side]['live']
        assert live['record']['turn_facts']['completions'] == rehearsal.FACT_LIMIT
        assert live['cases']['tool']['verdict'] == 'failed' and live['cases']['launch']['verdict'] == 'passed'
    assert max(p.stat().st_size for p in folder.iterdir()) <= rr.FILE_BYTES
    assert sum(p.stat().st_size for p in folder.iterdir()) <= rr.RUN_BYTES - rr.HELD_RESERVE
    again = run(ship, tmp_path, adapter=adapter, live=True, invoke=invoke)
    assert 'one live attempt' in again.held and again.paid_turns == 0


def test_optional_rows_cannot_push_a_whole_result_into_a_hold(tmp_path, monkeypatch):
    facts = observe(tmp_path, counted_message())
    evidence = rr.Evidence(tmp_path, 'codex', 'generated')
    result = rr.Result('generated', 'codex', True, paid_turns=2)
    record = dict(turn_facts=facts)
    result.versions = dict(candidate=dict(identity={}, live=dict(record=record)))
    monkeypatch.setattr(rr, 'FILE_BYTES', len(evidence.encoded(dict(candidate=facts))) + 10)
    rr._report(evidence, result, None)
    assert result.held is result.bound is None and result.paid_turns == 2
    assert json.loads((evidence.folder / 'turn-facts.json').read_bytes()) == dict(candidate=facts)
    assert json.loads((evidence.folder / 'result.json').read_bytes())['versions'] == result.versions


def test_no_space_for_optional_facts_preserves_the_run_reserve(tmp_path, monkeypatch):
    evidence = rr.Evidence(tmp_path, 'codex', 'generated')
    result = rr.Result('generated', 'codex', True, paid_turns=2)
    result.versions = dict(candidate=dict(identity={}, live=dict(record={})))
    required = len(evidence.encoded(asdict(result))) + len(evidence.encoded(rr.report_text(result)))
    monkeypatch.setattr(rr, 'RUN_BYTES', rr.HELD_RESERVE + required)
    result.versions['candidate']['live']['record']['turn_facts'] = observe(tmp_path, counted_message())
    rr._report(evidence, result, None)
    assert result.held is result.bound is None and evidence.written == required
    assert json.loads((evidence.folder / 'result.json').read_bytes()) == asdict(result)
    assert not (evidence.folder / 'turn-facts.json').exists()
