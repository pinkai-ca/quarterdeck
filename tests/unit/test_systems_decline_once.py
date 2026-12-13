"""A systems seat presses the one-time No of Claude's measured permission prompt on a crew seat (law: one-door).

Under the screen rule of 12 December 2026: a decline grants and trusts nothing, so a systems seat
may press the prompt's plain No; its Yes, every choice that lasts beyond the prompt and a No that wraps on into more
words stay refused and go to the desk as before; a trust prompt's No ends the program and stays refused; a human's
session is refused as always. The prompt's shape is taken from the frame the guard refused on 13 December (its rows
narrowed, its command replaced): generated, inert screens only.
"""

import pytest

from quarterdeck import acts, door as doormod
from quarterdeck.harness.claude import PERMISSION_QUESTION, TRUST_QUESTION

from tests.unit.test_desk_press import (DESK_TOLD, LASTING, PROMPT, TRUST, WORKING, acts_of, press,  # noqa: F401
                                        ship, told)
from tests.unit.test_desk_press_countdown_claude_gates import frame, ticking

# The measured prompt as Claude Code drew it at the refusal: a warning, the question, a plain Yes and a plain No, a
# blank row and its key hints.
MEASURED = (" │ rm -f \"$FIRST\"\n"
            " │ Claude Code can't be sure it read this command the way the shell will, so it can't rule out a\n"
            " │ dangerous removal.\n\n"
            " Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel · Tab to amend\n")
WRAPPED_NO = ("  Bash command\n\n    rm -f \"$FIRST\"\n    Remove a generated file\n\n  Do you want to proceed?\n"
              "  ❯ 1. Yes\n    2. No, and tell Claude what to do\n       differently (esc)\n")


def read(svc):
    return acts._frame(doormod.Door(svc.seat("crew")))[1]


@pytest.mark.parametrize("screen, choice, key", [(MEASURED, "2. No", "2"), (PROMPT, "2. No", "2")])
def test_systems_presses_the_one_time_no_recorded_first_and_the_held_delivery_is_tried(ship, screen, choice, key,
                                                                                       monkeypatch):
    svc, live = ship
    live["screen"] = screen
    assert read(svc).interruption is PERMISSION_QUESTION, "the measured prompt"
    retried = []
    monkeypatch.setattr(svc, "screen_acted", lambda seat, act: retried.append((seat.name, act["choice"])),
                        raising=False)
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    line = press(svc, choice, "sentry")
    assert live["sent"] == [("keys", (key,))], line
    assert live["record_at_send"][0] == 1, "the act was on the record before the key"  # law: one-door
    first, outcome = acts_of(svc.seat("crew"))
    assert first["caller"] == "sentry" and first["choice"] == choice and first["outcome"] == "pressing"
    assert outcome["outcome"] == "pressed" and line.startswith(f"crew: pressed {choice!r} by key {key}")
    assert retried == [("crew", choice)], "the held delivery is tried again at once"
    assert told(svc.seat("crew")) == [], "a decline it may press tells nobody"


def test_the_guard_lets_through_only_the_plain_no_of_the_measured_prompt(ship):
    svc, live = ship
    live["screen"] = MEASURED
    screen = read(svc)
    assert acts.guard(screen, choice="2. No", program="claude") is None
    assert acts.declines_once(screen, "2. No", "claude")
    assert acts.guard(screen, choice="1. Yes", program="claude") == (
        "its screen is the measured 'permission prompt', which grants a permission")
    assert not acts.declines_once(screen, "2. No", "codex"), "another program's form is not measured: no guessed match"
    assert acts.guard(screen, line="no", program="claude") is not None, "a typed line is never this decline"


@pytest.mark.parametrize("screen, choice", [
    (PROMPT, "1. Yes"),
    (MEASURED, "1. Yes"),
    (LASTING, "1. Yes"),
    (LASTING, "2. Yes"),  # Yes, and don't ask again for rm commands in ...
    (LASTING, "Yes, and don't ask again"),
    (LASTING, "3. Yes"),  # Yes, allow all edits during this session
    (LASTING, "4. Yes"),  # Yes, and don't / ask again, wrapped
    (LASTING, "5. No"),  # No, and tell the program what to do differently: it opens a box to type into
    (WRAPPED_NO, "2. No"),  # the same, wrapped onto its next row
    (LASTING, "/generated/folder"),  # a row that is no Yes or No
    (LASTING, "Do you want to proceed?"),
])
def test_every_other_choice_stays_refused_and_goes_to_the_desk(ship, screen, choice):
    svc, live = ship
    live["screen"] = screen
    live["mouse"] = {"sgr": True, "button": True}  # a row with no label of its own would be clicked, were it allowed
    assert read(svc).interruption is PERMISSION_QUESTION
    line = press(svc, choice, "sentry")
    assert line.startswith("refused: its screen is the measured 'permission prompt', which grants a permission; ")
    assert DESK_TOLD in line and "the desk is told (" in line
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == [] and len(told(svc.seat("crew"))) == 1


def test_a_no_that_wraps_on_is_not_a_plain_no():
    assert acts.one_time(WRAPPED_NO, "2. No"), "one_time alone lets the desk press it"
    assert acts.plain(acts.option(WRAPPED_NO, "2. No")) != "no"
    assert acts.plain(acts.option(MEASURED, "2. No")) == "no", "a blank row ends the option before its key hints"


def test_a_trust_prompts_no_stays_refused(ship):
    svc, live = ship
    live["screen"] = TRUST
    assert read(svc).interruption is TRUST_QUESTION
    line = press(svc, "2. No", "sentry")
    assert line.startswith("refused: its screen is the measured 'trust dialog', which trusts a path or folder")
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == []


def test_a_persons_session_is_refused_as_before(ship):
    svc, live = ship
    line = press(svc, "2. No", "sentry", seat="person")
    assert line == "refused: person sits in a human's session; nothing is pressed or typed there, whoever asks"
    assert live["sent"] == [] and acts_of(svc.seat("person")) == []


def test_the_systems_decline_stands_the_ticking_countdown(ship, monkeypatch):
    svc, live = ticking(ship, monkeypatch, frame("0:32"), frame("0:31"))
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    line = press(svc, "2. No", "sentry")
    assert live["sent"] == [("keys", ("2",))], line
    assert acts_of(svc.seat("crew"))[-1]["outcome"] == "pressed"


def test_any_other_change_between_the_reads_still_refuses(ship, monkeypatch):
    first = frame("0:32")
    svc, live = ticking(ship, monkeypatch, first, first.replace("2. No", "2. Yes"))
    line = press(svc, "2. No", "sentry")
    assert line == "refused: crew's screen changed while it was read; nothing is pressed"
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == []
