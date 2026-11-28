"""A person's seat whose turn stays open with no new step, and no inbox watch running (law: nothing-waits-silently).

The service reads the seat's owned record on its own pass, apart from the wake and the alarms, and keeps a small
fact bound to the launch: whether a turn is open, a digest of the reader's turn progress, and since when that
progress has stood unchanged. qd status and the alarm read only that fact, the launch, the pane and the watch, never
the conversation.

A new step is a change in the reader's turn progress: a turn opened or ended, a tool called, a result returned. A
write to the record that changes none of these is not a step, so bookkeeping rows, a queued input or notice, a tool
state the reader cannot settle, or any other metadata never restart the clock. When the progress changes, the step
is dated at the record's last write, never later than the pass that saw it; the first reading of a launch is dated
the same way. Both can only make the line later than the true step, never earlier.

Measured on twelve days of the crew's records of one program, timings and row kinds only: with no tool open, the
longest span between two changes of that progress, one model response, was 162 s (p99.9 66 s over 35,199 spans);
with a tool open, the longest gap was 600 s, the shell's own bound. The default, STALLED_TURN under
[ship] stalled_turn, is 900 s, above both.

What clears the line: a new step, the turn's end, a running inbox watch, a new launch, a dead or replaced pane, or
the seat down. A turn the record cannot read names nothing here. The line is an operational fact for the systems
seat's judgment and starts nothing: no restart, no wake, no input.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json

from . import compaction, durable, post
from .ship import STALLED_TURN, ShipError
from .tmux import TmuxError

FAILURES = (OSError, ValueError, TypeError, KeyError, AttributeError, ShipError, TmuxError)

FACT = 'stalled-turn.json'  # under runtime/trusted/<seat>; named here, outside the readers' stamp set
VERSION = 1


def evidence(state) -> str:
    """A digest of the reader's own turn progress: whether a turn is open, the tool it has open and since when, the
    tools it shows active, and how many turns have ended. The queue, a notice, an unknown tool state or any other
    bookkeeping is left out: none of them is a step of the turn."""
    def stamp(value):
        return value.isoformat() if isinstance(value, datetime) else value
    facts = dict(open=state.turn_open, tool=state.open_tool, tool_since=stamp(state.open_tool_since),
                 active=[[tool.name, stamp(tool.started)] for tool in state.active_tools],
                 turns=state.turns, completed=len(state.completed_turns))
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()


def _kept(seat) -> dict | None:
    try:
        data = json.loads((seat.trusted / FACT).read_text())
    except (FileNotFoundError, OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) and data.get('version') == VERSION else None


def read(seat, now: datetime) -> dict | None:
    """The fact as the record shows it now. This reads the record; only the service calls it."""
    launched = seat.launched()
    if launched is None:
        return None
    launch = compaction.key_for(launched)
    record = seat.record()
    if record is None:
        return dict(version=VERSION, launch=launch, open=None, evidence=None, since=None)
    try:
        state = seat.harness.state(record)
    except (OSError, ValueError, TypeError):
        return dict(version=VERSION, launch=launch, open=None, evidence=None, since=None)
    digest = evidence(state)
    prior = _kept(seat)
    if prior is not None and prior.get('launch') == launch and prior.get('evidence') == digest and prior.get('since'):
        since = prior['since']  # nothing the reader counts as a step has happened since
    else:
        written = state.last_write
        at = min(now, written) if isinstance(written, datetime) and written.tzinfo is not None else now
        since = at.astimezone(timezone.utc).isoformat()
    return dict(version=VERSION, launch=launch, open=state.turn_open if type(state.turn_open) is bool else None,
                evidence=digest, since=since)


def observe(seat, now: datetime | None = None) -> dict | None:
    """Read the record and keep the fact; an unchanged fact is not rewritten. A person's seats only. A reading that
    fails keeps nothing new and raises nothing: the kept fact stays as it was, bound to its launch."""
    try:
        if not seat.session.human:
            return None
        return _observe(seat, now or datetime.now(timezone.utc))
    except FAILURES:
        return None


def _observe(seat, now: datetime) -> dict | None:
    fact = read(seat, now)
    path = seat.trusted / FACT
    if fact is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return None
    text = json.dumps(fact, sort_keys=True) + '\n'
    try:
        if path.read_text() == text:
            return fact
    except (FileNotFoundError, UnicodeDecodeError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(path, text)
    return fact


def standing(seat, now: datetime | None = None) -> datetime | None:
    """Since when the open turn has had no new step, where the line stands now: the kept fact of this launch shows a
    turn open, unchanged for the ship's bound, on the launch's own live pane, and the seat's inbox watch is off.
    Anything that cannot be read stands nothing."""
    try:
        return _standing(seat, now or datetime.now(timezone.utc))
    except FAILURES:
        return None


def _standing(seat, now: datetime) -> datetime | None:
    if not seat.session.human:
        return None
    data = _kept(seat)
    launched = seat.launched()
    if data is None or launched is None or data.get('launch') != compaction.key_for(launched):
        return None
    if data.get('open') is not True or not isinstance(data.get('since'), str):
        return None
    since = datetime.fromisoformat(data['since'])
    if since.tzinfo is None:
        return None
    if (now - since).total_seconds() < getattr(seat.ship, 'stalled_turn', STALLED_TURN):
        return None
    pane = seat.pane()
    if pane is None or pane.dead or (pane.id, pane.pid) != (launched.pane, launched.pid):
        return None  # a dead or replaced pane runs no turn, whatever launch file is kept
    if post.watch_reading(seat.ship.runtime, seat.name).armed is not False:
        return None  # a running watch, or one that cannot be read, is not "off"
    return since


def _span(seconds: float) -> str:
    minutes = int(seconds // 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h{minutes:02d}m' if hours else f'{minutes}m'


def line(seat, now: datetime | None = None) -> str | None:
    """The status line's words: the seat, how long the open turn has had no new step, and that its watch is off."""
    now = now or datetime.now(timezone.utc)
    since = standing(seat, now)
    if since is None:
        return None
    return f'{seat.name}: turn open, no new step for {_span((now - since).total_seconds())}; inbox watch off'


def alarm(seat) -> str | None:
    """The same fact for the alarm road, worded to stay the same while it stands: one report, not one a minute."""
    since = standing(seat)
    if since is None:
        return None
    return (f"turn open with no new step since {since.astimezone(timezone.utc).strftime('%H:%M:%S')} UTC; "
            'inbox watch off')
