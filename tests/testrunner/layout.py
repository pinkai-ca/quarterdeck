"""The fixed layout under ``<project>/.testruns/``, its authority, atomic control state and four run slots.

Authority over the folder comes from derivation, never from what the folder says about itself: the project
is the parent of the target's Git common directory, the root is ``<project>/.testruns``, and every component
is checked by ``lstat`` (a real directory, not a link, ours, on the project's device, private) and opened
without following links. Identities recorded in control state are consistency checks on top of that.
"""
from __future__ import annotations

import errno
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time

from . import FORMAT, procs

ROOT_NAME = '.testruns'
SOCKETS = 's'      # the fixed short anchor for native test sockets, shared with tests/conftest.py
RUN_SOCKETS = 'r'  # tool-run containers do not appear among direct pytest's shared socket containers
PLAIN_TEMP = 't'   # TMPDIR of a plain pytest run (tests/conftest.py)
RUNS = 'runs'      # scratch, always removed
RESULTS = 'results'  # retained evidence: result.json, report.md, failures/
RETIREMENTS = 'retirements'  # explicit retirement command results; the original test evidence stays byte-identical
CHANGES = 'changes'  # durable control state: registrations and clean journals
KEEPS = 'keeps'      # durable control state: explicit keep notes
SLOT = 'slot.lock'  # first slot retains the original name for older tool copies
SLOT_COUNT = 4
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class Refused(Exception):
    """A refusal: the reason and, where one exists, what would lift it. Exit 2, nothing removed."""


class LandingRefused(Refused):
    """A landing-window refusal. It aborts the command. A helper that records ordinary failures as held must let it out,
    so recovery does not record it as one run left alone and ownership evidence stays for a retry."""


def identity(info: os.stat_result) -> list:
    return [info.st_dev, info.st_ino, info.st_uid]


# -- birth identities: device, inode and uid, and the inode's birth time ------------------------------------------
# A filesystem may give a freed inode number to the next file made, so device, inode and uid alone cannot tell a file
# from its replacement. The birth time is set once, when the inode is made, and no later change of mode, owner, times or
# entries moves it, so a replacement cannot keep it. Read by the kernel's statx on an open descriptor; where the kernel,
# the C library or the filesystem gives none, there is no birth identity, which proves nothing.

_STATX_INO, _STATX_BTIME, _AT_EMPTY_PATH = 0x100, 0x800, 0x1000
_statx = None


def birth_time(descriptor: int, ino: int) -> list | None:
    """The birth time of the open file ``descriptor``, [seconds, nanoseconds], or None where none is given or the answer
    is not for inode ``ino``."""
    global _statx
    import ctypes
    import struct
    if _statx is None:
        try:
            call = ctypes.CDLL(None, use_errno=True).statx
        except (OSError, AttributeError):
            return None
        call.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p)
        call.restype = ctypes.c_int
        _statx = call
    buffer = ctypes.create_string_buffer(256)  # struct statx: mask at 0, ino at 32, btime (s64, u32) at 80
    if _statx(descriptor, b'', _AT_EMPTY_PATH, _STATX_INO | _STATX_BTIME, buffer) != 0:
        return None
    mask, = struct.unpack_from('=I', buffer, 0)
    found, = struct.unpack_from('=Q', buffer, 32)
    seconds, nanoseconds = struct.unpack_from('=qI', buffer, 80)
    if mask & (_STATX_INO | _STATX_BTIME) != _STATX_INO | _STATX_BTIME or found != ino:
        return None
    return [seconds, nanoseconds]


def born(descriptor: int) -> list | None:
    """The birth identity of the open file ``descriptor``: [device, inode, uid, birth seconds, birth nanoseconds], or
    None where its birth time cannot be read."""
    info = os.fstat(descriptor)
    when = birth_time(descriptor, info.st_ino)
    return None if when is None else [*identity(info), *when]


def matches(recorded, descriptor: int) -> bool:
    """Whether the open file ``descriptor`` is the recorded one: by its birth identity where five values are recorded,
    and by device, inode and uid alone where an older record holds three. Anything else matches nothing."""
    if isinstance(recorded, (list, tuple)) and len(recorded) == 5:
        return born(descriptor) == list(recorded)
    if isinstance(recorded, (list, tuple)) and len(recorded) == 3:
        return identity(os.fstat(descriptor)) == list(recorded)
    return False


def private_directory(info: os.stat_result, where, device=None) -> None:
    if not stat.S_ISDIR(info.st_mode):
        raise Refused(f'{where} is not a directory (a link or a file stands there); nothing touched')
    if info.st_uid != os.getuid():
        raise Refused(f'{where} belongs to uid {info.st_uid}, not this user; nothing touched')
    if device is not None and info.st_dev != device:
        raise Refused(f'{where} is on another filesystem than the project; nothing touched')
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise Refused(f'{where} is writable by others; nothing touched')


def open_child(parent_fd: int, name: str, where, *, create: bool, device: int, mode: int = 0o700) -> int:
    """Open (or make) one directory below an already verified one, never following a link."""
    if create:
        try:
            os.mkdir(name, mode, dir_fd=parent_fd)
        except FileExistsError:
            pass
    try:
        fd = os.open(name, DIRECTORY, dir_fd=parent_fd)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Refused(f'{where} is a link or not a directory; nothing touched') from None
        raise
    try:
        info = os.fstat(fd)
        private_directory(info, where, device)
        if identity(os.stat(name, dir_fd=parent_fd, follow_symlinks=False)) != identity(info):
            raise Refused(f'{where} was replaced while being opened; nothing touched')
    except BaseException:
        os.close(fd)
        raise
    return fd


class Root:
    """``<project>/.testruns``: opened once per command and held by descriptor."""

    def __init__(self, project: Path, *, create: bool = True):
        self.project = project
        self.path = project / ROOT_NAME
        project_fd = os.open(project, DIRECTORY)
        try:
            pinfo = os.fstat(project_fd)
            if pinfo.st_uid != os.getuid() or identity(os.lstat(project)) != identity(pinfo):
                raise Refused(f'project {project} is not this user\'s plain directory')
            self.device = pinfo.st_dev
            existed = True
            try:
                os.stat(ROOT_NAME, dir_fd=project_fd, follow_symlinks=False)
            except FileNotFoundError:
                if not create:
                    raise Refused(f'{self.path} does not exist; nothing to do') from None
                existed = False
            self.fd = open_child(project_fd, ROOT_NAME, self.path, create=create, device=self.device)
        finally:
            os.close(project_fd)
        if not existed:
            # The folder ignores itself, so it never shows as untracked even before a checkout's own
            # .gitignore names it; .gitignore names it too.
            try:
                initial_ignore(self.fd, self.path)
            except BaseException:
                os.close(self.fd)
                raise
        ignored = subprocess.run(['git', '-C', str(project), 'check-ignore', '-q', '--', f'{ROOT_NAME}/{SOCKETS}'],
                                 capture_output=True, env=git_environment())
        if ignored.returncode != 0:
            raise Refused(f'{self.path} is not ignored by the project repository; add {ROOT_NAME}/ to .gitignore')

    def child(self, *names: str, create: bool = True) -> int:
        """A verified descriptor for a directory under the root; the caller closes it."""
        fd = os.dup(self.fd)
        where = self.path
        try:
            for name in names:
                if not name or '/' in name or name in ('.', '..'):
                    raise Refused(f'unsafe layout name {name!r}')
                where = where / name
                child = open_child(fd, name, where, create=create, device=self.device)
                os.close(fd)
                fd = child
        except BaseException:
            os.close(fd)
            raise
        return fd

    def close(self) -> None:
        os.close(self.fd)


def initial_ignore(dir_fd: int, where: Path) -> None:
    """Coordinate initial writers on Linux's already verified root directory descriptor.

    Directory flock is Linux-specific, as is the test tool's /proc process evidence. The brief lock keeps
    an equal peer's exclusive write is complete before it is read; no control file is introduced.
    """
    name, data = '.gitignore', b'*\n'
    fcntl.flock(dir_fd, fcntl.LOCK_EX)
    try:
        try:
            write_new(dir_fd, name, data)
        except FileExistsError:
            try:
                peer = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                               dir_fd=dir_fd)
                try:
                    info = os.fstat(peer)
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                        raise Refused(f'{where / name} is not this user\'s regular file; nothing touched')
                    raw = os.read(peer, len(data) + 1)
                    current = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                    if identity(current) != identity(info) or raw != data or info.st_size != len(data):
                        raise Refused(f'{where / name} is not the intended initial ignore file; nothing touched')
                finally:
                    os.close(peer)
            except OSError:
                raise Refused(f'{where / name} could not be verified; nothing touched') from None
    finally:
        fcntl.flock(dir_fd, fcntl.LOCK_UN)


def git_environment() -> dict:
    """The caller's environment for the tool's own git commands, minus what would redirect the repository."""
    return {key: value for key, value in os.environ.items()
            if key not in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR',
                           'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_NAMESPACE')}


def write_new(dir_fd: int, name: str, data: bytes) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dir_fd)
    try:
        remaining = memoryview(data)
        while remaining:
            remaining = remaining[os.write(fd, remaining):]
    finally:
        os.close(fd)


TEMPORARY_BYTES = 4
_TEMPORARY = re.compile(r'\.([^/]+)\.[1-9][0-9]*\.[0-9a-f]{%d}\.tmp' % (2 * TEMPORARY_BYTES))


def is_temporary(name: str, *, suffix: str) -> bool:
    """Match an atomic writer's sibling of a file with the given suffix."""
    match = _TEMPORARY.fullmatch(name)
    return match is not None and len(match[1]) > len(suffix) and match[1].endswith(suffix)


def write_atomic(dir_fd: int, name: str, data: bytes) -> None:
    """Write beside, close, then rename over: readers see one whole file; no storage sync."""
    temporary = f'.{name}.{os.getpid()}.{secrets.token_hex(TEMPORARY_BYTES)}.tmp'
    write_new(dir_fd, temporary, data)
    try:
        os.replace(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        os.unlink(temporary, dir_fd=dir_fd)
        raise


def write_json(dir_fd: int, name: str, data: dict) -> None:
    write_atomic(dir_fd, name, (json.dumps({'format': FORMAT, **data}, indent=2, sort_keys=True) + '\n').encode())


def read_json(dir_fd: int, name: str, where, *, limit=None) -> dict | None:
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
        if limit is not None:
            flags |= os.O_NONBLOCK
        fd = os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise Refused(f'{where} is a link; nothing touched') from None
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise Refused(f'{where} is not this user\'s regular file; nothing touched')
        with os.fdopen(os.dup(fd), 'rb') as handle:
            raw = handle.read() if limit is None else handle.read(limit + 1)
            if limit is not None and len(raw) > limit:
                raise Refused(f'{where} exceeds the reservation check bound')
    finally:
        os.close(fd)
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused(f'{where} is not readable control state (malformed JSON); nothing touched') from None
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise Refused(f'{where} has format {data.get("format") if isinstance(data, dict) else "?"}; '
                      f'this tool reads format {FORMAT} only; nothing touched')
    return data


def change_file(change: str) -> str:
    """A branch name as a file name: refused unless it is plain, '/' written as '+'."""
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,120}', change) or '..' in change or change.endswith('/'):
        raise Refused(f'change name {change!r} is not a plain branch name')
    return change.replace('/', '+')


def new_run_id() -> str:
    return time.strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(2)


def reserve_run_id(root: Root) -> str:
    """Reserve a fresh result directory exclusively; a random candidate is never ownership."""
    parent = root.child(RESULTS)
    try:
        while True:
            run = new_run_id()
            try:
                os.mkdir(run, mode=0o700, dir_fd=parent)
            except FileExistsError:
                continue
            return run
    finally:
        os.close(parent)


def run_name(run: str) -> str:
    if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{4}', run):
        raise Refused(f'{run!r} is not a run id (yyyymmdd-hhmmss-xxxx)')
    return run


class Slot:
    """One or more of four eight-worker slots, acquired without holding a partial set while waiting."""

    def __init__(self, root: Root):
        self.root, self.fds, self.selected, self.held = root, [], None, []
        try:
            for index in range(SLOT_COUNT):
                name = SLOT if index == 0 else f'slot-{index + 1}.lock'
                fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=root.fd)
                self.fds.append(fd)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    raise Refused(f'{root.path / name} is not this user\'s regular file; nothing touched')
            self.fd = self.fds[0]
        except BaseException:
            self.release()
            raise

    def holder(self) -> str:
        holders = []
        for index, fd in enumerate(self.fds):
            try:
                data = json.loads(os.pread(fd, 4096, 0) or b'{}')
                note = ', '.join(f'{key} {data[key]}' for key in ('verb', 'run', 'change', 'seat', 'pid', 'since') if key in data)
            except (ValueError, TypeError):
                note = 'unreadable holder note'
            holders.append(f'slot {index + 1}: {note or "unknown holder"}')
        return '; '.join(holders)

    def try_all(self, admit) -> bool:
        """One provisional attempt. No notes or partial claims survive a fallback."""
        acquired = []
        try:
            for fd in self.fds:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
                acquired.append(fd)
            if not admit():
                return False
            self.selected, self.fd = 0, acquired[0]
            self.held = acquired
            return True
        finally:
            if self.held is not acquired:
                for fd in acquired:
                    fcntl.flock(fd, fcntl.LOCK_UN)

    def narrow(self, note):
        """After setup retain the first lock continuously. Never clear a released peer's note."""
        while len(self.held) > 1:
            fd = self.held[-1]
            os.ftruncate(fd, 0)
            self.held.pop()
            fcntl.flock(fd, fcntl.LOCK_UN)
        self.describe(note)

    def acquire(self, note: dict, wait: float = 0.0, *, count: int = 1, deadline=None) -> None:
        if type(count) is not int or not 1 <= count <= SLOT_COUNT:
            raise Refused(f'a run needs 1 to {SLOT_COUNT} test slots')
        bounded = deadline is not None
        if deadline is None:
            deadline = time.monotonic() + max(wait, 0.0)
        first = True
        while first or not bounded or time.monotonic() < deadline:
            first = False
            acquired = []
            try:
                for index, fd in enumerate(self.fds):
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    acquired.append((index, fd))
                    if len(acquired) == count:
                        self.selected, self.fd = acquired[0]
                        self.held = [entry[1] for entry in acquired]
                        self.describe(note)
                        return
            finally:
                if len(acquired) < count:
                    # An unsuccessful attempt holds nothing while it waits for the complete set.
                    for index, fd in acquired:
                        fcntl.flock(fd, fcntl.LOCK_UN)
            remaining = deadline - time.monotonic()
            if not remaining > 0:
                break
            time.sleep(min(0.5, remaining) if bounded else 0.5)
        reason = (f'all {SLOT_COUNT} test slots are busy' if count == 1 else
                  f'{count} free test slots are needed together')
        raise Refused(f'{reason}: {self.holder()}; '
                      f'{"waited " + str(int(wait)) + " s; " if wait else ""}'
                      'try again when one ends, or pass --wait SECONDS')

    def describe(self, note: dict) -> None:
        """Publish the current run identity in every slot this caller already holds."""
        if note.get('verb') == 'run' and note.get('run'):
            note = {**note, 'owner': _slot_owner(os.getpid())}
        for index, fd in enumerate(self.fds):
            if fd in self.held:
                os.ftruncate(fd, 0)
                os.pwrite(fd, json.dumps({**note, 'slot': index + 1, 'slots': len(self.held),
                                         'pid': os.getpid(),
                                         'since': time.strftime('%Y-%m-%dT%H:%M:%S%z')}).encode(), 0)

    def release(self) -> None:
        try:
            for fd in self.held:
                os.ftruncate(fd, 0)
        finally:
            for fd in self.fds:
                os.close(fd)
            self.fds, self.selected, self.held = [], None, []


def _proc_locks() -> str:
    """/proc/locks, read whole. Raises OSError.

    The kernel hands it out a page per read() whatever the size asked (measured: 4,068 bytes of 5,136 in the first),
    walking its lock list again from a saved position at each read, so a lock released elsewhere between two reads
    can move a held lock's line past the walk. No single read can prevent that; run_holds_slot treats an absent line
    as no answer, and reads the noted owner's descriptors instead."""
    fd = os.open('/proc/locks', os.O_RDONLY | os.O_CLOEXEC)
    try:
        parts = []
        while chunk := os.read(fd, 1 << 16):
            parts.append(chunk)
    finally:
        os.close(fd)
    return b''.join(parts).decode('ascii', 'replace')


def _flock_file(fields: list[str]) -> tuple[int, int] | None:
    """The device and inode of a held exclusive flock, as shown by procfs."""
    if len(fields) >= 6 and fields[1:4] == ['FLOCK', 'ADVISORY', 'WRITE']:
        try:
            major, minor, inode = fields[5].split(':')
            return os.makedev(int(major, 16), int(minor, 16)), int(inode)
        except (ValueError, OverflowError):
            pass
    return None


def _flock_files() -> set[tuple[int, int]]:
    """Only a line /proc/locks shows proves anything. Raises OSError."""
    return {key for line in _proc_locks().splitlines() if (key := _flock_file(line.split())) is not None}


def _pid_namespace() -> list[int] | None:
    if os.readlink('/proc/self') != str(os.getpid()):
        return None  # the proc mount interprets PID names in a different namespace
    namespace = os.stat('/proc/self/ns/pid')
    return [namespace.st_dev, namespace.st_ino]


def _slot_owner(pid: int) -> dict | None:
    """This live owner in the caller's PID namespace, or no usable process identity."""
    try:
        namespace = os.stat(f'/proc/{pid}/ns/pid')
        if (pidns := _pid_namespace()) != [namespace.st_dev, namespace.st_ino]:
            return None
        fields = procs.stat_fields(pid)
        if fields and len(fields) > 19 and fields[0] not in procs.EXITED:
            return {'boot': procs.boot_id(), 'start': fields[19], 'pidns': pidns}
    except OSError:
        pass
    return None


def _descriptor_flock(process_fd: int, key: tuple[int, int]) -> bool | None:
    """Read flocks on the exact file from one process's pinned proc entry."""
    directory = os.open('fdinfo', DIRECTORY, dir_fd=process_fd)
    try:
        for name in os.listdir(directory):
            try:
                opened = os.stat(f'fd/{name}', dir_fd=process_fd)
                if (opened.st_dev, opened.st_ino) != key:
                    continue
                fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC, dir_fd=directory)
            except FileNotFoundError:
                continue  # a descriptor closed; a continuously held flock fd stays listed
            with os.fdopen(fd) as info:
                for line in info:
                    fields = line.split()
                    if fields[:1] == ['lock:'] and fields[2:3] == ['FLOCK']:
                        # Some filesystems report different device numbers through stat and procfs.
                        return True if _flock_file(fields[1:]) == key else None
    finally:
        os.close(directory)
    return False


def _owner_flock(note: dict, key: tuple[int, int]) -> bool | None:
    """Read fdinfo on a pinned proc entry. None means the note's owner could not be verified."""
    pid = note.get('pid')
    if type(pid) is not int or pid <= 0:
        return None
    process = f'/proc/{pid}'
    try:
        owner_fd = os.open(process, DIRECTORY)
        try:
            before = _slot_owner(pid)
            held = _descriptor_flock(owner_fd, key)
            if held is not False:
                return held
            # Only the original live controller can establish absence. Slot descriptors are CLOEXEC;
            # the tool passes only the scratch lock to its children. An exited controller may still
            # have a pre-exec child, and an old note cannot distinguish its writer from PID reuse.
            if (before is not None and note.get('owner') == before == _slot_owner(pid)
                    and identity(os.stat(process)) == identity(os.fstat(owner_fd))):
                return False
        finally:
            os.close(owner_fd)
    except (OSError, UnicodeError):
        pass
    return None


_PF_EXITING = 0x00000004  # Linux task flag, exposed as field 9 of /proc/<pid>/stat


def _process_lifetime(pid: int) -> tuple[str, int, int] | None:
    """State, start tick and flags. Return absence only when the process entry is gone."""
    fields = procs.stat_fields(pid)
    if fields is None:
        try:
            os.stat(f'/proc/{pid}')
        except (FileNotFoundError, ProcessLookupError):
            return None
        raise OSError('process lifetime unreadable')
    return fields[0], int(fields[19]), int(fields[6])


def _inherited_flock(note: dict, key: tuple[int, int]) -> bool | None:
    """After a proved controller exit, check for the slot descriptor in any possible inheritor."""
    pid, owner = note.get('pid'), note.get('owner')
    if type(pid) is not int or pid <= 0 or not isinstance(owner, dict):
        return None
    try:
        namespace = _pid_namespace()
        if namespace is None or owner.get('pidns') != namespace or owner.get('boot') != procs.boot_id():
            return None
        start = int(owner['start'])
        if start < 0:
            return None
        original = _process_lifetime(pid)
        if original and original[1] == start and original[0] not in procs.EXITED:
            return None
        # Slot fds are close-on-exec and aren't passed to subprocesses. The controller is gone, so
        # the only possible inheritors are its own-user children between fork and exec, which cannot
        # create more inheritors. Earlier processes cannot have inherited this file description.
        exiting = {}
        for candidate in procs._ours():
            lifetime = _process_lifetime(candidate)
            if not lifetime or lifetime[0] in procs.EXITED or lifetime[1] < start:
                continue
            _, birth, flags = lifetime
            if flags & _PF_EXITING:
                exiting[candidate] = birth
                continue
            try:
                process_fd = os.open(f'/proc/{candidate}', DIRECTORY)
                try:
                    held = _descriptor_flock(process_fd, key)
                finally:
                    os.close(process_fd)
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                held = None
            # Exit may begin during the descriptor read. The descriptor view can become unreadable
            # or empty while the kernel is still releasing the flock.
            again = _process_lifetime(candidate)
            if again and again[1] == birth and again[0] not in procs.EXITED:
                if again[2] & _PF_EXITING:
                    exiting[candidate] = birth
                    continue
                if held is None:
                    return None
            if held is True:
                return True

        deadline = time.monotonic() + 5
        while exiting:
            if time.monotonic() >= deadline:
                return None
            for candidate, birth in list(exiting.items()):
                again = _process_lifetime(candidate)
                if not again or again[1] != birth or again[0] in procs.EXITED:
                    del exiting[candidate]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if exiting:
                time.sleep(min(0.05, remaining))
        # The first table read preceded the descriptor scan and any waits for exit.
        return key in _flock_files()
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, IndexError):
        return None


def run_holds_slot(root: Root, run: str) -> bool:
    """An older tool may not hold the new result-directory guard yet.

    Only read a matching slot note, the global flock table and process descriptors. When those cannot
    establish whether its flock is held, hold cleanup and leave admission free to reuse the slot."""
    for index in range(SLOT_COUNT):
        name = SLOT if index == 0 else f'slot-{index + 1}.lock'
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root.fd)
        except FileNotFoundError:
            continue
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise Refused(f'{root.path / name}: not this user\'s regular slot file')
            raw = os.pread(fd, 4096, 0)
            try:
                data = json.loads(raw)
            except ValueError:
                continue  # empty (a free slot, or one being described) or partly written: names no run
            if not (isinstance(data, dict) and data.get('verb') == 'run' and data.get('run') == run):
                continue
            key = (info.st_dev, info.st_ino)
            try:
                if key in _flock_files():
                    return True
            except OSError:
                pass  # unreadable, just as inconclusive as a missing line
            held = _owner_flock(data, key)
            if held is None:
                held = _inherited_flock(data, key)
            if held is True:
                return True
            try:
                unchanged = (os.pread(fd, 4096, 0) == raw
                             and identity(os.stat(name, dir_fd=root.fd, follow_symlinks=False)) == identity(info))
            except FileNotFoundError:
                unchanged = False
            if not unchanged:
                raise Refused(f'run {run}: slot note {root.path / name} changed while read; left alone')
            if held is None:
                raise Refused(f'run {run}: cannot verify the owner of {root.path / name}; left alone')
        finally:
            os.close(fd)
    return False


class RunBusy(Refused):
    """This exact run is still using or retiring its own control directory."""


class RunGuard:
    """A stable existing result-directory lock; no new file or cleanup authority."""

    def __init__(self, root: Root, run: str, *, create=False):
        self.run = run_name(run)
        self.root, self.owner = root, create
        self.fd = root.child(RESULTS, self.run, create=create)

    def acquire(self) -> None:
        if not self.owner and run_holds_slot(self.root, self.run):
            raise RunBusy(f'run {self.run}: its run slot is still held; left alone')
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunBusy(f'run {self.run}: active or being retired; left alone') from None

    def release(self) -> None:
        os.close(self.fd)


def remove_empty_run(root: Root, run: str, guard: 'RunGuard | None') -> bool:
    """A run refused or timed out before its work began leaves no empty results folder: removed only while it is empty
    (rmdir refuses anything else) and, where the run holds its guard, still the very folder the guard holds."""
    try:
        parent = root.child(RESULTS, create=False)
    except (FileNotFoundError, Refused):
        return False
    try:
        if guard is not None:
            try:
                if identity(os.stat(run, dir_fd=parent, follow_symlinks=False)) != identity(os.fstat(guard.fd)):
                    return False
            except FileNotFoundError:
                return False
        try:
            os.rmdir(run, dir_fd=parent)
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT, errno.ENOTDIR):
                return False
            raise
        return True
    finally:
        os.close(parent)


def run_active(root: Root, run: str) -> bool:
    try:
        guard = RunGuard(root, run)
    except FileNotFoundError:
        return False
    try:
        try:
            guard.acquire()
        except RunBusy:
            return True
        return False
    finally:
        guard.release()


@contextmanager
def all_slots(root: Root, wait: float = 0.0):
    """A nonsharing live-proof part holds all four slots, and releases them on leaving this context."""
    pool = Slot(root)
    deadline = time.monotonic() + max(wait, 0.0)
    try:
        while True:
            acquired = []
            for fd in pool.fds:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired.append(fd)
                except BlockingIOError:
                    break
            if len(acquired) == SLOT_COUNT:
                pool.held = acquired
                for fd in acquired:
                    os.ftruncate(fd, 0)
                    os.pwrite(fd, json.dumps({'verb': 'live-proof', 'all_slots': True, 'pid': os.getpid()}).encode(), 0)
                yield
                return
            # No partial reservation is held while waiting for peers to finish.
            for fd in acquired:
                fcntl.flock(fd, fcntl.LOCK_UN)
            if time.monotonic() >= deadline:
                raise Refused(f'all four test slots are needed for this proof part; {pool.holder()}')
            time.sleep(0.5)
    finally:
        pool.release()
