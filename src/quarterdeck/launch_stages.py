"""The executables a launch's pane passes through before its program, recorded from the launch itself.

A pane reaches its program through processes on one pid and start. tmux forks it, and its default shell runs the
window's one command string, `sh <launch script>`. That sh execs the start gate's interpreter, the gate execs env after
its 'go', and env execs the program, or a key launcher where a key pays. Only the pin is ever proved. Which files those
are is the launch's own fact, never the reader's. The gate is the exact interpreter word the launch script was written
with (Seat._open_window). Before 'go', the record waits briefly for this same process (its pid and start) to be its known
shell or that gate: before then it is still its server's fork, or the session's own shell, whose identity and
environment are not the launch's and are never taken. Then it reads the process's environment and working directory
afresh and resolves sh and env as their execvp does, bracketed by those identities and the same start. Those come
after: the shell, the gate, env and a key launcher. A script's stage is its direct interpreter.

Lifecycle: Seat._go records the route under the seat's trusted folder (FILE), bound to the launch's pane, pid, start and
at, before its decision. It first removes any earlier route, so none is inherited; a route that cannot be read whole is
not recorded at all. Only identities are kept (device and inode per role), never an environment or a path.
"""

import json
import os
import stat
import time

from . import durable, trusted_files

FILE = trusted_files.LAUNCH_STAGES
VERSION = 1
LIMIT = 64 * 1024  # the route file itself
REACH_SECONDS = 5.0  # how long a launch's pane may take to become its shell or gate, read at REACH_POLL
REACH_POLL = 0.01
ENVIRON_LIMIT = 1024 * 1024
SHEBANG = 256


def _identity(path):
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode):
        raise OSError(f'{path}: not a regular file')
    return [info.st_dev, info.st_ino]


def _environment(pid):
    with open(f'/proc/{pid}/environ', 'rb') as handle:
        raw = handle.read(ENVIRON_LIMIT + 1)
    if len(raw) > ENVIRON_LIMIT:
        raise OSError('environment too large to read')
    pairs = (entry.split(b'=', 1) for entry in raw.split(b'\0') if b'=' in entry)
    return {name.decode(errors='surrogateescape'): value.decode(errors='surrogateescape') for name, value in pairs}


def resolve(program, path, cwd):
    """The file execvp would run for ``program`` on ``path`` from ``cwd``, or None: a name with a slash as it stands
    (against cwd), else the first executable regular file along the path, an empty entry meaning cwd."""
    if os.sep in program:
        candidate = os.path.join(cwd, program)
        return candidate if os.path.isfile(candidate) and os.access(candidate, os.X_OK) else None
    for entry in path.split(os.pathsep):
        candidate = os.path.join(cwd, entry or '.', program)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _executed_file(path):
    """The file the kernel shows as the process's exe once ``path`` is exec'd: itself, or a script's direct shebang
    interpreter. Only an absolute interpreter is taken; anything else records nothing for this stage."""
    with open(path, 'rb') as handle:
        head = handle.read(SHEBANG)
    if not head.startswith(b'#!'):
        return path
    words = head[2:].split(b'\n', 1)[0].split()
    if not words or not words[0].startswith(b'/'):
        raise OSError(f'{path}: its interpreter is not an absolute path')
    return os.fsdecode(words[0])


def _stage(role, path):
    return dict(role=role, file=_identity(path))


def _launch_identity(launched):
    return dict(pane=launched.pane, pid=launched.pid, start=launched.start, at=launched.at)


def _gate_path(environment, own):
    """The PATH the gate's own execvp searches: the command's environment applied to the pane's, as the gate applies it
    (start_gate.main): a PATH it sets, os.defpath where it removes it, else the pane's own."""
    if 'PATH' in environment:
        return environment['PATH'] if environment['PATH'] is not None else os.defpath
    return own.get('PATH', os.defpath)


def _reached(pid, start, gate):
    """The pane process once it is this launch's known shell or its gate, as (identity, environment, cwd, shell). Every
    read is bracketed by the launch's own start; the executable is read twice alike, and the environment twice alike
    and not empty: just after an exec the new image's executable can show before its environment does, and before its
    first exec the process is still its server's own fork, with the server's environment. It is waited for briefly
    (REACH_SECONDS), never classified while it is anything else, and an ended or replaced process gives None. An empty
    environment is never read as os.defpath's."""
    from .seat import process_start
    deadline = time.monotonic() + REACH_SECONDS
    while True:
        if process_start(pid) != start:
            return None
        try:
            before = _environment(pid)
            first = _identity(f'/proc/{pid}/exe')
            cwd = os.readlink(f'/proc/{pid}/cwd')
            after = _environment(pid)
            second = _identity(f'/proc/{pid}/exe')
        except OSError:
            before = None  # mid-exec, or ended: the start check says which
        if before and before == after and first == second:
            found = resolve('sh', before.get('PATH', os.defpath), cwd)  # as the window's shell resolves its 'sh'
            shell = _identity(_executed_file(found)) if found is not None else None
            if (process_start(pid) == start and first in (shell, gate)
                    and os.readlink(f'/proc/{pid}/cwd') == cwd and _identity(f'/proc/{pid}/exe') == first):
                return first, before, cwd, found
        elif process_start(pid) != start:
            return None
        if time.monotonic() >= deadline:
            return None
        time.sleep(REACH_POLL)


def record(seat, pane, launched, interpreter, command):
    """Record this launch's route before its 'go', from ``command``: the exact gate command bytes the launch wrote,
    whole. Best effort: any stage that cannot be resolved records nothing, the start goes on, and a proof that needs
    the route refuses rather than wait."""
    from . import key_launch, start_gate
    target = seat.trusted / FILE
    try:
        target.unlink(missing_ok=True)  # never leave an earlier launch's route beside this one
        pid = pane.pid
        parsed = start_gate._command(command)
        if parsed is None or not os.path.isabs(interpreter):
            return None
        words, environment, _ = parsed
        gate = _identity(interpreter)
        reached = _reached(pid, launched.start, gate)
        if reached is None:
            return None  # it never became this launch's shell or gate in time: nothing is taken
        current, own, cwd, shell = reached
        env = resolve(words[0], _gate_path(environment, own), cwd)  # as the gate's own execvp of its first word
        if shell is None or env is None:
            return None
        stages = [_stage('shell', _executed_file(shell)), _stage('gate', interpreter),
                  _stage('env', _executed_file(env))]
        argv = list(launched.argv)
        if key_launch.inner(argv) != argv:
            if not os.path.isabs(argv[0]):
                return None
            stages.append(_stage('key-launcher', argv[0]))  # the key launcher's own interpreter, as the launch names it
        from .seat import process_start
        if process_start(pid) != launched.start or _identity(f'/proc/{pid}/exe') not in (stages[0]['file'], gate):
            return None  # bracketed: the same process, still this launch's shell or gate
        data = dict(version=VERSION, launch=_launch_identity(launched), stages=stages)
        durable.replace_file(target, json.dumps(data, sort_keys=True) + '\n')
        return data
    except (OSError, ValueError, TypeError, AttributeError, IndexError):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def load(seat, launched):
    """{(device, inode): role} for exactly this launch's recorded route, or None where it is absent, unreadable or
    another launch's."""
    try:
        with open(seat.trusted / FILE, 'rb') as handle:
            data = json.loads(handle.read(LIMIT + 1)[:LIMIT])
        if (not isinstance(data, dict) or data.get('version') != VERSION
                or data.get('launch') != _launch_identity(launched) or not isinstance(data.get('stages'), list)):
            return None
        stages = {}
        for stage in data['stages']:
            file = stage.get('file') if isinstance(stage, dict) else None
            if (not isinstance(file, list) or len(file) != 2 or not all(type(item) is int for item in file)
                    or not isinstance(stage.get('role'), str)):
                return None
            stages.setdefault(tuple(file), stage['role'])
        return stages
    except (OSError, ValueError, TypeError, AttributeError):
        return None
