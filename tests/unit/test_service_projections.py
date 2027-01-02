"""Synthetic parent records, actual projection/cache paths and the service's ordinary timing publisher."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from hashlib import sha256
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, output_limit, person_quiet, service_projections, service_timing, stalled_turn
from quarterdeck.harness import claude, claude_children, claude_record, json_record, record_file
from quarterdeck.service import Service
from tests.compaction_shapes import AT, Native


@pytest.fixture
def timing(monkeypatch):
    monkeypatch.setattr(json_record, '_snapshots', OrderedDict())
    monkeypatch.setattr(json_record, '_KEEP_ROWS', False)
    # Old enough to certify, without waiting on filesystem time.
    monkeypatch.setattr(claude_record, 'time', SimpleNamespace(time_ns=lambda: 10**20))
    return service_timing.Timings()


def record(tmp_path, name):
    native = Native(tmp_path / (name + '.jsonl'), 'claude')
    native.finish()
    return native.path


def publish(timing):
    rows = []
    timing.since -= service_timing.INTERVAL
    timing.publish(lambda event, **row: rows.append((event, row)))
    (event, row), = rows
    assert event == 'service-timing'
    return row


def finished(timing):
    summary = publish(timing)['parent_projections']
    assert summary['omitted'] == 0
    tick, = summary['ticks']
    return tick


def require_compatibility(path, monkeypatch):
    # Required content over a small streaming row budget, within the ordinary reader's bound.
    monkeypatch.setattr(claude_record, 'ROW_BYTES', 1024)
    with path.open('ab') as f:
        row = {'type': 'file-history-snapshot', 'message': {'content': 'x' * 2048}}
        f.write(json.dumps(row).encode() + b'\n')


def test_two_compatibility_lookups_in_each_of_compactions_and_quiet(timing, tmp_path, monkeypatch):
    paths = [record(tmp_path, name) for name in ('one', 'two')]
    streamed = record(tmp_path, 'streamed')
    for path in paths:
        require_compatibility(path, monkeypatch)
    expected = {path: sha256(path.read_bytes()).hexdigest() for path in paths}
    full_reads = []
    read = record_file.read_from

    def counted(descriptor, info, source, bound):
        full_reads.append(source)
        return read(descriptor, info, source, bound)

    monkeypatch.setattr(record_file, 'read_from', counted)
    with timing.measure('pass'):
        for name in service_projections.SWEEPS:
            with timing.measure(name):
                if name in ('compactions', 'person_quiet'):
                    for path in paths:
                        entry = json_record._entry(claude_record.parse(path))
                        assert entry.claude_full and entry.claude_full_digest == expected[path]
                        assert entry.raw_digest is entry.retained_cost is entry.data is None
                        assert json_record._cache_cost(entry) == path.stat().st_size
                else:
                    assert claude_record.parse(streamed).raw_digest
    assert full_reads == paths
    tick = finished(timing)
    assert tick['complete'] == 1 and not tick['overflow'] and not tick['error']
    counts = tick['total']
    assert counts['lookups'] == counts['observed'] == 6
    assert counts['distinct'] == counts['hits'] == counts['misses'] == counts['repeat'] == 3
    assert counts['unobserved'] == counts['unresolved'] == counts['repeat_misses'] == 0
    for name, row in tick['sweeps'].items():
        assert row['observed'] == row['lookups'] == (2 if name in ('compactions', 'person_quiet') else 1)
    assert tick['sweeps']['compactions']['misses'] == tick['sweeps']['person_quiet']['hits'] == 2
    assert all(digest not in json.dumps(tick) for digest in expected.values())


@pytest.mark.parametrize('generic_refresh', [False, True])
def test_compatibility_proof_includes_rewritten_tail(timing, tmp_path, monkeypatch, generic_refresh):
    path = record(tmp_path, 'partial')
    require_compatibility(path, monkeypatch)
    prefix = path.read_bytes()
    path.write_bytes(prefix + b'{"n":1}')
    monkeypatch.setattr(json_record, 'time', claude_record.time)
    with timing.measure('pass'):
        with timing.measure('compactions'):
            entry = json_record._entry(claude_record.parse(path))
            assert entry.claude_full_digest == sha256(path.read_bytes()).hexdigest()
            entry.certified_at = None
        with timing.measure('output_limits'):
            assert json_record._entry(claude_record.parse(path)) is entry  # unchanged recheck
        before = path.stat()
        data = prefix + b'{"n":2}'
        path.write_bytes(data)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 10**9))
        if generic_refresh:
            assert json_record._entry(json_record._parsed(path)) is entry
        with timing.measure('person_quiet'):
            assert json_record._entry(claude_record.parse(path)) is entry
            assert entry.claude_full_digest == sha256(data).hexdigest()
            assert entry.prefix_sha256.hexdigest() == sha256(prefix).hexdigest()
        with timing.measure('authentications'):
            claude_record.parse(path)
    tick = finished(timing)
    assert tick['complete'] == 1
    assert tick['sweeps']['person_quiet']['hits'] == int(generic_refresh)
    assert tick['sweeps']['person_quiet']['repeat'] == 0
    assert tick['total']['repeat_misses'] == 1 and tick['total']['repeat'] == 2


def test_uncounted_warmup_and_failed_proof_never_substitute_metadata(timing, tmp_path, monkeypatch):
    path = record(tmp_path, 'warmup')
    require_compatibility(path, monkeypatch)
    entry = json_record._entry(claude_record.parse(path))  # warmed outside any measured sweep
    assert entry.claude_full_digest == sha256(path.read_bytes()).hexdigest()

    class BrokenCopy:
        def copy(self):
            raise ValueError('unavailable')

    original = json_record._full_digest

    def failed(snapshot, data):
        return original(SimpleNamespace(prefix_sha256=BrokenCopy()), data)

    monkeypatch.setattr(json_record, '_full_digest', failed)
    with timing.measure('pass'):
        with timing.measure('compactions'):
            assert json_record._entry(claude_record.parse(path)) is entry
        entry.certified_at = None
        for name in ('output_limits', 'person_quiet', 'authentications'):
            with timing.measure(name):
                assert json_record._entry(claude_record.parse(path)) is entry
                assert entry.claude_full_digest is None
    tick = finished(timing)
    assert tick['complete'] == 0 and tick['sweeps']['compactions']['observed'] == 1
    assert tick['total']['hits'] == tick['total']['unobserved'] == 3
    assert tick['total']['repeat'] == 0 and tick['total']['recheck'] == 1


def test_compatibility_refusal_has_no_observation(timing, tmp_path, monkeypatch):
    path = record(tmp_path, 'past-compatibility')
    require_compatibility(path, monkeypatch)
    monkeypatch.setattr(claude_record, 'COMPATIBILITY_BOUND', path.stat().st_size - 1)
    with timing.measure('pass'):
        for name in service_projections.SWEEPS:
            with timing.measure(name), pytest.raises(claude_record.CompatibilityRefusal):
                claude_record.parse(path)
    tick = finished(timing)
    assert tick['complete'] == tick['total']['observed'] == 0
    assert tick['total']['unobserved'] == tick['total']['misses'] == 4
    assert path not in json_record._snapshots


def test_projection_working_set_survives_passes_until_the_65th_entry(timing, tmp_path):
    assert json_record._CLAUDE_CACHE_COUNT == 64
    assert json_record._CLAUDE_CACHE_BYTES == 1536 * 1024 * 1024
    paths = [record(tmp_path, str(i)) for i in range(64)]
    extra = record(tmp_path, 'extra')
    expected = [sha256(path.read_bytes()).hexdigest() for path in paths]
    for cold in (True, False):
        with timing.measure('pass'):
            for name in service_projections.SWEEPS:
                with timing.measure(name):
                    assert [claude_record.parse(p).raw_digest for p in paths] == expected
        tick = finished(timing)
        counts = tick['total']
        assert tick['complete'] == 1 and counts['distinct'] == 64
        assert counts['observed'] == counts['lookups'] == 256
        assert counts['misses'] == (64 if cold else 0)
        assert counts['hits'] == (192 if cold else 256)
        assert counts['repeat'] == 192 and counts['evictions'] == counts['repeat_misses'] == 0
    with timing.measure('pass'):
        with timing.measure('compactions'):
            claude_record.parse(paths[0])
        with timing.measure('output_limits'):
            claude_record.parse(extra)
            assert list(json_record._snapshots) == paths[2:] + [paths[0], extra]
        with timing.measure('person_quiet'):
            claude_record.parse(paths[0])
        with timing.measure('authentications'):
            claude_record.parse(extra)
    tick = finished(timing)
    assert tick['complete'] == 1
    assert tick['total']['evictions'] == tick['total']['count_only'] == 1
    assert tick['total']['bytes_only'] == tick['total']['both'] == 0


def test_accounting_keeps_sixteen_projections_without_sweep_observations(timing, tmp_path):
    paths = [record(tmp_path, str(i)) for i in range(17)]
    json_record.keep_rows()
    assert json_record._CLAUDE_CACHE_BYTES == 1536 * 1024 * 1024
    assert json_record._KEPT_BYTES == 128 * 1024 * 1024 and json_record._KEPT_COUNT == 16
    with timing.measure('pass'):
        with timing.measure('compactions'):
            for path in paths[:16]:
                assert claude_record.parse(path).retained_cost is not None
            assert list(json_record._snapshots) == paths[:16]
        with timing.measure('output_limits'):
            assert claude_record.parse(paths[16]).retained_cost is not None
            assert list(json_record._snapshots) == paths[1:]
            retained = json_record._snapshots[paths[1]]
        with timing.measure('person_quiet'):
            assert claude_record.parse(paths[1]) is retained
        with timing.measure('authentications'):
            claude_record.parse(paths[0])
    assert list(json_record._snapshots) == paths[3:] + [paths[1], paths[0]]
    tick = finished(timing)
    assert tick['complete'] == 1 and not any(tick['total'].values())
    assert all(row['completed'] == 1 and not any(row[k] for k in service_projections.COUNTERS)
               for row in tick['sweeps'].values())


def test_parent_capacity_changes_reuse_but_preserves_decisions_and_publications(timing, tmp_path, monkeypatch):
    # Two groups larger than the old cache. Both take part in compactions, then their own duties.
    paths = []
    for index in range(34):
        name = f'synthetic-{index}'
        native = Native(tmp_path / (name + '.jsonl'), 'claude', name)
        if index % 3 == 0:
            native.compact()
        native.finish()
        paths.append(native.path)
    now = AT + timedelta(hours=1)
    launched = SimpleNamespace(pane='example', pid=1, at=AT.isoformat(), harness='claude',
                               resume=None, records_before=(), when=AT)

    def run(capacity):
        monkeypatch.setattr(json_record, '_CLAUDE_CACHE_COUNT', capacity)
        json_record._snapshots.clear()
        runtime = tmp_path / str(capacity)
        seats = [SimpleNamespace(name=p.stem, record=lambda p=p: p, launched=lambda: launched,
                                 harness=claude.ClaudeHarness(), spec=SimpleNamespace(harness='claude'),
                                 ship=SimpleNamespace(runtime=runtime),  # observe reads the seat's own ship
                                 trusted=runtime / 'trusted' / p.stem, session=SimpleNamespace(human=i >= 17))
                 for i, p in enumerate(paths)]
        crew, people = seats[:17], seats[17:]
        history, stops, quiet = [], [], []
        with timing.measure('pass'):
            with timing.measure('compactions'):
                for i, seat in enumerate(seats):
                    reading = seat.harness.compactions(seat.record())
                    assert reading.reason is None and reading.count == int(i % 3 == 0)
                    data = dict(compaction.new(), generation=seat.name)
                    compaction.observe(seat, data, seat.record(), reading, launched)
                    compaction.save(runtime, seat.name, data)
                    assert compaction.load(runtime, seat.name) == data
                    history.append((reading.count, reading.complete, reading.digest, reading.frontier))
            with timing.measure('output_limits'):
                for seat in crew:
                    stop, state = output_limit._stop(seat)
                    stops.append((stop, state.turn_open, state.ended_at_limit))
            with timing.measure('person_quiet'):
                for seat in people:
                    fact = person_quiet.observe(seat, now)
                    stall = stalled_turn.observe(seat, now)
                    assert fact['reason'] is None and stall['open'] is False
                    assert person_quiet.fact(seat) == fact
                    assert json.loads((seat.trusted / stalled_turn.FACT).read_text()) == stall
                    quiet.append((fact, stall))
            with timing.measure('authentications'):
                failures = [seat.harness.state(seat.record()).failure for seat in crew]
        facts = {p.relative_to(runtime): p.read_bytes() for p in runtime.rglob('*') if p.is_file()}
        assert len(facts) == len(seats) + 2 * len(people)
        row = publish(timing)
        projections = row.pop('parent_projections')
        assert projections['omitted'] == 0 and row['passes'] == 1
        tick, = projections['ticks']
        assert tick['complete'] == 1 and tick['total']['distinct'] == len(paths)
        del row['seconds']
        for duty in row['duties'].values():
            for key in ('wall', 'cpu', 'max_wall', 'max_cpu'):
                del duty[key]
        return (history, stops, quiet, failures, facts, row), tick['total']

    assert not json_record._KEEP_ROWS and json_record._CLAUDE_CACHE_COUNT == 64
    old, small = run(16)
    new, large = run(64)
    assert old == new
    assert small['lookups'] == large['lookups'] == 102
    assert small['evictions'] == small['count_only'] > 0 and large['evictions'] == 0
    assert small['hits'] < large['hits'] and small['repeat_misses'] > large['repeat_misses'] == 0
    assert large['misses'] == len(paths)


@pytest.mark.parametrize('pressure', ['count', 'byte'])
def test_real_projection_capacity_and_repeats_across_summary_boundary(timing, tmp_path, monkeypatch, pressure):
    a, b = record(tmp_path, 'first'), record(tmp_path, 'second')
    if pressure == 'count':
        monkeypatch.setattr(json_record, '_CLAUDE_CACHE_COUNT', 1)
    else:
        costs = [claude_record.parse(path).retained_cost for path in (a, b)]
        json_record._snapshots.clear()
        monkeypatch.setattr(json_record, '_CLAUDE_CACHE_BYTES', max(costs))
    with timing.measure('pass'):
        with timing.measure('compactions'):
            claude_record.parse(a)
            claude_record.parse(a)
        early = publish(timing)
        assert early['passes'] == 0 and 'parent_projections' not in early
        with timing.measure('output_limits'):
            claude_record.parse(b)
        with timing.measure('person_quiet'):
            claude_record.parse(a)
            claude_record.parse(a)
        with timing.measure('authentications'):
            claude_record.parse(a)
    tick = finished(timing)
    assert tick['complete'] == 1
    assert tick['total'] == dict(lookups=6, hits=3, misses=3, absent=3, evictions=2, distinct=2,
                                 count_only=2 if pressure == 'count' else 0,
                                 bytes_only=2 if pressure == 'byte' else 0, both=0, unresolved=0,
                                 after_count_only=int(pressure == 'count'), after_bytes_only=int(pressure == 'byte'),
                                 after_both=0,
                                 observed=6, unobserved=0, repeat=4, repeat_misses=1, after_eviction=1,
                                 changed=0, recheck=0)
    sweeps = tick['sweeps']
    assert [row['distinct'] for row in sweeps.values()] == [1, 1, 1, 1]
    assert [row['evictions'] for row in sweeps.values()] == [0, 1, 1, 0]
    assert sweeps['person_quiet']['after_eviction'] == 1
    assert list(json_record._snapshots) == [a]
    with timing.measure('pass'), timing.measure('output_limits'):
        claude_record.parse(a)
    second = finished(timing)
    assert second['complete'] == 0  # the other sweeps never ran
    assert second['total']['hits'] == 1 and second['total']['repeat'] == 0
    assert 'parent_projections' not in publish(timing)


def test_pressure_is_decided_for_each_victim_and_linked_to_the_next_scan(timing, tmp_path, monkeypatch):
    a, b, large = (tmp_path / name for name in ('a.jsonl', 'b.jsonl', 'large.jsonl'))
    for path, lines in ((a, 1), (b, 1), (large, 3)):
        path.write_bytes(b'{}\n' * lines)
    bound = claude_record.parse(large).retained_cost
    json_record.release(large)
    monkeypatch.setattr(json_record, '_CLAUDE_CACHE_COUNT', 2)
    monkeypatch.setattr(json_record, '_CLAUDE_CACHE_BYTES', bound)
    with timing.measure('pass'):
        with timing.measure('compactions'):
            claude_record.parse(a)
            claude_record.parse(b)
            assert list(json_record._snapshots) == [a, b]
        with timing.measure('output_limits'):
            claude_record.parse(large)
            assert list(json_record._snapshots) == [large]
        with timing.measure('person_quiet'):
            claude_record.parse(a)
        with timing.measure('authentications'):
            claude_record.parse(b)
    tick = finished(timing)
    assert tick['complete'] == 1
    sweeps = tick['sweeps']
    insert = sweeps['output_limits']
    assert (insert['evictions'], insert['both'], insert['bytes_only'], insert['count_only']) == (2, 1, 1, 0)
    assert sweeps['person_quiet']['after_both'] == 1
    assert sweeps['authentications']['after_bytes_only'] == 1
    counts = tick['total']
    assert counts['evictions'] == 3 and counts['after_eviction'] == 2 and counts['after_count_only'] == 0


def test_recheck_change_retry_and_predecision_error(timing, tmp_path, monkeypatch):
    path = record(tmp_path, 'changing')
    check = claude_record._same_stamp
    attempts = []

    def once_unstable(*args):
        attempts.append(True)
        return len(attempts) > 1 and check(*args)

    monkeypatch.setattr(claude_record, '_same_stamp', once_unstable)
    with timing.measure('pass'), timing.measure('authentications'):
        snapshot = claude_record.parse(path)
        assert len(attempts) == 2
        snapshot.certified_at = None
        assert claude_record.parse(path) is snapshot  # reinstalled by a scan, still a miss
        assert json_record._snapshots[path] is snapshot
        with path.open('ab') as stream:
            stream.write(b'{}\n')
        claude_record.parse(path)
        before = json_record._snapshots[path]
        with pytest.raises(record_file.PastBound):
            claude_record.parse(path, bound=1)
        assert json_record._snapshots[path] is before
    tick = finished(timing)
    counts = tick['total']
    assert counts['lookups'] == 4 and counts['misses'] == 3 and counts['unresolved'] == 1
    assert counts['hits'] == 0 and counts['unobserved'] == 1
    assert counts['recheck'] == counts['changed'] == counts['absent'] == counts['repeat_misses'] == 1
    assert tick['complete'] == 0 and counts['evictions'] == 0


@pytest.mark.parametrize('error', [OSError, ValueError])
def test_compatibility_cleanup_preserves_the_failure_without_counting_an_eviction(timing, tmp_path, monkeypatch, error):
    path = record(tmp_path, 'compatibility')
    cached = claude_record.parse(path)
    cached.certified_at = None
    failure = error('synthetic failure')

    def refused(*args):
        raise claude_record.CompatibilityRefusal('synthetic refusal')

    def failed(*args):
        json_record._snapshots[path] = cached  # give the real cleanup a member to discard
        raise failure

    monkeypatch.setattr(claude_record, '_scan_layout', refused)
    monkeypatch.setattr(json_record, '_parse_bytes', failed)
    expected = OSError if error is OSError else claude_record.CompatibilityRefusal
    with timing.measure('pass'), timing.measure('output_limits'):
        with pytest.raises(expected) as caught:
            claude_record.parse(path)
        if error is OSError:
            assert caught.value is failure
        else:
            assert str(caught.value) == 'synthetic refusal'
        assert path not in json_record._snapshots
    tick = finished(timing)
    counts = tick['total']
    assert counts['evictions'] == counts['hits'] == tick['complete'] == 0
    assert counts['misses'] == counts['unobserved'] == counts['recheck'] == 1


def test_replacement_and_non_admission_are_separate_from_eviction(timing, tmp_path):
    path = record(tmp_path, 'record')
    copy = tmp_path / 'copy'
    copy.write_bytes(path.read_bytes())
    with timing.measure('pass'), timing.measure('output_limits'):
        with json_record.passing():
            claude_record.parse(path)
        assert path not in json_record._snapshots
        claude_record.parse(path)
        copy.replace(path)
        digest = claude_record.parse(path).raw_digest
    tick = finished(timing)
    counts = tick['total']
    assert counts['absent'] == 2 and counts['changed'] == 1
    assert counts['repeat_misses'] == 2 and counts['after_eviction'] == 0
    assert counts['evictions'] == 0
    assert digest and digest not in json.dumps(tick) and str(path) not in json.dumps(tick)


def test_other_reads_and_interleaved_mail_cannot_charge_the_sweep(timing, tmp_path, monkeypatch):
    root, other = record(tmp_path, 'parent'), record(tmp_path, 'outside')
    child = tmp_path / 'agent-example.jsonl'
    child.write_text('{}\n')
    monkeypatch.setattr(json_record, '_CLAUDE_CACHE_COUNT', 1)
    visits = []

    def interrupt(*args, **kwargs):
        visits.append(claude_record.parse(other).stamp)

    svc = SimpleNamespace(_accounting_tick=True, next_mail_check=0, loop_stamp=lambda _: None,
                          heartbeat=lambda: None, drain_drops=interrupt, drain_deliveries=interrupt,
                          status_due=interrupt, status_reader=object())
    with timing.measure('pass'):
        with timing.measure('person_quiet'):
            claude_record.parse(root)
            claude_children.Leaf(child, 'example', (), None)
            assert list(json_record._snapshots) == [child]
            Service.mail_checkpoint(svc, 'person_quiet')
            Service.act_checkpoint(svc, SimpleNamespace(name='example'))
            with timing.measure('status'):
                interrupt()
            with ThreadPoolExecutor(max_workers=1) as worker:
                worker.submit(interrupt).result()
            with monkeypatch.context() as other_process:
                other_process.setattr(json_record, '_KEEP_ROWS', True)
                interrupt()
            claude_record.parse(root)
        interrupt()
    assert len(visits) == 10
    counts = finished(timing)['total']
    assert counts['lookups'] == counts['absent'] == 2 and counts['distinct'] == 1
    assert counts['evictions'] == counts['repeat_misses'] == 1
    assert counts['after_eviction'] == 0  # child's eviction was outside observation


def test_limits_and_diagnostic_failure_cannot_change_reads(timing, tmp_path, monkeypatch):
    a, b = record(tmp_path, 'private-a'), record(tmp_path, 'private-b')
    monkeypatch.setattr(service_projections, 'MAX_RECORDS', 1)
    monkeypatch.setattr(service_projections, 'LIMIT', 2)
    with timing.measure('pass'), timing.measure('compactions'):
        for path in (a, b, a):
            claude_record.parse(path)
        assert len(timing.projections.active.records) == 1
    tick = finished(timing)
    assert tick['overflow'] == 1 and tick['complete'] == 0
    assert tick['total']['lookups'] == 2 and tick['total']['distinct'] == 1
    assert timing.projections.active is None

    def failed(*args):
        raise ValueError('private-observer-error')

    monkeypatch.setattr(service_projections.Tick, 'observe', failed)
    monkeypatch.setattr(json_record, '_CLAUDE_CACHE_COUNT', 1)
    with timing.measure('pass'), timing.measure('compactions'):
        c = record(tmp_path, 'private-c')
        assert claude_record.parse(c).rows
        assert list(json_record._snapshots) == [c]
    failed_tick = finished(timing)
    assert failed_tick['error'] == 1 and failed_tick['complete'] == 0
    assert 'private' not in json.dumps([tick, failed_tick])


def test_exception_restores_observation_and_marks_missing_work(timing, tmp_path):
    path = record(tmp_path, 'failed')
    with timing.measure('pass'):
        with pytest.raises(ValueError), timing.measure('person_quiet'):
            claude_record.parse(path)
            raise ValueError('private')
        claude_record.parse(path)
    tick = finished(timing)
    assert tick['complete'] == tick['sweeps']['person_quiet']['completed'] == 0
    assert tick['total']['lookups'] == 1


def test_diagnostics_cannot_replace_a_reader_or_pass_failure(timing, tmp_path, monkeypatch):
    path = record(tmp_path, 'faults')
    failure = OSError('private read error')

    def broken(*args):
        raise RuntimeError('observer failure')

    def fail_open(*args):
        raise failure

    monkeypatch.setattr(service_projections.Tick, 'observe', broken)
    monkeypatch.setattr(service_projections.Tick, 'finish', broken)
    monkeypatch.setattr(record_file, 'open_record', fail_open)
    with pytest.raises(OSError) as caught, timing.measure('pass'), timing.measure('person_quiet'):
        claude_record.parse(path)
    assert caught.value is failure and timing.projections.active is None
    assert finished(timing) == dict(complete=0, error=1)


@pytest.mark.parametrize('compatibility', [False, True])
def test_same_sweep_decisions_and_reads_with_and_without_counts(timing, tmp_path, monkeypatch, compatibility):
    path = record(tmp_path, 'private-record')
    if compatibility:
        require_compatibility(path, monkeypatch)
    launched = SimpleNamespace(pane='example', pid=1, at=AT.isoformat(), harness='claude')
    adapter = claude.ClaudeHarness()
    seat = SimpleNamespace(record=lambda: path, launched=lambda: launched, harness=adapter,
                           trusted=tmp_path, session=SimpleNamespace(human=False))
    opened = []
    original = record_file.open_record

    def counted(source):
        opened.append(source)
        return original(source)

    monkeypatch.setattr(record_file, 'open_record', counted)

    def decisions(measure):
        json_record._snapshots.clear()
        opened.clear()
        with measure('pass'):
            with measure('compactions'):
                history = adapter.compactions(path)
            with measure('output_limits'):
                stop, state = output_limit._stop(seat)
            with measure('person_quiet'):
                quiet = person_quiet.read(seat, AT + timedelta(hours=1), ())
                stall = stalled_turn.read(seat, AT + timedelta(hours=1))
            with measure('authentications'):
                failure = adapter.state(path).failure
        assert state.turn_open is False and stall['open'] is False and quiet['reason'] is None
        assert history.digest == sha256(path.read_bytes()).hexdigest()
        assert json_record._snapshots[path].claude_full == compatibility
        return (history.count, history.reason, history.complete, stop, state.ended_at_limit,
                quiet, stall, failure, tuple(opened), tuple(json_record._snapshots))

    plain = decisions(lambda _: nullcontext())
    assert decisions(timing.measure) == plain
    tick = finished(timing)
    assert tick['complete'] == 1 and tick['total']['distinct'] == 1
    assert tick['sweeps']['person_quiet']['lookups'] == 2
    assert tick['total']['lookups'] == 5 and tick['total']['hits'] == 4
    assert 'private-record' not in json.dumps(tick)
