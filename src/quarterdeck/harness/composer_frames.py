"""A program's own composer frame, as its adapter's screen reader names it: never a dialog's frame.

The systems seat's guard (acts.py) reads a dialog's words from the nearest top-frame row above its act. A program
that draws its own composer in such a frame would hide a question above it, so its adapter names that frame here.
Only Grok draws its composer so; every other program names none.

A typed line goes into a box, not a dialog. OpenCode and pi draw their box with no frame the guard takes for a
dialog's top, so the guard read their whole screen, the model's own earlier words included. Their adapters name the
rows of their own input frame instead (typing_frame), which the guard reads alone on an idle screen whose box is read
and empty with no dialog drawn. A frame is matched by its layout, and a later release could draw the same layout with
a question above it that the measured one never showed; so the frame is named only for a launched version whose frame
was measured (each adapter's TYPING_FRAME_VERSIONS). Adopting a new release means measuring its frame, and its
permission question still refused under the frame, then adding its version there.
"""
from __future__ import annotations


def own_composer(program: str | None, rows: list[str]) -> tuple[int, int] | None:
    """The rows of the program's own composer frame, its top to its bottom border, or None where it names none."""
    if program == "grok":
        from . import grok_screen
        return grok_screen.composer_rows(rows)
    return None


def typing_frame(program: str | None, rows: list[str], version: str | None) -> list[int] | None:
    """The rows of the program's own input frame that the typing guard reads, as its adapter's screen reader names
    them: OpenCode's and pi's measured frames, on a launched VERSION whose frame was measured; None for every other
    program, for a version unmeasured, unknown or unreadable, and wherever the frame is not drawn as measured."""
    if program == "opencode":
        from . import opencode as adapter
    elif program == "pi":
        from . import pi as adapter
    else:
        return None
    if not isinstance(version, str) or version not in adapter.TYPING_FRAME_VERSIONS:
        return None
    return adapter.typing_rows(rows)
