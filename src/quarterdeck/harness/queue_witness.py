"""Where each program keeps the input that waits in it, as the hand's input proof (end_proof) reads it.

Measured for each program; a program not named here keeps its queue where the ship cannot read it:

- Claude, OpenCode and the synthetic program keep their queue in their record and also show it on the screen;
- Grok Build, pi and Muse show their queue only on their screen: the record's closed turn and a resting screen,
  read twice, are the proof. Each is only as good as that version's screen reader: a layout it does not know reads
  unknown, and holds;
- Codex keeps its queue in its memory alone (its TUI's input queue and its core's pending input, in one process
  under --no-daemon). 0.166.0 draws it above its composer as a preview, even when idle
  (codex-rs/tui/src/bottom_pane/pending_input_preview.rs at rust-v0.166.0). Only that exact running executable,
  proved by its bytes, is read; any other version holds;
- Antigravity, and any other program: its queue source is not known, so a hand restart holds while it runs.

This module is no record reader and none imports it: no reader's stamp depends on it.
"""

import hashlib
import os

RECORD_AND_SCREEN, SCREEN_ONLY, PREVIEW = 'record and screen', 'screen only', 'preview'
WITNESS = {
    'claude': RECORD_AND_SCREEN, 'opencode': RECORD_AND_SCREEN, 'fake': RECORD_AND_SCREEN,
    'grok': SCREEN_ONLY, 'pi': SCREEN_ONLY, 'muse': SCREEN_ONLY,
    'codex': PREVIEW,
}

CODEX = 'codex'
CODEX_VERSION = '0.166.0'
# The release binary of rust-v0.166.0 (commit 6ff1e1ca3b30fc8b914720681fcf5fe62e95f856), as OpenAI publishes it in
# codex-x86_64-unknown-linux-musl.tar.gz: its queue code and preview were read at that tag.
CODEX_SHA256 = 'b8a11fedf24b2dfb59a70c9e52b030f9a508dcd49cd2dd0d41956f4c785156b8'
CODEX_EXECUTABLE = 'codex'
CODEX_PREVIEW = ('Queued follow-up inputs', 'Messages to be submitted after next tool call',
                 'Messages to be submitted at end of turn', 'Preparing images')
CODEX_ITEM = '↳'  # the prefix of each item in the preview
CODEX_WORKING = '• Working'
CODEX_MIN_ROWS = 24  # the height of every measured 0.166.0 screen; a shorter pane may clip the preview: it holds


def witness(program: str | None) -> str | None:
    """Where ``program`` keeps the input that waits in it, as a constant above; None: not known, so it holds."""
    return WITNESS.get(program)


def unread(program: str, version: str | None, act: str) -> str | None:
    """Why the running version cannot show what waits in it, for a program whose witness is version-bound; else None."""
    if program == CODEX and version != CODEX_VERSION:
        return (f'Its program, Codex {version or "of an unknown version"}, does not show whether input is waiting '
                f'(only Codex {CODEX_VERSION} has been read), so {act} could lose it')
    return None


def unknown(program: str, act: str) -> str:
    return (f'Its program, {program}, does not show whether input is waiting, so {act} could lose it; '
            'this risk is not closed for its program yet')


def note(program: str | None) -> str | None:
    """What a proof line adds for this program once its old process has ended: what no reading could check."""
    return 'input left in another Codex thread of the seat cannot be checked' if program == CODEX else None


def preview(seat, screen, pane) -> str | None:
    """Why the preview program's screen does not prove nothing waits; None where it does."""
    if pane.height < CODEX_MIN_ROWS:
        return f'Its pane is {pane.height} rows, shorter than the {CODEX_MIN_ROWS} rows its program was measured at'
    text = screen.text
    if any(header in text for header in CODEX_PREVIEW) or any(
            line.lstrip().startswith(CODEX_ITEM) for line in text.split('\n')):
        return 'Its screen shows input waiting in its program'
    if CODEX_WORKING in text:
        return 'Its screen shows its program working'
    if seat.harness.background(screen, CODEX_VERSION) is None:
        return "Its screen is not its program's measured resting form"
    return None


def unproved(act: str) -> str:
    return (f'Its running program is not proved to be Codex {CODEX_VERSION}, the one version whose screen shows '
            f'what waits, so {act} could lose input')


_PROVED: dict[tuple, bool] = {}  # executable identity -> whether its bytes are the measured release, this process only


def identity(info) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _measured(path: str, info) -> bool:
    """Whether the executable a process runs is the measured release, by its bytes. A running executable cannot be
    written (ETXTBSY), so its identity, once proved, stands for its bytes while that process runs."""
    key = identity(info)
    if key not in _PROVED:
        digest = hashlib.sha256()
        with open(path, 'rb') as stream:
            if identity(os.fstat(stream.fileno())) != key:
                return False
            for block in iter(lambda: stream.read(1 << 20), b''):
                digest.update(block)
        _PROVED[key] = digest.hexdigest() == CODEX_SHA256
    return _PROVED[key]


def executables(launched) -> tuple | None:
    """The preview program's executables in the launch's process tree, by pid and identity, each proved the measured
    release; None where one is not, or cannot be read, or none runs."""
    from .. import jail_end
    found = []
    for pid in sorted(jail_end.snapshot(launched)):
        try:
            name = os.readlink(f'/proc/{pid}/exe')
        except OSError:
            continue  # a process that has ended, or not this user's: not the program
        if os.path.basename(name.removesuffix(' (deleted)')) != CODEX_EXECUTABLE:
            continue  # a helper of the program, or the jail around it
        if name.endswith(' (deleted)'):
            return None  # replaced since it started: its bytes cannot be read again
        try:
            info = os.stat(f'/proc/{pid}/exe')
            if not _measured(f'/proc/{pid}/exe', info):
                return None
        except OSError:
            return None
        found.append((pid, identity(info)))
    return tuple(found) or None
