"""Claude's watch output evidence for attribution and passive status.

A background inbox command names its output file. Only an exact read of that file
with one recorded origin supplies a candidate envelope; the caller verifies the
whole envelope against immutable posts. Passive status reads only the task's
owned output artifact, after the adapter proves its measured absorption.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import shlex
from collections import defaultdict
from datetime import datetime

from . import record_file
from .claude_record import BACKGROUND_HEADER, WATCH_HEADER, inspect_entries
from .json_record import when
from .types import Input
from ..seat_command import watch_instruction

BACKGROUND = re.compile(r'^' + re.escape(BACKGROUND_HEADER) + r'\S+\. Output is being written to: (\S+)\. ')


def words(value):
    try:
        return shlex.split(value) if isinstance(value, str) else []
    except ValueError:
        return []


def text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(b, dict) and b.get('type') == 'text' for b in value):
        return '\n'.join(b.get('text', '') for b in value)
    return ''


def inputs(record):
    from .claude_background import ship_watch_commands
    # The watch by the bare 'qd' or by this ship's own absolute qd (the brief's), word for word; no other path.
    commands = ship_watch_commands(record)
    watches = {tuple(words(command)) for command in commands}
    footers = tuple('\n' + watch_instruction(command) for command in commands if command != 'qd inbox --wait')
    calls, called_at, ambiguous, results = {}, {}, set(), []
    for row in inspect_entries(record):
        if row.get('isSidechain'):
            continue
        message = row.get('message')
        if not isinstance(message, dict) or not isinstance(message.get('content'), list):
            continue
        for block in message['content']:
            if not isinstance(block, dict):
                continue
            key = block.get('id')
            if block.get('type') == 'tool_use' and message.get('role') == 'assistant' and isinstance(key, str):
                if key in calls and calls[key] != block:
                    ambiguous.add(key)
                calls[key] = block
                at = when(row.get('timestamp'))
                if at is not None:
                    called_at[key] = min(called_at[key], at) if key in called_at else at
            elif block.get('type') == 'tool_result' and message.get('role') == 'user' and not block.get('is_error'):
                results.append((block, when(row.get('timestamp'))))
    origins = defaultdict(dict)
    for block, at in results:
        key = block.get('tool_use_id')
        call = calls.get(key, {})
        data = call.get('input', {})
        if (key not in ambiguous and at is not None and key in called_at and called_at[key] <= at and call.get('name') == 'Bash' and isinstance(data, dict)
                and tuple(words(data.get('command'))) in watches):
            match = BACKGROUND.match(text(block.get('content')))
            if match:
                if at is not None:
                    prior = origins[match[1]].get(key)
                    origins[match[1]][key] = min(prior, at) if prior else at
    found = []
    for block, at in results:
        key = block.get('tool_use_id')
        call = calls.get(key, {})
        data = call.get('input', {})
        if key in ambiguous or at is None or key not in called_at or called_at[key] > at or not isinstance(data, dict):
            continue
        raw = text(block.get('content'))
        command = words(data.get('command'))
        direct = call.get('name') == 'Bash' and tuple(command) in watches
        path = command[1] if call.get('name') == 'Bash' and len(command) == 2 and command[0] == 'cat' else None
        numbered = call.get('name') == 'Read' and not (data.get('offset') or data.get('limit'))
        if numbered:
            path = data.get('file_path')
        sources = origins.get(path, {})
        if not direct and (len(sources) != 1 or next(iter(sources.values())) > at):
            continue
        if numbered:
            lines = raw.splitlines()
            rows = [re.fullmatch(r'\s*(\d+)[\t→](.*)', line) for line in lines]
            if not all(rows) or [int(row[1]) for row in rows] != list(range(1, len(rows)+1)):
                continue
            raw = '\n'.join(row[2] for row in rows)
        raw = raw.strip().removesuffix('\n[exited with code 0]').strip()
        for footer in footers:
            raw = raw.removesuffix(footer)
        if raw.startswith(WATCH_HEADER):
            found.append(Input(raw, at, 'watch'))
    return found


TASKS_TMP = Path('/tmp')
NATIVE_TAIL = b'[exited with code 0]\n'
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def artifact_matches(cwd, record, absorbed, proof):
    """Read just the path the launch, owned record, Bash result and notice agree on."""
    from .claude_background import native_task_id

    slug = str(cwd).replace('/', '-')
    if (str(cwd) != absorbed.cwd or not cwd.is_absolute() or record.parent.name != slug
            or not native_task_id(record.stem) or not native_task_id(absorbed.task)):
        return False
    uid = os.getuid()
    root = TASKS_TMP / f'claude-{uid}'
    parts = (slug, record.stem, 'tasks')
    path = root.joinpath(*parts, f'{absorbed.task}.output')
    if str(path) != absorbed.output:
        return False
    size = proof['size']
    raw = _read_artifact(root, parts, path, uid, size + len(NATIVE_TAIL))
    return (raw is not None and raw[size:] == NATIVE_TAIL
            and hashlib.sha256(raw[:size]).hexdigest() == proof['sha256'])


def _read_artifact(root, parts, path, uid, size):
    folder = os.open(root, DIRECTORY)
    try:
        info = os.fstat(folder)
        if info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
            return None
        for part in parts:
            child = os.open(part, DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder = child
            if os.fstat(folder).st_uid != uid:
                return None
        named = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
        if (named.st_uid != uid or not stat.S_ISREG(named.st_mode) or named.st_nlink != 1
                or named.st_size != size):
            return None
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
        descriptor = os.open(path.name, flags, dir_fd=folder)
        try:
            opened = os.fstat(descriptor)
            if _stamp(opened) != _stamp(named):
                return None
            raw = record_file.read_from(descriptor, opened, path, size)
            current = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
            if len(raw) == size and _stamp(opened) == _stamp(os.fstat(descriptor)) == _stamp(current):
                return raw
        finally:
            os.close(descriptor)
    finally:
        os.close(folder)
    return None


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mode, info.st_uid, info.st_nlink,
            info.st_mtime_ns, info.st_ctime_ns)



REGISTRATION_FIELDS = ('seat', 'generation', 'launch', 'watch', 'process_start',
                       'launch_at', 'launch_pid', 'launch_pane', 'launch_pool', 'launch_harness', 'previous')


def bindings_path(record):
    from .claude_background import native_task_id
    from .claude_children import launch_folder

    trusted = launch_folder(record)
    if trusted is not None and len(record.stem) <= 128 and native_task_id(record.stem):
        return trusted / 'watch-bindings' / record.stem
    return None


def _metadata(path, bound=4096):
    return record_file.read_bytes(path, bound)[0].decode('utf-8')


# The saved launch alone (seat.Launched.write: indented JSON with ASCII escapes) is read within the 1 MiB envelope that
# seat_migration reads it in. Its large parts are argv and the inline records_before list of prior record paths. Of
# argv only the first message carries text, one word of at most 131,071 bytes (MAX_ARG_STRLEN with its NUL, 4 KiB
# pages; carriage.refused), and an escape writes at most six bytes for each: 786,428 with its quotes. No launch
# measured passed 170,708 bytes whole, its inline list included; with both beside each other, 91,440 bytes remain for
# the other fields, paths and names. Every other read here keeps its own bound: the record pin, the retained history,
# the watch bindings and their markers.
LAUNCH_BOUND = 1 << 20


def _timestamp(value):
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError('untimed watch or launch evidence')
    return moment


def record_launch_times(record):
    """Every launch the ship's own journal joined to this record (its trusted launch history), oldest first, read twice
    and identical both times; None where that history is absent, unreadable or names no launch of it."""
    from .claude_children import launch_folder
    from .. import trusted_files

    folder = launch_folder(record)
    if folder is None:
        return None
    try:
        journal = _metadata(folder / trusted_files.LAUNCHES, 1 << 20)
        times = []
        for line in journal.splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get('record') == str(record):
                if entry.get('harness') != 'claude':
                    return None
                times.append(_timestamp(entry['at']))
        if times and _metadata(folder / trusted_files.LAUNCHES, 1 << 20) == journal:
            return tuple(sorted(times))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    return None


def joined_launches(record, binding=None, gate=None, *, entries=False):
    """Read the exact saved launch and its retained joins to this record, newest last. A GATE of BINDING lets the
    admitted release's launch count as its measured one. With ENTRIES, a third value: each join's journal line by its
    time, read in the same pass (every other caller keeps the two values)."""
    from .claude_background import CALL_VERSIONS, literal
    from .claude_children import launch_folder
    from .. import trusted_files

    folder = launch_folder(record)
    if folder is None:
        return None
    try:
        raw = _metadata(folder / trusted_files.LAUNCH, LAUNCH_BOUND)
        launch = json.loads(raw)
        versions = binding.versions(gate, CALL_VERSIONS) if binding is not None and gate is not None else CALL_VERSIONS
        if (launch['harness'] != 'claude' or not literal(launch['version'], versions)
                or launch['resume'] not in (None, record.stem)
                or type(launch['pid']) is not int or launch['pid'] <= 0
                or re.fullmatch(r'%[0-9]+', launch['pane']) is None
                or not isinstance(launch['pool'], str) or not launch['pool']
                or _metadata(folder / trusted_files.RECORD).strip() != str(record)):
            return None
        at = _timestamp(launch['at'])
        history, lines = {}, {}
        journal = _metadata(folder / trusted_files.LAUNCHES, 1 << 20)
        for line in journal.splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get('record') != str(record):
                continue
            stamp = _timestamp(entry['at'])
            if (stamp in history or entry['harness'] != 'claude'
                    or not isinstance(entry['pool'], str) or not entry['pool']):
                return None
            history[stamp] = entry['pool']
            lines[stamp] = entry
        if (history and max(history) == at and history[at] == launch['pool']
                and _metadata(folder / trusted_files.LAUNCHES, 1 << 20) == journal
                and _metadata(folder / trusted_files.LAUNCH, LAUNCH_BOUND) == raw
                and _metadata(folder / trusted_files.RECORD).strip() == str(record)):
            return (launch, sorted(history.items()), lines) if entries else (launch, sorted(history.items()))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    return None


BINDING_BOUND = 4096  # a saved binding's metadata bound: retained_binding reads no more of it


def binding_verdict(raw, marker):
    """A saved binding's bytes as retained_binding judges them, one rule for its reader and its writer:
    ('proved', reading) where they are a binding of the marker's own registration evidence, with the reading
    retained_binding returns; ('conflicting', None) where they are a well-formed binding of other evidence; and
    ('malformed', None) otherwise: empty, cut short, not UTF-8 or JSON, or a field missing or ill-formed. A marker
    without its registration fields raises KeyError: doubt, never a verdict."""
    from .claude_background import native_task_id

    expected = [marker[key] for key in REGISTRATION_FIELDS]
    try:
        data = json.loads(raw.decode('utf-8'))
        if not (type(data.get('format')) is int and data['format'] == 1
                and all(key in data for key in REGISTRATION_FIELDS)
                and native_task_id(data.get('call')) and native_task_id(data.get('task'))):
            return 'malformed', None
        reading = data['call'], data['task'], _timestamp(data['called_at']), _timestamp(data['acknowledged_at'])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return 'malformed', None
    if [data[key] for key in REGISTRATION_FIELDS] != expected:
        return 'conflicting', None
    return 'proved', reading


def binding_state(path, marker):
    """What stands at a binding's name, for its writer: ('absent', None); ('doubt', None) where it cannot be read
    whole within BINDING_BOUND as this user's own regular file with no other name (record_file, as retained_binding
    reads it), or any other read error; otherwise binding_verdict's verdict and the identity of the very file read
    (device, inode, size, modification and change times, from the fstat it was read through)."""
    try:
        raw, opened = record_file.read_bytes(path, BINDING_BOUND)
    except FileNotFoundError:
        return 'absent', None
    except OSError:
        return 'doubt', None
    return (binding_verdict(raw, marker)[0],
            (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns))


def binding_proves(text, marker):
    """New binding text, whole, would itself be retained: within BINDING_BOUND and proved by binding_verdict."""
    try:
        raw = text.encode('utf-8')
        return len(raw) <= BINDING_BOUND and binding_verdict(raw, marker)[0] == 'proved'
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return False


def retained_binding(record, marker):
    """The accepted generation's exact native acknowledgement, from the saved metadata only (binding_verdict)."""
    folder = bindings_path(record)
    token = marker.get('generation')
    if folder is None or not isinstance(token, str) or re.fullmatch(r'[0-9a-f]{32}', token) is None:
        return None
    try:
        verdict, reading = binding_verdict(record_file.read_bytes(folder / f'{token}.json', BINDING_BOUND)[0], marker)
        return reading if verdict == 'proved' else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return None


def binding_rivalled(reading, marker, inventory, ended=frozenset()) -> bool:
    """Whether a saved binding (READING, as retained_binding gives it, of MARKER's registration) may not be relied
    on now: INVENTORY (BackgroundBash.watch_inventory) is missing, or it holds another watch call that could own that
    registration (claude_background.watch_rival, with ENDED, the calls ship_ended proves). The file itself stands as
    it was written: preserving it is not relying on it."""
    from .claude_background import watch_rival

    try:
        registered = _timestamp(marker['watch'].split()[1])
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return True
    return inventory is None or watch_rival(inventory, reading[0], registered, ended)


def ship_ended(record) -> frozenset:
    """The watch calls whose saved watch the ship itself proves ended: the one proof from outside the record that
    excludes a rival (claude_background.watch_rival). A call counts only where every saved binding naming it is of a
    generation recorded as retired, a newer registration having replaced it as the seat's canonical generation, and
    the exact process that registered it, by the pid and start saved with that binding, is gone or that pid now
    carries another start (_watch_ended). A binding of the current generation, one with no recorded identity, an
    unreadable folder, generation or process, or any field out of form proves nothing: that call stays a rival."""
    folder = bindings_path(record) if record is not None else None
    if folder is None:
        return frozenset()
    try:
        # runtime/trusted/<seat>/watch-bindings/<session>: the seat's canonical generation (inbox_watch.generation)
        current = (folder.parents[3] / 'seats' / folder.parents[1].name / 'watch-generation').read_text().strip()
    except (OSError, UnicodeError, IndexError):
        return frozenset()
    by_call = _saved_bindings(folder)
    if by_call is None or re.fullmatch(r'[0-9a-f]{32}', current) is None:
        return frozenset()
    return frozenset(call for call, saved in by_call.items()
                     if isinstance(call, str) and saved and all(_retired_and_gone(data, current) for data in saved))


def _retired_and_gone(data, current) -> bool:
    try:
        generation, start, fields = data['generation'], data['process_start'], data['watch'].split()
    except (KeyError, TypeError, AttributeError):
        return False
    if (not isinstance(generation, str) or re.fullmatch(r'[0-9a-f]{32}', generation) is None or generation == current
            or not isinstance(start, str) or re.fullmatch(r'[0-9]+', start) is None or len(fields) != 2):
        return False
    pid = fields[0]
    return pid.isascii() and pid.isdigit() and 0 < int(pid) <= 2**31 - 1 and _watch_ended(int(pid), start)


def _watch_ended(pid, start):
    """Disappearance, exit or PID reuse proves this saved process cannot print again."""
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return fields[19] != start or fields[0] in ('Z', 'X', 'x')
    except FileNotFoundError:
        return True
    except (OSError, ValueError, IndexError):
        return False


def _no_offer(folder, data):
    generation = data['generation']
    if data['seat'] != folder.parent.parent.name or re.fullmatch(r'[0-9a-f]{32}', generation) is None:
        return False
    pid, _ = data['watch'].split()
    if not pid.isascii() or not pid.isdigit() or not 0 < int(pid) <= 2**31 - 1:
        return False
    start = data['process_start']
    if not isinstance(start, str) or re.fullmatch(r'[0-9]+', start) is None:
        return False
    marker = folder.parents[3] / 'post' / 'attempts' / f'.watch-{generation}-unoffered'
    if not _watch_ended(int(pid), start):
        return False   # a surviving original wait may still open one
    if marker.with_name(f'.watch-{generation}-offered').exists():
        return False
    return json.loads(_metadata(marker)) == {key: data[key] for key in REGISTRATION_FIELDS}


def _saved_bindings(folder):
    """Every saved binding of the folder by call, or None where the folder or any binding is not in form."""
    try:
        if not stat.S_ISDIR(folder.lstat().st_mode):
            return None
        by_call = defaultdict(list)
        for path in folder.glob('*.json'):
            data = json.loads(_metadata(path))
            if (type(data.get('format')) is not int or data['format'] != 1
                    or path.name != f"{data['generation']}.json"):
                return None
            by_call[data['call']].append(data)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None
    return by_call


def _bound_watch(folder, data, task, identity, launches, successors, inventory):
    """The launch DATA, the one saved binding of TASK, registered TASK's watch in and never offered, or None. Raises
    on a field out of form: the caller holds. A binding whose registration another watch call of INVENTORY could own
    (claude_background.watch_rival), or with no inventory, proves nothing."""
    from .claude_background import watch_registration_order, watch_rival

    origin = _timestamp(data['launch_at'])
    registered = _timestamp(data['watch'].split()[1])
    successor = successors.get(origin)
    if (successor is None
            or data['launch_pool'] != launches[origin] or data['launch_harness'] != 'claude'
            or data['task'] != identity
            or type(data['launch_pid']) is not int or data['launch_pid'] <= 0
            or re.fullmatch(r'%[0-9]+', data['launch_pane']) is None
            or re.fullmatch(r'[0-9a-f]{64}', data['launch']) is None
            or _timestamp(data['called_at']) != task.called_at
            or _timestamp(data['acknowledged_at']) != task.acknowledged_at
            or not origin <= task.called_at <= registered < successor or task.acknowledged_at >= successor
            or not watch_registration_order(origin, task.called_at, registered, task.acknowledged_at,
                                           data['previous'])
            or task.latest >= successor and task.phase == 'pending'
            or inventory is None or watch_rival(inventory, data['call'], registered)
            or not _no_offer(folder, data)):
        return None
    return origin, successor


def scoped_stops(record, background, notices, history, *, inventory=None):
    """Return the individual stopped notices and native calls proved to have had no delivery. INVENTORY is the
    record's inbox-watch calls (BackgroundBash.watch_inventory): none proves nothing."""
    folder = bindings_path(record)
    if not notices or folder is None:
        return set(), set()
    by_call = _saved_bindings(folder)
    if by_call is None:
        return set(), set()

    launches = dict(history)
    successors = {old[0]: new[0] for old, new in zip(history, history[1:])}
    matches = defaultdict(list)
    for index, (at, call, identity) in enumerate(notices):
        task = background.tasks.get(call)
        if (at is None or task is None or identity != task.task or task.watch is None
                or not task.watch.exact_acknowledgement or task.invalid or task.undated_evidence
                or call in background.unknown_calls or task.phase not in ('pending', 'ended', 'ended-by-relaunch')):
            continue
        if len(by_call[call]) != 1:
            continue
        try:
            bound = _bound_watch(folder, by_call[call][0], task, identity, launches, successors, inventory)
            if bound is None:
                continue
            _, successor = bound
            end = successors.get(successor)
            if at < successor or end is not None and at >= end:
                continue
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            continue
        matches[call].append(index)
    settled = {call: indexes[0] for call, indexes in matches.items() if len(indexes) == 1}
    return set(settled.values()), set(settled)


def grouped_restarts(record, facts, launch, history) -> frozenset:
    """The indexes of FACTS (GroupedRestart.completed: 2.1.351 grouped stops whose measured sequence the record
    completed) proved again at this reading: the joined launch resumes this record's session on the same literal
    release, is the newest of two or more, and is the launch just after the one whose turn the stop ended; that turn
    ended after the previous launch began and before the current one; each killed task was called, acknowledged and
    last seen within the previous launch, before that turn's end; the stop's carrier is written at or after the
    current launch began; and qd's own teardown record names that previous launch in format 2 (launch_teardown
    .STRENGTHENED: every process it observed checked gone). Route rows inside the join are its measured bookkeeping.

    Where in time the kills and the stop fall against the current launch's start is not measured: only the old turn's
    end before it and the carrier at or after it are required. Once the seat is launched again, the earlier stop's
    launch is no longer the previous one and qd's teardown record names a later launch: it holds for the record's
    life, by design, as restart_watches does. Nothing older than the latest restart is credited."""
    from .claude_background import GROUPED_RESTART_VERSIONS, literal
    from .claude_children import launch_folder
    from .. import launch_teardown

    trusted = launch_folder(record)
    if (not facts or trusted is None or launch is None or launch.get('resume') != record.stem or len(history) < 2
            or not literal(launch.get('version'), GROUPED_RESTART_VERSIONS)):
        return frozenset()
    try:
        if history[-1][0] != _timestamp(launch['at']):
            return frozenset()
    except (ValueError, TypeError, KeyError):
        return frozenset()
    previous, boundary = history[-2][0], history[-1][0]
    ended = launch_teardown.ended_pid(trusted, previous, launch_teardown.STRENGTHENED) is not None
    return grouped_proof(facts, launch['version'], previous, boundary, ended)


def grouped_proof(facts, version, previous, boundary, ended) -> frozenset:
    """The one proof of GroupedFacts, shared by the reader (grouped_restarts, from the seat's trusted files) and the
    release check (its own capture of the restarted seat): the indexes of FACTS whose join lies between the previous
    launch (started at PREVIOUS) and the current one (started at BOUNDARY, on VERSION), where ENDED says qd's teardown
    record names that previous launch in format 2."""
    from .claude_background import GROUPED_RESTART_VERSIONS, literal

    if not ended or not literal(version, GROUPED_RESTART_VERSIONS) or previous is None or boundary is None:
        return frozenset()
    proved = set()
    for index, fact in enumerate(facts):
        times = (fact.turn_end, *fact.killed, fact.stopped_at, fact.carrier_at)
        if (fact.version != version or not fact.tasks
                or len(fact.calls) != len(set(fact.calls)) or len(fact.killed) != len(fact.tasks)
                or any(later < earlier for earlier, later in zip(times, times[1:]))
                or not previous < fact.turn_end < boundary <= fact.carrier_at
                # Each killed task was called and acknowledged in the previous launch itself, before its turn ended:
                # never a task of two launches ago.
                or not all(previous <= task.called_at <= task.acknowledged_at <= task.latest <= fact.turn_end
                           for task in fact.tasks)):
            continue
        proved.add(index)
    return frozenset(proved)


def restart_watches(record, facts, launch, history, *, inventory=None):
    """The calls of FACTS (BashRelaunchQueue.restart_facts: watch exits whose measured restart sequence the record
    completed) proved, each again at this reading, to be the previous launch's exact registered watch, stopped by a
    restart qd recorded. Measured on 2.1.331 alone; anything not proved stays held by its caller.

    LAUNCH and HISTORY are the joined launch and its retained history (joined_launches), read by the caller and
    compared again after this. For each call: the joined launch resumes this record's session and is the newest of two
    or more; the binding's launch is the one just before it, and the current launch the one after; the kill was
    dequeued before the current launch began and the stop and its carrier written at or after it; the task's one saved
    binding matches as scoped_stops requires (exact acknowledgement, registration order, no rival in INVENTORY, the
    record's inbox-watch calls, its watch process ended and never offered); and qd's own teardown record names that
    previous launch, with the binding's pid.

    The limit of a later restart: qd keeps one teardown record per seat, of its latest ended launch alone, and the
    binding's launch must be the one just before the current one. So once the seat is restarted again, an earlier
    restart's watch is no longer proved here and holds as unproved for the record's life, by design: nothing older
    than the latest restart is credited."""
    from .claude_background import LINKED_VERSION
    from .. import launch_teardown

    folder = bindings_path(record)
    if (not facts or folder is None or launch is None or launch.get('resume') != record.stem or len(history) < 2
            or launch.get('version') != LINKED_VERSION):
        return set()
    try:
        if history[-1][0] != _timestamp(launch['at']):
            return set()
    except (ValueError, TypeError, KeyError):
        return set()
    trusted = folder.parent.parent
    by_call = _saved_bindings(folder)
    if by_call is None:
        return set()
    launches = dict(history)
    successors = {old[0]: new[0] for old, new in zip(history, history[1:])}
    previous, boundary = history[-2][0], history[-1][0]
    proved = set()
    for fact in facts:
        if (not fact.sound or fact.phase != 'ended-by-relaunch' or fact.version != LINKED_VERSION
                or None in (fact.killed_at, fact.stop_enqueued_at, fact.stop_dequeued_at, fact.noticed_at)
                or not fact.killed_at < boundary <= fact.stop_enqueued_at < fact.stop_dequeued_at < fact.noticed_at
                or len(by_call[fact.call]) != 1):
            continue
        data = by_call[fact.call][0]
        try:
            bound = _bound_watch(folder, data, fact, fact.task, launches, successors, inventory)
            if bound != (previous, boundary) or launch_teardown.ended_pid(trusted, previous) != data['launch_pid']:
                continue
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            continue
        proved.add(fact.call)
    return proved
