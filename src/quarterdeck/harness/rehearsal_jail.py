"""The offline frame a rehearsal's start without an account runs in, shared by every adapter: bwrap with an
environment built from nothing, no network, its own process and session, read-only system folders and the bound
program, and the start's own place read-write. Nothing else of the machine is bound, the home folder above all. A
missing bwrap holds the start before anything is launched, and there is no unsandboxed fallback.

And the reading of what such a start actually ran: a process counts as the bound program only where its executable
is one of the bound files at the very path, device and inode the check proved just before the launch.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil

from .. import release_rehearsal as rehearsal

NO_BWRAP = 'offline start needs bwrap; held'
SYSTEM = ('/usr', '/etc')  # read-only: the system's programs, libraries and settings; nothing of the home folder
FRAME = ('bwrap', 'sh', 'bash', 'tmux')  # the frame's own processes, never counted as what the program ran


def offline_command(executable: Path, place: Path, workspace: Path, env: dict, *, bind_ro=(), which=shutil.which,
                    exists=os.path.lexists, islink=os.path.islink, readlink=os.readlink,
                    held: str = NO_BWRAP) -> list[str]:
    """The program under bwrap: ENV alone as its environment, no network, its own process group and session,
    read-only system folders, the one executable and any of BIND_RO (a bound program's own folder), and PLACE
    read-write. A missing bwrap holds the start (HeldBeforeLaunch)."""
    bwrap = which('bwrap')
    if bwrap is None:
        raise rehearsal.HeldBeforeLaunch(held)
    command = [bwrap, '--clearenv']
    for name, value in env.items():
        command += ['--setenv', name, value]
    command += ['--unshare-net', '--unshare-pid', '--die-with-parent', '--new-session']
    for folder in SYSTEM:
        command += ['--ro-bind', folder, folder]
    for name in ('/bin', '/sbin', '/lib', '/lib64', '/lib32'):  # usr-merged links, or folders, as the host has them
        if islink(name):
            command += ['--symlink', readlink(name), name]
        elif exists(name):
            command += ['--ro-bind', name, name]
    command += ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp']
    for folder in (*(str(path) for path in bind_ro), str(executable)):
        command += ['--ro-bind', folder, folder]
    command += ['--bind', str(place), str(place), '--chdir', str(workspace), str(executable)]
    return command


def ran_executables(tracked: dict, path: Path, digest: str, file_id, *, companions=(), stat=os.stat,
                    realpath=os.path.realpath) -> list[str]:
    """What the processes of a start ran, read from each one's executable: DIGEST only where it is the bound path, or
    one of COMPANIONS ((path, file_id) pairs of the bound program's own verified files), AND the very file its check
    proved just before the launch (device and inode, so a file renamed in between is caught); 'other' for any other
    program but the frame's own; nothing where none could be read."""
    bound = {realpath(path): tuple(file_id) if file_id is not None else None}
    bound.update({realpath(other): tuple(other_id) for other, other_id in companions if other_id is not None})
    found = []
    for pid in tracked:
        try:
            exe = realpath(f'/proc/{pid}/exe')
            info = stat(f'/proc/{pid}/exe')
        except OSError:
            continue
        if exe in bound and bound[exe] is not None and (info.st_dev, info.st_ino) == bound[exe]:
            found.append(digest)
        elif os.path.basename(exe) not in FRAME:
            found.append('other')
    return sorted(set(found))


def file_id(path: Path, *, stat=os.stat) -> tuple[int, int]:
    """The device and inode of a bound file, read just after its check."""
    info = stat(path)
    return info.st_dev, info.st_ino
