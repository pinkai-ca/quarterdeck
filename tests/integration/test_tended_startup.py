"""A tended ship starts independently and reports an unproved tender in private status."""

import json
import os
import shlex
import shutil
import sys
import time

import pytest

from quarterdeck import disposable_lease, fleet, pool_fence, post, presentation, scratch_teardown, servicectl, ship, standing
from quarterdeck import status_snapshot

from .progress import service_progress
from .test_list_sessions import owned_inventory_processes, read, unseated  # noqa: F401
from .waiting import attached_client, wait_for


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

WATCHED = {'path': None, 'opened': []}


def _audit(event, args):
    target = WATCHED['path']
    if target is None or event != 'open' or not isinstance(args[0], (str, bytes, os.PathLike)):
        return
    if os.path.realpath(os.fsdecode(args[0])) == target:
        WATCHED['opened'].append(args[0])


sys.addaudithook(_audit)  # inert unless a test names a path; audit hooks cannot be removed

MALFORMED = '[ship'
FUTURE = '[ship]\nname = "tender"\nkey_from_a_newer_release = "x"\n[table_from_a_newer_release]\nkey = 1\n'


@pytest.mark.parametrize('tender_text', [MALFORMED, FUTURE], ids=['malformed', 'future-key'])
def test_a_tended_ship_starts_with_an_unproved_tender(drydock, tmp_path, tmux, monkeypatch, capsys, tender_text):
    project = tmp_path / 'p'
    project.mkdir(mode=0o700)
    pool_fence.mark(project)
    mission, tender = project / 'ships' / 'mission', project / 'ships' / 'tender'
    shutil.copytree(drydock, mission)
    path = mission / 'ship.toml'
    path.write_text(ship.edit(ship.edit(path.read_text(), 'ship', 'name', 'mission'), 'ship', 'tended_by', 'tender'))
    tender.mkdir()
    peer = tender / 'ship.toml'
    peer.write_text(tender_text)
    monkeypatch.setattr(standing, 'checkout_dir', lambda: project)
    monkeypatch.setattr(disposable_lease, 'spawn', disposable_lease._spawn)
    pids = owned_inventory_processes(monkeypatch)
    marker = project / pool_fence.SCRATCH / disposable_lease.TIMER_RECORD
    try:
        pool_fence.stage_copy(project, mission, mission, socket=tmux.socket)
        with pytest.raises(ship.ShipError, match='tended_by'):
            fleet.tender_for(mission, 'tender')  # the relation itself is unproved
        WATCHED['opened'].clear()
        WATCHED['path'] = os.path.realpath(peer)
        assert ship.load(mission).tended_by == 'tender'
        tmux.new_session('Synthetic bootstrap')
        tmux.kill_session('Synthetic bootstrap')
        monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
        assert WATCHED['opened'] == [], 'ordinary load opened the tender declaration'
        WATCHED['path'] = None
        assert 'tender tender unproved' in read(capsys, '--ship', str(mission), 'status')
        read(capsys, '--ship', str(mission), 'up')
        service = servicectl.holder(mission / 'runtime')
        assert service is not None
        pids.update({service, tmux.server_pid(), *(pane.pid for pane in tmux.panes() if not pane.dead)})
        assert 'tender tender unproved' in read(capsys, '--ship', str(mission), 'status', '--line')
        assert wait_for(marker.is_file)
        pids.add(json.loads(marker.read_text())['pid'])
        rows = {row['name']: row for row in json.loads(read(capsys, 'ls', '--json'))['ships']}
        assert rows['mission']['state'] == 'running' and rows['mission']['tended_by'] == 'tender'
        assert 'tended by tender' in read(capsys, 'ls')
        read(capsys, '--ship', str(mission), 'down')
        assert tmux.close()
    finally:
        WATCHED['path'] = None
        if servicectl.holder(mission / 'runtime') is not None:
            monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
            read(capsys, '--ship', str(mission), 'down')
        assert tmux.close()
        timer = json.loads(marker.read_text()) if marker.is_file() else None
        _, hold = scratch_teardown.remove(project)
        assert hold is None and not project.exists()
        if timer is not None:
            assert wait_for(lambda: servicectl.process_start(timer['pid']) != timer['start'])


def alarm_ship(drydock, folder, *, mission=False):
    shutil.copytree(drydock, folder)
    (folder / 'ship.toml').write_text(f'''[ship]
name = "{folder.name}"
code = "checkout"
tick = {ship.load(drydock).tick}
status_refresh = 5
{'tended_by = "tender"' if mission else ''}

[pools.fake]
provider = "synthetic"

[sessions.crew]
title = "Crew"

[seats.sentry]
session = "crew"
role = "systems"
harness = "fake"
pool = "fake"
''' + ('''
[seats.worker]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"

[seats.worker.settings]
as = "pi"
steps = "0"
end_reason = "length"
''' if mission else ''))
    return ship.load(folder)


def began(file):
    """The monotonic start of the collection a service publication carries; None while there is none."""
    try:
        return json.loads(file.read_bytes())['monotonic']
    except FileNotFoundError:
        return None


@pytest.mark.usefixtures('service_disk_room')  # both ships' real services read the tests' fixed disk
def test_two_disposable_ships_route_and_render_systems_alarms(drydock, tmp_path, tmux, monkeypatch, capsys):
    project = tmp_path / 'alarm-proof'
    project.mkdir(mode=0o700)
    pool_fence.mark(project)
    tender = alarm_ship(drydock, project / 'ships' / 'tender')
    mission = alarm_ship(drydock, project / 'ships' / 'mission', mission=True)
    peer = tmux.private_peer('-alarm-mission')
    servers = {tender.folder: tmux, mission.folder: peer}
    monkeypatch.setattr(standing, 'checkout_dir', lambda: project)
    monkeypatch.setattr(disposable_lease, 'spawn', disposable_lease._spawn)
    pids = owned_inventory_processes(monkeypatch)
    starts = {}
    timer_file = project / pool_fence.SCRATCH / disposable_lease.TIMER_RECORD

    def qd(current, *words):
        monkeypatch.setenv('QD_TMUX_SOCKET', servers[current.folder].socket)
        return read(capsys, '--ship', str(current.folder), *words)

    def capture(pid):
        assert pid is not None
        start = servicectl.process_start(pid)
        assert start is not None
        pids.add(pid)
        starts[pid] = start
        return pid

    def up(current):
        qd(current, 'up')
        capture(servicectl.holder(current.runtime))
        server = servers[current.folder]
        capture(server.server_pid())
        for pane in server.panes():
            if not pane.dead:
                capture(pane.pid)
        assert wait_for(timer_file.is_file, seconds=30)
        capture(json.loads(timer_file.read_text())['pid'])

    def alarms(store):
        return [message for message in store.all()
                if message.kind == 'report' and 'last turn stopped at its output limit' in message.body]

    source, destination = post.Store(mission.runtime), post.Store(tender.runtime)
    try:
        for folder, server in servers.items():
            pool_fence.stage_copy(project, folder, folder, socket=server.socket)
            server.new_session('Synthetic bootstrap')
            server.kill_session('Synthetic bootstrap')
        assert fleet.tender_for(mission.folder, 'tender').folder == tender.folder
        up(tender)
        assert 'mission: service evidence unavailable' in qd(tender, 'status', '--line')
        qd(tender, 'down')

        up(mission)
        order = source.new('order', 'operator', 'worker', 'Work locally first.')
        wait_for(lambda: len(alarms(source)) == 1, seconds=30)
        local, = alarms(source)
        assert (local.sender, local.to) == ('ship', 'sentry')
        wait_for(lambda: post.Attempts(mission.runtime).for_message(local.id), seconds=30)
        source.new('report', 'worker', 'operator', 'Local work closed.', re=order.id)
        service_progress(mission, seconds=30)
        qd(mission, 'down', 'sentry')

        source.new('order', 'operator', 'worker', 'Work again with the tender down.')
        wait_for(lambda: len(alarms(source)) == 2, seconds=30)
        relayed, = [message for message in alarms(source) if message.id != local.id]
        assert (relayed.sender, relayed.to) == ('ship', 'sentry@tender')
        wait_for(lambda: 'ship report to sentry@tender: 1 waiting to be fetched'
                 in qd(mission, 'status', '--line'), seconds=30)
        assert 'ship report to sentry@tender: queued' in qd(mission, 'status')
        assert not alarms(destination)

        public, line = status_snapshot.path(mission.runtime, status_snapshot.PUBLIC), mission.runtime / presentation.NAME
        if shutil.which('script') is not None:  # the optional pty helper; without it the alarm checks still run
            # Watched, the tended ship publishes its whole reading, the public companion with it; unwatched again,
            # the periodic line-only publication must leave that file as it was and never write another.
            def clients():
                return peer.run('list-clients', '-F', '#{client_session}').split()
            attach = f"stty cols 80 rows 24; exec tmux -S {shlex.quote(peer.socket)} -N attach -t =Crew:"
            with attached_client(attach, lambda: 'Crew' in clients()):
                watched = time.monotonic_ns()  # the client is proved attached: only a later collection counts
                wait_for(lambda: (began(public) or 0) >= watched, seconds=30)
            assert json.loads(public.read_bytes()).keys() == status_snapshot.PUBLIC_ENVELOPE
            wait_for(lambda: 'Crew' not in clients(), seconds=30)

        up(tender)
        # This test's own launches take the private namespace that both servers share, exclusively. A demand check of
        # mission's service that meets one cannot list its clients, and unknown demand takes the whole publication by
        # design. After the last of them, every collection of mission's is headless and known to be.
        quiet = time.monotonic_ns()
        attempts = post.Attempts(tender.runtime)
        wait_for(lambda: any(row.result == 'delivered' for row in attempts.for_message(relayed.id)), seconds=30)
        try:
            wait_for(lambda: 'mission: worker: its last turn stopped at its output limit'
                     in qd(tender, 'status', '--line'), seconds=30)
        except AssertionError as error:
            raise AssertionError((qd(tender, 'status', '--line'), presentation.fleet_reading(tender),
                                  qd(mission, 'status', '--line'))) from error
        wait_for(lambda: (began(line) or 0) >= quiet, seconds=30)  # a line-only collection begun after the quiet
        # Its line is written before its companion would be: the collection has ended only once the service's loop,
        # which runs it, has answered requests filed after the line was seen.
        service_progress(mission, seconds=30)
        assert (began(public) or 0) < quiet, 'a headless collection wrote the public companion'
        assert '    worker: its last turn stopped at its output limit' in qd(tender, 'status')
        assert 'ship report to sentry@tender: fetched by destination ship' in qd(mission, 'status')
        service_progress(mission, seconds=30)
        service_progress(tender, seconds=30)
        received, = alarms(destination)
        assert (received.id, received.sender, received.to) == (relayed.id, 'ship@mission', 'sentry')
        assert (source.dir / f'{relayed.id}.json').read_bytes() == (destination.dir / f'{received.id}.json').read_bytes()
        assert len(attempts.for_message(relayed.id)) == 1
        assert {message.id for message in alarms(source)} == {local.id, relayed.id}

        qd(mission, 'down')
        assert 'mission: service down' in qd(tender, 'status')
        servicectl.stop(tender.runtime)  # leave its tmux server alive to prove independent line refresh
        assert tmux.running()
        assert 'mission: service down' in qd(tender, 'status', '--line')
    finally:
        for current in (mission, tender):
            server = servers[current.folder]
            if servicectl.holder(current.runtime) is not None or server.running():
                qd(current, 'down')
            assert server.close(), server.held
        timer = json.loads(timer_file.read_text()) if timer_file.is_file() else None
        _, hold = scratch_teardown.remove(project)
        assert hold is None and not project.exists()
        if timer is not None:
            starts[timer['pid']] = timer['start']
        assert wait_for(lambda: all(servicectl.process_start(pid) != start for pid, start in starts.items()))
