"""Reuse inboxes from one complete, stable post reading and output pass."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import stat
import time

from . import fleet_post, forward_post, post, post_dir, post_notices, trusted_files
from .service_timing import InboxReplacement
from .ship import ShipError


FULL_INTERVAL = 600  # seconds between complete inbox renders
PROJECTION_DIRECTORIES = ('imports', 'addressed', 'forwarded')


@dataclass(frozen=True)
class Stamp:
    ancestors: tuple
    file: tuple | None
    changed: int

    def aged(self, started):
        return self.changed + post.POST_TIMESTAMP_TICK_NS < started


class Observation:
    """Read each ancestor once. A new observation never reuses these stats."""

    def __init__(self, root):
        self.root = root
        self.seen = {}

    def stamp(self, path, *, directory=False):
        if path not in self.seen:
            self.seen[path] = self.read(path, directory)
        return self.seen[path]

    def read(self, path, directory):
        parents, changed = (), 0
        if path != self.root:
            if path == path.parent:
                raise ValueError('inbox input is outside the ship')
            parent = self.stamp(path.parent, directory=True)
            if parent.file is None:
                return parent
            parents, changed = (*parent.ancestors, parent.file[:3]), parent.changed
        try:
            info = path.lstat()
        except FileNotFoundError:
            return Stamp(parents, None, changed)
        matches = stat.S_ISDIR if directory else stat.S_ISREG
        if not matches(info.st_mode):
            raise ValueError('unexpected inbox input type')
        return Stamp(parents, (info.st_dev, info.st_ino, info.st_mode,
                               info.st_size, info.st_mtime_ns, info.st_ctime_ns),
                     max(info.st_mtime_ns, info.st_ctime_ns))


@dataclass(frozen=True)
class Inputs:
    roles: dict
    projection: tuple
    messages: Stamp
    refusals: dict
    folder: Stamp
    outputs: dict

    def aged(self, started):
        return all(item.aged(started) for item in (
            *self.projection, self.messages, *self.refusals.values(), self.folder, *self.outputs.values()))


def projection(runtime, observe=None):
    """The projection's own inputs, each with its ancestors and age: the ship file, the post's import, addressed
    and forwarded folders, and the journals of declared routes. The service's kept store inventory reads these
    alone (post._Inventory)."""
    observe = Observation(runtime.parent) if observe is None else observe
    # Forward declarations can reserve an undeclared old address's handoff too.
    journals = sorted(forward_post.declared(runtime))
    return (
        observe.stamp(runtime.parent / 'ship.toml'),
        *(observe.stamp(runtime / 'post' / name, directory=True) for name in PROJECTION_DIRECTORIES),
        *(observe.stamp(trusted_files.path(runtime, name, trusted_files.COMPACTION)) for name in journals),
    )


def inputs(service):
    runtime = service.runtime
    observe = Observation(runtime.parent)
    roles = {name: getattr(spec, 'role', None) for name, spec in service.ship.seats.items()}
    projection_inputs = projection(runtime, observe)
    folder = runtime / 'post' / 'inbox'
    return Inputs(roles, projection_inputs, observe.stamp(service.store.dir, directory=True),
                  {name: observe.stamp(trusted_files.path(runtime, name, trusted_files.REFUSAL)) for name in roles},
                  observe.stamp(folder, directory=True),
                  {name: observe.stamp(folder / f'{name}.md') for name in roles})


@dataclass(frozen=True)
class Certificate:
    inputs: Inputs
    started: int
    clock: datetime
    inventory: dict
    deadlines: dict
    dependent: frozenset

    def usable(self, current, started, clock):
        return (self.inputs.roles == current.roles and self.inputs.projection == current.projection
                and self.started <= started and self.clock <= clock and current.aged(started)
                and all(clock < deadline for deadline in self.deadlines.values())
                and same_place(self.inputs.messages, current.messages)
                and same_place(self.inputs.folder, current.folder)
                and all(refusal_parent_kept(self.inputs.refusals[name], stamp)
                        for name, stamp in current.refusals.items()))


def same_place(old, new):
    return old.ancestors == new.ancestors and (old.file or ())[:3] == (new.file or ())[:3]


def refusal_parent_kept(old, new):
    # A first refusal may create a previously absent directory. Existing
    # ancestors still have to keep their identity.
    return (old.ancestors == new.ancestors
            or old.file is None and new.ancestors[:len(old.ancestors)] == old.ancestors)


def proved_inventory(store):
    try:
        messages = store.proved_inventory()
        if messages is not None:
            inventory = {message.id: message for message in messages}
            if len(inventory) == len(messages):
                return inventory
    except (OSError, ValueError, TypeError, ShipError):
        pass  # the ordinary renderer handles the reading and its failure
    return None


def affected(runtime, before, after):
    """An ordinary append changes its recipient and can close a different seat's work."""
    if any(after.get(identifier) != message for identifier, message in before.items()):
        # Removal or replacement can affect both the old and the new projection.
        return None
    names = set()
    local = fleet_post.unrouted(runtime)

    def include(message):
        if local(message.id) or not fleet_post.context_only(runtime, message.id):
            names.add(message.to)

    for identifier in after.keys() - before.keys():
        message = after[identifier]
        include(message)
        parent = after.get(message.re)
        if parent is not None and ((parent.kind, message.kind) == ('question', 'answer')
                                   or (parent.kind, message.kind) == ('order', 'report')
                                   and message.sender == parent.to):
            include(parent)
    return names


def replacement_cause(prior, before, started):
    """Classify a replacement already made, using only the projection that decided it."""
    if before is None:
        return InboxReplacement.UNKNOWN
    if not all(item.aged(started) for item in before.projection):
        return InboxReplacement.YOUNG
    if prior is None:
        return InboxReplacement.COLD
    roles, previous = prior
    if roles != before.roles or len(previous) != len(before.projection):
        return InboxReplacement.UNKNOWN

    # The declaration precedes the directories, then come the journal files.
    # A real directory change wins over a file change. Either rules out
    # attributing the replacement solely to an absent directory's parent time.
    cause = InboxReplacement.UNKNOWN
    for index, (old, new) in enumerate(zip(previous, before.projection)):
        if old == new:
            continue
        if old.ancestors != new.ancestors:
            return InboxReplacement.DIRECTORY
        if 1 <= index <= len(PROJECTION_DIRECTORIES):
            if old.file is not None or new.file is not None:
                return InboxReplacement.DIRECTORY
            if cause is InboxReplacement.UNKNOWN:
                cause = InboxReplacement.ABSENT_DIRECTORY_TIME
        else:
            cause = InboxReplacement.FILE
    return cause


def refresh(service, sample):
    monotonic = time.monotonic()
    started, clock = time.time_ns(), post.now()
    previous = getattr(service, 'inbox_certificate', None)
    service.inbox_certificate = None  # exceptions and partial passes certify nothing
    try:
        before = inputs(service)
    except (OSError, ValueError, ShipError):
        before = None
    projection = (before.roles, before.projection) if before is not None else None
    prior_projection = getattr(service, 'inbox_projection', None)
    service.inbox_projection = None
    if (projection != prior_projection or before is None
            or not all(item.aged(started) for item in before.projection)):
        old, factory = service.store, getattr(service, 'new_store', None)
        service.store = factory() if callable(factory) else post.Store(service.runtime)
        close = getattr(old, 'close', None)
        if close is not None and old is not service.store:
            close()  # a replaced store's kept inventory, if any, ends with its watch
        sample.replacement = replacement_cause(prior_projection, before, started)

    reuse = (monotonic < getattr(service, 'inbox_full_due', 0)
             and previous is not None and before is not None and previous.usable(before, started, clock))
    if reuse and before == previous.inputs and not previous.dependent:
        service.inbox_projection = projection
        service.inbox_certificate = previous
        return

    store = service.store
    with post.reading_pass(store=store, delivery_candidates=True, fresh=True, on_body_read=sample.body_read):
        context = post.InboxContext(store)
        if reuse and before.messages == previous.inputs.messages:
            inventory = previous.inventory
        else:
            inventory = proved_inventory(store) if before is not None else None
        names = set(service.ship.seats)
        if reuse and inventory is not None:
            try:
                changed = (set() if inventory is previous.inventory
                           else affected(service.runtime, previous.inventory, inventory))
            except (OSError, ValueError, TypeError, ShipError):
                changed = None
            if changed is not None:
                names = ((changed | previous.dependent) & names) | {
                    name for name in names if before.refusals[name].file != previous.inputs.refusals[name].file
                    or before.outputs[name] != previous.inputs.outputs[name]}
                if any(context.refused(name)[0] is None for name in names):
                    names = set(service.ship.seats)
        rendered = render_seats(service, store, names, context, clock - post.INBOX_TAIL_AGE)
    if not rendered.succeeded or before is None:
        return
    try:
        after = inputs(service)
        finished, end_clock = time.time_ns(), post.now()
        if (projection == (after.roles, after.projection) and started <= finished
                and all(item.aged(started) for item in after.projection)):
            service.inbox_projection = projection
        if (inventory is None or not rendered.complete or clock > end_clock or started > finished
                or not after.aged(started) or before.messages != after.messages
                or before.refusals != after.refusals or projection != (after.roles, after.projection)
                or not checked_outputs(service, before, after, rendered.written)):
            return
    except (OSError, ValueError, ShipError):
        return
    deadlines = ({name: deadline for name, deadline in previous.deadlines.items() if name not in names}
                 if reuse else {})
    deadlines.update(rendered.deadlines)
    if all(end_clock < deadline for deadline in deadlines.values()):
        service.inbox_certificate = Certificate(after, started, clock, inventory, deadlines,
                                                frozenset(rendered.dependent))
        if names == service.ship.seats.keys():
            service.inbox_full_due = monotonic + FULL_INTERVAL


def checked_outputs(service, before, after, written):
    if not same_place(before.folder, after.folder) or (not written and before.folder != after.folder):
        return False
    if any(before.outputs[name] != stamp for name, stamp in after.outputs.items() if name not in written):
        return False
    if not written:
        return True
    # A changed output stamp is expected after our write. Prove its bytes
    # under that stamp before accepting it, since another writer may have won.
    folder = service.runtime / 'post' / 'inbox'
    check = Observation(service.runtime.parent)
    return all(post_dir.read_text(folder / f'{name}.md') == text
               and check.stamp(folder / f'{name}.md') == after.outputs[name]
               for name, text in written.items())


@dataclass
class Rendered:
    succeeded: bool = True
    complete: bool = True
    deadlines: dict = field(default_factory=dict)
    dependent: set = field(default_factory=set)
    written: dict = field(default_factory=dict)


def render(service):
    store = service.store
    with post.reading_pass(store=store):
        return render_pass(service, store)


def render_pass(service, store):
    rendered = render_seats(service, store, service.ship.seats, post.InboxContext(store),
                             post.now() - post.INBOX_TAIL_AGE)
    return rendered.succeeded, min(rendered.deadlines.values(), default=None)


def render_seats(service, store, names, context, cutoff):
    rendered = Rendered()
    for name, spec in service.ship.seats.items():
        if name not in names:
            continue
        if getattr(service, '_accounting_tick', False) is True:
            service.mail_checkpoint('inboxes')
        try:
            hand = getattr(spec, 'role', None) == 'hand'
            data = post.inbox_reading(store, name, recent=True, open_only=hand, context=context,
                                      received_cutoff=cutoff)
            text = post.render_inbox_reading(data)
            if data['received']:
                # The cutoff excludes strictly older entries, not equal ones.
                oldest = data['received'][-1]
                rendered.deadlines[name] = oldest.at + post.INBOX_TAIL_AGE + timedelta(microseconds=1)
            if post.write_inbox(service.runtime, name, text)[1]:
                rendered.written[name] = text
            withheld, told = context.refused(name)
            if withheld is None:
                rendered.complete = False
            elif external_evidence(store.for_seat(name), withheld - told, hand=hand, cutoff=cutoff):
                rendered.dependent.add(name)
        except ShipError as error:
            rendered.succeeded = False
            service.log('error', step='inbox', seat=name, error=str(error))
    return rendered


def external_evidence(messages, untold, *, hand, cutoff):
    """These notices may depend on a launch, retained join, request, group or peer declaration."""
    for message in messages:
        if message.id in untold and '@' in message.sender:
            return True
        # A label can change whether a recent notice fits the byte cap, so
        # consider every report in the age window, including the omitted ones.
        if not hand and message.sender == post.SHIP and message.kind == 'report' and message.at >= cutoff:
            if message.re or post_notices.notice_class(message) or post_notices.held_request(message):
                return True
    return False
