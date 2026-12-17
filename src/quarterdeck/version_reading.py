"""Bounded version commands and evidence for the executable they read."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path
import re
import secrets
import subprocess

from .start_gate import program_identity

TIMEOUT = 20
VERSION = re.compile(r"(?<![\d.])\d+\.\d+(?:\.\d+)?[A-Za-z0-9.+_-]*(?=\s|$)")
TIMED_OUT = f"its version command timed out after {TIMEOUT} s"
NOT_STARTED = "its version command could not be started"
NO_VERSION = "its version command printed no version"
NOT_RUN = "its version command was not run"
CHANGED = "the selected executable changed while its version was being read"


@dataclass(frozen=True)
class Observation:
    version: str | None
    reason: str | None = None
    path: str | None = None
    identity: tuple | None = None

    def guard(self, program: str, path: str, cwd: Path) -> dict | None:
        if self.identity is None or self.path != path:
            return None
        selected = program_identity(program, path, cwd)
        # A probe can name a resolved file while the launch names the symlink.
        # Recheck the launch's own entry at exec so a later retarget is detected.
        if selected is None or selected[1:] != self.identity[1:]:
            return None
        return dict(program=program, path=path, identity=selected)


@dataclass
class _Probe:
    path: str
    cwd: Path
    result: Observation | None = None


_probe: ContextVar[_Probe | None] = ContextVar("version_probe", default=None)

# A throwaway's private program roots (daily_live.invoke): HOME, the XDG roots and the programs' home variables, each
# a folder of its own inside the throwaway's scratch root. In-process they travel in this context alone, never in
# os.environ, which a service thread shares with the crew's launches; in a child qd they arrive in its environment
# under the two markers, since a context does not cross exec.
PRIVATE_ROOT = 'QD_PRIVATE_ROOT'
PRIVATE_NAMES = 'QD_PRIVATE_NAMES'
VERDICTS = '.qd-private-verdicts'  # under the scratch root: one empty file per judged stage, named by its verdict
_private: ContextVar[tuple[dict[str, str], str] | None] = ContextVar("private_program_roots", default=None)


@contextmanager
def private_roots(names: dict[str, str], root: str):
    """Within this context every version command runs with these names, as daily_live.invoke's exercise does."""
    token = _private.set((dict(names), str(root)))
    try:
        yield
    finally:
        _private.reset(token)


def _private_roots() -> tuple[dict[str, str], str] | None:
    held = _private.get()
    if held is not None:
        return held
    root, listed = os.environ.get(PRIVATE_ROOT), os.environ.get(PRIVATE_NAMES)
    if not root or not listed:
        return None
    return {name: os.environ[name] for name in listed.split(':') if os.environ.get(name)}, root


def contained(value: str | None, root: str) -> bool:
    """An absolute path inside the scratch root, as written and as resolved."""
    if not value or not os.path.isabs(value):
        return False
    real_root = os.path.realpath(root)
    return all(os.path.commonpath([candidate, real_root]) == real_root and candidate != real_root
               for candidate in (os.path.normpath(value), os.path.realpath(value)))


def private_verdict(effective: dict[str, str], names, root: str) -> str:
    """'private' where HOME is set and inside the scratch root and every other private name the command keeps lies
    inside it too (a program's own private HOME or XDG folders included); else
    'not private'. An unset XDG root or home variable falls back under HOME."""
    if not contained(effective.get('HOME'), root):
        return 'not private'
    for name in names:
        if name in effective and not contained(effective[name], root):
            return 'not private'
    return 'private'


def record_verdict(root: str, stage: str, verdict: str) -> None:
    """One empty file under the scratch root's verdict folder, never through a link; a failure records nothing, so the
    stage reads 'not observed', never private."""
    folder = os.path.join(root, VERDICTS)
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    except OSError:
        return
    try:
        if not os.path.isdir(folder) or os.path.islink(folder):
            return
        name = f'{stage}-{verdict.replace(" ", "-")}-{os.getpid()}-{secrets.token_hex(4)}'
        os.close(os.open(os.path.join(folder, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    except OSError:
        return


def _privately(argv: tuple[str, ...]) -> tuple[tuple[str, ...], str | None]:
    """The probe's command with the private names set first (an adapter's own later assignments still win), and its
    verdict, judged on the environment the command will run with, before it runs."""
    held = _private_roots()
    if held is None:
        return argv, None
    names, root = held
    assignments = [f'{name}={value}' for name, value in names.items()]
    if argv and argv[0] == 'env':
        index = 2 if argv[1:2] == ('-i',) else 1
        argv = (*argv[:index], *assignments, *argv[index:])
        effective = {} if argv[1:2] == ('-i',) else dict(os.environ)
    else:
        argv = ('env', *assignments, *argv)
        index, effective = 1, dict(os.environ)
    while index < len(argv):
        name, assignment, value = argv[index].partition('=')
        if not assignment or os.sep in name:
            break
        effective[name] = value
        index += 1
    return argv, private_verdict(effective, names, root)


def _read(argv: tuple[str, ...], **options) -> tuple[str | None, str | None]:
    """Preserve version tokens from either stream, even when the command exits nonzero."""
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, errors="replace", timeout=TIMEOUT, **options)
    except subprocess.TimeoutExpired:
        return None, TIMED_OUT
    except OSError:
        return None, NOT_STARTED
    for stream in (done.stdout, done.stderr):
        if match := VERSION.search(stream):
            return match[0], None
    if os.path.basename(argv[0]) == "env" and done.returncode in (126, 127) and done.stderr.startswith("env:"):
        return None, NOT_STARTED
    if done.returncode < 0:
        return None, f"its version command was ended by signal {-done.returncode}"
    if done.returncode > 0:
        return None, f"its version command exited with status {done.returncode}"
    return None, NO_VERSION


def program_version(argv: tuple[str, ...], *, unset: tuple[str, ...] = ()) -> str | None:
    probe = _probe.get()
    argv, verdict = _privately(tuple(argv))
    if verdict is not None:
        _names, root = _private_roots()
        record_verdict(root, 'probe', verdict)
        if verdict != 'private':  # judged before it runs: a probe that would not be private is not run
            if probe is not None:
                probe.result = Observation(None, NOT_RUN)
            return None
    if probe is None:
        if unset:
            return _read(argv, env={k: v for k, v in os.environ.items() if k not in unset})[0]
        return _read(argv)[0]

    # The adapters use a direct command or env, optionally with -i and assignments.
    # Keep their private homes and updater settings, replacing only the search path.
    environment = dict(os.environ)
    index = 0
    if argv[0] == "env":
        index = 1
        if argv[1:2] == ("-i",):
            environment.clear()
            index += 1
        while index < len(argv):
            name, assignment, value = argv[index].partition("=")
            if not assignment or os.sep in name:
                break
            environment[name] = value
            index += 1
    if index == len(argv):
        probe.result = Observation(None, NOT_STARTED)
        return None
    program = argv[index]
    identity = program_identity(program, probe.path, probe.cwd)
    if identity is None:
        probe.result = Observation(None, NOT_STARTED)
        return None
    environment["PATH"] = probe.path
    for name in unset:
        environment.pop(name, None)
    version, reason = _read((identity[0], *argv[index + 1:]), cwd=probe.cwd, env=environment)
    if program_identity(program, probe.path, probe.cwd) != identity:
        version, reason, identity = None, CHANGED, None
    probe.result = Observation(version, reason, probe.path, identity)
    return version


def observe(reading, path: str, cwd: Path, *, synthetic: bool = False) -> Observation:
    """Read through the adapter, accepting a native version only from its bound command."""
    probe = _Probe(path, cwd)
    token = _probe.set(probe)
    try:
        version = reading()
    finally:
        _probe.reset(token)
    if probe.result is None:
        return Observation(version if synthetic else None, NOT_RUN)
    result = probe.result
    if version is not None and version == result.version:
        return result
    return Observation(None, result.reason or NO_VERSION, result.path, result.identity)
