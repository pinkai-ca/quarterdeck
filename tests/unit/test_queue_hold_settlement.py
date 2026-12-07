"""Settlements the unrecorded-queue hold keeps (the captain's correction of 7 December, after the judge's third final):
the measured absorbed remove of a notice the task-notice queue took privately is that notice's departure, and a
skipped line voids only a settlement it could have changed. Generated rows only; no live record, seat or program."""
import json

import pytest

from quarterdeck.harness import claude
from quarterdeck import record_follow

from .test_claude_queue_hold import empty, held, launches  # noqa: F401
from tests.contract.test_claude_2331_background import (SHELL, SHELL_CALL, notice_text, queue, row,
                                                         shell_rows)

NOTICE = notice_text('bash', task=SHELL, call=SHELL_CALL)


def reply(second, **extra):
    return row('assistant', second, message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                                 content=[dict(type='text', text='Synthetic reply.')]), **extra)


def turn(second, text='Synthetic typed input'):
    return [row('user', second, message=dict(role='user', content=text), origin=dict(kind='human')),
            reply(second + 1), row('system', second + 2, subtype='turn_duration')]


def absorbed(second, content=NOTICE, command='synthetic-command', delivery='synthetic-delivery'):
    return queue(second, 'remove', content=content, reason='absorbed_mid_turn', commandUuid=command,
                 deliveryId=delivery)


def lines(rows):
    return ''.join(json.dumps(entry) + '\n' for entry in rows)


def read(tmp_path, rows):
    record = tmp_path / 'synthetic-session.jsonl'
    record.write_text(lines(rows))
    return claude.state(record)


LEAD = [*shell_rows(SHELL), reply(3), row('system', 4, subtype='turn_duration')]


# (1) the absorbed remove of the notice the task-notice queue holds pending --------------------------------------------
def test_a_privately_taken_notice_absorbed_mid_turn_is_its_departure(tmp_path):
    """Unrecorded input waits; a background shell's notice is enqueued (taken privately) and then absorbed into the
    running turn by its measured remove. The notice has left: the hold settles once the input's own dequeue and a
    completed turn follow, as the base settled the same record."""
    rows = [*LEAD, row('user', 9, message=dict(role='user', content='Synthetic long work'), origin=dict(kind='human')),
            queue(10, 'enqueue'), queue(11, 'enqueue', content=NOTICE), absorbed(12), reply(13),
            row('system', 14, subtype='turn_duration'), queue(15, 'dequeue'), *turn(20)]
    assert empty(read(tmp_path, rows))


@pytest.mark.parametrize('remove', [
    absorbed(12, content='Synthetic other text'),
    absorbed(12, command='synthetic-same', delivery='synthetic-same'),
    queue(12, 'remove', content=NOTICE, reason='some_other_reason'),
], ids=['other-text', 'ids-not-distinct', 'other-reason'])
def test_any_other_remove_of_it_still_holds_for_good(tmp_path, remove):
    rows = [*LEAD, row('user', 9, message=dict(role='user', content='Synthetic long work'), origin=dict(kind='human')),
            queue(10, 'enqueue'), queue(11, 'enqueue', content=NOTICE), remove, reply(13),
            row('system', 14, subtype='turn_duration'), queue(15, 'dequeue'), *turn(20)]
    assert held(read(tmp_path, rows))


# (2) a skipped line voids only a settlement it could have changed -----------------------------------------------------
SETTLED = [*LEAD, queue(10, 'enqueue'), queue(11, 'dequeue'), *turn(12)]


def test_a_full_read_keeps_a_settlement_made_before_a_skipped_line(tmp_path):
    record = tmp_path / 'synthetic-session.jsonl'
    record.write_text(lines(SETTLED) + '{an unreadable complete line\n' + lines(turn(30)))
    assert empty(claude.state(record)), 'settled before the line: it stands'
    record.write_text(lines(SETTLED[:-3]) + '{an unreadable complete line\n' + lines(turn(30)))
    assert held(claude.state(record)), 'the line came before the turn that would have settled it'


def test_an_append_keeps_a_settlement_of_an_earlier_batch_and_voids_one_of_its_own(tmp_path):
    record = tmp_path / 'synthetic-session.jsonl'
    record.write_text(lines(SETTLED))
    assert empty(claude.state(record))
    with record.open('a') as stream:  # a later batch, carried over the append (json_record._carry)
        stream.write('{an unreadable complete line\n' + lines(turn(30)))
    assert empty(claude.state(record)), 'the settlement was made in an earlier batch: it stands'
    own = tmp_path / 'own.jsonl'
    own.write_text(lines(SETTLED[:-3]))
    assert held(claude.state(own))
    with own.open('a') as stream:  # the line arrives in the batch that settles
        stream.write('{an unreadable complete line\n' + lines(turn(30)))
    assert held(claude.state(own)), 'settled in the same batch as the line: void'


def test_the_follower_keeps_a_settlement_of_an_earlier_feed_and_voids_one_of_its_own(tmp_path):
    record = tmp_path / 'synthetic-session.jsonl'
    first = lines(SETTLED).encode()
    record.write_bytes(first)
    followed = record_follow._start(claude._Reader, record, 'synthetic', None, first, 0)
    assert empty(followed.reader.state())
    followed = record_follow._feed(followed, ('{an unreadable complete line\n' + lines(turn(30))).encode(), len(first))
    assert empty(followed.reader.state()), 'the settlement was made in an earlier feed: it stands'
    open_first = lines(SETTLED[:-3]).encode()
    own = record_follow._start(claude._Reader, record, 'synthetic', None, open_first, 0)
    own = record_follow._feed(own, ('{an unreadable complete line\n' + lines(turn(30))).encode(), len(open_first))
    assert held(own.reader.state()), 'settled in the same feed as the line: void'
