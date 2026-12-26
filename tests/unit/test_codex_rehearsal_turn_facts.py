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
    assert facts['first_failure'] == 'opaque-call'
    assert before['item_call'] == 'no-prior' and reversed_time['item_call'] == 'reversed-clock'
    assert output['call_link'] == after['item_call'] == after['item_output'] == 'prior'
    assert output['role'] == 'opaque' and 'result' not in output
    assert after['process_session'] == 'no-prior'
    assert after['process_call'] == 'no-prior' and after['process'] == 'present'
    assert PRIVATE not in json.dumps(facts) and '739512' not in json.dumps(facts)
    assert codex.state(path).pending_tools is None
    assert observe(tmp_path, call, call, command)['rows'][-1]['item_call'] == 'unknown'
    end = row('event_msg', dict(type='task_complete'))
    start = row('event_msg', dict(type='task_started'))
    assert observe(tmp_path, call, end, start, command)['rows'][-1]['item_call'] == 'no-prior'
    command['payload']['item']['id'] = []
    assert observe(tmp_path, command)['rows'][0]['item_call'] == 'invalid'


def process_call(identity, name='exec_command', **arguments):
    return row('response_item', dict(type='function_call', name='functions.' + name, call_id=identity,
                                     arguments=json.dumps(arguments)))


def process_out(identity, **result):
    return row('response_item', dict(type='function_call_output', call_id=identity, output=json.dumps(result)))


def running():
    return process_call(PRIVATE, cmd=PRIVATE), process_out(PRIVATE, session_id=739512)


def command_item():
    return completed(dict(ITEMS[3], id=PRIVATE, process_id='739512'))


@pytest.mark.parametrize('numbered', [False, True])
def test_native_origin_continuation_and_terminal_associations(tmp_path, numbered):
    rows = versioned(VERSION, *running(), command_item(),
                     process_call('again', 'write_stdin', session_id='739512', chars=PRIVATE),
                     process_out('again', metadata=dict(session_id=739512)),
                     process_call('last', 'write_stdin', session_id=739512), process_out('last', exit_code=1),
                     process_call('direct'), process_out('direct', exit_code=0))
    if numbered:
        for ordinal, entry in enumerate(rows, 7):
            entry['ordinal'] = ordinal
    path = write(tmp_path, rows)
    facts = rehearsal.record_structure(path)['turn_facts']
    assert facts['links_known'] and facts['first_failure'] == 'none'
    start, origin, command, again, resumed, last, terminal, _, direct = facts['rows']
    assert start['role'] == 'exec_command' and origin['result_link'] == 'origin'
    assert command['item_call'] == command['item_output'] == command['process_session'] == 'prior'
    assert again['input_type'] == 'string' and last['input_type'] == 'integer'
    assert again['input_link'] == last['input_link'] == terminal['input_link'] == 'prior'
    assert [r['origin_back'] for r in (command, again, resumed, last, terminal)] == [1, 2, 3, 4, 5]
    assert resumed['return_matches'] is True and resumed['result_link'] == 'continuation'
    assert terminal['result_link'] == 'terminal' and direct['result_link'] == 'direct'
    assert PRIVATE not in json.dumps(facts) and '739512' not in json.dumps(facts)
    assert codex.state(path).pending_tools == ()


def test_distinct_processes_can_end_out_of_order_without_disclosing_handles(tmp_path):
    facts = observe(tmp_path, *running(), process_call('next'), process_out('next', session_id='739513'),
                    process_call('one', 'write_stdin', session_id=739513), process_out('one', exit_code=0),
                    process_call('two', 'write_stdin', session_id='739512'), process_out('two', exit_code=0))
    rows = facts['rows']
    assert facts['links_known'] and rows[5]['result_link'] == rows[7]['result_link'] == 'terminal'
    assert rows[5]['origin_back'] == 2 and rows[7]['origin_back'] == 6
    assert '73951' not in json.dumps(facts)


def test_native_session_survives_a_turn_but_same_turn_association_does_not(tmp_path):
    facts = observe(tmp_path, *running(), row('event_msg', dict(type='task_complete')),
                    row('event_msg', dict(type='task_started')), command_item(),
                    process_call('resume', 'write_stdin', session_id=739512), process_out('resume', exit_code=0))
    assert facts['first_failure'] == 'none' and not facts['links_known']
    assert facts['rows'][2]['process_session'] == 'unknown'
    assert facts['rows'][3]['input_link'] == 'no-prior'
    assert facts['rows'][4]['result_link'] == 'unknown' and 'origin_back' not in facts['rows'][4]


@pytest.mark.parametrize(('arguments', 'kind', 'link'), [
    ({}, 'absent', 'absent'), (dict(session_id=None), 'null', 'invalid'),
    (dict(session_id=True), 'boolean', 'invalid'), (dict(session_id=739513), 'integer', 'no-prior'),
])
def test_exit_alone_cannot_identify_the_prior_process(tmp_path, arguments, kind, link):
    facts = observe(tmp_path, *running(), process_call('last', 'write_stdin', **arguments),
                    process_out('last', exit_code=0))
    call, output = facts['rows'][-2:]
    assert call['input_type'] == kind and call['input_link'] == output['input_link'] == link
    assert output['result'] == 'exit' and output['result_link'] == 'unknown'
    assert facts['first_failure'] == 'session-unjoined' and not facts['links_known']


@pytest.mark.parametrize('problem', ['origins', 'duplicate', 'wrong-return', 'overlap', 'reuse'])
def test_ambiguity_invalidates_even_earlier_session_links(tmp_path, problem):
    call, output = running()
    follow = process_call('more', 'write_stdin', session_id=739512)
    extra = {
        'origins': [process_call('second'), process_out('second', session_id=739512)],
        'duplicate': [output],
        'wrong-return': [follow, process_out('more', session_id=739513)],
        'overlap': [follow, process_call('overlap', 'write_stdin', session_id=739512)],
        'reuse': [follow, process_out('more', exit_code=0), process_call('new'), process_out('new', session_id=739512)],
    }
    facts = observe(tmp_path, call, output, command_item(), *extra[problem], command_item(),
                    process_call('last', 'write_stdin', session_id=739512), process_out('last', exit_code=0))
    rows = facts['rows']
    assert not facts['links_known']
    assert rows[2]['process_session'] == rows[-3]['process_session'] == 'unknown'
    assert rows[1]['result_link'] == rows[-1]['result_link'] == 'unknown'
    if problem == 'duplicate':
        assert rows[3]['duplicate'] and rows[-3]['item_output'] == 'unknown'
    if problem == 'wrong-return':
        assert rows[4]['return_matches'] is False and facts['first_failure'] == 'session-unjoined'
    assert all('origin_back' not in r for r in rows)
    assert '73951' not in json.dumps(facts)


@pytest.mark.parametrize('problem', ['no-start', 'no-end', 'neither', 'nested', 'different-end', 'missing-first',
                                     'missing-middle', 'missing-last', 'jump'])
def test_unproved_segment_withdraws_same_turn_and_process_links(tmp_path, problem):
    rows = versioned(VERSION, *running(), command_item())
    if problem in ('no-end', 'neither'):
        rows.pop()
    if problem in ('no-start', 'neither'):
        rows.pop(1)
    if problem == 'nested':
        rows.insert(-2, rows[1])
    if problem == 'different-end':
        rows[1]['payload']['turn_id'] = 'turn-example'
        rows[-1]['payload']['turn_id'] = 'other'
    if problem.startswith('missing-') or problem == 'jump':
        for ordinal, entry in enumerate(rows):
            entry['ordinal'] = ordinal
        if problem == 'jump':
            rows[-1]['ordinal'] += 1
        else:
            del rows[{'missing-first': 0, 'missing-middle': 4, 'missing-last': -1}[problem]]['ordinal']
    facts = rehearsal.record_structure(write(tmp_path, rows))['turn_facts']
    assert facts['coverage'] == facts['first_failure'] == 'unknown' and not facts['links_known']
    command = facts['rows'][-1]
    assert command['item_call'] == command['item_output'] == command['process_session'] == 'unknown'


@pytest.mark.parametrize(('kind', 'label'), [('response_item', 'response-unknown'), ('event_msg', 'event-unknown')])
def test_native_dispatch_identifies_a_blind_row_before_the_completion(tmp_path, kind, label):
    future = row(kind, dict(type=PRIVATE))
    path = write(tmp_path, versioned(VERSION, future, counted_message()))
    facts = rehearsal.record_structure(path)['turn_facts']
    assert facts['first_failure'] == label and not facts['links_known']
    assert PRIVATE not in json.dumps(facts) and codex.state(path).pending_tools is None
    assert observe(tmp_path, future, counted_message(count=-1))['first_failure'] == label
    assert observe(tmp_path, counted_message(count=-1), future)['first_failure'] == 'count-negative'
    assert observe(tmp_path, counted_message())['first_failure'] == 'none'


def test_known_response_type_still_uses_the_reader_for_bad_blocks(tmp_path):
    message = row('response_item', dict(type='message', role='assistant', content=[dict(type=PRIVATE)]))
    facts = observe(tmp_path, message, counted_message(count=-1))
    assert facts['first_failure'] == 'response-unknown' and facts['rows'][0]['failure'] == 'count-negative'
    assert not facts['links_known'] and PRIVATE not in json.dumps(facts)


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


def test_the_tool_failure_is_the_readers_first_predicate(tmp_path, monkeypatch):
    call = row('response_item', dict(type='function_call', name='write_stdin', call_id=PRIVATE,
                                     arguments=json.dumps(dict(session_id=51))))
    output = row('response_item', dict(type='function_call_output', call_id=PRIVATE,
                                       output=json.dumps(dict(exit_code=0))))
    assert observe(tmp_path, output)['first_failure'] == 'output-unjoined'
    facts = observe(tmp_path, call, output, counted_message(count=-1))
    assert facts['first_failure'] == 'session-unjoined'
    assert facts['rows'][1]['call_link'] == 'prior'
    assert observe(tmp_path, call, call)['first_failure'] == 'duplicate-call'
    monkeypatch.setattr(codex._Reader, 'process_output', lambda self, *args: self.tool_gap('sentinel'))
    assert observe(tmp_path, call, output)['first_failure'] == 'sentinel'


class WithFacts(StandIn):
    turn_evidence = staticmethod(rehearsal.turn_evidence)

    def exercise(self, origin, bundle, reading, **kwargs):
        exercise = super().exercise(origin, bundle, reading, **kwargs)

        def capture(copied, *args):
            exercise(copied, *args)
            rows = versioned(bundle.version, *[completed(ITEMS[3])] * rehearsal.FACT_LIMIT)
            self.record = write(copied.folder.parent, rows)
            reading.update(tool=dict(typed=True), plain=dict(typed=True, ended=True), tool_turns_matched=1,
                           record=rehearsal.record_structure(self.record, expected_version=bundle.version))
        return capture


def test_both_versions_retain_the_bounded_rows_after_cleanup_without_an_extra_input(ship, tmp_path):
    adapter, invoke = WithFacts(), stand_in_invoke()
    result = run(ship, tmp_path, adapter=adapter, live=True, invoke=invoke)
    assert not adapter.record.exists() and result.paid_turns == 4 and len(invoke.calls) == 2
    assert result.held is None and result.bound is None and result.fence['unchanged']
    folder = Path(result.evidence)
    saved = json.loads((folder / 'result.json').read_bytes())
    extra = json.loads((folder / 'turn-facts.json').read_bytes())
    for side, version in [('candidate', VERSION), ('baseline', '0.166.0')]:
        live = saved['versions'][side]['live']
        assert saved['versions'][side]['identity']['version'] == version
        assert 'turn_facts' not in live['record']
        assert extra[side]['complete'] and extra[side]['bound']
        assert extra[side]['facts']['completions'] == rehearsal.FACT_LIMIT
        assert live['cases']['tool']['verdict'] == 'failed' and live['cases']['launch']['verdict'] == 'passed'
    assert max(p.stat().st_size for p in folder.iterdir()) <= rr.FILE_BYTES
    assert sum(p.stat().st_size for p in folder.iterdir()) <= rr.RUN_BYTES - rr.HELD_RESERVE
    again = run(ship, tmp_path, adapter=WithFacts(), live=True, invoke=invoke)
    assert 'one live attempt' in again.held and again.paid_turns == 0


@pytest.mark.parametrize('problem', ['wrong-version', 'wrong-bundle', 'cut', 'missing-turn',
                                     'retained', 'held', 'links'])
def test_unbound_or_incomplete_readings_are_never_complete(tmp_path, problem):
    path = write(tmp_path, versioned(VERSION, counted_message()))
    expected = 'other' if problem == 'wrong-version' else VERSION
    facts = rehearsal.record_structure(path, limit=2 if problem == 'cut' else 100, expected_version=expected)['turn_facts']
    result = rr.Result('generated', 'codex', True, fence=dict(unchanged=True))
    live = dict(ran_matches=problem != 'wrong-bundle', ran=[PRIVATE], record={}, tool=dict(typed=True),
                plain=dict(typed=True, ended=True), tool_turns_matched=0 if problem == 'missing-turn' else 1,
                teardown=dict(exit=0, retained=problem == 'retained'))
    identity = dict(program='codex', version=expected, manifest_digest=PRIVATE)
    result.versions['candidate'] = dict(live=live, identity=identity)
    if problem == 'links':
        facts['links_known'] = False
    if problem == 'held':
        result.held = 'held'
    extra = rehearsal.turn_evidence(result, dict(candidate=facts))
    assert not extra['candidate']['complete'] and 'baseline' not in extra
    assert PRIVATE not in json.dumps(extra)


def report_fixture(tmp_path):
    evidence = rr.Evidence(tmp_path, 'codex', 'generated')
    result = rr.Result('generated', 'codex', True, paid_turns=2)
    result.versions = dict(candidate=dict(identity={}, live=dict(record={'existing': 'x' * 3000})))
    return evidence, result


@pytest.mark.parametrize('problem', ['near-file', 'oversized', 'aggregate', 'storage', 'observer', 'required'])
def test_standard_evidence_always_has_priority(tmp_path, monkeypatch, problem):
    evidence, result = report_fixture(tmp_path)
    original = asdict(result)
    size = len(evidence.encoded(original))
    delivered, writes = [], []
    if problem in ('near-file', 'oversized'):
        monkeypatch.setattr(rr, 'FILE_BYTES', size - int(problem == 'oversized'))
    if problem == 'aggregate':
        required = size + len(evidence.encoded(rr.report_text(result)))
        monkeypatch.setattr(rr, 'RUN_BYTES', rr.HELD_RESERVE + required)
    result.versions['candidate']['live']['record']['turn_facts'] = observe(tmp_path, counted_message())
    save = evidence.write

    def write_result(name, *args, **kwargs):
        writes.append(name)
        if (problem, name) in (('storage', 'turn-facts.pending'), ('required', 'result.json')):
            raise OSError(PRIVATE)
        return save(name, *args, **kwargs)

    def observe_result(*args):
        if problem == 'observer':
            raise RuntimeError(PRIVATE)
        return rehearsal.turn_evidence(*args)

    monkeypatch.setattr(evidence, 'write', write_result)
    rr._report(evidence, result, delivered.append, turn_evidence=observe_result)
    assert writes[:3] == ['result.json', 'report.txt', 'delivery.json']
    assert result.delivered and delivered == [rr.report_text(result)] and result.paid_turns == 2
    assert (evidence.folder / 'turn-facts.json').exists() == (problem == 'near-file')
    assert evidence.written <= rr.RUN_BYTES
    if problem == 'oversized':
        assert result.held == result.bound == rr.OVERSIZED
        assert result.versions == dict(candidate=dict(identity={}))
    else:
        assert result.held is result.bound is None
        if problem != 'required':
            assert json.loads((evidence.folder / 'result.json').read_bytes()) == original


def test_record_observer_exception_leaves_the_original_reading_intact(tmp_path, monkeypatch):
    path = write(tmp_path, versioned(VERSION, counted_message()))
    original = rehearsal.record_structure(path)
    original.pop('turn_facts')

    def fail(*args):
        raise RuntimeError(PRIVATE)
    monkeypatch.setattr(rehearsal._TurnFacts, 'take', fail)
    observed = rehearsal.record_structure(path)
    assert observed.pop('turn_facts') == dict(coverage='unknown', failed=True)
    assert observed == original


def test_adapter_without_the_hook_keeps_its_entire_result(tmp_path):
    evidence = rr.Evidence(tmp_path, 'other', 'generated')
    result = rr.Result('generated', 'other', True)
    result.versions = dict(candidate=dict(identity={}, live=dict(record=dict(turn_facts='existing'))))
    original = asdict(result)
    rr._report(evidence, result, None)
    assert json.loads((evidence.folder / 'result.json').read_bytes()) == original == asdict(result)
    assert not (evidence.folder / 'turn-facts.json').exists()
