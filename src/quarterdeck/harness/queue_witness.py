"""Where each program keeps the input that waits in it, as the hand's input proof (end_proof) reads it.

Measured for each program; a program not named here keeps its queue where the ship cannot read it:

- Claude, OpenCode and the synthetic program keep their queue in their record and also show it on the screen;
- Grok Build, pi and Muse show their queue only on their screen: the record's closed turn and a resting screen,
  read twice, are the proof. Each is only as good as that version's screen reader: a layout it does not know reads
  unknown, and holds;
- Codex keeps its queue in its memory alone (its TUI's input queue and its core's pending input, in one process
  under --no-daemon). 0.166.0 draws it above its composer as a preview, even when idle
  (codex-rs/tui/src/bottom_pane/pending_input_preview.rs at rust-v0.166.0). 0.177.1 draws the same headers and
  items above its composer whenever input waits, idle or not, but not while a popup covers the composer, and its
  slot can be clipped (pending_input_preview.rs and bottom_pane/mod.rs at rust-v0.177.1). Its input queue also holds
  input it never previews, briefly, around a submission (chatwidget/input_queue.rs: the app mailbox, a start-up
  draft, a turn sent to the core before it starts), so for 0.177.1 the record comes first, and with it the ship's own
  unconfirmed deliveries and two readings a settle apart. On 0.180.0 the first turn could start before its input
  appeared in the record, with no preview. Require the same record-first settlement and a completed input at the
  launch-bound ended rest. Only the exact measured executables, each proved by its bytes, are read;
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
CODEX_177 = '0.177.1'
# The release binary of rust-v0.177.1 for x86_64-unknown-linux-musl, bin/codex of the signed bundle the ship pins
# (bundle digest 8727af8cba60ce79811f0369961a1b415795b8a86f135ee504aaef611499030e): its queue code and preview were
# read at that tag.
CODEX_177_SHA256 = '601d7a778446c76f8d1df3521d5a72b4a302fd758785f07d533e6ae185230b40'
CODEX_180 = '0.180.0'
# bin/codex in the signed x86_64-unknown-linux-musl release. A single delayed turn and queued follow-up at
# 318 by 71 showed the first preview header five rows above the prompt and its item four above. The preview
# was absent at the active empty control and after both completions. No other size or setting was measured.
CODEX_180_SHA256 = '046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b'
CODEX_180_SIZE = (318, 71)
CODEX_DIGESTS = {CODEX_VERSION: CODEX_SHA256, CODEX_177: CODEX_177_SHA256, CODEX_180: CODEX_180_SHA256}
CODEX_EXECUTABLE = 'codex'
CODEX_PREVIEW = ('Queued follow-up inputs', 'Messages to be submitted after next tool call',
                 'Messages to be submitted at end of turn', 'Preparing images')
CODEX_ITEM = '↳'  # the prefix of each item in the preview
CODEX_WORKING = '• Working'
CODEX_MIN_ROWS = 24  # the height of every measured 0.166.0 screen; a shorter pane may clip the preview: it holds
CODEX_177_MIN_ROWS = 77  # the height of the measured 0.177.1 rests (319 by 77 plain, 77 and 78 framed)
SETTLE_SECONDS = 0.1  # between the two whole readings, where a version's program holds input it does not preview


def witness(program: str | None) -> str | None:
    """Where ``program`` keeps the input that waits in it, as a constant above; None: not known, so it holds."""
    return WITNESS.get(program)


def _read_versions() -> str:
    return ' and '.join(f'Codex {version}' for version in CODEX_DIGESTS)


def unread(program: str, version: str | None, act: str) -> str | None:
    """Why the running version cannot show what waits in it, for a program whose witness is version-bound; else None."""
    if program == CODEX and version not in CODEX_DIGESTS:
        return (f'Its program, Codex {version or "of an unknown version"}, does not show whether input is waiting '
                f'(only {_read_versions()} have been read), so {act} could lose it')
    return None


def record_first(program: str | None, version: str | None) -> bool:
    """Whether input may be unpreviewed, so that the record, the ship's own unconfirmed deliveries
    and two readings a settle apart must also show nothing waiting."""
    return program == CODEX and version in (CODEX_177, CODEX_180)


def codex_queue_supported(version, size, model, effort) -> bool:
    """A digest alone cannot add a preview reader. Require the measured submission and rest forms too."""
    from . import codex_screen_forms as forms

    if witness(CODEX) != PREVIEW or not record_first(CODEX, version):
        return False
    if version == CODEX_180:
        from .capabilities import background_reader, plain_capture_reader
        return (version == forms.BACKGROUND_180_VERSION and size == CODEX_180_SIZE
                and size in forms.CREW_180_GEOMETRIES and model == 'gpt-6.3-astra' and effort == forms.CREW_180_EFFORT
                and plain_capture_reader(CODEX) is forms.plain_capture
                and background_reader(CODEX, version) is forms.background_180_steps)
    return (version == CODEX_177 == forms.PLAIN_REST_VERSION
            and size == forms.PLAIN_REST_GEOMETRY and size[1] >= CODEX_177_MIN_ROWS)


def unknown(program: str, act: str) -> str:
    return (f'Its program, {program}, does not show whether input is waiting, so {act} could lose it; '
            'this risk is not closed for its program yet')


def note(program: str | None) -> str | None:
    """What a proof line adds for this program once its old process has ended: what no reading could check."""
    return 'input left in another Codex thread of the seat cannot be checked' if program == CODEX else None


def preview(seat, screen, pane, version: str | None = CODEX_VERSION, state=None, launched=None) -> str | None:
    """Why the preview program's screen does not prove nothing waits; None where it does.

    0.166.0 as measured. 0.177.1: a pane at least as high as its measured rests, no preview header or item anywhere,
    not working, and one of its two measured rests: the framed composer (background) or the plain empty composer
    (plain_rest_capture), either of which refuses a popup over the composer and any row above it."""
    if version == CODEX_180:
        return _preview_180(screen, pane, state, launched)
    rows = CODEX_177_MIN_ROWS if version == CODEX_177 else CODEX_MIN_ROWS
    if pane.height < rows:
        return f'Its pane is {pane.height} rows, shorter than the {rows} rows its program was measured at'
    text = screen.text
    if any(header in text for header in CODEX_PREVIEW) or any(
            line.lstrip().startswith(CODEX_ITEM) for line in text.split('\n')):
        return 'Its screen shows input waiting in its program'
    if version == CODEX_177:
        if screen.working is not False:
            return 'Its screen shows its program working, or cannot show that it is not'
        from .codex_screen_forms import plain_rest_capture
        if seat.harness.background(screen, CODEX_177) is None and not plain_rest_capture(screen, CODEX_177, launched):
            return "Its screen is not its program's measured resting form"
        return None
    if version != CODEX_VERSION:
        return f'Its program, Codex {version or "of an unknown version"}, has no measured resting form'
    if CODEX_WORKING in text:
        return 'Its screen shows its program working'
    if seat.harness.background(screen, CODEX_VERSION) is None:
        return "Its screen is not its program's measured resting form"
    return None


def _preview_180(screen, pane, state, launched):
    """The framed crew rest after drain. An initial screen without a joined record proves no completion."""
    from dataclasses import replace
    from .. import idle
    from .codex import QUEUE_HINT
    from .codex_screen_forms import BackgroundCapture, background_180_steps, launch_key

    if (any(header in screen.text for header in CODEX_PREVIEW) or QUEUE_HINT.strip() in screen.text
            or any(line.lstrip().startswith(CODEX_ITEM) for line in screen.text.splitlines())):
        return 'Its screen shows a queue preview, item or hint'
    # As in idle.second, a measured empty background can settle unknown tool evidence only. The record must
    # settle the input itself, even when the frame looks empty between submission and the first user item.
    if (state is None or state.active_tools or state.open_tool is not None or state.pending_tools not in (None, ())
            or idle.check(replace(state, pending_tools=())) is not None):
        return 'Its record does not show the last input complete and the queue empty'
    key = launch_key(launched)
    size = (getattr(pane, 'width', None), getattr(pane, 'height', None))
    if (type(screen) is not BackgroundCapture or key is None or key[3] != CODEX_180 or screen.launch_key != key
            or key[:2] != (getattr(pane, 'id', None), getattr(pane, 'pid', None))
            or getattr(pane, 'dead', None) is not False or getattr(pane, 'in_mode', None) is not False
            or not codex_queue_supported(CODEX_180, size, screen.shows.get('model'), screen.shows.get('effort'))
            or screen.frame_width != size[0] or len(screen.text.removesuffix('\n').split('\n')) != size[1]
            or not idle.at_rest(screen) or background_180_steps(screen) != ((), 'passed', 'ended')):
        return 'Its screen is not the measured ended rest of this launch'
    return None


def unproved(act: str) -> str:
    return (f'Its running program is not proved to be {_read_versions()}, the versions whose screens show '
            f'what waits, so {act} could lose input')


_PROVED: dict[tuple, str] = {}  # executable identity -> the sha256 of its bytes, this process only


def identity(info) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _measured(path: str, info, expected: str = CODEX_SHA256) -> bool:
    """Whether the executable a process runs is the measured release ``expected`` names, by its bytes. A running
    executable cannot be written (ETXTBSY), so its identity, once proved, stands for its bytes while that process
    runs."""
    key = identity(info)
    if key not in _PROVED:
        digest = hashlib.sha256()
        with open(path, 'rb') as stream:
            if identity(os.fstat(stream.fileno())) != key:
                return False
            for block in iter(lambda: stream.read(1 << 20), b''):
                digest.update(block)
        _PROVED[key] = digest.hexdigest()
    return _PROVED[key] == expected


def executables(launched) -> tuple | None:
    """The preview program's executables in the launch's process tree, by pid and identity, each proved the measured
    release of the launch's own version; None where one is not, or cannot be read, or none runs."""
    from .. import jail_end
    expected = CODEX_DIGESTS.get(getattr(launched, 'version', None))
    if expected is None:
        return None
    found = []
    for pid in sorted(jail_end.snapshot(launched)):
        try:
            name = os.readlink(f'/proc/{pid}/exe')
        except OSError:
            if launched.version == CODEX_180:
                return None  # the one measured program must be identifiable throughout its tree
            continue  # a process that has ended, or not this user's: not the program
        if os.path.basename(name.removesuffix(' (deleted)')) != CODEX_EXECUTABLE:
            continue  # a helper of the program, or the jail around it
        if name.endswith(' (deleted)'):
            return None  # replaced since it started: its bytes cannot be read again
        try:
            info = os.stat(f'/proc/{pid}/exe')
            if not _measured(f'/proc/{pid}/exe', info, expected):
                return None
        except OSError:
            return None
        found.append((pid, identity(info)))
    if launched.version == CODEX_180 and len(found) != 1:
        return None
    return tuple(found) or None
