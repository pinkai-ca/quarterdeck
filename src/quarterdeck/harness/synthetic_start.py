"""How a cooperating synthetic launch shows that it has started: the fake program's own acknowledgement.

The fake harness gives each launch a nonce (QD_FAKE_STARTUP_NONCE). The simulator writes it back into its home once it
has drawn its first frame (simulator.run). tmux reads the pane's output on its own, so the frame is also read from the
pane until it is complete: the fake's status line, the last row of every frame it draws. Briefed or resumed text alone
is not a frame. A frame that shows a turn working or a dialog above the box is complete as it is: nothing here waits
for idle.

Seat._survives watches an opted-in launch for its harness's start_seconds; past it the launch fails in words, never
taken as ready without its proof. A real program has no nonce: Seat._survives watches it exactly as before, and reads nothing of this module's.
"""

from pathlib import Path

NONCE_ENV = 'QD_FAKE_STARTUP_NONCE'
READY_FILE = 'synthetic-ready'


def nonce(harness, launch) -> str | None:
    """This launch's own nonce, where a synthetic harness gave it one; None for every real program."""
    if getattr(harness, 'synthetic', False) is not True:
        return None
    value = (getattr(launch, 'env', None) or {}).get(NONCE_ENV)
    return value if isinstance(value, str) and value else None


def acknowledged(home: Path, value: str) -> bool:
    """Whether the program wrote back exactly this launch's nonce: an earlier launch's never counts."""
    try:
        return (Path(home) / READY_FILE).read_text() == value
    except (OSError, UnicodeDecodeError):
        return False


def frame_complete(harness, text: str | None) -> bool:
    """Whether the captured pane shows a whole fake frame: both rules and the status line below them.

    The fake's reader gives a box only once both rules and a whole status line are read (FakeHarness.screen), so the
    parsed box alone is the proof of a drawn frame. Its work state is not asked for: Screen reads it as unknown under an
    unknown dialog even when the frame is whole (types.Screen.__post_init__), and that is no reason to doubt the draw."""
    if not text or not text.strip():
        return False
    return harness.screen(text).box is not None
