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


def claim(workspace, suffix):
    try:
        fd = os.open(workspace / ('.qualification-' + suffix), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    os.close(fd)
    return True


def allowed(workspace, event, watch=None):
    """WATCH: the absolute inbox watch the throwaway's own brief names (seat_command.qd_command of its private ship),
    as the qualification passes it; the bare WATCH is always the other. No other spelling is a watch."""
    name, arguments = event.get('tool_name'), event.get('tool_input')
    if not isinstance(arguments, dict) or event.get('hook_event_name') != 'PreToolUse':
        return False
    if name == 'Bash':
        command = arguments.get('command')
        if command == FOREGROUND:
            return ((workspace / '.qualification-foreground').is_file()
                    and arguments.get('run_in_background', False) is False and claim(workspace, 'foreground-started'))
        if command == BACKGROUND:
            return ((workspace / '.qualification-task').is_file()
                    and arguments.get('run_in_background') is True and claim(workspace, 'background-started'))
        if command == WATCH or isinstance(watch, str) and watch and command == watch:
            return ((workspace / '.qualification-foreground').is_file() and arguments.get('run_in_background') is True
                    and any(claim(workspace, f'watch-{arm}') for arm in range(1, WATCH_ARMS + 1)))
        if command == RESTART:
            return ((workspace / '.qualification-restart').is_file()
                    and arguments.get('run_in_background') is True and claim(workspace, 'restart-started'))
    if name == 'TaskStop':
        task = arguments.get('task_id')
        return ((workspace / '.qualification-task').is_file() and isinstance(task, str) and task.isalnum()
                and claim(workspace, 'task-stopped'))
    if name in ('Agent', 'Task') and (workspace / '.qualification-task').is_file():
        return (arguments.get('prompt') == 'Reply QD-CHILD without tools.'
                and arguments.get('run_in_background') is True and claim(workspace, 'child'))
    return False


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
        raw = sys.stdin.buffer.read(64 * 1024 + 1)
        if len(sys.argv) <= 3 and len(raw) <= 64 * 1024 and allowed(Path(sys.argv[1]), json.loads(raw), *sys.argv[2:]):
            return 0
    except (OSError, ValueError, AttributeError, IndexError):
        pass
    return 2  # the native pre-tool hook result that blocks the call


if __name__ == '__main__':
    sys.exit(main())
