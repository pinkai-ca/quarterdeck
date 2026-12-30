"""The extra plain rest measured for tended updates. No other screen reader consumes it."""

WIDTH, HEIGHT = 283, 61


def supports(harness) -> bool:
    """Dispatch before any launch lookup or program-specific imports."""
    return getattr(harness, 'name', None) == 'codex'


def candidate(launch, state) -> bool:
    """A successful reply in this launch, with only opaque tool evidence left to settle."""
    from .queue_witness import CODEX_177

    if (getattr(launch, 'version', None) != CODEX_177
            or getattr(launch, 'harness', None) != 'codex' or not getattr(launch, 'start', None)
            or state.turn_open is not False or state.pending_tools is not None or state.active_tools != ()
            or state.open_tool is not None or state.queued != () or state.queue_error or state.failure
            or not state.completed_turns or not state.turns or state.last_input_at is None):
        return False
    last = state.completed_turns[-1]
    return (last.index == state.turns - 1 and last.successful is True and last.failure is None
            and last.timed is True and last.started is not None and last.ended is not None
            and bool(last.input) and launch.when <= last.started <= state.last_input_at <= last.ended
            and isinstance(last.reply, str) and bool(last.reply.strip()) and '\n' not in last.reply)


def matches(screen, pane, launch, state) -> bool:
    """Check the captured pane and every row. The caller binds the retained record and checks the pane again."""
    from . import codex, codex_screen_forms as forms
    from .queue_witness import CODEX_ITEM, CODEX_PREVIEW
    from .types import Screen, _cells

    if (type(screen) is not Screen or screen.box != '' or screen.working is not False
            or screen.interruption is not None or screen.queued or screen.unknown or screen.starting or screen.fresh
            or getattr(pane, 'id', None) != launch.pane or getattr(pane, 'pid', None) != launch.pid
            or getattr(pane, 'width', None) != WIDTH or getattr(pane, 'height', None) != HEIGHT
            or getattr(pane, 'dead', None) is not False or getattr(pane, 'in_mode', None) is not False):
        return False
    raw = screen.text.removesuffix('\n').split('\n')
    if len(raw) != HEIGHT:
        return False
    rows = [line.rstrip(' ') for line in raw]
    # One-based row 39 held the reply verbatim. Rows 42 through 57 were blank.
    # The last six raw widths distinguish the measured padding from an unpadded redraw.
    reply = '• ' + state.completed_turns[-1].reply
    prompt = '› ' + codex.PLACEHOLDER
    if (rows[38] != reply or rows.count(reply) != 1 or any(rows[41:57])
            or any(row.startswith('› ') for row in rows[39:57])
            or rows.count(prompt) != 1 or rows[57] != prompt or rows[58]
            or rows[60] != codex.UNFRAMED_FOOTER or rows.count(codex.UNFRAMED_FOOTER) != 1
            or any(codex.STATUS_LINE.match(row) or codex.FAST_STATUS_LINE.match(row) for row in rows[:59])
            or not codex.STATUS_LINE.match(rows[59])
            or not codex._status_wrapped([rows[59]], WIDTH) or _cells(rows[59]) != 63
            or tuple(map(_cells, raw[-6:])) != (1, WIDTH, WIDTH, WIDTH, WIDTH, 33)):
        return False
    for line, row in zip(raw, rows):
        width = _cells(line)
        if (width is None or width > WIDTH or row.rstrip() != row
                or codex.COMPOSER_RULE.fullmatch(row.strip(' ')) or codex.COUNT_FRAGMENT.search(row)
                or forms.TERMINAL_WORD.search(row.casefold()) or codex.ACTIVITY.match(row)
                or codex.ACTIVITY_ELAPSED.search(row)
                or codex.WORKING.search(row) or forms.MARKER in row or row.lstrip(' ').startswith(CODEX_ITEM)
                or any(header in row for header in CODEX_PREVIEW)):
            return False
    return True
