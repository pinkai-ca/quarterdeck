"""A ship's first install accepts what require_virgin accepts, plus only a dead tmux socket and unheld empty locks."""

import os
import random
import secrets
import shutil
import socket
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import first_install, harness, lifecycle, route_cutover
from quarterdeck.ship import ShipError

TOML = '[seats.captain]\nrole = "captain"\n\n[seats.engineering]\nrole = "engineer"\n'


@pytest.fixture
def ship(private_socket_root):
    # In the run's short socket root: a unix socket's path has a length bound.
    folder = Path(tempfile.mkdtemp(prefix='fi', dir=private_socket_root)) / 'E'
    (folder / 'runtime').mkdir(parents=True)
    (folder / 'ship.toml').write_text(TOML)
    # The staged --version proof's ship: a folder and a runtime, no loaded seats. The parent's is read the same way.
    try:
        yield SimpleNamespace(folder=folder, runtime=folder / 'runtime')
    finally:
        for path in folder.rglob('*'):
            if path.is_dir() and not path.is_symlink():
                path.chmod(0o700)
        shutil.rmtree(folder.parent)


def dead_socket(ship, name='server'):
    folder = ship.runtime / 'tmux'
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / name
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.close()  # as a tmux server leaves it when it exits: the file stays, nobody listens
    return path


def leftover_lock(ship, name):
    path = lifecycle.lock_path(ship.runtime, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def tree(ship):
    return sorted((str(p.relative_to(ship.folder)), p.lstat().st_ino) for p in ship.folder.rglob('*'))


def accepts(check, ship):
    try:
        check(ship)
    except ShipError:
        return False
    return True


def test_the_lifecycle_folder_is_the_one_require_virgin_reads(ship):
    assert lifecycle.lock_path(ship.runtime, 'captain').parent == ship.runtime / 'locks/lifecycle'


# The differential: random runtimes built from what today's check accepts and what it refuses.
SPOTS = [
    ('trusted/captain', 'dir'), ('trusted/stranger', 'dir'), ('trusted/captain/.moved', 'file'),
    ('trusted/stranger/.moved', 'file'), ('trusted/captain/.moved', 'dir'), ('trusted/captain/launch.json', 'file'),
    ('trusted/loose', 'file'), ('seats', 'dir'), ('seats/captain', 'dir'), ('locks/lifecycle', 'dir'),
    ('evidence/seat-move', 'dir'), ('evidence/seat-move/x', 'file'), ('evidence/other', 'file'), ('tmux', 'dir'),
    ('tmux/server', 'socket'), ('tmux/server', 'file'), ('tmux/other', 'socket'), ('locks/lifecycle/captain.lock', 'file'),
    ('locks/lifecycle/check-claude-8d83.lock', 'file'), ('locks/lifecycle/stranger.lock', 'file'),
    ('locks/lifecycle/captain.lock', 'full'), ('seats', 'file'), ('tmux', 'file'), ('trusted', 'file'),
    ('locks/other.lock', 'file'), ('venv.prev', 'dir'), ('copies.json', 'file'),
]


def build(ship, chosen):
    for relative, kind in chosen:
        path = ship.runtime / relative
        if os.path.lexists(path) or any(os.path.lexists(p) and not p.is_dir() for p in path.parents):
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind == 'dir':
            path.mkdir(mode=0o700)
        elif kind == 'socket':
            server = socket.socket(socket.AF_UNIX)
            server.bind(str(path))
            server.close()
        else:
            path.write_text('1' if kind == 'full' else '')


@pytest.mark.parametrize('seed', range(300))
def test_every_runtime_today_accepts_is_accepted_and_the_only_additions_are_the_two_leftovers(ship, seed):
    chooser = random.Random(seed)
    build(ship, chooser.sample(SPOTS, chooser.randint(0, 7)))
    before = tree(ship)
    virgin, first = accepts(route_cutover.require_virgin, ship), accepts(first_install.require, ship)
    assert tree(ship) == before  # nothing made, moved or deleted
    if virgin:
        assert first
    if first and not virgin:
        tmux = sorted(p.name for p in (ship.runtime / 'tmux').iterdir()) if (ship.runtime / 'tmux').is_dir() else []
        locks = (ship.runtime / 'locks/lifecycle')
        names = sorted(p.name for p in locks.iterdir()) if locks.is_dir() else []
        assert tmux in ([], ['server'])
        assert not tmux or (ship.runtime / 'tmux/server').is_socket()
        assert set(names) <= {'captain.lock', 'check-claude-8d83.lock'}
        assert all(not (locks / name).stat().st_size for name in names)
        assert tmux or names  # the difference is a leftover, never history


@pytest.mark.parametrize('state', [
    [], [('trusted/captain/.moved', 'file')], [('trusted/stranger/.moved', 'file')],
    [('trusted/captain', 'dir'), ('trusted/engineering', 'dir'), ('trusted/stranger', 'dir')],
    [('seats', 'dir'), ('locks/lifecycle', 'dir'), ('evidence/seat-move', 'dir'), ('tmux', 'dir')],
    [('trusted/captain/.moved', 'dir')],
])
def test_today_s_named_acceptances_stay_accepted(ship, state):
    build(ship, state)
    route_cutover.require_virgin(ship)
    first_install.require(ship)


@pytest.mark.parametrize('leftovers', ['socket', 'locks', 'both', 'check seat', 'wake seat', 'all'])
def test_the_proved_leftovers_pass_hold_nothing_and_stay(ship, leftovers):
    if leftovers in ('socket', 'both', 'all'):
        dead_socket(ship)
    if leftovers in ('locks', 'both', 'all'):
        leftover_lock(ship, 'captain')
        leftover_lock(ship, 'engineering')
        for name in ('captain', 'engineering'):  # as a qd down of a crew that never started leaves them
            (ship.runtime / 'trusted' / name).mkdir(mode=0o700, parents=True)
    if leftovers in ('check seat', 'all'):
        leftover_lock(ship, 'check-claude-8d83')
    if leftovers in ('wake seat', 'all'):
        leftover_lock(ship, 'check-wake-codex-0f1a')
    before = tree(ship)
    with pytest.raises(ShipError):
        route_cutover.require_virgin(ship)  # every other caller stays strict
    first_install.require(ship)
    assert tree(ship) == before
    for path in (ship.runtime / 'locks/lifecycle').glob('*.lock'):
        with lifecycle.claim(ship.runtime, path.name[:-len('.lock')]):  # nothing is held past the proof
            pass


def test_check_seat_locks_need_no_ship_file(ship):
    (ship.folder / 'ship.toml').unlink()
    leftover_lock(ship, 'check-claude-8d83')
    leftover_lock(ship, 'check-wake-grok-00ff')
    first_install.require(ship)
    leftover_lock(ship, 'captain')
    assert 'whose seat the ship file could not name' in refusal(ship)


@pytest.mark.parametrize('program', harness.NAMES)
def test_both_of_the_checker_s_own_names_are_accepted(program):
    run = secrets.token_hex(first_install.CHECK_RUN_BYTES)
    for name in first_install.check_seat_names(program, run):
        assert first_install.is_check_seat_name(name)


def test_the_checker_names_its_seats_by_the_accepted_rule():
    source = (Path(first_install.__file__).parent / 'check.py').read_text()
    assert 'secrets.token_hex(first_install.CHECK_RUN_BYTES)' in source
    assert source.count('first_install.check_seat_names(name, run)') == 2
    assert 'f"check-{name}' not in source and 'f"check-wake-{name}' not in source


@pytest.mark.parametrize('name', [
    'check-nobody-8d83', 'check-claude-8d8', 'check-claude-8D83', 'check-claude-8d83a', 'check--8d83',
    'check-wake-nobody-8d83', 'check-wake-claude-xyz1', 'check-claude', 'checkclaude-8d83', 'wake-claude-8d83',
])
def test_other_check_like_names_are_not_check_seats(name):
    assert not first_install.is_check_seat_name(name)


def refusal(ship):
    before = tree(ship)
    with pytest.raises(ShipError) as refused:
        first_install.require(ship)
    message = str(refused.value)
    assert message.startswith('E: first install refused: runtime/'), message
    assert 'delete' not in message.replace('nothing needs deleting', '')
    assert tree(ship) == before  # a refusal deletes and makes nothing
    return message


def test_a_live_server_refuses_and_names_the_socket(ship):
    folder = ship.runtime / 'tmux'
    folder.mkdir(mode=0o700)
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(folder / 'server'))
    server.listen(1)
    try:
        message = refusal(ship)
    finally:
        server.close()
    assert 'runtime/tmux/server is the socket of a running tmux server' in message
    assert 'let it finish, then run qd up again' in message


def test_a_held_lock_refuses_as_busy(ship):
    leftover_lock(ship, 'captain')
    with lifecycle.claim(ship.runtime, 'captain'):
        message = refusal(ship)
    assert "runtime/locks/lifecycle/captain.lock is a seat's lifecycle lock held by a running process" in message


def other_user(monkeypatch):
    real = os.getuid()
    monkeypatch.setattr(first_install.os, 'getuid', lambda: real + 1)


@pytest.mark.parametrize(('make', 'kind'), [
    (lambda s: leftover_lock(s, 'stranger'), 'runtime/locks/lifecycle/stranger.lock is a lifecycle lock of no declared'),
    (lambda s: leftover_lock(s, 'check-nobody-8d83'), 'check-nobody-8d83.lock is a lifecycle lock of no declared'),
    (lambda s: leftover_lock(s, 'captain').rename(s.runtime / 'locks/lifecycle/captain'), 'of no declared or check seat'),
    (lambda s: leftover_lock(s, 'captain').write_text('1'), "lifecycle lock that is not empty"),
    (lambda s: (leftover_lock(s, 'captain').unlink(),
                lifecycle.lock_path(s.runtime, 'captain').symlink_to(s.folder / 'ship.toml')), 'not a regular file'),
    (lambda s: (leftover_lock(s, 'captain').unlink(), lifecycle.lock_path(s.runtime, 'captain').mkdir()),
     'not a regular file'),
    (lambda s: (s.runtime / 'tmux').mkdir(mode=0o700) or (s.runtime / 'tmux/server').write_text(''), 'not a socket'),
    (lambda s: (s.runtime / 'tmux').mkdir(mode=0o700) or (s.runtime / 'tmux/server').symlink_to(dead_socket(s, 'x')),
     'runtime/tmux/server is not a socket'),
    (lambda s: ((s.runtime / 'tmux').mkdir(mode=0o700), (s.runtime / 'tmux/server').symlink_to(s.folder / 'ship.toml')),
     'runtime/tmux/server is not a socket'),
    (lambda s: (dead_socket(s), dead_socket(s, 'default')), 'runtime/tmux/default is an entry the ship never makes'),
    (lambda s: (s.runtime / 'tmux').write_text(''), 'runtime/tmux is not a plain folder'),
    (lambda s: (s.runtime / 'seats/captain').mkdir(parents=True), "runtime/seats/captain is a seat's launch folder"),
    (lambda s: (s.runtime / 'evidence/seat-move').mkdir(parents=True) or (s.runtime / 'evidence/seat-move/a').touch(),
     "runtime/evidence/seat-move/a is a seat move's evidence"),
    (lambda s: (s.runtime / 'trusted/captain').mkdir(parents=True) or (s.runtime / 'trusted/captain/launch.json').touch(),
     "runtime/trusted/captain/launch.json is a seat's retained launch file"),
    (lambda s: (s.runtime / 'trusted').mkdir() or (s.runtime / 'trusted/captain').touch(),
     'runtime/trusted/captain is not a plain folder'),
    (lambda s: (leftover_lock(s, 'captain'), (s.folder / 'ship.toml').write_text('[seats\n')),
     'whose seat the ship file could not name'),
    (lambda s: (leftover_lock(s, 'captain'), lifecycle.lock_path(s.runtime, 'x').parent.chmod(0)),
     'runtime/locks/lifecycle is unreadable'),
    (lambda s: (s.runtime / 'trusted/captain').mkdir(parents=True) or (s.runtime / 'trusted/captain').chmod(0),
     'runtime/trusted/captain is unreadable'),
])
def test_each_other_leftover_refuses_by_kind_and_path(ship, make, kind):
    make(ship)
    assert kind in refusal(ship)


def test_a_lock_or_socket_of_another_user_refuses(ship, monkeypatch):
    leftover_lock(ship, 'captain')
    other_user(monkeypatch)
    assert "captain.lock is a seat's lifecycle lock of another user" in refusal(ship)
    lifecycle.lock_path(ship.runtime, 'captain').unlink()
    dead_socket(ship)
    assert 'runtime/tmux/server is a socket of another user' in refusal(ship)


def test_a_launch_that_ends_between_the_two_readings_of_history_is_seen(ship, monkeypatch):
    leftover_lock(ship, 'captain')
    read = first_install._leftovers

    def launched_meanwhile(vessel):
        read(vessel)  # the first reading of history has passed, and the leftovers are proved
        (vessel.runtime / 'seats/captain').mkdir(parents=True)  # a launch began and ended meanwhile

    monkeypatch.setattr(first_install, '_leftovers', launched_meanwhile)
    with pytest.raises(ShipError, match="runtime/seats/captain is a seat's launch folder; this ship cannot prove"):
        first_install.require(ship)


def test_a_socket_that_vanishes_after_listing_refuses(ship, monkeypatch):
    path = dead_socket(ship)
    listed = first_install._entries

    def then_tmux_starts(vessel, folder):
        found = listed(vessel, folder)
        if folder.name == 'tmux':
            path.unlink()  # a tmux start removes the dead socket before it binds its own
        return found

    monkeypatch.setattr(first_install, '_entries', then_tmux_starts)
    with pytest.raises(ShipError, match='runtime/tmux/server is a socket that changed while read; a qd command'):
        first_install.require(ship)


# The real replacement below is stamped by the kernel's own clock, and must be stamped later than the original. A
# kernel without multigrain timestamps (before about 6.13) stamps both from its coarse clock, which moves once a tick:
# 10 ms at HZ=100, the coarsest common setting. Made within one tick, the two sockets get equal ctimes, and the proof
# rightly cannot tell them apart; a newer kernel differs only because the probe's first lstat asks it for a finer stamp.
# Measured on 7.0 at HZ=1000 with no look between them: equal ctimes 300/300 with no gap, 79-110/300 at one tick, 0/300
# from two ticks on. So the replacement waits 50 ms, five ticks at HZ=100 and 2.5 times the two-tick bound. It is not
# slowness to trim: without it this test checks the kernel's timestamp grain, not the proof.
REPLACEMENT_GAP = 0.05


def test_a_socket_replaced_while_probed_refuses(ship, monkeypatch):
    path = dead_socket(ship)
    time.sleep(REPLACEMENT_GAP)  # a real elapsed gap, never mocked: see REPLACEMENT_GAP
    real = first_install.socket.socket

    class Swapping:
        def __init__(self, *a):
            self.inner = real(*a)

        def settimeout(self, t):
            self.inner.settimeout(t)

        def connect(self, where):
            try:
                self.inner.connect(where)
            finally:
                path.unlink()
                again = real(socket.AF_UNIX)
                again.bind(str(path))  # a replacement socket at the same name
                again.close()

        def close(self):
            self.inner.close()

    monkeypatch.setattr(first_install.socket, 'socket', Swapping)
    with pytest.raises(ShipError, match='runtime/tmux/server is a socket that changed while read'):
        first_install.require(ship)


class Restated:
    """A reading of the same file with chosen fields changed: what a same-inode replacement looks like."""

    def __init__(self, real, **changed):
        self.real, self.changed = real, changed

    def __getattr__(self, name):
        return self.changed.get(name, getattr(self.real, name))


def test_a_socket_replaced_with_the_same_device_and_inode_refuses_by_its_ctime(ship, monkeypatch):
    # ext4 gives a replacement the freed inode's number: forced here, so that no filesystem can hide it
    dead_socket(ship)
    real = first_install._lstat
    readings = []

    def restamped(vessel, path):
        info = real(vessel, path)
        if path.name == 'server':
            readings.append(info)
            if len(readings) == 2:  # the reading after the refused connect
                assert (info.st_dev, info.st_ino) == (readings[0].st_dev, readings[0].st_ino)
                return Restated(info, st_ctime_ns=info.st_ctime_ns + 1)
        return info

    monkeypatch.setattr(first_install, '_lstat', restamped)
    assert 'runtime/tmux/server is a socket that changed while read' in refusal(ship)
    assert len(readings) == 2


@pytest.mark.parametrize('swap', ['fifo', 'other owner'])
def test_a_lock_replaced_with_the_same_inode_before_its_open_refuses(ship, monkeypatch, swap):
    # Between the lstat and the open nothing holds the inode: what is opened then is proved on its descriptor.
    path = leftover_lock(ship, 'captain')
    real_lstat, real_fstat = first_install._lstat, os.fstat
    if swap == 'fifo':  # opens read-only and non-blocking, flocks, and stays empty
        path.unlink()
        os.mkfifo(path, 0o600)
    first = []

    def as_the_leftover(vessel, where):
        info = real_lstat(vessel, where)
        if where == path and not first:
            first.append(info)  # the first lstat still saw the regular empty file, at the number the open finds
            return Restated(info, st_mode=0o100600)
        return info

    class OnlyHere:  # first_install's own view of os
        def __getattr__(self, name):
            if name == 'fstat' and swap == 'other owner':
                return lambda fd: Restated(real_fstat(fd), st_uid=os.getuid() + 1)
            return getattr(os, name)

    monkeypatch.setattr(first_install, '_lstat', as_the_leftover)
    monkeypatch.setattr(first_install, 'os', OnlyHere())
    assert "runtime/locks/lifecycle/captain.lock is a seat's lifecycle lock that changed while read" in refusal(ship)
    assert first


def test_a_lock_that_gains_bytes_while_locked_refuses(ship, monkeypatch):
    path = leftover_lock(ship, 'captain')
    real = first_install.fcntl.flock

    def and_written(fd, how):
        real(fd, how)
        path.write_text('1')

    monkeypatch.setattr(first_install.fcntl, 'flock', and_written)
    with pytest.raises(ShipError, match="captain.lock is a seat's lifecycle lock that changed while read"):
        first_install.require(ship)


def test_the_first_install_branch_of_check_transition_runs_the_predicate(ship, monkeypatch):
    dead_socket(ship)
    leftover_lock(ship, 'captain')
    route_cutover.check_transition(ship, {}, 'c' * 40, True)  # no copy, no receipt, no mode: a first install
    with pytest.raises(ShipError, match='require an installed predecessor'):
        route_cutover.check_transition(ship, {}, 'c' * 40, True, mode='virgin')


def test_an_os_error_in_the_socket_probe_refuses_at_that_socket(ship, monkeypatch):
    dead_socket(ship)

    def no_socket(*a):
        raise OSError(24, 'Too many open files')

    class OnlyHere:  # first_install's own view of socket
        def __getattr__(self, name):
            return no_socket if name == 'socket' else getattr(socket, name)

    monkeypatch.setattr(first_install, 'socket', OnlyHere())
    assert 'runtime/tmux/server is a socket whose server could not be proved absent' in refusal(ship)


@pytest.mark.parametrize('call', ['fstat', 'close'])
def test_an_os_error_in_the_lock_proof_refuses_at_that_lock(ship, monkeypatch, call):
    leftover_lock(ship, 'captain')
    real = getattr(os, call)

    def failing(fd):
        real(fd)
        raise OSError(5, 'Input/output error')

    class OnlyHere:  # first_install's own view of os: the fixture's clean-up keeps the real one
        def __getattr__(self, name):
            return failing if name == call else getattr(os, name)

    monkeypatch.setattr(first_install, 'os', OnlyHere())
    assert "runtime/locks/lifecycle/captain.lock is a seat's lifecycle lock whose holder could not be read" in refusal(ship)


# The window after a leftover's own probe, as it is: a start that has written nothing history reads passes.
def test_a_claim_begun_after_its_lock_s_probe_and_not_yet_launched_passes(ship, monkeypatch):
    leftover_lock(ship, 'captain')
    proved = first_install._unheld_empty_lock
    claims = []

    def then_claimed(vessel, path):
        proved(vessel, path)
        claim = lifecycle.claim(vessel.runtime, 'captain')
        claim.__enter__()  # a qd up claims the seat once the probe lets go, and has not written its launch yet
        claims.append(claim)

    monkeypatch.setattr(first_install, '_unheld_empty_lock', then_claimed)
    try:
        first_install.require(ship)  # accepted: this is the documented window
    finally:
        for claim in claims:
            claim.__exit__(None, None, None)


def test_a_server_bound_after_the_socket_s_reread_passes(ship, monkeypatch):
    path = dead_socket(ship)
    proved = first_install._dead_socket
    servers = []

    def then_started(vessel, where):
        proved(vessel, where)
        path.unlink()  # a tmux start replaces the dead socket after the re-read
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(path))
        server.listen(1)
        servers.append(server)

    monkeypatch.setattr(first_install, '_dead_socket', then_started)
    try:
        first_install.require(ship)  # accepted: this is the documented window
    finally:
        for server in servers:
            server.close()
