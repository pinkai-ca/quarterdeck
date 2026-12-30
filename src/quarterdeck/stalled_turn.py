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

A turn whose open call is its program's question to its person, with no result in the record, is not stalled: the
seat waits on its person's answer. The reading is qd watch's own: its 'needs a human', where the record proves the
question the only open call (harness.waiting_for_human), or its 'in <tool>', where the open call it names is the
question tool though the record does not prove it alone (the incident's shape: the watch read 'in AskUserQuestion'
while the stall alarm fired). The kept fact says so (asking), with the call's own time where the reader gives one and
which of the two readings stood, and the stall line and the stall alarm stand nothing:
a relaunch there would throw the open question away. The status line names the seat as needing its person instead,
for as long as the call has no result, with no bound and whatever its inbox watch (law: nothing-waits-silently),
where the screen does not tell against it, as below.
Record first, screen second (law: record-first): while the record shows the question, the service reads the screen
once a pass. A screen that shows the program's own question form confirms it; one that cannot be read leaves the
record's reading standing and the line says the screen was not read. Both name the seat as needing its person. One
read without a question form the ship knows says so, does not claim the wait as fact and names no one; an input box
alone reads so too wherever the program's question form is unmeasured (capabilities.question_screen_measured). One
that shows something else, the program working, another dialog, or the box where the form is measured, contradicts it: the line says what
the screen shows and names no one, and past the stall bound the alarm road carries a working program or another
dialog in words of its own, never the stall alarm's. A failed reading keeps its own line first, as
above. Every other open call, a tool or an API request, is read as before.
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
QUESTION_FORM = 'native question tool'  # the interruption a program's screen reader names for its question form
QUESTION, UNREAD, UNRECOGNISED = 'question', 'unread', 'unrecognised'  # a contradiction is 'shows: <what>'
BOX = 'shows: its input box'  # a contradiction only where the program's question form is measured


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


def asked_alone(seat, state) -> bool:
    """The record proves the turn's open calls are the program's question to its person and nothing else: qd watch's
    'needs a human' (harness.waiting_for_human)."""
    waiting = getattr(seat.harness, 'waiting_for_human', None)
    try:
        return bool(state.turn_open is True and callable(waiting) and waiting(state))
    except (AttributeError, TypeError):
        return False  # a reading that cannot say proves no question: the stall check reads it as before


def question_open(seat, state) -> bool:
    """The turn's open call, as qd watch names it ('in <tool>'), is the program's question tool, with no result in the
    record, though the record may not prove it the only open call."""
    return state.turn_open is True and state.open_tool is not None and state.open_tool in tuple(
        getattr(seat.harness, 'human_tools', ()))


def question_since(seat, state) -> datetime | None:
    """The time of the open question call, where the reader gives one with its zone: the earliest start among the
    active calls that are the program's question tools, else the open tool's own time where it is one; None
    otherwise."""
    tools = tuple(getattr(seat.harness, 'human_tools', ()))
    starts = [tool.started for tool in state.active_tools
              if tool.name in tools and isinstance(tool.started, datetime) and tool.started.tzinfo is not None]
    if starts:
        return min(starts)
    at = state.open_tool_since
    return at if state.open_tool in tools and isinstance(at, datetime) and at.tzinfo is not None else None


def screen_reading(seat) -> str:
    """What the seat's screen says of a question the record shows open: QUESTION where it shows the program's own
    question form, UNREAD where no frame could be read, 'shows: <what>' where it shows something else (the program
    working, its input box, another dialog), and UNRECOGNISED where it was read and shows none of these. One capture;
    it types nothing and grants nothing."""
    from .door import Door
    try:
        door = Door(seat)
        screen = door.screen()
        if screen is None or getattr(door, 'capture_failed', False) or getattr(door, 'capture_busy', False):
            return UNREAD
    except FAILURES:
        return UNREAD
    if screen.interruption is not None:
        name = screen.interruption.name
        return QUESTION if name == QUESTION_FORM else f'shows: {name}'
    if screen.working is True:
        return 'shows: the program working'
    if screen.box is not None:
        from .harness.capabilities import question_screen_measured
        return BOX if question_screen_measured(getattr(seat.harness, 'name', None)) else UNRECOGNISED
    return UNRECOGNISED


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
    complete = asked_alone(seat, state)
    if state.turn_open is True and (complete or question_open(seat, state)):
        asked = question_since(seat, state)
        fact['asking'] = dict(since=asked.astimezone(timezone.utc).isoformat() if asked is not None else None,
                              screen=screen_reading(seat), complete=complete)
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
    (_unread), and whether rows after the marked step went unread (later_unread); None where it stands nothing, and
    None for a seat that waits on its person's answer (asking), unless its readings have since failed."""
    try:
        since = _standing(seat, now)
        if since is None:
            return None
        data = _kept(seat) or {}
        if data.get('asking') is not None and data.get('unread') is None:
            return None  # waiting on its person's answer: never a stall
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


def asking(seat, now: datetime | None = None) -> tuple[datetime | None, str, bool] | None:
    """Where the seat waits on its person's answer: the call's time (None where the reader gave none), what the
    screen showed, and whether the record proved the question the turn's only open call. It stands for this
    launch's kept fact of an open turn whose readings have not failed, on the launch's own live pane, with no bound
    in time and whatever the inbox watch. Anything unreadable stands nothing."""
    try:
        if not seat.session.human:
            return None
        data = _kept(seat)
        launched = seat.launched()
        if data is None or launched is None or data.get('launch') != compaction.key_for(launched):
            return None
        held = data.get('asking')
        if data.get('open') is not True or data.get('unread') is not None or not isinstance(held, dict):
            return None
        screen, complete = held.get('screen'), held.get('complete')
        if not isinstance(screen, str) or type(complete) is not bool:
            return None
        since = None
        if isinstance(held.get('since'), str):
            since = datetime.fromisoformat(held['since'])
            if since.tzinfo is None:
                return None
        pane = seat.pane()
        if pane is None or pane.dead or (pane.id, pane.pid) != (launched.pane, launched.pid):
            return None
        return since, screen, complete
    except FAILURES:
        return None


def _asked(since: datetime | None, now: datetime) -> str:
    if since is None:
        return 'at a time the record does not give'
    return f'since {_clock(since)} UTC ({_span(max(0.0, (now - since).total_seconds()))})'


def asking_line(seat, now: datetime | None = None) -> str | None:
    """The status line's words for a seat that waits on its person's answer (asking_status), or None."""
    found = asking_status(seat, now)
    return found[0] if found is not None else None


def asking_status(seat, now: datetime | None = None) -> tuple[str, bool] | None:
    """The status line's words for a seat that waits on its person's answer, and whether it is named as needing its
    person: the seat, since when, and what the screen showed. Only a screen that shows the question, or one that could
    not be read, lets the line claim the wait and name the seat as needing its person; a screen read without a form
    the ship knows, or one that shows something else, gives the qualified words alone."""
    now = now or datetime.now(timezone.utc)
    found = asking(seat, now)
    if found is None:
        return None
    since, screen, complete = found
    person = getattr(seat.ship, 'operator', None) or 'its person'
    alone = '' if complete else '; the record does not prove it the only open call'
    if screen == QUESTION:
        return f"{seat.name}: waiting on {person}'s answer to its question {_asked(since, now)}{alone}", True
    if screen == UNREAD:
        return (f"{seat.name}: waiting on {person}'s answer to its question {_asked(since, now)}; screen not read"
                f"{alone}", True)
    shown = ('screen read, no question form recognised there' if screen == UNRECOGNISED
             else f"but the screen shows {screen.removeprefix('shows: ')}")
    return f"{seat.name}: record shows its question to {person} unanswered {_asked(since, now)}; {shown}{alone}", False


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
    """The same fact for the alarm road, worded to stay the same while it stands: one report, not one a minute. A seat
    that waits on its person's answer raises none, except where the screen contradicts the record past the stall
    bound: that disagreement is reported in its own words, never as a stall."""
    now = datetime.now(timezone.utc)
    disagreement = _disagreement(seat, now)
    if disagreement is not None:
        return disagreement
    found = _found(seat, now)
    if found is None:
        return None
    since, failed, later = found
    if failed is not None:
        return f'turn open, its reading failed since {_clock(failed)} UTC; inbox watch off'
    if later:
        return f'turn open, no measured step since {_clock(since)} UTC; later rows unread; inbox watch off'
    return f'turn open with no new step since {_clock(since)} UTC; inbox watch off'


def _disagreement(seat, now: datetime) -> str | None:
    """A question the record shows open, while the screen shows the program working or another dialog, since before
    the stall bound. An input box, even on a program whose question form is measured, is shown and never reported."""
    found = asking(seat, now)
    if found is None or not found[1].startswith('shows: ') or found[1] == BOX:
        return None
    since, screen, _complete = found
    if since is None:
        kept = (_kept(seat) or {}).get('since')
        since = datetime.fromisoformat(kept) if isinstance(kept, str) else None
        if since is None or since.tzinfo is None:
            return None
    if (now - since).total_seconds() < getattr(seat.ship, 'stalled_turn', STALLED_TURN):
        return None
    return (f"record shows its question unanswered since {_clock(since)} UTC, but the screen "
            f"shows {screen.removeprefix('shows: ')}; not read as a stall")
