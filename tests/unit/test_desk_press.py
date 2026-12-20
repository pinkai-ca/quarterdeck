"""qd press by the desk: the measured permission prompt on a crew seat, and nothing else (law: one-door).

The guard sends Claude's measured permission prompt to the desk and refuses a systems seat there; the desk may press
a choice of exactly that screen on a seat no human owns, through the same path, recorded before the key. Synthetic
Claude seats and a stand-in tmux that records every key, paste and click in order; generated, inert screens only.
"""

import argparse
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import acts, cli, door as doormod, post, service as servicemod
from quarterdeck.harness.capabilities import desk_screens
from quarterdeck.harness.claude import LOGIN_QUESTION, PERMISSION_QUESTION, TRUST_QUESTION
from quarterdeck.service import Service
from quarterdeck.ship import Pool, SeatSpec, Session, Ship, ShipError
from quarterdeck.tmux import Pane

PROMPT = ("  Bash command\n\n    rm -f \"$FIRST\" \"$SECOND\"\n    Remove two generated files\n\n"
          "  Do you want to proceed?\n  ❯ 1. Yes\n    2. No\n")
TRUST = "  Do you trust the files in this folder?\n\n  ❯ 1. Yes, proceed\n    2. No, exit\n"
LOGIN = "  Select login method:\n\n  ❯ 1. Continue\n    2. No\n"
BENIGN_DIALOG = "  Synthetic notice from the program.\n\n  1. Continue\n  2. Not now\n"
WORDS_ONLY = "  Do you want to grant access to your files?\n\n  1. Continue\n  2. No\n"  # no measured form: words alone
WORKING = "✻ Working… (1s · esc to interrupt)\n"
DESK_TOLD = "that is the desk's to answer, never a systems seat's"


@pytest.fixture
def ship(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pool = Pool("test", "anthropic")
    seats = {"crew": SeatSpec("crew", "bridge", "operations", "claude", ("test",), cwd=tmp_path),
             "sentry": SeatSpec("sentry", "bridge", "systems", "claude", ("test",), cwd=tmp_path),
             "maker": SeatSpec("maker", "bridge", "engineer", "claude", ("test",), cwd=tmp_path),
             "lead": SeatSpec("lead", "bridge", "captain", "claude", ("test",), cwd=tmp_path),
             "builder": SeatSpec("builder", "bridge", "worker", "claude", ("test",), cwd=tmp_path),
             "desk": SeatSpec("desk", "office", "desk", "claude", ("test",), cwd=tmp_path),
             "person": SeatSpec("person", "office", "counsel", "claude", ("test",), cwd=tmp_path)}
    ship = Ship(tmp_path, "example", "operator", tmp_path, {"test": pool},
                {"bridge": Session("bridge", "Test"), "office": Session("office", "Office", human=True)}, seats)
    live = {"screen": PROMPT, "sent": [], "mouse": None, "record_at_send": [], "pane": "%1"}
    panes = {"crew": "%1", "person": "%2"}

    def capture(*a, **k):
        return live["screen"]

    def sent(kind, value):
        for name in ("crew", "person"):
            path = svc.seat(name).trusted / "acts.jsonl"
            live["record_at_send"].append(path.read_text().count("\n") if path.exists() else 0)
        live["sent"].append((kind, value))
        live.get("after", lambda kind, value: None)(kind, value)

    tmux = SimpleNamespace(pane=lambda p: Pane(p, "Test", "x", 123, 100, 30, False, False, None), capture=capture,
                           paste=lambda pane, text, bracketed=True: sent("paste", text),
                           keys=lambda pane, *keys: sent("keys", keys),
                           click=lambda pane, x, y: sent("click", (x, y)),
                           mouse_modes=lambda pane, pid: live["mouse"])
    svc = Service(ship, tmux)
    for name, pane in panes.items():
        seat = svc.seat(name)
        seat.folder.mkdir(parents=True, exist_ok=True)
        seat.trusted.mkdir(parents=True, exist_ok=True)
        launch = {"pane": pane, "pid": 123, "at": (post.now() - timedelta(minutes=1)).isoformat(),
                  "pool": "test", "argv": ["claude"], "harness": "claude", "resume": None, "version": "synthetic"}
        (seat.trusted / "launch.json").write_text(json.dumps(launch))
    monkeypatch.setattr(doormod, "ANSWER_SECONDS", 0.3)
    monkeypatch.setattr(doormod, "BOX_SECONDS", 0.3)
    monkeypatch.setattr(doormod.Door, "confirm", lambda self, text, seconds=0: doormod.Delivery("blind", "no record"))
    yield svc, live
    svc.ledger.close()


def acts_of(seat):
    path = acts.path(seat)
    return [json.loads(row) for row in path.read_text().splitlines()] if path.exists() else []


def told(seat):
    path = acts.notices(seat)
    return path.read_text().splitlines() if path.exists() else []


def press(svc, choice, caller, seat="crew"):
    return svc.answer(dict(kind="press", seat=seat, choice=choice, caller=caller))


def test_the_generated_prompt_reads_as_the_measured_permission_prompt(ship):
    svc, live = ship
    _, screen = acts._frame(doormod.Door(svc.seat("crew")))
    assert screen.interruption is PERMISSION_QUESTION and screen.box is None
    assert acts.desk_screen(screen, "claude") and desk_screens("claude") == (PERMISSION_QUESTION,)
    assert not acts.desk_screen(screen, "codex") and not acts.desk_screen(screen, None)
    assert acts.guard(screen, choice="1. Yes", program="claude") == (
        "its screen is the measured 'permission prompt', which grants a permission"), "the guard assigns it the desk"
    assert acts.guard(screen, choice="2. No", program="claude") is None, "its one-time No is a systems seat's too"


@pytest.mark.parametrize("choice, key", [("2. No", "2"), ("1. Yes", "1")])
def test_the_desk_presses_the_measured_permission_prompt_on_a_crew_seat_recorded_first(ship, choice, key):
    svc, live = ship
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    line = press(svc, choice, "desk")
    assert live["sent"] == [("keys", (key,))], "the key its own label names, once"
    assert live["record_at_send"][0] == 1, "the desk's choice was on the record before the key"  # law: one-door
    crew = svc.seat("crew")
    first, outcome = acts_of(crew)
    assert first["verb"] == "press" and first["choice"] == choice and first["caller"] == "desk"
    assert first["outcome"] == "pressing" and "Do you want to proceed?" in first["screen"]
    assert first["launch"] == {"pane": "%1", "pid": 123, "at": crew.launched().at}
    assert outcome["act"] == first["act"] and outcome["outcome"] == "pressed"
    assert line.startswith(f"crew: pressed {choice!r} by key {key} · the choice is gone from the screen")
    assert told(crew) == [], "the desk's own press tells nobody"


LASTING = ("  Bash command\n\n    rm -f \"$FIRST\"\n    Remove a generated file\n\n  Do you want to proceed?\n"
           "  ❯ 1. Yes\n    2. Yes, and don't ask again for rm commands in\n       /generated/folder\n"
           "    3. Yes, allow all edits during this session (shift+tab)\n    4. Yes, and don't\n       ask again\n"
           "    5. No, and tell the program what to do differently (esc)\n")
NOT_ITS_OWN = ("refused: desk is a desk seat; it presses only the measured permission prompt on a crew seat, "
               "and crew's screen is not that; nothing is pressed")


@pytest.mark.parametrize("choice", ["2. Yes", "Yes, and don't ask again", "2. Yes, and don't ask again for rm commands",
                                    "/generated/folder", "3. Yes", "allow all edits", "4. Yes",
                                    "Remove a generated file", "Do you want to proceed?"])
def test_the_desk_is_refused_on_a_choice_that_outlasts_the_prompt_or_is_no_yes_or_no(ship, choice):
    svc, live = ship
    live["screen"] = LASTING
    live["mouse"] = {"sgr": True, "button": True}  # a row with no label of its own would be clicked, were it allowed
    _, screen = acts._frame(doormod.Door(svc.seat("crew")))
    assert screen.interruption is PERMISSION_QUESTION, "the desk's own screen: the choice alone refuses it"
    line = press(svc, choice, "desk")
    assert line == NOT_ITS_OWN, "the same words as a screen not the desk's own"
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == [] and told(svc.seat("crew")) == []


@pytest.mark.parametrize("choice, key", [("1. Yes", "1"), ("5. No", "5")])
def test_the_desk_presses_a_one_time_answer_beside_lasting_ones(ship, choice, key):
    svc, live = ship
    live["screen"] = LASTING
    live["after"] = lambda kind, value: live.update(screen=WORKING)
    line = press(svc, choice, "desk")
    assert live["sent"] == [("keys", (key,))] and live["record_at_send"][0] == 1
    assert line.startswith(f"crew: pressed {choice!r} by key {key}")


def test_a_one_time_answer_is_read_from_the_whole_option():
    assert acts.one_time(LASTING, "1. Yes") and acts.one_time(LASTING, "5. No")
    assert acts.option(LASTING, "4. Yes") == "    4. Yes, and don't        ask again"
    for choice in ("2. Yes", "3. Yes", "4. Yes", "/generated/folder", "Remove a generated file", "absent"):
        assert not acts.one_time(LASTING, choice), choice


@pytest.mark.parametrize("screen", [TRUST, LOGIN, BENIGN_DIALOG, WORDS_ONLY])
def test_the_desk_is_refused_on_any_other_screen_of_a_crew_seat(ship, screen):
    svc, live = ship
    live["screen"] = screen
    choice = "2. No" if "2. No" in screen else "1. Continue"
    line = press(svc, choice, "desk")
    assert line == ("refused: desk is a desk seat; it presses only the measured permission prompt on a crew seat, "
                    "and crew's screen is not that; nothing is pressed")
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == [] and told(svc.seat("crew")) == []


def test_the_other_measured_forms_are_not_the_desks_to_press():
    assert TRUST_QUESTION not in desk_screens("claude") and LOGIN_QUESTION not in desk_screens("claude")
    for program in ("codex", "grok", "pi", "opencode", "antigravity", "muse", "fake"):
        assert desk_screens(program) == (), "not measured as the desk's form: no guessed match"


def test_the_desk_is_refused_on_a_persons_seat_even_on_the_permission_prompt(ship):
    svc, live = ship
    line = press(svc, "2. No", "desk", seat="person")
    assert line == "refused: person sits in a human's session; nothing is pressed or typed there, whoever asks"
    assert live["sent"] == [] and acts_of(svc.seat("person")) == []


def test_the_desk_may_not_type_or_set_aside(ship):
    svc, live = ship
    live["screen"] = "╭────╮\n│ > \n╰────╯\n"
    line = svc.answer(dict(kind="type", seat="crew", line="go on", caller="desk"))
    assert line == "refused: desk is a desk seat; only a systems seat acts on a screen"
    line = svc.answer(dict(kind="set-aside", seat="crew", journal="ord-x-1.json", caller="desk"))
    assert line == "refused: desk is a desk seat; only a systems seat acts on a screen"
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == []


def test_the_desk_is_refused_when_the_screen_changes_form_between_its_reads(ship, monkeypatch):
    svc, live = ship
    real = acts._settled

    def changed(door, screen, **kw):
        live["screen"] = TRUST.replace("1. Yes, proceed", "1. Yes")  # the same choice, under another form
        return real(door, screen, **kw)
    monkeypatch.setattr(acts, "_settled", changed)
    line = press(svc, "2. No", "desk")
    assert line == "refused: crew's screen changed while it was read; nothing is pressed"
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == []


def test_the_desk_is_refused_when_the_seats_launch_changes_between_its_reads(ship, monkeypatch):
    svc, live = ship
    crew = svc.seat("crew")
    real = acts._settled

    def relaunched(door, screen, **kw):
        launch = json.loads((crew.trusted / "launch.json").read_text())
        (crew.trusted / "launch.json").write_text(json.dumps(dict(launch, pid=456)))
        return real(door, screen, **kw)
    monkeypatch.setattr(acts, "_settled", relaunched)
    line = press(svc, "2. No", "desk")
    assert line == "refused: crew's screen changed while it was read; nothing is pressed"
    assert live["sent"] == [] and acts_of(crew) == []


def test_systems_stays_refused_on_the_desks_prompt_and_the_desk_is_told(ship):
    """Its Yes stays the desk's; the one-time No is a systems seat's (tests/unit/test_systems_decline_once.py)."""
    svc, live = ship
    line = press(svc, "1. Yes", "sentry")
    assert line.startswith("refused: its screen is the measured 'permission prompt', which grants a permission; ")
    assert DESK_TOLD in line and "the desk is told (" in line
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == [] and len(told(svc.seat("crew"))) == 1


def test_systems_keeps_the_screens_it_may_press(ship):
    svc, live = ship
    live["screen"] = BENIGN_DIALOG
    line = press(svc, "Continue", "sentry")
    assert live["sent"] == [("keys", ("1",))] and line.startswith("crew: pressed 'Continue' by key 1")
    assert acts_of(svc.seat("crew"))[0]["caller"] == "sentry"


@pytest.mark.parametrize("caller, why", [("maker", "maker is a engineer seat"), ("lead", "lead is a captain seat"),
                                         ("builder", "builder is a worker seat"),
                                         ("person", "person is a counsel seat"),
                                         ("stranger", "stranger is not a seat of example"),
                                         (None, "QD_SEAT names no seat")])
@pytest.mark.parametrize("screen", [PROMPT, BENIGN_DIALOG])
def test_every_other_role_keeps_its_refusal(ship, caller, why, screen):
    svc, live = ship
    live["screen"] = screen
    line = press(svc, "2. No" if screen is PROMPT else "Continue", caller)
    assert line.startswith("refused:") and why in line and "only a systems seat acts on a screen" in line
    assert live["sent"] == [] and acts_of(svc.seat("crew")) == [] and told(svc.seat("crew")) == []


def test_the_command_line_lets_the_desk_ask_for_a_press_and_nothing_else(ship, monkeypatch):
    svc, live = ship
    asked = []
    monkeypatch.setattr(cli, "load_ship", lambda args: svc.ship)
    monkeypatch.setattr(cli, "seat_of", lambda ship, name: svc.seat(name))
    monkeypatch.setattr(servicemod, "request", lambda runtime, kind, **data: asked.append((kind, data)) or "asked")
    monkeypatch.setenv("QD_SEAT", "desk")
    assert cli.cmd_press(argparse.Namespace(seat="crew", choice="2. No")) == "asked"
    launch = json.loads((svc.seat("crew").trusted / "launch.json").read_text())  # the fixture's own launch
    target = dict(pane="%1", pid=123, at=launch["at"], harness="claude", start=None, seat="crew", reader="claude",
                  record=None)  # the launch the press must still find just before it sends; no record joined yet
    assert asked == [("press", dict(seat="crew", caller="desk", choice="2. No", target_launch=target))]
    with pytest.raises(ShipError, match="desk is a desk seat; only a systems seat acts on a screen"):
        cli.cmd_type(argparse.Namespace(seat="crew", line="go on"))
    with pytest.raises(ShipError, match="desk is a desk seat; only a systems seat acts on a screen"):
        cli.cmd_set_aside(argparse.Namespace(seat="crew", journal="ord-x-1.json"))
    with pytest.raises(ShipError, match="person sits in a human's session"):
        cli.cmd_press(argparse.Namespace(seat="person", choice="2. No"))
    monkeypatch.setenv("QD_SEAT", "maker")
    with pytest.raises(ShipError, match="maker is a engineer seat; only a systems seat acts on a screen"):
        cli.cmd_press(argparse.Namespace(seat="crew", choice="2. No"))
    assert len(asked) == 1


def test_authority_lets_the_desk_through_only_for_a_press_on_a_crew_seat(ship):
    svc, live = ship
    crew, person = svc.seat("crew"), svc.seat("person")
    assert acts.authority(svc.ship, "desk", crew, desk=True) is None
    refused = "refused: desk is a desk seat; only a systems seat acts on a screen"
    assert acts.authority(svc.ship, "desk", crew) == refused
    assert acts.authority(svc.ship, "desk", None, desk=True).startswith("refused: desk is a desk seat")
    assert acts.authority(svc.ship, "desk", person, desk=True).startswith("refused: person sits in a human's session")
    assert acts.authority(svc.ship, "maker", crew, desk=True).startswith("refused: maker is a engineer seat")
    assert acts.authority(svc.ship, "sentry", crew, desk=True) is None
    assert acts.authority(svc.ship, "sentry", crew) is None
