"""Generated records only. A disappearance is a fact about a source, independent of attribution."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import doctor, output, watch
from quarterdeck.accounting_slices import Driver
from quarterdeck.record_location import destination
from tests.unit.test_account_record_stamps import restart
from tests.unit.test_accounting_slices import finish, world as planning_world
from tests.unit.test_doctor import inventory
from tests.unit.test_ledger_pass_boundaries import grow, world

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

COUNTED = 'source gone after counting; completeness unproved'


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
            with_rows=1, without_rows=1, unproved=1, newly_gone=0, unreadable=0, unread_spans=1, unknown_spans=0)
        assert [line for line in watch.render_table(status) if line.startswith('native records')] == [
            'native records · ' + detail]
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
        with monkeypatch.context() as patch:
            patch.setattr(type(w.svc.ledger.attributions), 'replay', fail)
            with pytest.raises(RuntimeError, match='synthetic replay failure'):
                w.svc.account_records()
        assert not w.svc.ledger.settled(source)
        assert errors(w) == ['source gone since last successful read']
        assert errors(w) == []
    finally:
        w.svc.ledger.close()


def assert_inventory(w, passed, detail):
    check = doctor.native_record_check(w.svc.runtime)
    assert check.passed is passed and check.detail == detail
    reading = watch.status_reading(w.svc.ship, SimpleNamespace())
    assert [line for line in watch.render_table(reading) if line.startswith('native records')] == [
        'native records · ' + detail]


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
