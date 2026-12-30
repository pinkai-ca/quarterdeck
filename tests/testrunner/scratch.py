"""Ephemeral working storage; durable ownership and test evidence stay in .testruns/results.

Linux statfs establishes the filesystem type. Names such as /tmp never establish that a folder is
in memory. The CI child deliberately models a disk-only filesystem view; the controller admits actual
memory through a separate physical observer. A reservation can end before its scratch is retired.
"""
from __future__ import annotations

import ctypes
import errno
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import time

from .layout import DIRECTORY, RESULTS, RUNS, Refused, identity, open_child, read_json, write_json
from . import layout, procs, resources

BOUND = 4 * 1024 ** 3
MARGIN = 8 * 1024 ** 3
INTERVAL = 1.0
UNREADABLE_GRACE = 5 * INTERVAL
METADATA_ALLOWANCE = 4096  # conservative inode/dentry allowance per directory entry, including empty files
MEMORY_TYPES = {0x01021994: 'tmpfs', 0x858458f6: 'ramfs'}
RECORD = 'storage.json'
RELEASE = 'reservation-ended.json'
NO_CI_MEMORY = (
    'CI layout needs real memory working storage; no eligible memory reservation is free; no drive fallback'
)


def physical_filesystem(fd):
    # statfs starts with a native long f_type; an oversized aligned buffer holds the Linux structure.
    libc = ctypes.CDLL(None, use_errno=True)
    buffer = (ctypes.c_long * 64)()
    if libc.fstatfs(ctypes.c_int(fd), ctypes.byref(buffer)):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return MEMORY_TYPES.get(buffer[0] & 0xffffffff)


def filesystem(fd):
    # The CI child models a disk-only runner, including its own synthetic temporary folders.
    return None if os.environ.get(CI_DISK_ENV) == '1' else physical_filesystem(fd)


def project_name(project):
    digest = hashlib.sha256(os.fsencode(project)).hexdigest()[:16]
    return f'qd-{os.getuid()}-{digest}'


def candidates(environ=None):
    environ = os.environ if environ is None else environ
    return list(dict.fromkeys(Path(p).absolute() for p in (environ.get('TMPDIR'), '/dev/shm', '/tmp') if p))


CI_DISK_ENV = 'TESTRUNS_CI_DISK'  # the CI runner reports no eligible memory filesystem


def choices(bound=BOUND, *, physical=False):
    for path in candidates():
        try:
            if path.resolve() != path or not os.access(path, os.W_OK | os.X_OK):
                continue
            fd = os.open(path, DIRECTORY)
            try:
                kind = physical_filesystem(fd) if physical else filesystem(fd)
                space = os.fstatvfs(fd)
                if kind and not space.f_flag & getattr(os, 'ST_NOEXEC', 8) and space.f_bavail * space.f_frsize >= bound:
                    yield path, kind
            finally:
                os.close(fd)
        except (OSError, AttributeError):
            continue


def choose(bound=BOUND):
    return next(choices(bound), None)


def memory_root(project, base, *, create=True, name=None, physical=False):
    base = Path(base)
    if not base.is_absolute() or base.resolve() != base:
        raise Refused(f'{base}: memory storage base is not an absolute plain path')
    fd = os.open(base, DIRECTORY)
    try:
        kind = physical_filesystem(fd) if physical else filesystem(fd)
        if not kind:
            raise Refused(f'{base}: recorded working storage is no longer tmpfs or ramfs')
        name = project_name(project) if name is None else name
        if not isinstance(name, str) or not name or '/' in name or '\0' in name or name in ('.', '..'):
            raise Refused(f'{base}: recorded memory root name is invalid; nothing touched')
        path = base / name
        child = open_child(fd, path.name, path, create=create, device=os.fstat(fd).st_dev)
    finally:
        os.close(fd)
    return path, child


def record(root, run, **bounds):
    try:
        fd = root.child(RESULTS, run, create=False)
    except FileNotFoundError:
        return None
    try:
        data = read_json(fd, RECORD, root.path / RESULTS / run / RECORD, **bounds)
        if data is not None:
            valid = (data.get('run') == run and isinstance(data.get('base'), str)
                     and '\0' not in data['base'] and Path(data['base']).is_absolute()
                     and data.get('kind') in MEMORY_TYPES.values()
                     and isinstance(data.get('root'), str) and bool(data['root'])
                     and '/' not in data['root'] and '\0' not in data['root'] and data['root'] not in ('.', '..')
                     and isinstance(data.get('identity'), list) and len(data['identity']) == 3
                     and all(type(value) is int for value in data['identity']))
            if not valid:
                raise Refused(f'{root.path / RESULTS / run / RECORD}: working storage record is incomplete or differs; nothing touched')
        return data
    finally:
        os.close(fd)


def path(root, run):
    data = record(root, run)
    return (Path(data['base']) / data['root'] if data else root.path) / RUNS / run


def parent(root, run, *, create=True):
    data = record(root, run)
    if data is None:
        return root.child(RUNS, create=create)
    where = Path(data['base']) / data['root']
    try:
        # A recorded reservation is reopened by its real filesystem: the disk flag decides only where NEW storage
        # goes. The base must still be real tmpfs or ramfs, and the root its recorded identity, owner and device.
        where, fd = memory_root(root.project, data['base'], create=False, name=data['root'], physical=True)
    except FileNotFoundError:
        if not data.get('boot') or data['boot'] == procs.boot_id():
            raise Refused(f'{where}: recorded memory project root is missing in the same or unknown boot; held') from None
        raise
    try:
        if identity(os.fstat(fd)) != data['identity']:
            if not data.get('boot') or data['boot'] == procs.boot_id():
                raise Refused(f'{where}: recorded memory root identity changed; nothing touched')
            # A reboot can remove tmpfs and recreate its project root. Only absence is accepted;
            # a new run directory at the old name is never adopted or removed.
            runs = open_child(fd, RUNS, where / RUNS, create=False, device=os.fstat(fd).st_dev)
            try:
                try:
                    os.stat(run, dir_fd=runs, follow_symlinks=False)
                except FileNotFoundError:
                    return os.dup(runs)
                raise Refused(f'{where / RUNS / run}: exists in a different memory root after reboot; held')
            finally:
                os.close(runs)
        return open_child(fd, RUNS, where / RUNS, create=create, device=os.fstat(fd).st_dev)
    finally:
        os.close(fd)


def child(root, run, *, create=True):
    fd = parent(root, run, create=create)
    try:
        return open_child(fd, run, path(root, run), create=create, device=os.fstat(fd).st_dev)
    finally:
        os.close(fd)


def pending(root, *, errors=None):
    """Recorded memory runs only: no scanning or guessing ownership in a shared temporary folder."""
    try:
        fd = root.child(RESULTS, create=False)
    except FileNotFoundError:
        return []
    try:
        names = os.listdir(fd)
    finally:
        os.close(fd)
    from .layout import run_name
    found = []
    for name in names:
        try:
            run_name(name)
        except Refused:
            continue
        try:
            data = record(root, name)
        except (Refused, OSError) as error:
            message = (f'{root.path / RESULTS / name / RECORD}: invalid or unreadable storage record ({error}); '
                       + CLEAR.format(run=name))
            if errors is not None:
                errors[name] = message
            else:
                print(f'testrun: {message}', flush=True)
            found.append(name)
        else:
            if data is not None:
                found.append(name)
    return sorted(found)


# A record no reader can trust may still promise memory a run is using, so every new run is refused while it stands
# (failing closed, never promising memory twice); nothing clears it by itself, and this says how.
CLEAR = ('every new run is refused while it stands, since it may promise memory still in use; to clear it, read it, '
         'make sure run {run} is not running (no process of it is left), then move that one file out of .testruns; '
         'no command removes it')


def disk_fallback(root, run, reason):
    print(f'testrun: working files on disk: {reason}', flush=True)
    return {'kind': 'disk', 'path': str(path(root, run)), 'bound_bytes': None, 'reason': reason}


@contextmanager
def reservation_lock(root, *, wait=True):
    # A fresh open description also serializes callers sharing a Root in one process.
    fd = os.open('.', DIRECTORY, dir_fd=root.fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def released(root, data, **bounds):
    """An ending applies only to the exact promise. The locator remains usable by older runners."""
    run = data['run']
    fd = root.child(RESULTS, run, create=False)
    try:
        note = read_json(fd, RELEASE, root.path / RESULTS / run / RELEASE, **bounds)
        if note is None:
            return False
        if note.get('storage') != data or not note.get('reason'):
            raise Refused(f'run {run}: reservation ending differs from storage record; held')
        return True
    finally:
        os.close(fd)


def end_reservation(root, guard, data, reason, *, before_write=None):
    """Caller holds the run guard and any scratch lock. Serialize with publication and admission.

    ``before_write``, when given, runs after the reservation lock is held and the record is still the one
    that was read, and before the ending is written. The four leading arguments stay positional.
    """
    run = guard.run
    with reservation_lock(root):
        current = root.child(RESULTS, run, create=False)
        try:
            if (identity(os.fstat(current)) != identity(os.fstat(guard.fd))
                    or record(root, run) != data or released(root, data)):
                raise Refused(f'run {run}: reservation changed while read; held')
            if before_write is not None:
                before_write()
            write_json(guard.fd, RELEASE, {'storage': data, 'reason': reason})
        finally:
            os.close(current)


def other_promises(root, own):
    """Nonblocking admission snapshot across memory devices. No release or recovery here."""
    with reservation_lock(root, wait=False):
        try:
            fd = root.child(RESULTS, create=False)
        except FileNotFoundError:
            return 0
        try:
            total = 0
            deadline = time.monotonic() + 1.0
            with os.scandir(fd) as entries:
                for index, entry in enumerate(entries):
                    if index >= 16384 or time.monotonic() >= deadline:
                        raise Refused('reservation inventory too large')
                    try:
                        run = layout.run_name(entry.name)
                    except Refused:
                        continue
                    if run == own:
                        continue
                    data = record(root, run, limit=65536)
                    if data is not None and not released(root, data, limit=65536):
                        bound = data.get('bound_bytes', BOUND)
                        if type(bound) is not int or bound <= 0:
                            raise Refused('unknown reservation size')
                        total += bound
            return total
        finally:
            os.close(fd)


def reserved(root, device):
    """Charge each outstanding promise in full, even if some bytes are already used.

    Durable records are the authority; never infer a dead run or release its promise here.
    Full charging is conservative because statvfs also charges files already written.
    """
    total = 0
    errors = {}
    for run in pending(root, errors=errors):
        if run in errors:
            raise Refused(errors[run])
        data = record(root, run)
        if data is None:
            continue
        if data['identity'][0] == device and not released(root, data):
            bound = data.get('bound_bytes', BOUND)  # older reservations used the fixed bound
            if type(bound) is not int or bound <= 0:
                raise Refused(f'{root.path / RESULTS / run / RECORD}: invalid reservation bound; ' + CLEAR.format(run=run))
            total += bound
    return total


def eligible_memory(root, *, physical):
    """The first base ``prepare`` would reserve, or None. Creates nothing.

    ``physical`` is the controller's real tmpfs/ramfs reading. The child disk model must not
    hide a reservation the refusal itself can still take. A missing root is a fresh project:
    it holds no outstanding reservation.
    """
    available = choices(BOUND + MARGIN, physical=True) if physical else choices(BOUND + MARGIN)
    for base, kind in available:
        # Capacity fallback must not create an unused project root in this candidate.
        base_fd = os.open(base, DIRECTORY)
        try:
            space = os.fstatvfs(base_fd)
            promised = 0 if root is None else reserved(root, os.fstat(base_fd).st_dev)
            if space.f_bavail * space.f_frsize < BOUND + MARGIN + promised:
                continue
        finally:
            os.close(base_fd)
        return base, kind
    return None


def prepare(root, run, *, memory_required=False):
    with reservation_lock(root):
        if record(root, run) is not None:
            raise Refused(f'run {run}: already has a memory reservation; retained')
        # Selection, the fresh free-space check, and publishing the promise share this lock.
        selected = eligible_memory(root, physical=memory_required)
        if selected is not None:
            base, kind = selected
            where, fd = (memory_root(root.project, base, physical=True) if memory_required
                         else memory_root(root.project, base))
            try:
                pid = os.getpid()
                owner = layout._slot_owner(pid)
                if not owner:
                    raise Refused('cannot record the runner process identity for a memory reservation')
                data = {'run': run, 'base': str(base), 'root': where.name,
                        'identity': identity(os.fstat(fd)), 'kind': kind,
                        'pid': pid, 'pid_start': owner['start'], 'pidns': owner['pidns'],
                        'boot': owner['boot'], 'bound_bytes': BOUND}
                result = root.child(RESULTS, run)
                try:
                    write_json(result, RECORD, data)
                finally:
                    os.close(result)
            finally:
                os.close(fd)
            print(f'testrun: working files in {kind}: {where / RUNS / run} (4 GiB bound); results on disk', flush=True)
            return {**data, 'path': str(path(root, run)), 'sample_seconds': INTERVAL,
                    'metadata_allowance_per_entry': METADATA_ALLOWANCE}
    if memory_required:
        raise Refused(NO_CI_MEMORY)
    return disk_fallback(root, run, 'no writable executable tmpfs/ramfs has room for a 4 GiB reservation '
                         'plus the 8 GiB margin and outstanding reservations')


def discard(root, run, *, before_remove=None):
    """Drop the storage promise once the reservation lock is held. Nothing is removed when no promise stands."""
    with reservation_lock(root):
        fd = root.child(RESULTS, run, create=False)
        try:
            data = record(root, run)
            if data is None:
                return
            ending = released(root, data)
            if before_remove is not None:
                before_remove()
            if ending:
                os.unlink(RELEASE, dir_fd=fd)
            os.unlink(RECORD, dir_fd=fd)
        finally:
            os.close(fd)


class RootAbsent(Refused):
    """The measurement root's own open found nothing there (ENOENT). It refuses as any unmeasurable root does, except
    for a Monitor's deferred root that it has not yet seen (Monitor)."""


def usage(path):
    """Return a complete snapshot, or refuse if any part cannot be measured."""
    return _usage(path)[0]


def _usage(path, *, allow_unreadable=False, opened=None):
    """Conservative working bytes, no followed links, hard-linked inodes counted once; tolerate removals.

    The walk is by descriptors: each folder is opened with O_NOFOLLOW from the held descriptor of
    its parent and each entry is read with fstatat without following, so no path is longer than one
    name and a tree past the path limit is measured, not refused. It is iterative, one descriptor
    held per level, so depth is bounded by descriptors rather than the interpreter's recursion.
    """
    total = {'bytes': 0, 'file_bytes': 0, 'allocated_bytes': 0, 'metadata_allowance_bytes': 0, 'files': 0, 'dirs': 0}
    seen = set()
    incomplete = False

    def read(fd):
        """Charge one folder's entries; return the names of its folders, to be opened from fd."""
        folders = []
        with os.scandir(fd) as entries:  # entries of a descriptor: entry.stat is fstatat(fd, name)
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                total['metadata_allowance_bytes'] += METADATA_ALLOWANCE
                if stat.S_ISDIR(info.st_mode):
                    total['dirs'] += 1
                    folders.append(entry.name)
                elif stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) not in seen:
                    seen.add((info.st_dev, info.st_ino))
                    total['files'] += 1
                    total['file_bytes'] += max(info.st_size, info.st_blocks * 512)
                    total['allocated_bytes'] += info.st_blocks * 512
        return folders

    stack, depth = [], 0
    try:
        # The measurement root is named by the caller and opened as named; a missing root is
        # unknown, rather than measured zero. Its own open finding nothing is told apart (RootAbsent);
        # once it opens, ``opened`` is told, and every later error refuses as before.
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except FileNotFoundError as error:
            raise RootAbsent(f'cannot measure working files at {path}: {type(error).__name__}: {error}; '
                             'run stopped') from None
        if opened is not None:
            opened(path)
        try:
            stack.append((fd, iter(read(fd))))
        except BaseException:
            os.close(fd)
            raise
        while stack:
            parent, names = stack[-1]
            name = next(names, None)
            if name is None:
                os.close(stack.pop()[0])
                continue
            try:
                # Gone, or replaced by a link or a file since it was read: tolerated as a removal.
                depth = len(stack)
                child = os.open(name, DIRECTORY, dir_fd=parent)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except PermissionError:
                if not allow_unreadable:
                    raise
                incomplete = True
                continue
            except OSError as error:
                if error.errno != errno.ELOOP:
                    raise
                continue
            try:
                stack.append((child, iter(read(child))))
            except FileNotFoundError:
                os.close(child)
            except PermissionError:
                os.close(child)
                if not allow_unreadable:
                    raise
                incomplete = True
            except BaseException:
                os.close(child)
                raise
    except OSError as error:
        if error.errno in (errno.EMFILE, errno.ENFILE):
            raise Refused(resources.descriptor_refusal('measure working files', depth) + '; run stopped') from None
        raise Refused(f'cannot measure working files at {path}: {type(error).__name__}: {error}; run stopped') from None
    finally:
        for fd, _ in stack:
            os.close(fd)
    total['bytes'] = total['file_bytes'] + total['metadata_allowance_bytes']
    return total, incomplete


class Monitor:
    """Samples the session's working files. Every root must open, except a ``deferred`` one: a --basetemp that pytest
    makes only when a test first asks for tmp_path. Until its root has once opened, its open finding nothing (ENOENT)
    is read as nothing yet; once it has opened, it is held to the rule of every root, and its absence refuses."""
    def __init__(self, path, *, bound=BOUND, extra=(), deferred=()):
        self.path, self.bound = Path(path), bound
        self.extra, self.requested = [Path(root) for root in extra], [Path(root) for root in deferred]
        self.paths = [self.path]
        strict = [self.path, *self.extra]
        # A root is deferred only where no strict root is it or lies within it: a deferred root never stands in for
        # a strict one, so the session's own folder and every extra keep refusing their absence.
        self.deferred = {root for root in self.requested
                         if not any(other == root or other.is_relative_to(root) for other in strict)}
        self.seen = set()
        for other in [*self.extra, *self.requested]:
            if not any(other == root or other.is_relative_to(root) for root in self.paths):
                self.paths = [root for root in self.paths if not root.is_relative_to(other)] + [other]
        # Every root keeps its own presence check, even where an enclosing root's walk measures its files (counted
        # once): a strict root, or a deferred one once it has opened, that is gone refuses.
        self.required = [root for root in dict.fromkeys([*strict, *self.requested]) if root not in self.paths]
        self.peak = dict.fromkeys(('bytes', 'file_bytes', 'allocated_bytes', 'metadata_allowance_bytes', 'files', 'dirs'), 0)
        self.next = 0.0
        self.exceeded = False
        self.unreadable_since = None

    def check(self, *, force=False, final=False):
        if not (force or final) and time.monotonic() < self.next:
            return
        current = dict.fromkeys(self.peak, 0)
        incomplete = False
        for path in self.paths:
            try:
                measured, unreadable = _usage(path, allow_unreadable=True, opened=self.seen.add)
            except RootAbsent:
                if path not in self.deferred or path in self.seen:
                    raise
                continue  # a deferred --basetemp pytest has not made yet: nothing yet
            incomplete = incomplete or unreadable
            for key, value in measured.items():
                current[key] += value
        for root in self.required:
            try:
                os.close(os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC))
            except FileNotFoundError as error:
                if root in self.deferred and root not in self.seen:
                    continue  # a deferred --basetemp pytest has not made yet: nothing yet
                raise RootAbsent(f'cannot measure working files at {root}: {type(error).__name__}: {error}; '
                                 'run stopped') from None
            except OSError as error:
                raise Refused(f'cannot measure working files at {root}: {type(error).__name__}: {error}; '
                              'run stopped') from None
            self.seen.add(root)
        self.peak = {key: max(value, self.peak[key]) for key, value in current.items()}
        sampled_at = time.monotonic()
        self.next = sampled_at + INTERVAL
        self.exceeded = self.exceeded or current['bytes'] > self.bound
        if self.exceeded:
            raise Refused(f'working files exceeded the {self.bound} byte bound (4 GiB by default); run stopped')
        if not incomplete:
            self.unreadable_since = None
            return
        # A partial sample is a lower bound. Keep enforcing it while allowing a brief permission change.
        if self.unreadable_since is None:
            self.unreadable_since = sampled_at
        if final or sampled_at - self.unreadable_since >= UNREADABLE_GRACE:
            raise Refused(f'cannot measure all working files at {self.path}: a child directory is unreadable; run stopped')


def diskstats(project):
    """The project's block-device counters are machine-wide, never attributed to this run alone."""
    device = os.stat(project).st_dev
    key = (os.major(device), os.minor(device))
    try:
        for line in Path('/proc/diskstats').read_text().splitlines():
            fields = line.split()
            if tuple(map(int, fields[:2])) == key:
                return {'device': fields[2], 'sectors_written': int(fields[9])}
    except (OSError, ValueError, IndexError):
        pass
    return None


# What process_io's write figures count, measured on 17 November 2026: Linux adds a child's I/O counters to its
# parent's /proc/<pid>/io when the parent waits for it, so this process's figures hold every descendant waited by the
# time it reads them. pytest and its xdist workers are waited before writes_since reads: a child writing 50 MiB with
# fsync, a grandchild through its waited parent, and two xdist workers writing 4 x 20 MiB each showed in full, and
# agreed with getrusage(RUSAGE_CHILDREN).ru_oublock (512-byte units) to the byte.
PROCESS_SCOPE = ('this runner and every descendant waited before the sample (Linux adds a reaped child\'s I/O to its '
                 'parent): pytest and its workers included; bytes charged to storage when dirtied, so writes to '
                 'tmpfs or ramfs count nothing; a descendant still running, never waited, or started outside this '
                 'tree (a service under systemd) is not counted')


def process_io():
    try:
        return {key: int(value) for key, value in
                (line.split(':', 1) for line in Path('/proc/self/io').read_text().splitlines())}
    except (OSError, ValueError):
        return {}


def writes_since(project, before, io_before):
    after = diskstats(project)
    io_after = process_io()
    return {'device_before': before, 'device_after': after,
            'device_bytes_written': (after['sectors_written'] - before['sectors_written']) * 512
            if before and after and before['device'] == after['device'] else None,
            'device_scope': 'machine-wide device delta, includes other writers; not run-only attribution',
            'interval': 'scratch setup through retirement; final evidence write after this sample is excluded',
            'process_io_before': io_before, 'process_io_after': io_after,
            'process_scope': PROCESS_SCOPE,
            'process_write_bytes': io_after.get('write_bytes', 0) - io_before.get('write_bytes', 0),
            'process_cancelled_write_bytes': io_after.get('cancelled_write_bytes', 0) - io_before.get('cancelled_write_bytes', 0)}


def plain(project):
    try:
        return _plain(project)
    except (Refused, OSError) as error:
        print(f'pytest: working files on disk: memory storage unavailable ({error}); continue on disk', flush=True)
        return None


def _plain(project):
    current = Path(os.environ.get('TMPDIR', '/'))
    if (os.environ.get(CI_DISK_ENV) != '1'
            and current.name == 't' and current.parent.name == project_name(project)):
        where, fd = memory_root(project, current.parent.parent, create=False)
        try:
            space = os.fstatvfs(fd)
            if space.f_bavail * space.f_frsize >= BOUND:
                return where / 't'
        finally:
            os.close(fd)
    selected = choose()
    if selected is None:
        print('pytest: working files on disk: no writable executable tmpfs/ramfs has 4 GiB free', flush=True)
        return None
    base, _ = selected
    where, fd = memory_root(project, base)
    try:
        folder = open_child(fd, 't', where / 't', create=True, device=os.fstat(fd).st_dev)
        os.close(folder)
    finally:
        os.close(fd)
    return where / 't'


DISK_BASES = (Path('/tmp'), Path('/var/tmp'))  # after TMPDIR: where plain pytest's drive fallback may go


def disk_bases(environ=None):
    """Where plain pytest's drive fallback may go, in order: TMPDIR, then the system's temporary folders."""
    environ = os.environ if environ is None else environ
    return list(dict.fromkeys(Path(p).absolute() for p in (environ.get('TMPDIR'), *DISK_BASES) if p))


def inside_any(path, folders):
    """The folder of `folders` that `path` is or lies inside, both by real path; None when it lies outside all."""
    real = Path(os.path.realpath(path))
    for folder in folders:
        held = Path(os.path.realpath(folder))
        if real == held or real.is_relative_to(held):
            return held
    return None


def disk_root(project, base, *, create=True):
    """``<base>/<project_name>/t`` on a base that is not memory as filesystem() judges it, so that a drive
    fallback never takes memory: without the CI flag only a real drive qualifies; with it, the modelled runner has
    no memory anywhere. Both folders private, this user's and on the base's device, never through a link.
    Returns the folder and an open descriptor of it."""
    base = Path(base)
    if not base.is_absolute() or base.resolve() != base:
        raise Refused(f'{base}: not an absolute path free of links')
    fd = os.open(base, DIRECTORY)
    try:
        if filesystem(fd):
            raise Refused(f'{base}: in memory, which the drive fallback never takes')
        if os.fstatvfs(fd).f_flag & getattr(os, 'ST_NOEXEC', 8):
            raise Refused(f'{base}: mounted noexec')
        if create and not os.access(base, os.W_OK | os.X_OK):
            raise Refused(f'{base}: not writable')
        name = project_name(project)
        device = os.fstat(fd).st_dev
        root = open_child(fd, name, base / name, create=create, device=device)
    finally:
        os.close(fd)
    try:
        folder = open_child(root, layout.PLAIN_TEMP, base / name / layout.PLAIN_TEMP, create=create, device=device)
    finally:
        os.close(root)
    return base / name / layout.PLAIN_TEMP, folder


def plain_disk(project, outside):
    """Plain pytest's drive fallback: the first base of disk_bases() that lies outside every folder of `outside`
    (the checkout the code runs from and its git project) and takes a disk_root. Nothing is made at a base inside
    one of them. Returns the folder and an open descriptor; refuses, naming each base and why, when none takes it."""
    reasons = []
    for base in disk_bases():
        held = inside_any(base, outside)
        if held is not None:
            reasons.append(f'{base}: inside the checkout {held}')
            continue
        try:
            folder, fd = disk_root(project, base)
        except (Refused, OSError) as error:
            reasons.append(str(error) if str(error).startswith(str(base)) else f'{base}: {error}')
            continue
        return folder, fd
    checkout = Path(os.path.realpath(next(iter(outside))))
    raise Refused('no folder on the drive outside the checkout takes pytest\'s working files: ' + '; '.join(reasons)
                  + f'; set TMPDIR to a writable folder on a drive outside {checkout}')


def plain_given(project, folder, outside):
    """The controller's plain folder, as an xdist worker reopens it: the same storage kind, never created, outside
    the checkout, the project's own root and its `t`."""
    folder = Path(folder)
    if (not folder.is_absolute() or folder.name != layout.PLAIN_TEMP
            or folder.parent.name != project_name(project)):
        raise Refused(f'{folder}: not this project\'s plain pytest folder')
    held = inside_any(folder, outside)
    if held is not None:
        raise Refused(f'{folder}: inside the checkout {held}')
    base = folder.parent.parent
    fd = os.open(base, DIRECTORY)
    try:
        memory = bool(filesystem(fd))
    finally:
        os.close(fd)
    if memory:
        where, root = memory_root(project, base, create=False)
        try:
            descriptor = open_child(root, layout.PLAIN_TEMP, where / layout.PLAIN_TEMP, create=False,
                                    device=os.fstat(root).st_dev)
        finally:
            os.close(root)
    else:
        _, descriptor = disk_root(project, base, create=False)
    os.close(descriptor)
    return folder


def in_memory(path):
    path = Path(path).absolute()
    while not path.exists() and path != path.parent:
        path = path.parent
    fd = os.open(path, DIRECTORY)
    try:
        return bool(filesystem(fd))
    finally:
        os.close(fd)


DEFERRED = '--deferred'  # in the observer's words: the roots after it are deferred (Monitor)


class PlainMonitor:
    """Fresh interpreter: tests' monkeypatches cannot alter the sampler's filesystem observations.

    The parent holds the stdin pipe. EOF, including a dead parent, ends the observer; it never polls
    another session, and SIGINT is addressed only to the process that created it.
    """
    def __init__(self, path, extra=(), deferred=()):
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[2]
        code = ('import sys; sys.path.insert(0, sys.argv.pop(1)); '
                'from tests.testrunner.scratch import watch_plain; watch_plain()')
        self.process = subprocess.Popen([sys.executable, '-B', '-I', '-c', code, str(root),
                                         str(os.getpid()), str(path), *map(str, extra), DEFERRED,
                                         *map(str, deferred)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def finish(self):
        import json
        output, _ = self.process.communicate(timeout=10)
        if self.process.returncode:
            raise Refused('working-file observer ended without a measurement; session cannot certify its bound')
        return json.loads(output)


def watch_plain():
    import json
    import select
    import signal
    import sys
    parent = int(sys.argv[1])
    roots = sys.argv[3:]
    extra, deferred = (roots[:roots.index(DEFERRED)], roots[roots.index(DEFERRED) + 1:]) if DEFERRED in roots \
        else (roots, [])
    monitor = Monitor(Path(sys.argv[2]), extra=extra, deferred=deferred)
    refusal = None
    while True:
        if os.getppid() != parent:
            break
        ending = bool(select.select([sys.stdin], [], [], INTERVAL)[0])
        try:
            monitor.check(force=True, final=ending)
        except Refused as error:
            refusal = str(error)
            if not ending:
                try:
                    os.kill(parent, signal.SIGINT)
                except ProcessLookupError:
                    pass
            break
        if ending:
            break
    print(json.dumps({'peak': monitor.peak, 'refusal': refusal}), flush=True)
