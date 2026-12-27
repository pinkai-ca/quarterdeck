"""Read an immutable post thread, from its first message through every reply."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import heapq
import shlex

from . import post
from .post_output import Budget, TOOL_OUTPUT
from .ship import ShipError

INDEXED_LAUNCH_DETAIL = 'indexed at launch; body not confirmed read'
# law: context-is-cache -- a thread is printed whole as far as the reader sent or received it
NOT_YOURS = 'in this thread; you neither sent nor received it, so its words are not shown'
NOT_SHOWN = 'an ancestor in this thread that your view of the post does not hold: not shown, named by its id alone'
CONTINUATION_LABEL = ('a recovery continuation for an earlier conversation of this seat; '
                      'it is not addressed to this conversation')


@dataclass(frozen=True)
class Thread:
    root: str
    requested: str
    messages: tuple[post.Message, ...]  # those the reader sent or received, a refused one as its notice
    others: tuple[str, ...] = ()  # '<kind> <id>' of the thread's other messages: that they exist, nothing more
    continuations: tuple[str, ...] = ()  # delivered recovery continuations among messages, labelled when printed
    forwards: tuple[str, ...] = ()
    readable: tuple[str, ...] = ()  # incoming non-obligations whose complete bodies this snapshot contains
    settled: tuple[tuple[str, str], ...] = ()  # immutable notice history, never a read receipt
    unshown: tuple[str, ...] = ()  # in a jailed view, the ancestor the view lacks: named by id, nothing more


def party(message: post.Message, seat: str) -> bool:
    """The reader sent or received this message: only then are its words the reader's to read."""
    return seat in (message.to, message.sender)


def continuation_texts() -> frozenset[str]:
    """The fixed texts a thinking recovery posts as its continuation report."""
    from .harness import opencode_thinking, pi_thinking
    return frozenset({pi_thinking.Client.continuation, opencode_thinking.Client.continuation})


def delivered_continuations(store: post.Store, reader: str, messages) -> tuple[str, ...]:
    """Recovery continuations already delivered to this seat: they continued a conversation it may no longer have."""
    texts = continuation_texts()
    candidates = [m for m in messages if m.sender == post.SHIP and m.kind == 'report' and m.to == reader
                  and m.body in texts]
    if not candidates:
        return ()
    attempts = post.Attempts(store.dir.parent.parent)
    return tuple(m.id for m in candidates
                 if any(a.seat == reader and a.result in ('delivered', 'watch') for a in attempts.for_message(m.id)))


@dataclass(frozen=True)
class IndexRow:
    id: str
    kind: str
    sender: str
    subject: str | None
    due: str | None
    amendments: tuple[str, ...]
    notice: str | None = None
    active: tuple[str, ...] = ()
    awaiting: tuple[str, ...] = ()
    withheld: tuple[str, ...] = ()
    settled: tuple[str, ...] = ()
    timer: str | None = field(default=None, metadata={"omit_if_none": True})


def _descends(message: post.Message, anchors: set[str], by_id: dict[str, post.Message]) -> bool:
    """Whether one of ``anchors`` is among the message's ancestors, by re at any depth (never the message itself)."""
    seen, current = set(), message
    while current.re and current.re not in seen:
        if current.re in anchors:
            return True
        seen.add(current.re)
        current = by_id.get(current.re)
        if current is None:
            return False
    return False


def index_rows(store: post.Store, roots: tuple[post.Message, ...],
               incoming: tuple[post.Message, ...], withheld: frozenset[str],
               sent: tuple[post.Message, ...] = (), seat: str | None = None) -> tuple[IndexRow, ...]:
    """Metadata only. Callers supply their existing open/unread inventory and exclusions.

    A row's amendments are the messages that amend its open messages: those descending, by re at any depth, from one
    of its active or awaiting messages. With ``seat``, each row's amendments, active, waiting and withheld lists hold
    only messages that seat sent or received, and a root it neither sent nor received gives no subject."""
    by_id = {message.id: message for message in store.all()}
    settled = store.settled_notices(seat) if seat is not None else {}
    # Whose sender was told, as each refused message's own addressee's refusal journal holds it.
    told = frozenset().union(*(post._told(store, to) for to in {by_id[i].to for i in withheld if i in by_id}))
    sender_seat = post._sender_seat(store) if withheld else None

    root_for: dict[str, str] = {}

    def root_of(message: post.Message) -> str:
        current, trail, seen = message, [], set()
        while current.id not in root_for:
            if current.id in seen:
                raise ShipError('thread ancestry has a cycle; inspect the immutable posts')
            seen.add(current.id)
            trail.append(current.id)
            if not current.re:
                break
            if current.re not in by_id:
                raise ShipError(f'thread ancestry is incomplete: missing {current.re}; inspect the immutable posts')
            current = by_id[current.re]
        identifier = root_for.get(current.id, current.id)
        root_for.update((value, identifier) for value in trail)
        return identifier

    eligible = {message.id for message in (*roots, *incoming, *sent) if message.id not in settled}
    selected_roots = {root_of(by_id[identifier]) for identifier in eligible}
    active_ids = {message.id for message in (*roots, *incoming) if message.id not in settled}
    grouped: dict[str, list[post.Message]] = {identifier: [] for identifier in selected_roots}
    for message in by_id.values():
        try:
            identifier = root_of(message)
        except ShipError:
            continue  # malformed unrelated history cannot hold this seat's index
        if identifier in grouped:
            grouped[identifier].append(message)
    rows = []
    for root in sorted((by_id[identifier] for identifier in selected_roots), key=lambda message: (message.at, message.id)):
        members = grouped[root.id] if seat is None else [m for m in grouped[root.id] if party(m, seat)]
        shown = post._shown(root, withheld, told, sender_seat)
        visible = seat is None or party(root, seat)
        subject = shown.subject if visible else None
        open_here = {message.id for message in members if message.id in active_ids}
        open_here |= {message.id for message in sent if root_for[message.id] == root.id}
        # What amends the line's open messages: the seat's messages that descend, at any depth, from one of them. A
        # reply to the root counts only where the root is itself open; the rest of the thread is qd thread's to print.
        amendments = tuple(message.id for message in members
                           if message.id != root.id and _descends(message, open_here, by_id))
        waiting = tuple(f'{message.id}: sent, awaiting {message.to}' for message in sent
                        if root_for[message.id] == root.id)
        hidden = tuple(message.id for message in members if message.id in withheld)
        notice = post._shown(by_id[hidden[0]], withheld, told, sender_seat).body if hidden else None
        rows.append(IndexRow(root.id, root.kind, root.sender, subject, root.due, amendments,
                             notice,
                             tuple(message.id for message in members if message.id in active_ids), waiting,
                             hidden, tuple(f'{message.id}: {settled[message.id]}'
                                           for message in members if message.id in settled),
                             timer=shown.timer if visible else None))
    return tuple(rows)


def whole(store: post.Store, reference: str, reader: str) -> Thread:
    """One read-only snapshot; missing ancestry or a cycle is explicit, never omitted.

    Inside a jailed seat's view of the post, the store holds only the messages the seat sent or received, so an
    ancestor it was never party to is not there: the thread is then printed from the messages under the nearest
    ancestor the view lacks, and that ancestor is named as not shown, by its id alone. Outside a view a missing
    ancestor is still refused."""
    return from_messages(store, store.get(reference), store.all(), reader)


def from_messages(store, requested, messages, reader, *, settled=None) -> Thread:
    """Present a complete thread and any proved settlement supplied by the reader."""
    by_id = {message.id: message for message in messages}
    root = requested
    visited: set[str] = set()
    unshown: tuple[str, ...] = ()
    while root.re:
        if root.id in visited:
            raise ShipError('thread ancestry has a cycle; inspect the immutable posts')
        visited.add(root.id)
        if root.re not in by_id:
            if post._in_view(store) is None:
                raise ShipError(f'thread ancestry is incomplete: missing {root.re}; inspect the immutable posts')
            unshown = (root.re,)  # law: context-is-cache -- as far as the seat sent or received it
            break
        root = by_id[root.re]
    children: dict[str, list[str]] = {}
    for message in messages:
        if message.re:
            children.setdefault(message.re, []).append(message.id)
    included, ordered = set(), []
    # Under an ancestor the view lacks, every message of the seat's that answers it directly starts the thread.
    starts = [by_id[child] for child in children.get(unshown[0], ())] if unshown else [root]
    waiting = [(message.at, message.id) for message in starts]
    heapq.heapify(waiting)
    while waiting:
        _, identifier = heapq.heappop(waiting)
        if identifier not in included:
            included.add(identifier)
            ordered.append(by_id[identifier])
            for child in children.get(identifier, ()):
                heapq.heappush(waiting, (by_id[child].at, child))
    withheld = post._withheld(store, reader)
    told = post._told(store, reader)
    sender_seat = post._sender_seat(store) if withheld else None
    mine = [message for message in ordered if party(message, reader)]
    others = tuple(f'{message.kind} {message.id}' for message in ordered if not party(message, reader))
    shown = tuple(post._shown(message, withheld, told, sender_seat) for message in mine)
    visible = [message for message, masked in zip(mine, shown) if masked is message]  # a refused one stays its notice
    from .forward_post import recorded
    forwards = []
    for message in mine:
        route = recorded(store.dir.parent.parent, message.id)
        if route:
            forwards.append(f"{message.short}: {route['from']} forwarded to {route['to']}")
    readable = tuple(message.id for message in visible
                     if message.to == reader and not message.obligation and message.kind != 'ack')
    if settled is None:
        settled = store.settled_notices(reader)
    return Thread(unshown[0] if unshown else root.id, requested.id, shown, others,
                  delivered_continuations(store, reader, visible), tuple(forwards), readable,
                  tuple((message.id, settled[message.id]) for message in mine if message.id in settled), unshown)


def render(thread: Thread) -> str:
    # law: context-is-cache -- one command prints the thread whole, as far as the seat sent or received it
    head = f'qd > thread {thread.root}: {len(thread.messages)} messages; read whole before acting on any message in it'
    if thread.others:
        head += f'; {len(thread.others)} more in it, named below by id only'
    parts = [head + '\n']
    parts += [f'qd > {ancestor} {NOT_SHOWN}\n' for ancestor in thread.unshown]
    parts += [f'qd > {route}\n' for route in thread.forwards]
    settled = dict(thread.settled)
    for message in thread.messages:
        if message.id in settled:
            parts.append(f'qd > {message.short}: {settled[message.id]} · received history\n')
        if message.id in thread.continuations:
            parts.append(CONTINUATION_LABEL + '\n')
        parts.append(post.typed([message], whole=True))
    parts += [f'qd > {other} {NOT_YOURS}\n' for other in thread.others]
    return ''.join(parts) + f'qd > end of thread {thread.root}\n'


@dataclass(frozen=True)
class Part:
    number: int
    total: int
    snapshot: str
    text: str


def read_part(thread: Thread, command: list[str], *, number: int | None = None,
              snapshot: str | None = None, ship_name: str | None = None) -> Part | None:
    """One bounded tool result. The numbered payloads reproduce ordinary stdout byte for byte."""
    document = (render(thread) + '\n').encode('utf-8')  # output.emit's newline is part of the ordinary result
    note = f' (default ship: {ship_name})' if ship_name else ''
    if number is None and TOOL_OUTPUT.fits(document + note.encode('utf-8')):
        return None
    number = 1 if number is None else number
    def heading(current: int, total: int, size: int, digest: str, *, next_part: bool) -> str:
        text = (f'qd > thread {thread.root} · message {thread.requested} · part {current}/{total} · '
                f'{size} UTF-8 payload bytes\n')
        if next_part:
            following = shlex.join([*command, '--part', str(current + 1), '--snapshot', digest])
            text += f'qd > next: {following}\n'
        return text

    def ending(current: int, total: int) -> str:
        # A shell tool may trim final newlines. Its framing can only trim the notice after the payload.
        return f'\nqd > end of part {current}/{total}'

    # At most one part per byte. Reserve all headings, separators, and the emitter's possible default-ship note.
    maximum = len(document)
    overhead = (heading(maximum, maximum, TOOL_OUTPUT.bytes, '0' * 64, next_part=True)
                + ending(maximum, maximum) + note + '\n').encode('utf-8')
    room = Budget(TOOL_OUTPUT.bytes - len(overhead), TOOL_OUTPUT.lines - overhead.count(b'\n'))
    if room.bytes < 4 or room.lines < 1:
        raise ShipError('thread part command is too long for a bounded reading')
    chunks = room.split(document)
    fingerprint = hashlib.sha256(document)
    # Partition boundaries and readable ids can change independently of the rendered text.
    fingerprint.update(b'\0' + repr((tuple(map(len, chunks)), thread.readable)).encode('utf-8'))
    digest = fingerprint.hexdigest()
    if snapshot is not None and snapshot != digest:
        restart = shlex.join([*command, '--part', '1'])
        raise ShipError(f'thread {thread.root} changed; read it from part 1 again with {restart}')
    if not 1 <= number <= len(chunks):
        raise ShipError(f'thread {thread.root} has {len(chunks)} parts; use a part number from 1 to {len(chunks)}')
    payload = chunks[number - 1]
    text = (heading(number, len(chunks), len(payload), digest, next_part=number < len(chunks))
            + payload.decode('utf-8') + ending(number, len(chunks)))
    return Part(number, len(chunks), digest, text)

