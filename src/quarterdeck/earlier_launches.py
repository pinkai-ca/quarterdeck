"""Under the automatic counted decision alone: the proof that lets a seat's earlier launches' own unfinished
background work be set aside.

A seat restarted with its conversation kept carries, in its record, tools of earlier launches that the record never
proves ended: background shells, watch calls, agents. Once its counted handoff stands, the seat's own unfinished
background work may be lost, ended or not. The record's reader decides which of those tools are positively the seat's
own (the adapter's counted projection, which reads the windows through the Proof it is given and imports nothing
of this module); this module proves the rest, and claims nothing ended:

1. Order. The seat's trusted launch history (record-launches.jsonl), read whole and in form, is strictly increasing in
   time, holds the current launch as its latest and joined to this very record (named by its whole path), and every
   earlier launch of the same record gives a window, from its start to the next launch's start.
2. The launch before. Where there is one, qd's own teardown record (launch_teardown, ended-launch.json) names it in
   the format whose teardown checked every observed process (launch_teardown.STRENGTHENED), and the program it records,
   by pid and process start, no longer runs. That launch's window is the one an unresolved shell exit may be mapped to.
   Where no such teardown names it, a machine restart may prove it ended instead (ended_by_boot), for a launch before
   the current one on this same record: it began strictly more than BOOT_MARGIN before the current boot's start (the
   kernel's btime), by its own journal time; the current launch began strictly after that boot; and the current
   launch's own pre-gate prefix of this record (harness.handoff_prefix: saved on its route, or referenced beside its
   program evidence, after the earlier writer's exit and before the gate) is remeasured now, unchanged, under its
   unique join, saved launch and route, and every row after that prefix dates itself at or after the current launch's
   start (handoff_prefix.restart_cut). No process of an earlier boot survives it, and every row that launch wrote
   lies inside that prefix; no row after the cut can be placed inside any earlier window by its time, since every
   such window ends at or before the current launch's start, and its window for an unresolved exit ends at the boot.
   A missing, unmatched or unproved prefix, a row after it dated earlier or not readable, an unreadable boot time, or
   a start inside the margin holds.
3. One live watch. A census of every process of this user, whatever its scope, taken twice and read the same:
   - every process's arguments are read whole (target): a qd inbox watch, by its interpreter, its entry (an
     absolute .../qd or -m quarterdeck), qd's global options (--ship FOLDER, --json) and its own (a seat, --wait, --all,
     --json); a qd or Python process whose arguments cannot be read whole, run past their bound, or take a form not
     classified here holds, and so does a live process of this user whose arguments read empty, as they do inside an
     exec: zero bytes cannot show it is no watch, so the census holds wherever it stands. Any other Python process is
     no watch only where none of its words names qd (a relative script path, a link, a wrapper's argument), names the
     package (save the module of -m where it is on the exact list of the package's known non-watch modules, such as
     the persistent accounting worker) or is an inbox word: an interpreter flag not on the list before any of those,
     an unlisted package module, or an inbox word outside its classified place holds;
   - every watch carries both seat keys (keys), and its actual target (its --ship and seat, where given) agrees with
     them; its ancestry reaches its own seat's current launched program, as that ship's trusted launch record names it
     by pid and start, and that program's own environment is readable and carries the same two labels; a watch with
     no label, the ship's label alone, a partial or unreadable one holds;
   - each process is read between two readings of its ids and of the program it runs (by device and inode): an exec
     keeps the ids, so a changed program voids the census, and a process whose program will not show, or whose
     environment reads empty, as one does inside an exec, has its labels unreadable;
   - this seat's current program carries both of its labels and is found by pid and start, and the one watch labelled
     as this seat is exactly the registered one, found by pid and start, inside that program's tree;
   - a process with a partial label (QD_SEAT without QD_SHIP, or either out of form) holds wherever it is; the ship's
     label alone is its own service and tmux session (servicectl, Seat._open_window) and holds only as a watch; an
     environment that cannot be read is allowed only for a process that runs no watch and stands outside this seat's
     program tree (an agent that will not show it, a person's program).

What this cannot see, and the counted rule accepts losing: a descendant that cleared or replaced its own environment is
invisible to the label census, and a job moved out of the ship's tree (started through systemd-run, say) is not seen;
neither is claimed ended. Each pane of the ship's tmux server runs in a scope of its own, so no scope names an ended
pane as this ship's: the census reads no scope. Anything unreadable, out of form or changed holds. Nothing is removed
from any reading: a caller sets work aside for its own counted decision alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

from . import inventory_processes, launch_teardown, trusted_files

HISTORY_BOUND = launch_teardown.JOURNAL_BOUND
ANCESTRY = 64  # hops from a process up to its launched program: far deeper than any shell, wrapper or tool chain
KEYS = (b'QD_SHIP=', b'QD_SEAT=')
NONE, SHIP_ONLY, PARTIAL, UNREADABLE = 'none', 'ship only', 'partial', 'unreadable'
ARGUMENTS_BOUND = 4 * inventory_processes.MAX_ARGV  # a whole command line, read at once; more holds
INTERPRETER_FLAGS = frozenset({b'-I', b'-E', b'-s', b'-S', b'-u', b'-B', b'-P', b'-O', b'-OO'})
INBOX_FLAGS = frozenset({b'--wait', b'--all', b'--json'})
# The package's own modules that the package starts with -m and that run no watch: the persistent accounting worker
# (accounting_slices), the status reader (status_worker), the allowance reading (usage_poll), the jail's environment
# and relay launchers (sandbox), the key launcher (key_launch) and the test adapter's own program
# (see its launch method, line 73). Exact: any other package module holds.
KNOWN_MODULES = frozenset({b'quarterdeck.accounting_slices', b'quarterdeck.status_worker',
                           b'quarterdeck.harness.allowance', b'quarterdeck.jail_environment',
                           b'quarterdeck.endpoint_relay', b'quarterdeck.key_launch', b'quarterdeck.fakeharness'})
BOOT_MARGIN = timedelta(seconds=60)  # against a clock step: a launch this close before the boot proves nothing by it
STAT_BOUND = 1 << 20


@dataclass(frozen=True)
class Proof:
    """What proved() proved: WINDOWS, each earlier launch of this record as (its start, the next launch's start), in
    order; ENDED, the window of the launch the teardown record names in its strengthened format, where that launch
    joined this record, or, where no teardown names it, the window a machine restart proves (ended_by_boot: its start
    to the boot's start); else None."""
    windows: tuple
    ended: tuple | None

    def window(self, at) -> tuple | None:
        """The one earlier window that holds the time AT (window)."""
        return window(at, self.windows)

    def calls_set_aside(self, inventory) -> frozenset:
        """The watch calls of INVENTORY set aside as rivals (calls_set_aside)."""
        return calls_set_aside(inventory, self)


def _history(trusted: Path) -> list[tuple[datetime, str]] | None:
    """Every launch of the seat's trusted launch history, (time, record), in its order; None wherever any line is
    out of form or the times are not strictly increasing."""
    try:
        with open(trusted / trusted_files.LAUNCHES, 'rb') as stream:
            raw = stream.read(HISTORY_BOUND + 1)
        if len(raw) > HISTORY_BOUND:
            return None
        found = []
        for line in raw.decode('utf-8').splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            at = datetime.fromisoformat(entry['at'])
            if at.utcoffset() is None or not isinstance(entry.get('record'), str) or not entry['record']:
                return None
            if found and not found[-1][0] < at:
                return None  # two launches at one time, or out of order: the order is not proved
            found.append((at, entry['record']))
        return found
    except (OSError, ValueError, TypeError, KeyError, UnicodeDecodeError, AttributeError):
        return None


def keys(stream):
    """The two seat keys of one environment, projected while it is read: (folder, name) where both are present and in
    form; NONE where neither is; (folder, SHIP_ONLY) where QD_SHIP alone is, as the ship's own service and its tmux
    session carry it (servicectl, Seat._open_window); PARTIAL where QD_SEAT alone is, or either appears twice or out
    of form; UNREADABLE where the environment is over its bound, ends inside an entry, or is empty: a process caught
    inside an exec shows zero bytes while its new image is set up, so an empty environment proves no absence of keys.
    No other entry's value is kept."""
    found, pending, keep, size = {}, b'', None, 0
    while chunk := stream.read(8192):
        size += len(chunk)
        if size > inventory_processes.MAX_ENVIRONMENT:
            return UNREADABLE
        start = 0
        while True:
            end = chunk.find(b'\0', start)
            piece = chunk[start:] if end < 0 else chunk[start:end]
            if keep is not False:
                pending += piece
                if keep is None:
                    if any(pending.startswith(key) for key in KEYS):
                        keep = True
                    elif not any(key.startswith(pending) for key in KEYS):
                        keep, pending = False, b''  # another entry: nothing of it is kept
                if keep and len(pending) > inventory_processes.MAX_MARKER + len(KEYS[0]):
                    return PARTIAL
            if end < 0:
                break
            if keep:
                key = next(key for key in KEYS if pending.startswith(key))
                if key in found:
                    return PARTIAL
                found[key] = pending[len(key):]
            pending, keep = b'', None
            start = end + 1
    if pending or keep or size == 0:
        return UNREADABLE
    if not found:
        return NONE
    folder = inventory_processes.path_marker(os.fsdecode(found[KEYS[0]])) if KEYS[0] in found else None
    if KEYS[1] not in found:
        return (folder, SHIP_ONLY) if folder is not None else PARTIAL
    if len(found) != 2:
        return PARTIAL
    name = os.fsdecode(found[KEYS[1]])
    if folder is None or not inventory_processes.seat_name(name):
        return PARTIAL
    return folder, name


def target(arguments: bytes):
    """What one whole command line (ARGUMENTS, NUL-separated as the kernel gives it) runs: False where it is no qd inbox
    watch; (ship folder or None, seat or None) for a watch, its --ship and its seat as given; None where it cannot be
    told: a Python or qd command line cut short or past its bound, a qd one in a form not classified here, or any other
    Python command line that may be a watch (_other). The classified entries are an absolute .../qd and -m quarterdeck
    after the listed interpreter flags: inbox there is a watch, another verb none, unless an inbox word follows it.

    A command line that does not end in NUL was cut short or rewritten in place: a program that names itself so (a
    title) is no watch unless its first word is a Python interpreter, which then holds. Empty arguments are no watch
    here; _read, which knows the process still stands and is this user's, reads them as unknown instead."""
    if not arguments:
        return False  # empty arguments: _read alone decides what they mean for a live process
    over = len(arguments) > ARGUMENTS_BOUND
    whole = not over and arguments.endswith(b'\0')
    words = arguments[:ARGUMENTS_BOUND].split(b'\0')
    if whole:
        words.pop()
    first = words[0] if whole else words[0].split(b' ', 1)[0]
    if not inventory_processes.PYTHON.fullmatch(Path(os.fsdecode(first)).name):
        return False
    if not whole:
        return None
    index = 1
    while index < len(words) and words[index] in INTERPRETER_FLAGS:
        index += 1
    if words[index:index + 2] == [b'-m', b'quarterdeck']:
        index += 2
    elif index < len(words) and Path(os.fsdecode(words[index])).is_absolute() and Path(os.fsdecode(words[index])).name == 'qd':
        index += 1
    else:
        return _other(words, index)
    folder = None
    while index < len(words) and words[index].startswith(b'-'):
        word = words[index]
        if word == b'--json':
            index += 1
        elif word == b'--ship' or word.startswith(b'--ship='):
            value = word[len(b'--ship='):] if word != b'--ship' else (words[index + 1] if index + 1 < len(words) else None)
            folder = inventory_processes.path_marker(os.fsdecode(value)) if value else None
            if folder is None:
                return None  # a ship by name, or none: its target cannot be told from the command line
            index += 1 if word != b'--ship' else 2
        else:
            return None  # a global option this reading does not classify
    if index >= len(words) or words[index] != b'inbox':
        return None if b'inbox' in words[index:] else False  # another verb, or none; an inbox word past it holds
    seat = None
    for word in words[index + 1:]:
        if word in INBOX_FLAGS:
            continue
        name = os.fsdecode(word)
        if seat is None and word != b'inbox' and not word.startswith(b'-') and inventory_processes.seat_name(name):
            seat = name
            continue
        return None  # a second seat, a second inbox word or an option this reading does not classify
    return folder, seat


def _other(words, index):
    """A whole Python command line whose words from INDEX on are neither an absolute qd entry nor -m quarterdeck
    after the listed interpreter flags: False where it is proved no qd at all, None where it may be a watch. A word
    that names qd (a script path, relative, through a link or passed to a wrapper), names the package (a module, or
    -m joined to one) or is an inbox word holds; so does everything after a flag not on the list, where one of those
    follows it. The one word passed over is the module of -m itself, where it is on the exact list of the package's
    known non-watch modules."""
    rest = words[index:]
    if rest[:1] == [b'-m'] and rest[1:2] and rest[1] in KNOWN_MODULES:
        rest = rest[2:]  # a known non-watch module of the package: its other words are still read
    for word in rest:
        module = word[2:] if word.startswith(b'-m') else word
        if (word == b'inbox' or Path(os.fsdecode(word)).name == 'qd'
                or module == b'quarterdeck' or module.startswith(b'quarterdeck.')):
            return None
    return False  # no qd entry, no package module and no inbox word: proved no watch


def _arguments(directory: Path):
    """The process's whole command line, bounded; raises FileNotFoundError where it is gone."""
    with (directory / 'cmdline').open('rb') as stream:
        return stream.read(ARGUMENTS_BOUND + 1)


def _executable(directory: Path) -> tuple[int, int] | None:
    """The program the process runs, by the device and inode /proc/<pid>/exe resolves to; None where it will not show
    (a process that is not dumpable). Raises FileNotFoundError where the process is gone."""
    try:
        found = os.stat(directory / 'exe')
    except FileNotFoundError:
        if not directory.exists():
            raise
        return None
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _read(directory: Path, uid: int):
    """One live process of this user, all four of its ids this user's: (pid, start, parent, seat keys, watch target),
    its keys UNREADABLE or PARTIAL and its target None where they cannot be read or told; None where it is another
    user's (a setuid helper among them), has exited or is gone. Raises ValueError where its identity changes while it
    is read: its ids, or the program it runs, read before and after both reads, since an exec keeps the ids and changes
    only the program. Where that program will not show, an exec between the reads cannot be excluded, so its keys
    are UNREADABLE."""
    before = inventory_processes._identity(directory, uid)
    if before is None:
        return None  # another user's, a process whose ids are not all this user's, an exited one, or gone
    try:
        program = _executable(directory)
    except FileNotFoundError:
        return None
    try:
        with (directory / 'environ').open('rb') as stream:
            seat = keys(stream)
    except FileNotFoundError:
        return None
    except OSError:
        seat = UNREADABLE  # a process that will not show its environment (one not dumpable, as an agent keeps itself)
    try:
        arguments = _arguments(directory)
        # A process of this user that has not exited (its ids were read above, and again below) showing no arguments
        # is inside an exec, or hid them: zero bytes cannot show it runs no watch, so its target is unknown.
        watch = target(arguments) if arguments else None
    except FileNotFoundError:
        return None
    except OSError:
        watch = None
    try:
        program_after = _executable(directory)
    except FileNotFoundError:
        return None
    after = inventory_processes._identity(directory, uid)
    if after is None and not directory.exists():
        return None
    if after != before or program_after != program:
        raise ValueError('a process of this user changed while it was read')
    if program is None:
        seat = UNREADABLE  # its program will not show: an exec between the two reads cannot be excluded
    return int(directory.name), str(before[0]), before[1], seat, watch


def _table():
    proc, uid = inventory_processes.PROC, os.getuid()
    table = {}
    for directory in proc.iterdir():
        if directory.name.isascii() and directory.name.isdecimal():
            item = _read(directory, uid)
            if item is not None:
                table[item[0]] = item
    return table


def _chain(table, item, roots) -> tuple | None:
    """ITEM's ancestry, followed whole through TABLE up to one of ROOTS (pid, start): each hop's (pid, start), or None
    where it reaches none of them."""
    hop, chain = item, []
    for _ in range(ANCESTRY):
        chain.append((hop[0], hop[1]))
        if (hop[0], hop[1]) in roots:
            return tuple(chain)
        if chain.count(chain[-1]) > 1 or hop[2] not in table:
            return None
        hop = table[hop[2]]
    return None


def _root(runtime: Path, name: str) -> tuple[int, str] | None:
    """The seat NAME's current launched program of the ship at RUNTIME, by pid and start, from its trusted launch
    record; None where it is missing or out of form."""
    try:
        data = json.loads(trusted_files.path(runtime, name, trusted_files.LAUNCH).read_text())
        if type(data.get('pid')) is int and data['pid'] > 0 and isinstance(data.get('start'), str) and data['start'].isdigit():
            return data['pid'], data['start']
    except (OSError, ValueError, UnicodeError, AttributeError):
        pass
    return None


def census(runtime: Path, name: str, root: tuple[int, str], registered: tuple[int, str] | None):
    """One reading for the seat NAME of the ship at RUNTIME: every live qd inbox watch of this user, each
    (pid, start, ship folder, seat, ancestry), where each is proved as the module says, this seat's program is ROOT and
    its one watch is exactly REGISTERED (pid, start), or it has none where REGISTERED is None; None where any part is
    not proved."""
    try:
        table = _table()
    except (OSError, ValueError):
        return None
    label = (runtime.parent, name)
    program = table.get(root[0])
    if _root(runtime, name) != root or program is None or program[1] != root[1] or program[3] != label:
        return None  # the current program, found by pid and start and carrying both of this seat's labels
    own = {root}
    watches = set()
    for item in table.values():
        if item[4] is None or item[3] == PARTIAL:
            return None  # a command line that cannot be told, or a partial seat label, anywhere
        if item[4] is False:
            if item[3] == UNREADABLE and _chain(table, item, own) is not None:
                return None  # inside this seat's program tree, an environment that will not show cannot be excluded
            continue
        if not isinstance(item[3], tuple) or item[3][1] == SHIP_ONLY:
            return None  # a watch whose seat cannot be told: no label, the ship's alone or unreadable
        folder, seat = item[3]
        given_folder, given_seat = item[4]
        if given_folder not in (None, folder) or given_seat not in (None, seat):
            return None  # a watch whose actual target is not the seat its labels name
        its_root = root if (folder, seat) == label else _root(folder / 'runtime', seat)
        program_of = table.get(its_root[0]) if its_root is not None else None
        if program_of is None or program_of[1] != its_root[1] or program_of[3] != (folder, seat):
            return None  # its own seat's program, found by pid and start, readable and carrying the same two labels
        chain = _chain(table, item, {its_root})
        if chain is None:
            return None  # a watch outside its own seat's current program tree: an orphan, or of unknown origin
        watches.add((item[0], item[1], folder, seat, chain))
    mine = {(pid, start) for pid, start, folder, seat, _ in watches if (folder, seat) == label}
    if mine != ({registered} if registered else set()):
        return None  # this seat's one live watch is exactly the registered one, or it has none
    return frozenset(watches)


def proved(seat, launched, registered: tuple[int, str] | None) -> Proof | None:
    """The Proof where the three parts above hold, possibly with no earlier window; None wherever any part is not
    proved. REGISTERED is the seat's registered watch (pid, start), or None."""
    from .seat import process_alive
    try:
        runtime, name = seat.ship.runtime, seat.name
        trusted = trusted_files.folder(runtime, name)
        at = datetime.fromisoformat(launched.at)
        if type(launched.pid) is not int or launched.pid <= 0 or not str(getattr(launched, 'start', '')).isdigit():
            return None
        root = (launched.pid, str(launched.start))
        record = str(seat.record())  # the trusted launch history names each launch's record by its whole path
        history = _history(trusted)
        if not history or history[-1] != (at, record):
            return None  # the current launch is the latest, joined to this very record
        ended = booted = None
        if len(history) > 1:
            try:
                with open(trusted / trusted_files.ENDED_LAUNCH, 'rb') as stream:
                    raw = stream.read(launch_teardown.BOUND + 1)
            except FileNotFoundError:
                raw = None  # no teardown record: only a machine restart can prove the launch before ended
            identity = (None if raw is None
                        else launch_teardown.ended_identity(raw, history[-2][0], launch_teardown.STRENGTHENED))
            if identity is not None and not process_alive(*identity):
                if history[-2][1] == record:
                    ended = (history[-2][0], at)
            elif identity is None and (booted := ended_by_boot(seat, launched, record, history)) is not None:
                ended = booted
            else:
                return None
        first = census(runtime, name, root, registered)
        if first is None or not process_alive(*root):
            return None
        if census(runtime, name, root, registered) != first or _history(trusted) != history:
            return None  # read again: the same watches and ancestries, the same order of launches
        if booted is not None and ended_by_boot(seat, launched, record, history) != booted:
            return None  # the boot and the prefix read again, the same
        windows = tuple((when, history[index + 1][0]) for index, (when, joined) in enumerate(history[:-1])
                        if joined == record)
        return Proof(windows, ended)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def boot_time() -> datetime | None:
    """The current boot's start, the kernel's own btime in /proc/stat, exactly once; None where it cannot be read."""
    try:
        with open('/proc/stat', 'rb') as stream:
            raw = stream.read(STAT_BOUND + 1)
        if len(raw) > STAT_BOUND:
            return None
        values = [line.split() for line in raw.decode('ascii').splitlines() if line.startswith('btime ')]
        if len(values) != 1 or len(values[0]) != 2 or not values[0][1].isdigit():
            return None
        return datetime.fromtimestamp(int(values[0][1]), timezone.utc)
    except (OSError, UnicodeDecodeError, ValueError, OverflowError):
        return None


def ended_by_boot(seat, launched, record: str, history) -> tuple | None:
    """The window of the launch before the current one, where a machine restart proves it ended (part 2 above): (its
    start, the current boot's start), else None. HISTORY is the seat's launch history, its current launch the latest
    on RECORD; LAUNCHED is that current launch. The current launch's prefix is its adapter's own proof
    (handoff_prefix.restart_cut: _old_rows' every check, remeasured now, and its tail dated from the current launch's
    journal start); a program whose adapter keeps no such prefix has none, and holds."""
    if len(history) < 2:
        return None
    (earlier, joined), (current, latest) = history[-2], history[-1]
    if joined != record or latest != record or current != datetime.fromisoformat(launched.at):
        return None  # the same record, and the launch before the current one only
    btime = boot_time()
    if btime is None or not earlier < btime - BOOT_MARGIN or not btime < current:
        return None
    from .harness import handoff_prefix
    try:
        rows = handoff_prefix.restart_cut(seat, launched, Path(record), current)
    except Exception:  # an unreadable or changing prefix, tail, journal or route proves nothing
        return None
    if not rows or boot_time() != btime:
        return None
    return earlier, btime


def window(at, windows) -> tuple | None:
    """The one window of WINDOWS that holds the time AT, or None where none does or AT is unknown."""
    if at is None:
        return None
    found = [pair for pair in windows if pair[0] <= at < pair[1]]
    return found[0] if len(found) == 1 else None


def calls_set_aside(inventory, proof) -> frozenset:
    """The watch calls of INVENTORY (BackgroundBash.watch_inventory) made, by a known call time, within exactly one of
    this record's earlier launches (PROOF's windows): no rival for the counted decision's binding
    (claude_background.watch_rival), the census having proved no second live watch of this seat."""
    if proof is None or not proof.windows or inventory is None:
        return frozenset()
    return frozenset(entry.call for entry in inventory
                     if entry.call is not None and window(entry.called_at, proof.windows) is not None)
