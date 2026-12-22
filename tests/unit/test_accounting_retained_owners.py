"""Retained observations in a full accounting job and its identity retry. Synthetic inputs only."""

from pathlib import Path

import pytest

from quarterdeck import record_location
from .test_accounting_scoped_jobs import change, world  # noqa: F401
from .test_accounting_stitched import ALPHA, BETA, full_then_retry


def session(e, *, retired=True):
    logical = e.paths[ALPHA].with_name('earlier.jsonl')
    physical = record_location.destination(logical)
    physical.parent.mkdir(parents=True)
    (physical if retired else logical).write_text('synthetic input')
    e.inventory[0]['sources'].append((str(logical), 'pi', None, False))
    return logical, physical


def require_full(e):
    p = e.gate.partitions
    assert p.refusal == ['record-owner'] and p.baseline is None and not p.marks
    assert e.gate.allowed(e.service) and e.gate.scope is None


@pytest.mark.parametrize('claim', ['logical', 'physical', 'logical-wal', 'physical-wal', 'outside', 'withdrawn'])
def test_a_retry_cannot_resolve_conflicting_claims_by_choosing_one_name(world, claim):
    e = world
    logical, physical = session(e)
    between = []
    if claim == 'outside':
        e.db.execute('INSERT INTO turns VALUES (?,?)', (str(logical), 'former-seat'))
        e.db.commit()
    elif claim == 'withdrawn':
        # The scoped replacement drops ALPHA's direct claim. BETA's logical claim cannot inherit it.
        e.inventory[1]['sources'].append(e.inventory[0]['sources'].pop())
        e.inventory[0]['sources'].append((str(physical), 'pi', None, False))
        between.append(lambda: e.inventory[0]['sources'].pop())
    else:
        path = logical if claim.startswith('logical') else physical
        name = str(path) + ('-wal' if claim.endswith('-wal') else '')
        e.inventory[1]['sources'].append((name, 'pi', None, False))

    full_then_retry(e, between=between)
    require_full(e)


@pytest.mark.parametrize('when', ['between', 'retry', 'after', 'scoped'])
def test_the_original_returns_while_the_retained_copy_is_still_watched(world, when):
    e = world
    logical, physical = session(e)
    e.gate.records.add(str(physical))  # its stamp alone would still look safe

    def restore():
        logical.write_text('synthetic replacement')

    full_then_retry(e, between=[restore] if when == 'between' else (),
                    during_retry=[restore] if when == 'retry' else ())
    if when in ('between', 'retry'):
        require_full(e)
        return
    assert e.gate.previous['stitched'] == 1 and not e.gate.allowed(e.service)
    if when == 'scoped':
        change(physical)
        assert e.gate.allowed(e.service) and e.gate.scope == {ALPHA}
        assert e.begin({ALPHA})
    restore()
    if when == 'scoped':
        e.finish({ALPHA})
        assert e.gate.partitions.baseline is None
    assert e.gate.allowed(e.service) and e.gate.scope is None


def test_a_move_during_the_retry_cannot_certify_the_new_location(world):
    e = world
    logical, physical = session(e, retired=False)
    full_then_retry(e, during_retry=[lambda: logical.rename(physical)])
    assert record_location.resolve(logical) == physical
    require_full(e)


def test_a_settled_retry_keeps_the_vanished_keys_owed_then_tracks_the_physical_wal(world):
    e = world
    logical, physical = session(e, retired=False)
    full_then_retry(e, between=[lambda: logical.rename(physical)])
    p = e.gate.partitions
    assert e.gate.previous['stitched'] == 1
    wal = str(physical) + '-wal'
    assert p.dirty == {str(logical), str(logical) + '-wal'}
    assert p.dirty.isdisjoint(p.marks) and p.marks[wal] is None
    assert p.dirty_owner(str(physical)) == p.dirty_owner(wal) == ALPHA
    assert e.gate.allowed(e.service) and e.gate.scope == {ALPHA}
    assert e.begin({ALPHA})
    e.finish({ALPHA})
    assert not p.dirty and not e.gate.allowed(e.service)
    Path(wal).write_text('synthetic WAL')
    assert e.gate.allowed(e.service) and e.gate.scope == {ALPHA}
    assert e.begin({ALPHA})
    e.finish({ALPHA})
    assert p.marks[wal] is not None and not e.gate.allowed(e.service)


def test_a_skipped_retry_cannot_mark_even_a_settled_retained_record(world):
    e = world
    _, physical = session(e)
    full_then_retry(e, retry_read=False)
    p = e.gate.partitions
    assert e.gate.job_scope == {ALPHA} and p.read == set()
    assert ALPHA not in p.certified and ALPHA not in p.meta_seen
    for key in (str(physical), str(physical) + '-wal'):
        assert key in p.dirty and key not in p.marks
    assert e.gate.allowed(e.service) and e.gate.scope == {ALPHA}


def test_a_scoped_inventory_can_invalidate_the_stitched_owner(world):
    e = world
    _, physical = session(e)
    full_then_retry(e)
    assert e.gate.previous['stitched'] == 1
    change(e.paths[BETA])
    assert e.gate.allowed(e.service) and e.gate.scope == {BETA}
    e.inventory[1]['sources'].append((str(physical), 'pi', None, False))
    assert not e.begin({BETA})
    assert e.gate.partitions.baseline is None
    assert e.gate.allowed(e.service) and e.gate.scope is None


def test_a_changed_retained_file_without_a_listed_source_still_needs_a_full_job(world):
    e = world
    logical, physical = session(e)
    e.inventory[0]['sources'].pop()
    e.gate.records.add(str(logical))
    full_then_retry(e, during_full=[lambda: change(physical)])
    require_full(e)


def test_admission_keeps_the_resolution_of_a_newly_watched_retained_source(world):
    e = world
    logical, physical = session(e)
    e.gate.begin(e.service)
    assert str(physical) not in dict(e.gate.started.inputs[0])
    e.gate.configure(e.service, e.inventory, None)
    assert e.gate.confirm(e.service, [str(logical)])
    reading = e.gate.started
    assert reading.retained == {(str(logical), str(physical))}
    assert dict(reading.inputs[0])[str(physical) + '-wal'] is None
