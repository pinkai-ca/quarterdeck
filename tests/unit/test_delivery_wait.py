"""Why a delivery first waits, and how its wait ends, in the log (delivery_wait): fixed words and seconds only.

The module on its own: the waiting read's set-aside record, the fixed words, the journal and its form, settle on
generated notes, and the lines' quiet standing in the service's pacing. The cases through the service's own walk stand
beside the other delivery cases, in tests/unit/test_withheld_hold_clears.py, which the standing sets carry.
"""

from datetime import timedelta
import json

import pytest

from quarterdeck import delivery_wait, post, service
from quarterdeck.door import CAPTURE_BUSY, PROVIDER_WAIT, Reading
from quarterdeck.service import Service

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


# -- the reading the walk already makes ---------------------------------------------------------------------------

def test_the_waiting_read_tells_its_scope_what_it_set_aside_without_changing_the_list(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    read = store.new('report', 'desk', 'worker', 'a report the seat read whole')  # read_ids counts non-obligations
    kept = store.new('order', 'desk', 'worker', 'a task reserved for a successor')
    monkeypatch.setattr(post.Store, 'read_ids', lambda self, seat, **kw: frozenset({read.id}))
    from quarterdeck import compaction
    monkeypatch.setattr(compaction, 'withheld', lambda runtime_, seat: ({kept.id}, False))
    plain = attempts.undelivered(store, 'worker')
    journal = {read.id: ['working', read.at.isoformat()]}  # the journal's own form: an active wait
    watched = delivery_wait.Aside(journal)
    with post.delivery_aside('worker', watched):
        assert attempts.undelivered(store, 'worker') == plain == []
    assert {key: value[0] for key, value in watched.items()} == {read.id: 'read or reported on', kept.id: 'reserved'}
    unwatched = delivery_wait.Aside()
    with post.delivery_aside('worker', unwatched):
        attempts.undelivered(store, 'worker')
    assert set(unwatched) == {kept.id}, 'an end word only for a watched wait: never every read message'
    assert all(len(entry) == 3 and entry[2] is not None for entry in watched.values()), 'each with its moment'
    other = delivery_wait.Aside(journal)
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
    """This pass's one journal read, with what its waiting read set aside: ENTRIES, {id: (word, posted, seen)}."""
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
    aside[early.id] = ('delivery hold', early.at, clock[0])  # set aside by the read, at base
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
        now = post.now()
        delivery_wait.settle(stand, 'worker', aside=read_now(stand, **{active.id: (word, active.at, now),
                                                                        fresh.id: (word, fresh.at, now)}))
    waits = delivery_wait.load(tmp_path, 'worker')
    assert waits[active.id][0] == 'activity unknown' and waits[fresh.id][0] == 'delivery hold'
    assert events(stand) == ['delivery-wait', 'delivery-wait'], 'no end, one start each'


@pytest.mark.parametrize('word', ['read or reported on', 'settled'])
def test_a_read_or_report_receipt_or_settled_notice_from_the_same_read_ends_the_wait(tmp_path, word):
    stand, item = Stand(tmp_path), message('ord-synthetic-j')
    started(stand, item)
    delivery_wait.settle(stand, 'worker', aside=read_now(stand, **{item.id: (word, item.at, post.now())}))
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


FORMS = {
    'reason-list': '{"version": 1, "waits": {"ord-synthetic-s": [["a", "list"], "2031-01-01T00:00:00+00:00"]}}',
    'naive-time': '{"version": 1, "waits": {"ord-synthetic-s": ["working", "2031-01-01T00:00:00"]}}',
    'free-reason': '{"version": 1, "waits": {"ord-synthetic-s": ["some free text", "2031-01-01T00:00:00+00:00"]}}',
    'time-number': '{"version": 1, "waits": {"ord-synthetic-s": ["working", 7]}}',
    'waits-list': '{"version": 1, "waits": []}',
    'version-2': '{"version": 2, "waits": {}}',
    'version-true': '{"version": true, "waits": {}}',
    'version-float': '{"version": 1.0, "waits": {}}',
    'top-list': '[]',
    'bad-json': '{not json',
}


def form(name):
    """The journal text named NAME, generated here: the large ones are never a parameter."""
    if name in FORMS:
        return FORMS[name]
    if name == 'deep-brackets':  # below the byte limit, so the nesting reaches the decoder
        return '[' * 60000 + ']' * 60000
    if name == 'deep-objects':
        return '{"a": ' * 15000 + '1' + '}' * 15000
    if name == 'too-many':
        return json.dumps(dict(version=1, waits={f'ord-synthetic-{n}': ['working', '2031-01-01T00:00:00+00:00']
                                                 for n in range(delivery_wait.BOUND + 1)}))
    assert name == 'too-large'
    return json.dumps(dict(version=1, waits={'ord-synthetic-s': ['working', '2031-01-01T00:00:00+00:00']},
                           pad='x' * delivery_wait.LIMIT))


@pytest.mark.parametrize('name', [*FORMS, 'deep-brackets', 'deep-objects', 'too-many', 'too-large'])
def test_a_journal_out_of_form_is_read_as_unreadable_said_once_and_kept(tmp_path, name):
    text = form(name)
    if name.startswith('deep'):
        assert len(text.encode()) <= delivery_wait.LIMIT, 'within the byte limit: the decoder itself refuses it'
    path = delivery_wait.path(tmp_path, 'worker')
    path.parent.mkdir(parents=True)
    path.write_text(text)
    assert delivery_wait.watching(tmp_path, 'worker').readable is False
    stand = Stand(tmp_path)
    for _ in range(2):
        delivery_wait.note(stand, 'worker', message('ord-synthetic-t'), 'working')
        delivery_wait.settle(stand, 'worker', aside=delivery_wait.watching(tmp_path, 'worker'))
    assert stand.rows == [dict(event='delivery-wait-journal', seat='worker', state='unreadable')]
    assert path.read_text() == text


@pytest.mark.parametrize('waits', [
    {'ord-synthetic-y': ['working', '2031-01-01T00:00:00']},
    {'ord-synthetic-y': ['some free text', '2031-01-01T00:00:00+00:00']},
    {'': ['working', '2031-01-01T00:00:00+00:00']},
    {'ord-synthetic-y': ['working']},
], ids=['naive-time', 'free-reason', 'empty-key', 'short-entry'])
def test_save_refuses_whatever_the_next_read_would_refuse(tmp_path, waits):
    with pytest.raises(ValueError):
        delivery_wait.save(tmp_path, 'worker', waits)
    assert not delivery_wait.path(tmp_path, 'worker').exists()
    good = {'ord-synthetic-y': ['working', '2031-01-01T00:00:00+00:00']}
    delivery_wait.save(tmp_path, 'worker', good)
    assert delivery_wait.load(tmp_path, 'worker') == good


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


# -- quiet in the service's pacing --------------------------------------------------------------------------------

def logging_service(tmp_path):
    svc = object.__new__(Service)
    svc.runtime, svc.log_path = tmp_path, tmp_path / 'log' / 'service.jsonl'
    return svc


@pytest.mark.parametrize('before', [False, True])
def test_the_wait_lines_leave_the_pass_s_work_as_it_was(tmp_path, before):
    """service.log marks the pass as having worked for its other lines, which paces the service (_rest) and its idle
    retirement (retire_post); these diagnostics leave the mark as it was, whichever way it stood."""
    assert set(delivery_wait.EVENTS) <= set(service.QUIET_EVENTS)
    assert {'post-retired', 'service-timing'} <= set(service.QUIET_EVENTS) and 'delivery' not in service.QUIET_EVENTS
    svc = logging_service(tmp_path)
    svc.pass_had_work = before
    for event in delivery_wait.EVENTS:
        svc.log(event, seat='worker')
    assert svc.pass_had_work is before
    item = message('ord-synthetic-z')
    delivery_wait.note(svc, 'worker', item, 'working')
    delivery_wait.settle(svc, 'worker')  # a real first wait, through the service's own log
    delivery_wait.note_end(svc, 'worker', item, 'replied')
    delivery_wait.settle(svc, 'worker')
    rows = [json.loads(line) for line in svc.log_path.read_text().splitlines()]
    assert [row['event'] for row in rows][-2:] == ['delivery-wait', 'delivery-wait-end']
    assert svc.pass_had_work is before
    svc.log('delivery', seat='worker')
    assert svc.pass_had_work is True, 'any other line still marks the pass'
