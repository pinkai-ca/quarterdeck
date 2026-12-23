"""Only a proved absence in a complete retry can cover a directory stamp. Synthetic inputs only."""

from pathlib import Path
import os
import time
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_gate, record_owner
from quarterdeck.accounting_scope import completed_join
from quarterdeck.accounting_slices import Driver
from quarterdeck.ledger import NEW_LOSS
from .test_accounting_hand_continuity import relaunch
from .test_accounting_retained_owners import require_full, session
from .test_accounting_scoped_jobs import change, world  # noqa: F401
from .test_accounting_slices import finish
from .test_accounting_stitched import ALPHA, BETA, fresh_start, full_then_retry
from .test_hand_transcripts import world as pi_hand


@pytest.mark.parametrize('case', [
    'complete', 'discovery-only', 'extra-source', 'two-absences', 'missing-wal', 'joined-wal',
    'older-changed', 'prior-checkpoint', 'retry-reset', 'transient', 'dropped-child',
])
def test_directory_proof_needs_the_actual_join_and_complete_inventory(tmp_path, monkeypatch, case):
    hand = pi_hand(tmp_path, monkeypatch)
    svc, seat = hand.svc, hand.seat
    seat.pool = svc.ship.pools['local']
    svc.ship.file.write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    svc.publish_accounting_health = lambda **kwargs: None
    svc.heartbeat = lambda: None
    monkeypatch.setattr(accounting_gate, 'time', SimpleNamespace(
        time_ns=lambda: time.time_ns() + 10_000_000_000, monotonic=time.monotonic))
    missing = hand.current.with_name('missing.jsonl')
    later = hand.current.with_name('later.jsonl')
    directory = str(missing.parent)

    class Cycle(Driver):
        def start(self, service):
            if self.scope is not None:
                item, = self.seats
                if case == 'discovery-only':
                    item['record'] = str(hand.current)
                elif case == 'transient':
                    item['sources'] = [(path, reader, reason, transient or path == str(missing))
                                       for path, reader, reason, transient in item['sources']]
                elif case == 'dropped-child':
                    item['sources'] = [row for row in item['sources'] if row[0] != str(missing)]
            started = super().start(service)
            if self.job == 1:
                relaunch(hand)
                if case == 'extra-source':
                    extra = later.with_name('second.jsonl')
                    extra.write_bytes(later.read_bytes())
                    record_owner.register(seat.trusted, extra, 'pi')
                elif case == 'joined-wal':
                    Path(str(later) + '-wal').write_bytes(b'synthetic')
                elif case == 'older-changed':
                    os.utime(hand.current, (1, 1))
            elif self.job == 2 and case == 'retry-reset':
                fresh_start(seat)
            return started

    svc.account_driver = driver = Cycle()
    try:
        record_owner.register(seat.trusted, missing, 'pi')
        if case == 'two-absences':
            record_owner.register(seat.trusted, missing.with_name('other.jsonl'), 'pi')
        elif case == 'missing-wal':
            Path(str(missing) + '-wal').write_bytes(b'synthetic')
        elif case == 'prior-checkpoint':
            with svc.ledger.record_pass() as book:
                book.mark_accounted(later, 'older checkpoint')
        os.utime(missing.parent, (1, 1))
        finish(driver, svc)
        assert driver.retry_seats == {seat.name}
        gate = driver.gate
        p = gate.partitions
        pending = p.pending
        finish(driver, svc)
        if case == 'retry-reset':
            assert driver.retry_seats == {seat.name} and p.pending is pending
            finish(driver, svc)
        assert driver.scope == {seat.name} and not driver.invalid and not svc.ledger.catching_up()
        assert p.pending is None and p.dirty_owner(directory) is None
        assert all((directory, str(missing)) in r.absences
                   for before, after, *_ in pending['readings'] for r in (before, after))
        refused = [fields for event, fields in hand.logs if event == 'accounting-stitch-refused']
        if case == 'complete':
            assert gate.previous['stitched'] == 1 and not refused and not p.refusal_counts
            assert p.marks[directory] and not gate.allowed(svc)
            os.utime(missing.parent, (2, 2))
            assert gate.allowed(svc) and gate.scope is None
        else:
            assert p.refusal == ['record-owner'] and p.baseline is None
            assert gate.previous['record-owner-counts'] == {'dirty-parent': 1}
            assert refused == [dict(classes=['record-owner'], counts={'dirty-parent': 1})]
            assert gate.allowed(svc) and gate.scope is None
    finally:
        driver.close()
        svc.ledger.close()


@pytest.mark.parametrize('case', ['complete', 'no-checkpoint', 'unread', 'loss', 'different-seat',
                                  'wrong-time', 'error', 'missing-notice'])
def test_retry_needs_committed_evidence_for_both_records(tmp_path, monkeypatch, case):
    hand = pi_hand(tmp_path, monkeypatch)
    seat, book = hand.seat, hand.svc.ledger
    try:
        missing = hand.current.with_name('absent.jsonl')
        record_owner.register(seat.trusted, missing, 'pi')
        relaunch(hand)
        hand.svc.account_records(process_table={})
        joined, at = seat.record(), seat.launched().at
        assert completed_join(book, seat.name, str(missing), str(joined), at)
        if case == 'no-checkpoint':
            with book.record_pass() as writing:
                writing.mark_accounted(joined, None)
        elif case == 'unread':
            book.mark_unread_span(joined, seat.name, 'local', 2, 1, at)
        elif case == 'loss':
            book.mark_record(missing, seat.name, 'local', 'new loss', evidence=NEW_LOSS)
        elif case == 'different-seat':
            with book.db:
                book.db.execute('UPDATE records SET seat=? WHERE record=?', ('other', str(missing)))
        elif case == 'wrong-time':
            at = '2000-01-01T00:00:00+00:00'
        elif case == 'error':
            book.mark_record(joined, seat.name, 'local', 'synthetic error')
        elif case == 'missing-notice':
            book.mark_record(missing, seat.name, 'local', None)
        assert completed_join(book, seat.name, str(missing), str(joined), at) == (case == 'complete')
    finally:
        book.close()


def check_counts(e, logged, expected, claims=None):
    require_full(e)
    fields = dict(classes=['record-owner'], counts=expected)
    if claims is not None:
        fields['claims'] = claims
        assert e.gate.previous['claim-counts'] == e.gate.decision['claim-counts'] == claims
    assert logged == [('accounting-stitch-refused', fields)]
    assert e.gate.previous['record-owner-counts'] == expected
    assert list(e.gate.partitions.refusal_counts) == sorted(expected)
    assert all(type(value) is int for value in e.gate.partitions.refusal_counts.values())


@pytest.mark.parametrize('case', ['conflict', 'lost', 'rebound', 'combined'])
def test_retained_refusal_counts_report_each_failed_condition(world, case):
    e = world
    logged = []
    e.service.log = lambda event, **fields: logged.append((event, fields))
    logical, physical = session(e, retired=case != 'rebound')
    between, retry, expected = [], [], {}
    if case in ('conflict', 'combined'):
        e.inventory[1]['sources'].append((str(physical), 'pi', None, False))
        expected['binding-conflict'] = 1
    if case == 'lost':
        between.append(lambda: logical.write_text('returned'))
        expected['binding-lost'] = 1
    if case == 'rebound':
        retry.append(lambda: logical.rename(physical))
        expected['retry-rebound'] = 1
    if case == 'combined':
        other = logical.with_name('other.jsonl')
        physical.with_name(other.name).write_text('another retained file')
        e.inventory[0]['sources'].append((str(other), 'pi', None, False))
        retry.append(lambda: other.write_text('returned'))
        expected.update({'binding-lost': 1, 'retry-rebound': 1})
    full_then_retry(e, between=between, during_retry=retry)
    check_counts(e, logged, expected)


@pytest.mark.parametrize('reverse', [False, True])
def test_every_unroutable_key_counts_once_even_after_an_earlier_refusal(world, reverse):
    e = world
    logged = []
    e.service.log = lambda event, **fields: logged.append((event, fields))
    home = e.paths[ALPHA].parent
    # The omitted seat is still declared. Its two keys must remain unroutable.
    e.service.ship.seats = dict.fromkeys([*e.service.ship.seats, 'former'])
    retired = home / 'retired'
    retired.write_text('old')
    unlisted = home / 'unknown'
    unlisted.write_text('old')
    e.gate.records.update((str(unlisted), str(home / 'absent')))
    e.inventory[1]['sources'].append(e.inventory[0]['sources'][0])
    e.db.execute('INSERT INTO turns VALUES (?,?)', (str(retired), 'former'))
    e.db.commit()
    os.utime(home, (1, 1))
    if reverse:
        e.inventory.reverse()
    full_then_retry(e, during_full=[lambda: change(unlisted), lambda: (home / 'sibling').touch()])
    # File and WAL are both unmarkable for a split owner and for a former owner.
    check_counts(e, logged, {'dirty-parent': 1, 'dirty-unlisted': 1, 'dirty-split': 2, 'dirty-outside': 2,
                             'history-initial-missing': 1},
                 {'retired-record': 0, 'retired-wal': 0, 'mixed-record': 0, 'mixed-wal': 0,
                  'outside-record': 1, 'outside-wal': 1})
    e.db.execute('DELETE FROM turns WHERE record=?', (str(retired),))
    e.db.commit()
    if reverse:
        e.inventory.reverse()
    e.inventory[1]['sources'].pop()
    full_then_retry(e)
    assert e.gate.previous['stitched'] == 1 and not e.gate.partitions.refusal_counts
    assert 'record-owner-counts' not in e.gate.previous


@pytest.mark.parametrize('case', ['unique', 'wal-alias', 'mixed', 'withdrawn', 'duplicate'])
def test_retry_keeps_direct_source_evidence_separate_from_turn_and_wal_claims(world, case):
    e = world
    direct = str(e.paths[ALPHA])
    joined = str(e.paths[ALPHA].with_name('joined'))
    sources = e.inventory[0]['sources']
    if case == 'wal-alias':
        sources.append((direct + '-wal', 'fake', None, False))
    if case == 'mixed':
        e.inventory[1]['sources'].append(sources[0])
    if case == 'duplicate':
        sources.append(sources[0])
    assert e.begin()
    p = e.gate.partitions
    first, origin = p.owners, p.sources
    if case == 'withdrawn':
        sources.clear()  # its turn row continues to claim it
    sources.append((joined, 'fake', None, False))
    e.gate.configure(e.service, [e.inventory[0]], {ALPHA})
    keys = {path for path in first.keys() | p.owners.keys() if Path(path).parent == e.paths[ALPHA].parent}
    pending = dict(sources=origin, owners=[first, p.owners])
    assert p.same_reader(pending, keys, ALPHA, joined) == (case == 'unique')


def test_admission_cannot_relabel_an_existing_watch_as_a_directory_only(world):
    e = world
    parent = e.paths[ALPHA].parent
    missing = parent / 'missing'
    e.gate.begin(e.service, [str(parent)])
    assert e.gate.confirm(e.service, [str(missing)])
    assert not e.gate.started.absences
    e.gate.begin(e.service)
    assert not e.gate.started.absences
