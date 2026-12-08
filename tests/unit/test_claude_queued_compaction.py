"""Generated queue and local-command rows, including the record's physical and timestamp order."""
import json
from types import SimpleNamespace

import pytest

from quarterdeck import idle, record_follow, service
from quarterdeck.harness import claude

from .test_claude_queue_hold import (SESSION, dequeue, empty, enqueue, held, launches, on_2331,  # noqa: F401
                                     row, turn)
from .test_restart_input_proof import held_unchanged, stand_in


COMPACT = '/compact'
OTHER = '/help'
HUMAN = 'Synthetic input still waiting'
FOLLOWUP = 'Synthetic follow-up that finished'
LEAD = on_2331(turn(0))
ENQUEUE_TIME = 10
DEQUEUE_TIME = 10.018
COMMAND_TIME = 10.055
BOUNDARY_TIME = 88.2


def command(second=COMMAND_TIME, name='compact', **fields):
    content = (f'<command-name>/{name}</command-name>\n'
               f'            <command-message>{name}</command-message>\n'
               '            <command-args></command-args>')
    return row('user', second, version='2.1.331', message=dict(role='user', content=content), **fields)


def boundary(second=BOUNDARY_TIME, trigger='manual', **fields):
    return row('system', second, version='2.1.331', subtype='compact_boundary',
               compactMetadata=dict(trigger=trigger), **fields)


def compacted(order, command_time=COMMAND_TIME):
    caveat = row('user', command_time, isMeta=True,
                 message=dict(role='user', content='<local-command-caveat>Synthetic caveat.</local-command-caveat>'))
    summary = row('user', BOUNDARY_TIME + 0.002, isCompactSummary=True,
                  message=dict(role='user', content='Synthetic compaction summary'))
    bookkeeping = {'type': 'file-history-snapshot', 'sessionId': SESSION}
    if order == 'boundary-first':
        return on_2331([boundary(), bookkeeping, summary, caveat, command(command_time)])
    return on_2331([caveat, command(command_time), boundary(), bookkeeping, summary])


def lines(rows):
    return ''.join(json.dumps(entry) + '\n' for entry in rows)


def read(tmp_path, rows):
    record = tmp_path / f'{SESSION}.jsonl'
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(lines(rows))
    return claude.state(record)


def append(record, rows):
    with record.open('a') as stream:
        stream.write(lines(rows))
    return claude.state(record)


def plain_followup():
    return on_2331([enqueue(90, FOLLOWUP), dequeue(91), *turn(92, FOLLOWUP)])


@pytest.mark.parametrize('order', ['boundary-first', 'command-first'])
def test_a_compaction_consumes_one_departure_in_either_record_order(tmp_path, order):
    state = read(tmp_path, [*LEAD, enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME),
                            *compacted(order), *plain_followup()])
    assert state.queued == () and state.consumed == (COMPACT,)
    assert state.turn_open is False and state.last_input == FOLLOWUP
    assert len(state.completed_turns) == 2 and idle.check(state) is None


CASES = [
    pytest.param([enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME)], (COMPACT,), (), id='no-boundary'),
    pytest.param([enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), command()], (COMPACT,), (), id='command-before-boundary'),
    pytest.param([enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), boundary()], (COMPACT,), (), id='no-command-row'),
    pytest.param([enqueue(10, OTHER), dequeue(DEQUEUE_TIME), boundary()], (OTHER,), (), id='other-slash'),
    pytest.param([enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), *compacted('boundary-first'), enqueue(100, HUMAN)],
                 (HUMAN,), (COMPACT,), id='human-input-afterwards'),
    pytest.param([enqueue(9, COMPACT), enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), *compacted('boundary-first')],
                 (COMPACT,), (COMPACT,), id='duplicate-command'),
]


@pytest.mark.parametrize('rows,queued,consumed', CASES)
def test_unresolved_items_stay_in_the_queue(tmp_path, rows, queued, consumed):
    state = read(tmp_path, [*LEAD, *rows, *plain_followup()])
    assert state.queued == queued
    assert state.consumed == consumed
    assert idle.check(state).dimension == 'queue-pending'


@pytest.mark.parametrize('proof', [
    [boundary(), command(name='help')],
    [boundary(trigger='auto'), command()],
    [boundary(), command(session='other-session')],
    [boundary(), command(isMeta=True)],
    [boundary(), command(isVirtual=True)],
    [boundary(), command(isCompactSummary=True)],
    [boundary(), *on_2331(turn(89)), command()],
    [command(), boundary(DEQUEUE_TIME - 0.001)],
    [command(), boundary(session='other-session')],
], ids=['different-command', 'automatic-boundary',
        'other-session-command', 'meta-command', 'virtual-command', 'summary-command', 'intervening-turn',
        'boundary-before-dequeue', 'other-session-boundary'])
def test_an_unrelated_or_unordered_row_cannot_complete_the_departure(tmp_path, proof):
    state = read(tmp_path, [*LEAD, enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), *proof])
    assert state.queued == (COMPACT,) and state.consumed == ()


@pytest.mark.parametrize('order', ['boundary-first', 'command-first'])
@pytest.mark.parametrize('command_time,valid', [
    pytest.param(DEQUEUE_TIME - 0.001, False, id='before-dequeue'),
    pytest.param(DEQUEUE_TIME, True, id='at-dequeue'),
    pytest.param(COMMAND_TIME, True, id='measured'),
    pytest.param(BOUNDARY_TIME - 0.001, True, id='just-before-boundary'),
    pytest.param(BOUNDARY_TIME, False, id='at-boundary'),
    pytest.param(BOUNDARY_TIME + 0.001, False, id='after-boundary'),
])
def test_the_command_time_window_holds_on_full_reads_and_cached_appends(tmp_path, order, command_time, valid):
    prefix = [*LEAD, enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME)]
    proof = compacted(order, command_time)
    warm = tmp_path / 'warm'
    assert read(warm, prefix).queued == (COMPACT,)
    record = warm / f'{SESSION}.jsonl'
    for entry in proof:
        state = append(record, [entry])
    cold = read(tmp_path / 'cold', [*prefix, *proof])
    expected = ((), (COMPACT,)) if valid else ((COMPACT,), ())
    assert (state.queued, state.consumed) == expected
    assert (cold.queued, cold.consumed) == expected


def test_input_enqueued_between_the_boundary_and_command_keeps_its_place(tmp_path):
    state = read(tmp_path, [*LEAD, enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), boundary(),
                            enqueue(90, HUMAN), command()])
    assert state.queued == (HUMAN,) and state.consumed == (COMPACT,)


def test_a_later_turn_cannot_expire_a_slash_command_on_the_old_completion_reader(tmp_path):
    state = read(tmp_path, [*turn(0), enqueue(10, OTHER), dequeue(11), *turn(20)])
    assert state.queued == (OTHER,) and state.consumed == ()


def test_an_older_unresolved_slot_cannot_be_skipped(tmp_path):
    state = read(tmp_path, [*LEAD, enqueue(9, HUMAN), enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME),
                            *compacted('boundary-first')])
    assert state.queued == (HUMAN, COMPACT) and state.consumed == ()


def test_a_boundary_and_command_without_a_dequeue_cannot_consume(tmp_path):
    state = read(tmp_path, [*LEAD, enqueue(ENQUEUE_TIME, COMPACT), *compacted('boundary-first')])
    assert state.queued == (COMPACT,) and state.consumed == ()


def test_two_departures_need_two_distinct_compactions(tmp_path):
    first = [*LEAD, enqueue(9, COMPACT), enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), *compacted('boundary-first')]
    record = tmp_path / f'{SESSION}.jsonl'
    assert read(tmp_path, first).queued == (COMPACT,)
    state = append(record, [boundary(), command()])
    assert state.queued == (COMPACT,) and state.consumed == (COMPACT,)
    state = append(record, [dequeue(DEQUEUE_TIME), boundary(), command()])
    assert state.queued == (COMPACT,) and state.consumed == (COMPACT,)
    read(tmp_path, first)
    state = append(record, [dequeue(101), command(101), boundary(155)])
    assert state.queued == () and state.consumed == (COMPACT, COMPACT)


def test_the_compact_departure_is_counted_once_and_the_next_hold_starts_at_empty(tmp_path):
    rows = [*LEAD, enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), *compacted('boundary-first'), enqueue(100)]
    assert held(read(tmp_path, rows))
    state = read(tmp_path, [*rows, dequeue(101), *on_2331(turn(102))])
    assert empty(state) and state.consumed == (COMPACT,)


def test_a_compaction_does_not_settle_unrecorded_input(tmp_path):
    rows = [*LEAD, enqueue(9), enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), *compacted('boundary-first'),
            dequeue(101), *on_2331(turn(102))]
    state = read(tmp_path, rows)
    assert held(state) and state.consumed == ()


@pytest.mark.parametrize('order', ['boundary-first', 'command-first'])
def test_cached_appends_match_full_reads_at_each_row(tmp_path, order):
    warm, cold = tmp_path / 'warm', tmp_path / 'cold'
    start = [*LEAD, enqueue(ENQUEUE_TIME, COMPACT)]
    read(warm, start)
    prefix = start.copy()
    rows = [dequeue(DEQUEUE_TIME), *compacted(order), enqueue(89, HUMAN), *plain_followup()]
    for entry in rows:
        prefix.append(entry)
        state = append(warm / f'{SESSION}.jsonl', [entry])
        full = read(cold, prefix)
        assert (state.queued, state.consumed, state.completed_turns) == (
            full.queued, full.consumed, full.completed_turns)
    assert state.queued == (HUMAN,) and state.consumed == (COMPACT,)


@pytest.mark.parametrize('incremental', [False, True])
def test_a_skipped_row_cannot_supply_part_of_the_compaction(tmp_path, incremental):
    start = [*LEAD, enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), boundary()]
    record = tmp_path / f'{SESSION}.jsonl'
    record.write_text(lines(start))
    if incremental:
        assert claude.state(record).queued == (COMPACT,)
    with record.open('a') as stream:
        stream.write('{unreadable\n' + lines([command()]))
    state = claude.state(record)
    assert state.queued == (COMPACT,) and state.consumed == ()


def test_an_unterminated_command_is_held_until_it_is_complete(tmp_path):
    record = tmp_path / f'{SESSION}.jsonl'
    record.write_text(lines([*LEAD, enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), boundary()])
                      + json.dumps(command()))
    assert claude.state(record).queued == (COMPACT,)
    with record.open('a') as stream:
        stream.write('\n')
    state = claude.state(record)
    assert state.queued == () and state.consumed == (COMPACT,)


def test_the_status_follower_uses_the_same_queue_reader(tmp_path):
    record = tmp_path / f'{SESSION}.jsonl'
    first = lines([*LEAD, enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), boundary()]).encode()
    record.write_bytes(first)
    followed = record_follow._start(claude._Reader, record, 'synthetic', None, first, 0)
    assert followed.reader.state().queued == (COMPACT,)
    followed = record_follow._feed(followed, lines([command(), enqueue(90, HUMAN)]).encode(), len(first))
    state = followed.reader.state()
    assert state.queued == (HUMAN,) and state.consumed == (COMPACT,)


def append_to_seat(r, rows):
    session = r.source.path.stem
    return append(r.source.path, [dict(entry, sessionId=session) for entry in [*LEAD, *rows]])


@pytest.mark.parametrize('verb', ['restart', 'fresh'])
def test_a_persons_restart_or_fresh_passes_after_compaction_and_holds_for_typing(tmp_path, monkeypatch, verb):
    r = stand_in(tmp_path, monkeypatch, human=True, version='2.1.331')
    compaction = [enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), *compacted('boundary-first')]
    append_to_seat(r, compaction[:-1])
    act = getattr(r.seat, verb)
    held_unchanged(r, act, 'Input is waiting')
    session = r.source.path.stem
    append(r.source.path, [dict(compaction[-1], sessionId=session), dict(enqueue(90, HUMAN), sessionId=session)])
    held_unchanged(r, act, 'Input is waiting')
    append(r.source.path, [dict(dequeue(91, HUMAN), sessionId=session)])
    act()
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1


def test_a_persons_move_at_the_wall_uses_the_same_queue_result(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, human=True, version='2.1.331')
    compaction = [enqueue(ENQUEUE_TIME, COMPACT), dequeue(DEQUEUE_TIME), *compacted('boundary-first')]
    append_to_seat(r, compaction[:-1])
    svc = SimpleNamespace(ledger=object())
    move = service.Service._wall_idle_hold
    assert move(svc, r.seat).dimension == 'queue-pending'
    session = r.source.path.stem
    append(r.source.path, [dict(compaction[-1], sessionId=session)])
    assert move(svc, r.seat) is None
    append(r.source.path, [dict(enqueue(90, HUMAN), sessionId=session)])
    assert move(svc, r.seat).dimension == 'queue-pending'
