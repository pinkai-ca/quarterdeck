"""Launch and probe the verified native OpenCode 1 entry point."""

from dataclasses import replace
import os
from pathlib import Path

from ..ship import ProgramPin, ProgramPinError
from .base import program_version
from .opencode import OpenCodeHarness


class PinnedOpenCode(OpenCodeHarness):
    def __init__(self, pin: ProgramPin):
        self.program_pin = pin

    def selected_program(self) -> Path:
        return self.program_pin.verified()

    def version(self, home: Path | None = None) -> str | None:
        selected = self.selected_program()
        path = self.program_pin.with_companions(os.environ.get('PATH', ''))
        version = program_version(('env', 'OPENCODE_DISABLE_AUTOUPDATE=1', f'PATH={path}', str(selected), '--version'))
        if version is not None and not version.startswith('1.'):
            raise ProgramPinError(f'{self.name} pin {selected}: version {version} is outside OpenCode 1')
        return version

    def launch(self, seat, pool, home, brief, resume, first):
        program = self.selected_program()
        launch = super().launch(seat, pool, home, brief, resume, first)
        return replace(launch, argv=(str(program), *launch.argv[1:]))
