"""The only module that runs tmux.

Every target is a pane id (``%12``), never a name or a title: names are display, and the
programs rewrite titles themselves (law: identity).
"""

from __future__ import annotations

import errno
import itertools
import os
import re
import secrets
import shlex
import stat
import subprocess
import time
from collections.abc import Set
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from .tmux_socket import Namespace, NamespaceBusy, NamespacePathTooLong, OwnedSocket, OwnershipError, ShutdownPending
from .tmux_socket import OWNER, locked, private_endpoint

HISTORY_LINES = 50_000
SHIP_SOCKET = ("tmux", "server")  # under the ship's runtime: the ship's own server, never tmux's default
SOCKET_LIMIT = 108  # bytes in a Unix socket's path (sun_path), its terminating NUL included
CUTOVER = "qd down, then qd up, moves it to its own; the default server itself is left running"
SHUTDOWN_WAIT = 10.0  # seconds a private server may take to end after its kill-server on a loaded machine
TERM_AFTER = 3.0  # then its own recorded server, identity proved again, is asked once to end by its pid

_SHORT_STOCK_STATUS_LEFT = ("3.0", "3.0a", "3.1", "3.1a", "3.1b", "3.1c")
_BOUNDED_STATUS_LEFT = "[#{=7:session_name}] "
_STATUS_LEFT_MARKER = "@qd-status-left"
# show-options quotes the whole value. Both branches of the write stamp's conditional are empty.
_STAMPED_STATUS_LEFT = re.compile(r'"#\{\?qd-status-left-[0-9]+-[0-9a-f]{16},,\}'
                                  + re.escape(_BOUNDED_STATUS_LEFT) + '"')
# Complete indexed output of `show-options -g status-format` for the upstream defaults.
# Compare the whole array so extra, missing, empty and changed rows all count as custom.
_STOCK_STATUS_ROWS = {
    **dict.fromkeys(("3.0", "3.0a"), "54d193395e0ee1df1ed30a8474022d6b3445f50f9fb36c732d70c9a0742022de"),
    **dict.fromkeys(("3.1", "3.1a", "3.1b", "3.1c", "3.2", "3.2a"),
                    "876aeafc37dc29e48b59835a9b085cdac5b8b19a72527067208d8fdd67878d69"),
    **dict.fromkeys(("3.3", "3.3a", "3.4", "3.5", "3.5a"),
                    "337d9e436ce92305bd0d82d052ea575b47c2a0709336e8b63be4711835fe917c"),
    **dict.fromkeys(("3.6", "3.6a"), "b120a305db1b9b763088e72ce23b1481632581ca187973bef08351b90ecadd97"),
}
# How long one tmux client command to a private server may go unanswered. A stopped (SIGSTOP) or hung server accepts
# the client's connection and never replies, so without a bound the client, and the namespace lock held around it,
# would wait forever. A healthy private server answers in milliseconds even under the suite's four test slots; the
# namespace lock already treats a holder still there after EXCLUSIVE_WAIT (2 s) as stuck, and this bound is five times
# that, so no healthy command on a busy machine reaches it.
PRIVATE_COMMAND_WAIT = 10.0


def socket_bytes(path) -> int:
    """A socket path's length as the kernel counts it: its bytes (UTF-8 here) and the terminating NUL."""
    return len(os.fsencode(path)) + 1


def check_socket_length(path, what: str) -> None:
    if socket_bytes(path) > SOCKET_LIMIT:
        raise TmuxError(f"{what} {path} would be {socket_bytes(path)} bytes with its terminating NUL, and a socket's "
                        f"path holds {SOCKET_LIMIT}; nothing was started: move the ship to a shorter folder")


class TmuxError(Exception):
    pass


class TmuxNoServer(TmuxError):
    """A session listing confirmed that no server is listening."""


class TmuxFormatError(TmuxError):
    """A line tmux printed for one of qd's formats that is not in that format; the line is in the message."""


class PrivateTmuxError(TmuxError):
    """Private ownership or lock uncertainty is never evidence of a missing server/pane."""


class PrivateTmuxPathTooLong(TmuxError):
    """The private endpoint could not fit in the kernel's socket address."""


class PrivateNamespaceBusy(PrivateTmuxError):
    """A private observer's transport command refused for one try by an exclusive operation of the namespace
    (tmux_socket.NamespaceBusy): transient, the server and its panes untouched."""


class TmuxUnanswered(PrivateTmuxError):
    """A private server that did not answer one client command within PRIVATE_COMMAND_WAIT: stopped or hung, never
    evidence that it is gone. The client, this process's own child, is ended; the server is not signalled."""


@dataclass(frozen=True)
class SessionIdentity:
    id: str
    token: str


@dataclass(frozen=True)
class SessionDetails:
    created_at: datetime
    attached: bool


@dataclass(frozen=True)
class Pane:
    id: str
    session: str
    window: str
    pid: int
    width: int
    height: int
    in_mode: bool
    dead: bool
    exit_status: int | None
    dead_time: int | None = None  # when the pane's program died, in whole seconds since the epoch, as tmux reports it
    dead_signal: int | None = None

    @property
    def died_at(self) -> datetime | None:
        try:
            return datetime.fromtimestamp(self.dead_time).astimezone() if self.dead_time is not None else None
        except (OverflowError, OSError, ValueError):
            return None


@dataclass(frozen=True)
class ControlFrame:
    """A styled control frame and terminal cursor visibility from the same pane queue."""

    pane: Pane
    text: str
    cursor_visible: bool
    # The terminal cursor's cell, 0-based (column, row) on the visible screen, read in the same bracket.
    cursor: tuple[int, int] | None = None


@dataclass(frozen=True)
class WindowGeometry:
    server: int
    session: str
    window: str
    pane: str
    pid: int
    width: int
    height: int
    sizing: str = ''  # empty means the option is inherited

    @property
    def binding(self) -> tuple:
        return self.server, self.session, self.window, self.pane, self.pid


@dataclass(frozen=True)
class SessionView:
    """One reading of a session, for showing a window there: what it shows, who is scrolling, when its clients last typed."""

    windows: dict[str, tuple[bool, int, int]]  # window id -> (active, width, height)
    pane_windows: dict[str, str]  # pane id -> its window id
    scrolling: bool  # some pane of the session is in a mode (copy or view): a human is reading back
    inputs: tuple[int, ...]  # each attached client's last input, epoch seconds

    @property
    def active(self) -> str | None:
        return next((ident for ident, (active, _, _) in self.windows.items() if active), None)


_FORMAT = "\t".join(
    [
        "#{pane_id}",
        "#{session_name}",
        "#{window_name}",
        "#{pane_pid}",
        "#{pane_width}",
        "#{pane_height}",
        "#{pane_in_mode}",
        "#{pane_dead}",
        "#{pane_dead_status}",
        "#{pane_dead_time}",
        "#{pane_dead_signal}",
    ]
)


def _session(name: str) -> str:
    """An exact session target: tmux matches a bare name by prefix."""
    return f"={name}:"


def _parse(line: str) -> Pane:
    try:
        fields = line.split("\t")
        signal = fields.pop() if len(fields) == 11 else ""
        died = fields.pop() if len(fields) == 10 else ""  # a nine-field line is the format before the death time
        id_, session, window, pid, width, height, in_mode, dead, status = fields
        return Pane(id=id_, session=session, window=window, pid=int(pid), width=int(width), height=int(height),
                    in_mode=in_mode == "1", dead=dead == "1", exit_status=int(status) if status else None,
                    dead_time=int(died) if died else None,
                    dead_signal=(int(signal) or None) if signal else None)
    except ValueError:
        raise TmuxFormatError(f"tmux printed a pane line not in qd's pane format: {line!r}") from None


def _identity(line: str, pane_id: str) -> Pane | None:
    """One pane's identity line: tmux prints every field empty for a pane gone, which reads as gone.

    A non-empty line with no tab, or one whose fields do not parse, is not qd's format: it raises with the
    line, and never reads as a pane gone, which would bring a live seat down in qd's eyes.
    """
    if line.partition("\t")[0] == "" and set(line) <= {"\t"}:
        return None
    pane = _parse(line)
    return pane if pane.id == pane_id else None


def _transport(args):
    """Only known endpoint-neutral transport queues share a namespace stability lock."""
    commands = {'list-sessions', 'list-panes', 'list-windows', 'list-clients',
                'display-message', 'capture-pane', 'show-option', 'show-options', 'show-environment',
                'load-buffer', 'paste-buffer', 'send-keys'}
    command = True
    for arg in args:
        if command:
            if arg not in commands:
                return False
            command = False
        elif arg == ';':
            command = True
        elif ';' in arg or '#(' in arg:
            return False
    return not command


def ship_socket(ship) -> Path:
    """The ship's own server: a fixed path under its runtime, so qd finds it from the ship folder alone."""
    return Path(ship.runtime).joinpath(*SHIP_SOCKET)


def _check_socket_path(path: Path, *, create: bool) -> None:
    """Refuse a socket place qd did not make for this user: a link, another owner, open to others, too long to start.

    Nothing found is changed or removed; only a missing folder is made, and only when the server is to start,
    which is also when the path's length is refused: no server can be listening on a path too long for one.
    """
    folder = path.parent
    if create:
        check_socket_length(path, "the ship's tmux socket")
        folder.parent.mkdir(parents=True, exist_ok=True)
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            pass
    check_private_folder(folder)
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(entry.st_mode) or entry.st_uid != os.getuid():
        raise TmuxError(f"{path} is not this user's socket; qd changes nothing of it: move it aside")


def check_private_folder(folder: Path) -> None:
    """A folder of this user's alone, as qd made it: no link, this user's, mode 700. Missing is fine."""
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise TmuxError(f"{folder} is not a plain folder; qd keeps its tmux sockets only in a folder of its own")
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise TmuxError(f"{folder} belongs to another user or is open to others (mode {stat.S_IMODE(info.st_mode):o}); "
                        "qd changes nothing of it: make it this user's, mode 700, or move it aside")


def _user_socket(path: Path) -> bool:
    try:
        info = path.lstat()
    except (OSError, ValueError):
        return False
    return stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid()


def _default_sockets() -> list[Path]:
    """Where tmux's default server is for this process, as tmux itself finds it: the socket TMUX names, and
    the default socket under TMUX_TMPDIR, or /tmp when that is unset."""
    found = []
    if inherited := os.environ.get("TMUX", "").split(",")[0]:
        found.append(Path(inherited))
    found.append(Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}" / "default")
    sockets = []
    for path in found:
        if _user_socket(path) and path not in sockets:
            sockets.append(path)
    return sockets


def ship_sessions(tmux: "Tmux", ship) -> list[str]:
    """This ship's sessions on a server: a title the ship declares, whose QD_SHIP is this ship's folder."""
    try:
        titles = tmux.sessions()
    except TmuxError:
        return []
    return [title for title in (s.title for s in ship.sessions.values())
            if title in titles and tmux.session_environment(title, "QD_SHIP") == str(ship.folder)]


RUNTIME_DIR = 'XDG_RUNTIME_DIR'
# What systemd-run --user reaches the user's manager by: its private socket under the runtime folder, or the bus.
MANAGER_VARIABLES = (RUNTIME_DIR, 'DBUS_SESSION_BUS_ADDRESS')


def _manager_reach(env):
    """The environment systemd-run --user runs with, and the env(1) words that give tmux back its declared one.

    systemd-run reaches the manager under $XDG_RUNTIME_DIR, and falls back to the session bus only where that is unset
    (systemd 259). A server declared with a runtime folder other than the caller's, such as the release check's private
    home, could not reach it: its probe and its scope run with the caller's own manager variables, and after the
    scope's '--' env(1) sets each declared value back, or unsets one the declaration does not have, so the server's
    process and global environment are exactly the declared ones and none of the caller's bus details leaks into it.
    Equal folders, an undeclared environment or a caller without one are left exactly as declared."""
    if env is None:
        return env, ()
    own, declared = os.environ.get(RUNTIME_DIR), env.get(RUNTIME_DIR)
    if not own or declared is None or declared == own:
        return env, ()
    manager = dict(env)
    for name in MANAGER_VARIABLES:
        if name in os.environ:
            manager[name] = os.environ[name]
        else:
            manager.pop(name, None)  # never one the caller does not have
    changed = [name for name in MANAGER_VARIABLES if manager.get(name) != env.get(name)]
    unset = [word for name in changed if name not in env for word in ('-u', name)]
    return manager, (*unset, *(f'{name}={env[name]}' for name in changed if name in env))

class Tmux:
    """A tmux server: a ship's own by its socket, or an owned absolute endpoint in tests.

    ``ship=True`` marks a ship's server: the commands name its socket with ``-S`` and keep the
    person's tmux configuration. ``legacy`` names the default server a ship ran on before it had
    its own; qd reaches that one only to read, to bring down and to finish what runs there, and
    never starts or stops it (``-N``).
    """

    def __init__(self, socket: str | None = None, *, _owned=None, ship: bool = False, legacy: bool = False,
                 name: str | None = None, command_timeout: float | None = None, _environment=None):
        self.socket = socket
        self.name = name  # the ship's, for its own server's scope
        self._runner = subprocess.run  # every command of _run goes through it
        self.started_server = None  # where this object started the ship's own server, once it has
        self._buffers = itertools.count()
        self._owned = _owned
        self._environment = _environment
        self.held = None
        self.found_gone = False  # its own private server was already ending when the close came
        self._closed = False
        # Called as birth_report(owned, held) right after this creator records its server's birth, under both
        # namespace locks: a temporary drydock's report to the test parent that started it (drill.BirthReport). Never
        # set anywhere else; a report that fails or is not confirmed fails the start.
        self.birth_report = None
        self.ship = ship or legacy
        self.legacy = legacy
        self.command_timeout = command_timeout

    @property
    def _private(self) -> bool:
        return bool(self.socket and Path(self.socket).is_absolute()) and not self.ship

    @classmethod
    def private(cls, fallback: Path, *, use_environment: bool = True,
                environment: dict[str, str] | None = None) -> "Tmux":
        """A creator-owned namespace under TMUX_TMPDIR or the supplied directory.

        With use_environment off, always use the supplied directory and size for the root endpoint.
        An explicit client environment also sets what this server inherits at birth.
        """
        try:
            owned = OwnedSocket(Namespace(fallback, use_environment=use_environment), root_owner=True)
            return cls(str(owned.path), _owned=owned, _environment=None if environment is None else environment.copy())
        except NamespacePathTooLong as error:
            raise PrivateTmuxPathTooLong(str(error)) from error
        except (OSError, OwnershipError) as error:
            raise TmuxError(str(error)) from error

    def private_peer(self, suffix='-replacement') -> "Tmux":
        if self._owned is None or self._closed:
            raise TmuxError('only a private namespace creator may delegate a peer')
        try:
            owned = OwnedSocket(self._owned.namespace, suffix)
            peer = Tmux(str(owned.path), _owned=owned)
            peer.birth_report = self.birth_report  # a delegated peer's birth is reported as its creator's is
            return peer
        except OwnershipError as error:
            raise TmuxError(str(error)) from error

    def attach_argv(self, session: str) -> list[str]:
        """The words that attach a person's terminal to ``session`` on this server."""
        address = ['-S' if Path(self.socket).is_absolute() else '-L', self.socket] if self.socket else []
        if self.socket and Path(self.socket).is_absolute() and not (self.ship and not self.legacy):
            address += ['-N']
        return ['tmux', *address, 'attach-session', '-t', _session(session)]

    def attach_command(self, session: str) -> str:
        return shlex.join(self.attach_argv(session))

    @classmethod
    def for_ship(cls, ship, *, strict: bool = False, command_timeout: float | None = None) -> "Tmux":
        """The server a ship runs on, chosen explicitly and never through TMUX.

        - Its own: the socket under its runtime, whenever that holds the ship's sessions or no other
          server does.
        - tmux's default server, while that holds the ship's sessions and its own holds none: a ship not
          moved yet keeps running there, and says so, until one ``qd down`` and ``qd up``.
        - ``QD_TMUX_SOCKET`` naming another path is honoured only for a creator's private namespace (the
          tests and the drill), or for the server that holds this ship's sessions while its own holds none,
          which is what a seat launched before the move is told. Anything else is refused by name: qd never
          runs one ship on another's server.

        Strict readings carry probe failures back to the caller instead of treating them as an empty server.
        """
        def holds(candidate: Tmux) -> bool:
            if strict:
                titles = {session.title for session in ship.sessions.values()}
                return bool(candidate.session_details(titles, owner=str(ship.folder)))
            return bool(ship_sessions(candidate, ship))

        own = ship_socket(ship)
        _check_socket_path(own, create=False)
        server = cls(str(own), ship=True, name=getattr(ship, 'name', None), command_timeout=command_timeout)
        named = os.environ.get("QD_TMUX_SOCKET")
        if named and named != str(own):
            if private_endpoint(named):
                return cls(named, command_timeout=command_timeout)
            if Path(named).is_absolute() and _user_socket(Path(named)):
                old = cls(named, legacy=True, command_timeout=command_timeout)
                if holds(old) and not (own.exists() and holds(server)):
                    return old
            raise TmuxError(f"QD_TMUX_SOCKET names {named}, which is not this ship's server {own}, not a private "
                            "test server and not a server holding this ship's sessions; qd will not run this ship "
                            "there. Unset QD_TMUX_SOCKET, or run qd for this ship outside another ship's seat")
        if own.exists() and holds(server):
            return server  # moved: the default server is not read again on every call
        for old in cls.defaults(own):
            old.command_timeout = command_timeout
            if holds(old):
                return old
        return server

    def launchable(self) -> None:
        """Refuse, before anything of a launch is made, a ship server whose socket could never be started."""
        if self.ship and not self.legacy:
            check_socket_length(self.socket, "the ship's tmux socket")
            _check_socket_path(Path(self.socket), create=False)

    @classmethod
    def defaults(cls, own: Path) -> list["Tmux"]:
        """tmux's default servers, each reached by its explicit path and never started (``-N``)."""
        return [cls(str(path), legacy=True) for path in _default_sockets() if path != own]

    def split(self, ship) -> list[str]:
        """This ship's sessions on a default server while the ship's own server also holds some: a ship in two places."""
        if not self.ship or self.legacy:
            return []
        return [f"{title} on {old.socket}" for old in Tmux.defaults(Path(self.socket)) for title in ship_sessions(old, ship)]

    def run(self, *args: str, stdin: str | None = None) -> str:
        if self._private and self._owned is None and not _transport(args):
            raise PrivateTmuxError('private observer generic commands require the typed session/door API')
        return self._invoke(*args, stdin=stdin)

    def _invoke(self, *args: str, stdin: str | None = None) -> str:
        """Validated dispatcher for typed operations; generic observers use transport only."""
        if self.ship and not self.legacy and args and args[0] == 'new-session':
            _check_socket_path(Path(self.socket), create=True)
        if self._private:
            try:
                if self._closed:
                    raise OwnershipError('private namespace is closed')
                if not args or args[0].startswith('-'):
                    raise OwnershipError('private transport requires a native command, not address options')
                if self._owned is None and args[0] in ('kill-server', 'start-server'):
                    raise OwnershipError('private observer has no server startup or cleanup authority')
                with locked(self.socket, self._owned.namespace if self._owned else None,
                            exclusive=not _transport(args)) as held:
                    start = False
                    if self._owned:
                        if str(self._owned.path) != self.socket:
                            raise OwnershipError('private transport binding changed; retained')
                        present = self._owned.current(held)
                        if args[0] == 'new-session' and (not present or self._owned.ended()):
                            if not self._owned.ended():
                                raise OwnershipError('prior private server still running; retained')
                            self._remove_ended(held)
                            self._owned.reset()
                            start = True
                    # Keep a private server available to bound observers between sessions.
                    # Its creator, rather than the last session, ends this server lifetime.
                    command = (*args, ';', 'set-option', '-s', 'exit-empty', 'off') if start else args
                    result = self._run(*command, stdin=stdin, start=start)
                    if start:
                        self._owned.record(held, lambda: self._run('display-message', '-p', '#{pid}', ';',
                                                                 'show-environment', '-g', OWNER))
                        if self.birth_report is not None:
                            self.birth_report(self._owned, held)  # still under both locks, its birth verified
                    return result
            except NamespaceBusy as error:
                raise PrivateNamespaceBusy(str(error)) from error
            except (OSError, ValueError, OwnershipError) as error:
                raise PrivateTmuxError(str(error)) from error
        return self._run(*args, stdin=stdin)

    def _run(self, *args, stdin=None, start=False):
        if self.ship:
            address = ['-S', self.socket] + (['-N'] if self.legacy or self.command_timeout is not None else [])
        elif self._private:
            address = ['-S', self.socket, '-f', '/dev/null'] + ([] if start else ['-N'])
        else:
            address = ['-L', self.socket] if self.socket else []
        # -u: a client without a UTF-8 locale prints a format's tabs as "_"; -u keeps them whatever the locale.
        command = ['tmux', '-u', *address, *args]
        env = self._environment
        if start:
            env = {**(os.environ if env is None else env), OWNER: self._owned.nonce}
            from .servicectl import in_service_scope
            if in_service_scope():
                command, env = self._in_own_scope(command, env)
        if self.ship and not self.legacy and args and args[0] == 'new-session':
            # The ship's own server starts, and tmux copies a client's desktop variables into each new session, from
            # a declared environment, never the caller's: every seat it runs inherits it.
            from .jail_environment import unjailed_environment
            env = unjailed_environment(os.environ)
            if self._answers(env):
                # The server can disappear between the read and the client. Never let that race create
                # the replacement in the service's scope.
                if '-N' not in address:
                    command = ['tmux', '-u', *address, '-N', *args]
            else:
                command, env = self._in_own_scope(command, env)
        bound = self.command_timeout if self.command_timeout is not None else (PRIVATE_COMMAND_WAIT if self._private else None)
        try:
            done = self._runner(command, input=stdin, capture_output=True, text=True, env=env, timeout=bound)
        except subprocess.TimeoutExpired:
            server = 'private server' if self._private else 'server'
            raise TmuxUnanswered(f"tmux {args[0]}: {server} did not answer within {bound:g} s "
                                 "(stopped or hung); retained") from None
        if done.returncode:
            detail = done.stderr.strip()
            error = f"tmux {args[0]}: {detail or done.returncode}"
            if args[0] == "list-sessions" and done.returncode == 1 and self.socket and detail in (
                    "no server running", f"no server running on {self.socket}",
                    f"error connecting to {self.socket} ({os.strerror(errno.ENOENT)})",
                    f"error connecting to {self.socket} ({os.strerror(errno.ECONNREFUSED)})"):
                raise TmuxNoServer(error)
            raise TmuxError(error)
        return done.stdout

    def _answers(self, env) -> bool:
        """Whether the ship's own server already runs: only a new-session that starts it is given a scope. Bounded:
        a server that does not answer in time reads as not answering, and the new-session goes into a scope, which
        is harmless where a server does run (the client exits, and its scope with it)."""
        try:
            done = self._runner(['tmux', '-u', '-S', self.socket, '-N', 'list-sessions'], capture_output=True,
                                text=True, env=env, timeout=PRIVATE_COMMAND_WAIT)
        except subprocess.TimeoutExpired:
            return False
        return done.returncode == 0

    def _in_own_scope(self, command: list[str], env) -> tuple[list[str], dict | None]:
        """The ship's server is born in a transient systemd scope of its own, as the service is, never in its caller's
        (the service's own scope, or a person's pane): it belongs to neither, and outlives both. Where systemd-run or
        the user's manager cannot be reached, only an ordinary caller can supply the fallback scope. Returns the
        command and the environment it runs with: a server whose runtime folder is not the caller's asks for its
        scope with the caller's manager variables, and is still born with exactly its own (_manager_reach)."""
        import shutil
        from types import SimpleNamespace
        from .servicectl import in_service_scope, scope_unit, scoped
        manager, restore = _manager_reach(env)
        scope, why = scoped(SimpleNamespace(name=self.name or 'ship'),
                            manager, kind='tmux-server', run=self._runner)
        program = None
        if scope and restore:
            program = shutil.which('env', path=manager.get('PATH'))
            if program is None:
                scope, why = [], "env is absent, which gives the server its own runtime folder"
        if not scope and in_service_scope():
            raise TmuxError(f'tmux server needs a separate scope to keep seats out of the service scope: {why}')
        self.started_server = (f"tmux server started in its own scope {scope_unit(scope)}" if scope else
                               f"tmux server started in the caller's scope: {why}")
        if not scope:
            return command, env
        return [*scope, *((program, *restore) if restore else ()), *command], manager

    # -- sessions and windows ----------------------------------------------------------

    def running(self) -> bool:
        if self._closed:
            return False
        try:
            self.run("list-sessions")
        except PrivateTmuxError:
            raise
        except TmuxError:
            return False
        return True

    def sessions(self) -> list[str]:
        if not self.running():
            return []
        return self.run("list-sessions", "-F", "#{session_name}").splitlines()

    def session_details(self, titles: Set[str], *, owner: str | None = None) -> dict[str, SessionDetails] | None:
        """Read exact titles and their tmux metadata, or None when the server is absent.

        On a shared server, ownership also requires the session's declared QD_SHIP.
        """
        try:
            lines = self.run("list-sessions", "-F", "#{session_created}\t#{session_attached}\t#{session_name}")
        except TmuxNoServer:
            return None
        found = {}
        for line in lines.splitlines():
            fields = line.split("\t", 2)
            if len(fields) != 3 or not fields[2]:
                raise TmuxFormatError(f"tmux printed a session line not in qd's session format: {line!r}")
            created, attached, title = fields
            if title not in titles or (owner is not None and self.session_environment(title, "QD_SHIP", strict=True) != owner):
                continue
            try:
                if not (created.isascii() and created.isdigit() and attached.isascii() and attached.isdigit()):
                    raise ValueError
                found[title] = SessionDetails(datetime.fromtimestamp(int(created), timezone.utc), int(attached) > 0)
            except (ValueError, OverflowError, OSError):
                raise TmuxFormatError(f"tmux printed a session line not in qd's session format: {line!r}") from None
        return found

    def has_session(self, name: str) -> bool:
        return name in self.sessions()

    def new_session(self, name: str, env: dict[str, str] | None = None, *,
                    default_size: str | None = None) -> SessionIdentity:
        """A detached session, holding its history for days, with the ship in its environment.

        It opens on a placeholder window that the first seat replaces, because the
        history limit and any session default size must be set before a seat's window exists.
        """
        token = secrets.token_hex(16)
        ident = self._invoke("new-session", "-d", "-P", "-F", "#{session_id}", "-e", f"QD_SESSION_OWNER={token}",
                         "-s", name, "-n", "qd").strip()
        identity = SessionIdentity(ident, token)
        try:
            self._invoke("set-option", "-t", ident, "history-limit", str(HISTORY_LINES))
            self._invoke("set-option", "-t", ident, "renumber-windows", "on")
            if default_size is not None:
                self._invoke("set-option", "-t", ident, "default-size", default_size)
            for key, value in (env or {}).items():
                self._invoke("set-environment", "-t", ident, key, value)
        except BaseException:
            self.kill_session_id(identity)
            raise
        return identity

    def kill_session_id(self, identity: SessionIdentity) -> None:
        """A server restart can reuse IDs: both the ID and creation token must match."""
        if not self.running() or identity.id not in self.run("list-sessions", "-F", "#{session_id}").splitlines():
            return
        self._invoke("if-shell", "-F", "-t", identity.id, f"#{{==:#{{QD_SESSION_OWNER}},{identity.token}}}",
                 f"kill-session -t {identity.id}")

    def kill_session(self, name: str) -> None:
        self._invoke("kill-session", "-t", _session(name))

    def kill_server(self) -> None:
        if self.ship:
            raise TmuxError("qd never stops a ship's tmux server: qd down ends the ship's sessions, and the server with them")
        if self._private:
            if self._owned is None:
                raise TmuxError('a private transport binding grants no server cleanup authority')
            try:
                with locked(self.socket, self._owned.namespace) as held:
                    present = self._owned.current(held)
                    if present and not self._owned.ended():
                        guard = '#{&&:#{==:#{pid},%s},#{==:#{%s},%s}}' % (self._owned.pid, OWNER, self._owned.nonce)
                        try:
                            self._run('if-shell', '-F', guard, 'kill-server')
                        except TmuxUnanswered:
                            raise  # stopped or hung: held at once, nothing signalled
                        except TmuxError:
                            # A hold only while its own socket still takes a connection. Refused or gone, its own
                            # server is exiting (a kill-server it queued while stopped, say): its exit is waited
                            # for below, its proved-dead socket unlinked.
                            if not self._owned.ended() and self._owned.accepts(held):
                                raise
                            self.found_gone = True
                    self._remove_ended(held)
                return
            except (OSError, ValueError, OwnershipError) as error:
                raise TmuxError(str(error)) from error
        try:
            self.run("kill-server")
        except TmuxError:
            pass

    def _remove_ended(self, held):
        """Wait for this creator's own server to end and remove its proved-dead socket. A loaded machine may take
        seconds to finish a kill-server: the wait ends on the server's own exit, and after TERM_AFTER the recorded
        server, its identity proved again, is asked once to end by its pid. A server that still will not end within
        SHUTDOWN_WAIT is held with its reason, its socket retained."""
        started = time.monotonic()
        asked = False
        while True:
            try:
                self._owned.remove_dead(held)
                return
            except ShutdownPending:
                waited = time.monotonic() - started
                if waited >= SHUTDOWN_WAIT:
                    raise
                if not asked and waited >= TERM_AFTER:
                    asked = True
                    self._owned.terminate()
                time.sleep(.01)

    def close(self) -> bool:
        """Stop/remove only this creator's endpoint; unknown or peer state is retained visibly."""
        if self._closed:
            return True
        if self._owned is None:
            self.held = 'transport binding has no private cleanup authority'
            return False
        try:
            self.kill_server()
            if self._owned.root_owner:
                with locked(self.socket, self._owned.namespace) as held:
                    # A managed replacement may have arrived since shutdown completed.
                    self._owned.remove_dead(held)
                    self._owned.namespace.remove(held)
            self._owned.reset()
            self._closed = True
            return True
        except (OSError, TmuxError, OwnershipError, ValueError) as error:
            self.held = f'{error}; endpoint {self.socket}'
            return False
        except (KeyboardInterrupt, SystemExit) as error:
            self.held = f'private cleanup interrupted; endpoint retained at {self.socket}'
            error.add_note(self.held)
            raise

    def new_window(
        self, session: str, name: str, cwd: Path, command: list[str], env: dict[str, str] | None = None,
        *, retain_clean_exit: bool = False, window_size: tuple[int, int] | None = None,
    ) -> Pane:
        """Open ``command`` in a new window of ``session`` and retain failed exits, or all exits when requested.

        tmux runs the command through the user's login shell, whose profile resets PATH,
        so a PATH the program needs travels in the command itself, and every other
        variable in ``env`` reaches it as given. The command line is short: tmux refuses
        one over 16 KiB, so a seat's long command goes in a script the command names.

        A declared size stays manual. Otherwise, when a terminal is attached to the session,
        the window takes the size of the window in view before the command starts. Left to
        itself, tmux may take the size from the most recently active terminal in another session.
        """
        size = window_size if window_size is not None else self._watched_size(session)
        args = ["new-window", "-d", "-P", "-F", _FORMAT, "-t", _session(session), "-n", name, "-c", str(cwd)]
        for key, value in (env or {}).items():
            args += ["-e", f"{key}={value}"]
        # Prepare a blocking pane before running a command that may exit immediately.
        pane = _parse(self._invoke(*args, "cat").rstrip("\n"))
        self._invoke("set-option", "-w", "-t", pane.id, "remain-on-exit", "on" if retain_clean_exit else "failed")
        args = []
        if size is not None:
            # Sized while only the placeholder runs, before the command can draw or the door read it.
            args += ["resize-window", "-t", pane.id, "-x", str(size[0]), "-y", str(size[1]), ";"]
            if window_size is None:  # Only a declared size keeps resize-window's manual mode.
                args += ["set-option", "-wu", "-t", pane.id, "window-size", ";"]
        args += ["respawn-pane", "-k", "-t", pane.id, "-c", str(cwd)]
        for key, value in (env or {}).items():
            args += ["-e", f"{key}={value}"]
        # Read the new PID in the same command queue, before an immediate successful
        # exit can remove the pane. Its pane id and retention setting are preserved.
        pane = _parse(self._invoke(*args, shlex.join(command), ";", "display-message", "-p", "-t", pane.id,
                               _FORMAT).rstrip("\n"))
        self._drop_placeholder(session)
        return pane

    def _watched_size(self, session: str) -> tuple[int, int] | None:
        """The size of the window a session shows, when a terminal is attached to it; otherwise None."""
        try:
            view = self.session_view(session)
        except PrivateTmuxError:
            view = None  # a busy or uncertain namespace sizes nothing; the window's own creation then validates it exclusively
        if view is None or not view.inputs or view.active is None:
            return None  # no terminal watching this session, or no certain reading: tmux sizes it as before
        _, width, height = view.windows[view.active]
        return (width, height) if width > 0 and height > 0 else None

    def _drop_placeholder(self, session: str) -> None:
        for pane in self.panes(session):
            if pane.window == "qd":
                self._invoke("kill-window", "-t", pane.id)

    def kill_window(self, pane_id: str, *, expected_pid: int | None = None) -> None:
        if expected_pid is None:
            self._invoke("kill-window", "-t", pane_id)
            return
        if (not pane_id.startswith('%') or not pane_id[1:].isascii() or not pane_id[1:].isdigit()
                or type(expected_pid) is not int or expected_pid <= 0):
            raise TmuxError('invalid window retirement identity')
        refused = 'qd-window-retirement-identity-refused'
        result = self._invoke('if-shell', '-F', '-t', pane_id, f'#{{==:#{{pane_pid}},{expected_pid}}}',
                              f'kill-window -t {pane_id}', f'display-message -p {refused}')
        if result.strip() == refused:
            raise TmuxError(f'pane {pane_id} changed process identity; window retained')

    def session_view(self, session: str) -> SessionView | None:
        """Windows, panes and clients of one session in one command queue; None when any part is unreadable."""
        if any(char in session for char in '\t\r\n'):
            return None
        target = _session(session)
        try:
            lines = self.run('list-windows', '-t', target, '-F', 'w\t#{window_id}\t#{window_active}\t#{window_width}\t#{window_height}',
                             ';', 'list-panes', '-s', '-t', target, '-F', 'p\t#{pane_id}\t#{window_id}\t#{pane_in_mode}',
                             ';', 'list-clients', '-t', target, '-F', 'c\t#{client_activity}').splitlines()
        except PrivateTmuxError:
            raise
        except (TmuxError, OSError, UnicodeError):
            return None
        windows, panes, inputs, scrolling = {}, {}, [], False
        for line in lines:
            fields = line.split('\t')
            try:
                if fields[0] == 'w' and len(fields) == 5:
                    windows[fields[1]] = (fields[2] == '1', int(fields[3]), int(fields[4]))
                elif fields[0] == 'p' and len(fields) == 4:
                    panes[fields[1]] = fields[2]
                    scrolling = scrolling or fields[3] == '1'
                elif fields[0] == 'c' and len(fields) == 2:
                    inputs.append(int(fields[1]))
                else:
                    return None
            except ValueError:
                return None
        if not windows or sum(active for active, _, _ in windows.values()) != 1 or set(panes.values()) - set(windows):
            return None
        return SessionView(windows, panes, scrolling, tuple(inputs))

    def select_window(self, pane_id: str, *, expected_pid: int) -> None:
        """Make this pane's window the one its session shows, only while the pane still runs the expected process.

        Selecting a window never resizes it by itself; the caller refuses a window whose size
        differs from the one shown, since a client viewing it would fit it to itself.
        """
        if (not pane_id.startswith('%') or not pane_id[1:].isascii() or not pane_id[1:].isdigit()
                or type(expected_pid) is not int or expected_pid <= 0):
            raise TmuxError('invalid window selection identity')
        refused = 'qd-window-selection-identity-refused'
        result = self._invoke('if-shell', '-F', '-t', pane_id, f'#{{==:#{{pane_pid}},{expected_pid}}}',
                              f'select-window -t {pane_id}', f'display-message -p {refused}')
        if result.strip() == refused:
            raise TmuxError(f'pane {pane_id} changed process identity; window not shown')

    _WINDOW_GEOMETRY = ('#{pid}\t#{session_id}\t#{window_id}\t#{pane_id}\t#{pane_pid}\t'
                        '#{window_width}\t#{window_height}\t#{pane_dead}\t#{window_panes}\t#{window_linked}')
    _WINDOW_SIZING = frozenset(('', 'largest', 'smallest', 'latest', 'manual'))

    def window_geometry(self, pane: Pane, *, restoring: bool = False) -> WindowGeometry | None:
        """Read a single-pane, unlinked window. Restoration can include a retained dead pane."""
        result = self.run('display-message', '-p', '-t', pane.id, self._WINDOW_GEOMETRY, ';',
                          'show-options', '-wqv', '-t', pane.id, 'window-size')
        line, _, option = result.partition('\n')
        sizing = option.rstrip('\n')
        try:
            server, session, window, ident, pid, width, height, dead, panes, links = line.split('\t')
            if (ident != pane.id or int(pid) != pane.pid or dead not in ('0', '1')
                    or dead == '1' and not restoring or panes != '1' or links != '0'
                    or sizing not in self._WINDOW_SIZING):
                return None
            return WindowGeometry(int(server), session, window, ident, int(pid), int(width), int(height), sizing)
        except ValueError:
            return None

    def resize_owned_window(self, geometry: WindowGeometry, width: int, height: int | None = None,
                            *, restore: bool = False) -> bool:
        """Guard the resize and option restoration in the server's own command queue."""
        fields = ((geometry.session, '$'), (geometry.window, '@'), (geometry.pane, '%'))
        if (any(not value.startswith(prefix) or not value[1:].isascii() or not value[1:].isdigit()
                for value, prefix in fields) or geometry.sizing not in self._WINDOW_SIZING
                or any(type(n) is not int or n <= 0 for n in (geometry.server, geometry.pid, width))
                or height is not None and (type(height) is not int or height <= 0)):
            raise TmuxError('invalid followed-window geometry')
        guard = '1'
        checks = [('pid', geometry.server), ('session_id', geometry.session),
                  ('window_id', geometry.window), ('pane_id', geometry.pane), ('pane_pid', geometry.pid),
                  ('window_panes', 1), ('window_linked', 0)]
        if not restore:
            checks.append(('pane_dead', 0))
        for field, expected in checks:
            guard = f'#{{&&:{guard},#{{==:#{{{field}}},{expected}}}}}'
        resize = f'resize-window -t {geometry.window} -x {width}'
        if height is not None:
            resize += f' -y {height}'
        if restore:
            if geometry.sizing:
                resize += f' ; set-option -w -t {geometry.window} window-size {geometry.sizing}'
            else:
                resize += f' ; set-option -wu -t {geometry.window} window-size'
        marker = 'qd-window-geometry-restored' if restore else 'qd-window-geometry-changed'
        result = self._invoke('if-shell', '-F', '-t', geometry.pane, guard,
                              f'{resize} ; display-message -p {marker}')
        return result.strip() == marker

    # -- panes -------------------------------------------------------------------------

    def panes(self, session: str | None = None) -> list[Pane]:
        if not self.running():
            return []
        args = ["list-panes", "-F", _FORMAT] + (["-s", "-t", _session(session)] if session else ["-a"])
        return [_parse(line) for line in self.run(*args).splitlines()]

    def pane_ttys(self) -> list[str]:
        """Every pane's terminal on this server, by its device path; none when the server does not run."""
        if not self.running():
            return []
        return [line for line in self.run("list-panes", "-a", "-F", "#{pane_tty}").splitlines() if line]

    def started_with(self) -> list[tuple[str, int, bool, str]]:
        """Every pane of the server with its pid, whether it is dead, and the command it was started with, which
        tmux fixes when the window is made: nothing run inside a pane can change it."""
        if not self.running():
            return []
        lines = self.run("list-panes", "-a", "-F", "#{pane_id}\t#{pane_pid}\t#{pane_dead}\t#{pane_start_command}")
        found = []
        for line in lines.splitlines():
            parts = line.split("\t", 3)
            if len(parts) == 4 and parts[1].isascii() and parts[1].isdigit():
                found.append((parts[0], int(parts[1]), parts[2] == "1", parts[3]))
        return found

    def pane(self, pane_id: str) -> Pane | None:
        if not pane_id.startswith('%') or not pane_id[1:].isascii() or not pane_id[1:].isdigit():
            return None
        try:
            identity = self.run('display-message', '-p', '-t', pane_id, _FORMAT).rstrip('\n')
        except PrivateTmuxError:
            raise
        except TmuxError:
            return next((p for p in self.panes() if p.id == pane_id), None)
        return _identity(identity, pane_id)

    def started(self) -> int | None:
        """When the running server began, in whole seconds since the epoch, as tmux reports it; None if unreadable.

        Pane ids start again from %0 in each server lifetime, so this tells an id saved in an
        earlier lifetime from the same id in this one.
        """
        try:
            text = self.run('display-message', '-p', '#{start_time}').strip()
        except PrivateTmuxError:
            raise
        except TmuxError:
            return None
        return int(text) if text.isascii() and text.isdigit() else None

    def server_pid(self) -> int | None:
        """The running server's own pid, as tmux reports it; None if unreadable. Every pane descends from it."""
        try:
            text = self.run('display-message', '-p', '#{pid}').strip()
        except PrivateTmuxError:
            raise
        except TmuxError:
            return None
        return int(text) if text.isascii() and text.isdigit() and int(text) > 1 else None

    def read_pane(self, pane_id: str, history: int = 0, *, styles: bool = False) -> tuple[Pane, str] | None:
        """Read current identity and text in one server command queue, never from a cache."""
        if not pane_id.startswith('%') or not pane_id[1:].isascii() or not pane_id[1:].isdigit():
            return None
        try:
            output = self.run('display-message', '-p', '-t', pane_id, _FORMAT, ';',
                              'capture-pane', '-p', '-J', *(['-e'] if styles else []), '-t', pane_id, '-S', str(-history))
        except PrivateTmuxError:
            raise
        except TmuxError:
            if self.pane(pane_id) is None:
                return None
            raise
        identity, separator, text = output.partition('\n')
        pane = _identity(identity, pane_id) if separator else None
        return (pane, text) if pane is not None else None

    def read_control_frame(self, pane_id: str) -> ControlFrame | None:
        """Bracket one styled capture by identical identity/geometry/cursor readings.

        Missing cursor visibility is unknown, never interpreted as a hidden cursor. The cursor's cell is
        read in the same bracket: a cursor that moved during the capture leaves the whole frame unread.
        This adds no terminal action: the adapter decides what the measured frame proves.
        """
        if not pane_id.startswith('%') or not pane_id[1:].isascii() or not pane_id[1:].isdigit():
            return None
        format_ = _FORMAT + '\t#{cursor_x}\t#{cursor_y}\t#{cursor_flag}'
        output = self.run('display-message', '-p', '-t', pane_id, format_, ';',
                          'capture-pane', '-p', '-e', '-t', pane_id, '-S', '0', ';',
                          'display-message', '-p', '-t', pane_id, format_)
        before, separator, rest = output.partition('\n')
        text, closing, after = rest.rstrip('\n').rpartition('\n')
        if not separator or not closing or before != after:
            return None
        fields = before.rsplit('\t', 3)
        if len(fields) != 4:
            return None
        identity, column, row, cursor = fields
        if cursor not in ('0', '1') or identity.partition('\t')[0] != pane_id:
            return None
        cell = ((int(column), int(row)) if column.isascii() and column.isdigit()
                and row.isascii() and row.isdigit() else None)
        try:
            pane = _parse(identity)
        except (TmuxFormatError, ValueError, TypeError):
            # Keep the named failure, without persisting the raw pane identity row.
            raise TmuxFormatError('control frame identity is not in qd format; observation unknown') from None
        return ControlFrame(pane, text + '\n', cursor == '1', cell)

    def clients_attached(self, sessions: list[str]) -> bool | None:
        """Only a successful complete client listing can establish no presentation demand."""
        if any(any(char in name for char in '\t\r\n') for name in sessions):
            return None
        try:
            lines = self.run('list-clients', '-F', 'client\t#{session_name}').splitlines()
        except (TmuxError, OSError, UnicodeError):
            return None
        names = []
        for line in lines:
            fields = line.split('\t')
            if len(fields) != 2 or fields[0] != 'client' or not fields[1]:
                return None
            names.append(fields[1])
        return any(name in sessions for name in names)

    def capture(self, pane_id: str, history: int = 0, *, styles: bool = False) -> str:
        """Join only terminal-marked soft wraps; preserve application newlines."""
        return self.run("capture-pane", "-p", "-J", *(['-e'] if styles else []), "-t", pane_id, "-S", str(-history))

    def session_environment(self, session: str, name: str, *, strict: bool = False) -> str | None:
        """A variable set on the session with ``new_session``; None when unset."""
        return self._target_environment(_session(session), name, strict=strict)

    def _target_environment(self, target: str, name: str, *, strict: bool = False) -> str | None:
        try:
            out = self.run("show-environment", "-t", target, name)
        except TmuxError as error:
            if strict and str(error) != f"tmux show-environment: unknown variable: {name}":
                raise
            return None
        return out.rstrip("\n").partition("=")[2] or None

    # -- typing ------------------------------------------------------------------------

    def paste(self, pane_id: str, text: str, bracketed: bool = True) -> None:
        """Paste ``text`` into the pane as one bracketed paste, the way a terminal would.

        tmux brackets a paste itself (``-p``) except while the pane is in copy mode, where
        the paste still reaches the program but without its brackets; there the brackets go
        in with the text, so a multi-line message stays one paste for the reader scrolled up.
        """
        pane = self.pane(pane_id)
        buffer = f"qd-{os.getpid()}-{next(self._buffers)}"  # one buffer per paste: concurrent pastes never cross
        if bracketed and pane is not None and pane.in_mode:
            self.run("load-buffer", "-b", buffer, "-", stdin=f"\x1b[200~{text.replace(chr(10), chr(13))}\x1b[201~")
            self.run("paste-buffer", "-d", "-r", "-b", buffer, "-t", pane_id)
            return
        self.run("load-buffer", "-b", buffer, "-", stdin=text)
        self.run("paste-buffer", "-d", "-b", buffer, "-t", pane_id, *(["-p"] if bracketed else []))

    def keys(self, pane_id: str, *keys: str) -> None:
        self.run("send-keys", "-t", pane_id, *keys)

    def mouse_modes(self, pane_id: str, expected_pid: int) -> dict[str, bool] | None:
        """The mouse reports the pane's program has asked for, bound to this exact process; None if unreadable."""
        raw = self._invoke('display-message', '-p', '-t', pane_id,
                           '#{pane_pid}\t#{mouse_any_flag}\t#{mouse_button_flag}\t#{mouse_all_flag}'
                           '\t#{mouse_standard_flag}\t#{mouse_sgr_flag}').strip()
        parts = raw.split('\t')
        if len(parts) != 6 or not all(part in ('0', '1') for part in parts[1:]):
            return None
        try:
            if int(parts[0]) != expected_pid:
                return None
        except ValueError:
            return None
        return dict(zip(('any', 'button', 'all', 'standard', 'sgr'), (part == '1' for part in parts[1:])))

    def click(self, pane_id: str, x: int, y: int) -> None:
        """One left-button press and its release at the 1-based cell, as SGR mouse reports, sent as raw bytes."""
        for final in ('M', 'm'):
            report = f'\x1b[<0;{x};{y}{final}'.encode()
            self.run('send-keys', '-t', pane_id, '-H', *(f'{byte:02x}' for byte in report))

    def editor_position(self,pane_id: str,expected_pid: int):
        """One cursor/geometry reading bound to this exact native process."""
        raw=self._invoke('display-message','-p','-t',pane_id,
                         '#{pane_pid}\t#{cursor_x}\t#{cursor_y}\t#{pane_width}\t#{pane_height}').strip()
        try:pid,x,y,width,height=map(int,raw.split('\t'))
        except ValueError:return None
        return (x,y,width,height) if pid==expected_pid else None

    def clear_owned_paste(self,pane_id: str,expected_pid: int,position,keys):
        """Refuse a changed cursor, geometry or process in the native key queue."""
        if (not pane_id.startswith('%') or not pane_id[1:].isascii() or not pane_id[1:].isdigit()
                or type(expected_pid) is not int or expected_pid<=0 or len(position)!=4
                or any(type(n) is not int or n<0 for n in position)
                or not keys or any(k not in ('C-a','C-k','BSpace') for k in keys)):
            raise TmuxError('unproved paste clear identity or key path')
        conditions=[f'#{{==:#{{{name}}},{value}}}' for name,value in zip(
            ('pane_pid','cursor_x','cursor_y','pane_width','pane_height'),(expected_pid,*position))]
        condition=conditions[0]
        for item in conditions[1:]:condition=f'#{{&&:{condition},{item}}}'
        refused='qd-paste-clear-identity-refused'
        result=self._invoke('if-shell','-F','-t',pane_id,condition,
                            shlex.join(['send-keys','-t',pane_id,*keys]),f'display-message -p {refused}')
        if result.strip()==refused:raise TmuxError('owned paste changed before clear; no keys sent')

    # -- the status line ---------------------------------------------------------------

    def status_line(self, session: str, command: str, interval: int = 5) -> None:
        """Have tmux itself refresh the ship's one line on every session, on its own timer."""
        self._invoke("set-option", "-t", _session(session), "status-interval", str(interval))
        # The renderer budgets ordinary items. A second 160-column cut can hide a waiting person's name.
        self._invoke("set-option", "-t", _session(session), "status-right-length", "32767")
        self._invoke("set-option", "-t", _session(session), "status-right", f"#({command})")

    def session_label(self, session: str, owner: Path) -> bool:
        """Fit the stock label in an owned session. Return whether the local label changed."""
        target = self._invoke("display-message", "-p", "-t", _session(session), "#{session_id}").strip()
        if not target:
            raise TmuxFormatError("tmux did not return a session id for the label")
        if self._target_environment(target, "QD_SHIP", strict=True) != str(owner):
            return False

        local = self._invoke(
            "show-options", "-qt", target, "status-left", ";",
            "show-options", "-qt", target, _STATUS_LEFT_MARKER, ";",
            "show-options", "-qt", target, "status-left-length", ";",
            "show-options", "-qt", target, "status-format",
        )
        options = dict(line.partition(" ")[::2] for line in local.splitlines())
        marker = options.get(_STATUS_LEFT_MARKER, "")
        managed = marker == options.get("status-left") and _STAMPED_STATUS_LEFT.fullmatch(marker) is not None

        stock = False
        if not any(name == "status-left-length" or name.startswith("status-format") for name in options):
            inherited = self._invoke(
                "display-message", "-pt", target, "#{version}", ";",
                "show-options", "-g", "status-left", ";",
                "show-options", "-g", "status-left-length", ";",
                "show-options", "-g", "status-format",
            )
            try:
                version, left, width, rows = inherited.split("\n", 3)
            except ValueError:
                raise TmuxFormatError("tmux did not return the inherited label, width and rows") from None
            stock_left = "[#S] " if version in _SHORT_STOCK_STATUS_LEFT else "[#{session_name}] "
            stock = (left == f'status-left "{stock_left}"' and width == "status-left-length 10"
                     and sha256(rows.encode()).hexdigest() == _STOCK_STATUS_ROWS.get(version))

        if managed and not stock:
            # Recheck the exact values in tmux's queue before unsetting. An edit during the
            # earlier reads must never be mistaken for the label Quarterdeck installed.
            value = f"#{{l:{marker[1:-1]}}}"
            condition = f"#{{&&:#{{==:#{{status-left}},{value}}},#{{==:#{{{_STATUS_LEFT_MARKER}}},{value}}}}}"
            unset_label = shlex.join(["set-option", "-u", "-t", target, "status-left"])
            unset_marker = shlex.join(["set-option", "-u", "-t", target, _STATUS_LEFT_MARKER])
            confirm = "display-message -p 'session label removed'"
            result = self._invoke("if-shell", "-F", "-t", target, condition, f"{unset_label} ; {unset_marker} ; {confirm}")
            return "session label removed" in result.splitlines()
        if "status-left" not in options and stock:
            # Record the write time and distinguish simultaneous writes even on a coarse clock.
            stamp = f"{time.time_ns()}-{secrets.token_hex(8)}"
            value = f"#{{?qd-status-left-{stamp},,}}{_BOUNDED_STATUS_LEFT}"
            try:
                # -o aborts the command queue if a local label appeared after our read.
                self._invoke("set-option", "-o", "-t", target, "status-left", value, ";",
                             "set-option", "-t", target, _STATUS_LEFT_MARKER, value)
            except TmuxError as error:
                if str(error) != "tmux set-option: already set: status-left":
                    raise
                return False
            return True
        return False
