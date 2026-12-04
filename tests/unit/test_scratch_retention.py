"""Generated scratch trees and ordinary retirement decisions."""

from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from quarterdeck import handoff_refresh, idle, lifecycle, pending, service as servicemod, trusted_files
from quarterdeck.harness import scratch_retention as retention
from quarterdeck.harness import after_turn, claude, scratch


NOW = 3 * retention.KEEP_SECONDS
OLD = NOW - retention.KEEP_SECONDS


@pytest.fixture
def setup(tmp_path, monkeypatch):
    seats = {}
    ship = SimpleNamespace(runtime=tmp_path / 'runtime', seats=seats, kind='crew')
    service = SimpleNamespace(ship=ship, seat=seats.__getitem__)
    monkeypatch.setattr(retention, '_hold', lambda seat: getattr(seat, 'scratch_hold', None))
    monkeypatch.setattr(retention.shutdown, 'process_gone', lambda identity: True)

    def create(name='worker', role='worker', session='crew', human=False):
        folder = ship.runtime / 'seats' / name
        folder.mkdir(parents=True)
        trusted = trusted_files.make(ship.runtime, name)
        seat = SimpleNamespace(folder=folder, trusted=trusted, name=name, error=None,
                               spec=SimpleNamespace(role=role, temporary=False), ship=ship,
                               session=SimpleNamespace(name=session, human=human),
                               harness=SimpleNamespace(name='claude'), launched=lambda: None,
                               lookup_record=lambda: Path('/generated/current.jsonl'))
        seats[name] = seat
        return seat

    return create, service


def folder(seat, retired=None, *, managed=True):
    binding = scratch.choose(seat, None)
    binding.prepare(seat.name)
    (binding.folder / 'spill').write_text('generated spill')
    if managed:
        retention.prepared(seat, binding)
    if retired is not None:
        with retention._db(seat.trusted) as db:
            record = binding.folder.with_suffix('.jsonl')
            record.write_text('generated record witness')
            db.execute('UPDATE conversations SET retired=?, record=?, record_stamp=?, pid=?, start=? WHERE session=?',
                       (retired, str(record), retention._record_stamp(record), 1, '123', binding.session.hex))
    return binding


def claude_closing_rows(end, block_size):
    session = end['sessionId']
    block = [
        dict(type='last-prompt', lastPrompt='generated prompt', leafUuid=end['uuid']),
        dict(type='custom-title', customTitle='generated title'),
        dict(type='agent-name', agentName='generated agent'),
        dict(type='mode', mode='generated mode'),
        dict(type='permission-mode', permissionMode='generated permission mode'),
        dict(type='session-owner', accountUuid='generated account', organizationUuid='generated organization'),
        dict(type='atis-latch', atis='generated latch'),
    ]
    checkpoint = dict(type='cost-state', sessionId=session, totalCostUSD=0, totalAPIDuration=0,
                      totalAPIDurationWithoutRetries=0, totalToolDuration=0, totalLinesAdded=0,
                      totalLinesRemoved=0, totalDuration=0, startTime=0, modelUsage={},
                      hasUnknownModelCost=False)
    return [dict(row, sessionId=session) for row in block[:block_size]] + [checkpoint]


@pytest.mark.parametrize('block_size', range(1, 8))
def test_exact_claude_closing_rows_are_accepted_only_for_scratch(tmp_path, block_size):
    ended = datetime.now(timezone.utc)
    session = str(uuid4())
    end = dict(type='system', subtype='turn_duration', sessionId=session, uuid=str(uuid4()),
               version='2.1.331', timestamp=ended.isoformat())
    record = tmp_path / 'generated.jsonl'
    rows = claude_closing_rows(end, block_size)

    record.write_text(''.join(json.dumps(row) + '\n' for row in [end, *rows]))
    assert after_turn.stopped_claude_work(record, ended, session) is None
    assert after_turn.later_work('claude', record, ended) is not None

    record.write_text(''.join(json.dumps(row) + '\n' for row in [end, *rows[:-1]]))
    assert (after_turn.stopped_claude_work(record, ended, session) is None) == (block_size == 7)
    assert (after_turn.later_work('claude', record, ended) is None) == (block_size == 7)


@pytest.mark.parametrize('change', [
    'two checkpoints', 'checkpoint session', 'another whole session', 'checkpoint before block',
    'row after checkpoint', 'wrong leaf', 'missing end uuid', 'other version', 'missing version',
    'malformed checkpoint', 'malformed prefix', 'missing middle row', 'out of order',
    'missing last-prompt', 'missing leaf', 'checkpoint only', 'different prefix row session',
])
@pytest.mark.parametrize('block_size', [6, 7])
def test_claude_closing_near_misses_stay_unproved(tmp_path, block_size, change):
    ended = datetime.now(timezone.utc)
    session = str(uuid4())
    end = dict(type='system', subtype='turn_duration', sessionId=session, uuid=str(uuid4()),
               version='2.1.331', timestamp=ended.isoformat())
    rows = claude_closing_rows(end, block_size)
    match change:
        case 'two checkpoints':
            rows.append(rows[-1])
        case 'checkpoint session':
            rows[-1]['sessionId'] = str(uuid4())
        case 'another whole session':
            end['sessionId'] = str(uuid4())
            rows = claude_closing_rows(end, block_size)
        case 'checkpoint before block':
            rows.insert(0, rows.pop())
        case 'row after checkpoint':
            rows.append(dict(type='user'))
        case 'wrong leaf':
            rows[0]['leafUuid'] = str(uuid4())
        case 'missing end uuid':
            del end['uuid']
        case 'other version':
            end['version'] = '2.1.332'
        case 'missing version':
            del end['version']
        case 'malformed checkpoint':
            rows[-1]['hasUnknownModelCost'] = 0
        case 'malformed prefix':
            rows[2]['extra'] = 'generated unexpected field'
        case 'missing middle row':
            rows.pop(1)
        case 'out of order':
            rows[1], rows[2] = rows[2], rows[1]
        case 'missing last-prompt':
            rows.pop(0)
        case 'missing leaf':
            del rows[0]['leafUuid']
        case 'checkpoint only':
            rows = rows[-1:]
        case 'different prefix row session':
            rows[1]['sessionId'] = str(uuid4())

    record = tmp_path / 'generated.jsonl'
    record.write_text(''.join(json.dumps(row) + '\n' for row in [end, *rows]))
    assert after_turn.stopped_claude_work(record, ended, session) is not None


def test_both_keeps_and_an_incomplete_binding(setup):
    create, service = setup
    seat = create()
    eligible = folder(seat, OLD - 3)
    incomplete = folder(seat, OLD - 2)
    incomplete.marker.unlink()
    unmanaged = folder(seat, managed=False)
    resumable = folder(seat)
    young = folder(seat, OLD + 1)
    latest = [folder(seat, NOW - n) for n in (2, 1)]
    sweep = retention.Sweep()

    for _ in range(4):
        sweep.tick(service, now=NOW)
    assert not eligible.folder.exists()
    assert all(b.folder.is_dir() for b in (incomplete, unmanaged, resumable, young, *latest))
    status = scratch.reading(seat.folder, seat.trusted)
    assert status.folders == 6
    assert (status.managed, status.retired) == (5, 4)
    assert status.holds == {'scratch tree unreadable': 1}


def test_two_newest_stay_even_when_all_retirements_are_old(setup):
    create, service = setup
    seat = create()
    expired, newer, newest = [folder(seat, OLD - n) for n in (2, 1, 0)]
    retention.Sweep().tick(service, now=NOW)
    assert not expired.folder.exists()
    assert newer.folder.is_dir() and newest.folder.is_dir()


@pytest.mark.parametrize(('name', 'role', 'session', 'human'), [
    ('desk', 'desk', 'crew', False),
    ('office-seat', 'writer', 'office', False),
    ('person-seat', 'writer', 'personal', True),
    ('unknown-seat', 'worker', 'crew', None),
])
def test_protected_and_unknown_seat_classes_keep_every_folder(setup, name, role, session, human):
    create, service = setup
    seat = create(name, role, session, human)
    retired = [folder(seat, OLD - n) for n in range(4)]
    retention.Sweep().tick(service, now=NOW)
    assert all(b.folder.is_dir() for b in retired)


def test_eligible_retirement_is_held_while_resumable_or_lifecycle_held(setup):
    create, service = setup
    seat = create()
    oldest = folder(seat, OLD - 3)
    for delta in (2, 1):
        folder(seat, OLD - delta)
    joined = seat.lookup_record
    seat.lookup_record = lambda: oldest.folder.with_suffix('.jsonl')
    retention.Sweep().tick(service, now=NOW)
    assert oldest.folder.is_dir()
    assert retention.counts(seat.trusted)[-1] == {'active or resumable conversation cannot be ruled out': 1}

    seat.lookup_record = joined
    seat.scratch_hold = 'generated ordinary lifecycle hold'
    retention.Sweep().tick(service, now=NOW)
    assert oldest.folder.is_dir()
    assert retention.counts(seat.trusted)[-1] == {'seat lifecycle held': 1}

    del seat.scratch_hold
    retention.Sweep().tick(service, now=NOW)
    assert not oldest.folder.exists()


def test_tick_cap_and_retry_keep_partial_tree_in_place(setup, monkeypatch):
    create, service = setup
    seats = [create(f'worker-{n}') for n in range(3)]
    monkeypatch.setattr(retention, 'SEATS_PER_TICK', 2)
    monkeypatch.setattr(retention, 'ENTRIES_PER_SEAT', 2)
    old = []
    for seat in seats:
        expired = folder(seat, OLD - 4)
        old.append(expired)
        for idx in range(3):
            (expired.folder / f'entry-{idx}').touch()
        folder(seat, OLD - 1)
        folder(seat, OLD)
    sweep = retention.Sweep()
    sweep.tick(service, now=NOW)
    assert [len(list(b.folder.iterdir())) for b in old] == [2, 2, 4]

    # Throw away the sweep's in-memory position as a new service would.
    sweep = retention.Sweep()
    sweep.tick(service, now=NOW)
    assert [b.folder.exists() for b in old] == [False, False, True]
    sweep.tick(service, now=NOW)
    assert len(list(old[2].folder.iterdir())) == 2


def test_service_sweep_rate_limits_real_lock_contention_and_journal_fault_independently(setup, monkeypatch):
    create, world = setup
    busy, faulty, ready = (create(name) for name in ('generated-busy', 'generated-fault', 'generated-ready'))
    expired = []
    for seat in (busy, faulty, ready):
        oldest, _, _ = [folder(seat, OLD - n) for n in (3, 1, 0)]
        expired.append(oldest.folder)
    ready_next = folder(ready, OLD - 2).folder

    service = servicemod.Service.__new__(servicemod.Service)
    service.ship, service.seat = world.ship, world.seat
    service.log_path = world.ship.runtime / 'log' / 'service.jsonl'
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(servicemod, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(retention, 'time', SimpleNamespace(time=lambda: NOW))

    def events():
        return [{key: value for key, value in json.loads(row).items() if key != 'at'}
                for row in service.log_path.read_text().splitlines()]

    skipped = {'event': 'skipped', 'step': 'retire_scratch', 'error': 'Busy'}
    fault = {'event': 'error', 'step': 'retire_scratch', 'error': 'OperationalError'}
    with lifecycle.claim(world.ship.runtime, busy.name):
        service.retire_scratch()
        assert events() == [skipped]
        assert [path.exists() for path in expired] == [True, False, False]
        assert ready_next.is_dir()

        with retention._db(faulty.trusted) as db:
            db.execute('DROP TABLE conversations')
        clock.now = 30
        service.retire_scratch()
        assert events() == [skipped, fault]
        assert not ready_next.exists()

        for at, expected in (
            (3599, [skipped, fault]),
            (3600, [skipped, fault, skipped]),
            (3629, [skipped, fault, skipped]),
            (3630, [skipped, fault, skipped, fault]),
        ):
            clock.now = at
            service.retire_scratch()
            assert events() == expected

    service.retire_scratch()
    assert not expired[0].exists()
    assert events() == [skipped, fault, skipped, fault]


def test_next_visit_finishes_partial_tree_before_the_next_eligible_row(setup, monkeypatch):
    create, service = setup
    seat = create()
    earlier, partial, later, _, _ = [folder(seat, OLD - n) for n in (4, 3, 2, 1, 0)]
    (partial.folder / 'second').touch()
    monkeypatch.setattr(retention, 'ENTRIES_PER_SEAT', 1)
    sweep = retention.Sweep()

    sweep.tick(service, now=NOW)
    assert not earlier.folder.exists()
    sweep.tick(service, now=NOW)
    assert len(list(partial.folder.iterdir())) == 1
    assert later.folder.is_dir()

    sweep.tick(service, now=NOW)
    assert not partial.folder.exists()
    assert later.folder.is_dir()
    sweep.tick(service, now=NOW)
    assert not later.folder.exists()


def test_stop_requires_every_observed_process_identity_to_be_positively_gone(setup, monkeypatch):
    create, _ = setup
    seat = create()
    binding = folder(seat)
    launch = SimpleNamespace(harness='claude', resume=None, argv=['synthetic', '--session-id', str(binding.session)])
    seen = []

    def gone(identity):
        seen.append(identity)
        return identity['pid'] != 102

    monkeypatch.setattr(retention.shutdown, 'process_gone', gone)
    retention.stopped(seat, launch, (101, '11'), {101: '11', 102: '22'})
    assert seen == [{'pid': 101, 'start': '11'}, {'pid': 102, 'start': '22'}]
    assert retention.counts(seat.trusted) == (1, 0, 0, {retention.PROCESS_HOLD: 1})
    with retention._db(seat.trusted) as db:
        assert db.execute('SELECT record FROM conversations').fetchone()['record'] is None


@pytest.mark.parametrize(('program', 'tree', 'reason'), [
    (None, {}, 'old process identity unproved'),
    ((101, '11'), {101: '22'}, 'old process tree identity unproved'),
])
def test_stop_reports_missing_process_proof_before_reading_a_record(setup, program, tree, reason):
    create, _ = setup
    seat = create()
    binding = folder(seat)
    launch = SimpleNamespace(harness='claude', resume=None, argv=['synthetic', '--session-id', str(binding.session)])

    def unexpected_record_lookup():
        pytest.fail('process proof must precede the record lookup')

    seat.lookup_record = unexpected_record_lookup
    retention.stopped(seat, launch, program, tree)
    assert retention.counts(seat.trusted) == (1, 0, 0, {reason: 1})


@pytest.mark.parametrize(('failed', 'result', 'reason'), [
    ('lookup', None, 'old record join unproved'),
    ('stamp', OSError('generated path'), 'old record stamp unavailable'),
    ('session', 'generated other session', 'old record session unproved'),
    ('pending', [object()], 'old delivery pending'),
    ('pending', OSError('generated journal text'), 'old pending delivery unknown'),
    ('reader', (None, ()), 'old record reading unavailable'),
    ('reader', OSError('generated record text'), 'old record reading unavailable'),
    ('idle', idle.Hold('tools-pending', 'generated tool names'), 'old tools pending'),
    ('failure', object(), 'old record reports failure'),
    ('completed', (), 'old completed turn missing'),
    ('end', 'generated record diagnostic', 'old turn end unproved'),
    ('tail', 'generated row diagnostic', 'old record tail unproved'),
    ('final stamp', 'changed', 'old record changed while settling work'),
    ('final stamp', OSError('generated path'), 'old final record stamp unavailable'),
])
def test_stop_saves_the_first_failed_proof_without_its_details(setup, monkeypatch, failed, result, reason):
    create, _ = setup
    seat = create()
    binding = folder(seat)
    launch = SimpleNamespace(harness='claude', resume=None, argv=['synthetic', '--session-id', str(binding.session)])
    record = binding.folder.with_suffix('.jsonl')
    seen = []

    def prove(step, success):
        seen.append(step)
        if step == failed:
            if isinstance(result, Exception):
                raise result
            return result
        return success

    class Reading:
        @property
        def failure(self):
            return prove('failure', None)

        @property
        def completed_turns(self):
            if 'completed' not in seen:
                return prove('completed', (SimpleNamespace(ended=None),))
            return (SimpleNamespace(ended=None),)

    def stamp(_):
        return prove('final stamp' if 'stamp' in seen else 'stamp', 'unchanged')

    seat.lookup_record = lambda: prove('lookup', record)
    seat.harness.read = lambda _: prove('reader', (Reading(), ()))
    monkeypatch.setattr(retention, '_record_stamp', stamp)
    monkeypatch.setattr(claude, 'session_id', lambda _: prove('session', str(binding.session)))
    monkeypatch.setattr(pending, 'active', lambda _: prove('pending', []))
    monkeypatch.setattr(idle, 'check', lambda _: prove('idle', None))
    monkeypatch.setattr(handoff_refresh, 'unproved', lambda *_: prove('end', None))
    monkeypatch.setattr(after_turn, 'stopped_claude_work', lambda *_: prove('tail', None))

    retention.stopped(seat, launch, (101, '11'), {101: '11'})
    steps = ['lookup', 'stamp', 'session', 'pending', 'reader', 'idle', 'failure', 'completed', 'end', 'tail', 'final stamp']
    assert seen == steps[:steps.index(failed) + 1]
    assert retention.counts(seat.trusted) == (1, 0, 0, {reason: 1})
    with retention._db(seat.trusted) as db:
        assert tuple(db.execute('SELECT record, record_stamp, successor FROM conversations').fetchone()) == (None,) * 3


def test_prune_reports_the_first_failed_proof(setup, monkeypatch):
    create, service = setup
    seat = create()
    oldest = folder(seat, OLD - 3)
    for delta in (2, 1):
        folder(seat, OLD - delta)
    oldest.folder.with_suffix('.jsonl').unlink()
    monkeypatch.setattr(retention.shutdown, 'process_gone', lambda _: False)
    seat.scratch_hold = 'generated lifecycle hold'

    for reason in ('seat lifecycle held', retention.PROCESS_HOLD, retention.RECORD_HOLD):
        retention.Sweep().tick(service, now=NOW)
        assert retention.counts(seat.trusted)[-1] == {reason: 1}
        assert oldest.folder.is_dir()
        seat.scratch_hold = None
        if reason == retention.PROCESS_HOLD:
            monkeypatch.setattr(retention.shutdown, 'process_gone', lambda _: True)


def test_prune_requires_the_old_program_identity_to_be_positively_gone(setup, monkeypatch):
    create, service = setup
    seat = create()
    oldest = folder(seat, OLD - 3)
    for delta in (2, 1):
        folder(seat, OLD - delta)
    seen = []

    def unknown(identity):
        seen.append(identity)
        return False

    monkeypatch.setattr(retention.shutdown, 'process_gone', unknown)
    retention.Sweep().tick(service, now=NOW)
    assert seen == [{'pid': 1, 'start': '123'}]
    assert (oldest.folder / 'spill').is_file()
    assert retention.counts(seat.trusted)[-1] == {retention.PROCESS_HOLD: 1}


@pytest.mark.parametrize('change', ['changed', 'missing', 'unreadable'])
def test_prune_holds_when_the_old_record_no_longer_matches(setup, monkeypatch, change):
    create, service = setup
    seat = create()
    oldest = folder(seat, OLD - 3)
    for delta in (2, 1):
        folder(seat, OLD - delta)
    record = oldest.folder.with_suffix('.jsonl')
    if change == 'changed':
        record.write_text('new generated evidence')
    elif change == 'missing':
        record.unlink()
    else:
        open_record = retention.record_file.open_record

        def unreadable(path):
            if path == record:
                raise PermissionError(path)
            return open_record(path)

        monkeypatch.setattr(retention.record_file, 'open_record', unreadable)
    retention.Sweep().tick(service, now=NOW)
    assert (oldest.folder / 'spill').is_file()
    assert retention.counts(seat.trusted)[-1] == {retention.RECORD_HOLD: 1}


def test_a_resumed_cleanup_rechecks_the_old_record_before_more_deletion(setup, monkeypatch):
    create, service = setup
    seat = create()
    oldest = folder(seat, OLD - 3)
    (oldest.folder / 'second').touch()
    for delta in (2, 1):
        folder(seat, OLD - delta)
    monkeypatch.setattr(retention, 'ENTRIES_PER_SEAT', 1)
    retention.Sweep().tick(service, now=NOW)
    remaining, = oldest.folder.iterdir()
    oldest.folder.with_suffix('.jsonl').write_text('changed during interruption')
    retention.Sweep().tick(service, now=NOW)
    assert remaining.is_file()
    assert retention.counts(seat.trusted)[-1] == {retention.RECORD_HOLD: 1}
