"""One display-column budget for the operational status line."""

import re
from datetime import datetime
from typing import NamedTuple
from unicodedata import east_asian_width

WIDTH = 160
SEPARATOR = " · "
POINTER = "qd status"
SOURCE_LOSS = "record source newly gone"


class Group(NamedTuple):
    details: tuple[str, ...]
    summary: str
    count: int
    short_details: tuple[str, ...] = ()
    fallback: str = ""
    # When present the summary is mandatory. These additional names follow it in priority order.
    reserve: tuple[str, ...] | None = None

    def compact(self, shown=None):
        names = self.reserve or ()
        rest = 0 if shown is None else len(names) - shown
        return ', '.join((self.summary, *names[:shown])) + (f' +{rest}' if rest else '')

    def items(self):
        return self.details or (self.compact(),)


class Headline(NamedTuple):
    lead: str
    immediate: tuple[Group, ...]
    lower: tuple[Group, ...]
    trailing: tuple[Group, ...] = ()
    wake_holds: tuple[tuple[str, int], ...] = ()
    wake_since: tuple[tuple[str, str], ...] = ()


MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
SINCE = re.compile(r'(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) [1-9]\d? )?(?:[01]\d|2[0-3]):[0-5]\d')


def waiting_since(times, now):
    """The local HH:MM of the oldest of these posted times, with its date when that is not now's local date.

    None when there is no time, when any one of them is not a time with its zone, or when one cannot be
    converted to local time: then the oldest cannot be established, and no file time or present time stands in."""
    times = list(times)
    if not times or any(not isinstance(at, datetime) or at.utcoffset() is None for at in times):
        return None
    try:
        oldest = min(times).astimezone()
        today = now.astimezone().date()
    except (OverflowError, OSError, ValueError, TypeError, AttributeError):
        return None
    clock = f'{oldest.hour:02d}:{oldest.minute:02d}'
    if oldest.date() == today:
        return clock
    return f'{MONTHS[oldest.month - 1]} {oldest.day} {clock}'


def columns(text: str) -> int:
    """Budget conservatively when presentation marks can widen the preceding glyph."""
    return sum(2 if east_asian_width(char) in ('W', 'F') else 1 for char in text)


def _plain(text):
    return ' '.join(text.split())


def disk_line(row) -> str:
    """Mount, percent of usable room, and the bytes a user can write when that figure is known."""
    text = f'{row[0]} {row[1]}%'
    if len(row) > 2:
        text += f', {row[2]} bytes free to write'
    return text


def _named(items, label, format_item=str, *, singular=None):
    items = tuple(_plain(format_item(item)) for item in items)
    if len(items) == 1 and singular:
        label = singular
    return Group(items, f'{len(items)} {label}', len(items))


def _count(count, label, detail=None):
    summary = f'{count} {label}'
    return Group((detail or summary,), summary, count)


def _waiting(facts):
    age = f'{facts.waiting} waiting, oldest {facts.oldest}m' if facts.waiting else None
    group = _count(facts.waiting, 'waiting', age)
    if age and facts.oldest_waiting_seat:
        from .door_wait import BOUND

        oldest = facts.oldest_waiting_seat
        detail = _plain(f'{age} ({oldest})')
        if facts.oldest * 60 >= BOUND or facts.overdue_waits:
            others = tuple(name for name in dict.fromkeys(facts.overdue_waits) if name != oldest)
            if others:
                detail += ', also ' + ', '.join(others)
            return Group((detail,), f'{group.summary}: {oldest}', group.count, reserve=others)
        return group._replace(details=(detail,), fallback=age)
    return group


def _pane_exits(exits, *, detailed):
    items = []
    for name, (when, status) in exits.items():
        died = when.isoformat(timespec='seconds') if when is not None else 'unknown time'
        exit_status = status if status is not None else 'unknown'
        items.append(f'{name}: pane died at {died}; exit status {exit_status}')
    group = _named(items, 'dead panes', singular='dead pane')
    if detailed or not exits:
        return group
    short = []
    for name, (when, status) in exits.items():
        time = when.strftime('%H:%M:%S') if when is not None else 'time unknown'
        exit_status = status if status is not None else 'unknown'
        short.append(f'{name} {time} exit {exit_status}')
    compact = _plain(f'pane died: {", ".join(short)}')
    if len(exits) == 1:
        return group._replace(fallback=compact)
    return group._replace(details=(compact,), fallback=_plain(f'pane died: {", ".join(exits)}'))


def note(text, summary):
    return Group((_plain(text),), summary, 1)


def _human_summary(count):
    if count == 1:
        return ('1 needs a human',)
    return (f'{count} need human',) if count else ()


def _human_holds(facts, names):
    reasons = {name: [] for name in names}
    other_holds = []
    for item in facts.seat_holds:
        name, separator, reason = item.partition(': ')
        if separator and name in reasons:
            reasons[name].append(reason)
        else:
            other_holds.append(item)
    named = _named(names, 'need human', lambda name: f'{name} needs a human', singular='needs a human')
    if not any(reasons.values()):
        return named, other_holds
    def short_hold(name, default):
        for reason in reasons[name]:
            prefix, separator, command = reason.partition('; run qd release-qualify-route ')
            lead, _, _ = prefix.partition('; ')
            if separator and lead.startswith('promoted release is unproved on pool '):
                return _plain(f'{name}: {lead}; qd release-qualify-route {command}')
        return default

    short = tuple(short_hold(name, item) for name, item in zip(names, named.details))
    details = tuple(_plain(f"{name}: {'; '.join(reasons[name])}") if reasons[name] else short_item
                    for name, short_item in zip(names, short))
    return named._replace(details=details, short_details=short), other_holds


def _relaunch_holds(items):
    resting, other = [], []
    for item in items:
        reason, separator, seat = item.rpartition(' (qd up ')
        if separator and ': resting ' in reason and seat.endswith(')'):
            # The short form keeps who may press it: a recorded failure is the desk's to release.
            who = 'the desk: ' if reason.endswith('needs the desk') else ''
            resting.append(note(item, f'{who}qd up {seat[:-1]}'))
        else:
            other.append(item)
    return resting, other


def _seat_holds(items, *, detailed):
    if detailed:
        return (_named(items, 'seats held', singular='seat held'),)
    local, other, by_pool = [], [], {}
    for item in items:
        seat, _, cause = item.partition(': ')
        pool, _, retry = cause.partition(' unavailable; retry qd up ')
        if pool.startswith('pool ') and retry == seat:
            local.append(item)
            by_pool.setdefault(pool, []).append(seat)
        else:
            other.append(item)
    group = _named(local, 'local pool holds', singular='local pool hold')
    compact = SEPARATOR.join(f'{pool} unavailable: {", ".join(seats)}' for pool, seats in by_pool.items())
    return (group._replace(fallback=compact), _named(other, 'seats held', singular='seat held'))


def _release_limitations(items, *, detailed):
    """Count affected seats. One seat's gates are one release limitation, never one held seat each."""
    by_seat, order = {}, []
    for item in items:
        seat, separator, rest = item.partition(': ')
        gate, gate_separator, reason = rest.partition(': ')
        if not separator or not gate_separator or not seat or not gate:
            continue
        if seat not in by_seat:
            order.append(seat)
            by_seat[seat] = []
        by_seat[seat].append((gate, reason))
    count = len(order)
    summary = '1 release limitation' if count == 1 else f'{count} release limitations'
    if detailed:
        details = tuple(f'{seat}: {gate}: {reason}' for seat in order for gate, reason in by_seat[seat])
        return Group(details, summary, count)
    names = tuple(f'{seat} release limitation: {", ".join(gate for gate, _reason in by_seat[seat])}'
                  for seat in order)
    return Group(names, summary, count)


def sections(facts, *, detailed=False) -> Headline:
    """Presentation only. Categories keep their full items and a shorter count."""
    past, near = [], []
    for item in facts.record_bounds:
        (past if 'record past the read bound' in item else near).append(item)
    barriers = [line for line in facts.server_recovery if line.startswith('service stop barrier')]
    server = [line for line in facts.server_recovery if not line.startswith('service stop barrier')]
    write_stops = [line for line in facts.write_bounds if 'stopped at its write bound' in line]
    write_other = [line for line in facts.write_bounds if 'stopped at its write bound' not in line]
    compacting = [detail for detail in facts.compactions
                  if not any(fallback.startswith(detail + ';') for fallback in facts.manual_fresh)]
    lead = 'SERVICE DOWN' if facts.service == 'down' else f'service {facts.service}'
    holds = facts.wake_holds
    names = [name for name in facts.needs_human if name not in holds]
    if detailed:
        humans = _named(names, 'need human', lambda name: f'{name} needs a human', singular='needs a human')
        seat_holds = facts.seat_holds
    else:
        humans, seat_holds = _human_holds(facts, names)
    waiting = _waiting(facts) if not holds or detailed or facts.waiting != sum(holds.values()) else None
    if waiting and waiting.reserve is not None and names and not detailed:
        action = 'needs a human' if len(names) == 1 else 'need human'
        humans = humans._replace(summary=f'{", ".join(names)} {action}', short_details=(), reserve=())
    resting, other_relaunches = _relaunch_holds(facts.relaunches)
    immediate = (
        humans,
        *((note(SOURCE_LOSS, SOURCE_LOSS),) if getattr(facts, 'source_loss', False) else ()),
        _pane_exits(facts.pane_exits, detailed=detailed),
        *_seat_holds(seat_holds, detailed=detailed),
        *resting,
        _named(facts.sign_in_failures, 'sign-in failures', singular='sign-in failure'),
        _named(facts.usage_errors, 'usage evidence needs human'),
        _named(facts.login, 'login needed', lambda row: f'{row[0]} login needed by {row[1]}'),
        # After the person's own, the holds, sign-in and login: those keep their places ahead of it.
        _named(getattr(facts, 'fresh_refusals', ()), 'fresh starts refused', singular='fresh start refused'),
        _named(facts.disks, 'disk alerts', lambda row: f'disk: {disk_line(row)}', singular='disk alert'),
        _named(getattr(facts, 'scratch_leases', ()), 'throwaway alerts', singular='throwaway alert'),
        *(note(line, line) for line in getattr(facts, 'render_alerts', ())),
        _named(getattr(facts, 'local_engines', ()), 'local engines', singular='local engine'),
        _named(facts.held, 'held at limit', lambda name: f'{name} held at limit', singular='limit hold'),
        _named(getattr(facts, 'program_hold_alerts', ()), 'unreadable program holds', singular='unreadable program hold'),
        _named(past, 'past read bound'),
        *((waiting,) if waiting else ()),
        _count(facts.queued, 'queued', f'{facts.queued} queued behind a turn, oldest {facts.oldest_queued}m'),
        _count(facts.blind, 'blind'),
        _count(facts.unsettled, 'unsettled', f'{facts.unsettled} unsettled after an error'),
        _named(facts.stalled_turns, 'stalled turns', singular='stalled turn'),
        _named((name for name in facts.unarmed if name not in holds), 'unarmed', lambda name: f'{name}: no watch armed'),
        _named(facts.watch_absorptions, 'absorbed inbox messages', singular='absorbed inbox message'),
        _named(facts.pending, 'pending'),
        _named(facts.post_held, 'post holds', singular='post hold'),
        _named(facts.post_waits, 'post waits', singular='post wait'),
    )
    from .accounting_health import alert

    forecasts = facts.pool_forecasts if detailed else facts.pool_forecast_headlines
    accounting = alert(facts.accounting)
    release_waits = _named(facts.release_waits, 'updates wait for their test', singular='update waits for its test')
    untested = '1 update untested' if release_waits.count == 1 else f'{release_waits.count} updates untested'
    lower = (
        _named(facts.credential_recoveries, 'credential recoveries', singular='credential recovery'),
        _named(facts.pane_obstructions, 'pane holds', singular='pane hold'),
        _named(facts.ending, 'programs ending', singular='program ending'),
        _named(facts.manual_fresh, 'need fresh', singular='needs fresh'),
        _named(write_stops, 'at write bound'),
        _named(write_other, 'write-bound alerts', singular='write-bound alert'),
        _named(facts.leftover_seats, 'seats left over', singular='seat left over'),
        _named(getattr(facts, 'refreshes', ()), 'seats refreshing', singular='seat refreshing'),
        _named(getattr(facts, 'delivery_holds', ()), 'delivery holds', singular='delivery hold'),
        _named(getattr(facts, 'override_stops', ()), 'override stops', singular='override stop'),
        _named(other_relaunches, 'relaunch holds', singular='relaunch hold'),
        _named(facts.output_limits, 'at output limit'),
        _named((facts.startup_delivery,) if facts.startup_delivery else (), 'startup holds', singular='startup hold'),
        _named(facts.ledger_recovery, 'ledger recovery alerts', singular='ledger recovery alert'),
        _named(facts.release_failures, 'update checks held', singular='update check held'),
        _named((accounting,) if accounting else (), 'accounting alerts', singular='accounting alert'),
        _named((facts.retirement,) if facts.retirement else (), 'retirement alerts', singular='retirement alert'),
        _named(barriers, 'service stop barriers', singular='service stop barrier'),
        _named(server, 'server recovery alerts', singular='server recovery alert'),
        _named(forecasts, 'pool forecasts', singular='pool forecast'),
        _named(near, 'near read bound'),
        _named(getattr(facts, 'record_sizes', ()) if detailed else (), 'large records', singular='large record'),
        _named(facts.move_holds, 'move alerts', singular='move alert'),
        _named(facts.turn_errors, 'turn errors', singular='turn error'),
        _named(facts.model_mismatches, 'model differences', singular='model difference'),
        _named(facts.unknown, 'selection unknown'),
        _named((item for item in facts.queue_unknown if 'grouped restart unread' in item),
               'grouped restart unread'),
        _named((item for item in facts.queue_unknown if 'grouped restart unread' not in item), 'queue unknown'),
        _named(compacting, 'compaction readings', singular='compaction reading'),
        _named(facts.group_held, 'groups held', singular='group held'),
        _named(facts.drop_held, 'drops held', singular='drop held'),
        _named(facts.structure_waiting, 'structure waits', singular='structure wait'),
        _named(facts.request_waits, 'request waits', singular='request wait'),
        _named(facts.raises, 'raises', singular='raise'),
        _named(facts.routes, 'on fallback'),
        _named(facts.screening, 'screenings', singular='screening'),
        _named(facts.brief_git, 'brief git alerts', singular='brief git alert'),
        _release_limitations(facts.release_limitations, detailed=detailed),
        _named(facts.jail_sweeps, 'sandbox sweeps', singular='sandbox sweep'),
        _named(facts.check_failed, 'failed checks', singular='failed check'),
        _named(facts.check_unknown, 'checks unknown', singular='check unknown'),
        _named((facts.cutover,) if facts.cutover else (), 'server changes needed', singular='server change needed'),
        # The grading round's mark: one fixed line, low among the alerts so that it never crowds out an operational hold.
        *(note(line, line) for line in getattr(facts, 'grading_panel', ())),
        _named(facts.operational_notices, 'tool notices', singular='tool notice'),
        _named(facts.release_notices, 'release notices', singular='release notice'),
        release_waits._replace(fallback=untested),
        _named(getattr(facts, 'tended_relations', ()), 'tended ships unproved', singular='tended ship unproved'),
    )
    unattended = _named(facts.unattended_orders, 'down with open orders', singular='down with an open order')
    return Headline(_plain(lead), tuple(group for group in immediate if group.count or group.summary == '0 waiting'),
                    tuple(group for group in lower if group.count), (unattended,) if unattended.count else (),
                    tuple(holds.items()),
                    tuple((name, since) for name, since in getattr(facts, 'wake_since', {}).items() if name in holds))


def _since(headline):
    since = dict(headline.wake_since)
    return lambda name: f' since {since[name]}' if name in since else ''


def wake_details(headline):
    when = _since(headline)
    return [f'{name} cannot hear you{when(name)}. Type into it. {count} waiting'
            for name, count in headline.wake_holds]


def details(facts) -> list[str]:
    headline = sections(facts, detailed=True)
    return wake_details(headline) + [item for group in (*headline.immediate, *headline.lower, *headline.trailing)
                                     if group.count for item in group.details]


def _fits(parts):
    return columns(SEPARATOR.join(parts)) <= WIDTH


def _preferred(group):
    if group.short_details:
        return (*group.details, *_human_summary(group.count - len(group.details)))
    return group.items()


def _short_lead(lead):
    if lead.startswith('service busy') and ': main loop stuck' in lead:
        return 'service busy: main loop stuck'
    for state in ('SERVICE DOWN', 'service at rest', 'service ok', 'service busy', 'service unknown'):
        if lead == state or lead.startswith(state + ' '):
            return state
    return 'service unknown'


def _wake_prefix(headline, required=()):
    """Put every name and the action before the first count. Never summarize away a recipient.

    A time the oldest message arrived gives way before a name, the action or a count does."""
    holds = headline.wake_holds
    if not holds:
        return ()
    when = _since(headline)
    names = ', '.join(name for name, _ in holds)
    short = f'Type into {names}'
    if len(holds) == 1:
        name, count = holds[0]
        untimed = (f'{names} cannot hear you. Type into it', f'{count} waiting')
        timed = (f'{names} cannot hear you{when(name)}', 'Type into it', f'{count} waiting') if when(name) else untimed
        stages = (timed, (short, f'{count} waiting{when(name)}'), (short, f'{count} waiting'))
    else:
        timed = tuple(f'{name} {count} waiting{when(name)}' for name, count in holds)
        stages = ((f'{names} cannot hear you. Type into each', *timed),
                  (short, *timed),
                  (short, *(f'{name} {count} waiting' for name, count in holds)))
    return next((stage for stage in stages if _fits((*stage, *required))), stages[-1])


def render(headline: Headline, *, lead=None, notes=(), extra=(), compact=False, shown_alerts=None) -> str:
    """Spend only leftover columns on unattended orders, preserving even the existing +more count."""
    line = _render(headline, lead=lead, notes=notes, extra=extra, compact=compact, shown_alerts=shown_alerts)
    if not headline.trailing or not line.endswith(SEPARATOR + POINTER):
        return line
    parts = [line.removesuffix(SEPARATOR + POINTER)]
    for group in headline.trailing:
        for items in (_preferred(group), (group.summary,)):
            if _fits((*parts, *items, POINTER)):
                parts.extend(items)
                if shown_alerts is not None:
                    shown_alerts.update(items)
                break
    return SEPARATOR.join((*parts, POINTER))


def _render(headline, *, lead, notes, extra, compact, shown_alerts):
    """Reserve service state, provenance and the pointer. Optionally collect the local alert items shown."""
    shown_lead = _plain(lead or headline.lead)
    front = [shown_lead, *(group.summary for group in notes)]
    reserved = [group for group in headline.immediate if group.reserve is not None]
    immediate = [*reserved, *(group for group in headline.immediate if group.reserve is None), *extra]
    compact_names = [group.compact() for group in reserved]
    prefix = _wake_prefix(headline, (*front, *compact_names, POINTER) if reserved else ())
    later_groups = headline.lower
    named = [_preferred(group) for group in (*notes, *immediate, *later_groups)]
    full = (*prefix, shown_lead, *(item for group in named for item in group), POINTER)
    if not compact and _fits(full):
        if shown_alerts is not None:
            shown_alerts.update(item for group in (*headline.immediate, *later_groups) if group.count
                                for item in _preferred(group))
        return SEPARATOR.join(full)

    immediate = [group for group in immediate if group.count]  # a quiet counter must not displace an alert
    hidden = sum(group.count for group in later_groups)
    # Spend columns on complete names before optional alerts, even their counts. The suffix counts
    # seats, unlike the waiting count (messages) or the independent +more (other alerts).
    minimum = [group.compact(0) for group in reserved]
    for index, group in enumerate(reserved):
        for shown in range(1, len(group.reserve) + 1):
            item = group.compact(shown)
            trial = (*prefix, _short_lead(shown_lead), *front[1:], *minimum[:index], item, *minimum[index + 1:], POINTER)
            if not _fits(trial):
                break
            minimum[index] = item
    choices = [(item,) for item in minimum]
    choices.extend(min(((group.summary,), _preferred(group)), key=lambda items: columns(SEPARATOR.join(items)))
                   for group in immediate[len(reserved):])
    after = []

    def line(required=choices, later=after, more=None):
        more = hidden if more is None else more
        items = [item for group in required for item in group]
        return (*prefix, *front, *items, *later, *((f'+{more} more',) if more else ()), POINTER)

    if not _fits(line()):
        front[0] = _short_lead(shown_lead)
    while len(immediate) > len(reserved) and not _fits(line()):
        hidden += immediate.pop().count
        choices.pop()
    if not _fits(line()):
        if reserved:
            # Like wake instructions, irreducible names can exceed the budget. Never slice one.
            return SEPARATOR.join(line(more=0))
        if _fits((*prefix, *front, POINTER)):
            return SEPARATOR.join((*prefix, *front, POINTER))
        if prefix:
            # Even when the action alone exceeds the display budget, never slice it or count it as hidden.
            return SEPARATOR.join((*prefix, front[0])) if _fits((*prefix, front[0])) else SEPARATOR.join(prefix)
        return POINTER
    for index, group in enumerate(immediate):
        trial = choices.copy()
        if group.short_details:
            shown = []
            for detail, short in zip(group.details, group.short_details):
                remaining = _human_summary(group.count - len(shown) - 1)
                for item in dict.fromkeys((detail, short)):
                    if not item:
                        continue
                    trial[index] = (*shown, item, *remaining)
                    if _fits(line(trial)):
                        shown.append(item)
                        choices[index] = trial[index]
                        break
            continue
        trial[index] = _preferred(group)
        if _fits(line(trial)):
            choices[index] = trial[index]
        elif group.fallback:
            trial[index] = (group.fallback,)
            if _fits(line(trial)):
                choices[index] = trial[index]

    for index, group in enumerate(notes, start=1):
        front[index] = _preferred(group)[0]
        if not _fits(line()):
            front[index] = group.summary

    if shown_alerts is not None:
        local_count = sum(bool(group.count) for group in headline.immediate)
        shown_alerts.update(item for items in choices[:local_count] for item in items)
    for group in later_groups:
        preferred = (group.summary,) if compact else _preferred(group)
        alternatives = (preferred, (group.summary,))
        if group.fallback:
            alternatives += ((group.fallback,),)
        for items in alternatives:
            if _fits(line(later=(*after, *items), more=hidden - group.count)):
                after.extend(items)
                hidden -= group.count
                if shown_alerts is not None:
                    shown_alerts.update(items)
                break
    return SEPARATOR.join(line())


def status_line(facts, alerts=None, *, notes=(), extra=()) -> str:
    return render(cache_document(facts), notes=notes, extra=extra,
                  compact=alerts is not None and not _fits(alerts))


def cache_document(facts):
    """Omit detail groups too wide to fit from the published rendering choices."""
    headline = sections(facts)
    def bounded(groups):
        bounded_groups = []
        for group in groups:
            if group.short_details:
                variants = [(item if columns(item) <= WIDTH else short, short if columns(short) <= WIDTH else '')
                            for item, short in zip(group.details, group.short_details)
                            if min(columns(item), columns(short)) <= WIDTH]
                items = tuple(item for item, _ in variants)
                short = tuple(short for _, short in variants)
                group = group._replace(details=items, short_details=short)
            elif not _fits(group.details):
                group = group._replace(details=(group.fallback,) if group.fallback else ())
            bounded_groups.append(group)
        return tuple(bounded_groups)
    return headline._replace(immediate=bounded(headline.immediate), lower=bounded(headline.lower),
                             trailing=bounded(headline.trailing))


def recover_document(raw):
    """Validate the optional rendering choices in a published status."""
    if not isinstance(raw, (tuple, list)) or len(raw) not in (3, 4, 5, 6) or not isinstance(raw[0], str):
        raise ValueError('invalid status headline')
    lead, immediate, lower = raw[:3]
    def unpack(groups):
        result = []
        for items, summary, count, *extra in groups:
            short = extra[0] if extra else ()
            fallback = extra[1] if len(extra) > 1 else ""
            reserve = extra[2] if len(extra) > 2 else None
            if (not isinstance(items, (list, tuple)) or not all(isinstance(item, str) for item in items)
                    or not isinstance(summary, str) or type(count) is not int or count < 0
                    or len(extra) > 3 or not isinstance(short, (list, tuple)) or not isinstance(fallback, str)
                    or (reserve is not None and (not isinstance(reserve, (tuple, list)) or not count or short
                        or not all(isinstance(name, str) and name and _plain(name) == name for name in reserve)))
                    or (short and (len(short) != len(items) or len(short) > count
                                   or not all(isinstance(item, str) for item in short)))):
                raise ValueError('invalid status group')
            result.append(Group(tuple(_plain(item) for item in items), _plain(summary), count,
                                tuple(_plain(item) for item in short), _plain(fallback),
                                None if reserve is None else tuple(reserve)))
        return tuple(result)
    holds = tuple((name, count) for name, count in raw[4]) if len(raw) >= 5 else ()
    if any(not isinstance(name, str) or not name or _plain(name) != name or type(count) is not int or count <= 0
           for name, count in holds):
        raise ValueError('invalid wake hold')
    since = tuple((name, when) for name, when in raw[5]) if len(raw) == 6 else ()
    held = {name for name, _ in holds}
    if (len({name for name, _ in since}) != len(since)
            or any(name not in held or not isinstance(when, str) or not SINCE.fullmatch(when) for name, when in since)):
        raise ValueError('invalid wake time')
    return Headline(lead, unpack(immediate), unpack(lower), unpack(raw[3]) if len(raw) >= 4 else (), holds, since)


def unattended_item(text):
    """Recognize only complete seat-exit alerts or their bounded summaries in plain publications."""
    return re.fullmatch(r'(?:hand|seat) [\w.-]+ is down with an open order|1 down with an open order'
                        r'|(?:[2-9]|[1-9][0-9]+) down with open orders', text) is not None


def text_document(text):
    """Recover the display items of an older publication or a plain status error."""
    first, *items = text.split(SEPARATOR)
    items = [item for item in items if item not in (POINTER, 'details: qd status')]
    groups = tuple(Group((_plain(item),), _plain(item), 1) for item in items if _plain(item))
    return Headline(first, (), tuple(group for group in groups if not unattended_item(group.summary)),
                    tuple(group for group in groups if unattended_item(group.summary)))


def bound_text(text, *, lead=None, notes=(), extra=()):
    """Bound an older publication or a plain status error without slicing text."""
    return render(text_document(text), lead=lead, notes=notes, extra=extra)
