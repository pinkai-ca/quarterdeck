"""An installed drill's private server births, reported over its inherited channel and retired on four proved facts.

The drill (a fresh interpreter from the installed wheel) reports each verified birth of its private tmux server to the
test parent that started it, on one inherited Unix socket end (drill.BirthReport), and waits for the confirmation the
parent gives only after publishing the birth to the run's record of the drill's marked container (servers.publish). The
test tool's release retires such a container's leftovers only when every birth proves all four facts: no socket in the
kernel, no lock held, the creator and the server ended, and no process holding any of its files
(servers.retire_marked). Anything short of that holds, and the tree is left exactly as it was. Trees, sockets and
processes here are generated; no real drill path is opened.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
from types import SimpleNamespace

import pytest

from quarterdeck import drill
from quarterdeck.ship import ShipError
from quarterdeck.tmux_socket import HEADER as NAMESPACE_HEADER, OWNER, OwnershipError
from tests.testrunner import births as birthmod, procs, servers, sessions
from tests.testrunner.layout import RESULTS, RUN_SOCKETS, Root, born, identity

RUN = '20260101-010101-c3e5'
NONCE = '0123456789abcdef0123456789abcdef'


def ended_process():
    """A process that ran and ended: its pid and start, as a birth records them."""
    process = subprocess.Popen(['sleep', '0.2'])
    start = procs.start_time(process.pid)
    process.wait()
    assert start is not None
    return process.pid, start


@contextmanager
def live_process(nonce=NONCE, pass_fds=()):
    process = subprocess.Popen(['sleep', '60'], env={**os.environ, OWNER: nonce}, pass_fds=pass_fds)
    try:
        yield process.pid, procs.start_time(process.pid)
    finally:
        process.kill()
        process.wait()


def ended_state(groups=()):
    """A run's recorded state once it has ended: this boot, its runner gone, its step groups empty."""
    pid, start = ended_process()
    return {'boot': procs.boot_id(), 'pid': pid, 'pid_start': start, 'groups': [list(group) for group in groups]}


def born_of(path):
    """The birth identity of the file at ``path``, not followed (layout.born), as the drill reports it."""
    descriptor = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    try:
        found = born(descriptor)
    finally:
        os.close(descriptor)
    assert found is not None, 'this filesystem gives birth times'
    return found


def reused(found):
    """``found``'s device, inode and uid with a birth time it does not have: what the record of an earlier file holds
    when a replacement reuses its inode. A stand-in for a filesystem's reuse, which nothing here can force or wait
    for."""
    seconds, nanoseconds = found[3:]
    return [*found[:3], *([seconds, nanoseconds - 1] if nanoseconds else [seconds - 1, 999_999_999])]


def listing(path):
    return sorted((entry.name, entry.inode()) for entry in os.scandir(path))


def tree(path):
    return {str(p.relative_to(path)): p.lstat().st_ino for p in sorted(path.rglob('*'))}


@contextmanager
def world(monkeypatch, short_test_folder, *, installed=True):
    """A synthetic project with one run and one marked installed drill container."""
    with short_test_folder() as temporary:
        project = Path(temporary)
        subprocess.run(['git', 'init', '-q', str(project)], check=True)
        (project / '.gitignore').write_text('.testruns/\n')
        root = Root(project)
        registry = root.path / RESULTS / RUN / 'sessions'
        for parts in ((RESULTS, RUN, 'sessions'), (RUN_SOCKETS,)):
            os.close(root.child(*parts))
        parent = root.path / RUN_SOCKETS
        folder = parent / 'qd-drill-larch'
        folder.mkdir(mode=0o700)
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        monkeypatch.setenv(sessions.RECORD_ENV, str(registry))
        monkeypatch.setenv('TESTRUNS_RUN', RUN)
        sessions.register(parent, folder, descriptor, installed_drill=installed)
        listeners = []

        def namespace(name='qd-pt-larch', endpoint='s', *, listen=False):
            """A namespace as Namespace makes it, with a real socket bound at its endpoint: kept listening, or closed
            (its file left behind, refusing connections, as a dead server's)."""
            path = folder / name
            if not path.exists():
                path.mkdir(mode=0o700)
                lock = path / servers.LOCK
                lock.write_bytes(NAMESPACE_HEADER)
                lock.chmod(0o600)
            listener = socket.socket(socket.AF_UNIX)
            listener.bind(str(path / endpoint))
            if listen:
                listener.listen(1)
                listeners.append(listener)
            else:
                listener.close()
            return path

        def birth(path, endpoint='s', *, server=None, creator=None):
            server = server or ended_process()
            creator = creator or ended_process()
            return {'parts': [path.name, endpoint], 'directories': [born_of(path)],
                    'socket': born_of(path / endpoint), 'lock': born_of(path / servers.LOCK),
                    'pid': server[0], 'start': server[1], 'boot': procs.boot_id(), 'owner': NONCE,
                    'creator': {'pid': creator[0], 'start': creator[1]}, 'netns': servers.netns()}

        def record():
            return json.loads((registry / (folder.name + '.json')).read_text())

        def rewrite(**changes):
            data = record()
            data.update(changes)
            (registry / (folder.name + '.json')).write_text(json.dumps(data))

        def publish_births(*found):
            rewrite(servers={'/'.join(b['parts']): b for b in found})

        try:
            yield SimpleNamespace(root=root, registry=registry, parent=parent, folder=folder, namespace=namespace,
                                  birth=birth, record=record, rewrite=rewrite, publish_births=publish_births,
                                  retire=lambda state='ended': sessions.retire(
                                      root, RUN, state=ended_state() if state == 'ended' else state))
        finally:
            for listener in listeners:
                listener.close()
            os.close(descriptor)
            root.close()


def held(outcome, reason):
    entries = [entry for entry in outcome.get('entries', []) if entry.get('outcome') == 'held']
    assert outcome['outcome'] != 'complete' and entries, outcome
    assert any(reason in entry.get('reason', '') for entry in entries), outcome


# -- retirement on four proved facts --------------------------------------------------------------------------------

def test_a_dead_drill_server_with_its_published_birth_is_retired_whole(monkeypatch, short_test_folder):
    with world(monkeypatch, short_test_folder) as w:
        path = w.namespace()
        w.publish_births(w.birth(path))
        outcome = w.retire()
        assert outcome['outcome'] == 'complete', outcome
        assert not w.folder.exists(), 'socket, lock, namespace, owner mark and container all removed'


@pytest.mark.parametrize('case', ['listening', 'flocked', 'server-live', 'creator-live', 'socket-replaced',
                                  'lock-replaced', 'socket-inode-reused', 'lock-inode-reused',
                                  'namespace-inode-reused', 'older-birth', 'unborn-socket', 'unnamed-sibling', 'token',
                                  'holder', 'other-netns', 'incomplete'])
def test_anything_short_of_the_four_facts_holds_and_changes_nothing(monkeypatch, short_test_folder, case):
    with world(monkeypatch, short_test_folder) as w, contextlib_exit() as later:
        path = w.namespace(listen=case == 'listening')
        if case == 'server-live':
            server = later.enter_context(live_process())
            born = w.birth(path, server=server)
        elif case == 'creator-live':
            born = w.birth(path, creator=(os.getpid(), procs.start_time(os.getpid())))
        else:
            born = w.birth(path)
        if case == 'other-netns':
            born['netns'] = [0, 0, os.getuid()]
        if case == 'incomplete':
            born.pop('creator')
        w.publish_births(born)
        if case == 'flocked':
            lock = os.open(path / servers.LOCK, os.O_RDONLY)
            later.callback(os.close, lock)
            fcntl.flock(lock, fcntl.LOCK_EX)
        elif case in ('socket-replaced', 'socket-inode-reused'):
            (path / 's').unlink()
            w.namespace()  # a new socket at the same name, whatever inode the filesystem gives it
            # The replacement has the recorded socket's inode, never its birth time: the drill reports a birth only
            # once the filesystem's clock has passed it (BirthReport.identities), which this record skipped.
            if case == 'socket-inode-reused' or born_of(path / 's') == born['socket']:
                born['socket'] = reused(born_of(path / 's'))
                w.publish_births(born)
        elif case in ('lock-replaced', 'lock-inode-reused'):
            (path / servers.LOCK).unlink()
            (path / servers.LOCK).write_bytes(NAMESPACE_HEADER)
            (path / servers.LOCK).chmod(0o600)
            if case == 'lock-inode-reused' or born_of(path / servers.LOCK) == born['lock']:
                born['lock'] = reused(born_of(path / servers.LOCK))
                w.publish_births(born)
        elif case == 'namespace-inode-reused':
            born['directories'] = [reused(born_of(path))]
            w.publish_births(born)
        elif case == 'older-birth':  # recorded by device, inode and uid alone, as before birth identities
            for field in ('socket', 'lock'):
                born[field] = born[field][:3]
            born['directories'] = [born['directories'][0][:3]]
            w.publish_births(born)
        elif case == 'unborn-socket':
            w.namespace(endpoint='s-unborn')
        elif case == 'unnamed-sibling':
            (w.folder / 'qd-pt-sibling').mkdir(mode=0o700)
        elif case == 'token':
            w.rewrite(owner='f' * 32)
        elif case == 'holder':
            lock = os.open(path / servers.LOCK, os.O_RDONLY)
            later.enter_context(live_process(pass_fds=(lock,)))  # a plain open, inherited and held by another process
            os.close(lock)
        before = tree(w.folder)
        outcome = w.retire()
        assert outcome['outcome'] == 'held', outcome
        assert tree(w.folder) == before, 'left byte for byte'


def test_an_older_birth_is_held_by_name(monkeypatch, short_test_folder):
    """A birth recorded by device, inode and uid alone, by an older drill or one that could not prove a birth time, is
    published but never retired: a replacement that reused an inode would match it."""
    with world(monkeypatch, short_test_folder) as w:
        path = w.namespace()
        born = w.birth(path)
        born.update(directories=[born['directories'][0][:3]], lock=born['lock'][:3], socket=born['socket'][:3])
        assert not servers.complete_birth(f'{path.name}/s', born)
        assert servers.complete_birth(f'{path.name}/s', born, born=False)
        w.publish_births(born)
        before = tree(w.folder)
        held(w.retire(), 'no birth time')
        assert tree(w.folder) == before


def test_ordinary_metadata_changes_keep_a_birth(monkeypatch, short_test_folder):
    """What a live namespace legitimately goes through after its birth moves no birth identity: the server marks its
    socket's mode when clients attach, and entries come and go in the namespace folder, changing its times."""
    with world(monkeypatch, short_test_folder) as w:
        path = w.namespace()
        w.publish_births(w.birth(path))
        (path / 's').chmod(0o700)
        (path / 'passing').write_bytes(b'')
        (path / 'passing').unlink()
        os.utime(path, ns=(1, 1))
        os.utime(path / servers.LOCK, ns=(1, 1))
        outcome = w.retire()
        assert outcome['outcome'] == 'complete', outcome
        assert not w.folder.exists()


def test_a_birth_identity_is_read_from_the_file_itself(short_test_folder):
    """layout.matches: five values compare the birth time too, three compare device, inode and uid alone, and anything
    else matches nothing. The birth time is the inode's own, unmoved by a change of mode or times."""
    with short_test_folder() as temporary:
        target = Path(temporary) / 'file'
        target.write_bytes(b'')
        found = born_of(target)
        descriptor = os.open(target, os.O_RDONLY)
        try:
            assert found[:3] == identity(os.fstat(descriptor))
            os.chmod(target, 0o640)
            os.utime(target, ns=(1, 1))
            assert born(descriptor) == found
            assert servers.matches(found, descriptor) and servers.matches(found[:3], descriptor)
            assert not servers.matches(reused(found), descriptor)
            assert not servers.matches(found[:4], descriptor) and not servers.matches(None, descriptor)
        finally:
            os.close(descriptor)


@contextmanager
def contextlib_exit():
    from contextlib import ExitStack
    with ExitStack() as stack:
        yield stack


def test_an_unmarked_container_keeps_the_legacy_route(monkeypatch, short_test_folder):
    """A record that is not marked as an installed drill's is never retired by the four facts: its leftover socket with
    no birth stays held by the legacy proof, as before."""
    with world(monkeypatch, short_test_folder, installed=False) as w:
        w.namespace()
        before = tree(w.folder)
        held(w.retire(), 'legacy server process/run ownership unproved')
        assert tree(w.folder) == before


def test_the_holder_scan_counts_unrelated_unreadable_processes_apart(tmp_path):
    folder = tmp_path / 'scan'
    folder.mkdir()
    target = folder / 'held'
    target.write_text('x')
    info = target.stat()
    files = {(info.st_dev, info.st_ino)}
    budget = SimpleNamespace(check=lambda where: None)
    assert procs.holders(files, folder, set(), budget)['holders'] == []
    descriptor = os.open(target, os.O_RDONLY)
    try:
        with live_process(pass_fds=(descriptor,)) as (pid, _):
            found = procs.holders(files, folder, set(), budget)
            assert pid in found['holders'] and found['unread_participants'] == []
    finally:
        os.close(descriptor)


# -- publication by the parent ------------------------------------------------------------------------------------

def packet_for(w, path, server, *, creator=None, nonce=NONCE):
    creator = creator or (os.getpid(), procs.start_time(os.getpid()))
    born = w.birth(path, server=server, creator=creator)
    return dict(version=2, creator={'pid': creator[0], 'start': creator[1]},
                server={'pid': server[0], 'start': server[1]}, boot=born['boot'], owner=nonce,
                parts=born['parts'], directories=born['directories'], lock=born['lock'], socket=born['socket'],
                netns=born['netns'])


def test_a_reported_birth_is_published_once_and_a_retry_is_the_same(monkeypatch, short_test_folder):
    with world(monkeypatch, short_test_folder) as w, live_process() as server:
        path = w.namespace(listen=True)
        creator = (os.getpid(), procs.start_time(os.getpid()))
        packet = packet_for(w, path, server)
        context = dict(registry=str(w.registry), run=RUN, name=w.folder.name)
        birth = servers.publish(packet, creator, **context)
        assert w.record()['servers'] == {f'{path.name}/s': birth}
        assert birth['creator'] == {'pid': creator[0], 'start': creator[1]} and birth['owner'] == NONCE
        assert servers.publish(packet, creator, **context) == birth, 'an identical retry is accepted'
        assert w.record()['servers'] == {f'{path.name}/s': birth}


@pytest.mark.parametrize('case', ['other-creator', 'unmarked', 'socket-differs', 'lock-differs', 'socket-reborn',
                                  'lock-reborn', 'namespace-reborn', 'no-nonce', 'other-boot', 'conflict',
                                  'bad-parts', 'five-in-version-1'])
def test_a_birth_that_does_not_prove_itself_is_not_published(monkeypatch, short_test_folder, case):
    with world(monkeypatch, short_test_folder, installed=case != 'unmarked') as w, \
            live_process(nonce=NONCE if case != 'no-nonce' else 'f' * 32) as server:
        path = w.namespace(listen=True)
        creator = (os.getpid(), procs.start_time(os.getpid()))
        packet = packet_for(w, path, server)
        if case == 'other-creator':
            creator = ended_process()
        elif case == 'socket-differs':
            packet['socket'] = [packet['socket'][0], packet['socket'][1] + 1, packet['socket'][2]]
        elif case == 'lock-differs':
            packet['lock'] = [packet['lock'][0], packet['lock'][1] + 1, packet['lock'][2]]
        elif case in ('socket-reborn', 'lock-reborn'):  # the same inode, born at another time
            field = case.split('-')[0]
            packet[field] = reused(packet[field])
        elif case == 'namespace-reborn':
            packet['directories'] = [reused(packet['directories'][0])]
        elif case == 'five-in-version-1':  # a birth identity is a version 2 packet's
            packet['version'] = 1
        elif case == 'other-boot':
            packet['boot'] = 'synthetic-other-boot'
        elif case == 'bad-parts':
            packet['parts'] = ['..', 's']
        context = dict(registry=str(w.registry), run=RUN, name=w.folder.name)
        if case == 'conflict':
            servers.publish(packet, creator, **context)
            packet['owner'] = NONCE[::-1]
        before = w.record()
        with pytest.raises(servers.Refused):
            servers.publish(packet, creator, **context)
        assert w.record() == before, 'nothing written'


# -- the drill's half of the channel ------------------------------------------------------------------------------

def test_the_channel_is_popped_and_must_be_a_connected_unix_stream(monkeypatch):
    monkeypatch.delenv(drill.BIRTH_CHANNEL_VARIABLE, raising=False)
    assert drill.birth_channel() is None
    for value in ('x', '1', '999999'):
        monkeypatch.setenv(drill.BIRTH_CHANNEL_VARIABLE, value)
        with pytest.raises(ShipError):
            drill.birth_channel()
        assert drill.BIRTH_CHANNEL_VARIABLE not in os.environ, 'popped, so no child inherits its name'
    read, write = os.pipe()
    try:
        monkeypatch.setenv(drill.BIRTH_CHANNEL_VARIABLE, str(read))
        with pytest.raises(ShipError):
            drill.birth_channel()
    finally:
        os.close(read)
        os.close(write)
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        monkeypatch.setenv(drill.BIRTH_CHANNEL_VARIABLE, str(child.detach()))
        report = drill.birth_channel()
        assert isinstance(report, drill.BirthReport) and not os.get_inheritable(report.channel.fileno())
        report.close()
    finally:
        parent.close()


def test_a_channel_outside_the_temporary_drydock_starts_nothing(monkeypatch):
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        monkeypatch.setenv(drill.BIRTH_CHANNEL_VARIABLE, str(child.detach()))
        monkeypatch.setattr(drill, 'temporary_copy', lambda ship: pytest.fail('nothing of a ship is copied'))
        with pytest.raises(ShipError, match='temporary drydock alone'):
            drill.run(SimpleNamespace())
    finally:
        parent.close()


def fake_birth(tmp_path):
    folder = tmp_path / 'qd-pt-larch'
    folder.mkdir(mode=0o700)
    (folder / servers.LOCK).write_bytes(NAMESPACE_HEADER)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(folder / 's'))
    listener.close()
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    endpoint = os.open(folder / 's', os.O_PATH | os.O_NOFOLLOW)
    owned = SimpleNamespace(pid=os.getpid(), start=procs.start_time(os.getpid()), nonce=NONCE, name='s',
                            namespace=SimpleNamespace(folder=folder), socket_fd=endpoint)
    return owned, SimpleNamespace(directory=directory), (directory, endpoint)


@pytest.mark.parametrize('answer', ['confirmed', 'refused', 'silent', 'partial'])
def test_the_drill_waits_for_its_parents_confirmation(short_test_folder, monkeypatch, answer):
    with short_test_folder() as temporary:  # a socket path inside the AF_UNIX bound, whatever the run's scratch is
        waits_for_confirmation(Path(temporary), monkeypatch, answer)


def waits_for_confirmation(tmp_path, monkeypatch, answer):
    owned, held_locks, descriptors = fake_birth(tmp_path)
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    monkeypatch.setattr(drill, 'BIRTH_CONFIRM_SECONDS', 0.5)
    received = []

    def respond():
        received.append(parent.recv(65536))
        if answer == 'confirmed':
            parent.sendall(b'confirmed\n')
        elif answer == 'refused':
            parent.sendall(b'refused: synthetic reason\n')
        elif answer == 'partial':
            parent.sendall(b'confir')  # and then nothing: the total deadline ends the wait, partial reads included

    thread = threading.Thread(target=respond)
    thread.start()
    report = drill.BirthReport(child)
    try:
        if answer == 'confirmed':
            report(owned, held_locks)
        else:
            with pytest.raises(OwnershipError, match='not confirmed'):
                report(owned, held_locks)
    finally:
        thread.join(5)
        report.close()
        parent.close()
        for descriptor in descriptors:
            os.close(descriptor)
    packet = json.loads(received[0])
    assert packet['parts'] == ['qd-pt-larch', 's'] and packet['owner'] == NONCE
    assert packet['creator']['pid'] == os.getpid() and packet['server']['pid'] == os.getpid()
    assert packet['version'] == drill.BIRTH_PACKET_VERSION == 2
    assert packet['socket'] == born_of(tmp_path / 'qd-pt-larch' / 's')
    assert packet['lock'] == born_of(tmp_path / 'qd-pt-larch' / servers.LOCK)
    assert packet['directories'] == [born_of(tmp_path / 'qd-pt-larch')]


def identities_of(folder):
    return {'directories': [identity(folder.lstat())], 'lock': identity((folder / servers.LOCK).lstat()),
            'socket': identity((folder / 's').lstat())}


def test_a_birth_identity_waits_for_the_filesystems_clock_to_pass_it(short_test_folder, monkeypatch):
    """The drill reports birth identities only once the filesystem's own clock is past every birth it read, so that no
    later file can share one, whatever the timestamp precision; the files are read again, unchanged."""
    with short_test_folder() as temporary:
        folder = Path(temporary) / 'qd-pt-larch'
        owned, held_locks, descriptors = fake_birth(Path(temporary))
        latest = max(born_of(path)[3:] for path in (folder, folder / servers.LOCK, folder / 's'))
        real, seen = drill.probe_birth, []

        def probe(directory):
            seen.append(directory)
            return list(latest) if len(seen) < 3 else real(directory)  # the same tick twice, then the clock moves

        monkeypatch.setattr(drill, 'probe_birth', probe)
        try:
            found = drill.BirthReport(None).identities(owned, held_locks)
        finally:
            for descriptor in descriptors:
                os.close(descriptor)
        assert len(seen) >= 3 and seen[0] == held_locks.directory
        assert found == {'directories': [born_of(folder)], 'lock': born_of(folder / servers.LOCK),
                         'socket': born_of(folder / 's')}
        assert sorted(os.listdir(folder)) == [servers.LOCK, 's'], 'the probe leaves nothing'


@pytest.mark.parametrize('case', ['no-probe', 'clock-stays', 'changed', 'no-birth-time'])
def test_an_unproved_birth_is_reported_by_device_inode_and_uid(short_test_folder, monkeypatch, case):
    """No birth time, no probe, a clock that never passes within the bound, or a file that changed between the two
    reads: all three files are reported by device, inode and uid alone, a birth the test tool never retires."""
    with short_test_folder() as temporary:
        folder = Path(temporary) / 'qd-pt-larch'
        owned, held_locks, descriptors = fake_birth(Path(temporary))
        if case == 'no-probe':
            monkeypatch.setattr(drill, 'probe_birth', lambda directory: None)
        elif case == 'clock-stays':
            monkeypatch.setattr(drill, 'probe_birth', lambda directory: [0, 0])
            monkeypatch.setattr(drill, 'BIRTH_SETTLE_SECONDS', 0.0)
        elif case == 'changed':
            real, calls = drill.BirthReport._births, []

            def births(owned, held):
                found = real(owned, held)
                calls.append(found)
                return {**found, 'lock': reused(found['lock'])} if len(calls) == 2 else found

            monkeypatch.setattr(drill.BirthReport, '_births', staticmethod(births))
        else:
            monkeypatch.setattr(drill, 'file_birth', lambda descriptor: None)
        try:
            found = drill.BirthReport(None).identities(owned, held_locks)
        finally:
            for descriptor in descriptors:
                os.close(descriptor)
        assert found == identities_of(folder)


def test_the_parent_answers_every_packet_and_keeps_each_refusal():
    published = []

    class Registration:
        def publish(self, packet, creator, name):
            if packet.get('bad'):
                raise servers.Refused('synthetic refusal')
            published.append((packet, creator, name))
            return {'parts': ['qd-pt-larch', 's']}

    channel = birthmod.Channel(Registration(), 'qd-drill-larch')
    channel.creator = (os.getpid(), procs.start_time(os.getpid()))
    peer = socket.socket(fileno=os.dup(channel.child.fileno()))
    try:
        channel.answer(b'{"version": 1}')
        assert peer.recv(200) == b'confirmed\n' and published and channel.errors == []
        channel.answer(b'{"bad": true}')
        assert peer.recv(200).startswith(b'refused: Refused: synthetic refusal')
        channel.answer(b'not json')
        assert peer.recv(200).startswith(b'refused: ')
        assert len(channel.errors) == 2 and channel.births == [{'parts': ['qd-pt-larch', 's']}]
    finally:
        peer.close()
        channel.close()


# -- the creator's hook -------------------------------------------------------------------------------------------

def test_a_delegated_peer_reports_its_birth_as_its_creator_does(short_test_folder):
    from quarterdeck.tmux import Tmux
    with short_test_folder() as temporary:
        server = Tmux.private(Path(temporary), use_environment=False)
        try:
            assert server.birth_report is None, 'no report unless a temporary drydock sets one'
            reports = []
            server.birth_report = lambda owned, held: reports.append(owned.nonce)
            peer = server.private_peer()
            assert peer.birth_report is server.birth_report and reports == []
        finally:
            server.close()


# -- the whole run ended, and complete births ---------------------------------------------------------------------

@pytest.mark.parametrize('case', ['missing', 'runner-live', 'group-live', 'groups-unreadable'])
def test_a_marked_container_waits_for_the_whole_run_to_end(monkeypatch, short_test_folder, case):
    with world(monkeypatch, short_test_folder) as w, contextlib_exit() as later:
        path = w.namespace()
        w.publish_births(w.birth(path))
        if case == 'missing':
            state = None
        elif case == 'runner-live':
            pid, start = later.enter_context(live_process())
            state = {'boot': procs.boot_id(), 'pid': pid, 'pid_start': start, 'groups': []}
        elif case == 'group-live':
            process = subprocess.Popen(['sleep', '60'], start_new_session=True)
            later.callback(lambda: (process.kill(), process.wait()))
            state = ended_state(groups=[(process.pid, procs.start_time(process.pid))])
        else:
            state = dict(ended_state(), groups=['not a group'])
        before = tree(w.folder)
        outcome = w.retire(state)
        assert outcome['outcome'] == 'held' and tree(w.folder) == before, outcome


def test_the_finalizing_runner_itself_and_a_reboot_are_no_veto(monkeypatch, short_test_folder):
    with world(monkeypatch, short_test_folder) as w:
        sessions.run_ended({'boot': 'synthetic-earlier-boot', 'pid': os.getpid(), 'pid_start': '1', 'groups': []},
                           w.folder)
        own = {'boot': procs.boot_id(), 'pid': os.getpid(), 'pid_start': procs.start_time(os.getpid()), 'groups': []}
        sessions.run_ended(own, w.folder)  # the runner finalizing its own run
        path = w.namespace()
        w.publish_births(w.birth(path))
        assert w.retire(own)['outcome'] == 'complete'


def test_an_ordinary_record_is_retired_as_before_whatever_the_state(monkeypatch, short_test_folder):
    with world(monkeypatch, short_test_folder, installed=False) as w:
        assert w.retire(None)['outcome'] == 'complete', 'an empty unmarked container needs no run evidence'


@pytest.mark.parametrize('field', ['boot', 'creator', 'creator-start', 'owner', 'start', 'netns', 'directories',
                                   'namespace-name'])
def test_a_stored_birth_missing_any_identity_holds(monkeypatch, short_test_folder, field):
    with world(monkeypatch, short_test_folder) as w:
        path = w.namespace()
        born = w.birth(path)
        if field == 'boot':
            born['boot'] = ''
        elif field == 'creator':
            born['creator'] = {'pid': 0, 'start': '1'}
        elif field == 'creator-start':
            born['creator'] = {'pid': born['creator']['pid'], 'start': 'later'}
        elif field == 'owner':
            born['owner'] = 'NOT-HEX'
        elif field == 'start':
            born['start'] = ''
        elif field == 'netns':
            born['netns'] = [1, 2]
        elif field == 'directories':
            born['directories'] = []
        else:
            born['parts'] = ['other-name', 's']
        assert not servers.complete_birth('/'.join(map(str, born['parts'])), born)
        w.publish_births(born)
        before = tree(w.folder)
        held(w.retire(), 'incomplete')
        assert tree(w.folder) == before


# -- interrupted and concurrent publication ---------------------------------------------------------------------

def test_an_interrupted_publication_writes_nothing_and_its_residue_stays_held(monkeypatch, short_test_folder):
    with world(monkeypatch, short_test_folder) as w, live_process() as server:
        path = w.namespace(listen=True)
        creator = (os.getpid(), procs.start_time(os.getpid()))
        context = dict(registry=str(w.registry), run=RUN, name=w.folder.name)
        before = w.record()

        def interrupted(*args, **kwargs):
            raise OSError('synthetic interruption before the record was replaced')
        with monkeypatch.context() as patch:
            patch.setattr(servers, 'write_json', interrupted)
            with pytest.raises(OSError):
                servers.publish(packet_for(w, path, server), creator, **context)
        assert w.record() == before, 'nothing published, nothing confirmed'
        # The records lock was released: the next publication goes through.
        assert servers.publish(packet_for(w, path, server), creator, **context)['parts'] == [path.name, 's']


def test_a_namespace_whose_birth_was_never_published_is_held(monkeypatch, short_test_folder):
    with world(monkeypatch, short_test_folder) as w:
        w.namespace()  # its drill was cut short before the parent published its birth
        before = tree(w.folder)
        held(w.retire(), 'not named by an installed drill birth')
        assert tree(w.folder) == before


def test_concurrent_publications_keep_one_another(monkeypatch, short_test_folder):
    with world(monkeypatch, short_test_folder) as w, contextlib_exit() as later:
        creator = (os.getpid(), procs.start_time(os.getpid()))
        context = dict(registry=str(w.registry), run=RUN, name=w.folder.name)
        packets = []
        for name, nonce in (('qd-pt-alder', 'a' * 32), ('qd-pt-birch', 'b' * 32)):
            server = later.enter_context(live_process(nonce=nonce))
            packets.append(packet_for(w, w.namespace(name, listen=True), server, nonce=nonce))
        barrier = threading.Barrier(len(packets))
        results, errors = [], []

        def publish(packet):
            barrier.wait(5)
            try:
                results.append(servers.publish(packet, creator, **context))
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=publish, args=(packet,)) for packet in packets]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        assert errors == [] and len(results) == 2
        assert sorted(w.record()['servers']) == ['qd-pt-alder/s', 'qd-pt-birch/s']


# -- the CI route -------------------------------------------------------------------------------------------------

def test_ci_registers_and_publishes_through_its_trusted_copy_and_explicit_pair(monkeypatch, short_test_folder):
    import sys
    import types
    with world(monkeypatch, short_test_folder) as w, live_process() as server:
        support = types.ModuleType('_qd_testrun_ci_support')
        support.servers, support.sessions = servers, sessions
        monkeypatch.setitem(sys.modules, '_qd_testrun_ci_support', support)
        context = {'registry': str(w.registry), 'run': RUN}
        plugin = SimpleNamespace(ci_sessions=SimpleNamespace(context=context))
        request = SimpleNamespace(config=SimpleNamespace(pluginmanager=SimpleNamespace(
            get_plugin=lambda name: plugin if name == 'qd-testrun-evidence-recorder' else None)))
        monkeypatch.delenv(sessions.RECORD_ENV)  # CI never reads the target's registry environment
        registration = birthmod.Registration(request)
        assert registration.context == context and registration.servers is servers
        folder = w.parent / 'qd-drill-ci'
        folder.mkdir(mode=0o700)
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            token = registration.register(w.parent, folder, descriptor)
            record = json.loads((w.registry / 'qd-drill-ci.json').read_text())
            assert token and record['owner'] == token and record[servers.INSTALLED] is True
            path = folder / 'qd-pt-larch'
            path.mkdir(mode=0o700)
            (path / servers.LOCK).write_bytes(NAMESPACE_HEADER)
            (path / servers.LOCK).chmod(0o600)
            listener = socket.socket(socket.AF_UNIX)
            listener.bind(str(path / 's'))
            listener.listen(1)
            try:
                creator = (os.getpid(), procs.start_time(os.getpid()))
                packet = dict(version=1, creator={'pid': creator[0], 'start': creator[1]},
                              server={'pid': server[0], 'start': server[1]}, boot=procs.boot_id(), owner=NONCE,
                              parts=[path.name, 's'], directories=[identity(path.lstat())],
                              lock=identity((path / servers.LOCK).lstat()), socket=identity((path / 's').lstat()),
                              netns=servers.netns())
                birth = registration.publish(packet, creator, 'qd-drill-ci')
                assert json.loads((w.registry / 'qd-drill-ci.json').read_text())['servers'] == {'qd-pt-larch/s': birth}
            finally:
                listener.close()
                for name in ('s', servers.LOCK):
                    (path / name).unlink()
                path.rmdir()
                sessions.unmark_empty(descriptor, token)
        finally:
            os.close(descriptor)
            folder.rmdir()


def test_without_a_registry_nothing_is_registered_and_no_channel_is_passed(monkeypatch, tmp_path):
    monkeypatch.delenv(sessions.RECORD_ENV, raising=False)
    with birthmod.container(tmp_path) as (folder, channel):
        assert folder.is_dir() and channel is None
    assert not folder.exists()


# -- unreadable processes -----------------------------------------------------------------------------------------

def unreadable(monkeypatch, pid):
    original = os.listdir

    def listdir(path='.'):
        if path == f'/proc/{pid}/fd':
            raise PermissionError(path)
        return original(path)
    monkeypatch.setattr(procs.os, 'listdir', listdir)


def test_an_unrelated_unreadable_process_is_counted_apart_and_vetoes_nothing(monkeypatch, short_test_folder):
    with world(monkeypatch, short_test_folder) as w, live_process() as (pid, _):
        path = w.namespace()
        w.publish_births(w.birth(path))
        found = []
        original = procs.holders
        monkeypatch.setattr(procs, 'holders', lambda *args: found.append(original(*args)) or found[-1])
        unreadable(monkeypatch, pid)
        assert w.retire()['outcome'] == 'complete'
        assert found and found[0]['unread'] >= 1 and found[0]['holders'] == []


def test_a_recorded_drill_pid_that_cannot_be_read_holds(monkeypatch, short_test_folder):
    """The creator's pid is now another process (a different start: the creator has ended), but its descriptors
    cannot be read, so it cannot be cleared as a holder."""
    with world(monkeypatch, short_test_folder) as w, live_process() as (pid, start):
        path = w.namespace()
        w.publish_births(w.birth(path, creator=(pid, str(int(start) - 1))))
        unreadable(monkeypatch, pid)
        before = tree(w.folder)
        held(w.retire(), 'cannot be inspected')
        assert tree(w.folder) == before


# -- the parent's deadlines ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('case', ['partial-packet', 'idle'])
def test_the_parent_ends_a_stalled_channel_at_its_deadline(monkeypatch, case):
    monkeypatch.setattr(birthmod, 'PACKET_SECONDS', 0.3)
    channel = birthmod.Channel(SimpleNamespace(publish=lambda *a: pytest.fail('nothing is published')),
                               'qd-drill-larch', lifetime=0.6 if case == 'idle' else 30)
    peer = socket.socket(fileno=os.dup(channel.child.fileno()))
    try:
        channel.started(SimpleNamespace(pid=os.getpid()))
        if case == 'partial-packet':
            peer.sendall(b'{"version": 1')  # and no end of line
        channel.thread.join(5)
        assert not channel.thread.is_alive(), 'the reader ended at its deadline'
        assert channel.errors and 'deadline passed' in channel.errors[0]
        assert (' inside a packet' in channel.errors[0]) is (case == 'partial-packet')
        assert channel.births == []
    finally:
        peer.close()
        channel.close()
