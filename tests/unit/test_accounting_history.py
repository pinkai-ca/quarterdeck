"""Job-boundary history evidence with synthetic ledgers and disposable accounting children."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_history, record_location
from quarterdeck.accounting_slices import Driver
from . import test_accounting_stitched as stitched
from .test_accounting_retained_owners import require_full
from .test_accounting_retired_claims import FORMER, history, marker
from .test_accounting_scoped_jobs import change, scopes_of, world  # noqa: F401
from .test_accounting_slices import finish
from .test_accounting_stitched import ALPHA, BETA, fresh_start, full_then_retry, two_seats


@pytest.fixture
def earlier(world, monkeypatch):
    monkeypatch.setattr(stitched, 'scopes_of', lambda gate: {**scopes_of(gate), FORMER: 'constant'})
    return world, history(world, folder=True)


@pytest.mark.parametrize('kept', [False, True])
def test_present_wal_and_unchanged_binding_are_held_until_either_key_changes(earlier, kept, monkeypatch):
    e, logical = earlier
    physical = logical
    if kept:
        physical = record_location.destination(logical)
        physical.parent.mkdir(parents=True)
        logical.rename(physical)
    wal = Path(str(physical) + '-wal')
    wal.write_text('settled journal')
    full_then_retry(e)
    p = e.gate.partitions
    assert e.gate.previous['stitched'] == 1 and not p.dirty
    for key in (str(physical), str(wal)):
        assert p.marks[key] and p.record_owners(key) == {FORMER}
    assert FORMER not in p.certified and FORMER not in p.seats
    with monkeypatch.context() as m:
        def unexpected(*args):
            pytest.fail('the idle gate must not rebuild historical claims')
        for name in ('observe', 'turns', 'retirements'):
            m.setattr(accounting_history, name, unexpected)
        assert not e.gate.allowed(e.service)
    change(e.paths[BETA])
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
    assert e.begin({BETA})
    e.finish({BETA})
    assert not e.gate.allowed(e.service)
    change(wal)
    assert e.gate.allowed(e.service) and e.gate.scope is None


@pytest.mark.parametrize('case', [
    'retained-alias', 'retained-wal', 'rebind', 'duplicate', 'hard-link', 'relative-alias',
    'launch-owner', 'checkpoint', 'unreadable', 'late-claim', 'young-wal', 'return', 'link', 'launch-time',
])
def test_one_unstable_or_ambiguous_key_denies_the_exception(earlier, case):
    e, path = earlier
    physical = record_location.destination(path)
    physical.parent.mkdir(parents=True)
    wal = Path(str(path) + '-wal')
    full, between, retry = [], [], []
    if case.startswith('retained-'):
        path.rename(physical)
        key = str(physical) + ('-wal' if case == 'retained-wal' else '')
        e.db.execute('INSERT INTO turns VALUES (?,?)', (key, FORMER))
    elif case == 'rebind':
        between.append(lambda: path.rename(physical))
    elif case == 'link':
        original = path.rename(path.with_suffix('.real'))
        path.symlink_to(original)
    elif case == 'launch-time':
        e.db.execute('CREATE TABLE record_launches(record TEXT, seat TEXT, at TEXT)')
        e.db.execute('INSERT INTO record_launches VALUES (?,?,?)', (str(path), FORMER, 'first'))
        def relaunch():
            old = e.db.total_changes
            e.db.execute("UPDATE record_launches SET at='later'")
            e.db.commit()
            e.gate.own(old, e.db.total_changes)
        retry.append(relaunch)
    elif case == 'hard-link':
        wal.hardlink_to(path)
    elif case == 'relative-alias':
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(path.parent) + '/./' + path.name, FORMER))
    elif case == 'duplicate':
        def add():
            old = e.db.total_changes
            e.db.execute('INSERT INTO turns VALUES (?,?)', (str(path), FORMER))
            e.db.commit()
            e.gate.own(old, e.db.total_changes)
        retry.append(add)
    elif case == 'checkpoint':
        e.db.execute('CREATE TABLE record_accounting(record TEXT, evidence TEXT)')
        e.db.execute('INSERT INTO record_accounting VALUES (?,?)', (str(path), 'incomplete'))
    elif case == 'unreadable':
        e.db.execute('CREATE TABLE records(record TEXT)')
    elif case in ('launch-owner', 'late-claim'):
        e.db.execute('CREATE TABLE record_launches(record TEXT, seat TEXT)')
        def conflict():
            old = e.db.total_changes
            e.db.execute('INSERT INTO record_launches VALUES (?,?)', (str(path), ALPHA))
            e.db.commit()
            e.gate.own(old, e.db.total_changes)
        if case == 'launch-owner':
            conflict()
        else:
            retry.append(conflict)
    elif case == 'return':
        full.append(lambda: wal.write_text('transient'))
        between.append(wal.unlink)
    elif case == 'young-wal':
        import os
        e.clock.pin()
        wal.write_text('still young')
        os.utime(wal, ns=(e.clock.wall, e.clock.wall))
    e.db.commit()
    full_then_retry(e, during_full=full, between=between, during_retry=retry)
    require_full(e)


@pytest.mark.parametrize('case', [
    'complete', 'marked', 'skipped', 'reset', 'post', 'active-post', 'retried-post', 'before-collect', 'epoch',
])
def test_child_compares_real_historical_scopes_without_a_historical_reader(tmp_path, monkeypatch, case):
    svc, changed, other = two_seats(tmp_path, monkeypatch)
    path = svc.runtime / 'earlier'
    path.write_text('synthetic history')
    with svc.ledger.db as db:
        db.execute('INSERT INTO turns(record,turn,seat,pool,order_id) VALUES (?,?,?,?,?)',
                   (str(path), 0, FORMER, 'ordinary', '-'))
    calls = []
    if case == 'marked':
        launch, _, observations = marker(SimpleNamespace(runtime=svc.runtime, clock=SimpleNamespace(mono=0)), monkeypatch)
        original = launch.read_bytes()

    class Jobs(Driver):
        def collect(self, service):
            if case == 'skipped' and self.scope is not None:
                return
            if case == 'before-collect' and self.scope is None:
                # Gate.begin preceded collection. Configure must see the change, even for an own write.
                with db:
                    db.execute('DELETE FROM turns WHERE record=?', (str(path),))
            yield from super().collect(service)

        def start(self, service):
            epoch = service.accounting_epoch
            if case == 'epoch' and self.scope is not None:
                service.accounting_epoch = {'synthetic': 'different'}
            try:
                started = super().start(service)
            finally:
                service.accounting_epoch = epoch
            calls.append({item['name'] for item in self.seats})
            if self.job == 1 or case == 'reset' and self.job == 2:
                fresh_start(changed)
            return started

    driver = Jobs()
    try:
        finish(driver, svc)
        assert driver.invalid == driver.retry_seats == {changed.name}
        initial = driver.scopes[FORMER]
        assert initial and calls == [{changed.name, other.name}]
        previous = driver.scopes.copy()
        recipients = {'post': FORMER, 'active-post': other.name, 'retried-post': changed.name}
        if case in recipients:
            svc.store.new('order', 'ordinary-supervisor', recipients[case], 'synthetic change')
        finish(driver, svc)
        if case == 'reset':
            assert driver.retry_seats == {changed.name}
            finish(driver, svc)
        assert calls[-1] == (set() if case == 'skipped' else {changed.name})
        assert driver.full_continuation is None and not svc.ledger.catching_up()
        p = driver.gate.partitions
        assert FORMER not in p.seats | p.read | p.certified.keys()
        if case != 'before-collect':
            assert (driver.scopes[FORMER] == initial) == (case != 'post')
            assert db.execute('SELECT seat FROM turns WHERE record=?', (str(path),)).fetchall() == [(FORMER,)]
        if case == 'marked':
            assert len(observations) >= 4 and launch.read_bytes() == original
        if case == 'epoch':
            assert driver.epoch_mixed == driver.full_generation
            assert db.execute('SELECT * FROM accounting_completion').fetchall() == []
        if case in recipients:
            assert {name for name in previous if previous[name] != driver.scopes[name]} == {recipients[case]}
        if case in ('complete', 'marked', 'active-post', 'retried-post'):
            assert driver.gate.previous['stitched'] == 1 and p.marks[str(path)]
            assert p.certified == {other.name: previous[other.name], changed.name: driver.scopes[changed.name]}
            if case == 'active-post':
                assert p.dirty_seats == {other.name}
                assert driver.gate.allowed(svc) and driver.gate.scope == {other.name}
                saved = p.marks[str(path)]
                finish(driver, svc)
                assert driver.scope == calls[-1] == {other.name} and len(calls) == 3
                assert p.certified[other.name] == driver.scopes[other.name] != previous[other.name]
                assert p.marks[str(path)] == saved and not p.dirty_seats
            assert not driver.gate.allowed(svc)
        else:
            assert not driver.gate.previous['stitched'] and p.baseline is None and not p.marks
            assert driver.gate.allowed(svc) and driver.gate.scope is None
    finally:
        driver.close()
        svc.ledger.close()


@pytest.mark.parametrize('leg', ['full', 'retry'])
@pytest.mark.parametrize('case', ['missing', 'empty', 'duplicate'])
def test_history_requires_complete_current_comparisons_and_inventory(earlier, monkeypatch, leg, case):
    e, _ = earlier
    def incomplete():
        if case == 'duplicate':
            e.inventory.append(e.inventory[0])
        else:
            values = stitched.scopes_of(e.gate)
            if case == 'missing':
                del values[BETA]
            else:
                values[BETA] = ''
            monkeypatch.setattr(stitched, 'scopes_of', lambda gate: values)

    def restore():
        if case == 'duplicate':
            e.inventory.pop()
        else:
            monkeypatch.setattr(stitched, 'scopes_of', lambda gate: {**scopes_of(gate), FORMER: 'constant'})

    if leg == 'full':
        incomplete()
    full_then_retry(e, between=[restore if leg == 'full' else incomplete])
    require_full(e)
