"""A hand relaunch during a full job, with synthetic Pi sessions and an independent full replay."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_gate, hand_transcripts, record_location, record_owner, trusted_files
from quarterdeck.accounting_scope import global_equal, records
from quarterdeck.accounting_slices import Driver
from quarterdeck.ledger import Ledger
from .test_accounting_scoped_jobs import world  # noqa: F401
from .test_accounting_slices import finish, rows
from .test_accounting_stitched import ALPHA, BETA, fresh_start, full_then_retry, two_seats
from .test_hand_transcripts import retire, transcript, world as pi_hand


class RetryTrace:
    """Observe the two inventories and the exact readings passed to stitch, without recapturing any files."""

    def __init__(self, gate, monkeypatch):
        self.jobs = []
        configure = gate.configure

        def observe(service, inventory, scope):
            configure(service, inventory, scope)
            p = gate.partitions
            self.jobs.append((gate.job_scope, p.read.copy(), p.owners.copy()))
            if scope is not None:
                # add_retry appends to this list before stitch takes the pending job and clears it.
                self.readings = p.pending['readings']
                self.scopes = p.pending['scopes']

        monkeypatch.setattr(gate, 'configure', observe)

    def check(self, paths, patterns, *, retry, kept):
        (full_scope, collected, first), (requested, reread, last) = self.jobs
        full, scoped = self.readings
        assert full_scope is None and requested == reread == {retry}
        assert collected == kept | {retry} and full[2] == kept and scoped[2] == reread
        assert full[4] and not scoped[4]
        assert len(self.scopes) == 2 and all(set(scope) == collected for scope in self.scopes)
        readings = (*full[:2], *scoped[:2])
        self.files = [dict(r.inputs[0]) for r in readings]
        self.records = [records(r) for r in readings]
        names = {ALPHA: 'A', BETA: 'B', 'hand': 'H'}

        def seats(group):
            return ''.join(sorted(names.get(name, '?') for name in group)) or '-'

        keys = {label + suffix: str(path) + tail for label, path in paths.items()
                for suffix, tail in (('', ''), ('w', '-wal'))}
        actual = {}
        evidence = [f'read={seats(collected)}/{seats(reread)}', f'kept={seats(full[2])}/{seats(scoped[2])}']
        for label, key in keys.items():
            # A dash is an unwatched key, zero a watched absence. Number each distinct present stamp per key.
            stamps = {None: '0'}
            actual[label] = ''.join(stamps.setdefault(row[key], str(len(stamps))) if key in row else '-'
                                    for row in self.records)
            owners = '/'.join(seats(index.get(key, ())) for index in (first, last))
            evidence.append(f'{label}={actual[label]},{owners}')
        detail = ' '.join(evidence)
        assert actual == patterns, detail
        for reading, files, row in zip(readings, self.files, self.records):
            assert not reading.young and not set(row).difference(keys.values()), detail
            assert all(str(path.parent) not in files for path in paths.values()), detail
            classes = dict(reading.classes)
            assert all(classes[key] == ('-wal' if key.endswith('-wal') else 'record') for key in row), detail
        return detail


def require_stitch(proof, detail):
    if proof['stitched'] != 1:
        refusal = ','.join(proof.get('stitch-refused', ())) or 'unknown'
        pytest.fail(f'stitch={refusal} {detail}', pytrace=False)


def relaunch(hand):
    seat = hand.seat
    at = datetime.fromtimestamp(hand.now, timezone.utc) + timedelta(seconds=4)
    record = transcript(seat.home, 'later', 'pi', at)
    launched = at - timedelta(seconds=1)
    with (seat.trusted / trusted_files.LAUNCHES).open('a') as stream:
        stream.write(json.dumps(dict(record=str(record), at=launched.isoformat(), pool='local', harness='pi')) + '\n')
    record_owner.register(seat.trusted, record, 'pi')
    seat.launched().at = launched.isoformat()
    seat.record = lambda: record


@pytest.mark.parametrize('retirement', ['none', 'before-full', 'between-jobs'])
def test_hand_retry_covers_the_joined_record_across_retirement(tmp_path, monkeypatch, retirement):
    hand = pi_hand(tmp_path, monkeypatch)
    svc, seat = hand.svc, hand.seat
    seat.pool = svc.ship.pools['local']
    svc.ship.file.write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    svc.publish_accounting_health = lambda **kwargs: None
    svc.heartbeat = lambda: None
    # These generated sessions have no open reader. Age every gate observation beyond the filesystem tick.
    monkeypatch.setattr(hand_transcripts, 'opened', lambda *args: False)
    monkeypatch.setattr(accounting_gate, 'time', SimpleNamespace(
        time_ns=lambda: time.time_ns() + 10_000_000_000, monotonic=time.monotonic))

    class Relaunch(Driver):
        def start(self, service):
            started = super().start(service)
            if self.job == 1:
                relaunch(hand)
            return started

    svc.account_driver = driver = Relaunch()
    trace = RetryTrace(driver.gate, monkeypatch)
    try:
        if retirement == 'before-full':
            assert retire(hand) == 1
        finish(driver, svc)
        assert driver.scope is None and driver.retry_seats == {seat.name}
        assert not driver.active and not svc.ledger.catching_up()
        if retirement == 'between-jobs':
            assert retire(hand) == 1
        physical = record_location.resolve(hand.record)
        assert physical == (hand.record if retirement == 'none' else record_location.destination(hand.record))
        finish(driver, svc)
        assert driver.scope == {seat.name} and not driver.invalid and driver.full_continuation is None
        logical = {str(p) for p in (hand.record, hand.current, seat.record())}
        assert {path for item in driver.seats for path, *_ in item['sources']} == logical
        assert sorted(svc.ledger.db.execute('SELECT record FROM turns')) == [(p,) for p in sorted(logical)]
        replayed = rows(svc.ledger)
        proof = driver.gate.previous
        detail = retirement
        if retirement == 'between-jobs':
            detail = trace.check(dict(L=hand.record, R=physical, C=hand.current, N=seat.record()),
                                 dict(L='11--', Lw='00--', R='--11', Rw='--00',
                                      C='1111', Cw='0000', N='--11', Nw='--00'),
                                 retry=seat.name, kept=set())
            # The rename can change ctime. Device, inode, mode, size and mtime must follow the file.
            assert trace.records[1][str(hand.record)][:5] == trace.records[2][str(physical)][:5], detail
        driver.close()
        svc.ledger.close()
        svc.ledger = Ledger(tmp_path / 'independent.sqlite')
        svc.ledger.begin_catchup(svc.accounting_epoch)
        svc.read_marks.clear()
        svc.account_records(process_table={})
        assert not svc.ledger.catching_up()
        assert replayed == rows(svc.ledger)
        require_stitch(proof, detail)
    finally:
        driver.close()
        svc.ledger.close()


@pytest.mark.parametrize('suffix', ['', '-wal'], ids=['file', 'wal'])
def test_only_the_retained_record_or_its_wal_changes_during_the_full_job(world, monkeypatch, suffix):
    e = world
    logical = e.paths[ALPHA].parent / 'sessions' / 'earlier.jsonl'
    kept = record_location.destination(logical)
    kept.parent.mkdir(parents=True)
    kept.write_text('synthetic retained record')
    e.inventory[0]['sources'].append((str(logical), 'pi', None, False))
    e.db.execute('INSERT INTO turns VALUES (?,?)', (str(logical), ALPHA))
    e.db.commit()
    target = Path(str(kept) + suffix)
    trace = RetryTrace(e.gate, monkeypatch)
    full_then_retry(e, during_full=[lambda: target.write_text('changed synthetic input')])
    detail = trace.check(dict(L=logical, R=kept, A=e.paths[ALPHA], B=e.paths[BETA]),
                         dict(L='----', Lw='----', R='1111' if suffix else '1222', Rw='0111' if suffix else '0000',
                              A='1222', Aw='0000', B='1111', Bw='0000'), retry=ALPHA, kept={BETA})
    first, last, before, after = trace.files
    readers = str(trusted_files.folder(e.runtime, ALPHA) / trusted_files.READERS)
    assert not (first.keys() ^ last.keys()) and all(row == last for row in (before, after)), detail
    changed = {key for key in first if first[key] != last[key]}
    assert not changed.symmetric_difference({readers, str(e.paths[ALPHA]), str(target)}), detail
    full, retry = trace.readings
    assert global_equal(full[0], full[1], full[3], {readers}), detail
    assert global_equal(full[1], retry[0]) and global_equal(retry[0], retry[1], retry[3]), detail
    require_stitch(e.gate.previous, detail)
    assert not e.gate.allowed(e.service), 'the retry read the settled input'


def observations(e, change):
    """Keep the gate's actual four readings, including ones it rejects."""
    pending = []
    full_then_retry(e, during_full=[change], between=[lambda: pending.append(e.gate.partitions.pending)])
    full, retry = pending[0]['readings']
    assert full[2] == {BETA} and retry[2] == {ALPHA}
    return [records(reading) for reading in (*full[:2], *retry[:2])]


def refused(e, target):
    p = e.gate.partitions
    assert p.dirty_owner(str(target)) is None
    assert p.refusal == ['record-owner'] and p.baseline is None
    assert e.gate.allowed(e.service) and e.gate.scope is None


@pytest.mark.parametrize('case', ['unique', 'new', 'unlisted-retained', 'shared', 'retired-seat', 'unknown'])
def test_only_one_job_can_mark_the_record_and_its_absent_wal(world, case):
    e = world
    path = e.paths[ALPHA].parent / 'earlier.jsonl'
    physical = record_location.destination(path) if case == 'unlisted-retained' else path
    physical.parent.mkdir(parents=True, exist_ok=True)
    source = (str(path), 'pi', None, False)
    if case != 'new':
        physical.write_text('synthetic source')
        e.gate.records.add(str(path))
    if case in ('unique', 'shared'):
        e.inventory[0]['sources'].append(source)
    if case == 'shared':
        e.inventory[1]['sources'].append(source)
    if case == 'retired-seat':
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(path), 'former-seat'))
        e.db.commit()

    def change():
        if case == 'unknown':
            path.write_text('changed synthetic source')
        if case == 'new':
            path.write_text('new synthetic source')
            e.inventory[0]['sources'].append(source)  # discovered by the retry

    first, last, before, after = observations(e, change)
    key, wal = str(physical), str(physical) + '-wal'
    assert before[key] == after[key] and before[wal] is after[wal] is None
    if case == 'new':
        assert {key, wal}.isdisjoint(first.keys() | last.keys())
    else:
        assert first[wal] is last[wal] is None
        assert (first[key] == last[key]) == (case != 'unknown')
    p = e.gate.partitions
    if case in ('shared', 'retired-seat', 'unknown'):
        # Even unchanged files and absent WALs lack coverage for split or retired owners.
        refused(e, key)
        assert p.dirty_owner(wal) is None
    else:
        assert e.gate.previous['stitched'] == 1 and not e.gate.allowed(e.service)
        assert p.marks[key] == after[key] and p.marks[wal] is None
        owner = None if case == 'unlisted-retained' else ALPHA
        assert p.dirty_owner(key) == p.dirty_owner(wal) == owner


@pytest.mark.parametrize('case', ['steady', 'sibling', 'missing-parent', 'target-appears', 'replaced',
                                 'shared-parent', 'unknown'])
def test_a_missing_session_dates_its_absence_by_its_parent(world, case):
    e = world
    directory = e.paths[ALPHA].parent / 'sessions'
    if case != 'missing-parent':
        directory.mkdir()
        os.utime(directory, (1, 1))  # distinguish a sibling created in the same filesystem tick
    path = directory / 'missing.jsonl'
    e.gate.records.add(str(path))
    if case != 'unknown':
        e.inventory[0]['sources'].append((str(path), 'pi', None, False))
    other = directory / 'another-missing.jsonl'
    if case == 'shared-parent':
        e.inventory[1]['sources'].append((str(other), 'pi', None, False))

    def change():
        if case == 'target-appears':
            path.write_text('synthetic session')
        elif case == 'replaced':
            directory.rename(directory.with_name('previous'))
            directory.mkdir()
        elif case != 'steady':
            directory.mkdir(exist_ok=True)
            (directory / 'later.jsonl').write_text('synthetic sibling')

    first, last, before, after = observations(e, change)
    parent, key = str(directory), str(path)
    p = e.gate.partitions
    assert first[key] is None and last[key] == before[key] == after[key]
    assert (after[key] is not None) == (case == 'target-appears')
    assert p.dirty_owner(key) == (None if case == 'unknown' else ALPHA)
    if case == 'shared-parent':
        assert p.dirty_owner(str(other)) == BETA and after[str(other)] is None
    if case == 'steady':
        assert first[parent] == p.marks[parent] == after[parent] and p.marks[key] is None
        assert not e.gate.allowed(e.service)
        return
    if case == 'target-appears':
        assert parent in first and all(parent not in reading for reading in (last, before, after))
    else:
        assert first[parent] != last[parent] == before[parent] == after[parent]
        if case == 'replaced':
            assert first[parent][:2] != last[parent][:2]
    refused(e, parent)


@pytest.mark.parametrize('case', ['complete', 'reset', 'mixed', 'incomplete', 'refused'])
def test_the_continuation_and_the_announcement_are_separate_decisions(tmp_path, monkeypatch, case):
    """An empty continuation, a cleared progress row and a certificate prove different things."""
    svc, hand, _ = two_seats(tmp_path, monkeypatch)
    events = []
    svc.log = lambda event, **data: events.append(event)
    epoch = svc.accounting_epoch

    class Retry(Driver):
        def collect(self, service):
            if case == 'incomplete' and self.scope is not None:
                return  # as when the guard skipped the retry's only seat
            yield from super().collect(service)

        def start(self, service):
            if case == 'mixed' and self.scope is not None:
                service.accounting_epoch = {'synthetic': 'different'}
            try:
                started = super().start(service)
            finally:
                service.accounting_epoch = epoch
            if self.job == 1 or (case == 'reset' and self.job == 2):
                fresh_start(hand)
            return started

    driver = Retry()
    try:
        finish(driver, svc)
        assert driver.invalid == {hand.name} and driver.retry_seats == {hand.name}
        assert svc.ledger.catching_up() and 'accounting-caught-up' not in events
        if case == 'refused':
            with svc.ship.file.open('a') as stream:
                stream.write('# changed settings\n')
        finish(driver, svc)
        if case == 'reset':
            assert driver.retry_seats == {hand.name} and svc.ledger.catching_up()
            assert 'accounting-caught-up' not in events
            finish(driver, svc)
        assert driver.scope == {hand.name} and driver.full_continuation is None
        assert not svc.ledger.catching_up()
        assert driver.gate.previous['stitched'] == int(case != 'refused')
        if case == 'mixed':
            assert driver.epoch_mixed == driver.full_generation
            assert svc.ledger.db.execute('SELECT * FROM accounting_completion').fetchall() == []
        if case == 'incomplete':
            assert hand.name not in driver.gate.partitions.certified
            assert driver.gate.allowed(svc) and driver.gate.scope == {hand.name}
        if case == 'refused':
            assert driver.gate.previous['stitch-refused'] == ['settings']
        assert 'accounting-caught-up' not in events and driver.announce
        driver.gate.reject()
        finish(driver, svc)
        assert driver.scope is None and not driver.invalid
        assert events.count('accounting-caught-up') == 1
    finally:
        driver.close()
        svc.ledger.close()
