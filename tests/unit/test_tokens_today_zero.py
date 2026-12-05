"""A seat's tokens today: the Ledger's zero is read as a count where its records are accounted, and only a record it
has not accounted is read for today's turns, never every record the seat ever owned.

Synthetic fake-program records, accounted by the service's own pass; record reads counted. No program runs.
"""
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from weakref import ref

import pytest

from quarterdeck import ledger, record_owner, ship as shipmod, trusted_files, watch
from quarterdeck.harness import admission_keys, json_record, synthetic_record
from quarterdeck.harness.base import State, Tokens, Turn
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.provenance import Provenance, owning_launch_evidence
from quarterdeck.seat import Seat
from quarterdeck.service import Service

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def seat(tmp_path, monkeypatch):
    """A down seat with five records, every turn of them yesterday's."""
    pool = shipmod.Pool('fake', 'synthetic')
    spec = shipmod.SeatSpec('worker', 'crew', 'worker', 'fake', ('fake',), up=False)
    ship = shipmod.Ship(tmp_path, 'synthetic', 'operator', tmp_path, {'fake': pool},
                        {'crew': shipmod.Session('crew', 'Synthetic')}, {'worker': spec})
    made = Seat(ship, spec, SimpleNamespace(pane=lambda ident: None))
    monkeypatch.setattr(synthetic_record, 'now', lambda: datetime.now(timezone.utc) - timedelta(days=1))
    made.writers = []
    more(made, tmp_path, 5)
    return made


def more(seat, tmp_path, count):
    """Owned records, each with one turn of yesterday's; the newest is the seat's current record."""
    for number in range(len(seat.writers), len(seat.writers) + count):
        writer = synthetic_record.ClaudeShape(seat.home, tmp_path, f'synthetic-{number}', 'synthetic-model')
        writer.begin('synthetic input', 'synthetic-model', 'high')
        writer.end('synthetic output')
        record_owner.register(seat.trusted, writer.path, 'fake')
        seat.writers.append(writer)
    (seat.trusted / 'record').write_text(str(seat.writers[-1].path))


def account(seat):
    svc = Service(seat.ship, seat.tmux)
    svc.resolved_seats = lambda: [seat]
    try:
        svc.account_records()
    finally:
        svc.ledger.close()


class Reads(list):
    """The records read, in order, beside whether each read was made in passing."""


@pytest.fixture
def reads(monkeypatch):
    found = Reads()
    found.passing = []  # whether each read was made in passing (json_record.passing): the cache admits none of them
    native = FakeHarness.read

    def read(self, record):
        found.append(record)
        found.passing.append(json_record._PASSING.get())
        return native(self, record)
    monkeypatch.setattr(FakeHarness, 'read', read)
    return found


def test_a_seat_whose_ledger_knows_zero_today_reads_no_record(seat, reads):
    account(seat)
    reads.clear()
    reads.passing.clear()
    today = watch.tokens_today(seat)
    assert (today.known, today.unmeasured) == (0, 0)
    assert reads == [], 'a counted zero reads no record'


def test_one_record_the_ledger_has_not_accounted_is_the_only_one_read(seat, reads, tmp_path):
    """The trace's seat: down, with 59 owned records, one of them empty and never accounted."""
    more(seat, tmp_path, 53)  # 58 records with turns, accounted
    account(seat)
    empty = seat.home / 'synthetic-empty.jsonl'
    empty.write_text('')  # an empty record, owned after the accounting pass: not accounted at its reader
    record_owner.register(seat.trusted, empty, 'fake')
    assert len(record_owner.records(seat, publish=False)) == 59
    reads.clear()
    reads.passing.clear()
    today = watch.tokens_today(seat)
    assert today.known == 0
    assert reads == [empty], 'the unaccounted record alone, never every record the seat owned'
    assert reads.passing == [True], 'read in passing: the record cache keeps no sweep'


def test_a_turn_of_today_in_a_record_not_yet_accounted_is_counted(seat, reads, monkeypatch):
    account(seat)
    monkeypatch.setattr(synthetic_record, 'now', lambda: datetime.now(timezone.utc))
    seat.writers[0].begin('synthetic new input', 'synthetic-model', 'high')
    seat.writers[0].end('synthetic new output')
    reads.clear()
    reads.passing.clear()
    today = watch.tokens_today(seat)
    assert reads == [seat.writers[0].path], 'the record not yet accounted, alone'
    day = datetime.now().date().isoformat()
    _, turns = FakeHarness().read(seat.writers[0].path)
    turn = [t for t in turns if (t.ended or t.started).astimezone().date().isoformat() == day]
    assert len(turn) == 1 and turn[0].tokens.total > 0
    assert today.known == turn[0].tokens.total, "exactly that turn's tokens: the ledger's zero holds none of today's"


def test_with_no_accounting_at_all_every_record_is_still_read(seat, reads):
    reads.clear()
    reads.passing.clear()
    assert watch.tokens_today(seat).known == 0
    assert sorted(reads) == sorted(writer.path for writer in seat.writers), 'nothing proves the zero: read as before'


def test_status_launch_evidence_matches_accounting_and_follows_the_next_preparation(seat, monkeypatch):
    records = [writer.path for writer in seat.writers]
    first = {'record': str(records[0]), 'at': '2026-01-03T00:00:00+00:00', 'pool': 'fake'}
    second = {**first, 'at': '2026-01-02T00:00:00+00:00', 'harness': 'fake', 'price': {'a': 1, 'b': 2}}
    other = {**first, 'record': str(records[1])}
    events = [first, other, second, {**first, 'harness': None, 'price': None},
              {**second, 'price': {'b': 2, 'a': 1.0}, 'extra': 'ignored'}]
    journal = seat.trusted / trusted_files.LAUNCHES
    original = ''.join(json.dumps(event) + '\n' for event in events)
    journal.write_text(original)
    account(seat)

    with ledger.Ledger.reading(seat.ship.runtime / 'ledger.sqlite') as book:
        seen = {}
        accounted = book.accounted

        def capture(record, evidence):
            seen[record] = json.loads(evidence)[3].encode()
            return accounted(record, evidence)

        monkeypatch.setattr(book, 'accounted', capture)
        assert watch.unaccounted_records(book, seat) == []
        assert seen == {record: owning_launch_evidence(events, str(record)).encode() for record in records}

        added = {**first, 'record': str(records[2])}
        journal.write_text(original + json.dumps(added) + '\n')
        seen.clear()
        assert [item.path for item in watch.unaccounted_records(book, seat)] == [records[2]]
        assert seen == {record: owning_launch_evidence([*events, added], str(record)).encode() for record in records}

        journal.write_text(original)
        monkeypatch.setattr(FakeHarness, 'stamp_extra',
                            lambda self, record: 'changed reader source' if record == records[1] else None,
                            raising=False)
        assert [item.path for item in watch.unaccounted_records(book, seat)] == [records[1]]


@pytest.mark.parametrize('missing', ['launch preparation', 'reader key'])
def test_uncertified_launch_or_reader_evidence_uses_the_ordinary_record_read(seat, reads, monkeypatch, missing):
    account(seat)
    reads.clear()
    reads.passing.clear()
    if missing == 'launch preparation':
        def unreadable(*args):
            raise OSError('launch evidence could not be read after ownership was read')

        monkeypatch.setattr(Provenance, 'prepare', unreadable)
    else:
        monkeypatch.setattr(admission_keys, 'readers', lambda admission: {})

    assert watch.tokens_today(seat) == ledger.Count()
    assert sorted(reads) == sorted(writer.path for writer in seat.writers)
    assert all(reads.passing)


def test_unreadable_launch_journal_marks_today_unmeasured(seat, reads):
    account(seat)
    reads.clear()
    (seat.trusted / trusted_files.LAUNCHES).write_bytes(b'\xff')

    assert watch.tokens_today(seat) == ledger.Count(0, 1)
    assert reads == []


def test_fallback_counts_each_record_and_releases_it_before_the_next_read(tmp_path, monkeypatch):
    day = date(2026, 1, 10)
    yesterday = datetime(2026, 1, 9, 23, 59).astimezone(timezone.utc)
    today = datetime(2026, 1, 10, 0, 1).astimezone(timezone.utc)
    tomorrow = datetime(2026, 1, 11, 0, 1).astimezone(timezone.utc)
    previous = []
    seen = []

    class Turns(list):
        """A turn list whose lifetime the next reader can check."""

    class Owned:
        def __init__(self, number):
            self.number = number

        def read(self):
            assert json_record._PASSING.get()
            assert all(reference() is None for reference in previous), 'the previous reading is still held'
            seen.append(self.number)
            if self.number in (3, 37):
                raise OSError('synthetic unreadable record')
            turns = Turns()
            if self.number != 4:  # an empty record between two populated records
                turns.extend([
                    Turn(1, yesterday, today, '', '', None, Tokens(1, 2, 3, 4, unmeasured=2)),
                    Turn(2, today, None, '', '', None, Tokens(written=5)),
                    Turn(3, today, tomorrow, '', '', None, Tokens(written=100, unmeasured=4)),
                    Turn(4, None, None, '', '', None, Tokens(written=200, unmeasured=8)),
                ])
            state = State(turns=None if self.number in (0, 2) else len(turns),
                          turn_open=None if self.number in (1, 2) else False)
            previous[:] = [ref(state), ref(turns), *(ref(turn) for turn in turns)]
            return state, turns

    items = [Owned(number) for number in range(67)]
    seat = SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path))
    monkeypatch.setattr(watch, 'date', SimpleNamespace(today=lambda: day))
    monkeypatch.setattr(ledger.Ledger, 'reading', staticmethod(lambda path: None))
    monkeypatch.setattr(record_owner, 'records', lambda seat: items)

    count = watch.tokens_today(seat)
    assert seen == list(range(67))
    assert all(reference() is None for reference in previous), 'the final reading is still held'
    assert count == ledger.Count(64 * 15, 64 * 2 + 3 + 2)
