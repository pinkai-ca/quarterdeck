"""Real native readers and planner child: scoped rows equal a frozen full job."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import time

import pytest

from quarterdeck import accounting_gate, post, record_owner, ship as shipmod, trusted_files
from quarterdeck.accounting_slices import Driver
from quarterdeck.harness import synthetic_record
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.harness.synthetic_record import ClaudeShape
from quarterdeck.ledger import Ledger
from quarterdeck.service import Service
from .test_accounting_slices import finish


def all_rows(book):
    result = {}
    tables = book.db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    for table, in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        values = sorted(book.db.execute('SELECT * FROM ' + quoted).fetchall(), key=repr)
        result[table] = json.dumps(values, ensure_ascii=False, separators=(',', ':'),
                                   default=lambda value: value.hex()).encode()
    return result


@pytest.mark.parametrize(('overlap', 'race'), [(True, None), (False, None), (False, 'record'), (False, 'post')])
def test_scoped_whole_inventory_equals_full_job_in_every_ledger_row(tmp_path, monkeypatch, overlap, race):
    ship = shipmod.Ship(tmp_path, 'ordinary', 'operator', tmp_path, {}, {}, {})
    ship.file.write_text('[ship]\nname="ordinary"\ncode="checkout"\n')
    pool = shipmod.Pool('ordinary-pool', 'synthetic', endpoint='http://ordinary.invalid')
    ship.pools[pool.name] = pool
    origin = datetime(2040, 1, 1, tzinfo=timezone.utc)
    at = [origin]
    monkeypatch.setattr(synthetic_record, 'now', lambda: at[0])
    future = time.time_ns() + 10_000_000_000
    clock = SimpleNamespace(time_ns=lambda: future, monotonic=lambda: clock.now, now=0.0)
    monkeypatch.setattr(accounting_gate, 'time', clock)
    reader = FakeHarness()
    owners, selected = {}, []
    def create(name, label, start, end):
        home = ship.runtime / 'seats' / name / 'home'
        writer = ClaudeShape(home, tmp_path / 'workspace', label, 'ordinary-model')
        at[0] = origin + timedelta(minutes=start)
        writer.begin('Ordinary synthetic work.', 'ordinary-model', 'high')
        if end is not None:
            at[0] = origin + timedelta(minutes=end)
            writer.end('Ordinary synthetic result.')
        record_owner.register(trusted_files.of_home(home), writer.path, 'fake')
        owners.setdefault(name, []).append(record_owner.Owned(writer.path, 'fake', reader))
        return writer
    older = create('ordinary-alpha', 'ordinary-older', 0, 10)
    for i in range(64):
        create('ordinary-alpha', f'ordinary-history-{i:03}', 100 + 20 * i, 110 + 20 * i)
    active = create('ordinary-alpha', 'ordinary-active', 4 if overlap else 3000, None if overlap else 3010)
    beta = create('ordinary-beta', 'ordinary-other-seat', 5000, 5010)
    for name, current in [('ordinary-alpha', active), ('ordinary-beta', beta)]:
        home = current.path.parents[2]
        spec = shipmod.SeatSpec(name, 'ordinary-session', 'worker', 'fake', (pool.name,))
        selected.append(SimpleNamespace(name=name, home=home, trusted=trusted_files.of_home(home), harness=reader,
                        spec=spec, pool=pool,
                        session=SimpleNamespace(human=False), pane=lambda: None, launched=lambda: None,
                        record=lambda path=current.path: path))
    svc = Service(ship, SimpleNamespace())
    svc.resolved_seats = lambda: selected
    svc.heartbeat = lambda: None
    logs = []
    svc.log = lambda event, **data: logs.append((event, data))
    svc.publish_accounting_health = lambda **kwargs: None
    monkeypatch.setattr(record_owner, 'records', lambda seat: owners[seat.name])
    if overlap:
        monkeypatch.setattr(post, 'now', lambda: origin - timedelta(minutes=20))
        order = svc.store.new('order', 'ordinary-supervisor', 'ordinary-alpha', 'Ordinary synthetic order.')
        monkeypatch.setattr(post, 'now', lambda: origin + timedelta(minutes=5))
        svc.store.new('answer', 'ordinary-alpha', 'ordinary-supervisor', 'Ordinary synthetic progress.', re=order.id)
    driver = Driver()
    try:
        finish(driver, svc)
        partitions = driver.gate.partitions
        assert partitions.baseline is not None and not svc.ledger.catching_up()
        baseline = svc.ledger.db.serialize()
        due = driver.gate.due
        late_order = None
        if race == 'post':
            assert svc.ledger.db.execute('SELECT status FROM turn_attribution WHERE record=?',
                                        (str(beta.path),)).fetchone() == ('unassociated',)
        if overlap:
            assert svc.ledger.db.execute('SELECT status FROM turn_attribution WHERE record=?',
                                        (str(older.path),)).fetchone() == ('attributed',)
            at[0] = origin + timedelta(minutes=6)
            active.end('Ordinary closure overlapping the old post.')
        else:
            at[0] = origin + timedelta(minutes=3020)
            active.begin('Ordinary new disjoint turn.', 'ordinary-model', 'high')
            at[0] = origin + timedelta(minutes=3030)
            active.end('Ordinary new result.')
        if race:
            finish_gate = driver.gate.finish

            def finish_with_race(*args, **kwargs):
                nonlocal late_order
                assert kwargs['committed'] and svc.ledger.ingested(active.path) == 2
                assert svc.ledger.ingested(beta.path) == 1
                at[0] = origin + timedelta(minutes=5020)
                beta.begin('Ordinary work in another partition.', 'ordinary-model', 'high')
                at[0] = origin + timedelta(minutes=5030)
                beta.end('Ordinary concurrent result.')
                if race == 'post':
                    at[0] = origin + timedelta(minutes=4990)
                    late_order = svc.store.new('order', 'ordinary-supervisor', 'ordinary-beta',
                                               'Ordinary order filed after accounting.')
                    at[0] = origin + timedelta(minutes=5005)
                    svc.store.new('answer', 'ordinary-beta', 'ordinary-supervisor',
                                  'Ordinary progress during the first beta turn.', re=late_order.id)
                    at[0] = origin + timedelta(minutes=5015)
                    svc.store.new('report', 'ordinary-beta', 'ordinary-supervisor',
                                  'Ordinary work complete before the second beta turn.', re=late_order.id)
                return finish_gate(*args, **kwargs)

        previous = driver.job
        with monkeypatch.context() as during:
            if race:
                during.setattr(post, 'now', lambda: at[0])
                during.setattr(driver.gate, 'finish', finish_with_race)
            finish(driver, svc)
        assert driver.job == previous + 1 and driver.scope == {'ordinary-alpha'}
        start = [data for event, data in logs if event == 'accounting-job-start'][-1]
        assert start['scope'] == ['ordinary-alpha']
        assert start['sources'] == len(owners['ordinary-alpha'])
        assert start['sources'] > 1, 'the entire affected seat, not just its changed native file'
        if race:
            assert partitions.baseline is not None
            assert partitions.dirty == {str(beta.path)}
            assert not driver.retry_seats and driver.full_continuation is None
            alpha_proof = partitions.marks[str(active.path)], partitions.certified['ordinary-alpha']
            assert alpha_proof[0] == dict(partitions.baseline.inputs[0])[str(active.path)]
            beta_proof = partitions.certified['ordinary-beta']
            finish(driver, svc)
            assert driver.job == previous + 2 and driver.scope == {'ordinary-beta'}
            assert [data['sources'] for event, data in logs if event == 'accounting-job-start'][-1] == 1
            assert alpha_proof == (partitions.marks[str(active.path)], partitions.certified['ordinary-alpha'])
            assert (partitions.certified['ordinary-beta'] != beta_proof) == (race == 'post')
            assert not partitions.dirty and not partitions.dirty_seats
            assert not svc.ledger.catching_up() and svc.ledger.ingested(beta.path) == 2
            finish(driver, svc)
            assert driver.job == previous + 2, 'no full reconstruction after a proved retry'
            if late_order is not None:
                verdicts = [(d['status'], d['orders']) for d in svc.ledger.attributions.details()
                            if d['record'] == str(beta.path)]
                assert verdicts == [('attributed', [late_order.id]), ('unassociated', [])]
            clock.now = due - 1
            assert driver.gate.due == due == accounting_gate.BACKSTOP
            assert not driver.gate.allowed(svc)
            clock.now = due
            assert driver.gate.allowed(svc) and driver.gate.decision['backstop'] == 1 and driver.gate.scope is None
        scoped = all_rows(svc.ledger)
        rollups = {by: svc.ledger.rollup(by) for by in ('order', 'pool', 'seat')}
        if overlap:
            assert svc.ledger.db.execute('SELECT status FROM turn_attribution WHERE record=?',
                                        (str(older.path),)).fetchone() == ('unresolved',)
        driver.close()
        svc.ledger.close()
        (ship.runtime / 'ledger.sqlite').write_bytes(baseline)
        svc.ledger = Ledger(ship.runtime / 'ledger.sqlite')
        reference = Driver()
        try:
            finish(reference, svc)
            assert reference.scope is None
            assert all_rows(svc.ledger) == scoped
            assert {by: svc.ledger.rollup(by) for by in rollups} == rollups
        finally:
            reference.close()
    finally:
        driver.close()
        svc.ledger.close()
