"""Weekly subscription ordering uses the native allowance names, never a display label."""

from .claude_limits import FAMILIES, PERIODS, RESET_TOLERANCE, WEEKLY_ALL


def applies(program):
    return program == 'claude'


def week_end(rows, now):
    """One current reset across all applicable weekly caps, or unknown.

    The caller already established room and scoped the rows to the chosen model.
    A short window alone establishes no weekly ordering.
    """
    from ..usage_cache import parse

    week, short = PERIODS['seven_day'], PERIODS['five_hour']
    ends = []
    for row in rows:
        if not row.blocks:
            continue
        if row.group is None:
            if row.window == short:
                continue
            if row.window not in (week, WEEKLY_ALL):
                return None
        elif row.group in FAMILIES.values():
            if row.window == f'{row.group} / {short}':
                continue
            if row.window != f'{row.group} / {week}':
                return None
        else:
            return None
        if not row.current(now) or parse(row.read_at) > now:
            return None
        ends.append(parse(row.resets_at))
    if ends and (max(ends) - min(ends)).total_seconds() <= RESET_TOLERANCE:
        return max(ends)
    return None
