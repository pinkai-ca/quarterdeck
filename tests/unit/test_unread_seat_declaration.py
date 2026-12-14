"""An incomplete ship reading cannot prove a ledger owner's retirement."""

from dataclasses import replace
import os
from types import SimpleNamespace

import pytest

from quarterdeck import doctor, output, post, presentation, program_holds, ship, status_snapshot, watch
from quarterdeck.ledger import Ledger, SourceCounts, SourceSeats
from tests.unit.test_retired_source_status import ALERT, SEAT, declaration, gone, held

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


class PartialShip:
    def __init__(self, original, seats):
        self.original = original
        self.declaration = seats

    def __getattr__(self, name):
        if name == 'seats':
            if isinstance(self.declaration, Exception):
                raise self.declaration
            return self.declaration
        return getattr(self.original, name)


class Unreadable(dict):
    def __iter__(self):
        raise PermissionError('cannot enumerate seats')


@pytest.mark.parametrize('bad', [
    AttributeError('seats'), PermissionError('seats'), None, '', [], {None: None},
    {'bad/name': None}, {'': None}, Unreadable(),
], ids=['missing', 'read-error', 'none', 'string', 'list', 'bad-key', 'bad-name', 'empty-name', 'iteration'])
def test_unread_ship_preserves_counts_and_alert_even_with_readable_empty_file(tmp_path, monkeypatch, bad):
    current = declaration(tmp_path)
    partial = PartialShip(current, bad)
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        gone(book, tmp_path / 'empty', turns=0)
        gone(book, tmp_path / 'counted')
    expected = SourceCounts(without_rows=1, with_rows=1, newly_gone=2)
    detail = expected.detail() + ' · ownership unread'
    tmux = SimpleNamespace()
    cold, kept = watch.collect(partial, tmux)
    metadata = watch.facts(partial, tmux, alerts_only=True)
    refreshed = watch.refresh_post(kept)
    reading = watch.status_reading(partial, tmux)
    for facts in (cold, metadata, refreshed, reading['facts']):
        assert facts.source_loss is True
        assert facts.line().count(ALERT) == 1 and 'ownership unread' not in facts.line()
    assert reading['native_records'] == expected
    private = output.value(reading)
    assert private['native_records'] == output.value(expected)
    assert private['native_records_note'] == 'ownership unread'
    assert '  ship-wide native records · ' + detail in watch.render_table(reading)
    monkeypatch.setattr(doctor, 'program_version', lambda *args: 'synthetic')
    monkeypatch.setattr(doctor, 'framework_check', lambda ship: doctor.Check('framework', True, 'synthetic'))
    checks = doctor.checks(partial)
    assert not checks[0].passed and 'seat list unread' in checks[0].detail
    check = next(c for c in checks if c.name == 'native records')
    assert not check.passed and check.detail == detail


def test_lightweight_specs_preserve_independent_program_holds_and_declaration(tmp_path, monkeypatch):
    current = declaration(tmp_path)
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        gone(book, tmp_path / 'gone')
    partial = PartialShip(current, {SEAT: SimpleNamespace(role='worker', pools=())})
    monkeypatch.setattr(watch, 'seats', lambda *args: [])
    monkeypatch.setattr(program_holds, 'read', lambda *a, **kw: SimpleNamespace(state='damaged'))
    reading = watch.status_reading(partial, SimpleNamespace())
    assert reading['native_records'] == SourceCounts(with_rows=1, newly_gone=1)
    assert 'native_records_note' not in reading
    assert reading['facts'].program_hold_alerts == [program_holds.unreadable(SEAT)]
    assert reading['facts'].source_loss is True


def test_unknown_does_not_reuse_or_cache_a_retirement_and_recovers_without_writes(tmp_path, monkeypatch):
    current = declaration(tmp_path)
    path = current.runtime / 'ledger.sqlite'
    with Ledger(path) as book:
        gone(book, tmp_path / 'checkpoint', turns=0)
    before = path.read_bytes()
    memo = watch.HeldReadings()
    monkeypatch.setattr(watch, 'seats', lambda *args: [])
    tmux = SimpleNamespace()
    try:
        retired = SourceCounts(retired=1)
        lost = SourceCounts(without_rows=1, newly_gone=1)
        assert held(memo, current)['native_records'] == retired
        assert memo.inventory.saved is not None
        prior, kept = watch.collect(current, tmux)
        assert prior.source_loss is False
        partial = PartialShip(current, None)
        assert watch.refresh_post(kept, current=partial).source_loss is True
        assert watch.status_reading(partial, tmux, collected=prior)['facts'].source_loss is True
        for _ in range(2):
            data = held(memo, partial)
            assert data['native_records'] == lost and data['native_records_note'] == 'ownership unread'
            assert memo.inventory.saved is None and data['facts'].source_loss is True
        for declared in (True, False):
            current = declaration(tmp_path, declared=declared)
            data = held(memo, current)
            assert data['native_records'] == (lost if declared else retired)
            assert 'native_records_note' not in data and memo.inventory.saved is not None
            assert data['facts'].source_loss is declared
            assert watch.refresh_post(kept).source_loss is declared
            assert path.read_bytes() == before
    finally:
        memo.inventory.close()


def test_runtime_reload_is_explicit_and_read_failures_are_conservative(tmp_path, monkeypatch):
    current = declaration(tmp_path)
    path = current.runtime / 'ledger.sqlite'
    with Ledger(path) as book:
        gone(book, tmp_path / 'empty', turns=0)
        assert not book.source_loss({}) and not book.source_loss()
        assert book.source_loss(None)
        assert book.source_counts(SourceSeats(current.runtime, None)) == SourceCounts(without_rows=1, newly_gone=1)
    _, kept = watch.collect(current, SimpleNamespace())
    assert not doctor.native_record_check(current.runtime, None).passed
    assert doctor.native_record_check(current.runtime, {}).passed

    def unavailable(folder):
        raise PermissionError('synthetic declaration read failure')

    with monkeypatch.context() as patch:
        patch.setattr(ship, 'load', unavailable)
        check = doctor.native_record_check(current.runtime)
        assert not check.passed and '1 newly gone' in check.detail and 'ownership unread' in check.detail
        assert watch.refresh_post(kept).source_loss is True
    assert watch.refresh_post(kept).source_loss is False


def test_unread_ownership_still_requires_a_stable_ledger(tmp_path, monkeypatch):
    current = declaration(tmp_path)
    path = current.runtime / 'ledger.sqlite'
    with Ledger(path) as book:
        gone(book, tmp_path / 'one')
    partial = PartialShip(current, None)
    memo = watch.HeldReadings()
    count = Ledger.source_counts

    def change(book, seats):
        counts = count(book, seats)
        with Ledger(path) as other:
            gone(other, tmp_path / 'two')
        return counts

    try:
        with monkeypatch.context() as patch:
            patch.setattr(Ledger, 'source_counts', change)
            data = held(memo, partial)
        assert data['native_records'] is None and memo.inventory.witness is None
        assert data['native_records_note'] == 'counts unavailable during ledger change'
        assert held(memo, partial)['native_records'] == SourceCounts(with_rows=2, newly_gone=2)
        assert memo.inventory.saved is None
    finally:
        memo.inventory.close()


def test_unknown_ownership_does_not_promote_history_or_hide_other_failures(tmp_path):
    current = declaration(tmp_path)
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        book.mark_record(tmp_path / 'history', SEAT, 'sample', 'old')
        gone(book, tmp_path / 'no-note', turns=0, note=False)
    partial = PartialShip(current, AttributeError('seats'))
    reading = watch.status_reading(partial, SimpleNamespace())
    assert reading['native_records'] == SourceCounts(without_rows=2, newly_gone=1)
    failure = 'accounting failing since yesterday: synthetic failure'
    facts = replace(reading['facts'], service='ok', accounting=failure)
    assert facts.source_loss is False and ALERT not in facts.line() and failure in facts.line()


def test_whole_metadata_and_post_publications_with_unread_ownership(tmp_path, monkeypatch):
    current = declaration(tmp_path)
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        gone(book, tmp_path / 'gone')
    partial = PartialShip(current, AttributeError('seats'))
    monkeypatch.setattr(ship, 'load', lambda folder: partial)
    monkeypatch.setattr(watch, 'service_state', lambda *args, **kwargs: 'ok')
    store, attempts = post.Store(current.runtime), post.Attempts(current.runtime)
    kept = None
    for mode in ('whole', 'metadata', 'post'):
        prepared, kept = presentation.prepare(partial, SimpleNamespace(), [], store, attempts, kept,
                                              frozenset(), False, mode == 'metadata', os.getpid())
        assert prepared['data']['alerts'].count(ALERT) == 1
        if mode == 'whole':
            docs = prepared['documents']
            private = docs[status_snapshot.NAME]['reading']
            assert private['native_records_note'] == 'ownership unread'
            assert private['native_records']['newly_gone'] == 1 and not private['native_records']['retired']
            public = docs[status_snapshot.PUBLIC]['reading']
            assert public.keys() == status_snapshot.PUBLIC_TOP
            assert public['title_coverage'] is None
            assert 'native_records' not in public and 'native_records_note' not in public
        else:
            assert prepared['documents'] is None
