"""What waits in a seat's program, read before a hand restart or fresh start ends it.

A hand restart or fresh start (``qd restart``, ``qd fresh``, and the service's relaunch of a request or a pin) ends
a running program and starts another. Input that waits in the old program, typed into its box, queued behind a turn
or held by the program alone, ends with it. So the act reads the program's current input evidence as the last step
before the old window is closed (Seat._end_down): after every other hold of the act has passed, with the lifecycle
claim and the post admission both held, so that no delivery and no transition of the ship's own can type in between.

Each reading is the launch's identity, its joined record and what the record says waits, and two captures of the
screen that must agree; two whole readings are taken, one after the other. Nothing waits, and they agree, or the act
holds: its window is never closed, the program runs on, and nothing of the seat is ended. Where each program keeps
what waits in it, and how its running version is proved, is its adapter's knowledge (harness/queue_witness.py); a
program whose queue the ship cannot read holds while it runs.

What this cannot show: input a person or a program's own notice gives the program in the instant between the final
proof and the window's close (no ship lock reaches a keyboard, Remote Control or the program itself), an item a
screen-only program holds without drawing it, an item held the same way by a program whose fresh start rests on its
screen because its record cannot be read (named in its proof line), and what queue_witness names for its program. A dead program, its
window gone and its process ended, holds nothing to read: it relaunches as before.

A hand fresh start on the seat's counted refresh or compaction handoff (handoff_refresh.check) can use its exact
handoff proof in place of the waiting-input check. The other lifecycle checks still apply.

A stall restart (stalled_restart) names its own binding through ``stalled``: an open turn then passes only where
that binding's check accepts the very reading, and its screen may show its working sign. Every other check holds.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import time

from .harness import queue_witness as witnesses, record_file
from .harness.json_record import RecordError
from .ship import ShipError

HUMAN = 'person'
CREW = 'crew'


class Held(ShipError):
    """A hand restart or fresh start that did not end the program: input may be waiting in it."""


_AUTOMATIC: ContextVar[bool] = ContextVar('end_proof_automatic', default=False)


@contextmanager
def automatic():
    """An automatic recovery that keeps its own rules (a refusal's fresh start, the drill's, a sign-in resume): the
    hand's input proof is not its route, and Stage 1 leaves it as it was. Named at each such call, never inferred."""
    token = _AUTOMATIC.set(True)
    try:
        yield
    finally:
        _AUTOMATIC.reset(token)


_LAST: ContextVar = ContextVar('end_proof_last', default=None)


@contextmanager
def last_check(check):
    """A route's own check, run at the very stop boundary: inside require, between its two readings, with the
    lifecycle claim and the post admission held and nothing of the old program ended. The empty-input proof stays
    last: its second reading follows the check and must agree with the first. Raising there ends nothing."""
    token = _LAST.set(check)
    try:
        yield
    finally:
        _LAST.reset(token)


_STALLED: ContextVar = ContextVar('end_proof_stalled', default=None)


@contextmanager
def stalled(check):
    """A stall restart's one exception, named at its call and never inferred: an open turn that is not a question passes
    where ``check(seat, state)`` accepts the reading (stalled_restart.matcher, the binding the route admitted), and the
    screen may show its working sign. Nothing else of the proof is lifted."""
    token = _STALLED.set(check)
    try:
        yield
    finally:
        _STALLED.reset(token)


def _stall_passes(seat, state) -> bool:
    check = _STALLED.get()
    return check is not None and check(seat, state) is True


def wanted() -> bool:
    """Whether the act in hand is a hand restart or fresh start, whose input this module proves."""
    return not _AUTOMATIC.get()


@dataclass(frozen=True)
class Reading:
    """What one read of the seat showed: the proof takes two, one after the other, and compares them whole."""

    launch: tuple
    ended: bool
    record: tuple | None = None
    state: tuple | None = None
    screen: str | None = None
    executables: tuple = ()
    blind: str | None = None  # why the record could not be read, where the screen alone proved a fresh start


# A fresh start whose record cannot be read may rest on its screen alone. ``qd fresh`` is the word that starts a new
# conversation in a seat whose record has outgrown its reader, a record that never becomes readable again; a person's
# live seat whose record is gone is read the same way. Two agreeing screen readings must show the program at rest, its
# box empty and nothing queued; anything the screen shows still holds, and the proof line names what the record could
# not show. A restart keeps the conversation it cannot read, and a crew seat with no record has no such word: both hold.
PAST_BOUND = 'its conversation had grown too large for the ship to read'
MISSING = 'it had no conversation record'
UNREAD_RECORD = 'Its conversation record cannot be read, so input may be waiting in its program'


def _missing_allowed(seat, verb: str) -> bool:
    return verb == 'fresh' and kind(seat) == HUMAN


def kind(seat) -> str:
    return HUMAN if getattr(getattr(seat, 'session', None), 'human', False) else CREW


def _undone(verb: str) -> str:
    return 'not restarted' if verb == 'restart' else 'not started fresh'


def _act(verb: str) -> str:
    return 'a restart' if verb == 'restart' else 'a fresh start'


def words(seat, verb: str, why: str, *, look: bool = True, settle: bool = False) -> str:
    """The words of a hold: the seat stays running and nothing else changed; why; the safe next step."""
    text = f'{seat.name}: {_undone(verb)}; it stays running and this request changed nothing. {why}.'
    if settle:
        text += ' Ask again when it has settled.'
    elif look:
        text += f' It needs you to look: qd watch {seat.name} shows what can be read.'
    return text


def _held(seat, verb, why, **options):
    raise Held(words(seat, verb, why, **options))


def _launch_identity(launched) -> tuple:
    if launched is None:
        return ()
    return (launched.pane, launched.pid, launched.start, launched.at, launched.harness, launched.version)


def _stamp(state, program: str | None = None) -> tuple:
    """The record's reading of what waits and of the turn, as values: compared whole between the two readings."""
    turns = state.completed_turns or ()
    last = turns[-1] if turns else None
    return (state.turn_open, None if state.queued is None else tuple(state.queued), state.queue_error,
            getattr(state, 'input_hold', None), getattr(state, 'error_hold', None),
            state.last_input_at.isoformat() if state.last_input_at is not None else None,
            len(turns), last.ended.isoformat() if last is not None and last.ended is not None else None,
            state.conversation, None if state.pending_tools is None else tuple(state.pending_tools),
            _step(state, program))


def _step(state, program: str | None) -> tuple:
    """The measured step of the turn, where PROGRAM's reader keeps one: a newer step between the two readings
    disagrees."""
    from .stalled_restart import stamp
    return stamp(state, program)


def read(seat, verb: str) -> Reading:
    """One reading of the program's input evidence, or Held naming why it is not proved that nothing waits."""
    from . import idle
    from .door import Door
    from .seat import process_alive
    from .tmux import TmuxError

    launched = seat.launched()
    identity = _launch_identity(launched)
    try:
        pane = seat.pane()
    except (OSError, TmuxError):
        _held(seat, verb, 'Its window cannot be read, so input may be waiting in its program')
    if pane is None or pane.dead:
        if launched is not None and launched.start and process_alive(launched.pid, launched.start):
            _held(seat, verb, 'Its program still runs but its window cannot be read, so input may be waiting in it')
        return Reading(identity, True)
    if launched is None or (pane.id, pane.pid) != (launched.pane, launched.pid):
        _held(seat, verb, 'Its window is not the one its launch recorded, so what waits in it cannot be read')
    program = launched.harness or seat.harness.name
    if program != seat.harness.name:
        _held(seat, verb, f'It runs {program}, not the program its seat now names, so what waits cannot be read')
    witness = witnesses.witness(program)
    if witness is None:
        _held(seat, verb, witnesses.unknown(program, _act(verb)), look=False)
    if (why := witnesses.unread(program, launched.version, _act(verb))) is not None:
        _held(seat, verb, why, look=False)
    both = witness == witnesses.RECORD_AND_SCREEN

    # The record first (law: record-first).
    blind = None  # why the record could not be read, where a fresh start may rest on its screen alone
    record = state = info = None
    try:
        record = seat.record()
        state = seat.harness.state(record) if record is not None else None
        info = record.stat() if record is not None else None
    except record_file.PastBound:
        if verb != 'fresh':
            _held(seat, verb, UNREAD_RECORD)
        blind, record, state, info = PAST_BOUND, None, None, None
    except FileNotFoundError:
        if not _missing_allowed(seat, verb):
            _held(seat, verb, UNREAD_RECORD)
        blind, record, state, info = MISSING, None, None, None
    except OSError:
        _held(seat, verb, UNREAD_RECORD)
    if blind is None and state is None and not (both and idle.never_started(seat)):
        if not _missing_allowed(seat, verb):
            _held(seat, verb, 'It has no joined record, so input may be waiting in its program')
        blind = MISSING
    if state is not None:
        if state.queue_error:
            _held(seat, verb, f'What waits in its program cannot be settled ({state.queue_error}), '
                  'so input may be waiting')
        if state.queued is None:
            _held(seat, verb, 'What waits in its program cannot be read, so input may be waiting')
        if state.queued:
            _held(seat, verb, f'Input is waiting in its program; {_act(verb)} now would lose it')
        if (held := getattr(state, 'input_hold', None)):
            _held(seat, verb, f'An input of unknown standing is in its record ({held}), so input may be waiting')
        question = state.turn_open is True and seat.harness.waiting_for_human(state)
        stall = state.turn_open is True and not question and _stall_passes(seat, state)
        if state.turn_open is not False and not question and not stall:
            _held(seat, verb, 'It is busy with a turn, or the ship cannot tell whether it is, so input may be waiting',
                  settle=True, look=False)
        if not both and state.turn_open is not False and not stall:
            _held(seat, verb, 'Its record does not show its turn ended, so input may be waiting')
    else:
        question = stall = False

    # The screen second: two captures, the same, showing nothing waiting.
    door = Door(seat)
    first = door.screen()
    first_text = door.captured_text
    second = door.screen()
    if first is None or second is None:
        _held(seat, verb, 'Its screen cannot be read, so input may be waiting in its program')
    if first_text != door.captured_text or first != second:
        _held(seat, verb, 'What waits in its program changed while it was read, so input may be waiting',
              settle=True, look=False)
    screen = second
    if screen.queued:
        _held(seat, verb, f'Its screen shows input waiting in its program; {_act(verb)} now would lose it')
    if screen.box is not None and screen.box != '':
        _held(seat, verb, f'A draft is in its box; {_act(verb)} now would lose it')
    if screen.unknown:
        _held(seat, verb, 'What waits in its program cannot be read from its screen, so input may be waiting')
    if screen.box is None and not question:
        _held(seat, verb, 'Its box cannot be read, so a draft or input may be waiting in it')
    if state is not None and state.turn_open is False and screen.working is True:
        _held(seat, verb, 'Its record and its screen disagree about whether it is working, so input may be '
              'waiting', settle=True, look=False)
    if (blind is not None or not both) and not (idle.at_rest(screen) or stall and _stalled_screen(screen)):
        _held(seat, verb, 'Its screen is not at rest, so input may be waiting in its program')
    proved = ()
    if witness == witnesses.PREVIEW:
        if (why := witnesses.preview(seat, screen, pane, launched.version, state, launched)) is not None:
            _held(seat, verb, f'{why}, so input may be waiting')
        if witnesses.record_first(program, launched.version):
            _unconfirmed_hold(seat, verb)
        proved = witnesses.executables(launched)
        if proved is None:
            _held(seat, verb, witnesses.unproved(_act(verb)), look=False)
    return Reading(identity, False,
                   None if record is None else (str(record), *witnesses.identity(info)),
                   None if state is None else _stamp(state, program),
                   door.captured_text, proved, blind)


def _stalled_screen(screen) -> bool:
    """A stalled turn's screen: the door's empty box, nothing queued or unknown; its working sign may show."""
    return not (screen.box != '' or screen.queued or screen.unknown or screen.interruption or screen.starting
                or screen.fresh)


def _unconfirmed_hold(seat, verb: str) -> None:
    """A delivery the ship typed into this launch and has not yet settled may wait in the program unpreviewed."""
    from . import pending
    try:
        open_journals = [proof for proof in pending.active(seat) if proof.same_launch(seat)]
    except (RecordError, OSError, ValueError, KeyError, TypeError):
        _held(seat, verb, 'Its pending deliveries cannot be read, so input may be waiting in its program')
    if open_journals:
        _held(seat, verb, 'A message the ship typed into it is not yet settled by its record, so input may be waiting '
              'in its program')


def require(seat, verb: str) -> Reading:
    """The proof, as the last step before the old window is closed, after every other hold of the act has passed:
    two whole readings, one after the other, must each show nothing waiting and must agree. Returns the reading, whose
    ``blind`` names a record the fresh start could not read."""
    first = read(seat, verb)
    if (check := _LAST.get()) is not None:
        check(seat, verb)  # a route's own reading, between the two: the empty-input proof below stays the last step
    # Only where the first reading's own launch names a program that holds input it does not preview, as its adapter's
    # witness says (record_first), is the launch read again and the second reading taken a settle later; every other
    # program reads nothing more here.
    harness, version = first.launch[4:6] if len(first.launch) == 6 else (None, None)
    if witnesses.record_first(harness or seat.harness.name, version):
        launched = seat.launched()  # read again, as landed: an unreadable launch here refuses the act as before
        if launched is not None and witnesses.record_first(launched.harness or seat.harness.name, launched.version):
            time.sleep(witnesses.SETTLE_SECONDS)  # input the program holds unpreviewed surfaces in the second reading
    if read(seat, verb) != first:
        _held(seat, verb, 'What waits in its program changed while it was read, so input may be waiting',
              settle=True, look=False)
    return first


def note(seat, verb: str, blind: str | None = None, handoff: str | None = None) -> str:
    """What the proof line adds once the old program has ended: what no reading could keep, one line each."""
    parts = []
    if handoff is not None:
        parts.append(on_handoff(handoff))
    if blind is not None:
        parts.append(f'{blind}, so only its screen could be checked, and it showed nothing waiting; '
                     'input its program held without showing it could not be kept')
    if kind(seat) == HUMAN:
        parts.append('anything typed in the last instant before its program ended, a draft included, could not be kept')
    if (added := witnesses.note(getattr(seat.harness, 'name', None))) is not None:
        parts.append(added)
    return '\n'.join(f'{seat.name}: {part}' for part in parts)


def on_handoff(handoff_id: str) -> str:
    """What a fresh start that went ahead on the seat's counting handoff says it did not check."""
    return (f'started fresh on its handoff {handoff_id} without checking what waited in its program; any input in its '
            'window or queued in its program, and any draft in its box, was not kept')
