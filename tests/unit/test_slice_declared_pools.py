"""A sliced accounting job prepares a seat's launch history under the same declared-pool rule as the service.

The service judges a jailed seat's old launches against the pools now declared for it (provenance.declared_events):
an undeclared pool is charged nothing and reads UNKNOWN. A seat rebuilt inside an accounting job holds no ship, so it
carries the rule its service read when it collected the job (provenance.JobSeat), and both preparations give the same
owning-launch evidence for every record. A changed rule reads the journal anew in the service, clears the child's
marks for that seat, and rejects a plan read under the old one. Rows and names are synthetic.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import pool_plan, record_owner, trusted_files
from quarterdeck.accounting_slices import UNBOUND_POLICY, Driver, forget_other_rule
from quarterdeck.provenance import UNKNOWN, JobSeat, Provenance, declared_events, history_pools

DECLARED, FORMER = 'synthetic-local-a', 'synthetic-local-b'
EVENTS = [
    dict(record='/synthetic/record-one.jsonl', at='2032-01-02T03:04:05+00:00', pool=FORMER, harness='pi',
         price={'synthetic': 1}),
    dict(record='/synthetic/record-two.jsonl', at='2032-01-03T03:04:05+00:00', pool=DECLARED, harness='pi',
         price=None),
]


def stand_in(tmp_path, *, jailed=True, pools=(DECLARED,), name='synthetic-hand'):
    """A seat as the service holds it: its declaration, its ship's jail rule and its trusted folder."""
    runtime = tmp_path / 'runtime'
    trusted = trusted_files.folder(runtime, name)
    trusted.mkdir(parents=True, exist_ok=True)
    (trusted / trusted_files.LAUNCHES).write_text(''.join(json.dumps(event) + '\n' for event in EVENTS))
    ship = SimpleNamespace(jailed=lambda spec, pool: jailed, pools={}, pool=lambda name: SimpleNamespace(kind='endpoint'))
    spec = SimpleNamespace(pools=pools, sandbox=None, role='hand')
    return SimpleNamespace(name=name, trusted=trusted, home=tmp_path / 'home', spec=spec, ship=ship, pool=None,
                           harness=SimpleNamespace(name='pi', screen_walls=False),
                           session=SimpleNamespace(human=False, name='crew'),
                           pane=lambda: None, launched=lambda: None, record=lambda: None), runtime


def job_seat(seat, rule):
    return JobSeat(name=seat.name, trusted=seat.trusted, home=seat.home, history_pools=rule,
                   spec=SimpleNamespace(role='hand'))


def prepared(seat):
    provenance = Provenance(sqlite3.connect(':memory:'))
    path, _, events = provenance.prepare(seat, None, None)
    return provenance, path, events


def test_the_rule_is_the_seats_own_declaration_or_the_one_a_job_carries(tmp_path):
    jailed, _ = stand_in(tmp_path)
    free, _ = stand_in(tmp_path / 'free', jailed=False)
    assert history_pools(jailed) == (DECLARED,)
    assert history_pools(free) is None
    assert history_pools(job_seat(jailed, (DECLARED,))) == (DECLARED,)
    assert history_pools(job_seat(jailed, None)) is None


def test_an_undeclared_pool_reads_unknown_with_no_price_under_either_seat(tmp_path):
    seat, _ = stand_in(tmp_path)
    for holder in (seat, job_seat(seat, (DECLARED,))):
        kept = declared_events(holder, EVENTS)
        assert [event['pool'] for event in kept] == [UNKNOWN, DECLARED]
        assert kept[0]['price'] is None and kept[1] == EVENTS[1]
    assert declared_events(job_seat(seat, None), EVENTS) == EVENTS  # an unjailed seat keeps its pools


@pytest.mark.parametrize('jailed', [True, False], ids=['jailed', 'unjailed'])
def test_the_ordinary_and_the_sliced_preparation_give_equal_evidence(tmp_path, jailed):
    seat, _ = stand_in(tmp_path, jailed=jailed)
    ordinary, path, ordinary_events = prepared(seat)
    sliced, sliced_path, sliced_events = prepared(job_seat(seat, history_pools(seat)))
    assert path == sliced_path and ordinary_events == sliced_events
    for event in EVENTS:
        assert ordinary.owning_launch(path, Path(event['record'])) == sliced.owning_launch(path, Path(event['record']))


def test_the_old_sliced_preparation_disagreed(tmp_path):
    """The defect this mends: a job's seat with no rule of its own kept the former pool the service reads UNKNOWN."""
    seat, _ = stand_in(tmp_path)
    ordinary, path, _ = prepared(seat)
    bare = SimpleNamespace(name=seat.name, trusted=seat.trusted, home=seat.home, spec=SimpleNamespace(role='hand'))
    old, _, _ = prepared(bare)
    record = Path(EVENTS[0]['record'])
    assert ordinary.owning_launch(path, record) != old.owning_launch(path, record)


def test_a_changed_rule_reads_the_same_journal_again(tmp_path):
    seat, _ = stand_in(tmp_path)
    provenance = Provenance(sqlite3.connect(':memory:'))
    _, stamp, events = provenance.prepare(seat, None, None)
    provenance.sources[seat.trusted / trusted_files.LAUNCHES] = stamp  # as sync records it
    assert events is not None
    assert provenance.prepare(seat, None, None)[2] is None  # the same rule and journal: cached
    seat.spec.pools = (DECLARED, FORMER)  # the declaration changes; the journal does not
    again = provenance.prepare(seat, None, None)[2]
    assert again is not None and [event['pool'] for event in again] == [FORMER, DECLARED]


def declaring(runtime, *seats, stamp=('synthetic-ship', 1)):
    """A service that loaded a ship declaring these seats, with its pools by kind, and resolves them all at once, as
    Service.resolved_seats does, before the first is visited."""
    ship = SimpleNamespace(seats={seat.name: seat.spec for seat in seats},
                           pools={DECLARED: SimpleNamespace(kind='endpoint'), FORMER: SimpleNamespace(kind='endpoint')})
    resolved = []

    def resolved_seats():
        resolved.append(True)  # each seat resolved from the declaration loaded now
        return [SimpleNamespace(**{**vars(seat), 'spec': ship.seats.get(seat.name, seat.spec)}) for seat in seats]
    return SimpleNamespace(runtime=runtime, ship=ship, ship_stamp=stamp, resolved_seats=resolved_seats,
                           resolutions=resolved)


def collected(driver, service):
    for _ in driver.collect(service):
        pass
    driver.identities = {name: Driver.identity(service.runtime, name) for name in driver.policies}
    return driver


def test_collect_carries_the_real_rule_and_its_inputs(tmp_path, monkeypatch):
    seat, runtime = stand_in(tmp_path)
    service = declaring(runtime, seat)
    monkeypatch.setattr(record_owner, 'records', lambda seat: [])
    driver = collected(Driver(), service)
    assert [entry['history'] for entry in driver.seats] == [[DECLARED]]
    assert driver.policies[seat.name] == Driver.policy(service, seat.name)
    free, free_runtime = stand_in(tmp_path / 'free', jailed=False)
    other = collected(Driver(), declaring(free_runtime, free, stamp=None))
    assert [entry['history'] for entry in other.seats] == [None]


@pytest.mark.parametrize('change', [None, 'ship', 'declaration', 'pool', 'explicit', 'plan', 'launch'])
def test_a_plan_read_under_a_moved_rule_input_is_rejected(tmp_path, monkeypatch, change):
    seat, runtime = stand_in(tmp_path)
    service = declaring(runtime, seat)
    monkeypatch.setattr(record_owner, 'records', lambda seat: [])
    driver = collected(Driver(), service)
    assert driver.valid(service, [seat.name])
    folder = trusted_files.folder(runtime, seat.name)
    if change == 'ship':
        service.ship_stamp = ('synthetic-ship', 2)
    elif change == 'declaration':  # the loaded declaration itself, under an unchanged stamp
        service.ship.seats[seat.name] = SimpleNamespace(pools=(DECLARED, FORMER), sandbox=None, role='hand')
    elif change is not None:
        part = {'pool': trusted_files.POOL, 'explicit': trusted_files.EXPLICIT, 'plan': pool_plan.FILE,
                'launch': trusted_files.LAUNCH}[change]
        (folder / part).write_text('synthetic changed input\n')
    assert driver.valid(service, [seat.name]) is (change is None)
    assert (seat.name in driver.invalid) is (change is not None)


@pytest.mark.parametrize('change', ['pool', 'ship', 'declaration'])
def test_a_change_while_collection_pauses_between_seats_rejects_the_later_seat(tmp_path, monkeypatch, change):
    """Both seats are resolved before the first is visited. A change made while the collection pauses after the
    first seat is a change after the second seat's rule was read: its plan is rejected before any of it is applied,
    a fresh collection then converges, and an unchanged collection still runs."""
    first, runtime = stand_in(tmp_path, name='synthetic-hand-one')
    second, _ = stand_in(tmp_path, name='synthetic-hand-two')
    service = declaring(runtime, first, second)
    monkeypatch.setattr(record_owner, 'records', lambda seat: [])
    driver = Driver()
    inventory = driver.collect(service)
    next(inventory)  # the first seat is collected; both were resolved
    assert service.resolutions == [True] and [entry['name'] for entry in driver.seats] == [first.name]
    if change == 'pool':
        (trusted_files.folder(runtime, second.name) / trusted_files.POOL).write_text('synthetic other choice\n')
    elif change == 'ship':
        service.ship_stamp = ('synthetic-ship', 2)
    else:
        service.ship.seats[second.name] = SimpleNamespace(pools=(DECLARED, FORMER), sandbox=None, role='hand')
    for _ in inventory:
        pass
    driver.identities = {name: Driver.identity(runtime, name) for name in driver.policies}
    assert not driver.valid(service, [second.name])  # rejected before its groups are applied
    assert driver.valid(service, [first.name]) is (change != 'ship')  # a new stamp moves every seat's inputs
    retry = collected(Driver(), service)  # the fresh retry reads the moved inputs before resolving
    assert retry.valid(service, [first.name, second.name])
    expected = [DECLARED, FORMER] if change == 'declaration' else [DECLARED]
    assert [entry['history'] for entry in retry.seats] == [[DECLARED], expected]


def test_a_seat_with_no_declared_inputs_is_never_accepted(tmp_path, monkeypatch):
    seat, runtime = stand_in(tmp_path)
    service = declaring(runtime, seat)
    service.ship.seats = {}  # resolved, but absent from the declaration the inputs were read from
    monkeypatch.setattr(record_owner, 'records', lambda seat: [])
    driver = collected(Driver(), service)
    assert driver.policies[seat.name] is UNBOUND_POLICY
    assert not driver.valid(service, [seat.name])


def test_the_child_forgets_a_records_mark_once_when_its_rule_changes():
    records = ['/synthetic/record-one.jsonl', '/synthetic/record-two.jsonl']
    item = dict(name='synthetic-hand', history=[DECLARED], sources=[(path, 'pi', None, False) for path in records])
    service = SimpleNamespace(read_marks={Path(path): 'mark' for path in records},
                              account_errors={Path(records[0]): 'error'})
    rules, errors = {}, {records[1]: 'attribution'}
    forget_other_rule(service, rules, errors, item)  # first sight: nothing to forget
    assert len(service.read_marks) == 2
    forget_other_rule(service, rules, errors, item)  # the same rule: marks stand
    assert len(service.read_marks) == 2
    forget_other_rule(service, rules, errors, dict(item, history=None))  # changed: read again, once
    assert service.read_marks == {} and service.account_errors == {} and errors == {}
    service.read_marks = {Path(records[0]): 'mark'}
    forget_other_rule(service, rules, errors, dict(item, history=None))
    assert service.read_marks == {Path(records[0]): 'mark'}


def test_a_record_absent_while_its_rule_changed_is_read_again_when_it_returns():
    one, two = '/synthetic/record-one.jsonl', '/synthetic/record-two.jsonl'
    service = SimpleNamespace(read_marks={Path(one): 'mark', Path(two): 'mark'}, account_errors={})
    rules = {}
    both = dict(name='synthetic-hand', history=[DECLARED], sources=[(one, 'pi', None, False), (two, 'pi', None, False)])
    forget_other_rule(service, rules, {}, both)
    # The rule changes in a job where the second record is absent.
    forget_other_rule(service, rules, {}, dict(both, history=None, sources=[(one, 'pi', None, False)]))
    assert Path(one) not in service.read_marks and Path(two) in service.read_marks
    service.read_marks[Path(one)] = 'new mark'
    forget_other_rule(service, rules, {}, dict(both, history=None))  # it returns under the new rule
    assert service.read_marks == {Path(one): 'new mark'}
    # A record moved to another seat under the same rule is read again too.
    service.read_marks[Path(two)] = 'mark'
    forget_other_rule(service, rules, {}, dict(both, name='synthetic-other-hand', history=None,
                                               sources=[(two, 'pi', None, False)]))
    assert Path(two) not in service.read_marks


# The accounting fixtures on a real Ship: the service resolves only seats its ship declares (seat.seats), from the same
# declaration the plan is bound to, in one step. A fixture that resolves a seat its ship does not declare gives that
# seat UNBOUND_POLICY, so every plan for it is rejected and every retry collects it unbound again: a job that never
# finishes. These keep the fixtures faithful.

def driver_fixtures():
    from .test_accounting_slices import two_seats as slice_two_seats, world
    from .test_accounting_stitched import two_seats as stitched_two_seats
    return {'slices-world': lambda tmp_path, monkeypatch: world(tmp_path, monkeypatch)[0],
            'slices-two-seats': lambda tmp_path, monkeypatch: slice_two_seats(tmp_path, monkeypatch)[0],
            'stitched-two-seats': lambda tmp_path, monkeypatch: stitched_two_seats(tmp_path, monkeypatch)[0]}


@pytest.mark.parametrize('fixture', ['slices-world', 'slices-two-seats', 'stitched-two-seats'])
def test_each_accounting_fixture_declares_every_seat_it_resolves_and_its_plan_is_accepted(tmp_path, monkeypatch,
                                                                                          fixture):
    service = driver_fixtures()[fixture](tmp_path, monkeypatch)
    try:
        names = [seat.name for seat in service.resolved_seats()]
        assert names and set(names) <= set(service.ship.seats)
        driver = collected(Driver(), service)
        assert sorted(driver.policies) == sorted(names)
        assert all(policy is not UNBOUND_POLICY for policy in driver.policies.values())
        assert driver.valid(service, names)
    finally:
        service.ledger.close()


@pytest.mark.parametrize('fixture', ['stitched-two-seats', 'written-world'])
def test_a_fixture_that_writes_the_ship_file_declares_there_what_the_service_holds(tmp_path, monkeypatch, fixture):
    """accounting_history.retirements reads the file and gives no proof where its seats differ from the service's."""
    from quarterdeck import ledger, ship
    from .test_accounting_slices import world
    if fixture == 'written-world':
        service = world(tmp_path, monkeypatch, name='ordinary', pool='ordinary-pool', write=True)[0]
    else:
        service = driver_fixtures()[fixture](tmp_path, monkeypatch)
    try:
        current = ship._from_text(service.ship.file.read_text(), service.ship.folder, resolve_paths=False)
        ship._validate(current, read_homes=False)
        assert ledger.seat_names(current.seats) == ledger.seat_names(service.ship.seats)
        assert {name: spec.pools for name, spec in current.seats.items()} == {
            name: spec.pools for name, spec in service.ship.seats.items()}
    finally:
        service.ledger.close()


def test_a_seat_resolved_from_no_declaration_is_rejected_on_every_retry_until_it_is_declared(tmp_path, monkeypatch):
    """The derived cause of the planning child that never finished: each fresh collection reads the seat unbound."""
    from .test_accounting_slices import declare, world
    service, seat, _, _ = world(tmp_path, monkeypatch)
    try:
        service.ship.seats.clear()  # resolved, as the fixture's stand-in resolves it, but declared nowhere
        for _ in range(2):
            driver = collected(Driver(), service)
            assert driver.policies[seat.name] is UNBOUND_POLICY and not driver.valid(service, [seat.name])
        declare(service.ship, seat.name)
        driver = collected(Driver(), service)
        assert driver.policies[seat.name] is not UNBOUND_POLICY and driver.valid(service, [seat.name])
    finally:
        service.ledger.close()
