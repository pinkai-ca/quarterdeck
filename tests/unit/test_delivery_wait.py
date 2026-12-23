"""Why a delivery first waits, and how its wait ends, in the log (delivery_wait): fixed words and seconds only.

Through the service's own walk (Service.deliveries, _deliver_current, the door) on a stand-in pane and a Codex record
written by the test, and on the module's own settle with generated notes. No program runs; nothing here changes when
or how a message is delivered, and every case checks the delivery itself goes on as before.
"""

from datetime import timedelta
import json

import pytest

from quarterdeck import delivery_wait, pending_delivery, post
from quarterdeck.door import CAPTURE_BUSY, PROVIDER_WAIT, Door, Reading
from quarterdeck.service import Service
from .test_pending_delivery import setup  # noqa: F401  (the delivering pane and record)
from .test_withheld_hold_clears import frame_hold, receipt

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
EVENTS = ('delivery-wait', 'delivery-wait-end', 'delivery-wait-journal', 'delivery-wait-bound', 'delivery-wait-error')


def lines(svc):
    if not svc.log_path.exists():
        return []
    return [row for line in svc.log_path.read_text().splitlines()
            if (row := json.loads(line))['event'] in EVENTS]


def closed(monkeypatch, reason, clears='time', **fields):
    """The door reads closed with REASON while state['closed'] holds; then the real reading again."""
    original, state = Door.reading, {'closed': True}

    def reading(self, *args, **kwargs):
        if state['closed']:
            return Reading(False, reason, clears, **fields)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Door, 'reading', reading)
    return state


def journal(svc, seat):
    path = delivery_wait.path(svc.runtime, seat.name)
    return json.loads(path.read_text())['waits'] if path.exists() else {}


def private(rows, message):
    """No id, short id, text, subject or sender of the message in any new line."""
    text = json.dumps(rows)
    return all(part not in text for part in (message.id, message.short, message.body, message.sender))


# -- through the walk ---------------------------------------------------------------------------------------------

def test_activity_unknown_logs_one_first_wait_and_a_later_actual_delivery_ends_it(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    state = closed(monkeypatch, 'current activity unknown')
    message = svc.store.new('order', 'desk', seat.name, 'a task that first waits')
    svc.deliveries()
    [first] = lines(svc)
    assert (first['event'], first['seat'], first['reason']) == ('delivery-wait', seat.name, 'activity unknown')
    assert isinstance(first['since_post'], int) and first['since_post'] >= 0
    assert set(first) == {'at', 'event', 'seat', 'reason', 'since_post'}
    assert live['pasted'] == 0 and not svc.attempts.for_message(message.id), 'no attempt while the door is closed'
    before = delivery_wait.path(svc.runtime, seat.name).read_bytes()
    svc.deliveries()
    assert len(lines(svc)) == 1, 'once per message'
    assert delivery_wait.path(svc.runtime, seat.name).read_bytes() == before, 'an unchanged wait writes nothing'
    state['closed'] = False
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1, 'the delivery goes on as before'
    assert len(lines(svc)) == 1, 'typed but not yet confirmed: no end'
    receipt(svc, seat, record, live)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'delivered'
    rows = lines(svc)
    assert [(row['event'], row.get('outcome')) for row in rows] == [('delivery-wait', None), ('delivery-wait-end', 'delivered')]
    assert set(rows[1]) == {'at', 'event', 'seat', 'outcome', 'since_post'}
    assert journal(svc, seat) == {} and private(rows, message)
    svc.deliveries()
    assert len(lines(svc)) == 2, 'an end is logged once'


def test_a_message_delivered_at_its_first_try_writes_nothing(setup):  # noqa: F811
    svc, seat, live, record = setup
    svc.store.new('order', 'desk', seat.name, 'a task typed at once')
    svc.deliveries()
    receipt(svc, seat, record, live)
    svc.deliveries()
    assert live['pasted'] == 1 and lines(svc) == [] and not delivery_wait.path(svc.runtime, seat.name).exists()


def test_a_withheld_attempt_is_no_end_and_the_wait_stays_active(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    state = closed(monkeypatch, 'text in the box', 'needs a human')
    message = svc.store.new('order', 'desk', seat.name, 'a task withheld after its wait')
    svc.deliveries()
    state['closed'] = False
    frame_hold(monkeypatch).append(True)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'withheld'
    assert [(row['event'], row.get('reason')) for row in lines(svc)] == [('delivery-wait', 'box not empty')]
    assert list(journal(svc, seat).values())[0][0] == 'box not empty', 'still active, under its first reason'


def test_a_withheld_first_attempt_is_itself_the_first_wait(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    frame_hold(monkeypatch).append(True)
    message = svc.store.new('order', 'desk', seat.name, 'a task withheld at its first try')
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'withheld'
    assert [(row['event'], row['reason']) for row in lines(svc)] == [('delivery-wait', 'withheld')]


def test_a_restarted_service_repeats_no_first_line_and_logs_the_end(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    state = closed(monkeypatch, 'current activity unknown')
    message = svc.store.new('order', 'desk', seat.name, 'a task across a restart')
    svc.deliveries()
    restarted = Service(svc.ship, svc.tmux)
    try:
        restarted.deliveries()
        assert len(lines(svc)) == 1, 'the journal survives the restart'
        state['closed'] = False
        restarted.deliveries()
        receipt(restarted, restarted.seat(seat.name), record, live)
        restarted.deliveries()
        assert [row['event'] for row in lines(svc)] == ['delivery-wait', 'delivery-wait-end']
        assert lines(svc)[1]['outcome'] == 'delivered' and restarted.attempts.latest()[message.id] == 'delivered'
    finally:
        restarted.ledger.close()


def test_an_unproved_launch_is_its_own_word(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    monkeypatch.setattr(pending_delivery, 'current_identity', lambda _seat: None)
    message = svc.store.new('order', 'desk', seat.name, 'a task with no proved launch')
    svc.deliveries()
    assert [(row['event'], row['reason']) for row in lines(svc)] == [('delivery-wait', 'identity unproved')]
    assert not svc.attempts.for_message(message.id)


def test_the_rest_of_a_batch_behind_a_closed_door_waits_on_that_reading(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    first = svc.store.new('order', 'desk', seat.name, 'the first task')
    second = svc.store.new('order', 'desk', seat.name, 'the second task')
    original, calls = Door.reading, []

    def reading(self, *args, **kwargs):  # open for the first message, then working: the second is never examined
        calls.append(True)
        return original(self, *args, **kwargs) if len(calls) == 1 else Reading(False, PROVIDER_WAIT, working=True)
    monkeypatch.setattr(Door, 'reading', reading)
    svc.deliveries()
    assert live['pasted'] == 1 and not svc.attempts.for_message(second.id)
    assert [(row['event'], row['reason']) for row in lines(svc)] == [('delivery-wait', 'working')]
    assert list(journal(svc, seat)) == [second.id] and first.id not in journal(svc, seat)


@pytest.mark.parametrize('text', ['{not json',
                                  '{"version": 1, "waits": {"ord-synthetic-x": [["a"], "2031-01-01T00:00:00+00:00"]}}',
                                  '[' * 200000])
def test_a_journal_out_of_form_logs_nothing_keeps_the_file_and_the_delivery_completes(setup, monkeypatch, text):  # noqa: F811
    svc, seat, live, record = setup
    path = delivery_wait.path(svc.runtime, seat.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    state = closed(monkeypatch, 'current activity unknown')
    message = svc.store.new('order', 'desk', seat.name, 'a task beside a journal out of form')
    svc.deliveries()
    svc.deliveries()
    assert [row['event'] for row in lines(svc)] == ['delivery-wait-journal'], 'said once, never guessed'
    assert path.read_text() == text
    state['closed'] = False
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1, 'the seat was not skipped: its delivery goes on'
    receipt(svc, seat, record, live)
    svc.deliveries()
    assert svc.attempts.latest()[message.id] == 'delivered' and path.read_text() == text


def test_a_log_that_cannot_be_written_never_changes_the_delivery(setup, monkeypatch):  # noqa: F811
    svc, seat, live, record = setup
    state = closed(monkeypatch, 'current activity unknown')
    message = svc.store.new('order', 'desk', seat.name, 'a task whose wait cannot be logged')
    original = svc.log

    def log(event, **data):
        if event.startswith('delivery-wait'):
            raise OSError('synthetic log failure')
        return original(event, **data)
    monkeypatch.setattr(svc, 'log', log)
    svc.deliveries()
    state['closed'] = False
    svc.deliveries()
    assert live['pasted'] == live['submitted'] == 1 and svc.attempts.for_message(message.id)


# -- the reading the walk already makes ---------------------------------------------------------------------------

def test_the_waiting_read_tells_its_scope_what_it_set_aside_without_changing_the_list(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    read = store.new('order', 'desk', 'worker', 'a task the seat read in its thread')
    kept = store.new('order', 'desk', 'worker', 'a task reserved for a successor')
    monkeypatch.setattr(post.Store, 'read_ids', lambda self, seat, **kw: frozenset({read.id}))
    from quarterdeck import compaction
    monkeypatch.setattr(compaction, 'withheld', lambda runtime_, seat: ({kept.id}, False))
    plain = attempts.undelivered(store, 'worker')
    watched = delivery_wait.Aside({read.id})
    with post.delivery_aside('worker', watched):
        assert attempts.undelivered(store, 'worker') == plain == []
    assert {key: value[0] for key, value in watched.items()} == {read.id: 'read or reported on', kept.id: 'reserved'}
    unwatched = delivery_wait.Aside()
    with post.delivery_aside('worker', unwatched):
        attempts.undelivered(store, 'worker')
    assert set(unwatched) == {kept.id}, 'an end word only for a watched wait: never every read message'
    other = delivery_wait.Aside({read.id})
    with post.delivery_aside('another-seat', other):
        attempts.undelivered(store, 'worker')
    assert other == {}, 'only the scope\'s own seat'


# -- the fixed words ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize('reading, word', [
    (Reading(False, 'current activity unknown', 'time'), 'activity unknown'),
    (Reading(False, 'working, program does not queue', 'time', working=True), 'working'),
    (Reading(False, PROVIDER_WAIT, working=True), 'working'),
    (Reading(False, 'text in the box', 'needs a human'), 'box not empty'),
    (Reading(False, 'starting, waiting for the input box', 'time'), 'starting'),
    (Reading(False, 'blank screen, the program is starting or drawing', 'time'), 'starting'),
    (Reading(False, CAPTURE_BUSY, 'time'), 'capture busy'),
    (Reading(False, 'no program in the pane', 'qd up'), 'no program'),
    (Reading(False, 'screen could not be captured', 'needs a human'), 'screen not captured'),
    (Reading(False, 'box not found on the screen', 'needs a human'), 'box not found'),
    (Reading(False, 'synthetic wall words', 'quota reset or another pool'), 'pool walled'),
    (Reading(False, 'a synthetic notice', 'dismissable'), 'interruption'),
    (Reading(False, 'unknown dialog: synthetic', 'needs a human'), 'needs a human'),
    (Reading(False, 'some synthetic free text', 'something else'), 'door closed'),
])
def test_every_door_reading_maps_to_a_fixed_word_never_its_own_text(reading, word):
    assert delivery_wait.door_word(reading) == word and word in delivery_wait.REASONS


# -- settling, on generated notes ---------------------------------------------------------------------------------

class Stand:
    """A service with a runtime and a log, as settle uses them."""

    def __init__(self, runtime):
        self.runtime, self.rows = runtime, []

    def log(self, event, **data):
        self.rows.append(dict(event=event, **data))


def message(identifier, minutes=5):
    return post.Message(identifier, 'order', 'desk', 'worker', post.now() - timedelta(minutes=minutes), 'synthetic body')


def started(stand, *messages, word='activity unknown'):
    for item in messages:
        delivery_wait.note(stand, 'worker', item, word)
    delivery_wait.settle(stand, 'worker')


def read_now(stand, **entries):
    """This pass's one journal read, with what its waiting read set aside: ENTRIES, {id: (word, posted)}."""
    aside = delivery_wait.watching(stand.runtime, 'worker')
    aside.update(entries)
    return aside


def events(stand):
    return [row['event'] for row in stand.rows]


@pytest.mark.parametrize('result', [None, 'withheld', 'queued', 'blind', 'pending', 'unconfirmed', 'unacted',
                                    'uncertain', 'resend', 'not-in-closed-record'])
def test_a_result_that_can_still_wait_ends_nothing(tmp_path, result):
    stand, item = Stand(tmp_path), message('ord-synthetic-a')
    started(stand, item)
    delivery_wait.settle(stand, 'worker', results={item.id: result}, complete=True)
    delivery_wait.note_attempt(stand, 'worker', item, result)
    delivery_wait.settle(stand, 'worker')
    assert events(stand) == ['delivery-wait'] and item.id in delivery_wait.load(tmp_path, 'worker')


@pytest.mark.parametrize('result, outcome', [('delivered', 'delivered'), ('replied', 'replied'),
                                             ('abandoned', 'abandoned'), ('watch', 'delivered by watch'),
                                             ('launch', 'in a launch opening')])
def test_each_final_result_from_a_complete_inventory_ends_the_wait_with_its_own_word(tmp_path, result, outcome):
    stand, item = Stand(tmp_path), message('ord-synthetic-b')
    started(stand, item)
    delivery_wait.settle(stand, 'worker', results={item.id: result}, complete=False)
    assert events(stand) == ['delivery-wait'], 'an incomplete inventory proves nothing'
    delivery_wait.settle(stand, 'worker', results={item.id: result}, complete=True)
    end = stand.rows[-1]
    assert (end['event'], end['outcome']) == ('delivery-wait-end', outcome) and end['since_post'] >= 299
    assert delivery_wait.load(tmp_path, 'worker') == {}


def test_not_in_its_record_stays_active_until_a_later_delivery(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-c')
    started(stand, item)
    delivery_wait.settle(stand, 'worker', results={item.id: 'not-in-closed-record'}, complete=True)
    assert events(stand) == ['delivery-wait']
    delivery_wait.settle(stand, 'worker', results={item.id: 'delivered'}, complete=True)
    assert (stand.rows[-1]['event'], stand.rows[-1]['outcome']) == ('delivery-wait-end', 'delivered')


def test_the_delivery_s_own_final_attempt_ends_it_whatever_the_inventory(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-d')
    started(stand, item)
    delivery_wait.note_attempt(stand, 'worker', item, 'delivered')
    delivery_wait.settle(stand, 'worker', results={}, complete=False)
    assert (stand.rows[-1]['event'], stand.rows[-1]['outcome']) == ('delivery-wait-end', 'delivered')


def test_each_time_is_its_own_observation_never_the_end_of_the_batch(tmp_path, monkeypatch):
    stand, base = Stand(tmp_path), post.now()
    clock = [base]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    early = post.Message('ord-synthetic-e', 'order', 'desk', 'worker', base - timedelta(seconds=10), 'early')
    late = post.Message('ord-synthetic-f', 'order', 'desk', 'worker', base - timedelta(seconds=10), 'late')
    aside = delivery_wait.watching(tmp_path, 'worker')  # the read, observed at base
    aside[early.id] = ('delivery hold', early.at)
    clock[0] = base + timedelta(seconds=120)  # a later door, two minutes on
    delivery_wait.note(stand, 'worker', late, 'activity unknown')
    clock[0] = base + timedelta(seconds=600)  # settled long after
    delivery_wait.settle(stand, 'worker', aside=aside)
    seconds = {row['reason']: row['since_post'] for row in stand.rows}
    assert seconds == {'delivery hold': 10, 'activity unknown': 130}


def test_an_end_learned_in_a_later_pass_is_timed_at_that_pass_s_first_observation(tmp_path, monkeypatch):
    stand, base = Stand(tmp_path), post.now()
    clock = [base]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    item = post.Message('ord-synthetic-g', 'order', 'desk', 'worker', base - timedelta(seconds=30), 'body')
    started(stand, item)
    clock[0] = base + timedelta(seconds=300)
    aside = read_now(stand)  # this pass's read, observed now
    clock[0] = base + timedelta(seconds=900)
    delivery_wait.settle(stand, 'worker', aside=aside, results={item.id: 'delivered'}, complete=True)
    assert stand.rows[-1]['since_post'] == 330


def test_suppression_by_a_hold_reservation_or_successor_keeps_the_wait_and_starts_one(tmp_path):
    stand = Stand(tmp_path)
    active, fresh = message('ord-synthetic-h'), message('ord-synthetic-i', minutes=2)
    started(stand, active)
    for word in ('delivery hold', 'reserved', 'successor handoff'):
        delivery_wait.settle(stand, 'worker', aside=read_now(stand, **{active.id: (word, active.at),
                                                                        fresh.id: (word, fresh.at)}))
    waits = delivery_wait.load(tmp_path, 'worker')
    assert waits[active.id][0] == 'activity unknown' and waits[fresh.id][0] == 'delivery hold'
    assert events(stand) == ['delivery-wait', 'delivery-wait'], 'no end, one start each'


@pytest.mark.parametrize('word', ['read or reported on', 'settled'])
def test_a_read_or_report_receipt_or_settled_notice_from_the_same_read_ends_the_wait(tmp_path, word):
    stand, item = Stand(tmp_path), message('ord-synthetic-j')
    started(stand, item)
    delivery_wait.settle(stand, 'worker', aside=read_now(stand, **{item.id: (word, item.at)}))
    assert (stand.rows[-1]['event'], stand.rows[-1]['outcome']) == ('delivery-wait-end', word)


def test_an_end_word_for_a_message_with_no_active_wait_writes_nothing(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-k')
    delivery_wait.note_end(stand, 'worker', item, 'replied')
    delivery_wait.note_attempt(stand, 'worker', message('ord-synthetic-l'), 'delivered')
    delivery_wait.settle(stand, 'worker')
    assert stand.rows == [] and not delivery_wait.path(tmp_path, 'worker').exists()


def test_an_unknown_word_is_never_noted(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-m')
    delivery_wait.note(stand, 'worker', item, 'some synthetic free text')
    delivery_wait.note(stand, 'worker', item, ['not', 'a', 'word'])
    delivery_wait.note_end(stand, 'worker', item, 'some synthetic free text')
    delivery_wait.settle(stand, 'worker')
    assert stand.rows == []


def test_notes_left_by_a_pass_that_failed_are_dropped_at_the_next(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-n')
    delivery_wait.note(stand, 'worker', item, 'working')  # a pass that never reached its settle
    delivery_wait.begin(stand, 'worker')
    delivery_wait.settle(stand, 'worker')
    assert stand.rows == [] and not delivery_wait.path(tmp_path, 'worker').exists()


def test_the_bound_never_drops_an_active_wait_and_says_so_once(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery_wait, 'BOUND', 2)
    stand = Stand(tmp_path)
    started(stand, message('ord-synthetic-o'), message('ord-synthetic-p'))
    started(stand, message('ord-synthetic-q'))
    started(stand, message('ord-synthetic-r'))
    assert set(delivery_wait.load(tmp_path, 'worker')) == {'ord-synthetic-o', 'ord-synthetic-p'}
    assert events(stand) == ['delivery-wait', 'delivery-wait', 'delivery-wait-bound']
    assert stand.rows[-1]['active'] == 2


@pytest.mark.parametrize('text', [
    '{"version": 1, "waits": {"ord-synthetic-s": [["a", "list"], "2031-01-01T00:00:00+00:00"]}}',
    '{"version": 1, "waits": {"ord-synthetic-s": ["working", "2031-01-01T00:00:00"]}}',
    '{"version": 1, "waits": {"ord-synthetic-s": ["some free text", "2031-01-01T00:00:00+00:00"]}}',
    '{"version": 1, "waits": {"ord-synthetic-s": ["working", 7]}}',
    '{"version": 1, "waits": []}',
    '{"version": 2, "waits": {}}',
    '[]',
    '{not json',
    '[' * 200000,
    'deep-object',
    'too-many',
    'too-large',
])
def test_a_journal_out_of_form_is_read_as_unreadable_said_once_and_kept(tmp_path, text):
    path = delivery_wait.path(tmp_path, 'worker')
    path.parent.mkdir(parents=True)
    if text == 'deep-object':
        text = '{"a": ' * 100000 + '1' + '}' * 100000
    elif text == 'too-many':
        text = json.dumps(dict(version=1, waits={f'ord-synthetic-{n}': ['working', '2031-01-01T00:00:00+00:00']
                                                 for n in range(delivery_wait.BOUND + 1)}))
    elif text == 'too-large':
        text = json.dumps(dict(version=1, waits={'ord-synthetic-s': ['working', '2031-01-01T00:00:00+00:00']},
                               pad='x' * delivery_wait.LIMIT))
    path.write_text(text)
    assert delivery_wait.watching(tmp_path, 'worker').readable is False
    stand = Stand(tmp_path)
    for _ in range(2):
        delivery_wait.note(stand, 'worker', message('ord-synthetic-t'), 'working')
        delivery_wait.settle(stand, 'worker', aside=delivery_wait.watching(tmp_path, 'worker'))
    assert stand.rows == [dict(event='delivery-wait-journal', seat='worker', state='unreadable')]
    assert path.read_text() == text


def test_a_failed_journal_write_logs_no_line_and_names_no_exception(tmp_path, monkeypatch):
    stand, item = Stand(tmp_path), message('ord-synthetic-u')

    def broken(*args, **kwargs):
        raise OSError('synthetic write failure')
    monkeypatch.setattr(delivery_wait, 'save', broken)
    started(stand, item)
    assert stand.rows == [dict(event='delivery-wait-error', seat='worker', step='settle')]
    assert not delivery_wait.path(tmp_path, 'worker').exists()


def test_a_failed_log_after_the_journal_raises_nothing_and_loses_only_those_lines(tmp_path):
    item = message('ord-synthetic-v')

    class Silent(Stand):
        def log(self, event, **data):
            raise OSError('synthetic log failure')
    stand = Silent(tmp_path)
    started(stand, item)
    assert item.id in delivery_wait.load(tmp_path, 'worker'), 'kept: the next pass logs no second first line'
    stand = Stand(tmp_path)
    started(stand, item)
    assert stand.rows == []


def test_a_stand_in_service_with_no_runtime_keeps_no_journal(tmp_path):
    class Bare:
        def log(self, event, **data):
            raise AssertionError('nothing is logged')
    bare = Bare()
    delivery_wait.note(bare, 'worker', message('ord-synthetic-w'), 'working')
    delivery_wait.settle(bare, 'worker')
    assert delivery_wait.watching(None, 'worker').readable is False
