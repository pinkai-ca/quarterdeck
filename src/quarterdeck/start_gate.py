"""The gate a seat's window runs first (F1): it waits for its attempt's one decision, and becomes the program only on
that attempt's exact 'go'.

Run as ``python -I start_gate.py <attempt folder>``, from the launch script tmux runs: its arguments carry no text of
the seat, and it prints nothing. It waits for ``decision`` in its attempt's folder (start_attempt), read without
following a link. On 'go' it checks every fact again: the decision names this attempt; its own pid and start ticks;
its own pane ($TMUX_PANE); the boot; and the launch record on file, by its identity (pane, pid, start, time), which
qd's own updates of a live record in place never change. The digest in 'go' is evidence only. Then it removes the command file, drops
any input typed into its terminal so far, and execs the command, in this same process. On 'cancel', a mismatch, a
missing attempt folder or decision, or anything it cannot read, it removes the command file too, exits and starts
nothing. If no decision comes within its limit, it first tries to make 'cancel' itself; if 'go' won meanwhile, it
checks and goes, or exits.

The command file holds the exec's words, a JSON list; or an object with those ``words`` and an ``environment``, which
maps a variable's name to its value, set in this process before the exec, or to null, removed from it. That is how a
launcher's own values reach its program without passing through tmux or any command line: an unjailed seat's proxy
settings (jail_environment.PROXY), which may hold a user and password. The gate prints none of it. When the command carries executable evidence, the gate rechecks it
against the launch PATH and directory just before exec.

Standard library only, and no import of the framework: it runs before anything of the seat's program exists.
"""
import json
import os
import secrets
import shutil
import stat
import sys
import time

LIMIT_SECONDS = 120.0
POLL_SECONDS = 0.05
READ_LIMIT = 64 * 1024 * 1024  # the command and the launch record hold the argv, a brief and an opening


def _read(path, limit=READ_LIMIT):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    try:
        data = b''
        while len(data) <= limit:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                return data
            data += chunk
        raise OSError('too large')
    finally:
        os.close(descriptor)


def _decision(folder):
    raw = _read(os.path.join(folder, 'decision'), 64 * 1024)
    if raw is None:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get('version') != 1 or data.get('word') not in ('go', 'cancel'):
        raise ValueError('not a decision')
    return data


def _cancel(folder):
    """Make 'cancel', unless a decision exists: the first linked wins, as start_attempt.Attempt.decide."""
    own = os.path.join(folder, '.cancel-' + secrets.token_hex(8))
    data = (json.dumps(dict(version=1, word='cancel', attempt=os.path.basename(folder)), sort_keys=True) + '\n').encode()
    descriptor = os.open(own, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(descriptor, data)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    try:
        os.link(own, os.path.join(folder, 'decision'), follow_symlinks=False)
    except FileExistsError:
        pass
    finally:
        os.unlink(own)


def _drop(folder):
    """The command file goes whenever the gate will not exec it: it may hold a launcher's values."""
    try:
        os.unlink(os.path.join(folder, 'command'))
    except OSError:
        pass


def _command(raw):
    """The words and the environment of a command file, or None when it is not one of its two forms."""
    data = json.loads(raw)
    environment = {}
    executable = None
    if isinstance(data, dict):
        if (set(data) - {'words', 'environment', 'executable'} or 'words' not in data
                or not isinstance(data.get('environment', {}), dict)):
            return None
        environment = data.get('environment', {})
        executable = data.get('executable')
        if executable is not None and not (
                isinstance(executable, dict) and set(executable) == {'program', 'path', 'identity'}
                and isinstance(executable['program'], str) and isinstance(executable['path'], str)
                and isinstance(executable['identity'], list) and len(executable['identity']) == 6):
            return None
        if not all(isinstance(name, str) and name and '=' not in name and '\0' not in name
                   and (value is None or (isinstance(value, str) and '\0' not in value))
                   for name, value in environment.items()):
            return None
        data = data['words']
    if not isinstance(data, list) or not data or not all(isinstance(word, str) for word in data):
        return None
    return data, environment, executable


def program_identity(program, path, cwd):
    """The selected entry and its resolved regular file, with stat identity."""
    if os.sep in program:
        candidate = shutil.which(os.path.join(cwd, program))
    else:
        search = os.pathsep.join(os.path.join(cwd, part) for part in path.split(os.pathsep))
        candidate = shutil.which(program, path=search)
    if candidate is None:
        return None
    try:
        selected = os.path.abspath(candidate)
        resolved = os.path.realpath(selected, strict=True)
        info = os.stat(resolved)
        if stat.S_ISREG(info.st_mode):
            return selected, resolved, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    except (OSError, ValueError):
        return None
    return None


def _start_ticks(pid):
    with open('/proc/%d/stat' % pid) as stat:
        return stat.read().rsplit(')', 1)[1].split()[19]


def _boot():
    with open('/proc/sys/kernel/random/boot_id') as boot:
        return boot.read().strip()


def _goes(folder, made):
    """Every fact of this attempt's 'go' checked again, by this process itself."""
    trusted = os.path.dirname(os.path.dirname(folder))  # runtime/trusted/<seat>/attempts/<id>
    raw = _read(os.path.join(trusted, 'launch.json'))
    launch = json.loads(raw) if raw is not None else None
    return (made.get('word') == 'go' and made.get('attempt') == os.path.basename(folder)
            and made.get('pid') == os.getpid() and made.get('start') == _start_ticks(os.getpid())
            and made.get('pane') == os.environ.get('TMUX_PANE') and made.get('boot') == _boot()
            and isinstance(launch, dict) and made.get('at') is not None
            and all(launch.get(key) == made.get(key) for key in ('pane', 'pid', 'start', 'at')))


PRIVATE_ROOT, PRIVATE_NAMES, VERDICTS = 'QD_PRIVATE_ROOT', 'QD_PRIVATE_NAMES', '.qd-private-verdicts'


def _contained(value, root):
    if not value or not os.path.isabs(value):
        return False
    real_root = os.path.realpath(root)
    return all(os.path.commonpath([candidate, real_root]) == real_root and candidate != real_root
               for candidate in (os.path.normpath(value), os.path.realpath(value)))


JAIL_LAUNCHER = ['-I', '-m', 'quarterdeck.jail_environment']  # sandbox._ENVIRONMENT_LAUNCHER, before every jail


def _env_words(words, effective):
    """The leading ``env`` words (-i, -u NAME, NAME=VALUE) applied in order; the index of the command they run."""
    if not words or os.path.basename(words[0]) != 'env':
        return 0
    index = 1
    while index < len(words):
        word = words[index]
        if word == '-i':
            effective.clear()
            index += 1
        elif word == '-u' and index + 1 < len(words):
            effective.pop(words[index + 1], None)
            index += 2
        elif '=' in word and not word.startswith('=') and os.sep not in word.partition('=')[0]:
            name, _, value = word.partition('=')
            effective[name] = value
            index += 1
        else:
            break
    return index


def _jail(command):
    """bwrap's own options when ``command`` is the jail's launcher (sandbox.command): directly before bwrap, or before
    the endpoint relay's launcher and then bwrap. None for an unjailed command; False for a launcher of another shape."""
    if command and os.path.basename(command[0]) == 'bwrap':  # a jail with no launcher before it
        return command[1:command.index('--', 1)] if '--' in command[1:] else False
    if command[1:4] != JAIL_LAUNCHER:
        return None
    if '--' not in command:
        return False
    after = command[command.index('--') + 1:]
    if after and os.path.basename(after[0]) != 'bwrap':  # the endpoint relay's launcher comes first
        if '--' not in after:
            return False
        after = after[after.index('--') + 1:]
    if not after or os.path.basename(after[0]) != 'bwrap' or '--' not in after[1:]:
        return False
    options = after[1:]
    return options[:options.index('--')]  # bwrap's own: the child command after its '--' is never read


def effective_environment(words, environ):
    """The environment the program will start with, and the folders its jail mounts fresh: this process's, then the
    leading ``env`` words, then, for a jailed seat, bwrap's own options in order (--clearenv, --setenv NAME VALUE,
    --unsetenv NAME, and each --tmpfs folder), read up to bwrap's '--' and never into the program's own words. None
    when the launch has a jail launcher of a shape this gate does not know."""
    effective = dict(environ)
    command = words[_env_words(words, effective):]
    options = _jail(command)
    if options is None:
        return effective, ()
    if options is False:
        return None
    fresh = []
    at = 0
    while at < len(options):
        option = options[at]
        if option == '--clearenv':
            effective.clear()
            at += 1
        elif option == '--setenv' and at + 2 < len(options):
            effective[options[at + 1]] = options[at + 2]
            at += 3
        elif option == '--unsetenv' and at + 1 < len(options):
            effective.pop(options[at + 1], None)
            at += 2
        elif option == '--tmpfs' and at + 1 < len(options):
            fresh.append(options[at + 1])
            at += 2
        else:
            at += 1
    return effective, tuple(fresh)


def _fresh_inside(value, fresh):
    """A path inside a folder the jail mounts as a fresh, empty tmpfs of its own (its /run, holding the jail's own
    XDG_RUNTIME_DIR): private by the jail, though not under the scratch."""
    if not value or not os.path.isabs(value):
        return False
    path = os.path.normpath(value)
    return any(os.path.commonpath([path, os.path.normpath(folder)]) == os.path.normpath(folder)
               for folder in fresh if os.path.isabs(folder))


def private_verdict(words, environ):
    """None outside a throwaway's private roots (every crew seat: nothing is judged). Inside one: 'private' where the
    program's HOME is set and inside the scratch root and every other private name it keeps is too, or, in a jail,
    inside one of that jail's own fresh tmpfs folders; else 'not private'. The same rule as
    version_reading.private_verdict, with the jail's own folders added."""
    root, listed = environ.get(PRIVATE_ROOT), environ.get(PRIVATE_NAMES)
    if not root or not listed:
        return None
    read = effective_environment(words, environ)
    if read is None:
        return 'not private'  # a launch this gate cannot read is never taken as private
    effective, fresh = read
    if not _contained(effective.get('HOME'), root):
        return 'not private'
    for name in listed.split(':'):
        if name in effective and not (_contained(effective[name], root) or _fresh_inside(effective[name], fresh)):
            return 'not private'
    return 'private'


def _record(root, verdict):
    folder = os.path.join(root, VERDICTS)
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    except OSError:
        return
    try:
        if os.path.isdir(folder) and not os.path.islink(folder):
            name = f'launch-{verdict.replace(" ", "-")}-{os.getpid()}-{secrets.token_hex(4)}'
            os.close(os.open(os.path.join(folder, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    except OSError:
        return


def main(argv):
    if len(argv) != 1:
        return 5
    folder = argv[0]
    deadline = time.monotonic() + LIMIT_SECONDS
    try:
        made = _decision(folder)
        while made is None:
            if not os.path.isdir(folder):
                return 4  # its attempt is gone: never start
            if time.monotonic() >= deadline:
                _cancel(folder)  # its own limit: cancel first, then read what won
                made = _decision(folder)
                break
            time.sleep(POLL_SECONDS)
            made = _decision(folder)
        if made is None or not _goes(folder, made):
            _drop(folder)
            return 3
        raw = _read(os.path.join(folder, 'command'))
        os.unlink(os.path.join(folder, 'command'))
        command = _command(raw)
        if command is None:
            return 3
        words, environment, executable = command
    except Exception:
        _drop(folder)
        return 3  # anything it cannot read or check: it starts nothing
    try:
        import termios
        termios.tcflush(0, termios.TCIFLUSH)  # nothing typed before 'go' reaches the program
    except Exception:
        pass
    for name, value in environment.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    verdict = private_verdict(words, os.environ)
    if verdict is not None:
        _record(os.environ[PRIVATE_ROOT], verdict)
        if verdict != 'private':  # judged before the program runs: it never starts outside its private roots
            print('The program would not run in its private home. The program did not start.', file=sys.stderr)
            return 125
    try:
        if executable is not None and program_identity(executable['program'], executable['path'], os.getcwd()
                                                       ) != tuple(executable['identity']):
            print('The executable changed after its version was read. The program did not start.', file=sys.stderr)
            return 126
        os.execvp(words[0], words)
    except OSError:
        return 127  # the command could not be started: nothing else is tried
    return 127


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
