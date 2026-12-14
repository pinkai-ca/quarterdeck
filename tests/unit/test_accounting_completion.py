"""The last accepted global accounting pass: recorded at its commit under the epoch it was read for, by the parent
alone, and read back by the office's crew view without a long transaction. Synthetic books and records only; every
time comes from an injected clock."""

import json
import sqlite3
from types import SimpleNamespace

import pytest

from quarterdeck import crew_ledger, ledger as ledgermod
from quarterdeck.accounting_slices import Driver
from quarterdeck.ledger import COMPLETION_ABSENT, COMPLETION_MALFORMED, Ledger
from .test_accounting_slices import finish, world
from .test_accounting_stitched import fresh_start, two_seats

EPOCH = {'synthetic': 'epoch-a'}
LATER = {'synthetic': 'epoch-b'}


class Clock:
    """The parent's wall clock, set by the test: completion_time is sampled just before the commit."""

    def __init__(self, monkeypatch, at='2026-12-14T01:00:00+00:00'):
        self.at = at
        monkeypatch.setattr(ledgermod, 'completion_time', lambda: self.at)


def stored(book):
    return book.db.execute('SELECT completed_at, epoch FROM accounting_completion').fetchall()


def progress(book, epoch, pending):
    with book.db:
        book.db.execute('INSERT OR REPLACE INTO accounting_progress VALUES (1,?,?)', (json.dumps(epoch), pending))


@pytest.fixture
def book(tmp_path):
    opened = Ledger(tmp_path / 'ledger.sqlite')
    yield opened
    opened.close()


# -- the guard: one statement, on the stored progress row -------------------------------------------------------

@pytest.mark.parametrize('pending', [0, '0', 0.0])
def test_an_accepted_pass_is_recorded_only_under_its_settled_epoch(book, pending):
    """INTEGER affinity stores '0' and 0.0 as the integer 0, so each is the settled flag as the writer stores it."""
    progress(book, EPOCH, pending)
    assert book.db.execute('SELECT typeof(pending), pending FROM accounting_progress').fetchone() == ('integer', 0)
    with book.db:
        assert book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00') is True
    assert stored(book) == [('2026-12-14T01:00:00+00:00', json.dumps(EPOCH))]


@pytest.mark.parametrize('epoch, pending, shape', [(LATER, 0, 'integer'), (EPOCH, 1, 'integer'),
                                                   (EPOCH, 'zero', 'text'), (EPOCH, b'\x00', 'blob'),
                                                   (EPOCH, 0.5, 'real')])
def test_a_stale_epoch_a_pending_catch_up_or_a_pending_that_is_not_the_integer_zero_records_nothing(book, epoch,
                                                                                                    pending, shape):
    progress(book, epoch, pending)
    assert book.db.execute('SELECT typeof(pending) FROM accounting_progress').fetchone() == (shape,)
    with book.db:
        assert book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00') is False
    assert stored(book) == []


def test_no_progress_row_and_no_epoch_record_nothing(book):
    with book.db:
        assert book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00') is False
    progress(book, EPOCH, 0)
    with book.db:
        assert book.record_completion(None, '2026-12-14T01:00:00+00:00') is False
    assert stored(book) == []


def test_an_identical_epoch_and_second_change_nothing_and_a_new_second_or_a_clock_set_back_is_recorded(book):
    progress(book, EPOCH, 0)
    with book.db:
        book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
    before = book.db.total_changes
    with book.db:
        assert book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00') is False
    assert book.db.total_changes == before, 'one singleton change per accepted pass, none for the same second'
    with book.db:
        assert book.record_completion(EPOCH, '2026-12-14T01:00:01+00:00') is True
    with book.db:
        assert book.record_completion(EPOCH, '2026-12-14T00:59:00+00:00') is True  # set back: as read, never invented
    assert stored(book) == [('2026-12-14T00:59:00+00:00', json.dumps(EPOCH))]


def test_a_rolled_back_pass_leaves_no_completion(book):
    progress(book, EPOCH, 0)
    with pytest.raises(RuntimeError):
        with book.record_pass() as staged:
            staged.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
            raise RuntimeError('synthetic failure after the write')
    assert stored(book) == []
    with book.record_pass() as staged:
        staged.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
    assert stored(book) == [('2026-12-14T01:00:00+00:00', json.dumps(EPOCH))], 'committed with its pass'


# -- reading it back --------------------------------------------------------------------------------------------

def test_a_book_never_completed_reads_absent_and_another_epochs_completion_is_said_to_be_from_a_different_one(book):
    assert book.last_completion() == ledgermod.Completion(None, COMPLETION_ABSENT, None)
    progress(book, EPOCH, 0)
    with book.db:
        book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
    assert book.last_completion() == ledgermod.Completion('2026-12-14T01:00:00+00:00', None, True)
    book.begin_catchup(LATER)  # a newer epoch's catch-up keeps the previous completion
    with book.db:
        assert book.record_completion(LATER, '2026-12-14T02:00:00+00:00') is False, 'pending: not completed'
    assert book.last_completion() == ledgermod.Completion('2026-12-14T01:00:00+00:00', None, False)


def test_a_missing_or_unusable_progress_row_leaves_the_epoch_unknown(book):
    progress(book, EPOCH, 0)
    with book.db:
        book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
        book.db.execute('DELETE FROM accounting_progress')
    assert book.last_completion() == ledgermod.Completion('2026-12-14T01:00:00+00:00', None, None)
    with book.db:
        book.db.execute('INSERT INTO accounting_progress VALUES (1,?,0)', (12345,))
    assert book.db.execute('SELECT typeof(epoch) FROM accounting_progress').fetchone() == ('text',), \
        'TEXT affinity: a number is stored as text'
    with book.db:
        book.db.execute('UPDATE accounting_progress SET epoch=?', (b'\x01',))
    assert book.last_completion() == ledgermod.Completion('2026-12-14T01:00:00+00:00', None, None)


@pytest.mark.parametrize('value', ['not a time', '2026-12-14T01:00:00', 12345])
def test_a_malformed_value_is_malformed_never_echoed(book, value):
    progress(book, EPOCH, 0)
    with book.db:
        book.db.execute('INSERT INTO accounting_completion VALUES (1,?,?)', (value, json.dumps(EPOCH)))
    assert book.last_completion() == ledgermod.Completion(None, COMPLETION_MALFORMED, None)


def test_an_older_book_without_the_table_reads_absent_and_a_reader_creates_nothing(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE accounting_progress (singleton INTEGER PRIMARY KEY CHECK(singleton=1), '
               'epoch TEXT NOT NULL, pending INTEGER NOT NULL)')
    db.execute('INSERT INTO accounting_progress VALUES (1,?,0)', (json.dumps(EPOCH),))
    db.commit()
    db.close()
    with Ledger.reading(path) as old:
        assert old.last_completion() == ledgermod.Completion(None, COMPLETION_ABSENT, None)
    tables = {row[0] for row in sqlite3.connect(path).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert 'accounting_completion' not in tables


def test_a_reread_value_is_rendered_from_its_parse(book):
    progress(book, EPOCH, 0)
    with book.db:
        book.db.execute('INSERT INTO accounting_completion VALUES (1,?,?)',
                        ('2026-12-14T01:00:00.000+00:00', json.dumps(EPOCH)))
    assert book.last_completion().at == '2026-12-14T01:00:00+00:00'


# -- the driver: accepted global completion only --------------------------------------------------------------

def epoch_world(tmp_path, monkeypatch, **options):
    svc, seat, record, _ = world(tmp_path, monkeypatch, **options)
    svc.accounting_epoch = EPOCH
    svc.ledger.begin_catchup(EPOCH)
    return svc, seat, record


def full_job(driver, svc):
    driver.gate.reject()  # one more full job, as after a rejected one
    finish(driver, svc)
    assert driver.scope is None and not driver.invalid


def statements(db):
    """Every statement the writer's connection runs, to prove an unchanged pass attempts none."""
    seen = []
    db.set_trace_callback(seen.append)
    return seen


def writes(seen):
    return [sql for sql in seen if not sql.lstrip().upper().startswith(('SELECT', 'PRAGMA'))]


def test_a_changed_full_job_records_and_an_unchanged_one_attempts_no_write_in_any_second(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    notices = []
    svc.log = lambda *args, **kwargs: notices.append((args, kwargs))
    driver = Driver()
    try:
        finish(driver, svc)  # reads the record and settles the catch-up: a full pass with changes
        assert driver.scope is None and not svc.ledger.catching_up()
        assert stored(svc.ledger) == [(clock.at, json.dumps(EPOCH))]
        recorded = stored(svc.ledger)
        for second in ('2026-12-14T01:00:07+00:00', '2026-12-14T01:09:00+00:00'):
            clock.at = second
            seen = statements(svc.ledger.db)
            full_job(driver, svc)  # nothing new to read and nothing to settle
            svc.ledger.db.set_trace_callback(None)
            assert writes(seen) == [], 'an unchanged pass attempts no DML and opens no transaction'
            assert stored(svc.ledger) == recorded, 'and records no time, whatever the second'
        ended = [kwargs for args, kwargs in notices if args == ('accounting-job-end',)]
        assert all('completion_recorded' not in item for item in ended), 'no new log field'
    finally:
        driver.close()
        svc.ledger.close()


def test_an_unchanged_full_job_with_no_prior_time_records_none(tmp_path, monkeypatch):
    Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    driver = Driver()
    try:
        finish(driver, svc)
        with svc.ledger.db:
            svc.ledger.db.execute('DELETE FROM accounting_completion')  # a book current, but with no time yet
        seen = statements(svc.ledger.db)
        full_job(driver, svc)
        svc.ledger.db.set_trace_callback(None)
        assert writes(seen) == [] and stored(svc.ledger) == []
    finally:
        driver.close()
        svc.ledger.close()


def test_a_full_job_that_only_settles_a_catch_up_records(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    driver = Driver()
    try:
        finish(driver, svc)
        clock.at = '2026-12-14T03:00:00+00:00'
        svc.accounting_epoch = LATER
        svc.ledger.begin_catchup(LATER)  # a new epoch: nothing new to read, but the catch-up to settle
        full_job(driver, svc)
        assert not svc.ledger.catching_up() and driver.changed is False
        assert stored(svc.ledger) == [(clock.at, json.dumps(LATER))], 'settlement alone records'
    finally:
        driver.close()
        svc.ledger.close()


def test_the_completion_write_is_not_this_jobs_writing(tmp_path, monkeypatch):
    Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    driver = Driver()
    try:
        finish(driver, svc)
        full_job(driver, svc)
        assert driver.changed is False, 'Driver.changed counts the applied plan alone'
    finally:
        driver.close()
        svc.ledger.close()


def test_an_epoch_replaced_while_a_job_is_active_records_nothing_for_it(tmp_path, monkeypatch):
    Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    driver = Driver()
    callbacks = driver.callbacks
    replaced = []

    def replace_before_done(service, deadline):
        if not replaced and any(packet[0] == 'done' for packet, _ in driver.events):
            service.accounting_epoch = LATER
            service.ledger.begin_catchup(LATER)
            replaced.append(True)
        return callbacks(service, deadline)
    monkeypatch.setattr(driver, 'callbacks', replace_before_done)
    try:
        finish(driver, svc)
        assert replaced and stored(svc.ledger) == [], 'the old job relabels no pass under either epoch'
        assert svc.ledger.catching_up(), 'the newer epoch stays pending'
    finally:
        driver.close()
        svc.ledger.close()


def test_a_scoped_job_records_nothing(tmp_path, monkeypatch):
    Clock(monkeypatch)
    svc, seat, record = epoch_world(tmp_path, monkeypatch)
    driver = Driver()
    try:
        finish(driver, svc)
        recorded = stored(svc.ledger)
        record.write_text(record.read_text() + '\n')  # a record change: the next job is scoped to its seat
        finish(driver, svc)
        if driver.scope is not None:
            assert stored(svc.ledger) == recorded, 'a scoped job is no global completion'
    finally:
        driver.close()
        svc.ledger.close()


def test_a_continuation_completes_under_its_full_jobs_epoch_and_not_after_the_epoch_moves(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    svc, changed, other = two_seats(tmp_path, monkeypatch)
    svc.accounting_epoch = EPOCH
    svc.ledger.begin_catchup(EPOCH)
    starts = []

    class Moved(Driver):
        def start(self, service):
            starts.append(self.scope)
            super().start(service)
            if len(starts) == 1:
                fresh_start(changed)  # the changed seat starts fresh while the full job reads it
    driver = Moved()
    try:
        finish(driver, svc)
        assert starts == [None] and driver.retry_seats == {changed.name}
        assert stored(svc.ledger) == [], 'a full job with a moved seat is not yet a completion'
        clock.at = '2026-12-14T01:00:09+00:00'
        finish(driver, svc)
        assert starts == [None, {changed.name}] and driver.full_continuation is None
        assert stored(svc.ledger) == [(clock.at, json.dumps(EPOCH))], 'the emptied continuation, under its epoch'
    finally:
        driver.close()
        svc.ledger.close()


def test_an_epoch_replaced_mid_continuation_records_nothing(tmp_path, monkeypatch):
    Clock(monkeypatch)
    svc, changed, other = two_seats(tmp_path, monkeypatch)
    svc.accounting_epoch = EPOCH
    svc.ledger.begin_catchup(EPOCH)
    starts = []

    class Moved(Driver):
        def start(self, service):
            starts.append(self.scope)
            if len(starts) == 2:  # the service replaces its epoch before the retry
                service.accounting_epoch = LATER
                service.ledger.begin_catchup(LATER)
            super().start(service)
            if len(starts) == 1:
                fresh_start(changed)
    driver = Moved()
    try:
        finish(driver, svc)
        finish(driver, svc)
        assert len(starts) >= 2 and stored(svc.ledger) == []
    finally:
        driver.close()
        svc.ledger.close()


def test_an_error_after_the_commit_keeps_the_accepted_completion(tmp_path, monkeypatch):
    Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    driver = Driver()
    real = driver.gate.finish
    raised = []

    def fail_once(*args, **kwargs):
        if not raised:
            raised.append(True)
            raise OSError('synthetic failure after the commit')
        return real(*args, **kwargs)
    monkeypatch.setattr(driver.gate, 'finish', fail_once)
    try:
        for _ in range(4000):
            driver.step(svc)
            if raised and not driver.active:
                break
        assert raised and stored(svc.ledger), 'accepted at its commit, whatever followed'
        assert svc.ledger.catching_up(), 'the failure path asks for a catch-up again, truthfully'
    finally:
        driver.close()
        svc.ledger.close()


# -- the synchronous full pass -----------------------------------------------------------------------------

def test_the_synchronous_full_pass_records_in_its_one_commit_and_an_unchanged_or_partial_one_does_not(tmp_path,
                                                                                                    monkeypatch):
    clock = Clock(monkeypatch)
    svc, seat, record = epoch_world(tmp_path, monkeypatch)
    svc.account_records(source_records={seat.name: []}, source_screens={})
    assert stored(svc.ledger) == [], 'a pass over named sources is not global'
    seen = statements(svc.ledger.db)
    svc.account_records()  # reads the record and settles the catch-up
    svc.ledger.db.set_trace_callback(None)
    assert stored(svc.ledger) == [(clock.at, json.dumps(EPOCH))]
    assert [sql for sql in seen if sql.strip().upper() == 'COMMIT'] == ['COMMIT'], \
        'no extra commit: the completion joins the pass\'s own transaction'
    clock.at = '2026-12-14T05:00:00+00:00'
    seen = statements(svc.ledger.db)
    svc.account_records()  # unchanged, in a new second
    svc.ledger.db.set_trace_callback(None)
    assert writes(seen) == [] and stored(svc.ledger) == [('2026-12-14T01:00:00+00:00', json.dumps(EPOCH))]
    svc.ledger.close()


# -- the crew view ---------------------------------------------------------------------------------------------

def crew_book(tmp_path, *, at=None, epoch=EPOCH, current=EPOCH):
    path = tmp_path / 'crew' / 'runtime' / 'ledger.sqlite'
    path.parent.mkdir(parents=True)
    with Ledger(path) as book:
        progress(book, current, 0)
        if at is not None:
            with book.db:
                book.db.execute('INSERT INTO accounting_completion VALUES (1,?,?)', (at, json.dumps(epoch)))
    return path.parent.parent


def test_the_view_reads_the_completion_with_its_figures_and_says_what_it_means(tmp_path):
    folder = crew_book(tmp_path, at='2026-12-14T01:00:00+00:00')
    read = crew_ledger._read(folder, 'order', 2.0)
    assert read['available'] and read['completion'].at == '2026-12-14T01:00:00+00:00'
    item = dict(crew='crew', available=True, reason=None, last_accounting=read['completion'].at,
                last_accounting_unavailable=None, last_accounting_current_epoch=True, accounting_pending=False,
                newest_turn_end=None, newest_turn_end_unavailable='no turn has ended', gaps=read['gaps'], rows=[])
    text = '\n'.join(crew_ledger.render(dict(by='order', crews=[item])))
    line = 'Last recorded full pass with changes at 2026-12-14T01:00:00+00:00; an unchanged pass records no time'
    assert line in text, 'Pike\'s wording, exactly'
    different = dict(item, last_accounting_current_epoch=False)
    text = '\n'.join(crew_ledger.render(dict(by='order', crews=[different])))
    assert f"{line}; recorded under a different accounting epoch than the ledger's current one" in text
    assert 'has not completed' not in text, 'an epoch comparison proves nothing of the current epoch'
    unknown = dict(item, last_accounting_current_epoch=None)
    text = '\n'.join(crew_ledger.render(dict(by='order', crews=[unknown])))
    assert line in text and 'different' not in text


@pytest.mark.parametrize('at, words', [(None, crew_ledger.NO_TIME), ('garbled <script>', crew_ledger.BAD_TIME)])
def test_absent_and_malformed_are_told_apart_and_nothing_stored_is_echoed(tmp_path, at, words):
    folder = crew_book(tmp_path, at=at)
    read = crew_ledger._read(folder, 'order', 2.0)
    item = dict(crew='crew', available=True, reason=None, last_accounting=read['completion'].at,
                last_accounting_unavailable=(None if read['completion'].at else crew_ledger.NO_TIME
                                             if read['completion'].reason == COMPLETION_ABSENT else crew_ledger.BAD_TIME),
                last_accounting_current_epoch=None, accounting_pending=False, newest_turn_end=None,
                newest_turn_end_unavailable='no turn has ended', gaps=read['gaps'], rows=[])
    text = '\n'.join(crew_ledger.render(dict(by='order', crews=[item])))
    assert words in text and 'garbled' not in text


def test_a_commit_between_the_reads_is_read_again_and_a_second_one_gives_the_fixed_busy_result(tmp_path, monkeypatch):
    folder = crew_book(tmp_path, at='2026-12-14T01:00:00+00:00')
    path = folder / 'runtime' / 'ledger.sqlite'
    real = crew_ledger._readings
    commits = []

    every = []  # each injected commit writes a value no earlier one wrote

    def commit_during(book, by, times):
        result = real(book, by)
        if len(commits) < times:
            every.append(True)
            other = sqlite3.connect(path)
            other.execute("UPDATE accounting_completion SET completed_at='2026-12-14T01:00:%02d+00:00'" % len(every))
            other.commit()
            other.close()
            commits.append(True)
        return result

    monkeypatch.setattr(crew_ledger, '_readings', lambda book, by: commit_during(book, by, 1))
    read = crew_ledger._read(folder, 'order', 2.0)
    assert read['available'] and read['completion'].at == '2026-12-14T01:00:01+00:00', 'paired after the commit'
    commits.clear()
    monkeypatch.setattr(crew_ledger, '_readings', lambda book, by: commit_during(book, by, 2))
    read = crew_ledger._read(folder, 'order', 2.0)
    assert read == dict(available=False, reason=crew_ledger.CHANGED)


def test_a_commit_outside_the_reads_pairs_nothing_falsely(tmp_path):
    folder = crew_book(tmp_path, at='2026-12-14T01:00:00+00:00')
    path = folder / 'runtime' / 'ledger.sqlite'
    other = sqlite3.connect(path)
    other.execute("UPDATE accounting_completion SET completed_at='2026-12-14T01:05:00+00:00'")
    other.commit()
    other.close()
    read = crew_ledger._read(folder, 'order', 2.0)
    assert read['available'] and read['completion'].at == '2026-12-14T01:05:00+00:00'


# -- one epoch through a continuation ----------------------------------------------------------------------

def test_a_retry_sent_under_another_epoch_records_nothing_even_when_the_service_returns_to_the_first(tmp_path,
                                                                                                    monkeypatch):
    Clock(monkeypatch)
    svc, changed, other = two_seats(tmp_path, monkeypatch)
    svc.accounting_epoch = EPOCH
    svc.ledger.begin_catchup(EPOCH)
    starts = []

    class Mixed(Driver):
        def start(self, service):
            starts.append(self.scope)
            if len(starts) == 2:
                service.accounting_epoch = LATER  # the retry is sent under another epoch
            super().start(service)
            if len(starts) == 1:
                fresh_start(changed)
    driver = Mixed()
    callbacks = driver.callbacks
    returned = []

    def back_to_the_first(service, deadline):
        if len(starts) == 2 and not returned and any(packet[0] == 'done' for packet, _ in driver.events):
            service.accounting_epoch = EPOCH  # and the service is back on the full job's epoch at the final validation
            returned.append(True)
        return callbacks(service, deadline)
    monkeypatch.setattr(driver, 'callbacks', back_to_the_first)
    try:
        finish(driver, svc)
        finish(driver, svc)
        assert starts == [None, {changed.name}] and returned and driver.full_continuation is None
        assert stored(svc.ledger) == [], 'a mixed pass is never stamped'
        assert not svc.ledger.catching_up(), 'the accepted accounting itself is unchanged: the catch-up settled'
    finally:
        driver.close()
        svc.ledger.close()


def test_a_reset_retry_under_one_epoch_still_records_when_the_continuation_empties(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    svc, changed, other = two_seats(tmp_path, monkeypatch)
    svc.accounting_epoch = EPOCH
    svc.ledger.begin_catchup(EPOCH)
    starts = []

    class Moved(Driver):
        def start(self, service):
            starts.append(self.scope)
            super().start(service)
            if len(starts) in (1, 2):
                fresh_start(changed)  # moved during the full job, and again during its first retry
    driver = Moved()
    try:
        finish(driver, svc)
        finish(driver, svc)
        assert stored(svc.ledger) == [], 'a reset retry is no completion'
        clock.at = '2026-12-14T01:00:11+00:00'
        finish(driver, svc)
        assert driver.full_continuation is None
        assert stored(svc.ledger) == [(clock.at, json.dumps(EPOCH))]
    finally:
        driver.close()
        svc.ledger.close()


# -- what another connection sees: status effects ------------------------------------------------------------

def watcher(path):
    other = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    return other, (lambda: other.execute('PRAGMA data_version').fetchone()[0])


def test_another_connection_sees_a_changed_completion_and_not_an_identical_one(book):
    progress(book, EPOCH, 0)
    other, version = watcher(book.path)
    try:
        before = version()
        with book.db:
            book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
        changed = version()
        assert changed != before, 'a changed completion is a commit other readers see'
        with book.db:
            book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
        assert version() == changed, 'an identical epoch and second commit nothing a reader sees'
    finally:
        other.close()


def test_repeated_unchanged_full_jobs_move_no_other_reader_in_any_second(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    driver = Driver()
    other, version = watcher(svc.ledger.path)
    try:
        finish(driver, svc)
        first = version()
        for second in ('2026-12-14T01:00:00+00:00', '2026-12-14T01:00:05+00:00', '2026-12-14T02:00:00+00:00'):
            clock.at = second
            full_job(driver, svc)
            assert version() == first, 'an unchanged full job invalidates no reader cache, whatever the second'
    finally:
        other.close()
        driver.close()
        svc.ledger.close()


def certificate_decisions(tmp_path, monkeypatch, recording):
    """One world: a changed full job, then one more until the inputs settle; the gate's reuse decision after each."""
    from quarterdeck import accounting_gate
    tmp_path.mkdir(parents=True, exist_ok=True)
    Clock(monkeypatch)
    svc, seat, _ = epoch_world(tmp_path, monkeypatch)
    # What certification needs, as test_accounting_full_continuation.ready() gives it: the declaration, the seat's
    # resolved settings, and a gate clock past every input's young window.
    svc.ship.file.write_text('[ship]\nname="ordinary"\ncode="checkout"\n')
    seat.spec = SimpleNamespace(model='ordinary-model')
    seat.pool = SimpleNamespace(name='ordinary-pool')
    monkeypatch.setattr(accounting_gate.time, 'time_ns', lambda: 9_000_000_000_000_000_000)
    if not recording:
        monkeypatch.setattr(Ledger, 'record_completion', lambda self, epoch, at=None: False)
    driver = Driver()
    decisions, jobs = [], []
    try:
        for _ in range(3):
            finish(driver, svc)
            jobs.append(driver.job)
            decisions.append(driver.gate.allowed(svc))
            if decisions[-1] is False:
                break
            driver.gate.reject()
        return decisions, jobs, stored(svc.ledger)
    finally:
        driver.close()
        svc.ledger.close()


def test_recording_a_completion_changes_no_certificate_decision_and_starts_no_job(tmp_path, monkeypatch):
    with monkeypatch.context() as patch:  # the control's own patches end with it
        control, control_jobs, nothing = certificate_decisions(tmp_path / 'control', patch, recording=False)
    assert control[-1] is False, 'the positive control: reuse is actually reached once the inputs settle'
    assert len(control) <= 3
    assert nothing == []
    with monkeypatch.context() as patch:
        recorded, recorded_jobs, rows = certificate_decisions(tmp_path / 'recording', patch, recording=True)
    assert recorded == control and recorded_jobs == control_jobs, 'the same decisions, and no extra job'
    assert rows, 'and the completion was recorded'



# -- an unknown epoch on either side ------------------------------------------------------------------------

def test_a_catch_up_begun_with_no_epoch_after_a_completion_leaves_the_comparison_unknown(book):
    """Incomplete reader keys: the service begins a catch-up with no epoch, stored as the text 'null'. The completion
    stays visible, its epoch's comparison is unknown, and pending is read on its own."""
    progress(book, EPOCH, 0)
    with book.db:
        book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
    book.begin_catchup(None)
    assert book.db.execute('SELECT epoch, pending FROM accounting_progress').fetchone() == ('null', 1)
    assert book.last_completion() == ledgermod.Completion('2026-12-14T01:00:00+00:00', None, None)
    assert book.catching_up() is True
    with book.db:
        assert book.record_completion(None, '2026-12-14T02:00:00+00:00') is False, 'no epoch: nothing recorded'


@pytest.mark.parametrize('progress_epoch, completion_epoch', [
    ('not json', json.dumps(EPOCH)),     # a progress epoch that is not JSON
    ('null', 'null'),                    # both unknown: never a known match
    (json.dumps(EPOCH), 'null'),         # the completion's own epoch unknown
    (json.dumps(EPOCH), b'\x02'),        # the completion's own epoch not text
])
def test_either_epoch_unusable_gives_an_unknown_comparison_and_keeps_the_time(book, progress_epoch, completion_epoch):
    with book.db:
        book.db.execute('INSERT OR REPLACE INTO accounting_progress VALUES (1,?,0)', (progress_epoch,))
        book.db.execute('INSERT INTO accounting_completion VALUES (1,?,?)',
                        ('2026-12-14T01:00:00+00:00', completion_epoch))
    assert book.last_completion() == ledgermod.Completion('2026-12-14T01:00:00+00:00', None, None)


def test_two_usable_epochs_compare_by_their_exact_stored_text(book):
    with book.db:
        book.db.execute('INSERT OR REPLACE INTO accounting_progress VALUES (1,?,0)', ('{"synthetic": "epoch-a"}',))
        book.db.execute('INSERT INTO accounting_completion VALUES (1,?,?)',
                        ('2026-12-14T01:00:00+00:00', '{"synthetic":"epoch-a"}'))
    assert book.last_completion().current is False, 'the same value written differently is not the stored epoch'
    with book.db:
        book.db.execute('UPDATE accounting_completion SET epoch=?', ('{"synthetic": "epoch-a"}',))
    assert book.last_completion().current is True


# -- doctor, in the view's own words ---------------------------------------------------------------------

def test_doctor_names_the_last_recorded_full_pass_with_changes_in_the_same_words(tmp_path):
    from quarterdeck import doctor
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    check = doctor.accounting_completion_check(runtime)
    assert (check.name, check.passed, check.detail) == ('accounting completion', True,
                                                       'no ledger yet: an unchanged pass records no time')
    with Ledger(runtime / 'ledger.sqlite') as book:
        progress(book, EPOCH, 0)
    assert doctor.accounting_completion_check(runtime).detail == ledgermod.COMPLETION_NONE
    with Ledger(runtime / 'ledger.sqlite') as book:
        with book.db:
            book.record_completion(EPOCH, '2026-12-14T01:00:00+00:00')
    check = doctor.accounting_completion_check(runtime)
    assert check.passed is True and check.detail == (
        'Last recorded full pass with changes at 2026-12-14T01:00:00+00:00; an unchanged pass records no time')
    with Ledger(runtime / 'ledger.sqlite') as book:
        book.begin_catchup(LATER)
    assert doctor.accounting_completion_check(runtime).detail.endswith(
        "; recorded under a different accounting epoch than the ledger's current one")
    with Ledger(runtime / 'ledger.sqlite') as book:
        with book.db:
            book.db.execute("UPDATE accounting_completion SET completed_at='garbled'")
    check = doctor.accounting_completion_check(runtime)
    assert check.passed is True and check.detail == ledgermod.COMPLETION_BAD and 'garbled' not in check.detail


# -- screen observations: the synchronous pass and the driver agree ---------------------------------------------

def screen_changes(monkeypatch, svc):
    """A generated screen observation: once armed, the next observe_screen call writes one synthetic row, as a newly
    read wall would; unarmed, it writes nothing."""
    from quarterdeck import quota
    with svc.ledger.db:
        svc.ledger.db.execute('CREATE TABLE IF NOT EXISTS synthetic_screen (n TEXT)')
    armed = [None]

    def observe(book, seat, screen, launch, commit=False):
        if armed[0] is not None:
            book.db.execute('INSERT INTO synthetic_screen VALUES (?)', (armed[0],))
            armed[0] = None
    monkeypatch.setattr(quota, 'observe_screen', observe)
    return armed


def test_a_screen_only_change_records_in_the_synchronous_pass(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    armed = screen_changes(monkeypatch, svc)
    svc.account_records()
    assert stored(svc.ledger) == [(clock.at, json.dumps(EPOCH))]
    clock.at, armed[0] = '2026-12-14T06:00:00+00:00', 'wall'
    svc.account_records()  # settled and otherwise unchanged: the screen observation alone changes the ledger
    assert stored(svc.ledger) == [('2026-12-14T06:00:00+00:00', json.dumps(EPOCH))]
    clock.at = '2026-12-14T07:00:00+00:00'
    seen = statements(svc.ledger.db)
    svc.account_records()
    svc.ledger.db.set_trace_callback(None)
    assert writes(seen) == [] and stored(svc.ledger) == [('2026-12-14T06:00:00+00:00', json.dumps(EPOCH))]
    svc.ledger.close()


def test_a_screen_only_change_records_on_the_driver_as_in_the_synchronous_pass(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    svc, _, _ = epoch_world(tmp_path, monkeypatch)
    armed = screen_changes(monkeypatch, svc)
    driver = Driver()
    try:
        finish(driver, svc)
        assert stored(svc.ledger) == [(clock.at, json.dumps(EPOCH))]
        clock.at, armed[0] = '2026-12-14T06:00:00+00:00', 'wall'
        full_job(driver, svc)  # the observation committed before the job's start, outside Driver.changed
        assert driver.changed is False, 'Driver.changed keeps its meaning'
        assert stored(svc.ledger) == [('2026-12-14T06:00:00+00:00', json.dumps(EPOCH))], 'parity with the pass'
        clock.at = '2026-12-14T07:00:00+00:00'
        full_job(driver, svc)  # nothing observed now: the earlier generation's change does not carry
        assert stored(svc.ledger) == [('2026-12-14T06:00:00+00:00', json.dumps(EPOCH))]
    finally:
        driver.close()
        svc.ledger.close()


def test_a_screen_change_before_a_scoped_job_records_nothing(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    svc, seat, record = epoch_world(tmp_path, monkeypatch)
    armed = screen_changes(monkeypatch, svc)
    driver = Driver()
    try:
        finish(driver, svc)
        recorded = stored(svc.ledger)
        clock.at, armed[0] = '2026-12-14T06:00:00+00:00', 'wall'
        record.write_text(record.read_text() + '\n')  # a record change: the next job is scoped to its seat
        finish(driver, svc)
        if driver.scope is not None:
            assert stored(svc.ledger) == recorded, 'a scoped job outside a continuation is no completion'
    finally:
        driver.close()
        svc.ledger.close()


# -- a retry that fails ------------------------------------------------------------------------------------

def run_until_idle(driver, svc, limit=4000):
    """Steps until the driver is idle, without finish()'s assertion that no failure was reported."""
    import time
    for _ in range(limit):
        driver.step(svc)
        if not driver.active:
            return
        time.sleep(0.005)
    pytest.fail('the driver did not become idle')


def test_a_retry_that_fails_records_nothing_and_carries_nothing_into_a_later_unchanged_generation(tmp_path,
                                                                                                    monkeypatch):
    clock = Clock(monkeypatch)
    svc, changed, other = two_seats(tmp_path, monkeypatch)
    svc.accounting_epoch = EPOCH
    svc.ledger.begin_catchup(EPOCH)
    starts = []

    class Moved(Driver):
        def start(self, service):
            starts.append(self.scope)
            super().start(service)
            if len(starts) == 1:
                fresh_start(changed)
    driver = Moved()
    callbacks = driver.callbacks
    failed = []

    def fail_the_retry(service, deadline):
        if (driver.scope is not None and not failed
                and any(packet[0] == 'done' for packet, _ in driver.events)):
            failed.append(True)
            raise OSError('synthetic failure in the retry')
        return callbacks(service, deadline)
    monkeypatch.setattr(driver, 'callbacks', fail_the_retry)
    try:
        finish(driver, svc)
        assert starts == [None] and stored(svc.ledger) == []
        run_until_idle(driver, svc)
        assert failed and driver.full_continuation is None, 'the failed retry ends its generation'
        assert stored(svc.ledger) == [], 'a failed retry records no completion'
        monkeypatch.setattr(driver, 'callbacks', callbacks)
        clock.at = '2026-12-14T08:00:00+00:00'
        run_until_idle(driver, svc)  # the next job is full and reads what the failure left
        later = stored(svc.ledger)
        assert all(at == '2026-12-14T08:00:00+00:00' for at, _ in later), 'only a later generation records'
        clock.at = '2026-12-14T09:00:00+00:00'
        driver.gate.reject()
        run_until_idle(driver, svc)  # unchanged now: nothing carries from the failed generation
        assert stored(svc.ledger) == later
    finally:
        driver.close()
        svc.ledger.close()
