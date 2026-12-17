"""Launch, probe and read usage with Antigravity on PATH or the verified [programs.antigravity] bundle.

The pin is a bundle below runtime/programs whose only member is the one executable at its root, `antigravity`, the
measured archive layout (antigravity_release.LAYOUT). Every use verifies the whole bundle against ship.toml and checks
that the folder holds that member and nothing else, so a bundle first made with extras never passes on its digest
alone. A pin that fails is refused, or its usage reading says why. Only an unpinned program uses PATH.
Every run requests updater suppression in its environment, as the unpinned adapter does; whether the real program
honours that request is not proven here. The program has no home switch: the pinned program runs in the operator's
home and state, as the unpinned one does.

Launch-only: no record reader imports this module, so the Antigravity reader stamp is unchanged.
"""

from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess

from ..ship import ProgramPin, ProgramPinError
from ..version_reading import program_version
from .antigravity import AntigravityHarness
from .antigravity_quota import ARGV, parse_usage, unknown
from .limits import Usage

ENTRY = 'antigravity'  # the measured single member at the archive's root
UPDATER, OFF = 'AGY_CLI_DISABLE_AUTO_UPDATE', 'true'  # as every unpinned run sets it
USAGE_TIMEOUT = 20  # as the unpinned usage command


class AntigravityProgram(AntigravityHarness):
    # SSH session markers change native store selection. The seat applies
    # launch_unset at exec, after even a reused tmux session supplies its environment.
    launch_unset = ('SSH_CONNECTION', 'SSH_CLIENT', 'SSH_TTY')

    def version(self, home: Path | None = None) -> str | None:
        return program_version(('env', f'{UPDATER}={OFF}', self.program, '--version'), unset=self.launch_unset)

    def usage(self, pool) -> Usage:
        if pool.config_dir is not None:
            return super().usage(pool)  # the same refusal, before any program is chosen
        return self._default_usage()

    def _default_usage(self) -> Usage:
        at = datetime.now(timezone.utc)
        program = shutil.which(self.program)
        if program is None:
            return unknown(f"{self.program} is not on the PATH qd runs with", at)
        return self._run_usage(program, at)

    def _run_usage(self, program: str | Path, at: datetime) -> Usage:
        environment = {k: v for k, v in os.environ.items() if k not in self.launch_unset}
        environment[UPDATER] = OFF
        try:
            result = subprocess.run([str(program), *ARGV], env=environment,
                                    capture_output=True, timeout=USAGE_TIMEOUT)
        except subprocess.TimeoutExpired:
            return unknown("usage command timed out", at)
        except OSError as error:
            return unknown(f"usage unavailable: {type(error).__name__}", at)
        if result.returncode:
            return unknown(f"usage command failed (exit {result.returncode})", at)
        try:
            return parse_usage(json.loads(result.stdout), at)
        except ValueError:
            return unknown("usage command printed no JSON", at)


class PinnedAntigravity(AntigravityProgram):
    def __init__(self, pin: ProgramPin):
        if (pin.name != self.name or pin.bundle is None or pin.path.parent != pin.bundle
                or pin.path.name != ENTRY):
            raise ProgramPinError(f'{self.name} pin {pin.path}: an Antigravity pin names {ENTRY} at the root of its bundle')
        self.program_pin = pin

    def with_program_pin(self, pin: ProgramPin) -> 'PinnedAntigravity':
        return type(self)(pin)

    def selected_program(self) -> Path:
        """The verified entry: the bundle's digest matches ship.toml and the bundle holds that entry alone."""
        pin = self.program_pin

        def refuse(reason: str) -> ProgramPinError:
            return ProgramPinError(f'{self.name} pin {pin.path}: {reason}. Restore the declared runtime copy.')

        def alone() -> os.stat_result:
            try:
                before = pin.bundle.lstat()
                names = os.listdir(pin.bundle)
                entry = pin.path.lstat()
                after = pin.bundle.lstat()
            except OSError:
                raise refuse('cannot read the bundle') from None
            if not stat.S_ISDIR(before.st_mode) or not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
                raise refuse('bundle changed while it was read')
            if names != [ENTRY] or not stat.S_ISREG(entry.st_mode):
                raise refuse(f'the bundle must hold {ENTRY} and nothing else')
            return before

        first = alone()
        selected = pin.verified()
        last = alone()
        if not os.path.samestat(first, last) or first.st_ctime_ns != last.st_ctime_ns:
            raise refuse('bundle changed while it was verified')
        return selected

    def version(self, home: Path | None = None) -> str | None:
        program = self.selected_program()
        return program_version(('env', f'{UPDATER}={OFF}', str(program), '--version'), unset=self.launch_unset)

    def launch(self, seat, pool, home, brief, resume, first):
        program = self.selected_program()  # before the unpinned launch notes the conversations already there
        launch = super().launch(seat, pool, home, brief, resume, first)
        if launch.env.get(UPDATER) != OFF:
            raise ProgramPinError(f'{self.name} pin {self.program_pin.path}: the launch must request updater suppression')
        return replace(launch, argv=(str(program), *launch.argv[1:]))

    def _default_usage(self) -> Usage:
        at = datetime.now(timezone.utc)
        try:
            program = self.selected_program()
        except ProgramPinError as error:
            return replace(unknown(str(error), at), called=False)
        return self._run_usage(program, at)
