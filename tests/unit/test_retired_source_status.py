"""Generated ledger evidence. Seat retirement is a reading, never a ledger edit."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import doctor, headlines, output, ship, watch
from quarterdeck.ledger import Ledger, NEW_LOSS, SourceCounts
from tests.unit.test_doctor import inventory

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

ALERT = 'record source newly gone'
SEAT = 'former-reader'


def declaration(folder, *, declared=False):
    text = '[ship]\nname="synthetic"\ncode="checkout"\n'
    if declared:
        text += ('[pools.sample]\nprovider="synthetic"\n[sessions.crew]\ntitle="Crew"\n'
                 f'[seats.{SEAT}]\nsession="crew"\nrole="worker"\nharness="fake"\n'
                 'pool="sample"\nmodel="fake-1"\nup=false\n')
    (folder / 'ship.toml').write_text(text)
    return ship.load(folder)


def checkpoint(seat):
    return Ledger.accounting_evidence(seat, ['fake', [[True, 1, 2, 3, 4, 5], [False, 0, 0, 0, 0, 0]]],
                                      None, '[]', [[3, 12, 0], 'a' * 64])


def gone(book, source, *, seat=SEAT, turns=1, note=True):
    with book.record_pass():
        for index in range(turns):
            book.db.execute('INSERT INTO turns (record,turn,seat,pool,order_id) VALUES (?,?,?,?,?)',
                            (str(source), index, seat, 'sample', '-'))
        book.mark_accounted(source, checkpoint(seat))
        if note:
            assert book.note_absence(source, seat, 'sample')[1]


def held(memo, current):
    with watch.held_readings(memo):
        return watch.status_reading(current, SimpleNamespace())


@pytest.mark.parametrize('turns', [0, 2])
@pytest.mark.parametrize('note', [False, True])
def test_retired_checkpoint_and_committed_loss_survive_redeclaration(tmp_path, monkeypatch, turns, note):
    current = declaration(tmp_path)
    source = current.runtime / 'seats' / SEAT / 'home' / 'generated'
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        gone(book, source, turns=turns, note=note)
    memo = watch.HeldReadings()
    # No seats need to be running for their declarations to count.
    monkeypatch.setattr(watch, 'seats', lambda *args: [])
    path = current.runtime / 'ledger.sqlite'
    original = path.read_bytes()
    retired = SourceCounts(retired=1)
    lost = SourceCounts(with_rows=int(bool(turns)), without_rows=int(not turns), newly_gone=1)
    scans = []
    count = Ledger.source_counts

    def observed(book, seats=None):
        scans.append(book.path)
        return count(book, seats)

    monkeypatch.setattr(Ledger, 'source_counts', observed)
    try:
        before, kept = watch.collect(current, SimpleNamespace())
        assert before.source_loss is False and ALERT not in before.line()
        assert held(memo, current)['native_records'] == retired
        assert held(memo, current)['native_records'] == retired
        assert len(scans) == 1
        check = doctor.native_record_check(current.runtime)
        assert check.passed and check.detail == inventory(retired=1)
        for declared in (True, False, True):
            current = declaration(tmp_path, declared=declared)
            expected = lost if declared else retired
            active = declared and note
            prior = len(scans)
            cold = watch.facts(current, SimpleNamespace())
            metadata = watch.facts(current, SimpleNamespace(), alerts_only=True)
            post = watch.refresh_post(kept)
            assert len(scans) == prior
            reading = held(memo, current)
            assert reading['native_records'] == expected
            assert output.value(reading)['native_records']['retired'] == int(not declared)
            assert held(memo, current)['native_records'] == expected
            assert len(scans) == prior + 1
            for facts in (cold, metadata, post, reading['facts']):
                assert facts.source_loss is active and facts.line().count(ALERT) == int(active)
                assert headlines.details(facts).count(ALERT) == int(active)
                assert 'retired seat' not in facts.line()
            check = doctor.native_record_check(current.runtime)
            assert check.passed is not declared and check.detail == expected.detail()
            assert path.read_bytes() == original
    finally:
        memo.inventory.close()


def test_folder_reappearance_and_metadata_failure_invalidate_cached_retirement(tmp_path, monkeypatch):
    current = declaration(tmp_path)
    folder = current.runtime / 'seats' / SEAT
    # A shared location has no seat component. Ownership comes from the book.
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        gone(book, tmp_path / 'shared')
    memo = watch.HeldReadings()
    original = Path.lstat

    def unavailable(path):
        if path == folder:
            raise PermissionError('synthetic unreadable folder')
        return original(path)

    def check(active):
        reading = held(memo, current)
        expected = SourceCounts(with_rows=1, newly_gone=1) if active else SourceCounts(retired=1)
        assert reading['native_records'] == expected
        assert reading['facts'].source_loss is active
        assert doctor.native_record_check(current.runtime).passed is not active

    try:
        check(False)
        folder.mkdir(parents=True)
        check(True)
        folder.rmdir()
        check(False)
        with monkeypatch.context() as patch:
            patch.setattr(Path, 'lstat', unavailable)
            check(True)
            assert memo.inventory.saved is None
        check(False)
    finally:
        memo.inventory.close()


@pytest.mark.parametrize('change', ['turn', 'launch', 'checkpoint', 'malformed', 'unknown'])
def test_missing_or_conflicting_ledger_owner_never_inferred_from_path(tmp_path, change):
    current = declaration(tmp_path)
    source = current.runtime / 'seats' / SEAT / 'home' / 'sample'
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        gone(book, source)
        with book.record_pass():
            if change == 'turn':
                book.db.execute("UPDATE turns SET seat='another'")
            if change == 'launch':
                book.db.execute("INSERT INTO record_launches VALUES (?,?,'another','sample')",
                                (str(source), '2026-01-01T00:00:00+00:00'))
            if change == 'unknown':
                book.db.execute("UPDATE records SET seat='-'")
            evidence = checkpoint('another' if change == 'checkpoint' else SEAT)
            book.mark_accounted(source, 'bad' if change == 'malformed' else evidence)
        assert book.source_counts() == SourceCounts(with_rows=1, newly_gone=1)
        assert book.source_loss()
    assert not doctor.native_record_check(current.runtime).passed


def test_retired_loss_does_not_hide_a_second_loss_or_independent_failure(tmp_path):
    current = declaration(tmp_path)
    first, second = tmp_path / 'one', tmp_path / 'two'
    folder = current.runtime / 'seats' / 'other'
    folder.mkdir(parents=True)
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        gone(book, first)
        gone(book, second, seat='other')
        assert book.source_counts() == SourceCounts(retired=1, with_rows=1, newly_gone=1)
        assert book.source_loss()
        folder.rmdir()
        assert book.source_counts() == SourceCounts(retired=2)
        assert not book.source_loss()
        assert book.db.execute('SELECT COUNT(*) FROM records WHERE evidence=?', (NEW_LOSS,)).fetchone() == (2,)
    facts = watch.facts(current, SimpleNamespace())
    failure = 'accounting failing since yesterday: database busy'
    line = replace(facts, service='ok', accounting=failure).line()
    assert failure in line and ALERT not in line


def test_retired_span_stays_in_book_and_is_checked_again_if_redeclared(tmp_path):
    current = declaration(tmp_path)
    source = tmp_path / 'shared'
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        book.mark_unread_span(source, SEAT, 'sample', 10, 8, '2026-11-09T00:00:00+00:00')
        assert book.source_counts() == SourceCounts(retired=1)
        assert book.has_unread_span(source)
        declaration(tmp_path, declared=True)
        assert book.source_counts() == SourceCounts(without_rows=1, unread_spans=1)
        assert book.has_unread_span(source)


def test_committed_note_without_a_remaining_checkpoint_still_names_its_owner(tmp_path):
    current = declaration(tmp_path)
    path = tmp_path / 'shared'
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        gone(book, path, turns=0)
        with book.record_pass():
            book.mark_accounted(path, None)
        assert book.source_counts() == SourceCounts(retired=1)
        assert not book.source_loss()
        declaration(tmp_path, declared=True)
        assert book.source_counts() == SourceCounts(without_rows=1, newly_gone=1)
        assert book.source_loss()


def test_no_owner_in_the_ledger_even_when_the_path_names_a_seat(tmp_path):
    current = declaration(tmp_path)
    source = current.runtime / 'seats' / SEAT / 'home' / 'generated'
    with Ledger(current.runtime / 'ledger.sqlite') as book:
        with book.record_pass():
            book.db.execute("INSERT INTO record_projection_usage (record, stamp) VALUES (?, '[]')", (str(source),))
        assert book.source_counts() == SourceCounts(without_rows=1)
