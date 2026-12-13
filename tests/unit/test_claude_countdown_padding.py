"""Claude's countdown and question rows may end in the spaces that pad them, the same in both reads (law: one-door).

The door reads the pane joined and as drawn, trailing spaces kept. In some captured 2.1.331 frames of the measured
permission prompt the countdown row is padded with spaces towards the pane's width (216 or 375 of them), and in others
the question row is (293, 450 or 452); the rule refused both. It now takes plain spaces after the whole warning on the
countdown row and after the question, provided both reads carry exactly the same padding. Every other row and any
difference in padding still compare exactly as read. The frames are generated in the captured shape, their rows
narrowed and their command replaced: inert screens only.
"""

import pytest

from quarterdeck import acts, door as doormod
from quarterdeck.harness.claude import PERMISSION_QUESTION
from quarterdeck.harness.claude_prompt import AUTO_BLOCK_LEAD, AUTO_BLOCK_TAIL, countdown_tick

from tests.unit.test_claude_prompt_row_spacing import captured
from tests.unit.test_desk_press import DESK_TOLD, WORKING, acts_of, press, ship, told  # noqa: F401
from tests.unit.test_desk_press_countdown_claude_gates import CHANGED, ticking


def padded(clock, pad, *, question=0, blanks=2, wrapped=None, rest=0):
    """The captured shape with the countdown row padded by PAD spaces, the question row by QUESTION, and, as in every
    captured frame, the choices and the key hints padded too. With WRAPPED the warning's start ends the countdown row
    and its rest, padded by REST, is the next row."""
    warning = f" {AUTO_BLOCK_LEAD}{clock}{AUTO_BLOCK_TAIL}" + " " * pad
    if wrapped is not None:
        warning = (f" {AUTO_BLOCK_LEAD}{clock}{AUTO_BLOCK_TAIL[:wrapped]}" + " " * pad
                   + f"\n {AUTO_BLOCK_TAIL[wrapped:].strip()}" + " " * rest)
    return (" │ rm -f \"$FIRST\"\n"
            " │ Claude Code can't be sure it read this command the way the shell will, so it can't rule out a\n"
            " │ dangerous removal.\n"
            + warning + "\n" + "\n" * blanks
            + " Do you want to proceed?" + " " * question + "\n"
            + " ❯ 1. Yes" + " " * 469 + "\n   2. No" + " " * 26 + "\n\n"
            + " Esc to cancel · Tab to amend" + " " * 233 + "\n")


def read(svc):
    return acts._frame(doormod.Door(svc.seat("crew")))[1]


def test_the_cause_the_padded_tail_was_refused_as_no_measured_form():
    """The same padding on both reads, only the clock changed: the one changed row is the countdown, and its tail is
    the whole warning's tail and the spaces."""
    first, second = padded("0:14", 375), padded("0:13", 375)
    changed = [a for a, b in zip(first.split("\n"), second.split("\n")) if a != b]
    assert len(changed) == 1 and changed[0].endswith(AUTO_BLOCK_TAIL + " " * 375)
    assert countdown_tick(first, second)


@pytest.mark.parametrize("first, second", [
    (padded("0:14", 375), padded("0:13", 375)),  # the padding captured at the wider pane
    (padded("0:14", 216), padded("0:13", 216)),  # and at the narrower
    (padded("1:00", 375), padded("0:59", 375)),
    (padded("0:01", 216), padded("0:00", 216)),
    (padded("0:14", 1), padded("0:13", 1)),
    (padded("0:14", 375, blanks=1), padded("0:13", 375, blanks=1)),
    (padded("0:14", 0), padded("0:13", 0)),  # the unpadded row of the other captured frames
    (padded("0:14", 375, question=452), padded("0:13", 375, question=452)),  # the question row padded as captured
    (padded("0:14", 216, question=293), padded("0:13", 216, question=293)),  # and at the narrower pane
    (padded("0:14", 0, question=450), padded("0:13", 0, question=450)),
    (padded("0:14", 0, question=293, blanks=1), padded("0:13", 0, question=293, blanks=1)),
])
def test_the_same_padding_on_both_reads_ticks(first, second):
    assert countdown_tick(first, second)


@pytest.mark.parametrize("why, first, second", [
    ("one space fewer", padded("0:14", 375), padded("0:13", 374)),
    ("one space more", padded("0:14", 375), padded("0:13", 376)),
    ("the padding gone", padded("0:14", 375), padded("0:13", 0)),
    ("the padding come", padded("0:14", 0), padded("0:13", 375)),
    ("the other width's padding", padded("0:14", 216), padded("0:13", 375)),
    ("padding changed and the clock stood", padded("0:14", 375), padded("0:14", 374)),
    ("a tab in the padding", padded("0:14", 0).replace(AUTO_BLOCK_TAIL, AUTO_BLOCK_TAIL + " \t "),
     padded("0:13", 0).replace(AUTO_BLOCK_TAIL, AUTO_BLOCK_TAIL + " \t ")),
    ("a no-break space in the padding", padded("0:14", 0).replace(AUTO_BLOCK_TAIL, AUTO_BLOCK_TAIL + "   "),
     padded("0:13", 0).replace(AUTO_BLOCK_TAIL, AUTO_BLOCK_TAIL + "   ")),
    ("text after the padding", padded("0:14", 0).replace(AUTO_BLOCK_TAIL, AUTO_BLOCK_TAIL + "   x"),
     padded("0:13", 0).replace(AUTO_BLOCK_TAIL, AUTO_BLOCK_TAIL + "   x")),
    ("the question's padding changed", padded("0:14", 375, question=452), padded("0:13", 375, question=451)),
    ("the question's padding gone", padded("0:14", 216, question=293), padded("0:13", 216, question=0)),
    ("the question's padding come", padded("0:14", 0), padded("0:13", 0, question=293)),
    ("a tab after the question", padded("0:14", 0).replace("proceed?\n", "proceed? \t\n"),
     padded("0:13", 0).replace("proceed?\n", "proceed? \t\n")),
    ("a no-break space after the question", padded("0:14", 0).replace("proceed?\n", "proceed? \u00a0\n"),
     padded("0:13", 0).replace("proceed?\n", "proceed? \u00a0\n")),
    ("text after the question's padding", padded("0:14", 0).replace("proceed?\n", "proceed?   x\n"),
     padded("0:13", 0).replace("proceed?\n", "proceed?   x\n")),
    ("the padded question at another indent", padded("0:14", 0, question=293).replace(" Do you", "  Do you"),
     padded("0:13", 0, question=293).replace(" Do you", "  Do you")),
    ("a padded blank row", padded("0:14", 375).replace("session" + " " * 375 + "\n\n", "session" + " " * 375 + "\n \n"),
     padded("0:13", 375).replace("session" + " " * 375 + "\n\n", "session" + " " * 375 + "\n \n")),
    ("the wrapped warning's rest padded", padded("0:14", 0, wrapped=22, rest=3), padded("0:13", 0, wrapped=22, rest=3)),
    ("three blank rows", padded("0:14", 375, blanks=3), padded("0:13", 375, blanks=3)),
    ("another row changed too", padded("0:14", 375), padded("0:13", 375).replace("removal", "deletion")),
])
def test_every_other_difference_or_place_still_refuses(why, first, second):
    assert not countdown_tick(first, second), why


@pytest.mark.parametrize("first, second", [
    (captured("0:14"), captured("0:13")),
    (captured("0:14", blanks=1), captured("0:13", blanks=1)),
    (captured("0:14", wrapped=22), captured("0:13", wrapped=22)),
])
def test_the_unpadded_spacing_forms_still_tick(first, second):
    assert countdown_tick(first, second)


@pytest.mark.parametrize("pad, question", [(375, 0), (375, 452), (216, 293)])
def test_the_padded_shape_reads_as_the_measured_permission_prompt(ship, pad, question):
    svc, live = ship
    live["screen"] = padded("0:14", pad, question=question)
    screen = read(svc)
    assert screen.interruption is PERMISSION_QUESTION and screen.box is None


@pytest.mark.parametrize("question", [0, 452])
@pytest.mark.parametrize("choice, caller", [("2. No", "desk"), ("1. Yes", "desk"), ("2. No", "sentry")])
def test_the_press_settles_on_the_padded_form_while_it_ticks(ship, monkeypatch, choice, caller, question):
    first, second = padded("0:14", 375, question=question), padded("0:13", 375, question=question)
    svc, live = ticking(ship, monkeypatch, first, second)
    monkeypatch.setattr(svc, "screen_acted", lambda seat, act: None, raising=False)
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    line = press(svc, choice, caller)
    assert live["sent"] == [("keys", (choice[0],))], line
    first, outcome = acts_of(svc.seat("crew"))
    assert first["outcome"] == "pressing" and outcome["outcome"] == "pressed"
    assert told(svc.seat("crew")) == []


@pytest.mark.parametrize("first, second", [
    (padded("0:14", 375), padded("0:13", 374)),
    (padded("0:14", 375, question=452), padded("0:13", 375, question=451)),
])
def test_padding_changed_while_it_ticks_still_refuses(ship, monkeypatch, first, second):
    svc, live = ticking(ship, monkeypatch, first, second)
    assert press(svc, "2. No", "desk") == CHANGED
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == []


@pytest.mark.parametrize("choice, verdict", [
    ("2. No", None),
    ("1. Yes", "its screen is the measured 'permission prompt', which grants a permission"),
])
def test_the_guards_verdicts_are_unchanged_on_the_padded_form(ship, choice, verdict):
    svc, live = ship
    for question in (0, 452):
        live["screen"] = padded("0:14", 375, question=question)
        assert acts.guard(read(svc), choice=choice, program="claude") == verdict, question


def test_systems_yes_on_the_padded_form_still_goes_to_the_desk(ship, monkeypatch):
    svc, live = ticking(ship, monkeypatch, padded("0:14", 375), padded("0:13", 375))
    line = press(svc, "1. Yes", "sentry")
    assert line.startswith("refused: its screen is the measured 'permission prompt', which grants a permission; ")
    assert DESK_TOLD in line and "the desk is told (" in line
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == [] and len(told(svc.seat("crew"))) == 1
