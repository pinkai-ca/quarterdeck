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
from quarterdeck.accounting_slices import Driver, forget_other_rule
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


def test_collect_carries_the_real_rule_and_its_inputs(tmp_path, monkeypatch):
    seat, runtime = stand_in(tmp_path)
    service = SimpleNamespace(runtime=runtime, ship_stamp=('synthetic-ship', 1), resolved_seats=lambda: [seat])
    monkeypatch.setattr(record_owner, 'records', lambda seat: [])
    driver = Driver()
    for _ in driver.collect(service):
        pass
    assert [entry['history'] for entry in driver.seats] == [[DECLARED]]
    assert driver.policies[seat.name] == Driver.policy(service, seat.name)
    free, free_runtime = stand_in(tmp_path / 'free', jailed=False)
    other = Driver()
    for _ in other.collect(SimpleNamespace(runtime=free_runtime, ship_stamp=None, resolved_seats=lambda: [free])):
        pass
    assert [entry['history'] for entry in other.seats] == [None]


@pytest.mark.parametrize('change', [None, 'ship', 'pool', 'explicit', 'plan', 'launch'])
def test_a_plan_read_under_a_moved_rule_input_is_rejected(tmp_path, monkeypatch, change):
    seat, runtime = stand_in(tmp_path)
    service = SimpleNamespace(runtime=runtime, ship_stamp=('synthetic-ship', 1), resolved_seats=lambda: [seat])
    monkeypatch.setattr(record_owner, 'records', lambda seat: [])
    driver = Driver()
    for _ in driver.collect(service):
        pass
    driver.identities = {seat.name: Driver.identity(runtime, seat.name)}
    assert driver.valid(service, [seat.name])
    folder = trusted_files.folder(runtime, seat.name)
    if change == 'ship':
        service.ship_stamp = ('synthetic-ship', 2)
    elif change is not None:
        part = {'pool': trusted_files.POOL, 'explicit': trusted_files.EXPLICIT, 'plan': pool_plan.FILE,
                'launch': trusted_files.LAUNCH}[change]
        (folder / part).write_text('synthetic changed input\n')
    assert driver.valid(service, [seat.name]) is (change is None)
    assert (seat.name in driver.invalid) is (change is not None)


def test_the_child_forgets_a_seats_marks_once_when_its_rule_changes():
    records = ['/synthetic/record-one.jsonl', '/synthetic/record-two.jsonl']
    item = dict(name='synthetic-hand', history=[DECLARED], sources=[(path, 'pi', None, False) for path in records])
    service = SimpleNamespace(read_marks={Path(path): 'mark' for path in records},
                              account_errors={Path(records[0]): 'error'})
    rules, errors = {}, {records[1]: 'attribution'}
    forget_other_rule(service, rules, errors, item)  # first sight: nothing to forget
    assert len(service.read_marks) == 2 and rules == {'synthetic-hand': [DECLARED]}
    forget_other_rule(service, rules, errors, item)  # the same rule: marks stand
    assert len(service.read_marks) == 2
    forget_other_rule(service, rules, errors, dict(item, history=None))  # changed: read again, once
    assert service.read_marks == {} and service.account_errors == {} and errors == {}
    service.read_marks = {Path(records[0]): 'mark'}
    forget_other_rule(service, rules, errors, dict(item, history=None))
    assert service.read_marks == {Path(records[0]): 'mark'}

