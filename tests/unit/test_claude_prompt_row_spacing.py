"""Claude's auto-block countdown stands one or two blank rows above the question (law: one-door).

Every captured 2.1.331 frame of the measured permission prompt with a ticking countdown shows the warning row, two
blank rows, the question at the warning's indent and the first choice; the rule had allowed one blank row alone, so the
settle check refused every press on that form as a changed screen. The rule now allows one or two blank rows there and
nothing else. The guard's verdicts are unchanged. The frames are generated in the captured shape, their rows narrowed
and their command replaced: inert screens only.
"""

import pytest

from quarterdeck import acts, door as doormod
from quarterdeck.harness.claude import PERMISSION_QUESTION
from quarterdeck.harness.claude_prompt import AUTO_BLOCK_LEAD, AUTO_BLOCK_TAIL, countdown_tick

from tests.unit.test_desk_press import DESK_TOLD, WORKING, acts_of, press, ship, told  # noqa: F401
from tests.unit.test_desk_press_countdown_claude_gates import CHANGED, frame, ticking


def captured(clock, *, blanks=2, wrapped=None, between="", indent=" "):
    """The captured shape: the reason rows, the countdown row, BLANKS blank rows, the question at the same indent, a
    plain Yes and No, a blank row and the key hints."""
    warning = f"{indent}{AUTO_BLOCK_LEAD}{clock}{AUTO_BLOCK_TAIL}"
    if wrapped is not None:
        rest = AUTO_BLOCK_TAIL[wrapped:].strip()
        warning = f"{indent}{AUTO_BLOCK_LEAD}{clock}{AUTO_BLOCK_TAIL[:wrapped]}\n{indent}{rest}"
    return (" │ rm -f \"$FIRST\"\n"
            " │ Claude Code can't be sure it read this command the way the shell will, so it can't rule out a\n"
            " │ dangerous removal.\n"
            + warning + "\n" + "\n" * blanks
            + f"{indent}Do you want to proceed?\n{between}{indent}❯ 1. Yes\n{indent}  2. No\n\n"
            + f"{indent}Esc to cancel · Tab to amend\n")


def read(svc):
    return acts._frame(doormod.Door(svc.seat("crew")))[1]


@pytest.mark.parametrize("first, second", [
    (captured("0:14"), captured("0:13")),
    (captured("1:00"), captured("0:59")),
    (captured("0:01"), captured("0:00")),
    (captured("0:14", wrapped=22), captured("0:13", wrapped=22)),  # a narrow pane wraps the row after its digits
    (captured("0:14", blanks=1), captured("0:13", blanks=1)),
    (frame("1:06"), frame("1:05")),  # the one-blank form as before
])
def test_one_or_two_blank_rows_tick(first, second):
    assert countdown_tick(first, second)


def test_the_captured_form_has_two_blank_rows_above_the_question():
    """The cause: the rule had asked for the question on the row after one blank row."""
    first, second = captured("0:14"), captured("0:13")
    rows = first.split("\n")
    at = next(index for index, text in enumerate(rows) if AUTO_BLOCK_LEAD in text)
    assert rows[at + 1:at + 4] == ["", "", " Do you want to proceed?"]
    assert countdown_tick(first, second)


@pytest.mark.parametrize("why, first, second", [
    ("three blank rows", captured("0:14", blanks=3), captured("0:13", blanks=3)),
    ("no blank row", captured("0:14", blanks=0), captured("0:13", blanks=0)),
    ("a blank row between the question and the first choice", captured("0:14", between="\n"),
     captured("0:13", between="\n")),
    ("one blank row above the question and one below it", captured("0:14", blanks=1, between="\n"),
     captured("0:13", blanks=1, between="\n")),
    ("a blank row of spaces", captured("0:14").replace("session\n\n", "session\n \n"),
     captured("0:13").replace("session\n\n", "session\n \n")),
    ("a row between the blank rows", captured("0:14").replace("session\n\n\n", "session\n\n Synthetic line\n\n"),
     captured("0:13").replace("session\n\n\n", "session\n\n Synthetic line\n\n")),
    ("the question at another indent", captured("0:14").replace(" Do you", "  Do you"),
     captured("0:13").replace(" Do you", "  Do you")),
    ("the countdown went up", captured("0:13"), captured("0:14")),
    ("the countdown jumped", captured("0:14"), captured("0:11")),
    ("another row changed too", captured("0:14"), captured("0:13").replace("removal", "deletion")),
])
def test_every_other_place_or_change_still_refuses(why, first, second):
    assert not countdown_tick(first, second), why


def test_the_captured_shape_reads_as_the_measured_permission_prompt(ship):
    svc, live = ship
    live["screen"] = captured("0:14")
    screen = read(svc)
    assert screen.interruption is PERMISSION_QUESTION and screen.box is None


@pytest.mark.parametrize("choice, caller", [("2. No", "desk"), ("1. Yes", "desk"), ("2. No", "sentry")])
def test_the_press_settles_on_the_two_blank_form_while_it_ticks(ship, monkeypatch, choice, caller):
    """The desk's one-time press and Systems' one-time No: both were refused as a changed screen."""
    svc, live = ticking(ship, monkeypatch, captured("0:14"), captured("0:13"))
    monkeypatch.setattr(svc, "screen_acted", lambda seat, act: None, raising=False)
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    line = press(svc, choice, caller)
    key = choice[0]
    assert live["sent"] == [("keys", (key,))], line
    first, outcome = acts_of(svc.seat("crew"))
    assert first["outcome"] == "pressing" and outcome["outcome"] == "pressed"
    assert told(svc.seat("crew")) == []


def test_three_blank_rows_while_it_ticks_still_refuse(ship, monkeypatch):
    svc, live = ticking(ship, monkeypatch, captured("0:14", blanks=3), captured("0:13", blanks=3))
    assert press(svc, "2. No", "desk") == CHANGED
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == []


@pytest.mark.parametrize("choice, verdict", [
    ("2. No", None),
    ("1. Yes", "its screen is the measured 'permission prompt', which grants a permission"),
])
def test_the_guards_verdicts_are_unchanged(ship, choice, verdict):
    svc, live = ship
    for blanks in (1, 2):
        live["screen"] = captured("0:14", blanks=blanks)
        assert acts.guard(read(svc), choice=choice, program="claude") == verdict, blanks


def test_systems_yes_on_the_two_blank_form_still_goes_to_the_desk(ship, monkeypatch):
    svc, live = ticking(ship, monkeypatch, captured("0:14"), captured("0:13"))
    line = press(svc, "1. Yes", "sentry")
    assert line.startswith("refused: its screen is the measured 'permission prompt', which grants a permission; ")
    assert DESK_TOLD in line and "the desk is told (" in line
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == [] and len(told(svc.seat("crew"))) == 1
