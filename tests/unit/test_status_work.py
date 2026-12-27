"""One status reading's counted work (status_work): a fixed vector of whole numbers, bounded, validated once and
charged once; record reads counted as the service's own memo sees them, through the real reading_scope.read.
Synthetic records and fingerprints only; no seat, path or content is counted."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import status_work, watch
from quarterdeck.harness import reading_scope

OLD = 1_000_000_000_000_000_000  # nanoseconds: a record far older than reading_scope's timestamp tick


def fingerprint(changed=0, young=False):
    """reading_scope's fingerprint shape: (present, inode, size, mtime_ns, device, ctime_ns) for the record and its
    write-ahead log. A young record is written now, too recent to keep."""
    import time
    at = time.time_ns() if young else OLD
    return ((True, 7, 100 + changed, at, 1, at), (False, 0, 0, 0, 0, 0))


class Owner:
    """A reader's identity for reading_scope.read, with a fingerprint the test sets."""

    def __init__(self):
        self.current = fingerprint()

    def reading_fingerprint(self, record):
        return self.current


def read(owner, record):
    return reading_scope.read(owner, record, lambda: (SimpleNamespace(record=str(record)), []))


def test_a_vector_has_every_field_and_is_complete_when_its_loads_add_up():
    with status_work.job() as work:
        status_work.add('prepares')
        status_work.add('record_requests', 3)
        status_work.add('memo_hits')
        status_work.add('loads_kept')
    packet = work.packet()
    assert set(packet['counts']) == set(status_work.FIELDS) and packet['complete'] is True
    assert packet['counts']['loads_unkept'] == 1 and packet['counts']['prepares'] == 1
    assert status_work.valid(packet) == packet


def test_nothing_is_counted_outside_a_job():
    status_work.add('prepares')
    status_work.memo_popped(('owner', Path('/synthetic')), None)
    assert status_work.current() is None


def test_a_saturated_count_marks_the_vector_incomplete():
    with status_work.job() as work:
        work.add('steps_run', status_work.LIMIT)
        work.add('steps_run', 2)
    packet = work.packet()
    assert packet['counts']['steps_run'] == status_work.LIMIT and packet['complete'] is False


def test_loads_that_do_not_add_up_mark_the_vector_incomplete():
    with status_work.job() as work:
        work.add('memo_hits', 2)
        work.add('record_requests')
    packet = work.packet()
    assert packet['counts']['loads_unkept'] == 0 and packet['complete'] is False


@pytest.mark.parametrize('packet', [
    None, [], {}, dict(counts={}, complete=True),
    dict(counts=dict.fromkeys(status_work.FIELDS, 0), complete=1),
    dict(counts=dict.fromkeys(status_work.FIELDS, 0), complete=True, extra=1),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), other=1), complete=True),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), steps_run=-1), complete=True),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), steps_run=1.5), complete=True),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), steps_run=True), complete=True),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), steps_run=status_work.LIMIT + 1), complete=True),
], ids=lambda packet: 'case')
def test_an_invalid_vector_is_refused(packet):
    assert status_work.valid(packet) is None


def test_charging_adds_and_saturates():
    row = {}
    status_work.charge(row, dict(dict.fromkeys(status_work.FIELDS, 0), prepares=2))
    status_work.charge(row, dict(dict.fromkeys(status_work.FIELDS, 0), prepares=status_work.LIMIT))
    assert row['work']['prepares'] == status_work.LIMIT and row['work']['steps_run'] == 0


def test_the_export_worklists_own_counts_are_charged_as_deltas():
    totals = dict(classification=4, reuse=1)
    exports = SimpleNamespace(counts=lambda: {'total': dict(totals)})
    with status_work.job(exports) as work:
        totals.update(classification=7, reuse=3)
    counts = work.packet()['counts']
    assert (counts['export_classifications'], counts['export_reuses']) == (3, 2)


def test_record_reads_through_the_memo_count_requests_hits_and_kept_and_unkept_loads(tmp_path):
    """reading_scope.read pops once per logical read, puts the same entry back on a hit, and a new one only when it
    keeps the load. The memo counts exactly that, in a status job alone."""
    memo, owner, record = watch.HeldReadings(), Owner(), tmp_path / 'synthetic-record.jsonl'
    with status_work.job() as work, watch.held_readings(memo):
        read(owner, record)                  # first read, an old record: loaded and kept
        read(owner, record)                  # unchanged: a memo hit
        owner.current = fingerprint(changed=1)
        read(owner, record)                  # changed: loaded again and kept
        owner.current = fingerprint(changed=2, young=True)
        read(owner, record)                  # too young to keep: loaded, not kept
    counts = work.packet()['counts']
    assert (counts['record_requests'], counts['memo_hits'], counts['loads_kept'], counts['loads_unkept']) == \
        (4, 1, 2, 1)
    assert work.packet()['complete'] is True


def test_entries_a_collection_did_not_use_are_counted_as_dropped(tmp_path):
    memo, owner = watch.HeldReadings(), Owner()
    with watch.held_readings(memo):
        read(owner, tmp_path / 'synthetic-one.jsonl')
        read(owner, tmp_path / 'synthetic-two.jsonl')
    assert len(memo) == 2, 'kept by the first collection, counted by none'
    with status_work.job() as work, watch.held_readings(memo):
        read(owner, tmp_path / 'synthetic-one.jsonl')
    counts = work.packet()['counts']
    assert counts['memo_dropped'] == 1 and counts['memo_hits'] == 1 and len(memo) == 1


def test_a_read_outside_any_memo_is_not_counted(tmp_path):
    with status_work.job() as work:
        read(Owner(), tmp_path / 'synthetic-record.jsonl')
    assert work.packet()['counts']['record_requests'] == 0, 'no memo: not a covered read'


# -- the summary's own charge (service_timing.Timings.record_work) ---------------------------------------------

from quarterdeck import service_timing  # noqa: E402

RULES = service_timing.StatusCoalescing


def sample(trigger=service_timing.StatusTrigger.PERIODIC, mode=service_timing.StatusMode.FULL, *, state,
           work=None, failed=False, coalescing=frozenset()):
    return service_timing.StatusSample(trigger, mode, failed=failed, work=work, work_state=state,
                                       coalescing=frozenset(coalescing))


def vector(complete=True, **counts):
    return dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), **counts), complete=complete)


def bucket(timings, trigger='periodic_deadline', mode='full', outcome='ok'):
    return timings.status_work[trigger][mode][outcome]


@pytest.mark.parametrize('state', list(service_timing.StatusWork), ids=lambda state: state.value)
def test_the_first_charge_of_an_empty_bucket_counts_its_state(state):
    """Each state on an empty bucket: charged with its vector, absent and invalid apart and never as zero work."""
    timings = service_timing.Timings()
    timings.record_status(sample(state=state, work=vector(prepares=1) if state is service_timing.StatusWork.CHARGED
                                 else None), 1.0, 0.5)
    row = bucket(timings)
    assert row['work_states'] == {state.value: 1}
    assert ('work' in row) is (state is service_timing.StatusWork.CHARGED)
    if 'work' in row:
        assert row['work']['prepares'] == 1 and 'work_partial' not in row


def test_a_charged_state_without_a_valid_vector_is_counted_invalid():
    timings = service_timing.Timings()
    timings.record_status(sample(state=service_timing.StatusWork.CHARGED, work={'counts': {}}), 1.0, 0.5)
    assert bucket(timings) == {'work_states': {'invalid': 1}}


def test_states_accumulate_and_the_summary_resets_them():
    timings = service_timing.Timings()
    for state in (service_timing.StatusWork.CHARGED, service_timing.StatusWork.ABSENT,
                  service_timing.StatusWork.CHARGED):
        timings.record_status(sample(state=state, work=vector(steps_run=2)), 1.0, 0.5)
    assert bucket(timings)['work_states'] == {'charged': 2, 'absent': 1}
    assert bucket(timings)['work']['steps_run'] == 4
    logged = []
    timings.since -= service_timing.INTERVAL
    timings.publish(lambda event, **fields: logged.append(fields))
    assert logged[0]['status_work']['periodic_deadline']['full']['ok']['work_states'] == {'charged': 2, 'absent': 1}
    assert timings.status_work == {}, 'reset with the summary'


def test_a_bucket_that_saturates_or_a_partial_vector_is_marked_partial():
    timings = service_timing.Timings()
    timings.record_status(sample(state=service_timing.StatusWork.CHARGED,
                                 work=vector(steps_run=status_work.LIMIT)), 1.0, 0.5)
    assert 'work_partial' not in bucket(timings)
    timings.record_status(sample(state=service_timing.StatusWork.CHARGED, work=vector(steps_run=1)), 1.0, 0.5)
    assert bucket(timings)['work']['steps_run'] == status_work.LIMIT and bucket(timings)['work_partial'] == 1
    timings.record_status(sample(state=service_timing.StatusWork.CHARGED, work=vector(complete=False)), 1.0, 0.5)
    assert bucket(timings)['work_partial'] == 2


def test_a_supplied_export_worklist_that_cannot_be_measured_makes_the_vector_partial():
    def unreadable():
        raise OSError('synthetic')
    with status_work.job(SimpleNamespace(counts=unreadable)) as work:
        pass
    assert work.packet()['complete'] is False
    with status_work.job(None) as work:
        pass
    assert work.packet()['complete'] is True, 'no worklist supplied: nothing of it is part of the job'


@pytest.mark.parametrize('trigger, mode', [
    (service_timing.StatusTrigger.PERIODIC, service_timing.StatusMode.FULL),
    (service_timing.StatusTrigger.METADATA, service_timing.StatusMode.METADATA),
])
def test_traffic_during_a_full_or_metadata_reading_never_enters_the_post_only_savings(trigger, mode):
    assert service_timing.coalescing_after(sample(trigger, mode, state=service_timing.StatusWork.ABSENT), True) \
        == frozenset()
    timings = service_timing.Timings()
    leaked = sample(trigger, mode, state=service_timing.StatusWork.CHARGED, work=vector(prepares=1),
                    coalescing={RULES.TRAFFIC_DURING, RULES.SAME_PASS})
    timings.record_status(leaked, 1.0, 0.5)
    assert 'coalescing' not in bucket(timings, trigger.value, mode.value)


def test_traffic_during_a_post_only_reading_is_counted_under_its_rule():
    post = sample(service_timing.StatusTrigger.POST, service_timing.StatusMode.POST,
                  state=service_timing.StatusWork.ABSENT, coalescing={RULES.SAME_PASS})
    assert service_timing.coalescing_after(post, True) == {RULES.SAME_PASS, RULES.TRAFFIC_DURING}
    assert service_timing.coalescing_after(post, False) == {RULES.SAME_PASS}


def test_each_savings_bucket_keeps_unknown_work_apart():
    timings = service_timing.Timings()
    post = dict(trigger=service_timing.StatusTrigger.POST, mode=service_timing.StatusMode.POST,
                coalescing={RULES.SAME_PASS})
    timings.record_status(sample(**post, state=service_timing.StatusWork.CHARGED, work=vector(prepares=1)), 1.0, .5)
    timings.record_status(sample(**post, state=service_timing.StatusWork.ABSENT), 2.0, 1.0)
    folded = bucket(timings, 'post_or_accounting_change', 'post')['coalescing']['same_pass']
    assert folded == dict(calls=2, wall=3.0, cpu=1.5, work_states={'charged': 1, 'absent': 1},
                          work=dict(dict.fromkeys(status_work.FIELDS, 0), prepares=1))


@pytest.mark.parametrize('command, count', [
    (dict(mode='post', doors=['synthetic-a', 'synthetic-b']), 2),
    (dict(mode='full', doors=[]), 0),
    (dict(mode='metadata', doors=[]), 0),
], ids=['post', 'full', 'metadata'])
def test_door_seats_are_counted_from_the_request_before_any_fallback(command, count):
    """The reader changes a post request without a kept collection to a full one before it collects: the door
    seats are counted from the request as made, so they survive that fallback."""
    assert status_work.door_seats(command) == count
