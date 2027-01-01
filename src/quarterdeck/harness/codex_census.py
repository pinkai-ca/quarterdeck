"""One crew rest, plain or framed, on a pinned Linux launch. No process evidence survives the Door reading."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import time

from .. import sandbox, unread_screen
from ..ship import ShipError
from ..tmux import TmuxError
from .codex import PLACEHOLDER, UNFRAMED_FOOTER
from .codex_screen_forms import (BACKGROUND_180_VERSION, CREW_180_GEOMETRIES, PLAIN_180_RIGHT,
                                 _crew_activity, _crew_cells)
from .types import Screen


_CLOCK = re.compile(r'▸ Worked for (?:[0-9]+m )?[0-5]?[0-9]s • (?:[1-9]|1[0-2]):[0-5][0-9] [AP]M')
_STATUS = re.compile(r'  GPT-6\.3 Astra high · ~?/\S+ · \S.*')
_PROC = Path('/proc')
_NS = 1_000_000_000


def empty(screen, width, height):
    """The ended form alone. The fresh detail, either count and any misplaced fragment all hold."""
    if ((width, height) not in CREW_180_GEOMETRIES or type(screen) is not Screen
            or screen.box not in (None, '') or screen.working is True or screen.unknown is not None
            or screen.interruption is not None or screen.starting or screen.fresh is not None
            or screen.queued or screen.shows or screen.echoes or screen.quota):
        return False
    raw = screen.text.removesuffix('\n').split('\n')
    p = height - 4
    prompt = '› ' + PLACEHOLDER
    if (len(raw) != height or raw[p] != prompt.ljust(width)
            or raw[p-9:p] != [' ' * width] * 9 or raw[p+1] != ' ' * width
            or raw[-1][:-24] != UNFRAMED_FOOTER.ljust(width - 25)
            or not PLAIN_180_RIGHT.fullmatch(raw[-1][-24:])):
        return False
    rows = [line.rstrip(' ') for line in raw]
    if (rows.count(prompt) != 1 or not _STATUS.fullmatch(rows[-2])
            or any((cells := _crew_cells(line)) is None or cells > width for line in raw[p-16:])
            or _crew_cells(raw[-2]) != width or _crew_cells(rows[-2]) < 89 or _crew_cells(raw[-1]) != width - 1
            or any('tab to queue message' in row or 'Messages to be submitted' in row
                   or re.search(r'\((?:\d+h )?(?:\d+m )?\d+s(?:\)| • )', row) for row in rows)
            or _crew_activity(rows, p, (), empty=True) is not False):
        return False
    clocks = [i for i, row in enumerate(rows) if _CLOCK.fullmatch(row)]
    return len(clocks) == 1 and clocks[0] < p-3


# The crew's framed 0.180.0 rest, measured on two seats' kept census frames at 318 by 71 (structure only): the
# composer's box between two full-width rules, the status and the footer below it, and above it the last completion
# clock followed only by the last reply, whose length varies. Its display is the one measured.
FRAMED_GEOMETRY = (318, 71)
FRAMED_SHOWS = {'model': 'gpt-6.3-astra', 'effort': 'high', 'service_tier': 'standard'}
FRAMED_MODEL = 'GPT-6.3 Astra'
# The status row's shortest content is the pattern's own (_STATUS): its fixed words, a one-character folder and a
# one-character label. Its longest is the window: the row is padded to the full width.
FRAMED_STATUS_SHORTEST = '  GPT-6.3 Astra high · /x · y'


def _reply_tail(rows, raw, clock, end, width):
    """Rows CLOCK+1 to END (the row above the upper rule) are the last reply alone: at least one bullet row, the
    two-space continuation rows that follow a bullet, and blank or space-padded rows no wider than the pane."""
    bullet = False
    for at in range(clock + 1, end + 1):
        row = rows[at]
        if not row:
            if len(raw[at]) > width:
                return False
        elif row.startswith('• ') and row[2:3].strip():
            bullet = True
        elif not (bullet and row.startswith('  ') and row[2:3].strip()):
            return False
    return bullet


_ELAPSED = re.compile(r'\((?:\d+h )?(?:\d+m )?\d+s(?:\)| • )')  # an elapsed time as the crew's rows draw it


def framed_history(screen, width, height):
    """The framed rest's activity is unknown only through old activity signs: the screen reader left it unknown
    (working None, never True) with an empty box, at the one measured geometry, because finished turns above the last
    completion clock say 'esc to interrupt' or quote a live row's form. A running turn's live heading is transient and
    never enters the transcript, so any such sign above a completion clock is history. The proof, by that clock alone:
    the clock is in view above the reply; above it stands at least one interrupt marker or live form, the reader's
    only cause; from it down stands no marker, live form, elapsed time or count fragment; and nowhere stands a
    standalone terminal row, a queue hint, pending messages, a preview header or a queue item. The door's transcript
    reading (activity_class) is not this proof and is unchanged. It says nothing of tools or of the turn: the caller's
    closed record and its own checks still decide."""
    from .codex import (ACTIVITY, ACTIVITY_ELAPSED, COUNT_FRAGMENT, QUEUE_HINT, TERMINAL_ROW, WORKING, FramedScreen,
                        _live_row)
    from .codex_screen_forms import LIVE_TAIL, MARKER
    from .queue_witness import CODEX_ITEM, CODEX_PREVIEW
    if ((width, height) != FRAMED_GEOMETRY or type(screen) is not FramedScreen or screen.frame_width != width
            or screen.working is not None or screen.box != '' or screen.unknown is not None
            or screen.interruption is not None or screen.starting or screen.fresh is not None or screen.queued):
        return False
    raw = screen.text.removesuffix('\n').split('\n')
    if len(raw) != height:
        return False
    rows = [line.rstrip(' ') for line in raw]
    clocks = [i for i, row in enumerate(rows) if _CLOCK.fullmatch(row)]
    if not clocks or clocks[-1] >= height - 6:
        return False  # the last clock scrolled out of view, or none above the reply
    clock = clocks[-1]

    def live_form(row):
        return (_live_row(row) or bool(WORKING.search(row)) or bool(ACTIVITY.match(row))
                or bool(LIVE_TAIL.search(row)))

    if any(TERMINAL_ROW.match(row) or QUEUE_HINT.strip() in row or 'Messages to be submitted' in row
           or any(header in row for header in CODEX_PREVIEW) or row.lstrip().startswith(CODEX_ITEM) for row in raw):
        return False
    if any(MARKER in row or live_form(row) or ACTIVITY_ELAPSED.search(row) or _ELAPSED.search(row)
           or COUNT_FRAGMENT.search(row) for row in rows[clock:]):
        return False
    return any(MARKER in row or live_form(row) for row in rows[:clock])


def history_rest(screen) -> bool:
    """framed_history on the screen's own matched frame width and row count: the refresh and readiness screen checks'
    reading (capabilities.history_rest_reader), which have no pane size of their own."""
    width = getattr(screen, 'frame_width', None)
    text = getattr(screen, 'text', None)
    if type(width) is not int or not isinstance(text, str):
        return False
    return framed_history(screen, width, len(text.removesuffix('\n').split('\n')))


# The framed rest is the systems seat's typing frame on this release (composer_frames.typing_frame): the guard reads
# the box row alone, the two rules, the status row and the footer being matched whole and never read.
TYPING_FRAME_VERSIONS = ('0.180.0',)


def typing_rows(rows: list[str]) -> list[int] | None:
    """The rows of the framed rest the typing guard reads, as the census's framed form measures them at 318 by 71: the
    box row ('› ' and the placeholder, padded) between two full-width rules, the status row in its pattern padded to
    the width, and the agents footer with its measured right field. Returns the box row alone: the status row's folder
    and label are free text, and the footer's right field names a warning, so neither is read. None where any of them
    is not drawn exactly so: the guard then reads the whole screen, as before."""
    width, height = FRAMED_GEOMETRY
    if len(rows) != height:
        return None
    p = height - 4
    status = rows[p + 2].rstrip(' ')
    if (rows[p - 1] != '─' * width or rows[p] != ('› ' + PLACEHOLDER).ljust(width) or rows[p + 1] != '─' * width
            or not _STATUS.fullmatch(status) or _crew_cells(rows[p + 2]) != width
            or not len(FRAMED_STATUS_SHORTEST) <= (_crew_cells(status) or 0) <= width
            or rows[-1][:-24] != UNFRAMED_FOOTER.ljust(width - 25) or not PLAIN_180_RIGHT.fullmatch(rows[-1][-24:])):
        return None
    return [p]


def typing_scan_from(rows: list[str]) -> int:
    """Where the typing guard's dialog scan starts on the framed typing frame: the last completion clock in view above
    the reply. The rows above it are finished turns, whose prose may quote a key hint; a Codex dialog or choice list
    replaces the composer at the bottom instead. 0 (the whole screen) where the frame or the clock is not there."""
    if typing_rows(rows) is None:
        return 0
    clocks = [i for i, row in enumerate(rows) if _CLOCK.fullmatch(row.rstrip(' '))]
    return clocks[-1] if clocks and clocks[-1] < len(rows) - 6 else 0


def empty_framed(screen, width, height):
    """The framed ended form alone, at the one measured geometry. The screen's own reader must have matched the frame
    at the pane's width, with an empty box and the measured display; rows 67 to 71 stand exactly as measured; above
    them the last completion clock is in view and only the last reply follows it. The whole-screen checks of the plain
    form stand, the two rules excepted at their own rows, with two exceptions, both because the rows above the last
    clock are finished turns whose prose can say anything: a count or terminal word is read only from the last clock
    through the upper rule, where a live note or a background count would stand, the rows below being the box, status
    and footer, each checked by its own measured form; and a live sign (an interrupt marker or an elapsed time) is read
    only from the last clock down. Where the screen reader left the activity unknown only through such old markers
    (framed_history) the form stands on that proof. A queue hint or preview and a second status, footer or rule are
    still read on every row. A reply row where a count could stand proves nothing of tools: the record, process and
    final evidence still decide."""
    from .codex import FramedScreen
    if ((width, height) != FRAMED_GEOMETRY or type(screen) is not FramedScreen or screen.frame_width != width
            or screen.shown_model != FRAMED_MODEL or screen.shows != FRAMED_SHOWS
            or screen.box != '' or screen.working is not False and not framed_history(screen, width, height)
            or screen.unknown is not None
            or screen.interruption is not None or screen.starting or screen.fresh is not None
            or screen.queued or screen.echoes or screen.quota):
        return False
    raw = screen.text.removesuffix('\n').split('\n')
    p = height - 4
    prompt = '› ' + PLACEHOLDER
    rule = '─' * width
    if (len(raw) != height or raw[p-1] != rule or raw[p] != prompt.ljust(width) or raw[p+1] != rule
            or raw[-1][:-24] != UNFRAMED_FOOTER.ljust(width - 25)
            or not PLAIN_180_RIGHT.fullmatch(raw[-1][-24:])):
        return False
    rows = [line.rstrip(' ') for line in raw]
    clocks = [i for i, row in enumerate(rows) if _CLOCK.fullmatch(row)]
    if not clocks or clocks[-1] >= p - 2:
        return False  # the last clock scrolled out of view, or none above the reply
    clock = clocks[-1]
    unruled = rows[:p-1] + [''] + rows[p:p+1] + [''] + rows[p+2:]  # the two rules, at their measured rows alone
    if (rows.count(prompt) != 1 or not _STATUS.fullmatch(rows[-2])
            or any((cells := _crew_cells(line)) is None or cells > width for line in raw[min(clock, p-16):])
            or _crew_cells(raw[-2]) != width
            or not len(FRAMED_STATUS_SHORTEST) <= _crew_cells(rows[-2]) <= width
            or _crew_cells(raw[-1]) != width - 1
            or any('tab to queue message' in row or 'Messages to be submitted' in row for row in rows)
            or any(_ELAPSED.search(row) for row in rows[clock:])
            or _crew_activity(unruled, p, (), empty=True, words=range(clock, p),
                               live_rows=range(clock, len(unruled)))
            is not False):
        return False
    return _reply_tail(rows, raw, clock, p - 2, width)


class _Refused(Exception):
    """Only the fixed word crosses the adapter boundary."""


@contextmanager
def _stage(word):
    """A failed requirement and an unreadable value at that step give the same word."""
    try:
        yield
    except (OSError, ValueError, TypeError, IndexError, AttributeError, StopIteration, ShipError, TmuxError):
        raise _Refused(word) from None


def _require(condition, word):
    if not condition:
        raise _Refused(word)


def _identity(pid):
    # comm can itself contain a ')' or a newline. Read no command line or environment.
    data = (_PROC / str(pid) / 'stat').read_bytes()
    fields = data.rsplit(b') ', 1)[1].split()
    _require(data.startswith(f'{pid} ('.encode()) and fields[1].isdigit() and fields[19].isdigit(), 'sample-pid')
    return int(fields[1]), int(fields[19]), fields[0]


def _children(pid):
    """Every task, including non-leader threads. A vanished task invalidates this sample."""
    tasks = _PROC / str(pid) / 'task'
    tids = frozenset(os.listdir(tasks))
    _require(str(pid) in tids and all(t.isdecimal() for t in tids), 'children')
    result = {}
    for tid in tids:
        for child in (tasks / tid / 'children').read_bytes().split():
            _require(child.isdigit() and int(child) > 0 and int(child) not in result, 'children')
            result[int(child)] = tid
    _require(frozenset(os.listdir(tasks)) == tids, 'children')
    return tids, result


def _image(pid, path, word):
    folder = _PROC / str(pid)
    exe = folder / 'exe'
    info = exe.stat()
    _require(folder.stat().st_uid == os.getuid() and exe.readlink() == path
             and os.path.samestat(info, path.lstat()), word)
    return info.st_dev, info.st_ino


def _clock():
    early = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    wall = time.time_ns()
    late = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    _require(early <= late, 'bracket')
    return early, wall - late, wall - early


def _sample(launch, program, input_at):
    """Only the native program and one direct, fixed, childless companion.

    Cross-check children against independent parent edges. Linux can omit a sibling
    from task/children during reaping. Only a vanished stat in the independent
    scan can be skipped. Both members and both full task listings must still agree.
    """
    with _stage('bracket'):
        boundary, low, high = _clock()
    with _stage('sample-pid'):
        pid = launch.pid
        _require(type(pid) is int and pid > 0, 'sample-pid')
        parent, start, status = _identity(pid)
        _require(status in (b'R', b'S') and str(start) == launch.start and start > 0, 'sample-pid')
    with _stage('children'):
        first = _children(pid)
        _require(len(first[1]) == 1, 'children')
        host = next(iter(first[1]))
    with _stage('sample-pid'):
        owner, born, status = _identity(host)
        _require(owner == pid and born > start and status in (b'R', b'S'), 'sample-pid')
    # stat starttime is in whole boot ticks. Its entire tick must follow a
    # recorded input on this launch and precede the sample (including on reuse).
    with _stage('host-birth'):
        hz = os.sysconf('SC_CLK_TCK')
        _require(hz > 0 and born * _NS // hz + low > input_at and (born + 1) * _NS < boundary * hz, 'host-birth')
    with _stage('pin'):
        image = _image(pid, program, 'pin')
    with _stage('host-image'):
        images = image, _image(host, program.with_name('codex-code-mode-host'), 'host-image')
    with _stage('children'):
        leaf = _children(host)
        _require(not leaf[1], 'children')
    _require(images[0] != images[1], 'host-image')
    with _stage('edges'):
        edges = {}
        seen = set()
        for name in os.listdir(_PROC):
            if name.isdecimal():
                other = int(name)
                try:
                    ppid, tick, _ = _identity(other)
                except (FileNotFoundError, ProcessLookupError):
                    # ENOENT or ESRCH between listdir and stat. A missing member
                    # fails the seen/edges checks, and task reads never skip losses.
                    continue
                if other in (pid, host):
                    seen.add(other)
                if ppid in (pid, host):
                    edges[other] = ppid, tick
        _require(seen == {pid, host} and edges == {host: (pid, born)}, 'edges')
    with _stage('children'):
        _require(_children(pid) == first and _children(host) == leaf, 'children')
    with _stage('sample-pid'):
        for member, expected in ((pid, (parent, start)), (host, (pid, born))):
            ppid, tick, status = _identity(member)
            _require((ppid, tick) == expected and status in (b'R', b'S'), 'sample-pid')
    return (parent, start, first, host, born, leaf, images), (low, high)


def _input(state, launch):
    """Only turn closure comes from the record. A persistent helper can predate the latest turn."""
    from ..idle import check
    turns = state.completed_turns
    _require(turns and turns[-1].successful is True and turns[-1].failure is None and state.failure is None
             and turns[-1].started >= launch.when and state.open_tool is None and state.active_tools == ()
             and not state.ended_at_limit and state.pending_tools in (None, ())
             and check(replace(state, pending_tools=(), completed_turns=turns[-1:])) is None, 'record')
    # task_started follows submission. Only count a timed turn with a recorded input.
    with _stage('input'):
        first = next(turn for turn in turns if turn.timed and turn.input and turn.started is not None
                     and turn.started >= launch.when)
        submitted = state.last_input_at if first is turns[-1] else first.started
        return (submitted - datetime(1970, 1, 1, tzinfo=timezone.utc)) // datetime.resolution * 1000


def read(door, screen, witness):
    """Return the proved (launch, state) or the first failed check's fixed word."""
    try:
        with _stage('launch'):
            seat, pane = door.seat, door.captured_pane
            _require(seat.spec.role != 'hand', 'launch')
        with _stage('size'):
            width, height = pane.width, pane.height
            _require((width, height) in CREW_180_GEOMETRIES, 'size')
        with _stage('frame'):
            _require(empty(screen, width, height) or empty_framed(screen, width, height), 'frame')
        with _stage('launch'):
            launch = seat.launched()
        with _stage('pin'):
            pin = door.harness.program_pin
        with _stage('launch'):
            _require(launch.harness == 'codex' and launch.version == BACKGROUND_180_VERSION
                     and (launch.pane, launch.pid, launch.at, launch.version) == witness[0], 'launch')
            _require(screen.text == door.captured_text, 'frame')
            _require((pane.id, pane.pid) == (launch.pane, launch.pid) and launch.start
                     and pane.dead is False and pane.in_mode is False and door.past_start_bound(), 'launch')
        with _stage('frame'):
            _require(not door.pane_obstruction() and not unread_screen.sign('codex', screen.text), 'frame')
        with _stage('pin'):
            _require(pin.path.is_absolute() and pin.path == pin.bundle / 'bin/codex'
                     and sandbox.program_argv(launch.argv)[:1] == (str(pin.path),), 'pin')
        with _stage('record'):
            state = door.harness.state(Path(witness[1]))
            submitted = _input(state, launch)
        with _stage('witness'):
            _require(door.closed_witness() == witness and door._fresh_pane() == pane, 'witness')
        with _stage('sample-pid'):
            before, (low, high) = _sample(launch, pin.path, submitted)
        with _stage('recapture'):
            _require(door._capture(seat.read_pane) == (pane, door.captured_text), 'recapture')
        with _stage('sample-pid'):
            after, (later_low, later_high) = _sample(launch, pin.path, submitted)
        with _stage('bracket'):
            _require(before == after and max(low, later_low) <= min(high, later_high), 'bracket')
        with _stage('witness'):
            _require(seat.launched() == launch and door._fresh_pane() == pane
                     and door.closed_witness() == witness, 'witness')
        return launch, state
    except _Refused as error:
        return error.args[0]
