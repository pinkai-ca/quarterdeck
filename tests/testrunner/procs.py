"""Positive, owned process evidence: this boot, this user's processes in a run's own process group, and
this user's processes using a folder. Nothing here asks to see every process on the machine: another user's
process is not ours, and one of ours whose links cannot be read (a privileged helper such as sd-pam or an
ssh agent) is counted as uninspectable, not as a participant."""
from __future__ import annotations

import os
from pathlib import Path

# The states of a process that has exited: Z, a zombie until it is reaped, and X (x before Linux 4.14) for the
# instant of its reaping, after which /proc no longer shows it. Each is read as ended, never as live; a process caught
# between Z and its disappearance is still one that has exited.
EXITED = frozenset({'Z', 'X', 'x'})


def boot_id() -> str:
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def stat_fields(pid: int) -> list[str] | None:
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    except (FileNotFoundError, ProcessLookupError, PermissionError, IndexError):
        return None


def start_time(pid: int) -> str | None:
    fields = stat_fields(pid)
    return fields[19] if fields and len(fields) > 19 else None


def _ours() -> list[int]:
    uid = os.getuid()
    pids = []
    for name in os.listdir('/proc'):
        if name.isdigit():
            try:
                if os.stat(f'/proc/{name}').st_uid == uid:
                    pids.append(int(name))
            except FileNotFoundError:
                pass
    return pids


def group_members(pgid: int) -> list[int]:
    """This user's live processes in the process group ``pgid`` (zombies excluded)."""
    members = []
    for pid in _ours():
        fields = stat_fields(pid)
        if fields and len(fields) > 2 and fields[0] not in EXITED and fields[2] == str(pgid):
            members.append(pid)
    return members


def session_groups(sid: int) -> list[int]:
    """Live groups in a step's own session, including children which changed their group."""
    groups = set()
    for pid in _ours():
        fields = stat_fields(pid)
        if fields and len(fields) > 3 and fields[0] not in EXITED and fields[3] == str(sid):
            groups.add(int(fields[2]))
    return sorted(groups)


def users_of(folder: Path) -> tuple[list[dict], int]:
    """This user's processes whose working directory, program or root lies in ``folder``."""
    folder = folder.resolve()
    users, uninspectable = [], 0
    for pid in _ours():
        if pid == os.getpid():
            continue
        seen = False
        for link in ('cwd', 'exe', 'root'):
            try:
                target = Path(os.readlink(f'/proc/{pid}/{link}'))
            except (FileNotFoundError, ProcessLookupError):
                break
            except PermissionError:
                uninspectable += not seen
                seen = True
                continue
            if target == folder or folder in target.parents:
                users.append({'pid': pid, 'link': link, 'path': str(target)})
                break
    return users, uninspectable


def alive(pids: dict[int, str]) -> dict[int, str]:
    """Which of these still run, by pid and start; an exited process (a zombie included) has ended."""
    left = {}
    for pid, start in pids.items():
        fields = stat_fields(pid)
        if fields and len(fields) > 19 and fields[19] == start and fields[0] not in EXITED:
            left[pid] = start
    return left


# -- by handle: a pidfd held on the exact process, never a number alone ------------------------------------------------

class Unheld(Exception):
    """A process that may still run, but no handle on it could be opened (no free descriptors, for one): never
    counted as ended, never signalled."""

    def __init__(self, pid: int):
        super().__init__(f'process {pid} could not be held')
        self.pid = pid


def hold(pid: int, start: str) -> int | None:
    """A handle (pidfd) on this exact process: opened, then its start read again, so a number given to another process
    since is never held. None when it is gone, has exited, or is now another process; Unheld when it could not be
    held for any other reason. The caller closes it."""
    try:
        handle = os.pidfd_open(pid)
    except ProcessLookupError:
        return None
    except OSError:
        raise Unheld(pid) from None
    fields = stat_fields(pid)
    if not fields or len(fields) <= 19 or fields[19] != start or fields[0] in EXITED:
        os.close(handle)
        return None
    return handle


def exited(handle: int) -> bool:
    """Whether the held process has exited: its handle reads ready then, whether or not it was collected."""
    import select
    return bool(select.select([handle], [], [], 0)[0])


def send(handle: int, number: int) -> None:
    import signal
    try:
        signal.pidfd_send_signal(handle, number)
    except ProcessLookupError:
        pass


def held_tree(pid: int, handle: int) -> tuple[dict[int, int], dict[int, str]]:
    """The held process and every descendant, each by its own handle, root first; and the descendants that could not be
    held, by pid and start, which keep the tree unproved. A child is held only when, read after its handle is open,
    its parent is still the held parent, and that parent has not exited since (so its number was not given to another).
    Never a tree by parent numbers alone."""
    held, unheld, stack = {pid: handle}, {}, [pid]
    while stack:
        parent = stack.pop()
        rows = {}
        for found in _ours():
            fields = stat_fields(found)
            if fields and len(fields) > 19 and fields[0] not in EXITED and fields[1] == str(parent) and found not in held:
                rows[found] = fields[19]
        for child, start in rows.items():
            try:
                child_handle = hold(child, start)
            except Unheld:
                unheld[child] = start
                continue
            if child_handle is None:
                continue
            fields = stat_fields(child)
            if not fields or len(fields) <= 1 or fields[1] != str(parent) or exited(held[parent]):
                os.close(child_handle)
                continue
            held[child] = child_handle
            stack.append(child)
    return held, unheld


def end_held(pid: int, handle: int, *, grace: float, pause: float = 0.05) -> tuple[list[int], bool]:
    """End a held process and its descendants. The tree is held by handle while the process still runs; then SIGTERM to
    it and its grace; then, if it still runs, it is stopped and its tree held again; then every held process still
    running is killed. Returns the pids that still run (a descendant that could not be held among them, while it runs),
    and whether any had to be killed; every handle is closed."""
    import signal
    import time
    held, unheld = held_tree(pid, handle)
    try:
        send(handle, signal.SIGTERM)
        deadline = time.monotonic() + grace
        while not exited(handle) and time.monotonic() < deadline:
            time.sleep(pause)
        if not exited(handle):
            send(handle, signal.SIGSTOP)  # it starts and collects nothing while its tree is held again
            again, more = held_tree(pid, handle)
            unheld.update(more)
            for found, each in again.items():
                if found in held:
                    if each != handle:
                        os.close(each)
                else:
                    held[found] = each
        killed = False
        for each in held.values():
            if not exited(each):
                send(each, signal.SIGKILL)
                killed = True
        deadline = time.monotonic() + 5
        while any(not exited(each) for each in held.values()) and time.monotonic() < deadline:
            time.sleep(pause)
        left = {found for found, each in held.items() if not exited(each)} | set(alive(unheld))
        return sorted(left), killed
    finally:
        for each in held.values():
            os.close(each)


def session_members(sid: int) -> dict[int, str]:
    """This user's live processes in the session ``sid``, by pid and start."""
    members = {}
    for pid in _ours():
        fields = stat_fields(pid)
        if fields and len(fields) > 19 and fields[0] not in EXITED and fields[3] == str(sid):
            members[pid] = fields[19]
    return members


def held_members(sid: int) -> dict[int, int]:
    """Members of the session ``sid`` held by handle, each read again after its handle is open: still in that session.
    Only for a session whose leader the caller holds uncollected, so the number is still that session's."""
    held = {}
    for pid, start in session_members(sid).items():
        try:
            handle = hold(pid, start)
        except Unheld:
            continue  # it stays alive, and the caller, judging by who is alive, never counts it as ended
        if handle is None:
            continue
        fields = stat_fields(pid)
        if not fields or len(fields) <= 3 or fields[3] != str(sid):
            os.close(handle)
            continue
        held[pid] = handle
    return held


def holders(files: set[tuple[int, int]], folder: Path, participants: set, budget) -> dict:
    """Which visible processes hold any of ``files`` (device, inode) open, by any descriptor, a plain or O_PATH open
    included, or a descriptor whose link names a path in ``folder`` (a deleted entry of it included). This process's
    own descriptors are its inspection handles and are left out. A process whose descriptors cannot be read is counted
    apart, and holds nothing, unless it is one of ``participants`` (a recorded drill pid): then it is named as unread.
    A process that vanishes mid-scan is skipped. ``budget.check`` bounds the walk and raises when it is spent."""
    prefix = str(folder.resolve() if folder.exists() else folder)
    found, unread, unread_participants = [], 0, []
    for name in os.listdir('/proc'):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        pid = int(name)
        budget.check(Path('/proc') / name)
        try:
            descriptors = os.listdir(f'/proc/{pid}/fd')
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            if pid in participants:
                unread_participants.append(pid)
            else:
                unread += 1
            continue
        for descriptor in descriptors:
            link = f'/proc/{pid}/fd/{descriptor}'
            try:
                info = os.stat(link)
                target = os.readlink(link)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError:
                if pid in participants:
                    unread_participants.append(pid)
                continue
            except OSError:
                continue  # a descriptor that names nothing stat can reach (an anonymous object) holds no file
            path = target.removesuffix(' (deleted)')
            if (info.st_dev, info.st_ino) in files or path == prefix or path.startswith(prefix + '/'):
                found.append(pid)
                break
    return {'holders': found, 'unread': unread, 'unread_participants': sorted(set(unread_participants))}
