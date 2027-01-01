"""The turn a counted handoff's publication names: the row that opened the seat's open turn (claude_turn_end.
receiving_turn, delivery_hold.turn_identity).

The compaction history takes only a typed prompt as a turn, never a notice's callback. A request the inbox watch
delivered opens its turn with that callback, so a publication that named the compaction history's turn named an
earlier typed prompt; across a compaction boundary no end descends from that prompt, and the start held after the
end. The publication now names the callback where the reading dates the seat's last input at that very callback, and
every check reads the identity by the same rule. A typed request binds its prompt as before; a later turn, typed or a
callback, still holds; every other program keeps the reading's own turn. Generated records only.
"""

from datetime import datetime
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, counted_reply, delivery_hold
from quarterdeck.harness import capabilities, claude, claude_record, claude_turn_end, compactions
from quarterdeck.harness.claude_eligibility import UNBOUND
from tests.unit.test_claude_task_notice_consumption import NOTICE, SESSION, root, stamp, write_rows
from tests.unit.test_counted_turn_end import COST, assistant, end, last_prompt, user_prompt


def callback(second, uuid, parent):
    """A root notice callback of the form the compaction history skips as no typed turn: the watch's delivery."""
    return root('user', second, uuid, parent, promptId=f'{uuid}-prompt', isMeta=False,
                origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run'),
                message=dict(role='user', content=NOTICE))


def boundary(second, uuid, logical):
    """A compaction boundary: no parent, so nothing after it descends from an earlier prompt."""
    return root('system', second, uuid, None, subtype='compact_boundary', logicalParentUuid=logical,
                compactMetadata=dict(trigger='auto', preTokens=1000, postTokens=100))


def received():
    """An earlier typed turn, a compaction, then the watch's callback opening the turn the handoff is posted in."""
    return [user_prompt(10, 'earlier', None), assistant(11, 'earlier-answer', 'earlier'),
            end(12, 'earlier-end', 'earlier-answer'), boundary(20, 'boundary', 'earlier-end'),
            callback(30, 'watch-callback', 'boundary'), assistant(31, 'answer', 'watch-callback')]


def closed():
    return [end(40, 'callback-end', 'answer'), last_prompt('callback-end'), dict(COST)]


def moment(second):
    return datetime.fromisoformat(stamp(second))


def identity(record, uuid):
    row = next(row for _, row in claude_record.parse(record).rows if row.get('uuid') == uuid)
    return getattr(row, 'identity', None) or compactions.identity(row)


def written(tmp_path, rows):
    record = tmp_path / f'{SESSION}.jsonl'
    write_rows(record, rows)
    return record


def reading(record, prompt, input_second, *, turn_open=True):
    """The compaction reading as the history gives it: its turn the last typed prompt, its state's last input."""
    return SimpleNamespace(reason=None, conversation=SESSION, turn=identity(record, prompt),
                           state=SimpleNamespace(turn_open=turn_open, last_input_at=moment(input_second)))


def receiving(record, prompt, input_second):
    return claude_turn_end.receiving_turn(claude.ClaudeHarness(), record, reading(record, prompt, input_second))


def publication(record, turn):
    info = record.stat()
    return dict(record=str(record), file=[info.st_dev, info.st_ino], turn=turn, input_at=stamp(30))


def test_a_request_the_watch_delivered_binds_its_callback_and_its_turn_end_proves(tmp_path):
    record = written(tmp_path, received())
    bound = receiving(record, 'earlier', 30)
    assert bound == identity(record, 'watch-callback')
    write_rows(record, closed(), mode='a')
    found, why = claude_turn_end.counted_turn_end(record, publication(record, bound))
    assert why is None and found.started == moment(30) and found.ended == moment(40)
    # The earlier typed prompt, as the publication named it before: its turn ended before the compaction.
    assert claude_turn_end.counted_turn_end(record, publication(record, identity(record, 'earlier'))) == (
        None, claude_turn_end.AFTER_END)


def test_a_typed_request_binds_its_prompt_as_before(tmp_path):
    record = written(tmp_path, [user_prompt(30, 'typed', None), assistant(31, 'answer', 'typed')])
    assert receiving(record, 'typed', 30) == identity(record, 'typed')


def test_a_callback_the_reading_does_not_date_the_input_at_keeps_the_prompt(tmp_path):
    record = written(tmp_path, received())
    assert receiving(record, 'earlier', 10) == identity(record, 'earlier')


def test_a_typed_prompt_the_reading_has_not_taken_reads_as_before(tmp_path):
    record = written(tmp_path, [*received(), *closed(), user_prompt(50, 'later', 'callback-end')])
    assert receiving(record, 'earlier', 30) == identity(record, 'earlier')


def test_a_record_not_read_whole_keeps_the_prompt(tmp_path):
    record = written(tmp_path, received())
    with record.open('a') as stream:
        stream.write('{"type": "user"')  # a row still being written
    assert receiving(record, 'earlier', 30) == identity(record, 'earlier')


@pytest.mark.parametrize('later', ['typed', 'callback', 'undated callback'])
def test_a_later_turn_still_holds(tmp_path, later):
    record = written(tmp_path, received())
    bound = receiving(record, 'earlier', 30)
    if later == 'typed':
        write_rows(record, [*closed(), user_prompt(50, 'later', 'callback-end')], mode='a')
        now = receiving(record, 'later', 50)
    else:
        write_rows(record, [*closed(), callback(50, 'later', 'callback-end')], mode='a')
        now = receiving(record, 'earlier', 50 if later == 'callback' else 30)
    assert bound == identity(record, 'watch-callback') and now != bound


def test_only_claude_has_the_receiving_reader(tmp_path):
    assert capabilities.receiving_turn_reader('claude') is claude_turn_end.receiving_turn
    assert capabilities.receiving_turn_reader('codex') is None
    record = written(tmp_path, received())
    seat = SimpleNamespace(harness=SimpleNamespace(name='codex'))
    assert delivery_hold.turn_identity(seat, record, reading(record, 'earlier', 30)) == identity(record, 'earlier')


def seat_reading(record, current):
    launch = SimpleNamespace(start='synthetic-start')
    harness = SimpleNamespace(name='claude', binding=lambda _: UNBOUND, compactions=lambda _: current())
    return SimpleNamespace(launched=lambda: launch, join=lambda: SimpleNamespace(record=record), harness=harness)


def test_the_publication_and_every_check_name_the_same_callback(tmp_path):
    record = written(tmp_path, received())
    state = dict(reading=reading(record, 'earlier', 30))
    seat = seat_reading(record, lambda: state['reading'])
    posted = delivery_hold.open_turn(seat)
    assert posted['turn'] == identity(record, 'watch-callback') and posted['input_at'] == stamp(30)
    assert compaction._posting_turn(seat, record, state['reading']) == posted
    write_rows(record, closed(), mode='a')
    state['reading'] = reading(record, 'earlier', 30, turn_open=False)
    assert counted_reply.same_turn(seat, record, dict(turn=posted))
    write_rows(record, [user_prompt(50, 'later', 'callback-end'), assistant(51, 'later-answer', 'later'),
                        end(52, 'later-end', 'later-answer')], mode='a')
    state['reading'] = reading(record, 'later', 50, turn_open=False)
    assert not counted_reply.same_turn(seat, record, dict(turn=posted))
