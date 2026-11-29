"""Follow geometry and terminal lifetime on a private server with synthetic seats."""

from contextlib import contextmanager
from dataclasses import replace
import errno
import fcntl
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time

import pytest

from quarterdeck import cli, follow_geometry, lifecycle, post, seat, servicectl, ship as shipmod, shutdown, trusted_files

from .waiting import wait_for


# Every wait here on another process (the viewer, or the throwaway's service that applies and restores geometry on
# its own pass) synchronizes on that process's own evidence. Each is bounded generously so a loaded runner slows the
# test without failing it; the exact sizes and restoration are still asserted once the evidence is there.
PATIENCE = 120.0


@pytest.fixture
def rig(drydock, tmux, monkeypatch):
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.delenv('QD_SEAT', raising=False)
    ship = shipmod.load(drydock)
    panes = {}
    for name in ('worker-1', 'desk'):
        spec = ship.seats[name]
        title = ship.session_of(spec).title
        tmux.new_session(title, env={'QD_SHIP': str(ship.folder)})
        command = ['sh', '-c', f'printf "\\033[42;1H%s" "synthetic screen {name}"; exec cat']
        pane = tmux.new_window(title, name, ship.folder, command)
        stamp = post.now().isoformat()
        launch = seat.Launched(pane.id, pane.pid, stamp, 'fake', None, ['cat'], None,
                               harness='fake', start=shutdown.process_start(pane.pid))
        launch.write(trusted_files.folder(ship.runtime, name) / trusted_files.LAUNCH)
        tmux.run('resize-window', '-t', pane.id, '-x', '130', '-y', '42')
        tmux.run('set-option', '-wu', '-t', pane.id, 'window-size')
        panes[name] = pane
    return ship, tmux, panes


def mark(rig):
    ship, tmux, _ = rig
    ship.folder.parent.chmod(0o700)
    follow_geometry.mark_disposable(ship, tmux)
    assert follow_geometry.disposable(ship, tmux)


@contextmanager
def running_service(ship):
    command = [sys.executable, '-c',
               'import sys; from pathlib import Path; from quarterdeck import service, ship; '
               'from quarterdeck.tmux import Tmux; s = ship.load(Path(sys.argv[1])); '
               'service.Service(s, Tmux.for_ship(s)).run()', str(ship.folder)]
    log = ship.folder / 'synthetic-service.log'
    with log.open('w') as output, subprocess.Popen(command, stdout=output, stderr=output,
                                                    start_new_session=True) as process:
        try:
            def ready():
                assert process.poll() is None, log.read_text()
                beat = servicectl.read_heartbeat(ship.runtime)
                return beat is not None and beat[0] == process.pid

            wait_for(ready, PATIENCE)
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()


@pytest.fixture
def disposable_rig(rig):
    ship, _, _ = rig
    mark(rig)
    with running_service(ship):
        yield rig


@contextmanager
def viewer(ship, *args, dimensions=(81, 30)):
    command = (sys.executable, '-c', 'from quarterdeck.cli import main; raise SystemExit(main())',
               '--ship', str(ship.folder), 'attach', '--follow', *map(str, args))
    child, terminal = pty.fork()
    if child == 0:
        columns, rows = dimensions
        fcntl.ioctl(1, termios.TIOCSWINSZ, struct.pack('HHHH', rows, columns, 0, 0))
        os.execv(sys.executable, command)
    output = bytearray()
    result = None

    def poll():
        nonlocal result
        while select.select([terminal], [], [], 0)[0]:
            try:
                text = os.read(terminal, 65536)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not text:
                break
            output.extend(text)
        if result is None:
            pid, status = os.waitpid(child, os.WNOHANG)
            if pid == child:
                result = os.waitstatus_to_exitcode(status)
        return result

    def waited():
        wait_for(lambda: poll() is not None, PATIENCE)
        return result, output.decode('utf-8', errors='replace')

    try:
        yield child, terminal, poll, waited, output
    finally:
        if poll() is None:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)
        os.close(terminal)


def size(tmux, pane):
    latest = tmux.pane(pane.id)
    return (latest.width, latest.height) if latest is not None else None


def evidence(ship, tmux, panes, poll=None, output=b''):
    """What each process has shown so far, for a failure: the viewer, its intent, the service's journal, the sizes."""
    try:
        intent = follow_geometry.Intent.read(ship.runtime)
        published = None if intent is None else dict(closing=intent.closing, targets={
            name: values[1:] for name, values in intent.targets.items()})
    except Exception as error:  # the evidence of a failure must not hide it
        published = f'unreadable: {error}'
    journal = follow_geometry.journal_path(ship.runtime)
    try:
        saved = json.loads(journal.read_text()) if journal.exists() else None
        saved = None if saved is None else dict(owned=saved.get('owner') == getattr(intent, 'token', None),
                                                seats=sorted(saved.get('seats', {})))
    except Exception as error:
        saved = f'unreadable: {error}'
    log = ship.folder / 'synthetic-service.log'
    tail = log.read_text(errors='replace')[-1500:] if log.exists() else ''
    return (f'viewer exit={poll() if poll else None}; intent={published}; journal={saved}; '
            f'sizes={ {name: size(tmux, pane) for name, pane in panes.items()} }; '
            f'viewer output tail={bytes(output)[-800:].decode(errors="replace")!r}; service log tail={tail!r}')


def stage(name, predicate, deadline, explain):
    """One stage of a cross-process wait, within the test's overall deadline, failing with all the evidence."""
    try:
        return wait_for(predicate, max(0.1, deadline - time.monotonic()))
    except AssertionError as error:
        raise AssertionError(f'{name} not reached within the bound: {explain()}') from error


def fitted(ship, tmux, panes, poll, output, expected):
    """Wait on the fit's own evidence, in order: the viewer's published intent for every pane at the expected size,
    then the service's journal of the original geometry owned by that intent, then the panes at that size."""
    deadline = time.monotonic() + PATIENCE
    explain = lambda: evidence(ship, tmux, panes, poll, output)

    def published():
        assert poll() is None, explain()
        intent = follow_geometry.Intent.read(ship.runtime)
        return (intent is not None and not intent.closing and set(intent.targets) == set(panes)
                and all(tuple(values[1:]) == expected for values in intent.targets.values()) and intent)

    intent = stage('the viewer intent', published, deadline, explain)

    def journalled():
        assert poll() is None, explain()
        journal = follow_geometry.journal_path(ship.runtime)
        if not journal.exists():
            return False
        saved = json.loads(journal.read_text())
        return saved['owner'] == intent.token and set(saved['seats']) == set(panes)

    stage('the service journal owned by that intent', journalled, deadline, explain)
    stage('the fitted panes', lambda: poll() is None and all(size(tmux, pane) == expected for pane in panes.values()),
          deadline, explain)


def restored(ship, tmux, panes, expected=(130, 42)):
    """After the viewer exits, the service restores on its own pass: wait for the journal and intent to go and the
    panes to return, then the caller asserts the exact geometry."""
    stage('the restoration', lambda: not follow_geometry.journal_path(ship.runtime).exists()
          and not follow_geometry.intent_path(ship.runtime).exists()
          and all(size(tmux, pane) == expected for pane in panes.values()),
          time.monotonic() + PATIENCE, lambda: evidence(ship, tmux, panes))


@pytest.mark.parametrize('key', [b'q', b'\x03'])
def test_clip_other_sessions_and_restore_on_q_or_ctrl_c(disposable_rig, key):
    ship, tmux, panes = disposable_rig
    crew, human = panes['worker-1'], panes['desk']
    cast = ship.folder / 'screen.cast'
    journal = follow_geometry.journal_path(ship.runtime)
    with viewer(ship, '--record', cast, 'crew') as (child, terminal, poll, waited, output):
        def narrowed():
            assert poll() is None, output.decode(errors='replace')
            return size(tmux, crew) == (81, 42)

        wait_for(narrowed, PATIENCE)
        assert follow_geometry.Intent.read(ship.runtime).pid == child
        with lifecycle.claim(ship.runtime, 'worker-1', wait=1):
            assert size(tmux, crew) == (81, 42), 'an open viewer owns no seat claim'
        post.Store(ship.runtime).new('order', 'operator', 'worker-1', 'synthetic arrival')
        wait_for(lambda: poll() is None and b'worker-1' in output and b'incoming' in output, PATIENCE)
        assert size(tmux, human) == (130, 42)
        assert tmux.clients_attached(['Crew', 'Office']) is False
        assert set(tmux.sessions()) == {'Crew', 'Office'}
        os.write(terminal, key)
        result, output = waited()
        assert result == 0, output
        assert '\x1b[?1049l' in output
    restored(ship, tmux, panes)
    assert not journal.exists() and not follow_geometry.intent_path(ship.runtime).exists()
    assert size(tmux, crew) == (130, 42)
    assert tmux.window_geometry(crew).sizing == ''
    header, *events = map(json.loads, cast.read_text().splitlines())
    assert (header['width'], header['height'], header['version']) == (81, 30, 2)
    emitted = ''.join(event[2] for event in events)
    assert 'worker-1' in emitted and 'Maeve' not in emitted and 'synthetic screen desk' not in emitted


def test_resize_and_restore_share_delivery_claim_and_keep_exact_option(rig):
    mark(rig)
    ship, tmux, panes = rig
    crew, human = panes['worker-1'], panes['desk']
    tmux.run('set-option', '-w', '-t', crew.id, 'window-size', 'largest')
    with follow_geometry.lease(ship.runtime):
        resize = follow_geometry.Resize(ship, tmux)
        with lifecycle.claim(ship.runtime, 'worker-1'):
            resize.apply({'worker-1': (50, None)})
            assert size(tmux, crew) == (130, 42) and not resize.original

        store = post.Store(ship.runtime)
        message = store.new('order', 'operator', 'worker-1', 'synthetic held payload')
        reader = seat.Seat(ship, ship.seats['worker-1'], tmux)
        launch = reader.launched()
        receipts = post.Attempts(ship.runtime)
        attempt = receipts.open(message, 'worker-1', crew.id, crew.pid, launch.at)
        resize.apply({'worker-1': (50, None)})
        assert size(tmux, crew) == (130, 42) and not resize.original
        receipts.close(attempt, 'delivered', 'synthetic record confirmed')
        resize.apply({'worker-1': (50, None), 'desk': (50, None)})
        assert size(tmux, crew) == (50, 42) and size(tmux, human) == (130, 42)
        with lifecycle.claim(ship.runtime, 'worker-1'):
            assert resize.restore() == ('worker-1',)
            assert size(tmux, crew) == (50, 42)
        assert resize.restore() == ()
        assert size(tmux, crew) == (130, 42)
        assert tmux.window_geometry(crew).sizing == 'largest'
        assert not tmux.resize_owned_window(replace(tmux.window_geometry(crew), pid=crew.pid + 1), 65)


def test_live_shaped_view_crops_every_window_and_creates_no_geometry_intent(rig, capsys):
    ship, tmux, panes = rig
    assert cli.main(['--ship', str(ship.folder), 'attach', '--follow', '--fit']) == 2
    assert '--fit requires a framework-created throwaway ship' in capsys.readouterr().err
    cast = ship.folder / 'live-shaped.cast'
    with viewer(ship, '--record', cast) as (_, terminal, poll, waited, output):
        wait_for(lambda: poll() is None and b'Maeve' in output and b'worker-1' in output and b'Picard' in output,
                 PATIENCE)
        store = post.Store(ship.runtime)
        store.new('order', 'operator', 'worker-1', 'synthetic crew arrival')
        store.new('order', 'operator', 'desk', 'synthetic office arrival')
        wait_for(lambda: poll() is None and b'synthetic screen worker-1' in output
                 and b'synthetic screen desk' in output, PATIENCE)
        assert all(size(tmux, pane) == (130, 42) for pane in panes.values())
        assert not follow_geometry.intent_path(ship.runtime).exists()
        assert not follow_geometry.journal_path(ship.runtime).exists()
        os.write(terminal, b'q')
        result, output = waited()
        assert result == 0, output
    assert all(size(tmux, pane) == (130, 42) for pane in panes.values())


def test_fit_changes_all_selected_disposable_windows(disposable_rig):
    ship, tmux, panes = disposable_rig
    with viewer(ship, '--fit', 'crew', 'office', dimensions=(81, 20)) as (_, terminal, poll, waited, output):
        fitted(ship, tmux, panes, poll, output, (40, 19))
        assert all(size(tmux, pane) == (40, 19) for pane in panes.values())
        os.write(terminal, b'q')
        result, text = waited()
        assert result == 0, text
    restored(ship, tmux, panes)
    assert all(size(tmux, pane) == (130, 42) for pane in panes.values())


def test_follow_floors_native_claude_geometry_for_human_and_alternate_seats(rig):
    ship, tmux, panes = rig
    declaration = shipmod.edit(ship.file.read_text(), 'pools.claude', 'provider', 'anthropic')
    declaration = shipmod.edit(declaration, 'seats.desk', 'harness', 'claude')
    declaration = shipmod.edit(declaration, 'seats.desk', 'pool', 'claude')
    route = dict(pool='claude', harness='claude', model='synthetic-model')
    declaration = shipmod.edit(declaration, 'seats.worker-1', 'pool', ['fake', route])
    ship.file.write_text(declaration)
    for name in panes:
        reader = seat.Seat(ship, ship.seats[name], tmux)
        launch = reader.launched()
        replace(launch, pool='claude', harness='claude').write(reader.trusted / trusted_files.LAUNCH)
    ship = shipmod.load(ship.folder)
    for name in panes:
        assert seat.read_seat(ship, ship.seats[name], tmux).spec.harness == 'claude'
    assert ship.seats['worker-1'].harness == 'fake' and ship.session_of(ship.seats['desk']).human
    mark(rig)
    crew = panes['worker-1']
    original = tmux.window_geometry(crew)
    with follow_geometry.lease(ship.runtime):
        resize = follow_geometry.Resize(ship, tmux)
        resize.apply({'worker-1': (40, None), 'desk': (40, None)})
        assert size(tmux, crew) == (80, 42)
        assert size(tmux, panes['desk']) == (130, 42)
        assert resize.restore() == ()
        assert tmux.window_geometry(crew) == original

        tmux.run('resize-window', '-t', crew.id, '-x', '70')
        narrow = tmux.window_geometry(crew)
        resize.apply({'worker-1': (40, None)})
        assert tmux.window_geometry(crew) == narrow
        assert not resize.original
        tmux.run('resize-window', '-t', crew.id, '-x', '130')
        tmux.run('set-option', '-wu', '-t', crew.id, 'window-size')

    cast = ship.folder / 'fitted.cast'
    with running_service(ship):
        with viewer(ship, '--record', cast, '--fit', 'crew', 'office',
                    dimensions=(81, 20)) as (_, terminal, poll, waited, output):
            def at_size(expected):
                assert poll() is None, output.decode(errors='replace')
                return all(size(tmux, pane) == expected for pane in panes.values())

            wait_for(lambda: at_size((80, 34)), PATIENCE)
            fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack('HHHH', 36, 201, 0, 0))
            wait_for(lambda: at_size((100, 35)), PATIENCE)
            os.write(terminal, b'q')
            result, output = waited()
            assert result == 0, output
        restored(ship, tmux, panes)
        assert all(size(tmux, pane) == (130, 42) for pane in panes.values())
        assert not follow_geometry.journal_path(ship.runtime).exists()
    header = json.loads(cast.read_text().splitlines()[0])
    assert (header['width'], header['height']) == (81, 20)


def test_restore_a_retained_window_after_its_program_exits(rig):
    mark(rig)
    ship, tmux, panes = rig
    crew = panes['worker-1']
    tmux.run('set-option', '-w', '-t', crew.id, 'remain-on-exit', 'on')
    with follow_geometry.lease(ship.runtime):
        resize = follow_geometry.Resize(ship, tmux)
        resize.apply({'worker-1': (50, None)})
        assert size(tmux, crew) == (50, 42)
        os.kill(crew.pid, signal.SIGTERM)
        wait_for(lambda: tmux.pane(crew.id).dead)
        assert resize.restore() == ()
        assert size(tmux, crew) == (130, 42)


def test_crash_recovery_and_down_do_not_require_the_viewer(disposable_rig):
    ship, tmux, panes = disposable_rig
    crew = panes['worker-1']
    journal = follow_geometry.journal_path(ship.runtime)
    with viewer(ship, 'crew') as (child, _, poll, waited, _):
        wait_for(lambda: poll() is None and size(tmux, crew) == (81, 42), PATIENCE)
        os.kill(child, signal.SIGKILL)
        assert waited()[0] == -signal.SIGKILL
    wait_for(lambda: not journal.exists() and size(tmux, crew) == (130, 42), PATIENCE)
    wait_for(lambda: not follow_geometry.intent_path(ship.runtime).exists(), PATIENCE)
    with viewer(ship, 'crew') as (_, _, poll, waited, output):
        # The new view restores the journal before taking a fresh width.
        wait_for(lambda: poll() is None and b'worker-1' in output and size(tmux, crew) == (81, 42), PATIENCE)
        result = cli.main(['--ship', str(ship.folder), 'down'])
        assert result == 0
        result, output = waited()
        assert result == 0, output
    assert tmux.sessions() == []
    with running_service(ship):
        wait_for(lambda: not journal.exists() and not follow_geometry.intent_path(ship.runtime).exists(), PATIENCE)
