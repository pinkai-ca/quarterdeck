"""Synthetic ledger history across a full accounting job and its continuation."""

import json
from pathlib import Path

import pytest

from quarterdeck import ledger, seat, trusted_files
from quarterdeck.accounting_gate import BACKSTOP

from . import test_accounting_stitched as stitched
from .test_accounting_scoped_jobs import change, scopes_of, world  # noqa: F401
from .test_accounting_stitched import ALPHA, BETA, full_then_retry


FORMER = 'ordinary-former'


@pytest.fixture(autouse=True)
def historical_scope(monkeypatch):
    """Give the child a comparison digest for history without adding a seat to its inventory."""
    monkeypatch.setattr(stitched, 'scopes_of', lambda gate: {**scopes_of(gate), FORMER: 'earlier-scope'})


def marker(e, monkeypatch, *, start='1200', state='absent'):
    """Exercise the local launch format and supply only generated process observations."""
    launch = dict(pane='%30', pid=4000012, at='2001-02-03T04:05:06+00:00', pool='ordinary-pool',
                  resume=None, argv=['fake'], version=None, harness='fake', start=start)
    path = trusted_files.make(e.runtime, FORMER) / trusted_files.LAUNCH
    path.write_text(json.dumps(launch))
    assert seat.parse_launch(path.read_text(), FORMER) == launch
    proc = Path(f"/proc/{launch['pid']}/stat")
    read = Path.read_text
    observed = []
    status = dict(state=state)

    def generated(file, *args, **kwargs):
        if file != proc:
            return read(file, *args, **kwargs)
        observed.append(e.clock.mono)
        if status['state'] == 'absent':
            raise FileNotFoundError
        if status['state'] == 'unknown':
            raise PermissionError
        if status['state'] == 'malformed':
            return 'incomplete'
        ticks = '1200' if status['state'] == 'live' else '1300'
        return f"{launch['pid']} (synthetic) S " + '0 ' * 18 + ticks + ' 0' * 30

    monkeypatch.setattr(Path, 'read_text', generated)
    return path, status, observed


def history(e, *, folder=False):
    """One logical record outside both inventories. Its name says nothing about its owner."""
    e.service.ship.seats = dict.fromkeys(e.service.ship.seats)
    parent = e.runtime
    if folder:
        parent = e.runtime / 'seats' / FORMER / 'home'
        parent.mkdir(parents=True)
    path = parent / 'historical-input'
    path.write_text('Earlier synthetic input.\n')
    e.db.execute('INSERT INTO turns VALUES (?,?)', (str(path), FORMER))
    e.db.commit()
    # This existing ledger predicate deliberately keeps its stricter folder rule.
    assert ledger.SourceSeats(e.runtime, e.service.ship.seats).retired(e.db, str(path)) is (not folder)
    return path


@pytest.mark.parametrize('case', ['no-folder', 'folder', 'absent', 'reused'])
def test_complete_retry_keeps_the_same_stable_historical_claim_as_an_ordinary_full_job(world, case, monkeypatch):
    e = world
    path = history(e, folder=case != 'no-folder')
    observed = []
    if case in ('absent', 'reused'):
        launch, _, observed = marker(e, monkeypatch, state=case)
        original_launch = launch.read_bytes()
    record = str(path)
    wal = record + '-wal'
    assert e.begin()
    e.finish()
    p = e.gate.partitions
    assert e.gate.completed is not None and p.baseline is not None
    assert p.marks[record] is not None and p.marks[wal] is None
    original = {key: p.marks[key] for key in (record, wal)}
    assert not e.gate.allowed(e.service)

    observed.clear()
    start, end = full_then_retry(e)

    assert e.gate.previous['stitched'] == 1, e.gate.previous
    if case in ('absent', 'reused'):
        assert start in observed and end in observed
        assert launch.read_bytes() == original_launch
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
    'missing-scope', 'historical-scope', 'unknown-declaration', 'new-declaration',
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
    elif case == 'unknown-declaration':
        e.service.ship.seats = list(e.service.ship.seats)  # iterable but no valid declaration mapping
    elif case == 'new-declaration':
        retry.append(lambda: e.service.ship.seats.update({FORMER: None}))
    elif case == 'skipped':
        # A declared, resolved seat was missing from the full collection.
        e.db.execute('UPDATE turns SET seat=? WHERE record=?', (BETA, str(path)))
        e.db.execute('DELETE FROM turns WHERE record=?', (str(e.paths[BETA]),))
        e.inventory.pop(1)
    elif case == 'marker':
        (former / trusted_files.LAUNCH).write_text('{}')
    elif case == 'identity':
        retry.append(lambda: (former / trusted_files.READERS).write_text('Changed binding.'))
    elif case in ('scope', 'missing-scope', 'historical-scope'):
        original = stitched.scopes_of
        def change_scope():
            if case == 'missing-scope':
                monkeypatch.setattr(stitched, 'scopes_of', scopes_of)
            else:
                name = BETA if case == 'scope' else FORMER
                monkeypatch.setattr(stitched, 'scopes_of', lambda gate: {**original(gate), name: 'new-scope'})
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
    if case == 'scope':
        assert e.gate.previous['stitched'] == 1
        assert e.gate.partitions.marks[str(path)]
        assert e.gate.partitions.dirty_seats == {BETA}
        assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
        return
    refused(e)


def refused(e):
    p = e.gate.partitions
    assert e.gate.previous['stitched'] == 0 and e.gate.previous['stitch-refused']
    assert p.baseline is None and p.pending is None and not p.marks
    assert e.gate.allowed(e.service) and e.gate.scope is None


@pytest.mark.parametrize('case', [
    'live', 'unknown', 'malformed', 'missing-start', 'bad-start', 'unreadable-marker', 'changed-marker',
    'lost-marker', 'late-marker', 'unknown-at-start', 'unknown-at-end', 'live-at-start', 'live-at-end',
])
def test_local_launch_proof_must_hold_at_both_ends(world, case, monkeypatch):
    e = world
    history(e, folder=True)
    start = {'missing-start': None, 'bad-start': 'unknown'}.get(case, '1200')
    state = case.removesuffix('-at-start')
    if state not in ('live', 'unknown', 'malformed'):
        state = 'absent'
    path, status, _ = marker(e, monkeypatch, start=start, state=state)
    full, retry = [], []
    if case == 'unreadable-marker':
        path.write_bytes(b'\xff')
    elif case == 'changed-marker':
        retry.append(lambda: path.write_text(path.read_text().replace('1200', '1400')))
    elif case == 'lost-marker':
        retry.append(path.unlink)
    elif case == 'late-marker':
        raw = path.read_bytes()
        path.unlink()
        retry.append(lambda: path.write_bytes(raw))
    elif case.endswith('-at-start'):
        full.append(lambda: status.update(state='absent'))
    elif case.endswith('-at-end'):
        retry.append(lambda: status.update(state=case.removesuffix('-at-end')))
    full_then_retry(e, during_full=full, during_retry=retry)
    refused(e)
