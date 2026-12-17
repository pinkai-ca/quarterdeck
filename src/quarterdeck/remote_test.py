"""Remote control is the operator's own seats' alone: no seat of a test ship, a proof, a rehearsal or a check opens to
his phone, save one test he agreed to, named before it starts and closed when it ends.

A seat is a test seat when the framework can tell, never by a declaration: a temporary seat (qd check, doctor, every
qualification and rehearsal seat), a ship beside or under a disposable scratch root (drill and drydock copies, the daily
live copy every release qualification and rehearsal runs in, a disposable project, anything nested in a fenced runtime),
or a ship folder inside another ship's runtime (a qualification's private ship). A test seat launches as declared, with
its remote control withheld (the effective spec); the launch is refused if the link still reaches its command line.

The one exception is an approval post: an order the origin's desk or captain posted to ``ship`` before the test, whose
whole body is ``remote-test name=<name> program=<program> seat=<seat>``. Its sender was proved when it was posted
(post_sender), and its role is read from the origin's own declaration. One daily live invocation names it by its full
immutable id and its name, and claims it once (a claim file made exclusively under that id, never made again), binding
it to the name, the program, the seat, the origin's runtime by path and identity, the throwaway it made (its root, its
creation token and its copied ship folder) and the invoking process by pid and start time. Only that seat of that exact
folder launches with remote control, at every start of that invocation, restarts and freshly loaded Seats included,
and only while that process lives: a throwaway retained after it ends grants nothing. A ship nested in the copy, another
seat, another program or any other invocation inherits nothing. The invocation closes the claim on every exit, before
its teardown, files the report from ``ship`` that closes the approval order, and then records the teardown: clean, or
what was retained. Every form the link takes is refused on a test seat without a claim: the flag in any spelling on its
command line, a variable of that name in its environment, a key of that name in its settings or its prepared settings
file. Nothing here reaches a real seat: what its ship file declares, it keeps.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat

from . import durable
from .ship import ShipError

FOLDER = 'remote-tests'
FLAG = '--remote-control'
RECORD = 'remote-control.json'  # each launch's decision, in the seat's own folder
GRANTORS = ('desk', 'captain')
WITHIN = timedelta(hours=24)  # an approval is claimed within a day of its posting, or never
FORM = re.compile(r'remote-test name=([a-z0-9][a-z0-9-]{0,62}) program=([a-z0-9-]+) seat=([A-Za-z0-9._-]+)')
LINK = re.compile(r'remote[-_ ]?control', re.IGNORECASE)  # a variable or a settings key that would open the link
CLAIMED, CLOSED = 'claimed', 'closed'
LIMIT = 64 * 1024


class Expired(ShipError):
    """An approval not claimed within its day: spent unused, its order closed."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _identity(path: Path) -> list[int] | None:
    try:
        info = Path(path).lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return None
    return [info.st_dev, info.st_ino]


def _inside_runtime(folder: Path) -> bool:
    """A ship folder held in another ship's runtime: a qualification's private ship, fenced or not."""
    for holder in folder.parents:
        if holder.name == 'runtime' and os.path.lexists(holder.parent / 'ship.toml'):
            return True
    return False


def test_reason(ship, spec) -> str | None:
    """Why this seat is a test seat, or None for a seat of a real ship."""
    from . import pool_fence
    folder = Path(os.path.abspath(ship.folder))
    if getattr(spec, 'temporary', False):
        return 'a temporary seat'
    if pool_fence.root_of(folder) is not None:
        return 'a disposable ship'
    if _inside_runtime(folder):
        return "a ship inside another ship's runtime"
    return None


def approval(origin, message_id: str, name: str, program: str) -> str:
    """The approval post this id names in the origin's store, proved: the full id, an order to ``ship`` from a seat
    the origin declares as its desk or its captain, whose whole body is the typed form for this name and program,
    posted within a day. Returns the seat it names; ShipError otherwise."""
    from . import post
    if not isinstance(message_id, str) or message_id.count('-') < 4:
        raise ShipError("an agreed remote-control test is named by its approval post's full id")
    try:
        message = post.Store(origin.runtime).get(message_id)
    except ShipError:
        raise ShipError(f'no approval post {message_id} on {origin.name}; remote control stays off') from None
    if message.id != message_id:
        raise ShipError(f'{message_id} is not the full id of an approval post')
    sender = origin.seats.get(message.sender)
    if message.kind != 'order' or message.to != post.SHIP or sender is None or sender.role not in GRANTORS:
        raise ShipError(f'{message_id} is not an order to ship from the desk or the captain of {origin.name}')
    form = FORM.fullmatch((message.body or '').strip())
    if form is None:
        raise ShipError(f'{message_id} is not, whole: remote-test name=<name> program=<program> seat=<seat>')
    if form.group(1) != name:
        raise ShipError(f'{message_id} approves test {form.group(1)}, not {name}')
    if form.group(2) != program:
        raise ShipError(f'{message_id} approves {form.group(2)}, not {program}')
    at = message.at if message.at.tzinfo else message.at.replace(tzinfo=timezone.utc)
    if not (timedelta(0) <= _now() - at <= WITHIN):
        raise Expired(f'{message_id} was not posted within the last day; remote control stays off')
    return form.group(3)


def _claim_file(runtime: Path, message_id: str) -> Path:
    return Path(runtime) / FOLDER / f'{message_id}.json'


def _read(path: Path) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > LIMIT:
            return None
        data = json.loads(os.read(fd, LIMIT + 1))
    except (OSError, ValueError, UnicodeError):
        return None
    finally:
        os.close(fd)
    return data if isinstance(data, dict) and data.get('state') in (CLAIMED, CLOSED) else None


def _process() -> dict:
    from .seat import process_start
    return dict(pid=os.getpid(), start=process_start(os.getpid()))


def claim(origin, message_id: str, name: str, program: str, *, root: Path, token: str, folder: Path) -> dict:
    """One invocation takes the approval, once: the claim file is made exclusively under the post's id, so a second
    claim, racing or later, finds it and is refused. Binds the name, the program, the seat, the origin, the throwaway
    and this process."""
    try:
        seat = approval(origin, message_id, name, program)
    except Expired:
        _close_order(origin.runtime, message_id, 'expired unclaimed')
        raise
    process = _process()
    if process['start'] is None:
        raise ShipError('this process cannot be read by its start time; remote control stays off')
    runtime = Path(os.path.abspath(origin.runtime))
    origin_identity, root_identity = _identity(runtime), _identity(root)
    if origin_identity is None or root_identity is None:
        raise ShipError("the origin runtime or the throwaway is not a folder of this user's own; remote control stays off")
    data = dict(state=CLAIMED, approval=message_id, name=name, program=program, seat=seat, process=process,
                origin=dict(runtime=str(runtime), identity=origin_identity),
                copy=dict(root=str(Path(os.path.abspath(root))), identity=root_identity, token=token,
                          folder=str(Path(os.path.abspath(folder)))),
                claimed_at=_now().isoformat(), launches=[])
    path = _claim_file(runtime, message_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        raise ShipError(f'approval {message_id} was claimed already; an agreed test is used once') from None
    try:
        os.write(fd, (json.dumps(data, indent=1, sort_keys=True) + '\n').encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    durable.sync_folder(path.parent)
    return data


@contextmanager
def _locked(folder: Path):
    """One change to the claims at a time: a close and a launch's note never interleave."""
    descriptor = os.open(folder / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _update(path: Path, change) -> dict | None:
    with _locked(path.parent):
        data = _read(path)
        if data is None:
            return None
        data = change(data)
        durable.replace_file(path, json.dumps(data, indent=1, sort_keys=True) + '\n')
    return data


def close(runtime: Path, message_id: str, token: str, outcome: str) -> None:
    """The claiming invocation's end, on every exit and before its teardown: no seat launches under it again, and the
    report from ``ship`` closes the approval order. ShipError when either is not recorded: never a silent success."""
    def closed(data):
        if data['copy'].get('token') != token:
            raise ShipError(f'agreed test {message_id} is claimed by another invocation')
        if data['state'] != CLAIMED:
            return data
        return dict(data, state=CLOSED, outcome=outcome, closed_at=_now().isoformat())
    data = _update(_claim_file(runtime, message_id), closed)
    if data is None or data['state'] != CLOSED:
        raise ShipError(f'agreed test {message_id} could not be closed')
    _close_order(runtime, message_id, outcome)


def _close_order(runtime: Path, message_id: str, outcome: str) -> None:
    """The report from ``ship`` that closes the approval order, once: an agreed test leaves no order open."""
    from . import post
    store = post.Store(runtime)
    order = store.get(message_id)
    if order.to == post.SHIP and store.closing_report(order) is None:
        store.new('report', post.SHIP, post.SHIP, f'Agreed remote-control test closed: {outcome}.', re=message_id)


def torn_down(runtime: Path, message_id: str, token: str, retained: str | None) -> None:
    """The teardown after the close: a clean removal, or what was retained and why, apart from the test's outcome.
    ShipError when it is not recorded."""
    def recorded(data):
        if data['copy'].get('token') != token:
            raise ShipError(f'agreed test {message_id} is claimed by another invocation')
        return dict(data, teardown='clean' if retained is None else f'retained: {retained}',
                    torn_down_at=_now().isoformat())
    if _update(_claim_file(runtime, message_id), recorded) is None:
        raise ShipError(f'agreed test {message_id} teardown could not be recorded')


def _proved_copy(ship):
    """The throwaway this ship's folder is, as its scratch record proves it: (origin runtime, its identity, root,
    root identity, token), the origin runtime still the folder the record names. None otherwise."""
    from . import pool_fence
    folder = Path(os.path.abspath(ship.folder))
    root = pool_fence.root_of(folder)
    if root is None:
        return None
    try:
        created = pool_fence.created(pool_fence._read(root))
    except ShipError:
        return None
    if not isinstance(created, dict) or not isinstance(created.get('origin'), dict):
        return None
    runtime = Path(created['origin']['runtime'])
    if _identity(runtime) != created['origin']['identity']:
        return None  # stale or unproved: the runtime the record names is not that folder now
    return runtime, created['origin']['identity'], Path(os.path.abspath(root)), _identity(root), created['token']


def granted(ship, spec) -> dict | None:
    """The open claim this test seat launches under, or None: the claim names this exact folder, seat, program,
    origin identity, root identity and token, all as the throwaway's own record proves them now."""
    proved = _proved_copy(ship)
    if proved is None:
        return None
    runtime, origin_identity, root, root_identity, token = proved
    folder = Path(os.path.abspath(ship.folder))
    claims = runtime / FOLDER
    if not claims.is_dir():
        return None
    for path in sorted(claims.glob('*.json')):
        data = _read(path)
        if data is None or data['state'] != CLAIMED:
            continue
        copy, origin = data.get('copy', {}), data.get('origin', {})
        process = data.get('process') or {}
        from .seat import process_alive
        if not (isinstance(process.get('pid'), int) and process_alive(process['pid'], process.get('start'))):
            continue  # the invoking process has ended: a retained throwaway grants nothing after it
        if (data.get('seat') == spec.name and data.get('program') == spec.harness
                and origin.get('runtime') == str(runtime) and origin.get('identity') == origin_identity
                and copy.get('root') == str(root) and copy.get('identity') == root_identity
                and copy.get('token') == token and copy.get('folder') == str(folder)):
            return dict(data, path=str(path))
    return None


def decide(ship, spec):
    """The spec a launch uses: a real seat's unchanged; a test seat's without remote control unless an open claim
    names it. Returns (spec, why withheld or None, claim or None, whether its command line may carry the link)."""
    from dataclasses import replace
    reason = test_reason(ship, spec)
    if reason is None:
        return spec, None, None, True
    if not getattr(spec, 'remote_control', False) and not any(LINK.search(str(key)) for key in spec.settings):
        return spec, None, None, False
    data = granted(ship, spec)
    if data is not None:
        return spec, None, data, True
    settings = {key: value for key, value in spec.settings.items() if not LINK.search(str(key))}
    return replace(spec, remote_control=False, settings=settings), reason, None, False


def record(spec, folder: Path, withheld: str | None, data: dict | None) -> None:
    """A test seat's decision, in its own folder, just before its window opens; a real seat writes nothing. A launch
    under a claim is noted on the claim, and refused if the claim was closed since it was read: a closed test starts
    nothing more."""
    if withheld is not None:
        decision = dict(remote_control=False, withheld=withheld)
    elif data is not None:
        at = _now().isoformat()

        def noted(current):
            if current['state'] != CLAIMED or current['copy'].get('token') != data['copy']['token']:
                raise ShipError(f'{spec.name}: agreed test {data["approval"]} is closed; nothing was started')
            return dict(current, launches=[*current.get('launches', [])[-63:], dict(seat=spec.name, at=at)])
        if _update(Path(data['path']), noted) is None:
            raise ShipError(f'{spec.name}: agreed test {data["approval"]} is unreadable; nothing was started')
        decision = dict(remote_control=True, approval=data['approval'])
    else:
        return
    durable.replace_file(Path(folder) / RECORD, json.dumps(dict(decision, at=_now().isoformat()), sort_keys=True) + '\n')


def link_forms(argv, env=None) -> list[str]:
    """Every form of the link a command line or an environment carries: the flag in any spelling (``--remote-control``,
    ``--remote-control=<name>``, ``--rc``), the program's ``remote-control`` command, and a variable named for it."""
    found = [item for item in argv if item == '--rc' or item.startswith(FLAG) or item == 'remote-control']
    found += [name for name in (env or {}) if LINK.search(name)]
    return found


def require_off(name: str, argv, permitted: bool, env=None) -> None:
    """The launch boundary: a test seat's command line and environment carry no remote-control link but under its
    claim."""
    if not permitted and link_forms(list(argv), env):
        raise ShipError(f'{name}: a test seat would open remote control without an agreed test; nothing was started')


def require_settings_off(name: str, home: Path, permitted: bool) -> None:
    """The prepared settings file of a test seat's home names no remote-control key but under its claim: a copied
    ship's settings template cannot carry the link past the effective spec."""
    if permitted:
        return
    path = Path(home) / 'settings.json'
    try:
        text = path.read_text() if path.is_file() and not path.is_symlink() else None
    except OSError:
        text = None
    if text is None:
        return
    try:
        data = json.loads(text)
    except ValueError:
        raise ShipError(f'{name}: its settings file cannot be read for a remote-control key; nothing was started') from None
    if isinstance(data, dict) and any(LINK.search(str(key)) for key in data):
        raise ShipError(f'{name}: a test seat\'s settings would open remote control; nothing was started')
