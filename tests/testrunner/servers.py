"""Durable birth records and bounded shutdown of a run's recorded private tmux servers.

This is test-tool infrastructure. It never discovers servers outside an identity/token-proved
session container, and a container alone grants no authority over an unrecorded endpoint.
"""
from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path
import socket
import stat
import subprocess
import time

from . import owned, procs
from .layout import DIRECTORY, RESULTS, Root, Refused, identity, is_temporary, matches, read_json, write_json

LOCK = '.qd-tmux-lock'
HEADER = b'quarterdeck private tmux namespace 1\n'
OWNER = 'QD_PRIVATE_TMUX_OWNER'


def legacy(container, where, data, run, budget):
    """Measure only this proved container; legacy authority also requires the server's run environment."""
    births = dict(data.get('servers', {}))

    def visit(descriptor, path, parts, directories):
        budget.check(path)
        entries = os.listdir(descriptor)
        if LOCK in entries:
            lock = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
            try:
                info = os.fstat(lock)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o600 or os.read(lock, len(HEADER) + 1) != HEADER):
                    raise Refused(f'{path}: legacy namespace header unproved; held')
                lock_identity = identity(info)
            finally:
                os.close(lock)
            for name in entries:
                budget.check(path / name)
                entry = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                if not stat.S_ISSOCK(entry.st_mode) or '/'.join((*parts, name)) in births:
                    continue
                command = ['tmux', '-S', str(path / name), '-N', '-f', '/dev/null',
                           'display-message', '-p', '#{pid} #{' + OWNER + '}']
                env = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'TMUX_PANE')}
                try:
                    found = subprocess.run(command, env=env, capture_output=True, text=True, timeout=2)
                    pid_text, nonce = found.stdout.strip().split()
                    pid = int(pid_text)
                    fields = procs.stat_fields(pid)
                    environment = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    raise Refused(f'{path / name}: legacy server process/run ownership unproved; held') from None
                if (found.returncode or not fields or fields[0] in procs.EXITED
                        or f'TESTRUNS_RUN={run}'.encode() not in environment
                        or f'{OWNER}={nonce}'.encode() not in environment
                        or identity(os.stat(name, dir_fd=descriptor, follow_symlinks=False)) != identity(entry)):
                    raise Refused(f'{path / name}: legacy server process/run ownership unproved; held')
                births['/'.join((*parts, name))] = {
                    'parts': [*parts, name], 'directories': directories, 'socket': identity(entry),
                    'lock': lock_identity, 'pid': pid, 'start': fields[19], 'boot': procs.boot_id(), 'owner': nonce}
        for name in entries:
            budget.check(path / name)
            entry = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            if stat.S_ISDIR(entry.st_mode):
                child = owned._open_exact(descriptor, name, identity(entry), path / name)
                try:
                    if entry.st_dev != os.fstat(container).st_dev:
                        raise Refused(f'{path / name}: legacy namespace filesystem differs; held')
                    visit(child, path / name, [*parts, name], [*directories, identity(entry)])
                finally:
                    os.close(child)

    visit(container, where, [], [])
    return births


def record(server, *, registry=None, run=None) -> None:
    """Called after the creator has verified a server's birth, while its namespace lock is held."""
    registry = os.environ.get('TESTRUN_SESSION_RECORDS') if registry is None else registry
    if not registry:
        return
    registry = Path(registry)
    run = os.environ.get('TESTRUNS_RUN', '') if run is None else run
    if registry.name != 'sessions' or registry.parent.name != run or registry.parent.parent.name != RESULTS:
        raise Refused('server registry does not name this run')
    project = registry.parents[3]
    root = Root(project, create=False)
    records = container = None
    try:
        records = root.child(RESULTS, run, 'sessions', create=False)
        # The server must be below one of this run's recorded session containers.
        path = Path(server.path)
        with os.scandir(records) as files:
            filenames = [entry.name for entry in files if not is_temporary(entry.name, suffix='.json')]
        for filename in filenames:
            data = read_json(records, filename, registry / filename)
            if not data:
                continue
            from .sessions import anchor_path, open_anchor
            folder = anchor_path(root, data) / data['name']
            if not path.is_relative_to(folder):
                continue
            parts = path.relative_to(folder).parts
            if len(parts) < 2:
                raise Refused('private server has no recorded namespace')
            anchor = open_anchor(root, data)
            try:
                container = owned._open_exact(anchor, data['name'], data['identity'], folder, data['owner'])
            finally:
                os.close(anchor)
            directories = []
            descriptor = os.dup(container)
            try:
                where = folder
                for name in parts[:-1]:
                    where /= name
                    child = owned._open_exact(descriptor, name, None, where)
                    os.close(descriptor)
                    descriptor = child
                    directories.append(identity(os.fstat(descriptor)))
                lock = os.stat(LOCK, dir_fd=descriptor, follow_symlinks=False)
                endpoint = os.stat(parts[-1], dir_fd=descriptor, follow_symlinks=False)
                if identity(endpoint) != identity(os.fstat(server.socket_fd)):
                    raise Refused('server changed before its durable birth record')
                birth = {'parts': list(parts), 'directories': directories, 'socket': identity(endpoint),
                         'lock': identity(lock), 'pid': server.pid, 'start': server.start,
                         'boot': procs.boot_id(), 'owner': server.nonce}
            finally:
                os.close(descriptor)
            # Parallel server births in the same pytest process preserve one another's records.
            fcntl.flock(records, fcntl.LOCK_EX)
            try:
                current = read_json(records, filename, registry / filename)
                if not current or current.get('owner') != data['owner'] or current.get('identity') != data['identity']:
                    raise Refused('session record changed while recording server birth')
                current.setdefault('servers', {})['/'.join(parts)] = birth
                write_json(records, filename, current)
            finally:
                fcntl.flock(records, fcntl.LOCK_UN)
            return
        # Nested child pytest owns its container locally and has no outer run authority.
    finally:
        for descriptor in (container, records):
            if descriptor is not None:
                os.close(descriptor)
        root.close()


def ended(birth):
    if birth.get('boot') != procs.boot_id():
        return True
    fields = procs.stat_fields(birth['pid'])
    if fields is None:
        if Path(f"/proc/{birth['pid']}").exists():
            raise Refused('recorded private server process is unreadable; held')
        return True
    return fields[0] in procs.EXITED or fields[19] != birth['start']


def _at(parent, name, recorded):
    """The status of ``name`` under ``parent``, not followed, and whether it is the recorded file (layout.matches: by
    its birth identity where one is recorded). Raises FileNotFoundError where nothing stands there."""
    descriptor = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    try:
        return os.fstat(descriptor), matches(recorded, descriptor)
    finally:
        os.close(descriptor)


def endpoint(descriptor, name, birth):
    try:
        info, same = _at(descriptor, name, birth['socket'])
    except FileNotFoundError:
        return False
    if not stat.S_ISSOCK(info.st_mode) or not same:
        raise Refused('recorded private endpoint changed; held')
    return True


def stop(descriptor, path, birth, budget):
    """Hold the creator's exact lock, verify birth, stop only -S path, then unlink a proved dead socket."""
    name = path.name
    def verify():
        if (identity(path.parent.lstat()) != identity(os.fstat(descriptor))
                or identity(os.stat(LOCK, dir_fd=descriptor, follow_symlinks=False)) != birth['lock']):
            raise Refused('private namespace or lock replaced; held')

    lock = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
    try:
        info = os.fstat(lock)
        if (not stat.S_ISREG(info.st_mode) or identity(info) != birth['lock']
                or stat.S_IMODE(info.st_mode) != 0o600 or os.read(lock, len(HEADER) + 1) != HEADER):
            raise Refused('recorded private namespace lock changed; held')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('private namespace lock is busy; held') from None
        verify()
        present = endpoint(descriptor, name, birth)
        if not ended(birth):
            if not present:
                raise Refused('recorded private server still live without its endpoint; held')
            env = dict(os.environ)
            env.pop('TMUX', None)
            env.pop('TMUX_PANE', None)
            command = ['tmux', '-S', str(path), '-N', '-f', '/dev/null']
            try:
                query = subprocess.run([*command, 'display-message', '-p', '#{pid} #{' + OWNER + '}'],
                                       env=env, capture_output=True, text=True, timeout=2)
            except subprocess.TimeoutExpired:
                raise Refused('private server did not answer; held') from None
            if query is not None and not query.returncode and query.stdout.strip() == f"{birth['pid']} {birth['owner']}":
                verify()
                endpoint(descriptor, name, birth)
                guard = '#{&&:#{==:#{pid},%s},#{==:#{%s},%s}}' % (birth['pid'], OWNER, birth['owner'])
                try:
                    subprocess.run([*command, 'if-shell', '-F', guard, 'kill-server'], env=env,
                                   capture_output=True, timeout=2, check=False)
                except subprocess.TimeoutExpired:
                    raise Refused('private server did not answer; held') from None
            # A server already shutting down may have stopped answering. Send nothing further;
            # wait for the same recorded process and endpoint to be proved dead, or hold.
        deadline = time.monotonic() + 2
        while True:
            budget.check(path)
            gone = ended(birth)
            present = endpoint(descriptor, name, birth)
            code = errno.ECONNREFUSED
            if present:
                with socket.socket(socket.AF_UNIX) as probe:
                    probe.settimeout(.1)
                    code = probe.connect_ex(str(path))
            if gone and (not present or code == errno.ECONNREFUSED):
                break
            if time.monotonic() >= deadline:
                raise Refused(f'private server or socket listener remains live or uncertain ({code}); held')
            time.sleep(.01)
        if present:
            verify()
            if endpoint(descriptor, name, birth) and ended(birth):
                os.unlink(name, dir_fd=descriptor)
    finally:
        os.close(lock)


def retire(container, where, data, budget):
    """Only explicitly recorded endpoints, then their empty recorded namespaces, deepest first."""
    namespaces = {}
    locks = {}
    for birth in data.get('servers', {}).values():
        parts = birth.get('parts', [])
        directories = birth.get('directories', [])
        if (len(parts) < 2 or len(directories) != len(parts) - 1
                or any(not isinstance(p, str) or p in ('', '.', '..') or '/' in p for p in parts)
                or not isinstance(birth.get('pid'), int) or birth['pid'] <= 0
                or not isinstance(birth.get('owner'), str) or len(birth['owner']) != 32
                or any(c not in '0123456789abcdef' for c in birth['owner'])
                or not str(birth.get('start', '')).isdigit() or not birth.get('boot')):
            raise Refused('private server birth record is incomplete; held')
        descriptor = os.dup(container)
        path = where
        try:
            for name, expected in zip(parts[:-1], directories):
                path /= name
                budget.check(path)
                try:
                    child = owned._open_exact(descriptor, name, expected, path)
                except Refused:
                    try:
                        os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                    except FileNotFoundError:
                        if ended(birth):
                            break
                    raise
                os.close(descriptor)
                descriptor = child
                namespaces[tuple(path.relative_to(where).parts)] = expected
            else:
                stop(descriptor, path / parts[-1], birth, budget)
                locks[tuple(parts[:-1])] = birth['lock']
        finally:
            os.close(descriptor)
    for parts in sorted(namespaces, key=len, reverse=True):
        descriptor = os.dup(container)
        try:
            path = where
            for name in parts:
                path /= name
                child = owned._open_exact(descriptor, name, namespaces[tuple(path.relative_to(where).parts)], path)
                os.close(descriptor)
                descriptor = child
            entries = os.listdir(descriptor)
            if entries == [LOCK] and parts in locks:
                # Every endpoint was processed above. No listener/server was inferred from a filename.
                if identity(os.stat(LOCK, dir_fd=descriptor, follow_symlinks=False)) != locks[parts]:
                    raise Refused(f'{path}: recorded namespace lock changed; held')
                os.unlink(LOCK, dir_fd=descriptor)
                entries = []
            if entries:
                raise Refused(f'{path}: nonempty recorded namespace; held')
            parent = container if len(parts) == 1 else os.open(path.parent, DIRECTORY)
            try:
                if identity(os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)) != identity(os.fstat(descriptor)):
                    raise Refused(f'{path}: namespace replaced; held')
                os.rmdir(parts[-1], dir_fd=parent)
            finally:
                if parent != container:
                    os.close(parent)
        finally:
            os.close(descriptor)


# -- installed drills: births reported over an inherited channel, retired only on four proved facts ------------------

INSTALLED = 'installed_drill'  # a session record's mark: a container made for one installed drill's command alone
PUBLISH_SECONDS = 10.0  # the bound on the records lock when publishing one reported birth
NAMESPACE_PREFIX = 'qd-pt-'


def _identity3(value) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(isinstance(item, int) and not isinstance(item, bool) for item in value))


def _born5(value) -> bool:
    """A birth identity: device, inode and uid, and the birth time's seconds and nanoseconds (layout.born)."""
    return (isinstance(value, list) and len(value) == 5 and 0 <= value[4] < 1_000_000_000
            and all(isinstance(item, int) and not isinstance(item, bool) for item in value))


def _file_identity(value, version) -> bool:
    """A reported file identity: three values in a version 1 packet; in a version 2 packet a birth identity, or three
    where the drill could not prove a birth time. Either is published; only a birth identity can be retired."""
    return _identity3(value) or (version == 2 and _born5(value))


def _plain_name(name) -> bool:
    return isinstance(name, str) and name not in ('', '.', '..') and '/' not in name and '\0' not in name


def _endpoint_name(name) -> bool:
    return _plain_name(name) and (name == 's' or (name.startswith('s-') and len(name) > 2 and all(
        c in '-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789' for c in name[2:])))


def netns() -> list:
    return identity(os.stat('/proc/self/ns/net'))


def _flock_bounded(descriptor: int, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise Refused('session records lock busy; birth not published') from None
            time.sleep(.01)


def birth_of(packet, creator) -> dict:
    """The birth a reported packet states, or Refused. ``creator`` is the (pid, start) the parent spawned: the packet's
    creator must be exactly that process, still live, on this boot and in this network namespace."""
    if not isinstance(packet, dict) or packet.get('version') not in (1, 2) or isinstance(packet.get('version'), bool):
        raise Refused('installed drill birth packet unrecognized; not published')
    parts, server, origin = packet.get('parts'), packet.get('server'), packet.get('creator')
    version = packet['version']
    if (not isinstance(parts, list) or len(parts) != 2 or not _plain_name(parts[0])
            or not parts[0].startswith(NAMESPACE_PREFIX) or not _endpoint_name(parts[1])
            or not isinstance(packet.get('directories'), list) or len(packet['directories']) != 1
            or not all(_file_identity(item, version) for item in (*packet['directories'], packet.get('lock'),
                                                                   packet.get('socket')))
            or not _identity3(packet.get('netns'))
            or not isinstance(server, dict) or not isinstance(origin, dict)
            or not isinstance(server.get('pid'), int) or server['pid'] <= 0
            or not str(server.get('start', '')).isdigit()
            or not isinstance(packet.get('owner'), str) or len(packet['owner']) != 32
            or any(c not in '0123456789abcdef' for c in packet['owner'])):
        raise Refused('installed drill birth packet incomplete; not published')
    pid, start = creator
    if (origin.get('pid') != pid or str(origin.get('start')) != str(start)
            or procs.alive({pid: str(start)}) != {pid: str(start)}):
        raise Refused('installed drill birth reported by another process than the spawned drill; not published')
    if packet.get('boot') != procs.boot_id() or packet['netns'] != netns():
        raise Refused('installed drill birth from another boot or network namespace; not published')
    return {'parts': list(parts), 'directories': [list(packet['directories'][0])], 'socket': list(packet['socket']),
            'lock': list(packet['lock']), 'pid': server['pid'], 'start': str(server['start']),
            'boot': packet['boot'], 'owner': packet['owner'], 'creator': {'pid': pid, 'start': str(start)},
            'netns': list(packet['netns'])}


def publish(packet, creator, *, registry, run, name) -> dict:
    """Check one installed drill's reported birth against the run's record of its marked container and the live
    processes, then merge it into that record under the records lock: the parent's half of the drill's channel.
    Raises Refused; the caller confirms only after this returns. Identical retries are accepted, a conflicting birth for
    the same endpoint is held."""
    birth = birth_of(packet, creator)
    registry = Path(registry)
    if registry.name != 'sessions' or registry.parent.name != run or registry.parent.parent.name != RESULTS:
        raise Refused('server registry does not name this run')
    root = Root(registry.parents[3], create=False)
    records = anchor = container = namespace = None
    filename = name + '.json'
    try:
        records = root.child(RESULTS, run, 'sessions', create=False)
        data = read_json(records, filename, registry / filename)
        if not data or data.get(INSTALLED) is not True or data.get('name') != name:
            raise Refused('installed drill container is not marked in this run; not published')
        from .sessions import anchor_path, open_anchor
        folder = anchor_path(root, data) / name
        anchor = open_anchor(root, data)
        container = owned._open_exact(anchor, name, data['identity'], folder, data['owner'])
        namespace = owned._open_exact(container, birth['parts'][0], birth['directories'][0][:3],
                                      folder / birth['parts'][0])
        if not matches(birth['directories'][0], namespace):
            raise Refused('installed drill namespace is not the reported one; not published')
        lock = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=namespace)
        try:
            info = os.fstat(lock)
            if (not stat.S_ISREG(info.st_mode) or not matches(birth['lock'], lock)
                    or stat.S_IMODE(info.st_mode) != 0o600 or os.read(lock, len(HEADER) + 1) != HEADER):
                raise Refused('installed drill namespace lock is not the reported one; not published')
        finally:
            os.close(lock)
        endpoint, same = _at(namespace, birth['parts'][1], birth['socket'])
        if not stat.S_ISSOCK(endpoint.st_mode) or not same:
            raise Refused('installed drill endpoint is not the reported socket; not published')
        fields = procs.stat_fields(birth['pid'])
        try:
            environment = Path(f"/proc/{birth['pid']}/environ").read_bytes().split(b'\0')
        except OSError:
            environment = []
        if (not fields or len(fields) <= 19 or fields[0] in procs.EXITED or fields[19] != birth['start']
                or f"{OWNER}={birth['owner']}".encode() not in environment):
            raise Refused('installed drill server is not the reported live process; not published')
        _flock_bounded(records, PUBLISH_SECONDS)
        try:
            current = read_json(records, filename, registry / filename)
            if (not current or current.get('owner') != data['owner'] or current.get('identity') != data['identity']
                    or current.get(INSTALLED) is not True):
                raise Refused('session record changed while publishing a birth; not published')
            key = '/'.join(birth['parts'])
            known = current.setdefault('servers', {}).get(key)
            if known is not None and known != birth:
                raise Refused('a different birth is already published for this endpoint; held')
            current['servers'][key] = birth
            write_json(records, filename, current)
        finally:
            fcntl.flock(records, fcntl.LOCK_UN)
        return birth
    finally:
        for descriptor in (namespace, container, anchor, records):
            if descriptor is not None:
                os.close(descriptor)
        root.close()


def _bound_unix_paths() -> dict[str, set[int]]:
    """Bound Unix socket paths of this network namespace and their kernel socket inodes. Raises OSError."""
    bound: dict[str, set[int]] = {}
    for line in Path('/proc/net/unix').read_text().splitlines()[1:]:
        fields = line.split(None, 7)
        if len(fields) == 8 and fields[7].startswith('/'):
            bound.setdefault(fields[7], set()).add(int(fields[6]))
    return bound


def complete_birth(key, birth, *, born=True) -> bool:
    """Whether a stored installed drill birth is whole, as publish wrote it: its place, its namespace, lock and socket
    birth identities (layout.born), its network namespace identity, the server's pid and start, the boot, the owner
    nonce, and the creator's pid and start. Anything missing or malformed is no proof, and its container is held. An
    older birth, or one whose birth time the drill could not prove, names those three by device, inode and uid alone,
    which a replacement that reuses the inode keeps: it is no proof either. ``born=False`` asks only whether a birth
    is otherwise whole, to say which it is."""
    file_identity = _born5 if born else (lambda value: _born5(value) or _identity3(value))
    if not isinstance(birth, dict):
        return False
    parts, creator, owner = birth.get('parts'), birth.get('creator'), birth.get('owner')
    return (isinstance(parts, list) and len(parts) == 2 and '/'.join(map(str, parts)) == key
            and _plain_name(parts[0]) and parts[0].startswith(NAMESPACE_PREFIX) and _endpoint_name(parts[1])
            and isinstance(birth.get('directories'), list) and len(birth['directories']) == 1
            and all(file_identity(item) for item in (birth['directories'][0], birth.get('lock'), birth.get('socket')))
            and _identity3(birth.get('netns'))
            and isinstance(birth.get('pid'), int) and not isinstance(birth['pid'], bool) and birth['pid'] > 0
            and str(birth.get('start', '')).isdigit()
            and isinstance(birth.get('boot'), str) and bool(birth['boot'].strip())
            and isinstance(owner, str) and len(owner) == 32 and all(c in '0123456789abcdef' for c in owner)
            and isinstance(creator, dict) and isinstance(creator.get('pid'), int)
            and not isinstance(creator['pid'], bool) and creator['pid'] > 0 and str(creator.get('start', '')).isdigit())


def retire_marked(container, where, data, budget):
    """A marked installed drill container's namespaces, only when every one of its births proves all four facts, all
    checked before anything is unlinked: (1) no socket in the kernel, by the endpoint (absent or refusing) and by the
    namespace's bound paths, in the birth's network namespace; (2) no lock held, by the locks table and by taking both
    exclusive flocks, kept through removal; (3) the creator and the server ended, by boot, pid and start; (4) no
    process holds any of its files, by every visible process's descriptors (procs.holders). Unknown entries, a socket
    with no birth, any mismatch or anything unread holds. No signal, no adoption, no recursive removal."""
    births = dict(data.get('servers', {}))
    namespaces: dict[str, list] = {}
    for key, birth in births.items():
        if not complete_birth(key, birth):
            if complete_birth(key, birth, born=False):
                raise Refused(f'{where}: installed drill birth has no birth time to tell its files from replacements '
                              '(an older or unproved birth); held')
            raise Refused(f'{where}: installed drill birth record is incomplete; held')
        parts = birth['parts']
        if namespaces.setdefault(parts[0], birth['directories'][0]) != birth['directories'][0]:
            raise Refused(f'{where}: installed drill births disagree on a namespace; held')
    native = f'tmux-{os.getuid()}'
    for entry in os.listdir(container):
        budget.check(where / entry)
        if entry not in namespaces and entry not in (owned.MARKER, native):
            raise Refused(f'{where / entry}: not named by an installed drill birth; held')
    held: list[int] = []
    removals = []
    try:
        for name, expected in namespaces.items():
            path = where / name
            directory = owned._open_exact(container, name, expected[:3], path)
            held.append(directory)
            if not matches(expected, directory):
                raise Refused(f'{path}: installed drill namespace is not the one born (replaced); held')
            mine = {birth['parts'][1]: birth for birth in births.values() if birth['parts'][0] == name}
            locks = {tuple(birth['lock']) for birth in mine.values()}
            if len(locks) != 1:
                raise Refused(f'{path}: installed drill births disagree on the namespace lock; held')
            for entry in os.listdir(directory):
                budget.check(path / entry)
                if entry != LOCK and entry not in mine:
                    raise Refused(f'{path / entry}: an entry with no installed drill birth; held')
            lock = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            held.append(lock)
            info = os.fstat(lock)
            if (not stat.S_ISREG(info.st_mode) or not matches(list([*locks][0]), lock)
                    or stat.S_IMODE(info.st_mode) != 0o600 or os.read(lock, len(HEADER) + 1) != HEADER):
                raise Refused(f'{path}: installed drill namespace lock changed; held')
            removals.append((name, directory, lock, mine))
        # (3) every creator and server ended.
        for birth in births.values():
            creator = birth['creator']
            if (birth.get('boot') == procs.boot_id()
                    and (not ended(birth) or procs.alive({creator.get('pid'): str(creator.get('start'))}))):
                raise Refused(f'{where}: an installed drill creator or server still runs; held')
        # (1) no socket in the kernel, in the birth's own network namespace.
        try:
            bound = _bound_unix_paths()
        except OSError:
            raise Refused(f'{where}: the kernel socket table cannot be read; held') from None
        for name, directory, _, mine in removals:
            for endpoint_name, birth in mine.items():
                if birth['netns'] != netns():
                    raise Refused(f'{where}: an installed drill birth from another network namespace; held')
                path = where / name / endpoint_name
                if str(path) in bound:  # a bound socket, its name unlinked or not: a veto, never ownership
                    raise Refused(f'{path}: a kernel socket is still bound at this endpoint; held')
                if endpoint(directory, endpoint_name, birth):
                    with socket.socket(socket.AF_UNIX) as probe:
                        probe.settimeout(.1)
                        code = probe.connect_ex(str(path))
                    if code != errno.ECONNREFUSED:
                        raise Refused(f'{path}: the endpoint accepts or its state is uncertain ({code}); held')
        # (2) no lock held: none in the locks table, then both exclusive flocks taken and kept through removal.
        from .layout import _flock_files
        try:
            flocked = _flock_files()
        except OSError:
            raise Refused(f'{where}: the locks table cannot be read; held') from None
        for name, directory, lock, mine in removals:
            for descriptor in (directory, lock):
                info = os.fstat(descriptor)
                if (info.st_dev, info.st_ino) in flocked:
                    raise Refused(f'{where / name}: its namespace lock is held; held')
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Refused(f'{where / name}: its namespace lock is busy; held') from None
        # (4) no process holds any of its files.
        files = {tuple(identity(os.fstat(container))[:2])}
        for name, directory, lock, mine in removals:
            files |= {tuple(identity(os.fstat(directory))[:2]), tuple(identity(os.fstat(lock))[:2])}
            files |= {tuple(birth['socket'][:2]) for birth in mine.values()}
        participants = {birth['pid'] for birth in births.values()} | {
            birth['creator'].get('pid') for birth in births.values()}
        found = procs.holders(files, where, participants, budget)
        if found['holders']:
            raise Refused(f"{where}: process {found['holders'][0]} holds a file of the installed drill container; held")
        if found['unread_participants']:
            raise Refused(f'{where}: a recorded drill process cannot be inspected; held')
        # Revalidated just before descriptor-relative removal of proved entries alone. The namespace and its lock are
        # held open from their birth checks above, so their inodes cannot be freed and reused meanwhile: device, inode
        # and uid suffice to tell whether the names still lead to them.
        for name, directory, lock, mine in removals:
            if identity(os.stat(name, dir_fd=container, follow_symlinks=False)) != namespaces[name][:3]:
                raise Refused(f'{where / name}: namespace replaced; held')
            for endpoint_name, birth in mine.items():
                if endpoint(directory, endpoint_name, birth):
                    os.unlink(endpoint_name, dir_fd=directory)
            if identity(os.stat(LOCK, dir_fd=directory, follow_symlinks=False)) != identity(os.fstat(lock)):
                raise Refused(f'{where / name}: namespace lock replaced; held')
            os.unlink(LOCK, dir_fd=directory)
            if os.listdir(directory):
                raise Refused(f'{where / name}: nonempty installed drill namespace; held')
            os.rmdir(name, dir_fd=container)
    finally:
        for descriptor in held:
            os.close(descriptor)
