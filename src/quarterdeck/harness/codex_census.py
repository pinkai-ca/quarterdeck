"""One plain crew rest on a pinned Linux launch. No process evidence survives the Door reading."""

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


def _require(condition):
    if not condition:
        raise ValueError('incomplete crew census')


def _identity(pid):
    # comm can itself contain a ')' or a newline. Read no command line or environment.
    data = (_PROC / str(pid) / 'stat').read_bytes()
    fields = data.rsplit(b') ', 1)[1].split()
    _require(data.startswith(f'{pid} ('.encode()) and fields[1].isdigit() and fields[19].isdigit())
    return int(fields[1]), int(fields[19]), fields[0]


def _children(pid):
    """Every task, including non-leader threads. A vanished task invalidates this sample."""
    tasks = _PROC / str(pid) / 'task'
    tids = frozenset(os.listdir(tasks))
    _require(str(pid) in tids and all(t.isdecimal() for t in tids))
    result = {}
    for tid in tids:
        for child in (tasks / tid / 'children').read_bytes().split():
            _require(child.isdigit() and int(child) > 0 and int(child) not in result)
            result[int(child)] = tid
    _require(frozenset(os.listdir(tasks)) == tids)
    return tids, result


def _image(pid, path):
    folder = _PROC / str(pid)
    exe = folder / 'exe'
    info = exe.stat()
    _require(folder.stat().st_uid == os.getuid() and exe.readlink() == path
             and os.path.samestat(info, path.lstat()))
    return info.st_dev, info.st_ino


def _clock():
    early = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    wall = time.time_ns()
    late = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    _require(early <= late)
    return early, wall - late, wall - early


def _sample(launch, program, input_at):
    """Only the native program and one direct, fixed, childless companion.

    Cross-check children against independent parent edges. Linux can omit a sibling
    from task/children during reaping. Only a vanished stat in the independent
    scan can be skipped. Both members and both full task listings must still agree.
    """
    boundary, low, high = _clock()
    pid = launch.pid
    _require(type(pid) is int and pid > 0)
    parent, start, status = _identity(pid)
    _require(status in (b'R', b'S') and str(start) == launch.start and start > 0)
    first = _children(pid)
    _require(len(first[1]) == 1)
    host = next(iter(first[1]))
    owner, born, status = _identity(host)
    _require(owner == pid and born > start and status in (b'R', b'S'))
    # stat starttime is in whole boot ticks. Its entire tick must follow a
    # recorded input on this launch and precede the sample (including on reuse).
    hz = os.sysconf('SC_CLK_TCK')
    _require(hz > 0 and born * _NS // hz + low > input_at and (born + 1) * _NS < boundary * hz)
    images = _image(pid, program), _image(host, program.with_name('codex-code-mode-host'))
    leaf = _children(host)
    _require(not leaf[1] and images[0] != images[1])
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
    _require(seen == {pid, host} and edges == {host: (pid, born)}
             and _children(pid) == first and _children(host) == leaf)
    for member, expected in ((pid, (parent, start)), (host, (pid, born))):
        ppid, tick, status = _identity(member)
        _require((ppid, tick) == expected and status in (b'R', b'S'))
    return (parent, start, first, host, born, leaf, images), (low, high)


def _input(state, launch):
    """Only turn closure comes from the record. A persistent helper can predate the latest turn."""
    from ..idle import check
    turns = state.completed_turns
    _require(turns and turns[-1].successful is True and turns[-1].failure is None and state.failure is None
             and turns[-1].started >= launch.when and state.open_tool is None and state.active_tools == ()
             and not state.ended_at_limit and state.pending_tools in (None, ())
             and check(replace(state, pending_tools=(), completed_turns=turns[-1:])) is None)
    # task_started follows submission. Only count a timed turn with a recorded input.
    first = next(turn for turn in turns if turn.timed and turn.input and turn.started is not None
                 and turn.started >= launch.when)
    submitted = state.last_input_at if first is turns[-1] else first.started
    return (submitted - datetime(1970, 1, 1, tzinfo=timezone.utc)) // datetime.resolution * 1000


def read(door, screen, witness):
    """Use the first frame only to select a candidate. Bracket an identical fresh capture."""
    try:
        seat, pane = door.seat, door.captured_pane
        if seat.spec.role == 'hand' or not empty(screen, pane.width, pane.height):
            return None
        launch = seat.launched()
        pin = door.harness.program_pin
        _require(launch.harness == 'codex' and launch.version == BACKGROUND_180_VERSION
                 and (launch.pane, launch.pid, launch.at, launch.version) == witness[0]
                 and screen.text == door.captured_text
                 and (pane.id, pane.pid) == (launch.pane, launch.pid) and launch.start
                 and pane.dead is False and pane.in_mode is False and door.past_start_bound()
                 and not door.pane_obstruction() and not unread_screen.sign('codex', screen.text)
                 and pin.path.is_absolute() and pin.path == pin.bundle / 'bin/codex'
                 and sandbox.program_argv(launch.argv)[:1] == (str(pin.path),))
        state = door.harness.state(Path(witness[1]))
        submitted = _input(state, launch)
        _require(door.closed_witness() == witness and door._fresh_pane() == pane)
        before, (low, high) = _sample(launch, pin.path, submitted)
        _require(door._capture(seat.read_pane) == (pane, door.captured_text))
        after, (later_low, later_high) = _sample(launch, pin.path, submitted)
        _require(before == after and max(low, later_low) <= min(high, later_high)
                 and seat.launched() == launch and door._fresh_pane() == pane
                 and door.closed_witness() == witness)
        return launch, state
    except (OSError, ValueError, TypeError, IndexError, AttributeError, StopIteration, ShipError, TmuxError):
        return None
