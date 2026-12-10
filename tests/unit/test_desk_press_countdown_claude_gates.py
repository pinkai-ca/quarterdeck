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

    def tick(door, screen, **kw):
        live["screen"] = second
        return real(door, screen, **kw)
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


@pytest.mark.parametrize("before, after, box, countdown, stands", [
    (PERMISSION_QUESTION, PERMISSION_QUESTION, (None, None), True, True),
    (PERMISSION_QUESTION, PERMISSION_QUESTION, (None, None), False, False),  # any other caller: the strict frame
    (None, None, (None, None), True, False),  # a ticking row on a screen that is no measured prompt
    (PERMISSION_QUESTION, None, (None, None), True, False),  # the prompt is no longer read as such
    (PERMISSION_QUESTION, PERMISSION_QUESTION, (None, "text"), True, False),  # a box appeared
])
def test_the_rule_holds_only_for_its_caller_on_the_same_measured_prompt(monkeypatch, before, after, box, countdown,
                                                                         stands):
    from types import SimpleNamespace
    first = SimpleNamespace(text=frame("1:06"), interruption=before, box=box[0])
    again = SimpleNamespace(text=frame("1:05"), interruption=after, box=box[1])
    monkeypatch.setattr(acts.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(acts, "_frame", lambda door: ("pane", again))
    door = SimpleNamespace(seat=SimpleNamespace(harness=SimpleNamespace(name="claude")))
    assert acts._settled(door, first, countdown=countdown) == (("pane", again) if stands else (None, None))
    assert acts._settled(door, SimpleNamespace(text=again.text, interruption=after, box=box[1])) == ("pane", again)


def test_only_the_desks_press_asks_for_the_countdown_rule(ship, monkeypatch):
    """The desk's authorized press on its measured prompt asks for it; a systems seat's press and every typed line
    keep the strict frame."""
    from tests.unit.test_desk_press import BENIGN_DIALOG
    svc, live = ship
    asked = []
    real = acts._settled
    monkeypatch.setattr(acts, "_settled", lambda door, screen, **kw: asked.append(kw) or real(door, screen, **kw))
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    live["screen"] = frame("1:06")
    press(svc, "2. No", "desk")
    live["screen"] = BENIGN_DIALOG
    press(svc, "Continue", "sentry")
    live["screen"] = "\n❯ \n"
    svc.answer(dict(kind="type", seat="crew", line="synthetic line", caller="sentry"))
    assert asked[0] == {"countdown": True} and all(not kw.get("countdown") for kw in asked[1:]), asked
    assert len(asked) >= 2


def place(rows):
    return "\n".join(rows) + "\n"


HEAD = ["  Bash command", "", "    rm -f \"$FIRST\" \"$SECOND\"", "    Remove two generated files", ""]
TAIL = ["", "  Do you want to proceed?", "  ❯ 1. Yes", "    2. No"]


def row(clock, tail=AUTO_BLOCK_TAIL, indent="  "):
    return f"{indent}{AUTO_BLOCK_LEAD}{clock}{tail}"


@pytest.mark.parametrize("why, rows", [
    ("below the choices", HEAD + TAIL[1:] + ["", row("{}")]),
    ("a row between it and the question", HEAD + [row("{}"), "", "  Synthetic line", "  Do you want to proceed?",
                                                  "  ❯ 1. Yes", "    2. No"]),
    ("no blank row before the question", HEAD + [row("{}")] + TAIL[1:]),
    ("the question at another indent", HEAD + [row("{}"), "", "   Do you want to proceed?", "  ❯ 1. Yes"]),
    ("no first choice after the question", HEAD + [row("{}"), "", "  Do you want to proceed?", "    2. No"]),
    ("a wrap whose rest is missing", HEAD + [row("{}", AUTO_BLOCK_TAIL[:22])] + TAIL),
    ("a wrap whose rest differs", HEAD + [row("{}", AUTO_BLOCK_TAIL[:22]), "  an attended session"] + TAIL),
    ("a wrap whose rest is indented otherwise", HEAD + [row("{}", AUTO_BLOCK_TAIL[:22]), "    an unattended session"]
     + TAIL),
    ("a tail that is no start of the warning", HEAD + [row("{}", ", to avoid holding up a session")] + TAIL),
])
def test_the_countdown_must_stand_at_its_measured_place(why, rows):
    first, second = (place(rows).replace("{}", clock) for clock in ("1:06", "1:05"))
    assert not countdown_tick(first, second), why
    control = place(HEAD + [row("{}")] + TAIL)
    assert countdown_tick(*(control.replace("{}", clock) for clock in ("1:06", "1:05"))), "the measured place passes"


def test_every_other_character_is_compared_as_read():
    first, second = frame("1:06"), frame("1:05")
    assert countdown_tick(first, second)
    assert not countdown_tick(first, second.replace(AUTO_BLOCK_TAIL, AUTO_BLOCK_TAIL + " ")), "a trailing space"
    assert not countdown_tick(first, second.replace(f"  {AUTO_BLOCK_LEAD}", f"  {AUTO_BLOCK_LEAD}".replace("  ", "\t", 1)))


def test_the_generated_frame_reads_as_the_measured_permission_prompt(ship):
    svc, live = ship
    live["screen"] = frame("1:06")
    _, screen = acts._frame(acts_door(svc))
    assert screen.interruption is PERMISSION_QUESTION and screen.box is None


def acts_door(svc):
    from quarterdeck import door as doormod
    return doormod.Door(svc.seat("crew"))
