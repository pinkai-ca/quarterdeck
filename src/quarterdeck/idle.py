"""One ordinary live idle proof, independent of routing and explicit question recovery."""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import NamedTuple

from .harness.types import State


@dataclass(frozen=True)
class Hold:
    dimension: str
    reason: str


NO_RECORD = 'no record yet: nothing has run'


RECORD, RECORD_AND_SCREEN, RECORD_AND_WORD = 'record', 'record and screen', 'record and its own word'


class _Pair(NamedTuple):
    state: State | None
    hold: Hold | None


class Reading(_Pair):
    """The state and its hold, as a pair, and the witness that settled the tool state: the record alone, or
    the record and the screen where the screen was read second and said what the record could not."""

    def __new__(cls, state, hold, witness=RECORD):
        self = super().__new__(cls, state, hold)
        self.witness = witness
        self.settled = None  # a move's reading that admitted on a machine restart's settled notice (restart_settled)
        return self

    @property
    def reason(self):
        return self.hold.reason if self.hold else NO_RECORD if self.state is None else 'known idle'


def never_started(seat):
    """An explicit no-record join plus the current owned live pane, never generic absence."""
    try:
        joined = seat.join()
        if joined.record is not None or joined.reason != 'no record yet':
            return False
        launched, pane = seat.launched(), seat.pane()
        latest = seat.join()
        return bool(launched is not None and pane is not None and not pane.dead
                    and (pane.id, pane.pid) == (launched.pane, launched.pid)
                    and latest.record is None and latest.reason == 'no record yet'
                    and seat.launched() == launched)
    except (OSError, AttributeError, TypeError, ValueError):
        return False


REASONS = {
    'record': 'its record is unavailable',
    'identity': 'its launch or watch changed while reading',
    'turn-unknown': 'turn state unknown',
    'turn-open': 'a turn is open',
    'queue-unknown': 'queue state unknown',
    'queue-pending': 'input is queued',
    'queue-unrecorded': 'unrecorded queued input',
    'input-unknown': 'an input of unknown time is in its record',
    'tools-unknown': 'tool state unknown',
    'tools-pending': 'tools are pending',
    'completion': 'its last input has no recorded completion',
}


def tool_reason(state: State) -> str | None:
    """Tool detail is operational only; never render arguments, results or native identities."""
    if state.pending_tools == ():
        return None
    if state.pending_tools is None:
        return REASONS['tools-unknown']
    details = []
    observed = iter(state.active_tools)
    for name in state.pending_tools[:3]:
        # Tool names are bounded single-line labels, not source text or command arguments.
        label = ''.join(c for c in name if c.isascii() and (c.isalnum() or c in '._-'))[:64] or 'tool'
        item = next((item for item in observed if item.name == name), None)
        if item is not None and item.inbox_watch_started is not None:
            label = 'inbox watch (registration unproved)'
        since = item.started.isoformat() if item is not None and item.started is not None else 'unknown'
        details.append(f'{label} since {since}')
    if len(state.pending_tools) > 3:
        details.append(f'{len(state.pending_tools) - 3} more')
    return 'tools pending: ' + '; '.join(details)


def execution(seat, state: State) -> State:
    """A registered own inbox watch is infrastructure, while all other work stays pending."""
    if state.pending_tools is None or not state.pending_tools:
        return state
    if tuple(tool.name for tool in state.active_tools) != state.pending_tools:
        return state
    candidates = [index for index, tool in enumerate(state.active_tools)
                  if tool.inbox_watch_started is not None]
    if len(candidates) != 1:
        return state
    from . import inbox_watch
    index = candidates[0]
    if not inbox_watch.current(seat, state.active_tools[index].inbox_watch_started,
                               getattr(state, 'watch_calls', None)):
        return state
    return replace(state,
                   pending_tools=state.pending_tools[:index] + state.pending_tools[index + 1:],
                   active_tools=state.active_tools[:index] + state.active_tools[index + 1:])


def unlifted_queue_error(state) -> bool:
    """Whether STATE's queue error carries a marker that any program's adapter declares is not waiting input
    (harness.capabilities.unlifted_queue_errors), alone or inside a composite. Only the explicit counted Systems
    recovery passes it (handoff_refresh._grouped_fresh); no counted lift of a queue clears it, at the original reading
    or a later one (compaction.counted_idle and obstruction, requested_start.hold, Service.handoff_quiet)."""
    from .harness import NAMES
    from .harness.capabilities import unlifted_queue_errors
    error = getattr(state, 'queue_error', None)
    return isinstance(error, str) and any(marker in error for name in NAMES for marker in unlifted_queue_errors(name))


def check(state: State | None, seat=None, *, explicit=False, ignore_waiting=False) -> Hold | None:
    """Unknown is never empty. Only native, timed active-input completion supplies proof."""
    if state is None:
        return None if seat is not None and never_started(seat) else Hold('record', 'it has no joined record')
    if seat is not None:
        state = execution(seat, state)
    if held := getattr(state, 'error_hold', None):
        # An adapter's named hold for an unmeasured provider error form: it names the turn it leaves open.
        return Hold('error-unmeasured', held)
    if state.turn_open is not False:
        key = 'turn-open' if state.turn_open is True else 'turn-unknown'
        return Hold(key, REASONS[key])
    if not ignore_waiting:
        if state.queue_error and not explicit:
            return Hold('queue-unknown', f'queue unknown: {state.queue_error}')
        if state.queued is None:
            return Hold('queue-unknown', REASONS['queue-unknown'])
        if state.queued and getattr(state, 'unrecorded_queued', 0) == len(state.queued):
            # The unrecorded queue is named apart only if it is the one hold left.
            other = check(state, explicit=explicit, ignore_waiting=True)
            return other if other is not None else Hold('queue-unrecorded', REASONS['queue-unrecorded'])
        if state.queued:
            return Hold('queue-pending', REASONS['queue-pending'])
    if held := getattr(state, 'input_hold', None):
        # Named by an adapter's own state; only after an earlier busy reason clears, and never lifted by a screen.
        return Hold('input-unknown', held)
    if state.pending_tools != ():
        key = 'tools-unknown' if state.pending_tools is None else 'tools-pending'
        return Hold(key, tool_reason(state))
    if not any(turn.timed and turn.started is not None and turn.ended is not None
               and state.last_input_at is not None
               and turn.started <= state.last_input_at <= turn.ended
               for turn in state.completed_turns):
        return Hold('completion', REASONS['completion'])
    return None


WATCH_ALONE = (('shell', 1),)


def named(names) -> str:
    """What a screen names in its background, by kind and count: labels and numbers only."""
    return ' and '.join(f"{count} {kind}{'' if count == 1 else 's'}" for kind, count in names)


def own_watch_call(seat, state: State) -> bool:
    """The record's own word for a single shell on the screen, where it cannot say the whole tool state: the most
    recently started call it still shows active is the exact own-watch command, and that call fits this seat's
    live registration. The process table proves a shape, never a command: a watch run inside a longer command
    shows the same shape while its watch stage runs, but its call is not the exact command, so it is a later
    active call that is no candidate, and the one shell is not proved. A call whose start the record does not
    give, or two calls started at the same latest moment, prove nothing either."""
    from . import inbox_watch
    tools = state.active_tools
    if not tools or any(tool.started is None for tool in tools):
        return False
    latest = max(tool.started for tool in tools)
    newest = [tool for tool in tools if tool.started == latest]
    return (len(newest) == 1 and newest[0].inbox_watch_started is not None
            and inbox_watch.current(seat, newest[0].inbox_watch_started, getattr(state, 'watch_calls', None)))


def _tell(observe, event, **fields):
    """An optional in-process observer of a decision where it is made; it never alters one."""
    if observe is not None:
        observe(event, **fields)


CENSUS_REFUSED = 'census-refused'
CENSUS_REASONS = frozenset({'frame', 'size', 'launch', 'pin', 'record', 'input', 'sample-pid', 'children',
                            'host-birth', 'host-image', 'edges', 'recapture', 'bracket', 'witness'})


def _log_census_change(seat, launched, reason):
    """Remember only the last successful append, across callers and service restarts."""
    import hashlib
    import json

    from . import durable, ship_locks, trusted_files
    from .servicectl import append_log
    from .turn_failure import metadata

    runtime = seat.ship.runtime
    identity = (launched.pane, launched.pid, launched.start, launched.at, reason)
    mark = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    folder = trusted_files.make(runtime, seat.name)
    path = folder / 'census-refused.sha256'
    # Serialize only the comparison and publication. Never take a readiness or launch lock here.
    with ship_locks.held(ship_locks.for_seat_file(folder, path.name), 'census diagnostic', wait=0.1):
        try:
            if metadata(path) == mark:
                return
        except (OSError, ValueError):
            pass  # a missing or unreadable marker cannot prove that this reason was logged
        append_log(runtime, CENSUS_REFUSED, seat=seat.name, reason=reason)
        durable.replace_file(path, mark)


def _census_refused(seat, launched, reason, observe, *, door=None, screen=None):
    """Observe every refusal before fallback, even when the service log is unchanged or unavailable."""
    if type(reason) is not str or reason not in CENSUS_REASONS:
        reason = 'witness'
    try:
        _log_census_change(seat, launched, reason)
    except Exception:
        pass
    try:
        _tell(observe, CENSUS_REFUSED, seat=seat.name, reason=reason)
    except Exception:
        pass
    try:
        from .box_text_frames import keep_census
        keep_census(seat, launched, reason, door, screen)
    except Exception:
        pass  # private evidence is independent of the log, the observer and the decision


def history_rest(seat, state, screen):
    """SCREEN, read as not working where the record shows the turn closed and the program's own history reader
    (capabilities.history_rest_reader) proves its activity unknown only through old activity markers above its last
    completion clock, with no live sign from that clock down; every other screen exactly as it is. It settles only the
    screen's activity: tools, the queue and every other hold are the caller's to read."""
    if screen is None or screen.working is not None or state is None or getattr(state, 'turn_open', None) is not False:
        return screen
    from .harness.capabilities import history_rest_reader
    harness = getattr(getattr(seat, 'harness', None), 'name', None)
    launched = seat.launched() if callable(getattr(seat, 'launched', None)) else None
    reader = history_rest_reader(harness, getattr(launched, 'version', None)) if isinstance(harness, str) else None
    if reader is None or not reader(screen):
        return screen
    return replace(screen, working=False)


def refresh_screen(door, state, *, observe=None):
    """A fresh check at a refresh gate. Only the idle proof can read a census-dependent rest.

    Preserve the gate's own Door and its wait diagnostics. All other programs, open
    turns and known work take their ordinary screen reading without a census, read through
    history_rest: old activity markers above a closed turn's last clock are not a running turn.
    """
    from .harness.capabilities import crew_census_reader
    seat = getattr(door, 'seat', None)
    if (getattr(getattr(seat, 'harness', None), 'program_pin', None) is not None
            and getattr(state, 'pending_tools', ()) is None and state.turn_open is False
            and crew_census_reader(seat.harness.name, getattr(seat.launched(), 'version', None))
            and (hold := check(state)) is not None and hold.dimension == 'tools-unknown'
            and check(replace(state, pending_tools=())) is None):
        _, remaining, _ = second(seat, state, hold, census=True, _refresh_door=door, observe=observe)
        if door.crew_rest and remaining is not None:
            return None
        return door.refused_frame()[1]
    return history_rest(seat, state, door.screen())


def second(seat, state: State, hold: Hold, *, explicit=False, screen=None, own_watch_only=False,
           handoff_closed_at: datetime | None = None, observe=None, census=False, _refresh_door=None):
    """The screen, read second, where the record cannot say whether a tool is open (law: record-first).

    Returns the state, its hold and what the screen showed, in words, or None where it was not read. The screen
    settles the tool state only together with the record: the record shows the turn ended, nothing queued and its
    last input complete, and the door reads the composer at rest. The program's own bottom line then names what
    it runs in its background, in a form measured on the launched version. Nothing named is rest. One shell is
    rest only where it is this seat's registered watch: the record names the exact watch command as the last
    call it still shows active (own_watch_call), and the process table shows the registered watch alone in a
    shell of its own under the launched program. Anything else it names is work, held under its name. A screen
    that does not say settles nothing: the record's unknown stands, and the hold says what the screen lacked.
    A program version with no measured bottom line has no second witness in its screen, and the screen is not
    read for it. A caller that has already proved a single own watch from its exact native response can ask
    for only the measured single-watch witness, including on a version whose footer cannot prove general rest.
    A requested refresh can supply its already-proved native handoff closure for that single-watch reading.
    Only an idle decision or an automatic refresh gate opts into the launch-bound census.
    A status reading or a caller supplying a screen never uses it.
    """
    if hold.dimension != 'tools-unknown' or state is None or state.pending_tools is not None:
        _tell(observe, 'skip', reason='not-tools-unknown')
        return state, hold, None
    rest = replace(state, pending_tools=(), active_tools=())
    left = check(rest, explicit=explicit)
    if (left is not None and left.dimension == 'completion' and own_watch_only
            and isinstance(handoff_closed_at, datetime) and handoff_closed_at.utcoffset() is not None):
        left = None
    _tell(observe, 'left', hold=left)
    if left is not None and left.dimension != 'queue-unrecorded':
        _tell(observe, 'skip', reason='record-after-tools')
        return state, hold, None  # the record itself must show everything else at rest
    # Unrecorded queued input alone stands beside the tool state: the screen settles the tools as it would without
    # it, and the input stays held (left), whatever the screen says of the tools.
    from . import inbox_watch
    from .door import Door
    from .tmux import TmuxError

    def unknown(lacked):
        return state, Hold('tools-unknown', f"{REASONS['tools-unknown']}: {lacked}"), lacked

    try:
        launched = seat.launched()
        version = getattr(launched, 'version', None)
        _tell(observe, 'version', version=version)
        if version is None or version not in getattr(seat.harness, 'background_versions', ()):
            _tell(observe, 'skip', reason='version')
            return state, hold, None
        door = None
        if screen is None:
            from .harness.capabilities import crew_census_reader
            door = _refresh_door if _refresh_door is not None else Door(seat)
            if (census and not own_watch_only and left is None and not state.active_tools
                    and state.open_tool is None
                    and getattr(seat.harness, 'program_pin', None) is not None
                    and crew_census_reader(seat.harness.name, version)):
                try:
                    screen = door.screen(census=(launched, state))
                except (OSError, TmuxError):
                    _census_refused(seat, launched, 'frame', observe, door=door)
                    raise
                if not door.crew_rest:
                    _census_refused(seat, launched, door.census_reason, observe, door=door, screen=screen)
            else:
                screen = door.screen()
    except (OSError, TmuxError):
        # The capture goes through the tmux wrapper: a pane gone between the check and the capture, a server that
        # does not answer or a line it cannot parse is that wrapper's own error. It never leaves the proof and it
        # is never rest: the record's unknown stands.
        _tell(observe, 'skip', reason='unreadable')
        return unknown('its screen could not be read')
    _tell(observe, 'screen', screen=screen, version=version)
    if not at_rest(screen):
        _tell(observe, 'skip', reason='not-at-rest')
        return unknown('its screen is not the composer at rest')
    names = seat.harness.background(screen, version)
    _tell(observe, 'background', names=names)
    if names is None and left is None:
        # A measured plain, empty rest the adapter reads only with the record beside it (capabilities), never from
        # the screen alone: the record must show everything else at rest, its last input completed included.
        from .harness.capabilities import plain_rest_reader
        if door is not None and getattr(door, 'crew_rest', False) is True:
            # Neither a saved screen nor a different (including queue-lifted) state can reuse a census.
            names = ()
            _tell(observe, 'plain-rest', names=names)
        elif (plain := plain_rest_reader(getattr(seat.harness, 'name', None))) is not None:
            names = plain(screen, state, version, launched)
            _tell(observe, 'plain-rest', names=names)
    if names is None:
        _tell(observe, 'skip', reason='unmeasured-form')
        return unknown("its screen's bottom line is not a measured form")
    rest_versions = getattr(seat.harness, 'background_rest_versions', seat.harness.background_versions)
    if version not in rest_versions and not own_watch_only:
        saw = f'{named(names)} in the background' if names else 'nothing in the background'
        return state, hold, saw
    if names == ():
        if own_watch_only:
            return unknown('its screen does not show its inbox watch alone')
        return rest, left, 'nothing in the background'
    if names == WATCH_ALONE and own_watch_call(seat, state) and inbox_watch.alone(seat):
        return rest, left, 'only its inbox watch in the background'
    saw = f'{named(names)} in the background'
    if names == WATCH_ALONE:
        saw += ', not proved to be its inbox watch alone'
    return state, Hold('tools-pending', f'tools pending: its screen shows {saw}'), saw


OWN_WATCH_NOTICE = 'task notification queue unresolved'


BASH_UNKNOWN = 'pending Bash task identity unproved'
NOTICE_UNKNOWN = 'task notification identity unproved'
WATCH_VERSION = 'single inbox watch footer and registration unmeasured on this version'
NOTICE_VERSION = 'completed inbox watch notice at rest unmeasured on this version'
EMPTY_VERSION = 'unwatched inbox at rest unmeasured on this version'
WATCH_REGISTRATION = 'sole inbox watch registration unproved'
WATCH_EXTRA = 'extra shell beside the inbox watch'
WATCH_SCREEN = 'single inbox watch footer unproved'
WATCH_PROCESS = 'registered inbox watch alone in its shell unproved'
EMPTY_SCREEN = 'empty composer and measured no-shell footer unproved'
WATCH_NOTICE = 'single completed inbox watch notice unproved'
WATCH_ENDED = 'completed inbox watch retirement unproved'
INBOX_REASONS = (
    BASH_UNKNOWN, WATCH_VERSION, EMPTY_VERSION, WATCH_REGISTRATION, WATCH_SCREEN, WATCH_PROCESS,
    WATCH_EXTRA, EMPTY_SCREEN, 'no measured bookkeeping explains the tool doubt',
    'remote input request unproved', 'metadata session mismatch', 'linked session mismatch',
    'child doubt', 'unknown tool rows', 'unresolved background task',
    'an unbound, early or unknown call', 'an unread or unfinished row', 'other tools are active',
    'completed turn or tool evidence changed', 'single acknowledged inbox watch unproved',
    'other inbox tool evidence unresolved', 'the composer could not be read', REASONS['completion'],
    'inbox move exception requires a human seat', 'the box is not proved empty and idle',
)


@dataclass(frozen=True, repr=False)
class InboxExtent:
    launch: object
    generation: dict | None
    record: object
    reading: tuple
    watch_generation: tuple
    registration: tuple


@dataclass(frozen=True, repr=False)
class InboxProof:
    """In memory only. The two decisions for a move must see the very same extent and registration."""
    form: str
    extent: InboxExtent
    called: datetime | None
    watch_calls: tuple | None = None  # the reading's inbox-watch calls the decision was made under (rivals)


def inbox_extent(seat, record):
    from . import inbox_watch, move_hold
    from .harness.base import record_fingerprint
    runtime = seat.ship.runtime
    return InboxExtent(seat.launched(), move_hold.generation(seat), record, seat.harness.reading_fingerprint(record),
                       record_fingerprint(inbox_watch.generation_path(runtime, seat.name)),
                       record_fingerprint(inbox_watch.proof_path(runtime, seat.name)))


def _single_watch(state):
    return (len(state.active_tools) == 1 and state.active_tools[0].name == 'Bash'
            and state.active_tools[0].inbox_watch_started is not None)


def notice_version_hold(state):
    if getattr(state, 'own_watch_completion', None) is not None or _single_watch(state):
        return NOTICE_VERSION
    return NOTICE_UNKNOWN


def inbox_record(seat, record, launch, state, *, wake=False):
    """No handoff, queue or timing exception. A watch can never authorize a wake."""
    if not seat.session.human:
        return None, 'inbox move exception requires a human seat'
    if held := check(replace(state, pending_tools=(), active_tools=())):
        return None, REASONS.get(held.dimension, 'other inbox tool evidence unresolved')
    blocker = getattr(state, '_background_blocker', None)
    if blocker == "a child's work or doubt":
        return None, 'child doubt'
    if state.open_tool is not None or len(state.active_tools) > 1:
        return None, 'other tools are active'
    if getattr(launch, 'version', None) != seat.harness.inbox_version:
        if _single_watch(state):
            return None, WATCH_VERSION
        if state.active_tools:
            return None, BASH_UNKNOWN if state.active_tools[0].name == 'Bash' else 'other tools are active'
        if blocker == 'an unbound, early or unknown call':
            return None, blocker
        return None, EMPTY_VERSION
    if wake and state.active_tools:
        return None, 'other tools are active'
    view, reason = seat.harness.inbox_view(record, launch, state, receipts=wake)
    if wake and view is not None and (view.pending_tools != () or view.active_tools or check(view) is not None):
        return None, 'other inbox tool evidence unresolved'
    return view, reason


def inbox_screen(seat, launch, screen):
    return at_rest(screen) and seat.harness.background(screen, launch.version) == ()


def same_inbox(seat, proof, screen):
    if not at_rest(screen) or proof.form not in ('single inbox watch', 'registered watch', 'completed watch',
                                                'empty inbox tools'):
        return False
    from . import inbox_watch
    launch = proof.extent.launch
    if proof.form in ('single inbox watch', 'registered watch'):
        if seat.harness.extra_shells(screen) or not inbox_watch.current(seat, proof.called, proof.watch_calls):
            return False
    if proof.form == 'single inbox watch' and (
            seat.harness.background(screen, launch.version) != WATCH_ALONE or not inbox_watch.alone(seat)):
        return False
    if proof.form == 'completed watch' and not inbox_watch.completed(seat, proof.called, proof.watch_calls):
        return False
    if proof.form == 'empty inbox tools' and not inbox_screen(seat, launch, screen):
        return False
    record = seat.record()
    return record is not None and proof.extent == inbox_extent(seat, record)


def _inbox_composer(seat, launch, state, form, hold=None):
    from .door import Door
    from .tmux import TmuxError
    try:
        screen = Door(seat).screen()
    except (OSError, TmuxError):
        return Reading(state, Hold('tools-unknown', 'the composer could not be read'))
    if screen is None or screen.box is None or screen.unknown:
        return Reading(state, Hold('tools-unknown', 'the composer could not be read'))
    if not at_rest(screen):
        return Reading(state, Hold('tools-unknown', BOX.reason))
    if form in ('single inbox watch', 'registered watch') and seat.harness.extra_shells(screen):
        return Reading(state, Hold('tools-unknown', WATCH_EXTRA))
    if form == 'single inbox watch':
        if seat.harness.background(screen, launch.version) != WATCH_ALONE:
            return Reading(state, Hold('tools-unknown', WATCH_SCREEN))
        if not own_watch_call(seat, state):
            return Reading(state, Hold('tools-unknown', WATCH_REGISTRATION))
        rest, held, _ = second(seat, state, hold, screen=screen, own_watch_only=True)
        if held is not None:
            return Reading(state, Hold('tools-unknown', WATCH_PROCESS))
        state = rest
    elif form == 'empty inbox tools' and not inbox_screen(seat, launch, screen):
        return Reading(state, Hold('tools-unknown', EMPTY_SCREEN))
    return Reading(state, None, form)


class InboxHold(Hold):
    """An inbox refusal is final even at a wall."""


def _inbox_move(seat, record, launch, original, proved):
    """Read a person's move inside the launch, record and registration checks, including the last witness."""
    state, hold = proved
    version = getattr(launch, 'version', None)
    measured = version == seat.harness.inbox_version
    # The existing wall proof has its own reader for closed items. A waiting notice is open,
    # and independent tool doubt prevents the reader from issuing that historical proof.
    prior = getattr(original, '_background_notices', None)
    if (measured and hold and getattr(original, 'own_watch_completion', None) is None
            and (getattr(original, '_closed_history', None) is not None
                 or prior is not None and prior.items and not any(item.open for item in prior.items))):
        return proved
    if hold and hold.dimension == 'queue-unknown' and state.queue_error == OWN_WATCH_NOTICE:
        if state.queued != ():
            return Reading(state, Hold('queue-unknown', 'other input queued beside a task notification'))
        if not measured:
            return Reading(state, Hold('queue-unknown', notice_version_hold(original)))
        if getattr(state, 'own_watch_completion', None) is None and state.pending_tools is None:
            view, reason = seat.harness.inbox_view(record, launch, state)
            if view is not None:
                state = view
            elif reason in INBOX_REASONS:
                return Reading(state, Hold('queue-unknown', WATCH_NOTICE + ': ' + reason))
        if len(state.active_tools) > 1:
            return Reading(state, Hold('queue-unknown', 'other tools beside an inbox notice'))
        if getattr(state, 'own_watch_completion', None) is None:
            return Reading(state, Hold('queue-unknown', WATCH_NOTICE))
        rest = own_watch_rest(seat, state, hold)
        if rest is None:
            left = check(replace(state, queue_error=None, pending_tools=(), active_tools=()))
            return Reading(state, left or Hold('queue-unknown', WATCH_ENDED))
        return _inbox_composer(seat, launch, rest, 'completed watch')
    # Preserve earlier decisions, including a turn or an input that still holds after registration.
    if hold and hold.dimension not in ('tools-pending', 'tools-unknown'):
        return proved
    if not measured and original.pending_tools == ('Bash',) and not original.active_tools:
        return Reading(state, Hold('tools-pending', BASH_UNKNOWN))
    if _single_watch(original) and original.pending_tools == ('Bash',):
        if not measured:
            return Reading(state, Hold('tools-pending', WATCH_VERSION))
        if hold is None:
            return _inbox_composer(seat, launch, state, 'registered watch')
        if hold.dimension == 'tools-pending':
            return Reading(state, Hold('tools-pending', WATCH_REGISTRATION))
    if hold is None and (original.active_tools or original.pending_tools):
        return Reading(state, Hold('tools-pending', 'other tools are active'))
    if not hold or hold.dimension != 'tools-unknown':
        return proved
    view, reason = inbox_record(seat, record, launch, state)
    if reason:
        return Reading(state, Hold('tools-unknown', reason if reason in INBOX_REASONS
                                   else 'other inbox tool evidence unresolved'))
    if view.active_tools:
        return _inbox_composer(seat, launch, state, 'single inbox watch', hold)
    return _inbox_composer(seat, launch, view, 'empty inbox tools')


def move_reading(seat) -> Reading:
    """Only a person's pool move may set aside a single proved completion or use the inbox reread."""
    if hasattr(seat.harness, 'inbox_version'):
        return reading(seat, _inbox_move_requested=True)
    return ordinary_move(seat)


def ordinary_move(seat):
    """Earlier move rules for callers without a final inbox recheck."""
    proved = reading(seat)
    if proved.hold is None or not getattr(getattr(seat, 'session', None), 'human', False):
        return proved
    rest = own_watch_rest(seat, proved.state, proved.hold)
    return proved if rest is None else Reading(rest, None, proved.witness)


def own_watch_rest(seat, state: State | None, hold: Hold) -> State | None:
    """The state without its own completed watch and that watch's waiting notice, or None where it is not exactly
    that."""
    called = getattr(state, 'own_watch_completion', None)
    if (state is None or called is None or hold.dimension != 'queue-unknown'
            or state.queue_error != OWN_WATCH_NOTICE or state.queued != ()):
        return None
    rest = replace(state, queue_error=None, pending_tools=(), active_tools=())
    if check(rest) is not None:
        return None
    from . import inbox_watch
    return rest if inbox_watch.completed(seat, called, getattr(state, 'watch_calls', None)) else None


def at_rest(screen) -> bool:
    """The door's own reading of a composer at rest: its box read and empty, and nothing else on the screen."""
    return not (screen is None or screen.box != '' or screen.working is not False or screen.queued
                or screen.unknown or screen.interruption or screen.starting or screen.fresh)


BOX = Hold('box', 'the box is not proved empty and idle')


def release(seat, state: State | None, hold: Hold | None, asked, *, ignore_waiting=False) -> Hold | None:
    """The seat's own word, where neither its record nor its screen settles what it has running.

    ``asked`` is when the seat itself, proved as its own request is proved, said that what it has running may
    be lost. Returns the hold that still stands, or None. Only a hold of the tool state is the seat's to lift,
    since only what it started is its own to give up. The word covers what runs at the end of the turn it was
    given in and no more: the record must show that turn ended, timed, spanning the moment of asking, with no
    input since, an error-free empty queue and the input's completion, and the door must read the composer at
    rest. A word given in an earlier turn than the one that last ended lifts nothing, and neither does one
    whose time is unknown.
    """
    if (hold is None or hold.dimension not in ('tools-unknown', 'tools-pending') or state is None
            or asked is None or asked.tzinfo is None):
        return hold
    remaining = check(replace(state, pending_tools=(), active_tools=()), ignore_waiting=ignore_waiting)
    if remaining is not None:
        return remaining
    ending = state.completed_turns[-1] if state.completed_turns else None
    if (ending is None or not ending.timed or ending.started is None or ending.ended is None
            or not ending.started <= asked <= ending.ended
            or state.last_input_at is None or state.last_input_at > asked):
        return hold  # the turn that last ended is not the one the word was given in
    from .door import Door
    from .tmux import TmuxError
    try:
        screen = Door(seat).screen()
    except (OSError, TmuxError):
        return BOX  # a capture that fails is never an empty box, and its error never leaves the proof
    if ignore_waiting and screen is not None:
        screen = replace(screen, box='', queued=0)
    return None if at_rest(screen) else BOX


def restart_settled(seat, launched, record, state):
    """((state, turns), Settlement) of the settled reading, for the subscription move and the automatic counted
    decision alone, where STATE, the ordinary reading, holds on exactly the stopped notice a machine restart settles
    and the program's own proof holds (harness capability restart_settlement); else None, and STATE stands. The one
    form both consumers take; never a general reading."""
    from .harness import capabilities
    proof = capabilities.restart_settlement(getattr(seat.harness, 'name', None))
    if proof is None or state is None or state.queue_error != proof.HOLD:
        return None
    settlement = proof.settle(seat, launched, record, seat.harness.binding(record))
    if settlement is None:
        return None
    read = proof.settled_read(seat.harness, record, settlement)
    return None if read is None else (read, settlement)


def reading(seat, *, explicit=False, relaunch=False, observe=None, _inbox_move_requested=False):
    """Read the shared proof. A move's own inbox witness must precede the final generation check and publication.
    A move's reading alone may read a machine restart's settled notice (restart_settled): every rule below then judges
    that reading, the Reading carries the settlement it used, and the published hold stays the ordinary reading's."""
    from . import move_hold
    binding = move_hold.generation(seat)
    state = None
    witness = RECORD
    settled = ordinary_hold = None
    try:
        record = seat.record()
        person = _inbox_move_requested and getattr(getattr(seat, 'session', None), 'human', False)
        extent = inbox_extent(seat, record) if person and record is not None else None
        state = original = seat.harness.state(record) if record is not None else None
        if _inbox_move_requested and state is not None:
            found = restart_settled(seat, seat.launched(), record, state)
            if found is not None:
                ordinary_hold = check(execution(seat, state), explicit=explicit)
                (state, _), settled = found
                original = state
        if state is not None:
            state = execution(seat, state)
        published_hold = check(state, seat=seat if state is None else None, explicit=explicit)
        reader = getattr(seat.harness, 'state_for_relaunch', None)
        if (relaunch and state is not None and state.pending_tools is None and reader is not None
                and binding is not None and binding['harness'] == getattr(seat.harness, 'name', None)):
            launched_at = None
            try:
                parsed = datetime.fromisoformat(binding['at'])
                if parsed.tzinfo is not None:
                    launched_at = parsed
            except (TypeError, ValueError):
                pass
            state = execution(seat, reader(record, launched_at))
        hold = check(state, seat=seat if state is None else None, explicit=explicit)
        _tell(observe, 'record', state=state, hold=hold)
        if (extent is not None and state is not None and extent.launch is not None
                and getattr(extent.launch, 'version', None) not in seat.harness.background_rest_versions):
            ordinary = Reading(state, hold)
            result = _inbox_move(seat, record, extent.launch, original, ordinary)
            state, hold = result
            if result is not ordinary and hold is not None:
                hold = InboxHold(hold.dimension, hold.reason)
            if seat.record() != record or extent != inbox_extent(seat, record):
                state, hold = None, Hold('identity', REASONS['identity'])
            elif hold is None and result.witness != RECORD:
                called = original.active_tools[0].inbox_watch_started if len(original.active_tools) == 1 else None
                witness = InboxProof(result.witness, extent, called, getattr(original, 'watch_calls', None))
            published_hold = hold
        elif (_inbox_move_requested and not person and hold and hold.dimension in ('tools-unknown', 'queue-unknown')
              and getattr(seat.launched(), 'version', None) == seat.harness.inbox_version
              # A stopped watch from the previous launch is still a queue hold. Only the
              # wall's independent closed-history proof can lift it, never the inbox route.
              and not (hold.dimension == 'queue-unknown' and getattr(original, '_closed_history', None) is not None)
              and any(tool.inbox_watch_started is not None for tool in state.active_tools)):
            hold = published_hold = InboxHold(hold.dimension, 'inbox move exception requires a human seat')
        elif hold is not None and hold.dimension == 'tools-unknown':
            # The screen says the same of the launch-scoped view and of the ordinary one: what runs now.
            state, hold, saw = second(seat, state, hold, explicit=explicit, observe=observe, census=True)
            if hold is None or hold.dimension == 'tools-pending':
                witness = RECORD_AND_SCREEN
                if published_hold is not None and published_hold.dimension == 'tools-unknown':
                    published_hold = hold
    except OSError:
        hold = published_hold = Hold('record', 'its record is unreadable')
    if move_hold.generation(seat) != binding:
        state = None
        hold = published_hold = Hold('identity', REASONS['identity'])
        witness = RECORD
        settled = None
    elif settled is not None:
        published_hold = ordinary_hold  # a settled notice is the move's alone: the status keeps the ordinary hold
    # A relaunch allowance must not clear the ordinary move/status hold.
    move_hold.publish(seat, binding, published_hold)
    result = Reading(state, hold, witness)
    result.settled = settled if hold is None else None  # only a reading that admits carries the settlement it used
    return result
