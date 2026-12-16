"""Superseded inbox-watch markers leave the attempts folder only when no reader can consult them."""

from collections import Counter
from contextlib import contextmanager
import functools
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import lifecycle, post, post_dir, watch_marker_retirement as sweep
from quarterdeck.service import Service


SEAT = 'quill'


@pytest.fixture(autouse=True)
def still_clock(monkeypatch):
    """A pass on the default budget reads a clock that never moves, so its result never depends on how long the
    machine takes: a test that means a pass to run out of time hands it a budget of none, or a clock of its own."""
    monkeypatch.setattr(sweep, 'run', functools.partial(sweep.run, clock=lambda: 0.0))


def generation(index):
    return f'{index:032x}'


def marker_data(index, *, seat=SEAT, second=None):
    second = index if second is None else second
    return dict(seat=seat, generation=generation(index), launch='c' * 64, watch=f'{4000 + index} 2034-01-02T00:00:{second:02d}.000000+00:00',
                process_start=str(9000 + index), launch_at='2034-01-02T00:00:00+00:00', launch_pid=52345,
                launch_pane='%21', launch_pool='synthetic', launch_harness='claude', previous=None)


def attempts(runtime):
    return runtime / 'post' / 'attempts'


def write_marker(runtime, index, *, offered=True, **fields):
    folder = attempts(runtime)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'.watch-{generation(index)}-{"offered" if offered else "unoffered"}'
    path.write_text(json.dumps(marker_data(index, **fields)) + '\n')
    return path


def canonical(runtime, index, *, seat=SEAT):
    folder = runtime / 'seats' / seat
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'watch-generation').write_text(generation(index) + '\n')


def bind(runtime, index, *, seat=SEAT, record='synthetic-record'):
    folder = runtime / 'trusted' / seat / 'watch-bindings' / record
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{generation(index)}.json').write_text('{}\n')


@pytest.fixture
def ship(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    attempts(runtime).mkdir(parents=True)
    ended = set()
    monkeypatch.setattr(sweep, '_watch_ended', lambda pid, start: pid in ended)
    logged = []
    service = SimpleNamespace(runtime=runtime, attempts=post.Attempts(runtime),
                              log=lambda event, **data: logged.append((event, data)))
    return SimpleNamespace(runtime=runtime, ended=ended, service=service, logged=logged)


def end(ship, *indexes):
    ship.ended.update(4000 + index for index in indexes)


def archived(runtime):
    folder = sweep.archive(runtime)
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def snapshot(runtime):
    """Every file's bytes under runtime/post and the reader-facing seat and trusted folders."""
    found = {}
    for root, _, files in os.walk(runtime):
        for name in files:
            path = os.path.join(root, name)
            if os.path.islink(path):
                found[os.path.relpath(path, runtime)] = ('link', os.readlink(path))
            elif '/locks/' not in path and not path.endswith('.lock'):
                with open(path, 'rb') as stream:
                    found[os.path.relpath(path, runtime)] = stream.read()
    return found


def test_a_finished_predecessor_moves_with_its_bytes_and_the_current_marker_stays(ship):
    old = write_marker(ship.runtime, 1)
    unoffered = write_marker(ship.runtime, 2, offered=False)
    current = write_marker(ship.runtime, 3)
    raw = {old.name: old.read_bytes(), unoffered.name: unoffered.read_bytes()}
    canonical(ship.runtime, 3)
    end(ship, 1, 2, 3)
    result = sweep.run(ship.service)
    assert result == dict(moved=2, examined=3, held={'current': 1}, paused=False)
    assert archived(ship.runtime) == sorted(raw)
    for name, data in raw.items():
        assert (sweep.archive(ship.runtime) / name).read_bytes() == data
        assert not (attempts(ship.runtime) / name).exists()
    assert current.exists()


def test_only_finished_unconsulted_markers_move(ship):
    canonical(ship.runtime, 9)
    write_marker(ship.runtime, 9)
    for index in range(1, 8):
        write_marker(ship.runtime, index)
    end(ship, 1, 3, 4, 5, 6, 7)                      # 2: its watcher still runs
    bind(ship.runtime, 3)                            # a durable binding: the record reader consults it
    (ship.runtime / 'post/watch-evidence' / generation(4)).mkdir(parents=True)  # an attempt not yet retired
    offers = ship.runtime / 'post/watch-offers'
    offers.mkdir(parents=True)
    (offers / 'other.json').write_text(json.dumps(dict(format=1, seat='other', generation=generation(5),
                                                       attempts=[], messages=[])))
    (ship.runtime / 'seats' / SEAT / 'watch-retirement.json').write_text(
        json.dumps(dict(format=1, generation=generation(6), reason='x')))
    before = snapshot(ship.runtime)
    result = sweep.run(ship.service)
    assert result['moved'] == 2 and result['held'] == {'cited': 4, 'current': 1, 'running': 1}
    assert archived(ship.runtime) == [f'.watch-{generation(i)}-offered' for i in (1, 7)]
    after = snapshot(ship.runtime)
    moved = {f'post/attempts/.watch-{generation(i)}-offered' for i in (1, 7)}
    assert {k: v for k, v in before.items() if k not in moved} == {
        k: v for k, v in after.items() if not k.startswith('post/retired/')}
    for name in moved:
        assert after['post/retired/watch-markers/' + name.rsplit('/', 1)[1]] == before[name]


def test_a_binding_in_any_seat_holds_the_marker_and_the_reader_finds_it_in_place(ship):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5)
    write_marker(ship.runtime, 1, offered=False)
    end(ship, 1)
    bind(ship.runtime, 1, seat='someone-else', record='another')
    assert sweep.run(ship.service)['held'] == {'cited': 1, 'current': 1}
    assert (attempts(ship.runtime) / f'.watch-{generation(1)}-unoffered').exists()


@pytest.mark.parametrize('fault', ['trusted-link', 'seat-link', 'bindings-link', 'record-link', 'offer-unreadable',
                                   'evidence-link'])
def test_an_incomplete_dependency_reading_holds_every_marker(ship, tmp_path, fault):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5)
    write_marker(ship.runtime, 1)
    end(ship, 1)
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    trusted = ship.runtime / 'trusted'
    if fault == 'trusted-link':
        trusted.symlink_to(elsewhere)
    elif fault == 'seat-link':
        trusted.mkdir()
        (trusted / SEAT).symlink_to(elsewhere)
    elif fault == 'bindings-link':
        (trusted / SEAT).mkdir(parents=True)
        (trusted / SEAT / 'watch-bindings').symlink_to(elsewhere)
    elif fault == 'record-link':
        (trusted / SEAT / 'watch-bindings').mkdir(parents=True)
        (trusted / SEAT / 'watch-bindings' / 'record').symlink_to(elsewhere)
    elif fault == 'offer-unreadable':
        (ship.runtime / 'post/watch-offers').mkdir(parents=True)
        (ship.runtime / 'post/watch-offers/x.json').write_text('{not json')
    else:
        (ship.runtime / 'post/watch-evidence').symlink_to(elsewhere)
    before = snapshot(ship.runtime)
    result = sweep.run(ship.service)
    assert result['moved'] == 0 and result['held'] == {'incomplete': 2}
    assert snapshot(ship.runtime) == before


@pytest.mark.parametrize('fault', ['no-canonical', 'canonical-unmarked', 'canonical-older', 'canonical-other-seat',
                                   'canonical-pair', 'warning-unreadable', 'seat-link'])
def test_a_marker_not_proved_superseded_stays(ship, tmp_path, fault):
    write_marker(ship.runtime, 1, second=10)
    end(ship, 1, 2)
    if fault != 'no-canonical':
        canonical(ship.runtime, 2)
    if fault == 'canonical-older':
        write_marker(ship.runtime, 2, second=5)  # the newer marker never became canonical: a cut registration
    elif fault == 'canonical-other-seat':
        write_marker(ship.runtime, 2, seat='other', second=20)
    elif fault == 'canonical-pair':
        write_marker(ship.runtime, 2, second=20)
        write_marker(ship.runtime, 2, offered=False, second=20)
    elif fault == 'warning-unreadable':
        write_marker(ship.runtime, 2, second=20)
        (ship.runtime / 'seats' / SEAT / 'watch-retirement.json').write_text('{torn')
    elif fault == 'seat-link':
        write_marker(ship.runtime, 2, second=20)
        real = tmp_path / 'real-seat'
        (ship.runtime / 'seats' / SEAT).rename(real)
        (ship.runtime / 'seats' / SEAT).symlink_to(real)
    before = snapshot(ship.runtime)
    result = sweep.run(ship.service)
    assert result['moved'] == 0
    assert archived(ship.runtime) == []
    assert snapshot(ship.runtime) == before


@pytest.mark.parametrize('fault', ['pair', 'malformed', 'oversize', 'wrong-generation', 'extra-field', 'link',
                                   'hard-link', 'directory', 'untimed'])
def test_unreadable_malformed_ambiguous_or_unsafe_markers_stay(ship, tmp_path, fault):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    end(ship, 1)
    path = attempts(ship.runtime) / f'.watch-{generation(1)}-offered'
    data = marker_data(1)
    if fault == 'pair':
        write_marker(ship.runtime, 1)
        write_marker(ship.runtime, 1, offered=False)
    elif fault == 'malformed':
        path.write_text('{"seat": ')
    elif fault == 'oversize':
        path.write_text(json.dumps(dict(data, previous='x' * 5000)))
    elif fault == 'wrong-generation':
        path.write_text(json.dumps(dict(data, generation=generation(7))))
    elif fault == 'extra-field':
        path.write_text(json.dumps(dict(data, extra=1)))
    elif fault == 'link':
        target = tmp_path / 'target'
        target.write_text(json.dumps(data))
        path.symlink_to(target)
    elif fault == 'hard-link':
        write_marker(ship.runtime, 1)
        os.link(path, tmp_path / 'second-name')
    elif fault == 'directory':
        path.mkdir()
    else:
        path.write_text(json.dumps(dict(data, watch='4001 2034-01-02T00:00:01')))
    before = snapshot(ship.runtime)
    result = sweep.run(ship.service)
    assert result['moved'] == 0 and result['held'].get('current') == 1 and sum(result['held'].values()) == 2
    assert snapshot(ship.runtime) == before


def test_an_archive_collision_holds_both_files(ship):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    path = write_marker(ship.runtime, 1)
    end(ship, 1)
    sweep.archive(ship.runtime).mkdir(parents=True)
    (sweep.archive(ship.runtime) / path.name).write_text('an earlier copy\n')
    before = snapshot(ship.runtime)
    assert sweep.run(ship.service)['held'] == {'collision': 1, 'current': 1}
    assert snapshot(ship.runtime) == before


def test_an_archived_partner_name_is_a_conflict(ship):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    path = write_marker(ship.runtime, 1, offered=False)
    end(ship, 1)
    sweep.archive(ship.runtime).mkdir(parents=True)
    (sweep.archive(ship.runtime) / f'.watch-{generation(1)}-offered').write_text('moved earlier\n')
    assert sweep.run(ship.service)['held'] == {'conflict': 1, 'current': 1}
    assert path.exists()


def race(monkeypatch, action):
    """Run ``action`` once the lifecycle claim is held, before the locked recheck."""
    real = lifecycle.claim

    @contextmanager
    def claim(runtime, name, **kwargs):
        with real(runtime, name, **kwargs):
            action()
            yield

    monkeypatch.setattr(lifecycle, 'claim', claim)


@pytest.mark.parametrize('change', ['binding', 'evidence', 'reregistered', 'rewritten', 'offered', 'removed',
                                    'archived'])
def test_the_locked_recheck_decides(ship, monkeypatch, change):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    path = write_marker(ship.runtime, 1, offered=False)
    end(ship, 1)

    def act():
        if change == 'binding':
            bind(ship.runtime, 1)
        elif change == 'evidence':
            (ship.runtime / 'post/watch-evidence' / generation(1)).mkdir(parents=True)
        elif change == 'reregistered':
            canonical(ship.runtime, 1)
        elif change == 'rewritten':
            path.write_text(json.dumps(dict(marker_data(1), seat='other')) + '\n')
        elif change == 'offered':
            path.rename(path.with_name(f'.watch-{generation(1)}-offered'))
        elif change == 'removed':
            path.unlink()
        else:
            sweep.archive(ship.runtime).mkdir(parents=True)
            (sweep.archive(ship.runtime) / path.name).write_text('raced\n')

    race(monkeypatch, act)
    result = sweep.run(ship.service)
    if change == 'offered':
        assert result['moved'] == 1  # the same finished generation under its other name: still finished
        assert archived(ship.runtime) == [f'.watch-{generation(1)}-offered']
    else:
        assert result['moved'] == 0
        assert archived(ship.runtime) in ([], [path.name])
        if change not in ('removed', 'archived'):
            assert path.exists()


def test_a_busy_seat_is_tried_again(ship, monkeypatch):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    path = write_marker(ship.runtime, 1)
    end(ship, 1)
    with lifecycle.claim(ship.runtime, SEAT):
        result = sweep.run(ship.service)
    assert result['held'] == {'busy': 1, 'current': 1} and path.exists()
    assert sweep.run(ship.service)['moved'] == 1


def test_a_bounded_pass_resumes_from_its_cursor_and_a_cycle_ends(ship):
    canonical(ship.runtime, 99)
    write_marker(ship.runtime, 99, second=59)
    for index in range(1, 11):
        write_marker(ship.runtime, index)
    end(ship, *range(1, 9))  # 9 and 10 still run: held every cycle
    results = [sweep.run(ship.service, limit=3) for _ in range(4)]
    assert [r['paused'] for r in results] == [True, True, True, False]
    assert [r['examined'] for r in results] == [3, 3, 3, 2]
    assert sum(r['moved'] for r in results) == 8 and len(archived(ship.runtime)) == 8
    assert ship.service.watch_marker_cursor == ''
    again = sweep.run(ship.service, limit=3)
    assert again == dict(moved=0, examined=3, held={'current': 1, 'running': 2}, paused=False)


def test_a_cycle_of_held_markers_ends_and_waits_its_interval(ship):
    canonical(ship.runtime, 99)
    write_marker(ship.runtime, 99, second=59)
    for index in range(1, 8):
        write_marker(ship.runtime, index)
    results = [sweep.run(ship.service, limit=3) for _ in range(3)]
    assert [r['paused'] for r in results] == [True, True, False]
    Service.retire_watch_markers(ship.service)
    assert ship.service.watch_marker_due > 0  # a full cycle of holds is not run again on the next pass


def test_a_pass_out_of_time_moves_nothing_and_keeps_its_place(ship):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    write_marker(ship.runtime, 1)
    end(ship, 1)
    result = sweep.run(ship.service, seconds=0)
    assert result['moved'] == 0 and result['paused']
    assert ship.service.watch_marker_cursor == ''
    assert sweep.run(ship.service)['moved'] == 1


def test_a_move_cut_after_its_rename_resumes_without_a_second_copy(ship, monkeypatch):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    path = write_marker(ship.runtime, 1)
    raw = path.read_bytes()
    end(ship, 1)
    real = post_dir.read_bytes

    def cut(target, limit=None):
        if target.parent == sweep.archive(ship.runtime):
            raise OSError('synthetic cut after the rename')
        return real(target, limit=limit)

    monkeypatch.setattr(post_dir, 'read_bytes', cut)
    assert sweep.run(ship.service)['held'] == {'current': 1, 'unreadable': 1}
    monkeypatch.setattr(post_dir, 'read_bytes', real)
    assert not path.exists() and (sweep.archive(ship.runtime) / path.name).read_bytes() == raw
    assert sweep.run(ship.service) == dict(moved=0, examined=1, held={'current': 1}, paused=False)
    assert archived(ship.runtime) == [path.name]


def test_a_move_cut_before_its_rename_leaves_the_marker_in_place(ship, monkeypatch):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    path = write_marker(ship.runtime, 1)
    raw = path.read_bytes()
    end(ship, 1)
    real = post_dir.rename

    def cut(source, destination):
        raise OSError('synthetic cut before the rename')

    monkeypatch.setattr(post_dir, 'rename', cut)
    assert sweep.run(ship.service)['held'] == {'current': 1, 'unreadable': 1}
    assert path.read_bytes() == raw
    monkeypatch.setattr(post_dir, 'rename', real)
    assert sweep.run(ship.service)['moved'] == 1
    assert (sweep.archive(ship.runtime) / path.name).read_bytes() == raw


def test_the_plan_reads_without_changing_anything(ship):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    write_marker(ship.runtime, 1)
    write_marker(ship.runtime, 2)
    end(ship, 1)
    before = snapshot(ship.runtime)
    assert sweep.plan(ship.runtime) == {generation(1): 'move', generation(2): 'running', generation(5): 'current'}
    assert snapshot(ship.runtime) == before


def test_the_service_duty_logs_counts_only_and_keeps_its_interval(ship):
    canonical(ship.runtime, 5)
    write_marker(ship.runtime, 5, second=30)
    write_marker(ship.runtime, 1)
    end(ship, 1)
    Service.retire_watch_markers(ship.service)
    assert ship.logged == [('watch-markers-retired', dict(moved=1, examined=2, held={'current': 1}, paused=False))]
    write_marker(ship.runtime, 2)
    end(ship, 2)
    Service.retire_watch_markers(ship.service)
    assert len(ship.logged) == 1  # within the interval
    ship.service.watch_marker_due = 0
    Service.retire_watch_markers(ship.service)
    assert ship.logged[-1] == ('watch-markers-retired', dict(moved=1, examined=2, held={'current': 1}, paused=False))
    ship.service.watch_marker_due = 0
    Service.retire_watch_markers(ship.service)
    assert len(ship.logged) == 2  # nothing moved and the same holds: no line


def test_an_empty_or_missing_attempts_folder_is_a_quiet_pass(tmp_path):
    logged = []
    service = SimpleNamespace(runtime=tmp_path / 'runtime', attempts=post.Attempts(tmp_path / 'runtime'),
                              log=lambda *a, **k: logged.append(a))
    assert sweep.run(service) == dict(moved=0, examined=0, held={}, paused=False)
    Service.retire_watch_markers(service)
    assert logged == []  # a pass with nothing to say writes no line


def test_a_service_without_a_runtime_skips_the_duty():
    Service.retire_watch_markers(SimpleNamespace(log=None))


# -- the pass budget: an injected clock, synthetic contention, measured work --------------------------------------


class Ticks:
    """A clock that moves one step at every reading: a pass's budget in seconds is its number of budget checks."""

    def __init__(self):
        self.now = 0

    def __call__(self):
        self.now += 1
        return self.now


def store(ship, count, *, running=(), bound=()):
    """``count`` predecessors of a canonical generation 10_000, all ended unless ``running``."""
    canonical(ship.runtime, 10_000)
    write_marker(ship.runtime, 10_000, second=59)
    for index in range(1, count + 1):
        write_marker(ship.runtime, index, offered=index % 2 == 0, second=index % 59)
    end(ship, *(index for index in range(1, count + 1) if index not in running))
    for index in bound:
        bind(ship.runtime, index)


def checks(ship, **kwargs):
    """The budget checks one unbounded pass makes, counted on a Ticks clock; the pass runs on a copy of the state."""
    clock = Ticks()
    cursor = getattr(ship.service, 'watch_marker_cursor', '')
    result = sweep.run(ship.service, seconds=10**9, clock=clock, **kwargs)
    return clock.now - 1, result, cursor  # the first reading sets the deadline


def drain(ship, seconds, *, limit=sweep.BATCH, passes=10_000):
    """Run passes of ``seconds`` checks until a cycle ends; every pass's result."""
    results = []
    for _ in range(passes):
        results.append(sweep.run(ship.service, limit=limit, seconds=seconds, clock=Ticks()))
        if not results[-1]['paused']:
            return results
    raise AssertionError('no cycle end')


@pytest.mark.parametrize('seconds', range(0, 40))
def test_a_pass_spent_at_any_check_keeps_every_unfinished_marker_and_resumes(ship, seconds):
    store(ship, 12, running=(3, 8), bound=(5,))
    raw = {path.name: path.read_bytes() for path in attempts(ship.runtime).iterdir()}
    expected = {f'.watch-{generation(i)}-{"offered" if i % 2 == 0 else "unoffered"}'
                for i in range(1, 13) if i not in (3, 5, 8)}
    first = sweep.run(ship.service, seconds=seconds, clock=Ticks())
    # Every movable marker the cursor has passed has moved; the rest wait in place, unchanged.
    cursor = ship.service.watch_marker_cursor if first['paused'] else 'f' * 32
    for name in expected:
        if name[7:39] <= cursor:
            assert (sweep.archive(ship.runtime) / name).exists()
    for path in attempts(ship.runtime).iterdir():
        assert path.read_bytes() == raw[path.name]
    results = [first] + (drain(ship, 10**9) if first['paused'] else [])
    assert set(archived(ship.runtime)) == expected
    for name in expected:
        assert (sweep.archive(ship.runtime) / name).read_bytes() == raw[name]
    assert sum(r['moved'] for r in results) == len(expected)
    assert ship.service.watch_marker_cursor == ''


def test_a_pass_out_of_time_in_its_dependency_reading_decides_nothing_and_waits_its_interval(ship, monkeypatch):
    store(ship, 4)
    before = snapshot(ship.runtime)
    calls = []
    real = sweep.bound_generations

    def reading(runtime, budget=None, wanted=None):
        calls.append(wanted)
        budget.deadline = budget.clock()  # its time runs out within the reading
        return real(runtime, budget, wanted)

    monkeypatch.setattr(sweep, 'bound_generations', reading)
    result = sweep.run(ship.service)
    assert result == dict(moved=0, examined=0, held={}, paused=True)
    assert calls == [None] and ship.service.watch_marker_cursor == '' and snapshot(ship.runtime) == before
    monkeypatch.setattr(sweep, 'run', lambda service: result)
    Service.retire_watch_markers(ship.service)
    assert ship.service.watch_marker_due > 0  # no progress: not run again pass after pass


def test_a_pass_that_paused_after_deciding_runs_again_at_once(ship, monkeypatch):
    store(ship, 4)
    monkeypatch.setattr(sweep, 'run', lambda service: dict(moved=1, examined=1, held={}, paused=True))
    sweep.due(ship.service)
    assert ship.service.watch_marker_due <= sweep.time.monotonic()


@pytest.mark.parametrize('lock', ['lifecycle', 'admission', 'attempts'])
def test_a_held_lock_is_tried_once_without_waiting(ship, monkeypatch, lock):
    store(ship, 3)
    sleeps = []
    monkeypatch.setattr(sweep.time, 'sleep', sleeps.append)  # lifecycle, post and ship_locks share this module
    holder = {'lifecycle': lambda: lifecycle.claim(ship.runtime, SEAT),
              'admission': lambda: post.admission(ship.runtime, SEAT, wait=0),
              'attempts': lambda: post.Attempts(ship.runtime)._locked(wait=0)}[lock]
    before = snapshot(ship.runtime)
    with holder():
        result = sweep.run(ship.service)
    assert sleeps == []
    assert result == dict(moved=0, examined=4, held={'busy': 3, 'current': 1}, paused=False)
    assert snapshot(ship.runtime) == before
    assert sweep.run(ship.service)['moved'] == 3  # held for one cycle, moved on the next


def spent_after(moved, count):
    """A clock that stands still until this pass has moved ``count`` markers, then reads far past any budget."""
    start = sum(moved.values())
    return lambda: 0.0 if sum(moved.values()) - start < count else float(10**9)


@pytest.mark.parametrize('clock', ['spent-after-three-moves', 'monotonic'])
def test_no_folder_is_listed_beneath_the_attempts_lock(ship, monkeypatch, clock):
    store(ship, 30, bound=(4,))
    for index in range(1, 400):  # the attempts folder's other files: delivery attempts
        (attempts(ship.runtime) / f'msg-{index}-a.json').write_text('{}\n')
    expected = {f'.watch-{generation(i)}-{"offered" if i % 2 == 0 else "unoffered"}' for i in range(1, 31) if i != 4}
    locked, listed, moved = [], [], Counter()
    real_lock, real_list, real_listdir = post.Attempts._locked, post_dir.list_children, os.listdir
    real_move = sweep._move

    @contextmanager
    def watched(self, wait=None):
        with real_lock(self, wait):
            locked.append(True)
            try:
                yield
            finally:
                locked.pop()

    def list_children(directory, **kwargs):
        if locked:
            listed.append(str(directory))
        return real_list(directory, **kwargs)

    def listdir(path='.'):
        if locked:
            listed.append(path if isinstance(path, str) else 'descriptor')
        return real_listdir(path)

    def move(runtime, marker):
        done = real_move(runtime, marker)
        if done:
            moved[marker[0]] += 1
        return done

    monkeypatch.setattr(post.Attempts, '_locked', watched)
    monkeypatch.setattr(post_dir, 'list_children', list_children)
    monkeypatch.setattr(sweep.os, 'listdir', listdir)
    monkeypatch.setattr(sweep, '_move', move)
    # Passes on the production budget until a cycle ends; a pass that runs out of time resumes at its cursor.
    results = []
    for _ in range(100):
        reading = spent_after(moved, 3) if clock == 'spent-after-three-moves' else sweep.time.monotonic
        results.append(sweep.run(ship.service, clock=reading))
        if not results[-1]['paused']:
            break
    else:
        raise AssertionError('no cycle end')
    if clock == 'spent-after-three-moves':  # every pass but the last runs out of time after its third move
        assert [r['moved'] for r in results] == [3] * 9 + [2]
        assert [r['paused'] for r in results] == [True] * 9 + [False]
        assert [r['held'] for r in results] == [{'cited': 1, 'current': 1}] + [{'current': 1}] * 9
    assert sum(r['moved'] for r in results) == 29
    assert moved == Counter(expected)  # every finished marker moved once, none twice
    assert set(archived(ship.runtime)) == expected and ship.service.watch_marker_cursor == ''
    # Beneath the lock: the trusted folders' seat and record folders, and the offers, one file a seat; never the
    # attempts folder, the archive or the evidence folder.
    assert not any(path.endswith(('attempts', 'watch-markers', 'watch-evidence')) for path in listed)


def test_measured_work_a_pass_progresses_once_its_budget_passes_the_fixed_reading(ship):
    store(ship, 600, bound=range(1, 600, 7))
    total, whole, _ = checks(ship, limit=200)
    assert whole['paused'] and whole['examined'] == 200
    for path in sweep.archive(ship.runtime).iterdir():  # put the first pass's moves back: measure from the start
        path.rename(attempts(ship.runtime) / path.name)
    ship.service.watch_marker_cursor = ''
    # The fixed reading before the first decision: the listing, every binding folder and the offers.
    clock = Ticks()
    fixed = sweep.run(ship.service, limit=200, seconds=0, clock=clock)
    assert fixed['examined'] == 0
    spent = [sweep.run(ship.service, limit=200, seconds=seconds, clock=Ticks()) for seconds in (1, 2, 3)]
    assert all(r['examined'] == 0 and r['paused'] for r in spent)
    assert ship.service.watch_marker_cursor == ''  # nothing decided: its place is kept
    # A budget a little past the fixed reading decides markers, and a cycle of such passes ends with everything.
    results = drain(ship, 40)
    assert all(r['examined'] > 0 for r in results)
    assert len(archived(ship.runtime)) == 600 - len(range(1, 600, 7))
    # Every check is one unit of work: a whole window of 200 costs the same order of checks as the markers it reads.
    assert total < 200 * 10
