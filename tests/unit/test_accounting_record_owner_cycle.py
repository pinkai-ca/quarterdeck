"""Full inventory, fresh sessions and retry ownership. All inputs and seats are synthetic."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
import time
from types import SimpleNamespace

import pytest

from quarterdeck import accounting_gate, hand_transcripts, record_location, record_owner, trusted_files
from quarterdeck.accounting_scope import records
from quarterdeck.accounting_slices import Driver
from quarterdeck.ledger import GONE_EMPTY, GONE_EVIDENCE, Ledger
from .test_accounting_gate import AgedClock
from .test_accounting_hand_continuity import relaunch
from .test_accounting_retained_owners import require_full, session
from .test_accounting_scoped_jobs import change, scopes_of, world  # noqa: F401
from .test_accounting_slices import finish, rows
from .test_accounting_stitched import ALPHA, BETA, fresh_start, full_then_retry, moved
from .test_hand_transcripts import retire, transcript, world as pi_hand


def another_seat(hand, name, fresh):
    """An independent registry, home, current launch and session, using the same reader."""
    svc = hand.svc
    spec = replace(hand.seat.spec, name=name, role=name, fresh=fresh)
    svc.ship.seats[name] = spec
    home = svc.runtime / 'seats' / name / 'home'
    trusted = trusted_files.make(svc.runtime, name)
    now = datetime.fromtimestamp(hand.now, timezone.utc)
    current = transcript(home, name, 'pi', now)
    launch = SimpleNamespace(at=(now - timedelta(seconds=1)).isoformat(), pool='local', harness='pi', price=None)
    (trusted / trusted_files.LAUNCHES).write_text(json.dumps(dict(
        record=str(current), at=launch.at, pool='local', harness='pi')) + '\n')
    record_owner.register(trusted, current, 'pi')
    seat = SimpleNamespace(name=name, folder=home.parent, home=home, trusted=trusted, spec=spec,
                           harness=hand.seat.harness, session=SimpleNamespace(human=False),
                           pool=svc.ship.pools['local'], pane=lambda: None, launched=lambda: launch,
                           record=lambda: current)
    return SimpleNamespace(seat=seat, now=hand.now, current=current)


def watch_routes(p, monkeypatch):
    """Only the second record-owner exit tries to route dirty keys. Preserve the actual answers."""
    routes = {}
    lookup = p.dirty_owner

    def observe(key):
        owner = lookup(key)
        routes[key] = owner
        return owner

    monkeypatch.setattr(p, 'dirty_owner', observe)
    return routes


def pattern(readings, key):
    stamps = {None: '0'}
    return ''.join(stamps.setdefault(row[key], str(len(stamps))) if key in row else '-' for row in readings)


def check_span(p, pending, jobs, hand, moving, absent, young, unclaimed):
    full, retry = pending['readings']
    (initial, inventory), (restart, collected) = jobs
    assert full[4] and not retry[4]
    assert full[2] == inventory.keys() - moving and retry[2] == collected.keys() == p.read == moving
    assert len(pending['scopes']) == 2 and all(s.keys() == inventory.keys() for s in pending['scopes'])
    first, second = pending['owners']
    assert p.owners == second
    readings = (*full[:2], *retry[:2])
    logical, physical = str(hand.record), str(record_location.destination(hand.record))
    assert all(r.retained == {(logical, physical)} for r in readings)
    assert [set(r.young) for r in readings] == [set(), set(), {young} if young else set(), set()]
    assert retry[0].inputs == retry[1].inputs
    if young:
        # Compare across the gap separately. The key was already watched before retry collection.
        ending = records(full[1])
        assert ending.keys() == restart.keys()
        assert {k for k in ending if ending[k] != restart[k]} == {young}
        assert restart[young] == records(retry[0])[young]
    retained = p.retained_owners(readings[-1].retained, [first, second])
    assert retained == {physical: {'hand'}, physical + '-wal': {'hand'}}
    current = [records(r) for r in readings]
    expected = set()
    for name, paths in inventory.items():
        if unclaimed and name == 'hand':
            assert paths == collected[name]
        elif name in moving:
            new, = collected[name] - paths
            assert paths < collected[name] and new not in initial and new not in restart
            assert new not in first and new + '-wal' not in first
            assert second[new] == second[new + '-wal'] == {name}
            assert pattern(current, new) == '--11' and pattern(current, new + '-wal') == '--00'
            expected.update((new, new + '-wal'))
        for key in paths:
            assert first[key] == first[key + '-wal'] == second[key] == second[key + '-wal'] == {name}
            if key == logical:
                assert all(key not in row and key + '-wal' not in row for row in current)
                assert physical not in first and physical not in second
                key = physical
            steady = '0000' if key == absent else '1111'
            assert pattern(current, key) == ('1122' if key == young else steady)
            assert pattern(current, key + '-wal') == '0000'
            expected.update((key, key + '-wal'))
    parent = str(hand.current.parent)
    if absent:
        assert absent in inventory['hand'] and absent not in initial and restart[absent] is None
        assert parent not in first and parent not in second and parent not in retained
        normal = '1222' if 'hand' in moving else '1111'
        assert pattern(current, parent) == ('1233' if parent == young else normal)
        assert current[0][parent][:3] == current[-1][parent][:3]
        expected.add(parent)
    assert all(set(row) <= expected for row in current) and set(current[-1]) == expected
    detail = ''
    if unclaimed:
        assert all(unclaimed not in row for row in current)
        assert unclaimed not in first and unclaimed not in second
    elif absent and 'hand' in moving:
        new, = collected['hand'] - inventory['hand']
        fields = [('P', parent), ('M', absent), ('N', new), ('W', new + '-wal'), ('R', physical)]

        def claim(names):
            return 'H' if names == {'hand'} else '-' if not names else '?'

        detail = ' '.join(f'{label}={pattern(current, key)}/{claim(first.get(key))}{claim(second.get(key))}'
                          for label, key in fields)
    return current[-1], detail


@pytest.mark.parametrize('move,missing,control', [
    ('hand', False, None), ('judge', True, None), ('worker', False, None), ('hand judge', False, None),
    ('hand', True, None), ('hand judge', True, None),
    ('hand', False, 'hand'), ('hand', False, 'judge'), ('hand', True, 'judge'),
    ('hand', True, 'parent'), ('hand', True, 'unclaimed'),
], ids=['hand', 'judge', 'rotation', 'pair', 'hand-absence', 'pair-absence',
        'young-self', 'young-other', 'young-absence', 'young-parent', 'unclaimed'])
def test_join_after_full_inventory(tmp_path, monkeypatch, move, missing, control):
    hand = pi_hand(tmp_path, monkeypatch)
    svc = hand.svc
    hand.seat.spec = replace(hand.seat.spec, fresh='after-order')
    svc.ship.seats['hand'] = hand.seat.spec
    hand.seat.pool = svc.ship.pools['local']
    svc.ship.file.write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    svc.publish_accounting_health = lambda **kwargs: None
    svc.heartbeat = lambda: None
    monkeypatch.setattr(hand_transcripts, 'opened', lambda *args: False)
    clock = AgedClock(time.time_ns, 10_000_000_000)
    monkeypatch.setattr(accounting_gate, 'time', SimpleNamespace(
        time_ns=lambda: clock.wall, monotonic=time.monotonic))
    moving = set(move.split())
    jobs = []

    class Cycle(Driver):
        def start(self, service):
            jobs.append((records(self.gate.started), {
                item['name']: {path for path, *_ in item['sources']} for item in self.seats}))
            started = super().start(service)
            if self.job == 1:
                if unclaimed:
                    # Same metadata reset, but Pi never lists this sibling. No evidence of a joined record.
                    fresh_start(hand.seat)
                    sibling.write_text('unclaimed')
                else:
                    for name in sorted(moving):
                        relaunch(group[name])
            elif young:
                clock.wall += 10_000_000_000
            return started

    driver = Cycle()
    try:
        assert retire(hand) == 1
        group = dict(hand=hand, judge=another_seat(hand, 'judge', 'after-order'),
                     worker=another_seat(hand, 'worker', None))
        svc.resolved_seats = lambda: [entry.seat for entry in group.values()]
        svc.account_records(process_table={})
        absent = hand.current.with_name('missing.jsonl')
        sibling = absent.with_suffix('.other')
        unclaimed = str(sibling) if control == 'unclaimed' else None
        target = group[control].current if control in group else None
        if control == 'parent':
            target = absent.parent
        young = str(target) if target else None
        if missing:
            record_owner.register(hand.seat.trusted, absent, 'pi')
            os.utime(absent.parent, (1, 1))
        svc.account_driver = driver
        finish(driver, svc)
        assert driver.scope is None and driver.invalid == driver.retry_seats == moving
        assert not svc.ledger.catching_up()
        gate = driver.gate
        p = gate.partitions
        pending = p.pending
        routes = watch_routes(p, monkeypatch)
        if target:
            clock.pin()
            os.utime(target, ns=(clock.wall, clock.wall))
        if unclaimed:
            stable = sibling.stat()
        finish(driver, svc)
        if unclaimed:
            assert sibling.stat() == stable
        assert driver.scope == moving and not driver.invalid and driver.full_continuation is None
        assert not svc.ledger.catching_up() and p.pending is None
        assert all(event != 'accounting-caught-up' for event, _ in hand.logs)
        assert gate.previous['begin'] == ({'tick-young': {'record': 1}} if young else {})
        assert not {'changed-input', 'tick-young'} & gate.previous['end'].keys()
        last, detail = check_span(p, pending, jobs, hand, moving, str(absent) if missing else None,
                                  young, unclaimed)
        expected = [(str(hand.record), 'hand')] + [(str(h.current), n) for n, h in group.items()]
        if not unclaimed:
            expected.extend((str(group[n].seat.record()), n) for n in moving)
        assert sorted(svc.ledger.db.execute('SELECT record,seat FROM turns')) == sorted(expected)
        actual = rows(svc.ledger)
        settlement = svc.ledger.settled(absent)
        assert settlement == ((GONE_EMPTY, GONE_EVIDENCE) if missing else None)
        parent = str(absent.parent)
        refused = not gate.previous['stitched']
        must_hold = control in ('parent', 'unclaimed')
        if refused:
            assert missing and 'hand' in moving and p.refusal == ['record-owner']
            # Routing stops at the first unknown key, in either set iteration order.
            assert {k for k, v in routes.items() if v is None} == {parent}
            assert set(routes) <= ({parent, young} if young else {parent})
            assert not p.marks and p.baseline is None and gate.allowed(svc) and gate.scope is None
        else:
            assert not must_hold and p.baseline is pending['readings'][-1][1]
            marks = {key: stamp for key, stamp in last.items() if key != young}
            if control == 'judge':
                # A kept seat still has its older mark. Its changed input remains due.
                marks[young] = records(pending['readings'][0][1])[young]
                assert marks[young] != last[young]
            assert p.marks == marks
            if young:
                assert p.dirty == {young} and p.dirty_owner(young) == control
                assert gate.allowed(svc) and gate.scope == {control}
                previous = gate.decision['previous-job']
                assert previous['stitched'] == previous['partition-certified'] == 1
            else:
                assert not p.dirty and not gate.allowed(svc)
            if missing:
                assert p.dirty_owner(parent) is None and p.marks[str(absent)] is None
                assert not absent.exists()
                absent.write_text('returned')
                assert gate.allowed(svc) and gate.scope is None
                absent.unlink()
        driver.close()
        svc.ledger.close()
        svc.ledger = Ledger(tmp_path / 'independent.sqlite')
        svc.ledger.begin_catchup(svc.accounting_epoch)
        svc.read_marks.clear()
        svc.account_errors.clear()
        svc.account_records(process_table={})
        assert not svc.ledger.catching_up() and actual == rows(svc.ledger)
        assert svc.ledger.settled(absent) == settlement
        if refused and not must_hold:
            if young:
                before, after = pending['readings'][1][:2]
                detail += f' watched-gap=1 young={len(before.young)}/{len(after.young)} retry-changes=0'
            count = sum(owner is None for owner in routes.values())
            pytest.fail(f'record-owner dirty-parent={count} full={len(jobs[0][1])} retry={len(jobs[1][1])} '
                        f'{detail} replay={len(actual["turns"])}',
                        pytrace=False)
    finally:
        driver.close()
        svc.ledger.close()


@pytest.mark.parametrize('case', [
    'vanished', 'retry-move', 'returned', 'physical-wal', 'split', 'outside', 'retired', 'stale',
    'unlisted', 'shared-parent', 'replaced', 'moving-parent', 'appeared', 'skipped',
])
def test_new_join_does_not_cancel_other_debts(world, monkeypatch, case):
    e = world
    p = e.gate.partitions
    logical, physical = session(e, retired=case not in ('vanished', 'retry-move'))
    fresh = logical.with_name('new.jsonl')
    missing = logical.with_name('missing.jsonl')
    parent = str(logical.parent)
    first_exit = case in ('retry-move', 'returned', 'physical-wal')
    if case == 'physical-wal':
        e.inventory[1]['sources'].append((str(physical) + '-wal', 'pi', None, False))
    elif case in ('split', 'outside'):
        owner = BETA if case == 'split' else 'former-seat'
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(e.paths[ALPHA]), owner))
        e.db.commit()
    elif case == 'retired':
        missing.write_text('history')
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(missing), 'former-seat'))
        e.db.commit()
    elif case == 'stale':
        # The gate remembers the observation after its last inventory owner goes away.
        missing.write_text('old')
        e.inventory[0]['sources'].append((str(missing), 'pi', None, False))
        assert e.begin()
        e.finish()
        assert str(missing) in p.marks and p.dirty_owner(str(missing)) == ALPHA
        e.inventory[0]['sources'].pop()
    elif case in ('unlisted', 'shared-parent', 'replaced', 'moving-parent', 'appeared', 'skipped'):
        e.gate.records.add(str(missing))
        if case != 'unlisted':
            e.inventory[0]['sources'].append((str(missing), 'pi', None, False))
        if case == 'shared-parent':
            other = logical.with_name('other.jsonl')
            e.inventory[1]['sources'].append((str(other), 'pi', None, False))
    os.utime(logical.parent, (1, 1))
    spans = []

    def join():
        if case == 'vanished':
            logical.unlink()
        elif case in ('stale', 'retired'):
            change(missing)
        elif case == 'appeared':
            missing.write_text('newly present')
        elif case == 'replaced':
            logical.parent.rename(logical.parent.with_name('previous'))
            logical.parent.mkdir()
            e.paths[ALPHA].write_text('replacement')
        fresh.write_text('synthetic input')
        e.inventory[0]['sources'].append((str(fresh), 'pi', None, False))

    def between():
        spans.append(p.pending)
        if case == 'returned':
            logical.write_text('returned')

    def during_retry():
        if case == 'retry-move':
            logical.rename(physical)
        elif case == 'moving-parent':
            os.utime(logical.parent, (2, 2))

    routes = watch_routes(p, monkeypatch)
    full_then_retry(e, during_full=[join], between=[between], during_retry=[during_retry],
                    retry_read=case != 'skipped')
    full, retry = spans[0]['readings']
    before, after = spans[0]['owners']
    readings = (*full[:2], *retry[:2])
    snapshots = [records(r) for r in readings]
    assert full[2] == {BETA} and retry[2] == p.read == (set() if case == 'skipped' else {ALPHA})
    assert str(fresh) not in before and not any(r.young for r in readings)
    if case == 'skipped':
        assert str(fresh) not in after and pattern(snapshots, str(fresh)) == '----'
    else:
        assert after[str(fresh)] == after[str(fresh) + '-wal'] == {ALPHA}
        assert pattern(snapshots, str(fresh)) == '--11'
        assert pattern(snapshots, str(fresh) + '-wal') == '--00'
    if first_exit:
        assert not routes
        pair = (str(logical), str(physical))
        assert ''.join(str(int(pair in r.retained)) for r in readings) == {
            'retry-move': '0001', 'returned': '1100', 'physical-wal': '1111'}[case]
        if case == 'physical-wal':
            assert before[str(physical) + '-wal'] == after[str(physical) + '-wal'] == {BETA}
            assert p.retained_owners(readings[-1].retained, [before, after]) is None
    else:
        if case in ('split', 'outside'):
            debt = str(e.paths[ALPHA])
            assert before[debt] == after[debt] == {ALPHA, owner}
        elif case == 'retired':
            debt = str(missing)
            assert before[debt] == after[debt] == {'former-seat'}
            assert 'former-seat' not in p.seats and pattern(snapshots, debt) == '1222'
        elif case == 'stale':
            debt = str(missing)
            assert debt not in before and debt not in after and pattern(snapshots, debt) == '1222'
        else:
            debt = parent
            assert parent not in before and parent not in after
            if case == 'vanished':
                assert pattern(snapshots, str(logical)) == '1000' and pattern(snapshots, parent) == '-111'
            elif case == 'appeared':
                assert pattern(snapshots, str(missing)) == '0111' and pattern(snapshots, parent) == '1---'
            else:
                assert pattern(snapshots, str(missing)) == '0000'
                assert pattern(snapshots, parent) == ('1223' if case == 'moving-parent' else '1222')
                if case == 'shared-parent':
                    assert after[str(other)] == {BETA} and after[str(missing)] == {ALPHA}
                if case == 'replaced':
                    assert snapshots[0][parent][:2] != snapshots[-1][parent][:2]
        # The stitch short-circuits on the first unroutable key. Both file and WAL can be owed.
        refused, = [key for key, answer in routes.items() if answer is None]
        assert refused in ({debt, debt + '-wal'} if case in ('split', 'outside', 'retired') else {debt})
    require_full(e)


def test_join_too_new_for_admission_owes_both_keys_to_the_one_reader(world):
    e = world
    gate = e.gate
    fresh = e.paths[ALPHA].with_name('fresh.jsonl')
    key = str(fresh)
    assert e.begin()
    moved(e, ALPHA)
    fresh.write_text('synthetic input')
    e.inventory[0]['sources'].append((key, 'pi', None, False))
    gate.finish(e.service, e.db.total_changes, full=False, committed=False, moved={ALPHA}, scopes=scopes_of(gate))
    pending = gate.partitions.pending
    assert gate.allowed(e.service, retry=True)
    # As in Driver.step, begin precedes collection. A raced stamp excludes both additions from admission.
    gate.begin(e.service)
    tick = gate.started.began
    os.utime(fresh, ns=(tick, tick))
    gate.configure(e.service, [e.inventory[0]], {ALPHA})
    assert gate.confirm(e.service, [path for path, *_ in e.inventory[0]['sources']])
    e.clock.wall = tick + 10_000_000_000
    gate.finish(e.service, e.db.total_changes, full=False, committed=True, emptied=True, scopes=scopes_of(gate))
    full, retry = pending['readings']
    snapshots = [records(r) for r in (*full[:2], *retry[:2])]
    assert pattern(snapshots, key) == '---1' and pattern(snapshots, key + '-wal') == '---0'
    assert gate.previous['stitched'] == 1 and gate.partitions.dirty == {key, key + '-wal'}
    assert gate.allowed(e.service) and gate.scope == {ALPHA}
