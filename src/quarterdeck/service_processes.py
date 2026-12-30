"""Re-read a service's private process scope after its owner has released the lock."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from time import monotonic

from .harness import NAMES
from .harness.antigravity_quota import PROGRAM as ALTERNATE_PROGRAM
from .procstat import EXITED

PROC = Path('/proc')
CGROUPS = Path('/sys/fs/cgroup')
UNIT = re.compile(r'qd-service-[A-Za-z0-9_.-]+-[0-9a-f]{8}\.scope')
SERVER = 'tmux: server'  # the name tmux gives its server process
_NO_PRIVATE = 'not a private service cgroup'


# A process gone since it was listed: absent when its /proc file is opened (ENOENT), or reaped between the open
# and the read (ESRCH, which Path.read_text meets when a member ends in that window). Either way it has ended.
VANISHED = (FileNotFoundError, ProcessLookupError)
OBSERVATION_SECONDS = 0.05
OBSERVATION_LIMIT = 64  # for each of the two lists
COMMAND_BYTES = 1024  # only the first few complete words are used
THREAD_KINDS = {name.encode()[:15]: name for name in (
    'service-heartbeat', 'service-credentials', 'service-stop-observations', 'service-write-bound',
    'program-release-discovery', 'post-lookup',
)}
PROGRAM_COMMANDS = frozenset(name.encode() for name in (*NAMES, ALTERNATE_PROGRAM))
PYTHON_COMMAND = re.compile(rb'python(?:3(?:\.\d+)?)?')
UNKNOWN = 'unknown'


class Uncertain(OSError):
    """The scope was readable but did not supply a complete current process reading."""


class Emptying(Uncertain):
    """A previously read private scope still reports population but lists only known exits or no members."""


def process(pid):
    fields = (PROC / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()
    return fields[0], fields[19], int(fields[2]), int(fields[3])


def _observed_threads(pid, deadline):
    counts = {}
    complete = True
    try:
        with os.scandir(PROC / str(pid) / 'task') as tasks:
            for index, task in enumerate(tasks):
                if index >= OBSERVATION_LIMIT or monotonic() >= deadline:
                    return counts, False
                try:
                    with (Path(task.path) / 'stat').open('rb') as stream:
                        prefix, tail = stream.read(1024).rsplit(b')', 1)
                    state = tail.split()[0].decode('ascii')
                    if state in EXITED:
                        continue
                    name = prefix.split(b'(', 1)[1]
                except VANISHED:
                    continue
                except (OSError, ValueError, IndexError):
                    complete = False
                    continue
                kind = 'main' if task.name == str(pid) else THREAD_KINDS.get(name, UNKNOWN)
                counts[kind] = counts.get(kind, 0) + 1
    except OSError:
        complete = False
    return counts, complete


def _child_kind(pid):
    try:
        with (PROC / str(pid) / 'cmdline').open('rb') as stream:
            words = stream.read(COMMAND_BYTES).split(b'\0')[:-1]
    except OSError:
        return UNKNOWN
    if not words:
        return UNKNOWN
    command = os.path.basename(words[0])
    if command in PROGRAM_COMMANDS:
        return 'program'
    if command in (b'pytest', b'py.test', b'testrun.py'):
        return 'test_tool'
    if PYTHON_COMMAND.fullmatch(command):
        args = words[1:]
        if args[:3] == [b'-m', b'quarterdeck.accounting_slices', b'--worker']:
            return 'reader_job'
        if args and args[0] == b'-I':
            args = args[1:]
        if args[:2] == [b'-m', b'pytest'] or (args and os.path.basename(args[0]) == b'testrun.py'):
            return 'test_tool'
    return UNKNOWN


def _observed_children(owner, members, deadline):
    counts = {}
    complete = True
    for index, (pid, start) in enumerate(members.items()):
        if index >= OBSERVATION_LIMIT or monotonic() >= deadline:
            return counts, False
        if pid == owner:
            continue
        try:
            state, actual, *_ = process(pid)
            if actual != start or state in EXITED:
                continue
            kind = _child_kind(pid)
            state, actual, *_ = process(pid)
        except VANISHED:
            continue
        except (OSError, ValueError, IndexError):
            complete = False
            continue
        if actual == start and state not in EXITED:
            counts[kind] = counts.get(kind, 0) + 1
    return counts, complete


def released_owner_observation(pid, start, members):
    """One bounded description from procfs and already-proved scope members, for logging only."""
    from .shutdown import process_start

    threads, children = {}, {}
    threads_complete = children_complete = False
    try:
        deadline = monotonic() + OBSERVATION_SECONDS
        verified = start is not None and process_start(pid) == start
        if verified:
            threads, threads_complete = _observed_threads(pid, deadline)
            children, children_complete = _observed_children(pid, members, deadline)
            verified = process_start(pid) == start
    except Exception:
        verified = False  # observations must not prevent the existing kill
    if not verified:
        threads, children = {}, {}
        threads_complete = children_complete = False
    return dict(owner_verified=verified,
                threads=dict(count=sum(threads.values()), complete=threads_complete, kinds=threads),
                children=dict(count=sum(children.values()), complete=children_complete, kinds=children))


def cgroup(pid):
    """Only the private scope shape created by servicectl.scoped, never a caller's shared cgroup."""
    rows = (PROC / str(pid) / 'cgroup').read_text().splitlines()
    relative = next(row[3:] for row in rows if row.startswith('0::'))
    parts = Path(relative).parts
    if not relative.startswith('/') or '..' in parts:
        raise ValueError('unknown cgroup path')
    for index, part in enumerate(parts):
        if UNIT.fullmatch(part):
            return CGROUPS.joinpath(*parts[1:index + 1])
    raise ValueError(_NO_PRIVATE)


def server(pid):
    """A tmux server, by the name it gives itself: a service stop never ends one, nor anything under it.

    A seat's relaunch can start the ship's tmux server from the service, and then it is born in the service's
    scope; ending it would end every seat's pane and jail with the service."""
    try:
        return (PROC / str(pid) / 'comm').read_text().rstrip('\n') == SERVER
    except (OSError, UnicodeError):
        return False


def descendants(roots):
    """The roots and every process now under them, by parent pid."""
    children = {}
    for entry in PROC.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            parent = int((entry / 'stat').read_text().rsplit(')', 1)[1].split()[1])
        except (OSError, IndexError, ValueError, UnicodeError):
            continue
        children.setdefault(parent, []).append(int(entry.name))
    found, stack = set(), list(roots)
    while stack:
        pid = stack.pop()
        if pid not in found:
            found.add(pid)
            stack += children.get(pid, [])
    return found


def mark(path):
    info = path.stat()
    return info.st_dev, info.st_ino


@dataclass
class Scope:
    pid: int
    start: str
    fallback: tuple[str, int] | None
    folder: Path | None
    identity: tuple[int, int] | None
    proof: str = ''
    servers: dict = field(default_factory=dict)  # tmux servers met in the scope, left running with their panes
    ended: bool = False  # the owner ended and released the lock before its scope was bound: nothing to read
    unbound: str = 'none found'  # why no cgroup was bound at capture, for the fallback's line
    owner: tuple[int, str] | None = None  # the service's own pid and start, as capture bound it
    seen: bool = False  # its cgroup was read whole once in this stop: a folder gone since is a scope that ended
    no_private: bool = False  # a readable path without a private unit, for down text only
    used_fallback: bool = False
    verified: dict[int, tuple[str, int, int]] = field(default_factory=dict)  # start, group and session

    def read(self, *, recheck=False):
        """The scope's live processes, less any tmux server in it and every process under one."""
        if self.ended:
            return {}
        if recheck:
            pid, start = self.owner
            try:
                state, actual, *_ = process(pid)
            except VANISHED:
                pass
            else:
                if actual != start or state not in EXITED:
                    raise Uncertain('service owner exit no longer confirmed')
        found = self.members(recheck=recheck)
        roots = [pid for pid in found if server(pid)]
        if not roots:
            return found
        for pid in roots:
            self.servers.setdefault(pid, found[pid])
        spared = descendants(roots)
        return {pid: start for pid, start in found.items() if pid not in spared}

    def spared(self):
        """The stop line's words for the tmux servers it left running; empty when the scope held none."""
        if not self.servers:
            return ''
        pids = ', '.join(map(str, sorted(self.servers)))
        return f"a tmux server is in the service's scope (pid {pids}); left running with its panes"

    def members(self, *, recheck=False):
        self.used_fallback = False
        unavailable = self.unbound
        if self.folder is not None:
            try:
                found = self.read_cgroup(recheck=recheck)
            except Uncertain:
                raise
            except FileNotFoundError as error:
                if self.collected():
                    # Read in this stop, and gone once its owner is gone: systemd removed the emptied scope (it is
                    # started with --collect), and the kernel removes no cgroup that holds a process. Empty.
                    self.proof = f'processes re-read: cgroup {self.folder.name} (service cgroup ended with it)'
                    return {}
                unavailable = type(error).__name__
            except (OSError, ValueError, StopIteration) as error:
                unavailable = type(error).__name__  # the cgroup itself: a member that ended is skipped inside
            else:
                self.seen = True
                self.proof = f'processes re-read: cgroup {self.folder.name}'
                return found
        self.verified.clear()
        if recheck:
            raise Uncertain('service cgroup unavailable during exit recheck')
        if self.fallback is None:
            raise Uncertain('service cgroup unavailable and no private session or process group')
        kind, number = self.fallback
        # A reused leader pid cannot authorize signalling a new session/group.
        try:
            if process(self.pid)[1] != self.start:
                raise Uncertain('service scope leader identity changed')
        except VANISHED:
            pass
        found = {}
        for entry in PROC.iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                state, start, group, session = process(int(entry.name))
            except VANISHED:
                continue
            if state not in EXITED and (session if kind == 'session' else group) == number:
                found[int(entry.name)] = start
        self.used_fallback = True
        self.proof = f'processes re-read: {kind} {number} (service cgroup unavailable: {unavailable})'
        return found

    def collected(self):
        """Whether the bound cgroup folder, read whole earlier in this stop, is gone itself while its owner is proved
        gone. A folder never read in this stop proves nothing, and falls back as before."""
        if not self.seen or self.owner is None or os.path.lexists(self.folder):
            return False
        pid, start = self.owner
        try:
            state, actual = process(pid)[:2]
        except VANISHED:
            return True
        return state in EXITED or actual != start

    def read_cgroup(self, *, recheck=False):
        if mark(self.folder) != self.identity:
            raise OSError('service cgroup identity changed')
        pids = set()
        def unreadable(error):
            raise error
        for root, directories, _ in os.walk(self.folder, onerror=unreadable, followlinks=False):
            if any((Path(root) / name).is_symlink() for name in directories):
                raise OSError('unknown service cgroup child')
            for value in (Path(root) / 'cgroup.procs').read_text().split():
                if not value.isascii() or not value.isdecimal() or int(value) <= 0:
                    raise Uncertain('invalid service cgroup member')
                pids.add(int(value))
        found = {}
        identities = {}
        for pid in pids:
            try:
                before = process(pid)
                current = cgroup(pid)
                after = process(pid)
            except VANISHED:
                if recheck:
                    raise Uncertain('service cgroup member vanished during exit recheck') from None
                continue  # it ended between the listing and its reading: skipped as ended
            except (OSError, ValueError, IndexError, StopIteration):
                raise Uncertain('service cgroup member identity unreadable') from None
            if before[1:] != after[1:] or current != self.folder:
                raise Uncertain('service cgroup membership changed during reading')
            if (not after[1].isascii() or not after[1].isdecimal() or min(after[2:]) < 0
                    or any(not re.fullmatch('[A-Za-z]', reading[0]) for reading in (before, after))):
                raise Uncertain('invalid service cgroup member identity')
            identities[pid] = after[1:]
            if ((pid in self.verified and self.verified[pid] != after[1:])
                    or (self.owner and pid == self.owner[0] and after[1] != self.owner[1])):
                raise Uncertain('service cgroup member identity changed')
            if after[0] not in EXITED:
                found[pid] = after[1]
            elif recheck and pid not in self.verified:
                raise Uncertain('service cgroup exit has no verified start')
        events = {}
        for line in (self.folder / 'cgroup.events').read_text().splitlines():
            fields = line.split()
            if len(fields) != 2 or fields[0] in events or not fields[1].isascii() or not fields[1].isdecimal():
                raise Uncertain('malformed service cgroup events')
            events[fields[0]] = fields[1]
        if mark(self.folder) != self.identity:
            raise OSError('service cgroup identity changed')
        if events.get('populated') not in ('0', '1'):
            raise Uncertain('invalid service cgroup populated value')
        if events['populated'] == '1' and not found:
            # No listed members, or only previously identified members now proved exited. A skipped
            # member, even one that vanished, cannot establish this transition.
            eligible = (self.seen and self.owner is not None and self.owner[0] in self.verified
                        and pids == identities.keys() and pids <= self.verified.keys())
            error = Emptying if eligible else Uncertain
            raise error('service cgroup remains populated without readable live identities')
        if pids == identities.keys():
            self.verified.update(identities)
        return found if events['populated'] == '1' else {}


def capture(pid, start, *, owners=None, runtime=None):
    """Bind the owner's private scope while the owner still proves it.

    Given the runtime, an owner proven gone that no longer holds the lock was a service that ended between the
    lock's reading and this one: its scope is empty, not unreadable."""
    try:
        state, actual, group, session = process(pid)
    except VANISHED:
        state = actual = None
    if state is None or state in EXITED or actual != start:
        if runtime is not None:
            from . import servicectl, shutdown
            if shutdown.process_gone(dict(pid=pid, start=start)) and not servicectl.alive(runtime):
                return Scope(pid, start, None, None, None, proof='its owner ended before its scope was read',
                             ended=True)
        if state is None:
            raise FileNotFoundError(f'service owner {pid} is gone')
        raise Uncertain('service owner changed before its process scope was bound')
    owners = {pid: start} if owners is None else owners
    fallback = ('session', session) if session in owners else ('process group', group) if group in owners else None
    folder, identity, unbound = None, None, 'none found'
    no_private = False
    try:
        folder = cgroup(pid)
        identity = mark(folder)
    except (OSError, ValueError, StopIteration) as error:
        # Malformed paths are ValueError too. Keep the existing proof unchanged.
        no_private = type(error) is ValueError and error.args == (_NO_PRIVATE,)
        folder, unbound = None, type(error).__name__
    if folder is None and fallback is None:
        raise Uncertain('service has no provable private process scope')
    anchor = fallback[1] if fallback is not None else pid
    return Scope(anchor, owners.get(anchor, start), fallback, folder, identity, unbound=unbound,
                 owner=(pid, start), no_private=no_private)
