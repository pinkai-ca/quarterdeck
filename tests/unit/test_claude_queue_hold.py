"""Queued input whose text is not recorded stays waiting until the record proves the queue empty (claude.py).

Made-up rows only; no real record, seat or program. The ship's launches of the record are stood in by a joined
launch an hour before the rows, except where a test changes them.
"""
from datetime import datetime, timedelta, timezone
import json

import pytest

from quarterdeck import idle, input_receipt, record_follow
from quarterdeck.harness import claude, claude_record, claude_watch
from quarterdeck.harness.claude import UNRECORDED, UNRECORDED_HOLD as WORDS

AT = datetime(2032, 4, 5, 6, 7, tzinfo=timezone.utc)
SESSION = 'synthetic-conversation'
VERSION = '2.1.317'


def stamp(second):
    return (AT + timedelta(seconds=second)).isoformat()


def row(kind, second, version=VERSION, session=SESSION, **fields):
    result = dict(type=kind, timestamp=stamp(second), sessionId=session, **fields)
    if kind != 'queue-operation':
        result.update(version=version, isSidechain=False)
    return result


def prompt(second, text='Synthetic input'):
    return row('user', second, message=dict(role='user', content=text))


def reply(second, **extra):
    return row('assistant', second, message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                                 content=[dict(type='text', text='Synthetic reply.')]), **extra)


def end(second, **extra):
    return row('system', second, subtype='turn_duration', **extra)


def turn(second, text='Synthetic input'):
    return [prompt(second, text), reply(second + 1), end(second + 2)]


def enqueue(second, text=None, **extra):
    return row('queue-operation', second, operation='enqueue', **({} if text is None else dict(content=text)), **extra)


def dequeue(second, text=None, **extra):
    return row('queue-operation', second, operation='dequeue', **({} if text is None else dict(content=text)), **extra)


def on_2331(rows):
    """The same rows as 2.1.331 wrote them, where the notice and absorbed forms were measured."""
    return [dict(entry, version='2.1.331') if 'version' in entry else entry for entry in rows]


@pytest.fixture(autouse=True)
def launches(monkeypatch):
    """One ship launch joined to the record an hour before its rows: none while anything waited."""
    joins = [(AT - timedelta(hours=1), 'synthetic-pool')]
    monkeypatch.setattr(claude_watch, 'joined_launches', lambda record: ({'resume': None}, joins))
    return joins


def read(tmp_path, rows):
    record = tmp_path / 'synthetic.jsonl'
    record.write_text(''.join(json.dumps(entry) + '\n' for entry in rows))
    return claude.state(record), record


def held(state):
    return UNRECORDED in state.queued and state.unrecorded_hold == WORDS


def empty(state):
    return state.queued == () and getattr(state, 'unrecorded_hold', None) is None


# -- the fault at main, now held ------------------------------------------------------------------------------------
def test_known_then_unrecorded_one_bare_dequeue_and_the_known_turn_still_hold(tmp_path):
    state, record = read(tmp_path, [*turn(0), prompt(10, 'Synthetic long work'), enqueue(11, 'Synthetic A'),
                                    enqueue(12), dequeue(13), reply(14), end(15), *turn(16, 'Synthetic A')])
    assert held(state), state.queued
    assert idle.check(state, explicit=True).dimension == 'queue-unrecorded', 'the explicit restart and fresh start wait too'
    assert input_receipt.confirmed('claude', record, 'Synthetic A', AT) == 'delivered', 'its receipt is unchanged'


def test_unrecorded_then_known_one_bare_dequeue_and_a_turn_of_that_text_still_hold(tmp_path):
    state, _ = read(tmp_path, [*turn(0), prompt(10, 'Synthetic long work'), enqueue(11), enqueue(12, 'Synthetic A'),
                               dequeue(13), reply(14), end(15), *turn(16, 'Synthetic A')])
    assert held(state)


def test_unrecorded_alone_and_a_bare_dequeue_hold_before_any_turn(tmp_path):
    state, _ = read(tmp_path, [*turn(0), enqueue(10), dequeue(11)])
    assert held(state) and idle.check(state).dimension == 'queue-unrecorded'


@pytest.mark.parametrize('order', ['row-after-dequeue', 'row-before-dequeue'])
def test_a_known_item_taken_by_its_own_user_row_never_counts_as_a_departure(tmp_path, order):
    """The captain's two sequences: the row removes the known item, and the one dequeue cannot be the unrecorded one's."""
    taken = [dequeue(13), prompt(14, 'Synthetic a')]
    if order == 'row-before-dequeue':
        taken.reverse()
    state, _ = read(tmp_path, [*turn(0), prompt(10, 'Synthetic long work'), enqueue(11, 'Synthetic a'), enqueue(12),
                               *taken, reply(15), end(16), *turn(20)])
    assert held(state)


# -- how it closes ---------------------------------------------------------------------------------------------------
def test_unrecorded_alone_closes_after_its_dequeue_and_a_normal_turn_opened_after_it(tmp_path):
    state, _ = read(tmp_path, [*turn(0), enqueue(10), dequeue(11), *turn(12)])
    assert empty(state) and idle.check(state, explicit=True) is None


def test_typed_text_before_or_after_closes_when_every_item_has_departed(tmp_path):
    state, _ = read(tmp_path, [*turn(0), prompt(10, 'Synthetic long work'), enqueue(11, 'Synthetic A'), enqueue(12),
                               enqueue(13, 'Synthetic B'), dequeue(14), dequeue(15), dequeue(16, 'Synthetic B'),
                               reply(17), end(18), *turn(20, 'Synthetic follow-up')])
    assert empty(state)


def test_a_turn_open_when_the_last_departure_came_does_not_close_it_but_the_next_one_does(tmp_path):
    rows = [*turn(0), enqueue(10), prompt(11, 'Synthetic long work'), dequeue(12), reply(13), end(14)]
    state, _ = read(tmp_path, rows)
    assert held(state), 'that turn opened before the departure'
    state, _ = read(tmp_path, [*rows, *turn(20)])
    assert empty(state)


def test_the_exact_absorbed_remove_counts_once_as_a_departure(tmp_path):
    remove = dict(content='Synthetic absorbed', reason='absorbed_mid_turn',
                  commandUuid='synthetic-command', deliveryId='synthetic-delivery')
    rows = on_2331([*turn(0), prompt(10, 'Synthetic long work'), enqueue(11), enqueue(12, 'Synthetic absorbed'),
                    dequeue(13), row('queue-operation', 14, operation='remove', **remove), reply(15), end(16), *turn(20)])
    state, _ = read(tmp_path, rows)
    assert empty(state)
    twice = rows[:-3] + on_2331([row('queue-operation', 17, operation='remove', **remove), *turn(20)])
    assert held(read(tmp_path, twice)[0]), 'the same pair of ids again is more than the items'


# -- what keeps it held --------------------------------------------------------------------------------------------
BASE = [*turn(0), enqueue(10), dequeue(11)]
SKIPPED_LINE_CASES = [(feed, place) for feed in ('full', 'follower', 'carry')
                      for place in ('before', 'within', 'after', 'own append')]


@pytest.mark.parametrize('rows', [
    [row('queue-operation', 12, operation='popAll', content='Synthetic draft')],
    [row('queue-operation', 12, operation='remove', content='Synthetic other')],
    [dequeue(12)],  # more departures than items
    [row('user', 12, session='synthetic-other', message=dict(role='user', content='Synthetic elsewhere'))],
    [row('system', 12, subtype='compact_boundary')],
    [row('user', 12, version='2.1.999', message=dict(role='user', content='Synthetic newer'))],
], ids=['popAll', 'other-remove', 'extra-dequeue', 'other-session', 'compaction', 'other-version'])
def test_anything_it_cannot_account_for_keeps_it_held(tmp_path, rows):
    state, _ = read(tmp_path, [*BASE, *rows, *turn(30), *turn(40)])
    assert held(state)


def test_a_failed_or_unanswered_turn_cannot_close_it(tmp_path):
    failed = [prompt(12), reply(13, isApiErrorMessage=True), end(14)]
    assert held(read(tmp_path, [*BASE, *failed])[0])
    unfinished = [prompt(12), reply(13)]  # no proved end
    assert held(read(tmp_path, [*BASE, *unfinished])[0])


def skipped_line_state(record, feed, place):
    """Read generated bytes with a skipped line around the turn that would settle BASE."""
    def encoded(rows):
        return ''.join(json.dumps(entry) + '\n' for entry in rows).encode()

    prefix = encoded(BASE)
    opening, answer, closing = turn(12)
    skipped = b'{unreadable\n'
    settling = encoded([opening, answer, closing])
    appends = {
        'before': [skipped + settling],
        'within': [encoded([opening, answer]) + skipped + encoded([closing])],
        'after': [settling + skipped],
        'own append': [skipped, settling],
    }[place]
    appends.append(encoded(turn(20)))
    if feed == 'full':
        record.write_bytes(prefix + b''.join(appends))
        return claude.state(record)

    record.write_bytes(prefix)
    if feed == 'follower':
        followed = record_follow._start(claude._Reader, record, 'synthetic', None, prefix, 0)
        assert held(followed.reader.state())
        for batch in appends:
            record_follow._feed(followed, batch, followed.offset)
        return followed.reader.state()

    assert held(claude.state(record))
    retained = claude_record.parse(record).readers[claude._Reader][0]
    for batch in appends:
        with record.open('ab') as stream:
            stream.write(batch)
        snapshot = claude_record.parse(record)  # a caller advances the cache without reading queue state
        assert len(snapshot.skipped) == 1 and snapshot.readers[claude._Reader][0] is retained
    return claude.state(record)


def test_a_skipped_line_in_the_first_of_two_carried_appends_keeps_the_hold(tmp_path):
    assert held(skipped_line_state(tmp_path / f'{SESSION}.jsonl', 'carry', 'before'))


@pytest.mark.parametrize('feed,place', [case for case in SKIPPED_LINE_CASES if case != ('carry', 'before')])
def test_skipped_line_applies_where_it_was_written(tmp_path, feed, place):
    state = skipped_line_state(tmp_path / f'{SESSION}.jsonl', feed, place)
    assert (empty(state) if place == 'after' else held(state))


def test_a_launch_joined_while_it_waited_or_launches_unreadable_keep_it_held(tmp_path, monkeypatch, launches):
    launches.append((AT + timedelta(seconds=10, milliseconds=500), 'synthetic-pool'))
    assert held(read(tmp_path, [*BASE, *turn(12)])[0])
    launches.pop()
    monkeypatch.setattr(claude_watch, 'joined_launches', lambda record: None)
    assert held(read(tmp_path, [*BASE, *turn(12)])[0])


def test_with_no_unrecorded_item_nothing_changes(tmp_path):
    state, _ = read(tmp_path, [*turn(0), prompt(10, 'Synthetic long work'), enqueue(11, 'Synthetic A'), dequeue(12),
                               reply(13), end(14)])
    assert UNRECORDED not in (state.queued or ()) and getattr(state, 'unrecorded_hold', None) is None


NOTICE = ('<task-notification>\n<task-id>synthetic-task</task-id>\n<status>completed</status>\n'
          '<summary>Synthetic background task ended.</summary>\n</task-notification>')


def notice_row(second):
    return row('user', second, origin=dict(kind='task-notification'), message=dict(role='user', content=NOTICE))




def test_a_notice_whose_own_row_follows_its_textless_dequeue_leaves_nothing_held(tmp_path):
    state, _ = read(tmp_path, on_2331([*turn(0), enqueue(10), dequeue(11), notice_row(12)]))
    assert empty(state)


def test_typed_input_waiting_ahead_of_a_notice_stays_held_after_the_notice_leaves(tmp_path):
    state, _ = read(tmp_path, on_2331([*turn(0), enqueue(10), enqueue(11), dequeue(12), notice_row(13)]))
    assert held(state) and state.queued.count(UNRECORDED) == 1


@pytest.mark.parametrize('between', [
    reply(12), prompt(12, 'Synthetic typed'), end(12), enqueue(12, 'Synthetic queued'),
    row('attachment', 12, attachment=dict(type='synthetic')), row('system', 12, subtype='synthetic'),
], ids=['reply', 'user-row', 'turn-end', 'enqueue', 'attachment', 'system-row'])
def test_any_other_row_between_the_dequeue_and_the_notice_row_keeps_the_hold(tmp_path, between):
    state, _ = read(tmp_path, on_2331([*turn(0), enqueue(10), dequeue(11), between, notice_row(13)]))
    assert held(state) and UNRECORDED in state.queued


def test_the_held_seat_is_named_on_the_status_line(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from quarterdeck import headlines, watch
    state, record = read(tmp_path, [*turn(0), enqueue(10), dequeue(11)])
    seat = SimpleNamespace(name='synthetic-seat', harness=claude.ClaudeHarness(), record=lambda: record)
    monkeypatch.setattr(record_follow, 'state', lambda actual, path: state)
    step = watch._run_step('queue', seat, {}, None, None, None)
    named = f'synthetic-seat: {WORDS}'
    assert ('seat_holds', named, 'append') in step.ops and not any(op[0] == 'needs_human' for op in step.ops)
    facts = watch.Facts(service='ok', waiting=0, oldest=None, blind=0, unsettled=0, seat_holds=[named])
    assert named in headlines.details(facts), 'the detailed status gives the words'
    assert 'synthetic-seat' in facts.line(), 'the status line shows the held seat'
