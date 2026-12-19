"""Unknown activity at the Door's action boundaries, at the common callers and under record authority.

Synthetic only: no native program, record capture or live identity. The Door gates drive the shared
typing path through a synthetic pane whose activity a test turns unknown from a chosen frame onward.
Once a frame of the action has been unknown, no later key or paste may follow it.
"""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import check, cli, paste_refusal, post, recovery
from quarterdeck import door as doormod
from quarterdeck.door import Delivery, Door, Reading
from quarterdeck.harness.base import Harness
from quarterdeck.harness.capabilities import EffortCapability
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.muse import MuseHarness
from quarterdeck.harness.muse_screen import read as muse_read
from quarterdeck.harness.types import Control, Interruption, Keys, Screen, State
from quarterdeck.service import Service
from tests.contract.test_muse_screen import frame as muse_frame
from .test_pending_delivery import setup  # noqa: F401

NEVER = None
FRAMES = list(range(10)) + [NEVER]  # a whole ordinary delivery reads fewer frames than this
# The cases whose first unknown frame follows the paste: the box wait reads on to its PASTE_SHOWN_SECONDS safety stop.
# Their first delivery alone runs on the terminal's simulated clock.
WAITED_DELIVERIES = {(3, True), (3, False)}  # (unknown_from, activity)
WAITED_SEND_NOW = {2}  # unknown_from


@pytest.fixture
def terminal(setup, monkeypatch):
    """The shared pane, with every frame's activity set by the test and every action recorded in order.

    ``simulated()`` is for one call alone: inside it, every Door wait that reads the module's clock pair
    (door._clock and door._sleep: the box wait and the activity wait) runs on a clock that moves only by each sleep,
    so such a wait reads frame by frame to its whole bound without its wall time. Only the measured cases' first
    delivery runs inside it; every other case and call, a later deliveries() pass included, runs on ordinary time."""
    svc, seat, live, record = setup
    events = []
    clock = [0.0]
    pasted_at = []

    @contextmanager
    def simulated():
        with monkeypatch.context() as patch:
            patch.setattr(doormod, "_clock", lambda: clock[0])
            patch.setattr(doormod, "_sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
            yield

    plan = dict(activity=True, unknown_from=NEVER)
    real = CodexHarness.screen

    def screen(self, text):
        found = real(self, text)
        seen = sum(1 for event in events if event[0] == "frame")
        unknown = plan["unknown_from"] is not NEVER and seen >= plan["unknown_from"]
        found = replace(found, working=None if unknown else plan["activity"])
        events.append(("frame", found.working))
        return found

    def paste(*args):
        events.append(("paste",))
        pasted_at.append(clock[0])
        live["pasted"] += 1
        live["box"] = args[1].rstrip("\n")

    def keys(pane, *pressed):
        events.append(("key",) + pressed)
        if pressed == ("Enter",):
            live["submitted"] += 1

    monkeypatch.setattr(CodexHarness, "screen", screen)
    monkeypatch.setattr(svc.tmux, "paste", paste)
    monkeypatch.setattr(svc.tmux, "keys", keys)
    return SimpleNamespace(svc=svc, seat=seat, live=live, events=events, plan=plan, clock=clock, pasted_at=pasted_at,
                           simulated=simulated)


def waited_out_the_paste(terminal) -> bool:
    """A paste, then an unknown frame, and no submit: what a measured waiting case must show, so that its check of
    the whole bound can never pass on a delivery that skipped the paste."""
    events = terminal.events
    if ("paste",) not in events:
        return False
    after = events[events.index(("paste",)) + 1:]
    return ("frame", None) in after and ("key", "Enter") not in after


def acted_after_unknown(events) -> list:
    """Every paste or key that followed a frame whose activity was unknown."""
    first = next((index for index, event in enumerate(events) if event == ("frame", None)), None)
    if first is None:
        return []
    return [event for event in events[first:] if event[0] in ("paste", "key")]


def actions(events) -> list:
    return [event for event in events if event[0] in ("paste", "key")]


@pytest.mark.parametrize("activity", [True, False])
@pytest.mark.parametrize("unknown_from", FRAMES)
def test_no_paste_or_key_follows_an_unknown_frame_of_one_delivery(terminal, activity, unknown_from):
    terminal.plan.update(activity=activity, unknown_from=unknown_from)
    svc, seat, live = terminal.svc, terminal.seat, terminal.live
    message = svc.store.new("order", "issuer", seat.name, "Synthetic task\nexact  body")
    measured = (unknown_from, activity) in WAITED_DELIVERIES
    with terminal.simulated() if measured else nullcontext():
        svc.deliver(seat, [message])
    result = svc.attempts.latest().get(message.id)
    if measured:  # the box wait read on to its safety stop, on the simulated clock
        assert waited_out_the_paste(terminal), "a paste, a later unknown frame and no submit"
        (pasted,) = terminal.pasted_at
        assert terminal.clock[0] - pasted >= doormod.PASTE_SHOWN_SECONDS, "the box wait ran its whole bound"
    assert acted_after_unknown(terminal.events) == []
    assert live["submitted"] <= live["pasted"] <= 1
    if ("frame", None) not in terminal.events:
        # Known activity, idle or in flight on a program that queues, still delivers exactly once.
        assert live["pasted"] == live["submitted"] == 1 and result == "pending"
    elif live["submitted"]:
        assert result == "pending"  # submitted before the unknown frame: the record alone confirms it
    elif live["pasted"]:
        assert result == "blind"  # the draft is kept, never cleared, submitted or retried
    else:
        assert result in (None, "withheld")
    before = list(actions(terminal.events))
    svc.deliveries()
    assert actions(terminal.events) == before  # nothing is replayed while activity stays unknown


@pytest.mark.parametrize("unknown_from", FRAMES)
def test_send_now_needs_a_known_working_frame_after_submit(terminal, monkeypatch, unknown_from):
    terminal.plan.update(activity=True, unknown_from=unknown_from)
    seat = terminal.seat
    monkeypatch.setattr(seat.harness, "keys", Keys(submit="Enter", send_now=("C-x", "C-s"), interrupt="Escape"))
    text = post.typed([terminal.svc.store.new("order", "issuer", seat.name, "Synthetic urgent task")])
    measured = unknown_from in WAITED_SEND_NOW
    with terminal.simulated() if measured else nullcontext():
        delivery = Door(seat).deliver(text, "now", confirm=False)
    if measured:  # the box wait read on to its safety stop, on the simulated clock
        assert waited_out_the_paste(terminal), "a paste, a later unknown frame and no submit"
        (pasted,) = terminal.pasted_at
        assert terminal.clock[0] - pasted >= doormod.PASTE_SHOWN_SECONDS, "the box wait ran its whole bound"
    sent = actions(terminal.events)
    assert acted_after_unknown(terminal.events) == []
    if ("frame", None) not in terminal.events:
        assert sent == [("paste",), ("key", "Enter"), ("key", "C-x", "C-s")]
        assert delivery.result == "typed"
    else:
        assert ("key", "C-x", "C-s") not in sent
        if ("key", "Enter") in sent:
            assert delivery.result == "blind" and "no further key sent" in delivery.detail


def test_send_now_is_not_sent_to_a_known_idle_program(terminal, monkeypatch):
    terminal.plan.update(activity=False)
    seat = terminal.seat
    monkeypatch.setattr(seat.harness, "keys", Keys(submit="Enter", send_now=("C-x", "C-s"), interrupt="Escape"))
    text = post.typed([terminal.svc.store.new("order", "issuer", seat.name, "Synthetic idle task")])
    assert Door(seat).deliver(text, "now", confirm=False).result == "typed"
    assert actions(terminal.events) == [("paste",), ("key", "Enter")]


@pytest.mark.parametrize("activity, unknown_from, sent", [
    (False, NEVER, True),
    (False, 0, False),
    (False, 1, False),  # the check just before the key
    (True, NEVER, False),  # a control is typed only to a known idle program
])
def test_control_keys_need_known_idle_at_both_checks(terminal, activity, unknown_from, sent):
    terminal.plan.update(activity=activity, unknown_from=unknown_from)
    proof = SimpleNamespace(same_launch=lambda seat: True)
    delivery = Door(terminal.seat).control_keys(("C-synthetic",), proof, lambda: True)
    assert acted_after_unknown(terminal.events) == []
    assert (actions(terminal.events) == [("key", "C-synthetic")]) is sent
    assert delivery.result == ("typed" if sent else "withheld")


NOTICE = Interruption("synthetic notice", "synthetic notice", key="Escape")


def notice_frames(given, current):
    shown = Screen("synthetic notice", "", working=given, interruption=NOTICE)
    if current == "other":
        again = Screen("synthetic other notice", "", working=given,
                       interruption=Interruption("synthetic other", "synthetic other", key="Escape"))
    else:
        again = Screen("synthetic notice", "", working=current, interruption=NOTICE)
    return shown, again


# Muse alone declares that a notice is dismissed only on two known frames: Escape on an idle Muse seat
# arms a rewind, so its Escape goes only to a seat proved working at both reads.
@pytest.mark.parametrize("given, current, dismissed", [
    (True, True, True),
    (None, True, False),  # the frame that showed the notice could not see activity
    (True, None, False),  # the frame read again just before the key could not
    (True, "other", False),  # the notice changed before the key
    (False, False, False),  # never Escape to an idle Muse seat
])
def test_a_known_notice_is_dismissed_only_on_two_known_frames(setup, monkeypatch, given, current, dismissed):
    svc, seat, live, record = setup
    monkeypatch.setattr(seat, "harness", MuseHarness())
    # The synthetic notice is no Muse composer, which Muse's own obstruction would hold first (pinned by
    # test_muse_delivers_and_interrupts_only_on_a_readable_composer); here only the two-frame rule is read.
    monkeypatch.setattr(MuseHarness, "delivery_obstruction", lambda self, state, screen: None)
    pressed = []
    monkeypatch.setattr(svc.tmux, "keys", lambda pane, *keys: pressed.append(keys))
    shown, again = notice_frames(given, current)
    monkeypatch.setattr(Door, "screen", lambda self: again)
    Door(seat).clear_known(shown)
    assert pressed == ([("Escape",)] if dismissed else [])


# Every other program keeps its measured dismissal, including a notice drawn without an input box,
# whose activity the screen cannot show.
@pytest.mark.parametrize("given, current", [(False, False), (None, False), (False, None), (None, None)])
def test_other_programs_keep_their_measured_dismissal(setup, monkeypatch, given, current):
    svc, seat, live, record = setup
    assert not seat.harness.dismissal_requires_activity
    pressed = []
    monkeypatch.setattr(svc.tmux, "keys", lambda pane, *keys: pressed.append(keys))
    shown, again = notice_frames(given, current)
    monkeypatch.setattr(Door, "screen", lambda self: again)
    Door(seat).clear_known(shown)
    assert pressed == [("Escape",)]


@pytest.mark.parametrize("working, box, opened", [
    (False, "", True),
    (True, "", True),  # this program queues while it works
    (None, "", False),
    (None, "a person's draft", False),
])
def test_an_open_reading_always_carries_known_activity(setup, working, box, opened):
    svc, seat, live, record = setup
    reading = Door(seat)._reading(Screen("synthetic frame", box, working=working))
    assert reading.open is opened
    if opened:
        assert reading.working is working and str(reading) != "activity unknown"
    elif box:
        assert reading.reason == "text in the box"  # a person's draft holds by its own name, unknown or not
    elif working is None:
        assert reading.reason == "current activity unknown" and reading.clears == "time"


@pytest.mark.parametrize("working, bound", [(False, True), (True, False), (None, False)])
def test_paste_refusal_binds_only_a_known_idle_empty_frame(setup, working, bound):
    svc, seat, live, record = setup
    found = paste_refusal.context(seat, "synthetic payload\n", Screen("synthetic frame", "", working=working))
    assert (found is not None) is bound


# Muse's own hooks: the Door needs a readable composer whatever the record says.

def test_muse_delivers_and_interrupts_only_on_a_readable_composer():
    muse = MuseHarness()
    idle, working = muse_read(muse_frame()), muse_read(muse_frame(working=True))
    redraw = muse_read(muse_frame(status=" steering the running turn"))
    assert (idle.working, working.working, redraw.working) == (False, True, None)
    assert muse.delivery_obstruction(None, idle) is None
    assert muse.delivery_obstruction(None, working) is None
    assert muse.delivery_obstruction(None, redraw) is not None
    assert muse.delivery_obstruction(State(turn_open=False), redraw) is not None  # a closed record does not open it
    assert muse.delivery_obstruction(None, None) is not None
    assert muse.interrupt_obstruction(None, working) is None
    assert muse.interrupt_obstruction(State(turn_open=True), working) is None
    assert muse.interrupt_obstruction(State(turn_open=False), working) is not None  # record first
    assert muse.interrupt_obstruction(None, idle) is not None
    assert muse.interrupt_obstruction(State(turn_open=True), redraw) is not None  # Escape needs a readable screen
    assert muse.interrupt_obstruction(State(turn_open=True), None) is not None


@pytest.mark.parametrize("text, idle", [
    (muse_frame(), True),
    (muse_frame(status=" steering the running turn"), False),
    (muse_frame(status=" interrupting run"), False),
    (muse_frame().replace("Launch overrides", "Unmeasured footer"), False),
    ("", False),
])
def test_recoverys_generic_idle_never_takes_an_unknown_muse_frame(text, idle):
    """Recovery keeps its generic reading until its own change; a Muse frame that cannot see activity
    always says why, so that reading still refuses it."""
    closed = State(turn_open=False, pending_tools=())
    assert recovery._idle(closed, muse_read(text)) is idle


# Lifecycle and routing: an exact record is the authority, and the screen is never read for it (policy A).

T0 = datetime(2026, 1, 2, tzinfo=timezone.utc)
COMPLETED = (SimpleNamespace(timed=True, started=T0, ended=T0 + timedelta(seconds=2)),)
RECORDS = {
    "closed": State(turn_open=False, completed_turns=COMPLETED, last_input_at=T0 + timedelta(seconds=1), pending_tools=()),
    "open": State(turn_open=True, completed_turns=COMPLETED, last_input_at=T0 + timedelta(seconds=1), pending_tools=()),
    "unknown": State(turn_open=None, completed_turns=COMPLETED, last_input_at=T0 + timedelta(seconds=1), pending_tools=()),
}


def blind(*args, **kwargs):
    raise AssertionError("record authority read the screen")


def recorded(state):
    restarted = []
    seat = SimpleNamespace(
        name="synthetic", launched=lambda: None, record=lambda: Path("synthetic-record"),
        pane=lambda: SimpleNamespace(dead=False),
        join=lambda: SimpleNamespace(record=Path("synthetic-record")), read_pane=blind,
        harness=SimpleNamespace(state=lambda path: state, screen=blind, waiting_for_human=lambda state: False),
        restart=lambda: restarted.append("restart") or "synthetic restart",
        fresh=lambda: restarted.append("fresh") or "synthetic fresh")
    return seat, restarted


@pytest.mark.parametrize("record_state", sorted(RECORDS))
def test_move_readiness_is_decided_by_the_record_alone(record_state):
    seat, _ = recorded(RECORDS[record_state])
    reason = Service.not_idle(None, seat)
    assert (reason is None) is (record_state == "closed")


@pytest.mark.parametrize("record_state", sorted(RECORDS))
@pytest.mark.parametrize("resume", [True, False])
def test_service_relaunch_is_decided_by_the_record_alone(monkeypatch, record_state, resume):
    monkeypatch.setattr(recovery, "held", lambda seat: None)
    seat, restarted = recorded(RECORDS[record_state])
    result = Service.relaunch(None, seat, resume)
    if record_state == "closed":
        assert restarted == ["restart" if resume else "fresh"] and result is not None
    else:
        assert restarted == [] and result is None


# The common callers act on a known value and hold, or defer to the service, on unknown.

@pytest.mark.parametrize("working", [True, False, None])
def test_cli_relaunch_acts_now_only_on_known_idle(monkeypatch, tmp_path, working):
    called = []
    seat = SimpleNamespace(is_working=lambda: working, name="synthetic", launched=lambda: None,
                           restart=lambda: called.append("restart") or "restarted",
                           fresh=lambda: called.append("fresh") or "fresh")
    monkeypatch.setattr(cli, "this_seat", lambda ship, name: "synthetic")
    monkeypatch.setattr(cli, "seat_of", lambda ship, name: seat)
    monkeypatch.setattr(cli.service, "request", lambda runtime, kind, **data: called.append(kind) or "requested")
    cli.relaunch(SimpleNamespace(runtime=tmp_path / "runtime"), "synthetic", True)
    assert called == (["restart"] if working is False else ["relaunch"])


class Controlled(Harness):
    """Synthetic in-session control on the real written-value, version, command and screen-decision defaults."""

    name = "synthetic"
    program = "synthetic"
    home_variable = None
    efforts = EffortCapability("unrestricted")

    def controls(self):
        return (Control("effort", None, "/synthetic {value}", "record"),)

    def state(self, path):
        return RECORDS["closed"]

    def build_home(self, home, seat, pool, ship_home):
        return None

    def launch(self, seat, pool, home, brief, resume, first):
        return None

    def records(self, home):
        return []

    def first_timestamp(self, record):
        return None

    def session_id(self, record):
        return None

    def screen(self, text):
        return None

    def box(self, text):
        return None


def controlled(working):
    return SimpleNamespace(
        name="synthetic", is_up=True, is_working=lambda: working, launched=lambda: None,
        record=lambda: Path("synthetic-record"),
        spec=SimpleNamespace(pool_choices=()),
        harness=Controlled())


@pytest.mark.parametrize("working", [True, False, None])
def test_in_session_control_waits_for_known_idle(monkeypatch, working):
    monkeypatch.setattr(recovery, "held", lambda seat: None)
    typed = []
    monkeypatch.setattr("quarterdeck.service.Door", lambda seat: SimpleNamespace(
        deliver=lambda text, **kwargs: typed.append(text) or Delivery("withheld", "synthetic")))
    result = Service.control(None, controlled(working), "effort", "low")
    if working is False:
        assert typed == ["/synthetic low"]
    else:
        assert typed == [] and result is None  # applied at the turn's end, never into unknown activity


@pytest.mark.parametrize("working, opening, ready", [
    (False, False, True),
    (True, False, True),  # no opening turn to wait for: an open known reading is enough
    (False, True, True),
    (True, True, False),  # its opening turn still runs
    (None, False, False),
    (None, True, False),
])
def test_check_probe_needs_known_activity(working, opening, ready):
    finished = State(turn_open=False, turns=1)  # the opening turn ended in the record
    seat = SimpleNamespace(harness=SimpleNamespace(opening_prompt_turn=opening, state=lambda path: finished),
                           record=lambda: Path("synthetic-record"))
    door = SimpleNamespace(reading=lambda: Reading(True, working=working))
    assert check.ready_for_probe(seat, door) is ready
