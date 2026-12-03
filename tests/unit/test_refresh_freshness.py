"""A refresh's handoff counts only if nothing came after its turn: made-up records, the real Claude and Codex
readers, and the after-turn check, together as check() uses them.

T is a prompt at +2 s, its work, and its end at +5 s; the handoff is posted at +3 s and the report at +4 s.
"""
from datetime import timedelta
import json
import os

import pytest

from quarterdeck import handoff_refresh
from quarterdeck.harness import after_turn, claude, codex
from tests.unit.test_claude_background_ordinary import AT, ended, prompt, row
from tests.unit.test_claude_background_ordinary import (call as background_call, notice as background_notice,
                                                      result as background_result)
from tests.unit.test_claude_monitor_notice import carried, event, flat, monitor_started, replied

HANDOFF, REPORT = AT + timedelta(seconds=3), AT + timedelta(seconds=4)


@pytest.fixture(autouse=True)
def reader_clock(monkeypatch):
    monkeypatch.setattr(claude._Reader, 'clock', staticmethod(lambda: AT + timedelta(hours=1)), raising=False)


def reply(second, **fields):
    return row('assistant', second, message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                                 content=[dict(type='text', text='synthetic reply')]), **fields)


THE_TURN = [prompt(2), *monitor_started(2.5), reply(3.5), ended(5)]


def write(tmp_path, rows, name='record.jsonl', raw=None):
    path = tmp_path / name
    path.write_bytes(raw if raw is not None else ''.join(json.dumps(entry) + '\n' for entry in rows).encode())
    os.utime(path, (AT.timestamp(), AT.timestamp()))
    return path


def counts(program, path, *, handoff=HANDOFF, report=REPORT):
    """Whether the handoff counts, as check() decides it from one reading and the after-turn check."""
    state, turns = (claude if program == 'claude' else codex).read(path)
    if state.turn_open is not False or not state.completed_turns:
        return False
    if handoff_refresh.stale(state, turns, handoff, report):
        return False
    return after_turn.later_work(program, path, state.completed_turns[-1].ended) is None


def test_claude_the_closing_turn_counts(tmp_path):
    path = write(tmp_path, THE_TURN)
    assert claude.state(path).last_input_at == AT + timedelta(seconds=2)
    assert counts('claude', path)



# The inbox watch as the desk and every office seat arm theirs: a background command, armed after the report, in the
# closing turn; its handle returned, and still waiting when the turn ends.
WATCH = dict(command='qd inbox --watch', run_in_background=True)
BACKGROUND_TURN = [prompt(2), reply(3.5), background_call(4.3, arguments=WATCH), background_result(4.4), reply(4.6),
                   ended(5)]


def test_claude_a_watch_armed_as_a_background_command_after_the_report_leaves_the_handoff_fresh(tmp_path):
    assert counts('claude', write(tmp_path, BACKGROUND_TURN))


@pytest.mark.parametrize('carrier', ['attachment', 'user', 'enqueue'])
def test_claude_that_background_watch_waking_after_the_turn_is_later_work(tmp_path, carrier):
    """When it wakes (its task's notice, by any carrier) the handoff no longer counts, as for a Monitor callback."""
    assert not counts('claude', write(tmp_path, BACKGROUND_TURN + [background_notice(carrier, 6)]))

CLAUDE_AFTER = {
    # the reader's own turns already show these
    'a later prompt turn': [prompt(6), reply(7), ended(8)],
    'a later turn interrupted': [prompt(6), row('user', 7, message=dict(role='user', content=[dict(
        type='text', text='[Request interrupted by user]')]))],
    'a later turn ending in an error': [prompt(6), reply(7, isApiErrorMessage=True, error='rate_limit'), ended(8)],
    'a turn ended unfinished by a later prompt': [prompt(6), reply(6.5), prompt(7), reply(7.5), ended(8)],
    'a Monitor callback carried in a user row': [*flat(carried(event('running'), 'user', 6)), *replied(7)],
    'a notice with no reply': flat(carried(event('running'), 'user', 6)),
    # no reading shows these: the after-turn check does
    'a Monitor callback carried by the queue': [*flat(carried(event('running'), 'queue', 6)), *replied(7)],
    'a Monitor callback carried by an attachment': [*flat(carried(event('running'), 'attachment', 6)), *replied(7)],
    'an assistant row alone': [reply(6)],
    'an assistant row and a turn end': [reply(6), ended(7)],
    'a queued notice with no reply': flat(carried(event('running'), 'queue', 6)),
    'an attachment notice with no reply': flat(carried(event('running'), 'attachment', 6)),
    # order and time edge cases
    'a row dated before the turn ended, written after it': [reply(4.5)],
    'a row with the same time as the turn end': [reply(5)],
    'a user row with no time': [{k: v for k, v in prompt(6).items() if k != 'timestamp'}],
    'a row of an unknown kind': [row('synthetic-kind', 6)],
}


@pytest.mark.parametrize('case', list(CLAUDE_AFTER))
def test_claude_anything_after_the_turn_refuses(tmp_path, case):
    assert not counts('claude', write(tmp_path, THE_TURN + CLAUDE_AFTER[case])), case


def test_claude_input_added_inside_the_turn_after_the_handoff_refuses(tmp_path):
    rows = [prompt(2), reply(2.5), prompt(3.5), reply(3.8), ended(5)]
    assert not counts('claude', write(tmp_path, rows))


@pytest.mark.parametrize('edge, handoff, report', [
    ('handoff a microsecond before the input', AT + timedelta(seconds=2) - timedelta(microseconds=1), REPORT),
    ('report a microsecond after the end', HANDOFF, AT + timedelta(seconds=5, microseconds=1)),
    ('report before the handoff', REPORT, HANDOFF),
])
def test_claude_no_allowance_at_either_edge(tmp_path, edge, handoff, report):
    assert not counts('claude', write(tmp_path, THE_TURN), handoff=handoff, report=report)


def test_a_record_with_no_input_refuses(tmp_path):
    rows = [reply(3.5), ended(5)]  # work and an end, with no input that began a turn
    assert claude.state(write(tmp_path, rows)).last_input_at is None
    assert not counts('claude', write(tmp_path, rows, 'b.jsonl'))


@pytest.mark.parametrize('form', ['partial last line', 'text that only looks like a row', 'a list', 'a huge last row'])
def test_malformed_or_oversized_tails_refuse(tmp_path, form, monkeypatch):
    body = ''.join(json.dumps(entry) + '\n' for entry in THE_TURN).encode()
    tail = {'partial last line': b'{"type": "user", "timestamp": "2032-04-05T06:07:06+00:00"',
            'text that only looks like a row': b'type: user timestamp 2032-04-05T06:07:06\n',
            'a list': b'[{"type": "user"}]\n',
            'a huge last row': json.dumps(reply(6) | {'padding': 'x' * 2048}).encode() + b'\n'}[form]
    if form == 'a huge last row':
        monkeypatch.setattr(after_turn, 'LIMIT', 1024)  # the row is larger than the whole window
    path = write(tmp_path, [], raw=body + tail)
    assert after_turn.later_work('claude', path, AT + timedelta(seconds=5)) is not None, form


def test_the_end_row_beyond_the_byte_limit_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(after_turn, 'LIMIT', 64)
    path = write(tmp_path, THE_TURN)
    assert 'not found within the last' in after_turn.later_work('claude', path, AT + timedelta(seconds=5))


def test_a_program_with_no_check_refuses(tmp_path):
    assert after_turn.later_work('fake', write(tmp_path, THE_TURN), AT) == 'no after-turn check is known for fake'


def x(kind, second, payload):
    entry = {'type': kind, 'payload': payload}
    if second is not None:
        entry['timestamp'] = (AT + timedelta(seconds=second)).isoformat()
    return entry


def message(second, role):
    return x('response_item', second, {'type': 'message', 'role': role, 'content': [
        {'type': 'output_text' if role == 'assistant' else 'input_text', 'text': 'synthetic'}]})


def codex_turn(start, input_at, end, *, ending='task_complete'):
    return [x('event_msg', start, {'type': 'task_started'}), message(input_at, 'user'),
            x('event_msg', end, {'type': ending})]


def codex_record(tmp_path, rows, name='rollout.jsonl'):
    return write(tmp_path, [x('session_meta', 0, {}), *rows], name)


def test_codex_the_closing_turn_counts(tmp_path):
    assert counts('codex', codex_record(tmp_path, codex_turn(2, 2, 5)))


CODEX_AFTER = {
    'a later turn': codex_turn(6, 6, 8),
    'a later turn aborted': codex_turn(6, 6, 8, ending='turn_aborted'),
    'a later turn with an error': [x('event_msg', 6, {'type': 'task_started'}), message(6, 'user'),
                                   x('event_msg', 7, {'type': 'error', 'message': 'synthetic'}),
                                   x('event_msg', 8, {'type': 'task_complete'})],
    'a later turn with no user message': [x('event_msg', 6, {'type': 'task_started'}), message(7, 'assistant'),
                                          x('event_msg', 8, {'type': 'task_complete'})],
    'an assistant message row alone': [message(6, 'assistant')],
    'a user message row alone': [message(6, 'user')],
    'a row with no time': [message(None, 'assistant')],
}


@pytest.mark.parametrize('case', list(CODEX_AFTER))
def test_codex_anything_after_the_turn_refuses(tmp_path, case):
    assert not counts('codex', codex_record(tmp_path, codex_turn(2, 2, 5) + CODEX_AFTER[case])), case


SESSION = 'synthetic-session'


def block(session=SESSION, **changes):
    rows = [{'type': kind, **{field: f'synthetic {field}' for field in fields if field != 'type'}}
            for kind, fields in after_turn.CLAUDE_BLOCK]
    for row in rows:
        row['sessionId'] = session
    for index, change in changes.items():
        change(rows[int(index.lstrip('r'))])
    return rows


def snapshot(second):
    return row('file-history-snapshot', second, messageId='synthetic', snapshot={})


@pytest.mark.parametrize('blocks', [0, 1, 2])
def test_claude_whole_session_blocks_after_the_turn_count(tmp_path, blocks):
    rows = THE_TURN + [entry for _ in range(blocks) for entry in block()]
    assert counts('claude', write(tmp_path, rows))


def test_claude_a_block_of_the_end_rows_own_session_counts_and_another_refuses(tmp_path):
    end = {**ended(5), 'sessionId': SESSION}
    assert counts('claude', write(tmp_path, THE_TURN[:-1] + [end] + block()))
    assert not counts('claude', write(tmp_path, THE_TURN[:-1] + [end] + block('another-session'), 'b.jsonl'))


def drop(field):
    return lambda entry: entry.pop(field)


BROKEN = {
    'a partial block': block()[:4],
    'another order': [block()[1], block()[0], *block()[2:]],
    'an extra field': block(r0=lambda entry: entry.update(extra='synthetic')),
    'a missing field': block(r2=drop('agentName')),
    'a wrong type': block(r3=lambda entry: entry.update(mode=1)),
    'two sessions in one block': block(r5=lambda entry: entry.update(sessionId='another-session')),
    'a timed row': block(r6=lambda entry: entry.update(timestamp=(AT + timedelta(seconds=6)).isoformat())),
    'another kind in place': block(r4=lambda entry: entry.update(type='synthetic-kind')),
    'a block then another row': [*block(), reply(6)],
    'a snapshot before a block': [snapshot(6), *block()],
    'a snapshot after a block': [*block(), snapshot(6)],
    'a snapshot alone': [snapshot(6)],
}


@pytest.mark.parametrize('case', list(BROKEN))
def test_claude_anything_but_whole_measured_blocks_refuses(tmp_path, case):
    assert not counts('claude', write(tmp_path, THE_TURN + BROKEN[case])), case


@pytest.mark.parametrize('case', ['a Monitor callback carried by the queue', 'a Monitor callback carried by an attachment',
                                  'an assistant row alone', 'an assistant row and a turn end'])
def test_the_missed_cases_still_refuse_after_a_whole_block(tmp_path, case):
    assert not counts('claude', write(tmp_path, THE_TURN + block() + CLAUDE_AFTER[case])), case


def test_codex_has_no_block_and_stays_strict(tmp_path):
    rows = codex_turn(2, 2, 5) + [{**entry, 'timestamp': None} for entry in block()]
    assert not counts('codex', codex_record(tmp_path, rows))


def bridge(session=SESSION, **changes):
    """The Remote Control bridge pointer that follows a remote-control seat's block (generated; the measured form)."""
    entry = dict(type='bridge-session', sessionId=session, bridgeSessionId='synthetic-bridge', lastSequenceNum=0,
                 ownerAccountUuid='synthetic-account', ownerOrganizationUuid='synthetic-organization')
    entry.update(changes)
    return entry


@pytest.mark.parametrize('after', [
    pytest.param(lambda: [*block(), bridge()], id='8 rows'),
    pytest.param(lambda: [*block(), *block(), bridge()], id='7 then 8'),
    pytest.param(lambda: [*block(), bridge(), *block()], id='8 then 7'),
    pytest.param(lambda: [*block(), bridge(), *block(), bridge()], id='8 then 8'),
])
def test_claude_a_block_followed_by_its_bridge_pointer_counts(tmp_path, after):
    assert counts('claude', write(tmp_path, THE_TURN + after()))


BRIDGE_BROKEN = {
    'a bridge row alone': lambda: [bridge()],
    'a bridge row before the block': lambda: [bridge(), *block()],
    'two bridge rows': lambda: [*block(), bridge(), bridge()],
    'another session': lambda: [*block(), bridge('another-session')],
    'a sequence not 0': lambda: [*block(), bridge(lastSequenceNum=3)],
    'a sequence as text': lambda: [*block(), bridge(lastSequenceNum='0')],
    'an extra field': lambda: [*block(), bridge(extra='synthetic')],
    'a missing field': lambda: [*block(), {k: v for k, v in bridge().items() if k != 'ownerAccountUuid'}],
    'an empty id': lambda: [*block(), bridge(bridgeSessionId='')],
    'a bridge row then another row': lambda: [*block(), bridge(), reply(6)],
    'a bridge row inside the block': lambda: [*block()[:3], bridge(), *block()[3:]],
}


@pytest.mark.parametrize('case', list(BRIDGE_BROKEN))
def test_claude_anything_but_one_measured_bridge_row_after_a_block_refuses(tmp_path, case):
    assert not counts('claude', write(tmp_path, THE_TURN + BRIDGE_BROKEN[case]())), case


def test_claude_a_block_and_bridge_of_another_session_than_the_end_row_refuses(tmp_path):
    end = {**ended(5), 'sessionId': SESSION}
    assert counts('claude', write(tmp_path, THE_TURN[:-1] + [end] + block() + [bridge()]))
    assert not counts('claude', write(tmp_path, THE_TURN[:-1] + [end] + block('another-session')
                                      + [bridge('another-session')], 'b.jsonl'))
