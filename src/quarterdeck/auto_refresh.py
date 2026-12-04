"""The ship asking a person's seat for its handoff by itself (the refresh rule of 1 December 2026).

A seat in a person's session that is up, set for refresh (``refresh = true``) and at or past its compaction mark
(``fresh_after_compactions``), counted by the compactions duty on its current conversation, is asked once by the
ship for its handoff: the fixed request (handoff_refresh.SUBJECT and request_text), published once as 'ship'. Its
replies are the event: a report naming its handoff, at a natural break, is followed by one bounded refresh act
through the service's own request path (kind 'refresh', reason compactions), which makes every check of the act.

The person's quiet gates it. The ship asks only after the seat's kept quiet-time fact (person_quiet) shows twenty
minutes without his input on its current launch, and asks again where that cannot be read, never: the status line
says why. The same twenty minutes are read again before the act is filed.

At most two requests per compaction mark (the journal's generation): the first, and one more only if the first went
stale (a later turn or input, or a refusal of the act as stale) and the seat has since been quiet for a new twenty
minutes. A 'Not ready' report counts as a request answered. Any other refusal, a failed start and an unknown outcome
are never tried again by themselves.

The receipt lives in the seat's compaction journal (key 'auto'), bound to the journal's generation, its launch and its
conversation; another of any of them starts a new receipt. Each request's id and prepared message are saved before it
is published, so a service that restarts finishes publishing that one request (compaction.publish) and never makes a
second. Conversation age is an inactive slot (AGE_ACTIVE): it decides nothing until the Admiral decides it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os

from . import post

LIMIT = 2  # requests per compaction mark
LOST = timedelta(minutes=3)  # twice the act's 90 s bound: a filed act neither waiting nor answered by then is lost
AGE_ACTIVE = False  # conversation age as a cause: the Admiral's open decision; it decides nothing while False
QUIET_UNKNOWN = 'quiet time unknown: {reason}; not asked for a handoff'
COUNT_UNKNOWN_SUFFIX = '; it is not asked for a handoff on a count'
STALE_NEXT = 'The ship asks it for a new handoff at its next natural break.'
NO_RETRY = 'Nothing is tried again by itself.'
# The desk's words for the cap: it holds for the conversation; a restart or a fresh start begins a new one.
CAP = 'asked for its handoff twice in this conversation; not asked again until a restart or a fresh start'
CAP_STALE = ('asked for its handoff twice in this conversation, and both went stale; not asked again until a restart '
             'or a fresh start')


def eligible(seat) -> bool:
    """Whether the ship asks this seat by itself: a person's seat, up, set for refresh, with a positive mark."""
    spec = seat.spec
    return bool(seat.session.human and spec.up and getattr(spec, 'refresh', False)
                and spec.fresh_after_compactions and spec.fresh_after_compactions > 0)


def _binding(data) -> dict:
    source = data.get('source') or {}
    return dict(generation=data.get('generation'), launch=data.get('source_launch'),
                conversation=source.get('conversation'))


def receipt(data) -> dict:
    """The journal's receipt for this generation, launch and conversation; a new one where any of them differs."""
    bound = _binding(data)
    current = data.get('auto')
    if not isinstance(current, dict) or any(current.get(key) != value for key, value in bound.items()):
        current = dict(bound, requests=[], state='due', quiet_from=None)
        data['auto'] = current
    return current


def quiet(seat, now) -> tuple[timedelta | None, str | None, datetime | None]:
    """(how long the person has been quiet on this launch, why it is unknown, his last input) from the kept fact."""
    from . import person_quiet
    fact = person_quiet.fact(seat)
    span = person_quiet.quiet_for(fact, now)
    if span is None:
        return None, fact.get('reason') or 'unknown', None
    return span, None, datetime.fromisoformat(fact['at'])


def _outcome(runtime, store, seat, request, now) -> str | None:
    """The state the replies and the act's use record give one request: None while it waits."""
    from . import handoff_refresh
    order_id = request['id']
    for use in handoff_refresh.records(runtime):
        if use.get('order') == order_id:
            phase = use.get('phase')
            if phase == 'done':
                return 'done'
            if phase == 'refused':
                return 'stale' if 'stale' in str(use.get('state', '')) else 'refused'
            if phase in ('failed', 'unknown'):
                return phase
            return None  # starting: the act is under way
    act = _act_answer(runtime, request, now)  # a refusal made before any use was saved is only in the act's answer
    if act is not None:
        return act
    try:
        message = store.get(order_id)
    except Exception:
        return None
    for reply in store.replies(message):
        if reply.kind == 'report' and reply.sender == seat.name:
            # Only a report that names its handoff can start it; any other, 'Not ready' in whatever words, gets the
            # one more request after a new quiet, as 'Not ready' does, and no act is filed for it.
            return 'answered' if handoff_refresh.names_handoff(reply.body) else 'not-ready'
    return None


def _act_answer(runtime, request, now) -> str | None:
    """The outcome the exact filed act's own answer gives (request_queue's .done), read only where no use was saved:
    the act's checks refuse before they save one. The receipt and the answer are both files, so a restarted service
    reads the same request's answer. None while the act waits or for a start, which its use decides. An act that is
    neither waiting nor answered well past the act's own bound (a service that stopped between the receipt and the
    filing) is unknown, and never filed again."""
    name = request.get('act')
    if not isinstance(name, str) or not name:
        return None
    folder = runtime / 'requests'
    try:
        text = (folder / f'{name}.done').read_text()
    except FileNotFoundError:
        try:
            filed = datetime.fromisoformat(request['filed'])
        except (KeyError, TypeError, ValueError):
            return None
        if any(os.path.lexists(folder / f'{name}{suffix}') for suffix in ('.json', '.claimed')) or now - filed < LOST:
            return None
        return 'unknown'
    except (OSError, UnicodeDecodeError):
        return None
    if text.startswith('refused:'):
        return 'stale' if 'its handoff is stale' in text else 'refused'
    if text.startswith('failed:'):
        return 'failed'
    if text.startswith('unknown:'):
        return 'unknown'
    return None


def _starting(runtime, order_id) -> bool:
    from . import handoff_refresh
    return any(use.get('order') == order_id and use.get('phase') == 'starting'
               for use in handoff_refresh.records(runtime))


def _used(runtime, order_id) -> bool:
    from . import handoff_refresh
    return any(use.get('order') == order_id for use in handoff_refresh.records(runtime))


def _refusal(runtime, request, name) -> str | None:
    """The reason the act's own answer gave for a refusal, in its fixed words, or None."""
    try:
        text = (runtime / 'requests' / f"{request.get('act')}.done").read_text().strip()
    except (OSError, UnicodeDecodeError, TypeError):
        return None
    head, tail = f'refused: {name}: ', '; nothing was ended'
    if not text.startswith(head) or tail not in text:
        return None
    why = text[len(head):text.index(tail)]
    asked = f"not started fresh on request {request['id']}: "
    return why[len(asked):] if why.startswith(asked) else why


def _stopped(auto, seat, reason):
    """Where the ship stops asking: the desk is told once, in the agreed line ('SEAT stayed on its current
    conversation: REASON. Nothing is tried again by itself.'), after the admission (tell). The status line keeps the
    reason for as long as it lasts, from the journal."""
    if auto.get('told'):
        return None
    auto['told'] = True  # saved with the journal before the notice: told once, never again
    from .handoff_refresh import stayed_line
    return ('tell', stayed_line(seat.name, reason))


def tell(seat, text) -> None:
    """The one notice to the desk that the ship stopped asking this seat."""
    from . import handoff_refresh
    desks = [name for name, spec in seat.ship.seats.items() if spec.role == 'desk']
    if len(desks) == 1:
        handoff_refresh._tell(post.Store(seat.ship.runtime), desks[0], text)


SETTLED = ('done', 'refused', 'failed', 'unknown')  # the phases of a use record that keep an act's outcome


def retire_answers(seat, data) -> None:
    """Each filed act's answer, once its outcome is kept where a restart reads it again: in the receipt as saved
    (a refusal by the act's checks, which saved no use), or in the act's own use record (a start, a refusal, a failure
    or an unknown outcome). The ship is the act's only client, so it retires the answer through the request queue
    (request_queue.retire_answer), only once the act's own request is no longer open: no 'an answer file remains'
    line then stands for it. The acts a proved successor's journal carried (carried) have no receipt any more: each
    is retired, by the name it was filed under, only once its own use record keeps its outcome. Called after the
    journal is saved; never raises."""
    from . import handoff_refresh, request_queue
    auto = data.get('auto')
    requests = auto['requests'] if isinstance(auto, dict) and isinstance(auto.get('requests'), list) else []
    acts = data.get('auto_acts') if isinstance(data.get('auto_acts'), list) else []
    if not requests and not acts:
        return
    try:
        runtime = seat.ship.runtime
        folder = runtime / 'requests'
        kept = {use.get('order'): use.get('phase') for use in handoff_refresh.records(runtime)}
        for request in requests:
            name = request.get('act') if isinstance(request, dict) else None
            if not isinstance(name, str) or not name:
                continue
            if request.get('outcome') in (None, 'answered') and kept.get(request.get('id')) not in SETTLED:
                continue  # its outcome is in neither: the answer is still the only place it is kept
            request_queue.retire_answer(folder / f'{name}.json')  # kept while the act's own request is open
        for act in acts:
            name = act.get('act') if isinstance(act, dict) else None
            if isinstance(name, str) and name and kept.get(act.get('id')) in SETTLED:
                request_queue.retire_answer(folder / f'{name}.json')
    except Exception:
        return  # kept, and listed by qd status while it is recent


def carried(runtime, data) -> list[dict]:
    """The filed acts of a journal that a proved fresh successor replaces (compaction.observe), each by its request
    id and the name it was filed under, so that retire_answers still retires each answer once the act's use record
    keeps its outcome: the successful start that proved the successor among them. Only those whose request or answer
    still lies in the queue are carried. Never raises."""
    auto = data.get('auto')
    requests = auto['requests'] if isinstance(auto, dict) and isinstance(auto.get('requests'), list) else []
    earlier = data.get('auto_acts') if isinstance(data.get('auto_acts'), list) else []
    folder = runtime / 'requests'
    acts = []
    for item in [*earlier, *requests]:
        name = item.get('act') if isinstance(item, dict) else None
        order = item.get('id') if isinstance(item, dict) else None
        if not isinstance(name, str) or not name or not isinstance(order, str) or '/' in name:
            continue
        try:
            waiting = any(os.path.lexists(folder / f'{name}{suffix}') for suffix in ('.json', '.claimed', '.done'))
        except (OSError, ValueError):
            waiting = True
        if waiting and dict(id=order, act=name) not in acts:
            acts.append(dict(id=order, act=name))
    return acts


def last_allowed(runtime, name, order_id) -> bool | None:
    """Whether ORDER is the last request the ship makes of this seat in its current receipt (LIMIT): its act's stale
    refusal then spends the allowance. None where the journal cannot be read or its receipt does not list ORDER."""
    from . import compaction
    try:
        auto = (compaction.load(runtime, name) or {}).get('auto')
        ids = [request.get('id') for request in auto['requests']]
        return ids.index(order_id) + 1 >= LIMIT
    except Exception:
        return None


def act_name(data, order_id) -> str | None:
    """The request file name the receipt chose for this request's act, before it was filed."""
    auto = data.get('auto') if isinstance(data.get('auto'), dict) else {}
    return next((request.get('act') for request in auto.get('requests', ()) if request.get('id') == order_id), None)


def step(seat, data, reading, *, now=None, store=None) -> tuple[str, str] | None:
    """One look, under the seat's post admission inside the compactions duty, at or past the mark.

    Saves the receipt in ``data`` (the caller saves the journal) and returns at most one act for after the
    admission: ('publish', None) is done here already; ('file', ORDER) asks the caller to file the refresh request
    for ORDER through the service's request path; ('tell', TEXT) asks it to tell the desk, once, that it stops asking. Never raises for a seat it does not ask."""
    from . import compaction
    now = now or datetime.now(timezone.utc)
    runtime = seat.ship.runtime
    store = store or post.Store(runtime)
    auto = receipt(data)
    if data.get('request') or data.get('ready') or data.get('transition'):
        # A manual compaction protocol or a claimed transition is its own owner's to settle first.
        auto['state'] = 'held'
        data['reason'] = 'a manual fresh-start protocol is open; it is settled before the ship asks'
        return None
    requests = auto['requests']
    last = requests[-1] if requests else None
    if last is not None and last.get('outcome') in (None, 'answered'):
        outcome = _outcome(runtime, store, seat, last, now)
        if outcome is not None and outcome != last.get('outcome'):
            last['outcome'] = outcome
            last['settled_at'] = now.isoformat()
        if last.get('outcome') == 'answered' and last.get('filed') is None:
            return _file_if_quiet(seat, data, auto, last, reading, now)
        if last.get('outcome') == 'answered':  # filed: its act waits, or its start is under way
            under_way = 'under way' if _starting(runtime, last['id']) else 'filed'
            data['reason'] = (f"its handoff is posted; its fresh start is {under_way} "
                              f"(request {post.short_of(last['id'])})")
            return None
        if last.get('outcome') is None:
            data['reason'] = f"asked for its handoff (request {post.short_of(last['id'])}); waiting for its reply"
            return None
    if last is not None and last.get('outcome') not in ('stale', 'not-ready'):
        data['reason'] = {
            'done': 'started fresh on its handoff',
            'refused': f'its fresh start was refused. {NO_RETRY}',
            'failed': f'its fresh start failed. {NO_RETRY}',
            'unknown': f'the outcome of its fresh start is unknown; check its state before it is started again',
        }.get(last.get('outcome'), 'settled')
        if last.get('outcome') in ('refused', 'unknown') and not _used(runtime, last['id']):
            # No act told the desk: its checks refused it before a use was saved, or it was lost before it was filed.
            return _stopped(auto, seat, _refusal(runtime, last, seat.name) or {
                'refused': 'its fresh start was refused',
                'unknown': 'the outcome of its fresh start is unknown; check its state before it is started again',
            }[last['outcome']])
        return None
    if len(requests) >= LIMIT:
        auto['state'] = 'capped'
        data['reason'] = CAP_STALE if all(request.get('outcome') == 'stale' for request in requests) else CAP
        if last is not None and last.get('outcome') == 'stale' and _used(runtime, last['id']):
            auto['told'] = True  # its act told the desk that the allowance is spent (handoff_refresh.stayed_line)
            return None
        return _stopped(auto, seat, data['reason'])
    span, unknown, last_input = quiet(seat, now)
    if span is None:
        auto['state'] = 'quiet-unknown'
        data['reason'] = QUIET_UNKNOWN.format(reason=unknown)
        return None
    from .person_quiet import QUIET
    since = datetime.fromisoformat(last['settled_at']) if last is not None and last.get('settled_at') else None
    if span < QUIET or (since is not None and last_input is not None and last_input < since and now - since < QUIET):
        # A second request needs a NEW quiet interval, begun after the first went stale.
        auto['state'] = 'waiting-quiet'
        data['reason'] = 'waiting for twenty minutes of quiet before asking for its handoff'
        return None
    from .handoff_refresh import SUBJECT, request_text
    message = store.prepare('order', post.SHIP, seat.name, request_text(True), subject=SUBJECT)
    requests.append(dict(id=message.id, message=message.to_json(), at=now.isoformat(), outcome=None, filed=None,
                         count=data.get('count')))
    data['protocol_requests'].append(message.id)
    data['intents'].append(message.to_json())
    auto['state'] = 'asked'
    data['reason'] = f'asked for its handoff (request {post.short_of(message.id)})'
    compaction.save(runtime, seat.name, data)  # its id and message saved before it is published
    compaction.publish(runtime, message.to_json(), name=seat.name, data=data)
    return ('publish', None)


def _file_if_quiet(seat, data, auto, request, reading, now):
    """At a natural break, with the person still quiet, the one refresh act for this request is filed."""
    try:  # a natural break: the seat's record shows its turn ended; the act refuses an open turn for good
        record = seat.record()
        turn_open = seat.harness.state(record).turn_open if record is not None else None
    except Exception:
        turn_open = None
    if turn_open is not False:
        data['reason'] = 'its handoff is posted; waiting for a natural break before its fresh start'
        return None
    span, unknown, _ = quiet(seat, now)
    from .person_quiet import QUIET
    if span is None:
        data['reason'] = QUIET_UNKNOWN.format(reason=unknown)
        return None
    if span < QUIET:
        data['reason'] = 'its handoff is posted; waiting for twenty minutes of quiet before its fresh start'
        return None
    request['filed'] = now.isoformat()  # saved before the request is filed: it is filed once, never again
    # Its file's name too, so the act's own answer can be read where the act saved no use (a refusal by its checks).
    request['act'] = f"{now.astimezone(timezone.utc):%H%M%S}-refresh-{request['id'].rsplit('-', 1)[1]}"
    data['reason'] = f"its handoff is posted; its fresh start is filed (request {post.short_of(request['id'])})"
    return ('file', request['id'])


def file(seat, order_id: str, count, *, name=None) -> None:
    """The one refresh act's request, as qd refresh files it: kind refresh, reason compactions, asked by the ship;
    under the name its receipt chose (act_name), so its answer is found again."""
    from . import request_queue
    request_queue.enqueue(seat.ship.runtime, 'refresh', dict(seat=seat.name, order=order_id, why='compactions',
                                                             asker=post.SHIP, count=count), name=name)


CONFIRM_BYTES = 8 * 1024 * 1024  # a successor's record is read for its handoff only while it is this small


def confirm(seat) -> None:
    """For a refresh of this seat that started (phase done, not yet confirmed): once the successor's own record holds
    its handoff's id, the use says so, the desk is told 'received its handoff' (the status line, for the desk's own
    start), and nothing else changes. Never raises: an unreadable or larger record leaves 'not yet confirmed'."""
    from . import handoff_refresh
    runtime = seat.ship.runtime
    try:
        uses = [use for use in handoff_refresh.records(runtime)
                if use.get('seat') == seat.name and use.get('phase') == 'done' and not use.get('confirmed')]
        if not uses:
            return
        launched = seat.launched()
        record = seat.record()
        if launched is None or record is None or record.stat().st_size > CONFIRM_BYTES:
            return
        text = record.read_text(errors='replace')
        desks = [name for name, spec in seat.ship.seats.items() if spec.role == 'desk']
        for use in uses:
            if datetime.fromisoformat(launched.at) < datetime.fromisoformat(use['at']) or use['handoff'] not in text:
                continue
            line = handoff_refresh.started_received(seat.name, handoff_refresh.start_of(use), post.now())
            use['confirmed'] = True
            use['notices'] = [*(use.get('notices') or []), line]
            handoff_refresh._save(runtime, use)
            if desks and seat.name not in desks:
                handoff_refresh._tell(post.Store(runtime), desks[0], f"{line} (request {use['order']})")
    except Exception:
        return
