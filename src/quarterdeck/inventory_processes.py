"""Read only the process metadata used by the machine ship inventory."""

from collections.abc import Iterator
from dataclasses import dataclass
import os
from pathlib import Path
import pwd
import re
from typing import BinaryIO

from . import procstat, ship

PROC = Path('/proc')
UNIT = re.compile(r'qd-(service|tmux-server|lifetime)-([A-Za-z0-9_.-]{1,64})-[0-9a-f]{8}\.scope')
PYTHON = re.compile(r'python(?:[0-9]+(?:\.[0-9]+)?)?')
ENV_KEYS = (b'QD_SHIP=', b'QD_SEAT=')
MAX_ARGV = 8192
MAX_ENVIRONMENT = 2 * 1024 * 1024
MAX_MARKER = 4096
UNREADABLE = 'unreadable'
ABSENT = 'absent'


def path_marker(value: str) -> Path | None:
    path = Path(value)
    if path.is_absolute() and path != Path('/') and str(path) == value and '..' not in path.parts and value.isprintable():
        return path
    return None


def seat_name(value: str) -> bool:
    return len(value) <= 255 and ship.valid_name(value) and '@' not in value


def seat_environment(stream: BinaryIO) -> tuple[str, tuple[Path, str] | None]:
    """Project two keys during the read. Values of other keys never enter the marker buffer or the result."""
    markers: dict[bytes, bytes] = {}
    prefix = b''
    key = None
    value = bytearray()
    skip = False
    size = 0
    while chunk := stream.read(8192):
        size += len(chunk)
        if size > MAX_ENVIRONMENT:
            return UNREADABLE, None
        offset = 0
        while offset < len(chunk):
            end = chunk.find(b'\0', offset)
            stop = len(chunk) if end < 0 else end
            if not skip and key is None:
                look = prefix + chunk[offset:min(stop, offset + len(ENV_KEYS[0]) - len(prefix))]
                key = next((wanted for wanted in ENV_KEYS if look.startswith(wanted)), None)
                if key is not None:
                    offset += len(key) - len(prefix)
                else:
                    skip = not any(wanted.startswith(look) for wanted in ENV_KEYS)
                    prefix = b'' if skip else look
            if key is not None:
                if len(value) + stop - offset > MAX_MARKER:
                    return UNREADABLE, None
                value.extend(chunk[offset:stop])
            if end >= 0:
                if key is not None:
                    if key in markers:
                        return UNREADABLE, None
                    markers[key] = bytes(value)
                prefix, key, skip = b'', None, False
                value.clear()
            offset = stop + 1
    if key is not None or prefix or skip:
        return UNREADABLE, None
    if any(key not in markers for key in ENV_KEYS):
        return ABSENT, None
    folder = path_marker(os.fsdecode(markers[ENV_KEYS[0]]))
    name = os.fsdecode(markers[ENV_KEYS[1]])
    if folder is None or not seat_name(name):
        return 'invalid', None
    return 'present', (folder, name)


def _word(stream: BinaryIO, limit: int) -> bytes:
    result = bytearray()
    while len(result) <= limit:
        char = stream.read(1)
        if char == b'\0':
            return bytes(result)
        if not char:
            break
        result.extend(char)
    raise ValueError('incomplete command')


def _literal(stream: BinaryIO, word: bytes) -> bool:
    return all(stream.read(1) == bytes((char,)) for char in word + b'\0')


def command(stream: BinaryIO) -> tuple[str, Path] | None:
    """Read only as far as the exact service or timer grammar can match."""
    try:
        if not PYTHON.fullmatch(Path(os.fsdecode(_word(stream, MAX_ARGV))).name):
            return None
        script = _word(stream, MAX_ARGV)
        if script == b'-I':
            from .disposable_lease import TIMER_COMMAND

            if (_literal(stream, b'-c') and _literal(stream, TIMER_COMMAND.encode())
                    and path_marker(os.fsdecode(_word(stream, MAX_MARKER)))):
                root = path_marker(os.fsdecode(_word(stream, MAX_MARKER)))
                return ('lifetime', root) if root is not None and not stream.read(1) else None
            return None
        if script == b'-m':
            if not _literal(stream, b'quarterdeck'):
                return None
        else:
            entry = Path(os.fsdecode(script))
            if not entry.is_absolute() or entry.name != 'qd':
                return None
        if _literal(stream, b'--ship'):
            folder = path_marker(os.fsdecode(_word(stream, MAX_MARKER)))
            if folder is not None and _literal(stream, b'service') and not stream.read(1):
                return 'service', folder
    except ValueError:
        pass
    return None


@dataclass(frozen=True)
class Process:
    pid: int
    start: int
    parent: int
    group: int
    session: int
    unit: str | None = None
    seat: tuple[Path, str] | None = None
    environment: str = ABSENT
    command: tuple[str, Path] | None = None
    cwd: tuple[Path, tuple[int, int]] | None = None
    listeners: frozenset[int] = frozenset()

    def details(self) -> dict:
        result = dict(pid=self.pid, start_ticks=self.start)
        if self.unit is not None:
            result['unit'] = self.unit
        return result


def old_helm(uid: int) -> Path:
    return Path(pwd.getpwuid(uid).pw_dir) / 'data' / 'helm'


def _identity(directory: Path, uid: int) -> tuple[int, int, int, int] | None:
    if directory.stat().st_uid != uid:
        return None
    with (directory / 'status').open('rb') as stream:
        for line in stream:
            if line.startswith(b'Uid:'):
                if line.split()[1:] != [str(uid).encode()] * 4:
                    return None
                break
        else:
            return None
    fields = (directory / 'stat').read_bytes().rsplit(b')', 1)[1].split()
    if fields[0].decode('ascii') in procstat.EXITED:
        return None
    return tuple(int(fields[index]) for index in (19, 1, 2, 3))


def matches(proc: Path, uid: int, item: Process, *, parent: bool = False) -> bool:
    try:
        current = _identity(proc / str(item.pid), uid)
        return current is not None and current[0] == item.start and (not parent or current[1] == item.parent)
    except (OSError, ValueError, IndexError):
        return False


def _unit(directory: Path, uid: int) -> str | None:
    try:
        for row in (directory / 'cgroup').read_text().splitlines():
            location = Path(row.split(':', 2)[-1])
            if not location.is_absolute() or '..' in location.parts or f'user-{uid}.slice' not in location.parts:
                continue
            for name in location.parts:
                if UNIT.fullmatch(name):
                    return name
    except OSError:
        pass
    return None


def _fds(directory: Path) -> frozenset[int]:
    found = set()
    try:
        for fd in (directory / 'fd').iterdir():
            try:
                target = fd.readlink()
            except OSError:
                continue
            if match := re.fullmatch(r'socket:\[([0-9]+)\]', str(target)):
                found.add(int(match[1]))
    except OSError:
        pass
    return frozenset(found)


def _process(directory: Path, uid: int, excluded: Path) -> Process | None:
    before = _identity(directory, uid)
    if before is None:
        return None
    try:
        executable = (directory / 'exe').readlink().name.removesuffix(' (deleted)')
    except OSError:
        executable = ''
    unit = _unit(directory, uid)
    try:
        with (directory / 'environ').open('rb') as stream:
            environment, seat = seat_environment(stream)
    except OSError:
        environment, seat = UNREADABLE, None
    if seat is not None and seat[0].is_relative_to(excluded):
        return None
    invocation = None
    cwd = None
    if PYTHON.fullmatch(executable):
        try:
            with (directory / 'cmdline').open('rb') as stream:
                invocation = command(stream)
        except OSError:
            pass
        if invocation is not None and invocation[1].is_relative_to(excluded):
            return None
        if invocation is not None:
            try:
                link = directory / 'cwd'
                raw_cwd = str(link.readlink()).removesuffix(' (deleted)')
                location = Path('/') if raw_cwd == '/' else path_marker(raw_cwd)
                if location is not None and not location.is_relative_to(excluded):
                    info = link.stat()
                    cwd = location, (info.st_dev, info.st_ino)
            except OSError:
                pass
    listeners = _fds(directory) if executable == 'tmux' else frozenset()
    after = _identity(directory, uid)
    if after != before:
        return None
    return Process(int(directory.name), *after, unit, seat, environment, invocation, cwd, listeners)


def processes(proc: Path, uid: int, excluded: Path) -> Iterator[Process]:
    for directory in proc.iterdir():
        if directory.name.isascii() and directory.name.isdecimal():
            try:
                item = _process(directory, uid, excluded)
            except (OSError, ValueError, IndexError):
                continue
            if item is not None:
                yield item


def listeners(proc: Path, wanted: set[int]) -> dict[Path, int]:
    """Named listening UNIX stream sockets, where the kernel gives that name to exactly one listener."""
    paths: dict[Path, set[int]] = {}
    with (proc / 'net/unix').open('rb') as stream:
        next(stream, None)
        for line in stream:
            fields = line.rstrip(b'\n').split(None, 7)
            if len(fields) != 8 or fields[3:6] != [b'00010000', b'0001', b'01']:
                continue
            if fields[6].isdigit() and (inode := int(fields[6])) in wanted:
                if path := path_marker(os.fsdecode(fields[7])):
                    paths.setdefault(path, set()).add(inode)
    return {path: next(iter(inodes)) for path, inodes in paths.items() if len(inodes) == 1}
