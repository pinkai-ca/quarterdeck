"""Generated records only. A disappearance is a fact about a source, independent of attribution."""

from dataclasses import replace
import io
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_health, doctor, headlines, output, post, presentation, ship
from quarterdeck import status_snapshot, status_worker, watch
from quarterdeck.accounting_slices import Driver
from quarterdeck.door import Reading
from quarterdeck.ledger import Count, Ledger, SourceCounts
from quarterdeck.tmux import Tmux
from quarterdeck.record_location import destination
from tests.unit.test_account_record_stamps import restart
from tests.unit.test_accounting_slices import finish, world as planning_world
from tests.unit.test_doctor import inventory
from tests.unit.test_ledger_pass_boundaries import grow, world

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

COUNTED = 'source gone after counting; completeness unproved'
DETAIL = '  ship-wide native records · '
ALERT = 'record source newly gone'


def test_startup_keeps_both_notices_and_the_captain_inside_the_first_three_rows():
    captain = watch.SeatReading('captain', watch.Activity('idle'), Reading(True), None, Count(),
                                'fake', 'fake-1', 'fake')
    seats = [captain, replace(captain, name='desk'), replace(captain, name='worker-1')]
    pending = accounting_health.PENDING
    catchup = 'accounting catching up; historical figures are last known'
    data = dict(service='ok', facts=watch.Facts('ok', 0, 0, 0, accounting=pending),
                accounting_note=catchup, seats=seats, open_orders=[], usage=[],
                programs=[dict(harness='fake', working_now=False, last_turn_ended=None)])
    original = watch.render_table(data)
    rows = watch.render_table(dict(data, native_records=SourceCounts()))
    assert rows[:3] == ['service ok', catchup, pending]
    assert rows[3].startswith('seat ') and rows[4].startswith('captain ')
    assert rows[:7] == original[:7]
    assert 'fake · fake-1' in {r.split()[0]: r for r in rows[2:5]}['captain']
    assert rows[7].startswith('program fake:') and rows[8:] == [DETAIL + inventory(), 'open orders: 0']
    # Reconstruct the rejected insertion with exactly the same startup facts.
    displaced = original.copy()
    displaced.insert(2, 'native records · ' + inventory())
    assert displaced[5] == rows[4] and 'captain' not in {r.split()[0] for r in displaced[2:5]}


def errors(w):
    _, notices, _ = w.svc.account_records()
    return [data['error'] for event, data in notices if event == 'error']


def test_uncheckpointed_source_keeps_every_measurement_and_resumes(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch)
    source, = w.paths
    try:
        assert errors(w) == []
        book = w.svc.ledger
        tables = ('turns', 'tool_calls', 'turn_costs', 'record_launches')
        kept = {t: book.db.execute(f'SELECT * FROM {t}').fetchall() for t in tables}
        assert all(kept.values())
        with book.record_pass():
            book.mark_accounted(source, None)
        source.unlink()
        assert errors(w) == [COUNTED]
        assert book.incomplete_records()[0][-1] == COUNTED
        assert not w.svc.account_errors
        for _ in range(2):
            restart(w)
            book = w.svc.ledger
            book.begin_catchup(w.svc.accounting_epoch, force=True)
            w.clock.now += 3600
            assert errors(w) == []
            assert not book.catching_up()
            assert {t: book.db.execute(f'SELECT * FROM {t}').fetchall() for t in tables} == kept
            assert book.db.execute('SELECT * FROM record_accounting').fetchall() == []
        assert w.reads == [source]
        grow(w, source)
        assert errors(w) == []
        assert w.reads == [source, source]
        assert book.ingested(source) == 2 and not book.incomplete_records()
        checkpoint = book.db.execute('SELECT * FROM record_accounting').fetchall()
        assert len(checkpoint) == 1
        source.unlink()
        assert errors(w) == ['source gone since last successful read']
        assert errors(w) == []
        assert book.db.execute('SELECT * FROM record_accounting').fetchall() == checkpoint
        assert book.ingested(source) == 2
    finally:
        w.svc.ledger.close()


def test_planning_child_reports_each_absence_once_across_jobs(tmp_path, monkeypatch):
    svc, _, source, _ = planning_world(tmp_path, monkeypatch, 2)
    notices = []
    svc.log = lambda event, **fields: notices.append((event, fields))
    try:
        svc.account_records()
        with svc.ledger.record_pass():
            svc.ledger.mark_accounted(source, None)
        source.unlink()
        for _ in range(2):
            svc.ledger.begin_catchup(svc.accounting_epoch, force=True)
            driver = Driver()
            try:
                finish(driver, svc)
                assert not svc.ledger.catching_up()
            finally:
                driver.close()
        assert [fields['error'] for event, fields in notices if event == 'error'] == [COUNTED]
        assert svc.ledger.ingested(source) == 2
    finally:
        svc.ledger.close()


def test_anonymous_totals_cover_distinct_records_in_doctor_and_status(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch, records=('counted', 'absent', 'retained'))
    counted, absent, retained = w.paths
    try:
        absent.unlink()
        grow(w, counted)
        assert errors(w) == ['source gone without ledger rows']
        with w.svc.ledger.record_pass() as book:
            book.mark_accounted(counted, None)
            book.mark_unread_span(counted, w.seat.name, 'sample', 10, 8, '2026-11-09T00:00:00+00:00', commit=False)
        counted.unlink()
        kept = destination(retained)
        kept.parent.mkdir(parents=True)
        retained.rename(kept)
        w.sources[kept] = w.sources[retained]
        assert errors(w) == [COUNTED]
        assert errors(w) == []
        assert w.svc.ledger.ingested(counted) == 2 and w.svc.ledger.has_unread_span(counted)
        assert not w.svc.ledger.ingested(absent)
        detail = inventory(rows=1, empty=1, unproved=1, spans=1)
        check = doctor.native_record_check(w.svc.runtime)
        assert not check.passed and check.detail == detail
        status = watch.status_reading(w.svc.ship, SimpleNamespace())
        assert output.value(status)['native_records'] == dict(
            with_rows=1, without_rows=1, unproved=1, newly_gone=0, unreadable=0, unread_spans=1, unknown_spans=0,
            retired=0)
        assert [line for line in watch.render_table(status) if 'native records' in line] == [DETAIL + detail]
        assert ALERT not in status['facts'].line()
        absent.write_text('synthetic return')
        assert errors(w) == []
        assert w.svc.ledger.ingested(absent) == 1
        assert watch.status_reading(w.svc.ship, SimpleNamespace())['native_records'].without_rows == 0
    finally:
        w.svc.ledger.close()


@pytest.mark.parametrize('failure', [PermissionError, OSError])
def test_unreadable_metadata_is_not_absence(tmp_path, monkeypatch, failure):
    w = world(tmp_path, monkeypatch)
    source, = w.paths
    original = Path.stat

    def unavailable(path, *args, **kwargs):
        if path == source:
            raise failure('synthetic metadata failure')
        return original(path, *args, **kwargs)

    try:
        assert errors(w) == []
        with monkeypatch.context() as patch:
            patch.setattr(Path, 'stat', unavailable)
            assert errors(w) == ['synthetic metadata failure']
            assert w.svc.ledger.settled(source) is None
            assert source in w.svc.account_errors
            assert doctor.native_record_check(w.svc.runtime).detail == inventory(unreadable=1)
        assert errors(w) == []
        assert not w.svc.ledger.incomplete_records()
    finally:
        w.svc.ledger.close()


def test_file_not_found_from_reader_does_not_prove_source_absence(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch)
    source, = w.paths
    try:
        w.sources[source] = FileNotFoundError('synthetic missing companion')
        assert errors(w) == ['synthetic missing companion']
        assert source in w.svc.account_errors and not w.svc.ledger.settled(source)
        source.unlink()
        assert errors(w) == ['source gone without ledger rows']
        assert source not in w.svc.account_errors
    finally:
        w.svc.ledger.close()


def test_a_rolled_back_absence_does_not_silence_the_next_notice(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch)
    source, = w.paths

    def fail(*args, **kwargs):
        raise RuntimeError('synthetic replay failure')

    try:
        assert errors(w) == []
        source.unlink()
        line = w.svc.runtime / presentation.NAME
        line.write_text('unchanged publication')
        with monkeypatch.context() as patch:
            patch.setattr(type(w.svc.ledger.attributions), 'replay', fail)
            with pytest.raises(RuntimeError, match='synthetic replay failure'):
                w.svc.account_records()
        assert not w.svc.ledger.settled(source)
        assert line.read_text() == 'unchanged publication'
        assert watch.facts(w.svc.ship, SimpleNamespace()).source_loss is False
        assert errors(w) == ['source gone since last successful read']
        assert not line.exists()
        assert errors(w) == []
    finally:
        w.svc.ledger.close()


def assert_inventory(w, passed, detail):
    check = doctor.native_record_check(w.svc.runtime)
    assert check.passed is passed and check.detail == detail
    reading = watch.status_reading(w.svc.ship, SimpleNamespace())
    assert [line for line in watch.render_table(reading) if 'native records' in line] == [DETAIL + detail]


@pytest.mark.parametrize('kind', ['counted', 'empty', 'incomplete'])
def test_new_loss_fails_until_return_even_across_restarts(tmp_path, monkeypatch, kind):
    w = world(tmp_path, monkeypatch)
    source, = w.paths
    state, turns = w.sources[source]
    if kind == 'empty':
        w.sources[source] = replace(state, turns=0), []
    if kind == 'incomplete':
        w.sources[source] = replace(state, turns=None), turns
    detail = inventory(rows=int(kind != 'empty'), empty=int(kind == 'empty'),
                       unproved=int(kind == 'incomplete'), new=1)
    try:
        assert errors(w) == []
        assert_inventory(w, True, inventory())
        restart(w)
        source.unlink()
        # Both checks can see the loss before the first accounting job notices it.
        assert_inventory(w, False, detail)
        _, notices, _ = w.svc.account_records()
        [notice] = [data for event, data in notices if event == 'error']
        assert notice['newly_gone'] is True
        assert notice['error'] == (COUNTED if kind == 'incomplete' else 'source gone since last successful read')
        restart(w)
        assert errors(w) == []
        assert_inventory(w, False, detail)
        assert watch.facts(w.svc.ship, SimpleNamespace()).line().count(ALERT) == 1
        original = Path.stat

        def unavailable(path, *args, **kwargs):
            if path == source:
                raise PermissionError('synthetic probe failed')
            return original(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, 'stat', unavailable)
            assert errors(w) == ['synthetic probe failed']
            assert_inventory(w, False, inventory(unreadable=1))
        assert errors(w) == []
        assert_inventory(w, False, detail)
        grow(w, source)
        assert errors(w) == []
        assert w.svc.ledger.ingested(source) == 2
        assert w.svc.ledger.settled(source) is None
        assert_inventory(w, True, inventory())
        restart(w)
        assert errors(w) == []
        assert_inventory(w, True, inventory())
        assert ALERT not in watch.facts(w.svc.ship, SimpleNamespace()).line()
    finally:
        w.svc.ledger.close()


def test_return_clears_the_loss_even_if_an_independent_span_still_needs_a_complete_read(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch)
    source, = w.paths
    try:
        assert errors(w) == []
        with w.svc.ledger.record_pass() as book:
            book.mark_unread_span(source, w.seat.name, 'sample', 10, 8, '2026-11-09T00:00:00+00:00', commit=False)
        source.unlink()
        assert errors(w) == ['source gone since last successful read']
        assert watch.facts(w.svc.ship, SimpleNamespace()).source_loss
        source.write_text('synthetic open turn')
        w.sources[source] = replace(w.sources[source][0], turns=0, turn_open=True), []
        assert errors(w) == []
        assert watch.facts(w.svc.ship, SimpleNamespace()).source_loss is False
        assert w.svc.ledger.has_unread_span(source)
        assert w.svc.ledger.incomplete_records()[0][-1] == 'source returned with unread span'
        grow(w, source)
        assert errors(w) == []
        assert not w.svc.ledger.has_unread_span(source) and not w.svc.ledger.incomplete_records()
    finally:
        w.svc.ledger.close()


def test_historical_losses_are_visible_but_do_not_fail_doctor(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch, records=('old', 'launch-only'))
    old, absent = w.paths
    try:
        absent.unlink()
        assert errors(w) == ['source gone without ledger rows']
        with w.svc.ledger.record_pass() as book:
            book.mark_accounted(old, None)
        old.unlink()
        restart(w)
        assert errors(w) == [COUNTED]
        assert_inventory(w, True, inventory(rows=1, empty=1, unproved=1))
        assert errors(w) == []
    finally:
        w.svc.ledger.close()


@pytest.fixture
def scans(monkeypatch):
    calls = []
    count = Ledger.source_counts

    def counted(book, seats=None):
        calls.append(book.db)
        return count(book, seats)

    monkeypatch.setattr(Ledger, 'source_counts', counted)
    return calls


@pytest.fixture
def memo():
    """Several status collections within the same inventory job."""
    readings = watch.HeldReadings()
    with readings.inventory.job():
        yield readings


def held_status(memo, current):
    with watch.held_readings(memo):
        return watch.status_reading(current, SimpleNamespace())


def undeclared(current):
    """The planning world's ship as its status was read before the world declared its seat: the same folder and
    runtime with no seats, pools or sessions, so the status rows and the ownership these counts are read under stay
    as they were. The planner still reads the declaration (Driver.policy)."""
    return replace(current, seats={}, pools={}, sessions={})


def test_one_committed_alert_on_every_line_path_without_inventory(tmp_path, monkeypatch, scans):
    w = world(tmp_path, monkeypatch, records=('first', 'second', 'historical'))
    first, second, historical = w.paths
    svc = w.svc
    try:
        historical.unlink()
        assert errors(w) == ['source gone without ledger rows']
        before, kept = watch.collect(svc.ship, SimpleNamespace())
        assert before.source_loss is False and ALERT not in before.line()
        first.unlink()
        second.unlink()
        assert len(errors(w)) == 2

        def readings():
            return (watch.facts(svc.ship, SimpleNamespace()),
                    watch.facts(svc.ship, SimpleNamespace(), alerts_only=True),
                    watch.refresh_post(kept, store=svc.store, attempts=post.Attempts(svc.runtime)))

        for facts in readings():
            assert facts.source_loss is True and 'native_records' not in output.value(facts)
            assert facts.line().count(ALERT) == headlines.details(facts).count(ALERT) == 1
            assert 'gone with' not in facts.line() and 'native records' not in facts.line()
            assert headlines.render(headlines.cache_document(facts), compact=True).count(ALERT) == 1
        failure = 'accounting failing since yesterday: database busy'
        line = watch.Facts('ok', 0, 0, 1, source_loss=True, accounting=failure).line()
        assert failure in line and '1 blind' in line and line.count(ALERT) == 1
        grow(w, first)
        assert errors(w) == []
        assert all(f.line().count(ALERT) == 1 for f in readings())
        grow(w, second)
        assert errors(w) == []
        assert all(f.source_loss is False and ALERT not in f.line() for f in readings())
        assert not scans
    finally:
        svc.ledger.close()


def test_planned_loss_and_return_invalidate_both_publications_after_commit(tmp_path, monkeypatch, memo):
    svc, _, source, _ = planning_world(tmp_path, monkeypatch)
    line = svc.runtime / presentation.NAME
    whole = status_snapshot.path(svc.runtime)
    whole.parent.mkdir(exist_ok=True)
    try:
        svc.account_records()
        raw = source.read_bytes()
        assert held_status(memo, undeclared(svc.ship))['native_records'] == SourceCounts()
        for lost in (True, False):
            line.write_text('previous line')
            whole.write_text('previous count')
            svc.status_checked = svc.status_refresh = 100
            if lost:
                source.unlink()
            else:
                source.write_bytes(raw)
            driver = Driver()
            try:
                finish(driver, svc)
            finally:
                driver.close()
            assert not line.exists() and not whole.exists()
            assert svc.status_checked is None and svc.status_refresh == 0
            data = held_status(memo, undeclared(svc.ship))
            assert data['facts'].source_loss is lost
            assert data['native_records'] == SourceCounts(with_rows=int(lost), newly_gone=int(lost))
    finally:
        svc.ledger.close()


def test_worker_reuses_counts_across_whole_readings_and_metadata(tmp_path, monkeypatch, scans):
    # Exercise the worker loop and presentation.prepare, replacing only the transport and service observation.
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    current = ship.load(tmp_path)
    with Ledger(current.runtime / 'ledger.sqlite'):
        pass
    commands = iter(dict(folder=str(tmp_path), socket='test', mode=mode, reuse=index - 1, generation=index,
                         doors=[], profile=None, line_only=False)
                    for index, mode in enumerate(('full', 'metadata', 'full'), 1))
    packets, opens, witnesses = [], [], []
    original = watch._SourceInventory.read

    def observed(cache, book, opened, declared):
        opens.append(book.db)
        counts = original(cache, book, opened, declared)
        witnesses.append(cache.witness)
        return counts

    monkeypatch.setattr(watch._SourceInventory, 'read', observed)
    monkeypatch.setattr(watch, 'service_state', lambda *args, **kwargs: 'ok')
    monkeypatch.setattr(Tmux, 'for_ship', lambda current: SimpleNamespace(socket='test'))
    monkeypatch.setattr(status_worker, 'sys', SimpleNamespace(stdin=SimpleNamespace(buffer=io.BytesIO(b'...'))))
    monkeypatch.setattr(status_worker, 'os', SimpleNamespace(write=lambda *args: None))
    monkeypatch.setattr(status_worker, 'signal', SimpleNamespace(alarm=lambda seconds: None))
    monkeypatch.setattr(status_worker, '_read', lambda channel: next(commands))
    monkeypatch.setattr(status_worker, '_write', lambda channel, packet: packets.append(packet))
    status_worker._worker(None, os.getpid())
    assert [p['mode'] for p in packets] == ['full', 'metadata', 'full']
    assert packets[1]['prepared']['documents'] is None
    for packet in (packets[0], packets[2]):
        reading = packet['prepared']['documents'][status_snapshot.NAME]['reading']
        assert reading['native_records'] == output.value(SourceCounts())
    assert len(scans) == 1
    assert len(opens) == 2 and opens[0] is not opens[1]
    assert witnesses[0] is witnesses[1]
    for db in [*opens, witnesses[0]]:
        with pytest.raises(sqlite3.ProgrammingError):
            db.execute('SELECT 1')


def test_expiry_is_from_computation_and_doctor_always_reads(tmp_path, monkeypatch, scans, memo):
    w = world(tmp_path, monkeypatch)
    monkeypatch.setattr(watch, 'monotonic', w.clock.monotonic)
    try:
        assert errors(w) == []
        assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts()
        w.paths[0].unlink()
        w.clock.now += 599
        assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts()
        assert len(scans) == 1
        with watch.held_readings(memo):
            for _ in range(2):
                assert doctor.native_record_check(w.svc.runtime).detail == inventory(rows=1, new=1)
        assert len(scans) == 3
        w.clock.now += 1
        assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts(with_rows=1, newly_gone=1)
        assert len(scans) == 4
    finally:
        w.svc.ledger.close()


def test_commit_invalidates_immediately_and_cache_never_holds_a_read_lock(tmp_path, monkeypatch, scans, memo):
    w = world(tmp_path, monkeypatch)
    try:
        assert errors(w) == []
        assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts()
        witness = memo.inventory.witness
        assert not witness.in_transaction
        with w.svc.ledger.db as db:
            db.execute('BEGIN EXCLUSIVE')
        w.paths[0].unlink()
        _, notices, _ = w.svc.account_records()
        assert [data['newly_gone'] for event, data in notices if event == 'error'] == [True]
        for _ in range(2):
            assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts(with_rows=1, newly_gone=1)
        assert len(scans) == 2
        assert memo.inventory.witness is witness and not witness.in_transaction
    finally:
        w.svc.ledger.close()


def test_replacement_and_other_ledgers_evict_and_close_the_witness(tmp_path, monkeypatch, scans, memo):
    w = world(tmp_path, monkeypatch)
    other = ship.Ship(tmp_path / 'other', 'other', 'operator', tmp_path, {}, {}, {})
    path = w.svc.ledger.path
    w.svc.ledger.close()
    with Ledger(other.runtime / 'ledger.sqlite'):
        pass
    new_path = tmp_path / 'new' / 'ledger.sqlite'
    with Ledger(new_path) as new:
        new.mark_record(tmp_path / 'gone', 'seat', 'pool', 'old')
    (w.svc.runtime / 'seats' / 'seat').mkdir()
    assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts()
    witness = memo.inventory.witness
    new_path.replace(path)
    assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts(without_rows=1)
    with pytest.raises(sqlite3.ProgrammingError):
        witness.execute('SELECT 1')
    assert held_status(memo, other)['native_records'] == SourceCounts()
    assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts(without_rows=1)
    assert len(scans) == 4


@pytest.mark.parametrize('change', ['between-opens', 'witness-open', 'during-count', 'removed', 'commit'])
def test_changed_ledger_cannot_publish_or_cache_a_count(tmp_path, monkeypatch, change, memo):
    w = world(tmp_path, monkeypatch)
    path = w.svc.ledger.path
    new_path = tmp_path / 'new' / 'ledger.sqlite'
    with Ledger(new_path) as new:
        new.mark_record(tmp_path / 'absent', 'seat', 'pool', 'old')
    (w.svc.runtime / 'seats' / 'seat').mkdir()
    w.svc.ledger.close()
    original = Ledger.source_counts
    read = watch._SourceInventory.read
    version = watch._SourceInventory.version

    def replace_between_opens(cache, book, opened, declared):
        new_path.replace(path)
        return read(cache, book, opened, declared)

    def replace_at_witness_probe(cache):
        new_path.replace(path)
        return version(cache)

    def change_during_count(book, seats=None):
        result = original(book, seats)
        if change == 'commit':
            with Ledger(path) as writer:
                writer.mark_record(tmp_path / 'absent', 'seat', 'pool', 'old')
        elif change == 'removed':
            path.unlink()
        else:
            new_path.replace(path)
        return result

    with monkeypatch.context() as patch:
        if change == 'between-opens':
            patch.setattr(watch._SourceInventory, 'read', replace_between_opens)
        elif change == 'witness-open':
            patch.setattr(watch._SourceInventory, 'version', replace_at_witness_probe)
        else:
            patch.setattr(Ledger, 'source_counts', change_during_count)
        reading = held_status(memo, w.svc.ship)
    assert reading['native_records'] is None and memo.inventory.witness is None
    assert DETAIL + 'counts unavailable during ledger change' in watch.render_table(reading)
    if change == 'removed':
        new_path.replace(path)
    assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts(without_rows=1)


def test_unavailable_revision_discards_the_entry(tmp_path, monkeypatch, scans, memo):
    w = world(tmp_path, monkeypatch)
    w.svc.ledger.close()
    assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts()
    witness = memo.inventory.witness
    witness.set_authorizer(lambda *args: sqlite3.SQLITE_DENY)
    reading = held_status(memo, w.svc.ship)
    assert reading['native_records'] is None and memo.inventory.witness is None
    assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts()
    assert len(scans) == 2


def test_unreadable_source_metadata_is_rechecked(tmp_path, monkeypatch, scans, memo):
    w = world(tmp_path, monkeypatch)
    try:
        assert errors(w) == []
        with monkeypatch.context() as patch:
            patch.setattr('quarterdeck.harness.record_presence.source_present', lambda record: None)
            assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts(unreadable=1)
        assert held_status(memo, w.svc.ship)['native_records'] == SourceCounts()
        assert len(scans) == 2
    finally:
        w.svc.ledger.close()
