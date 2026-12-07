"""Bounded version commands and evidence for the executable they read."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path
import re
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


def program_version(argv: tuple[str, ...]) -> str | None:
    probe = _probe.get()
    if probe is None:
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
