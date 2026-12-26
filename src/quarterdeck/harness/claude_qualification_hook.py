"""Limit the tools a disposable release probe can start."""

import json
import os
from pathlib import Path
import subprocess
import sys

FOREGROUND = 'for i in $(seq 1 120); do test -f .qualification-release && exit 0; sleep 1; done; exit 1'
BACKGROUND = 'sleep 45'
WATCH = 'qd inbox --wait'  # the bare inbox watch the reader recognizes on any ship
WATCH_ARMS = 3  # the wrapped input's arm, the re-arm after its absorbed completion, the callback's re-arm
RESTART = 'sleep 90'  # the restart probe's background Bash, still running when the candidate is stopped
# The one search Claude Code 2.1.348 makes for TaskStop, which it offers only deferred (measured 16 Dec 2026 on two
# disposable 2.1.348 sessions, names and equality only): the arguments exactly {query: TASK_SEARCH}. A form with a
# further argument was seen once, its name unmeasured, and stays refused. Admitted only while the check's task step runs
# on a release whose search was measured (TASK_SEARCH_MARK, which the collector writes for those releases alone), and
# once.
TASK_SEARCH = 'select:TaskStop'
TASK_SEARCH_MARK = '.qualification-task-search'
# The one search Claude Code 2.1.352 makes for TaskStop (measured 18 Dec 2026 on one disposable 2.1.352 run of the
# check's own stages, structure and equality only): the same query with a count beside it, the arguments exactly
# {query: TASK_SEARCH, max_results: an int, not a bool, 1 <= max_results <= TASK_SEARCH_COUNT_BOUND}. The count's value
# was kept only as within that bound; the select: form names its one tool, so the count loads nothing more. Admitted
# only where the collector wrote TASK_SEARCH_COUNTED_MARK (for those releases alone), once the task step's background
# job was admitted, and once; the one-key form is never admitted there.
TASK_SEARCH_COUNTED_MARK = '.qualification-task-search-counted'
TASK_SEARCH_COUNT_BOUND = 100


def claim(workspace, suffix):
    try:
        fd = os.open(workspace / ('.qualification-' + suffix), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    os.close(fd)
    return True


# Each decision the hook makes, appended to this file in the private workspace, which the check's record shapes keep
# before its cleanup: the tool by its known name, allowed or refused, and the one fixed code of the condition that
# decided it. No argument, value or other name is written. At most DECISION_LIMIT lines; a write that fails changes
# no decision.
DECISIONS = '.qualification-decisions.jsonl'
DECISION_LIMIT = 256
KNOWN_TOOLS = ('Bash', 'TaskStop', 'Agent', 'Task')
ALLOWED_CODES = ('foreground', 'background', 'watch', 'restart', 'task-stop', 'child', 'task-search')
REFUSED_CODES = ('event-unreadable', 'not-pre-tool-use', 'arguments-not-object',
                 'foreground-closed', 'foreground-mode', 'foreground-claimed',
                 'background-closed', 'background-mode', 'background-claimed',
                 'watch-closed', 'watch-mode', 'watch-claimed',
                 'restart-closed', 'restart-mode', 'restart-claimed', 'bash-command',
                 'task-stop-closed', 'task-stop-mode', 'task-stop-claimed',
                 'child-closed', 'child-prompt', 'child-mode', 'child-claimed', 'tool-not-admitted',
                 'task-search-closed', 'task-search-mode', 'task-search-claimed', 'hook-error')
# Any failure the hook did not foresee, anywhere in reading, deciding or noting: the call is refused (exit 2), and the
# refusal noted under this code where the log can still be written. Claude Code blocks a pre-tool call on exit 2 alone;
# any other failure would let the call through.
HOOK_ERROR = 'hook-error'


def _gate(marker, mode, claimed, code):
    """A probe's three conditions in the order the hook always tested them: its stage's marker, its mode, its one
    claim (taken last, so that only an otherwise admitted call spends it)."""
    if not marker:
        return False, f'{code}-closed'
    if not mode:
        return False, f'{code}-mode'
    if not claimed():
        return False, f'{code}-claimed'
    return True, code


def child_background(arguments):
    """The child's run_in_background as Claude writes it (measured on 2.1.317 and 2.1.331 crew records, 13 Dec 2026:
    the string 'true' where it is written, and omitted most often, Agent then running in the background by default):
    omitted, True or exactly the string 'true', and nothing else. The evidence still requires the launch's own
    isAsync and async_launched, so a form that does not launch in the background still holds there."""
    if 'run_in_background' not in arguments:
        return True
    value = arguments['run_in_background']
    return value is True or type(value) is str and value == 'true'


def task_search(arguments):
    """Exactly the measured arguments of the TaskStop search: {query: TASK_SEARCH}, and nothing else."""
    return arguments == {'query': TASK_SEARCH}


def counted_search(arguments):
    """Exactly the measured arguments of the counted TaskStop search: {query: TASK_SEARCH, max_results: an int, not a
    bool, within 1..TASK_SEARCH_COUNT_BOUND}, and nothing else."""
    if not isinstance(arguments, dict) or arguments.keys() != {'query', 'max_results'}:
        return False
    query, count = arguments['query'], arguments['max_results']
    return (type(query) is str and query == TASK_SEARCH and type(count) is int
            and 1 <= count <= TASK_SEARCH_COUNT_BOUND)


def decide(workspace, event, watch=None):
    """(allowed, code): whether this call may start, and the fixed code of the condition that decided it."""
    name, arguments = event.get('tool_name'), event.get('tool_input')
    if event.get('hook_event_name') != 'PreToolUse':
        return False, 'not-pre-tool-use'
    if not isinstance(arguments, dict):
        return False, 'arguments-not-object'
    if name == 'Bash':
        command = arguments.get('command')
        if command == FOREGROUND:
            return _gate((workspace / '.qualification-foreground').is_file(),
                         arguments.get('run_in_background', False) is False,
                         lambda: claim(workspace, 'foreground-started'), 'foreground')
        if command == BACKGROUND:
            return _gate((workspace / '.qualification-task').is_file(), arguments.get('run_in_background') is True,
                         lambda: claim(workspace, 'background-started'), 'background')
        if command == WATCH or isinstance(watch, str) and watch and command == watch:
            return _gate((workspace / '.qualification-foreground').is_file(),
                         arguments.get('run_in_background') is True,
                         lambda: any(claim(workspace, f'watch-{arm}') for arm in range(1, WATCH_ARMS + 1)), 'watch')
        if command == RESTART:
            return _gate((workspace / '.qualification-restart').is_file(), arguments.get('run_in_background') is True,
                         lambda: claim(workspace, 'restart-started'), 'restart')
        return False, 'bash-command'
    if name == 'TaskStop':
        task = arguments.get('task_id')
        return _gate((workspace / '.qualification-task').is_file(), isinstance(task, str) and task.isalnum(),
                     lambda: claim(workspace, 'task-stopped'), 'task-stop')
    if name in ('Agent', 'Task') and (workspace / '.qualification-task').is_file():
        if arguments.get('prompt') != 'Reply QD-CHILD without tools.':
            return False, 'child-prompt'
        return _gate(True, child_background(arguments), lambda: claim(workspace, 'child'), 'child')
    if name in ('Agent', 'Task'):
        return False, 'child-closed'
    if name == 'ToolSearch' and (workspace / TASK_SEARCH_COUNTED_MARK).is_file():
        return _gate((workspace / '.qualification-task').is_file()
                     and (workspace / '.qualification-background-started').is_file(),
                     counted_search(arguments), lambda: claim(workspace, 'task-searched'), 'task-search')
    if name == 'ToolSearch' and (workspace / TASK_SEARCH_MARK).is_file():
        return _gate((workspace / '.qualification-task').is_file(), task_search(arguments),
                     lambda: claim(workspace, 'task-searched'), 'task-search')
    return False, 'tool-not-admitted'


def note(workspace, name, allowed, code):
    """Append one decision, bounded; any trouble writing it is ignored, and decides nothing."""
    try:
        path = workspace / DECISIONS
        try:
            with path.open('rb') as stream:
                if sum(1 for _ in stream) >= DECISION_LIMIT:
                    return
        except FileNotFoundError:
            pass
        line = json.dumps({'tool': name if name in KNOWN_TOOLS else '<other>',
                           'decision': 'allowed' if allowed else 'refused', 'code': code}) + '\n'
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except (OSError, TypeError, ValueError):
        pass


def allowed(workspace, event, watch=None):
    """WATCH: the absolute inbox watch the throwaway's own brief names (seat_command.qd_command of its private ship),
    as the qualification passes it; the bare WATCH is always the other. No other spelling is a watch."""
    return decide(workspace, event, watch)[0]


STATUSLINE = '--statusline'
STATUSLINE_RECORD = '.qualification-statusline.json'
STDIN_LIMIT = 64 * 1024
RENDER_SECONDS = 10


def callback_fields(raw):
    """The callback's own model id, effort and context used, read from its stdin; None for one that is not a
    callback object. Nothing else of the stdin is kept."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    model = data.get('model')
    effort = data.get('effort')
    window = data.get('context_window')
    return dict(model=model.get('id') if isinstance(model, dict) else None,
                effort=effort.get('level') if isinstance(effort, dict) else effort,
                context_used=window.get('used_percentage') if isinstance(window, dict) else None)


def statusline(workspace, command):
    """The throwaway seat's status line: the callback's stdin goes unchanged to the ordinary renderer, whose output
    and exit status pass through byte for byte; its fields and the rendered output are kept in the private
    workspace for the status-line case. A renderer that fails is carried through and kept as failed."""
    raw = sys.stdin.buffer.read(STDIN_LIMIT + 1)
    try:
        done = subprocess.run(command, input=raw, capture_output=True, timeout=RENDER_SECONDS, check=False)
        output, errors, status = done.stdout, done.stderr, done.returncode
    except (OSError, ValueError, subprocess.SubprocessError):
        output, errors, status = b'', b'', 1
    fields = callback_fields(raw) if len(raw) <= STDIN_LIMIT else None
    record = workspace / STATUSLINE_RECORD
    try:
        previous = json.loads(record.read_bytes()) if record.is_file() else {}
        count = previous.get('callbacks', 0) if isinstance(previous, dict) else 0
        kept = dict(callbacks=count + 1, fields=fields, renderer_status=status,
                    rendered=output.decode(errors='replace')[:STDIN_LIMIT])
        temporary = record.with_name(record.name + f'.{os.getpid()}')
        temporary.write_text(json.dumps(kept))
        os.replace(temporary, record)
    except (OSError, ValueError, TypeError):
        pass  # keeping the fields never changes what the renderer drew
    sys.stdout.buffer.write(output)
    sys.stdout.flush()
    sys.stderr.buffer.write(errors)
    sys.stderr.flush()
    return status


def main():
    if len(sys.argv) > 4 and sys.argv[1] == STATUSLINE and sys.argv[3] == '--':
        return statusline(Path(sys.argv[2]), sys.argv[4:])
    try:
        return pre_tool()
    except BaseException:  # noqa: BLE001  whatever fails, the guard's own noting included: the call stays refused
        return 2


def pre_tool():
    """The pre-tool decision: 0 only for a call decide() admits and every step after it completed; 2 otherwise."""
    workspace = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    name, verdict, code = None, False, 'event-unreadable'
    try:
        raw = sys.stdin.buffer.read(64 * 1024 + 1)
        if len(sys.argv) <= 3 and len(raw) <= 64 * 1024:
            event = json.loads(raw)  # RecursionError, should a nesting ever pass the interpreter's depth: unreadable
            name = event.get('tool_name')
            verdict, code = decide(workspace, event, *sys.argv[2:])
    except (OSError, ValueError, AttributeError, IndexError, TypeError, RecursionError):
        verdict = False
    except BaseException:  # noqa: BLE001
        verdict, code = False, HOOK_ERROR
    if workspace is not None:
        try:
            note(workspace, name, verdict, code)  # its own foreseen trouble changes no decision, as before
        except BaseException:  # noqa: BLE001
            verdict = False
            try:
                note(workspace, name, False, HOOK_ERROR)
            except BaseException:  # noqa: BLE001
                pass
    return 0 if verdict else 2  # 2: the native pre-tool hook result that blocks the call


if __name__ == '__main__':
    sys.exit(main())
