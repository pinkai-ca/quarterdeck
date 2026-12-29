"""The test parent's half of an installed drill's birth channel: a fresh container for that one command, registered on
the run's anchor and marked as an installed drill's, and the Unix socket pair whose child end the drill inherits.

Each birth the drill reports (drill.BirthReport) is checked and published to the run's record of the container
(servers.publish) before it is confirmed; anything else is answered with the reason and kept as a failure for the test
to raise. In CI the trusted support copy and the evidence recorder's explicit run pair are used, never the target's
registry environment. Without a run registry (a plain pytest, a nested child) nothing is registered, no channel is
passed, and the container is torn down locally as before.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time

CHANNEL_VARIABLE = 'QD_DRILL_BIRTH_CHANNEL'  # drill.BIRTH_CHANNEL_VARIABLE, named here apart from the wheel
PACKET_BYTES = 64 * 1024
REPLY_BYTES = 200
PACKET_SECONDS = 30.0  # from a packet's first byte to its end of line, monotonic and total
REPLY_SECONDS = 10.0  # to send one answer, every partial send included
LIFETIME_SECONDS = 900.0  # the channel's whole life from the spawn, unless the caller bounds it otherwise


class Registration:
    """Where a container is registered and its births published: the ordinary run's own registry, or CI's."""

    def __init__(self, request=None):
        plugin = request.config.pluginmanager.get_plugin('qd-testrun-evidence-recorder') if request else None
        ci = getattr(plugin, 'ci_sessions', None)
        if ci is not None:
            from _qd_testrun_ci_support import servers, sessions
            self.context = dict(ci.context)
        else:
            from . import servers, sessions
            registry = os.environ.get(sessions.RECORD_ENV)
            self.context = dict(registry=registry, run=os.environ.get('TESTRUNS_RUN', '')) if registry else None
        self.sessions, self.servers = sessions, servers

    def register(self, parent: Path, folder: Path, descriptor: int) -> str | None:
        if self.context is None:
            return None
        return self.sessions.register(parent, folder, descriptor, installed_drill=True, **self.context)

    def publish(self, packet, creator, name):
        return self.servers.publish(packet, creator, name=name, **self.context)


class Channel:
    """One installed drill's birth channel, from before its spawn to after its exit."""

    def __init__(self, registration: Registration, name: str, *, lifetime: float = LIFETIME_SECONDS):
        self.registration, self.name, self.lifetime = registration, name, lifetime
        self.deadline = None
        self.parent, self.child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.parent.set_inheritable(False)
        self.child.set_inheritable(True)
        self.child_open = True
        self.creator = None
        self.births, self.errors = [], []
        self.thread = None

    def environment(self) -> dict:
        return {CHANNEL_VARIABLE: str(self.child.fileno())}

    def pass_fds(self) -> tuple:
        return (self.child.fileno(),)

    def started(self, process) -> None:
        """After the spawn: the child end is the drill's alone, and births are answered only for that process."""
        from . import procs
        self.child.close()
        self.child_open = False
        self.creator = (process.pid, procs.start_time(process.pid))
        self.deadline = time.monotonic() + self.lifetime
        self.thread = threading.Thread(target=self.serve, name=f'drill-births-{process.pid}', daemon=True)
        self.thread.start()

    def serve(self) -> None:
        """Read packets until the drill's end closes the channel. Each wait takes only what is left of the channel's
        total deadline, and once a packet has begun, of that packet's own: a stalled or partial packet ends the
        channel at its deadline and is kept as a failure, never answered."""
        buffer = b''
        packet_deadline = None
        while True:
            limit = self.deadline if packet_deadline is None else min(self.deadline, packet_deadline)
            left = limit - time.monotonic()
            if left <= 0:
                self.errors.append('birth channel deadline passed' + (' inside a packet' if buffer else ''))
                return
            try:
                self.parent.settimeout(left)
                chunk = self.parent.recv(PACKET_BYTES)
            except TimeoutError:
                self.errors.append('birth channel deadline passed' + (' inside a packet' if buffer else ''))
                return
            except OSError as error:
                self.errors.append(f'birth channel read failed ({type(error).__name__})')
                return
            if not chunk:
                if buffer:
                    self.errors.append('birth channel closed inside a packet')
                return
            if not buffer:
                packet_deadline = time.monotonic() + PACKET_SECONDS
            buffer += chunk
            if len(buffer) > PACKET_BYTES:
                self.errors.append('birth packet over its bound; channel closed')
                return
            while b'\n' in buffer:
                line, _, buffer = buffer.partition(b'\n')
                self.answer(line)
                packet_deadline = time.monotonic() + PACKET_SECONDS if buffer else None

    def answer(self, line: bytes) -> None:
        try:
            packet = json.loads(line)
            if self.creator is None or self.creator[1] is None:
                raise ValueError('the drill process identity was not read')
            self.births.append(self.registration.publish(packet, self.creator, self.name))
        except Exception as error:  # every failure is answered and kept; nothing is confirmed
            reason = f'{type(error).__name__}: {error}'
            self.errors.append(reason)
            reply = ('refused: ' + reason)[:REPLY_BYTES].replace('\n', ' ') + '\n'
        else:
            reply = 'confirmed\n'
        data = memoryview(reply.encode())
        deadline = time.monotonic() + REPLY_SECONDS
        try:
            while data:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError('birth answer deadline passed')
                self.parent.settimeout(left)
                data = data[self.parent.send(data):]
        except OSError as error:
            self.errors.append(f'birth answer not sent ({type(error).__name__})')

    def close(self, seconds: float = 10) -> None:
        if self.child_open:
            self.child.close()
            self.child_open = False
        try:
            self.parent.shutdown(socket.SHUT_RDWR)  # wakes a reader still waiting, at once
        except OSError:
            pass
        if self.thread is not None:
            self.thread.join(seconds)
            if self.thread.is_alive():
                self.errors.append('birth channel reader did not end')
        self.parent.close()


@contextmanager
def container(parent: Path, request=None, prefix: str = 'qd-drill-'):
    """A fresh container on ``parent`` for one installed drill, registered and marked where a run registry applies,
    with its channel (None without one). On exit the marker goes only when nothing else remains, and the container
    only by its identity; anything left fails the caller with the names left, never a recursive removal."""
    folder = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    registration = Registration(request)
    token = channel = None
    failure = None
    try:
        token = registration.register(parent, folder, descriptor)
        channel = Channel(registration, folder.name) if token is not None else None
        yield folder, channel
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            if channel is not None:
                channel.close()
            actual, original = folder.lstat(), os.fstat(descriptor)
            if (actual.st_dev, actual.st_ino) != (original.st_dev, original.st_ino):
                raise OSError('installed drill container identity changed')
            native = folder / f'tmux-{os.getuid()}'
            try:
                native.rmdir()  # only an empty native namespace
            except FileNotFoundError:
                pass
            if token is not None:
                registration.sessions.unmark_empty(descriptor, token)
            folder.rmdir()
        except OSError as error:
            detail = f'installed drill container retained: {folder}: {error}; entries {sorted(os.listdir(descriptor))}'
            if failure is not None:
                failure.add_note(detail)
            else:
                raise AssertionError(detail) from None
        finally:
            os.close(descriptor)
