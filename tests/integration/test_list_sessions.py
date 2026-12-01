"""The machine inventory through the CLI and an owned disposable ship on the fake harness."""

import json
import os
import shutil
import subprocess
import sys

import pytest

from quarterdeck import cli, disposable_lease, fleet, install, inventory_processes, pool_fence, scratch_teardown
from quarterdeck import servicectl, ship, ship_inventory, standing
from quarterdeck.tmux import Tmux

from .test_upgrade_resources import RESOURCE_ROOTS, archive, environment, install as install_package
from .waiting import wait_for
from tests.checkout_free import checkout_free  # noqa: F401


@pytest.fixture(autouse=True)
def unseated(monkeypatch):
    for name in ('QD_SHIP', 'QD_SEAT', 'QD_TMUX_SOCKET', cli.HANDED):
        monkeypatch.delenv(name, raising=False)


def read(capsys, *args):
    code = cli.main(list(args))
    out, err = capsys.readouterr()
    assert code == 0, err or out
    assert not err
    return out


def forbidden(*args, **kwargs):
    pytest.fail('inventory tried to select or hand off to a ship')


def test_installed_copy_and_seat_use_the_same_machine_inventory(drydock, tmp_path, checkout_free, monkeypatch, capsys):
    other = drydock.with_name('other')
    other.mkdir()
    (other / 'ship.toml').write_text('[ship]\nname = "other"\n')
    project = drydock.parents[1]
    (project / 'ships' / ship.MARK).write_text('other\n')
    external = tmp_path / 'elsewhere' / 'live'
    external.mkdir(parents=True)
    (external / 'ship.toml').write_text('[ship]\nname = "live"\n')
    worker = inventory_processes.Process(73, 72, 1, 73, 73, seat=(external, 'fake'))
    missing = tmp_path / 'removed-project' / 'ships' / 'legacy'
    orphan = inventory_processes.Process(99, 98, 1, 99, 99, command=('service', missing))
    monkeypatch.setattr(inventory_processes, 'processes', lambda *args: iter((worker, orphan)))
    monkeypatch.setattr(inventory_processes, 'listeners', lambda *args: {})
    monkeypatch.setattr(standing, 'checkout_dir', lambda: None)
    monkeypatch.setattr(sys, 'prefix', str(drydock / 'runtime/venv'))
    monkeypatch.chdir(checkout_free)
    monkeypatch.setattr(install, 'handoff', forbidden)
    monkeypatch.setattr(ship, 'find', forbidden)
    monkeypatch.setattr(Tmux, 'for_ship', forbidden)

    plain = json.loads(read(capsys, '--json', 'ls'))
    assert plain['project'] == str(project) and plain['selected'] == str(other)
    assert [(row['name'], row['state']) for row in plain['ships']] == [
        ('live', 'running'), ('legacy', 'orphan'), ('drydock', 'down'), ('other', 'down')]
    assert any(line.startswith(f'legacy · orphan · {missing} · service running')
               and 'service pid 99' in line for line in read(capsys, 'ls').splitlines())
    monkeypatch.setenv('QD_SHIP', str(drydock))
    monkeypatch.setenv('QD_SEAT', 'captain')
    monkeypatch.setenv('QD_TMUX_SOCKET', '/unused/elsewhere')
    seated = json.loads(read(capsys, 'ls', '--json'))
    assert seated == {**plain, 'selected': str(drydock)}
    selected = json.loads(read(capsys, '--ship', str(other), 'ls', '--json'))
    assert selected == plain
    assert 'other · down · ' + str(other) + ' · selected' in read(capsys, '--ship', str(other), 'ls')


def test_plain_shell_outside_a_checkout_uses_its_installed_copy_project(drydock, tmp_path, checkout_free):
    source = tmp_path / 'source'
    archive('HEAD', source, RESOURCE_ROOTS)
    python = environment(drydock / 'runtime/venv')
    install_package(python, source)
    project = drydock.parents[1]
    selected = drydock.with_name('selected')
    selected.mkdir()
    (selected / 'ship.toml').write_text('[ship]\nname = "selected"\n')
    (drydock.parent / ship.MARK).write_text('selected\n')

    # Use the installed import and real sys.prefix while admitting no host processes to the fixture.
    check = (
        'from quarterdeck import cli, inventory_processes as process, standing; '
        'assert standing.checkout_dir() is None; '
        'process.processes = lambda *args: iter(()); '
        'process.listeners = lambda *args: {}; '
        'raise SystemExit(cli.main(["ls", "--json"]))'
    )
    child = subprocess.run([python, '-I', '-c', check], cwd=checkout_free, capture_output=True, text=True, timeout=30)
    assert child.returncode == 0, child.stderr
    data = json.loads(child.stdout)
    assert data['project'] == str(project) and data['selected'] == str(selected)
    assert [(row['name'], row['state']) for row in data['ships']] == [('drydock', 'down'), ('selected', 'down')]


def test_no_default_is_required_even_when_the_mark_is_unreadable(drydock, tmp_path, monkeypatch, capsys):
    (drydock.parent / ship.MARK).write_text('broken\nmark\n')
    monkeypatch.setattr(standing, 'checkout_dir', lambda: drydock.parents[1])
    monkeypatch.setattr(inventory_processes, 'processes', lambda *args: iter(()))
    monkeypatch.setattr(inventory_processes, 'listeners', lambda *args: {})
    assert json.loads(read(capsys, 'ls', '--json'))['selected'] is None
    missing = tmp_path / 'missing'
    selected = json.loads(read(capsys, '--ship', str(missing), 'ls', '--json'))
    assert selected['selected'] == str(missing)
    broken, = [row for row in selected['ships'] if row['folder'] == str(missing)]
    assert broken['state'] == 'broken' and broken['problem'] == 'missing'
    assert (f'missing · broken · {missing} · selected · service unavailable'
            in read(capsys, '--ship', str(missing), 'ls'))
    with pytest.raises(SystemExit) as help_exit:
        cli.main(['ls', '--help'])
    assert help_exit.value.code == 0
    assert 'outside the inventory' in ' '.join(capsys.readouterr().out.split())


def owned_inventory_processes(monkeypatch):
    pids = set()

    def owned_processes(proc, uid, excluded):
        for pid in sorted(pids):
            try:
                item = inventory_processes._process(proc / str(pid), uid, excluded)
            except (FileNotFoundError, ProcessLookupError):
                continue
            if item is not None:
                yield item

    monkeypatch.setattr(inventory_processes, 'processes', owned_processes)
    return pids


def test_owned_disposable_before_up_and_down_then_cleanup(drydock, tmux, monkeypatch, capsys):
    project = drydock.parents[1]
    monkeypatch.setattr(standing, 'checkout_dir', lambda: project)
    monkeypatch.setenv('QD_SHIP', str(drydock))
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setattr(disposable_lease, 'spawn', disposable_lease._spawn)
    pool_fence.mark(project)
    pool_fence.stage_copy(project, drydock, drydock, socket=tmux.socket)
    declared = ship.load(drydock)
    pids = owned_inventory_processes(monkeypatch)

    def snapshot():
        data = json.loads(read(capsys, 'ls', '--json'))
        row, = data['ships']
        assert row['folder'] == str(drydock) and data['selected'] == str(drydock)
        return row, data['timers']

    before, timers = snapshot()
    assert before['state'] == 'down'
    assert before['declared_seats'] == 3 and before['running_seats'] == before['sessions'] == 0
    assert before['service_state'] == before['server_state'] == 'down' and before['session_names'] == []
    assert before['down_seats'] == ['captain', 'desk', 'worker-1']
    assert before['disposable'] == {'status': 'unarmed', 'age_seconds': None, 'expires_at': None}
    assert not timers

    timer = None
    try:
        tmux.new_session('Synthetic bootstrap')
        tmux.kill_session('Synthetic bootstrap')
        read(capsys, 'up')
        runtime = declared.runtime
        service_pid = servicectl.holder(runtime)
        server_pid = tmux.server_pid()
        record = project / pool_fence.SCRATCH / disposable_lease.TIMER_RECORD
        assert wait_for(record.is_file), 'the owned timer published its identity'
        timer_record = json.loads(record.read_text())
        timer = timer_record['pid'], timer_record['start']
        seat_pids = {pane.pid for pane in tmux.panes() if not pane.dead}
        assert service_pid and server_pid and len(seat_pids) == 3
        pids.update({service_pid, server_pid, timer[0], *seat_pids})
        up, timers = snapshot()
        assert up['state'] == 'running'
        assert up['root_identity'] == before['root_identity']
        assert up['declared_seats'] == up['running_seats'] == up['sessions'] == 3
        assert up['service_state'] == up['server_state'] == 'running'
        assert up['session_names'] == ['Bridge', 'Crew', 'Office'] and up['down_seats'] == []
        human = read(capsys, 'ls')
        assert '3 of 3 seats up · 3 sessions (Bridge, Crew, Office)' in human
        assert ' · down:' not in human
        assert not up['detached_seats'] and not up['unresolved_seat_trees']
        assert {row['pane_pid'] for row in up['seats']} == seat_pids
        assert all(row['pane_id'].startswith('%') and row['server_pid'] == server_pid for row in up['seats'])
        assert up['disposable']['status'] == 'active' and up['disposable']['age_seconds'] >= 0
        assert up['disposable']['expires_at'] is not None
        assert {row['name'] for row in up['seats']} == {'captain', 'desk', 'worker-1'}
        assert {row['pid'] for row in up['seats']} == seat_pids
        assert [row['pid'] for row in up['services']] == [service_pid]
        assert [row['pid'] for row in up['servers']] == [server_pid]
        assert len(timers) == 1 and timers[0]['pid'] == timer[0] and timers[0]['deadline'] > 0

        read(capsys, 'down')
        assert tmux.close()
        down, timers = snapshot()
        lease = down.pop('disposable')
        assert {**down, 'disposable': before['disposable']} == before
        assert lease['status'] == 'active' and lease['expires_at'] == up['disposable']['expires_at']
        assert lease['age_seconds'] >= 0
        assert len(timers) == 1 and timers[0]['pid'] == timer[0]
        pids.remove(timer[0])
        without_timer, timers = snapshot()
        assert not timers and without_timer['disposable']['expires_at'] == lease['expires_at']
    finally:
        if servicectl.holder(declared.runtime) is not None:
            servicectl.stop(declared.runtime)
        tmux.close()
        _, hold = scratch_teardown.remove(project)
        assert hold is None and not project.exists()
        if timer is not None:
            pid, start = timer
            assert wait_for(lambda: servicectl.process_start(pid) != start), 'the owned lifetime timer observed removal'


def test_tended_pair_runs_in_one_owned_leased_project(drydock, tmp_path, tmux, monkeypatch, capsys):
    project = tmp_path / 'p'
    tender, mission = (project / 'ships' / name for name in ('tender', 'mission'))
    project.mkdir(mode=0o700)
    pool_fence.mark(project)
    for folder in (tender, mission):
        shutil.copytree(drydock, folder)
        path = folder / 'ship.toml'
        path.write_text(ship.edit(path.read_text(), 'ship', 'name', folder.name))

    monkeypatch.setattr(standing, 'checkout_dir', lambda: project)
    monkeypatch.setattr(disposable_lease, 'spawn', disposable_lease._spawn)
    pids = owned_inventory_processes(monkeypatch)

    def inventory(state):
        rows = {row['name']: row for row in json.loads(read(capsys, 'ls', '--json'))['ships']}
        assert set(rows) == {'tender', 'mission'}
        assert {row['state'] for row in rows.values()} == {state}
        assert rows['tender']['tended_by'] is None and rows['mission']['tended_by'] == 'tender'
        assert 'tended by tender' in read(capsys, 'ls')
        return rows

    peer = tmux.private_peer('-tended')
    pair = [(tender, tmux), (mission, peer)]
    marker = project / pool_fence.SCRATCH / disposable_lease.TIMER_RECORD
    try:
        for folder, server in pair:
            pool_fence.stage_copy(project, folder, folder, socket=server.socket)
        path = mission / 'ship.toml'
        path.write_text(ship.edit(path.read_text(), 'ship', 'tended_by', 'tender'))
        assert list(fleet.tended_ships(ship.load(tender))) == ['mission']
        assert {row['disposable']['status'] for row in inventory('down').values()} == {'unarmed'}

        for folder, server in pair:
            server.new_session('Synthetic bootstrap')
            server.kill_session('Synthetic bootstrap')
            monkeypatch.setenv('QD_TMUX_SOCKET', server.socket)
            read(capsys, '--ship', str(folder), 'up')
            service = servicectl.holder(folder / 'runtime')
            assert service is not None
            panes = [pane.pid for pane in server.panes() if not pane.dead]
            assert len(panes) == 3
            pids.update({service, server.server_pid(), *panes})
        assert wait_for(marker.is_file)
        timer = json.loads(marker.read_text())
        pids.add(timer['pid'])
        rows = inventory('running')
        assert {row['running_seats'] for row in rows.values()} == {3}
        assert {row['disposable']['status'] for row in rows.values()} == {'active'}
        assert len({row['disposable']['expires_at'] for row in rows.values()}) == 1

        for (folder, server), proof in zip(pair, ('must stay', 'it may be removed')):
            monkeypatch.setenv('QD_TMUX_SOCKET', server.socket)
            assert proof in read(capsys, '--ship', str(folder), 'down')
        assert peer.close()
        assert tmux.close()
        inventory('down')
    finally:
        for folder, server in reversed(pair):
            if servicectl.holder(folder / 'runtime') is not None:
                monkeypatch.setenv('QD_TMUX_SOCKET', server.socket)
                read(capsys, '--ship', str(folder), 'down')
            assert server.close()
        timer = json.loads(marker.read_text()) if marker.is_file() else None
        _, hold = scratch_teardown.remove(project)
        assert hold is None and not project.exists()
        if timer is not None:
            assert wait_for(lambda: servicectl.process_start(timer['pid']) != timer['start'])
