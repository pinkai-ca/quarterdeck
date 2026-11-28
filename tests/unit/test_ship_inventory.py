"""Same-user ownership and the read-only Quarterdeck evidence boundary."""

from datetime import datetime, timezone
from functools import partial
import io
import json
import os
from pathlib import Path
import socket
import stat
from unittest.mock import Mock

import pytest

from quarterdeck import cli, disposable_lease, inventory_processes as process, pool_fence, ship, ship_inventory, standing
from quarterdeck.tmux import Tmux


class Chunks(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 3))


def test_environment_keeps_only_complete_exact_pairs_across_read_boundaries():
    mark = (Path('/tmp/project with spaces/ships/crew'), 'worker-1')
    assert process.seat_environment(Chunks(
        b'QD_SHIP_EXTRA=/elsewhere\0QD_SHIP=/tmp/project with spaces/ships/crew\0'
        b'QD_SEAT=worker-1\0OTHER=QD_SEAT=other\0')) == ('present', mark)
    assert process.seat_environment(Chunks(b'QD_SHIP=/tmp/ship\0')) == ('absent', None)
    assert process.seat_environment(Chunks(b'OTHER=QD_SHIP=/tmp/ship\0QD_SEAT=worker\0')) == ('absent', None)
    assert process.seat_environment(Chunks(b'QD_SHIP=relative\0QD_SEAT=worker\0')) == ('invalid', None)
    assert process.seat_environment(Chunks(b'QD_SHIP=/tmp/ship\0QD_SEAT=worker')) == ('unreadable', None)
    assert process.seat_environment(Chunks(b'QD_SHIP=/tmp/ship\0QD_SEAT=a\0QD_SEAT=b\0')) == ('unreadable', None)


def test_only_complete_exact_service_and_lifetime_invocations_are_recognized():
    def invocation(*args):
        return process.command(io.BytesIO(b'\0'.join(os.fsencode(arg) for arg in args) + b'\0'))

    service = ('/runtime/venv/bin/python3', '/runtime/venv/bin/qd', '--ship', '/ship', 'service')
    assert invocation(*service) == ('service', Path('/ship'))
    assert invocation(*service, '--settle-barrier') is None
    assert invocation(*service[:3], '/shadow/../ship', 'service') is None
    assert invocation(*service[:1], '/bin/other', *service[2:]) is None
    assert invocation('/usr/bin/python3', '-I', '-c', disposable_lease.TIMER_COMMAND, '/package', '/root') == (
        'lifetime', Path('/root'))
    assert invocation('/usr/bin/python3', '-I', '-c', 'disposable_lease.main()', '/package', '/root') is None


@pytest.fixture
def proc(tmp_path, monkeypatch):
    root = tmp_path / 'proc'
    root.mkdir()
    (root / 'net').mkdir()
    (root / 'net/unix').write_text('Num RefCount Protocol Flags Type St Inode Path\n')
    monkeypatch.setattr(process, 'old_helm', lambda uid: tmp_path / 'old')
    return root


def add_process(proc, pid, *, parent=1, start=None, uid=None, env=b'', exe='python3', command=(), cwd=None, unit=None,
                socket_inode=None):
    directory = proc / str(pid)
    directory.mkdir()
    uid = os.getuid() if uid is None else uid
    (directory / 'status').write_text('Uid:\t' + '\t'.join([str(uid)] * 4) + '\n')
    started = pid if start is None else start
    (directory / 'stat').write_text(f"{pid} (synthetic (name)) S {parent} {pid} {pid} {'0 ' * 15}{started}\n")
    (directory / 'exe').symlink_to('/usr/bin/' + exe)
    if env is not None:
        (directory / 'environ').write_bytes(env)
    (directory / 'cmdline').write_bytes(b'\0'.join(os.fsencode(arg) for arg in command) + b'\0')
    if cwd is not None:
        (directory / 'cwd').symlink_to(cwd)
    if unit is not None:
        (directory / 'cgroup').write_text(f'0::/user.slice/user-{uid}.slice/user@{uid}.service/{unit}\n')
    if socket_inode is not None:
        (directory / 'fd').mkdir()
        (directory / 'fd/3').symlink_to(f'socket:[{socket_inode}]')
    return directory


def markers(folder, name):
    return f'QD_SHIP={folder}\0QD_SEAT={name}\0'.encode()


def declare(folder, name):
    folder.mkdir(parents=True)
    (folder / 'ship.toml').write_text(f'''[ship]
name = "{name}"

[pools.fake]
provider = "synthetic"

[sessions.crew]

[seats.worker]
session = "crew"
harness = "fake"
pool = "fake"
model = "fake-1"
''')
    return folder


def listener(proc, path, inode):
    with (proc / 'net/unix').open('a') as stream:
        stream.write(f'0: 00000002 00000000 00010000 0001 01 {inode} {path}\n')


def service_argv(folder):
    return ('/usr/bin/python3', '/test/bin/qd', '--ship', folder, 'service')


def tree_snapshot(root):
    """Record each directory entry without following links or comparing atime."""
    entries = {}

    def visit(path):
        info = path.lstat()
        content = None
        if stat.S_ISLNK(info.st_mode):
            content = path.readlink()
        elif stat.S_ISREG(info.st_mode):
            content = path.read_bytes()
        elif stat.S_ISDIR(info.st_mode):
            for child in path.iterdir():
                visit(child)
        entries[path.relative_to(root)] = (info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns,
                                           info.st_ctime_ns, content)

    visit(root)
    return entries


def test_inventory_cli_preserves_the_complete_trees_of_every_ship(proc, tmp_path, monkeypatch, capsys):
    project = tmp_path / 'project'
    fleet = project / 'ships'
    scoped = declare(fleet / 'scoped', 'Scoped')
    down = declare(fleet / 'down', 'Down')
    broken = declare(fleet / 'broken', 'Broken')
    (broken / 'ship.toml').write_text('[ship\n')
    (down / 'retired-seats.toml').write_text('[seats.zed]\n[seats.alpha]\n')
    (fleet / ship.MARK).write_text('scoped\n')
    legacy = declare(tmp_path / 'legacy' / 'ships' / 'unscoped', 'Unscoped')
    legacy_socket = legacy.parents[1] / f'tmux-{os.getuid()}' / 'recording'
    scratch = tmp_path / 'scratch'
    scratch.mkdir(mode=0o700)
    disposable = declare(scratch / 'ships' / 'disposable', 'Disposable')
    orphan = tmp_path / 'independent' / 'orphan'

    # Populate even down and broken trees with synthetic entries beyond their declarations.
    for folder in (scoped, down, broken, legacy, disposable, orphan):
        runtime = folder / 'runtime'
        (runtime / 'empty').mkdir(parents=True)
        record = runtime / 'record'
        record.write_bytes(b'synthetic\0record\n')
        record.chmod(0o640)
        (runtime / 'record-link').symlink_to(record.name)

    pool_fence.mark(scratch, life=1800)
    pool_fence.bind(scratch, disposable, [], socket=None)
    lease = pool_fence._read(scratch)
    lease.data['lease'].update(armed_at=100, deadline=1900)
    pool_fence._write(lease)
    (scratch / pool_fence.SCRATCH / disposable_lease.TIMER_RECORD).write_text(json.dumps({'pid': 81, 'start': '82'}))
    timer = ('/usr/bin/python3', '-I', '-c', disposable_lease.TIMER_COMMAND, '/test/package', scratch)
    timer_unit = 'qd-lifetime-disposable-aabbccdd.scope'
    add_process(proc, 81, start=82, command=timer, cwd='/', unit=timer_unit)
    service_unit = 'qd-service-scoped-12345678.scope'
    server_unit = 'qd-tmux-server-scoped-12345678.scope'
    add_process(proc, 20, command=service_argv(scoped), cwd=scoped, unit=service_unit)
    add_process(proc, 30, command=service_argv(legacy), cwd=legacy)
    add_process(proc, 80, command=service_argv(disposable), cwd=disposable)
    add_process(proc, 90, command=service_argv(orphan), cwd=orphan)

    responses = {}
    for folder, path, pid, unit in (
        (scoped, scoped / 'runtime/tmux/server', 21, server_unit),
        (legacy, legacy_socket, 31, None),
    ):
        title = f'{folder.name.capitalize()} Crew'
        pane_pid, inode = pid + 1, pid + 100
        path.parent.mkdir(mode=0o700)
        with monkeypatch.context() as bind, socket.socket(socket.AF_UNIX) as endpoint:
            bind.chdir(path.parent)
            endpoint.bind(path.name)
        add_process(proc, pid, exe='tmux', socket_inode=inode, unit=unit)
        add_process(proc, pane_pid, parent=pid, env=markers(folder, 'worker'), unit=unit)
        listener(proc, path, inode)
        responses[str(path)] = {
            ('display-message', '-p', '#{pid}'): str(pid),
            ('list-sessions', '-F', '#{session_created}\t#{session_attached}\t#{session_name}'): f'100\t0\t{title}',
            ('show-environment', '-t', f'={title}:', 'QD_SHIP'): f'QD_SHIP={folder}',
            ('list-panes', '-s', '-t', f'={title}:', '-F', '#{pane_id}\t#{pane_pid}\t#{pane_dead}'): f'%1\t{pane_pid}\t0',
        }

    def tmux_read(client, *args, stdin=None, start=False):
        assert stdin is None and not start
        return responses[client.socket][args]

    monkeypatch.setattr(Tmux, '_run', tmux_read)
    monkeypatch.setattr(ship_inventory, 'collect', partial(ship_inventory.collect, proc=proc, now=125))
    monkeypatch.setattr(standing, 'checkout_dir', lambda: project)
    for key in ('QD_SHIP', 'QD_SEAT', 'QD_TMUX_SOCKET', 'TMUX', cli.HANDED):
        monkeypatch.delenv(key, raising=False)

    before = tree_snapshot(tmp_path)

    def read(*args):
        code = cli.main(['ls', *args])
        out, err = capsys.readouterr()
        assert tree_snapshot(tmp_path) == before
        assert code == 0 and not err, err
        return out

    assert read().splitlines() == [
        f'Disposable · running · {disposable} · service running · server down · 0 of 1 seat up · down: worker · '
        '0 sessions · disposable active · age 25s · expires 1970-01-01T00:31:40+00:00',
        f'Scoped · running · {scoped} · selected · service running · server running · '
        '1 of 1 seat up · 1 session (Scoped Crew)',
        f'Unscoped · running · {legacy} · service running · server running · 1 of 1 seat up · 1 session (Unscoped Crew)',
        f'orphan · orphan · {orphan} · service running · server unavailable · seats up unavailable · '
        'sessions unavailable · service pid 90 · missing',
        f'broken · broken · {broken} · service unavailable · server unavailable · seats up unavailable · '
        'sessions unavailable · malformed',
        f'Down · down · {down} · 1 declared seat · retired seats alpha, zed',
        f'lifetime timer pid 81 in {timer_unit} · {scratch}',
    ]

    data = json.loads(read('--json'))
    assert (data['project'], data['selected'], data['process_metadata']) == (str(project), str(scoped), 'read')
    assert [(row['folder'], row['state']) for row in data['ships']] == [
        (str(disposable), 'running'), (str(scoped), 'running'), (str(legacy), 'running'),
        (str(orphan), 'orphan'), (str(broken), 'broken'), (str(down), 'down'),
    ]
    leased, bound, unscoped, lost, malformed, stopped = data['ships']
    assert leased['disposable'] == {'status': 'active', 'age_seconds': 25, 'expires_at': '1970-01-01T00:31:40+00:00'}
    assert bound['services'] == [{'pid': 20, 'start_ticks': 20, 'unit': service_unit}]
    assert [server['unit'] for server in bound['servers']] == [server_unit]
    assert unscoped['services'] == [{'pid': 30, 'start_ticks': 30}]
    assert unscoped['servers'] == [{'pid': 31, 'start_ticks': 31, 'socket': str(legacy_socket)}]
    assert [bound['running_seats'], unscoped['running_seats']] == [1, 1]
    assert lost['problem'] == 'missing' and malformed['problem'] == 'malformed'
    assert stopped['retired_seats'] == ['alpha', 'zed']
    assert data['timers'] == [{'pid': 81, 'start_ticks': 82, 'unit': timer_unit, 'folder': str(scratch),
                               'deadline': 1900, 'root_identity': lease.data['root']['identity']}]


def test_inventory_joins_sources_keeps_orphans_and_lists_each_down_declaration(proc, tmp_path, monkeypatch):
    project = tmp_path / 'project'
    live = declare(project / 'ships' / 'live', 'Live')
    down = declare(project / 'ships' / 'cascade', 'Cascade')
    vacant = declare(project / 'ships' / 'vacant', 'Vacant')
    rogue = declare(project / 'ships' / 'unreadable', 'Unreadable')
    old = tmp_path / 'old' / 'ships' / 'ignored'
    missing = tmp_path / 'absent' / 'ships' / 'only-service'
    (live / 'retired-seats.toml').write_text('[seats.zed]\n[seats.alpha]\n')
    (down / 'retired-seats.toml').write_text('[seats')
    (rogue / 'retired-seats.toml').symlink_to(vacant / 'ship.toml')
    add_process(proc, 20, command=service_argv(live), cwd=live)  # no systemd user service manager
    add_process(proc, 30, command=service_argv(missing))
    add_process(proc, 25, env=markers(live, 'worker'))
    add_process(proc, 26, parent=25, env=None)
    add_process(proc, 27, parent=26, env=markers(live, 'worker'),
                unit='qd-tmux-server-child-12345678.scope')
    add_process(proc, 28, parent=25, env=markers(live, 'other'))
    add_process(proc, 29, env=markers(live, 'foreign'), uid=os.getuid() + 1)
    add_process(proc, 31, env=markers(old, 'old'), unit='qd-tmux-server-old-12345678.scope')
    add_process(proc, 40, unit='qd-tmux-server-NoRoot-aaaabbbb.scope')
    add_process(proc, 41, parent=40, unit='qd-tmux-server-NoRoot-aaaabbbb.scope')
    add_process(proc, 42, unit='qd-tmux-server-not-quarterdeck.scope')
    add_process(proc, 43, env=b'QD_SHIP=/other\0')
    add_process(proc, 44, env=markers(missing, 'stranded'))

    socket_path = live / 'runtime' / 'tmux' / 'server'
    socket_path.parent.mkdir(parents=True, mode=0o700)
    add_process(proc, 45, exe='tmux', socket_inode=123)
    listener(proc, socket_path, 123)
    query = Mock(return_value=ship_inventory.ServerView({'Live Crew'}, (ship_inventory.LivePane(45, 'Live Crew', '%7', 25),)))
    monkeypatch.setattr(ship_inventory, '_server_view', query)
    with monkeypatch.context() as bind, socket.socket(socket.AF_UNIX) as endpoint:
        bind.chdir(socket_path.parent)
        endpoint.bind(socket_path.name)
    result = ship_inventory.collect(project, live, proc=proc)
    assert [row['name'] for row in result['ships']] == ['Live', 'NoRoot', 'only-service', 'Cascade', 'Unreadable', 'Vacant']
    started, orphan, lost, retired, unreadable, empty = result['ships']
    assert started['state'] == 'running' and started['retired_seats'] == ['alpha', 'zed']
    assert [item['pid'] for item in started['services']] == [20]
    assert [item['pid'] for item in started['servers']] == [45]
    assert started['sessions'] == 1 and started['session_names'] == ['Live Crew']
    assert started['declared_seats'] == 1 and started['service_state'] == 'running'
    assert [(item['pid'], item['name']) for item in started['seats']] == [(25, 'worker')]
    assert [(item['pid'], item['name']) for item in started['detached_seats']] == [(28, 'other')]
    assert orphan['state'] == 'orphan' and orphan['folder'] is None and orphan['problem'] == 'root unproved'
    assert orphan['scopes'] == [{'pid': 40, 'start_ticks': 40, 'unit': 'qd-tmux-server-NoRoot-aaaabbbb.scope'}]
    assert lost['state'] == 'orphan' and lost['folder'] == missing and lost['problem'] == 'missing'
    assert [item['name'] for item in lost['unresolved_seat_trees']] == ['stranded']
    assert lost['sessions'] is None and lost['session_names'] is None
    assert lost['service_state'] == 'running'
    human = ship_inventory.render(result)
    assert any(line.startswith(f'only-service · orphan · {missing} · service running')
               and 'service pid 30' in line for line in human)
    assert any(line.startswith('NoRoot · orphan · folder unknown · service unavailable')
               and 'scope pid 40 in qd-tmux-server-NoRoot-aaaabbbb.scope' in line for line in human)
    assert retired['state'] == 'down' and retired['retired_seats_error'] == 'malformed'
    assert unreadable['retired_seats_error'] == 'unreadable'
    assert empty['state'] == 'down' and 'retired_seats' not in empty and 'retired_seats_error' not in empty
    assert empty['running_seats'] == empty['sessions'] == 0
    assert result['unreadable_environments'] == 1 and human[-1] == '1 process could not be checked'
    assert f'Vacant · down · {vacant} · 1 declared seat' in human
    query.assert_called_once()


def test_legacy_socket_needs_the_declared_session_and_ship(proc, tmp_path, monkeypatch):
    folder = declare(tmp_path / 'scratch' / 'office', 'Office')
    path = folder.parent / f'tmux-{os.getuid()}' / 'recording'
    path.parent.mkdir(mode=0o700)
    add_process(proc, 50, command=service_argv(folder), cwd=folder)
    add_process(proc, 51, exe='tmux', socket_inode=555)
    listener(proc, path, 555)
    query = Mock(side_effect=[ship_inventory.ServerView(set(), ()), ship_inventory.ServerView({'Office Crew'}, ())])
    monkeypatch.setattr(ship_inventory, '_server_view', query)
    with monkeypatch.context() as bind, socket.socket(socket.AF_UNIX) as endpoint:
        bind.chdir(path.parent)
        endpoint.bind(path.name)
    first = ship_inventory.collect(None, None, proc=proc)['ships'][0]
    second = ship_inventory.collect(None, None, proc=proc)['ships'][0]
    assert first['servers'] == []
    assert second['servers'] == [{'pid': 51, 'start_ticks': 51, 'socket': path}]
    assert all(call.kwargs['legacy'] for call in query.call_args_list)


def test_lifetime_needs_exact_command_and_timer_identity_for_a_deadline(proc, tmp_path):
    root = tmp_path / 'scratch'
    root.mkdir(mode=0o700)
    pool_fence.mark(root)
    scratch = pool_fence._read(root)
    scratch.data['lease'].update(armed_at=100, deadline=1900)
    pool_fence._write(scratch)
    record = root / pool_fence.SCRATCH / disposable_lease.TIMER_RECORD
    record.write_text(json.dumps({'pid': 80, 'start': '12'}))
    timer = ('/usr/bin/python3', '-I', '-c', disposable_lease.TIMER_COMMAND, '/bin/package', root)
    add_process(proc, 80, start=11, command=timer, cwd='/')
    add_process(proc, 81, command=timer, cwd='/')
    initial = ship_inventory.collect(None, None, proc=proc)
    assert initial['timers'] == [
        {'pid': 80, 'start_ticks': 11, 'folder': root}, {'pid': 81, 'start_ticks': 81, 'folder': root}]
    record.write_text(json.dumps({'pid': 80, 'start': '11'}))
    current = ship_inventory.collect(None, None, proc=proc)
    assert current['timers'][0]['deadline'] == 1900
    assert current['timers'][0]['root_identity'] == scratch.data['root']['identity']
    assert 'deadline' not in current['timers'][1]


def test_changed_process_identity_cannot_supply_a_seat(proc, tmp_path, monkeypatch):
    folder = add_process(proc, 40, env=markers(tmp_path / 'ship', 'seat'))
    identity = Mock(side_effect=[(1, 2, 3, 4), (2, 2, 3, 4)])
    monkeypatch.setattr(process, '_identity', identity)
    assert process._process(folder, os.getuid(), tmp_path / 'old') is None


def test_disposable_lease_is_visible_without_a_timer_and_empty_counts_are_known(proc, tmp_path):
    root = tmp_path / 'scratch'
    root.mkdir(mode=0o700)
    folder = declare(root / 'ships' / 'bound', 'Bound')
    pool_fence.mark(root)
    pool_fence.bind(root, folder, [], socket=None)
    scratch = pool_fence._read(root)
    scratch.data['lease'].update(armed_at=100, deadline=1900)
    pool_fence._write(scratch)
    add_process(proc, 50, command=service_argv(folder), cwd=folder)
    current = ship_inventory.collect(root, folder, proc=proc, now=125)
    row, = current['ships']
    assert current['timers'] == []
    assert row['disposable'] == {
        'status': 'active', 'age_seconds': 25, 'expires_at': datetime.fromtimestamp(1900, timezone.utc)}
    assert row['service_state'] == 'running'
    assert row['running_seats'] == row['sessions'] == 0 and row['session_names'] == []
    expired = ship_inventory.collect(root, folder, proc=proc, now=1900)
    assert expired['ships'][0]['disposable']['status'] == 'expired'
    line, = ship_inventory.render(expired)
    assert 'disposable expired · age 1800s · expires 1970-01-01T00:31:40+00:00' in line


def test_broken_semantic_declaration_is_selected_without_parser_text_or_home_reads(proc, tmp_path, monkeypatch):
    folder = declare(tmp_path / 'ships' / 'broken', 'Broken declaration')
    text = (folder / 'ship.toml').read_text()
    (folder / 'ship.toml').write_text(text.replace('session = "crew"', 'session = "missing-synthetic-session"'))
    with pytest.raises(ship.ShipError, match='missing-synthetic-session'):
        ship.load(folder)
    from quarterdeck import harness

    adapter = type(harness.get('fake'))
    check_defaults = adapter.check_defaults
    homes = []

    def observe(self, seat, home):
        homes.append(home)
        return check_defaults(self, seat, home)

    monkeypatch.setattr(adapter, 'check_defaults', observe)
    valid = declare(tmp_path / 'ships' / 'valid', 'Valid')
    result = ship_inventory.collect(tmp_path, folder, proc=proc)
    broken, unaffected = result['ships']
    assert broken['state'] == 'broken' and broken['problem'] == 'malformed'
    assert broken['declared_seats'] is None and broken['session_names'] is None
    assert unaffected['folder'] == valid and unaffected['running_seats'] == 0
    assert homes == [None]
    line = ship_inventory.render(result)[0]
    assert line.startswith(f'Broken declaration · broken · {folder} · selected · service unavailable')
    assert 'missing-synthetic-session' not in line


def test_replaced_root_keeps_its_old_process_without_selecting_the_orphan(proc, tmp_path, monkeypatch):
    folder = declare(tmp_path / 'ships' / 'new', 'Replacement')
    stat = folder.stat()
    current = stat.st_dev, stat.st_ino
    stale = stat.st_dev, stat.st_ino + 1
    items = (process.Process(30, 2, 1, 30, 30, command=('service', folder), cwd=(folder, stale)),
             process.Process(40, 10, 1, 40, 40, command=('service', folder), cwd=(folder, current)))
    monkeypatch.setattr(process, 'processes', lambda *args: iter(items))
    result = ship_inventory.collect(tmp_path, folder, proc=proc)
    running, orphan = result['ships']
    assert running['root_identity'] == list(current) and running['state'] == 'running'
    assert orphan['root_identity'] == list(stale) and orphan['state'] == 'orphan'
    shown = ship_inventory.render(result)
    assert ' · selected · ' in shown[0] and ' · selected · ' not in shown[1]


def test_counts_unique_pane_seats_and_keeps_detached_trees(proc, tmp_path, monkeypatch):
    project = tmp_path / 'project'
    folder = declare(project / 'ships' / 'crew', 'Crew')
    with (folder / 'ship.toml').open('a') as stream:
        stream.write('''

[seats.backup]
session = "crew"
harness = "fake"
pool = "fake"
model = "fake-1"
''')
    (folder / 'retired-seats.toml').write_text('[seats.old]\n')
    add_process(proc, 30, command=service_argv(folder), cwd=folder)
    add_process(proc, 40, exe='tmux', socket_inode=123)
    add_process(proc, 50, parent=40)
    add_process(proc, 51, parent=50, env=markers(folder, 'worker'))
    add_process(proc, 52, parent=51, env=markers(folder, 'worker'))
    add_process(proc, 59, env=markers(folder, 'worker'))
    add_process(proc, 60, env=markers(folder, 'worker'))
    add_process(proc, 70, parent=40, env=markers(folder, 'worker'))
    add_process(proc, 80, env=markers(folder, 'backup'))

    path = folder / 'runtime' / 'tmux' / 'server'
    path.parent.mkdir(parents=True, mode=0o700)
    listener(proc, path, 123)
    with monkeypatch.context() as bind, socket.socket(socket.AF_UNIX) as endpoint:
        bind.chdir(path.parent)
        endpoint.bind(path.name)

    panes = (ship_inventory.LivePane(40, 'Crew Crew', '%7', 50),
             ship_inventory.LivePane(40, 'Crew Crew', '%8', 70))
    read = Mock(return_value=ship_inventory.ServerView({'Crew Crew'}, panes))
    monkeypatch.setattr(ship_inventory, '_server_view', read)
    result = ship_inventory.collect(project, folder, proc=proc)
    row, = result['ships']
    assert row['running_seats'] == 1 and row['down_seats'] == ['backup']
    assert row['service_state'] == row['server_state'] == 'running'
    assert [(seat['pid'], seat['pane_id'], seat['pane_pid']) for seat in row['seats']] == [(51, '%7', 50), (70, '%8', 70)]
    assert [seat['pid'] for seat in row['detached_seats']] == [59, 60, 80]
    assert not row['unresolved_seat_trees']
    assert ship_inventory.render(result) == [
        f'Crew · running · {folder} · selected · service running · server running · '
        '1 of 2 seats up · down: backup · 1 session (Crew Crew) · detached processes: backup 1, worker 2 · retired seat old']

    read.return_value = ship_inventory.ServerView({'Crew Crew'})
    blind = ship_inventory.collect(project, folder, proc=proc)
    row, = blind['ships']
    assert row['server_state'] == 'running' and row['sessions'] == 1
    assert row['running_seats'] is None and row['down_seats'] is None
    assert not row['seats'] and not row['detached_seats']
    assert [item['pid'] for item in row['unresolved_seat_trees']] == [51, 59, 60, 70, 80]
    assert 'seats up unavailable · 1 session' in ship_inventory.render(blind)[0]

    path.unlink()
    (proc / 'net/unix').write_text('Num RefCount Protocol Flags Type St Inode Path\n')
    gone = ship_inventory.collect(project, folder, proc=proc)
    row, = gone['ships']
    assert row['server_state'] == 'down' and row['running_seats'] == 0
    assert row['down_seats'] == ['backup', 'worker']
    assert not row['seats'] and not row['unresolved_seat_trees']
    assert [item['pid'] for item in row['detached_seats']] == [51, 59, 60, 70, 80]


def test_narrow_pane_query_refuses_incomplete_reading_and_drops_dead_panes():
    tmux = Mock()
    owner = process.Process(40, 30, 1, 40, 40)
    tmux.run.return_value = '%7\t51\t0\n%8\t53\t1\n'
    assert ship_inventory._read_panes(tmux, owner, {'Dock'}) == (ship_inventory.LivePane(40, 'Dock', '%7', 51),)
    tmux.run.assert_called_once_with('list-panes', '-s', '-t', '=Dock:', '-F', '#{pane_id}\t#{pane_pid}\t#{pane_dead}')
    for bad in ('', '%8\t0\t0\n', '%8\t51\t0\n%8\t71\t0\n', '%8\t51\n'):
        tmux.run.return_value = bad
        with pytest.raises(ship_inventory.TmuxError):
            ship_inventory._read_panes(tmux, owner, {'Dock'})


def test_serverless_tmux_scope_keeps_the_independent_unmarked_tree(proc, tmp_path):
    project = tmp_path / 'project'
    folder = declare(project / 'ships' / 'fixture', 'Fixture')
    unit = 'qd-tmux-server-fixture-1234abcd.scope'
    add_process(proc, 30, unit=unit)
    add_process(proc, 40, parent=30, env=markers(folder, 'worker'), unit=unit)
    add_process(proc, 41, parent=40, env=markers(folder, 'worker'), unit=unit)
    add_process(proc, 50, unit=unit)
    add_process(proc, 51, parent=50, unit=unit)

    reading = ship_inventory.collect(project, None, proc=proc)
    ship_row, orphan = reading['ships']
    assert ship_row['folder'] == folder and ship_row['server_state'] == 'down'
    assert ship_row['running_seats'] == 0
    assert ship_row['detached_seats'] == [{'name': 'worker', 'pid': 40, 'start_ticks': 40, 'unit': unit}]
    assert orphan['folder'] is None and orphan['state'] == 'orphan'
    assert not orphan['seats'] and not orphan['detached_seats'] and not orphan['unresolved_seat_trees']
    assert orphan['scopes'] == [{'pid': 50, 'start_ticks': 50, 'unit': unit}]
    assert any(f'scope pid 50 in {unit}' in line for line in ship_inventory.render(reading))


@pytest.mark.parametrize('root_exists', [False, True])
def test_missing_canonical_listener_preserves_the_server_without_a_probe(proc, tmp_path, monkeypatch, root_exists):
    folder = tmp_path / 'project' / 'ships' / 'fixture'
    if root_exists:
        declare(folder, 'Fixture')
    path = folder / 'runtime/tmux/server'
    add_process(proc, 80, exe='tmux', socket_inode=700)
    listener(proc, path, 700)
    query = Mock(side_effect=AssertionError('attempted a tmux query'))
    monkeypatch.setattr(ship_inventory, '_server_view', query)
    recheck = Mock(wraps=process.matches)
    monkeypatch.setattr(process, 'matches', recheck)

    row, = ship_inventory.collect(None, None, proc=proc)['ships']
    assert row['folder'] == folder and row['state'] == ('running' if root_exists else 'orphan')
    assert row['server_state'] == 'running'
    assert row['servers'] == [{'pid': 80, 'start_ticks': 80, 'socket': path, 'endpoint': 'missing'}]
    assert not row['panes'] and row['running_seats'] is None
    assert row['sessions'] is None and row['session_names'] is None
    assert recheck.call_count == 1 and recheck.call_args.args[2].pid == 80

    recheck.side_effect = None
    recheck.return_value = False
    assert not ship_inventory.collect(None, None, proc=proc)['ships']
    query.assert_not_called()


def test_missing_listener_exception_keeps_existing_endpoint_boundaries(proc, tmp_path, monkeypatch):
    real = tmp_path / 'real'
    real.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(real)
    alias_path = alias / 'runtime/tmux/server'
    wrong_shape = tmp_path / 'elsewhere/runtime/tmux/other'
    replaced = tmp_path / 'replaced/runtime/tmux/server'
    replaced.mkdir(parents=True)
    for index, path in enumerate((alias_path, wrong_shape, replaced), start=1):
        add_process(proc, 80 + index, exe='tmux', socket_inode=700 + index)
        listener(proc, path, 700 + index)
    query = Mock(side_effect=AssertionError('attempted a tmux query'))
    monkeypatch.setattr(ship_inventory, '_server_view', query)
    assert not ship_inventory.collect(None, None, proc=proc)['ships']
    query.assert_not_called()
