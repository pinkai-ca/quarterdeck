"""Private status and watch labels. Never use these summaries to decide queue membership or rest."""

import re

_MISSING = 'no reason recorded'
_GENERIC = 'task notification queue unresolved'
_GROUPED = 'grouped restart unread'
_MONITOR = 'monitor callback: launch unproved'
_ERRORS = {
    _GENERIC, _GROUPED, _MONITOR, 'the stopped notice of a task the previous process left running',
    'popAll identity unresolved', 'unknown queue operation', 'input or turn completion unproved',
}

# Only the fixed words emitted by the readers. Unknown extensions do not become display text.
_TASK = {
    _MONITOR, 'absorption-pending', 'absorbed-carrier-unproved', 'callback-crossed-launch',
    'callback-end-pending', 'consumption-launch-unproved', 'dequeued-bash-owner-unproved',
    'dequeued-carrier-pending', 'early-watch-binding-pending', 'early-watch-binding-unproved',
    'enqueue-disposition-pending', 'enqueue-unproved', 'failed-bash-acknowledgement-unproved',
    'failed-bash-queue-carrier-unproved', 'finished-child-consumption-unproved', 'finished-child-owner-unproved',
    'intervening-turn', 'monitor-callback-end-unproved',
    'monitor-callback-owner-unproved', 'monitor-callback-turn-unproved', 'monitor-callback-unmeasured',
    'monitor-carrier-unmatched', 'monitor-version-unmeasured', 'notice-crossed-launch', 'paired-watch-unproved',
    'queue-disposition-unproved', 'recorded-carrier-unmatched', 'removed-carrier-unproved',
    'task-callback-end-unproved', 'task-callback-turn-unproved',
}
_COMPLETION = re.compile(r'(?:absorbed|attachment|callback|dequeue|duration|foreground|last-answer|remove|result) '
                         r'(?:pending|unproved)')
_RELAUNCH = re.compile(
    r'(?:kill-dequeue|tools-used|before-stop|stop-enqueue|stop-dequeue|textless-enqueue|textless-dequeue|'
    r'before-notice|notice|incomplete|empty-records|bridge-session|bridge-status|link|derived-from|'
    r'killed-enqueued|exited|between-launches|stopped-enqueued|stopped-dequeued|resume-linked|restart-watch) '
    r'(?:pending|unproved)(?: \((?:launch-boundary-unproved|restart-evidence-unproved|'
    r'task phase (?:pending|unknown|ended|ended-by-relaunch|ended-by-relaunch-after-unreadable-evidence)'
    r'(?:, (?:launch-boundary-unproved|evidence-at-or-after-boundary))?'
    r'(?:, undated-evidence)?(?:, task-evidence-unproved)?)\))?')


def _known(family, cause):
    if family == 'task queue':
        return cause in _TASK
    if family == 'stopped notice':
        return re.fullmatch(r'carrier-unsettled \([1-9][0-9]*\)', cause)
    if family == 'Bash relaunch':
        return _RELAUNCH.fullmatch(cause)
    if family == 'watch completion':
        return _COMPLETION.fullmatch(cause)
    return family == 'grouped restart' and cause == 'grouped-restart-unproved'


def holds(lines):
    """Preserve reader order and secondary causes, including relaunch evidence within parentheses."""
    result = []
    for line in lines if isinstance(lines, (tuple, list)) else ():
        if not isinstance(line, str):
            continue
        if line == _GROUPED:
            result.append(line)
            continue
        family, _, text = line.partition(': ')
        parts = re.split(r', (?![^()]*\))', text) if family == 'Bash relaunch' else text.split(', ')
        known = [part for part in parts if _known(family, part)]
        if known:
            result.append(f'{family}: {", ".join(known)}')
    return tuple(result)


def reason(error, details, *, full=False):
    """A specific queue error takes precedence. For a generic one use the first recorded detail."""
    if not error:
        return None
    head, _, suffix = error.partition(' + ') if isinstance(error, str) else ('', '', '')
    label = head if head in _ERRORS else ''
    if suffix == _GROUPED:
        label = f'{label} + {_GROUPED}' if label else _GROUPED
    if full and details:
        return ' · '.join(filter(None, (label, *details)))
    if label and label != _GENERIC:
        return label
    first = details[0].partition(' (')[0].partition(', ')[0] if details else _MISSING
    return f'{label} · {first}' if label else first
