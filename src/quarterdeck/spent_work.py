"""Recorded work that rules out leaving a spent subscription without a current handoff."""

import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess

from . import check_capacity, process_tree, service_processes
from .harness import capabilities
from .ship import ShipError


def _slot_clear(directory, name, seat):
    """Only a locked slot has an owner. A live check takes the lock without writing a note."""
    fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            before = os.fstat(fd)
            data = os.pread(fd, 65537, 0)
            after = os.fstat(fd)
            if (before.st_ctime_ns != after.st_ctime_ns or len(data) != after.st_size or len(data) > 65536
                    or not os.path.samestat(after, os.stat(name, dir_fd=directory, follow_symlinks=False))):
                return False
            if not data:
                return True
            note = json.loads(data)
            owner = note.get('seat') if isinstance(note, dict) else None
            return isinstance(owner, str) and bool(owner.strip()) and owner != seat
        return True
    finally:
        os.close(fd)


def slots_clear(seat):
    try:
        directory = os.open(check_capacity.folder(seat.ship),
                            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(directory)
            return (info.st_uid == os.getuid() and not info.st_mode & 0o022
                    and all(_slot_clear(directory, name, seat.name) for name in check_capacity.NAMES))
        finally:
            os.close(directory)
    except (OSError, ValueError, RecursionError, ShipError, subprocess.SubprocessError):
        return False


def _command(pid):
    folder = Path('/proc') / str(pid)
    if folder.stat().st_uid != os.getuid():
        return b''
    return (folder / 'cmdline').read_bytes()


def _program(pid, harness):
    # Compare only classified names across observations. Never keep arguments.
    data = _command(pid)
    command = os.path.basename(data.partition(b'\0')[0])
    if data.endswith(b'\0') and ((command in service_processes.PROGRAM_COMMANDS and command == harness.encode())
                                  or capabilities.resident_helper(harness, command)):
        return command


def _tree(launch):
    table = process_tree.observe()
    if table is None or table.get(launch.pid, (None, None))[1] != launch.start:
        return None
    under = process_tree.descendants(table, launch.pid)
    programs = {pid: _program(pid, launch.harness) for pid in under}
    if not all(programs.values()):
        return None
    return table[launch.pid], under, programs


def clear(seat, launch):
    """Read the launch and every descendant on both sides of the slot check."""
    if (not launch or not launch.start or not seat._launch_is_live(launch)
            or launch.harness != seat.spec.harness or launch.pool != seat.pool.name):
        return False
    try:
        tree = _tree(launch)
        return (tree is not None and slots_clear(seat) and _tree(launch) == tree
                and seat.launched() == launch and seat._launch_is_live(launch))
    except (OSError, ValueError):
        return False
