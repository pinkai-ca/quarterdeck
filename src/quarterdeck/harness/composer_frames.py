"""A program's own composer frame, as its adapter's screen reader names it: never a dialog's frame.

The systems seat's guard (acts.py) reads a dialog's words from the nearest top-frame row above its act. A program
that draws its own composer in such a frame would hide a question above it, so its adapter names that frame here.
Only Grok draws its composer so; every other program names none.

A typed line goes into a box, not a dialog. OpenCode and pi draw their box with no frame the guard takes for a
dialog's top, so the guard read their whole screen, the model's own earlier words included. Their adapters name the
rows of their own input frame instead (typing_frame), which the guard reads alone on an idle screen whose box is read
and empty with no dialog drawn.
"""
from __future__ import annotations


def own_composer(program: str | None, rows: list[str]) -> tuple[int, int] | None:
    """The rows of the program's own composer frame, its top to its bottom border, or None where it names none."""
    if program == "grok":
        from . import grok_screen
        return grok_screen.composer_rows(rows)
    return None


def typing_frame(program: str | None, rows: list[str]) -> list[int] | None:
    """The rows of the program's own input frame that the typing guard reads, as its adapter's screen reader names
    them: OpenCode's and pi's measured frames; None for every other program, and wherever the frame is not drawn as
    measured."""
    if program == "opencode":
        from . import opencode
        return opencode.typing_rows(rows)
    if program == "pi":
        from . import pi
        return pi.typing_rows(rows)
    return None
