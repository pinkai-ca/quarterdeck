"""A person's seat whose turn stays open with no new step, and no inbox watch running (law: nothing-waits-silently).

The service reads the seat's owned record on its own pass, apart from the wake and the alarms, and keeps a small
fact bound to the launch: whether a turn is open, a digest of the reader's turn progress, and since when that
progress has stood unchanged. qd status and the alarm read only that fact, the launch, the pane and the watch, never
the conversation.

A new step is a change in the reader's turn progress: a turn opened or ended, a tool called, a result returned. A
write to the record that changes none of these is not a step, so bookkeeping rows, a queued input or notice, a tool
state the reader cannot settle, or any other metadata never restart the clock.

Where the reader dates its own last step (a reader's progress mark, its private _progress: the record's own time
of the open turn's last measured step, monotonic in the turn), the line stands from that time, never later than the
pass that saw it. A step that comes and goes between two passes, a call and its result, still moves the mark, where a
digest of the turn's state would read the same before and after it. A mark stamped ahead of the clock keeps the
line at the pass's own time until the clock passes it: it can delay the line, never date it earlier.

Where the reader gives no mark (another program, no measured step yet in the turn, or an unmeasured change of its
progress), the digest decides, as before: when the progress changes, the step is dated at the record's last write,
never later than the pass that saw it, and the first reading of a launch is dated the same way. Both can only make
the line later than the true step, never earlier.

Where rows after the marked step went unread or unclassified (the mark's tail is not known), they may hold a step
the reader could not count. The kept fact says so apart from the time (later_unread), and the line and the alarm
then say there has been no measured step since the mark's time and that later rows are unread, never plainly that
there has been no new step (law: record-first). A good reading whose tail is known clears it.

A reading that fails (law: record-first) does not let the kept fact age into a claim it cannot see: the kept fact
of an open turn is marked unread from the first failure, and while the mark stands the line says the turn's reading
has failed since then, never that there has been no new step; this wording comes before the unread rows'. The next
good reading clears the mark.

Measured on twelve days of the crew's records of one program, timings and row kinds only: with no tool open, the
longest span between two changes of that progress, one model response, was 162 s (p99.9 66 s over 35,199 spans);
with a tool open, the longest gap was 600 s, the shell's own bound. The default, STALLED_TURN under
[ship] stalled_turn, is 900 s, above both.

The mark closes a gap measured on a false alarm: one long turn of short calls, a tool open under a tenth of the
time, read by the service about once a minute, where every pass fell between a call and its result, so the digest
read the same value throughout and the line stood at the bound though the turn kept working. Sparse passes alone
explained it; the service's log could neither show nor exclude a failed reading then, since observe() logged none.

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


def progress_at(state) -> datetime | None:
    """The reader's own time of the open turn's last measured step, where it gives one with its zone (a reader's
    progress mark, its private _progress), read by name so that no other program's reading changes; None
    otherwise."""
    at = getattr(getattr(state, '_progress', None), 'at', None)
    return at if isinstance(at, datetime) and at.tzinfo is not None else None


def evidence(state) -> str:
    """A digest of the reader's own turn progress: whether a turn is open, the tool it has open and since when, the
    tools it shows active, and how many turns have ended, and where the reader dates its last step, that step's
    identity. The queue, a notice, an unknown tool state or any other bookkeeping is left out: none of them is a step
    of the turn. Without a mark the digest is the one it always was."""
    def stamp(value):
        return value.isoformat() if isinstance(value, datetime) else value
    facts = dict(open=state.turn_open, tool=state.open_tool, tool_since=stamp(state.open_tool_since),
                 active=[[tool.name, stamp(tool.started)] for tool in state.active_tools],
                 turns=state.turns, completed=len(state.completed_turns))
    mark = getattr(state, '_progress', None)
    if progress_at(state) is not None:
        facts['step'] = [stamp(mark.at), mark.turn, mark.sequence, mark.line]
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
    mark = progress_at(state) if state.turn_open is True else None
    doubt = mark is not None and getattr(getattr(state, '_progress', None), 'tail_known', None) is not True
    if mark is not None:
        since = min(now, mark).astimezone(timezone.utc).isoformat()  # the step's own time, never after this pass
    elif prior is not None and prior.get('launch') == launch and prior.get('evidence') == digest and prior.get('since'):
        since = prior['since']  # nothing the reader counts as a step has happened since
    else:
        written = state.last_write
        at = min(now, written) if isinstance(written, datetime) and written.tzinfo is not None else now
        since = at.astimezone(timezone.utc).isoformat()
    fact = dict(version=VERSION, launch=launch, open=state.turn_open if type(state.turn_open) is bool else None,
                evidence=digest, since=since)
    if doubt:
        fact['later_unread'] = True  # rows after the marked step went unread: kept apart from the time
    return fact


def observe(seat, now: datetime | None = None) -> dict | None:
    """Read the record and keep the fact; an unchanged fact is not rewritten. A person's seats only. A reading that
    fails keeps nothing new and raises nothing: the kept fact stays bound to its launch, and a kept open turn is
    marked unread from the first failure (_unread), until the next good reading replaces it."""
    now = now or datetime.now(timezone.utc)
    try:
        if not seat.session.human:
            return None
        return _observe(seat, now)
    except FAILURES:
        _unread(seat, now)
        return None


def _unread(seat, now: datetime) -> None:
    """Mark the kept fact of an open turn unread, with the time of the first failed reading (law: record-first): a
    reading that could not see says so, rather than letting the old fact age into 'no new step'. A fact already
    marked keeps its first time; a closed turn's fact names nothing and is left alone. Raises nothing."""
    try:
        data = _kept(seat)
        if data is None or data.get('open') is not True or data.get('unread') is not None:
            return
        data = dict(data, unread=now.astimezone(timezone.utc).isoformat())
        durable.replace_file(seat.trusted / FACT, json.dumps(data, sort_keys=True) + '\n')
    except FAILURES:
        pass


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
    found = _found(seat, now or datetime.now(timezone.utc))
    return found[0] if found is not None else None


def _found(seat, now: datetime) -> tuple[datetime, datetime | None, bool] | None:
    """Where the line stands: since when no new step was read, since when the readings have failed if they have
    (_unread), and whether rows after the marked step went unread (later_unread); None where it stands nothing."""
    try:
        since = _standing(seat, now)
        if since is None:
            return None
        data = _kept(seat) or {}
        later = data.get('later_unread') is True
        unread = data.get('unread')
        if unread is None:
            return since, None, later
        failed = datetime.fromisoformat(unread)
        return (since, failed, later) if failed.tzinfo is not None else None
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
    from . import inbox_watch
    if inbox_watch.conflict(seat):
        return None  # a watch that cannot be told apart is not "off" either
    return since


def _span(seconds: float) -> str:
    minutes = int(seconds // 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h{minutes:02d}m' if hours else f'{minutes}m'


def _clock(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime('%H:%M:%S')


def line(seat, now: datetime | None = None) -> str | None:
    """The status line's words: the seat, how long the open turn has had no new step, and that its watch is off; or,
    where its readings fail, since when they have failed; or, where rows after the last measured step went unread,
    the time of that step and that later rows are unread. Never a claim of no new step it could not see."""
    now = now or datetime.now(timezone.utc)
    found = _found(seat, now)
    if found is None:
        return None
    since, failed, later = found
    if failed is not None:
        return f'{seat.name}: turn open, its reading failed since {_clock(failed)} UTC; inbox watch off'
    if later:
        return (f'{seat.name}: turn open, no measured step since {_clock(since)} UTC; later rows unread; '
                'inbox watch off')
    return f'{seat.name}: turn open, no new step for {_span((now - since).total_seconds())}; inbox watch off'


def alarm(seat) -> str | None:
    """The same fact for the alarm road, worded to stay the same while it stands: one report, not one a minute."""
    found = _found(seat, datetime.now(timezone.utc))
    if found is None:
        return None
    since, failed, later = found
    if failed is not None:
        return f'turn open, its reading failed since {_clock(failed)} UTC; inbox watch off'
    if later:
        return f'turn open, no measured step since {_clock(since)} UTC; later rows unread; inbox watch off'
    return f'turn open with no new step since {_clock(since)} UTC; inbox watch off'
