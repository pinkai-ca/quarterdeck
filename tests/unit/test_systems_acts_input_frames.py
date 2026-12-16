"""The systems seat's guard on a line typed into an idle OpenCode or pi seat reads the program's own input frame alone.

Neither program draws its box in a frame the guard takes for a dialog's top, so the guard read the whole screen: the
model's earlier words, and OpenCode's own footer ('ctrl+p commands'), read as a question that grants a permission,
and no line could be typed. Their adapters now name their measured input frames (OpenCode 1.19.5's session layout,
pi 0.74.2 and 0.79.0), which the guard reads alone where the box is read and empty, nothing works or waits, and no
dialog is drawn. Every other screen reads as before, and the typed line itself is always checked. The screens are the
measured fixtures with synthetic words drawn in; nothing is sent to any program.
"""

from pathlib import Path

import pytest

from quarterdeck import acts
from quarterdeck.harness import composer_frames
from quarterdeck.harness.opencode import OpenCodeHarness
from quarterdeck.harness.pi import PiHarness

FIXTURES = Path(__file__).parents[1] / "fixtures"
OPENCODE = (FIXTURES / "opencode/1.19.5/idle.txt").read_text()
PI = (FIXTURES / "pi/0.79.0/idle-256.txt").read_text()
LINE = ("Your last reply stopped at its output limit. Continue from exactly where it stopped and finish the order, "
        "keeping the rest short.")
WORDS = "I will write the file, run the command, then edit the tool settings."
PERMISSION_LINE = "Allow it to write and run the command."
MEASURED = {"opencode": "1.19.5", "pi": "0.79.0"}  # the launched version each fixture was measured on


def opencode(text: str = OPENCODE, *, reply: str = WORDS) -> str:
    """The measured idle OpenCode screen, the model's reply ('READY') replaced by REPLY."""
    assert "     READY" in text
    return text.replace("     READY", "     " + reply, 1)


def pi(text: str = PI, *, reply: str = WORDS) -> str:
    """The measured idle pi screen, the model's reply ('Sample reply.') replaced by REPLY."""
    assert " Sample reply." in text
    return text.replace(" Sample reply.", " " + reply, 1)


def above_box(text: str, dialog: list[str], program: str) -> str:
    """TEXT with DIALOG drawn a blank row above the program's box, so the box is still read and empty."""
    rows = text.rstrip("\n").split("\n")
    frame = composer_frames.typing_frame(program, rows, MEASURED[program])
    rows[frame[0]:frame[0]] = dialog + [""]
    return "\n".join(rows) + "\n"


def guarded(text: str, program: str, line: str = LINE, version: str | None = None):
    harness = OpenCodeHarness() if program == "opencode" else PiHarness()
    return acts.guard(harness.screen(text), line=line, program=program, version=version or MEASURED[program])


# -- OpenCode 1.19.5 ----------------------------------------------------------------------------------------------

def test_an_idle_opencode_box_under_the_models_common_words_takes_the_line():
    text = opencode()
    shown = OpenCodeHarness().screen(text)
    assert shown.box == "" and shown.working is False and shown.queued == 0
    rows = shown.text.rstrip("\n").split("\n")
    frame = composer_frames.typing_frame("opencode", rows, "1.19.5")
    assert [rows[y].strip()[:1] for y in frame] == ["┃"] * len(frame), "the box's bars and its status row alone"
    assert "Build auto" in rows[frame[-1]] and WORDS not in "\n".join(rows[y] for y in frame)
    assert acts._kind(text) is not None, "the whole screen still reads as a permission"
    assert guarded(text, "opencode") is None


@pytest.mark.parametrize("fixture", ["idle.txt", "idle-long-transcript.txt", "resumed.txt"])
def test_every_measured_idle_opencode_session_screen_takes_the_line(fixture):
    """Before this change the footer's own 'ctrl+p commands' refused every line into an idle OpenCode seat."""
    assert guarded((FIXTURES / "opencode/1.19.5" / fixture).read_text(), "opencode") is None


def test_an_opencode_question_with_those_words_is_still_refused():
    text = (FIXTURES / "opencode/1.19.5/question-tool.txt").read_text().replace(
        "Which synthetic option should be used?", "Should I write the file and run the command?")
    shown = OpenCodeHarness().screen(text)
    assert shown.box is None and shown.interruption is not None
    assert guarded(text, "opencode") is not None


@pytest.mark.parametrize("dialog", [
    ["  ┃  Permission required: write src/x.py and run the command", "  ┃  enter confirm  esc reject"],
    ["  ╭──────────────────────────╮", "  │ Allow this tool to run?  │", "  │ 1. Yes   2. No           │",
     "  ╰──────────────────────────╯"],
], ids=["key-hints", "framed"])
def test_a_dialog_drawn_above_an_idle_opencode_box_is_read_and_refused(dialog):
    text = above_box(opencode(reply="Done."), dialog, "opencode")
    shown = OpenCodeHarness().screen(text)
    assert shown.box == "", "the box is still read, and empty"
    assert acts.typing_frame(shown, "opencode", "1.19.5") is None
    reason = guarded(text, "opencode")
    assert reason is not None and "its screen reads as a question that grants a permission" in reason
    assert "the program's own input frame" not in reason


@pytest.mark.parametrize("change", ["footer", "fresh", "working", "box-text"])
def test_an_opencode_screen_whose_frame_is_not_read_as_measured_reads_whole_as_before(change):
    if change == "footer":
        text = opencode().replace("  ctrl+p commands", "  ctrl+p command list")
    elif change == "fresh":
        text = (FIXTURES / "opencode/1.19.5/fresh.txt").read_text()
    elif change == "working":
        text = opencode((FIXTURES / "opencode/1.19.5/working.txt").read_text(), reply=WORDS) \
            if "     READY" in (FIXTURES / "opencode/1.19.5/working.txt").read_text() \
            else (FIXTURES / "opencode/1.19.5/working.txt").read_text()
    else:
        rows = opencode().rstrip("\n").split("\n")
        frame = composer_frames.typing_frame("opencode", rows, "1.19.5")
        rows[frame[1]] = rows[frame[1]].replace("┃", "┃  a draft line", 1)
        text = "\n".join(rows) + "\n"
    shown = OpenCodeHarness().screen(text)
    assert acts.typing_frame(shown, "opencode", "1.19.5") is None
    reason = guarded(text, "opencode")
    assert reason is not None and "the whole screen says" in reason


def test_a_line_that_itself_grants_a_permission_is_refused_into_an_idle_opencode_box():
    reason = guarded(opencode(reply="Done."), "opencode", line=PERMISSION_LINE)
    assert reason is not None and reason.startswith(f"the line {PERMISSION_LINE!r}")


# -- pi 0.79.0 and 0.74.2 -----------------------------------------------------------------------------------------

def test_an_idle_pi_box_under_the_models_common_words_takes_the_line():
    text = pi()
    shown = PiHarness().screen(text)
    assert shown.box == "" and shown.working is False
    rows = shown.text.rstrip("\n").split("\n")
    frame = composer_frames.typing_frame("pi", rows, "0.79.0")
    assert rows[frame[0]].startswith("─") and rows[frame[-1]].startswith("─"), "its two rules and the rows between"
    assert acts._kind(text) is not None and guarded(text, "pi") is None


@pytest.mark.parametrize("fixture", ["0.79.0/idle-256.txt", "0.74.2/idle.txt", "0.74.2/idle-long-transcript.txt"])
def test_every_measured_idle_pi_screen_takes_the_line(fixture):
    assert guarded((FIXTURES / "pi" / fixture).read_text(), "pi", version=fixture.split("/")[0]) is None


def test_a_dialog_drawn_above_an_idle_pi_box_is_read_and_refused():
    text = above_box(pi(reply="Done."), [" Allow the tool to write the file?", " ↑↓ select  enter confirm  esc cancel"],
                     "pi")
    shown = PiHarness().screen(text)
    assert shown.box == "" and acts.typing_frame(shown, "pi", "0.79.0") is None
    reason = guarded(text, "pi")
    assert reason is not None and "the whole screen says" in reason


def test_a_pi_screen_whose_frame_is_not_drawn_as_measured_reads_whole_as_before():
    rows = pi().rstrip("\n").split("\n")
    footer = max(y for y, row in enumerate(rows) if row.strip())
    del rows[footer - 1]  # no working directory between the bottom rule and the footer
    text = "\n".join(rows) + "\n"
    assert composer_frames.typing_frame("pi", text.rstrip("\n").split("\n"), "0.79.0") is None
    reason = guarded(text, "pi")
    assert reason is not None and "the whole screen says" in reason


def test_a_line_that_itself_grants_a_permission_is_refused_into_an_idle_pi_box():
    reason = guarded(pi(reply="Done."), "pi", line=PERMISSION_LINE)
    assert reason is not None and reason.startswith(f"the line {PERMISSION_LINE!r}")


# -- every other program ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("program", [None, "claude", "codex", "grok", "antigravity", "muse", "fake"])
def test_no_other_program_names_an_input_frame(program):
    for text in (opencode(), pi()):
        for version in ("1.19.5", "0.74.2", "0.79.0", None):
            assert composer_frames.typing_frame(program, text.rstrip("\n").split("\n"), version) is None
