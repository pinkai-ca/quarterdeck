"""Private status and watch labels. Never use these summaries to decide queue membership or rest."""

import re

_MISSING = 'no reason recorded'
_UNKNOWN_CAUSE = 'unrecognized cause'
_UNKNOWN_ERROR = 'unrecognized queue error'
_GENERIC = 'task notification queue unresolved'
_GROUPED = 'grouped restart unread'
_MONITOR = 'monitor callback: launch unproved'
_ERRORS = {
    _GENERIC, _GROUPED, _MONITOR, 'the stopped notice of a task the previous process left running',
    'popAll identity unresolved', 'unknown queue operation', 'input or turn completion unproved',
}

_RECEIPT_ERRORS = _ERRORS | {'queued input text not recorded', 'malformed input row'}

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

_FAMILIES = {
    'task queue': _TASK.__contains__,
    'stopped notice': re.compile(r'carrier-unsettled \([1-9][0-9]*\)').fullmatch,
    'Bash relaunch': _RELAUNCH.fullmatch,
    'watch completion': _COMPLETION.fullmatch,
    'grouped restart': lambda cause: cause == 'grouped-restart-unproved',
}


def holds(lines):
    """Keep each recorded position, including unfamiliar causes and families."""
    if not isinstance(lines, (tuple, list)):
        return () if lines is None else (_UNKNOWN_CAUSE,)
    result = []
    for line in lines:
        if not isinstance(line, str):
            result.append(_UNKNOWN_CAUSE)
            continue
        if line == _GROUPED:
            result.append(line)
            continue
        family, _, text = line.partition(': ')
        parts = re.split(r', (?![^()]*\))', text) if family == 'Bash relaunch' else text.split(', ')
        known = _FAMILIES.get(family)
        labels = [part if known and known(part) else _UNKNOWN_CAUSE for part in parts]
        prefix = f'{family}: ' if known else ''
        result.append(prefix + ', '.join(labels))
    return tuple(result)


def reason(error, details, *, full=False):
    """A specific queue error takes precedence. For a generic one use the first recorded detail."""
    if not error:
        return None
    heads = error.split(' + ') if isinstance(error, str) else [None]
    label = ' + '.join(head if head in _ERRORS else _UNKNOWN_ERROR for head in heads)
    if full and details:
        return ' · '.join((label, *details))
    if label != _GENERIC:
        return label
    first = details[0].partition(' (')[0].partition(', ')[0] if details else _MISSING
    return f'{label} · {first}'


def receipt(skips):
    """Sanitize the queue parts of the display copy, including both views of a skipped input."""
    def show(item):
        if item.get('kind') != 'queue-operation':
            return item
        word = item.get('reason')
        if isinstance(word, str) and word in _RECEIPT_ERRORS:
            return item
        return dict(item, reason=_UNKNOWN_ERROR)

    shown = dict(skips)
    if 'queue_holds' in skips:
        shown['queue_holds'] = list(holds(skips['queue_holds']))
    for key in ('counts', 'examples'):
        if key in skips:
            shown[key] = [show(item) for item in skips[key]]
    return shown
