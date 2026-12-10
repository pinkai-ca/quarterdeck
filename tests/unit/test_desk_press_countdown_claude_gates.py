"""The desk's press reaches Claude's permission prompt while its auto-block countdown runs (law: one-door).

A prompt with a deadline re-renders its warning row every second (2.1.331: chunk-8qrqaw7x.js renders
"\\u26a0 Claude Code will automatically block this request in M:SS, to avoid holding up an unattended session"
above "Do you want to proceed?", the glyph from chunk-hcc9rk10.js). The two reads of the settle check are one frame
when that countdown alone went down one second; every other change still refuses. Generated, inert screens only.
"""

import pytest

from quarterdeck import acts
from quarterdeck.harness.capabilities import settled_frames
from quarterdeck.harness.claude import PERMISSION_QUESTION
from quarterdeck.harness.claude_prompt import AUTO_BLOCK_LEAD, AUTO_BLOCK_TAIL, countdown_tick

from tests.unit.test_desk_press import WORKING, acts_of, press, ship, told  # noqa: F401  (ship is the fixture)

CHANGED = "refused: crew's screen changed while it was read; nothing is pressed"


def frame(clock, *, tail=AUTO_BLOCK_TAIL, wrapped=None, extra="", lead=AUTO_BLOCK_LEAD, before="\n"):
    row = f"  {lead}{clock}{tail}"
    if wrapped is not None:
        row = f"  {lead}{clock}{AUTO_BLOCK_TAIL[:wrapped]}\n  {AUTO_BLOCK_TAIL[wrapped:].strip()}"
    return ("  Bash command\n\n    rm -f \"$FIRST\" \"$SECOND\"\n    Remove two generated files\n" + before
            + row + "\n\n" + extra + "  Do you want to proceed?\n  ❯ 1. Yes\n    2. No\n")


def ticking(ship, monkeypatch, first, second):
    """The screen reads FIRST, then SECOND at the settle check's second read."""
    svc, live = ship
    live["screen"] = first
    real = acts._settled

    def tick(door, screen):
        live["screen"] = second
        return real(door, screen)
    monkeypatch.setattr(acts, "_settled", tick)
    return svc, live


def test_the_cause_a_ticking_countdown_alone_differs_between_the_two_reads():
    first, second = frame("1:06"), frame("1:05")
    assert first != second and [a for a, b in zip(first.split("\n"), second.split("\n")) if a != b] == [
        f"  {AUTO_BLOCK_LEAD}1:06{AUTO_BLOCK_TAIL}"], "the strict comparison refused every press on such a prompt"
    assert countdown_tick(first, second) and settled_frames("claude") is countdown_tick
    assert settled_frames("codex") is None, "another program's frames still compare whole"


@pytest.mark.parametrize("first, second", [
    (frame("1:06"), frame("1:05")),
    (frame("1:00"), frame("0:59")),
    (frame("10:00"), frame("9:59")),
    (frame("0:01"), frame("0:00")),
    (frame("1:06", wrapped=22), frame("1:05", wrapped=22)),  # a narrow pane wraps the row after its digits
])
def test_the_desk_presses_while_the_countdown_ticks(ship, monkeypatch, first, second):
    svc, live = ticking(ship, monkeypatch, first, second)
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    line = press(svc, "1. Yes", "desk")
    assert live["sent"] == [("keys", ("1",))], line
    record, outcome = acts_of(svc.seat("crew"))
    assert record["screen"] == second.rstrip("\n") or second.startswith(record["screen"]), "the later read is recorded"
    assert outcome["outcome"] == "pressed" and told(svc.seat("crew")) == []


@pytest.mark.parametrize("second", [
    frame("1:06"),  # unchanged: one frame as before
])
def test_an_unchanged_prompt_still_presses(ship, monkeypatch, second):
    svc, live = ticking(ship, monkeypatch, frame("1:06"), second)
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    assert press(svc, "2. No", "desk").startswith("crew: pressed '2. No' by key 2")


@pytest.mark.parametrize("why, first, second", [
    ("another row changed too", frame("1:06"), frame("1:05").replace("two generated", "three generated")),
    ("the countdown is gone", frame("1:06"), frame("1:05").replace(f"  {AUTO_BLOCK_LEAD}1:05{AUTO_BLOCK_TAIL}\n\n", "")),
    ("the countdown moved", frame("1:06"), frame("1:05", before="\n\n")),
    ("the countdown went up", frame("1:05"), frame("1:06")),
    ("the countdown jumped", frame("1:06"), frame("1:03")),
    ("its words changed", frame("1:06"), frame("1:05", lead=AUTO_BLOCK_LEAD.replace("block", "deny"))),
    ("its tail changed", frame("1:06"), frame("1:05", tail=", to keep a session moving")),
    ("its indent changed", frame("1:06"), frame("1:05").replace(f"  {AUTO_BLOCK_LEAD}", f"   {AUTO_BLOCK_LEAD}")),
    ("the coarse form", frame("about 1 minute", tail=AUTO_BLOCK_TAIL), frame("about 2 minutes")),
    ("the prompt is gone", frame("1:06"), WORKING),
    ("the prompt timed out", frame("0:00"), "  Bash command\n\n  No one answered the permission prompt for this call\n"),
])
def test_every_other_change_still_refuses(ship, monkeypatch, why, first, second):
    svc, live = ticking(ship, monkeypatch, first, second)
    assert press(svc, "1. Yes", "desk") == CHANGED, why
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == [], why
    assert not countdown_tick(first, second), why


@pytest.mark.parametrize("before, after, box, stands", [
    (PERMISSION_QUESTION, PERMISSION_QUESTION, (None, None), True),
    (None, None, (None, None), False),  # a ticking row on a screen that is no measured prompt
    (PERMISSION_QUESTION, None, (None, None), False),  # the prompt is no longer read as such
    (PERMISSION_QUESTION, PERMISSION_QUESTION, (None, "text"), False),  # a box appeared
])
def test_the_rule_holds_only_on_the_same_measured_prompt(monkeypatch, before, after, box, stands):
    from types import SimpleNamespace
    first = SimpleNamespace(text=frame("1:06"), interruption=before, box=box[0])
    again = SimpleNamespace(text=frame("1:05"), interruption=after, box=box[1])
    monkeypatch.setattr(acts.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(acts, "_frame", lambda door: ("pane", again))
    door = SimpleNamespace(seat=SimpleNamespace(harness=SimpleNamespace(name="claude")))
    assert acts._settled(door, first) == (("pane", again) if stands else (None, None))


def test_the_generated_frame_reads_as_the_measured_permission_prompt(ship):
    svc, live = ship
    live["screen"] = frame("1:06")
    _, screen = acts._frame(acts_door(svc))
    assert screen.interruption is PERMISSION_QUESTION and screen.box is None


def acts_door(svc):
    from quarterdeck import door as doormod
    return doormod.Door(svc.seat("crew"))
