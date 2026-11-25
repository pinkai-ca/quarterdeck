"""Limit the tools a disposable release probe can start."""

import json
import os
from pathlib import Path
import sys

FOREGROUND = 'for i in $(seq 1 120); do test -f .qualification-release && exit 0; sleep 1; done; exit 1'
BACKGROUND = 'sleep 45'


def claim(workspace, suffix):
    try:
        fd = os.open(workspace / ('.qualification-' + suffix), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    os.close(fd)
    return True


def allowed(workspace, event):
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
    if name == 'TaskStop':
        task = arguments.get('task_id')
        return ((workspace / '.qualification-task').is_file() and isinstance(task, str) and task.isalnum()
                and claim(workspace, 'task-stopped'))
    if name in ('Agent', 'Task') and (workspace / '.qualification-task').is_file():
        return (arguments.get('prompt') == 'Reply QD-CHILD without tools.'
                and arguments.get('run_in_background') is True and claim(workspace, 'child'))
    return False


def main():
    try:
        raw = sys.stdin.buffer.read(64 * 1024 + 1)
        if len(raw) <= 64 * 1024 and allowed(Path(sys.argv[1]), json.loads(raw)):
            return 0
    except (OSError, ValueError, AttributeError, IndexError):
        pass
    return 2  # the native pre-tool hook result that blocks the call


if __name__ == '__main__':
    sys.exit(main())
