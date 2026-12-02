"""A retirement alert reflects due slices and work actually completed."""

import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from quarterdeck import lifecycle, post, post_retirement as retirement, retirement_proof, trusted_cache


@pytest.fixture
def actor(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    for folder in ('post/store', 'post/attempts', 'post/pending/builder'):
        (runtime / folder).mkdir(parents=True)
    clock = SimpleNamespace(wall=1000.0, mono=0.0, file=time.time_ns() + 100_000_000_000)
    monkeypatch.setattr(retirement.time, 'time', lambda: clock.wall)
    monkeypatch.setattr(retirement.time, 'monotonic', lambda: clock.mono)
    monkeypatch.setattr(trusted_cache, '_now', lambda: clock.file)
    logs = []
    service = SimpleNamespace(
        runtime=runtime, store=post.Store(runtime), attempts=post.Attempts(runtime),
        ledger=SimpleNamespace(catching_up=lambda: False),
        log=lambda event, **fields: logs.append((event, fields)))
    return service, clock, logs


def slice_at(actor, elapsed):
    service, clock, _ = actor
    clock.mono, clock.wall = elapsed, 1000.0 + elapsed
    retirement.due(service, idle=True)


def marker(actor):
    service, _, _ = actor
    return json.loads((service.runtime / retirement.STATUS).read_text())


def alert(actor):
    return retirement.reading(actor[0].runtime)


def stand_in(monkeypatch):
    outcome = SimpleNamespace(result={}, observation={})

    def run(service, **_):
        service.post_retirement_observation = dict(dict(phase='seat selection', candidates=1, blocked=False),
                                                 **outcome.observation)
        return dict(dict(attempts=0, journals=0, paused=True), **outcome.result)

    monkeypatch.setattr(retirement, 'run', run)
    return outcome


@pytest.mark.parametrize('progress', ['native_records_new', 'native_records_changed', 'seat_selections_completed',
                                      'attempts', 'journals', 'complete'])
def test_each_form_of_progress_resets_an_existing_streak(actor, monkeypatch, progress):
    outcome = stand_in(monkeypatch)
    for elapsed in (0, 75, 150, 225, 300):
        slice_at(actor, elapsed)
    assert alert(actor) == 'retirement stalled: seat selection'

    if progress == 'complete':
        outcome.result['paused'] = False
        outcome.observation['candidates'] = 0
    elif progress in ('attempts', 'journals'):
        outcome.result[progress] = 1
    else:
        outcome.observation[progress] = 1
    slice_at(actor, 375)
    assert alert(actor) is None
    assert not (actor[0].runtime / retirement.STATUS).exists()

    outcome.result.clear()
    outcome.observation.clear()
    slice_at(actor, 450)
    assert marker(actor) == dict(format=3, misses=1, since=1450, phase='seat selection')


def test_five_rapid_slices_still_wait_for_the_five_minute_floor(actor, monkeypatch):
    stand_in(monkeypatch)
    for elapsed in (0, 1, 2, 3, 4):
        slice_at(actor, elapsed)
    assert marker(actor)['misses'] == 5
    assert alert(actor) is None
    actor[1].wall = 1299.99
    assert alert(actor) is None
    actor[1].wall = 1300
    assert alert(actor) == 'retirement stalled: seat selection'
    assert len(actor[2]) == 5


def test_old_marker_supplies_no_streak_on_install(actor, monkeypatch):
    stand_in(monkeypatch)
    path = actor[0].runtime / retirement.STATUS
    path.write_text(json.dumps(dict(format=2, since=400, phase='moves', misses=2)))
    assert alert(actor) is None
    slice_at(actor, 300)
    assert marker(actor) == dict(format=3, misses=1, since=1300, phase='seat selection')
    assert alert(actor) is None
    for elapsed in (375, 450, 525, 600):
        slice_at(actor, elapsed)
    assert alert(actor) == 'retirement stalled: seat selection'


@pytest.mark.parametrize('reversed_clock', ['wall', 'mono'])
def test_a_clock_reversal_restarts_the_streak(actor, monkeypatch, reversed_clock):
    stand_in(monkeypatch)
    for elapsed in (0, 75, 150, 225, 300):
        slice_at(actor, elapsed)
    service, clock, _ = actor
    setattr(clock, reversed_clock, getattr(clock, reversed_clock) - 1)
    retirement.due(service, idle=True)
    assert alert(actor) is None
    assert marker(actor)['misses'] == 1 and marker(actor)['since'] == clock.wall


@pytest.fixture
def native(actor, tmp_path, monkeypatch):
    records = tuple(tmp_path / name for name in ('PRIVATE-SYNTHETIC-RECORD', 'PRIVATE-SYNTHETIC-OTHER'))
    for path in records:
        path.write_text('PRIVATE-SYNTHETIC-CONTENT')
    state = SimpleNamespace(sources=records, read=lambda: {})
    monkeypatch.setattr(retirement_proof, 'get', lambda _: SimpleNamespace(inputs=lambda _: iter(())))
    monkeypatch.setattr(retirement_proof, '_positive_inputs', lambda reader, path: state.read())

    def preliminary(service, records, messages, progress):
        progress.reads.retain(state.sources)
        return {'builder'}, {}, set(), len(state.sources)

    def candidates(current, reader, seat, old, eligibility, pinned, progress, *, targets):
        sources = tuple(((path, 'synthetic'), path) for path in state.sources)
        eligibility.evidence.native(SimpleNamespace(short='synthetic-lookup-key'), None, sources, {}, progress)
        return {}, {}, []

    monkeypatch.setattr(retirement, '_selection', preliminary)
    monkeypatch.setattr(retirement, '_locked_candidates', candidates)
    return state


def native_counts(actor):
    event, fields = actor[2][-1]
    assert event == 'post-retired'
    assert 'PRIVATE-SYNTHETIC' not in json.dumps(fields)
    assert {key for key in fields if key.startswith('native_records_')} == {
        'native_records_read', 'native_records_new', 'native_records_changed',
        'native_records_equal', 'native_records_failed'}
    return tuple(fields[name] for name in ('native_records_read', 'native_records_new', 'native_records_changed',
                                           'native_records_equal', 'native_records_failed', 'seat_selections_completed'))


def test_native_cache_eviction_keeps_the_stamp_and_reentry_earns_no_progress(actor, native):
    slice_at(actor, 0)
    assert native_counts(actor) == (1, 1, 0, 0, 0, 0)
    assert not (actor[0].runtime / retirement.STATUS).exists()
    reads = actor[0]._post_retirement_reads
    reads.retain(())
    slice_at(actor, 75)
    assert native_counts(actor) == (1, 0, 0, 1, 0, 0)
    assert marker(actor)['misses'] == 1
    Path(f'{native.sources[0]}-wal').write_text('PRIVATE-SYNTHETIC-WAL')
    slice_at(actor, 150)
    assert native_counts(actor) == (1, 0, 1, 0, 0, 0)
    assert not (actor[0].runtime / retirement.STATUS).exists()


def test_cache_hit_leaves_the_read_allowance_for_another_source(actor, native):
    slice_at(actor, 0)
    assert native_counts(actor) == (1, 1, 0, 0, 0, 0)
    slice_at(actor, 75)
    assert native_counts(actor) == (1, 1, 0, 0, 0, 1)
    slice_at(actor, 150)
    assert native_counts(actor) == (0, 0, 0, 0, 0, 1)


@pytest.mark.parametrize('failure', ['parse', 'young'])
def test_unproved_native_read_also_denies_selection_credit(actor, native, failure):
    native.sources = native.sources[:1]
    if failure == 'parse':
        def fail():
            raise ValueError('PRIVATE-SYNTHETIC-PARSE-ERROR')
        native.read = fail
    else:
        actor[1].file = 0  # a stable value from a source inside the timestamp window cannot be kept

    slice_at(actor, 0)
    assert native_counts(actor) == (1, 0, 0, 0, 1, 0)
    slice_at(actor, 1)
    assert native_counts(actor) == ((0, 0, 0, 0, 0, 0) if failure == 'parse' else (1, 0, 0, 0, 1, 0))
    for elapsed in (75, 150, 300):
        slice_at(actor, elapsed)
        assert native_counts(actor) == (1, 0, 0, 0, 1, 0)
    assert alert(actor) == 'retirement stalled: eligibility'

    native.read = lambda: {}
    actor[1].file = time.time_ns() + 100_000_000_000
    slice_at(actor, 375)
    assert native_counts(actor) == (1, 1, 0, 0, 0, 1)
    assert alert(actor) is None


def test_source_change_can_certify_a_read_before_an_earlier_retry_is_due(actor, native):
    native.sources = native.sources[:1]

    def fail():
        raise ValueError('PRIVATE-SYNTHETIC-PARSE-ERROR')

    native.read = fail
    slice_at(actor, 0)
    assert native_counts(actor) == (1, 0, 0, 0, 1, 0)
    native.read = lambda: {}
    native.sources[0].write_text('PRIVATE-SYNTHETIC-CHANGE')
    slice_at(actor, 1)
    assert native_counts(actor) == (1, 1, 0, 0, 0, 1)
    assert not (actor[0].runtime / retirement.STATUS).exists()


@pytest.mark.parametrize('interruption', ['busy', 'deadline'])
def test_interrupted_selection_does_not_count_as_completed(actor, monkeypatch, interruption):
    if interruption == 'busy':
        def busy(*args):
            raise lifecycle.Busy()
        monkeypatch.setattr(lifecycle, 'claim', busy)
    else:
        def pause(current, reader, seat, old, eligibility, pinned, progress, *, targets):
            actor[1].mono += retirement.SECONDS
            progress()
        monkeypatch.setattr(retirement, '_locked_candidates', pause)
    slice_at(actor, 0)
    assert native_counts(actor) == (0, 0, 0, 0, 0, 0)
    assert marker(actor)['misses'] == 1
