"""Real registrations, a real binding and the record reader: a sweep leaves every historical reading as it was."""

import functools
import json
from types import SimpleNamespace

import pytest

from quarterdeck import inbox_watch, post, watch_marker_retirement as sweep
from quarterdeck.harness import claude, claude_watch, json_record
from quarterdeck.harness.claude_background import STOPPED_RESUME

from .test_claude_own_watch import resume_notice, record, started_watch
from .test_claude_watch_resume_binding import append, bind, current_seat, launch, register


@pytest.fixture(autouse=True)
def still_clock(monkeypatch):
    """A sweep pass reads a clock that never moves, so its result never depends on how long the machine takes."""
    monkeypatch.setattr(sweep, 'run', functools.partial(sweep.run, clock=lambda: 0.0))


def readings(path):
    """The stopped-watch reading of the whole record, and the absence ruling for each binding, read afresh."""
    json_record.release(path)
    state = claude.state(path)
    folder = claude_watch.bindings_path(path)
    absence = {}
    for binding in sorted(folder.glob('*.json')):
        data = json.loads(binding.read_text())
        try:
            absence[binding.name] = claude_watch._no_offer(folder, data)
        except Exception as error:  # the reader's own refusal is a reading too
            absence[binding.name] = type(error).__name__
    return (state.queue_error, state.pending_tools, state.consumed), absence


def three_generations(tmp_path, monkeypatch, *, offered_bound=False):
    """A bound first watch, an unbound second, and a third that is canonical; the first two ended."""
    path = record(tmp_path, started_watch())
    current = [launch(path, -1)]
    seat = current_seat(path, current)
    runtime = seat.ship.runtime
    first = register(seat, 1.5, monkeypatch)
    bind(seat)
    if offered_bound:
        inbox_watch.begin_attempt(runtime, first['generation'])
    inbox_watch.retire(runtime, seat.name, first)
    second = register(seat, 2.5, monkeypatch)
    inbox_watch.begin_attempt(runtime, second['generation'])
    inbox_watch.retire(runtime, seat.name, second)
    current[0] = launch(path, 5, resume=True)
    third = register(seat, 7.5, monkeypatch)
    inbox_watch.retire(runtime, seat.name, third)
    append(path, resume_notice())
    return path, runtime, (first, second, third)


@pytest.mark.parametrize('offered_bound', [False, True], ids=['bound-unoffered', 'bound-offered'])
def test_a_sweep_moves_only_the_unbound_predecessor_and_every_reading_is_unchanged(tmp_path, monkeypatch,
                                                                                    offered_bound):
    path, runtime, (first, second, third) = three_generations(tmp_path, monkeypatch, offered_bound=offered_bound)
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda *_: True)
    before = readings(path)
    assert before[0][0] == (STOPPED_RESUME if offered_bound else None)  # an offered generation proves no absence
    assert sweep.plan(runtime) == {first['generation']: 'cited', second['generation']: 'move',
                                   third['generation']: 'current'}
    folder = runtime / 'post' / 'attempts'
    moved = f".watch-{second['generation']}-offered"
    raw = (folder / moved).read_bytes()
    service = SimpleNamespace(runtime=runtime, attempts=post.Attempts(runtime), log=lambda *a, **k: None)
    assert sweep.run(service) == dict(moved=1, examined=3, held={'cited': 1, 'current': 1}, paused=False)
    assert (sweep.archive(runtime) / moved).read_bytes() == raw and not (folder / moved).exists()
    assert readings(path) == before
    # The next registration still finds its canonical predecessor, and binds as before.
    assert inbox_watch._attempt_marker(runtime, third['generation'])['generation'] == third['generation']


def test_a_running_original_watcher_keeps_every_marker(tmp_path, monkeypatch):
    path, runtime, generations = three_generations(tmp_path, monkeypatch)
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda *_: False)
    before = readings(path)
    names = sorted(p.name for p in (runtime / 'post' / 'attempts').iterdir())
    service = SimpleNamespace(runtime=runtime, attempts=post.Attempts(runtime), log=lambda *a, **k: None)
    assert sweep.run(service)['moved'] == 0
    assert sorted(p.name for p in (runtime / 'post' / 'attempts').iterdir()) == names
    assert readings(path) == before


def test_the_readings_see_a_bound_marker_moved_by_hand(tmp_path, monkeypatch):
    """The control: the comparison above can fail. Moving the bound marker, which the sweep never does, changes
    the absence ruling the record reader makes."""
    path, runtime, (first, _, _) = three_generations(tmp_path, monkeypatch)
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda *_: True)
    before = readings(path)
    marker = runtime / 'post' / 'attempts' / f".watch-{first['generation']}-unoffered"
    sweep.archive(runtime).mkdir(parents=True)
    marker.rename(sweep.archive(runtime) / marker.name)
    after = readings(path)
    assert before[1] != after[1]
