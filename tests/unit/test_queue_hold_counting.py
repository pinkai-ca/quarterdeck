"""The unrecorded-queue hold's counting (the captain's correction of 7 December, after the judge's second final): every
queue row counted alike, the count restarting only where the reader's own queue and the rows both prove it empty, the
screen settling tools beside unrecorded input as without it, and an unreadable line arriving by append keeping the hold.
Generated rows and states only; no live record, seat or program."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from quarterdeck import idle
from quarterdeck.harness import claude, claude_background
from quarterdeck.harness.types import Screen

from .test_claude_queue_hold import (BASE, dequeue, empty, enqueue, held, launches, on_2331, prompt, read,  # noqa: F401
                                     reply, end, row, turn)


def pop_all(second, content):
    return row('queue-operation', second, operation='popAll', content=content)


# (a) a popAll that returns a queued message to the draft is that message's departure ---------------------------------
def test_a_popall_that_returns_its_message_to_the_draft_lets_a_later_hold_close(tmp_path):
    rows = [*turn(0), prompt(9, 'Synthetic long work'), enqueue(10, 'Synthetic a'), pop_all(11, 'Synthetic a'),
            reply(12), end(13), enqueue(14), dequeue(15), *turn(20)]
    assert empty(read(tmp_path, rows)[0]), 'the queue was proved empty at the popAll; the later hold settles'
    assert held(read(tmp_path, rows[:-3])[0]), 'before its own dequeue and a turn after it, it holds'


def test_a_popall_naming_no_item_cannot_be_accounted_for(tmp_path):
    rows = [*turn(0), enqueue(10, 'Synthetic a'), row('queue-operation', 11, operation='popAll'),
            enqueue(14), dequeue(15), dequeue(15.5), *turn(20)]
    assert held(read(tmp_path, rows)[0])


# (b) an enqueue the task-notice queue took privately is counted with its departure ----------------------------------
@pytest.fixture
def gives_up(monkeypatch):
    """A stand-in for the task-notice queue taking a notice's enqueue privately and then leaving the notice's own
    dequeue to the ordinary queue, as it does when it gives a notice up (claude_background.TaskNoticeQueue.take)."""
    original = claude_background.TaskNoticeQueue.take

    def take(self, entry, at, **kwargs):
        if entry.get('type') == 'queue-operation' and entry.get('content') == 'Synthetic notice':
            return True, None  # taken privately: the ordinary queue never sees this enqueue
        return original(self, entry, at, **kwargs)

    monkeypatch.setattr(claude_background.TaskNoticeQueue, 'take', take)


def test_a_privately_taken_enqueue_and_its_ordinary_departure_do_not_let_a_waiting_item_read_taken(tmp_path, gives_up):
    """The notice's dequeue alone reached the ordinary count, so the counts once balanced while 'a' still waited."""
    rows = [*turn(0), prompt(9, 'Synthetic long work'), enqueue(10, 'Synthetic notice'), dequeue(11),
            enqueue(12, 'Synthetic a'), enqueue(13), dequeue(14), reply(15), end(16), *turn(20)]
    assert held(read(tmp_path, rows)[0]), "'a' may still wait, and the dequeue may have taken it"


def test_a_privately_taken_enqueue_and_its_departure_leave_no_surplus(tmp_path, gives_up):
    rows = [*turn(0), enqueue(10, 'Synthetic notice'), dequeue(11), enqueue(14), dequeue(15), *turn(20)]
    assert empty(read(tmp_path, rows)[0]), 'no departure is left over to stick a later hold'


# (c) the screen settles tools beside unrecorded input as without it -------------------------------------------------
def test_the_screen_settles_unknown_tools_beside_unrecorded_input_and_the_input_stays_held(tmp_path):
    state, _ = read(tmp_path, [*BASE])
    unknown = replace(state, pending_tools=None)
    assert idle.check(unknown).dimension == 'tools-unknown'
    seat = SimpleNamespace(launched=lambda: SimpleNamespace(version='synthetic'),
                           harness=SimpleNamespace(background_versions=('synthetic',),
                                                   background=lambda screen, version: ()))
    settled, hold, saw = idle.second(seat, unknown, idle.check(unknown), screen=Screen('', '', working=False))
    assert saw == 'nothing in the background' and settled.pending_tools == ()
    assert hold is not None and hold.dimension == 'queue-unrecorded', 'the unrecorded input itself stays held'


# (d) an unreadable line, read whole or appended, keeps the hold ------------------------------------------------------
def lines(rows):
    return ''.join(json.dumps(entry) + '\n' for entry in rows)


def test_an_unreadable_line_appended_with_the_closing_turn_keeps_the_hold(tmp_path):
    record = tmp_path / 'synthetic.jsonl'
    record.write_text(lines([*turn(0), enqueue(10), dequeue(11)]))
    first = claude.state(record)
    assert held(first)
    with record.open('a') as stream:  # the cached reader is carried over the append (json_record._carry)
        stream.write('{an unreadable complete line\n' + lines(turn(20)))
    assert held(claude.state(record))
    whole = tmp_path / 'whole.jsonl'  # the same bytes read whole
    whole.write_text(record.read_text())
    assert held(claude.state(whole))
    clean = tmp_path / 'clean.jsonl'
    clean.write_text(lines([*turn(0), enqueue(10), dequeue(11), *turn(20)]))
    assert empty(claude.state(clean)), 'all readable, it closes'


# the judge's earlier sequence still holds -----------------------------------------------------------------------------
def test_a_known_item_taken_by_its_text_alone_still_keeps_a_later_hold(tmp_path):
    rows = [*turn(0), enqueue(10, 'Synthetic a'), prompt(11, 'Synthetic a'), reply(12), end(13),
            enqueue(14), dequeue(15), *turn(20)]
    assert held(read(tmp_path, rows)[0])


def test_an_unreadable_line_the_follower_reads_with_the_closing_turn_keeps_the_hold(tmp_path):
    """The follower behind qd status feeds appended lines straight into its reader (record_follow._feed)."""
    from quarterdeck import record_follow
    record = tmp_path / 'synthetic.jsonl'
    first = lines([*turn(0), enqueue(10), dequeue(11)]).encode()
    record.write_bytes(first)
    followed = record_follow._start(claude._Reader, record, 'synthetic', None, first, 0)
    assert held(followed.reader.state())
    followed = record_follow._feed(followed, ('{an unreadable complete line\n' + lines(turn(20))).encode(), len(first))
    assert held(followed.reader.state())
    clean = record_follow._start(claude._Reader, record, 'synthetic', None, first, 0)
    clean = record_follow._feed(clean, lines(turn(20)).encode(), len(first))
    assert empty(clean.reader.state()), 'all readable, it closes'
