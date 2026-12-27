"""An optional, independently bounded candidate read of the ordinary post store."""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
from datetime import datetime
import fcntl
import json
import os
import select
import socket
import sqlite3
import stat
import threading
import time
import tomllib

from . import file_watch, fleet_post, post, post_dir, post_index, post_threads, post_timer, trusted_files
from .post_view import REFUSED, SHORTS
from .ship import ShipError


NAMESPACE = 'post-index'
SOCKET = 'reader.sock'
BUDGET_NS = 25_000_000
RETURN_NS = 1_000_000
PACKET = 128 * 1024
REQUEST = 4096
REFRESH_SECONDS = 0.1
_UNPROVED = (OSError, ValueError, TypeError, KeyError, sqlite3.Error, ShipError, post_index.IndexUnavailable)


def _remaining(deadline):
    return max(0, deadline - time.monotonic_ns()) / 1e9


def _socket_name(directory):
    # The runtime can exceed sockaddr_un's path limit. Resolve this descriptor in the calling process.
    return f'/proc/self/fd/{directory}/{SOCKET}'


def _connect(store, request, deadline):
    directory = post_dir.open_directory(store.dir.parent / NAMESPACE, create=False)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
            connection.setblocking(False)
            if not _remaining(deadline):
                return None
            connection.connect(_socket_name(directory))
            if connection.send(request) != len(request):
                return None
            if select.select([connection], [], [], _remaining(deadline))[0] and _remaining(deadline):
                packet = connection.recv(PACKET + 1)
                if 0 < len(packet) <= PACKET:
                    return packet
    finally:
        os.close(directory)
    return None


def _thread_from_wire(data, runtime=None):
    def rows(key):
        return tuple(data[key])
    messages = tuple(post.Message.from_json(text) for text in data['messages'])
    if runtime is not None:
        messages = tuple(post_timer.view(runtime, message) for message in messages)
    return post_threads.Thread(data['root'], data['requested'], messages,
                               rows('others'), rows('continuations'), rows('forwards'),
                               rows('readable'), tuple(map(tuple, data['settled'])), rows('unshown'))


def ordinary(store):
    return not any(os.path.lexists(store.dir.parent / name) for name in (SHORTS, REFUSED))


def try_read(store, reference, *, reader=None):
    """Try once. The caller falls back on None. It never waits for a blocked discovery or cancelled worker."""
    deadline = time.monotonic_ns() + BUDGET_NS
    finished = threading.Event()
    result = None

    def exchange():
        nonlocal result
        try:
            if not ordinary(store) or not _remaining(deadline):
                return
            request = json.dumps([deadline, reference, reader]).encode()
            if len(request) > REQUEST:
                return
            packet = _connect(store, request, deadline)
            if packet is not None and _remaining(deadline):
                if reader is None:
                    result = post_timer.view(store.dir.parent.parent, post.Message.from_json(packet.decode()))
                else:
                    result = _thread_from_wire(json.loads(packet), store.dir.parent.parent)
        except _UNPROVED:
            pass
        finally:
            finished.set()

    try:
        threading.Thread(target=exchange, name='post-lookup', daemon=True).start()
    except RuntimeError:
        return None
    # Leave part of the shared budget for the caller to wake and return.
    return result if finished.wait(_remaining(deadline - RETURN_NS)) and _remaining(deadline) else None


def _aged(started, stamp):
    return max(stamp[2:4]) + post.POST_TIMESTAMP_TICK_NS < started <= time.time_ns()


def _ordinary_inputs(store, reader, started):
    """Certify the local case. Other routes and notice histories use the full reader."""
    runtime = store.dir.parent.parent
    declaration = runtime.parent / 'ship.toml'
    post_root = store.dir.parent
    paths = [declaration, runtime, post_root, post_root / 'imports', post_root / 'forwarded',
             post_root / SHORTS, post_root / REFUSED]
    if reader is not None:
        if not fleet_post.component(reader):
            raise post_index.IndexUnavailable('invalid reader')
        journal = trusted_files.path(runtime, reader, trusted_files.REFUSAL)
        paths.extend((journal.parent.parent, journal.parent, journal))
    # These folders only lead to the inputs below them, and the service and the seats write unrelated files in them
    # all the time: prove the same real directory at both observations, not the age of its timestamps. The inputs
    # themselves, the refusal journal among them, keep their own age and stability checks.
    ancestors = {1: 'runtime', 7: 'trusted root', 8: 'reader folder'}

    def observe():
        observed = []
        for index, path in enumerate(paths):
            try:
                info = path.lstat()
            except FileNotFoundError:
                observed.append(None)
                continue
            if index in ancestors and not stat.S_ISLNK(info.st_mode):
                if not stat.S_ISDIR(info.st_mode):
                    raise post_index.IndexUnavailable(f'the {ancestors[index]} is not a directory')
                observed.append((info.st_dev, info.st_ino, info.st_mode))
                continue
            stamp = post_index._stamp(info)
            if stat.S_ISLNK(info.st_mode) or not _aged(started, stamp):
                raise post_index.IndexUnavailable('ancillary input is unproved')
            observed.append((stamp, info.st_mode, info.st_size))
        return tuple(observed)

    before = observe()
    if any(item is None for item in before[:3]) or any(item is not None for item in before[5:7]):
        raise post_index.IndexUnavailable('the ordinary store is unproved')
    if reader is not None and before[-1] is not None:
        raise post_index.IndexUnavailable('the thread needs its notice history')
    if tomllib.loads(declaration.read_text()).get('forward', {}):
        raise post_index.IndexUnavailable('declared forwarding needs the full reader')
    for path, observed in zip(paths[3:5], before[3:5]):
        if observed is not None:
            with os.scandir(path) as entries:
                if next(entries, None) is not None:
                    raise post_index.IndexUnavailable('the store has route records')
    return before, observe


class Holder:
    """Own the watch and one disposable SQLite revision. Refresh and query never overlap."""

    def __init__(self, store, db):
        self.store = store
        self.db = db
        self.directory = None
        self.watch = None
        self.stamp = None
        self.pending = None  # no uninterrupted watch from a committed inventory
        self.revision = 0
        self.certified = None
        self.retry_at = 0.0
        self.watch_retry_at = 0.0
        self.watch_failure = None
        with db:
            for statement in post_index.SCHEMA.values():
                db.execute(statement)

    def close(self):
        if self.watch is not None:
            self.watch.close()
        if self.directory is not None:
            os.close(self.directory)
        self.watch = self.directory = self.stamp = self.certified = self.pending = None

    def _path_stamp(self):
        info = self.store.dir.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise post_index.IndexUnavailable('the canonical path is not a directory')
        return post_index._stamp(info)

    def _sample(self):
        path_stamp = self._path_stamp()
        held = post_index._stamp(os.fstat(self.directory))
        if path_stamp != held:
            raise post_index.IndexUnavailable('the canonical directory changed')
        changed = self.watch.names()
        if self.watch.cause is not None:
            self.watch_failure = self.watch.cause
        if self._path_stamp() != path_stamp or post_index._stamp(os.fstat(self.directory)) != path_stamp:
            self.pending = self.certified = None
            raise post_index.IndexUnavailable('the canonical path changed during observation')
        if changed is None or self.stamp != path_stamp and not changed:
            self.pending = None
        elif self.pending is not None:
            self.pending.update(changed)
        if changed != set() or self.stamp != path_stamp:
            self.certified = None
        self.stamp = path_stamp
        return path_stamp, changed

    def _open(self):
        stamp = self._path_stamp()
        if self.watch is not None and self.watch.fd is not None and self.watch.identity == stamp[:2]:
            return
        self.close()
        self.directory = post_dir.open_directory(self.store.dir, create=False)
        identity = post_index._stamp(os.fstat(self.directory))[:2]
        self.watch_retry_at = time.monotonic() + post_index.WATCH_RETRY_SECONDS
        self.watch = post_index.DirectoryChanges(self.directory, identity)
        if self.watch.fd is None:
            self.watch_failure = self.watch.cause
            raise post_index.IndexUnavailable('the store watch is unavailable')

    def _entry(self, name, started):
        info = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
        stamp = post_index._stamp(info)
        if not stat.S_ISREG(info.st_mode) or not _aged(started, stamp):
            raise post_index.IndexUnavailable('an immutable entry is unproved')
        identity = repr((*stamp, info.st_size, info.st_mode))
        path = self.store.dir / name
        text = post_dir._read_nofollow(self.directory, name, path, limit=post.DROP_MAX_BYTES).decode()
        message = post.Message.from_json(text)
        if (message.id + '.json' != name or message.at.utcoffset() is None
                or any(not isinstance(value, str) for value in (message.sender, message.to, message.body, message.kind))
                or any(value is not None and not isinstance(value, str)
                       for value in (message.re, message.subject, message.due, message.speed))):
            raise post_index.IndexUnavailable('an immutable entry has unexpected fields')
        if '@' in message.sender or '@' in message.to:
            fleet_post.address(message.sender, self.store.dir.parent.parent.parent.name)
            fleet_post.address(message.to, self.store.dir.parent.parent.parent.name)
        info = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
        if repr((*post_index._stamp(info), info.st_size, info.st_mode)) != identity:
            raise post_index.IndexUnavailable('an immutable entry changed')
        return message, identity

    def _update(self, names, started, *, inventory):
        for name in names:
            if not name.endswith('.json'):
                continue
            try:
                message, identity = self._entry(name, started)
            except FileNotFoundError:
                if inventory:
                    raise
                self.db.execute('DELETE FROM messages WHERE name = ?', (name,))
                continue
            self.db.execute('INSERT OR REPLACE INTO messages VALUES (?, ?, ?, ?, ?)',
                            (name, identity, message.re, message.to, message.short))

    def refresh(self):
        now = time.monotonic()
        watch_lost = self.watch_failure is not None and (self.watch is None or self.watch.fd is None)
        if now < self.retry_at or (watch_lost and now < self.watch_retry_at):
            return
        try:
            self._open()
            started = time.time_ns()
            stamp, changed = self._sample()
            if changed is None or not _aged(started, stamp) or self.certified is not None:
                return
            revision = self.revision + 1
            with self.db:
                if self.pending is None:
                    self.db.execute('DELETE FROM messages')
                    with os.scandir(self.directory) as entries:
                        self._update((entry.name for entry in entries), started, inventory=True)
                else:
                    self._update(self.pending, started, inventory=False)
                if self._sample() != (stamp, set()):
                    raise post_index.IndexUnavailable('the inventory changed')
                self.db.execute('INSERT OR REPLACE INTO snapshot VALUES (1, ?, ?, ?)',
                                (revision, repr(stamp), started))
            if self._sample() != (stamp, set()):
                raise post_index.IndexUnavailable('the committed inventory changed')
            self.revision, self.certified, self.pending = revision, started, set()
            self.watch_failure = None
        except _UNPROVED:
            self.close()
            self.retry_at = time.monotonic() + REFRESH_SECONDS

    def _message(self, name, identity, started):
        message, observed = self._entry(name, started)
        if observed != identity:
            raise post_index.IndexUnavailable('a candidate no longer matches its index')
        return fleet_post.local_view(self.store.dir.parent.parent, message, imported=None)

    def _thread(self, reader, requested, started):
        root, seen = requested, set()
        while root.re:
            if root.id in seen:
                return None  # canonical reader supplies the ancestry diagnostic
            seen.add(root.id)
            name = root.re + '.json'
            row = self.db.execute('SELECT identity FROM messages WHERE name = ?', (name,)).fetchone()
            if row is None:
                return None
            root = self._message(name, row[0], started)
        rows = self.db.execute(
            'WITH RECURSIVE tree(name) AS (VALUES(?) UNION '
            'SELECT m.name FROM messages m JOIN tree ON m.ref = substr(tree.name, 1, length(tree.name) - 5)) '
            'SELECT m.name, m.identity FROM tree JOIN messages m USING (name)', (root.id + '.json',))
        messages = []
        for name, identity in rows:
            message = self._message(name, identity, started)
            if message.sender == post.SHIP and message.kind == 'report' and message.to == reader:
                return None  # settlement can require a newer notice or evidence outside this thread
            messages.append(message)
            if len(messages) > 1024:
                return None
        result = post_threads.from_messages(self.store, requested, messages, reader, settled={})
        data = asdict(result)
        data['messages'] = [message.to_json() for message in result.messages]
        return json.dumps(data).encode()

    def answer(self, reference, reader, deadline):
        if not _remaining(deadline) or self.certified is None:
            return None
        started = time.time_ns()
        try:
            stamp, changed = self._sample()
            if changed != set() or self.certified is None or started < self.certified or not _aged(started, stamp):
                return None
            self.db.set_progress_handler(lambda: int(not _remaining(deadline)), 200)
            expected = (self.revision, repr(stamp), self.certified)
            try:
                before, observe = _ordinary_inputs(self.store, reader, started)
            except _UNPROVED:
                return None  # ancillary uncertainty does not invalidate the SQLite inventory
            self.db.execute('BEGIN')
            if self.db.execute('SELECT revision, stamp, certified_at FROM snapshot').fetchone() != expected:
                return None
            rows = self.db.execute('SELECT name, identity FROM messages WHERE name = ? UNION '
                                   'SELECT name, identity FROM messages WHERE short = ? LIMIT 2',
                                   (reference + '.json', reference)).fetchall()
            if len(rows) != 1:
                return None  # use the canonical diagnostic
            requested = self._message(*rows[0], started)
            if reference not in (requested.id, requested.short):
                return None
            result = (requested.to_json().encode() if reader is None
                      else self._thread(reader, requested, started))
            try:
                unchanged = before == observe() if result is not None else False
            except _UNPROVED:
                return None
            if (result is not None and len(result) <= PACKET and unchanged
                    and self._sample() == (stamp, set()) and _remaining(deadline)):
                return result
            return None
        except sqlite3.Error:
            return None  # a busy or expired query does not rewrite the generation
        except _UNPROVED:
            self.certified = None
            self.pending = None
            return None
        finally:
            self.db.set_progress_handler(None, 0)
            self.db.rollback()


def _answer_peer(connection, holder):
    try:
        connection.setblocking(False)
        # An accepted peer owns only this small request window.
        if not select.select([connection], [], [], BUDGET_NS / 1e9)[0]:
            return
        packet = connection.recv(REQUEST + 1)
        if not 0 < len(packet) <= REQUEST:
            return
        deadline, reference, reader = json.loads(packet)
        if (type(deadline) is not int or not 0 < deadline - time.monotonic_ns() <= BUDGET_NS
                or not isinstance(reference, str) or reader is not None and not isinstance(reader, str)):
            return
        answer = holder.answer(reference, reader, deadline)
        if answer is not None and _remaining(deadline):
            connection.send(answer)
    except _UNPROVED:
        pass


def hold(store):
    """Run one foreground holder; files in its namespace can be rebuilt from the store."""
    lock_path = store.dir.parent / NAMESPACE / 'holder.lock'
    directory = post_dir.open_directory(lock_path.parent, create=True)
    try:
        os.fchmod(directory, 0o700)
        with os.fdopen(os.open(lock_path.name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                               0o600, dir_fd=directory), 'rb') as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise ShipError(f'the post index lock is not a regular file: {lock_path}')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ShipError('qd post-index is already running for this ship') from None
            _serve(store, directory)
    finally:
        os.close(directory)


def _serve(store, directory):
    # Only this holder owns the namespace. A restart never trusts an old database or watch.
    db_name = 'messages.sqlite3'
    for name in (SOCKET, db_name, *(db_name + suffix for suffix in post_index.SQLITE_SIDECARS)):
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass
    with closing(sqlite3.connect(f'/proc/self/fd/{directory}/{db_name}', timeout=0)) as db:
        holder = Holder(store, db)
        status = file_watch.Publication(store.dir.parent.parent, file_watch.INDEX)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
                listener.bind(_socket_name(directory))
                os.chmod(SOCKET, 0o600, dir_fd=directory)
                listener.listen(1)
                listener.settimeout(REFRESH_SECONDS)
                while True:
                    holder.refresh()
                    issues = (('post index', holder.watch_failure),) if holder.watch_failure else ()
                    status.update(issues)
                    try:
                        peer, _ = listener.accept()
                    except TimeoutError:
                        continue
                    with peer:
                        _answer_peer(peer, holder)
        finally:
            status.clear()
            holder.close()
            try:
                os.unlink(SOCKET, dir_fd=directory)
            except FileNotFoundError:
                pass
