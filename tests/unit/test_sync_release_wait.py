"""A sync never interrupts a release look (release_quiet): it holds every release source's poll lock, waiting within
its bound for a running look; meanwhile no look begins; at the bound nothing is journalled or stopped. Deterministic:
an injected clock and sleep, and synthetic looks that hold the same poll lock a real look holds."""
from __future__ import annotations

import fcntl
import os
import stat
from types import SimpleNamespace

import pytest

from quarterdeck import install, release_discovery, release_quiet, servicectl
from quarterdeck import ship as shipmod

from .test_tended_sync import A, declaration


class Clock:
    """monotonic and sleep for the wait: a sleep advances the clock, and may end a look at a given time."""

    def __init__(self, ends=None):
        self.now, self.slept, self.ends = 0.0, [], dict(ends or {})

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        for at, end in list(self.ends.items()):
            if self.now >= at:
                end()
                del self.ends[at]


def source(runtime, name, *, mode=0o600):
    folder = runtime / 'program-releases' / name
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(runtime / 'program-releases', 0o700)
    os.chmod(folder, 0o700)
    lock = folder / 'poll.lock'
    lock.touch()
    os.chmod(lock, mode)
    return lock


def look(lock):
    """A running look of this source: its poll lock held by another open file, as the service's thread holds it."""
    fd = os.open(lock, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def begins(lock) -> bool:
    """Whether a look starting now would run: it takes the poll lock exactly as every look does."""
    with release_discovery.poll_lock(lock) as owned:
        return owned


def test_with_no_release_folder_and_nothing_declared_nothing_is_made_or_held(tmp_path):
    with release_quiet.held(tmp_path) as sources:
        assert sources == []
    assert not (tmp_path / 'program-releases').exists()


@pytest.mark.parametrize('names', [('codex',), ('claude', 'codex'), ('claude', 'codex', 'opencode')])
def test_free_locks_are_held_at_once_and_no_look_begins_meanwhile(tmp_path, names):
    locks = [source(tmp_path, name) for name in names]
    clock = Clock()
    with release_quiet.held(tmp_path, monotonic=clock.monotonic, sleep=clock.sleep) as sources:
        assert sources == sorted(names) and clock.slept == []
        assert not any(begins(lock) for lock in locks), 'a look started meanwhile finds its lock held and returns'
    assert all(begins(lock) for lock in locks), 'released with the install lock'


@pytest.mark.parametrize('ends_after', [1.0, 5.0, release_quiet.WAIT - 1])
def test_a_running_look_is_waited_for_and_held_once_it_ends(tmp_path, ends_after):
    lock = source(tmp_path, 'codex')
    running = look(lock)
    clock = Clock({ends_after: lambda: os.close(running)})
    with release_quiet.held(tmp_path, monotonic=clock.monotonic, sleep=clock.sleep) as sources:
        assert sources == ['codex'] and not begins(lock)
    assert clock.now >= ends_after and clock.now <= release_quiet.WAIT


@pytest.mark.parametrize('wait', [0.0, 3.0, release_quiet.WAIT])
def test_a_look_still_running_at_the_bound_refuses_and_is_left_running(tmp_path, wait):
    codex, claude = source(tmp_path, 'codex'), source(tmp_path, 'claude')
    running = look(codex)
    clock = Clock()
    try:
        with pytest.raises(release_quiet.Looking, match='release look is running for codex') as refused:
            with release_quiet.held(tmp_path, wait=wait, monotonic=clock.monotonic, sleep=clock.sleep):
                pytest.fail('nothing runs inside a refused hold')
        assert refused.value.sources == ['codex'] and clock.now == wait and sum(clock.slept) == wait
        assert begins(claude), 'nothing is kept held after the refusal'
        assert not begins(codex), 'the running look keeps its lock and runs on'
    finally:
        os.close(running)


def test_the_bound_is_twenty_minutes_and_read_when_the_sync_waits(tmp_path, monkeypatch):
    assert release_quiet.WAIT == 1200
    lock = source(tmp_path, 'codex')
    running = look(lock)
    monkeypatch.setattr(release_quiet, 'WAIT', 2.0)
    clock = Clock()
    try:
        with pytest.raises(release_quiet.Looking):
            with release_quiet.held(tmp_path, monotonic=clock.monotonic, sleep=clock.sleep):
                pass
        assert clock.now == 2.0
    finally:
        os.close(running)


def test_a_declared_source_that_never_looked_gets_its_lock_made_and_held(tmp_path):
    with release_quiet.held(tmp_path, ('codex',)) as sources:
        lock = tmp_path / 'program-releases' / 'codex' / 'poll.lock'
        assert sources == ['codex'] and not begins(lock), 'its first look, begun meanwhile, meets the same lock'
        assert stat.S_IMODE(lock.stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / 'program-releases' / 'codex').stat().st_mode) == 0o700
    assert not (tmp_path / 'program-releases' / 'claude').exists(), 'an undeclared source is not made'


@pytest.mark.parametrize('fault', ['lock mode', 'folder mode', 'lock is a folder'])
def test_a_lock_that_cannot_be_proved_the_ships_own_refuses_and_holds_nothing(tmp_path, fault):
    free = source(tmp_path, 'claude')
    if fault == 'lock mode':
        source(tmp_path, 'codex', mode=0o644)
    elif fault == 'folder mode':
        source(tmp_path, 'codex')
        os.chmod(tmp_path / 'program-releases' / 'codex', 0o755)
    else:
        (tmp_path / 'program-releases' / 'codex' / 'poll.lock').mkdir(parents=True)
        os.chmod(tmp_path / 'program-releases' / 'codex', 0o700)
    with pytest.raises(release_quiet.Looking, match='cannot be read') as refused:
        with release_quiet.held(tmp_path):
            pytest.fail('nothing runs inside a refused hold')
    assert 'codex' in refused.value.doubt and begins(free)


# -- the sync: held from its last safe boundary to the release of its install lock -----------------------------------

def ship_at(tmp_path, monkeypatch):
    folder = tmp_path / 'ship'
    folder.mkdir()
    (folder / 'ship.toml').write_text(declaration('alone'))
    loaded = shipmod.load(folder)
    monkeypatch.setattr(install, 'recover', lambda ship: [])
    monkeypatch.setattr(install, '_recover', lambda ship, data, **kw: [])
    monkeypatch.setattr(install.copy_state, 'select', lambda *a, **k: SimpleNamespace(qd=None, fact=None, state=None))
    monkeypatch.setattr(servicectl, 'stop', lambda runtime: pytest.fail('the service was stopped'))
    return loaded


def sync(ship, tmp_path):
    return install.upgrade(ship, A, None, target=(tmp_path, A), archive=install.SyncArchive(A, b'', False),
                           quiet=lambda: None)


def test_a_sync_meeting_a_running_look_refuses_at_the_bound_with_nothing_journalled_or_stopped(tmp_path, monkeypatch):
    ship = ship_at(tmp_path, monkeypatch)
    lock = source(ship.runtime, 'codex')
    running = look(lock)
    monkeypatch.setattr(release_quiet, 'WAIT', 0.0)
    try:
        with pytest.raises(install.NotQuiet, match='release look is running for codex'):
            sync(ship, tmp_path)
        assert install._state(ship.runtime).get('pending') is None
        assert not begins(lock), 'the look runs on'
    finally:
        os.close(running)


class Reached(Exception):
    pass


def test_a_sync_holds_every_look_from_its_boundary_until_its_install_lock_is_released(tmp_path, monkeypatch):
    ship = ship_at(tmp_path, monkeypatch)
    locks = [source(ship.runtime, name) for name in ('claude', 'codex')]
    seen = []

    def snapshot(*args, **kwargs):  # the first act after the boundary: the journal, then the stop
        seen.append([begins(lock) for lock in locks])
        raise Reached
    monkeypatch.setattr(install, '_snapshot_operation', snapshot)
    with pytest.raises(Reached):
        sync(ship, tmp_path)
    assert seen == [[False, False]], 'no look runs or begins once the operation is journalled'
    assert all(begins(lock) for lock in locks), 'released with the install lock'


def test_quiet_is_asked_last_with_the_looks_held_and_a_refusal_releases_them(tmp_path, monkeypatch):
    ship = ship_at(tmp_path, monkeypatch)
    locks = [source(ship.runtime, name) for name in ('claude', 'codex')]
    seen = []

    def quiet():
        seen.append([begins(lock) for lock in locks])
        return 'worker: a turn is open'
    monkeypatch.setattr(install, '_snapshot_operation', lambda *a, **k: pytest.fail('journalled'))
    with pytest.raises(install.NotQuiet, match='worker: a turn is open'):
        install.upgrade(ship, A, None, target=(tmp_path, A), archive=install.SyncArchive(A, b'', False), quiet=quiet)
    assert seen == [[False, False]], 'asked after the wait, at the last boundary, with no look able to begin'
    assert all(begins(lock) for lock in locks) and install._state(ship.runtime).get('pending') is None


def test_a_sync_still_waiting_keeps_no_free_sources_lock(tmp_path):
    """All or none: while codex still looks, a due claude look begins as ever; the sync takes both once both are free."""
    codex, claude = source(tmp_path, 'codex'), source(tmp_path, 'claude')
    running = look(codex)
    meanwhile = []
    clock = Clock({3.0: lambda: os.close(running)})
    real = clock.sleep

    def sleep(seconds):
        meanwhile.append(begins(claude))
        real(seconds)
    with release_quiet.held(tmp_path, monotonic=clock.monotonic, sleep=sleep) as sources:
        assert sources == ['claude', 'codex'] and not begins(claude) and not begins(codex)
    assert meanwhile and all(meanwhile), 'claude\'s look could run at every step of the wait'


def test_the_sources_are_the_registrys_own():
    from quarterdeck.harness import release_sources
    assert release_quiet.SOURCES is release_sources.NAMES
