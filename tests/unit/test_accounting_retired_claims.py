"""Synthetic ledger history across a full accounting job and its continuation."""

from pathlib import Path

import pytest

from quarterdeck import ledger, trusted_files
from quarterdeck.accounting_gate import BACKSTOP

from . import test_accounting_stitched as stitched
from .test_accounting_scoped_jobs import change, scopes_of, world  # noqa: F401
from .test_accounting_stitched import ALPHA, BETA, full_then_retry


FORMER = 'ordinary-former'


def history(e):
    """One logical record outside both inventories. Its name says nothing about its owner."""
    e.service.ship.seats = dict.fromkeys(e.service.ship.seats)
    path = e.runtime / 'historical-input'
    path.write_text('Earlier synthetic input.\n')
    e.db.execute('INSERT INTO turns VALUES (?,?)', (str(path), FORMER))
    e.db.commit()
    assert ledger.SourceSeats(e.runtime, e.service.ship.seats).retired(e.db, str(path))
    return path


def test_complete_retry_keeps_the_same_stable_historical_claim_as_an_ordinary_full_job(world):
    e = world
    path = history(e)
    record = str(path)
    wal = record + '-wal'
    assert e.begin()
    e.finish()
    p = e.gate.partitions
    assert e.gate.completed is not None and p.baseline is not None
    assert p.marks[record] is not None and p.marks[wal] is None
    original = {key: p.marks[key] for key in (record, wal)}
    assert not e.gate.allowed(e.service)

    _, end = full_then_retry(e)

    assert e.gate.previous['stitched'] == 1, e.gate.previous
    assert p.baseline is not None and p.pending is None and p.due == end + BACKSTOP
    assert {key: p.marks[key] for key in original} == original
    assert p.record_owners(record) == p.record_owners(wal) == {FORMER}
    assert FORMER not in p.seats and not p.dirty
    assert e.db.execute('SELECT seat FROM turns WHERE record=?', (record,)).fetchall() == [(FORMER,)]
    assert not e.gate.allowed(e.service)
    change(path)
    assert e.gate.allowed(e.service) and e.gate.scope is None


@pytest.mark.parametrize('case', [
    'mixed', 'second-owner', 'declared', 'skipped', 'partial-retry', 'marker', 'identity', 'epoch', 'scope',
    'wal-source', 'wal-claim', 'same-owner-alias', 'record', 'wal', 'replace', 'stale', 'moved', 'dropped',
])
def test_complete_retry_refuses_uncertain_or_changed_history(world, case, monkeypatch):
    e = world
    path = history(e)
    wal = Path(str(path) + '-wal')
    former = trusted_files.make(e.runtime, FORMER)
    full, between, retry = [], [], []
    if case == 'mixed':
        e.inventory[1]['sources'].append((str(path), 'fake', None, False))
    elif case == 'second-owner':
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(path), 'ordinary-other'))
    elif case == 'declared':
        e.service.ship.seats[FORMER] = None
    elif case == 'skipped':
        # A declared, resolved seat was missing from the full collection.
        e.db.execute('UPDATE turns SET seat=? WHERE record=?', (BETA, str(path)))
        e.db.execute('DELETE FROM turns WHERE record=?', (str(e.paths[BETA]),))
        e.inventory.pop(1)
    elif case == 'marker':
        (former / trusted_files.LAUNCH).write_text('{}')
    elif case == 'identity':
        retry.append(lambda: (former / trusted_files.READERS).write_text('Changed binding.'))
    elif case == 'scope':
        def change_scope():
            monkeypatch.setattr(stitched, 'scopes_of', lambda gate: {**scopes_of(gate), BETA: 'new-scope'})
        between.append(change_scope)
    elif case == 'epoch':
        between.append(lambda: setattr(e.service, 'accounting_epoch', 'another-engine'))
    elif case == 'wal-source':
        e.inventory[1]['sources'].append((str(wal), 'fake', None, False))
    elif case in ('wal-claim', 'same-owner-alias'):
        owner = ALPHA if case == 'wal-claim' else FORMER
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(wal), owner))
    elif case == 'record':
        between.append(lambda: change(path))
    elif case == 'wal':
        retry.append(lambda: wal.write_text('New WAL.'))
    elif case == 'replace':
        replacement = path.with_suffix('.new')
        replacement.write_bytes(path.read_bytes())
        between.append(lambda: replacement.replace(path))
    elif case in ('stale', 'moved', 'dropped'):
        def revise_claim():
            # Count the job's own write so the SQL revision barrier alone cannot save the stitch.
            before = e.db.total_changes
            if case != 'moved':
                e.db.execute('DELETE FROM turns WHERE record=?', (str(path),))
            else:
                e.db.execute('UPDATE turns SET seat=? WHERE record=?', ('ordinary-other', str(path)))
            e.db.commit()
            e.gate.own(before, e.db.total_changes)
        (full if case == 'dropped' else retry).append(revise_claim)
    e.db.commit()
    full_then_retry(e, during_full=full, between=between, during_retry=retry, retry_read=case != 'partial-retry')
    p = e.gate.partitions
    assert e.gate.previous['stitched'] == 0 and e.gate.previous['stitch-refused']
    assert p.baseline is None and p.pending is None and not p.marks
    assert e.gate.allowed(e.service) and e.gate.scope is None
