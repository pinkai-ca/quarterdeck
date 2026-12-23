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
    active = frozenset({read.id})  # the seat's active waits, as the index in memory has them
    watched = delivery_wait.Aside(active)
    with post.delivery_aside('worker', watched):
        assert attempts.undelivered(store, 'worker') == plain == []
    assert {key: value[0] for key, value in watched.items()} == {read.id: 'read or reported on', kept.id: 'reserved'}
    unwatched = delivery_wait.Aside()
    with post.delivery_aside('worker', unwatched):
        attempts.undelivered(store, 'worker')
    assert set(unwatched) == {kept.id}, 'an end word only for a watched wait: never every read message'
    assert all(len(entry) == 3 and entry[2] is not None for entry in watched.values()), 'each with its moment'
    other = delivery_wait.Aside(active)
    with post.delivery_aside('another-seat', other):
        attempts.undelivered(store, 'worker')
    assert other == {}, 'only the scope\'s own seat'


def test_a_failing_set_aside_record_never_reaches_the_waiting_read(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    store.new('order', 'desk', 'worker', 'a task that waits to be typed')
    kept = store.new('order', 'desk', 'worker', 'a task reserved for a successor')
    from quarterdeck import compaction
    monkeypatch.setattr(compaction, 'withheld', lambda runtime_, seat: ({kept.id}, False))
    plain = [m.id for m in attempts.undelivered(store, 'worker')]

    class Broken(delivery_wait.Aside):
        def update(self, *args, **kwargs):
            raise RuntimeError('synthetic record failure')
    with post.delivery_aside('worker', Broken(frozenset({kept.id}))):
        assert [m.id for m in attempts.undelivered(store, 'worker')] == plain and plain, 'the list is unchanged'

    class Poisoned:
        def __contains__(self, item):
            raise RuntimeError('synthetic membership failure')

        def __bool__(self):
            return True
    odd = delivery_wait.Aside()
    odd.watched = Poisoned()  # its active set fails inside the comprehension the read builds for it
    with post.delivery_aside('worker', odd):
        assert [m.id for m in attempts.undelivered(store, 'worker')] == plain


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
    """A service with a runtime and a log, as flush uses them; its I/O of journals and lines, in order."""

    def __init__(self, runtime):
        self.runtime, self.rows = runtime, []

    def log(self, event, **data):
        self.rows.append(dict(event=event, **data))


def message(identifier, minutes=5):
    return post.Message(identifier, 'order', 'desk', 'worker', post.now() - timedelta(minutes=minutes), 'synthetic body')


def started(stand, *messages, word='activity unknown'):
    for item in messages:
        delivery_wait.note(stand, 'worker', item, word)
    delivery_wait.flush(stand)


def visited(stand, results=None, complete=True, **entries):
    """One walk visit of 'worker': what its waiting read set aside, ENTRIES {id: (word, posted, seen)}, and its
    results; then the flush after the walk."""
    aside = delivery_wait.observe(stand, 'worker')
    aside.update(entries)
    delivery_wait.visit(stand, 'worker', aside, results, complete)
    delivery_wait.flush(stand)


def events(stand):
    return [row['event'] for row in stand.rows]


@pytest.mark.parametrize('result', [None, 'withheld', 'queued', 'blind', 'pending', 'unconfirmed', 'unacted',
                                    'uncertain', 'resend', 'not-in-closed-record'])
def test_a_result_that_can_still_wait_ends_nothing(tmp_path, result):
    stand, item = Stand(tmp_path), message('ord-synthetic-a')
    started(stand, item)
    visited(stand, results={item.id: result})
    delivery_wait.note_attempt(stand, 'worker', item, result)
    delivery_wait.flush(stand)
    assert events(stand) == ['delivery-wait'] and item.id in delivery_wait.load(tmp_path, 'worker')


@pytest.mark.parametrize('result, outcome', [('delivered', 'delivered'), ('replied', 'replied'),
                                             ('abandoned', 'abandoned'), ('watch', 'delivered by watch'),
                                             ('launch', 'in a launch opening')])
def test_each_final_result_from_a_complete_inventory_ends_the_wait_with_its_own_word(tmp_path, result, outcome):
    stand, item = Stand(tmp_path), message('ord-synthetic-b')
    started(stand, item)
    visited(stand, results={item.id: result}, complete=False)
    assert events(stand) == ['delivery-wait'], 'an incomplete inventory proves nothing'
    visited(stand, results={item.id: result}, complete=True)
    end = stand.rows[-1]
    assert (end['event'], end['outcome']) == ('delivery-wait-end', outcome) and end['since_post'] >= 299
    assert not delivery_wait.path(tmp_path, 'worker').exists(), 'its last entry closed: the journal is gone'


def test_not_in_its_record_stays_active_until_a_later_delivery(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-c')
    started(stand, item)
    visited(stand, results={item.id: 'not-in-closed-record'})
    assert events(stand) == ['delivery-wait']
    visited(stand, results={item.id: 'delivered'})
    assert (stand.rows[-1]['event'], stand.rows[-1]['outcome']) == ('delivery-wait-end', 'delivered')


def test_the_delivery_s_own_final_attempt_ends_it_whatever_the_inventory(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-d')
    started(stand, item)
    delivery_wait.note_attempt(stand, 'worker', item, 'delivered')
    visited(stand, results={}, complete=False)
    assert (stand.rows[-1]['event'], stand.rows[-1]['outcome']) == ('delivery-wait-end', 'delivered')


def test_a_first_wait_and_its_end_in_one_pass_are_both_logged_in_that_order(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-e')
    delivery_wait.note(stand, 'worker', item, 'working')  # the seat's first visit
    delivery_wait.note_attempt(stand, 'worker', item, 'delivered')  # its second visit, in the same pass
    delivery_wait.flush(stand)
    assert [(row['event'], row.get('reason') or row.get('outcome')) for row in stand.rows] == [
        ('delivery-wait', 'working'), ('delivery-wait-end', 'delivered')]
    assert not delivery_wait.path(tmp_path, 'worker').exists(), 'nothing left open: nothing journaled'


def test_each_time_is_its_own_observation_never_the_end_of_the_walk(tmp_path, monkeypatch):
    stand, base = Stand(tmp_path), post.now()
    clock = [base]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    early = post.Message('ord-synthetic-f', 'order', 'desk', 'worker', base - timedelta(seconds=10), 'early')
    late = post.Message('ord-synthetic-g', 'order', 'desk', 'worker', base - timedelta(seconds=10), 'late')
    aside = delivery_wait.observe(stand, 'worker')
    aside.update({early.id: ('delivery hold', early.at, clock[0])})  # set aside by the read, at base
    clock[0] = base + timedelta(seconds=120)  # a later door, two minutes on
    delivery_wait.note(stand, 'worker', late, 'activity unknown')
    delivery_wait.visit(stand, 'worker', aside, {}, True)
    clock[0] = base + timedelta(seconds=600)  # flushed long after
    delivery_wait.flush(stand)
    seconds = {row['reason']: row['since_post'] for row in stand.rows}
    assert seconds == {'delivery hold': 10, 'activity unknown': 130}


def test_an_end_learned_in_a_later_pass_is_timed_at_that_pass_s_inventory(tmp_path, monkeypatch):
    stand, base = Stand(tmp_path), post.now()
    clock = [base]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    item = post.Message('ord-synthetic-h', 'order', 'desk', 'worker', base - timedelta(seconds=30), 'body')
    started(stand, item)
    clock[0] = base + timedelta(seconds=300)
    aside = delivery_wait.observe(stand, 'worker')  # just after this pass's results were read
    clock[0] = base + timedelta(seconds=900)
    delivery_wait.visit(stand, 'worker', aside, {item.id: 'delivered'}, True)
    delivery_wait.flush(stand)
    assert stand.rows[-1]['since_post'] == 330


def test_suppression_by_a_hold_reservation_or_successor_keeps_the_wait_and_starts_one(tmp_path):
    stand = Stand(tmp_path)
    active, fresh = message('ord-synthetic-i'), message('ord-synthetic-j', minutes=2)
    started(stand, active)
    for word in ('delivery hold', 'reserved', 'successor handoff'):
        now = post.now()
        visited(stand, **{active.id: (word, active.at, now), fresh.id: (word, fresh.at, now)})
    waits = delivery_wait.load(tmp_path, 'worker')
    assert waits[active.id][0] == 'activity unknown' and waits[fresh.id][0] == 'delivery hold'
    assert events(stand) == ['delivery-wait', 'delivery-wait'], 'no end, one start each'


@pytest.mark.parametrize('word', ['read or reported on', 'settled'])
def test_a_read_or_report_receipt_or_settled_notice_from_the_same_read_ends_the_wait(tmp_path, word):
    stand, item = Stand(tmp_path), message('ord-synthetic-k')
    started(stand, item)
    visited(stand, **{item.id: (word, item.at, post.now())})
    assert (stand.rows[-1]['event'], stand.rows[-1]['outcome']) == ('delivery-wait-end', word)


def test_an_end_word_for_a_message_with_no_active_wait_writes_nothing(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-l')
    delivery_wait.note_end(stand, 'worker', item, 'replied')
    delivery_wait.note_attempt(stand, 'worker', message('ord-synthetic-m'), 'delivered')
    delivery_wait.flush(stand)
    assert stand.rows == [] and not delivery_wait.path(tmp_path, 'worker').exists()


def test_an_unknown_word_is_never_noted(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-n')
    delivery_wait.note(stand, 'worker', item, 'some synthetic free text')
    delivery_wait.note(stand, 'worker', item, ['not', 'a', 'word'])
    delivery_wait.note_end(stand, 'worker', item, 'some synthetic free text')
    delivery_wait.flush(stand)
    assert stand.rows == []


def test_notes_left_by_a_pass_that_failed_are_dropped_when_the_next_begins(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-o')
    delivery_wait.note(stand, 'worker', item, 'working')  # a pass that never reached its flush
    delivery_wait.start_pass(stand)
    delivery_wait.flush(stand)
    assert stand.rows == [] and not delivery_wait.path(tmp_path, 'worker').exists()


def test_the_bound_never_drops_an_active_wait_and_says_so_once(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery_wait, 'BOUND', 2)
    stand = Stand(tmp_path)
    started(stand, message('ord-synthetic-p'), message('ord-synthetic-q'))
    started(stand, message('ord-synthetic-r'))
    started(stand, message('ord-synthetic-s'))
    assert set(delivery_wait.load(tmp_path, 'worker')) == {'ord-synthetic-p', 'ord-synthetic-q'}
    assert events(stand) == ['delivery-wait', 'delivery-wait', 'delivery-wait-bound']
    assert stand.rows[-1]['active'] == 2


def test_a_seat_with_no_open_entry_and_nothing_deferred_is_never_touched(tmp_path, monkeypatch):
    touched = []
    for name in ('load', 'save'):
        real = getattr(delivery_wait, name)
        monkeypatch.setattr(delivery_wait, name,
                            lambda *a, _real=real, _name=name, **k: (touched.append((_name, a[1])), _real(*a, **k))[1])
    stand = Stand(tmp_path)
    item = message('ord-synthetic-t')
    delivery_wait.note(stand, 'worker', item, 'working')
    delivery_wait.visit(stand, 'idle-seat', delivery_wait.observe(stand, 'idle-seat'), {}, True)
    delivery_wait.flush(stand)
    assert [seat for _, seat in touched] == ['worker', 'worker'], 'the idle seat: no read, no write'
    touched.clear()
    delivery_wait.note_attempt(stand, 'worker', item, 'delivered')
    delivery_wait.flush(stand)
    assert not delivery_wait.path(tmp_path, 'worker').exists(), 'its last entry closed: removed'
    touched.clear()
    for _ in range(2):  # later passes: the seat has nothing open and nothing deferred
        delivery_wait.visit(stand, 'worker', delivery_wait.observe(stand, 'worker'), {item.id: 'delivered'}, True)
        delivery_wait.flush(stand)
    assert touched == []


def test_after_a_restart_only_a_journal_with_open_entries_is_read_once(tmp_path, monkeypatch):
    first = Stand(tmp_path)
    item = message('ord-synthetic-u')
    started(first, item)
    listed, read = [], []
    real_listdir, real_load = delivery_wait.os.listdir, delivery_wait.load
    monkeypatch.setattr(delivery_wait.os, 'listdir', lambda p: (listed.append(p), real_listdir(p))[1])
    monkeypatch.setattr(delivery_wait, 'load', lambda r, s: (read.append(s), real_load(r, s))[1])
    restarted = Stand(tmp_path)
    for _ in range(3):
        delivery_wait.visit(restarted, 'idle-seat', delivery_wait.observe(restarted, 'idle-seat'), {}, True)
        delivery_wait.visit(restarted, 'worker', delivery_wait.observe(restarted, 'worker'), {}, True)
        delivery_wait.flush(restarted)
    assert len(listed) == 1 and read == ['worker'], 'one listing per run; only the journal with open entries'
    delivery_wait.note(restarted, 'worker', item, 'working')
    delivery_wait.flush(restarted)
    assert restarted.rows == [], 'the restart repeats no first line'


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
    with pytest.raises(ValueError):
        delivery_wait.load(tmp_path, 'worker')
    stand = Stand(tmp_path)
    for _ in range(2):
        delivery_wait.note(stand, 'worker', message('ord-synthetic-v'), 'working')
        delivery_wait.flush(stand)
    assert stand.rows == [dict(event='delivery-wait-journal', seat='worker', state='unreadable')]
    assert path.read_text() == text


@pytest.mark.parametrize('waits', [
    {'ord-synthetic-w': ['working', '2031-01-01T00:00:00']},
    {'ord-synthetic-w': ['some free text', '2031-01-01T00:00:00+00:00']},
    {'': ['working', '2031-01-01T00:00:00+00:00']},
    {'ord-synthetic-w': ['working']},
], ids=['naive-time', 'free-reason', 'empty-key', 'short-entry'])
def test_save_refuses_whatever_the_next_read_would_refuse(tmp_path, waits):
    with pytest.raises(ValueError):
        delivery_wait.save(tmp_path, 'worker', waits)
    assert not delivery_wait.path(tmp_path, 'worker').exists()
    good = {'ord-synthetic-w': ['working', '2031-01-01T00:00:00+00:00']}
    delivery_wait.save(tmp_path, 'worker', good)
    assert delivery_wait.load(tmp_path, 'worker') == good
    delivery_wait.save(tmp_path, 'worker', {})
    assert not delivery_wait.path(tmp_path, 'worker').exists(), 'an empty journal is removed'


def test_a_failed_journal_write_logs_no_line_and_names_no_exception(tmp_path, monkeypatch):
    stand, item = Stand(tmp_path), message('ord-synthetic-x')

    def broken(*args, **kwargs):
        raise OSError('synthetic write failure')
    monkeypatch.setattr(delivery_wait, 'save', broken)
    started(stand, item)
    assert stand.rows == [dict(event='delivery-wait-error', seat='worker', step='settle')]
    assert not delivery_wait.path(tmp_path, 'worker').exists()


def test_a_failed_log_after_the_journal_raises_nothing_and_loses_only_those_lines(tmp_path):
    item = message('ord-synthetic-y')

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
    delivery_wait.note(bare, 'worker', message('ord-synthetic-z'), 'working')
    delivery_wait.flush(bare)
    assert delivery_wait.observe(bare, 'worker') == {}


# -- every path, every visit: the first wait and the first proved end, each on its own ----------------------------

def counting(monkeypatch, *names):
    """Each call of delivery_wait's NAMES, with its seat, in order."""
    calls = []
    for name in names:
        real = getattr(delivery_wait, name)
        monkeypatch.setattr(delivery_wait, name,
                            lambda *a, _real=real, _name=name, **k: (calls.append((_name, a[1])), _real(*a, **k))[1])
    return calls


def fixed_clock(monkeypatch):
    moment = post.now()
    monkeypatch.setattr(post, 'now', lambda: moment)
    return moment


def test_a_first_wait_set_aside_by_the_read_stands_over_a_later_door_even_at_the_same_moment(tmp_path, monkeypatch):
    moment = fixed_clock(monkeypatch)
    stand, item = Stand(tmp_path), message('ord-synthetic-ab')
    aside = delivery_wait.observe(stand, 'worker')
    aside.update({item.id: ('delivery hold', item.at, moment)})  # the read, first
    delivery_wait.note(stand, 'worker', item, 'activity unknown')  # a later door, the same moment
    delivery_wait.visit(stand, 'worker', aside, {}, True)
    delivery_wait.flush(stand)
    assert [(row['event'], row['reason']) for row in stand.rows] == [('delivery-wait', 'delivery hold')]


@pytest.mark.parametrize('word', ['read or reported on', 'settled'])
@pytest.mark.parametrize('clock', ['moving', 'same moment'])
def test_a_wait_noted_this_pass_is_watched_on_a_revisit_and_its_end_is_kept(tmp_path, monkeypatch, word, clock):
    if clock == 'same moment':
        fixed_clock(monkeypatch)
    stand, item = Stand(tmp_path), message('ord-synthetic-ac')
    saves = counting(monkeypatch, 'save')
    first = delivery_wait.observe(stand, 'worker')
    delivery_wait.note(stand, 'worker', item, 'working')  # the first visit's door
    delivery_wait.visit(stand, 'worker', first, {}, True)
    second = delivery_wait.observe(stand, 'worker')  # a drain revisits the seat in the same pass
    assert item.id in second.watched, 'a wait noted this pass is watched on the next visit'
    second.update({item.id: (word, item.at, post.now())})
    delivery_wait.visit(stand, 'worker', second, {}, True)
    delivery_wait.flush(stand)
    assert [(row['event'], row.get('reason') or row.get('outcome')) for row in stand.rows] == [
        ('delivery-wait', 'working'), ('delivery-wait-end', word)]
    assert saves == [], 'nothing left open, nothing changed: no write'


def test_a_wait_in_a_first_read_never_hides_an_end_in_a_second_for_an_active_entry(tmp_path):
    stand, item = Stand(tmp_path), message('ord-synthetic-ad')
    started(stand, item)
    first = delivery_wait.observe(stand, 'worker')
    first.update({item.id: ('delivery hold', item.at, post.now())})
    delivery_wait.visit(stand, 'worker', first, {}, True)
    second = delivery_wait.observe(stand, 'worker')
    second.update({item.id: ('settled', item.at, post.now())})
    delivery_wait.visit(stand, 'worker', second, {}, True)
    delivery_wait.flush(stand)
    assert (stand.rows[-1]['event'], stand.rows[-1]['outcome']) == ('delivery-wait-end', 'settled')


def test_a_wait_and_its_end_in_one_pass_never_rewrite_an_unrelated_open_journal(tmp_path, monkeypatch):
    stand, other, item = Stand(tmp_path), message('ord-synthetic-ae'), message('ord-synthetic-af')
    started(stand, other)  # an unrelated open entry
    before = delivery_wait.path(tmp_path, 'worker').read_bytes()
    saves = counting(monkeypatch, 'save')
    delivery_wait.note(stand, 'worker', item, 'working')
    delivery_wait.note_attempt(stand, 'worker', item, 'delivered')
    delivery_wait.flush(stand)
    assert saves == [] and delivery_wait.path(tmp_path, 'worker').read_bytes() == before
    assert [row['event'] for row in stand.rows][-2:] == ['delivery-wait', 'delivery-wait-end']


def test_the_first_flush_after_a_restart_settles_with_the_read_it_found_the_journal_by(tmp_path, monkeypatch):
    item = message('ord-synthetic-ag')
    started(Stand(tmp_path), item)
    loads = counting(monkeypatch, 'load')
    restarted = Stand(tmp_path)
    delivery_wait.note_attempt(restarted, 'worker', item, 'delivered')
    delivery_wait.flush(restarted)
    assert loads == [('load', 'worker')], 'one read: the discovery read, reused to settle'
    assert (restarted.rows[-1]['event'], restarted.rows[-1]['outcome']) == ('delivery-wait-end', 'delivered')
    assert not delivery_wait.path(tmp_path, 'worker').exists()


def test_the_walk_bounds_its_record_and_never_loses_an_end_of_an_active_or_retained_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery_wait, 'BOUND', 2)
    stand = Stand(tmp_path)
    active = message('ord-synthetic-ah')
    started(stand, active)  # one active entry
    stand.rows.clear()
    kept, also, dropped = message('ord-synthetic-ai'), message('ord-synthetic-aj'), message('ord-synthetic-ak')
    for item in (kept, also, dropped):  # three new waits in one pass: two places
        delivery_wait.note(stand, 'worker', item, 'working')
    for n in range(3):  # ends of messages neither active nor retained: two places
        delivery_wait.note_end(stand, 'worker', message(f'ord-synthetic-unknown-{n}'), 'replied')
    delivery_wait.note_attempt(stand, 'worker', active, 'delivered')  # an active wait's end, with every place taken
    record = stand.__dict__['delivery_wait_pass']['worker']
    assert len(record['obs']) == 5 and record['overflow'] == 2, 'stored within the bounds, the rest counted'
    delivery_wait.flush(stand)
    assert [(row['event'], row.get('reason') or row.get('outcome') or row.get('dropped')) for row in stand.rows] == [
        ('delivery-wait', 'working'), ('delivery-wait', 'working'), ('delivery-wait-end', 'delivered'),
        ('delivery-wait-bound', 2)]
    assert set(delivery_wait.load(tmp_path, 'worker')) == {kept.id, also.id}
    stand.rows.clear()
    delivery_wait.note_attempt(stand, 'worker', kept, 'delivered')  # a later end for a retained wait
    delivery_wait.flush(stand)
    assert [(row['event'], row['outcome']) for row in stand.rows] == [('delivery-wait-end', 'delivered')]



# -- a closing report, from the waiting read's own complete reading ----------------------------------------------

def handoff(store, body='Synthetic notes for the next conversation'):
    from dataclasses import replace
    filed = replace(store.prepare('order', 'worker', 'worker', body), speed=post.HANDOFF_SPEED)
    store.write(filed)
    return filed


def report_on(store, order, sender='worker', kind='report'):
    return store.new(kind, sender, 'ship', 'Synthetic closing words', re=order.id)


def test_the_waiting_read_hands_its_reply_reading_first_and_a_closed_handoff_is_no_wait(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    closed, still = handoff(store, 'closed'), handoff(store, 'open')
    report_on(store, closed)
    plain = attempts.undelivered(store, 'worker')
    stand = Stand(runtime)
    aside = delivery_wait.observe(stand, 'worker')
    with post.delivery_aside('worker', aside):
        assert attempts.undelivered(store, 'worker') == plain, 'the list is unchanged'
    record = stand.__dict__['delivery_wait_pass']['worker']
    assert len(record['closure']) == 1 and record['closure'][0].closes(closed.id)
    assert set(record['obs']) == {still.id} and record['waits'] == 1, 'the closed handoff takes no place'
    assert record['closure'][0].order < record['obs'][still.id]['wait'][3], 'the reading comes before what it sets aside'
    delivery_wait.flush(stand)
    assert [(row['event'], row['reason']) for row in stand.rows] == [('delivery-wait', 'successor handoff')]
    assert set(delivery_wait.load(runtime, 'worker')) == {still.id}


def test_an_incomplete_reading_hands_nothing_and_a_failing_hand_never_reaches_the_read(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    closed = handoff(store)
    report_on(store, closed)
    plain = [m.id for m in attempts.undelivered(store, 'worker')]
    stand = Stand(runtime)
    with monkeypatch.context() as patch:
        patch.setattr(post.Store, 'reply_inventory_complete', lambda self: False)
        with post.delivery_aside('worker', delivery_wait.observe(stand, 'worker')):
            assert [m.id for m in attempts.undelivered(store, 'worker')] == plain
    record = stand.__dict__['delivery_wait_pass']['worker']
    assert record['closure'] == [] and set(record['obs']) == {closed.id}, 'no closure: the handoff is a wait'

    class Broken(delivery_wait.Aside):
        def closure(self, *args, **kwargs):
            raise RuntimeError('synthetic closure failure')
    with post.delivery_aside('worker', Broken(service=Stand(runtime), seat='worker')):
        assert [m.id for m in attempts.undelivered(store, 'worker')] == plain


def order(identifier, to='worker', kind='order'):
    return post.Message(identifier, kind, 'desk', to, post.now() - timedelta(minutes=5), 'synthetic body')


def reply(identifier, re, sender='worker', kind='report'):
    return post.Message(identifier, kind, sender, 'ship', post.now(), 'synthetic words', re=re)


@pytest.mark.parametrize('case, closes', [
    ('the addressee reports', True),
    ('another seat reports', False),
    ('the addressee acknowledges', False),
    ('the addressee answers', False),
    ('a question, reported on', False),
    ('not in the reading', False),
    ('no reply', False),
])
def test_only_the_addressee_s_report_on_its_own_order_in_the_reading_closes_it(case, closes):
    target = order('ord-synthetic-ca', kind='question' if case.startswith('a question') else 'order')
    replies = {target.id: [{
        'another seat reports': reply('rep-synthetic-1', target.id, sender='writer'),
        'the addressee acknowledges': reply('ack-synthetic-1', target.id, kind='ack'),
        'the addressee answers': reply('ans-synthetic-1', target.id, kind='answer'),
    }.get(case, reply('rep-synthetic-1', target.id))]} if case != 'no reply' else {}
    messages = [] if case == 'not in the reading' else [target]
    found = delivery_wait.Closure('worker', messages, replies, post.now(), 1)
    assert found.closes(target.id) is closes
    assert delivery_wait.Closure('worker', [target], {target.id: object()}, post.now(), 2).closes(target.id) is False


def test_a_pass_keeps_its_first_and_latest_reading_and_a_wait_seen_open_then_closed_logs_both(tmp_path):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    item = handoff(store)
    stand = Stand(runtime)
    for visit in range(3):  # the walk's visit and two drains of the same seat, in one pass
        if visit == 1:
            report_on(store, item)
        with post.delivery_aside('worker', delivery_wait.observe(stand, 'worker')):
            attempts.undelivered(store, 'worker')
    kept = stand.__dict__['delivery_wait_pass']['worker']['closure']
    assert len(kept) == 2 and not kept[0].closes(item.id) and kept[1].closes(item.id)
    delivery_wait.flush(stand)
    assert [(row['event'], row.get('reason') or row.get('outcome')) for row in stand.rows] == [
        ('delivery-wait', 'successor handoff'), ('delivery-wait-end', 'closed by its report')]
    assert not delivery_wait.path(runtime, 'worker').exists(), 'a wait and its end in one pass: no entry'


def test_a_failing_closure_match_at_the_flush_is_said_once_and_keeps_the_journal(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    item = handoff(store)
    first = Stand(runtime)
    with post.delivery_aside('worker', delivery_wait.observe(first, 'worker')):
        attempts.undelivered(store, 'worker')
    delivery_wait.flush(first)
    report_on(store, item)
    before = delivery_wait.path(runtime, 'worker').read_bytes()

    def broken(*args, **kwargs):
        raise RuntimeError('synthetic match failure')
    monkeypatch.setattr(delivery_wait, '_closed', broken)
    restarted = Stand(runtime)
    for _ in range(2):
        with post.delivery_aside('worker', delivery_wait.observe(restarted, 'worker')):
            attempts.undelivered(store, 'worker')
        delivery_wait.flush(restarted)
    assert [row['event'] for row in restarted.rows] == ['delivery-wait-error']
    assert delivery_wait.path(runtime, 'worker').read_bytes() == before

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
    item = message('ord-synthetic-aa')
    delivery_wait.note(svc, 'worker', item, 'working')
    delivery_wait.flush(svc)  # a real first wait, through the service's own log
    delivery_wait.note_end(svc, 'worker', item, 'replied')
    delivery_wait.flush(svc)
    rows = [json.loads(line) for line in svc.log_path.read_text().splitlines()]
    assert [row['event'] for row in rows][-2:] == ['delivery-wait', 'delivery-wait-end']
    assert svc.pass_had_work is before
    svc.log('delivery', seat='worker')
    assert svc.pass_had_work is True, 'any other line still marks the pass'
