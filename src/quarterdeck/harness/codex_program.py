"""Launch and probe the verified Codex package entry point declared in [programs.codex].

The pin is a bundle: the package tree below runtime/programs, verified whole before each use, with `bin/codex` as
its entry. Its companions (`bin/codex-code-mode-host` and, in later packages, the rest of the package tree) resolve
from that verified layout, never from the operator's standalone install or the active `current` link.
"""

from dataclasses import replace
import os
from pathlib import Path

from ..ship import ProgramPin, ProgramPinError
from .base import program_version
from .codex import CodexHarness

ENTRY = Path('bin/codex')


class PinnedCodex(CodexHarness):
    def __init__(self, pin: ProgramPin):
        if pin.bundle is None or pin.path.relative_to(pin.bundle) != ENTRY:
            raise ProgramPinError(f'{self.name} pin {pin.path}: a Codex pin names bin/codex inside its package bundle')
        self.program_pin = pin

    def selected_program(self) -> Path:
        return self.program_pin.verified()

    def version(self, home: Path | None = None) -> str | None:
        selected = self.selected_program()
        path = self.program_pin.with_companions(os.defpath)
        return program_version(('env', '-i', f'PATH={path}', 'LC_ALL=C', str(selected), '--version'))

    def launch(self, seat, pool, home, brief, resume, first):
        program = self.selected_program()
        launch = super().launch(seat, pool, home, brief, resume, first)
        return replace(launch, argv=(str(program), *launch.argv[1:]))
